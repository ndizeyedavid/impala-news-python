"""Small helpers that mirror JavaScript coercion / formatting behaviour."""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime
from typing import Any

_INT_PREFIX = re.compile(r"^\s*([+-]?\d+)")
_SLUG_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_LEADING_TRAILING_DASH = re.compile(r"^-|-$")


def js_parse_int(value: Any, default: int | None = None) -> int | None:
    """Mirror Number.parseInt(value, 10); returns ``default`` for NaN."""
    if value is None:
        return default
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    text = str(value)
    match = _INT_PREFIX.match(text)
    if not match:
        return default
    try:
        return int(match.group(1))
    except ValueError:
        return default


def js_number(value: Any, default: float | None = None) -> float | None:
    """Mirror Number(value); returns ``default`` for NaN."""
    if value is None:
        # JS Number(null) === 0 (undefined is represented by not calling this).
        return 0.0
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return default
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if text == "":
            return 0.0
        try:
            if re.fullmatch(r"[+-]?\d+", text):
                return float(int(text))
            number = float(text)
        except ValueError:
            return default
        if math.isnan(number) or math.isinf(number):
            return default
        return number
    return default


def parse_js_date(value: Any) -> datetime:
    """Parse a JS ``new Date(value)``-style value into naive UTC datetime."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, bool):
        raise ValueError("Invalid date")
    elif isinstance(value, (int, float)):
        # JS Date(number) is milliseconds since epoch.
        dt = datetime.fromtimestamp(float(value) / 1000.0, tz=UTC)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("Invalid date")
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(f"Invalid date: {value!r}") from exc
    else:
        raise ValueError("Invalid date")
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC).replace(tzinfo=None)
    return dt


def utcnow() -> datetime:
    """Naive UTC now truncated to millisecond precision (DB is timestamp(3))."""
    now = datetime.now(UTC).replace(tzinfo=None)
    return now.replace(microsecond=(now.microsecond // 1000) * 1000)


def prisma_iso(dt: datetime | None) -> str | None:
    """Serialize a datetime like Prisma: ``YYYY-MM-DDTHH:MM:SS.mmmZ``."""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC).replace(tzinfo=None)
    return f"{dt.strftime('%Y-%m-%dT%H:%M:%S')}.{dt.microsecond // 1000:03d}Z"


def slugify(value: str) -> str:
    slug = _SLUG_NON_ALNUM.sub("-", str(value).lower())
    return _LEADING_TRAILING_DASH.sub("", slug)


def escape_html(value: Any) -> str:
    """Express ``escape-html`` ordering used by finalhandler / /news/:id."""
    text = str(value)
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;")
    )


def js_truthy(value: Any) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, (int, float)) and value == 0:
        return False
    return not (isinstance(value, str) and value == "")


__all__ = [
    "escape_html",
    "js_number",
    "js_parse_int",
    "js_truthy",
    "parse_js_date",
    "prisma_iso",
    "slugify",
    "utcnow",
]
