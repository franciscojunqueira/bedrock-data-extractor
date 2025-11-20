# 🏗️ Arquitetura e Fluxo de Processamento

**Bedrock Data Extractor** - Documentação técnica completa da arquitetura, fluxos de dados e componentes do sistema.

---

## 📊 Visão Geral da Arquitetura

```
┌─────────────────────────────────────────────────────────────────────┐
│                        BEDROCK DATA EXTRACTOR                        │
│                     Extração Inteligente de Dados                    │
└─────────────────────────────────────────────────────────────────────┘

┌─────────────┐      ┌──────────────┐      ┌──────────────┐
│   Browser   │──────│   FastAPI    │──────│  AWS Cloud   │
│  (Frontend) │ HTTP │  (Backend)   │ API  │   Services   │
└─────────────┘      └──────────────┘      └──────────────┘
      │                      │                      │
      │                      │                      ├─ Bedrock
      │                      │                      ├─ Textract
      │                      │                      └─ IAM
      │                      │
      └──── Upload PDF ──────┘
```

---

## 🔄 Fluxo de Processamento Completo

### 1. Upload e Recepção

```
┌──────────────────────────────────────────────────────────────────────┐
│  1. UPLOAD DO DOCUMENTO                                               │
└──────────────────────────────────────────────────────────────────────┘

Usuario            Frontend                Backend
  │                   │                        │
  │  Seleciona PDF    │                        │
  ├──────────────────>│                        │
  │                   │                        │
  │  Clica "Extrair"  │                        │
  ├──────────────────>│                        │
  │                   │  POST /api/extract     │
  │                   ├───────────────────────>│
  │                   │  (multipart/form-data) │
  │                   │                        │
  │                   │  ⏳ Processando...     │
  │                   │                        ├─── Valida PDF
  │                   │                        ├─── Lê bytes
  │                   │                        └─── Inicia extração
```

### 2. Estratégia de Extração (Cascade)

```
┌──────────────────────────────────────────────────────────────────────┐
│  2. EXTRAÇÃO DE TEXTO (3 CAMADAS COM FALLBACK)                       │
└──────────────────────────────────────────────────────────────────────┘

                      PDF Bytes
                          │
                          ▼
        ┌─────────────────────────────────┐
        │ USE_TEXTRACT=true?              │
        └─────────┬───────────────┬───────┘
                 YES             NO
                  │               │
                  ▼               │
        ┌──────────────────┐     │
        │ Amazon Textract  │     │
        │ - Alta precisão  │     │
        │ - Detecta tabelas│     │
        │ - Key-value pairs│     │
        └────┬────────┬────┘     │
             │        │           │
          ✓ OK    ✗ Erro        │
             │        │           │
             │        └───────────┤
             │                    │
             └────────────────────┼──────────┐
                                  │          │
                                  ▼          ▼
                        ┌──────────────┐  ┌─────────────┐
                        │    pypdf     │  │     OCR     │
                        │  (nativo)    │  │ (Tesseract) │
                        └──────┬───────┘  └──────┬──────┘
                               │                 │
                           >50 chars?        >10 chars?
                               │                 │
                            ✓ SIM             ✓ SIM
                               │                 │
                               └────────┬────────┘
                                        │
                                        ▼
                                  Texto Extraído
                                        │
                                        ▼
                              [ Próxima Etapa ]
```

### 3. Processamento com IA (Bedrock)

```
┌──────────────────────────────────────────────────────────────────────┐
│  3. EXTRAÇÃO ESTRUTURADA COM LLM (BEDROCK)                           │
└──────────────────────────────────────────────────────────────────────┘

                    Texto Extraído
                          │
                          ▼
                ┌──────────────────┐
                │ Monta Prompt     │
                │ + Regras         │
                │ + Formato JSON   │
                └─────────┬────────┘
                          │
                          ▼
        ┌─────────────────────────────────┐
        │      Amazon Bedrock              │
        │  (Tentativa com fallback)        │
        └─────────────────────────────────┘
                          │
        ┌─────────────────┼─────────────────┐
        │                 │                 │
        ▼                 ▼                 ▼
┌─────────────┐  ┌─────────────┐  ┌─────────────┐
│  Claude 3   │  │  Llama 3    │  │  Llama 3    │
│  Sonnet     │  │  70B        │  │  8B         │
│ (preferido) │  │ (fallback)  │  │ (fallback)  │
└──────┬──────┘  └──────┬──────┘  └──────┬──────┘
       │                │                │
    ✓ OK            ✓ OK            ✓ OK
       │                │                │
       └────────────────┴────────────────┘
                        │
                        ▼
                 JSON Estruturado
                        │
                        ▼
              [ Retorna ao Frontend ]
```

### 4. Renderização no Frontend

```
┌──────────────────────────────────────────────────────────────────────┐
│  4. VISUALIZAÇÃO DOS DADOS                                           │
└──────────────────────────────────────────────────────────────────────┘

         JSON Estruturado
                │
                ▼
    ┌───────────────────────┐
    │  JavaScript Parser    │
    └───────────┬───────────┘
                │
    ┌───────────┼───────────┐
    │           │           │
    ▼           ▼           ▼
┌────────┐ ┌────────┐ ┌─────────┐
│Campos  │ │Tabelas │ │  JSON   │
│Formulá-│ │Procedi-│ │  Bruto  │
│rio     │ │mentos  │ │         │
└────────┘ └────────┘ └─────────┘
    │           │           │
    └───────────┴───────────┘
                │
                ▼
        Interface Visual
        (Dados Preenchidos)
```

---

## 🏢 Arquitetura de Componentes

```
┌─────────────────────────────────────────────────────────────────────────┐
│                         CAMADA DE APRESENTAÇÃO                          │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  ┌──────────────────────────────────────────────────────────────────┐  │
│  │                    index.html (Jinja2 Template)                   │  │
│  │  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌──────────┐        │  │
│  │  │  Upload  │  │Formulário│  │  Tabelas │  │   JSON   │        │  │
│  │  │Component │  │  Fields  │  │  Render  │  │  Viewer  │        │  │
│  │  └──────────┘  └──────────┘  └──────────┘  └──────────┘        │  │
│  │                                                                   │  │
│  │  CSS: Gradientes + Grid Layout + Responsivo                      │  │
│  │  JS:  Fetch API + DOM Manipulation + Validação                   │  │
│  └──────────────────────────────────────────────────────────────────┘  │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
                                    ↕ HTTP/JSON
┌─────────────────────────────────────────────────────────────────────────┐
│                         CAMADA DE APLICAÇÃO                             │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  ┌──────────────────────────────────────────────────────────────────┐  │
│  │                        main.py (FastAPI)                          │  │
│  │  ┌────────────────────────────────────────────────────────────┐  │  │
│  │  │  Rotas:                                                     │  │  │
│  │  │  • GET  /           → Renderiza template                   │  │  │
│  │  │  • POST /api/extract → Processa PDF                        │  │  │
│  │  │  • GET  /health     → Health check                         │  │  │
│  │  └────────────────────────────────────────────────────────────┘  │  │
│  │                                                                   │  │
│  │  ┌────────────────────────────────────────────────────────────┐  │  │
│  │  │  extract_text_from_pdf():                                  │  │  │
│  │  │  1. Tenta Textract                                         │  │  │
│  │  │  2. Fallback pypdf                                         │  │  │
│  │  │  3. Fallback OCR                                           │  │  │
│  │  └────────────────────────────────────────────────────────────┘  │  │
│  └──────────────────────────────────────────────────────────────────┘  │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
                                    ↕ Function Calls
┌─────────────────────────────────────────────────────────────────────────┐
│                         CAMADA DE SERVIÇOS                              │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  ┌─────────────────────────┐    ┌─────────────────────────┐           │
│  │  textract_client.py     │    │  bedrock_client.py      │           │
│  │  ┌────────────────────┐ │    │  ┌────────────────────┐ │           │
│  │  │ extract_text_with  │ │    │  │ call_bedrock_llm() │ │           │
│  │  │ _textract()        │ │    │  │                    │ │           │
│  │  └────────────────────┘ │    │  │ - Claude 3 Sonnet  │ │           │
│  │  ┌────────────────────┐ │    │  │ - Llama 3 70B      │ │           │
│  │  │ extract_structured │ │    │  │ - Llama 3 8B       │ │           │
│  │  │ _data_with_textract│ │    │  │   (fallback)       │ │           │
│  │  └────────────────────┘ │    │  └────────────────────┘ │           │
│  │  ┌────────────────────┐ │    │  ┌────────────────────┐ │           │
│  │  │ Helper functions:  │ │    │  │ extract_data_from  │ │           │
│  │  │ - Tabelas          │ │    │  │ _document()        │ │           │
│  │  │ - Key-value pairs  │ │    │  │                    │ │           │
│  │  │ - Blocos de texto  │ │    │  │ Prompt Template    │ │           │
│  │  └────────────────────┘ │    │  └────────────────────┘ │           │
│  └─────────────────────────┘    └─────────────────────────┘           │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
                                    ↕ AWS SDK (boto3)
┌─────────────────────────────────────────────────────────────────────────┐
│                         CAMADA DE INFRAESTRUTURA (AWS)                  │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  ┌──────────────────┐  ┌──────────────────┐  ┌──────────────────┐     │
│  │  Amazon Bedrock  │  │ Amazon Textract  │  │      AWS IAM     │     │
│  │  ┌────────────┐  │  │  ┌────────────┐  │  │  ┌────────────┐  │     │
│  │  │ Claude 3   │  │  │  │ Detect     │  │  │  │ User:      │  │     │
│  │  │ Sonnet     │  │  │  │ Document   │  │  │  │ fjunqueira │  │     │
│  │  └────────────┘  │  │  │ Text       │  │  │  │ -orizon    │  │     │
│  │  ┌────────────┐  │  │  └────────────┘  │  │  └────────────┘  │     │
│  │  │ Meta Llama │  │  │  ┌────────────┐  │  │  ┌────────────┐  │     │
│  │  │ 3 (70B/8B) │  │  │  │ Analyze    │  │  │  │ Policies:  │  │     │
│  │  └────────────┘  │  │  │ Document   │  │  │  │ - Bedrock  │  │     │
│  │                  │  │  │ (Forms,    │  │  │  │ - Textract │  │     │
│  │  Serverless      │  │  │  Tables)   │  │  │  └────────────┘  │     │
│  │  Pay-per-use     │  │  └────────────┘  │  │                  │     │
│  └──────────────────┘  └──────────────────┘  └──────────────────┘     │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
```

---

## 🔀 Fluxo de Dados Detalhado

### Fluxo Textract (quando habilitado)

```
┌───────────────────────────────────────────────────────────────────────┐
│              AMAZON TEXTRACT - FLUXO DE PROCESSAMENTO                 │
└───────────────────────────────────────────────────────────────────────┘

                      PDF Document
                           │
                           ▼
              ┌────────────────────────┐
              │   Textract Service     │
              │   (AWS Cloud)          │
              └────────────┬───────────┘
                           │
              ┌────────────┴───────────┐
              │   Análise de Páginas   │
              │   - Layout Detection   │
              │   - Text Recognition   │
              │   - Table Detection    │
              │   - Form Detection     │
              └────────────┬───────────┘
                           │
                           ▼
              ┌────────────────────────┐
              │    Blocks Structure    │
              │                        │
              │  ┌──────────────────┐  │
              │  │  PAGE Block      │  │
              │  │  └─ LINE Blocks  │  │
              │  │     └─ WORD      │  │
              │  └──────────────────┘  │
              │                        │
              │  ┌──────────────────┐  │
              │  │  TABLE Block     │  │
              │  │  └─ CELL Blocks  │  │
              │  │     └─ WORD      │  │
              │  └──────────────────┘  │
              │                        │
              │  ┌──────────────────┐  │
              │  │  KEY_VALUE_SET   │  │
              │  │  └─ KEY Block    │  │
              │  │  └─ VALUE Block  │  │
              │  └──────────────────┘  │
              └────────────┬───────────┘
                           │
                           ▼
              ┌────────────────────────┐
              │   Parser & Extractor   │
              │   (textract_client.py) │
              └────────────┬───────────┘
                           │
              ┌────────────┴───────────┐
              │                        │
              ▼                        ▼
    ┌─────────────────┐    ┌─────────────────┐
    │  Raw Text       │    │  Structured     │
    │  (sequential)   │    │  Data           │
    │                 │    │  - key_values   │
    │  LINE by LINE   │    │  - tables       │
    └─────────────────┘    └─────────────────┘
              │                        │
              └────────────┬───────────┘
                           │
                           ▼
                  Combined Output
                           │
                           ▼
                  [ Send to Bedrock ]
```

### Fluxo OCR (fallback)

```
┌───────────────────────────────────────────────────────────────────────┐
│                    OCR - FLUXO DE PROCESSAMENTO                       │
└───────────────────────────────────────────────────────────────────────┘

                      PDF Document
                           │
                           ▼
              ┌────────────────────────┐
              │   pdf2image            │
              │   (Poppler backend)    │
              └────────────┬───────────┘
                           │
                           ▼
                    Page Images (PNG)
                    DPI: 300 (default)
                           │
              ┌────────────┴───────────┐
              │  Página 1   Página 2   │ ...
              └────────────┬───────────┘
                           │
                           ▼
              ┌────────────────────────┐
              │   Tesseract OCR        │
              │   Language: por (PT-BR)│
              └────────────┬───────────┘
                           │
              ┌────────────┴───────────┐
              │   Character Recognition│
              │   - Segmentation       │
              │   - Feature Extraction │
              │   - Classification     │
              └────────────┬───────────┘
                           │
                           ▼
                    Text Output
                    (plain text)
                           │
                           ▼
              Concatenate All Pages
                           │
                           ▼
                  Complete Text
                           │
                           ▼
                  [ Send to Bedrock ]
```

---

## 🧠 Processamento LLM (Bedrock)

```
┌───────────────────────────────────────────────────────────────────────┐
│            AMAZON BEDROCK - EXTRAÇÃO ESTRUTURADA                      │
└───────────────────────────────────────────────────────────────────────┘

              Texto do Documento
                     │
                     ▼
        ┌────────────────────────┐
        │   Prompt Engineering   │
        │                        │
        │  ┌──────────────────┐  │
        │  │ System Context   │  │
        │  │ (Expert em docs  │  │
        │  │  médicos BR)     │  │
        │  └──────────────────┘  │
        │           +            │
        │  ┌──────────────────┐  │
        │  │ Document Text    │  │
        │  │ (Extracted)      │  │
        │  └──────────────────┘  │
        │           +            │
        │  ┌──────────────────┐  │
        │  │ Output Format    │  │
        │  │ (JSON Schema)    │  │
        │  └──────────────────┘  │
        │           +            │
        │  ┌──────────────────┐  │
        │  │ Extraction Rules │  │
        │  │ - CPF: numbers   │  │
        │  │ - Date: YYYY-MM  │  │
        │  │ - Empty: ""      │  │
        │  └──────────────────┘  │
        └────────────┬───────────┘
                     │
                     ▼
        ┌────────────────────────┐
        │   LLM Inference        │
        │                        │
        │   Model: Claude 3      │
        │   Temperature: 0.1     │
        │   Max Tokens: 4000     │
        └────────────┬───────────┘
                     │
                     ▼
        ┌────────────────────────┐
        │   Response Parsing     │
        │                        │
        │   Extract JSON from:   │
        │   - Markdown blocks    │
        │   - Plain JSON         │
        │   - Clean formatting   │
        └────────────┬───────────┘
                     │
                     ▼
              JSON Validated
                     │
        ┌────────────┴────────────┐
        │                         │
        ▼                         ▼
  ┌──────────┐            ┌──────────┐
  │Protocolo │            │Beneficiá-│
  │- NumGuia │            │rio       │
  │- Data    │            │- CPF     │
  │- Espec.  │            │- Nome    │
  └──────────┘            │- etc...  │
        │                 └──────────┘
        │                         │
        ├─────────┬───────────────┤
        │         │               │
        ▼         ▼               ▼
  ┌──────────┐ ┌──────────┐ ┌──────────┐
  │Profission│ │Procedimen│ │Materiais │
  │al        │ │tos TUSS  │ │ANVISA    │
  └──────────┘ └──────────┘ └──────────┘
        │         │               │
        └─────────┴───────────────┘
                  │
                  ▼
           Complete JSON
                  │
                  ▼
         [ Return to Client ]
```

---

## 🔐 Segurança e Autenticação

```
┌───────────────────────────────────────────────────────────────────────┐
│                    FLUXO DE AUTENTICAÇÃO AWS                          │
└───────────────────────────────────────────────────────────────────────┘

    Application
        │
        ▼
┌───────────────┐
│ Boto3 Client  │
│ (AWS SDK)     │
└───────┬───────┘
        │
        ▼
┌───────────────────────────────────┐
│   Credentials Resolution Order    │
│                                   │
│   1. Environment Variables        │
│      AWS_ACCESS_KEY_ID            │
│      AWS_SECRET_ACCESS_KEY        │
│      AWS_REGION                   │
│                                   │
│   2. ~/.aws/credentials           │
│      [default]                    │
│      aws_access_key_id = ...      │
│      aws_secret_access_key = ...  │
│                                   │
│   3. IAM Role (EC2/Lambda)        │
│      Temporary credentials        │
└───────────┬───────────────────────┘
            │
            ▼
    ┌───────────────┐
    │   AWS IAM     │
    │   Service     │
    └───────┬───────┘
            │
            ▼
    ┌───────────────────────────┐
    │   Policy Evaluation       │
    │                           │
    │   User: your-iam-user     │
    │                           │
    │   Policies:               │
    │   ✓ bedrock:InvokeModel   │
    │   ✓ textract:Detect...    │
    │   ✓ textract:Analyze...   │
    └───────┬───────────────────┘
            │
        ALLOW/DENY
            │
            ▼
    ┌───────────────┐
    │  API Request  │
    │  to Service   │
    └───────────────┘
```

---

## 📈 Métricas e Observabilidade

```
┌───────────────────────────────────────────────────────────────────────┐
│                        LOGS E MONITORAMENTO                           │
└───────────────────────────────────────────────────────────────────────┘

    Aplicação
        │
        ├─── Console Logs
        │    ├─ "📄 Usando Amazon Textract..."
        │    ├─ "✓ Texto extraído com OCR: 4156 caracteres"
        │    ├─ "⏳ Tentando modelo: Claude 3 Sonnet..."
        │    └─ "✓ Sucesso com Meta Llama 3 8B"
        │
        ├─── HTTP Logs (Uvicorn)
        │    ├─ "GET / HTTP/1.1" 200 OK
        │    ├─ "POST /api/extract HTTP/1.1" 200 OK
        │    └─ "GET /health HTTP/1.1" 200 OK
        │
        └─── Error Tracking
             ├─ Exception traces
             ├─ AWS SDK errors
             └─ Validation errors

    Métricas de Performance:
    ┌──────────────────────────────────┐
    │ Tempo de Processamento (médio)   │
    │ - Upload: ~100ms                 │
    │ - Textract: 1-2s                 │
    │ - pypdf: <100ms                  │
    │ - OCR: 5-15s (3 páginas)         │
    │ - Bedrock: 3-8s                  │
    │ Total: 8-25s                     │
    └──────────────────────────────────┘
```

---

## 💾 Estrutura de Dados

### Entrada (PDF)
```json
{
  "type": "multipart/form-data",
  "field": "file",
  "content_type": "application/pdf",
  "max_size": "5MB (Textract sync limit)"
}
```

### Saída (JSON Estruturado)
```json
{
  "protocolo": {
    "numeroGuia": "string",
    "dataAtendimento": "YYYY-MM-DD",
    "especialidade": "string"
  },
  "beneficiario": {
    "cpf": "string (numbers only)",
    "nomeCompleto": "string",
    "dataNascimento": "YYYY-MM-DD",
    "sexo": "string",
    "emails": ["string[]"],
    "telefones": ["string[]"]
  },
  "profissionalAtendente": {
    "conselho": "string (CRM, CRO, etc)",
    "estadoConselho": "string (UF)",
    "numeroRegistro": "string",
    "nomeCompleto": "string",
    "emails": ["string[]"],
    "telefones": ["string[]"]
  },
  "procedimentosSolicitados": [
    {
      "tuss": "string (código)",
      "nome": "string",
      "quantidade": "number"
    }
  ],
  "materiaisSolicitados": [
    {
      "registroAnvisa": "string",
      "nome": "string",
      "quantidade": "number"
    }
  ]
}
```

---

## 🚀 Deployment Architecture

```
┌───────────────────────────────────────────────────────────────────────┐
│                    OPÇÕES DE DEPLOYMENT                               │
└───────────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────┐
│  Opção 1: Local Development                                         │
├─────────────────────────────────────────────────────────────────────┤
│                                                                     │
│  Developer Machine                                                  │
│  ┌──────────────────┐                                              │
│  │  uvicorn         │                                              │
│  │  --reload        │                                              │
│  │  --port 8787     │                                              │
│  └────────┬─────────┘                                              │
│           │                                                         │
│           └──→ http://localhost:8787                               │
│                                                                     │
└─────────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────┐
│  Opção 2: AWS EC2                                                   │
├─────────────────────────────────────────────────────────────────────┤
│                                                                     │
│  EC2 Instance (t3.medium)                                          │
│  ┌──────────────────────────────────────────────────────────────┐  │
│  │  Nginx (Reverse Proxy)                                       │  │
│  │  └──→ Uvicorn (4 workers)                                    │  │
│  │       └──→ FastAPI App                                       │  │
│  └──────────────────────────────────────────────────────────────┘  │
│           │                                                         │
│           └──→ Public IP / Domain                                  │
│                                                                     │
│  IAM Role attached to EC2                                          │
│  (no hardcoded credentials)                                        │
└─────────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────┐
│  Opção 3: AWS Lambda + API Gateway (Serverless)                    │
├─────────────────────────────────────────────────────────────────────┤
│                                                                     │
│  ┌─────────────┐      ┌─────────────┐      ┌─────────────┐       │
│  │   API GW    │──────│   Lambda    │──────│   Bedrock   │       │
│  │             │      │   Function  │      │  + Textract │       │
│  └─────────────┘      └─────────────┘      └─────────────┘       │
│         │                    │                                     │
│         │                    └──→ S3 (large files)                │
│         │                                                          │
│         └──→ https://api.domain.com                               │
│                                                                     │
│  Cold Start: 2-5s                                                  │
│  Warm: <500ms                                                      │
└─────────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────┐
│  Opção 4: Docker Container                                          │
├─────────────────────────────────────────────────────────────────────┤
│                                                                     │
│  ┌──────────────────────────────────────────────────────────────┐  │
│  │  Docker Image                                                │  │
│  │  ┌────────────────────────────────────────────────────────┐  │  │
│  │  │ FROM python:3.11-slim                                  │  │  │
│  │  │ RUN apt-get install tesseract-ocr poppler-utils       │  │  │
│  │  │ COPY requirements.txt .                                │  │  │
│  │  │ RUN pip install -r requirements.txt                    │  │  │
│  │  │ COPY app/ ./app/                                       │  │  │
│  │  │ CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0"]  │  │  │
│  │  └────────────────────────────────────────────────────────┘  │  │
│  └──────────────────────────────────────────────────────────────┘  │
│                                                                     │
│  Deploy to:                                                         │
│  - AWS ECS Fargate                                                 │
│  - AWS EKS                                                         │
│  - Google Cloud Run                                                │
│  - Azure Container Instances                                       │
└─────────────────────────────────────────────────────────────────────┘
```

---

## 🔧 Configuração e Variáveis de Ambiente

```
┌───────────────────────────────────────────────────────────────────────┐
│                    VARIÁVEIS DE CONFIGURAÇÃO                          │
└───────────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────┐
│  AWS Credentials (Required)                                          │
├─────────────────────────────────────────────────────────────────────┤
│  AWS_ACCESS_KEY_ID           = "AKIA..."                           │
│  AWS_SECRET_ACCESS_KEY       = "secret..."                         │
│  AWS_REGION                  = "us-east-1"                         │
└─────────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────┐
│  Feature Flags (Optional)                                            │
├─────────────────────────────────────────────────────────────────────┤
│  USE_TEXTRACT                = "true"  | "false"                   │
│  (default: true)                                                    │
│                                                                     │
│  When true:  Textract → pypdf → OCR                                │
│  When false: pypdf → OCR                                            │
└─────────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────┐
│  Application (Optional)                                              │
├─────────────────────────────────────────────────────────────────────┤
│  PORT                        = 8787                                │
│  HOST                        = "0.0.0.0"                           │
│  RELOAD                      = "true" (dev only)                   │
│  WORKERS                     = 4 (production)                      │
└─────────────────────────────────────────────────────────────────────┘
```

---

## 📚 Referências Técnicas

### AWS Services
- **Amazon Bedrock**: https://aws.amazon.com/bedrock/
- **Amazon Textract**: https://aws.amazon.com/textract/
- **AWS IAM**: https://aws.amazon.com/iam/

### Python Libraries
- **FastAPI**: https://fastapi.tiangolo.com/
- **Boto3**: https://boto3.amazonaws.com/v1/documentation/api/latest/index.html
- **Tesseract**: https://github.com/tesseract-ocr/tesseract
- **pypdf**: https://pypdf.readthedocs.io/

### Standards
- **TISS (Brasil)**: http://www.ans.gov.br/prestadores/tiss-troca-de-informacao-de-saude-suplementar
- **JSON Schema**: https://json-schema.org/

---

**Versão:** 2.0  
**Última atualização:** 2025-11-20  
**Autor:** Francisco Junqueira  
**Licença:** MIT
