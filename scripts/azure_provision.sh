#!/usr/bin/env bash
# ============================================================================
# azure_provision.sh — Orquestra o provisionamento completo de infra Azure
# ============================================================================
# Uso: ./scripts/azure_provision.sh [dev|staging|prod]
#
# Executa, em ordem:
#   1. Valida pré-requisitos (az CLI, login, providers)
#   2. Carrega parâmetros
#   3. Cria resource groups
#   4. Aplica main.bicep (infra primária em Brazil South)
#   5. Aplica foundry.bicep (Foundry em East US 2)
#   6. Escreve .env.azure.<env> local
#   7. Imprime resumo
# ============================================================================

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

ENV="${1:-dev}"

# Cores
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

log_info()  { echo -e "${BLUE}ℹ${NC} $*"; }
log_ok()    { echo -e "${GREEN}✓${NC} $*"; }
log_warn()  { echo -e "${YELLOW}⚠${NC} $*"; }
log_error() { echo -e "${RED}✗${NC} $*" >&2; }

# ------------------------------------------------------------ 1. Pré-requisitos
log_info "Validando pré-requisitos..."

command -v az >/dev/null 2>&1 || { log_error "az CLI não instalado"; exit 1; }
command -v jq >/dev/null 2>&1 || { log_error "jq não instalado"; exit 1; }

if ! az account show >/dev/null 2>&1; then
  log_error "Não logado no Azure. Rode: az login"
  exit 1
fi

SUBSCRIPTION=$(az account show --query name -o tsv)
log_ok "Logado em: $SUBSCRIPTION"

# ------------------------------------------------------------ 2. Parâmetros
log_info "Carregando parâmetros para ambiente: $ENV"
source infra/azure/load_params.sh "$ENV"

if [[ ! -f "$MAIN_PARAMS_FILE" ]]; then
  log_error "main.parameters.json não encontrado. Copie de infra/azure/main.parameters.example.json"
  exit 1
fi
log_info "main params: $MAIN_PARAMS_FILE"
[[ -n "$FOUNDRY_PARAMS_FILE" ]] && log_info "foundry params: $FOUNDRY_PARAMS_FILE"

# Helper: roda 'az deployment group create' com captura limpa de erro
# (contorna bug do az CLI 2.76.0 'content already consumed')
deploy_bicep() {
  local rg="$1" template="$2" params="$3" name="$4"
  shift 4
  local extra_args=("$@")

  local stderr_file
  stderr_file=$(mktemp)
  local out
  set +e
  out=$(az deployment group create \
    --resource-group "$rg" \
    --template-file "$template" \
    --parameters "@$params" \
    --name "$name" \
    --query properties.outputs \
    -o json \
    "${extra_args[@]}" 2>"$stderr_file")
  local rc=$?
  set -e

  if [[ $rc -ne 0 ]]; then
    log_error "Deploy falhou (rc=$rc). Erro do az CLI:"
    sed 's/^/    /' "$stderr_file" >&2
    rm -f "$stderr_file"
    return $rc
  fi
  rm -f "$stderr_file"
  printf '%s' "$out"
  return 0
}

# ------------------------------------------------------------ 3. Resource Groups
log_info "Criando resource group principal: $RG_NAME ($PRIMARY_REGION)"
az group create \
  --name "$RG_NAME" \
  --location "$PRIMARY_REGION" \
  --tags app="$APP_NAME" env="$ENVIRONMENT" owner="$OWNER_EMAIL" department="$DEPARTMENT" managedBy=bicep \
  --output none
log_ok "Resource group criado: $RG_NAME"

if [[ "$DEPLOY_FOUNDRY" == "true" ]]; then
  log_info "Criando resource group Foundry: $FOUNDRY_RG_NAME ($FOUNDRY_REGION)"
  az group create \
    --name "$FOUNDRY_RG_NAME" \
    --location "$FOUNDRY_REGION" \
    --tags app="$APP_NAME" env="$ENVIRONMENT" owner="$OWNER_EMAIL" department="$DEPARTMENT" managedBy=bicep \
    --output none
  log_ok "Resource group Foundry criado"
fi

# ------------------------------------------------------------ 4. Deploy main
log_info "Deploy de infra primária (Bicep)..."
MAIN_OUTPUT=$(deploy_bicep \
  "$RG_NAME" \
  "infra/azure/main.bicep" \
  "$MAIN_PARAMS_FILE" \
  "$DEPLOYMENT_NAME") || exit 1

log_ok "Infra primária deployada"

SUBSCRIPTION_ID=$(echo "$MAIN_OUTPUT"      | jq -r '.subscriptionId.value')
MI_CLIENT_ID=$(echo "$MAIN_OUTPUT"         | jq -r '.managedIdentityClientId.value')
MI_PRINCIPAL_ID=$(echo "$MAIN_OUTPUT"      | jq -r '.managedIdentityPrincipalId.value')
MI_RESOURCE_ID=$(echo "$MAIN_OUTPUT"       | jq -r '.managedIdentityId.value')
DOC_INTEL_ENDPOINT=$(echo "$MAIN_OUTPUT"   | jq -r '.docIntelEndpoint.value')
LANGUAGE_ENDPOINT=$(echo "$MAIN_OUTPUT"    | jq -r '.languageEndpoint.value')
VISION_ENDPOINT=$(echo "$MAIN_OUTPUT"      | jq -r '.visionEndpoint.value')
KV_URI=$(echo "$MAIN_OUTPUT"               | jq -r '.keyVaultUri.value')
KV_NAME=$(echo "$MAIN_OUTPUT"              | jq -r '.keyVaultName.value')
STORAGE_ACCOUNT=$(echo "$MAIN_OUTPUT"      | jq -r '.storageAccountName.value')
BLOB_CONTAINER=$(echo "$MAIN_OUTPUT"       | jq -r '.blobContainerName.value')
APPINSIGHTS_CONN=$(echo "$MAIN_OUTPUT"     | jq -r '.appInsightsConnectionString.value')

# ------------------------------------------------------------ 5. Deploy Foundry
if [[ "$DEPLOY_FOUNDRY" == "true" ]]; then
  log_info "Deploy de Foundry (East US 2)..."
  log_warn "Claude models exigem Marketplace subscription. Se falhar, rode:"
  log_warn "  ./scripts/azure_deploy_models.sh $ENV"

  set +e
  FOUNDRY_OUTPUT=$(deploy_bicep \
    "$FOUNDRY_RG_NAME" \
    "infra/azure/foundry.bicep" \
    "$FOUNDRY_PARAMS_FILE" \
    "${DEPLOYMENT_NAME}-foundry" \
    --parameters managedIdentityPrincipalId="$MI_PRINCIPAL_ID")
  FOUNDRY_RC=$?
  set -e

  if [[ $FOUNDRY_RC -eq 0 ]]; then
    FOUNDRY_ACCOUNT=$(echo "$FOUNDRY_OUTPUT" | jq -r '.foundryAccountName.value')
    FOUNDRY_ENDPOINT=$(echo "$FOUNDRY_OUTPUT" | jq -r '.foundryEndpoint.value')
    log_ok "Foundry deployado: $FOUNDRY_ACCOUNT"
  else
    log_warn "Foundry Bicep falhou. Provavelmente Marketplace ainda não subscrito."
    log_warn "Continuando — rode './scripts/azure_deploy_models.sh $ENV' depois."
    FOUNDRY_ACCOUNT=""
    FOUNDRY_ENDPOINT=""
  fi
fi

# ------------------------------------------------------------ 6. .env.azure.<env>
ENV_FILE=".env.azure.${ENV}"
log_info "Escrevendo $ENV_FILE"

cat > "$ENV_FILE" <<EOF
# Gerado por scripts/azure_provision.sh em $(date -u +%Y-%m-%dT%H:%M:%SZ)
# NÃO commitar este arquivo.

PROVIDER=azure

# Subscription (usado por integracoes como Azure Cost Management)
AZURE_SUBSCRIPTION_ID=$SUBSCRIPTION_ID

# Managed Identity
AZURE_CLIENT_ID=$MI_CLIENT_ID
AZURE_MANAGED_IDENTITY_RESOURCE_ID=$MI_RESOURCE_ID

# Cognitive Services endpoints (sem keys — auth via Managed Identity)
AZURE_DOC_INTEL_ENDPOINT=$DOC_INTEL_ENDPOINT
AZURE_LANGUAGE_ENDPOINT=$LANGUAGE_ENDPOINT
AZURE_VISION_ENDPOINT=$VISION_ENDPOINT

# Storage
AZURE_STORAGE_ACCOUNT=$STORAGE_ACCOUNT
AZURE_BLOB_CONTAINER=$BLOB_CONTAINER

# Key Vault
AZURE_KEY_VAULT_URI=$KV_URI
AZURE_KEY_VAULT_NAME=$KV_NAME

# Application Insights
APPLICATIONINSIGHTS_CONNECTION_STRING=$APPINSIGHTS_CONN

# Foundry — cascata OpenAI (Claude bloqueado em subs MSDN/DevTest)
# Equivale ao BEDROCK_MODELS legado:
#   gpt-4-1    = primário  (rápido, barato, excelente em JSON)
#   gpt-5      = fallback  (raciocínio profundo para casos ambíguos)
#   gpt-5-mini = fallback  (meio-termo de custo/latência)
AZURE_FOUNDRY_RESOURCE=$FOUNDRY_ACCOUNT
AZURE_FOUNDRY_ENDPOINT=$FOUNDRY_ENDPOINT
FOUNDRY_MODELS=mistral-large-3,gpt-4-1,mistral-medium-2505
FOUNDRY_PRIMARY_MODEL=mistral-large-3

# Compat (legado)
ANTHROPIC_FOUNDRY_RESOURCE=$FOUNDRY_ACCOUNT

# Feature flags
USE_DOC_INTELLIGENCE=true
USE_VISION_OCR=true
USE_HEALTH_ANALYTICS=true

# Azure Cost Management (opcional — Fase 2 do dashboard)
# Habilita o KPI "Custo Azure real" + rateio por cliente no /estatisticas.
# RBAC ja aplicado pelo main.bicep (Cost Management Reader na subscription).
# Basta setar AZURE_COST_MANAGEMENT_ENABLED=true apos validar o deploy.
AZURE_COST_MANAGEMENT_ENABLED=false
AZURE_COST_RESOURCE_GROUPS=$RG_NAME,$FOUNDRY_RG_NAME
AZURE_COST_CACHE_SECONDS=21600
AZURE_COST_STALE_SECONDS=43200
EOF

log_ok "$ENV_FILE escrito"

# Garante que está no .gitignore
if ! grep -qxF "$ENV_FILE" .gitignore 2>/dev/null; then
  echo "$ENV_FILE" >> .gitignore
  log_ok "$ENV_FILE adicionado ao .gitignore"
fi

# ------------------------------------------------------------ 7. Sumário
cat <<EOF

${GREEN}══════════════════════════════════════════════════════════════${NC}
  ${GREEN}✓ Provisionamento concluído${NC}
${GREEN}══════════════════════════════════════════════════════════════${NC}

  Resource Group:       $RG_NAME
  Foundry RG:           $FOUNDRY_RG_NAME
  Managed Identity:     $MI_CLIENT_ID
  Document Intelligence: $DOC_INTEL_ENDPOINT
  Language:             $LANGUAGE_ENDPOINT
  Vision:               $VISION_ENDPOINT
  Key Vault:            $KV_URI
  Storage:              $STORAGE_ACCOUNT
  Foundry:              ${FOUNDRY_ENDPOINT:-<pendente>}

  Próximos passos:
    1. ./scripts/azure_deploy_models.sh $ENV   (se Foundry falhou)
    2. ./scripts/azure_verify.sh $ENV
    3. ./scripts/azure_smoke_test.sh $ENV
    4. cp $ENV_FILE .env
    5. uvicorn app.main:app --reload --port 5001

EOF
