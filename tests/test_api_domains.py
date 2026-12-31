"""Contract tests for ads, opportunities, auctions, contact, feedback, media, upload, newsletter."""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path

from app.core.config import settings
from tests.conftest import forge_token


async def _wait_job(client, headers, job_id: int):
    for _ in range(200):
        response = await client.get(f"/api/newsletter/jobs/{job_id}", headers=headers)
        assert response.status_code == 200, response.text
        job = response.json()["job"]
        if job["status"] in ("completed", "failed"):
            return job
        await asyncio.sleep(0.05)
    raise AssertionError("job did not complete")


async def test_ads_crud_privacy_and_tracking(client, admin_headers, db):
    suffix = uuid.uuid4().hex[:8]
    author = forge_token(1, "author@test.local", "author")
    assert (
        await client.post("/api/ads", json={"title": "x", "imageUrl": "https://example.com/x.png"})
    ).status_code == 401
    assert (
        await client.post(
            "/api/ads",
            headers={"Authorization": f"Bearer {author}"},
            json={"title": "x", "imageUrl": "https://example.com/x.png"},
        )
    ).status_code == 403

    bad = await client.post("/api/ads", headers=admin_headers, json={"title": "Only title"})
    assert bad.status_code == 400
    assert bad.json() == {"message": "Title, imageUrl, and an authenticated author are required"}

    created = await client.post(
        "/api/ads",
        headers=admin_headers,
        json={
            "title": f"Pytest Ad {suffix}",
            "image_url": "https://example.com/ad.png",
            "linkUrl": "https://example.com",
            "position": "banner",
            "placement": "homepage_banner",
        },
    )
    assert created.status_code == 201, created.text
    ad = created.json()["ad"]
    ad_id = ad["id"]
    try:
        assert ad["title"] == f"Pytest Ad {suffix}"
        assert ad["isActive"] is True
        assert ad["creator"]["email"]  # admin response retains creator email
        assert "description" in ad

        public = await client.get(f"/api/ads/{ad_id}")
        assert public.status_code == 200
        public_ad = public.json()["ad"]
        assert "email" not in public_ad["creator"]
        assert public_ad["creator"]["id"] == ad["createdBy"]

        admin_get = await client.get(f"/api/ads/{ad_id}", headers=admin_headers)
        assert admin_get.json()["ad"]["creator"]["email"] == ad["creator"]["email"]

        listing = await client.get("/api/ads?position=banner")
        assert listing.status_code == 200
        assert any(a["id"] == ad_id and "email" not in (a["creator"] or {}) for a in listing.json()["ads"])

        updated = await client.put(
            f"/api/ads/{ad_id}", headers=admin_headers, json={"title": "Updated Ad", "linkUrl": None}
        )
        assert updated.status_code == 200
        assert updated.json()["ad"]["title"] == "Updated Ad"
        assert updated.json()["ad"]["linkUrl"] is None

        click = await client.post(f"/api/ads/{ad_id}/click")
        assert click.json() == {"message": "Click tracked"}
        impression = await client.post(f"/api/ads/{ad_id}/impression")
        assert impression.json() == {"message": "Impression tracked"}
        # Admin requests bypass the public cache, so tracking counters are fresh.
        after = await client.get(f"/api/ads/{ad_id}", headers=admin_headers)
        assert after.json()["ad"]["clicks"] == 1
        assert after.json()["ad"]["impressions"] == 1
        public_after = await client.get(f"/api/ads/{ad_id}")
        assert public_after.status_code == 200

        missing = await client.get("/api/ads/999999")
        assert missing.status_code == 404
        assert missing.json() == {"message": "Ad not found"}
    finally:
        deleted = await client.delete(f"/api/ads/{ad_id}", headers=admin_headers)
        assert deleted.json() == {"message": "Ad deleted successfully"}
        await db.execute("DELETE FROM ads WHERE id = $1", ad_id)

    assert (await client.delete(f"/api/ads/{ad_id}", headers=admin_headers)).json() == {
        "message": "Server error"
    }


async def test_advertisements_lifecycle(client, admin_headers, db):
    suffix = uuid.uuid4().hex[:8]
    assert (await client.post("/api/advertisements", headers=admin_headers, json={})).json() == {
        "success": False,
        "error": "Missing required fields",
    }
    payload = {
        "title": f"Pytest Opportunity {suffix}",
        "fullDescription": "Great role",
        "company": "Test Co",
        "category": "jobs",
        "location": "Kigali",
        "requirements": "One\nTwo",
        "benefits": ["Pay", "Food"],
        "isFeatured": True,
        "contactPhone": "+250700000000",
    }
    created = await client.post("/api/advertisements", headers=admin_headers, json=payload)
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["message"] == "Advertisement created successfully"
    item = body["data"]
    ad_id = item["id"]
    try:
        assert item["requirements"] == '["One","Two"]'
        assert item["benefits"] == '["Pay","Food"]'
        assert item["isFeatured"] is True
        assert item["isActive"] is True

        listing = await client.get("/api/advertisements?limit=5&offset=0")
        assert listing.status_code == 200
        listing_body = listing.json()
        assert listing_body["success"] is True
        assert set(listing_body["pagination"]) == {"total", "limit", "offset", "hasMore"}
        assert any(a["id"] == ad_id for a in listing_body["data"])

        featured = await client.get("/api/advertisements/featured?limit=20")
        assert any(a["id"] == ad_id for a in featured.json()["data"])

        detail = await client.get(f"/api/advertisements/{ad_id}")
        assert detail.json()["data"]["id"] == ad_id

        view = await client.post(f"/api/advertisements/{ad_id}/view")
        assert view.json() == {"success": True, "data": {"views": 1}}
        apply = await client.post(f"/api/advertisements/{ad_id}/apply")
        assert apply.json() == {"success": True, "data": {"applicants": 1}}

        updated = await client.put(
            f"/api/advertisements/{ad_id}",
            headers=admin_headers,
            json={"title": "Updated Opportunity", "requirements": None, "expiresAt": ""},
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["data"]["title"] == "Updated Opportunity"
        assert updated.json()["data"]["requirements"] is None
        assert updated.json()["data"]["expiresAt"] is None

        missing = await client.get("/api/advertisements/999999")
        assert missing.status_code == 404
        assert missing.json() == {"success": False, "error": "Advertisement not found"}
    finally:
        deleted = await client.delete(f"/api/advertisements/{ad_id}", headers=admin_headers)
        assert deleted.json() == {"success": True, "message": "Advertisement deleted successfully"}
        await db.execute("DELETE FROM advertisements WHERE id = $1", ad_id)

    assert (await client.delete(f"/api/advertisements/{ad_id}", headers=admin_headers)).json() == {
        "success": False,
        "error": "Failed to delete advertisement",
    }


async def test_auctions_and_bids(client, admin_headers, db):
    suffix = uuid.uuid4().hex[:8]
    author = forge_token(1, "author@test.local", "author")
    payload = {
        "title": f"Pytest Auction {suffix}",
        "fullDescription": "Bidding item",
        "startingBid": 100,
        "minIncrement": 10,
        "endTime": "2030-01-01T12:00:00.000Z",
        "images": ["https://example.com/1.jpg", "", "https://example.com/2.jpg"],
        "category": "electronics",
        "condition": "new",
        "location": "Kigali",
        "isFeatured": True,
    }
    created = await client.post("/api/auctions", headers=admin_headers, json=payload)
    assert created.status_code == 201, created.text
    auction = created.json()["data"]
    auction_id = auction["id"]
    try:
        assert auction["currentBid"] == 100
        assert auction["images"] == "https://example.com/1.jpg, https://example.com/2.jpg"
        assert auction["status"] == "active"
        assert auction["sellerId"] == auction["sellerId"]

        listing = await client.get("/api/auctions?status=active&limit=100")
        assert any(a["id"] == auction_id for a in listing.json()["data"])
        detail = await client.get(f"/api/auctions/{auction_id}")
        assert detail.json()["data"]["seller"]["id"] == auction["sellerId"]

        too_low = await client.post(
            f"/api/auctions/{auction_id}/bid", headers=admin_headers, json={"amount": 90}
        )
        assert too_low.status_code == 400
        assert too_low.json() == {"success": False, "error": "Bid too low"}
        bid = await client.post(
            f"/api/auctions/{auction_id}/bid", headers=admin_headers, json={"amount": 110}
        )
        assert bid.status_code == 200, bid.text
        assert bid.json()["data"]["amount"] == 110
        after = await client.get(f"/api/auctions/{auction_id}")
        assert after.json()["data"]["currentBid"] == 110
        assert after.json()["data"]["totalBids"] == 1
        assert after.json()["data"]["bids"][0]["user"] is not None

        bad_amount = await client.post(
            f"/api/auctions/{auction_id}/bid", headers=admin_headers, json={"amount": "150"}
        )
        assert bad_amount.status_code == 500
        assert bad_amount.json() == {"success": False, "error": "Failed to place bid"}

        denied = await client.put(
            f"/api/auctions/{auction_id}",
            headers={"Authorization": f"Bearer {author}"},
            json={"title": "Hacked"},
        )
        assert denied.status_code == 403

        updated = await client.put(
            f"/api/auctions/{auction_id}", headers=admin_headers, json={"title": "Updated Auction"}
        )
        assert updated.status_code == 200
        assert updated.json()["data"]["title"] == "Updated Auction"

        missing = await client.get("/api/auctions/999999")
        assert missing.status_code == 404
        assert missing.json() == {"success": False, "error": "Not found"}
        invalid = await client.post("/api/auctions/999999/bid", headers=admin_headers, json={"amount": 100})
        assert invalid.status_code == 400
        assert invalid.json() == {"success": False, "error": "Invalid auction"}
    finally:
        deleted = await client.delete(f"/api/auctions/{auction_id}", headers=admin_headers)
        assert deleted.json() == {"success": True}
        await db.execute("DELETE FROM auctions WHERE id = $1", auction_id)

    assert (await client.delete(f"/api/auctions/{auction_id}", headers=admin_headers)).json() == {
        "success": False,
        "error": "Failed to delete",
    }


async def test_contact_form_and_admin(client, admin_headers, monkeypatch, db):
    sent: list[dict] = []

    async def fake_notify(msg):
        sent.append(msg)

    monkeypatch.setattr("app.api.routers.contact.notify_contact", fake_notify)
    suffix = uuid.uuid4().hex[:8]
    headers = {"X-Forwarded-For": f"10.9.{int(suffix[:2], 16)}.1"}

    honeypot = await client.post(
        "/api/contact",
        headers=headers,
        json={"website": "spam", "name": "Spam", "email": "spam@example.com", "message": "hello there"},
    )
    assert honeypot.status_code == 201
    assert honeypot.json() == {"success": True}

    bad_name = await client.post(
        "/api/contact", headers=headers, json={"email": "a@b.co", "message": "hello"}
    )
    assert bad_name.status_code == 400
    assert bad_name.json() == {"message": "Please enter your name."}
    bad_email = await client.post(
        "/api/contact", headers=headers, json={"name": "A", "email": "bad", "message": "hello"}
    )
    assert bad_email.json() == {"message": "Please enter a valid email address."}
    bad_msg = await client.post(
        "/api/contact", headers=headers, json={"name": "A", "email": "a@b.co", "message": "hey"}
    )
    assert bad_msg.json() == {"message": "Please write your message."}

    created = await client.post(
        "/api/contact",
        headers=headers,
        json={
            "name": "  <b>Jane</b> Doe ",
            "email": "  Jane@Example.COM ",
            "subject": " Hello\nthere ",
            "message": "Hello there\nthis is a test message",
        },
    )
    assert created.status_code == 201
    assert created.json() == {"success": True}
    await asyncio.sleep(0.05)
    assert sent and sent[-1]["email"] == "jane@example.com"
    assert sent[-1]["name"] == "Jane Doe"

    listing = await client.get("/api/contact?q=Jane", headers=admin_headers)
    assert listing.status_code == 200
    data = listing.json()
    item = next(i for i in data["items"] if i["email"] == "jane@example.com")
    item_id = item["id"]
    try:
        assert data["summary"]["unread"] >= 1
        patched = await client.patch(f"/api/contact/{item_id}", headers=admin_headers, json={"isRead": True})
        assert patched.status_code == 200
        assert patched.json()["item"]["isRead"] is True
        invalid_id = await client.patch("/api/contact/abc", headers=admin_headers, json={"isRead": True})
        assert invalid_id.status_code == 400
        assert invalid_id.json() == {"message": "Invalid id"}
    finally:
        deleted = await client.delete(f"/api/contact/{item_id}", headers=admin_headers)
        assert deleted.json() == {"success": True}
        await db.execute("DELETE FROM contact_messages WHERE email = $1", "jane@example.com")

    author = forge_token(1, "author@test.local", "author")
    assert (
        await client.get("/api/contact", headers={"Authorization": f"Bearer {author}"})
    ).status_code == 403


async def test_contact_rate_limit(client, monkeypatch):
    async def fake_notify(msg):
        return None

    monkeypatch.setattr("app.api.routers.contact.notify_contact", fake_notify)
    headers = {"X-Forwarded-For": "203.0.113.77"}
    payload = {"name": "Rate Tester", "email": "rate@example.com", "message": "Hello rate limit test"}
    for _ in range(3):
        response = await client.post("/api/contact", headers=headers, json=payload)
        assert response.status_code == 201
    limited = await client.post("/api/contact", headers=headers, json=payload)
    assert limited.status_code == 429
    assert limited.json() == {"message": "You have sent several messages. Please try again in a few minutes."}


async def test_feedback_public_and_admin(client, admin_headers, db):
    suffix = uuid.uuid4().hex[:8]
    page = f"/pytest/{suffix}"
    headers = {"X-Forwarded-For": f"198.51.100.{int(suffix[:2], 16)}"}
    invalid = await client.post("/api/feedback", headers=headers, json={"rating": 7})
    assert invalid.status_code == 400
    assert invalid.json() == {"message": "Rating must be 1 to 5"}

    created = await client.post(
        "/api/feedback",
        headers=headers,
        json={
            "rating": 5,
            "kind": "suggestion",
            "message": "  Great <b>work</b>  ",
            "liked": ["Design", "Speed", "Design"],
            "page": page,
            "device": "mobile",
            "language": "en",
        },
    )
    assert created.status_code == 201
    assert created.json() == {"success": True}

    listing = await client.get("/api/feedback?kind=written", headers=admin_headers)
    assert listing.status_code == 200
    body = listing.json()
    item = next(i for i in body["items"] if i["page"] == page)
    item_id = item["id"]
    try:
        assert item["message"] == "Great work"
        assert item["liked"] == "Design, Speed, Design"
        assert item["device"] == "mobile"
        assert set(body["summary"]) == {"count", "average", "distribution", "kinds", "unread"}
        assert set(body["summary"]["distribution"]) == {"1", "2", "3", "4", "5"}
        assert set(body["summary"]["kinds"]) == {"rating", "praise", "feedback", "suggestion"}

        patched = await client.patch(f"/api/feedback/{item_id}", headers=admin_headers, json={"isRead": True})
        assert patched.json()["item"]["isRead"] is True
        read_all = await client.post("/api/feedback/read-all", headers=admin_headers)
        assert read_all.status_code == 200
        assert read_all.json()["success"] is True
        assert isinstance(read_all.json()["updated"], int)
    finally:
        deleted = await client.delete(f"/api/feedback/{item_id}", headers=admin_headers)
        assert deleted.json() == {"success": True}
        await db.execute("DELETE FROM feedback WHERE page = $1", page)

    author = forge_token(1, "author@test.local", "author")
    assert (
        await client.get("/api/feedback", headers={"Authorization": f"Bearer {author}"})
    ).status_code == 403


async def test_feedback_rate_limit(client, db):
    headers = {"X-Forwarded-For": "203.0.113.88"}
    tag = f"pytest-rate-{uuid.uuid4().hex[:8]}"
    try:
        for _ in range(5):
            response = await client.post("/api/feedback", headers=headers, json={"rating": 4, "message": tag})
            assert response.status_code == 201
        limited = await client.post("/api/feedback", headers=headers, json={"rating": 4, "message": tag})
        assert limited.status_code == 429
        assert limited.json() == {"message": "Thanks, we already have your feedback."}
    finally:
        await db.execute("DELETE FROM feedback WHERE message = $1", tag)


async def test_media_registry(client, admin_headers, db):
    suffix = uuid.uuid4().hex[:8]
    author = forge_token(1, "author@test.local", "author")
    assert (await client.get("/api/media", headers={"Authorization": f"Bearer {author}"})).status_code == 403
    bad = await client.post("/api/media/register", headers=admin_headers, json={})
    assert bad.status_code == 400
    assert bad.json() == {"success": False, "message": "url is required"}

    created = await client.post(
        "/api/media/register",
        headers=admin_headers,
        json={
            "url": f"https://res.cloudinary.com/demo/image/upload/{suffix}.png",
            "publicId": f"pytest/{suffix}",
            "fileName": f"pytest-{suffix}.png",
            "mimeType": "image/png",
            "size": "1234",
            "width": 100,
            "height": "50",
            "altText": "pytest alt",
        },
    )
    assert created.status_code == 201, created.text
    media = created.json()["media"]
    media_id = media["id"]
    article_id: int | None = None
    try:
        assert media["size"] == 1234
        assert media["width"] == 100
        assert media["height"] == 50
        assert media["usageCount"] == 0

        listing = await client.get(f"/api/media?q=pytest-{suffix}", headers=admin_headers)
        assert listing.status_code == 200
        assert listing.json()["media"][0]["id"] == media_id
        assert listing.json()["total"] == 1

        # Registering the same URL or identical file metadata reuses the row.
        duplicate = await client.post(
            "/api/media/register",
            headers=admin_headers,
            json={
                "url": media["url"],
                "fileName": media["fileName"],
                "mimeType": "image/png",
                "size": 1234,
                "width": 100,
                "height": 50,
            },
        )
        assert duplicate.status_code == 200, duplicate.text
        assert duplicate.json()["media"]["id"] == media_id
        same_file_new_url = await client.post(
            "/api/media/register",
            headers=admin_headers,
            json={
                "url": f"https://res.cloudinary.com/demo/image/upload/copy-{suffix}.png",
                "fileName": media["fileName"],
                "mimeType": "image/png",
                "size": 1234,
                "width": 100,
                "height": 50,
                "altText": "filled later",
            },
        )
        assert same_file_new_url.status_code == 200, same_file_new_url.text
        assert same_file_new_url.json()["media"]["id"] == media_id
        assert same_file_new_url.json()["media"]["altText"] == "pytest alt"
        listing_after = await client.get(f"/api/media?q=pytest-{suffix}", headers=admin_headers)
        assert listing_after.json()["total"] == 1

        used = await client.post(f"/api/media/{media_id}/use", headers=admin_headers)
        assert used.status_code == 200
        assert used.json()["media"]["usageCount"] == 1
        invalid = await client.post("/api/media/abc/use", headers=admin_headers)
        assert invalid.status_code == 400
        assert invalid.json() == {"success": False, "message": "Invalid id"}

        # References endpoint reports unused images and delete requires confirmation.
        refs_empty = await client.get(f"/api/media/{media_id}/references", headers=admin_headers)
        assert refs_empty.status_code == 200
        assert refs_empty.json()["references"] == []
        requires_confirm = await client.request(
            "DELETE", f"/api/media/{media_id}", headers=admin_headers, json={}
        )
        assert requires_confirm.status_code == 400
        assert requires_confirm.json()["message"] == "Confirmation is required before deleting an image"

        # A referenced image requires acknowledging the listed references.
        cats = await client.get("/api/categories")
        category_id = cats.json()["categories"][0]["id"]
        created_article = await client.post(
            "/api/articles",
            headers=admin_headers,
            json={
                "title": f"Media reference test {suffix}",
                "content": f'<p>Photo: <img src="{media["url"]}" /></p>',
                "excerpt": "Ref test",
                "categoryId": category_id,
                "authorName": "Test Reporter",
                "status": "published",
                "imageUrl": media["url"],
            },
        )
        assert created_article.status_code == 201, created_article.text
        article_id = created_article.json()["id"]
        refs = await client.get(f"/api/media/{media_id}/references", headers=admin_headers)
        assert refs.status_code == 200, refs.text
        labels = [ref["label"] for ref in refs.json()["references"]]
        assert "Article cover" in labels
        assert "Article content" in labels
        blocked = await client.request(
            "DELETE", f"/api/media/{media_id}", headers=admin_headers, json={"confirm": True}
        )
        assert blocked.status_code == 409
        assert blocked.json()["message"] == "This image is referenced by existing content"
        assert len(blocked.json()["references"]) == len(labels)

        deleted = await client.request(
            "DELETE",
            f"/api/media/{media_id}",
            headers=admin_headers,
            json={"confirm": True, "acknowledgeReferences": True},
        )
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["id"] == media_id
        assert len(deleted.json()["references"]) == len(labels)
        gone = await client.get(f"/api/media/{media_id}/references", headers=admin_headers)
        assert gone.status_code == 404
    finally:
        if article_id is not None:
            await db.execute("DELETE FROM articles WHERE id = $1", article_id)
        await db.execute("DELETE FROM media WHERE id = $1", media_id)

    missing = await client.post(f"/api/media/{media_id}/use", headers=admin_headers)
    assert missing.status_code == 500
    assert missing.json() == {"success": False, "message": "Server error"}


async def test_uploads_lifecycle_and_safety(client, admin_headers):
    author = forge_token(1, "author@test.local", "author")
    assert (
        await client.post("/api/upload/single", headers={"Authorization": f"Bearer {author}"})
    ).status_code == 403

    no_file = await client.post("/api/upload/single", headers=admin_headers)
    assert no_file.status_code == 400
    assert no_file.json() == {"success": False, "error": "No file uploaded"}

    uploaded = await client.post(
        "/api/upload/single",
        headers=admin_headers,
        files={"image": ("my photo.png", b"\x89PNG\r\n\x1a\nfake-image", "image/png")},
    )
    assert uploaded.status_code == 200, uploaded.text
    single = uploaded.json()
    assert single["success"] is True
    assert single["url"].startswith("/uploads/my photo-")
    assert single["originalName"] == "my photo.png"
    assert single["size"] == len(b"\x89PNG\r\n\x1a\nfake-image")
    filename = single["filename"]
    try:
        served = await client.get(single["url"])
        assert served.status_code == 200
        assert served.content == b"\x89PNG\r\n\x1a\nfake-image"
        assert served.headers["cross-origin-resource-policy"] == "same-origin"
        assert served.headers["cache-control"] == "public, max-age=0"
    finally:
        deleted = await client.delete(f"/api/upload/{filename}", headers=admin_headers)
        assert deleted.status_code == 200
        assert deleted.json() == {"success": True, "message": "File deleted successfully"}

    assert not (Path(settings.upload_dir) / filename).exists()
    again = await client.delete(f"/api/upload/{filename}", headers=admin_headers)
    assert again.status_code == 404
    assert again.json() == {"success": False, "error": "File not found"}

    # Path traversal attempts are rejected.
    traversal = await client.delete("/api/upload/..%5Csecret.txt", headers=admin_headers)
    assert traversal.status_code == 400
    assert traversal.json() == {"success": False, "error": "Invalid filename"}

    # Invalid type -> global 500 envelope (multer-like), with dev error text.
    bad_type = await client.post(
        "/api/upload/single",
        headers=admin_headers,
        files={"image": ("notes.txt", b"hello", "text/plain")},
    )
    assert bad_type.status_code == 500
    assert bad_type.json()["message"] == "Internal server error"
    assert "Only image files are allowed" in bad_type.json()["error"]

    too_big = await client.post(
        "/api/upload/single",
        headers=admin_headers,
        files={"image": ("big.png", b"x" * (5 * 1024 * 1024 + 1), "image/png")},
    )
    assert too_big.status_code == 500
    assert too_big.json()["message"] == "Internal server error"

    multiple = await client.post(
        "/api/upload/multiple",
        headers=admin_headers,
        files=[
            ("images", ("a.png", b"one", "image/png")),
            ("images", ("b.jpg", b"two", "image/jpeg")),
        ],
    )
    assert multiple.status_code == 200, multiple.text
    body = multiple.json()
    assert body["count"] == 2
    assert [f["originalName"] for f in body["files"]] == ["a.png", "b.jpg"]
    try:
        assert len(body["files"]) == 2
    finally:
        for item in body["files"]:
            await client.delete(f"/api/upload/{item['filename']}", headers=admin_headers)

    no_files = await client.post("/api/upload/multiple", headers=admin_headers)
    assert no_files.status_code == 400
    assert no_files.json() == {"success": False, "error": "No files uploaded"}


async def test_newsletter_subscription_and_preview(client, admin_headers, monkeypatch, db):
    sent: list[dict] = []

    async def fake_send(**kwargs):
        sent.append(kwargs)
        return {"sent": True, "provider": "resend", "id": "fake"}

    monkeypatch.setattr("app.api.routers.newsletter.send_email", fake_send)
    suffix = uuid.uuid4().hex[:8]
    email = f"pytest-sub-{suffix}@example.com"
    try:
        invalid = await client.post("/api/newsletter/subscribe", json={"email": "bad"})
        assert invalid.status_code == 400
        assert invalid.json() == {"success": False, "message": "A valid email is required"}

        created = await client.post(
            "/api/newsletter/subscribe", json={"email": f"  {email.upper()} ", "name": "Pytest Reader"}
        )
        assert created.status_code == 201, created.text
        assert created.json() == {
            "success": True,
            "message": "Subscribed successfully!",
            "confirmEmail": {"sent": True, "error": None},
        }
        assert sent and sent[-1]["to"] == email
        assert sent[-1]["subject"] == "Welcome to Impala News: you're on the list"
        assert f"mailto:{email}" not in sent[-1]["html"]

        again = await client.post("/api/newsletter/subscribe", json={"email": email})
        assert again.status_code == 200
        assert again.json() == {"success": True, "message": "You are already subscribed!"}

        listing = await client.get("/api/newsletter", headers=admin_headers)
        assert listing.status_code == 200
        sub = next(s for s in listing.json()["subscribers"] if s["email"] == email)
        sub_id = sub["id"]
        assert sub["isActive"] is True
        assert sub["name"] == "Pytest Reader"

        toggled = await client.patch(f"/api/newsletter/{sub_id}/toggle", headers=admin_headers)
        assert toggled.status_code == 200
        assert toggled.json()["subscriber"]["isActive"] is False

        # Resubscribing reactivates without changing the stored name.
        resub = await client.post("/api/newsletter/subscribe", json={"email": email, "name": "New Name"})
        assert resub.status_code == 201
        listing2 = await client.get("/api/newsletter", headers=admin_headers)
        sub2 = next(s for s in listing2.json()["subscribers"] if s["email"] == email)
        assert sub2["isActive"] is True
        assert sub2["name"] == "Pytest Reader"

        page = await client.get(f"/api/newsletter/unsubscribe?email={email}")
        assert page.status_code == 200
        assert page.headers["content-type"].startswith("text/html")
        assert "You're unsubscribed." in page.text
        listing3 = await client.get("/api/newsletter", headers=admin_headers)
        sub3 = next(s for s in listing3.json()["subscribers"] if s["email"] == email)
        assert sub3["isActive"] is False
    finally:
        await db.execute("DELETE FROM newsletter_subscribers WHERE email = $1", email)

    preview = await client.post(
        "/api/newsletter/preview",
        headers=admin_headers,
        json={
            "subject": "Preview Subject",
            "kicker": " Kicker ",
            "headline": " Headline ",
            "bodyHtml": "<p>Hello</p><script>bad()</script>",
            "ctaLabel": " Read more ",
            "ctaUrl": "https://example.com",
        },
    )
    assert preview.status_code == 200
    html = preview.json()["html"]
    assert "Headline" in html
    assert "Read more" in html
    assert "https://example.com" in html
    assert "<script>bad()</script>" not in html
    assert "reader%40example.com" in html
    invalid_cta = await client.post(
        "/api/newsletter/preview",
        headers=admin_headers,
        json={
            "subject": "S",
            "headline": "H",
            "bodyHtml": "<p>x</p>",
            "ctaLabel": "Go",
            "ctaUrl": "javascript:alert(1)",
        },
    )
    assert "javascript:alert(1)" not in invalid_cta.json()["html"]

    broadcasts = await client.get("/api/newsletter/broadcasts", headers=admin_headers)
    assert broadcasts.status_code == 200
    assert isinstance(broadcasts.json()["broadcasts"], list)

    author = forge_token(1, "author@test.local", "author")
    assert (
        await client.post(
            "/api/newsletter/preview",
            headers={"Authorization": f"Bearer {author}"},
            json={"subject": "x"},
        )
    ).status_code == 403


async def test_newsletter_job_status_resumes_stale_job(client, admin_headers, monkeypatch, db):
    delivered: list[str] = []

    async def fake_deliver(email, subject, html):
        delivered.append(email)

    monkeypatch.setattr("app.services.email_jobs.deliver_one", fake_deliver)
    suffix = uuid.uuid4().hex[:10]
    subject = f"Pytest Resume {suffix}"
    payload = json.dumps(
        {
            "html": "<html><body>Resume</body></html>",
            "recipients": [f"a-{suffix}@example.com", f"b-{suffix}@example.com"],
        }
    )
    job_id = await db.fetchval(
        "INSERT INTO email_jobs (kind, status, subject, type, audience, total, sent, failed, article_count, payload, error, created_at, updated_at) "
        "VALUES ('broadcast', 'queued', $1, 'custom', 'active', 2, 0, 0, NULL, $2, NULL, "
        "(now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc')) RETURNING id",
        subject,
        payload,
    )
    try:
        resumed = await client.get(f"/api/newsletter/jobs/{job_id}", headers=admin_headers)
        assert resumed.status_code == 200, resumed.text
        assert resumed.json()["job"]["status"] in ("queued", "running", "completed")
        job = await _wait_job(client, admin_headers, job_id)
        assert job["status"] == "completed"
        assert job["sent"] == 2
        assert job["failed"] == 0
        assert set(delivered) == {f"a-{suffix}@example.com", f"b-{suffix}@example.com"}
    finally:
        await db.execute("DELETE FROM email_jobs WHERE id = $1", job_id)
        await db.execute("DELETE FROM email_broadcasts WHERE subject = $1", subject)


async def test_newsletter_broadcast_and_digest_jobs(client, admin_headers, monkeypatch, db):
    delivered: list[tuple[str, str]] = []
    state = {"fail": False}

    async def fake_deliver(email, subject, html):
        delivered.append((email, subject))
        if state["fail"]:
            raise RuntimeError("simulated Resend failure")

    monkeypatch.setattr("app.services.email_jobs.deliver_one", fake_deliver)
    suffix = uuid.uuid4().hex[:10]
    subject = f"Pytest Broadcast {suffix}"
    job_ids: list[int] = []
    try:
        missing = await client.post("/api/newsletter/send", headers=admin_headers, json={"subject": subject})
        assert missing.status_code == 400
        assert missing.json() == {"success": False, "message": "A subject and a message are required"}

        sent = await client.post(
            "/api/newsletter/send",
            headers=admin_headers,
            json={
                "subject": subject,
                "kicker": "Kicker",
                "headline": "Headline",
                "bodyHtml": "<p>Hello readers</p>",
                "audience": "active",
                "type": "announcement",
            },
        )
        assert sent.status_code == 202, sent.text
        started = sent.json()
        assert started["success"] is True
        assert started["status"] == "queued"
        job_ids.append(started["jobId"])
        assert started["total"] == 3  # override safety list

        job = await _wait_job(client, admin_headers, started["jobId"])
        assert job["status"] == "completed"
        assert job["sent"] == 3
        assert job["failed"] == 0
        recipients = [email for email, _ in delivered[-3:]]
        assert set(recipients) == set(settings.broadcast_overrides)
        assert all(subj == subject for _, subj in delivered[-3:])

        history = await client.get("/api/newsletter/broadcasts", headers=admin_headers)
        record = next(b for b in history.json()["broadcasts"] if b["subject"] == subject)
        assert record["recipientCount"] == 3
        assert record["status"] == "sent"
        assert record["type"] == "announcement"
        assert record["audience"] == "active"

        # Failing deliveries stay completed with failed counts and a partial history row.
        state["fail"] = True
        subject_fail = f"Pytest Partial {suffix}"
        partial = await client.post(
            "/api/newsletter/send",
            headers=admin_headers,
            json={"subject": subject_fail, "html": "<html><body>Hi</body></html>", "audience": "all"},
        )
        assert partial.status_code == 202
        job_ids.append(partial.json()["jobId"])
        partial_job = await _wait_job(client, admin_headers, partial.json()["jobId"])
        assert partial_job["status"] == "completed"
        assert partial_job["sent"] == 0
        assert partial_job["failed"] == 3
        history2 = await client.get("/api/newsletter/broadcasts", headers=admin_headers)
        record2 = next(b for b in history2.json()["broadcasts"] if b["subject"] == subject_fail)
        assert record2["status"] == "partial"
        assert record2["recipientCount"] == 0

        # No recent articles -> synchronous 200 message.
        no_articles = await client.post(
            "/api/newsletter/send-digest", headers=admin_headers, json={"sinceDays": -1}
        )
        assert no_articles.status_code == 200
        assert no_articles.json() == {
            "success": True,
            "sent": 0,
            "message": "No recent articles to send.",
        }

        state["fail"] = False
        digest = await client.post(
            "/api/newsletter/send-digest",
            headers=admin_headers,
            json={"sinceDays": 3650, "limit": 5},
        )
        assert digest.status_code == 202, digest.text
        digest_body = digest.json()
        job_ids.append(digest_body["jobId"])
        assert digest_body["articles"] >= 1
        assert digest_body["total"] == 3
        digest_job = await _wait_job(client, admin_headers, digest_body["jobId"])
        assert digest_job["status"] == "completed"
        assert digest_job["sent"] == 3
        assert digest_job["failed"] == 0
        assert digest_job["articleCount"] == digest_body["articles"]
        history3 = await client.get("/api/newsletter/broadcasts", headers=admin_headers)
        record3 = next(b for b in history3.json()["broadcasts"] if b["type"] == "digest")
        assert record3["subject"] == "Impala.News: weekly digest"
        assert record3["recipientCount"] == 3
        assert record3["status"] == "sent"

        # With overrides disabled, an empty custom list returns the legacy 200.
        old_override = settings.broadcast_override_emails
        settings.broadcast_override_emails = ""
        try:
            empty_custom = await client.post(
                "/api/newsletter/send",
                headers=admin_headers,
                json={
                    "subject": "Nobody",
                    "html": "<html><body>x</body></html>",
                    "audience": "custom",
                    "emails": [],
                },
            )
            assert empty_custom.status_code == 200
            assert empty_custom.json() == {
                "success": True,
                "sent": 0,
                "failed": 0,
                "message": "No recipients found.",
            }
        finally:
            settings.broadcast_override_emails = old_override

        missing_job = await client.get("/api/newsletter/jobs/999999", headers=admin_headers)
        assert missing_job.status_code == 404
        assert missing_job.json() == {"success": False, "message": "Job not found"}
        author = forge_token(1, "author@test.local", "author")
        assert (
            await client.get(
                f"/api/newsletter/jobs/{job_ids[0]}", headers={"Authorization": f"Bearer {author}"}
            )
        ).status_code == 403
    finally:
        for job_id in job_ids:
            await db.execute("DELETE FROM email_jobs WHERE id = $1", job_id)
        await db.execute(
            "DELETE FROM email_broadcasts WHERE subject LIKE $1 OR subject = $2",
            f"Pytest % {suffix}",
            "Impala.News: weekly digest",
        )
