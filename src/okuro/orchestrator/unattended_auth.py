# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Name a rejected CLI login in a failed headless `claude` run.
#          Unattended runs use the CLI's own normal login (owner rule
#          2026-10-04: no separate injected credential), so a 401 means that
#          login lapsed or was switched out. One owner-visible signal per lapse.
# index:
#   REASON_CLI_LOGIN
#   def auth_failure_reason  (401 signature in run output -> plain reason)
#   def report_login_failure (file ONE open signal until the login works again)
# AGENT_HEADER_END -->
"""Rejected-login detection for headless Claude Code runs.

Why: a headless ``claude -p`` whose login is rejected exits 1 with a
synthetic, 0-token message ("Failed to authenticate. API Error: 401 OAuth
access token is invalid.") and nothing said why — the task only showed
``exit 1``.

Owner rule (2026-10-04): every unattended provider CLI run uses that CLI's
own normal login, whichever account is logged in, so switching subscription
with ``/login`` switches okuro's headless runs too. okuro therefore injects
no credential of its own; it only names the failure and tells the owner.
MEASURED 2026-10-04: headless ``claude -p`` refreshes an expired access token
by itself; only the refresh token's hard end (or a logout) needs ``/login``.
"""

from __future__ import annotations

import logging
import re
from typing import Callable, Optional

logger = logging.getLogger("okuro.orchestrator.unattended_auth")

#: The owner-facing failure reason when the CLI's own login is rejected.
REASON_CLI_LOGIN = "Claude CLI login rejected (401 OAuth token invalid) — run claude and /login"

#: The CLI's synthetic message: "Failed to authenticate. API Error: 401 OAuth
#: access token is invalid." (measured 2026-10-04, claude -p, 0 tokens).
_SIGNATURE = re.compile(r"API Error:\s*401\b.{0,80}?OAuth access token is invalid",
                        re.IGNORECASE | re.DOTALL)

SIGNAL_REF = "auth:claude-cli-login"


def auth_failure_reason(text: str) -> Optional[str]:
    """Plain owner-facing reason when ``text`` carries the 401 signature."""
    if not text or not _SIGNATURE.search(text):
        return None
    return REASON_CLI_LOGIN


def _default_alert() -> None:
    """One crit signal (Now inbox + morning brief) while the login is rejected.

    Deduped against an OPEN signal with the same ref, so a daemon, an API
    worker and a job unit don't each file their own.
    """
    from okuro.sense.signals import signal_add, signal_list

    if any(s.get("source_ref") == SIGNAL_REF for s in signal_list(status="open", limit=200)):
        return
    signal_add(
        source="orchestrator",
        severity="crit",
        summary="Claude CLI login was rejected — headless agents cannot run",
        source_ref=SIGNAL_REF,
        evidence={"scanner": "unattended_auth", "status": 401,
                  "credentials": "~/.claude/.credentials.json"},
        suggested_action=(
            "Run `claude` and `/login` with the subscription the agents should use. "
            "Headless runs follow whatever account the CLI is logged in to."
        ),
    )


def report_login_failure(*, alert: Optional[Callable[[], None]] = None) -> None:
    """A headless run came back with the 401 signature: log + alert once."""
    logger.warning("headless claude run rejected with 401 — the CLI login needs /login")
    try:
        (_default_alert if alert is None else alert)()
    except Exception as exc:  # noqa: BLE001 — an alert failure must not block dispatch
        logger.warning("CLI login alert could not be filed: %s", exc)


__all__ = ["REASON_CLI_LOGIN", "SIGNAL_REF", "auth_failure_reason", "report_login_failure"]
