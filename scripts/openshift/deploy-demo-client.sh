#!/usr/bin/env bash
# =============================================================================
# Deploy do async-client-demo — cliente webhook para testes end-to-end.
# Autor: Arquitetura de TI — Orizon
# Data:  2026-04-12
#
#
# Roda um pod no OpenShift que submete PDFs via POST /api/extract/async e
# recebe o resultado via callback HTTP assinado (HMAC-SHA256). Util para
# validar o fluxo async ponta a ponta sem depender de um cliente externo.
#
# O pod usa imagem Python UBI9 do registry interno do OpenShift e monta:
#   - scripts/testing/client_async_demo.py via ConfigMap
#   - um PDF de teste via ConfigMap
#   - credenciais OIDC via Secret
#
# PRE-REQUISITOS
#   - oc logado no cluster
#   - .env.loadtest com CLIENTS (usa o primeiro client da lista)
#     OU exportar CLIENT_ID e CLIENT_SECRET antes de rodar
#
# USO
#   ./scripts/openshift/deploy-demo-client.sh              # deploy/atualiza
#   ./scripts/openshift/deploy-demo-client.sh --logs       # deploy + acompanha logs
#   ./scripts/openshift/deploy-demo-client.sh --teardown   # remove tudo
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$REPO_ROOT"

NAMESPACE="${NAMESPACE:-lab-arquitetura}"
FOLLOW_LOGS=0
TEARDOWN=0

# Labels padrao do projeto — permite listar tudo com:
#   oc get all -l app.kubernetes.io/part-of=document-extractor
LABEL_PARTOF="app.kubernetes.io/part-of=document-extractor"
LABEL_COMPONENT="app.kubernetes.io/component=demo"
LABEL_MANAGED="app.kubernetes.io/managed-by=script"
LABEL_NAME="app.kubernetes.io/name=async-client-demo"

for arg in "$@"; do
  case "$arg" in
    --logs)     FOLLOW_LOGS=1 ;;
    --teardown) TEARDOWN=1 ;;
  esac
done

err()  { printf '\033[31m[erro]\033[0m %s\n' "$*" >&2; exit 1; }
info() { printf '\033[36m[info]\033[0m %s\n' "$*" >&2; }
ok()   { printf '\033[32m[ ok ]\033[0m %s\n' "$*" >&2; }
warn() { printf '\033[33m[warn]\033[0m %s\n' "$*" >&2; }

oc whoami >/dev/null 2>&1 || err "oc nao esta logado — 'oc login --token=...' primeiro"
oc project "$NAMESPACE" >/dev/null 2>&1 || err "nao e possivel usar o projeto $NAMESPACE"

# ---------------------------------------------------------------------------
# Teardown
# ---------------------------------------------------------------------------
if [[ "$TEARDOWN" == "1" ]]; then
  info "removendo async-client-demo..."
  oc delete -f k8s/samples/async-client-demo.yaml --ignore-not-found -n "$NAMESPACE" 2>/dev/null
  oc delete configmap async-client-demo-script async-client-demo-pdf --ignore-not-found -n "$NAMESPACE" 2>/dev/null
  oc delete secret async-client-demo-creds --ignore-not-found -n "$NAMESPACE" 2>/dev/null
  ok "async-client-demo removido"
  exit 0
fi

# ---------------------------------------------------------------------------
# Resolve credentials
# ---------------------------------------------------------------------------
if [[ -z "${CLIENT_ID:-}" ]] || [[ -z "${CLIENT_SECRET:-}" ]]; then
  LOADTEST_ENV="${REPO_ROOT}/.env.loadtest"
  if [[ -f "$LOADTEST_ENV" ]]; then
    # Pega o primeiro client do .env.loadtest
    CLIENTS_RAW=$(grep '^CLIENTS=' "$LOADTEST_ENV" | cut -d= -f2-)
    FIRST_PAIR="${CLIENTS_RAW%%,*}"
    CLIENT_ID="${FIRST_PAIR%%:*}"
    CLIENT_SECRET="${FIRST_PAIR#*:}"
    info "credenciais lidas de .env.loadtest (client=$CLIENT_ID)"
  fi
fi

[[ -n "${CLIENT_ID:-}" ]]     || err "CLIENT_ID nao definido. Exporte ou crie .env.loadtest"
[[ -n "${CLIENT_SECRET:-}" ]] || err "CLIENT_SECRET nao definido. Exporte ou crie .env.loadtest"

# ---------------------------------------------------------------------------
# 1. Secret
# ---------------------------------------------------------------------------
info "[1/4] secret async-client-demo-creds..."
oc create secret generic async-client-demo-creds \
  --from-literal=CLIENT_ID="$CLIENT_ID" \
  --from-literal=CLIENT_SECRET="$CLIENT_SECRET" \
  --dry-run=client -o yaml | oc apply -n "$NAMESPACE" -f - >/dev/null
oc label secret async-client-demo-creds \
  "$LABEL_NAME" "$LABEL_COMPONENT" "$LABEL_PARTOF" "$LABEL_MANAGED" \
  --overwrite -n "$NAMESPACE" >/dev/null
ok "  secret ok (client=$CLIENT_ID)"

# ---------------------------------------------------------------------------
# 2. ConfigMap — script Python
# ---------------------------------------------------------------------------
info "[2/4] configmap async-client-demo-script..."
SCRIPT_FILE="scripts/testing/client_async_demo.py"
[[ -f "$SCRIPT_FILE" ]] || err "script nao encontrado: $SCRIPT_FILE"
oc create configmap async-client-demo-script \
  --from-file=client_async_demo.py="$SCRIPT_FILE" \
  --dry-run=client -o yaml | oc apply -n "$NAMESPACE" -f - >/dev/null
oc label configmap async-client-demo-script \
  "$LABEL_NAME" "$LABEL_COMPONENT" "$LABEL_PARTOF" "$LABEL_MANAGED" \
  --overwrite -n "$NAMESPACE" >/dev/null
ok "  script ok"

# ---------------------------------------------------------------------------
# 3. ConfigMap — PDF de teste
# ---------------------------------------------------------------------------
info "[3/4] configmap async-client-demo-pdf..."
if oc get configmap async-client-demo-pdf -n "$NAMESPACE" >/dev/null 2>&1; then
  ok "  pdf ja existe (reutilizando)"
else
  # Seleciona o menor PDF do regression set (ConfigMap tem limite de 1MiB)
  SMALL_PDF=$(ls -S tests/regression/inputs/*.pdf 2>/dev/null | tail -1)
  [[ -f "$SMALL_PDF" ]] || err "sem PDFs de amostra em tests/regression/inputs/"
  SIZE=$(wc -c < "$SMALL_PDF" | tr -d ' ')
  oc create configmap async-client-demo-pdf \
    --from-file=sample.pdf="$SMALL_PDF" \
    -n "$NAMESPACE" >/dev/null
  oc label configmap async-client-demo-pdf \
    "$LABEL_NAME" "$LABEL_COMPONENT" "$LABEL_PARTOF" "$LABEL_MANAGED" \
    --overwrite -n "$NAMESPACE" >/dev/null
  ok "  pdf ok ($(basename "$SMALL_PDF"), ${SIZE} bytes)"
fi

# ---------------------------------------------------------------------------
# 4. Deployment + Service
# ---------------------------------------------------------------------------
info "[4/4] deployment + service..."
oc apply -f k8s/samples/async-client-demo.yaml -n "$NAMESPACE" >/dev/null

# Garante que o script real esta montado (manifest contem placeholder)
oc create configmap async-client-demo-script \
  --from-file=client_async_demo.py="$SCRIPT_FILE" \
  --dry-run=client -o yaml | oc apply -n "$NAMESPACE" -f - >/dev/null
oc label configmap async-client-demo-script \
  "$LABEL_NAME" "$LABEL_COMPONENT" "$LABEL_PARTOF" "$LABEL_MANAGED" \
  --overwrite -n "$NAMESPACE" >/dev/null

oc rollout restart deployment/async-client-demo -n "$NAMESPACE" >/dev/null
info "  aguardando rollout (timeout 180s)..."
oc rollout status deployment/async-client-demo -n "$NAMESPACE" --timeout=180s
ok "  deployment rodando"

# ---------------------------------------------------------------------------
# Done
# ---------------------------------------------------------------------------
echo ""
ok "async-client-demo deployado em $NAMESPACE"
info ""
info "comandos uteis:"
info "  oc logs -f deployment/async-client-demo -n $NAMESPACE"
info "  oc rollout restart deployment/async-client-demo -n $NAMESPACE"
info "  ./scripts/openshift/deploy-demo-client.sh --teardown"
echo ""

if [[ "$FOLLOW_LOGS" == "1" ]]; then
  info "acompanhando logs (Ctrl+C para sair)..."
  echo ""
  oc logs -f deployment/async-client-demo -n "$NAMESPACE"
fi
