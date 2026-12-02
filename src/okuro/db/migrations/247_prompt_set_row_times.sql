-- <!-- AGENT_HEADER
-- role: code
-- purpose: 247_prompt_set_row_times — WHEN a list run's row passed each step
--   of its prompt: being written, written (ready), being checked, kept (its
--   checks passed, or ready where nothing checks). Owner 2026-11-06: a click on
--   a square shows its details right on the tile — the prompt, when the check
--   was granted, etc. The picture's own times come from its Make job.
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. Next free at merge; renumber if another lands first (the runner
-- refuses a gap or a shared number — db/sqlite.py _check_gap).
--
-- Additive: one NULL-able column, no default, no row touched. An isolation's
-- store gains it by extensions/isolation._top_up.
--
-- prompt_set_rows.prompt_times  JSON {"writing"|"written"|"checking"|"kept":
--                               "YYYY-MM-DDTHH:MM:SSZ"}, the LAST time each
--                               step began — written by prompt_sets.run
--                               set_prompt_step / set_model_words; read by
--                               media/make_running (the square's details).

ALTER TABLE prompt_set_rows ADD COLUMN prompt_times TEXT;

-- ROLLBACK (statements, not a file — this repo has no rollback files):
--   ALTER TABLE prompt_set_rows DROP COLUMN prompt_times;
--   DELETE FROM _migrations WHERE name = '247_prompt_set_row_times.sql';
