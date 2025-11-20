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

from app.bedrock_client import extract_data_from_document
from app.textract_client import extract_text_with_textract
from app.aws_fallback import extract_with_aws_fallback

app = FastAPI(title="Extração de Documentos Médicos")

# Configuração de templates
templates = Jinja2Templates(directory="app/templates")


def extract_text_from_pdf(file_content: bytes) -> str:
    """
    Extrai texto de um arquivo PDF com múltiplas estratégias AWS-native.
    
    Ordem de tentativa (cascade):
    1. Amazon Textract Sync - Melhor qualidade, entende estrutura (se habilitado)
    2. pypdf - Rápido e gratuito para PDFs nativos
    3. AWS Fallback Stack:
       - Textract Async (via S3) para PDFs > 5MB
       - Rekognition OCR como alternativa
       - Comprehend Medical (opcional, para enriquecimento)
    
    Args:
        file_content: Conteúdo binário do arquivo PDF
        
    Returns:
        str: Texto extraído do PDF
    """
    # Verifica se Textract está habilitado via variável de ambiente
    use_textract = os.getenv("USE_TEXTRACT", "true").lower() == "true"
    pdf_size_mb = len(file_content) / (1024 * 1024)
    
    try:
        # Tentativa 1: Amazon Textract Sync (se habilitado e PDF < 5MB)
        if use_textract and pdf_size_mb <= 5:
            try:
                text = extract_text_with_textract(file_content)
                if len(text.strip()) > 50:
                    return text.strip()
            except Exception as e:
                print(f"⚠ Textract sync falhou: {str(e)[:100]}... tentando pypdf")
        
        # Tentativa 2: pypdf (rápido, mas nem sempre funciona)
        pdf_file = io.BytesIO(file_content)
        reader = PdfReader(pdf_file)
        
        text = ""
        for page in reader.pages:
            text += page.extract_text() + "\n"
        
        # Se extraiu texto suficiente, retorna
        if len(text.strip()) > 50:
            print(f"✓ Texto extraído com pypdf: {len(text)} caracteres")
            return text.strip()
        
        # Tentativa 3: AWS Fallback Stack (Textract Async, Rekognition, etc)
        print("⚠ pypdf extraiu pouco texto, usando AWS fallback stack...")
        
        result = extract_with_aws_fallback(file_content, pdf_size_mb)
        
        if len(result['text'].strip()) > 10:
            method = result['method']
            print(f"✓ Texto extraído com {method}: {len(result['text'])} caracteres")
            
            # Se Comprehend Medical detectou entidades, loga e armazena
            medical_context = ""
            if result.get('medical_entities'):
                entities = result['medical_entities']
                total_entities = sum(len(v) for v in entities.values())
                print(f"🏥 Comprehend Medical detectou {total_entities} entidades médicas:")
                
                # Log das entidades para debug
                for category, items in entities.items():
                    if items:
                        print(f"   - {category}: {len(items)} encontrados")
                
                # Adiciona contexto médico ao prompt do Bedrock
                medical_context = "\n\n=== ENTIDADES MÉDICAS DETECTADAS ==="
                if entities.get('medications'):
                    unique_meds = list(set(entities['medications']))[:10]
                    medical_context += f"\nMedicamentos: {', '.join(unique_meds)}"
                if entities.get('diagnoses'):
                    unique_diag = list(set(entities['diagnoses']))[:10]
                    medical_context += f"\nDiagnósticos: {', '.join(unique_diag)}"
                if entities.get('procedures'):
                    unique_proc = list(set(entities['procedures']))[:10]
                    medical_context += f"\nProcedimentos: {', '.join(unique_proc)}"
                if entities.get('test_results'):
                    unique_tests = list(set(entities['test_results']))[:5]
                    medical_context += f"\nExames: {', '.join(unique_tests)}"
            
            # Retorna texto com contexto médico se disponível
            return result['text'].strip() + medical_context
        
        raise Exception("Não foi possível extrair texto do PDF com nenhum método disponível")
        
    except Exception as e:
        raise Exception(f"Erro ao extrair texto do PDF: {str(e)}")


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
        
        # Extrai texto do PDF
        document_text = extract_text_from_pdf(file_content)
        
        if not document_text or len(document_text.strip()) < 10:
            raise HTTPException(
                status_code=400,
                detail="Não foi possível extrair texto do PDF ou o documento está vazio"
            )
        
        # Extrai dados usando Bedrock
        extracted_data = extract_data_from_document(document_text)
        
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
