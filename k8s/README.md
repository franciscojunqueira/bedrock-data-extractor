# OpenShift — Infraestrutura e Deploy

Manifests declarativos e scripts de automacao para o `document-extractor`
no OpenShift corporativo da Orizon.

## Arquitetura no cluster

```
                        Internet / VPN
                              |
                    +---------v----------+
                    |   3scale APIcast   |  <-- clientes API (bearer token)
                    +--------+-----------+
                             |
     +----------+    +-------v--------+    +-----------+
     |  RHSSO   |<-->|   Route (TLS)  |<-->| Web users |
     | Keycloak |    +-------+--------+    | (browser) |
     +----------+            |
                    +--------v---------+
                    |   Service        |
                    |   :80 -> :8000   |
                    +--------+---------+
                             |
              +--------------+--------------+
              |                             |
     +--------v---------+         +--------v---------+
     |  Pod (app)       |         |  Pod (app)       |  <- RollingUpdate
     |  extract-docs    |         |  extract-docs    |
     +--------+---------+         +------------------+
              |
     +--------v---------+    +------------------+
     | Service redis    |    | OBC (Ceph RGW)   |
     | :6379            |    | S3 bucket PDFs   |
     +--------+---------+    +------------------+
              |
     +--------v---------+
     | StatefulSet       |
     | redis-extract     |
     | PVC 1Gi RWO       |
     +-------------------+
```

**Componentes principais:**

| Componente | Tipo | Descricao |
|---|---|---|
| `extract-documents` | Deployment | App Python (FastAPI), porta 8000 |
| `redis-extract` | StatefulSet | Redis standalone, porta 6379 |
| `extract-documents-service` | Service | ClusterIP, 80 -> 8000 |
| `redis-extract` | Service (headless) | ClusterIP, 6379 |
| `extract-documents-route` | Route | Edge TLS, timeout 120s |
| `extract-documents-pdfs` | ObjectBucketClaim | S3 (Ceph RGW) para PDFs async |

## Estrutura de diretorios

```
k8s/
├── base/                            # manifests comuns a todos os ambientes
│   ├── deployment.yaml              # app container, RollingUpdate
│   ├── redis.yaml                   # StatefulSet + Service standalone
│   ├── service.yaml                 # ClusterIP 80 -> 8000 + 8000 direto
│   ├── route.yaml                   # edge TLS, 120s timeout
│   ├── objectbucketclaim.yaml       # S3 bucket (Ceph RGW) para PDFs
│   ├── pvc-redis.yaml               # PVC legado (nao mais usado)
│   ├── secret.env.example           # template das envs (Azure/OIDC/Redis)
│   └── kustomization.yaml
├── overlays/
│   ├── dev/                         # namespace lab-arquitetura
│   ├── hml/                         # homologacao
│   └── prd/                         # producao (Datadog, replicas, resources)
└── samples/
    └── async-client-demo.yaml       # cliente webhook para testes e2e
```

Cada overlay sobrescreve: `namespace`, `image tag`, `route host`, `replicas`,
`resources` e gera o `Secret` via `secretGenerator`.

## Labels padronizados

**Todos** os recursos do projeto no OpenShift seguem o padrao de labels
[Kubernetes recommended labels](https://kubernetes.io/docs/concepts/overview/working-with-objects/common-labels/).
A label `app.kubernetes.io/part-of=document-extractor` e o denominador
comum que permite listar **tudo** do projeto em um namespace:

```bash
oc get all,secret,configmap,pvc,route,obc \
  -l app.kubernetes.io/part-of=document-extractor
```

### Schema de labels

| Label | Valores usados | Descricao |
|---|---|---|
| `app.kubernetes.io/name` | `extract-documents`, `redis-extract`, `async-client-demo` | Identifica o componente |
| `app.kubernetes.io/component` | `api`, `redis`, `storage`, `demo`, `observability` | Papel funcional |
| `app.kubernetes.io/part-of` | `document-extractor` | **Sempre presente** — agrupa o projeto |
| `app.kubernetes.io/managed-by` | `kustomize`, `script` | Quem criou o recurso |
| `app.kubernetes.io/instance` | `extract-documents-dev`, `-hml`, `-prd` | Overlay (adicionado pelo kustomize) |
| `app.kubernetes.io/version` | `v11-chartfix`, etc. | Tag da imagem (via overlay) |

### Recursos YAML (k8s/)

| Recurso | `name` | `component` | `managed-by` |
|---|---|---|---|
| Deployment `extract-documents` | extract-documents | api | kustomize |
| Service `extract-documents-service` | extract-documents | api | kustomize |
| Route `extract-documents-route` | extract-documents | api | kustomize |
| StatefulSet `redis-extract` | redis-extract | redis | kustomize |
| Service `redis-extract` | redis-extract | redis | kustomize |
| PVC `extract-documents-redis-pvc` | extract-documents | redis | kustomize |
| OBC `extract-documents-pdfs` | extract-documents | storage | kustomize |
| Deployment `async-client-demo` | async-client-demo | demo | script |
| Service `async-client-demo` | async-client-demo | demo | script |
| ConfigMap `async-client-demo-script` | async-client-demo | demo | script |

### Recursos dinamicos (criados por scripts)

Os scripts `deploy-openshift.sh` e `deploy-demo-client.sh` criam Secrets
e ConfigMaps via `oc create`. Apos a criacao, aplicam labels via `oc label`:

| Recurso | Script | `name` | `component` |
|---|---|---|---|
| Secret `datadog-creds` | deploy-openshift.sh | extract-documents | observability |
| Secret `async-client-demo-creds` | deploy-demo-client.sh | async-client-demo | demo |
| ConfigMap `async-client-demo-script` | deploy-demo-client.sh | async-client-demo | demo |
| ConfigMap `async-client-demo-pdf` | deploy-demo-client.sh | async-client-demo | demo |

### Consultas uteis

```bash
# Todos os recursos do projeto
oc get all,secret,configmap,pvc,route,obc \
  -l app.kubernetes.io/part-of=document-extractor

# Apenas a API
oc get all -l app.kubernetes.io/component=api

# Apenas Redis
oc get all,pvc -l app.kubernetes.io/component=redis

# Apenas recursos do demo
oc get all,secret,configmap -l app.kubernetes.io/component=demo

# Recursos criados por scripts (vs kustomize)
oc get all,secret,configmap -l app.kubernetes.io/managed-by=script
```

## Pre-requisitos

- `oc` logado no cluster (`oc whoami`)
- Permissao no namespace alvo (criar Deployment, StatefulSet, Service, Route, PVC, Secret, OBC)
- Imagem app publicada em `quay-corp.orizon.com.br/ocpdh_lab-arquitetura/extract-documents:<tag>`
- Imagem Redis em `quay-corp.orizon.com.br/ocpdh_lab-arquitetura/redis:7-alpine`
  (Docker Hub nao e alcancavel do cluster)

## Deploy

### Via kustomize (declarativo)

```bash
# Criar secret por ambiente (nao vai pro git)
cd k8s/overlays/dev
cp ../../base/secret.env.example secret.env
vim secret.env   # preencher Azure keys, OIDC secret, etc.

# Validar
oc kustomize k8s/overlays/dev
oc diff -k k8s/overlays/dev

# Aplicar
oc apply -k k8s/overlays/dev
```

### Via scripts (imperativo — usado no dia a dia)

```bash
# Build + push da imagem
./scripts/openshift/build-push.sh v12-minha-feature

# Deploy (completo, com env vars, labels, rollout)
./scripts/openshift/deploy.sh dev v12-minha-feature

# Deploy + cliente demo e2e
./scripts/openshift/deploy.sh dev v12-minha-feature --with-demo
```

### Atualizar apenas a imagem (rapido)

```bash
oc set image deployment/extract-documents \
  extract-documents=quay-corp.orizon.com.br/ocpdh_lab-arquitetura/extract-documents:v12-minha-feature

oc rollout status deployment/extract-documents
```

## Estrategia de deploy

| Componente | Strategy | Motivo |
|---|---|---|
| Deployment `extract-documents` | **RollingUpdate** (maxSurge: 1, maxUnavailable: 0) | Zero downtime |
| StatefulSet `redis-extract` | **RollingUpdate** (default) | PVC e do StatefulSet, sem conflito |

O Redis foi separado do pod da aplicacao (antes era sidecar) para permitir
escalar horizontalmente a aplicacao sem conflito de PVC RWO. Todos os pods
da aplicacao apontam para `redis://redis-extract:6379`.

## Testes de carga e demo

### Load test (sync, multi-client)

Envia arquivos de `tests/regression/inputs/` distribuidos entre os clients
3scale configurados:

```bash
# Configurar credenciais (uma vez)
cp .env.loadtest.example .env.loadtest
vim .env.loadtest

# Executar
./scripts/testing/load-test.sh                # todos os arquivos, 4 paralelos
./scripts/testing/load-test.sh -c 8 -n 30    # 8 paralelos, primeiros 30 arquivos
```

### Cliente demo async (webhook callback)

Pod que roda no cluster, submete PDFs via async API e recebe callback:

```bash
# Deploy
./scripts/openshift/deploy-demo-client.sh

# Deploy + acompanhar logs
./scripts/openshift/deploy-demo-client.sh --logs

# Remover
./scripts/openshift/deploy-demo-client.sh --teardown
```

Detalhes em [samples/README.md](samples/README.md).

## Pontos de atencao

- **Istio desabilitado**: `sidecar.istio.io/inject: "false"` e obrigatorio.
  Com o sidecar ativo, chamadas HTTPS outbound para o RHSSO falham com
  `SSL record layer failure`.
- **Timezone**: todos os pods usam `TZ=America/Sao_Paulo` para que
  timestamps nos dashboards e logs correspondam ao horario local.
- **Downward API**: `NAMESPACE` e `APP_VERSION` sao injetados automaticamente
  no container via `metadata.namespace` e label `app.kubernetes.io/version`.
- **Datadog**: labels e env vars do Datadog sao aplicados **apenas em prd**
  (cluster ocppr tem DaemonSet do DD Agent; ocpdh nao).
- **OIDC/RHSSO**: autenticacao web via Authorization Code (BFF) e API via
  Bearer token (client_credentials). Claims customizados (ex: `department`)
  configurados via mappers no Keycloak.
