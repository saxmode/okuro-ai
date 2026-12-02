# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Reminder eval entry point for systemd timer.
# index: def main
# AGENT_HEADER_END -->
"""Reminder eval entry point for systemd timer.

Called every minute by okuro-reminder.timer:
  python -m okuro.sense.reminders.eval
"""

import logging
import sys

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
)
log = logging.getLogger("okuro.sense.reminders.eval")


def main():
    # A failed eval RAISES: it is recorded as a failed run (it used to be
    # logged and the run read "ok"). Steps whose every channel failed stay
    # pending and are retried, but the run is partial (okuro.system.job_status).
    from okuro.system.job_status import finish

    from .engine import evaluate_due
    result = evaluate_due()
    result = result if isinstance(result, dict) else {}
    sent = result.get("sent", 0)
    if sent:
        log.info("Fired %d cascade steps", sent)
    failed = int(result.get("failed") or 0)
    escalation_error = result.get("escalation_error")
    if failed or escalation_error:
        why = "; ".join(filter(None, [
            f"{failed} step(s) not delivered on any channel" if failed else "",
            f"escalation failed: {escalation_error}" if escalation_error else "",
        ]))
        finish(sent, failed + (1 if escalation_error else 0), "reminder steps", why=why)

    # Reminder-suggestion auto-generation is OFF, on the user's own behaviour
    # (DP07 observe-not-ask). Measured 2026-07-15 over the full history:
    # 111 suggestions produced, 21 explicitly REJECTED, 90 ignored, **0 ever
    # accepted**. A producer with a zero acceptance rate and an explicit
    # rejection record is not under-tuned, it is unwanted — and it was firing
    # every 5 minutes forever.
    #
    # Only the automatic firing is removed. generate_suggestions() still
    # exists in sense/reminders/suggestions.py:87 and is re-exported from
    # sense/reminders/__init__.py, but NOTHING calls it: there is no MCP tool
    # and no API route that fires it (verified 2026-08-18 — mcp_tools exposes
    # only accept_suggestion / reject_suggestion, and api/reminders.py exposes
    # only GET /suggestions plus accept/reject). Recovery is a Python import or
    # restoring these lines; no data migration either way.
    # accept_suggestion / reject_suggestion are untouched.


if __name__ == "__main__":
    main()
