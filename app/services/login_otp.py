"""Email OTP login helpers for the admin panel."""

from __future__ import annotations

import hashlib
import logging
import secrets
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.services.email_template import esc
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


def otp_logo_url() -> str:
    return (
        settings.email_logo_url
        or "https://www.impalanews.com/normal-logo-full.png"
    )


def build_otp_email_html(code: str) -> str:
    cells: list[str] = []
    for index, digit in enumerate(str(code)):
        if index:
            cells.append(
                '<td width="6" style="width:6px;font-size:0;line-height:0;">&nbsp;</td>'
            )
        cells.append(
            f'<td width="38" height="52" align="center" valign="middle" bgcolor="#0b102d" '
            f'style="width:38px;height:52px;border:1px solid #0b102d;background-color:#0b102d;'
            f'color:#ffffff;font-family:Arial,Helvetica,sans-serif;font-size:24px;'
            f'font-weight:700;line-height:52px;text-align:center;">{digit}</td>'
        )
    digits = "".join(cells)
    return f"""<!doctype html>
<html>
  <body style="margin:0;padding:0;background:#f4f2ef;font-family:Arial,Helvetica,sans-serif;color:#20211c;">
    <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background:#f4f2ef;padding:32px 12px;">
      <tr>
        <td align="center">
          <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="max-width:460px;background:#ffffff;border:1px solid #e2dfd7;">
            <tr>
              <td style="height:4px;background:#f81539;font-size:0;line-height:0;">&nbsp;</td>
            </tr>
            <tr>
              <td style="padding:26px 32px 0 32px;">
                <img src="{esc(otp_logo_url())}" alt="Impala News" width="140" height="71" style="display:block;width:140px;height:71px;border:0;outline:none;text-decoration:none;" />
              </td>
            </tr>
            <tr>
              <td style="padding:22px 32px 28px 32px;">
                <h1 style="margin:0 0 12px;font-family:Arial,Helvetica,sans-serif;font-size:24px;line-height:1.25;font-weight:700;color:#20211c;">Your verification code</h1>
                <p style="margin:0 0 24px;font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.65;color:#5f5e57;">Enter this code to finish signing in to the Impala News dashboard. It expires in 5 minutes and can only be used once.</p>
                <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="margin:0 0 24px;">
                  <tr>
                    <td align="center" style="text-align:center;">
                      <table role="presentation" align="center" cellspacing="0" cellpadding="0" border="0" style="margin:0 auto;border-collapse:separate;">
                        <tr>{digits}</tr>
                      </table>
                    </td>
                  </tr>
                </table>
                <p style="margin:0;font-family:Arial,Helvetica,sans-serif;font-size:12px;line-height:1.6;color:#6a6860;">If you did not try to sign in, someone may have your password. Change it right away and contact the site owner.</p>
              </td>
            </tr>
            <tr>
              <td style="padding:14px 32px;border-top:1px solid #ececec;font-family:Arial,Helvetica,sans-serif;font-size:11px;line-height:1.5;color:#8a8a8a;">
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
