"""Integração com Azure AI Document Intelligence (prebuilt-layout).

Introduzido na Fase 4 da migração AWS → Azure. Substitui o Textract como OCR
principal do pipeline Azure. O modelo ``prebuilt-layout`` cobre texto,
tabelas, formulários e pares chave-valor — suficiente para capturar a maior
parte do conteúdo relevante de guias TISS. O output é solicitado em formato
markdown para preservar estrutura de tabelas inline (``| col | col |``),
essencial para a etapa posterior de extração estruturada via LLM.

Autenticação: ``DefaultAzureCredential``, que no dev usa o token do Azure CLI
(`az login`) e em Container Apps usa a Managed Identity atrelada ao workload.

O cliente é um singleton module-level: o mesmo ``DocumentIntelligenceClient``
pode processar múltiplos documentos e amortiza o custo de handshake TLS +
descoberta de token AAD entre chamadas sucessivas.
"""

from __future__ import annotations

import os
import threading
from typing import Optional

_client_lock = threading.Lock()
_cached_client = None  # type: ignore[var-annotated]


def _get_endpoint() -> str:
    endpoint = os.getenv("AZURE_DOC_INTEL_ENDPOINT", "").strip()
    if not endpoint:
        raise RuntimeError(
            "AZURE_DOC_INTEL_ENDPOINT não configurado. Defina no .env.azure.dev "
            "(ex.: https://di-bedrock-dev-xxxx.cognitiveservices.azure.com/)."
        )
    return endpoint.rstrip("/") + "/"


def _get_client():
    """Retorna um ``DocumentIntelligenceClient`` singleton (thread-safe)."""
    global _cached_client
    if _cached_client is not None:
        return _cached_client

    with _client_lock:
        if _cached_client is not None:
            return _cached_client

        # Imports locais: só custam quando o provider Azure é efetivamente
        # selecionado, e a falta da dependência não quebra outros providers.
        from azure.ai.documentintelligence import DocumentIntelligenceClient

        from app.azure.auth import get_credential

        endpoint = _get_endpoint()
        credential = get_credential("AZURE_DOC_INTEL_KEY")
        _cached_client = DocumentIntelligenceClient(
            endpoint=endpoint,
            credential=credential,
        )
        return _cached_client


def extract_with_doc_intelligence(pdf_bytes: bytes) -> str:
    """Extrai texto (markdown) de um PDF via prebuilt-layout.

    Args:
        pdf_bytes: Conteúdo binário do PDF (ou imagem suportada — PNG/JPEG/TIFF/BMP).

    Returns:
        Conteúdo markdown completo produzido pelo ``prebuilt-layout``. Tabelas
        ficam inline no formato markdown, o que ajuda o LLM downstream a
        preservar a estrutura de guias TISS.

    Raises:
        Exception: Qualquer falha do SDK é propagada com prefixo
            ``"Document Intelligence falhou: ..."`` para facilitar log/triagem.
    """
    from azure.ai.documentintelligence.models import (
        AnalyzeDocumentRequest,
        DocumentContentFormat,
    )

    try:
        client = _get_client()
        poller = client.begin_analyze_document(
            "prebuilt-layout",
            AnalyzeDocumentRequest(bytes_source=pdf_bytes),
            output_content_format=DocumentContentFormat.MARKDOWN,
        )
        result = poller.result()
        content: Optional[str] = getattr(result, "content", None)
        if not content:
            raise RuntimeError("resposta sem campo 'content'")
        return content
    except Exception as e:  # noqa: BLE001 — contextualiza e propaga
        raise Exception(f"Document Intelligence falhou: {e}") from e
