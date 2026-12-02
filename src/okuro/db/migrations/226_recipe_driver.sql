-- <!-- AGENT_HEADER
-- role: code
-- purpose: 226_recipe_driver — the Recipe DRIVER (okuro-produce P2): the
--   agent-written code a Recipe version runs around its native graph.
--   recipes.driver = {source, sha256, hooks, handles_prompt, timeout_s?}
--   (okuro.inference.recipe_driver.check), immutable with the version like
--   its graph; '{}' = no driver. The driver's sha256 is part of the artefact
--   a run proves (recipes.artefact_sha256), so a changed driver is a new
--   artefact and is proven again.
-- index: content
-- AGENT_HEADER_END -->
--
-- Additive, defaulted: every existing row reads "no driver" and runs as before.
-- Written by okuro.ai_models.recipes only.

ALTER TABLE recipes ADD COLUMN driver TEXT NOT NULL DEFAULT '{}';

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   ALTER TABLE recipes DROP COLUMN driver;
