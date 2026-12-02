-- <!-- AGENT_HEADER
-- role: code
-- purpose: 266_studio_cast — Film plan A1: the cast & places a person keeps for
--   re-use across shots ("Keep as Person · Mia", "Keep as Place · Kitchen").
--   One row per kept thing: a name, the "use as" role it plays
--   (media/use_as.py), its pictures (Made store ids, first = main view) and
--   its locked facts (short lines that must hold in every shot). Optimistic
--   concurrency like studio_flows: every write names the version it read.
--   An isolated store (okuro.extensions.isolation TABLES + _MIGRATIONS) runs
--   this file too, so a cast kept inside an isolation lives in its own store.
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. Placeholder: next free at merge; renumber if another lands first
-- (the runner refuses a gap or a shared number — db/sqlite.py _check_gap).
--
-- RE-RUNNABLE. extensions/isolation.store() executes this file on every
-- process open of an isolation's store, so every statement is IF NOT EXISTS
-- (no ALTER, no data rewrite).
--
-- studio_cast  read/written only by media/studio_cast.py (through
--              isolation.scoped_db), HTTP in orchestrator/api/studio_cast_api.py

CREATE TABLE IF NOT EXISTS studio_cast (
    id         TEXT PRIMARY KEY,                            -- uuid4
    name       TEXT NOT NULL,                               -- "Mia", "Kitchen"
    role       TEXT NOT NULL,                               -- a "use as" id (person, place, outfit ...)
    pictures   TEXT NOT NULL DEFAULT '[]',                  -- JSON [{asset, view}] — first = main
    facts      TEXT NOT NULL DEFAULT '[]',                  -- JSON ["red wool coat", ...]
    source     TEXT,                                        -- JSON {asset, handle?} it was kept from
    version    INTEGER NOT NULL DEFAULT 1,                  -- OCC token, +1 per write
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    deleted_at TEXT                                         -- NULL = live; set = soft-deleted
);

CREATE INDEX IF NOT EXISTS idx_studio_cast_live
    ON studio_cast(deleted_at, role, updated_at DESC);

-- ROLLBACK (statements, not a file — this repo has no rollback files):
--   DROP INDEX IF EXISTS idx_studio_cast_live;
--   DROP TABLE IF EXISTS studio_cast;
--   DELETE FROM _migrations WHERE name = '266_studio_cast.sql';
