"""Tests for Groq-powered article summaries and Q&A (mocked Groq transport)."""

from __future__ import annotations

import json
import uuid
from typing import Any

import httpx
import pytest

from app.core.config import settings
from app.services import ai_service


def _groq_response(content: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-test",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}}],
    }


async def _create_published_article(client, admin_headers, db) -> tuple[int, str]:
    cats = await client.get("/api/categories")
    category_id = cats.json()["categories"][0]["id"]
    suffix = uuid.uuid4().hex[:8]
    payload = {
        "title": f"AI Test Article {suffix}",
        "content": "<p>Rwanda's economy grew strongly this quarter. Minister Jean noted the news.</p>",
        "excerpt": "Short excerpt",
        "categoryId": category_id,
        "authorName": "Test Reporter",
        "status": "published",
    }
    created = await client.post("/api/articles", headers=admin_headers, json=payload)
    assert created.status_code == 201, created.text
    article_id = created.json()["id"]
    return article_id, suffix


async def test_ai_summary_cached_regenerated_and_deleted(client, admin_headers, db, monkeypatch):
    monkeypatch.setattr(settings, "groq_api_key", "test-key")
    monkeypatch.setattr(settings, "groq_model", "test-groq-model")
    monkeypatch.setattr(settings, "groq_api_url", "https://groq.test/chat/completions")

    article_id, suffix = await _create_published_article(client, admin_headers, db)
    calls: list[dict[str, Any]] = []

    async def fake_call_groq(messages, **kwargs):
        calls.append({"messages": messages, **kwargs})
        return json.dumps(
            {
                "language": "rw",
                "summary": f"Incamake y'ingenzi kuri {suffix}.",
                "keyPoints": ["Ikipe yatangaje umubare mushya.", "Abaturage bakomeza kwiteza imbere."],
                "importantDetails": [
                    {"label": "Minisitiri", "value": "Jean"},
                    {"label": "Igihugu", "value": "Rwanda"},
                ],
            }
        )

    monkeypatch.setattr(ai_service, "call_groq", fake_call_groq)

    try:
        first = await client.get(f"/api/articles/{article_id}/ai-summary?lang=auto&cb=1")
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["success"] is True
        assert body["cached"] is False
        assert body["requestedLanguage"] == "auto"
        assert body["language"] == "rw"
        assert body["summary"] == f"Incamake y'ingenzi kuri {suffix}."
        assert len(body["keyPoints"]) == 2
        assert body["importantDetails"][0] == {"label": "Minisitiri", "value": "Jean"}
        assert body["model"] == "test-groq-model"
        assert len(calls) == 1
        assert calls[0]["json_mode"] is True
        assert "kinyarwanda" in str(calls[0]["messages"]).lower()

        # Second read is served from the DB cache without calling Groq.
        second = await client.get(f"/api/articles/{article_id}/ai-summary?lang=auto&cb=2")
        assert second.status_code == 200
        assert second.json()["cached"] is True
        assert len(calls) == 1

        # Editing the article invalidates the cache hash on next read.
        await db.execute("UPDATE articles SET content = $1 WHERE id = $2", "Updated body text", article_id)
        third = await client.get(f"/api/articles/{article_id}/ai-summary?lang=auto&cb=3")
        assert third.status_code == 200
        assert third.json()["cached"] is False
        assert len(calls) == 2

        # Explicit language target calls Groq and caches separately.
        fourth = await client.get(f"/api/articles/{article_id}/ai-summary?lang=en&cb=4")
        assert fourth.status_code == 200
        assert fourth.json()["requestedLanguage"] == "en"
        assert fourth.json()["cached"] is False
        assert len(calls) == 3

        # Admin list sees cached summaries.
        assert (await client.get("/api/ai-summaries")).status_code == 401
        listed = await client.get("/api/ai-summaries", headers=admin_headers)
        assert listed.status_code == 200
        rows = [row for row in listed.json()["summaries"] if row["articleId"] == article_id]
        assert len(rows) == 2
        auto_row = next(row for row in rows if row["requestedLanguage"] == "auto")
        assert auto_row["articleTitle"].startswith("AI Test Article")
        assert auto_row["articleSlug"] == f"ai-test-article-{suffix}"

        # Admin regenerate calls Groq even when a fresh cache row exists.
        regenerated = await client.post(
            f"/api/ai-summaries/{article_id}/regenerate",
            headers=admin_headers,
            json={"language": "auto"},
        )
        assert regenerated.status_code == 200, regenerated.text
        assert regenerated.json()["cached"] is False
        assert len(calls) == 4

        # Admin delete clears the cache row.
        deleted = await client.delete(f"/api/ai-summaries/{auto_row['id']}", headers=admin_headers)
        assert deleted.status_code == 200
        assert deleted.json() == {"success": True, "message": "AI summary deleted"}
        missing = await client.delete(f"/api/ai-summaries/{auto_row['id']}", headers=admin_headers)
        assert missing.status_code == 404
    finally:
        await db.execute("DELETE FROM articles WHERE id = $1", article_id)


async def test_ai_summary_validation_and_unconfigured(client, admin_headers, db, monkeypatch):
    monkeypatch.setattr(settings, "groq_api_key", None)
    article_id, _suffix = await _create_published_article(client, admin_headers, db)
    try:
        assert (await client.get("/api/articles/not-a-number/ai-summary")).status_code == 400
        assert (await client.get("/api/articles/999999/ai-summary")).status_code == 404
        bad_lang = await client.get(f"/api/articles/{article_id}/ai-summary?lang=de")
        assert bad_lang.status_code == 400
        missing = await client.get("/api/articles/999999/ai-summary?lang=auto")
        assert missing.status_code == 404

        unconfigured = await client.get(f"/api/articles/{article_id}/ai-summary?lang=auto")
        assert unconfigured.status_code == 503
        assert unconfigured.json() == {"success": False, "message": "AI is not configured yet."}

        # Draft articles are hidden from the public summary endpoint.
        draft = await db.fetchval("SELECT id FROM articles WHERE status = 'draft' LIMIT 1")
        if draft:
            hidden = await client.get(f"/api/articles/{draft}/ai-summary?lang=auto")
            assert hidden.status_code == 404

        # Admin routes require admin role.
        assert (await client.get("/api/ai-summaries")).status_code == 401
        assert (
            await client.post(f"/api/ai-summaries/{article_id}/regenerate", json={"language": "auto"})
        ).status_code == 401
    finally:
        await db.execute("DELETE FROM articles WHERE id = $1", article_id)


async def test_ai_question_flow_and_validation(client, admin_headers, db, monkeypatch):
    monkeypatch.setattr(settings, "groq_api_key", "test-key")
    monkeypatch.setattr(settings, "groq_model", "test-groq-model")
    monkeypatch.setattr(settings, "groq_api_url", "https://groq.test/chat/completions")

    article_id, _suffix = await _create_published_article(client, admin_headers, db)
    calls: list[dict[str, Any]] = []

    async def fake_call_groq(messages, **kwargs):
        calls.append({"messages": messages, **kwargs})
        return "Iyi ngingo ivuga ku buzima bw'ubukungu bw'u Rwanda."

    monkeypatch.setattr(ai_service, "call_groq", fake_call_groq)

    try:
        missing = await client.post(f"/api/articles/{article_id}/ask", json={})
        assert missing.status_code == 400
        assert missing.json()["message"] == "Question is required"

        too_long = await client.post(
            f"/api/articles/{article_id}/ask",
            json={"question": "x" * 1001},
        )
        assert too_long.status_code == 400

        bad_lang = await client.post(
            f"/api/articles/{article_id}/ask",
            json={"question": "What happened?", "language": "de"},
        )
        assert bad_lang.status_code == 400

        asked = await client.post(
            f"/api/articles/{article_id}/ask",
            json={
                "question": "What happened?",
                "language": "rw",
                "history": [
                    {"role": "user", "content": "Earlier question"},
                    {"role": "assistant", "content": "Earlier answer"},
                    {"role": "system", "content": "ignore me"},
                    {"role": "user", "content": ""},
                ],
            },
        )
        assert asked.status_code == 200, asked.text
        body = asked.json()
        assert body["success"] is True
        assert body["answer"].startswith("Iyi ngingo")
        assert body["requestedLanguage"] == "rw"
        assert body["model"] == "test-groq-model"
        assert len(calls) == 1
        sent = calls[0]["messages"]
        assert sent[0]["role"] == "system"
        assert "ARTICLE CONTEXT" in sent[1]["content"]
        history_roles = [m["role"] for m in sent[2:-1]]
        assert history_roles == ["user", "assistant"]
        assert sent[-1] == {"role": "user", "content": "What happened?"}
        assert calls[0]["json_mode"] is False

        # Missing article / draft not found for Q&A.
        missing_article = await client.post("/api/articles/999999/ask", json={"question": "Hi?"})
        assert missing_article.status_code == 404
    finally:
        await db.execute("DELETE FROM articles WHERE id = $1", article_id)


async def test_ai_summary_output_validation(monkeypatch):
    assert ai_service.html_to_text("<p>Hello <b>world</b></p><script>x()</script>") == "Hello world"
    payload = ai_service.normalize_summary_payload(
        {
            "summary": "  A   short summary ",
            "key_points": ["point one", "", "point two"],
            "important_details": ["A detail", {"title": "Who", "value": "Someone"}],
            "language": "fr",
        },
        "auto",
    )
    assert payload == {
        "output_language": "fr",
        "summary": "A short summary",
        "key_points": ["point one", "point two"],
        "important_details": [
            {"label": "Detail", "value": "A detail"},
            {"label": "Who", "value": "Someone"},
        ],
    }
    with pytest.raises(ai_service.AIUnavailableError):
        ai_service.normalize_summary_payload({"summary": ""}, "auto")


async def test_ai_groq_http_error_mapping(client, admin_headers, db, monkeypatch):
    monkeypatch.setattr(settings, "groq_api_key", "bad-key")
    monkeypatch.setattr(settings, "groq_model", "test-groq-model")
    monkeypatch.setattr(settings, "groq_api_url", "https://groq.test/chat/completions")
    article_id, _suffix = await _create_published_article(client, admin_headers, db)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "invalid api key"}})

    transport = httpx.MockTransport(handler)
    original_client = httpx.AsyncClient

    def patched_client(*args, **kwargs):
        kwargs["transport"] = transport
        return original_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", patched_client)
    try:
        res = await client.get(f"/api/articles/{article_id}/ai-summary?lang=auto")
        assert res.status_code == 503
        assert res.json() == {"success": False, "message": "AI is not configured correctly."}
    finally:
        await db.execute("DELETE FROM articles WHERE id = $1", article_id)
