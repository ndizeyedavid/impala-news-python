# Impala News API (FastAPI)

Python/FastAPI port of the Impala News Express + Prisma backend. It runs side by side with the
legacy `backend/` service and preserves its response envelopes, field names, status codes and
JWT format while adding a few deliberate safety fixes and background jobs.

## Requirements

- Python 3.13 (pinned via `.python-version`; managed by `uv`)
- PostgreSQL (existing Prisma-managed database; this service does **not** run `create_all`)

## Local setup

```powershell
cd fastapi-backend
uv sync
Copy-Item .env.example .env   # then fill in real values
uv run fastapi dev            # or: uv run fastapi run
```

OpenAPI docs: <http://127.0.0.1:8000/docs> (ReDoc at `/redoc`, schema at `/openapi.json`).

### Background-job tables (additive migration)

Audio synthesis and newsletter delivery persist job state in two additive tables:

```powershell
psql "$env:DATABASE_URL" -f sql/001_jobs.sql
```

This only creates `audio_jobs` and `email_jobs` (`CREATE TABLE IF NOT EXISTS`); it does not alter
existing Prisma tables. Apply it before using the audio or newsletter send endpoints.

### Tests

```powershell
uv run pytest
```

The test suite expects a local PostgreSQL copy at `postgresql://postgres@127.0.0.1:5433/impala_pytest`.
External TTS, Cloudinary and Resend calls are mocked in pytest.

## Environment variables

| Variable | Required | Purpose |
|---|---|---|
| `DATABASE_URL` | yes | PostgreSQL URL. Prisma-style `postgresql://`, `sslmode=require`, `channel_binding=require` and `-pooler` URLs are handled. |
| `JWT_SECRET` | yes | HS256 secret shared with legacy tokens. |
| `JWT_EXPIRES_IN` | no | `ms`-style duration, default `7d`. |
| `NODE_ENV` | no | `development` includes `error`/`details` in certain 500 bodies. |
| `PORT` | no | Local listen port fallback used by `/news/:id` (default `4000`). |
| `PUBLIC_API_BASE` | recommended | Public base URL for relative uploads in `/news/:id`, email images/links. |
| `PUBLIC_SITE_BASE` | recommended | Public frontend base URL for canonical links and email CTAs. |
| `RESEND_API_KEY` | no | Resend key. Without it mail is logged only (counts as sent, matching Express). |
| `EMAIL_FROM` | no | Sender header, default `Impala News <news@impalanews.com>`. |
| `CONTACT_INBOX` | no | Contact notification recipient, default `impalanews1@gmail.com`. |
| `EMAIL_LOGO_URL` | no | Overrides `${PUBLIC_API_BASE}/static/email-logo.png`. |
| `TTS_API_URL`, `TTS_API_TOKEN` | for audio | Voice synthesis endpoint and bearer token. |
| `CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_UPLOAD_PRESET` | for audio | Unsigned upload target for generated MP3s. |
| `BROADCAST_OVERRIDE_EMAILS` | testing only | Comma-separated addresses. When set, every newsletter broadcast/digest is delivered only to these addresses instead of real subscribers. Leave unset in production. |
| `FASTAPI_PUBLIC_URL` | cloud | Provided by FastAPI Cloud. |

`uploads/` and `public/` (contains `email-logo.png`) live next to `app/`. The app creates
`uploads/` at startup and serves it at `/uploads`; `public/` is served at `/static`.

## Behaviour and intentional fixes

Response envelopes/field names mirror Express, including its quirks:
- comments are auto-approved (`isApproved: true`) with the legacy `"Comment submitted for moderation"` message;
- every article update with `status: "published"` resets `publishedAt`;
- write routes return `200` (not `204`) and missing records on update/delete return the router's 500 envelope;
- default 404 is Express-style text (`Cannot GET /path`), CORS is wildcard, helmet headers are applied to every response;
- `/news/:id` renders the exact Open Graph meta-refresh page; `/api/health` returns `{ok: true, message: "Prisma API is running"}`.

Deliberate fixes:
- **Admin authorization**: every admin write/read (articles, ads, advertisements, auctions management, comments, contact, feedback, media, uploads, newsletters, categories create) requires a Bearer JWT whose role is `admin` (legacy `superadmin` is also accepted). Bids require any valid JWT. Missing/invalid tokens use the legacy `{message}` bodies.
- **Draft hiding**: anonymous article list/detail/slug/nested-comment reads only see `published` articles. Admin tokens still see drafts (`?status=all|draft|archived` and by id/slug).
- **PII stripping**: public article comments omit `authorEmail`, and public ad reads omit `creator.email`. Admin responses retain them.
- **Fixed routes**: `GET /api/articles/search` (title/content/excerpt, published, case-sensitive contains) and `GET /api/categories/:slug` (category + latest published articles) work; `POST /api/categories` is admin-only and accepts `nameRw` (falls back to `name`).
- **Upload deletion**: `DELETE /api/upload/:filename` rejects path separators, `..`, NUL and any resolved path outside `uploads/`.

## Background jobs (new)

### Article audio

- `POST /api/articles/:id/audio`
  - `200 {success: true, url, cached: true}` when audio already exists.
  - `202 {success: true, status: "queued"|"running", url: null, cached: false}` when a background TTS + Cloudinary job is started or already running.
  - Validation errors match Express (`400 Invalid article ID`, `404 Article not found`, `400 Article has no text to synthesize`, `500 TTS API is not configured`, `500 Cloudinary is not configured`).
- `GET /api/articles/:id/audio/status`
  - `200 {success: true, status: "completed", url}`;
  - `200 {success: true, status: "queued"|"running", url: null}`;
  - `200 {success: false, status: "failed", message, error, detail?}`;
  - `200 {success: true, status: "idle", url: null}` when no job exists.
  - Job state is persisted in `audio_jobs`; a poll arriving after a process restart resumes a `queued`/`running` job.

### Newsletter broadcast/digest

- `POST /api/newsletter/send` and `POST /api/newsletter/send-digest` validate/query synchronously, then:
  - return the legacy synchronous `200` when there are no recipients/articles (`No recipients found.` / `No recent articles to send.`);
  - otherwise create a persisted `email_jobs` row, start delivery and return
    `202 {success: true, status: "queued", jobId, total, sent: 0, failed: 0[, articles]}`.
- `GET /api/newsletter/jobs/:id` (admin) returns `{success: true, job: {id, kind, status, subject, type, audience, total, sent, failed, articleCount, error, createdAt, updatedAt}}`.
  `status` is `queued|running|completed|failed`; delivery runs sequentially per recipient and updates progress after each send. On completion the matching `email_broadcasts` history row is written (`status: "partial"` when any recipient failed).
- `POST /api/newsletter/preview` remains synchronous and identical to Express.
- `BROADCAST_OVERRIDE_EMAILS` redirects recipients (broadcast and digest) to the configured test addresses.

## Deploying to FastAPI Cloud

```powershell
uv run fastapi cloud login
uv run fastapi cloud apps create --name impala-news-api --link
# set required env vars (use --secret for secrets, --no-redeploy to batch)
uv run fastapi cloud env set DATABASE_URL "<neon-url>" --secret --no-redeploy
uv run fastapi cloud env set JWT_SECRET "<secret>" --secret --no-redeploy
# ... other variables from the table above; do NOT set BROADCAST_OVERRIDE_EMAILS in prod
uv run fastapi deploy
```

Suggested production values:
- `PUBLIC_API_BASE` = `https://<your-app>.fastapicloud.com` (no trailing `/api`)
- `PUBLIC_SITE_BASE` = `https://impalanews.com`
- `NODE_ENV` = `production`
- `CONTACT_INBOX` = `impalanews1@gmail.com` (optional; default)
- Leave `BROADCAST_OVERRIDE_EMAILS` unset.

Notes:
- FastAPI Cloud Hobby instances still scale to zero when idle, so the first request after idle may be a cold start. Jobs run as in-process asyncio tasks; `audio_jobs`/`email_jobs` status polling resumes leftover queued/running jobs if an instance restarted.
- Local `/uploads` storage is ephemeral on cloud; existing content uses Cloudinary URLs, and live admin uploads via the frontend go directly to Cloudinary.
- Create admin users with `uv run python scripts/create_admin.py <email> <password> [name]`.

## Express VPS scripts (Ubuntu without systemd)

`scripts/setup_express_vps.sh` provisions the legacy Express backend on an Ubuntu VPS: installs Node.js LTS, nginx and PM2, clones `impala-backend` (or uses `SOURCE_ARCHIVE=/tmp/impala-backend-src.tar.gz` for private repos without VPS Git credentials), installs dependencies, starts the app behind nginx on port 80, configures PM2 log rotation, and adds a `/etc/sandbox_run.sh` boot hook because systemd is unavailable.

```bash
ENV_FILE=/tmp/impala-backend.env DOMAIN=api.example.com LETSENCRYPT_EMAIL=you@example.com \
  bash scripts/setup_express_vps.sh
```

`scripts/setup_https_vps.sh` enables HTTPS on an existing install: installs `certbot` + `cron`, issues a Let's Encrypt certificate with the webroot challenge, rewrites nginx for HTTP→HTTPS redirect + TLS reverse proxy, updates `PUBLIC_API_BASE`, and schedules `certbot renew` twice daily.

```bash
DOMAIN=api.example.com LETSENCRYPT_EMAIL=you@example.com bash scripts/setup_https_vps.sh
# later, with the certificate already issued:
DOMAIN=api.example.com bash scripts/setup_https_vps.sh
```
