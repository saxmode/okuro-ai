-- <!-- AGENT_HEADER
-- role: code
-- purpose: 196_files — uploaded files as durable knowledge. The ORIGINAL bytes
--   live in the content-addressed blob store (okuro.db.blobs, keyed by sha256)
--   and are never deleted; everything derived from them — the extracted text,
--   the units, the vectors — is a disposable cache that can be rebuilt from
--   the blob when the extractor or the embedder changes (owner decision
--   2026-07-24: model-agnostic ⇒ re-embed/re-extract from the original).
-- index: content
-- AGENT_HEADER_END -->
--
-- files      — one row per (sha256, project): what was uploaded, how it was
--              read, and the evidence artifact holding its full text. A zip or
--              a folder is a container row (kind archive/folder, no units); its
--              members are rows with parent_id pointing at it.
-- file_units — the embed source of truth: a page, a slide, a minute of speech.
--              Rebuilt wholesale on re-extract; vectors rebuilt from it.
-- vec_file_units (vec0) is NOT created here — it is declared in
-- embed/repair.py SPECS (source: file_units JOIN files) and created/backfilled
-- by ensure_vec_dims() after migrations, like vec_note_chunks.

CREATE TABLE IF NOT EXISTS files (
    id                TEXT PRIMARY KEY,                       -- uuid4
    sha256            TEXT NOT NULL,                          -- blob key; the original
    filename          TEXT NOT NULL,
    mime              TEXT,
    byte_size         INTEGER NOT NULL,
    kind              TEXT NOT NULL
        CHECK (kind IN ('text','document','slides','audio','video','archive','folder')),
    parent_id         TEXT,                                   -- container (zip / folder) this came from
    project           TEXT,                                   -- project slug (nullable)
    title             TEXT NOT NULL,
    artifact_id       TEXT,                                   -- evidence artifact (full text)
    extractor         TEXT,                                   -- e.g. pdfplumber, ooxml, faster-whisper
    extractor_version TEXT,
    extract_meta      TEXT NOT NULL DEFAULT '{}',             -- JSON: pages/slides/duration_s/language
    status            TEXT NOT NULL DEFAULT 'ok'
        CHECK (status IN ('ok','empty','failed')),
    error             TEXT,
    created_at        TEXT NOT NULL DEFAULT (datetime('now')),
    extracted_at      TEXT
);

-- One row per original per project. COALESCE because project is nullable and
-- SQLite treats NULLs as distinct in a UNIQUE index.
CREATE UNIQUE INDEX IF NOT EXISTS idx_files_sha_project ON files(sha256, COALESCE(project, ''));
CREATE INDEX IF NOT EXISTS idx_files_parent  ON files(parent_id);
CREATE INDEX IF NOT EXISTS idx_files_project ON files(project);
CREATE INDEX IF NOT EXISTS idx_files_created ON files(created_at DESC);

CREATE TABLE IF NOT EXISTS file_units (
    id       TEXT PRIMARY KEY,                                -- uuid4 per unit
    file_id  TEXT NOT NULL,
    unit_idx INTEGER NOT NULL,
    locator  TEXT,                                            -- 'page 3' · 'slide 7' · '00:12:30'
    text     TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_file_units_file ON file_units(file_id);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP TABLE file_units; DROP TABLE files; DROP TABLE IF EXISTS vec_file_units;
