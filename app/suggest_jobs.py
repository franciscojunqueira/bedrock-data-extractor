"""Async schema-suggestion jobs: OCR + LLM meta-analise em background.

Motivacao
---------
O endpoint ``/api/schemas/suggest`` executa OCR (Document Intelligence)
seguido de LLM meta-analise — cadeia que pode levar 30-60s em PDFs
reais. O Route HAProxy do APIcast corta a conexao em 30s (default
gerenciado pelo Zync, fora do nosso controle), resultando em 504
mesmo quando o backend conclui com sucesso.

Refatoramos o endpoint para o mesmo pattern async de
``/api/extract/async``:

- ``POST /api/schemas/suggest`` retorna ``HTTP 202`` imediato com um
  ``suggestion_id`` e ``poll_url``.
- ``GET /api/schemas/suggest/jobs/{id}`` retorna o estado (queued |
  processing | done | error) e o resultado quando pronto.
- Storage do PDF e estado reusam o bucket ODF e Redis do modulo
  ``app.jobs`` — mas com prefixo dedicado (``suggest:*``) para evitar
  colisao e simplificar TTL/limpeza.

Escopo deliberadamente menor que ``app.jobs``: sem callbacks HMAC, sem
telemetria de stats agregado — operacao e admin/humana de baixa
frequencia.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from app import schema_store, storage
from app.jobs import MAX_PDF_BYTES, _get_semaphore

log = logging.getLogger(__name__)

# TTL alinhado com app.jobs (mesmo valor default 5min, override independente)
SUGGEST_JOB_TTL_SECONDS = int(
    os.getenv("SUGGEST_JOB_TTL_SECONDS", os.getenv("JOB_TTL_SECONDS", "300"))
)

STATUS_QUEUED = "queued"
STATUS_PROCESSING = "processing"
STATUS_DONE = "done"
STATUS_ERROR = "error"


class SuggestJobError(Exception):
    """Erro de validacao ao submeter um job de suggest (HTTP 400)."""


class SuggestJobNotFound(Exception):
    """Job de suggest nao existe ou expirou (HTTP 404)."""


class SuggestJobForbidden(Exception):
    """Caller nao e dono do job (azp mismatch) (HTTP 403)."""


@dataclass
class SuggestJobState:
    job_id: str
    status: str
    progress: str
    azp: str
    created_at: str
    updated_at: str
    pdf_key: str
    pdf_size: int
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None

    def to_api_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "suggestion_id": self.job_id,
            "status": self.status,
            "progress": self.progress,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "pdf_size": self.pdf_size,
        }
        if self.status == STATUS_DONE and self.result is not None:
            d["result"] = self.result
        if self.status == STATUS_ERROR and self.error:
            d["error"] = self.error
        return d


def _redis():
    return schema_store._get_client()  # noqa: SLF001


def _key(job_id: str) -> str:
    return f"suggest:{job_id}"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _expires_at_iso() -> str:
    return (
        datetime.now(timezone.utc) + timedelta(seconds=SUGGEST_JOB_TTL_SECONDS)
    ).isoformat()


def _gen_id() -> str:
    return f"s_{uuid.uuid4().hex[:12]}"


def _save_state(state: SuggestJobState) -> None:
    key = _key(state.job_id)
    mapping: Dict[str, str] = {
        "job_id": state.job_id,
        "status": state.status,
        "progress": state.progress,
        "azp": state.azp,
        "created_at": state.created_at,
        "updated_at": _now_iso(),
        "pdf_key": state.pdf_key,
        "pdf_size": str(state.pdf_size),
    }
    if state.result is not None:
        mapping["result"] = json.dumps(state.result, ensure_ascii=False)
    if state.error:
        mapping["error"] = state.error
    client = _redis()
    client.delete(key)
    client.hset(key, mapping=mapping)
    client.expire(key, SUGGEST_JOB_TTL_SECONDS)


def _load_state(job_id: str) -> Optional[SuggestJobState]:
    data = _redis().hgetall(_key(job_id))
    if not data:
        return None
    result = None
    if "result" in data and data["result"]:
        try:
            result = json.loads(data["result"])
        except json.JSONDecodeError:
            result = None
    return SuggestJobState(
        job_id=data["job_id"],
        status=data.get("status", STATUS_QUEUED),
        progress=data.get("progress", ""),
        azp=data.get("azp", ""),
        created_at=data.get("created_at", ""),
        updated_at=data.get("updated_at", ""),
        pdf_key=data.get("pdf_key", ""),
        pdf_size=int(data.get("pdf_size", "0") or "0"),
        result=result,
        error=data.get("error") or None,
    )


def _validate(file_bytes: bytes) -> None:
    if not file_bytes:
        raise SuggestJobError("arquivo vazio")
    if len(file_bytes) > MAX_PDF_BYTES:
        raise SuggestJobError(
            f"arquivo excede o tamanho maximo ({MAX_PDF_BYTES} bytes)"
        )


async def submit_suggest_job(
    file_bytes: bytes,
    azp: str,
    filename: str = "document.pdf",
) -> SuggestJobState:
    """Valida, faz upload para ODF, persiste estado, agenda worker."""
    _validate(file_bytes)

    job_id = _gen_id()
    pdf_key = await asyncio.to_thread(
        storage.upload_file, job_id, file_bytes, filename
    )

    state = SuggestJobState(
        job_id=job_id,
        status=STATUS_QUEUED,
        progress="",
        azp=azp,
        created_at=_now_iso(),
        updated_at=_now_iso(),
        pdf_key=pdf_key,
        pdf_size=len(file_bytes),
    )
    await asyncio.to_thread(_save_state, state)

    asyncio.create_task(_run_job(job_id))

    log.info(
        "suggest job submitted id=%s azp=%s size=%d", job_id, azp, len(file_bytes)
    )
    return state


def get_suggest_job_state(job_id: str, azp: str) -> SuggestJobState:
    state = _load_state(job_id)
    if state is None:
        raise SuggestJobNotFound(job_id)
    if state.azp != azp:
        raise SuggestJobForbidden(job_id)
    return state


def _update_progress(job_id: str, stage: str) -> None:
    """Best-effort progress update (chamado do worker thread)."""
    try:
        _redis().hset(
            _key(job_id),
            mapping={"progress": stage, "updated_at": _now_iso()},
        )
    except Exception:  # noqa: BLE001
        pass


async def _run_job(job_id: str) -> None:
    sem = _get_semaphore()
    async with sem:
        state = await asyncio.to_thread(_load_state, job_id)
        if state is None:
            log.warning("suggest job %s vanished before worker picked up", job_id)
            return
        try:
            state.status = STATUS_PROCESSING
            state.progress = "starting"
            await asyncio.to_thread(_save_state, state)

            pdf_bytes = await asyncio.to_thread(storage.download_pdf, state.pdf_key)

            _update_progress(job_id, "ocr")
            from app.providers import get_provider
            provider = get_provider()
            try:
                extraction = await asyncio.to_thread(
                    provider.extract_text, pdf_bytes
                )
            except ValueError as ve:
                raise ValueError(str(ve))

            if not extraction.text or len(extraction.text.strip()) < 10:
                raise ValueError("Nao foi possivel extrair texto do documento")

            _update_progress(job_id, "llm_suggesting")
            from app.schema_suggest import suggest_schema
            schemas = await asyncio.to_thread(schema_store.list_schemas)
            existing = [
                {
                    "name": s.name,
                    "description": s.description,
                    "hints": s.classification_hints,
                }
                for s in schemas
            ]
            suggestion = await asyncio.to_thread(
                suggest_schema,
                extraction.text,
                getattr(provider, "llm_client", None),
                getattr(provider, "models", []),
                existing,
            )

            refreshed = await asyncio.to_thread(_load_state, job_id)
            if refreshed is not None:
                state = refreshed
            state.status = STATUS_DONE
            state.progress = "done"
            state.result = suggestion
            await asyncio.to_thread(_save_state, state)
            log.info("suggest job %s done", job_id)

        except ValueError as ve:
            log.info("suggest job %s invalid input: %s", job_id, ve)
            state.status = STATUS_ERROR
            state.progress = "error"
            state.error = str(ve)
            await asyncio.to_thread(_save_state, state)
        except Exception as e:  # noqa: BLE001
            log.exception("suggest job %s failed: %s", job_id, e)
            state.status = STATUS_ERROR
            state.progress = "error"
            state.error = str(e)[:200]
            await asyncio.to_thread(_save_state, state)
        finally:
            try:
                await asyncio.to_thread(storage.delete_pdf, state.pdf_key)
            except Exception:  # noqa: BLE001
                pass
