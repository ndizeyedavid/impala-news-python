"""FastAPI dependencies: database session and JWT auth."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.errors import ApiError
from app.core.security import decode_token

SessionDep = Annotated[AsyncSession, Depends(get_db)]


async def get_current_user(request: Request) -> dict[str, Any]:
    auth_header = request.headers.get("authorization") or ""
    if not auth_header.startswith("Bearer "):
        raise ApiError(401, {"message": "Missing token"})
    token = auth_header[7:]
    try:
        payload = decode_token(token)
    except Exception as exc:
        raise ApiError(401, {"message": "Invalid or expired token"}) from exc
    if not isinstance(payload, dict):
        raise ApiError(401, {"message": "Invalid or expired token"})
    return {
        "id": payload.get("id"),
        "email": payload.get("email"),
        "role": payload.get("role"),
        "userId": payload.get("id"),
    }


CurrentUser = Annotated[dict[str, Any], Depends(get_current_user)]


def optional_user(request: Request) -> dict[str, Any] | None:
    """Return the JWT claims for a valid Bearer token, else None (never raises)."""
    auth_header = request.headers.get("authorization") or ""
    if not auth_header.startswith("Bearer "):
        return None
    try:
        payload = decode_token(auth_header[7:])
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    return {
        "id": payload.get("id"),
        "email": payload.get("email"),
        "role": payload.get("role"),
        "userId": payload.get("id"),
    }


def is_admin(user: dict[str, Any] | None) -> bool:
    return bool(user and user.get("role") in ("admin", "superadmin"))


async def get_admin_user(user: CurrentUser) -> dict[str, Any]:
    if user.get("role") not in ("admin", "superadmin"):
        raise ApiError(403, {"message": "Forbidden"})
    return user


AdminUser = Annotated[dict[str, Any], Depends(get_admin_user)]

__all__ = [
    "AdminUser",
    "CurrentUser",
    "SessionDep",
    "get_admin_user",
    "get_current_user",
    "is_admin",
    "optional_user",
]
