# 3scale — Config declarativa do pdf-extractor

Manifests declarativos da config 3scale (Product + Backend + Application Plan +
mapping rules + OIDC/RHSSO) para o `pdf-extractor`, reconciliados pelo
**3scale Operator** e deployados por **ArgoCD** nos ambientes dev, hml e prd.

## Estrutura

```
threescale/
├── base/                               # CRs comuns a todos os ambientes
│   ├── backend.yaml                    # capabilities.3scale.net/v1beta1/Backend
│   ├── product.yaml                    # capabilities.3scale.net/v1beta1/Product
│   ├── provider-account-secret.example.yaml
│   └── kustomization.yaml
├── overlays/
│   ├── dev/                            # tenant lab-arquitetura-dev
│   │   ├── kustomization.yaml
│   │   └── patch-oidc-issuer.example.yaml
│   ├── hml/                            # tenant hml (confirmar)
│   └── prd/                            # tenant prd (confirmar)
└── argocd/
    ├── appproject.yaml                 # AppProject pdf-extractor-3scale
    └── applicationset.yaml             # ApplicationSet (dev/hml/prd via list)
```

## Abordagem

**Caminho primario — 3scale Operator + ArgoCD.** As CRs `Product` e `Backend`
do Operator (`capabilities.3scale.net/v1beta1`) descrevem o estado desejado da
tenant 3scale. O Operator observa as CRs no cluster e sincroniza via Account
Management API com a tenant apontada por `providerAccountRef` (uma `Secret`
com `adminURL` + `token`). ArgoCD reconcilia as CRs a partir deste git via
`ApplicationSet` com generator `list` — um Application por ambiente.

**Caminho fallback — `scripts/3scale/apply.sh`.** Caso o 3scale Operator nao
esteja instalado em um ambiente, o mesmo estado desejado e aplicado
imperativamente via curl contra a Account Management API. O script e
idempotente (upsert de Product, Backend, mapping rules e plan) e parametrizado
por `scripts/3scale/env.<env>.sh`.

## Requisitos (caminho ArgoCD)

1. **3scale Operator** instalado no cluster alvo (qualquer namespace).
2. **Secret `threescale-provider-account`** em cada namespace
   (`threescale-config-{dev,hml,prd}`), com `adminURL` + `token` da tenant.
3. **ArgoCD** instalado em `argocd` namespace.
4. **ArgoCD Vault Plugin** (`avp`) ou SealedSecrets para injetar o
   `issuerEndpoint` do OIDC (contem credenciais do client Zync).

## Deploy — Caminho ArgoCD

```bash
# 1) Instalar AppProject e ApplicationSet no argocd
oc apply -f threescale/argocd/appproject.yaml
oc apply -f threescale/argocd/applicationset.yaml

# 2) Verificar as 3 Applications criadas
argocd app list | grep pdf-extractor-3scale
#  pdf-extractor-3scale-dev   (auto-sync + selfHeal)
#  pdf-extractor-3scale-hml   (auto-sync + selfHeal)
#  pdf-extractor-3scale-prd   (manual sync — aprovacao humana)

# 3) Sincronizar
argocd app sync pdf-extractor-3scale-dev
argocd app sync pdf-extractor-3scale-hml
argocd app sync pdf-extractor-3scale-prd    # manual, com janela deny por default
```

O Operator vai observar as CRs aplicadas nos namespaces `threescale-config-*`
e reconciliar com cada tenant.

### Secret OIDC via SealedSecret (recomendado)

```bash
# gerar SealedSecret com credencial do client Zync 3scale-admin
echo -n 'uYBX35jwXHyRfJGxJAVn9dqfr66NJjbf' | \
  kubeseal --raw --namespace threescale-config-dev --name threescale-oidc \
  > threescale/overlays/dev/oidc.sealed

# no kustomization.yaml do overlay, usar ESO/SealedSecret para materializar
# o valor e fazer replacement dentro do Product via kustomize replacements.
```

Para este repositorio, o caminho mais pragmatico e **ArgoCD Vault Plugin**:

```yaml
# no Product spec:
issuerEndpoint: <path:secret/3scale/dev/oidc#issuer_endpoint>
```

O `avp` resolve o placeholder a partir do Vault/ASM em tempo de sync.

## Deploy — Caminho Fallback (sem Operator)

```bash
# 1) preparar config do ambiente
cp scripts/3scale/env.example.sh scripts/3scale/env.dev.sh
vim scripts/3scale/env.dev.sh

# 2) dry-run — mostra diff com estado atual
./scripts/3scale/apply.sh dev plan

# 3) aplicar config (idempotente)
./scripts/3scale/apply.sh dev apply

# 4) promover sandbox -> production
./scripts/3scale/apply.sh dev promote

# 5) smoke test end-to-end (cria app de teste, pega token RHSSO, bate em /health)
./scripts/3scale/apply.sh dev test

# --- hml / prd analogos ---
./scripts/3scale/apply.sh hml apply && ./scripts/3scale/apply.sh hml promote
./scripts/3scale/apply.sh prd apply && ./scripts/3scale/apply.sh prd promote
```

Destruir (exige confirmacao explicita):

```bash
./scripts/3scale/apply.sh dev delete --yes
```

## Estado atual da config (espelhado do 3scale dev)

| Campo                | Valor                                                                                                          |
|----------------------|----------------------------------------------------------------------------------------------------------------|
| Product              | `pdf-extractor` / `pdf_extractor`                                                                              |
| Backend              | `pdf-extractor-backend` / `pdf_extractor_backend`                                                              |
| Auth                 | OIDC / Keycloak (RHSSO)                                                                                        |
| Issuer (dev)         | `https://sso-dev.orizon.com.br/auth/realms/lab-arquitetura`                                                    |
| Backend URL (dev)    | `https://extract-documents-route-lab-arquitetura.apps.ocpdh.orizon.local:443`                                  |
| Backend URL (hml)    | `https://extract-documents-hml.apps.ocpdh.orizon.local:443` *(placeholder)*                                    |
| Backend URL (prd)    | `https://extract-documents.apps.ocpdh.orizon.com.br:443` *(placeholder)*                                       |
| Application Plan     | `Basic` (published, free, auto-approve)                                                                        |
| Mapping rules        | `POST /api/extract`, `GET/POST /api/schemas`, `GET/PUT/DELETE /api/schemas/{name}`, `GET /health`              |
| Credentials location | headers (`Authorization: Bearer <JWT>`)                                                                        |
| JWT claim -> client  | `azp`                                                                                                          |

Os overlays hml/prd sao placeholders — confirmar com a Orizon:
1. Existem tenants 3scale separadas para hml/prd (ou e a mesma com outro namespace)?
2. Qual o hostname da Route `extract-documents` por ambiente?
3. Qual o realm RHSSO para hml/prd?

## Gitignored

Arquivos com credenciais reais:

- `threescale/**/patch-oidc-issuer.yaml`
- `threescale/**/provider-account-secret.yaml`
- `scripts/3scale/env.{dev,hml,prd}.sh`
