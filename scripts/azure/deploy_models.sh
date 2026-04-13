#!/usr/bin/env bash
# ============================================================================
# azure_deploy_models.sh — Deploy manual de modelos Foundry
# Autor: Arquitetura de TI — Orizon
# Data:  2026-04-12
#
# ============================================================================
# Uso: ./scripts/azure/deploy_models.sh [dev|staging|prod]
#
# Os deployments (mistral-large-3, gpt-4-1, mistral-medium-2505) são
# provisionados via Bicep (infra/azure/foundry.bicep). Este script serve para:
#
#   1. Sanity check dos deployments esperados
#   2. Deploy OPCIONAL de Claude Sonnet/Haiku SE a subscription for
#      Enterprise/MCA-E elegível (não MSDN/DevTest, que tem quota=0)
#
# Modelos Claude exigem:
#   - Subscription tipo Enterprise Agreement ou MCA-E (doc Microsoft)
#   - modelProviderData (industry, organizationName, countryCode) no body
#   - API version >= 2025-12-01
#
# Por padrão, este script NÃO tenta deploy de Claude a menos que a flag
# DEPLOY_CLAUDE=true seja passada explicitamente.
# ============================================================================

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO_ROOT"

ENV="${1:-dev}"
source infra/azure/load_params.sh "$ENV"

FOUNDRY_ACCOUNT=$(az cognitiveservices account list \
  -g "$FOUNDRY_RG_NAME" \
  --query "[?kind=='AIServices']|[0].name" -o tsv 2>/dev/null || true)

if [[ -z "$FOUNDRY_ACCOUNT" || "$FOUNDRY_ACCOUNT" == "null" ]]; then
  echo "✗ Foundry account não encontrado em $FOUNDRY_RG_NAME"
  echo "  Rode primeiro: ./scripts/azure/provision.sh $ENV" >&2
  exit 1
fi

SUBSCRIPTION_ID=$(az account show --query id -o tsv)

echo "ℹ Foundry account: $FOUNDRY_ACCOUNT"
echo "ℹ Subscription:    $SUBSCRIPTION_ID"
echo

# ----------------------------------------------------------------------------
# 1. Verifica e recria modelos da cascata se ausentes
# ----------------------------------------------------------------------------
# Formato: "deployment_name|model_name|model_format|version|capacity"
# Mistral usa formato 'Mistral AI' e capacity limitada (1 para medium).
EXPECTED_MODELS=(
  "mistral-large-3|Mistral-Large-3|Mistral AI|1|10"
  "gpt-4-1|gpt-4.1|OpenAI|2025-04-14|10"
  "mistral-medium-2505|mistral-medium-2505|Mistral AI|1|1"
)

echo "=== Verificando deployments LLM ==="
ALL_OK=true
for entry in "${EXPECTED_MODELS[@]}"; do
  IFS='|' read -r dep_name model_name model_format model_version capacity <<< "$entry"
  if az cognitiveservices account deployment show \
      -g "$FOUNDRY_RG_NAME" -n "$FOUNDRY_ACCOUNT" \
      --deployment-name "$dep_name" >/dev/null 2>&1; then
    echo "  ✓ $dep_name"
  else
    echo "  ✗ $dep_name (ausente) — criando via az CLI..."
    if az cognitiveservices account deployment create \
        --name "$FOUNDRY_ACCOUNT" \
        --resource-group "$FOUNDRY_RG_NAME" \
        --deployment-name "$dep_name" \
        --model-name "$model_name" \
        --model-version "$model_version" \
        --model-format "$model_format" \
        --sku-name GlobalStandard \
        --sku-capacity "$capacity" \
        --output none 2>&1; then
      echo "  ✓ $dep_name criado"
    else
      echo "  ✗ $dep_name falhou — pode requerer Marketplace subscription"
      ALL_OK=false
    fi
  fi
done

if [[ "$ALL_OK" != "true" ]]; then
  echo
  echo "⚠ Alguns modelos falharam. Verifique Marketplace e quotas no portal Azure."
fi

# ----------------------------------------------------------------------------
# 2. Deploy Claude (OPCIONAL, requer Enterprise/MCA-E)
# ----------------------------------------------------------------------------
DEPLOY_CLAUDE="${DEPLOY_CLAUDE:-false}"

if [[ "$DEPLOY_CLAUDE" != "true" ]]; then
  echo
  echo "✓ Todos os deployments OpenAI presentes."
  echo
  echo "Para também deployar Claude Sonnet/Haiku (requer subscription Enterprise/MCA-E):"
  echo "  DEPLOY_CLAUDE=true ./scripts/azure/deploy_models.sh $ENV"
  exit 0
fi

API_VERSION="2025-12-01"
INDUSTRY="${ANTHROPIC_INDUSTRY:-Healthcare}"
ORGANIZATION="${ANTHROPIC_ORG_NAME:-Orizon}"
COUNTRY_CODE="${ANTHROPIC_COUNTRY_CODE:-BR}"

echo
echo "=== Tentando deploy Claude (Anthropic) ==="
echo "  industry=$INDUSTRY org=$ORGANIZATION country=$COUNTRY_CODE"

deploy_anthropic_model() {
  local deployment_name="$1" model_name="$2" model_version="$3" capacity="$4"

  echo "⏳ $deployment_name ($model_name v$model_version)"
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
  az rest --method put --url "$url" --body "$body" \
    --headers "Content-Type=application/json" --output none 2>"$stderr_file"
  local rc=$?
  set -e

  if [[ $rc -eq 0 ]]; then
    echo "  ✓ deployed"
    rm -f "$stderr_file"
    return 0
  else
    echo "  ✗ falhou:"
    sed 's/^/      /' "$stderr_file"
    rm -f "$stderr_file"
    return $rc
  fi
}

deploy_anthropic_model "claude-sonnet" "claude-sonnet-4-6" "1" 1 || true
deploy_anthropic_model "claude-haiku"  "claude-haiku-4-5"  "1" 1 || true

echo
echo "=== Deployments atuais ==="
az cognitiveservices account deployment list \
  -g "$FOUNDRY_RG_NAME" -n "$FOUNDRY_ACCOUNT" \
  --query "[].{name:name,model:properties.model.name,sku:sku.name,status:properties.provisioningState}" \
  -o table 2>/dev/null || echo "  (erro ao listar)"
