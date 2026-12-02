-- <!-- AGENT_HEADER
-- role: code
-- purpose: 188_briefing — the daily email briefing built from okuro sources:
--   settings (design system, ground, time, limit, transport key), recipients,
--   a send log, and a per-item watermark so nothing is briefed twice and
--   nothing is lost when a send fails.
-- index: source_items.briefed_at | briefing_settings | briefing_recipients | briefing_sends
-- AGENT_HEADER_END -->
--
-- WATERMARK, NOT A TIME WINDOW (lesson carried over from the external
-- scanner's briefing): a window silently drops whatever a failed or skipped
-- run did not send; a watermark only delays it. An item is stamped briefed_at
-- only after a real (non-test) send reached at least one recipient.
--
-- The mail password is NEVER stored here: briefing_settings holds the NAME of
-- the keyring entry (password_key) that already holds it.

ALTER TABLE source_items ADD COLUMN briefed_at TEXT;

CREATE TABLE IF NOT EXISTS briefing_settings (
    key    TEXT PRIMARY KEY,
    value  TEXT
);

CREATE TABLE IF NOT EXISTS briefing_recipients (
    email       TEXT PRIMARY KEY,
    name        TEXT,
    enabled     INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS briefing_sends (
    id            TEXT PRIMARY KEY,
    sent_at       TEXT NOT NULL,
    test          INTEGER NOT NULL DEFAULT 0,
    kit           TEXT,
    items         INTEGER NOT NULL DEFAULT 0,
    recipients    INTEGER NOT NULL DEFAULT 0,
    delivered     INTEGER NOT NULL DEFAULT 0,
    outcome       TEXT NOT NULL CHECK (outcome IN ('sent','partial','failed','skipped')),
    error         TEXT
);

CREATE INDEX IF NOT EXISTS idx_briefing_sends_at ON briefing_sends(sent_at);

-- ROLLBACK: DROP TABLE briefing_sends; DROP TABLE briefing_recipients;
--   DROP TABLE briefing_settings; (briefed_at column stays — SQLite < 3.35
--   cannot drop it, and NULL everywhere is inert)
