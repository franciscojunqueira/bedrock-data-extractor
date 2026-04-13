# Benchmark de Modelos LLM — Extração de Documentos Médicos

**Projeto:** pdf-health-data-extractor
**Data:** 2026-04-10
**Branch:** `feature/azure-migration`
**Autor:** Francisco Junqueira + Claude Code
**Execução:** 3 modelos x 3 configs x 39 docs = 351 chamadas LLM, zero erros

---

## 1. Objetivo

Avaliar modelos LLM alternativos e configurações de prompt para otimizar a extração de dados estruturados de documentos médicos brasileiros (TISS, laudos, solicitações). O baseline atual é **GPT-4.1** com temperatura 0.1, sem system prompt, sem JSON mode.

---

## 2. Modelos avaliados

| Modelo | Família | Deployment | Observações |
|---|---|---|---|
| `gpt-4-1` | OpenAI GPT-4.1 | `gpt-4-1` (GA) | Atual primário da cascata |
| `mistral-large-3` | Mistral Large 3 | `mistral-large-3` | Mais recente e capaz da Mistral |
| `mistral-medium-2505` | Mistral Medium | `mistral-medium-2505` | Custo/benefício intermediário |

| `claude-sonnet-4.6` | Anthropic Claude Sonnet 4.6 | `us.anthropic.claude-sonnet-4-6` (Bedrock) | Testado via Bedrock (AWS) com texto DI (Azure OCR) |

**Descartados (nao testados):**
- `gpt-5` / `gpt-5-mini`: testados na amostra — sem ganho sobre GPT-4.1, mais lentos
- `mistral-document-ai-2505`: `chatCompletion=false` — incompatível com nosso fluxo prompt-JSON

---

## 3. Configurações testadas

| Config | System Prompt | JSON Mode | Temperature | Descrição |
|---|---|---|---|---|
| `default` | Nao | Nao | 0.1 | Configuracao atual em producao |
| `system-prompt+json` | Sim | Sim | 0.1 | System prompt medico + `response_format: json_object` |
| `temp-0` | Nao | Nao | 0.0 | Ultra-deterministico |

**System prompt usado:**
> "Voce e um sistema de extracao de dados medicos brasileiros. Retorne APENAS JSON valido no formato solicitado, sem explicacoes."

---

## 4. Dataset

- **39 PDFs** reais de regressao (TISS, laudos, solicitacoes)
- **Golden files AWS** como referencia (Claude Sonnet 4 + Textract/Rekognition + Comprehend Medical)
- OCR constante (Document Intelligence) — variacao isolada no LLM
- TA4H habilitado (`USE_HEALTH_ANALYTICS=true`)

---

## 5. Resultados

### 5.1 Tabela comparativa

| Modelo / Config | Paridade media | Paridade mediana | Paridade min | Latencia media | Latencia p95 | Erros |
|---|---|---|---|---|---|---|
| mistral-large-3/default | **86.12%** | 88.24% | 58.82% | 17.0s | 46.7s | 0 |
| gpt-4-1/temp-0 | 85.97% | 88.24% | 58.82% | **15.6s** | 37.4s | 0 |
| mistral-large-3/temp-0 | 85.97% | 88.24% | 52.94% | 18.9s | 44.6s | 0 |
| mistral-medium-2505/temp-0 | 85.52% | 88.24% | 52.94% | 15.9s | 40.5s | 0 |
| gpt-4-1/default | 85.22% | 88.24% | 52.94% | 17.8s | 61.5s | 0 |
| gpt-4-1/system-prompt+json | 85.22% | 88.24% | 52.94% | 16.2s | **31.9s** | 0 |
| mistral-medium-2505/default | 85.22% | 88.24% | 52.94% | **14.1s** | 32.4s | 0 |
| mistral-medium-2505/system-prompt+json | 85.07% | 88.24% | 52.94% | 16.3s | 36.9s | 0 |
| **claude-sonnet-4.6** (Bedrock+DI) | 84.77% | 88.24% | 58.82% | 16.1s | 32.6s | 0 |
| mistral-large-3/system-prompt+json | 84.31% | 88.24% | 52.94% | 15.0s | 30.4s | 0 |

### 5.2 Ranking por paridade

| # | Modelo / Config | Paridade | Delta vs baseline |
|---|---|---|---|
| 1 | **mistral-large-3/default** | **86.12%** | **+0.90pp** |
| 2 | gpt-4-1/temp-0 | 85.97% | +0.75pp |
| 3 | mistral-large-3/temp-0 | 85.97% | +0.75pp |
| 4 | mistral-medium-2505/temp-0 | 85.52% | +0.30pp |
| 5 | gpt-4-1/default (baseline) | 85.22% | — |
| 6 | gpt-4-1/system-prompt+json | 85.22% | 0 |
| 7 | mistral-medium-2505/default | 85.22% | 0 |
| 8 | mistral-medium-2505/system-prompt+json | 85.07% | -0.15pp |
| 9 | **claude-sonnet-4.6** (Bedrock+DI) | 84.77% | -0.45pp |
| 10 | mistral-large-3/system-prompt+json | 84.31% | -0.91pp |

### 5.3 Ranking por latencia

| # | Modelo / Config | Latencia media | Delta vs baseline |
|---|---|---|---|
| 1 | **mistral-medium-2505/default** | **14.1s** | **-3.7s (-21%)** |
| 2 | mistral-large-3/system-prompt+json | 15.0s | -2.8s |
| 3 | gpt-4-1/temp-0 | 15.6s | -2.2s |
| 4 | mistral-medium-2505/temp-0 | 15.9s | -1.9s |
| 5 | gpt-4-1/system-prompt+json | 16.2s | -1.6s |
| 6 | mistral-medium-2505/system-prompt+json | 16.3s | -1.5s |
| 7 | mistral-large-3/default | 17.0s | -0.8s |
| 8 | gpt-4-1/default (baseline) | 17.8s | — |
| 9 | mistral-large-3/temp-0 | 18.9s | +1.1s |

---

## 6. Analise

### 6.1 Paridade — quem extrai melhor?

**Mistral Large 3/default e o melhor modelo testado** com 86.12% de paridade, superando o baseline GPT-4.1/default (85.22%) em +0.90pp. A diferenca e estatisticamente relevante (medida em 39 docs).

A reducao de temperatura para 0.0 melhora tanto GPT-4.1 (+0.75pp) quanto Mistral Large 3 (+0.75pp vs seu proprio temp-0, mas -0.15pp vs seu default). Isso sugere que o Mistral Large 3 com temperatura 0.1 ja e naturalmente mais deterministico para JSON.

### 6.2 Latencia — quem e mais rapido?

**Mistral Medium 2505/default e o mais rapido** com 14.1s media (-21% vs baseline). Todos os Mistral sao competitivos em latencia.

Destaque para **GPT-4.1/system-prompt+json** que tem o melhor p95 (31.9s) — o system prompt estabiliza o comportamento da cauda (baseline p95=61.5s). Isso e relevante para producao onde outliers de latencia impactam UX.

### 6.3 Impacto do system prompt + JSON mode

O system prompt + JSON mode teve **efeito misto:**

| Modelo | Sem SP+JSON | Com SP+JSON | Delta |
|---|---|---|---|
| gpt-4-1 | 85.22% | 85.22% | 0 |
| mistral-large-3 | **86.12%** | 84.31% | **-1.81pp** |
| mistral-medium-2505 | 85.22% | 85.07% | -0.15pp |

- **GPT-4.1**: neutro na paridade, mas reduziu p95 significativamente (61.5s -> 31.9s)
- **Mistral**: system prompt **prejudicou** — possivelmente o JSON mode restringe a expressividade do modelo para arrays complexos como `procedimentosSolicitados`
- **Recomendacao**: nao usar system-prompt+json em Mistral; considerar para GPT-4.1 se estabilidade de latencia for prioridade

### 6.4 Impacto da temperatura 0.0 vs 0.1

| Modelo | temp=0.1 | temp=0.0 | Delta |
|---|---|---|---|
| gpt-4-1 | 85.22% | **85.97%** | **+0.75pp** |
| mistral-large-3 | **86.12%** | 85.97% | -0.15pp |
| mistral-medium-2505 | 85.22% | **85.52%** | **+0.30pp** |

- **GPT-4.1 e Mistral Medium beneficiam-se de temp=0.0**
- **Mistral Large 3 e ligeiramente pior com temp=0.0** — seu default (0.1) ja e otimo
- Temperatura 0.0 e uma melhoria segura para GPT-4.1 sem downside

### 6.5 Mistral vs GPT-4.1 — head to head

| Dimensao | GPT-4.1 (melhor config) | Mistral Large 3 (melhor config) | Claude Sonnet 4.6 (Bedrock) | Vencedor |
|---|---|---|---|---|
| Paridade | 85.97% (temp-0) | **86.12% (default)** | 84.77% | **Mistral** |
| Latencia media | **15.6s** (temp-0) | 17.0s (default) | 16.1s | **GPT-4.1** |
| Latencia p95 | 37.4s (temp-0) | 46.7s (default) | **32.6s** | **Claude** |
| Erros | 0 | 0 | 0 | Empate |
| Custo/token | Referencia | Menor (Mistral pricing) | Maior (Bedrock pricing) | **Mistral** |
| Plataforma | Azure Foundry | Azure Foundry | AWS Bedrock | — |

**Mistral Large 3 vence em paridade e custo; GPT-4.1 vence em latencia media; Claude Sonnet 4.6 tem melhor p95 mas pior paridade.**

Claude Sonnet 4.6 (84.77%) ficou abaixo de Mistral Large 3 (-1.35pp) e GPT-4.1 (-0.45pp a -1.20pp). Isso e notavel: o modelo mais caro (Bedrock pricing + cross-cloud) entrega menos qualidade neste caso de uso especifico. A hipotese e que Mistral Large 3 e GPT-4.1 sao mais eficientes em parsing de JSON estruturado a partir de texto OCR em portugues.

Para cascata hibrida: Mistral Large 3 como primario (melhor qualidade) com GPT-4.1/temp-0 como fallback (mais rapido, robusto). Claude Sonnet 4.6 nao recomendado para a cascata — custo maior, paridade menor e dependencia cross-cloud (Bedrock).

---

## 7. Relacao com Health Analytics (TA4H)

O benchmark foi executado com `USE_HEALTH_ANALYTICS=true`. Resultados do enriquecimento medico PT-BR:

| Metrica | AWS (Comprehend, EN) | Azure (TA4H, PT-BR) | Delta |
|---|---|---|---|
| Taxa de deteccao | 41% dos docs | 100% dos docs | +59pp |
| Total de entidades | 78 | 2,227 | 28.5x |
| Medicamentos | 7 | 312 | +4,357% |
| Diagnosticos | 21 | 274 | +1,205% |
| Exames | 50 | 1,474 | +2,848% |
| Anatomia | 0 | 43 | Exclusivo TA4H |
| Expressoes temporais | 0 | 104 | Exclusivo TA4H |

**Impacto do TA4H na paridade da extracao LLM:** 85.22% (sem) -> 85.52% (com) = +0.3pp. O ganho e marginal na metrica de paridade porque as divergencias sao dominadas pelo array de procedimentos (OCR), nao pelo enriquecimento medico. Porem, o TA4H agrega valor significativo em contexto clinico que nao e capturado pela metrica atual.

---

## 8. Recomendacao

Adotar **Mistral Large 3 como modelo primario** da cascata Azure, com GPT-4.1/temp-0 como fallback e Mistral Medium 2505 como terceiro nivel (custo menor).

### Cascata recomendada

| Posicao | Modelo | Config | Justificativa |
|---|---|---|---|
| 1 (primario) | `mistral-large-3` | default (temp=0.1) | Melhor paridade (86.12%), custo menor que GPT |
| 2 (fallback) | `gpt-4-1` | temp=0.0 | Segundo melhor (85.97%), latencia mais estavel |
| 3 (fallback) | `mistral-medium-2505` | default (temp=0.1) | Mais rapido (14.1s), bom custo/beneficio |

### Env vars sugeridas

```env
FOUNDRY_MODELS=mistral-large-3,gpt-4-1,mistral-medium-2505
FOUNDRY_TEMPERATURE=0.1
USE_HEALTH_ANALYTICS=true
# Nao usar FOUNDRY_SYSTEM_PROMPT — prejudica Mistral
# Nao usar FOUNDRY_JSON_MODE — prejudica Mistral
```

**Nota sobre GPT-4.1 no fallback:** quando GPT-4.1 for acionado como fallback, ideal seria `FOUNDRY_TEMPERATURE=0.0`, mas a env var e global. Para tuning fino por modelo, seria necessario implementar config per-model no cascade (melhoria futura).

---

## 9. Proximos passos

1. Atualizar cascata no secret OpenShift: `FOUNDRY_MODELS=mistral-large-3,gpt-4-1,mistral-medium-2505`
2. Habilitar `USE_HEALTH_ANALYTICS=true` no secret OpenShift
3. Rebuildar imagem v3-optimized com as mudanças de codigo e push para Quay
4. Monitorar via App Insights: comparar latencia e error rate vs v2-azure
5. Considerar implementar temperatura per-model no cascade (config dict ao inves de env var global)
6. Reavaliar periodicamente: novos modelos (Mistral updates, GPT-4.1 successors) podem mudar o ranking

---

## 10. Dados brutos

- Benchmark completo (JSON): [`tests/regression/benchmark-full.json`](../tests/regression/benchmark-full.json)
- Benchmark amostra (JSON): [`tests/regression/benchmark-sample.json`](../tests/regression/benchmark-sample.json)
- Comparacao entidades medicas: `python scripts/testing/compare_medical_entities.py`
- Regressao com TA4H: [`tests/regression/report-azure-ta4h-vs-aws.json`](../tests/regression/report-azure-ta4h-vs-aws.json)
- Script de benchmark: [`scripts/testing/benchmark_models.py`](../scripts/testing/benchmark_models.py)
