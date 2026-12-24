"""Password hashing and JWT helpers compatible with the Express backend."""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any

import bcrypt
import jwt

from app.core.config import settings

_DURATION_RE = re.compile(r"^(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>ms|s|m|h|d|w|y)?$")
_UNIT_SECONDS = {
    "ms": 0.001,
    "s": 1,
    "": 1,
    "m": 60,
    "h": 3600,
    "d": 86400,
    "w": 7 * 86400,
    "y": 365.25 * 86400,
}


def parse_expires_in(value: str | int | float | None) -> int:
    """Parse jsonwebtoken/ms-style duration (e.g. ``7d``) into seconds."""
    if value is None:
        value = "7d"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    text = str(value).strip()
    match = _DURATION_RE.fullmatch(text)
    if not match:
        raise ValueError(f"Invalid JWT_EXPIRES_IN value: {value!r}")
    amount = float(match.group("value"))
    unit = match.group("unit") or ""
    return int(amount * _UNIT_SECONDS[unit])


def create_access_token(user: dict[str, Any]) -> str:
    now = int(time.time())
    expires = now + parse_expires_in(settings.jwt_expires_in)
    payload = {
        "id": user["id"],
        "email": user["email"],
        "role": user["role"],
        "iat": now,
        "exp": expires,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def decode_token(token: str) -> dict[str, Any]:
    return jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])


def verify_password(password: str, password_hash: str) -> bool:
    """Check a bcrypt hash; bcryptjs truncates passwords to 72 bytes."""
    try:
        raw = password.encode("utf-8")[:72]
        return bcrypt.checkpw(raw, password_hash.encode("utf-8"))
    except Exception:
        return False


async def verify_password_async(password: str, password_hash: str) -> bool:
    return await asyncio.to_thread(verify_password, password, password_hash)


def hash_password(password: str) -> str:
    raw = password.encode("utf-8")[:72]
    return bcrypt.hashpw(raw, bcrypt.gensalt(rounds=10)).decode("utf-8")


__all__ = [
    "create_access_token",
    "decode_token",
    "hash_password",
    "parse_expires_in",
    "verify_password",
    "verify_password_async",
]
