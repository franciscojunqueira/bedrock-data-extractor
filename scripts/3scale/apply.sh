#!/usr/bin/env bash
# =============================================================================
# 3scale — aplicacao imperativa da config do Product pdf-extractor
# =============================================================================
#
# Fallback caso o 3scale Operator nao esteja instalado no cluster do ambiente
# alvo. Reproduz a config declarativa de threescale/base + overlay via API
# Account Management (curl), de forma idempotente.
#
# Usa o mesmo contrato dos overlays: le variaveis via arquivo .env por ambiente.
#
# USO:
#   ./scripts/3scale/apply.sh <env> <comando>
#
# ENV:
#   dev | hml | prd
#
# COMANDOS:
#   plan        Mostra o que seria feito (diff contra estado atual)
#   apply       Cria/atualiza Product + Backend + mapping rules + plans
#   promote     Promove sandbox->production
#   test        Cria application de teste e roda smoke test via APIcast
#   delete      Remove o Product (destrutivo — exige --yes)
#
# CONFIG POR AMBIENTE:
#   scripts/3scale/env.<env>.sh  (gitignored, template em env.example.sh)
#
# Exemplo:
#   cp scripts/3scale/env.example.sh scripts/3scale/env.dev.sh
#   vim scripts/3scale/env.dev.sh        # preencher admin URL, token, OIDC
#   ./scripts/3scale/apply.sh dev plan
#   ./scripts/3scale/apply.sh dev apply
#   ./scripts/3scale/apply.sh dev promote
#   ./scripts/3scale/apply.sh dev test
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENVIRONMENT="${1:-}"
COMMAND="${2:-}"

err()  { printf '\033[31m[erro]\033[0m %s\n' "$*" >&2; exit 1; }
info() { printf '\033[36m[info]\033[0m %s\n' "$*"; }
ok()   { printf '\033[32m[ ok ]\033[0m %s\n' "$*"; }
warn() { printf '\033[33m[warn]\033[0m %s\n' "$*"; }

[[ -n "$ENVIRONMENT" ]] || err "uso: $0 <dev|hml|prd> <comando>"
[[ -n "$COMMAND"     ]] || err "uso: $0 <env> <plan|apply|promote|test|delete>"
[[ "$ENVIRONMENT" =~ ^(dev|hml|prd)$ ]] || err "env invalido: $ENVIRONMENT"

ENV_FILE="$SCRIPT_DIR/env.$ENVIRONMENT.sh"
[[ -f "$ENV_FILE" ]] || err "falta arquivo de config: $ENV_FILE (copiar de env.example.sh)"
# shellcheck disable=SC1090
source "$ENV_FILE"

: "${THREESCALE_ADMIN_URL:?variavel nao definida em $ENV_FILE}"
: "${THREESCALE_TOKEN:?variavel nao definida em $ENV_FILE}"
: "${BACKEND_PRIVATE_URL:?variavel nao definida em $ENV_FILE}"
: "${OIDC_ISSUER_ENDPOINT:?variavel nao definida em $ENV_FILE}"

PRODUCT_NAME="${PRODUCT_NAME:-pdf-extractor}"
PRODUCT_SYSTEM_NAME="${PRODUCT_SYSTEM_NAME:-pdf_extractor}"
BACKEND_NAME="${BACKEND_NAME:-pdf-extractor-backend}"
BACKEND_SYSTEM_NAME="${BACKEND_SYSTEM_NAME:-pdf_extractor_backend}"
PLAN_NAME="${PLAN_NAME:-Basic}"
PLAN_SYSTEM_NAME="${PLAN_SYSTEM_NAME:-basic}"

API_BASE="${THREESCALE_ADMIN_URL%/}"

# ----- helpers HTTP ----------------------------------------------------------
_curl() {
  local method="$1"; shift
  local path="$1"; shift
  curl -sS --fail-with-body -X "$method" \
    "${API_BASE}${path}" \
    --data-urlencode "access_token=${THREESCALE_TOKEN}" \
    "$@"
}

_curl_ok() {
  local method="$1" path="$2"; shift 2
  curl -sS -o /tmp/3scale.out -w "%{http_code}" -X "$method" \
    "${API_BASE}${path}" \
    --data-urlencode "access_token=${THREESCALE_TOKEN}" \
    "$@"
}

jq_or_python() {
  if command -v jq >/dev/null; then jq "$@"; else python3 -c "
import sys,json
d=json.load(sys.stdin)
import re
q=sys.argv[1]
# suporta apenas .a.b.c e .a[0].b — suficiente para este script
parts=re.findall(r'\\.([a-zA-Z_][a-zA-Z0-9_]*)|\\[(\\d+)\\]', q)
cur=d
for k,i in parts:
    if k: cur=cur.get(k) if isinstance(cur,dict) else None
    elif i: cur=cur[int(i)] if isinstance(cur,list) and int(i)<len(cur) else None
    if cur is None: break
print(cur if cur is not None else '')
" "$@"
  fi
}

# ----- idempotent upserts ----------------------------------------------------
find_product_id() {
  _curl GET "/admin/api/services.json" \
    | python3 -c "
import sys,json
for s in json.load(sys.stdin).get('services',[]):
    svc=s['service']
    if svc.get('system_name')=='$PRODUCT_SYSTEM_NAME':
        print(svc['id']); break
"
}

find_backend_id() {
  _curl GET "/admin/api/backend_apis.json" \
    | python3 -c "
import sys,json
for b in json.load(sys.stdin).get('backend_apis',[]):
    api=b['backend_api']
    if api.get('system_name')=='$BACKEND_SYSTEM_NAME':
        print(api['id']); break
"
}

ensure_backend() {
  local bid; bid=$(find_backend_id || true)
  if [[ -n "$bid" ]]; then
    info "backend existe (id=$bid) — atualizando private_endpoint"
    _curl PUT "/admin/api/backend_apis/${bid}.json" \
      --data-urlencode "name=$BACKEND_NAME" \
      --data-urlencode "private_endpoint=$BACKEND_PRIVATE_URL" >/dev/null
  else
    info "criando backend $BACKEND_NAME"
    bid=$(_curl POST "/admin/api/backend_apis.json" \
      --data-urlencode "name=$BACKEND_NAME" \
      --data-urlencode "system_name=$BACKEND_SYSTEM_NAME" \
      --data-urlencode "private_endpoint=$BACKEND_PRIVATE_URL" \
      | python3 -c "import sys,json;print(json.load(sys.stdin)['backend_api']['id'])")
  fi
  echo "$bid"
}

ensure_product() {
  local sid; sid=$(find_product_id || true)
  if [[ -n "$sid" ]]; then
    info "product existe (id=$sid)"
  else
    info "criando product $PRODUCT_NAME"
    sid=$(_curl POST "/admin/api/services.json" \
      --data-urlencode "name=$PRODUCT_NAME" \
      --data-urlencode "system_name=$PRODUCT_SYSTEM_NAME" \
      --data-urlencode "backend_version=oidc" \
      --data-urlencode "deployment_option=hosted" \
      | python3 -c "import sys,json;print(json.load(sys.stdin)['service']['id'])")
  fi
  echo "$sid"
}

ensure_backend_usage() {
  local sid="$1" bid="$2"
  local existing
  existing=$(_curl GET "/admin/api/services/$sid/backend_usages.json" \
    | python3 -c "
import sys,json
for u in json.load(sys.stdin):
    bu=u['backend_usage']
    if bu.get('backend_id')==$bid:
        print(bu['id']); break
")
  if [[ -n "$existing" ]]; then
    info "backend_usage ja vincula backend=$bid ao product=$sid"
  else
    info "vinculando backend=$bid ao product=$sid em path=/"
    _curl POST "/admin/api/services/$sid/backend_usages.json" \
      --data-urlencode "backend_api_id=$bid" \
      --data-urlencode "path=/" >/dev/null
  fi
}

ensure_proxy() {
  local sid="$1"
  info "atualizando proxy: OIDC issuer + credentials_location"
  _curl PATCH "/admin/api/services/$sid/proxy.json" \
    --data-urlencode "credentials_location=headers" \
    --data-urlencode "oidc_issuer_type=keycloak" \
    --data-urlencode "oidc_issuer_endpoint=$OIDC_ISSUER_ENDPOINT" \
    --data-urlencode "jwt_claim_with_client_id=azp" \
    --data-urlencode "jwt_claim_with_client_id_type=plain" >/dev/null
}

ensure_mapping_rules() {
  local sid="$1"
  local mid; mid=$(_curl GET "/admin/api/services/$sid/metrics.json" \
    | python3 -c "
import sys,json
for m in json.load(sys.stdin)['metrics']:
    if m['metric']['system_name']=='hits': print(m['metric']['id']); break
")
  [[ -n "$mid" ]] || err "metric hits nao encontrada no product $sid"

  # Apaga regras atuais e recria (estado desejado)
  info "apagando mapping rules atuais"
  _curl GET "/admin/api/services/$sid/proxy/mapping_rules.json" \
    | python3 -c "
import sys,json
for r in json.load(sys.stdin)['mapping_rules']:
    print(r['mapping_rule']['id'])
" | while read -r rid; do
    [[ -z "$rid" ]] && continue
    _curl DELETE "/admin/api/services/$sid/proxy/mapping_rules/$rid.json" >/dev/null || true
  done

  info "criando mapping rules do pdf-extractor"
  local rules=(
    "POST|/api/extract"
    "GET|/api/schemas"
    "POST|/api/schemas"
    "GET|/api/schemas/{name}"
    "PUT|/api/schemas/{name}"
    "DELETE|/api/schemas/{name}"
    "GET|/health"
  )
  for rule in "${rules[@]}"; do
    local m="${rule%|*}" p="${rule#*|}"
    _curl POST "/admin/api/services/$sid/proxy/mapping_rules.json" \
      --data-urlencode "http_method=$m" \
      --data-urlencode "pattern=$p" \
      --data-urlencode "delta=1" \
      --data-urlencode "metric_id=$mid" >/dev/null
    printf '  %s %s\n' "$m" "$p"
  done
}

ensure_app_plan() {
  local sid="$1"
  local pid; pid=$(_curl GET "/admin/api/services/$sid/application_plans.json" \
    | python3 -c "
import sys,json
for p in json.load(sys.stdin)['plans']:
    pl=p['application_plan']
    if pl.get('system_name')=='$PLAN_SYSTEM_NAME':
        print(pl['id']); break
")
  if [[ -n "$pid" ]]; then
    info "app plan '$PLAN_NAME' ja existe (id=$pid)"
  else
    info "criando app plan '$PLAN_NAME'"
    pid=$(_curl POST "/admin/api/services/$sid/application_plans.json" \
      --data-urlencode "name=$PLAN_NAME" \
      --data-urlencode "system_name=$PLAN_SYSTEM_NAME" \
      --data-urlencode "state_event=publish" \
      | python3 -c "import sys,json;print(json.load(sys.stdin)['application_plan']['id'])")
  fi
  echo "$pid"
}

promote_to_production() {
  local sid="$1"
  local v; v=$(_curl GET "/admin/api/services/$sid/proxy/configs/sandbox/latest.json" \
    | python3 -c "import sys,json;print(json.load(sys.stdin)['proxy_config']['version'])")
  info "promovendo sandbox v$v -> production"
  _curl POST "/admin/api/services/$sid/proxy/configs/sandbox/$v/promote.json" \
    --data "to=production" >/dev/null
  ok "promovido para production (v$v)"
}

# ----- comandos --------------------------------------------------------------
cmd_plan() {
  info "ambiente:           $ENVIRONMENT"
  info "admin URL:          $API_BASE"
  info "product:            $PRODUCT_NAME ($PRODUCT_SYSTEM_NAME)"
  info "backend:            $BACKEND_NAME ($BACKEND_SYSTEM_NAME)"
  info "backend upstream:   $BACKEND_PRIVATE_URL"
  info "oidc issuer:        ${OIDC_ISSUER_ENDPOINT//:*@/:****@}"
  local sid bid
  sid=$(find_product_id || true)
  bid=$(find_backend_id || true)
  printf '\n'
  [[ -n "$sid" ]] && ok  "product existente id=$sid"   || warn "product sera criado"
  [[ -n "$bid" ]] && ok  "backend existente id=$bid"   || warn "backend sera criado"
}

cmd_apply() {
  info "== $ENVIRONMENT == apply config 3scale"
  local bid sid
  bid=$(ensure_backend)
  sid=$(ensure_product)
  ensure_backend_usage "$sid" "$bid"
  ensure_proxy "$sid"
  ensure_mapping_rules "$sid"
  ensure_app_plan "$sid" >/dev/null
  ok "apply concluido — product_id=$sid backend_id=$bid"
  warn "rodar '$0 $ENVIRONMENT promote' para promover para production"
}

cmd_promote() {
  local sid; sid=$(find_product_id)
  [[ -n "$sid" ]] || err "product $PRODUCT_SYSTEM_NAME nao existe — rode apply antes"
  promote_to_production "$sid"
}

cmd_test() {
  local sid; sid=$(find_product_id)
  [[ -n "$sid" ]] || err "product nao existe — rode apply antes"
  local pid; pid=$(_curl GET "/admin/api/services/$sid/application_plans.json" \
    | python3 -c "
import sys,json
for p in json.load(sys.stdin)['plans']:
    pl=p['application_plan']
    if pl.get('system_name')=='$PLAN_SYSTEM_NAME': print(pl['id']); break
")
  info "criando account+app de smoke test"
  local ts="$(date +%s)"
  local signup; signup=$(_curl POST "/admin/api/signup.json" \
    --data-urlencode "org_name=pdf-extractor-smoke-$ts" \
    --data-urlencode "username=pdf-extractor-smoke-$ts" \
    --data-urlencode "email=pdf-extractor-smoke-$ts@orizon.com.br" \
    --data-urlencode "password=Smoke!2026-$ts")
  local aid; aid=$(echo "$signup" | python3 -c "import sys,json;print(json.load(sys.stdin)['account']['id'])")
  local app; app=$(_curl POST "/admin/api/accounts/$aid/applications.json" \
    --data-urlencode "plan_id=$pid" \
    --data-urlencode "name=smoke-$ts")
  local cid csec
  cid=$(echo "$app"  | python3 -c "import sys,json;print(json.load(sys.stdin)['application']['client_id'])")
  csec=$(echo "$app" | python3 -c "import sys,json;print(json.load(sys.stdin)['application']['client_secret'])")
  info "client_id=$cid — aguardando Zync sincronizar com RHSSO"
  local token=""
  for i in 1 2 3 4 5; do
    sleep 2
    token=$(curl -sS -X POST "${OIDC_ISSUER_ENDPOINT%@*}@$(echo "$OIDC_ISSUER_ENDPOINT" | sed 's|.*@||')/protocol/openid-connect/token" \
      -d "grant_type=client_credentials" -d "client_id=$cid" -d "client_secret=$csec" \
      | python3 -c "import sys,json;print(json.load(sys.stdin).get('access_token',''))" 2>/dev/null || true)
    [[ -n "$token" ]] && break
  done
  [[ -n "$token" ]] || err "RHSSO nao retornou token — verificar Zync"
  ok "token obtido do RHSSO"

  local prod_endpoint; prod_endpoint=$(_curl GET "/admin/api/services/$sid/proxy.json" \
    | python3 -c "import sys,json;print(json.load(sys.stdin)['proxy']['endpoint'])")
  info "hit GET $prod_endpoint/health"
  curl -sS -o /tmp/smoke.out -w "HTTP %{http_code}\n" -H "Authorization: Bearer $token" "$prod_endpoint/health"
  head -c 300 /tmp/smoke.out; echo
}

cmd_delete() {
  [[ "${3:-}" == "--yes" ]] || err "destrutivo — passe '--yes' para confirmar: $0 $ENVIRONMENT delete --yes"
  local sid; sid=$(find_product_id || true)
  [[ -n "$sid" ]] || { warn "product nao existe"; exit 0; }
  info "deletando product $sid"
  _curl DELETE "/admin/api/services/$sid.json" >/dev/null
  ok "deletado"
}

case "$COMMAND" in
  plan)    cmd_plan    ;;
  apply)   cmd_apply   ;;
  promote) cmd_promote ;;
  test)    cmd_test    ;;
  delete)  cmd_delete "$@" ;;
  *) err "comando invalido: $COMMAND (plan|apply|promote|test|delete)" ;;
esac
