-- <!-- AGENT_HEADER
-- role: code
-- purpose: 270_film_reference_ports — CHAR-VID (video from a kept person's
--   views, owner go 2026-11-19): a clip can KEEP pictures of a person, an
--   outfit and a place, not only start from one picture. Two statements, both
--   keyed on the mode registry's ids (no Module is named):
--   (1) every Module that serves picture -> video (mode i2v, as a mode or a
--       when-mode) also serves reference pictures -> video (mode r2v) as a
--       WHEN-mode: only a model whose live data Recipe declares r2v itself
--       serves it (installed_modes.ENGINE_CHECKS "declares_mode";
--       installed_modes.ABILITY_SEED says the same, a test pins they agree);
--   (2) every Module that serves r2v declares, as DATA, three OPTIONAL
--       reference picture ports ref_1..ref_3 beside its start picture — the
--       same ports migration 268 gives an Edit Module: one picture each,
--       playing a person, an outfit or a place (recipes.check_ports
--       ``roles``). A Recipe wires as many as its model takes; the "use as"
--       coverage reads person / outfit / place as exact only for a Recipe
--       that wires them; a reference left empty drops out of the run's graph
--       (comfy_registry.switch_off).
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. Next free on main (269_studio_identity_checks) when written; renumber
-- if another lands first (the runner refuses a gap or a shared number —
-- db/sqlite.py _check_gap; `okuro migrate --check-tree`). Nothing refers to the
-- number: the test finds the file by its name.
--
-- (1) A row that already names r2v (as a mode or a when-mode) is left as it is;
-- a row whose modes, when_modes, ports or params are not JSON is left alone
-- (statement 2 could not give it its ports). updated_at moves.
UPDATE modules
   SET when_modes = json_set(when_modes, '$.r2v', 'declares_mode'),
       updated_at = datetime('now')
 WHERE json_valid(modes) AND json_type(modes) = 'array'
   AND json_valid(ports) AND json_type(ports) = 'object'
   AND json_valid(user_params) AND json_type(user_params) = 'object'
   AND json_valid(when_modes) AND json_type(when_modes) = 'object'
   AND (EXISTS (SELECT 1 FROM json_each(modules.modes) AS m WHERE m.value = 'i2v')
        OR json_type(when_modes, '$.i2v') IS NOT NULL)
   AND NOT EXISTS (SELECT 1 FROM json_each(modules.modes) AS m WHERE m.value = 'r2v')
   AND json_type(when_modes, '$.r2v') IS NULL;

-- (2) Ports and their Make params are ADDED (json_set keeps every other key as
-- it was), each with its own form field like every port a Module contract
-- derives (recipes.module_contract: a picture port -> user_params.<port>
-- {kind: picture, required}). A row that already has any of the three ports is
-- left as it is (idempotent; a Module that declared its own reference ports
-- keeps them). A row whose ports or params are not JSON objects is left alone.
UPDATE modules
   SET ports = json_set(ports,
           '$.ref_1', json('{"media":"image","required":false,"roles":["person","outfit","place"]}'),
           '$.ref_2', json('{"media":"image","required":false,"roles":["person","outfit","place"]}'),
           '$.ref_3', json('{"media":"image","required":false,"roles":["person","outfit","place"]}')),
       user_params = json_set(user_params,
           '$.ref_1', json('{"kind":"picture","required":false}'),
           '$.ref_2', json('{"kind":"picture","required":false}'),
           '$.ref_3', json('{"kind":"picture","required":false}')),
       updated_at = datetime('now')
 WHERE json_valid(ports) AND json_type(ports) = 'object'
   AND json_valid(user_params) AND json_type(user_params) = 'object'
   AND json_valid(modes) AND json_type(modes) = 'array'
   AND json_valid(when_modes) AND json_type(when_modes) = 'object'
   AND (EXISTS (SELECT 1 FROM json_each(modules.modes) AS m WHERE m.value = 'r2v')
        OR json_type(when_modes, '$.r2v') IS NOT NULL)
   AND json_type(ports, '$.ref_1') IS NULL
   AND json_type(ports, '$.ref_2') IS NULL
   AND json_type(ports, '$.ref_3') IS NULL;

-- ROLLBACK (statements, not a file — this repo has no rollback files):
--   UPDATE modules SET ports = json_remove(ports, '$.ref_1', '$.ref_2', '$.ref_3'), user_params = json_remove(user_params, '$.ref_1', '$.ref_2', '$.ref_3') WHERE json_valid(ports) AND json_valid(user_params) AND json_valid(when_modes) AND json_extract(when_modes, '$.r2v') = 'declares_mode';
--   UPDATE modules SET when_modes = json_remove(when_modes, '$.r2v') WHERE json_valid(when_modes) AND json_extract(when_modes, '$.r2v') = 'declares_mode';
