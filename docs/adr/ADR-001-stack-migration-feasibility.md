# ADR-001: Viabilidade de migração do stack Python → stack padrão Orizon

| Campo         | Valor                                                                     |
| ------------- | ------------------------------------------------------------------------- |
| **Status**    | Proposed                                                                  |
| **Data**      | 2026-04-11                                                                |
| **Contexto**  | `pdf-health-data-extractor` (namespace `lab-arquitetura`)                 |
| **Autores**   | Arquitetura de IA — Orizon                                                |
| **Supersedes**| —                                                                         |

## Contexto

O `pdf-health-data-extractor` é uma aplicação FastAPI (Python 3.12) que
extrai dados estruturados de PDFs médicos (guias TISS, laudos, solicitações)
usando Azure AI. A solução está estável, em produção sob o domínio
`ocpdh.orizon.local`, com paridade validada contra o baseline AWS anterior
(benchmark de 351 chamadas em 39 documentos, 86% de paridade com Mistral
Large 3).

O ponto em discussão **não é técnico** — é organizacional. Python é uma
linguagem isolada dentro do ecossistema de engenharia da Orizon, cujo stack
institucional é **Java Spring Boot ou C# .NET 8, com Angular no frontend**.
Isso gera três custos recorrentes:

1. **Silo de conhecimento**: só um subconjunto pequeno de devs consegue dar
   manutenção, fazer review ou absorver on-call deste serviço.
2. **Onboarding**: qualquer rotação de time exige ramp-up em Python.
3. **Ausência de reuso**: libs corporativas internas (logging, tracing,
   secret loader, OIDC helpers) existem em Java e .NET, não em Python.

Este ADR responde a uma única pergunta objetiva: **vale a pena reescrever
para reduzir essa fricção organizacional?**

## Stack atual (resumo factual)

| Camada       | Implementação                                                                 |
| ------------ | ----------------------------------------------------------------------------- |
| Backend      | FastAPI 0.109 · Python 3.12 · 15 arquivos · **2.223 LOC** · **14 endpoints**  |
| Frontend     | Jinja2 SSR · 4 templates (1.743 LOC) · ~150 LOC vanilla JS inline · CSS inline|
| Auth (web)   | OIDC Authorization Code BFF (`authlib`) → RHSSO                               |
| Auth (M2M)   | Client Credentials via Red Hat 3scale → RHSSO                                 |
| Integrações  | 5 SDKs Azure AI (DI, Vision, TA4H, Foundry/OpenAI, Managed Identity) + Redis  |
| Observability| OpenTelemetry + Application Insights (auto-instrumentation opt-in)            |
| Deploy       | OpenShift · Kustomize (base + dev/hml/prd) · sidecar Redis + PVC              |
| Testes       | **Zero testes automatizados**. Apenas scripts de regressão offline.           |

## Candidatos avaliados

Fora do escopo por não serem stack Orizon: Go, Node.js/NestJS, Kotlin/Ktor,
React/Next.js, HTMX, SvelteKit. Detalhes em
[`research/orizon-stack-inventory.md`](research/orizon-stack-inventory.md).

Candidatos finalistas (2 backends × 1 frontend):

| ID | Backend          | Frontend |
| -- | ---------------- | -------- |
| A  | Java Spring Boot | Angular  |
| B  | C# .NET 8        | Angular  |

## Análise de custo e risco

### Custo de reescrita (ambos os candidatos)

| Componente                          | Python atual | Java estimado | .NET estimado |
| ----------------------------------- | -----------: | ------------: | ------------: |
| Backend (LOC)                       |        2.223 |       ~5.500  |       ~4.500  |
| Frontend (LOC Jinja2 → Angular TS)  |        1.743 |       ~3.000  |       ~3.000  |
| **Esforço dev-week (1 sênior)**     |      — (baseline) | **7-10 dw**  | **6-9 dw**    |
| **Calendário (1 back + 1 front)**   |      —       |   ~4-5 sem    |   ~4 sem      |

O que **permanece idêntico** (reuso direto, sem reescrita):

- Prompts LLM e JSON schemas (texto/dados)
- Manifests `k8s/` e CRs `threescale/`
- Pipeline ArgoCD e golden image UBI
- Configuração de RHSSO e 3scale
- Testes de regressão dos 39 documentos (Python, executável externamente)

### Risco técnico (paridade de SDKs Azure)

Avaliação detalhada em
[`research/sdk-parity-matrix.md`](research/sdk-parity-matrix.md).

**Resultado**: ambos os stacks atingem **100% de paridade** com SDKs GA
oficiais da Microsoft para todas as 5 integrações Azure AI atuais. Spring
Security e ASP.NET Core OIDC são igualmente maduros e ambos *simplificam* o
BFF manual em Python. Diferenças mínimas:

- **Java**: vantagem em libs PDF (PDFBox) e em auto-instrumentation OTel
  (agent `.jar` zero-code)
- **.NET**: vantagem em recência de SDK Azure OpenAI (Microsoft atualiza
  .NET 1-3 meses antes de outras linguagens)

Nenhuma das vantagens é bloqueante ou decisiva. Placar técnico consolidado:
**Java 18/18 vs .NET 17/18** — empate virtual.

### Riscos da migração (independente do stack escolhido)

| Risco                                                         | Probabilidade | Mitigação                                                                 |
| ------------------------------------------------------------- | ------------- | ------------------------------------------------------------------------- |
| Regressão de qualidade de extração após port dos prompts      | Média         | Rodar os 39 docs do baseline contra o novo código antes do cutover        |
| Introdução de bugs no BFF de auth (fluxo OIDC é sutil)        | Média         | Usar libs de primeira linha (Spring Security / ASP.NET Core), não rolar próprio |
| Perda de velocidade de iteração em prompts LLM                | Baixa         | Manter prompts em YAML/JSON externo, não hardcoded no código compilado     |
| Divergência operacional enquanto 2 versões coexistem          | Alta          | Cutover único por ambiente, não deploy paralelo longo                     |
| Imagem final maior (JVM/dotnet vs Python slim)                | Certa         | Aceitar. Ambos ~200-300 MB são normais em UBI. Não é critério relevante.  |

## Razões para **manter** Python (contrafactual)

Um ADR honesto precisa tratar o "do nothing" com o mesmo rigor que trata a
mudança. Há argumentos materiais a favor de não migrar:

### 1. Python é a linguagem-referência para Azure AI

Ao contrário da maioria dos serviços Azure (Storage, Compute, Service Bus),
onde .NET é a linguagem de referência, **para Azure AI / Cognitive Services
a Microsoft lança SDKs em Python primeiro**, com Java e .NET seguindo 1-6
meses depois. Em abril/2026:

- `azure-ai-inference` (cliente unificado para o Foundry, incluindo Mistral)
  está **GA em Python** e ainda **BETA em Java e .NET**
- Features novas do Azure OpenAI (structured outputs, prompt caching,
  distillation) aparecem em Python antes
- Libs complementares críticas para LLM apps — `instructor`, `pydantic`,
  `pandas` para análise de resultados — **não têm equivalente oficial** em
  Java ou .NET

Migrar significa aceitar conscientemente um atraso estrutural de 1-6 meses
para adotar novos recursos do Foundry e reescrever manualmente o que em
Python hoje é `pip install`.

### 2. Velocidade de iteração em prompt engineering

A aplicação depende de **prompt engineering contínuo**. O benchmark de
paridade (86% com Mistral Large 3) só foi atingido após dezenas de iterações
em prompts, temperatura por modelo, formato de JSON schema, tratamento de
output. Esse ciclo é:

1. Alterar prompt → 2. Rodar 3 docs → 3. Ver diff → 4. Ajustar → repetir.

Em Python, esse ciclo é **segundos** (REPL, Jupyter, hot reload). Em Java
ou .NET, é **dezenas de segundos** (compilação + restart). Para um
codebase maduro, isso é tolerável. Para um codebase que ainda está sendo
afinado em cima de LLMs, **a migração vai desacelerar a melhoria de
qualidade** por vários meses.

### 3. Custo de migração é concreto; benefício é difuso

| Item                                              | Estimativa               |
| ------------------------------------------------- | ------------------------ |
| Migração backend + frontend (6-10 dev-weeks)      | **R$ 60-120k** (1-2 sêniores) |
| Risco de regressão na qualidade (86% → ?)         | **Alto em 3 meses**      |
| Congelamento de novas features durante o port    | **6-8 semanas**          |
| **Alternativa: "Python literacy" pro time**       |                          |
| 2 devs pares do time aprendem Python básico       | **R$ 5-15k** (bootcamp + onboarding) |
| Documentação do codebase + runbook operacional    | **1-2 dev-weeks**        |
| Pair programming de 2 incidentes reais            | **~8h**                  |

A alternativa **"manter Python + investir em onboarding do time"** custa
~10% da migração e entrega ~70-80% do benefício (eliminar o bus factor).
Essa é uma comparação que o ADR anterior ignorou.

### 4. Bus factor real vs. percebido

O "silo Python" é um problema **se e somente se** atualmente existe 1 única
pessoa que entende o codebase. Se 2+ pessoas já conseguem dar manutenção,
o silo é percebido, não real — e a mitigação certa é **documentar melhor
e treinar uma terceira pessoa**, não reescrever 4.000 LOC.

Perguntas que o líder do time precisa responder antes de decidir:

- Quantas pessoas hoje conseguem abrir um PR neste repo sem pedir ajuda?
- Se o autor original sair amanhã, em quanto tempo outro dev sênior do time
  consegue resolver um bug crítico? (Não "entender tudo" — só resolver 1 bug.)
- Python é ativamente **proibido** pela governança de tech ou apenas
  "não-padrão"? São coisas muito diferentes.

### 5. 2.223 LOC é pequeno

O backend Python tem 2.223 LOC — é um codebase **pequeno**. Um dev
competente consegue ler e entender a arquitetura inteira em 1-2 dias, mesmo
sem experiência prévia em Python. A síntese "linguagem diferente = silo" é
verdadeira para monolitos de 50k+ LOC, questionável para ~2k LOC.

### 6. Reescrever trava o roadmap

Durante as 6-10 dev-weeks de reescrita, o time **não entrega features
novas** — só reproduz o existente. Para uma ferramenta em evolução ativa
(multi-schema foi lançado na semana passada, 3scale está sendo configurado
agora, novos modelos LLM chegam toda semana no Foundry), isso é um custo
real de oportunidade. Se houver features com deadline externo nos próximos
2 meses, a migração está contraindicada.

---

## Recomendação

**A decisão não é binária entre "migrar" ou "manter".** Há um espectro, e a
escolha correta depende de condições do time que este ADR não tem como
saber sem input humano. O quadro abaixo prescreve:

| Cenário                                                                           | Decisão                                          |
| --------------------------------------------------------------------------------- | ------------------------------------------------ |
| **Bus factor = 1** e nenhum outro dev consegue contribuir                         | **Migrar** (Java ou .NET, indiferente)           |
| **Governança Orizon proíbe explicitamente Python em produção**                    | **Migrar**                                       |
| **Libs corporativas internas indispensáveis só existem em Java/.NET**             | **Migrar**                                       |
| **Bus factor ≥ 2** + Python é "não-padrão" mas não proibido + roadmap com pressão | **Manter + investir em literacy + documentação** |
| **Aplicação ainda em evolução ativa de prompts e modelos**                        | **Manter** (ao menos até estabilizar)            |
| **Tudo acima indeciso + nenhuma urgência organizacional**                         | **Manter** (o custo da migração é concreto, o benefício é incerto) |

**Recomendação default (se nenhum cenário crítico se aplica):** **Manter
Python e investir 1-2 dev-weeks em mitigação do silo**:

1. **Documentar** o codebase com ênfase em pontos não-óbvios (cascata de LLM,
   fallback OCR, BFF de auth)
2. **Runbook operacional** para incidentes comuns (Redis offline, modelo
   fora, token OIDC expirado)
3. **Pair programming** de 1-2 incidentes reais com 2 devs pares do time
4. **Code walkthrough** gravado para onboarding futuro
5. **Reavaliar em 6 meses** — se o silo continuar sendo um problema real
   mensurável (não percebido), retomar este ADR

**Se a governança ou bus factor exigirem migração**: escolher entre Java e
.NET é indiferente tecnicamente (placar 18/18 vs 17/18). Escolher pelo pool
de devs dominante no time. Sem dominância clara, **default = Java Spring
Boot + Angular**, por dois motivos marginais:

1. Spring Security OIDC é marginalmente mais maduro que ASP.NET Core
2. Auto-instrumentation OTel em Java é zero-code (agent `.jar`)

> ⚠️ **Nota sobre a recomendação anterior deste ADR**: uma versão anterior
> recomendava .NET 8 como tie-breaker, baseada na premissa (incorreta) de que
> Microsoft prioriza .NET para SDKs Azure AI. Correção: para **AI
> especificamente**, Python é a linguagem-referência; Java e .NET ficam atrás.
> Essa premissa foi revista e o tie-breaker default foi trocado para Java.

## Plano de execução (se aprovado)

1. **Semana 0**: criar branch `feat/rewrite-dotnet` (ou `-java`), manter
   Python em produção intocado
2. **Semana 1-2**: POC do endpoint `POST /api/extract` + integração Azure
   Document Intelligence, validar com 3 documentos do baseline
3. **Semana 3-4**: portar os 13 endpoints restantes, auth BFF, schema store
   Redis, telemetria
4. **Semana 4**: Angular — setup standalone components, rotas Extract /
   Schemas / Sobre, HTTP interceptor JWT, design system Orizon
5. **Semana 5**: integração contínua, rodar 39-doc regression suite
   Python contra o novo backend, exigir ≥ 85% de paridade
6. **Semana 6**: deploy em `dev`, smoke test, canary em `hml`
7. **Semana 7**: cutover em `prd` com freeze curto (~30 min por ser
   `strategy: Recreate`)
8. **Semana 7+1**: remover repositório Python (tag final antes da exclusão),
   atualizar docs, arquivar Dockerfile Python

## Custo x benefício em uma linha

| Dimensão          | Status                                                       |
| ----------------- | ------------------------------------------------------------ |
| **Custo**         | 6-10 dev-weeks (1-2 pessoas, ~1,5-2 meses calendário)        |
| **Benefício**     | Eliminação de silo Python; código manutenível pelo time inteiro |
| **Risco técnico** | Baixo — SDKs GA em ambos os stacks                           |
| **Recomendação**  | **APROVAR migração. Escolher stack pelo pool de devs do time.** |

## Decisão

> _A ser preenchida pelo comitê de arquitetura após review deste ADR._

- [ ] Aprovado — stack escolhido: `Java Spring Boot + Angular` _ou_ `C# .NET 8 + Angular`
- [ ] Aprovado com ressalvas: ________________________________________
- [ ] Rejeitado — justificativa: ______________________________________
- [ ] Postponed — revisitar em: ______________________________________

---

**Anexos:**

- [`research/orizon-stack-inventory.md`](research/orizon-stack-inventory.md) — stacks padrão reconhecidos
- [`research/sdk-parity-matrix.md`](research/sdk-parity-matrix.md) — paridade técnica Java vs .NET
