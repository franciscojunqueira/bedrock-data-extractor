#!/usr/bin/env bash
# ============================================================================
# azure_verify.sh — Verifica que todos os recursos Azure existem e estão ok
# Autor: Arquitetura de TI — Orizon
# Data:  2026-04-12
#
# Uso: ./scripts/azure/verify.sh [dev|staging|prod]
# ============================================================================

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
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

# ------------------------------------------------------------ Serviços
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

# ------------------------------------------------------------ Foundry
if az group show -n "$FOUNDRY_RG_NAME" >/dev/null 2>&1; then
  echo
  echo "Verificando Foundry em $FOUNDRY_RG_NAME..."
  check "Foundry AI Services account"  az cognitiveservices account list -g "$FOUNDRY_RG_NAME" --query "[?kind=='AIServices']|[0]"

  FOUNDRY_ACCOUNT=$(az cognitiveservices account list -g "$FOUNDRY_RG_NAME" --query "[?kind=='AIServices']|[0].name" -o tsv 2>/dev/null || true)
  if [[ -n "$FOUNDRY_ACCOUNT" ]]; then
    check "Deployment mistral-large-3"       az cognitiveservices account deployment show -g "$FOUNDRY_RG_NAME" -n "$FOUNDRY_ACCOUNT" --deployment-name mistral-large-3
    check "Deployment gpt-4-1"               az cognitiveservices account deployment show -g "$FOUNDRY_RG_NAME" -n "$FOUNDRY_ACCOUNT" --deployment-name gpt-4-1
    check "Deployment mistral-medium-2505"   az cognitiveservices account deployment show -g "$FOUNDRY_RG_NAME" -n "$FOUNDRY_ACCOUNT" --deployment-name mistral-medium-2505

    # Verificar região (LGPD: deve ser brazilsouth)
    FOUNDRY_LOCATION=$(az cognitiveservices account show -n "$FOUNDRY_ACCOUNT" -g "$FOUNDRY_RG_NAME" --query location -o tsv 2>/dev/null || echo "?")
    if [[ "$FOUNDRY_LOCATION" == "brazilsouth" ]]; then
      echo "  ✓ Foundry em brazilsouth (LGPD)"
      PASS=$((PASS+1))
    else
      echo "  ✗ Foundry em $FOUNDRY_LOCATION (LGPD requer brazilsouth)"
      FAIL=$((FAIL+1))
    fi
  fi
fi

# ------------------------------------------------------------ Rede / Private Endpoints
echo
echo "Verificando isolamento de rede..."

# VNet
VNET_NAME="vnet-${APP_NAME}-${ENVIRONMENT}"
if az network vnet show -g "$RG_NAME" -n "$VNET_NAME" >/dev/null 2>&1; then
  check "VNet spoke ($VNET_NAME)"      az network vnet show -g "$RG_NAME" -n "$VNET_NAME"
  check "Subnet private-endpoints"      az network vnet subnet show -g "$RG_NAME" --vnet-name "$VNET_NAME" -n snet-private-endpoints
else
  echo "  — VNet não encontrada (--with-network não foi usado)"
fi

# Private Endpoints
PE_COUNT=$(az network private-endpoint list -g "$RG_NAME" --query "length([])" -o tsv 2>/dev/null || echo "0")
if [[ "$PE_COUNT" -gt 0 ]]; then
  echo "  Private Endpoints encontrados: $PE_COUNT"
  PE_NAMES=$(az network private-endpoint list -g "$RG_NAME" --query "[].name" -o tsv 2>/dev/null)
  for pe in $PE_NAMES; do
    STATE=$(az network private-endpoint show -g "$RG_NAME" -n "$pe" \
      --query "privateLinkServiceConnections[0].privateLinkServiceConnectionState.status" -o tsv 2>/dev/null || echo "?")
    if [[ "$STATE" == "Approved" ]]; then
      echo "  ✓ $pe (Approved)"
      PASS=$((PASS+1))
    else
      echo "  ✗ $pe (estado: $STATE)"
      FAIL=$((FAIL+1))
    fi
  done
else
  echo "  — Nenhum Private Endpoint (--with-network não foi usado)"
fi

# Acesso público
echo
echo "Verificando acesso público..."
for svc_kind in FormRecognizer TextAnalytics ComputerVision; do
  SVC_NAME=$(az cognitiveservices account list -g "$RG_NAME" --query "[?kind=='$svc_kind']|[0].name" -o tsv 2>/dev/null || echo "")
  if [[ -n "$SVC_NAME" ]]; then
    PUB=$(az cognitiveservices account show -n "$SVC_NAME" -g "$RG_NAME" --query "properties.publicNetworkAccess" -o tsv 2>/dev/null || echo "?")
    if [[ "$PUB" == "Disabled" ]]; then
      echo "  ✓ $SVC_NAME publicNetworkAccess=Disabled"
      PASS=$((PASS+1))
    else
      echo "  ⚠ $SVC_NAME publicNetworkAccess=$PUB"
    fi
  fi
done

# ------------------------------------------------------------ Resultado
echo
echo "Resultado: $PASS OK / $FAIL falhas"
[[ $FAIL -eq 0 ]]
