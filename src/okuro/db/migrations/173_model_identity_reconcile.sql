-- <!-- AGENT_HEADER
-- role: code
-- purpose: 173_model_identity_reconcile — discovery v2 D1a. "Is this discovery
--   installed?" answered by CONTENT on both sides instead of by name:
--   model_unit_files indexes every weight file of every unit (size, HF-cache
--   blob sha256, cached 2 MiB file identity); model_release_manifests /
--   model_release_files cache a release's file list (HF ?blobs=true, Civitai
--   versions) and the remote 2 MiB identity read by HTTP Range. The four
--   install_* columns on model_discoveries carry the reconciled on-disk fact,
--   kept apart from `status` so the user's own words are never overwritten.
-- index: content
-- AGENT_HEADER_END -->
--
-- Additive. Nothing is populated here: `okuro models reconcile` (one-shot
-- backfill) and the daily model-store-scan (ai_models.reconcile) write it.
--
-- WHY NOT A FULL HASH. Identity stays size + sha256(first 1 MiB + last 1 MiB)
-- (store_scan.compute_identity, decision ac42ab83). The biggest file here is
-- 49.6 GB; a full sha256 is hours of reads per pass. An HF cache needs no read
-- at all: its blob filename IS the LFS sha256.

-- --- every weight file of every unit -----------------------------------------
-- rel_file is relative to the unit's own path (for an HF cache: the snapshot
-- path below the revision dir, which is where the file NAME lives). No FK to
-- model_units: a unit that goes missing keeps its rows until its store is
-- re-indexed, and every reader joins on status != 'missing'.
CREATE TABLE IF NOT EXISTS model_unit_files (
    unit_id       TEXT NOT NULL,
    rel_file      TEXT NOT NULL,
    name          TEXT NOT NULL,
    size_bytes    INTEGER NOT NULL,
    sha256        TEXT,              -- HF-cache blob name (exact LFS sha256)
    file_identity TEXT,              -- "<size>:<hash32>", computed on demand, cached
    real_path     TEXT,
    indexed_at    TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (unit_id, rel_file)
);
CREATE INDEX IF NOT EXISTS idx_model_unit_files_size ON model_unit_files(size_bytes);
CREATE INDEX IF NOT EXISTS idx_model_unit_files_sha  ON model_unit_files(sha256);

-- --- a release's file list, as its source states it --------------------------
-- One ledger row per fetch so "fetched, source said nothing" (ok=0) differs
-- from "never asked" (no row).
CREATE TABLE IF NOT EXISTS model_release_manifests (
    catalog_id  TEXT PRIMARY KEY,
    source      TEXT NOT NULL,       -- huggingface | civitai
    ref         TEXT NOT NULL,       -- repo id | model id
    revision    TEXT,                -- HF commit sha the file list belongs to
    ok          INTEGER NOT NULL DEFAULT 1,
    note        TEXT,
    files       INTEGER NOT NULL DEFAULT 0,
    fetched_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS model_release_files (
    catalog_id    TEXT NOT NULL,
    path          TEXT NOT NULL,     -- rfilename (HF) | <versionId>/<name> (Civitai)
    size_bytes    INTEGER NOT NULL,
    size_exact    INTEGER NOT NULL DEFAULT 1,   -- 0 = Civitai sizeKB, rounded
    sha256        TEXT,              -- LFS sha256 / Civitai SHA256
    role          TEXT NOT NULL DEFAULT 'primary',  -- primary | component | other
    file_identity TEXT,              -- remote 2 MiB identity, read by HTTP Range
    PRIMARY KEY (catalog_id, path)
);
CREATE INDEX IF NOT EXISTS idx_model_release_files_size ON model_release_files(size_bytes);

-- --- the reconciled on-disk fact on each discovery ------------------------------
-- install_state: present | absent | gone (was installed, files are not here)
-- | unknown (source silent and no local proof) | NULL (never reconciled).
ALTER TABLE model_discoveries ADD COLUMN install_state TEXT;
ALTER TABLE model_discoveries ADD COLUMN install_unit TEXT;
ALTER TABLE model_discoveries ADD COLUMN install_evidence TEXT;
ALTER TABLE model_discoveries ADD COLUMN install_checked_at TEXT;
CREATE INDEX IF NOT EXISTS idx_model_disc_install_state ON model_discoveries(install_state);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP TABLE IF EXISTS model_release_files;
--   DROP TABLE IF EXISTS model_release_manifests;
--   DROP TABLE IF EXISTS model_unit_files;
--   DROP INDEX IF EXISTS idx_model_disc_install_state;
--   (the four model_discoveries columns stay; SQLite < 3.35 cannot drop them)
