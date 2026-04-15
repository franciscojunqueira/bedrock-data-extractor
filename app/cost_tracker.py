"""Cost Tracker — persiste consumo de LLM em Redis para painel FinOps.

Cada chamada LLM (via router) registra um incremento em chaves agregadas:

    cost:{YYYY-MM-DD}:{tier}:{model}:usd      -> soma em centavos (int)
    cost:{YYYY-MM-DD}:{tier}:{model}:calls    -> contador
    cost:{YYYY-MM-DD}:{tier}:{model}:in_tok   -> tokens de input
    cost:{YYYY-MM-DD}:{tier}:{model}:out_tok  -> tokens de output
    cost:{YYYY-MM-DD}:{tier}:{model}:images   -> imagens processadas

Armazenamos USD como **centavos** (int) para garantir soma atômica via ``INCRBY``
do Redis (floats não são atômicos). Na leitura convertemos de volta para dólar.

O painel FinOps (``/api/finops/spend-by-tier``) agrega sobre janelas (7d, 30d).

Em testes, Redis é substituído por fakeredis via ``app.schema_store._get_client``.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import app.schema_store as _schema_store

logger = logging.getLogger(__name__)


def _today_utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def _key(date_str: str, tier: str, model: str, suffix: str) -> str:
    return f"cost:{date_str}:{tier}:{model}:{suffix}"


def record_call(
    tier: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    image_count: int,
    cost_usd: float,
    task: str = "",
) -> None:
    """Registra uma chamada LLM em Redis (FinOps) e OpenTelemetry (dashboards).

    Falha silenciosa se Redis ou OTel indisponíveis — FinOps é best-effort,
    não pode derrubar a requisição principal.
    """
    # 1) Redis (painel FinOps)
    try:
        client = _schema_store._get_client()
        date_str = _today_utc()
        cents = int(round(cost_usd * 100))
        pipe = client.pipeline()
        pipe.incrby(_key(date_str, tier, model, "usd_cents"), cents)
        pipe.incr(_key(date_str, tier, model, "calls"))
        pipe.incrby(_key(date_str, tier, model, "in_tok"), input_tokens)
        pipe.incrby(_key(date_str, tier, model, "out_tok"), output_tokens)
        pipe.incrby(_key(date_str, tier, model, "images"), image_count)
        if task:
            pipe.incr(f"cost:{date_str}:{tier}:{model}:task:{task}")
        pipe.execute()
    except Exception as exc:  # noqa: BLE001
        logger.warning("cost_tracker.record_call redis falhou: %s", exc)

    # 2) OpenTelemetry (Application Insights + dashboards por tier)
    try:
        from app import telemetry
        attrs = {"tier": tier, "model": model, "task": task or "unspecified"}
        telemetry.llm_calls_counter.add(1, attributes=attrs)
        if input_tokens:
            telemetry.llm_input_tokens_counter.add(input_tokens, attributes=attrs)
        if output_tokens:
            telemetry.llm_output_tokens_counter.add(output_tokens, attributes=attrs)
        if image_count:
            telemetry.llm_images_counter.add(image_count, attributes=attrs)
        if cost_usd:
            telemetry.llm_cost_usd_counter.add(cost_usd, attributes=attrs)
    except Exception as exc:  # noqa: BLE001
        logger.warning("cost_tracker.record_call otel falhou: %s", exc)


def _read_day(client: Any, date_str: str) -> list[dict]:
    """Lê todas as chaves do dia e agrega por (tier, model)."""
    pattern = f"cost:{date_str}:*:usd_cents"
    try:
        keys = list(client.scan_iter(match=pattern))
    except Exception:
        return []

    rows: dict[tuple[str, str], dict] = {}
    for key in keys:
        parts = key.split(":")
        if len(parts) < 5:
            continue
        _, _, tier, model, _ = parts[:5]
        base = f"cost:{date_str}:{tier}:{model}"
        try:
            usd_cents = int(client.get(f"{base}:usd_cents") or 0)
            calls = int(client.get(f"{base}:calls") or 0)
            in_tok = int(client.get(f"{base}:in_tok") or 0)
            out_tok = int(client.get(f"{base}:out_tok") or 0)
            images = int(client.get(f"{base}:images") or 0)
        except Exception:
            continue
        rows[(tier, model)] = {
            "date": date_str,
            "tier": tier,
            "model": model,
            "cost_usd": round(usd_cents / 100, 4),
            "calls": calls,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "images": images,
        }
    return list(rows.values())


def spend_by_tier(period_days: int = 30) -> dict:
    """Agrega consumo das últimas ``period_days`` em totais por tier.

    Returns:
        dict com ``period_days``, ``total_cost_usd``, ``by_tier`` (dict:
        tier -> {cost_usd, calls, input_tokens, output_tokens, images}),
        ``daily`` (lista de rows agregados por dia).
    """
    try:
        client = _schema_store._get_client()
    except Exception:
        return {"period_days": period_days, "total_cost_usd": 0.0, "by_tier": {}, "daily": []}

    today = datetime.now(UTC).date()
    daily_rows: list[dict] = []
    totals: dict[str, dict] = {}
    grand_total = 0.0

    for offset in range(period_days):
        date_str = (today - timedelta(days=offset)).strftime("%Y-%m-%d")
        rows = _read_day(client, date_str)
        for row in rows:
            daily_rows.append(row)
            tier = row["tier"]
            bucket = totals.setdefault(
                tier,
                {"cost_usd": 0.0, "calls": 0, "input_tokens": 0, "output_tokens": 0, "images": 0},
            )
            bucket["cost_usd"] += row["cost_usd"]
            bucket["calls"] += row["calls"]
            bucket["input_tokens"] += row["input_tokens"]
            bucket["output_tokens"] += row["output_tokens"]
            bucket["images"] += row["images"]
            grand_total += row["cost_usd"]

    # Round for display
    for tier_bucket in totals.values():
        tier_bucket["cost_usd"] = round(tier_bucket["cost_usd"], 4)

    return {
        "period_days": period_days,
        "total_cost_usd": round(grand_total, 4),
        "by_tier": totals,
        "daily": sorted(daily_rows, key=lambda r: (r["date"], r["tier"], r["model"])),
    }


__all__ = ["record_call", "spend_by_tier"]
