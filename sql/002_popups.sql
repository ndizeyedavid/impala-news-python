-- Admin-managed popups / announcements for the public site (additive).
CREATE TABLE IF NOT EXISTS popups (
  id SERIAL PRIMARY KEY,
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  image_url TEXT,
  cta_label TEXT,
  cta_url TEXT,
  cta_action TEXT NOT NULL DEFAULT 'link',
  format TEXT NOT NULL DEFAULT 'modal',
  page_target TEXT NOT NULL DEFAULT 'all',
  category_slug TEXT,
  trigger_type TEXT NOT NULL DEFAULT 'delay',
  trigger_value INTEGER NOT NULL DEFAULT 5,
  frequency TEXT NOT NULL DEFAULT 'once_per_session',
  priority INTEGER NOT NULL DEFAULT 0,
  starts_at TIMESTAMP(3),
  ends_at TIMESTAMP(3),
  is_active BOOLEAN NOT NULL DEFAULT true,
  impressions INTEGER NOT NULL DEFAULT 0,
  clicks INTEGER NOT NULL DEFAULT 0,
  dismissals INTEGER NOT NULL DEFAULT 0,
  created_at TIMESTAMP(3) NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
  updated_at TIMESTAMP(3) NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);

CREATE INDEX IF NOT EXISTS popups_active_priority_idx ON popups (is_active, priority DESC);
