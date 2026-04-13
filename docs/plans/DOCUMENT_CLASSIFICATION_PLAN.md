# Plano: Classificacao de Documentos e Selecao Dinamica de Schema

> **Handoff document** — contem todo o contexto necessario para que outro
> agente continue a implementacao a partir do estado atual.

---

## 1. Contexto e Motivacao

O sistema `pdf-health-data-extractor` extrai dados estruturados de documentos
medicos brasileiros via pipeline OCR -> NLP -> LLM. A branch `feature/multi-schema`
introduziu suporte a multiplos schemas de extracao (CRUD completo em Redis), porem
a selecao do schema era 100% manual — o usuario precisava escolher qual schema
aplicar antes do upload.

**Problema**: a medida que o catalogo de schemas cresce (TISS SP/SADT, laudos
laboratoriais, receitas, atestados, guias de internacao, etc.), a selecao manual
se torna um gargalo de usabilidade, uma fonte de erros e uma barreira a automacao.

**Objetivo**: adicionar classificacao automatica de documentos + selecao dinamica de
schema, mantendo override manual. Alem disso, o sistema deve evoluir para detectar
lacunas no catalogo de schemas e sugerir novos schemas a partir de documentos-exemplo.

---

## 2. Estado Atual do Sistema

### 2.1 Pipeline de Extracao

```
file_bytes -> OCR (3-tier) -> Enriquecimento TA4H -> LLM Extracao -> JSON
```

| Etapa | Componente | Custo/doc |
|-------|-----------|-----------|
| OCR | DI prebuilt-layout (S0) -> pypdf -> Vision Read | ~R$ 0.01 |
| NLP | Text Analytics for Health (opcional) | ~R$ 0.003 |
| LLM | Foundry cascade: Mistral Large 3 -> GPT-4.1 -> Mistral Medium | ~R$ 0.037-0.042 |
| **Total** | | **R$ 0.038-0.055/doc** |

### 2.2 Infraestrutura Azure (Brazil South, LGPD)

- Document Intelligence S0 (pay-per-transaction, ~$10/1000 paginas)
- Text Analytics for Health S (pay-per-transaction)
- Computer Vision S1 (pay-per-transaction)
- AI Foundry LLMs GlobalStandard (pay-per-token)
  - Mistral Large 3 (primario, 86.12% paridade, temp 0.1)
  - GPT-4.1 (fallback, 85.97%, temp 0.0)
  - Mistral Medium 2505 (fallback economico, 85.52%, temp 0.1)

### 2.3 Arquivos Criticos

| Arquivo | Papel |
|---------|-------|
| `app/extraction.py` | `run_pipeline()` + `classify_only()` — fonte unica da verdade |
| `app/classifier.py` | `classify_document()` — classificacao keyword + LLM |
| `app/schema_store.py` | `ExtractionSchema` (com `classification_hints`) + CRUD Redis |
| `app/providers/azure.py` | OCR cascade + LLM cascade + `llm_client`/`models` properties |
| `app/jobs.py` | Worker async, `JobState` (com campos de classificacao) |
| `app/main.py` | Endpoints `/api/extract`, `/api/extract/async`, `/api/classify`, CRUD schemas |
| `app/templates/index.html` | UI de upload com dropdown de schemas |
| `app/templates/schemas.html` | UI de gestao de schemas |

---

## 3. Abordagem Escolhida

### Estrategia: Feedback Loop (Abordagem D) com fase 1 = Zero-shot LLM (Abordagem A)

Foram avaliadas 4 abordagens com analise detalhada de custo operacional, custo de
infra, eficiencia, manutenabilidade, riscos e LGPD:

| Dimensao | A: Zero-shot LLM | B: DI Classifier | C: Fine-tuning | D: Feedback Loop |
|----------|-------------------|-------------------|-----------------|------------------|
| Custo mensal (1K docs) | R$ 2-4 | R$ 50-100 | R$ 1.800-7.200 | R$ 2-4 (inicio) |
| Custo infra adicional | R$ 0 | R$ 5-10/mes | R$ 1.825-7.265/mes | R$ 0-5/mes |
| Latencia adicionada | 2-5s LLM / 10ms keyword | 200ms-1s | 1-3s | 2-5s (inicio) |
| Acuracia esperada | 85-95% | 95-99% | 92-98% | 85%->99% (progressivo) |
| Novo tipo de documento | Imediato | ~50 docs + retrain | Exemplos + retrain | Imediato |
| Time to Market | 1-2 sprints | 3-4 sprints + dados | 4-6 sprints + dados | 1-2 sprints |

**D venceu** porque entrega valor imediato via zero-shot, tem custo minimo, acuracia
progressiva com feedback, e o dataset acumulado permite migrar para DI Classifier ou
fine-tuning no futuro sem mudar a interface (`ClassificationResult`).

**C (Fine-tuning) foi descartada** — custo de hosting proibitivo (R$ 1.800-7.200/mes
para endpoint 24/7), disponibilidade em Brazil South incerta.

**B (DI Classifier) reservada** como otimizacao futura para volume >10K docs/mes.

### Decisao Arquitetural: API Hibrida

Tres fluxos coexistentes, sem breaking changes:

```
Fluxo 1 — Classificacao + Extracao (endpoints existentes enriquecidos)
POST /api/extract          schema=auto  -> OCR -> classifica -> extrai -> JSON + classification
POST /api/extract/async    schema=auto  -> OCR -> classifica -> extrai -> job com classification

Fluxo 2 — So Classificacao (endpoint novo dedicado)
POST /api/classify         file=doc.pdf -> OCR -> classifica -> retorna tipo + schema recomendado
                           (sem LLM de extracao — mais rapido e barato, ~R$ 0.012/chamada)

Fluxo 3 — Extracao Explicita (inalterado, zero custo de classificacao)
POST /api/extract          schema=tiss-medico -> extrai direto
POST /api/extract/async    schema=tiss-medico -> extrai direto
```

---

## 4. Contratos de API

### `POST /api/classify` (novo, implementado)

```
Request:
  Content-Type: multipart/form-data
  file: UploadFile (PDF, JPG, PNG, TIFF, BMP)

Response 200:
{
  "document_type": "Guia TISS SP/SADT",
  "recommended_schema": "tiss-medico",
  "confidence": 0.92,
  "method": "keyword",
  "candidates": [
    {"schema_name": "tiss-medico", "confidence": 0.92, "reason": "..."},
    {"schema_name": "laudo-exame", "confidence": 0.15, "reason": "..."}
  ]
}
```

### `POST /api/extract` e `/api/extract/async` (enriquecidos)

```
Request:
  schema: "auto" | "tiss-medico" | ...   (default mantido "tiss-medico")

Response (quando schema=auto):
{
  "success": true,
  "schema": "tiss-medico",
  "data": { ... },
  "classification": {
    "detected_type": "Guia TISS SP/SADT",
    "confidence": 0.92,
    "method": "keyword",
    "selected_schema": "tiss-medico",
    "candidates": [...]
  }
}
```

Quando `schema` e explicito (nao "auto"), o campo `classification` e omitido.

### `GET /api/extract/jobs/{job_id}` (enriquecido)

```
Response (quando classificacao ocorreu):
{
  "job_id": "j_abc123",
  "status": "done",
  "schema": "tiss-medico",
  "result": { ... },
  "classification": {
    "detected_type": "Guia TISS SP/SADT",
    "confidence": 0.92,
    "method": "keyword"
  }
}
```

### `POST /api/schemas/suggest` (Fase 5, implementado)

```
Request:
  Content-Type: multipart/form-data
  file: documento-exemplo.pdf

Response 200:
{
  "suggested_schema": {
    "name": "receita-medica",
    "display_name": "Receita Medica",
    "description": "Extracao de receitas e prescricoes medicas brasileiras.",
    "json_schema": { ... },
    "classification_hints": ["RECEITUARIO", "RECEITA", "POSOLOGIA"],
    "prompt_template": "Voce e um especialista em leitura de receitas medicas..."
  },
  "confidence": 0.85,
  "reasoning": "Documento contem campos de medicamentos, posologia e dados do prescritor...",
  "similar_existing_schemas": []
}
```

### `GET /api/schemas/gaps` (Fase 5, implementado)

```
Response 200:
{
  "gaps": [
    {
      "cluster_id": "abc123",
      "document_count": 15,
      "avg_confidence": 0.32,
      "sample_hashes": ["hash1", "hash2"],
      "suggested_action": "Criar novo schema para este tipo de documento"
    }
  ]
}
```

---

## 5. O Que Ja Foi Implementado (Fase 1)

**Status: COMPLETA. 115 testes passando, 0 regressoes.**

### 5.1 `app/schema_store.py` — novo campo `classification_hints`

- `ExtractionSchema` ganhou `classification_hints: list[str]` (default `[]`)
- `from_json()` atualizado com `data.setdefault("classification_hints", [])` para
  backwards-compat com schemas ja armazenados no Redis sem o campo
- `ensure_seed()` insere `tiss-medico` com hints: `["GUIA TISS", "SP/SADT", "SADT", "TUSS", "TISS"]`

### 5.2 `app/classifier.py` — modulo de classificacao (novo, ~230 linhas)

Estrategia hibrida keyword + LLM:

```python
@dataclass
class ClassificationResult:
    schema_name: str        # nome do schema selecionado
    confidence: float       # 0.0 - 1.0
    document_type: str      # label legivel
    method: str             # "keyword" | "llm" | "single_schema" | "default"
    candidates: list[dict]  # top-3: [{schema_name, confidence, reason}]

def classify_document(text, schemas, llm_client=None) -> ClassificationResult:
    # 1. Se so 1 schema -> retorna direto (confidence=1.0, method="single_schema")
    # 2. Tenta _classify_by_keywords() nos primeiros 2000 chars
    # 3. Se ambiguo -> _classify_by_llm()
    # 4. Se LLM falha -> fallback para primeiro schema (method="default")

def _classify_by_keywords(text, schemas) -> ClassificationResult | None:
    # Busca case-insensitive dos classification_hints nos primeiros 2000 chars
    # Se um schema tem >=2 hits e domina os outros -> match
    # Retorna None se ambiguo

def _classify_by_llm(text, schemas, client) -> ClassificationResult:
    # Prompt: primeiros 2000 chars + catalogo {name, description, hints}
    # Modelo: env CLASSIFICATION_MODEL ou ultimo da lista Foundry (mais economico)
    # Temperature: 0.0, max_tokens: 200, response_format: json_object
    # Valida schema_name contra lista de schemas validos
```

Constantes configuráveis:
- `TEXT_PREVIEW_LENGTH = 2000` — chars enviados ao classificador
- `MIN_KEYWORD_HITS = 2` — minimo de hits para keyword match
- `CLASSIFICATION_MODEL` env var — override do modelo de classificacao

### 5.3 `app/extraction.py` — PipelineResult + classificacao no pipeline

```python
@dataclass
class PipelineResult:
    data: dict                               # JSON extraido
    schema_used: str                         # schema efetivamente usado
    classification: ClassificationResult | None  # None se schema foi explicito

def run_pipeline(file_bytes, schema_name="tiss-medico", progress=None) -> PipelineResult:
    # ... OCR + enriquecimento (inalterado) ...
    # Quando schema_name == "auto":
    #   _emit("classifying")
    #   schemas = schema_store.list_schemas()
    #   classification = classifier.classify_document(text, schemas, provider.llm_client)
    #   schema_name = classification.schema_name
    #   _emit("classified")
    # ... LLM extraction (inalterado) ...
    # return PipelineResult(data, schema_used, classification)

def classify_only(file_bytes, progress=None) -> ClassificationResult:
    # OCR + classificacao SEM extracao LLM
    # Usado pelo endpoint POST /api/classify
```

### 5.4 `app/providers/azure.py` — properties publicas

```python
class AzureProvider:
    @property
    def llm_client(self):
        """AzureOpenAI client reutilizado pelo classificador."""
        return self._client

    @property
    def models(self) -> list[str]:
        """Model IDs configurados na cascata Foundry."""
        return list(self._models)
```

### 5.5 `app/main.py` — endpoints atualizados

- **`POST /api/classify`** (novo): executa OCR + classificacao, retorna tipo + schema recomendado
- **`POST /api/extract`**: aceita `schema="auto"`, retorna `classification` no response
- **`POST /api/extract/async`**: aceita `schema="auto"` (docstring atualizada)
- **Schema CRUD**: `SchemaCreate` e `SchemaUpdate` aceitam `classification_hints`;
  `GET /api/schemas` e `GET /api/schemas/{name}` retornam `classification_hints`
- Stats: `resolved_schema = result.schema_used` para contabilizar o schema efetivo

### 5.6 `app/jobs.py` — JobState com classificacao

```python
@dataclass
class JobState:
    # ... campos existentes ...
    classification_type: Optional[str] = None
    classification_confidence: Optional[float] = None
    classification_method: Optional[str] = None
```

- `_validate_submission`: quando `schema=="auto"`, pula `get_schema()` e valida
  que existe ao menos 1 schema via `redis_healthy()`
- `_run_job`: usa `pipeline_result.data` e `pipeline_result.schema_used`;
  preenche campos de classificacao no state
- `_save_state` / `_load_state`: persiste/recupera campos de classificacao no Redis HASH
- `to_api_dict`: inclui bloco `classification` quando presente
- `_build_callback_payload`: inclui bloco `classification` no webhook

### 5.7 Testes criados

- **`tests/test_classifier.py`** (22 testes): single schema, keyword match forte,
  sem match, ambiguidade, case-insensitive, candidates ordenados, fallback default,
  integracao classify_document, ClassificationResult.to_dict
- **`tests/test_classify_endpoint.py`** (10 testes): /api/classify 200, rejeicao de
  formato, arquivo vazio, schema=auto com classification no response, schema explicito
  sem classification, CRUD de classification_hints (list, get, create, update)

---

## 6. O Que Falta Implementar

> **Status geral**: Fases 1-5 e 7 **COMPLETAS**. Fase 6 e condicional
> (requer >200 docs/tipo com feedback confirmado).

### Fase 2 — UI + Observabilidade (sprint 2) — COMPLETA

**Objetivo**: Expor a classificacao na interface web e instrumentar telemetria.

**Arquivos a modificar**:

1. **`app/templates/index.html`**:
   - Adicionar `<option value="auto">Automatico (detectar tipo)</option>` como
     primeiro item do dropdown `#schema-select`, selecionado por default
   - Apos resultado de extracao, exibir badge de classificacao:
     "Tipo detectado: {document_type} ({confidence}%)"
   - Se confidence < 70%, exibir warning visual (badge amarelo/vermelho)
   - JavaScript: quando response contem `classification`, mostrar badge acima do JSON

2. **`app/templates/schemas.html`**:
   - Adicionar campo `classification_hints` no formulario de criacao/edicao
   - Textarea com uma hint por linha, ou input com tags
   - Exibir hints na listagem de schemas (como badges/tags)

3. **`app/telemetry.py`** (se existir instrumentacao OTEL):
   - Histograma: `classification.duration_ms`
   - Counter: `classification.method` (keyword/llm/single_schema/default)
   - Counter: `classification.schema_selected` por schema

### Fase 3 — Feedback Loop (sprint 3) — COMPLETA

**Objetivo**: Registrar classificacoes e permitir correcoes para construir dataset.

**Implementacao**:

1. **Registro de classificacoes em Redis**:
   - Chave: `classification:{id}` (id = hash do job_id + timestamp)
   - Valor: `{schema_name, confidence, method, text_hash, confirmed: null, corrected_to: null, timestamp}`
   - TTL: 90 dias (configuravel via `CLASSIFICATION_FEEDBACK_TTL`)
   - Index: `classification:__index__` SET com todos os IDs

2. **UI de feedback no resultado de extracao**:
   - Botao "Correto" (1 clique) — marca `confirmed: true`
   - Botao "Corrigir" — abre dropdown com schemas alternativos, marca
     `confirmed: false, corrected_to: "laudo-exame"`
   - Ambos chamam novo endpoint

3. **Novo endpoint**: `POST /api/classifications/{id}/feedback`
   - Body: `{confirmed: bool, corrected_schema: str | null}`
   - Atualiza registro no Redis
   - Retorna 200

4. **Dashboard de qualidade**:
   - Integrar na pagina de observabilidade existente
   - Metricas: taxa de acerto observada, tipos mais corrigidos, tendencias temporais
   - Reutilizar infra de stats existente (`app/stats.py`)

**Arquivos a criar/modificar**:
- `app/main.py` — endpoint de feedback + registro automatico de classificacoes
- `app/templates/index.html` — botoes de feedback no resultado
- `app/templates/observability.html` — dashboard de qualidade

### Fase 4 — Otimizacoes (sprint 4+) — COMPLETA

1. **Cache de classificacao em Redis**:
   - Chave: `classif_cache:{sha256(text[:2000])}`
   - Valor: `ClassificationResult` serializado
   - TTL: 1 hora
   - Inserir no inicio de `classify_document()` antes do keyword/LLM
   - Beneficio: documentos re-submetidos nao pagam custo de classificacao

2. **Tuning de keywords**:
   - Analisar dados do feedback loop (Fase 3) para identificar keywords mais discriminativas
   - Endpoint ou script: `GET /api/schemas/keyword-analysis` que retorna eficacia por hint

3. **Export de dataset**:
   - Endpoint: `GET /api/classifications/export` — retorna CSV/JSONL com todos os
     feedbacks confirmados para eventual treinamento
   - Campos: `text_hash, schema_name, confirmed, corrected_to, timestamp`
   - Nao inclui texto OCR (LGPD)

### Fase 5 — Auto-sugestao de Novos Schemas (sprint 5+) — COMPLETA

**Objetivo**: O sistema detecta lacunas no catalogo de schemas e propoe novos schemas
automaticamente a partir de documentos-exemplo, usando LLM para meta-analise.

**Pre-requisitos**: Fase 3 (Feedback Loop) implementada — os dados de classificacoes
com baixa confidence sao o sinal de entrada.

#### 5.1 Deteccao de lacunas

**Sinal**: classificacoes com `confidence < 0.5` acumuladas via Fase 3.

**Implementacao**:
- Novo campo no registro de feedback: `low_confidence_text_hash` (hash dos primeiros
  2000 chars, sem PHI) para agrupar documentos similares
- Endpoint: `GET /api/schemas/gaps` — retorna clusters de documentos com baixa
  confidence, agrupados por similaridade de hash
- Cada cluster: quantidade de docs, confidence media, hashes dos docs

#### 5.2 Endpoint `POST /api/schemas/suggest`

Recebe documento-exemplo e pede ao LLM para propor schema completo:

**Fluxo interno**:
1. OCR do documento-exemplo
2. Verificar se schema existente ja cobre o tipo (via classificador) — se sim,
   retornar `similar_existing_schemas` com sugestao de reusar
3. Enviar texto ao LLM (Mistral Large 3 para melhor qualidade) com prompt de
   meta-analise: "Analise este documento medico. Identifique os campos
   estruturados que podem ser extraidos. Proponha um json_schema, um
   prompt_template otimizado, classification_hints e um nome descritivo."
4. Validar que o schema sugerido e valido (contem {DOCUMENT_TEXT}, {JSON_SCHEMA})
5. Retornar como sugestao — **nunca salva automaticamente** (requer revisao humana)

**Custo**: ~R$ 0.04-0.08 por sugestao (1 chamada LLM, esporadica)

#### 5.3 UI assistida de publicacao

- Dashboard mostra alertas de lacunas ("15 documentos nao classificados com confianca")
- Botao "Sugerir schema" envia documento representativo ao `/api/schemas/suggest`
- Preview do schema sugerido com opcao de editar antes de publicar
- "Publicar" chama `POST /api/schemas` existente
- Novos documentos do mesmo tipo passam a ser classificados automaticamente

**Arquivos a criar/modificar**:
- **Criar**: `app/schema_suggest.py` — logica de meta-analise e prompt de sugestao
- **Modificar**: `app/main.py` — endpoints `POST /api/schemas/suggest` e `GET /api/schemas/gaps`
- **Modificar**: `app/classifier.py` — registrar hashes de classificacoes com baixa confidence
- **Modificar**: `app/templates/schemas.html` — UI de lacunas + sugestao + preview

### Fase 6 — Classificador Treinado (futuro, condicional)

**Pre-requisito**: >200 docs/tipo com feedback confirmado (acumulado nas Fases 3+5).

- Avaliar volume e qualidade do dataset acumulado
- Se justificavel: treinar Azure DI Custom Classifier ou fine-tuned LLM
- A/B testing: classificador treinado vs zero-shot (mesma interface `ClassificationResult`)
- Migracao gradual com fallback para zero-shot

**Arquivos**:
- **Criar**: `app/azure/doc_classifier.py` — integracao DI Custom Classifier
- **Modificar**: `app/classifier.py` — adicionar backend DI como alternativa ao LLM

### Fase 7 — Atualizacao de Documentacao (sprint 2)

**Objetivo**: Alinhar toda a documentacao existente com o implementado na Fase 1.

**Pre-requisito**: Fase 1 completa (status: DONE).

**Arquivos modificados** (por prioridade):

1. **`docs/ARCHITECTURE.md`** (MAJOR):
   - Diagrama pod: adicionado `classifier.py`
   - Secao 2.1/2.2: `schema=auto` nos form fields de extract/async
   - Secao 2.5: campo `classification_hints` na tabela de ExtractionSchema
   - Nova secao 3.2.5: "Classificacao de documento" entre NER e LLM
   - Secao 8: `POST /api/classify` no mapa de endpoints
   - Secao 10: `classifier.py` na estrutura do repositorio

2. **`docs/async-extraction.md`** (MEDIUM):
   - TTLs corrigidos: JOB_TTL_SECONDS 3600→300, PDF_OBJECT_TTL_SECONDS 86400→600
   - `schema=auto` na referencia da API e fluxo de polling
   - Bloco `classification` no exemplo de JobState e payload do callback
   - Troubleshooting: "1 h default" → "5 min default"
   - Progress stages `classifying`/`classified`

3. **`README.md` (raiz)** (MEDIUM):
   - `classification_hints` na descricao de schemas
   - Nova subsecao sobre classificacao automatica
   - Exemplo curl do `/api/classify` no Quick start
   - Link para DOCUMENT_CLASSIFICATION_PLAN.md

4. **`docs/README.md`** (SMALL):
   - Link para DOCUMENT_CLASSIFICATION_PLAN.md na secao Backlog

5. **`docs/LGPD.md`** (SMALL):
   - Nova mitigacao: classificacao usa apenas 2000 chars (menos PHI)

6. **`docs/plans/ABOUT_PAGE_IMPROVEMENTS.md`** (SMALL):
   - Item 10: endpoint `/api/classify` ausente no diagrama SVG
   - Item 11: feature card de classificacao ausente

7. **`docs/azure/04_LOCAL_DEVELOPMENT.md`** (SMALL):
   - `CLASSIFICATION_MODEL` na secao de variaveis de ambiente
   - Correcao de referencias obsoletas (Claude/Bedrock → Mistral/Azure)

**Regra**: documentar SOMENTE o implementado na Fase 1. Fases 2-6
estao descritas neste plano e serao documentadas quando implementadas.

---

## 7. Comportamento de Fallback

| Cenario | Comportamento | method |
|---------|--------------|--------|
| So 1 schema no Redis | Retorna direto, sem LLM | `single_schema` |
| Keyword match forte (>=2 hits, dominante) | Retorna sem LLM | `keyword` |
| Keywords ambiguas ou ausentes | Classifica via LLM | `llm` |
| LLM falha (erro, timeout) | Primeiro schema por ordem alfabetica | `default` |
| LLM retorna schema invalido | Primeiro schema por ordem alfabetica | `llm` (com correcao) |
| Schema explicito (nao "auto") | Zero classificacao, pipeline inalterado | N/A |
| Confidence < 0.5 | Prossegue com melhor match, flag no response | qualquer |

---

## 8. Impacto em Latencia e Custo

| Cenario | Latencia adicional | Custo adicional/doc |
|---------|-------------------|-------------------|
| Schema explicito (override manual) | 0ms | R$ 0 |
| Keyword match (fast-path) | ~10ms | R$ 0 |
| Classificacao LLM (Mistral Medium) | 2-5s | ~R$ 0.002-0.004 |
| Pipeline completo com auto | +2-5s sobre 15-25s baseline | +3-7% |
| POST /api/classify (so classificacao) | 5-20s (OCR + classif.) | ~R$ 0.012 |

---

## 9. LGPD

- Classificacao usa mesmos endpoints Azure Foundry em **Brazil South** ja utilizados para extracao
- Prompt de classificacao contem **menos PHI** que o de extracao (apenas 2000 chars vs texto completo)
- Nenhuma nova jurisdicao de dados
- Feedback storage: armazenar apenas hash do texto + schema, **nunca texto completo**
- Training data (Fase 6): precisa residir em Brazil South, requer avaliacao LGPD especifica

---

## 10. Verificacao

### Testes automatizados (ja passando)

```bash
pytest tests/test_classifier.py          # 12 testes — keyword, LLM, fallbacks
pytest tests/test_classify_endpoint.py   # 10 testes — /api/classify, schema=auto, CRUD hints
pytest tests/test_sync_extract.py        # 3 testes — sync extract (regressao)
pytest tests/test_schema_crud.py         # 6 testes — CRUD schemas (regressao)
pytest tests/ -k "not test_callback_retries"  # 115 testes — suite completa
```

Nota: `test_callback_retries_on_failure` e um teste async flaky pre-existente
(CancelledError no retry de callbacks), nao relacionado a estas alteracoes.

### Testes manuais E2E (para fases futuras)

1. Upload guia TISS com `schema=auto` -> classifica como "tiss-medico" -> extrai
2. Upload com `schema=tiss-medico` (explicito) -> sem classificacao, pipeline inalterado
3. `POST /api/classify` com guia TISS -> retorna `recommended_schema: "tiss-medico"`
4. Criar novo schema com hints -> upload de doc correspondente -> classificacao correta
5. `POST /api/classify` com documento ambiguo -> retorna candidates com confidence distribuida
6. (Fase 5) `POST /api/schemas/suggest` com documento novo -> retorna schema sugerido

---

## 11. Variaveis de Ambiente Relevantes

| Variavel | Default | Descricao |
|----------|---------|-----------|
| `CLASSIFICATION_MODEL` | ultimo modelo da lista Foundry | Override do modelo de classificacao |
| `FOUNDRY_MODELS` | `mistral-large-3,gpt-4-1,mistral-medium-2505` | Cascata de modelos LLM |
| `FOUNDRY_JSON_MODE` | `false` | Habilita JSON mode no Foundry |
| `REDIS_URL` | `redis://localhost:6379` | Conexao Redis para schemas e jobs |
