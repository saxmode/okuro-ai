# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: remember that a background job's model call on an UNCHANGED input achieved nothing, and wait before asking again (1 h, 4 h, 24 h).
# index: imports | SCHEDULE_S | def input_key | def may_try | def record
# AGENT_HEADER_END -->
"""Attempt back-off for background jobs that re-ask a model about the same input.

WHY. A daemon job whose work stays pending after a failed or empty model call
asks again on its next tick — every 15 minutes for profile-enrich — about an
input that has not changed, so the answer will not change either. The spend
check measured it (2026-10-09): one Sonnet call per run with nothing new, ~96 a
day, for as long as one rule stays without a rationale. The bridge spend guard
caps the day; this stops the waste before the cap.

RULE. An attempt that achieved nothing (error, or no progress) on input X
schedules the next attempt on X after 1 h, then 4 h, then every 24 h. Any
change to the input is a new key and is tried at once. A productive attempt
clears the memory. State is one small JSON file per install; a missing or
broken file means "try" — the back-off must never block work for good.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

#: Wait after the 1st, 2nd and every later unproductive attempt on one input.
SCHEDULE_S = (3600, 4 * 3600, 24 * 3600)


def _path() -> Path:
    from okuro.db.engine import okuro_home

    return okuro_home() / "state" / "attempt_backoff.json"


def _load() -> dict:
    try:
        return json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(data: dict) -> None:
    p = _path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
        tmp.replace(p)
    except OSError:
        pass


def input_key(value: Any) -> str:
    """A stable key for a job's input: sha256 of its canonical JSON."""
    raw = json.dumps(value, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def may_try(job: str, key: str, *, now: float | None = None) -> bool:
    """True unless an unproductive attempt on this exact input is still cooling down."""
    entry = _load().get(job)
    if not entry or entry.get("key") != key:
        return True
    return (now if now is not None else time.time()) >= float(entry.get("next", 0))


def record(job: str, key: str, productive: bool, *, now: float | None = None) -> None:
    """Remember the outcome. Productive clears; unproductive schedules the next try."""
    data = _load()
    if productive:
        if data.pop(job, None) is not None:
            _save(data)
        return
    t = now if now is not None else time.time()
    prev = data.get(job) or {}
    n = int(prev.get("n", 0)) + 1 if prev.get("key") == key else 1
    wait = SCHEDULE_S[min(n, len(SCHEDULE_S)) - 1]
    data[job] = {"key": key, "n": n, "next": t + wait}
    _save(data)
