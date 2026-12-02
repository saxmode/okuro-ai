-- <!-- AGENT_HEADER
-- role: code
-- purpose: 249_studio_flow_runs — okuro-studio v2 S1-b: a Studio flow runs on
--   the server (job kind studio_flow), without the page. One row per RUN of a
--   flow (studio_flow_runs: which nodes were asked for, its state, its hold,
--   the unit's job) and one row per TAKE (studio_takes: one Make result of
--   one node — the take the person chose flows downstream; a locked node keeps
--   its chosen take and never runs again). An isolated store
--   (okuro.extensions.isolation TABLES + _MIGRATIONS) runs this file too, so a
--   run started inside an isolation lives in that isolation's store, never in
--   okuro.db.
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. Placeholder: next free at merge (S1-a holds 248); renumber if
-- another lands first — the file name, isolation._MIGRATIONS and the ROLLBACK
-- line below.
--
-- RE-RUNNABLE. extensions/isolation.store() executes this file on every
-- process open of an isolation's store, so every statement is IF NOT EXISTS
-- (no ALTER, no data rewrite).
--
-- NO CHECK constraints on purpose: an isolation's store keeps the FIRST DDL it
-- ran for good (IF NOT EXISTS), so a CHECK could never learn a new state there.
-- The states are checked in code (media/studio_runs.py).
--
-- studio_flow_runs  state  waiting | running | parked | done | failed | cancelled
--                   hold   NULL | JSON {by: you|locked|ended|update, says, at}
--                   targets JSON [node ids] | "all"
--                   started_by  page | mcp | tonight
-- studio_takes      state  waiting | submitted | done | failed | skipped | cancelled
--                   (rowid order = the run's plan order)
-- Read/written only by media/studio_runs.py (through isolation.scoped_db) and
-- the studio_flow job (jobs/studio_flow.py); HTTP in
-- orchestrator/api/studio_runs_api.py.

CREATE TABLE IF NOT EXISTS studio_flow_runs (
    id           TEXT PRIMARY KEY,                          -- uuid4
    flow_id      TEXT NOT NULL,
    flow_version INTEGER NOT NULL,                          -- the flow's version at the start
    targets      TEXT NOT NULL,                             -- JSON [node ids] | "all"
    state        TEXT NOT NULL DEFAULT 'waiting',
    hold         TEXT,                                      -- JSON {by, says, at} | NULL
    job_id       TEXT,                                      -- okuro.jobs row of the unit
    started_by   TEXT NOT NULL DEFAULT 'page',
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    finished_at  TEXT
);

CREATE INDEX IF NOT EXISTS idx_studio_flow_runs_flow
    ON studio_flow_runs(flow_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_studio_flow_runs_state
    ON studio_flow_runs(state);
-- ONE open run per flow, enforced by the store (two units must never make one
-- flow): a second INSERT of an open run fails here -> the API answers 409 busy.
CREATE UNIQUE INDEX IF NOT EXISTS ux_studio_flow_runs_open
    ON studio_flow_runs(flow_id) WHERE state IN ('waiting', 'running', 'parked');

CREATE TABLE IF NOT EXISTS studio_takes (
    id             TEXT PRIMARY KEY,                        -- uuid4
    run_id         TEXT NOT NULL,
    flow_id        TEXT NOT NULL,
    node_id        TEXT NOT NULL,
    make_job_id    TEXT,                                    -- Make job (make_jobs) of this take
    state          TEXT NOT NULL DEFAULT 'waiting',
    asset_ids      TEXT NOT NULL DEFAULT '[]',              -- JSON [Made item ids]
    input_hash     TEXT,                                    -- sha256 of the request it ran
    recipe_id      TEXT,
    recipe_version INTEGER,
    engine         TEXT,
    seed           INTEGER,
    error          TEXT,
    error_class    TEXT,
    chosen         INTEGER NOT NULL DEFAULT 0,              -- 1 = flows downstream
    locked         INTEGER NOT NULL DEFAULT 0,              -- 1 = kept, the node never runs
    created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    finished_at    TEXT
);

CREATE INDEX IF NOT EXISTS idx_studio_takes_run
    ON studio_takes(run_id);
CREATE INDEX IF NOT EXISTS idx_studio_takes_node
    ON studio_takes(flow_id, node_id, chosen);

-- ROLLBACK (statements, not a file — this repo has no rollback files):
--   DROP INDEX IF EXISTS idx_studio_takes_node;
--   DROP INDEX IF EXISTS idx_studio_takes_run;
--   DROP TABLE IF EXISTS studio_takes;
--   DROP INDEX IF EXISTS ux_studio_flow_runs_open;
--   DROP INDEX IF EXISTS idx_studio_flow_runs_state;
--   DROP INDEX IF EXISTS idx_studio_flow_runs_flow;
--   DROP TABLE IF EXISTS studio_flow_runs;
--   DELETE FROM _migrations WHERE name = '249_studio_flow_runs.sql';
