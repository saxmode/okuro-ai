-- <!-- AGENT_HEADER
-- role: code
-- purpose: 243_arena_votes — the blind arena's picks (owner 2026-11-04, paraphrased: judge
--   the models, in normal okuro and inside an isolation). One row per PAIR of Made
--   results the owner saw side by side, names hidden: which side was better
--   (left | right), a tie, or both bad, and the criteria he tapped as the
--   reason. A pair is voted once; a second vote on it replaces the first
--   (``pair`` is the two ids sorted). The model of each side is NOT kept here:
--   it is read from the result (make.model_of) when the ranking is built, so
--   a vote whose result is gone leaves the ranking with it. An isolation keeps
--   its own (extensions/isolation TABLES): its votes never reach okuro.db.
--   Idempotent: the isolation store runs this on every open.
-- index: content
-- AGENT_HEADER_END -->
CREATE TABLE IF NOT EXISTS arena_votes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    -- the two result ids, sorted, joined by '|': one vote per pair
    pair        TEXT NOT NULL UNIQUE,
    -- the Made kind both results are (picture, clip, voice, music, ...)
    kind        TEXT NOT NULL,
    left_id     TEXT NOT NULL,
    right_id    TEXT NOT NULL,
    outcome     TEXT NOT NULL CHECK (outcome IN ('left', 'right', 'tie', 'both_bad')),
    -- criterion ids (ai_models/judge_criteria.json) the owner tapped: what
    -- decided it (left / right), where they were even (tie), what was bad (both_bad)
    criteria    TEXT NOT NULL DEFAULT '[]',
    -- where the pair came from: compare | list | words
    source      TEXT,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
CREATE INDEX IF NOT EXISTS idx_arena_votes_kind ON arena_votes(kind);
