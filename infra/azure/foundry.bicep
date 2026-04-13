// ============================================================================
// Microsoft Foundry / Azure AI account (Brazil South)
// ============================================================================
// Provisiona um Cognitive Services account do tipo AIServices (AI Foundry)
// e os deployments dos modelos LLM usados pelo pdf-health-data-extractor:
// GPT-4.1, GPT-5, GPT-5-mini, Mistral Large 3, Mistral Medium 2505.
//
// LGPD: este recurso DEVE ficar na mesma região dos demais serviços
// cognitivos (brazilsouth) para evitar transferência internacional de
// dados pessoais sensíveis (dados de saúde). O texto OCR extraído dos
// documentos é enviado como prompt ao LLM e pode conter CPF, nome,
// diagnósticos e procedimentos médicos dos titulares.
// ============================================================================

targetScope = 'resourceGroup'

@description('Nome curto da aplicação.')
param appName string

@description('Ambiente.')
@allowed(['dev', 'staging', 'prod'])
param environment string

@description('Região do Foundry. Default brazilsouth (LGPD — residência de dados no Brasil). GPT-4.1, GPT-5, GPT-5-mini e Mistral Large 3 estão disponíveis em brazilsouth desde 2025.')
@allowed(['brazilsouth', 'eastus2', 'swedencentral'])
param foundryRegion string = 'brazilsouth'

@description('Email owner para tagging.')
param ownerEmail string

@description('Departamento responsável (tag).')
param department string = 'Arquitetura de TI'

@description('Principal ID da Managed Identity que pode invocar os modelos.')
param managedIdentityPrincipalId string

@description('Desabilitar acesso público (requer Private Endpoints). LGPD: habilitar em produção.')
param disablePublicAccess bool = false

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
    publicNetworkAccess: disablePublicAccess ? 'Disabled' : 'Enabled'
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
// Cascata de modelos conforme DEFAULT_FOUNDRY_MODELS em app/providers/azure.py:
//   mistral-large-3      → principal (melhor qualidade na extração TISS)
//   gpt-4-1              → fallback (rápido, bom em JSON estruturado)
//   mistral-medium-2505  → fallback de custo
//
// NOTA: Modelos Mistral usam format 'Mistral AI' (não 'OpenAI'). A capacity
// máxima varia por modelo — Mistral aceita até 1 em GlobalStandard.

resource mistralLarge3Deployment 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = {
  parent: foundry
  name: 'mistral-large-3'
  sku: {
    name: 'GlobalStandard'
    capacity: 10
  }
  properties: {
    model: {
      format: 'Mistral AI'
      name: 'Mistral-Large-3'
      version: '1'
    }
  }
}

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
  dependsOn: [ mistralLarge3Deployment ]
}

resource mistralMediumDeployment 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = {
  parent: foundry
  name: 'mistral-medium-2505'
  sku: {
    name: 'GlobalStandard'
    capacity: 1
  }
  properties: {
    model: {
      format: 'Mistral AI'
      name: 'mistral-medium-2505'
      version: '1'
    }
  }
  dependsOn: [ gpt41Deployment ]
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
output foundryId string = foundry.id
output mistralLarge3DeploymentName string = mistralLarge3Deployment.name
output gpt41DeploymentName string = gpt41Deployment.name
output mistralMediumDeploymentName string = mistralMediumDeployment.name
