# Observabilidade — Estrategia por ambiente

A aplicacao usa **OpenTelemetry** como camada de abstraçao para telemetria.
O backend de exportacao varia por ambiente:

| Ambiente | Subscription | Cluster | Backend | Configuracao |
|---|---|---|---|---|
| Sandbox | Orizon-Sandbox | ocpdh | **Azure Application Insights** | `APPLICATIONINSIGHTS_CONNECTION_STRING` |
| Dev | Orizon Produtos DEV | ocpdh | **Datadog APM** | DaemonSet DD Agent + env vars `DD_*` |
| Prod | Orizon Produtos PRD | ocppr | **Datadog APM** | DaemonSet DD Agent + env vars `DD_*` |

**Application Insights e provisionado apenas na subscription Sandbox**
(via `main.bicep`). Nas subscriptions Produtos (DEV e PRD), a
observabilidade e feita inteiramente pelo **Datadog**, que ja esta
operacional nos clusters ocpdh e ocppr.

## Sandbox — Application Insights

### Quando esta ativo

O modulo `app/telemetry.py` verifica a env var
`APPLICATIONINSIGHTS_CONNECTION_STRING`. Se estiver definida, configura o
exporter Azure Monitor. Se nao, telemetria vira no-op (app funciona
normalmente).

### Metricas e spans exportados

| Metrica / Span | Tipo | Atributos |
|---|---|---|
| `extraction.duration` | Histogram (ms) | provider, method, status |
| `llm.tokens_in` / `llm.tokens_out` | Histogram | model |
| `ocr.fallback_used` | Counter | from_method, to_method |
| `azure.extract_text` | Span | provider, pdf.size_mb, ocr.method, text.length |
| `azure.extract_structured_data` | Span | provider, text.length, models.configured |
| `azure.llm.invoke` | Span | model, attempt, llm.max_tokens, tokens_in, tokens_out |

**LGPD**: nenhum conteudo de documento, prompt ou dado de paciente e incluido
nos spans ou metricas — apenas valores numericos.

### Consulta no portal Azure

```
Application Insights → appi-pdfhealth-dev → Logs (Kusto)
```

Queries uteis:

```kusto
// Latencia p95 por modelo nos ultimos 7 dias
dependencies
| where name startswith "azure.llm.invoke"
| summarize p95=percentile(duration, 95) by tostring(customDimensions.model)
| order by p95 desc

// Erros de extracao
requests
| where success == false
| summarize count() by bin(timestamp, 1h)
| render timechart
```

## Dev / Prod — Datadog

Nas subscriptions Produtos, a observabilidade e feita pelo Datadog:

### Componentes

| Componente | Descricao |
|---|---|
| **DaemonSet DD Agent** | Coleta metricas de infra em cada node do cluster |
| **Admission Controller** | Injeta sidecar de tracing via label `admission.datadoghq.com/enabled: "true"` |
| **Unified Service Tagging** | Labels `tags.datadoghq.com/{env,service,version}` no pod template |
| **Log Collection** | Annotation `ad.datadoghq.com/extract-documents.logs` para coleta automatica |

### Configuracao

Aplicada exclusivamente pelo overlay `k8s/overlays/prd/` e pelo
`scripts/openshift/deploy.sh` (condicional a `env == prd`):

| Env var | Valor | Descricao |
|---|---|---|
| `DD_AGENT_HOST` | `status.hostIP` (fieldRef) | IP do DD Agent no node |
| `DD_SERVICE` | `extract-documents` | Nome do servico |
| `DD_ENV` | `prd` | Ambiente |
| `DD_VERSION` | Tag da imagem | Versao |
| `DD_TRACE_ENABLED` | `true` | Habilita APM |
| `DD_LOGS_INJECTION` | `true` | Correlacao trace ↔ log |
| `DD_RUNTIME_METRICS_ENABLED` | `true` | Metricas de runtime Python |

Secret `datadog-creds` com `DD_API_KEY` — criado por `deploy.sh` etapa 2.

### O que NAO vai para o Datadog

A `APPLICATIONINSIGHTS_CONNECTION_STRING` nao e configurada em Dev/Prod.
O modulo `app/telemetry.py` detecta a ausencia e desativa o exporter Azure
Monitor — os spans e histogramas do OpenTelemetry continuam existindo como
objetos no-op (sem overhead), enquanto o DD Agent coleta via auto-instrumentacao.

## Dashboards internos (todos os ambientes)

Independentes do backend de telemetria, os dashboards internos funcionam
em qualquer ambiente porque usam **Redis diretamente**:

| Rota | Dashboard | Fonte |
|---|---|---|
| `/estatisticas` | FinOps | Redis (volume, top clientes) + Azure Cost Management |
| `/observabilidade` | Operacional | Redis (latencia por cliente, throughput/hora, error rate) |

## Logging

A aplicacao loga para stdout (padrao 12-factor):

| Ambiente | Coleta | Destino |
|---|---|---|
| Sandbox | `oc logs` (manual) | Efemero (stdout) |
| Dev / Prod | DD Agent (auto-discovery via annotation) | Datadog Log Management |

Logs sanitizados: `_safe_traceback()` trunca tracebacks em 200 chars/linha
para evitar vazamento de PHI (LGPD).

## Proximo passo

Siga para [07_NETWORK_ISOLATION.md](07_NETWORK_ISOLATION.md) — isolamento de rede com Private Endpoints.
