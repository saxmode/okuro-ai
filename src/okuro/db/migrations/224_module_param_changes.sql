-- <!-- AGENT_HEADER
-- role: code
-- purpose: 224_module_param_changes — every Module row SAYS what each of its
--   choice / range knobs changes (okuro-produce model shelf M5, owner
--   decision 8e360ef3: a result offers its Module's own formats, "read from
--   data, not code"). user_params.<knob>.changes = format | amount | effort
--   (okuro.ai_models.recipes.PARAM_CHANGES). "Re-make as <format>" offers
--   only the knobs whose row says ``format`` (make.format_params): Draw's
--   count says ``amount`` (how many pictures, not their format) and
--   Quick/Best says ``effort`` (how hard the model works). Code reads the
--   field, never a knob's name.
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. Next free on this branch after main (223); renumber at merge if
-- another lands first (feat/sources-feeds holds an unmerged 224 and 225).
-- The runner refuses a gap (db/sqlite.py _check_gap). Nothing refers to this
-- number: the tests find the file by its name after the number.
--
-- WHAT IT WRITES. A choice / range knob that does not say what it changes
-- yet gains ``changes``: the effort knob (quality) ``effort``, the amount
-- knob (count) ``amount``, every other choice / range knob ``format`` —
-- which is what model shelf M5 offered for them before this field existed,
-- so no result offers less than it did except the amount of results.
-- Rows written after it carry the field from recipes.DEFAULT_USER_PARAMS (a
-- new Module, R7); the eight seed rows (180) and every data Module made
-- before it are labelled here. Naming the two knobs here is the one-time
-- labelling of rows that predate the field — the rule itself is in the data.
--
-- WHAT IT LEAVES. A knob that already says what it changes keeps its word.
-- A knob of another kind (a port's picture / sound / clip, the own-model
-- pick, a start picture) gains nothing — it is never a format. Every other
-- key, value and value type, and the knobs' order, stay as they were. A row
-- with no knobs, a row that is not a JSON object, and a row holding any knob
-- that is not an object (no writer makes one) are not touched. updated_at is
-- left as it was: nobody changed what the Module does.
--
-- Idempotent: once every choice / range knob says what it changes, the
-- WHERE matches nothing. Safe to re-run.

-- Every JSON read is guarded by a CASE (SQLite does not promise the order
-- the terms of a WHERE are evaluated in): a NULL or non-JSON row reads as
-- '{}' and a knob that is not an object as having no kind, so one bad row
-- can never abort the migration.
UPDATE modules
   SET user_params = (
       SELECT json_group_object(p.key,
                  CASE WHEN json_extract(p.value, '$.kind') IN ('choice', 'range')
                        AND json_type(p.value, '$.changes') IS NULL
                       THEN json_set(p.value, '$.changes',
                                     CASE p.key WHEN 'quality' THEN 'effort'
                                                WHEN 'count' THEN 'amount'
                                                ELSE 'format' END)
                       ELSE json(p.value) END)
         FROM (SELECT key, value FROM json_each(modules.user_params) ORDER BY id) AS p)
 WHERE (CASE WHEN json_valid(user_params) THEN json_type(user_params) END) = 'object'
   AND NOT EXISTS (
       SELECT 1
         FROM json_each(CASE WHEN json_valid(modules.user_params)
                             THEN modules.user_params ELSE '{}' END) AS o
        WHERE o.type <> 'object')
   AND EXISTS (
       SELECT 1
         FROM json_each(CASE WHEN json_valid(modules.user_params)
                             THEN modules.user_params ELSE '{}' END) AS q
        WHERE (CASE WHEN q.type = 'object' THEN json_extract(q.value, '$.kind') END)
              IN ('choice', 'range')
          AND (CASE WHEN q.type = 'object' THEN json_type(q.value, '$.changes')
                    ELSE 'none' END) IS NULL);

-- ROLLBACK (statement, not a file — this repo has no rollback files). It
-- removes the field from every knob, including one that said it before:
--   UPDATE modules SET user_params = (
--       SELECT json_group_object(p.key, json_remove(p.value, '$.changes'))
--         FROM (SELECT key, value FROM json_each(modules.user_params) ORDER BY id) AS p)
--    WHERE json_valid(user_params) AND user_params <> '{}'
--      AND NOT EXISTS (SELECT 1 FROM json_each(modules.user_params) AS o
--                       WHERE o.type <> 'object');
--   DELETE FROM _migrations WHERE name = '224_module_param_changes.sql';
