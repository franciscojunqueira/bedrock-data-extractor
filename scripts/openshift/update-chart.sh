#!/usr/bin/env bash
# Atualiza o Chart.js vendored em app/static/js/.
# Autor: Arquitetura de TI — Orizon
# Data:  2026-04-12
#
#
# Por que vendored e não via CDN:
# - Ambientes corporativos (ocpdh) podem bloquear egress para cdn.jsdelivr.net
# - Evita dependência externa em tempo de runtime (air-gap ready)
# - Version pinning imutável (vs tag flutuante @4)
# - Reduz RTT no /estatisticas de ~300ms para ~5ms
#
# Uso:
#   scripts/openshift/update-chart.sh              # atualiza para a versão CHART_VERSION abaixo
#   scripts/openshift/update-chart.sh 4.5.0        # atualiza para uma versão específica
#
# Após rodar, commite o arquivo atualizado em app/static/js/chart.umd.min.js
set -euo pipefail

CHART_VERSION="${1:-4.4.7}"
DEST="app/static/js/chart.umd.min.js"
URL="https://cdn.jsdelivr.net/npm/chart.js@${CHART_VERSION}/dist/chart.umd.min.js"

if [ ! -d "app/static/js" ]; then
  echo "ERRO: execute a partir da raiz do repositorio (app/static/js nao encontrado)" >&2
  exit 1
fi

echo "==> Baixando Chart.js ${CHART_VERSION}"
echo "    from: ${URL}"
echo "    to:   ${DEST}"

curl -sSfL -o "${DEST}.tmp" "${URL}"

SIZE=$(wc -c < "${DEST}.tmp" | tr -d ' ')
if [ "${SIZE}" -lt 50000 ]; then
  echo "ERRO: arquivo baixado tem ${SIZE} bytes, esperado >50KB. Aborta." >&2
  rm -f "${DEST}.tmp"
  exit 1
fi

# Validação básica: primeira linha deve ser comentário /* ou /*!
FIRST_LINE=$(head -c 3 "${DEST}.tmp")
if [ "${FIRST_LINE:0:2}" != "/*" ]; then
  echo "ERRO: conteudo nao parece Chart.js minificado (primeiros bytes: ${FIRST_LINE})" >&2
  rm -f "${DEST}.tmp"
  exit 1
fi

mv "${DEST}.tmp" "${DEST}"
echo "==> OK — ${SIZE} bytes escritos em ${DEST}"
echo
echo "Proximos passos:"
echo "  1. git diff --stat ${DEST}"
echo "  2. Abra http://127.0.0.1:8000/estatisticas e confirme que os graficos carregam"
echo "  3. git add ${DEST} && git commit -m 'chore: update Chart.js to ${CHART_VERSION}'"
