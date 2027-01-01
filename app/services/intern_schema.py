"""Lazy additive schema for the intern workspace (backup parity with Express)."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

DDL = [
    'ALTER TYPE "UserRole" ADD VALUE IF NOT EXISTS \'intern\'',
    'ALTER TYPE "ArticleStatus" ADD VALUE IF NOT EXISTS \'pending_review\'',
    'ALTER TYPE "ArticleStatus" ADD VALUE IF NOT EXISTS \'changes_requested\'',
    'ALTER TYPE "ArticleStatus" ADD VALUE IF NOT EXISTS \'rejected\'',
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS invite_pending BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE articles ADD COLUMN IF NOT EXISTS author_id INTEGER REFERENCES users(id) ON DELETE SET NULL",
    "ALTER TABLE articles ADD COLUMN IF NOT EXISTS submitted_at TIMESTAMP(3)",
    "ALTER TABLE articles ADD COLUMN IF NOT EXISTS review_note TEXT",
    "ALTER TABLE articles ADD COLUMN IF NOT EXISTS reviewed_at TIMESTAMP(3)",
    "ALTER TABLE articles ADD COLUMN IF NOT EXISTS reviewed_by INTEGER REFERENCES users(id) ON DELETE SET NULL",
    "CREATE INDEX IF NOT EXISTS articles_author_id_idx ON articles (author_id)",
    (
        "CREATE TABLE IF NOT EXISTS intern_invites ("
        "id SERIAL PRIMARY KEY, "
        "user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, "
        "email TEXT NOT NULL, "
        "token_hash TEXT NOT NULL UNIQUE, "
        "expires_at TIMESTAMP(3) NOT NULL, "
        "consumed_at TIMESTAMP(3), "
        "created_by INTEGER REFERENCES users(id) ON DELETE SET NULL, "
        "created_at TIMESTAMP(3) NOT NULL DEFAULT (now() AT TIME ZONE 'utc')"
        ")"
    ),
    "CREATE INDEX IF NOT EXISTS intern_invites_user_idx ON intern_invites (user_id)",
    (
        "CREATE TABLE IF NOT EXISTS article_view_daily ("
        "article_id INTEGER NOT NULL REFERENCES articles(id) ON DELETE CASCADE, "
        "day DATE NOT NULL, "
        "views INTEGER NOT NULL DEFAULT 0, "
        "PRIMARY KEY (article_id, day)"
        ")"
    ),
]

_ready = False


async def ensure_intern_schema(session: AsyncSession) -> None:
    """Create intern columns/tables and commit so new enum values are usable."""
    global _ready
    if _ready:
        return
    for statement in DDL:
        await session.execute(text(statement))
    # Enum values added in a transaction are only usable after commit.
    await session.commit()
    _ready = True


async def force_ensure_intern_schema(session: AsyncSession) -> None:
    """Test helper: re-run DDL even if the process already marked it ready."""
    global _ready
    _ready = False
    await ensure_intern_schema(session)


__all__ = ["DDL", "ensure_intern_schema", "force_ensure_intern_schema"]
