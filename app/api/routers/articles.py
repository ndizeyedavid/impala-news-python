"""Public + admin article routes (excluding nested comments and audio)."""

from __future__ import annotations

import logging
import traceback
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routers.shorts import get_published_short_video
from app.core.config import settings
from app.core.deps import AdminUser, SessionDep, is_admin, optional_user
from app.core.errors import ApiError
from app.core.http import api_guard, read_json_body
from app.core.jsutil import js_parse_int, js_truthy, utcnow
from app.core.sql import rowcount
from app.models.content import Article, Category, Comment
from app.schemas.serializers import (
    serialize_article,
)
from app.services.article_service import all_comment_counts, unique_article_slug

logger = logging.getLogger("impala.articles")
router = APIRouter(prefix="/articles", tags=["Articles"])

_UNSET: Any = object()


def _parse_int_param(value: str | None, default: int) -> int:
    parsed = js_parse_int(value) if value is not None else None
    return default if parsed is None else parsed


async def _article_with_category(session: AsyncSession, article_id: int):
    row = (
        await session.execute(
            select(Article, Category)
            .join(Category, Article.category_id == Category.id)
            .where(Article.id == article_id)
        )
    ).first()
    return row


@router.get("", summary="List articles")
async def list_articles(
    request: Request, user: Annotated[dict | None, Depends(optional_user)], session: SessionDep
) -> Any:
    async with api_guard({"message": "Server error"}):
        params = request.query_params
        category_slug = params.get("category")
        status_param = params.get("status", "published")
        is_breaking_present = "isBreaking" in params
        is_breaking_raw = params.get("isBreaking", "")
        q = params.get("q")
        limit_raw = params.get("limit")
        offset_raw = params.get("offset")

        parsed_limit = js_parse_int(limit_raw) if limit_raw is not None else None
        take = min(max(parsed_limit if parsed_limit is not None else 20, 1), 1000)
        parsed_offset = js_parse_int(offset_raw) if offset_raw is not None else None
        skip = max(parsed_offset if parsed_offset is not None else 0, 0)

        admin = is_admin(user)
        # Privacy fix: anonymous callers can only ever read published articles.
        effective_status = status_param if admin else "published"

        conditions = []
        if category_slug:
            conditions.append(Category.slug == category_slug)
        if js_truthy(effective_status) and effective_status != "all":
            conditions.append(Article.status == effective_status)
        if is_breaking_present:
            conditions.append(Article.is_breaking.is_(is_breaking_raw == "true"))
        if isinstance(q, str):
            search = q.strip()
            if search:
                conditions.append(Article.title.ilike(f"%{search}%"))

        base = select(Article, Category).join(Category, Article.category_id == Category.id)
        count_query = select(func.count(Article.id)).join(Category, Article.category_id == Category.id)
        for condition in conditions:
            base = base.where(condition)
            count_query = count_query.where(condition)

        total = int((await session.scalar(count_query)) or 0)
        rows = (
            await session.execute(base.order_by(Article.published_at.desc()).offset(skip).limit(take))
        ).all()
        counts = await all_comment_counts(session, [article.id for article, _ in rows])
        articles = [
            serialize_article(
                article,
                category=category,
                comments_count=counts.get(article.id, 0),
            )
            for article, category in rows
        ]
        return {"articles": articles, "total": total, "limit": take, "offset": skip}


@router.get("/breaking/all", summary="Breaking news (top 5)")
async def breaking_articles(session: SessionDep) -> Any:
    async with api_guard({"message": "Server error"}):
        rows = (
            await session.execute(
                select(Article, Category)
                .join(Category, Article.category_id == Category.id)
                .where(Article.is_breaking.is_(True), Article.status == "published")
                .order_by(Article.published_at.desc())
                .limit(5)
            )
        ).all()
        return {"articles": [serialize_article(article, category=cat) for article, cat in rows]}


@router.get("/latest", summary="Latest published articles")
async def latest_articles(request: Request, session: SessionDep) -> Any:
    async with api_guard({"success": False, "error": "Failed to fetch latest articles"}):
        params = request.query_params
        limit_raw = params.get("limit", "10")
        offset_raw = params.get("offset", "0")
        take = js_parse_int(limit_raw)
        skip = js_parse_int(offset_raw)
        if take is None or skip is None:
            raise ValueError("Invalid pagination")
        query = (
            select(Article, Category)
            .join(Category, Article.category_id == Category.id)
            .where(Article.status == "published")
            .order_by(Article.published_at.desc())
        )
        if take >= 0:
            rows = (await session.execute(query.offset(skip).limit(take))).all()
        else:
            rows = list((await session.execute(query.offset(skip).limit(abs(take)))).all())
            rows.reverse()
        return {"success": True, "data": [serialize_article(article, category=cat) for article, cat in rows]}


@router.get("/featured", summary="Featured published articles")
async def featured_articles(request: Request, session: SessionDep) -> Any:
    async with api_guard({"success": False, "error": "Failed to fetch featured articles"}):
        params = request.query_params
        take = js_parse_int(params.get("limit", "6"))
        if take is None:
            raise ValueError("Invalid limit")
        query = (
            select(Article, Category)
            .join(Category, Article.category_id == Category.id)
            .where(Article.status == "published", Article.is_featured.is_(True))
            .order_by(Article.published_at.desc())
        )
        if take >= 0:
            rows = (await session.execute(query.limit(take))).all()
        else:
            rows = list((await session.execute(query.limit(abs(take)))).all())
            rows.reverse()
        return {"success": True, "data": [serialize_article(article, category=cat) for article, cat in rows]}


@router.get("/slug/{slug}", summary="Get article by slug")
async def article_by_slug(
    slug: str, user: Annotated[dict | None, Depends(optional_user)], session: SessionDep
) -> Any:
    async with api_guard({"message": "Server error"}):
        row = (
            await session.execute(
                select(Article, Category)
                .join(Category, Article.category_id == Category.id)
                .where(Article.slug == str(slug))
            )
        ).first()
        if row is None:
            raise ApiError(404, {"message": "Article not found"})
        article, category = row
        if str(article.status) != "published" and not is_admin(user):
            raise ApiError(404, {"message": "Article not found"})
        count = await session.scalar(
            select(func.count())
            .select_from(Comment)
            .where(Comment.article_id == article.id, Comment.is_approved.is_(True))
        )
        payload = serialize_article(article, category=category, comments_count=int(count or 0))
        payload["shortVideo"] = await get_published_short_video(session, article.id)
        return {"article": payload}


@router.get("/search", summary="Search published articles")
async def search_articles(request: Request, session: SessionDep) -> Any:
    async with api_guard({"success": False, "error": "Search failed"}):
        params = request.query_params
        q = params.get("q")
        if not q:
            raise ApiError(400, {"success": False, "error": "Query required"})
        take = js_parse_int(params.get("limit", "20"))
        if take is None:
            raise ValueError("Invalid limit")
        pattern = f"%{q}%"
        query = (
            select(Article, Category)
            .join(Category, Article.category_id == Category.id)
            .where(
                Article.status == "published",
                or_(
                    Article.title.like(pattern),
                    Article.content.like(pattern),
                    Article.excerpt.like(pattern),
                ),
            )
            .order_by(Article.published_at.desc())
        )
        if take >= 0:
            rows = (await session.execute(query.limit(take))).all()
        else:
            rows = list((await session.execute(query.limit(abs(take)))).all())
            rows.reverse()
        data = []
        for article, category in rows:
            item = serialize_article(article)
            # Intended handler selected only {name, nameRw, slug} for category.
            item["category"] = {"name": category.name, "nameRw": category.name_rw, "slug": category.slug}
            data.append(item)
        return {"success": True, "data": data, "query": q}


@router.get("/{article_id}", summary="Get article by id (increments views)")
async def get_article(
    article_id: str, user: Annotated[dict | None, Depends(optional_user)], session: SessionDep
) -> Any:
    async with api_guard({"message": "Server error"}):
        parsed_id = js_parse_int(article_id)
        if parsed_id is None:
            raise ApiError(400, {"message": "Invalid article ID"})
        row = await _article_with_category(session, parsed_id)
        if row is None:
            raise ApiError(404, {"message": "Article not found"})
        article, category = row
        if str(article.status) != "published" and not is_admin(user):
            raise ApiError(404, {"message": "Article not found"})

        comments = list(
            (
                await session.scalars(
                    select(Comment)
                    .where(Comment.article_id == article.id, Comment.is_approved.is_(True))
                    .order_by(Comment.created_at.desc())
                )
            ).all()
        )
        response_article = serialize_article(
            article,
            category=category,
            comments=comments,
            comments_count=len(comments),
        )
        await session.execute(
            update(Article)
            .where(Article.id == article.id)
            .values(views=Article.views + 1, updated_at=utcnow())
        )
        response_article["shortVideo"] = await get_published_short_video(session, article.id)
        return {"article": response_article}


@router.post("", status_code=201, summary="Create article (admin)")
async def create_article(request: Request, _admin: AdminUser, session: SessionDep) -> Any:
    body = await read_json_body(request)
    try:
        title = body.get("title")
        content = body.get("content")
        excerpt = body.get("excerpt", _UNSET)
        final_image_url = body.get("imageUrl") if "imageUrl" in body else body.get("image_url", _UNSET)
        category_id_raw = body.get("categoryId")
        author_name = body.get("authorName", _UNSET)
        if author_name is not _UNSET and author_name is not None and str(author_name).strip() != "":
            final_author_name = author_name
        else:
            final_author_name = body.get("author_name")
        youtube_url = body.get("youtubeUrl")
        is_breaking = body.get("isBreaking")
        is_featured = body.get("isFeatured")
        status = body.get("status")

        if (
            not js_truthy(title)
            or not js_truthy(content)
            or not js_truthy(category_id_raw)
            or not js_truthy(final_author_name)
        ):
            raise ApiError(400, {"message": "Title, content, categoryId, and authorName are required"})

        if not isinstance(title, str):
            raise TypeError("title.toLowerCase is not a function")
        unique_slug = await unique_article_slug(session, title)
        parsed_category_id = js_parse_int(category_id_raw)
        if parsed_category_id is None:
            raise ValueError("Invalid categoryId")
        final_status = status if js_truthy(status) else "draft"
        now = utcnow()
        article = Article(
            title=title,
            slug=unique_slug,
            content=content,
            excerpt=None if excerpt is _UNSET else excerpt,
            image_url=None if final_image_url is _UNSET else final_image_url,
            youtube_url=youtube_url if js_truthy(youtube_url) else None,
            author_name=final_author_name,
            category_id=parsed_category_id,
            is_breaking=bool(js_truthy(is_breaking)),
            is_featured=bool(js_truthy(is_featured)),
            status=final_status,
            published_at=now if final_status == "published" else None,
            created_at=now,
            updated_at=now,
        )
        session.add(article)
        await session.flush()
        return {"id": article.id, "slug": unique_slug}
    except ApiError:
        raise
    except Exception as exc:
        logger.exception("Create article error")
        payload: dict[str, Any] = {"message": "Server error", "error": str(exc)}
        if settings.is_development:
            payload["details"] = traceback.format_exc()
        raise ApiError(500, payload) from exc


@router.put("/{article_id}", summary="Update article (admin)")
async def update_article(article_id: str, request: Request, _admin: AdminUser, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"message": "Server error"}):
        parsed_id = js_parse_int(article_id)
        if parsed_id is None:
            raise ValueError("Invalid article id")
        values: dict[str, Any] = {}
        title = body.get("title")
        if js_truthy(title):
            if not isinstance(title, str):
                raise TypeError("title.toLowerCase is not a function")
            values["title"] = title
            values["slug"] = await unique_article_slug(session, title, exclude_id=parsed_id)
        if js_truthy(body.get("content")):
            values["content"] = body.get("content")
        if "excerpt" in body:
            values["excerpt"] = body["excerpt"]
        final_image_url = body.get("imageUrl") if "imageUrl" in body else body.get("image_url", _UNSET)
        if final_image_url is not _UNSET:
            values["image_url"] = final_image_url
        if "youtubeUrl" in body:
            values["youtube_url"] = body["youtubeUrl"]
        if js_truthy(body.get("categoryId")):
            parsed_cat = js_parse_int(body.get("categoryId"))
            if parsed_cat is None:
                raise ValueError("Invalid categoryId")
            values["category_id"] = parsed_cat
        if "authorName" in body:
            values["author_name"] = body["authorName"]
        elif "author_name" in body:
            values["author_name"] = body["author_name"]
        if "isBreaking" in body:
            if not isinstance(body["isBreaking"], bool):
                raise TypeError("isBreaking must be boolean")
            values["is_breaking"] = body["isBreaking"]
        if "isFeatured" in body:
            if not isinstance(body["isFeatured"], bool):
                raise TypeError("isFeatured must be boolean")
            values["is_featured"] = body["isFeatured"]
        status = body.get("status")
        if js_truthy(status):
            values["status"] = status
            if status == "published":
                values["published_at"] = utcnow()
        values["updated_at"] = utcnow()

        result = await session.execute(
            update(Article).where(Article.id == parsed_id).values(**values).returning(Article)
        )
        updated = result.scalar_one_or_none()
        if updated is None:
            raise ValueError("Record to update not found")
        row = await _article_with_category(session, parsed_id)
        category = row[1] if row is not None else None
        return {"article": serialize_article(updated, category=category)}


@router.delete("/{article_id}", summary="Delete article (admin)")
async def delete_article(article_id: str, _admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"message": "Server error"}):
        parsed_id = js_parse_int(article_id)
        if parsed_id is None:
            raise ValueError("Invalid article id")
        result = await session.execute(delete(Article).where(Article.id == parsed_id))
        if rowcount(result) == 0:
            raise ValueError("Record to delete not found")
        return {"message": "Article deleted successfully"}


@router.patch("/{article_id}/breaking", summary="Toggle breaking flag (admin)")
async def update_breaking(article_id: str, request: Request, _admin: AdminUser, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"message": "Server error"}):
        parsed_id = js_parse_int(article_id)
        if parsed_id is None:
            raise ApiError(400, {"message": "Invalid article ID"})
        is_breaking = body.get("is_breaking")
        if not isinstance(is_breaking, bool):
            raise ApiError(400, {"message": "is_breaking must be a boolean"})
        result = await session.execute(
            update(Article)
            .where(Article.id == parsed_id)
            .values(is_breaking=is_breaking, updated_at=utcnow())
            .returning(Article.id, Article.is_breaking)
        )
        row = result.first()
        if row is None:
            raise ValueError("Record to update not found")
        return {"message": "Breaking flag updated", "article": {"id": row[0], "isBreaking": row[1]}}


@router.post("/{article_id}/listen", summary="Track a listen")
async def track_listen(article_id: str, session: SessionDep) -> Any:
    async with api_guard({"success": False, "error": "Failed to track listen"}):
        parsed_id = js_parse_int(article_id)
        if parsed_id is None:
            raise ApiError(400, {"message": "Invalid article ID"})
        result = await session.execute(
            update(Article)
            .where(Article.id == parsed_id)
            .values(listen_count=Article.listen_count + 1, updated_at=utcnow())
            .returning(Article.listen_count, Article.audio_url)
        )
        row = result.first()
        if row is None:
            raise ValueError("Article not found")
        return {"success": True, "listenCount": row[0], "hasAudio": bool(row[1])}


@router.post("/{article_id}/view", summary="Track a view")
async def track_view(article_id: str, session: SessionDep) -> Any:
    async with api_guard({"success": False, "error": "Failed to update views"}):
        parsed_id = js_parse_int(article_id)
        if parsed_id is None:
            raise ValueError("Invalid article id")
        result = await session.execute(
            update(Article)
            .where(Article.id == parsed_id)
            .values(views=Article.views + 1, updated_at=utcnow())
            .returning(Article.views)
        )
        row = result.first()
        if row is None:
            raise ValueError("Article not found")
        try:
            async with session.begin_nested():
                await session.execute(
                    text(
                        "INSERT INTO article_view_daily (article_id, day, views) "
                        "VALUES (:id, (now() AT TIME ZONE 'utc')::date, 1) "
                        "ON CONFLICT (article_id, day) "
                        "DO UPDATE SET views = article_view_daily.views + 1"
                    ),
                    {"id": parsed_id},
                )
        except Exception:
            pass
        return {"success": True, "views": row[0]}


__all__ = ["router"]
