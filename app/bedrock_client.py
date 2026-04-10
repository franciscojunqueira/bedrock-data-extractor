import boto3
import json
import os
import time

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

# Template do prompt de extração
EXTRACTION_PROMPT_TEMPLATE = """Você é um especialista em leitura, interpretação e extração de informações de documentos médicos brasileiros, como guias TISS, laudos, solicitações e relatórios clínicos.

Sua tarefa é extrair dados estruturados do documento fornecido e retornar exclusivamente um JSON no formato solicitado.

Abaixo está o texto do documento que deve ser analisado:

=== DOCUMENTO ===
{DOCUMENT_TEXT}
================

1. Extraia as seguintes informações:

1.1. Informações do Protocolo
- Número da Guia  
- Data do Atendimento  
- Especialidade Médica  

1.2. Informações do Beneficiário
- CPF  
- Nome Completo  
- Data de Nascimento  
- Sexo  
- Email(s) → sempre retornar como array de strings  
- Telefones/Contatos → sempre retornar como array de strings  

1.3. Informações do Profissional Atendente
- Conselho (CRM, CRO, etc.)  
- Estado do Conselho (UF)  
- Número de Registro  
- Nome Completo  
- Email(s) → array  
- Telefones → array  

1.4. Procedimentos Solicitados
Cada item deve conter:
- código TUSS  
- nome  
- quantidade (se ausente, assumir 1)

1.5. Materiais Solicitados
Cada item deve conter:
- número de registro ANVISA  
- nome  
- quantidade (se ausente, assumir 1)

2. Regras obrigatórias para consistência

- Se um campo não existir → retornar "" (string vazia).  
- Se uma lista não existir → retornar [] (array vazio).  
- Datas sempre no formato → YYYY-MM-DD.  
- CPF deve ser retornado apenas com números (ex.: "12345678901").  
- Não invente informações que não estejam presentes no documento.  
- Se houver múltiplas ocorrências do mesmo tipo de dado (por exemplo, vários telefones), retorne todas.  

3. Formato de saída obrigatório

Retorne apenas o JSON no formato abaixo:

```json
{
  "protocolo": {
    "numeroGuia": "",
    "dataAtendimento": "",
    "especialidade": ""
  },
  "beneficiario": {
    "cpf": "",
    "nomeCompleto": "",
    "dataNascimento": "",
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

Não escreva nenhuma explicação adicional. Retorne apenas o JSON."""


def _extract_json(text: str) -> dict:
    """Extrai JSON do texto da resposta (pode vir com markdown)."""
    if "```json" in text:
        json_start = text.find("```json") + 7
        json_end = text.find("```", json_start)
        text = text[json_start:json_end].strip()
    elif "```" in text:
        json_start = text.find("```") + 3
        json_end = text.find("```", json_start)
        text = text[json_start:json_end].strip()
    return json.loads(text)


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
