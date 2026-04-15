"""Testes dos endpoints FinOps por tier: /api/finops/spend-by-tier e /estimate."""

from __future__ import annotations

import pytest


def test_spend_by_tier_empty(app_client):
    r = app_client.get("/api/finops/spend-by-tier?period_days=7")
    assert r.status_code == 200
    body = r.json()
    assert body["period_days"] == 7
    assert body["total_cost_usd"] == 0.0
    assert body["by_tier"] == {}
    assert body["daily"] == []


def test_spend_by_tier_aggregates_after_record(app_client, _fake_redis):
    from app import cost_tracker
    cost_tracker.record_call(
        tier="premium", model="claude-opus-4-6",
        input_tokens=5000, output_tokens=1200, image_count=3,
        cost_usd=0.45, task="train",
    )
    cost_tracker.record_call(
        tier="standard", model="foundry-cascade",
        input_tokens=2000, output_tokens=400, image_count=0,
        cost_usd=0.03, task="extract",
    )

    r = app_client.get("/api/finops/spend-by-tier?period_days=30")
    assert r.status_code == 200
    body = r.json()
    assert body["total_cost_usd"] == pytest.approx(0.48, abs=1e-4)
    assert "premium" in body["by_tier"]
    assert body["by_tier"]["premium"]["images"] == 3
    assert body["by_tier"]["premium"]["calls"] == 1
    assert body["by_tier"]["standard"]["calls"] == 1


def test_spend_by_tier_clamps_period_days(app_client):
    # period_days=0 -> clamp para 1; period_days=99999 -> clamp para 365
    r1 = app_client.get("/api/finops/spend-by-tier?period_days=0")
    assert r1.json()["period_days"] == 1
    r2 = app_client.get("/api/finops/spend-by-tier?period_days=99999")
    assert r2.json()["period_days"] == 365


def test_estimate_standard_always_available(app_client):
    r = app_client.get("/api/finops/estimate?task=extract&tier=standard")
    assert r.status_code == 200
    body = r.json()
    assert body["available"] is True
    assert body["provider"] == "azure"
    assert body["estimated_cost_usd"] > 0


def test_estimate_premium_without_key(app_client, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    from app.providers import anthropic as ap
    monkeypatch.setattr(ap, "is_available", lambda: False)

    r = app_client.get("/api/finops/estimate?task=train&tier=premium&image_count=30")
    assert r.status_code == 200
    body = r.json()
    assert body["available"] is False


def test_estimate_premium_with_images(app_client, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    from app.providers import anthropic as ap
    monkeypatch.setattr(ap, "is_available", lambda: True)

    r = app_client.get("/api/finops/estimate?task=train&tier=premium&image_count=20")
    assert r.status_code == 200
    body = r.json()
    assert body["available"] is True
    assert body["image_count"] == 20
    assert body["provider"] == "anthropic"
    assert body["estimated_cost_usd"] > 0


def test_estimate_rejects_invalid_task(app_client):
    r = app_client.get("/api/finops/estimate?task=hack&tier=premium")
    assert r.status_code == 400


def test_estimate_rejects_invalid_tier(app_client):
    r = app_client.get("/api/finops/estimate?task=suggest&tier=enterprise")
    assert r.status_code == 400


def test_cost_tracker_emits_otel_counters(_fake_redis, monkeypatch):
    """Garante que cost_tracker atualiza os counters OTel de tier."""
    from app import cost_tracker, telemetry

    captured = []
    class _FakeCounter:
        def __init__(self, name): self.name = name
        def add(self, v, attributes=None): captured.append((self.name, v, dict(attributes or {})))

    monkeypatch.setattr(telemetry, "llm_calls_counter", _FakeCounter("llm.calls"))
    monkeypatch.setattr(telemetry, "llm_input_tokens_counter", _FakeCounter("llm.input_tokens"))
    monkeypatch.setattr(telemetry, "llm_output_tokens_counter", _FakeCounter("llm.output_tokens"))
    monkeypatch.setattr(telemetry, "llm_images_counter", _FakeCounter("llm.images"))
    monkeypatch.setattr(telemetry, "llm_cost_usd_counter", _FakeCounter("llm.cost_usd"))

    cost_tracker.record_call(
        tier="premium", model="claude-opus-4-6",
        input_tokens=1000, output_tokens=500, image_count=2,
        cost_usd=0.15, task="train",
    )

    names_observed = [c[0] for c in captured]
    assert "llm.calls" in names_observed
    assert "llm.input_tokens" in names_observed
    assert "llm.output_tokens" in names_observed
    assert "llm.images" in names_observed
    assert "llm.cost_usd" in names_observed
    # Confere que todas receberam tier/model/task
    for name, value, attrs in captured:
        assert attrs["tier"] == "premium"
        assert attrs["model"] == "claude-opus-4-6"
        assert attrs["task"] == "train"
