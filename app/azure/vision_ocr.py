"""Integração com Azure AI Vision — Image Analysis v4.0 (Read/OCR).

Introduzido na Fase 5 da migração AWS → Azure. Serve como o **3º nível** da
cascata de OCR do ``AzureProvider``:

    1. Document Intelligence (``prebuilt-layout``)  ← OCR principal (Fase 4)
    2. pypdf                                        ← fallback leve (local)
    3. Vision Read (este módulo)                    ← último recurso

Cobre o caso raro de PDFs escaneados onde o Document Intelligence falha
(por exemplo, quota excedida, erro transitório) **e** o pypdf não consegue
extrair nada porque o PDF não contém texto embutido. A estratégia é a mesma
usada pelo fallback Rekognition do pipeline AWS original
(``app/aws_fallback.py``): renderizar cada página como PNG 300 DPI via PyMuPDF
e enviar a imagem para o serviço de OCR.

Autenticação: ``DefaultAzureCredential``, que no dev usa o token do Azure CLI
(``az login``) e em Container Apps usa a Managed Identity atrelada ao workload.
A RBAC ``Cognitive Services User`` sobre o recurso Vision foi concedida na
Fase 1.

O cliente ``ImageAnalysisClient`` é um singleton module-level (thread-safe)
— amortiza handshake TLS + descoberta de token AAD entre páginas do mesmo PDF
e entre requisições sucessivas.
"""

from __future__ import annotations

import os
import threading
from typing import Optional

_client_lock = threading.Lock()
_cached_client = None  # type: ignore[var-annotated]


def _get_endpoint() -> str:
    endpoint = os.getenv("AZURE_VISION_ENDPOINT", "").strip()
    if not endpoint:
        raise RuntimeError(
            "AZURE_VISION_ENDPOINT não configurado. Defina no .env.azure.dev "
            "(ex.: https://vis-bedrock-dev-xxxx.cognitiveservices.azure.com/)."
        )
    return endpoint.rstrip("/") + "/"


def _get_client():
    """Retorna um ``ImageAnalysisClient`` singleton (thread-safe)."""
    global _cached_client
    if _cached_client is not None:
        return _cached_client

    with _client_lock:
        if _cached_client is not None:
            return _cached_client

        # Imports locais: só custam quando o fallback Vision Read é
        # efetivamente invocado, e a falta da dependência não quebra
        # outros caminhos do AzureProvider.
        from azure.ai.vision.imageanalysis import ImageAnalysisClient

        from app.azure.auth import get_credential

        endpoint = _get_endpoint()
        credential = get_credential("AZURE_VISION_KEY")
        _cached_client = ImageAnalysisClient(
            endpoint=endpoint,
            credential=credential,
        )
        return _cached_client


def extract_with_vision_read(pdf_bytes: bytes) -> str:
    """Extrai texto de um PDF via Azure AI Vision Read (OCR).

    Renderiza cada página do PDF como PNG 300 DPI (via PyMuPDF) e envia cada
    imagem para ``ImageAnalysisClient.analyze`` com ``visual_features=[READ]``.
    Concatena as linhas extraídas de todas as páginas separando-as por
    ``\\n\\n``.

    Args:
        pdf_bytes: Conteúdo binário do PDF.

    Returns:
        Texto OCR concatenado de todas as páginas.

    Raises:
        Exception: Qualquer falha (render PyMuPDF, SDK Vision, auth) é
            propagada com prefixo ``"Vision Read falhou: ..."`` para
            facilitar log/triagem.
    """
    import fitz  # PyMuPDF — já é dependência do projeto

    from azure.ai.vision.imageanalysis.models import VisualFeatures

    print("🔄 Usando Vision Read como fallback OCR...")

    try:
        client = _get_client()
        pdf_document = fitz.open(stream=pdf_bytes, filetype="pdf")
        all_pages_text: list[str] = []

        try:
            for page_num in range(len(pdf_document)):
                print(
                    f"  📄 Processando página {page_num + 1}/{len(pdf_document)}"
                )
                page = pdf_document[page_num]
                # 300 DPI, mesmo critério do fallback Rekognition (aws_fallback.py)
                pix = page.get_pixmap(matrix=fitz.Matrix(300 / 72, 300 / 72))
                png_bytes = pix.tobytes("png")

                result = client.analyze(
                    image_data=png_bytes,
                    visual_features=[VisualFeatures.READ],
                )

                page_lines: list[str] = []
                read_result = getattr(result, "read", None)
                if read_result is not None:
                    for block in getattr(read_result, "blocks", []) or []:
                        for line in getattr(block, "lines", []) or []:
                            text = getattr(line, "text", None)
                            if text:
                                page_lines.append(text)
                all_pages_text.append("\n".join(page_lines))
        finally:
            pdf_document.close()

        full_text = "\n\n".join(all_pages_text)
        print(f"✓ Vision Read extraiu {len(full_text)} caracteres")
        return full_text
    except Exception as e:  # noqa: BLE001 — contextualiza e propaga
        raise Exception(f"Vision Read falhou: {e}") from e
