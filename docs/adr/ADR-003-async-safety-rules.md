# ADR-003: Async-safety rules — sync I/O proibido em handlers async

| Campo          | Valor                                                                     |
| -------------- | ------------------------------------------------------------------------- |
| **Status**     | Accepted                                                                  |
| **Data**       | 2026-04-11                                                                |
| **Contexto**   | `pdf-health-data-extractor` · regra transversal de concorrência          |
| **Autores**    | Arquitetura de TI — Orizon                                                |
| **Referências**| [ADR-002](./ADR-002-statistics-dashboard.md) · [async-extraction](../async-extraction.md) |
| **Supersedes** | —                                                                         |

## Contexto

A aplicação é FastAPI com uvicorn de **um worker único** atendendo
múltiplas request paths concorrentemente sob um único `asyncio` event
loop. Esse modelo é extremamente rápido para I/O async puro, mas tem
um modo de falha **invisível e catastrófico**: qualquer chamada sync
bloqueante dentro de um handler `async def` trava o loop inteiro, e
*toda* request concorrente — incluindo probes Kubernetes, status
badges do frontend, e outros handlers — enfileira atrás da operação
bloqueante. Sob carga, tudo parece lento; sob carga e uma dep externa
lenta, probes falsamente falham e pods são reiniciados.

Este ADR existe porque já sofremos esse incidente. Em 2026-04-11
descobrimos via Playwright benchmark que o dashboard `/estatisticas`
levava 2-8 segundos pra carregar no browser, mesmo com o backend
respondendo em <5ms via `curl` isolado. A causa era `storage_healthy()`
(boto3 sync) dentro do handler `async def health_check()`. Com o
endpoint S3 inacessível (dev local sem MinIO), boto3 travava ~3s no
timeout TCP ×3 retries, bloqueando o event loop e enfileirando
qualquer request seguinte — Chart.js, `/api/stats`, a própria página
HTML, tudo.

A investigação revelou que **7 pontos no código** tinham o mesmo
anti-pattern. Todos foram corrigidos. Este documento codifica a regra
pra não acontecer de novo.

## Decisão

**Regra central:**

> Handlers FastAPI `async def` nunca chamam sync I/O diretamente. Toda
> dependência externa (Redis, S3/boto3, HTTP clients, operações de
> crypto pesadas) é envolvida em `asyncio.to_thread(fn, *args)`.

A regra se aplica ao corpo de *qualquer* função invocada direta ou
indiretamente a partir de um handler `async def`. "Direta" é o caso
óbvio. "Indireta" é o caso traiçoeiro: um helper sync puro, chamado
de dentro de um handler async, também bloqueia — só é "async-safe"
se roda em thread.

## Modelo mental

Pense no event loop como uma thread única que você compartilha com
todos os outros handlers + probes + healthchecks do pod:

```text
Event Loop (1 thread, ~30μs por task switch)
  │
  ├─ /livez         (awaits nothing, 0.5ms)
  ├─ /api/stats     (awaits Redis pipeline via to_thread, yields)
  ├─ /api/extract   (awaits run_pipeline via to_thread, yields)
  ├─ /api/jobs/X    (awaits redis get via to_thread, yields)
  └─ /readyz        (awaits gather(redis, boto3) via to_thread, yields)

                ↕  Thread pool executor (asyncio default: min(32, cpu+4))
                │
      ┌─────────┴─────────┬──────────┬───────────┐
      ▼                   ▼          ▼           ▼
   redis-py         boto3 S3     OCR/TA4H    httpx sync
   (sync)           (sync)       (CPU+I/O)   (sync)
```

**Regra geométrica:** se a operação **não yielda o loop** em menos de
~5ms, ela precisa rodar numa thread. O critério não é "sync ou async"
— é "bloqueia ou yielda". Um `time.sleep(0)` bloqueia; um
`asyncio.sleep(0.1)` yielda.

## Padrões permitidos e proibidos

### ✅ Permitido: async puro (network I/O via httpx.AsyncClient)

```python
@app.post("/auth/callback")
async def auth_callback(request: Request):
    async with httpx.AsyncClient() as client:
        resp = await client.post(token_url, data=token_data)
    return resp.json()
```

Já é async em todo o caminho. Zero trabalho adicional.

### ✅ Permitido: sync envolvido em to_thread

```python
from app.schema_store import get_schema
import asyncio

@app.get("/api/schemas/{name}")
async def api_get_schema(request: Request, name: str):
    schema = await asyncio.to_thread(get_schema, name)
    if schema is None:
        raise HTTPException(404, "schema não encontrado")
    return schema.to_api_dict()
```

`get_schema` é sync (redis-py). `asyncio.to_thread` joga pra thread
pool, libera o loop, espera o resultado de volta.

### ✅ Permitido: múltiplas deps em paralelo via gather

```python
@app.get("/readyz")
async def readyz():
    redis_task = asyncio.to_thread(redis_healthy)
    storage_task = asyncio.to_thread(storage.storage_healthy)
    (connected, count), bucket_ok = await asyncio.gather(redis_task, storage_task)
    ...
```

Duas threads em paralelo (`gather`), loop livre, latência do `readyz`
= max(redis, storage), não soma.

### ✅ Permitido: sync em código sync (fora de handlers async)

```python
# app/jobs.py — _run_job já roda inteiro dentro de asyncio.to_thread
def _save_state(state: JobState) -> None:
    client = _redis()
    client.hset(_job_key(state.job_id), mapping=state_dict)
    client.expire(_job_key(state.job_id), JOB_TTL_SECONDS)
```

Este código é sync puro e é chamado via `await asyncio.to_thread(_save_state, state)`
no `_run_job`. Dentro da thread, sync é ok porque a thread é dedicada
à tarefa.

### ❌ Proibido: sync I/O em handler async

```python
# ERRADO — trava o event loop
@app.get("/api/schemas")
async def api_list_schemas(request: Request):
    schemas = list_schemas()  # sync Redis call
    return [s.to_dict() for s in schemas]
```

Aparenta funcionar porque `list_schemas()` retorna em 1ms. Mas sob
carga (ou quando Redis está lento), o loop trava por aquele tempo
inteiro ×N requests concorrentes.

### ❌ Proibido: httpx.Client (sync) em handler async

```python
# ERRADO — é a versão sync do httpx
@app.post("/something")
async def something():
    resp = httpx.get("https://api.example.com")  # bloqueia
    return resp.json()
```

Use `httpx.AsyncClient` (async nativo) ou `asyncio.to_thread(httpx.get, url)`.
Preferência: AsyncClient, porque integra ao loop naturalmente.

### ❌ Proibido: time.sleep dentro de handler async

```python
# ERRADO
@app.post("/retry-demo")
async def retry_demo():
    for attempt in range(3):
        try:
            return await do_thing()
        except Exception:
            time.sleep(2 ** attempt)  # trava loop
```

Use `await asyncio.sleep(2 ** attempt)`.

### ❌ Proibido: sync helper invocado indiretamente

```python
# app/helpers.py
def validate_and_enrich(payload: dict) -> dict:
    # Faz httpx.get() sync lá no fundo
    meta = httpx.get(META_URL).json()
    return {**payload, **meta}

# app/main.py
@app.post("/enrich")
async def enrich(body: dict):
    return validate_and_enrich(body)  # ERRADO, sync I/O indireto
```

Duas correções válidas: envolver no caller (`await asyncio.to_thread(validate_and_enrich, body)`)
ou reescrever `validate_and_enrich` como `async def` com
`httpx.AsyncClient`.

## Dependências externas e seu tratamento atual

Tabela de verdade atualizada para cada dep externa usada no app:

| Dependência | Lib | Natureza | Uso correto em handler async |
|---|---|---|---|
| Redis | `redis-py` | sync | `await asyncio.to_thread(fn, *args)` |
| S3 / Ceph RGW | `boto3` | sync | `await asyncio.to_thread(fn, *args)` |
| HTTP client → 3scale Admin | `httpx.AsyncClient` | async | `await client.get(...)` direto |
| HTTP client → OIDC discovery/JWKS | `httpx.Client` (sync) | sync | **`asyncio.to_thread` ou warmup no startup** |
| OCR (Document Intelligence) | SDK Azure sync | sync | via `run_pipeline` → `asyncio.to_thread` |
| TA4H (Text Analytics) | SDK Azure sync | sync | idem |
| LLM (Azure OpenAI via SDK) | SDK Azure sync + `time.sleep` retry | sync | idem |
| JWT validate (authlib + crypto) | Pure Python/C | CPU-bound (~2-5ms) | aceitável inline (limite justifica) |
| Jinja2 template render | Pure Python | CPU-bound (~1-5ms) | aceitável inline |
| JSON serialize (FastAPI) | C | CPU-bound (<1ms) | aceitável inline |

Regra de bolso para CPU-bound: operações abaixo de ~5ms podem rodar
inline; acima disso, thread. JWT validate fica no limite: funciona
hoje mas é candidato a `to_thread` se medirmos impacto.

## Auditoria — como detectar violações

Grep patterns que devem voltar **zero resultados** (ou apenas resultados
dentro de `asyncio.to_thread`, `def` sync puro, ou comentários):

```bash
# 1. Sync httpx.get/post/put em código chamado de handler async
grep -nE 'httpx\.(get|post|put|delete|request)\(' app/
#    → esperado: ocorrências apenas em app/jobs.py, app/extraction.py
#      (rodam via to_thread do _run_job) ou em app/auth.py dentro
#      do path de warmup/lazy (documentado).

# 2. time.sleep em handlers async
grep -nE 'time\.sleep\(' app/
#    → esperado: apenas app/providers/azure.py (roda dentro
#      de run_pipeline → asyncio.to_thread).

# 3. Sync Redis/boto3 calls invocadas diretamente de handlers async
grep -nE 'async def.*:' app/main.py -A 20 | grep -nE 'list_schemas\(|get_schema\(|save_schema\(|delete_schema\(|put_object\(|get_object\(|hgetall\(|hset\('
#    → esperado: zero (tudo envolvido em await asyncio.to_thread).

# 4. requests library (sync alternative a httpx)
grep -rn '^import requests\|^from requests' app/
#    → esperado: zero. requests é sync-only.
```

Esses greps devem rodar em code review. Dois deles (1 e 4) são
candidatos a hook de pre-commit se crescermos.

### Execução da auditoria em 2026-04-11

Baseline que motivou este ADR, pra referência futura:

| # | Arquivo:linha | Tipo | Severidade | Fix aplicado |
|---|---|---|---|---|
| 1 | `app/main.py:372` | `run_pipeline()` sync (20-60s) no handler `/api/extract` | CRÍTICO | `asyncio.to_thread` |
| 2 | `app/main.py:507+` | Sync `list_schemas/get_schema/save_schema/delete_schema` em 5 handlers CRUD | Médio | `asyncio.to_thread` em todos |
| 3 | `app/auth.py:57` | `httpx.get()` sync OIDC config, timeout=10s | CRÍTICO cold start | Timeouts 2s/3s + lock + `warmup_oidc()` no startup |
| 4 | `app/auth.py:67` | `httpx.get()` sync JWKS, timeout=10s + refresh no lazy path | CRÍTICO cold start | Idem |
| 5 | `app/main.py:145` | `ensure_seed()` sync no startup hook | Baixo | `asyncio.to_thread` |
| 6 | `app/storage.py:128` | boto3 `list_objects_v2` em health check com retry=3 | **CRÍTICO** — 3-5s bloqueando loop | Client dedicado (connect=2s, retries=1) + cache 30s ok / 10s fail |
| 7 | `app/jobs.py:*` | Já correto (todo pipeline via `asyncio.to_thread` e `asyncio.sleep`) | — | nenhum |

Fora de escopo (não-issues):

- `app/providers/azure.py:441,459` `time.sleep()` em retry rate-limit —
  só roda dentro de `run_pipeline`, que já está em `asyncio.to_thread`.
  Seguro.
- `_validate_jwt` CPU-bound crypto — ~2-5ms, dentro do limite aceitável
  inline. Candidato a `to_thread` se futuramente medirmos tail latency
  sob carga.

## Exceções justificadas

Alguns casos quebram a regra por razões explícitas. Todos documentados
no código com comentário justificando.

### 1. Warmup no startup

`app/main.py:startup` chama `warmup_oidc()` e `ensure_seed()` via
`asyncio.to_thread` — mas *bloqueia* o startup do app até retornar.
Isso é intencional: queremos o cache OIDC quente antes do primeiro
request, e o schema seed antes do primeiro `GET /`. Se o startup
demora +2s é aceitável (roda uma vez no pod lifecycle).

### 2. `_increment_stats` no `_run_job`

`app/jobs.py:_run_job` chama `_increment_stats(state)` via
`asyncio.to_thread` no final (pós done/error). Pode parecer
"computação analítica no caminho transacional", mas:
- O cliente já recebeu o resultado (callback enviado)
- O custo é 1 pipeline Redis (~1ms)
- Perder stats de 1 job não afeta nenhum outro fluxo

A regra "OLTP / OLAP separados" (ADR-002) é preservada porque o
processamento OLAP real (agregação, cache, 3scale) está no handler
`/api/stats`, não aqui.

### 3. `_get_api_user` em `/api/extract`

`require_api_auth(request)` dentro de `_get_api_user` chama
`_validate_jwt` que **pode** triggar `_refresh_jwks()` (sync httpx)
durante key rotation do Keycloak. Raro (rotação é operação manual
rara) e o warmup inicial cobre o caminho quente. Aceito como débito
documentado; fix é trivial (envolver o validate num `to_thread`) mas
não urgente.

## Gatilhos de revisão

Este ADR é revisitado quando:

- **Pedimos HPA com 2+ réplicas** — o cache in-process (OIDC, payload,
  storage_healthy) vira inconsistente entre pods. Não é razão pra
  mudar a regra async-safety, mas muda a estratégia de cache.
- **Migramos para FastAPI lifespan handlers** (`@asynccontextmanager`).
  O `@app.on_event("startup")` já está deprecado. Quando migrarmos,
  o warmup vira `async` natural sem perder semântica.
- **Adotamos uvloop** — já é possível hoje (`pip install uvloop` +
  `uvicorn --loop uvloop`). Melhora throughput ~2×. Não muda a regra
  (uvloop também é single-thread), só a constante.
- **Precisamos de CPU-bound sustentado** (ex: ML model inference
  local) — aí vale considerar `ProcessPoolExecutor` em vez de threads,
  porque o GIL vira gargalo. Thread pool atual serve I/O bound; CPU
  bound precisa processo separado ou migração pra framework diferente.
- **Surgir lib assíncrona madura para boto3** (ex: aiobotocore em
  estado estável) — podemos eliminar metade dos `to_thread`s. Hoje
  aiobotocore tem gaps de feature (streaming, alguns managers), então
  ficamos com boto3 + thread.

## Impacto em code review

Checklist obrigatória pra PR que adiciona ou muda handlers:

- [ ] O handler é `async def`? Se sim: toda chamada sync foi envolvida
      em `asyncio.to_thread` ou já é async nativa?
- [ ] Alguma dep nova (boto3, httpx, redis, lib externa) entrou no
      handler? Verificar se é sync ou async.
- [ ] Alguma chamada de helper sync foi adicionada? O helper tem deps
      externas escondidas?
- [ ] Rodar os greps da seção "Auditoria" — o diff não introduz novos
      matches?

Para PRs de infra (probes, deployment, timeouts), também:

- [ ] Os timeouts do probe são compatíveis com o pior caso documentado
      aqui? Especificamente, `livenessProbe.timeoutSeconds × failureThreshold`
      deve ser maior que o maior sync I/O esperado no caminho crítico.

## Ferramental futuro (opcional)

- **`pytest-asyncio` + carga sintética** — test determinístico que
  dispara N requests simultâneos e verifica p95 do `/livez`. Falha se
  algum handler regrediu pra sync bloqueante.
- **Sentry / Datadog profiling** — captura stack trace de tasks que
  bloqueiam o loop por >100ms. Detecta o problema *em produção* antes
  do probe falhar.
- **Hook `asyncio.get_event_loop().slow_callback_duration = 0.1`** —
  emite warning no log quando uma callback bloqueia >100ms. Barato,
  imediato, alta sinal-ruído. Candidato a habilitar em hml.

## Referências

- ADR-002 — Dashboard de estatísticas, contém a auditoria histórica e
  os 7 fixes aplicados em 2026-04-11
- `docs/async-extraction.md` — pipeline assíncrono (primeiro lugar
  onde o padrão `asyncio.to_thread` foi aplicado no repo)
- FastAPI docs — [async/await](https://fastapi.tiangolo.com/async/)
  (explica por que "async def" não é sempre a resposta certa)
- `asyncio` docs — [to_thread()](https://docs.python.org/3/library/asyncio-task.html#asyncio.to_thread)

## Código canônico de referência

Exemplo prático que combina todos os padrões, do próprio repo:

```python
# app/main.py — handler /readyz
@app.get("/readyz")
async def readyz():
    # Duas deps externas (Redis + boto3) em paralelo, ambas via thread,
    # coletadas com gather. Padrão canônico.
    connected_task = asyncio.to_thread(redis_healthy)
    bucket_task = asyncio.to_thread(storage.storage_healthy)
    (connected, count), bucket_ok = await asyncio.gather(
        connected_task, bucket_task
    )
    ...
```

```python
# app/main.py — handler /api/extract (legacy sync endpoint)
@app.post("/api/extract")
async def extract_data(request: Request, file: UploadFile = File(...), schema: str = Form(...)):
    file_content = await file.read()  # await nativo de UploadFile
    # run_pipeline é sync (OCR + TA4H + LLM + time.sleep de retry).
    # Envolvido em to_thread para não bloquear o loop que atende
    # /livez, /api/stats etc durante os 20-60s de processamento.
    extracted_data = await asyncio.to_thread(run_pipeline, file_content, schema)
    return JSONResponse(content={"success": True, "data": extracted_data})
```

```python
# app/jobs.py — _run_job worker
async def _run_job(job_id: str) -> None:
    sem = _get_semaphore()
    async with sem:
        state = await asyncio.to_thread(_load_state, job_id)
        # ... tudo envolvido em to_thread, inclusive o pipeline pesado
        result = await asyncio.to_thread(extraction.run_pipeline, pdf_bytes, schema, progress_cb)
        await asyncio.to_thread(_save_state, state)
```

Qualquer handler novo deve seguir esse estilo. Se parecer excessivo,
relembre o incidente de 2026-04-11: 4 caracteres (`def `) de diferença
entre um `/estatisticas` que carrega em 33ms e um que carrega em 8s.
