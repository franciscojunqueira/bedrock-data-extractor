# Arquitetura — Document Extractor

Documentacao tecnica de referencia da arquitetura do pdf-health-data-extractor.

Autor: Arquitetura de TI — Orizon
Ultima revisao: 2026-04-12

---

## 1. Visao geral

O Document Extractor e uma aplicacao que extrai dados estruturados de
documentos medicos (guias TISS, laudos, receitas) usando OCR e modelos
LLM. Roda no **OpenShift on-premises** da Orizon e consome servicos de
IA do **Azure AI** na regiao Brazil South.

```
                         Usuarios
                            |
              +-------------+-------------+
              |                           |
         Web (OIDC)                  API (Bearer)
              |                           |
              v                           v
        +----------+    3scale     +-----------+
        |  Route   |   APIcast    |  Route    |
        | (direto) |<-------------|  (proxy)  |
        +----+-----+              +-----+-----+
             |                          |
             v                          v
    +------------------------------------------+
    |           OpenShift Pod (FastAPI)         |
    |                                          |
    |   main.py ─► extraction.py ─► provider   |
    |       |      classifier.py       |       |
    |    auth.py                  azure.py     |
    |    jobs.py                       |       |
    |    stats.py              +-------+----+  |
    |       |                  |            |  |
    |       v                  v            v  |
    |    Redis             Azure AI     Azure  |
    |  (schemas,          (OCR + LLM)   (KV,   |
    |   jobs,                           Blob)  |
    |   stats)                                 |
    +------------------------------------------+
```

---

## 2. Modos de consumo da API

A API suporta dois modos de extracao e tres estrategias de entrega
do resultado, atendendo desde integrações simples ate pipelines de
alta volumetria.

### 2.1. Extracao sincrona

```
POST /api/extract
Content-Type: multipart/form-data
Authorization: Bearer <token>

Form fields:
  file:   <arquivo PDF/JPG/PNG/TIFF/BMP>
  schema: tiss-medico | auto  (opcional, default: tiss-medico)
```

O processamento ocorre na mesma request. A resposta contem o JSON
estruturado ou erro. Latencia tipica: 10-60s dependendo do tamanho
do documento e modelo LLM. Quando `schema=auto`, o pipeline classifica
automaticamente o tipo de documento antes da extracao (ver secao 3.2.5).

Resposta (200):
```json
{
  "success": true,
  "schema": "tiss-medico",
  "data": {
    "protocolo": { ... },
    "beneficiario": { ... },
    "profissionalAtendente": { ... },
    "procedimentosSolicitados": [ ... ],
    "materiaisSolicitados": [ ... ]
  },
  "classification": {
    "detected_type": "Guia TISS SP/SADT",
    "confidence": 0.92,
    "method": "keyword",
    "selected_schema": "tiss-medico",
    "candidates": [...]
  }
}
```

Quando `schema` e explicito (nao `"auto"`), o campo `classification` e omitido.

Limitacoes:
- Timeout do HAProxy/Route do OpenShift: 120s. PDFs grandes podem
  retornar 504 Gateway Timeout mesmo quando o backend completa.
- Sem retry automatico — se falhar, o cliente precisa resubmeter.
- Bloqueia a conexao do cliente durante o processamento.

Recomendado para: testes manuais, integrações de baixa volumetria,
UI web (browser).

### 2.2. Extracao assincrona

```
POST /api/extract/async
Content-Type: multipart/form-data
Authorization: Bearer <token>

Form fields:
  file:            <arquivo>
  schema:          tiss-medico | auto  (opcional)
  callback_url:    https://meu-sistema/webhook  (opcional)
  callback_secret: <string min 16 chars>  (obrigatorio se callback_url)
```

Retorna imediatamente HTTP 202 com `job_id` e `poll_url`:

```json
{
  "job_id": "j_a1b2c3d4e5f6",
  "status": "queued",
  "poll_url": "/api/extract/jobs/j_a1b2c3d4e5f6",
  "expires_at": "2026-04-12T18:05:00+00:00",
  "callback": { "status": "pending" }
}
```

Headers de resposta:
- `Location: /api/extract/jobs/{job_id}`
- `Retry-After: 5`

Ciclo de vida do job:

```
queued ──► processing ──► done   ──► (callback)
                      └──► error ──► (callback)

                                     (TTL: 5 min, depois expira do Redis)
```

### 2.3. Estrategias de entrega do resultado

#### A. Polling

O cliente faz GET periodicamente ate o status ser `done` ou `error`:

```
GET /api/extract/jobs/{job_id}
Authorization: Bearer <token>

  ┌─────────────┐     ┌────────────────────┐     ┌─────────────┐
  │   Cliente    │────►│  GET /jobs/{id}     │────►│   Backend   │
  │             │◄────│  status: processing │◄────│             │
  │  sleep 5s   │     └────────────────────┘     │  (pipeline)  │
  │             │                                │             │
  │             │────►│  GET /jobs/{id}     │────►│             │
  │             │◄────│  status: done       │◄────│             │
  │  resultado! │     │  result: { ... }    │     └─────────────┘
  └─────────────┘     └────────────────────┘
```

O header `Retry-After: 5` indica o intervalo sugerido entre polls.
O campo `status` pode ser: `queued`, `processing`, `done`, `error`.

Isolamento: apenas o `azp` (client_id) que submeteu o job pode
consultá-lo. Outro caller recebe HTTP 403.

#### B. Callback (webhook)

O backend faz POST para a `callback_url` quando o job termina:

```
  ┌─────────────┐     ┌────────────────────┐     ┌─────────────┐
  │   Cliente    │────►│  POST /async       │────►│   Backend   │
  │             │◄────│  202 + job_id       │◄────│             │
  │             │     └────────────────────┘     │  (pipeline)  │
  │             │                                │             │
  │  (aguarda)  │     ┌────────────────────┐     │             │
  │             │◄────│  POST callback_url │◄────│  done!      │
  │  resultado! │     │  X-Signature: hmac │     └─────────────┘
  └─────────────┘     │  { result: ... }   │
                      └────────────────────┘
```

Assinatura HMAC-SHA256:
- Header: `X-Signature: sha256=<hex>`
- Payload: JSON serializado do body
- Secret: o `callback_secret` informado no submit

Retries: ate 3 tentativas com backoff se o endpoint retornar erro.

Payload do callback:
```json
{
  "job_id": "j_a1b2c3d4e5f6",
  "status": "done",
  "schema": "tiss-medico",
  "completed_at": "2026-04-12T17:30:45+00:00",
  "result": { ... }
}
```

#### C. Polling + callback (hibrido)

O cliente pode informar `callback_url` e tambem fazer polling como
fallback. Se o callback falhar apos 3 tentativas, o resultado
permanece disponivel via GET ate o TTL expirar (5 min).

### 2.4. Formatos de arquivo suportados

| Formato | Extensoes | Limite |
|---|---|---|
| PDF | `.pdf` | 20 MB (`MAX_PDF_BYTES`) |
| JPEG | `.jpg`, `.jpeg` | 20 MB |
| PNG | `.png` | 20 MB |
| TIFF | `.tiff`, `.tif` | 20 MB |
| BMP | `.bmp` | 20 MB |

### 2.5. Schemas de extracao

Os schemas definem **o que** o LLM deve extrair do documento.
Armazenados no Redis, cada schema contem:

| Campo | Descricao |
|---|---|
| `name` | Identificador unico (ex: `tiss-medico`) |
| `display_name` | Nome para exibicao na UI |
| `prompt_template` | Template do prompt com placeholders `{DOCUMENT_TEXT}` e `{JSON_SCHEMA}` |
| `json_schema` | Schema JSON esperado na resposta do LLM |
| `classification_hints` | Lista de palavras-chave para classificacao automatica (ex: `["GUIA TISS", "SP/SADT"]`) |

Schema padrao: `tiss-medico` (guias TISS do padrao ANS).

API CRUD: `GET/POST/PUT/DELETE /api/schemas/{name}` (autenticado).

---

## 3. Pipeline de extracao

### 3.1. Cascata OCR

```
Documento (PDF/imagem)
    |
    v
Tentativa 1: Document Intelligence (prebuilt-layout)
    |   Azure AI, brazilsouth
    |   Melhor qualidade: tabelas, formularios, layout
    |
    +----- Se falhar -----+
                           v
Tentativa 2: pypdf (PDF nativo)
    |   Local, sem rede
    |   Rapido mas sem OCR (so texto embarcado)
    |
    +----- Se falhar -----+
                           v
Tentativa 3: Azure AI Vision Read
    |   Azure AI, brazilsouth
    |   PDF → PNG por pagina (300 DPI via PyMuPDF)
    |   Cada pagina enviada individualmente
    |
    v
Texto extraido (markdown)
```

### 3.2. NER Medico (opcional, gated)

O TA4H (Text Analytics for Health) e acionado apenas quando **ambas** as
condicoes sao verdadeiras:

1. Env global `USE_HEALTH_ANALYTICS=true` no backend.
2. Flag `is_health=true` no schema resolvido (ou `schema_name=auto`/`None`
   quando o schema ainda nao foi classificado — comportamento legado).

O gate serve dois propositos: **(a) FinOps** — evita custo (~US$ 5/1k records)
em documentos administrativos (CPF, RG, comprovantes) que nao se beneficiam
de NER clinico; **(b) privacidade** — nao gera inferencias medicas sobre
PII nao-clinico. Quando TA4H e pulado por gate, a extracao registra o
contador `ta4h.skipped{reason="not_health"}` em Application Insights.

```
Texto extraido
    |
    v
Gate: USE_HEALTH_ANALYTICS=true E (schema.is_health=true OU schema=auto/None)?
    |-- NAO --> pula (contador ta4h.skipped)
    |
    v  (SIM)
Azure AI Language — Text Analytics for Health (PT-BR)
    |
    +-- Medicamentos (nome, dosagem, via, frequencia)
    +-- Diagnosticos (CID-10, descricao)
    +-- Procedimentos (TUSS, descricao)
    +-- Resultados de exames
    +-- Anatomia
    +-- Expressoes temporais
    +-- PHI (idade, datas)
    |
    v
Texto + entidades medicas (concatenados no prompt do LLM)
```

**Onde marcar `is_health`**: o campo esta disponivel no CRUD de schemas
(UI em `/schemas` e via `POST`/`PUT /api/schemas/{name}`). O seed
`tiss-medico` ja vem com `is_health=true`. Schemas legados sem a chave
carregam `False` (backward-compat em `ExtractionSchema.from_json`).

### 3.2.5. Classificacao de documento (quando schema=auto)

Quando o caller envia `schema=auto`, o pipeline classifica automaticamente
o tipo de documento antes da extracao LLM. A classificacao usa estrategia
hibrida keyword + LLM, operando sobre os primeiros 2000 caracteres do
texto OCR:

```
Texto (primeiros 2000 chars)
    |
    v
So 1 schema no Redis?
    |-- SIM --> retorna direto (confidence=1.0, method="single_schema", 0ms)
    |
    v  (>1 schema)
Keyword match forte (>=2 hints de classification_hints)?
    |-- SIM --> retorna sem LLM (method="keyword", ~10ms, custo zero)
    |
    v  (ambiguo ou sem match)
LLM classification
    |   Modelo: CLASSIFICATION_MODEL env ou ultimo da cascata Foundry
    |   Temperature 0.0, max_tokens 200, JSON mode
    |   method="llm" (~2-5s, ~R$ 0.002-0.004/doc)
    |
    +----- Se LLM falhar -----+
                                v
Fallback: primeiro schema por ordem alfabetica (method="default")
```

Resultado: `ClassificationResult` com `schema_name`, `confidence`,
`document_type`, `method` e `candidates` (top-3). Quando `schema` e
explicito (nao `"auto"`), a classificacao e completamente ignorada.

Codigo: `app/classifier.py` — `classify_document()` + `ClassificationResult`

### 3.3. Cascata LLM

```
Texto (+ entidades medicas)
    |
    v
Schema do Redis → prompt_template + json_schema
    |
    v
Monta prompt: template + texto + schema JSON
    |
    v
Tentativa: Mistral Large 3 (temp=0.1)
    |   Modelo principal — melhor qualidade em extracao TISS
    |   Ate 3 tentativas com retry em rate limit/timeout
    |
    +----- Se esgotar retries -----+
                                    v
Tentativa: GPT-4.1 (temp=0.0)
    |   Fallback — rapido, bom em JSON estruturado
    |   Ate 3 tentativas
    |
    +----- Se esgotar retries -----+
                                    v
Tentativa: Mistral Medium 2505 (temp=0.1)
    |   Fallback de custo
    |   Ate 3 tentativas
    |
    v
JSON estruturado (validado contra json_schema)
```

Configuracao em `app/providers/azure.py`:
```python
DEFAULT_FOUNDRY_MODELS = ["mistral-large-3", "gpt-4-1", "mistral-medium-2505"]
```

Quirks por modelo:
- GPT-5 (se configurado via env): usa `max_completion_tokens` em vez de `max_tokens`
- Mistral: aceita `temperature` customizado
- JSON mode opcional via `FOUNDRY_JSON_MODE=true`

---

## 4. Componentes de infraestrutura

### 4.1. OpenShift (on-premises Orizon)

| Recurso | Tipo | Funcao |
|---|---|---|
| `extract-documents` | Deployment (RollingUpdate) | App Python (FastAPI), porta 8000 |
| `redis-extract` | StatefulSet | Redis standalone, porta 6379, PVC 1Gi |
| `extract-documents-service` | Service | ClusterIP 80 → 8000 |
| `extract-documents-route` | Route | Edge TLS, timeout 120s |
| `extract-documents-pdfs` | ObjectBucketClaim | S3 (Ceph RGW) para PDFs async |
| `async-client-demo` | Deployment | Cliente webhook para testes E2E |

Estrategia de deploy: **RollingUpdate** (maxSurge: 1, maxUnavailable: 0)
— zero downtime. Redis separado em StatefulSet para permitir escalar a
app horizontalmente.

Labels padronizados: `app.kubernetes.io/part-of=document-extractor`
em todos os recursos. Detalhes em [k8s/README.md](../k8s/README.md).

### 4.2. Azure (Brazil South — LGPD)

| Recurso | Servico | SKU | Funcao |
|---|---|---|---|
| Document Intelligence | FormRecognizer | S0 | OCR principal |
| Language Service | TextAnalytics | S | Text Analytics for Health |
| Computer Vision | ComputerVision | S1 | OCR fallback |
| AI Foundry | AIServices | S0 | LLM (Mistral Large 3, GPT-4.1, Mistral Medium) |
| Key Vault | Key Vault | Standard | Chaves dos servicos |
| Storage Account | StorageV2 | Standard_LRS | Blob temp (lifecycle 1 dia) |
| Application Insights | Monitor | web | Telemetria (OpenTelemetry) |

Infraestrutura como codigo: Bicep em `infra/azure/`. Detalhes em
[infra/azure/README.md](../infra/azure/README.md).

### 4.3. Autenticacao (RHSSO / Keycloak)

| Fluxo | Protocolo | Detalhes |
|---|---|---|
| Web UI | Authorization Code (BFF) | OIDC via RHSSO, session cookie assinada (itsdangerous) |
| API | Bearer token (client_credentials) | JWT validado contra JWKS do RHSSO |
| Claim `department` | LDAP attribute mapper | Agregacao de web users nos dashboards por departamento |

### 4.4. API Gateway (Red Hat 3scale)

O 3scale e o ponto de entrada para **clientes API** (sistemas externos).
Usuarios da **web UI** acessam a Route diretamente, sem passar pelo 3scale.

#### Topologia de acesso

```mermaid
flowchart LR
    subgraph "Clientes API"
        C1[Sistema A]
        C2[Sistema B]
    end

    subgraph "Web Users"
        W1[Browser]
    end

    subgraph "3scale"
        APIcast["APIcast<br/>(API Gateway)"]
        DevPortal["Dev Portal<br/>(self-service)"]
    end

    subgraph "RHSSO / Keycloak"
        OIDC["Token Endpoint<br/>client_credentials"]
        WebAuth["Authorization Code<br/>(BFF)"]
    end

    subgraph "OpenShift"
        Route["Route<br/>(edge TLS)"]
        App["FastAPI<br/>:8000"]
    end

    C1 -->|"1. POST /token"| OIDC
    OIDC -->|"2. Bearer token"| C1
    C1 -->|"3. POST /api/extract<br/>Authorization: Bearer"| APIcast
    C2 -->|idem| APIcast
    APIcast -->|"4. valida JWT + rate limit"| Route
    Route --> App

    W1 -->|"1. GET / (redirect SSO)"| WebAuth
    WebAuth -->|"2. session cookie"| W1
    W1 -->|"3. POST /api/extract<br/>cookie"| Route
    Route --> App

    C1 -.->|"onboarding"| DevPortal
```

#### Fluxo de onboarding de um cliente API

```mermaid
sequenceDiagram
    participant Cliente
    participant DevPortal as Dev Portal (3scale)
    participant Admin as Admin Orizon
    participant Keycloak as RHSSO
    participant APIcast

    Cliente->>DevPortal: 1. Cria conta no Dev Portal
    DevPortal->>Admin: 2. Notifica (approval_required=true)
    Admin->>DevPortal: 3. Aprova Application
    DevPortal->>Keycloak: 4. Zync cria client OIDC automaticamente
    Keycloak-->>DevPortal: 5. client_id + client_secret
    DevPortal-->>Cliente: 6. Credenciais disponiveis no portal

    Note over Cliente,APIcast: Uso da API

    Cliente->>Keycloak: 7. POST /token (client_credentials)
    Keycloak-->>Cliente: 8. Bearer token (JWT)
    Cliente->>APIcast: 9. POST /api/extract (Authorization: Bearer)
    APIcast->>APIcast: 10. Valida JWT (azp, exp, aud)
    APIcast->>APIcast: 11. Rate limiting, metricas
    APIcast->>App: 12. Proxy para backend
    App-->>APIcast: 13. Resposta JSON
    APIcast-->>Cliente: 14. Resposta
```

#### Fluxo de chamada de um usuario web

```mermaid
sequenceDiagram
    participant Browser
    participant Route as Route (OCP)
    participant App as FastAPI
    participant Keycloak as RHSSO

    Browser->>Route: 1. GET / (sem session)
    Route->>App: 2. Proxy
    App-->>Browser: 3. Redirect → SSO /auth (Authorization Code)
    Browser->>Keycloak: 4. Login (usuario + senha LDAP)
    Keycloak-->>Browser: 5. Redirect callback?code=xxx
    Browser->>App: 6. GET /auth/callback?code=xxx
    App->>Keycloak: 7. Troca code por token (server-side)
    Keycloak-->>App: 8. JWT (com claim department do LDAP)
    App-->>Browser: 9. Set-Cookie: session (assinada, itsdangerous)

    Note over Browser,App: Sessao ativa

    Browser->>App: 10. POST /api/extract (cookie)
    App->>App: 11. Valida session, extrai department
    App-->>Browser: 12. JSON com dados extraidos
```

#### Componentes do 3scale

| Componente | Funcao |
|---|---|
| **APIcast** (gateway) | Proxy reverso: valida JWT, aplica rate limiting, contabiliza metricas |
| **Dev Portal** | Self-service para clientes: onboarding, documentacao (Swagger/OpenAPI), credenciais |
| **Application Plans** | `basic` (sem custo), `approval_required: true` (governanca) |
| **Mapping Rules** | Cada endpoint da API mapeado a metrica `requests` |
| **OIDC Integration** | Zync sincroniza Applications com clients no Keycloak |

#### Politicas do APIcast

| Politica | Configuracao |
|---|---|
| CORS | Habilitado para Dev Portal Swagger UI |
| Upstream Connection | Timeout 120s (alinhado com Route do OpenShift) |
| Rate Limiting | max_connections: 2 por client |
| Content Caching | Habilitado |

#### Autenticacao OIDC no 3scale

| Parametro | Valor |
|---|---|
| Issuer | `https://sso-dev.orizon.com.br/auth/realms/lab-arquitetura` |
| JWT claim com client_id | `azp` (plain) |
| Credentials location | `headers` (Authorization: Bearer) |
| Flows habilitados | `serviceAccountsEnabled: true` (client_credentials) |
| Flows desabilitados | standardFlow, implicitFlow, directAccessGrants |

#### Diferenca entre acesso API e Web

| Aspecto | Clientes API (3scale) | Web Users (direto) |
|---|---|---|
| Ponto de entrada | APIcast (proxy) | Route OpenShift (direto) |
| Autenticacao | Bearer token (client_credentials) | Session cookie (Authorization Code) |
| Identificacao | `azp` = client_id hex (ex: `c28c6656`) | `department` = LDAP attr (ex: `Arquitetura de ti`) |
| Rate limiting | Sim (3scale policies) | Nao |
| Metricas 3scale | Sim (contabilizado) | Nao (contabilizado via Redis) |
| Onboarding | Dev Portal (self-service + approval) | Login LDAP (federacao Keycloak) |

Detalhes em [threescale/README.md](../threescale/README.md) e
[scripts/3scale/README.md](../scripts/3scale/README.md).

---

## 5. Health probes e endpoints operacionais

Tres endpoints com semanticas distintas, alinhados com as melhores
praticas do Kubernetes:

### /livez — Liveness probe

```
GET /livez → 200 {"status": "alive"}
```

- **Proposito**: o processo esta vivo e o event loop respondendo?
- **Verifica**: nada externo — apenas que o FastAPI responde HTTP.
- **Falha**: Kubernetes **reinicia o pod**.
- **Configuracao**: `periodSeconds: 30, timeoutSeconds: 3, failureThreshold: 3`

### /readyz — Readiness probe

```
GET /readyz → 200 {"status": "ready", "checks": {...}}
GET /readyz → 503 {"status": "not_ready", "failed": ["redis"]}
```

- **Proposito**: o pod pode receber trafego?
- **Verifica** (em paralelo):
  - Redis: conectividade + contagem de schemas (sempre critico)
  - Storage/S3: bucket acessivel (critico quando `STORAGE_REQUIRED_FOR_READINESS=true`)
- **Falha**: Kubernetes **remove o pod do load balancer** (sem reiniciar).
  Quando a dependencia volta, o pod retorna ao LB automaticamente.
- **Configuracao**: `periodSeconds: 10, timeoutSeconds: 5, failureThreshold: 3`

### /health — Observabilidade

```
GET /health → 200 {"status": "ok|degraded|down", "redis": "...", "bucket": "...", ...}
```

- **Proposito**: estado detalhado de todas as dependencias.
- **Sempre retorna 200** (independente do estado) com payload rico.
- **Consumido por**: status badge no header do frontend, monitoring externo.
- **Status**:
  - `ok`: todas as dependencias funcionando
  - `degraded`: dependencia nao-critica indisponivel (ex: bucket em dev)
  - `down`: dependencia critica indisponivel (Redis)

### Startup probe

```
GET /livez (mesmo endpoint)
```

- **Proposito**: aguardar o startup completo antes de ativar liveness/readiness.
- **Configuracao**: `periodSeconds: 3, timeoutSeconds: 3, failureThreshold: 10`
- Permite ate 30s de startup (seed Redis, warmup OIDC, cleanup PDFs orfaos).

---

## 6. Observabilidade

A estrategia de observabilidade combina **quatro camadas** complementares,
com backends diferentes por ambiente:

```
┌──────────────────────────────────────────────────────────────┐
│                   Camadas de observabilidade                  │
├──────────────┬──────────────┬────────────────┬───────────────┤
│  Dashboards  │  Telemetria  │    Logging     │  Metricas     │
│  internos    │  distribuida │                │  de negocio   │
│  (Redis)     │  (OTel)      │  (stdout)      │  (Redis)      │
├──────────────┼──────────────┼────────────────┼───────────────┤
│ /estatisticas│ App Insights │ oc logs        │ stats:hour:*  │
│ /observab.   │ (Sandbox)    │ (Kubernetes)   │ stats:day:*   │
│              │ Datadog      │                │ stats:month:* │
│              │ (Producao)   │                │               │
└──────────────┴──────────────┴────────────────┴───────────────┘
```

### 6.1. Telemetria distribuida — por ambiente

A aplicacao usa **OpenTelemetry** como abstracacao. O **backend de
exportacao** varia por ambiente:

| Ambiente | Cluster | Backend | Configuracao |
|---|---|---|---|
| Sandbox / Dev | ocpdh | **Azure Application Insights** | `APPLICATIONINSIGHTS_CONNECTION_STRING` no Secret |
| Producao | ocppr | **Datadog APM** | DaemonSet DD Agent + env vars `DD_*` + admission controller |

#### Sandbox: Application Insights

Quando `APPLICATIONINSIGHTS_CONNECTION_STRING` esta definida, o modulo
`app/telemetry.py` configura o exporter via `azure-monitor-opentelemetry`:

- Traces, metricas e logs exportados para o workspace App Insights em brazilsouth
- Auto-instrumentacao FastAPI + httpx via `opentelemetry-instrumentation-*`
- Opt-in: se a env var nao existe, telemetria vira no-op (app continua funcionando)

#### Producao: Datadog

Em producao, o cluster `ocppr` possui a stack Datadog:

- **DaemonSet**: DD Agent em cada node coleta metricas de infra
- **Admission Controller**: injeta sidecar de tracing automaticamente via label
  `admission.datadoghq.com/enabled: "true"` no pod template
- **Unified Service Tagging**: labels padronizadas `tags.datadoghq.com/{env,service,version}`
- **Env vars**: `DD_AGENT_HOST` (via fieldRef `status.hostIP`), `DD_SERVICE`,
  `DD_ENV`, `DD_VERSION`, `DD_TRACE_ENABLED=true`, `DD_LOGS_INJECTION=true`
- **Logs**: anotacao `ad.datadoghq.com/extract-documents.logs` para coleta
  automatica de stdout com `source: python`

Configuracao aplicada exclusivamente pelo overlay `k8s/overlays/prd/` e pelo
script `scripts/openshift/deploy.sh` (etapas 2, 3 e 4 sao condicionais a `env=prd`).

| Recurso | Onde configurado | Condicao |
|---|---|---|
| Secret `datadog-creds` | `deploy.sh` etapa 2 | `env == prd` |
| Env vars `DD_*` | `deploy.sh` etapa 3 | `env == prd` |
| Labels/annotations DD | `deploy.sh` etapa 4 | `env == prd` |
| `DD_AGENT_HOST` (fieldRef) | `deploy.sh` etapa 3 (strategic patch) | `env == prd` |

### 6.2. Spans emitidos pelo pipeline

Independentemente do backend (App Insights ou Datadog), os mesmos spans sao
emitidos pelo codigo da aplicacao:

| Span | Atributos |
|---|---|
| `azure.extract_text` | provider, pdf.size_mb, pdf.size_bytes, ocr.method, text.length |
| `azure.extract_structured_data` | provider, text.length, models.configured |
| `azure.llm.invoke` | model, attempt, llm.max_tokens, llm.tokens_in, llm.tokens_out |

Histogramas:
- `extraction.duration` (ms) — latencia ponta a ponta
- `llm.tokens_in` / `llm.tokens_out` — consumo de tokens por chamada
- `ocr.fallback_used` — counter de fallback OCR

**LGPD**: nenhum conteudo de documento, prompt ou dado de paciente e incluido
nos spans — apenas valores numericos (tamanho, tokens, latencia).

### 6.3. Dashboards internos

| Rota | Dashboard | Fonte de dados |
|---|---|---|
| `/estatisticas` | FinOps | Redis (volume, top clientes), Azure Cost Management (custo real) |
| `/observabilidade` | Operacional | Redis (latencia por cliente, throughput/hora, error rate) |

Esses dashboards sao independentes do backend de telemetria — usam dados do
Redis diretamente e funcionam em qualquer ambiente.

### 6.4. Contadores Redis (metricas de negocio)

| Granularidade | Chave | TTL | Campos |
|---|---|---|---|
| Hora | `stats:hour:YYYY-MM-DDTHH` | 48h | total, done, error, por azp, por schema |
| Dia | `stats:day:YYYY-MM-DD` | 90d | idem + sum_pdf_bytes, sum_duration_ms, latencia por client |
| Mes | `stats:month:YYYY-MM` | 2 anos | idem |

Escritos por `jobs._increment_stats()` em UTC. Labels de hora nos graficos
sao convertidos para hora local no frontend via JavaScript.

### 6.5. Logging

A aplicacao loga para stdout (padrao 12-factor). A coleta depende do ambiente:

| Ambiente | Coleta | Destino |
|---|---|---|
| Sandbox / Dev | `oc logs` (manual) | Efemero (stdout do container) |
| Producao | DD Agent (auto-discovery via annotation) | Datadog Log Management |

Logs sao sanitizados: `_safe_traceback()` trunca tracebacks em 200 chars
por linha para evitar vazamento de PHI (LGPD).

---

## 7. Seguranca e LGPD

### 7.1. Classificacao dos dados

Os documentos processados contem **dados pessoais sensiveis** (LGPD Art. 5, II):
CPF, nome, data de nascimento, diagnosticos (CID-10), procedimentos, medicamentos.

### 7.2. Fluxo de dados sensiveis

```
Documento (PDF/imagem com dados de saude)
    |
    v
OpenShift (on-premises Orizon)
    +--► Redis (resultado JSON, TTL 5 min)
    +--► Ceph S3 (PDF binario, deletado apos pipeline ~30-120s)
    |
    +--► Azure Doc Intelligence  ── Brazil South ── arquivo binario
    +--► Azure AI Vision         ── Brazil South ── imagens PNG
    +--► Azure AI Language       ── Brazil South ── texto extraido
    +--► Azure AI Foundry (LLM)  ── Brazil South ── texto no prompt
```

### 7.3. Mitigacoes implementadas

| Mitigacao | Detalhes |
|---|---|
| Residencia de dados | Todos os servicos Azure em brazilsouth |
| Private Endpoints | 6 PEs criados para todos os servicos |
| Firewall Azure | defaultAction=Deny, allow list por IP (OpenShift egress) |
| Retencao minimizada | JOB_TTL=300s (Redis), PDF_TTL=600s (S3) |
| Cleanup automatico | `cleanup_orphan_pdfs()` no startup de cada pod |
| Logs sanitizados | `_safe_traceback()` — tracebacks truncados (200 chars/linha) |
| Telemetria sem PHI | Spans contem apenas metricas numericas |
| Callback assinado | HMAC-SHA256 no header X-Signature |

Detalhes em [docs/LGPD.md](LGPD.md).

### 7.4. Rede e conectividade

A arquitetura de rede difere por subscription. A Orizon opera tres
subscriptions Azure com topologias distintas:

| Subscription | Uso | Topologia de rede | Cluster OCP |
|---|---|---|---|
| **Orizon-Sandbox** | Arquitetura de TI — PoC e validacao | Standalone (sem Hub) | ocpdh |
| **Orizon Produtos DEV** | Desenvolvimento integrado | Hub-Spoke (ExpressRoute) | ocpdh |
| **Orizon Produtos PRD** | Producao | Hub-Spoke (ExpressRoute) | ocppr |

#### Sandbox — VNet standalone (sem Hub)

A subscription Sandbox nao esta conectada ao Hub corporativo. O trafego
entre OpenShift e Azure flui pela **internet publica**, restrito por
firewall (IP allow list).

```mermaid
flowchart TB
    subgraph "On-premises Orizon"
        OCP_S["OpenShift ocpdh<br/>lab-arquitetura"]
    end

    subgraph "Azure — Subscription Sandbox"
        subgraph "VNet standalone (brazilsouth)"
            SUBNET_S["snet-private-endpoints /26<br/>PE: DocIntel, Language, Vision,<br/>Foundry, KeyVault, Storage"]
            DNS_S["Private DNS Zones<br/>(locais, nao linkadas ao Hub)"]
        end
        FW_S["Firewall Azure<br/>defaultAction: Deny<br/>allow: 201.28.65.92 (OCP egress)"]
    end

    OCP_S -->|"Internet publica<br/>(IP filtrado)"| FW_S
    FW_S --> SUBNET_S
    SUBNET_S --- DNS_S

    style FW_S fill:#ff9800,color:#000
    style DNS_S fill:#e3f2fd
```

Neste cenario:
- Private Endpoints existem mas o DNS resolve para IP **publico**
  (nao ha DNS forwarder para as privatelink zones)
- A seguranca depende do **firewall Azure** (allow list por IP)
- Se o IP de saida do OpenShift mudar, as regras precisam ser atualizadas
- Templates Bicep: `createDnsZones=true`, `hubVnetId=""`

#### Dev / Prod — Hub-Spoke (ExpressRoute)

As subscriptions Produtos (DEV e PRD) estao conectadas ao **Hub
corporativo** via VNet peering. O trafego flui pelo **ExpressRoute**
(backbone privado Microsoft), sem internet publica.

```mermaid
flowchart TB
    subgraph "On-premises Orizon"
        OCP_D["OpenShift ocpdh (DEV)<br/>ou ocppr (PRD)"]
        DNS_ON["DNS on-premises<br/>conditional forwarder<br/>*.privatelink.* → Hub DNS"]
    end

    subgraph "Azure — Hub (Plataformas)"
        ER["ExpressRoute<br/>Gateway"]
        RESOLVER["DNS Private<br/>Resolver"]
        DNS_HUB["Private DNS Zones<br/>(centralizadas)<br/>*.cognitiveservices.azure.com<br/>*.vaultcore.azure.net<br/>*.blob.core.windows.net"]
    end

    subgraph "Azure — Spoke (Subscription Produtos)"
        subgraph "VNet spoke (brazilsouth)"
            SUBNET_D["snet-private-endpoints /26<br/>PE: DocIntel, Language, Vision,<br/>Foundry, KeyVault, Storage"]
        end
        SVC["Servicos Azure<br/>publicNetworkAccess: Disabled"]
    end

    OCP_D -->|"ExpressRoute<br/>(backbone privado)"| ER
    DNS_ON -->|"forward"| RESOLVER
    ER --> SUBNET_D
    RESOLVER --- DNS_HUB
    DNS_HUB -.->|"VNet Link"| SUBNET_D
    SUBNET_D --> SVC

    style ER fill:#4caf50,color:#fff
    style DNS_HUB fill:#e3f2fd
    style SVC fill:#e8f5e9
```

Neste cenario:
- `publicNetworkAccess: Disabled` em **todos** os servicos — sem acesso
  pela internet publica
- DNS resolve para IP **privado** (10.x.x.x) via Private DNS Zones do Hub
- Trafego nunca sai do backbone privado Microsoft (ExpressRoute)
- Private DNS Zones sao centralizadas no Hub e linkadas a cada spoke
- Templates Bicep: `createDnsZones=false`, `hubVnetId=<fornecido por Plataformas>`

#### Comparativo por subscription

| Aspecto | Sandbox | Dev (Produtos) | Prod (Produtos) |
|---|---|---|---|
| **Subscription** | Orizon-Sandbox | Orizon Produtos DEV | Orizon Produtos PRD |
| **Conectividade** | Internet (IP filtrado) | ExpressRoute (privado) | ExpressRoute (privado) |
| **publicNetworkAccess** | Enabled (com firewall) | Disabled | Disabled |
| **DNS Zones** | Locais (na VNet spoke) | Centralizadas (Hub) | Centralizadas (Hub) |
| **VNet peering** | Nenhum | Spoke → Hub | Spoke → Hub |
| **DNS resolution** | IP publico | IP privado (PE) | IP privado (PE) |
| **Seguranca de rede** | Firewall IP allow list | Private Endpoint only | Private Endpoint only |
| **CIDR** | 10.200.0.0/24 (arbitrario) | Telecom define | Telecom define |
| **Cluster OCP** | ocpdh | ocpdh | ocppr |
| **Telemetria** | App Insights | App Insights | Datadog |

#### Responsabilidades por equipe

| Equipe | Sandbox | Dev/Prod |
|---|---|---|
| **Arquitetura de TI** | Tudo (templates, deploy, validacao) | Templates Bicep, documentacao |
| **Plataformas** | — | Hub VNet, ExpressRoute GW, DNS Resolver, peering, DNS Zone links |
| **Telecom** | — | CIDR planning, conditional forwarders DNS on-premises |
| **Seguranca** | Revisao de firewall rules | Validacao PE-only, auditoria |

Guia completo para Plataformas e Telecom: [docs/azure/07_NETWORK_ISOLATION.md](azure/07_NETWORK_ISOLATION.md).

---

## 8. Mapa completo de endpoints

### API de extracao

| Metodo | Endpoint | Autenticacao | Descricao |
|---|---|---|---|
| POST | `/api/classify` | Bearer / session | Classifica tipo do documento (sem extracao LLM) |
| POST | `/api/extract` | Bearer / session | Extracao sincrona (aceita `schema=auto`) |
| POST | `/api/extract/async` | Bearer / session | Submete job assincrono (202, aceita `schema=auto`) |
| GET | `/api/extract/jobs/{job_id}` | Bearer / session | Consulta estado do job |

### API de schemas

| Metodo | Endpoint | Autenticacao | Descricao |
|---|---|---|---|
| GET | `/api/schemas` | Bearer / session | Lista todos os schemas |
| GET | `/api/schemas/{name}` | Bearer / session | Detalhe de um schema |
| POST | `/api/schemas` | Bearer / session | Cria schema (201) |
| PUT | `/api/schemas/{name}` | Bearer / session | Atualiza schema |
| DELETE | `/api/schemas/{name}` | Bearer / session | Remove schema |
| GET | `/api/schemas/keyword-analysis` | Bearer / session | Eficacia dos classification_hints por schema |
| GET | `/api/schemas/gaps` | Bearer / session | Detecta lacunas no catalogo (docs com baixa confidence) |
| POST | `/api/schemas/suggest` | Bearer / session | Sugere novo schema via LLM meta-analise (upload doc) |

### Feedback de classificacao

| Metodo | Endpoint | Autenticacao | Descricao |
|---|---|---|---|
| POST | `/api/classifications/{job_id}/feedback` | Bearer / session | Confirma ou corrige classificacao automatica |
| GET | `/api/classifications/quality` | Bearer / session | Metricas de qualidade agregadas (acuracia, metodo) |
| GET | `/api/classifications/export` | Bearer / session | Exporta feedbacks (JSON/CSV, LGPD-safe) |

### Dashboards e observabilidade

| Metodo | Endpoint | Autenticacao | Descricao |
|---|---|---|---|
| GET | `/estatisticas` | session (web) | Dashboard FinOps (HTML) |
| GET | `/observabilidade` | session (web) | Dashboard operacional (HTML) |
| GET | `/api/stats` | Bearer / session | Dados do dashboard FinOps (JSON) |
| GET | `/api/observability` | Bearer / session | Dados do dashboard operacional (JSON) |
| GET | `/api/stats/export` | Bearer / session | Exporta dados (CSV/JSON) |

### Paginas web

| Metodo | Endpoint | Autenticacao | Descricao |
|---|---|---|---|
| GET | `/` | session (web) | Upload de documentos |
| GET | `/schemas` | session (web) | Gestao de schemas |
| GET | `/sobre` | session (web) | Pagina sobre |

### Autenticacao

| Metodo | Endpoint | Descricao |
|---|---|---|
| GET | `/auth/callback` | Callback do OIDC (Authorization Code) |
| GET | `/auth/logout` | Logout (limpa session cookie) |
| GET | `/auth/me` | Dados do usuario logado |

### Health probes

| Metodo | Endpoint | Usado por | Descricao |
|---|---|---|---|
| GET | `/livez` | Liveness + Startup probe | Processo vivo |
| GET | `/readyz` | Readiness probe | Dependencias criticas OK |
| GET | `/health` | Frontend, monitoring | Estado detalhado |

---

## 9. Stack tecnologico

| Camada | Tecnologia |
|---|---|
| **Runtime** | Python 3.12, FastAPI, Uvicorn |
| **OCR** | Azure Document Intelligence, Azure AI Vision, pypdf, PyMuPDF |
| **LLM** | Mistral Large 3, GPT-4.1, Mistral Medium 2505 (Azure AI Foundry) |
| **NER Medico** | Azure AI Language — Text Analytics for Health (PT-BR) |
| **Storage** | Redis 7 (schemas, jobs, stats), Ceph RGW via OBC (PDFs async) |
| **Autenticacao** | RHSSO/Keycloak (OIDC), 3scale (API gateway) |
| **Observabilidade** | OpenTelemetry, Azure Application Insights, dashboards internos |
| **Infra** | OpenShift 4 (on-prem), Azure Bicep (IaC), Kustomize |
| **CI/CD** | Podman (build), quay-corp (registry), oc CLI (deploy) |

---

## 10. Estrutura do repositorio

```
app/
├── main.py                  Rotas FastAPI, startup, health probes
├── auth.py                  OIDC BFF + Bearer token + session cookie
├── extraction.py            Orquestracao do pipeline OCR + LLM
├── classifier.py            Classificacao de documentos (keyword + LLM hibrido + cache Redis)
├── feedback_store.py        Feedback de classificacao + contadores de qualidade + gaps
├── schema_suggest.py        Sugestao de novos schemas via LLM meta-analise
├── jobs.py                  State machine async, worker, callbacks HMAC
├── stats.py                 Dashboards FinOps + Observabilidade (Redis + 3scale + Azure Cost)
├── storage.py               S3 client (Ceph RGW), cleanup LGPD
├── schema_store.py          CRUD de schemas no Redis
├── telemetry.py             OpenTelemetry → Application Insights
├── providers/
│   └── azure.py             Provider Azure: cascata OCR + cascata LLM
├── azure/
│   ├── doc_intelligence.py  Document Intelligence client (prebuilt-layout)
│   ├── vision_ocr.py        Vision Read client (imagem → texto)
│   ├── health_analytics.py  Text Analytics for Health (NER medico PT-BR)
│   └── auth.py              DefaultAzureCredential helper
├── templates/               Jinja2 (base, upload, finops, observabilidade, schemas, about)
└── static/                  CSS, JS (Chart.js vendored)

infra/azure/                 Bicep: main, foundry, network, private-endpoints, cost_mgmt_rbac
k8s/base/                    Manifests OpenShift: deployment, redis, service, route, OBC
k8s/overlays/                Kustomize: dev, hml, prd
k8s/samples/                 Cliente demo webhook (async E2E)
scripts/
├── azure/                   Provisionamento Azure (provision, deploy_models, verify, smoke_test)
├── openshift/               Build, deploy, gestao OCP (build-push, deploy, deploy-demo-client)
├── testing/                 Load test, regressao, benchmark, demo client
└── 3scale/                  API Gateway (apply, devportal, keycloak-cors)
docs/
├── ARCHITECTURE.md          Este documento
├── LGPD.md                  Analise de protecao de dados e mitigacoes
├── azure/                   Guias operacionais Azure (00-07)
└── ...                      Planos, benchmarks, parity reports
```
