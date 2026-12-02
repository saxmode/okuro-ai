# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: MADE ACROSS SCOPES (owner 2026-11-18: an isolation is a SUPERSET of
#          normal okuro). Inside an isolation, Made's listings read the
#          isolation's own store AND normal okuro's (okuro.db) — THROUGH,
#          never written: each normal row carries ``from_scope: "normal"`` and
#          ``read_only: true`` (isolation.FROM_NORMAL), a write naming one is
#          refused (assets.store.refuse_if_normal -> isolation.ReadOnlyNormal).
#          Outside an isolation nothing changes: okuro.db alone, and an
#          isolation's rows are never read there. A viewer may ask for the
#          scope's own rows only (here_only — Made's per-viewer filter): the
#          listing then reads the isolation's store alone. Reads BY ID already
#          go the scope's store first, then okuro.db (store.readable_stores).
# index:
#   def here_only            (the viewer's "this scope only")
#   def normal_of            (okuro.db when a listing on ``db`` reads it through)
#   def mark / def from_normal (a row read through — made.item flags it read-only)
#   def by_ids               (rows by id: the scope's store first, then okuro.db)
#   def attach_tags          (each row's tags from the store that holds it)
# AGENT_HEADER_END -->
"""Made across scopes: inside an isolation, normal okuro is read through."""

from __future__ import annotations

import contextlib
import contextvars
import json
from typing import Any, Iterable, Iterator, Optional

#: The key a row read through from normal okuro carries (never stored).
_KEY = "_from_scope"
_HERE: contextvars.ContextVar[bool] = contextvars.ContextVar("okuro_made_here_only", default=False)


@contextlib.contextmanager
def here_only(on: bool = True) -> Iterator[None]:
    """Listings in this block read the scope's own store only (the viewer's
    filter "hide what comes from normal okuro"). Outside an isolation it
    changes nothing."""
    token = _HERE.set(bool(on))
    try:
        yield
    finally:
        _HERE.reset(token)


def normal_of(db: Any):
    """okuro.db when a Made LISTING on ``db`` also reads normal okuro — ``db``
    is an isolation's store and the viewer did not ask for its own rows only —
    else None."""
    if _HERE.get():
        return None
    from okuro.extensions.isolation import normal_store

    return normal_store(db)


def mark(row: dict) -> dict:
    """``row`` (a store row as a dict) was read through from normal okuro."""
    from okuro.extensions.isolation import FROM_NORMAL

    row[_KEY] = FROM_NORMAL
    return row


def from_normal(row: dict) -> bool:
    from okuro.extensions.isolation import FROM_NORMAL

    return row.get(_KEY) == FROM_NORMAL


def by_ids(ids: Iterable[str], db: Any, *, cols: str = "a.*", cond: str = "",
           through: Optional[Any] = None) -> dict[str, dict]:
    """``{id: row}`` of these ids: from ``db``, then — for the ids ``db`` does
    not hold — from ``through`` (default: the normal store a listing on ``db``
    reads, :func:`normal_of`), each such row marked (:func:`mark`). ``cond`` =
    one more SQL condition over ``assets a``. Rows are plain dicts (meta as
    stored; the caller parses it)."""
    want = [str(i) for i in dict.fromkeys(ids or []) if i]
    if not want:
        return {}
    extra = f" AND {cond}" if cond else ""
    out: dict[str, dict] = {}
    other = normal_of(db) if through is None else through
    for d, normal in ((db, False), (other, True)):
        rest = [i for i in want if i not in out]
        if d is None or not rest:
            continue
        for r in d.fetchall(f"SELECT {cols} FROM assets a WHERE a.id IN "
                            f"(SELECT value FROM json_each(?)){extra}", (json.dumps(rest),)):
            row = dict(r)
            out[row["id"]] = mark(row) if normal else row
    return out


def attach_tags(rows: list[dict], db: Any) -> None:
    """Each row's ``tags`` from the store that holds it (store._attach_tags,
    once per store)."""
    from okuro.assets import store
    from okuro.extensions.isolation import normal_store

    own = [r for r in rows if not from_normal(r)]
    theirs = [r for r in rows if from_normal(r)]
    if own:
        store._attach_tags(own, db)
    normal = normal_store(db) if theirs else None
    if theirs and normal is not None:
        store._attach_tags(theirs, normal)


__all__ = ["attach_tags", "by_ids", "from_normal", "here_only", "mark", "normal_of"]
