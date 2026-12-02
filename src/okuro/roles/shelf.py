# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Role shelves — the ingested files (okuro.files) a role reads from.
#   Add/remove/list, which roles hold a file, search restricted to a shelf,
#   the deterministic "From your shelf" block roles_get carries, and the
#   opt-in claim extraction (shelf_learn) with its estimate.
# index: imports | class ShelfError | def shelf_add | def shelf_remove |
#        def shelf_list | def shelves_for_file | def shelf_file_ids |
#        def shelf_search | def shelf_brief | def shelf_learn_estimate |
#        def shelf_learn
# AGENT_HEADER_END -->
"""A role's shelf: documents it reads from, cited back to page and slide.

The shelf holds REFERENCES (``role_shelves``). The text units, vectors and the
evidence artifact stay owned by :mod:`okuro.files.store`; nothing here copies
them. Two things a role gets from its shelf:

* **Grounding at adoption** — :func:`shelf_brief` is a compact, deterministic
  block (no LLM): the shelf's titles plus the top units for the task hint,
  each line ``<title> · <locator>: <text>``. ``roles_get`` appends it.
* **Claims** — :func:`shelf_learn` runs the claim extractor over one file's
  units into the KG with the file's evidence artifact as provenance. Opt-in,
  one LLM call per file; :func:`shelf_learn_estimate` says what it costs
  first. Idempotent: the KG dedups on (subject, predicate, object).

Search is :func:`okuro.files.store.search_file_set`, which scores every unit
of the shelf exactly instead of filtering a global pool.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from okuro.db import get_db

log = logging.getLogger(__name__)

#: Characters of a unit shown per line in the brief.
BRIEF_SNIPPET_CHARS = 200
#: Units the brief cites for a task hint.
BRIEF_UNITS = 6
#: Titles listed in the brief before "+N more".
BRIEF_TITLES = 12
#: The claim extractor reads this many characters of the joined text — the
#: ``text[:12000]`` in okuro.resonance.ingest._extract_claims. A longer file
#: is cut there; the estimate says so instead of implying full coverage.
CLAIM_INPUT_CHARS = 12000


class ShelfError(ValueError):
    """A shelf operation that cannot proceed — unknown role/file, container."""


def _require_role(db, role_id: str) -> None:
    if not db.fetchone("SELECT 1 AS ok FROM roles WHERE role_id = ?", (role_id,)):
        raise KeyError(f"unknown role {role_id}")


def _require_file(db, file_id: str) -> dict:
    row = db.fetchone("SELECT id, kind, title, artifact_id, status FROM files WHERE id = ?",
                      (file_id,))
    if not row:
        raise KeyError(f"unknown file {file_id}")
    return dict(row)


def shelf_add(role_id: str, file_id: str, note: Optional[str] = None, *,
              added_by: Optional[str] = None) -> dict[str, Any]:
    """Put a file on a role's shelf. Adding it again updates the note only.

    A container (zip / folder) has no text of its own, so it is refused —
    put its files on the shelf instead.
    """
    from okuro.files.extract import CONTAINER_KINDS

    db = get_db()
    _require_role(db, role_id)
    f = _require_file(db, file_id)
    if f["kind"] in CONTAINER_KINDS:
        raise ShelfError(f"'{f['title']}' is a {f['kind']} — put its files on the shelf, "
                         "not the container")
    existed = bool(db.fetchone(
        "SELECT 1 AS ok FROM role_shelves WHERE role_id = ? AND file_id = ?", (role_id, file_id)))
    if existed:
        if note is not None:
            db.execute("UPDATE role_shelves SET note = ? WHERE role_id = ? AND file_id = ?",
                       (note, role_id, file_id))
    else:
        db.execute(
            "INSERT INTO role_shelves (role_id, file_id, added_by, note) VALUES (?, ?, ?, ?)",
            (role_id, file_id, added_by, note))
    return {"role_id": role_id, "file_id": file_id, "added": not existed,
            "title": f["title"]}


def shelf_remove(role_id: str, file_id: str) -> bool:
    """Take a file off a shelf. The file itself is untouched. False = was not there."""
    db = get_db()
    cur = db.execute("DELETE FROM role_shelves WHERE role_id = ? AND file_id = ?",
                     (role_id, file_id))
    return (cur.rowcount or 0) > 0


def shelf_file_ids(role_id: str) -> list[str]:
    db = get_db()
    return [r["file_id"] for r in db.fetchall(
        "SELECT file_id FROM role_shelves WHERE role_id = ?", (role_id,))]


def shelf_list(role_id: str) -> list[dict[str, Any]]:
    """The shelf's files, oldest addition first, each with ``unit_count``,
    ``claim_count`` (live KG triples citing the file) and the shelf fields
    (``added_at``, ``added_by``, ``note``, ``learned_at``, ``claims_learned``)."""
    from okuro.files.store import _annotate

    db = get_db()
    _require_role(db, role_id)
    rows = db.fetchall(
        "SELECT f.id, f.title, f.filename, f.kind, f.project, f.artifact_id, f.status, "
        "f.created_at, s.added_at, s.added_by, s.note, s.learned_at, s.claims_learned, "
        "(SELECT COUNT(*) FROM file_units u WHERE u.file_id = f.id) AS unit_count "
        "FROM role_shelves s JOIN files f ON f.id = s.file_id "
        "WHERE s.role_id = ? ORDER BY s.added_at, s.rowid", (role_id,))
    return _annotate(db, [dict(r) for r in rows])


def shelves_for_file(file_id: str) -> list[dict[str, Any]]:
    """Which roles hold this file: ``[{role_id, domain, added_at, note}]``."""
    db = get_db()
    return [dict(r) for r in db.fetchall(
        "SELECT s.role_id, r.domain, s.added_at, s.note, s.learned_at, s.claims_learned "
        "FROM role_shelves s JOIN roles r ON r.role_id = s.role_id "
        "WHERE s.file_id = ? ORDER BY s.role_id", (file_id,))]


def shelf_search(role_id: str, query: str, limit: int = 6, *,
                 per_file: int = 3) -> list[dict[str, Any]]:
    """Cited units from the shelf's files only: ``{file_id, title, kind,
    locator, text, similarity}``, best first, at most ``per_file`` per file."""
    from okuro.files.store import search_file_set

    ids = shelf_file_ids(role_id)
    if not ids:
        return []
    hits = search_file_set(query, ids, limit=limit, per_file=per_file)
    keep = ("file_id", "title", "kind", "locator", "unit_idx", "text", "similarity",
            "artifact_id", "project")
    return [{k: h.get(k) for k in keep} for h in hits]


def _one_line(text: str, n: int) -> str:
    flat = " ".join((text or "").split())
    return flat if len(flat) <= n else flat[: n - 1].rstrip() + "…"


def shelf_brief(role_id: str, task_hint: Optional[str] = None, *,
                max_chars: int = 3000) -> str:
    """The "From your shelf" block for ``roles_get``. ``""`` when the shelf is empty.

    Deterministic, no LLM: the shelf's titles, then — when a task hint is
    given — the top units for it, one line each, cited by title and locator.
    Never longer than ``max_chars``: passage lines are dropped from the
    bottom (weakest first) before the header and titles are touched.
    """
    files = shelf_list(role_id)
    if not files:
        return ""
    head = [f"### From your shelf — {len(files)} document{'s' if len(files) != 1 else ''}",
            "",
            "Documents this role reads from. Cite them by title and locator; "
            "`roles_shelf_search` finds more passages."]
    titles = [f"- {f['title']} ({f['kind']}, {f.get('unit_count') or 0} units)"
              for f in files[:BRIEF_TITLES]]
    if len(files) > BRIEF_TITLES:
        titles.append(f"- +{len(files) - BRIEF_TITLES} more")
    passages: list[str] = []
    hint = (task_hint or "").strip()
    if hint:
        for h in shelf_search(role_id, hint, limit=BRIEF_UNITS, per_file=2):
            where = f" · {h['locator']}" if h.get("locator") else ""
            passages.append(f"- {h['title']}{where}: {_one_line(h['text'], BRIEF_SNIPPET_CHARS)}")

    def render(p: list[str], t: list[str]) -> str:
        out = head + ["", "Shelf:"] + t
        if p:
            out += ["", f"Relevant to this task ({hint[:80]}):"] + p
        return "\n".join(out)

    text = render(passages, titles)
    while len(text) > max_chars and passages:
        passages.pop()
        text = render(passages, titles)
    while len(text) > max_chars and len(titles) > 1:
        titles.pop()
        text = render(passages, titles)
    return text[:max_chars]


def _shelf_row(db, role_id: str, file_id: str) -> dict:
    row = db.fetchone("SELECT * FROM role_shelves WHERE role_id = ? AND file_id = ?",
                      (role_id, file_id))
    if not row:
        raise KeyError(f"file {file_id} is not on the shelf of {role_id}")
    return dict(row)


def shelf_learn_estimate(role_id: str, file_id: str) -> dict[str, Any]:
    """What :func:`shelf_learn` would cost: units, characters, the part the
    extractor actually reads, approximate input tokens (chars / 4), one call."""
    from okuro.files.store import list_units

    db = get_db()
    _shelf_row(db, role_id, file_id)
    f = _require_file(db, file_id)
    units = list_units(file_id)
    chars = sum(len(u["text"] or "") + len(u["locator"] or "") + 6 for u in units)
    read = min(chars, CLAIM_INPUT_CHARS)
    return {
        "role_id": role_id,
        "file_id": file_id,
        "title": f["title"],
        "units": len(units),
        "chars": chars,
        "chars_read": read,
        "truncated": chars > CLAIM_INPUT_CHARS,
        "approx_tokens": (read + 3) // 4,
        "llm_calls": 1 if units and f.get("artifact_id") else 0,
    }


def shelf_learn(role_id: str, file_id: str) -> dict[str, Any]:
    """Extract claims from one shelf file into the KG and record the run on
    the shelf row. Provenance is the file's evidence artifact. Safe to repeat.

    ``claims_new`` is measured, not reported: the live count of KG triples
    citing the file before and after the run. The extractor's own
    ``claims_added`` counts every claim it handed to ``kg_add`` — including
    ones the KG already held — so a second run would claim new knowledge
    that is not there. ``claims_learned`` on the shelf row is the live count
    after the run.
    """
    from datetime import datetime, timezone

    from okuro.files.store import extract_claims, get_file

    db = get_db()
    _shelf_row(db, role_id, file_id)
    before = int(get_file(file_id, db=db).get("claim_count") or 0)
    try:
        res = extract_claims(file_id)
    except ValueError as exc:
        raise ShelfError(str(exc)) from exc
    after = int(res.get("claim_count") or 0)
    db.execute(
        "UPDATE role_shelves SET learned_at = ?, claims_learned = ? "
        "WHERE role_id = ? AND file_id = ?",
        (datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), after, role_id, file_id))
    row = _shelf_row(db, role_id, file_id)
    return {
        "role_id": role_id,
        "file_id": file_id,
        "title": res.get("title"),
        "claims_extracted": len(res.get("claims") or []),
        "claims_new": max(0, after - before),
        "claim_count": after,
        "claims_learned": row["claims_learned"],
        "learned_at": row["learned_at"],
        "claims": res.get("claims", []),
    }


__all__ = ["ShelfError", "shelf_add", "shelf_remove", "shelf_list", "shelves_for_file",
           "shelf_file_ids", "shelf_search", "shelf_brief", "shelf_learn_estimate",
           "shelf_learn"]
