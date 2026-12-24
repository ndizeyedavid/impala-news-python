"""Background audio-generation endpoints for articles."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.core.config import settings
from app.core.deps import SessionDep
from app.core.errors import ApiError
from app.core.http import api_guard
from app.core.jsutil import js_parse_int
from app.models.communications import AudioJob
from app.models.content import Article
from app.services.audio_service import (
    audio_job_manager,
    decode_failure,
    prepare_article_text,
)

router = APIRouter(prefix="/articles", tags=["Article Audio"])


@router.post("/{article_id}/audio", summary="Start or reuse audio synthesis for an article")
async def generate_article_audio(article_id: str, session: SessionDep) -> Any:
    async with api_guard({"message": "Server error"}):
        parsed_id = js_parse_int(article_id)
        if parsed_id is None:
            raise ApiError(400, {"message": "Invalid article ID"})
        article = await session.get(Article, parsed_id)
        if article is None:
            raise ApiError(404, {"message": "Article not found"})
        if article.audio_url:
            return {"success": True, "url": article.audio_url, "cached": True}
        if not settings.tts_api_url or not settings.tts_api_token:
            raise ApiError(500, {"message": "TTS API is not configured"})
        if not settings.cloudinary_cloud_name or not settings.cloudinary_upload_preset:
            raise ApiError(500, {"message": "Cloudinary is not configured"})
        text = prepare_article_text(article.title, article.content)
        if not text:
            raise ApiError(400, {"message": "Article has no text to synthesize"})
        status = await audio_job_manager.start(parsed_id)
        return JSONResponse(
            status_code=202,
            content={"success": True, "status": status, "url": None, "cached": False},
            media_type="application/json; charset=utf-8",
        )


@router.get("/{article_id}/audio/status", summary="Poll audio synthesis status")
async def article_audio_status(article_id: str, session: SessionDep) -> Any:
    async with api_guard({"message": "Server error"}):
        parsed_id = js_parse_int(article_id)
        if parsed_id is None:
            raise ApiError(400, {"message": "Invalid article ID"})
        article = await session.get(Article, parsed_id)
        if article is None:
            raise ApiError(404, {"message": "Article not found"})
        if article.audio_url:
            return {"success": True, "status": "completed", "url": article.audio_url}

        job = await session.get(AudioJob, parsed_id)
        if (
            job is not None
            and job.status in ("queued", "running")
            and not audio_job_manager.is_running(parsed_id)
        ):
            await audio_job_manager.start(parsed_id)
            session.expire_all()
            job = await session.get(AudioJob, parsed_id)

        if job is None:
            return {"success": True, "status": "idle", "url": None}
        if job.status in ("queued", "running"):
            return {"success": True, "status": job.status, "url": None}
        if job.status == "completed":
            await session.refresh(article)
            if article.audio_url:
                return {"success": True, "status": "completed", "url": article.audio_url}
            return {"success": True, "status": "idle", "url": None}
        message, detail = decode_failure(job.error)
        payload: dict[str, Any] = {
            "success": False,
            "status": "failed",
            "message": message,
            "error": message,
        }
        if detail is not None:
            payload["detail"] = detail
        return payload


__all__ = ["router"]
