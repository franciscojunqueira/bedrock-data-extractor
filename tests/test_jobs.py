"""Testes unitarios do modulo app.jobs — state, validacao, callback HMAC."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json

import pytest

from app import jobs


# ----------------------------------------------------------------------------
# Validacao de submissao
# ----------------------------------------------------------------------------

def test_validate_rejects_empty_pdf():
    with pytest.raises(jobs.JobError, match="vazio"):
        jobs._validate_submission(b"", "tiss-medico", None, None)


def test_validate_rejects_large_pdf():
    big = b"x" * (jobs.MAX_PDF_BYTES + 1)
    with pytest.raises(jobs.JobError, match="tamanho maximo"):
        jobs._validate_submission(big, "tiss-medico", None, None)


def test_validate_rejects_unknown_schema(sample_pdf_bytes):
    with pytest.raises(jobs.JobError, match="schema"):
        jobs._validate_submission(sample_pdf_bytes, "schema-fantasia", None, None)


def test_validate_rejects_non_allowed_scheme(sample_pdf_bytes, monkeypatch):
    monkeypatch.setattr(jobs, "CALLBACK_ALLOWED_SCHEMES", {"https"})
    with pytest.raises(jobs.JobError, match="scheme"):
        jobs._validate_submission(
            sample_pdf_bytes,
            "tiss-medico",
            "http://example.com/cb",
            "x" * 16,
        )


def test_validate_rejects_short_secret(sample_pdf_bytes):
    with pytest.raises(jobs.JobError, match="minimo"):
        jobs._validate_submission(
            sample_pdf_bytes,
            "tiss-medico",
            "https://example.com/cb",
            "short",
        )


def test_validate_rejects_secret_without_url(sample_pdf_bytes):
    with pytest.raises(jobs.JobError, match="sem callback_url"):
        jobs._validate_submission(
            sample_pdf_bytes,
            "tiss-medico",
            None,
            "x" * 16,
        )


def test_validate_accepts_valid_submission(sample_pdf_bytes):
    # no exception
    jobs._validate_submission(
        sample_pdf_bytes,
        "tiss-medico",
        "https://example.com/cb",
        "x" * 16,
    )


# ----------------------------------------------------------------------------
# Submit + state roundtrip
# ----------------------------------------------------------------------------

async def test_submit_job_persists_state(sample_pdf_bytes, _fake_redis):
    state = await jobs.submit_job(
        file_bytes=sample_pdf_bytes,
        schema_name="tiss-medico",
        azp="client-a",
    )
    assert state.status == jobs.STATUS_QUEUED
    assert state.azp == "client-a"
    assert state.pdf_key.startswith("jobs/")
    assert state.pdf_size == len(sample_pdf_bytes)

    # Let the fire-and-forget worker run to completion
    await asyncio.sleep(0.2)

    reloaded = jobs._load_state(state.job_id)
    assert reloaded is not None
    assert reloaded.status == jobs.STATUS_DONE
    assert reloaded.result is not None
    assert reloaded.result["protocolo"]["numeroGuia"] == "FAKE-12345"


async def test_submit_with_callback_stores_secret_separately(sample_pdf_bytes, _fake_redis, callback_capture):
    state = await jobs.submit_job(
        file_bytes=sample_pdf_bytes,
        schema_name="tiss-medico",
        azp="client-b",
        callback_url="https://example.com/webhook",
        callback_secret="super-duper-secret-123",
    )
    # Secret stored in a separate key
    stored = _fake_redis.get(f"job:{state.job_id}:secret")
    assert stored == "super-duper-secret-123"
    # Secret never leaks into the job hash itself
    hash_data = _fake_redis.hgetall(f"job:{state.job_id}")
    assert "callback_secret" not in hash_data

    await asyncio.sleep(0.3)

    assert len(callback_capture.calls) == 1
    call = callback_capture.calls[0]
    assert call["url"] == "https://example.com/webhook"
    assert call["headers"]["X-Signature"].startswith("sha256=")


# ----------------------------------------------------------------------------
# Authorization via azp
# ----------------------------------------------------------------------------

async def test_get_job_state_isolates_by_azp(sample_pdf_bytes):
    state = await jobs.submit_job(
        file_bytes=sample_pdf_bytes,
        schema_name="tiss-medico",
        azp="client-alpha",
    )
    await asyncio.sleep(0.2)

    # Same azp — works
    retrieved = jobs.get_job_state(state.job_id, "client-alpha")
    assert retrieved.job_id == state.job_id

    # Different azp — forbidden
    with pytest.raises(jobs.JobForbidden):
        jobs.get_job_state(state.job_id, "client-beta")


def test_get_job_state_raises_not_found():
    with pytest.raises(jobs.JobNotFound):
        jobs.get_job_state("j_ghost", "whoever")


# ----------------------------------------------------------------------------
# HMAC signature correctness
# ----------------------------------------------------------------------------

def test_compute_signature_matches_hmac_sha256():
    body = b'{"job_id":"j_abc","status":"done"}'
    secret = "test-secret-1234"
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    sig = jobs.compute_signature(secret, body)
    assert sig == f"sha256={expected}"


def test_build_callback_payload_omits_secrets(sample_pdf_bytes):
    state = jobs.JobState(
        job_id="j_xyz",
        status=jobs.STATUS_DONE,
        progress="done",
        schema="tiss-medico",
        azp="client-x",
        created_at="2026-04-11T00:00:00+00:00",
        updated_at="2026-04-11T00:01:00+00:00",
        pdf_key="jobs/j_xyz.pdf",
        pdf_size=100,
        callback_status=jobs.CALLBACK_PENDING,
        callback_attempts=0,
        result={"foo": "bar"},
        callback_url="https://example.com/cb",
    )
    body = jobs._build_callback_payload(state)
    payload = json.loads(body)
    assert payload["job_id"] == "j_xyz"
    assert payload["status"] == "done"
    assert payload["result"] == {"foo": "bar"}
    assert "callback_secret" not in payload
    assert "azp" not in payload  # isolamento nao vaza pro cliente


# ----------------------------------------------------------------------------
# Callback retries
# ----------------------------------------------------------------------------

async def test_callback_retries_on_failure(sample_pdf_bytes, _fake_redis, callback_capture, monkeypatch):
    # Accelera o backoff: torna o sleep async um no-op
    async def _no_sleep(_):
        return None
    monkeypatch.setattr(jobs.asyncio, "sleep", _no_sleep)

    callback_capture.responses.clear()
    callback_capture.responses.extend([500, 500, 200])

    state = await jobs.submit_job(
        file_bytes=sample_pdf_bytes,
        schema_name="tiss-medico",
        azp="client-retry",
        callback_url="https://example.com/webhook",
        callback_secret="x" * 20,
    )
    await asyncio.sleep(0)  # let tasks run
    # Manual drain: run pending tasks
    pending = [t for t in asyncio.all_tasks() if not t.done()]
    for t in pending:
        try:
            await asyncio.wait_for(t, timeout=2.0)
        except (asyncio.TimeoutError, Exception):
            pass

    assert len(callback_capture.calls) == 3  # 2 failures + 1 success

    reloaded = jobs._load_state(state.job_id)
    assert reloaded.callback_status == jobs.CALLBACK_DELIVERED
    assert reloaded.callback_attempts == 3


async def test_callback_marks_failed_after_max_retries(sample_pdf_bytes, _fake_redis, callback_capture, monkeypatch):
    async def _no_sleep(_):
        return None
    monkeypatch.setattr(jobs.asyncio, "sleep", _no_sleep)

    callback_capture.responses.clear()
    callback_capture.responses.extend([500, 500, 500, 500])

    state = await jobs.submit_job(
        file_bytes=sample_pdf_bytes,
        schema_name="tiss-medico",
        azp="client-fail",
        callback_url="https://example.com/webhook",
        callback_secret="x" * 20,
    )
    pending = [t for t in asyncio.all_tasks() if not t.done()]
    for t in pending:
        try:
            await asyncio.wait_for(t, timeout=2.0)
        except (asyncio.TimeoutError, Exception):
            pass

    reloaded = jobs._load_state(state.job_id)
    assert reloaded.callback_status == jobs.CALLBACK_FAILED
    assert reloaded.callback_attempts == jobs.CALLBACK_MAX_RETRIES


# ----------------------------------------------------------------------------
# Error path: pipeline falha -> status=error, callback ainda dispara
# ----------------------------------------------------------------------------

async def test_pipeline_error_marks_job_error(sample_pdf_bytes, _fake_redis, monkeypatch):
    # Forca o pipeline a lancar
    def _boom(*_a, **_kw):
        raise RuntimeError("simulated pipeline boom")
    monkeypatch.setattr("app.extraction.run_pipeline", _boom)

    state = await jobs.submit_job(
        file_bytes=sample_pdf_bytes,
        schema_name="tiss-medico",
        azp="client-err",
    )
    await asyncio.sleep(0.3)
    reloaded = jobs._load_state(state.job_id)
    assert reloaded.status == jobs.STATUS_ERROR
    assert "boom" in (reloaded.error or "")
    # Result nao deve estar presente
    assert reloaded.result is None
