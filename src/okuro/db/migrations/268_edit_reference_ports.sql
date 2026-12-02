-- <!-- AGENT_HEADER
-- role: code
-- purpose: 268_edit_reference_ports — CHAR-R (multi-reference Edit, owner go
--   2026-11-18): every Module that edits a picture by instruction (mode
--   i2i-edit) declares, as DATA, three OPTIONAL reference picture ports
--   ref_1..ref_3 beside its base picture. Each takes ONE picture that plays a
--   person, an outfit or a place (recipes.check_ports ``roles``); a Recipe
--   wires as many as its model takes (its input map's slots ref_1..ref_3), so
--   the "use as" coverage reads person / outfit / place as exact only for a
--   Recipe that wires them. A reference left empty drops out of the run's
--   graph (comfy_registry.switch_off).
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. Next free at merge (main was at 267 when written); renumber if
-- another lands first (the runner refuses a gap or a shared number —
-- db/sqlite.py _check_gap). Nothing refers to the number.
--
-- Which rows: a Module whose modes name i2i-edit (the mode registry's id —
-- no Module is named). Ports and their Make params are ADDED (json_set keeps
-- every other key as it was), each with its own form field like every port a
-- Module contract derives (recipes.module_contract: a picture port ->
-- user_params.<port> {kind: picture, required}). A row that already has any
-- of the three ports is left as it is (idempotent; a Module that declared its
-- own reference ports keeps them). A row whose ports or params are not JSON
-- objects is left alone. updated_at moves (the row changed).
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
   AND EXISTS (SELECT 1 FROM json_each(modules.modes) AS m WHERE m.value = 'i2i-edit')
   AND json_type(ports, '$.ref_1') IS NULL
   AND json_type(ports, '$.ref_2') IS NULL
   AND json_type(ports, '$.ref_3') IS NULL;

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   UPDATE modules SET ports = json_remove(ports, '$.ref_1', '$.ref_2', '$.ref_3'), user_params = json_remove(user_params, '$.ref_1', '$.ref_2', '$.ref_3') WHERE json_valid(ports) AND json_valid(user_params) AND EXISTS (SELECT 1 FROM json_each(modules.modes) AS m WHERE m.value = 'i2i-edit');
