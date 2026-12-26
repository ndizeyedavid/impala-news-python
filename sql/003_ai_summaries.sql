-- AI-generated article summaries (cached per article + language + content hash).
-- Additive migration; safe to run more than once.
CREATE TABLE IF NOT EXISTS article_ai_summaries (
  id SERIAL PRIMARY KEY,
  article_id INTEGER NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
  language TEXT NOT NULL,
  output_language TEXT,
  content_hash TEXT NOT NULL,
  summary TEXT NOT NULL,
  key_points JSONB NOT NULL DEFAULT '[]'::jsonb,
  important_details JSONB NOT NULL DEFAULT '[]'::jsonb,
  model TEXT,
  created_at TIMESTAMP(3) NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
  updated_at TIMESTAMP(3) NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
  UNIQUE (article_id, language)
);

CREATE INDEX IF NOT EXISTS article_ai_summaries_article_idx
  ON article_ai_summaries (article_id);
