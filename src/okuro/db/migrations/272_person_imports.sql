-- <!-- AGENT_HEADER
-- role: code
-- purpose: 272_person_imports — PEOPLE-PORT W2b (owner decisions 87f6c559,
--   ed15516e): one row per first-person file or notes import about a person —
--   metadata and short evidence quotes only, never the text itself. The
--   proposals it made live in person_sources (applied=0, source_ref imp:<id>).
--   Owner level: erased, merged and named in the export with the person.
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. Built as placeholder 267; renumbered to 271, then 272, as PEOPLE-PORT W2b
-- landed on feat/people-port (2026-11-19), because main had taken 267–270
-- (267_studio_films.sql first), and main took 271 before M2. Nothing refers to the number.
--
-- Additive only: one new table.
--
-- MINIMISATION (R2 Q4 = B). No full text: the owner keeps the original file.
-- What stays is what provenance needs — the file name, its sha256, who the
-- material came from (an attestation, not a check), the extractor that read
-- it, and per proposed item a quote of at most 280 characters with e-mail
-- addresses and phone numbers scrubbed (critique L3).
--
--   id              imp_<12 hex>
--   kind            closed set, CHECKed: file · notes
--   filename        the uploaded file's name (notes: NULL)
--   sha256          of the uploaded bytes, or of the UTF-8 notes text
--   source_type     the ledger type its fact proposals carry: eml · pdf · notes
--   collected_from  the owner's ATTESTATION, CHECKed: person (they wrote and
--                   sent it) · owner (the owner's own notes). Never verified.
--   lens            'all' or a hat (affiliations.id) the traits were proposed for
--   evidence        JSON [{item, kind, field, lens, source_id, quote}] — one
--                   entry per proposed item; quote ≤280 chars or null
--   extractor_*     the LOCAL provider and model that read it (no cloud)
--   writer          the owner-session label of the write (web:people-ng@owner)
--   withdrawn_at    set when the owner withdrew the import while it still had
--                   accepted values: the row keeps the import's identity, so
--                   Remove (undo) stays reachable; it goes once nothing
--                   accepted remains. NULL = active.
--
-- PERSON DATA. person_id has ON DELETE CASCADE, and person_erase also deletes
-- the rows explicitly; person_merge re-points them to the kept person (its
-- pending proposals move there too). Registered in peer/persons.py and pinned
-- by the schema-discovery guards (tests/peer/test_person_erase.py,
-- tests/peer/test_people_ng_merge.py). Never in okuro's `files` store: file
-- tools are agent-readable (memory 4268d0c7).
CREATE TABLE IF NOT EXISTS person_imports (
    id                  TEXT PRIMARY KEY,
    person_id           TEXT NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    kind                TEXT NOT NULL CHECK (kind IN ('file', 'notes')),
    filename            TEXT,
    sha256              TEXT NOT NULL,
    source_type         TEXT NOT NULL CHECK (source_type IN ('eml', 'pdf', 'notes')),
    collected_from      TEXT NOT NULL CHECK (collected_from IN ('person', 'owner')),
    lens                TEXT NOT NULL DEFAULT 'all',
    evidence            TEXT NOT NULL DEFAULT '[]',
    extractor_provider  TEXT,
    extractor_model     TEXT,
    writer              TEXT NOT NULL,
    created_at          TEXT NOT NULL DEFAULT (datetime('now')),
    withdrawn_at        TEXT,
    CHECK (filename IS NULL OR kind = 'file')
);

CREATE INDEX IF NOT EXISTS idx_person_imports_person
    ON person_imports(person_id, created_at DESC);
