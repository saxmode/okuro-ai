-- <!-- AGENT_HEADER
-- role: code
-- purpose: 251_studio_previews — okuro-studio v2 S3ab: the translate
--   preview's TICKETS, kept on the server. POST /api/make/translate stores one
--   row and answers only its opaque id; POST /api/make takes the id back and
--   reuses the row's words and research only when the request is still the
--   one it previewed (media/translate_preview.accepted). A client never
--   carries derived state back (controller decision 2026-11-05).
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. Next free at merge after 250_recipe_use_as; renumber both if
-- another lands first (the runner refuses a gap or a shared number —
-- db/sqlite.py _check_gap). The test finds the file by its name after it.
--
-- SCOPED: listed in extensions/isolation.TABLES + _MIGRATIONS, so an
-- isolation's tickets live in its own store.db and a ticket is found only in
-- the scope that wrote it. This file is re-run on every isolation store open
-- (isolation.store), so it is idempotent: IF NOT EXISTS only.
--
-- studio_previews
--   id           opaque ticket id (uuid4 hex) — all the client ever holds
--   inputs       sha256 of everything that decides the words
--                (translate_preview.inputs_of: scope, Maker, model, Recipe
--                id + version + prompt-block sha, served mode, words,
--                settings/files, kind, research terms …), recomputed at Make
--   memo         the recipe_translations key the words sit under, or NULL
--   research     JSON [{term, round}] the writer read, or NULL (none)
--   words        the person's words
--   translation  the translator's own words (the memo row's), or NULL
--   sent         the words the model gets
--   created_at   unix seconds; a ticket older than translate_preview.TICKET_TTL_S
--                (30 min) is never used and is deleted lazily
CREATE TABLE IF NOT EXISTS studio_previews (
    id           TEXT PRIMARY KEY,
    inputs       TEXT NOT NULL,
    memo         TEXT,
    research     TEXT,
    words        TEXT NOT NULL,
    translation  TEXT,
    sent         TEXT,
    created_at   REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS studio_previews_created ON studio_previews (created_at);

-- ROLLBACK (statements, not a file — this repo has no rollback files):
--   DROP TABLE studio_previews;
--   DELETE FROM _migrations WHERE name = '251_studio_previews.sql';
