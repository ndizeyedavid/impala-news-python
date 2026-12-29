"""AI observability: per-call usage events and admin analytics."""

from __future__ import annotations

import json
import logging
import math
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.models.content import AiConversation, AiMessage, ArticleAiSummary

logger = logging.getLogger("impala.ai.usage")

DEFAULT_MODEL = "openai/gpt-oss-120b"
DEFAULT_API_URL = "https://api.groq.com/openai/v1/chat/completions"

DDL = (
    """
    CREATE TABLE IF NOT EXISTS ai_usage_events (
      id BIGSERIAL PRIMARY KEY,
      created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
      provider TEXT NOT NULL DEFAULT 'groq',
      model TEXT NOT NULL DEFAULT '',
      operation TEXT NOT NULL DEFAULT 'unknown',
      status TEXT NOT NULL DEFAULT 'success',
      http_status INTEGER,
      latency_ms INTEGER NOT NULL DEFAULT 0,
      prompt_tokens INTEGER,
      completion_tokens INTEGER,
      total_tokens INTEGER,
      tokens_estimated BOOLEAN NOT NULL DEFAULT FALSE,
      prompt_chars INTEGER NOT NULL DEFAULT 0,
      completion_chars INTEGER NOT NULL DEFAULT 0,
      message_count INTEGER NOT NULL DEFAULT 0,
      finish_reason TEXT,
      error_type TEXT,
      error_message TEXT,
      metadata JSONB NOT NULL DEFAULT '{}'::jsonb
    )
    """,
    "CREATE INDEX IF NOT EXISTS ai_usage_events_created_at_idx ON ai_usage_events (created_at DESC)",
    "CREATE INDEX IF NOT EXISTS ai_usage_events_operation_idx ON ai_usage_events (operation)",
    "CREATE INDEX IF NOT EXISTS ai_usage_events_status_idx ON ai_usage_events (status)",
)

OPERATION_LABELS = {
    "summary": "Article summary",
    "article_ask": "Article Q&A",
    "chat": "AI chat",
    "title": "Conversation title",
    "unknown": "Other",
}

RANGES = {
    "24h": {"key": "24h", "label": "Last 24 hours", "days": 1},
    "7d": {"key": "7d", "label": "Last 7 days", "days": 7},
    "30d": {"key": "30d", "label": "Last 30 days", "days": 30},
    "all": {"key": "all", "label": "All time", "days": None},
}

_table_ready = False


def resolve_ai_model() -> str:
    return (settings.groq_model or DEFAULT_MODEL).strip() or DEFAULT_MODEL


def operation_label(operation: str | None) -> str:
    return OPERATION_LABELS.get(str(operation or "unknown"), OPERATION_LABELS["unknown"])


async def ensure_ai_usage_table() -> None:
    global _table_ready
    if _table_ready:
        return
    async with engine.begin() as conn:
        for statement in DDL:
            await conn.execute(text(statement))
    _table_ready = True


async def log_ai_usage_event(event: dict[str, Any] | None = None) -> None:
    event = event or {}
    await ensure_ai_usage_table()

    def to_int(value: Any) -> int | None:
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    metadata = event.get("metadata") if isinstance(event.get("metadata"), dict) else {}
    params = {
        "provider": str(event.get("provider") or "groq"),
        "model": str(event.get("model") or "unknown"),
        "operation": str(event.get("operation") or "unknown"),
        "status": str(event.get("status") or "success"),
        "http_status": to_int(event.get("httpStatus")),
        "latency_ms": to_int(event.get("latencyMs")) or 0,
        "prompt_tokens": to_int(event.get("promptTokens")),
        "completion_tokens": to_int(event.get("completionTokens")),
        "total_tokens": to_int(event.get("totalTokens")),
        "tokens_estimated": bool(event.get("tokensEstimated")),
        "prompt_chars": to_int(event.get("promptChars")) or 0,
        "completion_chars": to_int(event.get("completionChars")) or 0,
        "message_count": to_int(event.get("messageCount")) or 0,
        "finish_reason": (str(event.get("finishReason"))[:80] if event.get("finishReason") else None),
        "error_type": (str(event.get("errorType"))[:80] if event.get("errorType") else None),
        "error_message": (str(event.get("errorMessage"))[:600] if event.get("errorMessage") else None),
        "metadata": json.dumps(metadata),
    }
    async with SessionLocal() as session:
        await session.execute(
            text(
                """
                INSERT INTO ai_usage_events
                  (provider, model, operation, status, http_status, latency_ms,
                   prompt_tokens, completion_tokens, total_tokens, tokens_estimated,
                   prompt_chars, completion_chars, message_count, finish_reason,
                   error_type, error_message, metadata)
                VALUES
                  (:provider, :model, :operation, :status, :http_status, :latency_ms,
                   :prompt_tokens, :completion_tokens, :total_tokens, :tokens_estimated,
                   :prompt_chars, :completion_chars, :message_count, :finish_reason,
                   :error_type, :error_message, CAST(:metadata AS jsonb))
                """
            ),
            params,
        )
        await session.commit()


def _parse_range(raw: Any) -> dict[str, Any]:
    key = str(raw or "7d").strip().lower()
    return RANGES.get(key, RANGES["7d"])


def _percentile(values: list[int], p: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, math.ceil((p / 100) * len(ordered)) - 1))
    return ordered[index]


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _iso(dt: datetime | None) -> str | None:
    value = _as_utc(dt)
    if value is None:
        return None
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _js_round(value: float) -> int:
    return int(value + 0.5)


def _bucket_key(dt: datetime, grain: str) -> str:
    value = _as_utc(dt) or datetime.now(UTC)
    if grain == "hour":
        return _iso(value.replace(minute=0, second=0, microsecond=0)) or ""
    if grain == "month":
        return _iso(value.replace(day=1, hour=0, minute=0, second=0, microsecond=0)) or ""
    return _iso(value.replace(hour=0, minute=0, second=0, microsecond=0)) or ""


def _next_month(dt: datetime) -> datetime:
    if dt.month == 12:
        return dt.replace(year=dt.year + 1, month=1)
    return dt.replace(month=dt.month + 1)


def _build_series(
    rows: list[dict[str, Any]], range_info: dict[str, Any], now: datetime
) -> tuple[str, list[dict[str, Any]]]:
    if not rows and range_info["key"] == "all":
        return "day", []

    grain = "day"
    end = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if range_info["key"] == "24h":
        grain = "hour"
        end = now.replace(minute=0, second=0, microsecond=0)
        cursor = end - timedelta(hours=23)
    elif range_info["key"] == "all":
        dates = sorted(row["created_at"] for row in rows if row.get("created_at"))
        earliest = dates[0] if dates else now
        earliest_day = earliest.replace(hour=0, minute=0, second=0, microsecond=0)
        span_days = _js_round((end - earliest_day).total_seconds() / 86_400)
        grain = "month" if span_days > 120 else "day"
        cursor = earliest_day.replace(day=1) if grain == "month" else earliest_day
    else:
        days = int(range_info["days"] or 7)
        cursor = end - timedelta(days=days - 1)

    buckets: dict[str, dict[str, Any]] = {}
    ordered: list[dict[str, Any]] = []
    guard = 0
    while cursor <= end and guard < 400:
        guard += 1
        key = _iso(cursor) or ""
        bucket = {
            "bucket": key,
            "requests": 0,
            "success": 0,
            "errors": 0,
            "rateLimited": 0,
            "totalTokens": 0,
            "_latency_sum": 0,
            "_latency_count": 0,
        }
        buckets[key] = bucket
        ordered.append(bucket)
        if grain == "hour":
            cursor = cursor + timedelta(hours=1)
        elif grain == "month":
            cursor = _next_month(cursor)
        else:
            cursor = cursor + timedelta(days=1)

    for row in rows:
        key = _bucket_key(row["created_at"], grain)
        bucket = buckets.get(key)
        if bucket is None:
            continue
        bucket["requests"] += 1
        if row["status"] == "success":
            bucket["success"] += 1
        elif row["status"] == "rate_limited":
            bucket["rateLimited"] += 1
        else:
            bucket["errors"] += 1
        bucket["totalTokens"] += int(row["total_tokens"] or 0)
        bucket["_latency_sum"] += int(row["latency_ms"] or 0)
        bucket["_latency_count"] += 1

    series = []
    for bucket in ordered:
        count = bucket.pop("_latency_count")
        latency_sum = bucket.pop("_latency_sum")
        bucket["avgLatencyMs"] = _js_round(latency_sum / count) if count else 0
        series.append(bucket)
    return grain, series


def _serialize_event(row: dict[str, Any], verbose: bool) -> dict[str, Any]:
    def maybe_int(value: Any) -> int | None:
        if value is None:
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    event: dict[str, Any] = {
        "id": int(row["id"]),
        "createdAt": _iso(row["created_at"]),
        "provider": row["provider"] or "groq",
        "model": row["model"] or "unknown",
        "operation": row["operation"] or "unknown",
        "operationLabel": operation_label(row["operation"]),
        "status": row["status"] or "success",
        "httpStatus": maybe_int(row["http_status"]),
        "latencyMs": int(row["latency_ms"] or 0),
        "promptTokens": maybe_int(row["prompt_tokens"]),
        "completionTokens": maybe_int(row["completion_tokens"]),
        "totalTokens": maybe_int(row["total_tokens"]),
        "tokensEstimated": bool(row["tokens_estimated"]),
        "promptChars": int(row["prompt_chars"] or 0),
        "completionChars": int(row["completion_chars"] or 0),
        "messageCount": int(row["message_count"] or 0),
        "finishReason": row["finish_reason"] or None,
        "errorType": row["error_type"] or None,
    }
    if verbose:
        event["errorMessage"] = row["error_message"] or None
        metadata = row["metadata"]
        if isinstance(metadata, str):
            try:
                metadata = json.loads(metadata)
            except Exception:  # noqa: BLE001
                metadata = {}
        event["metadata"] = metadata if isinstance(metadata, dict) else {}
    return event


async def get_ai_analytics(
    session: AsyncSession, *, range_key: Any = "7d", verbose: bool = False
) -> dict[str, Any]:
    await ensure_ai_usage_table()
    range_info = _parse_range(range_key)
    now = datetime.now(UTC)

    since: datetime | None = None
    if range_info["key"] == "24h":
        end_hour = now.replace(minute=0, second=0, microsecond=0)
        since = end_hour - timedelta(hours=23)
    elif range_info["days"]:
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        since = today - timedelta(days=int(range_info["days"]) - 1)

    columns = """
      id, created_at, provider, model, operation, status, http_status, latency_ms,
      prompt_tokens, completion_tokens, total_tokens, tokens_estimated,
      prompt_chars, completion_chars, message_count, finish_reason,
      error_type, error_message, metadata
    """
    if since is not None:
        result = await session.execute(
            text(
                f"SELECT {columns} FROM ai_usage_events WHERE created_at >= :since ORDER BY created_at DESC"
            ),
            {"since": since},
        )
    else:
        result = await session.execute(
            text(f"SELECT {columns} FROM ai_usage_events ORDER BY created_at DESC")
        )
    raw_rows = [dict(row) for row in result.mappings().all()]
    rows = []
    for row in raw_rows:
        row["created_at"] = _as_utc(row.get("created_at")) or now
        row["latency_ms"] = int(row.get("latency_ms") or 0)
        row["prompt_chars"] = int(row.get("prompt_chars") or 0)
        row["completion_chars"] = int(row.get("completion_chars") or 0)
        row["message_count"] = int(row.get("message_count") or 0)
        rows.append(row)

    summary_total = int(await session.scalar(select(func.count()).select_from(ArticleAiSummary)) or 0)
    summary_lang_rows = (
        await session.execute(
            select(ArticleAiSummary.language, func.count()).group_by(ArticleAiSummary.language)
        )
    ).all()
    latest_summary = await session.scalar(select(func.max(ArticleAiSummary.updated_at)))
    conversation_total = int(await session.scalar(select(func.count()).select_from(AiConversation)) or 0)
    message_role_rows = (
        await session.execute(select(AiMessage.role, func.count()).group_by(AiMessage.role))
    ).all()
    latest_conversation = await session.scalar(select(func.max(AiConversation.updated_at)))

    requests = len(rows)
    success = errors = rate_limited = 0
    prompt_tokens = completion_tokens = total_tokens = 0
    reported_events = estimated_events = 0
    prompt_chars = completion_chars = 0
    latency_sum = 0
    last_success_at: datetime | None = None
    last_error_at: datetime | None = None
    latencies: list[int] = []
    operation_map: dict[str, dict[str, Any]] = {}
    model_map: dict[str, dict[str, Any]] = {}

    for row in rows:
        latency = int(row["latency_ms"] or 0)
        latency_sum += latency
        latencies.append(latency)
        prompt_chars += int(row["prompt_chars"] or 0)
        completion_chars += int(row["completion_chars"] or 0)
        status = row["status"]
        created = row["created_at"]
        is_success = status == "success"
        is_rate_limited = status == "rate_limited"
        if is_success:
            success += 1
            if last_success_at is None or created > last_success_at:
                last_success_at = created
        elif is_rate_limited:
            rate_limited += 1
            if last_error_at is None or created > last_error_at:
                last_error_at = created
        else:
            errors += 1
            if last_error_at is None or created > last_error_at:
                last_error_at = created

        if row["total_tokens"] is not None:
            if row["tokens_estimated"]:
                estimated_events += 1
            else:
                reported_events += 1
            prompt_tokens += int(row["prompt_tokens"] or 0)
            completion_tokens += int(row["completion_tokens"] or 0)
            total_tokens += int(row["total_tokens"] or 0)

        op_key = str(row["operation"] or "unknown")
        op = operation_map.setdefault(
            op_key,
            {
                "operation": op_key,
                "label": operation_label(op_key),
                "requests": 0,
                "success": 0,
                "errors": 0,
                "rateLimited": 0,
                "promptTokens": 0,
                "completionTokens": 0,
                "totalTokens": 0,
                "_latency_sum": 0,
            },
        )
        op["requests"] += 1
        if is_success:
            op["success"] += 1
        elif is_rate_limited:
            op["rateLimited"] += 1
        else:
            op["errors"] += 1
        op["promptTokens"] += int(row["prompt_tokens"] or 0)
        op["completionTokens"] += int(row["completion_tokens"] or 0)
        op["totalTokens"] += int(row["total_tokens"] or 0)
        op["_latency_sum"] += latency

        model_key = str(row["model"] or "unknown")
        model = model_map.setdefault(
            model_key,
            {"model": model_key, "requests": 0, "errors": 0, "totalTokens": 0, "_latency_sum": 0},
        )
        model["requests"] += 1
        if not is_success:
            model["errors"] += 1
        model["totalTokens"] += int(row["total_tokens"] or 0)
        model["_latency_sum"] += latency

    operations = []
    for op in sorted(operation_map.values(), key=lambda item: item["requests"], reverse=True):
        latency_total = op.pop("_latency_sum")
        op["avgLatencyMs"] = _js_round(latency_total / op["requests"]) if op["requests"] else 0
        operations.append(op)

    models = []
    for model in sorted(model_map.values(), key=lambda item: item["requests"], reverse=True):
        latency_total = model.pop("_latency_sum")
        model["avgLatencyMs"] = _js_round(latency_total / model["requests"]) if model["requests"] else 0
        models.append(model)

    role_counts = {str(role): int(count) for role, count in message_role_rows}
    user_messages = role_counts.get("user", 0)
    assistant_messages = role_counts.get("assistant", 0)
    messages = sum(role_counts.values())

    grain, series = _build_series(rows, range_info, now)

    base_url_host: str | None = None
    try:
        base_url_host = urlsplit((settings.groq_api_url or DEFAULT_API_URL).strip()).netloc or None
    except Exception:  # noqa: BLE001
        base_url_host = None

    config: dict[str, Any] = {
        "provider": "groq",
        "model": resolve_ai_model(),
        "configured": bool((settings.groq_api_key or "").strip()),
        "verbose": bool(verbose),
    }
    if verbose:
        config["baseUrlHost"] = base_url_host

    return {
        "success": True,
        "range": range_info["key"],
        "rangeDays": range_info["days"],
        "rangeLabel": range_info["label"],
        "generatedAt": _iso(now),
        "seriesGrain": grain,
        "config": config,
        "totals": {
            "requests": requests,
            "success": success,
            "errors": errors,
            "rateLimited": rate_limited,
            "successRate": (_js_round((success / requests) * 1000) / 10) if requests else 0,
            "promptTokens": prompt_tokens,
            "completionTokens": completion_tokens,
            "totalTokens": total_tokens,
            "reportedEvents": reported_events,
            "estimatedEvents": estimated_events,
            "promptChars": prompt_chars,
            "completionChars": completion_chars,
            "avgLatencyMs": _js_round(latency_sum / requests) if requests else 0,
            "p50LatencyMs": _percentile(latencies, 50),
            "p95LatencyMs": _percentile(latencies, 95),
            "lastSuccessAt": _iso(last_success_at),
            "lastErrorAt": _iso(last_error_at),
        },
        "conversations": {
            "total": conversation_total,
            "messages": messages,
            "userMessages": user_messages,
            "assistantMessages": assistant_messages,
            "avgMessagesPerConversation": (
                _js_round((messages / conversation_total) * 10) / 10 if conversation_total else 0
            ),
            "latestAt": _iso(latest_conversation),
        },
        "summaries": {
            "total": summary_total,
            "languages": [
                {"language": str(language), "count": int(count)}
                for language, count in sorted(summary_lang_rows, key=lambda pair: int(pair[1]), reverse=True)
            ],
            "latestAt": _iso(latest_summary),
        },
        "operations": operations,
        "models": models,
        "series": series,
        "events": [_serialize_event(row, verbose) for row in rows[:60]],
    }


__all__ = [
    "ensure_ai_usage_table",
    "get_ai_analytics",
    "log_ai_usage_event",
    "operation_label",
    "resolve_ai_model",
]
