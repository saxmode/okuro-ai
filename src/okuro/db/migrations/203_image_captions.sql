-- <!-- AGENT_HEADER
-- role: code
-- purpose: 203_image_captions — the caption cache behind okuro.vision.describe
--   (one image, one vision call, ever) and the files.kind CHECK widened to
--   admit 'image', so an uploaded picture lands as a readable row.
-- index: content
-- AGENT_HEADER_END -->
--
-- image_captions — keyed by the sha256 of the image BYTES plus the purpose the
--   caption was asked for. Bytes, not a path or a url: the same diagram
--   attached to forty Confluence pages, copied into a folder and uploaded as a
--   file is ONE caption. A re-sync of an unchanged image is a cache hit and
--   costs nothing. purpose is part of the key because a "caption" and a later
--   purpose (an alt text, a diagram-only extraction) are different answers
--   about the same bytes.
--
-- files (rebuilt) — identical columns, indexes and data; only the kind CHECK
--   gains 'image'. SQLite cannot alter a CHECK in place, so this is the
--   documented table-rebuild procedure (same shape as 193). It is written to
--   be RE-RUNNABLE: the runner applies a script that carries a PRAGMA on its
--   autocommit path, where the body and the ledger row are two statements, so
--   a crash between them re-runs the script on the next boot. Every statement
--   below is safe to run twice: IF NOT EXISTS, a DROP of any half-built
--   files_new first, and a copy that reads every column by name.
--
-- Two tables point at files(id) with ON DELETE CASCADE (role_shelf_files 201,
-- file_sources 202). foreign_keys is OFF for the DROP so the drop does not
-- cascade-delete their rows, and the references bind to the renamed table.

CREATE TABLE IF NOT EXISTS image_captions (
    sha256     TEXT NOT NULL,                         -- sha256 of the image bytes
    purpose    TEXT NOT NULL DEFAULT 'caption',       -- what the caption was asked for
    caption    TEXT NOT NULL,                         -- plain text, <= ~800 chars
    model      TEXT,                                  -- model that wrote it
    provider   TEXT,                                  -- bridge provider id (local / claude / codex …)
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (sha256, purpose)
);

PRAGMA foreign_keys = OFF;

BEGIN;

DROP TABLE IF EXISTS files_new;

CREATE TABLE files_new (
    id                TEXT PRIMARY KEY,
    sha256            TEXT NOT NULL,
    filename          TEXT NOT NULL,
    mime              TEXT,
    byte_size         INTEGER NOT NULL,
    kind              TEXT NOT NULL
        CHECK (kind IN ('text','document','slides','audio','video','image','archive','folder')),
    parent_id         TEXT,
    project           TEXT,
    title             TEXT NOT NULL,
    artifact_id       TEXT,
    extractor         TEXT,
    extractor_version TEXT,
    extract_meta      TEXT NOT NULL DEFAULT '{}',
    status            TEXT NOT NULL DEFAULT 'ok'
        CHECK (status IN ('ok','empty','failed')),
    error             TEXT,
    created_at        TEXT NOT NULL DEFAULT (datetime('now')),
    extracted_at      TEXT,
    supersedes_id     TEXT REFERENCES files(id),
    lineage_id        TEXT
);

INSERT INTO files_new (
    id, sha256, filename, mime, byte_size, kind, parent_id, project, title,
    artifact_id, extractor, extractor_version, extract_meta, status, error,
    created_at, extracted_at, supersedes_id, lineage_id
)
SELECT
    id, sha256, filename, mime, byte_size, kind, parent_id, project, title,
    artifact_id, extractor, extractor_version, extract_meta, status, error,
    created_at, extracted_at, supersedes_id, lineage_id
FROM files;

DROP TABLE files;
ALTER TABLE files_new RENAME TO files;

CREATE UNIQUE INDEX IF NOT EXISTS idx_files_sha_project ON files(sha256, COALESCE(project, ''));
CREATE INDEX IF NOT EXISTS idx_files_parent  ON files(parent_id);
CREATE INDEX IF NOT EXISTS idx_files_project ON files(project);
CREATE INDEX IF NOT EXISTS idx_files_created ON files(created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_files_supersedes
    ON files(supersedes_id) WHERE supersedes_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_files_lineage ON files(lineage_id);

COMMIT;

PRAGMA foreign_keys = ON;

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP TABLE image_captions;
--   the files rebuild is not rolled back: the widened CHECK accepts every row
--   the old one did. Remove 'image' rows first if the old CHECK must return.
