"""Admin changelog seen state parity tests."""

from __future__ import annotations

import pytest


@pytest.mark.asyncio
async def test_admin_changelog_seen_roundtrip(client, admin_headers, db):
    # First call also lazily creates the table if this test DB is fresh.
    initial = await client.get("/api/admin/changelog/seen", headers=admin_headers)
    assert initial.status_code == 200
    assert isinstance(initial.json()["seenIds"], list)

    admin_id = await db.fetchval(
        "SELECT id FROM users WHERE email = $1", "pytest-admin@impala.test"
    )
    await db.execute("DELETE FROM admin_changelog_seen WHERE user_id = $1", admin_id)

    try:
        first = await client.post(
            "/api/admin/changelog/seen",
            headers=admin_headers,
            json={"ids": ["release-a", "release-b", "release-a"]},
        )
        assert first.status_code == 200
        assert first.json()["seenIds"] == ["release-a", "release-b"]

        second = await client.post(
            "/api/admin/changelog/seen",
            headers=admin_headers,
            json={"ids": ["release-b", "release-c"]},
        )
        assert second.status_code == 200
        assert second.json()["seenIds"] == ["release-a", "release-b", "release-c"]

        fetched = await client.get("/api/admin/changelog/seen", headers=admin_headers)
        assert fetched.status_code == 200
        assert fetched.json()["seenIds"] == [
            "release-a",
            "release-b",
            "release-c",
        ]

        invalid = await client.post(
            "/api/admin/changelog/seen",
            headers=admin_headers,
            json={"ids": "not-a-list"},
        )
        assert invalid.status_code == 400
    finally:
        await db.execute("DELETE FROM admin_changelog_seen WHERE user_id = $1", admin_id)


async def test_admin_changelog_seen_requires_admin(client):
    response = await client.get("/api/admin/changelog/seen")
    assert response.status_code == 401
