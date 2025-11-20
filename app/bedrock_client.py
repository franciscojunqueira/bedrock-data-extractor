import boto3
import json
import os

# Configuração do cliente Bedrock
region = os.getenv("AWS_REGION", "us-east-1")
bedrock = boto3.client("bedrock-runtime", region_name=region)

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


def call_bedrock_llm(prompt: str) -> dict:
    """
    Chama modelos LLM no Amazon Bedrock com fallback automático.
    Tenta Claude 3 Sonnet primeiro, se falhar tenta Meta Llama 3.
    
    Args:
        prompt: Texto do prompt a ser enviado para a LLM
        
    Returns:
        dict: Resposta da LLM em formato JSON
    """
    # Lista de modelos para tentar (em ordem de preferência)
    models = [
        {
            "id": "anthropic.claude-3-sonnet-20240229-v1:0",
            "name": "Claude 3 Sonnet",
            "type": "anthropic"
        },
        {
            "id": "meta.llama3-70b-instruct-v1:0",
            "name": "Meta Llama 3 70B",
            "type": "meta"
        },
        {
            "id": "meta.llama3-8b-instruct-v1:0",
            "name": "Meta Llama 3 8B",
            "type": "meta"
        }
    ]
    
    last_error = None
    
    for model in models:
        try:
            print(f"⏳ Tentando modelo: {model['name']}...")
            
            if model['type'] == 'anthropic':
                # Formato Claude
                response = bedrock.invoke_model(
                    modelId=model['id'],
                    contentType="application/json",
                    accept="application/json",
                    body=json.dumps({
                        "anthropic_version": "bedrock-2023-05-31",
                        "max_tokens": 4000,
                        "messages": [
                            {"role": "user", "content": prompt}
                        ]
                    })
                )
                
                body = response["body"].read().decode("utf-8")
                result = json.loads(body)
                
                content = result.get("content", [])
                if content and len(content) > 0:
                    text_content = content[0].get("text", "")
                else:
                    continue
                    
            elif model['type'] == 'meta':
                # Formato Llama
                response = bedrock.invoke_model(
                    modelId=model['id'],
                    contentType="application/json",
                    accept="application/json",
                    body=json.dumps({
                        "prompt": prompt,
                        "max_gen_len": 4000,
                        "temperature": 0.1,
                        "top_p": 0.9
                    })
                )
                
                body = response["body"].read().decode("utf-8")
                result = json.loads(body)
                text_content = result.get("generation", "")
            
            # Tenta extrair JSON do texto (pode vir com markdown)
            if "```json" in text_content:
                json_start = text_content.find("```json") + 7
                json_end = text_content.find("```", json_start)
                text_content = text_content[json_start:json_end].strip()
            elif "```" in text_content:
                json_start = text_content.find("```") + 3
                json_end = text_content.find("```", json_start)
                text_content = text_content[json_start:json_end].strip()
            
            extracted_json = json.loads(text_content)
            print(f"✓ Sucesso com {model['name']}")
            return extracted_json
            
        except Exception as e:
            last_error = e
            error_msg = str(e)
            print(f"✗ Falha com {model['name']}: {error_msg[:100]}...")
            
            # Se não for erro de acesso/recurso, não tenta próximo modelo
            if "AccessDenied" not in error_msg and "ResourceNotFound" not in error_msg:
                continue
    
    # Se todos os modelos falharam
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
