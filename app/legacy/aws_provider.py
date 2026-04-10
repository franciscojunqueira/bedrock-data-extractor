"""Provider AWS — encapsula a pipeline atual (Textract → pypdf → fallback).

Esta classe é uma camada fina sobre os módulos AWS existentes
(``app.textract_client``, ``app.aws_fallback``, ``app.bedrock_client``). Não
duplica lógica: apenas adapta o contrato de `ExtractorProvider` aos helpers
pré-existentes para preservar 100% do comportamento atual.
"""

from __future__ import annotations

import io
import os

from pypdf import PdfReader

from app.providers.base import ExtractionResult, ExtractorProvider


class AwsProvider(ExtractorProvider):
    """Provider AWS — comportamento idêntico ao código legado em main.py."""

    def __init__(self) -> None:
        # Importa lazy para evitar custo na importação do módulo quando outro
        # provider for selecionado, mas ainda assim no __init__ para falhar
        # cedo caso algum módulo esteja quebrado.
        from app.legacy.aws_fallback import extract_with_aws_fallback
        from app.legacy.bedrock_client import extract_data_from_document
        from app.legacy.textract_client import extract_text_with_textract

        self._extract_text_with_textract = extract_text_with_textract
        self._extract_with_aws_fallback = extract_with_aws_fallback
        self._extract_data_from_document = extract_data_from_document

    def extract_text(self, pdf_bytes: bytes) -> ExtractionResult:
        """Replica a cascata Textract sync → pypdf → AWS fallback.

        Porta literal de ``app.main.extract_text_from_pdf`` (commit b3b7d04).
        Preserva mensagens de log e ordem de tentativas.
        """
        use_textract = os.getenv("USE_TEXTRACT", "true").lower() == "true"
        pdf_size_mb = len(pdf_bytes) / (1024 * 1024)

        try:
            # Tentativa 1: Amazon Textract Sync (se habilitado e PDF <= 5MB)
            if use_textract and pdf_size_mb <= 5:
                try:
                    text = self._extract_text_with_textract(pdf_bytes)
                    if len(text.strip()) > 50:
                        return ExtractionResult(
                            text=text.strip(),
                            method="textract_sync",
                            medical_entities={},
                        )
                except Exception as e:
                    print(f"⚠ Textract sync falhou: {str(e)[:100]}... tentando pypdf")

            # Tentativa 2: pypdf (rápido, mas nem sempre funciona)
            pdf_file = io.BytesIO(pdf_bytes)
            reader = PdfReader(pdf_file)

            text = ""
            for page in reader.pages:
                text += page.extract_text() + "\n"

            if len(text.strip()) > 50:
                print(f"✓ Texto extraído com pypdf: {len(text)} caracteres")
                return ExtractionResult(
                    text=text.strip(),
                    method="pypdf",
                    medical_entities={},
                )

            # Tentativa 3: AWS Fallback Stack (Textract Async, Rekognition, etc)
            print("⚠ pypdf extraiu pouco texto, usando AWS fallback stack...")

            result = self._extract_with_aws_fallback(pdf_bytes, pdf_size_mb)

            if len(result["text"].strip()) > 10:
                method = result["method"]
                print(
                    f"✓ Texto extraído com {method}: {len(result['text'])} caracteres"
                )
                return ExtractionResult(
                    text=result["text"].strip(),
                    method=f"aws_fallback:{method}",
                    medical_entities=result.get("medical_entities") or {},
                )

            raise Exception(
                "Não foi possível extrair texto do PDF com nenhum método disponível"
            )

        except Exception as e:
            raise Exception(f"Erro ao extrair texto do PDF: {str(e)}")

    def extract_structured_data(self, text: str) -> dict:
        """Delega para a cascata Bedrock já existente."""
        return self._extract_data_from_document(text)
