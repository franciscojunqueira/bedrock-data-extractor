// ============================================================================
// Rede — VNet spoke + subnet para Private Endpoints + DNS Zones
// ============================================================================
// Autor: Arquitetura de TI — Orizon
// Data:  2026-04-12
//
// Cria a infraestrutura de rede necessária para isolar os serviços Azure
// via Private Endpoints. Dois cenários suportados:
//
//   Sandbox (standalone):
//     createDnsZones = true, hubVnetId = ''
//     → cria VNet isolada com DNS Zones locais
//
//   Prod (Hub-Spoke):
//     createDnsZones = false, hubVnetId = '<id>', existingDnsZoneRg = '<rg>'
//     → cria VNet spoke, peering com Hub, usa DNS Zones centralizadas
//
// LGPD: esta rede é pré-requisito para fechar publicNetworkAccess nos
// serviços Cognitive Services, Key Vault e Storage (dados de saúde).
// ============================================================================

targetScope = 'resourceGroup'

// ---------------------------------------------------------------------------
// Parameters
// ---------------------------------------------------------------------------

@description('Nome curto da aplicação.')
param appName string

@description('Ambiente: dev | staging | prod')
@allowed(['dev', 'staging', 'prod'])
param environment string

@description('Região (deve coincidir com os serviços em main.bicep).')
param location string = resourceGroup().location

@description('Nome da VNet spoke.')
param vnetName string = 'vnet-${appName}-${environment}'

@description('CIDR da VNet spoke. Telecom define por ambiente.')
param vnetAddressPrefix string = '10.200.0.0/24'

@description('CIDR da subnet de Private Endpoints.')
param subnetPePrefix string = '10.200.0.0/26'

@description('Resource ID da Hub VNet para peering. Vazio = standalone (Sandbox).')
param hubVnetId string = ''

@description('Se true, cria Private DNS Zones locais (Sandbox). Se false, usa zones do Hub.')
param createDnsZones bool = true

@description('Resource Group das DNS Zones centralizadas (cenário Hub). Ignorado se createDnsZones=true.')
param existingDnsZoneResourceGroup string = ''

@description('Subscription ID das DNS Zones centralizadas. Default = subscription atual.')
param existingDnsZoneSubscriptionId string = subscription().subscriptionId

@description('Email do dono para tagging.')
param ownerEmail string

@description('Departamento responsável (tag).')
param department string = 'Arquitetura de TI'

// ---------------------------------------------------------------------------
// Variables
// ---------------------------------------------------------------------------
var commonTags = {
  app: appName
  environment: environment
  owner: ownerEmail
  department: department
  managedBy: 'bicep'
  project: 'pdf-health-data-extractor'
  purpose: 'network-isolation'
}

var subnetPeName = 'snet-private-endpoints'
var enablePeering = !empty(hubVnetId)

// DNS Zone names (standard Azure privatelink zones)
var storageSuffix = az.environment().suffixes.storage // core.windows.net em AzureCloud
var dnsZoneNames = {
  cognitiveServices: 'privatelink.cognitiveservices.azure.com'
  keyVault: 'privatelink.vaultcore.azure.net'
  blob: 'privatelink.blob.${storageSuffix}'
}

// ---------------------------------------------------------------------------
// VNet + Subnet
// ---------------------------------------------------------------------------
resource vnet 'Microsoft.Network/virtualNetworks@2023-09-01' = {
  name: vnetName
  location: location
  tags: commonTags
  properties: {
    addressSpace: {
      addressPrefixes: [vnetAddressPrefix]
    }
    subnets: [
      {
        name: subnetPeName
        properties: {
          addressPrefix: subnetPePrefix
          privateEndpointNetworkPolicies: 'Disabled'
          privateLinkServiceNetworkPolicies: 'Enabled'
        }
      }
    ]
  }
}

// ---------------------------------------------------------------------------
// VNet Peering (somente cenário Hub-Spoke)
// ---------------------------------------------------------------------------
resource peeringToHub 'Microsoft.Network/virtualNetworks/virtualNetworkPeerings@2023-09-01' = if (enablePeering) {
  parent: vnet
  name: 'peer-to-hub'
  properties: {
    remoteVirtualNetwork: {
      id: hubVnetId
    }
    allowVirtualNetworkAccess: true
    allowForwardedTraffic: true
    allowGatewayTransit: false
    useRemoteGateways: true // usa o ExpressRoute Gateway do Hub
  }
}

// ---------------------------------------------------------------------------
// Private DNS Zones (somente cenário Sandbox / standalone)
// ---------------------------------------------------------------------------
resource dnsZoneCognitive 'Microsoft.Network/privateDnsZones@2020-06-01' = if (createDnsZones) {
  name: dnsZoneNames.cognitiveServices
  location: 'global'
  tags: commonTags
}

resource dnsZoneKeyVault 'Microsoft.Network/privateDnsZones@2020-06-01' = if (createDnsZones) {
  name: dnsZoneNames.keyVault
  location: 'global'
  tags: commonTags
}

resource dnsZoneBlob 'Microsoft.Network/privateDnsZones@2020-06-01' = if (createDnsZones) {
  name: dnsZoneNames.blob
  location: 'global'
  tags: commonTags
}

// VNet Links (conecta DNS Zones à VNet para resolução)
resource linkCognitiveToVnet 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2020-06-01' = if (createDnsZones) {
  parent: dnsZoneCognitive
  name: '${vnetName}-cognitive'
  location: 'global'
  properties: {
    virtualNetwork: { id: vnet.id }
    registrationEnabled: false
  }
}

resource linkKeyVaultToVnet 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2020-06-01' = if (createDnsZones) {
  parent: dnsZoneKeyVault
  name: '${vnetName}-keyvault'
  location: 'global'
  properties: {
    virtualNetwork: { id: vnet.id }
    registrationEnabled: false
  }
}

resource linkBlobToVnet 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2020-06-01' = if (createDnsZones) {
  parent: dnsZoneBlob
  name: '${vnetName}-blob'
  location: 'global'
  properties: {
    virtualNetwork: { id: vnet.id }
    registrationEnabled: false
  }
}

// ---------------------------------------------------------------------------
// Outputs
// ---------------------------------------------------------------------------
output vnetId string = vnet.id
output vnetName string = vnet.name
output subnetPeId string = vnet.properties.subnets[0].id

// DNS Zone IDs — locais (criadas aqui) ou referência ao Hub
output dnsZoneIdCognitive string = createDnsZones ? dnsZoneCognitive.id : resourceId(existingDnsZoneSubscriptionId, existingDnsZoneResourceGroup, 'Microsoft.Network/privateDnsZones', dnsZoneNames.cognitiveServices)
output dnsZoneIdKeyVault string = createDnsZones ? dnsZoneKeyVault.id : resourceId(existingDnsZoneSubscriptionId, existingDnsZoneResourceGroup, 'Microsoft.Network/privateDnsZones', dnsZoneNames.keyVault)
output dnsZoneIdBlob string = createDnsZones ? dnsZoneBlob.id : resourceId(existingDnsZoneSubscriptionId, existingDnsZoneResourceGroup, 'Microsoft.Network/privateDnsZones', dnsZoneNames.blob)
