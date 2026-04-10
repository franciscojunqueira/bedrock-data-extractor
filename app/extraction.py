"""Prompt template e parser JSON compartilhados entre providers.

Este módulo não tem dependência de cloud (nem AWS nem Azure). Contém o
prompt de extração de documentos médicos e o parser que lida com respostas
LLM que podem vir envolvidas em fences markdown.
"""

from __future__ import annotations

import json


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


def extract_json(text: str) -> dict:
    """Extrai JSON do texto da resposta LLM.

    Lida com respostas que vêm envolvidas em fences markdown
    (``\\`\\`\\`json ... \\`\\`\\```) ou JSON puro (ex.: quando JSON mode ativo).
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
