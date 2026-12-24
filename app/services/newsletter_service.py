"""Newsletter email composition helpers (broadcast, welcome, unsubscribe page)."""

from __future__ import annotations

import re
from typing import Any

from app.services.email_template import (
    build_email,
    esc,
    logo_url,
    site_base,
    style_body,
    unsubscribe_url,
)

_HTTP_URL_RE = re.compile(r"^https?://", re.IGNORECASE)


def _js_string(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


def compose_broadcast(data: dict[str, Any]) -> str:
    raw_kicker = data.get("kicker")
    raw_headline = data.get("headline")
    kicker = _js_string(raw_kicker).strip()
    headline = _js_string(raw_headline).strip()
    subject = data.get("subject")
    body_html = style_body(data.get("bodyHtml"))
    cta_label = data.get("ctaLabel")
    cta_url_raw = _js_string(data.get("ctaUrl")).strip()
    cta = None
    if cta_label and _HTTP_URL_RE.match(cta_url_raw):
        cta = {"label": _js_string(cta_label).strip(), "url": cta_url_raw}
    return build_email(
        email="__UNSUB__",
        # Express uses the untrimmed headline for the preheader; kicker and
        # headline themselves are trimmed for display.
        preheader=raw_headline or subject,
        kicker=kicker,
        headline=headline,
        body_html=body_html,
        cta=cta,
    )


def welcome_email_html(email: str, name: Any) -> str:
    display_name = str(name).strip() if name else "there"
    body = (
        f"<p>Hi {esc(display_name)},</p>\n"
        "<p>Thank you for joining Impala News. From now on our editors will send you the most important "
        "stories from Rwanda and beyond, so you never have to go looking for them.</p>\n"
        "<p>While you wait for the first briefing, today's headlines are one tap away.</p>"
    )
    return build_email(
        email=email,
        preheader="The stories that matter in Rwanda, in your inbox.",
        kicker="Welcome",
        headline="You're on the list.",
        body_html=style_body(body),
        cta={"label": "Read today's news", "url": site_base()},
    )


def welcome_subject() -> str:
    return "Welcome to Impala News: you're on the list"


def unsubscribe_html() -> str:
    logo = esc(logo_url())
    site = esc(site_base())
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>Unsubscribed</title></head>\n"
        '<body style="margin:0;font-family:Arial,Helvetica,sans-serif;background:#f4f3f1;color:#33302f;'
        "display:flex;align-items:center;justify-content:center;min-height:100vh;text-align:center;"
        'padding:24px;box-sizing:border-box;">\n'
        '  <div style="background:#ffffff;border:1px solid #e8e6e3;border-top:4px solid #f81539;'
        'border-radius:10px;padding:36px 28px;max-width:440px;">\n'
        f'    <img src="{logo}" width="132" height="68" alt="Impala News" '
        'style="display:block;margin:0 auto 20px auto;" />\n'
        '    <h1 style="font-size:26px;color:#0b0f33;margin:0 0 12px 0;">You\'re unsubscribed.</h1>\n'
        '    <p style="color:#77726f;font-size:15px;line-height:1.6;margin:0;">We\'re sorry to see you go. '
        "If this was a mistake, you can subscribe again anytime at "
        f'<a href="{site}" style="color:#f81539;">impalanews.com</a>.</p>\n'
        "  </div>\n"
        "</body></html>"
    )


def unsubscribe_headers(email: str) -> dict[str, str]:
    return {"List-Unsubscribe": f"<{unsubscribe_url(email)}>"}


__all__ = [
    "compose_broadcast",
    "unsubscribe_headers",
    "unsubscribe_html",
    "welcome_email_html",
    "welcome_subject",
]
