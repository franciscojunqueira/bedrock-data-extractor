"""Nao-regressao do endpoint sync legacy POST /api/extract.

Garante que a refatoracao para usar `extraction.run_pipeline` nao quebrou
o endpoint antigo. O fake provider e o mesmo usado pelos testes async.
"""
from __future__ import annotations


def test_sync_extract_returns_200_with_fake_provider(app_client, sample_pdf_bytes):
    r = app_client.post(
        "/api/extract",
        files={"file": ("doc.pdf", sample_pdf_bytes, "application/pdf")},
        data={"schema": "tiss-medico"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    assert body["schema"] == "tiss-medico"
    assert body["data"]["protocolo"]["numeroGuia"] == "FAKE-12345"


def test_sync_extract_rejects_non_pdf(app_client):
    r = app_client.post(
        "/api/extract",
        files={"file": ("doc.txt", b"hello world", "text/plain")},
        data={"schema": "tiss-medico"},
    )
    assert r.status_code == 400


def test_health_reports_bucket_status(app_client):
    r = app_client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["bucket"] == "ready"
    assert body["redis"] == "connected"
