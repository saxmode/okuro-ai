-- <!-- AGENT_HEADER
-- role: code
-- purpose: 248_studio_flows — okuro-studio v2 S1-a: a Studio flow (the node
--   graph beside Make) lives on the server, per scope, with optimistic
--   concurrency. One row per flow; `doc` is the graph as the page wrote it
--   ({nodes, edges, positions?} — B1's {v, nodes, edges} included, never
--   reinterpreted); `version` is the compare-and-swap token (migration 065's
--   pattern: every write bumps it, a writer holding an older one is refused
--   with 409); `deleted_at` = soft delete. An isolated store
--   (okuro.extensions.isolation TABLES + _MIGRATIONS) runs this file too, so a
--   flow made inside an isolation lives in that isolation's store, never in
--   okuro.db.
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
-- studio_flows  read/written only by media/studio_flows.py (through
--               isolation.scoped_db), HTTP in orchestrator/api/studio_flows_api.py

CREATE TABLE IF NOT EXISTS studio_flows (
    id         TEXT PRIMARY KEY,                            -- uuid4
    name       TEXT NOT NULL,
    doc        TEXT NOT NULL,                               -- JSON {nodes, edges, positions?, ...}
    version    INTEGER NOT NULL DEFAULT 1,                  -- OCC token, +1 per write
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    deleted_at TEXT                                         -- NULL = live; set = soft-deleted
);

CREATE INDEX IF NOT EXISTS idx_studio_flows_live
    ON studio_flows(deleted_at, updated_at DESC);

-- ROLLBACK (statements, not a file — this repo has no rollback files):
--   DROP INDEX IF EXISTS idx_studio_flows_live;
--   DROP TABLE IF EXISTS studio_flows;
--   DELETE FROM _migrations WHERE name = '248_studio_flows.sql';
