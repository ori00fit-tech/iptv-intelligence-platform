"""ASGI middleware applied to every request: Host and Origin validation,
authentication, body-size limits and security headers."""
from __future__ import annotations

import ipaddress
from http.cookies import CookieError, SimpleCookie
from typing import Iterable, Optional
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse, RedirectResponse

from .auth import COOKIE_NAME, AuthManager

PUBLIC_PATHS = {"/login", "/api/health", "/api/auth/login",
                "/static/login.js", "/static/style.css"}
LOGIN_BODY_LIMIT = 4096
RESTORE_BODY_LIMIT = 256 * 1024 * 1024

_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
}


class BodyTooLarge(Exception):
    pass


def session_token(headers: Headers) -> Optional[str]:
    try:
        morsel = SimpleCookie(headers.get("cookie", "")).get(COOKIE_NAME)
    except CookieError:
        return None
    return morsel.value if morsel else None


def host_is_allowed(host_header: str, allowed_names: Iterable[str]) -> bool:
    """IP literals are safe: DNS rebinding always arrives with a hostname."""
    try:
        parts = urlsplit("//" + host_header)
        host, _ = parts.hostname, parts.port
    except ValueError:
        return False
    if not host or parts.netloc != host_header or "@" in host_header:
        return False
    if host == "localhost" or host in allowed_names:
        return True
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


class SecurityMiddleware:
    def __init__(self, app, *, auth: AuthManager, allowed_hosts: Iterable[str],
                 max_body_bytes: int):
        self.app = app
        self.auth = auth
        self.allowed_hosts = {h.lower() for h in allowed_hosts}
        self.max_body = max_body_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            return await send({"type": "websocket.close", "code": 1008})

        path = scope["path"]
        started = too_large = False

        async def guarded_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                if too_large:
                    message["status"] = 413
                headers = MutableHeaders(scope=message)
                for k, v in _HEADERS.items():
                    headers[k] = v
                if not path.startswith("/static/"):
                    headers.setdefault("Cache-Control", "no-store")
            await send(message)

        headers = Headers(scope=scope)
        limit = {"/api/auth/login": LOGIN_BODY_LIMIT,
                 "/api/restore": RESTORE_BODY_LIMIT}.get(path, self.max_body)
        refusal = self._refuse(scope["method"], path, headers, limit)
        if refusal is not None:
            return await refusal(scope, receive, guarded_send)

        received = 0

        async def limited_receive():
            nonlocal received, too_large
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit:
                too_large = True
                raise BodyTooLarge
            return message

        try:
            await self.app(scope, limited_receive, guarded_send)
        except BodyTooLarge:
            if not started:
                await _error(413, "Upload is too large.")(scope, receive, guarded_send)

    def _refuse(self, method: str, path: str, headers: Headers, limit: int):
        hosts = headers.getlist("host")
        if len(hosts) != 1 or not host_is_allowed(hosts[0].lower(), self.allowed_hosts):
            return _error(400, "Unrecognized Host header.")
        if method not in ("GET", "HEAD") or path.startswith("/api/"):
            origin = headers.get("origin")
            if origin is not None:
                try:
                    p = urlsplit(origin)
                    same = (p.scheme in ("http", "https")
                            and p.netloc.lower() == hosts[0].lower())
                except ValueError:
                    same = False
                if not same:
                    return _error(403, "Cross-origin request refused.")
            if headers.get("sec-fetch-site", "none") not in ("same-origin", "none"):
                return _error(403, "Cross-origin request refused.")
        if path not in PUBLIC_PATHS and self.auth.device_for(session_token(headers)) is None:
            if method == "GET" and path == "/":
                return RedirectResponse("/login", status_code=303)
            return _error(401, "Pair this device first.")
        length = headers.get("content-length")
        if length is not None and (not length.isdigit() or int(length) > limit):
            return _error(413, "Upload is too large.")
        return None


def _error(status: int, detail: str) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status)
