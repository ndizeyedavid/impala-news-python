"""Server-rendered OG meta-refresh page for /news/:id (mounted at app root)."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from sqlalchemy import select

from app.core.config import settings
from app.core.deps import SessionDep
from app.core.jsutil import escape_html, js_parse_int
from app.models.content import Article

router = APIRouter(tags=["News"])

FALLBACK_IMAGE = "https://images.unsplash.com/photo-1504711434969-e33886168f5c?w=1200&h=630&fit=crop"


def _strip_one_trailing_slash(value: str) -> str:
    return value[:-1] if value.endswith("/") else value


def _encode_uri_component(value: str) -> str:
    return quote(value, safe="-_.!~*'()")


def _to_absolute_image_url(image_url: Any) -> str:
    api_base = _strip_one_trailing_slash(
        settings.public_api_base or f"http://localhost:{settings.port or 4000}"
    )
    if image_url is None or str(image_url).strip() == "":
        return FALLBACK_IMAGE
    text = str(image_url)
    if text.startswith("http://") or text.startswith("https://"):
        return text
    if text.startswith("/uploads/"):
        return api_base + text
    return api_base + (text if text.startswith("/") else "/" + text)


def _render_news_page(article: Article) -> str:
    site_base = _strip_one_trailing_slash(settings.public_site_base or "http://localhost:5173")
    page_url = f"{site_base}/news/{_encode_uri_component(str(article.id))}"
    title = f"{article.title} | Impara News"
    description = (article.excerpt or "").strip() or "Read latest news on Impara News."
    image = _to_absolute_image_url(article.image_url)

    t = escape_html(title)
    u = escape_html(page_url)
    d = escape_html(description)
    i = escape_html(image)
    return (
        "<!doctype html>\n"
        '<html lang="en">\n'
        "  <head>\n"
        '    <meta charset="UTF-8" />\n'
        '    <meta name="viewport" content="width=device-width, initial-scale=1.0" />\n'
        "\n"
        f"    <title>{t}</title>\n"
        f'    <link rel="canonical" href="{u}" />\n'
        "\n"
        f'    <meta name="description" content="{d}" />\n'
        "\n"
        f'    <meta property="og:title" content="{t}" />\n'
        f'    <meta property="og:description" content="{d}" />\n'
        '    <meta property="og:type" content="article" />\n'
        f'    <meta property="og:url" content="{u}" />\n'
        f'    <meta property="og:image" content="{i}" />\n'
        "\n"
        '    <meta name="twitter:card" content="summary_large_image" />\n'
        f'    <meta name="twitter:title" content="{t}" />\n'
        f'    <meta name="twitter:description" content="{d}" />\n'
        f'    <meta name="twitter:image" content="{i}" />\n'
        "\n"
        '    <meta name="robots" content="index,follow" />\n'
        "\n"
        f'    <meta http-equiv="refresh" content="0;url={u}" />\n'
        "  </head>\n"
        "  <body>\n"
        "    <p>Redirecting…</p>\n"
        "  </body>\n"
        "</html>"
    )


@router.get("/news/{article_id}", response_class=HTMLResponse, summary="OG redirect page")
async def news_page(article_id: str, session: SessionDep) -> Response:
    parsed_id = js_parse_int(article_id)
    if parsed_id is None:
        return PlainTextResponse("Invalid id", status_code=400)
    try:
        article = await session.scalar(select(Article).where(Article.id == parsed_id))
    except Exception:
        return PlainTextResponse("Server error", status_code=500)
    if article is None:
        return PlainTextResponse("Not found", status_code=404)
    try:
        html = _render_news_page(article)
    except Exception:
        return PlainTextResponse("Server error", status_code=500)
    return HTMLResponse(content=html, status_code=200)


__all__ = ["router"]
