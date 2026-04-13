// ============================================================================
// Private Endpoints — isolamento de rede para serviços Azure
// ============================================================================
// Autor: Arquitetura de TI — Orizon
// Data:  2026-04-12
//
// Cria Private Endpoints para cada serviço Cognitive Services, Key Vault e
// Storage, registrando os A-records nas Private DNS Zones correspondentes.
//
// LGPD Art. 46: dados de saúde (PHI) devem trafegar por canais seguros.
// Private Endpoints garantem que o tráfego entre OpenShift (on-premises) e
// Azure flua exclusivamente pelo backbone privado (ExpressRoute), sem
// exposição à internet pública.
//
// Pré-requisitos:
//   - network.bicep já deployado (VNet + subnet + DNS Zones)
//   - main.bicep já deployado (serviços)
//   - foundry.bicep já deployado (AI Foundry)
// ============================================================================

targetScope = 'resourceGroup'

// ---------------------------------------------------------------------------
// Parameters
// ---------------------------------------------------------------------------

@description('Nome curto da aplicação.')
param appName string

@description('Ambiente.')
@allowed(['dev', 'staging', 'prod'])
param environment string

@description('Região.')
param location string = resourceGroup().location

@description('Resource ID da subnet de Private Endpoints (output de network.bicep).')
param subnetId string

@description('Resource ID do Document Intelligence.')
param docIntelId string

@description('Resource ID do Language Service.')
param languageId string

@description('Resource ID do Computer Vision.')
param visionId string

@description('Resource ID do Key Vault.')
param keyVaultId string

@description('Resource ID do Storage Account.')
param storageId string

@description('Resource ID do AI Foundry (Cognitive Services account no RG -foundry).')
param foundryId string = ''

@description('Resource ID da Private DNS Zone: privatelink.cognitiveservices.azure.com')
param dnsZoneIdCognitive string

@description('Resource ID da Private DNS Zone: privatelink.vaultcore.azure.net')
param dnsZoneIdKeyVault string

@description('Resource ID da Private DNS Zone: privatelink.blob.core.windows.net')
param dnsZoneIdBlob string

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
  purpose: 'private-endpoint'
}

var enableFoundry = !empty(foundryId)

// Definição dos Private Endpoints a criar.
// groupId é o subresource type exigido pelo Azure Private Link.
var cognitiveServiceEndpoints = [
  { name: 'pe-docintel-${environment}',  targetId: docIntelId, groupId: 'account' }
  { name: 'pe-language-${environment}',  targetId: languageId, groupId: 'account' }
  { name: 'pe-vision-${environment}',    targetId: visionId,   groupId: 'account' }
]

// ---------------------------------------------------------------------------
// Private Endpoints — Cognitive Services (Document Intelligence, Language, Vision)
// ---------------------------------------------------------------------------
resource peCognitive 'Microsoft.Network/privateEndpoints@2023-09-01' = [for ep in cognitiveServiceEndpoints: {
  name: ep.name
  location: location
  tags: commonTags
  properties: {
    subnet: { id: subnetId }
    privateLinkServiceConnections: [
      {
        name: ep.name
        properties: {
          privateLinkServiceId: ep.targetId
          groupIds: [ep.groupId]
        }
      }
    ]
  }
}]

// DNS Zone Group — registra A-records na Private DNS Zone de Cognitive Services
resource dnsGroupCognitive 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2023-09-01' = [for (ep, i) in cognitiveServiceEndpoints: {
  parent: peCognitive[i]
  name: 'default'
  properties: {
    privateDnsZoneConfigs: [
      {
        name: 'cognitive'
        properties: {
          privateDnsZoneId: dnsZoneIdCognitive
        }
      }
    ]
  }
}]

// ---------------------------------------------------------------------------
// Private Endpoint — AI Foundry (Cognitive Services no RG -foundry)
// ---------------------------------------------------------------------------
resource peFoundry 'Microsoft.Network/privateEndpoints@2023-09-01' = if (enableFoundry) {
  name: 'pe-foundry-${environment}'
  location: location
  tags: commonTags
  properties: {
    subnet: { id: subnetId }
    privateLinkServiceConnections: [
      {
        name: 'pe-foundry-${environment}'
        properties: {
          privateLinkServiceId: foundryId
          groupIds: ['account']
        }
      }
    ]
  }
}

resource dnsGroupFoundry 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2023-09-01' = if (enableFoundry) {
  parent: peFoundry
  name: 'default'
  properties: {
    privateDnsZoneConfigs: [
      {
        name: 'cognitive'
        properties: {
          privateDnsZoneId: dnsZoneIdCognitive
        }
      }
    ]
  }
}

// ---------------------------------------------------------------------------
// Private Endpoint — Key Vault
// ---------------------------------------------------------------------------
resource peKeyVault 'Microsoft.Network/privateEndpoints@2023-09-01' = {
  name: 'pe-keyvault-${environment}'
  location: location
  tags: commonTags
  properties: {
    subnet: { id: subnetId }
    privateLinkServiceConnections: [
      {
        name: 'pe-keyvault-${environment}'
        properties: {
          privateLinkServiceId: keyVaultId
          groupIds: ['vault']
        }
      }
    ]
  }
}

resource dnsGroupKeyVault 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2023-09-01' = {
  parent: peKeyVault
  name: 'default'
  properties: {
    privateDnsZoneConfigs: [
      {
        name: 'keyvault'
        properties: {
          privateDnsZoneId: dnsZoneIdKeyVault
        }
      }
    ]
  }
}

// ---------------------------------------------------------------------------
// Private Endpoint — Storage Account (blob)
// ---------------------------------------------------------------------------
resource peStorage 'Microsoft.Network/privateEndpoints@2023-09-01' = {
  name: 'pe-storage-${environment}'
  location: location
  tags: commonTags
  properties: {
    subnet: { id: subnetId }
    privateLinkServiceConnections: [
      {
        name: 'pe-storage-${environment}'
        properties: {
          privateLinkServiceId: storageId
          groupIds: ['blob']
        }
      }
    ]
  }
}

resource dnsGroupStorage 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2023-09-01' = {
  parent: peStorage
  name: 'default'
  properties: {
    privateDnsZoneConfigs: [
      {
        name: 'blob'
        properties: {
          privateDnsZoneId: dnsZoneIdBlob
        }
      }
    ]
  }
}

// ---------------------------------------------------------------------------
// Outputs
// ---------------------------------------------------------------------------
output privateEndpointIds array = [for (ep, i) in cognitiveServiceEndpoints: peCognitive[i].id]
output keyVaultPeId string = peKeyVault.id
output storagePeId string = peStorage.id
output foundryPeId string = enableFoundry ? peFoundry.id : ''
