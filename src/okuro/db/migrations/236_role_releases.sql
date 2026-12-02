-- <!-- AGENT_HEADER
-- role: code
-- purpose: 236_role_releases — the owner's release ledger for role text. A role
--   is private (this store only) until the owner releases that exact text to
--   public; only released text may enter a migration (owner rule 2026-11-03).
--   One row per (role, text): a request an agent or a gate filed, then the
--   owner's decision on it. okuro.roles.release reads and writes it; the
--   pre-commit ROLES guard and the export gate refuse text with no
--   `released` row.
-- index: content
-- AGENT_HEADER_END -->
--
-- The text is SNAPSHOT into the row, because the release binds to what the
-- owner read: the live role can change after the request, and a release of
-- "the role" would then cover text nobody saw. body_sha is
-- okuro.roles.release.body_sha over the text columns stored here.
--
-- state:
--   requested   waits on the owner (the human queue's `role` kind)
--   released    the owner released this text to public
--   declined    the owner kept it private
--   superseded  a newer request for the same role replaced it unanswered
--
-- Empty on every install but the owner's: the ledger is his data, the
-- migration ships only its shape.

CREATE TABLE IF NOT EXISTS role_releases (
    role_id        TEXT NOT NULL,
    body_sha       TEXT NOT NULL,
    state          TEXT NOT NULL
                   CHECK (state IN ('requested', 'released', 'declined', 'superseded')),
    domain         TEXT,
    description    TEXT,
    prompt         TEXT,
    lean_prompt    TEXT,
    micro_prompt   TEXT,
    person_preset  TEXT,
    requested_at   TEXT NOT NULL DEFAULT (datetime('now')),
    requested_by   TEXT NOT NULL DEFAULT '',
    request_line   TEXT NOT NULL DEFAULT '',
    decided_at     TEXT,
    decided_by     TEXT,
    decision_note  TEXT,
    PRIMARY KEY (role_id, body_sha)
);

CREATE INDEX IF NOT EXISTS idx_role_releases_state ON role_releases(state);
