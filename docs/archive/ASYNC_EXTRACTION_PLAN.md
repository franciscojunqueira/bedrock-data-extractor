# Plano: Extração Assíncrona Híbrida (Polling + Webhook) — pdf-extractor

| Campo                      | Valor                                                                 |
| -------------------------- | --------------------------------------------------------------------- |
| **Status**                 | Implementado (aguardando build `v5-async-hybrid` e rollout)           |
| **Data**                   | 2026-04-11                                                            |
| **Autor**                  | Arquitetura de TI — Orizon                                            |
| **Referência operacional** | [docs/async-extraction.md](async-extraction.md)                       |
| **Tickets relacionados**   | Mitigação do timeout de 30s do Route HAProxy do OpenShift             |

> Este arquivo documenta o **plano de implementação** que foi executado nesta entrega. Para a **referência operacional** da API assíncrona (endpoints, exemplos, troubleshooting), veja [docs/async-extraction.md](async-extraction.md). Este plano permanece aqui como histórico da decisão arquitetural e escopo entregue.

## Context

Sessão anterior de teste analítico gerou 17 requests via 3scale contra `POST /api/extract`, resultando em **67% de erros 504** (8/12 extracts). A cadeia de causa raiz:

1. **Pipeline síncrono** — [app/providers/azure.py:155-432](app/providers/azure.py) roda Document Intelligence + Text Analytics for Health + cascata LLM Foundry em chamadas bloqueantes; latência total 20-60s
2. **Route HAProxy do OpenShift** — os Routes gerenciados pelo Zync do 3scale (namespace `3scale-corp`, objetos `zync-3scale-api-ftzjv` e `zync-3scale-api-lfcv7`) não têm `haproxy.router.openshift.io/timeout` configurado e usam o default do cluster (**30s**). Corta a conexão cliente antes do backend completar — logs do pod mostram `200 OK` pros mesmos jobs que o cliente recebeu como 504
3. **3scale/Zync não expõe config para essas annotations** — `APIManager.spec` não tem campo de timeout de Route, confirmado via `oc explain apimanager.spec --recursive`
4. **Cluster-wide fix via IngressController** exige cluster-admin que não temos

**Decisão arquitetural**: resolver na camada da aplicação com padrão **async híbrido**. Cada chamada HTTP fecha em <1s, nenhum timeout de infraestrutura se aplica. Todas as APIs modernas de LLM/OCR (OpenAI Assistants, Azure Document Intelligence analyze operations, AWS Textract async) usam esse padrão pelo mesmo motivo.

**Outcome esperado**: consumidores via 3scale podem enviar PDFs que levam >30s sem qualquer erro infra, com dois modos de retorno do resultado — polling (universal) ou callback HTTP assinado (HMAC-SHA256) pra clientes M2M com endpoint exposto.

---

## Respostas de Design Confirmadas

| Questão | Decisão |
|---|---|
| Storage do PDF durante processamento | **ObjectBucketClaim ODF/Ceph RGW** (`ocs-storagecluster-ceph-rgw` — padrão do cluster). Bucket S3-compatível, credenciais via Secret auto-gerado |
| Cliente de demonstração | **Script Python CLI** `scripts/testing/client_async_demo.py` com modos `--poll` e `--callback` + **Deployment opcional** `k8s/samples/async-client-demo.yaml` pra rodar dentro do namespace (backend alcança callback via DNS interno) |
| Callback secret | **Cliente informa no POST** (`callback_secret` no form body); backend usa pra HMAC-SHA256 do payload do callback no header `X-Signature` |
| Sync endpoint existente | **Coexiste** — `POST /api/extract` permanece funcional, documentado como "best-effort, sem garantia em PDFs grandes"; `POST /api/extract/async` é a recomendação |
| Job ownership | Baseado em `azp` (authorized party) do JWT — identifica o client_id específico. Um cliente só vê seus próprios jobs (403 se tentar acessar job alheio) |
| Concorrência | `MAX_CONCURRENT_JOBS=2` por worker uvicorn via `asyncio.Semaphore` local. Com `--workers 2` do Dockerfile = 4 jobs simultâneos por pod |
| TTL | Job state em Redis: 1h · PDF no bucket: 24h via lifecycle rule do bucket (ou deleção explícita após entrega) · Resultado disponível por 1h para polling tardio |

---

## Arquitetura Alvo

```
                        ┌──────────────────────────────────────────┐
                        │  pdf-extractor Pod                       │
                        │                                          │
[Cliente] ──POST/async─►│  FastAPI                                 │
                        │   │                                      │
                        │   ├─► upload PDF ────► ODF Bucket (S3)   │
                        │   │                    {job_id}.pdf      │
                        │   ├─► persist state ─► Redis             │
                        │   │                    job:{id} HASH     │
                        │   │                                      │
                        │   └─► 202 {job_id} ◄─── cliente          │
                        │                                          │
                        │  asyncio Task                            │
                        │   (launched on submit)                   │
                        │   │                                      │
                        │   ├─ semaphore acquire (max=2)          │
                        │   ├─ download PDF ← ODF Bucket           │
                        │   ├─ pipeline em to_thread:              │
                        │   │   OCR → TA4H → LLM cascata           │
                        │   ├─ store result → Redis                │
                        │   └─ callback (se cb_url): HMAC POST     │
                        │                                          │
[Cliente] ──GET/jobs/id─►  FastAPI ── read Redis ── 200 state      │
                        │                                          │
                        │  Redis sidecar (já existe)               │
                        │   job:{id} → {status,result,...}         │
                        │                                          │
                        └──────────────────────────────────────────┘
```

### Job State Machine

```
queued ─► processing ─► done
                    └─► error

status detalhado:
  queued     → job aceito, PDF no bucket, esperando semaphore
  processing → semaphore adquirido, progress em ocr|ta4h|llm|validating
  done       → resultado disponível em `result`
  error      → falha irrecuperável em `error`
```

### Redis Schema

```
job:{job_id}  HASH
├── status          "queued" | "processing" | "done" | "error"
├── progress        "ocr" | "ocr_done" | "ta4h" | "llm_running" | "validating" | "done"
├── schema          nome do schema usado
├── azp             client_id dono do job (para autorização)
├── created_at      ISO 8601
├── updated_at      ISO 8601
├── pdf_key         caminho do PDF no bucket ODF
├── pdf_size        bytes
├── result          JSON serializado (só quando status=done)
├── error           mensagem (só quando status=error)
├── callback_url    URL HTTPS opcional
├── callback_secret secret HMAC opcional (nunca logado)
├── callback_status "pending" | "delivered" | "failed"
└── callback_attempts  contador

TTL: 3600s (1h) após criação
```

### Fluxo de Callback

```
pdf-extractor                        Client backend
─────────────                        ──────────────
 (job done)
   │
   ├─ build payload JSON
   │   { job_id, status, result, completed_at }
   │
   ├─ signature = HMAC-SHA256(
   │     secret = callback_secret,
   │     msg    = payload
   │   )
   │
   ├─ POST {callback_url}
   │  Headers:
   │    Content-Type: application/json
   │    X-Signature: sha256={hex_hmac}
   │    X-Job-Id: {job_id}
   │    User-Agent: pdf-extractor-webhook/1.0
   │  Body: {payload}
   │            ──────────────────────►  receive
   │                                      verify X-Signature
   │            ◄──────────────────── 2xx = delivered
   │                                      process result
   │
   │ se 2xx:  status=delivered, done
   │ se não: backoff 1s, 2s, 4s (max 3 attempts)
   │         após esgotar: status=failed (polling ainda serve)
```

---

## Arquivos a Criar

### Código da aplicação

1. **[app/storage.py](app/storage.py)** — novo módulo
   - `get_s3_client()` — boto3 client com credenciais de env (`BUCKET_HOST`, `BUCKET_PORT`, `BUCKET_NAME`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`)
   - `upload_pdf(job_id, pdf_bytes) -> str` — retorna o key
   - `download_pdf(key) -> bytes`
   - `delete_pdf(key)` — chamado após job completar (callback ou TTL)
   - `storage_healthy() -> bool` — para o /health

2. **[app/jobs.py](app/jobs.py)** — novo módulo, coração do async pattern
   - `JobState` dataclass (espelha o HASH do Redis)
   - `submit_job(pdf_bytes, schema, azp, callback_url, callback_secret) -> str` — uploads, persiste state inicial, dispara `asyncio.create_task(_run_job(job_id))`
   - `get_job_state(job_id) -> JobState | None`
   - `_run_job(job_id)` — pega semáforo, baixa PDF, chama pipeline via `asyncio.to_thread()`, atualiza progress, trata exceções, dispara callback
   - `_deliver_callback(job_id)` — HMAC + POST + retry 3x backoff
   - `_init_semaphore(max_concurrent)` — chamado no startup
   - Usa `redis` sync client (wrap em `to_thread` onde apropriado dentro de async funcs)

3. **[app/extraction.py](app/extraction.py)** — **refatorar** para expor função pura
   - Extrair o pipeline atual (OCR → TA4H → LLM → validação) numa função standalone `run_pipeline(pdf_bytes, schema_name, progress_callback) -> dict`
   - `progress_callback` é opcional; quando fornecido, é chamado em cada estágio: `cb("ocr")`, `cb("ta4h")`, etc — permite `jobs._run_job` atualizar Redis durante execução
   - A função permanece sync (não toca nas implementações do Azure provider), porque é chamada de dentro de `to_thread()`
   - `POST /api/extract` original continua chamando essa mesma função — zero breakage

4. **[app/main.py](app/main.py)** — editar
   - Novo endpoint `POST /api/extract/async` (linha ~299, depois do sync)
     - Assinatura: `file: UploadFile, schema: str = Form(...), callback_url: str = Form(None), callback_secret: str = Form(None)`
     - Auth via `_get_api_user()` (extrai `azp` do JWT claims)
     - Validações: schema existe, PDF tamanho <20MB, callback_url é HTTPS se fornecido, callback_secret ≥16 chars
     - `jobs.submit_job(...)` → retorna 202 com `{job_id, status, poll_url, expires_at}`, header `Retry-After: 5`
   - Novo endpoint `GET /api/extract/jobs/{job_id}`
     - Retorna state completo; se status=done, inclui `result`
     - Autorização: 403 se `azp` do caller ≠ `azp` do job
     - 404 se job não existe ou TTL expirado
   - `startup` handler chama `jobs._init_semaphore(int(os.getenv("MAX_CONCURRENT_JOBS","2")))`
   - Atualizar `/health` para também verificar bucket (via `storage.storage_healthy()`)

### Cliente de demonstração

5. **[scripts/testing/client_async_demo.py](scripts/testing/client_async_demo.py)** — novo script CLI
   ```
   Usage:
     client_async_demo.py --mode poll    --pdf <path> --schema <name> [--interval 5]
     client_async_demo.py --mode callback --pdf <path> --schema <name> --listen-port 9000
   ```
   - Lê credenciais OIDC de env (`CLIENT_ID`, `CLIENT_SECRET`) ou args
   - Obtém token client_credentials
   - Modo `poll`:
     1. POST /api/extract/async com arquivo
     2. Loop GET /jobs/{id} com backoff exponencial + respeito a `Retry-After`
     3. Printa progresso em stderr, resultado em stdout
   - Modo `callback`:
     1. Inicia mini HTTP server em `listen-port` com handler POST /webhook
     2. Gera `callback_secret` aleatório
     3. POST /api/extract/async com `callback_url=http://{hostname}:{port}/webhook` e `callback_secret`
     4. Aguarda callback (timeout configurável)
     5. Valida X-Signature HMAC com o secret; descarta se inválido
     6. Printa resultado recebido
   - Usa apenas stdlib + `httpx` (já na venv)

6. **[k8s/samples/async-client-demo.yaml](k8s/samples/async-client-demo.yaml)** — Deployment opcional
   - Imagem Python 3.12 slim + script montado via ConfigMap
   - Args: `--mode callback --pdf /data/sample.pdf --schema tiss-medico --listen-port 9000`
   - Service interno `async-client-demo:9000` (acessível do extract-documents via DNS cluster)
   - ConfigMap com `client_async_demo.py` inline
   - PVC pequeno com PDFs de amostra (ou fetch on-demand)
   - README em `k8s/samples/README.md` explicando: `oc apply -f k8s/samples/async-client-demo.yaml` + como ler logs

### Infra OpenShift

7. **[k8s/base/objectbucketclaim.yaml](k8s/base/objectbucketclaim.yaml)** — novo
   ```yaml
   apiVersion: objectbucket.io/v1alpha1
   kind: ObjectBucketClaim
   metadata:
     name: extract-documents-pdfs
   spec:
     generateBucketName: extract-documents-pdfs
     storageClassName: ocs-storagecluster-ceph-rgw
   ```
   - Depois que OBC entra em Bound, ODF cria automaticamente:
     - Secret `extract-documents-pdfs` com `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`
     - ConfigMap `extract-documents-pdfs` com `BUCKET_HOST`, `BUCKET_PORT`, `BUCKET_NAME`, `BUCKET_REGION`

8. **[k8s/base/deployment.yaml](k8s/base/deployment.yaml)** — editar (já editado na sessão para ajustar probes; agora adicionar envFrom)
   - `envFrom`: adicionar `secretRef: extract-documents-pdfs` e `configMapRef: extract-documents-pdfs`
   - Adicionar env vars novas:
     - `MAX_CONCURRENT_JOBS=2`
     - `JOB_TTL_SECONDS=3600`
     - `PDF_OBJECT_TTL_SECONDS=86400`
     - `CALLBACK_TIMEOUT_SECONDS=10`
     - `CALLBACK_MAX_RETRIES=3`
     - `CALLBACK_ALLOWED_SCHEMES=https`  (dev usa `http,https` via overlay dev)
   - Bump image tag: `v5-async-hybrid`

9. **[k8s/base/kustomization.yaml](k8s/base/kustomization.yaml)** — editar
   - Adicionar `objectbucketclaim.yaml` aos resources

10. **[k8s/overlays/dev/kustomization.yaml](k8s/overlays/dev/kustomization.yaml)** — editar
    - Patch pra permitir `CALLBACK_ALLOWED_SCHEMES=http,https` no dev (facilita cliente demo interno)
    - `newTag: v5-async-hybrid`

11. **[Dockerfile](Dockerfile)** — editar
    - Adicionar `boto3` ao requirements.txt (nova dep)
    - Build args não mudam
    - Tag esperada: `v5-async-hybrid`

12. **[requirements.txt](requirements.txt)** — editar
    - Adicionar `boto3>=1.34` (cliente S3 pro Ceph RGW)

### 3scale (OpenAPI + mapping rules + docs)

13. **[threescale/devportal/activedocs/pdf-extractor.openapi.json](threescale/devportal/activedocs/pdf-extractor.openapi.json)** — editar
    - Novo path `/api/extract/async` (POST)
      - Form body: `file` (binary), `schema` (string), `callback_url` (string, opcional), `callback_secret` (string, opcional)
      - Response 202 com schema `JobAccepted` (job_id, status, poll_url, expires_at)
      - Response 400 (callback_url inválida, schema inexistente, PDF grande demais)
    - Novo path `/api/extract/jobs/{job_id}` (GET)
      - Response 200 com schema `JobState` (union discriminada por `status`)
      - Response 404 (job não existe ou expirado)
      - Response 403 (job de outro `azp`)
    - Novos components: `JobAccepted`, `JobState`, `JobResult`, `JobError`, `CallbackPayload` (pra documentar o formato que o cliente vai receber)
    - Descrição rica explicando os dois modos (polling vs callback) com exemplos curl
    - Manter `/api/extract` sync com nota "recommended: use /async for PDFs that may exceed 30s processing"

14. **[scripts/3scale/apply.sh](scripts/3scale/apply.sh)** — editar `ensure_mapping_rules`
    - Adicionar ao array `rules`:
      ```
      "POST|/api/extract/async"
      "GET|/api/extract/jobs/{job_id}"
      ```

15. **[threescale/devportal/templates/pages/guia.liquid](threescale/devportal/templates/pages/guia.liquid)** — editar
    - Nova seção "Extração assíncrona (recomendado)" com:
      - Fluxo polling: curl de submit + curl de poll
      - Fluxo callback: payload esperado + como validar HMAC (exemplo Python 3 linhas)
      - Quando usar um ou outro
    - Manter seção atual sobre `/api/extract` sync mas com badge "best-effort"

### Testes

16. **[requirements-dev.txt](requirements-dev.txt)** — novo
    ```
    pytest>=7.4
    pytest-asyncio>=0.23
    pytest-cov>=4.1
    fakeredis>=2.20
    moto[s3]>=5.0
    httpx>=0.27
    respx>=0.20
    ```

17. **[pyproject.toml](pyproject.toml)** — novo (ou config em `pytest.ini`)
    - `[tool.pytest.ini_options]` com asyncio_mode, testpaths, coverage
    - `[tool.coverage.run]` com source=app, omit=tests
    - `[tool.coverage.report]` com fail_under=80

18. **[tests/conftest.py](tests/conftest.py)** — novo
    - Fixture `fake_redis` — usa `fakeredis.FakeRedis` e monkeypatcha `app.schema_store._get_client` e `app.jobs._get_redis`
    - Fixture `fake_s3` — usa `moto.mock_aws` para simular o bucket ODF
    - Fixture `async_client` — `httpx.AsyncClient` apontado pro FastAPI app via ASGI transport
    - Fixture `mock_pipeline` — monkeypatcha `app.extraction.run_pipeline` pra retornar JSON canned em ~100ms (evita chamadas Azure reais)
    - Fixture `auth_disabled` — seta `OIDC_ISSUER=""` pra bypass auth em testes
    - Fixture `callback_capture` — sobe mini httpx-based server via `respx` que captura requests de callback

19. **[tests/test_async_extract.py](tests/test_async_extract.py)** — novo
    - `test_submit_returns_202_with_job_id`
    - `test_submit_persists_pdf_to_s3`
    - `test_submit_creates_redis_job_state`
    - `test_submit_rejects_unknown_schema` (404)
    - `test_submit_rejects_large_pdf` (413)
    - `test_submit_rejects_non_https_callback_in_prod` (400)
    - `test_submit_accepts_http_callback_in_dev` (via env)
    - `test_submit_rejects_short_secret` (400)
    - `test_job_state_transitions_queued_processing_done`
    - `test_get_job_returns_result_when_done`
    - `test_get_job_404_when_missing`
    - `test_get_job_403_when_different_azp`
    - `test_callback_fired_on_completion`
    - `test_callback_signature_is_valid_hmac`
    - `test_callback_retries_on_5xx`
    - `test_callback_stops_after_max_retries`
    - `test_semaphore_limits_concurrent_processing`
    - `test_pdf_deleted_from_s3_after_delivery`

20. **[tests/test_sync_extract.py](tests/test_sync_extract.py)** — novo
    - `test_sync_extract_still_works` (garantia de não-regressão do endpoint legado)
    - `test_sync_extract_rejects_unknown_schema`

21. **[tests/test_storage.py](tests/test_storage.py)** — novo
    - `test_upload_download_roundtrip`
    - `test_delete_removes_object`
    - `test_storage_healthy_when_bucket_accessible`
    - `test_storage_unhealthy_when_credentials_wrong`

22. **[tests/test_jobs.py](tests/test_jobs.py)** — novo
    - Testes unitários do módulo jobs, isolado de HTTP
    - `test_submit_job_persists_state`
    - `test_run_job_calls_pipeline_with_correct_args`
    - `test_run_job_handles_pipeline_exception`
    - `test_deliver_callback_computes_hmac_correctly`

### Documentação

23. **[docs/async-extraction.md](docs/async-extraction.md)** — novo
    - Motivação (problema do timeout de 30s)
    - Arquitetura com diagramas
    - Referência da API (polling + callback)
    - Guia de migração do sync pro async
    - Troubleshooting comum

---

## Pontos Reutilizados (não duplicar)

| O que | Onde | Para que |
|---|---|---|
| Conexão Redis | [app/schema_store.py:48-53](app/schema_store.py#L48-L53) `_get_client()` | `app/jobs.py` reusa o mesmo pool |
| Auth dependency | [app/main.py:247-256](app/main.py#L247-L256) `_get_api_user()` | Usado identicamente no `/api/extract/async` e `/api/extract/jobs/{id}` |
| Pipeline LLM+OCR | [app/providers/azure.py:155-432](app/providers/azure.py#L155-L432) | **Não duplicar** — `app/extraction.py` vira um wrapper fino que chama o mesmo provider |
| OIDC issuer + JWKS | [app/auth.py](app/auth.py) `require_api_auth` | Já valida JWT; só precisa extrair `azp` do payload |
| Policy chain 3scale | [scripts/3scale/apply.sh](scripts/3scale/apply.sh) `ensure_policy_chain` (já implementado nesta sessão) | Rate limit `conn=2`, upstream_connection 120s, CORS, content_caching — valem pros novos endpoints também |
| Secret extract-documents | [k8s/base/deployment.yaml](k8s/base/deployment.yaml) envFrom | Adicionar novo `secretRef: extract-documents-pdfs` lado a lado com o existente |

---

## Ordem de Execução

1. **Infra ODF primeiro** (dependência do resto)
   - Criar [k8s/base/objectbucketclaim.yaml](k8s/base/objectbucketclaim.yaml)
   - `oc apply -f k8s/base/objectbucketclaim.yaml`
   - Verificar `oc get obc extract-documents-pdfs` em `Bound`
   - Confirmar secret + configmap auto-gerados

2. **Código novo com testes**
   - `app/storage.py` + `tests/test_storage.py`
   - `app/extraction.py` (refatorar) + atualizar `tests/test_sync_extract.py`
   - `app/jobs.py` + `tests/test_jobs.py`
   - `app/main.py` (novos endpoints) + `tests/test_async_extract.py`
   - Rodar `pytest --cov=app --cov-report=term-missing` — validar ≥80% nos módulos novos

3. **Build imagem nova**
   - Bump tag `v5-async-hybrid` no Dockerfile/CI
   - Push pro Quay interno (fora do escopo do agente — comando `oc start-build` ou pipeline existente)

4. **3scale updates (idempotentes)**
   - Editar `pdf-extractor.openapi.json` + `apply.sh` (mapping rules) + `guia.liquid`
   - `./scripts/3scale/apply.sh dev apply`
   - `./scripts/3scale/apply-devportal.sh dev apply`
   - `./scripts/3scale/apply.sh dev promote`

5. **Deploy no OpenShift**
   - `oc apply -f k8s/base/objectbucketclaim.yaml` (se ainda não)
   - `oc set env deployment/extract-documents --from=configmap/extract-documents-pdfs`
   - `oc set env deployment/extract-documents --from=secret/extract-documents-pdfs`
   - `oc set env deployment/extract-documents MAX_CONCURRENT_JOBS=2 JOB_TTL_SECONDS=3600 ...`
   - `oc set image deployment/extract-documents extract-documents=quay-corp.orizon.com.br/ocpdh_lab-arquitetura/extract-documents:v5-async-hybrid`
   - `oc rollout status deployment/extract-documents`

6. **Deploy cliente demo (opcional)**
   - `oc apply -f k8s/samples/async-client-demo.yaml -n lab-arquitetura`
   - `oc logs -f deployment/async-client-demo` para acompanhar

---

## Verificação End-to-End

### Testes unitários + coverage

```bash
venv/bin/python -m pytest tests/ -v --cov=app --cov-report=term-missing
```

**Meta**: ≥80% cobertura em `app/jobs.py`, `app/storage.py` e os novos endpoints de `app/main.py`. Todos os testes verdes, execução <60s via fakeredis + moto.

### Smoke test manual do polling (usando cliente demo local)

```bash
export CLIENT_ID=document-extractor-api
export CLIENT_SECRET=8uRVkDHWX0DrWZFxzDtJ1Qp47kFCYfb6

venv/bin/python scripts/testing/client_async_demo.py \
  --mode poll \
  --pdf tests/regression/inputs/2717129319022026-125012.pdf \
  --schema tiss-medico \
  --interval 3

# Esperado (stderr): linhas de progresso ocr → ta4h → llm
# Esperado (stdout): JSON final do resultado
# Duração total: 20-60s (depende do PDF), zero timeouts
```

### Smoke test do callback (dentro do cluster)

```bash
# Build + push imagem do cliente demo
oc apply -f k8s/samples/async-client-demo.yaml -n lab-arquitetura
oc logs -f deployment/async-client-demo -n lab-arquitetura

# Esperado nos logs:
#   → POST /api/extract/async ... 202 job_id=j_abc
#   → listening on :9000 for callback
#   → received callback X-Signature valid result={...}
#   → exit 0
```

### Teste de carga (re-rodar traffic_gen.py adaptado)

Adaptar `/tmp/traffic_gen.py` para usar os novos endpoints e rerrodar:
- 10 PDFs distintos
- 3 clientes
- Submissão via `POST /api/extract/async`
- Polling até `done` ou `error`

**Esperado**: 100% dos submits retornam 202 em <200ms. 100% dos jobs alcançam `done` ou `error` (nunca ficam presos). Zero 504. Semáforo mantém no máximo 2 concorrentes por worker — visível via logs do pod.

### Validação do 3scale analytics

Após o traffic gen:
- Admin portal → Analytics → Usage: visualizar spike nos endpoints `/api/extract/async` e `/api/extract/jobs/{id}`
- Confirmar rate limit `conn=2` não dispara em polling (apenas em submits concorrentes pesados)
- Confirmar content_caching hit se os GETs de `/api/schemas` estiverem sendo cacheados

### Validação do pod sob carga

```bash
oc get pods -l app=extract-documents -w
oc top pod -l app=extract-documents
oc logs -f deployment/extract-documents -c extract-documents | grep -E 'job:|semaphore|callback'
```

**Esperado**: zero restarts durante teste de carga, CPU picos <200% (dentro de limit 2 cores), memory estável <2Gi.

---

## Deploy em ocppr (prd) — playbook cross-cluster

A primeira subida em produção envolve **dois clusters distintos** e precisa de coordenação com o time de plataforma Orizon. Documentado aqui porque a entrega atual foi feita apenas em `ocpdh` (dev hub) e há armadilhas específicas do path `ocppr`.

### Por que cross-cluster?

| Ambiente | Cluster                                     | Registry                                                  | Stack Datadog                                                                                                       |
| -------- | ------------------------------------------- | --------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| dev      | `ocpdh` (`api.ocpdh.orizon.local:6443`)     | `quay-corp.orizon.com.br/ocpdh_lab-arquitetura/`          | **Não disponível** — sem DD Agent, sem Admission Controller                                                         |
| hml      | `ocpdh` (mesmo)                             | `quay-corp.orizon.com.br/ocpdh_lab-arquitetura/`          | **Não disponível**                                                                                                  |
| **prd**  | **`ocppr`** (`api.ocppr.orizon.local:6443`) | **`quay.orizon.com.br/ocppr_<ns>/`** (prefixo diferente!) | **Disponível** — DD Agent DaemonSet + Admission Controller ativos (confirmado via `stirling-pdf` em `pdf-corp-prd`) |

A instrumentação Datadog vive exclusivamente no overlay `k8s/overlays/prd/kustomization.yaml`; o overlay `dev` e o base são limpos pra não emitir warnings de conexão falha ao `:8126` em ambientes que não têm DD agent.

### Pré-requisitos antes do primeiro deploy em ocppr

1. **Acesso RBAC ao namespace `extract-documents-prd`** (ou o nome que o time de plataforma provisionar) no cluster `ocppr`
2. **Credencial OIDC** pra login: `oc login --token=sha256~... --server=https://api.ocppr.orizon.local:6443`
3. **Credenciais quay do ocppr** configuradas no podman local: `podman login quay.orizon.com.br`
4. **DATADOG_KEY** no `.env` ou disponível via outra fonte (KeyVault, secret manager) — essa key é válida cross-cluster, mesma organização Datadog

### Etapas de deploy

#### 1. Publicar a imagem no quay do ocppr

O registry do `ocppr` (`quay.orizon.com.br/ocppr_*`) é diferente do `ocpdh` (`quay-corp.orizon.com.br/ocpdh_*`). Duas opções:

##### Opção A (recomendada): retag + push

```bash
# Pull da imagem existente
podman pull --platform=linux/amd64 \
  quay-corp.orizon.com.br/ocpdh_lab-arquitetura/extract-documents:v5-async-hybrid

# Retag pro registry do ocppr
podman tag \
  quay-corp.orizon.com.br/ocpdh_lab-arquitetura/extract-documents:v5-async-hybrid \
  quay.orizon.com.br/ocppr_extract-documents-prd/extract-documents:v5-async-hybrid

# Push
podman login quay.orizon.com.br
podman push quay.orizon.com.br/ocppr_extract-documents-prd/extract-documents:v5-async-hybrid
```

##### Opção B: pull secret cross-registry

Criar ImagePullSecret no namespace `extract-documents-prd` com credenciais do `quay-corp.orizon.com.br` e apontar o Deployment via `imagePullSecrets`. Mais leve mas cria dependência inter-cluster — preferível só pra testes de curto prazo.

Depois de escolher a opção, atualizar o `newTag`/`name` no [k8s/overlays/prd/kustomization.yaml](k8s/overlays/prd/kustomization.yaml) campo `images:`. A Opção A exige mudar também o `name` pro registry do ocppr.

#### 2. Provisionar infra de storage no ocppr

```bash
# Login
oc login --token=sha256~... --server=https://api.ocppr.orizon.local:6443
oc project extract-documents-prd

# StorageClass do ocppr — confirmar com o time de infra qual o padrao
oc get storageclass | grep -i rgw

# Aplicar OBC (o storageClassName pode precisar ajuste)
oc apply -f k8s/base/objectbucketclaim.yaml

# Aguardar Bound
oc wait obc/extract-documents-pdfs --for=jsonpath='{.status.phase}=Bound' --timeout=180s

# Confirmar secret + configmap auto-gerados
oc get secret extract-documents-pdfs -o jsonpath='{.data}' | python3 -c "import json,sys;print(list(json.loads(sys.stdin.read()).keys()))"
oc get configmap extract-documents-pdfs -o jsonpath='{.data}'
```

#### 3. Criar o secret do Datadog

```bash
# Obter a API key (do .env, do KeyVault, ou do time de observabilidade)
DD_KEY=$(grep '^DATADOG_KEY=' .env | cut -d= -f2-)

# Criar no namespace prd
oc create secret generic datadog-creds \
  --from-literal=DD_API_KEY="$DD_KEY" \
  -n extract-documents-prd

# Confirmar
oc get secret datadog-creds -o jsonpath='{.data.DD_API_KEY}' | base64 -d | wc -c  # esperado: 40
```

#### 4. Criar o `secret.env` do kustomize

O overlay `prd` tem um `secretGenerator` que lê `secret.env` local (gitignored). Esse arquivo contém as credenciais sensíveis da aplicação (Azure Foundry, Document Intelligence, OIDC client secret, etc).

```bash
# Copiar do .env.azure.dev atual ajustando endpoints de produção
cp .env.azure.dev k8s/overlays/prd/secret.env
vim k8s/overlays/prd/secret.env  # ajustar AZURE_*, OIDC_*, etc pra valores de prd
```

⚠️ **Nunca commitar** `k8s/overlays/prd/secret.env` — já está no `.gitignore` via `**/secret.env` pattern. Antes do primeiro deploy, validar: `git check-ignore k8s/overlays/prd/secret.env`.

#### 5. Aplicar o overlay via kustomize

```bash
# Dry-run pra revisar o output final antes de aplicar
kustomize build k8s/overlays/prd > /tmp/prd-rendered.yaml
less /tmp/prd-rendered.yaml
grep -c datadog /tmp/prd-rendered.yaml  # esperado: 25+ refs

# Aplicar
kustomize build k8s/overlays/prd | oc apply -f -

# Aguardar rollout
oc rollout status deployment/extract-documents --timeout=300s
```

#### 6. Validação pós-deploy

```bash
# Pod rodando + conectividade ao DD agent local
oc get pods -l app.kubernetes.io/name=extract-documents
oc exec deployment/extract-documents -c extract-documents -- sh -c 'env | grep ^DD_ | sort'

# O DD_AGENT_HOST deve resolver pro hostIP do node — nesse cluster,
# TCP connect pro :8126 deve funcionar (diferente do ocpdh onde dá timeout)
oc exec deployment/extract-documents -c extract-documents -- python3 -c \
  "import socket,os; s=socket.socket();s.settimeout(3);s.connect((os.environ['DD_AGENT_HOST'],8126));print('OK')"

# Health check
oc exec deployment/extract-documents -c extract-documents -- python3 -c \
  "import urllib.request;print(urllib.request.urlopen('http://localhost:8000/health').read().decode())"

# Validar que o Admission Controller injetou o dd-trace-py
oc describe pod -l app.kubernetes.io/name=extract-documents | grep -A5 "Init Containers"
# Esperado: init container datadog-lib-python-init com mount /datadog-lib
```

#### 7. Aplicar updates no 3scale apontando pro Route de prd

O `scripts/3scale/apply.sh` atualmente assume Product único. Pra prd real, será necessário:

- Criar um Product 3scale separado (ex: `pdf_extractor_prd`) OU
- Ajustar o `private_base_url` do Product existente pra apontar pra `extract-documents-prd.apps.ocppr.orizon.com.br`
- Rodar `./scripts/3scale/apply.sh prd apply && ./scripts/3scale/apply.sh prd promote`

### Armadilhas conhecidas

- **Imagem não pullable em ocppr**
  - *Sintoma:* `ErrImagePull` no describe do pod.
  - *Fix:* Opção A do passo 1 — retag + push pro registry ocppr.
- **StorageClass Ceph RGW diferente em ocppr**
  - *Sintoma:* OBC fica `Pending` indefinidamente.
  - *Fix:* Rodar `oc get storageclass` no ocppr e ajustar `spec.storageClassName` no manifest.
- **`secret.env` com placeholders de dev**
  - *Sintoma:* Pod crasha no startup com `AZURE_KEY` faltando.
  - *Fix:* Preencher com valores de produção antes de rodar `kustomize build`.
- **`DD_AGENT_HOST` connect timeout**
  - *Sintoma:* Warnings `Unable to connect to the agent` nos logs.
  - *Fix:* Verificar com time de infra se o DD Agent DaemonSet tolera o node onde o pod foi schedulado. Ajustar `nodeSelector` / `tolerations` no deployment.
- **CA self-signed ainda presente em prd**
  - *Sintoma:* `boto3` falha em `SSL_VERIFY`.
  - *Fix:* Seguir o TODO de injetar `service-ca` via `service.beta.openshift.io/inject-cabundle=true` + `AWS_CA_BUNDLE=/path` — depois remover `S3_VERIFY_SSL=false`.
- **Admission Controller injeta ddtrace mas app não consegue carregar**
  - *Sintoma:* Erro de import no startup.
  - *Fix:* O controller injeta via `PYTHONPATH=/datadog-lib/:$PYTHONPATH`. Verificar que nenhum `--no-site-packages` ou `PYTHONPATH` explícito está sobrepondo.

### Rollback

```bash
# Via kustomize — re-aplicar a tag anterior
sed -i '' 's|newTag: v5-async-hybrid|newTag: v4-multi-schema|' k8s/overlays/prd/kustomization.yaml
kustomize build k8s/overlays/prd | oc apply -f -
oc rollout status deployment/extract-documents --timeout=300s

# Ou via oc direto
oc rollout undo deployment/extract-documents
```

### Validação pós-rollback

Se rollback for pra `v4-multi-schema` (sem async), os endpoints `/api/extract/async` e `/api/extract/jobs/{id}` voltam a retornar 404 — revert também a mapping rule do 3scale via `git revert` no `apply.sh` e `apply-devportal.sh dev apply-activedoc`. Manter isso em ordem pra não deixar o dev portal mostrando endpoints inexistentes.

---

## Decisões Documentadas (não voltar atrás)

1. **Semáforo por worker, não distribuído** — `asyncio.Semaphore` local. Escala com N workers × MAX_CONCURRENT_JOBS. Simples, sem Redis lock. Quando ≥ 2 pods, pode ter burst temporário mas rate_limit do 3scale (conn=2) ajuda nivelar.

2. **Sem fila persistente reprocessável** — se o pod morre com jobs em `processing`, eles ficam órfãos no Redis. O cliente vê `processing` até o TTL expirar. Mitigação: na próxima iteração, adicionar worker de reaping que marca jobs órfãos como `error` com retry possível. Escopo fora dessa entrega.

3. **PDF deletado após callback delivered OU após TTL do bucket** — não preserva em caso de falha do cliente. Cliente que quer guardar deve salvar quando receber.

4. **Callback **não** reenvia se o cliente responder 2xx mas perder o dado** — entrega é best-effort HTTP 2xx acknowledgement. Cliente deve ter idempotência.

5. **`/api/extract` sync fica** indefinidamente — sem deprecação ativa. Documentado como "use async para PDFs grandes".

6. **HMAC-SHA256**, não JWT — simplicidade. Cliente só precisa de `hmac.new(secret, body, sha256).hexdigest()` para validar.

7. **Tag da imagem v5-async-hybrid** — segue o padrão existente (`v4-multi-schema`). Rollback trivial via `oc rollout undo`.

---

## Fora do Escopo (próximos sprints)

- Dashboard de jobs em tempo real no UI web
- Priorização de jobs (fila com prioridades)
- Worker dedicado (Celery/RQ) — só se `asyncio.create_task` dentro do worker uvicorn mostrar problemas de backpressure
- Observability: traces distribuídos via OpenTelemetry cobrindo o ciclo completo (submit → bucket → pipeline → callback)
- Quotas per-client (além do rate limit APIcast): N jobs/dia por Application
- Reaping de jobs órfãos após pod crash (cron worker)
- Rotate callback_secret periodicamente
