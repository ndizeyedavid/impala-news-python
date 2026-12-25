"""Admin-managed site popups (announcements, promos, feedback prompts)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import delete, or_, select, update

from app.core.deps import AdminUser, SessionDep
from app.core.errors import ApiError
from app.core.http import api_guard, read_json_body
from app.core.jsutil import js_parse_int, parse_js_date, utcnow
from app.core.sql import rowcount
from app.models.communications import Popup
from app.schemas.serializers import serialize_popup

router = APIRouter(prefix="/popups", tags=["Popups"])

_CTA_ACTIONS = {"link", "feedback", "newsletter", "dismiss", "none"}
_FORMATS = {"modal", "banner"}
_PAGE_TARGETS = {"all", "home", "articles", "category"}
_TRIGGER_TYPES = {"delay", "scroll", "exit_intent"}
_FREQUENCIES = {"once_per_session", "once_per_day", "once_ever", "always"}
_FIELDS = {
    "title",
    "body",
    "imageUrl",
    "ctaLabel",
    "ctaUrl",
    "ctaAction",
    "format",
    "pageTarget",
    "categorySlug",
    "triggerType",
    "triggerValue",
    "frequency",
    "priority",
    "startsAt",
    "endsAt",
    "isActive",
}


def _error(message: str, status: int = 400) -> ApiError:
    return ApiError(status, {"success": False, "error": message})


def _opt_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _parse_date(value: Any, field: str) -> Any:
    if value is None or value == "":
        return None
    try:
        return parse_js_date(value)
    except Exception as exc:
        raise _error(f"Invalid {field}") from exc


def _build_payload(body: dict[str, Any], existing: Popup | None) -> dict[str, Any]:
    if existing is not None:
        merged = serialize_popup(existing)
    else:
        merged = {
            "title": "",
            "body": "",
            "imageUrl": None,
            "ctaLabel": None,
            "ctaUrl": None,
            "ctaAction": "none",
            "format": "modal",
            "pageTarget": "all",
            "categorySlug": None,
            "triggerType": "delay",
            "triggerValue": 5,
            "frequency": "once_per_session",
            "priority": 0,
            "startsAt": None,
            "endsAt": None,
            "isActive": True,
        }
    for key in _FIELDS:
        if key in body:
            merged[key] = body[key]

    title = str(merged.get("title") or "").strip()
    body_text = str(merged.get("body") or "").strip()
    if not title or not body_text:
        raise _error("Title and body are required")

    cta_action = str(merged.get("ctaAction") or "none").strip().lower()
    if cta_action not in _CTA_ACTIONS:
        raise _error("Invalid CTA action")
    image_url = _opt_text(merged.get("imageUrl"))
    cta_label = _opt_text(merged.get("ctaLabel"))
    cta_url = _opt_text(merged.get("ctaUrl"))
    if cta_action == "link" and (not cta_label or not cta_url):
        raise _error("CTA label and URL are required for link buttons")

    fmt = str(merged.get("format") or "modal").strip().lower()
    if fmt not in _FORMATS:
        raise _error("Invalid popup format")

    page_target = str(merged.get("pageTarget") or "all").strip().lower()
    if page_target not in _PAGE_TARGETS:
        raise _error("Invalid page target")
    category_slug = _opt_text(merged.get("categorySlug"))
    if page_target == "category" and not category_slug:
        raise _error("Category slug is required for category targeting")

    trigger_type = str(merged.get("triggerType") or "delay").strip().lower()
    if trigger_type not in _TRIGGER_TYPES:
        raise _error("Invalid trigger type")
    trigger_value = js_parse_int(merged.get("triggerValue"))
    if trigger_value is None:
        raise _error("Invalid trigger value")
    if trigger_type == "scroll" and not (1 <= trigger_value <= 100):
        raise _error("Scroll trigger value must be between 1 and 100")
    if trigger_type == "delay" and not (0 <= trigger_value <= 3600):
        raise _error("Delay trigger value must be between 0 and 3600 seconds")

    frequency = str(merged.get("frequency") or "once_per_session").strip().lower()
    if frequency not in _FREQUENCIES:
        raise _error("Invalid frequency")

    priority = js_parse_int(merged.get("priority"))
    if priority is None:
        priority = 0

    starts_at = _parse_date(merged.get("startsAt"), "start date")
    ends_at = _parse_date(merged.get("endsAt"), "end date")
    if starts_at is not None and ends_at is not None and ends_at <= starts_at:
        raise _error("End date must be after start date")

    is_active = merged.get("isActive", True)
    if not isinstance(is_active, bool):
        raise _error("isActive must be boolean")

    return {
        "title": title,
        "body": body_text,
        "image_url": image_url,
        "cta_label": cta_label,
        "cta_url": cta_url,
        "cta_action": cta_action,
        "format": fmt,
        "page_target": page_target,
        "category_slug": category_slug,
        "trigger_type": trigger_type,
        "trigger_value": trigger_value,
        "frequency": frequency,
        "priority": priority,
        "starts_at": starts_at,
        "ends_at": ends_at,
        "is_active": is_active,
    }


@router.get("/active", summary="Active popups for the public site")
async def active_popups(session: SessionDep) -> Any:
    async with api_guard({"success": False, "error": "Server error"}):
        now = utcnow()
        popups = list(
            (
                await session.scalars(
                    select(Popup)
                    .where(
                        Popup.is_active.is_(True),
                        or_(Popup.starts_at.is_(None), Popup.starts_at <= now),
                        or_(Popup.ends_at.is_(None), Popup.ends_at >= now),
                    )
                    .order_by(Popup.priority.desc(), Popup.created_at.desc())
                    .limit(10)
                )
            ).all()
        )
        return {"success": True, "popups": [serialize_popup(p) for p in popups]}


async def _track(popup_id: str, column_name: str, session: SessionDep) -> Any:
    parsed = js_parse_int(popup_id)
    if parsed is None:
        raise _error("Invalid popup ID")
    column = getattr(Popup, column_name)
    result = await session.execute(
        update(Popup)
        .where(Popup.id == parsed)
        .values({column_name: column + 1, "updated_at": utcnow()})
        .returning(column)
    )
    row = result.first()
    if row is None:
        raise _error("Popup not found", 404)
    return {"success": True, column_name: row[0]}


@router.post("/{popup_id}/impression", summary="Track popup impression")
async def track_impression(popup_id: str, session: SessionDep) -> Any:
    async with api_guard({"success": False, "error": "Server error"}):
        return await _track(popup_id, "impressions", session)


@router.post("/{popup_id}/click", summary="Track popup CTA click")
async def track_click(popup_id: str, session: SessionDep) -> Any:
    async with api_guard({"success": False, "error": "Server error"}):
        return await _track(popup_id, "clicks", session)


@router.post("/{popup_id}/dismiss", summary="Track popup dismissal")
async def track_dismiss(popup_id: str, session: SessionDep) -> Any:
    async with api_guard({"success": False, "error": "Server error"}):
        return await _track(popup_id, "dismissals", session)


@router.get("", summary="List all popups (admin)")
async def admin_list_popups(_admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "error": "Server error"}):
        popups = list(
            (
                await session.scalars(select(Popup).order_by(Popup.priority.desc(), Popup.created_at.desc()))
            ).all()
        )
        return {"success": True, "popups": [serialize_popup(p) for p in popups]}


@router.post("", status_code=201, summary="Create popup (admin)")
async def admin_create_popup(request: Request, _admin: AdminUser, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"success": False, "error": "Server error"}):
        values = _build_payload(body, None)
        now = utcnow()
        popup = Popup(
            **values,
            impressions=0,
            clicks=0,
            dismissals=0,
            created_at=now,
            updated_at=now,
        )
        session.add(popup)
        await session.flush()
        return {"success": True, "popup": serialize_popup(popup)}


@router.put("/{popup_id}", summary="Update popup (admin)")
async def admin_update_popup(popup_id: str, request: Request, _admin: AdminUser, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"success": False, "error": "Server error"}):
        parsed = js_parse_int(popup_id)
        if parsed is None:
            raise _error("Invalid popup ID")
        popup = await session.get(Popup, parsed)
        if popup is None:
            raise _error("Popup not found", 404)
        values = _build_payload(body, popup)
        for key, value in values.items():
            setattr(popup, key, value)
        popup.updated_at = utcnow()
        await session.flush()
        return {"success": True, "popup": serialize_popup(popup)}


@router.delete("/{popup_id}", summary="Delete popup (admin)")
async def admin_delete_popup(popup_id: str, _admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "error": "Server error"}):
        parsed = js_parse_int(popup_id)
        if parsed is None:
            raise _error("Invalid popup ID")
        result = await session.execute(delete(Popup).where(Popup.id == parsed))
        if rowcount(result) == 0:
            raise _error("Popup not found", 404)
        return {"success": True, "message": "Popup deleted successfully"}


__all__ = ["router"]
