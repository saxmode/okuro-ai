-- <!-- AGENT_HEADER
-- role: code
-- purpose: 198_file_versions — one document can be replaced by a new version
--   while the old one stays (original, units, vectors, artifact all kept).
--   files.supersedes_id points a version at the one it replaced;
--   files.lineage_id names the first version (= own id for a v1), so a whole
--   lineage is one indexed lookup. file_claims records which claims each
--   version's extraction produced, because kg_add is idempotent on
--   (subject, predicate, object) and a claim v2 repeats keeps citing v1's
--   artifact — without this table the diff would call it "removed".
-- index: content
-- AGENT_HEADER_END -->
--
-- "Current" = no row has supersedes_id pointing at it. The UNIQUE partial
-- index keeps every lineage a straight line: a version is replaced at most
-- once, even when two replacements race.

ALTER TABLE files ADD COLUMN supersedes_id TEXT REFERENCES files(id);
ALTER TABLE files ADD COLUMN lineage_id TEXT;

UPDATE files SET lineage_id = id WHERE lineage_id IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_files_supersedes
    ON files(supersedes_id) WHERE supersedes_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_files_lineage ON files(lineage_id);

CREATE TABLE IF NOT EXISTS file_claims (
    file_id   TEXT NOT NULL,
    subject   TEXT NOT NULL,
    predicate TEXT NOT NULL,
    object    TEXT NOT NULL,
    PRIMARY KEY (file_id, subject, predicate, object)
);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP TABLE file_claims; DROP INDEX idx_files_supersedes; DROP INDEX idx_files_lineage;
--   ALTER TABLE files DROP COLUMN lineage_id; ALTER TABLE files DROP COLUMN supersedes_id;
