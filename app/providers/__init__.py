"""Camada de abstração de providers de extração.

Esta camada foi introduzida na Fase 2 da migração AWS → Azure para permitir
alternar entre implementações (AWS hoje, Azure futuramente) via variável de
ambiente `PROVIDER`, sem alterar o código de aplicação em `main.py`.
"""

from app.providers.base import ExtractionResult, ExtractorProvider
from app.providers.factory import get_provider

__all__ = ["ExtractionResult", "ExtractorProvider", "get_provider"]
