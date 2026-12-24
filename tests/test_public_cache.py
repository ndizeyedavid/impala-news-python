"""Tests for the public GET cache middleware (hit, invalidation, auth bypass)."""

from __future__ import annotations

import time
import uuid

from app.core.public_cache import CacheEntry, cache_policy, public_cache, should_invalidate


def test_cache_policy_and_invalidation_rules():
    assert cache_policy("/api/articles") == (30.0, 300.0)
    assert cache_policy("/api/articles/latest") == (30.0, 300.0)
    assert cache_policy("/api/articles/slug/hello-world") == (60.0, 300.0)
    assert cache_policy("/api/articles/123/comments") == (30.0, 300.0)
    assert cache_policy("/api/categories") == (30.0, 300.0)
    assert cache_policy("/api/ads/9") == (30.0, 300.0)
    assert cache_policy("/api/articles/123") is None
    assert cache_policy("/api/auth/me") is None
    assert cache_policy("/api/newsletter") is None

    assert should_invalidate("POST", "/api/articles")
    assert should_invalidate("PUT", "/api/articles/12")
    assert should_invalidate("DELETE", "/api/articles/12")
    assert should_invalidate("PATCH", "/api/articles/12/breaking")
    assert should_invalidate("POST", "/api/articles/12/comments")
    assert should_invalidate("PATCH", "/api/comments/5")
    assert should_invalidate("POST", "/api/auctions/3/bid")
    assert not should_invalidate("POST", "/api/articles/12/view")
    assert not should_invalidate("POST", "/api/articles/12/listen")
    assert not should_invalidate("POST", "/api/ads/9/click")
    assert not should_invalidate("POST", "/api/ads/9/impression")
    assert not should_invalidate("GET", "/api/articles")


async def test_cache_hit_and_auth_bypass(client, admin_headers):
    url = "/api/articles/latest?limit=3"
    first = await client.get(url)
    assert first.status_code == 200
    assert first.headers.get("x-cache") == "MISS"
    assert "content-security-policy" in first.headers
    assert first.headers.get("access-control-allow-origin") == "*"

    second = await client.get(url)
    assert second.status_code == 200
    assert second.headers.get("x-cache") == "HIT"
    assert second.content == first.content
    assert second.headers.get("content-type") == first.headers.get("content-type")

    # Authenticated/admin requests always bypass the public cache.
    bypass = await client.get("/api/articles?status=all&limit=1", headers=admin_headers)
    assert bypass.status_code == 200
    assert bypass.headers.get("x-cache") is None
    bypass_again = await client.get("/api/articles?status=all&limit=1", headers=admin_headers)
    assert bypass_again.headers.get("x-cache") is None

    # A non-cacheable public route is never marked/cached.
    detail = await client.get("/api/articles/746")
    if detail.status_code == 200:
        assert detail.headers.get("x-cache") is None


async def test_cache_invalidated_by_content_mutation(client, admin_headers, db):
    url = "/api/categories"
    first = await client.get(url)
    assert first.headers.get("x-cache") == "MISS"
    assert (await client.get(url)).headers.get("x-cache") == "HIT"

    name = f"Cache Test {uuid.uuid4().hex[:8]}"
    created = await client.post(
        "/api/categories", headers=admin_headers, json={"name": name, "description": "cache test"}
    )
    cat_id = created.json()["category"]["id"]
    try:
        after = await client.get(url)
        assert after.headers.get("x-cache") == "MISS"
        assert any(c["id"] == cat_id for c in after.json()["categories"])
        assert (await client.get(url)).headers.get("x-cache") == "HIT"
    finally:
        await db.execute("DELETE FROM categories WHERE id = $1", cat_id)

    # Tracking calls must not clear the cache.
    public_cache.set(
        "/api/articles/latest?limit=2",
        CacheEntry(
            status=200,
            body=b'{"success":true,"data":[]}',
            content_type="application/json; charset=utf-8",
            expires_fresh=time.monotonic() + 30,
            expires_stale=time.monotonic() + 300,
        ),
    )
    await client.post("/api/articles/746/view")
    tracked = await client.get("/api/articles/latest?limit=2")
    assert tracked.headers.get("x-cache") == "HIT"
