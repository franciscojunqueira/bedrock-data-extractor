# Deploy de Modelos no Microsoft Foundry

Este guia cria o Foundry project e faz deploy dos modelos Claude usados pela aplicação. Tempo estimado: ~10 min.

## Pré-requisito

Infraestrutura provisionada conforme [01_PROVISION_INFRASTRUCTURE.md](01_PROVISION_INFRASTRUCTURE.md), incluindo o resource group `-foundry` em East US 2.

## Modelos que serão deployados

| Modelo | Deployment name | Tipo | Uso no código |
|---|---|---|---|
| `claude-sonnet-4-6` | `claude-sonnet` | Global Standard | Modelo primário (equivalente a Bedrock Sonnet 4) |
| `claude-haiku-4-5` | `claude-haiku` | Global Standard | Fallback rápido/barato |
| `gpt-4.1` | `gpt-4-1` | Global Standard | Fallback GA (caso Claude preview instável) |

## Opção A — Automação

```bash
./scripts/azure_deploy_models.sh dev
```

O script:
1. Lê o `parameters.json` para descobrir o Foundry resource
2. Assina as ofertas de marketplace dos modelos Anthropic (necessário na primeira vez)
3. Cria deployments Global Standard para cada modelo
4. Atualiza o Key Vault com os deployment names
5. Imprime as URLs de inferência

## Opção B — Portal (visual)

1. Acesse https://ai.azure.com
2. Selecione o project `fp-bedrock-dev`
3. Menu lateral → **Model catalog**
4. Filtre por `anthropic` → selecione `claude-sonnet-4-6`
5. Clique **Deploy** → escolha **Global Standard**
6. Nome: `claude-sonnet`
7. Repita para `claude-haiku-4-5` (deployment name `claude-haiku`)
8. Repita para `gpt-4.1` (deployment name `gpt-4-1`)

## Opção C — Manual via CLI

```bash
# Subscribe ao marketplace (primeira vez apenas)
az cognitiveservices account deployment create \
  --name "$FOUNDRY_ACCOUNT" \
  --resource-group "$FOUNDRY_RG" \
  --deployment-name "claude-sonnet" \
  --model-name "claude-sonnet-4-6" \
  --model-version "1" \
  --model-format "Anthropic" \
  --sku-name "GlobalStandard" \
  --sku-capacity 1
```

## Teste rápido pós-deploy

```bash
./scripts/azure_test_foundry.sh dev
```

Saída esperada:
```
✓ claude-sonnet respondeu em 1.8s
✓ claude-haiku respondeu em 0.9s
✓ gpt-4-1 respondeu em 1.2s
```

Se alguma chamada falhar com 404, confirme:
- Deployment name exato (case-sensitive)
- Região do Foundry = East US 2
- Subscription tem Marketplace habilitado

## Coleta de valores para `.env.azure.dev`

O script de teste também escreve:

```bash
ANTHROPIC_FOUNDRY_RESOURCE=fh-bedrock-dev-eus2
FOUNDRY_MODELS=claude-sonnet,claude-haiku,gpt-4-1
FOUNDRY_PRIMARY_MODEL=claude-sonnet
AZURE_OPENAI_ENDPOINT=https://fh-bedrock-dev-eus2.openai.azure.com/
```

## Próximo passo

Com modelos prontos, siga para [03_CONFIGURE_RBAC.md](03_CONFIGURE_RBAC.md) para amarrar as permissões da Managed Identity.
