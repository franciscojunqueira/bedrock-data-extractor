# PDF Health Data Extractor

Extração automática de dados estruturados de documentos PDF (guias TISS, laudos,
solicitações e outros) usando Azure AI + LLM. Plataforma multi-schema: cadastre
novos formatos de extração em runtime, sem redeploy nem retreinamento.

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
```

Interface web: `http://localhost:8000/` · UI de schemas: `/schemas` · Sobre: `/sobre`

---

## Estrutura

```text
app/                  # Código FastAPI (providers, auth, extraction, schema store)
  templates/          # Jinja2 (base, index, schemas, about)
  static/             # Assets estáticos (logo Orizon)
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
```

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

Schema default `tiss-medico` é semeado na primeira inicialização.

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
