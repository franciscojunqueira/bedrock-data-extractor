# Configuração de RBAC e Identidade

Este guia amarra a Managed Identity aos serviços Cognitive, Key Vault e Storage. Tempo estimado: ~5 min.

## Pré-requisito

Infra + modelos provisionados ([01](01_PROVISION_INFRASTRUCTURE.md), [02](02_DEPLOY_FOUNDRY_MODELS.md)).

## Roles necessários

| Principal | Role | Escopo | Finalidade |
|---|---|---|---|
| Managed Identity | `Cognitive Services User` | Document Intelligence | Analisar documentos |
| Managed Identity | `Cognitive Services User` | Language Service | Health Analytics |
| Managed Identity | `Cognitive Services User` | Vision | OCR fallback |
| Managed Identity | `Cognitive Services OpenAI User` | Foundry account | Invocar Claude/GPT |
| Managed Identity | `Storage Blob Data Contributor` | Storage Account | Upload/delete blobs temporários |
| Managed Identity | `Key Vault Secrets User` | Key Vault | Ler secrets |
| Você (dev) | `Cognitive Services User` | todos acima | Dev local com `az login` |
| Você (dev) | `Key Vault Secrets Officer` | Key Vault | Escrever/rotacionar secrets |

## Automação

```bash
./scripts/azure_configure_rbac.sh dev
```

Esse script:
1. Resolve o `principalId` da Managed Identity e do usuário atual (`az ad signed-in-user show`)
2. Aplica todos os role assignments da tabela acima
3. Verifica propagação com retry (RBAC pode levar ~60s)
4. Imprime tabela confirmando cada role

## Verificação manual

```bash
az role assignment list \
  --assignee "$MI_PRINCIPAL_ID" \
  --all \
  -o table
```

Você deve ver ≥ 6 assignments.

## Teste de ponta a ponta

```bash
./scripts/azure_smoke_test.sh dev
```

Executa uma chamada real contra:
- Document Intelligence (PDF pequeno de teste)
- Language Health Analytics (texto médico em PT)
- Vision Read (PNG de teste)
- Foundry Claude Sonnet (prompt de extração mock)

Saída esperada:
```
✓ Document Intelligence: extraiu 247 chars
✓ Language Health: detectou 3 entidades
✓ Vision Read: 5 linhas
✓ Foundry Claude Sonnet: JSON válido
```

Se falhar por `403 Forbidden`, aguarde 60s e re-rode (propagação RBAC).

## Próximo passo

Com RBAC validado, siga para [04_LOCAL_DEVELOPMENT.md](04_LOCAL_DEVELOPMENT.md).
