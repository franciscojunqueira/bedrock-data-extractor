"""Factory de providers de extração."""

from __future__ import annotations

from typing import Optional

from app.providers.base import ExtractorProvider

_cached: Optional[ExtractorProvider] = None


def get_provider() -> ExtractorProvider:
    """Retorna a instância singleton do AzureProvider."""
    global _cached
    if _cached is None:
        from app.providers.azure import AzureProvider
        _cached = AzureProvider()
    return _cached
