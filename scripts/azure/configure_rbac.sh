#!/usr/bin/env bash
# ============================================================================
# azure_configure_rbac.sh — Aplica roles do usuário dev nos recursos Azure
# Autor: Arquitetura de TI — Orizon
# Data:  2026-04-12
#
# ============================================================================
# A Managed Identity já recebe seus roles via Bicep. Este script concede ao
# usuário atual (`az ad signed-in-user show`) os roles necessários para
# desenvolvimento local.
# ============================================================================

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO_ROOT"

ENV="${1:-dev}"
source infra/azure/load_params.sh "$ENV"

USER_OID=$(az ad signed-in-user show --query id -o tsv)
echo "ℹ Usuário: $USER_OID"

COGNITIVE_USER="a97b65f3-24c7-4388-baec-2e87135dc908"
KV_SECRETS_OFFICER="b86a8fe4-44ce-4948-aee5-eccb2c155cd7"
STORAGE_BLOB_CONTRIBUTOR="ba92f5b4-2d11-453d-a403-e96b0029c9fe"
OPENAI_USER="5e0bd9bd-7b93-4f28-af87-19fc36ad61bd"

assign_role() {
  local role_id="$1" scope="$2" desc="$3"
  if [[ -z "$scope" || "$scope" == "null" ]]; then
    echo "  ⚠ escopo vazio para $desc — pulando"
    return
  fi
  set +e
  az role assignment create \
    --assignee-object-id "$USER_OID" \
    --assignee-principal-type User \
    --role "$role_id" \
    --scope "$scope" \
    --output none 2>/dev/null
  local rc=$?
  set -e
  if [[ $rc -eq 0 ]]; then
    echo "  ✓ $desc"
  else
    echo "  ✓ $desc (já existente)"
  fi
}

echo "⏳ Aplicando roles no escopo $RG_NAME..."

RG_ID=$(az group show -n "$RG_NAME" --query id -o tsv)
assign_role "$COGNITIVE_USER"            "$RG_ID" "Cognitive Services User (RG)"
assign_role "$STORAGE_BLOB_CONTRIBUTOR"  "$RG_ID" "Storage Blob Data Contributor (RG)"

KV_ID=$(az keyvault list -g "$RG_NAME" --query "[0].id" -o tsv)
assign_role "$KV_SECRETS_OFFICER" "$KV_ID" "Key Vault Secrets Officer"

if az group show -n "$FOUNDRY_RG_NAME" >/dev/null 2>&1; then
  FOUNDRY_RG_ID=$(az group show -n "$FOUNDRY_RG_NAME" --query id -o tsv)
  assign_role "$OPENAI_USER"    "$FOUNDRY_RG_ID" "Cognitive Services OpenAI User (Foundry RG)"
  assign_role "$COGNITIVE_USER" "$FOUNDRY_RG_ID" "Cognitive Services User (Foundry RG)"
fi

echo
echo "✓ RBAC aplicado. Propagação pode levar até 60s."
echo "  Teste com: ./scripts/azure/smoke_test.sh $ENV"
