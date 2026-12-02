-- <!-- AGENT_HEADER
-- role: code
-- purpose: 187_sources — okuro-native social/media source scanning. A user
--   registers a creator, a link or a collection; okuro polls it on a cadence,
--   transcribes what it finds, extracts knowledge + tasks, and records every
--   run so liveness is observable. Replaces the external scanner
--   stack (decision 258e5cfb, report 3111c775).
-- index: sources | source_items | source_runs
-- AGENT_HEADER_END -->
--
-- Liveness contract (memory bd5f1daf): a run that fetched below expected_min is
-- 'stale', never 'ok'; STALE_TO_DEAD consecutive stale runs -> 'dead' -> ONE
-- signal; recovery -> ONE more. "Fetch raised" and "fetch returned empty" are
-- kept apart in source_runs.error so an alert is actionable.
--
-- Item identity is (platform, platform_id): the same video saved into two
-- collections or posted by a followed creator AND pasted as a link is ONE item
-- and is processed ONCE. "New" means first sight by okuro, never the platform's
-- post date (memory: favourites first-sight gotcha).
--
-- Additive. okuro.sources.store also runs these statements (all IF NOT EXISTS).

CREATE TABLE IF NOT EXISTS sources (
    id              TEXT PRIMARY KEY,
    kind            TEXT NOT NULL CHECK (kind IN ('creator','link','collection')),
    platform        TEXT NOT NULL,              -- tiktok | youtube | x | instagram | web
    url             TEXT NOT NULL,              -- canonical url polled
    handle          TEXT,                       -- @name for a creator, else NULL
    label           TEXT,                       -- what the user calls it
    project         TEXT,                       -- okuro project the output lands in
    cadence_min     INTEGER NOT NULL DEFAULT 360,
    expected_min    INTEGER NOT NULL DEFAULT 0, -- 0 = an empty fetch is normal (quiet creator)
    enabled         INTEGER NOT NULL DEFAULT 1,
    secret_key      TEXT,                       -- keyring entry (e.g. a cookie) — never the value
    health          TEXT NOT NULL DEFAULT 'new' CHECK (health IN ('new','ok','stale','dead')),
    stale_runs      INTEGER NOT NULL DEFAULT 0,
    last_error      TEXT,
    last_polled_at  TEXT,
    last_ok_at      TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE (platform, url)
);

CREATE TABLE IF NOT EXISTS source_items (
    id              TEXT PRIMARY KEY,
    source_id       TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    platform        TEXT NOT NULL,
    platform_id     TEXT NOT NULL,
    url             TEXT NOT NULL,
    title           TEXT,
    author          TEXT,
    posted_at       TEXT,
    first_seen_at   TEXT NOT NULL,
    -- new -> transcribed -> done | skipped | failed
    stage           TEXT NOT NULL DEFAULT 'new'
                    CHECK (stage IN ('new','transcribed','done','skipped','failed')),
    attempts        INTEGER NOT NULL DEFAULT 0,
    error           TEXT,
    transcript_path TEXT,                       -- markdown in the sources library (cortex-indexed)
    extraction      TEXT,                       -- JSON from the extractor
    routed_to       TEXT,                       -- todos | thoughts | none
    target_id       TEXT,
    updated_at      TEXT NOT NULL,
    UNIQUE (platform, platform_id)
);

CREATE INDEX IF NOT EXISTS idx_source_items_stage ON source_items(stage, first_seen_at);
CREATE INDEX IF NOT EXISTS idx_source_items_source ON source_items(source_id);

CREATE TABLE IF NOT EXISTS source_runs (
    id              TEXT PRIMARY KEY,
    source_id       TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    found           INTEGER NOT NULL DEFAULT 0, -- entries the fetch returned
    new_items       INTEGER NOT NULL DEFAULT 0, -- of those, first sight
    outcome         TEXT NOT NULL CHECK (outcome IN ('ok','stale','error')),
    error           TEXT
);

CREATE INDEX IF NOT EXISTS idx_source_runs_source ON source_runs(source_id, started_at);

-- ROLLBACK:
--   DROP TABLE IF EXISTS source_runs; DROP TABLE IF EXISTS source_items;
--   DROP TABLE IF EXISTS sources;
