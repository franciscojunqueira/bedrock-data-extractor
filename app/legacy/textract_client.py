import boto3
import os
import time
from typing import Dict, List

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
                    print("⚠ PDF não suportado pelo Textract direto")
                    print("💡 Dica: Adicione permissão rekognition:DetectText para fallback automático")
                    print("   Ou use Textract via conversão PNG (veja aws_fallback.py)")
                # Propaga erro para fallback AWS em main.py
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


# Função _extract_text_from_pdf_as_images() removida.
# Fallback para conversão PDF->imagem agora é feito via AWS Fallback Stack
# usando Rekognition + PyMuPDF (ver aws_fallback.py)
