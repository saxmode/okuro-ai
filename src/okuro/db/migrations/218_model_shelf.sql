-- <!-- AGENT_HEADER
-- role: code
-- purpose: 218_model_shelf — the stored rules of the model shelf
--   (okuro-produce, plan 4697741f M1; owner decisions a53b0c2e, 53352c1a,
--   8e360ef3, d4d2e134). Kinds per Module as DATA, the owner's favourite
--   model per (Module, kind), the bench per engine id, and the memo of the
--   kind guesses. Seeds nothing: every table starts empty.
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. 218 is the next free number at the time of writing; another
-- unmerged branch may take it too. Whichever merges first keeps 218, the
-- other renumbers this ONE file on merge (db/sqlite.py: migrations are
-- contiguous). Nothing else refers to the number.
--
-- Written and read by okuro.ai_models.model_shelf (the kinds, favourites and
-- bench) and okuro.inference.recipe_translator (the kind memo). No column
-- names a Module, a model or a kind; no row is seeded.
--
-- module_kinds     — the kinds of one Module, in order (owner decision
--                    53352c1a: "a list per Module, stored as data, editable").
--   module         an id of `modules`
--   id             the kind's id, unique inside its Module (the guess answers
--                  with it); "unsure" is never an id
--   name / description   what the owner reads on the chip and the editor
--   position       the order
--   confirmed      1 = the owner confirmed the list with this row. Any change
--                  of the list clears it for every row (the lever-vocabulary
--                  rule); an unconfirmed list counts as "no kinds" for the
--                  guess — every make is then "kind: unsure"
--
-- kind_favourites  — the owner's favourite model for one kind of one Module
--                    (decision a53b0c2e: "chose it whenever that ... ability
--                    is chosen"). Set by the owner only; okuro never sets it.
--   engine         an engine id of the ability map (bundle, built-in or
--                  runtime engine)
--
-- engine_bench     — engines the owner benched: never one of okuro's picks,
--                    still pickable by hand, files untouched (decision
--                    a53b0c2e (3)). Keyed by ENGINE id, every engine kind.
--
-- kind_guesses     — what a kind guess answered, remembered like a
--                    translation (migration 214): the same words under the
--                    same instruction and route get the same kind back.
--   key            the memo key of the call that answered (the translator's
--                  key when the guess rode on its call, else the short
--                  guess call's own key)
--   kind           the kind id, or NULL = unsure (a missing or garbled line)
--   via            translator | bridge

CREATE TABLE IF NOT EXISTS module_kinds (
    module       TEXT NOT NULL,
    id           TEXT NOT NULL,
    name         TEXT NOT NULL,
    description  TEXT NOT NULL DEFAULT '',
    position     INTEGER NOT NULL DEFAULT 0,
    confirmed    INTEGER NOT NULL DEFAULT 0 CHECK (confirmed IN (0, 1)),
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at   TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (module, id)
);

CREATE TABLE IF NOT EXISTS kind_favourites (
    module       TEXT NOT NULL,
    kind         TEXT NOT NULL,
    engine       TEXT NOT NULL,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at   TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (module, kind)
);

CREATE TABLE IF NOT EXISTS engine_bench (
    engine       TEXT PRIMARY KEY,
    benched_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS kind_guesses (
    key          TEXT PRIMARY KEY,
    words        TEXT NOT NULL,
    kind         TEXT,
    via          TEXT NOT NULL CHECK (via IN ('translator', 'bridge')),
    provider     TEXT NOT NULL,
    model        TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP TABLE module_kinds; DROP TABLE kind_favourites;
--   DROP TABLE engine_bench; DROP TABLE kind_guesses;
