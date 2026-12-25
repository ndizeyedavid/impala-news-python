"""Tests for admin-managed popups (CRUD, targeting fields, tracking, auth)."""

from __future__ import annotations

import uuid

from tests.conftest import forge_token


async def test_popups_validation_and_crud_flow(client, admin_headers, db):
    unique = uuid.uuid4().hex[:8]
    author = forge_token(1, "author@test.local", "author")

    # Public active endpoint does not require auth.
    active = await client.get("/api/popups/active")
    assert active.status_code == 200
    assert active.json()["success"] is True

    # Admin endpoints require admin role.
    assert (await client.get("/api/popups")).status_code == 401
    assert (await client.get("/api/popups", headers={"Authorization": f"Bearer {author}"})).status_code == 403

    # Validation errors.
    missing = await client.post("/api/popups", headers=admin_headers, json={})
    assert missing.status_code == 400
    assert missing.json() == {"success": False, "error": "Title and body are required"}
    bad_format = await client.post(
        "/api/popups",
        headers=admin_headers,
        json={"title": "T", "body": "B", "format": "toast"},
    )
    assert bad_format.status_code == 400
    assert bad_format.json()["error"] == "Invalid popup format"
    bad_scroll = await client.post(
        "/api/popups",
        headers=admin_headers,
        json={"title": "T", "body": "B", "triggerType": "scroll", "triggerValue": 150},
    )
    assert bad_scroll.status_code == 400
    bad_link = await client.post(
        "/api/popups",
        headers=admin_headers,
        json={"title": "T", "body": "B", "ctaAction": "link", "ctaLabel": "Go"},
    )
    assert bad_link.status_code == 400
    bad_category = await client.post(
        "/api/popups",
        headers=admin_headers,
        json={"title": "T", "body": "B", "pageTarget": "category"},
    )
    assert bad_category.status_code == 400

    created = await client.post(
        "/api/popups",
        headers=admin_headers,
        json={
            "title": f"Popup {unique}",
            "body": "Check out our advertising opportunities.",
            "imageUrl": "https://example.com/popup.png",
            "ctaLabel": "Learn more",
            "ctaUrl": "https://example.com/advertise",
            "ctaAction": "link",
            "format": "modal",
            "pageTarget": "home",
            "triggerType": "delay",
            "triggerValue": 3,
            "frequency": "once_per_day",
            "priority": 5,
            "isActive": True,
        },
    )
    assert created.status_code == 201, created.text
    popup = created.json()["popup"]
    popup_id = popup["id"]
    try:
        assert popup["title"] == f"Popup {unique}"
        assert popup["format"] == "modal"
        assert popup["pageTarget"] == "home"
        assert popup["frequency"] == "once_per_day"
        assert popup["priority"] == 5
        assert popup["impressions"] == 0 and popup["clicks"] == 0 and popup["dismissals"] == 0
        assert popup["startsAt"] is None and popup["endsAt"] is None

        active_now = await client.get("/api/popups/active")
        assert any(p["id"] == popup_id for p in active_now.json()["popups"])

        # Tracking counters.
        imp = await client.post(f"/api/popups/{popup_id}/impression")
        assert imp.status_code == 200 and imp.json() == {"success": True, "impressions": 1}
        click = await client.post(f"/api/popups/{popup_id}/click")
        assert click.json() == {"success": True, "clicks": 1}
        dismiss = await client.post(f"/api/popups/{popup_id}/dismiss")
        assert dismiss.json() == {"success": True, "dismissals": 1}
        missing_track = await client.post("/api/popups/999999/impression")
        assert missing_track.status_code == 404
        assert missing_track.json() == {"success": False, "error": "Popup not found"}
        bad_track = await client.post("/api/popups/abc/impression")
        assert bad_track.status_code == 400

        # Admin list sees stats.
        listing = await client.get("/api/popups", headers=admin_headers)
        assert listing.status_code == 200
        item = next(p for p in listing.json()["popups"] if p["id"] == popup_id)
        assert item["impressions"] == 1 and item["clicks"] == 1 and item["dismissals"] == 1

        # Update: deactivate + switch to banner.
        updated = await client.put(
            f"/api/popups/{popup_id}",
            headers=admin_headers,
            json={"isActive": False, "format": "banner", "ctaAction": "feedback"},
        )
        assert updated.status_code == 200, updated.text
        updated_popup = updated.json()["popup"]
        assert updated_popup["isActive"] is False
        assert updated_popup["format"] == "banner"
        assert updated_popup["ctaAction"] == "feedback"
        assert updated_popup["title"] == f"Popup {unique}"  # unspecified fields preserved

        active_after_off = await client.get("/api/popups/active")
        assert all(p["id"] != popup_id for p in active_after_off.json()["popups"])

        # Scheduling: future start excludes it even when active.
        scheduled = await client.put(
            f"/api/popups/{popup_id}",
            headers=admin_headers,
            json={"isActive": True, "startsAt": "2030-01-01T00:00:00.000Z"},
        )
        assert scheduled.status_code == 200
        active_future = await client.get("/api/popups/active")
        assert all(p["id"] != popup_id for p in active_future.json()["popups"])

        # Invalid scheduling date.
        bad_date = await client.put(
            f"/api/popups/{popup_id}", headers=admin_headers, json={"startsAt": "not-a-date"}
        )
        assert bad_date.status_code == 400
        bad_range = await client.put(
            f"/api/popups/{popup_id}",
            headers=admin_headers,
            json={
                "startsAt": "2030-02-01T00:00:00.000Z",
                "endsAt": "2030-01-01T00:00:00.000Z",
            },
        )
        assert bad_range.status_code == 400

        # Delete.
        deleted = await client.delete(f"/api/popups/{popup_id}", headers=admin_headers)
        assert deleted.status_code == 200
        assert deleted.json() == {"success": True, "message": "Popup deleted successfully"}
        again = await client.delete(f"/api/popups/{popup_id}", headers=admin_headers)
        assert again.status_code == 404
        assert again.json() == {"success": False, "error": "Popup not found"}
    finally:
        await db.execute("DELETE FROM popups WHERE id = $1", popup_id)


async def test_popup_newsletter_cta_action(client, admin_headers, db):
    unique = uuid.uuid4().hex[:8]
    created = await client.post(
        "/api/popups",
        headers=admin_headers,
        json={
            "title": f"Newsletter {unique}",
            "body": "Get our weekly digest in your inbox.",
            "ctaAction": "newsletter",
            "ctaLabel": "Join the briefing",
            "ctaUrl": None,
            "format": "modal",
        },
    )
    assert created.status_code == 201, created.text
    popup = created.json()["popup"]
    popup_id = popup["id"]
    try:
        assert popup["ctaAction"] == "newsletter"
        assert popup["ctaLabel"] == "Join the briefing"
        assert popup["ctaUrl"] is None

        # Newsletter action without a custom button label is also valid.
        updated = await client.put(
            f"/api/popups/{popup_id}",
            headers=admin_headers,
            json={"ctaLabel": None},
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["popup"]["ctaAction"] == "newsletter"
        assert updated.json()["popup"]["ctaLabel"] is None

        # Unknown CTA actions are still rejected.
        invalid = await client.put(
            f"/api/popups/{popup_id}",
            headers=admin_headers,
            json={"ctaAction": "subscribe"},
        )
        assert invalid.status_code == 400
        assert invalid.json()["error"] == "Invalid CTA action"
    finally:
        await db.execute("DELETE FROM popups WHERE id = $1", popup_id)
