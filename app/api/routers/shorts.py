"""Public read-only shorts feed for backup parity with the Express API.

Short videos are generated and managed by the Express backend. This router
only reads published rows for the public site when traffic fails over to the
FastAPI backup.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import SessionDep

logger = logging.getLogger("impala.shorts")
router = APIRouter(tags=["Shorts"])


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _row_map(row: Any) -> Mapping[str, Any]:
    mapping = getattr(row, "_mapping", None)
    return mapping if mapping is not None else row


def serialize_public_short(row: Any) -> dict[str, Any]:
    data = _row_map(row)
    return {
        "id": data.get("id"),
        "articleId": data.get("article_id"),
        "videoUrl": data.get("video_url"),
        "thumbnailUrl": data.get("thumbnail_url"),
        "duration": data.get("duration"),
        "publishedAt": _iso(data.get("published_at")),
        "article": {
            "id": data.get("article_id"),
            "title": data.get("article_title") or "",
            "slug": data.get("article_slug") or "",
            "excerpt": data.get("article_excerpt"),
            "imageUrl": data.get("article_image_url"),
            "category": data.get("category_name"),
        },
    }


async def get_published_short_video(
    session: AsyncSession, article_id: int
) -> dict[str, Any] | None:
    """Return the published short for an article, or None when unavailable."""
    try:
        async with session.begin_nested():
            row = (
                await session.execute(
                    text(
                        "SELECT * FROM article_short_videos "
                        "WHERE article_id = :article_id "
                        "AND is_published = TRUE AND status = 'ready' "
                        "AND video_url IS NOT NULL LIMIT 1"
                    ),
                    {"article_id": article_id},
                )
            ).first()
    except Exception:  # table may not exist until the Express app creates it
        logger.debug("Published short lookup skipped", exc_info=True)
        return None
    return serialize_public_short(row) if row is not None else None


@router.get("/shorts", summary="Published shorts feed")
async def list_shorts(request: Request, session: SessionDep) -> Any:
    try:
        raw_limit = int(request.query_params.get("limit", "50") or 50)
    except (TypeError, ValueError):
        raw_limit = 50
    safe_limit = max(1, min(100, raw_limit))
    try:
        async with session.begin_nested():
            rows = (
                await session.execute(
                    text(
                        "SELECT s.*, a.title AS article_title, "
                        "a.slug AS article_slug, a.excerpt AS article_excerpt, "
                        "a.image_url AS article_image_url, "
                        "c.name AS category_name "
                        "FROM article_short_videos s "
                        "JOIN articles a ON a.id = s.article_id "
                        "LEFT JOIN categories c ON c.id = a.category_id "
                        "WHERE s.is_published = TRUE AND s.status = 'ready' "
                        "AND s.video_url IS NOT NULL AND a.status = 'published' "
                        "ORDER BY s.published_at DESC NULLS LAST, s.updated_at DESC "
                        "LIMIT :limit"
                    ),
                    {"limit": safe_limit},
                )
            ).all()
    except Exception:
        logger.warning("Shorts feed unavailable", exc_info=True)
        return {"success": True, "shorts": []}
    return {"success": True, "shorts": [serialize_public_short(row) for row in rows]}
