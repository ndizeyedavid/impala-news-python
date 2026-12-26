"""AI article summaries + article Q&A (Groq) with DB caching and admin controls."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.deps import AdminUser, SessionDep
from app.core.errors import ApiError
from app.core.http import api_guard, read_json_body
from app.core.jsutil import js_parse_int, prisma_iso, utcnow
from app.core.rate_limit import ai_ask_rate_limiter, ai_summary_rate_limiter
from app.models.content import Article, ArticleAiSummary, Category
from app.services.ai_service import (
    MAX_QUESTION_CHARS,
    AIUnavailableError,
    answer_question,
    article_content_hash,
    default_model,
    generate_summary,
    normalize_history,
    normalize_requested_language,
)

logger = logging.getLogger("impala.ai")

articles_router = APIRouter(prefix="/articles", tags=["AI"])
router = APIRouter(prefix="/ai-summaries", tags=["AI"])

_summary_locks: dict[tuple[int, str], asyncio.Lock] = {}


def _parse_id(raw: str | None, message: str = "Invalid article ID") -> int:
    parsed = js_parse_int(raw)
    if parsed is None:
        raise ApiError(400, {"success": False, "message": message})
    return parsed


def _language_from(value: Any) -> str:
    try:
        return normalize_requested_language(value)
    except ValueError:
        raise ApiError(400, {"success": False, "message": "Unsupported language"}) from None


async def _load_article(
    session: Any, article_id: int, *, allow_unpublished: bool
) -> tuple[Article, str | None]:
    row = (
        await session.execute(
            select(Article, Category.name)
            .join(Category, Article.category_id == Category.id)
            .where(Article.id == article_id)
        )
    ).first()
    if row is None:
        raise ApiError(404, {"success": False, "message": "Article not found"})
    article, category_name = row
    if not allow_unpublished and str(article.status) != "published":
        raise ApiError(404, {"success": False, "message": "Article not found"})
    return article, category_name


async def _read_summary(session: Any, article_id: int, language: str) -> ArticleAiSummary | None:
    return await session.scalar(
        select(ArticleAiSummary).where(
            ArticleAiSummary.article_id == article_id,
            ArticleAiSummary.language == language,
        )
    )


def _summary_payload(row: ArticleAiSummary, *, cached: bool) -> dict[str, Any]:
    output_language = row.output_language or ("rw" if row.language == "auto" else row.language)
    return {
        "success": True,
        "id": row.id,
        "articleId": row.article_id,
        "requestedLanguage": row.language,
        "language": output_language,
        "summary": row.summary,
        "keyPoints": list(row.key_points or []),
        "importantDetails": list(row.important_details or []),
        "model": row.model or default_model(),
        "cached": cached,
        "createdAt": prisma_iso(row.created_at),
        "updatedAt": prisma_iso(row.updated_at or row.created_at),
        "generatedAt": prisma_iso(row.updated_at or row.created_at),
    }


async def _upsert_summary(
    session: Any,
    article: Article,
    language: str,
    digest: str,
    payload: dict[str, Any],
) -> ArticleAiSummary:
    now = utcnow()
    statement = pg_insert(ArticleAiSummary).values(
        article_id=article.id,
        language=language,
        output_language=payload.get("output_language"),
        content_hash=digest,
        summary=payload["summary"],
        key_points=payload.get("key_points") or [],
        important_details=payload.get("important_details") or [],
        model=payload.get("model") or default_model(),
        created_at=now,
        updated_at=now,
    )
    statement = statement.on_conflict_do_update(
        index_elements=["article_id", "language"],
        set_={
            "output_language": statement.excluded.output_language,
            "content_hash": statement.excluded.content_hash,
            "summary": statement.excluded.summary,
            "key_points": statement.excluded.key_points,
            "important_details": statement.excluded.important_details,
            "model": statement.excluded.model,
            "updated_at": now,
        },
    )
    await session.execute(statement)
    await session.flush()
    row = await _read_summary(session, article.id, language)
    if row is None:
        raise ApiError(500, {"success": False, "message": "Failed to save AI summary"})
    return row


@articles_router.get("/{article_id}/ai-summary", summary="Get or generate an article AI summary")
async def get_ai_summary(article_id: str, request: Request, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Server error"}):
        language = _language_from(request.query_params.get("lang"))
        article, category_name = await _load_article(session, _parse_id(article_id), allow_unpublished=False)
        digest = article_content_hash(article.title, article.content)
        cached = await _read_summary(session, article.id, language)
        if cached is not None and cached.content_hash == digest:
            return _summary_payload(cached, cached=True)

        lock = _summary_locks.setdefault((article.id, language), asyncio.Lock())
        async with lock:
            cached = await _read_summary(session, article.id, language)
            if cached is not None and cached.content_hash == digest:
                return _summary_payload(cached, cached=True)
            if not ai_summary_rate_limiter.allowed(request):
                raise ApiError(
                    429,
                    {
                        "success": False,
                        "message": "Too many AI requests. Please try again in a few minutes.",
                    },
                )
            try:
                payload = await generate_summary(article, category_name, language)
            except AIUnavailableError as exc:
                raise ApiError(503, {"success": False, "message": str(exc)}) from None
            row = await _upsert_summary(session, article, language, digest, payload)
            # Commit while still holding the lock so waiters on the other
            # backend/worker see the fresh cached row.
            await session.commit()
            return _summary_payload(row, cached=False)


@articles_router.post("/{article_id}/ask", summary="Ask AI a question about an article")
async def ask_about_article(article_id: str, request: Request, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"success": False, "message": "Server error"}):
        article, category_name = await _load_article(session, _parse_id(article_id), allow_unpublished=False)
        question = str(body.get("question") or "").strip()
        if not question:
            raise ApiError(400, {"success": False, "message": "Question is required"})
        if len(question) > MAX_QUESTION_CHARS:
            raise ApiError(400, {"success": False, "message": "Question is too long"})
        language = _language_from(body.get("language") or request.query_params.get("lang"))
        history = normalize_history(body.get("history"))
        if not ai_ask_rate_limiter.allowed(request):
            raise ApiError(
                429,
                {
                    "success": False,
                    "message": "Too many AI questions. Please try again in a few minutes.",
                },
            )
        try:
            result = await answer_question(article, category_name, question, language, history)
        except AIUnavailableError as exc:
            raise ApiError(503, {"success": False, "message": str(exc)}) from None
        return {
            "success": True,
            "answer": result["answer"],
            "model": result["model"],
            "requestedLanguage": language,
        }


@router.get("", summary="List cached AI summaries (admin)")
async def list_ai_summaries(_admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Server error"}):
        rows = (
            await session.execute(
                select(ArticleAiSummary, Article.title, Article.slug)
                .join(Article, ArticleAiSummary.article_id == Article.id)
                .order_by(ArticleAiSummary.updated_at.desc())
            )
        ).all()
        summaries: list[dict[str, Any]] = []
        for row, title, slug in rows:
            item = _summary_payload(row, cached=True)
            item.pop("cached", None)
            item["articleTitle"] = title
            item["articleSlug"] = slug
            summaries.append(item)
        return {"success": True, "summaries": summaries}


@router.post("/{article_id}/regenerate", summary="Regenerate an article AI summary (admin)")
async def regenerate_ai_summary(
    article_id: str, request: Request, _admin: AdminUser, session: SessionDep
) -> Any:
    body = await read_json_body(request)
    async with api_guard({"success": False, "message": "Server error"}):
        article, category_name = await _load_article(session, _parse_id(article_id), allow_unpublished=True)
        language = _language_from(body.get("language") or request.query_params.get("lang"))
        digest = article_content_hash(article.title, article.content)
        try:
            payload = await generate_summary(article, category_name, language)
        except AIUnavailableError as exc:
            raise ApiError(503, {"success": False, "message": str(exc)}) from None
        row = await _upsert_summary(session, article, language, digest, payload)
        await session.commit()
        return _summary_payload(row, cached=False)


@router.delete("/{summary_id}", summary="Delete a cached AI summary (admin)")
async def delete_ai_summary(summary_id: str, _admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Server error"}):
        parsed = _parse_id(summary_id, "Invalid summary ID")
        row = await session.get(ArticleAiSummary, parsed)
        if row is None:
            raise ApiError(404, {"success": False, "message": "AI summary not found"})
        await session.delete(row)
        await session.flush()
        return {"success": True, "message": "AI summary deleted"}


__all__ = ["articles_router", "router"]
