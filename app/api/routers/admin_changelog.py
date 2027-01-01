"""Admin changelog seen state, stored per admin account for backup parity."""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import AdminUser, SessionDep
from app.core.errors import ApiError
from app.core.http import api_guard, read_json_body

logger = logging.getLogger("impala.admin_changelog")
router = APIRouter(prefix="/admin/changelog", tags=["Admin Changelog"])

MAX_IDS = 300
MAX_ID_LENGTH = 100

DDL = (
    "CREATE TABLE IF NOT EXISTS admin_changelog_seen ("
    "user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, "
    "seen_ids JSONB NOT NULL DEFAULT '[]'::jsonb, "
    "updated_at TIMESTAMP(3) NOT NULL DEFAULT (now() AT TIME ZONE 'utc')"
    ")"
)

_schema_ready = False


async def _ensure_schema(session: AsyncSession) -> None:
    global _schema_ready
    if _schema_ready:
        return
    await session.execute(text(DDL))
    _schema_ready = True


def _normalize_seen(raw: Any) -> list[str]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return []
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for value in raw:
        if not isinstance(value, str):
            continue
        item = value.strip()
        if not item or len(item) > MAX_ID_LENGTH or item in out:
            continue
        out.append(item)
        if len(out) >= MAX_IDS:
            break
    return out


def _parse_submitted_ids(body: Any) -> list[str] | None:
    if not isinstance(body, dict) or not isinstance(body.get("ids"), list):
        return None
    out: list[str] = []
    for value in body["ids"]:
        if not isinstance(value, str):
            continue
        item = value.strip()
        if not item or len(item) > MAX_ID_LENGTH:
            return None
        if item not in out:
            out.append(item)
        if len(out) > MAX_IDS:
            return None
    return out


async def _load_seen(session: AsyncSession, user_id: Any) -> list[str]:
    row = (
        await session.execute(
            text("SELECT seen_ids FROM admin_changelog_seen WHERE user_id = :user_id LIMIT 1"),
            {"user_id": user_id},
        )
    ).first()
    return _normalize_seen(row[0] if row is not None else None)


@router.get("/seen", summary="Seen admin changelog ids")
async def get_admin_changelog_seen(admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Failed to load changelog state"}):
        await _ensure_schema(session)
        seen_ids = await _load_seen(session, admin.get("id"))
        return {"success": True, "seenIds": seen_ids}


@router.post("/seen", summary="Mark admin changelog entries as seen")
async def mark_admin_changelog_seen(
    request: Request, admin: AdminUser, session: SessionDep
) -> Any:
    async with api_guard({"success": False, "message": "Failed to save changelog state"}):
        body = await read_json_body(request)
        ids = _parse_submitted_ids(body)
        if ids is None:
            raise ApiError(
                400,
                {"success": False, "message": "ids must be an array of changelog ids"},
            )
        await _ensure_schema(session)
        existing = await _load_seen(session, admin.get("id"))
        merged = list(dict.fromkeys([*existing, *ids]))[-MAX_IDS:]
        await session.execute(
            text(
                "INSERT INTO admin_changelog_seen (user_id, seen_ids, updated_at) "
                "VALUES (:user_id, CAST(:seen AS jsonb), (now() AT TIME ZONE 'utc')) "
                "ON CONFLICT (user_id) DO UPDATE SET "
                "seen_ids = CAST(:seen AS jsonb), "
                "updated_at = (now() AT TIME ZONE 'utc')"
            ),
            {"user_id": admin.get("id"), "seen": json.dumps(merged)},
        )
        return {"success": True, "seenIds": merged}
