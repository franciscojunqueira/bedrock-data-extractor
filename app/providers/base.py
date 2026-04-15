"""Contrato base para providers de extracao de documentos."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Protocol, runtime_checkable


@dataclass
class ExtractionResult:
    """Resultado de uma extracao de texto a partir de um PDF."""

    text: str
    method: str
    medical_entities: dict = field(default_factory=dict)


@runtime_checkable
class ExtractorProvider(Protocol):
    """Interface de provider de extracao."""

    def extract_text(
        self,
        pdf_bytes: bytes,
        schema_name: Optional[str] = None,
    ) -> ExtractionResult:
        """Extrai texto de um PDF.

        ``schema_name`` permite ao provider decidir se deve acionar TA4H
        (Text Analytics for Health). Quando ``None`` ou ``"auto"`` (schema
        ainda nao resolvido), mantem o comportamento default baseado apenas
        em ``USE_HEALTH_ANALYTICS``.
        """
        ...

    def extract_structured_data(self, text: str, schema_name: str = "tiss-medico") -> dict:
        """Extrai dados estruturados (JSON) usando o schema nomeado."""
        ...


@runtime_checkable
class VisionProvider(Protocol):
    """Interface opcional para providers com suporte a análise visual direta.

    Implementada pelo ``AnthropicProvider`` (tier premium). O ``AzureProvider``
    NÃO implementa — OCR textual continua sendo o caminho padrão lá.

    Usado pelos endpoints ``/api/schemas/train`` e ``/api/schemas/{name}/refine``
    e, opcionalmente, por ``/api/schemas/suggest?model_tier=premium``.
    """

    def analyze_images_for_schema(
        self,
        images: list[bytes],
        hints: Optional[dict] = None,
    ) -> dict:
        """Analisa N imagens e produz um schema candidato (json_schema, prompt_template, ...)."""
        ...

    def refine_schema(
        self,
        current_schema: dict,
        new_images: list[bytes],
    ) -> dict:
        """Analisa novos exemplares contra um schema existente e propõe diff."""
        ...
