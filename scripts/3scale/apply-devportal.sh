#!/usr/bin/env bash
# =============================================================================
# 3scale Dev Portal — aplicacao idempotente da config CMS + ActiveDocs + Plan
# Autor: Arquitetura de TI — Orizon
# Data:  2026-04-12
#
# =============================================================================
#
# Complementa scripts/3scale/apply.sh (que configura Product + Backend + OIDC).
# Este script foca no que e especifico do Dev Portal:
#
#   1. Application Plan "API Access" com approval_required=true
#      (governanca: toda solicitacao de credencial passa por aprovacao manual)
#
#   2. ActiveDoc do pdf-extractor (OpenAPI 3 -> Swagger UI embutido no portal)
#
#   3. CMS Templates (Liquid): layout principal, menu, homepage, /docs, /guia
#
# Idempotente: upsert por system_name, publish de templates modificados, diff
# antes de tocar.
#
# USO:
#   ./scripts/3scale/apply-devportal.sh <env> <comando>
#
# COMANDOS:
#   plan            Mostra o que seria criado/atualizado
#   apply           Cria/atualiza tudo (plan + ActiveDoc + templates)
#   apply-plan      So o Application Plan
#   apply-activedoc So o ActiveDoc
#   apply-templates So os CMS Templates
#   delete-plan     Remove o plan 'API Access' (destrutivo — --yes obrigatorio)
#
# Le config de scripts/3scale/env.<env>.sh (mesmo arquivo do apply.sh).
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
DEVPORTAL_DIR="$REPO_ROOT/threescale/devportal"

ENVIRONMENT="${1:-}"
COMMAND="${2:-}"

err()  { printf '\033[31m[erro]\033[0m %s\n' "$*" >&2; exit 1; }
info() { printf '\033[36m[info]\033[0m %s\n' "$*" >&2; }
ok()   { printf '\033[32m[ ok ]\033[0m %s\n' "$*" >&2; }
warn() { printf '\033[33m[warn]\033[0m %s\n' "$*" >&2; }

[[ -n "$ENVIRONMENT" ]] || err "uso: $0 <dev|hml|prd> <comando>"
[[ -n "$COMMAND"     ]] || err "uso: $0 <env> <plan|apply|apply-plan|apply-activedoc|apply-templates|delete-plan>"
[[ "$ENVIRONMENT" =~ ^(dev|hml|prd)$ ]] || err "env invalido: $ENVIRONMENT"

ENV_FILE="$SCRIPT_DIR/env.$ENVIRONMENT.sh"
[[ -f "$ENV_FILE" ]] || err "falta arquivo de config: $ENV_FILE (copiar de env.example.sh)"
# shellcheck disable=SC1090
source "$ENV_FILE"

: "${THREESCALE_ADMIN_URL:?variavel nao definida em $ENV_FILE}"
: "${THREESCALE_TOKEN:?variavel nao definida em $ENV_FILE}"

PRODUCT_SYSTEM_NAME="${PRODUCT_SYSTEM_NAME:-pdf_extractor}"
PLAN_NAME="${DEVPORTAL_PLAN_NAME:-API Access}"
PLAN_SYSTEM_NAME="${DEVPORTAL_PLAN_SYSTEM_NAME:-api_access}"
ACTIVEDOC_NAME="${ACTIVEDOC_NAME:-PDF Health Data Extractor}"
ACTIVEDOC_SYSTEM_NAME="${ACTIVEDOC_SYSTEM_NAME:-pdf-extractor}"
ACTIVEDOC_FILE="${ACTIVEDOC_FILE:-$DEVPORTAL_DIR/activedocs/pdf-extractor.openapi.json}"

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

# ----- product lookup --------------------------------------------------------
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

# ============================================================================
# 1. Application Plan com approval_required=true
# ============================================================================
find_plan_id() {
  local sid="$1"
  _curl GET "/admin/api/services/$sid/application_plans.json" \
    | python3 -c "
import sys,json
for p in json.load(sys.stdin)['plans']:
    pl=p['application_plan']
    if pl.get('system_name')=='$PLAN_SYSTEM_NAME':
        print(pl['id']); break
"
}

ensure_approval_plan() {
  local sid; sid=$(find_product_id)
  [[ -n "$sid" ]] || err "product '$PRODUCT_SYSTEM_NAME' nao existe — rode apply.sh primeiro"

  local pid; pid=$(find_plan_id "$sid" || true)
  if [[ -n "$pid" ]]; then
    # Idempotencia: so atualiza se approval_required divergir do desejado
    local approval
    approval=$(_curl GET "/admin/api/services/$sid/application_plans/$pid.json" \
      | python3 -c "import sys,json;print(json.load(sys.stdin)['application_plan']['approval_required'])")
    if [[ "$approval" == "True" ]]; then
      info "plan '$PLAN_NAME' ja existe (id=$pid) com approval_required=true"
    else
      info "plan '$PLAN_NAME' existe mas approval=False — corrigindo"
      _curl PUT "/admin/api/services/$sid/application_plans/$pid.json" \
        --data-urlencode "approval_required=true" >/dev/null
    fi
  else
    info "criando plan '$PLAN_NAME' (approval_required=true)"
    pid=$(_curl POST "/admin/api/services/$sid/application_plans.json" \
      --data-urlencode "name=$PLAN_NAME" \
      --data-urlencode "system_name=$PLAN_SYSTEM_NAME" \
      --data-urlencode "approval_required=true" \
      --data-urlencode "state_event=publish" \
      | python3 -c "import sys,json;print(json.load(sys.stdin)['application_plan']['id'])")
    ok "plan criado id=$pid"
  fi
  echo "$pid"
}

# ============================================================================
# 2. ActiveDoc (OpenAPI)
# ============================================================================
find_activedoc_id() {
  _curl GET "/admin/api/active_docs.json" \
    | python3 -c "
import sys,json
for a in json.load(sys.stdin)['api_docs']:
    d=a['api_doc']
    if d.get('system_name')=='$ACTIVEDOC_SYSTEM_NAME':
        print(d['id']); break
"
}

ensure_activedoc() {
  [[ -f "$ACTIVEDOC_FILE" ]] || err "OpenAPI spec nao encontrada: $ACTIVEDOC_FILE"
  local sid; sid=$(find_product_id)
  [[ -n "$sid" ]] || err "product '$PRODUCT_SYSTEM_NAME' nao existe"

  local did; did=$(find_activedoc_id || true)
  local spec_body; spec_body=$(cat "$ACTIVEDOC_FILE")

  if [[ -n "$did" ]]; then
    local cur_body
    cur_body=$(_curl GET "/admin/api/active_docs/$did.json" \
      | python3 -c "import sys,json;print(json.load(sys.stdin)['api_doc'].get('body',''))")
    if diff <(echo "$cur_body") <(echo "$spec_body") >/dev/null 2>&1; then
      info "ActiveDoc '$ACTIVEDOC_SYSTEM_NAME' ja esta conforme (id=$did)"
    else
      info "ActiveDoc '$ACTIVEDOC_SYSTEM_NAME' divergente — atualizando (id=$did)"
      _curl PUT "/admin/api/active_docs/$did.json" \
        --data-urlencode "name=$ACTIVEDOC_NAME" \
        --data-urlencode "service_id=$sid" \
        --data-urlencode "published=true" \
        --data-urlencode "skip_swagger_validations=false" \
        --data-urlencode "body=$spec_body" >/dev/null
      ok "ActiveDoc atualizado"
    fi
  else
    info "criando ActiveDoc '$ACTIVEDOC_SYSTEM_NAME'"
    did=$(_curl POST "/admin/api/active_docs.json" \
      --data-urlencode "name=$ACTIVEDOC_NAME" \
      --data-urlencode "system_name=$ACTIVEDOC_SYSTEM_NAME" \
      --data-urlencode "service_id=$sid" \
      --data-urlencode "published=true" \
      --data-urlencode "skip_swagger_validations=false" \
      --data-urlencode "body=$spec_body" \
      | python3 -c "import sys,json;print(json.load(sys.stdin)['api_doc']['id'])")
    ok "ActiveDoc criado id=$did"
  fi
  echo "$did"
}

# ============================================================================
# 3. CMS Templates (Liquid)
# ============================================================================
# Cache do fetch de templates para evitar N chamadas em cascata
CMS_CACHE=""
refresh_cms_cache() {
  CMS_CACHE=$(_curl GET "/admin/api/cms/templates.json" --data-urlencode "per_page=500")
}

find_template_id() {
  local sn="$1"
  echo "$CMS_CACHE" | python3 -c "
import sys,json
sn='$sn'
for t in json.load(sys.stdin)['collection']:
    if t.get('system_name')==sn:
        print(t['id']); break
"
}

# Upsert de um template Liquid (layout ou page).
#   $1 = type (layout|page)
#   $2 = system_name
#   $3 = title (para page; ignorado em layout)
#   $4 = path (para page; ignorado em layout)
#   $5 = layout_system_name (para page; vazio para layout/partial)
#   $6 = arquivo com o conteudo liquid
upsert_template() {
  local ttype="$1" sn="$2" title="$3" path="$4" layout_sn="$5" file="$6"
  [[ -f "$file" ]] || err "arquivo nao encontrado: $file"
  local content; content=$(cat "$file")

  local tid; tid=$(find_template_id "$sn")

  local layout_id=""
  if [[ -n "$layout_sn" ]]; then
    layout_id=$(echo "$CMS_CACHE" | python3 -c "
import sys,json
sn='$layout_sn'
for t in json.load(sys.stdin)['collection']:
    if t.get('system_name')==sn and t.get('type')=='layout':
        print(t['id']); break
")
  fi

  if [[ -n "$tid" ]]; then
    # Compare publicado vs arquivo — se iguais, skip
    local cur
    cur=$(_curl GET "/admin/api/cms/templates/$tid.json" \
      | python3 -c "import sys,json; t=json.load(sys.stdin); print(t.get('published') or t.get('draft') or '')")
    if [[ "$cur" == "$content" ]]; then
      info "  template $sn ja esta conforme (id=$tid)"
      return 0
    fi
    info "  atualizando template $sn (id=$tid)"
    local args=(
      --data-urlencode "draft=$content"
      --data-urlencode "liquid_enabled=true"
    )
    [[ -n "$title"     ]] && args+=(--data-urlencode "title=$title")
    [[ -n "$path"      ]] && args+=(--data-urlencode "path=$path")
    [[ -n "$layout_id" ]] && args+=(--data-urlencode "layout_id=$layout_id")
    _curl PUT "/admin/api/cms/templates/$tid.json" "${args[@]}" >/dev/null
  else
    info "  criando template $sn (type=$ttype)"
    # Workaround: alguns conteudos (>10KB ou com certos chars) fazem o POST
    # retornar 500. Criamos sempre com placeholder minimal e atualizamos
    # via PUT com o conteudo real na sequencia — comportamento identico ao
    # caminho "ja existe" acima.
    local create_args=(
      --data-urlencode "type=$ttype"
      --data-urlencode "system_name=$sn"
      --data-urlencode "draft=placeholder"
      --data-urlencode "liquid_enabled=true"
    )
    [[ -n "$title"     ]] && create_args+=(--data-urlencode "title=$title")
    [[ -n "$path"      ]] && create_args+=(--data-urlencode "path=$path")
    [[ -n "$layout_id" ]] && create_args+=(--data-urlencode "layout_id=$layout_id")
    tid=$(_curl POST "/admin/api/cms/templates.json" "${create_args[@]}" \
      | python3 -c "import sys,json;print(json.load(sys.stdin)['id'])")
    # PUT com o conteudo real
    local update_args=(
      --data-urlencode "draft=$content"
      --data-urlencode "liquid_enabled=true"
    )
    [[ -n "$title"     ]] && update_args+=(--data-urlencode "title=$title")
    [[ -n "$path"      ]] && update_args+=(--data-urlencode "path=$path")
    [[ -n "$layout_id" ]] && update_args+=(--data-urlencode "layout_id=$layout_id")
    _curl PUT "/admin/api/cms/templates/$tid.json" "${update_args[@]}" >/dev/null
  fi

  # Publica sempre apos modificar (passa o draft para published)
  _curl PUT "/admin/api/cms/templates/$tid/publish.json" >/dev/null
  ok "  template $sn publicado (id=$tid)"
}

ensure_templates() {
  info "CMS: buscando estado atual de templates"
  refresh_cms_cache

  # 1) Layout (deve existir antes para ser referenciado pelas pages)
  upsert_template "layout" "main_layout" "Main Layout" "" "" \
    "$DEVPORTAL_DIR/templates/layouts/main_layout.liquid"

  # 2) Partial (menu) — type=partial no CMS (system_name convencional)
  upsert_template "partial" "menu" "Menu" "" "" \
    "$DEVPORTAL_DIR/templates/partials/menu.liquid"

  # Re-fetch cache ja que layout/partial foram criados
  refresh_cms_cache

  # 3) Pages (referenciam main_layout)
  upsert_template "page" "homepage"      "Homepage"            "/"      "main_layout" \
    "$DEVPORTAL_DIR/templates/pages/homepage.liquid"

  upsert_template "page" "documentation" "API Reference"       "/docs"  "main_layout" \
    "$DEVPORTAL_DIR/templates/pages/documentation.liquid"

  upsert_template "page" "guia"          "Guia de integracao"  "/guia"  "main_layout" \
    "$DEVPORTAL_DIR/templates/pages/guia.liquid"

  upsert_template "page" "api-reference" "Referencia detalhada" "/api-reference" "main_layout" \
    "$DEVPORTAL_DIR/templates/pages/api-reference.liquid"

  upsert_template "page" "schema-wizard" "Schema Wizard" "/schema-wizard" "main_layout" \
    "$DEVPORTAL_DIR/templates/pages/schema-wizard.liquid"

  upsert_template "page" "extract-playground" "Extract Playground" "/extract-playground" "main_layout" \
    "$DEVPORTAL_DIR/templates/pages/extract-playground.liquid"

  upsert_template "page" "classify" "Classify" "/classify" "main_layout" \
    "$DEVPORTAL_DIR/templates/pages/classify.liquid"

  upsert_template "page" "insights" "Insights" "/insights" "main_layout" \
    "$DEVPORTAL_DIR/templates/pages/insights.liquid"

}

# ============================================================================
# Comandos
# ============================================================================
cmd_plan() {
  info "ambiente:           $ENVIRONMENT"
  info "admin URL:          $API_BASE"
  info "product esperado:   $PRODUCT_SYSTEM_NAME"
  info "plan desejado:      '$PLAN_NAME' (approval_required=true)"
  info "activedoc:          $ACTIVEDOC_SYSTEM_NAME  ($ACTIVEDOC_FILE)"
  info "templates:          layouts/main_layout, partials/menu, pages/{homepage,documentation,guia,api-reference}"
  printf '\n'

  local sid; sid=$(find_product_id || true)
  [[ -n "$sid" ]] && ok "product existente id=$sid" || warn "product nao encontrado — rode apply.sh antes"

  if [[ -n "$sid" ]]; then
    local pid; pid=$(find_plan_id "$sid" || true)
    [[ -n "$pid" ]] && ok "plan existente id=$pid" || warn "plan sera criado"
  fi

  local did; did=$(find_activedoc_id || true)
  [[ -n "$did" ]] && ok "activedoc existente id=$did" || warn "activedoc sera criado"

  refresh_cms_cache
  for sn in main_layout menu homepage documentation guia; do
    local tid; tid=$(find_template_id "$sn")
    [[ -n "$tid" ]] && ok "template $sn existente id=$tid" || warn "template $sn sera criado"
  done
}

cmd_apply() {
  info "== $ENVIRONMENT == apply dev portal"
  ensure_approval_plan >/dev/null
  ensure_activedoc >/dev/null
  ensure_templates
  ok "dev portal aplicado — portal: https://$(echo "$API_BASE" | sed 's|https://||; s|-admin\.|\.|')"
}

cmd_apply_plan()       { ensure_approval_plan >/dev/null; }
cmd_apply_activedoc()  { ensure_activedoc     >/dev/null; }
cmd_apply_templates()  { ensure_templates; }

cmd_delete_plan() {
  [[ "${3:-}" == "--yes" ]] || err "destrutivo — passe '--yes': $0 $ENVIRONMENT delete-plan --yes"
  local sid pid
  sid=$(find_product_id) || err "product nao existe"
  pid=$(find_plan_id "$sid" || true)
  [[ -n "$pid" ]] || { warn "plan nao existe"; exit 0; }
  info "deletando plan $pid"
  _curl DELETE "/admin/api/services/$sid/application_plans/$pid.json" >/dev/null
  ok "plan deletado"
}

case "$COMMAND" in
  plan)             cmd_plan ;;
  apply)            cmd_apply ;;
  apply-plan)       cmd_apply_plan ;;
  apply-activedoc)  cmd_apply_activedoc ;;
  apply-templates)  cmd_apply_templates ;;
  delete-plan)      cmd_delete_plan "$@" ;;
  *) err "comando invalido: $COMMAND" ;;
esac
