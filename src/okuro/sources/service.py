# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The one implementation of sources' user operations — add, update,
#          status, scan — shared by the MCP tools and the REST API so the two
#          surfaces cannot drift.
# index: def add | def update | def resolve | def status | def scan_now
# AGENT_HEADER_END -->
"""Sources operations, surface-agnostic. Errors are ValueError with a message
a user can act on."""

from __future__ import annotations

from typing import Optional

from okuro.sources import platforms
from okuro.sources.store import get_store


def resolve(ref: str) -> dict:
    src = get_store().find(str(ref or ""))
    if not src:
        raise ValueError(f"no source matches {ref!r}")
    return src


def add(source: str, *, platform: Optional[str] = None, kind: Optional[str] = None,
        label: Optional[str] = None, project: Optional[str] = None,
        cadence_min: Optional[int] = None, expected_min: int = 0,
        secret_key: Optional[str] = None, store=None) -> dict:
    c = platforms.classify(source, platform)
    kind = kind or c["kind"]
    if kind == "collection" and not secret_key:
        raise ValueError("a collection needs secret_key — the keyring entry holding the session cookie")
    return (store or get_store()).add(kind=kind, platform=c["platform"], url=c["url"], handle=c["handle"],
                           label=label, project=project, cadence_min=cadence_min,
                           expected_min=int(expected_min or 0), secret_key=secret_key)


def update(ref: str, **fields) -> dict:
    src = resolve(ref)
    if "enabled" in fields and fields["enabled"] is not None:
        fields["enabled"] = 1 if fields["enabled"] else 0
    fields = {k: v for k, v in fields.items() if v is not None}
    return get_store().update(src["id"], **fields)


def status(ref: Optional[str] = None, limit: int = 15) -> dict:
    store = get_store()
    if ref:
        src = resolve(ref)
        return {"source": src, "runs": store.runs(src["id"], limit),
                "items": store.items(source_id=src["id"], limit=limit)}
    sources = store.list(enabled=True)
    return {
        "sources": {h: sum(1 for s in sources if s["health"] == h) for h in ("new", "ok", "stale", "dead")},
        "unhealthy": [{"id": s["id"], "label": s["label"], "health": s["health"], "error": s["last_error"]}
                      for s in sources if s["health"] in ("stale", "dead")],
        "backlog": store.stage_counts(),
        "recent_runs": store.runs(limit=limit),
        "recent_items": store.recent_items(limit),
    }


def scan_now(ref: str) -> dict:
    from okuro.sources.poll import poll_source

    return poll_source(get_store(), resolve(ref))


__all__ = ["add", "update", "resolve", "status", "scan_now"]
