"""Testes do LLM Router — seleção de tier/modelo e estimativa de custo."""

from __future__ import annotations

import os

import pytest

from app import llm_router
from app.llm_router import (
    ModelChoice,
    PremiumUnavailableError,
    estimate_cost,
    pre_estimate_for_task,
    select_model,
)


# ---------------------------------------------------------------------------
# select_model — roteamento standard/premium
# ---------------------------------------------------------------------------

def test_select_model_standard_routes_to_azure():
    choice = select_model("extract", "standard")
    assert isinstance(choice, ModelChoice)
    assert choice.provider == "azure"
    assert choice.tier == "standard"
    assert choice.task == "extract"


def test_select_model_premium_requires_anthropic_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(PremiumUnavailableError):
        select_model("suggest", "premium")


def test_select_model_premium_with_key_routes_to_anthropic(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    # Mock is_available para não depender da lib 'anthropic' instalada
    from app.providers import anthropic as ap
    monkeypatch.setattr(ap, "is_available", lambda: True)

    choice = select_model("suggest", "premium")
    assert choice.provider == "anthropic"
    assert choice.model == "claude-opus-4-6"
    assert choice.tier == "premium"


def test_select_model_require_vision_elevates_to_premium(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    from app.providers import anthropic as ap
    monkeypatch.setattr(ap, "is_available", lambda: True)

    # train em standard com require_vision=True → elevar
    choice = select_model("train", "standard", require_vision=True)
    assert choice.tier == "premium"
    assert choice.provider == "anthropic"


def test_select_model_require_vision_still_fails_without_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(PremiumUnavailableError):
        select_model("train", "standard", require_vision=True)


def test_select_model_invalid_combination():
    with pytest.raises(ValueError):
        select_model("nonexistent", "standard")  # type: ignore[arg-type]


def test_model_choice_header_value():
    choice = ModelChoice(
        provider="anthropic", model="claude-opus-4-6", tier="premium", task="train"
    )
    assert choice.as_header_value() == "anthropic/claude-opus-4-6"


# ---------------------------------------------------------------------------
# estimate_cost — preços Anthropic vs Foundry
# ---------------------------------------------------------------------------

def test_estimate_cost_anthropic_text_only():
    # 1M input @ $15 + 1M output @ $75 = $90
    cost = estimate_cost("claude-opus-4-6", 1_000_000, 1_000_000, image_count=0)
    assert cost == pytest.approx(90.0, rel=0.01)


def test_estimate_cost_anthropic_with_images():
    # 10 imagens * 1500 tok = 15000 tok adicionais de input
    # 15000 / 1M * $15 = $0.225 extra
    base = estimate_cost("claude-opus-4-6", 1000, 500, image_count=0)
    with_imgs = estimate_cost("claude-opus-4-6", 1000, 500, image_count=10)
    diff = with_imgs - base
    assert diff == pytest.approx(0.225, rel=0.01)


def test_estimate_cost_foundry_ignores_images():
    # Foundry não suporta vision — image_count deve ser ignorado
    no_imgs = estimate_cost("foundry-cascade", 10_000, 2_000, image_count=0)
    with_imgs = estimate_cost("foundry-cascade", 10_000, 2_000, image_count=5)
    assert no_imgs == with_imgs


def test_estimate_cost_foundry_pricing():
    # 1M input @ $2 + 1M output @ $6 = $8
    cost = estimate_cost("foundry-cascade", 1_000_000, 1_000_000)
    assert cost == pytest.approx(8.0, rel=0.01)


# ---------------------------------------------------------------------------
# pre_estimate_for_task — usado pela UI
# ---------------------------------------------------------------------------

def test_pre_estimate_standard_always_available():
    result = pre_estimate_for_task("extract", "standard")
    assert result["available"] is True
    assert result["provider"] == "azure"
    assert result["estimated_cost_usd"] > 0


def test_pre_estimate_premium_without_key_marks_unavailable(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    result = pre_estimate_for_task("train", "premium", image_count=30)
    assert result["available"] is False
    assert "premium" in result["reason"].lower()


def test_pre_estimate_premium_with_images(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    from app.providers import anthropic as ap
    monkeypatch.setattr(ap, "is_available", lambda: True)

    result = pre_estimate_for_task("train", "premium", image_count=30)
    assert result["available"] is True
    assert result["provider"] == "anthropic"
    assert result["image_count"] == 30
    # 30 imagens * 1500 tok + base ~4000 → input grande
    assert result["estimated_input_tokens"] >= 4000 + 30 * 1500
    assert result["estimated_cost_usd"] > 0
