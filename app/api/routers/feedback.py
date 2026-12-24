"""Public feedback + admin feedback inbox routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import delete, func, select, update

from app.core.deps import AdminUser, SessionDep
from app.core.errors import ApiError
from app.core.http import api_guard, read_json_body
from app.core.jsutil import js_parse_int, js_truthy, utcnow
from app.core.rate_limit import feedback_rate_limiter
from app.core.sql import rowcount
from app.models.communications import Feedback
from app.schemas.serializers import serialize_feedback
from app.services.text import clean

router = APIRouter(prefix="/feedback", tags=["Feedback"])
KINDS = ["rating", "praise", "feedback", "suggestion"]


@router.post("", status_code=201, summary="Submit feedback")
async def create_feedback(request: Request, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"message": "Server error"}):
        raw_rating = body.get("rating")
        rating = None if isinstance(raw_rating, bool) or raw_rating is None else js_parse_int(raw_rating)
        if rating is None or rating < 1 or rating > 5:
            raise ApiError(400, {"message": "Rating must be 1 to 5"})
        if not feedback_rate_limiter.allowed(request):
            raise ApiError(429, {"message": "Thanks, we already have your feedback."})
        message = clean(body.get("message"), 1000) or None
        raw_liked = body.get("liked")
        liked_tags: list[str] = []
        if isinstance(raw_liked, list):
            liked_tags = [clean(tag, 40) for tag in raw_liked]
            liked_tags = [tag for tag in liked_tags if tag][:8]
        liked = ", ".join(liked_tags) or None
        kind_raw = body.get("kind")
        kind = kind_raw if kind_raw in KINDS else "rating"
        if not message and not liked:
            kind = "rating"
        page = clean(body.get("page"), 200) or None
        device = "mobile" if body.get("device") == "mobile" else "desktop"
        language = clean(body.get("language"), 20) or None
        item = Feedback(
            rating=rating,
            kind=kind,
            message=message,
            liked=liked,
            page=page,
            device=device,
            language=language,
            is_read=False,
            created_at=utcnow(),
        )
        session.add(item)
        await session.flush()
        return {"success": True}


@router.get("", summary="List feedback with summary (admin)")
async def list_feedback(request: Request, _admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"message": "Server error"}):
        params = request.query_params
        kind = params.get("kind")
        conditions = []
        if kind in KINDS:
            conditions.append(Feedback.kind == kind)
        elif kind == "written":
            conditions.append(Feedback.message.is_not(None))
        if params.get("unread") == "true":
            conditions.append(Feedback.is_read.is_(False))
        limit_parsed = js_parse_int(params.get("limit", "100"))
        take = min(limit_parsed or 100, 500)
        skip = js_parse_int(params.get("offset", "0")) or 0

        base = select(Feedback)
        count_filtered = select(func.count(Feedback.id))
        for condition in conditions:
            base = base.where(condition)
            count_filtered = count_filtered.where(condition)
        items = list(
            (await session.scalars(base.order_by(Feedback.created_at.desc()).offset(skip).limit(take))).all()
        )
        total = int((await session.scalar(count_filtered)) or 0)

        grouped = (
            await session.execute(select(Feedback.rating, func.count(Feedback.id)).group_by(Feedback.rating))
        ).all()
        by_kind = (
            await session.execute(select(Feedback.kind, func.count(Feedback.id)).group_by(Feedback.kind))
        ).all()
        unread_count = int(
            (await session.scalar(select(func.count(Feedback.id)).where(Feedback.is_read.is_(False)))) or 0
        )

        distribution = {"1": 0, "2": 0, "3": 0, "4": 0, "5": 0}
        count = 0
        total_rating = 0
        for rating_value, n in grouped:
            key = str(rating_value)
            if key in distribution:
                distribution[key] = int(n)
            count += int(n)
            total_rating += int(rating_value) * int(n)
        kinds = {"rating": 0, "praise": 0, "feedback": 0, "suggestion": 0}
        for kind_value, n in by_kind:
            if kind_value in kinds:
                kinds[kind_value] = int(n)
        # JS Math.round((sum/count)*10)/10 rounds half up for positive numbers.
        average: float | int = 0
        if count:
            rounded = int((total_rating / count) * 10 + 0.5) / 10
            average = int(rounded) if rounded.is_integer() else rounded
        return {
            "success": True,
            "items": [serialize_feedback(item) for item in items],
            "total": total,
            "summary": {
                "count": count,
                "average": average,
                "distribution": distribution,
                "kinds": kinds,
                "unread": unread_count,
            },
        }


@router.patch("/{feedback_id}", summary="Mark feedback read/unread (admin)")
async def patch_feedback(feedback_id: str, request: Request, _admin: AdminUser, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"message": "Server error"}):
        parsed_id = js_parse_int(feedback_id)
        if parsed_id is None:
            raise ApiError(400, {"message": "Invalid id"})
        is_read = js_truthy(body.get("isRead"))
        result = await session.execute(
            update(Feedback).where(Feedback.id == parsed_id).values(is_read=is_read).returning(Feedback)
        )
        item = result.scalar_one_or_none()
        if item is None:
            raise ValueError("Feedback not found")
        return {"success": True, "item": serialize_feedback(item)}


@router.post("/read-all", summary="Mark all feedback read (admin)")
async def read_all_feedback(_admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"message": "Server error"}):
        result = await session.execute(
            update(Feedback).where(Feedback.is_read.is_(False)).values(is_read=True)
        )
        return {"success": True, "updated": rowcount(result)}


@router.delete("/{feedback_id}", summary="Delete feedback (admin)")
async def delete_feedback(feedback_id: str, _admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"message": "Server error"}):
        parsed_id = js_parse_int(feedback_id)
        if parsed_id is None:
            raise ApiError(400, {"message": "Invalid id"})
        result = await session.execute(delete(Feedback).where(Feedback.id == parsed_id))
        if rowcount(result) == 0:
            raise ValueError("Feedback not found")
        return {"success": True}


__all__ = ["router"]
