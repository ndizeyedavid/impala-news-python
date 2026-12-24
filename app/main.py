"""Impala News FastAPI application entrypoint."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.api.router import api_router
from app.api.routers import news
from app.core.config import settings
from app.core.database import engine
from app.core.errors import ExpressJSONResponse, register_exception_handlers
from app.core.middleware import (
    BodyLimitMiddleware,
    ExpressCorsMiddleware,
    SecurityHeadersMiddleware,
)
from app.core.public_cache import PublicCacheMiddleware
from app.services.audio_service import audio_job_manager
from app.services.email_jobs import email_job_manager

# Ensure upload directory exists before mounting static files.
Path(settings.upload_dir).mkdir(parents=True, exist_ok=True)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
    await audio_job_manager.cancel_all()
    await email_job_manager.cancel_all()
    await engine.dispose()


OPENAPI_TAGS = [
    {"name": "Health", "description": "Service health check."},
    {"name": "Auth", "description": "Admin login and current-user lookup (JWT HS256)."},
    {
        "name": "Articles",
        "description": "Public article feeds/reads plus admin article management. Public and admin write routes honour the same response envelopes as the Express backend; anonymous draft access is blocked.",
    },
    {
        "name": "Article Comments",
        "description": "Public approved comments and comment submission. Contact details are not exposed publicly.",
    },
    {
        "name": "Article Audio",
        "description": "Background voice synthesis (Rwanda TTS + Cloudinary) with polling status endpoint.",
    },
    {"name": "Categories", "description": "Category list and fixed detail/create routes."},
    {
        "name": "Ads",
        "description": "Banner ads, tracking and admin CRUD. Public ad responses omit creator email.",
    },
    {"name": "Advertisements", "description": "Jobs, tenders and opportunities board."},
    {"name": "Auctions", "description": "Auction listings, bids, and admin management."},
    {"name": "Admin Comments", "description": "Comment moderation (admin role required)."},
    {"name": "Contact", "description": "Public contact form and admin inbox."},
    {"name": "Feedback", "description": "Public feedback widget and admin inbox with summaries."},
    {"name": "Media", "description": "Cloudinary media registry (admin only)."},
    {"name": "Uploads", "description": "Local image uploads (admin only, path-safe delete)."},
    {
        "name": "Newsletter",
        "description": "Subscription, unsubscribe, admin subscriber management, preview, and background broadcast/digest jobs.",
    },
    {"name": "News", "description": "Server-rendered Open Graph redirect page."},
]

app = FastAPI(
    title="Impala News API",
    description=(
        "Python FastAPI port of the Impala News backend. All response envelopes, field names "
        "and status codes follow the Express/Prisma backend, with deliberate fixes for admin "
        "authorization, public PII, draft leakage, search/categories, upload deletion safety, "
        "and background jobs for audio synthesis and newsletter delivery.\n\n"
        "Admin endpoints require a Bearer JWT with role `admin` (or legacy `superadmin`)."
    ),
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
    openapi_tags=OPENAPI_TAGS,
    lifespan=lifespan,
    default_response_class=ExpressJSONResponse,
)

# Middleware: last added runs outermost.
# Order: Security -> CORS -> BodyLimit -> PublicCache -> app.
app.add_middleware(PublicCacheMiddleware)
app.add_middleware(BodyLimitMiddleware)
app.add_middleware(ExpressCorsMiddleware)
app.add_middleware(SecurityHeadersMiddleware)

register_exception_handlers(app)

app.include_router(api_router)
app.include_router(news.router)

app.mount("/uploads", StaticFiles(directory=str(settings.upload_dir)), name="uploads")
app.mount("/static", StaticFiles(directory=str(settings.static_dir)), name="static")

__all__ = ["app"]
