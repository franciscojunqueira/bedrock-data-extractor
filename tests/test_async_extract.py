"""Testes dos endpoints HTTP assincronos de extracao."""
from __future__ import annotations

import asyncio
import time

import pytest


def _submit(app_client, sample_pdf_bytes, **form_extras):
    return app_client.post(
        "/api/extract/async",
        files={"file": ("doc.pdf", sample_pdf_bytes, "application/pdf")},
        data={"schema": "tiss-medico", **form_extras},
    )


def test_submit_returns_202_with_job_id(app_client, sample_pdf_bytes):
    r = _submit(app_client, sample_pdf_bytes)
    assert r.status_code == 202
    body = r.json()
    assert body["status"] == "queued"
    assert body["job_id"].startswith("j_")
    assert body["poll_url"] == f"/api/extract/jobs/{body['job_id']}"
    assert "expires_at" in body
    assert r.headers["Location"] == body["poll_url"]
    assert r.headers["Retry-After"] == "5"


def test_submit_rejects_non_pdf(app_client):
    r = app_client.post(
        "/api/extract/async",
        files={"file": ("doc.txt", b"hello", "text/plain")},
        data={"schema": "tiss-medico"},
    )
    assert r.status_code == 400


def test_submit_rejects_unknown_schema(app_client, sample_pdf_bytes):
    r = _submit(app_client, sample_pdf_bytes, schema="nao-existe")
    assert r.status_code == 400
    assert "schema" in r.json()["detail"].lower()


def test_submit_rejects_callback_without_secret(app_client, sample_pdf_bytes):
    r = _submit(
        app_client,
        sample_pdf_bytes,
        callback_url="https://example.com/cb",
    )
    assert r.status_code == 400


def test_submit_rejects_short_secret(app_client, sample_pdf_bytes):
    r = _submit(
        app_client,
        sample_pdf_bytes,
        callback_url="https://example.com/cb",
        callback_secret="short",
    )
    assert r.status_code == 400


def test_submit_accepts_http_callback_in_dev(app_client, sample_pdf_bytes):
    r = _submit(
        app_client,
        sample_pdf_bytes,
        callback_url="http://internal.svc/cb",
        callback_secret="x" * 20,
    )
    # conftest sets CALLBACK_ALLOWED_SCHEMES=http,https
    assert r.status_code == 202


def test_get_job_eventually_reaches_done(app_client, sample_pdf_bytes):
    submitted = _submit(app_client, sample_pdf_bytes).json()
    job_id = submitted["job_id"]

    # Poll a few times until done (test fake provider completes in ~0)
    for _ in range(20):
        r = app_client.get(f"/api/extract/jobs/{job_id}")
        assert r.status_code == 200
        body = r.json()
        if body["status"] == "done":
            break
        time.sleep(0.05)
    else:
        pytest.fail("job never reached done state")

    assert body["result"]["protocolo"]["numeroGuia"] == "FAKE-12345"
    # When done, no Retry-After
    assert "retry-after" not in {k.lower() for k in r.headers.keys()}


def test_get_job_404_when_missing(app_client):
    r = app_client.get("/api/extract/jobs/j_ghost_1234")
    assert r.status_code == 404


def test_api_dict_omits_azp(app_client, sample_pdf_bytes):
    """Poll response must NOT leak azp of the submitter."""
    submitted = _submit(app_client, sample_pdf_bytes).json()
    job_id = submitted["job_id"]
    # wait for done
    for _ in range(20):
        body = app_client.get(f"/api/extract/jobs/{job_id}").json()
        if body["status"] == "done":
            break
        time.sleep(0.05)
    assert "azp" not in body
    assert "callback_secret" not in body
