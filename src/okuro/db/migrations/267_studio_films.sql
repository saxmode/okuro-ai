-- <!-- AGENT_HEADER
-- role: code
-- purpose: 267_studio_films — Film plan A2: a film's SHOT PLAN. One row per
--   film: its name, the cast it uses (studio_cast ids) and its ordered shots
--   (who · where · start picture · one change in words · camera · seconds).
--   Each film compiles to ONE Studio flow (flow_id, studio_flows) that the
--   existing runner makes (studio_flow job, studio_takes): a keyframe and a
--   clip node per shot. Optimistic concurrency like studio_flows: every
--   write names the version it read. An isolated store (okuro.extensions.
--   isolation TABLES + _MIGRATIONS) runs this file too, so a film made inside
--   an isolation lives in its own store.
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
-- studio_films  read/written only by media/studio_films.py (through
--               isolation.scoped_db), HTTP in orchestrator/api/studio_films_api.py

CREATE TABLE IF NOT EXISTS studio_films (
    id         TEXT PRIMARY KEY,                            -- uuid4
    name       TEXT NOT NULL,                               -- "Mia in the kitchen"
    cast_ids   TEXT NOT NULL DEFAULT '[]',                  -- JSON [studio_cast id] the film uses
    shots      TEXT NOT NULL DEFAULT '[]',                  -- JSON [{id, who, where, start, change, camera, seconds}]
    flow_id    TEXT,                                        -- the Studio flow it compiles to (studio_flows)
    version    INTEGER NOT NULL DEFAULT 1,                  -- OCC token, +1 per write of name / cast / shots
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    deleted_at TEXT                                         -- NULL = live; set = soft-deleted
);

CREATE INDEX IF NOT EXISTS idx_studio_films_live
    ON studio_films(deleted_at, updated_at DESC);

-- ROLLBACK (statements, not a file — this repo has no rollback files):
--   DROP INDEX IF EXISTS idx_studio_films_live;
--   DROP TABLE IF EXISTS studio_films;
--   DELETE FROM _migrations WHERE name = '267_studio_films.sql';
