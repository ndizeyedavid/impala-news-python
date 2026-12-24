"""Article audio pipeline: text prep, chunking, TTS, MP3 join, Cloudinary, jobs."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

import httpx
from sqlalchemy import update

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.jsutil import utcnow
from app.models.communications import AudioJob
from app.models.content import Article
from app.services.mp3 import join_mp3
from app.services.text import strip_html

logger = logging.getLogger("impala.audio")

MAX_TEXT_CHARS = 30000
CHUNK_SIZE = 1500
_SENTENCE_RE = re.compile(r"""[^.!?]+[.!?]+["')\]]*\s*|[^.!?]+$""")


class TtsHttpError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class AudioJobFailure(Exception):
    def __init__(self, message: str, detail: str | None = None):
        super().__init__(message)
        self.message = message
        self.detail = detail


def prepare_article_text(title: str | None, content: str | None) -> str:
    body = strip_html(content or "")
    pieces = [piece for piece in (title or "", body) if piece]
    return ". ".join(pieces)[:MAX_TEXT_CHARS]


def split_into_chunks(full_text: str, max_len: int = CHUNK_SIZE) -> list[str]:
    """1:1 port of the Express splitIntoChunks helper."""
    if not full_text:
        return []
    sentences = _SENTENCE_RE.findall(full_text) or [full_text]
    chunks: list[str] = []
    current = ""
    for sentence in sentences:
        if len(current + sentence) > max_len and current.strip():
            chunks.append(current.strip())
            current = sentence
        else:
            current += sentence
    if current.strip():
        chunks.append(current.strip())

    result: list[str] = []
    for chunk in chunks:
        rest = chunk
        while len(rest) > max_len:
            cut = rest.rfind(" ", 0, max_len + 1)
            if cut < max_len * 0.5:
                cut = max_len
            result.append(rest[:cut].strip())
            rest = rest[cut:].strip()
        if rest:
            result.append(rest)
    return result


async def call_tts(client: httpx.AsyncClient, chunk: str) -> bytes:
    url = settings.tts_api_url or ""
    token = settings.tts_api_token or ""
    try:
        response = await client.post(
            url,
            headers={"Authorization": f"Bearer {token}"},
            json={"text": chunk, "lang": "rw", "response_format": "mp3", "speed": 1, "gender": "female"},
        )
    except httpx.HTTPError as exc:
        raise TtsHttpError(str(exc) or "TTS request failed") from exc
    if response.status_code < 200 or response.status_code >= 300:
        text = ""
        try:
            text = response.text
        except Exception:
            text = ""
        raise TtsHttpError(f"TTS upstream {response.status_code}: {text}", status=response.status_code)
    return response.content


async def synthesize_chunk(client: httpx.AsyncClient, chunk: str) -> bytes:
    try:
        return await call_tts(client, chunk)
    except TtsHttpError as exc:
        if exc.status is not None and 400 <= exc.status < 500:
            raise
        await asyncio.sleep(0.8)
        return await call_tts(client, chunk)


async def upload_audio_to_cloudinary(data: bytes, article_id: int) -> str:
    cloud = settings.cloudinary_cloud_name or ""
    preset = settings.cloudinary_upload_preset or ""
    if not cloud or not preset:
        raise AudioJobFailure("Cloudinary is not configured")
    url = f"https://api.cloudinary.com/v1_1/{cloud}/auto/upload"
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=15.0)) as client:
            response = await client.post(
                url,
                data={"upload_preset": preset},
                files={"file": (f"article-{article_id}.mp3", data, "audio/mpeg")},
            )
        try:
            payload = response.json()
        except Exception:
            payload = {}
        secure_url = payload.get("secure_url") if isinstance(payload, dict) else None
        if not (200 <= response.status_code < 300) or not secure_url:
            logger.error("Cloudinary upload failed: status=%s body=%s", response.status_code, payload)
            raise AudioJobFailure("Audio upload failed")
        return str(secure_url)
    except AudioJobFailure:
        raise
    except Exception as exc:
        logger.error("Cloudinary upload failed: %s", exc)
        raise AudioJobFailure("Audio upload failed") from exc


async def run_audio_pipeline(article_id: int) -> str:
    """Synthesize + upload + persist audio for one article. Raises AudioJobFailure."""
    async with SessionLocal() as session:
        article = await session.get(Article, article_id)
        if article is None:
            raise AudioJobFailure("Article not found")
        if article.audio_url:
            return article.audio_url
        text = prepare_article_text(article.title, article.content)

    if not settings.tts_api_url or not settings.tts_api_token:
        raise AudioJobFailure("TTS API is not configured")
    if not settings.cloudinary_cloud_name or not settings.cloudinary_upload_preset:
        raise AudioJobFailure("Cloudinary is not configured")
    if not text:
        raise AudioJobFailure("Article has no text to synthesize")

    chunks = split_into_chunks(text)
    parts: list[bytes] = []
    try:
        timeout = httpx.Timeout(300.0, connect=15.0, write=60.0, pool=30.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            for chunk in chunks:
                parts.append(await synthesize_chunk(client, chunk))
        joined = join_mp3(parts)
    except AudioJobFailure:
        raise
    except Exception as exc:
        logger.error("TTS synthesis failed for article %s: %s", article_id, exc)
        raise AudioJobFailure("Voice synthesis failed", str(exc)[:200]) from exc

    secure_url = await upload_audio_to_cloudinary(joined, article_id)
    async with SessionLocal() as session:
        await session.execute(
            update(Article).where(Article.id == article_id).values(audio_url=secure_url, updated_at=utcnow())
        )
        await session.commit()
    return secure_url


def _encode_failure(message: str, detail: str | None = None) -> str:
    return json.dumps({"message": message, "detail": detail}, ensure_ascii=False)


def decode_failure(raw: str | None) -> tuple[str, str | None]:
    if not raw:
        return "Server error", None
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return str(data.get("message") or "Server error"), data.get("detail")
    except Exception:
        pass
    return raw, None


class AudioJobManager:
    """Runs audio generation as an asyncio task and persists status in audio_jobs."""

    def __init__(self) -> None:
        self._tasks: dict[int, asyncio.Task[Any]] = {}
        self._lock = asyncio.Lock()

    def is_running(self, article_id: int) -> bool:
        task = self._tasks.get(article_id)
        return bool(task and not task.done())

    async def start(self, article_id: int) -> str:
        """Ensure a job is running; returns the current status string."""
        async with self._lock:
            existing_task = self._tasks.get(article_id)
            if existing_task and not existing_task.done():
                async with SessionLocal() as session:
                    row = await session.get(AudioJob, article_id)
                    return (
                        row.status if row is not None and row.status in ("queued", "running") else "running"
                    )

            now = utcnow()
            async with SessionLocal() as session:
                row = await session.get(AudioJob, article_id)
                if row is None:
                    row = AudioJob(
                        article_id=article_id, status="queued", error=None, created_at=now, updated_at=now
                    )
                    session.add(row)
                else:
                    row.status = "queued"
                    row.error = None
                    row.updated_at = now
                await session.commit()

            task = asyncio.create_task(self._run(article_id))
            self._tasks[article_id] = task
            task.add_done_callback(lambda finished, aid=article_id: self._cleanup(aid, finished))
            return "queued"

    def _cleanup(self, article_id: int, task: asyncio.Task[Any]) -> None:
        if self._tasks.get(article_id) is task:
            self._tasks.pop(article_id, None)

    async def _set_job(self, article_id: int, status: str, error: str | None) -> None:
        async with SessionLocal() as session:
            await session.execute(
                update(AudioJob)
                .where(AudioJob.article_id == article_id)
                .values(status=status, error=error, updated_at=utcnow())
            )
            await session.commit()

    async def _run(self, article_id: int) -> None:
        await self._set_job(article_id, "running", None)
        try:
            await run_audio_pipeline(article_id)
        except AudioJobFailure as exc:
            logger.error("Audio job failed for article %s: %s %s", article_id, exc.message, exc.detail or "")
            await self._set_job(article_id, "failed", _encode_failure(exc.message, exc.detail))
        except asyncio.CancelledError:
            await self._set_job(article_id, "failed", _encode_failure("Server error", "Job cancelled"))
            raise
        except Exception as exc:
            logger.exception("Unexpected audio job error for article %s", article_id)
            await self._set_job(article_id, "failed", _encode_failure("Server error", str(exc)[:200]))
        else:
            await self._set_job(article_id, "completed", None)

    async def cancel_all(self) -> None:
        tasks = [task for task in self._tasks.values() if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


audio_job_manager = AudioJobManager()

__all__ = [
    "AudioJobFailure",
    "AudioJobManager",
    "audio_job_manager",
    "decode_failure",
    "prepare_article_text",
    "run_audio_pipeline",
    "split_into_chunks",
]
