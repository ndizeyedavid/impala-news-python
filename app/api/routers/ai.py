"""AI article summaries + article Q&A (Groq) with DB caching and admin controls."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.deps import AdminUser, SessionDep
from app.core.errors import ApiError
from app.core.http import api_guard, read_json_body
from app.core.jsutil import js_parse_int, prisma_iso, utcnow
from app.core.rate_limit import (
    ai_ask_rate_limiter,
    ai_chat_rate_limiter,
    ai_summary_rate_limiter,
    ai_title_rate_limiter,
)
from app.models.content import AiConversation, AiMessage, Article, ArticleAiSummary, Category
from app.services.ai_service import (
    MAX_CHAT_ARTICLES,
    MAX_CHAT_MESSAGE_CHARS,
    MAX_CHAT_TITLE_CHARS,
    MAX_QUESTION_CHARS,
    AIRateLimitError,
    AIUnavailableError,
    answer_question,
    article_content_hash,
    default_model,
    extract_image_urls,
    extract_keywords,
    generate_chat_reply,
    generate_chat_title,
    generate_summary,
    html_to_text,
    make_excerpt,
    normalize_history,
    normalize_requested_language,
)
from app.services.ai_usage import get_ai_analytics

logger = logging.getLogger("impala.ai")

articles_router = APIRouter(prefix="/articles", tags=["AI"])
router = APIRouter(prefix="/ai-summaries", tags=["AI"])
chat_router = APIRouter(prefix="/ai", tags=["AI"])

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
        except AIRateLimitError as exc:
            raise ApiError(429, {"success": False, "message": str(exc)}) from None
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
        except AIRateLimitError as exc:
            raise ApiError(429, {"success": False, "message": str(exc)}) from None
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


# ---------------------------------------------------------------------------
# Full page AI chat: anonymous sessions, conversations, article sources.
# ---------------------------------------------------------------------------

_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{8,100}$")


def _session_id(request: Request) -> str:
    raw = (request.headers.get("x-impala-session") or "").strip()
    if not _SESSION_RE.fullmatch(raw):
        raise ApiError(400, {"success": False, "message": "Invalid session"})
    return raw


def _article_excerpt(article: Article) -> str:
    excerpt = (article.excerpt or "").strip()
    if excerpt:
        return " ".join(excerpt.split())[:300]
    return make_excerpt(html_to_text(article.content or ""), 180)


def _article_option(article: Article, category_name: str | None) -> dict[str, Any]:
    return {
        "id": article.id,
        "title": article.title,
        "slug": article.slug,
        "excerpt": _article_excerpt(article),
        "imageUrl": article.image_url,
        "category": category_name,
    }


def _source_item(article: Article, category_name: str | None, *, attached: bool) -> dict[str, Any]:
    excerpt = _article_excerpt(article)
    return {
        "id": article.id,
        "title": article.title,
        "slug": article.slug,
        "excerpt": excerpt,
        "content": html_to_text(article.content or ""),
        "imageUrl": article.image_url,
        "images": extract_image_urls(article.image_url, article.content or ""),
        "category": category_name,
        "attached": attached,
    }


def _reference_item(source: dict[str, Any]) -> dict[str, Any]:
    return {
        "articleId": source["id"],
        "title": source["title"],
        "slug": source["slug"],
        "imageUrl": source["imageUrl"],
        "excerpt": source["excerpt"],
    }


def _serialize_conversation(conv: AiConversation) -> dict[str, Any]:
    return {
        "id": conv.id,
        "title": conv.title,
        "createdAt": prisma_iso(conv.created_at),
        "updatedAt": prisma_iso(conv.updated_at or conv.created_at),
    }


def _serialize_message(msg: AiMessage) -> dict[str, Any]:
    return {
        "id": msg.id,
        "role": msg.role,
        "content": msg.content,
        "attachedArticles": list(msg.attached_articles or []),
        "references": list(msg.sources or []),
        "createdAt": prisma_iso(msg.created_at),
    }


def _clean_title_input(value: Any) -> str:
    return " ".join(str(value or "").split()).strip()


def _title_from_message(message: str) -> str:
    return _clean_title_input(message)[:MAX_CHAT_TITLE_CHARS].strip() or "Ikiganiro gishya"


def _start_title_task(request: Request, question: str) -> asyncio.Task[str] | None:
    """Kick off an AI title in the background; None means fall back to the prompt."""
    if not _clean_title_input(question):
        return None
    if not ai_title_rate_limiter.allowed(request):
        return None
    return asyncio.create_task(generate_chat_title(question))


async def _collect_title(task: asyncio.Task[str] | None, wait_seconds: float = 4.0) -> str | None:
    if task is None:
        return None
    try:
        return await asyncio.wait_for(task, timeout=wait_seconds)
    except (TimeoutError, AIUnavailableError):
        return None
    except asyncio.CancelledError:
        task.cancel()
        raise
    except Exception:  # noqa: BLE001 - title generation is best-effort
        return None


def _normalize_handoff_messages(raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, str]] = []
    for item in raw[:40]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        if role not in ("user", "assistant"):
            continue
        content = str(item.get("content") or "").strip()[:6000]
        if content:
            out.append({"role": role, "content": content})
    return out


async def _owned_conversation(session: Any, conversation_id: int, session_id: str) -> AiConversation:
    conv = await session.scalar(
        select(AiConversation).where(
            AiConversation.id == conversation_id,
            AiConversation.session_id == session_id,
        )
    )
    if conv is None:
        raise ApiError(404, {"success": False, "message": "Conversation not found"})
    return conv


async def _load_chat_articles(session: Any, article_ids: list[int]) -> list[tuple[Article, str | None]]:
    rows = (
        await session.execute(
            select(Article, Category.name)
            .join(Category, Article.category_id == Category.id)
            .where(Article.id.in_(article_ids), Article.status == "published")
        )
    ).all()
    by_id = {article.id: (article, category_name) for article, category_name in rows}
    if len(by_id) != len(article_ids):
        raise ApiError(400, {"success": False, "message": "Article not found"})
    return [by_id[article_id] for article_id in article_ids]


async def _retrieve_chat_articles(
    session: Any,
    question: str,
    exclude_ids: list[int],
    limit: int,
    *,
    fallback_latest: bool,
) -> list[tuple[Article, str | None]]:
    query = (
        select(Article, Category.name)
        .join(Category, Article.category_id == Category.id)
        .where(Article.status == "published")
    )
    if exclude_ids:
        query = query.where(Article.id.notin_(exclude_ids))

    rows: list[Any] = []
    keywords = extract_keywords(question)
    if keywords:
        conditions = []
        for word in keywords:
            like = f"%{word}%"
            conditions.extend(
                [
                    Article.title.ilike(like),
                    Article.content.ilike(like),
                    Article.excerpt.ilike(like),
                ]
            )
        rows = list(
            (
                await session.execute(
                    query.where(or_(*conditions)).order_by(Article.published_at.desc()).limit(limit)
                )
            ).all()
        )
    if not rows and fallback_latest:
        rows = list((await session.execute(query.order_by(Article.published_at.desc()).limit(limit))).all())
    return rows


@chat_router.get("/analytics", summary="AI usage and observability analytics (admin)")
async def ai_analytics(request: Request, _admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Server error"}):
        verbose = str(request.query_params.get("verbose") or "").strip().lower() in (
            "1",
            "true",
            "yes",
        )
        return await get_ai_analytics(
            session,
            range_key=request.query_params.get("range") or "7d",
            verbose=verbose,
        )


@chat_router.get("/articles", summary="Search published articles for attachment")
async def search_ai_articles(request: Request, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Server error"}):
        params = request.query_params
        q = str(params.get("q") or "").strip()
        limit_parsed = js_parse_int(params.get("limit", "10"))
        take = min(max(limit_parsed if limit_parsed is not None else 10, 1), 20)
        query = (
            select(Article, Category.name)
            .join(Category, Article.category_id == Category.id)
            .where(Article.status == "published")
        )
        if q:
            like = f"%{q}%"
            query = query.where(
                or_(
                    Article.title.ilike(like),
                    Article.content.ilike(like),
                    Article.excerpt.ilike(like),
                )
            )
        rows = list((await session.execute(query.order_by(Article.published_at.desc()).limit(take))).all())
        return {
            "success": True,
            "articles": [_article_option(article, category_name) for article, category_name in rows],
        }


@chat_router.get("/conversations", summary="List AI conversations for this browser session")
async def list_ai_conversations(request: Request, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Server error"}):
        sid = _session_id(request)
        rows = list(
            (
                await session.scalars(
                    select(AiConversation)
                    .where(AiConversation.session_id == sid)
                    .order_by(AiConversation.updated_at.desc())
                    .limit(100)
                )
            ).all()
        )
        return {"success": True, "conversations": [_serialize_conversation(row) for row in rows]}


@chat_router.post("/conversations", status_code=201, summary="Create an AI conversation")
async def create_ai_conversation(request: Request, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"success": False, "message": "Server error"}):
        sid = _session_id(request)
        raw_messages = body.get("messages")
        handoff = _normalize_handoff_messages(raw_messages) if raw_messages is not None else []
        title = _clean_title_input(body.get("title"))[:MAX_CHAT_TITLE_CHARS].strip()
        if not title:
            first_user = next((item["content"] for item in handoff if item["role"] == "user"), "")
            if first_user:
                title = (await _collect_title(_start_title_task(request, first_user))) or _title_from_message(
                    first_user
                )
            else:
                title = "Ikiganiro gishya"
        now = utcnow()
        conv = AiConversation(session_id=sid, title=title, created_at=now, updated_at=now)
        session.add(conv)
        await session.flush()
        created: list[AiMessage] = []
        for item in handoff:
            msg = AiMessage(
                conversation_id=conv.id,
                role=item["role"],
                content=item["content"],
                attached_articles=[],
                sources=[],
                created_at=utcnow(),
            )
            session.add(msg)
            created.append(msg)
        await session.flush()
        await session.commit()
        return {
            "success": True,
            "conversation": _serialize_conversation(conv),
            "messages": [_serialize_message(msg) for msg in created],
        }


@chat_router.get("/conversations/{conversation_id}", summary="Get an AI conversation with messages")
async def get_ai_conversation(conversation_id: str, request: Request, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Server error"}):
        sid = _session_id(request)
        cid = _parse_id(conversation_id, "Invalid conversation ID")
        conv = await _owned_conversation(session, cid, sid)
        messages = list(
            (
                await session.scalars(
                    select(AiMessage).where(AiMessage.conversation_id == conv.id).order_by(AiMessage.id.asc())
                )
            ).all()
        )
        return {
            "success": True,
            "conversation": _serialize_conversation(conv),
            "messages": [_serialize_message(msg) for msg in messages],
        }


@chat_router.patch("/conversations/{conversation_id}", summary="Rename an AI conversation")
async def rename_ai_conversation(conversation_id: str, request: Request, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"success": False, "message": "Server error"}):
        sid = _session_id(request)
        cid = _parse_id(conversation_id, "Invalid conversation ID")
        conv = await _owned_conversation(session, cid, sid)
        title = _clean_title_input(body.get("title"))
        if not title:
            raise ApiError(400, {"success": False, "message": "Title is required"})
        if len(title) > MAX_CHAT_TITLE_CHARS:
            raise ApiError(400, {"success": False, "message": "Title is too long"})
        conv.title = title
        session.add(conv)
        await session.flush()
        await session.commit()
        return {"success": True, "conversation": _serialize_conversation(conv)}


@chat_router.delete("/conversations/{conversation_id}", summary="Delete an AI conversation")
async def delete_ai_conversation(conversation_id: str, request: Request, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Server error"}):
        sid = _session_id(request)
        cid = _parse_id(conversation_id, "Invalid conversation ID")
        conv = await _owned_conversation(session, cid, sid)
        await session.delete(conv)
        await session.flush()
        await session.commit()
        return {"success": True, "message": "Conversation deleted"}


@chat_router.post("/chat", summary="Send a full page AI chat message with article sources")
async def chat_with_ai(request: Request, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"success": False, "message": "Server error"}):
        sid = _session_id(request)
        message = str(body.get("message") or "").strip()
        if not message:
            raise ApiError(400, {"success": False, "message": "Message is required"})
        if len(message) > MAX_CHAT_MESSAGE_CHARS:
            raise ApiError(400, {"success": False, "message": "Message is too long"})
        language = _language_from(body.get("language") or request.query_params.get("lang"))

        raw_ids = body.get("articleIds")
        if raw_ids is None:
            raw_ids = body.get("article_ids")
        article_ids: list[int] = []
        if isinstance(raw_ids, list):
            for item in raw_ids:
                if isinstance(item, bool):
                    continue
                parsed = js_parse_int(item)
                if parsed is not None and parsed not in article_ids:
                    article_ids.append(parsed)
        if len(article_ids) > MAX_CHAT_ARTICLES:
            raise ApiError(400, {"success": False, "message": "You can attach up to 3 articles"})

        conv_raw = body.get("conversationId")
        if conv_raw is None:
            conv_raw = body.get("conversation_id")
        existing_conv: AiConversation | None = None
        if conv_raw is not None and str(conv_raw).strip() != "":
            cid = _parse_id(str(conv_raw), "Invalid conversation ID")
            existing_conv = await _owned_conversation(session, cid, sid)

        attached_rows = await _load_chat_articles(session, article_ids) if article_ids else []
        exclude_ids = [article.id for article, _ in attached_rows]
        supporting_rows = await _retrieve_chat_articles(
            session,
            message,
            exclude_ids,
            2 if attached_rows else 4,
            fallback_latest=not attached_rows,
        )
        supporting_rows = supporting_rows[: max(0, 5 - len(attached_rows))]

        sources = [
            *[
                _source_item(article, category_name, attached=True)
                for article, category_name in attached_rows
            ],
            *[
                _source_item(article, category_name, attached=False)
                for article, category_name in supporting_rows
            ],
        ]

        history: list[dict[str, str]] = []
        if existing_conv is not None:
            prior = list(
                (
                    await session.scalars(
                        select(AiMessage)
                        .where(AiMessage.conversation_id == existing_conv.id)
                        .order_by(AiMessage.id.desc())
                        .limit(12)
                    )
                ).all()
            )
            prior.reverse()
            history = [
                {"role": msg.role, "content": msg.content[:2000]}
                for msg in prior
                if msg.role in ("user", "assistant")
            ][-12:]

        if not ai_chat_rate_limiter.allowed(request):
            raise ApiError(
                429,
                {
                    "success": False,
                    "message": "Too many AI questions. Please try again in a few minutes.",
                },
            )
        title_task = _start_title_task(request, message) if existing_conv is None else None
        try:
            result = await generate_chat_reply(sources, message, language, history)
        except (AIRateLimitError, AIUnavailableError) as exc:
            if title_task is not None:
                title_task.cancel()
                try:
                    await title_task
                except asyncio.CancelledError:
                    pass
                except Exception:  # noqa: BLE001 - discard the best-effort title task
                    pass
            status = 429 if isinstance(exc, AIRateLimitError) else 503
            raise ApiError(status, {"success": False, "message": str(exc)}) from None

        source_by_id = {source["id"]: source for source in sources}
        references = [
            _reference_item(source_by_id[used_id])
            for used_id in result["used_article_ids"]
            if used_id in source_by_id
        ]
        attached_snapshot = [_reference_item(source) for source in sources if source["attached"]]

        now = utcnow()
        if existing_conv is None:
            generated_title = await _collect_title(title_task)
            conv = AiConversation(
                session_id=sid,
                title=generated_title or _title_from_message(message),
                created_at=now,
                updated_at=now,
            )
            session.add(conv)
            await session.flush()
        else:
            conv = await _owned_conversation(session, existing_conv.id, sid)
            if not conv.title or conv.title == "Ikiganiro gishya":
                conv.title = _title_from_message(message)
            conv.updated_at = now

        user_msg = AiMessage(
            conversation_id=conv.id,
            role="user",
            content=message,
            attached_articles=attached_snapshot,
            sources=[],
            created_at=now,
        )
        session.add(user_msg)
        await session.flush()
        assistant_msg = AiMessage(
            conversation_id=conv.id,
            role="assistant",
            content=result["answer"],
            attached_articles=[],
            sources=references,
            created_at=utcnow(),
        )
        session.add(assistant_msg)
        await session.flush()
        await session.commit()
        return {
            "success": True,
            "conversation": _serialize_conversation(conv),
            "userMessage": _serialize_message(user_msg),
            "assistantMessage": _serialize_message(assistant_msg),
            "language": result["output_language"],
            "model": result["model"],
        }


__all__ = ["articles_router", "chat_router", "router"]
