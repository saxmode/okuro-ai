# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro-flow reader — what the /flow reader needs to show one linked
#   artifact: the document, its headings, the newer version if it was
#   superseded, and WHICH design system paints it (the brand bound to the
#   artifact's project, else the app's active kit) plus that brand's scoped
#   sheet and contrast flags.
# index: brand_for_project | reader_payload | guest_css | search_artifacts
# AGENT_HEADER_END -->
"""The artifact reader beside a flow.

WHICH BRAND PAINTS AN ARTIFACT. The project the artifact belongs to may be
bound to a stack brand (``stack_project_brand``); that brand's ``design`` slot
names a design-engine kit. When that kit is not the one the app is painted
with, the reader marks its root ``data-brand="<kit>"`` and loads the engine's
GUEST sheet for it (``design_engine.emit.guest_sheet``): the guest's colours on
whichever host ground the app shows (light or dark), its own type family, and
nothing outside the reader changes. No brand, an unknown kit, or the active kit
itself -> the reader simply reads the app's own tokens. The CSS never names a
colour: it consumes ``--color-*`` / ``--font-*`` / ``--spacing-*`` /
``--prose-max`` and the engine decides the values.
"""

from __future__ import annotations

import logging
from functools import lru_cache

from okuro.flow_designer.links import ARTIFACT_ID_RE, parse_blocks, parse_headings

logger = logging.getLogger("okuro.flow_designer.reader")


def _active_kit() -> str:
    from okuro.design_engine import api

    return api._active_kit_id()


def brand_for_project(project: str | None) -> dict:
    """``{source, kit, brand_id, brand_name, scoped}`` for an artifact's project.

    ``source`` is ``"project"`` when the project's brand names a kit the engine
    has, else ``"active"`` (the app's own kit). ``scoped`` = the reader needs
    the guest sheet (the kit differs from the active one)."""
    from okuro.design_engine import store

    active = _active_kit()
    out = {"source": "active", "kit": active, "brand_id": None, "brand_name": None,
           "scoped": False}
    if not project:
        return out
    try:
        from okuro.stack.registry import active_brand_for

        brand = active_brand_for(project)
    except Exception:  # noqa: BLE001 — a broken registry must not blank the reader
        logger.warning("brand lookup failed for project %s", project, exc_info=True)
        return out
    if not brand:
        return out
    slot = (brand.get("slots") or {}).get("design") or {}
    kit = slot.get("ref_id") if isinstance(slot, dict) else None
    if not kit:
        return out
    try:
        store.load(kit)
    except Exception:  # noqa: BLE001 — the slot names a kit this install does not have
        return {**out, "brand_id": brand.get("id"), "brand_name": brand.get("name")}
    return {"source": "project", "kit": kit, "brand_id": brand.get("id"),
            "brand_name": brand.get("name"), "scoped": kit != active}


@lru_cache(maxsize=8)
def _guest(active: str, kit: str, stamp: float) -> tuple[str, tuple[str, ...]]:
    from okuro.design_engine import emit, font_serving, store

    guest = store.load(kit)
    sheet = emit.guest_sheet(
        store.load(active), guest, font_sources=font_serving.sources(guest)
    )
    flags = tuple(dict.fromkeys(str(getattr(f, "message", None) or f) for f in sheet.flags))
    return sheet.css, flags


def _stamp(*kits: str) -> float:
    """Kit files' newest mtime, so an edited kit is re-rendered (the engine
    re-reads kits per request; the cache must not outlive an edit)."""
    from okuro.design_engine import store

    newest = 0.0
    for k in kits:
        try:
            newest = max(newest, store._path(k).stat().st_mtime)
        except Exception:  # noqa: BLE001 — shipped kits have no file; 0 is a stable stamp
            pass
    return newest


def guest_css(kit: str) -> dict:
    """The scoped sheet for ``kit`` inside the active kit: ``{kit, css, flags}``.
    ``css`` is empty when ``kit`` IS the active kit (nothing to add)."""
    from okuro.design_engine import store

    active = _active_kit()
    store.load(kit)  # raises FileNotFoundError for an unknown kit
    if kit == active:
        return {"kit": kit, "css": "", "flags": []}
    css, flags = _guest(active, kit, _stamp(active, kit))
    return {"kit": kit, "css": css, "flags": list(flags)}


def reader_payload(artifact_id: str) -> dict | None:
    """Everything the reader shows for one artifact, or None when it is gone."""
    from okuro.sense.artifacts import artifact_get, artifact_successor

    aid = (artifact_id or "").strip().lower()
    if not ARTIFACT_ID_RE.match(aid):
        return None
    if not artifact_get(aid, include_body=False):
        return None
    # An artifact is never edited in place: a change is a NEW version that
    # supersedes it. The reader shows the NEWEST text (what the report says
    # now) and says so; the flow keeps the id it links until a reconcile
    # re-points it (flow_designer_sync mark).
    newest = artifact_successor(aid) or aid
    art = artifact_get(newest) or artifact_get(aid)
    if not art:
        return None
    body = art.get("body") or ""
    brand = brand_for_project(art.get("project"))
    if brand["scoped"]:
        try:
            brand["flags"] = guest_css(brand["kit"])["flags"]
        except Exception:  # noqa: BLE001 — flags are advisory
            brand["flags"] = []
    else:
        brand["flags"] = []
    return {
        "artifact": {
            "id": art["id"], "kind": art.get("kind"), "title": art.get("title"),
            "summary": art.get("summary"), "project": art.get("project"),
            "created_at": art.get("created_at"), "updated_at": art.get("updated_at"),
            "media_type": art.get("media_type"), "body": body,
        },
        "headings": parse_headings(body),
        # anchorable blocks (rows, list items, paragraphs) with their 0-based
        # line: the reader stamps the markdown node starting there
        "blocks": [{k: b[k] for k in ("ref", "slug", "kind", "key", "text", "line")} for b in parse_blocks(body)],
        # the id the flow links, and the newer version shown (None = the same)
        "linked_id": aid,
        "successor": newest if newest != aid else None,
        "brand": brand,
    }


def search_artifacts(q: str | None, *, project: str | None = None, limit: int = 20) -> list[dict]:
    """Artifacts to link: semantic search for a query (an exact id also
    matches), else the newest. Superseded rows are left out of both."""
    from okuro.sense.artifacts import artifact_get, artifact_list, artifact_search

    limit = max(1, min(int(limit or 20), 50))
    q = (q or "").strip()
    # status (partial | final): the picker marks a deliverable still being
    # written, so a flow never links one believing it is finished.
    cols = ("id", "kind", "title", "summary", "project", "created_at", "status")
    rows: list[dict] = []
    if q and ARTIFACT_ID_RE.match(q.lower()):
        hit = artifact_get(q.lower(), include_body=False)
        rows = [hit] if hit else []
    elif q:
        rows = artifact_search(q, project=project or None, limit=limit)
    if not rows and not (q and ARTIFACT_ID_RE.match(q.lower())):
        rows = artifact_list(project=project or None, limit=limit, include_superseded=False)
        if q:
            ql = q.lower()
            rows = [r for r in rows if ql in (r.get("title") or "").lower()] or rows
    return [{k: r.get(k) for k in cols} for r in rows[:limit]]


__all__ = ["brand_for_project", "guest_css", "reader_payload", "search_artifacts"]
