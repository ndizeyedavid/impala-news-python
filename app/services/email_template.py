"""Email HTML templates, ported 1:1 from ``backend/src/lib/emailTemplate.js``.

One email design for everything the site sends: welcome, digest, broadcasts.
Table layout + inline styles only, because that is what mail clients honour.
Output is byte-identical to the JS module for the same inputs.

Public API
----------

Environment-driven helpers (read ``os.environ`` on every call, like JS reads
``process.env`` at call time):

* ``site_base() -> str`` -- ``PUBLIC_SITE_BASE`` or ``"https://impalanews.com"``,
  with one trailing ``/`` stripped.
* ``api_base() -> str`` -- ``PUBLIC_API_BASE`` or
  ``"https://impala-backend-1.onrender.com"``, one trailing ``/`` stripped.
* ``logo_url() -> str`` -- ``EMAIL_LOGO_URL`` or ``"{api_base()}/static/email-logo.png"``.
* ``unsubscribe_url(email) -> str`` -- ``"__UNSUB__"`` passthrough, otherwise
  ``"{api_base()}/api/newsletter/unsubscribe?email=<encodeURIComponent(email)>"``.

Formatting helpers:

* ``esc(s) -> str`` -- HTML-escapes ``& < > " '`` (``None`` becomes ``""``).
* ``style_body(html) -> str`` -- strips ``<script>``/``<style>``, turns YouTube
  (and other) iframes into a "Watch the video" link, and inlines styles on bare
  ``p h1 h2 h3 a img blockquote ul ol li`` tags that have no ``style=`` yet
  (``ql-align-center|right|justify`` classes become ``text-align``).
* ``button(label, url) -> str`` -- Outlook-safe table button (leading newline).

Shell:

* ``build_email(*, email=None, preheader=None, kicker=None, headline=None,
  body_html=None, cta=None) -> str`` -- the full HTML document. ``cta`` is an
  optional mapping (or object) with truthy ``label`` and ``url`` keys/attrs.
  The masthead date is today in Africa/Kigali formatted like JS
  ``toLocaleDateString("en-GB", {weekday, day, month, year, timeZone})``
  (e.g. ``"Thursday, 24 December 2026"``); the copyright year is the server's
  local year, mirroring JS ``new Date().getFullYear()``.

Digest helpers (an ``article`` is a mapping -- or an object -- with keys
``id``, ``title``, ``slug``, ``excerpt``, ``imageUrl`` and
``category: {"name": ...}``; missing/``None`` values are tolerated like in JS):

* ``lead_story(article) -> str`` -- full-width picture, big headline.
* ``story_row(article) -> str`` -- thumbnail on the left, headline on the right.
* ``digest_body(articles, intro=None) -> str`` -- intro paragraph + lead story
  + a row per remaining article.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta, timezone, tzinfo
from string import Template
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    _KIGALI: tzinfo = ZoneInfo("Africa/Kigali")
except (ZoneInfoNotFoundError, KeyError, ValueError):  # pragma: no cover
    # Windows without the `tzdata` package. Africa/Kigali is UTC+2 all year
    # round (no DST), so a fixed offset is exact.
    _KIGALI = timezone(timedelta(hours=2), "Africa/Kigali")

_WEEKDAYS = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)
_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)

FONT = "Arial,Helvetica,sans-serif"
RED = "#f81539"
NAVY = "#0b0f33"  # the dark blue of the logo
TEXT = "#33302f"
MUTED = "#77726f"
LINE = "#e8e6e3"

__all__ = [
    "api_base",
    "build_email",
    "button",
    "digest_body",
    "esc",
    "lead_story",
    "logo_url",
    "site_base",
    "story_row",
    "style_body",
    "unsubscribe_url",
]


def _to_str(value: Any) -> str:
    """Approximate JS ``String(value)`` for the value types we receive."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _get(obj: Any, key: str, default: Any = None) -> Any:
    """Read ``obj.key`` from either a mapping or an attribute object."""
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _strip_one_trailing_slash(value: str) -> str:
    # JS `.replace(/\/$/, "")` removes at most one trailing slash
    return value.removesuffix("/")


def site_base() -> str:
    return _strip_one_trailing_slash(os.environ.get("PUBLIC_SITE_BASE") or "https://impalanews.com")


def api_base() -> str:
    return _strip_one_trailing_slash(
        os.environ.get("PUBLIC_API_BASE") or "https://impala-backend-1.onrender.com"
    )


def logo_url() -> str:
    # The logo is served by this API (see /static in app-prisma.js) so emails do
    # not depend on what the website happens to have deployed. Override with
    # EMAIL_LOGO_URL to serve it from a CDN instead.
    return os.environ.get("EMAIL_LOGO_URL") or f"{api_base()}/static/email-logo.png"


def esc(s: Any) -> str:
    return (
        _to_str(s)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#039;")
    )


def _encode_uri_component(value: Any) -> str:
    # Same unreserved set as JS encodeURIComponent: A-Z a-z 0-9 - _ . ! ~ * ' ( )
    return quote(_to_str(value), safe="!~*'()")


def unsubscribe_url(email: Any) -> str:
    if email == "__UNSUB__":
        return "__UNSUB__"
    return f"{api_base()}/api/newsletter/unsubscribe?email={_encode_uri_component(email)}"


# ------------------------------ body content ------------------------------

TAG_STYLES = {
    "p": "margin:0 0 16px 0;",
    "h1": f"margin:26px 0 10px 0;font-size:24px;line-height:1.25;color:{NAVY};font-weight:bold;",
    "h2": f"margin:24px 0 10px 0;font-size:20px;line-height:1.3;color:{NAVY};font-weight:bold;",
    "h3": f"margin:20px 0 6px 0;font-size:17px;line-height:1.35;color:{NAVY};font-weight:bold;",
    "a": f"color:{RED};text-decoration:underline;",
    "img": "display:block;max-width:100%;height:auto;border:0;border-radius:8px;margin:8px auto;",
    "blockquote": f"margin:0 0 16px 0;padding:4px 0 4px 16px;border-left:3px solid {RED};color:#555555;font-style:italic;",
    "ul": "margin:0 0 16px 0;padding-left:22px;",
    "ol": "margin:0 0 16px 0;padding-left:22px;",
    "li": "margin:0 0 6px 0;",
}

_SCRIPT_RE = re.compile(r"<script[\s\S]*?</script>", re.IGNORECASE)
_STYLE_EL_RE = re.compile(r"<style[\s\S]*?</style>", re.IGNORECASE)
_IFRAME_RE = re.compile(r'<iframe[^>]*src="([^"]+)"[^>]*>\s*</iframe>', re.IGNORECASE)
_YOUTUBE_EMBED_RE = re.compile(r"youtube\.com/embed/([\w-]{6,})", re.ASCII)
_OPEN_TAG_RE = re.compile(r"<(p|h1|h2|h3|a|img|blockquote|ul|ol|li)(\s[^>]*)?>", re.IGNORECASE)
_STYLE_ATTR_RE = re.compile(r"\sstyle\s*=", re.IGNORECASE)
_TRAILING_SLASH_RE = re.compile(r"/\s*\Z")
_ALIGN_RE = re.compile(r"ql-align-(center|right|justify)", re.IGNORECASE)


def _iframe_to_link(match: re.Match[str]) -> str:
    src = match.group(1)
    yt = _YOUTUBE_EMBED_RE.search(src)
    url = f"https://www.youtube.com/watch?v={yt.group(1)}" if yt else src
    return f'<p><a href="{esc(url)}">Watch the video</a></p>'


def _style_open_tag(match: re.Match[str]) -> str:
    tag = match.group(1)
    raw_attrs = match.group(2) or ""
    if _STYLE_ATTR_RE.search(raw_attrs):
        return match.group(0)
    attrs = _TRAILING_SLASH_RE.sub("", raw_attrs)
    align = _ALIGN_RE.search(attrs)
    extra = f"text-align:{align.group(1).lower()};" if align else ""
    return f'<{tag}{attrs} style="{TAG_STYLES[tag.lower()]}{extra}">'


def style_body(html: Any) -> str:
    """Inline email styles on bare tags; strip scripts and turn embeds into links."""
    text = _to_str(html) if html else ""
    text = _SCRIPT_RE.sub("", text)
    text = _STYLE_EL_RE.sub("", text)
    # videos cannot play inside an email: turn an embed into a link
    text = _IFRAME_RE.sub(_iframe_to_link, text)
    return _OPEN_TAG_RE.sub(_style_open_tag, text)


def button(label: Any, url: Any) -> str:
    """A button that survives Outlook: a padded table cell, not a styled link."""
    return f"""
<table role="presentation" cellspacing="0" cellpadding="0" border="0" style="margin:8px 0 4px 0;">
  <tr>
    <td align="center" bgcolor="{RED}" style="background:{RED};border-radius:6px;">
      <a href="{esc(url)}" target="_blank" style="display:inline-block;padding:13px 26px;font-family:{FONT};font-size:14px;font-weight:bold;color:#ffffff;text-decoration:none;border-radius:6px;">{esc(label)}</a>
    </td>
  </tr>
</table>"""


# --------------------------------- shell ---------------------------------

# Copied verbatim from `buildEmail` in emailTemplate.js; `${NAME}` placeholders
# are filled in by `string.Template` (CSS braces are left untouched).
_EMAIL_SHELL = Template(
    """<!doctype html>
<html lang="en" xmlns:o="urn:schemas-microsoft-com:office:office">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <meta name="color-scheme" content="light" />
  <meta name="supported-color-schemes" content="light" />
  <title>${TITLE}</title>
  <style>
    :root { color-scheme: light; }
    @media only screen and (max-width: 620px) {
      .pad { padding-left: 20px !important; padding-right: 20px !important; }
      .headline { font-size: 24px !important; }
      .masthead-meta { display: none !important; }
      .story-thumb { width: 96px !important; }
      .story-thumb img { width: 96px !important; height: 72px !important; }
      .lead-img { height: auto !important; }
    }
  </style>
</head>
<body style="margin:0;padding:0;background:#f4f3f1;font-family:${FONT};-webkit-text-size-adjust:100%;">
  <span style="display:none!important;visibility:hidden;opacity:0;height:0;width:0;overflow:hidden;font-size:1px;line-height:1px;color:#f4f3f1;">${PREHEADER}</span>

  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background:#f4f3f1;">
    <tr>
      <td align="center" style="padding:24px 12px;">

        <table role="presentation" width="600" cellspacing="0" cellpadding="0" border="0" style="width:600px;max-width:100%;background:#ffffff;border:1px solid ${LINE};border-radius:10px;overflow:hidden;">

          <!-- Masthead -->
          <tr>
            <td class="pad" bgcolor="#ffffff" style="padding:22px 32px 18px 32px;background:#ffffff;">
              <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0">
                <tr>
                  <td valign="middle">
                    <a href="${SITE_BASE}" target="_blank" style="text-decoration:none;">
                      <img src="${LOGO_URL}" width="132" height="68" alt="Impala News" style="display:block;width:132px;height:68px;border:0;font-family:${FONT};font-size:22px;font-weight:bold;color:${RED};" />
                    </a>
                  </td>
                  <td class="masthead-meta" align="right" valign="middle" style="font-family:${FONT};font-size:11px;line-height:1.6;color:${MUTED};">
                    <span style="font-weight:bold;letter-spacing:.14em;text-transform:uppercase;color:${NAVY};">The Rwanda Briefing</span><br />
                    ${TODAY}
                  </td>
                </tr>
              </table>
            </td>
          </tr>
          <tr><td height="4" bgcolor="${RED}" style="height:4px;background:${RED};font-size:1px;line-height:1px;">&nbsp;</td></tr>

          <!-- Kicker + headline -->
          ${KICKER_HEADLINE}

          <!-- Body -->
          <tr>
            <td class="pad" style="padding:${PAD_TOP} 32px 32px 32px;">
              <div style="font-family:${FONT};font-size:15px;line-height:1.65;color:${TEXT};">
                ${BODY_HTML}
                ${CTA}
              </div>
            </td>
          </tr>

          <!-- Footer -->
          <tr>
            <td class="pad" bgcolor="#faf9f7" style="padding:22px 32px 24px 32px;background:#faf9f7;border-top:1px solid ${LINE};">
              <p style="margin:0 0 8px 0;font-family:${FONT};font-size:12px;line-height:1.6;color:${TEXT};">
                <a href="${SITE_BASE}" target="_blank" style="color:${NAVY};font-weight:bold;text-decoration:none;">impalanews.com</a>
                &nbsp;&middot;&nbsp;
                <a href="https://x.com/impalanews" target="_blank" style="color:${MUTED};text-decoration:none;">X</a>
                &nbsp;&middot;&nbsp;
                <a href="https://instagram.com/impalanews" target="_blank" style="color:${MUTED};text-decoration:none;">Instagram</a>
                &nbsp;&middot;&nbsp;
                <a href="mailto:impalanews1@gmail.com" style="color:${MUTED};text-decoration:none;">Contact</a>
              </p>
              <p style="margin:0;font-family:${FONT};font-size:11px;line-height:1.7;color:${MUTED};">
                Impala News, Bugesera, Eastern Province, Rwanda.<br />
                You are receiving this because you subscribed to the Impala News briefing.
                <a href="${UNSUB_URL}" style="color:${RED};text-decoration:underline;">Unsubscribe</a>
              </p>
            </td>
          </tr>

        </table>

        <p style="margin:14px 0 0 0;font-family:${FONT};font-size:10px;color:#a9a5a1;">&copy; ${YEAR} Impala News. All rights reserved.</p>
      </td>
    </tr>
  </table>
</body>
</html>"""
)


def _format_date(d: datetime) -> str:
    """Format like JS ``toLocaleDateString("en-GB", {weekday, day, month, year})``.

    e.g. ``"Thursday, 24 December 2026"`` (no comma after the weekday).
    """
    return f"{_WEEKDAYS[d.weekday()]}, {d.day} {_MONTHS[d.month - 1]} {d.year}"


def _today_label() -> str:
    """Today in Africa/Kigali (UTC+2, no DST), in the en-GB format above."""
    return _format_date(datetime.now(_KIGALI))


def _current_year() -> int:
    """Server-local year, like JS ``new Date().getFullYear()``."""
    return datetime.now().year


def build_email(
    *,
    email: Any = None,
    preheader: Any = None,
    kicker: Any = None,
    headline: Any = None,
    body_html: Any = None,
    cta: Any = None,
) -> str:
    """Render the full email document (see module docstring)."""
    today = _today_label()
    has_cta = bool(cta is not None and _get(cta, "label") and _get(cta, "url"))

    kicker_headline = ""
    if kicker or headline:
        kicker_html = (
            f'<p style="margin:0 0 10px 0;font-family:{FONT};font-size:11px;'
            f"letter-spacing:.16em;text-transform:uppercase;color:{RED};"
            f'font-weight:bold;">{esc(kicker)}</p>'
            if kicker
            else ""
        )
        headline_html = (
            f'<h1 class="headline" style="margin:0;font-family:{FONT};'
            f"font-size:28px;line-height:1.2;color:{NAVY};font-weight:bold;"
            f'letter-spacing:-0.3px;">{esc(headline)}</h1>'
            if headline
            else ""
        )
        kicker_headline = (
            "<tr>\n"
            '            <td class="pad" style="padding:32px 32px 0 32px;">\n'
            f"              {kicker_html}\n"
            f"              {headline_html}\n"
            "            </td>\n"
            "          </tr>"
        )

    cta_html = button(_get(cta, "label"), _get(cta, "url")) if has_cta else ""

    return _EMAIL_SHELL.substitute(
        FONT=FONT,
        RED=RED,
        NAVY=NAVY,
        TEXT=TEXT,
        MUTED=MUTED,
        LINE=LINE,
        TITLE=esc(headline or "Impala News"),
        PREHEADER=esc(preheader or headline or ""),
        SITE_BASE=esc(site_base()),
        LOGO_URL=esc(logo_url()),
        TODAY=esc(today),
        KICKER_HEADLINE=kicker_headline,
        PAD_TOP="18px" if (kicker or headline) else "32px",
        BODY_HTML=body_html or "",
        CTA=cta_html,
        UNSUB_URL=esc(unsubscribe_url(email)),
        YEAR=str(_current_year()),
    )


# ----------------------------- digest stories -----------------------------


def _article_url(a: Any) -> str:
    return f"{site_base()}/article/{_encode_uri_component(_get(a, 'slug') or _get(a, 'id'))}"


def _image_url(raw: Any, width: int, height: int) -> str | None:
    """Absolute image URL. Cloudinary images are cropped/compressed to size.

    A 4 MB upload should not land in an inbox, so Cloudinary images get
    ``c_fill,g_auto,w_<2x>,h_<2x>,q_auto`` inserted after ``/image/upload/``.
    """
    url = _to_str(raw or "").strip()
    if not url:
        return None
    if not re.match(r"https?://", url, re.IGNORECASE):
        path = url if url.startswith("/") else "/" + url
        return f"{api_base()}{path}"
    if "res.cloudinary.com" in url and "/image/upload/" in url:
        return url.replace(
            "/image/upload/",
            f"/image/upload/c_fill,g_auto,w_{width * 2},h_{height * 2},q_auto/",
            1,
        )
    return url


def _has_excerpt(a: Any) -> bool:
    # Some articles reuse the title as their summary: do not print it twice.
    excerpt = _get(a, "excerpt")
    if not excerpt:
        return False
    return _to_str(excerpt).strip().lower() != _to_str(_get(a, "title")).strip().lower()


def _category_line(a: Any) -> str:
    category = _get(a, "category")
    name = _get(category, "name") if category is not None else None
    return (
        '<p style="margin:0 0 6px 0;font-family:'
        f"{FONT};font-size:10px;letter-spacing:.14em;text-transform:uppercase;"
        f'color:{RED};font-weight:bold;">{esc(name or "News")}</p>'
    )


def _utf16_len(s: str) -> int:
    """JS ``String.prototype.length`` (UTF-16 code units)."""
    return len(s.encode("utf-16-le", "surrogatepass")) // 2


def _js_slice(s: str, end: int) -> str:
    """JS ``String.prototype.slice(0, end)`` (counts UTF-16 code units)."""
    encoded = s.encode("utf-16-le", "surrogatepass")
    if len(encoded) <= end * 2:
        return s
    # A cut through a surrogate pair becomes U+FFFD, as Node emits it in UTF-8.
    return encoded[: end * 2].decode("utf-16-le", "replace")


def lead_story(a: Any) -> str:
    """The first story of a digest: full-width picture, big headline."""
    img = _image_url(_get(a, "imageUrl"), 536, 290)
    url = esc(_article_url(a))
    title = _get(a, "title")
    image_row = (
        f'<tr><td style="padding:0 0 16px 0;"><a href="{url}" target="_blank">'
        f'<img class="lead-img" src="{esc(img)}" width="536" alt="{esc(title)}" '
        'style="display:block;width:100%;max-width:536px;height:auto;border:0;border-radius:8px;" />'
        "</a></td></tr>"
        if img
        else ""
    )
    excerpt_html = (
        '<p style="margin:8px 0 0 0;font-family:'
        f'{FONT};font-size:14px;line-height:1.6;color:{TEXT};">'
        f"{esc(_get(a, 'excerpt'))}</p>"
        if _has_excerpt(a)
        else ""
    )
    return (
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="margin:0 0 26px 0;">\n'
        f"    {image_row}\n"
        "    <tr><td>\n"
        f"      {_category_line(a)}\n"
        f'      <a href="{url}" target="_blank" style="font-family:{FONT};font-size:21px;line-height:1.3;font-weight:bold;color:{NAVY};text-decoration:none;">{esc(title)}</a>\n'
        f"      {excerpt_html}\n"
        f'      <p style="margin:12px 0 0 0;"><a href="{url}" target="_blank" style="font-family:{FONT};font-size:13px;font-weight:bold;color:{RED};text-decoration:none;">Read the full story &rarr;</a></p>\n'
        "    </td></tr>\n"
        "  </table>"
    )


def story_row(a: Any) -> str:
    """Every other story: thumbnail on the left, headline on the right."""
    img = _image_url(_get(a, "imageUrl"), 132, 96)
    url = esc(_article_url(a))
    title = _get(a, "title")
    thumb_td = (
        f'<td class="story-thumb" width="132" valign="top" style="width:132px;padding:18px 16px 18px 0;"><a href="{url}" target="_blank"><img src="{esc(img)}" width="132" height="96" alt="" style="display:block;width:132px;height:96px;border:0;border-radius:6px;" /></a></td>'
        if img
        else ""
    )
    excerpt_html = ""
    if _has_excerpt(a):
        excerpt = _to_str(_get(a, "excerpt"))
        ellipsis = "&hellip;" if _utf16_len(excerpt) > 150 else ""
        excerpt_html = (
            '<p style="margin:6px 0 0 0;font-family:'
            f'{FONT};font-size:13px;line-height:1.5;color:{MUTED};">'
            f"{esc(_js_slice(excerpt, 150))}{ellipsis}</p>"
        )
    return (
        f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="border-top:1px solid {LINE};">\n'
        "    <tr>\n"
        f"      {thumb_td}\n"
        '      <td valign="top" style="padding:18px 0;">\n'
        f"        {_category_line(a)}\n"
        f'        <a href="{url}" target="_blank" style="font-family:{FONT};font-size:16px;line-height:1.35;font-weight:bold;color:{NAVY};text-decoration:none;">{esc(title)}</a>\n'
        f"        {excerpt_html}\n"
        "      </td>\n"
        "    </tr>\n"
        "  </table>"
    )


def digest_body(articles: Iterable[Any] | None, intro: Any = None) -> str:
    items = list(articles) if articles is not None else []
    lead = items[0] if items else None
    rest = items[1:]
    intro_html = f'<p style="margin:0 0 24px 0;">{esc(intro)}</p>' if intro else ""
    return (
        f"{intro_html}\n{lead_story(lead) if lead is not None else ''}\n{''.join(story_row(a) for a in rest)}"
    )
