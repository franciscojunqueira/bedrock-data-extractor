"""Testes do endpoint POST /api/classify e schema=auto em /api/extract.

Cobre:
- POST /api/classify retorna classificacao sem extracao
- POST /api/extract com schema=auto retorna classificacao + dados
- POST /api/extract com schema explicito nao retorna classificacao
- Rejeicao de formatos invalidos
"""
from __future__ import annotations

from unittest.mock import patch

from app.classifier import ClassificationResult


# ---------------------------------------------------------------------------
# POST /api/classify
# ---------------------------------------------------------------------------

class TestClassifyEndpoint:
    def test_classify_returns_200_with_recommendation(self, app_client, sample_pdf_bytes):
        fake_result = ClassificationResult(
            schema_name="tiss-medico",
            confidence=0.92,
            document_type="Guia TISS SP/SADT",
            method="keyword",
            candidates=[{"schema_name": "tiss-medico", "confidence": 0.92, "reason": "keyword"}],
        )
        with patch("app.extraction.classify_only", return_value=fake_result):
            r = app_client.post(
                "/api/classify",
                files={"file": ("doc.pdf", sample_pdf_bytes, "application/pdf")},
            )
        assert r.status_code == 200
        body = r.json()
        assert body["recommended_schema"] == "tiss-medico"
        assert body["confidence"] == 0.92
        assert body["document_type"] == "Guia TISS SP/SADT"
        assert body["method"] == "keyword"
        assert "candidates" in body

    def test_classify_rejects_invalid_format(self, app_client):
        r = app_client.post(
            "/api/classify",
            files={"file": ("doc.txt", b"hello", "text/plain")},
        )
        assert r.status_code == 400

    def test_classify_handles_empty_file(self, app_client):
        fake_classify = patch(
            "app.extraction.classify_only",
            side_effect=ValueError("Arquivo vazio"),
        )
        with fake_classify:
            r = app_client.post(
                "/api/classify",
                files={"file": ("doc.pdf", b"", "application/pdf")},
            )
        assert r.status_code == 400


# ---------------------------------------------------------------------------
# POST /api/extract with schema=auto
# ---------------------------------------------------------------------------

class TestExtractWithAutoSchema:
    def test_extract_auto_returns_classification_in_response(self, app_client, sample_pdf_bytes):
        """schema=auto deve retornar classification no response."""
        from app.extraction import PipelineResult

        fake_classification = ClassificationResult(
            schema_name="tiss-medico",
            confidence=0.95,
            document_type="Guia TISS",
            method="keyword",
            candidates=[{"schema_name": "tiss-medico", "confidence": 0.95, "reason": "test"}],
        )
        fake_result = PipelineResult(
            data={"protocolo": {"numeroGuia": "123"}},
            schema_used="tiss-medico",
            classification=fake_classification,
        )
        with patch("app.extraction.run_pipeline", return_value=fake_result):
            r = app_client.post(
                "/api/extract",
                files={"file": ("doc.pdf", sample_pdf_bytes, "application/pdf")},
                data={"schema": "auto"},
            )
        assert r.status_code == 200
        body = r.json()
        assert body["success"] is True
        assert body["schema"] == "tiss-medico"
        assert "classification" in body
        assert body["classification"]["detected_type"] == "Guia TISS"
        assert body["classification"]["confidence"] == 0.95

    def test_extract_explicit_schema_no_classification(self, app_client, sample_pdf_bytes):
        """schema explicito nao deve retornar classification."""
        r = app_client.post(
            "/api/extract",
            files={"file": ("doc.pdf", sample_pdf_bytes, "application/pdf")},
            data={"schema": "tiss-medico"},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["success"] is True
        assert "classification" not in body


# ---------------------------------------------------------------------------
# Schema CRUD — classification_hints
# ---------------------------------------------------------------------------

class TestSchemaCRUDHints:
    def test_list_schemas_includes_hints(self, app_client):
        r = app_client.get("/api/schemas")
        assert r.status_code == 200
        schemas = r.json()
        assert len(schemas) > 0
        # Seed schema tiss-medico deve ter hints
        tiss = next(s for s in schemas if s["name"] == "tiss-medico")
        assert "classification_hints" in tiss
        assert "GUIA TISS" in tiss["classification_hints"]

    def test_get_schema_includes_hints(self, app_client):
        r = app_client.get("/api/schemas/tiss-medico")
        assert r.status_code == 200
        body = r.json()
        assert "classification_hints" in body
        assert isinstance(body["classification_hints"], list)

    def test_create_schema_with_hints(self, app_client):
        r = app_client.post(
            "/api/schemas",
            json={
                "name": "test-hints",
                "display_name": "Test Hints",
                "description": "Schema com hints",
                "prompt_template": "Extraia: {DOCUMENT_TEXT} {JSON_SCHEMA}",
                "json_schema": {"campo": ""},
                "classification_hints": ["KEYWORD1", "KEYWORD2"],
            },
        )
        assert r.status_code == 201

        # Verificar que os hints foram salvos
        r2 = app_client.get("/api/schemas/test-hints")
        assert r2.status_code == 200
        assert r2.json()["classification_hints"] == ["KEYWORD1", "KEYWORD2"]

    def test_update_schema_hints(self, app_client):
        r = app_client.request(
            "PUT",
            "/api/schemas/tiss-medico",
            json={"classification_hints": ["HINT_A", "HINT_B"]},
        )
        assert r.status_code == 200

        r2 = app_client.get("/api/schemas/tiss-medico")
        assert r2.json()["classification_hints"] == ["HINT_A", "HINT_B"]
