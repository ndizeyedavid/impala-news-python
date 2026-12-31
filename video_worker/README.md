# Impala News video worker

Standalone motion-graphic short-video renderer for Impala News.

## What it does

1. Receives an article payload on `POST /render`, queues a render job and
   returns `{ "jobId": "..." }` immediately.
2. Uses Groq (or DeepSeek when configured) to write a 4-scene English script.
3. Uses the existing TTS provider to generate English voiceover per scene.
4. Downloads the article cover and inline images.
5. Renders 720x1280 vertical scenes with ffmpeg: cover crop, subtle motion,
   caption subtitles, Impala News watermark, hook line and red CTA badge.
6. Concatenates scenes, uploads MP4 and thumbnail to Cloudinary.
7. Returns video URL, thumbnail URL, duration, script, provider and model.

## Requirements

- Python 3.8+
- `ffmpeg` with `libx264`, `drawtext`, `ass`, `zoompan`
- DejaVu fonts at `/usr/share/fonts/truetype/dejavu`
- Outbound internet access to AI, TTS, Cloudinary and article image URLs

It uses only the Python standard library. No pip install needed on the VPS.

## Run

```bash
cp .env.example .env
# fill env values
nohup python3 server.py >>/var/log/impala-video-worker.log 2>&1 &
```

Health check:

```bash
curl http://127.0.0.1/health
```

Render request (returns a job id right away):

```bash
curl -X POST http://127.0.0.1/render \
  -H "Authorization: Bearer $WORKER_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"article":{"id":1,"title":"...","content":"<p>...</p>","imageUrl":"..."}}'

curl http://127.0.0.1/job/<jobId> -H "Authorization: Bearer $WORKER_TOKEN"
```

`GET /job/<jobId>` returns `status` as `queued`, `rendering`, `ready` or
`failed`. When ready, `result` holds `videoUrl`, `thumbnailUrl`, `duration`,
`script`, `provider` and `model`.

## Swap AI provider to DeepSeek

Edit `.env`:

```env
AI_PROVIDER=deepseek
DEEPSEEK_API_KEY=your-key
DEEPSEEK_MODEL=deepseek-chat
DEEPSEEK_API_URL=https://api.deepseek.com/chat/completions
```

Then restart the worker process.
