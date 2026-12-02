-- <!-- AGENT_HEADER
-- role: code
-- purpose: 271_retire_module_chains — ONE chain rule (draw-first fix,
--   2026-11-19). A Module row could DECLARE a chain mode (`modules.chains`,
--   seeded by 180 as Shape {"t23d": ["draw", "shape"]}) while Make derives its
--   chain from the live palette (make.chain_plan -> studio_readable
--   way_through): two rules for one fact, which could disagree. The declared
--   data is retired; every reader asks the derived rule instead
--   (studio_readable.chain_modes: recipes.covering_modules,
--   installed_modes.covered_modes, judgement's mode -> ability map), which
--   gives the same answer on today's rows (t23d through Draw, ending in
--   Shape) and the same answer for any Module onboarding adds — with no data
--   naming one. The column stays (an empty object), nothing writes it again
--   (recipes.module_contract writes {}); a Recipe can no longer declare a
--   chain mode (a chain runs OTHER Modules). No Recipe declared one
--   (measured 2026-11-19 on okuro.db: 0 rows with t23d).
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. Next free on main (270_film_reference_ports) when written; renumber
-- if another lands first (db/sqlite.py _check_gap; `okuro migrate
-- --check-tree`). Nothing refers to the number: the test finds the file by its
-- name.
--
-- Idempotent: a row already at '{}' (or NULL) is left as it is.

UPDATE modules
   SET chains = '{}', updated_at = datetime('now')
 WHERE chains IS NOT NULL AND TRIM(chains) NOT IN ('', '{}');

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   UPDATE modules SET chains = '{"t23d":["draw","shape"]}' WHERE id = 'shape';
