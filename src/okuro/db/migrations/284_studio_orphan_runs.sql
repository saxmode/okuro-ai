-- <!-- AGENT_HEADER
-- role: code
-- purpose: 284_studio_orphan_runs — the ONE-TIME cleanup of Studio runs and
--   takes whose flow no longer exists (gone, or soft-deleted: no flow is ever
--   undeleted). Until this branch media/studio_flows.delete set the flow's
--   deleted_at and left everything it owned in the store (todo 93822933);
--   delete now takes the flow's runs and takes with it in one transaction
--   (studio_flows.delete_in / cascade), so this only clears what was left
--   before. The Made items a take names (assets) are NEVER touched: only the
--   rows of studio_takes and studio_flow_runs go.
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. The next free number on this branch's base (283 is the last on main
-- 48a286cb4); renumber if another lands first (db/sqlite.py _check_gap).
--
-- RE-RUNNABLE. extensions/isolation.store() executes it on every open of an
-- isolation's store (isolation._MIGRATIONS), so an isolated store is cleared
-- the same way. Plain DELETEs: running it twice deletes nothing the second time.
--
-- Measured before (2026-11-24 23:30 CET): okuro.db 2 runs / 11 takes of
-- deleted flows (12 runs, 21 takes in all; none of them open); the red store 0 / 0.

DELETE FROM studio_takes
 WHERE flow_id NOT IN (SELECT id FROM studio_flows WHERE deleted_at IS NULL);

DELETE FROM studio_flow_runs
 WHERE flow_id NOT IN (SELECT id FROM studio_flows WHERE deleted_at IS NULL);

-- ROLLBACK: none — the rows deleted belong to flows nobody can open; the Made
-- items they named stay in assets.
