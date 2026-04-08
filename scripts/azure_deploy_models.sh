#!/usr/bin/env bash
# ============================================================================
# azure_deploy_models.sh — Deploy manual de modelos Foundry
# ============================================================================
# Uso: ./scripts/azure_deploy_models.sh [dev|staging|prod]
#
# Os deployments OpenAI (gpt-4-1, gpt-5, gpt-5-mini) são provisionados via
# Bicep (infra/azure/foundry.bicep). Este script serve para:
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

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

ENV="${1:-dev}"
source infra/azure/load_params.sh "$ENV"

FOUNDRY_ACCOUNT=$(az cognitiveservices account list \
  -g "$FOUNDRY_RG_NAME" \
  --query "[?kind=='AIServices']|[0].name" -o tsv 2>/dev/null || true)

if [[ -z "$FOUNDRY_ACCOUNT" || "$FOUNDRY_ACCOUNT" == "null" ]]; then
  echo "✗ Foundry account não encontrado em $FOUNDRY_RG_NAME"
  echo "  Rode primeiro: ./scripts/azure_provision.sh $ENV" >&2
  exit 1
fi

SUBSCRIPTION_ID=$(az account show --query id -o tsv)

echo "ℹ Foundry account: $FOUNDRY_ACCOUNT"
echo "ℹ Subscription:    $SUBSCRIPTION_ID"
echo

# ----------------------------------------------------------------------------
# 1. Sanity check dos deployments OpenAI esperados (provisionados via Bicep)
# ----------------------------------------------------------------------------
echo "=== Verificando deployments OpenAI (esperados do Bicep) ==="
EXPECTED_OPENAI=("gpt-4-1" "gpt-5" "gpt-5-mini")
MISSING=()
for dep in "${EXPECTED_OPENAI[@]}"; do
  if az cognitiveservices account deployment show \
      -g "$FOUNDRY_RG_NAME" -n "$FOUNDRY_ACCOUNT" \
      --deployment-name "$dep" >/dev/null 2>&1; then
    echo "  ✓ $dep"
  else
    echo "  ✗ $dep (ausente — rode 'az deployment group create' com foundry.bicep)"
    MISSING+=("$dep")
  fi
done

if [[ ${#MISSING[@]} -gt 0 ]]; then
  echo
  echo "⚠ Deployments OpenAI faltando. Reaplicar Bicep:"
  echo "  source infra/azure/load_params.sh $ENV"
  echo "  MI_PRINCIPAL_ID=\$(az identity show -g \$RG_NAME -n id-\$APP_NAME-\$ENVIRONMENT --query principalId -o tsv)"
  echo "  az deployment group create \\"
  echo "    -g \$FOUNDRY_RG_NAME \\"
  echo "    --template-file infra/azure/foundry.bicep \\"
  echo "    --parameters @\$FOUNDRY_PARAMS_FILE \\"
  echo "    --parameters managedIdentityPrincipalId=\$MI_PRINCIPAL_ID"
  exit 1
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
  echo "  DEPLOY_CLAUDE=true ./scripts/azure_deploy_models.sh $ENV"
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
