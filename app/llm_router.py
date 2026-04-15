"""LLM Router — seleção de tier (standard/premium) e estimativa de custo.

Abstrai a decisão "qual modelo usar para qual tarefa" para que endpoints
(`/api/schemas/suggest`, `/api/schemas/train`, `/api/schemas/{name}/refine`)
possam simplesmente pedir ``select_model(task, tier)`` e receber de volta um
``ModelChoice`` com provider + modelo + estimador de custo.

Tiers:
    - ``standard`` — rota atual (Foundry cascade Mistral/GPT-4.1 no Azure).
      Barato, sem visão direta (usa OCR textual antes).
    - ``premium`` — Claude Opus 4.6 com visão multimodal. Caro mas analisa
      imagens diretamente, preservando layout e contexto visual.

O default por tarefa é ``standard`` — nenhum cliente paga tier premium sem
escolher explicitamente (query param ``?model_tier=premium``). A UI do
portal e do app interno exige confirmação modal antes de submeter premium.

Pricing é aproximado e configurável via env (``ANTHROPIC_PRICE_INPUT_PER_M``,
``ANTHROPIC_PRICE_OUTPUT_PER_M``, etc.). Estimativas incluem ~1500 tokens por
imagem (valor de referência Anthropic para Opus 4.x).
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Literal, Optional

logger = logging.getLogger(__name__)


Tier = Literal["standard", "premium"]
Task = Literal["extract", "classify", "suggest", "train", "refine"]


# --------------------------------------------------------------------------
# Pricing (USD por milhão de tokens)
# --------------------------------------------------------------------------
# Defaults refletem tabela pública Anthropic (abr/2026). Override via env.

ANTHROPIC_PRICE_INPUT_PER_M = float(
    os.getenv("ANTHROPIC_PRICE_INPUT_PER_M", "15.0")
)
ANTHROPIC_PRICE_OUTPUT_PER_M = float(
    os.getenv("ANTHROPIC_PRICE_OUTPUT_PER_M", "75.0")
)
ANTHROPIC_TOKENS_PER_IMAGE = int(
    os.getenv("ANTHROPIC_TOKENS_PER_IMAGE", "1500")
)

# Foundry Mistral Large 3 — valores estimados conservadores (USD/M tokens)
FOUNDRY_PRICE_INPUT_PER_M = float(
    os.getenv("FOUNDRY_PRICE_INPUT_PER_M", "2.0")
)
FOUNDRY_PRICE_OUTPUT_PER_M = float(
    os.getenv("FOUNDRY_PRICE_OUTPUT_PER_M", "6.0")
)


# --------------------------------------------------------------------------
# Routing table
# --------------------------------------------------------------------------
# (task, tier) -> (provider, model_id)

ROUTING_TABLE: dict[tuple[Task, Tier], tuple[str, str]] = {
    ("extract",  "standard"): ("azure",     "foundry-cascade"),
    ("extract",  "premium"):  ("anthropic", "claude-opus-4-6"),
    ("classify", "standard"): ("azure",     "foundry-cascade"),
    ("classify", "premium"):  ("anthropic", "claude-opus-4-6"),
    ("suggest",  "standard"): ("azure",     "foundry-cascade"),
    ("suggest",  "premium"):  ("anthropic", "claude-opus-4-6"),
    ("train",    "standard"): ("azure",     "foundry-cascade"),
    ("train",    "premium"):  ("anthropic", "claude-opus-4-6"),
    ("refine",   "standard"): ("azure",     "foundry-cascade"),
    ("refine",   "premium"):  ("anthropic", "claude-opus-4-6"),
}

# Tasks que tipicamente precisam de visão multimodal — sugerimos premium por
# default se a UI/API não especificar. A decisão final fica no handler.
VISION_PREFERRED_TASKS: set[Task] = {"train", "refine"}


@dataclass(frozen=True)
class ModelChoice:
    """Escolha concreta de provider + modelo para uma requisição."""

    provider: str
    model: str
    tier: Tier
    task: Task

    def as_header_value(self) -> str:
        """Formato usado em ``X-Model-Used`` response header."""
        return f"{self.provider}/{self.model}"


class PremiumUnavailableError(RuntimeError):
    """Tier premium solicitado mas Anthropic não está configurada."""


def select_model(
    task: Task,
    tier: Tier = "standard",
    require_vision: bool = False,
) -> ModelChoice:
    """Retorna o ``ModelChoice`` para (task, tier).

    Args:
        task: categoria da chamada (``extract``, ``classify``, ``suggest``,
            ``train``, ``refine``).
        tier: tier explicitamente escolhido pelo cliente. Default ``standard``.
        require_vision: se ``True`` e o tier escolhido não suporta vision,
            force ``premium``. Útil para ``/train`` e ``/refine`` quando o
            caller passa imagens puras (sem OCR textual).

    Raises:
        ValueError: se ``(task, tier)`` não está na tabela.
        PremiumUnavailableError: se ``tier=premium`` mas ``ANTHROPIC_API_KEY``
            não está definida.
    """
    if require_vision and tier == "standard":
        # Foundry cascade não suporta vision direta; elevar para premium
        logger.info(
            "require_vision=True com tier=standard — elevando para premium"
        )
        tier = "premium"

    key = (task, tier)
    if key not in ROUTING_TABLE:
        raise ValueError(f"Combinação não suportada: task={task} tier={tier}")

    provider, model = ROUTING_TABLE[key]

    if provider == "anthropic":
        from app.providers import anthropic as anthropic_provider
        if not anthropic_provider.is_available():
            raise PremiumUnavailableError(
                "Tier premium requer ANTHROPIC_API_KEY configurada e biblioteca "
                "'anthropic' instalada. Contate o administrador do ambiente."
            )

    return ModelChoice(provider=provider, model=model, tier=tier, task=task)


def estimate_cost(
    model: str,
    input_tokens: int,
    output_tokens: int,
    image_count: int = 0,
) -> float:
    """Estima custo em USD para uma chamada LLM.

    Para modelos Anthropic, adiciona ``image_count * ANTHROPIC_TOKENS_PER_IMAGE``
    ao ``input_tokens`` (imagens são cobradas como tokens).

    Para modelos Foundry (Azure), ignora ``image_count`` (não há vision direta).

    Returns:
        Custo estimado em USD como float.
    """
    if model.startswith("claude-"):
        effective_input = input_tokens + (image_count * ANTHROPIC_TOKENS_PER_IMAGE)
        return (
            (effective_input / 1_000_000) * ANTHROPIC_PRICE_INPUT_PER_M
            + (output_tokens / 1_000_000) * ANTHROPIC_PRICE_OUTPUT_PER_M
        )
    # Foundry / default
    return (
        (input_tokens / 1_000_000) * FOUNDRY_PRICE_INPUT_PER_M
        + (output_tokens / 1_000_000) * FOUNDRY_PRICE_OUTPUT_PER_M
    )


def pre_estimate_for_task(
    task: Task,
    tier: Tier,
    image_count: int = 0,
) -> dict:
    """Pré-estimativa usada pela UI antes do usuário submeter.

    Heurística: assume tokens de contexto médios por tarefa. Serve para
    mostrar "Custo estimado: USD X.XX" no modal de confirmação.

    Args:
        task: categoria.
        tier: tier.
        image_count: quantas imagens serão enviadas (para ``train``/``refine``).

    Returns:
        dict com ``model``, ``tier``, ``estimated_cost_usd``,
        ``estimated_input_tokens``, ``estimated_output_tokens``.
    """
    try:
        choice = select_model(task, tier, require_vision=(image_count > 0))
    except PremiumUnavailableError:
        return {
            "available": False,
            "reason": "Tier premium não disponível neste ambiente",
        }

    # Heurística de contexto por tarefa (tokens médios de sistema + user prompt)
    base_input = {
        "extract": 2000,
        "classify": 1500,
        "suggest": 3000,
        "train": 4000,
        "refine": 5000,
    }.get(task, 2000)
    base_output = {
        "extract": 1500,
        "classify": 200,
        "suggest": 2500,
        "train": 3000,
        "refine": 2500,
    }.get(task, 1500)

    cost = estimate_cost(
        model=choice.model,
        input_tokens=base_input,
        output_tokens=base_output,
        image_count=image_count,
    )
    return {
        "available": True,
        "provider": choice.provider,
        "model": choice.model,
        "tier": choice.tier,
        "task": choice.task,
        "estimated_input_tokens": base_input + (image_count * ANTHROPIC_TOKENS_PER_IMAGE if choice.provider == "anthropic" else 0),
        "estimated_output_tokens": base_output,
        "estimated_cost_usd": round(cost, 4),
        "image_count": image_count,
    }


__all__ = [
    "Task",
    "Tier",
    "ModelChoice",
    "PremiumUnavailableError",
    "select_model",
    "estimate_cost",
    "pre_estimate_for_task",
    "ROUTING_TABLE",
    "VISION_PREFERRED_TASKS",
]
