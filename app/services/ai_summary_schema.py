"""Lazy additive schema for editable AI summaries and reader feedback.

Keeps parity with the Express backend and avoids a separate migration step on
existing deployments. Safe to run repeatedly.
"""

from __future__ import annotations

from sqlalchemy import text

from app.core.database import engine

DDL = (
    """
    ALTER TABLE article_ai_summaries
      ADD COLUMN IF NOT EXISTS is_edited BOOLEAN NOT NULL DEFAULT FALSE
    """,
    """
    ALTER TABLE article_ai_summaries
      ADD COLUMN IF NOT EXISTS edited_at TIMESTAMP(3)
    """,
    """
    ALTER TABLE article_ai_summaries
      ADD COLUMN IF NOT EXISTS edited_by TEXT
    """,
    """
    CREATE TABLE IF NOT EXISTS article_ai_summary_feedback (
      id SERIAL PRIMARY KEY,
      summary_id INTEGER NOT NULL REFERENCES article_ai_summaries(id) ON DELETE CASCADE,
      visitor_id TEXT NOT NULL,
      vote TEXT NOT NULL,
      reason TEXT,
      created_at TIMESTAMP(3) NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
      updated_at TIMESTAMP(3) NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
      UNIQUE (summary_id, visitor_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS article_ai_summary_feedback_summary_idx
      ON article_ai_summary_feedback (summary_id, vote)
    """,
)

_table_ready = False


async def ensure_ai_summary_schema() -> None:
    global _table_ready
    if _table_ready:
        return
    async with engine.begin() as conn:
        for statement in DDL:
            await conn.execute(text(statement))
    _table_ready = True


__all__ = ["DDL", "ensure_ai_summary_schema"]
