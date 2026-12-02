-- <!-- AGENT_HEADER
-- role: code
-- purpose: 190_health_triage_signal_unique — at most ONE live triage signal
--   per health cause. okuro.system.health_triage records the owner's decision
--   on a health alert (hide / snooze / fix / ask an agent) as a signals row
--   with source_ref 'health:<cause key>'. Two clicks, two tabs or the web
--   process racing the daemon must never leave two live rows for one cause.
-- index: idx_signals_health_live
-- AGENT_HEADER_END -->
--
-- Additive. 'expired' rows are history (resolved, unhidden, snooze ended)
-- and may repeat per cause; every other status is live.

CREATE UNIQUE INDEX IF NOT EXISTS idx_signals_health_live
    ON signals(source_ref)
    WHERE source_ref LIKE 'health:%' AND status != 'expired';
