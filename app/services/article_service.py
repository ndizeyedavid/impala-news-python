"""Article domain helpers shared by routers."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.jsutil import slugify
from app.models.content import Article, Comment


async def unique_article_slug(session: AsyncSession, title: str, *, exclude_id: int | None = None) -> str:
    slug = slugify(title)
    unique_slug = slug
    counter = 1
    while True:
        existing = await session.scalar(select(Article).where(Article.slug == unique_slug))
        if existing is None or (exclude_id is not None and existing.id == exclude_id):
            return unique_slug
        unique_slug = f"{slug}-{counter}"
        counter += 1


async def approved_comment_counts(session: AsyncSession, article_ids: list[int]) -> dict[int, int]:
    if not article_ids:
        return {}
    rows = await session.execute(
        select(Comment.article_id, func.count(Comment.id))
        .where(Comment.article_id.in_(article_ids), Comment.is_approved.is_(True))
        .group_by(Comment.article_id)
    )
    return {int(article_id): int(count) for article_id, count in rows.all()}


async def all_comment_counts(session: AsyncSession, article_ids: list[int]) -> dict[int, int]:
    if not article_ids:
        return {}
    rows = await session.execute(
        select(Comment.article_id, func.count(Comment.id))
        .where(Comment.article_id.in_(article_ids))
        .group_by(Comment.article_id)
    )
    return {int(article_id): int(count) for article_id, count in rows.all()}


__all__ = ["all_comment_counts", "approved_comment_counts", "unique_article_slug"]
