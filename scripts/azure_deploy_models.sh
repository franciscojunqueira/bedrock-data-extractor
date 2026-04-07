#!/usr/bin/env bash
# ============================================================================
# azure_deploy_models.sh — Deploy de modelos Claude + GPT-4.1 no Foundry
# ============================================================================
# Uso: ./scripts/azure_deploy_models.sh [dev|staging|prod]
#
# Usado quando o deploy Bicep de foundry.bicep falha por falta de Marketplace
# subscription. Esse script assina o Marketplace e cria os deployments via az.
# ============================================================================

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

ENV="${1:-dev}"
source infra/azure/load_params.sh "$ENV"

SUFFIX=$(az group show -n "$RG_NAME" --query "tags.deploymentSuffix" -o tsv 2>/dev/null || true)
if [[ -z "$SUFFIX" ]]; then
  # Fallback: encontra pela convenção de nome
  FOUNDRY_ACCOUNT=$(az cognitiveservices account list \
    -g "$FOUNDRY_RG_NAME" \
    --query "[?kind=='AIServices']|[0].name" -o tsv)
else
  FOUNDRY_ACCOUNT="fh-${APP_NAME}-${ENVIRONMENT}-${SUFFIX}"
fi

if [[ -z "$FOUNDRY_ACCOUNT" || "$FOUNDRY_ACCOUNT" == "null" ]]; then
  echo "✗ Foundry account não encontrado em $FOUNDRY_RG_NAME" >&2
  exit 1
fi

echo "ℹ Foundry account: $FOUNDRY_ACCOUNT"

deploy_model() {
  local name="$1" format="$2" model="$3" version="$4" sku="$5" capacity="$6"

  echo "⏳ Deploying $name ($format/$model v$version) SKU=$sku cap=$capacity"

  if az cognitiveservices account deployment show \
      -g "$FOUNDRY_RG_NAME" -n "$FOUNDRY_ACCOUNT" \
      --deployment-name "$name" >/dev/null 2>&1; then
    echo "  ✓ já existe"
    return 0
  fi

  set +e
  az cognitiveservices account deployment create \
    --resource-group "$FOUNDRY_RG_NAME" \
    --name "$FOUNDRY_ACCOUNT" \
    --deployment-name "$name" \
    --model-name "$model" \
    --model-version "$version" \
    --model-format "$format" \
    --sku-name "$sku" \
    --sku-capacity "$capacity" \
    --output none
  local rc=$?
  set -e

  if [[ $rc -eq 0 ]]; then
    echo "  ✓ deployed"
  else
    echo "  ✗ falhou — verifique Marketplace subscription em https://ai.azure.com"
    return $rc
  fi
}

deploy_model "claude-sonnet" "Anthropic" "claude-sonnet-4-6" "1" "GlobalStandard" 1 || true
deploy_model "claude-haiku"  "Anthropic" "claude-haiku-4-5"  "1" "GlobalStandard" 1 || true
deploy_model "gpt-4-1"       "OpenAI"    "gpt-4.1"           "2025-04-14" "GlobalStandard" 10 || true

echo
echo "Deployments atuais:"
az cognitiveservices account deployment list \
  -g "$FOUNDRY_RG_NAME" -n "$FOUNDRY_ACCOUNT" \
  --query "[].{name:name,model:properties.model.name,sku:sku.name,status:properties.provisioningState}" \
  -o table
