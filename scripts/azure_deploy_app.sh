#!/usr/bin/env bash
# ============================================================================
# azure_deploy_app.sh — Build + push ACR + deploy Container App
# ============================================================================

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

ENV="${1:-dev}"
source infra/azure/load_params.sh "$ENV"

ENV_FILE=".env.azure.${ENV}"
# shellcheck disable=SC1090
source "$ENV_FILE"

IMAGE_TAG="$(git rev-parse --short HEAD 2>/dev/null || date +%s)"
IMAGE_NAME="bedrock-extractor"
FULL_IMAGE="${AZURE_ACR_LOGIN_SERVER}/${IMAGE_NAME}:${IMAGE_TAG}"

echo "ℹ Image: $FULL_IMAGE"

# Dockerfile embutido se não existir
if [[ ! -f Dockerfile ]]; then
  cat > Dockerfile <<'DOCKER'
FROM python:3.12-slim AS base
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends \
      build-essential curl libglib2.0-0 libgl1 \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir \
       azure-identity azure-ai-documentintelligence \
       azure-ai-textanalytics azure-ai-vision-imageanalysis \
       azure-storage-blob azure-monitor-opentelemetry anthropic
COPY app/ ./app/
ENV PORT=5001 PYTHONUNBUFFERED=1
EXPOSE 5001
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
  CMD curl -f http://localhost:5001/health || exit 1
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "5001"]
DOCKER
  echo "✓ Dockerfile criado"
fi

echo "⏳ Login no ACR..."
az acr login --name "$AZURE_ACR_NAME" >/dev/null

echo "⏳ Build (via ACR Tasks, sem Docker local)..."
az acr build \
  --registry "$AZURE_ACR_NAME" \
  --image "${IMAGE_NAME}:${IMAGE_TAG}" \
  --image "${IMAGE_NAME}:latest" \
  --file Dockerfile \
  . >/dev/null
echo "✓ Build concluído"

CONTAINER_APP="ca-${APP_NAME}-${ENVIRONMENT}"
CONTAINER_ENV="cae-${APP_NAME}-${ENVIRONMENT}"

if az containerapp show -n "$CONTAINER_APP" -g "$RG_NAME" >/dev/null 2>&1; then
  echo "⏳ Update do Container App $CONTAINER_APP..."
  az containerapp update \
    --name "$CONTAINER_APP" \
    --resource-group "$RG_NAME" \
    --image "$FULL_IMAGE" \
    --output none
else
  echo "⏳ Criando Container App $CONTAINER_APP..."
  az containerapp create \
    --name "$CONTAINER_APP" \
    --resource-group "$RG_NAME" \
    --environment "$CONTAINER_ENV" \
    --image "$FULL_IMAGE" \
    --user-assigned "$AZURE_MANAGED_IDENTITY_RESOURCE_ID" \
    --registry-server "$AZURE_ACR_LOGIN_SERVER" \
    --registry-identity "$AZURE_MANAGED_IDENTITY_RESOURCE_ID" \
    --target-port 5001 \
    --ingress external \
    --min-replicas 1 \
    --max-replicas 5 \
    --cpu 1 --memory 2Gi \
    --env-vars \
      "PROVIDER=azure" \
      "AZURE_CLIENT_ID=$AZURE_CLIENT_ID" \
      "AZURE_DOC_INTEL_ENDPOINT=$AZURE_DOC_INTEL_ENDPOINT" \
      "AZURE_LANGUAGE_ENDPOINT=$AZURE_LANGUAGE_ENDPOINT" \
      "AZURE_VISION_ENDPOINT=$AZURE_VISION_ENDPOINT" \
      "AZURE_STORAGE_ACCOUNT=$AZURE_STORAGE_ACCOUNT" \
      "AZURE_BLOB_CONTAINER=$AZURE_BLOB_CONTAINER" \
      "ANTHROPIC_FOUNDRY_RESOURCE=$ANTHROPIC_FOUNDRY_RESOURCE" \
      "FOUNDRY_MODELS=$FOUNDRY_MODELS" \
      "FOUNDRY_PRIMARY_MODEL=$FOUNDRY_PRIMARY_MODEL" \
      "APPLICATIONINSIGHTS_CONNECTION_STRING=$APPLICATIONINSIGHTS_CONNECTION_STRING" \
    --output none
fi

URL=$(az containerapp show -n "$CONTAINER_APP" -g "$RG_NAME" --query "properties.configuration.ingress.fqdn" -o tsv)
echo
echo "✓ Deploy concluído"
echo "  URL: https://$URL"
echo "  Health: curl https://$URL/health"
