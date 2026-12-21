// Two VNets, peered: one for the Container Apps environment, one for Postgres.
// They can be in different regions (global peering). On the student subscription that is
// necessary: on 2026-12-21 no allowed region had both Container Apps and free Postgres
// B1ms capacity. Postgres stays private either way: VNet integration, no public access,
// and the private DNS zone is linked to both VNets so the apps resolve it.
param appsLocation string
param dataLocation string
param prefix string
param suffix string
param tags object

resource appsVnet 'Microsoft.Network/virtualNetworks@2024-05-01' = {
  name: 'vnet-${prefix}-apps'
  location: appsLocation
  tags: tags
  properties: {
    addressSpace: { addressPrefixes: ['10.40.0.0/22'] }
    subnets: [
      {
        // Container Apps environment (workload profiles: /27 minimum, /23 leaves room).
        name: 'snet-apps'
        properties: {
          addressPrefix: '10.40.0.0/23'
          delegations: [{ name: 'apps', properties: { serviceName: 'Microsoft.App/environments' } }]
        }
      }
    ]
  }
}

resource dataVnet 'Microsoft.Network/virtualNetworks@2024-05-01' = {
  name: 'vnet-${prefix}-data'
  location: dataLocation
  tags: tags
  properties: {
    addressSpace: { addressPrefixes: ['10.41.0.0/24'] }
    subnets: [
      {
        // Postgres Flexible Server with private access (VNet integration).
        name: 'snet-postgres'
        properties: {
          addressPrefix: '10.41.0.0/28'
          delegations: [
            { name: 'postgres', properties: { serviceName: 'Microsoft.DBforPostgreSQL/flexibleServers' } }
          ]
        }
      }
    ]
  }
}

resource appsToData 'Microsoft.Network/virtualNetworks/virtualNetworkPeerings@2024-05-01' = {
  parent: appsVnet
  name: 'to-data'
  properties: {
    remoteVirtualNetwork: { id: dataVnet.id }
    allowVirtualNetworkAccess: true
    allowForwardedTraffic: false
    allowGatewayTransit: false
    useRemoteGateways: false
  }
}

resource dataToApps 'Microsoft.Network/virtualNetworks/virtualNetworkPeerings@2024-05-01' = {
  parent: dataVnet
  name: 'to-apps'
  properties: {
    remoteVirtualNetwork: { id: appsVnet.id }
    allowVirtualNetworkAccess: true
    allowForwardedTraffic: false
    allowGatewayTransit: false
    useRemoteGateways: false
  }
}

resource postgresDns 'Microsoft.Network/privateDnsZones@2024-06-01' = {
  name: '${prefix}-${suffix}.private.postgres.database.azure.com'
  location: 'global'
  tags: tags
}

resource dnsLinks 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2024-06-01' = [
  for vnetId in [appsVnet.id, dataVnet.id]: {
    parent: postgresDns
    name: last(split(vnetId, '/'))
    location: 'global'
    properties: {
      virtualNetwork: { id: vnetId }
      registrationEnabled: false
    }
  }
]

output appsSubnetId string = appsVnet.properties.subnets[0].id
output postgresSubnetId string = dataVnet.properties.subnets[0].id
output postgresDnsZoneId string = postgresDns.id
