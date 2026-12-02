-- <!-- AGENT_HEADER
-- role: code
-- purpose: 262_made_playlists — the owner's playlists of clips in PRODUCE · Made:
--   a named, ordered list of video results that plays full screen and loops.
--   Two tables: the list, and its items by position (a clip may repeat, so the
--   key is the position, not the asset). No FK to assets — a result deleted
--   from Made simply drops out of the list when it is read
--   (media/made_playlists). An isolated store (okuro.extensions.isolation) runs
--   this file too, so an isolated scope has playlists of its own and never
--   sees okuro's.
-- index: content
-- AGENT_HEADER_END -->
--
-- Every statement is IF NOT EXISTS: an isolation's store re-runs this file on
-- every open.

CREATE TABLE IF NOT EXISTS made_playlists (
    id         TEXT PRIMARY KEY,                        -- uuid4
    name       TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS made_playlist_items (
    playlist_id TEXT NOT NULL,                          -- made_playlists.id
    pos         INTEGER NOT NULL,                       -- 0-based play order
    asset_id    TEXT NOT NULL,                          -- assets.id (a video)
    PRIMARY KEY (playlist_id, pos)
);

CREATE INDEX IF NOT EXISTS idx_made_playlist_items_asset ON made_playlist_items(asset_id);
