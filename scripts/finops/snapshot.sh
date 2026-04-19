#!/usr/bin/env bash
# finops-snapshot: imprime e salva um mini-dashboard FinOps consolidado
# combinando 4 fontes:
#   1. LLM por tier  -> GET <APP_URL>/api/finops/spend-by-tier
#   2. Custo Azure MTD -> az consumption usage list (top 5 por serviço)
#   3. Redis stats    -> oc exec redis-cli INFO (hit rate, memory, evictions)
#   4. APIM requests  -> az monitor metrics list (MTD requests + erros 5xx)
#
# Saída: bloco de ~20 linhas em stdout + arquivo docs/finops/snapshot-YYYY-MM-DD.md.
#
# Configuração por projeto (.claude/project.env no repo atual):
#   FINOPS_APP_URL            URL base do app que expõe /api/finops/spend-by-tier
#   FINOPS_FINOPS_ENDPOINT    path do endpoint LLM (default: /api/finops/spend-by-tier)
#   FINOPS_RG_PREFIX          prefixo do resource group (ex: "rg-pdfhealth-")
#   FINOPS_REDIS_NS_SANDBOX   namespace redis em sandbox (default: lab-arquitetura)
#   FINOPS_REDIS_NS_DEV       namespace redis em dev      (default: lab-arquitetura)
#   FINOPS_REDIS_NS_HML       namespace redis em hml      (default: extract-documents-hml)
#   FINOPS_REDIS_NS_PROD      namespace redis em prod     (default: extract-documents-prd)
#   FINOPS_REDIS_LABEL        label selector do pod Redis (default: app.kubernetes.io/name=redis)
#
# Qualquer env var ausente cai em default razoável; seção com dado não
# aplicável reporta "N/A (motivo)".
#
# Uso:
#   snapshot.sh [--env sandbox|dev|staging|prod]   default: sandbox
#               [--app-url URL]                    override do FINOPS_APP_URL
#               [--skip-redis]                     não tenta oc exec
#               [--compare YYYY-MM-DD]             carrega snapshot anterior para MoM
#               [--no-save]                        só imprime, não salva arquivo
#               [-h|--help]
#
# Graceful degrade:
#   - Sub sem MCA (ex: Sandbox Free) -> seção Azure mostra "N/A (cost data indisponível)".
#   - App offline ou APP_URL vazio -> seção LLM mostra "N/A (app não acessível)".
#   - oc não logado / sem pod redis -> seção Redis mostra "skipped".

set -u

# -------- carrega .claude/project.env se existir no cwd --------
if [[ -f ".claude/project.env" ]]; then
  set -a
  # shellcheck source=/dev/null
  source .claude/project.env
  set +a
fi

# -------- defaults / flags --------
ENV_ARG="sandbox"
APP_URL="${FINOPS_APP_URL:-http://localhost:8000}"
FINOPS_ENDPOINT="${FINOPS_FINOPS_ENDPOINT:-/api/finops/spend-by-tier}"
RG_PREFIX="${FINOPS_RG_PREFIX:-rg-}"
REDIS_LABEL="${FINOPS_REDIS_LABEL:-app.kubernetes.io/name=redis}"
REDIS_NS_SANDBOX="${FINOPS_REDIS_NS_SANDBOX:-lab-arquitetura}"
REDIS_NS_DEV="${FINOPS_REDIS_NS_DEV:-lab-arquitetura}"
REDIS_NS_HML="${FINOPS_REDIS_NS_HML:-extract-documents-hml}"
REDIS_NS_PROD="${FINOPS_REDIS_NS_PROD:-extract-documents-prd}"
SKIP_REDIS=0
COMPARE=""
SAVE=1

log()     { printf '[finops] %s\n' "$*" >&2; }
die()     { printf '[finops] ERRO: %s\n' "$*" >&2; exit 1; }
usage()   { sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'; exit 0; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --env) ENV_ARG="$2"; shift 2 ;;
    --app-url) APP_URL="$2"; shift 2 ;;
    --skip-redis) SKIP_REDIS=1; shift ;;
    --compare) COMPARE="$2"; shift 2 ;;
    --no-save) SAVE=0; shift ;;
    -h|--help) usage ;;
    *) die "flag desconhecida: $1" ;;
  esac
done

case "$ENV_ARG" in
  sandbox|dev|staging|prod) ;;
  *) die "env inválido: $ENV_ARG (use: sandbox|dev|staging|prod)" ;;
esac

command -v jq >/dev/null || die "jq não está no PATH"

# -------- helpers --------
TODAY=$(date +%Y-%m-%d)
MONTH_START=$(date +%Y-%m-01)
RG="${RG_PREFIX}${ENV_ARG}"

# fmt_usd <number|null>
fmt_usd() {
  local v="$1"
  if [[ -z "$v" || "$v" == "null" ]]; then
    printf 'N/A'
  else
    printf '$%.2f' "$v"
  fi
}

# -------- Section 1: LLM cost --------
section_llm() {
  if [[ -z "$APP_URL" ]]; then
    printf 'N/A (FINOPS_APP_URL nao configurado em .claude/project.env)\n'
    return 0
  fi
  local url="${APP_URL%/}${FINOPS_ENDPOINT}?period_days=30"
  local body
  body=$(curl -sS --max-time 10 "$url" 2>/dev/null || true)
  if [[ -z "$body" ]] || ! printf '%s' "$body" | jq -e . >/dev/null 2>&1; then
    printf '%s\n' "N/A (app não acessível em $APP_URL)"
    return 0
  fi

  local total std prem calls_total
  total=$(printf '%s' "$body" | jq -r '.total_cost_usd // 0')
  std=$(printf   '%s' "$body" | jq -r '.by_tier.standard.cost_usd // 0')
  prem=$(printf  '%s' "$body" | jq -r '.by_tier.premium.cost_usd // 0')
  calls_total=$(printf '%s' "$body" | jq -r '[.by_tier[].calls] | add // 0')

  printf 'Standard %s · Premium %s · Total %s · Calls %s\n' \
    "$(fmt_usd "$std")" "$(fmt_usd "$prem")" "$(fmt_usd "$total")" "$calls_total"
}

# -------- Section 2: Azure MTD --------
section_azure() {
  command -v az >/dev/null || { printf 'N/A (az CLI ausente)\n'; return 0; }

  if ! az account show >/dev/null 2>&1; then
    printf 'N/A (az não autenticado; rode: az login)\n'
    return 0
  fi

  local raw total_cost top
  raw=$(az consumption usage list \
          --start-date "$MONTH_START" --end-date "$TODAY" \
          --query "[].{svc:consumedService,cost:pretaxCost}" \
          -o json 2>/dev/null || echo "[]")

  # Checa se pretaxCost tem valor numérico (sandbox Free retorna "None")
  local has_cost
  has_cost=$(printf '%s' "$raw" | jq -r '[.[] | select(.cost|type=="number")] | length')
  if [[ "$has_cost" == "0" ]]; then
    printf 'N/A (cost data indisponível nesta subscription)\n'
    return 0
  fi

  total_cost=$(printf '%s' "$raw" | jq -r '[.[] | select(.cost|type=="number") | .cost] | add // 0')
  top=$(printf '%s' "$raw" | jq -r '
    [.[] | select(.cost|type=="number")]
    | group_by(.svc)
    | map({svc: .[0].svc, cost: (map(.cost) | add)})
    | sort_by(-.cost)
    | .[:5]
    | .[] | "\(.svc)\t\(.cost)"
  ' | awk -F'\t' '{printf "  · %-38s $%.2f\n", $1, $2}')

  printf 'MTD total: %s\n' "$(fmt_usd "$total_cost")"
  printf '%s\n' "$top"
}

# -------- Section 3: Redis --------
section_redis() {
  if [[ "$SKIP_REDIS" == "1" ]]; then
    printf 'skipped (--skip-redis)\n'
    return 0
  fi
  command -v oc >/dev/null || { printf 'skipped (oc ausente)\n'; return 0; }

  local ns pod info
  case "$ENV_ARG" in
    sandbox)     ns="$REDIS_NS_SANDBOX" ;;
    dev)         ns="$REDIS_NS_DEV" ;;
    hml|staging) ns="$REDIS_NS_HML" ;;
    prod|prd)    ns="$REDIS_NS_PROD" ;;
  esac

  # Resolve o pod via label selector (robusto a renomear).
  pod=$(oc get pods -n "$ns" \
          -l "$REDIS_LABEL" \
          --field-selector=status.phase=Running \
          -o name 2>/dev/null | head -1)
  if [[ -z "$pod" ]]; then
    printf 'skipped (nenhum pod Running com label %s em %s)\n' "$REDIS_LABEL" "$ns"
    return 0
  fi

  info=$(oc exec -n "$ns" "$pod" -- redis-cli INFO 2>/dev/null || true)
  if [[ -z "$info" ]]; then
    printf 'skipped (oc exec %s/%s falhou)\n' "$ns" "$pod"
    return 0
  fi

  local hits misses mem evicted keys
  hits=$(printf    '%s' "$info" | awk -F: '/^keyspace_hits:/  {gsub("\r",""); print $2}')
  misses=$(printf  '%s' "$info" | awk -F: '/^keyspace_misses:/{gsub("\r",""); print $2}')
  mem=$(printf     '%s' "$info" | awk -F: '/^used_memory_human:/{gsub("\r",""); print $2}')
  evicted=$(printf '%s' "$info" | awk -F: '/^evicted_keys:/   {gsub("\r",""); print $2}')
  keys=$(printf    '%s' "$info" | awk -F: '/^db0:keys=/       {gsub("\r",""); print $2}' | cut -d',' -f1 | cut -d'=' -f2)

  local hit_rate="N/A"
  if [[ -n "${hits:-}" && -n "${misses:-}" ]]; then
    local total=$((hits + misses))
    if [[ "$total" -gt 0 ]]; then
      hit_rate=$(awk -v h="$hits" -v t="$total" 'BEGIN{printf "%.1f%%", (h/t)*100}')
    fi
  fi

  printf 'hit_rate %s · memory %s · evicted_keys %s · keys %s\n' \
    "$hit_rate" "${mem:-N/A}" "${evicted:-N/A}" "${keys:-N/A}"
}

# -------- Section 4: APIM requests --------
section_apim() {
  command -v az >/dev/null || { printf 'N/A (az CLI ausente)\n'; return 0; }

  local apim_id
  apim_id=$(az resource list -g "$RG" \
              --resource-type "Microsoft.ApiManagement/service" \
              --query "[0].id" -o tsv 2>/dev/null)
  if [[ -z "$apim_id" || "$apim_id" == "null" ]]; then
    printf 'N/A (sem APIM no RG %s)\n' "$RG"
    return 0
  fi

  local start_iso end_iso requests failed
  start_iso="${MONTH_START}T00:00:00Z"
  end_iso="${TODAY}T23:59:59Z"

  requests=$(az monitor metrics list \
               --resource "$apim_id" \
               --metric Requests \
               --start-time "$start_iso" --end-time "$end_iso" \
               --interval P1D \
               --query "value[0].timeseries[0].data[].total" \
               -o json 2>/dev/null \
             | jq -r '[.[] | select(. != null)] | add // 0')

  failed=$(az monitor metrics list \
             --resource "$apim_id" \
             --metric Requests \
             --filter "BackendResponseCode eq '5*'" \
             --start-time "$start_iso" --end-time "$end_iso" \
             --interval P1D \
             --query "value[0].timeseries[0].data[].total" \
             -o json 2>/dev/null \
           | jq -r '[.[] | select(. != null)] | add // 0')

  printf 'MTD requests %s · 5xx %s\n' "${requests:-0}" "${failed:-0}"
}

# -------- Section 5: MoM comparison --------
section_mom() {
  [[ -z "$COMPARE" ]] && { printf 'sem snapshot anterior para comparar (use --compare YYYY-MM-DD)\n'; return 0; }

  local prev="docs/finops/snapshot-${COMPARE}-${ENV_ARG}.md"
  if [[ ! -f "$prev" ]]; then
    printf 'arquivo anterior não encontrado: %s\n' "$prev"
    return 0
  fi
  printf 'comparação com %s (veja %s)\n' "$COMPARE" "$prev"
}

# -------- Rendering --------
llm_line=$(section_llm)
azure_block=$(section_azure)
redis_line=$(section_redis)
apim_line=$(section_apim)
mom_line=$(section_mom)

render_terminal() {
  cat <<EOF
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
FinOps snapshot — env=${ENV_ARG} — ${TODAY}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
LLM (30d):   ${llm_line}

Azure MTD:
${azure_block}

Redis:       ${redis_line}
APIM:        ${apim_line}

MoM:         ${mom_line}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
EOF
}

render_markdown() {
  cat <<EOF
# FinOps snapshot — ${ENV_ARG} — ${TODAY}

| Fonte | Valor |
|-------|-------|
| LLM (30d) | ${llm_line} |
| Redis | ${redis_line} |
| APIM | ${apim_line} |
| MoM | ${mom_line} |

## Azure MTD (top 5 por serviço)

\`\`\`
${azure_block}
\`\`\`

---
Gerado por \`scripts/finops/snapshot.sh --env ${ENV_ARG}\` em ${TODAY}.
EOF
}

render_terminal

if [[ "$SAVE" == "1" ]]; then
  out="docs/finops/snapshot-${TODAY}-${ENV_ARG}.md"
  render_markdown > "$out"
  log "snapshot salvo em $out"
fi
