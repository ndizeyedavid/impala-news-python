"""ASGI middleware replicating helmet, cors() and body-size limits."""

from __future__ import annotations

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import global_500_payload, json_response

HELMET_HEADERS: dict[str, str] = {
    "Content-Security-Policy": (
        "default-src 'self';base-uri 'self';font-src 'self' https: data:;form-action 'self';"
        "frame-ancestors 'self';img-src 'self' data:;object-src 'none';script-src 'self';"
        "script-src-attr 'none';style-src 'self' https: 'unsafe-inline';upgrade-insecure-requests"
    ),
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Origin-Agent-Cluster": "?1",
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=15552000; includeSubDomains",
    "X-Content-Type-Options": "nosniff",
    "X-DNS-Prefetch-Control": "off",
    "X-Download-Options": "noopen",
    "X-Frame-Options": "SAMEORIGIN",
    "X-Permitted-Cross-Domain-Policies": "none",
    "X-XSS-Protection": "0",
}

DOCS_CSP = (
    "default-src 'self';img-src 'self' data: https://fastapi.tiangolo.com https://cdn.jsdelivr.net;"
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net;"
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net;"
    "font-src 'self' https: data:;connect-src 'self' https://cdn.jsdelivr.net;"
    "frame-ancestors 'self'"
)

DOC_PREFIXES = ("/docs", "/redoc", "/openapi.json")


class SecurityHeadersMiddleware:
    """Apply the helmet header set to every HTTP response (including errors)."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path: str = scope.get("path", "")
        is_docs = path == "/openapi.json" or path.startswith("/docs") or path.startswith("/redoc")
        is_static = path.startswith("/static")
        is_uploads = path.startswith("/uploads")

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(raw=message["headers"])
                for key, value in HELMET_HEADERS.items():
                    if key == "Content-Security-Policy" and is_docs:
                        value = DOCS_CSP
                    headers[key] = value
                if is_static:
                    headers["Cross-Origin-Resource-Policy"] = "cross-origin"
                status = message.get("status", 200)
                if status < 400:
                    if is_static and "cache-control" not in headers:
                        headers["Cache-Control"] = "public, max-age=604800"
                    elif is_uploads and "cache-control" not in headers:
                        headers["Cache-Control"] = "public, max-age=0"
            await send(message)

        await self.app(scope, receive, send_wrapper)


class ExpressCorsMiddleware:
    """Wildcard CORS with 204 preflight responses matching Express' cors()."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_headers = Headers(scope=scope)
        if scope.get("method") == "OPTIONS":
            raw_headers: list[tuple[bytes, bytes]] = [
                (b"access-control-allow-origin", b"*"),
                (b"access-control-allow-methods", b"GET,HEAD,PUT,PATCH,POST,DELETE"),
                (b"vary", b"Access-Control-Request-Headers"),
                (b"content-length", b"0"),
            ]
            requested = request_headers.get("access-control-request-headers")
            if requested:
                raw_headers.append((b"access-control-allow-headers", requested.encode("latin-1")))
            await send({"type": "http.response.start", "status": 204, "headers": raw_headers})
            await send({"type": "http.response.body", "body": b""})
            return

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(raw=message["headers"])
                headers["Access-Control-Allow-Origin"] = "*"
            await send(message)

        await self.app(scope, receive, send_wrapper)


class BodyLimitMiddleware:
    """Approximate express.json/urlencoded 100kb limit (except uploads)."""

    MAX_BYTES = 100 * 1024

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path: str = scope.get("path", "")
        if path.startswith("/api/upload"):
            await self.app(scope, receive, send)
            return
        method = scope.get("method", "GET").upper()
        if method in ("POST", "PUT", "PATCH", "DELETE"):
            headers = Headers(scope=scope)
            mime = headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if (
                mime == "application/json"
                or mime.endswith("+json")
                or mime == "application/x-www-form-urlencoded"
            ):
                length_raw = headers.get("content-length")
                try:
                    length = int(length_raw) if length_raw is not None else 0
                except ValueError:
                    length = 0
                if length > self.MAX_BYTES:
                    response = json_response(global_500_payload("request entity too large"), status_code=500)
                    await response(scope, receive, send)
                    return
        await self.app(scope, receive, send)


__all__ = [
    "BodyLimitMiddleware",
    "DOCS_CSP",
    "ExpressCorsMiddleware",
    "HELMET_HEADERS",
    "SecurityHeadersMiddleware",
]
