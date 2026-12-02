-- <!-- AGENT_HEADER
-- role: code
-- purpose: 196_recipe_mode_graphs — a Recipe proves every mode it declares
--   (okuro-produce class fix 2026-10-12, task-20261012-104210 step 26.3: a
--   draft declared t2v + i2v with ONE i2v graph; the only t2v smoke ran on
--   another, unregistered graph). recipes.graphs = one graph + input map PER
--   MODE ({mode: {graph, input_map}}); empty = the single `graph` serves every
--   declared mode, as before. recipe_test_runs.mode / graph_sha256 = WHICH
--   mode and WHICH registered graph a run proves, read from the run's own
--   record (the Made item's meta.run), never from the caller's words;
--   proof = where that came from (asset | batch | none). A row written before
--   this migration has proof NULL.
-- index: content
-- AGENT_HEADER_END -->
--
-- Additive. Written by okuro.ai_models.recipes only.

ALTER TABLE recipes ADD COLUMN graphs TEXT NOT NULL DEFAULT '{}';
ALTER TABLE recipe_test_runs ADD COLUMN mode TEXT;
ALTER TABLE recipe_test_runs ADD COLUMN graph_sha256 TEXT;
ALTER TABLE recipe_test_runs ADD COLUMN proof TEXT;

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   ALTER TABLE recipe_test_runs DROP COLUMN proof;
--   ALTER TABLE recipe_test_runs DROP COLUMN graph_sha256;
--   ALTER TABLE recipe_test_runs DROP COLUMN mode;
--   ALTER TABLE recipes DROP COLUMN graphs;
