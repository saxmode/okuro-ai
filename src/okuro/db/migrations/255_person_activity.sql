-- <!-- AGENT_HEADER
-- role: code
-- purpose: 255_person_activity — PEOPLE-NG phase 1 U-P1 (contract r2 §3,
--   critique B3): the owner's activity log per person — note · met ·
--   follow-up · pinned memory quote — as owner-level, person-keyed rows that
--   erasure, merge and export reach. Notes and todos are agent-readable
--   stores; this table is not.
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. 242 is provisional: it is the next free number on this branch, and
-- an unmerged branch also holds a 242. The lead assigns the final number at
-- landing (db/sqlite.py refuses a gap or a duplicate). Nothing refers to it.
--
-- Additive only: one new table.
--
-- PERSON DATA. person_id has ON DELETE CASCADE, and person_erase also deletes
-- the rows explicitly (a cascade fires only with PRAGMA foreign_keys=ON);
-- person_merge re-points M's rows to K. Both are registered in
-- peer/persons.py and enforced by the schema-discovery guards
-- (tests/peer/test_person_erase.py, tests/peer/test_people_ng_merge.py).
--
--   kind    closed set, CHECKed: note · met · followup · pin (a pinned memory
--           quote, owner ruling D-B1-9). A new kind is a migration.
--   at      when it happened (owner-entered, else now), UTC 'YYYY-MM-DD HH:MM:SS'
--   text    owner free text; a pin holds the verbatim quote (≤300 chars,
--           substring-checked by the pin route). Never copied to a todo.
--   todo_id the follow-up's todo. No FK: todos are erased by their
--           source_event_id (people:followup:<person_id>:<activity id>).
--   ref     a pin's source: mem:<id> · art:<id> · note:<id>
--   writer  the owner-session label of the write (web:people-ng@owner)
CREATE TABLE IF NOT EXISTS person_activity (
    id          TEXT PRIMARY KEY,
    person_id   TEXT NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL CHECK (kind IN ('note', 'met', 'followup', 'pin')),
    at          TEXT NOT NULL,
    text        TEXT,
    due_at      TEXT,
    done_at     TEXT,
    todo_id     TEXT,
    ref         TEXT,
    writer      TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now')),
    CHECK (due_at IS NULL OR kind = 'followup'),
    CHECK (done_at IS NULL OR kind = 'followup'),
    CHECK (ref IS NULL OR kind = 'pin')
);

CREATE INDEX IF NOT EXISTS idx_person_activity_person_at
    ON person_activity(person_id, at DESC);
