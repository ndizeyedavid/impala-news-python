"""Sanitisation and validation helpers ported 1:1 from the Express routers."""

from __future__ import annotations

import re
from typing import Any

_TAG_RE = re.compile(r"<[^>]*>")
_C0_RE = re.compile(r"[\u0001-\u001F\u007F]")
_CONTROL_CLEAN_RE = re.compile(r"[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]")
_WS_RE = re.compile(r"\s+")
_EMAIL_COMMENT_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_EMAIL_STRICT_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")
_PHONE_RE = re.compile(r"^\+?[0-9\s().-]{7,20}$")
_DIGITS_RE = re.compile(r"\D")


def _js_string(value: Any) -> str:
    """Approximate JS String(value) for the small set of primitives we receive."""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    return str(value)


def strip_tags(value: Any) -> str:
    return _TAG_RE.sub("", _js_string(value))


def sanitize_plain_text(value: Any) -> str:
    text = strip_tags("" if value is None else value)
    text = text.replace("\u0000", "")
    text = _C0_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text)
    return text.strip()


def clean(value: Any, max_length: int) -> str:
    text = _TAG_RE.sub("", "" if value is None else _js_string(value))
    text = _CONTROL_CLEAN_RE.sub(" ", text)
    return text.strip()[:max_length]


def one_line(value: Any, max_length: int) -> str:
    return _WS_RE.sub(" ", clean(value, max_length))


def is_valid_email_comment(value: str) -> bool:
    return bool(_EMAIL_COMMENT_RE.fullmatch(value.strip()))


def is_valid_phone(value: str) -> bool:
    trimmed = value.strip()
    if not _PHONE_RE.fullmatch(trimmed):
        return False
    digits = _DIGITS_RE.sub("", trimmed)
    return 7 <= len(digits) <= 15


def is_valid_contact(value: str) -> bool:
    return is_valid_email_comment(value) or is_valid_phone(value)


def is_email(value: str) -> bool:
    return bool(_EMAIL_STRICT_RE.fullmatch(value))


def to_array_field(value: Any) -> str | None:
    """Port of advertisements' toArrayField -> compact JSON array string."""
    import json

    if value is None:
        return None
    if isinstance(value, list):
        items = [str(item).strip() for item in value]
    else:
        text = str(value)
        items = [part.strip() for part in re.split(r"\r?\n", text)]
    return json.dumps([item for item in items if item], separators=(",", ":"), ensure_ascii=False)


def normalize_images(images: Any) -> str | None:
    """Port of auctions' normalizeImages -> comma+space joined string or None."""
    if images is None:
        return None
    if isinstance(images, list):
        parts = [str(item).strip() for item in images]
        parts = [part for part in parts if part]
        return ", ".join(parts) if parts else None
    text = str(images).strip()
    return text if text else None


def strip_html(content: str) -> str:
    """Port of the audio route's stripHtml (order-sensitive entity decoding)."""
    text = re.sub(r"<script[\s\S]*?</script>", " ", content or "", flags=re.IGNORECASE)
    text = re.sub(r"<style[\s\S]*?</style>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"&nbsp;", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"&amp;", "&", text, flags=re.IGNORECASE)
    text = re.sub(r"&quot;", '"', text, flags=re.IGNORECASE)
    text = re.sub(r"&#039;|&apos;", "'", text, flags=re.IGNORECASE)
    text = re.sub(r"&lt;", "<", text, flags=re.IGNORECASE)
    text = re.sub(r"&gt;", ">", text, flags=re.IGNORECASE)
    text = _WS_RE.sub(" ", text)
    return text.strip()


__all__ = [
    "clean",
    "is_email",
    "is_valid_contact",
    "is_valid_email_comment",
    "is_valid_phone",
    "normalize_images",
    "one_line",
    "sanitize_plain_text",
    "strip_html",
    "strip_tags",
    "to_array_field",
]
