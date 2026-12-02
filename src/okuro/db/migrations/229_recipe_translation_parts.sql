-- <!-- AGENT_HEADER
-- role: code
-- purpose: 229_recipe_translation_parts — the translator's own lines kept in
--   its memo row (okuro-produce WP A6b, gap b7). After the prompt a
--   translator may name the frame shape (ASPECT), settings (PARAMS) and that
--   the person's words are too weak for the model (WORDS TOO WEAK); the row
--   that keeps the words keeps those too, so a reused translation carries
--   them and Make / test readers can show them.
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. 229 is the next free number after main and every open WP branch
-- (228) at the time of writing; another unmerged branch may take it too.
-- Whichever merges second renames its ONE file to the next number (db/sqlite.py
-- refuses a gap). Nothing refers to this number.
--
-- Written and read by okuro.inference.recipe_translator only.
--
--   aspect      "W:H" as the translator gave it (two positive numbers); NULL = none
--   params      a JSON object {setting: scalar value}; NULL = none
--   notice      the WORDS TOO WEAK notice for the person, plain text; NULL = none
--   structured  1 = the translation was asked for these lines (every row
--               written from WP A6b on); 0 = a row from before, never asked —
--               its NULL parts mean "not asked", not "nothing to say"
--
-- Every existing row keeps its words, its key and its route: the memo's key
-- does not cover the answer-lines contract (recipe_translator.instruction),
-- so a translation remembered before this migration is still the one reused.

ALTER TABLE recipe_translations ADD COLUMN aspect TEXT;
ALTER TABLE recipe_translations ADD COLUMN params TEXT;
ALTER TABLE recipe_translations ADD COLUMN notice TEXT;
ALTER TABLE recipe_translations ADD COLUMN structured INTEGER NOT NULL DEFAULT 0;

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   ALTER TABLE recipe_translations DROP COLUMN aspect;
--   ALTER TABLE recipe_translations DROP COLUMN params;
--   ALTER TABLE recipe_translations DROP COLUMN notice;
--   ALTER TABLE recipe_translations DROP COLUMN structured;
