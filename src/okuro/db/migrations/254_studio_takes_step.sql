-- <!-- AGENT_HEADER
-- role: code
-- purpose: 254_studio_takes_step — okuro-studio v2 S3e: a Maker with ROLE edges
--   runs a compiled role plan (media/use_as_compile) of several steps; each
--   Make step's result is a take with its STEP index — 0 = the Maker's final
--   step (the node's take, as before), 1..n = an intermediate step (its plan
--   step number). `plan` keeps, on the step-0 take, the compiled plan the run
--   follows and what its read steps answered (JSON), so the run and its page
--   show every step without compiling again.
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. Placeholder (the integrator renumbers): the file name, the ROLLBACK
-- line below.
--
-- NOT in extensions/isolation._MIGRATIONS on purpose: an isolation's store
-- re-runs every file listed there on each open, and an ALTER cannot run twice.
-- An isolation's store adds these columns ITSELF on every open when they are
-- missing (isolation._COLUMNS / _ensure_columns) — never dependent on okuro.db
-- having been migrated first. Renumbering this file: its name and the
-- ROLLBACK line below only.

ALTER TABLE studio_takes ADD COLUMN step INTEGER NOT NULL DEFAULT 0;
ALTER TABLE studio_takes ADD COLUMN plan TEXT;
CREATE INDEX IF NOT EXISTS idx_studio_takes_step ON studio_takes(run_id, node_id, step);

-- ROLLBACK (statements, not a file — this repo has no rollback files):
--   DROP INDEX IF EXISTS idx_studio_takes_step;
--   ALTER TABLE studio_takes DROP COLUMN plan;
--   ALTER TABLE studio_takes DROP COLUMN step;
--   DELETE FROM _migrations WHERE name = '254_studio_takes_step.sql';
