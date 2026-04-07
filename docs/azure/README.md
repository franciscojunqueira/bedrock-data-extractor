# Guias de Migração Azure — Índice

Documentação operacional para provisionar e migrar para Azure. Leia na ordem.

| # | Documento | Tempo | Objetivo |
|---|---|---|---|
| 00 | [Pré-requisitos](00_PREREQUISITES.md) | 30 min | Subscription, CLI, cotas, dataset de regressão |
| 01 | [Provisionar Infraestrutura](01_PROVISION_INFRASTRUCTURE.md) | 15 min | Bicep + az CLI para criar todos os recursos |
| 02 | [Deploy Modelos Foundry](02_DEPLOY_FOUNDRY_MODELS.md) | 10 min | Claude Sonnet/Haiku + GPT-4.1 fallback |
| 03 | [Configurar RBAC](03_CONFIGURE_RBAC.md) | 5 min | Managed Identity + roles |
| 04 | [Desenvolvimento Local](04_LOCAL_DEVELOPMENT.md) | 10 min | Dev com `az login`, sem keys no `.env` |
| 05 | [Deploy Aplicação](05_DEPLOY_APPLICATION.md) | 15 min | Container Apps + ACR + CI/CD |
| 06 | [Observabilidade](06_OBSERVABILITY.md) | 10 min | App Insights + dashboards + alertas |

## Documentos estratégicos

- [AZURE_PORTABILITY_ANALYSIS.md](../AZURE_PORTABILITY_ANALYSIS.md) — Mapa AWS → Azure
- [AZURE_MIGRATION_PLAN.md](../AZURE_MIGRATION_PLAN.md) — Plano por fases, riscos, critérios

## Infraestrutura como código

- [infra/azure/main.bicep](../../infra/azure/main.bicep) — Template principal
- [infra/azure/foundry.bicep](../../infra/azure/foundry.bicep) — Foundry em região separada
- [infra/azure/parameters.example.json](../../infra/azure/parameters.example.json) — Template de parâmetros

## Scripts de automação

| Script | Propósito |
|---|---|
| [scripts/azure_provision.sh](../../scripts/azure_provision.sh) | Deploy completo da infra |
| [scripts/azure_deploy_models.sh](../../scripts/azure_deploy_models.sh) | Deploy modelos Foundry |
| [scripts/azure_configure_rbac.sh](../../scripts/azure_configure_rbac.sh) | Role assignments |
| [scripts/azure_verify.sh](../../scripts/azure_verify.sh) | Verifica recursos |
| [scripts/azure_smoke_test.sh](../../scripts/azure_smoke_test.sh) | Teste E2E dos serviços |
| [scripts/azure_deploy_app.sh](../../scripts/azure_deploy_app.sh) | Build + push ACR + deploy Container App |
| [scripts/azure_destroy.sh](../../scripts/azure_destroy.sh) | Teardown completo (cuidado!) |

## Execução guiada por agente

Para executar o plano de migração passo a passo com supervisão de um agente especializado, use:

```bash
claude  # dentro do repo
```

Depois:
```
Use o subagente azure-migration-executor para continuar o plano
```

O agente lê [AZURE_MIGRATION_PLAN.md](../AZURE_MIGRATION_PLAN.md), identifica a próxima fase pendente e executa com os scripts acima.
