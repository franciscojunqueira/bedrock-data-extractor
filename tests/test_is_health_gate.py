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


def test_classification_result_keyword_path_carries_is_health():
    """Keyword fast-path tambem deve propagar is_health."""
    from app.classifier import classify_document

    schemas = [
        ExtractionSchema(
            name="clinico-kw",
            display_name="Clinico KW",
            description="",
            prompt_template="x",
            json_schema={},
            classification_hints=["LAUDO", "DIAGNOSTICO"],
            is_health=True,
        ),
        ExtractionSchema(
            name="admin-kw",
            display_name="Admin KW",
            description="",
            prompt_template="x",
            json_schema={},
            classification_hints=["CPF", "RG"],
            is_health=False,
        ),
    ]

    # Texto tem 2 hints de "clinico-kw" e nenhum de "admin-kw"
    text = "LAUDO MEDICO SOBRE DIAGNOSTICO DIFERENCIAL ..." + "x" * 200
    result = classify_document(text, schemas)
    assert result.method == "keyword"
    assert result.schema_name == "clinico-kw"
    assert result.is_health is True


# ---------------------------------------------------------------------------
# Endpoints /api/classify e /api/extract propagam is_health
# ---------------------------------------------------------------------------

def test_classify_endpoint_returns_is_health(app_client, sample_pdf_bytes):
    """POST /api/classify deve incluir is_health no response."""
    from unittest.mock import patch

    from app.classifier import ClassificationResult

    fake_result = ClassificationResult(
        schema_name="tiss-medico",
        confidence=0.9,
        document_type="TISS",
        method="keyword",
        candidates=[{"schema_name": "tiss-medico", "confidence": 0.9, "reason": "kw"}],
        is_health=True,
    )
    with patch("app.extraction.classify_only", return_value=fake_result):
        r = app_client.post(
            "/api/classify",
            files={"file": ("doc.pdf", sample_pdf_bytes, "application/pdf")},
        )
    assert r.status_code == 200
    assert r.json()["is_health"] is True


def test_list_schemas_includes_is_health(app_client):
    """GET /api/schemas deve retornar is_health em cada item."""
    r = app_client.get("/api/schemas")
    assert r.status_code == 200
    for s in r.json():
        assert "is_health" in s, f"schema {s['name']} sem is_health no summary"
    # tiss-medico (seed) deve estar true
    tiss = next(s for s in r.json() if s["name"] == "tiss-medico")
    assert tiss["is_health"] is True


def test_put_omitting_is_health_preserves_value(app_client):
    """PUT sem o campo is_health nao deve alterar o valor existente."""
    # cria com is_health=true
    payload = {
        "name": "preserve-test",
        "display_name": "Preserve",
        "description": "",
        "prompt_template": "Extract: {DOCUMENT_TEXT}\n\n{JSON_SCHEMA}",
        "json_schema": {"x": ""},
        "is_health": True,
    }
    app_client.post("/api/schemas", json=payload)

    # PUT so mudando description — is_health deve continuar true
    r = app_client.request(
        "PUT",
        "/api/schemas/preserve-test",
        json={"description": "atualizada"},
    )
    assert r.status_code == 200
    body = app_client.get("/api/schemas/preserve-test").json()
    assert body["is_health"] is True
    assert body["description"] == "atualizada"

    app_client.request("DELETE", "/api/schemas/preserve-test")


def test_roundtrip_is_health_via_schema_store():
    """save_schema/get_schema preserva is_health em ambos sentidos."""
    from app.schema_store import get_schema, save_schema

    s_true = ExtractionSchema(
        name="rt-true",
        display_name="RT True",
        description="",
        prompt_template="x",
        json_schema={},
        is_health=True,
    )
    save_schema(s_true)
    loaded = get_schema("rt-true")
    assert loaded is not None
    assert loaded.is_health is True

    s_false = ExtractionSchema(
        name="rt-false",
        display_name="RT False",
        description="",
        prompt_template="x",
        json_schema={},
        is_health=False,
    )
    save_schema(s_false)
    loaded = get_schema("rt-false")
    assert loaded is not None
    assert loaded.is_health is False


def test_extract_text_does_not_query_redis_when_schema_none(provider, mock_ocr, monkeypatch):
    """Quando schema_name=None, o provider NAO deve tentar ler schema do Redis."""
    monkeypatch.setenv("USE_HEALTH_ANALYTICS", "true")

    with patch("app.schema_store.get_schema") as mock_get, patch(
        "app.azure.health_analytics.analyze_health_entities",
        return_value={},
    ):
        provider.extract_text(_MINIMAL_PDF, schema_name=None)

    assert not mock_get.called, "get_schema nao deveria ser chamado com schema_name=None"


def test_extract_text_missing_schema_falls_back_to_legacy(provider, mock_ocr, monkeypatch):
    """Schema inexistente no Redis + env on → TA4H roda (fallback seguro)."""
    monkeypatch.setenv("USE_HEALTH_ANALYTICS", "true")

    with patch(
        "app.azure.health_analytics.analyze_health_entities",
        return_value={"medications": ["x"]},
    ) as mock_ta4h:
        result = provider.extract_text(_MINIMAL_PDF, schema_name="nao-existe")

    # Schema nao encontrado → get_schema retorna None → schema_allows_ta4h fica True
    assert mock_ta4h.called, "Schema inexistente deve preservar comportamento legado"
    assert result.medical_entities == {"medications": ["x"]}


# ---------------------------------------------------------------------------
# Pipeline end-to-end (run_pipeline)
# ---------------------------------------------------------------------------

def test_run_pipeline_passes_schema_to_provider(monkeypatch):
    """run_pipeline deve passar schema_name para provider.extract_text."""
    from unittest.mock import MagicMock

    from app import extraction
    from app.providers.base import ExtractionResult

    captured = {}

    class SpyProvider:
        llm_client = None

        def extract_text(self, pdf_bytes, schema_name=None):
            captured["schema_name"] = schema_name
            return ExtractionResult(text="x" * 100, method="fake", medical_entities={})

        def extract_structured_data(self, text, schema_name="tiss-medico"):
            return {"ok": True}

    monkeypatch.setattr("app.providers.get_provider", lambda: SpyProvider())
    extraction.run_pipeline(b"%PDF-1.4\n" + b"0" * 50, schema_name="tiss-medico")
    assert captured["schema_name"] == "tiss-medico"


def test_run_pipeline_auto_passes_auto_literal_to_provider(monkeypatch):
    """Em schema=auto, extract_text recebe 'auto' (antes da classificacao)."""
    from app import extraction
    from app.providers.base import ExtractionResult

    captured = {}

    class SpyProvider:
        llm_client = None
        models: list = []

        def extract_text(self, pdf_bytes, schema_name=None):
            captured["schema_name"] = schema_name
            return ExtractionResult(text="x" * 100, method="fake", medical_entities={})

        def extract_structured_data(self, text, schema_name="tiss-medico"):
            return {"ok": True}

    monkeypatch.setattr("app.providers.get_provider", lambda: SpyProvider())
    extraction.run_pipeline(b"%PDF-1.4\n" + b"0" * 50, schema_name="auto")
    assert captured["schema_name"] == "auto"


# ---------------------------------------------------------------------------
# Script de migracao (idempotente)
# ---------------------------------------------------------------------------

def test_migration_script_plan_add_default_and_promote_seed(monkeypatch):
    """O script planeja add_default para schemas legados e promote_seed para tiss-medico."""
    import importlib.util
    import json as _json
    from pathlib import Path

    import fakeredis

    fake = fakeredis.FakeRedis(decode_responses=True)
    # Schema legado sem is_health
    fake.set("schema:legacy", _json.dumps({
        "name": "legacy",
        "display_name": "Legacy",
        "description": "",
        "prompt_template": "x",
        "json_schema": {},
        "classification_hints": [],
        "created_at": "2026-01-01",
        "updated_at": "2026-01-01",
    }))
    fake.sadd("schema:__index__", "legacy")
    # Seed tiss-medico sem is_health (simula estado pre-migracao)
    fake.set("schema:tiss-medico", _json.dumps({
        "name": "tiss-medico",
        "display_name": "TISS",
        "description": "",
        "prompt_template": "x",
        "json_schema": {},
        "classification_hints": [],
    }))
    fake.sadd("schema:__index__", "tiss-medico")

    # Carregar script como modulo
    script_path = Path(__file__).resolve().parent.parent / "scripts" / "migrations" / "2026-04-is-health.py"
    spec = importlib.util.spec_from_file_location("migration_2026_04", script_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    plan = mod._plan_changes(fake)
    actions = {item["name"]: item["action"] for item in plan}
    assert actions["legacy"] == "add_default"
    assert actions["tiss-medico"] == "promote_seed"

    # Apply e verifica
    mod._apply(fake, plan)
    legacy = _json.loads(fake.get("schema:legacy"))
    tiss = _json.loads(fake.get("schema:tiss-medico"))
    assert legacy["is_health"] is False
    assert tiss["is_health"] is True

    # Idempotencia: segunda execucao marca tudo como unchanged
    plan2 = mod._plan_changes(fake)
    actions2 = {item["name"]: item["action"] for item in plan2}
    assert actions2["legacy"] == "unchanged"
    assert actions2["tiss-medico"] == "unchanged"


def test_migration_script_handles_invalid_json(monkeypatch):
    """JSON invalido nao deve quebrar o script — reporta como erro."""
    import importlib.util
    from pathlib import Path

    import fakeredis

    fake = fakeredis.FakeRedis(decode_responses=True)
    fake.set("schema:broken", "isso nao e JSON")
    fake.sadd("schema:__index__", "broken")

    script_path = Path(__file__).resolve().parent.parent / "scripts" / "migrations" / "2026-04-is-health.py"
    spec = importlib.util.spec_from_file_location("migration_2026_04_err", script_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    plan = mod._plan_changes(fake)
    assert any(i["action"] == "error" and i["name"] == "broken" for i in plan)
