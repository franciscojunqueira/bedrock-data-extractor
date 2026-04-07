#!/usr/bin/env bash
# Carrega parâmetros canônicos dos templates Bicep e exporta como variáveis
# de ambiente para uso nos scripts de provisionamento.
#
# Lê:
#   infra/azure/main.parameters.json    (ou main.parameters.{env}.json)
#   infra/azure/foundry.parameters.json (ou foundry.parameters.{env}.json)
#
# Uso: source infra/azure/load_params.sh [dev|staging|prod]

set -euo pipefail

ENV="${1:-dev}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

resolve_params_file() {
  local base="$1"
  local env_file="${SCRIPT_DIR}/${base}.${ENV}.json"
  local default_file="${SCRIPT_DIR}/${base}.json"
  if [[ -f "$env_file" ]]; then
    echo "$env_file"
  elif [[ -f "$default_file" ]]; then
    echo "$default_file"
  else
    echo ""
  fi
}

MAIN_PARAMS=$(resolve_params_file "main.parameters")
FOUNDRY_PARAMS=$(resolve_params_file "foundry.parameters")

if [[ -z "$MAIN_PARAMS" ]]; then
  echo "ERRO: main.parameters.json não encontrado. Copie main.parameters.example.json e ajuste." >&2
  return 1 2>/dev/null || exit 1
fi

if ! command -v jq >/dev/null 2>&1; then
  echo "ERRO: jq não instalado. Rode: brew install jq" >&2
  return 1 2>/dev/null || exit 1
fi

# Variáveis vindas do main.parameters
export APP_NAME=$(jq -r '.parameters.appName.value' "$MAIN_PARAMS")
export ENVIRONMENT="$ENV"
export PRIMARY_REGION=$(jq -r '.parameters.primaryRegion.value' "$MAIN_PARAMS")
export OWNER_EMAIL=$(jq -r '.parameters.ownerEmail.value' "$MAIN_PARAMS")
export DEPARTMENT=$(jq -r '.parameters.department.value // "Arquitetura de TI"' "$MAIN_PARAMS")

# Variáveis vindas do foundry.parameters (opcional)
if [[ -n "$FOUNDRY_PARAMS" ]]; then
  export FOUNDRY_REGION=$(jq -r '.parameters.foundryRegion.value' "$FOUNDRY_PARAMS")
  export DEPLOY_FOUNDRY="true"
else
  export FOUNDRY_REGION="eastus2"
  export DEPLOY_FOUNDRY="false"
fi

export RG_NAME="rg-${APP_NAME}-extractor-${ENVIRONMENT}"
export FOUNDRY_RG_NAME="${RG_NAME}-foundry"
export DEPLOYMENT_NAME="deploy-$(date +%Y%m%d-%H%M%S)"

# Exporta paths dos parameter files para uso direto pelo provision script
export MAIN_PARAMS_FILE="$MAIN_PARAMS"
export FOUNDRY_PARAMS_FILE="$FOUNDRY_PARAMS"

echo "✓ Parâmetros carregados: app=$APP_NAME env=$ENVIRONMENT region=$PRIMARY_REGION foundry_region=$FOUNDRY_REGION"
