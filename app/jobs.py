"""Async extraction jobs: state machine, worker and webhook callbacks.

Lifecycle
---------

    queued ── submit_job ──► processing ──► done ──► (callback if any)
                                         └──► error ──► (callback if any)

State is persisted as a Redis HASH at ``job:{job_id}``:

    status            queued | processing | done | error
    progress          ocr | ocr_done | ta4h | llm_running | validating | done
    schema            nome do schema usado
    azp               client_id dono (para autorizacao cross-user)
    created_at        ISO 8601
    updated_at        ISO 8601
    pdf_key           chave do PDF no bucket ODF
    pdf_size          bytes
    result            JSON serializado (quando done)
    error             mensagem (quando error)
    callback_url      URL opcional do cliente
    callback_secret   segredo HMAC opcional (nunca logado)
    callback_status   pending | delivered | failed | skipped
    callback_attempts contador

Concurrency is limited per-worker via an ``asyncio.Semaphore`` set at
startup. Heavy work (OCR + TA4H + LLM) runs inside ``asyncio.to_thread``
so the event loop stays responsive to new submissions and polls.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional
from urllib.parse import urlparse

import httpx

from app import extraction, schema_store, storage

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuracao (env-driven)
# ---------------------------------------------------------------------------
JOB_TTL_SECONDS = int(os.getenv("JOB_TTL_SECONDS", "300"))
PDF_OBJECT_TTL_SECONDS = int(os.getenv("PDF_OBJECT_TTL_SECONDS", "600"))
MAX_CONCURRENT_JOBS_DEFAULT = int(os.getenv("MAX_CONCURRENT_JOBS", "2"))
CALLBACK_TIMEOUT_SECONDS = int(os.getenv("CALLBACK_TIMEOUT_SECONDS", "10"))
CALLBACK_MAX_RETRIES = int(os.getenv("CALLBACK_MAX_RETRIES", "3"))
CALLBACK_ALLOWED_SCHEMES = set(
    s.strip().lower()
    for s in os.getenv("CALLBACK_ALLOWED_SCHEMES", "https").split(",")
    if s.strip()
)

# Semaforo global do worker, inicializado em init_semaphore() no startup.
_semaphore: Optional[asyncio.Semaphore] = None

# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class JobError(Exception):
    """Erros de validacao ao submeter um job (HTTP 400/404)."""


class JobNotFound(Exception):
    """Job nao existe ou expirou."""


class JobForbidden(Exception):
    """Caller nao e dono do job (azp mismatch)."""


# ---------------------------------------------------------------------------
# Status enum-like
# ---------------------------------------------------------------------------
STATUS_QUEUED = "queued"
STATUS_PROCESSING = "processing"
STATUS_DONE = "done"
STATUS_ERROR = "error"

CALLBACK_PENDING = "pending"
CALLBACK_DELIVERED = "delivered"
CALLBACK_FAILED = "failed"
CALLBACK_SKIPPED = "skipped"


# ---------------------------------------------------------------------------
# JobState dataclass — espelha o HASH do Redis
# ---------------------------------------------------------------------------
@dataclass
class JobState:
    job_id: str
    status: str
    progress: str
    schema: str
    azp: str
    created_at: str
    updated_at: str
    pdf_key: str
    pdf_size: int
    callback_status: str
    callback_attempts: int
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    callback_url: Optional[str] = None
    classification_type: Optional[str] = None
    classification_confidence: Optional[float] = None
    classification_method: Optional[str] = None

    def to_api_dict(self) -> Dict[str, Any]:
        """Render for HTTP responses — omits secrets and internal keys."""
        d: Dict[str, Any] = {
            "job_id": self.job_id,
            "status": self.status,
            "progress": self.progress,
            "schema": self.schema,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "pdf_size": self.pdf_size,
        }
        if self.callback_url:
            d["callback"] = {
                "status": self.callback_status,
                "attempts": self.callback_attempts,
            }
        if self.status == STATUS_DONE and self.result is not None:
            d["result"] = self.result
        if self.status == STATUS_ERROR and self.error:
            d["error"] = self.error
        if self.classification_type is not None:
            d["classification"] = {
                "id": self.job_id,
                "detected_type": self.classification_type,
                "confidence": self.classification_confidence,
                "method": self.classification_method,
            }
        return d


# ---------------------------------------------------------------------------
# Redis helpers (sync driver reused from schema_store for a single pool)
# ---------------------------------------------------------------------------
def _redis():
    return schema_store._get_client()  # noqa: SLF001 — intentional reuse


def _job_key(job_id: str) -> str:
    return f"job:{job_id}"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _expires_at_iso() -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=JOB_TTL_SECONDS)).isoformat()


def _gen_job_id() -> str:
    return f"j_{uuid.uuid4().hex[:12]}"


def _save_state(state: JobState) -> None:
    """Persist entire state to Redis HASH. Sets TTL on every write."""
    key = _job_key(state.job_id)
    mapping: Dict[str, str] = {
        "job_id": state.job_id,
        "status": state.status,
        "progress": state.progress,
        "schema": state.schema,
        "azp": state.azp,
        "created_at": state.created_at,
        "updated_at": _now_iso(),
        "pdf_key": state.pdf_key,
        "pdf_size": str(state.pdf_size),
        "callback_status": state.callback_status,
        "callback_attempts": str(state.callback_attempts),
    }
    if state.callback_url:
        mapping["callback_url"] = state.callback_url
    if state.result is not None:
        mapping["result"] = json.dumps(state.result, ensure_ascii=False)
    if state.error:
        mapping["error"] = state.error
    if state.classification_type is not None:
        mapping["classification_type"] = state.classification_type
    if state.classification_confidence is not None:
        mapping["classification_confidence"] = str(state.classification_confidence)
    if state.classification_method is not None:
        mapping["classification_method"] = state.classification_method
    client = _redis()
    client.delete(key)  # clean slate — avoids stale fields on status transitions
    client.hset(key, mapping=mapping)
    client.expire(key, JOB_TTL_SECONDS)


def _save_secret(job_id: str, secret: str) -> None:
    """Secret is stored separately so get_job_state doesn't accidentally leak."""
    _redis().setex(
        f"job:{job_id}:secret",
        JOB_TTL_SECONDS,
        secret,
    )


def _load_secret(job_id: str) -> Optional[str]:
    val = _redis().get(f"job:{job_id}:secret")
    return val if val else None


STATS_HOUR_TTL = 48 * 3600
STATS_DAY_TTL = 90 * 86400
STATS_MONTH_TTL = 730 * 86400


def _increment_stats(state: "JobState") -> None:
    """Bump persistent aggregate counters for the statistics dashboard.

    Three rollup granularities:
    - ``stats:hour:YYYY-MM-DDTHH`` (48h TTL) — hour-level breakdown
    - ``stats:day:YYYY-MM-DD``     (90d TTL) — daily breakdown
    - ``stats:month:YYYY-MM``      (2y TTL)  — monthly breakdown

    Each hash keeps total, per status (done/error), per schema, per azp
    (client_id) and summed PDF bytes.
    """
    try:
        tz_name = os.getenv("TZ", "").strip()
        if tz_name:
            try:
                from zoneinfo import ZoneInfo
                now = datetime.now(ZoneInfo(tz_name))
            except Exception:  # noqa: BLE001
                now = datetime.now(timezone.utc)
        else:
            now = datetime.now(timezone.utc)
        hour = now.strftime("%Y-%m-%dT%H")
        day = now.strftime("%Y-%m-%d")
        month = now.strftime("%Y-%m")

        # Duration in ms — derived from created_at/updated_at when available
        duration_ms = 0.0
        try:
            if state.created_at and state.updated_at:
                dt_c = datetime.fromisoformat(state.created_at)
                dt_u = datetime.fromisoformat(state.updated_at)
                duration_ms = max(0.0, (dt_u - dt_c).total_seconds() * 1000)
        except (ValueError, TypeError):
            duration_ms = 0.0

        client = _redis()
        pipe = client.pipeline()
        for key, ttl in ((f"stats:hour:{hour}", STATS_HOUR_TTL),
                         (f"stats:day:{day}", STATS_DAY_TTL),
                         (f"stats:month:{month}", STATS_MONTH_TTL)):
            pipe.hincrby(key, "total", 1)
            pipe.hincrby(key, f"status:{state.status}", 1)
            if state.schema:
                pipe.hincrby(key, f"schema:{state.schema}", 1)
            if state.azp:
                pipe.hincrby(key, f"azp:{state.azp}", 1)
            pipe.hincrbyfloat(key, "sum_pdf_bytes", float(state.pdf_size or 0))
            pipe.hincrbyfloat(key, "sum_duration_ms", duration_ms)
            if state.azp and duration_ms > 0:
                pipe.hincrbyfloat(key, f"latency_sum:{state.azp}", duration_ms)
                pipe.hincrby(key, f"latency_count:{state.azp}", 1)
            pipe.expire(key, ttl)
        pipe.execute()
    except Exception as e:  # noqa: BLE001
        log.warning("failed to increment stats counters: %s", e)


def _load_state(job_id: str) -> Optional[JobState]:
    client = _redis()
    key = _job_key(job_id)
    data = client.hgetall(key)
    if not data:
        return None
    result = None
    if "result" in data and data["result"]:
        try:
            result = json.loads(data["result"])
        except json.JSONDecodeError:
            result = None
    # Classification confidence stored as string in Redis
    cls_conf_raw = data.get("classification_confidence")
    cls_confidence = float(cls_conf_raw) if cls_conf_raw else None

    return JobState(
        job_id=data["job_id"],
        status=data.get("status", STATUS_QUEUED),
        progress=data.get("progress", ""),
        schema=data.get("schema", ""),
        azp=data.get("azp", ""),
        created_at=data.get("created_at", ""),
        updated_at=data.get("updated_at", ""),
        pdf_key=data.get("pdf_key", ""),
        pdf_size=int(data.get("pdf_size", "0") or "0"),
        callback_status=data.get("callback_status", CALLBACK_SKIPPED),
        callback_attempts=int(data.get("callback_attempts", "0") or "0"),
        result=result,
        error=data.get("error") or None,
        callback_url=data.get("callback_url") or None,
        classification_type=data.get("classification_type") or None,
        classification_confidence=cls_confidence,
        classification_method=data.get("classification_method") or None,
    )


# ---------------------------------------------------------------------------
# Validacao de submissao
# ---------------------------------------------------------------------------
MAX_PDF_BYTES = int(os.getenv("MAX_PDF_BYTES", str(20 * 1024 * 1024)))  # 20 MB default
MIN_SECRET_LEN = 16


def _validate_submission(
    file_bytes: bytes,
    schema_name: str,
    callback_url: Optional[str],
    callback_secret: Optional[str],
) -> None:
    if not file_bytes:
        raise JobError("arquivo vazio")
    if len(file_bytes) > MAX_PDF_BYTES:
        raise JobError(f"arquivo excede o tamanho maximo ({MAX_PDF_BYTES} bytes)")
    if schema_name == "auto":
        # Classificacao dinamica — validar que existe ao menos 1 schema
        connected, count = schema_store.redis_healthy()
        if not connected or count == 0:
            raise JobError("nenhum schema disponivel para classificacao automatica")
    elif schema_store.get_schema(schema_name) is None:
        raise JobError(f"schema '{schema_name}' nao existe")
    if callback_url:
        parsed = urlparse(callback_url)
        if parsed.scheme.lower() not in CALLBACK_ALLOWED_SCHEMES:
            raise JobError(
                f"callback_url scheme '{parsed.scheme}' nao permitido; "
                f"use um de: {sorted(CALLBACK_ALLOWED_SCHEMES)}"
            )
        if not parsed.netloc:
            raise JobError("callback_url invalida: sem host")
        if not callback_secret or len(callback_secret) < MIN_SECRET_LEN:
            raise JobError(
                f"callback_secret obrigatorio quando callback_url e fornecido "
                f"(minimo {MIN_SECRET_LEN} caracteres)"
            )
    elif callback_secret:
        raise JobError("callback_secret fornecido sem callback_url")


# ---------------------------------------------------------------------------
# Submit + state update
# ---------------------------------------------------------------------------
async def submit_job(
    file_bytes: bytes,
    schema_name: str,
    azp: str,
    filename: str = "document.pdf",
    callback_url: Optional[str] = None,
    callback_secret: Optional[str] = None,
) -> JobState:
    """Validate, upload file to object storage, persist state, schedule worker."""
    _validate_submission(file_bytes, schema_name, callback_url, callback_secret)

    job_id = _gen_job_id()

    pdf_key = await asyncio.to_thread(storage.upload_file, job_id, file_bytes, filename)

    state = JobState(
        job_id=job_id,
        status=STATUS_QUEUED,
        progress="",
        schema=schema_name,
        azp=azp,
        created_at=_now_iso(),
        updated_at=_now_iso(),
        pdf_key=pdf_key,
        pdf_size=len(file_bytes),
        callback_status=CALLBACK_PENDING if callback_url else CALLBACK_SKIPPED,
        callback_attempts=0,
        callback_url=callback_url,
    )
    await asyncio.to_thread(_save_state, state)
    if callback_secret:
        await asyncio.to_thread(_save_secret, job_id, callback_secret)

    # Launch worker task without awaiting (fire-and-forget)
    asyncio.create_task(_run_job(job_id))

    log.info("job submitted id=%s azp=%s schema=%s size=%d", job_id, azp, schema_name, len(file_bytes))
    return state


def get_job_state(job_id: str, azp: str) -> JobState:
    """Fetch a job, enforcing ownership by ``azp``. Raises JobNotFound/JobForbidden."""
    state = _load_state(job_id)
    if state is None:
        raise JobNotFound(job_id)
    if state.azp != azp:
        raise JobForbidden(job_id)
    return state


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------
def init_semaphore(max_concurrent: Optional[int] = None) -> None:
    """Called from FastAPI startup hook to bind the semaphore to the loop."""
    global _semaphore
    n = max_concurrent if max_concurrent is not None else MAX_CONCURRENT_JOBS_DEFAULT
    _semaphore = asyncio.Semaphore(n)
    log.info("job semaphore initialized max_concurrent=%d", n)


def _get_semaphore() -> asyncio.Semaphore:
    global _semaphore
    if _semaphore is None:
        # Permitir testes sem chamada explicita de init.
        _semaphore = asyncio.Semaphore(MAX_CONCURRENT_JOBS_DEFAULT)
    return _semaphore


async def _run_job(job_id: str) -> None:
    """Drive a single job through processing -> done/error -> callback."""
    sem = _get_semaphore()
    async with sem:
        state = await asyncio.to_thread(_load_state, job_id)
        if state is None:
            log.warning("job %s vanished before worker picked it up", job_id)
            return
        try:
            # Status -> processing
            state.status = STATUS_PROCESSING
            state.progress = "starting"
            await asyncio.to_thread(_save_state, state)

            # Download PDF
            pdf_bytes = await asyncio.to_thread(storage.download_pdf, state.pdf_key)

            # Pipeline in a thread with a progress callback that writes Redis
            def _progress(stage: str) -> None:
                # This executes inside the worker thread — use sync Redis directly
                try:
                    _redis().hset(_job_key(job_id), mapping={
                        "progress": stage,
                        "updated_at": _now_iso(),
                    })
                except Exception:  # noqa: BLE001
                    pass  # progress is best-effort

            pipeline_result = await asyncio.to_thread(
                extraction.run_pipeline,
                pdf_bytes,
                state.schema,
                _progress,
            )

            # Reload state in case progress callbacks changed the hash
            refreshed = await asyncio.to_thread(_load_state, job_id)
            if refreshed is not None:
                state = refreshed
            state.status = STATUS_DONE
            state.progress = "done"
            state.result = pipeline_result.data
            state.schema = pipeline_result.schema_used
            if pipeline_result.classification is not None:
                state.classification_type = pipeline_result.classification.document_type
                state.classification_confidence = pipeline_result.classification.confidence
                state.classification_method = pipeline_result.classification.method
            await asyncio.to_thread(_save_state, state)
            await asyncio.to_thread(_increment_stats, state)
            if pipeline_result.classification is not None:
                try:
                    from app import feedback_store
                    await asyncio.to_thread(
                        feedback_store.register_classification,
                        job_id=job_id,
                        document_type=pipeline_result.classification.document_type,
                        confidence=pipeline_result.classification.confidence,
                        method=pipeline_result.classification.method,
                        schema_name=pipeline_result.classification.schema_name,
                    )
                except Exception:  # noqa: BLE001
                    pass  # best-effort — nao bloqueia o job
            log.info("job %s done schema=%s", job_id, state.schema)

        except Exception as e:  # noqa: BLE001
            log.exception("job %s failed: %s", job_id, e)
            state.status = STATUS_ERROR
            state.error = str(e)
            await asyncio.to_thread(_save_state, state)
            await asyncio.to_thread(_increment_stats, state)

        finally:
            # Deliver callback (best-effort) AFTER final state is persisted
            if state.callback_url:
                await _deliver_callback(state.job_id)
            # Clean up blob — whether done or errored, we don't need the PDF anymore
            try:
                await asyncio.to_thread(storage.delete_pdf, state.pdf_key)
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------------------
# Callback delivery (HMAC-SHA256)
# ---------------------------------------------------------------------------
def _build_callback_payload(state: JobState) -> bytes:
    payload = {
        "job_id": state.job_id,
        "status": state.status,
        "schema": state.schema,
        "completed_at": state.updated_at,
    }
    if state.status == STATUS_DONE:
        payload["result"] = state.result
    elif state.status == STATUS_ERROR:
        payload["error"] = state.error
    if state.classification_type is not None:
        payload["classification"] = {
            "detected_type": state.classification_type,
            "confidence": state.classification_confidence,
            "method": state.classification_method,
        }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def compute_signature(secret: str, body: bytes) -> str:
    """HMAC-SHA256 hex of body. Exposed for clients and tests."""
    mac = hmac.new(secret.encode("utf-8"), body, hashlib.sha256)
    return f"sha256={mac.hexdigest()}"


async def _deliver_callback(job_id: str) -> None:
    state = await asyncio.to_thread(_load_state, job_id)
    if state is None or not state.callback_url:
        return
    secret = await asyncio.to_thread(_load_secret, job_id)
    if not secret:
        log.warning("callback for %s has no stored secret; marking failed", job_id)
        state.callback_status = CALLBACK_FAILED
        await asyncio.to_thread(_save_state, state)
        return

    body = _build_callback_payload(state)
    signature = compute_signature(secret, body)
    headers = {
        "Content-Type": "application/json",
        "X-Signature": signature,
        "X-Job-Id": state.job_id,
        "User-Agent": "pdf-extractor-webhook/1.0",
    }

    for attempt in range(CALLBACK_MAX_RETRIES):
        state.callback_attempts = attempt + 1
        await asyncio.to_thread(_save_state, state)
        try:
            async with httpx.AsyncClient(timeout=CALLBACK_TIMEOUT_SECONDS) as client:
                resp = await client.post(state.callback_url, content=body, headers=headers)
            if 200 <= resp.status_code < 300:
                state.callback_status = CALLBACK_DELIVERED
                await asyncio.to_thread(_save_state, state)
                log.info("callback delivered job=%s attempt=%d status=%d", job_id, attempt + 1, resp.status_code)
                # Purge the secret after successful delivery — no longer needed
                try:
                    await asyncio.to_thread(lambda: _redis().delete(f"job:{job_id}:secret"))
                except Exception:  # noqa: BLE001
                    pass
                return
            log.warning("callback %s attempt %d returned %d", job_id, attempt + 1, resp.status_code)
        except (httpx.HTTPError, Exception) as e:  # noqa: BLE001
            log.warning("callback %s attempt %d error: %s", job_id, attempt + 1, e)
        # Exponential backoff: 1s, 2s, 4s
        if attempt < CALLBACK_MAX_RETRIES - 1:
            await asyncio.sleep(2 ** attempt)

    state.callback_status = CALLBACK_FAILED
    await asyncio.to_thread(_save_state, state)
    log.warning("callback %s exhausted retries", job_id)


# ---------------------------------------------------------------------------
# Test hooks
# ---------------------------------------------------------------------------
def _reset_for_tests() -> None:
    """Reset module-level state between tests."""
    global _semaphore
    _semaphore = None
