"""Testes do modulo app.stats — counters Redis, estimativa, export, 3scale."""
from __future__ import annotations

import asyncio
import csv
import io
import json
from datetime import datetime, timezone

import pytest

from app import jobs, stats


# ----------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------
def _seed_counters(fake_redis):
    """Popula counters simulando alguns jobs finalizados."""
    now = datetime.now(timezone.utc)
    day = now.strftime("%Y-%m-%d")
    month = now.strftime("%Y-%m")
    for key in (f"stats:day:{day}", f"stats:month:{month}"):
        fake_redis.hset(key, mapping={
            "total": "10",
            "status:done": "9",
            "status:error": "1",
            "schema:tiss-medico": "7",
            "schema:laudo-simples": "3",
            "azp:document-extractor-api": "6",
            "azp:02f8adac": "4",
            "sum_pdf_bytes": "1048576.0",
        })
    return day, month


@pytest.fixture(autouse=True)
def _reset_stats_cache():
    stats._cache_clear()
    stats._payload_cache_clear()
    yield
    stats._cache_clear()
    stats._payload_cache_clear()


# ----------------------------------------------------------------------------
# _increment_stats (em app.jobs)
# ----------------------------------------------------------------------------
def test_increment_stats_updates_all_counters(_fake_redis):
    state = jobs.JobState(
        job_id="j_test",
        status=jobs.STATUS_DONE,
        progress="done",
        schema="tiss-medico",
        azp="document-extractor-api",
        created_at=jobs._now_iso(),
        updated_at=jobs._now_iso(),
        pdf_key="k",
        pdf_size=2048,
        callback_status=jobs.CALLBACK_SKIPPED,
        callback_attempts=0,
    )
    jobs._increment_stats(state)

    now = datetime.now(timezone.utc)
    day = now.strftime("%Y-%m-%d")
    month = now.strftime("%Y-%m")

    day_hash = _fake_redis.hgetall(f"stats:day:{day}")
    assert day_hash["total"] == "1"
    assert day_hash["status:done"] == "1"
    assert day_hash["schema:tiss-medico"] == "1"
    assert day_hash["azp:document-extractor-api"] == "1"
    assert float(day_hash["sum_pdf_bytes"]) == 2048.0

    month_hash = _fake_redis.hgetall(f"stats:month:{month}")
    assert month_hash["total"] == "1"


def test_increment_stats_error_status(_fake_redis):
    state = jobs.JobState(
        job_id="j_err",
        status=jobs.STATUS_ERROR,
        progress="",
        schema="tiss-medico",
        azp="abc",
        created_at=jobs._now_iso(),
        updated_at=jobs._now_iso(),
        pdf_key="k",
        pdf_size=0,
        callback_status=jobs.CALLBACK_SKIPPED,
        callback_attempts=0,
        error="boom",
    )
    jobs._increment_stats(state)
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    assert _fake_redis.hget(f"stats:day:{day}", "status:error") == "1"


# ----------------------------------------------------------------------------
# load_redis_counters + timeseries
# ----------------------------------------------------------------------------
def test_load_redis_counters_day_and_month(_fake_redis):
    day, month = _seed_counters(_fake_redis)

    counters_day = stats.load_redis_counters("day", day)
    assert counters_day["total"] == 10
    assert counters_day["status"]["done"] == 9
    assert counters_day["status"]["error"] == 1
    assert counters_day["schema"]["tiss-medico"] == 7
    assert counters_day["azp"]["document-extractor-api"] == 6
    assert counters_day["sum_pdf_bytes"] == 1048576.0

    counters_month = stats.load_redis_counters("month", month)
    assert counters_month["total"] == 10


def test_load_redis_counters_invalid_period():
    with pytest.raises(ValueError):
        stats.load_redis_counters("year", "2026")


def test_load_redis_counters_missing_key_returns_zeros(_fake_redis):
    c = stats.load_redis_counters("day", "1900-01-01")
    assert c["total"] == 0
    assert c["schema"] == {}


def test_load_timeseries_returns_30_days(_fake_redis):
    day, _ = _seed_counters(_fake_redis)
    ts = stats.load_timeseries(days=30)
    assert len(ts) == 30
    # Today should be the last entry and contain the seeded counters
    assert ts[-1]["date"] == day
    assert ts[-1]["total"] == 10
    assert ts[-1]["done"] == 9
    assert ts[-1]["error"] == 1


# ----------------------------------------------------------------------------
# estimate_cost_brl
# ----------------------------------------------------------------------------
def test_estimate_cost_brl_uses_known_prices():
    cost = stats.estimate_cost_brl({"tiss-medico": 100, "laudo-simples": 50})
    # 100 * 0.055 + 50 * 0.038 = 5.5 + 1.9 = 7.4
    assert cost == pytest.approx(7.4, abs=0.01)


def test_estimate_cost_brl_falls_back_to_default():
    cost = stats.estimate_cost_brl({"desconhecido": 10})
    # default = 0.050
    assert cost == pytest.approx(0.5, abs=0.01)


def test_estimate_cost_brl_empty():
    assert stats.estimate_cost_brl({}) == 0.0


# ----------------------------------------------------------------------------
# build_dashboard_payload
# ----------------------------------------------------------------------------
def test_build_dashboard_payload_shape(_fake_redis):
    _seed_counters(_fake_redis)
    payload = asyncio.get_event_loop().run_until_complete(
        stats.build_dashboard_payload(preset="30d")
    )
    assert "kpis" in payload
    k = payload["kpis"]
    assert k["docs_total"] == 10
    assert k["success_rate_pct"] == pytest.approx(90.0, abs=0.1)
    assert k["active_clients"] == 2
    assert k["estimated_cost_brl"] > 0
    # 30d preset ⇒ 30 daily buckets
    assert len(payload["timeseries"]) == 30
    assert payload["schemas"]["tiss-medico"] == 7
    assert payload["status"]["done"] == 9
    assert "recent_jobs" in payload
    assert payload["period"]["granularity"] == "day"
    assert "available_clients" in payload["filters"]
    # available_clients é uma lista de {id, label}
    clients = payload["filters"]["available_clients"]
    assert isinstance(clients, list)
    assert all(isinstance(c, dict) and "id" in c and "label" in c for c in clients)
    # Sem 3scale configurado, label cai de volta pro azp
    labels = {c["id"]: c["label"] for c in clients}
    assert labels["document-extractor-api"] == "document-extractor-api"
    assert labels["02f8adac"] == "02f8adac"
    # client_labels também presente
    assert payload["client_labels"]["document-extractor-api"] == "document-extractor-api"


# ----------------------------------------------------------------------------
# Filters
# ----------------------------------------------------------------------------
def test_resolve_range_presets():
    s, e = stats.resolve_range("today")
    assert s <= e
    assert s.hour == 0 and s.minute == 0
    s2, e2 = stats.resolve_range("7d")
    assert (e2 - s2).days >= 6
    s3, e3 = stats.resolve_range("prev_month")
    assert s3.day == 1
    assert e3 < stats._today_utc().replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def test_resolve_range_custom():
    s, e = stats.resolve_range("custom", start="2026-04-01", end="2026-04-05")
    assert s.strftime("%Y-%m-%d") == "2026-04-01"
    assert e.strftime("%Y-%m-%d") == "2026-04-05"
    assert e.hour == 23


def test_resolve_range_custom_requires_dates():
    with pytest.raises(ValueError):
        stats.resolve_range("custom")


def test_resolve_range_unknown_preset():
    with pytest.raises(ValueError):
        stats.resolve_range("forever")


def test_build_payload_with_client_filter(_fake_redis):
    _seed_counters(_fake_redis)
    payload = asyncio.get_event_loop().run_until_complete(
        stats.build_dashboard_payload(preset="30d", client_filter="document-extractor-api")
    )
    # Client has 6 jobs in the seeded month
    assert payload["kpis"]["docs_total"] == 6
    assert payload["filters"]["client"] == "document-extractor-api"


def test_build_payload_with_schema_filter(_fake_redis):
    _seed_counters(_fake_redis)
    payload = asyncio.get_event_loop().run_until_complete(
        stats.build_dashboard_payload(preset="30d", schema_filter="tiss-medico")
    )
    # Schema has 7 jobs
    assert payload["kpis"]["docs_total"] == 7


def test_build_payload_status_done_filter(_fake_redis):
    _seed_counters(_fake_redis)
    payload = asyncio.get_event_loop().run_until_complete(
        stats.build_dashboard_payload(preset="30d", status_filter="done")
    )
    assert payload["kpis"]["docs_total"] == 9  # 9 done
    assert payload["kpis"]["docs_error"] == 0


def test_build_payload_hour_granularity_today(_fake_redis):
    now = datetime.now(timezone.utc)
    hour_key = now.strftime("%Y-%m-%dT%H")
    _fake_redis.hset(f"stats:hour:{hour_key}", mapping={
        "total": "3", "status:done": "3", "schema:tiss-medico": "3",
    })
    payload = asyncio.get_event_loop().run_until_complete(
        stats.build_dashboard_payload(preset="today", granularity="hour")
    )
    assert payload["period"]["granularity"] == "hour"
    # Timeseries must contain at least the current hour bucket with 3 done
    bucket = [b for b in payload["timeseries"] if b["date"] == hour_key]
    assert bucket and bucket[0]["done"] == 3


def test_build_payload_invalid_granularity(_fake_redis):
    with pytest.raises(ValueError):
        asyncio.get_event_loop().run_until_complete(
            stats.build_dashboard_payload(preset="30d", granularity="decade")
        )


def test_list_known_dimensions(_fake_redis):
    _seed_counters(_fake_redis)
    dims = stats.list_known_dimensions(days=7)
    assert "document-extractor-api" in dims["clients"]
    assert "tiss-medico" in dims["schemas"]


# ----------------------------------------------------------------------------
# generate_export
# ----------------------------------------------------------------------------
def test_generate_export_json_format(_fake_redis):
    _seed_counters(_fake_redis)
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    bundle = asyncio.get_event_loop().run_until_complete(
        stats.generate_export(month=month, fmt="json")
    )
    assert bundle.mimetype == "application/json"
    assert bundle.filename == f"stats-{month}.json"
    data = json.loads(bundle.content)
    assert data["period"] == month
    assert data["totals"]["docs"] == 10
    assert data["totals"]["clients"] == 2
    assert len(data["clients"]) == 2
    # Um client deve ter docs_total > 0
    assert all(c["docs_total"] > 0 for c in data["clients"])


def test_generate_export_csv_format(_fake_redis):
    _seed_counters(_fake_redis)
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    bundle = asyncio.get_event_loop().run_until_complete(
        stats.generate_export(month=month, fmt="csv")
    )
    assert bundle.mimetype == "text/csv"
    reader = csv.reader(io.StringIO(bundle.content))
    rows = list(reader)
    assert rows[0][0] == "month"
    assert len(rows) >= 3  # header + >=1 data + TOTAL
    assert rows[-1][1] == "TOTAL"


def test_generate_export_invalid_format(_fake_redis):
    with pytest.raises(ValueError):
        asyncio.get_event_loop().run_until_complete(
            stats.generate_export(month="2026-04", fmt="xml")
        )


# ----------------------------------------------------------------------------
# 3scale cache behaviour (no network)
# ----------------------------------------------------------------------------
def test_fetch_3scale_top_apps_unconfigured_returns_empty(monkeypatch):
    monkeypatch.setenv("THREESCALE_ADMIN_URL", "")
    monkeypatch.setenv("THREESCALE_TOKEN", "")
    result = asyncio.get_event_loop().run_until_complete(stats.fetch_3scale_top_apps())
    assert result == []


def test_fetch_3scale_top_apps_uses_cache(monkeypatch):
    monkeypatch.setenv("THREESCALE_ADMIN_URL", "https://fake")
    monkeypatch.setenv("THREESCALE_TOKEN", "tok")

    calls = {"n": 0}

    class _FakeResp:
        status_code = 200

        def json(self):
            return {"applications": [
                {"id": 1, "name": "app-a", "account": {"name": "Orizon"}, "value": 123}
            ]}

    class _FakeClient:
        def __init__(self, *a, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return None
        async def get(self, url, params=None):
            calls["n"] += 1
            return _FakeResp()

    monkeypatch.setattr(stats.httpx, "AsyncClient", _FakeClient)

    loop = asyncio.get_event_loop()
    first = loop.run_until_complete(stats.fetch_3scale_top_apps(service_id="1579", since="2026-04-01"))
    second = loop.run_until_complete(stats.fetch_3scale_top_apps(service_id="1579", since="2026-04-01"))
    assert first == second
    assert len(first) == 1
    assert first[0]["hits"] == 123
    assert first[0]["account"] == "Orizon"
    assert calls["n"] == 1  # segunda chamada veio do cache


def test_fetch_3scale_applications_parses_and_caches(monkeypatch):
    monkeypatch.setenv("THREESCALE_ADMIN_URL", "https://fake")
    monkeypatch.setenv("THREESCALE_TOKEN", "tok")

    calls = {"n": 0}

    class _FakeResp:
        status_code = 200
        def json(self):
            return {"applications": [
                {"application": {
                    "id": 3953, "application_id": "02f8adac",
                    "name": "product-01", "user_account_id": 394, "state": "live",
                }},
                {"application": {
                    "id": 3958, "application_id": "c28c6656",
                    "name": "product-02", "user_account_id": 395, "state": "live",
                }},
                {"application": {
                    "id": 3963, "application_id": "document-extractor-api",
                    "name": "document-extractor-api", "user_account_id": 394, "state": "live",
                }},
            ]}

    class _FakeClient:
        def __init__(self, *a, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return None
        async def get(self, url, params=None):
            calls["n"] += 1
            return _FakeResp()

    monkeypatch.setattr(stats.httpx, "AsyncClient", _FakeClient)

    loop = asyncio.get_event_loop()
    first = loop.run_until_complete(stats.fetch_3scale_applications())
    second = loop.run_until_complete(stats.fetch_3scale_applications())
    assert first == second
    assert first["02f8adac"]["name"] == "product-01"
    assert first["c28c6656"]["name"] == "product-02"
    assert calls["n"] == 1  # segunda chamada do cache


def test_fetch_3scale_applications_unconfigured_returns_empty(monkeypatch):
    monkeypatch.setenv("THREESCALE_ADMIN_URL", "")
    monkeypatch.setenv("THREESCALE_TOKEN", "")
    result = asyncio.get_event_loop().run_until_complete(stats.fetch_3scale_applications())
    assert result == {}


def test_resolve_client_labels_falls_back_to_azp():
    """Sem 3scale, cada azp vira ele mesmo."""
    labels = asyncio.get_event_loop().run_until_complete(
        stats.resolve_client_labels(["unknown-azp", "02f8adac"])
    )
    assert labels == {"unknown-azp": "unknown-azp", "02f8adac": "02f8adac"}


def test_build_payload_uses_3scale_labels(_fake_redis, monkeypatch):
    """Quando 3scale responde, o dashboard mostra nomes amigáveis."""
    _seed_counters(_fake_redis)
    monkeypatch.setenv("THREESCALE_ADMIN_URL", "https://fake")
    monkeypatch.setenv("THREESCALE_TOKEN", "tok")

    class _FakeResp:
        status_code = 200
        def json(self):
            return {"applications": [
                {"application": {"id": 3953, "application_id": "02f8adac",
                                 "name": "product-01", "state": "live"}},
            ]}

    class _FakeClient:
        def __init__(self, *a, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return None
        async def get(self, url, params=None):
            # Both top_applications.json and applications.json hit — both 200
            return _FakeResp()

    monkeypatch.setattr(stats.httpx, "AsyncClient", _FakeClient)

    payload = asyncio.get_event_loop().run_until_complete(
        stats.build_dashboard_payload(preset="30d")
    )
    labels = payload["client_labels"]
    assert labels["02f8adac"] == "product-01"
    # azps desconhecidos continuam caindo pro raw
    assert labels["document-extractor-api"] == "document-extractor-api"
    # available_clients é ordenado por label
    ids_in_order = [c["id"] for c in payload["filters"]["available_clients"]]
    assert "02f8adac" in ids_in_order


def test_fetch_3scale_top_apps_swallows_http_error(monkeypatch):
    monkeypatch.setenv("THREESCALE_ADMIN_URL", "https://fake")
    monkeypatch.setenv("THREESCALE_TOKEN", "tok")

    class _Boom:
        def __init__(self, *a, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return None
        async def get(self, *a, **kw):
            raise RuntimeError("network down")

    monkeypatch.setattr(stats.httpx, "AsyncClient", _Boom)
    result = asyncio.get_event_loop().run_until_complete(stats.fetch_3scale_top_apps())
    assert result == []


# ----------------------------------------------------------------------------
# fetch_3scale_usage_timeseries — flat int list parser
# ----------------------------------------------------------------------------
def test_fetch_3scale_usage_parses_flat_int_list(monkeypatch):
    """The 3scale /usage endpoint returns ``values`` as a flat list of
    ints (one per day), NOT as [timestamp, count] tuples. Regression
    test for a bug found in prod testing (sum=0 despite real traffic).
    """
    monkeypatch.setenv("THREESCALE_ADMIN_URL", "https://fake")
    monkeypatch.setenv("THREESCALE_TOKEN", "tok")

    class _FakeResp:
        status_code = 200

        def json(self):
            return {
                "metric": {"id": 7314, "name": "Hits", "system_name": "hits"},
                "period": {
                    "since": "2026-03-13T00:00:00Z",
                    "until": "2026-03-17T23:59:59Z",
                    "granularity": "day",
                },
                "total": 162,
                "values": [0, 0, 10, 50, 102],
            }

    class _FakeClient:
        def __init__(self, *a, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return None
        async def get(self, *a, **kw): return _FakeResp()

    monkeypatch.setattr(stats.httpx, "AsyncClient", _FakeClient)

    result = asyncio.get_event_loop().run_until_complete(
        stats.fetch_3scale_usage_timeseries(days=5)
    )
    assert len(result) == 5
    assert result[0] == {"date": "2026-03-13", "hits": 0}
    assert result[2] == {"date": "2026-03-15", "hits": 10}
    assert result[4] == {"date": "2026-03-17", "hits": 102}
    assert sum(r["hits"] for r in result) == 162


def test_fetch_3scale_usage_unconfigured_returns_empty(monkeypatch):
    monkeypatch.setenv("THREESCALE_ADMIN_URL", "")
    monkeypatch.setenv("THREESCALE_TOKEN", "")
    result = asyncio.get_event_loop().run_until_complete(
        stats.fetch_3scale_usage_timeseries()
    )
    assert result == []


def test_fetch_3scale_usage_http_error_returns_empty(monkeypatch):
    monkeypatch.setenv("THREESCALE_ADMIN_URL", "https://fake")
    monkeypatch.setenv("THREESCALE_TOKEN", "tok")

    class _FakeResp:
        status_code = 500
        def json(self): return {"error": "boom"}

    class _FakeClient:
        def __init__(self, *a, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return None
        async def get(self, *a, **kw): return _FakeResp()

    monkeypatch.setattr(stats.httpx, "AsyncClient", _FakeClient)
    result = asyncio.get_event_loop().run_until_complete(
        stats.fetch_3scale_usage_timeseries()
    )
    assert result == []
