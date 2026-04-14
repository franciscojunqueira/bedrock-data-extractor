"""Shared fixtures para o suite de testes do pdf-extractor.

Estes fixtures cobrem:
- ambiente sem OIDC (auth bypass via OIDC_ISSUER vazio)
- Redis fake via fakeredis (substitui o pool em app.schema_store)
- S3 fake via moto[s3] (substitui o client em app.storage)
- FastAPI TestClient / httpx AsyncClient
- mock do pipeline de extracao pra nao chamar Azure real
- captura de callbacks webhook
"""
from __future__ import annotations

import asyncio
import os
import sys
import types
from typing import Dict, List

import pytest

# ----------------------------------------------------------------------------
# Env flags — executados antes dos imports de app para disable auth + mock
# provider padrao. Fazem parte do contrato de "dev mode" do app.
# ----------------------------------------------------------------------------
os.environ.setdefault("OIDC_ISSUER", "")  # disable auth
os.environ.setdefault("USE_HEALTH_ANALYTICS", "false")
os.environ.setdefault("CALLBACK_ALLOWED_SCHEMES", "http,https")
os.environ.setdefault("CLASSIF_CACHE_TTL", "0")  # disable classification cache in tests
os.environ.setdefault("S3_BUCKET_NAME", "test-bucket")
os.environ.setdefault("BUCKET_NAME", "test-bucket")
os.environ.setdefault("BUCKET_HOST", "")  # use S3_ENDPOINT_URL fallback
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

# Stub do azure provider ANTES de app.main/app.providers carregarem.
# O provider real tenta conectar a azure no import — vamos injetar um
# modulo fake em sys.modules que retorna um singleton dummy.
_fake_provider_module = types.ModuleType("app.providers.fake_provider")


class _FakeExtractionResult:
    def __init__(self, text: str, method: str = "fake", medical_entities: Dict | None = None) -> None:
        self.text = text
        self.method = method
        self.medical_entities = medical_entities or {}


class _FakeProvider:
    """Provider determinıstico para testes — retorna JSON canned."""

    def extract_text(self, pdf_bytes: bytes, schema_name=None):
        if not pdf_bytes or len(pdf_bytes) < 5:
            return _FakeExtractionResult(text="")
        return _FakeExtractionResult(
            text="TEXTO SIMULADO EXTRAIDO DO PDF " + "x" * 20,
            method="fake",
            medical_entities={"medications": ["dipirona"]},
        )

    def extract_structured_data(self, text: str, schema_name: str = "tiss-medico") -> dict:
        return {
            "schema": schema_name,
            "protocolo": {"numeroGuia": "FAKE-12345"},
            "beneficiario": {"cpf": "00000000000", "nomeCompleto": "FULANO DE TAL"},
        }


_fake_provider_singleton = _FakeProvider()


def _fake_get_provider():
    return _fake_provider_singleton


@pytest.fixture(autouse=True)
def _patch_provider(monkeypatch):
    """Todos os testes usam o FakeProvider — nunca chamam Azure real."""
    import app.providers  # noqa: WPS433
    monkeypatch.setattr("app.providers.get_provider", _fake_get_provider)
    # Patcha tambem o simbolo re-exportado em app.main caso importado cedo
    try:
        import app.main  # noqa: WPS433
        monkeypatch.setattr("app.main.get_provider", _fake_get_provider, raising=False)
    except Exception:
        pass
    yield


# ----------------------------------------------------------------------------
# fakeredis — substitui o cliente sync de schema_store (que jobs reusa)
# ----------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _fake_redis(monkeypatch):
    import fakeredis

    fake = fakeredis.FakeRedis(decode_responses=True)

    def _get_client_override():
        return fake

    import app.schema_store as schema_store  # noqa: WPS433
    # forca o singleton a virar None e substitui a factory
    schema_store._pool = None  # noqa: SLF001
    monkeypatch.setattr(schema_store, "_get_client", _get_client_override)

    # Seeda o schema padrao (tiss-medico) que varios testes esperam
    try:
        schema_store.ensure_seed()
    except Exception:
        pass

    yield fake

    try:
        fake.flushall()
    except Exception:
        pass


# ----------------------------------------------------------------------------
# moto S3 — fake S3 server no endpoint padrao do boto3
# ----------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _fake_s3(monkeypatch):
    """
    Substitui app.storage.get_s3_client para usar moto S3 em memoria.
    Mais robusto que ``mock_aws()`` em testes assincronos porque nao
    depende de threading.local.
    """
    from moto import mock_aws

    # Inicia o mock (cria S3 em memoria)
    m = mock_aws()
    m.start()

    import boto3

    # Cria o client "real" apontando pro moto
    test_client = boto3.client(
        "s3",
        region_name="us-east-1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
    )
    bucket_name = os.environ["BUCKET_NAME"]
    try:
        test_client.create_bucket(Bucket=bucket_name)
    except Exception:
        pass

    import app.storage as storage  # noqa: WPS433
    monkeypatch.setattr(storage, "_client", test_client)
    monkeypatch.setattr(storage, "_health_client", test_client)
    monkeypatch.setattr(storage, "get_s3_client", lambda: test_client)
    monkeypatch.setattr(storage, "_get_health_client", lambda: test_client)
    # Reset the health cache between tests so one test's failure
    # doesn't mask the next one's success.
    monkeypatch.setattr(storage, "_health_cache", None)

    yield test_client

    m.stop()
    # Reset module state
    try:
        storage.reset_client()
    except Exception:
        pass


# ----------------------------------------------------------------------------
# Reset jobs module semaphore entre tests
# ----------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _reset_jobs_semaphore():
    import app.jobs as jobs  # noqa: WPS433
    jobs._reset_for_tests()
    yield
    jobs._reset_for_tests()


# ----------------------------------------------------------------------------
# HTTP client (httpx + ASGITransport — funciona em httpx 0.27 e 0.28+)
# ----------------------------------------------------------------------------
class _SyncASGIClient:
    """Mini wrapper sincrono sobre httpx.AsyncClient + ASGITransport.

    Expoe uma API similar ao FastAPI TestClient (get/post com ``files`` e
    ``data``) para evitar dependencia do TestClient que quebrou com
    httpx 0.28.
    """

    def __init__(self, app):
        import httpx
        self._httpx = httpx
        self._app = app
        self._transport = httpx.ASGITransport(app=app)
        self._client: "httpx.AsyncClient" | None = None
        self._loop: "asyncio.AbstractEventLoop" | None = None

    def _ensure_loop(self):
        try:
            self._loop = asyncio.get_event_loop()
            if self._loop.is_closed():
                raise RuntimeError
        except RuntimeError:
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)
        return self._loop

    def _ensure_client(self):
        if self._client is None:
            self._client = self._httpx.AsyncClient(
                transport=self._transport,
                base_url="http://testserver",
            )

    def _run(self, coro):
        loop = self._ensure_loop()
        return loop.run_until_complete(coro)

    def _call(self, method: str, url: str, **kwargs):
        self._ensure_client()
        async def _do():
            return await self._client.request(method, url, **kwargs)
        return self._run(_do())

    def get(self, url: str, **kwargs):
        return self._call("GET", url, **kwargs)

    def post(self, url: str, **kwargs):
        return self._call("POST", url, **kwargs)

    def request(self, method: str, url: str, **kwargs):
        return self._call(method, url, **kwargs)

    def close(self):
        if self._client is not None:
            self._run(self._client.aclose())
            self._client = None


@pytest.fixture
def app_client():
    import app.main  # noqa: WPS433
    c = _SyncASGIClient(app.main.app)
    # Dispara o startup handler manualmente — httpx.ASGITransport nao
    # executa lifespan por default em versoes antigas.
    try:
        from app import schema_store as _ss
        _ss.ensure_seed()
        from app import jobs as _jobs
        _jobs.init_semaphore()
    except Exception:
        pass
    yield c
    c.close()


# ----------------------------------------------------------------------------
# Callback capture — um mini servidor aiohttp-like via lista compartilhada.
# Usamos monkeypatch de httpx.AsyncClient.post dentro de app.jobs para nao
# precisar subir servidor TCP real (testes rapidos e deterministicos).
# ----------------------------------------------------------------------------
@pytest.fixture
def callback_capture(monkeypatch):
    """
    Substitui httpx.AsyncClient dentro de app.jobs._deliver_callback por
    um client fake que registra todas as requests de callback.

    Uso em testes:
        def test_x(callback_capture):
            ...
            assert len(callback_capture.calls) == 1
            assert callback_capture.calls[0]["headers"]["X-Signature"].startswith("sha256=")
    """
    captured: List[Dict] = []
    # Status code das respostas simuladas. Default 200. Testes podem
    # alterar via `callback_capture.responses = [500, 500, 200]`.
    responses: List[int] = [200]

    class _FakeResp:
        def __init__(self, status_code: int) -> None:
            self.status_code = status_code

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url, content=None, headers=None, **kwargs):
            captured.append({
                "url": url,
                "body": content,
                "headers": dict(headers or {}),
            })
            # Retorna o proximo status da fila ou o ultimo se esgotada
            idx = min(len(captured) - 1, len(responses) - 1)
            return _FakeResp(responses[idx])

    import app.jobs as jobs  # noqa: WPS433
    monkeypatch.setattr(jobs.httpx, "AsyncClient", _FakeAsyncClient)

    _captured_ref = captured
    _responses_ref = responses

    class _Capture:
        calls = _captured_ref
        responses = _responses_ref

    return _Capture()


# ----------------------------------------------------------------------------
# Pequeno PDF valido (header PDF + corpo minimo) pra usar em uploads de teste
# ----------------------------------------------------------------------------
@pytest.fixture
def sample_pdf_bytes() -> bytes:
    """Retorna bytes de um PDF minimo valido (suficiente pra passar pelo
    filtro de filename e chegar no pipeline de extracao mock)."""
    # PDF minimal valido (header + trailer)
    return (
        b"%PDF-1.4\n"
        b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Count 0>>endobj\n"
        b"xref\n0 3\n"
        b"trailer<</Size 3/Root 1 0 R>>\n"
        b"startxref\n0\n%%EOF\n"
    )
