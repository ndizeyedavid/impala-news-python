"""Tests for app.services.email_template (port of backend/src/lib/emailTemplate.js).

Two layers:

* plain unit tests for the helpers and the rendered HTML structure;
* cross-checks that invoke ``node`` on the original JS module and require the
  Python output to be byte-identical to the JS output (skipped when ``node``
  or the Express backend folder is not available).
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

# Allow `uv run pytest` from the project root without an installed package/conftest.
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.services import email_template as et
from app.services.email_template import (
    api_base,
    build_email,
    button,
    digest_body,
    esc,
    lead_story,
    logo_url,
    site_base,
    story_row,
    style_body,
    unsubscribe_url,
)

# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("PUBLIC_SITE_BASE", "PUBLIC_API_BASE", "EMAIL_LOGO_URL"):
        monkeypatch.delenv(key, raising=False)


FIXED_INSTANT = "2026-12-24T10:00:00+02:00"
FIXED_TODAY = "Thursday, 24 December 2026"


@pytest.fixture
def fixed_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(et, "_today_label", lambda: FIXED_TODAY)
    monkeypatch.setattr(et, "_current_year", lambda: 2026)


# --------------------------------------------------------------------------
# Cross-check helper: run the original JS module under node
# --------------------------------------------------------------------------

NODE = shutil.which("node")
EMAIL_JS = Path(__file__).resolve().parents[2] / "backend" / "src" / "lib" / "emailTemplate.js"
requires_node = pytest.mark.skipif(
    NODE is None or not EMAIL_JS.exists(),
    reason="node and backend/src/lib/emailTemplate.js are needed for JS parity",
)


def _run_js(fn: str, *args: Any, fixed_date: str | None = None) -> str:
    """Call ``export function fn(...args)`` in emailTemplate.js and return stdout.

    The subprocess inherits ``os.environ`` so monkeypatched PUBLIC_* env vars
    are seen by the JS module too. ``fixed_date`` swaps the global ``Date`` so
    ``new Date()`` / ``new Date().getFullYear()`` are deterministic.
    """
    assert NODE is not None
    shim = ""
    if fixed_date is not None:
        shim = (
            f"const __FIXED = new Date({json.dumps(fixed_date)});\n"
            "const __RealDate = Date;\n"
            "globalThis.Date = class extends __RealDate {\n"
            "  constructor(...a) {\n"
            "    if (a.length === 0) super(__FIXED.getTime());\n"
            "    else super(...a);\n"
            "  }\n"
            "  static now() { return __FIXED.getTime(); }\n"
            "};\n"
        )
    script = (
        shim
        + f"import * as tpl from {json.dumps(EMAIL_JS.as_uri())};\n"
        + 'let raw = "";\n'
        + "for await (const c of process.stdin) raw += c;\n"
        + "const req = JSON.parse(raw);\n"
        + "process.stdout.write(String(tpl[req.fn](...req.args)));\n"
    )
    res = subprocess.run(
        [NODE, "--input-type=module", "-e", script],
        input=json.dumps({"fn": fn, "args": list(args)}).encode("utf-8"),
        capture_output=True,
        check=True,
    )
    return res.stdout.decode("utf-8")


# --------------------------------------------------------------------------
# Environment-driven helpers
# --------------------------------------------------------------------------


def test_site_base_default() -> None:
    assert site_base() == "https://impalanews.com"


def test_site_base_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUBLIC_SITE_BASE", "https://news.example.org")
    assert site_base() == "https://news.example.org"


def test_site_base_strips_exactly_one_trailing_slash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PUBLIC_SITE_BASE", "https://news.example.org/")
    assert site_base() == "https://news.example.org"
    monkeypatch.setenv("PUBLIC_SITE_BASE", "https://news.example.org///")
    assert site_base() == "https://news.example.org//"


def test_site_base_empty_env_falls_back_to_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PUBLIC_SITE_BASE", "")
    assert site_base() == "https://impalanews.com"


def test_api_base_default() -> None:
    assert api_base() == "https://impala-backend-1.onrender.com"


def test_api_base_env_override_and_slash(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUBLIC_API_BASE", "https://api.example.org/")
    assert api_base() == "https://api.example.org"
    monkeypatch.setenv("PUBLIC_API_BASE", "https://api.example.org//")
    assert api_base() == "https://api.example.org/"
    monkeypatch.setenv("PUBLIC_API_BASE", "")
    assert api_base() == "https://impala-backend-1.onrender.com"


def test_logo_url_default_follows_api_base(monkeypatch: pytest.MonkeyPatch) -> None:
    assert logo_url() == ("https://impala-backend-1.onrender.com/static/email-logo.png")
    monkeypatch.setenv("PUBLIC_API_BASE", "https://api.example.org/")
    assert logo_url() == "https://api.example.org/static/email-logo.png"


def test_logo_url_override_and_blank_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EMAIL_LOGO_URL", "https://cdn.example.org/logo.png")
    assert logo_url() == "https://cdn.example.org/logo.png"
    monkeypatch.setenv("EMAIL_LOGO_URL", "")
    assert logo_url() == ("https://impala-backend-1.onrender.com/static/email-logo.png")


def test_env_is_read_at_call_time(monkeypatch: pytest.MonkeyPatch) -> None:
    first = site_base()
    monkeypatch.setenv("PUBLIC_SITE_BASE", "https://one.example.org/")
    second = site_base()
    monkeypatch.setenv("PUBLIC_SITE_BASE", "https://two.example.org/")
    third = site_base()
    assert (first, second, third) == (
        "https://impalanews.com",
        "https://one.example.org",
        "https://two.example.org",
    )


@requires_node
def test_env_helpers_match_js(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUBLIC_SITE_BASE", "https://site.example.org///")
    monkeypatch.setenv("PUBLIC_API_BASE", "https://api.example.org/")
    monkeypatch.setenv("EMAIL_LOGO_URL", "")
    assert site_base() == _run_js("siteBase")
    assert api_base() == _run_js("apiBase")
    assert logo_url() == _run_js("logoUrl")
    monkeypatch.setenv("EMAIL_LOGO_URL", "https://cdn.example.org/x.png?y=1&z=2")
    assert logo_url() == _run_js("logoUrl")


# --------------------------------------------------------------------------
# esc
# --------------------------------------------------------------------------


def test_esc_basic() -> None:
    assert esc("") == ""
    assert esc(None) == ""
    assert esc("plain text") == "plain text"
    assert esc("""<a href="x" title='y'>&</a>""") == (
        "&lt;a href=&quot;x&quot; title=&#039;y&#039;&gt;&amp;&lt;/a&gt;"
    )


def test_esc_ampersand_first_so_existing_entities_double_escape() -> None:
    assert esc("&amp; &lt;") == "&amp;amp; &amp;lt;"


def test_esc_non_strings() -> None:
    assert esc(0) == "0"
    assert esc(123) == "123"
    assert esc(True) == "true"
    assert esc(False) == "false"


@requires_node
@pytest.mark.parametrize(
    "value",
    [
        "",
        "plain",
        """<a href="x" title='y'>&</a>""",
        "&amp; &lt; &#039;",
        "café — 日本語 😀",
        "line1\nline2\t<tab>",
    ],
)
def test_esc_matches_js(value: str) -> None:
    assert esc(value) == _run_js("esc", value)


# --------------------------------------------------------------------------
# unsubscribe_url
# --------------------------------------------------------------------------


def test_unsubscribe_url_default_api() -> None:
    assert unsubscribe_url("reader@example.com") == (
        "https://impala-backend-1.onrender.com/api/newsletter/unsubscribe?email=reader%40example.com"
    )


def test_unsubscribe_url_unsub_token_is_returned_as_is() -> None:
    assert unsubscribe_url("__UNSUB__") == "__UNSUB__"


def test_unsubscribe_url_encodes_like_encode_uri_component() -> None:
    # Unreserved in JS encodeURIComponent: A-Z a-z 0-9 - _ . ! ~ * ' ( )
    assert unsubscribe_url("a b!*'()~-_.@é&/?").endswith("?email=a%20b!*'()~-_.%40%C3%A9%26%2F%3F")
    assert unsubscribe_url("john+tag@example.com").endswith("?email=john%2Btag%40example.com")


def test_unsubscribe_url_uses_api_base(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUBLIC_API_BASE", "https://api.example.org/")
    assert unsubscribe_url("x@y.z") == ("https://api.example.org/api/newsletter/unsubscribe?email=x%40y.z")


@requires_node
@pytest.mark.parametrize(
    "email",
    [
        "reader@example.com",
        "__UNSUB__",
        "a b!*'()~-_.@é&/?",
        "john+tag@example.com",
        "UPPER.lower@Sub.Domain.co.rw",
        "emoji😀@example.com",
        "",
    ],
)
def test_unsubscribe_url_matches_js(monkeypatch: pytest.MonkeyPatch, email: str) -> None:
    monkeypatch.setenv("PUBLIC_API_BASE", "https://api.example.org/")
    assert unsubscribe_url(email) == _run_js("unsubscribeUrl", email)


# --------------------------------------------------------------------------
# button
# --------------------------------------------------------------------------


def test_button_exact_markup() -> None:
    assert button("Read <more>", 'https://impalanews.com/a?b=1&c="2"') == (
        '\n<table role="presentation" cellspacing="0" cellpadding="0" border="0" style="margin:8px 0 4px 0;">\n'
        "  <tr>\n"
        '    <td align="center" bgcolor="#f81539" style="background:#f81539;border-radius:6px;">\n'
        '      <a href="https://impalanews.com/a?b=1&amp;c=&quot;2&quot;" target="_blank" '
        'style="display:inline-block;padding:13px 26px;font-family:Arial,Helvetica,sans-serif;'
        'font-size:14px;font-weight:bold;color:#ffffff;text-decoration:none;border-radius:6px;">'
        "Read &lt;more&gt;</a>\n"
        "    </td>\n"
        "  </tr>\n"
        "</table>"
    )


def test_button_starts_with_newline() -> None:
    out = button("Go", "https://x.y")
    assert out.startswith("\n<table ")
    assert out.endswith("</table>")
    assert not out.endswith("\n")


@requires_node
@pytest.mark.parametrize(
    ("label", "url"),
    [
        ("Go", "https://x.y"),
        ("Read <more> & 'stuff'", 'https://x.y/?a=1&b="2"'),
        ("", ""),
        ("Lire la suite →", "https://impalanews.com/article/caf%C3%A9"),
    ],
)
def test_button_matches_js(label: str, url: str) -> None:
    assert button(label, url) == _run_js("button", label, url)


# --------------------------------------------------------------------------
# style_body
# --------------------------------------------------------------------------


def test_style_body_empty_inputs() -> None:
    assert style_body("") == ""
    assert style_body(None) == ""


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("<p>Hello</p>", '<p style="margin:0 0 16px 0;">Hello</p>'),
        (
            "<h1>T</h1>",
            '<h1 style="margin:26px 0 10px 0;font-size:24px;line-height:1.25;color:#0b0f33;font-weight:bold;">T</h1>',
        ),
        (
            "<h2>T</h2>",
            '<h2 style="margin:24px 0 10px 0;font-size:20px;line-height:1.3;color:#0b0f33;font-weight:bold;">T</h2>',
        ),
        (
            "<h3>T</h3>",
            '<h3 style="margin:20px 0 6px 0;font-size:17px;line-height:1.35;color:#0b0f33;font-weight:bold;">T</h3>',
        ),
        (
            '<a href="https://e.com/?a=1&b=2">l</a>',
            '<a href="https://e.com/?a=1&b=2" style="color:#f81539;text-decoration:underline;">l</a>',
        ),
        (
            '<img src="a.png">',
            '<img src="a.png" style="display:block;max-width:100%;height:auto;border:0;border-radius:8px;margin:8px auto;">',
        ),
        (
            '<blockquote cite="x">q</blockquote>',
            '<blockquote cite="x" style="margin:0 0 16px 0;padding:4px 0 4px 16px;border-left:3px solid #f81539;color:#555555;font-style:italic;">q</blockquote>',
        ),
        (
            "<ul><li>a</li></ul>",
            '<ul style="margin:0 0 16px 0;padding-left:22px;"><li style="margin:0 0 6px 0;">a</li></ul>',
        ),
        (
            "<ol><li>b</li></ol>",
            '<ol style="margin:0 0 16px 0;padding-left:22px;"><li style="margin:0 0 6px 0;">b</li></ol>',
        ),
    ],
)
def test_style_body_inlines_each_supported_tag(raw: str, expected: str) -> None:
    assert style_body(raw) == expected


def test_style_body_preserves_existing_attrs_and_adds_style() -> None:
    assert style_body('<p class="lead" id="1">x</p>') == (
        '<p class="lead" id="1" style="margin:0 0 16px 0;">x</p>'
    )


@pytest.mark.parametrize(
    "raw",
    [
        '<p style="color:red">x</p>',
        '<p class="x" STYLE="color:red">x</p>',
        '<a href="x" style = "color:blue">y</a>',
        "<p style='color:red'>x</p>",
        '<h2 class="a" Style="a:b">x</h2>',
    ],
)
def test_style_body_leaves_tags_with_style_untouched(raw: str) -> None:
    assert style_body(raw) == raw


def test_style_body_data_style_attr_does_not_count_as_style() -> None:
    assert style_body('<a href="x" data-style="y">z</a>') == (
        '<a href="x" data-style="y" style="color:#f81539;text-decoration:underline;">z</a>'
    )


def test_style_body_self_closing_img_keeps_space_before_style() -> None:
    # JS strips the trailing "/" but leaves the space in front of it
    assert style_body('<img src="a.png" />') == (
        '<img src="a.png"  style="display:block;max-width:100%;height:auto;border:0;border-radius:8px;margin:8px auto;">'
    )
    assert style_body('<img src="a.png"/>') == (
        '<img src="a.png" style="display:block;max-width:100%;height:auto;border:0;border-radius:8px;margin:8px auto;">'
    )
    assert style_body("<p />") == '<p  style="margin:0 0 16px 0;">'


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            '<p class="ql-align-center">x</p>',
            '<p class="ql-align-center" style="margin:0 0 16px 0;text-align:center;">x</p>',
        ),
        (
            '<p class="ql-align-right">x</p>',
            '<p class="ql-align-right" style="margin:0 0 16px 0;text-align:right;">x</p>',
        ),
        (
            '<p class="ql-align-justify">x</p>',
            '<p class="ql-align-justify" style="margin:0 0 16px 0;text-align:justify;">x</p>',
        ),
        (
            '<P CLASS="ql-align-CENTER">x</P>',
            '<P CLASS="ql-align-CENTER" style="margin:0 0 16px 0;text-align:center;">x</P>',
        ),
        (
            '<p class="ql-align-right ql-align-center">x</p>',
            '<p class="ql-align-right ql-align-center" style="margin:0 0 16px 0;text-align:right;">x</p>',
        ),
        (
            '<p class="ql-align-left">x</p>',
            '<p class="ql-align-left" style="margin:0 0 16px 0;">x</p>',
        ),
    ],
)
def test_style_body_quill_alignment_classes(raw: str, expected: str) -> None:
    assert style_body(raw) == expected


def test_style_body_strips_script_and_style_blocks() -> None:
    raw = '<p>a</p><script>alert(1)</script><STYLE type="text/css">\n.x { color: red; }\n</STYLE><p>b</p>'
    assert style_body(raw) == ('<p style="margin:0 0 16px 0;">a</p><p style="margin:0 0 16px 0;">b</p>')


def test_style_body_strips_multiline_script_and_style() -> None:
    raw = (
        '<p>keep</p>\n<script type="text/javascript">\n'
        "  if (a < b && c > d) { console.log('<p>'); }\n"
        "</script>\n<style>\n  p { color: red; }\n</style>\n<p>also</p>"
    )
    assert style_body(raw) == (
        '<p style="margin:0 0 16px 0;">keep</p>\n\n\n<p style="margin:0 0 16px 0;">also</p>'
    )


def test_style_body_leaves_other_tags_alone() -> None:
    raw = "<div><span>hi</span><strong>x</strong></div><table><tr><td>c</td></tr></table>"
    assert style_body(raw) == raw


def test_style_body_iframe_becomes_styled_link() -> None:
    # The iframe is turned into <p><a>...</a></p>, and because that replacement
    # runs before tag styling, those new p/a tags then receive inline styles.
    raw = '<iframe src="https://www.youtube.com/embed/dQw4w9WgXcQ"></iframe>'
    expected = (
        '<p style="margin:0 0 16px 0;">'
        '<a href="https://www.youtube.com/watch?v=dQw4w9WgXcQ" '
        'style="color:#f81539;text-decoration:underline;">Watch the video</a>'
        "</p>"
    )
    assert style_body(raw) == expected


def test_style_body_youtube_iframe_with_attrs_and_query() -> None:
    raw = (
        '<p>Intro</p><iframe width="560" height="315" '
        'src="https://www.youtube.com/embed/dQw4w9WgXcQ?si=abc" '
        'frameborder="0"></iframe>\n<p>Outro</p>'
    )
    assert style_body(raw) == (
        '<p style="margin:0 0 16px 0;">Intro</p>'
        '<p style="margin:0 0 16px 0;">'
        '<a href="https://www.youtube.com/watch?v=dQw4w9WgXcQ" '
        'style="color:#f81539;text-decoration:underline;">Watch the video</a>'
        "</p>\n"
        '<p style="margin:0 0 16px 0;">Outro</p>'
    )


def test_style_body_non_youtube_iframe_links_to_src() -> None:
    raw = '<iframe src="https://example.com/watch?a=1&b=2">\n  </iframe>'
    assert style_body(raw) == (
        '<p style="margin:0 0 16px 0;">'
        '<a href="https://example.com/watch?a=1&amp;b=2" '
        'style="color:#f81539;text-decoration:underline;">Watch the video</a>'
        "</p>"
    )


def test_style_body_youtube_id_shorter_than_six_chars_uses_raw_src() -> None:
    raw = '<iframe src="https://www.youtube.com/embed/abc"></iframe>'
    assert style_body(raw) == (
        '<p style="margin:0 0 16px 0;">'
        '<a href="https://www.youtube.com/embed/abc" '
        'style="color:#f81539;text-decoration:underline;">Watch the video</a>'
        "</p>"
    )


def test_style_body_youtube_id_with_dash_and_underscore() -> None:
    raw = '<iframe src="https://www.youtube.com/embed/a-B_c9?x=1"></iframe>'
    assert 'href="https://www.youtube.com/watch?v=a-B_c9"' in style_body(raw)


def test_style_body_iframe_requires_double_quoted_src() -> None:
    raw = "<iframe src=https://example.com/x></iframe>"
    assert style_body(raw) == raw


def test_style_body_iframe_requires_closing_tag_after_whitespace_only() -> None:
    raw = '<iframe src="https://example.com/x"><p>fallback</p></iframe>'
    assert style_body(raw) == (
        '<iframe src="https://example.com/x"><p style="margin:0 0 16px 0;">fallback</p></iframe>'
    )


def test_style_body_multiline_open_tag() -> None:
    assert style_body('<p\n class="x">multi</p>') == ('<p\n class="x" style="margin:0 0 16px 0;">multi</p>')


STYLE_BODY_JS_CASES = [
    "",
    "<p>Hello</p>",
    '<p class="lead">Hello <strong>world</strong></p>',
    '<p class="ql-align-center">Centered</p>',
    '<p class="ql-align-right">Right</p>',
    '<p class="ql-align-justify">Justified</p>',
    '<P CLASS="ql-align-CENTER">Upper</P>',
    '<p style="color:red">already styled</p>',
    "<p style='color:red'>single quoted style</p>",
    '<p style = "color:red">spaced style</p>',
    '<p data-x="1" style="a:b">attr then style</p>',
    '<a href="https://e.com/?a=1&b=2" data-style="x">link</a>',
    '<img src="a.png" />',
    '<img src="a.png"/>',
    "<p />",
    '<p\n class="x">multi</p>',
    (
        "<h1>Title</h1><h2>Sub</h2><h3>Small</h3>"
        '<p>Para <a href="https://e.com">link</a></p>'
        '<img src="https://e.com/a.png" alt="x">'
        "<blockquote>Quote</blockquote>"
        "<ul><li>one</li><li>two</li></ul><ol><li>first</li></ol>"
    ),
    "<p>a</p><script>alert(1)</script><STYLE>.x { color: red; }</STYLE><p>b</p>",
    '<p>a</p><script type="text/javascript">\nif (a < b) { x(); }\n</script><p>b</p>',
    '<iframe src="https://www.youtube.com/embed/dQw4w9WgXcQ"></iframe>',
    (
        '<p>Intro</p><iframe width="560" height="315" '
        'src="https://www.youtube.com/embed/dQw4w9WgXcQ?si=abc" '
        'frameborder="0"></iframe>\n<p>Outro</p>'
    ),
    '<iframe src="https://www.youtube.com/embed/abc"></iframe>',
    '<iframe src="https://player.vimeo.com/video/123"></iframe>',
    '<iframe src="https://example.com/watch?a=1&b=2">\n  </iframe>',
    '<iframe src="https://example.com/watch?a=1&b=2"></iframe >',
    "<iframe src=https://example.com/x></iframe>",
    '<iframe src="https://example.com/x"><p>fallback</p></iframe>',
    '<iframe data-src="https://example.com/x" src="https://www.youtube.com/embed/abcdefgh"></iframe>',
    '<iframe src="https://www.youtube.com/embed/a-B_c9?x=1"></iframe>',
    "<div><span>hi</span><strong>x</strong></div>",
    '<p class="a">1</p><p style="a:b">2</p><p>3</p>',
    "plain text & entities &amp; <br> <hr/>",
    "<a href='x'>single</a>",
    '<p></p><p >space</p><p\tclass="t">tab</p>',
]


@requires_node
@pytest.mark.parametrize("raw", STYLE_BODY_JS_CASES)
def test_style_body_matches_js(raw: str) -> None:
    assert style_body(raw) == _run_js("styleBody", raw)


# --------------------------------------------------------------------------
# Date helpers
# --------------------------------------------------------------------------


KIGALI = et._KIGALI


def test_kigali_is_utc_plus_two_all_year() -> None:
    january = datetime(2026, 1, 15, 12, 0, tzinfo=KIGALI)
    july = datetime(2026, 7, 15, 12, 0, tzinfo=KIGALI)
    assert january.utcoffset() == timedelta(hours=2)
    assert july.utcoffset() == timedelta(hours=2)


@pytest.mark.parametrize(
    ("date", "expected"),
    [
        (datetime(2026, 12, 21, 10, 0, tzinfo=KIGALI), "Monday, 21 December 2026"),
        (datetime(2026, 12, 22, 10, 0, tzinfo=KIGALI), "Tuesday, 22 December 2026"),
        (
            datetime(2026, 12, 23, 10, 0, tzinfo=KIGALI),
            "Wednesday, 23 December 2026",
        ),
        (
            datetime(2026, 12, 24, 10, 0, tzinfo=KIGALI),
            "Thursday, 24 December 2026",
        ),
        (datetime(2026, 12, 25, 10, 0, tzinfo=KIGALI), "Friday, 25 December 2026"),
        (
            datetime(2026, 12, 26, 10, 0, tzinfo=KIGALI),
            "Saturday, 26 December 2026",
        ),
        (datetime(2026, 12, 27, 10, 0, tzinfo=KIGALI), "Sunday, 27 December 2026"),
    ],
)
def test_format_date_weekdays(date: datetime, expected: str) -> None:
    assert et._format_date(date) == expected


@pytest.mark.parametrize(
    ("date", "expected"),
    [
        (datetime(2026, 1, 15, 0, 0, tzinfo=KIGALI), "Thursday, 15 January 2026"),
        (datetime(2026, 2, 1, 0, 0, tzinfo=KIGALI), "Sunday, 1 February 2026"),
        (datetime(2026, 3, 3, 0, 0, tzinfo=KIGALI), "Tuesday, 3 March 2026"),
        (datetime(2026, 4, 30, 0, 0, tzinfo=KIGALI), "Thursday, 30 April 2026"),
        (datetime(2026, 5, 31, 0, 0, tzinfo=KIGALI), "Sunday, 31 May 2026"),
        (datetime(2026, 6, 15, 0, 0, tzinfo=KIGALI), "Monday, 15 June 2026"),
        (datetime(2026, 7, 4, 0, 0, tzinfo=KIGALI), "Saturday, 4 July 2026"),
        (datetime(2026, 8, 9, 0, 0, tzinfo=KIGALI), "Sunday, 9 August 2026"),
        (
            datetime(2026, 9, 10, 0, 0, tzinfo=KIGALI),
            "Thursday, 10 September 2026",
        ),
        (datetime(2026, 10, 11, 0, 0, tzinfo=KIGALI), "Sunday, 11 October 2026"),
        (
            datetime(2026, 11, 12, 0, 0, tzinfo=KIGALI),
            "Thursday, 12 November 2026",
        ),
        (datetime(2026, 12, 1, 0, 0, tzinfo=KIGALI), "Tuesday, 1 December 2026"),
    ],
)
def test_format_date_months(date: datetime, expected: str) -> None:
    assert et._format_date(date) == expected


def test_format_date_single_digit_day_has_no_leading_zero() -> None:
    assert et._format_date(datetime(2026, 2, 5, 9, 0, tzinfo=KIGALI)) == ("Thursday, 5 February 2026")


def test_format_date_converts_to_kigali_day() -> None:
    # 22:30 UTC on 24 Dec is already 00:30 on 25 Dec in Kigali (UTC+2)
    utc_evening = datetime(2026, 12, 24, 22, 30, tzinfo=UTC)
    assert et._format_date(utc_evening.astimezone(KIGALI)) == ("Friday, 25 December 2026")
    # 21:59 UTC is still 23:59 on the 24th in Kigali
    utc_late = datetime(2026, 12, 24, 21, 59, tzinfo=UTC)
    assert et._format_date(utc_late.astimezone(KIGALI)) == ("Thursday, 24 December 2026")


def test_today_label_uses_kigali_now() -> None:
    before = datetime.now(KIGALI)
    label = et._today_label()
    after = datetime.now(KIGALI)
    assert label in {et._format_date(before), et._format_date(after)}


@requires_node
def test_today_label_matches_node_live() -> None:
    # Calls JS Date.now() in the same timezone with the en-GB options.
    res = subprocess.run(
        [
            NODE,
            "-e",
            (
                "process.stdout.write(new Date().toLocaleDateString('en-GB',"
                "{weekday:'long',day:'numeric',month:'long',year:'numeric',"
                "timeZone:'Africa/Kigali'}))"
            ),
        ],
        capture_output=True,
        check=True,
    )
    js_today = res.stdout.decode("utf-8")
    py_today = et._today_label()
    if py_today != js_today:
        # Only possible if Kigali midnight passed between the two calls
        py_today = et._today_label()
    assert py_today == js_today


# --------------------------------------------------------------------------
# build_email
# --------------------------------------------------------------------------

FULL_KWARGS: dict[str, Any] = {
    "email": "reader@example.com",
    "preheader": "Today's briefing: <top stories> & more",
    "kicker": "Daily digest",
    "headline": 'Rwanda & the world: "2026" <outlook>',
    "body_html": '<p style="margin:0 0 16px 0;">Hello & welcome.</p>',
    "cta": {"label": "Read more", "url": "https://impalanews.com/digest?a=1&b=2"},
}


def test_build_email_full_contains_all_parts(fixed_clock: None) -> None:
    html = build_email(**FULL_KWARGS)
    assert html.startswith(
        '<!doctype html>\n<html lang="en" xmlns:o="urn:schemas-microsoft-com:office:office">\n'
    )
    assert html.endswith("</html>")
    assert "\r" not in html
    # title + hidden preheader are escaped
    assert "<title>Rwanda &amp; the world: &quot;2026&quot; &lt;outlook&gt;</title>" in html
    assert 'color:#f4f3f1;">Today&#039;s briefing: &lt;top stories&gt; &amp; more</span>' in html
    # masthead
    assert '<a href="https://impalanews.com" target="_blank" style="text-decoration:none;">' in html
    assert 'src="https://impala-backend-1.onrender.com/static/email-logo.png"' in html
    assert "The Rwanda Briefing</span><br />" in html
    assert f"                    {FIXED_TODAY}\n" in html
    # kicker + headline row with tighter body padding
    assert "Daily digest</p>" in html
    assert (
        '<h1 class="headline" style="margin:0;font-family:Arial,Helvetica,sans-serif;'
        "font-size:28px;line-height:1.2;color:#0b0f33;font-weight:bold;"
        'letter-spacing:-0.3px;">Rwanda &amp; the world: &quot;2026&quot; &lt;outlook&gt;</h1>'
    ) in html
    assert '<td class="pad" style="padding:18px 32px 32px 32px;">' in html
    # body html is inserted raw, CTA rendered as button
    assert FULL_KWARGS["body_html"] in html
    assert button("Read more", "https://impalanews.com/digest?a=1&b=2") in html
    # footer
    assert (
        'href="https://impala-backend-1.onrender.com/api/newsletter/unsubscribe'
        '?email=reader%40example.com"' in html
    )
    assert "Impala News, Bugesera, Eastern Province, Rwanda.<br />" in html
    assert "&copy; 2026 Impala News. All rights reserved." in html


def test_build_email_headline_only(fixed_clock: None) -> None:
    html = build_email(
        email="a@b.c",
        preheader="",
        kicker=None,
        headline="Only a headline",
        body_html="<p>Body</p>",
        cta=None,
    )
    # preheader falls back to headline; title uses headline
    assert 'color:#f4f3f1;">Only a headline</span>' in html
    assert "<title>Only a headline</title>" in html
    assert '<td class="pad" style="padding:18px 32px 32px 32px;">' in html
    # no kicker paragraph, but the headline row exists
    assert "letter-spacing:.16em" not in html
    assert '<h1 class="headline"' in html
    # no CTA button
    assert "margin:8px 0 4px 0;" not in html


def test_build_email_kicker_only(fixed_clock: None) -> None:
    html = build_email(
        email="a@b.c",
        preheader="Pre",
        kicker="Kicker",
        headline="",
        body_html="",
    )
    assert "<title>Impala News</title>" in html
    assert "Kicker</p>" in html
    assert '<h1 class="headline"' not in html
    assert '<td class="pad" style="padding:18px 32px 32px 32px;">' in html
    assert 'color:#f4f3f1;">Pre</span>' in html


def test_build_email_without_kicker_and_headline(fixed_clock: None) -> None:
    html = build_email(email="a@b.c")
    assert "<title>Impala News</title>" in html
    # preheader falls back to "" when both preheader and headline are empty
    assert 'line-height:1px;color:#f4f3f1;"></span>' in html
    assert '<td class="pad" style="padding:32px 32px 32px 32px;">' in html
    assert "letter-spacing:.16em" not in html
    assert '<h1 class="headline"' not in html
    # the kicker+headline comment is still there, followed by a blank indented line
    assert "          <!-- Kicker + headline -->\n          \n\n          <!-- Body -->" in html
    # no CTA
    assert "margin:8px 0 4px 0;" not in html
    # body html defaults to empty: whitespace-only line between the div tags
    assert 'color:#33302f;">\n                \n                \n              </div>' in html


def test_build_email_preheader_falls_back_to_headline(fixed_clock: None) -> None:
    html = build_email(email="a@b.c", preheader="", headline="Fallback title")
    assert 'color:#f4f3f1;">Fallback title</span>' in html
    html2 = build_email(email="a@b.c", preheader=None, headline="Fallback title")
    assert html2 == html


def test_build_email_preheader_is_used_without_headline(fixed_clock: None) -> None:
    html = build_email(email="a@b.c", preheader="Sneak peek", headline="")
    assert 'color:#f4f3f1;">Sneak peek</span>' in html


@pytest.mark.parametrize(
    "cta",
    [
        None,
        {},
        {"label": "", "url": "https://x.y"},
        {"label": "Go", "url": ""},
        {"label": None, "url": None},
        {"url": "https://x.y"},
        {"label": "Go"},
    ],
)
def test_build_email_cta_requires_truthy_label_and_url(fixed_clock: None, cta: Any) -> None:
    html = build_email(email="a@b.c", headline="H", cta=cta)
    assert "margin:8px 0 4px 0;" not in html


def test_build_email_cta_accepts_attribute_object(fixed_clock: None) -> None:
    cta = SimpleNamespace(label="Open", url="https://impalanews.com/open")
    html = build_email(email="a@b.c", headline="H", cta=cta)
    assert button("Open", "https://impalanews.com/open") in html


def test_build_email_unsubscribe_token_passthrough(fixed_clock: None) -> None:
    html = build_email(email="__UNSUB__", headline="H")
    assert '<a href="__UNSUB__" style="color:#f81539;text-decoration:underline;">Unsubscribe</a>' in html


def test_build_email_escapes_email_and_uses_custom_env(
    monkeypatch: pytest.MonkeyPatch, fixed_clock: None
) -> None:
    monkeypatch.setenv("PUBLIC_SITE_BASE", "https://news.example.org/")
    monkeypatch.setenv("PUBLIC_API_BASE", "https://api.example.org/")
    monkeypatch.setenv("EMAIL_LOGO_URL", "https://cdn.example.org/logo.png?a=1&b=2")
    html = build_email(email='a"b@example.com', headline="H")
    assert '<a href="https://news.example.org" target="_blank" style="text-decoration:none;">' in html
    assert 'src="https://cdn.example.org/logo.png?a=1&amp;b=2"' in html
    assert "https://api.example.org/api/newsletter/unsubscribe?email=a%22b%40example.com" in html
    # site base appears twice (masthead link + footer link)
    assert html.count('href="https://news.example.org"') == 2


def test_build_email_uses_clock_at_call_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(et, "_today_label", lambda: "Thursday, 24 December 2026")
    monkeypatch.setattr(et, "_current_year", lambda: 2026)
    first = build_email(email="a@b.c", headline="H")
    monkeypatch.setattr(et, "_today_label", lambda: "Friday, 25 December 2026")
    monkeypatch.setattr(et, "_current_year", lambda: 2027)
    second = build_email(email="a@b.c", headline="H")
    assert "Thursday, 24 December 2026" in first
    assert "&copy; 2026 " in first
    assert "Friday, 25 December 2026" in second
    assert "&copy; 2027 " in second
    assert "Thursday, 24 December 2026" not in second


BUILD_EMAIL_JS_COMBOS: list[dict[str, Any]] = [
    FULL_KWARGS,
    {
        "email": "a@b.c",
        "preheader": "P",
        "kicker": "K",
        "headline": "H",
        "body_html": "<p>Body</p>",
        "cta": {"label": "Go", "url": "https://x.y"},
    },
    {
        "email": "a+b c@d.é",
        "preheader": "",
        "kicker": "",
        "headline": "",
        "body_html": "",
        "cta": None,
    },
    {
        "email": "__UNSUB__",
        "preheader": None,
        "kicker": None,
        "headline": "Only headline & <x>",
        "body_html": None,
        "cta": {"label": "", "url": "u"},
    },
    {
        "email": "x@y.z",
        "preheader": "Pre",
        "kicker": "Only kicker",
        "headline": "",
        "body_html": "<p>x</p>",
        "cta": {"label": "Go", "url": ""},
    },
    {
        "email": "x@y.z",
        "preheader": "Pre",
        "kicker": "K",
        "headline": "H",
        "body_html": "body without tags",
        "cta": {"label": "Label <&>", "url": 'https://x.y/?a=1&b="2"'},
    },
    {"email": "only@email.com"},
    {"email": "", "headline": "Empty email"},
]


def _js_build_email(kwargs: dict[str, Any], fixed_date: str | None = None) -> str:
    """Call JS buildEmail with the snake_case Python kwargs mapped to camelCase."""
    js_kwargs = dict(kwargs)
    if "body_html" in js_kwargs:
        js_kwargs["bodyHtml"] = js_kwargs.pop("body_html")
    return _run_js("buildEmail", js_kwargs, fixed_date=fixed_date)


@requires_node
@pytest.mark.parametrize(
    "kwargs",
    BUILD_EMAIL_JS_COMBOS,
    ids=[f"combo-{i}" for i in range(len(BUILD_EMAIL_JS_COMBOS))],
)
def test_build_email_matches_js_exact(
    fixed_clock: None, monkeypatch: pytest.MonkeyPatch, kwargs: dict[str, Any]
) -> None:
    monkeypatch.setenv("PUBLIC_SITE_BASE", "https://news.example.org/")
    monkeypatch.setenv("PUBLIC_API_BASE", "https://api.example.org/")
    html = build_email(**kwargs)
    js_html = _js_build_email(kwargs, fixed_date=FIXED_INSTANT)
    assert html == js_html


@requires_node
def test_build_email_matches_js_with_default_env(fixed_clock: None) -> None:
    html = build_email(**FULL_KWARGS)
    assert html == _js_build_email(FULL_KWARGS, fixed_date=FIXED_INSTANT)


@requires_node
def test_build_email_matches_js_live_clock() -> None:
    kwargs = {
        "email": "reader@example.com",
        "preheader": "Live check",
        "kicker": "Kicker",
        "headline": "Headline",
        "body_html": "<p>Hello</p>",
        "cta": {"label": "Read", "url": "https://impalanews.com"},
    }
    html = build_email(**kwargs)
    js_html = _js_build_email(kwargs)
    assert html == js_html


# --------------------------------------------------------------------------
# Digest helpers
# --------------------------------------------------------------------------

LEAD = {
    "id": 1,
    "title": 'Rwanda & the world: <2026> "outlook"',
    "slug": "rwanda-world-2026",
    "excerpt": "A <strong>lead</strong> excerpt — with accents é and a long dash.",
    "imageUrl": "https://res.cloudinary.com/impala/image/upload/v1700000000/news/lead.jpg",
    "category": {"name": "Politics & Policy", "nameRw": "Politiki"},
}
SECOND = {
    "id": 2,
    "title": "Second story",
    "slug": "second story/with spaces",
    "excerpt": "Short excerpt.",
    "imageUrl": "/uploads/second image.jpg",
    "category": {"name": "Economy", "nameRw": "Ubukungu"},
}
THIRD = {
    "id": 3,
    "title": "Third story",
    "slug": "",
    "excerpt": "third STORY",  # same as title ignoring case/whitespace -> hidden
    "imageUrl": "images/relative.jpg",
    "category": None,
}
FOURTH = {
    "id": 4,
    "title": "Fourth story",
    "slug": None,  # falls back to id
    "excerpt": "L" * 160,
    "imageUrl": "  ",
}
FIFTH = {
    "id": 5,
    "title": "Fifth story",
    "slug": "fifth",
    # 149 "x" + emoji (2 UTF-16 units) + "tail": the 150-unit JS slice cuts
    # through the emoji's surrogate pair.
    "excerpt": "x" * 149 + "😀" + "tail",
    "imageUrl": "https://example.com/image.jpg?w=1&h=2",
    "category": {"name": ""},
}
SIXTH = {
    "id": 6,
    "title": "Sixth story",
    "slug": "sixth",
    "excerpt": "y" * 150,  # exactly 150 code units: no ellipsis
    "imageUrl": None,
    "category": {"name": "Sports"},
}
DIGEST = [LEAD, SECOND, THIRD, FOURTH, FIFTH, SIXTH]


def test_lead_story_markup() -> None:
    out = lead_story(LEAD)
    assert out.startswith(
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="margin:0 0 26px 0;">\n'
    )
    assert out.endswith("    </td></tr>\n  </table>")
    # Cloudinary URL is cropped for 536x290 -> w_1072,h_580
    assert (
        'src="https://res.cloudinary.com/impala/image/upload/c_fill,g_auto,w_1072,h_580,q_auto/v1700000000/news/lead.jpg"'
        in out
    )
    assert 'class="lead-img"' in out
    assert 'alt="Rwanda &amp; the world: &lt;2026&gt; &quot;outlook&quot;"' in out
    assert '<a href="https://impalanews.com/article/rwanda-world-2026" target="_blank">' in out
    assert 'color:#f81539;font-weight:bold;">Politics &amp; Policy</p>' in out
    assert "A &lt;strong&gt;lead&lt;/strong&gt; excerpt — with accents é and a long dash.</p>" in out
    assert "Read the full story &rarr;" in out


def test_lead_story_without_image_has_empty_image_row() -> None:
    out = lead_story(FOURTH)
    assert 'class="lead-img"' not in out
    # 4 spaces before the (empty) image expression, then the next line
    assert 'margin:0 0 26px 0;">\n    \n    <tr><td>\n' in out
    # category defaults to News when missing / None
    assert ">News</p>" in out


def test_lead_story_hides_excerpt_equal_to_title() -> None:
    out = lead_story(THIRD)
    assert "third STORY" not in out
    assert "Third story" in out


def test_lead_story_relative_image_and_id_fallback() -> None:
    out = lead_story({"id": 7, "title": "Rel", "slug": "", "excerpt": None, "imageUrl": "x/y.png"})
    assert 'src="https://impala-backend-1.onrender.com/x/y.png"' in out
    assert 'href="https://impalanews.com/article/7"' in out
    assert "&hellip;" not in out


def test_story_row_markup() -> None:
    out = story_row(LEAD)
    assert out.startswith(
        f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="border-top:1px solid {et.LINE};">\n'
    )
    assert out.endswith("    </tr>\n  </table>")
    # 132x96 thumbnail -> Cloudinary w_264,h_192
    assert (
        'src="https://res.cloudinary.com/impala/image/upload/c_fill,g_auto,w_264,h_192,q_auto/v1700000000/news/lead.jpg"'
        in out
    )
    assert 'class="story-thumb"' in out
    assert 'width="132" height="96" alt=""' in out
    assert (
        '<a href="https://impalanews.com/article/rwanda-world-2026" target="_blank" style="font-family:Arial,Helvetica,sans-serif;font-size:16px;line-height:1.35;font-weight:bold;color:#0b0f33;text-decoration:none;">'
        in out
    )


def test_story_row_without_image_has_no_thumbnail_cell() -> None:
    out = story_row(SIXTH)
    assert "story-thumb" not in out
    assert "<img" not in out
    assert "margin:0 0 6px 0;" in out  # category line still there
    assert ">Sports</p>" in out


def test_story_row_excerpt_truncation_at_150_units() -> None:
    out = story_row(FOURTH)
    assert ("L" * 150 + "&hellip;") in out
    assert ("L" * 151) not in out
    out = story_row(SIXTH)
    assert ("y" * 150 + "</p>") in out
    assert "&hellip;" not in out


def test_story_row_emoji_at_slice_boundary() -> None:
    out = story_row(FIFTH)
    # 149 "x" + first half of the emoji replaced by U+FFFD + ellipsis
    assert ("x" * 149 + "\ufffd&hellip;") in out
    assert "tail" not in out


def test_story_row_excerpt_escaped_and_truncated() -> None:
    out = story_row(
        {
            "id": 9,
            "title": "Esc",
            "slug": "esc",
            "excerpt": "<b>" + "&" * 200,
            "imageUrl": None,
        }
    )
    assert "&lt;b&gt;" + "&amp;" * 147 in out
    assert "&hellip;</p>" in out


def test_story_row_relative_images_and_escaping() -> None:
    row = story_row(SECOND)
    assert (
        'src="https://impala-backend-1.onrender.com/uploads/second%20image.jpg"' not in row
    )  # image URL itself is not URL-encoded, only HTML-escaped
    assert 'src="https://impala-backend-1.onrender.com/uploads/second image.jpg"' in row
    assert 'href="https://impalanews.com/article/second%20story%2Fwith%20spaces"' in row


def test_story_row_trims_absolute_image() -> None:
    row = story_row(
        {
            "id": 1,
            "title": "T",
            "slug": "t",
            "excerpt": "",
            "imageUrl": "  https://example.com/image.jpg?w=1&h=2  ",
        }
    )
    assert 'src="https://example.com/image.jpg?w=1&amp;h=2"' in row


@pytest.mark.parametrize(
    ("raw", "expected_src"),
    [
        (
            "https://res.cloudinary.com/demo/image/upload/v1/a.jpg",
            "https://res.cloudinary.com/demo/image/upload/c_fill,g_auto,w_264,h_192,q_auto/v1/a.jpg",
        ),
        (
            "http://res.cloudinary.com/demo/image/upload/a.jpg",
            "http://res.cloudinary.com/demo/image/upload/c_fill,g_auto,w_264,h_192,q_auto/a.jpg",
        ),
        (
            "https://res.cloudinary.com/demo/image/upload/a.jpg/upload/b.jpg",
            "https://res.cloudinary.com/demo/image/upload/c_fill,g_auto,w_264,h_192,q_auto/a.jpg/upload/b.jpg",
        ),
        (
            "HTTPS://res.cloudinary.com/demo/image/upload/a.jpg",
            "HTTPS://res.cloudinary.com/demo/image/upload/c_fill,g_auto,w_264,h_192,q_auto/a.jpg",
        ),
        (
            "https://res.cloudinary.com/demo/video/upload/a.jpg",
            "https://res.cloudinary.com/demo/video/upload/a.jpg",
        ),
        (
            "https://example.com/image/upload/a.jpg",
            "https://example.com/image/upload/a.jpg",
        ),
        (
            "/leading/slash.jpg",
            "https://impala-backend-1.onrender.com/leading/slash.jpg",
        ),
        (
            "no/leading/slash.jpg",
            "https://impala-backend-1.onrender.com/no/leading/slash.jpg",
        ),
        (
            "https://cdn.example.com/pic.png",
            "https://cdn.example.com/pic.png",
        ),
        ("HTTP://cdn.example.com/pic.png", "HTTP://cdn.example.com/pic.png"),
        ("uploads/a.jpg", "https://impala-backend-1.onrender.com/uploads/a.jpg"),
    ],
)
def test_story_row_image_url_rules(raw: str, expected_src: str) -> None:
    row = story_row({"id": 1, "title": "T", "slug": "t", "excerpt": None, "imageUrl": raw})
    assert f'src="{expected_src}"' in row


@pytest.mark.parametrize("raw", [None, "", "   ", "\t\n"])
def test_story_row_blank_image_is_omitted(raw: Any) -> None:
    row = story_row({"id": 1, "title": "T", "slug": "t", "excerpt": None, "imageUrl": raw})
    assert "<img" not in row
    assert "story-thumb" not in row


def test_digest_body_layout_with_intro() -> None:
    out = digest_body(DIGEST, "Intro <b>bold</b> & more")
    intro_html = '<p style="margin:0 0 24px 0;">Intro &lt;b&gt;bold&lt;/b&gt; &amp; more</p>'
    rows_html = "".join(story_row(a) for a in DIGEST[1:])
    assert out == f"{intro_html}\n{lead_story(LEAD)}\n{rows_html}"
    assert out.startswith(intro_html + "\n<table ")
    assert rows_html.count("<table ") == 5
    assert out.endswith("  </table>")


def test_digest_body_without_intro() -> None:
    out = digest_body(DIGEST)
    assert out == f"\n{lead_story(LEAD)}\n{''.join(story_row(a) for a in DIGEST[1:])}"
    out2 = digest_body(DIGEST, "")
    assert out2 == out


def test_digest_body_empty_and_single() -> None:
    assert digest_body([]) == "\n\n"
    assert digest_body([], "Hello") == ('<p style="margin:0 0 24px 0;">Hello</p>\n\n')
    assert digest_body([LEAD]) == f"\n{lead_story(LEAD)}\n"
    assert digest_body([LEAD], "Intro") == (f'<p style="margin:0 0 24px 0;">Intro</p>\n{lead_story(LEAD)}\n')


def test_digest_body_accepts_object_articles() -> None:
    obj = SimpleNamespace(
        id=42,
        title="Obj story",
        slug="obj-story",
        excerpt="Obj excerpt",
        imageUrl=None,
        category=SimpleNamespace(name="Tech"),
    )
    out = digest_body([obj])
    assert "Obj story" in out
    assert "Obj excerpt" in out
    assert ">Tech</p>" in out
    assert 'href="https://impalanews.com/article/obj-story"' in out


def test_digest_body_category_fallbacks() -> None:
    assert ">News</p>" in story_row({"id": 1, "title": "T", "slug": "t", "excerpt": None, "imageUrl": None})
    assert ">News</p>" in story_row({"id": 1, "title": "T", "slug": "t", "category": {"name": ""}})
    assert ">News</p>" in story_row({"id": 1, "title": "T", "slug": "t", "category": None})
    assert ">News</p>" in story_row({"id": 1, "title": "T", "slug": "t", "category": {}})


def test_digest_body_uses_custom_site_and_api_base(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PUBLIC_SITE_BASE", "https://news.example.org/")
    monkeypatch.setenv("PUBLIC_API_BASE", "https://api.example.org/")
    out = digest_body(DIGEST)
    assert 'href="https://news.example.org/article/rwanda-world-2026"' in out
    assert 'src="https://api.example.org/uploads/second image.jpg"' in out
    assert "https://impala-backend-1.onrender.com" not in out
    assert "https://impalanews.com" not in out


@requires_node
@pytest.mark.parametrize(
    "article",
    [LEAD, SECOND, THIRD, FOURTH, FIFTH, SIXTH],
    ids=["lead", "second", "third", "fourth", "fifth", "sixth"],
)
def test_lead_story_and_story_row_match_js(monkeypatch: pytest.MonkeyPatch, article: dict[str, Any]) -> None:
    monkeypatch.setenv("PUBLIC_SITE_BASE", "https://news.example.org/")
    monkeypatch.setenv("PUBLIC_API_BASE", "https://api.example.org/")
    assert lead_story(article) == _run_js("leadStory", article)
    assert story_row(article) == _run_js("storyRow", article)


@requires_node
def test_digest_helpers_match_js_with_default_env() -> None:
    assert lead_story(LEAD) == _run_js("leadStory", LEAD)
    assert story_row(LEAD) == _run_js("storyRow", LEAD)
    assert story_row(SECOND) == _run_js("storyRow", SECOND)


@requires_node
@pytest.mark.parametrize(
    ("articles", "intro"),
    [
        ([], None),
        ([], "Hello intro"),
        ([LEAD], None),
        ([LEAD], "Plain intro"),
        ([LEAD], ""),
        (DIGEST, "Intro <b>bold</b> & more"),
        (DIGEST, None),
        (DIGEST[:2], "Two stories"),
        (
            [
                {
                    "id": 99,
                    "title": "No slug no excerpt",
                    "slug": None,
                    "excerpt": None,
                    "imageUrl": None,
                }
            ],
            None,
        ),
        (
            [
                {
                    "id": 100,
                    "title": "Tiny",
                    "slug": "tiny",
                    "excerpt": "z" * 149,
                    "imageUrl": "https://res.cloudinary.com/x/image/upload/p.jpg",
                    "category": {"name": "World"},
                },
                {
                    "id": 101,
                    "title": "Exact",
                    "slug": "exact",
                    "excerpt": "z" * 150,
                    "imageUrl": "/uploads/x.png",
                    "category": {"name": "World"},
                },
                {
                    "id": 102,
                    "title": "Over",
                    "slug": "over",
                    "excerpt": "z" * 151,
                    "imageUrl": "https://res.cloudinary.com/x/image/upload/p.jpg",
                    "category": {"name": "World"},
                },
            ],
            "Intro with 'quotes' & <tags>",
        ),
    ],
    ids=[
        "empty",
        "empty-with-intro",
        "single-lead",
        "single-lead-with-intro",
        "single-lead-empty-intro",
        "full-digest-with-intro",
        "full-digest-no-intro",
        "two-stories",
        "minimal-article",
        "truncation-boundaries",
    ],
)
def test_digest_body_matches_js(
    monkeypatch: pytest.MonkeyPatch,
    articles: list[dict[str, Any]],
    intro: str | None,
) -> None:
    monkeypatch.setenv("PUBLIC_SITE_BASE", "https://news.example.org/")
    monkeypatch.setenv("PUBLIC_API_BASE", "https://api.example.org/")
    assert digest_body(articles, intro) == _run_js("digestBody", articles, intro)


@requires_node
def test_digest_body_matches_js_with_trailing_slash_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PUBLIC_SITE_BASE", "https://news.example.org///")
    monkeypatch.setenv("PUBLIC_API_BASE", "https://api.example.org//")
    out = digest_body(DIGEST, "Intro")
    assert out == _run_js("digestBody", DIGEST, "Intro")
    # One slash stripped from each env value, same as JS:
    #   "https://news.example.org///" -> "https://news.example.org//" + "/article/"
    #   "https://api.example.org//"   -> "https://api.example.org/"  + "/uploads/"
    assert "https://news.example.org///article/" in out
    assert "https://api.example.org//uploads/" in out
