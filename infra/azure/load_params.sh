#!/usr/bin/env bash
# Carrega parâmetros de infra/azure/parameters.json (ou parameters.{env}.json)
# e exporta como variáveis de ambiente para uso nos scripts.
#
# Uso: source infra/azure/load_params.sh [dev|staging|prod]

set -euo pipefail

ENV="${1:-dev}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

PARAMS_FILE="${SCRIPT_DIR}/parameters.${ENV}.json"
if [[ ! -f "$PARAMS_FILE" ]]; then
  PARAMS_FILE="${SCRIPT_DIR}/parameters.json"
fi

if [[ ! -f "$PARAMS_FILE" ]]; then
  echo "ERRO: parameters.json não encontrado. Copie parameters.example.json e ajuste." >&2
  return 1 2>/dev/null || exit 1
fi

if ! command -v jq >/dev/null 2>&1; then
  echo "ERRO: jq não instalado. Rode: brew install jq" >&2
  return 1 2>/dev/null || exit 1
fi

export APP_NAME=$(jq -r '.parameters.appName.value' "$PARAMS_FILE")
export ENVIRONMENT="$ENV"
export PRIMARY_REGION=$(jq -r '.parameters.primaryRegion.value' "$PARAMS_FILE")
export FOUNDRY_REGION=$(jq -r '.parameters.foundryRegion.value' "$PARAMS_FILE")
export OWNER_EMAIL=$(jq -r '.parameters.ownerEmail.value' "$PARAMS_FILE")
export DEPARTMENT=$(jq -r '.parameters.department.value // "Arquitetura de TI"' "$PARAMS_FILE")
export DEPLOY_FOUNDRY=$(jq -r '.parameters.deployFoundry.value // true' "$PARAMS_FILE")

export RG_NAME="rg-${APP_NAME}-extractor-${ENVIRONMENT}"
export FOUNDRY_RG_NAME="${RG_NAME}-foundry"
export DEPLOYMENT_NAME="deploy-$(date +%Y%m%d-%H%M%S)"

echo "✓ Parâmetros carregados: app=$APP_NAME env=$ENVIRONMENT region=$PRIMARY_REGION"
