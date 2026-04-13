#!/usr/bin/env bash
# =============================================================================
# Deploy orquestrado do extract-documents + cliente demo no OpenShift.
# Autor: Arquitetura de TI — Orizon
# Data:  2026-04-12
#
#
# Este script e idempotente e reaplica apenas o que precisa. Voltado ao
# caminho atual em que o Deployment foi criado via OpenShift Web Console
# (nao via kustomize/ArgoCD ainda), portanto usa `oc set env/image` + `oc
# patch` cirurgicos em vez de `oc apply -k`.
#
# ETAPAS
#   1. Garante ObjectBucketClaim extract-documents-pdfs (ODF Ceph RGW)
#   2. Garante secret datadog-creds a partir de .env
#   3. Aplica env vars async + envFrom dos secrets do bucket e datadog
#   4. Aplica labels e annotations de Datadog unified service tagging
#   5. Troca imagem para a tag informada e aguarda rollout
#   6. Opcional: deploya o cliente async-client-demo para validar end-to-end
#
# PRE-REQUISITOS
#   - oc logado no cluster (contexto lab-arquitetura)
#   - .env com DATADOG_KEY (opcional, mas recomendado)
#   - imagem ja no quay: ./scripts/openshift/build-push.sh TAG
#
# USO
#   ./scripts/openshift/deploy.sh <env> <tag> [--with-demo]
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$REPO_ROOT"

ENVIRONMENT="${1:-}"
TAG="${2:-}"
WITH_DEMO=0
for arg in "$@"; do
  [[ "$arg" == "--with-demo" ]] && WITH_DEMO=1
done

err()  { printf '\033[31m[erro]\033[0m %s\n' "$*" >&2; exit 1; }
info() { printf '\033[36m[info]\033[0m %s\n' "$*" >&2; }
ok()   { printf '\033[32m[ ok ]\033[0m %s\n' "$*" >&2; }
warn() { printf '\033[33m[warn]\033[0m %s\n' "$*" >&2; }

[[ -n "$ENVIRONMENT" ]] || err "uso: $0 <env> <tag> [--with-demo]"
[[ -n "$TAG" ]] || err "uso: $0 <env> <tag> [--with-demo]"
[[ "$ENVIRONMENT" =~ ^(dev|hml|prd)$ ]] || err "env invalido: $ENVIRONMENT"

NAMESPACE="lab-arquitetura"  # hoje so dev; hml/prd adicionar mapping
REGISTRY="quay-corp.orizon.com.br/ocpdh_lab-arquitetura"
IMAGE_REF="${REGISTRY}/extract-documents:${TAG}"

# Labels padrao do projeto — permite listar tudo com:
#   oc get all -l app.kubernetes.io/part-of=document-extractor
LABEL_PARTOF="app.kubernetes.io/part-of=document-extractor"
LABEL_MANAGED="app.kubernetes.io/managed-by=script"

oc whoami >/dev/null 2>&1 || err "oc nao esta logado — 'oc login --token=...' primeiro"
oc project "$NAMESPACE" >/dev/null 2>&1 || err "nao e possivel usar o projeto $NAMESPACE"

# ---------------------------------------------------------------------------
# 1. ObjectBucketClaim
# ---------------------------------------------------------------------------
info "[1/6] garantindo ObjectBucketClaim extract-documents-pdfs..."
if oc get obc extract-documents-pdfs >/dev/null 2>&1; then
  PHASE=$(oc get obc extract-documents-pdfs -o jsonpath='{.status.phase}')
  ok "  OBC existe (phase=$PHASE)"
  if [[ "$PHASE" != "Bound" ]]; then
    warn "  OBC nao esta Bound — aguardando 30s..."
    sleep 30
  fi
else
  info "  criando OBC..."
  oc apply -f k8s/base/objectbucketclaim.yaml
  info "  aguardando Bound (timeout 120s)..."
  for i in $(seq 1 24); do
    PHASE=$(oc get obc extract-documents-pdfs -o jsonpath='{.status.phase}' 2>/dev/null || echo "")
    [[ "$PHASE" == "Bound" ]] && break
    sleep 5
  done
  [[ "$PHASE" == "Bound" ]] || err "  OBC nao entrou em Bound"
  ok "  OBC Bound"
fi

# ---------------------------------------------------------------------------
# 2. Secret do Datadog (APENAS em prd — ocppr tem a stack DD, ocpdh nao)
# ---------------------------------------------------------------------------
if [[ "$ENVIRONMENT" == "prd" ]]; then
  info "[2/6] garantindo secret datadog-creds (prd only)..."
  if [[ -f .env ]]; then
    DD_KEY=$(grep '^DATADOG_KEY=' .env 2>/dev/null | cut -d= -f2- || echo "")
  else
    DD_KEY=""
  fi
  if [[ -n "$DD_KEY" ]]; then
    oc create secret generic datadog-creds \
      --from-literal=DD_API_KEY="$DD_KEY" \
      --dry-run=client -o yaml | oc apply -f - >/dev/null
    oc label secret datadog-creds \
      "app.kubernetes.io/name=extract-documents" "app.kubernetes.io/component=observability" \
      "$LABEL_PARTOF" "$LABEL_MANAGED" --overwrite >/dev/null
    ok "  secret datadog-creds ok (key len ${#DD_KEY})"
  else
    warn "  .env sem DATADOG_KEY — secret nao criado (overlay prd marca como optional)"
  fi
else
  info "[2/6] Datadog skipped (env=$ENVIRONMENT, stack DD so existe em prd/ocppr)"
fi

# ---------------------------------------------------------------------------
# 3. Env vars async + envFrom (bucket + datadog)
# ---------------------------------------------------------------------------
info "[3/6] aplicando env vars async + envFrom..."
oc set env deployment/extract-documents \
  MAX_CONCURRENT_JOBS=2 \
  JOB_TTL_SECONDS=300 \
  PDF_OBJECT_TTL_SECONDS=600 \
  MAX_PDF_BYTES=20971520 \
  CALLBACK_TIMEOUT_SECONDS=10 \
  CALLBACK_MAX_RETRIES=3 \
  CALLBACK_ALLOWED_SCHEMES="http,https" \
  S3_VERIFY_SSL=false \
  >/dev/null

oc set env deployment/extract-documents --from=secret/extract-documents-pdfs >/dev/null
oc set env deployment/extract-documents --from=configmap/extract-documents-pdfs >/dev/null

# Datadog env vars + envFrom SO em prd (ver overlay prd pra configuracao
# declarativa equivalente usada pelo ArgoCD / kustomize).
if [[ "$ENVIRONMENT" == "prd" ]]; then
  oc set env deployment/extract-documents \
    DD_SITE=datadoghq.com \
    DD_SERVICE=extract-documents \
    DD_ENV="$ENVIRONMENT" \
    DD_VERSION="$TAG" \
    DD_TRACE_ENABLED=true \
    DD_LOGS_INJECTION=true \
    DD_RUNTIME_METRICS_ENABLED=true \
    DD_TRACE_STARTUP_LOGS=false \
    DD_TRACE_DEBUG=false \
    DD_TRACE_SAMPLE_RATE=1.0 \
    DD_PROFILING_ENABLED=false \
    >/dev/null

  # DD_AGENT_HOST via fieldRef status.hostIP — aponta pro DaemonSet do
  # DD Agent rodando em cada node do cluster ocppr. oc set env nao
  # suporta fieldRef, entao usamos strategic patch.
  oc patch deployment extract-documents --type=strategic -p '{
    "spec":{"template":{"spec":{"containers":[{
      "name":"extract-documents",
      "env":[{"name":"DD_AGENT_HOST","valueFrom":{"fieldRef":{"apiVersion":"v1","fieldPath":"status.hostIP"}}}]
    }]}}}
  }' >/dev/null

  if oc get secret datadog-creds >/dev/null 2>&1; then
    oc set env deployment/extract-documents --from=secret/datadog-creds >/dev/null
  fi
fi
ok "  env aplicadas"

# ---------------------------------------------------------------------------
# 4. Labels + annotations de Datadog unified service tagging
# ---------------------------------------------------------------------------
if [[ "$ENVIRONMENT" == "prd" ]]; then
  info "[4/6] aplicando labels/annotations Datadog (padrao stirling-pdf)..."
  oc patch deployment extract-documents --type=strategic -p '{
    "spec":{"template":{"metadata":{
      "labels":{
        "admission.datadoghq.com/enabled":"true",
        "tags.datadoghq.com/env":"'"$ENVIRONMENT"'",
        "tags.datadoghq.com/service":"extract-documents",
        "tags.datadoghq.com/version":"'"$TAG"'",
        "tags.datadoghq.com/source":"python"
      },
      "annotations":{
        "admission.datadoghq.com/python-lib.version":"v2.20.0",
        "ad.datadoghq.com/extract-documents.logs":"[{\"source\":\"python\",\"service\":\"extract-documents\"}]",
        "ad.datadoghq.com/redis.logs":"[{\"source\":\"redis\",\"service\":\"extract-documents-redis\"}]"
      }
    }}}
  }' >/dev/null
  ok "  labels ok"
else
  info "[4/6] labels/annotations Datadog skipped (env=$ENVIRONMENT)"
fi

# ---------------------------------------------------------------------------
# 5. Imagem + rollout
# ---------------------------------------------------------------------------
info "[5/6] trocando imagem para $IMAGE_REF..."
oc set image deployment/extract-documents extract-documents="$IMAGE_REF" >/dev/null
info "  aguardando rollout (timeout 300s)..."
oc rollout status deployment/extract-documents --timeout=300s
ok "  rollout ok"

# ---------------------------------------------------------------------------
# 6. Cliente demo (opcional)
# ---------------------------------------------------------------------------
if [[ "$WITH_DEMO" == "1" ]]; then
  info "[6/6] deployando async-client-demo..."

  # Credenciais do cliente — usa document-extractor-api por padrao
  CLIENT_ID="${DEMO_CLIENT_ID:-document-extractor-api}"
  CLIENT_SECRET="${DEMO_CLIENT_SECRET:-}"
  if [[ -z "$CLIENT_SECRET" ]]; then
    warn "  DEMO_CLIENT_SECRET nao setado — skipping demo setup"
    warn "  export DEMO_CLIENT_SECRET=... e rode este script novamente"
  else
    DEMO_LABELS=("app.kubernetes.io/name=async-client-demo" "app.kubernetes.io/component=demo" "$LABEL_PARTOF" "$LABEL_MANAGED")

    oc create secret generic async-client-demo-creds \
      --from-literal=CLIENT_ID="$CLIENT_ID" \
      --from-literal=CLIENT_SECRET="$CLIENT_SECRET" \
      --dry-run=client -o yaml | oc apply -f - >/dev/null
    oc label secret async-client-demo-creds "${DEMO_LABELS[@]}" --overwrite >/dev/null

    # Script + PDF como configmaps (sem apply, pra evitar overflow de
    # annotation last-applied em binary data do PDF)
    oc delete configmap async-client-demo-script --ignore-not-found >/dev/null
    oc create configmap async-client-demo-script \
      --from-file=client_async_demo.py=scripts/testing/client_async_demo.py >/dev/null
    oc label configmap async-client-demo-script "${DEMO_LABELS[@]}" --overwrite >/dev/null

    if ! oc get configmap async-client-demo-pdf >/dev/null 2>&1; then
      # Usa o menor PDF do regression set
      SMALL_PDF=$(ls -S tests/regression/inputs/*.pdf 2>/dev/null | tail -1)
      [[ -f "$SMALL_PDF" ]] || err "  sem PDFs de amostra em tests/regression/inputs/"
      oc create configmap async-client-demo-pdf \
        --from-file=sample.pdf="$SMALL_PDF" >/dev/null
      oc label configmap async-client-demo-pdf "${DEMO_LABELS[@]}" --overwrite >/dev/null
      ok "  configmap pdf criado (sample=$SMALL_PDF)"
    fi

    oc apply -f k8s/samples/async-client-demo.yaml >/dev/null
    # Garante que o configmap do script nao foi sobrescrito pelo apply
    # (manifest tem placeholder)
    oc delete configmap async-client-demo-script --ignore-not-found >/dev/null
    oc create configmap async-client-demo-script \
      --from-file=client_async_demo.py=scripts/testing/client_async_demo.py >/dev/null
    oc label configmap async-client-demo-script "${DEMO_LABELS[@]}" --overwrite >/dev/null
    oc rollout restart deployment/async-client-demo >/dev/null
    oc rollout status deployment/async-client-demo --timeout=180s
    ok "  demo rodando"
    info "  logs: oc logs -f deployment/async-client-demo"
  fi
else
  info "[6/6] skipping cliente demo (pass --with-demo para habilitar)"
fi

printf '\n'
ok "deploy concluido — image=$IMAGE_REF env=$ENVIRONMENT"
info "sanity:"
info "  oc get all -l app.kubernetes.io/part-of=document-extractor"
info "  oc logs deployment/extract-documents -c extract-documents --tail=20"
info "  curl -sS https://pdf-extractor-lab-arquitetura-${ENVIRONMENT}-apicast-staging.api.ocpdh.orizon.com.br/health -H 'Authorization: Bearer \$TOKEN'"
