---
name: verify-azure
description: Valida que a subscription Azure atual bate com o ambiente esperado (sandbox|dev|staging|prod) antes de rodar qualquer scripts/azure/*.sh. Mitiga pain point de SP/recurso criado em subscription errada.
disable-model-invocation: true
---

# verify-azure

Skill user-only — invoque com `/verify-azure <env>` antes de rodar qualquer script de provisionamento ou `az deployment` ad-hoc.

**Importante**: os envs Azure (`sandbox|dev|staging|prod`) são diferentes dos envs OpenShift (`sandbox|dev|hml|prd`) tratados pelos hooks de cluster. Este skill só cobre Azure.

## Uso

```
/verify-azure sandbox
/verify-azure dev
/verify-azure staging
/verify-azure prod
```

## Execução

Rode os passos abaixo em ordem e reporte o resultado consolidado em 3-5 linhas.

### 1. Validar env informado

Se o argumento não for um dos quatro (`sandbox|dev|staging|prod`), pare e reporte:

```
ERRO: env inválido "<X>". Use: sandbox | dev | staging | prod.
```

### 2. Verificar login Azure

```bash
az account show --query "{name:name,id:id,tenant:tenantId}" -o json
```

Se falhar (exit != 0 ou saída vazia), reporte:

```
ERRO: não autenticado no Azure. Rode: az login
```

Não avance para os próximos passos.

### 3. Validar subscription name contra o env

Mapeamento oficial (fonte: [scripts/azure/provision.sh:22-32](../../scripts/azure/provision.sh#L22-L32) e [docs/azure/README.md](../../docs/azure/README.md)):

| env     | subscription esperada |
|---------|-----------------------|
| sandbox | `Orizon-Sandbox`      |
| dev     | `Produtos Orizon`     |
| staging | `Produtos Orizon`     |
| prod    | `Produtos Orizon`     |

Pegue `name` do passo 2 e compare exato (case-sensitive) com a esperada.

Se não bater, reporte:

```
❌ Subscription atual: "<atual>"
   Esperada para env <env>: "<esperada>"
   Rode antes de continuar:
     az account set --subscription "<esperada>"
```

E pare — **não** tente rodar `az account set` (está bloqueado pela deny policy por design).

### 4. Validar RG esperado

```bash
az group show -n rg-pdfhealth-<env> --query name -o tsv
```

Três resultados possíveis:
- Retorna `rg-pdfhealth-<env>` → ✅ RG existe.
- Saída vazia + exit != 0 → RG ainda não provisionado; é OK se for primeira execução (warning, não erro).
- Erro de permissão → reporte como erro; operador precisa de Reader role nesse RG.

### 5. Output consolidado

Sucesso total:
```
✅ verify-azure OK para env <env>
   subscription: <name> (<id>)
   tenant:       <tenantId>
   resource group: rg-pdfhealth-<env> (existe)
```

Sucesso com RG ausente:
```
✅ verify-azure parcial para env <env>
   subscription: <name> OK
   resource group: rg-pdfhealth-<env> NÃO existe (provavelmente primeira execução — OK)
```

Falha:
```
❌ verify-azure falhou para env <env>
   <motivo específico + comando para corrigir>
```

## Por que não hook PreToolUse

Hooks bloqueiam tool calls individuais. `scripts/azure/provision.sh` é um orquestrador longo (dezenas de `az` calls internamente) — o hook não consegue validar "a sessão inteira antes de começar". Skill manual é a ferramenta certa: o operador roda `/verify-azure <env>` como **preflight** uma vez, antes de disparar o script.

## Limitações conhecidas

- Não valida tenant ID exato contra um valor esperado (tenant ID oficial da Orizon não está versionado no repo). Só imprime o tenant atual para inspeção humana.
- Não detecta se `MAX_ALLOWED_ENV` ou variáveis do operador contradizem o env. É validação defensiva pontual, não substituto para review de PR.
- Operadores com múltiplas subscriptions cadastradas podem precisar `az account list -o table` manualmente se o skill reportar mismatch.
