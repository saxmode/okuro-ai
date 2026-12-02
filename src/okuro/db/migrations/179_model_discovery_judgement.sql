-- <!-- AGENT_HEADER
-- role: code
-- purpose: 179_model_discovery_judgement — Discovery v2 package D5a. ONE
--   judgement per discovery (okuro.ai_models.judgement): the triggers that
--   fired (T1 new family · T2 new mode · T3 upgrade · T4 chains unlocked ·
--   T5 a quant that fits), the plain-word reasons, a score and the licence
--   state; the notices filed for them (immediate signal or morning-brief
--   digest, once per candidate + trigger); the user's decisions on the
--   "New for you" surface (try | dismiss | later); and the onboarding
--   requests a "Try it" creates (package D6 consumes them).
-- index: content
-- AGENT_HEADER_END -->
--
-- Additive. Populated by judgement.judge_discoveries() at the end of the
-- daily model-suggestions run and by the decision API.
--
-- model_discoveries gains (NULL = never judged, the three-state rule of
-- 152/153/172/176/178):
--   triggers        JSON [{id: T1..T5, size?: large|small, reasons: [...]}]
--   reasons         JSON [plain-word reasons], gates first when not interesting
--   judge_score     REAL, ordering only
--   licence_state   commercial | conditional | non_commercial | unknown | not_here
--   licence_reason  plain words
--   judged_at       when the judgement last ran for the row

ALTER TABLE model_discoveries ADD COLUMN triggers TEXT;
ALTER TABLE model_discoveries ADD COLUMN reasons TEXT;
ALTER TABLE model_discoveries ADD COLUMN judge_score REAL;
ALTER TABLE model_discoveries ADD COLUMN licence_state TEXT;
ALTER TABLE model_discoveries ADD COLUMN licence_reason TEXT;
ALTER TABLE model_discoveries ADD COLUMN judged_at TEXT;

-- --- model_discovery_notices: what was said, once per candidate + trigger ----
-- channel immediate = a signal was filed (signal_id); digest = a morning-brief
-- line, briefed_at stamped after the brief rendered. Only the FIRST candidate
-- of a subject (a new mode, a new family) is immediate; the rest of that
-- subject go to the digest (judgement.dispatch_notices).
CREATE TABLE IF NOT EXISTS model_discovery_notices (
    catalog_id   TEXT NOT NULL,
    trigger      TEXT NOT NULL,          -- T1 | T2 | T3 | T4 | T5
    channel      TEXT NOT NULL,          -- immediate | digest
    size         TEXT,                   -- T3 only: large | small
    subject      TEXT,                   -- what the news is ABOUT: the new mode (T2),
                                         -- family / template / repo (T1), the row (T3)
    text         TEXT NOT NULL,
    signal_id    TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    briefed_at   TEXT,
    PRIMARY KEY (catalog_id, trigger)
);
CREATE INDEX IF NOT EXISTS idx_discovery_notices_digest
    ON model_discovery_notices(channel, briefed_at);

-- --- model_discovery_decisions: the user's answer, kept for later ranking ----
CREATE TABLE IF NOT EXISTS model_discovery_decisions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    catalog_id   TEXT NOT NULL,
    decision     TEXT NOT NULL,          -- try | dismiss | later
    triggers     TEXT,                   -- JSON trigger ids at decision time
    request_id   TEXT,                   -- try → the onboarding request
    decided_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_discovery_decisions_cid
    ON model_discovery_decisions(catalog_id);

-- --- model_onboarding_requests: "Try it" → work for package D6 --------------
-- target_kind existing = embed in a Module that already covers the mode;
-- new = suggest a new Module. budget = JSON {download_gb, disk_gb,
-- est_download_minutes, basis}. status queued → (D6) researching → … .
CREATE TABLE IF NOT EXISTS model_onboarding_requests (
    id            TEXT PRIMARY KEY,
    catalog_id    TEXT NOT NULL,
    display_name  TEXT,
    modes         TEXT,                  -- JSON list of mode ids
    target_module TEXT,                  -- ability id, or the new mode id
    target_kind   TEXT NOT NULL,         -- existing | new
    target_label  TEXT,                  -- plain words
    chains        TEXT,                  -- JSON chain labels it unlocks
    licence       TEXT,                  -- JSON {state, reason, accepted}
    fit           TEXT,                  -- JSON best placement
    budget        TEXT,                  -- JSON (see above)
    triggers      TEXT,                  -- JSON trigger ids
    status        TEXT NOT NULL DEFAULT 'queued',
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_onboarding_requests_cid
    ON model_onboarding_requests(catalog_id, status);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP INDEX IF EXISTS idx_onboarding_requests_cid;
--   DROP TABLE IF EXISTS model_onboarding_requests;
--   DROP INDEX IF EXISTS idx_discovery_decisions_cid;
--   DROP TABLE IF EXISTS model_discovery_decisions;
--   DROP INDEX IF EXISTS idx_discovery_notices_digest;
--   DROP TABLE IF EXISTS model_discovery_notices;
--   ALTER TABLE model_discoveries DROP COLUMN judged_at;
--   ALTER TABLE model_discoveries DROP COLUMN licence_reason;
--   ALTER TABLE model_discoveries DROP COLUMN licence_state;
--   ALTER TABLE model_discoveries DROP COLUMN judge_score;
--   ALTER TABLE model_discoveries DROP COLUMN reasons;
--   ALTER TABLE model_discoveries DROP COLUMN triggers;
