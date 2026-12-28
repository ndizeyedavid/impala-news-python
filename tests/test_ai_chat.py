"""Tests for full page AI chat: sessions, conversations, retrieval and sources."""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from app.core.config import settings
from app.services import ai_service

SESSION_A = {"X-Impala-Session": "session-test-123456"}
SESSION_B = {"X-Impala-Session": "session-test-654321"}


async def _create_article(client, admin_headers, db, *, title: str, content: str) -> dict[str, Any]:
    cats = await client.get("/api/categories")
    category_id = cats.json()["categories"][0]["id"]
    created = await client.post(
        "/api/articles",
        headers=admin_headers,
        json={
            "title": title,
            "content": content,
            "excerpt": "",
            "categoryId": category_id,
            "authorName": "Test Reporter",
            "imageUrl": "/uploads/ai-chat-test.png",
            "status": "published",
        },
    )
    assert created.status_code == 201, created.text
    return created.json()


def _install_fake_groq(monkeypatch):
    calls: list[list[dict[str, str]]] = []

    async def fake_call_groq(messages, **_kwargs):
        calls.append(messages)
        source_ids = [int(value) for value in re.findall(r"SOURCE ARTICLE ID: (\d+)", messages[1]["content"])]
        used = source_ids[:1]
        return json.dumps(
            {
                "answer": "**Ingingo nyamukuru**\n\n- Icya mbere\n- Icya kabili",
                "language": "rw",
                "usedArticleIds": used,
            }
        )

    monkeypatch.setattr(settings, "groq_api_key", "test-key")
    monkeypatch.setattr(settings, "groq_model", "test-groq-model")
    monkeypatch.setattr(settings, "groq_api_url", "https://groq.test/chat/completions")
    monkeypatch.setattr(ai_service, "call_groq", fake_call_groq)
    return calls


async def test_ai_article_picker_and_session_validation(client, admin_headers, db):
    suffix = uuid.uuid4().hex[:8]
    created = await _create_article(
        client,
        admin_headers,
        db,
        title=f"Picker article {suffix}",
        content=f"<p>Content with pickerkeyword{suffix} inside.</p>",
    )
    article_id = created["id"]
    try:
        found = await client.get(f"/api/ai/articles?q=pickerkeyword{suffix}")
        assert found.status_code == 200
        items = found.json()["articles"]
        assert any(item["id"] == article_id for item in items)
        match = next(item for item in items if item["id"] == article_id)
        assert match["title"] == f"Picker article {suffix}"
        assert match["slug"] == f"picker-article-{suffix}"
        assert match["imageUrl"] == "/uploads/ai-chat-test.png"
        assert "pickerkeyword" in match["excerpt"] or match["excerpt"]

        listed = await client.get("/api/ai/articles?limit=5")
        assert listed.status_code == 200
        assert len(listed.json()["articles"]) <= 5

        bad_session = await client.post("/api/ai/chat", json={"message": "Hello"})
        assert bad_session.status_code == 400
        assert bad_session.json()["message"] == "Invalid session"
        assert (await client.get("/api/ai/conversations")).status_code == 400
        assert (
            await client.post(
                "/api/ai/chat",
                headers=SESSION_A,
                json={"message": ""},
            )
        ).status_code == 400
    finally:
        await db.execute("DELETE FROM articles WHERE id = $1", article_id)


async def test_ai_chat_conversation_flow_sources_and_sessions(client, admin_headers, db, monkeypatch):
    suffix = uuid.uuid4().hex[:8]
    alpha_term = f"alphaai{suffix}"
    beta_term = f"betaai{suffix}"
    article_a = await _create_article(
        client,
        admin_headers,
        db,
        title=f"Alpha story {suffix}",
        content=f"<p>Detailed report about {alpha_term} and its impact.</p>",
    )
    article_b = await _create_article(
        client,
        admin_headers,
        db,
        title=f"Beta story {suffix}",
        content=f"<p>Background about {beta_term} for attached context.</p>",
    )
    calls = _install_fake_groq(monkeypatch)
    conversation_id: int | None = None
    try:
        first = await client.post(
            "/api/ai/chat",
            headers=SESSION_A,
            json={"message": f"What happened with {alpha_term}?", "language": "auto"},
        )
        assert first.status_code == 200, first.text
        body = first.json()
        conversation_id = body["conversation"]["id"]
        assert body["conversation"]["title"].startswith("What happened with")
        assert body["language"] == "rw"
        assert body["model"] == "test-groq-model"
        assert body["userMessage"]["role"] == "user"
        assert body["userMessage"]["content"].startswith("What happened with")
        assistant = body["assistantMessage"]
        assert assistant["role"] == "assistant"
        assert assistant["content"].startswith("**Ingingo nyamukuru**")
        assert len(assistant["references"]) == 1
        reference = assistant["references"][0]
        assert reference["articleId"] == article_a["id"]
        assert reference["title"] == f"Alpha story {suffix}"
        assert reference["slug"] == f"alpha-story-{suffix}"
        assert reference["imageUrl"] == "/uploads/ai-chat-test.png"
        assert alpha_term in reference["excerpt"]
        assert len(calls) == 1
        assert f"SOURCE ARTICLE ID: {article_a['id']}" in calls[0][1]["content"]

        # Session A sees the conversation; session B cannot read, list or delete it.
        listed = await client.get("/api/ai/conversations", headers=SESSION_A)
        assert listed.status_code == 200
        assert [c["id"] for c in listed.json()["conversations"]] == [conversation_id]
        other_list = await client.get("/api/ai/conversations", headers=SESSION_B)
        assert other_list.json()["conversations"] == []
        assert (
            await client.get(f"/api/ai/conversations/{conversation_id}", headers=SESSION_B)
        ).status_code == 404
        assert (
            await client.delete(f"/api/ai/conversations/{conversation_id}", headers=SESSION_B)
        ).status_code == 404

        loaded = await client.get(f"/api/ai/conversations/{conversation_id}", headers=SESSION_A)
        assert loaded.status_code == 200
        assert len(loaded.json()["messages"]) == 2

        # Attached article is primary and previous history is sent to the model.
        second = await client.post(
            "/api/ai/chat",
            headers=SESSION_A,
            json={
                "conversationId": conversation_id,
                "message": "Tell me more about the attached story",
                "language": "en",
                "articleIds": [article_b["id"]],
            },
        )
        assert second.status_code == 200, second.text
        second_body = second.json()
        assert second_body["conversation"]["id"] == conversation_id
        assert len(second_body["assistantMessage"]["references"]) == 1
        assert second_body["assistantMessage"]["references"][0]["articleId"] == article_b["id"]
        assert second_body["userMessage"]["attachedArticles"][0]["articleId"] == article_b["id"]
        assert len(calls) == 2
        second_messages = calls[1]
        assert f"SOURCE ARTICLE ID: {article_b['id']} (PRIMARY ATTACHED)" in second_messages[1]["content"]
        history_roles = [m["role"] for m in second_messages[2:-1]]
        assert history_roles == ["user", "assistant"]
        assert "Previous question" not in second_messages[1]["content"]

        loaded_after = await client.get(f"/api/ai/conversations/{conversation_id}", headers=SESSION_A)
        assert len(loaded_after.json()["messages"]) == 4

        # Validation: too many articles, missing article, unknown conversation.
        too_many = await client.post(
            "/api/ai/chat",
            headers=SESSION_A,
            json={"message": "Hi", "articleIds": [1, 2, 3, 4]},
        )
        assert too_many.status_code == 400
        missing = await client.post(
            "/api/ai/chat",
            headers=SESSION_A,
            json={"message": "Hi", "articleIds": [999999]},
        )
        assert missing.status_code == 400
        unknown_conv = await client.post(
            "/api/ai/chat",
            headers=SESSION_A,
            json={"conversationId": 999999, "message": "Hi"},
        )
        assert unknown_conv.status_code == 404

        # Delete conversation and confirm it is gone.
        deleted = await client.delete(f"/api/ai/conversations/{conversation_id}", headers=SESSION_A)
        assert deleted.status_code == 200
        assert deleted.json() == {"success": True, "message": "Conversation deleted"}
        assert (
            await client.get(f"/api/ai/conversations/{conversation_id}", headers=SESSION_A)
        ).status_code == 404
        conversation_id = None
    finally:
        if conversation_id is not None:
            await db.execute("DELETE FROM ai_conversations WHERE id = $1", conversation_id)
        await db.execute("DELETE FROM articles WHERE id = ANY($1::int[])", [article_a["id"], article_b["id"]])


async def test_ai_conversation_handoff_and_unconfigured(client, admin_headers, db, monkeypatch):
    suffix = uuid.uuid4().hex[:8]
    article = await _create_article(
        client,
        admin_headers,
        db,
        title=f"Handoff story {suffix}",
        content="<p>Handoff content.</p>",
    )
    conversation_id: int | None = None
    try:
        handoff = await client.post(
            "/api/ai/conversations",
            headers=SESSION_A,
            json={
                "messages": [
                    {"role": "user", "content": "First floating question"},
                    {"role": "assistant", "content": "**First answer** from floating chat"},
                    {"role": "system", "content": "ignored"},
                    {"role": "user", "content": ""},
                ]
            },
        )
        assert handoff.status_code == 201, handoff.text
        data = handoff.json()
        conversation_id = data["conversation"]["id"]
        assert data["conversation"]["title"] == "First floating question"
        assert len(data["messages"]) == 2
        assert data["messages"][0]["role"] == "user"
        assert data["messages"][1]["content"] == "**First answer** from floating chat"

        loaded = await client.get(f"/api/ai/conversations/{conversation_id}", headers=SESSION_A)
        assert len(loaded.json()["messages"]) == 2

        monkeypatch.setattr(settings, "groq_api_key", None)
        missing_article = await client.post(
            "/api/ai/chat",
            headers=SESSION_A,
            json={"conversationId": conversation_id, "message": "Hi", "articleIds": [999999]},
        )
        assert missing_article.status_code == 400
        monkeypatch.setattr(settings, "groq_api_key", None)
        unconfigured = await client.post(
            "/api/ai/chat",
            headers=SESSION_A,
            json={"conversationId": conversation_id, "message": "Hello"},
        )
        assert unconfigured.status_code == 503
        assert unconfigured.json() == {"success": False, "message": "AI is not configured yet."}
    finally:
        if conversation_id is not None:
            await db.execute("DELETE FROM ai_conversations WHERE id = $1", conversation_id)
        await db.execute("DELETE FROM articles WHERE id = $1", article["id"])


async def test_ai_chat_prompt_helpers():
    assert "alpha" in ai_service.extract_keywords("What about alpha and beta?")
    assert ai_service.extract_keywords("kuri iyi nkuru") == []
    payload = ai_service.normalize_chat_payload(
        {"answer": "  **Answer**  ", "usedArticleIds": [5, 999, "6"], "language": "en"},
        "auto",
        [5, 6],
    )
    assert payload == {
        "answer": "**Answer**",
        "output_language": "en",
        "used_article_ids": [5, 6],
    }
    fallback = ai_service.normalize_chat_payload({"answer": "A", "usedArticleIds": []}, "rw", [9])
    assert fallback["used_article_ids"] == [9]
    assert fallback["output_language"] == "rw"
