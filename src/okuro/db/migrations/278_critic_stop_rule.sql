-- <!-- AGENT_HEADER
-- role: code
-- purpose: Give the critic role a stop rule. load_bearing only for a failure
--   you can name on the live system inside the change's scope, cosmetic when
--   unsure, at most 5 load_bearing, and a re-review judges only what changed.
-- index: content
-- AGENT_HEADER_END -->
--
-- (Written as 274 on 2026-11-22; renumbered to 278 after the owner released the role text on 2026-11-23.)
--
-- WHY. The critic body said "Default verdict is FAIL unless your findings
-- list is empty", "DO NOT soften ambiguous severity — default to
-- `load_bearing`" and "Scorer weighs; you flag". Inside the M3 reviewer
-- pipeline a scorer exists and does the weighing. A role adopted through
-- roles_get, or auto-assigned to a dispatcher, has NO scorer, so every round
-- blocked: about 340 findings before the first merge in the slotline session
-- (report 33bb8674, 2026-11-17). The owner chose the class fix on 2026-11-22.
--
-- WHAT IT DOES NOT TOUCH. The M3 pipeline's own critic prompt
-- (orchestrator/reviewer/critic.py) and its JSON schema
-- (load_bearing | cosmetic) are unchanged. "cosmetic" is the non-blocking
-- bucket that already exists, so no new severity is introduced.
--
-- THE WRITE PATH. Role bodies live in the roles table. A shipped role's text
-- changes by migration (precedents 210, 211, 213). replace() rewrites only
-- the named sentences: a row whose text was edited on purpose keeps its
-- edits, and a second apply is a no-op. Content columns only (roles/columns.py);
-- the changed description is re-embedded by the staleness backfill.
--
-- MICRO GRADE. The micro body is a YAML flow list, so every new constraint
-- sentence carries no comma and no ": " (validate_role_structure parses it).

UPDATE roles SET
    -- The full body wraps its purpose sentence, hence the char(10) variant,
    -- and its trait table restates the old default in its own words.
    prompt = replace(replace(replace(replace(replace(replace(replace(replace(replace(prompt,
        'Default verdict is FAIL unless your findings list is' || char(10) || 'empty.',
        'Only a load_bearing finding means FAIL;' || char(10) || 'cosmetic findings never block.'),
        'Strongly conservative: ambiguity resolves to load_bearing and nothing is waved through because it looks fine.',
        'Conservative about evidence: nothing is waved through, and a finding is load_bearing only when its live failure can be named.'),
        'Default verdict is FAIL unless your findings list is empty.',
        'Only a load_bearing finding means FAIL; cosmetic findings never block.'),
        'DO NOT soften ambiguous severity — default to `load_bearing`.',
        'Mark `load_bearing` only for a failure you can name on the live system inside the scope of the change; when unsure use `cosmetic`.'),
        'DO NOT skip a finding because it "feels minor" — Scorer weighs; you flag.',
        'Report at most 5 `load_bearing` findings; on a re-review judge only what changed and never hunt for new flaws.'),
        '**When in doubt: load_bearing.** The Scorer can soften with rationale; you cannot upgrade later.',
        '**load_bearing only for a failure you can name on the live system inside the scope of the change.** When unsure, `cosmetic`. At most 5 load_bearing findings; on a re-review, judge only what changed.'),
        'assign severity, defaulting ambiguous cases to load_bearing.',
        'assign severity, load_bearing only for a failure you can name on the live system and cosmetic when unsure.'),
        'Downgrades severity only when the defect is provably prose-only; otherwise emits load_bearing with the ambiguity stated in the summary',
        'Emits load_bearing only for a failure it can name on the live system inside the scope of the change; everything else is cosmetic'),
        'High-recall flaw finder. FAIL-default.',
        'High-recall flaw finder. FAIL only on a load_bearing finding.'),
    lean_prompt = replace(replace(replace(replace(replace(replace(lean_prompt,
        'Default verdict is FAIL unless your findings list is empty.',
        'Only a load_bearing finding means FAIL; cosmetic findings never block.'),
        'DO NOT soften ambiguous severity — default to `load_bearing`.',
        'Mark `load_bearing` only for a failure you can name on the live system inside the scope of the change; when unsure use `cosmetic`.'),
        'DO NOT skip a finding because it "feels minor" — Scorer weighs; you flag.',
        'Report at most 5 `load_bearing` findings; on a re-review judge only what changed and never hunt for new flaws.'),
        'When in doubt: load_bearing. No verdict — that''s Scorer''s job.',
        'load_bearing only for a failure you can name on the live system inside the scope of the change; when unsure, cosmetic. At most 5 load_bearing. No verdict — that''s Scorer''s job.'),
        'assign severity, defaulting ambiguous cases to load_bearing.',
        'assign severity, load_bearing only for a failure you can name on the live system and cosmetic when unsure.'),
        'High-recall flaw finder. FAIL-default.',
        'High-recall flaw finder. FAIL only on a load_bearing finding.'),
    micro_prompt = replace(replace(replace(micro_prompt,
        'Default verdict is FAIL unless your findings list is empty.',
        'Only a load_bearing finding means FAIL; cosmetic findings never block.'),
        'DO NOT soften ambiguous severity — default to `load_bearing`.',
        'Mark `load_bearing` only for a failure you can name on the live system inside the scope of the change; when unsure use `cosmetic`.'),
        'DO NOT skip a finding because it "feels minor" — Scorer weighs; you flag.',
        'Report at most 5 `load_bearing` findings; on a re-review judge only what changed and never hunt for new flaws.'),
    description = replace(description,
        'Default verdict is FAIL unless the findings list is empty.',
        'Only a load_bearing finding means FAIL.'),
    updated_at = datetime('now')
WHERE role_id = 'critic';
