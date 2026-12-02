-- <!-- AGENT_HEADER
-- role: code
-- purpose: 177_model_unit_source — discovery v2 D2c. An installed unit whose
--   OWN source repo is knowable from disk (HF cache dir name, an HF local-dir
--   download ledger, a bundle's catalog_id, a GGUF repo_url, a model card's
--   base_model, config.json _name_or_path) is classified from that repo's
--   release metadata — not only when discovery happened to fetch the repo.
-- index: content
-- AGENT_HEADER_END -->
--
-- Additive. Nothing is populated here: the installed-modes pass
-- (ai_models.installed_modes, sixth pass of model-store-scan, and
-- `okuro models classify-installed`) writes both.
--
-- model_units.source_refs  JSON array of {catalog_id, provenance, confidence,
--                          evidence}: every repo the unit was derived to come
--                          from, best first. NULL = never derived.
--
-- model_release_meta       the release METADATA cache (never weights): the
--                          trimmed HF /api/models/<id> or Civitai
--                          /api/v1/models/<id> record the classifier reads
--                          (pipeline_tag, tags, cardData.base_model, Civitai
--                          type + baseModel). One row per fetch so "fetched,
--                          source said nothing" (ok = 0, re-asked after a
--                          day) differs from "never asked" (no row).

ALTER TABLE model_units ADD COLUMN source_refs TEXT;

CREATE TABLE IF NOT EXISTS model_release_meta (
    catalog_id  TEXT PRIMARY KEY,    -- huggingface:<org>/<name> | civitai:<id>
    source      TEXT NOT NULL,       -- huggingface | civitai
    ref         TEXT NOT NULL,       -- repo id | model id
    ok          INTEGER NOT NULL DEFAULT 1,
    meta        TEXT,                -- trimmed record JSON; NULL when ok = 0
    note        TEXT,
    fetched_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP TABLE IF EXISTS model_release_meta;
--   ALTER TABLE model_units DROP COLUMN source_refs;
