"""Classificador de documentos — identifica o tipo e seleciona o schema.

Estrategia hibrida:
    1. Se so existe 1 schema no catalogo → retorna direto (``single_schema``).
    2. **Keyword fast-path**: busca ``classification_hints`` de cada schema nos
       primeiros 2 000 caracteres do texto OCR. Se um schema domina as
       correspondencias, retorna sem chamar LLM (``keyword``).
    3. **LLM classification**: envia texto + catalogo de schemas para o modelo
       mais economico do Foundry e pede classificacao JSON (``llm``).
    4. **Fallback**: se o LLM falha, retorna o primeiro schema da lista
       ordenada por nome (``default``).

O modulo expoe uma unica funcao publica ``classify_document`` que abstrai
toda a cadeia acima.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Optional

from app.schema_store import ExtractionSchema

# Maximo de caracteres do texto OCR enviados ao classificador.
TEXT_PREVIEW_LENGTH = 2000

# Minimo de keyword hits para considerar match no fast-path.
MIN_KEYWORD_HITS = 2

# Prompt template de classificacao.
CLASSIFICATION_PROMPT = """Voce e um classificador de documentos medicos brasileiros.
Analise o trecho de texto abaixo (extraido via OCR) e determine qual schema de extracao e mais adequado.

=== TEXTO (primeiros {n_chars} caracteres) ===
{text_preview}
===============================================

Schemas disponiveis:
{schema_catalog}

Regras:
- Escolha exatamente UM schema da lista acima.
- Se nenhum schema parece adequado, escolha o mais proximo e indique confidence baixa.
- confidence e um numero entre 0.0 e 1.0.
- document_type e um rotulo legivel em portugues para o tipo de documento detectado.

Retorne APENAS um JSON valido (sem explicacao adicional):
{{"schema_name": "...", "confidence": 0.0, "document_type": "...", "reason": "..."}}"""


@dataclass
class ClassificationResult:
    """Resultado da classificacao de um documento."""

    schema_name: str
    confidence: float
    document_type: str
    method: str  # "keyword" | "llm" | "single_schema" | "default"
    candidates: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Funcao publica principal
# ---------------------------------------------------------------------------

def classify_document(
    text: str,
    schemas: list[ExtractionSchema],
    llm_client: Any = None,
) -> ClassificationResult:
    """Classifica um documento e retorna o schema mais adequado.

    Args:
        text: Texto OCR completo (ja enriquecido com contexto medico).
        schemas: Lista de schemas disponiveis.
        llm_client: Instancia ``AzureOpenAI`` para classificacao LLM.
                     Se ``None``, tenta obter via provider.

    Returns:
        ClassificationResult com o schema selecionado.
    """
    if not schemas:
        raise ValueError("Nenhum schema disponivel para classificacao")

    # Caso trivial: so existe 1 schema
    if len(schemas) == 1:
        s = schemas[0]
        return ClassificationResult(
            schema_name=s.name,
            confidence=1.0,
            document_type=s.display_name,
            method="single_schema",
            candidates=[{"schema_name": s.name, "confidence": 1.0, "reason": "unico schema disponivel"}],
        )

    # Keyword fast-path
    keyword_result = _classify_by_keywords(text, schemas)
    if keyword_result is not None:
        return keyword_result

    # LLM classification
    try:
        return _classify_by_llm(text, schemas, llm_client)
    except Exception as exc:  # noqa: BLE001
        print(f"WARN classificacao LLM falhou: {exc}")
        # Fallback: primeiro schema por ordem alfabetica
        first = sorted(schemas, key=lambda s: s.name)[0]
        return ClassificationResult(
            schema_name=first.name,
            confidence=0.0,
            document_type=first.display_name,
            method="default",
            candidates=[{"schema_name": first.name, "confidence": 0.0, "reason": "fallback — LLM indisponivel"}],
        )


# ---------------------------------------------------------------------------
# Keyword fast-path
# ---------------------------------------------------------------------------

def _classify_by_keywords(
    text: str,
    schemas: list[ExtractionSchema],
) -> Optional[ClassificationResult]:
    """Tenta classificar por correspondencia de keywords nos primeiros chars.

    Retorna ``None`` se o resultado for ambiguo (mais de um schema com
    muitos hits, ou nenhum com hits suficientes).
    """
    preview = text[:TEXT_PREVIEW_LENGTH].upper()

    scores: list[tuple[ExtractionSchema, int]] = []
    for schema in schemas:
        if not schema.classification_hints:
            scores.append((schema, 0))
            continue
        hits = sum(
            1 for hint in schema.classification_hints
            if re.search(re.escape(hint.upper()), preview)
        )
        scores.append((schema, hits))

    scores.sort(key=lambda t: t[1], reverse=True)

    best_schema, best_hits = scores[0]
    if best_hits < MIN_KEYWORD_HITS:
        return None  # nenhum match forte

    # Verificar ambiguidade: segundo lugar deve ter significativamente menos
    if len(scores) > 1:
        _, second_hits = scores[1]
        if second_hits >= best_hits:
            return None  # ambiguo

    # Confidence proporcional: hits / total_hints do schema (cap 0.99)
    total_hints = len(best_schema.classification_hints) or 1
    confidence = min(0.99, best_hits / total_hints)

    candidates = [
        {
            "schema_name": s.name,
            "confidence": round(min(0.99, h / (len(s.classification_hints) or 1)) if h > 0 else 0.0, 3),
            "reason": f"{h} keyword hits",
        }
        for s, h in scores[:3]
    ]

    return ClassificationResult(
        schema_name=best_schema.name,
        confidence=round(confidence, 3),
        document_type=best_schema.display_name,
        method="keyword",
        candidates=candidates,
    )


# ---------------------------------------------------------------------------
# LLM classification
# ---------------------------------------------------------------------------

def _get_classification_model(models: list[str]) -> str:
    """Retorna o modelo a usar para classificacao.

    Prioridade:
        1. ``CLASSIFICATION_MODEL`` env var
        2. Ultimo modelo da lista Foundry (mais economico)
    """
    env_model = os.getenv("CLASSIFICATION_MODEL", "").strip()
    if env_model:
        return env_model
    if models:
        return models[-1]
    return "mistral-medium-2505"


def _build_schema_catalog(schemas: list[ExtractionSchema]) -> str:
    """Formata o catalogo de schemas para o prompt."""
    lines = []
    for s in schemas:
        hints_str = f" | keywords: {', '.join(s.classification_hints)}" if s.classification_hints else ""
        lines.append(f"- {s.name}: {s.description}{hints_str}")
    return "\n".join(lines)


def _classify_by_llm(
    text: str,
    schemas: list[ExtractionSchema],
    llm_client: Any,
) -> ClassificationResult:
    """Classifica usando LLM Foundry."""
    if llm_client is None:
        from app.providers import get_provider
        provider = get_provider()
        llm_client = provider.llm_client

    # Obter lista de modelos para selecionar o de classificacao
    models: list[str] = []
    try:
        from app.providers import get_provider
        models = get_provider().models
    except Exception:  # noqa: BLE001
        pass

    model_id = _get_classification_model(models)

    preview = text[:TEXT_PREVIEW_LENGTH]
    catalog = _build_schema_catalog(schemas)
    prompt = CLASSIFICATION_PROMPT.format(
        n_chars=len(preview),
        text_preview=preview,
        schema_catalog=catalog,
    )

    # Nomes validos de schema para validacao do resultado
    valid_names = {s.name for s in schemas}

    response = llm_client.chat.completions.create(
        model=model_id,
        messages=[{"role": "user", "content": prompt}],
        max_tokens=200,
        temperature=0.0,
        response_format={"type": "json_object"},
    )

    raw = response.choices[0].message.content or "{}"

    # Parse JSON (lidar com markdown fences)
    if "```json" in raw:
        json_start = raw.find("```json") + 7
        json_end = raw.find("```", json_start)
        raw = raw[json_start:json_end].strip()
    elif "```" in raw:
        json_start = raw.find("```") + 3
        json_end = raw.find("```", json_start)
        raw = raw[json_start:json_end].strip()

    data = json.loads(raw)

    schema_name = data.get("schema_name", "")
    if schema_name not in valid_names:
        # LLM retornou schema invalido — fallback para o mais proximo
        # ou primeiro da lista
        first = sorted(schemas, key=lambda s: s.name)[0]
        schema_name = first.name

    confidence = float(data.get("confidence", 0.5))
    confidence = max(0.0, min(1.0, confidence))

    document_type = data.get("document_type", "")
    reason = data.get("reason", "")

    return ClassificationResult(
        schema_name=schema_name,
        confidence=round(confidence, 3),
        document_type=document_type,
        method="llm",
        candidates=[{"schema_name": schema_name, "confidence": confidence, "reason": reason}],
    )
