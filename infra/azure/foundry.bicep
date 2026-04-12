// ============================================================================
// Microsoft Foundry / Azure AI account (East US 2)
// ============================================================================
// Provisiona um Cognitive Services account do tipo AIServices (AI Foundry)
// e os deployments dos modelos LLM usados pelo pdf-health-data-extractor:
// GPT-4.1, GPT-5, GPT-5-mini, Mistral Large 3, Mistral Medium 2505.
// ============================================================================

targetScope = 'resourceGroup'

@description('Nome curto da aplicação.')
param appName string

@description('Ambiente.')
@allowed(['dev', 'staging', 'prod'])
param environment string

@description('Região do Foundry. Claude está disponível em eastus2 ou swedencentral.')
@allowed(['eastus2', 'swedencentral'])
param foundryRegion string = 'eastus2'

@description('Email owner para tagging.')
param ownerEmail string

@description('Departamento responsável (tag).')
param department string = 'Arquitetura de TI'

@description('Principal ID da Managed Identity que pode invocar os modelos.')
param managedIdentityPrincipalId string

// ============================================================================
// Variables
// ============================================================================
var suffix = uniqueString(resourceGroup().id, appName, environment)
var shortSuffix = substring(suffix, 0, 4)
var foundryName = 'fh-${appName}-${environment}-${shortSuffix}'

var commonTags = {
  app: appName
  environment: environment
  owner: ownerEmail
  department: department
  managedBy: 'bicep'
  project: 'pdf-health-data-extractor'
  purpose: 'foundry-llm'
}

// ============================================================================
// Foundry / AI Services account
// ============================================================================
resource foundry 'Microsoft.CognitiveServices/accounts@2024-10-01' = {
  name: foundryName
  location: foundryRegion
  tags: commonTags
  kind: 'AIServices'
  sku: { name: 'S0' }
  identity: { type: 'SystemAssigned' }
  properties: {
    customSubDomainName: foundryName
    publicNetworkAccess: 'Enabled'
    disableLocalAuth: false
  }
}

// ============================================================================
// Model deployments
// ============================================================================
// NOTA: Claude (Anthropic) NÃO é provisionado via Bicep por dois motivos:
//   1. Exige 'modelProviderData' que a API ARM 2024-10-01 não suporta
//   2. Subscriptions MSDN/DevTest têm quota=0 por design (apenas
//      Enterprise/MCA-E são elegíveis segundo a doc Microsoft)
// Se futuramente rodando em subscription Enterprise, use
// scripts/azure_deploy_models.sh para criar Claude Sonnet 4.6 + Haiku 4.5.
//
// Modelos OpenAI são provisionados via Bicep (não exigem ModelProviderData).
// A cascata equivale ao BEDROCK_MODELS do código legado AWS:
//   gpt-4-1    → primário (rápido, barato, qualidade excelente em JSON)
//   gpt-5      → fallback para casos que exigem raciocínio profundo
//   gpt-5-mini → fallback de velocidade/custo entre os dois

resource gpt41Deployment 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = {
  parent: foundry
  name: 'gpt-4-1'
  sku: {
    name: 'GlobalStandard'
    capacity: 10
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: 'gpt-4.1'
      version: '2025-04-14'
    }
    versionUpgradeOption: 'OnceNewDefaultVersionAvailable'
    raiPolicyName: 'Microsoft.DefaultV2'
  }
}

resource gpt5Deployment 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = {
  parent: foundry
  name: 'gpt-5'
  sku: {
    name: 'GlobalStandard'
    capacity: 10
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: 'gpt-5'
      version: '2025-08-07'
    }
    versionUpgradeOption: 'OnceNewDefaultVersionAvailable'
    raiPolicyName: 'Microsoft.DefaultV2'
  }
  dependsOn: [ gpt41Deployment ]
}

resource gpt5MiniDeployment 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = {
  parent: foundry
  name: 'gpt-5-mini'
  sku: {
    name: 'GlobalStandard'
    capacity: 10
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: 'gpt-5-mini'
      version: '2025-08-07'
    }
    versionUpgradeOption: 'OnceNewDefaultVersionAvailable'
    raiPolicyName: 'Microsoft.DefaultV2'
  }
  dependsOn: [ gpt5Deployment ]
}

// ============================================================================
// Role: Managed Identity → Cognitive Services OpenAI User no Foundry
// ============================================================================
var openAiUserRoleId = '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd'

resource miFoundryRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(foundry.id, managedIdentityPrincipalId, openAiUserRoleId)
  scope: foundry
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', openAiUserRoleId)
    principalId: managedIdentityPrincipalId
    principalType: 'ServicePrincipal'
  }
}

// ============================================================================
// Outputs
// ============================================================================
output foundryAccountName string = foundry.name
output foundryEndpoint string = foundry.properties.endpoint
output foundryRegion string = foundryRegion
output gpt41DeploymentName string = gpt41Deployment.name
output gpt5DeploymentName string = gpt5Deployment.name
output gpt5MiniDeploymentName string = gpt5MiniDeployment.name
