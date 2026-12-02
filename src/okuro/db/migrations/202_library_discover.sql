-- <!-- AGENT_HEADER
-- role: code
-- purpose: 202_library_discover — library discover (okuro.library.discover):
--   search intents per project, the open-licence candidates found for them,
--   scheduled watches, and the provenance + licence record of every file
--   discover pulled into the library.
-- index: content
-- AGENT_HEADER_END -->
--
-- library_intents     — what to search for, per project. json = one Intent
--                       ({topic, keywords, must_terms, exclude_terms, vocab,
--                       kinds, recency_years, languages, origin, rationale,
--                       enabled, edited, llm}). source_hash = hash of the
--                       signals (gap needs + profile expertise + role domains)
--                       the intent was built from: a run rebuilds when the
--                       signals moved. edited = 1 once the owner patched it;
--                       an edited intent survives a rebuild.
-- library_candidates  — one row per (project, source, source_id). status:
--                       new | ingested | dismissed | failed. score_json holds
--                       the three component scores and the "why". briefed_at
--                       = when a watch put it in a briefing (never twice).
-- library_watches     — a scheduled discover run per project. mode suggest
--                       briefs only; auto also ingests the top candidates
--                       within max_items / max_mb.
-- file_sources        — where an ingested file came from and under which
--                       licence. One row per file; cascades with the file.

CREATE TABLE IF NOT EXISTS library_intents (
    id           TEXT PRIMARY KEY,
    project      TEXT NOT NULL,
    json         TEXT NOT NULL,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at   TEXT NOT NULL DEFAULT (datetime('now')),
    source_hash  TEXT NOT NULL DEFAULT '',
    edited       INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_library_intents_project ON library_intents(project);

CREATE TABLE IF NOT EXISTS library_candidates (
    id           TEXT PRIMARY KEY,
    project      TEXT NOT NULL,
    intent_id    TEXT,
    source       TEXT NOT NULL,
    source_id    TEXT NOT NULL,
    title        TEXT NOT NULL,
    authors      TEXT NOT NULL DEFAULT '[]',     -- JSON list
    year         INTEGER,
    url          TEXT,
    pdf_url      TEXT,
    licence      TEXT,
    doi          TEXT,
    isbn         TEXT,
    kind         TEXT,
    language     TEXT,
    byte_size    INTEGER,
    abstract     TEXT,
    subjects     TEXT NOT NULL DEFAULT '[]',     -- JSON list
    extra_json   TEXT NOT NULL DEFAULT '{}',     -- connector-specific (oai id, rating …)
    score        REAL NOT NULL DEFAULT 0,
    score_json   TEXT NOT NULL DEFAULT '{}',
    status       TEXT NOT NULL DEFAULT 'new'
                 CHECK (status IN ('new', 'ingested', 'dismissed', 'failed')),
    error        TEXT,
    file_id      TEXT,
    briefed_at   TEXT,
    seen_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at   TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (project, source, source_id)
);

CREATE INDEX IF NOT EXISTS idx_library_candidates_project
    ON library_candidates(project, status, score DESC);

CREATE TABLE IF NOT EXISTS library_watches (
    id                 TEXT PRIMARY KEY,
    project            TEXT NOT NULL,
    cron               TEXT NOT NULL DEFAULT '0 6 * * 1',
    mode               TEXT NOT NULL DEFAULT 'suggest' CHECK (mode IN ('suggest', 'auto')),
    sources_json       TEXT,                     -- JSON list; NULL = every enabled source
    max_items          INTEGER NOT NULL DEFAULT 5,
    max_mb             INTEGER NOT NULL DEFAULT 300,
    created_at         TEXT NOT NULL DEFAULT (datetime('now')),
    last_run_at        TEXT,
    last_summary_json  TEXT,
    enabled            INTEGER NOT NULL DEFAULT 1
);

CREATE INDEX IF NOT EXISTS idx_library_watches_project ON library_watches(project);

CREATE TABLE IF NOT EXISTS file_sources (
    file_id     TEXT PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
    source      TEXT NOT NULL,
    source_id   TEXT NOT NULL,
    url         TEXT,
    licence     TEXT,
    doi         TEXT,
    isbn        TEXT,
    authors     TEXT NOT NULL DEFAULT '[]',      -- JSON list
    year        INTEGER,
    fetched_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_file_sources_doi ON file_sources(doi);
CREATE INDEX IF NOT EXISTS idx_file_sources_isbn ON file_sources(isbn);
CREATE INDEX IF NOT EXISTS idx_file_sources_ref ON file_sources(source, source_id);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP TABLE file_sources; DROP TABLE library_watches;
--   DROP TABLE library_candidates; DROP TABLE library_intents;
