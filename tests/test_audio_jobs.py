"""Audio background-job tests using mocked TTS/Cloudinary (no external calls)."""

from __future__ import annotations

import asyncio
import uuid

from app.core.config import settings
from app.services.audio_service import (
    TtsHttpError,
    prepare_article_text,
    split_into_chunks,
)


def _mp3_frame() -> bytes:
    # MPEG-1 Layer III, 128 kbps, 44100 Hz, no padding -> 417 byte frame.
    return b"\xff\xfb\x90\x00" + b"\x00" * (417 - 4)


def test_chunking_and_text_preparation():
    text = " ".join(["word"] * 900)  # > 1500 chars, forced second-pass splits
    chunks = split_into_chunks(text, 1500)
    assert len(chunks) >= 2
    assert all(len(c) <= 1500 for c in chunks)
    assert all(c == c.strip() and c for c in chunks)

    sentences = ("This is a sentence. " * 120).strip()
    chunks2 = split_into_chunks(sentences, 1500)
    assert len(chunks2) >= 2
    assert all(len(c) <= 1500 for c in chunks2)

    assert split_into_chunks("", 1500) == []
    long_text = prepare_article_text("Title", "<p>Body &amp; more</p><script>x</script>")
    assert long_text == "Title. Body & more"
    assert len(prepare_article_text("T" * 40000, "B" * 40000)) == 30000


async def test_audio_validation_cached_and_config_errors(client, admin_headers, db, monkeypatch):
    cached_row = await db.fetchrow("SELECT id, audio_url FROM articles WHERE audio_url IS NOT NULL LIMIT 1")
    assert cached_row is not None
    cached = await client.post(f"/api/articles/{cached_row['id']}/audio")
    assert cached.status_code == 200
    assert cached.json() == {"success": True, "url": cached_row["audio_url"], "cached": True}

    invalid = await client.post("/api/articles/not-a-number/audio")
    assert invalid.status_code == 400
    assert invalid.json() == {"message": "Invalid article ID"}
    missing = await client.post("/api/articles/999999/audio")
    assert missing.status_code == 404
    assert missing.json() == {"message": "Article not found"}

    row = await db.fetchrow("SELECT id FROM articles WHERE audio_url IS NULL LIMIT 1")
    assert row is not None
    article_id = row["id"]

    monkeypatch.setattr(settings, "tts_api_url", None)
    no_tts = await client.post(f"/api/articles/{article_id}/audio")
    assert no_tts.status_code == 500
    assert no_tts.json() == {"message": "TTS API is not configured"}

    monkeypatch.setattr(settings, "tts_api_url", "https://tts.example.test/synthesize")
    monkeypatch.setattr(settings, "tts_api_token", "token")
    monkeypatch.setattr(settings, "cloudinary_cloud_name", None)
    no_cloud = await client.post(f"/api/articles/{article_id}/audio")
    assert no_cloud.status_code == 500
    assert no_cloud.json() == {"message": "Cloudinary is not configured"}


async def test_audio_background_job_success_dedupe_and_cached(client, admin_headers, db, monkeypatch):
    category = (await client.get("/api/categories")).json()["categories"][0]
    suffix = uuid.uuid4().hex[:8]
    title = f"Pytest Audio {suffix}"
    content = "<p>" + ("A" * 1600) + "</p>"
    created = await client.post(
        "/api/articles",
        headers=admin_headers,
        json={
            "title": title,
            "content": content,
            "categoryId": category["id"],
            "authorName": "Audio Tester",
            "status": "published",
        },
    )
    assert created.status_code == 201, created.text
    article_id = created.json()["id"]

    calls: list[str] = []
    frame = _mp3_frame()
    uploaded: list[tuple[bytes, int]] = []

    async def fake_call_tts(_client, chunk):
        calls.append(chunk)
        await asyncio.sleep(0.1)
        return frame

    async def fake_upload(data, aid):
        uploaded.append((data, aid))
        return f"https://res.cloudinary.com/demo/video/upload/article-{aid}.mp3"

    monkeypatch.setattr("app.services.audio_service.call_tts", fake_call_tts)
    monkeypatch.setattr("app.services.audio_service.upload_audio_to_cloudinary", fake_upload)
    try:
        first, second = await asyncio.gather(
            client.post(f"/api/articles/{article_id}/audio"),
            client.post(f"/api/articles/{article_id}/audio"),
        )
        assert first.status_code == 202, first.text
        assert second.status_code == 202, second.text
        assert first.json()["success"] is True
        assert first.json()["cached"] is False
        assert first.json()["status"] in ("queued", "running")
        assert second.json()["status"] in ("queued", "running")

        final = None
        for _ in range(200):
            status = await client.get(f"/api/articles/{article_id}/audio/status")
            assert status.status_code == 200
            body = status.json()
            if body["status"] in ("completed", "failed"):
                final = body
                break
            await asyncio.sleep(0.05)
        assert final is not None
        assert final["success"] is True
        assert final["status"] == "completed"
        expected_url = f"https://res.cloudinary.com/demo/video/upload/article-{article_id}.mp3"
        assert final["url"] == expected_url
        expected_chunks = split_into_chunks(prepare_article_text(title, content))
        assert len(calls) == len(expected_chunks)  # one job despite concurrent POSTs
        assert len(uploaded) == 1 and len(uploaded[0][0]) == len(expected_chunks) * len(frame)
        row = await db.fetchrow("SELECT audio_url FROM articles WHERE id = $1", article_id)
        assert row["audio_url"] == expected_url

        cached = await client.post(f"/api/articles/{article_id}/audio")
        assert cached.status_code == 200
        assert cached.json() == {"success": True, "url": expected_url, "cached": True}
        status_cached = await client.get(f"/api/articles/{article_id}/audio/status")
        assert status_cached.json() == {
            "success": True,
            "status": "completed",
            "url": expected_url,
        }
    finally:
        await client.delete(f"/api/articles/{article_id}", headers=admin_headers)
        await db.execute("DELETE FROM audio_jobs WHERE article_id = $1", article_id)


async def test_audio_status_resumes_stale_queued_job(client, admin_headers, db, monkeypatch):
    category = (await client.get("/api/categories")).json()["categories"][0]
    suffix = uuid.uuid4().hex[:8]
    created = await client.post(
        "/api/articles",
        headers=admin_headers,
        json={
            "title": f"Pytest Audio Resume {suffix}",
            "content": "<p>Resume a queued audio job after a restart.</p>",
            "categoryId": category["id"],
            "authorName": "Audio Tester",
            "status": "published",
        },
    )
    article_id = created.json()["id"]
    await db.execute(
        "INSERT INTO audio_jobs (article_id, status, error, created_at, updated_at) "
        "VALUES ($1, 'queued', NULL, (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'))",
        article_id,
    )

    async def ok_call_tts(_client, _chunk):
        return _mp3_frame()

    async def ok_upload(_data, aid):
        return f"https://res.cloudinary.com/demo/video/upload/resumed-{aid}.mp3"

    monkeypatch.setattr("app.services.audio_service.call_tts", ok_call_tts)
    monkeypatch.setattr("app.services.audio_service.upload_audio_to_cloudinary", ok_upload)
    try:
        idle_before = (await client.get(f"/api/articles/{article_id}/audio/status")).json()
        assert idle_before["status"] in ("queued", "running", "completed")
        final = None
        for _ in range(200):
            body = (await client.get(f"/api/articles/{article_id}/audio/status")).json()
            if body["status"] in ("completed", "failed"):
                final = body
                break
            await asyncio.sleep(0.05)
        assert final is not None
        assert final["status"] == "completed"
        assert final["url"] == f"https://res.cloudinary.com/demo/video/upload/resumed-{article_id}.mp3"
    finally:
        await client.delete(f"/api/articles/{article_id}", headers=admin_headers)
        await db.execute("DELETE FROM audio_jobs WHERE article_id = $1", article_id)


async def test_audio_background_job_failure(client, admin_headers, db, monkeypatch):
    category = (await client.get("/api/categories")).json()["categories"][0]
    suffix = uuid.uuid4().hex[:8]
    created = await client.post(
        "/api/articles",
        headers=admin_headers,
        json={
            "title": f"Pytest Audio Fail {suffix}",
            "content": "<p>Some article body for synthesis.</p>",
            "categoryId": category["id"],
            "authorName": "Audio Tester",
            "status": "published",
        },
    )
    article_id = created.json()["id"]

    import app.services.audio_service as audio_service

    original_synthesize = audio_service.synthesize_chunk

    async def failing_synthesize(_client, _chunk):
        raise TtsHttpError("TTS upstream 500: " + "x" * 400, status=500)

    monkeypatch.setattr(audio_service, "synthesize_chunk", failing_synthesize)
    try:
        started = await client.post(f"/api/articles/{article_id}/audio")
        assert started.status_code == 202
        final = None
        for _ in range(200):
            status = await client.get(f"/api/articles/{article_id}/audio/status")
            body = status.json()
            if body["status"] in ("completed", "failed"):
                final = body
                break
            await asyncio.sleep(0.05)
        assert final is not None
        assert final["success"] is False
        assert final["status"] == "failed"
        assert final["message"] == "Voice synthesis failed"
        assert final["detail"].startswith("TTS upstream 500:")
        assert len(final["detail"]) <= 200
        row = await db.fetchrow("SELECT audio_url FROM articles WHERE id = $1", article_id)
        assert row["audio_url"] is None

        # Retrying after a failure starts a fresh job.
        async def ok_call_tts(_client, _chunk):
            return _mp3_frame()

        async def ok_upload(_data, aid):
            return f"https://res.cloudinary.com/demo/video/upload/article-{aid}.mp3"

        monkeypatch.setattr(audio_service, "synthesize_chunk", original_synthesize)
        monkeypatch.setattr(audio_service, "call_tts", ok_call_tts)
        monkeypatch.setattr(audio_service, "upload_audio_to_cloudinary", ok_upload)
        retry = await client.post(f"/api/articles/{article_id}/audio")
        assert retry.status_code == 202
        final_ok = None
        for _ in range(200):
            body = (await client.get(f"/api/articles/{article_id}/audio/status")).json()
            if body["status"] in ("completed", "failed"):
                final_ok = body
                break
            await asyncio.sleep(0.05)
        assert final_ok is not None and final_ok["status"] == "completed"
    finally:
        await client.delete(f"/api/articles/{article_id}", headers=admin_headers)
        await db.execute("DELETE FROM audio_jobs WHERE article_id = $1", article_id)
