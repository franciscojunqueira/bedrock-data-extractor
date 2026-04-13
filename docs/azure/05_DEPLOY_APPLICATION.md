# Deploy da Aplicação — DEPRECATED

> **Este guia foi descontinuado em 2026-04.**
>
> O caminho original do plano Fase 5 previa empacotar a aplicação em Azure
> Container Apps consumindo imagens do Azure Container Registry. Esse
> caminho foi **abandonado** — a decisão operacional é rodar no OpenShift
> `lab-arquitetura` (cluster `ocpdh`), consumindo a imagem direto do
> `quay-corp.orizon.com.br/ocpdh_lab-arquitetura/extract-documents`.
>
> Os recursos Azure Container Registry e Container Apps Environment foram
> **removidos do Bicep** ([infra/azure/main.bicep](../../infra/azure/main.bicep))
> e **destruídos na subscription** sandbox. A aplicação continua
> consumindo as APIs Azure AI (Document Intelligence, Vision, Language,
> Foundry) normalmente — apenas não é hospedada dentro do Azure.

## Caminho de deploy atual

### Build da imagem (local, com podman em Mac ARM)

```bash
./scripts/openshift/build-push.sh v5-async-hybrid
```

Detalhes em [scripts/openshift/build-push.sh](../../scripts/openshift/build-push.sh). Faz
`podman build --platform=linux/amd64` e push para
`quay-corp.orizon.com.br/ocpdh_lab-arquitetura/extract-documents:<tag>`.

### Deploy no OpenShift

```bash
./scripts/openshift/deploy.sh dev v5-async-hybrid
```

Detalhes em [scripts/openshift/deploy.sh](../../scripts/openshift/deploy.sh).
Aplica envFrom do OBC (bucket ODF), env vars async, labels/annotations
Datadog (só em prd) e faz rollout da nova imagem.

### Arquitetura atual

Veja o diagrama conceitual em [app/templates/about.html](../../app/templates/about.html)
(visível em `/sobre` após login OIDC no dev portal) e
[docs/ARCHITECTURE.md](../ARCHITECTURE.md) para o texto completo.

### Histórico

Se for necessário retomar o caminho Container Apps no futuro, recuperar
via git history:

```bash
git log --all --full-history -- scripts/azure_deploy_app.sh
git show <sha>:scripts/azure_deploy_app.sh
git show <sha>:infra/azure/main.bicep  # antes da remoção do ACR/CAE
```

Os recursos removidos:

- `Microsoft.ContainerRegistry/registries` (ACR Basic)
- `Microsoft.App/managedEnvironments` (Container Apps Environment)
- Role assignment `miAcrRole` (ACR Pull para a managed identity)
- Outputs `acrLoginServer`, `acrName`, `containerAppEnvId`, `containerAppEnvName`
