// Stage 1: what must exist before secrets and images can be uploaded.
//   - one user-assigned managed identity per workload (MCP server, UI/agent, seed job)
//   - Key Vault (RBAC mode) for every secret; nothing secret is passed to Bicep
//   - Container Registry (Basic), pulled by the identities, no admin user
// Secrets are written by deploy.sh straight into Key Vault; main.bicep then grants each
// identity read access to only the secrets its workload needs.

targetScope = 'resourceGroup'

@description('Azure region. The Azure for Students subscription allows only a few regions.')
param location string = resourceGroup().location

@description('Object id of the person running the deployment; gets "Key Vault Secrets Officer" to upload secrets.')
param operatorObjectId string

@description('Short prefix for resource names.')
@maxLength(8)
param prefix string = 'banka'

var suffix = substring(uniqueString(resourceGroup().id), 0, 6)
var tags = { project: 'banka-agents' }

var roles = {
  keyVaultSecretsOfficer: 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7'
  acrPull: '7f951dda-4ed3-4680-a7ca-43fe172d538d'
}

resource identities 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = [
  for workload in ['mcp', 'ui', 'seed']: {
    name: 'id-${prefix}-${workload}'
    location: location
    tags: tags
  }
]

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: 'kv-${prefix}-${suffix}'
  location: location
  tags: tags
  properties: {
    tenantId: subscription().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    // Lets main.bicep pass the Postgres admin password to the server via getSecret(),
    // so it never appears in a parameter file or deployment history.
    enabledForTemplateDeployment: true
    enabledForDeployment: false
    enabledForDiskEncryption: false
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
    // Public endpoint, RBAC only: the operator uploads secrets from a laptop. See README.
    publicNetworkAccess: 'Enabled'
    networkAcls: { defaultAction: 'Allow', bypass: 'AzureServices' }
  }
}

resource operatorSecretsOfficer 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(vault.id, operatorObjectId, roles.keyVaultSecretsOfficer)
  scope: vault
  properties: {
    principalId: operatorObjectId
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.keyVaultSecretsOfficer)
  }
}

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: 'cr${prefix}${suffix}'
  location: location
  tags: tags
  sku: { name: 'Basic' }
  properties: {
    adminUserEnabled: false
    publicNetworkAccess: 'Enabled'
  }
}

resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for (workload, i) in ['mcp', 'ui', 'seed']: {
    name: guid(registry.id, identities[i].id, roles.acrPull)
    scope: registry
    properties: {
      principalId: identities[i].properties.principalId
      principalType: 'ServicePrincipal'
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.acrPull)
    }
  }
]

output keyVaultName string = vault.name
output registryName string = registry.name
output registryLoginServer string = registry.properties.loginServer
// Computed here so deploy.sh can build the connection URLs before the server exists.
output postgresServerName string = 'psql-${prefix}-${suffix}'
output suffix string = suffix
