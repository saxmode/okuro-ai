# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.person_imports — PEOPLE-PORT W2b: the owner imports a FIRST-PERSON
#   file or notes about a person; the local model reads it (extract_v2); the
#   owner picks items; each becomes a pending proposal in the existing To-confirm
#   queue (person_sources applied=0, source_ref imp:<id>). Metadata and short
#   evidence quotes are kept in person_imports, never the text.
# index: constants | ImportRefused | drafts | one check per person | dry_run |
#   propose | record_replaced / replaced_rows / reap_withdrawn | list_imports |
#   delete_import | import_view | mark_undone
# AGENT_HEADER_END -->
"""File / notes import into "To confirm" (owner decisions 87f6c559, ed15516e).

FIRST-PERSON ONLY. The material is the owner's own notes, or something the
person wrote and sent. ``collected_from`` (person | owner) is the owner's
ATTESTATION of that — stored, shown, never verified. A web reference is
refused: a URL as the file name, or notes that are nothing but URLs. Only
.eml, .pdf, .txt and .md files are read (v1 parity).

TWO STEPS, NO TEXT KEPT.
  1. :func:`dry_run` reads the material on the LOCAL model (extract_v2 — 503
     ``local_model_unavailable`` when it is down, 503 ``local_model_busy``
     when it is busy with other work; nothing sent anywhere) and
     returns a DRAFT: facts and traits with ids (f1…, t1…), each with its
     evidence quote and what governs that field now. Nothing is written; the
     draft lives in this process's memory for :data:`DRAFT_TTL_S` (the owner
     session's 15 minutes), holding items and quotes, never the text. ONE
     worker: the orchestrator serves this from one process; a second worker
     or a restart answers 410 draft_expired (re-run the check). Erasing the
     person drops their drafts (:func:`drop_drafts`), and a read that ends
     after the person is gone keeps nothing (404).
     ONE RUNNING CHECK PER PERSON: while a read for a person runs, another
     dry run for them is 409 ``check_in_progress`` with ``started_at``
     (:func:`_claim_check`); when it ends, its draft is its result as usual.
  2. :func:`propose` takes the draft id and the item ids the owner selected,
     and writes ONE person_imports row plus one pending proposal per item:
       fact   field_path cognitive.<profession|function|seniority>,
              source_type eml|pdf|notes (the file's), confidence 0.6 (≤ T1 0.7)
       trait  field_path profile_v2.<key>, lens_key = the draft's lens,
              source_type inferred (T0, 0.3, proposal-only)
     writer = the owner session (require_owner(request).writer). A value the
     owner already rejected for that field is not proposed again.

ACCEPT happens in the queue (sources.apply_proposal_cluster): a fact lands in
the record under the import rule; a trait is written to the v2 store as
your_view by writer ``import:<id>`` — origin ``import`` (rendered since
2026-11-21, peer.scope) — and never silently over a value the owner or the
person set (409 owner_value_exists / person_authored).

OWNER LEVEL. Imports, items and quotes are served only under
/api/people-ng/owner/* with the owner session. An agent lists only its own
proposals and a count (mcp person_sources_list), so an import's rows are a
number to it. Never stored in okuro's ``files`` store: file tools are
agent-readable (memory 4268d0c7).
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any

ID_PREFIX = "imp_"                    # + 12 hex: store.IMPORT_WRITER_RE names it
DRAFT_PREFIX = "drf_"
DRAFT_TTL_S = 15 * 60                 # the owner session's TTL
DRAFT_MAX = 64                        # drafts held at once (oldest dropped)
CHECK_STALE_S = 600                   # a claim this old is a dead check's (extract_v2: 330 s)
MAX_BYTES = 10_000_000                # v1 parity
KINDS: tuple[str, ...] = ("file", "notes")
COLLECTED_FROM: tuple[str, ...] = ("person", "owner")
# The file types read, and the ledger type their facts carry.
FILE_TYPES: dict[str, str] = {".eml": "eml", ".pdf": "pdf", ".txt": "notes", ".md": "notes"}
FACT_CONFIDENCE = 0.6                 # clamped to the T1 cap (0.7)
TRAIT_SOURCE_TYPE = "inferred"        # T0 0.3, proposal-only
TRAIT_CONFIDENCE = 0.3
ATTESTATION = ("collected_from is your statement of where the material came from — the "
               "person wrote and sent it, or these are your own notes. okuro stores it and "
               "does not check it.")

_URL_LINE = re.compile(r"^\s*(?:<?(?:https?://|www\.)\S+>?)\s*$", re.IGNORECASE)


class ImportRefused(ValueError):
    """A refused import call; ``detail`` = ``{code, message, ...}``."""

    def __init__(self, code: str, message: str, status_code: int = 400, **extra: Any):
        super().__init__(message)
        self.status_code = status_code
        self.detail: dict[str, Any] = {"code": code, "message": message, **extra}


# ── drafts (in memory, never persisted) ─────────────────────────────────

_drafts: dict[str, dict[str, Any]] = {}
_drafts_lock = threading.Lock()


def _now() -> float:
    return time.time()


def _purge(now: float) -> None:
    for k in [k for k, d in _drafts.items() if d["expires"] <= now]:
        _drafts.pop(k, None)
    while len(_drafts) > DRAFT_MAX:
        _drafts.pop(min(_drafts, key=lambda k: _drafts[k]["expires"]), None)


# ── one running check per person (lead, frontend cross-check 20b5f2f7) ─

_checks: dict[str, tuple[str, float]] = {}    # person_id -> (token, started epoch)


def _claim_check(person_id: str) -> str:
    """Claim the person's one running check, or refuse 409 check_in_progress.

    The browser may stop waiting while the server's read goes on, so a
    second Check for the same person is okuro's own conflict: refused here,
    before the gateway (which would answer it busy — 503 local_model_busy),
    with when the running one started. A claim older than
    :data:`CHECK_STALE_S` (past extract_v2's own timeout) is a dead check's
    and is taken over.
    """
    now = _now()
    token = secrets.token_hex(8)
    with _drafts_lock:
        held = _checks.get(person_id)
        if held is not None and now - held[1] < CHECK_STALE_S:
            raise ImportRefused("check_in_progress",
                                "A check of material for this person is still running. "
                                "Check again when it has finished.", 409,
                                started_at=_iso(held[1]))
        _checks[person_id] = (token, now)
    return token


def _release_check(person_id: str, token: str) -> None:
    """Free the claim — only this check's own (a taken-over claim is not)."""
    with _drafts_lock:
        held = _checks.get(person_id)
        if held is not None and held[0] == token:
            del _checks[person_id]


def _iso(epoch: float) -> str:
    from datetime import datetime, timezone

    from okuro.peer.stamps import DB_FMT, iso_z

    return iso_z(datetime.fromtimestamp(epoch, tz=timezone.utc).strftime(DB_FMT))


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_web_ref(text: str) -> bool:
    """Notes that are nothing but URLs: a web page, not first-person material."""
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    return bool(lines) and all(_URL_LINE.match(ln) for ln in lines)


def _owner_session(writer: str | None) -> bool:
    """The live write credential: the owner session's writer, read by
    store.origin_of — never a legacy channel label (owner_side, review m-4)."""
    from okuro.peer.profile_v2.store import origin_of

    return origin_of(None, (writer or "").strip()) == "owner"


def _person(db, person_id: str) -> None:
    from okuro.peer.sources import _require_active

    _require_active(person_id)


# ── step 1: dry run ─────────────────────────────────────────────────────


def dry_run(person_id: str, *, kind: str, collected_from: str, text: str | None = None,
            filename: str | None = None, data: bytes | None = None,
            lens: str | None = None) -> dict[str, Any]:
    """Read the material on the local model and return a draft. Writes nothing.

    LookupError: no such person or hat. PersonInactive (409). ImportRefused:
    invalid_kind · invalid_collected_from · text_required · file_required ·
    web_ref_refused · unsupported_file_type (415) · file_too_large (413) ·
    no_text (422) · check_in_progress (409, ``started_at``). LookupError /
    PersonInactive also when the person was erased or merged while the model
    read: the draft is dropped. LocalModelBusy / LocalModelUnavailable (503).
    """
    from okuro.db import get_db
    from okuro.peer.extract import extract_text_from_bytes, extract_v2
    from okuro.peer.profile_v2.store import hat_lens
    from okuro.peer.sources import _WEB_REF, _current, _current_v2, field_label

    db = get_db()
    _person(db, person_id)
    lens = hat_lens(db, person_id, lens)
    if kind not in KINDS:
        raise ImportRefused("invalid_kind", f"kind is {' or '.join(KINDS)}.")
    if collected_from not in COLLECTED_FROM:
        raise ImportRefused("invalid_collected_from",
                            "collected_from is person (they wrote and sent it) or owner (your "
                            "own notes). Material about them from anyone else is not imported.")
    if kind == "file":
        if not filename or data is None:
            raise ImportRefused("file_required", "A file import needs the file.")
        if _WEB_REF.match(filename):
            raise ImportRefused("web_ref_refused", "That names a web page. An import takes "
                                "material the person wrote or your own notes, never a page.")
        source_type = FILE_TYPES.get(Path(filename).suffix.lower())
        if source_type is None:
            raise ImportRefused("unsupported_file_type",
                                f"Only {', '.join(sorted(FILE_TYPES))} files are read.", 415)
        if len(data) > MAX_BYTES:
            raise ImportRefused("file_too_large", "The file is larger than 10 MB.", 413)
        body, _ = extract_text_from_bytes(filename, data)
        sha = _sha256(data)
    else:
        if filename:
            raise ImportRefused("invalid_kind", "Notes take text, not a file.")
        if not isinstance(text, str) or not text.strip():
            raise ImportRefused("text_required", "Paste the notes to import.")
        body, source_type, sha = text, "notes", _sha256(text.encode("utf-8"))
    if _is_web_ref(body):
        raise ImportRefused("web_ref_refused", "That is a web address. An import takes material "
                            "the person wrote or your own notes, never a web page.")
    if not body.strip():
        raise ImportRefused("no_text", "No text could be read from the file.", 422)

    token = _claim_check(person_id)
    try:
        ext = extract_v2(body)
        facts = [{"id": f"f{i}", "field_path": f["field_path"],
                  "field_label": field_label(f["field_path"]), "value": f["value"],
                  "evidence": f["evidence"], "current": _current(db, person_id, f["field_path"])}
                 for i, f in enumerate(ext["facts"], 1)]
        traits = [{"id": f"t{i}", "key": t["key"], "lens": lens,
                   "kind": "slider" if _is_slider(t["key"]) else "practical",
                   "value": t["value"], "evidence": t["evidence"],
                   "current": _current_v2(db, person_id, t["key"], lens)}
                  for i, t in enumerate(ext["traits"], 1)]
        now = _now()
        draft_id = f"{DRAFT_PREFIX}{secrets.token_hex(8)}"
        draft = {"person_id": person_id, "kind": kind,
                 "filename": filename if kind == "file" else None, "sha256": sha,
                 "source_type": source_type, "collected_from": collected_from, "lens": lens,
                 "extractor": {"provider": ext["provider"], "model": ext["model"]},
                 "facts": facts, "traits": traits, "expires": now + DRAFT_TTL_S}
        with _drafts_lock:
            # eb2fe4d8: an erase that committed while the model read leaves no
            # draft. Checked under the lock person_erase's drop_drafts takes
            # after its commit, so an erase can never slip between the two.
            _person(db, person_id)
            _purge(now)
            _drafts[draft_id] = draft
        return {"draft_id": draft_id, "expires_at": _iso(draft["expires"]),
                "person_id": person_id, "kind": kind, "filename": draft["filename"], "sha256": sha,
                "source_type": source_type, "collected_from": collected_from, "lens": lens,
                "extractor": draft["extractor"], "truncated": ext["truncated"],
                "chars_read": ext["chars_read"], "facts": facts, "traits": traits,
                "refused": ext["refused"], "attestation": ATTESTATION}
    finally:
        _release_check(person_id, token)


def _is_slider(key: str) -> bool:
    from okuro.peer.profile_v2 import registry as R

    return key in R.SLIDER_BY_KEY


# ── step 2: propose ─────────────────────────────────────────────────────


def _take(draft_id: str, person_id: str) -> dict[str, Any]:
    now = _now()
    with _drafts_lock:
        _purge(now)
        d = _drafts.get(str(draft_id or ""))
    if d is None:
        raise ImportRefused("draft_expired", "This check expired or is unknown — run the "
                            "check again.", 410)
    if d["person_id"] != person_id:
        raise ImportRefused("draft_person_mismatch", "This check was made for another person.",
                            409)
    return d


def propose(person_id: str, draft_id: str, item_ids: list[str], *,
            writer: str | None) -> dict[str, Any]:
    """Write the import row and one pending proposal per selected item.

    ImportRefused: draft_expired (410) · draft_person_mismatch (409) ·
    owner_only (403: the writer is not the owner session) · nothing_selected
    · unknown_item · nothing_to_propose (409: every item was rejected
    before). Returns ``{import, proposals, skipped}``.
    """
    from okuro.db import get_db
    from okuro.peer.sources import (
        IMPORT_REF_PREFIX, V2_BUCKET, record_proposal, rejected_before)

    if not _owner_session(writer):
        raise ImportRefused("owner_only", "Only the owner imports material about a person.", 403)
    db = get_db()
    _person(db, person_id)
    d = _take(draft_id, person_id)
    wanted = list(dict.fromkeys(str(i) for i in (item_ids or [])))
    if not wanted:
        raise ImportRefused("nothing_selected", "Select at least one item to propose.")
    items = {it["id"]: it for it in (*d["facts"], *d["traits"])}
    unknown = [i for i in wanted if i not in items]
    if unknown:
        raise ImportRefused("unknown_item", f"Not an item of this check: {', '.join(unknown)}.",
                            unknown=unknown)

    plan: list[tuple[dict, str, Any, str | None]] = []
    skipped: list[dict[str, str]] = []
    for iid in wanted:
        it = items[iid]
        if iid.startswith("f"):
            field, lens_key = it["field_path"], None
        else:
            field, lens_key = f"{V2_BUCKET}.{it['key']}", d["lens"]
        if rejected_before(db, person_id, field, it["value"], lens_key):
            skipped.append({"item": iid, "reason": "rejected_before"})
            continue
        plan.append((it, field, it["value"], lens_key))
    if not plan:
        raise ImportRefused("nothing_to_propose", "You rejected every selected value before; "
                            "nothing was written.", 409, skipped=skipped)

    imp_id = f"{ID_PREFIX}{secrets.token_hex(6)}"
    ref = f"{IMPORT_REF_PREFIX}{imp_id}"
    evidence: list[dict[str, Any]] = []
    proposals: list[dict[str, Any]] = []
    with db.write():
        db.execute(
            """INSERT INTO person_imports (id, person_id, kind, filename, sha256, source_type,
                   collected_from, lens, evidence, extractor_provider, extractor_model, writer)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, '[]', ?, ?, ?)""",
            (imp_id, person_id, d["kind"], d["filename"], d["sha256"], d["source_type"],
             d["collected_from"], d["lens"], d["extractor"]["provider"],
             d["extractor"]["model"], writer))
        for it, field, value, lens_key in plan:
            fact = it["id"].startswith("f")
            sid = record_proposal(
                db, person_id, field, value,
                source_type=d["source_type"] if fact else TRAIT_SOURCE_TYPE,
                source_ref=ref, confidence=FACT_CONFIDENCE if fact else TRAIT_CONFIDENCE,
                writer=writer, lens_key=lens_key)
            evidence.append({"item": it["id"], "kind": "fact" if fact else "trait",
                             "field": field, "lens": lens_key, "source_id": sid,
                             "quote": it.get("evidence")})
            proposals.append({"item": it["id"], "source_id": sid, "field_path": field,
                              "lens_key": lens_key})
        db.execute("UPDATE person_imports SET evidence = ? WHERE id = ?",
                   (json.dumps(evidence, ensure_ascii=False), imp_id))
    with _drafts_lock:
        _drafts.pop(str(draft_id), None)
    return {"import": import_view(db, db.fetchone(
                "SELECT * FROM person_imports WHERE id = ?", (imp_id,))),
            "proposals": proposals, "skipped": skipped}


# ── reads + delete ──────────────────────────────────────────────────────


def _state(row: Any, item: dict) -> str:
    if item.get("undone_at"):
        return "undone"
    if row is None:
        return "withdrawn"
    if row["rejected_at"]:
        return "rejected"
    if row["superseded_by"] or row["applied"]:
        return "accepted"
    return "pending"


ITEM_STATES: tuple[str, ...] = ("pending", "accepted", "rejected", "withdrawn", "undone")


# Item keys kept for Remove and never served: ``replaced`` is the v2 row an
# accepted trait wrote over (delta review 2 DD1, ruling A).
_INTERNAL_ITEM_KEYS = frozenset({"replaced"})
# What a WITHDRAWN row keeps per item — what Remove needs, no personal
# content (delta review 2 DD2 b): the quote goes (served as null).
_WITHDRAWN_ITEM_KEYS = ("item", "kind", "field", "lens", "source_id", "undone_at", "replaced")


def _items(row: Any) -> list[dict[str, Any]]:
    try:
        items = json.loads(row["evidence"] or "[]")
    except (TypeError, json.JSONDecodeError):
        items = []
    return items if isinstance(items, list) else []


def record_replaced(db, import_id: str, source_id: str, row: dict[str, Any]) -> None:
    """Keep the v2 row an accepted import trait wrote over on its item, so
    Remove restores it (delta review 2 DD1, ruling A). Inside the caller's
    transaction."""
    imp = db.fetchone("SELECT evidence FROM person_imports WHERE id = ?", (import_id,))
    if not imp:
        return
    items = _items(imp)
    for it in items:
        if it.get("source_id") == source_id:
            it["replaced"] = dict(row)
    db.execute("UPDATE person_imports SET evidence = ? WHERE id = ?",
               (json.dumps(items, ensure_ascii=False), import_id))


def replaced_rows(db, import_id: str) -> dict[tuple[str, str], dict[str, Any]]:
    """``{(key, lens): replaced row}`` for the import's accepted traits."""
    imp = db.fetchone("SELECT evidence FROM person_imports WHERE id = ?", (import_id,))
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for it in _items(imp) if imp else []:
        if it.get("replaced") and str(it.get("field", "")).startswith("profile_v2."):
            out[(it["field"].partition(".")[2], it.get("lens") or "all")] = it["replaced"]
    return out


def reap_withdrawn(db, *, person_id: str | None = None,
                   import_id: str | None = None) -> list[str]:
    """Delete every WITHDRAWN import (of ``person_id``, or just ``import_id``)
    that has nothing left to undo (D9). Called wherever :func:`undoable` can
    drop (delta review 2 DD2): Remove (:func:`mark_undone`, after its
    deletes), a write over an import's value (store.write_values) and a merge.
    Inside the caller's transaction. Returns the ids deleted."""
    if import_id is not None:
        rows = db.fetchall("SELECT id FROM person_imports WHERE id = ? AND "
                           "withdrawn_at IS NOT NULL", (import_id,))
    else:
        rows = db.fetchall("SELECT id FROM person_imports WHERE person_id = ? AND "
                           "withdrawn_at IS NOT NULL", (person_id,))
    gone = [r["id"] for r in rows if not undoable(db, r["id"])]
    for iid in gone:
        db.execute("DELETE FROM person_imports WHERE id = ?", (iid,))
    return gone


def undoable(db, import_id: str) -> int:
    """How many of the import's ACCEPTED effects are still live — what Remove
    (DELETE /api/people/{id}/sources, imp:<id>) would undo: v2 values whose
    current writer is ``import:<id>`` + applied fact copies under ``imp:<id>``."""
    from okuro.peer.profile_v2.store import IMPORT_WRITER_PREFIX
    from okuro.peer.sources import IMPORT_REF_PREFIX

    v2 = db.fetchone("SELECT COUNT(*) AS n FROM person_profile_values WHERE writer = ?",
                     (f"{IMPORT_WRITER_PREFIX}{import_id}",))["n"]
    facts = db.fetchone("SELECT COUNT(*) AS n FROM person_sources WHERE source_ref = ? "
                        "AND applied = 1", (f"{IMPORT_REF_PREFIX}{import_id}",))["n"]
    return int(v2) + int(facts)


def import_view(db, row: Any) -> dict[str, Any]:
    """The Import shape (owner level): metadata, ``status`` (active ·
    withdrawn), the items with their quote and state (pending · accepted ·
    rejected · withdrawn · undone), counts, and ``undoable`` (live accepted
    effects Remove would undo)."""
    from okuro.peer.stamps import iso_z

    try:
        items = json.loads(row["evidence"] or "[]")
    except (TypeError, json.JSONDecodeError):
        items = []
    ids = [i.get("source_id") for i in items if i.get("source_id")]
    rows = {}
    if ids:
        marks = ", ".join("?" for _ in ids)
        rows = {r["id"]: r for r in db.fetchall(
            f"SELECT id, applied, superseded_by, rejected_at FROM person_sources "
            f"WHERE id IN ({marks})", tuple(ids))}
    out_items = [{**{k: v for k, v in i.items() if k not in _INTERNAL_ITEM_KEYS},
                  "state": _state(rows.get(i.get("source_id")), i)} for i in items]
    counts = {s: sum(1 for i in out_items if i["state"] == s) for s in ITEM_STATES}
    return {"id": row["id"], "person_id": row["person_id"], "kind": row["kind"],
            "filename": row["filename"], "sha256": row["sha256"] or None,  # "" once withdrawn
            "source_type": row["source_type"], "collected_from": row["collected_from"],
            "lens": row["lens"],
            "extractor": {"provider": row["extractor_provider"], "model": row["extractor_model"]},
            "writer": row["writer"], "created_at": iso_z(row["created_at"]),
            "status": "withdrawn" if row["withdrawn_at"] else "active",
            "withdrawn_at": iso_z(row["withdrawn_at"]),
            "items": out_items, "counts": counts, "undoable": undoable(db, row["id"])}


def list_imports(person_id: str) -> list[dict[str, Any]]:
    """The person's imports, newest first: every active one, and a withdrawn
    one while it still has accepted effects to undo. LookupError for no such
    person."""
    from okuro.db import get_db

    db = get_db()
    if not db.fetchone("SELECT id FROM persons WHERE id = ?", (person_id,)):
        raise LookupError(f"Person not found: {person_id}")
    views = [import_view(db, r) for r in db.fetchall(
        "SELECT * FROM person_imports WHERE person_id = ? ORDER BY created_at DESC, rowid DESC",
        (person_id,))]
    return [v for v in views if v["status"] == "active" or v["undoable"] > 0]


def delete_import(import_id: str, *, writer: str | None, purge: bool = False) -> dict[str, Any]:
    """WITHDRAW an import: its PENDING proposals go; what the owner accepted
    stays (a value with its history, a fact with its ledger row); a rejected
    value stays a tombstone, so it is never proposed again.

    IDENTITY (lead, class rule): while the import still has accepted effects
    (:func:`undoable`), the row stays — marked ``withdrawn_at`` — so Remove
    (DELETE /api/people/{id}/sources, imp:<id>) can still undo them. With
    nothing accepted left, the row is deleted.

    MINIMISED AT WITHDRAW (delta review 2 DD2 b, class): the kept row holds
    no personal content — no file name, no hash, no quotes; only what Remove
    needs (ids, writer, item refs, a replaced value to restore). So whichever
    path later lowers ``undoable``, nothing personal is stranded.

    PURGE IS AN EXPLICIT INTENT (DD2 c + frontend delta review m-d1): only
    ``purge`` deletes a record that still has something to undo — a
    withdrawn one, or an active one (its pending proposals are withdrawn in
    the same step). What was accepted stays as it is; its undo ends with the
    row. A plain call on a WITHDRAWN import is 409 ``already_withdrawn`` (a
    stale Withdraw from another tab never ends Undo).

    ``outcome`` (the frontend's field, frozen): ``withdrawn`` (row kept,
    minimised) · ``deleted_nothing_left`` (a withdraw with nothing accepted:
    the row goes) · ``purged``.
    LookupError: no such import; ImportRefused 409 already_withdrawn."""
    from okuro.db import get_db
    from okuro.peer.sources import IMPORT_REF_PREFIX

    if not _owner_session(writer):
        raise ImportRefused("owner_only", "Only the owner deletes an import.", 403)
    db = get_db()
    row = db.fetchone("SELECT id, person_id, withdrawn_at FROM person_imports WHERE id = ?",
                      (str(import_id or ""),))
    if not row:
        raise LookupError(f"Import not found: {import_id}")
    ref = f"{IMPORT_REF_PREFIX}{row['id']}"
    if row["withdrawn_at"] and not purge:
        raise ImportRefused("already_withdrawn", "This import is already withdrawn. Remove "
                            "undoes what you accepted from it; to delete its record for good, "
                            "ask for a purge.", 409)
    with db.write():
        withdrawn = db.execute(
            "DELETE FROM person_sources WHERE source_ref = ? AND applied = 0 "
            "AND superseded_by IS NULL AND rejected_at IS NULL", (ref,)).rowcount
        kept = _kept(db, ref)
        live = undoable(db, row["id"])
        if purge:
            db.execute("DELETE FROM person_imports WHERE id = ?", (row["id"],))
            outcome = "purged"
        elif live:
            outcome = "withdrawn"
            full = db.fetchone("SELECT evidence FROM person_imports WHERE id = ?", (row["id"],))
            items = [{**{k: it[k] for k in _WITHDRAWN_ITEM_KEYS if k in it}, "quote": None}
                     for it in _items(full)]
            db.execute("UPDATE person_imports SET withdrawn_at = datetime('now'), "
                       "filename = NULL, sha256 = '', evidence = ? WHERE id = ?",
                       (json.dumps(items, ensure_ascii=False), row["id"]))
        else:
            db.execute("DELETE FROM person_imports WHERE id = ?", (row["id"],))
            outcome = "deleted_nothing_left"
    return {"id": row["id"], "person_id": row["person_id"], "outcome": outcome,
            "deleted": outcome != "withdrawn", "proposals_withdrawn": withdrawn,
            "undoable": live, "kept": kept}


def _kept(db, ref: str) -> dict[str, int]:
    """The import's own decided proposals (not a fact's applied copy)."""
    k = db.fetchone(
        "SELECT SUM(CASE WHEN rejected_at IS NOT NULL THEN 1 ELSE 0 END) AS rejected, "
        "SUM(CASE WHEN rejected_at IS NULL THEN 1 ELSE 0 END) AS accepted "
        "FROM person_sources WHERE source_ref = ? AND applied = 0", (ref,))
    return {"accepted": int(k["accepted"] or 0), "rejected": int(k["rejected"] or 0)}


def mark_undone(db, import_id: str, *, source_ids: set[str], fields: set[tuple[str, str]]) -> None:
    """Remove's bookkeeping (inside the caller's transaction, AFTER its deletes
    — delta review 2 DD2 a): items whose fact rows (``source_ids``) or v2
    values (``(field, lens)``) Remove just undid read ``undone``; a withdrawn
    import with nothing accepted left is deleted (:func:`reap_withdrawn`)."""
    row = db.fetchone("SELECT evidence, withdrawn_at FROM person_imports WHERE id = ?",
                      (import_id,))
    if not row:
        return
    items = _items(row)
    changed = False
    for it in items:
        if it.get("undone_at"):
            continue
        if it.get("source_id") in source_ids or (it.get("field"), it.get("lens") or "all") in fields:
            from okuro.peer.stamps import now_db

            it["undone_at"] = now_db()
            changed = True
    if changed:
        db.execute("UPDATE person_imports SET evidence = ? WHERE id = ?",
                   (json.dumps(items, ensure_ascii=False), import_id))
    reap_withdrawn(db, import_id=import_id)


def drop_drafts(person_id: str) -> int:
    """Forget every draft for ``person_id`` (person_erase calls it: a draft
    holds quotes about the person). Returns how many were dropped."""
    with _drafts_lock:
        gone = [k for k, d in _drafts.items() if d["person_id"] == person_id]
        for k in gone:
            _drafts.pop(k, None)
    return len(gone)


def _reset_drafts() -> None:
    """Tests only: forget every draft and every running check."""
    with _drafts_lock:
        _drafts.clear()
        _checks.clear()


__all__ = [
    "ATTESTATION", "CHECK_STALE_S", "COLLECTED_FROM", "DRAFT_TTL_S", "FILE_TYPES", "ID_PREFIX", "ImportRefused",
    "ITEM_STATES", "KINDS", "delete_import", "drop_drafts", "dry_run", "import_view",
    "list_imports", "mark_undone", "propose", "reap_withdrawn", "record_replaced",
    "replaced_rows", "undoable",
]
