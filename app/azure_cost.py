"""Azure Cost Management integration — real cost for the current month.

This module exposes a single narrow contract: ``fetch_azure_real_cost_cached()``
returns the total pretax cost across the configured resource groups for
the current month, or ``None`` when the integration is disabled or failing.

**Scope boundary**: this module only *fetches the total*. Per-client
attribution (proportional split via Redis doc counters) is applied by
``app.stats.build_dashboard_payload``, not here. Separation keeps the
Azure-facing code focused on "talk to the API" and the stats module
focused on "combine sources".

Design decisions (see docs/plans/indexed-wishing-seahorse.md and
ADR-002 §"Estratégia recomendada — 2 fases" for rationale):

1. **Total mensal único.** Azure Cost Management has 8-24h ingestion
   delay. Querying per-day or per-hour is pointless. We always fetch
   the current-month aggregate; the stats layer is responsible for
   correcting the UI when a filter requests a shorter window (by
   showing a "mês corrente — delay 24h" note).

2. **httpx.AsyncClient + DefaultAzureCredential**, not the
   ``azure-mgmt-costmanagement`` SDK. Reasons:
   - Zero new heavy dep (SDK adds ~10MB)
   - Async-native on the hot path (see ADR-003)
   - Token acquisition via ``azure-identity`` is sync but runs via
     ``asyncio.to_thread`` and is cached for 50 minutes (token TTL is 1h)

3. **SWR cache via the existing helper in ``app.stats``.** We reuse
   ``app.stats._swr_fetch`` so the behavior matches the 3scale fetchers —
   one fresh-cached layer (6h default) and a stale-while-refresh layer
   (12h default). Re-query is pointless at a shorter interval because
   Cost Management ingestion itself lags by 8-24h.

4. **In-process circuit breaker.** Three consecutive failures pause the
   integration for 30 minutes, so a flaky API doesn't keep blocking the
   dashboard hot path. When tripped, ``fetch_azure_real_cost_cached()``
   returns ``None`` with ``source="unavailable"``.

5. **Graceful degradation.** When disabled or failing, the function
   returns ``None`` — never raises to the caller. The dashboard
   interprets ``None`` as "hide the real-cost KPI, keep the estimate".
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import httpx

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Config (env-driven)
# ---------------------------------------------------------------------------
AZURE_COST_MANAGEMENT_ENABLED = (
    os.getenv("AZURE_COST_MANAGEMENT_ENABLED", "").strip().lower() in ("true", "1", "yes")
)
AZURE_SUBSCRIPTION_ID = os.getenv("AZURE_SUBSCRIPTION_ID", "").strip()
AZURE_COST_RESOURCE_GROUPS = [
    g.strip() for g in os.getenv("AZURE_COST_RESOURCE_GROUPS", "").split(",") if g.strip()
]
AZURE_COST_CACHE_SECONDS = int(os.getenv("AZURE_COST_CACHE_SECONDS", "21600"))  # 6h
AZURE_COST_STALE_SECONDS = int(os.getenv("AZURE_COST_STALE_SECONDS", "43200"))  # 12h
AZURE_COST_API_VERSION = "2025-03-01"
AZURE_COST_HTTP_TIMEOUT = float(os.getenv("AZURE_COST_HTTP_TIMEOUT", "10.0"))

# Token cache: Azure management tokens expire in 1h, cache for 50min
_TOKEN_CACHE_SECONDS = 50 * 60

# Circuit breaker: after N consecutive failures, pause for T seconds
_CIRCUIT_FAILURE_THRESHOLD = 3
_CIRCUIT_PAUSE_SECONDS = 30 * 60


# ---------------------------------------------------------------------------
# Token cache (in-process)
# ---------------------------------------------------------------------------
_token_cache: Dict[str, Any] = {"token": None, "expires_at": 0.0}


def _reset_caches_for_tests() -> None:
    """Wipe all module-level state. Called by the test fixture."""
    _token_cache["token"] = None
    _token_cache["expires_at"] = 0.0
    _circuit_state["failures"] = 0
    _circuit_state["opened_at"] = 0.0


def _get_management_token_sync() -> Optional[str]:
    """Fetch an Azure Resource Manager bearer token.

    Sync on purpose — called from ``asyncio.to_thread``. azure-identity
    is sync-only, so this is the correct boundary. Caches the token
    in-process for ``_TOKEN_CACHE_SECONDS`` (50 min) to avoid hammering
    IMDS / the credential chain on every dashboard render.

    Returns ``None`` on any failure so the caller can cleanly degrade.
    """
    now = time.time()
    if _token_cache["token"] is not None and now < _token_cache["expires_at"]:
        return _token_cache["token"]

    try:
        from azure.identity import DefaultAzureCredential

        credential = DefaultAzureCredential()
        token = credential.get_token("https://management.azure.com/.default")
    except Exception as e:  # noqa: BLE001
        log.warning("azure-identity token fetch failed: %s", e)
        return None

    _token_cache["token"] = token.token
    _token_cache["expires_at"] = now + _TOKEN_CACHE_SECONDS
    return token.token


# ---------------------------------------------------------------------------
# Circuit breaker
# ---------------------------------------------------------------------------
_circuit_state: Dict[str, float] = {"failures": 0, "opened_at": 0.0}


def _circuit_is_open() -> bool:
    if _circuit_state["failures"] < _CIRCUIT_FAILURE_THRESHOLD:
        return False
    if time.time() - _circuit_state["opened_at"] >= _CIRCUIT_PAUSE_SECONDS:
        # Cool-down passed — reset and allow a retry
        _circuit_state["failures"] = 0
        _circuit_state["opened_at"] = 0.0
        return False
    return True


def _circuit_record_failure() -> None:
    _circuit_state["failures"] += 1
    if _circuit_state["failures"] >= _CIRCUIT_FAILURE_THRESHOLD:
        _circuit_state["opened_at"] = time.time()
        log.warning(
            "azure cost circuit breaker opened after %d failures; pausing %ds",
            _CIRCUIT_FAILURE_THRESHOLD, _CIRCUIT_PAUSE_SECONDS,
        )


def _circuit_record_success() -> None:
    _circuit_state["failures"] = 0
    _circuit_state["opened_at"] = 0.0


# ---------------------------------------------------------------------------
# Cost Management REST call
# ---------------------------------------------------------------------------
def _month_range(now: Optional[datetime] = None) -> tuple[datetime, datetime]:
    """Return (first_of_month, last_second_of_month) in UTC."""
    now = now or datetime.now(timezone.utc)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    # Roll to first of next month, then subtract a second
    if start.month == 12:
        next_month = start.replace(year=start.year + 1, month=1)
    else:
        next_month = start.replace(month=start.month + 1)
    end = next_month - timedelta(seconds=1)
    return start, end


def _build_query_body(start: datetime, end: datetime) -> Dict[str, Any]:
    """Cost Management query body for an aggregate (single-row) pretax cost.

    ``granularity=None`` collapses the window into one row. Scope filter
    by resource group is applied server-side when ``AZURE_COST_RESOURCE_GROUPS``
    is set.
    """
    body: Dict[str, Any] = {
        "type": "ActualCost",
        "timeframe": "Custom",
        "timePeriod": {
            "from": start.strftime("%Y-%m-%dT00:00:00+00:00"),
            "to": end.strftime("%Y-%m-%dT23:59:59+00:00"),
        },
        "dataset": {
            "granularity": "None",
            "aggregation": {
                "totalCost": {"name": "PreTaxCost", "function": "Sum"}
            },
        },
    }
    if AZURE_COST_RESOURCE_GROUPS:
        body["dataset"]["filter"] = {
            "dimensions": {
                "name": "ResourceGroup",
                "operator": "In",
                "values": AZURE_COST_RESOURCE_GROUPS,
            }
        }
    return body


def _parse_cost_response(payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Extract (total, currency) from the Cost Management response.

    Expected shape (abbreviated):
        {"properties": {
            "columns": [{"name": "PreTaxCost"}, {"name": "Currency"}],
            "rows": [[123.45, "BRL"]]
        }}

    With ``granularity=None`` there's a single row. Returns ``None`` if
    the response is malformed.
    """
    try:
        props = payload.get("properties") or payload
        columns: List[Dict[str, Any]] = props.get("columns") or []
        rows: List[List[Any]] = props.get("rows") or []
        if not rows:
            # Empty result = no cost yet this month (new subscription, early day)
            return {"total": 0.0, "currency": "BRL", "rows_count": 0}
        col_names = [c.get("name") for c in columns]
        cost_idx = col_names.index("PreTaxCost") if "PreTaxCost" in col_names else 0
        currency_idx = col_names.index("Currency") if "Currency" in col_names else None
        # Sum across rows (should be 1 row with granularity=None)
        total = sum(float(row[cost_idx]) for row in rows if row and row[cost_idx] is not None)
        currency = str(rows[0][currency_idx]) if currency_idx is not None else "BRL"
        return {"total": round(total, 2), "currency": currency, "rows_count": len(rows)}
    except (KeyError, ValueError, TypeError, IndexError) as e:
        log.warning("failed to parse Cost Management response: %s", e)
        return None


async def _query_cost_management() -> Optional[Dict[str, Any]]:
    """Perform one Cost Management query for the current month.

    Returns ``None`` on any error. Manages the token cache and the
    circuit breaker. Called only from ``fetch_azure_real_cost_cached``
    inside the SWR wrapper.
    """
    if not AZURE_COST_MANAGEMENT_ENABLED:
        return None
    if not AZURE_SUBSCRIPTION_ID:
        log.warning("AZURE_COST_MANAGEMENT_ENABLED=true but AZURE_SUBSCRIPTION_ID empty")
        return None
    if _circuit_is_open():
        return None

    token = await asyncio.to_thread(_get_management_token_sync)
    if not token:
        _circuit_record_failure()
        return None

    start, end = _month_range()
    url = (
        f"https://management.azure.com/subscriptions/{AZURE_SUBSCRIPTION_ID}"
        f"/providers/Microsoft.CostManagement/query"
    )
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    body = _build_query_body(start, end)

    try:
        async with httpx.AsyncClient(timeout=AZURE_COST_HTTP_TIMEOUT) as client:
            resp = await client.post(
                url,
                params={"api-version": AZURE_COST_API_VERSION},
                headers=headers,
                json=body,
            )
    except Exception as e:  # noqa: BLE001
        log.warning("Cost Management HTTP call failed: %s", e)
        _circuit_record_failure()
        return None

    if resp.status_code != 200:
        log.warning(
            "Cost Management returned %d: %s",
            resp.status_code, resp.text[:300],
        )
        _circuit_record_failure()
        return None

    parsed = _parse_cost_response(resp.json())
    if parsed is None:
        _circuit_record_failure()
        return None

    _circuit_record_success()
    parsed["period_start"] = start.date().isoformat()
    parsed["period_end"] = end.date().isoformat()
    return parsed


# ---------------------------------------------------------------------------
# Public API — SWR-cached wrapper
# ---------------------------------------------------------------------------
async def fetch_azure_real_cost_cached() -> Optional[Dict[str, Any]]:
    """Return the current-month Azure cost, served from SWR cache.

    The dashboard calls this once per ``build_dashboard_payload``. It:
    - returns ``None`` immediately when ``AZURE_COST_MANAGEMENT_ENABLED``
      is false or the circuit breaker is open
    - returns a cached fresh value (< 6h) synchronously
    - returns a cached stale value (6-12h) and kicks off a background
      refresh via ``app.stats._swr_fetch``
    - blocks on a cold fetch only on the very first call after pod startup

    Return shape when available::

        {
            "total": 42.37,
            "currency": "BRL",
            "rows_count": 1,
            "period_start": "2026-04-01",
            "period_end": "2026-04-30",
            "source": "azure-cost-mgmt" | "stale" | "unavailable"
        }

    The ``source`` field is added by the caller (``app.stats``) based on
    whether the value came from a fresh or stale cache hit. This
    function itself returns ``source="azure-cost-mgmt"`` on a fresh
    live fetch.
    """
    if not AZURE_COST_MANAGEMENT_ENABLED or not AZURE_SUBSCRIPTION_ID:
        return None

    # Reuse the SWR helper from app.stats so the caching behavior and
    # single-flight refresh match the 3scale fetchers. Lazy-import to
    # avoid circular dep (app.stats imports this module).
    from app import stats

    cache_key = f"azure_cost:{AZURE_SUBSCRIPTION_ID}:month"

    async def _do() -> Dict[str, Any]:
        """Wrapper that raises on failure.

        Raising is intentional: ``_swr_fetch`` caches whatever the
        fetcher returns. If we let it cache ``None`` on failure, the
        next call would serve the cached ``None`` without re-entering
        ``_query_cost_management``, which means the circuit breaker
        would never tick beyond 1. Raising routes us to the SWR
        ``except`` branch, which returns the ``default`` (None) without
        caching — so the next call re-tries and the circuit can open.
        """
        result = await _query_cost_management()
        if result is None:
            raise RuntimeError("azure cost management query failed")
        result.setdefault("source", "azure-cost-mgmt")
        return result

    # _swr_fetch returns `default` when the fetcher raises and no stale
    # value exists. The caller interprets None as "unavailable".
    value = await stats._swr_fetch(cache_key, _do, default=None)  # noqa: SLF001
    return value
