# Melhorias pendentes — Página "Sobre" (`/sobre`)

- **Data**: 2026-04-12
- **Status**: Parcialmente resolvido — items de texto corrigidos, items SVG pendentes
- **Referência**: `app/templates/about.html`

## Contexto

Durante as implementacoes das Fases 2-5 de classificacao de documentos,
varios items de texto foram corrigidos diretamente no template. Restam
os items que exigem edicao do diagrama SVG inline (coordenadas, boxes,
setas) e 1 feature card.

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

### 3. ~~Modelo LLM hardcoded no texto do fluxo~~ — RESOLVIDO

Texto atualizado para "Modelo LLM primario interpreta o texto e
preenche o JSON conforme o schema. Cascata com fallback automatico
entre modelos." Nao menciona nome especifico.

### 4. ~~Feature card "API + UI" desatualizada~~ — RESOLVIDO

Card atualizado: "Interface web com SSO (upload, dashboards FinOps e
Observability), API REST via Red Hat 3scale para integracao M2M (rate
limiting, OIDC, async com webhook HMAC)."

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

### 7. ~~TA4H nota sobre flag~~ — RESOLVIDO

Texto atual nao implica obrigatoriedade. Bug do provision.sh corrigido.

---

## Severidade BAIXA

### 8. ~~Chart.js no tech stack~~ — RESOLVIDO

Adicionado: "Chart.js — Visualizacao de dados (dashboards)".

### 9. ~~Nota de rename na origem~~ — RESOLVIDO

Adicionado: "Renomeado de bedrock-data-extractor para
pdf-health-data-extractor em 2026-04".

### 10. Endpoint `/api/classify` ausente no diagrama SVG

O box "API REST" nao lista o novo endpoint `POST /api/classify` para
classificacao de documentos, adicionado na Fase 1 de Document Classification.

**Acao**: adicionar `POST /api/classify` ao box "API REST" do SVG.

### 11. Feature card de classificacao ausente

Nenhum feature card menciona a capacidade de classificacao automatica de
documentos (`schema=auto`, keyword + LLM hibrido, `classification_hints`).

**Acao**: adicionar feature card "Classificacao Automatica" descrevendo:
- Estrategia hibrida keyword + LLM
- Endpoint dedicado `/api/classify`
- `schema=auto` nos endpoints de extracao

---

## Priorizacao

| Status | Items | Descricao |
|---|---|---|
| RESOLVIDO | 3, 4, 7, 8, 9 | Items de texto corrigidos diretamente no template |
| PENDENTE — SVG | 1, 2, 5, 6, 10 | Exigem edicao de coordenadas/boxes/setas no SVG inline |
| PENDENTE — HTML | 11 | Feature card "Classificacao Automatica" |

Os 5 items de SVG exigem edicao cuidadosa de coordenadas para nao
quebrar o layout visual do diagrama arquitetural.

---

## Nota adicional: ordem da cascata de modelos LLM

**Bug identificado em 2026-04-12**: o `scripts/azure/provision.sh`
gera `FOUNDRY_MODELS=gpt-4-1,gpt-5,gpt-5-mini`, colocando GPT-4.1
como modelo primário. O benchmark documentado em
[`docs/MODEL_BENCHMARK.md`](../MODEL_BENCHMARK.md) (linhas 182, 208)
recomenda explicitamente:

> "Adotar Mistral Large 3 como modelo primário da cascata Azure, com
> GPT-4.1/temp-0 como fallback e Mistral Medium 2505 como terceiro
> nível."

O `k8s/base/secret.env.example` **está correto**
(`mistral-large-3,gpt-4-1,mistral-medium-2505`). O
`scripts/azure/provision.sh` e o `.env.azure.dev` gerado estão
**errados** e foram corrigidos em 2026-04-12.

**Impacto**: a carga de 30+ docs executada em 2026-04-12 usou GPT-4.1
como primário em vez de Mistral Large 3. Os tempos de latência e custos
Azure medidos nessa sessão refletem o modelo errado. Uma nova rodada de
carga com a cascata correta é recomendada para calibrar a
`PRICE_TABLE_BRL` com precisão.
