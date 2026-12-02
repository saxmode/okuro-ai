-- <!-- AGENT_HEADER
-- role: code
-- purpose: 253_studio_answers — okuro-studio v2 S3c (role compiler v1): the
--   "use as" answers a person gave, remembered per (aspect -> Maker kind), so
--   the second time the compile asks nothing (concept report §2: "remember
--   answers per (aspect -> maker kind) so the second time is silent").
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. Placeholder: next free at merge (the integration branch was at
-- 251); the integrator renumbers (the runner refuses a gap or a shared
-- number — db/sqlite.py _check_gap). The test finds the file by its name.
--
-- SCOPED: listed in extensions/isolation.TABLES + _MIGRATIONS — an
-- isolation's answers live in its own store.db, never in okuro.db. This file
-- runs again on every isolation store open, so it is idempotent (IF NOT
-- EXISTS only).
--
-- studio_answers
--   aspect      what was used: a reading's handle name, lower case
--               ("clothes", "person"), or the kind of a thing given whole
--               ("picture", "words", "clip", "sound")
--   maker_kind  the kind of result the Maker makes: image | video | audio |
--               text | 3d (recipes.store_kind of its output)
--   use_as      the role the person chose (media/use_as id)
--   count       how often; the compile uses an answer only when it is the
--               clear majority for (aspect, maker_kind)
--   updated_at  unix seconds of the last answer
CREATE TABLE IF NOT EXISTS studio_answers (
    aspect      TEXT NOT NULL,
    maker_kind  TEXT NOT NULL,
    use_as      TEXT NOT NULL,
    count       INTEGER NOT NULL DEFAULT 1,
    updated_at  REAL NOT NULL,
    PRIMARY KEY (aspect, maker_kind, use_as)
);

-- ROLLBACK (statements, not a file — this repo has no rollback files):
--   DROP TABLE studio_answers;
--   DELETE FROM _migrations WHERE name = '253_studio_answers.sql';
