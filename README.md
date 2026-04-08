# 🏥 Bedrock Data Extractor (v3.0)

Aplicação web para extração automática de dados estruturados de documentos médicos brasileiros (guias TISS, laudos, solicitações de órteses, próteses e materiais especiais) usando **Amazon Bedrock** com modelos LLM de última geração.

**Versão 3.0** - Arquitetura 100% AWS-native, sem dependências locais pesadas.

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![AWS Bedrock](https://img.shields.io/badge/AWS-Bedrock-orange.svg)](https://aws.amazon.com/bedrock/)
[![AWS Textract](https://img.shields.io/badge/AWS-Textract-orange.svg)](https://aws.amazon.com/textract/)
[![AWS Comprehend](https://img.shields.io/badge/AWS-Comprehend%20Medical-orange.svg)](https://aws.amazon.com/comprehend/medical/)

📚 **[Documentação Completa](./docs/README.md)**

## 🚀 Funcionalidades

### Extração de PDF (Multi-camada)
- 📄 **Upload de documentos PDF** - Interface drag-and-drop intuitiva
- 🔍 **Extração inteligente de texto** (cascata automática):
  1. **Amazon Textract** - OCR de alta qualidade (sync até 5MB, async até 500MB)
  2. **pypdf** - Extração rápida para PDFs nativos
  3. **AWS Fallback Stack** (configurável):
     - **Rekognition** - OCR alternativo rápido
     - **Textract PNG** - Conversão PDF→PNG→Textract (máxima qualidade)

### Análise de Documentos Médicos
- 🏥 **Amazon Comprehend Medical** (opcional):
  - Detecta medicamentos, diagnósticos, procedimentos
  - Identifica CIDs e códigos médicos
  - +87% precisão em entidades médicas

### Processamento com IA
- 🤖 **Amazon Bedrock** com fallback inteligente:
  - **Claude 3 Sonnet** (Anthropic) - Modelo principal
  - **Meta Llama 3** (70B/8B) - Fallback automático
  - Retry logic com múltiplos modelos

### Extração Estruturada
- 📊 **Dados extraídos**:
  - 📋 Informações do protocolo (número da guia, data, especialidade)
  - 👤 Dados do beneficiário (CPF, nome, nascimento, contatos)
  - 👨‍⚕️ Dados do profissional atendente (conselho, registro, contatos)
  - 💊 Procedimentos solicitados (códigos TUSS)
  - 🧪 Materiais solicitados (registros ANVISA)

### Interface
- 🎨 **Web moderna** - Design responsivo com gradientes
- 📝 **JSON estruturado** - Visualização do output completo
- ⚡ **Feedback em tempo real** - Progress indicators

## 🛠️ Tecnologias

### Backend
- **FastAPI** - Framework web moderno e rápido
- **Python 3.11+** - Linguagem de programação
- **Boto3** - SDK AWS para Python
- **pypdf** - Extração de texto de PDFs nativos
- **PyMuPDF** - Conversão PDF→PNG (leve, 15MB)

### Frontend
- **HTML5** - Estrutura
- **CSS3** - Estilização moderna com gradientes
- **JavaScript Vanilla** - Interatividade sem frameworks pesados
- **Jinja2** - Template engine

### Infraestrutura AWS
- **Amazon Bedrock** - Serviço de IA gerenciado
- **Claude 3 Sonnet** - Modelo LLM da Anthropic
- **Meta Llama 3** - Modelos open-source de fallback
- **Amazon Textract** - OCR sync/async (até 500MB)
- **Amazon Rekognition** - OCR alternativo rápido
- **Amazon Comprehend Medical** - Entidades médicas HIPAA
- **Amazon S3** - Storage para PDFs grandes (async)

## 📸 Demo

![Interface Principal](docs/screenshot-main.png)
*Interface de upload e visualização de dados extraídos*

---

## 📍 Pré-requisitos

### Requisitos do Sistema
- **Python 3.11+**
- **macOS, Linux ou Windows**
- ✅ **Sem dependências de sistema** (Tesseract/Poppler não necessários na v3.0)

### Requisitos AWS
- Conta AWS ativa
- Credenciais AWS configuradas (Access Key + Secret Key)
- **Serviços AWS habilitados:**
  - ✅ **Amazon Bedrock** (Claude 3 Sonnet ou Llama 3)
  - ✅ **Amazon Textract** (incluído no free tier)
  - ⚙️ **Amazon Rekognition** (opcional, para fallback rápido)
  - ⚙️ **Amazon Comprehend Medical** (opcional, para docs médicos)
  - ⚙️ **Amazon S3** (opcional, para PDFs > 5MB)

## 🔧 Instalação

### 1️⃣ Clone o repositório

```bash
git clone https://github.com/franciscojunqueira/bedrock-data-extractor.git
cd bedrock-data-extractor
```

### 2️⃣ ~~Instale dependências do sistema~~ ✅ Não necessário na v3.0!

**v3.0** eliminou todas as dependências de sistema pesadas:
- ❌ ~~Tesseract OCR~~ → ✅ Amazon Textract/Rekognition
- ❌ ~~Poppler~~ → ✅ PyMuPDF (wheel Python)
- ❌ ~~pdf2image~~ → ✅ PyMuPDF
- ❌ ~~Pillow~~ → ✅ PyMuPDF

**Redução:** ~150MB → ~15MB de dependências!

**Pule para o passo 3️⃣**

### 3️⃣ Crie ambiente virtual Python

```bash
python3 -m venv venv
source venv/bin/activate  # No Windows: venv\Scripts\activate
```

### 4️⃣ Instale dependências Python

```bash
pip install -r requirements.txt
```

### 5️⃣ Configure variáveis de ambiente

Copie o arquivo de exemplo e edite com suas credenciais:

```bash
cp .env.example .env
# Edite .env com suas credenciais AWS
```

**Variáveis principais:**
```bash
AWS_ACCESS_KEY_ID=sua_access_key
AWS_SECRET_ACCESS_KEY=sua_secret_key
AWS_REGION=us-east-1

# Feature flags (v3.0)
USE_TEXTRACT=true
USE_REKOGNITION=false          # true=rápido, false=preciso (Textract PNG)
USE_COMPREHEND_MEDICAL=true    # Recomendado para docs médicos
TEXTRACT_S3_BUCKET=            # Opcional: para PDFs > 5MB
```

### 6️⃣ Configure credenciais AWS

**Opção 1 - Arquivo .env (recomendado - já configurado no passo 5️⃣):**
Edite o arquivo `.env` criado anteriormente.

**Opção 2 - AWS CLI (recomendado para produção):**
```bash
aws configure
```

**Opção 3 - Variáveis de ambiente shell:**
```bash
export AWS_ACCESS_KEY_ID=sua_access_key
export AWS_SECRET_ACCESS_KEY=sua_secret_key
export AWS_REGION=us-east-1
```

## 📁 Estrutura do Projeto

```
aws-bedrock-pdf-2-form/
├── app/
│   ├── __init__.py
│   ├── main.py              # Aplicação FastAPI
│   ├── bedrock_client.py    # Cliente Amazon Bedrock
│   ├── textract_client.py   # Cliente Amazon Textract
│   ├── aws_fallback.py      # AWS Fallback Stack (v3.0)
│   └── templates/
│       └── index.html       # Interface web
├── docs/
│   ├── README.md            # Índice de documentação
│   ├── ARCHITECTURE.md      # Arquitetura v3.0
│   ├── MIGRATION_V3.md      # Guia de migração v2→v3
│   ├── REKOGNITION_VS_TEXTRACT_COMPARISON.md
│   ├── COMPREHEND_MEDICAL_GUIDE.md
│   └── BEDROCK_SETUP.md     # Setup e troubleshooting
├── .env.example             # Template de configuração
├── requirements.txt
└── README.md
```

## ▶️ Como Executar

### Modo desenvolvimento (com hot-reload)

```bash
# Ative o ambiente virtual
source venv/bin/activate

# Configure as variáveis AWS (se não usou aws configure)
export AWS_ACCESS_KEY_ID=sua_key
export AWS_SECRET_ACCESS_KEY=sua_secret
export AWS_REGION=us-east-1

# Inicie o servidor
uvicorn app.main:app --reload --port 8787
```

Acesse: **http://localhost:8787**

### Modo produção

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8787 --workers 4
```

## 🎯 Como Usar

### Passo a passo

1. 🌐 **Abra a aplicação** no navegador: `http://localhost:8787`
2. 📄 **Selecione um arquivo PDF** - Clique em "Escolher arquivo" ou arraste o PDF
3. 🚀 **Clique em "Extrair Dados"** - O processamento começa automaticamente
4. ⏳ **Aguarde o processamento** - Pode levar 10-30 segundos dependendo do tamanho do PDF
5. 📊 **Visualize os dados** - Os campos serão preenchidos automaticamente:
   - Informações do protocolo
   - Dados do beneficiário  
   - Dados do profissional
   - Tabelas de procedimentos e materiais
6. 📝 **JSON bruto** - Role até o final para ver o output completo da IA

### Tipos de documentos suportados

- ✅ Guias TISS
- ✅ Solicitações de OPME (próteses/órteses)
- ✅ Laudos médicos
- ✅ Orçamentos de materiais
- ✅ PDFs nativos ou escaneados (com OCR automático)

## 🔐 Autenticação

O projeto suporta dois providers durante a migração AWS → Azure. Escolha um
configurando `PROVIDER` no `.env` e preencha apenas a seção correspondente.

### `PROVIDER=aws` (legado)

- Configure `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` / `AWS_REGION` no `.env`
  (ou use `aws configure`, ou IAM role em produção).
- Em produção na AWS, **sempre** prefira IAM role anexada à instância/task em
  vez de access keys estáticas.

### `PROVIDER=azure` (novo, recomendado)

- **Não há access keys.** A autenticação usa `DefaultAzureCredential` (Entra ID):
  - **Dev local:** rode `az login` antes de iniciar o app. O token do Azure CLI
    é consumido automaticamente.
  - **Produção:** atribua uma Managed Identity ao Container App / AKS com os
    papéis RBAC adequados (ver [`scripts/azure_configure_rbac.sh`](scripts/azure_configure_rbac.sh)).
- Os endpoints (`AZURE_DOC_INTEL_ENDPOINT`, `AZURE_FOUNDRY_ENDPOINT`, etc.) são
  gerados automaticamente pelo [`scripts/azure_provision.sh`](scripts/azure_provision.sh)
  em `.env.azure.dev`. Basta rodar `set -a && source .env.azure.dev && set +a`.

Se você encontrar qualquer variável `AZURE_*_KEY` ou `AZURE_*_CONNECTION_STRING`
no código ou no `.env.example`, é bug — por favor abra uma issue.

Documentação relacionada:

- [docs/AZURE_MIGRATION_PLAN.md](docs/AZURE_MIGRATION_PLAN.md) — fases da migração
- [docs/azure/README.md](docs/azure/README.md) — guias operacionais Azure

### Boas práticas gerais

- Nunca commite credenciais (`.env`, `.env.azure.dev` estão no `.gitignore`).
- Princípio do menor privilégio: conceda apenas os papéis RBAC / IAM estritamente
  necessários para Bedrock, Textract, Foundry, Document Intelligence, etc.

## 📝 Formato de Dados Extraídos

```json
{
  "protocolo": {
    "numeroGuia": "",
    "dataAtendimento": "YYYY-MM-DD",
    "especialidade": ""
  },
  "beneficiario": {
    "cpf": "",
    "nomeCompleto": "",
    "dataNascimento": "YYYY-MM-DD",
    "sexo": "",
    "emails": [],
    "telefones": []
  },
  "profissionalAtendente": {
    "conselho": "",
    "estadoConselho": "",
    "numeroRegistro": "",
    "nomeCompleto": "",
    "emails": [],
    "telefones": []
  },
  "procedimentosSolicitados": [
    {
      "tuss": "",
      "nome": "",
      "quantidade": 1
    }
  ],
  "materiaisSolicitados": [
    {
      "registroAnvisa": "",
      "nome": "",
      "quantidade": 1
    }
  ]
}
```

## 🏛️ Arquitetura v3.0

```
┌───────────────────┐
│   Upload PDF      │
│  (Frontend)       │
└────────┬──────────┘
         │
         ↓
┌────────┴──────────┐
│   FastAPI         │
│   (Backend)       │
└────────┬──────────┘
         │
    ┌────┼─────────────────┐
    │                       │
    ↓                       ↓
┌────────┐         ┌──────────────────┐
│Textract│ Erro →  │      pypdf       │
│ Sync   │         │   (PDF nativo)   │
└───┬────┘         └────────┬─────────┘
    │ OK                    │ Erro
    │                       ↓
    │              ┌─────────────────┐
    │              │ AWS Fallback    │
    │              │ • Rekognition   │
    │              │ • Textract PNG  │
    │              │ • Textract Async│
    │              └────────┬────────┘
    └────────┬──────────────┘
             │ Texto extraído
             ↓
    ┌────────┴─────────┐
    │ Comprehend Medical│ (opcional)
    │ Entidades médicas │
    └────────┬─────────┘
             │
             ↓
    ┌────────┴─────────┐
    │ Amazon Bedrock   │
    │ • Claude 3 Sonnet│
    │ • Llama 3 (fall) │
    └────────┬─────────┘
             │ JSON estruturado
             ↓
    ┌────────┴─────────┐
    │   Frontend       │
    │  (Visualização)  │
    └──────────────────┘
```

📚 **Arquitetura detalhada:** [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md)

## 🐞 Troubleshooting

### Erro: "Model use case details have not been submitted"

**Solução:** Acesse o [Bedrock Playground](https://console.aws.amazon.com/bedrock/home?region=us-east-1#/chat-playground) e tente usar o modelo Claude 3 Sonnet. Isso forçará a habilitação do modelo.

📚 **Guia completo:** [docs/BEDROCK_SETUP.md](./docs/BEDROCK_SETUP.md)

### Erro: AccessDeniedException (Textract/Rekognition/Comprehend)

**Solução:** Adicione as políticas IAM necessárias ao seu usuário:
- `AmazonTextractFullAccess`
- `AmazonRekognitionReadOnlyAccess` (se `USE_REKOGNITION=true`)
- `ComprehendMedicalFullAccess` (se `USE_COMPREHEND_MEDICAL=true`)
- `AmazonS3FullAccess` (se usar Textract Async para PDFs > 5MB)

### PDFs grandes (> 5MB) falham

**Solução:** Configure Textract Async:
1. Crie um bucket S3: `aws s3 mb s3://seu-bucket-textract`
2. Adicione no `.env`: `TEXTRACT_S3_BUCKET=seu-bucket-textract`
3. Suporta PDFs até 500MB

### Baixa precisão na extração de entidades médicas

**Solução:** 
- Habilite Comprehend Medical: `USE_COMPREHEND_MEDICAL=true`
- Resulta em +87% de precisão para CIDs, medicamentos, procedimentos
- Para docs escaneados, use `USE_REKOGNITION=false` (Textract PNG mais preciso)

📚 **Comparação detalhada:** [docs/REKOGNITION_VS_TEXTRACT_COMPARISON.md](./docs/REKOGNITION_VS_TEXTRACT_COMPARISON.md)

### Resposta JSON inválida da IA

**Solução:**
- O sistema tenta extrair JSON automaticamente de blocos markdown
- Se persistir, ajuste o prompt em `app/bedrock_client.py`
- Verifique os logs do servidor para debug

## 🤝 Contribuindo

Contribuições são bem-vindas! Sinta-se à vontade para:

1. Fazer fork do projeto
2. Criar uma branch para sua feature (`git checkout -b feature/AmazingFeature`)
3. Commit suas mudanças (`git commit -m 'Add some AmazingFeature'`)
4. Push para a branch (`git push origin feature/AmazingFeature`)
5. Abrir um Pull Request

### Ideias para contribuir

- 📊 Adicionar gráficos e visualizações
- 🗃️ Suporte a processamento em batch
- 💾 Exportação para Excel/CSV
- 🌎 Internacionalização (i18n)
- 🧪 Testes automatizados
- 🐳 Dockerização completa
- ☁️ Deploy na AWS (Lambda + API Gateway)
- 🔍 Busca semântica de documentos processados
- 📈 Dashboard de métricas e custos AWS

## 🔮 Roadmap

### v3.0 ✅ Concluído
- [x] Integração completa com Amazon Textract
- [x] Integração com Amazon Rekognition
- [x] Integração com Amazon Comprehend Medical
- [x] AWS Fallback Stack inteligente
- [x] Suporte a PDFs até 500MB
- [x] Redução de 90% nas dependências

### v4.0 🚧 Planejado
- [ ] Suporte a outros formatos (DOCX, imagens JPEG/PNG)
- [ ] Validação automática de dados extraídos
- [ ] Exportação em múltiplos formatos (Excel, CSV, JSON)
- [ ] Processamento em batch (múltiplos PDFs)
- [ ] API REST completa com OpenAPI
- [ ] Dashboard de análise de documentos
- [ ] Sistema de templates customizáveis
- [ ] Cache de resultados (DynamoDB)
- [ ] Autenticação e multi-tenancy

## 📝 Licença

MIT License - veja o arquivo [LICENSE](LICENSE) para detalhes.

## 👤 Autor

**Francisco Junqueira**
- GitHub: [@franciscojunqueira](https://github.com/franciscojunqueira)
- LinkedIn: [Francisco Junqueira](https://www.linkedin.com/in/franciscojunqueira/)

## ⭐ Mostre seu apoio

Se este projeto foi útil para você, considere dar uma ⭐!

---

**Made with ❤️ and 🤖 AI**
