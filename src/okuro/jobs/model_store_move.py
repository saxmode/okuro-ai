# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The `model_store_move` job kind — the model store picked in the UI
#          with Move ticked: okuro's models and the folders its pulls
#          downloaded move to the new store (ai_models.model_store.set_store
#          move=True, one transaction in ai_models.store_move) in a durable
#          unit, so no HTTP request stays open for a multi-GB copy. precheck
#          refuses before any row (a bad target, an overlap, a bundle being
#          activated); progress counts bytes copied + read back; a cancel
#          (SIGTERM) undoes the move.
# index: validate | precheck | run
# AGENT_HEADER_END -->
"""Move the model store, as a durable job."""

from __future__ import annotations

import signal
from typing import Optional


def validate(args: dict) -> None:
    target = args.get("target")
    if not isinstance(target, str) or not target.strip():
        raise ValueError("args.target must name a model store or an absolute folder")


def precheck(args: dict) -> Optional[str]:
    """Why the move cannot start now, or None."""
    from okuro.ai_models import model_store

    return model_store.preflight(str(args.get("target") or ""))


def _stop(signum, _frame):
    # systemd stops a cancelled unit with SIGTERM; as an exception it runs the
    # transaction's undo, so every model keeps working from the old place.
    raise SystemExit(128 + signum)


def run(args: dict, *, job_id: str = "local") -> tuple[int, dict]:
    from okuro.ai_models import model_store
    from okuro.jobs import progress
    from okuro.jobs.failure import TRANSIENT, failed
    from okuro.jobs.kinds import EXIT_REFUSED

    signal.signal(signal.SIGTERM, _stop)
    claimed = False

    def on_progress(done: int, total: int) -> None:
        nonlocal claimed
        if not claimed:
            claimed = progress.claim("bytes", total) or True
        progress.at("bytes", done)

    try:
        res = model_store.set_store(str(args["target"]), move=True, on_progress=on_progress)
    except ValueError as exc:
        reason = str(exc)
        return EXIT_REFUSED, {"outcome": "failed", "error": reason,
                              "summary": f"the model store did not move: {reason}",
                              **failed(TRANSIENT, "refused", reason)}
    if res.get("ok"):
        files = len(res.get("moved_files") or [])
        summary = (f"okuro's models are in {res['bundles_root']} — moved "
                   f"{len(res.get('moved') or [])} item(s) and {files} model folder(s)")
        stay = len(res.get("not_moved") or [])
        if stay:
            summary += f"; {stay} stay where they are"
        return 0, {"outcome": "partial" if stay else "ok", "summary": summary, **res}
    reason = str(res.get("error") or "the move stopped")
    return 1, {**res, "outcome": "failed", "error": reason,
               "summary": f"nothing moved — {reason}",
               **failed(TRANSIENT, "move_failed", reason)}


__all__ = ["precheck", "run", "validate"]
