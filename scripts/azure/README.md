# scripts/azure — Provisionamento e gestao Azure

Scripts de automacao para o ciclo de vida da infraestrutura Azure
(AI Foundry, Document Intelligence, Vision, Language, Key Vault, Storage).

## Pre-requisitos

- Azure CLI (`az`) logado
- `jq` instalado
- Arquivo de parametros em `infra/azure/parameters.<env>.json`
- Providers registrados (`Microsoft.CognitiveServices`, `Microsoft.KeyVault`, etc.)

## Scripts

### provision.sh

Provisionamento completo da infraestrutura via Bicep.

```bash
# Infra base (servicos, Foundry, .env)
./scripts/azure/provision.sh dev

# Infra + rede isolada (VNet, Private Endpoints, fecha acesso publico)
./scripts/azure/provision.sh dev --with-network
```

O parametro `<env>` (dev, staging, prod) define o **nome dos recursos** no Azure
(ex: `rg-pdfhealth-dev`). A **subscription** e controlada pelo `az account set`
— o script exibe a subscription ativa e pede confirmacao antes de executar.

Deploy por subscription:
```bash
# Sandbox (Arquitetura)
az account set --subscription "Orizon-Sandbox"
./scripts/azure/provision.sh dev --with-network

# Dev (Produtos)
az account set --subscription "Produtos Orizon"
./scripts/azure/provision.sh dev --with-network

# Prod (Produtos)
az account set --subscription "Produtos Orizon"
./scripts/azure/provision.sh prod --with-network
```

Etapas:
1. Valida pre-requisitos (CLI, login, providers)
2. Confirma subscription com o operador
3. Cria resource groups (principal + Foundry)
4. Deploya `infra/azure/main.bicep` (Brazil South)
5. Deploya `infra/azure/foundry.bicep` (Mistral/GPT, brazilsouth)
6. [--with-network] VNet + Private Endpoints + fecha acesso publico
7. Gera `.env.azure.<env>` com todos os endpoints

Parameter files por ambiente: `infra/azure/main.parameters.<env>.json`,
`network.parameters.<env>.json`. Veja `docs/azure/07_NETWORK_ISOLATION.md`
para detalhes de configuracao por equipe (Plataformas/Telecom).

### deploy_models.sh

Deploy de modelos LLM no Azure AI Foundry.

```bash
./scripts/azure/deploy_models.sh dev                    # modelos padrao (GPT)
DEPLOY_CLAUDE=true ./scripts/azure/deploy_models.sh dev # + Claude Sonnet/Haiku
```

Valida modelos esperados do Bicep (mistral-large-3, gpt-4-1, mistral-medium-2505)
e opcionalmente deploya modelos Anthropic se `DEPLOY_CLAUDE=true`.

### configure_rbac.sh

Aplica role assignments para desenvolvimento local.

```bash
./scripts/azure/configure_rbac.sh dev
```

Roles atribuidos ao usuario atual:
- Cognitive Services User
- Key Vault Secrets Officer
- Storage Blob Contributor
- Cognitive Services OpenAI User

### verify.sh

Checklist de verificacao de recursos provisionados.

```bash
./scripts/azure/verify.sh dev
```

Verifica existencia de: Resource Group, Document Intelligence, Language Service,
Vision, Key Vault, Storage Account, Managed Identity, Log Analytics, App Insights.

### smoke_test.sh

Teste E2E dos servicos Azure com dados reais.

```bash
./scripts/azure/smoke_test.sh dev
```

Testa:
- Document Intelligence (autenticacao + OCR)
- Text Analytics for Health (texto PT-BR)
- Vision (autenticacao)
- Foundry Claude (com tratamento de erro de quota)

### destroy.sh

Teardown completo de todos os recursos Azure de um ambiente.

```bash
./scripts/azure/destroy.sh dev  # requer confirmacao manual
```

- Exige digitacao do nome do ambiente para confirmar
- **Bloqueia execucao para `prod`** — protecao contra destruicao acidental
- Remove resource groups principal e Foundry

## Fluxo tipico

```bash
./scripts/azure/provision.sh dev        # 1. provisionar
./scripts/azure/deploy_models.sh dev    # 2. modelos LLM
./scripts/azure/configure_rbac.sh dev   # 3. RBAC dev local
./scripts/azure/verify.sh dev           # 4. verificar recursos
./scripts/azure/smoke_test.sh dev       # 5. testar E2E
```
