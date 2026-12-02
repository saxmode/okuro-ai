-- <!-- AGENT_HEADER
-- role: code
-- purpose: 185_artifact_images — the images an artifact shows. Bytes live in
--   the content-addressed blob store (okuro.db.blobs: blobs.dir, default
--   $OKURO_HOME/blobs), never in this database and never in a repo. A row
--   carries WHERE the image was taken (source — required) so it can be
--   re-captured, plus what the capture looked like (capture_json).
-- index: content
-- AGENT_HEADER_END -->
--
-- Written by okuro.sense.artifact_images only. An image has its OWN id and is
-- linked from artifact bodies as /api/artifact-images/<id>: a superseded
-- report's successor keeps the same links, so the image outlives any single
-- artifact version. artifact_id is the artifact that first stored it (no FK —
-- artifacts are evicted while their successors still link the image).
-- Retention (artifact_images.prune) drops a row once no artifact a user reads
-- links it and every artifact that does is older than the retention window.

CREATE TABLE IF NOT EXISTS artifact_images (
    id           TEXT PRIMARY KEY,
    artifact_id  TEXT,
    sha256       TEXT NOT NULL,
    mime         TEXT NOT NULL,
    bytes        INTEGER NOT NULL,
    width        INTEGER,
    height       INTEGER,
    caption      TEXT,
    source       TEXT NOT NULL,
    capture_json TEXT NOT NULL DEFAULT '{}',
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_artifact_images_artifact ON artifact_images(artifact_id);
CREATE INDEX IF NOT EXISTS idx_artifact_images_created ON artifact_images(created_at);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP TABLE IF EXISTS artifact_images;
