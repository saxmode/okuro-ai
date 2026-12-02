-- <!-- AGENT_HEADER
-- role: code
-- purpose: 200_library_consensus_runs — one row per consensus / contradiction
--   pass over the ingested library (okuro.library.consensus): the topic, the
--   files consulted, the parsed LLM result (positions, agreements,
--   contradictions, open questions) and the report artifact rendered from it.
-- index: content
-- AGENT_HEADER_END -->
--
-- files_json  — [{file_id, title, kind, artifact_id, best_similarity, locators}]
-- result_json — {positions, agreements, contradictions, open, dropped_citations}
-- status      — ok: parsed, every citation names a gathered source
--               partial: parsed, some citations named an unknown source and
--                        were dropped
--               failed: no source matched, the LLM call failed, or its JSON
--                       could not be read
-- kg_written  — triples written to the knowledge graph (0 unless write_kg)

CREATE TABLE IF NOT EXISTS library_consensus_runs (
    id           TEXT PRIMARY KEY,                       -- uuid4
    project      TEXT,                                   -- project slug (nullable = all files)
    topic        TEXT NOT NULL,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    files_json   TEXT NOT NULL DEFAULT '[]',
    result_json  TEXT NOT NULL DEFAULT '{}',
    artifact_id  TEXT,                                   -- report artifact
    llm_calls    INTEGER NOT NULL DEFAULT 0,
    status       TEXT NOT NULL DEFAULT 'ok'
        CHECK (status IN ('ok','partial','failed')),
    error        TEXT,
    kg_written   INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_library_consensus_runs_project
    ON library_consensus_runs (project, created_at);
