# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The `bring_back` job kind — one parked model copied back from the
#          cold store to its hot store, verified (okuro.ai_models.parked).
#          precheck refuses before any row when the unit is not parked or the
#          hot store is short of space; the unit reports bytes through the
#          ambient progress sink (copy + read-back = 2x the unit's size) and
#          types every failure where it ends.
# index: validate | precheck | run
# AGENT_HEADER_END -->
"""Bring one parked model back to its hot store, as a durable job."""

from __future__ import annotations

import signal
from typing import Optional


def validate(args: dict) -> None:
    rel = args.get("rel")
    if not isinstance(rel, str) or not rel.strip():
        raise ValueError("args.rel must name a parked model (its path in the hot store)")


def precheck(args: dict) -> Optional[str]:
    """Why the job cannot start now (not parked, short of space), or None."""
    from okuro.ai_models import parked

    return parked.check(str(args.get("rel") or ""))


def _stop(signum, _frame):
    # systemd stops a cancelled unit with SIGTERM; as an exception it runs the
    # bring-back's cleanup, so no staging copy is left in the hot store.
    raise SystemExit(128 + signum)


def run(args: dict, *, job_id: str = "local") -> tuple[int, dict]:
    from okuro.ai_models import parked
    from okuro.jobs import progress
    from okuro.jobs.failure import PERMANENT, TRANSIENT, failed
    from okuro.jobs.kinds import EXIT_REFUSED

    signal.signal(signal.SIGTERM, _stop)
    claimed = False

    def on_progress(done: int, total: int) -> None:
        nonlocal claimed
        if not claimed:
            claimed = progress.claim("bytes", total) or True
        progress.at("bytes", done)

    res = parked.bring_back(str(args["rel"]), on_progress=on_progress)
    if res.get("ok"):
        v = res.get("verified") or {}
        summary = f"{res['name']} is back on {res['store']} — {v.get('files', 0)} file(s) checked"
        return 0, {"outcome": "ok", "summary": summary, **res}
    reason = str(res.get("reason") or "the bring-back stopped")
    if res.get("cause") == "ledger_write":
        # The copy is back and verified; only the parked list is stale.
        return 0, {"outcome": "partial", "summary": reason, **res}
    typed = failed(PERMANENT if res.get("permanent") else TRANSIENT,
                   str(res.get("cause") or "copy_failed"), reason)
    rc = EXIT_REFUSED if res.get("refused") else 1
    return rc, {"outcome": "failed", "error": reason, "summary": f"bring back failed: {reason}",
                **res, **typed}


__all__ = ["precheck", "run", "validate"]
