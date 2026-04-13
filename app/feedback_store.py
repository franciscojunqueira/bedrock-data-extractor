"""Feedback store — registra e consulta feedbacks de classificacao.

Cada classificacao automatica (schema=auto) e registrada no Redis para
permitir que o usuario confirme ou corrija o resultado. Os feedbacks
alimentam metricas de qualidade no dashboard de observabilidade.

Chaves Redis:
    classif:{job_id}           -> HASH com classificacao original + feedback
    classif:__index__          -> SET com todos os job_ids registrados
    classif_quality:day:{date} -> HASH com contadores de qualidade agregados
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Any, Optional

from app.schema_store import _get_client

# TTL padrao: 90 dias para feedback records
FEEDBACK_TTL = int(os.getenv("CLASSIFICATION_FEEDBACK_TTL", str(90 * 86400)))

# TTL dos contadores de qualidade: 1 ano
QUALITY_DAY_TTL = 365 * 86400

_CLASSIF_PREFIX = "classif:"
_CLASSIF_INDEX = "classif:__index__"
_QUALITY_PREFIX = "classif_quality:day:"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text_hash(text: str) -> str:
    """Hash dos primeiros 2000 chars para agrupar docs similares (LGPD: sem PHI)."""
    return hashlib.sha256(text[:2000].encode()).hexdigest()[:16]


def register_classification(
    job_id: str,
    document_type: str,
    confidence: float,
    method: str,
    schema_name: str,
    text_preview_hash: str = "",
) -> None:
    """Registra uma classificacao automatica para futuro feedback."""
    r = _get_client()
    key = f"{_CLASSIF_PREFIX}{job_id}"
    mapping = {
        "job_id": job_id,
        "schema_name": schema_name,
        "document_type": document_type,
        "confidence": str(confidence),
        "method": method,
        "text_hash": text_preview_hash,
        "confirmed": "",
        "corrected_to": "",
        "created_at": _now_iso(),
        "feedback_at": "",
    }
    pipe = r.pipeline()
    pipe.hset(key, mapping=mapping)
    pipe.expire(key, FEEDBACK_TTL)
    pipe.sadd(_CLASSIF_INDEX, job_id)
    pipe.execute()


def save_feedback(
    job_id: str,
    confirmed: bool,
    corrected_schema: Optional[str] = None,
) -> bool:
    """Salva feedback do usuario sobre uma classificacao.

    Returns:
        True se o registro existia e foi atualizado, False se nao encontrado.
    """
    r = _get_client()
    key = f"{_CLASSIF_PREFIX}{job_id}"
    if not r.exists(key):
        return False

    updates = {
        "confirmed": "true" if confirmed else "false",
        "feedback_at": _now_iso(),
    }
    if corrected_schema:
        updates["corrected_to"] = corrected_schema

    r.hset(key, mapping=updates)
    r.expire(key, FEEDBACK_TTL)

    # Incrementar contadores de qualidade
    original = r.hgetall(key)
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    _increment_quality(
        method=original.get("method", "unknown"),
        is_correct=confirmed,
        day=day,
    )
    return True


def get_classification(job_id: str) -> Optional[dict[str, Any]]:
    """Retorna registro de classificacao para um job_id."""
    r = _get_client()
    raw = r.hgetall(f"{_CLASSIF_PREFIX}{job_id}")
    if not raw:
        return None
    return {
        "job_id": raw.get("job_id", ""),
        "schema_name": raw.get("schema_name", ""),
        "document_type": raw.get("document_type", ""),
        "confidence": float(raw.get("confidence", 0)),
        "method": raw.get("method", ""),
        "confirmed": raw.get("confirmed", "") or None,
        "corrected_to": raw.get("corrected_to", "") or None,
        "created_at": raw.get("created_at", ""),
        "feedback_at": raw.get("feedback_at", "") or None,
    }


def _increment_quality(method: str, is_correct: bool, day: str) -> None:
    """Incrementa contadores agregados de qualidade por dia."""
    r = _get_client()
    key = f"{_QUALITY_PREFIX}{day}"
    pipe = r.pipeline()
    pipe.hincrby(key, "total_feedbacks", 1)
    if is_correct:
        pipe.hincrby(key, "correct", 1)
    else:
        pipe.hincrby(key, "incorrect", 1)
    pipe.hincrby(key, f"method:{method}:total", 1)
    if is_correct:
        pipe.hincrby(key, f"method:{method}:correct", 1)
    pipe.expire(key, QUALITY_DAY_TTL)
    pipe.execute()


def get_quality_payload(days: int = 30) -> dict[str, Any]:
    """Constroi payload de qualidade de classificacao para o dashboard.

    Agrega contadores dos ultimos N dias.
    """
    r = _get_client()
    today = datetime.now(timezone.utc)

    # Gerar chaves dos ultimos N dias
    from datetime import timedelta
    day_keys = []
    for i in range(days):
        d = today - timedelta(days=i)
        day_keys.append(d.strftime("%Y-%m-%d"))

    # Bulk fetch
    pipe = r.pipeline(transaction=False)
    for dk in day_keys:
        pipe.hgetall(f"{_QUALITY_PREFIX}{dk}")
    raws = pipe.execute()

    # Agregar
    total_feedbacks = 0
    total_correct = 0
    total_incorrect = 0
    method_stats: dict[str, dict[str, int]] = {}
    timeseries = []

    for dk, raw in zip(day_keys, raws):
        if not raw:
            continue
        fb = int(raw.get("total_feedbacks", 0))
        cor = int(raw.get("correct", 0))
        inc = int(raw.get("incorrect", 0))
        total_feedbacks += fb
        total_correct += cor
        total_incorrect += inc

        timeseries.append({
            "date": dk,
            "feedbacks": fb,
            "correct": cor,
            "incorrect": inc,
        })

        for k, v in raw.items():
            if k.startswith("method:") and k.endswith(":total"):
                method = k.split(":")[1]
                if method not in method_stats:
                    method_stats[method] = {"total": 0, "correct": 0}
                method_stats[method]["total"] += int(v)
            elif k.startswith("method:") and k.endswith(":correct"):
                method = k.split(":")[1]
                if method not in method_stats:
                    method_stats[method] = {"total": 0, "correct": 0}
                method_stats[method]["correct"] += int(v)

    # Taxa de acerto
    accuracy_pct = (total_correct / total_feedbacks * 100) if total_feedbacks > 0 else None

    # Acuracia por metodo
    method_accuracy = {}
    for m, stats in method_stats.items():
        pct = (stats["correct"] / stats["total"] * 100) if stats["total"] > 0 else None
        method_accuracy[m] = {
            "total": stats["total"],
            "correct": stats["correct"],
            "accuracy_pct": round(pct, 1) if pct is not None else None,
        }

    # Total de classificacoes registradas (sem feedback)
    total_registered = r.scard(_CLASSIF_INDEX) or 0

    return {
        "period_days": days,
        "total_registered": total_registered,
        "total_feedbacks": total_feedbacks,
        "total_correct": total_correct,
        "total_incorrect": total_incorrect,
        "accuracy_pct": round(accuracy_pct, 1) if accuracy_pct is not None else None,
        "method_accuracy": method_accuracy,
        "timeseries": list(reversed(timeseries)),
    }


def export_feedbacks() -> list[dict[str, Any]]:
    """Exporta todos os feedbacks confirmados/corrigidos (LGPD: sem texto OCR).

    Retorna lista de dicts com: text_hash, schema_name, confirmed,
    corrected_to, method, confidence, created_at, feedback_at.
    """
    r = _get_client()
    job_ids = r.smembers(_CLASSIF_INDEX) or set()
    records = []
    for jid in sorted(job_ids):
        raw = r.hgetall(f"{_CLASSIF_PREFIX}{jid}")
        if not raw:
            continue
        confirmed = raw.get("confirmed", "")
        if not confirmed:
            continue  # sem feedback — pula
        records.append({
            "text_hash": raw.get("text_hash", ""),
            "schema_name": raw.get("schema_name", ""),
            "confirmed": confirmed == "true",
            "corrected_to": raw.get("corrected_to", "") or None,
            "method": raw.get("method", ""),
            "confidence": float(raw.get("confidence", 0)),
            "created_at": raw.get("created_at", ""),
            "feedback_at": raw.get("feedback_at", ""),
        })
    return records


def get_keyword_analysis() -> list[dict[str, Any]]:
    """Analisa eficacia das classification_hints com base nos feedbacks.

    Para cada schema, retorna: hints configurados, total de classificacoes,
    feedbacks corretos/incorretos, taxa de acerto por hint.
    """
    from app.schema_store import list_schemas

    r = _get_client()
    job_ids = r.smembers(_CLASSIF_INDEX) or set()

    # Agrupar feedbacks por schema
    schema_stats: dict[str, dict[str, int]] = {}
    for jid in job_ids:
        raw = r.hgetall(f"{_CLASSIF_PREFIX}{jid}")
        if not raw:
            continue
        sn = raw.get("schema_name", "")
        if sn not in schema_stats:
            schema_stats[sn] = {"total": 0, "correct": 0, "incorrect": 0}
        schema_stats[sn]["total"] += 1
        confirmed = raw.get("confirmed", "")
        if confirmed == "true":
            schema_stats[sn]["correct"] += 1
        elif confirmed == "false":
            schema_stats[sn]["incorrect"] += 1

    # Combinar com hints dos schemas
    schemas = list_schemas()
    result = []
    for s in schemas:
        stats = schema_stats.get(s.name, {"total": 0, "correct": 0, "incorrect": 0})
        total = stats["correct"] + stats["incorrect"]
        accuracy = (stats["correct"] / total * 100) if total > 0 else None
        result.append({
            "schema_name": s.name,
            "display_name": s.display_name,
            "hints": s.classification_hints,
            "classifications": stats["total"],
            "feedbacks": total,
            "correct": stats["correct"],
            "incorrect": stats["incorrect"],
            "accuracy_pct": round(accuracy, 1) if accuracy is not None else None,
        })
    return result


def detect_gaps(
    confidence_threshold: float = 0.5,
    min_cluster_size: int = 2,
) -> dict[str, Any]:
    """Detecta lacunas no catalogo de schemas.

    Agrupa classificacoes com baixa confidence por text_hash para
    identificar tipos de documento nao cobertos pelos schemas existentes.

    Returns:
        Dict com gaps (clusters de documentos com baixa confidence).
    """
    r = _get_client()
    job_ids = r.smembers(_CLASSIF_INDEX) or set()

    hash_groups: dict[str, list[dict]] = {}
    for jid in job_ids:
        raw = r.hgetall(f"{_CLASSIF_PREFIX}{jid}")
        if not raw:
            continue
        conf = float(raw.get("confidence", 1.0))
        if conf >= confidence_threshold:
            continue
        text_hash = raw.get("text_hash", "") or "unknown"
        if text_hash not in hash_groups:
            hash_groups[text_hash] = []
        hash_groups[text_hash].append({
            "job_id": raw.get("job_id", ""),
            "schema_name": raw.get("schema_name", ""),
            "confidence": conf,
            "method": raw.get("method", ""),
            "created_at": raw.get("created_at", ""),
        })

    gaps = []
    for text_hash, records in hash_groups.items():
        if len(records) < min_cluster_size:
            continue
        schemas_seen = list({r["schema_name"] for r in records})
        avg_conf = sum(r["confidence"] for r in records) / len(records)
        gaps.append({
            "text_hash": text_hash,
            "document_count": len(records),
            "avg_confidence": round(avg_conf, 3),
            "schemas": schemas_seen,
            "sample_job_ids": [r["job_id"] for r in records[:3]],
        })

    gaps.sort(key=lambda g: g["document_count"], reverse=True)
    return {"gaps": gaps, "threshold": confidence_threshold}
