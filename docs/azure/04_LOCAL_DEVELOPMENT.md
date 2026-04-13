# Desenvolvimento Local com Azure

Este guia configura o ambiente local para desenvolver contra os recursos Azure. Tempo estimado: ~10 min.

## Autenticação local

Dev local usa `DefaultAzureCredential`, que automaticamente cai para `AzureCliCredential` quando você fez `az login`. **Nenhuma chave estática** precisa ser colocada no `.env`.

```bash
az login
az account set --subscription "<id ou nome>"
az account show   # confirme que é a correta
```

## Instalação de dependências Python

As dependências Azure serão adicionadas em `requirements.txt` durante a Fase 3 da migração. Por ora:

```bash
source venv/bin/activate
pip install -r requirements.txt
pip install \
  azure-identity \
  azure-keyvault-secrets \
  azure-ai-documentintelligence \
  azure-ai-vision-imageanalysis \
  azure-ai-textanalytics \
  azure-storage-blob \
  azure-monitor-opentelemetry \
  anthropic
```

## Variáveis de ambiente

Após rodar `./scripts/azure/provision.sh dev`, o arquivo `.env.azure.dev` é criado com os endpoints. Copie para `.env`:

```bash
cp .env.azure.dev .env
# edite se necessário
```

Conteúdo mínimo:

```bash
# Provider
PROVIDER=azure

# Document Intelligence
AZURE_DOC_INTEL_ENDPOINT=https://di-bedrock-dev-brs.cognitiveservices.azure.com/

# Language Service
AZURE_LANGUAGE_ENDPOINT=https://lang-bedrock-dev-brs.cognitiveservices.azure.com/

# Vision
AZURE_VISION_ENDPOINT=https://vis-bedrock-dev-brs.cognitiveservices.azure.com/

# Storage
AZURE_STORAGE_ACCOUNT=stbedrockdeva3f2
AZURE_BLOB_CONTAINER=textract-temp

# Key Vault
AZURE_KEY_VAULT_URI=https://kv-bedrock-dev-a3f2.vault.azure.net/

# Foundry / Claude
ANTHROPIC_FOUNDRY_RESOURCE=fh-bedrock-dev-eus2
FOUNDRY_MODELS=claude-sonnet,claude-haiku,gpt-4-1
FOUNDRY_PRIMARY_MODEL=claude-sonnet

# Feature flags
USE_DOC_INTELLIGENCE=true
USE_VISION_OCR=true
USE_HEALTH_ANALYTICS=false
```

## Executar a aplicação localmente

```bash
uvicorn app.main:app --reload --port 5001
```

Teste com curl:

```bash
curl -X POST http://localhost:5001/api/extract \
  -F "file=@tests/regression/inputs/sample-tiss.pdf"
```

## Alternar entre providers AWS e Azure

```bash
PROVIDER=aws  uvicorn app.main:app --reload --port 5001  # comportamento antigo
PROVIDER=azure uvicorn app.main:app --reload --port 5002 # comportamento novo
```

## Rodar suite de regressão

```bash
python scripts/testing/run_regression.py --provider azure
python scripts/testing/run_regression.py --provider aws
python scripts/compare_providers.py   # diff dos JSONs
```

## Troubleshooting

| Erro | Causa | Solução |
|---|---|---|
| `DefaultAzureCredentialError: No credential available` | `az login` expirou | `az login` novamente |
| `403 Forbidden` em Cognitive Services | RBAC não propagou ou usuário sem role | Rode `./scripts/azure/configure_rbac.sh dev` e aguarde 60s |
| `404` no Foundry Claude | Deployment name errado | Confira com `az cognitiveservices account deployment list` |
| `KeyVaultErrorException` | Secret inexistente | Rode `./scripts/azure/provision.sh dev` para popular |
| Latência alta | Região cross-BR↔US2 | Esperado para chamadas Foundry; DI fica em BR South |

## Próximo passo

Com ambiente local funcional, siga para [05_DEPLOY_APPLICATION.md](05_DEPLOY_APPLICATION.md).
