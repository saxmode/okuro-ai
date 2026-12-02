# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.survey_about — the survey ABOUT a person (owner goal 51abe0ad
#   item 6, r3 §3.1, contract r2 K-P1): the owner answers the self-form's
#   items about a contact, episode first; every answer is a v2 value of the
#   owner's (your_view / observed), writer about:<session>; rendered for
#   every scope since 2026-11-21 (peer.scope RENDER_HOLD_OUT; N1 = B lifted).
#   Two modes on one engine: survey (every item) and interview (plan
#   c5cd5218: only the gaps, and the owner's own answers older than 3 months
#   to re-check with "Still true" = confirm).
# index: constants | SurveyAboutRefused | ITEM_ORDER | interview_plan |
#   session_create | session_set_source | session_get | sessions_for |
#   next_item | answer | confirm | finish | cancel
# AGENT_HEADER_END -->
"""One session engine, two modes: survey (r3 §3.1) and interview (plan
c5cd5218, owner decisions e2c7245b).

INTERVIEW MODE. ``mode`` lives in the ``questions`` JSON next to ``kind`` and
``version`` (no column, same ``aboutform-`` token; a session without ``mode``
is a survey). At create, :func:`interview_plan` picks the items — the owner's
own values (origin owner, migrated, about) last said true more than 3 months
ago, then the empty keys — and the plan is frozen into ``questions`` with a
snapshot of every value to re-check. "Still true" is :func:`confirm`: a
compare-and-set against the snapshot that only moves ``confirmed_at``
(migration 274). "Changed" is the ordinary :func:`answer`. The session row is
the record of a confirm (no history row: the value did not change).

ITEMS. The self-form's own step objects (selfform._slider_step /
_practical_step), unchanged — one definition of every item — observable
items first (start_with, length, numbers, shape), then the rest of the core,
then language, address form and formats; the optional seven on request.
Never access needs: they are self-stated only, with consent. No CRM block
(lead ruling D-B2-3). Each item comes with an episode-first stem: "Think of
the last message to <name> that felt right to them" (critique m4).

ANSWERS. A slider answer is the self-form's two taps (``low.clearly`` …
``high.clearly``, ``either`` = 3); a practical answer is the key's typed v2
value; ``not_sure`` writes nothing and records the item as asked (absence is
not neutrality). The source is the session default — ``your_view`` ("my
impression") or ``observed`` ("I've seen it") — overridable per item. There
is no "They told me" here (R3-D10): ``stated`` is refused.

WRITES. ``store.write_values`` with writer ``about:<session id>``, one
answer at a time, so a half-done session keeps what it has. A value the
person wrote themselves, or a stronger one, is never replaced: the answer
is ``outranked`` and shown next to what is there (R3-D8), never retried.

STATE. One ``person_questionnaires`` row per session, token ``aboutform-``
(survey_intake.OFFLINE_ONLY_TOKEN_PREFIXES: never servable on /api/q, never
classed as the person's own survey), status sent = open, answered, revoked.
Erased and merged with the person like every questionnaire row.
"""

from __future__ import annotations

import json
import secrets
from typing import Any

from okuro.peer.profile_v2 import registry as R

TOKEN_PREFIX = "aboutform-"     # one of survey_intake.OFFLINE_ONLY_TOKEN_PREFIXES
ROW_PREFIX = "ab-"
KIND = "survey_about"
VERSION = 1
SOURCES: tuple[str, ...] = ("your_view", "observed")

# Observable items first (r3 §3.1, SOKA corrected), then the rest of the core.
ITEM_ORDER: tuple[str, ...] = (
    "start_with", "length", "numbers", "shape", "depth", "pace", "decisions", "vocabulary",
    "language", "address_form", "formats",
)
OPTIONAL_ORDER: tuple[str, ...] = (
    "focus", "reasoning", "altitude", "evidence", "certainty", "framing", "visuals")
NEVER_ASKED: frozenset[str] = frozenset({"access_needs"})

SLIDER_ANSWERS: dict[str, int] = {
    "low.clearly": 1, "low.a_bit": 2, "either": 3, "high.a_bit": 4, "high.clearly": 5}
NOT_SURE = "not_sure"
CONFIRMED = "confirmed"

SURVEY, INTERVIEW = "survey", "interview"
MODES: tuple[str, ...] = (SURVEY, INTERVIEW)
# Interview (owner decision e2c7245b): an answer is OLD after 3 months — one
# SQLite modifier, so the planner and its tests share one definition.
STALE_AFTER = "-3 months"
# Whose values are re-checked: the owner's own (owner, migrated = the owner's
# v1 manual values, about = survey/interview answers). self, import, agent and
# unknown count as filled and are never re-checked (plan §1 E4, known limit).
RECHECK_ORIGINS: frozenset[str] = frozenset({"owner", "migrated", "about"})
INTERVIEW_MAX_ITEMS = 8
INTERVIEW_MAX_RECHECKS_WITH_GAPS = 4

_STEMS: dict[str, dict[str, str]] = {
    "slider": {
        "en": "Think of the last message to {name} that felt right to them. "
              "Which version is closer?",
        "de": "Denken Sie an die letzte Nachricht an {name}, die sich für diese Person "
              "richtig angefühlt hat. Welche Version ist näher?",
    },
    "practical": {
        "en": "From what you know of {name}: what fits?",
        "de": "Nach dem, was Sie über {name} wissen: Was passt?",
    },
}

_STATUS = {"sent": "open", "answered": "answered", "revoked": "revoked"}


class SurveyAboutRefused(ValueError):
    """A refused session call; ``detail`` = ``{code, message, ...}``."""

    def __init__(self, code: str, message: str, status_code: int = 400, **extra: Any):
        super().__init__(message)
        self.status_code = status_code
        self.detail: dict[str, Any] = {"code": code, "message": message, **extra}


def _require_source(field: str, source: str) -> None:
    """How answers are saved: your_view or observed — never "They told me"
    (R3-D10). The one check for create, the start step and an answer."""
    if source not in SOURCES:
        raise SurveyAboutRefused("stated_not_allowed" if source == "stated" else "invalid_source",
                                 f"{field} is {' or '.join(SOURCES)} — this survey records your "
                                 "view of them, never what they said.")


def _stem(kind: str, lang: str, name: str) -> str:
    texts = _STEMS[kind]
    return texts.get(lang.split("-")[0].lower(), texts["en"]).replace("{name}", name)


def _items(include_optional: bool) -> list[str]:
    keys = list(ITEM_ORDER) + (list(OPTIONAL_ORDER) if include_optional else [])
    known = set(R.slider_keys()) | set(R.PRACTICAL_KEYS)
    return [k for k in keys if k in known and k not in NEVER_ASKED]


def _row(db, session_id: str) -> dict:
    row = db.fetchone("SELECT * FROM person_questionnaires WHERE id = ? AND token LIKE ?",
                      (str(session_id or ""), f"{TOKEN_PREFIX}%"))
    if not row:
        raise LookupError(f"Survey session not found: {session_id}")
    return dict(row)


def _load(row: dict) -> tuple[dict, dict]:
    try:
        q = json.loads(row.get("questions") or "{}")
    except (TypeError, ValueError):
        q = {}
    try:
        r = json.loads(row.get("responses") or "{}")
    except (TypeError, ValueError):
        r = {}
    return (q if isinstance(q, dict) else {}), (r if isinstance(r, dict) else {})


def _state_of(entry: dict | None) -> str:
    if not entry:
        return "pending"
    outcome = entry.get("outcome")
    if outcome == NOT_SURE:
        return "not_sure"
    if outcome == "outranked":
        return "outranked"
    if outcome == CONFIRMED:
        return "confirmed"
    return "answered"


def _mode(q: dict) -> str:
    return INTERVIEW if q.get("mode") == INTERVIEW else SURVEY


def mode_of(questions: str | None) -> str:
    """A stored session's mode from its ``questions`` JSON — the one reading
    (no ``mode`` = a survey). The mode value is also the word a reader shows
    (the person's timeline: "interview about them")."""
    return _mode(_load({"questions": questions})[0])


def _all_rows(db, person_id: str) -> dict[str, dict]:
    """The person's raw lens-'all' rows (the read :func:`answer` uses) — never
    select.merged_rows, so nothing here depends on the render policy (B4)."""
    return {r["key"]: dict(r) for r in db.fetchall(
        "SELECT key, value, source, confidence, writer, updated_at, confirmed_at "
        "FROM person_profile_values WHERE person_id = ? AND lens = 'all'", (person_id,))}


def _dropped(db, row: dict, q: dict, answers: dict) -> set[str]:
    """Interview (plan E9): a pending key whose value is now the person's own
    (origin self) drops out — the interview never asks over it."""
    if _mode(q) != INTERVIEW:
        return set()
    from okuro.peer.profile_v2.store import origin_of

    rows = _all_rows(db, row["person_id"])
    return {k for k in q.get("items") or [] if k not in answers and k in rows
            and origin_of(rows[k]["source"], rows[k]["writer"]) == "self"}


def _session(db, row: dict) -> dict[str, Any]:
    from okuro.peer.scope import render_held_out, scope
    from okuro.peer.stamps import iso_z

    q, r = _load(row)
    answers = r.get("answers") or {}
    gone = _dropped(db, row, q, answers)
    items = [k for k in q.get("items") or [] if k not in gone]
    states = {k: _state_of(answers.get(k)) for k in items}
    person = db.fetchone("SELECT display_name FROM persons WHERE id = ?", (row["person_id"],))
    try:
        person_scope = scope(row["person_id"], db=db)
    except LookupError:
        person_scope = "professional"
    return {
        "session_id": row["id"], "person_id": row["person_id"], "mode": _mode(q),
        "display_name": person["display_name"] if person else None,
        "scope": person_scope, "held_out": render_held_out(person_scope, "about"),
        "status": _STATUS.get(row["status"], row["status"]), "lang": row.get("lang") or "en",
        "source_default": q.get("source_default") or "your_view",
        "items_total": len(items), "answered": sum(1 for s in states.values() if s != "pending"),
        "item_states": states,
        "created_at": iso_z(row.get("created_at")), "finished_at": iso_z(row.get("answered_at")),
    }


def _item(db, row: dict, key: str) -> dict[str, Any]:
    from okuro.peer.profile_v2 import selfform as SF

    q, _ = _load(row)
    lang = row.get("lang") or "en"
    cat = SF.catalogue(lang)
    person = db.fetchone("SELECT display_name FROM persons WHERE id = ?", (row["person_id"],))
    name = (person or {}).get("display_name") or "them"
    if key in R.SLIDER_BY_KEY:
        sides = SF.sides_for(int(q.get("seed") or 0))
        tier = "optional" if key in OPTIONAL_ORDER else "core"
        step, kind = SF._slider_step(cat, key, tier, sides[key]), "slider"
    else:
        step, kind = SF._practical_step(cat, key), "practical"
    try:
        sender = SF.sender_for(None)
    except Exception:  # noqa: BLE001 — no owner name: the step reads generically
        sender = "you"
    return {"key": key, "kind": kind, "stem": _stem(kind, lang, name),
            "step": SF._fill(step, sender), "source_default": q.get("source_default") or "your_view",
            "recheck": _recheck_of(db, row, q, key)}


def _recheck_of(db, row: dict, q: dict, key: str) -> dict[str, Any] | None:
    """The value an interview item asks the owner to re-check — the snapshot
    frozen at create (plan E8), in the API's words — or None: a survey item,
    a gap, or a re-check key whose value was cleared since (it is asked as a
    gap now, plan E9)."""
    snap = (q.get("recheck") or {}).get(key) if _mode(q) == INTERVIEW else None
    if not snap or key not in _all_rows(db, row["person_id"]):
        return None
    from okuro.peer.profile_v2.store import origin_of
    from okuro.peer.stamps import iso_z

    return {"value": snap["value"], "source": snap["source"],
            "origin": origin_of(snap["source"], snap["writer"]),
            "set_at": iso_z(snap["updated_at"]), "confirmed_at": iso_z(snap["confirmed_at"])}


def _next_key(db, row: dict) -> str | None:
    q, r = _load(row)
    answers = r.get("answers") or {}
    gone = _dropped(db, row, q, answers)
    return next((k for k in q.get("items") or [] if k not in answers and k not in gone), None)


# ── the interview plan ───────────────────────────────────────────────────


def _not_sure_since(db, person_id: str, since: str) -> set[str]:
    """Keys answered "not sure" in any of the person's sessions (both modes)
    after ``since`` — the existing ``answers[key] = {outcome: not_sure, at}``
    markers (plan E6)."""
    out: set[str] = set()
    for rec in db.fetchall("SELECT responses FROM person_questionnaires WHERE person_id = ? "
                           "AND token LIKE ?", (person_id, f"{TOKEN_PREFIX}%")):
        _, r = _load(dict(rec))
        for key, entry in (r.get("answers") or {}).items():
            if isinstance(entry, dict) and entry.get("outcome") == NOT_SURE \
                    and str(entry.get("at") or "") > since:
                out.add(key)
    return out


def interview_plan(db, person_id: str, now: str) -> dict[str, Any]:
    """What an interview about ``person_id`` asks at ``now`` (a DB timestamp,
    'YYYY-MM-DD HH:MM:SS'). Pure: reads raw lens-'all' rows and the person's
    session rows, writes nothing (plan §1 E3–E7).

      re-check  a survey item key (core + optional, minus NEVER_ASKED) whose
                value is the owner's own (RECHECK_ORIGINS) and was last said
                true — coalesce(confirmed_at, updated_at) — before
                ``now`` − 3 months; oldest first
      gap       a core key with no value, in ITEM_ORDER (observable first);
                the optional keys only once every core key has a value
      skipped   a key answered "not sure" in the last 3 months
      cap       8 items, re-checks first; at most 4 re-checks while there
                are gaps

    Returns ``{"items": [...], "recheck": {key: snapshot}, "rechecks": n,
    "gaps": n}``; a snapshot is ``{value, source, writer, updated_at,
    confirmed_at}`` of the row as it is now (plan E8).
    """
    from okuro.peer.profile_v2.store import origin_of

    since = db.fetchone("SELECT datetime(?, ?) AS t", (now, STALE_AFTER))["t"]
    skipped = _not_sure_since(db, person_id, since)
    rows = {r["key"]: dict(r) for r in db.fetchall(
        "SELECT key, value, source, writer, updated_at, confirmed_at, "
        "datetime(coalesce(confirmed_at, updated_at)) AS said_at "
        "FROM person_profile_values WHERE person_id = ? AND lens = 'all'", (person_id,))}
    every = _items(True)
    order = {k: i for i, k in enumerate(every)}
    rechecks = sorted(
        (k for k in every if k in rows and k not in skipped
         and origin_of(rows[k]["source"], rows[k]["writer"]) in RECHECK_ORIGINS
         and rows[k]["said_at"] is not None and rows[k]["said_at"] < since),
        key=lambda k: (rows[k]["said_at"], order[k]))
    core = _items(False)
    missing = [k for k in core if k not in rows]
    if not missing:
        missing = [k for k in every if k not in core and k not in rows]
    gaps = [k for k in missing if k not in skipped]
    if gaps:
        picked = rechecks[:INTERVIEW_MAX_RECHECKS_WITH_GAPS]
        items = picked + gaps[:INTERVIEW_MAX_ITEMS - len(picked)]
    else:
        picked = rechecks[:INTERVIEW_MAX_ITEMS]
        items = picked
    snapshot = {k: {"value": json.loads(rows[k]["value"]), "source": rows[k]["source"],
                    "writer": rows[k]["writer"], "updated_at": rows[k]["updated_at"],
                    "confirmed_at": rows[k]["confirmed_at"]} for k in picked}
    return {"items": items, "recheck": snapshot, "rechecks": len(picked),
            "gaps": len(items) - len(picked)}


def _core_gap_left(db, person_id: str) -> bool:
    rows = _all_rows(db, person_id)
    return any(k not in rows for k in _items(False))


# ── the session ──────────────────────────────────────────────────────────


def session_create(person_id: str, *, mode: str = SURVEY, lang: str = "en",
                   source_default: str = "your_view", include_optional: bool = False,
                   sender: str | None = None) -> dict[str, Any]:
    """Open a session about ``person_id``. LookupError for a missing person;
    ValueError for an inactive one; 409 session_open when one is open (either
    mode — one open ``aboutform-`` session per person).

    ``mode`` interview: the items are :func:`interview_plan`'s (``include_optional``
    is ignored — the plan adds the optional keys once the core is set); 409
    nothing_to_ask, and no row written, when the plan is empty."""
    from okuro.db import get_db
    from okuro.peer.relations import require_active_person
    from okuro.peer.stamps import now_db

    db = get_db()
    if not db.fetchone("SELECT id FROM persons WHERE id = ?", (person_id,)):
        raise LookupError(f"Person not found: {person_id}")
    require_active_person(db, person_id)
    if mode not in MODES:
        raise SurveyAboutRefused("invalid_mode", f"mode is {' or '.join(MODES)}.")
    _require_source("source_default", source_default)
    if not isinstance(lang, str) or not R.LANGUAGE_PATTERN.fullmatch(lang):
        raise SurveyAboutRefused("invalid_lang", f"lang {lang!r} is not a language tag.")
    open_row = db.fetchone(
        "SELECT id FROM person_questionnaires WHERE person_id = ? AND token LIKE ? "
        "AND status = 'sent'", (person_id, f"{TOKEN_PREFIX}%"))
    if open_row:
        raise SurveyAboutRefused("session_open", "A survey about this person is open — "
                                 "resume it, or cancel it first.", 409,
                                 session_id=open_row["id"])
    questions: dict[str, Any] = {"kind": KIND, "version": VERSION, "mode": mode, "lang": lang,
                                 "source_default": source_default}
    if mode == INTERVIEW:
        now = now_db()
        plan = interview_plan(db, person_id, now)
        if not plan["items"]:
            raise SurveyAboutRefused("nothing_to_ask", "Nothing to ask right now: every answer "
                                     "is set and said true within the last 3 months.", 409)
        questions.update(items=plan["items"], recheck=plan["recheck"], planned_at=now)
    else:
        questions["items"] = _items(include_optional)
    questions["seed"] = secrets.randbelow(2**31)
    sid = f"{ROW_PREFIX}{secrets.token_hex(8)}"
    db.execute(
        """INSERT INTO person_questionnaires (id, person_id, token, questions, responses,
               status, sent_at, lang, sender)
           VALUES (?, ?, ?, ?, ?, 'sent', NULL, ?, ?)""",
        (sid, person_id, f"{TOKEN_PREFIX}{secrets.token_hex(16)}", json.dumps(questions),
         json.dumps({"answers": {}}), lang, sender))
    return session_get(sid)


def session_set_source(session_id: str, source_default: str) -> dict[str, Any]:
    """The interview's start step (polish 2026-11-23): how its answers are
    saved, chosen once after the session exists — the action creates it
    first, so "nothing to ask" never opens an empty dialog (plan U4). Only
    before the first answer or Still true (409 session_started; the per-item
    "Saved as" covers the rest); 409 session_closed on a closed session."""
    from okuro.db import get_db

    _require_source("source_default", source_default)
    db = get_db()
    row, q, _ = _open_row(db, session_id)
    q["source_default"] = source_default
    # Compare-and-set on "nothing saved yet": _save stamps started_at on the
    # session's first answer or confirm.
    cur = db.execute(
        "UPDATE person_questionnaires SET questions = ? WHERE id = ? AND status = 'sent' "
        "AND started_at IS NULL", (json.dumps(q, ensure_ascii=False), session_id))
    if cur.rowcount == 0:
        _open_row(db, session_id)          # closed meanwhile: session_closed
        raise SurveyAboutRefused("session_started", "Answers are already saved in this session: "
                                 "choose how one answer is saved on its question.", 409)
    return session_get(session_id)


def session_get(session_id: str) -> dict[str, Any]:
    from okuro.db import get_db

    db = get_db()
    return _session(db, _row(db, session_id))


def sessions_for(person_id: str, *, status: str | None = None) -> list[dict[str, Any]]:
    """The person's sessions, newest first; ``status`` open|answered|revoked."""
    from okuro.db import get_db

    db = get_db()
    if not db.fetchone("SELECT id FROM persons WHERE id = ?", (person_id,)):
        raise LookupError(f"Person not found: {person_id}")
    by_status = {v: k for k, v in _STATUS.items()}
    sql = "SELECT * FROM person_questionnaires WHERE person_id = ? AND token LIKE ?"
    params: list[Any] = [person_id, f"{TOKEN_PREFIX}%"]
    if status:
        if status not in by_status:
            raise SurveyAboutRefused("invalid_status", "status is open, answered or revoked.")
        sql += " AND status = ?"
        params.append(by_status[status])
    rows = db.fetchall(sql + " ORDER BY created_at DESC, rowid DESC", tuple(params))
    return [_session(db, dict(r)) for r in rows]


def next_item(session_id: str) -> dict[str, Any]:
    from okuro.db import get_db

    db = get_db()
    row = _row(db, session_id)
    s = _session(db, row)
    key = _next_key(db, row) if row["status"] == "sent" else None
    return {"item": _item(db, row, key) if key else None, "answered": s["answered"],
            "items_total": s["items_total"]}


def _value(key: str, answer: Any) -> Any:
    from okuro.peer.profile_v2.store import encode_value

    if key in R.SLIDER_BY_KEY:
        if answer not in SLIDER_ANSWERS:
            raise SurveyAboutRefused("invalid_answer", f"{key}: the answer is one of "
                                     f"{', '.join(SLIDER_ANSWERS)} or {NOT_SURE}.")
        return SLIDER_ANSWERS[answer]
    if key == "formats" and isinstance(answer, dict) and answer.get("required"):
        # The self-form never asks "required" (its importer: not_asked);
        # neither does the survey about them.
        raise SurveyAboutRefused("invalid_answer", "formats: \"required\" is not asked — "
                                 "send preferred and never only.")
    try:
        return encode_value(key, answer, "your_view", "all")
    except ValueError as exc:
        raise SurveyAboutRefused("invalid_answer", f"{key}: {exc}") from None


def _prior_of(current: dict | None) -> dict[str, Any] | None:
    """The row as it was before this session touched the key — everything a
    restore puts back, the owner's confirmed_at and the row's date included
    (plan K2, critique B3)."""
    if not current:
        return None
    return {"value": json.loads(current["value"]), "source": current["source"],
            "confidence": current["confidence"], "writer": current["writer"],
            "updated_at": current["updated_at"], "confirmed_at": current["confirmed_at"]}


def _restore_prior(db, person_id: str, key: str, before: dict | None, current: dict,
                   writer: str) -> None:
    """Take back what THIS session (``writer``) wrote for ``key``: the row it
    replaced comes back as it was — value, source, confidence, writer (with
    its history row, write_values), then its date and confirmed_at (a record
    kept before migration 274 has neither: the restore's own date stays) — or
    the key is cleared when it was empty."""
    from okuro.peer.profile_v2.store import DEFAULT_CONFIDENCE, Write, write_values

    restore = (Write(key, before["value"], before["source"], before["confidence"],
                     before["writer"]) if before else
               Write(key, None, current["source"], DEFAULT_CONFIDENCE[current["source"]], writer))
    write_values(person_id, "all", [restore], override=True)
    if before and "updated_at" in before:
        db.execute("UPDATE person_profile_values SET updated_at = ?, confirmed_at = ? "
                   "WHERE person_id = ? AND lens = 'all' AND key = ? AND writer IS ?",
                   (before["updated_at"], before.get("confirmed_at"), person_id, key,
                    before["writer"]))


def _undo_confirm(db, person_id: str, key: str, entry: dict | None) -> None:
    """Back after "Still true" (plan C3): the earlier confirmed_at comes back —
    only while the row still carries this session's confirm (compare-and-set),
    so a write since is never undone."""
    if not entry or entry.get("outcome") != CONFIRMED or not entry.get("confirmed_at"):
        return
    db.execute("UPDATE person_profile_values SET confirmed_at = ? WHERE person_id = ? "
               "AND lens = 'all' AND key = ? AND confirmed_at = ?",
               (entry.get("prior_confirmed_at"), person_id, key, entry["confirmed_at"]))


def _set_confirmed(c, person_id: str, key: str) -> str:
    """confirmed_at = now on the key's 'all' row (inside the caller's
    transaction); returns the stamp written."""
    c.execute("UPDATE person_profile_values SET confirmed_at = datetime('now') "
              "WHERE person_id = ? AND lens = 'all' AND key = ?", (person_id, key))
    return c.execute("SELECT confirmed_at FROM person_profile_values WHERE person_id = ? "
                     "AND lens = 'all' AND key = ?", (person_id, key)).fetchone()["confirmed_at"]


def _with_required(key: str, v: Any, current: dict | None) -> Any:
    """formats (plan X4, critique G7): the survey never asks ``required``, so
    an answer over a value that has one carries it over — minus any format
    the answer itself names as preferred or never (it cannot be both)."""
    if key != "formats" or not current or not isinstance(v, dict):
        return v
    try:
        old = json.loads(current["value"])
    except (TypeError, ValueError):
        return v
    named = set(v.get("preferred") or []) | set(v.get("never") or [])
    keep = [m for m in (old.get("required") or []) if m not in named] \
        if isinstance(old, dict) else []
    return {**v, "required": keep} if keep else v


def _save(db, session_id: str, row: dict, r: dict, answers: dict, prior: dict | None = None) -> None:
    first = row.get("started_at") is None
    body = {**r, "answers": answers}
    if prior is not None:
        body["prior"] = prior
    db.execute("UPDATE person_questionnaires SET responses = ?" +
               (", started_at = datetime('now')" if first else "") + " WHERE id = ?",
               (json.dumps(body, ensure_ascii=False), session_id))


def _open_row(db, session_id: str) -> tuple[dict, dict, dict]:
    row = _row(db, session_id)
    if row["status"] != "sent":
        raise SurveyAboutRefused("session_closed", "This survey is finished or cancelled.", 409)
    q, r = _load(row)
    return row, q, r


def answer(session_id: str, key: str, value: Any, *, source: str | None = None,
           replace: bool = False) -> dict[str, Any]:
    """Record one answer. ``outranked`` is a result, never an error: the
    stronger value stays and is returned beside the owner's answer.

    NO SILENT OVERWRITE (owner decision ed15516e): a value the owner set
    (origin owner or migrated) is never replaced by an answer here — the
    store refuses (owner_value_exists) and the answer is ``outranked`` with
    that code and both values ("Yours: X · Survey: Y · Replace yours?").
    ``replace`` is the owner's explicit yes: it lifts the owner's value at any
    rank, the owner's own earlier answer here under a stronger one, and an
    accepted import's trait at any rank ("From your import: X · Replace?",
    decision 92eeb79f; store.capture_refusal) — never the person's own value
    or a stronger value of another origin.

    INTERVIEW ("Changed", plan §3): the same rules. An answer equal to the
    owner's stored value (``unchanged``) counts as "Still true" — it sets
    confirmed_at and the outcome is ``confirmed`` (X3). A ``formats`` answer
    keeps the stored ``required`` (X4). Back after "Still true" first puts the
    earlier confirmed_at back (C3)."""
    from okuro.db import get_db
    from okuro.peer.profile_v2.store import (
        DEFAULT_CONFIDENCE, ProvenanceConflict, Write, origin_of, write_values)
    from okuro.peer.stamps import iso_z, now_db

    db = get_db()
    row, q, r = _open_row(db, session_id)
    if key not in (q.get("items") or []):
        raise SurveyAboutRefused("unknown_key", f"{key!r} is not an item of this survey.")
    source = source or q.get("source_default") or "your_view"
    _require_source("source", source)
    v = None if value == NOT_SURE else _value(key, value)
    pid = row["person_id"]
    answers = dict(r.get("answers") or {})
    _undo_confirm(db, pid, key, answers.get(key))
    entry: dict[str, Any] = {"answer": value, "source": source, "at": now_db()}
    outranked = None
    writer = f"about:{session_id}"
    current = _all_rows(db, pid).get(key)
    # What the key held BEFORE this session first touched it — so a "not sure"
    # on a re-answer can put it back (review m-5), never just clear it.
    prior = dict(r.get("prior") or {})
    if key not in prior and not (current and current["writer"] == writer):
        prior[key] = _prior_of(current)
    if value == NOT_SURE:
        entry["outcome"] = NOT_SURE
        # A re-answer (Back) of "not sure" takes back what THIS session wrote
        # for the key and restores the row the session replaced; a value from
        # anyone else stays.
        if current and current["writer"] == writer:
            _restore_prior(db, pid, key, prior.get(key), current, writer)
    else:
        v = _with_required(key, v, current)
        try:
            outcome = write_values(pid, "all", [Write(
                key, v, source, DEFAULT_CONFIDENCE[source], writer)],
                replace_owner=bool(replace))[key]
            entry["outcome"] = "unchanged" if outcome == "unchanged" else "written"
        except ProvenanceConflict as exc:
            existing = db.fetchone(
                "SELECT value, source, writer, updated_at FROM person_profile_values "
                "WHERE person_id = ? AND lens = 'all' AND key = ?", (pid, key))
            entry["outcome"] = "outranked"
            outranked = {"code": exc.detail["code"],
                         "existing_origin": origin_of(existing["source"], existing["writer"]),
                         "existing_source": existing["source"],
                         "existing_value": json.loads(existing["value"]),
                         "existing_at": iso_z(existing["updated_at"]),
                         "answer_value": v} if existing else None
        if entry["outcome"] == "unchanged" and _mode(q) == INTERVIEW and current \
                and origin_of(current["source"], current["writer"]) in RECHECK_ORIGINS:
            with db.write() as c:
                stamp = _set_confirmed(c, pid, key)
            entry.update(outcome=CONFIRMED, prior_confirmed_at=current["confirmed_at"],
                         confirmed_at=stamp)
    answers[key] = entry
    _save(db, session_id, row, r, answers, prior)
    nxt = next_item(session_id)
    return {"key": key, "outcome": entry["outcome"], "outranked": outranked,
            "next": nxt["item"], "answered": nxt["answered"], "items_total": nxt["items_total"]}


def confirm(session_id: str, key: str) -> dict[str, Any]:
    """"Still true" for an interview's re-check item (plan §2): the owner says
    the value is still right. Keeps the value and moves only its
    ``confirmed_at`` to now — no history row (the value did not change); the
    session row records it (``answers[key] = {outcome: confirmed, at,
    prior_confirmed_at, confirmed_at}``).

    COMPARE-AND-SET (C1, critique G4), in one write transaction: the row must
    still be the one the owner was shown — value, source, writer and
    updated_at equal to the snapshot frozen at create — or 409 value_changed
    with what is there now. A value the person wrote is never confirmed here
    (409 person_authored, C5). After "Changed" + Back, "Still true" first
    takes back this session's own write (the row it replaced comes back)."""
    from okuro.db import get_db
    from okuro.peer.profile_v2.store import origin_of
    from okuro.peer.stamps import iso_z, now_db

    db = get_db()
    row, q, r = _open_row(db, session_id)
    snap = (q.get("recheck") or {}).get(key) if _mode(q) == INTERVIEW else None
    if not snap:
        raise SurveyAboutRefused("not_a_recheck", f"{key!r} is not a value this interview "
                                 "re-checks.")
    pid = row["person_id"]
    writer = f"about:{session_id}"
    answers = dict(r.get("answers") or {})
    earlier = answers.get(key) or {}
    current = _all_rows(db, pid).get(key)
    before = (r.get("prior") or {}).get(key)
    # After "Changed" + Back: take this session's write back — only when what
    # it replaced IS the snapshot, so a refused confirm never undoes anything.
    if current and current["writer"] == writer and before and before.get("value") == snap["value"] \
            and all(before.get(f) == snap[f] for f in ("source", "writer", "updated_at")):
        _restore_prior(db, pid, key, before, current, writer)

    def _now_there(cur: dict | None) -> dict[str, Any] | None:
        return {"value": json.loads(cur["value"]), "source": cur["source"],
                "origin": origin_of(cur["source"], cur["writer"]),
                "at": iso_z(cur["updated_at"])} if cur else None

    with db.write() as c:
        cur = c.execute("SELECT value, source, writer, updated_at, confirmed_at "
                        "FROM person_profile_values WHERE person_id = ? AND lens = 'all' "
                        "AND key = ?", (pid, key)).fetchone()
        cur = dict(cur) if cur else None
        if cur and origin_of(cur["source"], cur["writer"]) == "self":
            raise SurveyAboutRefused("person_authored", "They wrote this themselves — it is "
                                     "theirs to confirm, not this interview's.", 409,
                                     current=_now_there(cur))
        same = cur is not None and json.loads(cur["value"]) == snap["value"] and all(
            cur[f] == snap[f] for f in ("source", "writer", "updated_at"))
        if not same:
            raise SurveyAboutRefused("value_changed", "This value changed since the interview "
                                     "started — answer it again.", 409, current=_now_there(cur))
        stamp = _set_confirmed(c, pid, key)
    prior_confirmed = (earlier.get("prior_confirmed_at") if earlier.get("outcome") == CONFIRMED
                       else cur["confirmed_at"])
    answers[key] = {"outcome": CONFIRMED, "at": now_db(), "prior_confirmed_at": prior_confirmed,
                    "confirmed_at": stamp}
    _save(db, session_id, row, r, answers)
    nxt = next_item(session_id)
    return {"key": key, "outcome": CONFIRMED, "outranked": None,
            "next": nxt["item"], "answered": nxt["answered"], "items_total": nxt["items_total"]}


def finish(session_id: str) -> dict[str, Any]:
    """Close the session (status answered) and the person's survey todo — in
    interview mode only when no core key is left empty (plan U1)."""
    from okuro.db import get_db
    from okuro.peer.people_triggers import close_survey_todo

    db = get_db()
    row, q, _ = _open_row(db, session_id)
    db.execute("UPDATE person_questionnaires SET status = 'answered', "
               "answered_at = datetime('now') WHERE id = ?", (session_id,))
    states = session_get(session_id)["item_states"].values()
    closed = False
    if _mode(q) == SURVEY or not _core_gap_left(db, row["person_id"]):
        closed = close_survey_todo(row["person_id"], reason=f"{_mode(q)} about them finished")
    return {"session": session_get(session_id),
            "written": sum(1 for s in states if s == "answered"),
            "confirmed": sum(1 for s in states if s == "confirmed"),
            "not_sure": sum(1 for s in states if s == "not_sure"),
            "outranked": sum(1 for s in states if s == "outranked"),
            "todo_closed": closed}


def cancel(session_id: str) -> dict[str, Any]:
    """Stop the session (status revoked). Answers already written stay — each
    is a dated value with its history row."""
    from okuro.db import get_db

    db = get_db()
    row = _row(db, session_id)
    if row["status"] != "sent":
        raise SurveyAboutRefused("session_closed", "This survey is finished or cancelled.", 409)
    db.execute("UPDATE person_questionnaires SET status = 'revoked' WHERE id = ?", (session_id,))
    return {"session_id": session_id, "status": "revoked"}


def revoke_open(db, person_id: str) -> int:
    """Revoke a person's open sessions (person_merge: M is no record any
    more). Runs inside the caller's transaction."""
    cur = db.conn.execute(
        "UPDATE person_questionnaires SET status = 'revoked' WHERE person_id = ? "
        "AND token LIKE ? AND status = 'sent'", (person_id, f"{TOKEN_PREFIX}%"))
    return cur.rowcount


__all__ = [
    "CONFIRMED", "INTERVIEW", "INTERVIEW_MAX_ITEMS", "INTERVIEW_MAX_RECHECKS_WITH_GAPS",
    "ITEM_ORDER", "KIND", "MODES", "NEVER_ASKED", "NOT_SURE", "OPTIONAL_ORDER",
    "RECHECK_ORIGINS", "ROW_PREFIX", "SLIDER_ANSWERS", "SOURCES", "STALE_AFTER", "SURVEY",
    "SurveyAboutRefused", "TOKEN_PREFIX", "answer", "cancel", "confirm", "finish",
    "interview_plan", "mode_of", "next_item", "revoke_open", "session_create", "session_get",
    "session_set_source", "sessions_for",
]
