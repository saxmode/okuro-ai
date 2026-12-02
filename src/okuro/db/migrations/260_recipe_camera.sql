-- <!-- AGENT_HEADER
-- role: code
-- purpose: 260_recipe_camera — the Recipe CAMERA group (okuro-produce camera
--   slice, design report 17394c70 §6.1): how this model is told a camera the
--   person set in Make. recipes.camera = {v, attributes, place[, frame, proven]}
--   (okuro.inference.camera.check_block), immutable with the version like its
--   levers and graph; '{}' = no block (the shared generic English is used).
--   Deliberately NOT inside recipes.prompt: the translator is sent that block
--   whole, so a camera block there would reach it as rules.
-- index: content
-- AGENT_HEADER_END -->
--
-- Additive, defaulted: every existing row reads "no camera block" and runs as before.
-- Written by okuro.ai_models.recipes only.
-- NOT RUN by the camera slice: the daemon applies it at boot after a snapshot.

ALTER TABLE recipes ADD COLUMN camera TEXT NOT NULL DEFAULT '{}';

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   ALTER TABLE recipes DROP COLUMN camera;
