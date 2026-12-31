"""In-memory stale-while-revalidate cache for public GET endpoints.

Admin/authenticated requests always bypass the cache. Content mutations clear it
locally; the FastAPI backup uses shorter TTLs because admin writes normally go
through the primary Express server.
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass

import httpx
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import settings
from app.core.security import decode_token

logger = logging.getLogger("impala.cache")

REFRESH_HEADER = "x-impala-cache-refresh"
REFRESH_TOKEN = secrets.token_hex(16)
MAX_ENTRIES = 256
MAX_ENTRY_BYTES = 4_000_000
MAX_TOTAL_BYTES = 32_000_000

# Backup server: shorter TTLs (~30-60s) since admin writes hit Express first.
SLUG_POLICY = (60.0, 300.0)
DEFAULT_POLICY = (30.0, 300.0)
ADMIN_POLICY = (30.0, 300.0)

_ARTICLE_SLUG = re.compile(r"^/api/articles/slug/[^/]+$")
_CACHEABLE_PATHS = [
    re.compile(r"^/api/articles$"),
    re.compile(r"^/api/articles/latest$"),
    re.compile(r"^/api/articles/featured$"),
    re.compile(r"^/api/articles/breaking/all$"),
    re.compile(r"^/api/articles/search$"),
    re.compile(r"^/api/articles/\d+/comments$"),
    re.compile(r"^/api/articles/\d+/ai-summary$"),
    re.compile(r"^/api/categories$"),
    re.compile(r"^/api/categories/[^/]+$"),
    re.compile(r"^/api/ads$"),
    re.compile(r"^/api/ads/\d+$"),
    re.compile(r"^/api/advertisements$"),
    re.compile(r"^/api/advertisements/featured$"),
    re.compile(r"^/api/advertisements/\d+$"),
    re.compile(r"^/api/auctions$"),
    re.compile(r"^/api/auctions/\d+$"),
]

# Authenticated admin read endpoints (dashboard, analytics, inboxes, etc.).
_ADMIN_PATHS = [
    re.compile(r"^/api/articles$"),
    re.compile(r"^/api/categories$"),
    re.compile(r"^/api/comments$"),
    re.compile(r"^/api/ads$"),
    re.compile(r"^/api/advertisements$"),
    re.compile(r"^/api/auctions$"),
    re.compile(r"^/api/newsletter$"),
    re.compile(r"^/api/newsletter/broadcasts$"),
    re.compile(r"^/api/feedback$"),
    re.compile(r"^/api/contact$"),
    re.compile(r"^/api/media$"),
    re.compile(r"^/api/popups$"),
]

_INVALIDATION_RULES = [
    (("POST",), re.compile(r"^/api/articles$")),
    (("PUT", "DELETE"), re.compile(r"^/api/articles/\d+$")),
    (("PATCH",), re.compile(r"^/api/articles/\d+/breaking$")),
    (("POST",), re.compile(r"^/api/articles/\d+/comments$")),
    (("POST",), re.compile(r"^/api/articles/\d+/audio$")),
    (("PATCH", "DELETE"), re.compile(r"^/api/comments/\d+$")),
    (("POST",), re.compile(r"^/api/categories$")),
    (("POST", "PUT", "DELETE"), re.compile(r"^/api/ads(?:/\d+)?$")),
    (("POST", "PUT", "DELETE"), re.compile(r"^/api/advertisements(?:/\d+)?$")),
    (("POST", "PUT", "DELETE"), re.compile(r"^/api/auctions(?:/\d+)?$")),
    (("POST",), re.compile(r"^/api/auctions/\d+/bid$")),
    (("PATCH", "DELETE"), re.compile(r"^/api/contact/\d+$")),
    (("PATCH", "DELETE"), re.compile(r"^/api/feedback/\d+$")),
    (("POST",), re.compile(r"^/api/feedback/read-all$")),
    (("POST",), re.compile(r"^/api/popups$")),
    (("PUT", "DELETE"), re.compile(r"^/api/popups/\d+$")),
    (("POST",), re.compile(r"^/api/contact$")),
    (("POST",), re.compile(r"^/api/feedback$")),
    (("POST",), re.compile(r"^/api/media/register$")),
    (("POST",), re.compile(r"^/api/media/\d+/use$")),
    (("DELETE",), re.compile(r"^/api/media/\d+$")),
    (("POST",), re.compile(r"^/api/newsletter/subscribe$")),
    (("PATCH",), re.compile(r"^/api/newsletter/\d+/toggle$")),
    (("DELETE",), re.compile(r"^/api/newsletter/\d+$")),
    (("POST",), re.compile(r"^/api/newsletter/send$")),
    (("POST",), re.compile(r"^/api/newsletter/send-digest$")),
    (("POST",), re.compile(r"^/api/ai-summaries/\d+/regenerate$")),
    (("PATCH",), re.compile(r"^/api/ai-summaries/\d+$")),
    (("DELETE",), re.compile(r"^/api/ai-summaries/\d+$")),
]


@dataclass
class CacheEntry:
    status: int
    body: bytes
    content_type: str
    expires_fresh: float
    expires_stale: float


def cache_policy(path: str) -> tuple[float, float] | None:
    if _ARTICLE_SLUG.fullmatch(path):
        return SLUG_POLICY
    if any(pattern.fullmatch(path) for pattern in _CACHEABLE_PATHS):
        return DEFAULT_POLICY
    return None


def should_invalidate(method: str, path: str) -> bool:
    method = method.upper()
    if method in ("GET", "HEAD", "OPTIONS"):
        return False
    return any(method in methods and pattern.fullmatch(path) for methods, pattern in _INVALIDATION_RULES)


class PublicCache:
    def __init__(self) -> None:
        self._store: OrderedDict[str, CacheEntry] = OrderedDict()
        self._total_bytes = 0
        self.generation = 0
        self._refreshing: set[str] = set()

    def clear(self) -> None:
        self._store.clear()
        self._total_bytes = 0
        self.generation += 1

    def get(self, key: str) -> CacheEntry | None:
        return self._store.get(key)

    def delete(self, key: str) -> None:
        entry = self._store.pop(key, None)
        if entry is not None:
            self._total_bytes -= len(entry.body)

    def set(self, key: str, entry: CacheEntry) -> None:
        if key in self._store:
            self.delete(key)
        self._store[key] = entry
        self._total_bytes += len(entry.body)
        while len(self._store) > MAX_ENTRIES or self._total_bytes > MAX_TOTAL_BYTES:
            oldest_key = next(iter(self._store))
            if oldest_key == key:
                break
            self.delete(oldest_key)


public_cache = PublicCache()


class PublicCacheMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", ""))
        headers = Headers(scope=scope)
        internal = headers.get(REFRESH_HEADER) == REFRESH_TOKEN

        if method != "GET":
            if not internal and should_invalidate(method, path):

                async def send_invalidate(message: Message) -> None:
                    if message["type"] == "http.response.start":
                        status = int(message.get("status", 0))
                        if 200 <= status < 300:
                            public_cache.clear()
                    await send(message)

                await self.app(scope, receive, send_invalidate)
            else:
                await self.app(scope, receive, send)
            return

        authorization = headers.get("authorization")
        scope_name = "public"
        policy: tuple[float, float] | None
        if authorization:
            # Authenticated requests are only cached for admin GET read endpoints,
            # and only after validating an admin/superadmin JWT.
            if not authorization.startswith("Bearer "):
                await self.app(scope, receive, send)
                return
            try:
                payload = decode_token(authorization[7:])
            except Exception:
                await self.app(scope, receive, send)
                return
            if payload.get("role") not in ("admin", "superadmin"):
                await self.app(scope, receive, send)
                return
            if not any(pattern.fullmatch(path) for pattern in _ADMIN_PATHS):
                await self.app(scope, receive, send)
                return
            scope_name = "admin"
            policy = ADMIN_POLICY
        else:
            policy = cache_policy(path)
        if policy is None:
            await self.app(scope, receive, send)
            return

        query = scope.get("query_string", b"").decode("latin-1")
        base_key = f"{path}?{query}" if query else path
        key = f"{scope_name}:{base_key}"
        now = time.monotonic()

        if not internal:
            entry = public_cache.get(key)
            if entry is not None:
                if now < entry.expires_fresh:
                    await self._send_cached(send, entry, "HIT")
                    return
                if now < entry.expires_stale:
                    await self._send_cached(send, entry, "STALE")
                    if scope_name == "admin":
                        self._schedule_refresh(key, scope, authorization)
                    else:
                        self._schedule_refresh(key, scope)
                    return
                public_cache.delete(key)

        start_generation = public_cache.generation
        status_code = 0
        content_type = ""
        chunks: list[bytes] = []
        cache_tag = b"REFRESH" if internal else b"MISS"

        async def send_capture(message: Message) -> None:
            nonlocal status_code, content_type
            if message["type"] == "http.response.start":
                status_code = int(message.get("status", 0))
                response_headers = message.get("headers", [])
                captured = Headers(raw=response_headers)
                content_type = captured.get("content-type", "")
                filtered = [
                    (key_bytes, value_bytes)
                    for key_bytes, value_bytes in response_headers
                    if key_bytes.lower() != b"x-cache"
                ]
                filtered.append((b"x-cache", cache_tag))
                message["headers"] = filtered
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))
                if not message.get("more_body", False):
                    body = b"".join(chunks)
                    if (
                        status_code == 200
                        and "application/json" in content_type.lower()
                        and len(body) <= MAX_ENTRY_BYTES
                        and start_generation == public_cache.generation
                    ):
                        fresh_for, stale_for = policy
                        stored_at = time.monotonic()
                        public_cache.set(
                            key,
                            CacheEntry(
                                status=status_code,
                                body=body,
                                content_type=content_type,
                                expires_fresh=stored_at + fresh_for,
                                expires_stale=stored_at + fresh_for + stale_for,
                            ),
                        )
            await send(message)

        await self.app(scope, receive, send_capture)

    async def _send_cached(self, send: Send, entry: CacheEntry, tag: str) -> None:
        headers = [
            (b"content-type", entry.content_type.encode("latin-1")),
            (b"content-length", str(len(entry.body)).encode("ascii")),
            (b"x-cache", tag.encode("ascii")),
        ]
        await send({"type": "http.response.start", "status": entry.status, "headers": headers})
        await send({"type": "http.response.body", "body": entry.body})

    def _schedule_refresh(self, key: str, scope: Scope, authorization: str | None = None) -> None:
        if not settings.public_cache_refresh_enabled:
            return
        if key in public_cache._refreshing:
            return
        public_cache._refreshing.add(key)
        asyncio.create_task(self._refresh(key, scope, authorization))

    async def _refresh(self, key: str, scope: Scope, authorization: str | None = None) -> None:
        try:
            server = scope.get("server") or ("127.0.0.1", settings.port)
            port = int(server[1]) if server and server[1] else settings.port
            raw_path = scope.get("raw_path")
            path = raw_path.decode("latin-1") if raw_path else str(scope.get("path", ""))
            query = scope.get("query_string", b"").decode("latin-1")
            url = f"http://127.0.0.1:{port}{path}" + (f"?{query}" if query else "")
            refresh_headers = {REFRESH_HEADER: REFRESH_TOKEN}
            if authorization:
                refresh_headers["authorization"] = authorization
            async with httpx.AsyncClient(timeout=20.0) as client:
                await client.get(url, headers=refresh_headers)
        except Exception as exc:  # pragma: no cover - best-effort background refresh
            logger.debug("Public cache refresh failed for %s: %s", key, exc)
        finally:
            public_cache._refreshing.discard(key)


__all__ = [
    "CacheEntry",
    "PublicCache",
    "PublicCacheMiddleware",
    "cache_policy",
    "public_cache",
    "should_invalidate",
]
