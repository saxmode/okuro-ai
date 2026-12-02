-- <!-- AGENT_HEADER
-- role: code
-- purpose: 252_studio_readings — okuro-studio v2 S2-a: a Thing dropped in
--   Studio (a picture, or words) is READ into at most 5 handles plus a short
--   description by a local reader engine (media/studio_reader.py), and the
--   reading is kept so the same question is never asked twice:
--   studio_readings is the cache, keyed by what was read and how —
--   UNIQUE(content_sha, reader_version, lens, focus_key). studio_lenses holds
--   the user's own questions ("energy", "80s-ness"), reusable on every Thing.
--   An isolated store (okuro.extensions.isolation TABLES + _MIGRATIONS) runs
--   this file too, so a reading made inside an isolation lives in that
--   isolation's store, never in okuro.db. Nothing here is a Made item (D10).
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. Placeholder: next free at merge; renumber if another lands first
-- (the runner refuses a gap or a shared number — db/sqlite.py _check_gap).
-- A renumber touches three places: this file's name, isolation._MIGRATIONS,
-- and the ROLLBACK line below.
--
-- RE-RUNNABLE. extensions/isolation.store() executes this file on every
-- process open of an isolation's store, so every statement is IF NOT EXISTS
-- (no ALTER, no data rewrite).
--
-- studio_readings  read/written only by media/studio_reader.py (through
--                  isolation.scoped_db), HTTP in orchestrator/api/studio_reader_api.py
-- studio_lenses    the same module and router

CREATE TABLE IF NOT EXISTS studio_readings (
    id             TEXT PRIMARY KEY,                       -- uuid4
    asset_id       TEXT,                                   -- the store item first read (NULL: typed words)
    content_sha    TEXT NOT NULL,                          -- sha256 of the picture's bytes / the words
    thing          TEXT NOT NULL,                          -- picture | words
    words          TEXT,                                   -- typed words read (NULL for an asset) — kept so a
                                                           -- reading cut by a restart can be asked again
    reader         TEXT NOT NULL,                          -- engine (bundle id) that reads
    reader_version TEXT NOT NULL,                          -- hash(engine, prompt v, grammar v, picture size)
    lens           TEXT NOT NULL DEFAULT '',               -- '' or canonical JSON {name, question}
    focus_key      TEXT NOT NULL DEFAULT '',               -- '' or sha of the canonical focus
    focus          TEXT,                                   -- JSON {text} as asked, or NULL
    handles        TEXT,                                   -- JSON [{name, peek}] once done
    description    TEXT,
    ms             INTEGER,                                -- wall time of the read that answered
    state          TEXT NOT NULL DEFAULT 'waiting',        -- waiting | reading | done | failed | refused
    says           TEXT,                                   -- the line a person sees while it is not done
    error          TEXT,                                   -- why it failed or was refused
    created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (content_sha, reader_version, lens, focus_key)
);

CREATE INDEX IF NOT EXISTS idx_studio_readings_asset
    ON studio_readings(asset_id);

CREATE TABLE IF NOT EXISTS studio_lenses (
    id         TEXT PRIMARY KEY,                           -- uuid4
    name       TEXT NOT NULL COLLATE NOCASE UNIQUE,        -- "energy"
    question   TEXT NOT NULL,                              -- what the reader is asked
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- ROLLBACK (statements, not a file — this repo has no rollback files):
--   DROP INDEX IF EXISTS idx_studio_readings_asset;
--   DROP TABLE IF EXISTS studio_readings;
--   DROP TABLE IF EXISTS studio_lenses;
--   DELETE FROM _migrations WHERE name = '252_studio_readings.sql';
