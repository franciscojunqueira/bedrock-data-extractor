"""Contrato base para providers de extração de documentos.

Define a interface `ExtractorProvider` e o tipo de retorno `ExtractionResult`
usado pela camada de aplicação. Introduzido na Fase 2 da migração AWS → Azure.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


@dataclass
class ExtractionResult:
    """Resultado de uma extração de texto a partir de um PDF.

    Attributes:
        text: Texto extraído (já com eventuais enriquecimentos agregados).
        method: Identificador do método que produziu o texto (ex.: ``textract``,
            ``pypdf``, ``aws_fallback:textract_async``).
        medical_entities: Dicionário opcional de entidades médicas detectadas
            (Comprehend Medical no AWS, Text Analytics for Health no Azure).
            Mantém o formato atual do AWS: chaves como ``medications``,
            ``diagnoses``, ``procedures``, ``test_results`` mapeando para listas
            de strings. Vazio quando o método não fornece enriquecimento médico.
    """

    text: str
    method: str
    medical_entities: dict = field(default_factory=dict)


@runtime_checkable
class ExtractorProvider(Protocol):
    """Interface de provider de extração.

    Implementações concretas:
        - ``AwsProvider`` (app/providers/aws.py) — Textract / pypdf / Rekognition
          / Comprehend Medical.
        - ``AzureProvider`` — será implementado a partir da Fase 3 (Foundry) e
          Fase 4 (Document Intelligence).
    """

    def extract_text(self, pdf_bytes: bytes) -> ExtractionResult:
        """Extrai texto de um PDF.

        Args:
            pdf_bytes: Conteúdo binário do PDF.

        Returns:
            ExtractionResult com o texto, método utilizado e entidades
            médicas (se houver).

        Raises:
            Exception: Se nenhum método de extração conseguiu produzir texto.
        """
        ...

    def extract_structured_data(self, text: str) -> dict:
        """Extrai dados estruturados (JSON) a partir do texto do documento.

        Args:
            text: Texto já extraído do documento, possivelmente enriquecido
                com contexto médico.

        Returns:
            dict com os campos estruturados (schema TISS do projeto).
        """
        ...
