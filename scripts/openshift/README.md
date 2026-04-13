# scripts/openshift — Build, deploy e gestao OpenShift

Scripts para build de imagem, deploy no OpenShift e gestao de recursos
do cluster.

## Pre-requisitos

- `oc` logado no cluster (`oc whoami`)
- `podman` instalado e logado em `quay-corp.orizon.com.br`
- Namespace alvo acessivel (`lab-arquitetura`)

## Scripts

### build-push.sh

Build da imagem container e push para o registry corporativo.

```bash
./scripts/openshift/build-push.sh v12-minha-feature   # tag customizada
./scripts/openshift/build-push.sh                      # tag default
```

- Produz imagem `linux/amd64` mesmo em Apple Silicon (via `--platform`)
- Registry: `quay-corp.orizon.com.br/ocpdh_lab-arquitetura/extract-documents`
- Customizavel via env vars: `REGISTRY`, `ORG`, `IMAGE_NAME`

### deploy.sh

Deploy orquestrado da aplicacao no OpenShift (idempotente).

```bash
./scripts/openshift/deploy.sh dev v12-minha-feature              # deploy padrao
./scripts/openshift/deploy.sh dev v12-minha-feature --with-demo  # + cliente demo
```

Etapas:
1. Garante ObjectBucketClaim (ODF Ceph RGW)
2. Cria secret Datadog (somente prd)
3. Aplica env vars async + envFrom
4. Aplica labels/annotations Datadog (somente prd)
5. Troca imagem + aguarda rollout
6. Opcional: deploya `async-client-demo`

Todos os recursos criados dinamicamente recebem labels padronizadas
(`app.kubernetes.io/part-of=document-extractor`).

### deploy-demo-client.sh

Deploy dedicado do cliente webhook para testes E2E do fluxo async.

```bash
./scripts/openshift/deploy-demo-client.sh              # deploy
./scripts/openshift/deploy-demo-client.sh --logs       # deploy + logs
./scripts/openshift/deploy-demo-client.sh --teardown   # remover tudo
```

- Le credenciais de `.env.loadtest` (primeiro client da lista)
- Ou via env vars: `CLIENT_ID=... CLIENT_SECRET=... ./scripts/openshift/deploy-demo-client.sh`
- Cria: Secret, ConfigMaps (script + PDF), Deployment, Service
- Todos os recursos com labels padronizadas

### update-chart.sh

Vendoring do Chart.js para operacao air-gap.

```bash
./scripts/openshift/update-chart.sh         # default: v4.4.7
./scripts/openshift/update-chart.sh 4.5.0   # versao especifica
```

- Baixa `chart.umd.min.js` do CDN
- Valida tamanho e header
- Salva em `app/static/js/chart.umd.min.js`

## Fluxo tipico

```bash
./scripts/openshift/build-push.sh v12-feature    # 1. build + push
./scripts/openshift/deploy.sh dev v12-feature    # 2. deploy
```
