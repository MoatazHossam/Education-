"""Security controls of the local dashboard.

* Host-header allow-list (loopback names only unless ``server.allow_remote``) - blocks DNS rebinding.
* Per-installation API token (``data/.cia_api_token``) required in the ``X-CIA-Token`` header for every
  state-changing request. A cross-site page cannot read the token (same-origin policy) and cannot send a
  custom header without a CORS pre-flight, which CIA never answers - this prevents CSRF.
* Same-origin check on the ``Origin`` header of state-changing requests (defence in depth).
* No CORS headers are ever sent.
"""

from __future__ import annotations

import hmac
import secrets
from pathlib import Path
from urllib.parse import urlparse

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse

from cia.core.config import CIASettings

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}
TOKEN_HEADER = "X-CIA-Token"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def token_path(settings: CIASettings) -> Path:
    return settings.data_dir / ".cia_api_token"


def get_or_create_token(settings: CIASettings) -> str:
    path = token_path(settings)
    try:
        if path.exists():
            tok = path.read_text(encoding="ascii").strip()
            if len(tok) >= 32:
                return tok
        path.parent.mkdir(parents=True, exist_ok=True)
        tok = secrets.token_urlsafe(32)
        path.write_text(tok, encoding="ascii")
        return tok
    except OSError:
        # Read-only data directory: fall back to a per-process token (pages still work).
        return secrets.token_urlsafe(32)


def _host_only(host_header: str) -> str:
    h = host_header.strip().lower()
    if h.startswith("["):
        end = h.find("]")
        return h[: end + 1] if end != -1 else h
    if h.count(":") == 1:
        return h.split(":", 1)[0]
    return h


class LocalSecurityMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, settings: CIASettings, token: str) -> None:
        super().__init__(app)
        self.allow_any_host = bool(settings.server.allow_remote)
        self.allowed = set(LOOPBACK_HOSTS)
        if settings.server.allow_remote:
            self.allowed.add(settings.server.host.lower())
        self.token = token

    async def dispatch(self, request: Request, call_next):
        host = _host_only(request.headers.get("host", ""))
        if not self.allow_any_host and host not in self.allowed:
            return PlainTextResponse("Invalid host header (CIA only answers on localhost).", status_code=400)
        if request.method not in SAFE_METHODS:
            origin = request.headers.get("origin")
            if origin and origin != "null":
                o_host = (urlparse(origin).hostname or "").lower()
                if not self.allow_any_host and o_host not in {h.strip("[]") for h in self.allowed}:
                    return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
            sent = request.headers.get(TOKEN_HEADER, "")
            if not sent or not hmac.compare_digest(sent, self.token):
                return JSONResponse({"detail": f"missing or invalid {TOKEN_HEADER} header"}, status_code=403)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        )
        return response
