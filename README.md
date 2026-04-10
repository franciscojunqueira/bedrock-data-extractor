# Medical Document Extractor

Extração automática de dados estruturados de documentos médicos brasileiros (guias TISS, laudos, solicitações) usando Azure AI.

## Stack

| Componente | Serviço | Modelo/Config |
|---|---|---|
| **OCR principal** | Azure AI Document Intelligence | `prebuilt-layout` (markdown) |
| **OCR fallback** | Azure AI Vision Read | PyMuPDF 300 DPI + Vision Read |
| **LLM** | Azure AI Foundry | Mistral Large 3 (primário), GPT-4.1, Mistral Medium |
| **Enriquecimento médico** | Azure AI Language | Text Analytics for Health (PT-BR nativo) |
| **Telemetria** | Azure Application Insights | OpenTelemetry auto-instrumentation |
| **Runtime** | OpenShift on-prem | `ocpdh.orizon.local` / `lab-arquitetura` |

## Quick start

```bash
# 1. Copie e configure
cp .env.example .env
# Preencha os endpoints e API keys Azure

# 2. Instale dependências
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt

# 3. Execute
uvicorn app.main:app --reload --port 8000

# 4. Teste
curl -X POST http://localhost:8000/api/extract -F "file=@documento.pdf"
```

## Dados extraídos

- Protocolo (numero da guia, data, especialidade)
- Beneficiário (CPF, nome, nascimento, contatos)
- Profissional atendente (conselho, registro, contatos)
- Procedimentos solicitados (códigos TUSS)
- Materiais solicitados (registros ANVISA)
- Entidades médicas PT-BR (medicamentos, diagnósticos, exames, anatomia)

## Deploy (OpenShift)

```bash
# Build e push
podman build --platform linux/amd64 -t quay-corp.orizon.com.br/ocpdh_lab-arquitetura/extract-documents:latest .
podman push quay-corp.orizon.com.br/ocpdh_lab-arquitetura/extract-documents:latest

# Atualizar
oc set image deployment/extract-documents extract-documents=quay-corp.orizon.com.br/ocpdh_lab-arquitetura/extract-documents:latest -n lab-arquitetura
```

## Cascata de modelos LLM

Benchmark-validated (351 chamadas, 39 docs, zero erros):

| # | Modelo | Paridade | Latência |
|---|---|---|---|
| 1 | Mistral Large 3 | 86.12% | 17.0s |
| 2 | GPT-4.1 (temp=0.0) | 85.97% | 15.6s |
| 3 | Mistral Medium 2505 | 85.22% | 14.1s |

Config per-model automática (temperatura otimizada por modelo).

## Documentação

- [Plano de migração AWS → Azure](docs/AZURE_MIGRATION_PLAN.md)
- [Relatório de paridade](docs/PARITY_REPORT.md)
- [Benchmark de modelos](docs/MODEL_BENCHMARK.md)
- [Arquitetura Azure](docs/ARCHITECTURE.md)
- [Guias de setup Azure](docs/azure/)
- [Código e docs AWS legado](app/legacy/) / [docs/legacy/](docs/legacy/)

## Rollback para AWS

```bash
# Editar .env ou secret OpenShift
PROVIDER=aws

# Requer: credenciais AWS, boto3, modelos Bedrock habilitados
```

## Licença

MIT
