---
name: gitlab-mr
description: Abre Merge Request em gitlab.orizon.local (Community Edition 17.7) a partir da branch atual. Usa scripts/gitlab/open-mr.sh com PAT vindo do git credential helper (osxkeychain). Substitui o fluxo manual "logar no GitLab, clicar 'Create MR', preencher form". Use quando o usuário pedir "abre MR", "manda para o gitlab", "cria merge request".
---

# gitlab-mr

Skill both (Claude pode invocar autonomamente ou via `/gitlab-mr`). Usa o helper [scripts/gitlab/open-mr.sh](../../scripts/gitlab/open-mr.sh).

## Contexto do projeto

- Remote `gitlab` aponta para `http://gitlab.orizon.local/arquitetura/arquitetura-de-ia/pdf-health-data-extractor.git`.
- GitLab self-hosted é **Community Edition 17.7.7** — plugin MCP oficial da Anthropic **não atende** (requer CE 18.6+ Premium/Ultimate). Por isso usamos curl.
- PAT do operador já está cacheado no `osxkeychain` (extraído via `git credential fill` pelo helper). Zero input interativo nas chamadas.

## Uso básico

```bash
# MR com defaults: title = subject do último commit, target = main
scripts/gitlab/open-mr.sh

# Com title explícito e draft
scripts/gitlab/open-mr.sh -d -t "WIP: refactor extractor pipeline"

# Faz push primeiro, depois abre MR
scripts/gitlab/open-mr.sh --push

# Target diferente de main
scripts/gitlab/open-mr.sh -b release/v6.4

# Com reviewers (numeric user IDs, not usernames — ver limitação abaixo)
scripts/gitlab/open-mr.sh -r 42,17
```

Retorna o `web_url` do MR criado no stdout. Erros no stderr com prefixo `[open-mr]`.

## Dry-run

```bash
scripts/gitlab/open-mr.sh --dry-run -t "teste"
```

Imprime payload JSON, URL alvo e detalhes sem bater na API. Útil para validar antes de disparar.

## Quando invocar autonomamente

Se o usuário diz "abre MR", "cria merge request", "manda pro gitlab", você (Claude) deve:

1. Confirmar que a branch atual não é `main`.
2. Rodar `git log origin/main..HEAD --oneline` para ver o que vai no MR (ou `gitlab/main` se o fluxo é gitlab-first).
3. Se nada pushed ainda, usar `--push` no open-mr.sh.
4. Rodar `scripts/gitlab/open-mr.sh [-d se for draft] [-t "<title>" se user deu título explícito]`.
5. Reportar o URL de volta.

Se o usuário NÃO deu título explícito, deixe o script pegar o subject do último commit — é mais consistente que inventar.

## Reviewers

O flag `-r` recebe **IDs numéricos**, não usernames (limitação da API 17.7 — resolver username → ID requer outra call). Se precisar reviewer por nome, estas são alternativas:

- Adicionar reviewers depois via web UI.
- Evoluir o script para aceitar usernames e resolver via `GET /api/v4/users?username=X` antes do POST (follow-up).

## Limitações conhecidas

- **CE 17.7**: sem feature `approval rules`, sem reviewers obrigatórios. API devolve MR criado mas aprovações são manuais.
- **Sem suporte a templates**: description é gerado automaticamente do log de commits. Para template custom, passar via `-m "$(cat template.md)"`.
- **`remove_source_branch: true`** por default — a branch será deletada no merge. Se não quiser, rode `--dry-run` e copie o payload ajustado para uma call manual. Follow-up possível: adicionar flag `--keep-branch`.

## Troubleshooting

| Erro | Causa provável | Fix |
|------|---------------|-----|
| `PAT não encontrado` | Keychain não tem entry pro gitlab.orizon.local | `git pull origin main` uma vez pro helper cachear, ou `export GITLAB_TOKEN=<seu-pat>` |
| `HTTP 401 Unauthorized` | PAT expirado ou sem scope | Gerar novo PAT em http://gitlab.orizon.local/-/user_settings/personal_access_tokens com scope `api` |
| `HTTP 404 Not Found` | Project path errado (branch ou typo) | `git remote get-url gitlab` confirma URL |
| `HTTP 409` | MR já existe pra essa branch | Script retorna o URL do existente automaticamente |
| `branch atual é igual ao target` | Você está em main | `git checkout <sua-branch>` |

## Referência

- Pain point original: [roadmap/claude-code-automation-audit.md](../../roadmap/claude-code-automation-audit.md) §2 G5 (recomendação MP1).
- Decisão de não usar plugin oficial: GitLab on-prem Orizon é CE 17.7, oficial exige EE 18.6+ Premium.
- GitLab API MR: https://docs.gitlab.com/api/merge_requests/#create-mr
