"""Tests for AI usage tracking and admin observability analytics."""

from __future__ import annotations

from app.services import ai_service
from app.services.ai_usage import log_ai_usage_event
from tests.conftest import forge_token


async def test_ai_analytics_requires_admin(client):
    assert (await client.get("/api/ai/analytics")).status_code == 401
    author_headers = {"Authorization": f"Bearer {forge_token(7, role='author')}"}
    assert (await client.get("/api/ai/analytics", headers=author_headers)).status_code == 403


async def test_ai_analytics_aggregates_events_and_verbose_mode(client, admin_headers, db):
    model = "pytest-monitor-model"
    events = [
        {
            "model": model,
            "operation": "chat",
            "status": "success",
            "httpStatus": 200,
            "latencyMs": 500,
            "promptTokens": 100,
            "completionTokens": 200,
            "totalTokens": 300,
            "tokensEstimated": False,
            "promptChars": 400,
            "completionChars": 800,
            "messageCount": 4,
            "finishReason": "stop",
            "metadata": {"maxTokens": 1800, "temperature": 0.3, "jsonMode": True},
        },
        {
            "model": model,
            "operation": "summary",
            "status": "success",
            "httpStatus": 200,
            "latencyMs": 800,
            "promptTokens": 50,
            "completionTokens": 100,
            "totalTokens": 150,
            "tokensEstimated": True,
            "promptChars": 200,
            "completionChars": 400,
            "messageCount": 2,
            "finishReason": "stop",
            "metadata": {"maxTokens": 1200, "temperature": 0.2, "jsonMode": True},
        },
        {
            "model": model,
            "operation": "title",
            "status": "rate_limited",
            "httpStatus": 429,
            "latencyMs": 120,
            "errorType": "rate_limit",
            "errorMessage": "Rate limit reached",
            "messageCount": 2,
            "metadata": {"maxTokens": 300},
        },
        {
            "model": model,
            "operation": "chat",
            "status": "error",
            "httpStatus": 503,
            "latencyMs": 210,
            "errorType": "upstream",
            "errorMessage": "Service unavailable",
            "messageCount": 2,
            "metadata": {"maxTokens": 900},
        },
    ]
    try:
        for event in events:
            await log_ai_usage_event(event)

        res = await client.get("/api/ai/analytics?range=24h", headers=admin_headers)
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["success"] is True
        assert body["range"] == "24h"
        assert body["seriesGrain"] == "hour"
        assert body["config"]["provider"] == "groq"
        assert body["config"]["model"]
        assert "baseUrlHost" not in body["config"]
        assert body["totals"]["requests"] >= 3
        assert body["totals"]["errors"] >= 1
        assert body["totals"]["rateLimited"] >= 1
        assert body["totals"]["promptTokens"] >= 150
        assert body["totals"]["completionTokens"] >= 300
        assert body["totals"]["estimatedEvents"] >= 1
        assert body["totals"]["reportedEvents"] >= 1
        assert body["totals"]["p95LatencyMs"] >= 500
        ops = {row["operation"]: row for row in body["operations"]}
        assert {"chat", "summary", "title"} <= set(ops)
        assert ops["chat"]["label"] == "AI chat"
        assert any(row["model"] == model for row in body["models"])
        mine = [event for event in body["events"] if event["model"] == model]
        assert {event["operation"] for event in mine} == {"chat", "summary", "title"}
        chat_event = next(
            event for event in mine if event["operation"] == "chat" and event["status"] == "success"
        )
        assert chat_event["totalTokens"] == 300
        assert chat_event["operationLabel"] == "AI chat"
        assert "metadata" not in chat_event
        assert "errorMessage" not in chat_event

        verbose = await client.get("/api/ai/analytics?range=7d&verbose=1", headers=admin_headers)
        assert verbose.status_code == 200, verbose.text
        vbody = verbose.json()
        assert vbody["config"]["verbose"] is True
        assert "baseUrlHost" in vbody["config"]
        vchat = next(
            event
            for event in vbody["events"]
            if event["model"] == model and event["operation"] == "chat" and event["status"] == "success"
        )
        assert vchat["metadata"]["maxTokens"] == 1800
        vrate = next(
            event for event in vbody["events"] if event["model"] == model and event["operation"] == "title"
        )
        assert vrate["errorType"] == "rate_limit"
        assert vrate["errorMessage"] == "Rate limit reached"
    finally:
        await db.execute("DELETE FROM ai_usage_events WHERE model = $1", model)


def test_extract_usage_prefers_provider_tokens_and_estimates_otherwise():
    reported = ai_service._extract_usage(
        {"usage": {"prompt_tokens": 12, "completion_tokens": 30, "total_tokens": 42}},
        999,
        999,
    )
    assert reported == {
        "promptTokens": 12,
        "completionTokens": 30,
        "totalTokens": 42,
        "tokensEstimated": False,
    }
    estimated = ai_service._extract_usage({}, 41, 81)
    assert estimated == {
        "promptTokens": 11,
        "completionTokens": 21,
        "totalTokens": 32,
        "tokensEstimated": True,
    }
