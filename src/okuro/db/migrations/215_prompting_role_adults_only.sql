-- <!-- AGENT_HEADER
-- role: code
-- purpose: Owner rule 2026-10-16 ("no children - rest is allowed") - the
--   role model-prompting-expert designs test matrices with adults only: no
--   test input depicts a child or a minor, for any model, and okuro refuses
--   a batch or run whose words name one (ai_models.test_subjects). A subject
--   rule, not an NSFW screen: nothing else changes.
-- index: content
-- AGENT_HEADER_END -->
--
-- WHY. On a live onboarding (2026-10-16) a third-party fine-tune drew people
-- nude when their clothing was not named, and a test watercolour of two
-- children came out with shirtless children; only the AI reviewer stopped
-- the next test set that still had children in it. The owner ruled: children
-- are never test subjects, for any model; everything else is allowed. The
-- onboarding instruction carries the rule (onboarding_prompt
-- TEST_SUBJECTS_RULE) and okuro checks the words; this migration puts it into
-- the test-matrix step of the role that designs the test inputs.
--
-- THE WRITE PATH. Role bodies live in the roles table and a shipped role's
-- text changes by migration (precedent 210, 211, 213). This one does not
-- restate 213's text: replace() appends one sentence after the test-matrix
-- step of each body (full, lean) and one constraint line (micro). Where an
-- install's text no longer carries the 213 anchor (a user edit), replace()
-- changes nothing - the user's text stands. No row in role_ship_promotions
-- (211 requested the promotion once; a settled request never runs again).
--
-- COLUMN AUTHORITY (okuro/roles/columns.py): content columns only.
--
-- ROLLBACK (statements; this repo has no rollback files):
--   the inverse replace() of each column below (new text -> anchor), then
--   DELETE FROM _migrations WHERE name = '215_prompting_role_adults_only.sql';

UPDATE roles SET
    prompt       = replace(prompt,
        '4. **Matrix.** One `test_batch` job step pinned to the draft with the translator on: fixed seeds; several inputs of several kinds (short and long, plain and detailed, different subjects — what the Module''s inputs allow); one variable per variant when two rules are compared; both `quick` and `best`; every declared mode.',
        '4. **Matrix.** One `test_batch` job step pinned to the draft with the translator on: fixed seeds; several inputs of several kinds (short and long, plain and detailed, different subjects — what the Module''s inputs allow); one variable per variant when two rules are compared; both `quick` and `best`; every declared mode. Adults only: no test input depicts a child or a minor, for any model — not in the words, not in the start pictures; a person in a test is an adult. okuro refuses a test batch or run whose words name a child or a minor.'),
    lean_prompt  = replace(lean_prompt,
        '4. Matrix: one `test_batch` pinned to the draft with the translator on; fixed seeds, several inputs of several kinds, one rule per variant when rules are compared, `quick` and `best`, every declared mode.',
        '4. Matrix: one `test_batch` pinned to the draft with the translator on; fixed seeds, several inputs of several kinds, one rule per variant when rules are compared, `quick` and `best`, every declared mode. Adults only: no test input depicts a child or a minor, for any model (okuro refuses such a batch).'),
    micro_prompt = replace(micro_prompt,
        '  - a negative prompt only when the model''s sampling uses one',
        '  - a negative prompt only when the model''s sampling uses one
  - test inputs depict adults only, never a child or a minor, for any model (okuro refuses such a batch)'),
    updated_at   = datetime('now')
WHERE role_id = 'model-prompting-expert';
