"""Testes do gate TA4H condicional baseado em ``schema.is_health``.

Valida que Azure Text Analytics for Health so eh acionado quando:
1. Env ``USE_HEALTH_ANALYTICS=true`` E
2. O schema resolvido tem ``is_health=True`` (ou schema nao-resolvido / "auto").

Mockamos ``analyze_health_entities`` para nao chamar Azure real.
"""
from __future__ import annotations

import os
from unittest.mock import patch

import pytest

from app.providers.azure import AzureProvider
from app.schema_store import ExtractionSchema, save_schema


# Precisamos de bytes PDF minimos que o provider aceite. O provider espera
# %PDF- no header; vamos patchear _is_pdf e os extractors para retornar texto
# fixo, evitando qualquer dependencia de Azure real.

_MINIMAL_PDF = b"%PDF-1.4\n" + b"0" * 100


@pytest.fixture
def provider():
    """Azure provider com OCR mockado para retornar texto fixo."""
    p = AzureProvider.__new__(AzureProvider)  # bypass __init__
    # O tracer e contadores sao no-ops sem config; ok para teste
    return p


def _patched_di(*args, **kwargs):
    return "TEXTO CLINICO SIMULADO COM MAIS DE CINQUENTA CARACTERES PARA PASSAR THRESHOLD"


@pytest.fixture
def mock_ocr():
    """Patcha Document Intelligence para retornar texto fixo (evita rede)."""
    with patch("app.azure.doc_intelligence.extract_with_doc_intelligence", _patched_di):
        yield


def _make_schema(name: str, is_health: bool) -> None:
    save_schema(ExtractionSchema(
        name=name,
        display_name=name,
        description="",
        prompt_template="x {DOCUMENT_TEXT} y {JSON_SCHEMA}",
        json_schema={},
        is_health=is_health,
    ))


def test_ta4h_called_when_is_health_true(provider, mock_ocr, monkeypatch):
    """Schema is_health=True + env on → TA4H deve ser chamado."""
    _make_schema("clinico", is_health=True)
    monkeypatch.setenv("USE_HEALTH_ANALYTICS", "true")

    with patch(
        "app.azure.health_analytics.analyze_health_entities",
        return_value={"medications": ["aspirina"]},
    ) as mock_ta4h:
        result = provider.extract_text(_MINIMAL_PDF, schema_name="clinico")

    assert mock_ta4h.called, "TA4H deveria ter sido chamado"
    assert result.medical_entities == {"medications": ["aspirina"]}


def test_ta4h_skipped_when_is_health_false(provider, mock_ocr, monkeypatch):
    """Schema is_health=False + env on → TA4H NAO deve ser chamado."""
    _make_schema("admin", is_health=False)
    monkeypatch.setenv("USE_HEALTH_ANALYTICS", "true")

    with patch(
        "app.azure.health_analytics.analyze_health_entities",
        return_value={"medications": ["aspirina"]},
    ) as mock_ta4h:
        result = provider.extract_text(_MINIMAL_PDF, schema_name="admin")

    assert not mock_ta4h.called, "TA4H deveria ter sido pulado (is_health=False)"
    assert result.medical_entities == {}


def test_ta4h_called_when_schema_is_auto(provider, mock_ocr, monkeypatch):
    """schema_name='auto' (ainda nao resolvido) + env on → TA4H chamado (legado)."""
    monkeypatch.setenv("USE_HEALTH_ANALYTICS", "true")

    with patch(
        "app.azure.health_analytics.analyze_health_entities",
        return_value={"medications": ["dipirona"]},
    ) as mock_ta4h:
        result = provider.extract_text(_MINIMAL_PDF, schema_name="auto")

    assert mock_ta4h.called, "TA4H deveria ter sido chamado em schema=auto"
    assert result.medical_entities == {"medications": ["dipirona"]}


def test_ta4h_called_when_schema_name_none(provider, mock_ocr, monkeypatch):
    """schema_name=None (default) + env on → TA4H chamado (backward-compat)."""
    monkeypatch.setenv("USE_HEALTH_ANALYTICS", "true")

    with patch(
        "app.azure.health_analytics.analyze_health_entities",
        return_value={"medications": ["paracetamol"]},
    ) as mock_ta4h:
        result = provider.extract_text(_MINIMAL_PDF)

    assert mock_ta4h.called, "TA4H deveria ser chamado quando schema_name=None"
    assert result.medical_entities == {"medications": ["paracetamol"]}


def test_ta4h_skipped_when_env_false_regardless_of_schema(provider, mock_ocr, monkeypatch):
    """Regressao: env USE_HEALTH_ANALYTICS=false → TA4H nunca chama, mesmo com is_health=True."""
    _make_schema("clinico-regr", is_health=True)
    monkeypatch.setenv("USE_HEALTH_ANALYTICS", "false")

    with patch(
        "app.azure.health_analytics.analyze_health_entities",
        return_value={"medications": ["x"]},
    ) as mock_ta4h:
        result = provider.extract_text(_MINIMAL_PDF, schema_name="clinico-regr")

    assert not mock_ta4h.called
    assert result.medical_entities == {}


def test_classification_result_carries_is_health():
    """ClassificationResult deve expor o is_health do schema inferido."""
    from app.classifier import classify_document

    _make_schema("saude-only", is_health=True)
    schemas = [ExtractionSchema(
        name="saude-only",
        display_name="Saude",
        description="",
        prompt_template="x",
        json_schema={},
        is_health=True,
    )]

    # single_schema path — nao precisa de LLM
    result = classify_document("qualquer texto", schemas)
    assert result.is_health is True
    assert result.schema_name == "saude-only"
