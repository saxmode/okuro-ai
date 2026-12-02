-- <!-- AGENT_HEADER
-- role: code
-- purpose: 217_repo_workspaces — workspaces on /repos become editable display
--   groups: a repo_workspaces table (name + order) and
--   managed_repos.display_workspace. The storage workspace stays put.
-- index: content
-- AGENT_HEADER_END -->
--
-- Why a second column instead of editing managed_repos.workspace
--   `workspace` is part of a repo's identity: id = <workspace>__<name>, the
--   clone lives at repos/<workspace>/<name>, and the id is the cortex / KG
--   project slug and the vec_cortex partition key (sqlite-vec cannot retag a
--   partition, so a real move means re-embedding). Owner ruling 2026-10-18:
--   dragging a repo to another workspace is a grouping change, not a move —
--   it must be instant and touch nothing but metadata.
--
-- Why a table
--   An empty workspace (just created, or emptied by drag) has no repo to carry
--   its name, and the owner orders workspaces by drag. Both need a row.
--
-- Seed: every repo's display group starts as its storage workspace, and the
-- existing workspaces are ordered alphabetically, the order the page used.

CREATE TABLE IF NOT EXISTS repo_workspaces (
    name        TEXT PRIMARY KEY,
    position    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

ALTER TABLE managed_repos ADD COLUMN display_workspace TEXT;

UPDATE managed_repos SET display_workspace = workspace;

INSERT OR IGNORE INTO repo_workspaces (name, position)
SELECT workspace, ROW_NUMBER() OVER (ORDER BY workspace) - 1
FROM (SELECT DISTINCT workspace FROM managed_repos);
