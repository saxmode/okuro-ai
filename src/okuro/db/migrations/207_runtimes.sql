-- <!-- AGENT_HEADER
-- role: code
-- purpose: 207_runtimes — runtimes as DATA (Onboarding v2 P2, owner decision
--   D4b = A): a model service the onboarding agent packaged is registered as a
--   runtime row, next to the owner's config (conventions.gpu.runtimes). The
--   runtime manager honours a row ONLY with the owner's own answer to a
--   register-runtime question for exactly that spec (its sha256).
-- index: content
-- AGENT_HEADER_END -->
--
-- Written by okuro.inference.runtime_data only.
--
--   runtimes.spec          the gpu.runtimes entry as JSON, after the data rules
--                          (door.host 127.0.0.1, loopback upstream)
--   runtimes.spec_sha256   sha256 of the canonical spec JSON — what the owner's
--                          answer binds to
--   runtimes.status        proposed (no answer yet: ignored) | registered
--   runtimes.decision_ref  gate:<task_id>/<gate_id> — the owner's answer
--   runtimes.decision      the decision record it carried when registered
--   runtime_events         one row per propose / register

CREATE TABLE IF NOT EXISTS runtimes (
    name           TEXT PRIMARY KEY,
    spec           TEXT NOT NULL,
    spec_sha256    TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'proposed'
                   CHECK (status IN ('proposed', 'registered')),
    decision_ref   TEXT,
    decision       TEXT,
    created_by     TEXT,
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    registered_at  TEXT
);

CREATE TABLE IF NOT EXISTS runtime_events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL,
    kind          TEXT NOT NULL,
    spec_sha256   TEXT,
    decision_ref  TEXT,
    actor         TEXT,
    detail        TEXT NOT NULL DEFAULT '{}',
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_runtime_events_name ON runtime_events(name, created_at);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP INDEX idx_runtime_events_name;
--   DROP TABLE runtime_events;
--   DROP TABLE runtimes;
