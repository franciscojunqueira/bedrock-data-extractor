"""Utilitários de conversão PDF/TIFF → PNG para providers com vision.

Usado pelo tier premium do LLM Router (AnthropicProvider) que consome imagens
diretamente em vez de depender de OCR textual prévio.

Reusa o mesmo pattern de PyMuPDF que o ``AzureVisionOcr`` já aplica em
``app/azure/vision_ocr.py`` (consistência de DPI e fallback).
"""

from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger(__name__)

DEFAULT_DPI = 150
DEFAULT_MAX_PAGES = 20


def is_pdf(data: bytes) -> bool:
    return data.startswith(b"%PDF")


def is_tiff(data: bytes) -> bool:
    return data.startswith(b"II*\x00") or data.startswith(b"MM\x00*")


def is_png(data: bytes) -> bool:
    return data.startswith(b"\x89PNG")


def is_jpeg(data: bytes) -> bool:
    return data.startswith(b"\xff\xd8\xff")


def to_png_list(
    data: bytes,
    max_pages: int = DEFAULT_MAX_PAGES,
    dpi: int = DEFAULT_DPI,
) -> list[bytes]:
    """Converte ``data`` (PDF, TIFF, PNG, JPEG) em lista de PNGs (1 por página).

    - PDF/TIFF multi-página: renderiza cada página via PyMuPDF (fitz)
    - PNG/JPEG: retorna lista de 1 elemento com o próprio ``data``
    - Outros formatos: lança ``ValueError``

    ``max_pages`` limita quantas páginas renderizar (default 20, alinhado com
    o limite prático de imagens por chamada Opus).

    Returns:
        list[bytes]: PNGs prontos para ``base64-encode`` em chamadas multimodais.
    """
    if not data:
        raise ValueError("bytes vazios")

    if is_png(data) or is_jpeg(data):
        return [data]

    if is_pdf(data):
        return _render_pdf_to_pngs(data, max_pages=max_pages, dpi=dpi)

    if is_tiff(data):
        return _render_tiff_to_pngs(data, max_pages=max_pages, dpi=dpi)

    raise ValueError(
        "Formato não suportado. Aceita: PDF, TIFF, PNG, JPEG."
    )


def _render_pdf_to_pngs(
    pdf_bytes: bytes,
    max_pages: int,
    dpi: int,
) -> list[bytes]:
    import fitz

    pngs: list[bytes] = []
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        page_count = min(len(doc), max_pages)
        matrix = fitz.Matrix(dpi / 72, dpi / 72)
        for page_idx in range(page_count):
            page = doc.load_page(page_idx)
            pix = page.get_pixmap(matrix=matrix)
            pngs.append(pix.tobytes("png"))
    finally:
        doc.close()
    if not pngs:
        raise ValueError("PDF sem páginas renderizáveis")
    return pngs


def _render_tiff_to_pngs(
    tiff_bytes: bytes,
    max_pages: int,
    dpi: int,
) -> list[bytes]:
    """Renderiza TIFF (possivelmente multi-página) para PNGs.

    PyMuPDF suporta TIFF via ``filetype="image"`` para single-frame; para
    multi-frame preferimos Pillow (``PIL.Image``) que é mais robusto.
    """
    try:
        from PIL import Image
    except ImportError as exc:
        raise ValueError(
            "Pillow não instalado — necessário para TIFFs multi-frame. "
            "Adicione 'Pillow' ao requirements.txt."
        ) from exc

    import io

    pngs: list[bytes] = []
    img = Image.open(io.BytesIO(tiff_bytes))
    try:
        frame = 0
        while frame < max_pages:
            try:
                img.seek(frame)
            except EOFError:
                break
            buf = io.BytesIO()
            # Converte para RGB (TIFFs são frequentemente 1bpp B&W)
            rgb = img.convert("RGB")
            rgb.save(buf, format="PNG", optimize=False)
            pngs.append(buf.getvalue())
            frame += 1
    finally:
        img.close()
    if not pngs:
        raise ValueError("TIFF sem frames renderizáveis")
    return pngs


__all__ = [
    "DEFAULT_DPI",
    "DEFAULT_MAX_PAGES",
    "is_pdf",
    "is_tiff",
    "is_png",
    "is_jpeg",
    "to_png_list",
]
