from fastapi import FastAPI, File, UploadFile, Request, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
import json
from pypdf import PdfReader
import io
import traceback
import os
from dotenv import load_dotenv

# Carrega variáveis de ambiente do .env
load_dotenv()

# Fase 8 — Observabilidade: precisa rodar antes de instanciar FastAPI() para
# que a auto-instrumentação do azure-monitor-opentelemetry consiga interceptar
# o ciclo de vida da aplicação. É opt-in: sem APPLICATIONINSIGHTS_CONNECTION_STRING
# vira no-op e o app roda normalmente.
from app.telemetry import configure_telemetry  # noqa: E402
configure_telemetry(service_name="bedrock-data-extractor")

# Imports legados mantidos para compatibilidade retroativa. A Fase 2 adicionou
# a camada `app.providers`; estes módulos continuam existindo e são invocados
# por `AwsProvider`. Eles serão removidos apenas na Fase 11 (cutover).
from app.bedrock_client import extract_data_from_document
from app.textract_client import extract_text_with_textract
from app.aws_fallback import extract_with_aws_fallback
from app.providers import ExtractionResult, get_provider

app = FastAPI(title="Extração de Documentos Médicos")

# Configuração de templates
templates = Jinja2Templates(directory="app/templates")


def _build_medical_context(entities: dict) -> str:
    """Monta o bloco de contexto médico anexado ao prompt do LLM.

    Suporta entidades de Comprehend Medical (AWS) e Text Analytics for Health
    (Azure). Detecta o provider pela presença de categorias exclusivas do TA4H
    (``anatomy``, ``time_expressions``).
    """
    if not entities:
        return ""

    total_entities = sum(len(v) for v in entities.values())
    is_ta4h = bool(entities.get("anatomy") or entities.get("time_expressions"))
    provider_name = "Text Analytics for Health" if is_ta4h else "Comprehend Medical"
    print(f"🏥 {provider_name} detectou {total_entities} entidades médicas:")

    for category, items in entities.items():
        if items:
            print(f"   - {category}: {len(items)} encontrados")

    medical_context = "\n\n=== ENTIDADES MÉDICAS DETECTADAS ==="
    if entities.get("medications"):
        unique_meds = list(set(entities["medications"]))[:20]
        medical_context += f"\nMedicamentos: {', '.join(unique_meds)}"
    if entities.get("diagnoses"):
        unique_diag = list(set(entities["diagnoses"]))[:20]
        medical_context += f"\nDiagnósticos: {', '.join(unique_diag)}"
    if entities.get("procedures"):
        unique_proc = list(set(entities["procedures"]))[:20]
        medical_context += f"\nProcedimentos: {', '.join(unique_proc)}"
    if entities.get("test_results"):
        unique_tests = list(set(entities["test_results"]))[:20]
        medical_context += f"\nExames: {', '.join(unique_tests)}"
    if entities.get("anatomy"):
        unique_anat = list(set(entities["anatomy"]))[:20]
        medical_context += f"\nEstruturas anatômicas: {', '.join(unique_anat)}"
    if entities.get("time_expressions"):
        unique_time = list(set(entities["time_expressions"]))[:10]
        medical_context += f"\nExpressões temporais: {', '.join(unique_time)}"
    return medical_context


def extract_text_from_pdf(file_content: bytes) -> str:
    """
    Extrai texto de um arquivo PDF usando o provider configurado.

    Esta função é mantida por compatibilidade retroativa — a partir da Fase 2
    ela delega para `get_provider().extract_text()` e, quando há entidades
    médicas detectadas, anexa o bloco de contexto ao texto retornado, igual
    como fazia a versão AWS original.

    Returns:
        str: Texto extraído, já com contexto médico anexado se disponível.
    """
    try:
        provider = get_provider()
        result: ExtractionResult = provider.extract_text(file_content)
        medical_context = _build_medical_context(result.medical_entities)
        return result.text + medical_context
    except Exception as e:
        # Preserva a mensagem de erro exata do comportamento anterior quando
        # o erro vem da camada de extração do provider. Se já vier com o
        # prefixo "Erro ao extrair texto do PDF:", não duplica.
        msg = str(e)
        if msg.startswith("Erro ao extrair texto do PDF:"):
            raise
        raise Exception(f"Erro ao extrair texto do PDF: {msg}")


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    """
    Página principal com formulário de upload.
    """
    return templates.TemplateResponse("index.html", {"request": request})


@app.post("/api/extract")
async def extract_data(file: UploadFile = File(...)):
    """
    Endpoint para extração de dados do documento PDF.
    
    Recebe um arquivo PDF, extrai o texto, e usa Amazon Bedrock
    para extrair dados estruturados.
    """
    try:
        # Valida tipo de arquivo
        if not file.filename.lower().endswith('.pdf'):
            raise HTTPException(
                status_code=400, 
                detail="Apenas arquivos PDF são suportados"
            )
        
        # Lê o conteúdo do arquivo
        file_content = await file.read()
        
        # Extrai texto do PDF via provider (Fase 2)
        provider = get_provider()
        extraction = provider.extract_text(file_content)
        medical_context = _build_medical_context(extraction.medical_entities)
        document_text = extraction.text + medical_context

        if not document_text or len(document_text.strip()) < 10:
            raise HTTPException(
                status_code=400,
                detail="Não foi possível extrair texto do PDF ou o documento está vazio"
            )

        # Extrai dados estruturados via provider (delega para Bedrock no AWS)
        extracted_data = provider.extract_structured_data(document_text)
        
        return JSONResponse(content={
            "success": True,
            "data": extracted_data
        })
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"ERRO: {str(e)}")
        print(f"TRACEBACK: {traceback.format_exc()}")
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "error": str(e),
                "traceback": traceback.format_exc()
            }
        )


@app.get("/health")
async def health_check():
    """
    Endpoint de health check.
    """
    return {"status": "ok"}
