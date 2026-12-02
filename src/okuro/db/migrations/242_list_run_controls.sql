-- <!-- AGENT_HEADER
-- role: code
-- purpose: 242_list_run_controls — the owner's controls on a Prompt Set list
--   run (owner decisions 2026-11-04, binding): Pause / Resume, and "Remove
--   from list" for a finished bar; and a run whose make_set job ended without
--   finishing is never a ghost — it is STOPPED, and Resume or Cancel settles it.
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. Next free at merge; renumber if another lands first (the runner
-- refuses a gap or a shared number — db/sqlite.py _check_gap).
--
-- Additive: two NULL-able columns, no default, no row touched. The state
-- CHECK of 216 is left as it is (an isolation's store re-runs 216 and keeps
-- its first CHECK; it gains these columns by extensions/isolation._top_up):
-- a held or stopped run is state 'paused' with a ``hold``.
--
-- prompt_set_runs.hold        why the run does not move on its own — JSON
--                             {"by": "you" | "ended", "says", "at"}: "you" =
--                             the owner paused it (its job stops taking rows,
--                             the running one finishes); "ended" = its job ended
--                             without finishing (a crash, a restart, a cancelled
--                             unit; an isolated run that is never run again on
--                             its own). NULL = none: state 'paused' without a
--                             hold is the quiet window 03:30–06:30, which
--                             continues on its own (normal mode). Written by
--                             media/prompt_sets/run (pause_run, settle_runs,
--                             stop_run), cleared by resume_run and agree.
-- prompt_set_runs.removed_at  the owner removed the finished bar from Make's
--                             running list ("Remove from list"); the run, its
--                             rows and its results in Made stay. NULL = listed.

ALTER TABLE prompt_set_runs ADD COLUMN hold TEXT;
ALTER TABLE prompt_set_runs ADD COLUMN removed_at TEXT;

-- ROLLBACK (statements, not a file — this repo has no rollback files):
--   ALTER TABLE prompt_set_runs DROP COLUMN removed_at;
--   ALTER TABLE prompt_set_runs DROP COLUMN hold;
--   DELETE FROM _migrations WHERE name = '242_list_run_controls.sql';
