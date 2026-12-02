-- <!-- AGENT_HEADER
-- role: code
-- purpose: 241_prompt_research_rounds — research is KEPT, never overwritten
--   (owner 2026-11-03, binding): what okuro found out about a term is a
--   ROUND; "research again for more detail" adds a round (new queries, more
--   sources, a richer merged description), it never replaces one. The writer
--   gets the latest round's description; meta.run.prompt records which
--   round it used. Rounds are rows, not a JSON column: a round is written
--   once by an INSERT and a trigger refuses any UPDATE, so no code path can
--   overwrite one (a JSON column needs read-modify-write — the overwrite this
--   replaces). An isolation keeps its own (extensions/isolation TABLES).
--   prompt_research (239, one row per key, INSERT OR REPLACE) is copied in as
--   round 1 of each key and kept as it was; nothing writes it any more.
--   prompt_research_terms: the term finder's answer per words (free-text
--   Make words have no slots) — the first answer kept.
--   NUMBER: renamed 240 -> 241 at the merge of main (240 went to
--   240_prompt_lists_before_recreate.sql); the unmerged feat/owner-notices
--   also holds a 240 — whichever merges later renames its ONE file.
-- index: content
-- AGENT_HEADER_END -->
CREATE TABLE IF NOT EXISTS prompt_research_rounds (
    key             TEXT NOT NULL,
    round           INTEGER NOT NULL CHECK (round >= 1),
    phrase          TEXT NOT NULL,
    -- the description after this round (round 1: what the search said;
    -- later rounds: the earlier description merged with what they found);
    -- NULL = nothing usable about its look
    brief           TEXT,
    -- what THIS round's own search said, before the merge
    found           TEXT,
    queries         TEXT NOT NULL DEFAULT '[]',
    sources         TEXT NOT NULL DEFAULT '[]',
    search_provider TEXT,
    summarizer      TEXT,
    -- the list whose value made the phrase (a list run), else NULL
    list_id         TEXT,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (key, round)
);

CREATE INDEX IF NOT EXISTS prompt_research_rounds_list ON prompt_research_rounds (list_id);

INSERT OR IGNORE INTO prompt_research_rounds
    (key, round, phrase, brief, found, queries, sources, search_provider, summarizer, created_at)
SELECT key, 1, phrase, brief, brief, json_array(phrase), sources, search_provider, summarizer,
       created_at
  FROM prompt_research;

CREATE TRIGGER IF NOT EXISTS prompt_research_rounds_kept
BEFORE UPDATE ON prompt_research_rounds
BEGIN
    SELECT RAISE(ABORT, 'a research round is kept as it was: add a round, never change one');
END;

CREATE TABLE IF NOT EXISTS prompt_research_terms (
    key        TEXT PRIMARY KEY,
    words      TEXT NOT NULL,
    terms      TEXT NOT NULL DEFAULT '[]',
    finder     TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
