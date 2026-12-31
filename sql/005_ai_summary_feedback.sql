-- Admin editing metadata and anonymous reader feedback for AI summaries.
-- Additive migration; safe to run more than once.
ALTER TABLE article_ai_summaries
  ADD COLUMN IF NOT EXISTS is_edited BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE article_ai_summaries
  ADD COLUMN IF NOT EXISTS edited_at TIMESTAMP(3);
ALTER TABLE article_ai_summaries
  ADD COLUMN IF NOT EXISTS edited_by TEXT;

CREATE TABLE IF NOT EXISTS article_ai_summary_feedback (
  id SERIAL PRIMARY KEY,
  summary_id INTEGER NOT NULL REFERENCES article_ai_summaries(id) ON DELETE CASCADE,
  visitor_id TEXT NOT NULL,
  vote TEXT NOT NULL,
  reason TEXT,
  created_at TIMESTAMP(3) NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
  updated_at TIMESTAMP(3) NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
  UNIQUE (summary_id, visitor_id)
);

CREATE INDEX IF NOT EXISTS article_ai_summary_feedback_summary_idx
  ON article_ai_summary_feedback (summary_id, vote);
