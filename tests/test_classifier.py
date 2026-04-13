"""Testes unitarios do modulo app.classifier.

Cobre:
- Keyword fast-path (match forte, ambiguo, sem hints)
- Fallback para single schema
- Fallback default quando LLM falha
- Classificacao LLM com mock
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app.classifier import (
    ClassificationResult,
    _classify_by_keywords,
    classify_document,
)
from app.schema_store import ExtractionSchema


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _make_schema(name: str, display: str, description: str = "", hints: list | None = None) -> ExtractionSchema:
    return ExtractionSchema(
        name=name,
        display_name=display,
        description=description,
        prompt_template="{DOCUMENT_TEXT} {JSON_SCHEMA}",
        json_schema={"field": ""},
        classification_hints=hints or [],
    )


SCHEMA_TISS = _make_schema(
    "tiss-medico",
    "TISS - Guia Medica",
    "Extracao de guias TISS",
    ["GUIA TISS", "SP/SADT", "SADT", "TUSS", "TISS"],
)

SCHEMA_LAUDO = _make_schema(
    "laudo-exame",
    "Laudo de Exame",
    "Extracao de laudos laboratoriais",
    ["LAUDO", "RESULTADO DE EXAME", "VALORES DE REFERENCIA"],
)

SCHEMA_RECEITA = _make_schema(
    "receita-medica",
    "Receita Medica",
    "Extracao de receitas medicas",
    ["RECEITUARIO", "RECEITA", "POSOLOGIA", "USO ORAL"],
)

SCHEMA_NO_HINTS = _make_schema(
    "generico",
    "Generico",
    "Schema sem hints",
    [],
)


# ---------------------------------------------------------------------------
# Single schema
# ---------------------------------------------------------------------------

class TestSingleSchema:
    def test_returns_single_schema_with_full_confidence(self):
        result = classify_document("qualquer texto", [SCHEMA_TISS])
        assert result.schema_name == "tiss-medico"
        assert result.confidence == 1.0
        assert result.method == "single_schema"

    def test_single_schema_no_llm_called(self):
        # Nao deve tentar chamar LLM
        result = classify_document("qualquer texto", [SCHEMA_TISS], llm_client=None)
        assert result.method == "single_schema"


# ---------------------------------------------------------------------------
# Keyword fast-path
# ---------------------------------------------------------------------------

class TestKeywordClassification:
    def test_strong_keyword_match(self):
        text = "GUIA TISS - SP/SADT - Solicitacao de exame numero 12345 TUSS"
        result = _classify_by_keywords(text, [SCHEMA_TISS, SCHEMA_LAUDO])
        assert result is not None
        assert result.schema_name == "tiss-medico"
        assert result.method == "keyword"
        assert result.confidence > 0.0

    def test_no_match_returns_none(self):
        text = "texto completamente aleatorio sem nenhuma keyword conhecida"
        result = _classify_by_keywords(text, [SCHEMA_TISS, SCHEMA_LAUDO])
        assert result is None

    def test_ambiguous_returns_none(self):
        # Schemas com mesmo numero de hits devem ser ambiguos
        schema_a = _make_schema("tipo-a", "Tipo A", hints=["ALFA", "BETA"])
        schema_b = _make_schema("tipo-b", "Tipo B", hints=["ALFA", "BETA"])
        text = "ALFA BETA conteudo"
        result = _classify_by_keywords(text, [schema_a, schema_b])
        # Ambos tem 2 hits — ambiguo
        assert result is None

    def test_schemas_without_hints_score_zero(self):
        text = "GUIA TISS SP/SADT algum conteudo medico"
        result = _classify_by_keywords(text, [SCHEMA_TISS, SCHEMA_NO_HINTS])
        assert result is not None
        assert result.schema_name == "tiss-medico"

    def test_case_insensitive(self):
        text = "guia tiss sp/sadt tuss procedimento medico"
        result = _classify_by_keywords(text, [SCHEMA_TISS, SCHEMA_LAUDO])
        assert result is not None
        assert result.schema_name == "tiss-medico"

    def test_receita_matches(self):
        text = "RECEITUARIO ESPECIAL - RECEITA MEDICA - Posologia: tomar 1x ao dia USO ORAL"
        result = _classify_by_keywords(text, [SCHEMA_TISS, SCHEMA_LAUDO, SCHEMA_RECEITA])
        assert result is not None
        assert result.schema_name == "receita-medica"

    def test_candidates_ordered_by_score(self):
        text = "GUIA TISS SP/SADT SADT TUSS TISS"  # 5 hits TISS, 0 LAUDO
        result = _classify_by_keywords(text, [SCHEMA_TISS, SCHEMA_LAUDO])
        assert result is not None
        assert len(result.candidates) >= 1
        assert result.candidates[0]["schema_name"] == "tiss-medico"


# ---------------------------------------------------------------------------
# classify_document integration
# ---------------------------------------------------------------------------

class TestClassifyDocument:
    def test_empty_schemas_raises(self):
        with pytest.raises(ValueError, match="Nenhum schema"):
            classify_document("texto", [])

    def test_keyword_match_skips_llm(self):
        text = "GUIA TISS SP/SADT TUSS procedimento"
        # Nao passa llm_client — se tentasse chamar LLM, falharia
        result = classify_document(text, [SCHEMA_TISS, SCHEMA_LAUDO], llm_client=None)
        assert result.method == "keyword"
        assert result.schema_name == "tiss-medico"

    def test_fallback_when_no_keywords_and_no_llm(self):
        """Sem keyword match e sem LLM disponivel, deve retornar default."""
        text = "texto sem nenhuma keyword reconhecida em nenhum schema"
        # llm_client=None e provider nao disponivel nos testes
        with patch("app.classifier._classify_by_llm", side_effect=Exception("sem LLM")):
            result = classify_document(text, [SCHEMA_TISS, SCHEMA_LAUDO])
        assert result.method == "default"
        assert result.confidence == 0.0
        # Default = primeiro por ordem alfabetica
        assert result.schema_name == "laudo-exame"

    def test_llm_classification_called_when_keywords_ambiguous(self):
        """Quando keywords sao ambiguas, deve chamar LLM."""
        text = "texto ambiguo"  # sem keyword match

        fake_llm_result = ClassificationResult(
            schema_name="laudo-exame",
            confidence=0.85,
            document_type="Laudo Laboratorial",
            method="llm",
            candidates=[{"schema_name": "laudo-exame", "confidence": 0.85, "reason": "test"}],
        )

        with patch("app.classifier._classify_by_llm", return_value=fake_llm_result) as mock_llm:
            result = classify_document(text, [SCHEMA_TISS, SCHEMA_LAUDO], llm_client="fake")
        mock_llm.assert_called_once()
        assert result.method == "llm"
        assert result.schema_name == "laudo-exame"


# ---------------------------------------------------------------------------
# ClassificationResult
# ---------------------------------------------------------------------------

class TestClassificationResult:
    def test_to_dict(self):
        r = ClassificationResult(
            schema_name="tiss-medico",
            confidence=0.95,
            document_type="Guia TISS",
            method="keyword",
            candidates=[],
        )
        d = r.to_dict()
        assert d["schema_name"] == "tiss-medico"
        assert d["confidence"] == 0.95
        assert d["method"] == "keyword"
