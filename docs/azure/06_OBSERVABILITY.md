# Observabilidade — Application Insights e Dashboards

## Métricas customizadas

| Métrica | Unidade | Dimensões |
|---|---|---|
| `extraction.duration` | ms | provider, method, status |
| `extraction.pages` | count | provider |
| `extraction.cost_estimate_usd` | decimal | provider, service |
| `llm.tokens_in` / `llm.tokens_out` | count | model |
| `llm.retries` | count | model, reason |
| `ocr.fallback_used` | count | from_method, to_method |

## Instrumentação OpenTelemetry

Exemplo (a ser adicionado em `app/telemetry.py` pelo agente na Fase 8):

```python
from azure.monitor.opentelemetry import configure_azure_monitor
from opentelemetry import trace, metrics

configure_azure_monitor(
    connection_string=os.environ["APPLICATIONINSIGHTS_CONNECTION_STRING"]
)

tracer = trace.get_tracer("bedrock-extractor")
meter = metrics.get_meter("bedrock-extractor")

extraction_duration = meter.create_histogram(
    "extraction.duration",
    unit="ms",
    description="Tempo total de extração ponta a ponta"
)
```

Uso:
```python
with tracer.start_as_current_span("extract_text") as span:
    span.set_attribute("provider", "azure")
    span.set_attribute("method", "doc_intelligence")
    # ...
    extraction_duration.record(elapsed_ms, {"provider": "azure"})
```

## Dashboard

Rode:

```bash
./scripts/azure_create_dashboard.sh dev
```

Cria dashboard JSON com:
- Gráfico de latência p50/p95/p99 por provider
- Taxa de erro por endpoint
- Custo estimado acumulado diário
- Top 10 documentos mais lentos
- Comparativo A/B quando `/api/extract?compare=true` estiver ativo

## Alertas

```bash
./scripts/azure_create_alerts.sh dev
```

Cria:
- Error rate > 5% em 5 min → email
- Latência p95 > 30s em 10 min → email
- Custo diário > $X → email
- Foundry 429 rate > 10/min → email

## Próximo passo

Siga para [07_MIGRATION_CHECKLIST.md](07_MIGRATION_CHECKLIST.md) — o checklist de cutover.
