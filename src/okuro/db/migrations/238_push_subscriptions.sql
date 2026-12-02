-- <!-- AGENT_HEADER
-- role: code
-- purpose: 238_push_subscriptions — the devices on which the owner turned on
--   okuro's own notifications (Web Push, owner ruling 2026-11-03). One row per
--   browser push subscription; okuro.notify.push writes and reads it, and
--   removes a row when the push service answers 404/410 (the device is gone).
-- index: content
-- AGENT_HEADER_END -->
--
-- endpoint  the push service URL the browser handed out (unique per device)
-- p256dh    the device's public key, auth its secret (RFC 8291) — the message
--           keys; okuro's own VAPID key lives in the keyring, never here
-- label     what the page calls the device ("iPhone", "Mac")
-- origin    the okuro address the device subscribed from — the VAPID subject
--
-- Empty on every install until a device turns notifications on.

CREATE TABLE IF NOT EXISTS push_subscriptions (
    endpoint     TEXT PRIMARY KEY,
    p256dh       TEXT NOT NULL,
    auth         TEXT NOT NULL,
    label        TEXT NOT NULL DEFAULT '',
    origin       TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    last_ok_at   TEXT,
    last_status  INTEGER,
    fail_count   INTEGER NOT NULL DEFAULT 0
);

-- ROLLBACK (statement, not a file — this repo has no rollback files):
--   DROP TABLE IF EXISTS push_subscriptions;
