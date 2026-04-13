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

### Ativacao

O modulo `app/telemetry.py` verifica a env var
`APPLICATIONINSIGHTS_CONNECTION_STRING`. Se estiver definida, configura o
exporter Azure Monitor. Se nao, telemetria vira no-op (app funciona
normalmente).

A connection string e armazenada numa Secret do OpenShift (nao no
`deployment.yaml`, pois contem a InstrumentationKey):

```bash
# Criar a secret (uma unica vez)
oc create secret generic appinsights-creds \
  --from-literal=APPLICATIONINSIGHTS_CONNECTION_STRING='InstrumentationKey=...;IngestionEndpoint=...'

# O deployment.yaml ja referencia via secretKeyRef (optional: true)
# Em ambientes sem a secret, a telemetria fica desabilitada sem erro.
```

A connection string esta disponivel no Key Vault provisionado pelo
`main.bicep` (secret `AppInsightsConnectionString`), ou pode ser obtida
no portal Azure: Application Insights > `appi-pdfhealth-dev` > Overview >
Connection String.

### Filtragem de probes Kubernetes

O Kubernetes chama `/livez` (a cada 30s) e `/readyz` (a cada 10s),
gerando ~480 traces/hora de ruido sem valor diagnostico. O modulo
`app/telemetry.py` registra um filtro pre-export que descarta traces
de `/livez`, `/readyz` e `/health` antes de enviar ao Application
Insights.

Isso reduz o volume de ingestao em ~95%, mantendo o custo dentro do
free tier (5 GB/mes) mesmo com o pod rodando 24/7. Apenas requests
reais (`/api/*`, paginas web) sao exportados.

### Custo estimado (Sandbox)

| Item | Volume | Custo |
|---|---|---|
| Probes K8s (filtrados) | ~11.500/dia | R$ 0 (descartados) |
| Requests reais | ~5-50/dia (dev) | < 1 MB/mes |
| Free tier App Insights | 5 GB/mes | R$ 0 |
| **Total estimado** | | **R$ 0** (dentro do free tier) |

Em producao, a observabilidade e feita pelo **Datadog** — o Application
Insights nao e provisionado nem configurado nas subscriptions Produtos.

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
