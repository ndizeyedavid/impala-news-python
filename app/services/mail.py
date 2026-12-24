"""Resend mailer client + recipient loop + contact notification email."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.core.config import settings
from app.services.email_template import build_email, esc, site_base, unsubscribe_url

logger = logging.getLogger("impala.mail")


async def send_email(
    *,
    to: str,
    subject: str,
    html: str,
    headers: dict[str, str] | None = None,
    reply_to: str | None = None,
) -> dict[str, Any]:
    api_key = settings.resend_api_key
    sender = settings.email_from or "Impala News <news@impalanews.com>"
    if not api_key:
        logger.info("[mailer] (no RESEND_API_KEY set) Would send -> to=%s subject=%s", to, subject)
        return {"sent": False, "provider": "console"}
    payload: dict[str, Any] = {"from": sender, "to": to, "subject": subject, "html": html}
    if headers:
        payload["headers"] = headers
    if reply_to:
        payload["reply_to"] = reply_to
    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0)) as client:
        response = await client.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json=payload,
        )
    try:
        data: Any = response.json()
    except Exception:
        data = {}
    if not response.is_success:
        message = data.get("message") if isinstance(data, dict) else None
        raise RuntimeError(message or f"Resend error {response.status_code}")
    return {
        "sent": True,
        "provider": "resend",
        "id": data.get("id") if isinstance(data, dict) else None,
    }


async def deliver_one(email: str, subject: str, html: str) -> None:
    """Deliver a broadcast email to one recipient (raises on failure)."""
    email = str(email)
    unsub = unsubscribe_url(email)
    final_html = html.replace("__UNSUB__", unsub)
    if "__UNSUB__" not in html:
        footer = (
            '<p style="font-family:Arial,Helvetica,sans-serif;font-size:10px;color:#8a8a8a;'
            'margin:0;padding:14px 32px;">You received this because you subscribe to Impala.News.&nbsp;'
            f'<a href="{esc(unsub)}" style="color:#f81539;text-decoration:none;font-weight:700;">'
            "Unsubscribe</a></p></body>"
        )
        final_html = final_html.replace("</body>", footer, 1)
    await send_email(
        to=email,
        subject=subject,
        html=final_html,
        headers={"List-Unsubscribe": f"<{unsub}>"},
    )


async def send_to_list(recipients: list[Any], subject: str, html: str) -> tuple[int, int]:
    """Sequential per-recipient send matching Express' sendToList."""
    sent = 0
    failed = 0
    for recipient in recipients:
        email = recipient.get("email") if isinstance(recipient, dict) else str(recipient)
        email = str(email)
        try:
            await deliver_one(email, subject, html)
            sent += 1
        except Exception as exc:
            failed += 1
            logger.error("Broadcast failed for %s: %s", email, exc)
    return sent, failed


async def notify_contact(msg: dict[str, Any]) -> None:
    inbox = settings.contact_inbox or "impalanews1@gmail.com"
    try:
        name = str(msg.get("name") or "")
        email = str(msg.get("email") or "")
        subject = msg.get("subject") or None
        message = str(msg.get("message") or "")
        body_html = (
            '<p style="margin:0 0 16px 0;"><strong>'
            f"{esc(name)}</strong><br />"
            f'<a href="mailto:{esc(email)}" style="color:#f81539;">{esc(email)}</a></p>\n'
            '<p style="margin:0 0 16px 0;white-space:pre-line;">'
            f"{esc(message)}</p>\n"
            '<p style="margin:0;font-size:13px;color:#77726f;">Reply to this email to answer '
            f"{esc(name)} directly.</p>"
        )
        html = build_email(
            email=inbox,
            preheader=f"{name}: {message[:90]}",
            kicker="Contact form",
            headline=subject or "New message from a reader",
            body_html=body_html,
            cta={"label": "Open messages", "url": f"{site_base()}/admin/messages"},
        )
        await send_email(
            to=inbox,
            reply_to=f"{name} <{email}>",
            subject=f"Contact form: {subject or 'New message'}",
            html=html,
        )
    except Exception as exc:
        logger.error("Contact notification email failed: %s", exc)


__all__ = ["deliver_one", "notify_contact", "send_email", "send_to_list"]
