-- <!-- AGENT_HEADER
-- role: code
-- purpose: 263_owner_notices — every owner notice as ONE item per problem
--   (owner ruling 2026-11-03, option A of the phone-push audit). One row per
--   notice dedupe_key: a re-fire updates it, the source's "fixed", a per-source
--   TTL or the owner's dismiss closes it, and a problem back within 24 h
--   reopens the same row. okuro.notify.owner writes it; the human queue's
--   `notice` kind reads its open rows.
-- index: content
-- AGENT_HEADER_END -->
--
-- id            the notice's dedupe_key — the problem's identity
-- status        open · resolved (fixed / ttl) · dismissed (the owner)
-- episode       +1 each time the row opens again; the inbox row is
--               "<id>@<episode>", so a reopened item is a fresh inbox row
--               even after the owner dismissed the last one
-- top_severity  the loudest severity seen; only a louder one pushes again
-- push          this episode's phone push: '' (none) · held (quiet hours, in
--               the morning push) · pending (failed, retried) · sent ·
--               skipped (no device) · refused · suppressed
-- gone_at       a dismissed problem the source reported fixed (or whose TTL
--               lapsed) — from then on its return counts as a reopen
-- Times are epoch seconds (REAL): the lifecycle is arithmetic on them.
--
-- Empty on every install until a source raises an owner notice.

CREATE TABLE IF NOT EXISTS owner_notices (
    id            TEXT PRIMARY KEY,
    source        TEXT NOT NULL DEFAULT '',
    headline      TEXT NOT NULL,
    action        TEXT NOT NULL,
    details       TEXT NOT NULL DEFAULT '',
    link          TEXT NOT NULL DEFAULT '',
    severity      TEXT NOT NULL,
    top_severity  TEXT NOT NULL,
    notice        TEXT NOT NULL DEFAULT '{}',
    status        TEXT NOT NULL DEFAULT 'open'
                  CHECK (status IN ('open', 'resolved', 'dismissed')),
    episode       INTEGER NOT NULL DEFAULT 1,
    count         INTEGER NOT NULL DEFAULT 1,
    first_seen    REAL NOT NULL,
    opened_at     REAL NOT NULL,
    last_seen     REAL NOT NULL,
    ttl_s         REAL,
    resolved_at   REAL,
    resolved_by   TEXT,
    gone_at       REAL,
    push          TEXT NOT NULL DEFAULT '',
    pushed_at     REAL,
    held_at       REAL,
    push_error    TEXT
);

CREATE INDEX IF NOT EXISTS idx_owner_notices_status ON owner_notices(status);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP INDEX IF EXISTS idx_owner_notices_status;
--   DROP TABLE IF EXISTS owner_notices;
