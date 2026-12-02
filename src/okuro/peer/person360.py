# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: PEOPLE-NG read models — profile summary, the owner's person 360
#   (Owner360), profile counts, history, last touch, role map, export.
#   Read-only, UI-bound, NEVER LLM-bound.
# index:
#   def profile_summary (v1, channel_resolve) | def profile_counts
#   def last_touch | def history
#   def person_360 (+ _timeline, _facts, _in_short, _to_confirm)
#   def role_map
#   def person_export
# AGENT_HEADER_END -->
"""Read models over the people tables (plan v2 §3, frozen shapes v1 §5.3).

``person_360`` is the OWNER's model (Owner360 without its ``level`` key): a
read-only union over every table about the person, the legacy
connections/engagements, the history and the timeline. The agent level is
peer.agent_view's projection, served on the agent routes; the owner routes
(orchestrator.api.people_owner) serve this model behind the owner session.
``role_map`` is the owner-centred map. NOTHING in this module may be handed
to a model — the firewall (``cognitive_profile_for_llm`` /
``profile_ops_for_llm``) is the only LLM read path (C0 finding 7).

COUNTS ARE PROFILE v2 (contract r2 U-P0): what is set, by whom
(``store.origin_of``) and how much of it the render hold-out keeps out.
``profile_summary`` is the v1 count channel_resolve still reads.

MERGED DUPLICATES. A merge writes a history row on the kept record
(persons.person_ids — the one "person = K + merged Ms" rule); the history,
the timeline and the interim export union the merged
persons' rows, so nothing about the person is lost from view.
"""

from __future__ import annotations

import json
from typing import Any

from okuro.peer.survey_intake import token_instrument

UNCONFIRMED_BELOW = 0.6
_TIMELINE_LIMIT = 200
# Timeline title per questionnaire instrument: a self-form or a blind check
# is not a "survey", and the fill-time readers already tell them apart. A
# session about them is named by its MODE (survey_about.mode_of): "survey
# about them" or "interview about them", kind survey_about | interview_about.
_INSTRUMENT_TITLES = {"survey": "survey", "selfform": "self-form", "blind_check": "blind check"}


def profile_summary(person_id: str) -> dict[str, Any]:
    """{observed_axes, total_axes, unconfirmed} over the prompt axes.

    An axis is unconfirmed when its confidence is below 0.6 (a prior); a
    person with no projection at all has every axis unconfirmed.
    """
    from okuro.peer.cognitive_profile import SLIDER_NAMES, cognitive_profile_for_llm, prompt_axes

    axes = list(prompt_axes({axis: True for axis in SLIDER_NAMES}))
    proj = cognitive_profile_for_llm(person_id)
    if not proj:
        return {"observed_axes": 0, "total_axes": len(axes), "unconfirmed": sorted(axes)}
    conf = proj.get("slider_confidence") or {}
    low = sorted(a for a in axes if isinstance(conf.get(a), (int, float)) and conf[a] < UNCONFIRMED_BELOW)
    return {"observed_axes": len(axes) - len(low), "total_axes": len(axes), "unconfirmed": low}


def normalize_tags(raw: Any) -> list[str]:
    """persons.tags as a flat list of strings, whatever shape the row holds.

    Measured shapes (R5 "tags mixed format", live check D2): a JSON array, a
    comma string, and a JSON array whose element is itself a JSON-encoded
    array (double-encoded). Each element is unwrapped recursively — a JSON
    array string is parsed, a comma string split — then stripped and
    de-duplicated in order. Read-side only: stored rows are not rewritten.
    """
    out: list[str] = []

    def walk(value: Any, depth: int = 0) -> None:
        if value is None or depth > 4:
            return
        if isinstance(value, (list, tuple)):
            for v in value:
                walk(v, depth + 1)
            return
        text = str(value).strip()
        if not text:
            return
        if text[:1] in "[\"":
            try:
                parsed = json.loads(text)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, (list, str)) and parsed != text:
                walk(parsed, depth + 1)
                return
        for part in text.split(","):
            part = part.strip()
            if part and part not in out:
                out.append(part)

    walk(raw)
    return out


def _json_obj(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        val = json.loads(raw or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return val if isinstance(val, dict) else {}


# ── profile counts, last touch, hats ─────────────────────────────────────


def profile_counts(person_id: str, *, db=None) -> dict[str, Any]:
    """ProfileCounts (frozen shapes §5.3): the person's v2 values on lens
    'all', by origin, how many the render hold-out keeps out, and when each
    instrument was last answered."""
    from okuro.db import get_db
    from okuro.peer.profile_v2 import registry as R
    from okuro.peer.profile_v2.select import merged_rows
    from okuro.peer.profile_v2.store import ORIGINS, origin_of
    from okuro.peer.scope import held_out_for
    from okuro.peer.stamps import iso_z

    db = db or get_db()
    rows = merged_rows(person_id, "all", db=db, include_held=True)   # the owner's view
    held = held_out_for(person_id, db=db)
    by_origin = {o: 0 for o in ORIGINS}
    for r in rows.values():
        by_origin[origin_of(r["source"], r["writer"])] += 1
    last: dict[str, str] = {}
    for r in db.fetchall(
            "SELECT token, COALESCE(answered_at, applied_at) AS at FROM person_questionnaires "
            "WHERE person_id = ? AND status IN ('answered', 'applied')", (person_id,)):
        kind = token_instrument(r["token"])
        if r["at"] and r["at"] > last.get(kind, ""):
            last[kind] = r["at"]
    return {
        "sliders_set": sum(1 for k in rows if k in R.SLIDER_BY_KEY),
        "sliders_total": len(R.slider_keys()),
        "practical_set": sum(1 for k in rows if k in R.PRACTICAL_KEYS),
        "by_origin": by_origin,
        "held_out": sum(1 for r in rows.values() if held(r["source"], r["writer"])),
        "sources_count": db.fetchone("SELECT COUNT(*) AS n FROM person_sources WHERE person_id = ?",
                                     (person_id,))["n"],
        "last_survey_at": iso_z(last.get("survey")),
        "last_selfform_at": iso_z(last.get("selfform")),
        "last_about_at": iso_z(last.get("survey_about")),
    }


def last_touch(person_id: str, *, db=None) -> dict[str, Any] | None:
    """LastTouch: the newest owner-logged activity (note · met · follow-up)
    or delivery (R1-D7). Memory never counts; it may only propose."""
    from okuro.db import get_db
    from okuro.peer.stamps import iso_z

    db = db or get_db()
    act = db.fetchone("SELECT id, kind, at FROM person_activity WHERE person_id = ? "
                      "AND kind IN ('note', 'met', 'followup') ORDER BY at DESC, id DESC LIMIT 1",
                      (person_id,))
    dl = db.fetchone("SELECT id, created_at AS at FROM deliveries WHERE person_id = ? "
                     "ORDER BY created_at DESC LIMIT 1", (person_id,))
    best = max((x for x in (act, dl) if x and x["at"]), key=lambda x: x["at"], default=None)
    if not best:
        return None
    return {"at": iso_z(best["at"]), "kind": best.get("kind") or "delivery", "ref_id": best["id"]}


def _hats(db, person_id: str) -> list[dict[str, Any]]:
    """Every hat, active and past, primary first, with its dates."""
    from okuro.peer.relations import hat_refs
    from okuro.peer.stamps import iso_z

    dates = {r["id"]: r for r in db.fetchall(
        "SELECT id, started_at, ended_at, created_at FROM affiliations WHERE person_id = ?",
        (person_id,))}
    out = []
    for h in hat_refs(db, person_id):
        d = dates.get(h["id"]) or {}
        out.append({**h, "started_at": iso_z(d.get("started_at")),
                    "ended_at": iso_z(d.get("ended_at")), "_created": d.get("created_at") or ""})
    return out


# ── history ──────────────────────────────────────────────────────────────


def _tag_origin(tag: Any) -> str:
    """The Origin of a history row from its source tag ``<head>@<writer>``:
    a profile v2 change reads as its row does (store.origin_of), every other
    row through the store's one stored-label mapping — never a local list
    (review m-2)."""
    from okuro.peer.profile_v2.store import SOURCES, origin_of, origin_of_stored_label

    head, _, writer = str(tag or "").partition("@")
    writer = writer.split("+override", 1)[0]
    if not head:
        return "unknown"
    if head in SOURCES:                                   # profile v2: <source>@<writer>
        return origin_of(head, writer)
    return origin_of_stored_label(writer)


def _decode(raw: Any) -> Any:
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return raw


def history(person_id: str, *, axis: str | None = None, field: str | None = None,
            before: str | None = None, limit: int = 50) -> dict[str, Any]:
    """``{person_id, items: History[], next_before}``, newest first, merged
    duplicates included (owner level). LookupError for a missing person."""
    from okuro.db import get_db
    from okuro.peer.persons import person_ids
    from okuro.peer.sources import profile_history
    from okuro.peer.stamps import iso_z

    db = get_db()
    if not db.fetchone("SELECT id FROM persons WHERE id = ?", (person_id,)):
        raise LookupError(f"Person not found: {person_id}")
    limit = max(1, min(int(limit), 200))
    cursor = None
    if before:
        at, _, rowid = str(before).rpartition("|")
        if not at or not rowid.isdigit():
            raise ValueError("before is the next_before value of the previous page.")
        cursor = (at, int(rowid))
    rows = profile_history(db, person_id, axis=axis, field_path=field, before=cursor,
                           limit=limit + 1, also=tuple(person_ids(db, person_id)[1:]))
    page = rows[:limit]
    items = [{"id": r["id"], "at": iso_z(r["created_at"]), "op": r["op"],
              "field_path": r["field_path"], "axis": r["axis"],
              "old": r["old_value"], "new": r["new_value"], "source_tag": r["source"],
              "origin": _tag_origin(r["source"]), "person_id": r["person_id"]} for r in page]
    nxt = f"{page[-1]['created_at']}|{page[-1]['rowid']}" if len(rows) > limit else None
    return {"person_id": person_id, "items": items, "next_before": nxt}


# ── the timeline ─────────────────────────────────────────────────────────

_OP_WORDS = {"add": "set", "update": "changed", "delete": "cleared"}


def _role_class_words(raw: Any) -> str:
    key = _decode(raw)
    return str(key).replace("_", " ") if key else "none"


def _change_title(r: dict, hats: dict[str, str] | None = None) -> str:
    field, axis, op = r["field_path"] or "", r["axis"], _OP_WORDS.get(r["op"], r["op"])
    if field == "hat.role_class":   # PEOPLE-PORT W2a: axis is the hat (review m5)
        hat = (hats or {}).get(axis)
        return (f"role class: {_role_class_words(r.get('old_value'))} → "
                f"{_role_class_words(r.get('new_value'))} "
                + (f"(hat {hat})" if hat else "(a removed hat)"))
    if field.startswith("profile_v2."):
        lens = field.split(".", 1)[1]
        return f"profile: {axis} {op}" + ("" if lens == "all" else " (one hat)")
    return f"{field}{'.' + axis if axis else ''} {op}"


def _timeline(db, person_id: str, *, merged: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    ids = (person_id, *merged)
    marks = ", ".join("?" for _ in ids)

    def add(rows, kind, title, ref_type, at="created_at", ref=lambda r: r["id"], origin=None):
        for r in rows:
            item = {"at": r.get(at) if isinstance(at, str) else at(r),
                    "kind": kind(r) if callable(kind) else kind,
                    "title": title(r), "ref_type": ref_type, "ref_id": ref(r)}
            if origin:
                item["origin"] = origin(r)
            items.append(item)

    add(db.fetchall(f"SELECT id, title, channel, created_at FROM deliveries "
                    f"WHERE person_id IN ({marks})", ids),
        "delivery", lambda r: r["title"] or f"{r['channel']} delivery", "delivery")
    # ONE adapted count (PEOPLE-PORT M5): a row is "translation" exactly when
    # translate.ADAPTED_SQL counts it — the MAP badge's number. A failed
    # render or a COMPOSE draft stays on the timeline as "translation_other",
    # labelled with what it is, so the Activity fold never counts it as one.
    from okuro.peer.translate import ADAPTED_SQL

    add(db.fetchall(f"SELECT id, context, success, capability, created_at, "
                    f"{ADAPTED_SQL} AS adapted FROM translation_log "
                    f"WHERE person_id IN ({marks})", ids),
        lambda r: "translation" if r["adapted"] else "translation_other",
        lambda r: (("translation" if r["adapted"] or not r["success"] else "compose draft")
                   + (f" ({r['context']})" if r["context"] else "")
                   + ("" if r["adapted"] else " — failed" if not r["success"]
                      else " — not counted as adapted")),
        "translation")
    # One table, four instruments told apart by token prefix
    # (survey_intake.token_instrument); the token itself never leaves here.
    # A session about them carries its mode (survey | interview) into the
    # kind and the title; the questions themselves never leave here either.
    from okuro.peer.survey_about import mode_of

    def about(r: dict) -> str | None:
        return mode_of(r["questions"]) if r["instrument"] == "survey_about" else None

    add([{**r, "instrument": token_instrument(r["token"])} for r in db.fetchall(
            f"SELECT id, token, questions, status, sent_at, answered_at, created_at "
            f"FROM person_questionnaires WHERE person_id IN ({marks})", ids)],
        lambda r: f"{about(r)}_about" if about(r) else "survey",
        lambda r: (f"{about(r)} about them" if about(r) else _INSTRUMENT_TITLES[r["instrument"]])
        + f" {r['status']}", "questionnaire",
        at=lambda r: r["answered_at"] or r["sent_at"] or r["created_at"])
    add(db.fetchall(f"SELECT id, source_type, field_path, created_at FROM person_sources "
                    f"WHERE person_id IN ({marks})", ids),
        "source", lambda r: f"{r['source_type']}: {r['field_path']}", "person_source")
    add(db.fetchall(f"SELECT l.id, n.id AS note_id, n.title, l.created_at FROM note_links l "
                    f"LEFT JOIN notes n ON n.id = l.src_note_id "
                    f"WHERE l.target_type = 'person' AND l.target_id IN ({marks})", ids),
        "note", lambda r: r["title"] or "note", "note", ref=lambda r: r["note_id"] or r["id"])
    add(db.fetchall(f"SELECT id, goal, created_at FROM resonance_sessions "
                    f"WHERE person_id IN ({marks})", ids),
        "resonance", lambda r: r["goal"], "resonance_session")
    add(db.fetchall(f"SELECT id, topic, created_at FROM sparring_sessions "
                    f"WHERE person_id IN ({marks})", ids),
        "sparring", lambda r: r["topic"], "sparring_session")
    add(db.fetchall(f"SELECT id, project_slug, created_at FROM engagements "
                    f"WHERE person_id IN ({marks})", ids),
        "engagement", lambda r: f"engagement on {r['project_slug']}", "engagement")
    add(db.fetchall(f"SELECT id, connection_type, context, created_at FROM connections "
                    f"WHERE person_id IN ({marks})", ids),
        "connection", lambda r: r["connection_type"] + (f" ({r['context']})" if r["context"] else ""),
        "connection")
    # The change history (K-P1): v2 values, CRM columns, merges. Activity
    # rows are B4's ActivityPanel's, never the timeline's (ruling B4-R9).
    hist = [dict(r) for r in db.fetchall(
        f"SELECT id, field_path, axis, op, old_value, new_value, source, created_at "
        f"FROM person_profile_history WHERE person_id IN ({marks}) "
        f"AND field_path <> 'activity'", ids)]
    # A hat named the way the UI names it (words.hatText): role @ company.
    hats = {h["id"]: (f"{h['role'].strip()} @ {h['company']}" if (h["role"] or "").strip()
                      else h["company"])
            for h in db.fetchall(f"SELECT a.id, a.role, c.name AS company FROM affiliations a "
                                 f"JOIN companies c ON c.id = a.company_id "
                                 f"WHERE a.person_id IN ({marks})", ids)}
    add([h for h in hist if h["field_path"] != "merge"], "change",
        lambda r: _change_title(r, hats), "history", origin=lambda r: _tag_origin(r["source"]))
    add([h for h in hist if h["field_path"] == "merge"], "merge",
        lambda r: f"merged {(_decode(r['new_value']) or {}).get('display_name') or 'a duplicate'} "
                  "into this record", "history", origin=lambda r: _tag_origin(r["source"]))
    items.sort(key=lambda i: i["at"] or "", reverse=True)
    return items[:_TIMELINE_LIMIT]


# ── facts, "in short", to confirm ────────────────────────────────────────

# Slider paths are profile values, not facts.
# An import's trait proposals (profile_v2.<key>, W2b) are profile values too.
_NOT_FACTS = ("cognitive.sliders", "cognitive.slider_provenance", "cognitive.slider_confidence",
              "profile_v2.")


def _facts(db, person_id: str) -> list[dict[str, Any]]:
    """Current non-profile facts, one per field that has an applied ledger
    row, newest first. The VALUE is the stored column value and its
    provenance is sources.stored_fact — the ONE attribution of a stored v1
    value, the same the proposal card reads (review c3a38cf3 dm5): an edit
    the ledger never saw is "unsourced", never the old row's provenance.
    ``accepted`` marks a fact the owner accepted from someone else (an
    explained row of agent or unknown origin) — the badge's "you accepted";
    labels come from sources.field_label."""
    from okuro.peer.sources import field_label, stored_fact

    row = db.fetchone("SELECT communication, cognitive FROM persons WHERE id = ?", (person_id,))
    cols = {b: (_decode(row[b]) if row and row[b] else {}) for b in ("communication", "cognitive")}
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for r in db.fetchall(
            "SELECT field_path FROM person_sources WHERE person_id = ? AND applied = 1 "
            "AND superseded_by IS NULL ORDER BY created_at DESC, rowid DESC", (person_id,)):
        fp = r["field_path"] or ""
        if fp in seen or fp.startswith(_NOT_FACTS):
            continue
        seen.add(fp)
        bucket, _, key = fp.partition(".")
        stored = (cols.get(bucket) or {}).get(key) if isinstance(cols.get(bucket), dict) else None
        sf = stored_fact(db, person_id, fp, stored)
        if sf is None:
            continue                       # the column no longer holds a value
        out.append({"field_path": fp, "field_label": field_label(fp), "value": stored,
                    "source_class": sf["source_class"], "origin": sf["origin"],
                    "accepted": sf["accepted"], "at": sf["at"],
                    "source_note": sf["source_note"]})
    return out


def _in_short(db, person_id: str, notes: Any) -> list[dict[str, Any]]:
    """R1-D2 = B: the owner's own lines and verbatim pinned quotes, never a
    summary."""
    from okuro.peer.stamps import iso_z

    out: list[dict[str, Any]] = [
        {"text": line.strip(), "kind": "owner_line", "ref": {"type": "person_note", "id": person_id},
         "at": None}
        for line in str(notes or "").splitlines() if line.strip()]
    for r in db.fetchall("SELECT id, text, ref, at FROM person_activity WHERE person_id = ? "
                         "AND kind = 'pin' ORDER BY at DESC, id DESC", (person_id,)):
        out.append({"text": r["text"], "kind": "pinned_quote",
                    "ref": {"type": "activity", "id": r["id"]}, "quoted_from": r["ref"],
                    "at": iso_z(r["at"])})
    return out


def _to_confirm(db, person_id: str) -> dict[str, int]:
    """Clusters, not rows: the review card shows one card per cluster of
    identical claims (sources.list_proposals, the one cluster rule)."""
    from okuro.peer.sources import list_proposals

    proposals = len(list_proposals(person_id, "pending"))
    relations = db.fetchone(
        "SELECT COUNT(*) AS n FROM person_relations WHERE (person_a = ? OR person_b = ?) "
        "AND status = 'active' AND source LIKE '%inferred%'", (person_id, person_id))["n"]
    return {"proposals": proposals, "relations": relations}


# ── the owner's person 360 ───────────────────────────────────────────────


def person_360(person_id: str) -> dict[str, Any] | None:
    """Owner360 (frozen shapes §5.3) without ``level`` — the owner route adds
    it. None when the person does not exist."""
    from okuro.db import get_db
    from okuro.peer.channels import channel_list
    from okuro.peer.comm_needs import comm_needs_get
    from okuro.peer.persons import person_ids
    from okuro.peer.relations import current_hat, relation_list
    from okuro.peer.scope import scope

    db = get_db()
    p = db.fetchone("SELECT * FROM persons WHERE id = ?", (person_id,))
    if not p:
        return None
    hats = _hats(db, person_id)
    return {
        "person": {"id": p["id"], "display_name": p["display_name"],
                   "organization": p.get("organization"), "role": p.get("role"),
                   "relation_type": p.get("relation_type"),
                   "relation_to_user": p.get("relation_to_user"),
                   "connection_types": [r["connection_type"] for r in db.fetchall(
                       "SELECT connection_type FROM connections WHERE person_id = ? "
                       "ORDER BY created_at", (person_id,))],
                   "scope": scope(person_id, db=db), "tags": normalize_tags(p.get("tags")),
                   "notes": p.get("notes"), "contact": _json_obj(p.get("contact"))},
        "hats": [{k: v for k, v in h.items() if k != "_created"} for h in hats],
        "current_hat": current_hat(db, person_id),
        "relations": relation_list(person_id),
        "channels": channel_list(person_id=person_id),
        "comm_needs": comm_needs_get(person_id),
        "profile": profile_counts(person_id, db=db),
        "facts": _facts(db, person_id),
        "in_short": _in_short(db, person_id, p.get("notes")),
        "to_confirm": _to_confirm(db, person_id),
        "last_touch": last_touch(person_id, db=db),
        "timeline": _timeline(db, person_id, merged=tuple(person_ids(db, person_id)[1:])),
        "legacy": {
            "connections": [dict(r) for r in db.fetchall(
                "SELECT id, connection_type, context, company_id FROM connections "
                "WHERE person_id = ? ORDER BY created_at", (person_id,))],
            "engagements": [dict(r) for r in db.fetchall(
                "SELECT id, project_slug, affiliation_id, company_id FROM engagements "
                "WHERE person_id = ? ORDER BY created_at", (person_id,))],
        },
    }


def role_map(act_as: str | None = None) -> dict[str, Any]:
    """The API's RoleMap: owner hats, active persons, channels, relations, flags.

    ``act_as`` (an owner hat id) narrows the dual-hat flag to that hat's
    company. Every channel is returned either way: dimming the others is the
    map's job, and it needs them to dim. A person row is the AgentMapRow
    (frozen shapes §5.1): every active hat, primary first — never only the
    primary one — the relation type and the scope.
    """
    from okuro.db import get_db
    from okuro.peer.channels import _dual_hat, channel_list
    from okuro.peer.owner_hats import owner_hat_list
    from okuro.peer.relations import hat_refs, relation_list
    from okuro.peer.scope import scopes

    db = get_db()
    hats = owner_hat_list()
    if act_as and act_as not in {h["id"] for h in hats}:
        raise LookupError(f"Owner hat not found: {act_as}")
    try:
        from okuro.yu.profile import get_profile_raw

        owner_name = ((get_profile_raw() or {}).get("identity") or {}).get("name")
    except Exception:  # noqa: BLE001 — a missing profile is not a broken map
        owner_name = None

    rows = db.fetchall("SELECT id, display_name, relation_type FROM persons WHERE active = 1 "
                       "ORDER BY display_name")
    sc = scopes([r["id"] for r in rows], db=db)
    persons = [{"id": r["id"], "display_name": r["display_name"],
                "hats": [h for h in hat_refs(db, r["id"]) if h["status"] == "active"],
                "relation_type": r["relation_type"], "scope": sc.get(r["id"], "professional")}
               for r in rows]

    # Retired owner hats speak for nobody: no dual-hat flag from them (V1 m10).
    companies = {h["company_id"] for h in hats if h["company_id"] and h["status"] == "active"
                 and (not act_as or h["id"] == act_as)}
    flags = []
    for p in persons:
        for cid in sorted(companies):
            dual = _dual_hat(db, p["id"], cid)
            if dual:
                flags.append({"person_id": p["id"], "kind": "dual_hat",
                              "hat_ids": sorted(h["id"] for h in dual)})
                break

    return {
        "owner": {"display_name": owner_name},
        "hats": hats,
        "persons": persons,
        "channels": [{"id": c["id"], "owner_hat_id": c["owner_hat"]["id"],
                      "person_id": c["person"]["id"],
                      "hat_id": c["hat"]["id"] if c["hat"] else None, "label": c["label"],
                      "purpose_kind": c["purpose_kind"], "brand_company_id": c["brand_company_id"],
                      "status": c["status"]} for c in channel_list()],
        "relations": [{"id": r["id"], "person_a": r["person_a"]["id"], "person_b": r["person_b"]["id"],
                       "hat_a": r["hat_a"]["id"] if r["hat_a"] else None,
                       "hat_b": r["hat_b"]["id"] if r["hat_b"] else None,
                       "type": r["type"], "label_a": r["label_a"], "label_b": r["label_b"]}
                      for r in relation_list()],
        "flags": flags,
    }


# ── export ───────────────────────────────────────────────────────────────

# What a person is told the record holds, by NAME only (owner ruling N8):
# one entry per erase-registry table (persons._ERASE_*), so a table erasure
# knows is a category the export names (review m-6) — a test pins the cover.
# None = bookkeeping that holds nothing about the person. Questionnaires are
# named per instrument; the person's own answers travel in full instead.
EXPORT_CATEGORIES: dict[str, str | None] = {
    "person_sources": "facts from other sources, with where they came from",
    "person_profile_history": "the history of changes to your record",
    "person_questionnaires": None,             # per instrument, below
    "translation_log": "texts adapted for you",
    "deliveries": "documents sent to you",
    "target_group_members": "the groups the owner put you in",
    "affiliations": "your roles at organisations",
    "connections": "how the owner is connected to you",
    "engagements": "projects you work on with the owner",
    "persons_events": None,                    # a change feed: ids, kinds and times only
    "person_channels": "the ways the owner writes to you",
    "person_modality": "how you prefer to receive messages (an older form)",
    "person_comm_needs": "how you prefer to receive messages (an older form)",
    "person_profile_values": None,             # split by who wrote each value, below
    "profile_v2_migrated": None,               # migration bookkeeping, no data about you
    "person_activity": "the owner's activity log (notes, meetings, follow-ups)",
    "person_memory_prefs": "which of the owner's notes may be shown with your record",
    "person_imports": "material you sent or the owner's notes, read for how you like to be "
                      "written to (file names and short quotes only)",
    "person_relations": "how you relate to other people the owner knows",
    "resonance_sessions": "the owner's work that names you as its audience",
    "sparring_sessions": "the owner's work that names you as its audience",
    "note_links": "the owner's notes that link to you",
    "reviews": "reviews that name you",
    "todos": "the owner's to-dos about you",
    # persons._ERASE_KEYED: where the owner placed you on their map — two
    # coordinates, nothing about you (PEOPLE-PORT W4).
    "people_graph_positions": None,
    # persons._ERASE_BY_NAME (the new-names finder): a candidate is a name that
    # is NOT a person yet (it goes when the person is added), and a rule row is
    # a fingerprint — neither holds anything about a person on record.
    "person_name_candidates": None,
    "person_name_scan_rules": None,
}
_COLUMN_CATEGORIES: dict[str, str] = {
    "notes": "the owner's notes about you",
    "role": "the owner's description of your role",
    "relation_to_user": "how the owner knows you, in his words",
    "organization": "your organisation, as the owner wrote it",
    "tags": "the owner's labels",
    "contact": "your contact data",
}
_INSTRUMENT_CATEGORIES: dict[str, str] = {
    "survey_about": "the owner's survey about you",
    "blind_check": "comparisons you were asked to judge",
}
_OTHERS_VALUES = "the owner's view of how you like to be written to"


def _rows_exist(db, table: str, ids: list[str]) -> bool:
    from okuro.peer import persons as P

    marks = ", ".join("?" for _ in ids)
    if table in P._ERASE_DELETE_BY:
        where = " OR ".join(f"{c} IN ({marks})" for c in P._ERASE_DELETE_BY[table])
        return bool(db.fetchone(f"SELECT 1 FROM {table} WHERE {where} LIMIT 1",
                                tuple(ids) * len(P._ERASE_DELETE_BY[table])))
    if table in P._ERASE_TARGETED:
        return bool(db.fetchone(f"SELECT 1 FROM {table} WHERE target_type = 'person' "
                                f"AND target_id IN ({marks}) LIMIT 1", tuple(ids)))
    if table == "todos":
        return any(P._todo_names_person(r["source_event_id"], pid)
                   for r in db.fetchall("SELECT source_event_id FROM todos "
                                        "WHERE source_event_id LIKE 'people:%'")
                   for pid in ids)
    return bool(db.fetchone(f"SELECT 1 FROM {table} WHERE person_id IN ({marks}) LIMIT 1",
                            tuple(ids)))


def _interim_export(db, person_id: str, p: dict) -> dict[str, Any]:
    """N8: the person's own statements + the agent-level fields + the names
    of every other category held — never the owner's views or memory. Covers
    the person as erasure does: the record and every merged duplicate."""
    from okuro.peer import persons as P
    from okuro.peer.profile_v2.store import origin_of
    from okuro.peer.relations import hat_refs
    from okuro.peer.stamps import iso_z

    ids = P.person_ids(db, person_id)
    marks = ", ".join("?" for _ in ids)
    statements, others = [], 0
    for r in db.fetchall("SELECT lens, key, value, source, writer, updated_at "
                         f"FROM person_profile_values WHERE person_id IN ({marks})", tuple(ids)):
        if origin_of(r["source"], r["writer"]) == "self":
            statements.append({"lens": r["lens"], "key": r["key"], "value": _decode(r["value"]),
                               "at": iso_z(r["updated_at"])})
        else:
            others += 1
    answers, instruments = [], set()
    for r in db.fetchall("SELECT token, status, answered_at, responses FROM person_questionnaires "
                         f"WHERE person_id IN ({marks})", tuple(ids)):
        kind = token_instrument(r["token"])
        if kind in ("survey", "selfform"):
            if r["status"] in ("answered", "applied"):
                answers.append({"instrument": kind, "answered_at": iso_z(r["answered_at"]),
                                "responses": _decode(r["responses"])})
        else:
            instruments.add(kind)
    held: list[str] = []

    def name(category: str | None) -> None:
        if category and category not in held:
            held.append(category)

    for col, category in _COLUMN_CATEGORIES.items():      # presence only: no value is read
        if db.fetchone(f"SELECT 1 FROM persons WHERE id IN ({marks}) "
                       f"AND COALESCE({col}, '') NOT IN ('', '[]', '{{}}') LIMIT 1", tuple(ids)):
            name(category)
    if others:
        name(_OTHERS_VALUES)
    for kind in sorted(instruments):
        name(_INSTRUMENT_CATEGORIES.get(kind))
    for table, category in EXPORT_CATEGORIES.items():
        if category and _rows_exist(db, table, ids):
            name(category)
    return {
        "policy": "interim",
        "person": {"id": p["id"], "display_name": p["display_name"],
                   "relation_type": p.get("relation_type"),
                   "hats": [{"role": h["role"], "company_name": h["company_name"]}
                            for h in hat_refs(db, person_id) if h["status"] == "active"]},
        "your_statements": {"profile": statements, "answers": answers},
        "categories_held": held,
    }


def person_export(person_id: str, *, policy: str = "interim") -> dict[str, Any] | None:
    """The access half of erasure. ``policy``:

    * ``interim`` (the default — owner ruling N8, what a data request gets
      until the lawyer answers): the person's own statements, the agent-level
      fields and the NAMES of the other categories held.
    * ``full``: every row about the person, per table — the owner's own
      copy. Walks the table registry person_erase deletes from, so a table
      the erasure guard knows is a table the export carries. Binary columns
      are replaced by their size.
    """
    from okuro.db import get_db
    from okuro.peer import persons as P

    if policy not in ("interim", "full"):
        raise ValueError("policy is interim or full.")
    db = get_db()
    if policy == "interim":       # reads only the columns it emits (review R-2)
        p = db.fetchone("SELECT id, display_name, relation_type FROM persons WHERE id = ?",
                        (person_id,))
        return _interim_export(db, person_id, p) if p else None
    p = db.fetchone("SELECT * FROM persons WHERE id = ?", (person_id,))
    if not p:
        return None

    def clean(rows):
        return [{k: (f"<{len(v)} bytes>" if isinstance(v, (bytes, bytearray)) else v)
                 for k, v in dict(r).items()} for r in rows]

    out: dict[str, Any] = {"policy": "full",
                           "persons": clean([{**p, "tags": normalize_tags(p.get("tags"))}])}
    for table in (*P._ERASE_DELETE, *P._ERASE_UNLINK):
        out[table] = clean(db.fetchall(f"SELECT * FROM {table} WHERE person_id = ?", (person_id,)))
    for table, cols in P._ERASE_DELETE_BY.items():
        where = " OR ".join(f"{c} = ?" for c in cols)
        out[table] = clean(db.fetchall(f"SELECT * FROM {table} WHERE {where}",
                                       (person_id,) * len(cols)))
    for table in P._ERASE_TARGETED:
        out[table] = clean(db.fetchall(
            f"SELECT * FROM {table} WHERE target_type = 'person' AND target_id = ?", (person_id,)))
    for table, col in P._ERASE_KEYED.items():
        out[table] = clean(db.fetchall(f"SELECT * FROM {table} WHERE {col} = ?", (person_id,)))
    return out
