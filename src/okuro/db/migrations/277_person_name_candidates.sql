-- <!-- AGENT_HEADER
-- role: code
-- purpose: 277_person_name_candidates — new person names okuro saw in its
--   own memory (owner decisions 87d531b2, f40bc130, 5064ac04; plan 42004a51,
--   critique 23f1947c): a name + when and how often it was seen + memory ids,
--   forgotten 30 days after it was first kept. Never a quote, never text.
-- index: content
-- AGENT_HEADER_END -->
--
-- NUMBER. 277 = the next free number on main at merge time (2026-11-23; built as
-- 275, renumbered when main took 275 trace_archive_first and 276 lesson_review_picks).
-- Nothing refers to the number.
--
-- Additive only: three new tables and one state row.
--
-- person_name_candidates — one row per name okuro may propose.
--   id            nc_<12 hex>
--   name_key      HMAC-SHA256 of the normalised name (peer.name_candidates:
--                 key = keyring secret `okuro-people-name-key`, created on first
--                 use, never stored here). UNIQUE: one row per name.
--   display_name  the name as a memory wrote it (shown to the owner only)
--   evidence      JSON [{"m": memory id, "s": session key, "at": memory
--                 created_at}], at most 20, newest kept. IDS ONLY: no project,
--                 no topic, no text — the owner's dialog reads project and date
--                 live, and only for a project he still lets okuro read.
--   first_seen / last_seen   created_at of the first / last memory that named it
--   qualified_at  the first time it met ">= 2 memories in >= 2 sessions"
--   digested_at   when a weekly digest counted it (the digest's N counts only
--                 names new since the last digest — owner decision D3)
--   expires_at    created_at + 30 days. NEVER moved by a later sighting.
--   NO person_id, no foreign key: a candidate is a name that is NOT a person
--   yet. person_add of the name deletes it; person_erase deletes it and blocks
--   the name (persons._ERASE_BY_NAME, pinned by tests/peer/test_person_erase.py).
--
-- person_name_scan_rules — what the owner decided, by key.
--   kind  block_name   key = HMAC of a full normalised name
--         block_token  key = HMAC of one name token (an erased person's first
--                      name / surname alone is not proposed either)
--         read_project key = a project slug the owner ticked (the ALLOWLIST:
--                      default deny — an unticked project and a memory with no
--                      project are never read)
--   reason  not_person · never_ask · erased (block_*) · owner (read_project)
--   A fingerprint is a pseudonym, not an erasure (critique m9): the scan
--   derives the same HMAC every night, which is what keeps a blocked name out.
--
-- person_name_scan_state — the one row of the nightly scan.
--   watermark_at / watermark_ids   the (created_at, id) the scan has read up
--                 to; ids already read in the watermark's second (created_at
--                 has one-second resolution, ids are uuid4 — critique m4).
--                 Set to the migration time: NO BACKFILL (owner decision D5),
--                 only memories written from the launch on are read.
--   stuck_id / stuck_runs          a memory whose local call failed on that
--                 many runs in a row; after 3 it is passed (counted), so one
--                 bad memory cannot stall every night.
--   projects_confirmed_at          when the owner ticked the project list; the
--                 scan reads nothing before it.
--   last_run_at / last_outcome / last_counts   COUNTS AND CODES ONLY.
--
-- Rollback: DROP TABLE person_name_candidates; DROP TABLE person_name_scan_rules;
--           DROP TABLE person_name_scan_state;

CREATE TABLE IF NOT EXISTS person_name_candidates (
    id            TEXT PRIMARY KEY,
    name_key      TEXT NOT NULL UNIQUE,
    display_name  TEXT NOT NULL,
    evidence      TEXT NOT NULL DEFAULT '[]',
    first_seen    TEXT NOT NULL,
    last_seen     TEXT NOT NULL,
    qualified_at  TEXT,
    digested_at   TEXT,
    expires_at    TEXT NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_person_name_candidates_expires
    ON person_name_candidates (expires_at);

CREATE TABLE IF NOT EXISTS person_name_scan_rules (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL CHECK (kind IN ('block_name', 'block_token', 'read_project')),
    key         TEXT NOT NULL,
    reason      TEXT NOT NULL CHECK (reason IN ('not_person', 'never_ask', 'erased', 'owner')),
    writer      TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (kind, key)
);

CREATE TABLE IF NOT EXISTS person_name_scan_state (
    id                     INTEGER PRIMARY KEY CHECK (id = 1),
    watermark_at           TEXT NOT NULL,
    watermark_ids          TEXT NOT NULL DEFAULT '[]',
    stuck_id               TEXT,
    stuck_runs             INTEGER NOT NULL DEFAULT 0,
    projects_confirmed_at  TEXT,
    last_run_at            TEXT,
    last_outcome           TEXT,
    last_counts            TEXT NOT NULL DEFAULT '{}'
);

INSERT OR IGNORE INTO person_name_scan_state (id, watermark_at) VALUES (1, datetime('now'));
