# Deploy de Modelos no Azure AI Foundry

Deploy dos modelos LLM usados pela cascata de extracao do pdf-health-data-extractor.

## Pre-requisito

Infraestrutura provisionada conforme [01_PROVISION_INFRASTRUCTURE.md](01_PROVISION_INFRASTRUCTURE.md),
incluindo o resource group `-foundry` em **Brazil South** (LGPD).

## Modelos da cascata

| Modelo | Deployment name | Formato | Papel |
|---|---|---|---|
| `Mistral-Large-3` | `mistral-large-3` | Mistral AI / GlobalStandard | **Principal** — melhor qualidade na extracao TISS |
| `gpt-4.1` | `gpt-4-1` | OpenAI / GlobalStandard | Fallback — rapido, bom em JSON estruturado |
| `mistral-medium-2505` | `mistral-medium-2505` | Mistral AI / GlobalStandard | Fallback de custo |

Configurado em `app/providers/azure.py`:
```python
DEFAULT_FOUNDRY_MODELS = ["mistral-large-3", "gpt-4-1", "mistral-medium-2505"]
```

## Opcao A — Automacao (recomendado)

```bash
./scripts/azure/deploy_models.sh dev
```

O script:
1. Detecta o Foundry account no resource group `-foundry`
2. Verifica se cada modelo da cascata esta deployado
3. Recria automaticamente modelos ausentes (formato e capacity corretos por modelo)
4. Reporta status final

## Opcao B — Manual via CLI

```bash
source infra/azure/load_params.sh dev
FOUNDRY_ACCOUNT=$(az cognitiveservices account list -g "$FOUNDRY_RG_NAME" \
  --query "[?kind=='AIServices']|[0].name" -o tsv)

# Mistral Large 3 (principal)
az cognitiveservices account deployment create \
  --name "$FOUNDRY_ACCOUNT" \
  --resource-group "$FOUNDRY_RG_NAME" \
  --deployment-name mistral-large-3 \
  --model-name "Mistral-Large-3" \
  --model-version 1 \
  --model-format "Mistral AI" \
  --sku-name GlobalStandard \
  --sku-capacity 10

# GPT-4.1 (fallback)
az cognitiveservices account deployment create \
  --name "$FOUNDRY_ACCOUNT" \
  --resource-group "$FOUNDRY_RG_NAME" \
  --deployment-name gpt-4-1 \
  --model-name "gpt-4.1" \
  --model-version "2025-04-14" \
  --model-format "OpenAI" \
  --sku-name GlobalStandard \
  --sku-capacity 10

# Mistral Medium 2505 (fallback custo — capacity max 1)
az cognitiveservices account deployment create \
  --name "$FOUNDRY_ACCOUNT" \
  --resource-group "$FOUNDRY_RG_NAME" \
  --deployment-name mistral-medium-2505 \
  --model-name "mistral-medium-2505" \
  --model-version 1 \
  --model-format "Mistral AI" \
  --sku-name GlobalStandard \
  --sku-capacity 1
```

Atencao:
- Modelos Mistral usam formato `Mistral AI`, nao `OpenAI`
- `mistral-medium-2505` aceita capacity maxima de **1** (diferente dos outros que aceitam 10+)

## Verificacao

```bash
az cognitiveservices account deployment list \
  --name "$FOUNDRY_ACCOUNT" \
  --resource-group "$FOUNDRY_RG_NAME" \
  --query "[].{name:name, model:properties.model.name, format:properties.model.format, status:properties.provisioningState}" \
  -o table
```

Esperado:
```
Name                 Model                Format      Status
-------------------  -------------------  ----------  ---------
mistral-large-3      Mistral-Large-3      Mistral AI  Succeeded
gpt-4-1              gpt-4.1              OpenAI      Succeeded
mistral-medium-2505  mistral-medium-2505  Mistral AI  Succeeded
```

## Valores para `.env.azure.<env>`

O `provision.sh` gera automaticamente, mas se precisar configurar manualmente:

```bash
AZURE_FOUNDRY_ENDPOINT=https://<foundry-account>.cognitiveservices.azure.com/
AZURE_OPENAI_API_KEY=<key obtida via az cognitiveservices account keys list>
FOUNDRY_MODELS=mistral-large-3,gpt-4-1,mistral-medium-2505
FOUNDRY_PRIMARY_MODEL=mistral-large-3
```

## Proximo passo

Com modelos prontos, siga para [03_CONFIGURE_RBAC.md](03_CONFIGURE_RBAC.md).
