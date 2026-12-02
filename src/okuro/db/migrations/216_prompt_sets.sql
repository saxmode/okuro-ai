-- <!-- AGENT_HEADER
-- role: code
-- purpose: 216_prompt_sets — the stored model of Prompt Sets (okuro-produce,
--   plan 98062cf7 P1; owner decisions 119d44b4, a6f9ceed, ef96f7e6,
--   3abefaa2, 292962c9). A Prompt holds the user's words with sets in them;
--   each set points to a list and has a rule. The chips in the Make box and
--   the nodes of a canvas are two views of the SAME prompt_sets row. A run
--   freezes a Prompt at the owner's yes and keeps every row it wrote.
-- index: content
-- AGENT_HEADER_END -->
--
-- Additive. Written by okuro.media.prompt_sets (store.py for prompt_sets;
-- prompt_lists by the list library, prompt_set_runs / prompt_set_rows by the
-- run, later packages). No column names a Module, a model or a list.
--
-- prompt_lists     — one personal library of plain lists, used in every
--                    Module and project. A list stays a plain list: the
--                    weights and exclusions that use it live on the Prompt
--                    (owner Q5).
--   items          JSON [text …], in the user's order
--   origin         yours | ai | made
--   tags           JSON [project slug …]
--   ai_request     what the user asked an AI to list (origin ai)
--   ai_asked / ai_got   how many were asked for / came back ("asked 12, got 7");
--                    an AI list is never padded
--   ai_provider / ai_model   the route that wrote it
--   checked_at     when the user said "Looks right"; NULL = unchecked, and a
--                    run refuses an unchecked AI list
--   source_run_id  origin made: the run whose results became this list
--
-- prompt_sets      — the Prompt (one row = one stored Prompt).
--   segments       JSON [{"text": …} | {"set": <set id>} …] — the words, in order
--   sets           JSON [{id, name, list, rule, n, fixed, weights{item: w}} …]
--                    rule: every | random (n = 1 "one random", n > 1 "N random,
--                    each its own") | together ("N random together in one
--                    prompt") | fixed
--   exclusions     JSON [{set, item, with_set, with_item} …] — "never X with Y"
--   pick_seed      which random items are drawn (0 … 2^32-1); the same pick
--                    seed always gives the same picks. NOT the image seed.
--   module / quality   the Module (an id of `modules`) and its quality value
--   layout         JSON — VIEW STATE ONLY (where canvas nodes sit). Never read
--                    by the rules; changing it changes no prompt.
--
-- prompt_set_runs  — a Prompt frozen at the owner's yes.
--   prompt         JSON — the Prompt as it was (no layout)
--   lists          JSON {list id: {name, items}} — the list items it used
--   image_seed     ONE seed for every result of the run (owner Q2, a6f9ceed)
--   recipe_id / recipe_version   the pinned Recipe version
--   count          the number of prompts the owner agreed to
--   estimate_s / estimate_basis  the time shown (NULL = unknown, never invented)
--   proposal       the token of the proposal the owner said yes to
--
-- prompt_set_rows  — every prompt a run writes, in expand order.
--   set_values     JSON {set id: item | [item …]} (a "together" set holds a list)
--   words          the user's words for this row (before any translation)
--   make_job_id / asset_id   its Make job and its result in Made

CREATE TABLE IF NOT EXISTS prompt_lists (
    id             TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    items          TEXT NOT NULL DEFAULT '[]',
    origin         TEXT NOT NULL DEFAULT 'yours'
                   CHECK (origin IN ('yours', 'ai', 'made')),
    tags           TEXT NOT NULL DEFAULT '[]',
    ai_request     TEXT,
    ai_asked       INTEGER,
    ai_got         INTEGER,
    ai_provider    TEXT,
    ai_model       TEXT,
    checked_at     TEXT,
    source_run_id  TEXT REFERENCES prompt_set_runs(id) ON DELETE SET NULL,
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS prompt_sets (
    id             TEXT PRIMARY KEY,
    name           TEXT NOT NULL DEFAULT '',
    module         TEXT,
    quality        TEXT,
    pick_seed      INTEGER NOT NULL CHECK (pick_seed BETWEEN 0 AND 4294967295),
    segments       TEXT NOT NULL DEFAULT '[]',
    sets           TEXT NOT NULL DEFAULT '[]',
    exclusions     TEXT NOT NULL DEFAULT '[]',
    layout         TEXT NOT NULL DEFAULT '{}',
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS prompt_set_runs (
    id             TEXT PRIMARY KEY,
    prompt_set_id  TEXT REFERENCES prompt_sets(id) ON DELETE SET NULL,
    prompt         TEXT NOT NULL,
    lists          TEXT NOT NULL DEFAULT '{}',
    module         TEXT NOT NULL,
    quality        TEXT,
    recipe_id      TEXT,
    recipe_version INTEGER,
    image_seed     INTEGER,
    pick_seed      INTEGER NOT NULL,
    count          INTEGER NOT NULL DEFAULT 0,
    estimate_s     REAL,
    estimate_basis TEXT,
    proposal       TEXT,
    state          TEXT NOT NULL DEFAULT 'proposed'
                   CHECK (state IN ('proposed', 'running', 'paused', 'done',
                                    'cancelled', 'failed')),
    job_id         TEXT,
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    confirmed_at   TEXT,
    finished_at    TEXT,
    updated_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_prompt_set_runs_prompt ON prompt_set_runs(prompt_set_id);

CREATE TABLE IF NOT EXISTS prompt_set_rows (
    run_id         TEXT NOT NULL REFERENCES prompt_set_runs(id) ON DELETE CASCADE,
    idx            INTEGER NOT NULL,
    set_values     TEXT NOT NULL DEFAULT '{}',
    words          TEXT NOT NULL,
    state          TEXT NOT NULL DEFAULT 'pending'
                   CHECK (state IN ('pending', 'queued', 'running', 'done',
                                    'failed', 'skipped', 'cancelled')),
    make_job_id    TEXT,
    asset_id       TEXT,
    error          TEXT,
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at     TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (run_id, idx)
);

CREATE INDEX IF NOT EXISTS idx_prompt_set_rows_asset ON prompt_set_rows(asset_id);

-- ROLLBACK (statements, not a file — this repo has no rollback files):
--   DROP INDEX IF EXISTS idx_prompt_set_rows_asset;
--   DROP TABLE IF EXISTS prompt_set_rows;
--   DROP INDEX IF EXISTS idx_prompt_set_runs_prompt;
--   DROP TABLE IF EXISTS prompt_set_runs;
--   DROP TABLE IF EXISTS prompt_sets;
--   DROP TABLE IF EXISTS prompt_lists;
--   DELETE FROM _migrations WHERE name = '216_prompt_sets.sql';
