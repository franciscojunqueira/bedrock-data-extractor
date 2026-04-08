"""Factory de providers de extração.

Seleciona a implementação com base na variável de ambiente ``PROVIDER``
(default: ``aws``). O Azure provider será habilitado a partir da Fase 3 da
migração.
"""

from __future__ import annotations

import os
from typing import Optional

from app.providers.base import ExtractorProvider

_cached_provider: Optional[ExtractorProvider] = None
_cached_name: Optional[str] = None


def get_provider(name: Optional[str] = None) -> ExtractorProvider:
    """Retorna a instância de provider configurada.

    Args:
        name: Nome explícito do provider. Se ``None``, lê ``PROVIDER`` do
            ambiente (default ``aws``).

    Returns:
        Instância concreta de `ExtractorProvider`.

    Raises:
        NotImplementedError: Quando o Azure provider é solicitado antes da
            Fase 3 ter sido implementada.
        ValueError: Quando o nome é desconhecido.
    """
    global _cached_provider, _cached_name

    resolved = (name or os.getenv("PROVIDER") or "aws").strip().lower()

    if _cached_provider is not None and _cached_name == resolved:
        return _cached_provider

    if resolved == "aws":
        from app.providers.aws import AwsProvider

        provider: ExtractorProvider = AwsProvider()
    elif resolved == "azure":
        # Fase 3: AzureProvider usa cascata OpenAI via Foundry
        # (``gpt-4-1`` → ``gpt-5`` → ``gpt-5-mini``). OCR ainda delegado ao
        # AwsProvider (provider híbrido transitório até a Fase 4 —
        # Document Intelligence).
        from app.providers.azure import AzureProvider

        provider = AzureProvider()
    else:
        raise ValueError(
            f"PROVIDER desconhecido: '{resolved}'. Valores suportados: 'aws', 'azure'."
        )

    _cached_provider = provider
    _cached_name = resolved
    return provider
