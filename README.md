# PDF Health Data Extractor

Extração automática de dados estruturados de documentos PDF e imagens
(JPG, PNG, TIFF, BMP) — guias TISS, laudos, solicitações e outros — usando
Azure AI + LLM. Plataforma multi-schema: cadastre novos formatos de extração
em runtime, sem redeploy nem retreinamento.

> **Origem:** esta solução é derivada do projeto open source
> [`franciscojunqueira/bedrock-data-extractor`](https://github.com/franciscojunqueira/bedrock-data-extractor),
> originalmente concebido sobre AWS Bedrock e posteriormente migrado e estendido
> para rodar sobre **Azure AI Services** no contexto Orizon. O upstream é
> distribuído sob licença **MIT**, preservada neste repositório
> (ver [`LICENSE`](LICENSE)).

---

## Stack

| Componente | Serviço | Modelo/Config |
|---|---|---|
| **Backend** | FastAPI · Python 3.12 | async, Jinja2, template inheritance |
| **OCR principal** | Azure AI Document Intelligence | `prebuilt-layout` (markdown) |
| **OCR fallback** | Azure AI Vision Read | PyMuPDF 300 DPI + Vision Read |
| **LLM** | Azure AI Foundry | Mistral Large 3 (primário), GPT-4.1, Mistral Medium |
| **Enriquecimento médico** | Azure AI Language | Text Analytics for Health (PT-BR nativo) |
| **Schema store** | Redis (sidecar + PVC) | CRUD de schemas persistente |
| **Auth (UI)** | RHSSO / Keycloak | OIDC Authorization Code (BFF) |
| **Auth (M2M)** | RHSSO + Red Hat 3scale | Client Credentials + API Gateway |
| **Telemetria** | Azure Application Insights | OpenTelemetry auto-instrumentation |
| **Runtime** | OpenShift on-prem | `ocpdh.orizon.local` |

---

## Quick start (local)

```bash
# 1. Copiar e preencher envs
cp .env.example .env
# Preencha Azure endpoints/keys, Redis URL, OIDC

# 2. Subir Redis local
podman run -d --name redis -p 6379:6379 redis:7-alpine

# 3. Instalar dependências
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt

# 4. Executar
uvicorn app.main:app --reload --port 8000

# 5. Testar
curl -X POST http://localhost:8000/api/extract \
  -F "file=@documento.pdf" \
  -F "schema=tiss-medico"

# Classificar tipo do documento (sem extrair)
curl -X POST http://localhost:8000/api/classify \
  -F "file=@documento.pdf"
```

Interface web: `http://localhost:8000/` · UI de schemas: `/schemas` · Sobre: `/sobre` · Estatísticas: `/estatisticas`

---

## Health endpoints

Três endpoints com contratos distintos — cada um serve um propósito
diferente e **não devem ser intercambiáveis**:

| Endpoint | Propósito | Probe externo | Status HTTP | Caching |
| --- | --- | --- | --- | --- |
| `GET /livez` | Processo vivo (event loop respondendo) | Kubernetes livenessProbe | sempre 200 | sem cache |
| `GET /readyz` | Pode receber tráfego? (Redis + bucket críticos) | Kubernetes readinessProbe | 200 ok · **503** not_ready | bucket: 30s ok / 10s fail |
| `GET /health` | Estado detalhado das dependências (observabilidade humana) | Dashboard, monitoring | sempre 200 + `status` ∈ `{ok, degraded, down}` | idem `storage_healthy` |

**`/livez`** faz **zero I/O externo** — só valida que o processo Python
está respondendo. Falha aqui reinicia o pod. Timeouts agressivos (3s) são
seguros porque o caminho transacional bloqueante (sync extract, OIDC
cold start, Redis CRUD) foi movido para worker threads via
`asyncio.to_thread`.

**`/readyz`** verifica **Redis (sempre crítico)** + **Storage**
(crítico quando `STORAGE_REQUIRED_FOR_READINESS=true`). Retorna 503 com
payload explicando qual dependência falhou; K8s remove o pod do LB
rotation **sem reiniciar**, permitindo recovery automático.

**`/health`** é o endpoint rico consumido pelo status badge do frontend
(`base.html` fetch) e por monitoring scrapes. Sempre 200 para evitar
toggling de alertas — use o campo `status` do JSON pra classificação.

### Bucket criticality por ambiente

| Ambiente | `STORAGE_REQUIRED_FOR_READINESS` | Efeito no `/readyz` |
| --- | --- | --- |
| Local dev (sem `BUCKET_HOST`) | auto-detect → `false` | bucket down ⇒ `degraded`, HTTP 200 |
| OpenShift dev/hml/prd | `"true"` (set em `k8s/base/deployment.yaml`) | bucket down ⇒ `not_ready`, HTTP 503 |

Racional: async extract depende do bucket; se o Ceph RGW cair em prd,
queremos o pod fora do LB até a dependência voltar. Em dev local o
bucket típico é um endpoint dangling (ex: `localhost:9000` sem MinIO),
não deve derrubar `/readyz` aí.

Decisão completa em
[`docs/adr/ADR-002-statistics-dashboard.md`](docs/adr/ADR-002-statistics-dashboard.md)
(seção "Health endpoints e probes Kubernetes").

**Nota sobre async-safety**: os probes agressivos só são seguros porque
todo sync I/O (boto3, redis-py, httpx sync, OIDC discovery) está
envolvido em `asyncio.to_thread` nos handlers. A regra geral para
contribuidores está em
[`docs/adr/ADR-003-async-safety-rules.md`](docs/adr/ADR-003-async-safety-rules.md)
— leitura **obrigatória** antes de adicionar ou modificar qualquer
handler FastAPI.

---

## Dashboard de Estatísticas

Página `/estatisticas` mostra KPIs, time series (done/error), top
clientes, rateio de custo Azure real e exportação FinOps (CSV/JSON).
Fontes: counters Redis (escritos por `_increment_stats` no final de
cada job), 3scale Admin API (per-Application hits) e Azure Cost
Management REST API (custo real mensal). Filtros: período, granularidade,
cliente, schema, status.

**Custo Azure real (opcional)**: habilitado via
`AZURE_COST_MANAGEMENT_ENABLED=true` + `AZURE_SUBSCRIPTION_ID` +
role `Cost Management Reader` na Managed Identity. Mostra custo total
mensal dos RGs `rg-pdfhealth-dev` + `rg-pdfhealth-dev-foundry` com
rateio proporcional por cliente (via docs processados). Fallback
gracioso: sem a flag, o KPI fica oculto e o "Custo estimado" (fórmula
estática) continua exibido.

Widgets sem dados no período selecionado (donuts, time series, rateio)
ficam ocultos automaticamente — reaparecem conforme jobs reais
populam os counters Redis.

Arquitetura, camadas de cache e gatilhos de revisão: ver
[`docs/adr/ADR-002-statistics-dashboard.md`](docs/adr/ADR-002-statistics-dashboard.md).

---

## Estrutura

```text
app/                  # Código FastAPI (providers, auth, extraction, schema store)
  templates/          # Jinja2 (base, index, schemas, about, statistics)
  static/             # Assets estáticos
    img/              # Logo Orizon
    js/               # Chart.js vendored (ver nota abaixo)
  providers/          # AzureProvider + factory
k8s/                  # Kustomize para deploy no OpenShift
  base/               # Deployment, Service, Route, PVC, Secret template
  overlays/{dev,hml,prd}
threescale/           # CRs do Red Hat 3scale (Backend, Product, AppPlan)
  base/               # Definições comuns
  overlays/{dev,hml,prd}
  argocd/             # AppProject + ApplicationSet (multi-env)
scripts/3scale/       # apply.sh + env templates
docs/                 # Documentação técnica, benchmarks, migração
  adr/                # Architecture Decision Records
  plans/              # Planos aprovados aguardando execução
```

### Assets vendored

- **`app/static/js/chart.umd.min.js`** — Chart.js 4.4.7 UMD minified
  (~206KB), servido pelo próprio pod. Não é carregado via CDN por
  questões de air-gap, egress policy corporativa, CSP e pinning
  imutável. Para atualizar:

  ```bash
  scripts/openshift/update-chart.sh           # versão padrão no script
  scripts/openshift/update-chart.sh 4.5.0     # versão específica
  ```

  Decisão documentada em
  [`docs/adr/ADR-002-statistics-dashboard.md`](docs/adr/ADR-002-statistics-dashboard.md).

---

## Deploy OpenShift

Ver [`k8s/README.md`](k8s/README.md) para procedimento completo.

```bash
# 1. Preencher secret do ambiente
cp k8s/base/secret.env.example k8s/overlays/dev/secret.env
vim k8s/overlays/dev/secret.env

# 2. Aplicar
oc apply -k k8s/overlays/dev

# 3. Monitorar
oc get pod,route -n lab-arquitetura -l app.kubernetes.io/name=extract-documents
```

Build da imagem:

```bash
podman build --platform linux/amd64 \
  -t quay-corp.orizon.com.br/ocpdh_lab-arquitetura/extract-documents:v4-multi-schema .
podman push quay-corp.orizon.com.br/ocpdh_lab-arquitetura/extract-documents:v4-multi-schema
```

---

## API Gateway (3scale)

Ver [`threescale/README.md`](threescale/README.md). O 3scale expõe a API REST
para sistemas externos (M2M) com rate limiting, throttling e validação de token
OIDC. O ArgoCD `ApplicationSet` ([`threescale/argocd/`](threescale/argocd/))
sincroniza os CRs por ambiente.

---

## Multi-schema

Schemas são definidos em runtime (via UI `/schemas` ou API `POST /api/schemas`)
e persistidos em Redis. Cada schema contém:

- `name` (slug), `display_name`, `description`
- `prompt_template` com placeholders `{DOCUMENT_TEXT}` e `{JSON_SCHEMA}`
- `json_schema` — estrutura JSON esperada
- `classification_hints` — palavras-chave para classificacao automatica de documentos
- `is_health` (bool, default `false`) — gate para Text Analytics for Health (TA4H)

Schema default `tiss-medico` é semeado na primeira inicialização com
`is_health=true`.

### Gate `is_health` (FinOps + privacidade)

O TA4H (`USE_HEALTH_ANALYTICS=true`) só enriquece o OCR com entidades
médicas quando o schema resolvido tem `is_health=true`. Schemas
administrativos (`cpf-comprovante`, `rg-identidade`, etc.) devem manter
`is_health=false` — evita custo (~US$ 5/1k records) e inferências
médicas indevidas em PII não-clínico. O contador
`ta4h.skipped{reason="not_health"}` em Application Insights quantifica
economia em produção. Schemas legados (pre-campo) carregam `false` por
backward-compat via `ExtractionSchema.from_json`.

Migração Redis idempotente para schemas pré-existentes:

```bash
# dry-run (default) — só imprime o plano
python scripts/migrations/2026-04-is-health.py

# aplicar — adiciona is_health=false a schemas sem a chave,
# promove tiss-medico para is_health=true
python scripts/migrations/2026-04-is-health.py --apply
```

### Classificacao automatica de documentos

Quando `schema=auto`, o pipeline classifica o tipo do documento antes da
extracao via estrategia hibrida keyword + LLM. Endpoint dedicado
`POST /api/classify` permite classificacao sem custo de extracao.

- **Keyword fast-path**: ~10ms, custo zero (usa `classification_hints` do schema)
- **LLM classification**: ~2-5s, ~R$ 0.002-0.004/doc (quando keywords sao ambiguas)
- **Cache Redis**: documentos re-submetidos nao pagam custo (TTL 1h)
- **Override manual**: `schema=tiss-medico` pula a classificacao completamente

### Feedback loop + qualidade

Classificacoes automaticas podem ser confirmadas ou corrigidas pelo usuario,
alimentando metricas de qualidade e um dataset de treinamento (LGPD-safe):

- `POST /api/classifications/{id}/feedback` — confirma ou corrige
- `GET /api/classifications/quality` — acuracia observada, breakdown por metodo
- `GET /api/classifications/export` — exporta feedbacks como JSON ou CSV (sem texto OCR)
- `GET /api/schemas/keyword-analysis` — eficacia dos hints por schema

### Sugestao automatica de schemas

O sistema detecta lacunas (documentos com baixa confidence) e propoe novos
schemas automaticamente via LLM meta-analise:

- `GET /api/schemas/gaps` — clusters de documentos nao cobertos
- `POST /api/schemas/suggest` — envia documento-exemplo, recebe schema sugerido
  (json_schema, prompt_template, classification_hints). Nunca salva automaticamente.

---

## Modelos LLM — cascata validada

Benchmark (351 chamadas, 39 docs, zero erros):

| #   | Modelo              | Paridade | Latência |
| --- | ------------------- | -------- | -------- |
| 1   | Mistral Large 3     | 86.12%   | 17.0s    |
| 2   | GPT-4.1 (temp=0.0)  | 85.97%   | 15.6s    |
| 3   | Mistral Medium 2505 | 85.22%   | 14.1s    |

Config per-model automática (temperatura otimizada por modelo). Ver
[`docs/MODEL_BENCHMARK.md`](docs/MODEL_BENCHMARK.md).

---

## Documentação

- [Plano de classificacao de documentos](docs/plans/DOCUMENT_CLASSIFICATION_PLAN.md)
- [Plano de perfis de acesso + Jira Service Desk](docs/plans/ACCESS_PROFILES_PLAN.md)
- [Plano de Tesseract OCR na cascata](docs/plans/TESSERACT_OCR_PLAN.md)
- [Estudo de viabilidade do Tesseract (FinOps-driven)](docs/plans/TESSERACT_FEASIBILITY_STUDY.md)
- [Plano de migração AWS → Azure](docs/AZURE_MIGRATION_PLAN.md)
- [Relatório de paridade](docs/PARITY_REPORT.md)
- [Benchmark de modelos](docs/MODEL_BENCHMARK.md)
- [Arquitetura Azure](docs/ARCHITECTURE.md)
- [Guias de setup Azure](docs/azure/)
- [Deploy Kubernetes/OpenShift](k8s/README.md)
- [API Gateway 3scale](threescale/README.md)

---

## Licença

MIT — ver [`LICENSE`](LICENSE). Copyright original preservado de
`franciscojunqueira/bedrock-data-extractor`.
