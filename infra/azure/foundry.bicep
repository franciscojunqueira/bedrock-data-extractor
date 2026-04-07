// ============================================================================
// Microsoft Foundry / Azure AI account (East US 2 para Claude)
// ============================================================================
// Provisiona um Cognitive Services account do tipo AIServices e deploys
// dos modelos Claude Sonnet 4.6, Haiku 4.5 e GPT-4.1 (fallback GA).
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
  project: 'bedrock-data-extractor'
  purpose: 'foundry-claude'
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
// NOTE: Anthropic models via Foundry exigem Marketplace subscription.
// Este deployment pode falhar na primeira execução se o marketplace offer
// ainda não foi subscrito. Nesse caso, use o portal ou o script
// scripts/azure_deploy_models.sh.

resource claudeSonnetDeployment 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = {
  parent: foundry
  name: 'claude-sonnet'
  sku: {
    name: 'GlobalStandard'
    capacity: 1
  }
  properties: {
    model: {
      format: 'Anthropic'
      name: 'claude-sonnet-4-6'
      version: '1'
    }
    versionUpgradeOption: 'OnceNewDefaultVersionAvailable'
    raiPolicyName: 'Microsoft.DefaultV2'
  }
}

resource claudeHaikuDeployment 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = {
  parent: foundry
  name: 'claude-haiku'
  sku: {
    name: 'GlobalStandard'
    capacity: 1
  }
  properties: {
    model: {
      format: 'Anthropic'
      name: 'claude-haiku-4-5'
      version: '1'
    }
    versionUpgradeOption: 'OnceNewDefaultVersionAvailable'
    raiPolicyName: 'Microsoft.DefaultV2'
  }
  dependsOn: [ claudeSonnetDeployment ]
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
  dependsOn: [ claudeHaikuDeployment ]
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
output claudeSonnetDeploymentName string = claudeSonnetDeployment.name
output claudeHaikuDeploymentName string = claudeHaikuDeployment.name
output gpt41DeploymentName string = gpt41Deployment.name
