// ============================================================================
// PDF Health Data Extractor — Azure Infrastructure (primary region)
// ============================================================================
// Provisiona: Document Intelligence, Language Service, Vision, Key Vault,
// Storage, Managed Identity, Log Analytics, App Insights.
//
// Foundry (Mistral / GPT) é provisionado separadamente em foundry.bicep.
// Ambos os templates usam brazilsouth por padrão (LGPD — residência de dados).
//
// NOTA: Azure Container Registry e Container Apps Environment foram
// REMOVIDOS deste template em 2026-04. O caminho original do plano Fase 5
// previa deploy da aplicação em Container Apps consumindo imagens do ACR,
// mas a decisão operacional foi rodar no OpenShift lab-arquitetura usando
// a imagem em quay-corp.orizon.com.br/ocpdh_lab-arquitetura/extract-documents.
// Se futuramente a app voltar a ser empacotada em Container Apps, restaurar
// os recursos removidos via git history.
// ============================================================================

targetScope = 'resourceGroup'

@description('Nome curto da aplicação (sem hífens, minúsculas).')
param appName string

@description('Ambiente: dev | staging | prod')
@allowed(['dev', 'staging', 'prod'])
param environment string

@description('Região primária (recomendado: brazilsouth).')
param primaryRegion string = resourceGroup().location

@description('Email do dono para tagging.')
param ownerEmail string

@description('Departamento responsável (tag).')
param department string = 'Arquitetura de TI'

@description('Dias de retenção do Log Analytics.')
param logRetentionDays int = 30

@description('Desabilitar acesso público em todos os serviços (requer Private Endpoints). LGPD: habilitar em produção.')
param disablePublicAccess bool = false

// ============================================================================
// Variables
// ============================================================================
var suffix = uniqueString(resourceGroup().id, appName, environment)
var shortSuffix = substring(suffix, 0, 4)
var commonTags = {
  app: appName
  environment: environment
  owner: ownerEmail
  department: department
  managedBy: 'bicep'
  project: 'pdf-health-data-extractor'
}

var names = {
  managedIdentity: 'id-${appName}-${environment}'
  keyVault: 'kv-${appName}-${environment}-${shortSuffix}'
  storage: 'st${appName}${environment}${shortSuffix}'
  blobContainer: 'textract-temp'
  docIntel: 'di-${appName}-${environment}-${shortSuffix}'
  language: 'lang-${appName}-${environment}-${shortSuffix}'
  vision: 'vis-${appName}-${environment}-${shortSuffix}'
  logAnalytics: 'log-${appName}-${environment}'
  appInsights: 'appi-${appName}-${environment}'
}

// ============================================================================
// Managed Identity (user-assigned)
// ============================================================================
resource managedIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-07-31-preview' = {
  name: names.managedIdentity
  location: primaryRegion
  tags: commonTags
}

// ============================================================================
// Log Analytics + Application Insights
// ============================================================================
resource logAnalytics 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: names.logAnalytics
  location: primaryRegion
  tags: commonTags
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: logRetentionDays
    features: { enableLogAccessUsingOnlyResourcePermissions: true }
  }
}

resource appInsights 'Microsoft.Insights/components@2020-02-02' = {
  name: names.appInsights
  location: primaryRegion
  kind: 'web'
  tags: commonTags
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: logAnalytics.id
    IngestionMode: 'LogAnalytics'
    publicNetworkAccessForIngestion: disablePublicAccess ? 'Disabled' : 'Enabled'
    publicNetworkAccessForQuery: disablePublicAccess ? 'Disabled' : 'Enabled'
  }
}

// ============================================================================
// Key Vault
// ============================================================================
resource keyVault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: names.keyVault
  location: primaryRegion
  tags: commonTags
  properties: {
    tenantId: subscription().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
    enablePurgeProtection: null
    publicNetworkAccess: disablePublicAccess ? 'Disabled' : 'Enabled'
    networkAcls: disablePublicAccess ? {
      defaultAction: 'Deny'
      bypass: 'AzureServices'
    } : {
      defaultAction: 'Allow'
    }
  }
}

// ============================================================================
// Storage Account + Blob container
// ============================================================================
resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: names.storage
  location: primaryRegion
  tags: commonTags
  kind: 'StorageV2'
  sku: { name: 'Standard_LRS' }
  properties: {
    accessTier: 'Hot'
    allowBlobPublicAccess: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
  }
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: storage
  name: 'default'
  properties: {
    deleteRetentionPolicy: { enabled: true, days: 7 }
  }
}

resource textractTempContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobService
  name: names.blobContainer
  properties: { publicAccess: 'None' }
}

// Lifecycle: delete blobs after 1 day
resource lifecycle 'Microsoft.Storage/storageAccounts/managementPolicies@2023-05-01' = {
  parent: storage
  name: 'default'
  properties: {
    policy: {
      rules: [
        {
          name: 'expire-textract-temp'
          enabled: true
          type: 'Lifecycle'
          definition: {
            filters: {
              blobTypes: ['blockBlob']
              prefixMatch: ['${names.blobContainer}/']
            }
            actions: {
              baseBlob: { delete: { daysAfterModificationGreaterThan: 1 } }
            }
          }
        }
      ]
    }
  }
}

// ============================================================================
// Cognitive Services: Document Intelligence
// ============================================================================
resource docIntel 'Microsoft.CognitiveServices/accounts@2024-10-01' = {
  name: names.docIntel
  location: primaryRegion
  tags: commonTags
  kind: 'FormRecognizer'
  sku: { name: 'S0' }
  identity: { type: 'SystemAssigned' }
  properties: {
    customSubDomainName: names.docIntel
    publicNetworkAccess: disablePublicAccess ? 'Disabled' : 'Enabled'
    disableLocalAuth: false
  }
}

// ============================================================================
// Cognitive Services: Language (Text Analytics for Health)
// ============================================================================
resource language 'Microsoft.CognitiveServices/accounts@2024-10-01' = {
  name: names.language
  location: primaryRegion
  tags: commonTags
  kind: 'TextAnalytics'
  sku: { name: 'S' }
  identity: { type: 'SystemAssigned' }
  properties: {
    customSubDomainName: names.language
    publicNetworkAccess: disablePublicAccess ? 'Disabled' : 'Enabled'
  }
}

// ============================================================================
// Cognitive Services: Vision (Image Analysis)
// ============================================================================
resource vision 'Microsoft.CognitiveServices/accounts@2024-10-01' = {
  name: names.vision
  location: primaryRegion
  tags: commonTags
  kind: 'ComputerVision'
  sku: { name: 'S1' }
  identity: { type: 'SystemAssigned' }
  properties: {
    customSubDomainName: names.vision
    publicNetworkAccess: disablePublicAccess ? 'Disabled' : 'Enabled'
  }
}

// ============================================================================
// Role Assignments (Managed Identity → Cognitive / KV / Storage)
// ============================================================================
var roleIds = {
  cognitiveServicesUser: '3f0f4b0a-b7e3-49df-9e82-9c4b1e2d3a2c'
  keyVaultSecretsUser: '4633458b-17de-408a-b874-0445c86b69e6'
  storageBlobDataContributor: 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
}

// NOTA: o GUID real de "Cognitive Services User" é:
// a97b65f3-24c7-4388-baec-2e87135dc908
// Ajuste aqui se necessário — Bicep linter pode alertar
var cognitiveServicesUserRoleId = 'a97b65f3-24c7-4388-baec-2e87135dc908'

resource miDocIntelRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(docIntel.id, managedIdentity.id, cognitiveServicesUserRoleId)
  scope: docIntel
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', cognitiveServicesUserRoleId)
    principalId: managedIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

resource miLanguageRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(language.id, managedIdentity.id, cognitiveServicesUserRoleId)
  scope: language
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', cognitiveServicesUserRoleId)
    principalId: managedIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

resource miVisionRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(vision.id, managedIdentity.id, cognitiveServicesUserRoleId)
  scope: vision
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', cognitiveServicesUserRoleId)
    principalId: managedIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

resource miKvRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(keyVault.id, managedIdentity.id, roleIds.keyVaultSecretsUser)
  scope: keyVault
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleIds.keyVaultSecretsUser)
    principalId: managedIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

resource miStorageRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(storage.id, managedIdentity.id, roleIds.storageBlobDataContributor)
  scope: storage
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleIds.storageBlobDataContributor)
    principalId: managedIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

// ============================================================================
// Cost Management Reader (subscription-scoped) — via module
// ============================================================================
// Habilita o KPI "Custo Azure real" no dashboard /estatisticas. A Managed
// Identity precisa de leitura nos dados de custo da subscription. Esta role
// NAO pode ser scoped a RG (requer subscription/management group), por isso
// vai num modulo separado com targetScope='subscription'.
//
// Requer que quem aplicar o template tenha 'User Access Administrator' ou
// 'Owner' na subscription. Contributors falham aqui.
module costMgmtRbac 'cost_mgmt_rbac.bicep' = {
  name: 'cost-mgmt-rbac-${appName}-${environment}'
  scope: subscription()
  params: {
    managedIdentityPrincipalId: managedIdentity.properties.principalId
  }
}

// ============================================================================
// Secrets no Key Vault (as chaves dos serviços para uso em CI/CD ou dev)
// ============================================================================
resource secretDocIntelKey 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: keyVault
  name: 'doc-intel-key'
  properties: { value: docIntel.listKeys().key1 }
}

resource secretLanguageKey 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: keyVault
  name: 'language-key'
  properties: { value: language.listKeys().key1 }
}

resource secretVisionKey 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: keyVault
  name: 'vision-key'
  properties: { value: vision.listKeys().key1 }
}

resource secretAppInsightsConn 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: keyVault
  name: 'appinsights-connection-string'
  properties: { value: appInsights.properties.ConnectionString }
}

// ============================================================================
// Outputs
// ============================================================================
output subscriptionId string = subscription().subscriptionId
output managedIdentityId string = managedIdentity.id
output managedIdentityClientId string = managedIdentity.properties.clientId
output managedIdentityPrincipalId string = managedIdentity.properties.principalId
output docIntelEndpoint string = docIntel.properties.endpoint
output languageEndpoint string = language.properties.endpoint
output visionEndpoint string = vision.properties.endpoint
output keyVaultUri string = keyVault.properties.vaultUri
output keyVaultName string = keyVault.name
output storageAccountName string = storage.name
output blobContainerName string = names.blobContainer
output logAnalyticsWorkspaceId string = logAnalytics.id
output appInsightsConnectionString string = appInsights.properties.ConnectionString
output appInsightsInstrumentationKey string = appInsights.properties.InstrumentationKey

// Resource IDs para Private Endpoints (usados por private-endpoints.bicep)
output docIntelId string = docIntel.id
output languageId string = language.id
output visionId string = vision.id
output keyVaultId string = keyVault.id
output storageId string = storage.id
