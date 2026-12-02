-- <!-- AGENT_HEADER
-- role: code
-- purpose: 269_studio_identity_checks — Character I: THE SAME-PERSON CHECK.
--   One row per (result picture or clip bytes, the kept person's view bytes,
--   judge version): the judge's answer per result picture (a clip: per frame)
--   as probabilities {yes, no, unsure} and short reasons. The verdict is the
--   policy applied on read (media/studio_identity.decide), so a policy change
--   never needs the model again. Async like studio_readings: waiting /
--   checking while the GPU is busy. An isolated store (okuro.extensions.
--   isolation TABLES + _MIGRATIONS) runs this file too, so a check made inside
--   an isolation stays in its own store.
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. Placeholder: next free at merge; renumber if another lands first
-- (the runner refuses a gap or a shared number — db/sqlite.py _check_gap).
--
-- RE-RUNNABLE. extensions/isolation.store() executes this file on every
-- process open of an isolation's store, so every statement is IF NOT EXISTS
-- (no ALTER, no data rewrite).
--
-- studio_identity_checks  read/written only by media/studio_identity.py
--                         (through isolation.scoped_db)

CREATE TABLE IF NOT EXISTS studio_identity_checks (
    id            TEXT PRIMARY KEY,                          -- uuid4
    key           TEXT NOT NULL UNIQUE,                      -- sha256(result sha, view shas, judge version)
    cast_id       TEXT,                                      -- the studio_cast entry asked about
    result_asset  TEXT NOT NULL,                             -- the result's store id (picture or clip)
    views         TEXT NOT NULL DEFAULT '[]',                -- JSON [store id] the kept views compared
    judge         TEXT NOT NULL,                             -- "vlm:<bundle>" — the judge that answered
    judge_version TEXT NOT NULL,                             -- derived from prompt, grammar, sizes, judge
    state         TEXT NOT NULL,                             -- waiting | checking | done | failed | refused
    frames        TEXT,                                      -- JSON [{at, p: {yes, no, unsure}, word, reasons}]
    says          TEXT,                                      -- what an open check is doing, plain words
    error         TEXT,                                      -- why a check failed or was refused
    ms            INTEGER,                                   -- how long the judge took
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_studio_identity_checks_result
    ON studio_identity_checks(result_asset, cast_id);

-- ROLLBACK (statements, not a file — this repo has no rollback files):
--   DROP INDEX IF EXISTS idx_studio_identity_checks_result;
--   DROP TABLE IF EXISTS studio_identity_checks;
--   DELETE FROM _migrations WHERE name = '269_studio_identity_checks.sql';
