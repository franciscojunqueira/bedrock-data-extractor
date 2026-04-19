# Auditoria Claude Code — pdf-health-data-extractor

**Data**: 2026-04-18
**Branch**: `feature/is-health-flag`
**Escopo**: análise read-only do setup Claude Code + recomendações para reduzir fricção em 8 pain points reais.
**Base**: skill global `claude-automation-recommender` + contexto de [roadmap/handoff-prompts/05-claude-code-automation-audit.md](handoff-prompts/05-claude-code-automation-audit.md).

---

## Status de implementação

| Rec | Descrição | Status | Commit |
|-----|-----------|--------|--------|
| QW1 | Hook PreToolUse `check-oc-context` | ✅ done | `08b33f5` |
| QW2 | Sub-agent `deploy-orchestrator` | ✅ done | `08b33f5` |
| QW3 | Hook SessionStart `session-context` | ✅ done | `08b33f5` |
| QW4 | Skill `/verify-azure` | ✅ done | `6895dff` |
| QW5 | Wrapper `scripts/azure/az-bicep.sh` + skill `bicep-deploy` | ✅ done | `6895dff` |
| MP1 | GitLab MCP oficial → **descartado** (CE 17.7 incompatível). Substituído por `scripts/gitlab/open-mr.sh` + skill `/gitlab-mr` | ✅ done (alt) | `b275b9e` |
| MP2 | Sub-agent `secrets-rotation-auditor` | ❌ cancelado | — |
| MP3 | MCP Atlassian + `/open-jira-ticket` | ❌ cancelado (sem ticketing API-addressable conhecido) | — |
| MP4 | Skill `/finops-snapshot` + `scripts/finops/snapshot.sh` | ✅ done | `23947b4` |

6 de 9 recomendações implementadas. Seções detalhadas abaixo mantidas como referência histórica.

---

## 1. Inventário atual

| Categoria | Item | Localização | Observação |
|-----------|------|-------------|------------|
| MCP | `code-review-graph` (stdio via `uvx`) | [.mcp.json](../.mcp.json) | Knowledge graph Tree-sitter; auto-update via hook |
| MCP (plugin) | `microsoft-docs` (permission liberada) | [.claude/settings.local.json:24](../.claude/settings.local.json#L24) | Não aparece em `.mcp.json` — é plugin do marketplace |
| Hook (team) | `PostToolUse` Edit\|Write\|Bash → `code-review-graph update --skip-flows` (30s) | [.claude/settings.json:3-14](../.claude/settings.json#L3-L14) | Mantém grafo atualizado a cada edição |
| Hook (team) | `SessionStart` → `code-review-graph status` (10s) | [.claude/settings.json:15-26](../.claude/settings.json#L15-L26) | Printa contagem de nós/arestas no boot |
| Sub-agent | `azure-migration-executor` | [.claude/agents/azure-migration-executor.md](../.claude/agents/azure-migration-executor.md) | Executa `AZURE_MIGRATION_PLAN.md` fase a fase com checkpoints |
| Skill projeto | `debug-issue` | [.claude/skills/debug-issue.md](../.claude/skills/debug-issue.md) | Workflow de troubleshooting |
| Skill projeto | `explore-codebase` | [.claude/skills/explore-codebase.md](../.claude/skills/explore-codebase.md) | Prefere `code-review-graph` sobre grep |
| Skill projeto | `refactor-safely` | [.claude/skills/refactor-safely.md](../.claude/skills/refactor-safely.md) | Refactor com testes |
| Skill projeto | `review-changes` | [.claude/skills/review-changes.md](../.claude/skills/review-changes.md) | Análise de diff antes de commit |
| Permissions allow | git, gh, kubectl, kustomize, az, aws, helm, argocd, docker, terraform, python, make, jq, yq, Edit, Write | [.claude/settings.local.json:3-26](../.claude/settings.local.json#L3-L26) | Amplo mas com denies destrutivas |
| Permissions deny | `rm -rf`, `git push --force`, `git reset --hard`, `kubectl delete:*`, `az group delete:*`, `az account:*`, `terraform destroy:*`, `docker system prune:*` | [.claude/settings.local.json:27-38](../.claude/settings.local.json#L27-L38) | `az account:*` deny é agressivo — impede leitura de contexto (ver Gap G2) |

**Cobertura**: ótimo nos eixos *contexto de código* (grafo) e *migração Azure* (sub-agent). Vazio em: *validação de contexto de deploy*, *integração com sistemas corporativos* (Jira/GitLab), *ciclo build/deploy*, *observabilidade de custos e secrets*.

---

## 2. Gaps identificados (priorizados por impacto × esforço)

| # | Gap | Pain point | Impacto | Esforço | Prioridade |
|---|-----|-----------|---------|---------|-----------|
| G1 | Nenhuma validação automática de contexto `oc`/`kubectl` antes de `apply` | #1 Cluster mistake | **Alto** (risco prd) | Baixo (hook PreToolUse) | 🔴 P0 |
| G2 | Deny `az account:*` impede Claude de **ler** subscription corrente; sem guarda para drift | #2 Azure drift | **Alto** (tenant errado) | Baixo (ajuste deny + hook) | 🔴 P0 |
| G3 | Ciclo build→push→deploy repetitivo 4×/sessão sem orquestração | #3 Build loop | **Médio-alto** (tempo) | Médio (slash command) | 🟡 P1 |
| G4 | Tickets Jira Service Desk escritos à mão em `.md` e colados manualmente | #4 Jira SD | **Médio** (bloqueios de time) | Alto (MCP + licença) | 🟠 P2 |
| G5 | `gitlab` remote sem ferramenta nativa — MRs abertos por API manual | #5 GitLab MRs | **Médio** (duplica fluxo github) | Médio (MCP ou slash) | 🟡 P1 |
| G6 | SP credentials expiram em 1 ano sem warning no projeto | #6 Secrets rotation | **Alto** (pode travar prd) | Médio (hook + schedule) | 🟡 P1 |
| G7 | `az deployment group create` contamina JSON com stderr warnings | #7 Bicep cycle | **Baixo** (cosmético mas atrapalha parsing) | Baixo (wrapper) | 🟢 P3 |
| G8 | FinOps metrics (Azure Cost, Redis) só em dashboards externos | #8 FinOps | **Médio** (visibilidade semanal) | Médio-alto (MCP + custom) | 🟠 P2 |

---

## 3. Recomendações — Quick wins (< 1h setup cada)

### QW1 — Hook `PreToolUse` de validação de contexto OpenShift

**Tipo**: hook local (`.claude/settings.json`)
**Pain point**: #1 Cluster context mistake
**Efeito**: antes de qualquer `oc apply`, `kubectl apply`, `oc rollout`, `kustomize build | oc apply`, o hook roda `oc config current-context` e **bloqueia** se o contexto não bate com o overlay alvo no comando (ex.: comando contém `overlays/prd` mas contexto é `ocpdh`).

**Como configurar** — adicionar em [.claude/settings.json](../.claude/settings.json):

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash",
        "hooks": [
          {
            "type": "command",
            "command": ".claude/hooks/check-oc-context.sh",
            "timeout": 5
          }
        ]
      }
    ]
  }
}
```

E criar `.claude/hooks/check-oc-context.sh`:

```bash
#!/usr/bin/env bash
# Lê o comando via stdin JSON (formato Claude Code hook)
input=$(cat)
cmd=$(echo "$input" | jq -r '.tool_input.command // empty')

# Só age em comandos de deploy
if ! echo "$cmd" | grep -qE '(oc apply|kubectl apply|oc rollout|oc delete|kubectl delete)'; then
  exit 0
fi

ctx=$(oc config current-context 2>/dev/null || echo "none")

# Se overlay prd/hml no comando mas contexto lab → block
if echo "$cmd" | grep -qE 'overlays/(prd|hml)' && ! echo "$ctx" | grep -qE '(ocppr|ocphml)'; then
  echo "BLOCKED: comando aponta para prd/hml mas oc context é $ctx" >&2
  exit 2
fi
# Simétrico: overlay sandbox/dev com contexto prd
if echo "$cmd" | grep -qE 'overlays/(sandbox|dev)' && echo "$ctx" | grep -qE 'ocppr'; then
  echo "BLOCKED: comando aponta para sandbox/dev mas oc context é $ctx (prd)" >&2
  exit 2
fi
exit 0
```

**Esforço**: 20-30 min (escrever + testar com comandos reais dos 4 overlays).
**Dependências**: `oc` CLI no PATH (já está); `jq` (já permissão liberada).

---

### QW2 — Sub-agent `deploy-orchestrator` para ciclo build→push→deploy

**Tipo**: sub-agent (`.claude/agents/deploy-orchestrator.md`)
**Pain point**: #3 Build loop repetitivo
**Efeito**: um único comando `Agent(subagent_type="deploy-orchestrator", prompt="sandbox, tag v0.3.2")` roda a sequência completa: `podman build → push → yq no overlay tag → oc apply -k → oc rollout status`. Reporta só o resumo final.

**Como configurar** — criar `.claude/agents/deploy-orchestrator.md`:

```markdown
---
name: deploy-orchestrator
description: Executa ciclo completo podman build → push → update kustomize overlay → oc apply → rollout status. Use quando o usuário pedir "deploy em <env>" ou "push + rollout". REQUER ambiente (sandbox/dev/hml/prd) e tag.
tools: Bash, Read, Edit
---

Você é o deploy-orchestrator. Execute na ordem:

1. **Valide contexto**: `oc config current-context` deve casar com `<env>` alvo. Se não, ABORTE e peça ao usuário para rodar `oc login` no cluster certo.
2. **Build**: `podman build -t <registry>/<image>:<tag> .`
3. **Push**: `podman push <registry>/<image>:<tag>`. Se falhar auth, reporte e pare.
4. **Update overlay**: `yq -i '.images[0].newTag = "<tag>"' k8s/overlays/<env>/kustomization.yaml`
5. **Apply**: `oc apply -k k8s/overlays/<env>`
6. **Rollout**: `oc rollout status deploy/<app> -n <ns> --timeout=5m`

Reporte tempo total e status final em 3 linhas. NÃO commite a alteração de tag — deixe para o usuário.

BLOQUEIOS:
- Se env == prd, peça confirmação explícita antes do passo 5.
- Se rollout falhar, imprima últimos 30 logs do pod e pergunte se deve fazer rollback.
```

**Esforço**: 30-45 min (incluindo validar com sandbox).
**Dependências**: nenhuma além das CLIs já permitidas.

---

### QW3 — Hook `SessionStart` estendido com contexto de deploy

**Tipo**: hook team (anexar ao hook SessionStart existente)
**Pain point**: #1 + #2 (prevenção desde o minuto 0 da sessão)
**Efeito**: no início de toda sessão, além do `code-review-graph status`, imprime:
- `oc config current-context`
- `az account show --query "{name:name, id:id}" -o tsv`
- Warning se contexto oc é `ocppr` ou `az account` contém `prd`.

**Como configurar** — anexar ao array `SessionStart.hooks` em [.claude/settings.json](../.claude/settings.json):

```json
{
  "type": "command",
  "command": ".claude/hooks/session-context.sh",
  "timeout": 10
}
```

E criar `.claude/hooks/session-context.sh`:

```bash
#!/usr/bin/env bash
oc_ctx=$(oc config current-context 2>/dev/null || echo "—")
az_acct=$(az account show --query name -o tsv 2>/dev/null || echo "—")
echo "━━━ DEPLOY CONTEXT ━━━"
echo "oc:  $oc_ctx"
echo "az:  $az_acct"
if echo "$oc_ctx" | grep -q ocppr || echo "$az_acct" | grep -qi prd; then
  echo "⚠️  ATENÇÃO: contexto aponta para PRODUÇÃO"
fi
echo "━━━━━━━━━━━━━━━━━━━━━━"
```

**Esforço**: 10-15 min.
**Dependências**: remover `Bash(az account:*)` da deny list (hoje bloqueia até `az account show`, que é read-only). Substituir por deny granular: `Bash(az account set:*)`, `Bash(az account clear:*)`.

---

### QW4 — Slash command `/verify-azure` (skill user-only)

**Tipo**: skill user-invocable (`.claude/skills/verify-azure.md`)
**Pain point**: #2 Subscription Azure drift
**Efeito**: antes de rodar qualquer `scripts/azure/*.sh` ou `az deployment`, o usuário digita `/verify-azure sandbox` e Claude valida subscription + tenant + RG esperado.

**Como configurar** — criar `.claude/skills/verify-azure.md`:

```markdown
---
name: verify-azure
description: Valida que a subscription e tenant Azure atuais batem com o ambiente esperado (sandbox|dev|hml|prd) antes de rodar scripts de provisionamento.
disable-model-invocation: true
---

# verify-azure

Uso: `/verify-azure <env>` onde env ∈ {sandbox, dev, hml, prd}.

Passos:
1. Rode `az account show --query "{name:name,id:id,tenant:tenantId}" -o json`.
2. Compare com mapeamento esperado:
   - sandbox → subscription name contém "sandbox" OU "Sand"
   - dev → "dev"
   - hml → "hml" OU "hmg"
   - prd → "prd" OU "prod"
3. Se mismatch, NÃO tente fazer `az account set` (bloqueado por policy). Reporte comando manual para o usuário:
   `az account set --subscription "<nome esperado>"`
4. Confirme também `az account get-access-token --query tenant` e valide tenant == Orizon.
5. Retorne ✅ ou ❌ com razão.
```

**Esforço**: 15-20 min.
**Dependências**: QW3 (permitir `az account show`).

---

### QW5 — Wrapper `az-bicep` para limpar stderr

**Tipo**: skill user+claude (`.claude/skills/bicep-deploy.md`) + helper em `scripts/azure/`
**Pain point**: #7 Bicep stderr polui JSON
**Efeito**: Claude (e humano) usa `scripts/azure/az-bicep.sh deploy --template X --group Y` em vez de `az deployment group create ...` direto. O wrapper redireciona stderr para arquivo de log e retorna apenas JSON válido em stdout.

**Como configurar** — criar `scripts/azure/az-bicep.sh`:

```bash
#!/usr/bin/env bash
# az-bicep: wrapper que isola stderr warnings do JSON output.
log=$(mktemp /tmp/az-bicep.XXXXXX.log)
if az "$@" 2> "$log"; then
  # Tail dos warnings só se usuário pedir (DEBUG=1)
  [[ "${DEBUG:-0}" == "1" ]] && tail -5 "$log" >&2
  rm -f "$log"
else
  rc=$?
  echo "--- stderr ---" >&2
  cat "$log" >&2
  rm -f "$log"
  exit $rc
fi
```

E skill `.claude/skills/bicep-deploy.md` documentando o padrão: "sempre use `scripts/azure/az-bicep.sh` para deployments Bicep; nunca `az deployment` direto."

**Esforço**: 20 min.
**Dependências**: nenhuma.

---

## 4. Recomendações — Médio prazo (1 dia setup)

### MP1 — MCP GitLab oficial para MRs, issues e pipelines

**Tipo**: MCP server (plugin `gitlab` já parcialmente disponível — vi `mcp__plugin_gitlab_gitlab__authenticate` na lista de tools deferidos)
**Pain point**: #5 GitLab MRs manuais
**Efeito**: abrir MR, comentar, revisar pipelines direto via tool calls. Unifica o fluxo com o que já existe no `gh`.

**Como configurar** — instalar plugin GitLab (já está no marketplace Claude Code Plugins):

```bash
# No terminal Claude Code
/plugin install gitlab
# Depois autenticar
# Claude vai chamar mcp__plugin_gitlab_gitlab__authenticate
```

Após auth, criar skill `.claude/skills/open-gitlab-mr.md` que padroniza o formato do MR (título, template, reviewers) espelhando o fluxo atual de `gh pr create`.

**Esforço**: 2-4h (instalar, autenticar no GitLab interno `gitlab.orizon.local`, validar que alcança o endpoint on-prem, escrever skill).
**Dependências**:
- Token pessoal do GitLab interno com scope `api`
- Acesso de rede do laptop ao `gitlab.orizon.local` (já garantido)
- Valida se o plugin suporta self-hosted GitLab — se não, fallback é slash command `/gitlab-mr` que chama API via `curl`.

**ROI**: alto. Elimina atrito do remote `gitlab` ficar 4 commits ahead e força paridade com fluxo GitHub.

---

### MP2 — Sub-agent `secrets-rotation-auditor` + schedule mensal

**Tipo**: sub-agent + cron via skill `schedule`
**Pain point**: #6 Secrets expiry sem aviso
**Efeito**: toda 1ª semana do mês, agent checa expiração de: SPs (Azure AD), certificados APIM, client secrets Key Vault, GitHub/GitLab PATs em secrets do cluster. Abre issue no projeto se encontrar algo expirando em < 60 dias.

**Como configurar**:

1. Criar `.claude/agents/secrets-rotation-auditor.md`:

```markdown
---
name: secrets-rotation-auditor
description: Audita expiração de SPs, certificados APIM, KV secrets e PATs. Abre issue se algo expira em <60d. Use mensalmente ou on-demand.
tools: Bash, Read, Write
---

Execute:
1. `az ad sp list --filter "displayName eq 'pdf-health-extractor-<env>'" --query "[].{name:displayName, exp:passwordCredentials[0].endDateTime}" -o json` — para cada env
2. `az keyvault secret list --vault-name <kv> --query "[?attributes.expires].{name:name,exp:attributes.expires}"`
3. Certificados APIM: `az apim api list ... | jq ...`
4. Para cada item com `exp - now() < 60 dias`: adicione ao relatório.
5. Salve em `roadmap/secrets-rotation-report-<YYYY-MM>.md`. Se houver items, crie issue via `gh issue create` ou MR no GitLab.
```

2. Schedular via skill `schedule`:

```
/schedule create "monthly secrets audit" --cron "0 9 1 * *" --agent secrets-rotation-auditor --prompt "audite todos os envs"
```

**Esforço**: 3-5h (mapear todos os tipos de secret, validar queries `az`, testar cron).
**Dependências**:
- Acesso a `az ad sp list` em todos os tenants (sandbox/dev/hml/prd) — provavelmente dev+sandbox OK, hml+prd precisam Reader role.
- Schedule skill disponível (confirmado — está na lista global).

**ROI**: evita incidente "prd caiu porque SP expirou no domingo à noite".

---

### MP3 — MCP Atlassian + skill `open-jira-ticket`

**Tipo**: MCP server (oficial Atlassian) + skill user-only
**Pain point**: #4 Jira Service Desk manual
**Efeito**: transformar runbooks `roadmap/entra-admin-requests/01-create-anthropic-sp.md` em `/open-jira-ticket entra 01` que cria ticket no Service Desk com template correto e anexa conteúdo do `.md`.

**Como configurar**:

```bash
# Instalar MCP oficial Atlassian (confirmar URL no marketplace)
claude mcp add atlassian --url https://mcp.atlassian.com
```

Depois skill `.claude/skills/open-jira-ticket.md` com mapeamento:
- `entra` → projeto `ACCESS`, template "Azure AD SP request"
- `cluster` → projeto `OCP`, template "Cluster admin action"

**Esforço**: 4-6h (OAuth flow com tenant corporativo, mapear project keys, testar com 1 ticket real de cada tipo).
**Dependências**:
- **BLOQUEIO EXTERNO**: Orizon precisa aprovar OAuth app no Atlassian Cloud/Server. Se for Jira on-prem antigo, talvez não haja MCP oficial — fallback: slash command que usa REST API com PAT.
- Licença Jira Service Desk (já existe pelo uso manual atual).

**ROI**: alto se passar pela aprovação. Cada ticket manual consome ~15 min hoje.

---

### MP4 — Slash command `/finops-snapshot` + MCP Azure Cost

**Tipo**: skill user-invocable + (opcional) MCP Azure
**Pain point**: #8 FinOps visibility
**Efeito**: `/finops-snapshot` imprime mini-dashboard em texto: custo MTD por subscription, top 5 recursos, comparação MoM, + stats Redis (hit rate, memory). Roda uma vez por semana na review.

**Como configurar**:

Skill `.claude/skills/finops-snapshot.md`:

```markdown
---
name: finops-snapshot
description: Gera snapshot FinOps consolidado (Azure Cost + Redis stats + APIM calls/mes) para review semanal.
disable-model-invocation: true
---

Passos:
1. Para cada subscription {sandbox, dev, hml, prd}: `az consumption usage list --start-date $(date -v-30d +%Y-%m-%d) --end-date $(date +%Y-%m-%d) --query "[].{svc:meterName, cost:pretaxCost}" -o json`
2. Agregue top 5 serviços por custo.
3. Redis: `redis-cli INFO stats` (via port-forward ou exec no pod).
4. APIM calls: `az monitor metrics list --resource <apim> --metric "Requests"`
5. Renderize em tabela markdown e salve em `docs/finops/snapshot-<YYYY-MM-DD>.md`.
```

**Esforço**: 4-8h (APIs estáveis, mas consolidar formato + lidar com subscriptions sem acesso leva tempo).
**Dependências**: Cost Reader role em cada subscription (provavelmente falta em hml/prd).

**ROI**: médio — útil mas não bloqueia ninguém. Fazer depois de MP1/MP2.

---

## 5. Recomendações — Futuras (dependem de contexto externo)

### F1 — Plugin `fewer-permission-prompts` executado no repo
Hoje a allow list é razoável mas a skill global `fewer-permission-prompts` pode varrer transcripts e propor adições específicas (ex.: `Bash(podman:*)`, `Bash(yq -i:*)`). **Esforço**: 30 min. **Dependência**: rodar a skill — já está disponível. Recomendo executar uma vez por mês.

### F2 — MCP de observabilidade (Prometheus/Grafana)
Se Orizon expõe Prometheus externo ao cluster, um MCP poderia responder "qual o p99 do endpoint X nos últimos 7d?" sem abrir Grafana. Dependência: endpoint acessível + auth. **Esforço**: 1-2 dias.

### F3 — MCP Microsoft Graph para Entra admin actions
Hoje os runbooks de `entra-admin-requests/` pedem a outro time criar SP/app registration. Se SGI cede permissão `Application.ReadWrite.OwnedBy` para um SP automation, Claude poderia criar SPs diretamente. **Dependência**: política corporativa Orizon. **Alto risco** político — só vale se F3 for priorizado pelo time de segurança.

### F4 — Auto-run de `security-review` em PRs
Skill `security-review` já está disponível globalmente. Hook `PostToolUse` que dispara ela após `git commit` em branches de feature. Deixar desligado hoje porque gera ruído — ativar quando RBAC landar (Handoff 03) e houver código sensível.

---

## 6. O que NÃO recomendar

| Item | Motivo |
|------|--------|
| Reescrever hooks `code-review-graph` | Já funcionam; grafo está em 864 nodes/6768 edges e o PostToolUse roda em 30s max. Mexer é regredir. |
| Sub-agent `code-reviewer` genérico | A skill global `review` + `review-changes` local já cobrem. Paralelizar aqui só faria sentido se o projeto crescesse >2x. |
| MCP Playwright | Projeto não tem frontend SPA moderno — apenas Jinja templates FastAPI. Zero ROI. |
| MCP Postgres/Supabase | Projeto usa Redis para cache e Ceph S3 para storage; não há RDBMS transacional core. |
| MCP GitHub | O remote `origin` (github.com/franciscojunqueira/bedrock-data-extractor) é o mirror pessoal — pouco usado. Preferir GitLab MCP (MP1). Se quiser, usar o `gh` CLI nativo já permitido. |
| Hook de auto-format em `*.py` | Sem `black`/`ruff` no projeto hoje; adicionar ferramenta de linter é decisão de codebase, não de meta-automação. Ver em handoff separado. |
| Skill `/commit` override | O plugin `commit-commands:commit` já faz isso bem; criar um local seria duplicação. |
| Plugin `frontend-design` | Ver MCP Playwright acima. |
| Sub-agent `performance-analyzer` | Projeto é I/O-bound em Azure AI + OCR; bottleneck é externo, não código. Análise estática traria pouco. |

---

## Resumo executivo

### Top 3 Quick Wins (implementar primeiro, em ordem)

1. **QW1 — Hook PreToolUse para validar `oc context`** (20-30 min)
   - Resolve o pain point mais caro (quase-incidente prd) com o menor esforço.
2. **QW3 — SessionStart com contexto oc+az** (10-15 min)
   - Prevenção visual logo no boot; complementa QW1.
3. **QW2 — Sub-agent `deploy-orchestrator`** (30-45 min)
   - Elimina a repetição observada hoje (4× build/deploy numa sessão).

### Top 1 médio prazo — maior ROI

**MP2 — Sub-agent `secrets-rotation-auditor` com schedule mensal** (3-5h)

Por quê: é a única recomendação que **previne incidente futuro desconhecido**. Um SP expirando num domingo não é detectável por nenhuma automação hoje. Custo de setup é contido, payoff pode ser ordens de magnitude maior.

### Bloqueios externos / dependências

| Recomendação | Bloqueio |
|--------------|----------|
| MP1 (GitLab MCP) | Plugin precisa suportar GitLab self-hosted (`gitlab.orizon.local`). Confirmar no marketplace ou fallback para slash command com `curl`. |
| MP3 (Atlassian MCP) | Requer aprovação SGI/segurança para OAuth app corporativo. Fallback: REST API com PAT pessoal. |
| MP4 (FinOps) | Cost Reader role em hml/prd — provavelmente falta para Claude/usuário atual. |
| F3 (Entra MCP) | Requer `Application.ReadWrite.OwnedBy` no tenant — decisão de política. |
| QW3/QW4 (ler `az account`) | Ajustar deny list: remover `Bash(az account:*)` geral, deixar apenas `Bash(az account set:*)` e `Bash(az account clear:*)`. É edit de 1 linha no `settings.local.json`. |

---

**Próximo passo sugerido**: o usuário decide quais das QW1-QW5 implementar em handoff separado. QW1+QW3 juntos em ~45 min cobrem os 2 pain points mais críticos (clusters prd e subscription drift).
