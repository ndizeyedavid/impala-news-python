"""Authentication routes (login + inline /me check + password update)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import select

from app.core.deps import CurrentUser, SessionDep
from app.core.errors import ApiError
from app.core.http import api_guard, read_json_body
from app.core.jsutil import js_truthy, utcnow
from app.core.security import (
    create_access_token,
    decode_token,
    hash_password,
    verify_password_async,
)
from app.models.content import User
from app.schemas.serializers import serialize_user_login, serialize_user_me

logger = logging.getLogger("impala.auth")
router = APIRouter(prefix="/auth", tags=["Auth"])


@router.post("/login", summary="Log in and receive a JWT")
async def login(request: Request, session: SessionDep) -> Any:
    body = await read_json_body(request)
    email = body.get("email")
    password = body.get("password")
    if not js_truthy(email) or not js_truthy(password):
        raise ApiError(400, {"message": "Email and password are required"})
    try:
        user = await session.scalar(select(User).where(User.email == email))
        if user is None:
            raise ApiError(401, {"message": "Invalid credentials"})
        if not isinstance(password, str):
            raise TypeError("password must be a string")
        if not await verify_password_async(password, user.password_hash):
            raise ApiError(401, {"message": "Invalid credentials"})
        token = create_access_token({"id": user.id, "email": user.email, "role": str(user.role)})
        return {"token": token, "user": serialize_user_login(user)}
    except ApiError:
        raise
    except Exception:
        logger.exception("Login error")
        raise ApiError(500, {"message": "Server error during login"}) from None


@router.get("/me", summary="Current user from token")
async def me(request: Request, session: SessionDep) -> Any:
    auth_header = request.headers.get("authorization")
    token: str | None = None
    if auth_header is not None:
        parts = auth_header.split(" ")
        token = parts[1] if len(parts) > 1 else None
    if token is None:
        raise ApiError(401, {"message": "No token provided"})
    try:
        decoded = decode_token(token)
        user_id = decoded.get("id")
        if isinstance(user_id, bool) or not isinstance(user_id, int):
            raise ValueError("Invalid token id")
        user = await session.get(User, user_id)
        if user is None:
            raise ApiError(404, {"message": "User not found"})
        return {"user": serialize_user_me(user)}
    except ApiError:
        raise
    except Exception:
        raise ApiError(401, {"message": "Invalid token"}) from None


@router.put("/password", summary="Update the logged-in user's password")
async def update_password(request: Request, user: CurrentUser, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"message": "Server error"}):
        current_password = (
            body.get("currentPassword")
            if body.get("currentPassword") is not None
            else body.get("current_password")
        )
        new_password = (
            body.get("newPassword") if body.get("newPassword") is not None else body.get("new_password")
        )
        if (
            not isinstance(current_password, str)
            or not isinstance(new_password, str)
            or not current_password
            or not new_password
        ):
            raise ApiError(400, {"message": "Current password and new password are required"})
        if len(new_password) < 8:
            raise ApiError(400, {"message": "New password must be at least 8 characters"})

        user_id = user.get("id")
        if isinstance(user_id, bool) or not isinstance(user_id, int):
            raise ApiError(401, {"message": "Invalid or expired token"})
        db_user = await session.get(User, user_id)
        if db_user is None:
            raise ApiError(404, {"message": "User not found"})
        if not await verify_password_async(current_password, db_user.password_hash):
            raise ApiError(400, {"message": "Current password is incorrect"})

        new_hash = await asyncio.to_thread(hash_password, new_password)
        db_user.password_hash = new_hash
        db_user.updated_at = utcnow()
        await session.flush()
        return {"success": True, "message": "Password updated successfully"}


__all__ = ["router"]
