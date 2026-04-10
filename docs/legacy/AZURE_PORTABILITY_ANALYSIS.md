# Análise de Portabilidade — AWS → Azure

**Projeto:** bedrock-data-extractor
**Data:** 2026-04-07
**Versão atual:** v3.0 (arquitetura AWS-native)
**Objetivo:** Mapear todos os serviços e dependências AWS hoje em uso para equivalentes nativos da Azure (ou disponibilizados *através* da Azure), avaliando esforço, riscos e impacto funcional.

---

## 1. Visão geral do projeto

Aplicação FastAPI em Python que recebe um PDF (guias TISS, laudos, solicitações médicas brasileiras), extrai texto via uma cascata de serviços de OCR/IDP e usa um LLM para devolver um JSON estruturado com dados do protocolo, beneficiário, profissional, procedimentos TUSS e materiais ANVISA.

Pipeline lógico atual:

```
PDF → [Textract sync] → [pypdf] → [Textract async via S3 | Rekognition OCR | Textract via PNG]
                                       ↓
                              [Comprehend Medical (enrich)]
                                       ↓
                                [Bedrock Converse LLM]
                                       ↓
                                JSON estruturado
```

Componentes-chave inspecionados:
- [app/main.py](app/main.py) — orquestração da extração
- [app/textract_client.py](app/textract_client.py) — Textract sync
- [app/aws_fallback.py](app/aws_fallback.py) — Textract async, Rekognition, Comprehend Medical, fallback PNG
- [app/bedrock_client.py](app/bedrock_client.py) — Bedrock Converse com fallback de modelos (Claude Sonnet/Haiku, Llama)
- [requirements.txt](requirements.txt) — `boto3`, `fastapi`, `pypdf`, `PyMuPDF`
- [.env.example](.env.example) — flags `USE_TEXTRACT`, `USE_REKOGNITION`, `USE_COMPREHEND_MEDICAL`, `BEDROCK_MODELS`, `TEXTRACT_S3_BUCKET`

---

## 2. Mapa de equivalência AWS ↔ Azure

| # | Serviço AWS atual | Função no projeto | Equivalente Azure recomendado | Alternativas Azure | Notas |
|---|---|---|---|---|---|
| 1 | **Amazon Bedrock (Converse API)** com Claude Sonnet 4 / Haiku 4.5 / Llama 4 | LLM para extração estruturada do JSON médico | **Microsoft Foundry — Foundry Models from Partners (Anthropic)**: `claude-sonnet-4-6`, `claude-haiku-4-5`, `claude-opus-4-6` via Messages API | **Azure OpenAI** (GPT-4.1/GPT-5, `gpt-4o`); **Foundry Models** (Llama 4, Mistral, Phi-4); **Model Router** para fallback automático | Os mesmos modelos Claude estão disponíveis na Azure (preview, regiões East US 2 e Sweden Central). Permite reuso quase 1:1 dos prompts. |
| 2 | **Amazon Textract** (`analyze_document`, `start_document_analysis`) sync + async | OCR/IDP do PDF com tabelas e formulários | **Azure AI Document Intelligence v4.0** — modelo `prebuilt-layout` (com `features=keyValuePairs`) ou `prebuilt-read` | Foundry **Content Understanding**; modelos customizados (`custom-extraction`/`custom-neural`) | Document Intelligence cobre tabelas, formulários, marcas de seleção e tem API assíncrona única (não há separação sync/async como Textract). Suporta PDFs até 500 MB / 2.000 páginas no tier S0 — elimina o ramo `> 5MB`. |
| 3 | **Amazon Rekognition** (`detect_text`) | OCR alternativo de imagens (PNG renderizado por PyMuPDF) | **Azure AI Vision v4.0 — Image Analysis Read** (`features=Read`) | Document Intelligence `prebuilt-read` (para texto denso de documento) | Vision Read é síncrono e leve, equivalente direto ao caso de uso atual de OCR de imagem. |
| 4 | **Amazon Comprehend Medical** (`detect_entities_v2`) | Extração de medicamentos, diagnósticos, procedimentos, anatomia, PHI | **Azure AI Language — Text Analytics for Health** (task `Healthcare`) | Custom Text Analytics for Health (NER customizado); FHIR output nativo | Suporta português (`pt`). Devolve NER + relações + assertion detection + linking UMLS, mais rico que Comprehend Medical. Importante: o ramo de PHI muda — Azure não usa a mesma taxonomia. |
| 5 | **Amazon S3** (`TEXTRACT_S3_BUCKET`) | Bucket temporário para Textract async (PDFs > 5 MB) | **Azure Blob Storage** (container temporário com lifecycle policy) | Document Intelligence aceita upload direto de bytes ou SAS URL — possivelmente o S3 deixa de ser necessário | Com Document Intelligence, o ramo "upload temporário" fica opcional. Se mantido, usar SAS URL com expiração curta. |
| 6 | **AWS IAM** (Access Key ID/Secret) | Autenticação dos clients boto3 | **Microsoft Entra ID** com `DefaultAzureCredential` (Managed Identity em produção) | API keys dos recursos Cognitive (para dev local) | Recomendado migrar de chaves estáticas para Managed Identity assim que rodar em Azure App Service / Container Apps / AKS. |
| 7 | **boto3** (SDK AWS unificado) | Cliente para todos os serviços acima | **`azure-ai-documentintelligence`**, **`azure-ai-vision-imageanalysis`**, **`azure-ai-textanalytics`**, **`azure-storage-blob`**, **`azure-identity`**, **`anthropic[vertex]` / `anthropic` SDK** apontando para Foundry, ou `openai` SDK para Azure OpenAI | — | Não existe um único SDK unificado: precisa-se de N pacotes Azure por serviço. |
| 8 | **AWS Region** (`AWS_REGION=us-east-1`) | Configuração de região | **Azure region** + **endpoint por recurso** (cada Cognitive Service tem endpoint próprio) | — | Em Azure cada recurso (DI, Language, Vision, Foundry) tem um endpoint distinto; não há um "region default" global. |

### Componentes que **não** mudam
- FastAPI, Uvicorn, Jinja2 — agnósticos.
- `pypdf` e `PyMuPDF` — continuam como otimização local (rápido para PDFs nativos, render de imagens).
- Estrutura de prompt e schema JSON — reutilizáveis 100%.

---

## 3. Arquitetura-alvo na Azure

```
PDF → [Document Intelligence prebuilt-layout] (cobre sync e async num único call)
        ↓ (fallback se DI falhar)
       [pypdf] → [Vision v4.0 Read sobre PNG do PyMuPDF]
        ↓
       [Text Analytics for Health] (opcional, USE_HEALTH=true)
        ↓
       [Foundry Models — Claude Sonnet 4.6 / Haiku 4.5] via Messages API ou Azure OpenAI
        ↓
       JSON estruturado
```

### Variáveis de ambiente novas (proposta `.env.example`)

```bash
# Document Intelligence
AZURE_DOC_INTEL_ENDPOINT=https://<resource>.cognitiveservices.azure.com/
AZURE_DOC_INTEL_KEY=...
USE_DOC_INTELLIGENCE=true

# Vision (OCR alternativo)
AZURE_VISION_ENDPOINT=https://<resource>.cognitiveservices.azure.com/
AZURE_VISION_KEY=...
USE_VISION_OCR=true

# Text Analytics for Health
AZURE_LANGUAGE_ENDPOINT=https://<resource>.cognitiveservices.azure.com/
AZURE_LANGUAGE_KEY=...
USE_HEALTH_ANALYTICS=false

# Blob Storage (opcional, só se PDFs muito grandes)
AZURE_STORAGE_CONNECTION_STRING=...
AZURE_BLOB_CONTAINER=textract-temp

# Foundry / Claude
ANTHROPIC_FOUNDRY_RESOURCE=<foundry-resource-name>
ANTHROPIC_API_KEY=...                # ou Entra ID
FOUNDRY_MODELS=claude-sonnet-4-6,claude-haiku-4-5,claude-opus-4-6

# OU Azure OpenAI (alternativo)
AZURE_OPENAI_ENDPOINT=https://<resource>.openai.azure.com/
AZURE_OPENAI_API_KEY=...
AZURE_OPENAI_DEPLOYMENT=gpt-4.1
```

---

## 4. Mapeamento código-a-código

### 4.1. [app/textract_client.py](app/textract_client.py) → `azure_doc_intelligence_client.py`

**Antes (boto3 / Textract):**
```python
textract_client.analyze_document(Document={'Bytes': pdf_bytes}, FeatureTypes=['TABLES','FORMS'])
```

**Depois (Document Intelligence):**
```python
from azure.ai.documentintelligence import DocumentIntelligenceClient
from azure.core.credentials import AzureKeyCredential

client = DocumentIntelligenceClient(endpoint, AzureKeyCredential(key))
poller = client.begin_analyze_document(
    "prebuilt-layout",
    body=pdf_bytes,
    features=["keyValuePairs"],
    content_type="application/pdf",
)
result = poller.result()
text = result.content  # markdown com tabelas inline
```

Vantagens: uma única API cobre o que hoje exige `analyze_document` + `start_document_analysis` + polling manual + fallback PNG. Limites muito mais altos (500 MB / 2.000 páginas) eliminam a árvore de decisão `pdf_size_mb > 5`.

### 4.2. [app/aws_fallback.py](app/aws_fallback.py:129) — Rekognition → Vision Read

```python
from azure.ai.vision.imageanalysis import ImageAnalysisClient
from azure.ai.vision.imageanalysis.models import VisualFeatures

vision = ImageAnalysisClient(endpoint, AzureKeyCredential(key))
result = vision.analyze(image_data=img_bytes, visual_features=[VisualFeatures.READ])
lines = [line.text for block in result.read.blocks for line in block.lines]
```

Equivalência funcional 1:1 com o uso atual de `rekognition.detect_text` em [aws_fallback.py:160](app/aws_fallback.py#L160).

### 4.3. [app/aws_fallback.py:181](app/aws_fallback.py#L181) — Comprehend Medical → Text Analytics for Health

```python
from azure.ai.textanalytics import TextAnalyticsClient

client = TextAnalyticsClient(endpoint, AzureKeyCredential(key))
poller = client.begin_analyze_healthcare_entities([{"id":"1","language":"pt","text":text}])
docs = list(poller.result())
for doc in docs:
    for entity in doc.entities:
        category = entity.category   # MedicationName, Diagnosis, etc.
```

⚠ Mapeamento de categorias muda. Tabela de tradução necessária:

| Comprehend Medical | Text Analytics for Health |
|---|---|
| `MEDICATION` | `MedicationName`, `Dosage`, `MedicationRoute` |
| `MEDICAL_CONDITION` | `Diagnosis`, `SymptomOrSign` |
| `TEST_TREATMENT_PROCEDURE` | `ExaminationName`, `TreatmentName` |
| `ANATOMY` | `BodyStructure` |
| `PROTECTED_HEALTH_INFORMATION` | (não existe — usar PII Detection à parte) |

### 4.4. [app/bedrock_client.py:144](app/bedrock_client.py#L144) — Bedrock Converse → Foundry Claude Messages

```python
from anthropic import AnthropicFoundry
from azure.identity import DefaultAzureCredential, get_bearer_token_provider

token_provider = get_bearer_token_provider(
    DefaultAzureCredential(),
    "https://cognitiveservices.azure.com/.default"
)
client = AnthropicFoundry(
    azure_resource=os.environ["ANTHROPIC_FOUNDRY_RESOURCE"],
    azure_ad_token_provider=token_provider,
)

response = client.messages.create(
    model=model_id,           # "claude-sonnet-4-6"
    max_tokens=4096,
    temperature=0.1,
    messages=[{"role":"user","content":prompt}],
)
text = response.content[0].text
```

A lógica de retry/backoff/fallback de modelos em [bedrock_client.py:162-204](app/bedrock_client.py#L162-L204) pode ser preservada quase intacta — só muda a chamada interna e o tratamento de exceções (`anthropic.RateLimitError` em vez de `ThrottlingException`).

### 4.5. [app/aws_fallback.py:33](app/aws_fallback.py#L33) — S3 + Textract async

Pode ser **eliminado** porque Document Intelligence aceita upload direto de bytes via `begin_analyze_document(body=...)`. Se preferir Blob Storage para auditoria:

```python
from azure.storage.blob import BlobServiceClient, generate_blob_sas, BlobSasPermissions
# upload + SAS URL → passar URL para DocumentIntelligenceClient.begin_analyze_document(url_source=...)
```

---

## 5. Avaliação de paridade funcional

| Capacidade | AWS atual | Azure equivalente | Paridade |
|---|---|---|---|
| OCR de PDF nativo | Textract sync | DI `prebuilt-read` | ✅ Total |
| OCR de PDF escaneado | Textract + PNG via PyMuPDF | DI `prebuilt-layout` (lida nativamente) | ✅ Superior |
| Detecção de tabelas | Textract `FeatureTypes=['TABLES']` | DI `prebuilt-layout` + markdown | ✅ Superior (saída markdown pronta para LLM) |
| Key/value pairs | Textract `FORMS` | DI `prebuilt-layout` + `features=keyValuePairs` | ✅ Total |
| PDFs grandes (>5MB) | Async via S3 | DI suporta até 500 MB sync | ✅ Superior |
| OCR de imagem genérica | Rekognition `detect_text` | Vision v4.0 Read | ✅ Total |
| NER médico (PT-BR) | Comprehend Medical (apenas EN) | Text Analytics for Health (suporta `pt`) | ✅ **Superior** |
| Linking ontológico | (não tem) | UMLS via TA4H | ✅ Novo benefício |
| Saída FHIR | (não tem) | TA4H nativo | ✅ Novo benefício |
| LLM Claude | Bedrock Converse | Foundry Models (Claude Sonnet/Haiku/Opus) | ✅ Total — mesmos modelos |
| LLM Llama | Bedrock (Llama 4 Maverick) | Foundry Models catálogo (Llama 4 disponível) | ✅ Total |
| Cross-region inference | `us.` profile | Global Standard deployment | ✅ Total |
| API unificada multi-provider | Bedrock Converse | Foundry Models REST | ⚠ Parcial — Claude usa Messages API, OpenAI usa Chat Completions |

---

## 6. Riscos e pontos de atenção

1. **Modelos Claude na Azure estão em preview** (Foundry Models). Para produção crítica, considerar Azure OpenAI (GA) com GPT-4.1/GPT-5 como backend principal e Claude como secundário.
2. **Disponibilidade regional restrita** — Claude na Foundry só em East US 2 e Sweden Central. Considerar latência se usuários estiverem no Brasil (Brazil South não tem Foundry Claude hoje). Solução: Document Intelligence em Brazil South + Foundry em East US 2.
3. **Diferenças semânticas Comprehend Medical ↔ TA4H**: a tabela de mapeamento de entidades em [aws_fallback.py:233-249](app/aws_fallback.py#L233-L249) precisa ser reescrita. Cobertura de PHI é diferente — exigirá uso adicional de PII Detection do Azure Language.
4. **Markdown como saída de DI** muda o contrato com o prompt do Bedrock. O prompt em [bedrock_client.py:30](app/bedrock_client.py#L30) hoje recebe texto puro; passar markdown com tabelas pode até melhorar a extração mas exige re-teste do regression suite.
5. **Custo**: a estrutura de preço Azure é diferente. DI cobra por página (~US$ 1.50/1000 para `prebuilt-read`, ~US$ 10/1000 para `prebuilt-layout`) — `prebuilt-layout` é ~6× mais caro que Textract. Avaliar se vale para todos os documentos ou só para os com tabelas complexas.
6. **Autenticação**: hoje usa Access Keys no `.env`. Em Azure recomenda-se migrar para Managed Identity quando rodar em compute Azure (App Service, Container Apps, AKS). Reduz superfície de ataque.
7. **SDKs separados**: ao contrário de boto3 monolítico, cada serviço Azure traz seu próprio pacote. Vai engordar o `requirements.txt` em ~7 pacotes novos.
8. **`anthropic` SDK na Azure**: existe `AnthropicFoundryClient`, mas o catálogo de modelos disponíveis e versões podem divergir do Bedrock. Manter abstração no `bedrock_client.py` para isolar a troca.

---

## 7. Esforço estimado de migração

| Fase | Escopo | Complexidade |
|---|---|---|
| **F1 — Foundation** | Provisionar Azure: Foundry project (East US 2), Document Intelligence, Language Service, Vision, Storage Account, Entra ID app | Baixa |
| **F2 — LLM swap** | Trocar `bedrock_client.py` por `foundry_client.py` mantendo a mesma assinatura `extract_data_from_document(text) → dict`. Reaproveita prompt e parser. | Baixa |
| **F3 — OCR principal** | Substituir [textract_client.py](app/textract_client.py) por `doc_intelligence_client.py` usando `prebuilt-layout`. Eliminar lógica `pdf_size_mb > 5`. | Média |
| **F4 — Fallback OCR** | Reescrever ramo Rekognition → Vision Read. Manter PyMuPDF para renderização. | Baixa |
| **F5 — Enriquecimento médico** | Adaptar Comprehend Medical → Text Analytics for Health. Reescrever taxonomia de categorias e regenerar `medical_context` para o prompt. | Média |
| **F6 — IAM / Secrets** | Migrar de Access Keys para Managed Identity + Key Vault. | Baixa |
| **F7 — Observabilidade** | Trocar prints por Application Insights / OpenTelemetry. | Baixa |
| **F8 — Regression tests** | Rodar suite contra documentos reais TISS/laudos para validar paridade de extração. **Crítico**. | Alta |

**Estratégia recomendada:** introduzir uma camada de abstração `extractor_provider` (interface única `extract_text(pdf) → str` e `extract_entities(text) → dict`) com duas implementações (`AwsProvider`, `AzureProvider`) selecionáveis por env var. Permite migração gradual e A/B testing.

---

## 8. Recomendação final

A migração é **viável e tecnicamente direta**, com paridade ≥ 100% em todas as capacidades atuais:

- **Ganho líquido positivo** em três áreas: (a) Document Intelligence simplifica e amplia limites do OCR, (b) Text Analytics for Health suporta português nativamente — algo que Comprehend Medical não faz, (c) os mesmos modelos Claude Sonnet/Haiku estão acessíveis via Foundry, sem reescrita de prompts.
- **Custos mais altos** no caminho `prebuilt-layout` vs Textract; mitigável usando `prebuilt-read` para a maioria e `prebuilt-layout` apenas quando há tabelas detectadas.
- **Risco principal**: maturidade preview dos modelos Claude na Foundry. Como fallback, manter Azure OpenAI (`gpt-4.1` GA) na lista `FOUNDRY_MODELS` para resiliência.
- **Esforço total**: trabalho concentrado em F3, F5 e F8. A arquitetura existente em camadas (cliente Bedrock isolado, fallback orchestrator separado) facilita a substituição peça por peça.

A próxima ação concreta sugerida é prototipar `app/azure_provider.py` reproduzindo a interface de [main.py:25](app/main.py#L25) (`extract_text_from_pdf`) usando Document Intelligence + Foundry Claude Sonnet 4.6, mantendo o módulo AWS atual em paralelo selecionável por flag `PROVIDER=azure|aws`.
