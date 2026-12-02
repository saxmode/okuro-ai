-- <!-- AGENT_HEADER
-- role: code
-- purpose: 232_profile_v2 — Cognitive Profile v2 storage (build contract §2):
--   one row per (person, lens, key) for the 14 sliders and the practical
--   choices, and the L1 allowlist of slider poles proven to move their metric.
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. 232 = next free on main at fd465f6e9 (231_people_ng is the last).
-- If main gains 232 before this merges, rename this ONE file to the next free
-- number (db/sqlite.py refuses a gap or a duplicate). Nothing refers to it.
--
-- Additive only: two new tables, nothing existing is touched. v1's
-- persons.cognitive stays as it is (read-only history for v2).
--
-- person_profile_values
--   lens   'all' or an affiliations.id (the hat the value is scoped to). No FK
--          on purpose: a value set for a hat is the person's statement and
--          must not vanish or turn into an 'all' value when the hat row is
--          removed. A lens naming a hat that no longer exists is IGNORED at
--          read (peer/profile_v2/store.py). Hats move with their ids on
--          person_merge, so a merged lens stays valid.
--   key    a slider key or a practical key from peer/profile_v2/registry.py;
--          validated in code (a new key is a code change, not a migration).
--   value  JSON: int 1..5 for a slider; the typed object for a practical key.
--   source closed set — CHECKed here.
--   writer web:people-ng | <provider>:<session> | survey:<id> | migrate:v1
--
-- PERSON DATA. person_id has ON DELETE CASCADE, and person_erase also deletes
-- the rows explicitly (cascade fires only with PRAGMA foreign_keys=ON);
-- person_merge moves M's rows to K, K's row winning per (lens, key). Both are
-- registered in peer/persons.py and enforced by the schema-discovery guards.
CREATE TABLE IF NOT EXISTS person_profile_values (
    person_id   TEXT NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    lens        TEXT NOT NULL DEFAULT 'all',
    key         TEXT NOT NULL,
    value       TEXT NOT NULL,
    source      TEXT NOT NULL
                CHECK (source IN ('stated', 'your_view', 'observed', 'v1_survey', 'v1_manual')),
    confidence  REAL NOT NULL,
    writer      TEXT,
    updated_at  TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (person_id, lens, key)
);

-- profile_ops_allowlist — written by the L1 probe (`okuro measure profile-ops`,
-- X1). A slider pole emits its instruction only when its row says active = 1
-- AND its prompt_hash still matches what would be sent today.
-- No row = not measured = not active ("not active yet").
--   prompt_hash  registry.op_prompt_hash(slider_key, pole, translator system
--                text) at measurement time. A measurement follows the thing it
--                measured: when the instruction text or the translator's
--                system prompt changes, the hash no longer matches and the row
--                reads as "stale — re-measure" (peer/profile_v2/select.py).
CREATE TABLE IF NOT EXISTS profile_ops_allowlist (
    slider_key    TEXT NOT NULL,
    pole          TEXT NOT NULL CHECK (pole IN ('low', 'high')),
    active        INTEGER NOT NULL DEFAULT 0 CHECK (active IN (0, 1)),
    effect_ratio  REAL,
    noise         REAL,
    measured_at   TEXT,
    run_id        TEXT,
    prompt_hash   TEXT,
    PRIMARY KEY (slider_key, pole)
);

-- profile_v2_migrated — one row per (person, lens, key) that
-- `okuro people migrate-profile-v1 --apply` has handled (inserted, or found a
-- v2 value already there). A handled key is NEVER inserted again: a value the
-- owner cleared after the migration stays cleared on every re-run.
-- Person data: erased and merged with the person (peer/persons.py registries).
CREATE TABLE IF NOT EXISTS profile_v2_migrated (
    person_id    TEXT NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    lens         TEXT NOT NULL,
    key          TEXT NOT NULL,
    outcome      TEXT NOT NULL CHECK (outcome IN ('inserted', 'existed')),
    migrated_at  TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (person_id, lens, key)
);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP TABLE IF EXISTS profile_v2_migrated;
--   DROP TABLE IF EXISTS profile_ops_allowlist;
--   DROP TABLE IF EXISTS person_profile_values;
