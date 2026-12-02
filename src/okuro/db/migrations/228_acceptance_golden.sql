-- <!-- AGENT_HEADER
-- role: code
-- purpose: 228_acceptance_golden — the ACCEPTANCE job's data (okuro-produce
--   P3a, plan f763cdcd §5/§7): okuro proves a model works by running it
--   itself, on FIXED inputs, never from an agent's paperwork.
--   recipes.golden = the version's golden set: {schema, recipe_id,
--   recipe_version, built_at, built_from {batches, by_quality, test_runs}, inputs [{n,
--   words, image, image_sha256, seed, quality, mode, sent, by, translator,
--   reference}]} — the inputs + seeds of its last passing test batch per
--   quality, with the words the model got RECORDED once (the translator never
--   runs again: acceptance replays them, so a fixed seed reproduces).
--   feedback_log = append-only feedback rows per Recipe version (acceptance
--   verdicts now; the owner's improve words in P3c) — what the onboarding
--   loop reads when it resumes.
-- index: content
-- AGENT_HEADER_END -->
--
-- Additive. Written by okuro.ai_models.recipes only (set_golden /
-- add_feedback); built by okuro.jobs.acceptance.build_golden from the store's
-- own records, never from a caller's list.
--
-- NUMBER. 228 (review c8117a2e F8: renumbered from 229; P1c takes 229). 227
-- (P1b infra map) lands from feat/infra-map; until this tree holds it,
-- db/sqlite._ALLOWED_GAPS excuses 227 — the exemption retires itself
-- (tests/db/test_migration_safety.py fails while a file and its exemption both
-- exist). The tests find this file by its name after the number.
--
-- Every golden_set event (recipe_events) records the set's sha256
-- (recipes.golden_sha256): acceptance refuses a column that no longer matches
-- the last write it knows of.
--
--   recipes.golden          '{}' = no golden set (acceptance refuses the version)
--   feedback_log.source     acceptance | owner | judge (recipes.FEEDBACK_SOURCES)
--   feedback_log.kind       accepted | not_accepted | improve | yes | no …
--   feedback_log.words      the plain-words line the loop and the owner read
--   feedback_log.detail     JSON — the checks / failures / image digest behind it
--   feedback_log.ref        where it came from (job:<id>, verdict:<id> …)

ALTER TABLE recipes ADD COLUMN golden TEXT NOT NULL DEFAULT '{}';

CREATE TABLE IF NOT EXISTS feedback_log (
    id          TEXT PRIMARY KEY,
    recipe_id   TEXT NOT NULL,
    version     INTEGER NOT NULL,
    source      TEXT NOT NULL,
    kind        TEXT NOT NULL,
    words       TEXT NOT NULL DEFAULT '',
    detail      TEXT NOT NULL DEFAULT '{}',
    ref         TEXT,
    created_by  TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_feedback_log_rv ON feedback_log(recipe_id, version, created_at);

-- ROLLBACK (statements, not a file — this repo has no rollback files):
--   DROP INDEX IF EXISTS idx_feedback_log_rv;
--   DROP TABLE IF EXISTS feedback_log;
--   ALTER TABLE recipes DROP COLUMN golden;
--   DELETE FROM _migrations WHERE name = '228_acceptance_golden.sql';
