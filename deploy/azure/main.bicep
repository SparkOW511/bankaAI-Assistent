// Stage 2: network, Postgres, Container Apps. Run by deploy.sh after foundation.bicep and
// after the secrets are in Key Vault. Two passes:
//   deployApps=false  network, Postgres, environment, seed job, secret access
//                     (deploy.sh then runs the seed job once: roles, schema, demo data)
//   deployApps=true   additionally the MCP server (internal) and the UI (public)
// No secret value is a parameter: the Postgres admin password is read from Key Vault by
// Resource Manager (getSecret), and the apps reference Key Vault secrets by URL and read
// them with their own managed identity.

targetScope = 'resourceGroup'

@description('Region of the Container Apps environment, its VNet and Log Analytics.')
param location string = resourceGroup().location
@description('Region of Postgres and its VNet. May differ from `location`; the VNets are peered.')
param dataLocation string = location
@maxLength(8)
param prefix string = 'banka'

@description('Names from the foundation deployment.')
param keyVaultName string
param registryLoginServer string
param postgresServerName string
param suffix string

@description('Image tag in the registry, e.g. the git commit.')
param imageTag string

param deployApps bool = false

@description('OpenAI model used by the agent (LLM_PROVIDER=openai).')
param openaiModel string = 'gpt-5.4-mini'
param langfuseHost string = 'https://cloud.langfuse.com'

@description('Public demo limits.')
param maxMessagesPerSession int = 20
param maxMessagesPerHour int = 200

@description('Optional IP allow-list for the public UI (CIDR). Empty: open to the internet, behind the password gate.')
param allowedIpRanges array = []

@description('Nightly demo reset, cron in UTC.')
param seedSchedule string = '0 3 * * *'

param postgresAdminLogin string = 'bankaadmin'

var tags = { project: 'banka-agents' }
var image = '${registryLoginServer}/banka-agents:${imageTag}'
var mcpAppName = '${prefix}-mcp'
var uiAppName = '${prefix}-ui'
var referenceDate = '2026-12-20'

// Which workload may read which secret. Mirrors the local process boundaries:
//   mcp  reader + writer roles, no LLM keys, cannot approve
//   ui   approver + agent roles and the LLM/Langfuse keys, cannot book transactions
//   seed admin + the four role URLs (it sets the role passwords), nothing else
var secretAccess = {
  mcp: ['mcp-reader-database-url', 'mcp-writer-database-url', 'mcp-auth-token']
  ui: [
    'approver-database-url'
    'agent-state-database-url'
    'mcp-auth-token'
    'openai-api-key'
    'langfuse-public-key'
    'langfuse-secret-key'
    'ui-password'
  ]
  seed: [
    'database-url'
    'mcp-reader-database-url'
    'mcp-writer-database-url'
    'approver-database-url'
    'agent-state-database-url'
  ]
}

// ---------------------------------------------------------------- existing (stage 1)
resource vault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: keyVaultName
}

resource identities 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = [
  for workload in ['mcp', 'ui', 'seed']: { name: 'id-${prefix}-${workload}' }
]
var identityIndex = { mcp: 0, ui: 1, seed: 2 }

module access 'modules/secret-access.bicep' = [
  for grant in flatten(map(items(secretAccess), w => map(w.value, s => { workload: w.key, secret: s }))): {
    name: 'access-${grant.workload}-${grant.secret}'
    params: {
      vaultName: vault.name
      secretName: grant.secret
      principalId: identities[identityIndex[grant.workload]].properties.principalId
    }
  }
]

// ---------------------------------------------------------------- network + database
module network 'modules/network.bicep' = {
  name: 'network'
  params: { appsLocation: location, dataLocation: dataLocation, prefix: prefix, suffix: suffix, tags: tags }
}

module postgres 'modules/postgres.bicep' = {
  name: 'postgres'
  params: {
    location: dataLocation
    serverName: postgresServerName
    tags: tags
    subnetId: network.outputs.postgresSubnetId
    privateDnsZoneId: network.outputs.postgresDnsZoneId
    administratorLogin: postgresAdminLogin
    administratorLoginPassword: vault.getSecret('pg-admin-password')
  }
}

// ---------------------------------------------------------------- Container Apps
resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: 'log-${prefix}-${suffix}'
  location: location
  tags: tags
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
    workspaceCapping: { dailyQuotaGb: 1 }
  }
}

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'cae-${prefix}'
  location: location
  tags: tags
  properties: {
    vnetConfiguration: {
      infrastructureSubnetId: network.outputs.appsSubnetId
      internal: false // the UI needs a public endpoint; the MCP app has internal ingress
    }
    workloadProfiles: [{ name: 'Consumption', workloadProfileType: 'Consumption' }]
    peerTrafficConfiguration: { encryption: { enabled: true } } // TLS between apps
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logs.properties.customerId
        sharedKey: logs.listKeys().primarySharedKey
      }
    }
  }
}

func kvSecret(vaultUri string, name string, identityId string) object => {
  name: name
  keyVaultUrl: '${vaultUri}secrets/${name}'
  identity: identityId
}

var registries = [for i in range(0, 3): { server: registryLoginServer, identity: identities[i].id }]

resource seedJob 'Microsoft.App/jobs@2024-03-01' = {
  name: '${prefix}-seed'
  location: location
  tags: tags
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${identities[2].id}': {} } }
  properties: {
    environmentId: environment.id
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Schedule'
      scheduleTriggerConfig: { cronExpression: seedSchedule, parallelism: 1, replicaCompletionCount: 1 }
      replicaTimeout: 600
      replicaRetryLimit: 1
      registries: [registries[2]]
      secrets: [for s in secretAccess.seed: kvSecret(vault.properties.vaultUri, s, identities[2].id)]
    }
    template: {
      containers: [
        {
          name: 'seed'
          image: image
          command: ['seed-db']
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: [
            { name: 'DATABASE_URL', secretRef: 'database-url' }
            { name: 'MCP_READER_DATABASE_URL', secretRef: 'mcp-reader-database-url' }
            { name: 'MCP_WRITER_DATABASE_URL', secretRef: 'mcp-writer-database-url' }
            { name: 'APPROVER_DATABASE_URL', secretRef: 'approver-database-url' }
            { name: 'AGENT_STATE_DATABASE_URL', secretRef: 'agent-state-database-url' }
          ]
        }
      ]
    }
  }
  dependsOn: [postgres, access]
}

resource mcpApp 'Microsoft.App/containerApps@2024-03-01' = if (deployApps) {
  name: mcpAppName
  location: location
  tags: tags
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${identities[0].id}': {} } }
  properties: {
    environmentId: environment.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: false // reachable only from inside the environment
        targetPort: 8000
        transport: 'http'
        allowInsecure: true // plain HTTP inside the env; peer traffic is encrypted
      }
      registries: [registries[0]]
      secrets: [for s in secretAccess.mcp: kvSecret(vault.properties.vaultUri, s, identities[0].id)]
    }
    template: {
      containers: [
        {
          name: 'mcp'
          image: image
          command: ['banka-mcp', '--transport', 'streamable-http', '--host', '0.0.0.0', '--port', '8000']
          resources: { cpu: json('0.25'), memory: '0.5Gi' }
          env: [
            { name: 'MCP_READER_DATABASE_URL', secretRef: 'mcp-reader-database-url' }
            { name: 'MCP_WRITER_DATABASE_URL', secretRef: 'mcp-writer-database-url' }
            { name: 'MCP_AUTH_TOKEN', secretRef: 'mcp-auth-token' }
            {
              name: 'MCP_ALLOWED_HOSTS'
              value: '${mcpAppName},${mcpAppName}.internal.${environment.properties.defaultDomain}'
            }
            { name: 'REFERENCE_DATE', value: referenceDate }
          ]
          probes: [
            { type: 'Liveness', httpGet: { path: '/healthz', port: 8000 }, periodSeconds: 30 }
            { type: 'Readiness', httpGet: { path: '/healthz', port: 8000 }, periodSeconds: 10 }
          ]
        }
      ]
      scale: { minReplicas: 0, maxReplicas: 1 }
    }
  }
  dependsOn: [access]
}

resource uiApp 'Microsoft.App/containerApps@2024-03-01' = if (deployApps) {
  name: uiAppName
  location: location
  tags: tags
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${identities[1].id}': {} } }
  properties: {
    environmentId: environment.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: true
        targetPort: 8501
        transport: 'auto' // HTTP/1.1 upgrade: Streamlit's websocket works as is
        allowInsecure: false // HTTP is redirected to HTTPS
        // Streamlit keeps per-session state in memory: stay on one replica.
        stickySessions: { affinity: 'sticky' }
        ipSecurityRestrictions: [
          for (cidr, i) in allowedIpRanges: { name: 'allow-${i}', action: 'Allow', ipAddressRange: cidr }
        ]
      }
      registries: [registries[1]]
      secrets: [for s in secretAccess.ui: kvSecret(vault.properties.vaultUri, s, identities[1].id)]
    }
    template: {
      containers: [
        {
          name: 'ui'
          image: image
          command: [
            'streamlit'
            'run'
            'ui/app.py'
            '--server.address=0.0.0.0'
            '--server.port=8501'
          ]
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: [
            { name: 'MCP_SERVER_URL', value: 'http://${mcpAppName}/mcp' }
            { name: 'MCP_AUTH_TOKEN', secretRef: 'mcp-auth-token' }
            { name: 'APPROVER_DATABASE_URL', secretRef: 'approver-database-url' }
            { name: 'AGENT_STATE_DATABASE_URL', secretRef: 'agent-state-database-url' }
            { name: 'LLM_PROVIDER', value: 'openai' }
            { name: 'OPENAI_MODEL', value: openaiModel }
            { name: 'OPENAI_API_KEY', secretRef: 'openai-api-key' }
            { name: 'LANGFUSE_PUBLIC_KEY', secretRef: 'langfuse-public-key' }
            { name: 'LANGFUSE_SECRET_KEY', secretRef: 'langfuse-secret-key' }
            { name: 'LANGFUSE_HOST', value: langfuseHost }
            { name: 'LANGFUSE_ENVIRONMENT', value: 'azure' }
            { name: 'UI_PASSWORD', secretRef: 'ui-password' }
            { name: 'UI_MAX_MESSAGES_PER_SESSION', value: string(maxMessagesPerSession) }
            { name: 'UI_MAX_MESSAGES_PER_HOUR', value: string(maxMessagesPerHour) }
            { name: 'REFERENCE_DATE', value: referenceDate }
          ]
          probes: [
            { type: 'Liveness', httpGet: { path: '/_stcore/health', port: 8501 }, periodSeconds: 30 }
            { type: 'Readiness', httpGet: { path: '/_stcore/health', port: 8501 }, periodSeconds: 10 }
          ]
        }
      ]
      // Scale to zero when idle (first request after a pause takes ~20 s); one replica
      // because the agent runtime and Streamlit sessions live in process memory.
      scale: { minReplicas: 0, maxReplicas: 1 }
    }
  }
  dependsOn: [access, mcpApp]
}

output postgresFqdn string = postgres.outputs.fqdn
output seedJobName string = seedJob.name
output uiUrl string = deployApps ? 'https://${uiApp!.properties.configuration.ingress.fqdn}' : ''
