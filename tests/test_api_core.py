"""Contract tests for middleware, auth, categories, articles and comments."""

from __future__ import annotations

import time
import uuid

from tests.conftest import forge_token


async def _first_category_id(client) -> int:
    response = await client.get("/api/categories")
    assert response.status_code == 200
    return response.json()["categories"][0]["id"]


async def test_health_and_404_parity(client):
    response = await client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"ok": True, "message": "Prisma API is running"}
    assert response.headers["content-type"] == "application/json; charset=utf-8"

    missing = await client.get("/api/does-not-exist")
    assert missing.status_code == 404
    assert missing.headers["content-type"] == "text/html; charset=utf-8"
    assert missing.text == "Cannot GET /api/does-not-exist"
    assert "content-security-policy" in missing.headers
    assert missing.headers["x-content-type-options"] == "nosniff"
    assert missing.headers["access-control-allow-origin"] == "*"

    wrong_method = await client.post("/api/health")
    assert wrong_method.status_code == 404
    assert wrong_method.text == "Cannot POST /api/health"

    register = await client.post("/api/auth/register", json={})
    assert register.status_code == 404
    assert register.text.startswith("Cannot POST /api/auth/register")


async def test_cors_preflight_and_docs(client):
    response = await client.get("/api/health")
    assert response.headers["access-control-allow-origin"] == "*"
    assert response.headers["cross-origin-resource-policy"] == "same-origin"
    assert response.headers["x-frame-options"] == "SAMEORIGIN"
    assert response.headers["strict-transport-security"] == "max-age=15552000; includeSubDomains"

    preflight = await client.options(
        "/api/whatever",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert preflight.status_code == 204
    assert preflight.headers["access-control-allow-origin"] == "*"
    assert preflight.headers["access-control-allow-methods"] == "GET,HEAD,PUT,PATCH,POST,DELETE"
    assert preflight.headers["access-control-allow-headers"] == "authorization,content-type"
    assert preflight.headers["content-length"] == "0"

    docs = await client.get("/docs")
    assert docs.status_code == 200
    assert "cdn.jsdelivr.net" in docs.headers["content-security-policy"]
    schema = await client.get("/openapi.json")
    assert schema.status_code == 200
    assert "/api/articles" in schema.json()["paths"]
    assert "/api/newsletter/jobs/{job_id}" in schema.json()["paths"]
    logo = await client.get("/static/email-logo.png")
    assert logo.status_code == 200
    assert logo.headers["cross-origin-resource-policy"] == "cross-origin"
    assert logo.headers["cache-control"] == "public, max-age=604800"


async def test_body_limit_and_bad_json(client):
    huge = "x" * (101 * 1024)
    response = await client.post(
        "/api/contact",
        content='{"message":"' + huge + '"}',
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 500
    assert response.json()["message"] == "Internal server error"
    assert "error" in response.json()  # development mode exposes parser error

    bad = await client.post(
        "/api/auth/login",
        content="{bad json",
        headers={"Content-Type": "application/json"},
    )
    assert bad.status_code == 500
    assert bad.json()["message"] == "Internal server error"


async def test_auth_login_me_and_errors(client, admin_token, db):
    missing = await client.post("/api/auth/login", json={"email": "x@y.z"})
    assert missing.status_code == 400
    assert missing.json() == {"message": "Email and password are required"}

    wrong = await client.post("/api/auth/login", json={"email": "nobody@example.com", "password": "wrong"})
    assert wrong.status_code == 401
    assert wrong.json() == {"message": "Invalid credentials"}

    me = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {admin_token}"})
    assert me.status_code == 200
    assert me.json()["user"]["role"] == "admin"
    assert set(me.json()["user"]) == {"id", "email", "name", "role", "createdAt"}

    # /me accepts any first scheme word (mirrors the Express split(" ")[1]).
    token = admin_token
    weird_scheme = await client.get("/api/auth/me", headers={"Authorization": f"Token {token}"})
    assert weird_scheme.status_code == 200

    assert (await client.get("/api/auth/me")).json() == {"message": "No token provided"}
    assert (await client.get("/api/auth/me", headers={"Authorization": "Bearer"})).json() == {
        "message": "No token provided"
    }
    assert (await client.get("/api/auth/me", headers={"Authorization": "Bearer not-a-token"})).json() == {
        "message": "Invalid token"
    }

    ghost_token = forge_token(999999, "ghost@test.local", "admin")
    ghost = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {ghost_token}"})
    assert ghost.status_code == 404
    assert ghost.json() == {"message": "User not found"}


async def test_shared_auth_messages_and_admin_role(client):
    missing = await client.get("/api/newsletter")
    assert missing.status_code == 401
    assert missing.json() == {"message": "Missing token"}

    basic = await client.get("/api/newsletter", headers={"Authorization": "Basic abc"})
    assert basic.json() == {"message": "Missing token"}

    invalid = await client.get("/api/newsletter", headers={"Authorization": "Bearer bad"})
    assert invalid.status_code == 401
    assert invalid.json() == {"message": "Invalid or expired token"}

    author = forge_token(1, "author@test.local", "author")
    forbidden = await client.get("/api/newsletter", headers={"Authorization": f"Bearer {author}"})
    assert forbidden.status_code == 403
    assert forbidden.json() == {"message": "Forbidden"}

    # Any role can view the public feed (token ignored).
    public = await client.get("/api/articles/latest?limit=1", headers={"Authorization": f"Bearer {author}"})
    assert public.status_code == 200

    # author cannot create articles
    denial = await client.post(
        "/api/articles",
        headers={"Authorization": f"Bearer {author}"},
        json={"title": "x", "content": "y", "categoryId": 1, "authorName": "z"},
    )
    assert denial.status_code == 403


async def test_categories_list_detail_and_create(client, admin_headers, db):
    listing = await client.get("/api/categories")
    assert listing.status_code == 200
    categories = listing.json()["categories"]
    assert categories
    assert set(categories[0]) == {"id", "name", "nameRw", "slug", "description", "createdAt", "updatedAt"}
    first = categories[0]
    detail = await client.get(f"/api/categories/{first['slug']}")
    assert detail.status_code == 200
    assert detail.json()["category"]["id"] == first["id"]
    assert isinstance(detail.json()["category"]["articles"], list)

    missing = await client.get("/api/categories/definitely-not-a-category")
    assert missing.status_code == 404
    assert missing.json() == {"message": "Category not found"}

    no_name = await client.post("/api/categories", headers=admin_headers, json={})
    assert no_name.status_code == 400
    assert no_name.json() == {"message": "Name is required"}

    suffix = uuid.uuid4().hex[:8]
    name = f"Pytest Category {suffix}"
    created = await client.post(
        "/api/categories",
        headers=admin_headers,
        json={"name": name, "description": "Test description"},
    )
    try:
        assert created.status_code == 201
        cat = created.json()["category"]
        assert cat["slug"] == f"pytest-category-{suffix}"
        assert cat["nameRw"] == name
        duplicate = await client.post("/api/categories", headers=admin_headers, json={"name": name})
        assert duplicate.status_code == 409
    finally:
        await db.execute("DELETE FROM categories WHERE name = $1", name)

    assert (await client.post("/api/categories", json={"name": "NoAuth"})).status_code == 401
    author = forge_token(1, "author@test.local", "author")
    assert (
        await client.post(
            "/api/categories",
            headers={"Authorization": f"Bearer {author}"},
            json={"name": "Forbidden"},
        )
    ).status_code == 403


async def test_article_lifecycle_and_privacy(client, admin_headers, db):
    category_id = await _first_category_id(client)
    suffix = uuid.uuid4().hex[:8]
    title = f"Pytest Article {suffix}"
    payload = {
        "title": title,
        "content": "<p>Hello <b>world</b> unique-{suffix}</p>",
        "excerpt": "Short excerpt",
        "categoryId": category_id,
        "authorName": "Test Reporter",
        "imageUrl": "/uploads/example.png",
        "isBreaking": False,
        "isFeatured": True,
        "status": "draft",
    }
    created = await client.post("/api/articles", headers=admin_headers, json=payload)
    assert created.status_code == 201, created.text
    article_id = created.json()["id"]
    slug = created.json()["slug"]
    assert slug == f"pytest-article-{suffix}"

    try:
        # Anonymous cannot see drafts anywhere.
        anon_id = await client.get(f"/api/articles/{article_id}")
        assert anon_id.status_code == 404
        anon_slug = await client.get(f"/api/articles/slug/{slug}")
        assert anon_slug.status_code == 404
        anon_list = await client.get("/api/articles?status=all&limit=1000")
        assert all(a["id"] != article_id for a in anon_list.json()["articles"])
        anon_draft_filter = await client.get("/api/articles?status=draft&limit=1000")
        assert all(a["id"] != article_id for a in anon_draft_filter.json()["articles"])

        # Admin sees the draft.
        admin_id = await client.get(f"/api/articles/{article_id}", headers=admin_headers)
        assert admin_id.status_code == 200
        assert admin_id.json()["article"]["status"] == "draft"
        assert admin_id.json()["article"]["category"]["id"] == category_id
        assert admin_id.json()["article"]["_count"] == {"comments": 0}
        admin_draft_list = await client.get("/api/articles?status=all&limit=1000", headers=admin_headers)
        assert any(a["id"] == article_id for a in admin_draft_list.json()["articles"])

        # Publish (PUT resets publishedAt on each published update).
        first_publish = await client.put(
            f"/api/articles/{article_id}",
            headers=admin_headers,
            json={"status": "published", "title": title, "excerpt": "Updated excerpt"},
        )
        assert first_publish.status_code == 200, first_publish.text
        published_one = first_publish.json()["article"]
        assert published_one["status"] == "published"
        assert published_one["publishedAt"] is not None
        assert first_publish.json()["article"]["category"]["id"] == category_id
        time.sleep(0.02)
        second_publish = await client.put(
            f"/api/articles/{article_id}", headers=admin_headers, json={"status": "published"}
        )
        assert second_publish.json()["article"]["publishedAt"] != published_one["publishedAt"]

        # Now public reads succeed.
        anon_now = await client.get(f"/api/articles/slug/{slug}")
        assert anon_now.status_code == 200
        assert anon_now.json()["article"]["id"] == article_id
        assert anon_now.json()["article"]["_count"] == {"comments": 0}

        featured = await client.get("/api/articles/featured?limit=100")
        assert any(a["id"] == article_id for a in featured.json()["data"])
        latest = await client.get("/api/articles/latest?limit=200")
        assert any(a["id"] == article_id for a in latest.json()["data"])

        # Detail increments views but returns pre-increment value.
        detail = await client.get(f"/api/articles/{article_id}")
        pre_views = detail.json()["article"]["views"]
        detail2 = await client.get(f"/api/articles/{article_id}")
        assert detail2.json()["article"]["views"] == pre_views + 1

        # Search (fixed route) requires q and finds by title/content case-sensitively.
        no_q = await client.get("/api/articles/search")
        assert no_q.status_code == 400
        assert no_q.json() == {"success": False, "error": "Query required"}
        search = await client.get(f"/api/articles/search?q={suffix}")
        assert search.status_code == 200
        assert search.json()["query"] == suffix
        assert search.json()["data"][0]["id"] == article_id
        assert "name" in search.json()["data"][0]["category"]

        # Breaking flag validation + update.
        bad_breaking = await client.patch(
            f"/api/articles/{article_id}/breaking", headers=admin_headers, json={"is_breaking": "true"}
        )
        assert bad_breaking.status_code == 400
        assert bad_breaking.json() == {"message": "is_breaking must be a boolean"}
        breaking = await client.patch(
            f"/api/articles/{article_id}/breaking", headers=admin_headers, json={"is_breaking": True}
        )
        assert breaking.status_code == 200
        assert breaking.json() == {
            "message": "Breaking flag updated",
            "article": {"id": article_id, "isBreaking": True},
        }
        breaking_feed = await client.get("/api/articles/breaking/all")
        assert any(a["id"] == article_id for a in breaking_feed.json()["articles"])

        # Listen and view tracking.
        listen = await client.post(f"/api/articles/{article_id}/listen")
        assert listen.json()["success"] is True
        assert listen.json()["listenCount"] >= 1
        assert listen.json()["hasAudio"] is False
        before_view = (await client.get(f"/api/articles/{article_id}")).json()["article"]["views"]
        view = await client.post(f"/api/articles/{article_id}/view")
        assert view.status_code == 200
        assert view.json()["success"] is True
        assert view.json()["views"] == before_view + 2

        # Comments: validation order, auto-approval, PII stripping.
        bad_comment = await client.post(
            f"/api/articles/{article_id}/comments", json={"fullName": "", "contact": "x", "message": "y"}
        )
        assert bad_comment.status_code == 400
        assert bad_comment.json() == {"message": "Full name is required"}
        bad_contact = await client.post(
            f"/api/articles/{article_id}/comments",
            json={"fullName": "Jane", "contact": "bad", "message": "Hello"},
        )
        assert bad_contact.status_code == 400
        assert bad_contact.json() == {"message": "Contact must be a valid email address or phone number"}
        comment_res = await client.post(
            f"/api/articles/{article_id}/comments",
            json={
                "fullName": "  <b>Jane</b>  ",
                "contact": "jane@example.com",
                "message": "  Nice   article  ",
            },
        )
        assert comment_res.status_code == 201, comment_res.text
        comment = comment_res.json()["comment"]
        assert comment_res.json()["message"] == "Comment submitted for moderation"
        assert comment["isApproved"] is True
        assert comment["authorName"] == "Jane"
        assert comment["content"] == "Nice article"
        assert "authorEmail" not in comment

        nested = await client.get(f"/api/articles/{article_id}/comments")
        assert nested.status_code == 200
        assert nested.json()["comments"][0]["id"] == comment["id"]
        assert "authorEmail" not in nested.json()["comments"][0]

        detail_comments = await client.get(f"/api/articles/{article_id}")
        comments_public = detail_comments.json()["article"]["comments"]
        assert comments_public[0]["id"] == comment["id"]
        assert "authorEmail" not in comments_public[0]
        assert detail_comments.json()["article"]["_count"] == {"comments": 1}

        # Admin moderation still sees the email and can approve/delete.
        admin_comments = await client.get(f"/api/comments?articleId={article_id}", headers=admin_headers)
        assert admin_comments.status_code == 200
        admin_item = admin_comments.json()["comments"][0]
        assert admin_item["authorEmail"] == "jane@example.com"
        assert admin_item["article"]["id"] == article_id

        author = forge_token(1, "author@test.local", "author")
        assert (
            await client.get("/api/comments", headers={"Authorization": f"Bearer {author}"})
        ).status_code == 403
        bad_patch = await client.patch(
            f"/api/comments/{comment['id']}", headers=admin_headers, json={"isApproved": "yes"}
        )
        assert bad_patch.status_code == 400
        assert bad_patch.json() == {"message": "isApproved must be boolean"}
        patched = await client.patch(
            f"/api/comments/{comment['id']}", headers=admin_headers, json={"isApproved": False}
        )
        assert patched.status_code == 200
        assert patched.json()["comment"]["isApproved"] is False
        # Unapproved comment disappears from public reads.
        assert (await client.get(f"/api/articles/{article_id}/comments")).json()["comments"] == []
        deleted_comment = await client.delete(f"/api/comments/{comment['id']}", headers=admin_headers)
        assert deleted_comment.json() == {"message": "Comment deleted"}
        missing_comment = await client.delete(f"/api/comments/{comment['id']}", headers=admin_headers)
        assert missing_comment.status_code == 500
        assert missing_comment.json() == {"message": "Server error"}
    finally:
        await client.delete(f"/api/articles/{article_id}", headers=admin_headers)
        await db.execute("DELETE FROM articles WHERE slug = $1", slug)

    gone = await client.get(f"/api/articles/{article_id}")
    assert gone.status_code == 404


async def test_article_list_quirks_and_validation(client, admin_headers):
    listing = await client.get("/api/articles?limit=0&offset=-5")
    assert listing.status_code == 200
    body = listing.json()
    assert body["limit"] == 1
    assert body["offset"] == 0
    assert set(body) == {"articles", "total", "limit", "offset"}

    junk_status = await client.get("/api/articles?status=junk", headers=admin_headers)
    assert junk_status.status_code == 500
    assert junk_status.json() == {"message": "Server error"}

    missing = await client.post("/api/articles", headers=admin_headers, json={})
    assert missing.status_code == 400
    assert missing.json() == {"message": "Title, content, categoryId, and authorName are required"}

    bad_id = await client.get("/api/articles/not-a-number")
    assert bad_id.status_code == 400
    assert bad_id.json() == {"message": "Invalid article ID"}

    # parseInt accepts leading digits.
    assert (await client.get("/api/articles/1abc")).status_code in (200, 404)


async def test_news_og_page(client):
    listing = await client.get("/api/articles/latest?limit=1")
    article = listing.json()["data"][0]
    page = await client.get(f"/news/{article['id']}")
    assert page.status_code == 200
    assert page.headers["content-type"] == "text/html; charset=utf-8"
    assert (
        f"<title>{article['title']} | Impara News</title>" in page.text
        or "| Impara News</title>" in page.text
    )
    assert '<meta property="og:type" content="article" />' in page.text
    assert "Redirecting…" in page.text
    assert '<meta http-equiv="refresh"' in page.text
    assert not page.text.endswith("\n")

    assert (await client.get("/news/abc")).status_code == 400
    assert (await client.get("/news/abc")).text == "Invalid id"
    assert (await client.get("/news/999999999")).status_code == 404
    assert (await client.get("/news/999999999")).text == "Not found"
