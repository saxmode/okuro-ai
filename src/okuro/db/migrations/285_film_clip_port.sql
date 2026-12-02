-- <!-- AGENT_HEADER
-- role: code
-- purpose: 285_film_clip_port — a clip can CONTINUE from another clip (the
--   continuation test, plan d120300d, owner option 3 2026-11-25): a Module
--   that makes a clip from a picture may also take a CLIP to work from. Two
--   statements, both keyed on the mode registry's ids (no Module is named):
--   (1) every Module that serves picture -> video (mode i2v, as a mode or a
--       when-mode) also serves video -> video (mode v2v) as a WHEN-mode: only a
--       model whose live data Recipe declares v2v itself serves it
--       (installed_modes.ENGINE_CHECKS "declares_mode"; installed_modes.
--       ABILITY_SEED says the same, a test pins they agree) — no live Recipe
--       declares it today, so nothing a person sees changes;
--   (2) every Module that serves v2v declares, as DATA, one OPTIONAL clip port
--       ``video`` (media video) and its Make param (recipes.module_contract:
--       a clip port -> user_params.<port> {kind: clip, required}). The run
--       uploads the port's file and fills the Recipe slot ``video``
--       (media/module_runner.port_inputs); the dry check counts the slot as a
--       person's file (inference/recipe_dry_check._supplied); a clip left empty
--       drops out of the run's graph like every optional port
--       (module_runner.empty_slots).
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. Next free on main (284_studio_orphan_runs) when written; renumber if
-- another lands first (the runner refuses a gap or a shared number —
-- db/sqlite.py _check_gap; `okuro migrate --check-tree`). Nothing refers to the
-- number: the test finds the file by its name.
--
-- (1) A row that already names v2v (as a mode or a when-mode) is left as it is;
-- a row whose modes, when_modes, ports or params are not JSON is left alone
-- (statement 2 could not give it its port). updated_at moves.
UPDATE modules
   SET when_modes = json_set(when_modes, '$.v2v', 'declares_mode'),
       updated_at = datetime('now')
 WHERE json_valid(modes) AND json_type(modes) = 'array'
   AND json_valid(ports) AND json_type(ports) = 'object'
   AND json_valid(user_params) AND json_type(user_params) = 'object'
   AND json_valid(when_modes) AND json_type(when_modes) = 'object'
   AND (EXISTS (SELECT 1 FROM json_each(modules.modes) AS m WHERE m.value = 'i2v')
        OR json_type(when_modes, '$.i2v') IS NOT NULL)
   AND NOT EXISTS (SELECT 1 FROM json_each(modules.modes) AS m WHERE m.value = 'v2v')
   AND json_type(when_modes, '$.v2v') IS NULL;

-- (2) The port and its Make param are ADDED (json_set keeps every other key as
-- it was). A row that already has a ``video`` port is left as it is
-- (idempotent; a Module that declared its own clip port keeps it). A row whose
-- ports or params are not JSON objects is left alone.
UPDATE modules
   SET ports = json_set(ports, '$.video', json('{"media":"video","required":false}')),
       user_params = json_set(user_params, '$.video', json('{"kind":"clip","required":false}')),
       updated_at = datetime('now')
 WHERE json_valid(ports) AND json_type(ports) = 'object'
   AND json_valid(user_params) AND json_type(user_params) = 'object'
   AND json_valid(modes) AND json_type(modes) = 'array'
   AND json_valid(when_modes) AND json_type(when_modes) = 'object'
   AND (EXISTS (SELECT 1 FROM json_each(modules.modes) AS m WHERE m.value = 'v2v')
        OR json_type(when_modes, '$.v2v') IS NOT NULL)
   AND json_type(ports, '$.video') IS NULL;

-- ROLLBACK (statements, not a file — this repo has no rollback files):
--   UPDATE modules SET ports = json_remove(ports, '$.video'), user_params = json_remove(user_params, '$.video') WHERE json_valid(ports) AND json_valid(user_params) AND json_valid(when_modes) AND json_extract(when_modes, '$.v2v') = 'declares_mode';
--   UPDATE modules SET when_modes = json_remove(when_modes, '$.v2v') WHERE json_valid(when_modes) AND json_extract(when_modes, '$.v2v') = 'declares_mode';
