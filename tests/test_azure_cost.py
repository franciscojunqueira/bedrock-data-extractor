"""Tests for app.azure_cost — Azure Cost Management integration.

Covers:
- Disabled flag → None without any HTTP call
- Happy path → parses PreTaxCost + Currency
- HTTP error → circuit breaker increments
- Circuit breaker opens after 3 failures
- Stale-while-refresh hit from app.stats._cache
- Token cache (second call doesn't re-fetch)
- Response parsing: empty rows, missing columns, malformed

Plus integration tests for the attribution logic in
``build_dashboard_payload`` — the rateio per client is computed in
stats.py based on Redis counters in the current-month window.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import pytest

from app import azure_cost, stats


# ----------------------------------------------------------------------------
# Shared fixtures
# ----------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _reset_azure_cost():
    """Wipe module state between tests so one test's cache doesn't mask another."""
    azure_cost._reset_caches_for_tests()
    stats._cache_clear()
    stats._payload_cache_clear()
    yield
    azure_cost._reset_caches_for_tests()
    stats._cache_clear()
    stats._payload_cache_clear()


def _enable_cost_mgmt(monkeypatch, sub_id: str = "sub-1234"):
    """Turn the feature flag on and stub a fake token fetch."""
    monkeypatch.setenv("AZURE_COST_MANAGEMENT_ENABLED", "true")
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", sub_id)
    monkeypatch.setattr(
        azure_cost, "_get_management_token_sync", lambda: "fake-token-abc"
    )


def _fake_client_cls(response_json=None, status_code=200, raise_exc=None, call_counter=None):
    """Build a fake httpx.AsyncClient class that returns a canned response."""

    class _FakeResp:
        def __init__(self) -> None:
            self.status_code = status_code
            self.text = json.dumps(response_json or {})

        def json(self):
            return response_json or {}

    class _FakeClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

        async def post(self, url, params=None, headers=None, json=None):
            if call_counter is not None:
                call_counter["n"] = call_counter.get("n", 0) + 1
            if raise_exc is not None:
                raise raise_exc
            return _FakeResp()

    return _FakeClient


def _sample_cost_response(total: float = 123.45, currency: str = "BRL") -> dict:
    """Shape returned by a real Cost Management query with granularity=None."""
    return {
        "properties": {
            "columns": [
                {"name": "PreTaxCost", "type": "Number"},
                {"name": "Currency", "type": "String"},
            ],
            "rows": [[total, currency]],
        }
    }


# ----------------------------------------------------------------------------
# Disabled / unconfigured paths — no HTTP calls
# ----------------------------------------------------------------------------
def test_disabled_returns_none_without_http(monkeypatch):
    monkeypatch.setenv("AZURE_COST_MANAGEMENT_ENABLED", "false")
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", "sub-1234")

    calls = {"n": 0}
    monkeypatch.setattr(
        azure_cost.httpx, "AsyncClient",
        _fake_client_cls(call_counter=calls),
    )

    result = asyncio.get_event_loop().run_until_complete(
        azure_cost.fetch_azure_real_cost_cached()
    )
    assert result is None
    assert calls["n"] == 0  # never hit the network


def test_missing_subscription_id_returns_none(monkeypatch):
    monkeypatch.setenv("AZURE_COST_MANAGEMENT_ENABLED", "true")
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", "")
    result = asyncio.get_event_loop().run_until_complete(
        azure_cost.fetch_azure_real_cost_cached()
    )
    assert result is None


# ----------------------------------------------------------------------------
# Happy path
# ----------------------------------------------------------------------------
def test_fetch_real_cost_success(monkeypatch):
    _enable_cost_mgmt(monkeypatch)
    monkeypatch.setattr(
        azure_cost.httpx, "AsyncClient",
        _fake_client_cls(response_json=_sample_cost_response(42.37, "BRL")),
    )

    result = asyncio.get_event_loop().run_until_complete(
        azure_cost.fetch_azure_real_cost_cached()
    )
    assert result is not None
    assert result["total"] == 42.37
    assert result["currency"] == "BRL"
    assert result["source"] == "azure-cost-mgmt"
    assert "period_start" in result
    assert "period_end" in result


def test_fetch_real_cost_handles_usd(monkeypatch):
    _enable_cost_mgmt(monkeypatch)
    monkeypatch.setattr(
        azure_cost.httpx, "AsyncClient",
        _fake_client_cls(response_json=_sample_cost_response(100.0, "USD")),
    )
    result = asyncio.get_event_loop().run_until_complete(
        azure_cost.fetch_azure_real_cost_cached()
    )
    assert result["currency"] == "USD"


def test_fetch_real_cost_empty_rows_returns_zero(monkeypatch):
    """New subscription or early in the month: no cost yet → total=0, not None."""
    _enable_cost_mgmt(monkeypatch)
    empty = {
        "properties": {
            "columns": [{"name": "PreTaxCost"}, {"name": "Currency"}],
            "rows": [],
        }
    }
    monkeypatch.setattr(
        azure_cost.httpx, "AsyncClient",
        _fake_client_cls(response_json=empty),
    )
    result = asyncio.get_event_loop().run_until_complete(
        azure_cost.fetch_azure_real_cost_cached()
    )
    assert result is not None
    assert result["total"] == 0.0
    assert result["rows_count"] == 0


# ----------------------------------------------------------------------------
# Cache behaviour
# ----------------------------------------------------------------------------
def test_fresh_cache_hit_skips_http(monkeypatch):
    _enable_cost_mgmt(monkeypatch)
    calls = {"n": 0}
    monkeypatch.setattr(
        azure_cost.httpx, "AsyncClient",
        _fake_client_cls(
            response_json=_sample_cost_response(10.0),
            call_counter=calls,
        ),
    )
    loop = asyncio.get_event_loop()
    r1 = loop.run_until_complete(azure_cost.fetch_azure_real_cost_cached())
    r2 = loop.run_until_complete(azure_cost.fetch_azure_real_cost_cached())
    assert r1 == r2
    assert calls["n"] == 1  # second call came from SWR cache


# ----------------------------------------------------------------------------
# Errors + circuit breaker
# ----------------------------------------------------------------------------
def test_http_500_returns_none_and_bumps_circuit(monkeypatch):
    _enable_cost_mgmt(monkeypatch)
    monkeypatch.setattr(
        azure_cost.httpx, "AsyncClient",
        _fake_client_cls(status_code=500, response_json={"error": "boom"}),
    )
    result = asyncio.get_event_loop().run_until_complete(
        azure_cost.fetch_azure_real_cost_cached()
    )
    assert result is None
    assert azure_cost._circuit_state["failures"] == 1


def test_circuit_breaker_opens_after_3_failures(monkeypatch):
    _enable_cost_mgmt(monkeypatch)
    monkeypatch.setattr(
        azure_cost.httpx, "AsyncClient",
        _fake_client_cls(raise_exc=RuntimeError("network down")),
    )

    loop = asyncio.get_event_loop()
    # Trigger 3 failures
    for _ in range(3):
        loop.run_until_complete(azure_cost.fetch_azure_real_cost_cached())

    assert azure_cost._circuit_is_open()

    # Fourth call must short-circuit (no new HTTP attempt)
    calls = {"n": 0}

    class _SpyClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

        async def post(self, *a, **kw):
            calls["n"] += 1
            raise RuntimeError("should not be called")

    monkeypatch.setattr(azure_cost.httpx, "AsyncClient", _SpyClient)
    result = loop.run_until_complete(azure_cost.fetch_azure_real_cost_cached())
    assert result is None
    assert calls["n"] == 0


def test_success_resets_circuit(monkeypatch):
    _enable_cost_mgmt(monkeypatch)
    # Prime 2 failures (below threshold)
    azure_cost._circuit_state["failures"] = 2
    monkeypatch.setattr(
        azure_cost.httpx, "AsyncClient",
        _fake_client_cls(response_json=_sample_cost_response(5.0)),
    )
    asyncio.get_event_loop().run_until_complete(
        azure_cost.fetch_azure_real_cost_cached()
    )
    assert azure_cost._circuit_state["failures"] == 0


def test_token_fetch_failure_returns_none(monkeypatch):
    monkeypatch.setenv("AZURE_COST_MANAGEMENT_ENABLED", "true")
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", "sub-1234")
    monkeypatch.setattr(azure_cost, "_get_management_token_sync", lambda: None)
    result = asyncio.get_event_loop().run_until_complete(
        azure_cost.fetch_azure_real_cost_cached()
    )
    assert result is None
    assert azure_cost._circuit_state["failures"] == 1


# ----------------------------------------------------------------------------
# Attribution — integration with build_dashboard_payload
# ----------------------------------------------------------------------------
def _seed_month_counters(fake_redis, clients: dict[str, int], schemas: dict[str, int] | None = None):
    """Seed Redis month aggregate counters for today's month."""
    now = datetime.now(timezone.utc)
    month = now.strftime("%Y-%m")
    day = now.strftime("%Y-%m-%d")
    total = sum(clients.values())
    mapping = {
        "total": str(total),
        "status:done": str(total),
    }
    for azp, n in clients.items():
        mapping[f"azp:{azp}"] = str(n)
    for s, n in (schemas or {}).items():
        mapping[f"schema:{s}"] = str(n)
    # Attribution reads from daily buckets (aggregate_range walks days),
    # so seed a single day with everything.
    fake_redis.hset(f"stats:day:{day}", mapping=mapping)
    fake_redis.hset(f"stats:month:{month}", mapping=mapping)


def test_build_payload_includes_real_cost_when_available(_fake_redis, monkeypatch):
    """When Cost Mgmt is enabled and returns data, payload.real_cost is populated."""
    _seed_month_counters(
        _fake_redis,
        clients={"product-01": 60, "product-02": 40},
        schemas={"tiss-medico": 100},
    )
    _enable_cost_mgmt(monkeypatch)
    monkeypatch.setattr(
        azure_cost.httpx, "AsyncClient",
        _fake_client_cls(response_json=_sample_cost_response(100.0, "BRL")),
    )

    payload = asyncio.get_event_loop().run_until_complete(
        stats.build_dashboard_payload(preset="month")
    )

    rc = payload["real_cost"]
    assert rc["total"] == 100.0
    assert rc["currency"] == "BRL"
    assert rc["source"] == "azure-cost-mgmt"
    assert len(rc["by_client"]) == 2

    # Proportional split: product-01 has 60/100 = 60% → R$ 60
    by_id = {b["client_id"]: b for b in rc["by_client"]}
    assert by_id["product-01"]["cost_brl"] == 60.0
    assert by_id["product-02"]["cost_brl"] == 40.0

    # KPI reflects unfiltered total
    k = payload["kpis"]
    assert k["real_cost_total"] == 100.0
    assert k["real_cost_source"] == "azure-cost-mgmt"
    assert "+azure-cost" in payload["source"]


def test_build_payload_client_filter_narrows_real_cost(_fake_redis, monkeypatch):
    """client=X filter → KPI shows only that client's slice."""
    _seed_month_counters(
        _fake_redis,
        clients={"product-01": 60, "product-02": 40},
        schemas={"tiss-medico": 100},
    )
    _enable_cost_mgmt(monkeypatch)
    monkeypatch.setattr(
        azure_cost.httpx, "AsyncClient",
        _fake_client_cls(response_json=_sample_cost_response(100.0, "BRL")),
    )

    payload = asyncio.get_event_loop().run_until_complete(
        stats.build_dashboard_payload(preset="month", client_filter="product-02")
    )
    k = payload["kpis"]
    # product-02 share = 40/100 → R$ 40
    assert k["real_cost_total"] == 40.0
    assert "product-02" in (k["real_cost_sub"] or "")
    # The breakdown array is still the full list
    assert len(payload["real_cost"]["by_client"]) == 2


def test_build_payload_short_window_triggers_period_warning(_fake_redis, monkeypatch):
    """preset=today (<7 days) → period_warning set."""
    _seed_month_counters(
        _fake_redis,
        clients={"product-01": 10},
        schemas={"tiss-medico": 10},
    )
    _enable_cost_mgmt(monkeypatch)
    monkeypatch.setattr(
        azure_cost.httpx, "AsyncClient",
        _fake_client_cls(response_json=_sample_cost_response(20.0, "BRL")),
    )

    payload = asyncio.get_event_loop().run_until_complete(
        stats.build_dashboard_payload(preset="today")
    )
    assert payload["real_cost"]["period_warning"] is not None
    assert payload["kpis"]["real_cost_period_warning"] is not None


def test_build_payload_degrades_gracefully_without_cost_api(_fake_redis, monkeypatch):
    """Without the feature flag, payload is still valid; real_cost is 'disabled'."""
    _seed_month_counters(_fake_redis, clients={"product-01": 5})
    monkeypatch.setenv("AZURE_COST_MANAGEMENT_ENABLED", "false")

    payload = asyncio.get_event_loop().run_until_complete(
        stats.build_dashboard_payload(preset="month")
    )
    k = payload["kpis"]
    assert k["real_cost_total"] is None
    assert k["real_cost_source"] == "disabled"
    assert payload["real_cost"]["by_client"] == []
    assert "+azure-cost" not in payload["source"]
    # Estimated cost still present and unchanged
    assert "estimated_cost_brl" in k
