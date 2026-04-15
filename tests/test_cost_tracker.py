"""Testes do Cost Tracker — persistência e agregação em Redis."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app import cost_tracker


def test_record_call_persists_to_redis(_fake_redis):
    cost_tracker.record_call(
        tier="premium",
        model="claude-opus-4-6",
        input_tokens=10_000,
        output_tokens=2_000,
        image_count=5,
        cost_usd=0.31,
        task="train",
    )

    date_str = datetime.now(UTC).strftime("%Y-%m-%d")
    client = _fake_redis
    assert int(client.get(f"cost:{date_str}:premium:claude-opus-4-6:usd_cents")) == 31
    assert int(client.get(f"cost:{date_str}:premium:claude-opus-4-6:calls")) == 1
    assert int(client.get(f"cost:{date_str}:premium:claude-opus-4-6:in_tok")) == 10_000
    assert int(client.get(f"cost:{date_str}:premium:claude-opus-4-6:out_tok")) == 2_000
    assert int(client.get(f"cost:{date_str}:premium:claude-opus-4-6:images")) == 5
    assert int(client.get(f"cost:{date_str}:premium:claude-opus-4-6:task:train")) == 1


def test_record_call_accumulates(_fake_redis):
    for _ in range(3):
        cost_tracker.record_call(
            tier="standard",
            model="foundry-cascade",
            input_tokens=500,
            output_tokens=100,
            image_count=0,
            cost_usd=0.01,
        )

    date_str = datetime.now(UTC).strftime("%Y-%m-%d")
    assert int(_fake_redis.get(f"cost:{date_str}:standard:foundry-cascade:calls")) == 3
    assert int(_fake_redis.get(f"cost:{date_str}:standard:foundry-cascade:usd_cents")) == 3


def test_spend_by_tier_aggregates(_fake_redis):
    cost_tracker.record_call(
        tier="premium", model="claude-opus-4-6",
        input_tokens=1000, output_tokens=500, image_count=2,
        cost_usd=0.10, task="suggest",
    )
    cost_tracker.record_call(
        tier="standard", model="foundry-cascade",
        input_tokens=2000, output_tokens=300, image_count=0,
        cost_usd=0.02, task="extract",
    )

    result = cost_tracker.spend_by_tier(period_days=7)

    assert result["period_days"] == 7
    assert "premium" in result["by_tier"]
    assert "standard" in result["by_tier"]
    assert result["by_tier"]["premium"]["cost_usd"] == pytest.approx(0.10)
    assert result["by_tier"]["standard"]["cost_usd"] == pytest.approx(0.02)
    assert result["by_tier"]["premium"]["calls"] == 1
    assert result["by_tier"]["premium"]["images"] == 2
    assert result["total_cost_usd"] == pytest.approx(0.12)
    assert len(result["daily"]) == 2


def test_spend_by_tier_empty_returns_zero(_fake_redis):
    result = cost_tracker.spend_by_tier(period_days=30)
    assert result["total_cost_usd"] == 0.0
    assert result["by_tier"] == {}
    assert result["daily"] == []
