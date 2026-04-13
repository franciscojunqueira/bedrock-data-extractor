"""Testes de suporte a imagens (JPG, PNG, TIFF, BMP) na API de extração.

Verifica que os endpoints POST /api/extract e POST /api/extract/async
aceitam formatos de imagem além de PDF, e que formatos desconhecidos
continuam sendo rejeitados com 400.

Usa o fake provider do conftest.py — não chama Azure real.
"""
from __future__ import annotations

import os

import pytest


# Caminho das imagens de teste geradas em tests/regression/inputs/
INPUTS = os.path.join(os.path.dirname(__file__), "regression", "inputs")


def _find_file(ext: str) -> tuple[str, bytes]:
    """Encontra o primeiro arquivo com a extensão dada no diretório de inputs."""
    for f in sorted(os.listdir(INPUTS)):
        if f.lower().endswith(f".{ext}"):
            path = os.path.join(INPUTS, f)
            with open(path, "rb") as fh:
                return f, fh.read()
    pytest.skip(f"No .{ext} file in {INPUTS}")


# ----------------------------------------------------------------------------
# Sync endpoint — POST /api/extract
# ----------------------------------------------------------------------------
def test_sync_extract_accepts_jpeg(app_client):
    name, data = _find_file("jpeg")
    r = app_client.post(
        "/api/extract",
        files={"file": (name, data, "image/jpeg")},
        data={"schema": "tiss-medico"},
    )
    assert r.status_code == 200
    assert r.json()["success"] is True


def test_sync_extract_accepts_png(app_client):
    name, data = _find_file("png")
    r = app_client.post(
        "/api/extract",
        files={"file": (name, data, "image/png")},
        data={"schema": "tiss-medico"},
    )
    assert r.status_code == 200
    assert r.json()["success"] is True


def test_sync_extract_accepts_tiff(app_client):
    name, data = _find_file("tiff")
    r = app_client.post(
        "/api/extract",
        files={"file": (name, data, "image/tiff")},
        data={"schema": "tiss-medico"},
    )
    assert r.status_code == 200
    assert r.json()["success"] is True


def test_sync_extract_accepts_bmp(app_client):
    name, data = _find_file("bmp")
    r = app_client.post(
        "/api/extract",
        files={"file": (name, data, "image/bmp")},
        data={"schema": "tiss-medico"},
    )
    assert r.status_code == 200
    assert r.json()["success"] is True


def test_sync_extract_rejects_unknown_format(app_client):
    r = app_client.post(
        "/api/extract",
        files={"file": ("doc.xyz", b"hello world", "application/octet-stream")},
        data={"schema": "tiss-medico"},
    )
    assert r.status_code == 400
    assert "Formato nao suportado" in r.json()["detail"]


def test_sync_extract_still_accepts_pdf(app_client, sample_pdf_bytes):
    """Regression: PDF continua funcionando após a adição de suporte a imagens."""
    r = app_client.post(
        "/api/extract",
        files={"file": ("doc.pdf", sample_pdf_bytes, "application/pdf")},
        data={"schema": "tiss-medico"},
    )
    assert r.status_code == 200
    assert r.json()["success"] is True


# ----------------------------------------------------------------------------
# Async endpoint — POST /api/extract/async
# ----------------------------------------------------------------------------
def test_async_extract_accepts_jpeg(app_client):
    name, data = _find_file("jpeg")
    r = app_client.post(
        "/api/extract/async",
        files={"file": (name, data, "image/jpeg")},
        data={"schema": "tiss-medico"},
    )
    assert r.status_code == 202
    body = r.json()
    assert "job_id" in body


def test_async_extract_rejects_unknown_format(app_client):
    r = app_client.post(
        "/api/extract/async",
        files={"file": ("doc.docx", b"not an image", "application/msword")},
        data={"schema": "tiss-medico"},
    )
    assert r.status_code == 400
