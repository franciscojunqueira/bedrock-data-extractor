---
name: finops-snapshot
description: Imprime no terminal um mini-dashboard FinOps consolidado (LLM por tier + Azure MTD + Redis stats + APIM requests) e salva snapshot markdown em docs/finops/. Config via .claude/project.env (FINOPS_APP_URL, FINOPS_RG_PREFIX, FINOPS_REDIS_LABEL, etc). Invoque com /finops-snapshot ou pedindo "me mostra o custo atual".
disable-model-invocation: true
---

# finops-snapshot

Skill user-only. Executa [scripts/finops/snapshot.sh](../../scripts/finops/snapshot.sh) e reporta o output.

## Uso

```bash
/finops-snapshot                     # env=sandbox por default
/finops-snapshot sandbox             # idem
/finops-snapshot dev                 # env Produtos Orizon DEV (requer Cost Reader)
/finops-snapshot sandbox --skip-redis   # sem oc exec
/finops-snapshot sandbox --compare 2026-03-18   # carrega snapshot anterior (MoM)
/finops-snapshot sandbox --no-save   # só imprime, não salva
```

Output: bloco de ~15 linhas em stdout + arquivo `docs/finops/snapshot-YYYY-MM-DD-<env>.md` (a não ser que `--no-save`).

## Quando invocar (autônomo)

Se o usuário pedir "quanto tá custando", "me mostra o FinOps", "comparação de custo", rode a skill com `--env sandbox` e, se houver snapshot anterior em `docs/finops/`, use `--compare` com a data do mais recente.

Não sugira a skill em toda conversa — só quando explicitamente pedido ou em review de sprint / retro.

## Fontes agregadas

| Fonte | Origem | Observação |
|-------|--------|------------|
| **LLM 30d por tier** | `curl $APP_URL/api/finops/spend-by-tier` | Reusa endpoint existente ([app/main.py:480](../../app/main.py#L480)) + `cost_tracker.spend_by_tier` |
| **Azure MTD top 5** | `az consumption usage list` | Em subs Free/Sponsorship retorna null → seção mostra "N/A" |
| **Redis** | `oc exec deploy/redis -- redis-cli INFO` | Hit rate, memória, evictions |
| **APIM MTD** | `az monitor metrics list` | Só se há APIM no RG `rg-pdfhealth-<env>` |

Tudo com **graceful degrade**: se qualquer fonte falha, a seção correspondente mostra "N/A (motivo)" e o resto continua.

## Configuração por projeto (`.claude/project.env`)

O script lê o arquivo `.claude/project.env` do repo atual (se existir). Variáveis suportadas:

| Env var | Descrição | Default |
|---------|-----------|---------|
| `FINOPS_APP_URL` | Base URL do app FastAPI/Flask que expõe o endpoint LLM cost | `http://localhost:8000` |
| `FINOPS_FINOPS_ENDPOINT` | Path do endpoint | `/api/finops/spend-by-tier` |
| `FINOPS_RG_PREFIX` | Prefixo do resource group (`RG = <prefix><env>`) | `rg-` |
| `FINOPS_REDIS_LABEL` | Label selector do pod Redis | `app.kubernetes.io/name=redis` |
| `FINOPS_REDIS_NS_<ENV>` | Namespace Redis por env (SANDBOX/DEV/HML/PROD) | `lab-arquitetura` / `extract-documents-<env>` |

Sem project.env, defaults são genéricos e seções sem dado disponível viram `N/A`.

## Pré-requisitos

1. **Sempre**: `jq` instalado.
2. **LLM section**: app rodando em `$FINOPS_APP_URL` (ou passar `--app-url`). Se offline, seção vira N/A.
3. **Azure section**: `az login` em uma sub com Cost Reader. Default é a subscription ativa — não muda contexto. Combine com `/verify-azure <env>` se quiser garantia.
4. **Redis section**: `oc login` no cluster onde o pod redis do env vive (`ocpdh` para sandbox/dev/hml, `ocppr` para prd).
5. **APIM section**: RG `${FINOPS_RG_PREFIX}<env>` existir com recurso `Microsoft.ApiManagement/service`.

## Limitações conhecidas

- **Subscription Sandbox (Free/Sponsorship)**: `az consumption usage list` retorna `pretaxCost: null` — não há como agregar custo nessa sub. Use dev/staging/prd para cost real.
- **`costmanagement` extension não instalada**: poderia dar dados mais ricos em Sandbox, mas requer `az extension add --name costmanagement`. Hoje o script só usa `consumption` (built-in).
- **Multi-sub**: cada chamada é para UM env. Para consolidar todos: rode 4x, uma por env, ou script externo que chama em loop.
- **Sem alertas**: não dispara notificação se cost cruza threshold. Follow-up via `/schedule` + comparação MoM automática.

## Troubleshooting

| Sintoma | Causa | Fix |
|---------|-------|-----|
| `LLM: N/A (app não acessível)` | App local não rodando ou URL errada | Rode `make dev` ou passe `--app-url https://extract-documents-route-lab-arquitetura.apps.ocpdh.orizon.local` |
| `Azure MTD: N/A (cost data indisponível)` | Sub é Free/Sponsorship | Esperado na Sandbox; use env real quando rodar em produção |
| `Redis: skipped (oc exec falhou)` | oc não logado ou pod ausente | `oc login <cluster>` e verifique `oc get pods -n <ns>` |
| `APIM: N/A (sem APIM no RG)` | Nenhum APIM provisionado nesse env | Esperado em envs sem proxy Anthropic. Não é erro. |

## Referência

- Endpoint reusado: [app/main.py:480 api_finops_spend_by_tier](../../app/main.py#L480)
- Agregador backend: [app/cost_tracker.py:122 spend_by_tier](../../app/cost_tracker.py#L122)
- Pain point original: [roadmap/claude-code-automation-audit.md](../../roadmap/claude-code-automation-audit.md) §2 G8 (MP4).
