# Deploy da Aplicação em Azure Container Apps

Este guia faz build da imagem Docker, push para Azure Container Registry e deploy em Container Apps. Tempo estimado: ~15 min.

## Pré-requisito

Infra + modelos + RBAC conforme [01](01_PROVISION_INFRASTRUCTURE.md), [02](02_DEPLOY_FOUNDRY_MODELS.md), [03](03_CONFIGURE_RBAC.md).

## Opção A — Automação

```bash
./scripts/azure_deploy_app.sh dev
```

Esse script:
1. Build da imagem Docker com tag `$(git rev-parse --short HEAD)`
2. Login no ACR via token temporário
3. Push da imagem
4. Update/create do Container App com a imagem nova
5. Atualiza env vars a partir de `.env.azure.dev`
6. Amarra Managed Identity para auth sem secrets
7. Health check pós-deploy
8. Imprime a URL pública

## Opção B — Manual

```bash
# 1. Build
docker build -t bedrock-extractor:latest .

# 2. Tag para ACR
ACR_NAME=$(az acr list -g "$RG_NAME" --query "[0].name" -o tsv)
ACR_LOGIN_SERVER=$(az acr show -n "$ACR_NAME" --query loginServer -o tsv)
docker tag bedrock-extractor:latest "$ACR_LOGIN_SERVER/bedrock-extractor:latest"

# 3. Push
az acr login --name "$ACR_NAME"
docker push "$ACR_LOGIN_SERVER/bedrock-extractor:latest"

# 4. Create Container App (primeira vez)
az containerapp create \
  --name "ca-bedrock-dev" \
  --resource-group "$RG_NAME" \
  --environment "cae-bedrock-dev" \
  --image "$ACR_LOGIN_SERVER/bedrock-extractor:latest" \
  --user-assigned "$MI_RESOURCE_ID" \
  --registry-server "$ACR_LOGIN_SERVER" \
  --registry-identity "$MI_RESOURCE_ID" \
  --target-port 5001 \
  --ingress external \
  --min-replicas 1 \
  --max-replicas 5 \
  --env-vars \
    "PROVIDER=azure" \
    "AZURE_DOC_INTEL_ENDPOINT=$AZURE_DOC_INTEL_ENDPOINT" \
    "AZURE_LANGUAGE_ENDPOINT=$AZURE_LANGUAGE_ENDPOINT" \
    "AZURE_VISION_ENDPOINT=$AZURE_VISION_ENDPOINT" \
    "ANTHROPIC_FOUNDRY_RESOURCE=$ANTHROPIC_FOUNDRY_RESOURCE" \
    "AZURE_CLIENT_ID=$MI_CLIENT_ID"
```

## Pipeline CI/CD (GitHub Actions)

O arquivo `.github/workflows/azure-deploy.yml` (criado pelo agente na Fase 9) faz:

1. Lint + testes em PR
2. Build + push ACR em merge para `main`
3. Deploy para staging em `feature/azure-migration`
4. Deploy para prod via approval manual

Auth usa OIDC federado (sem secrets no repo):

```yaml
- uses: azure/login@v2
  with:
    client-id: ${{ vars.AZURE_CLIENT_ID }}
    tenant-id: ${{ vars.AZURE_TENANT_ID }}
    subscription-id: ${{ vars.AZURE_SUBSCRIPTION_ID }}
```

## Smoke test pós-deploy

```bash
APP_URL=$(az containerapp show -n ca-bedrock-dev -g "$RG_NAME" \
  --query "properties.configuration.ingress.fqdn" -o tsv)

curl -f "https://$APP_URL/health"
curl -X POST "https://$APP_URL/api/extract" \
  -F "file=@tests/regression/inputs/sample-tiss.pdf" | jq .
```

## Rollback

```bash
# Lista revisões
az containerapp revision list -n ca-bedrock-dev -g "$RG_NAME" -o table

# Ativa revisão anterior
az containerapp revision activate \
  -n ca-bedrock-dev -g "$RG_NAME" \
  --revision <previous-revision-name>
```

Ou mais simples, via env var:

```bash
az containerapp update \
  -n ca-bedrock-dev -g "$RG_NAME" \
  --set-env-vars PROVIDER=aws
```

## Próximo passo

Deploy concluído. Siga para [06_OBSERVABILITY.md](06_OBSERVABILITY.md) para instrumentar telemetria e criar dashboards.
