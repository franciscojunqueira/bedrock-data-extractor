# Documentacao — Document Extractor

Indice da documentacao tecnica do pdf-health-data-extractor.

## Referencia

| Documento | Descricao |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | Arquitetura completa: topologia, pipeline, modos de consumo, 3scale, probes, observabilidade, LGPD, rede |
| [LGPD.md](LGPD.md) | Analise de protecao de dados: fluxo de PHI, mitigacoes, pendencias juridicas |

## Azure

Guias operacionais para provisionamento e gestao da infraestrutura Azure.

| Documento | Descricao |
|---|---|
| [azure/README.md](azure/README.md) | Indice dos guias Azure, templates Bicep, scripts |
| [azure/00_PREREQUISITES.md](azure/00_PREREQUISITES.md) | Subscription, CLI, cotas, naming conventions |
| [azure/01_PROVISION_INFRASTRUCTURE.md](azure/01_PROVISION_INFRASTRUCTURE.md) | Provisionamento via Bicep (servicos + Foundry) |
| [azure/02_DEPLOY_FOUNDRY_MODELS.md](azure/02_DEPLOY_FOUNDRY_MODELS.md) | Deploy de modelos LLM (Mistral, GPT-4.1) |
| [azure/03_CONFIGURE_RBAC.md](azure/03_CONFIGURE_RBAC.md) | Role assignments (Managed Identity, dev local) |
| [azure/04_LOCAL_DEVELOPMENT.md](azure/04_LOCAL_DEVELOPMENT.md) | Desenvolvimento local com az login |
| [azure/05_DEPLOY_APPLICATION.md](azure/05_DEPLOY_APPLICATION.md) | DEPRECATED — deploy migrou para OpenShift |
| [azure/06_OBSERVABILITY.md](azure/06_OBSERVABILITY.md) | Application Insights, telemetria, queries Kusto |
| [azure/07_NETWORK_ISOLATION.md](azure/07_NETWORK_ISOLATION.md) | Private Endpoints, VNet, firewall, Hub-Spoke (LGPD) |

## Relatorios e benchmarks

| Documento | Descricao |
|---|---|
| [MODEL_BENCHMARK.md](MODEL_BENCHMARK.md) | Benchmark comparativo de modelos LLM (2026-04-10) |
| [PARITY_REPORT.md](PARITY_REPORT.md) | Relatorio de paridade AWS → Azure (86.12% com Mistral Large 3) |

## ADRs (Architecture Decision Records)

| ADR | Status | Descricao |
|---|---|---|
| [ADR-001](adr/ADR-001-stack-migration-feasibility.md) | Proposto | Viabilidade de reescrita Python → Java/.NET |
| [ADR-002](adr/ADR-002-statistics-dashboard.md) | Aceito | Design dos dashboards FinOps e Observabilidade |
| [ADR-003](adr/ADR-003-async-safety-rules.md) | Aceito | Regras de concorrencia do worker async |

Pesquisas de suporte:
- [orizon-stack-inventory.md](adr/research/orizon-stack-inventory.md) — Inventario da stack Orizon
- [sdk-parity-matrix.md](adr/research/sdk-parity-matrix.md) — Matriz de paridade SDK Python/Java/.NET

## Guias operacionais

| Documento | Descricao |
|---|---|
| [async-extraction.md](async-extraction.md) | Referencia operacional do fluxo async (polling + callback) |

## Backlog

| Documento | Descricao |
|---|---|
| [plans/DOCUMENT_CLASSIFICATION_PLAN.md](plans/DOCUMENT_CLASSIFICATION_PLAN.md) | Classificacao automatica de documentos e selecao dinamica de schema (Fase 1 concluida) |
| [plans/ABOUT_PAGE_IMPROVEMENTS.md](plans/ABOUT_PAGE_IMPROVEMENTS.md) | 11 melhorias pendentes na pagina Sobre |

## Arquivo (trabalho concluido)

Planos de implementacao cujo trabalho ja foi realizado. Mantidos para
referencia historica das decisoes tomadas.

| Documento | Descricao |
|---|---|
| [archive/ASYNC_EXTRACTION_PLAN.md](archive/ASYNC_EXTRACTION_PLAN.md) | Plano de implementacao do fluxo async (concluido) |
| [archive/AZURE_MIGRATION_PLAN.md](archive/AZURE_MIGRATION_PLAN.md) | Plano de migracao AWS → Azure por fases (concluido) |
| [archive/ESTATISTICAS_DASHBOARD_PLAN.md](archive/ESTATISTICAS_DASHBOARD_PLAN.md) | Plano dos dashboards FinOps/Observabilidade (concluido) |
