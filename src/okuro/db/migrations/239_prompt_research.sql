-- <!-- AGENT_HEADER
-- role: code
-- purpose: 239_prompt_research — what okuro found out about a phrase before
--   a list run wrote its prompts (owner 2026-11-03: "a batch run figures out
--   what a scandinavian, peruvian, south american hairpiece actually would
--   be"). One row per phrase (normalized key), reused by every later run;
--   an isolation keeps its own in its store (extensions/isolation TABLES).
--   ``brief`` NULL = the search said nothing usable (not searched again).
-- index: content
-- AGENT_HEADER_END -->
CREATE TABLE IF NOT EXISTS prompt_research (
    key             TEXT PRIMARY KEY,
    phrase          TEXT NOT NULL,
    brief           TEXT,
    sources         TEXT NOT NULL DEFAULT '[]',
    search_provider TEXT,
    summarizer      TEXT,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
