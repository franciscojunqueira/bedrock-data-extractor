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
- **Python 3.8+** - Linguagem de programação
- **Boto3** - SDK AWS para Python
- **pypdf** - Extração de texto de PDFs
- **pytesseract** - OCR para documentos escaneados
- **pdf2image** - Conversão de PDF para imagem

### Frontend
- **HTML5** - Estrutura
- **CSS3** - Estilização moderna com gradientes
- **JavaScript Vanilla** - Interatividade sem frameworks pesados
- **Jinja2** - Template engine

### Infraestrutura
- **Amazon Bedrock** - Serviço de IA gerenciado
- **Claude 3 Sonnet** - Modelo LLM da Anthropic
- **Meta Llama 3** - Modelos open-source de fallback
- **Tesseract OCR** - Engine de reconhecimento de texto

## 📸 Demo

![Interface Principal](docs/screenshot-main.png)
*Interface de upload e visualização de dados extraídos*

---

## 📍 Pré-requisitos

### Requisitos do Sistema
- **Python 3.8+**
- **macOS, Linux ou Windows**
- **Tesseract OCR** instalado
- **Poppler** instalado (para pdf2image)

### Requisitos AWS
- Conta AWS ativa
- Credenciais AWS configuradas (Access Key + Secret Key)
- Acesso ao **Amazon Bedrock**
- Pelo menos um modelo habilitado:
  - Claude 3 Sonnet (recomendado) ou
  - Meta Llama 3 (70B ou 8B)

## 🔧 Instalação

### 1️⃣ Clone o repositório

```bash
git clone https://github.com/franciscojunqueira/bedrock-data-extractor.git
cd bedrock-data-extractor
```

### 2️⃣ Instale dependências do sistema

**macOS:**
```bash
brew install poppler tesseract tesseract-lang
```

**Ubuntu/Debian:**
```bash
sudo apt-get update
sudo apt-get install -y poppler-utils tesseract-ocr tesseract-ocr-por
```

**Windows:**
```powershell
# Instale via Chocolatey
choco install poppler tesseract
```

### 3️⃣ Crie ambiente virtual Python

```bash
python3 -m venv venv
source venv/bin/activate  # No Windows: venv\Scripts\activate
```

### 4️⃣ Instale dependências Python

```bash
pip install -r requirements.txt
```

### 5️⃣ Configure credenciais AWS

**Opção 1 - Variáveis de ambiente (recomendado para desenvolvimento):**
```bash
export AWS_ACCESS_KEY_ID=sua_access_key
export AWS_SECRET_ACCESS_KEY=sua_secret_key
export AWS_REGION=us-east-1
```

**Opção 2 - AWS CLI (recomendado para produção):**
```bash
aws configure
```

**Opção 3 - Arquivo .env:**
```bash
cp .env.example .env
# Edite .env com suas credenciais
```

## 📁 Estrutura do Projeto

```
aws-bedrock-pdf-2-form/
├── app/
│   ├── __init__.py
│   ├── main.py              # Aplicação FastAPI
│   ├── bedrock_client.py    # Cliente Amazon Bedrock
│   └── templates/
│       └── index.html       # Interface web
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

## 🔐 Segurança

- Nunca commite suas credenciais AWS no código
- Use IAM roles quando executar em ambiente AWS
- Configure políticas de acesso mínimo necessário para o Bedrock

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

## 🏛️ Arquitetura

```
┌───────────────────┐
│   Upload PDF      │
│  (Frontend)      │
└────────┬─────────┘
         │
         ↓
┌────────┴─────────┐
│   FastAPI        │
│   (Backend)      │
└────────┬─────────┘
         │
    ┌────┼────┐
    │         │
    ↓         ↓
┌──────┐  ┌────────┐
│ pypdf │  │ OCR    │
│       │  │ (fallback)
└──┬───┘  └───┬────┘
    └─────┬────┘
          │ Texto extraído
          ↓
  ┌───────┴───────┐
  │ Amazon Bedrock  │
  │  - Claude 3     │
  │  - Llama 3      │
  │    (fallback)   │
  └───────┬───────┘
          │ JSON estruturado
          ↓
  ┌───────┴───────┐
  │   Frontend      │
  │  (Visualização) │
  └────────────────┘
```

## 🐞 Troubleshooting

### Erro: "Model use case details have not been submitted"

**Solução:** Acesse o [Bedrock Playground](https://console.aws.amazon.com/bedrock/home?region=us-east-1#/chat-playground) e tente usar o modelo Claude 3 Sonnet. Isso forçará a habilitação do modelo.

### Erro: "pytesseract: command not found"

**Solução:** Instale o Tesseract OCR:
```bash
# macOS
brew install tesseract

# Ubuntu/Debian  
sudo apt-get install tesseract-ocr
```

### Erro: "Unable to get page count. Is poppler installed?"

**Solução:** Instale o Poppler:
```bash
# macOS
brew install poppler

# Ubuntu/Debian
sudo apt-get install poppler-utils
```

### OCR extrai texto com erros

**Solução:** 
- Aumente o DPI na conversão (linha 54 do `app/main.py`): `dpi=300` → `dpi=600`
- Use PDFs de melhor qualidade
- Considere usar Amazon Textract para documentos complexos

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
- 📦 Integração com Amazon Textract
- 🗃️ Suporte a processamento em batch
- 💾 Exportação para Excel/CSV
- 🌎 Internacionalização (i18n)
- 🧪 Testes automatizados
- 🐳 Dockerização
- ☁️ Deploy na AWS (Lambda + API Gateway)

## 🔮 Roadmap

- [ ] Integração com Amazon Textract (para PDFs complexos)
- [ ] Suporte a outros formatos (DOCX, imagens)
- [ ] Validação automática de dados extraídos
- [ ] Exportação em múltiplos formatos (Excel, CSV, JSON)
- [ ] Processamento em batch
- [ ] API REST completa
- [ ] Dashboard de análise de documentos
- [ ] Sistema de templates customizáveis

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
