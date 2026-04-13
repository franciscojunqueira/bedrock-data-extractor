"""Tests for the split health endpoints: /livez, /readyz, /health.

Contract:
- /livez: always 200, zero dependency checks
- /readyz: 200 when critical deps ok, 503 otherwise
- /health: always 200, reports dependency state (ok/degraded/down)

Storage criticality is controlled by STORAGE_REQUIRED_FOR_READINESS
env var (see _storage_required_for_readiness() in app/main.py).
"""
from __future__ import annotations

import os

import pytest


# ----------------------------------------------------------------------------
# /livez
# ----------------------------------------------------------------------------
def test_livez_always_returns_200(app_client):
    """Liveness must never depend on external state."""
    r = app_client.get("/livez")
    assert r.status_code == 200
    assert r.json() == {"status": "alive"}


def test_livez_ignores_dependency_failures(app_client, monkeypatch):
    """Even if Redis and storage are down, livez stays green."""
    import app.main
    import app.storage
    monkeypatch.setattr(app.main, "redis_healthy", lambda: (False, 0))
    monkeypatch.setattr(app.storage, "storage_healthy", lambda: False)
    r = app_client.get("/livez")
    assert r.status_code == 200
    assert r.json()["status"] == "alive"


# ----------------------------------------------------------------------------
# /readyz
# ----------------------------------------------------------------------------
def test_readyz_returns_200_when_all_healthy(app_client):
    """With moto S3 + fakeredis, both checks pass."""
    r = app_client.get("/readyz")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ready"
    assert body["failed"] == []
    assert body["checks"]["redis"]["status"] == "ok"
    assert body["checks"]["redis"]["critical"] is True
    assert body["checks"]["storage"]["status"] == "ok"


def test_readyz_returns_503_when_redis_down(app_client, monkeypatch):
    import app.main
    monkeypatch.setattr(app.main, "redis_healthy", lambda: (False, 0))
    r = app_client.get("/readyz")
    assert r.status_code == 503
    body = r.json()
    assert body["status"] == "not_ready"
    assert "redis" in body["failed"]


def test_readyz_returns_503_when_storage_critical_and_down(app_client, monkeypatch):
    """With STORAGE_REQUIRED_FOR_READINESS=true, a bucket failure is fatal."""
    import app.storage
    monkeypatch.setenv("STORAGE_REQUIRED_FOR_READINESS", "true")
    monkeypatch.setattr(app.storage, "storage_healthy", lambda: False)
    r = app_client.get("/readyz")
    assert r.status_code == 503
    body = r.json()
    assert body["status"] == "not_ready"
    assert "storage" in body["failed"]


def test_readyz_returns_200_when_storage_optional_and_down(app_client, monkeypatch):
    """With STORAGE_REQUIRED_FOR_READINESS=false, storage down is merely degraded."""
    import app.storage
    monkeypatch.setenv("STORAGE_REQUIRED_FOR_READINESS", "false")
    monkeypatch.setattr(app.storage, "storage_healthy", lambda: False)
    r = app_client.get("/readyz")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ready"
    # Storage is not critical, so it's not in the failed list even though it's down
    assert "storage" not in body["failed"]
    assert body["checks"]["storage"]["status"] == "down"
    assert body["checks"]["storage"]["critical"] is False


def test_readyz_auto_detect_storage_critical_via_bucket_host(app_client, monkeypatch):
    """When BUCKET_HOST is set (production-like), storage becomes critical by default."""
    import app.storage
    monkeypatch.delenv("STORAGE_REQUIRED_FOR_READINESS", raising=False)
    monkeypatch.setenv("BUCKET_HOST", "rook-ceph-rgw.example.com")
    monkeypatch.setattr(app.storage, "storage_healthy", lambda: False)
    r = app_client.get("/readyz")
    assert r.status_code == 503
    assert "storage" in r.json()["failed"]


def test_readyz_auto_detect_storage_optional_without_bucket_host(app_client, monkeypatch):
    """Without BUCKET_HOST, storage is optional (local dev default)."""
    import app.storage
    monkeypatch.delenv("STORAGE_REQUIRED_FOR_READINESS", raising=False)
    monkeypatch.delenv("BUCKET_HOST", raising=False)
    monkeypatch.setattr(app.storage, "storage_healthy", lambda: False)
    r = app_client.get("/readyz")
    assert r.status_code == 200


def test_readyz_returns_503_when_both_down(app_client, monkeypatch):
    import app.main
    import app.storage
    monkeypatch.setenv("STORAGE_REQUIRED_FOR_READINESS", "true")
    monkeypatch.setattr(app.main, "redis_healthy", lambda: (False, 0))
    monkeypatch.setattr(app.storage, "storage_healthy", lambda: False)
    r = app_client.get("/readyz")
    assert r.status_code == 503
    body = r.json()
    assert set(body["failed"]) == {"redis", "storage"}


# ----------------------------------------------------------------------------
# /health (detailed state)
# ----------------------------------------------------------------------------
def test_health_reports_ok_when_everything_up(app_client):
    r = app_client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["redis"] == "connected"
    assert body["bucket"] == "ready"
    assert "storage_required_for_readiness" in body


def test_health_reports_down_when_critical_dep_down(app_client, monkeypatch):
    """Critical dep (redis) down → status=down, but still HTTP 200."""
    import app.main
    monkeypatch.setattr(app.main, "redis_healthy", lambda: (False, 0))
    r = app_client.get("/health")
    assert r.status_code == 200  # always 200 — use /readyz for boolean
    body = r.json()
    assert body["status"] == "down"
    assert body["redis"] == "disconnected"


def test_health_reports_degraded_when_optional_dep_down(app_client, monkeypatch):
    """Non-critical dep (storage when not required) down → status=degraded."""
    import app.storage
    monkeypatch.setenv("STORAGE_REQUIRED_FOR_READINESS", "false")
    monkeypatch.setattr(app.storage, "storage_healthy", lambda: False)
    r = app_client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "degraded"
    assert body["bucket"] == "unavailable"


def test_health_reports_down_when_storage_critical_and_down(app_client, monkeypatch):
    import app.storage
    monkeypatch.setenv("STORAGE_REQUIRED_FOR_READINESS", "true")
    monkeypatch.setattr(app.storage, "storage_healthy", lambda: False)
    r = app_client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "down"
