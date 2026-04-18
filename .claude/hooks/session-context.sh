#!/usr/bin/env bash
# SessionStart hook: imprime contexto de deploy (oc + az) no boot da sessão
# para evitar drift silencioso de cluster/subscription.

oc_ctx="$(oc config current-context 2>/dev/null || echo '—')"
az_acct="$(az account show --query name -o tsv 2>/dev/null || echo '—')"

printf '━━━ DEPLOY CONTEXT ━━━\n'
printf 'oc:  %s\n' "$oc_ctx"
printf 'az:  %s\n' "$az_acct"

warn=0
if printf '%s' "$oc_ctx" | grep -q ocppr; then
  warn=1
fi
if printf '%s' "$az_acct" | grep -qiE '(prd|prod)'; then
  warn=1
fi

if [[ "$warn" == "1" ]]; then
  printf '⚠️  ATENCAO: contexto aponta para PRODUCAO\n'
fi
printf '━━━━━━━━━━━━━━━━━━━━━━\n'
