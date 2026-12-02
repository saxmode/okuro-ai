-- <!-- AGENT_HEADER
-- role: code
-- purpose: 222_model_chips — several models per make, and a Prompt Set run of
--   rows x models (okuro-produce MODEL CHIPS; owner decision 672cee4e: "not
--   single choice but multiple choice ... list * chosen models"). A Prompt
--   keeps the models its chips name, a run keeps the models it froze at the
--   owner's yes, and every row of a run keeps the model it runs on.
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. Next free at merge; renumber if another lands first. 222 is the
-- next number after this branch's base (221) — the runner refuses a gap
-- (db/sqlite.py _check_gap). Nothing refers to this number: the tests find
-- this file by its name after the number.
--
-- Additive: three NULL-able columns, no default, no row touched. NULL is
-- today's run — ONE pinned model (prompt_set_runs.recipe_id / recipe_version)
-- — so every run and row written before this migration reads as before.
--
-- prompt_sets.engines      JSON [model id, ...] — the models the Prompt's chips
--                          name, in the owner's order. NULL = okuro picks one.
--                          Written by okuro.media.prompt_sets.store.
-- prompt_set_runs.engines  JSON [{engine, name, recipe_id, version}, ...] — each
--                          model's LIVE Recipe version, frozen at the owner's
--                          yes (the order is the order the run makes them in).
--                          recipe_id / recipe_version keep the FIRST of them.
-- prompt_set_rows.engine   the model this row runs on (one of the run's
--                          engines). Rows are prompt-major: idx = prompt x
--                          models + the model's place, so the first N rows
--                          are the first N / models prompts on every model.
--                          Written by okuro.media.prompt_sets.run.

ALTER TABLE prompt_sets ADD COLUMN engines TEXT;
ALTER TABLE prompt_set_runs ADD COLUMN engines TEXT;
ALTER TABLE prompt_set_rows ADD COLUMN engine TEXT;

-- ROLLBACK (statements, not a file — this repo has no rollback files):
--   ALTER TABLE prompt_set_rows DROP COLUMN engine;
--   ALTER TABLE prompt_set_runs DROP COLUMN engines;
--   ALTER TABLE prompt_sets DROP COLUMN engines;
--   DELETE FROM _migrations WHERE name = '222_model_chips.sql';
