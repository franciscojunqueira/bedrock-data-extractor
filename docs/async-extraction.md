# Async Extraction — polling + webhook callback

## Contexto

A API original `POST /api/extract` processa o PDF sincronamente: recebe o
arquivo, executa OCR (Document Intelligence/Vision Read) + enriquecimento
(Text Analytics for Health) + cascata LLM (Mistral/GPT), e só devolve o
JSON quando tudo termina. Na prática esse caminho é 20–60 segundos e
esbarra em limites de infra:

1. **Route HAProxy do OpenShift** corta conexões ociosas em 30 s por
   default. Como o Zync do 3scale cria as Routes sem
   `haproxy.router.openshift.io/timeout`, qualquer extração que leve mais
   que isso volta `504 Gateway Timeout` ao cliente — **mesmo quando o
   backend processa o PDF até o fim**.
2. **3scale APIcast** também tem seu próprio timeout (configurável via
   policy `upstream_connection`, já ajustado pra 120 s nesta sessão), mas
   isso só ajuda se o primeiro corte (Route) não acontecer antes.
3. **Uvicorn** — FastAPI roda com 2 workers no pod; extract síncronos
   concorrentes bloqueiam workers e saturam rapidamente.

Testes de carga confirmaram o problema: 67 % dos extracts retornavam
`504` em ~30 s — logs do pod mostravam `POST /api/extract 200 OK`
processando com sucesso, mas a resposta nunca alcançava o cliente porque
o Route fechava a conexão antes.

**Por que async é o fix certo:** é o padrão que qualquer API moderna de
LLM/OCR adota (OpenAI Assistants, Azure Document Intelligence analyze
operations, AWS Textract async, Google Document AI) exatamente pelo
mesmo motivo. Nenhuma conexão HTTP fica pendurada além de alguns
segundos; nenhum timeout de infraestrutura é exercitado.

## Arquitetura

```
                          ┌────────────────────────────────────────────────┐
                          │  pdf-extractor Pod                             │
                          │                                                │
  [Cliente] ──POST/async─►│  FastAPI                                       │
                          │   │                                            │
                          │   ├─► upload PDF ────► ODF Bucket (S3)         │
                          │   │                    jobs/{job_id}.pdf       │
                          │   │                                            │
                          │   ├─► persist state ─► Redis                   │
                          │   │                    job:{id}       HASH    │
                          │   │                    job:{id}:secret STRING │
                          │   │                                            │
                          │   └─► 202 Accepted ◄────── cliente             │
                          │      {job_id, poll_url, expires_at}            │
                          │                                                │
                          │  asyncio.Task (fire-and-forget)                │
                          │   │                                            │
                          │   ├─ semaphore (max=MAX_CONCURRENT_JOBS=2)    │
                          │   ├─ download PDF ← ODF Bucket                 │
                          │   ├─ pipeline = asyncio.to_thread(             │
                          │   │       run_pipeline(pdf, schema, progress)) │
                          │   │     OCR → TA4H → LLM                       │
                          │   │     (progress callback atualiza Redis)     │
                          │   ├─ store result → Redis                      │
                          │   ├─ callback (se cb_url): HMAC-SHA256 + POST  │
                          │   └─ delete pdf_key do bucket                  │
                          │                                                │
  [Cliente] ──GET/jobs/id►│  FastAPI ── read Redis ── 200 state            │
                          │                                                │
                          │  Redis sidecar (ja existia)                    │
                          │                                                │
                          └────────────────────────────────────────────────┘
```

### Por que essa combinação?

| Componente | Por que |
|---|---|
| **Bucket ODF (Ceph RGW)** | PDFs não cabem bem em Redis (memória cara) nem em `/tmp` (efêmero, não compartilhado entre workers uvicorn). Object storage S3-compatível é o padrão. Provisionado via `ObjectBucketClaim` — credenciais injetadas no pod via envFrom. |
| **Redis para job state** | Sidecar já existe. HASH por job é barato e tem TTL nativo. Compartilhado entre os 2 workers uvicorn. |
| **asyncio.Semaphore local** | Limita concorrência POR WORKER sem precisar de Redis lock. Simples, rápido. |
| **asyncio.to_thread para pipeline** | O pipeline é sync (providers Azure não são async). `to_thread` joga pra thread pool do executor e libera o event loop pra aceitar novos submits/polls. |
| **HMAC-SHA256 para callback** | Padrão de mercado (GitHub, Stripe, Slack webhooks). Cliente só precisa de `hmac.new()` pra validar — não precisa JWT lib, não precisa PKI. |
| **`azp` do JWT como dono** | Em client_credentials, `azp` é o client_id. Garante isolamento cross-client sem precisar rastrear usuários. |

## Fluxo #1: Polling (universal)

```
Cliente                     pdf-extractor
------                     -------------

POST /api/extract/async  ──►
  Authorization: Bearer ... 
  multipart:
    file     = <PDF>
    schema   = tiss-medico   (ou "auto" para classificacao automatica)
                           ◄── 202 Accepted
                               Location: /api/extract/jobs/j_abc123
                               Retry-After: 5
                               {
                                 "job_id":    "j_abc123",
                                 "status":    "queued",
                                 "poll_url":  "/api/extract/jobs/j_abc123",
                                 "expires_at":"2026-04-11T19:30:00Z"
                               }

GET /api/extract/jobs/j_abc123 ──►
  Authorization: Bearer ...
                           ◄── 200 OK
                               Retry-After: 5
                               {
                                 "job_id": "j_abc123",
                                 "status": "processing",
                                 "progress": "ocr"
                               }
  (aguarda 5s)

GET /api/extract/jobs/j_abc123 ──►
                           ◄── 200 OK
                               Retry-After: 5
                               { "status": "processing", "progress": "llm_running" }

GET /api/extract/jobs/j_abc123 ──►
                           ◄── 200 OK  (sem Retry-After)
                               {
                                 "job_id": "j_abc123",
                                 "status": "done",
                                 "progress": "done",
                                 "result": { /* JSON final */ }
                               }
```

Referência do cliente standalone: [scripts/testing/client_async_demo.py](../scripts/testing/client_async_demo.py).

```bash
export CLIENT_ID=document-extractor-api
export CLIENT_SECRET=<secret>

./scripts/testing/client_async_demo.py poll \
  --pdf tests/regression/inputs/doc.pdf \
  --schema tiss-medico \
  --interval 5
```

## Fluxo #2: Callback / webhook (event-driven)

Pra clientes M2M que têm um endpoint HTTPS público e querem evitar
latência de polling. Pré-requisito: o pod do `pdf-extractor` precisa
conseguir alcançar a `callback_url` via rede.

```
Cliente                                 pdf-extractor
------                                 -------------

POST /api/extract/async  ──►
  Authorization: Bearer ...
  multipart:
    file            = <PDF>
    schema          = tiss-medico
    callback_url    = https://meu-sistema.orizon.com.br/webhooks/extract
    callback_secret = random-32-char-secret
                                        ◄── 202 Accepted
                                            { job_id: "j_xyz", status: "queued", ... }

 (cliente fecha a conexao e segue vida)

                                            ... ~30s depois, job completa ...

                                        POST <callback_url>
                                          Content-Type: application/json
                                          X-Signature: sha256=<hmac-hex>
                                          X-Job-Id: j_xyz
                                          User-Agent: pdf-extractor-webhook/1.0
                                          Body: { job_id, status, schema, completed_at, result, classification }
                                 ──►  recebe e valida X-Signature
                                        ◄── 2xx = delivered
                                            (se 4xx/5xx: retry 1s, 2s, 4s, max 3)
```

### Validação da assinatura (Python)

```python
import hmac, hashlib

def verify_signature(raw_body: bytes, header_value: str, secret: str) -> bool:
    expected = "sha256=" + hmac.new(
        secret.encode(), raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, header_value)

# No handler do webhook:
if not verify_signature(request.body, request.headers["X-Signature"], SECRET):
    return 401, "invalid signature"
```

### Quando o callback falha

- **Retry automático**: 3 tentativas com backoff exponencial (1 s, 2 s, 4 s)
- Se todas falharem: `callback.status=failed`. O resultado continua
  disponível via polling no `/api/extract/jobs/{job_id}` até o TTL expirar
- **Entrega é best-effort HTTP**: backend considera qualquer 2xx como sucesso.
  Cliente deve implementar idempotência (receber o mesmo `job_id` duas vezes
  é possível em cenários raros de retry)
- **Secret é apagado após entrega bem-sucedida** para reduzir janela de exposição

## Referência da API

### `POST /api/extract/async`

Form multipart:

| Campo | Obrigatório | Descrição |
|---|---|---|
| `file` | sim | PDF (max 20 MB default, config via `MAX_PDF_BYTES`) |
| `schema` | sim | System name do schema (deve existir) ou `"auto"` para classificacao automatica |
| `callback_url` | não | HTTPS apenas em prd; HTTP permitido em dev via `CALLBACK_ALLOWED_SCHEMES=http,https` |
| `callback_secret` | só se `callback_url` | Mín 16 chars. Usado para HMAC-SHA256 |

Respostas:
- `202 Accepted` + `JobAccepted` body
- `400` — PDF vazio, schema inexistente, callback inválido, secret curto
- `401` — Bearer ausente/inválido
- `413` — PDF excede `MAX_PDF_BYTES`

### `GET /api/extract/jobs/{job_id}`

Respostas:
- `200 OK` + `JobState` body (inclui `result` se `status=done`, `error` se `status=error`)
  - Header `Retry-After: 5` se `status` em `{queued, processing}`
- `401` — Bearer ausente/inválido
- `403` — Job pertence a outro `azp` (client_id)
- `404` — Job não existe ou TTL expirou

### Campos do `JobState`

```json
{
  "job_id": "j_a1b2c3d4e5f6",
  "status": "done",
  "progress": "done",
  "schema": "tiss-medico",
  "created_at": "2026-04-11T18:00:00+00:00",
  "updated_at": "2026-04-11T18:00:35+00:00",
  "pdf_size": 284213,
  "result": { "...": "JSON conforme json_schema do schema" },
  "callback": { "status": "delivered", "attempts": 1 },
  "classification": {
    "id": "j_a1b2c3d4e5f6",
    "detected_type": "Guia TISS SP/SADT",
    "confidence": 0.92,
    "method": "keyword"
  }
}
```

O bloco `classification` e presente apenas quando `schema=auto` foi usado na
submissao. Quando `schema` e explicito, o campo e omitido. O campo `id`
identifica a classificacao para uso no endpoint de feedback
(`POST /api/classifications/{id}/feedback`).

Progress stages adicionais quando `schema=auto`:
- `classifying` — classificacao em andamento (keyword ou LLM)
- `classified` — tipo detectado, extracao LLM inicia

## Configuração (env vars)

Todas já declaradas em [k8s/base/deployment.yaml](../k8s/base/deployment.yaml):

| Var | Default | Descrição |
|---|---|---|
| `MAX_CONCURRENT_JOBS` | 2 | Semáforo por worker uvicorn. Com `--workers 2` = 4 jobs concorrentes/pod |
| `JOB_TTL_SECONDS` | 300 | TTL do hash em Redis (5 min) |
| `PDF_OBJECT_TTL_SECONDS` | 600 | TTL do blob no bucket (10 min, fallback se deleção falhar) |
| `MAX_PDF_BYTES` | 20971520 | 20 MB |
| `CALLBACK_TIMEOUT_SECONDS` | 10 | Timeout por tentativa de POST do callback |
| `CALLBACK_MAX_RETRIES` | 3 | Tentativas antes de marcar `failed` |
| `CALLBACK_ALLOWED_SCHEMES` | https | Em dev usar `http,https` pra permitir DNS cluster interno |

Variáveis injetadas via envFrom do `ObjectBucketClaim extract-documents-pdfs`:

```
AWS_ACCESS_KEY_ID        AWS_SECRET_ACCESS_KEY
BUCKET_HOST              BUCKET_PORT              BUCKET_NAME              BUCKET_REGION
```

## Migração do sync para async

1. Substitua `POST /api/extract` por `POST /api/extract/async` nas chamadas
2. Leia o `job_id` da resposta 202 em vez de esperar o body final
3. Escolha entre polling (padrão, universal) ou callback (event-driven, exige endpoint público)
4. Valide `status` antes de consumir `result`: só está presente quando `status=done`

O endpoint sync permanece funcional e não tem planos de deprecação,
apenas como best-effort para usos de baixa latência (PDFs pequenos,
testes manuais).

## Troubleshooting

| Sintoma | Causa provável | Fix |
|---|---|---|
| `400 pdf vazio` | `Content-Length: 0` ou filename sem `.pdf` | Verifique o multipart no cliente |
| `400 schema nao existe` | Schema foi deletado ou nome errado | `GET /api/schemas` lista os disponíveis |
| `400 callback_url scheme nao permitido` | HTTP em prd (só HTTPS) | Use HTTPS ou ajuste `CALLBACK_ALLOWED_SCHEMES` em dev |
| `400 callback_secret obrigatorio` | Passou `callback_url` sem secret | Gere 16+ chars aleatórios e passe no mesmo POST |
| `404 job nao encontrado` | TTL expirou (5 min default) OU job_id errado | Re-submeta |
| `403 job pertence a outro caller` | Token de client_id diferente do que submeteu | Cliente deve usar as mesmas credenciais que submeteram |
| Job fica preso em `queued` | Pod reiniciou durante processamento (job órfão) | Aguarde TTL expirar e re-submeta. Fix arquitetural: reaper worker — fora do escopo atual |
| Callback nunca chega | `callback_url` inalcançável pelo pod | Cheque egress policies + DNS resolution |
| X-Signature inválida | Cliente está assinando com secret diferente | Reuse exatamente o `callback_secret` enviado no POST original |

## Fora do escopo (próximos sprints)

- Dashboard de jobs em tempo real no UI web
- Priorização de jobs (fila com prioridades)
- Worker dedicado (Celery/RQ) se backpressure virar problema
- Reaper de jobs órfãos após pod crash
- Traces distribuídos OpenTelemetry cobrindo `submit → bucket → pipeline → callback`
- Rotação periódica de `callback_secret`
- Quotas por cliente (além do rate limit do APIcast)
