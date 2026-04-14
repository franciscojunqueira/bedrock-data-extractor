#!/usr/bin/env bash
# =============================================================================
# 3scale — aplicacao imperativa da config do Product pdf-extractor
# Autor: Arquitetura de TI — Orizon
# Data:  2026-04-12
#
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
info() { printf '\033[36m[info]\033[0m %s\n' "$*" >&2; }
ok()   { printf '\033[32m[ ok ]\033[0m %s\n' "$*" >&2; }
warn() { printf '\033[33m[warn]\033[0m %s\n' "$*" >&2; }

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
# Product e Backend compartilham namespace de system_name dentro da tenant —
# por isso o Backend precisa de nome distinto do Product.
BACKEND_NAME="${BACKEND_NAME:-pdf-extractor Backend}"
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
    echo "$bid"
    return 0
  fi
  info "criando backend $BACKEND_NAME"
  local attempt code max=120
  for attempt in $(seq 1 $max); do
    code=$(curl -sS -o /tmp/3scale.body -w "%{http_code}" \
      -X POST "${API_BASE}/admin/api/backend_apis.json" \
      --data-urlencode "access_token=${THREESCALE_TOKEN}" \
      --data-urlencode "name=$BACKEND_NAME" \
      --data-urlencode "system_name=$BACKEND_SYSTEM_NAME" \
      --data-urlencode "private_endpoint=$BACKEND_PRIVATE_URL")
    if [[ "$code" == "201" ]]; then
      bid=$(python3 -c "import sys,json;print(json.load(open('/tmp/3scale.body'))['backend_api']['id'])")
      echo "$bid"
      return 0
    fi
    if [[ "$code" == "422" ]] && grep -q "has already been taken" /tmp/3scale.body; then
      info "  tentativa $attempt/$max — backend system_name ainda reservado, aguardando 3s..."
      sleep 3
      continue
    fi
    err "falha ao criar backend: HTTP $code $(cat /tmp/3scale.body)"
  done
  err "timeout aguardando liberacao de system_name do backend"
}

ensure_product() {
  local sid; sid=$(find_product_id || true)
  if [[ -n "$sid" ]]; then
    info "product existe (id=$sid)"
    echo "$sid"
    return 0
  fi
  info "criando product $PRODUCT_NAME"
  # 3scale delete de service e assincrono: o system_name fica reservado
  # ate o delete_job rodar (~20-30s observado). Retenta em backoff quando
  # bater em 422 "has already been taken".
  local attempt body code max=120
  for attempt in $(seq 1 $max); do
    body=$(curl -sS -o /tmp/3scale.body -w "%{http_code}" \
      -X POST "${API_BASE}/admin/api/services.json" \
      --data-urlencode "access_token=${THREESCALE_TOKEN}" \
      --data-urlencode "name=$PRODUCT_NAME" \
      --data-urlencode "system_name=$PRODUCT_SYSTEM_NAME" \
      --data-urlencode "backend_version=oidc" \
      --data-urlencode "deployment_option=hosted")
    code="$body"
    if [[ "$code" == "201" ]]; then
      sid=$(python3 -c "import sys,json;print(json.load(open('/tmp/3scale.body'))['service']['id'])")
      echo "$sid"
      return 0
    fi
    if [[ "$code" == "422" ]] && grep -q "has already been taken" /tmp/3scale.body; then
      info "  tentativa $attempt/$max — system_name ainda reservado (delete async do 3scale), aguardando 3s..."
      sleep 3
      continue
    fi
    err "falha ao criar product: HTTP $code $(cat /tmp/3scale.body)"
  done
  err "timeout aguardando liberacao de system_name apos $((max*3))s"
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
  # Fetch estado atual e so faz PATCH se algum campo divergir (idempotencia
  # estrita — cada PATCH marca o proxy como dirty e forca nova versao sandbox).
  local cur
  cur=$(_curl GET "/admin/api/services/$sid/proxy.json")
  local drift; drift=$(echo "$cur" | python3 -c "
import sys,json
p=json.load(sys.stdin)['proxy']
exp={
  'credentials_location':'headers',
  'oidc_issuer_type':'keycloak',
  'oidc_issuer_endpoint':'$OIDC_ISSUER_ENDPOINT',
  'jwt_claim_with_client_id':'azp',
  'jwt_claim_with_client_id_type':'plain',
}
diffs=[k for k,v in exp.items() if p.get(k)!=v]
print(','.join(diffs))
")
  if [[ -z "$drift" ]]; then
    info "proxy ja esta conforme desejado (nenhum PATCH necessario)"
    return 0
  fi
  info "atualizando proxy: campos dirty=[$drift]"
  _curl PATCH "/admin/api/services/$sid/proxy.json" \
    --data-urlencode "credentials_location=headers" \
    --data-urlencode "oidc_issuer_type=keycloak" \
    --data-urlencode "oidc_issuer_endpoint=$OIDC_ISSUER_ENDPOINT" \
    --data-urlencode "jwt_claim_with_client_id=azp" \
    --data-urlencode "jwt_claim_with_client_id_type=plain" >/dev/null
  PROXY_TOUCHED=1
}

ensure_oidc_flow() {
  local sid="$1"
  # Apps criadas neste product vao usar client_credentials flow.
  # Sem este passo, o Zync sincroniza o client no RHSSO sem
  # serviceAccountsEnabled e o token endpoint retorna 'unauthorized_client'.
  local cur drift
  cur=$(_curl GET "/admin/api/services/$sid/proxy/oidc_configuration.json")
  drift=$(echo "$cur" | python3 -c "
import sys,json
c=json.load(sys.stdin)['oidc_configuration']
exp={'standard_flow_enabled':False,'implicit_flow_enabled':False,'service_accounts_enabled':True,'direct_access_grants_enabled':False}
diffs=[k for k,v in exp.items() if c.get(k)!=v]
print(','.join(diffs))
")
  if [[ -z "$drift" ]]; then
    info "OIDC flow ja esta conforme desejado"
    return 0
  fi
  info "atualizando OIDC flow: campos dirty=[$drift]"
  _curl PATCH "/admin/api/services/$sid/proxy/oidc_configuration.json" \
    --data-urlencode "standard_flow_enabled=false" \
    --data-urlencode "implicit_flow_enabled=false" \
    --data-urlencode "service_accounts_enabled=true" \
    --data-urlencode "direct_access_grants_enabled=false" >/dev/null
  PROXY_TOUCHED=1
}

ensure_policy_chain() {
  # Configura o policy chain completo do Product. Ordem:
  #   [0] cors               — preflight OPTIONS do Swagger UI
  #   [1] upstream_connection — read_timeout 120s (pipeline LLM+OCR lento)
  #   [2] rate_limit          — conn=2 protege backend de load concorrente
  #   [3] content_caching     — cache GET /api/schemas* por ~60s
  #   [4] apicast             — sempre por ultimo
  # Idempotente: so faz PUT se o chain atual divergir do desejado.
  local sid="$1"
  local portal_origin="${DEVPORTAL_ORIGIN:-$(echo "$THREESCALE_ADMIN_URL" | sed 's|-admin\.|.|')}"
  local cur desired drift
  cur=$(_curl GET "/admin/api/services/$sid/proxy/policies.json")

  drift=$(echo "$cur" | ORIGIN="$portal_origin" python3 -c '
import sys, json, os
origin = os.environ["ORIGIN"]
chain = json.load(sys.stdin)["policies_config"]
desired_names = ["cors","upstream_connection","rate_limit","content_caching","apicast"]
cors_cfg = {
  "allow_headers": ["Authorization","Content-Type","Accept"],
  "allow_methods": ["GET","POST","PUT","DELETE","OPTIONS"],
  "allow_origin": origin,
  "allow_credentials": True,
}
upstream_cfg = {
  "connect_timeout": 10,
  "send_timeout":    120,
  "read_timeout":    120,
}
ratelimit_cfg = {
  "limiters": [{
    "key": {"name":"service","scope":"service"},
    "connections": {"conn":2, "burst":0, "delay":0.5},
  }],
  "status_code_rejected": 429,
}
caching_cfg = {
  "rules": [{
    "cache": True,
    "header": "X-Cache-Status",
    "condition": {
      "combine_op": "and",
      "operations": [
        {"left":"{{ uri }}",            "op":"matches","right":"^/api/schemas"},
        {"left":"{{ request.method }}", "op":"==",     "right":"GET"},
      ],
    },
  }],
}
want = {
  "cors":                cors_cfg,
  "upstream_connection": upstream_cfg,
  "rate_limit":          ratelimit_cfg,
  "content_caching":     caching_cfg,
}
cur_names = [p.get("name") for p in chain]
if cur_names != desired_names:
    print("drift"); sys.exit(0)
for p in chain:
    n = p.get("name")
    if n == "apicast": continue
    if not p.get("enabled") or p.get("configuration") != want[n]:
        print("drift"); sys.exit(0)
print("")
')
  if [[ -z "$drift" ]]; then
    info "policy chain ja esta conforme (cors+upstream+rate_limit+content_caching+apicast)"
    return 0
  fi

  info "atualizando policy chain (origin=$portal_origin)"
  desired=$(echo "$cur" | ORIGIN="$portal_origin" python3 -c '
import sys, json, os
origin = os.environ["ORIGIN"]
chain = json.load(sys.stdin)["policies_config"]
apicast = next((p for p in chain if p.get("name")=="apicast"), {"name":"apicast","version":"builtin","configuration":{},"enabled":True})
new_chain = [
  {"name":"cors","version":"builtin","enabled":True,"configuration":{
    "allow_headers":["Authorization","Content-Type","Accept"],
    "allow_methods":["GET","POST","PUT","DELETE","OPTIONS"],
    "allow_origin":origin,
    "allow_credentials":True,
  }},
  {"name":"upstream_connection","version":"builtin","enabled":True,"configuration":{
    "connect_timeout":10,"send_timeout":120,"read_timeout":120,
  }},
  {"name":"rate_limit","version":"builtin","enabled":True,"configuration":{
    "limiters":[{
      "key":{"name":"service","scope":"service"},
      "connections":{"conn":2,"burst":0,"delay":0.5},
    }],
    "status_code_rejected":429,
  }},
  {"name":"content_caching","version":"builtin","enabled":True,"configuration":{
    "rules":[{
      "cache":True,
      "header":"X-Cache-Status",
      "condition":{"combine_op":"and","operations":[
        {"left":"{{ uri }}","op":"matches","right":"^/api/schemas"},
        {"left":"{{ request.method }}","op":"==","right":"GET"},
      ]},
    }],
  }},
  apicast,
]
print(json.dumps(new_chain))
')
  _curl PUT "/admin/api/services/$sid/proxy/policies.json" \
    --data-urlencode "policies_config=$desired" >/dev/null
  ok "policy chain aplicado (5 policies)"
  PROXY_TOUCHED=1
}

deploy_proxy_to_sandbox() {
  # Equivalente publico ao botao "Promote to Staging" da UI: commita a
  # config atual do proxy como uma nova versao sandbox APIcast. Sem este
  # passo, PATCHes em /proxy.json deixam o proxy "dirty" e a UI mostra
  # warning de config pendente.
  # Idempotente: so chama /proxy/deploy se detectar drift entre proxy
  # atual e a ultima versao publicada no sandbox.
  local sid="$1"
  local pending
  pending=$(_curl GET "/admin/api/services/$sid/proxy.json" \
    | python3 -c "import sys,json; p=json.load(sys.stdin)['proxy']; print(p.get('pending_changes','unknown'))" 2>/dev/null || echo unknown)
  # Heuristica: se o fetch anterior nao detectou drift, nao precisa deploy.
  # Mas 3scale nao expoe flag canonical de 'dirty', entao fazemos deploy
  # apenas se algum dos passos anteriores sinalizar que tocou o proxy.
  if [[ "${PROXY_TOUCHED:-0}" == "1" ]]; then
    info "publicando config do proxy em nova versao sandbox (POST /proxy/deploy)"
    _curl POST "/admin/api/services/$sid/proxy/deploy.json" >/dev/null
  else
    info "proxy nao foi modificado nesta rodada — deploy skipped"
  fi
}

publish_service() {
  # Sai do state 'incomplete' (default ao criar) -> 'published'. Sem isso
  # a UI pinta o icone de warning em Integration na sidebar.
  local sid="$1"
  local state
  state=$(_curl GET "/admin/api/services/$sid.json" \
    | python3 -c "import sys,json;print(json.load(sys.stdin)['service']['state'])")
  if [[ "$state" == "published" ]]; then
    info "service ja esta published"
    return 0
  fi
  info "publicando service (state_event=publish, era: $state)"
  _curl PUT "/admin/api/services/$sid.json" \
    --data-urlencode "state_event=publish" >/dev/null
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

  # /health nao e parte do contrato publico da API — kubelet probe e a
  # interface web chamam direto no backend (same-origin / Pod IP), nao
  # passam pelo APIcast. Mantido fora das mapping rules por decisao
  # arquitetural: APIcast devolve 404 em /health via URL publica.
  local rules=(
    "POST|/api/classify"
    "POST|/api/extract"
    "POST|/api/extract/async"
    "GET|/api/extract/jobs/{job_id}"
    "GET|/api/schemas"
    "POST|/api/schemas"
    "GET|/api/schemas/{name}"
    "PUT|/api/schemas/{name}"
    "DELETE|/api/schemas/{name}"
    "GET|/api/schemas/keyword-analysis"
    "GET|/api/schemas/gaps"
    "POST|/api/schemas/suggest"
    "GET|/api/schemas/suggest/jobs/{job_id}"
    "POST|/api/classifications/{job_id}/feedback"
    "GET|/api/classifications/quality"
    "GET|/api/classifications/export"
  )

  # Fetch estado atual e compara — so recria se conjunto divergir.
  local actual desired
  actual=$(_curl GET "/admin/api/services/$sid/proxy/mapping_rules.json" \
    | python3 -c "
import sys,json
print('\n'.join(sorted(f\"{r['mapping_rule']['http_method']}|{r['mapping_rule']['pattern']}\" for r in json.load(sys.stdin)['mapping_rules'])))
")
  desired=$(printf '%s\n' "${rules[@]}" | sort)

  if [[ "$actual" == "$desired" ]]; then
    info "mapping rules ja estao conforme desejado (${#rules[@]} rules)"
    return 0
  fi

  info "mapping rules divergem — recriando conjunto completo"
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
  for rule in "${rules[@]}"; do
    local m="${rule%|*}" p="${rule#*|}"
    _curl POST "/admin/api/services/$sid/proxy/mapping_rules.json" \
      --data-urlencode "http_method=$m" \
      --data-urlencode "pattern=$p" \
      --data-urlencode "delta=1" \
      --data-urlencode "metric_id=$mid" >/dev/null
    printf '  %s %s\n' "$m" "$p" >&2
  done
  PROXY_TOUCHED=1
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
  local sid="$1" sandbox_v prod_v code
  sandbox_v=$(_curl GET "/admin/api/services/$sid/proxy/configs/sandbox/latest.json" \
    | python3 -c "import sys,json;print(json.load(sys.stdin)['proxy_config']['version'])")
  prod_v=$(_curl GET "/admin/api/services/$sid/proxy/configs/production/latest.json" 2>/dev/null \
    | python3 -c "
import sys,json
try: print(json.load(sys.stdin)['proxy_config']['version'])
except: print(0)
")
  if [[ "$sandbox_v" == "$prod_v" ]]; then
    ok "production ja esta em v$prod_v (nada a promover)"
    return 0
  fi
  info "promovendo sandbox v$sandbox_v -> production (era v$prod_v)"
  _curl POST "/admin/api/services/$sid/proxy/configs/sandbox/$sandbox_v/promote.json" \
    --data-urlencode "to=production" >/dev/null
  ok "promovido para production (v$sandbox_v)"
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
  # Flag de dirty tracking — setada pelas funcoes que modificam o proxy
  # para que deploy_proxy_to_sandbox seja chamado so quando necessario.
  PROXY_TOUCHED=0
  local bid sid
  bid=$(ensure_backend)
  sid=$(ensure_product)
  ensure_backend_usage "$sid" "$bid"
  ensure_proxy "$sid"
  ensure_oidc_flow "$sid"
  ensure_policy_chain "$sid"
  ensure_mapping_rules "$sid"
  ensure_app_plan "$sid" >/dev/null
  deploy_proxy_to_sandbox "$sid"
  publish_service "$sid"
  ok "apply concluido — product_id=$sid backend_id=$bid (state=published, sandbox atualizado)"
  warn "rodar '$0 $ENVIRONMENT promote' para promover sandbox -> production"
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
  # Extrai scheme://host/realm do issuer endpoint (removendo user:pass@)
  local rhsso_realm
  rhsso_realm=$(python3 -c "
import sys,urllib.parse
u=urllib.parse.urlparse('$OIDC_ISSUER_ENDPOINT')
print(f'{u.scheme}://{u.hostname}{u.path}')
")
  local token_url="${rhsso_realm}/protocol/openid-connect/token"
  info "token endpoint: $token_url"
  local token="" raw
  for i in 1 2 3 4 5; do
    sleep 2
    raw=$(curl -sS -X POST "$token_url" \
      -d "grant_type=client_credentials" -d "client_id=$cid" -d "client_secret=$csec")
    token=$(echo "$raw" | python3 -c "import sys,json
try: print(json.load(sys.stdin).get('access_token',''))
except: pass" 2>/dev/null || true)
    [[ -n "$token" ]] && break
    info "  tentativa $i: $(echo "$raw" | head -c 200)"
  done
  [[ -n "$token" ]] || err "RHSSO nao retornou token — verificar Zync"
  ok "token obtido do RHSSO"

  local prod_endpoint; prod_endpoint=$(_curl GET "/admin/api/services/$sid/proxy.json" \
    | python3 -c "import sys,json;print(json.load(sys.stdin)['proxy']['endpoint'])")
  info "hit GET $prod_endpoint/health (com retry para cache APIcast)"
  # APIcast gateway pode levar alguns segundos para popular o cache do novo
  # client OIDC apos o Zync sincronizar com o RHSSO.
  local code out
  for i in 1 2 3 4 5 6; do
    # Reobtem token a cada iteracao (TTL 5min mas evita edge cases)
    token=$(curl -sS -X POST "$token_url" \
      -d "grant_type=client_credentials" -d "client_id=$cid" -d "client_secret=$csec" \
      | python3 -c "import sys,json
try: print(json.load(sys.stdin).get('access_token',''))
except: pass")
    code=$(curl -sS -o /tmp/smoke.out -w "%{http_code}" \
      -H "Authorization: Bearer $token" "$prod_endpoint/health")
    info "  attempt $i: HTTP $code"
    [[ "$code" == "200" ]] && break
    sleep 5
  done
  [[ "$code" == "200" ]] || err "smoke test falhou apos 6 tentativas (HTTP $code)"
  ok "smoke test OK: $(cat /tmp/smoke.out)"
}

cmd_delete() {
  [[ "${3:-}" == "--yes" ]] || err "destrutivo — passe '--yes' para confirmar: $0 $ENVIRONMENT delete --yes"
  local sid bid
  sid=$(find_product_id || true)
  if [[ -n "$sid" ]]; then
    info "deletando product $sid"
    _curl DELETE "/admin/api/services/$sid.json" >/dev/null
    ok "product deletado"
  else
    warn "product nao existe"
  fi
  # Delete tambem o Backend para nao deixar orphan que bloqueia recriacao
  # (Product e Backend compartilham namespace de system_name).
  bid=$(find_backend_id || true)
  if [[ -n "$bid" ]]; then
    info "deletando backend $bid"
    _curl DELETE "/admin/api/backend_apis/$bid.json" >/dev/null
    ok "backend deletado"
  fi
}

case "$COMMAND" in
  plan)    cmd_plan    ;;
  apply)   cmd_apply   ;;
  promote) cmd_promote ;;
  test)    cmd_test    ;;
  delete)  cmd_delete "$@" ;;
  *) err "comando invalido: $COMMAND (plan|apply|promote|test|delete)" ;;
esac
