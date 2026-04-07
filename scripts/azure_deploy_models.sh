#!/usr/bin/env bash
# ============================================================================
# azure_deploy_models.sh — Deploy de modelos Anthropic Claude no Foundry
# ============================================================================
# Uso: ./scripts/azure_deploy_models.sh [dev|staging|prod]
#
# Modelos Claude (Anthropic) exigem campos extras de Marketplace
# (modelProviderData: industry, organizationName, countryCode) que NÃO
# são suportados por `az cognitiveservices account deployment create`.
# Por isso usamos `az rest` com o body PUT direto na API ARM.
#
# OpenAI (gpt-4.1) é provisionado via Bicep (foundry.bicep). Este script
# trata APENAS Claude Sonnet 4.6 e Claude Haiku 4.5.
# ============================================================================

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

ENV="${1:-dev}"
source infra/azure/load_params.sh "$ENV"

# Encontra o Foundry account
FOUNDRY_ACCOUNT=$(az cognitiveservices account list \
  -g "$FOUNDRY_RG_NAME" \
  --query "[?kind=='AIServices']|[0].name" -o tsv 2>/dev/null || true)

if [[ -z "$FOUNDRY_ACCOUNT" || "$FOUNDRY_ACCOUNT" == "null" ]]; then
  echo "✗ Foundry account não encontrado em $FOUNDRY_RG_NAME"
  echo "  Rode primeiro: ./scripts/azure_provision.sh $ENV" >&2
  exit 1
fi

SUBSCRIPTION_ID=$(az account show --query id -o tsv)
# IMPORTANTE: 2024-10-01 NÃO reconhece modelProviderData (campo silenciosamente
# descartado e backend rejeita por ausência). 2025-12-01 é a primeira versão
# estável a aceitar o campo.
API_VERSION="2025-12-01"

echo "ℹ Foundry account: $FOUNDRY_ACCOUNT"
echo "ℹ Subscription:    $SUBSCRIPTION_ID"
echo

# Metadados Marketplace para Anthropic — exigidos desde out/2024
INDUSTRY="${ANTHROPIC_INDUSTRY:-Healthcare}"
ORGANIZATION="${ANTHROPIC_ORG_NAME:-Orizon}"
COUNTRY_CODE="${ANTHROPIC_COUNTRY_CODE:-BR}"

deploy_anthropic_model() {
  local deployment_name="$1" model_name="$2" model_version="$3" capacity="$4"

  echo "⏳ Deploying $deployment_name ($model_name v$model_version)"

  # Verifica se já existe
  if az cognitiveservices account deployment show \
      -g "$FOUNDRY_RG_NAME" -n "$FOUNDRY_ACCOUNT" \
      --deployment-name "$deployment_name" >/dev/null 2>&1; then
    echo "  ✓ já existe"
    return 0
  fi

  local url="https://management.azure.com/subscriptions/${SUBSCRIPTION_ID}/resourceGroups/${FOUNDRY_RG_NAME}/providers/Microsoft.CognitiveServices/accounts/${FOUNDRY_ACCOUNT}/deployments/${deployment_name}?api-version=${API_VERSION}"

  local body
  body=$(cat <<JSON
{
  "sku": {
    "name": "GlobalStandard",
    "capacity": ${capacity}
  },
  "properties": {
    "model": {
      "format": "Anthropic",
      "name": "${model_name}",
      "version": "${model_version}"
    },
    "modelProviderData": {
      "industry": "${INDUSTRY}",
      "organizationName": "${ORGANIZATION}",
      "countryCode": "${COUNTRY_CODE}"
    },
    "versionUpgradeOption": "OnceNewDefaultVersionAvailable",
    "raiPolicyName": "Microsoft.DefaultV2"
  }
}
JSON
)

  local stderr_file
  stderr_file=$(mktemp)
  set +e
  az rest \
    --method put \
    --url "$url" \
    --body "$body" \
    --headers "Content-Type=application/json" \
    --output none 2>"$stderr_file"
  local rc=$?
  set -e

  if [[ $rc -eq 0 ]]; then
    echo "  ✓ deployed"
    rm -f "$stderr_file"
    return 0
  else
    echo "  ✗ falhou:"
    sed 's/^/    /' "$stderr_file"
    rm -f "$stderr_file"
    return $rc
  fi
}

# Deploy dos dois modelos Claude usados pelo projeto
deploy_anthropic_model "claude-sonnet" "claude-sonnet-4-6"  "1" 1 || true
deploy_anthropic_model "claude-haiku"  "claude-haiku-4-5"   "1" 1 || true

echo
echo "Deployments atuais no $FOUNDRY_ACCOUNT:"
az cognitiveservices account deployment list \
  -g "$FOUNDRY_RG_NAME" -n "$FOUNDRY_ACCOUNT" \
  --query "[].{name:name,model:properties.model.name,sku:sku.name,status:properties.provisioningState}" \
  -o table 2>/dev/null || echo "  (nenhum)"
