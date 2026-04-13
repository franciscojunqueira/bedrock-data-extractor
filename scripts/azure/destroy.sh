#!/usr/bin/env bash
# ============================================================================
# azure_destroy.sh — Remove TODOS os recursos Azure deste ambiente. CUIDADO.
# Autor: Arquitetura de TI — Orizon
# Data:  2026-04-12
#
# ============================================================================

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO_ROOT"

ENV="${1:-dev}"

if [[ "$ENV" == "prod" ]]; then
  echo "✗ Destroy em prod é bloqueado pelo script. Use az group delete manualmente." >&2
  exit 1
fi

source infra/azure/load_params.sh "$ENV"

echo "⚠  ATENÇÃO: isto vai DELETAR os resource groups:"
echo "     - $RG_NAME"
echo "     - $FOUNDRY_RG_NAME"
echo
read -r -p "Digite o nome do ambiente ($ENV) para confirmar: " CONFIRM
if [[ "$CONFIRM" != "$ENV" ]]; then
  echo "Cancelado."
  exit 1
fi

for rg in "$RG_NAME" "$FOUNDRY_RG_NAME"; do
  if az group show -n "$rg" >/dev/null 2>&1; then
    echo "⏳ Deletando $rg (background)..."
    az group delete -n "$rg" --yes --no-wait
  fi
done

echo "✓ Exclusões iniciadas em background."
echo "  Monitore com: az group list -o table | grep $APP_NAME"
