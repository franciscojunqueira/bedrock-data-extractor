from fastapi import FastAPI, File, UploadFile, Request, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
import json
from pypdf import PdfReader
import io
import traceback
from pdf2image import convert_from_bytes
import pytesseract
import os

from app.bedrock_client import extract_data_from_document
from app.textract_client import extract_text_with_textract

app = FastAPI(title="Extração de Documentos Médicos")

# Configuração de templates
templates = Jinja2Templates(directory="app/templates")


def extract_text_from_pdf(file_content: bytes) -> str:
    """
    Extrai texto de um arquivo PDF com múltiplas estratégias.
    
    Ordem de tentativa (cascade):
    1. Amazon Textract - Melhor qualidade, entende estrutura (se habilitado)
    2. pypdf - Rápido e gratuito para PDFs nativos
    3. OCR (pytesseract) - Fallback para documentos escaneados
    
    Args:
        file_content: Conteúdo binário do arquivo PDF
        
    Returns:
        str: Texto extraído do PDF
    """
    # Verifica se Textract está habilitado via variável de ambiente
    use_textract = os.getenv("USE_TEXTRACT", "true").lower() == "true"
    
    try:
        # Tentativa 1: Amazon Textract (se habilitado)
        if use_textract:
            try:
                text = extract_text_with_textract(file_content)
                if len(text.strip()) > 50:
                    return text.strip()
            except Exception as e:
                print(f"⚠ Textract falhou: {str(e)[:100]}... tentando pypdf")
        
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
        
        # Tentativa 3: OCR com pytesseract
        print("⚠ pypdf extraiu pouco texto, usando OCR...")
        
        # Converte PDF para imagens
        images = convert_from_bytes(file_content, dpi=300)
        
        ocr_text = ""
        for i, image in enumerate(images):
            print(f"  Processando página {i+1}/{len(images)} com OCR...")
            page_text = pytesseract.image_to_string(image, lang='por')
            ocr_text += page_text + "\n"
        
        if len(ocr_text.strip()) > 10:
            print(f"✓ Texto extraído com OCR: {len(ocr_text)} caracteres")
            return ocr_text.strip()
        
        raise Exception("Não foi possível extrair texto do PDF")
        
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
