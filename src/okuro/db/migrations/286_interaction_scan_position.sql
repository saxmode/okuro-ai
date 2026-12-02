-- <!-- AGENT_HEADER
-- role: code
-- purpose: 286_interaction_scan_position — the detector scan ledger records HOW FAR it scanned a session, not THAT it did.
-- index: content
-- AGENT_HEADER_END -->
--
-- THE DEFECT (todo 64bb6c36). `interaction_scanned` (migration 113) said
-- "session S was scanned at detector version V" as a boolean. The hourly
-- interaction-scan task scans sessions that are still being written — a live
-- chat, a resumed transcript — and selected only sessions WITHOUT a row at the
-- current version, so every turn written after a session's first scan was
-- never scored. Reproduced before this migration: scan a one-turn session,
-- append a second turn, scan again — 0 sessions selected, turns_scanned 1.
--
-- Same class, same remedy as migration 135 (trace_extract_scanned) and
-- distill_facets.scanned_through_ord (137): record a POSITION.
-- `scanned_through_ord` is the highest agent_events.ord present in the session
-- when the scan STARTED; a session whose MAX(ord) has passed it is scanned
-- again (okuro.sense.interaction.detect.scan_sessions). A scan replaces the
-- session's markers, so a rescan reads the whole session — session-scope
-- detectors need all of it anyway.
--
-- Default -1, not 0: ord is 0-based, so 0 is a real position. Rows written
-- before this migration take -1 and are therefore stale — rescanned once, the
-- conservative direction (135's reasoning). The scan reads turns per batch so
-- that one-time catch-up of the whole corpus stays inside SQLite's variable
-- limit.

ALTER TABLE interaction_scanned
    ADD COLUMN scanned_through_ord INTEGER NOT NULL DEFAULT -1;
