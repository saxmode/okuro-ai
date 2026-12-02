-- <!-- AGENT_HEADER
-- role: code
-- purpose: 231_people_ng — PEOPLE-NG (plan v2 §2): the owner's own hats, typed
--   relations between third parties, channels (owner hat × person × purpose)
--   and communication needs (modality access/preference, time budget).
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. 231 is provisional: main is at 230, and the runner refuses a gap, so
-- 232 cannot run on this branch (missing 231). feat/p3c-verdict holds 231 and
-- feat/p3d-registration 230: whichever merges later renames its ONE file to
-- the next free number (db/sqlite.py refuses a gap or a duplicate). Nothing
-- refers to this number.
--
-- Additive only. No table rebuild, no existing constraint loosened: a private
-- channel or a relation without a hat is a NULL hat here, never a NULL
-- company on affiliations (C0 verdict C).
--
-- NO UNIQUE INDEX ON A COLUMN THAT AN FK SETS TO NULL (plan v2.1). A unique
-- index over hat_a/hat_b/hat_id would make `ON DELETE SET NULL` collide the
-- moment two rows differ only by the hat being deleted, and abort
-- affiliation_remove or person_erase. "No duplicate ACTIVE row" is enforced
-- by the writers (peer/relations.py, peer/channels.py) instead.
--
-- Enum-like TEXT columns that grow (companies.kind, person_relations.type,
-- person_channels.purpose_kind / relation_type, person_modality.modality) are
-- validated in code (peer/relations.py, peer/channels.py, peer/comm_needs.py),
-- mirroring 056: a new value is a code change, not a migration. Closed sets
-- that never grow are CHECKed here.
--
-- PERSON DATA. person_relations names a person in TWO columns, so erasure and
-- merge carry an explicit rule per table (peer/persons.py) and
-- tests/peer/test_person_erase.py discovers every column whose foreign key
-- targets persons(id), not just a column called person_id. owner_hats is the
-- owner's own data, never a third party's: it is not person data and never
-- writes user_profile.

-- 1. companies.kind — a board, an initiative or a household is a "company"
--    row too, so a hat needs no nullable company_id.
ALTER TABLE companies ADD COLUMN kind TEXT NOT NULL DEFAULT 'company';

-- 2. owner_hats — the owner's roles (sender side). One default at most.
CREATE TABLE IF NOT EXISTS owner_hats (
    id          TEXT PRIMARY KEY,
    label       TEXT NOT NULL,
    company_id  TEXT REFERENCES companies(id) ON DELETE SET NULL,
    role        TEXT,
    role_class  TEXT,
    context     TEXT NOT NULL DEFAULT 'work'
                CHECK (context IN ('work', 'private', 'civic')),
    is_default  INTEGER NOT NULL DEFAULT 0,
    status      TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'past')),
    valid_from  TEXT,
    valid_to    TEXT,
    notes       TEXT,
    created_at  TEXT DEFAULT (datetime('now')),
    updated_at  TEXT DEFAULT (datetime('now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_owner_hats_default
    ON owner_hats(is_default) WHERE is_default = 1;

-- 3. person_relations — a typed edge between two third-party persons,
--    optionally naming the hat each side wears in it.
CREATE TABLE IF NOT EXISTS person_relations (
    id          TEXT PRIMARY KEY,
    person_a    TEXT NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    hat_a       TEXT REFERENCES affiliations(id) ON DELETE SET NULL,
    person_b    TEXT NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    hat_b       TEXT REFERENCES affiliations(id) ON DELETE SET NULL,
    type        TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'past')),
    valid_from  TEXT,
    valid_to    TEXT,
    notes       TEXT,
    source      TEXT NOT NULL DEFAULT 'manual',
    created_at  TEXT DEFAULT (datetime('now')),
    updated_at  TEXT DEFAULT (datetime('now')),
    CHECK (person_a <> person_b)
);

CREATE INDEX IF NOT EXISTS idx_person_relations_a ON person_relations(person_a);
CREATE INDEX IF NOT EXISTS idx_person_relations_b ON person_relations(person_b);

-- 4. person_channels — owner hat × person (× their hat, or private capacity)
--    × purpose/project. The unit channel_resolve reads.
CREATE TABLE IF NOT EXISTS person_channels (
    id                TEXT PRIMARY KEY,
    owner_hat_id      TEXT NOT NULL REFERENCES owner_hats(id) ON DELETE CASCADE,
    person_id         TEXT NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    hat_id            TEXT REFERENCES affiliations(id) ON DELETE SET NULL,
    capacity          TEXT NOT NULL DEFAULT 'hat'
                      CHECK (capacity IN ('hat', 'private')),
    relation_type     TEXT,
    purpose_kind      TEXT NOT NULL DEFAULT 'general',
    purpose           TEXT,
    project_slug      TEXT REFERENCES projects(id) ON DELETE SET NULL,
    brand_company_id  TEXT REFERENCES companies(id) ON DELETE SET NULL,
    language          TEXT,
    register          TEXT CHECK (register IS NULL OR register IN ('formal', 'neutral', 'informal')),
    status            TEXT NOT NULL DEFAULT 'active'
                      CHECK (status IN ('active', 'archived')),
    created_at        TEXT DEFAULT (datetime('now')),
    updated_at        TEXT DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_person_channels_person ON person_channels(person_id);
CREATE INDEX IF NOT EXISTS idx_person_channels_owner_hat ON person_channels(owner_hat_id);
CREATE INDEX IF NOT EXISTS idx_person_channels_hat ON person_channels(hat_id);

-- 5. person_modality — access (required/prohibited) and ranked preference per
--    container. Deterministic routing data: read by channel_resolve, never
--    projected into a prompt.
CREATE TABLE IF NOT EXISTS person_modality (
    person_id   TEXT NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    modality    TEXT NOT NULL,
    usage       TEXT NOT NULL CHECK (usage IN ('required', 'prohibited', 'preferred')),
    rank        INTEGER,
    basis       TEXT NOT NULL DEFAULT 'owner_observed'
                CHECK (basis IN ('self_stated', 'owner_observed', 'proposal')),
    source      TEXT,
    updated_at  TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (person_id, modality)
);

-- 6. person_comm_needs — one row per person: time budget + canonical form.
CREATE TABLE IF NOT EXISTS person_comm_needs (
    person_id            TEXT PRIMARY KEY REFERENCES persons(id) ON DELETE CASCADE,
    time_budget_minutes  INTEGER,
    canonical_form       TEXT DEFAULT 'page',
    source               TEXT,
    updated_at           TEXT DEFAULT (datetime('now'))
);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP TABLE IF EXISTS person_comm_needs;
--   DROP TABLE IF EXISTS person_modality;
--   DROP TABLE IF EXISTS person_channels;
--   DROP TABLE IF EXISTS person_relations;
--   DROP TABLE IF EXISTS owner_hats;
--   ALTER TABLE companies DROP COLUMN kind;
