"""Factory de providers de extração.

Seleciona a implementação com base na variável de ambiente ``PROVIDER``
(default: ``azure``).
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
            ambiente (default ``azure``).

    Returns:
        Instância concreta de `ExtractorProvider`.

    Raises:
        ValueError: Quando o nome é desconhecido.
    """
    global _cached_provider, _cached_name

    resolved = (name or os.getenv("PROVIDER") or "azure").strip().lower()

    if _cached_provider is not None and _cached_name == resolved:
        return _cached_provider

    if resolved == "azure":
        from app.providers.azure import AzureProvider

        provider: ExtractorProvider = AzureProvider()
    elif resolved == "aws":
        from app.legacy.aws_provider import AwsProvider

        provider = AwsProvider()
    else:
        raise ValueError(
            f"PROVIDER desconhecido: '{resolved}'. Valores suportados: 'azure', 'aws'."
        )

    _cached_provider = provider
    _cached_name = resolved
    return provider
