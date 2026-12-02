-- <!-- AGENT_HEADER
-- role: code
-- purpose: 230_model_descriptions — a description of every discovered model
--   in its source's own words (okuro.ai_models.describe; owner 2026-10-28:
--   "I need a description for the model"). One row per catalog id: the
--   describing paragraph of its model card / Civitai description, verbatim,
--   or NULL when the source gives none okuro can use.
-- index: model_descriptions
-- AGENT_HEADER_END -->
--
-- NUMBER. 230 is the next free number after main (229) at the time of writing;
-- another unmerged branch may take it too. Whichever merges second renames its
-- ONE file to the next number (db/sqlite.py refuses a gap). Nothing refers to
-- this number.
--
-- Additive. kind: card (a model card) | source (the source's own description,
-- e.g. Civitai) | NULL (nothing could be fetched; error says why). A NULL text
-- is asked again after describe.RETRY_DAYS.

CREATE TABLE IF NOT EXISTS model_descriptions (
    catalog_id  TEXT PRIMARY KEY,
    text        TEXT,
    kind        TEXT CHECK (kind IS NULL OR kind IN ('card', 'source')),
    error       TEXT,
    fetched_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP TABLE IF EXISTS model_descriptions;
