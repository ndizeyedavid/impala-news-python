"""Unit tests for Express-compatible parsing / sanitisation helpers."""

from __future__ import annotations

from datetime import datetime

import pytest

from app.core.jsutil import (
    escape_html,
    js_number,
    js_parse_int,
    js_truthy,
    parse_js_date,
    prisma_iso,
    slugify,
)
from app.core.security import parse_expires_in
from app.services.text import (
    clean,
    is_email,
    is_valid_contact,
    is_valid_email_comment,
    is_valid_phone,
    normalize_images,
    one_line,
    sanitize_plain_text,
    strip_html,
    to_array_field,
)


def test_js_parse_int_matches_parseInt():
    assert js_parse_int("12abc") == 12
    assert js_parse_int("  -7.9") == -7
    assert js_parse_int("+3") == 3
    assert js_parse_int("abc") is None
    assert js_parse_int("abc", 5) == 5
    assert js_parse_int(None, 20) == 20
    assert js_parse_int(True) is None
    assert js_parse_int(12.9) == 12


def test_js_number_matches_Number():
    assert js_number(None) == 0.0  # Number(null)
    assert js_number(True) == 1.0
    assert js_number("  4.5 ") == 4.5
    assert js_number("") == 0.0
    assert js_number("nope") is None
    assert js_number("nope", 7) == 7


def test_slug_and_escape():
    assert slugify("Hello, World!") == "hello-world"
    assert slugify("  Crème brûlée ") == "cr-me-br-l-e"
    assert slugify("!!!") == ""
    assert escape_html('<a href="x&y">\'</a>') == "&lt;a href=&quot;x&amp;y&quot;&gt;&#39;&lt;/a&gt;"


def test_js_truthy():
    for value in (None, False, 0, ""):
        assert not js_truthy(value)
    for value in (True, 1, "x", "false", [], {}):
        assert js_truthy(value)


def test_dates():
    assert prisma_iso(datetime(2026, 1, 2, 3, 4, 5, 6000)) == "2026-01-02T03:04:05.006Z"
    assert prisma_iso(None) is None
    assert parse_js_date("2026-01-02T03:04:05.000Z") == datetime(2026, 1, 2, 3, 4, 5)
    assert parse_js_date("2026-01-02T03:04:05+02:00") == datetime(2026, 1, 2, 1, 4, 5)
    with pytest.raises(ValueError):
        parse_js_date("not-a-date")
    with pytest.raises(ValueError):
        parse_js_date("")


def test_jwt_duration_parser():
    assert parse_expires_in("7d") == 604800
    assert parse_expires_in("12h") == 43200
    assert parse_expires_in("30m") == 1800
    assert parse_expires_in("45s") == 45
    assert parse_expires_in("2w") == 1209600
    assert parse_expires_in("3600") == 3600
    with pytest.raises(ValueError):
        parse_expires_in("banana")


def test_sanitizers():
    assert sanitize_plain_text("  <b>Hi</b>\u0000 \u0001 there\n ") == "Hi there"
    assert clean("  <script>x</script>Hello\nWorld  ", 100) == "xHello\nWorld"
    assert clean("  abcdef  ", 3) == "abc"
    assert one_line(" a \n  b ", 50) == "a b"
    assert to_array_field([" A ", "", "B"]) == '["A","B"]'
    assert to_array_field("A\n B\r\n") == '["A","B"]'
    assert to_array_field(None) is None
    assert to_array_field("") == "[]"
    assert normalize_images([" a ", "", "b"]) == "a, b"
    assert normalize_images(" a, b ") == "a, b"
    assert normalize_images("   ") is None


def test_validators():
    assert is_valid_email_comment("a@b.c")
    assert not is_valid_email_comment("a@b")
    assert is_valid_phone("+250 788-123-456")
    assert not is_valid_phone("123")
    assert not is_valid_phone("+1234567890123456")
    assert is_valid_contact("a@b.c")
    assert is_valid_contact("0788123456")
    assert not is_valid_contact("nope")
    assert is_email("a@b.co")
    assert not is_email("a@b.c")


def test_strip_html():
    html = (
        "<style>x</style><script>y</script><p>Hello&nbsp;&amp; <b>world</b></p><p>Next &#039;quote&apos;</p>"
    )
    assert strip_html(html) == "Hello & world Next 'quote'"
    assert strip_html("") == ""
