#!/usr/bin/env bash
# =============================================================================
# Keycloak (RHSSO) — Web Origins setup para CORS do Dev Portal
# Autor: Arquitetura de TI — Orizon
# Data:  2026-04-12
#
# =============================================================================
#
# Cria/atualiza um client public dedicado 'devportal-swagger' no realm do
# RHSSO usado pelo 3scale. Unico proposito desse client: adicionar o origin
# do Dev Portal ao conjunto de Web Origins do realm, para que o Keycloak
# emita os headers Access-Control-Allow-Origin no /token endpoint quando o
# Swagger UI do /docs fizer o POST de client_credentials.
#
# O client e public, sem flows habilitados — nao e usado para autenticacao
# de usuarios. As credenciais que o Swagger UI usa no botao 'Authorize' sao
# as de Applications aprovadas no Dev Portal (clients separados criados
# pelo Zync automaticamente).
#
# Usa as credenciais do client '3scale-admin' embutidas em OIDC_ISSUER_ENDPOINT
# de scripts/3scale/env.<env>.sh — mesmo segredo ja usado pelo Zync.
#
# USO:
#   ./scripts/3scale/apply-keycloak-cors.sh <dev|hml|prd> <plan|apply|delete>
#   ./scripts/3scale/apply-keycloak-cors.sh <env> apply-app <clientId>
#
# O subcomando 'apply-app <clientId>' adiciona o webOrigin do Dev Portal ao
# client <clientId> — necessario para cada client de Application criado pelo
# Zync quando um usuario do dev portal aprova uma Application. Sem isso, o
# Swagger UI consegue fazer preflight OPTIONS mas a resposta do POST /token
# vem sem Access-Control-Allow-Origin (Keycloak emite CORS na resposta
# baseado no webOrigins do client autenticado, nao do realm).
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

ENVIRONMENT="${1:-}"
COMMAND="${2:-}"

err()  { printf '\033[31m[erro]\033[0m %s\n' "$*" >&2; exit 1; }
info() { printf '\033[36m[info]\033[0m %s\n' "$*" >&2; }
ok()   { printf '\033[32m[ ok ]\033[0m %s\n' "$*" >&2; }
warn() { printf '\033[33m[warn]\033[0m %s\n' "$*" >&2; }

[[ -n "$ENVIRONMENT" ]] || err "uso: $0 <dev|hml|prd> <plan|apply|delete>"
[[ "$ENVIRONMENT" =~ ^(dev|hml|prd)$ ]] || err "env invalido: $ENVIRONMENT"
[[ -n "$COMMAND" ]] || err "uso: $0 <env> <plan|apply|delete>"

ENV_FILE="$SCRIPT_DIR/env.$ENVIRONMENT.sh"
[[ -f "$ENV_FILE" ]] || err "falta $ENV_FILE"
# shellcheck disable=SC1090
source "$ENV_FILE"

: "${OIDC_ISSUER_ENDPOINT:?nao setado em $ENV_FILE}"
: "${THREESCALE_ADMIN_URL:?nao setado em $ENV_FILE}"

CLIENT_NAME="${KC_DEVPORTAL_CLIENT:-devportal-swagger}"
PORTAL_ORIGIN="${DEVPORTAL_ORIGIN:-$(echo "$THREESCALE_ADMIN_URL" | sed 's|-admin\.|.|')}"

# Parse do OIDC_ISSUER_ENDPOINT: https://<cid>:<secret>@<host>/auth/realms/<realm>
eval "$(python3 - <<PY
import os, re, urllib.parse, shlex
u = os.environ['OIDC_ISSUER_ENDPOINT']
m = re.match(r'https?://([^:]+):([^@]+)@([^/]+)(/auth/realms/[^/]+)', u)
if not m:
    raise SystemExit('OIDC_ISSUER_ENDPOINT nao bate com o formato esperado')
cid = m.group(1)
secret = urllib.parse.unquote(m.group(2))
host = m.group(3)
realm = m.group(4).rsplit('/', 1)[-1]
print(f'KC_ADMIN_CID={shlex.quote(cid)}')
print(f'KC_ADMIN_SECRET={shlex.quote(secret)}')
print(f'KC_HOST={shlex.quote("https://"+host)}')
print(f'KC_REALM={shlex.quote(realm)}')
PY
)"

info "realm:         $KC_REALM"
info "admin client:  $KC_ADMIN_CID"
info "target client: $CLIENT_NAME"
info "web origin:    $PORTAL_ORIGIN"

# ----- obter admin token ------------------------------------------------------
get_admin_token() {
  curl -sS --fail-with-body -X POST \
    "${KC_HOST}/auth/realms/${KC_REALM}/protocol/openid-connect/token" \
    -d grant_type=client_credentials \
    -d "client_id=${KC_ADMIN_CID}" \
    -d "client_secret=${KC_ADMIN_SECRET}" \
    | python3 -c "import sys,json;print(json.load(sys.stdin)['access_token'])"
}

KC_API="${KC_HOST}/auth/admin/realms/${KC_REALM}"

find_client_uuid() {
  local tok="$1"
  curl -sS -G "${KC_API}/clients" \
    --data-urlencode "clientId=${CLIENT_NAME}" \
    -H "Authorization: Bearer $tok" \
    | python3 -c "
import sys,json
c=json.load(sys.stdin)
print(c[0]['id'] if c else '')
"
}

desired_client_json() {
  python3 -c "
import json
print(json.dumps({
  'clientId': '$CLIENT_NAME',
  'name': 'Dev Portal Swagger UI (CORS only)',
  'description': 'Public client sem flows — unica funcao e registrar webOrigins para CORS do token endpoint usado pelo Swagger UI do 3scale Dev Portal.',
  'enabled': True,
  'publicClient': True,
  'bearerOnly': False,
  'standardFlowEnabled': False,
  'implicitFlowEnabled': False,
  'directAccessGrantsEnabled': False,
  'serviceAccountsEnabled': False,
  'webOrigins': ['$PORTAL_ORIGIN'],
  'redirectUris': [],
  'attributes': {},
}))
"
}

# ----- comandos ---------------------------------------------------------------
cmd_plan() {
  local tok; tok=$(get_admin_token)
  local uuid; uuid=$(find_client_uuid "$tok")
  if [[ -z "$uuid" ]]; then
    warn "client '$CLIENT_NAME' NAO existe — sera criado no apply"
    return 0
  fi
  info "client '$CLIENT_NAME' existe (uuid=$uuid)"
  local cur
  cur=$(curl -sS "${KC_API}/clients/${uuid}" -H "Authorization: Bearer $tok")
  echo "$cur" | PORTAL_ORIGIN="$PORTAL_ORIGIN" python3 -c "
import sys,json,os
origin=os.environ['PORTAL_ORIGIN']
c=json.load(sys.stdin)
print('  publicClient    :', c.get('publicClient'))
print('  webOrigins      :', c.get('webOrigins'))
print('  standardFlow    :', c.get('standardFlowEnabled'))
print('  serviceAccounts :', c.get('serviceAccountsEnabled'))
print()
drift=[]
if not c.get('publicClient'): drift.append('publicClient!=True')
if origin not in (c.get('webOrigins') or []): drift.append('origin ausente em webOrigins')
for f in ['standardFlowEnabled','implicitFlowEnabled','directAccessGrantsEnabled','serviceAccountsEnabled']:
    if c.get(f): drift.append(f'{f}=True (esperado False)')
print('drift:', drift if drift else 'nenhum — conforme')
"
}

cmd_apply() {
  local tok; tok=$(get_admin_token)
  local uuid; uuid=$(find_client_uuid "$tok")
  local body; body=$(desired_client_json)

  if [[ -z "$uuid" ]]; then
    info "criando client '$CLIENT_NAME'"
    curl -sS --fail-with-body -X POST "${KC_API}/clients" \
      -H "Authorization: Bearer $tok" \
      -H "Content-Type: application/json" \
      -d "$body" -i | head -1
    ok "client criado"
  else
    # Idempotencia: so atualiza se houver drift
    local cur drift
    cur=$(curl -sS "${KC_API}/clients/${uuid}" -H "Authorization: Bearer $tok")
    drift=$(echo "$cur" | PORTAL_ORIGIN="$PORTAL_ORIGIN" python3 -c "
import sys,json,os
origin=os.environ['PORTAL_ORIGIN']
c=json.load(sys.stdin)
drift=False
if not c.get('publicClient'): drift=True
if origin not in (c.get('webOrigins') or []): drift=True
for f in ['standardFlowEnabled','implicitFlowEnabled','directAccessGrantsEnabled','serviceAccountsEnabled']:
    if c.get(f): drift=True
print('drift' if drift else '')
")
    if [[ -z "$drift" ]]; then
      info "client '$CLIENT_NAME' ja esta conforme — skip"
      return 0
    fi
    info "atualizando client '$CLIENT_NAME' (drift detectado)"
    # PUT precisa do id e outros campos imutaveis; mescla com atual
    local merged
    merged=$(echo "$cur" | PORTAL_ORIGIN="$PORTAL_ORIGIN" python3 -c "
import sys,json,os
origin=os.environ['PORTAL_ORIGIN']
c=json.load(sys.stdin)
c['publicClient']=True
c['standardFlowEnabled']=False
c['implicitFlowEnabled']=False
c['directAccessGrantsEnabled']=False
c['serviceAccountsEnabled']=False
origins=set(c.get('webOrigins') or [])
origins.add(origin)
c['webOrigins']=sorted(origins)
print(json.dumps(c))
")
    curl -sS --fail-with-body -X PUT "${KC_API}/clients/${uuid}" \
      -H "Authorization: Bearer $tok" \
      -H "Content-Type: application/json" \
      -d "$merged" >/dev/null
    ok "client atualizado"
  fi
}

cmd_apply_app() {
  local target="${3:-}"
  [[ -n "$target" ]] || err "uso: $0 $ENVIRONMENT apply-app <clientId>"
  local tok; tok=$(get_admin_token)
  local uuid
  uuid=$(curl -sS -G "${KC_API}/clients" \
    --data-urlencode "clientId=${target}" \
    -H "Authorization: Bearer $tok" \
    | python3 -c "import sys,json;c=json.load(sys.stdin);print(c[0]['id'] if c else '')")
  [[ -n "$uuid" ]] || err "client '$target' nao encontrado no realm $KC_REALM"

  local cur drift
  cur=$(curl -sS "${KC_API}/clients/${uuid}" -H "Authorization: Bearer $tok")
  drift=$(echo "$cur" | PORTAL_ORIGIN="$PORTAL_ORIGIN" python3 -c "
import sys,json,os
origin=os.environ['PORTAL_ORIGIN']
c=json.load(sys.stdin)
print('drift' if origin not in (c.get('webOrigins') or []) else '')
")
  if [[ -z "$drift" ]]; then
    info "client '$target' ja tem webOrigin '$PORTAL_ORIGIN' — skip"
    return 0
  fi
  info "adicionando webOrigin '$PORTAL_ORIGIN' em client '$target' (uuid=$uuid)"
  local merged
  merged=$(echo "$cur" | PORTAL_ORIGIN="$PORTAL_ORIGIN" python3 -c "
import sys,json,os
origin=os.environ['PORTAL_ORIGIN']
c=json.load(sys.stdin)
origins=set(c.get('webOrigins') or [])
origins.add(origin)
c['webOrigins']=sorted(origins)
print(json.dumps(c))
")
  curl -sS --fail-with-body -X PUT "${KC_API}/clients/${uuid}" \
    -H "Authorization: Bearer $tok" \
    -H "Content-Type: application/json" \
    -d "$merged" >/dev/null
  ok "webOrigin adicionado em '$target'"
}

cmd_delete() {
  [[ "${3:-}" == "--yes" ]] || err "destrutivo — passe --yes"
  local tok; tok=$(get_admin_token)
  local uuid; uuid=$(find_client_uuid "$tok")
  [[ -n "$uuid" ]] || { warn "client nao existe"; exit 0; }
  info "deletando client uuid=$uuid"
  curl -sS --fail-with-body -X DELETE "${KC_API}/clients/${uuid}" \
    -H "Authorization: Bearer $tok" >/dev/null
  ok "deletado"
}

case "$COMMAND" in
  plan)       cmd_plan ;;
  apply)      cmd_apply ;;
  apply-app)  cmd_apply_app "$@" ;;
  delete)     cmd_delete "$@" ;;
  *) err "comando invalido: $COMMAND" ;;
esac
