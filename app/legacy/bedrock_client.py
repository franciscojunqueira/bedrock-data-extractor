import boto3
import json
import os
import time

from app.extraction import EXTRACTION_PROMPT_TEMPLATE, extract_json as _extract_json

# Configuração do cliente Bedrock
region = os.getenv("AWS_REGION", "us-east-1")
bedrock = boto3.client("bedrock-runtime", region_name=region)

# Modelos padrão (em ordem de preferência)
# Prefixo "us." indica cross-region inference profile (necessário para modelos recentes)
DEFAULT_MODELS = [
    "us.anthropic.claude-sonnet-4-20250514-v1:0",
    "us.anthropic.claude-haiku-4-5-20251001-v1:0",
    "us.meta.llama4-maverick-17b-instruct-v1:0",
]


def _get_models() -> list[str]:
    """
    Retorna a lista de model IDs configurados via BEDROCK_MODELS (.env)
    ou os modelos padrão.
    """
    env_models = os.getenv("BEDROCK_MODELS", "")
    if env_models.strip():
        return [m.strip() for m in env_models.split(",") if m.strip()]
    return DEFAULT_MODELS

def call_bedrock_llm(prompt: str) -> dict:
    """
    Chama modelos LLM no Amazon Bedrock usando a API Converse (unificada).
    Suporta qualquer provedor (Anthropic, Meta, Amazon) sem formatos específicos.
    Tenta cada modelo configurado em BEDROCK_MODELS com retry e backoff.

    Args:
        prompt: Texto do prompt a ser enviado para a LLM

    Returns:
        dict: Resposta da LLM em formato JSON
    """
    model_ids = _get_models()
    print(f"📋 Modelos configurados: {model_ids}")

    last_error = None
    max_retries_per_model = 3

    for model_id in model_ids:
        for attempt in range(max_retries_per_model):
            try:
                print(f"⏳ Tentando modelo: {model_id} (tentativa {attempt + 1}/{max_retries_per_model})...")

                response = bedrock.converse(
                    modelId=model_id,
                    messages=[
                        {
                            "role": "user",
                            "content": [{"text": prompt}]
                        }
                    ],
                    inferenceConfig={
                        "maxTokens": 4096,
                        "temperature": 0.1,
                    }
                )

                text_content = response["output"]["message"]["content"][0]["text"]
                extracted_json = _extract_json(text_content)
                print(f"✓ Sucesso com {model_id}")
                return extracted_json

            except Exception as e:
                last_error = e
                error_msg = str(e)
                print(f"✗ Falha com {model_id}: {error_msg[:150]}")

                # Throttling: espera com exponential backoff e retenta o mesmo modelo
                if "ThrottlingException" in error_msg or "Too many tokens" in error_msg:
                    wait_time = 2 ** (attempt + 1)  # 2s, 4s, 8s
                    print(f"⏳ Rate limited. Aguardando {wait_time}s antes de retentar...")
                    time.sleep(wait_time)
                    continue

                # Erro de acesso ou recurso: pula para próximo modelo
                if "AccessDenied" in error_msg or "ResourceNotFound" in error_msg:
                    break

                # Outros erros (ex: JSON parse): pula para próximo modelo
                break

    raise Exception(f"Todos os modelos falharam. Último erro: {str(last_error)}")


def extract_data_from_document(document_text: str) -> dict:
    """
    Extrai dados estruturados de um documento médico usando Bedrock.
    
    Args:
        document_text: Texto extraído do documento PDF
        
    Returns:
        dict: Dados estruturados extraídos
    """
    prompt = EXTRACTION_PROMPT_TEMPLATE.replace("{DOCUMENT_TEXT}", document_text)
    return call_bedrock_llm(prompt)
