"""Statistics aggregation for the /estatisticas dashboard.

Sources
-------
1. Redis counters persisted by ``app.jobs._increment_stats`` — hashes at
   ``stats:day:YYYY-MM-DD`` and ``stats:month:YYYY-MM`` with total, per
   status (done/error), per schema, per azp (client_id), and summed PDF
   bytes.
2. 3scale Admin Stats API (optional) — per-Application hits for the
   Product configured via ``THREESCALE_SERVICE_ID``. Uses
   ```` + ``THREESCALE_TOKEN`` env vars. Results are
   cached in-process for ``STATS_3SCALE_CACHE_SECONDS`` (default 300s).

The cost estimate is a static formula — not real Azure Cost Management
data. Phase 2 of the plan integrates the real API; for the MVP the
fórmula ``docs × preço_por_schema`` serves the FinOps export with a
clear disclaimer.
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx

from app import schema_store

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
def _threescale_admin_url() -> str:
    return os.getenv("THREESCALE_ADMIN_URL", "").rstrip("/")


def _threescale_token() -> str:
    return os.getenv("THREESCALE_TOKEN", "")


def _threescale_service_id() -> str:
    return os.getenv("THREESCALE_SERVICE_ID", "1579")
STATS_3SCALE_CACHE_SECONDS = int(os.getenv("STATS_3SCALE_CACHE_SECONDS", "300"))
STATS_3SCALE_STALE_SECONDS = int(os.getenv("STATS_3SCALE_STALE_SECONDS", "900"))
STATS_HTTP_TIMEOUT = float(os.getenv("STATS_HTTP_TIMEOUT", "5.0"))
STATS_PAYLOAD_CACHE_SECONDS = int(os.getenv("STATS_PAYLOAD_CACHE_SECONDS", "15"))

# Tabela de preços estática por schema (BRL por documento processado).
# Baseada em DI + TA4H + tokens LLM médios. Números conservadores — a
# Fase 2 (Azure Cost Management) adiciona custo real em paralelo, mas a
# estimativa permanece como fallback quando a integração Cost Mgmt está
# desabilitada ou falhando.
PRICE_TABLE_BRL: Dict[str, float] = {
    "tiss-medico": 0.055,
    "laudo-simples": 0.038,
    "default": 0.050,
}


def _redis():
    return schema_store._get_client()  # noqa: SLF001 — intentional reuse


def _today_utc() -> datetime:
    """Return current datetime in the application timezone.

    Uses ``TZ`` env var (e.g. ``America/Sao_Paulo``) when set so that
    daily/hourly bucket keys align with the user's local date. Falls
    back to UTC when ``TZ`` is not configured.
    """
    tz_name = os.getenv("TZ", "").strip()
    if tz_name:
        try:
            from zoneinfo import ZoneInfo
            return datetime.now(ZoneInfo(tz_name))
        except Exception:  # noqa: BLE001
            pass
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Redis counters
# ---------------------------------------------------------------------------
def _parse_counters(raw: Dict[str, str]) -> Dict[str, Any]:
    """Shape a HGETALL result into structured counters dict."""
    out: Dict[str, Any] = {
        "total": 0,
        "status": {},
        "schema": {},
        "azp": {},
        "sum_pdf_bytes": 0.0,
        "sum_duration_ms": 0.0,
        "latency_sum": {},
        "latency_count": {},
    }
    for key, value in (raw or {}).items():
        try:
            if key == "total":
                out["total"] = int(value)
            elif key == "sum_pdf_bytes":
                out["sum_pdf_bytes"] = float(value)
            elif key == "sum_duration_ms":
                out["sum_duration_ms"] = float(value)
            elif key.startswith("status:"):
                out["status"][key[len("status:"):]] = int(value)
            elif key.startswith("schema:"):
                out["schema"][key[len("schema:"):]] = int(value)
            elif key.startswith("latency_sum:"):
                out["latency_sum"][key[len("latency_sum:"):]] = float(value)
            elif key.startswith("latency_count:"):
                out["latency_count"][key[len("latency_count:"):]] = int(value)
            elif key.startswith("azp:"):
                out["azp"][key[len("azp:"):]] = int(value)
        except (TypeError, ValueError):
            continue
    return out


def load_redis_counters(period: str, key: str) -> Dict[str, Any]:
    """Load aggregate counters for a given period bucket.

    ``period`` is one of ``hour`` (YYYY-MM-DDTHH), ``day`` (YYYY-MM-DD)
    or ``month`` (YYYY-MM). Returns the parsed shape even when the hash
    is missing.
    """
    if period not in ("hour", "day", "month"):
        raise ValueError(f"period must be 'hour', 'day' or 'month', got {period!r}")
    client = _redis()
    raw = client.hgetall(f"stats:{period}:{key}") or {}
    return _parse_counters(raw)


def load_redis_counters_bulk(period: str, keys: List[str]) -> List[Dict[str, Any]]:
    """Bulk-fetch counters for many keys in a single Redis round-trip.

    Uses a pipeline to avoid N*RTT latency when the dashboard needs to
    aggregate 30-60 daily buckets per request. Returns results in the
    same order as ``keys``; missing hashes become zero-counters.
    """
    if period not in ("hour", "day", "month"):
        raise ValueError(f"period must be 'hour', 'day' or 'month', got {period!r}")
    if not keys:
        return []
    client = _redis()
    pipe = client.pipeline(transaction=False)
    for k in keys:
        pipe.hgetall(f"stats:{period}:{k}")
    raws = pipe.execute()
    return [_parse_counters(raw or {}) for raw in raws]


# ---------------------------------------------------------------------------
# Filter / range primitives
# ---------------------------------------------------------------------------
VALID_GRANULARITIES = ("hour", "day", "week", "month")
VALID_PRESETS = ("today", "last24h", "7d", "30d", "month", "prev_month", "custom")


def _floor_hour(dt: datetime) -> datetime:
    return dt.replace(minute=0, second=0, microsecond=0)


def _floor_day(dt: datetime) -> datetime:
    return dt.replace(hour=0, minute=0, second=0, microsecond=0)


def _floor_week(dt: datetime) -> datetime:
    base = _floor_day(dt)
    return base - timedelta(days=base.weekday())  # Monday


def _floor_month(dt: datetime) -> datetime:
    return dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def resolve_range(
    preset: str = "30d",
    start: Optional[str] = None,
    end: Optional[str] = None,
) -> Tuple[datetime, datetime]:
    """Translate a preset (or explicit start/end) into a [start, end] window.

    ``start``/``end`` are ISO dates (YYYY-MM-DD) or ISO datetimes. When
    ``preset=='custom'`` both are required. The returned datetimes are
    UTC-aware and inclusive of the last second of ``end``.
    """
    now = _today_utc()
    if preset == "custom":
        if not start or not end:
            raise ValueError("custom range requires start and end")
        s = datetime.fromisoformat(start).replace(tzinfo=timezone.utc)
        e = datetime.fromisoformat(end).replace(tzinfo=timezone.utc)
        if e < s:
            raise ValueError("end must be >= start")
        # extend end to include the full day when only a date was given
        if len(end) == 10:
            e = e.replace(hour=23, minute=59, second=59)
        return s, e
    if preset == "today":
        return _floor_day(now), now
    if preset == "last24h":
        return now - timedelta(hours=24), now
    if preset == "7d":
        return _floor_day(now - timedelta(days=6)), now
    if preset == "30d":
        return _floor_day(now - timedelta(days=29)), now
    if preset == "month":
        return _floor_month(now), now
    if preset == "prev_month":
        first_this = _floor_month(now)
        last_prev = first_this - timedelta(seconds=1)
        return _floor_month(last_prev), last_prev
    raise ValueError(f"unknown preset {preset!r}")


def _iter_buckets(start: datetime, end: datetime, granularity: str):
    """Yield (key_str, bucket_start_dt) pairs within [start, end]."""
    if granularity == "hour":
        cur = _floor_hour(start)
        while cur <= end:
            yield cur.strftime("%Y-%m-%dT%H"), cur
            cur += timedelta(hours=1)
    elif granularity in ("day", "week"):
        cur = _floor_day(start)
        while cur <= end:
            yield cur.strftime("%Y-%m-%d"), cur
            cur += timedelta(days=1)
    elif granularity == "month":
        cur = _floor_month(start)
        while cur <= end:
            yield cur.strftime("%Y-%m"), cur
            # jump to first of next month
            if cur.month == 12:
                cur = cur.replace(year=cur.year + 1, month=1)
            else:
                cur = cur.replace(month=cur.month + 1)
    else:
        raise ValueError(f"unknown granularity {granularity!r}")


def _storage_period_for(granularity: str) -> str:
    """Which Redis bucket level holds data at this granularity."""
    if granularity == "hour":
        return "hour"
    if granularity == "month":
        return "month"
    return "day"  # week is aggregated from daily buckets


def _counter_value_for_filter(
    counters: Dict[str, Any],
    status_filter: Optional[str],
    client_filter: Optional[str],
    schema_filter: Optional[str],
) -> Tuple[int, int, int]:
    """Return (total, done, error) for this bucket honoring filters.

    When a dimensional filter is set, ``total`` becomes that dimension's
    counter value. Done/error reflect the status hash at the bucket level
    when no dim filter is set; otherwise they mirror the total (we don't
    have cross-keyed counters to split status per client/schema).
    """
    if client_filter:
        total = counters["azp"].get(client_filter, 0)
    elif schema_filter:
        total = counters["schema"].get(schema_filter, 0)
    else:
        total = counters["total"]

    status_done = counters["status"].get("done", 0)
    status_error = counters["status"].get("error", 0)

    if client_filter or schema_filter:
        # Approximate: apply global success ratio to the filtered total
        global_total = counters["total"] or 1
        done = round(total * status_done / global_total)
        error = round(total * status_error / global_total)
    else:
        done = status_done
        error = status_error

    if status_filter == "done":
        return done, done, 0
    if status_filter == "error":
        return error, 0, error
    return total, done, error


def load_timeseries_range(
    start: datetime,
    end: datetime,
    granularity: str = "day",
    client_filter: Optional[str] = None,
    schema_filter: Optional[str] = None,
    status_filter: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Return per-bucket counters in [start, end] at the chosen granularity.

    Bulk-fetches all required buckets in a single Redis pipeline. Week
    granularity is aggregated from daily buckets grouped by ISO week
    (Mon-start). Hour granularity only works up to ~48h back because
    hourly counters have a short TTL.
    """
    if granularity not in VALID_GRANULARITIES:
        raise ValueError(f"granularity must be one of {VALID_GRANULARITIES}")

    if granularity == "week":
        day_pairs = list(_iter_buckets(start, end, "day"))
        counters_list = load_redis_counters_bulk("day", [k for k, _ in day_pairs])
        weekly: Dict[str, Dict[str, int]] = {}
        for (_key, dt), counters in zip(day_pairs, counters_list):
            total, done, error = _counter_value_for_filter(
                counters, status_filter, client_filter, schema_filter
            )
            week_start = _floor_week(dt)
            label = week_start.strftime("%Y-W%V")
            entry = weekly.setdefault(label, {
                "date": week_start.strftime("%Y-%m-%d"),
                "label": label,
                "total": 0, "done": 0, "error": 0,
            })
            entry["total"] += total
            entry["done"] += done
            entry["error"] += error
        return list(weekly.values())

    storage = _storage_period_for(granularity)
    pairs = list(_iter_buckets(start, end, granularity))
    counters_list = load_redis_counters_bulk(storage, [k for k, _ in pairs])
    buckets: List[Dict[str, Any]] = []
    for (_key, dt), counters in zip(pairs, counters_list):
        total, done, error = _counter_value_for_filter(
            counters, status_filter, client_filter, schema_filter
        )
        if granularity == "hour":
            label = dt.strftime("%Y-%m-%d %H:00")
            date_str = dt.strftime("%Y-%m-%dT%H")
        elif granularity == "month":
            label = dt.strftime("%Y-%m")
            date_str = label
        else:  # day
            label = dt.strftime("%Y-%m-%d")
            date_str = label
        buckets.append({
            "date": date_str,
            "label": label,
            "total": total,
            "done": done,
            "error": error,
        })
    return buckets


def aggregate_range(
    start: datetime,
    end: datetime,
    client_filter: Optional[str] = None,
    schema_filter: Optional[str] = None,
    status_filter: Optional[str] = None,
) -> Dict[str, Any]:
    """Sum counters across a range, merging per-schema / per-azp dicts.

    Uses daily buckets as the ground truth (month buckets would lose
    partial-month precision). Honors optional filters by restricting
    ``total`` to the corresponding dimensional counter. Bulk fetch
    via Redis pipeline.
    """
    day_keys = [k for k, _ in _iter_buckets(start, end, "day")]
    counters_list = load_redis_counters_bulk("day", day_keys)

    total = 0
    done = 0
    error = 0
    schemas: Dict[str, int] = {}
    clients: Dict[str, int] = {}
    sum_bytes = 0.0
    sum_duration = 0.0
    latency_sum: Dict[str, float] = {}
    latency_count: Dict[str, int] = {}

    for counters in counters_list:
        t, d, e = _counter_value_for_filter(
            counters, status_filter, client_filter, schema_filter
        )
        total += t
        done += d
        error += e
        sum_bytes += counters["sum_pdf_bytes"]
        sum_duration += counters.get("sum_duration_ms", 0.0)
        for s, v in counters["schema"].items():
            if schema_filter and s != schema_filter:
                continue
            schemas[s] = schemas.get(s, 0) + v
        for a, v in counters["azp"].items():
            if client_filter and a != client_filter:
                continue
            clients[a] = clients.get(a, 0) + v
        for a, v in counters.get("latency_sum", {}).items():
            if client_filter and a != client_filter:
                continue
            latency_sum[a] = latency_sum.get(a, 0.0) + v
        for a, v in counters.get("latency_count", {}).items():
            if client_filter and a != client_filter:
                continue
            latency_count[a] = latency_count.get(a, 0) + v

    return {
        "total": total,
        "done": done,
        "error": error,
        "status": {"done": done, "error": error},
        "schemas": schemas,
        "clients": clients,
        "azp": clients,
        "sum_pdf_bytes": sum_bytes,
        "sum_duration_ms": sum_duration,
        "latency_sum": latency_sum,
        "latency_count": latency_count,
    }


def aggregate_and_timeseries(
    start: datetime,
    end: datetime,
    granularity: str,
    client_filter: Optional[str] = None,
    schema_filter: Optional[str] = None,
    status_filter: Optional[str] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Single-pass computation of both the aggregate and the time series.

    Avoids walking the day range twice when granularity is day/week —
    we already scanned all daily buckets to build the aggregate, so we
    reuse them for the series. Hour/month granularities still need a
    second bulk fetch (different storage period) but the aggregate
    still uses daily buckets as ground truth.
    """
    agg = aggregate_range(
        start, end,
        client_filter=client_filter,
        schema_filter=schema_filter,
        status_filter=status_filter,
    )
    ts = load_timeseries_range(
        start, end, granularity,
        client_filter=client_filter,
        schema_filter=schema_filter,
        status_filter=status_filter,
    )
    return agg, ts


def list_known_dimensions(days: int = 60) -> Dict[str, List[str]]:
    """Return {clients, schemas} seen in daily buckets for the last ``days``.

    Powers the filter dropdowns on the frontend. Single pipeline of
    ``days`` HGETALLs — ~2ms on localhost Redis for 60 days.
    """
    now = _today_utc()
    keys = [(now - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(days)]
    counters_list = load_redis_counters_bulk("day", keys)
    clients: set = set()
    schemas: set = set()
    for counters in counters_list:
        schemas.update(counters["schema"].keys())
        clients.update(counters["azp"].keys())
    return {
        "clients": sorted(clients),
        "schemas": sorted(schemas),
    }


def load_timeseries(days: int = 30) -> List[Dict[str, Any]]:
    """Return per-day counters for the last ``days`` (oldest first)."""
    out: List[Dict[str, Any]] = []
    today = _today_utc().date()
    for i in range(days - 1, -1, -1):
        d = today - timedelta(days=i)
        counters = load_redis_counters("day", d.isoformat())
        out.append({
            "date": d.isoformat(),
            "total": counters["total"],
            "done": counters["status"].get("done", 0),
            "error": counters["status"].get("error", 0),
        })
    return out


def load_recent_jobs(limit: int = 20) -> List[Dict[str, Any]]:
    """Return most recently updated jobs still alive in Redis.

    Uses ``SCAN job:*`` to list HASH keys, reads each, sorts by
    ``updated_at`` desc. Cheap because the TTL caps Redis to recent
    jobs only (default 1h).
    """
    client = _redis()
    jobs: List[Dict[str, Any]] = []
    try:
        for key in client.scan_iter(match="job:*", count=200):
            if key.endswith(":secret"):
                continue
            data = client.hgetall(key) or {}
            if not data or "job_id" not in data:
                continue
            created = data.get("created_at", "")
            updated = data.get("updated_at", "")
            duration_s: Optional[float] = None
            try:
                if created and updated:
                    dt_c = datetime.fromisoformat(created)
                    dt_u = datetime.fromisoformat(updated)
                    duration_s = max(0.0, (dt_u - dt_c).total_seconds())
            except ValueError:
                duration_s = None
            jobs.append({
                "job_id": data.get("job_id"),
                "azp": data.get("azp", ""),
                "schema": data.get("schema", ""),
                "status": data.get("status", ""),
                "updated_at": updated,
                "duration_s": duration_s,
            })
    except Exception as e:  # noqa: BLE001
        log.warning("failed to scan recent jobs: %s", e)
        return []
    jobs.sort(key=lambda j: j.get("updated_at") or "", reverse=True)
    return jobs[:limit]


# ---------------------------------------------------------------------------
# 3scale Admin Stats API (cached)
# ---------------------------------------------------------------------------
_cache: Dict[str, Tuple[float, Any]] = {}
_inflight_refresh: Dict[str, bool] = {}


def _cache_get(key: str, fresh_ttl: Optional[float] = None) -> Optional[Any]:
    """Fresh read — returns None if not present or beyond fresh TTL.

    ``fresh_ttl`` defaults to ``STATS_3SCALE_CACHE_SECONDS`` so existing
    3scale callers work unchanged; the Azure Cost Management fetcher
    passes a much longer TTL (6h) via ``_swr_fetch``.
    """
    entry = _cache.get(key)
    if entry is None:
        return None
    ts, val = entry
    ttl = fresh_ttl if fresh_ttl is not None else STATS_3SCALE_CACHE_SECONDS
    if time.time() - ts > ttl:
        return None
    return val


def _cache_get_stale(key: str, stale_ttl: Optional[float] = None) -> Optional[Any]:
    """Stale-while-refresh read — returns value even when beyond fresh TTL,
    as long as it's within the stale window. Returns None only when the
    entry is missing or beyond the stale window.
    """
    entry = _cache.get(key)
    if entry is None:
        return None
    ts, val = entry
    ttl = stale_ttl if stale_ttl is not None else STATS_3SCALE_STALE_SECONDS
    if time.time() - ts > ttl:
        _cache.pop(key, None)
        return None
    return val


def _cache_is_fresh(key: str, fresh_ttl: Optional[float] = None) -> bool:
    entry = _cache.get(key)
    if entry is None:
        return False
    ttl = fresh_ttl if fresh_ttl is not None else STATS_3SCALE_CACHE_SECONDS
    return (time.time() - entry[0]) <= ttl


def _cache_set(key: str, val: Any) -> None:
    _cache[key] = (time.time(), val)
    _inflight_refresh.pop(key, None)


def _cache_clear() -> None:
    _cache.clear()
    _inflight_refresh.clear()


# ---------------------------------------------------------------------------
# Final payload cache — deduplicates reloads (auto-refresh, multi-user)
# ---------------------------------------------------------------------------
_payload_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}


def _payload_cache_key(
    preset: str,
    start: Optional[str],
    end: Optional[str],
    granularity: Optional[str],
    client_filter: Optional[str],
    schema_filter: Optional[str],
    status_filter: Optional[str],
) -> str:
    return "|".join([
        preset or "",
        start or "",
        end or "",
        granularity or "",
        client_filter or "",
        schema_filter or "",
        status_filter or "",
    ])


def _payload_cache_get(key: str) -> Optional[Dict[str, Any]]:
    entry = _payload_cache.get(key)
    if entry is None:
        return None
    ts, val = entry
    if time.time() - ts > STATS_PAYLOAD_CACHE_SECONDS:
        _payload_cache.pop(key, None)
        return None
    return val


def _payload_cache_set(key: str, val: Dict[str, Any]) -> None:
    _payload_cache[key] = (time.time(), val)


def _payload_cache_clear() -> None:
    _payload_cache.clear()


def _threescale_configured() -> bool:
    return bool(_threescale_admin_url() and _threescale_token())


async def _swr_fetch(cache_key: str, fetcher, default):
    """Stale-while-refresh wrapper for the 3scale fetchers.

    Behavior:
    - Fresh hit: return cached value immediately.
    - Stale hit (beyond fresh TTL but within stale TTL): return the
      stale value and schedule a background refresh (single-flight).
    - Miss: await the fetcher and cache the result.

    The fetcher is a zero-arg async callable that returns the normalized
    value to cache. ``default`` is returned on fetcher failure when no
    cached value exists.
    """
    if _cache_is_fresh(cache_key):
        return _cache_get(cache_key)

    stale = _cache_get_stale(cache_key)
    if stale is not None:
        # Serve stale; kick off a background refresh (single-flight)
        if not _inflight_refresh.get(cache_key):
            _inflight_refresh[cache_key] = True

            async def _refresh():
                try:
                    val = await fetcher()
                    _cache_set(cache_key, val)
                except Exception as e:  # noqa: BLE001
                    log.warning("background 3scale refresh failed for %s: %s", cache_key, e)
                    _inflight_refresh.pop(cache_key, None)

            try:
                asyncio.create_task(_refresh())
            except RuntimeError:
                # No running loop (e.g. sync test) — just drop the refresh
                _inflight_refresh.pop(cache_key, None)
        return stale

    # Cold: must fetch synchronously
    try:
        val = await fetcher()
        _cache_set(cache_key, val)
        return val
    except Exception as e:  # noqa: BLE001
        log.warning("3scale fetch failed for %s: %s", cache_key, e)
        return default


async def fetch_3scale_top_apps(
    service_id: Optional[str] = None,
    period: str = "month",
    since: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Top Applications by hits for the current period.

    Returns ``[]`` (not raise) when 3scale isn't configured or the call
    fails — the dashboard degrades gracefully to Redis-only data.
    Stale-while-refresh caching: stale hits serve instantly and trigger
    a background refresh.
    """
    if not _threescale_configured():
        return []
    sid = service_id or _threescale_service_id()
    if since is None:
        since = _today_utc().strftime("%Y-%m-01")
    cache_key = f"top:{sid}:{period}:{since}"

    async def _do() -> List[Dict[str, Any]]:
        url = f"{_threescale_admin_url()}/stats/services/{sid}/top_applications.json"
        params = {
            "access_token": _threescale_token(),
            "metric_name": "requests",
            "period": period,
            "since": since,
        }
        async with httpx.AsyncClient(timeout=STATS_HTTP_TIMEOUT) as client:
            resp = await client.get(url, params=params)
        if resp.status_code != 200:
            log.warning("3scale top_apps returned %d", resp.status_code)
            return []
        payload = resp.json() or {}
        apps = payload.get("applications") or []
        return [
            {
                "application_id": str(a.get("id", "")),
                "name": a.get("name") or "",
                "account": (a.get("account") or {}).get("name", "") if isinstance(a.get("account"), dict) else "",
                "hits": int(a.get("value") or 0),
            }
            for a in apps
        ]

    return await _swr_fetch(cache_key, _do, [])


async def fetch_3scale_applications(
    service_id: Optional[str] = None,
) -> Dict[str, Dict[str, Any]]:
    """Return the full Applications map indexed by ``application_id``.

    ``application_id`` is the OIDC ``client_id`` (hex) that shows up in
    the JWT ``azp`` claim — which is exactly what our Redis counters
    store as the per-client key. Each entry holds the human-readable
    ``name`` and ``account`` so the dashboard can show "product-01"
    instead of "02f8adac".

    Cached for ``STATS_3SCALE_CACHE_SECONDS``. Returns ``{}`` if 3scale
    isn't configured or the call fails (dashboard degrades gracefully).
    """
    if not _threescale_configured():
        return {}
    sid = service_id or _threescale_service_id()
    cache_key = f"apps:{sid}"

    async def _do() -> Dict[str, Dict[str, Any]]:
        url = f"{_threescale_admin_url()}/admin/api/applications.json"
        params = {
            "access_token": _threescale_token(),
            "service_id": sid,
        }
        async with httpx.AsyncClient(timeout=STATS_HTTP_TIMEOUT) as client:
            resp = await client.get(url, params=params)
        if resp.status_code != 200:
            log.warning("3scale applications returned %d", resp.status_code)
            return {}
        payload = resp.json() or {}
        raw = payload.get("applications") or []
        out: Dict[str, Dict[str, Any]] = {}
        for entry in raw:
            app = entry.get("application") if isinstance(entry, dict) else None
            if not isinstance(app, dict):
                continue
            app_id = str(app.get("application_id") or "")
            if not app_id:
                continue
            out[app_id] = {
                "name": app.get("name") or app_id,
                "account_id": str(app.get("user_account_id") or ""),
                "internal_id": str(app.get("id") or ""),
                "state": app.get("state") or "",
            }
        return out

    return await _swr_fetch(cache_key, _do, {})


async def resolve_client_labels(azps: List[str]) -> Dict[str, str]:
    """Return ``{azp: friendly_label}`` for a list of azps.

    Looks up each azp in the 3scale Applications map (API clients with
    hex client_ids). For web users identified by department or "anonymous",
    uses the azp string directly (already human-readable) or a friendly
    fallback.
    """
    if not azps:
        return {}
    app_map = await fetch_3scale_applications()
    out: Dict[str, str] = {}
    for azp in azps:
        if azp == "anonymous":
            out[azp] = "Portal Web"
        else:
            info = app_map.get(azp)
            out[azp] = info["name"] if info and info.get("name") else azp
    return out


async def fetch_3scale_usage_timeseries(
    service_id: Optional[str] = None,
    days: int = 30,
) -> List[Dict[str, Any]]:
    """Daily hits time series for the Product (aggregate of all Apps).

    The 3scale Admin Stats API returns a flat list of integers under
    ``values``, one per bucket in chronological order from
    ``period.since`` to ``period.until``. **Not** a list of
    ``[timestamp, count]`` tuples — that was an earlier wrong
    assumption in this module.

    Returns a list of ``{"date": "YYYY-MM-DD", "hits": int}``. On
    empty/failed calls returns ``[]`` so the frontend degrades
    gracefully. Uses the shared SWR cache so the behavior matches the
    other 3scale fetchers.
    """
    if not _threescale_configured():
        return []
    sid = service_id or _threescale_service_id()
    until = _today_utc()
    since = until - timedelta(days=days - 1)
    cache_key = f"usage:{sid}:{since.date()}:{until.date()}"

    async def _do() -> List[Dict[str, Any]]:
        url = f"{_threescale_admin_url()}/stats/services/{sid}/usage.json"
        params = {
            "access_token": _threescale_token(),
            "metric_name": "requests",
            "granularity": "day",
            "since": since.strftime("%Y-%m-%d 00:00:00"),
            "until": until.strftime("%Y-%m-%d 23:59:59"),
        }
        async with httpx.AsyncClient(timeout=STATS_HTTP_TIMEOUT) as client:
            resp = await client.get(url, params=params)
        if resp.status_code != 200:
            log.warning("3scale usage returned %d", resp.status_code)
            return []
        data = resp.json() or {}
        values = data.get("values") or []
        period = data.get("period") or {}
        start_iso = period.get("since", "")
        # Parse the "since" into a date; fall back to the computed one.
        try:
            period_start = datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            period_start = since
        out: List[Dict[str, Any]] = []
        for i, v in enumerate(values):
            bucket_date = (period_start + timedelta(days=i)).date()
            try:
                hits = int(v)
            except (TypeError, ValueError):
                hits = 0
            out.append({"date": bucket_date.isoformat(), "hits": hits})
        return out

    return await _swr_fetch(cache_key, _do, default=[])


# ---------------------------------------------------------------------------
# Cost estimate (fallback when Azure Cost Management is disabled)
# ---------------------------------------------------------------------------
def estimate_cost_brl(docs_by_schema: Dict[str, int]) -> float:
    """Sum ``qty × preço_por_schema`` using the static price table."""
    total = 0.0
    default = PRICE_TABLE_BRL.get("default", 0.0)
    for schema_name, qty in (docs_by_schema or {}).items():
        price = PRICE_TABLE_BRL.get(schema_name, default)
        total += float(qty) * price
    return round(total, 2)


# ---------------------------------------------------------------------------
# Dashboard payload
# ---------------------------------------------------------------------------
def _suggest_granularity(start: datetime, end: datetime) -> str:
    span = end - start
    if span <= timedelta(hours=48):
        return "hour"
    if span <= timedelta(days=60):
        return "day"
    if span <= timedelta(days=365):
        return "week"
    return "month"


async def build_dashboard_payload(
    preset: str = "30d",
    start: Optional[str] = None,
    end: Optional[str] = None,
    granularity: Optional[str] = None,
    client_filter: Optional[str] = None,
    schema_filter: Optional[str] = None,
    status_filter: Optional[str] = None,
) -> Dict[str, Any]:
    """Assemble the JSON consumed by the /estatisticas frontend.

    Filters
    -------
    - ``preset`` / ``start`` + ``end``: time window
    - ``granularity``: hour|day|week|month (default auto-inferred)
    - ``client_filter``: single azp to restrict counters to
    - ``schema_filter``: single schema name to restrict counters to
    - ``status_filter``: 'done' or 'error' to filter timeseries
    """
    range_start, range_end = resolve_range(preset=preset, start=start, end=end)
    if granularity is None:
        granularity = _suggest_granularity(range_start, range_end)
    if granularity not in VALID_GRANULARITIES:
        raise ValueError(f"granularity must be one of {VALID_GRANULARITIES}")

    # Hot-path cache: TTL ~15s. Dedupes reloads, auto-refresh (30s)
    # and parallel users hitting the same filter combination.
    pkey = _payload_cache_key(
        preset, start, end, granularity,
        client_filter, schema_filter, status_filter,
    )
    cached = _payload_cache_get(pkey)
    if cached is not None:
        return cached

    # Sync Redis I/O offloaded to a worker thread so the async event loop
    # keeps serving other requests (e.g. the concurrent /health and
    # static asset requests the browser fires alongside /api/stats).
    span = range_end - range_start
    prev_end = range_start - timedelta(seconds=1)
    prev_start = prev_end - span

    # Always compute a month-scoped aggregate (no filters) alongside
    # the user-filtered aggregate — needed for Azure cost attribution
    # because Cost Management API only returns the current month total.
    # If the user is filtering by 7d/today/custom, we still need the
    # month numbers to split the month cost proportionally.
    now = _today_utc()
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    month_end = now

    def _compute_redis_side() -> Tuple[Dict[str, Any], List[Dict[str, Any]], Dict[str, Any], List[Dict[str, Any]], Dict[str, List[str]], Dict[str, Any]]:
        a, ts = aggregate_and_timeseries(
            range_start, range_end, granularity,
            client_filter=client_filter,
            schema_filter=schema_filter,
            status_filter=status_filter,
        )
        pa = aggregate_range(
            prev_start, prev_end,
            client_filter=client_filter,
            schema_filter=schema_filter,
            status_filter=status_filter,
        )
        rj = load_recent_jobs(limit=20)
        dm = list_known_dimensions()
        # Month aggregate — no filters, used as the denominator for
        # proportional attribution of Azure cost across clients.
        ma = aggregate_range(month_start, month_end)
        return a, ts, pa, rj, dm, ma

    agg, timeseries, prev_agg, recent_jobs, dims, month_agg = await asyncio.to_thread(_compute_redis_side)
    delta_pct = 0.0
    if prev_agg["total"]:
        delta_pct = 100.0 * (agg["total"] - prev_agg["total"]) / prev_agg["total"]

    success_rate = (100.0 * agg["done"] / agg["total"]) if agg["total"] else 0.0
    estimated_cost = estimate_cost_brl(agg["schemas"])

    # Fetch external sources concurrently: Azure real cost (SWR cached).
    # Top apps now comes from Redis (agg["clients"]) instead of 3scale,
    # so both web UI and API traffic are counted.
    from app.azure_cost import fetch_azure_real_cost_cached
    azure_cost_raw = await fetch_azure_real_cost_cached()

    # Build top_apps from Redis client breakdown (includes web + API).
    top_apps = sorted(
        [
            {"application_id": azp, "name": azp, "docs": count}
            for azp, count in (month_agg["clients"] or {}).items()
            if count > 0
        ],
        key=lambda x: x["docs"],
        reverse=True,
    )[:10]
    if client_filter:
        recent_jobs = [j for j in recent_jobs if j.get("azp") == client_filter]
    if schema_filter:
        recent_jobs = [j for j in recent_jobs if j.get("schema") == schema_filter]
    if status_filter:
        recent_jobs = [j for j in recent_jobs if j.get("status") == status_filter]

    # Resolve azp → friendly name via 3scale Applications lookup
    # (API clients) or direct department name (web users).
    all_azps = list({
        *dims["clients"],
        *agg["clients"].keys(),
        *(a["application_id"] for a in top_apps),
        *(j.get("azp", "") for j in recent_jobs),
    })
    client_labels = await resolve_client_labels([a for a in all_azps if a])

    # Enrich top_apps with resolved labels
    for a in top_apps:
        a["name"] = client_labels.get(a["application_id"], a["application_id"])

    # Enrich recent jobs with friendly name (keep original azp too)
    for j in recent_jobs:
        azp = j.get("azp") or ""
        j["client_name"] = client_labels.get(azp, azp)

    available_clients = [
        {"id": azp, "label": client_labels.get(azp, azp)}
        for azp in dims["clients"]
    ]
    # Sort by label so the dropdown reads naturally
    available_clients.sort(key=lambda c: c["label"].lower())

    # ------------------------------------------------------------------
    # Azure real cost + proportional attribution
    # ------------------------------------------------------------------
    # Attribution policy: proportional to docs processed (Redis counters).
    # Denominator is the full month (no filters) — Cost Management returns
    # month aggregate, so the ratio must be computed on the same window.
    # When the user filters by `client=X`, the KPI shows just that client's
    # slice; otherwise it shows the full total.
    # When preset < 7d, the period note warns that the real cost is still
    # the month aggregate (Azure ingestion delay of 8-24h).
    real_cost: Dict[str, Any] = {
        "total": None,
        "currency": None,
        "source": "disabled",
        "period_warning": None,
        "period_start": None,
        "period_end": None,
        "by_client": [],
    }
    if azure_cost_raw is not None and isinstance(azure_cost_raw, dict):
        cost_total = float(azure_cost_raw.get("total") or 0.0)
        currency = azure_cost_raw.get("currency") or "BRL"
        real_cost["total"] = cost_total
        real_cost["currency"] = currency
        real_cost["source"] = azure_cost_raw.get("source", "azure-cost-mgmt")
        real_cost["period_start"] = azure_cost_raw.get("period_start")
        real_cost["period_end"] = azure_cost_raw.get("period_end")

        # Build per-client breakdown always (for the attribution table),
        # independent of filter state.
        month_client_counts = month_agg["clients"] or {}
        month_total_docs = month_agg["total"] or 0
        breakdown: List[Dict[str, Any]] = []
        for azp, docs in month_client_counts.items():
            share = (docs / month_total_docs) if month_total_docs else 0.0
            breakdown.append({
                "client_id": azp,
                "client_name": client_labels.get(azp, azp),
                "docs_month": docs,
                "share_pct": round(100.0 * share, 2),
                "cost_brl": round(cost_total * share, 2),
            })
        breakdown.sort(key=lambda b: b["cost_brl"], reverse=True)
        real_cost["by_client"] = breakdown

        # Period warning when filter window is shorter than meaningful
        # (Cost Management delay 8-24h makes intra-day numbers unreliable).
        window_days = (range_end - range_start).days
        if window_days < 7:
            real_cost["period_warning"] = (
                "mês corrente — Cost Management tem delay de até 24h"
            )

    # KPI reflects filter selection. When client=X, show only that
    # client's slice (fatia rateada). Otherwise, show the grand total.
    kpi_real_cost_total: Optional[float] = None
    kpi_real_cost_sub: Optional[str] = None
    if real_cost["total"] is not None:
        if client_filter:
            match = next(
                (b for b in real_cost["by_client"] if b["client_id"] == client_filter),
                None,
            )
            if match is not None:
                kpi_real_cost_total = match["cost_brl"]
                kpi_real_cost_sub = (
                    f"{match['client_name']} · {match['share_pct']}% de "
                    f"{real_cost['currency']} {real_cost['total']}"
                )
            else:
                kpi_real_cost_total = 0.0
                kpi_real_cost_sub = f"{client_filter} · sem consumo no mês"
        else:
            kpi_real_cost_total = real_cost["total"]
            kpi_real_cost_sub = f"{real_cost['source']} · mês corrente"

    payload = {
        "generated_at": _today_utc().isoformat(),
        "period": {
            "preset": preset,
            "start": range_start.isoformat(),
            "end": range_end.isoformat(),
            "granularity": granularity,
        },
        "filters": {
            "client": client_filter,
            "schema": schema_filter,
            "status": status_filter,
            "available_clients": available_clients,
            "available_schemas": dims["schemas"],
        },
        "client_labels": client_labels,
        "kpis": {
            "docs_total": agg["total"],
            "docs_done": agg["done"],
            "docs_error": agg["error"],
            "success_rate_pct": round(success_rate, 1),
            "active_clients": len(agg["clients"]),
            "estimated_cost_brl": estimated_cost,
            "real_cost_total": kpi_real_cost_total,
            "real_cost_currency": real_cost["currency"],
            "real_cost_source": real_cost["source"],
            "real_cost_sub": kpi_real_cost_sub,
            "real_cost_period_warning": real_cost["period_warning"],
            "delta_vs_previous_window_pct": round(delta_pct, 1),
            "avg_pdf_kb": round((agg["sum_pdf_bytes"] / agg["total"] / 1024), 1) if agg["total"] else 0,
        },
        "real_cost": real_cost,
        "timeseries": timeseries,
        "top_applications": top_apps,
        "schemas": agg["schemas"],
        "status": {
            "done": agg["done"],
            "error": agg["error"],
        },
        "clients": agg["clients"],
        "recent_jobs": recent_jobs,
        "source": "redis-counters"
                  + ("+3scale" if _threescale_configured() else "")
                  + ("+azure-cost" if real_cost["total"] is not None else ""),
    }
    _payload_cache_set(pkey, payload)
    return payload


# ---------------------------------------------------------------------------
# Observability payload
# ---------------------------------------------------------------------------
async def build_observability_payload(
    preset: str = "month",
    start: Optional[str] = None,
    end: Optional[str] = None,
    client_filter: Optional[str] = None,
    schema_filter: Optional[str] = None,
    status_filter: Optional[str] = None,
) -> Dict[str, Any]:
    """Assemble the JSON consumed by the /observability page.

    Focused on engineering/SRE metrics: latency per client, throughput,
    pipeline performance, error rates, environment config. Supports the
    same filters as the FinOps dashboard.
    """
    now = _today_utc()
    dt_start, dt_end = resolve_range(preset, start, end)
    gran = _suggest_granularity(dt_start, dt_end)

    def _compute():
        agg, ts = aggregate_and_timeseries(
            dt_start, dt_end, gran,
            client_filter=client_filter,
            schema_filter=schema_filter,
            status_filter=status_filter,
        )

        # Complementar com counter mensal quando daily buckets nao cobrem
        # todos os dados (ex: docs gravados antes dos counters diarios
        # existirem). So aplica quando preset=month/prev_month e sem filtros.
        if preset in ("month", "prev_month") and not (client_filter or schema_filter or status_filter):
            month_key = dt_start.strftime("%Y-%m")
            month_raw = load_redis_counters("month", month_key)
            if month_raw["total"] > agg.get("total", 0):
                agg["total"] = month_raw["total"]
                agg["done"] = month_raw["status"].get("done", 0)
                agg["error"] = month_raw["status"].get("error", 0)
                agg["status"] = month_raw["status"]
                agg["schemas"] = month_raw["schema"]
                agg["clients"] = month_raw["azp"]
                agg["azp"] = month_raw["azp"]
                agg["sum_pdf_bytes"] = month_raw["sum_pdf_bytes"]
                agg["sum_duration_ms"] = month_raw.get("sum_duration_ms", 0.0)
                agg["latency_sum"] = month_raw.get("latency_sum", {})
                agg["latency_count"] = month_raw.get("latency_count", {})

        # Latency timeseries: per-client avg latency per bucket
        storage = _storage_period_for(gran)
        bucket_pairs = list(_iter_buckets(dt_start, dt_end, gran))
        bucket_counters = load_redis_counters_bulk(storage, [k for k, _ in bucket_pairs])
        all_clients_set: set = set()
        for bc in bucket_counters:
            for azp in bc.get("latency_count", {}):
                if client_filter and azp != client_filter:
                    continue
                all_clients_set.add(azp)
        # Build per-client series (top 5 by total docs)
        client_doc_totals = {azp: agg.get("azp", {}).get(azp, 0) for azp in all_clients_set}
        top_clients = sorted(client_doc_totals, key=client_doc_totals.get, reverse=True)[:5]
        latency_ts_labels: List[str] = []
        latency_ts_data: Dict[str, List[Optional[float]]] = {c: [] for c in top_clients}
        for (bkey, bdt), bc in zip(bucket_pairs, bucket_counters):
            if gran == "hour":
                latency_ts_labels.append(bdt.strftime("%Y-%m-%dT%H"))
            elif gran == "month":
                latency_ts_labels.append(bdt.strftime("%Y-%m"))
            else:
                latency_ts_labels.append(bdt.strftime("%Y-%m-%d"))
            for azp in top_clients:
                ls = bc.get("latency_sum", {}).get(azp, 0.0)
                lc = bc.get("latency_count", {}).get(azp, 0)
                if lc > 0:
                    latency_ts_data[azp].append(round(ls / lc / 1000, 1))
                else:
                    latency_ts_data[azp].append(None)

        recent = load_recent_jobs(limit=50)
        dims = list_known_dimensions(days=60)

        # Apply filters to recent jobs
        filtered_recent = recent
        if client_filter:
            filtered_recent = [j for j in filtered_recent if j.get("azp") == client_filter]
        if schema_filter:
            filtered_recent = [j for j in filtered_recent if j.get("schema") == schema_filter]
        if status_filter:
            filtered_recent = [j for j in filtered_recent if j.get("status") == status_filter]

        # Latency per client from aggregate counters
        latency_by_client: List[Dict[str, Any]] = []
        for azp in sorted(agg.get("azp", {}).keys()):
            if client_filter and azp != client_filter:
                continue
            lat_sum = agg.get("latency_sum", {}).get(azp, 0.0)
            lat_count = agg.get("latency_count", {}).get(azp, 0)
            avg_ms = round(lat_sum / lat_count, 0) if lat_count else 0
            latency_by_client.append({
                "client_id": azp,
                "docs": agg.get("azp", {}).get(azp, 0),
                "avg_ms": avg_ms,
                "avg_s": round(avg_ms / 1000, 1) if avg_ms else 0,
                "total_ms": round(lat_sum, 0),
                "count": lat_count,
            })

        # Latency from recent jobs (p50/p95/max)
        durations = sorted(
            j["duration_s"] for j in filtered_recent
            if j.get("duration_s") is not None and j["duration_s"] > 0
        )
        p50 = durations[len(durations) // 2] if durations else 0
        p95_idx = int(len(durations) * 0.95)
        p95 = durations[min(p95_idx, len(durations) - 1)] if durations else 0
        p_max = max(durations) if durations else 0

        total = agg.get("total", 0)
        avg_dur_ms = round(agg.get("sum_duration_ms", 0) / total, 0) if total else 0
        avg_pdf_kb = round(agg.get("sum_pdf_bytes", 0) / total / 1024, 1) if total else 0
        done = agg.get("status", {}).get("done", 0)
        errors = agg.get("status", {}).get("error", 0)

        return {
            "agg": agg,
            "ts": ts,
            "recent": filtered_recent,
            "dims": dims,
            "latency_by_client": latency_by_client,
            "durations_percentiles": {
                "p50_s": round(p50, 1),
                "p95_s": round(p95, 1),
                "max_s": round(p_max, 1),
                "sample_size": len(durations),
            },
            "total": total,
            "done": done,
            "errors": errors,
            "avg_dur_ms": avg_dur_ms,
            "avg_pdf_kb": avg_pdf_kb,
            "latency_ts_labels": latency_ts_labels,
            "latency_ts_data": latency_ts_data,
            "latency_ts_clients": top_clients,
        }

    data = await asyncio.to_thread(_compute)

    all_azps = set(c["client_id"] for c in data["latency_by_client"])
    all_azps.update(data["latency_ts_clients"])
    client_labels = await resolve_client_labels(list(all_azps))
    for c in data["latency_by_client"]:
        c["client_name"] = client_labels.get(c["client_id"], c["client_id"])

    # Available dimensions for filter dropdowns
    available_clients = [
        {"id": azp, "label": client_labels.get(azp, azp)}
        for azp in data["dims"]["clients"]
    ]
    available_clients.sort(key=lambda c: c["label"].lower())

    total = data["total"]
    done = data["done"]
    errors = data["errors"]

    return {
        "generated_at": now.isoformat(),
        "period_start": dt_start.isoformat(),
        "period_end": dt_end.isoformat(),
        "preset": preset,
        "filters": {
            "client": client_filter,
            "schema": schema_filter,
            "status": status_filter,
        },
        "kpis": {
            "docs_total": total,
            "docs_done": done,
            "docs_error": errors,
            "success_rate_pct": round(100.0 * done / total, 1) if total else 0,
            "error_rate_pct": round(100.0 * errors / total, 1) if total else 0,
            "avg_duration_s": round(data["avg_dur_ms"] / 1000, 1),
            "avg_pdf_kb": data["avg_pdf_kb"],
            "active_clients": len(data["agg"].get("azp", {})),
            "active_schemas": len(data["agg"].get("schema", {})),
        },
        "latency_by_client": data["latency_by_client"],
        "latency_percentiles": data["durations_percentiles"],
        "latency_timeseries": {
            "labels": data["latency_ts_labels"],
            "datasets": [
                {
                    "client_id": azp,
                    "client_name": client_labels.get(azp, azp),
                    "data": data["latency_ts_data"][azp],
                }
                for azp in data["latency_ts_clients"]
            ],
        },
        "timeseries": data["ts"],
        "schemas": data["agg"].get("schema", {}),
        "status": data["agg"].get("status", {}),
        "recent_jobs": data["recent"][:20],
        "available_clients": available_clients,
        "available_schemas": sorted(data["dims"]["schemas"]),
        "environment": {
            "app_version": os.getenv("APP_VERSION", "dev"),
            "namespace": os.getenv("NAMESPACE", "local-dev"),
            "foundry_models": [m.strip() for m in os.getenv("FOUNDRY_MODELS", "").split(",") if m.strip()],
            "use_doc_intelligence": os.getenv("USE_DOC_INTELLIGENCE", "true").lower() == "true",
            "use_vision_ocr": os.getenv("USE_VISION_OCR", "true").lower() == "true",
            "use_health_analytics": os.getenv("USE_HEALTH_ANALYTICS", "false").lower() == "true",
            "redis_url": os.getenv("REDIS_URL", "redis://localhost:6379").split("@")[-1],
            "threescale_configured": _threescale_configured(),
            "azure_cost_enabled": os.getenv("AZURE_COST_MANAGEMENT_ENABLED", "").lower() in ("true", "1"),
        },
    }


# ---------------------------------------------------------------------------
# Export (CSV / JSON)
# ---------------------------------------------------------------------------
@dataclass
class ExportBundle:
    content: str
    mimetype: str
    filename: str


def _client_label(
    top_apps: List[Dict[str, Any]],
    azp: str,
    app_map: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[str, str]:
    """Best-effort map azp → (name, account).

    Prefers the full Applications map (from ``fetch_3scale_applications``)
    when available; falls back to ``top_apps`` name lookup. For web users
    identified by department or "anonymous", uses friendly labels directly.
    """
    if azp == "anonymous":
        return "Portal Web", ""
    if app_map and azp in app_map:
        return app_map[azp].get("name") or azp, ""
    for app in top_apps or []:
        if azp and (app.get("application_id") == azp or app.get("name") == azp):
            return app.get("name") or azp, app.get("account") or ""
    return azp, ""


async def generate_export(month: Optional[str] = None, fmt: str = "json") -> ExportBundle:
    """Generate the FinOps-friendly export for a given YYYY-MM month."""
    fmt = (fmt or "json").lower()
    if fmt not in ("csv", "json"):
        raise ValueError(f"format must be 'csv' or 'json', got {fmt!r}")
    month = month or _today_utc().strftime("%Y-%m")

    counters = load_redis_counters("month", month)
    app_map = await fetch_3scale_applications()

    # Estimated cost (static formula) is always present.
    total_docs = counters["total"]
    estimated_total = estimate_cost_brl(counters["schema"])

    # Real cost (Azure Cost Management) is only available for the current
    # month and only when the feature flag is on. Past months or disabled
    # integration return None — fields fall back to empty strings in CSV
    # and null in JSON.
    current_month = _today_utc().strftime("%Y-%m")
    azure_cost_raw = None
    if month == current_month:
        from app.azure_cost import fetch_azure_real_cost_cached
        azure_cost_raw = await fetch_azure_real_cost_cached()
    real_total = float(azure_cost_raw["total"]) if azure_cost_raw else None
    currency = azure_cost_raw["currency"] if azure_cost_raw else None

    clients_payload: List[Dict[str, Any]] = []
    for azp, docs in counters["azp"].items():
        name, account = _client_label([], azp, app_map)
        share = (docs / total_docs) if total_docs else 0.0
        # Proporcional por schema (aproximação — Redis não separa schema × azp)
        docs_by_schema = {
            s: round(total * share) if total_docs else 0
            for s, total in counters["schema"].items()
        }
        real_cost_brl = round(real_total * share, 2) if real_total is not None else None
        clients_payload.append({
            "client_id": azp,
            "client_name": name,
            "account": account,
            "docs_total": docs,
            "docs_by_schema": docs_by_schema,
            "share_pct": round(100.0 * share, 2),
            "estimated_cost_brl": estimate_cost_brl(docs_by_schema),
            "real_cost_brl": real_cost_brl,
        })

    source_parts = ["redis-counters"]
    if _threescale_configured():
        source_parts.append("3scale")
    if real_total is not None:
        source_parts.append("azure-cost")
    source = "+".join(source_parts)

    disclaimer = (
        "Estimated cost is volume × static unit price (fórmula estática MVP). "
        "Real cost is from Azure Cost Management (current month only); "
        "per-client attribution is proportional to docs processed — an "
        "approximation because shared resources (DI, Vision, Foundry) cannot "
        "be tagged per consumer."
    )

    if fmt == "json":
        body = {
            "period": month,
            "generated_at": _today_utc().isoformat(),
            "source": source,
            "disclaimer": disclaimer,
            "totals": {
                "docs": total_docs,
                "clients": len(counters["azp"]),
                "estimated_cost_brl": estimated_total,
                "real_cost_brl": real_total,
                "currency": currency,
            },
            "clients": clients_payload,
        }
        return ExportBundle(
            content=json.dumps(body, ensure_ascii=False, indent=2),
            mimetype="application/json",
            filename=f"stats-{month}.json",
        )

    # CSV
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "month", "client_id", "client_name", "account",
        "total_docs", "schema", "docs_by_schema",
        "share_pct",
        "estimated_cost_brl", "real_cost_brl", "currency",
    ])
    for row in clients_payload:
        schemas = row["docs_by_schema"] or {"n/a": row["docs_total"]}
        for schema_name, qty in schemas.items():
            per_row_real = (
                round(row["real_cost_brl"] * (qty / row["docs_total"]), 2)
                if row["real_cost_brl"] is not None and row["docs_total"]
                else ""
            )
            writer.writerow([
                month,
                row["client_id"],
                row["client_name"],
                row["account"],
                row["docs_total"],
                schema_name,
                qty,
                row["share_pct"],
                estimate_cost_brl({schema_name: qty}),
                per_row_real,
                currency or "",
            ])
    writer.writerow([
        "", "TOTAL", "", "", total_docs, "", total_docs, "", "",
        estimated_total,
        real_total if real_total is not None else "",
        currency or "",
    ])
    return ExportBundle(
        content=buf.getvalue(),
        mimetype="text/csv",
        filename=f"stats-{month}.csv",
    )
