-- <!-- AGENT_HEADER
-- role: code
-- purpose: 208_recipe_runtime_http — the runtime-http Recipe runner
--   (Onboarding v2 P2): a Recipe runs a model served by a RUNTIME through the
--   runtime's door. recipes.runtime = the runtime it runs on (JSON string);
--   recipes.requests = {mode: {request, response}} — the request template and
--   response mapping per mode (okuro.inference.runtime_http). A mode is proven
--   by the sha256 of its request + response + the runtime's spec digest,
--   stored in recipe_test_runs.graph_sha256 like a graph's.
-- index: content
-- AGENT_HEADER_END -->
--
-- Additive, defaulted: every existing row reads "no runtime, no requests".
-- Written by okuro.ai_models.recipes only.

ALTER TABLE recipes ADD COLUMN runtime TEXT NOT NULL DEFAULT '""';
ALTER TABLE recipes ADD COLUMN requests TEXT NOT NULL DEFAULT '{}';

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   ALTER TABLE recipes DROP COLUMN requests;
--   ALTER TABLE recipes DROP COLUMN runtime;
