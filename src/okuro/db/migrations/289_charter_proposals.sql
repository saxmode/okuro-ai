-- <!-- AGENT_HEADER
-- role: code
-- purpose: 289_charter_proposals — the owner's approval ledger for project
--   charters. An agent proposes; only the owner's tap makes a charter live.
-- index: content
-- AGENT_HEADER_END -->
--
-- Owner decision 2026-11-27 (option B: owner authority only ever comes from
-- something the owner did). The charter is injected into every bootstrap as
-- "human-approved doctrine", yet set_project_charter wrote it straight from
-- any agent call: the tool text said "draft -> human approves -> set here",
-- and nothing enforced the middle step. The widest-reach channel in okuro had
-- the weakest gate.
--
-- Same shape as role_releases (236): one row per (project, exact text). A
-- proposal names the text by its sha, and the owner's approval covers exactly
-- the text he read. A newer proposal for the same project supersedes an older
-- unanswered one, so his queue shows one row per project.
--
-- Rollback: DROP TABLE charter_proposals;

CREATE TABLE IF NOT EXISTS charter_proposals (
    project        TEXT NOT NULL,
    body_sha       TEXT NOT NULL,
    body           TEXT NOT NULL,
    state          TEXT NOT NULL
                   CHECK (state IN ('requested', 'approved', 'declined', 'superseded')),
    requested_at   TEXT NOT NULL DEFAULT (datetime('now')),
    requested_by   TEXT NOT NULL DEFAULT '',
    session_id     TEXT,
    request_line   TEXT NOT NULL DEFAULT '',
    decided_at     TEXT,
    decided_by     TEXT,
    decision_note  TEXT,
    PRIMARY KEY (project, body_sha)
);

CREATE INDEX IF NOT EXISTS idx_charter_proposals_state ON charter_proposals(state);
