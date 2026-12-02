-- <!-- AGENT_HEADER
-- role: code
-- purpose: 193_managed_repos_depth — managed_repos.tier holds a retrieval DEPTH
--   (graph | semantic), no longer air/advanced/pro. Maps stored rows and swaps
--   the CHECK constraint.
-- index: content
-- AGENT_HEADER_END -->
--
-- Why this migration exists
--   air/advanced/pro is the EDITION (ai_models.edition), okuro's only tier
--   (owner ruling 2026-10-05). The per-repo retrieval depth reused the same
--   words for a different axis, so About · Tiers showed "Pro" twice with two
--   meanings. The depth is renamed:
--     air       -> graph     (code graph + BM25 only)
--     advanced  -> semantic  (+ neural embeddings)
--     pro       -> semantic  (SCIP cross-repo was never built; a row that said
--                             pro got exactly what advanced gets — embeddings —
--                             so it maps to the highest real depth)
--   cortex/tier_policy.py owns the vocabulary and still accepts the old names
--   as input (LEGACY_DEPTHS).
--
-- Why a full table rebuild
--   SQLite cannot alter a CHECK constraint in place. SQLite's table-
--   redefinition procedure (as in 060): new table with the live DDL verbatim
--   (081 + the ADD COLUMNs of 088/090/091) and the single change to `tier`,
--   copy rows with the mapping, drop, rename, recreate both indexes. No foreign
--   key, trigger or view references managed_repos.
--
-- FK toggle note: applied via executescript() in autocommit (see sqlite.py),
--   so PRAGMA foreign_keys=OFF takes effect.

PRAGMA foreign_keys = OFF;

CREATE TABLE managed_repos_new (
    id                TEXT PRIMARY KEY,
    url               TEXT NOT NULL,
    workspace         TEXT NOT NULL DEFAULT 'default',
    name              TEXT NOT NULL,
    path              TEXT NOT NULL,
    tier              TEXT NOT NULL DEFAULT 'graph'
                          CHECK (tier IN ('graph', 'semantic')),
    status            TEXT NOT NULL DEFAULT 'pending'
                          CHECK (status IN ('pending', 'cloning', 'indexing', 'ready', 'error')),
    last_indexed_sha  TEXT,
    error             TEXT,
    default_branch    TEXT,
    project_id        TEXT,
    created_at        TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at        TEXT NOT NULL DEFAULT (datetime('now')),
    token_key         TEXT,
    username          TEXT,
    last_synced_at    TEXT,
    last_change       TEXT,
    pr_username       TEXT
);

INSERT INTO managed_repos_new (
    id, url, workspace, name, path, tier, status, last_indexed_sha, error,
    default_branch, project_id, created_at, updated_at, token_key, username,
    last_synced_at, last_change, pr_username
)
SELECT
    id, url, workspace, name, path,
    CASE tier WHEN 'air' THEN 'graph' ELSE 'semantic' END,
    status, last_indexed_sha, error, default_branch, project_id, created_at,
    updated_at, token_key, username, last_synced_at, last_change, pr_username
FROM managed_repos;

DROP TABLE managed_repos;
ALTER TABLE managed_repos_new RENAME TO managed_repos;

CREATE INDEX IF NOT EXISTS idx_managed_repos_workspace ON managed_repos(workspace);
CREATE INDEX IF NOT EXISTS idx_managed_repos_status ON managed_repos(status);

PRAGMA foreign_keys = ON;
