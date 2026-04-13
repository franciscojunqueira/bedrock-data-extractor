# Azure — Infraestrutura e Deploy

Documentacao operacional para provisionar e operar a infraestrutura Azure
do pdf-health-data-extractor.

## Guias

| # | Documento | Objetivo |
|---|---|---|
| 00 | [Pre-requisitos](00_PREREQUISITES.md) | Subscription, CLI, cotas, dataset de regressao |
| 01 | [Provisionar Infraestrutura](01_PROVISION_INFRASTRUCTURE.md) | Bicep + az CLI para criar todos os recursos |
| 02 | [Deploy Modelos Foundry](02_DEPLOY_FOUNDRY_MODELS.md) | Mistral Large 3 (principal) + GPT-4.1 + Mistral Medium (fallback) |
| 03 | [Configurar RBAC](03_CONFIGURE_RBAC.md) | Managed Identity + roles |
| 04 | [Desenvolvimento Local](04_LOCAL_DEVELOPMENT.md) | Dev com `az login`, sem keys no `.env` |
| 05 | [Deploy Aplicacao](05_DEPLOY_APPLICATION.md) | DEPRECATED — deploy migrou para OpenShift |
| 06 | [Observabilidade](06_OBSERVABILITY.md) | App Insights + telemetria |
| 07 | [Isolamento de Rede](07_NETWORK_ISOLATION.md) | Private Endpoints + VNet + firewall (LGPD) |

## Documentos estrategicos

- [AZURE_PORTABILITY_ANALYSIS.md](../AZURE_PORTABILITY_ANALYSIS.md) — Mapa AWS → Azure
- [AZURE_MIGRATION_PLAN.md](../AZURE_MIGRATION_PLAN.md) — Plano por fases, riscos, criterios
- [LGPD.md](../LGPD.md) — Analise de protecao de dados e mitigacoes

## Infraestrutura como codigo

Templates Bicep em [infra/azure/](../../infra/azure/):

| Template | O que cria |
|---|---|
| `main.bicep` | Servicos cognitivos (Doc Intelligence, Language, Vision), Key Vault, Storage, Log Analytics, App Insights, Managed Identity + RBAC |
| `foundry.bicep` | AI Foundry com modelos LLM: Mistral Large 3, GPT-4.1, Mistral Medium 2505 (brazilsouth) |
| `network.bicep` | VNet spoke + subnet para Private Endpoints + Private DNS Zones |
| `private-endpoints.bicep` | Private Endpoints para todos os servicos + DNS A-records |
| `cost_mgmt_rbac.bicep` | Cost Management Reader (subscription-scoped) |

Parameter files:

| Arquivo | Descricao |
|---|---|
| `main.parameters.example.json` | Template de parametros para servicos |
| `foundry.parameters.example.json` | Template de parametros para Foundry |
| `network.parameters.example.json` | Template de parametros de rede (CIDR, Hub VNet, DNS Zones) |

## Scripts de automacao

| Script | Proposito |
|---|---|
| [provision.sh](../../scripts/azure/provision.sh) | Deploy completo: servicos + Foundry + rede (opcional) |
| [deploy_models.sh](../../scripts/azure/deploy_models.sh) | Verifica/recria modelos LLM no Foundry |
| [configure_rbac.sh](../../scripts/azure/configure_rbac.sh) | Role assignments para dev local |
| [verify.sh](../../scripts/azure/verify.sh) | Verifica recursos, PEs, acesso publico, regiao LGPD |
| [smoke_test.sh](../../scripts/azure/smoke_test.sh) | Teste E2E dos servicos Azure |
| [destroy.sh](../../scripts/azure/destroy.sh) | Teardown completo (com protecao de prod) |

### Deploy por subscription

O parametro `<env>` (dev/staging/prod) define o nome dos recursos.
A **subscription** e controlada por `az account set` — o script
confirma com o operador antes de executar.

```bash
# Sandbox (Arquitetura de TI)
az account set --subscription "Orizon-Sandbox"
./scripts/azure/provision.sh dev --with-network

# Dev (Produtos Orizon)
az account set --subscription "Produtos Orizon"
./scripts/azure/provision.sh dev --with-network

# Prod (Produtos Orizon)
az account set --subscription "Produtos Orizon"
./scripts/azure/provision.sh prod --with-network
```

Detalhes de parametrizacao por equipe: [07_NETWORK_ISOLATION.md](07_NETWORK_ISOLATION.md)
