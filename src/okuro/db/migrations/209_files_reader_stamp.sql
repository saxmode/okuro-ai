-- <!-- AGENT_HEADER
-- role: code
-- purpose: 209_files_reader_stamp — a file row records WHICH reader read it,
--   so a failed read can be retried once that reader changes (okuro.files).
--   files.reader_stamp = okuro.files.extract.reader_stamp() at read time (code
--   of the read path + its libraries + its environment), written on EVERY
--   read, failed ones included. files.pending_supersedes = the file an
--   unreadable new version was meant to replace; a re-read that succeeds
--   links it into that lineage instead of leaving a second current file.
--   corpus_attachments.failed_file_id = the file a failed link failed ON
--   (its file_id can be the old readable version), so the link can follow it.
-- index: content
-- AGENT_HEADER_END -->
--
-- Additive, nullable: an existing row reads "read by an unknown reader", which
-- is stale by definition — its failure is retried once, under the re-read cap.
-- extractor / extractor_version are untouched (the reader's own label, shown
-- in the Files UI).

ALTER TABLE files ADD COLUMN reader_stamp TEXT;
ALTER TABLE files ADD COLUMN pending_supersedes TEXT;
ALTER TABLE corpus_attachments ADD COLUMN failed_file_id TEXT;

CREATE INDEX IF NOT EXISTS idx_files_unread ON files(status) WHERE status IN ('failed', 'empty');

-- BACKFILL (tests/files/test_reader_stamp.py re-runs everything below this
-- line against simulated pre-209 rows — keep it idempotent).
--
-- Unread new versions (kept_current): the link points at the OLD readable
-- file and names the unread one in its error, in the exact format
-- okuro.corpus.attachments writes: "<why> (unread version: <36-char id>)".
-- Recover both directions — the link's failed file, and the unread file's
-- intended predecessor — so a later re-read joins that lineage instead of
-- becoming a second current file.
UPDATE corpus_attachments
   SET failed_file_id = substr(error, instr(error, '(unread version: ') + 17, 36)
 WHERE status = 'failed' AND failed_file_id IS NULL
   AND instr(COALESCE(error, ''), '(unread version: ') > 0;

UPDATE files
   SET pending_supersedes = (
       SELECT ca.file_id FROM corpus_attachments ca
        WHERE ca.failed_file_id = files.id AND ca.file_id IS NOT NULL AND ca.file_id != files.id
        LIMIT 1)
 WHERE pending_supersedes IS NULL AND status != 'ok' AND supersedes_id IS NULL
   AND EXISTS (SELECT 1 FROM corpus_attachments ca
                WHERE ca.failed_file_id = files.id AND ca.file_id IS NOT NULL
                  AND ca.file_id != files.id);

-- Backfill failed_file_id ONLY where the failed file is provably the linked
-- one. A failed link's file_id can be the OLD readable version (download
-- failed, unread new version, ingest raised), so file_id alone is never
-- trusted:
--   (a) the linked file is itself failed → it is the one that failed;
--   (b) the error is the file row's own "evidence artifact refused: …"
--       (written only by okuro.files.store.ingest_bytes, copied onto the link
--       from that row) → the linked file is the one that failed, even if it
--       was re-read by hand since.
UPDATE corpus_attachments SET failed_file_id = file_id
 WHERE status = 'failed' AND file_id IS NOT NULL AND failed_file_id IS NULL
   AND (EXISTS (SELECT 1 FROM files f WHERE f.id = corpus_attachments.file_id
                AND f.status = 'failed')
        OR error LIKE 'evidence artifact refused:%');

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP INDEX idx_files_unread;
--   ALTER TABLE corpus_attachments DROP COLUMN failed_file_id;
--   ALTER TABLE files DROP COLUMN pending_supersedes;
--   ALTER TABLE files DROP COLUMN reader_stamp;
