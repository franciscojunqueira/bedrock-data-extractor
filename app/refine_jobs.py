"""Async schema-refine jobs — delta de schema existente com novos exemplares.

Endpoint: ``POST /api/schemas/{name}/refine``.

Recebe N arquivos novos + ``name`` (schema existente no Redis) e executa:

1. Carrega o schema atual do Redis (``schema_store.get_schema``)
2. Converte os arquivos para PNGs
3. Chama ``AnthropicProvider.refine_schema(current, new_images)`` — o Opus
   devolve um ``diff`` + ``revised_schema``
4. Retorna o resultado para revisão humana (nunca aplica automaticamente)

Padrão idêntico aos outros jobs premium (Redis ``refine:*``, TTL curto, isolamento
por ``azp``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from app import schema_store, storage
from app.jobs import _get_semaphore

log = logging.getLogger(__name__)

REFINE_JOB_TTL_SECONDS = int(os.getenv("REFINE_JOB_TTL_SECONDS", "600"))
MAX_FILES_PER_REFINE = int(os.getenv("MAX_FILES_PER_REFINE", "20"))
MAX_PAGES_PER_FILE = int(os.getenv("MAX_PAGES_PER_REFINE_FILE", "3"))

STATUS_QUEUED = "queued"
STATUS_PROCESSING = "processing"
STATUS_DONE = "done"
STATUS_ERROR = "error"


class RefineJobError(Exception):
    pass


class RefineJobNotFound(Exception):
    pass


class RefineJobForbidden(Exception):
    pass


@dataclass
class RefineJobState:
    job_id: str
    status: str
    progress: str
    azp: str
    created_at: str
    updated_at: str
    schema_name: str
    model_tier: str
    file_keys: List[str] = field(default_factory=list)
    total_bytes: int = 0
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None

    def to_api_dict(self) -> Dict[str, Any]:
        d = {
            "job_id": self.job_id,
            "status": self.status,
            "progress": self.progress,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "schema_name": self.schema_name,
            "model_tier": self.model_tier,
            "file_count": len(self.file_keys),
            "total_bytes": self.total_bytes,
        }
        if self.status == STATUS_DONE and self.result is not None:
            d["result"] = self.result
        if self.status == STATUS_ERROR and self.error:
            d["error"] = self.error
        return d


def _redis():
    return schema_store._get_client()  # noqa: SLF001


def _key(job_id: str) -> str:
    return f"refine:{job_id}"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _expires_at_iso() -> str:
    return (
        datetime.now(timezone.utc) + timedelta(seconds=REFINE_JOB_TTL_SECONDS)
    ).isoformat()


def _gen_id() -> str:
    return f"r_{uuid.uuid4().hex[:12]}"


def _save_state(state: RefineJobState) -> None:
    key = _key(state.job_id)
    mapping = {
        "job_id": state.job_id,
        "status": state.status,
        "progress": state.progress,
        "azp": state.azp,
        "created_at": state.created_at,
        "updated_at": _now_iso(),
        "schema_name": state.schema_name,
        "model_tier": state.model_tier,
        "file_keys": json.dumps(state.file_keys),
        "total_bytes": str(state.total_bytes),
    }
    if state.result is not None:
        mapping["result"] = json.dumps(state.result, ensure_ascii=False)
    if state.error:
        mapping["error"] = state.error
    client = _redis()
    client.delete(key)
    client.hset(key, mapping=mapping)
    client.expire(key, REFINE_JOB_TTL_SECONDS)


def _load_state(job_id: str) -> Optional[RefineJobState]:
    data = _redis().hgetall(_key(job_id))
    if not data:
        return None
    result = None
    if data.get("result"):
        try:
            result = json.loads(data["result"])
        except json.JSONDecodeError:
            result = None
    try:
        file_keys = json.loads(data.get("file_keys", "[]"))
    except json.JSONDecodeError:
        file_keys = []
    return RefineJobState(
        job_id=data["job_id"],
        status=data.get("status", STATUS_QUEUED),
        progress=data.get("progress", ""),
        azp=data.get("azp", ""),
        created_at=data.get("created_at", ""),
        updated_at=data.get("updated_at", ""),
        schema_name=data.get("schema_name", ""),
        model_tier=data.get("model_tier", "premium"),
        file_keys=file_keys,
        total_bytes=int(data.get("total_bytes", "0") or "0"),
        result=result,
        error=data.get("error") or None,
    )


def _update_progress(job_id: str, stage: str) -> None:
    try:
        _redis().hset(
            _key(job_id),
            mapping={"progress": stage, "updated_at": _now_iso()},
        )
    except Exception:  # noqa: BLE001
        pass


def _validate(
    files: List[bytes],
    schema_name: str,
    model_tier: str,
) -> None:
    if not files:
        raise RefineJobError("pelo menos 1 arquivo é necessário")
    if len(files) > MAX_FILES_PER_REFINE:
        raise RefineJobError(
            f"máximo {MAX_FILES_PER_REFINE} arquivos por job (recebido {len(files)})"
        )
    for i, b in enumerate(files):
        if not b:
            raise RefineJobError(f"arquivo #{i + 1} está vazio")

    existing = schema_store.get_schema(schema_name)
    if existing is None:
        raise RefineJobError(f"schema '{schema_name}' não encontrado")

    if model_tier != "premium":
        raise RefineJobError(
            "refine requer model_tier='premium' (vision multimodal)"
        )

    from app.llm_router import PremiumUnavailableError, select_model
    try:
        select_model("refine", "premium", require_vision=True)
    except PremiumUnavailableError as exc:
        raise RefineJobError(str(exc))


async def submit_refine_job(
    files: List[bytes],
    filenames: List[str],
    schema_name: str,
    azp: str,
    model_tier: str = "premium",
) -> RefineJobState:
    _validate(files, schema_name, model_tier)

    job_id = _gen_id()
    file_keys = []
    for i, (content, fname) in enumerate(zip(files, filenames)):
        key = await asyncio.to_thread(
            storage.upload_file, f"{job_id}_{i}", content, fname or f"new_{i}.bin"
        )
        file_keys.append(key)

    state = RefineJobState(
        job_id=job_id,
        status=STATUS_QUEUED,
        progress="",
        azp=azp,
        created_at=_now_iso(),
        updated_at=_now_iso(),
        schema_name=schema_name,
        model_tier=model_tier,
        file_keys=file_keys,
        total_bytes=sum(len(f) for f in files),
    )
    await asyncio.to_thread(_save_state, state)
    asyncio.create_task(_run_job(job_id))

    log.info(
        "refine job submitted id=%s azp=%s schema=%s files=%d",
        job_id, azp, schema_name, len(file_keys),
    )
    return state


def get_refine_job_state(job_id: str, azp: str) -> RefineJobState:
    state = _load_state(job_id)
    if state is None:
        raise RefineJobNotFound(job_id)
    if state.azp != azp:
        raise RefineJobForbidden(job_id)
    return state


async def _run_job(job_id: str) -> None:
    sem = _get_semaphore()
    async with sem:
        state = await asyncio.to_thread(_load_state, job_id)
        if state is None:
            return
        try:
            state.status = STATUS_PROCESSING
            state.progress = "starting"
            await asyncio.to_thread(_save_state, state)

            current = await asyncio.to_thread(schema_store.get_schema, state.schema_name)
            if current is None:
                raise ValueError(f"schema '{state.schema_name}' removido durante o job")

            current_dict = {
                "name": current.name,
                "display_name": current.display_name,
                "description": current.description,
                "prompt_template": current.prompt_template,
                "json_schema": current.json_schema,
                "classification_hints": current.classification_hints,
                "is_health": current.is_health,
            }

            _update_progress(job_id, "downloading")
            file_contents = []
            for key in state.file_keys:
                b = await asyncio.to_thread(storage.download_pdf, key)
                file_contents.append(b)

            _update_progress(job_id, "converting_images")
            from app import image_utils
            all_pngs: List[bytes] = []
            for content in file_contents:
                try:
                    pngs = await asyncio.to_thread(
                        image_utils.to_png_list, content, MAX_PAGES_PER_FILE
                    )
                except ValueError as ve:
                    raise ValueError(f"Falha ao converter arquivo: {ve}")
                all_pngs.extend(pngs)

            if not all_pngs:
                raise ValueError("nenhuma imagem renderizável")

            # Limita a 20 imagens por chamada (limite Opus) — pega as primeiras
            images_to_send = all_pngs[:20]

            _update_progress(job_id, "llm_vision")
            from app.providers import get_provider
            from app.providers.anthropic import AnthropicProvider
            anthropic = get_provider("anthropic")
            assert isinstance(anthropic, AnthropicProvider)

            analysis = await asyncio.to_thread(
                anthropic.refine_schema, current_dict, images_to_send
            )
            usage = analysis.pop("usage", {})
            model_id = usage.get("model", "claude-opus-4-6")

            from app.llm_router import estimate_cost
            from app import cost_tracker
            cost = estimate_cost(
                model=model_id,
                input_tokens=usage.get("input_tokens", 0),
                output_tokens=usage.get("output_tokens", 0),
                image_count=usage.get("image_count", 0),
            )
            await asyncio.to_thread(
                cost_tracker.record_call,
                tier="premium",
                model=model_id,
                input_tokens=usage.get("input_tokens", 0),
                output_tokens=usage.get("output_tokens", 0),
                image_count=usage.get("image_count", 0),
                cost_usd=cost,
                task="refine",
            )

            result = {
                "diff": analysis.get("diff", {}),
                "revised_schema": analysis.get("revised_schema", current_dict),
                "confidence": float(analysis.get("confidence", 0.7)),
                "reasoning": analysis.get("reasoning", ""),
                "images_analyzed": usage.get("image_count", 0),
                "model_tier": "premium",
                "model_used": f"anthropic/{model_id}",
                "tokens_consumed": {
                    "input": usage.get("input_tokens", 0),
                    "output": usage.get("output_tokens", 0),
                    "images": usage.get("image_count", 0),
                },
                "estimated_cost_usd": round(cost, 4),
            }

            refreshed = await asyncio.to_thread(_load_state, job_id)
            if refreshed is not None:
                state = refreshed
            state.status = STATUS_DONE
            state.progress = "done"
            state.result = result
            await asyncio.to_thread(_save_state, state)
            log.info(
                "refine job %s done: schema=%s imgs=%d cost=$%.4f",
                job_id, state.schema_name, usage.get("image_count", 0), cost,
            )

        except ValueError as ve:
            log.info("refine job %s invalid input: %s", job_id, ve)
            state.status = STATUS_ERROR
            state.progress = "error"
            state.error = str(ve)
            await asyncio.to_thread(_save_state, state)
        except Exception as e:  # noqa: BLE001
            log.exception("refine job %s failed: %s", job_id, e)
            state.status = STATUS_ERROR
            state.progress = "error"
            state.error = str(e)[:200]
            await asyncio.to_thread(_save_state, state)
        finally:
            for key in state.file_keys:
                try:
                    await asyncio.to_thread(storage.delete_pdf, key)
                except Exception:  # noqa: BLE001
                    pass


__all__ = [
    "RefineJobError",
    "RefineJobNotFound",
    "RefineJobForbidden",
    "RefineJobState",
    "submit_refine_job",
    "get_refine_job_state",
    "_expires_at_iso",
    "STATUS_QUEUED",
    "STATUS_PROCESSING",
    "STATUS_DONE",
    "STATUS_ERROR",
]
