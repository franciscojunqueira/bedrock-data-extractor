"""S3 client wrapping ObjectBucketClaim (ODF/Ceph RGW).

The ObjectBucketClaim ``extract-documents-pdfs`` provisioned by
``k8s/base/objectbucketclaim.yaml`` injects credentials and bucket
coordinates into the Pod via envFrom. This module reads those vars
and exposes a tiny API for upload/download/delete of PDF blobs.

Env vars consumed (all mandatory in production; optional in dev/tests):
    BUCKET_HOST          — S3 endpoint host (e.g. rook-ceph-rgw...)
    BUCKET_PORT          — S3 endpoint port (usually 80 or 443)
    BUCKET_NAME          — generated bucket name
    BUCKET_REGION        — region (RGW returns empty; defaults to us-east-1)
    AWS_ACCESS_KEY_ID    — from OBC-generated Secret
    AWS_SECRET_ACCESS_KEY — idem

Tests use ``moto`` to mock the S3 endpoint — see ``tests/conftest.py``.
"""
from __future__ import annotations

import logging
import os
import time
from typing import Optional, Tuple

import boto3
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError

log = logging.getLogger(__name__)

_client = None  # module-level singleton
_health_client = None  # dedicated client for /health — short timeouts, no retries

# Cache the health probe result so /health doesn't re-probe boto3 on every
# page load (frontend calls it on every route). TTLs differ: successes
# stick longer, failures re-check sooner so recovery is visible quickly.
STORAGE_HEALTH_OK_TTL = float(os.getenv("STORAGE_HEALTH_OK_TTL", "30"))
STORAGE_HEALTH_FAIL_TTL = float(os.getenv("STORAGE_HEALTH_FAIL_TTL", "10"))
_health_cache: Optional[Tuple[float, bool]] = None


def _endpoint_url() -> str:
    host = os.getenv("BUCKET_HOST", "")
    port = os.getenv("BUCKET_PORT", "")
    if not host:
        # Dev/test fallback — moto default or local minio
        return os.getenv("S3_ENDPOINT_URL", "http://localhost:9000")
    scheme = "https" if port in ("443", "8443") else "http"
    return f"{scheme}://{host}:{port}" if port else f"{scheme}://{host}"


def _bucket_name() -> str:
    return os.getenv("BUCKET_NAME") or os.getenv("S3_BUCKET_NAME", "extract-documents-pdfs")


def get_s3_client():
    """Lazy singleton S3 client. Use `reset_client()` in tests.

    TLS: o endpoint Ceph RGW dentro do OpenShift e servido com um
    certificado assinado pela service-ca interna do cluster. Boto3 nao
    confia nessa CA por default. Duas opcoes:

    - ``S3_VERIFY_SSL=false`` (env) — ignora validacao TLS. Aceitavel em
      dev; nao usar em producao.
    - ``AWS_CA_BUNDLE=/etc/pki/ca-trust/source/anchors/service-ca.crt``
      (env) — aponta boto pra CA bundle injetada via ConfigMap com
      annotation ``service.beta.openshift.io/inject-cabundle=true``.
      Padrao OpenShift recomendado.
    """
    global _client
    if _client is None:
        verify = os.getenv("S3_VERIFY_SSL", "true").lower() not in ("false", "0", "no")
        # AWS_CA_BUNDLE env var e respeitada nativamente pelo botocore
        _client = boto3.client(
            "s3",
            endpoint_url=_endpoint_url(),
            aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID", "test"),
            aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY", "test"),
            region_name=os.getenv("BUCKET_REGION") or "us-east-1",
            verify=verify,
            # path-style addressing is what RGW expects (vs virtual-hosted)
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                retries={"max_attempts": 3, "mode": "standard"},
            ),
        )
    return _client


def _get_health_client():
    """Dedicated S3 client for /health — short connect timeout, no retries.

    We don't want the health check to block for seconds when the
    endpoint is unreachable (TCP refused, DNS failure, unreachable
    network). Separate from the main client so normal upload/download
    keep their resilience budget intact.
    """
    global _health_client
    if _health_client is None:
        verify = os.getenv("S3_VERIFY_SSL", "true").lower() not in ("false", "0", "no")
        _health_client = boto3.client(
            "s3",
            endpoint_url=_endpoint_url(),
            aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID", "test"),
            aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY", "test"),
            region_name=os.getenv("BUCKET_REGION") or "us-east-1",
            verify=verify,
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                connect_timeout=2,
                read_timeout=2,
                retries={"max_attempts": 1, "mode": "standard"},
            ),
        )
    return _health_client


def reset_client() -> None:
    """Force a fresh client on next call (used by tests)."""
    global _client, _health_client, _health_cache
    _client = None
    _health_client = None
    _health_cache = None


MIME_MAP = {
    '.pdf': 'application/pdf',
    '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
    '.png': 'image/png',
    '.tiff': 'image/tiff', '.tif': 'image/tiff',
    '.bmp': 'image/bmp',
}


def _key_for(job_id: str, filename: str = "") -> str:
    ext = os.path.splitext(filename)[1].lower() if filename else ".pdf"
    if not ext:
        ext = ".pdf"
    return f"jobs/{job_id}{ext}"


def upload_file(job_id: str, file_bytes: bytes, filename: str = "") -> str:
    """Upload file bytes to the bucket under ``jobs/{job_id}.{ext}``.

    Detects the extension and content-type from ``filename``. Falls back
    to ``.pdf`` / ``application/pdf`` when no filename is provided
    (backward compatibility).
    """
    key = _key_for(job_id, filename)
    ext = os.path.splitext(filename)[1].lower() if filename else ".pdf"
    content_type = MIME_MAP.get(ext, "application/octet-stream")
    get_s3_client().put_object(
        Bucket=_bucket_name(),
        Key=key,
        Body=file_bytes,
        ContentType=content_type,
        Metadata={"job-id": job_id},
    )
    log.debug("uploaded file to s3: bucket=%s key=%s size=%d ct=%s", _bucket_name(), key, len(file_bytes), content_type)
    return key


# Backward compat alias — callers that still use the old name
upload_pdf = upload_file


def download_file(key: str) -> bytes:
    """Download a file by object key. Raises on 404."""
    resp = get_s3_client().get_object(Bucket=_bucket_name(), Key=key)
    return resp["Body"].read()


# Backward compat alias
download_pdf = download_file


def delete_pdf(key: str) -> None:
    """Delete a PDF object. Logs and swallows exceptions (best-effort cleanup)."""
    try:
        get_s3_client().delete_object(Bucket=_bucket_name(), Key=key)
        log.debug("deleted pdf from s3: key=%s", key)
    except (BotoCoreError, ClientError) as e:
        log.warning("failed to delete pdf %s: %s", key, e)


def storage_healthy() -> bool:
    """Quick health probe: list bucket (bounded) with a small limit.

    Uses a dedicated boto3 client with connect/read timeout=2s and
    retries=1. Result is cached for ``STORAGE_HEALTH_OK_TTL`` (30s) on
    success or ``STORAGE_HEALTH_FAIL_TTL`` (10s) on failure so the
    frontend status-badge poll on every page load doesn't re-probe.
    """
    global _health_cache
    now = time.time()
    if _health_cache is not None:
        ts, val = _health_cache
        ttl = STORAGE_HEALTH_OK_TTL if val else STORAGE_HEALTH_FAIL_TTL
        if now - ts < ttl:
            return val
    try:
        _get_health_client().list_objects_v2(Bucket=_bucket_name(), MaxKeys=1)
        ok = True
    except (BotoCoreError, ClientError) as e:
        log.warning("storage health check failed: %s", e)
        ok = False
    _health_cache = (now, ok)
    return ok


def ensure_bucket_exists() -> None:
    """Ensure the bucket exists (idempotent). Used by tests with moto.

    In production the bucket is pre-provisioned by ODF via ObjectBucketClaim,
    so this is a no-op that verifies existence. In tests moto starts empty
    so we create it.
    """
    client = get_s3_client()
    name = _bucket_name()
    try:
        client.head_bucket(Bucket=name)
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code", "")
        if code in ("404", "NoSuchBucket", "NotFound"):
            client.create_bucket(Bucket=name)
        else:
            raise


# ---------------------------------------------------------------------------
# LGPD — Limpeza de PDFs órfãos
# ---------------------------------------------------------------------------
# Se o worker crashar antes do finally em jobs._run_job(), o PDF pode
# ficar indefinidamente no bucket. Esta função deleta objetos no prefixo
# jobs/ mais velhos que PDF_OBJECT_TTL_SECONDS como fallback de segurança.

_PDF_OBJECT_TTL = int(os.getenv("PDF_OBJECT_TTL_SECONDS", "600"))


def cleanup_orphan_pdfs() -> int:
    """Delete job PDFs older than PDF_OBJECT_TTL_SECONDS. Returns count deleted.

    Chamada no startup da app e pode ser agendada periodicamente.
    Garante que dados de saúde não permaneçam no bucket além do TTL
    mesmo se a deleção no pipeline falhar (LGPD Art. 16).
    """
    client = get_s3_client()
    bucket = _bucket_name()
    deleted = 0
    cutoff = time.time() - _PDF_OBJECT_TTL

    try:
        paginator = client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket, Prefix="jobs/"):
            for obj in page.get("Contents", []):
                last_modified = obj.get("LastModified")
                if last_modified and last_modified.timestamp() < cutoff:
                    try:
                        client.delete_object(Bucket=bucket, Key=obj["Key"])
                        deleted += 1
                        log.info("cleanup: deleted orphan pdf %s (age=%ds)",
                                 obj["Key"],
                                 int(time.time() - last_modified.timestamp()))
                    except (BotoCoreError, ClientError) as e:
                        log.warning("cleanup: failed to delete %s: %s", obj["Key"], e)
    except (BotoCoreError, ClientError) as e:
        log.warning("cleanup_orphan_pdfs failed: %s", e)

    if deleted:
        log.info("cleanup_orphan_pdfs: removed %d orphan files", deleted)
    return deleted
