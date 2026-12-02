-- <!-- AGENT_HEADER
-- role: code
-- purpose: 204_corpus_attachments — the link between a corpus item (a wiki
--   page, a folder) and the files-pipeline row its attachment became. One row
--   per (corpus, source-side attachment id); the version token drives
--   re-ingest-as-new-version, the status records what the last sync did.
-- index: content
-- AGENT_HEADER_END -->
--
-- corpus_attachments — written by okuro.corpus.attachments during a sync.
--   attachment_id  source-side identity: a Confluence attachment id, a path
--                  relative to a local folder. Survives a rename of the file.
--   item_key       the corpus item that carries it (page id / directory).
--   file_id        the CURRENT files row for these bytes. A new attachment
--                  version is ingested with supersedes=<old file_id>, so the
--                  old row stays in the lineage (diffable) and this column
--                  moves forward. NULL while nothing was ingested (deferred,
--                  unsupported, a download that failed before any row).
--   version        the source's version token for the bytes file_id holds.
--   status         ok | failed | deferred | unsupported | removed.
--                  removed = gone from the source; the file is NEVER deleted.
--   item_title / item_url  what a file row shows as its corpus origin.

CREATE TABLE IF NOT EXISTS corpus_attachments (
    corpus_id     TEXT NOT NULL,
    item_key      TEXT NOT NULL,
    attachment_id TEXT NOT NULL,
    file_id       TEXT REFERENCES files(id) ON DELETE CASCADE,
    version       TEXT,
    filename      TEXT NOT NULL,
    media_type    TEXT,
    url           TEXT,
    item_title    TEXT,
    item_url      TEXT,
    status        TEXT NOT NULL DEFAULT 'ok'
        CHECK (status IN ('ok', 'failed', 'deferred', 'unsupported', 'removed')),
    error         TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (corpus_id, attachment_id)
);

CREATE INDEX IF NOT EXISTS idx_corpus_attachments_item ON corpus_attachments(corpus_id, item_key);
CREATE INDEX IF NOT EXISTS idx_corpus_attachments_file ON corpus_attachments(file_id);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP TABLE corpus_attachments;
