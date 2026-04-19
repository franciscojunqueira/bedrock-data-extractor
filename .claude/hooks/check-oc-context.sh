#!/usr/bin/env bash
# PreToolUse hook: bloqueia oc/kubectl apply|rollout|delete quando o
# overlay alvo (k8s/overlays/<env>) não bate com o `oc current-context`.
#
# Mapeamento:
#   overlays/prd                             -> exige contexto ~ ocppr
#   overlays/sandbox, overlays/dev, overlays/hml -> exige contexto ~ ocpdh
#   (hml roda em ocpdh no mesmo cluster lab/dev, diferenciando apenas pelo
#    namespace extract-documents-hml)
#
# Contrato Claude Code hook:
#   stdin: JSON { tool_name, tool_input: { command } }
#   exit 0 -> permite
#   exit 2 -> bloqueia (mensagem em stderr volta para o Claude)

set -u

input="$(cat)"
cmd="$(printf '%s' "$input" | jq -r '.tool_input.command // empty' 2>/dev/null || true)"

[[ -z "$cmd" ]] && exit 0

# Só age em verbos mutativos de oc/kubectl.
if ! printf '%s' "$cmd" | grep -qE '(^|[^a-zA-Z_])(oc|kubectl)[[:space:]]+(apply|rollout|delete|scale|patch|replace|create)'; then
  exit 0
fi

# Extrai env do path overlays/<env> se presente. Primeira ocorrência ganha.
env=""
if [[ "$cmd" =~ overlays/(sandbox|dev|hml|prd) ]]; then
  env="${BASH_REMATCH[1]}"
fi

# Sem overlay explícito? Deixa passar (ex.: apply de YAML avulso). O denylist
# existente cuida dos casos mais perigosos (kubectl delete:*).
[[ -z "$env" ]] && exit 0

ctx="$(oc config current-context 2>/dev/null || echo none)"

case "$env" in
  prd)
    expected="ocppr"
    ;;
  sandbox|dev|hml)
    expected="ocpdh"
    ;;
esac

if ! printf '%s' "$ctx" | grep -q "$expected"; then
  cat >&2 <<EOF
BLOCKED pelo hook check-oc-context:
  comando:     $cmd
  overlay:     $env (esperava contexto ~ $expected)
  oc context:  $ctx

Troque o contexto com \`oc config use-context <nome>\` ou \`oc login <cluster>\`
antes de tentar de novo. Se for intencional, rode o comando direto no shell
(fora do Claude) para contornar o hook.
EOF
  exit 2
fi

exit 0
