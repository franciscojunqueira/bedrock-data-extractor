# ADR-002: Dashboard de estatísticas in-app com separação OLTP/OLAP pragmática

| Campo          | Valor                                                                     |
| -------------- | ------------------------------------------------------------------------- |
| **Status**     | Accepted                                                                  |
| **Data**       | 2026-04-11                                                                |
| **Contexto**   | `pdf-health-data-extractor` · item de menu "Estatísticas"                 |
| **Autores**    | Arquitetura de TI — Orizon                                                |
| **Referências**| [plano original](../plans/ESTATISTICAS_DASHBOARD_PLAN.md) · [async](../ASYNC_EXTRACTION_PLAN.md) |
| **Supersedes** | —                                                                         |

## Contexto

A aplicação atende múltiplos clientes (Applications no 3scale) via APIcast e
precisa expor visibilidade operacional (volume por cliente, taxa de sucesso,
distribuição por schema, custo estimado) dentro da própria UI, sob SSO OIDC
de negócio. Os dados vivem hoje em três lugares parciais: 3scale Admin
Portal (hits), Azure Cost Management (custo real, RBAC específico) e Redis
(estado de jobs assíncronos com TTL de 1h).

A primeira implementação do dashboard — `build_dashboard_payload` + handler
`/api/stats` — funcionou mas apresentou latência perceptível no reload
(14-30ms warm, 1-3s cold). Uma revisão levantou uma preocupação legítima:

> "Não gostaria de ter uma solução analítica pesando dentro do mesmo código
> transacional."

Este ADR registra a decisão de manter o dashboard in-process com otimizações
agressivas em vez de extrair para um worker separado ou ferramenta externa,
e os gatilhos que revisitam essa decisão.

## Decisão

**Manter o dashboard no mesmo processo FastAPI, com 4 otimizações que
eliminam a pressão no caminho transacional e latência sub-10ms no caminho
quente.** Documentar gatilhos explícitos para migrar para worker separado
(Fase B) ou para Datadog/Prometheus (Fase C) quando a escala justificar.

## Arquitetura em camadas

```text
┌─────────────────────────────────────────────────────────────────┐
│  Browser (Chart.js via CDN)                                     │
│    ├─ GET /estatisticas   → template statistics.html            │
│    └─ GET /api/stats?...  → JSON (polling 30s + filtros)        │
└──────────────────────────┬──────────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────────┐
│  FastAPI handler (async, mesmo event loop da API transacional)  │
│    ├─ require_web_auth / _get_api_user (OIDC)                   │
│    └─ stats.build_dashboard_payload(preset, filters...)         │
└──────────────────────────┬──────────────────────────────────────┘
                           │
         ┌─────────────────┼──────────────────┐
         │                 │                  │
         ▼                 ▼                  ▼
  ┌────────────┐    ┌─────────────┐    ┌─────────────────┐
  │ Payload    │    │ Redis       │    │ 3scale Admin    │
  │ cache      │    │ pipelines   │    │ API (SWR cache) │
  │ TTL=15s    │    │ HGETALL ×N  │    │ fresh=5min      │
  │ (dedupe    │    │ em 1 RTT    │    │ stale=15min     │
  │  reloads)  │    └─────────────┘    └─────────────────┘
  └────────────┘           │                  │
                           ▼                  ▼
                   ┌───────────────────────────────┐
                   │ stats:hour|day|month:KEY      │
                   │   HASH { total,               │
                   │          status:done|error,   │
                   │          schema:X,            │
                   │          azp:Y,               │
                   │          sum_pdf_bytes }      │
                   └───────────────────────────────┘
                            ▲
                            │ _increment_stats() em app.jobs._run_job
                            │ (após done/error, fora do path crítico)
                            │
                   ┌────────┴──────────────────────┐
                   │ Worker async existente         │
                   │ (asyncio.to_thread + semaphore)│
                   └────────────────────────────────┘
```

### Componentes

| Componente | Responsabilidade | Arquivo |
|---|---|---|
| **Counters Redis agregados** | 3 rollups (hora/dia/mês) com TTL 48h/90d/2a. Escrita única via `pipeline()` no final de cada job. | [`app/jobs.py`](../../app/jobs.py) `_increment_stats()` |
| **Bulk fetch Redis** | `load_redis_counters_bulk(period, keys)` — pipeline N HGETALLs em 1 round-trip | [`app/stats.py`](../../app/stats.py) |
| **Single-pass aggregation** | `aggregate_and_timeseries()` — mesma varredura de buckets serve KPIs + série temporal | [`app/stats.py`](../../app/stats.py) |
| **Payload cache (in-process)** | TTL 15s key=hash(filtros). Dedupe reload + auto-refresh + concorrência multi-user | [`app/stats.py`](../../app/stats.py) `_payload_cache` |
| **3scale fetchers (SWR)** | `_swr_fetch()` — fresh/stale/miss com refresh em background single-flight | [`app/stats.py`](../../app/stats.py) |
| **Resolução de labels 3scale** | `fetch_3scale_applications()` + `resolve_client_labels()` — azp → nome amigável | [`app/stats.py`](../../app/stats.py) |
| **Endpoint JSON + Handler** | `/api/stats?preset=...&client=...` · validação 400 · fallback stale | [`app/main.py`](../../app/main.py) |
| **Frontend** | Chart.js 4 via CDN · filter bar · polling 30s · download CSV/JSON | [`app/templates/statistics.html`](../../app/templates/statistics.html) |

## Separação OLTP / OLAP

### Por que isto **não** pesa no caminho transacional

| Preocupação | Mitigação |
|---|---|
| "Agregação no mesmo processo rouba CPU da extração" | O handler `/api/stats` é async; o único CPU-bound real são os loops de merge em Python puro (10-30ms) durante a janela de cache miss. A extração (OCR + TA4H + LLM) roda em `asyncio.to_thread` com `asyncio.Semaphore(max_concurrent=2)` — worker threads separadas, sem contenção com o event loop que atende o dashboard. |
| "Cada reload faz 170+ HGETALLs no Redis" | Eliminado: `load_redis_counters_bulk` emite um único `pipeline(transaction=False).execute()` com ~30 comandos. Medido: 4 round-trips totais. |
| "Auto-refresh 30s × N usuários multiplica carga" | Payload cache TTL 15s faz reloads subsequentes custarem ~1ms. A primeira requisição do ciclo computa, as demais servem memory-cached. |
| "Cold path bate 3scale sob VPN a 1-3s" | SWR (stale-while-refresh): valores até 15min servem instantaneamente enquanto um refresh em background atualiza. Cold real só no primeiro hit após restart do pod. |
| "Dashboard + API transacional no mesmo pod compartilham Redis pool" | O `redis-py` client sincrono usa connection pool thread-safe. Worker threads async-wrapped em `asyncio.to_thread` não bloqueiam o loop do handler. |

### O que **continua** no processo transacional por escolha

- **Increment de counters** em `_run_job` pós-done/error. Custo: 1 pipeline Redis de ~10 comandos, ~1ms, fora do caminho quente do usuário (o cliente já recebeu o resultado). Zero impacto percebido pelo submitter.
- **Leitura de agregados** sob demanda via handler web/API com SSO.

## Benchmark antes / depois

Medido com 3scale dev live + Redis local + cache frio vs quente.

| Cenário | Antes | Depois | Ganho |
|---|---:|---:|---:|
| Cold (1ª request após restart, 2 chamadas externas 3scale) | ~1-3s | **~620ms** | 3-5× |
| Warm (cache 3scale fresco, payload cache miss) | 14-30ms | **3-5ms** | ~5× |
| Hot (payload cache hit — reload, auto-refresh, multi-user) | n/a | **~1ms** | ~20× |
| Pós payload-cache expiry (3scale ainda fresco) | n/a | **~1.6ms** | ✓ |
| Auto-refresh 30s em 2º+ cliente | 14-30ms | **~1ms** | dedupe |

## Modelo de dados Redis

```
stats:hour:2026-04-11T19            HASH, TTL=48h    — granularidade horária
stats:day:2026-04-11                HASH, TTL=90d    — granularidade diária
stats:month:2026-04                 HASH, TTL=730d   — granularidade mensal

Campos comuns (todos os buckets):
  total              int    — count de jobs finalizados (done+error)
  status:done        int    — jobs bem-sucedidos
  status:error       int    — jobs com erro
  schema:<nome>      int    — breakdown por schema
  azp:<client_id>    int    — breakdown por cliente OIDC
  sum_pdf_bytes      float  — soma do tamanho dos PDFs processados
```

**Por que HASH com prefixos e não uma chave por dimensão**: o tamanho
máximo do hash é trivial (~10 schemas × ~10 clientes × 3 granularidades
= ~300 campos) e a atomicidade do `pipeline()` mantém consistência cross-
dimensão. A escrita é O(1) e a leitura de um bucket inteiro custa 1
HGETALL.

**Limitação consciente**: os counters são *planos*. Não há cross-keying
(e.g. `stats:day:DATE:azp:X:schema:Y`) — filtros combinados
cliente+schema no frontend usam aproximação proporcional, documentada na
função `_counter_value_for_filter`. Fase 2 pode introduzir chaves
cross-keyed se pesquisa analítica fina for necessária.

## Camadas de cache

| Camada | Escopo | TTL | Propósito |
|---|---|---|---|
| **Payload cache** (`_payload_cache`) | Por combinação de filtros | 15s | Dedupe reload/auto-refresh/multi-user. Hit = ~1ms |
| **3scale fresh cache** (`_cache` com `_cache_get`) | Por endpoint × params | 5min (`STATS_3SCALE_CACHE_SECONDS`) | Evita HTTP externo no caminho quente |
| **3scale stale cache** (`_cache_get_stale`) | Idem | 15min (`STATS_3SCALE_STALE_SECONDS`) | SWR: serve valor antigo + refresh background |
| **Single-flight refresh** (`_inflight_refresh`) | Global por cache_key | Lifetime do refresh | Evita thundering-herd quando múltiplos handlers viram stale ao mesmo tempo |

Todas as camadas são **in-process** (dict Python, thread-safe para writes
atômicos em CPython via GIL). Não há cache distribuído entre réplicas —
cada pod tem seu próprio cache, o que é aceitável porque TTLs são curtos
e os counters Redis são a fonte de verdade.

## Endpoints e contratos

### `GET /estatisticas` — página HTML
Web auth via OIDC. Renderiza `statistics.html` com filter bar + Chart.js.

### `GET /api/stats?preset=...&...`
Query params:
- `preset`: `today|last24h|7d|30d|month|prev_month|custom` (default `30d`)
- `start`, `end`: ISO date quando `preset=custom`
- `granularity`: `hour|day|week|month` (default: auto-sugerido pelo span)
- `client`: azp (client_id OIDC) para filtrar
- `schema`: nome do schema para filtrar
- `status`: `done|error` para filtrar

Retorna:
```json
{
  "generated_at": "...",
  "period": { "preset", "start", "end", "granularity" },
  "filters": { "client", "schema", "status",
               "available_clients": [{"id","label"}],
               "available_schemas": [...] },
  "client_labels": { "<azp>": "<nome 3scale>" },
  "kpis": { "docs_total", "docs_done", "docs_error",
            "success_rate_pct", "active_clients",
            "estimated_cost_brl",
            "delta_vs_previous_window_pct", "avg_pdf_kb" },
  "timeseries": [ { "date", "label", "total", "done", "error" }, ... ],
  "top_applications": [...],    // do 3scale top_applications.json
  "schemas": { "<nome>": N },
  "status": { "done": N, "error": N },
  "clients": { "<azp>": N },
  "recent_jobs": [...],         // scan job:* (TTL 1h)
  "source": "redis-counters+3scale"
}
```

### `GET /api/stats/export?format=csv|json&month=YYYY-MM`
Download FinOps-friendly com breakdown por cliente × schema + custo
estimado. Disclaimer: estimativa baseada em volume, não custo real Azure.

## Gráfico de tráfego vs volume de extrações

O card principal de série temporal no dashboard se chama **"Tráfego de API"**,
não "Volume de extrações". A escolha é proposital e importante:

### Fonte primária: `fetch_3scale_usage_timeseries` (3scale Admin Stats API)

Endpoint `GET /stats/services/{sid}/usage.json` com `granularity=day`,
`metric_name=hits`, retorno de ~30 buckets diários por call.
Response shape real (descoberta em 2026-04-12, depois de um parser
errado na Fase 1 retornar 0 hits silenciosamente):

```json
{
  "metric": {"name": "Hits", "system_name": "hits"},
  "period": {"since": "2026-03-13T00:00:00Z", "until": "2026-04-12T23:59:59Z",
             "granularity": "day"},
  "total": 162,
  "values": [0, 0, 0, ..., 162, 0]
}
```

**Armadilha**: `values` é uma **lista plana de inteiros**, um por dia, em
ordem cronológica — NÃO `[timestamp, count]` como o SDK sugeriria. O
parser em `app/stats.py:fetch_3scale_usage_timeseries` reconstrói a data
a partir de `period.since + index * 1 day`. Regression test em
[`tests/test_stats.py:test_fetch_3scale_usage_parses_flat_int_list`](../../tests/test_stats.py).

### Por que hits ≠ docs processados (e o chart reflete isso)

Considerou-se alimentar o chart com os counters Redis
(`agg["timeseries"]`, semantic "docs processados com quebra done/error"),
mas essa fonte tem limitações operacionais:

1. **Vazio em dev/restart**: os counters são alimentados por
   `_increment_stats` no `_run_job` — ambiente sem tráfego real mostra
   gráfico em branco. Sintomas de MVP que na verdade são silêncio real.
2. **Histórico curto**: hour TTL = 48h, day TTL = 90d. Cost Management
   já tem histórico maior que isso em nível de bilhetagem.
3. **Sensível a purge**: um `redis-cli FLUSHDB` zera o dashboard
   inteiro. 3scale é fonte externa e sobrevive.

Hits do 3scale, por outro lado, contam **tudo que passa pelo APIcast**:
submits, polls (~6 por extração async), webhooks, CRUD de schemas. São
~7-8× o número de docs processados. Essa diferença é honesta **desde que
o chart se chame "Tráfego de API"**, não "Volume de extrações" —
prometer "volume" e entregar "hits inflados" seria enganoso.

### Política de fallback

Quando o 3scale não está configurado (`THREESCALE_ADMIN_URL=""`), o
frontend cai automaticamente no `timeseries` Redis e renderiza com a
semântica `done/error` antiga. Isso preserva o chart em ambientes
isolados (dev local sem acesso a SSO/APIcast, tests, etc).

Ordem de preferência implementada em
[`app/templates/statistics.html:renderTrafficChart`](../../app/templates/statistics.html):

```js
if (usage_timeseries.length > 0) {
  // 3scale hits — dataset único, label "Hits 3scale"
} else {
  // Redis fallback — stacked bar done/error
}
```

Ambas as dimensões continuam presentes no dashboard por outros widgets:
- **Done/error quantitativo** → KPI "Taxa de sucesso" + donut "Estado dos jobs"
- **Schemas** → donut "Schemas mais usados"
- **Clientes** → chart "Top clientes" + tabela "Rateio Azure"

### Trade-off consciente

O tráfego de API **não responde ao filtro de período** do dashboard
(preset `today`/`7d`/`custom`/etc). O endpoint 3scale `/usage.json` é
chamado sempre com `days=30` fixo. Justificativa: filtros de janela
curta (<7d) não fazem sentido pra monitoramento de capacidade; e
filtros longos (>30d) exigiriam múltiplas chamadas à API externa.
Filtros continuam aplicando nos KPIs, donuts, tabela de rateio e
tabela de recentes — só o chart principal é imutável por design.

---

## Estimativa de custo + integração Cost Management

Duas fontes, exibidas lado a lado no dashboard:

### 1. Custo estimado (sempre presente, fórmula estática)

Tabela em `PRICE_TABLE_BRL`:

```
tiss-medico:   R$ 0,055/doc
laudo-simples: R$ 0,038/doc
default:       R$ 0,050/doc
```

Base: preços médios Azure DI + TA4H + tokens LLM típicos. É uma
aproximação pedagógica para FinOps — valor útil pra trending,
ordenação e export, **não substitui** billing real.

### 2. Custo Azure real (Fase 2 — opcional, via feature flag)

Implementado em [`app/azure_cost.py`](../../app/azure_cost.py) via
chamada direta à Azure Cost Management REST API
(`management.azure.com/subscriptions/{id}/providers/Microsoft.CostManagement/query`,
API version `2025-03-01`). Executado via `httpx.AsyncClient` com token
ARM obtido por `DefaultAzureCredential` (seguindo ADR-003 —
async-safety). Escopo: os RGs configurados em
`AZURE_COST_RESOURCE_GROUPS` (default: `rg-pdfhealth-dev` +
`rg-pdfhealth-dev-foundry`).

**Attribution por cliente** aplicada em `app/stats.py`, não no
`azure_cost.py` — separation of concerns: o módulo Azure só "fala com
a API", o módulo stats combina com os counters Redis para distribuir o
custo proporcionalmente aos docs processados por cliente (azp) no mês
corrente. Rateio é **aproximação** documentada:

```
custo_cliente_X = custo_total_azure × (docs_cliente_X / total_docs_mes)
```

A aproximação é justificada porque (a) os resources Azure compartilhados
(DI, Vision, Foundry) não podem ter tags por cliente consumidor, (b) a
dimensão de custo que bate com volume de uso é "docs processados", e
(c) o alternativa (tag policy + cross-keyed counters) tem custo de
implementação alto com ganho marginal.

**Filtros respondem ao rateio**: quando o usuário seleciona `client=X`,
o KPI "Custo Azure real" mostra apenas a fatia rateada daquele cliente.
Sem filtro, mostra o total. A tabela de rateio sempre mostra todos os
clientes (não responde ao filtro individual) para comparação.

**Período**: Cost Management tem delay de 8-24h na ingestão. O KPI
sempre representa o **mês corrente** (não honra o preset de período).
Quando o usuário filtra `preset<7d` (hoje, 24h), adicionamos um aviso
âmbar no card: "mês corrente — Cost Management tem delay de até 24h".

**Cache**: `_swr_fetch` existente em `app/stats.py`, parametrizado com
TTLs mais longos — fresh = 6h (`AZURE_COST_CACHE_SECONDS`), stale = 12h
(`AZURE_COST_STALE_SECONDS`). Re-query mais frequente não agrega valor
porque a própria ingestão do Azure lag por horas.

**Circuit breaker**: 3 falhas consecutivas pausam a integração por 30
minutos. Dashboard degrada pra `real_cost_source="unavailable"` sem
quebrar o hot path.

**Feature flag**: `AZURE_COST_MANAGEMENT_ENABLED=false` por default.
Habilitada via env var no secret. Sem a flag o KPI fica oculto no
frontend e toda a lógica de attribution é pulada no backend.

**RBAC**: role built-in `Cost Management Reader`
(`72fafb9e-0641-4937-9268-a91bfd8191a3`) atribuída na Managed Identity
com scope na subscription via module Bicep
[`infra/azure/cost_mgmt_rbac.bicep`](../../infra/azure/cost_mgmt_rbac.bicep).
Operador precisa ter `User Access Administrator` ou `Owner` na
subscription pra aplicar.

### Fora do escopo (adiado explicitamente)

- **Coluna `real_cost_brl` no export CSV/JSON** — entra junto com
  ampliação futura do attribution
- **Tag-based attribution real** (tag policy Azure + resource per
  cliente) — alto custo, baixo valor marginal; só se FinOps pedir
- **Alertas de budget** quando `real > estimated × threshold` — Fase 3

## Gatilhos de revisão — quando escalar para Fase B ou C

Este ADR será revisitado quando **qualquer** um dos seguintes for
verdadeiro:

| Gatilho | Ação recomendada |
|---|---|
| p95 do `/api/stats` > **500ms** por 7 dias consecutivos | Fase B: worker precomputando snapshot em `stats:dashboard:snapshot:*` |
| **10+ clientes ativos** (Applications no 3scale) | Fase B: cross-keying + precompute |
| p95 > **2s** ou CPU do pod > 70% durante reload | Fase B imediata |
| **Datadog agent disponível** no cluster ocpdh | Fase C: ship metrics via DogStatsD, deletar dashboard in-app |
| Pedido de **alerting** (Slack/email quando cliente ultrapassa budget) | Fase C: Grafana/Datadog nativo |
| Necessidade de **retenção > 2 anos** ou comparativo YoY | Fase C: time-series database |
| **Tag-based attribution** (tag policy Azure + cross-keyed counters) | Ampliação da Fase 2 atual — já temos o total real + rateio proporcional; upgrade só se FinOps pedir precisão per-resource |

### Fase B (worker precompute) — escopo resumido

- CronJob OpenShift (ou task periódica no pod) chamando
  `build_dashboard_payload()` a cada 60-300s com presets pré-definidos
- Gravar em `stats:dashboard:snapshot:{preset}:{filter_hash}` no Redis
  compartilhado, TTL 10min
- Handler `/api/stats` vira: `GET snapshot` + fallback `compute-on-miss`
- Separa de fato OLTP de OLAP — o processo FastAPI só serve caches

### Fase C (externa: Datadog / Prometheus + Grafana) — escopo resumido

- Instrumentar `_increment_stats` adicionalmente como DogStatsD counters
  (`extraction.jobs.total`, tags `status`, `schema`, `azp`)
- Expor `/metrics` Prometheus via `opentelemetry-instrumentation-fastapi`
  já presente nas dependências
- Dashboard migra para Datadog nativo; `/estatisticas` da app é removido
- Custo: perde SSO unificado (usuário vai ao Datadog em vez do app)
- Benefício: retenção infinita, alerting built-in, zero acoplamento

## Alternativas consideradas e descartadas (hoje)

1. **Dashboard já em Datadog (Fase C imediata)** — descartado porque o
   cluster `ocpdh` não tem Datadog agent; só `ocppr` (prod corporativo) tem.
   Dev/hml ficariam sem visibilidade e o frontend OIDC unificado seria
   perdido.
2. **Worker separado desde o início (Fase B imediata)** — descartado como
   over-engineering prematuro. Com 3 clientes e 1 pod, o payload cache +
   pipeline Redis já entregam p99 < 10ms. O custo operacional de um worker
   não se justifica agora.
3. **Counters cross-keyed (`stats:day:DATE:azp:X:schema:Y`)** — descartado
   no MVP. Explosão combinatória em projetos com muitos schemas × clientes
   (~N×M chaves por dia). Aproximação proporcional no código é suficiente
   até o primeiro gatilho de Fase B.
4. **Cache distribuído (Redis como payload cache)** — descartado porque TTL
   de 15s + 1 pod hoje não justifica o overhead extra. Se subir para N
   réplicas com HPA, o payload cache vira Redis natural na Fase B.

## Testes

- **70 testes** no suite total, **20** específicos de `app.stats`, incluindo:
  - bulk fetch, single-pass, SWR (hit fresco/stale/miss)
  - filtros combinados (client + schema + status + granularidade)
  - cache de payload (fixture de reset em `_reset_stats_cache`)
  - fallback quando 3scale indisponível (retorna labels raw)
  - parsing de `applications.json` com cache hit de segunda chamada
- Cobertura de `app/stats.py`: ~76% (branches 3scale de rede não cobertas
  por serem opcionais e exercitadas apenas por mocks)

## Consequências

### Positivas
- **Latência trivial no hot path** (~1ms) — dashboard não é mais atrito
- **Zero acoplamento com infra nova** — roda com Redis + app existentes
- **SSO unificado** — usuário fica no mesmo domínio do app
- **Graceful degradation** — sem 3scale, dashboard continua funcional com
  counters Redis puros; sem Redis, health check sinaliza
- **Exportação FinOps** como artefato CSV/JSON imediato, sem integrações

### Negativas / dívida aceita
- **Cache in-process não escala horizontal** — HPA com N réplicas leva a
  N caches warm-up separados. Aceitável hoje porque só há 1 réplica.
- **Aproximação em filtros combinados** — cliente + schema usam ratio
  global; precisão perfeita exige cross-keying (Fase B)
- **Custo estimado é estático** — serve para ordenação e trend, não para
  billing. Cost Management real é Fase 2
- **Counters de hora têm TTL 48h** — granularidade horária só olha as
  últimas 48h. Suficiente para debugging de incident, insuficiente para
  análise histórica (olhar o bucket dia)

## Health endpoints e probes Kubernetes

Durante a investigação de latência do dashboard descobrimos que o
endpoint único `/health` misturava três contratos incompatíveis — e
que **sync I/O dentro de handlers `async def`** estava bloqueando o
event loop, degradando não só o dashboard mas qualquer request
concorrente. Este ADR registra a separação em três endpoints e a
auditoria que habilitou probes mais agressivos.

### Os três contratos

| Endpoint | Pergunta que responde | Consumidor | Comportamento |
| --- | --- | --- | --- |
| `/livez` | "O processo está vivo?" | Kubernetes livenessProbe | Zero I/O externo. Sempre 200 enquanto o event loop roda. Falha reinicia o pod. |
| `/readyz` | "Este pod pode receber tráfego?" | Kubernetes readinessProbe + LB | Verifica Redis (sempre crítico) + Storage (crítico em OCP). 200 ok / 503 not_ready. Falha remove do LB **sem reiniciar**. |
| `/health` | "Estado detalhado de cada dependência" | Frontend (status badge), monitoring, debug humano | Sempre 200 com `status ∈ {ok, degraded, down}`. Payload rico. |

### Por que três, não um

Colapsar tudo em `/health` forçava *trade-offs impossíveis*:

- Se `/health` falha quando Redis está down, **Kubernetes reinicia o
  pod** — mas reiniciar o pod não conserta o Redis. O resultado é
  crash loop inútil até o Redis voltar.
- Se `/health` é sempre 200 pra evitar o crash loop acima, o load
  balancer **nunca tira o pod da rotation** quando Redis cai, e o
  usuário recebe 500 na API transacional.
- Se `/health` fica atrás de cache longo pra performance, as probes
  K8s demoram a detectar falhas reais.

Os três endpoints com semânticas distintas resolvem todos os três
problemas simultaneamente. Isso está alinhado com a recomendação
oficial do Kubernetes ("separate liveness from readiness") e com SIG
Apps precedent.

### Classificação de criticidade por dependência

| Dependência | Liveness? | Readiness? | `/health` |
| --- | --- | --- | --- |
| Processo / event loop | **fatal** | crítico | sempre reportado |
| Redis (sidecar) | não | **crítico** | sempre reportado |
| Storage (ObjectBucketClaim S3) | não | **crítico em OCP**, opcional em dev | sempre reportado |
| 3scale Admin API | não | não | dashboard degrada graciosamente |
| Azure AI (Foundry/DI/TA4H) | não | não | circuit breaker + metrics (futuro) |

Justificativas:

- **Liveness nunca depende de rede externa** — é o princípio #1 de
  probes. Reiniciar o pod não conserta dependência externa.
- **Redis sempre crítico** — schema store, jobs state, auth sessions,
  stats counters. Sem Redis, nada funciona.
- **Storage crítico em OCP** — política do produto é "async como
  caminho padrão". Sem bucket, async extract quebra. Em dev local
  `STORAGE_REQUIRED_FOR_READINESS=false` (auto-detectado quando
  `BUCKET_HOST` não está setado) evita false-positives de readiness.
- **3scale opcional** — dashboard já degrada graciosamente quando
  3scale está fora; API transacional não depende dele.
- **Azure não é probado** — probe externo HTTP caro em cada check.
  Solução correta é circuit breaker + rate de erro observado, não
  synchronous probe. Registrado para fase futura.

### Toggle `STORAGE_REQUIRED_FOR_READINESS`

Três valores possíveis, com auto-detecção por ambiente:

| Valor | Efeito |
| --- | --- |
| `"true"` | Storage sempre crítico — readiness falha se bucket down |
| `"false"` | Storage sempre opcional — readiness passa mesmo com bucket down |
| *unset* (default) | Auto: crítico se `BUCKET_HOST` setado, opcional caso contrário |

Em `k8s/base/deployment.yaml` setamos explicitamente `"true"` para
garantir comportamento consistente em todos os ambientes OCP. Local
dev (sem `BUCKET_HOST`) cai no auto → `false`.

### Auditoria de sync I/O que habilitou os novos timeouts

> **Nota**: a regra geral "sync I/O em handler async é proibido" foi
> extraída deste ADR e codificada separadamente em
> [`ADR-003-async-safety-rules.md`](./ADR-003-async-safety-rules.md).
> Leia aquele documento antes de adicionar handlers novos ou mudar os
> timeouts dos probes.


O deployment antigo usava `timeoutSeconds=10, failureThreshold=5` nos
três probes (efetivamente 60s de tolerância) porque o event loop
bloqueava sob carga. A causa era sync I/O dentro de handlers `async`.
Antes de apertar os timeouts, auditei e corrigi:

| # | Local | Problema | Fix |
| --- | --- | --- | --- |
| 1 | `app/main.py` `/api/extract` | `run_pipeline()` sync (20-60s) chamado direto no handler async | Envolvido em `asyncio.to_thread` |
| 2 | `app/main.py` handlers `/api/schemas/*` | `list_schemas/get_schema/save_schema/delete_schema` sync Redis em handler async | Todos envolvidos em `asyncio.to_thread` |
| 3 | `app/auth.py` `_get_oidc_config` | `httpx.get()` sync com timeout=10s (cold start bloqueia 10s) | Timeouts reduzidos para 2s/3s + lock thread-safe + `warmup_oidc()` no startup |
| 4 | `app/auth.py` `_get_jwks` | Idem | Idem |
| 5 | `app/main.py` startup | `ensure_seed()` sync no lifespan hook | Envolvido em `asyncio.to_thread` |
| 6 | `app/storage.py` `storage_healthy` | boto3 sync com retry=3 (3-5s timeout em connection-refused) | Client dedicado com `connect_timeout=2`, `retries=1` + cache de 30s/10s |
| 7 | `app/jobs.py` `_run_job` pipeline | Já estava correto (OCR + TA4H + LLM em `asyncio.to_thread`) | nenhum |
| 8 | `app/providers/azure.py:441,459` | `time.sleep()` durante retry rate-limit | Ok — só roda dentro de `asyncio.to_thread` do caminho async |

Com essas correções, os probes podem ser agressivos sem falso-positivar:

| Probe | Antes | Depois |
| --- | --- | --- |
| `livenessProbe` | `/health`, timeout=10s, failureThreshold=5, period=60s | `/livez`, timeout=3s, failureThreshold=3, period=30s |
| `readinessProbe` | `/health`, timeout=10s, failureThreshold=5, period=15s | `/readyz`, timeout=5s, failureThreshold=3, period=10s |
| `startupProbe` | `/health`, timeout=10s, failureThreshold=20, period=5s | `/livez`, timeout=3s, failureThreshold=30, period=3s |

Tempo máximo antes de detectar falha: liveness **9s** (antes 50s),
readiness **15s** (antes 75s). Tempo máximo de startup tolerado: **90s**
(antes 100s).

### Testes

13 testes dedicados em `tests/test_health_probes.py` cobrem:

- `/livez` sempre 200 mesmo com Redis+storage falhando
- `/readyz` 200 quando tudo ok
- `/readyz` 503 quando Redis down
- `/readyz` 503 quando storage down *e* crítico
- `/readyz` 200 quando storage down *e* opcional
- `/readyz` 503 quando ambos críticos down
- Auto-detecção de criticidade via `BUCKET_HOST`
- `/health` reporta `ok` / `degraded` / `down` corretamente

## Referências de código

- Counters: [`app/jobs.py`](../../app/jobs.py) função `_increment_stats`
- Agregação: [`app/stats.py`](../../app/stats.py) funções
  `load_redis_counters_bulk`, `aggregate_range`, `aggregate_and_timeseries`,
  `load_timeseries_range`
- Caches: [`app/stats.py`](../../app/stats.py) `_swr_fetch`,
  `_payload_cache_*`, variáveis `STATS_*_CACHE_SECONDS`
- Rotas: [`app/main.py`](../../app/main.py) `/estatisticas`, `/api/stats`,
  `/api/stats/export`
- Frontend: [`app/templates/statistics.html`](../../app/templates/statistics.html)
- Plano original: [`docs/plans/ESTATISTICAS_DASHBOARD_PLAN.md`](../plans/ESTATISTICAS_DASHBOARD_PLAN.md)
- Testes: [`tests/test_stats.py`](../../tests/test_stats.py)
