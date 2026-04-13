#!/usr/bin/env bash
# =============================================================================
# Classification E2E test — valida POST /api/classify, schema=auto (sync) e
# schema=auto (async) contra endpoints reais usando os arquivos de regressao.
# Autor: Arquitetura de TI — Orizon
# Data:  2026-04-13
#
# Usa os arquivos em tests/regression/inputs/ (PDFs + imagens) e roda 3 fases
# independentes. Use --phase para executar apenas as fases desejadas.
#
# PRE-REQUISITOS
#   - curl + jq instalados
#   - Arquivo .env.loadtest na raiz do repo (veja .env.loadtest.example)
#   - Acesso de rede ao SSO e à API
#
# USO
#   ./scripts/testing/test-classification.sh                        # todas as fases
#   ./scripts/testing/test-classification.sh --phase classify       # so POST /api/classify
#   ./scripts/testing/test-classification.sh --phase sync           # so POST /api/extract schema=auto
#   ./scripts/testing/test-classification.sh --phase async          # so POST /api/extract/async schema=auto
#   ./scripts/testing/test-classification.sh --phase classify,sync  # duas fases
#   ./scripts/testing/test-classification.sh -n 5                   # primeiros 5 arquivos
#   ./scripts/testing/test-classification.sh -n 5 --images-only     # so imagens
#   ./scripts/testing/test-classification.sh -n 5 --pdfs-only       # so PDFs
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------
PHASES="classify,sync,async,feedback"
MAX_FILES=0         # 0 = all
INPUT_DIR="${REPO_ROOT}/tests/regression/inputs"
TIMEOUT=120         # curl max-time per request (seconds)
POLL_INTERVAL=5     # async polling interval
POLL_TIMEOUT=180    # async max wait per job
TOKEN_BATCH=20      # renew token every N files
FILTER=""           # "" = all, "pdf" = PDFs only, "image" = images only
MIN_CONFIDENCE=0.0  # minimum acceptable confidence (0.0 = any)
JSON_REPORT=""      # path for optional JSON report

# ---------------------------------------------------------------------------
# CLI args
# ---------------------------------------------------------------------------
usage() {
  cat <<EOF
Uso: $(basename "$0") [opcoes]

Opcoes:
  --phase FASES  Fases a executar, separadas por virgula (default: classify,sync,async,feedback)
                   classify — POST /api/classify (classificacao sem extracao)
                   sync     — POST /api/extract schema=auto (classificacao + extracao sincrona)
                   async    — POST /api/extract/async schema=auto (classificacao + extracao assincrona)
                   feedback — Fluxo completo: extract auto → confirmar → corrigir → quality check
  -n NUM         Maximo de arquivos a testar, 0=todos (default: todos)
  -d DIR         Diretorio de inputs (default: tests/regression/inputs/)
  --pdfs-only    Testar apenas PDFs
  --images-only  Testar apenas imagens (JPEG, PNG, TIFF, BMP)
  --min-conf N   Confidence minima aceitavel, 0.0-1.0 (default: $MIN_CONFIDENCE)
  --json PATH    Salvar relatorio JSON no caminho especificado
  -h, --help     Mostra esta ajuda
EOF
  exit 0
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --phase)    PHASES="$2"; shift 2 ;;
    -n)         MAX_FILES="$2"; shift 2 ;;
    -d)         INPUT_DIR="$2"; shift 2 ;;
    --pdfs-only)   FILTER="pdf"; shift ;;
    --images-only) FILTER="image"; shift ;;
    --min-conf) MIN_CONFIDENCE="$2"; shift 2 ;;
    --json)     JSON_REPORT="$2"; shift 2 ;;
    -h|--help)  usage ;;
    *)          echo "Opcao desconhecida: $1" >&2; usage ;;
  esac
done

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
err()  { printf '\033[31m[FAIL]\033[0m %s\n' "$*" >&2; }
info() { printf '\033[36m[info]\033[0m %s\n' "$*" >&2; }
ok()   { printf '\033[32m[ OK ]\033[0m %s\n' "$*" >&2; }
warn() { printf '\033[33m[warn]\033[0m %s\n' "$*" >&2; }
bold() { printf '\033[1m%s\033[0m\n' "$*" >&2; }

# Check jq
command -v jq >/dev/null 2>&1 || { echo "jq is required. Install with: brew install jq" >&2; exit 1; }

# ---------------------------------------------------------------------------
# Load config (reusa .env.loadtest do load-test.sh)
# ---------------------------------------------------------------------------
LOADTEST_ENV="${REPO_ROOT}/.env.loadtest"
[ -f "$LOADTEST_ENV" ] || { echo "Arquivo $LOADTEST_ENV nao encontrado. Crie a partir de .env.loadtest.example" >&2; exit 1; }
# shellcheck source=/dev/null
source "$LOADTEST_ENV"

[ -n "${API_URL:-}" ] || { echo "API_URL nao definida em .env.loadtest" >&2; exit 1; }
[ -n "${SSO_URL:-}" ] || { echo "SSO_URL nao definida em .env.loadtest" >&2; exit 1; }
[ -n "${CLIENTS:-}" ] || { echo "CLIENTS nao definida em .env.loadtest" >&2; exit 1; }

# Use first client for tests
CLIENT_ID="${CLIENTS%%:*}"
_rest="${CLIENTS#*:}"
CLIENT_SECRET="${_rest%%,*}"

# ---------------------------------------------------------------------------
# Get OIDC token
# ---------------------------------------------------------------------------
get_token() {
  local token
  token=$(curl -sk -X POST "$SSO_URL" \
    -d "grant_type=client_credentials" \
    -d "client_id=${CLIENT_ID}" \
    -d "client_secret=${CLIENT_SECRET}" 2>/dev/null \
    | jq -r '.access_token // empty')
  [ -n "$token" ] || { echo "Falha ao obter token para client '$CLIENT_ID'" >&2; exit 1; }
  echo "$token"
}

# ---------------------------------------------------------------------------
# Collect files
# ---------------------------------------------------------------------------
[ -d "$INPUT_DIR" ] || { echo "Diretorio de inputs nao existe: $INPUT_DIR" >&2; exit 1; }

FILES=()
for f in "$INPUT_DIR"/*; do
  [ -f "$f" ] || continue
  ext="${f##*.}"
  ext_lower=$(echo "$ext" | tr '[:upper:]' '[:lower:]')

  case "$FILTER" in
    pdf)
      [[ "$ext_lower" == "pdf" ]] || continue ;;
    image)
      [[ "$ext_lower" =~ ^(jpg|jpeg|png|tiff|tif|bmp)$ ]] || continue ;;
    *)
      [[ "$ext_lower" =~ ^(pdf|jpg|jpeg|png|tiff|tif|bmp)$ ]] || continue ;;
  esac

  FILES+=("$f")
done

[ "${#FILES[@]}" -gt 0 ] || { echo "Nenhum arquivo encontrado em $INPUT_DIR (filtro: ${FILTER:-todos})" >&2; exit 1; }

if [ "$MAX_FILES" -gt 0 ] && [ "$MAX_FILES" -lt "${#FILES[@]}" ]; then
  FILES=("${FILES[@]:0:$MAX_FILES}")
fi

TOTAL=${#FILES[@]}

# ---------------------------------------------------------------------------
# Parse phases
# ---------------------------------------------------------------------------
RUN_CLASSIFY=false
RUN_SYNC=false
RUN_ASYNC=false
RUN_FEEDBACK=false

IFS=',' read -ra PHASE_LIST <<< "$PHASES"
for p in "${PHASE_LIST[@]}"; do
  case "$p" in
    classify) RUN_CLASSIFY=true ;;
    sync)     RUN_SYNC=true ;;
    async)    RUN_ASYNC=true ;;
    feedback) RUN_FEEDBACK=true ;;
    *)        echo "Fase desconhecida: '$p' (opcoes: classify, sync, async, feedback)" >&2; exit 1 ;;
  esac
done

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
echo ""
bold "=== Classification E2E Test ==="
info "API:       $API_URL"
info "Client:    $CLIENT_ID"
info "Arquivos:  $TOTAL (filtro: ${FILTER:-todos})"
info "Fases:     $PHASES"
info "Min conf:  $MIN_CONFIDENCE"
[ -n "$JSON_REPORT" ] && info "JSON:      $JSON_REPORT"
echo ""

TOKEN=$(get_token)
info "Token OIDC obtido (renovacao a cada $TOKEN_BATCH arquivos)"

# Renew token if needed (call at start of each file loop iteration)
maybe_renew_token() {
  local idx=$1
  if [ "$idx" -gt 0 ] && [ $((idx % TOKEN_BATCH)) -eq 0 ]; then
    TOKEN=$(get_token)
    info "Token renovado (apos $idx arquivos)"
  fi
}

# ---------------------------------------------------------------------------
# JSON report accumulator
# ---------------------------------------------------------------------------
REPORT_DIR=$(mktemp -d)
trap 'rm -rf "$REPORT_DIR"' EXIT

# ---------------------------------------------------------------------------
# Phase 1: POST /api/classify
# ---------------------------------------------------------------------------
if $RUN_CLASSIFY; then
  bold "--- Fase 1: POST /api/classify ---"
  PHASE_OK=0
  PHASE_FAIL=0
  PHASE_LOW=0

  for ((i=0; i<TOTAL; i++)); do
    maybe_renew_token "$i"
    f="${FILES[$i]}"
    fname=$(basename "$f")
    seq=$((i + 1))

    result=$(curl -sk -X POST "${API_URL}/api/classify" \
      -H "Authorization: Bearer ${TOKEN}" \
      -F "file=@${f}" \
      -w "\n%{http_code}" \
      --max-time "$TIMEOUT" 2>&1) || true

    http_code=$(echo "$result" | tail -1)
    body=$(echo "$result" | sed '$d')

    if [ "$http_code" = "200" ]; then
      doc_type=$(echo "$body" | jq -r '.document_type // "?"')
      schema=$(echo "$body" | jq -r '.recommended_schema // "?"')
      confidence=$(echo "$body" | jq -r '.confidence // 0')
      method=$(echo "$body" | jq -r '.method // "?"')

      # Save for report
      echo "$body" > "$REPORT_DIR/classify_${fname}.json"

      low_flag=""
      if (( $(echo "$confidence < $MIN_CONFIDENCE" | bc -l 2>/dev/null || echo 0) )); then
        low_flag=" [LOW CONF]"
        ((PHASE_LOW++)) || true
      fi

      ok "[${seq}/${TOTAL}] ${fname}  →  ${schema} (${confidence}, ${method})${low_flag}"
      ((PHASE_OK++)) || true
    else
      err "[${seq}/${TOTAL}] HTTP ${http_code}  ${fname}"
      echo "$body" > "$REPORT_DIR/classify_${fname}_error.txt"
      ((PHASE_FAIL++)) || true
    fi
  done

  echo ""
  info "classify: ${PHASE_OK} OK, ${PHASE_FAIL} erros, ${PHASE_LOW} low-confidence"
  echo ""
fi

# ---------------------------------------------------------------------------
# Phase 2: POST /api/extract schema=auto (sync)
# ---------------------------------------------------------------------------
if $RUN_SYNC; then
  bold "--- Fase 2: POST /api/extract schema=auto ---"
  PHASE_OK=0
  PHASE_FAIL=0
  PHASE_LOW=0

  for ((i=0; i<TOTAL; i++)); do
    maybe_renew_token "$i"
    f="${FILES[$i]}"
    fname=$(basename "$f")
    seq=$((i + 1))

    result=$(curl -sk -X POST "${API_URL}/api/extract" \
      -H "Authorization: Bearer ${TOKEN}" \
      -F "file=@${f}" \
      -F "schema=auto" \
      -w "\n%{http_code}" \
      --max-time "$TIMEOUT" 2>&1) || true

    http_code=$(echo "$result" | tail -1)
    body=$(echo "$result" | sed '$d')

    if [ "$http_code" = "200" ]; then
      success=$(echo "$body" | jq -r '.success // false')
      schema=$(echo "$body" | jq -r '.schema // "?"')
      has_classif=$(echo "$body" | jq 'has("classification")')
      classif_conf=$(echo "$body" | jq -r '.classification.confidence // "N/A"')
      classif_method=$(echo "$body" | jq -r '.classification.method // "N/A"')
      num_fields=$(echo "$body" | jq '.data | length')

      echo "$body" > "$REPORT_DIR/sync_${fname}.json"

      status_str="success=${success}, schema=${schema}, fields=${num_fields}"
      if [ "$has_classif" = "true" ]; then
        status_str="${status_str}, classif=${classif_conf}/${classif_method}"
      fi

      low_flag=""
      if [ "$has_classif" = "true" ] && (( $(echo "$classif_conf < $MIN_CONFIDENCE" | bc -l 2>/dev/null || echo 0) )); then
        low_flag=" [LOW CONF]"
        ((PHASE_LOW++)) || true
      fi

      ok "[${seq}/${TOTAL}] ${fname}  →  ${status_str}${low_flag}"
      ((PHASE_OK++)) || true
    else
      err "[${seq}/${TOTAL}] HTTP ${http_code}  ${fname}"
      echo "$body" > "$REPORT_DIR/sync_${fname}_error.txt"
      ((PHASE_FAIL++)) || true
    fi
  done

  echo ""
  info "sync auto: ${PHASE_OK} OK, ${PHASE_FAIL} erros, ${PHASE_LOW} low-confidence"
  echo ""
fi

# ---------------------------------------------------------------------------
# Phase 3: POST /api/extract/async schema=auto + poll
# ---------------------------------------------------------------------------
if $RUN_ASYNC; then
  bold "--- Fase 3: POST /api/extract/async schema=auto ---"
  PHASE_OK=0
  PHASE_FAIL=0
  PHASE_LOW=0

  for ((i=0; i<TOTAL; i++)); do
    maybe_renew_token "$i"
    f="${FILES[$i]}"
    fname=$(basename "$f")
    seq=$((i + 1))

    # Submit
    submit_result=$(curl -sk -X POST "${API_URL}/api/extract/async" \
      -H "Authorization: Bearer ${TOKEN}" \
      -F "file=@${f}" \
      -F "schema=auto" \
      -w "\n%{http_code}" \
      --max-time "$TIMEOUT" 2>&1) || true

    submit_code=$(echo "$submit_result" | tail -1)
    submit_body=$(echo "$submit_result" | sed '$d')

    if [ "$submit_code" != "202" ]; then
      err "[${seq}/${TOTAL}] Submit HTTP ${submit_code}  ${fname}"
      echo "$submit_body" > "$REPORT_DIR/async_${fname}_error.txt"
      ((PHASE_FAIL++)) || true
      continue
    fi

    job_id=$(echo "$submit_body" | jq -r '.job_id')
    info "[${seq}/${TOTAL}] ${fname} submitted → ${job_id}"

    # Poll
    elapsed=0
    final_status=""
    while [ "$elapsed" -lt "$POLL_TIMEOUT" ]; do
      sleep "$POLL_INTERVAL"
      elapsed=$((elapsed + POLL_INTERVAL))

      poll_result=$(curl -sk "${API_URL}/api/extract/jobs/${job_id}" \
        -H "Authorization: Bearer ${TOKEN}" \
        -w "\n%{http_code}" \
        --max-time 30 2>&1) || true

      poll_code=$(echo "$poll_result" | tail -1)
      poll_body=$(echo "$poll_result" | sed '$d')

      if [ "$poll_code" != "200" ]; then
        continue
      fi

      status=$(echo "$poll_body" | jq -r '.status')
      if [ "$status" = "done" ] || [ "$status" = "error" ]; then
        final_status="$status"
        break
      fi
    done

    if [ "$final_status" = "done" ]; then
      schema=$(echo "$poll_body" | jq -r '.schema // "?"')
      has_classif=$(echo "$poll_body" | jq 'has("classification")')
      classif_conf=$(echo "$poll_body" | jq -r '.classification.confidence // "N/A"')
      classif_method=$(echo "$poll_body" | jq -r '.classification.method // "N/A"')

      echo "$poll_body" > "$REPORT_DIR/async_${fname}.json"

      status_str="schema=${schema}"
      if [ "$has_classif" = "true" ]; then
        status_str="${status_str}, classif=${classif_conf}/${classif_method}"
      fi

      low_flag=""
      if [ "$has_classif" = "true" ] && (( $(echo "$classif_conf < $MIN_CONFIDENCE" | bc -l 2>/dev/null || echo 0) )); then
        low_flag=" [LOW CONF]"
        ((PHASE_LOW++)) || true
      fi

      ok "[${seq}/${TOTAL}] ${fname}  →  ${status_str} (${elapsed}s)${low_flag}"
      ((PHASE_OK++)) || true
    elif [ "$final_status" = "error" ]; then
      error_msg=$(echo "$poll_body" | jq -r '.error // "unknown"')
      err "[${seq}/${TOTAL}] ${fname}  →  error: ${error_msg}"
      echo "$poll_body" > "$REPORT_DIR/async_${fname}_error.json"
      ((PHASE_FAIL++)) || true
    else
      err "[${seq}/${TOTAL}] ${fname}  →  timeout (${POLL_TIMEOUT}s)"
      ((PHASE_FAIL++)) || true
    fi
  done

  echo ""
  info "async auto: ${PHASE_OK} OK, ${PHASE_FAIL} erros, ${PHASE_LOW} low-confidence"
  echo ""
fi

# ---------------------------------------------------------------------------
# Phase 4: Feedback flow (classify + confirm/correct + quality check)
# ---------------------------------------------------------------------------
if $RUN_FEEDBACK; then
  bold "--- Fase 4: Feedback flow ---"
  PHASE_OK=0
  PHASE_FAIL=0

  # Step 1: classify a file to get a classification id
  info "Step 1: Classificando arquivo para obter classification id..."
  f="${FILES[0]}"
  fname=$(basename "$f")

  result=$(curl -sk -X POST "${API_URL}/api/extract" \
    -H "Authorization: Bearer ${TOKEN}" \
    -F "file=@${f}" \
    -F "schema=auto" \
    -w "\n%{http_code}" \
    --max-time "$TIMEOUT" 2>&1) || true

  http_code=$(echo "$result" | tail -1)
  body=$(echo "$result" | sed '$d')

  if [ "$http_code" != "200" ]; then
    err "Step 1 falhou: HTTP ${http_code} ao extrair ${fname}"
    ((PHASE_FAIL++)) || true
  else
    classif_id=$(echo "$body" | jq -r '.classification.id // empty')
    if [ -z "$classif_id" ]; then
      err "Step 1: response nao contem classification.id"
      ((PHASE_FAIL++)) || true
    else
      ok "Step 1: ${fname} → classif_id=${classif_id}"
      ((PHASE_OK++)) || true

      # Step 2: Send "confirmed" feedback
      info "Step 2: Enviando feedback confirmed=true para ${classif_id}..."
      fb_result=$(curl -sk -X POST "${API_URL}/api/classifications/${classif_id}/feedback" \
        -H "Authorization: Bearer ${TOKEN}" \
        -H "Content-Type: application/json" \
        -d '{"confirmed": true}' \
        -w "\n%{http_code}" \
        --max-time 30 2>&1) || true

      fb_code=$(echo "$fb_result" | tail -1)
      if [ "$fb_code" = "200" ]; then
        ok "Step 2: feedback confirmado (HTTP 200)"
        ((PHASE_OK++)) || true
      else
        err "Step 2: HTTP ${fb_code}"
        ((PHASE_FAIL++)) || true
      fi

      # Step 3: Classify another file and send correction
      if [ "$TOTAL" -ge 2 ]; then
        info "Step 3: Classificando segundo arquivo para testar correcao..."
        maybe_renew_token 1
        f2="${FILES[1]}"
        fname2=$(basename "$f2")

        result2=$(curl -sk -X POST "${API_URL}/api/extract" \
          -H "Authorization: Bearer ${TOKEN}" \
          -F "file=@${f2}" \
          -F "schema=auto" \
          -w "\n%{http_code}" \
          --max-time "$TIMEOUT" 2>&1) || true

        http_code2=$(echo "$result2" | tail -1)
        body2=$(echo "$result2" | sed '$d')

        if [ "$http_code2" = "200" ]; then
          classif_id2=$(echo "$body2" | jq -r '.classification.id // empty')
          if [ -n "$classif_id2" ]; then
            ok "Step 3: ${fname2} → classif_id=${classif_id2}"

            # Get current schema to use as correction target
            schema_used=$(echo "$body2" | jq -r '.schema // "tiss-medico"')

            info "Step 3b: Enviando feedback correcao para ${classif_id2}..."
            fb_result2=$(curl -sk -X POST "${API_URL}/api/classifications/${classif_id2}/feedback" \
              -H "Authorization: Bearer ${TOKEN}" \
              -H "Content-Type: application/json" \
              -d "{\"confirmed\": false, \"corrected_schema\": \"${schema_used}\"}" \
              -w "\n%{http_code}" \
              --max-time 30 2>&1) || true

            fb_code2=$(echo "$fb_result2" | tail -1)
            if [ "$fb_code2" = "200" ]; then
              ok "Step 3b: correcao registrada (HTTP 200)"
              ((PHASE_OK++)) || true
            else
              err "Step 3b: HTTP ${fb_code2}"
              ((PHASE_FAIL++)) || true
            fi
          else
            err "Step 3: response sem classification.id"
            ((PHASE_FAIL++)) || true
          fi
        else
          err "Step 3: HTTP ${http_code2} ao extrair ${fname2}"
          ((PHASE_FAIL++)) || true
        fi
      fi

      # Step 4: Check quality endpoint
      info "Step 4: Verificando GET /api/classifications/quality..."
      maybe_renew_token 2
      qual_result=$(curl -sk "${API_URL}/api/classifications/quality?days=30" \
        -H "Authorization: Bearer ${TOKEN}" \
        -w "\n%{http_code}" \
        --max-time 30 2>&1) || true

      qual_code=$(echo "$qual_result" | tail -1)
      qual_body=$(echo "$qual_result" | sed '$d')

      if [ "$qual_code" = "200" ]; then
        total_fb=$(echo "$qual_body" | jq -r '.total_feedbacks // 0')
        accuracy=$(echo "$qual_body" | jq -r '.accuracy_pct // "null"')
        correct=$(echo "$qual_body" | jq -r '.total_correct // 0')
        incorrect=$(echo "$qual_body" | jq -r '.total_incorrect // 0')
        ok "Step 4: quality OK — feedbacks=${total_fb}, accuracy=${accuracy}%, correct=${correct}, incorrect=${incorrect}"
        echo "$qual_body" > "$REPORT_DIR/quality.json"
        ((PHASE_OK++)) || true
      else
        err "Step 4: HTTP ${qual_code}"
        ((PHASE_FAIL++)) || true
      fi
    fi
  fi

  echo ""
  info "feedback: ${PHASE_OK} OK, ${PHASE_FAIL} erros"
  echo ""
fi

# ---------------------------------------------------------------------------
# JSON report
# ---------------------------------------------------------------------------
if [ -n "$JSON_REPORT" ]; then
  info "Gerando relatorio JSON em $JSON_REPORT"

  # Aggregate all results
  {
    echo "{"
    echo "  \"timestamp\": \"$(date -u +%Y-%m-%dT%H:%M:%SZ)\","
    echo "  \"api_url\": \"$API_URL\","
    echo "  \"client_id\": \"$CLIENT_ID\","
    echo "  \"phases\": \"$PHASES\","
    echo "  \"total_files\": $TOTAL,"
    echo "  \"filter\": \"${FILTER:-all}\","
    echo "  \"results\": {"

    first=true
    for f in "$REPORT_DIR"/*.json; do
      [ -f "$f" ] || continue
      key=$(basename "$f" .json)
      if $first; then first=false; else echo ","; fi
      printf '    "%s": %s' "$key" "$(cat "$f")"
    done

    echo ""
    echo "  }"
    echo "}"
  } > "$JSON_REPORT"

  ok "Relatorio salvo: $JSON_REPORT"
fi

# ---------------------------------------------------------------------------
# Final summary
# ---------------------------------------------------------------------------
echo ""
bold "============================================"
ok   "Classification E2E test completo"
info "Fases executadas: $PHASES"
info "Arquivos testados: $TOTAL"
bold "============================================"
