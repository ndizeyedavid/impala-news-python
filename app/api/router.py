"""Top-level /api router aggregating every domain router."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.routers import (
    admin_changelog,
    ads,
    advertisements,
    ai,
    article_audio,
    article_comments,
    articles,
    auctions,
    auth,
    categories,
    comments,
    contact,
    feedback,
    health,
    interns,
    media,
    newsletter,
    popups,
    shorts,
    upload,
)

api_router = APIRouter(prefix="/api")
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(admin_changelog.router)
api_router.include_router(interns.router)
api_router.include_router(articles.router)
api_router.include_router(shorts.router)
api_router.include_router(ai.articles_router)
api_router.include_router(ai.router)
api_router.include_router(ai.chat_router)
api_router.include_router(article_comments.router)
api_router.include_router(article_audio.router)
api_router.include_router(categories.router)
api_router.include_router(ads.router)
api_router.include_router(advertisements.router)
api_router.include_router(auctions.router)
api_router.include_router(comments.router)
api_router.include_router(contact.router)
api_router.include_router(feedback.router)
api_router.include_router(media.router)
api_router.include_router(upload.router)
api_router.include_router(newsletter.router)
api_router.include_router(popups.router)

__all__ = ["api_router"]
