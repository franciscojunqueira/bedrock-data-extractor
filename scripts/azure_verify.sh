#!/usr/bin/env bash
# ============================================================================
# azure_verify.sh — Verifica que todos os recursos Azure existem e estão ok
# ============================================================================

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

ENV="${1:-dev}"
source infra/azure/load_params.sh "$ENV"

PASS=0
FAIL=0

check() {
  local name="$1"; shift
  if "$@" >/dev/null 2>&1; then
    echo "  ✓ $name"
    PASS=$((PASS+1))
  else
    echo "  ✗ $name"
    FAIL=$((FAIL+1))
  fi
}

echo "Verificando recursos em $RG_NAME..."

check "Resource Group existe"         az group show -n "$RG_NAME"
check "Document Intelligence"          az cognitiveservices account list -g "$RG_NAME" --query "[?kind=='FormRecognizer']|[0]"
check "Language Service"               az cognitiveservices account list -g "$RG_NAME" --query "[?kind=='TextAnalytics']|[0]"
check "Vision"                         az cognitiveservices account list -g "$RG_NAME" --query "[?kind=='ComputerVision']|[0]"
check "Key Vault"                      az keyvault list -g "$RG_NAME" --query "[0]"
check "Storage Account"                az storage account list -g "$RG_NAME" --query "[0]"
check "Managed Identity"               az identity list -g "$RG_NAME" --query "[0]"
check "Log Analytics"                  az monitor log-analytics workspace list -g "$RG_NAME" --query "[0]"
check "Application Insights"           az monitor app-insights component show --app "appi-${APP_NAME}-${ENVIRONMENT}" -g "$RG_NAME"
check "Container Registry"             az acr list -g "$RG_NAME" --query "[0]"
check "Container App Environment"      az containerapp env list -g "$RG_NAME" --query "[0]"

if az group show -n "$FOUNDRY_RG_NAME" >/dev/null 2>&1; then
  echo
  echo "Verificando Foundry em $FOUNDRY_RG_NAME..."
  check "Foundry AI Services account"  az cognitiveservices account list -g "$FOUNDRY_RG_NAME" --query "[?kind=='AIServices']|[0]"

  FOUNDRY_ACCOUNT=$(az cognitiveservices account list -g "$FOUNDRY_RG_NAME" --query "[?kind=='AIServices']|[0].name" -o tsv 2>/dev/null || true)
  if [[ -n "$FOUNDRY_ACCOUNT" ]]; then
    check "Deployment claude-sonnet"   az cognitiveservices account deployment show -g "$FOUNDRY_RG_NAME" -n "$FOUNDRY_ACCOUNT" --deployment-name claude-sonnet
    check "Deployment claude-haiku"    az cognitiveservices account deployment show -g "$FOUNDRY_RG_NAME" -n "$FOUNDRY_ACCOUNT" --deployment-name claude-haiku
    check "Deployment gpt-4-1"         az cognitiveservices account deployment show -g "$FOUNDRY_RG_NAME" -n "$FOUNDRY_ACCOUNT" --deployment-name gpt-4-1
  fi
fi

echo
echo "Resultado: $PASS OK / $FAIL falhas"
[[ $FAIL -eq 0 ]]
