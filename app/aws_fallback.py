"""
Estratégias de contingência usando serviços AWS gerenciados.

Este módulo implementa fallbacks progressivos sem dependências
locais pesadas (Tesseract, Poppler, etc).

Camadas:
1. Textract Async (via S3) - para PDFs grandes
2. Rekognition OCR - alternativa ao Textract
3. Comprehend Medical - boost para domínio médico
"""

import boto3
import os
import time
import uuid
from typing import Dict, Optional
import fitz  # PyMuPDF - muito mais leve que pdf2image


# Clientes AWS
region = os.getenv("AWS_REGION", "us-east-1")
s3_client = boto3.client("s3", region_name=region)
textract_client = boto3.client("textract", region_name=region)
rekognition_client = boto3.client("rekognition", region_name=region)
comprehend_medical_client = boto3.client("comprehendmedical", region_name=region)

# Configurações
S3_BUCKET = os.getenv("TEXTRACT_S3_BUCKET")  # Bucket temporário para Textract async
MAX_POLLING_ATTEMPTS = 60  # 60 tentativas x 2s = 2 minutos máximo


def extract_with_textract_async(pdf_bytes: bytes) -> str:
    """
    Fallback #1: Textract Asynchronous via S3.
    
    Usado quando:
    - PDF > 5MB (limite sync)
    - Textract sync falha por timeout
    
    Args:
        pdf_bytes: Conteúdo binário do PDF
        
    Returns:
        str: Texto extraído
        
    Raises:
        Exception: Se S3_BUCKET não configurado ou processamento falhar
    """
    if not S3_BUCKET:
        raise Exception(
            "TEXTRACT_S3_BUCKET não configurado. "
            "Necessário para processar PDFs > 5MB"
        )
    
    # Gera nome único para arquivo temporário
    file_key = f"temp/textract-{uuid.uuid4()}.pdf"
    
    try:
        print(f"📤 Upload temporário para S3: s3://{S3_BUCKET}/{file_key}")
        
        # Upload para S3
        s3_client.put_object(
            Bucket=S3_BUCKET,
            Key=file_key,
            Body=pdf_bytes,
            ContentType="application/pdf"
        )
        
        # Inicia análise assíncrona
        print("⏳ Iniciando Textract async...")
        response = textract_client.start_document_analysis(
            DocumentLocation={
                'S3Object': {
                    'Bucket': S3_BUCKET,
                    'Name': file_key
                }
            },
            FeatureTypes=['TABLES', 'FORMS']
        )
        
        job_id = response['JobId']
        print(f"📋 Job ID: {job_id}")
        
        # Polling até completar
        attempts = 0
        while attempts < MAX_POLLING_ATTEMPTS:
            time.sleep(2)
            attempts += 1
            
            result = textract_client.get_document_analysis(JobId=job_id)
            status = result['JobStatus']
            
            print(f"  Status: {status} (tentativa {attempts}/{MAX_POLLING_ATTEMPTS})")
            
            if status == 'SUCCEEDED':
                # Extrai texto dos blocos
                blocks = result.get('Blocks', [])
                text = _extract_text_from_blocks(blocks)
                
                # Processa páginas adicionais se houver
                next_token = result.get('NextToken')
                while next_token:
                    result = textract_client.get_document_analysis(
                        JobId=job_id,
                        NextToken=next_token
                    )
                    blocks = result.get('Blocks', [])
                    text += '\n' + _extract_text_from_blocks(blocks)
                    next_token = result.get('NextToken')
                
                print(f"✓ Textract async extraiu {len(text)} caracteres")
                return text
                
            elif status == 'FAILED':
                raise Exception(f"Textract async falhou: {result.get('StatusMessage')}")
        
        raise Exception("Timeout: Textract async não completou em 2 minutos")
        
    finally:
        # Cleanup: remove arquivo temporário do S3
        try:
            s3_client.delete_object(Bucket=S3_BUCKET, Key=file_key)
            print("🗑️  Arquivo temporário removido do S3")
        except Exception as e:
            print(f"⚠️  Erro ao remover arquivo do S3: {e}")


def extract_with_rekognition(pdf_bytes: bytes) -> str:
    """
    Fallback #2: Amazon Rekognition Text Detection.
    
    Usado quando Textract falha completamente (PDF corrompido, etc).
    
    Converte PDF para imagens usando PyMuPDF (muito mais leve que pdf2image)
    e usa Rekognition para OCR.
    
    Args:
        pdf_bytes: Conteúdo binário do PDF
        
    Returns:
        str: Texto extraído
    """
    print("🔄 Usando Rekognition como fallback...")
    
    try:
        # Abre PDF com PyMuPDF
        pdf_document = fitz.open(stream=pdf_bytes, filetype="pdf")
        all_text = []
        
        for page_num in range(len(pdf_document)):
            print(f"  📄 Processando página {page_num + 1}/{len(pdf_document)}")
            
            # Renderiza página como imagem PNG (em memória)
            page = pdf_document[page_num]
            pix = page.get_pixmap(matrix=fitz.Matrix(300/72, 300/72))  # 300 DPI
            img_bytes = pix.tobytes("png")
            
            # Detecta texto com Rekognition (reduz DPI se imagem > 5MB)
            if len(img_bytes) > 5_242_880:
                print(f"  ⚠ Página {page_num + 1} PNG={len(img_bytes)} bytes (>5MB), reduzindo DPI...")
                pix = page.get_pixmap(matrix=fitz.Matrix(150/72, 150/72))  # 150 DPI
                img_bytes = pix.tobytes("png")
                print(f"  ✓ Reduzido para {len(img_bytes)} bytes (150 DPI)")

            response = rekognition_client.detect_text(
                Image={'Bytes': img_bytes}
            )

            # Extrai texto detectado (apenas LINE, não WORD individual)
            page_text = []
            for detection in response.get('TextDetections', []):
                if detection['Type'] == 'LINE':
                    page_text.append(detection['DetectedText'])
            
            all_text.append('\n'.join(page_text))
        
        full_text = '\n\n'.join(all_text)
        print(f"✓ Rekognition extraiu {len(full_text)} caracteres")
        
        return full_text
        
    except Exception as e:
        raise Exception(f"Erro ao usar Rekognition: {str(e)}")


def enhance_with_comprehend_medical(text: str) -> Dict:
    """
    Fallback #3 (complementar): Amazon Comprehend Medical.
    
    Não é um fallback de extração, mas um enhancer para
    documentos médicos. Detecta entidades especializadas.
    
    Args:
        text: Texto já extraído
        
    Returns:
        dict: Entidades médicas detectadas
    """
    print("🏥 Analisando com Comprehend Medical...")
    
    try:
        # Limite de 20KB por chamada
        MAX_CHARS = 20000
        if len(text) > MAX_CHARS:
            text = text[:MAX_CHARS]
            print(f"  ⚠️  Texto truncado para {MAX_CHARS} caracteres")
        
        # Detecta entidades médicas
        response = comprehend_medical_client.detect_entities_v2(
            Text=text
        )
        
        entities = response.get('Entities', [])
        
        # Agrupa por categoria com mais detalhes
        medical_data = {
            'medications': [],
            'diagnoses': [],
            'procedures': [],
            'test_results': [],
            'anatomy': [],
            'protected_health_info': [],
            'time_expressions': []
        }
        
        for entity in entities:
            category = entity.get('Category', '')
            entity_type = entity.get('Type', '')
            text_snippet = entity.get('Text', '')
            score = entity.get('Score', 0)
            
            # Filtro de confiança mais flexível para dados médicos importantes
            confidence_threshold = 0.4 if category in ['MEDICATION', 'MEDICAL_CONDITION'] else 0.5
            
            if score < confidence_threshold:
                continue
            
            # Classifica por categoria
            if category == 'MEDICATION':
                medical_data['medications'].append(text_snippet)
            elif category == 'MEDICAL_CONDITION':
                medical_data['diagnoses'].append(text_snippet)
            elif category == 'PROCEDURE' or category == 'TEST_TREATMENT_PROCEDURE':
                if 'PROCEDURE' in entity_type:
                    medical_data['procedures'].append(text_snippet)
                else:
                    medical_data['test_results'].append(text_snippet)
            elif category == 'ANATOMY':
                medical_data['anatomy'].append(text_snippet)
            elif category == 'PROTECTED_HEALTH_INFORMATION':
                # Não loga PHI por segurança, apenas conta
                medical_data['protected_health_info'].append(entity_type)
            elif category == 'TIME_EXPRESSION':
                medical_data['time_expressions'].append(text_snippet)
        
        print(f"✓ Comprehend Medical detectou {len(entities)} entidades")
        return medical_data
        
    except Exception as e:
        print(f"⚠️  Erro ao usar Comprehend Medical: {str(e)}")
        return {}


def _extract_text_from_blocks(blocks: list) -> str:
    """
    Helper: extrai texto de blocos do Textract.
    """
    text = ""
    for block in blocks:
        if block['BlockType'] == 'LINE':
            text += block.get('Text', '') + '\n'
    return text.strip()


def extract_with_textract_via_png(pdf_bytes: bytes) -> str:
    """
    Fallback final: Converte PDF para PNG e processa com Textract.
    
    Usado quando:
    - Textract direto falha (UnsupportedDocumentException)
    - Rekognition não tem permissão (AccessDeniedException)
    
    Esta é a mesma abordagem que o console web do Textract usa.
    
    Args:
        pdf_bytes: Conteúdo binário do PDF
        
    Returns:
        str: Texto extraído
    """
    print("🔄 Convertendo PDF para PNG e processando com Textract...")
    
    try:
        import io
        
        # Abre PDF com PyMuPDF
        pdf_document = fitz.open(stream=pdf_bytes, filetype="pdf")
        all_text = []
        
        for page_num in range(len(pdf_document)):
            print(f"  📄 Processando página {page_num + 1}/{len(pdf_document)}")
            
            # Renderiza página como PNG
            page = pdf_document[page_num]
            pix = page.get_pixmap(matrix=fitz.Matrix(300/72, 300/72))  # 300 DPI
            img_bytes = pix.tobytes("png")
            
            # Processa com Textract
            response = textract_client.analyze_document(
                Document={'Bytes': img_bytes},
                FeatureTypes=['TABLES']
            )
            
            # Extrai texto
            page_text = _extract_text_from_blocks(response['Blocks'])
            all_text.append(page_text)
        
        full_text = '\n\n'.join(all_text)
        print(f"✓ Textract (via PNG) extraiu {len(full_text)} caracteres")
        
        return full_text
        
    except Exception as e:
        raise Exception(f"Erro ao processar PDF como PNG com Textract: {str(e)}")


# ============================================================================
# ORQUESTRADOR: usa fallbacks progressivamente
# ============================================================================

def extract_with_aws_fallback(pdf_bytes: bytes, pdf_size_mb: float) -> Dict:
    """
    Orquestrador que tenta múltiplos serviços AWS em cascata.
    
    Args:
        pdf_bytes: Conteúdo binário do PDF
        pdf_size_mb: Tamanho do PDF em MB
        
    Returns:
        dict: {
            'text': str,
            'method': str,  # qual método funcionou
            'medical_entities': dict  # se Comprehend Medical usado
        }
    """
    result = {
        'text': '',
        'method': '',
        'medical_entities': {}
    }
    
    # Verifica se Rekognition está habilitado
    use_rekognition = os.getenv("USE_REKOGNITION", "true").lower() == "true"
    
    # Se PDF > 5MB, vai direto para async
    if pdf_size_mb > 5:
        print(f"📦 PDF grande ({pdf_size_mb:.1f}MB), usando Textract async...")
        try:
            result['text'] = extract_with_textract_async(pdf_bytes)
            result['method'] = 'textract_async'
            return result
        except Exception as e:
            print(f"⚠️  Textract async falhou: {str(e)}")
    
    # Decide qual método usar baseado na flag
    if use_rekognition:
        print("🔍 USE_REKOGNITION=true, tentando Rekognition...")
        try:
            result['text'] = extract_with_rekognition(pdf_bytes)
            result['method'] = 'rekognition'
        except Exception as e:
            # Rekognition falhou — tenta Textract com conversão PNG como fallback
            rekognition_error = str(e)
            print(f"⚠️  Rekognition falhou ({rekognition_error[:80]}), tentando Textract com conversão PNG...")
            try:
                result['text'] = extract_with_textract_via_png(pdf_bytes)
                result['method'] = 'textract_png'
            except Exception as png_error:
                raise Exception(
                    f"Todos os métodos falharam.\n"
                    f"- Rekognition: {rekognition_error[:150]}\n"
                    f"- Textract PNG: {str(png_error)[:100]}"
                )
    else:
        print("⚠️  USE_REKOGNITION=false, usando Textract com conversão PNG diretamente...")
        try:
            result['text'] = extract_with_textract_via_png(pdf_bytes)
            result['method'] = 'textract_png'
        except Exception as e:
            raise Exception(f"Textract PNG falhou: {str(e)}")
    
    # Opcional: enriquece com Comprehend Medical se habilitado
    if os.getenv("USE_COMPREHEND_MEDICAL", "false").lower() == "true":
        try:
            result['medical_entities'] = enhance_with_comprehend_medical(result['text'])
        except Exception as e:
            print(f"⚠️  Comprehend Medical falhou: {str(e)}")
    
    return result
