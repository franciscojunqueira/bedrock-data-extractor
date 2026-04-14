"""Testes do fluxo async /api/schemas/suggest."""
from __future__ import annotations

from unittest.mock import patch


def test_suggest_submit_returns_202_with_suggestion_id(app_client, sample_pdf_bytes):
    # Mock do suggest_schema LLM pra nao chamar Azure Foundry real
    fake_suggestion = {
        "suggested_schema": {
            "name": "test-schema",
            "display_name": "Test",
            "description": "",
            "json_schema": {},
            "prompt_template": "x",
            "classification_hints": [],
        },
        "confidence": 0.9,
        "reasoning": "test",
        "similar_existing_schemas": [],
    }
    with patch("app.schema_suggest.suggest_schema", return_value=fake_suggestion):
        r = app_client.post(
            "/api/schemas/suggest",
            files={"file": ("doc.pdf", sample_pdf_bytes, "application/pdf")},
        )
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["suggestion_id"].startswith("s_")
    assert body["status"] == "queued"
    assert "/api/schemas/suggest/jobs/" in body["poll_url"]
    assert "Location" in r.headers
    assert "Retry-After" in r.headers


def test_suggest_empty_file_rejected(app_client):
    r = app_client.post(
        "/api/schemas/suggest",
        files={"file": ("empty.pdf", b"", "application/pdf")},
    )
    assert r.status_code == 400


def test_suggest_poll_404_when_missing(app_client):
    r = app_client.get("/api/schemas/suggest/jobs/s_nao_existe")
    assert r.status_code == 404


def test_suggest_full_roundtrip_polling(app_client, sample_pdf_bytes):
    """Submete + faz polling ate done."""
    import time

    fake_suggestion = {
        "suggested_schema": {"name": "rt", "display_name": "Round Trip"},
        "confidence": 0.9,
    }
    with patch("app.schema_suggest.suggest_schema", return_value=fake_suggestion):
        r = app_client.post(
            "/api/schemas/suggest",
            files={"file": ("doc.pdf", sample_pdf_bytes, "application/pdf")},
        )
        assert r.status_code == 202
        sid = r.json()["suggestion_id"]

        # Polling (o worker roda em background via asyncio.create_task)
        done = False
        for _ in range(20):
            r = app_client.get(f"/api/schemas/suggest/jobs/{sid}")
            assert r.status_code == 200
            if r.json()["status"] == "done":
                done = True
                break
            time.sleep(0.2)

        assert done, f"Job nao completou em tempo: {r.json()}"
        assert r.json()["result"]["suggested_schema"]["name"] == "rt"
