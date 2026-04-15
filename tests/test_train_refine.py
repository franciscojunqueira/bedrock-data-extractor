"""Testes dos endpoints /api/schemas/train e /api/schemas/{name}/refine.

Mocks a AnthropicProvider para nao chamar Claude real. Foco:
- 202 + job_id ao submeter
- 400 se premium indisponivel / model_tier invalido
- 404 em job nao encontrado
- polling ate done com tokens_consumed/cost
- headers X-Model-Used / X-Cost-Estimate-USD
"""

from __future__ import annotations

import time
from unittest.mock import patch

import pytest


# ---------------------------------------------------------------------------
# Fixtures auxiliares
# ---------------------------------------------------------------------------

def _fake_analyze_result():
    return {
        "name": "grd-test",
        "display_name": "GRD Test",
        "description": "Guia Remessa Digital",
        "json_schema": {
            "type": "object",
            "properties": {"numero": {"type": "string"}},
            "required": ["numero"],
        },
        "prompt_template": "Extraia {JSON_SCHEMA} de {DOCUMENT_TEXT}",
        "classification_hints": ["GUIA", "REMESSA"],
        "is_health": False,
        "confidence": 0.85,
        "reasoning": "campos observados em todas as paginas",
        "variability_notes": "layout consistente",
        "usage": {
            "input_tokens": 5000,
            "output_tokens": 800,
            "image_count": 2,
            "elapsed_ms": 3000,
            "model": "claude-opus-4-6",
        },
    }


def _fake_refine_result():
    return {
        "diff": {
            "added_fields": [{"field": "carimbo", "type": "string", "reason": "visto nos novos"}],
            "newly_optional": [],
            "updated_hints": {"add": [], "remove": []},
            "is_health_change": None,
        },
        "revised_schema": {
            "name": "grd-test",
            "display_name": "GRD Test",
            "description": "atualizado",
            "json_schema": {
                "type": "object",
                "properties": {"numero": {"type": "string"}, "carimbo": {"type": "string"}},
                "required": ["numero"],
            },
            "prompt_template": "Extraia {JSON_SCHEMA} de {DOCUMENT_TEXT}",
            "classification_hints": ["GUIA", "REMESSA"],
            "is_health": False,
        },
        "confidence": 0.8,
        "reasoning": "adicionei carimbo",
        "usage": {
            "input_tokens": 4000,
            "output_tokens": 500,
            "image_count": 1,
            "elapsed_ms": 2000,
            "model": "claude-opus-4-6",
        },
    }


@pytest.fixture
def mock_anthropic_available(monkeypatch):
    """Faz o provider Anthropic parecer disponivel sem precisar da lib."""
    from app.providers import anthropic as ap
    monkeypatch.setattr(ap, "is_available", lambda: True)
    yield


@pytest.fixture
def mock_anthropic_provider(monkeypatch, mock_anthropic_available):
    """Substitui AnthropicProvider + get_provider para aceitar name='anthropic'."""
    from app.providers import anthropic as ap

    class _FakeAnthropicProvider:
        def analyze_images_for_schema(self, images, hints=None):
            return _fake_analyze_result()

        def refine_schema(self, current_schema, new_images):
            return _fake_refine_result()

        def extract_text(self, pdf_bytes, schema_name=None):
            raise NotImplementedError

        def extract_structured_data(self, text, schema_name="tiss-medico"):
            return {"fake": True}

    fake = _FakeAnthropicProvider()

    # O conftest substitui get_provider() por uma versao sem args (fake Azure).
    # Precisamos re-patch para aceitar name e rotear anthropic -> fake.
    import app.providers as providers_mod
    azure_fake = providers_mod.get_provider()

    def _routed_get_provider(name=None):
        if name == "anthropic":
            return fake
        return azure_fake

    monkeypatch.setattr(providers_mod, "get_provider", _routed_get_provider)
    from app.providers import factory
    monkeypatch.setattr(factory, "get_provider", _routed_get_provider)
    # isinstance check em suggest_jobs/train_jobs/refine_jobs
    monkeypatch.setattr(ap, "AnthropicProvider", _FakeAnthropicProvider)
    yield fake


@pytest.fixture
def mock_image_conversion(monkeypatch):
    """Faz image_utils.to_png_list retornar 2 pseudo-PNGs sem precisar de PyMuPDF real."""
    from app import image_utils
    # PNG magic header + bytes minimos validos
    fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
    monkeypatch.setattr(image_utils, "to_png_list", lambda data, *a, **kw: [fake_png, fake_png])
    yield


def _wait_job_done(app_client, poll_url, timeout_s=5):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        r = app_client.get(poll_url)
        assert r.status_code == 200, r.text
        body = r.json()
        if body["status"] in ("done", "error"):
            return r, body
        time.sleep(0.1)
    raise AssertionError(f"job nao completou em {timeout_s}s, ultimo body={body}")


# ---------------------------------------------------------------------------
# /api/schemas/train
# ---------------------------------------------------------------------------

def test_train_without_key_rejects_400(app_client, sample_pdf_bytes, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    from app.providers import anthropic as ap
    monkeypatch.setattr(ap, "is_available", lambda: False)

    r = app_client.post(
        "/api/schemas/train",
        files=[("files", ("a.pdf", sample_pdf_bytes, "application/pdf"))],
        data={"type_name": "test-type", "model_tier": "premium"},
    )
    assert r.status_code == 400
    assert "premium" in r.json()["detail"].lower() or "anthropic" in r.json()["detail"].lower()


def test_train_rejects_standard_tier(app_client, sample_pdf_bytes, mock_anthropic_available):
    r = app_client.post(
        "/api/schemas/train",
        files=[("files", ("a.pdf", sample_pdf_bytes, "application/pdf"))],
        data={"type_name": "test-type", "model_tier": "standard"},
    )
    assert r.status_code == 400
    assert "premium" in r.json()["detail"].lower()


def test_train_rejects_invalid_type_name(app_client, sample_pdf_bytes, mock_anthropic_available):
    r = app_client.post(
        "/api/schemas/train",
        files=[("files", ("a.pdf", sample_pdf_bytes, "application/pdf"))],
        data={"type_name": "Tipo Invalido!", "model_tier": "premium"},
    )
    assert r.status_code == 400


def test_train_rejects_empty_files(app_client, mock_anthropic_available):
    r = app_client.post(
        "/api/schemas/train",
        files=[("files", ("a.pdf", b"", "application/pdf"))],
        data={"type_name": "teste", "model_tier": "premium"},
    )
    assert r.status_code == 400


def test_train_submit_returns_202(app_client, sample_pdf_bytes, mock_anthropic_provider, mock_image_conversion):
    r = app_client.post(
        "/api/schemas/train",
        files=[
            ("files", ("a.pdf", sample_pdf_bytes, "application/pdf")),
            ("files", ("b.pdf", sample_pdf_bytes, "application/pdf")),
        ],
        data={"type_name": "grd-test", "display_name": "GRD Teste", "model_tier": "premium"},
    )
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["job_id"].startswith("t_")
    assert body["status"] == "queued"
    assert body["model_tier"] == "premium"
    assert body["file_count"] == 2
    assert "/api/schemas/train/jobs/" in body["poll_url"]
    assert r.headers["X-Model-Tier"] == "premium"


def test_train_full_roundtrip(app_client, sample_pdf_bytes, mock_anthropic_provider, mock_image_conversion):
    r = app_client.post(
        "/api/schemas/train",
        files=[
            ("files", ("a.pdf", sample_pdf_bytes, "application/pdf")),
            ("files", ("b.pdf", sample_pdf_bytes, "application/pdf")),
        ],
        data={"type_name": "grd-test", "display_name": "GRD", "model_tier": "premium"},
    )
    assert r.status_code == 202
    poll_url = r.json()["poll_url"]

    resp, body = _wait_job_done(app_client, poll_url)
    assert body["status"] == "done", body
    assert body["model_tier"] == "premium"
    assert body["file_count"] == 2
    result = body["result"]
    assert "suggested_schema" in result
    assert result["suggested_schema"]["name"] == "grd-test"
    assert result["model_used"].startswith("anthropic/")
    assert result["estimated_cost_usd"] > 0
    assert result["tokens_consumed"]["input"] > 0
    assert result["tokens_consumed"]["images"] >= 2
    # Headers de custo presentes quando done
    assert "X-Model-Used" in resp.headers
    assert "X-Cost-Estimate-USD" in resp.headers


def test_train_job_404_when_missing(app_client):
    r = app_client.get("/api/schemas/train/jobs/t_naoexiste")
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# /api/schemas/{name}/refine
# ---------------------------------------------------------------------------

def test_refine_requires_existing_schema(app_client, sample_pdf_bytes, mock_anthropic_available):
    r = app_client.post(
        "/api/schemas/nao-existe/refine",
        files=[("files", ("a.pdf", sample_pdf_bytes, "application/pdf"))],
        data={"model_tier": "premium"},
    )
    assert r.status_code == 400
    assert "nao encontrado" in r.json()["detail"].lower() or "não encontrado" in r.json()["detail"].lower()


def test_refine_full_roundtrip(app_client, sample_pdf_bytes, mock_anthropic_provider, mock_image_conversion):
    # tiss-medico e seedado automaticamente pelo fixture
    r = app_client.post(
        "/api/schemas/tiss-medico/refine",
        files=[("files", ("a.pdf", sample_pdf_bytes, "application/pdf"))],
        data={"model_tier": "premium"},
    )
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["job_id"].startswith("r_")
    assert body["schema_name"] == "tiss-medico"

    resp, body = _wait_job_done(app_client, body["poll_url"])
    assert body["status"] == "done", body
    result = body["result"]
    assert "diff" in result
    assert "revised_schema" in result
    assert result["model_used"].startswith("anthropic/")
    assert result["estimated_cost_usd"] > 0


def test_refine_rejects_standard_tier(app_client, sample_pdf_bytes, mock_anthropic_available):
    r = app_client.post(
        "/api/schemas/tiss-medico/refine",
        files=[("files", ("a.pdf", sample_pdf_bytes, "application/pdf"))],
        data={"model_tier": "standard"},
    )
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# /api/schemas/suggest com model_tier=premium
# ---------------------------------------------------------------------------

def test_suggest_premium_without_key_rejected(app_client, sample_pdf_bytes, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    from app.providers import anthropic as ap
    monkeypatch.setattr(ap, "is_available", lambda: False)

    r = app_client.post(
        "/api/schemas/suggest",
        files={"file": ("doc.pdf", sample_pdf_bytes, "application/pdf")},
        data={"model_tier": "premium"},
    )
    assert r.status_code == 400


def test_suggest_premium_roundtrip(app_client, sample_pdf_bytes, mock_anthropic_provider, mock_image_conversion):
    r = app_client.post(
        "/api/schemas/suggest",
        files={"file": ("doc.pdf", sample_pdf_bytes, "application/pdf")},
        data={"model_tier": "premium"},
    )
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["model_tier"] == "premium"

    resp, body = _wait_job_done(app_client, body["poll_url"])
    assert body["status"] == "done", body
    assert body["model_tier"] == "premium"
    result = body["result"]
    assert result["model_used"].startswith("anthropic/")
    assert result["tokens_consumed"]["images"] > 0
    assert result["estimated_cost_usd"] > 0


def test_suggest_standard_default_unchanged(app_client, sample_pdf_bytes):
    """Garante que o default (sem model_tier) continua standard e usa Foundry."""
    fake_suggestion = {
        "suggested_schema": {"name": "x", "display_name": "X"},
        "confidence": 0.9,
        "reasoning": "",
        "similar_existing_schemas": [],
    }
    with patch("app.schema_suggest.suggest_schema", return_value=fake_suggestion):
        r = app_client.post(
            "/api/schemas/suggest",
            files={"file": ("doc.pdf", sample_pdf_bytes, "application/pdf")},
        )
    assert r.status_code == 202
    body = r.json()
    assert body["model_tier"] == "standard"
