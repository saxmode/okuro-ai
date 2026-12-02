-- <!-- AGENT_HEADER
-- role: code
-- purpose: 206_sessions_inline_view_context — the chat side panel's view packet
--   (what the user is looking at) stored on its session, plus the two
--   counters that make injection happen once per change.
-- index: content
-- AGENT_HEADER_END -->
--
-- The chat side panel pushes a versioned VIEW PACKET (route, focus ids and
-- titles — never bodies, never secrets) on every route/view change. The
-- server keeps the latest one here and prepends it to the next user turn as
-- a separate block, ONLY when it changed since the last injection.
--
--   ui_context_json         the validated packet (okuro.web.view_context,
--                           schema v1). NULL until the browser posts one.
--   ui_context_seq          server-assigned, +1 on every stored packet that
--                           differs from the previous one.
--   ui_context_injected_seq the ui_context_seq last prepended to a user turn.
--                           seq > injected_seq means "inject on next turn".
--
-- ui_context() (MCP, read tier) returns the packet for the calling session.
-- Additive, defaulted — every existing row reads "no packet, nothing pending".

ALTER TABLE sessions_inline ADD COLUMN ui_context_json TEXT;
ALTER TABLE sessions_inline ADD COLUMN ui_context_seq INTEGER NOT NULL DEFAULT 0;
ALTER TABLE sessions_inline ADD COLUMN ui_context_injected_seq INTEGER NOT NULL DEFAULT 0;

-- No index: always read on the row the bearer already resolved (PK hit).

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   ALTER TABLE sessions_inline DROP COLUMN ui_context_injected_seq;
--   ALTER TABLE sessions_inline DROP COLUMN ui_context_seq;
--   ALTER TABLE sessions_inline DROP COLUMN ui_context_json;
