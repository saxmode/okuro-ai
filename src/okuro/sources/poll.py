# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: poll_once — list every due source, record first-sight items, apply
#          the liveness contract, record the run. Daemon entry `sources-poll`.
# index: STALE_TO_DEAD | def _judge | def _alert | def poll_source | def poll_once
# AGENT_HEADER_END -->
"""Polling + liveness for okuro sources.

The liveness contract (memory bd5f1daf, built twice in the old scanner and in
bern-watchdog before it moved here): zero results is a FAILURE where zero is
impossible, never silence.

* fetch raised            -> outcome 'error', reason kept
* fetched < expected_min  -> outcome 'stale'
* otherwise               -> outcome 'ok' (0 new is normal: a quiet creator)

``STALE_TO_DEAD`` consecutive non-ok runs flip a source to 'dead' and raise
exactly ONE signal; the first ok run after that raises exactly one recovery
signal. Nothing repeats while a source stays dead.
"""

from __future__ import annotations

import logging
from typing import Callable, Optional

from okuro.clock import utc_iso

log = logging.getLogger(__name__)

STALE_TO_DEAD = 3
#: hard cap per tick so a first-time import of many creators cannot run long
MAX_SOURCES_PER_RUN = 12
#: on a source's first successful poll, how many of the newest entries are
#: processed; the rest are recorded as seen. A link has no backlog.
SEED_KEEP = {"creator": 3, "collection": 0}


def _judge(found: int, expected_min: int, error: Optional[str]) -> str:
    if error:
        return "error"
    if found < max(0, expected_min):
        return "stale"
    return "ok"


def _alert(source: dict, *, dead: bool, reason: Optional[str]) -> None:
    """One signal per edge. source='proactive' is okuro's automation producer
    vocabulary (signals.source CHECK); the scanner identity is in evidence."""
    try:
        from okuro.sense import signals

        label = source.get("label") or source["url"]
        signals.signal_add(
            source="proactive",
            severity="warn" if dead else "info",
            summary=(f"Source {label} stopped delivering — {STALE_TO_DEAD} failed polls"
                     if dead else f"Source {label} is delivering again"),
            source_ref=f"sources:{source['id']}:{'dead' if dead else 'recovered'}:{utc_iso()[:13]}",
            evidence={"scanner": "sources", "bucket": "metric", "source_kind": "source",
                      "source_id": source["id"], "platform": source["platform"],
                      "url": source["url"], "reason": reason, "project": source.get("project")},
            suggested_action=("Check the source url / cookie, or disable it with source_update"
                              if dead else None),
        )
    except Exception:  # noqa: BLE001 — an alert failure must not fail the poll
        log.exception("sources: alert for %s failed", source.get("id"))


def poll_source(store, source: dict, *, lister: Optional[Callable] = None) -> dict:
    from okuro.sources import platforms

    lister = lister or platforms.list_entries
    started = utc_iso()
    error = None
    found = []
    try:
        found = lister(source)
    except Exception as exc:  # noqa: BLE001 — FetchError, auth, anything: keep the reason
        error = f"{type(exc).__name__}: {exc}"[:500]

    # First successful sight of a creator/collection: its existing backlog is
    # recorded as seen, not processed — a new watch must not fire dozens of
    # jobs for content saved months ago. Listings are newest-first.
    keep = SEED_KEEP.get(source["kind"]) if not source.get("last_ok_at") and not error else None
    new = 0
    for i, f in enumerate(found):
        if keep is not None and i >= keep:
            store.add_item(source, f, stage="skipped", error="backlog at first sight")
        elif store.add_item(source, f):
            new += 1
    outcome = _judge(len(found), source.get("expected_min") or 0, error)
    store.record_run(source["id"], started_at=started, found=len(found), new_items=new,
                     outcome=outcome, error=error or (f"fetched {len(found)} < expected {source['expected_min']}"
                                                       if outcome == "stale" else None))

    was = source.get("health") or "new"
    if outcome == "ok":
        store.update(source["id"], health="ok", stale_runs=0, last_error=None,
                     last_polled_at=started, last_ok_at=started)
        if was == "dead":
            _alert(source, dead=False, reason=None)
    else:
        runs = int(source.get("stale_runs") or 0) + 1
        health = "dead" if runs >= STALE_TO_DEAD else "stale"
        store.update(source["id"], health=health, stale_runs=runs,
                     last_error=error or "below expected_min", last_polled_at=started)
        if health == "dead" and was != "dead":
            _alert(source, dead=True, reason=error or "below expected_min")
    return {"source": source["id"], "found": len(found), "new": new, "outcome": outcome, "error": error}


def poll_once(max_sources: int = MAX_SOURCES_PER_RUN, *, store=None, lister=None) -> dict:
    """Daemon handler for ``sources-poll``. Never raises."""
    from okuro.sources.store import get_store

    store = store or get_store()
    due = store.due(utc_iso())
    # Oldest poll first, never-polled first of all — fairness under the cap.
    due.sort(key=lambda r: r.get("last_polled_at") or "")
    results = [poll_source(store, s, lister=lister) for s in due[:max_sources]]
    summary = {
        "due": len(due), "polled": len(results),
        "new_items": sum(r["new"] for r in results),
        "errors": {r["source"]: r["error"] for r in results if r["error"]},
        "outcomes": {o: sum(1 for r in results if r["outcome"] == o) for o in ("ok", "stale", "error")},
    }
    log.info("sources-poll: %s", summary)
    return summary


__all__ = ["poll_once", "poll_source", "STALE_TO_DEAD", "MAX_SOURCES_PER_RUN"]
