-- <!-- AGENT_HEADER
-- role: code
-- purpose: 264_flow_artifact_sync — the SYNC POINT of each okuro-flow <->
--   linked-artifact pair (flow_designer/sync.py): what the flow and the report
--   looked like when they last agreed, so either side moving past it can be
--   told ("Flow changed — update the report?"). Also widens the flow change
--   feed so an artifact change reaches open canvases on the same live channel.
-- index: content
-- AGENT_HEADER_END -->
--
-- A pair is (flow_id, artifact_id) where artifact_id is the id the flow links
-- (graph.artifacts). The snapshots are the semantic content only — node
-- titles/subs/tags/anchors and edges; section headings and section text
-- hashes — so moving a node or re-measuring one is not a change.

CREATE TABLE IF NOT EXISTS flow_artifact_sync (
    flow_id           TEXT NOT NULL,                     -- flow_designer.id
    artifact_id       TEXT NOT NULL,                     -- artifacts.id as linked
    flow_rev          INTEGER NOT NULL DEFAULT 0,        -- flow_designer.rev at the sync point
    flow_fp           TEXT NOT NULL,                     -- sha256 of the flow snapshot
    flow_snapshot     TEXT NOT NULL DEFAULT '{}',        -- {nodes: {id: {...}}, edges: [...]}
    artifact_version  TEXT NOT NULL,                     -- id of the newest version read
    artifact_hash     TEXT NOT NULL,                     -- sha256 of that version's body
    artifact_snapshot TEXT NOT NULL DEFAULT '{}',        -- {slug: {text, level, hash}}
    synced_at         TEXT NOT NULL DEFAULT (datetime('now')),
    synced_by         TEXT NOT NULL DEFAULT '',          -- "link" | "reconcile" | "mark" | "first-seen"
    PRIMARY KEY (flow_id, artifact_id)
);

-- The change feed gains `artifact`: a linked artifact was superseded or
-- changed. SQLite cannot widen a CHECK in place, so the table is rebuilt with
-- every row (seq kept — the AUTOINCREMENT counter follows the copied max).
CREATE TABLE IF NOT EXISTS flow_designer_events_264 (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    flow_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('saved', 'deleted', 'artifact')),
    origin TEXT NOT NULL DEFAULT '',
    ts TEXT NOT NULL DEFAULT (datetime('now'))
);
INSERT INTO flow_designer_events_264 (seq, flow_id, kind, origin, ts)
    SELECT seq, flow_id, kind, origin, ts FROM flow_designer_events;
DROP TABLE flow_designer_events;
ALTER TABLE flow_designer_events_264 RENAME TO flow_designer_events;
CREATE INDEX IF NOT EXISTS idx_flow_designer_events_seq ON flow_designer_events(seq);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP TABLE IF EXISTS flow_artifact_sync;
--   (the widened CHECK is a superset; nothing to undo)
