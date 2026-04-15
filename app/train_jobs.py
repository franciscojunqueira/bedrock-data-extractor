"""Async schema-training jobs — bootstrap multi-imagem via Opus Vision.

Endpoint: ``POST /api/schemas/train``.

Recebe N arquivos (PDF/TIFF/PNG/JPEG) + ``type_name`` (slug do futuro schema) e
executa o pipeline premium:

1. Converte cada arquivo para PNGs (1 PNG por página via PyMuPDF/Pillow)
2. Chunka em blocos de ≤20 imagens (limite Opus) para agregar variabilidade
3. Chama ``AnthropicProvider.analyze_images_for_schema`` em cada chunk
4. Consolida resultados (merge de campos, hints e notas de variabilidade)
5. Retorna o schema candidato final + ``variability_report``

Padrão idêntico a ``app.suggest_jobs``: 202 + polling, Redis ``train:*``,
isolamento por ``azp``, TTL curto. Sem callbacks HMAC.

**Premium-only**: rejeita tier ``standard`` (não faz sentido OCR de múltiplas
imagens — o ganho do bootstrap é a agregação visual direta do Opus).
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

TRAIN_JOB_TTL_SECONDS = int(
    os.getenv("TRAIN_JOB_TTL_SECONDS", "600")  # 10min default
)
MAX_FILES_PER_TRAIN = int(os.getenv("MAX_FILES_PER_TRAIN", "50"))
MAX_PAGES_PER_FILE = int(os.getenv("MAX_PAGES_PER_TRAIN_FILE", "5"))
IMAGES_PER_CHUNK = 8  # conservador — deixa headroom para contexto

STATUS_QUEUED = "queued"
STATUS_PROCESSING = "processing"
STATUS_DONE = "done"
STATUS_ERROR = "error"


class TrainJobError(Exception):
    """Erro de validação ao submeter um job de training (HTTP 400)."""


class TrainJobNotFound(Exception):
    """Job não existe ou expirou (HTTP 404)."""


class TrainJobForbidden(Exception):
    """Caller não é dono do job (HTTP 403)."""


@dataclass
class TrainJobState:
    job_id: str
    status: str
    progress: str
    azp: str
    created_at: str
    updated_at: str
    type_name: str
    display_name: str
    model_tier: str
    file_keys: List[str] = field(default_factory=list)
    total_bytes: int = 0
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None

    def to_api_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "job_id": self.job_id,
            "status": self.status,
            "progress": self.progress,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "type_name": self.type_name,
            "display_name": self.display_name,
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
    return f"train:{job_id}"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _expires_at_iso() -> str:
    return (
        datetime.now(timezone.utc) + timedelta(seconds=TRAIN_JOB_TTL_SECONDS)
    ).isoformat()


def _gen_id() -> str:
    return f"t_{uuid.uuid4().hex[:12]}"


def _save_state(state: TrainJobState) -> None:
    key = _key(state.job_id)
    mapping = {
        "job_id": state.job_id,
        "status": state.status,
        "progress": state.progress,
        "azp": state.azp,
        "created_at": state.created_at,
        "updated_at": _now_iso(),
        "type_name": state.type_name,
        "display_name": state.display_name,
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
    client.expire(key, TRAIN_JOB_TTL_SECONDS)


def _load_state(job_id: str) -> Optional[TrainJobState]:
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
    return TrainJobState(
        job_id=data["job_id"],
        status=data.get("status", STATUS_QUEUED),
        progress=data.get("progress", ""),
        azp=data.get("azp", ""),
        created_at=data.get("created_at", ""),
        updated_at=data.get("updated_at", ""),
        type_name=data.get("type_name", ""),
        display_name=data.get("display_name", ""),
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
    type_name: str,
    model_tier: str,
) -> None:
    import re

    if not files:
        raise TrainJobError("pelo menos 1 arquivo é necessário")
    if len(files) > MAX_FILES_PER_TRAIN:
        raise TrainJobError(
            f"máximo {MAX_FILES_PER_TRAIN} arquivos por job (recebido {len(files)})"
        )
    for i, b in enumerate(files):
        if not b:
            raise TrainJobError(f"arquivo #{i + 1} está vazio")

    if not type_name or not re.match(r"^[a-z0-9\-]+$", type_name):
        raise TrainJobError(
            "type_name inválido — use apenas [a-z0-9-] "
            "(ex.: 'guia-tiss', 'nota-fiscal')"
        )
    if model_tier != "premium":
        raise TrainJobError(
            "training requer model_tier='premium' (vision multimodal). "
            "Para sugerir a partir de um único documento texto, use /api/schemas/suggest."
        )

    # Checa se premium está disponível
    from app.llm_router import PremiumUnavailableError, select_model
    try:
        select_model("train", "premium", require_vision=True)
    except PremiumUnavailableError as exc:
        raise TrainJobError(str(exc))


async def submit_train_job(
    files: List[bytes],
    filenames: List[str],
    type_name: str,
    display_name: str,
    azp: str,
    model_tier: str = "premium",
) -> TrainJobState:
    """Valida, faz upload de cada arquivo, persiste estado, agenda worker."""
    _validate(files, type_name, model_tier)

    job_id = _gen_id()
    file_keys: List[str] = []
    for i, (content, fname) in enumerate(zip(files, filenames)):
        key = await asyncio.to_thread(
            storage.upload_file,
            f"{job_id}_{i}",
            content,
            fname or f"sample_{i}.bin",
        )
        file_keys.append(key)

    state = TrainJobState(
        job_id=job_id,
        status=STATUS_QUEUED,
        progress="",
        azp=azp,
        created_at=_now_iso(),
        updated_at=_now_iso(),
        type_name=type_name,
        display_name=display_name or type_name,
        model_tier=model_tier,
        file_keys=file_keys,
        total_bytes=sum(len(f) for f in files),
    )
    await asyncio.to_thread(_save_state, state)
    asyncio.create_task(_run_job(job_id))

    log.info(
        "train job submitted id=%s azp=%s type=%s files=%d total_bytes=%d",
        job_id, azp, type_name, len(file_keys), state.total_bytes,
    )
    return state


def get_train_job_state(job_id: str, azp: str) -> TrainJobState:
    state = _load_state(job_id)
    if state is None:
        raise TrainJobNotFound(job_id)
    if state.azp != azp:
        raise TrainJobForbidden(job_id)
    return state


async def _run_job(job_id: str) -> None:
    sem = _get_semaphore()
    async with sem:
        state = await asyncio.to_thread(_load_state, job_id)
        if state is None:
            log.warning("train job %s vanished before worker", job_id)
            return
        try:
            state.status = STATUS_PROCESSING
            state.progress = "starting"
            await asyncio.to_thread(_save_state, state)

            _update_progress(job_id, "downloading")
            file_contents: List[bytes] = []
            for key in state.file_keys:
                b = await asyncio.to_thread(storage.download_pdf, key)
                file_contents.append(b)

            _update_progress(job_id, "converting_images")
            from app import image_utils
            all_pngs: List[bytes] = []
            for content in file_contents:
                try:
                    pngs = await asyncio.to_thread(
                        image_utils.to_png_list,
                        content,
                        MAX_PAGES_PER_FILE,
                    )
                except ValueError as ve:
                    raise ValueError(f"Falha ao converter um dos arquivos: {ve}")
                all_pngs.extend(pngs)

            if not all_pngs:
                raise ValueError("nenhuma imagem renderizável nos arquivos enviados")

            _update_progress(job_id, "llm_vision")
            from app.providers import get_provider
            from app.providers.anthropic import AnthropicProvider
            anthropic = get_provider("anthropic")
            assert isinstance(anthropic, AnthropicProvider)

            chunks = [
                all_pngs[i : i + IMAGES_PER_CHUNK]
                for i in range(0, len(all_pngs), IMAGES_PER_CHUNK)
            ]
            chunk_results: List[Dict[str, Any]] = []
            total_in = 0
            total_out = 0
            total_imgs = 0
            model_id = ""

            existing = await asyncio.to_thread(schema_store.list_schemas)
            base_hints = {
                "task": "train",
                "type_name": state.type_name,
                "display_name": state.display_name,
                "existing_schema_names": [s.name for s in existing],
                "total_files": len(file_contents),
                "total_images": len(all_pngs),
            }

            for idx, chunk in enumerate(chunks):
                _update_progress(job_id, f"llm_vision_chunk_{idx + 1}/{len(chunks)}")
                hints = {
                    **base_hints,
                    "chunk_index": idx + 1,
                    "chunk_total": len(chunks),
                    "prior_partial_schemas": [
                        {"name": r.get("name"), "fields_count": len(r.get("json_schema", {}).get("properties", {}))}
                        for r in chunk_results
                    ],
                }
                analysis = await asyncio.to_thread(
                    anthropic.analyze_images_for_schema, chunk, hints
                )
                usage = analysis.pop("usage", {})
                total_in += usage.get("input_tokens", 0)
                total_out += usage.get("output_tokens", 0)
                total_imgs += usage.get("image_count", 0)
                model_id = usage.get("model", model_id) or "claude-opus-4-6"
                chunk_results.append(analysis)

            _update_progress(job_id, "consolidating")
            consolidated = _consolidate_chunks(chunk_results, state.type_name, state.display_name)

            from app.llm_router import estimate_cost
            from app import cost_tracker
            cost = estimate_cost(
                model=model_id,
                input_tokens=total_in,
                output_tokens=total_out,
                image_count=total_imgs,
            )
            await asyncio.to_thread(
                cost_tracker.record_call,
                tier="premium",
                model=model_id,
                input_tokens=total_in,
                output_tokens=total_out,
                image_count=total_imgs,
                cost_usd=cost,
                task="train",
            )

            result = {
                "suggested_schema": {
                    "name": consolidated["name"],
                    "display_name": consolidated["display_name"],
                    "description": consolidated["description"],
                    "json_schema": consolidated["json_schema"],
                    "prompt_template": consolidated["prompt_template"],
                    "classification_hints": consolidated["classification_hints"],
                    "is_health": consolidated.get("is_health", False),
                },
                "confidence": consolidated.get("confidence", 0.7),
                "reasoning": consolidated.get("reasoning", ""),
                "variability_report": consolidated.get("variability_report", ""),
                "chunks_processed": len(chunks),
                "images_analyzed": total_imgs,
                "model_tier": "premium",
                "model_used": f"anthropic/{model_id}",
                "tokens_consumed": {
                    "input": total_in,
                    "output": total_out,
                    "images": total_imgs,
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
                "train job %s done: type=%s files=%d imgs=%d cost=$%.4f",
                job_id, state.type_name, len(file_contents), total_imgs, cost,
            )

        except ValueError as ve:
            log.info("train job %s invalid input: %s", job_id, ve)
            state.status = STATUS_ERROR
            state.progress = "error"
            state.error = str(ve)
            await asyncio.to_thread(_save_state, state)
        except Exception as e:  # noqa: BLE001
            log.exception("train job %s failed: %s", job_id, e)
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


def _consolidate_chunks(
    chunks: List[Dict[str, Any]],
    type_name: str,
    display_name: str,
) -> Dict[str, Any]:
    """Merge dos resultados de múltiplos chunks em um schema final.

    Estratégia:
    - name/display_name/description: primeiro com valor não-vazio (ou args)
    - json_schema.properties: união; required = interseção (conservador)
    - classification_hints: união (ordem do mais frequente)
    - is_health: OR de todos (se qualquer chunk marcou True)
    - variability_report: concatena ``variability_notes`` dos chunks
    """
    if not chunks:
        return {
            "name": type_name,
            "display_name": display_name,
            "description": "",
            "json_schema": {"type": "object", "properties": {}, "required": []},
            "prompt_template": "",
            "classification_hints": [],
            "is_health": False,
            "confidence": 0.0,
            "reasoning": "nenhum chunk processado",
            "variability_report": "",
        }

    first = chunks[0]
    consolidated = {
        "name": first.get("name") or type_name,
        "display_name": first.get("display_name") or display_name,
        "description": first.get("description", ""),
        "prompt_template": first.get("prompt_template", ""),
        "is_health": any(c.get("is_health", False) for c in chunks),
    }

    merged_props: Dict[str, Any] = {}
    required_sets: List[set] = []
    for c in chunks:
        js = c.get("json_schema") or {}
        props = js.get("properties") or {}
        for k, v in props.items():
            merged_props.setdefault(k, v)
        required_sets.append(set(js.get("required") or []))
    intersection_required = sorted(set.intersection(*required_sets)) if required_sets else []
    consolidated["json_schema"] = {
        "type": "object",
        "properties": merged_props,
        "required": intersection_required,
    }

    all_hints: List[str] = []
    seen_hints: set = set()
    for c in chunks:
        for h in (c.get("classification_hints") or []):
            if h and h not in seen_hints:
                seen_hints.add(h)
                all_hints.append(h)
    consolidated["classification_hints"] = all_hints

    notes = [c.get("variability_notes", "") for c in chunks if c.get("variability_notes")]
    if len(chunks) > 1:
        consolidated["variability_report"] = (
            "## Análise agregada de "
            f"{len(chunks)} chunks\n\n" + "\n\n".join(
                f"**Chunk {i + 1}:** {note}" for i, note in enumerate(notes)
            )
        )
    else:
        consolidated["variability_report"] = notes[0] if notes else ""

    confidences = [float(c.get("confidence", 0.5)) for c in chunks]
    consolidated["confidence"] = sum(confidences) / len(confidences)

    reasonings = [c.get("reasoning", "") for c in chunks if c.get("reasoning")]
    consolidated["reasoning"] = " | ".join(reasonings[:3])  # cap

    return consolidated


__all__ = [
    "TrainJobError",
    "TrainJobNotFound",
    "TrainJobForbidden",
    "TrainJobState",
    "submit_train_job",
    "get_train_job_state",
    "_expires_at_iso",
    "STATUS_QUEUED",
    "STATUS_PROCESSING",
    "STATUS_DONE",
    "STATUS_ERROR",
]
