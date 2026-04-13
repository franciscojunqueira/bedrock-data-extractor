"""Testes do modulo app.storage — cliente S3 sobre ODF/moto."""
from __future__ import annotations

import os

import pytest

from app import storage


def test_upload_download_roundtrip(sample_pdf_bytes):
    key = storage.upload_pdf("j_test1", sample_pdf_bytes)
    assert key == "jobs/j_test1.pdf"

    roundtrip = storage.download_pdf(key)
    assert roundtrip == sample_pdf_bytes


def test_upload_preserves_content_type_and_metadata(sample_pdf_bytes, _fake_s3):
    storage.upload_pdf("j_test2", sample_pdf_bytes)
    obj = _fake_s3.head_object(Bucket=os.environ["BUCKET_NAME"], Key="jobs/j_test2.pdf")
    assert obj["ContentType"] == "application/pdf"
    assert obj["Metadata"]["job-id"] == "j_test2"


def test_delete_removes_object(sample_pdf_bytes, _fake_s3):
    key = storage.upload_pdf("j_test3", sample_pdf_bytes)
    storage.delete_pdf(key)

    with pytest.raises(Exception):
        _fake_s3.head_object(Bucket=os.environ["BUCKET_NAME"], Key=key)


def test_delete_is_idempotent_on_missing(_fake_s3):
    # Deleting a non-existent object should not raise
    storage.delete_pdf("jobs/nonexistent.pdf")


def test_storage_healthy_when_bucket_accessible():
    assert storage.storage_healthy() is True


def test_download_raises_on_missing_key():
    with pytest.raises(Exception):
        storage.download_pdf("jobs/ghost.pdf")
