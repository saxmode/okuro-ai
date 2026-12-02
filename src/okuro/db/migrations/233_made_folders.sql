-- <!-- AGENT_HEADER
-- role: code
-- purpose: 233_made_folders — the user's own folders in PRODUCE · Made. An
--   adjacency list (parent_id self-reference, as notes' 079 folders) so folders
--   nest, persist while empty and move by re-parenting one row; one folder per
--   result (made_folder_items.asset_id is the key — a result sits in one place,
--   like a file). assets.folder is NOT reused: it says where a file came from
--   (pictures, comfyui-governed, make-input, ...) and Made's filters read it.
--   An isolated store (okuro.extensions.isolation) runs this file too, so an
--   isolated scope has folders of its own.
-- index: content
-- AGENT_HEADER_END -->
--
-- No FK cascade: media/made_folders.py reparents explicitly (child folders and
-- results go to the deleted folder's parent) — a folder delete never loses a
-- result.

CREATE TABLE IF NOT EXISTS made_folders (
    id         TEXT PRIMARY KEY,                        -- uuid4
    name       TEXT NOT NULL,
    parent_id  TEXT,                                    -- NULL = top level; self-ref
    sort       INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_made_folders_parent ON made_folders(parent_id);

CREATE TABLE IF NOT EXISTS made_folder_items (
    asset_id   TEXT PRIMARY KEY,                        -- assets.id; one folder per result
    folder_id  TEXT NOT NULL,                           -- made_folders.id
    added_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_made_folder_items_folder ON made_folder_items(folder_id);
