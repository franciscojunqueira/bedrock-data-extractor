"""Factory de providers de extração.

Default: ``AzureProvider`` (singleton — preserva comportamento legado do
``get_provider()`` sem argumentos).

Com nome explícito (``get_provider("anthropic")``) retorna o provider premium
para tarefas de análise visual. O router (``app.llm_router``) é quem decide
qual nome passar baseado em ``(task, tier)``.
"""

from __future__ import annotations

from typing import Optional

from app.providers.base import ExtractorProvider

_cached: Optional[ExtractorProvider] = None
_anthropic_cached: Optional[object] = None


def get_provider(name: Optional[str] = None) -> ExtractorProvider:
    """Retorna a instância do provider nomeado.

    Args:
        name: ``"azure"`` (default), ``"anthropic"``. Se ``None``, retorna
            Azure (contrato legado).
    """
    if name is None or name == "azure":
        global _cached
        if _cached is None:
            from app.providers.azure import AzureProvider
            _cached = AzureProvider()
        return _cached

    if name == "anthropic":
        global _anthropic_cached
        if _anthropic_cached is None:
            from app.providers.anthropic import AnthropicProvider
            _anthropic_cached = AnthropicProvider()
        return _anthropic_cached  # type: ignore[return-value]

    raise ValueError(f"Provider desconhecido: {name!r}")
