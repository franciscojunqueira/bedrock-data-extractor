"""Prompt templates, JSON schema defaults e parser de respostas LLM.

Este modulo nao tem dependencia de cloud. Contem:
- O seed do schema TISS medico (prompt + JSON schema)
- O builder de prompt dinamico a partir de ExtractionSchema
- O parser que lida com respostas LLM em markdown ou JSON puro
"""

from __future__ import annotations

import json


# ============================================================================
# TISS Default — seed para Redis (schema "tiss-medico")
# ============================================================================

TISS_DEFAULT_SCHEMA: dict = {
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

TISS_DEFAULT_PROMPT: str = """Voce e um especialista em leitura, interpretacao e extracao de informacoes de documentos medicos brasileiros, como guias TISS, laudos, solicitacoes e relatorios clinicos.

Sua tarefa e extrair dados estruturados do documento fornecido e retornar exclusivamente um JSON no formato solicitado.

Abaixo esta o texto do documento que deve ser analisado:

=== DOCUMENTO ===
{DOCUMENT_TEXT}
================

Extraia as informacoes conforme o schema JSON abaixo. Para cada campo:
- Se um campo nao existir no documento, retorne "" (string vazia).
- Se uma lista nao existir, retorne [] (array vazio).
- Datas sempre no formato YYYY-MM-DD.
- CPF deve ser retornado apenas com numeros (ex.: "12345678901").
- Nao invente informacoes que nao estejam presentes no documento.
- Se houver multiplas ocorrencias do mesmo tipo de dado, retorne todas.

Retorne apenas o JSON no formato abaixo:

```json
{JSON_SCHEMA}
```

Nao escreva nenhuma explicacao adicional. Retorne apenas o JSON."""


# ============================================================================
# Builder de prompt dinamico
# ============================================================================

def build_prompt(prompt_template: str, document_text: str, json_schema: dict) -> str:
    """Monta o prompt final substituindo placeholders.

    Args:
        prompt_template: Template com ``{DOCUMENT_TEXT}`` e ``{JSON_SCHEMA}``
        document_text: Texto OCR + contexto medico
        json_schema: Estrutura JSON esperada na saida

    Returns:
        Prompt completo pronto para enviar ao LLM.
    """
    schema_str = json.dumps(json_schema, indent=2, ensure_ascii=False)
    return (
        prompt_template
        .replace("{DOCUMENT_TEXT}", document_text)
        .replace("{JSON_SCHEMA}", schema_str)
    )


# ============================================================================
# Backward compat — prompt hardcoded para uso direto (scripts de regressao)
# ============================================================================

EXTRACTION_PROMPT_TEMPLATE: str = TISS_DEFAULT_PROMPT


# ============================================================================
# Parser de respostas LLM
# ============================================================================

def extract_json(text: str) -> dict:
    """Extrai JSON do texto da resposta LLM.

    Lida com respostas envolvidas em fences markdown ou JSON puro.
    """
    if "```json" in text:
        json_start = text.find("```json") + 7
        json_end = text.find("```", json_start)
        text = text[json_start:json_end].strip()
    elif "```" in text:
        json_start = text.find("```") + 3
        json_end = text.find("```", json_start)
        text = text[json_start:json_end].strip()
    return json.loads(text)
