# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: U-P2a — "Mentioned in okuro memory": a deterministic, unstored,
#   OWNER-ONLY link list per person over memories, artifacts and notes,
#   behind the 7-step context gate (r1 FINAL §4, r3 §4.3 steps 1-3, §4.6);
#   pin a verbatim quote (→ person_activity kind pin), dismiss, per-person
#   prefs (person_memory_prefs).
# index: KEYWORD_SCREEN | MemoryRef | prefs_get / prefs_put / prefs_allow / dismiss / undismiss |
#   _people | _name_rule | _candidates | memory_links | snippet | pin
# AGENT_HEADER_END -->
"""Memory links for the owner's person page — deterministic, never a model.

WHAT. Rows of okuro's own stores that name a person: active memories,
active artifacts and unarchived notes. Transcripts are never read. Nothing is
stored: the list is computed per request, titles only; a snippet is a
separate call (the section is closed by default — screen-shares).

THE GATE, in order (r1 FINAL §4):
  1. scope: a private person gets no memory section at all;
  2. allowed projects = the person's engagements + okuro-people + the
     owner's ``allow_project`` rows — a row of another project, or of none,
     is held as ``not_allowed_project``;
  3. the owner's ``deny_project`` rows and KEYWORD_SCREEN hold a row as
     ``private_context`` — the denylist wins over the allowlist; a reveal is a
     deliberate owner click (``reveal=True``);
  4. the name rule (r3 §4.3 step 3): the full name, or the first name with a
     hat's company or role, LINKS; a first name alone only ever lands in
     ``possible``, with how many people share it — never auto-assigned;
  5. closed by default: titles only, snippets on request;
  6. never outward: this module has no agent route, no export, no model call
     (pinned by tests);
  7. "not about <name>" → a ``not_about`` pref → ``dismissed``.

Each call logs the per-person counts, never content (mining step 0).
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass
from typing import Any, Iterable, Optional

# Topics held back before display (r1 §4 step 3); the denylist wins. One
# definition, in a neutral module the new-names scan reads too (so that scan
# never imports this owner-only module).
from okuro.peer.private_screen import KEYWORD_RX as _KEYWORD_RX
from okuro.peer.private_screen import KEYWORD_SCREEN  # noqa: F401 — re-exported

log = logging.getLogger("okuro.peer.memory_links")

OWNER_PROJECT = "okuro-people"
QUOTE_MAX = 300
_REF_RX = re.compile(r"^(mem|art|note):([\w.-]+)$")
_KINDS = {"mem": "memory", "art": "artifact", "note": "note"}


class MemoryLinkError(ValueError):
    """A refused memory-link request; ``detail`` is the frozen error body."""

    def __init__(self, status_code: int, code: str, message: str):
        self.status_code = status_code
        self.detail = {"code": code, "message": message}
        super().__init__(message)


def _db(db=None):
    if db is not None:
        return db
    from okuro.db import get_db

    return get_db()


def _iso(ts: Optional[str]) -> Optional[str]:
    from okuro.peer.stamps import iso_z

    return iso_z(ts)


# ── prefs (person_memory_prefs) ──────────────────────────────────────


def prefs_get(person_id: str, *, db=None) -> dict[str, list[str]]:
    db = _db(db)
    out: dict[str, list[str]] = {"allow_projects": [], "deny_projects": [], "dismissed": []}
    key = {"allow_project": "allow_projects", "deny_project": "deny_projects",
           "not_about": "dismissed"}
    for r in db.fetchall("SELECT kind, ref FROM person_memory_prefs WHERE person_id = ? "
                         "ORDER BY created_at, rowid", (person_id,)):
        out[key[r["kind"]]].append(r["ref"])
    return out


def _require_person(db, person_id: str) -> None:
    if not db.fetchone("SELECT id FROM persons WHERE id = ?", (person_id,)):
        raise LookupError(f"Person not found: {person_id}")


def prefs_put(person_id: str, allow_projects: Iterable[str], deny_projects: Iterable[str],
              *, writer: str, db=None) -> dict[str, list[str]]:
    """Replace the person's project allow- and denylist (not the dismissals)."""
    db = _db(db)
    _require_person(db, person_id)
    allow = sorted({str(p).strip() for p in allow_projects if str(p).strip()})
    deny = sorted({str(p).strip() for p in deny_projects if str(p).strip()})
    with db.write() as conn:
        conn.execute("DELETE FROM person_memory_prefs WHERE person_id = ? "
                     "AND kind IN ('allow_project', 'deny_project')", (person_id,))
        for kind, refs in (("allow_project", allow), ("deny_project", deny)):
            for ref in refs:
                conn.execute("INSERT INTO person_memory_prefs (id, person_id, kind, ref, writer) "
                             "VALUES (?, ?, ?, ?, ?)",
                             ("mpf_" + uuid.uuid4().hex[:12], person_id, kind, ref, writer))
    return prefs_get(person_id, db=db)


def prefs_allow(person_id: str, project: str, *, writer: str, db=None) -> dict[str, list[str]]:
    """Add ONE project to the person's allowlist, server side (frontend review
    M3: the client's read-modify-write of both lists lost concurrent edits).
    The denylist and the dismissals are untouched — a denied project stays
    held (deny wins); a project already allowed is a no-op."""
    db = _db(db)
    _require_person(db, person_id)
    ref = (project or "").strip()
    if not ref:
        raise ValueError("allow_project is empty.")
    with db.write() as conn:
        conn.execute("INSERT OR IGNORE INTO person_memory_prefs (id, person_id, kind, ref, writer) "
                     "VALUES (?, ?, 'allow_project', ?, ?)",
                     ("mpf_" + uuid.uuid4().hex[:12], person_id, ref, writer))
    return prefs_get(person_id, db=db)


def dismiss(person_id: str, ref: str, *, writer: str, db=None) -> dict[str, list[str]]:
    """'Not about <name>': the ref is held as dismissed for this person."""
    db = _db(db)
    _require_person(db, person_id)
    _parse_ref(ref)
    with db.write() as conn:
        conn.execute("INSERT OR IGNORE INTO person_memory_prefs (id, person_id, kind, ref, writer) "
                     "VALUES (?, ?, 'not_about', ?, ?)",
                     ("mpf_" + uuid.uuid4().hex[:12], person_id, ref, writer))
    return prefs_get(person_id, db=db)


def undismiss(person_id: str, ref: str, *, db=None) -> dict[str, list[str]]:
    db = _db(db)
    _require_person(db, person_id)
    with db.write() as conn:
        conn.execute("DELETE FROM person_memory_prefs WHERE person_id = ? AND kind = 'not_about' "
                     "AND ref = ?", (person_id, ref))
    return prefs_get(person_id, db=db)


# ── matching ─────────────────────────────────────────────────────────


@dataclass(frozen=True)
class _Row:
    ref: str
    kind: str
    title: str
    text: str
    date: Optional[str]
    project: Optional[str]
    # Whether the owner endorsed it (okuro.sense.provenance) — memories and
    # artifacts carry it; notes are his own writing and carry none.
    authority: Optional[str] = None
    owner_quote: Optional[str] = None
    quote_status: Optional[str] = None


def _parse_ref(ref: str) -> tuple[str, str]:
    m = _REF_RX.match(ref or "")
    if not m:
        raise MemoryLinkError(400, "bad_ref", f"Not a memory ref: {ref!r} (mem:|art:|note:<id>)")
    return m.group(1), m.group(2)


def _word(text: str) -> str:
    return r"(?<![\w-])" + re.escape(text) + r"(?![\w-])"


def _people(db) -> list[dict[str, Any]]:
    from okuro.peer.agent_view import agent_people

    return agent_people(db=db)


def _name_rule(person: dict, everyone: list[dict]) -> dict[str, Any]:
    name = (person["display_name"] or "").strip()
    parts = name.split()
    first = parts[0] if parts else name
    hat_words = sorted({w for h in person["hats"] for w in (h.get("company_name"), h.get("role"))
                        if w and len(w) >= 2})
    shared = sum(1 for p in everyone
                 if ((p["display_name"] or "").split() or [""])[0].lower() == first.lower())
    return {
        "full": re.compile(_word(name), re.IGNORECASE) if len(parts) > 1 else None,
        "first": re.compile(_word(first), re.IGNORECASE) if first else None,
        "hat": [re.compile(_word(w), re.IGNORECASE) for w in hat_words],
        "first_text": first,
        "shared_by": max(shared, 1),
    }


def _match(rule: dict, text: str) -> Optional[str]:
    if rule["full"] is not None and rule["full"].search(text):
        return "full_name"
    if rule["first"] is not None and rule["first"].search(text):
        if any(rx.search(text) for rx in rule["hat"]):
            return "first_name_hat"
        return "first_name_only"
    return None


def _candidates(db, first: str) -> list[_Row]:
    """Active memories, active artifacts, unarchived notes whose text holds the
    first name (an SQL prefilter; the name rule decides). Never transcripts."""
    like = f"%{first}%"
    rows: list[_Row] = []
    for r in db.fetchall(
            "SELECT id, content, project, created_at, authority, owner_quote, quote_status FROM agent_memory "
            "WHERE confidence > 0.1 AND content LIKE ? "
            "AND id NOT IN (SELECT supersedes FROM agent_memory WHERE supersedes IS NOT NULL)",
            (like,)):
        text = r["content"] or ""
        rows.append(_Row(f"mem:{r['id']}", "memory", text.strip().splitlines()[0][:160]
                         if text.strip() else "", text, _iso(r["created_at"]), r["project"],
                         r["authority"], r["owner_quote"], r["quote_status"]))
    for r in db.fetchall(
            "SELECT id, title, summary, body, project, created_at, authority, owner_quote, quote_status FROM artifacts "
            "WHERE confidence > 0.1 AND (title LIKE ? OR summary LIKE ? OR body LIKE ?) "
            "AND id NOT IN (SELECT supersedes FROM artifacts "
            "               WHERE supersedes IS NOT NULL AND supersedes != '')",
            (like, like, like)):
        text = "\n".join(x for x in (r["title"], r["summary"], r["body"]) if x)
        rows.append(_Row(f"art:{r['id']}", "artifact", (r["title"] or "")[:160], text,
                         _iso(r["created_at"]), r["project"], r["authority"], r["owner_quote"],
                         r["quote_status"]))
    for r in db.fetchall(
            "SELECT id, title, body, project, created_at FROM notes "
            "WHERE archived = 0 AND (title LIKE ? OR body LIKE ?)", (like, like)):
        text = "\n".join(x for x in (r["title"], r["body"]) if x)
        rows.append(_Row(f"note:{r['id']}", "note", (r["title"] or "")[:160], text,
                         _iso(r["created_at"]), r["project"]))
    return rows


def _allowed_projects(db, person_id: str, prefs: dict) -> set[str]:
    eng = {r["project_slug"] for r in db.fetchall(
        "SELECT project_slug FROM engagements WHERE person_id = ?", (person_id,))}
    return eng | {OWNER_PROJECT} | set(prefs["allow_projects"])


def _link(row: _Row, match: str, shared_by: Optional[int] = None) -> dict[str, Any]:
    out = {"ref": row.ref, "kind": row.kind, "title": row.title, "date": row.date,
           "project": row.project, "match": match, "url": f"/api/knowledge/node/{row.ref}",
           "authority": row.authority, "owner_quote": row.owner_quote,
           "quote_status": row.quote_status}
    if shared_by is not None:
        out["shared_by"] = shared_by
    return out


def _classify(db, person_id: str) -> dict[str, Any]:
    """Every candidate row of the person with its gate outcome."""
    from okuro.peer.scope import scope

    person = next((p for p in _people(db) if p["id"] == person_id), None)
    if person is None:
        raise LookupError(f"Person not found: {person_id}")
    try:
        person_scope = scope(person_id, db=db)
    except LookupError:
        person_scope = "professional"
    if person_scope == "private":
        return {"scope": person_scope, "rows": []}
    everyone = _people(db)
    rule = _name_rule(person, everyone)
    prefs = prefs_get(person_id, db=db)
    allowed = _allowed_projects(db, person_id, prefs)
    denied = set(prefs["deny_projects"])
    dismissed = set(prefs["dismissed"])
    out = []
    for row in _candidates(db, rule["first_text"]) if rule["first_text"] else []:
        match = _match(rule, row.text)
        if match is None:
            continue
        if row.ref in dismissed:
            state = "dismissed"
        elif (row.project in denied) or _KEYWORD_RX.search(row.text):
            state = "private_context"
        elif row.project not in allowed:
            state = "not_allowed_project"
        else:
            state = "shown"
        out.append((row, match, state))
    return {"scope": person_scope, "rows": out, "shared_by": rule["shared_by"]}


def memory_links(person_id: str, *, reveal: bool = False, db=None) -> dict[str, Any]:
    """The owner's link list for one person (frozen shapes v1 §5.7)."""
    db = _db(db)
    c = _classify(db, person_id)
    held = {"private_context": 0, "not_allowed_project": 0, "dismissed": 0}
    links, possible, revealed = [], [], []
    for row, match, state in c["rows"]:
        if state != "shown":
            held[state] += 1
            if state == "private_context" and reveal:
                revealed.append(_link(row, match))
            continue
        if match == "first_name_only":
            possible.append(_link(row, match, c["shared_by"]))
        else:
            links.append(_link(row, match))
    for lst in (links, possible, revealed):
        lst.sort(key=lambda x: x["date"] or "", reverse=True)
    log.info("memory_links person=%s links=%d possible=%d held=%s", person_id,
             len(links), len(possible), held)
    return {"person_id": person_id,
            "section": "private_scope" if c["scope"] == "private" else "shown",
            "links": links, "possible": possible, "held": held, "revealed": revealed}


def _row_for(db, person_id: str, ref: str) -> tuple[_Row, str, str]:
    _parse_ref(ref)
    for row, match, state in _classify(db, person_id)["rows"]:
        if row.ref == ref:
            return row, match, state
    raise LookupError(f"{ref} is not a memory link of {person_id}")


# A held row is never served by ref (review n-2) — every held state, not only
# private context. Private context lifts with a deliberate reveal; the other
# two lift only by changing what holds them.
_HELD = {
    "not_allowed_project": "This link is from a project not allowed for this person; "
                           "allow the project first.",
    "dismissed": "This link was dismissed as not about this person; undo the dismissal "
                 "first.",
}


def _refuse_held(state: str, revealed: bool) -> None:
    if state == "private_context" and not revealed:
        raise MemoryLinkError(409, "held_requires_reveal",
                              "This link is held back as private context; reveal it first.")
    if state in _HELD:
        raise MemoryLinkError(409, f"held_{state}", _HELD[state])


def snippet(person_id: str, ref: str, *, reveal: bool = False, db=None) -> dict[str, Any]:
    """A verbatim window (≤300 chars) around the first mention."""
    db = _db(db)
    row, _match_kind, state = _row_for(db, person_id, ref)
    _refuse_held(state, reveal)
    person = next(p for p in _people(db) if p["id"] == person_id)
    rule = _name_rule(person, _people(db))
    m = (rule["full"] and rule["full"].search(row.text)) or rule["first"].search(row.text)
    start = max(0, m.start() - QUOTE_MAX // 2) if m else 0
    return {"ref": ref, "snippet": row.text[start:start + QUOTE_MAX]}


def pin(person_id: str, ref: str, quote: str, *, writer: str, reveal_ack: bool = False,
        db=None) -> dict[str, Any]:
    """Pin a verbatim quote of a linked row → person_activity kind ``pin``."""
    db = _db(db)
    q = (quote or "").strip()
    if not q:
        raise MemoryLinkError(400, "quote_not_substring", "The quote is empty.")
    if len(q) > QUOTE_MAX:
        raise MemoryLinkError(400, "quote_too_long",
                              f"A pinned quote is at most {QUOTE_MAX} characters.")
    row, _match_kind, state = _row_for(db, person_id, ref)
    _refuse_held(state, reveal_ack)
    if q not in row.text:
        raise MemoryLinkError(400, "quote_not_substring",
                              "The quote is not a verbatim part of that row.")
    from okuro.peer.person_activity import activity_add

    return {"activity": activity_add(person_id, "pin", text=q, ref=ref, writer=writer)}
