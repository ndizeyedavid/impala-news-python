"""Email OTP login helpers for the admin panel."""

from __future__ import annotations

import hashlib
import logging
import secrets
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.services.mail import send_email

logger = logging.getLogger("impala.login_otp")

OTP_TTL_SECONDS = 5 * 60
OTP_RESEND_SECONDS = 30
OTP_MAX_ATTEMPTS = 5
TRUSTED_DEVICE_DAYS = 30
OTP_CODE_LENGTH = 6

DDL = [
    (
        "CREATE TABLE IF NOT EXISTS admin_login_otps ("
        "id SERIAL PRIMARY KEY, "
        "user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, "
        "email TEXT NOT NULL, "
        "code_hash TEXT NOT NULL, "
        "attempts INTEGER NOT NULL DEFAULT 0, "
        "consumed_at TIMESTAMP(3), "
        "expires_at TIMESTAMP(3) NOT NULL, "
        "created_at TIMESTAMP(3) NOT NULL DEFAULT (now() AT TIME ZONE 'utc')"
        ")"
    ),
    (
        "CREATE INDEX IF NOT EXISTS admin_login_otps_user_idx "
        "ON admin_login_otps (user_id, created_at DESC)"
    ),
    (
        "CREATE TABLE IF NOT EXISTS admin_trusted_devices ("
        "id SERIAL PRIMARY KEY, "
        "user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, "
        "token_hash TEXT NOT NULL UNIQUE, "
        "user_agent TEXT, "
        "expires_at TIMESTAMP(3) NOT NULL, "
        "last_used_at TIMESTAMP(3), "
        "created_at TIMESTAMP(3) NOT NULL DEFAULT (now() AT TIME ZONE 'utc')"
        ")"
    ),
    (
        "CREATE INDEX IF NOT EXISTS admin_trusted_devices_user_idx "
        "ON admin_trusted_devices (user_id)"
    ),
]

_schema_ready = False


async def ensure_login_security_schema(session: AsyncSession) -> None:
    global _schema_ready
    if _schema_ready:
        return
    for statement in DDL:
        await session.execute(text(statement))
    _schema_ready = True


def normalize_email(value: Any) -> str:
    return str(value or "").strip().lower()


def generate_otp_code() -> str:
    return f"{secrets.randbelow(1_000_000):0{OTP_CODE_LENGTH}d}"


def is_valid_otp_code(value: Any) -> bool:
    return isinstance(value, str) and len(value) == OTP_CODE_LENGTH and value.isdigit()


def hash_otp(email: str, code: str) -> str:
    secret = settings.jwt_secret or ""
    raw = f"{normalize_email(email)}:{code}:{secret}".encode()
    return hashlib.sha256(raw).hexdigest()


def generate_device_token() -> str:
    return secrets.token_hex(32)


def hash_device_token(token: str) -> str:
    return hashlib.sha256(str(token or "").encode()).hexdigest()


def build_otp_email_html(code: str) -> str:
    digits = "&nbsp;&nbsp;".join(str(code))
    return f"""<!doctype html>
<html>
  <body style="margin:0;padding:0;background:#f4f2ef;font-family:Arial,Helvetica,sans-serif;color:#20211c;">
    <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#f4f2ef;padding:28px 12px;">
      <tr>
        <td align="center">
          <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:480px;background:#ffffff;border:1px solid #e2dfd7;border-radius:16px;overflow:hidden;">
            <tr>
              <td style="background:#0b102d;padding:20px 28px;color:#ffffff;font-size:18px;font-weight:700;letter-spacing:-0.02em;">
                Impala<span style="color:#f81539;">.</span>News
                <span style="display:inline-block;margin-left:8px;padding:2px 7px;border:1px solid rgba(255,255,255,0.28);border-radius:6px;font-size:10px;font-weight:600;letter-spacing:0.12em;text-transform:uppercase;color:#d7d9e6;">Admin</span>
              </td>
            </tr>
            <tr>
              <td style="padding:28px;">
                <p style="margin:0 0 6px;font-size:12px;font-weight:700;letter-spacing:0.14em;text-transform:uppercase;color:#c90d2b;">Admin sign-in verification</p>
                <h1 style="margin:0 0 10px;font-size:22px;line-height:1.25;color:#20211c;">Your verification code</h1>
                <p style="margin:0 0 18px;font-size:14px;line-height:1.6;color:#5f5e57;">Enter this code to finish signing in to the Impala News admin dashboard. The code expires in 5 minutes and can only be used once.</p>
                <div style="margin:0 0 18px;padding:18px 14px;border:1px solid #e2dfd7;border-radius:12px;background:#faf9f6;text-align:center;font-size:32px;font-weight:700;letter-spacing:0.18em;color:#0b102d;font-family:'Courier New',Courier,monospace;">{digits}</div>
                <p style="margin:0;font-size:12px;line-height:1.6;color:#6a6860;">If you did not try to sign in, someone may have your password. Change it right away and contact the site owner.</p>
              </td>
            </tr>
            <tr>
              <td style="padding:14px 28px;border-top:1px solid #ececec;font-size:11px;line-height:1.5;color:#8a8a8a;">
                This is an automated security email from Impala News.
              </td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
  </body>
</html>"""


async def send_login_otp_email(to: str, code: str) -> dict[str, Any]:
    return await send_email(
        to=to,
        subject="Your Impala News admin verification code",
        html=build_otp_email_html(code),
    )


__all__ = [
    "OTP_CODE_LENGTH",
    "OTP_MAX_ATTEMPTS",
    "OTP_RESEND_SECONDS",
    "OTP_TTL_SECONDS",
    "TRUSTED_DEVICE_DAYS",
    "build_otp_email_html",
    "ensure_login_security_schema",
    "generate_device_token",
    "generate_otp_code",
    "hash_device_token",
    "hash_otp",
    "is_valid_otp_code",
    "normalize_email",
    "send_login_otp_email",
]
