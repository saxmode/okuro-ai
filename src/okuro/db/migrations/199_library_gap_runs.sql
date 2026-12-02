-- <!-- AGENT_HEADER
-- role: code
-- purpose: 199_library_gap_runs — one row per gap-map run (okuro.library.gaps):
--   what a project asks about, checked against the ingested file library.
--   The distilled needs are cached here so a re-run without refresh costs no
--   LLM call; the latest row per project is what the web UI shows.
-- index: content
-- AGENT_HEADER_END -->
--
-- needs_json    — distilled knowledge needs: [{topic, question, why_it_matters}]
-- coverage_json — one row per need: class covered|thin|missing|unscored, best
--                 similarity, top evidence hits (file, title, locator, similarity)
-- summary_json  — counts per class, source counts, thresholds, sources hash
-- llm_calls     — LLM calls this run made (0 when the cached needs were reused)

CREATE TABLE IF NOT EXISTS library_gap_runs (
    id             TEXT PRIMARY KEY,                     -- uuid4
    project        TEXT NOT NULL,
    created_at     TEXT NOT NULL,                        -- ISO-8601 UTC, microseconds
    needs_json     TEXT NOT NULL DEFAULT '[]',
    coverage_json  TEXT NOT NULL DEFAULT '[]',
    summary_json   TEXT NOT NULL DEFAULT '{}',
    artifact_id    TEXT,                                 -- the report artifact
    llm_calls      INTEGER NOT NULL DEFAULT 0,
    status         TEXT NOT NULL CHECK (status IN ('ok', 'partial', 'failed')),
    error          TEXT
);

CREATE INDEX IF NOT EXISTS idx_library_gap_runs_project
    ON library_gap_runs(project, created_at DESC);
