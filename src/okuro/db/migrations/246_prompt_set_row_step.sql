-- <!-- AGENT_HEADER
-- role: code
-- purpose: 246_prompt_set_row_step — the step a list run's row is in while its
--   prompt is written ahead: "writing" (the writer drafts it) or "checking"
--   (an isolation's check reads its words or what was written). Owner
--   2026-11-04: Make's batch view shows each item as a square with its stage —
--   writing prompt, checking, producing, done; okuro could not tell writing
--   from checking before (both read as "writing").
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. Next free at merge; renumber if another lands first (the runner
-- refuses a gap or a shared number — db/sqlite.py _check_gap).
--
-- Additive: one NULL-able column, no default, no row touched. NULL = in no
-- step now (not reached, or kept: model_words says written). An isolation's
-- store gains it by extensions/isolation._top_up.
--
-- prompt_set_rows.prompt_step  "writing" | "checking", written by the
--                              make_set job's prompt pipeline
--                              (media/prompts_ahead on_step ->
--                              jobs/make_set MakeSetPort.prepare), cleared
--                              when the row's prompt is kept or dropped. Read
--                              by media/make_running only while its run runs.

ALTER TABLE prompt_set_rows ADD COLUMN prompt_step TEXT;

-- ROLLBACK (statements, not a file — this repo has no rollback files):
--   ALTER TABLE prompt_set_rows DROP COLUMN prompt_step;
--   DELETE FROM _migrations WHERE name = '246_prompt_set_row_step.sql';
