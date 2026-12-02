-- <!-- AGENT_HEADER
-- role: code
-- purpose: 171 — one logical tool gets one name, derived in the database so no
--   ingester can forget to apply it.
-- index: content
-- AGENT_HEADER_END -->
-- Migration 171 — agent_events.tool_norm
--
-- THE DEFECT, MEASURED ON THE LIVE STORE 2026-09-30. `bootstrap` is stored
-- under SEVEN names: mcp__okuro__bootstrap (5799), mcp__tm-launcher__bootstrap
-- (263), bare `bootstrap` from codex (140), mcp__okuro-sense__bootstrap (16),
-- mcp__tm_launcher__bootstrap (11), okuro:bootstrap (1), okuro_bootstrap (1).
-- Across the store, 646 distinct tool_name values describe 480 distinct tools.
-- Every tool-shaped aggregation in okuro/trace/stats.py grouped on the raw
-- name, so it reported the largest spelling as the whole truth.
--
-- WHY A GENERATED COLUMN AND NOT A WRITTEN ONE. The obvious shape is a plain
-- column filled at ingest plus a backfill. Both halves of that are worse, and
-- both were measured against a 10.4 GB copy of the real store:
--
--   * THE BACKFILL FIRES THE FTS TRIGGER ON EVERY ROW. agent_events_fts_au is
--     AFTER UPDATE with no column list, so `UPDATE agent_events SET ... WHERE
--     tool_name IS NOT NULL` deletes and re-inserts the FTS entry for all
--     489,936 rows. Measured: 44.6 s of held writer lock. migrate() does not
--     go through SQLiteDB.write(), so the write budget in okuro/db/
--     write_budget.py cannot pace it — 44.6 s at ~100% duty is the exact
--     shape that put a supervised daemon task into a `database is locked`
--     restart loop (longest legitimate hold ever measured: 2.07 s).
--     This migration is 3.9-12.1 s across three runs on the same 10.4 GB copy
--     (the spread is page-cache state; every run is dominated by the index
--     build) and updates ZERO rows, so the FTS index is never touched.
--
--     AND IT DOES NOT STARVE A CONCURRENT WRITER — measured, not assumed,
--     because "shorter than the bad one" is not a safety argument. A
--     contending writer doing one small BEGIN IMMEDIATE / INSERT / COMMIT per
--     second (the shape of a supervised daemon task) ran across this
--     migration on the 10.4 GB copy: 7 commits, ZERO `database is locked`,
--     longest single wait 1.35 s against the 30 s busy_timeout that
--     db/sqlite.py sets. Reproduce by running the script in the commit
--     message of this change against a COPY.
--
--   * FOUR WRITE SITES CAN BE THREE. claude_code.py, codex.py, gemini.py and
--     antigravity.py each build the row independently; live.py reads tool
--     names too. A derived column cannot be forgotten by a fifth ingester,
--     and SQLite refuses to let anything write it (`cannot UPDATE generated
--     column`), which is stronger than a convention.
--
-- WHAT THE RULE IS. It strips the MCP server envelope, recognising each of the
-- three shapes in the corpus by a literal prefix. The prefix tests are
-- `substr(tool_name,1,5) = 'mcp__'`, NOT `LIKE 'mcp\_\_%'`, and that is a
-- correctness requirement rather than a style choice: SQLite's LIKE folds
-- ASCII case (`'MCP__Srv__Tool' LIKE 'mcp\_\_%'` is 1) and
-- `PRAGMA case_sensitive_like` is per-CONNECTION, so with LIKE the value this
-- expression computes would depend on a connection setting — and for an
-- INDEXED generated column that means the index can hold values the expression
-- no longer produces. A plain comparison cannot drift.
--
-- It does NOT strip a bare
-- <word>_ prefix: mcp__playwright-ea__playwright_evaluate carries 637 events
-- in which `playwright_evaluate` IS the tool name, and such a rule would also
-- fold bootstrap_project into bootstrap. The full reasoning, the two residue
-- spellings it knowingly leaves alone, and the three generic verbs it merges
-- across unrelated servers (authenticate, view_image, cortex_search — 132
-- events between them) are documented in src/okuro/trace/toolnames.py.
--
-- THE EXPRESSION BELOW IS okuro.trace.toolnames.SQL_EXPR, VERBATIM.
-- tests/trace/test_toolnames.py asserts this file still contains that string
-- and that the SQL and the Python normalise() agree on every known spelling.
-- Edit toolnames.py, not this file.
--
-- ROLLBACK (SQLite >= 3.35, this install runs 3.45.1):
--     DROP INDEX IF EXISTS idx_agent_events_tool_norm;
--     ALTER TABLE agent_events DROP COLUMN tool_norm;
--   Nothing else has to be undone: no row was rewritten, so there is no data
--   to restore. Both statements are safe to run against a live store.
--
-- Idempotent via the _migrations ledger. No machine paths.

ALTER TABLE agent_events ADD COLUMN tool_norm TEXT
    GENERATED ALWAYS AS (
CASE
    WHEN tool_name IS NULL OR tool_name = '' THEN NULL

    -- mcp__<server>__<tool>  (claude-code, codex)
    WHEN substr(tool_name, 1, 5) = 'mcp__'
         AND instr(substr(tool_name, 6), '__') > 0
         AND substr(substr(tool_name, 6), instr(substr(tool_name, 6), '__') + 2) <> ''
        THEN substr(substr(tool_name, 6), instr(substr(tool_name, 6), '__') + 2)

    -- mcp_<server>_<tool>  (gemini). The second underscore is required, which
    -- is what keeps okuro's own mcp_health and mcp_catalog out of this arm.
    WHEN substr(tool_name, 1, 4) = 'mcp_'
         AND substr(tool_name, 1, 5) <> 'mcp__'
         AND instr(substr(tool_name, 5), '_') > 0
         AND substr(substr(tool_name, 5), instr(substr(tool_name, 5), '_') + 1) <> ''
        THEN substr(substr(tool_name, 5), instr(substr(tool_name, 5), '_') + 1)

    -- <server>:<tool>
    WHEN substr(tool_name, 1, 4) <> 'mcp_'
         AND instr(tool_name, ':') > 0
         AND substr(tool_name, instr(tool_name, ':') + 1) <> ''
        THEN substr(tool_name, instr(tool_name, ':') + 1)

    ELSE tool_name
END
    ) VIRTUAL;

-- Partial, matching idx_agent_events_tool: 1,044,030 of 1,533,966 rows have no
-- tool name and belong in no tool index. It is what makes GROUP BY tool_norm a
-- 0.03 s index scan instead of a full-table expression evaluation.
CREATE INDEX IF NOT EXISTS idx_agent_events_tool_norm
    ON agent_events(tool_norm) WHERE tool_norm IS NOT NULL;
