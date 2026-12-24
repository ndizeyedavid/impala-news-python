"""Public comments nested under an article."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select

from app.core.deps import SessionDep, is_admin, optional_user
from app.core.errors import ApiError
from app.core.http import api_guard, read_json_body
from app.core.jsutil import js_parse_int, utcnow
from app.models.content import Article, Comment
from app.schemas.serializers import serialize_comment_created, serialize_comment_nested
from app.services.text import (
    is_valid_contact,
    sanitize_plain_text,
)

router = APIRouter(prefix="/articles", tags=["Article Comments"])


def _coalesce(body: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in body and body[key] is not None:
            return body[key]
    return ""


@router.get("/{article_id}/comments", summary="Approved comments for an article")
async def list_article_comments(
    article_id: str,
    user: Annotated[dict | None, Depends(optional_user)],
    session: SessionDep,
) -> Any:
    async with api_guard({"message": "Server error"}):
        parsed_id = js_parse_int(article_id)
        if parsed_id is None:
            raise ApiError(400, {"message": "Invalid article ID"})
        article = await session.get(Article, parsed_id)
        if article is None or (str(article.status) != "published" and not is_admin(user)):
            raise ApiError(404, {"message": "Article not found"})
        comments = list(
            (
                await session.scalars(
                    select(Comment)
                    .where(Comment.article_id == parsed_id, Comment.is_approved.is_(True))
                    .order_by(Comment.created_at.desc())
                )
            ).all()
        )
        return {"comments": [serialize_comment_nested(c) for c in comments]}


@router.post("/{article_id}/comments", status_code=201, summary="Submit a comment")
async def create_article_comment(article_id: str, request: Request, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"message": "Server error"}):
        parsed_id = js_parse_int(article_id)
        if parsed_id is None:
            raise ApiError(400, {"message": "Invalid article ID"})

        raw_name = _coalesce(body, "fullName", "name")
        raw_contact = _coalesce(body, "contact", "email")
        raw_message = _coalesce(body, "message", "content")
        full_name = sanitize_plain_text(raw_name)
        contact = sanitize_plain_text(raw_contact)
        message = sanitize_plain_text(raw_message)

        if not full_name:
            raise ApiError(400, {"message": "Full name is required"})
        if len(full_name) > 80:
            raise ApiError(400, {"message": "Full name must be <= 80 characters"})
        if not contact:
            raise ApiError(400, {"message": "Contact (email or phone) is required"})
        if len(contact) > 254:
            raise ApiError(400, {"message": "Contact must be <= 254 characters"})
        if not is_valid_contact(contact):
            raise ApiError(400, {"message": "Contact must be a valid email address or phone number"})
        if not message:
            raise ApiError(400, {"message": "Message is required"})
        if len(message) > 1000:
            raise ApiError(400, {"message": "Message must be <= 1000 characters"})

        article = await session.get(Article, parsed_id)
        if article is None:
            raise ApiError(404, {"message": "Article not found"})

        now = utcnow()
        comment = Comment(
            content=message,
            author_name=full_name,
            author_email=contact,
            article_id=parsed_id,
            is_approved=True,
            created_at=now,
            updated_at=now,
        )
        session.add(comment)
        await session.flush()
        return {
            "comment": serialize_comment_created(comment),
            "message": "Comment submitted for moderation",
        }


__all__ = ["router"]
