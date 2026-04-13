#!/usr/bin/env python3
"""
Cliente CLI de demonstracao para extracao assincrona do pdf-extractor.

Autor: Arquitetura de TI — Orizon
Data:  2026-04-12

Dois modos:

    poll     — submete um PDF e polla o job ate concluir; exibe resultado.
    callback — submete um PDF com callback_url apontando pro proprio
               processo; sobe um mini servidor HTTP local e valida a
               assinatura HMAC quando o callback chega.

Uso:

    # Polling
    export CLIENT_ID=document-extractor-api
    export CLIENT_SECRET=...
    ./scripts/testing/client_async_demo.py poll \\
        --pdf tests/regression/inputs/doc.pdf \\
        --schema tiss-medico

    # Callback (requer que a URL passada seja alcancavel pelo backend)
    ./scripts/testing/client_async_demo.py callback \\
        --pdf tests/regression/inputs/doc.pdf \\
        --schema tiss-medico \\
        --listen-host 0.0.0.0 \\
        --listen-port 9000 \\
        --callback-url http://async-client-demo.lab-arquitetura.svc:9000/webhook

Env vars (alternativa a args):
    CLIENT_ID, CLIENT_SECRET  — credenciais OIDC client_credentials
    APICAST_URL               — base URL do APIcast (default aponta pro dev)
    SSO_TOKEN_URL             — endpoint de token do RHSSO
    POLL_INTERVAL_SECONDS     — intervalo de polling (default 5)
    CALLBACK_TIMEOUT_SECONDS  — quanto tempo esperar pelo callback (default 300)
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import http.server
import json
import os
import secrets
import socketserver
import sys
import threading
import time
import urllib.parse
import urllib.request
from typing import Optional, Tuple
from urllib.error import HTTPError

DEFAULT_APICAST = "https://pdf-extractor-lab-arquitetura-dev-apicast-production.api.ocpdh.orizon.com.br"
DEFAULT_SSO_TOKEN = "https://sso-dev.orizon.com.br/auth/realms/lab-arquitetura/protocol/openid-connect/token"


def _eprint(*args, **kwargs):
    print(*args, file=sys.stderr, **kwargs)


# ---------------------------------------------------------------------------
# OIDC token
# ---------------------------------------------------------------------------
def get_token(client_id: str, client_secret: str, token_url: str) -> str:
    body = urllib.parse.urlencode({"grant_type": "client_credentials"}).encode()
    basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
    req = urllib.request.Request(
        token_url,
        data=body,
        headers={
            "Authorization": f"Basic {basic}",
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read().decode())
    return data["access_token"]


# ---------------------------------------------------------------------------
# Multipart builder (stdlib-only)
# ---------------------------------------------------------------------------
def build_multipart(fields: dict, file_field: str, filename: str, file_bytes: bytes) -> Tuple[bytes, str]:
    boundary = f"----ClientAsyncDemo{secrets.token_hex(12)}"
    parts = []
    for name, value in fields.items():
        if value is None:
            continue
        parts.append(f"--{boundary}\r\n".encode())
        parts.append(
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        )
    parts.append(f"--{boundary}\r\n".encode())
    parts.append(
        (
            f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
            f"Content-Type: application/pdf\r\n\r\n"
        ).encode()
    )
    parts.append(file_bytes)
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    body = b"".join(parts)
    content_type = f"multipart/form-data; boundary={boundary}"
    return body, content_type


def submit_async(
    apicast: str,
    token: str,
    pdf_path: str,
    schema: str,
    callback_url: Optional[str] = None,
    callback_secret: Optional[str] = None,
) -> dict:
    with open(pdf_path, "rb") as f:
        pdf_bytes = f.read()
    fields = {"schema": schema}
    if callback_url:
        fields["callback_url"] = callback_url
    if callback_secret:
        fields["callback_secret"] = callback_secret
    body, content_type = build_multipart(fields, "file", os.path.basename(pdf_path), pdf_bytes)

    req = urllib.request.Request(
        apicast.rstrip("/") + "/api/extract/async",
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": content_type,
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode())
    except HTTPError as e:
        try:
            detail = json.loads(e.read().decode())
        except Exception:
            detail = {}
        raise SystemExit(f"submit failed: HTTP {e.code} — {detail or e.reason}")


# ---------------------------------------------------------------------------
# Polling
# ---------------------------------------------------------------------------
def poll_until_done(apicast: str, token: str, job_id: str, interval: int = 5, timeout: int = 600) -> dict:
    url = apicast.rstrip("/") + f"/api/extract/jobs/{job_id}"
    deadline = time.time() + timeout
    prev_progress = ""
    while time.time() < deadline:
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                body = json.loads(r.read().decode())
        except HTTPError as e:
            _eprint(f"  [poll error] HTTP {e.code}: {e.reason}")
            time.sleep(interval)
            continue
        status = body.get("status", "?")
        progress = body.get("progress", "")
        if progress and progress != prev_progress:
            _eprint(f"  [progress] {status}/{progress}")
            prev_progress = progress
        if status == "done":
            return body
        if status == "error":
            _eprint(f"  [error] {body.get('error', 'unknown')}")
            return body
        time.sleep(interval)
    raise SystemExit(f"poll timeout ({timeout}s) — ultimo status: {status}")


# ---------------------------------------------------------------------------
# Callback handler (mini HTTP server)
# ---------------------------------------------------------------------------
def run_callback_server(
    host: str, port: int, secret: str, done_event: threading.Event, captured: list, timeout: int
) -> Optional[dict]:
    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            _eprint(f"[callback-srv] {fmt % args}")

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length)
            header_sig = self.headers.get("X-Signature", "")
            expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(expected, header_sig):
                _eprint(f"[callback-srv] X-Signature INVALID (expected {expected}, got {header_sig})")
                self.send_response(401)
                self.end_headers()
                return
            try:
                payload = json.loads(body.decode())
            except Exception as e:
                _eprint(f"[callback-srv] invalid JSON: {e}")
                self.send_response(400)
                self.end_headers()
                return
            _eprint(f"[callback-srv] OK job_id={payload.get('job_id')} status={payload.get('status')}")
            captured.append(payload)
            self.send_response(200)
            self.end_headers()
            done_event.set()

    class _ReusingServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    server = _ReusingServer((host, port), _Handler)
    _eprint(f"listening for callback on http://{host}:{port}/webhook (timeout {timeout}s)")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        done_event.wait(timeout=timeout)
    finally:
        server.shutdown()
        server.server_close()
    return captured[0] if captured else None


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _common_args(p):
    p.add_argument("--pdf", required=True, help="Caminho do PDF a extrair")
    p.add_argument("--schema", default="tiss-medico", help="System name do schema")
    p.add_argument("--apicast", default=os.getenv("APICAST_URL", DEFAULT_APICAST))
    p.add_argument("--token-url", default=os.getenv("SSO_TOKEN_URL", DEFAULT_SSO_TOKEN))
    p.add_argument("--client-id", default=os.getenv("CLIENT_ID", ""))
    p.add_argument("--client-secret", default=os.getenv("CLIENT_SECRET", ""))


def main():
    parser = argparse.ArgumentParser(description="pdf-extractor async client demo")
    sub = parser.add_subparsers(dest="mode", required=True)

    p_poll = sub.add_parser("poll", help="Submete e polla ate concluir")
    _common_args(p_poll)
    p_poll.add_argument("--interval", type=int, default=int(os.getenv("POLL_INTERVAL_SECONDS", "5")))
    p_poll.add_argument("--timeout", type=int, default=600)

    p_cb = sub.add_parser("callback", help="Submete e aguarda webhook assinado")
    _common_args(p_cb)
    p_cb.add_argument("--listen-host", default="0.0.0.0")
    p_cb.add_argument("--listen-port", type=int, default=9000)
    p_cb.add_argument("--callback-url", required=True, help="URL publica que o backend vai chamar (deve bater com o que o pod alcanca)")
    p_cb.add_argument("--timeout", type=int, default=int(os.getenv("CALLBACK_TIMEOUT_SECONDS", "300")))

    args = parser.parse_args()

    if not args.client_id or not args.client_secret:
        parser.error("Pass --client-id and --client-secret or set CLIENT_ID/CLIENT_SECRET env vars")

    _eprint(f"[step 1] obtendo token OIDC de {args.token_url}")
    token = get_token(args.client_id, args.client_secret, args.token_url)
    _eprint(f"  token ok (len={len(token)})")

    if args.mode == "poll":
        _eprint(f"[step 2] submit async pdf={args.pdf} schema={args.schema}")
        accepted = submit_async(args.apicast, token, args.pdf, args.schema)
        _eprint(f"  accepted job_id={accepted['job_id']} expires_at={accepted.get('expires_at')}")
        _eprint(f"[step 3] polling (interval={args.interval}s, timeout={args.timeout}s)")
        final = poll_until_done(args.apicast, token, accepted["job_id"], args.interval, args.timeout)
        _eprint(f"[step 4] job_id={final.get('job_id')} status={final.get('status')}")
        if final.get("status") == "done":
            json.dump(final.get("result", {}), sys.stdout, ensure_ascii=False, indent=2)
            sys.stdout.write("\n")
            sys.exit(0)
        else:
            sys.exit(1)

    # mode == callback
    secret = secrets.token_hex(16)
    _eprint(f"[step 2] starting callback server on {args.listen_host}:{args.listen_port}")
    done_event = threading.Event()
    captured: list = []
    server_thread = threading.Thread(
        target=lambda: run_callback_server(
            args.listen_host, args.listen_port, secret, done_event, captured, args.timeout
        ),
        daemon=True,
    )
    server_thread.start()
    # pequeno settle pra socket subir
    time.sleep(0.3)

    _eprint(f"[step 3] submit async pdf={args.pdf} schema={args.schema} callback_url={args.callback_url}")
    accepted = submit_async(
        args.apicast,
        token,
        args.pdf,
        args.schema,
        callback_url=args.callback_url,
        callback_secret=secret,
    )
    _eprint(f"  accepted job_id={accepted['job_id']}")
    _eprint(f"[step 4] aguardando callback (timeout {args.timeout}s)")

    server_thread.join(timeout=args.timeout + 5)
    if not captured:
        _eprint("ERRO: callback nunca chegou dentro do timeout")
        sys.exit(2)
    payload = captured[0]
    _eprint(f"[step 5] callback recebido status={payload.get('status')}")
    if payload.get("status") == "done":
        json.dump(payload.get("result", {}), sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
        sys.exit(0)
    else:
        sys.exit(1)


if __name__ == "__main__":
    main()
