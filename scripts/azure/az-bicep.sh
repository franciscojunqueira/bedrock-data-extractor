#!/usr/bin/env bash
# az-bicep: wrapper para 'az deployment group ...' que isola stderr e aplica
# retry para o bug 'content already consumed' (az CLI 2.76+). Reproduz a
# lógica já validada em provision.sh::deploy_bicep para uso ad-hoc.
#
# Uso:
#   az-bicep.sh deploy-group  -g <rg> -f <template> -p <params> -n <name> [-- <extra az args>]
#   az-bicep.sh validate      -g <rg> -f <template> -p <params>
#   az-bicep.sh show-outputs  -g <rg> -n <name>
#
# Flags globais:
#   --debug     imprime tail do stderr no stdout (via stderr) mesmo em sucesso
#   -h|--help   exibe este help
#
# Convenções:
#   - stdout é JSON puro (properties.outputs em deploy-group/show-outputs),
#     apto para pipe direto em jq.
#   - stderr carrega warnings/erros do az, prefixados com "[az-bicep]".
#   - exit code espelha o `az` underlying (0 sucesso, != 0 falha).

set -u

MAX_RETRIES="${AZ_BICEP_MAX_RETRIES:-3}"
RETRY_SLEEP="${AZ_BICEP_RETRY_SLEEP:-5}"
DEBUG=0

log_err() { printf '[az-bicep] %s\n' "$*" >&2; }

usage() {
  sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'
  exit 0
}

# Loop inicial para capturar --debug/--help em qualquer posição antes do subcmd.
ARGS=()
for a in "$@"; do
  case "$a" in
    --debug) DEBUG=1 ;;
    -h|--help) usage ;;
    *) ARGS+=("$a") ;;
  esac
done
set -- "${ARGS[@]+"${ARGS[@]}"}"

if [[ $# -lt 1 ]]; then
  log_err "subcommand obrigatório. Use -h para ajuda."
  exit 2
fi

SUBCMD="$1"; shift

# run_az <az-args...>
# Chama `az`, isola stderr, aplica retry em 'content already consumed'.
# Em sucesso: ecoa stdout (JSON) em stdout e retorna 0.
# Em falha: ecoa stderr do az em nosso stderr e retorna o rc original.
run_az() {
  local attempt stderr_file rc out stderr_content
  for attempt in $(seq 1 "$MAX_RETRIES"); do
    stderr_file=$(mktemp)
    set +e
    out=$(az "$@" 2>"$stderr_file")
    rc=$?
    set -e

    if [[ $rc -eq 0 ]]; then
      if [[ $DEBUG -eq 1 ]]; then
        if [[ -s "$stderr_file" ]]; then
          log_err "stderr (debug):"
          tail -n 20 "$stderr_file" | sed 's/^/[az-bicep]   /' >&2
        fi
      fi
      rm -f "$stderr_file"
      printf '%s' "$out"
      return 0
    fi

    stderr_content=$(cat "$stderr_file")
    rm -f "$stderr_file"

    if printf '%s' "$stderr_content" | grep -qi "content.*already consumed" \
       && [[ $attempt -lt $MAX_RETRIES ]]; then
      log_err "az CLI bug 'content already consumed' — retentando ($attempt/$MAX_RETRIES)"
      sleep "$RETRY_SLEEP"
      continue
    fi

    log_err "az falhou (rc=$rc, tentativa $attempt/$MAX_RETRIES):"
    printf '%s\n' "$stderr_content" | sed 's/^/[az-bicep]   /' >&2
    return "$rc"
  done
}

cmd_deploy_group() {
  local rg="" template="" params="" name=""
  local extra=()
  while [[ $# -gt 0 ]]; do
    case "$1" in
      -g) rg="$2"; shift 2 ;;
      -f) template="$2"; shift 2 ;;
      -p) params="$2"; shift 2 ;;
      -n) name="$2"; shift 2 ;;
      --) shift; extra=("$@"); break ;;
      *)
        log_err "flag desconhecida em deploy-group: $1"
        exit 2
        ;;
    esac
  done

  for v in rg template params name; do
    if [[ -z "${!v}" ]]; then
      log_err "deploy-group exige -g <rg>, -f <template>, -p <params>, -n <name>"
      exit 2
    fi
  done

  [[ ! -f "$template" ]] && { log_err "template não encontrado: $template"; exit 2; }
  [[ ! -f "$params"   ]] && { log_err "params não encontrado: $params";     exit 2; }

  run_az deployment group create \
    --resource-group "$rg" \
    --template-file "$template" \
    --parameters "@$params" \
    --name "$name" \
    --query properties.outputs \
    -o json \
    "${extra[@]+"${extra[@]}"}"
}

cmd_validate() {
  local rg="" template="" params=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      -g) rg="$2"; shift 2 ;;
      -f) template="$2"; shift 2 ;;
      -p) params="$2"; shift 2 ;;
      *)
        log_err "flag desconhecida em validate: $1"
        exit 2
        ;;
    esac
  done

  for v in rg template params; do
    if [[ -z "${!v}" ]]; then
      log_err "validate exige -g <rg>, -f <template>, -p <params>"
      exit 2
    fi
  done

  run_az deployment group validate \
    --resource-group "$rg" \
    --template-file "$template" \
    --parameters "@$params" \
    -o json
}

cmd_show_outputs() {
  local rg="" name=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      -g) rg="$2"; shift 2 ;;
      -n) name="$2"; shift 2 ;;
      *)
        log_err "flag desconhecida em show-outputs: $1"
        exit 2
        ;;
    esac
  done

  for v in rg name; do
    if [[ -z "${!v}" ]]; then
      log_err "show-outputs exige -g <rg>, -n <name>"
      exit 2
    fi
  done

  run_az deployment group show \
    --resource-group "$rg" \
    --name "$name" \
    --query properties.outputs \
    -o json
}

case "$SUBCMD" in
  deploy-group)  cmd_deploy_group  "$@" ;;
  validate)      cmd_validate      "$@" ;;
  show-outputs)  cmd_show_outputs  "$@" ;;
  *)
    log_err "subcommand desconhecido: $SUBCMD"
    log_err "válidos: deploy-group | validate | show-outputs"
    exit 2
    ;;
esac
