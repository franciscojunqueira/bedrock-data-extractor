import boto3
import os
import time
import io
from typing import Dict, List
from pdf2image import convert_from_bytes
from PIL import Image

# Configuração do cliente Textract
region = os.getenv("AWS_REGION", "us-east-1")
textract = boto3.client("textract", region_name=region)


def extract_text_with_textract(pdf_bytes: bytes) -> str:
    """
    Extrai texto de um PDF usando Amazon Textract.
    
    Textract é superior ao OCR tradicional pois:
    - Entende layout e estrutura do documento
    - Mantém relacionamento entre campos (key-value pairs)
    - Detecta tabelas automaticamente
    - Funciona melhor com documentos complexos e escaneados
    - IMPORTANTE: Usa analyze_document ao invés de detect_document_text
      porque analyze_document tem OCR embutido e funciona com PDFs escaneados
    
    Args:
        pdf_bytes: Conteúdo binário do arquivo PDF
        
    Returns:
        str: Texto extraído do documento
    """
    try:
        print("📄 Usando Amazon Textract para extração...")
        
        # Para documentos pequenos (< 5MB), usar API síncrona
        if len(pdf_bytes) < 5 * 1024 * 1024:  # 5MB
            # IMPORTANTE: Tenta primeiro como PDF direto
            # Se falhar (PDF escaneado/NAPS2), converte para imagens
            try:
                response = textract.analyze_document(
                    Document={'Bytes': pdf_bytes},
                    FeatureTypes=['TABLES']
                )
                text = _extract_text_from_blocks(response['Blocks'])
                print(f"✓ Textract extraiu {len(text)} caracteres (PDF direto)")
                return text
                
            except Exception as pdf_error:
                if "UnsupportedDocumentException" in str(pdf_error):
                    print("⚠ PDF não suportado, convertendo para imagens...")
                    # Converte PDF para imagens e processa cada página
                    return _extract_text_from_pdf_as_images(pdf_bytes)
                else:
                    raise
        
        else:
            # Para documentos maiores, usar API assíncrona
            # (requer S3 - implementação futura)
            raise Exception("Documentos > 5MB requerem upload para S3. Use OCR como fallback.")
            
    except Exception as e:
        raise Exception(f"Erro ao usar Textract: {str(e)}")


def extract_structured_data_with_textract(pdf_bytes: bytes) -> Dict:
    """
    Extrai dados estruturados (formulários, tabelas) usando Textract.
    
    Args:
        pdf_bytes: Conteúdo binário do arquivo PDF
        
    Returns:
        dict: Dados estruturados extraídos (key-value pairs, tabelas)
    """
    try:
        print("📊 Usando Textract para análise de formulários...")
        
        if len(pdf_bytes) < 5 * 1024 * 1024:
            response = textract.analyze_document(
                Document={'Bytes': pdf_bytes},
                FeatureTypes=['FORMS', 'TABLES']
            )
            
            # Extrai pares chave-valor
            key_values = _extract_key_value_pairs(response['Blocks'])
            
            # Extrai tabelas
            tables = _extract_tables(response['Blocks'])
            
            return {
                'key_values': key_values,
                'tables': tables,
                'raw_text': _extract_text_from_blocks(response['Blocks'])
            }
        
        else:
            raise Exception("Documentos > 5MB requerem upload para S3")
            
    except Exception as e:
        raise Exception(f"Erro ao analisar documento com Textract: {str(e)}")


def _extract_text_from_blocks(blocks: List[Dict]) -> str:
    """
    Extrai texto simples dos blocos do Textract.
    """
    text = ""
    for block in blocks:
        if block['BlockType'] == 'LINE':
            text += block.get('Text', '') + '\n'
    return text.strip()


def _extract_key_value_pairs(blocks: List[Dict]) -> Dict[str, str]:
    """
    Extrai pares chave-valor de formulários.
    """
    # Cria mapa de blocos por ID
    block_map = {block['Id']: block for block in blocks}
    
    key_values = {}
    
    for block in blocks:
        if block['BlockType'] == 'KEY_VALUE_SET':
            if 'KEY' in block.get('EntityTypes', []):
                key_text = _get_text_from_relationships(block, block_map)
                
                # Busca valor relacionado
                value_text = ""
                if 'Relationships' in block:
                    for relationship in block['Relationships']:
                        if relationship['Type'] == 'VALUE':
                            for value_id in relationship['Ids']:
                                value_block = block_map.get(value_id, {})
                                value_text = _get_text_from_relationships(value_block, block_map)
                
                if key_text:
                    key_values[key_text] = value_text
    
    return key_values


def _extract_tables(blocks: List[Dict]) -> List[List[str]]:
    """
    Extrai tabelas do documento.
    """
    block_map = {block['Id']: block for block in blocks}
    tables = []
    
    for block in blocks:
        if block['BlockType'] == 'TABLE':
            table = []
            if 'Relationships' in block:
                for relationship in block['Relationships']:
                    if relationship['Type'] == 'CHILD':
                        for cell_id in relationship['Ids']:
                            cell_block = block_map.get(cell_id, {})
                            if cell_block.get('BlockType') == 'CELL':
                                row_index = cell_block.get('RowIndex', 1) - 1
                                col_index = cell_block.get('ColumnIndex', 1) - 1
                                
                                # Garante que a tabela tem linhas suficientes
                                while len(table) <= row_index:
                                    table.append([])
                                
                                # Garante que a linha tem colunas suficientes
                                while len(table[row_index]) <= col_index:
                                    table[row_index].append("")
                                
                                # Extrai texto da célula
                                cell_text = _get_text_from_relationships(cell_block, block_map)
                                table[row_index][col_index] = cell_text
            
            if table:
                tables.append(table)
    
    return tables


def _get_text_from_relationships(block: Dict, block_map: Dict) -> str:
    """
    Obtém texto de um bloco seguindo seus relacionamentos.
    """
    text = ""
    if 'Relationships' in block:
        for relationship in block['Relationships']:
            if relationship['Type'] == 'CHILD':
                for child_id in relationship['Ids']:
                    child_block = block_map.get(child_id, {})
                    if child_block.get('BlockType') == 'WORD':
                        text += child_block.get('Text', '') + ' '
    return text.strip()


def _extract_text_from_pdf_as_images(pdf_bytes: bytes) -> str:
    """
    Converte PDF para imagens e processa com Textract.
    
    Esta é a mesma abordagem que o console web do Textract usa.
    Necessário para PDFs escaneados ou gerados por ferramentas como NAPS2.
    
    Args:
        pdf_bytes: Conteúdo binário do PDF
        
    Returns:
        str: Texto extraído de todas as páginas
    """
    try:
        # Converte PDF para imagens (DPI 300 para boa qualidade)
        images = convert_from_bytes(pdf_bytes, dpi=300)
        print(f"  📊 {len(images)} páginas convertidas para imagens")
        
        all_text = []
        
        for i, image in enumerate(images):
            print(f"  ⏳ Processando página {i+1}/{len(images)} com Textract...")
            
            # Converte imagem PIL para bytes PNG
            img_byte_arr = io.BytesIO()
            image.save(img_byte_arr, format='PNG')
            img_bytes = img_byte_arr.getvalue()
            
            # Processa imagem com Textract
            response = textract.analyze_document(
                Document={'Bytes': img_bytes},
                FeatureTypes=['TABLES']
            )
            
            # Extrai texto desta página
            page_text = _extract_text_from_blocks(response['Blocks'])
            all_text.append(page_text)
        
        # Concatena texto de todas as páginas
        full_text = '\n'.join(all_text)
        print(f"✓ Textract extraiu {len(full_text)} caracteres (via imagens PNG)")
        
        return full_text
        
    except Exception as e:
        raise Exception(f"Erro ao processar PDF como imagens: {str(e)}")
