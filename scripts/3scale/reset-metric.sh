#!/usr/bin/env bash
# ===========================================================================
# 3scale: cria metrica "requests" e redireciona todas as mapping rules
# Autor: Arquitetura de TI — Orizon
# Data:  2026-04-12
#
# da metrica built-in "hits" para a nova metrica.
#
# Efeito: contadores zerados (nova metrica comeca do zero).
# A metrica "hits" continua existindo (built-in) mas sem mapping rules.
#
# Uso:
#   export THREESCALE_ADMIN_URL=https://lab-arquitetura-dev-admin.api.ocpdh.orizon.com.br
#   export THREESCALE_TOKEN=<access_token>
#   export THREESCALE_SERVICE_ID=<service_id>
#   bash scripts/3scale/reset-metric.sh
# ===========================================================================
set -euo pipefail

ADMIN="${THREESCALE_ADMIN_URL:?Defina THREESCALE_ADMIN_URL}"
TOKEN="${THREESCALE_TOKEN:?Defina THREESCALE_TOKEN}"
SVC="${THREESCALE_SERVICE_ID:?Defina THREESCALE_SERVICE_ID}"

echo "==> 3scale Admin: $ADMIN"
echo "==> Service ID:   $SVC"
echo ""

# ------------------------------------------------------------------
# 1. Criar a metrica "requests" (idempotente — se ja existir, pega o id)
# ------------------------------------------------------------------
echo "--- Criando metrica 'requests'..."
CREATE_RESP=$(curl -sSk -X POST \
  "${ADMIN}/admin/api/services/${SVC}/metrics.json" \
  -d "access_token=${TOKEN}" \
  -d "friendly_name=Requests" \
  -d "system_name=requests" \
  -d "unit=request" \
  -d "description=Total de requisicoes ao API Gateway")

# Verificar se criou ou se ja existia
METRIC_ID=$(echo "$CREATE_RESP" | python3 -c "
import sys, json
try:
    d = json.load(sys.stdin)
    print(d.get('metric', d.get('errors', {})).get('id', ''))
except: print('')
" 2>/dev/null)

if [ -z "$METRIC_ID" ]; then
  echo "    Metrica pode ja existir. Buscando pelo system_name..."
  LIST_RESP=$(curl -sSk \
    "${ADMIN}/admin/api/services/${SVC}/metrics.json?access_token=${TOKEN}")
  METRIC_ID=$(echo "$LIST_RESP" | python3 -c "
import sys, json
data = json.load(sys.stdin)
metrics = data.get('metrics', [])
for m in metrics:
    metric = m.get('metric', m)
    if metric.get('system_name') == 'requests':
        print(metric['id'])
        break
")
fi

if [ -z "$METRIC_ID" ]; then
  echo "ERRO: nao conseguiu criar nem encontrar a metrica 'requests'"
  echo "Resposta: $CREATE_RESP"
  exit 1
fi

echo "    Metrica 'requests' ID: $METRIC_ID"

# ------------------------------------------------------------------
# 2. Listar mapping rules atuais do proxy
# ------------------------------------------------------------------
echo ""
echo "--- Listando mapping rules..."
RULES_RESP=$(curl -sSk \
  "${ADMIN}/admin/api/services/${SVC}/proxy/mapping_rules.json?access_token=${TOKEN}")

RULE_IDS=$(echo "$RULES_RESP" | python3 -c "
import sys, json
data = json.load(sys.stdin)
rules = data.get('mapping_rules', [])
for r in rules:
    rule = r.get('mapping_rule', r)
    print(f'{rule[\"id\"]}|{rule.get(\"http_method\",\"\")}|{rule.get(\"pattern\",\"\")}|{rule.get(\"metric_id\",\"\")}')
")

echo "$RULE_IDS" | while IFS='|' read -r rid method pattern mid; do
  echo "    Rule $rid: $method $pattern -> metric_id=$mid"
done

# ------------------------------------------------------------------
# 3. Atualizar cada mapping rule para apontar para a nova metrica
# ------------------------------------------------------------------
echo ""
echo "--- Atualizando mapping rules para metrica $METRIC_ID..."

echo "$RULE_IDS" | while IFS='|' read -r rid method pattern mid; do
  if [ "$mid" = "$METRIC_ID" ]; then
    echo "    Rule $rid ($method $pattern): ja aponta para 'requests', skip"
    continue
  fi
  echo -n "    Rule $rid ($method $pattern): hits -> requests ... "
  UPD=$(curl -sSk -X PATCH \
    "${ADMIN}/admin/api/services/${SVC}/proxy/mapping_rules/${rid}.json" \
    -d "access_token=${TOKEN}" \
    -d "metric_id=${METRIC_ID}")
  echo "OK"
done

# ------------------------------------------------------------------
# 4. Promover config para staging (apicast)
# ------------------------------------------------------------------
echo ""
echo "--- Promovendo configuracao para staging..."
curl -sSk -X POST \
  "${ADMIN}/admin/api/services/${SVC}/proxy/deploy.json" \
  -d "access_token=${TOKEN}" > /dev/null

echo ""
echo "==> Concluido! Metrica 'requests' ativa, contadores zerados."
echo "    Proximas requisicoes via APIcast serao contabilizadas na nova metrica."
echo ""
echo "NOTA: se o ambiente usa staging -> production promotion,"
echo "      promova manualmente em:"
echo "      ${ADMIN}/admin/api/services/${SVC}/proxy/configs/staging/latest/promote.json"
