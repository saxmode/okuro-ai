-- <!-- AGENT_HEADER
-- role: code
-- purpose: 256_person_memory_prefs — the owner's per-person choices for the
--   "Mentioned in okuro memory" list (PEOPLE-NG U-P2a, r1 FINAL §4 steps 2,
--   3 and 7): projects allowed beyond the person's engagements, projects
--   denied (the denylist wins), and rows dismissed as "not about <name>".
--   Person-keyed, so it is erased with the person and repointed on merge
--   (persons._ERASE_DELETE / _MERGE_REPOINTED). Not the suppression list:
--   that one survives erasure and records an objection (phase 2).
--   NUMBER: a placeholder from the B1 branch; the lead assigns the final
--   number at landing (order: B2 person_activity, then this file, then the
--   person_sources writer/re-grade file).
-- index: person_memory_prefs
-- AGENT_HEADER_END -->
CREATE TABLE IF NOT EXISTS person_memory_prefs (
    id         TEXT PRIMARY KEY,                  -- mpf_<hex12>
    person_id  TEXT NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL CHECK (kind IN ('allow_project', 'deny_project', 'not_about')),
    ref        TEXT NOT NULL,                     -- a project slug, or mem:/art:/note:<id>
    writer     TEXT NOT NULL,                     -- the owner-session writer
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (person_id, kind, ref)
);

CREATE INDEX IF NOT EXISTS idx_person_memory_prefs_person ON person_memory_prefs(person_id);
