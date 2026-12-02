-- <!-- AGENT_HEADER
-- role: code
-- purpose: 201_role_shelves — a role's shelf: the ingested files (okuro.files)
--   it reads from. roles_get carries a cited "From your shelf" block built
--   from these files; shelf_learn turns one file into KG claims.
-- index: content
-- AGENT_HEADER_END -->
--
-- One row per (role, file). Both sides cascade: a deleted role or a deleted
-- file takes its shelf rows with it (PRAGMA foreign_keys=ON is set on every
-- connection, okuro/db/sqlite.py). The shelf holds a REFERENCE — the units,
-- vectors and evidence artifact stay owned by okuro.files.
--
-- learned_at / claims_learned record the last shelf_learn run (claim
-- extraction over the file's units into kg_triples): when, and how many live
-- triples cited the file right after it. NULL = never learned here. Listings
-- read the CURRENT count from kg_triples by the file's evidence artifact, so
-- this column is a snapshot, never the source of truth.

CREATE TABLE IF NOT EXISTS role_shelves (
    role_id        TEXT NOT NULL REFERENCES roles(role_id) ON DELETE CASCADE,
    file_id        TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    added_at       TEXT NOT NULL DEFAULT (datetime('now')),
    added_by       TEXT,
    note           TEXT,
    learned_at     TEXT,
    claims_learned INTEGER,
    PRIMARY KEY (role_id, file_id)
);

CREATE INDEX IF NOT EXISTS idx_role_shelves_file ON role_shelves(file_id);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP TABLE role_shelves;
