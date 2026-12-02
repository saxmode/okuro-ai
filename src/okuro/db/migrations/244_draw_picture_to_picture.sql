-- <!-- AGENT_HEADER
-- role: code
-- purpose: 244_draw_picture_to_picture — Draw serves PICTURE-TO-PICTURE (mode
--   i2i: a picture + words -> a picture) as DATA in its Module row (owner
--   2026-11-04: "If I choose an image as input, then the i2i models need to
--   be shown"; report 46167289 option C). Draw's other mode stays t2i.
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. 244, assigned by the team lead: main's next free after model
-- judging's 243_arena_votes. The runner refuses a gap (db/sqlite.py
-- _check_gap). Nothing refers to the number: the test finds the file by its
-- name after it.
--
-- WHAT IT WRITES, on the Draw row only:
--   when_modes.i2i = "starts_from_picture" — served only by a model whose
--     LIVE data Recipe declares a mode that takes a picture
--     (installed_modes.ENGINE_CHECKS, the same check Film's i2v names);
--     installed_modes.ABILITY_SEED says the same (a test pins they agree).
--   ports.image = {media: image, required: false} — the start picture.
--   user_params.image = {kind: start_picture} — Film's knob for the same port.
--   user_params.strength = how much of the picture changes, 0 (nothing) to 1
--     (all of it): the denoise of an img2img graph. Default 0.5 (diffusers'
--     img2img guide and its LCM img2img example both use 0.5; 0 = no change,
--     1 = the picture is overwritten). ``port: image`` = it goes only with a
--     start picture (media/make.graph_settings drops it otherwise). It fills
--     the Recipe slot of its own name (inference/recipe_graph.values_for), so
--     a Draw Recipe's i2i graph binds slot ``strength`` to its sampler's
--     denoise. ``changes: input`` (recipes.CHANGES_INPUT): it changes how
--     much of the start picture is kept — no format, so "Re-make as" never
--     offers it.
-- No Draw Recipe declares i2i yet: authoring each one is model onboarding
-- (an okuro task, proven by test runs, owner go-live) — until then Make says
-- "None of Draw's models can use a picture yet" (media/picture_in).
--
-- WHAT IT LEAVES. Every other Module, every other key, and a Draw row that
-- already names i2i (the owner's own choice) or is not JSON. updated_at is
-- left as it was. Idempotent: once Draw names i2i, the WHERE matches nothing.
UPDATE modules
   SET when_modes = json_set(when_modes, '$.i2i', 'starts_from_picture'),
       ports = json_set(ports, '$.image', json('{"media":"image","required":false}')),
       user_params = json_set(user_params,
           '$.image', json('{"kind":"start_picture"}'),
           '$.strength', json('{"kind":"range","range":[0,1],"step":0.05,"default":0.5,'
                              || '"port":"image","label":"Strength","changes":"input"}'))
 WHERE id = 'draw'
   AND (CASE WHEN json_valid(when_modes) AND json_valid(ports) AND json_valid(user_params)
             THEN json_type(when_modes, '$.i2i') END) IS NULL
   AND json_valid(when_modes) AND json_valid(ports) AND json_valid(user_params);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   UPDATE modules SET when_modes = json_remove(when_modes, '$.i2i'),
--          ports = json_remove(ports, '$.image'),
--          user_params = json_remove(user_params, '$.image', '$.strength')
--    WHERE id = 'draw';
--   DELETE FROM _migrations WHERE name = '244_draw_picture_to_picture.sql';
