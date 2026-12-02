-- <!-- AGENT_HEADER
-- role: code
-- purpose: 174_model_discovery_feeds — Discovery v2 package D3 (daily feeds
--   v1). The state the five daily feeds need between runs: an ETag/commit
--   cache per feed, the Civitai base-model list it diffs against, the first
--   sighting of each new family, a daily trending/likes snapshot for deltas,
--   the quantized children of a candidate with the GPUs each fits, the model
--   files every ComfyUI template installs, and one cost/health line per
--   source per run.
-- index: content
-- AGENT_HEADER_END -->
--
-- Additive. Nothing here is populated by the migration; every table is
-- written by `okuro.ai_models.feeds` during `suggest.run_suggestions`.
-- No foreign keys: a feed row may name a catalog id that never became a
-- discovery (it failed the gate), and that is still a fact worth keeping.

-- --- model_feed_state: one cached value per feed key ------------------------
-- Keys in use: comfy.index (templates index.json body + etag),
-- comfy.commit (main HEAD sha of Comfy-Org/workflow_templates),
-- civitai.active_base_models (JSON list from /api/v1/enums).
CREATE TABLE IF NOT EXISTS model_feed_state (
    key         TEXT PRIMARY KEY,
    value       TEXT,
    etag        TEXT,
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- --- model_family_events: a family the source did not list yesterday --------
-- Data for the T1 "new family" trigger (package D5 decides what to say).
-- The first run of a feed records its baseline WITHOUT events, so a fresh
-- install does not announce 77 "new" families.
CREATE TABLE IF NOT EXISTS model_family_events (
    source         TEXT NOT NULL,      -- civitai | comfy-templates
    family         TEXT NOT NULL,
    first_seen_at  TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (source, family)
);

-- --- model_feed_snapshots: one row per candidate per day --------------------
-- Absolute HF numbers are gameable (research 37c556ab §2b); the delta from
-- yesterday is the signal. children = HF childrenModelCount JSON when known.
CREATE TABLE IF NOT EXISTS model_feed_snapshots (
    catalog_id      TEXT NOT NULL,
    day             TEXT NOT NULL,     -- YYYY-MM-DD (UTC)
    trending_score  REAL,
    likes           INTEGER,
    downloads       INTEGER,
    children        TEXT,
    PRIMARY KEY (catalog_id, day)
);

-- --- model_quant_children: HF model tree, quantized branch ------------------
-- Which repackaged quant of a candidate fits which GPU of this machine.
-- Data only; the T5 "fitting quant landed" trigger is package D5's.
CREATE TABLE IF NOT EXISTS model_quant_children (
    base_catalog_id  TEXT NOT NULL,
    child_repo       TEXT NOT NULL,
    quant            TEXT,             -- Q4_K_M / int8 / fp8 / nvfp4 … parsed from the name
    size_gb          REAL,             -- NULL = the source publishes no size
    size_basis       TEXT,             -- gguf-file | safetensors-params | unknown
    fits             TEXT,             -- JSON list of GPU names it fits on, idle
    fits_24          INTEGER,
    fits_48          INTEGER,
    downloads        INTEGER,
    seen_at          TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (base_catalog_id, child_repo)
);

-- --- comfy_template_models: what each ComfyUI template installs -------------
-- From `properties.models[]` of each template JSON: exact file name, URL and
-- ComfyUI directory. `repo_id` is the HF repo the URL points into; it is how
-- rung 1 of the mode classifier attaches a template to a repo.
CREATE TABLE IF NOT EXISTS comfy_template_models (
    template       TEXT NOT NULL,
    model_file     TEXT NOT NULL,
    url            TEXT,
    directory      TEXT,
    repo_id        TEXT,
    template_date  TEXT,
    commit_sha     TEXT,
    fetched_at     TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (template, model_file)
);
CREATE INDEX IF NOT EXISTS idx_comfy_tmpl_models_repo ON comfy_template_models(repo_id);

-- --- model_feed_runs: the per-source cost/health line ------------------------
CREATE TABLE IF NOT EXISTS model_feed_runs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    run_at     TEXT NOT NULL DEFAULT (datetime('now')),
    source     TEXT NOT NULL,
    requests   INTEGER NOT NULL DEFAULT 0,
    errors     INTEGER NOT NULL DEFAULT 0,
    ms         INTEGER NOT NULL DEFAULT 0,
    items      INTEGER NOT NULL DEFAULT 0,
    note       TEXT
);
CREATE INDEX IF NOT EXISTS idx_model_feed_runs_at ON model_feed_runs(run_at);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP INDEX IF EXISTS idx_model_feed_runs_at;
--   DROP TABLE IF EXISTS model_feed_runs;
--   DROP INDEX IF EXISTS idx_comfy_tmpl_models_repo;
--   DROP TABLE IF EXISTS comfy_template_models;
--   DROP TABLE IF EXISTS model_quant_children;
--   DROP TABLE IF EXISTS model_feed_snapshots;
--   DROP TABLE IF EXISTS model_family_events;
--   DROP TABLE IF EXISTS model_feed_state;
