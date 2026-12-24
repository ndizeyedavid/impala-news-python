"""Category routes (list, fixed detail, fixed admin create)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.deps import AdminUser, SessionDep
from app.core.errors import ApiError
from app.core.http import api_guard, read_json_body
from app.core.jsutil import js_truthy, slugify, utcnow
from app.models.content import Article, Category
from app.schemas.serializers import serialize_article, serialize_category

router = APIRouter(prefix="/categories", tags=["Categories"])


@router.get("", summary="List categories")
async def list_categories(session: SessionDep) -> Any:
    async with api_guard({"message": "Server error"}):
        categories = list((await session.scalars(select(Category).order_by(Category.name.asc()))).all())
        return {"categories": [serialize_category(c) for c in categories]}


@router.get("/{slug}", summary="Get category with latest published articles")
async def get_category(slug: str, session: SessionDep) -> Any:
    async with api_guard({"message": "Server error"}):
        category = await session.scalar(select(Category).where(Category.slug == str(slug)))
        if category is None:
            raise ApiError(404, {"message": "Category not found"})
        rows = (
            await session.execute(
                select(Article, Category)
                .join(Category, Article.category_id == Category.id)
                .where(Article.category_id == category.id, Article.status == "published")
                .order_by(Article.published_at.desc())
                .limit(20)
            )
        ).all()
        data = serialize_category(category)
        data["articles"] = [serialize_article(article, category=cat) for article, cat in rows]
        return {"category": data}


@router.post("", status_code=201, summary="Create category (admin)")
async def create_category(request: Request, _admin: AdminUser, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"message": "Server error"}):
        name = body.get("name")
        if not js_truthy(name):
            raise ApiError(400, {"message": "Name is required"})
        name_text = str(name)
        name_rw = body.get("nameRw") if body.get("nameRw") is not None else body.get("name_rw")
        if not js_truthy(name_rw):
            name_rw = name_text
        description = body.get("description")
        base_slug = slugify(name_text)
        unique_slug = base_slug
        counter = 1
        while await session.scalar(select(Category).where(Category.slug == unique_slug)) is not None:
            unique_slug = f"{base_slug}-{counter}"
            counter += 1
        if await session.scalar(select(Category).where(Category.name == name_text)) is not None:
            raise ApiError(409, {"message": "Category already exists"})
        now = utcnow()
        category = Category(
            name=name_text,
            name_rw=str(name_rw),
            slug=unique_slug,
            description=description,
            created_at=now,
            updated_at=now,
        )
        session.add(category)
        try:
            await session.flush()
        except IntegrityError as exc:
            raise ApiError(409, {"message": "Category already exists"}) from exc
        return {"category": serialize_category(category)}


__all__ = ["router"]
