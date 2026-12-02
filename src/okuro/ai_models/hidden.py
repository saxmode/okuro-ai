# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: What okuro never shows (owner decision 2026-10-20): models and
#          discovery rows carrying an adult or roleplay tag are hidden from
#          every view — Make's model chips and picks, discovery's list (no
#          toggle shows them), capabilities, for-you, notices, set-up offers,
#          digests. Abliterated / uncensored TEXT models are NOT hidden (the
#          owner's 2026-10-15 ask; they keep their own filter). The one place
#          they are listed is an extension's isolated scope that says so
#          (okuro.extensions.isolation.Isolation.shows_hidden). A model is
#          hidden by its names (lineage's tag table), by the discovery row it
#          was acquired from (bundle.source.catalog_id) — or a Try of it made
#          inside an isolation (model_onboarding_requests.isolation) —, by its
#          source's own flag, or because an extension hides it (okuro.extensions).
# index:
#   HIDDEN_TAGS
#   def tags_hidden / name_hidden / row_hidden   (what is hidden)
#   def not_hidden_sql                           (SQL keeping only shown discovery rows)
#   def shows_hidden                             (does the running work list them?)
#   def visible                                  (filter discovery rows for the running work)
#   def hidden_engine_ids                        (bundles + engine rows -> hidden ids)
# AGENT_HEADER_END -->
"""Hidden from every view: adult- and roleplay-tagged models and rows."""

from __future__ import annotations

import json
import logging
from typing import Any, Iterable, Optional

log = logging.getLogger(__name__)

#: Variant tags (ai_models/lineage) no view shows.
HIDDEN_TAGS = frozenset({"nsfw", "roleplay"})
#: A discovery bucket named for the adult tag (rows admitted by it before the
#: tag pass carry no tags) is hidden by its name too.
_HIDDEN_BUCKET_SUFFIX = "-nsfw"


def tags_hidden(tags: Any) -> bool:
    """Does a tag list (a list, or its JSON text) carry a hidden tag?"""
    if isinstance(tags, str):
        try:
            tags = json.loads(tags)
        except (TypeError, ValueError):
            tags = []
    return bool({str(t).strip().lower() for t in tags or []} & HIDDEN_TAGS)


def name_hidden(name: Optional[str]) -> bool:
    """Does a model name carry a hidden variant tag (lineage's own table)?"""
    if not name:
        return False
    try:
        from okuro.ai_models.lineage import parse

        return bool(set(parse(str(name)).variant_tags) & HIDDEN_TAGS)
    except Exception:  # noqa: BLE001 — an unparseable name carries no tag
        return False


def row_is_hidden(row: dict) -> bool:
    """Is a model_discoveries row hidden (its tags, its bucket, its names)?"""
    if str(row.get("category") or "").endswith(_HIDDEN_BUCKET_SUFFIX):
        return True
    if tags_hidden(row.get("variant_tags")):
        return True
    return name_hidden(row.get("display_name")) or name_hidden(
        str(row.get("catalog_id") or "").split(":", 1)[-1])


def not_hidden_sql(alias: str = "") -> tuple[str, tuple]:
    """``(condition, params)`` keeping only the shown rows of
    model_discoveries (``alias`` = the table's alias in the query). Tags are
    a JSON array of one writer's closed vocabulary, so a quoted LIKE is exact.
    Names are not parsed in SQL: :func:`row_is_hidden` adds that in Python."""
    a = f"{alias}." if alias else ""
    parts = [f"COALESCE({a}variant_tags, '[]') NOT LIKE ?" for _ in sorted(HIDDEN_TAGS)]
    cond = ("(" + " AND ".join(parts)
            + f" AND COALESCE({a}category, '') NOT LIKE ?)")
    return cond, tuple(f'%"{t}"%' for t in sorted(HIDDEN_TAGS)) + (f"%{_HIDDEN_BUCKET_SUFFIX}",)


def shows_hidden() -> bool:
    """Does the running work list hidden models and rows? Only inside an
    isolated scope whose extension says so."""
    from okuro.extensions.isolation import current

    iso = current()
    return bool(iso is not None and iso.shows_hidden)


def visible(rows: Iterable[dict]) -> list[dict]:
    """The discovery rows the running work may show."""
    rows = list(rows)
    return rows if shows_hidden() else [r for r in rows if not row_is_hidden(r)]


def _discovery_hidden(catalog_ids: Iterable[str]) -> set[str]:
    ids = sorted({c for c in catalog_ids if c})
    if not ids:
        return set()
    try:
        from okuro.db import get_db

        rows = get_db().fetchall(
            "SELECT catalog_id, display_name, category, variant_tags FROM model_discoveries "
            f"WHERE catalog_id IN ({', '.join('?' for _ in ids)})", tuple(ids))
    except Exception as exc:  # noqa: BLE001 — no discovery store: nothing hidden by it
        log.debug("hidden: discovery rows unreadable: %s", exc)
        return set()
    out = {r["catalog_id"] for r in rows if row_is_hidden(dict(r))}
    # owner 2026-11-01: a model a Try onboarded from inside an isolation
    # is shown only there — whatever its discovery row says
    try:
        made_inside = get_db().fetchall(
            "SELECT DISTINCT catalog_id FROM model_onboarding_requests WHERE isolation IS NOT "
            f"NULL AND isolation != '' AND catalog_id IN ({', '.join('?' for _ in ids)})",
            tuple(ids))
    except Exception as exc:  # noqa: BLE001 — a store before migration 235: none recorded
        log.debug("hidden: onboarding requests unreadable: %s", exc)
        made_inside = []
    return out | {r["catalog_id"] for r in made_inside}


def hidden_engine_ids(bundles: Iterable[Any] = (), rows: Iterable[dict] = (), *,
                      extra: Optional[set[str]] = None,
                      discovery: Optional[set[str]] = None) -> set[str]:
    """The ids of the hidden engines among ``bundles`` (okuro's bundle
    objects) and ``rows`` (engine rows ``{id, name}`` — built-in and runtime
    engines have no bundle). ``extra`` = the extensions' (default: asked);
    ``discovery`` = the hidden catalog ids (default: read). Injectable for tests."""
    bundles = list(bundles or ())
    if extra is None:
        from okuro import extensions

        extra = extensions.hidden_engines()
    out = set(extra)
    cids = {b.id: str((getattr(b, "source", None) or {}).get("catalog_id") or "")
            for b in bundles}
    hidden_cids = _discovery_hidden(cids.values()) if discovery is None else discovery
    for b in bundles:
        src = getattr(b, "source", None) or {}
        names = [b.id, getattr(b, "display_name", ""), cids.get(b.id, "").split(":", 1)[-1]]
        names += [getattr(f, "name", "") for f in (getattr(b, "files", None) or [])]
        if (cids.get(b.id) in hidden_cids or bool(src.get("nsfw"))
                or tags_hidden(src.get("variant_tags")) or any(name_hidden(n) for n in names)):
            out.add(b.id)
    for r in rows or ():
        if name_hidden(r.get("id")) or name_hidden(r.get("name")):
            out.add(r["id"])
    return out


def engine_hidden(engine_id: str) -> bool:
    """Is the engine ``engine_id`` one no ungated view shows? Its bundle when it
    has one (source, tags, discovery row, file names), else its id; plus the
    extensions' own list."""
    bundle = None
    try:
        from okuro.ai_models.bundle import bundles_root, load_bundle

        bundle = load_bundle(bundles_root() / engine_id)
    except Exception:  # noqa: BLE001 — no bundle store: the id and the extensions decide
        bundle = None
    return engine_id in hidden_engine_ids([bundle] if bundle is not None else [],
                                          [{"id": engine_id, "name": engine_id}])


__all__ = ["HIDDEN_TAGS", "engine_hidden", "hidden_engine_ids", "name_hidden", "not_hidden_sql", "row_is_hidden",
           "shows_hidden", "tags_hidden", "visible"]
