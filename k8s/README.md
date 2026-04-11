# Kustomize — Deploy OpenShift

Manifests declarativos para `extract-documents` no OpenShift da Orizon.

## Estrutura

```
k8s/
├── base/                       # manifests comuns a todos os ambientes
│   ├── deployment.yaml         # app + sidecar Redis (Recreate, Istio off)
│   ├── service.yaml            # ClusterIP 80 -> 8000
│   ├── route.yaml              # edge TLS, 120s timeout
│   ├── pvc-redis.yaml          # 1Gi RWO (thin-csi default)
│   ├── secret.env.example      # template das envs (Azure/OIDC/Redis)
│   └── kustomization.yaml
└── overlays/
    ├── dev/                    # namespace lab-arquitetura
    ├── hml/                    # placeholder homologacao
    └── prd/                    # placeholder producao
```

Cada overlay sobrescreve: `namespace`, `image tag`, `route host`, `replicas`,
`resources` e gera o `Secret` via `secretGenerator`.

## Pre-requisitos

- `oc` logado no cluster (`oc whoami`)
- Permissao no namespace alvo (criar `Deployment`, `Service`, `Route`, `PVC`, `Secret`)
- Imagem ja publicada em `quay-corp.orizon.com.br/ocpdh_lab-arquitetura/extract-documents:<tag>`
- Imagem Redis mirror em `quay-corp.orizon.com.br/ocpdh_lab-arquitetura/redis:7-alpine`
  (Docker Hub nao e alcancavel do cluster)

## Gerar o secret por ambiente

O secret **nao vai pro git**. Cada dev/operador cria o seu localmente:

```bash
cd k8s/overlays/dev
cp ../../base/secret.env.example secret.env
vim secret.env   # preencher Azure keys, OIDC secret, etc.
```

O `secretGenerator` no `kustomization.yaml` do overlay gera um `Secret`
chamado `extract-documents` a partir desse arquivo, montado em
`/app/.env` no pod.

## Build (dry-run)

```bash
# validar manifests sem aplicar
oc kustomize k8s/overlays/dev

# diff contra cluster (requer oc >= 4.10)
oc diff -k k8s/overlays/dev
```

## Apply

```bash
# dev
oc apply -k k8s/overlays/dev

# hml
oc apply -k k8s/overlays/hml

# prd
oc apply -k k8s/overlays/prd
```

Na primeira aplicacao o `PVC` e provisionado pelo storage class default
(`thin-csi`). Verificar:

```bash
oc get pvc,pod,route -n lab-arquitetura -l app.kubernetes.io/name=extract-documents
oc logs -f deploy/extract-documents -c extract-documents
oc logs -f deploy/extract-documents -c redis
```

## Atualizar versao da imagem

Editar `newTag` no overlay e reaplicar:

```bash
# k8s/overlays/dev/kustomization.yaml
images:
  - name: quay-corp.orizon.com.br/ocpdh_lab-arquitetura/extract-documents
    newTag: v5-nova-feature     # <- alterar

oc apply -k k8s/overlays/dev
```

Ou via `oc set image` (mais rapido, nao persiste no git):

```bash
oc set image deployment/extract-documents \
  extract-documents=quay-corp.orizon.com.br/ocpdh_lab-arquitetura/extract-documents:v5-nova-feature \
  -n lab-arquitetura
```

## Pontos de atencao

- **Strategy Recreate**: o PVC Redis e `ReadWriteOnce`, entao rolling
  update causa `Multi-Attach error`. Por isso deployment usa `Recreate`.
  Custo: ~30s de downtime em cada deploy.
- **Istio desabilitado**: `sidecar.istio.io/inject: "false"` e obrigatorio.
  Com o sidecar ativo, chamadas HTTPS outbound para o RHSSO falham com
  `SSL record layer failure`.
- **Escalar horizontalmente em prd**: trocar para Redis externo (Azure
  Cache for Redis) ou usar StorageClass RWX antes de aumentar replicas.
- **Downward API**: `NAMESPACE` e `APP_VERSION` sao injetados automaticamente
  no container a partir de `metadata.namespace` e da label
  `app.kubernetes.io/version` — nao precisam ir no secret.

## Migracao do deploy manual (legado)

O ambiente `lab-arquitetura` foi criado originalmente via `oc apply` /
`oc patch` direto. Para adotar kustomize sem recriar recursos:

```bash
# 1) anotar recursos existentes como gerenciados por kustomize
oc annotate deployment/extract-documents \
  app.kubernetes.io/managed-by=kustomize --overwrite -n lab-arquitetura
oc annotate svc/extract-documents \
  app.kubernetes.io/managed-by=kustomize --overwrite -n lab-arquitetura
oc annotate route/extract-documents-route \
  app.kubernetes.io/managed-by=kustomize --overwrite -n lab-arquitetura
oc annotate pvc/extract-documents-redis-pvc \
  app.kubernetes.io/managed-by=kustomize --overwrite -n lab-arquitetura

# 2) diff para conferir divergencias
oc diff -k k8s/overlays/dev

# 3) aplicar (vai reconciliar o que mudou)
oc apply -k k8s/overlays/dev
```
