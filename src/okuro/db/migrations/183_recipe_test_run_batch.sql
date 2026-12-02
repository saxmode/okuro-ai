-- <!-- AGENT_HEADER
-- role: code
-- purpose: 183_recipe_test_run_batch — a test run can link a whole compare
--   batch (okuro-produce R5, "verdicts as data"). The batch id is the compare
--   group Make stamps on every result (meta.recipe.settings.compare); the
--   results themselves are found by a QUERY over assets (recipes.verdicts),
--   never copied into this table.
-- index: content
-- AGENT_HEADER_END -->
--
-- Additive. Written by okuro.ai_models.recipes.add_test_run only.

ALTER TABLE recipe_test_runs ADD COLUMN batch TEXT;

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   ALTER TABLE recipe_test_runs DROP COLUMN batch;
