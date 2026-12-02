-- <!-- AGENT_HEADER
-- role: code
-- purpose: 189_licence_acceptances — licence handling option C (owner
--   decision 776c7b47). Every Try needs the owner's "I have checked the
--   licence myself"; each confirmation is kept here as evidence: who, when,
--   which model and request, the licence id and URLs shown, and a snapshot of
--   the licence text with its sha256 at that moment (or why it could not be
--   fetched). One row per licence document: a derivative's base model gets
--   its own row under the same acceptance_id. Also rewrites the stored
--   licence wording that stated a grant as fact ("commercial use permitted")
--   into okuro's reading.
-- index: model_licence_acceptances | legacy licence_reason rewrite
-- AGENT_HEADER_END -->
--
-- Additive. Written by licence_evidence.record_acceptance() from
-- judgement.decide("try", accept_licence=True). Never updated, never pruned:
-- it is the record of what the owner confirmed.

CREATE TABLE IF NOT EXISTS model_licence_acceptances (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    acceptance_id    TEXT NOT NULL,         -- one confirmation (1..n documents)
    catalog_id       TEXT NOT NULL,         -- the model that was tried
    request_id       TEXT,                  -- the onboarding request it created / reused
    role             TEXT NOT NULL,         -- model | base
    subject          TEXT,                  -- whose licence: the model, or the base model
    accepted_by      TEXT NOT NULL,         -- who confirmed (owner token / caller)
    accepted_at      TEXT NOT NULL DEFAULT (datetime('now')),
    licence_state    TEXT,                  -- okuro's reading at that moment (internal)
    licence_id       TEXT,                  -- the uploader's licence tag
    licence_tag      TEXT,                  -- the words shown ("Licence tag: …")
    licence_urls     TEXT,                  -- JSON list of the links shown
    snapshot_url     TEXT,                  -- what was fetched
    snapshot_kind    TEXT NOT NULL,         -- licence-file | licence-link | model-card
                                            -- | civitai-record | none
    snapshot_text    TEXT,                  -- NULL = not fetched (see fetch_error)
    snapshot_sha256  TEXT,                  -- sha256 of snapshot_text (utf-8)
    fetch_error      TEXT,
    disclaimer       TEXT NOT NULL          -- the disclaimer shown with it
);
CREATE INDEX IF NOT EXISTS idx_licence_acceptances_request
    ON model_licence_acceptances(request_id);
CREATE INDEX IF NOT EXISTS idx_licence_acceptances_catalog
    ON model_licence_acceptances(catalog_id);
CREATE INDEX IF NOT EXISTS idx_licence_acceptances_id
    ON model_licence_acceptances(acceptance_id);

-- Stored wording that stated a grant as fact → okuro's reading. The next
-- judgement pass writes the new wording anyway; this covers the rows (and the
-- onboarding requests) shown before it runs.
UPDATE model_discoveries
   SET licence_reason = 'okuro''s reading: likely allows commercial use'
 WHERE licence_reason = 'commercial use permitted';
UPDATE model_discoveries
   SET licence_reason = 'okuro''s reading: ' || licence_reason
 WHERE licence_reason IS NOT NULL AND licence_reason NOT LIKE 'okuro''s reading:%';
UPDATE model_onboarding_requests
   SET licence = replace(licence, '"commercial use permitted"',
                         '"okuro''s reading: likely allows commercial use"')
 WHERE licence LIKE '%"commercial use permitted"%';

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP INDEX IF EXISTS idx_licence_acceptances_id;
--   DROP INDEX IF EXISTS idx_licence_acceptances_catalog;
--   DROP INDEX IF EXISTS idx_licence_acceptances_request;
--   DROP TABLE IF EXISTS model_licence_acceptances;
--   (the wording rewrite is not rolled back: the old words broke the owner rule)
