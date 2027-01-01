"""Branded intern invitation and submission notification emails."""

from __future__ import annotations

import logging
import os

from app.core.config import settings
from app.services.email_template import esc
from app.services.mail import send_email

logger = logging.getLogger("impala.intern_emails")

INVITE_TTL_DAYS = 7


def _site_base() -> str:
    return (os.environ.get("PUBLIC_SITE_BASE") or "https://www.impalanews.com").rstrip("/")


def _logo_url() -> str:
    return settings.email_logo_url or "https://www.impalanews.com/normal-logo-full.png"


def _email_shell(heading: str, body_html: str, footer: str = "This is an automated email from Impala News.") -> str:
    return f"""<!doctype html>
<html>
  <body style="margin:0;padding:0;background:#f4f2ef;font-family:Arial,Helvetica,sans-serif;color:#20211c;">
    <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background:#f4f2ef;padding:32px 12px;">
      <tr>
        <td align="center">
          <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="max-width:500px;background:#ffffff;border:1px solid #e2dfd7;">
            <tr>
              <td style="height:4px;background:#f81539;font-size:0;line-height:0;">&nbsp;</td>
            </tr>
            <tr>
              <td style="padding:26px 32px 0 32px;">
                <img src="{esc(_logo_url())}" alt="Impala News" width="140" height="71" style="display:block;width:140px;height:71px;border:0;outline:none;text-decoration:none;" />
              </td>
            </tr>
            <tr>
              <td style="padding:22px 32px 28px 32px;">
                <h1 style="margin:0 0 12px;font-family:Arial,Helvetica,sans-serif;font-size:24px;line-height:1.25;font-weight:700;color:#20211c;">{esc(heading)}</h1>
                {body_html}
              </td>
            </tr>
            <tr>
              <td style="padding:14px 32px;border-top:1px solid #ececec;font-family:Arial,Helvetica,sans-serif;font-size:11px;line-height:1.5;color:#8a8a8a;">
                {esc(footer)}
              </td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
  </body>
</html>"""


def build_invite_email_html(name: str, invite_url: str) -> str:
    safe_name = esc(name.strip() or "there")
    url = esc(invite_url)
    body = f"""
    <p style="margin:0 0 14px;font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.65;color:#5f5e57;">Hi {safe_name},</p>
    <p style="margin:0 0 14px;font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.65;color:#5f5e57;">The Impala News team invited you to join the newsroom as an intern. Set your password to activate your account, then sign in with email verification.</p>
    <table role="presentation" cellspacing="0" cellpadding="0" border="0" style="margin:22px 0;">
      <tr>
        <td bgcolor="#f81539" style="background-color:#f81539;">
          <a href="{url}" style="display:inline-block;padding:13px 24px;font-family:Arial,Helvetica,sans-serif;font-size:14px;font-weight:700;color:#ffffff;text-decoration:none;">Set up my account</a>
        </td>
      </tr>
    </table>
    <p style="margin:0 0 14px;font-family:Arial,Helvetica,sans-serif;font-size:13px;line-height:1.65;color:#5f5e57;">This invitation link expires in {INVITE_TTL_DAYS} days and can only be used once.</p>
    <p style="margin:0;font-family:Arial,Helvetica,sans-serif;font-size:12px;line-height:1.6;color:#6a6860;">If you were not expecting this invitation, you can ignore this email.</p>"""
    return _email_shell("You're invited to write for Impala News", body)


async def send_intern_invite_email(to: str, name: str, invite_url: str) -> None:
    await send_email(
        to=to,
        subject="You're invited to join Impala News as an intern",
        html=build_invite_email_html(name, invite_url),
    )


def build_submission_email_html(
    intern_name: str, article_title: str, article_excerpt: str, review_url: str
) -> str:
    excerpt = esc((article_excerpt or "")[:300])
    body = f"""
    <p style="margin:0 0 14px;font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.65;color:#5f5e57;"><strong style="color:#20211c;">{esc(intern_name or 'An intern')}</strong> submitted a new article for review.</p>
    <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="margin:0 0 18px;background:#faf9f6;border:1px solid #e2dfd7;">
      <tr>
        <td style="padding:16px 18px;">
          <p style="margin:0 0 6px;font-family:Arial,Helvetica,sans-serif;font-size:15px;font-weight:700;color:#0b102d;">{esc(article_title or 'New article')}</p>
          {f'<p style="margin:0;font-family:Arial,Helvetica,sans-serif;font-size:13px;line-height:1.6;color:#5f5e57;">{excerpt}</p>' if excerpt else ''}
        </td>
      </tr>
    </table>
    <table role="presentation" cellspacing="0" cellpadding="0" border="0" style="margin:0 0 18px;">
      <tr>
        <td bgcolor="#0b102d" style="background-color:#0b102d;">
          <a href="{esc(review_url)}" style="display:inline-block;padding:13px 24px;font-family:Arial,Helvetica,sans-serif;font-size:14px;font-weight:700;color:#ffffff;text-decoration:none;">Review submission</a>
        </td>
      </tr>
    </table>"""
    return _email_shell("New intern submission for review", body)


async def send_intern_submission_email(
    intern_name: str, article_title: str, article_excerpt: str, review_url: str
) -> None:
    to = os.environ.get("INTERN_REVIEW_EMAIL") or os.environ.get("CONTACT_INBOX") or settings.contact_inbox or "impalanews1@gmail.com"
    await send_email(
        to=to,
        subject=f"New intern submission: {(article_title or 'Article')[:80]}",
        html=build_submission_email_html(intern_name, article_title, article_excerpt, review_url),
    )


__all__ = [
    "INVITE_TTL_DAYS",
    "build_invite_email_html",
    "build_submission_email_html",
    "send_intern_invite_email",
    "send_intern_submission_email",
]
