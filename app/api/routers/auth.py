"""Authentication routes: password login + email OTP + inline /me + password update."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import select, text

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
from app.services.intern_schema import ensure_intern_schema
from app.services.login_otp import (
    OTP_MAX_ATTEMPTS,
    OTP_RESEND_SECONDS,
    OTP_TTL_SECONDS,
    TRUSTED_DEVICE_DAYS,
    ensure_login_security_schema,
    generate_device_token,
    generate_otp_code,
    hash_device_token,
    hash_otp,
    is_valid_otp_code,
    normalize_email,
    send_login_otp_email,
)

logger = logging.getLogger("impala.auth")
router = APIRouter(prefix="/auth", tags=["Auth"])


def _issue_token(user: User) -> str:
    return create_access_token({"id": user.id, "email": user.email, "role": str(user.role)})


async def _trust_device(session: SessionDep, user_id: int, request: Request) -> str:
    token = generate_device_token()
    user_agent = (request.headers.get("user-agent") or "")[:300] or None
    await session.execute(
        text(
            "INSERT INTO admin_trusted_devices (user_id, token_hash, user_agent, expires_at) "
            "VALUES (:user_id, :token_hash, :user_agent, "
            "((now() AT TIME ZONE 'utc') + interval '30 days'))"
        ),
        {
            "user_id": user_id,
            "token_hash": hash_device_token(token),
            "user_agent": user_agent,
        },
    )
    return token


@router.post("/login", summary="Check email + password and start OTP login")
async def login(request: Request, session: SessionDep) -> Any:
    body = await read_json_body(request)
    email = normalize_email(body.get("email"))
    password = body.get("password")
    device_token = body.get("deviceToken")
    device_token = device_token.strip() if isinstance(device_token, str) and device_token.strip() else None
    if not js_truthy(email) or not js_truthy(password):
        raise ApiError(400, {"message": "Email and password are required"})
    try:
        await ensure_intern_schema(session)
        user = await session.scalar(select(User).where(User.email == email))
        if user is None:
            raise ApiError(401, {"message": "Invalid credentials"})
        if not isinstance(password, str):
            raise TypeError("password must be a string")
        if not await verify_password_async(password, user.password_hash):
            raise ApiError(401, {"message": "Invalid credentials"})

        is_active = await session.scalar(
            text("SELECT is_active FROM users WHERE id = :id"), {"id": user.id}
        )
        if is_active is False:
            raise ApiError(
                403, {"message": "Account is inactive. Contact an administrator."}
            )

        await ensure_login_security_schema(session)

        # Trusted device: skip OTP when this browser already completed it.
        if device_token:
            device = (
                await session.execute(
                    text(
                        "SELECT id FROM admin_trusted_devices "
                        "WHERE user_id = :user_id AND token_hash = :token_hash "
                        "AND expires_at > (now() AT TIME ZONE 'utc') LIMIT 1"
                    ),
                    {"user_id": user.id, "token_hash": hash_device_token(device_token)},
                )
            ).first()
            if device is not None:
                await session.execute(
                    text(
                        "UPDATE admin_trusted_devices "
                        "SET last_used_at = (now() AT TIME ZONE 'utc') WHERE id = :id"
                    ),
                    {"id": device[0]},
                )
                return {"token": _issue_token(user), "user": serialize_user_login(user)}

        # Resend cooldown for an active, unseen code.
        active = (
            await session.execute(
                text(
                    "SELECT id, EXTRACT(EPOCH FROM ((now() AT TIME ZONE 'utc') - created_at)) AS age_seconds "
                    "FROM admin_login_otps "
                    "WHERE user_id = :user_id AND consumed_at IS NULL "
                    "ORDER BY created_at DESC, id DESC LIMIT 1"
                ),
                {"user_id": user.id},
            )
        ).first()
        if active is not None:
            age = float(active[1] or 0)
            if age < OTP_RESEND_SECONDS:
                retry_after = max(1, int(-(-(OTP_RESEND_SECONDS - age) // 1)))
                raise ApiError(
                    429,
                    {
                        "success": False,
                        "otpRequired": True,
                        "retryAfter": retry_after,
                        "message": (
                            f"Please wait {retry_after} second"
                            f"{'' if retry_after == 1 else 's'} before requesting a new code."
                        ),
                    },
                )

        await session.execute(
            text(
                "UPDATE admin_login_otps SET consumed_at = (now() AT TIME ZONE 'utc') "
                "WHERE user_id = :user_id AND consumed_at IS NULL"
            ),
            {"user_id": user.id},
        )
        await session.execute(
            text(
                "DELETE FROM admin_login_otps WHERE user_id = :user_id "
                "AND (consumed_at IS NOT NULL OR expires_at < ((now() AT TIME ZONE 'utc') - interval '1 day'))"
            ),
            {"user_id": user.id},
        )

        code = generate_otp_code()
        challenge_id = await session.scalar(
            text(
                "INSERT INTO admin_login_otps (user_id, email, code_hash, expires_at) "
                "VALUES (:user_id, :email, :code_hash, "
                "((now() AT TIME ZONE 'utc') + interval '5 minutes')) RETURNING id"
            ),
            {
                "user_id": user.id,
                "email": user.email,
                "code_hash": hash_otp(user.email, code),
            },
        )

        try:
            await send_login_otp_email(user.email, code)
        except Exception:
            logger.exception("Send login OTP email failed")
            raise ApiError(
                502,
                {
                    "success": False,
                    "message": "Could not send the verification email. Please try again.",
                },
            ) from None

        return {
            "success": True,
            "otpRequired": True,
            "challengeId": int(challenge_id),
            "email": user.email,
            "expiresInSeconds": OTP_TTL_SECONDS,
            "resendAfterSeconds": OTP_RESEND_SECONDS,
        }
    except ApiError:
        raise
    except Exception:
        logger.exception("Login error")
        raise ApiError(500, {"message": "Server error during login"}) from None


@router.post("/login/verify", summary="Verify emailed login OTP and receive a JWT")
async def verify_login_otp(request: Request, session: SessionDep) -> Any:
    body = await read_json_body(request)
    raw_challenge = body.get("challengeId")
    try:
        challenge_id = int(raw_challenge)
    except (TypeError, ValueError):
        challenge_id = 0
    code = body.get("code").strip() if isinstance(body.get("code"), str) else ""
    remember_device = body.get("rememberDevice") is True

    if challenge_id <= 0:
        raise ApiError(400, {"message": "Invalid or expired code."})
    if not is_valid_otp_code(code):
        raise ApiError(400, {"message": "Enter the 6-digit code from your email."})

    try:
        await ensure_intern_schema(session)
        await ensure_login_security_schema(session)
        row = (
            await session.execute(
                text(
                    "SELECT id, user_id, email, code_hash, attempts, consumed_at, "
                    "(expires_at <= (now() AT TIME ZONE 'utc')) AS is_expired "
                    "FROM admin_login_otps WHERE id = :id LIMIT 1"
                ),
                {"id": challenge_id},
            )
        ).first()
        if row is None:
            raise ApiError(400, {"message": "Invalid or expired code."})
        otp_id, user_id, otp_email, code_hash, attempts, consumed_at, is_expired = row
        if consumed_at is not None or bool(is_expired):
            raise ApiError(
                400, {"message": "Code expired or already used. Request a new code."}
            )
        if int(attempts or 0) >= OTP_MAX_ATTEMPTS:
            raise ApiError(429, {"message": "Too many incorrect attempts. Request a new code."})

        if code_hash != hash_otp(otp_email, code):
            next_attempts = int(attempts or 0) + 1
            if next_attempts >= OTP_MAX_ATTEMPTS:
                await session.execute(
                    text(
                        "UPDATE admin_login_otps SET attempts = :attempts, "
                        "consumed_at = (now() AT TIME ZONE 'utc') WHERE id = :id"
                    ),
                    {"attempts": OTP_MAX_ATTEMPTS, "id": otp_id},
                )
                await session.commit()
                raise ApiError(
                    429, {"message": "Too many incorrect attempts. Request a new code."}
                )
            await session.execute(
                text("UPDATE admin_login_otps SET attempts = :attempts WHERE id = :id"),
                {"attempts": next_attempts, "id": otp_id},
            )
            # Commit the failed-attempt counter before raising.
            await session.commit()
            remaining = OTP_MAX_ATTEMPTS - next_attempts
            raise ApiError(
                400,
                {
                    "message": f"Incorrect code. {remaining} attempt"
                    f"{'' if remaining == 1 else 's'} left."
                },
            )

        await session.execute(
            text(
                "UPDATE admin_login_otps SET consumed_at = (now() AT TIME ZONE 'utc') "
                "WHERE id = :id"
            ),
            {"id": otp_id},
        )
        user = await session.get(User, int(user_id))
        if user is None:
            raise ApiError(401, {"message": "Invalid credentials"})
        is_active = await session.scalar(
            text("SELECT is_active FROM users WHERE id = :id"), {"id": user.id}
        )
        if is_active is False:
            raise ApiError(
                403, {"message": "Account is inactive. Contact an administrator."}
            )

        response: dict[str, Any] = {
            "token": _issue_token(user),
            "user": serialize_user_login(user),
        }
        if remember_device:
            response["deviceToken"] = await _trust_device(session, user.id, request)
            response["deviceDays"] = TRUSTED_DEVICE_DAYS
        return response
    except ApiError:
        raise
    except Exception:
        logger.exception("Verify login OTP error")
        raise ApiError(500, {"message": "Server error during login"}) from None


@router.put("/profile", summary="Update the logged-in user's display name")
async def update_profile(request: Request, user: CurrentUser, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"message": "Server error"}):
        raw = body.get("name")
        if not isinstance(raw, str):
            raise ApiError(400, {"message": "Name must be between 2 and 80 characters"})
        name = " ".join(raw.strip().split())
        if len(name) < 2 or len(name) > 80:
            raise ApiError(400, {"message": "Name must be between 2 and 80 characters"})

        user_id = user.get("id")
        if isinstance(user_id, bool) or not isinstance(user_id, int):
            raise ApiError(401, {"message": "Invalid or expired token"})
        db_user = await session.get(User, user_id)
        if db_user is None:
            raise ApiError(404, {"message": "User not found"})
        db_user.name = name
        db_user.updated_at = utcnow()
        await session.flush()
        return {"success": True, "user": serialize_user_me(db_user)}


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
        try:
            async with session.begin_nested():
                is_active = await session.scalar(
                    text("SELECT is_active FROM users WHERE id = :id"),
                    {"id": user.id},
                )
                if is_active is False:
                    raise ApiError(403, {"message": "Account is inactive"})
        except ApiError:
            raise
        except Exception:
            pass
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

        # A password change revokes every trusted device for this account.
        try:
            async with session.begin_nested():
                await ensure_login_security_schema(session)
                await session.execute(
                    text("DELETE FROM admin_trusted_devices WHERE user_id = :user_id"),
                    {"user_id": user_id},
                )
        except Exception:
            logger.warning("Could not revoke trusted devices", exc_info=True)
        return {"success": True, "message": "Password updated successfully"}


__all__ = ["router"]
