-- <!-- AGENT_HEADER
-- role: code
-- purpose: lesson_independent_runs — independent runs per mined lesson
--   (miner defect M2): the number the lesson queue ranks on and activation
--   is gated on, instead of fan-out-inflated corroboration_count.
-- index: content
-- AGENT_HEADER_END -->
--
-- corroboration_count counts distinct SESSIONS. One research run that spawns
-- 40 verifier subagents is 41 sessions showing one defect because they all
-- got one brief. Measured 2026-11-24 over all 907 rows: 79% of the 7,759
-- evidence sessions are subagents; the #1 row by corroboration (x421) rests on
-- 8 runs; 81 rows sit below 3 runs.
--
-- A run is a top-level session plus every subagent it spawned. A Claude Code
-- subagent lives at <project>/<parent-session-id>/subagents/<agent>.jsonl, so
-- its run key is the directory name before /subagents/ — the parent's own
-- session id, which makes a parent and its subagents one run. Any other
-- session is its own run.
--
-- The run-key expression below is okuro.sense.distill.lessons.RUN_KEY_SQL,
-- verbatim; tests/sense/distill/test_miner_ranking.py pins the two texts
-- together. New and merged rows get the count from that module.
--
-- The backfill writes ONLY independent_runs: status, approval and
-- retired_reason are untouched. It skips rows the target-vocabulary UPDATE
-- trigger (migration 138) would refuse — a role.pitfall ref whose role is gone
-- — so one such row cannot abort the migration; they keep 0.
--
-- Rollback: DROP INDEX idx_distill_lessons_status_runs;
--           ALTER TABLE distill_lessons DROP COLUMN independent_runs;

ALTER TABLE distill_lessons ADD COLUMN independent_runs INTEGER NOT NULL DEFAULT 0;

UPDATE distill_lessons
   SET independent_runs = (
       SELECT COUNT(DISTINCT COALESCE(CASE WHEN instr(s.source_path, '/subagents/') > 0 THEN substr(substr(s.source_path, 1, instr(s.source_path, '/subagents/') - 1), length(rtrim(substr(s.source_path, 1, instr(s.source_path, '/subagents/') - 1), replace(substr(s.source_path, 1, instr(s.source_path, '/subagents/') - 1), '/', ''))) + 1) END, e.value))
         FROM json_each(distill_lessons.evidence_session_ids) e
         LEFT JOIN agent_sessions s ON s.session_id = e.value
   )
 WHERE json_valid(evidence_session_ids)
   AND (target_ref IS NULL
        OR target_ref NOT LIKE 'role.pitfall:%'
        OR EXISTS (SELECT 1 FROM roles WHERE role_id = substr(target_ref, 14)));

CREATE INDEX IF NOT EXISTS idx_distill_lessons_status_runs
    ON distill_lessons(status, independent_runs DESC);
