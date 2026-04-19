---
name: bicep-deploy
description: Padrão para deployments Bicep ad-hoc (um template fora do orquestrador provision.sh). Use scripts/azure/az-bicep.sh em vez de `az deployment group create` direto, para evitar warnings stderr contaminando o JSON e para ganhar retry automático do bug "content already consumed" (az CLI 2.76+).
---

# bicep-deploy

Skill visível para Claude e humano. Orienta o uso do wrapper [scripts/azure/az-bicep.sh](../../scripts/azure/az-bicep.sh) sempre que houver um deployment Bicep **ad-hoc** — ou seja, fora dos scripts orquestradores completos (`provision.sh`, `provision-anthropic-proxy.sh`), que já têm sua própria lógica.

## Regra

- **Não** chame `az deployment group create` diretamente em chats/scripts novos.
- **Use** `scripts/azure/az-bicep.sh deploy-group ...` — retorna JSON puro, espelha exit code, retenta automaticamente o bug conhecido.

## Exemplos

Deploy do proxy APIM em sandbox:

```bash
scripts/azure/az-bicep.sh deploy-group \
  -g rg-pdfhealth-sandbox \
  -f infra/azure/apim-anthropic-proxy.bicep \
  -p infra/azure/apim-anthropic-proxy.json \
  -n apim-proxy-$(date +%s)
```

Pipe direto em jq (prova de que stdout é JSON limpo):

```bash
scripts/azure/az-bicep.sh deploy-group -g <rg> -f <tpl> -p <params> -n <name> \
  | jq -r '.apimName.value'
```

Validate antes do deploy:

```bash
scripts/azure/az-bicep.sh validate \
  -g rg-pdfhealth-dev \
  -f infra/azure/main.bicep \
  -p infra/azure/main.parameters.dev.json
```

Consultar outputs de deployment anterior:

```bash
scripts/azure/az-bicep.sh show-outputs -g rg-pdfhealth-dev -n main-1
```

Debug (imprime tail do stderr mesmo em sucesso):

```bash
scripts/azure/az-bicep.sh --debug deploy-group -g ... -f ... -p ... -n ...
```

## Pré-requisitos

1. Rodar `/verify-azure <env>` antes, para confirmar que a subscription correta está ativa.
2. Estar logado via `az login`.
3. Ter permissão `Contributor` (ou equivalente) no resource group alvo.

## Quando NÃO usar este wrapper

- Dentro de `scripts/azure/provision.sh`: ele já tem seu próprio `deploy_bicep` helper com mesma lógica. Não duplique.
- Dentro de `scripts/azure/provision-anthropic-proxy.sh`: tem lógica própria com `python3` para parsing. Pode ser refatorado para usar o wrapper em commit futuro dedicado (fora de escopo desta skill).
- Para `az deployment sub create` ou `mg create` (subscription/management group scope): o wrapper cobre só `group` scope por ora.

## Referências

- Golden path original: [scripts/azure/provision.sh:141-184](../../scripts/azure/provision.sh#L141-L184) (`deploy_bicep`).
- Pain point documentado: [roadmap/claude-code-automation-audit.md](../../roadmap/claude-code-automation-audit.md) §2 G7.
