#!/usr/bin/env bash
# ============================================================================
# azure_provision.sh — Orquestra o provisionamento completo de infra Azure
# Autor: Arquitetura de TI — Orizon
# Data:  2026-04-12
#
# ============================================================================
# USO
#   ./scripts/azure/provision.sh <env>                  # infra base
#   ./scripts/azure/provision.sh <env> --with-network   # + Private Endpoints
#
# AMBIENTES
#   O parâmetro <env> define o nome do ambiente nos recursos Azure:
#     dev     → rg-pdfhealth-dev, di-pdfhealth-dev-xxxx, etc.
#     staging → rg-pdfhealth-staging, ...
#     prod    → rg-pdfhealth-prod, ...
#
#   A SUBSCRIPTION é definida pelo az CLI (az account set), NÃO pelo <env>.
#   O script exibe a subscription ativa e pede confirmação antes de executar.
#
# DEPLOY POR SUBSCRIPTION
#   Sandbox (Arquitetura de TI):
#     az account set --subscription "Orizon-Sandbox"
#     ./scripts/azure/provision.sh dev --with-network
#
#   Dev (Produtos Orizon):
#     az account set --subscription "Produtos Orizon"
#     ./scripts/azure/provision.sh dev --with-network
#
#   Prod (Produtos Orizon):
#     az account set --subscription "Produtos Orizon"
#     ./scripts/azure/provision.sh prod --with-network
#
# PARAMETER FILES
#   O script carrega par��metros de infra/azure/:
#     main.parameters.<env>.json    (ou main.parameters.json se não existir)
#     foundry.parameters.<env>.json (ou foundry.parameters.json)
#     network.parameters.<env>.json (ou network.parameters.example.json)
#
#   Para ambientes diferentes na mesma subscription, crie parameter files
#   por ambiente com CIDRs e configs específicas:
#     infra/azure/main.parameters.prod.json
#     infra/azure/network.parameters.prod.json
#
# ETAPAS
#   1. Valida pré-requisitos (az CLI, login, providers)
#   2. Carrega parâmetros
#   3. Cria resource groups (se não existirem)
#   4. Aplica main.bicep (serviços cognitivos, KV, storage, observabilidade)
#   5. Aplica foundry.bicep (AI Foundry — Mistral/GPT, brazilsouth)
#   6. [--with-network] Rede: VNet + Private Endpoints + fecha acesso público
#   7. Escreve .env.azure.<env> local
#
# PARA EQUIPES DE PLATAFORMAS / TELECOM
#   Consulte docs/azure/07_NETWORK_ISOLATION.md para:
#   - Parâmetros de rede que cada equipe deve preencher
#   - Procedimento para cenário Hub-Spoke
#   - Tabela de DNS Zones necessárias no Hub
#   - Checklist de validação
# ============================================================================

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO_ROOT"

ENV="${1:-dev}"
WITH_NETWORK=0
for arg in "$@"; do
  [[ "$arg" == "--with-network" ]] && WITH_NETWORK=1
done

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

# Lista subscriptions disponíveis e pede confirmação
CURRENT_SUB=$(az account show --query "{name:name, id:id}" -o tsv)
CURRENT_SUB_NAME=$(echo "$CURRENT_SUB" | cut -f1)
CURRENT_SUB_ID=$(echo "$CURRENT_SUB" | cut -f2)

echo
echo "  Subscriptions disponíveis:"
az account list --query "[?state=='Enabled'].{name:name, id:id, current:isDefault}" -o table 2>/dev/null
echo
printf "  Subscription selecionada: ${GREEN}${CURRENT_SUB_NAME}${NC} (${CURRENT_SUB_ID})\n"
printf "  Ambiente: ${GREEN}${ENV}${NC}\n"
echo
read -rp "  Confirma? (s/N) " CONFIRM
if [[ ! "$CONFIRM" =~ ^[sS]$ ]]; then
  echo
  log_info "Para trocar de subscription: az account set --subscription \"<nome>\""
  exit 0
fi
echo
log_ok "Subscription confirmada: $CURRENT_SUB_NAME"

# ------------------------------------------------------------ 2. Parâmetros
log_info "Carregando parâmetros para ambiente: $ENV"
source infra/azure/load_params.sh "$ENV"

if [[ ! -f "$MAIN_PARAMS_FILE" ]]; then
  log_error "main.parameters.json não encontrado. Copie de infra/azure/main.parameters.example.json"
  exit 1
fi
log_info "main params: $MAIN_PARAMS_FILE"
[[ -n "$FOUNDRY_PARAMS_FILE" ]] && log_info "foundry params: $FOUNDRY_PARAMS_FILE"

# Helper: roda 'az deployment group create' com retry automático para o bug
# do az CLI 2.76+ ('content already consumed'). Tenta até 3 vezes.
deploy_bicep() {
  local rg="$1" template="$2" params="$3" name="$4"
  shift 4
  local extra_args=("$@")
  local max_retries=3

  for attempt in $(seq 1 $max_retries); do
    local stderr_file
    stderr_file=$(mktemp)
    local out
    set +e
    out=$(az deployment group create \
      --resource-group "$rg" \
      --template-file "$template" \
      --parameters "@$params" \
      --name "${name}-${attempt}" \
      --query properties.outputs \
      -o json \
      "${extra_args[@]}" 2>"$stderr_file")
    local rc=$?
    set -e

    if [[ $rc -eq 0 ]]; then
      rm -f "$stderr_file"
      printf '%s' "$out"
      return 0
    fi

    local stderr_content
    stderr_content=$(cat "$stderr_file")
    rm -f "$stderr_file"

    # Bug az CLI 2.76+: 'content already consumed' é erro transiente
    if echo "$stderr_content" | grep -qi "content.*already consumed" && [[ $attempt -lt $max_retries ]]; then
      log_warn "az CLI bug 'content already consumed' — retentando ($attempt/$max_retries)..."
      sleep 5
      continue
    fi

    log_error "Deploy falhou (rc=$rc, tentativa $attempt/$max_retries):"
    echo "$stderr_content" | sed 's/^/    /' >&2
    return $rc
  done
}

# ------------------------------------------------------------ 3. Resource Groups + 4. Serviços
# Se --with-network e os recursos já existem, pula direto para a etapa de rede.
# Detecta via último deployment bem-sucedido no RG.
SKIP_INFRA=0
if [[ "$WITH_NETWORK" == "1" ]]; then
  LAST_DEPLOY=$(az deployment group list -g "$RG_NAME" --query "[?properties.provisioningState=='Succeeded']|[0].name" -o tsv 2>/dev/null || echo "")
  if [[ -n "$LAST_DEPLOY" ]]; then
    log_info "Recursos já existem (último deploy: $LAST_DEPLOY). Pulando para etapa de rede..."
    SKIP_INFRA=1

    # Recupera outputs do último deploy de main.bicep para usar nas etapas de rede
    log_info "Recuperando outputs do deploy existente..."
    MAIN_OUTPUT=$(az deployment group show -g "$RG_NAME" -n "$LAST_DEPLOY" --query properties.outputs -o json 2>/dev/null || echo "{}")
  fi
fi

if [[ "$SKIP_INFRA" == "0" ]]; then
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
fi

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
if [[ "$DEPLOY_FOUNDRY" == "true" && "$SKIP_INFRA" == "0" ]]; then
  log_info "Deploy de Foundry ($FOUNDRY_REGION)..."
  log_warn "Se falhar, rode: ./scripts/azure/deploy_models.sh $ENV"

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
    log_ok "Foundry deployado via Bicep: $FOUNDRY_ACCOUNT"
  else
    log_warn "Foundry Bicep falhou — tentando fallback imperativo (az CLI)..."

    # Fallback: criar account e modelos via az CLI (contorna bugs do Bicep/ARM)
    SUFFIX=$(az group show -n "$RG_NAME" --query "tags.suffix // 'xxxx'" -o tsv 2>/dev/null || echo "xxxx")
    # Derivar sufixo do nome de um recurso existente
    SUFFIX=$(az resource list -g "$RG_NAME" --query "[?type=='Microsoft.CognitiveServices/accounts']|[0].name" -o tsv 2>/dev/null | grep -oE '[a-z0-9]{4}$' || echo "xxxx")
    FOUNDRY_ACCOUNT="fh-${APP_NAME}-${ENVIRONMENT}-${SUFFIX}"

    log_info "  Criando AI Services account: $FOUNDRY_ACCOUNT ($FOUNDRY_REGION)..."
    if az cognitiveservices account create \
        --name "$FOUNDRY_ACCOUNT" \
        --resource-group "$FOUNDRY_RG_NAME" \
        --location "$FOUNDRY_REGION" \
        --kind AIServices --sku S0 \
        --custom-domain "$FOUNDRY_ACCOUNT" \
        --yes --output none 2>&1; then
      log_ok "  Account criado: $FOUNDRY_ACCOUNT"
    else
      log_error "  Falha ao criar account. Rode manualmente."
      FOUNDRY_ACCOUNT=""
      FOUNDRY_ENDPOINT=""
    fi

    if [[ -n "$FOUNDRY_ACCOUNT" ]]; then
      FOUNDRY_ENDPOINT="https://${FOUNDRY_ACCOUNT}.cognitiveservices.azure.com/"

      # Deploy dos modelos da cascata
      # Formato: "deployment_name model_name model_format capacity"
      MODELS=(
        "mistral-large-3|Mistral-Large-3|Mistral AI|10"
        "gpt-4-1|gpt-4.1|OpenAI|10"
        "mistral-medium-2505|mistral-medium-2505|Mistral AI|1"
      )
      for entry in "${MODELS[@]}"; do
        IFS='|' read -r dep_name model_name model_format capacity <<< "$entry"
        log_info "  Deployando modelo: $dep_name ($model_format)..."
        if az cognitiveservices account deployment create \
            --name "$FOUNDRY_ACCOUNT" \
            --resource-group "$FOUNDRY_RG_NAME" \
            --deployment-name "$dep_name" \
            --model-name "$model_name" \
            --model-version 1 \
            --model-format "$model_format" \
            --sku-name GlobalStandard \
            --sku-capacity "$capacity" \
            --output none 2>&1; then
          log_ok "  $dep_name deployado"
        else
          log_warn "  $dep_name falhou — pode requerer Marketplace subscription"
        fi
      done

      # RBAC: Cognitive Services OpenAI User para a Managed Identity
      OPENAI_USER_ROLE="5e0bd9bd-7b93-4f28-af87-19fc36ad61bd"
      FOUNDRY_ID=$(az cognitiveservices account show -n "$FOUNDRY_ACCOUNT" -g "$FOUNDRY_RG_NAME" --query id -o tsv 2>/dev/null)
      if [[ -n "$FOUNDRY_ID" ]]; then
        az role assignment create \
          --assignee-object-id "$MI_PRINCIPAL_ID" \
          --assignee-principal-type ServicePrincipal \
          --role "$OPENAI_USER_ROLE" \
          --scope "$FOUNDRY_ID" \
          --output none 2>/dev/null || true
        log_ok "  RBAC atribuido"
      fi
    fi
  fi
fi

# Quando skip, resolver Foundry account/endpoint a partir dos recursos existentes
if [[ "$SKIP_INFRA" == "1" ]]; then
  FOUNDRY_ACCOUNT=$(az cognitiveservices account list -g "$FOUNDRY_RG_NAME" --query "[?kind=='AIServices']|[0].name" -o tsv 2>/dev/null || echo "")
  if [[ -n "$FOUNDRY_ACCOUNT" ]]; then
    FOUNDRY_ENDPOINT=$(az cognitiveservices account show -n "$FOUNDRY_ACCOUNT" -g "$FOUNDRY_RG_NAME" --query "properties.endpoint" -o tsv 2>/dev/null || echo "")
    FOUNDRY_ID=$(az cognitiveservices account show -n "$FOUNDRY_ACCOUNT" -g "$FOUNDRY_RG_NAME" --query id -o tsv 2>/dev/null || echo "")
    log_ok "Foundry existente: $FOUNDRY_ACCOUNT ($FOUNDRY_ENDPOINT)"
  fi
fi

# ------------------------------------------------------------ 6. Rede + Private Endpoints (opcional)
if [[ "$WITH_NETWORK" == "1" ]]; then
  NETWORK_PARAMS=$(resolve_params_file "network.parameters" 2>/dev/null || echo "")
  if [[ -z "$NETWORK_PARAMS" ]]; then
    NETWORK_PARAMS="infra/azure/network.parameters.example.json"
    log_warn "network.parameters.json não encontrado — usando example como base"
  fi

  log_info "[6a] Deploy de rede (VNet + subnet + DNS zones)..."
  set +e
  NETWORK_OUTPUT=$(deploy_bicep \
    "$RG_NAME" \
    "infra/azure/network.bicep" \
    "$NETWORK_PARAMS" \
    "${DEPLOYMENT_NAME}-network" \
    --parameters appName="$APP_NAME" environment="$ENVIRONMENT" ownerEmail="$OWNER_EMAIL")
  NETWORK_RC=$?
  set -e

  if [[ $NETWORK_RC -eq 0 ]]; then
    SUBNET_PE_ID=$(echo "$NETWORK_OUTPUT" | jq -r '.subnetPeId.value')
    DNS_ZONE_COGNITIVE=$(echo "$NETWORK_OUTPUT" | jq -r '.dnsZoneIdCognitive.value')
    DNS_ZONE_KEYVAULT=$(echo "$NETWORK_OUTPUT" | jq -r '.dnsZoneIdKeyVault.value')
    DNS_ZONE_BLOB=$(echo "$NETWORK_OUTPUT" | jq -r '.dnsZoneIdBlob.value')
    log_ok "Rede deployada (subnet=$SUBNET_PE_ID)"
  else
    log_error "Deploy de rede falhou"
    SUBNET_PE_ID=""
  fi

  if [[ -n "$SUBNET_PE_ID" ]]; then
    # Obter IDs dos recursos para os Private Endpoints
    DOC_INTEL_ID=$(echo "$MAIN_OUTPUT" | jq -r '.docIntelId.value')
    LANGUAGE_ID=$(echo "$MAIN_OUTPUT"  | jq -r '.languageId.value')
    VISION_ID=$(echo "$MAIN_OUTPUT"    | jq -r '.visionId.value')
    KEY_VAULT_ID=$(echo "$MAIN_OUTPUT" | jq -r '.keyVaultId.value')
    STORAGE_ID=$(echo "$MAIN_OUTPUT"   | jq -r '.storageId.value')
    FOUNDRY_RES_ID="${FOUNDRY_ID:-}"

    log_info "[6b] Deploy de Private Endpoints..."
    set +e
    deploy_bicep \
      "$RG_NAME" \
      "infra/azure/private-endpoints.bicep" \
      "$NETWORK_PARAMS" \
      "${DEPLOYMENT_NAME}-pe" \
      --parameters \
        appName="$APP_NAME" \
        environment="$ENVIRONMENT" \
        ownerEmail="$OWNER_EMAIL" \
        subnetId="$SUBNET_PE_ID" \
        docIntelId="$DOC_INTEL_ID" \
        languageId="$LANGUAGE_ID" \
        visionId="$VISION_ID" \
        keyVaultId="$KEY_VAULT_ID" \
        storageId="$STORAGE_ID" \
        foundryId="$FOUNDRY_RES_ID" \
        dnsZoneIdCognitive="$DNS_ZONE_COGNITIVE" \
        dnsZoneIdKeyVault="$DNS_ZONE_KEYVAULT" \
        dnsZoneIdBlob="$DNS_ZONE_BLOB"
    PE_RC=$?
    set -e

    if [[ $PE_RC -eq 0 ]]; then
      log_ok "Private Endpoints criados"

      log_info "[6c] Fechando acesso público (disablePublicAccess=true)..."
      set +e
      deploy_bicep \
        "$RG_NAME" \
        "infra/azure/main.bicep" \
        "$MAIN_PARAMS_FILE" \
        "${DEPLOYMENT_NAME}-lockdown" \
        --parameters disablePublicAccess=true
      LOCK_RC=$?
      set -e

      if [[ $LOCK_RC -eq 0 ]]; then
        log_ok "Acesso público desabilitado em todos os serviços"
      else
        log_warn "Falha ao fechar acesso público — rode manualmente com disablePublicAccess=true"
      fi

      # Fechar Foundry também
      if [[ -n "$FOUNDRY_ACCOUNT" && -n "$FOUNDRY_PARAMS_FILE" ]]; then
        set +e
        deploy_bicep \
          "$FOUNDRY_RG_NAME" \
          "infra/azure/foundry.bicep" \
          "$FOUNDRY_PARAMS_FILE" \
          "${DEPLOYMENT_NAME}-foundry-lockdown" \
          --parameters managedIdentityPrincipalId="$MI_PRINCIPAL_ID" disablePublicAccess=true
        set -e
      fi
    else
      log_warn "Private Endpoints falharam — acesso público mantido"
    fi
  fi
else
  log_info "[6] Rede skipped (pass --with-network para habilitar Private Endpoints)"
fi

# ------------------------------------------------------------ 7. .env.azure.<env>
ENV_FILE=".env.azure.${ENV}"
log_info "Escrevendo $ENV_FILE"

cat > "$ENV_FILE" <<EOF
# Gerado por scripts/azure/provision.sh em $(date -u +%Y-%m-%dT%H:%M:%SZ)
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

# Foundry — cascata LLM (brazilsouth, LGPD)
#   mistral-large-3      = principal  (melhor qualidade em extração TISS)
#   gpt-4-1              = fallback   (rápido, bom em JSON estruturado)
#   mistral-medium-2505  = fallback   (custo menor)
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
    1. ./scripts/azure/deploy_models.sh $ENV   (se Foundry falhou)
    2. ./scripts/azure/verify.sh $ENV
    3. ./scripts/azure/smoke_test.sh $ENV
    4. cp $ENV_FILE .env
    5. uvicorn app.main:app --reload --port 5001

EOF
