// ============================================================================
// Cost Management Reader — RBAC assignment (subscription-scoped)
// ============================================================================
// Called as a module from main.bicep. Grants the existing Managed Identity
// (provisioned in main.bicep) the built-in role 'Cost Management Reader' at
// subscription scope, so the pdf-health-data-extractor app can query the
// Azure Cost Management REST API for the real monthly cost KPI on the
// dashboard (/estatisticas).
//
// Why a separate module: main.bicep has `targetScope = 'resourceGroup'` and
// the other RBAC assignments there are resource-scoped. Cost Management
// Reader cannot be scoped to a resource group — it has to be at subscription
// (or management group). Bicep requires a separate module for a different
// targetScope.
//
// Permission requirement to deploy this: whoever runs the deployment needs
// at least `User Access Administrator` or `Owner` on the subscription.
// Operators running `az deployment group create` on main.bicep with a
// lesser role (e.g., `Contributor`) will see this module fail with a
// permission error — documented in docs/azure/01_PROVISION_INFRASTRUCTURE.md.
//
// Built-in role ref:
// https://learn.microsoft.com/en-us/azure/role-based-access-control/built-in-roles/management-and-governance#cost-management-reader
// ============================================================================

targetScope = 'subscription'

@description('principalId of the Managed Identity that will read Cost Management data.')
param managedIdentityPrincipalId string

// Built-in role: Cost Management Reader
// (read-only access to cost data for the scoped account)
var costManagementReaderRoleId = '72fafb9e-0641-4937-9268-a91bfd8191a3'

resource miCostReaderRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(subscription().id, managedIdentityPrincipalId, costManagementReaderRoleId)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', costManagementReaderRoleId)
    principalId: managedIdentityPrincipalId
    principalType: 'ServicePrincipal'
  }
}

output roleAssignmentId string = miCostReaderRole.id
