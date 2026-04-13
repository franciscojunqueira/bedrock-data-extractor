#!/usr/bin/env bash
# =============================================================================
# Load test — envia arquivos de teste via API simulando múltiplos clients.
# Autor: Arquitetura de TI — Orizon
# Data:  2026-04-12
#
#
# Usa os arquivos em tests/regression/inputs/ e distribui round-robin entre
# os clients 3scale configurados. Tokens OIDC sao renovados automaticamente
# a cada batch para evitar expiração.
#
# PRE-REQUISITOS
#   - curl instalado
#   - Arquivo .env.loadtest na raiz do repo (veja .env.loadtest.example)
#   - Acesso de rede ao SSO e à API
#
# USO
#   ./scripts/testing/load-test.sh                    # defaults: todos os arquivos, 4 paralelos
#   ./scripts/testing/load-test.sh -c 6               # 6 requests simultâneos
#   ./scripts/testing/load-test.sh -n 20              # apenas os primeiros 20 arquivos
#   ./scripts/testing/load-test.sh -s tiss-medico     # schema específico (default: tiss-medico)
#   ./scripts/testing/load-test.sh -d /path/to/files  # diretório de inputs customizado
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------
CONCURRENCY=4
MAX_FILES=0        # 0 = all
SCHEMA="tiss-medico"
INPUT_DIR="${REPO_ROOT}/tests/regression/inputs"
BATCH_SIZE=12      # renew tokens every N files
TIMEOUT=120        # curl max-time per request (seconds)

# ---------------------------------------------------------------------------
# CLI args
# ---------------------------------------------------------------------------
usage() {
  cat <<EOF
Uso: $(basename "$0") [opções]

Opções:
  -c NUM   Concorrência (default: $CONCURRENCY)
  -n NUM   Máximo de arquivos a enviar, 0=todos (default: todos)
  -s NAME  Schema de extração (default: $SCHEMA)
  -d DIR   Diretório de arquivos de entrada (default: tests/regression/inputs/)
  -b NUM   Batch size para renovar tokens (default: $BATCH_SIZE)
  -h       Mostra esta ajuda
EOF
  exit 0
}

while getopts "c:n:s:d:b:h" opt; do
  case $opt in
    c) CONCURRENCY="$OPTARG" ;;
    n) MAX_FILES="$OPTARG" ;;
    s) SCHEMA="$OPTARG" ;;
    d) INPUT_DIR="$OPTARG" ;;
    b) BATCH_SIZE="$OPTARG" ;;
    h) usage ;;
    *) usage ;;
  esac
done

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
err()  { printf '\033[31m[erro]\033[0m %s\n' "$*" >&2; exit 1; }
info() { printf '\033[36m[info]\033[0m %s\n' "$*" >&2; }
ok()   { printf '\033[32m[ ok ]\033[0m %s\n' "$*" >&2; }
warn() { printf '\033[33m[warn]\033[0m %s\n' "$*" >&2; }

# ---------------------------------------------------------------------------
# Load config
# ---------------------------------------------------------------------------
LOADTEST_ENV="${REPO_ROOT}/.env.loadtest"
[ -f "$LOADTEST_ENV" ] || err "Arquivo $LOADTEST_ENV não encontrado. Crie a partir de .env.loadtest.example"
# shellcheck source=/dev/null
source "$LOADTEST_ENV"

[ -n "${API_URL:-}" ]  || err "API_URL não definida em .env.loadtest"
[ -n "${SSO_URL:-}" ]  || err "SSO_URL não definida em .env.loadtest"
[ -n "${CLIENTS:-}" ]  || err "CLIENTS não definida em .env.loadtest"

# ---------------------------------------------------------------------------
# Parse clients (formato: "client_id:client_secret,client_id:client_secret,...")
# ---------------------------------------------------------------------------
IFS=',' read -ra CLIENT_PAIRS <<< "$CLIENTS"
declare -a CLIENT_IDS=()
declare -a CLIENT_SECRETS=()

for pair in "${CLIENT_PAIRS[@]}"; do
  cid="${pair%%:*}"
  csecret="${pair#*:}"
  [ -n "$cid" ] && [ -n "$csecret" ] || err "Formato inválido em CLIENTS: '$pair' (esperado client_id:client_secret)"
  CLIENT_IDS+=("$cid")
  CLIENT_SECRETS+=("$csecret")
done

NUM_CLIENTS=${#CLIENT_IDS[@]}
[ "$NUM_CLIENTS" -gt 0 ] || err "Nenhum client configurado em CLIENTS"

# ---------------------------------------------------------------------------
# Collect files
# ---------------------------------------------------------------------------
[ -d "$INPUT_DIR" ] || err "Diretório de inputs não existe: $INPUT_DIR"

FILES=()
for f in "$INPUT_DIR"/*; do
  [ -f "$f" ] || continue
  FILES+=("$f")
done

[ "${#FILES[@]}" -gt 0 ] || err "Nenhum arquivo encontrado em $INPUT_DIR"

if [ "$MAX_FILES" -gt 0 ] && [ "$MAX_FILES" -lt "${#FILES[@]}" ]; then
  FILES=("${FILES[@]:0:$MAX_FILES}")
fi

TOTAL=${#FILES[@]}

# ---------------------------------------------------------------------------
# Token management
# ---------------------------------------------------------------------------
declare -a TOKENS=()

get_tokens() {
  TOKENS=()
  for idx in $(seq 0 $((NUM_CLIENTS - 1))); do
    cid="${CLIENT_IDS[$idx]}"
    secret="${CLIENT_SECRETS[$idx]}"
    token=$(curl -sk -X POST "$SSO_URL" \
      -d "grant_type=client_credentials" \
      -d "client_id=${cid}" \
      -d "client_secret=${secret}" | python3 -c "import sys,json; print(json.load(sys.stdin).get('access_token',''))" 2>/dev/null)
    if [ -z "$token" ]; then
      err "Falha ao obter token para client '$cid'"
    fi
    TOKENS+=("$token")
  done
  info "tokens renovados para $NUM_CLIENTS clients"
}

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
echo ""
info "=== Load Test ==="
info "API:          $API_URL"
info "SSO:          $SSO_URL"
info "Schema:       $SCHEMA"
info "Arquivos:     $TOTAL"
info "Clients:      $NUM_CLIENTS (${CLIENT_IDS[*]})"
info "Concorrência: $CONCURRENCY"
info "Batch:        $BATCH_SIZE (renovar tokens)"
echo ""

get_tokens

# ---------------------------------------------------------------------------
# Counters (via temp files for subshell safety)
# ---------------------------------------------------------------------------
COUNTER_DIR=$(mktemp -d)
echo 0 > "$COUNTER_DIR/ok"
echo 0 > "$COUNTER_DIR/fail"
trap 'rm -rf "$COUNTER_DIR"' EXIT

# ---------------------------------------------------------------------------
# Submit loop
# ---------------------------------------------------------------------------
for ((i=0; i<TOTAL; i++)); do
  # Renew tokens every BATCH_SIZE files
  if [ $((i % BATCH_SIZE)) -eq 0 ] && [ "$i" -gt 0 ]; then
    wait
    get_tokens
  fi

  f="${FILES[$i]}"
  cidx=$((i % NUM_CLIENTS))
  cid="${CLIENT_IDS[$cidx]}"
  token="${TOKENS[$cidx]}"
  fname=$(basename "$f")
  seq=$((i + 1))

  (
    result=$(curl -sk -X POST "${API_URL}/api/extract" \
      -H "Authorization: Bearer ${token}" \
      -F "file=@${f}" \
      -F "schema=${SCHEMA}" \
      -w "\n%{http_code}" \
      --max-time "$TIMEOUT" 2>&1)

    http_code=$(echo "$result" | tail -1)
    if [ "$http_code" = "200" ]; then
      ok "[${seq}/${TOTAL}] ${cid:0:20}  ${fname}"
      echo 1 >> "$COUNTER_DIR/ok"
    else
      warn "[${seq}/${TOTAL}] HTTP ${http_code}  ${cid:0:20}  ${fname}"
      echo 1 >> "$COUNTER_DIR/fail"
    fi
  ) &

  # Limit concurrency
  running=$(jobs -rp | wc -l)
  while [ "$running" -ge "$CONCURRENCY" ]; do
    sleep 0.3
    running=$(jobs -rp | wc -l)
  done
done

wait

# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------
OK_COUNT=$(wc -l < "$COUNTER_DIR/ok" | tr -d ' ')
FAIL_COUNT=$(wc -l < "$COUNTER_DIR/fail" | tr -d ' ')

echo ""
echo "============================================"
ok   "Carga completa"
info "Total:  $TOTAL"
info "OK:     $OK_COUNT"
[ "$FAIL_COUNT" -gt 0 ] && warn "Erros:  $FAIL_COUNT" || info "Erros:  0"
info "Clients: ${CLIENT_IDS[*]}"
echo "============================================"
