"""Autenticacao OIDC via RHSSO (Keycloak) — padrao BFF.

Fluxo web (Authorization Code server-side):
1. GET / → redirect para SSO
2. SSO loga → callback GET /auth/callback?code=...
3. Backend troca code por token (httpx, client_secret)
4. Backend valida token, cria session cookie, redirect para home

Fluxo API (Bearer token):
- Outros produtos usam client_id=document-extractor-api via client_credentials,
  obtem token e enviam via Authorization header.
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Optional
from urllib.parse import urlencode

import httpx
from authlib.jose import JsonWebKey, jwt as jose_jwt
from fastapi import Request, HTTPException
from fastapi.responses import RedirectResponse, JSONResponse
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired


OIDC_ISSUER = os.getenv("OIDC_ISSUER", "").rstrip("/")
OIDC_CLIENT_ID = os.getenv("OIDC_CLIENT_ID", "document-extractor-web")
OIDC_CLIENT_SECRET = os.getenv("OIDC_CLIENT_SECRET", "")
OIDC_API_AUDIENCE = os.getenv("OIDC_API_AUDIENCE", "document-extractor-api")
OIDC_DEPARTMENT_CLAIM = os.getenv("OIDC_DEPARTMENT_CLAIM", "department")
SESSION_SECRET = os.getenv("SESSION_SECRET", "change-me-in-production-please")
SESSION_MAX_AGE = 8 * 3600
APP_BASE_URL = os.getenv("APP_BASE_URL", "").rstrip("/")
COOKIE_SECURE = APP_BASE_URL.startswith("https://") if APP_BASE_URL else True

_oidc_config: Optional[dict] = None
_jwks: Optional[dict] = None
# Guards against multiple threads racing to fetch OIDC discovery / JWKS.
# Without this, every concurrent request that hits a cold cache fires its
# own httpx.get, each blocking for up to 10s.
_oidc_lock = threading.Lock()
_jwks_lock = threading.Lock()
_serializer = URLSafeTimedSerializer(SESSION_SECRET)


def _base_url(request: Request) -> str:
    if APP_BASE_URL:
        return APP_BASE_URL
    return str(request.base_url).rstrip("/")


def _is_auth_enabled() -> bool:
    return bool(OIDC_ISSUER)


def _get_oidc_config() -> dict:
    """Fetch (and cache forever) the OIDC discovery document.

    Uses a short-lived httpx Client with aggressive timeouts so a slow SSO
    can't hang the caller for 10s. Thread-safe via ``_oidc_lock`` so a
    burst of concurrent requests fires a single HTTP call.
    """
    global _oidc_config
    if _oidc_config is not None:
        return _oidc_config
    with _oidc_lock:
        if _oidc_config is not None:
            return _oidc_config
        url = f"{OIDC_ISSUER}/.well-known/openid-configuration"
        with httpx.Client(verify=False, timeout=httpx.Timeout(connect=2.0, read=3.0, write=3.0, pool=3.0)) as client:
            resp = client.get(url)
        resp.raise_for_status()
        _oidc_config = resp.json()
        return _oidc_config


def _get_jwks() -> dict:
    """Fetch (and cache) the JWKS. Thread-safe via ``_jwks_lock``."""
    global _jwks
    if _jwks is not None:
        return _jwks
    with _jwks_lock:
        if _jwks is not None:
            return _jwks
        cfg = _get_oidc_config()
        with httpx.Client(verify=False, timeout=httpx.Timeout(connect=2.0, read=3.0, write=3.0, pool=3.0)) as client:
            resp = client.get(cfg["jwks_uri"])
        resp.raise_for_status()
        _jwks = resp.json()
        return _jwks


def _refresh_jwks() -> dict:
    """Force a JWKS refresh (key rotation). Thread-safe."""
    global _jwks
    with _jwks_lock:
        _jwks = None
    return _get_jwks()


def warmup_oidc() -> bool:
    """Pre-fetch OIDC discovery + JWKS so the first request doesn't pay for it.

    Called from the FastAPI startup hook inside a worker thread. Returns
    True on success, False if SSO is unreachable — auth still works on
    the lazy path, this is just a warm cache. No exceptions leak.
    """
    if not _is_auth_enabled():
        return True
    try:
        _get_oidc_config()
        _get_jwks()
        return True
    except Exception as e:  # noqa: BLE001
        print(f"[AUTH] warmup failed (will lazy-load on first request): {e}")
        return False


def _validate_jwt(token: str) -> dict:
    jwks = _get_jwks()
    try:
        claims = jose_jwt.decode(token, JsonWebKey.import_key_set(jwks))
    except Exception:
        jwks = _refresh_jwks()
        claims = jose_jwt.decode(token, JsonWebKey.import_key_set(jwks))
    claims.validate()
    if claims.get("iss") != OIDC_ISSUER:
        raise ValueError(f"Invalid issuer: {claims.get('iss')}")
    if claims.get("exp", 0) < time.time():
        raise ValueError("Token expired")
    return dict(claims)


def _set_session(response, user_info: dict, id_token: str = "") -> None:
    payload = json.dumps({
        "sub": user_info.get("sub", ""),
        "name": user_info.get("name", user_info.get("preferred_username", "")),
        "email": user_info.get("email", ""),
        "department": user_info.get("department", ""),
        "id_token": id_token,
    })
    signed = _serializer.dumps(payload)
    response.set_cookie(
        "session", signed,
        max_age=SESSION_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=COOKIE_SECURE,
        path="/",
    )


def _get_session(request: Request) -> Optional[dict]:
    cookie = request.cookies.get("session")
    if not cookie:
        return None
    try:
        return json.loads(_serializer.loads(cookie, max_age=SESSION_MAX_AGE))
    except (BadSignature, SignatureExpired):
        return None


def _clear_session(response) -> None:
    response.delete_cookie("session", path="/")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def get_current_user(request: Request) -> Optional[dict]:
    if not _is_auth_enabled():
        return {"sub": "anonymous", "name": "Anonymous", "email": ""}
    return _get_session(request)


def require_web_auth(request: Request) -> Optional[RedirectResponse]:
    if not _is_auth_enabled():
        return None
    if _get_session(request) is not None:
        return None

    cfg = _get_oidc_config()
    callback_url = _base_url(request) + "/auth/callback"

    params = {
        "client_id": OIDC_CLIENT_ID,
        "response_type": "code",
        "scope": "openid profile email",
        "redirect_uri": callback_url,
        "state": _base_url(request) + (request.url.path or "/"),
    }
    response = RedirectResponse(cfg["authorization_endpoint"] + "?" + urlencode(params))
    response.headers["Cache-Control"] = "no-store"
    return response


def require_api_auth(request: Request) -> dict:
    if not _is_auth_enabled():
        return {"sub": "anonymous", "name": "Anonymous"}
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Authorization header")
    try:
        return _validate_jwt(auth_header[7:])
    except Exception as e:
        raise HTTPException(status_code=401, detail=f"Invalid token: {e}")


async def handle_callback(request: Request):
    """Server-side token exchange — padrao BFF igual autorize-conversacional."""
    code = request.query_params.get("code", "")
    state = request.query_params.get("state", "/")
    if not code:
        raise HTTPException(status_code=400, detail="Missing authorization code")

    cfg = _get_oidc_config()
    token_url = cfg["token_endpoint"]
    callback_url = _base_url(request) + "/auth/callback"

    token_data = {
        "grant_type": "authorization_code",
        "client_id": OIDC_CLIENT_ID,
        "client_secret": OIDC_CLIENT_SECRET,
        "code": code,
        "redirect_uri": callback_url,
    }
    print(f"  [AUTH] Token exchange -> {token_url}")

    async with httpx.AsyncClient(verify=False) as client:
        token_resp = await client.post(token_url, data=token_data)

    if token_resp.status_code != 200:
        print(f"  [AUTH] Token exchange FAILED: {token_resp.status_code} {token_resp.text[:300]}")
        raise HTTPException(status_code=502, detail=f"Token exchange failed: {token_resp.text[:200]}")

    tokens = token_resp.json()
    access_token = tokens.get("access_token", "")
    id_token = tokens.get("id_token", "")

    try:
        claims = _validate_jwt(access_token)
    except Exception as e:
        raise HTTPException(status_code=401, detail=f"Invalid token: {e}")

    user_info = {
        "sub": claims.get("sub", ""),
        "name": claims.get("name", claims.get("preferred_username", "")),
        "email": claims.get("email", ""),
        "department": claims.get(OIDC_DEPARTMENT_CLAIM, ""),
    }

    response = RedirectResponse(state, status_code=302)
    _set_session(response, user_info, id_token=id_token)
    return response


async def handle_logout(request: Request):
    """Logout: invalida cookie local + termina sessao no Keycloak.

    Envia id_token_hint + post_logout_redirect_uri. O redirect precisa bater
    com Valid Redirect URIs do client (inclui trailing slash).
    """
    session = _get_session(request)
    id_token = session.get("id_token", "") if session else ""

    fallback = RedirectResponse(_base_url(request) + "/", status_code=302)
    _clear_session(fallback)

    if not _is_auth_enabled():
        return fallback

    cfg = _get_oidc_config()
    logout_url = cfg.get("end_session_endpoint", "")
    if not logout_url:
        return fallback

    post_logout_redirect = _base_url(request) + "/"
    params = {
        "post_logout_redirect_uri": post_logout_redirect,
        "client_id": OIDC_CLIENT_ID,
    }
    if id_token:
        params["id_token_hint"] = id_token

    response = RedirectResponse(logout_url + "?" + urlencode(params), status_code=302)
    _clear_session(response)
    return response
