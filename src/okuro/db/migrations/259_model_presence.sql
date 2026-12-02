-- <!-- AGENT_HEADER
-- role: code
-- purpose: 259_model_presence — model identity slice S1 (design 246581d6,
--   option B): presence per release x model set x variant, kept in SHADOW
--   tables beside model_discoveries.install_state. Nothing reads them to
--   decide what the page shows until slice S5 switches over; install_state
--   and status stay as they are.
-- index: model_presence (one row per variant) | model_presence_rows (one per release)
-- AGENT_HEADER_END -->

-- One variant of one model set of one release (judgement.model_variants over
-- the release's default files). state: here | cold | parked | absent.
CREATE TABLE IF NOT EXISTS model_presence (
    catalog_id   TEXT NOT NULL,
    model        TEXT NOT NULL,      -- the set: a file stem or a pipeline folder
    variant      TEXT NOT NULL,      -- the variant's main files, "|"-joined
    lead         INTEGER NOT NULL DEFAULT 0,   -- 1 = the release's lead set
    state        TEXT NOT NULL,
    bytes        INTEGER,            -- the variant's download (main + parts)
    at_json      TEXT,               -- [{path, local, real_path, rung, tier}] per main file
    checked_at   TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (catalog_id, model, variant)
);

-- The release: here | partly | cold | parked | absent | unknown, from its
-- variants. evidence_json names the lead set and the variants here.
CREATE TABLE IF NOT EXISTS model_presence_rows (
    catalog_id     TEXT PRIMARY KEY,
    state          TEXT NOT NULL,
    lead_model     TEXT,
    sets           INTEGER NOT NULL DEFAULT 0,
    variants       INTEGER NOT NULL DEFAULT 0,
    here_variants  INTEGER NOT NULL DEFAULT 0,
    evidence_json  TEXT,
    checked_at     TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_model_presence_rows_state ON model_presence_rows(state);
