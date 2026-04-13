# scripts — Automacao e ferramentas

Scripts de automacao organizados por dominio.

```
scripts/
├── azure/       Provisionamento e gestao da infraestrutura Azure
├── openshift/   Build, deploy e gestao de recursos no OpenShift
├── testing/     Testes de carga, regressao e benchmark de modelos
└── 3scale/      Configuracao do API Gateway Red Hat 3scale
```

## azure/

| Script | Descricao |
|---|---|
| `provision.sh` | Provisionamento completo via Bicep (AI Foundry, Doc Intelligence, Vision, Language) |
| `deploy_models.sh` | Deploy de modelos LLM (GPT, Claude) no Azure AI Foundry |
| `configure_rbac.sh` | Role assignments para desenvolvimento local |
| `verify.sh` | Checklist de verificacao de recursos provisionados |
| `smoke_test.sh` | Teste E2E dos servicos Azure |
| `destroy.sh` | Teardown completo (com protecao de producao) |

[Detalhes](azure/README.md)

## openshift/

| Script | Descricao |
|---|---|
| `build-push.sh` | Build container (x86 cross-platform) + push para quay-corp |
| `deploy.sh` | Deploy orquestrado: OBC, env vars, imagem, rollout, labels |
| `deploy-demo-client.sh` | Deploy/teardown do cliente webhook para testes E2E async |
| `update-chart.sh` | Vendoring do Chart.js (air-gap) |

[Detalhes](openshift/README.md)

## testing/

| Script | Descricao |
|---|---|
| `load-test.sh` | Carga em massa multi-client via API (round-robin, token renewal) |
| `client_async_demo.py` | Cliente CLI async: polling ou callback webhook (HMAC-SHA256) |
| `run_regression.py` | Regressao automatizada contra golden files |
| `generate_baseline.py` | Geracao de golden files (AWS ou Azure) |
| `benchmark_models.py` | Benchmark comparativo de modelos LLM |
| `baseline_metrics.py` | Analise de metricas do baseline AWS |
| `compare_medical_entities.py` | Comparacao de entidades medicas AWS vs Azure |

[Detalhes](testing/README.md)

## 3scale/

| Script | Descricao |
|---|---|
| `apply.sh` | Gestao de Product + Backend + mapping rules + policies |
| `apply-devportal.sh` | Dev Portal: planos, ActiveDocs (OpenAPI), templates CMS |
| `apply-keycloak-cors.sh` | CORS no Keycloak para Swagger UI do Dev Portal |
| `reset-metric.sh` | Reset de contadores (nova metrica, redireciona mapping rules) |

[Detalhes](3scale/README.md)
