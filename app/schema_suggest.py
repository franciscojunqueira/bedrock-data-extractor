"""Schema suggest — gera sugestoes de novos schemas via LLM meta-analise.

Recebe texto OCR de um documento-exemplo e pede ao LLM para propor um
schema completo (json_schema, prompt_template, classification_hints).
O resultado e uma **sugestao** — nunca salva automaticamente no Redis.

Custo: ~R$ 0.04-0.08 por sugestao (1 chamada LLM, uso esporadico).
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Optional

SUGGEST_MODEL = os.getenv("SUGGEST_MODEL", "").strip()

SUGGEST_PROMPT = """Voce e um especialista em design de schemas para extracao de dados de documentos medicos brasileiros.

Analise o texto abaixo (extraido via OCR de um documento medico) e proponha um schema de extracao completo.

=== TEXTO DO DOCUMENTO (primeiros {n_chars} caracteres) ===
{text_preview}
============================================================

{existing_schemas_context}

Sua tarefa:
1. Identifique o TIPO de documento (ex: receita medica, laudo laboratorial, guia de internacao, atestado, etc.)
2. Identifique todos os CAMPOS ESTRUTURADOS que podem ser extraidos deste tipo de documento.
3. Proponha um json_schema com campos vazios como exemplo da estrutura.
4. Proponha um prompt_template otimizado para extracao (deve conter {{DOCUMENT_TEXT}} e {{JSON_SCHEMA}}).
5. Proponha classification_hints (palavras-chave que identificam este tipo de documento).
6. Proponha um nome (slug) e display_name para o schema.

Retorne APENAS um JSON valido (sem explicacao adicional):
{{
  "name": "slug-do-schema",
  "display_name": "Nome Legivel do Schema",
  "description": "Descricao do tipo de documento e o que o schema extrai",
  "json_schema": {{ ... campos com valores vazios ... }},
  "prompt_template": "Voce e um especialista em ... {{DOCUMENT_TEXT}} ... {{JSON_SCHEMA}} ...",
  "classification_hints": ["KEYWORD1", "KEYWORD2", "KEYWORD3"],
  "confidence": 0.0,
  "reasoning": "Explicacao de por que este schema e necessario e como difere dos existentes"
}}"""


def suggest_schema(
    text: str,
    llm_client: Any,
    models: list[str],
    existing_schemas: Optional[list[dict]] = None,
) -> dict[str, Any]:
    """Gera sugestao de novo schema via LLM meta-analise.

    Args:
        text: Texto OCR completo do documento-exemplo.
        llm_client: Instancia AzureOpenAI.
        models: Lista de modelos Foundry disponiveis.
        existing_schemas: Lista de schemas existentes (nome + hints) para evitar duplicatas.

    Returns:
        Dict com suggested_schema, confidence, reasoning, similar_existing_schemas.
    """
    preview = text[:4000]  # mais texto que classificacao para melhor analise

    # Contexto dos schemas existentes
    if existing_schemas:
        catalog = "\n".join(
            f"- {s['name']}: {s.get('description', '')} (hints: {', '.join(s.get('hints', []))})"
            for s in existing_schemas
        )
        context = (
            f"Schemas JA EXISTENTES no sistema (nao duplique, proponha algo DIFERENTE):\n{catalog}\n\n"
            "Se o documento ja e coberto por um schema existente, retorne "
            "confidence=0.0 e indique qual schema existente cobre este tipo."
        )
    else:
        context = "Nao ha schemas existentes no sistema."

    prompt = SUGGEST_PROMPT.format(
        n_chars=len(preview),
        text_preview=preview,
        existing_schemas_context=context,
    )

    # Selecionar modelo (primario para melhor qualidade, nao o mais barato)
    model_id = SUGGEST_MODEL or (models[0] if models else "mistral-large-3")

    response = llm_client.chat.completions.create(
        model=model_id,
        messages=[{"role": "user", "content": prompt}],
        max_tokens=4096,
        temperature=0.1,
        response_format={"type": "json_object"},
    )

    raw = response.choices[0].message.content or "{}"

    # Parse JSON (handle markdown fences)
    raw = raw.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)

    data = json.loads(raw)

    # Validar campos obrigatorios
    suggested = {
        "name": data.get("name", ""),
        "display_name": data.get("display_name", ""),
        "description": data.get("description", ""),
        "json_schema": data.get("json_schema", {}),
        "prompt_template": data.get("prompt_template", ""),
        "classification_hints": data.get("classification_hints", []),
    }

    # Validar que prompt_template contem placeholders
    pt = suggested["prompt_template"]
    if "{DOCUMENT_TEXT}" not in pt or "{JSON_SCHEMA}" not in pt:
        suggested["prompt_template"] = _generate_default_prompt(
            suggested["display_name"], suggested["description"]
        )

    # Validar slug
    name = suggested["name"]
    if not re.match(r"^[a-z0-9\-]+$", name):
        suggested["name"] = re.sub(r"[^a-z0-9\-]", "-", name.lower()).strip("-")

    # Checar similaridade com schemas existentes
    similar = []
    if existing_schemas:
        for s in existing_schemas:
            s_hints = set(h.upper() for h in s.get("hints", []))
            new_hints = set(h.upper() for h in suggested["classification_hints"])
            overlap = s_hints & new_hints
            if overlap:
                similar.append({
                    "schema_name": s["name"],
                    "overlapping_hints": list(overlap),
                })

    return {
        "suggested_schema": suggested,
        "confidence": float(data.get("confidence", 0.5)),
        "reasoning": data.get("reasoning", ""),
        "similar_existing_schemas": similar,
    }


def _generate_default_prompt(display_name: str, description: str) -> str:
    """Gera prompt template padrao quando o LLM nao inclui os placeholders."""
    return (
        f"Voce e um especialista em leitura de documentos medicos brasileiros.\n\n"
        f"Tipo de documento: {display_name}\n"
        f"{description}\n\n"
        f"Extraia os dados estruturados do documento abaixo:\n\n"
        f"=== DOCUMENTO ===\n{{DOCUMENT_TEXT}}\n================\n\n"
        f"Retorne apenas o JSON no formato abaixo:\n\n"
        f"```json\n{{JSON_SCHEMA}}\n```\n\n"
        f"Nao escreva nenhuma explicacao adicional. Retorne apenas o JSON."
    )
