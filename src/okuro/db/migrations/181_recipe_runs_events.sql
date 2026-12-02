-- <!-- AGENT_HEADER
-- role: code
-- purpose: 181_recipe_runs_events — append-only companions of `recipes`
--   (okuro-produce plan 8fd459f1 R1): the test runs a version was judged on
--   and the decision events that moved a live pointer. Both are separate
--   rows so a tested (immutable) Recipe version never changes when a run or
--   a decision is added.
-- index: content
-- AGENT_HEADER_END -->
--
-- Additive. Written by okuro.ai_models.recipes only.
--
-- recipe_test_runs — one row per run a version was tested with. asset_id is
-- the Made item (verdicts live on the asset: meta.rating / meta.comment, R5);
-- checks = the automatic gates' results; measured = executed/probe facts.
CREATE TABLE IF NOT EXISTS recipe_test_runs (
    id          TEXT PRIMARY KEY,
    recipe_id   TEXT NOT NULL,
    version     INTEGER NOT NULL,
    asset_id    TEXT,
    quality     TEXT,
    checks      TEXT NOT NULL DEFAULT '{}',
    measured    TEXT NOT NULL DEFAULT '{}',
    verdict     TEXT,                       -- keep | reject | NULL (not judged)
    comment     TEXT,
    created_by  TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_recipe_test_runs_rv ON recipe_test_runs(recipe_id, version);

-- recipe_events — decision events. kind set_live | retire | seed_legacy.
-- decision_ref = 'gate:<task>/<gate>' (a RESOLVED orchestrator gate) or
-- 'owner:<surface>:<when>' (the owner's own click on the UI/API) or
-- 'legacy:<source>' (the v0 seed). decision = {selected_option_id, label,
-- rationale, gate_id, task_id} copied from the gate at the time.
-- actor = WHO switched (master_token | mcp | legacy-seed | cli-user …),
-- surface = HOW (api | mcp | cli | code). The live pointer never moves
-- without one of these rows.
CREATE TABLE IF NOT EXISTS recipe_events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    recipe_id     TEXT NOT NULL,
    version       INTEGER NOT NULL,
    kind          TEXT NOT NULL,
    decision_ref  TEXT NOT NULL,
    actor         TEXT NOT NULL DEFAULT '',
    surface       TEXT NOT NULL DEFAULT '',
    decision      TEXT NOT NULL DEFAULT '{}',
    previous_live INTEGER,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_recipe_events_rv ON recipe_events(recipe_id, version);
CREATE INDEX IF NOT EXISTS idx_recipe_events_kind ON recipe_events(kind, created_at);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP INDEX IF EXISTS idx_recipe_events_kind;
--   DROP INDEX IF EXISTS idx_recipe_events_rv;
--   DROP TABLE IF EXISTS recipe_events;
--   DROP INDEX IF EXISTS idx_recipe_test_runs_rv;
--   DROP TABLE IF EXISTS recipe_test_runs;
