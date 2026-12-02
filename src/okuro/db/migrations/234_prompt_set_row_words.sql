-- <!-- AGENT_HEADER
-- role: code
-- purpose: 234_prompt_set_row_words — the words the model will get for each
--   row of a Prompt Set run, kept as soon as the run translates them ahead
--   (okuro-produce, owner requirement 26763ccf: an info button per item shows
--   that item's prompt when it was rewritten — while it still waits, not only
--   once its result exists).
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. Next free at merge; renumber if another lands first (the runner
-- refuses a gap or a shared number — db/sqlite.py _check_gap).
--
-- Additive: one NULL-able column, no default, no row touched. NULL = not
-- translated ahead (yet, or never: the pinned version has no translator).
--
-- prompt_set_rows.model_words  what the row's model gets (the prompt step's
--                              ``sent``), written by the make_set job when it
--                              translates a slice ahead (jobs/make_set
--                              MakeSetPort.prepare). Read by the running-jobs
--                              read (media/make_running), which shows it only
--                              when it differs from the row's ``words``.

ALTER TABLE prompt_set_rows ADD COLUMN model_words TEXT;

-- ROLLBACK (statements, not a file — this repo has no rollback files):
--   ALTER TABLE prompt_set_rows DROP COLUMN model_words;
--   DELETE FROM _migrations WHERE name = '234_prompt_set_row_words.sql';
