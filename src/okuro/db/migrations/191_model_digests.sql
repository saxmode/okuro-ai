-- <!-- AGENT_HEADER
-- role: code
-- purpose: 191_model_digests — level 3 of the discovery page (redesign P2,
--   plan ba0b1151): per discovered model, what it does well, its limits and
--   what its model card says about use, built from the model card (README)
--   at scan time. Every AI line carries a verbatim quote the validator found
--   in the card (ai_models.digest); a card okuro could not summarise keeps
--   its own limitation / licence sections verbatim (kind 'card').
-- index: model_digests
-- AGENT_HEADER_END -->
--
-- Additive. Rebuilt when the card changes (card_sha). kind: ai | card | none
-- (fetched, nothing usable) | error (could not fetch — retried next run).

CREATE TABLE IF NOT EXISTS model_digests (
    catalog_id  TEXT PRIMARY KEY,
    card_url    TEXT,
    card_sha    TEXT,
    kind        TEXT NOT NULL CHECK (kind IN ('ai', 'card', 'none', 'error')),
    digest      TEXT NOT NULL DEFAULT '{}',   -- JSON, shape in ai_models.digest
    model       TEXT,                         -- provider/model that wrote an ai digest
    error       TEXT,
    built_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_model_digests_built ON model_digests(built_at);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP TABLE IF EXISTS model_digests;
