"""Contact form + admin inbox routes."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Request
from sqlalchemy import delete, func, or_, select, update

from app.core.deps import AdminUser, SessionDep
from app.core.errors import ApiError
from app.core.http import api_guard, read_json_body
from app.core.jsutil import js_parse_int, js_truthy, utcnow
from app.core.rate_limit import contact_rate_limiter
from app.core.sql import rowcount
from app.models.communications import ContactMessage
from app.schemas.serializers import serialize_contact
from app.services.mail import notify_contact
from app.services.text import clean, is_email, one_line

logger = logging.getLogger("impala.contact")
router = APIRouter(prefix="/contact", tags=["Contact"])


@router.post("", status_code=201, summary="Submit contact form")
async def create_contact(request: Request, background_tasks: BackgroundTasks, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"message": "Server error"}):
        if str(body.get("website") or "").strip():
            return {"success": True}
        name = one_line(body.get("name"), 80)
        email = one_line(body.get("email"), 254).lower()
        subject = one_line(body.get("subject"), 150)
        message = clean(body.get("message"), 3000)
        if not name:
            raise ApiError(400, {"message": "Please enter your name."})
        if not is_email(email):
            raise ApiError(400, {"message": "Please enter a valid email address."})
        if len(message) < 5:
            raise ApiError(400, {"message": "Please write your message."})
        if not contact_rate_limiter.allowed(request):
            raise ApiError(
                429, {"message": "You have sent several messages. Please try again in a few minutes."}
            )
        saved = ContactMessage(
            name=name,
            email=email,
            subject=subject or None,
            message=message,
            is_read=False,
            created_at=utcnow(),
        )
        session.add(saved)
        await session.flush()
        msg_dict = {
            "name": saved.name,
            "email": saved.email,
            "subject": saved.subject,
            "message": saved.message,
        }
        background_tasks.add_task(notify_contact, msg_dict)
        return {"success": True}


@router.get("", summary="List contact messages (admin)")
async def list_contact(request: Request, _admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"message": "Server error"}):
        params = request.query_params
        conditions = []
        if params.get("unread") == "true":
            conditions.append(ContactMessage.is_read.is_(False))
        q = params.get("q")
        if q:
            term = str(q)[:100]
            pattern = f"%{term}%"
            conditions.append(
                or_(
                    ContactMessage.name.ilike(pattern),
                    ContactMessage.email.ilike(pattern),
                    ContactMessage.subject.ilike(pattern),
                    ContactMessage.message.ilike(pattern),
                )
            )
        limit_parsed = js_parse_int(params.get("limit", "100"))
        take = min(limit_parsed or 100, 500)
        skip = js_parse_int(params.get("offset", "0")) or 0
        base = select(ContactMessage)
        count_filtered = select(func.count(ContactMessage.id))
        count_all = select(func.count(ContactMessage.id))
        count_unread = select(func.count(ContactMessage.id)).where(ContactMessage.is_read.is_(False))
        for condition in conditions:
            base = base.where(condition)
            count_filtered = count_filtered.where(condition)
        items = list(
            (
                await session.scalars(
                    base.order_by(ContactMessage.created_at.desc()).offset(skip).limit(take)
                )
            ).all()
        )
        total = int((await session.scalar(count_filtered)) or 0)
        global_count = int((await session.scalar(count_all)) or 0)
        unread_count = int((await session.scalar(count_unread)) or 0)
        return {
            "success": True,
            "items": [serialize_contact(item) for item in items],
            "total": total,
            "summary": {"count": global_count, "unread": unread_count},
        }


@router.patch("/{message_id}", summary="Mark contact message read/unread (admin)")
async def patch_contact(message_id: str, request: Request, _admin: AdminUser, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"message": "Server error"}):
        parsed_id = js_parse_int(message_id)
        if parsed_id is None:
            raise ApiError(400, {"message": "Invalid id"})
        is_read = js_truthy(body.get("isRead"))
        result = await session.execute(
            update(ContactMessage)
            .where(ContactMessage.id == parsed_id)
            .values(is_read=is_read)
            .returning(ContactMessage)
        )
        item = result.scalar_one_or_none()
        if item is None:
            raise ValueError("Contact message not found")
        return {"success": True, "item": serialize_contact(item)}


@router.delete("/{message_id}", summary="Delete contact message (admin)")
async def delete_contact(message_id: str, _admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"message": "Server error"}):
        parsed_id = js_parse_int(message_id)
        if parsed_id is None:
            raise ApiError(400, {"message": "Invalid id"})
        result = await session.execute(delete(ContactMessage).where(ContactMessage.id == parsed_id))
        if rowcount(result) == 0:
            raise ValueError("Contact message not found")
        return {"success": True}


__all__ = ["router"]
