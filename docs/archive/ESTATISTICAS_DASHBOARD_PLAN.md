# Plano — Item de Menu "Estatísticas" com integração 3scale + FinOps Azure

- **Status:** Aprovado, aguardando implementação em nova sessão Claude
- **Data:** 2026-04-11
- **Autor:** Arquitetura de TI — Orizon
- **Depende de:** Async Extraction ([docs/ASYNC_EXTRACTION_PLAN.md](../ASYNC_EXTRACTION_PLAN.md)) — jobs em Redis
- **Próximo passo:** Executar o handover prompt no final deste arquivo em uma nova sessão Claude
- **Referência operacional:** `docs/STATISTICS_DASHBOARD.md` *(a criar após implementação)*

> Este arquivo é o **plano de implementação aprovado**. A seção final contém o
> **handover prompt** que você deve copiar quando iniciar uma nova sessão
> Claude Code (ex.: depois de `/compact`) para retomar o trabalho com todo o
> contexto necessário.

## Contexto

A aplicação `pdf-health-data-extractor` atende múltiplos clientes (Applications no 3scale) que consomem a API REST via APIcast. Hoje não há visibilidade operacional dentro da própria aplicação sobre:

1. **Volume de uso por cliente** — quantas chamadas cada Application faz, quantos documentos cada cliente processou
2. **Distribuição de carga ao longo do tempo** — picos, vales, tendência de crescimento
3. **Custo operacional** — quanto cada cliente "consome" em recursos Azure AI (Document Intelligence, Vision, TA4H, AI Foundry)

Existem hoje dois lugares onde esses dados vivem parcialmente:

- **3scale Admin Portal** → gráficos de hits, mas: (a) exige login admin; (b) o gráfico "Top Applications" mostrou-se confuso por causa de time range default (validado na sessão); (c) mistura dados de vários Products; (d) zero correlação com custo Azure
- **Azure Portal → Cost Management** → custo real por resource group, mas: (a) RBAC específico; (b) sem breakdown por cliente consumidor

Produtos, líderes e FinOps precisam de **uma visão consolidada na própria aplicação**, acessível via OIDC (autenticação de negócio), com os dados pré-agregados e exportáveis pra relatórios.

**Outcome desejado**: novo item de menu "Estatísticas" que mostra KPIs + gráficos do consumo e produção (documentos processados), identificação do cliente que mais consome, e uma sugestão de custo baseada em métricas reais. Botão de exportação CSV/JSON pra o time FinOps.

---

## Fontes de Dados — Análise e Decisões

| Fonte | O que dá | Limitações | Decisão |
|---|---|---|---|
| **3scale Admin Stats API** | Hits agregados por Application / Service / tempo (granularidade day/hour). Account linking (quem é dono da App) | Sem breakdown por endpoint, response code, latência. Granularidade mínima `day`. Dados agregados por Apisonator (delay ~minutos) | **Usar** como fonte primária de "Top Applications" e "Volume por cliente" |
| **Redis (jobs async + counters novos)** | Estado individual de cada job (schema, status, latência real, pdf_size, timestamps). Acesso instantâneo | Hoje TTL=1h (dados sumem). Precisa de counters agregados persistentes | **Usar** como fonte de "Documentos processados", "Schemas populares", "Taxa sucesso/erro". Adicionar novos counters Redis sem TTL curto |
| **Azure Cost Management API** | Custo real por RG, por recurso, por dia. SKU breakdown | Exige RBAC `Cost Management Reader`. Dados com delay 8-24h. Sem tag-based tracking por cliente consumidor hoje | **Fase 2** — integrar opt-in após MVP validar valor |
| **Fórmula estática de custo** | Custo estimado ≈ docs × preço_por_operação (DI + TA4H + LLM tokens) | Aproximação — não inclui peaks de preço, SKU mudança | **MVP** — mostrar estimativa calculada client-side a partir do counter de jobs |

**Conclusão — usar 2 fontes no MVP, 3 no completo**:

- **3scale hits** (via Admin API existente) → widget "Top Applications" + "Hits over time"
- **Redis job counters** (novos, persistentes) → widgets "Documentos processados", "Taxa de sucesso", "Schemas populares"
- **Azure Cost Management** (fase 2) → substitui o valor estimado por custo real

---

## Arquitetura Alvo

```
Usuário autenticado (OIDC) acessa /estatisticas
  │
  ▼
┌──────────────────────────────────────────────────────────────────┐
│  FastAPI handler GET /estatisticas                               │
│   └─► render templates/statistics.html (Jinja + Chart.js via CDN)│
│                                                                   │
│  FastAPI handler GET /api/stats (JSON, consumido pelo fetch JS)  │
│   ├─► Fonte 1: 3scale Admin Stats API                            │
│   │     GET /stats/services/1579/top_applications.json           │
│   │     GET /stats/services/1579/usage.json (time series)        │
│   │                                                               │
│   ├─► Fonte 2: Redis counters agregados                          │
│   │     HGETALL stats:day:2026-04-11                             │
│   │     HGETALL stats:month:2026-04                              │
│   │                                                               │
│   └─► Fonte 3 (fase 2): Azure Cost Management API                │
│         POST /subscriptions/.../providers/Microsoft.CostManagement│
│              /query                                               │
│                                                                   │
│  FastAPI handler GET /api/stats/export?format=csv|json&period=..  │
│   └─► Gera export FinOps com breakdown por cliente + recurso     │
└──────────────────────────────────────────────────────────────────┘
                                │
                                ▼
                         ┌──────────────┐
                         │  Browser     │
                         │  (Chart.js)  │
                         └──────────────┘
```

---

## Layout Profissional do Dashboard

**Página `/estatisticas`** — usa o layout `base.html` (sidebar + header Orizon existentes).

Dividido em 5 linhas com CSS Grid responsivo, mantendo o design system atual:

### Linha 1 — KPIs (4 cards lado a lado)

```
┌────────────────────┐ ┌────────────────────┐ ┌────────────────────┐ ┌────────────────────┐
│ 📄 Documentos      │ │ ✓ Taxa de sucesso  │ │ 👥 Clientes ativos │ │ 💰 Custo estimado  │
│                    │ │                    │ │                    │ │    (mês corrente)  │
│    1,247           │ │    96.3%           │ │    3               │ │    R$ 62,35        │
│                    │ │                    │ │                    │ │                    │
│ ▲ +18% vs mês ant  │ │ ▼ -1.2%            │ │ (document-extractor│ │ Base: 1,247 docs × │
│                    │ │                    │ │  product-01, ...)  │ │ R$ 0,05/doc        │
└────────────────────┘ └────────────────────┘ └────────────────────┘ └────────────────────┘
```

Cada card usa `.card` existente do design system + classe nova `.kpi-card` com:
- Label (12px, `--text-secondary`)
- Valor grande (32px, `--orizon-blue`, font-weight 700)
- Delta mensal (12px, verde/vermelho via ícone Δ)

### Linha 2 — Time Series (gráfico largo)

```
┌─────────────────────────────────────────────────────────────────────────┐
│  Volume de extrações — últimos 30 dias             [Day] [Week] [Month] │
│  ╭─────────────────────────────────────────────────────────────────╮  │
│  │                                ▄▄                               │  │
│  │                          ▄▄  ▄▄██▄▄                             │  │
│  │                        ▄▄██▄▄██████▄▄   ▄▄                      │  │
│  │                  ▄▄  ▄▄████████████████▄██▄▄                    │  │
│  │  ▄▄▄▄  ▄▄  ▄▄▄▄████████████████████████████▄                    │  │
│  │  ▓▓▓▓▓▓▓▓▓▓▓▓▓▓████████████████████████████▓                    │  │
│  │  10  13  17  21  25  29   2   6  10  14   (dias do mês)         │  │
│  ╰─────────────────────────────────────────────────────────────────╯  │
│  Azul: sucesso  ·  Vermelho claro: erro                                │
└─────────────────────────────────────────────────────────────────────────┘
```

Chart.js **stacked bar** (sucesso + erro empilhados) ou **area chart**. Eixo X: últimos 30 dias. Toggle no canto direito troca granularity (`Day` / `Week` / `Month`). Carrega via `GET /api/stats?type=timeseries&period=day&days=30`.

### Linha 3 — Top Applications (bar chart horizontal + tabela)

```
┌────────────────────────────────────────┐ ┌────────────────────────────────┐
│ Top clientes — mês corrente            │ │ Detalhe                        │
│                                        │ │ ┌─────────────┬────────┬─────┐ │
│ document-extractor-api ▓▓▓▓▓▓▓▓ 758   │ │ │ Cliente     │ Hits   │ %   │ │
│ product-01             ▓▓▓ 312         │ │ ├─────────────┼────────┼─────┤ │
│ product-02             ▓ 177            │ │ │ doc-extr... │ 758    │ 61% │ │
│                                        │ │ │ product-01  │ 312    │ 25% │ │
│                                        │ │ │ product-02  │ 177    │ 14% │ │
│                                        │ │ └─────────────┴────────┴─────┘ │
└────────────────────────────────────────┘ └────────────────────────────────┘
```

Bar chart horizontal (Chart.js `indexAxis: 'y'`). Tabela ao lado repete os dados com % e coluna "account" (Orizon / product-01 / product-02). Fonte: `GET /stats/services/1579/top_applications.json?period=month&since=2026-04-01`.

### Linha 4 — Distribuição por Schema (donut chart) + Status (donut chart)

```
┌────────────────────────────┐ ┌────────────────────────────┐
│ Schemas mais usados         │ │ Estado dos jobs             │
│     ╭───╮                   │ │     ╭───╮                   │
│    ╱     ╲  tiss-medico    │ │    ╱     ╲  ✓ done 96.3%    │
│   │   83% │                 │ │   │   96% │                 │
│    ╲     ╱  laudo: 12%     │ │    ╲     ╱  ✗ error 3.7%    │
│     ╰───╯   outros: 5%      │ │     ╰───╯                   │
└────────────────────────────┘ └────────────────────────────┘
```

Dois donut charts lado a lado. Fonte: Redis counters agregados `stats:month:2026-04:schema:tiss-medico` e `stats:month:2026-04:status:done`.

### Linha 5 — Últimos jobs (tabela 20 rows)

```
┌──────────────────────────────────────────────────────────────────────────┐
│ Extrações recentes                                     [Ver todas →]     │
│ ┌──────────┬──────────────────┬──────────────┬────────┬────────┬──────┐ │
│ │ Job ID   │ Cliente          │ Schema       │ Status │ Duração│ Hora │ │
│ ├──────────┼──────────────────┼──────────────┼────────┼────────┼──────┤ │
│ │ j_a1b2c3 │ document-extract.│ tiss-medico  │ ✓ done │ 27s    │19:32 │ │
│ │ j_d4e5f6 │ product-01       │ laudo-simple │ ✓ done │ 18s    │19:28 │ │
│ │ j_7a8b9c │ product-02       │ tiss-medico  │ ✗ err  │ 15s    │19:24 │ │
│ └──────────┴──────────────────┴──────────────┴────────┴────────┴──────┘ │
└──────────────────────────────────────────────────────────────────────────┘
```

Fonte: Redis jobs vivos (`KEYS job:*` + `HGETALL`). Como o TTL atual é 1h, só aparece histórico recente — **não preciso mudar o TTL do job**, só uso os counters persistentes pros números agregados das linhas 1-4.

### Linha 0 (topo, actions)

```
                                                       [📥 Exportar CSV] [📥 Exportar JSON]
```

Dois botões no canto superior direito da página, que chamam `GET /api/stats/export?format=csv|json&month=2026-04` e disparam download.

---

## Counters Redis Agregados (persistentes, sem TTL curto)

Adicionar no `app/jobs.py` no ponto onde o job finaliza:

```python
# Em _run_job, após status=done ou status=error
def _increment_stats(state: JobState) -> None:
    day = datetime.now(timezone.utc).strftime('%Y-%m-%d')
    month = day[:7]
    r = _redis()
    pipe = r.pipeline()
    # Counters por dia (TTL 90 dias)
    pipe.hincrby(f"stats:day:{day}", f"status:{state.status}", 1)
    pipe.hincrby(f"stats:day:{day}", f"schema:{state.schema}", 1)
    pipe.hincrby(f"stats:day:{day}", f"azp:{state.azp}", 1)
    pipe.hincrby(f"stats:day:{day}", "total", 1)
    pipe.expire(f"stats:day:{day}", 90 * 86400)
    # Counters por mês (TTL 2 anos)
    pipe.hincrby(f"stats:month:{month}", f"status:{state.status}", 1)
    pipe.hincrby(f"stats:month:{month}", f"schema:{state.schema}", 1)
    pipe.hincrby(f"stats:month:{month}", f"azp:{state.azp}", 1)
    pipe.hincrby(f"stats:month:{month}", "total", 1)
    pipe.hincrbyfloat(f"stats:month:{month}", "sum_pdf_bytes", state.pdf_size)
    pipe.expire(f"stats:month:{month}", 730 * 86400)
    pipe.execute()
```

Chaves geradas (exemplo):
```
stats:day:2026-04-11 → HASH { total: 157, status:done: 151, status:error: 6, schema:tiss-medico: 130, schema:laudo-simples: 27, azp:document-extractor-api: 119, azp:02f8adac: 25, azp:c28c6656: 13 }
stats:month:2026-04  → HASH { total: 1247, ..., sum_pdf_bytes: 89402341 }
```

Consulta é O(1) via `HGETALL`. Retention 90 dias diário + 2 anos mensal.

---

## Vale a pena integrar Azure Cost Management?

### ✅ Sim, em Fase 2 (opt-in)

**Motivos a favor:**

1. **Relevância FinOps real** — número de "documentos processados" é útil mas não responde "quanto isso me custa". Custo real por cliente justifica política de pricing, negociação com parceiros, alocação de budget
2. **Dados acionáveis** — se `document-extractor-api` consome 60% dos hits mas custa 80% do recurso Azure (porque usa Foundry mais pesado), é um insight de negócio
3. **Stack já preparado** — Managed Identity no cluster já existe. Bastaria conceder `Cost Management Reader` no escopo dos 2 RGs (`rg-pdfhealth-dev` e `rg-pdfhealth-dev-foundry`)

**Motivos a esperar o MVP antes:**

1. **Delay de 8-24h** nos dados da Cost Management API — não serve pra visão "tempo real"
2. **Atribuição é o problema difícil** — hoje os recursos Azure não têm tag que diga "consumidor X vs Y". A alocação entre os 3 clientes teria que ser **proporcional aos hits** (o que é uma aproximação, não custo real per cliente)
3. **RBAC extra** — exige RBAC que nem o desenvolvedor sozinho provisiona. Fluxo de governança. Melhor ter o MVP funcionando primeiro pra justificar o esforço

### Estratégia recomendada — 2 fases

**Fase 1 (MVP):**
- Dashboard com 3scale + Redis counters
- Custo **estimado** via fórmula estática:
  ```
  custo_mensal_estimado = 
      total_docs × (preço_DI + preço_TA4H) +
      total_docs × tokens_médios × preço_LLM
  ```
- Com tabela de preços fixa (hardcoded) por schema
- Exportação FinOps com esses números + disclaimer "estimativa baseada em volume"

**Fase 2 (opcional, após MVP validado):**
- Conceder RBAC `Cost Management Reader` pra Managed Identity existente
- Adicionar chamada assíncrona ao `Microsoft.CostManagement/query` pra popular widget "Custo real (últimos 30 dias)"
- Alocação entre clientes: proporcional aos hits (documentado como aproximação)
- Export FinOps troca "estimativa" por "custo real agregado + alocação proporcional"

---

## Formato de Exportação FinOps (MVP)

Endpoint `GET /api/stats/export?format=csv&month=YYYY-MM` retorna:

### CSV

```csv
month,client_id,client_name,account,total_docs,schema,docs_by_schema,hits_3scale,estimated_cost_brl
2026-04,document-extractor-api,document-extractor-api,Orizon,758,tiss-medico,642,758,34.50
2026-04,document-extractor-api,document-extractor-api,Orizon,758,laudo-simples,116,758,4.22
2026-04,02f8adac,product-01,product-01,312,tiss-medico,298,312,13.45
2026-04,02f8adac,product-01,product-01,312,laudo-simples,14,312,0.51
2026-04,c28c6656,product-02,product-02,177,tiss-medico,177,177,8.05
,TOTAL,,,1247,,1247,1247,60.73
```

Colunas finais:
- `month` — período
- `client_id` — azp do cliente (client_id OIDC)
- `client_name` — nome da Application
- `account` — Account Orizon no 3scale
- `total_docs` — total geral de docs do cliente
- `schema` + `docs_by_schema` — breakdown por schema
- `hits_3scale` — hits no APIcast (inclui polls, NÃO só extracts)
- `estimated_cost_brl` — custo estimado (fórmula fixa)

### JSON

```json
{
  "period": "2026-04",
  "generated_at": "2026-04-11T19:45:00Z",
  "source": "3scale-admin-api + redis-counters",
  "disclaimer": "Custo é estimativa baseada em volume × preço unitário. Para custo real, integre com Azure Cost Management API (fase 2).",
  "totals": {
    "docs": 1247,
    "clients": 3,
    "estimated_cost_brl": 60.73
  },
  "clients": [
    {
      "client_id": "document-extractor-api",
      "account": "Orizon",
      "docs_total": 758,
      "hits_3scale": 758,
      "docs_by_schema": { "tiss-medico": 642, "laudo-simples": 116 },
      "estimated_cost_brl": 38.72
    },
    { "...": "..." }
  ]
}
```

### Na UI

Dois botões no topo da página `/estatisticas`:
```
[📥 Exportar CSV]  [📥 Exportar JSON]
```

Ambos disparam `window.location = '/api/stats/export?format=X&month=YYYY-MM'` e o browser baixa o arquivo. Seleção de mês via dropdown adjacente (`Mês corrente`, `Mês anterior`, `Últimos 3 meses`).

Em Fase 2, adicionar uma 3ª coluna `real_cost_brl` alimentada pelo Azure Cost Management, e um 4º campo `estimativa_vs_real_delta` pra auditoria.

---

## Arquivos a Criar/Modificar

### Novos

1. **`app/templates/statistics.html`** — ~300 linhas. Layout com 5 seções descritas acima, CSS no block `styles`, Chart.js carregado via CDN no block `scripts`
2. **`app/stats.py`** — novo módulo com:
   - `fetch_3scale_top_apps(service_id, month)` — consulta Admin API, cache 5min
   - `fetch_3scale_usage_timeseries(service_id, days)` — consulta Admin API, cache 5min
   - `load_redis_counters(period)` — lê `stats:{day|month}:*` via HGETALL
   - `estimate_cost_brl(docs_by_schema)` — fórmula estática com tabela de preços
   - `generate_export(month, format)` — gera CSV ou JSON conforme formato
3. **`tests/test_stats.py`** — testes do `app/stats.py` com fakeredis e mock do httpx pra 3scale

### Modificações

1. **`app/main.py`** — adicionar 3 rotas:
   - `GET /estatisticas` (HTML)
   - `GET /api/stats` (JSON para fetch do frontend)
   - `GET /api/stats/export` (download CSV/JSON)
2. **`app/templates/base.html`** — linha ~420 (após "Principal"/antes de "Sistema"): adicionar item de menu "Estatísticas" com ícone bar-chart
3. **`app/jobs.py`** — adicionar função `_increment_stats(state)` e chamar após persistência final do estado (done/error)
4. **`app/schema_store.py`** — nenhuma mudança necessária (Redis client é reutilizado)

### Reutilizações explícitas

| O quê | Onde está | Pra que |
|---|---|---|
| `_app_context()` helper | [app/main.py:41-139](app/main.py) | Injeta namespace, app_version, tech_badges — reusado no `templates.TemplateResponse` da nova rota |
| `require_web_auth(request)` | [app/auth.py:136-150](app/auth.py) | Protege `/estatisticas` com OIDC |
| `get_current_user(request)` | [app/auth.py:130-133](app/auth.py) | Injeta `user` no contexto do template pra mostrar quem está logado |
| `schema_store._get_client()` | [app/schema_store.py:48-53](app/schema_store.py) | Pool Redis reaproveitado pelos counters novos |
| Design system CSS (`.card`, `.btn`, `.btn-primary`, variáveis `--orizon-*`) | [app/templates/base.html](app/templates/base.html) | Estilo consistente, zero CSS novo de baseline |
| `httpx.AsyncClient` | já em [app/auth.py:189](app/auth.py) + [app/jobs.py](app/jobs.py) | Reutilizado pra chamar 3scale Admin API |
| Credenciais 3scale (URL + token) | [scripts/3scale/env.dev.sh](scripts/3scale/env.dev.sh) → secret OCP | Env vars `THREESCALE_ADMIN_URL` e `THREESCALE_TOKEN` injetadas no pod |
| `Chart.js` | CDN `https://cdn.jsdelivr.net/npm/chart.js@4` | Não precisa bundle local, já temos precedente de CDN no projeto ([docs/async-extraction.md](docs/async-extraction.md) lib mencionada) |

---

## Biblioteca de Gráficos — Escolha

**Decisão: Chart.js 4 via CDN**

- ~60KB gzip (Chart.js puro) vs Plotly (~3MB) vs ApexCharts (~300KB) vs D3 (precisa custom)
- API simples, docs excelentes, comunidade grande
- Nativo pra os 4 tipos usados (linha, barra horizontal, donut, stacked bar)
- CDN jsdelivr resolvido pela rede corporativa Orizon (validado em `/docs` do dev portal Swagger UI que também veio de CDN)

CSP: adicionar `script-src 'self' https://cdn.jsdelivr.net` no header da resposta HTML (ou ignorar se não há CSP estrito hoje no backend — a maioria das rotas web não seta CSP manualmente).

---

## Verificação End-to-End

### Testes unitários

```bash
venv/bin/python -m pytest tests/test_stats.py tests/test_jobs.py -v --cov=app.stats --cov=app.jobs
```

**Meta**: `app/stats.py` com ≥80% coverage. Novos testes em `test_stats.py`:
- `test_load_redis_counters_day_and_month`
- `test_estimate_cost_brl_with_known_fixture`
- `test_generate_export_csv_format`
- `test_generate_export_json_format`
- `test_fetch_3scale_top_apps_uses_cache` (mock `httpx.AsyncClient` com respx)
- `test_increment_stats_updates_all_counters` (em test_jobs.py)

### Teste manual (página web)

1. Login OIDC em http://localhost:8000/estatisticas (ou via 3scale dev portal depois)
2. Verificar renderização:
   - 4 KPI cards preenchidos
   - Time series com ~30 dias de dados
   - Top Apps com 3 Applications (Orizon domina)
   - Donut "Schemas mais usados" com tiss-medico > laudo-simples
   - Donut "Status" verde/vermelho
   - Tabela "Últimos jobs" com o histórico recente (último 1h de TTL)
3. Click em "Exportar CSV" → download inicia, CSV abre no Excel com colunas corretas
4. Click em "Exportar JSON" → download JSON legível

### Validação API isolada (dev)

```bash
TOKEN=$(curl -sS -X POST ... | jq -r .access_token)  # mesmo padrão da sessão
curl -sS "http://localhost:8000/api/stats" -b cookies.txt | jq '.'
# Esperado: { kpis, timeseries, top_apps, schemas, status, recent_jobs }

curl -sS "http://localhost:8000/api/stats/export?format=csv&month=2026-04" -b cookies.txt > /tmp/export.csv
wc -l /tmp/export.csv  # esperado: pelo menos 4 linhas (header + 3 clients)
```

### Populando dados pra testar

Pra ter dados pra mostrar sem esperar tráfego orgânico, reusar o `/tmp/traffic_gen.py` da sessão anterior pra disparar extrações + polls sintéticos. Com isso os counters Redis crescem e o dashboard popula.

---

## Fora do Escopo (próximas iterações)

- **Latência p50/p95/p99** — não disponível no 3scale; exigiria Prometheus/APIcast metrics ou coletar do próprio `JobState` (duração = updated_at - created_at)
- **Breakdown por endpoint** (`/api/extract` vs `/api/extract/async`) — idem, 3scale não expõe hits por mapping rule
- **Alertas/notificações** (Slack, e-mail) quando cliente ultrapassa budget — fase 3
- **Drill-down por cliente** (página dedicada `/estatisticas/cliente/{azp}`) — nice-to-have, não crítico no MVP
- **Real-time updates** (WebSocket / SSE) — polling 30s é suficiente
- **Comparação mensal (YoY)** — agregação histórica precisa retenção longa (>6 meses) que precisa estratégia separada de archive
- **Integração com Datadog** (quando o cluster ocpdh tiver agent) — dashboards idealmente vivem no Datadog pra prd, mas dev fica na app

---

## Handover Prompt — execute ANTES de compactar a sessão

> Copie o bloco abaixo e cole em uma nova sessão Claude Code quando quiser retomar o trabalho. O prompt carrega todo o contexto que eu teria perdido com `/compact`.

```markdown
Estou retomando o trabalho no projeto pdf-health-data-extractor (antigo
bedrock-data-extractor — rename em andamento na sessão anterior; pasta
local pode ainda estar como bedrock-data-extractor até rodar
`mv bedrock-data-extractor pdf-health-data-extractor`).

# Contexto do estado atual

## Infraestrutura
- **OpenShift cluster ocpdh, namespace lab-arquitetura**: roda o deployment
  `extract-documents` (1 replica), secret `extract-documents` (arquivo .env
  inteiro), ObjectBucketClaim `extract-documents-pdfs` (Ceph RGW para PDFs
  assíncronos), sidecar Redis (PVC).
- **Imagem atual**: `quay-corp.orizon.com.br/ocpdh_lab-arquitetura/extract-documents:v5-async-hybrid`
  (Mac ARM build via `podman build --platform=linux/amd64`, pushed pelo
  `scripts/openshift/build-push.sh`).
- **Azure (sandbox)**: resources em `rg-pdfhealth-dev` (Brazil South) +
  `rg-pdfhealth-dev-foundry` (East US 2). Recursos: Document Intelligence,
  Vision, Language (TA4H), Key Vault (pré-provisionado, não consumido pela
  app ainda), Storage, Log Analytics, Application Insights, Foundry com 5
  deployments GlobalStandard (gpt-4-1, gpt-5, gpt-5-mini, mistral-large-3,
  mistral-medium-2505). **Não há ACR nem Container Apps Environment** —
  removidos na sessão anterior porque a app roda no OpenShift.
- **3scale** (dev, tenant lab-arquitetura-dev): Product `pdf_extractor`
  (service_id=1579) com 3 Applications ativas:
  - `document-extractor-api` (internal id=3963, account=Orizon 394,
    client_secret=8uRVkDHWX0DrWZFxzDtJ1Qp47kFCYfb6)
  - `product-01` (id=3953, client_id hex=02f8adac)
  - `product-02` (id=3958, client_id hex=c28c6656)
  - Todas no plano "Basic" (id=3424). Métrica única: hits (id=7314).
- **Policies no 3scale Product**: cors (allow_origin=dev portal),
  upstream_connection (read_timeout=120s), rate_limit (conn=2, fila),
  content_caching, apicast — na ordem.
- **Dev Portal**: customizado com Liquid templates (layouts/pages/partials
  em threescale/devportal/templates), ActiveDoc OpenAPI 3 publicado com
  endpoints async, guia com seção de extração assíncrona (polling + webhook
  HMAC). Users `john/123456` suspenso.
- **Datadog**: instrumentação pronta apenas no overlay prd
  (k8s/overlays/prd/kustomization.yaml) — labels admission.datadoghq.com,
  env vars DD_SITE/DD_SERVICE/DD_ENV/DD_VERSION via fieldRef, secretRef
  datadog-creds. Dev e hml NÃO têm Datadog porque o cluster ocpdh não tem
  DD agent — só ocppr tem a stack corporativa.

## Aplicação
- FastAPI + Python 3.12, extract sync legacy + async hybrid (polling +
  webhook HMAC-SHA256 opt-in).
- Endpoints: `POST /api/extract` (sync, legacy), `POST /api/extract/async`,
  `GET /api/extract/jobs/{job_id}`, `GET /api/schemas` (CRUD), `/health`,
  `/sobre` (about com diagrama SVG arquitetural).
- Autenticação: OIDC via RHSSO (realm lab-arquitetura), BFF com session
  cookie pra UI e Bearer JWT pra API. `require_web_auth` e `require_api_auth`
  em `app/auth.py`.
- Pipeline assíncrono em `app/jobs.py` com semáforo local (max 2), bucket
  ODF pra PDFs, Redis pra job state (TTL 1h), callback HMAC com 3 retries.
- 40 testes pytest, ~74% coverage. fakeredis + moto[s3] pras integrações.

# Tarefa atual

Implementar **item de menu "Estatísticas"** na aplicação conforme o plano
completo em `docs/plans/ESTATISTICAS_DASHBOARD_PLAN.md` (ou no path que
você encontrar — pode estar em `~/.claude/plans/` se não foi copiado
pro repo ainda).

O plano cobre:

1. **Nova rota `/estatisticas`** + template `statistics.html` com 5 seções:
   KPIs, time series, top applications, donuts (schema/status), recent jobs,
   botões de exportação FinOps.
2. **Novo módulo `app/stats.py`** com funções para consultar 3scale Admin
   Stats API (reusando httpx.AsyncClient), ler counters Redis agregados,
   gerar estimativa de custo e exportar CSV/JSON.
3. **Novos counters Redis** (`stats:day:YYYY-MM-DD` e `stats:month:YYYY-MM`
   via HASH, com hincrby no fim de cada `_run_job` em `app/jobs.py`).
   Retention 90 dias daily, 2 anos monthly.
4. **Item de menu no `base.html`** após "Schemas", antes de "Sistema".
5. **Biblioteca Chart.js via CDN** (cdn.jsdelivr.net/npm/chart.js@4),
   carregada no `{% block scripts %}` de `statistics.html`.
6. **Custo estimado** por fórmula fixa no MVP; integração real com Azure
   Cost Management API fica pra Fase 2 (documentado no plano).
7. **Export FinOps** CSV+JSON por mês, via `GET /api/stats/export?format=...`

Referências de arquivos críticos:
- `app/main.py` — adicionar 3 rotas novas
- `app/jobs.py:_run_job` — adicionar chamada a `_increment_stats(state)`
- `app/schema_store.py:_get_client` — reusar pro Redis counters
- `app/auth.py:require_web_auth` — proteção da rota /estatisticas
- `app/templates/base.html` — linhas ~416-428 do sidebar-nav
- `app/templates/about.html` — padrão de page (CSS no block styles, JS no
  block scripts)
- `scripts/3scale/env.dev.sh` — credenciais do 3scale Admin API
- Tests: criar `tests/test_stats.py` reusando fixtures de
  `tests/conftest.py` (fakeredis, moto, async client)

# Para começar

1. Leia o plano completo em `docs/plans/ESTATISTICAS_DASHBOARD_PLAN.md`
   (ou `~/.claude/plans/goofy-humming-sunrise.md` se ainda não
   foi versionado no repo)
2. Confira que o venv funciona: `venv/bin/python -m pytest tests/ -q`
   (esperado: 40 passed)
3. Confirma que o ambiente OpenShift está acessível: `oc whoami` deve
   retornar `fjunqueira`. Se não, `oc login --token=...` (obter token no
   console do ocpdh).
4. Confirma que o 3scale Admin API responde:
   `source scripts/3scale/env.dev.sh && curl -sS -G "${THREESCALE_ADMIN_URL%/}/stats/services/1579/top_applications.json" --data-urlencode "access_token=${THREESCALE_TOKEN}" --data-urlencode "metric_name=hits" --data-urlencode "period=month" --data-urlencode "since=$(date -u +%Y-%m-01)" | python3 -m json.tool`
5. Implemente seguindo a ordem do plano (counters → stats.py → rota/template → testes → export → validação end-to-end)

Quando terminar, atualiza o README.md mencionando a nova página e roda
`pytest --cov=app.stats` pra validar ≥80% coverage no módulo novo.
```

---

## Verificação final antes de executar este plano

- [ ] Validar que o counter novo em `app/jobs.py` não quebra os 40 testes existentes
- [ ] Confirmar com o squad de arquitetura que o dashboard não deve ser movido pra Datadog em vez de viver na app
- [ ] Verificar se o time de plataforma autoriza que o pod faça chamadas ao 3scale Admin API (egress policy)
- [ ] Decidir se a tabela de preços brasileira vai viver hardcoded em `app/stats.py` ou em um ConfigMap separado (pra atualizar preço sem rebuild)
