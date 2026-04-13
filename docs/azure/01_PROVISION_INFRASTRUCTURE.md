# Provisionamento de Infraestrutura Azure

Este guia cria toda a infraestrutura Azure necessária para a aplicação via IaC (Bicep). Tempo estimado: ~15 min.

## Visão geral do que será criado

```
Resource Group (Brazil South)
├── Document Intelligence (S0)
├── Language Service (S)
├── Vision (S1)
├── Key Vault
├── Storage Account (+ container textract-temp)
├── User-Assigned Managed Identity
├── Log Analytics Workspace
└── Application Insights

# NOTA: Azure Container Registry e Container Apps Environment foram
# removidos do Bicep em 2026-04. A aplicacao roda no OpenShift
# lab-arquitetura e consome imagens de quay-corp.orizon.com.br.

Resource Group (Brazil South)  [Foundry LLM]
└── AI Services (Foundry)
    ├── mistral-large-3      (principal)
    ├── gpt-4.1              (fallback)
    └── mistral-medium-2505  (fallback custo)
```

## Opção A — Automação completa (recomendado)

Execute o script wrapper que faz **tudo**:

```bash
./scripts/azure/provision.sh dev
```

Esse script:
1. Valida pré-requisitos
2. Lê `infra/azure/parameters.json`
3. Cria os resource groups
4. Aplica o template Bicep em `infra/azure/main.bicep`
5. Armazena todos os endpoints e chaves no Key Vault
6. Gera arquivo `.env.azure.dev` local com endpoints (sem secrets — usa Key Vault references)
7. Imprime um sumário com próximos passos

**Ambientes suportados:** `dev`, `staging`, `prod` (cada um usa `parameters.{env}.json` se existir, senão cai para `parameters.json`).

## Opção B — Manual passo a passo

Use esta opção se quiser entender cada recurso ou adaptar.

### B.1. Variáveis

```bash
source infra/azure/load_params.sh dev
# Isto popula: APP_NAME, ENVIRONMENT, PRIMARY_REGION, FOUNDRY_REGION, RG_NAME, etc.
```

### B.2. Resource Group principal

```bash
az group create \
  --name "$RG_NAME" \
  --location "$PRIMARY_REGION" \
  --tags app="$APP_NAME" env="$ENVIRONMENT" managedBy=bicep
```

### B.3. Deploy Bicep

```bash
az deployment group create \
  --resource-group "$RG_NAME" \
  --template-file infra/azure/main.bicep \
  --parameters @infra/azure/parameters.json \
  --parameters environment="$ENVIRONMENT" \
  --name "deploy-$(date +%Y%m%d-%H%M%S)"
```

### B.4. Resource Group + Foundry (Brazil South)

```bash
az group create \
  --name "${RG_NAME}-foundry" \
  --location "$FOUNDRY_REGION" \
  --tags app="$APP_NAME" env="$ENVIRONMENT"

az deployment group create \
  --resource-group "${RG_NAME}-foundry" \
  --template-file infra/azure/foundry.bicep \
  --parameters @infra/azure/parameters.json
```

### B.5. Verificação

```bash
./scripts/azure/verify.sh dev
```

O script testa:
- Cada endpoint Cognitive Services responde
- Managed Identity tem roles corretos
- Key Vault tem todos os secrets esperados
- Storage container existe

## Variáveis que saem do provisionamento

Após sucesso, os seguintes valores ficam disponíveis:

| Valor | Onde fica | Uso |
|---|---|---|
| `AZURE_DOC_INTEL_ENDPOINT` | `.env.azure.dev` | código |
| `AZURE_LANGUAGE_ENDPOINT` | `.env.azure.dev` | código |
| `AZURE_VISION_ENDPOINT` | `.env.azure.dev` | código |
| `AZURE_STORAGE_ACCOUNT` | `.env.azure.dev` | código |
| `AZURE_KEY_VAULT_URI` | `.env.azure.dev` | código |
| `AZURE_CLIENT_ID` (managed identity) | `.env.azure.dev` | auth |
| `ANTHROPIC_FOUNDRY_RESOURCE` | `.env.azure.dev` | LLM |
| Chaves (`*_KEY`) | Key Vault apenas | nunca no `.env` |

## Custo estimado

Com os SKUs default:

| Recurso | SKU | Custo/mês (idle) |
|---|---|---|
| Document Intelligence | S0 | $0 (pay per transaction) |
| Language | S | $0 (pay per transaction) |
| Vision | S1 | $0 (pay per transaction) |
| Key Vault | Standard | ~$0.03 |
| Storage LRS | Standard | ~$0.05 |
| Log Analytics | Pay-as-you-go | ~$2 (5 GB) |
| App Insights | Workspace-based | incluso no Log Analytics |
| Foundry Hub | — | $0 base |

**Total idle:** ~$2-3/mês. Custo variável domina conforme uso: ~$10/1000 páginas em `prebuilt-layout`, ~$2.50/1M tokens GPT-4.1 input.

## Troubleshooting comum

| Erro | Causa | Solução |
|---|---|---|
| `MissingSubscriptionRegistration` | Provider não registrado | Rode `az provider register` do [00_PREREQUISITES.md](00_PREREQUISITES.md) |
| `SkuNotAvailable` | Cota esgotada na região | Mude região ou pedir aumento de cota |
| `DeploymentModelNotSupported` | Modelo nao disponivel na regiao | Verificar disponibilidade em brazilsouth no Azure AI Foundry portal |
| `InsufficientPermissions` | Falta User Access Administrator | Admin da subscription precisa promover você |
| `NameAlreadyExists` (Storage/KV) | Nomes globais já usados | Script gera sufixo aleatório; rode `./scripts/azure/provision.sh --regenerate-suffix` |

## Próximo passo

Com infra provisionada, siga para [02_DEPLOY_FOUNDRY_MODELS.md](02_DEPLOY_FOUNDRY_MODELS.md).
