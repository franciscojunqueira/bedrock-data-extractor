"""Contrato base para providers de extracao de documentos."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


@dataclass
class ExtractionResult:
    """Resultado de uma extracao de texto a partir de um PDF."""

    text: str
    method: str
    medical_entities: dict = field(default_factory=dict)


@runtime_checkable
class ExtractorProvider(Protocol):
    """Interface de provider de extracao."""

    def extract_text(self, pdf_bytes: bytes) -> ExtractionResult:
        """Extrai texto de um PDF."""
        ...

    def extract_structured_data(self, text: str, schema_name: str = "tiss-medico") -> dict:
        """Extrai dados estruturados (JSON) usando o schema nomeado."""
        ...
