"""Admin comment moderation routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import delete, func, or_, select, update

from app.core.deps import AdminUser, SessionDep
from app.core.errors import ApiError
from app.core.http import api_guard, read_json_body
from app.core.jsutil import js_parse_int, utcnow
from app.core.sql import rowcount
from app.models.content import Article, Comment
from app.schemas.serializers import serialize_comment_admin

router = APIRouter(prefix="/comments", tags=["Admin Comments"])


def _int_param(value: str | None, fallback: int) -> int:
    parsed = js_parse_int(value) if value is not None else None
    return fallback if parsed is None else parsed


@router.get("", summary="List comments (admin)")
async def admin_list_comments(request: Request, _admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"message": "Server error"}):
        params = request.query_params
        status = params.get("status", "all")
        sort = params.get("sort", "date_desc")
        q = params.get("q")
        take = min(max(_int_param(params.get("limit"), 50), 1), 200)
        skip = max(_int_param(params.get("offset"), 0), 0)

        conditions = []
        if status == "approved":
            conditions.append(Comment.is_approved.is_(True))
        elif status == "pending":
            conditions.append(Comment.is_approved.is_(False))
        article_id_raw = params.get("articleId")
        if article_id_raw:
            parsed_article_id = js_parse_int(article_id_raw)
            if parsed_article_id is not None:
                conditions.append(Comment.article_id == parsed_article_id)
        if q and q.strip():
            pattern = f"%{q.strip()}%"
            conditions.append(
                or_(
                    Comment.author_name.ilike(pattern),
                    Comment.author_email.ilike(pattern),
                    Comment.content.ilike(pattern),
                    Article.title.ilike(pattern),
                )
            )

        order_map = {
            "date_asc": Comment.created_at.asc(),
            "user_asc": Comment.author_name.asc(),
            "user_desc": Comment.author_name.desc(),
            "status_asc": Comment.is_approved.asc(),
            "status_desc": Comment.is_approved.desc(),
        }
        order_by = order_map.get(sort, Comment.created_at.desc())

        base = select(Comment, Article).join(Article, Comment.article_id == Article.id)
        count_query = select(func.count(Comment.id)).join(Article, Comment.article_id == Article.id)
        for condition in conditions:
            base = base.where(condition)
            count_query = count_query.where(condition)

        total = int((await session.scalar(count_query)) or 0)
        rows = (await session.execute(base.order_by(order_by).offset(skip).limit(take))).all()
        return {
            "comments": [serialize_comment_admin(comment, article) for comment, article in rows],
            "total": total,
            "limit": take,
            "offset": skip,
        }


@router.patch("/{comment_id}", summary="Approve/unapprove a comment (admin)")
async def patch_comment(comment_id: str, request: Request, _admin: AdminUser, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"message": "Server error"}):
        parsed_id = js_parse_int(comment_id)
        if parsed_id is None:
            raise ApiError(400, {"message": "Invalid comment ID"})
        is_approved = body.get("isApproved")
        if not isinstance(is_approved, bool):
            raise ApiError(400, {"message": "isApproved must be boolean"})
        result = await session.execute(
            update(Comment)
            .where(Comment.id == parsed_id)
            .values(is_approved=is_approved, updated_at=utcnow())
            .returning(Comment)
        )
        comment = result.scalar_one_or_none()
        if comment is None:
            raise ValueError("Comment not found")
        article = await session.get(Article, comment.article_id)
        return {"comment": serialize_comment_admin(comment, article)}


@router.delete("/{comment_id}", summary="Delete a comment (admin)")
async def delete_comment(comment_id: str, _admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"message": "Server error"}):
        parsed_id = js_parse_int(comment_id)
        if parsed_id is None:
            raise ApiError(400, {"message": "Invalid comment ID"})
        result = await session.execute(delete(Comment).where(Comment.id == parsed_id))
        if rowcount(result) == 0:
            raise ValueError("Comment not found")
        return {"message": "Comment deleted"}


__all__ = ["router"]
