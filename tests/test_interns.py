"""Intern invitation, workspace and review flow tests."""

from __future__ import annotations

import uuid
from urllib.parse import parse_qs, urlparse

from tests.auth_helpers import login_with_otp


async def test_intern_workspace_and_admin_review_flow(client, admin_headers, db, otp_codes, monkeypatch):
    invites: list[dict[str, str]] = []
    submissions: list[dict[str, str]] = []

    async def fake_invite(to: str, name: str, invite_url: str) -> None:
        invites.append({"to": to, "name": name, "url": invite_url})

    async def fake_submission(intern_name: str, title: str, excerpt: str, review_url: str) -> None:
        submissions.append({"intern": intern_name, "title": title, "url": review_url})

    monkeypatch.setattr("app.api.routers.interns.send_intern_invite_email", fake_invite)
    monkeypatch.setattr("app.api.routers.interns.send_intern_submission_email", fake_submission)

    suffix = uuid.uuid4().hex[:8]
    email = f"intern-test-{suffix}@impala.test"
    password = "InternPassword-123"

    category_id = await db.fetchval("SELECT id FROM categories ORDER BY id LIMIT 1")
    if category_id is None:
        category_id = await db.fetchval(
            "INSERT INTO categories (name, name_rw, slug) VALUES ($1, $2, $3) RETURNING id",
            f"Intern Cat {suffix}",
            f"Intern Cat {suffix}",
            f"intern-cat-{suffix}",
        )

    created = await client.post(
        "/api/admin/interns",
        headers=admin_headers,
        json={"name": "Test Intern", "email": email},
    )
    assert created.status_code == 201, created.text
    intern_id = created.json()["intern"]["id"]
    assert created.json()["intern"]["status"] == "invited"
    assert len(invites) == 1 and invites[0]["to"] == email
    token = parse_qs(urlparse(invites[0]["url"]).query)["token"][0]

    try:
        check = await client.get(f"/api/intern-invite/{token}")
        assert check.status_code == 200
        assert check.json()["email"] == email

        accepted = await client.post(
            f"/api/intern-invite/{token}/accept", json={"password": password}
        )
        assert accepted.status_code == 200
        assert accepted.json()["success"] is True

        reused = await client.post(
            f"/api/intern-invite/{token}/accept", json={"password": password}
        )
        assert reused.status_code == 400

        login = await login_with_otp(client, email, password, otp_codes)
        intern_headers = {"Authorization": f"Bearer {login['token']}"}

        # Interns are blocked from admin routes.
        blocked = await client.get("/api/admin/interns/overview", headers=intern_headers)
        assert blocked.status_code == 403

        draft = await client.post(
            "/api/intern/articles",
            headers=intern_headers,
            json={
                "title": f"Intern draft {suffix}",
                "content": "<p>This is an intern test article with enough content to submit.</p>",
                "excerpt": "Intern excerpt",
                "categoryId": category_id,
            },
        )
        assert draft.status_code == 201, draft.text
        article_id = draft.json()["article"]["id"]
        assert draft.json()["article"]["status"] == "draft"

        updated = await client.put(
            f"/api/intern/articles/{article_id}",
            headers=intern_headers,
            json={"excerpt": "Updated excerpt"},
        )
        assert updated.status_code == 200
        assert updated.json()["article"]["excerpt"] == "Updated excerpt"

        submitted = await client.post(
            f"/api/intern/articles/{article_id}/submit", headers=intern_headers
        )
        assert submitted.status_code == 200
        assert submitted.json()["article"]["status"] == "pending_review"
        assert len(submissions) == 1 and submissions[0]["intern"] == "Test Intern"

        pending = await client.get("/api/admin/interns/submissions", headers=admin_headers)
        assert pending.status_code == 200
        assert any(item["id"] == article_id for item in pending.json()["submissions"])

        changes = await client.post(
            f"/api/admin/interns/submissions/{article_id}/request-changes",
            headers=admin_headers,
            json={"note": "Add more detail."},
        )
        assert changes.status_code == 200
        assert changes.json()["article"]["status"] == "changes_requested"

        detail = await client.get(
            f"/api/intern/articles/{article_id}", headers=intern_headers
        )
        assert detail.json()["article"]["reviewNote"] == "Add more detail."

        resubmitted = await client.post(
            f"/api/intern/articles/{article_id}/submit", headers=intern_headers
        )
        assert resubmitted.status_code == 200

        rejected = await client.post(
            f"/api/admin/interns/submissions/{article_id}/reject",
            headers=admin_headers,
            json={"reason": "Not suitable."},
        )
        assert rejected.status_code == 200
        assert rejected.json()["article"]["status"] == "rejected"

        second = await client.post(
            "/api/intern/articles",
            headers=intern_headers,
            json={
                "title": f"Publishable intern {suffix}",
                "content": "<p>This second intern article has enough words to be approved and published live.</p>",
                "categoryId": category_id,
            },
        )
        second_id = second.json()["article"]["id"]
        await client.post(f"/api/intern/articles/{second_id}/submit", headers=intern_headers)
        approved = await client.post(
            f"/api/admin/interns/submissions/{second_id}/approve",
            headers=admin_headers,
        )
        assert approved.status_code == 200
        assert approved.json()["article"]["status"] == "published"
        slug = approved.json()["article"]["slug"]

        public = await client.get(f"/api/articles/slug/{slug}")
        assert public.status_code == 200
        assert public.json()["article"]["status"] == "published"

        stats = await client.get("/api/intern/stats", headers=intern_headers)
        assert stats.status_code == 200
        assert stats.json()["stats"]["published"] == 1
        assert stats.json()["stats"]["rejected"] == 1

        perf = await client.get(
            f"/api/admin/interns/{intern_id}/performance", headers=admin_headers
        )
        assert perf.status_code == 200
        assert perf.json()["summary"]["published"] == 1
        assert len(perf.json()["dailyViews"]) == 14
        assert len(perf.json()["articles"]) == 2

        deactivated = await client.patch(
            f"/api/admin/interns/{intern_id}/status",
            headers=admin_headers,
            json={"active": False},
        )
        assert deactivated.status_code == 200
        assert deactivated.json()["intern"]["status"] == "inactive"

        locked = await client.get("/api/intern/stats", headers=intern_headers)
        assert locked.status_code == 403

        relogin = await client.post(
            "/api/auth/login", json={"email": email, "password": password}
        )
        assert relogin.status_code == 403

        reactivated = await client.patch(
            f"/api/admin/interns/{intern_id}/status",
            headers=admin_headers,
            json={"active": True},
        )
        assert reactivated.json()["intern"]["status"] == "active"
    finally:
        await db.execute("DELETE FROM articles WHERE author_id = $1", intern_id)
        await db.execute("DELETE FROM admin_trusted_devices WHERE user_id = $1", intern_id)
        await db.execute("DELETE FROM admin_login_otps WHERE user_id = $1", intern_id)
        await db.execute("DELETE FROM intern_invites WHERE user_id = $1", intern_id)
        await db.execute("DELETE FROM users WHERE id = $1", intern_id)
