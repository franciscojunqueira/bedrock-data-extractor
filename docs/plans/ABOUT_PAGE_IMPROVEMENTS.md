# Melhorias pendentes — Página "Sobre" (`/sobre`)

- **Data**: 2026-04-12
- **Status**: Backlog — ajustes identificados, aguardando priorização
- **Referência**: `app/templates/about.html`

## Contexto

Durante a implementação da Fase 2 do dashboard (FinOps + Observability
+ Azure Cost Management + health probes), identificamos que a página
"Sobre" e seu diagrama SVG arquitetural não refletem as funcionalidades
adicionadas. Este documento registra os 9 pontos de melhoria para
ajuste futuro.

---

## Severidade ALTA (informação incorreta ou incompleta)

### 1. Endpoints ausentes no diagrama SVG

O box "API REST" no SVG lista apenas:
- `POST /api/extract` (sync legado)
- `POST /api/extract/async`
- `GET /api/extract/jobs/{id}`
- `CRUD /api/schemas`

**Faltam 8 endpoints adicionados nesta sessão**:
- `/finops` (HTML) — dashboard FinOps (antigo `/estatisticas`)
- `/observability` (HTML) — dashboard técnico/SRE
- `/api/stats` (JSON) — payload FinOps com filtros
- `/api/observability` (JSON) — payload técnico com latência
- `/api/stats/export` (CSV/JSON) — export FinOps
- `/livez` — liveness probe (K8s)
- `/readyz` — readiness probe (K8s)
- `/health` — observability detalhada de dependências

**Ação**: adicionar esses endpoints ao box "API REST" do SVG, agrupados
por categoria (páginas web, API stats, probes).

### 2. Dashboard FinOps + Observability ausentes no fluxo

O diagrama não mostra nenhuma referência às novas páginas, à integração
com Azure Cost Management, nem ao fluxo de counters Redis que alimenta
os dashboards. São funcionalidades de destaque que merecem presença
visual.

**Ação**: adicionar um box "Dashboards" (FinOps + Observability) na
coluna da aplicação, com setas indicando as fontes de dados:
- Redis counters (volume, latência, schemas, clientes)
- 3scale Admin API (top applications, hits)
- Azure Cost Management API (custo real mensal)

### 3. Modelo LLM hardcoded no texto do fluxo

Seção "Fluxo de Extração", passo 4: *"Modelo (Mistral Large 3)
interpreta o texto"*. O modelo primário é configurável via
`FOUNDRY_MODELS` env var e a cascata muda conforme o benchmark.

**Ação**: trocar o texto hardcoded por referência dinâmica, ou pelo
menos dizer "Modelo LLM primário (configurável)" sem fixar o nome.

### 4. Feature card "API + UI" desatualizada

Menciona apenas "Interface web com SSO" e "API REST via 3scale". Não
menciona:
- Dashboard FinOps (custo real Azure, rateio por cliente, export CSV)
- Dashboard Observability (latência por cliente, throughput, config)
- Azure Cost Management integration

**Ação**: expandir ou adicionar um 5º card "Dashboards & FinOps"
descrevendo as novas funcionalidades.

---

## Severidade MÉDIA

### 5. Azure Cost Management ausente na coluna Azure do SVG

A coluna 5 do diagrama mostra 4 serviços Azure (DI, Vision, TA4H,
Foundry). Agora existe uma 5ª integração: **Azure Cost Management REST
API** (`app/azure_cost.py`), consumida pelo dashboard FinOps para
exibir custo real mensal.

**Ação**: adicionar um 5º box na coluna Azure com label "Cost
Management" e seta tracejada vindo do box da aplicação (indicando que
é uma leitura periódica, não parte do pipeline de extração).

### 6. Probes Kubernetes ausentes no footer de infraestrutura

O footer diz: *"OpenShift · cluster · namespace · ODF Ceph RGW ·
Observability: Application Insights (dev/hml) · Datadog (prd)"*.

Não menciona:
- Separação de probes: `/livez` (liveness), `/readyz` (readiness),
  `/health` (observability humana) — documentada em ADR-002 e ADR-003
- `STORAGE_REQUIRED_FOR_READINESS` toggle
- O fato de que `/health` ≠ liveness (anti-pattern eliminado)

**Ação**: adicionar nota no footer ou expandir a seção de infra com
"Probes: /livez · /readyz · /health (ADR-002)".

### 7. TA4H nota sobre flag

O feature card "Contexto médico PT-BR" diz que TA4H enriquece a
extração. O `USE_HEALTH_ANALYTICS` estava `false` por default no
`.env.azure.dev` gerado pelo `azure_provision.sh` — bug corrigido
em 2026-04-12 (mudado para `true`). O conteúdo do card está correto
agora, mas vale revisar se o texto dá a impressão de que é obrigatório
(é opt-in via flag).

**Ação**: nenhuma ação urgente. Revisar se o texto implica que é
sempre ativo.

---

## Severidade BAIXA

### 8. Chart.js no tech stack

A seção "Tech Stack" lista 7 tecnologias mas não menciona **Chart.js**
(vendored em `app/static/js/chart.umd.min.js`, v4.4.7) que é o motor
de visualização dos dashboards FinOps e Observability.

**Ação**: adicionar badge "Chart.js" ao tech stack.

### 9. Nota de rename na origem

A seção "Origem e Licença" referencia o repo correto
(`franciscojunqueira/bedrock-data-extractor`) e menciona a migração
de AWS Bedrock para Azure AI. Poderia incluir uma nota que o projeto
foi renomeado de `bedrock-data-extractor` para
`pdf-health-data-extractor` em 2026-04.

**Ação**: adicionar uma frase à seção de origem.

---

## Priorização sugerida

| Batch | Items | Esforço | Quando |
|---|---|---|---|
| Batch 1 — textos | 3, 4, 6, 7, 8, 9 | Baixo (~30 min) | Próxima sessão |
| Batch 2 — SVG | 1, 2, 5 | Médio (~1-2h) | Quando tocar no diagrama |

Os items de texto (Batch 1) são edits simples no template HTML. Os
items de SVG (Batch 2) exigem editar coordenadas, boxes e setas
inline, o que demanda atenção pra não quebrar o layout visual.

---

## Nota adicional: ordem da cascata de modelos LLM

**Bug identificado em 2026-04-12**: o `scripts/azure_provision.sh`
gera `FOUNDRY_MODELS=gpt-4-1,gpt-5,gpt-5-mini`, colocando GPT-4.1
como modelo primário. O benchmark documentado em
[`docs/MODEL_BENCHMARK.md`](../MODEL_BENCHMARK.md) (linhas 182, 208)
recomenda explicitamente:

> "Adotar Mistral Large 3 como modelo primário da cascata Azure, com
> GPT-4.1/temp-0 como fallback e Mistral Medium 2505 como terceiro
> nível."

O `k8s/base/secret.env.example` **está correto**
(`mistral-large-3,gpt-4-1,mistral-medium-2505`). O
`scripts/azure_provision.sh` e o `.env.azure.dev` gerado estão
**errados** e foram corrigidos em 2026-04-12.

**Impacto**: a carga de 30+ docs executada em 2026-04-12 usou GPT-4.1
como primário em vez de Mistral Large 3. Os tempos de latência e custos
Azure medidos nessa sessão refletem o modelo errado. Uma nova rodada de
carga com a cascata correta é recomendada para calibrar a
`PRICE_TABLE_BRL` com precisão.
