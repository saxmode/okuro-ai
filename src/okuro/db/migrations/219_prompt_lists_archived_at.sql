-- <!-- AGENT_HEADER
-- role: code
-- purpose: 219_prompt_lists_archived_at — an archived list is a real field
--   (okuro-produce, Prompt Sets follow-up to P6; owner decision 7e04fdab:
--   "Proper field in a follow-up"). prompt_lists.archived_at replaces the
--   reserved tag marker "~archived" that P6 kept inside prompt_lists.tags.
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. Next free at merge; renumber if another lands first. 219 is the
-- next number after main (218) and the only one this branch can run: the
-- runner refuses a gap (db/sqlite.py _check_gap), so 220 would leave every
-- migrate on this branch failing. The model-shelf-m1b worktree holds an
-- uncommitted 219 too: whichever merges second renames its ONE file to the
-- next number. Nothing refers to this number — the tests find the file by
-- its name after the number.
--
-- archived_at    when the list was archived; NULL = live (in GET /lists and
--                the drawer). An archived list stays readable by id: old
--                Prompts, frozen runs and its uses read it as before.
--                Written only by okuro.media.prompt_sets.library.
--
-- CONVERSION. Every list whose tags carry the marker gets archived_at = the
-- time this migration runs (the marker never kept a time), and the marker
-- leaves its tags; the other tags keep their order. updated_at is left as it
-- was: nobody changed the list. No row is deleted; a list without the marker
-- is not touched.

ALTER TABLE prompt_lists ADD COLUMN archived_at TEXT;

UPDATE prompt_lists
   SET archived_at = datetime('now'),
       tags = (SELECT json_group_array(t.value)
                 FROM (SELECT value FROM json_each(prompt_lists.tags)
                        WHERE value != '~archived'
                        ORDER BY key) AS t)
 WHERE EXISTS (SELECT 1 FROM json_each(prompt_lists.tags)
                WHERE value = '~archived');

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   UPDATE prompt_lists SET tags = json_insert(tags, '$[#]', '~archived')
--    WHERE archived_at IS NOT NULL;
--   ALTER TABLE prompt_lists DROP COLUMN archived_at;
