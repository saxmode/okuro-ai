# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Canonical profile-delta writer — one ingress for preset/file/questionnaire person enrichment paths.
# index:
#   imports
#   _VALID_SOURCE_TYPES
#   SourceTier / SOURCE_TIERS / _validate_source / def clamp_confidence
#   _new_id | def _writer_from_ref
#   def apply_profile_delta
#   AGENT_SOURCE_TYPES / def person_source_add | def apply_source_proposal
#   def field_label | def list_proposals | def apply_proposal_cluster |
#   def reject_proposal_cluster
#   def list_sources
#   def list_source_groups
#   def remove_source
# AGENT_HEADER_END -->
"""Canonical profile-delta writer for person enrichment.

Every path that populates a person's communication / cognitive shape —
role preset, file drop (eml / pdf / notes), self-report questionnaire —
converges on `apply_profile_delta()`. It:

  1. Writes a row to `person_sources` per field (provenance + confidence)
  2. Merges the delta into the persons.communication / persons.cognitive
     JSON columns (shallow per-key merge — a new row supersedes a prior
     one for the same field_path)
  3. Re-embeds the person so vector search reflects the new content

This keeps the three population paths honest: they all share one merge
semantic, one provenance ledger, one re-embed pass. Without this, each
path tended to drift (different shapes, silent clobbers, no audit).

The v1 role-preset writer (`apply_preset`) is retired (PEOPLE-PORT W2a):
a role preset is the hat's role class, suggested at read and never stored.
Legacy `preset` rows keep their tier. File / questionnaire paths live in
their own modules but write through the same function.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass
from typing import Any

# Module-level so a test can monkeypatch the gate on THIS module — the same
# handle the rest of the people module is rolled back by.
from okuro.peer.flags import people_strict_enabled, warn_lenient

log = logging.getLogger("okuro.peer.sources")

_VALID_SOURCE_TYPES = (
    "preset",
    "manual",
    "eml",
    "notes",
    "pdf",
    "questionnaire",
    "inferred",
    "web",       # web-research extract — source_ref is the page URL
    "url",       # explicit single-URL scrape
    "negotiated",  # T3 — survived a blind A/B the person could have failed it on
    "owner",     # the owner's own statement, written in an owner session (D-B1-1 = A)
)
# Safe to extend: migration 075 dropped person_sources' source_type CHECK
# constraint in favour of validating at the writer, which is why this tuple is
# the only gate. 028's original CHECK never listed web/url either.


# ── T0-T3 acquisition tiers ─────────────────────────────────────────
#
# What a value is worth depends on how it was obtained, so the tier is a
# property of the source_type rather than something a caller asserts.
#
#   T0  assumption      <=0.3   someone typed it. Labelled, never rendered
#                               as fact.
#   T1  sourced fact  0.5-0.7   traceable to an artifact. MUST carry a
#                               source_ref — a claim whose proof link is
#                               absent is a T0 assumption wearing a T1 badge,
#                               and person_sources exists precisely to answer
#                               "is this actually true?".
#   T2  self-authored    0.9    the person said it about themselves.
#   T3  negotiated       1.0    the person confirmed it against a prediction
#                               (P3.4). No writer yet — recorded so the tier
#                               vocabulary is complete rather than invented
#                               later.
#
# PROPOSAL-ONLY sits outside the tiers: an observed signal is evidence about
# behaviour, not a statement of preference, and consent-first means it may
# only ever be queued for confirmation.
@dataclass(frozen=True)
class SourceTier:
    tier: str
    max_confidence: float
    requires_source_ref: bool = False
    proposal_only: bool = False


SOURCE_TIERS: dict[str, SourceTier] = {
    "manual":        SourceTier("T0", 0.3),
    "preset":        SourceTier("T0", 0.3),
    "eml":           SourceTier("T1", 0.7),
    "notes":         SourceTier("T1", 0.7),
    "pdf":           SourceTier("T1", 0.7),
    # The two the rule bites on. Their source_ref is a URL the reader can
    # open; the file types above carry a filename that may no longer exist,
    # so demanding one of them would be theatre.
    "web":           SourceTier("T1", 0.7, requires_source_ref=True),
    "url":           SourceTier("T1", 0.7, requires_source_ref=True),
    "questionnaire": SourceTier("T2", 0.9),
    # T3's writer is peer.blind_check.record_outcome. It carries a source_ref
    # naming the pre-registered protocol artifact, so "why is this axis at
    # 1.0" is answerable from the ledger alone.
    "negotiated":    SourceTier("T3", 1.0, requires_source_ref=True),
    "inferred":      SourceTier("T0", 0.3, proposal_only=True),
    # The owner's own statement (People page, owner session). Not a tier of
    # evidence about the person — the owner says what he holds to be true —
    # and capped at 1.0 so the R1 guard keeps it against an agent's T0 write.
    # Before D-B1-1 these rows were `manual` at 1.0, above the T0 cap.
    "owner":         SourceTier("OWNER", 1.0),
}


def clamp_confidence(source_type: str, confidence: float) -> float:
    """``confidence`` held inside [0, the source type's tier cap] — the
    class-wide clamp (carried ruling, D-B1-1 = A). Every ledger writer calls
    it, so no row is stored above its tier."""
    cap = SOURCE_TIERS[source_type].max_confidence
    return min(max(float(confidence), 0.0), cap)


# ── P3.5: what a THIRD PARTY's page may assert about someone ────────
#
# The distinction is WHO AUTHORED the material, not the tier band. eml,
# notes and pdf are things the person wrote — a preference stated in their
# own words is theirs. A web page is what somebody ELSE wrote about them, and
# "reads like a visual thinker" from a conference bio is a stranger's guess
# recorded at the same confidence as an answer.
#
# So a web source may carry FACTS — what they do, at what level — and nothing
# about how they think or want to be written to. Traits are dropped and named
# in `refused_fields` rather than silently discarded; a caller who dropped a
# page expecting a full profile deserves to be told what did not land.
FACT_ONLY_SOURCE_TYPES = frozenset({"web", "url"})

# Deliberately an allowlist. A denylist of trait keys would silently admit
# every field the extractor prompt grows next.
_FACT_KEYS: dict[str, frozenset[str]] = {
    "cognitive": frozenset({"profession", "function", "seniority"}),
    # Every communication field is a preference the person alone can state.
    "communication": frozenset(),
}


def _fact_filter(
    source_type: str, delta: dict[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    """Strip trait inference from a third-party source. Returns (delta, refused).

    Gated by ``people.strict`` like every other behaviour change here, so the
    prior (everything-lands) behaviour is one config line away.
    """
    if source_type not in FACT_ONLY_SOURCE_TYPES:
        return delta, []
    if not people_strict_enabled():
        warn_lenient(
            "sources._fact_filter",
            f"{source_type} delta written unfiltered — trait inference from a "
            "third-party source is landing",
        )
        return delta, []

    out: dict[str, Any] = {}
    refused: list[str] = []
    for bucket in ("communication", "cognitive"):
        incoming = delta.get(bucket)
        if not isinstance(incoming, dict):
            continue
        allowed = _FACT_KEYS.get(bucket, frozenset())
        kept = {k: v for k, v in incoming.items() if k in allowed}
        refused.extend(f"{bucket}.{k}" for k in incoming if k not in allowed)
        if kept:
            out[bucket] = kept
    if refused:
        log.info(
            "%s source: dropped %d inferred field(s) — %s",
            source_type, len(refused), ", ".join(sorted(refused)),
        )
    return out, sorted(refused)


# ── PA3.2: what a FIRST-PERSON file may write without the owner's review ──
#
# eml / pdf / notes are first-person material, but the delta is a MODEL's
# reading of it (the v1 file drop labelled that reading as the owner's own
# record, R2 D1). So only facts land directly; every trait becomes a pending
# proposal (applied=0) the owner reviews in To confirm. Independent of
# people.strict: privacy does not ride on a rollback lever (critic §8). A
# slider path never queues — it has one typed writer (_refuse_slider_path).
FIRST_PERSON_SOURCE_TYPES = frozenset({"eml", "pdf", "notes"})
_SLIDER_KEYS = ("sliders", "slider_provenance", "lenses")


def _first_person_split(
    source_type: str, delta: dict[str, Any], apply: bool
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """``(apply_now, propose, refused)`` for one delta. Only an APPLIED
    first-person delta is split; everything else passes through whole."""
    if not apply or source_type not in FIRST_PERSON_SOURCE_TYPES:
        return delta, {}, []
    now: dict[str, Any] = {}
    later: dict[str, Any] = {}
    refused: list[str] = []
    for bucket in ("communication", "cognitive"):
        incoming = delta.get(bucket)
        if not isinstance(incoming, dict):
            continue
        facts = _FACT_KEYS.get(bucket, frozenset())
        for key, value in incoming.items():
            if key in facts:
                now.setdefault(bucket, {})[key] = value
            elif bucket == "cognitive" and key.split(".", 1)[0] in _SLIDER_KEYS:
                refused.append(f"{bucket}.{key}")
            else:
                later.setdefault(bucket, {})[key] = value
    return now, later, sorted(refused)


def _validate_source(
    source_type: str, source_ref: str | None, *, apply: bool = True
) -> None:
    """The tier gate. ONE definition, called by every ledger writer.

    PLAN v5 puts this in :func:`record_applied_value` alone. Measured, that
    is the one writer it cannot protect: its only caller is
    ``persons.person_update_sliders`` with source_type="manual", while every
    ``web`` / ``url`` write reaches the ledger through
    :func:`apply_profile_delta` (api/people.py's file-drop, and
    :func:`person_source_add`). Enforcing there and not here would ship a
    hard-fail nothing can reach — a rule that reads like a guarantee and
    behaves like a comment.

    The unknown-source_type refusal is NOT behind ``people.strict``: it has
    always raised, so leniency there would be a new hole rather than a
    rollback. The two tier rules ARE gated, because they change what a
    shipped path accepts.
    """
    if source_type not in _VALID_SOURCE_TYPES:
        raise ValueError(
            f"Unknown source_type: {source_type}. "
            f"Valid: {', '.join(_VALID_SOURCE_TYPES)}."
        )
    spec = SOURCE_TIERS[source_type]

    if spec.requires_source_ref and not (source_ref or "").strip():
        if people_strict_enabled():
            raise ValueError(
                f"source_type={source_type!r} is tier {spec.tier} (sourced fact) "
                "and requires a non-empty source_ref — the URL the claim came "
                "from. Without it the row asserts provenance it cannot show. "
                "Use source_type='manual' for an unsourced assumption."
            )
        warn_lenient(
            "sources._validate_source.source_ref",
            f"{source_type} row written with no source_ref",
        )

    if spec.proposal_only and apply:
        if people_strict_enabled():
            raise ValueError(
                f"source_type={source_type!r} is an observed signal and may only "
                "be queued as a proposal — call with apply=False. Observed "
                "behaviour is evidence, not a self-reported preference; it is "
                "confirmed at T2/T3 or it expires."
            )
        warn_lenient(
            "sources._validate_source.proposal_only",
            f"{source_type} applied directly instead of queued",
        )


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


def _writer_from_ref(source_ref: str | None) -> str | None:
    """The writer PA3.3 put on a ref ("person_update_sliders@<writer>",
    "person_update@<origin>"), else None. Only those refs are parsed: a web
    ref may carry an '@' of its own."""
    ref = source_ref or ""
    if ref.startswith(("person_update_sliders", "person_update@")) and "@" in ref:
        return ref.split("@", 1)[1] or None
    return None


# ── Ledger-only writer ──────────────────────────────────────────────


def record_applied_value(
    db: Any,
    person_id: str,
    field_path: str,
    value: Any,
    *,
    source_type: str,
    source_ref: str | None = None,
    confidence: float = 1.0,
    axis: str | None = None,
    lens_key: str | None = None,
    writer: str | None = None,
) -> str:
    """Write ONE applied provenance row. Does not touch the persons columns.

    For write paths that already own their column update and only need the
    ledger to cover them — the primary example being
    ``persons.person_update_sliders``, which has always written
    ``cognitive.slider_provenance`` inline and skipped ``person_sources``
    entirely, leaving the audit trail blind to the very writes it exists
    to audit.

    TWO ROW SHAPES, and the difference decides whether data survives:

    ``axis=None`` — a WHOLESALE row. ``value`` MUST be the complete
      post-merge value for ``field_path``, never the patch that produced it.
      :func:`_rebuild_person_columns` replays the latest surviving wholesale
      row in full, so a row saying ``cognitive.sliders`` = ``{"jargon": 4}``
      does not mean "jargon became 4" — it means "the vector IS {jargon: 4}",
      and a later removal enacts exactly that, deleting every other axis.

    ``axis="jargon"`` — a PER-AXIS row (migration 123). ``value`` is that one
      axis's value, and the rebuild reconstructs the dict axis by axis. This
      is what a partial update actually is, so partial writers should use it.

    ``lens_key="work"`` — a THREE-level row (migration 127). ``cognitive.lenses``
      is ``{lens_key: {axis: value}}``, one level deeper than anything else
      tracked, so the axis alone cannot locate the value. Both coordinates
      that do not fit in ``field_path`` live in columns, for the same reason
      the axis does.

    ``field_path`` is always exactly ``bucket.key``. A deeper path is
    REFUSED rather than stored: the rebuild splits on the first dot only, so
    ``cognitive.sliders.jargon`` would write the literal key
    ``"sliders.jargon"`` into ``persons.cognitive``, beside the real vector,
    and every reader would keep seeing the stale one. The axis belongs in
    its column, not in the path.

    Returns the new row id. Does not commit — the caller owns the tx.
    """
    _validate_source(source_type, source_ref)
    if field_path.count(".") != 1:
        raise ValueError(
            f"field_path must be exactly 'bucket.key', got {field_path!r}. "
            "Deeper paths corrupt persons.cognitive on rebuild — see the "
            "contract in record_applied_value's docstring."
        )
    row_id = _new_id()
    db.execute(
        """INSERT INTO person_sources (
               id, person_id, source_type, source_ref, field_path,
               extracted_value, confidence, applied, axis, lens_key, writer
           ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)""",
        (
            row_id,
            person_id,
            source_type,
            source_ref,
            field_path,
            json.dumps(value, default=str),
            clamp_confidence(source_type, confidence),
            axis,
            lens_key,
            writer or _writer_from_ref(source_ref),
        ),
    )
    return row_id


def record_history(
    db: Any,
    person_id: str,
    field_path: str,
    *,
    old_value: Any,
    new_value: Any,
    axis: str | None = None,
    source: str | None = None,
) -> str | None:
    """Append one typed profile-change event. Never raises.

    A slider edit was a destructive in-place overwrite: slider_provenance
    keeps one entry per axis and the writer replaces it, so it is a
    last-write-wins map, not a history. "What was this axis three months
    ago" had no answer anywhere.

    The op is DERIVED from the values rather than passed in, so a caller
    cannot mislabel it: no old value is an ``add``, no new value is a
    ``delete``, anything else is an ``update``. An unchanged value writes
    nothing — a history of non-events buries the events.

    Swallows every error, including a missing table. This is an archive;
    history that breaks the present is worse than no history, and a DB
    restored from before migration 124 must keep working.
    """
    if old_value == new_value:
        return None
    if old_value is None:
        op = "add"
    elif new_value is None:
        op = "delete"
    else:
        op = "update"
    row_id = _new_id()
    try:
        db.execute(
            """INSERT INTO person_profile_history (
                   id, person_id, op, field_path, axis,
                   old_value, new_value, source
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                row_id,
                person_id,
                op,
                field_path,
                axis,
                None if old_value is None else json.dumps(old_value, default=str),
                None if new_value is None else json.dumps(new_value, default=str),
                source,
            ),
        )
    except Exception:  # noqa: BLE001 — un-migrated DB, or no table at all
        log.debug("profile history unavailable for %s", person_id)
        return None
    return row_id


def profile_history(
    db: Any, person_id: str, *, axis: str | None = None, limit: int = 50,
    field_path: str | None = None, before: tuple[str, int] | None = None,
    also: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    """Change events for a person, newest first. ``[]`` when unavailable.

    ``field_path`` keeps one field (a prefix match: ``profile_v2`` covers
    every lens); ``before`` = ``(created_at, rowid)`` of the last row of the
    previous page; ``also`` adds the persons merged into this one (their
    rows keep their own person_id). Each row carries ``id`` and ``rowid``.
    """
    ids = (person_id, *also)
    sql = ("SELECT id, rowid, person_id, op, field_path, axis, old_value, new_value, source, "
           f"created_at FROM person_profile_history WHERE person_id IN "
           f"({', '.join('?' for _ in ids)})")
    params: list[Any] = list(ids)
    if axis:
        sql += " AND axis = ?"
        params.append(axis)
    if field_path:
        sql += " AND (field_path = ? OR field_path LIKE ?)"
        params += [field_path, f"{field_path}.%"]
    if before:
        sql += " AND (created_at < ? OR (created_at = ? AND rowid < ?))"
        params += [before[0], before[0], int(before[1])]
    sql += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
    params.append(int(limit))
    try:
        rows = db.fetchall(sql, tuple(params))
    except Exception:  # noqa: BLE001 — table absent on an older DB
        return []
    out: list[dict[str, Any]] = []
    for r in rows or []:
        entry = dict(r)
        for key in ("old_value", "new_value"):
            raw = entry.get(key)
            if raw is None:
                continue
            try:
                entry[key] = json.loads(raw)
            except (TypeError, json.JSONDecodeError):
                pass
        out.append(entry)
    return out


# ── Core writer ─────────────────────────────────────────────────────


def apply_profile_delta(
    person_id: str,
    source_type: str,
    source_ref: str | None,
    delta: dict[str, Any],
    *,
    confidence: float = 0.8,
    apply: bool = True,
    writer: str | None = None,
) -> dict[str, Any]:
    """Write provenance rows for `delta` and (optionally) merge into persons.

    Args:
        person_id: Slug of the person being enriched.
        source_type: One of _VALID_SOURCE_TYPES.
        source_ref: Free-form reference — filename, preset role_id,
            questionnaire id. Stored verbatim; no uniqueness constraint.
        delta: Shape ``{communication: {...}, cognitive: {...}}``.
            Nested dicts merged per top-level key; lists REPLACE (not
            append). Unknown top-level keys are ignored.
        confidence: 0.0-1.0. Preset defaults ~0.7, file extracts ~0.6,
            questionnaire self-report ~0.95.
        apply: If False, only provenance rows are written — the persons
            row is left untouched (preview mode).
        writer: who wrote it — from the caller's session, never from tool
            arguments. Stored in the row's ``writer`` column.

    The confidence is clamped to the source type's tier cap (D-B1-1).

    PA3.2: an applied eml / pdf / notes delta writes its FACTS
    (:data:`_FACT_KEYS`) and queues every trait as a pending proposal
    (applied=0, same source and writer) — named in ``proposed_fields``. A
    slider path from a file is refused (``refused_fields``).

    Returns ``{sources_written, fields_changed, apply, refused_fields,
    proposed_fields}``.
    """
    _validate_source(source_type, source_ref, apply=apply)
    confidence = clamp_confidence(source_type, confidence)
    delta, refused_fields = _fact_filter(source_type, delta)
    delta, queued, refused_paths = _first_person_split(source_type, delta, apply)
    refused_fields = sorted({*refused_fields, *refused_paths})

    from okuro.db import get_db

    db = get_db()
    row = db.fetchone("SELECT * FROM persons WHERE id = ?", (person_id,))
    if not row:
        raise LookupError(f"Person not found: {person_id}")

    current: dict[str, Any] = {}
    for col in ("communication", "cognitive"):
        raw = row[col] if col in row.keys() else None
        try:
            current[col] = json.loads(raw) if raw else {}
        except (TypeError, json.JSONDecodeError):
            current[col] = {}

    sources_written = 0
    source_ids: list[str] = []
    fields_changed: list[str] = []
    proposed_fields: list[str] = []

    for part, lands in ((delta, apply), (queued, False)):
        for bucket in ("communication", "cognitive"):
            incoming = part.get(bucket)
            if not isinstance(incoming, dict):
                continue
            for key, value in incoming.items():
                if value is None:
                    continue
                field_path = f"{bucket}.{key}"
                source_ids.append(_new_id())
                db.execute(
                    """INSERT INTO person_sources (
                           id, person_id, source_type, source_ref, field_path,
                           extracted_value, confidence, applied, writer
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        source_ids[-1],
                        person_id,
                        source_type,
                        source_ref,
                        field_path,
                        json.dumps(value, default=str),
                        float(confidence),
                        1 if lands else 0,
                        writer,
                    ),
                )
                sources_written += 1
                if lands:
                    current[bucket][key] = value
                    fields_changed.append(field_path)
                elif part is queued:
                    proposed_fields.append(field_path)

    if apply and fields_changed:
        db.execute(
            """UPDATE persons
               SET communication = ?, cognitive = ?, updated_at = datetime('now')
               WHERE id = ?""",
            (
                json.dumps(current["communication"]),
                json.dumps(current["cognitive"]),
                person_id,
            ),
        )

    db.conn.commit()

    # Re-embed on best-effort basis (mirrors persons._embed_person).
    if apply and fields_changed:
        try:
            from okuro.peer.persons import _embed_person

            r = db.fetchone(
                "SELECT display_name, organization, role, notes, tags "
                "FROM persons WHERE id = ?",
                (person_id,),
            )
            if r:
                tags_raw = r["tags"] or "[]"
                try:
                    tags = json.loads(tags_raw)
                except (TypeError, json.JSONDecodeError):
                    tags = []
                _embed_person(
                    person_id,
                    r["display_name"],
                    r["organization"],
                    r["role"],
                    r["notes"],
                    tags,
                )
        except Exception as exc:  # pragma: no cover — embed is best-effort
            log.debug("re-embed after delta failed: %s", exc)

    return {
        "sources_written": sources_written,
        "source_ids": source_ids,
        "fields_changed": fields_changed,
        "apply": apply,
        # Named, not silently dropped — a caller who dropped a page expecting
        # a full profile has to be able to see what P3.5 refused.
        "refused_fields": refused_fields,
        # PA3.2: the traits a first-person file queued for the owner's review.
        "proposed_fields": proposed_fields,
    }


# Source types an AGENT may claim through person_source_add. The other three
# each have their own writer and carry an authority no agent has:
# questionnaire = the person said it (survey import), negotiated = a blind
# check's outcome (blind_check.record_outcome), preset = a role-catalog prior
# (legacy rows only: the v1 apply_preset writer is retired).
AGENT_SOURCE_TYPES = frozenset({"web", "url", "pdf", "eml", "notes", "manual", "inferred"})


def person_source_add(
    person_id: str,
    field_path: str,
    value: Any,
    *,
    source_url: str | None = None,
    source_type: str = "web",
    confidence: float | None = None,
    writer: str | None = None,
) -> dict[str, Any]:
    """Propose ONE sourced, confidence-scored claim about a person.

    The agent-facing primitive behind web enrichment (its one caller is the
    MCP tool): every claim carries its source and certainty, so a user can
    later verify WHY a fact was registered (e.g. cognitive.profession "CTO"
    <- web <- acme.example/team). It is ALWAYS a proposal (applied=0) —
    there is no switch to pass, so no caller can make an agent's claim land;
    the owner applies it with :func:`apply_source_proposal`.

    Before anything is written: ``source_type`` must be one an agent may
    claim (:data:`AGENT_SOURCE_TYPES`); a trait from a third-party page is
    refused, not silently dropped (P3.5), with people.strict on OR off;
    ``confidence`` defaults to and is
    clamped at the source type's tier cap, and the result names the clamp
    (every ledger writer clamps since D-B1-1; this one also reports it).

    ``writer`` is the caller's session (the MCP tool passes it; never taken
    from the tool's arguments). DEDUPE (review m-7): the same claim from the
    same source — person, field, value, source_ref — still pending, or a
    value the owner rejected (from any source), is not written again; the
    result says ``deduped`` and returns that row. A second source for a
    pending claim IS written: it corroborates, and the queue counts it.

    field_path is ``communication.<key>`` or ``cognitive.<key>``. Lists
    REPLACE the prior value (not append). ``source_url`` is stored as
    source_ref (the proof link).
    """
    if "." not in field_path:
        raise ValueError(
            "field_path must be 'communication.<key>' or 'cognitive.<key>'")
    bucket, key = field_path.split(".", 1)
    if bucket not in ("communication", "cognitive"):
        raise ValueError("field_path bucket must be 'communication' or 'cognitive'")
    _refuse_slider_path(field_path)
    _require_active(person_id)
    if source_type not in AGENT_SOURCE_TYPES:
        why = ("is not an agent's to claim — it has its own writer"
               if source_type in SOURCE_TIERS else "is unknown")
        raise ValueError(
            f"Refused: source_type `{source_type}` {why}. "
            f"Use one of: {', '.join(sorted(AGENT_SOURCE_TYPES))}."
        )
    spec = SOURCE_TIERS[source_type]
    if (spec.requires_source_ref and not (source_url or "").strip()
            and people_strict_enabled()):
        raise ValueError(
            f"Refused: a `{source_type}` claim needs source_url — the page it came "
            "from; without it the claim asserts provenance it cannot show. Nothing "
            "was written. Use source_type='manual' for an unsourced assumption."
        )
    judged_as = _agent_claim(source_type, source_url, bucket, key)

    spec = SOURCE_TIERS[judged_as]
    cap = spec.max_confidence
    asked = cap if confidence is None else float(confidence)
    stored = clamp_confidence(judged_as, asked)
    known = _known_claim(person_id, field_path, value, source_url)
    if known is not None:
        return {"sources_written": 0, "source_ids": [known["id"]], "fields_changed": [],
                "apply": False, "refused_fields": [], "confidence": known["confidence"],
                "confidence_clamped": None, "source_type": known["source_type"],
                "deduped": True, "rejected": bool(known["rejected_at"])}
    out = apply_profile_delta(
        person_id,
        source_type=judged_as,
        source_ref=source_url,
        delta={bucket: {key: value}},
        confidence=stored,
        apply=False,
        writer=writer,
    )
    out["confidence"] = stored
    out["confidence_clamped"] = (
        {"asked": asked, "cap": cap, "tier": spec.tier} if asked > cap else None)
    out["source_type"] = judged_as
    out["deduped"] = False
    return out


def _value_sha(extracted_value_json: str) -> str:
    import hashlib

    return hashlib.sha256((extracted_value_json or "").encode("utf-8")).hexdigest()


def _known_claim(person_id: str, field_path: str, value: Any,
                 source_ref: str | None) -> Any:
    """The row that already makes this claim, or None (review m-7): a
    pending row with the same value FROM THE SAME SOURCE (a second, independent
    source corroborates — it is recorded, and the queue's cluster counts it),
    or a rejected row with the same value from any source (the owner rejected
    the value; a new page does not re-open it)."""
    from okuro.db import get_db

    raw = json.dumps(value, default=str)
    return get_db().fetchone(
        "SELECT id, confidence, source_type, rejected_at FROM person_sources "
        "WHERE person_id = ? AND field_path = ? AND applied = 0 AND superseded_by IS NULL "
        "AND ((rejected_at IS NULL AND extracted_value = ? AND source_ref IS ?) "
        "     OR (rejected_at IS NOT NULL AND value_sha256 = ?)) "
        "ORDER BY created_at, rowid LIMIT 1",
        (person_id, field_path, raw, source_ref, _value_sha(raw)))


# The first-person file types (the person wrote it: a trait may stand). An
# agent can only DECLARE one, so the declaration has to be backed (reviewer N4).
_FILE_SOURCE_TYPES = frozenset({"pdf", "eml", "notes"})
# A web page: a scheme (http/https), a scheme-relative //host, www., or a
# host-like name followed by a path ("conf.example/bio"). A bare filename
# ("cv.pdf") has no path after its dot and stays a filename (final review R2).
_WEB_REF = re.compile(
    r"^\s*(?:(?:https?:)?//|www\.|[a-z0-9-]+(?:\.[a-z0-9-]+)+/)", re.IGNORECASE)


def _ingested_file(ref: str | None) -> bool:
    """``ref`` names a file okuro holds (files.id or its sha256, status ok)."""
    if not (ref or "").strip():
        return False
    from okuro.db import get_db

    try:
        return get_db().fetchone(
            "SELECT 1 FROM files WHERE (id = ? OR sha256 = ?) AND status = 'ok'",
            (ref.strip(), ref.strip())) is not None
    except Exception:  # noqa: BLE001 — no files table: nothing is ingested
        return False


# ── owner imports (PEOPLE-PORT W2b): the import proposal kind ───────────────
#
# A file or notes import (peer.person_imports) proposes through this ledger
# like an agent does, with three differences: its source_ref is
# ``imp:<import id>`` (reserved: an agent may not claim it), its writer is
# the owner session, and its TRAITS are proposals in the ``profile_v2``
# bucket (field_path ``profile_v2.<key>``, lens in lens_key) that are
# accepted into the v2 store — never into the v1 columns, which the render
# hold-out does not govern (R2 D3).
IMPORT_REF_PREFIX = "imp:"
V2_BUCKET = "profile_v2"


def import_id_of(source_ref: str | None) -> str | None:
    """The import id an ``imp:<id>`` ref names, else None."""
    ref = (source_ref or "").strip()
    return ref[len(IMPORT_REF_PREFIX):] or None if ref.startswith(IMPORT_REF_PREFIX) else None


def _import_row(db: Any, source_ref: str | None, writer: str | None) -> Any:
    """The person_imports row behind an OWNER's import proposal, else None.
    Both must hold: the row's writer is the owner session, and the import
    exists — a ref alone proves nothing."""
    from okuro.peer.profile_v2.store import origin_of

    iid = import_id_of(source_ref)
    if not iid or origin_of(None, (writer or "").strip()) != "owner":
        return None
    try:
        return db.fetchone("SELECT * FROM person_imports WHERE id = ?", (iid,))
    except Exception:  # noqa: BLE001 — no table (an older DB): no import
        return None


def record_proposal(
    db: Any,
    person_id: str,
    field_path: str,
    value: Any,
    *,
    source_type: str,
    source_ref: str | None,
    confidence: float,
    writer: str | None,
    lens_key: str | None = None,
) -> str:
    """Write ONE pending proposal row (applied=0). Validates the source type
    (a proposal-only type is fine here), clamps the confidence to its tier.
    Does not commit — the caller owns the transaction. Returns the row id."""
    _validate_source(source_type, source_ref, apply=False)
    row_id = _new_id()
    db.execute(
        """INSERT INTO person_sources (
               id, person_id, source_type, source_ref, field_path,
               extracted_value, confidence, applied, lens_key, writer
           ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)""",
        (row_id, person_id, source_type, source_ref, field_path,
         json.dumps(value, default=str), clamp_confidence(source_type, confidence),
         lens_key, writer))
    return row_id


def rejected_before(db: Any, person_id: str, field_path: str, value: Any,
                    lens_key: str | None = None) -> bool:
    """True when the owner already rejected this value for this field (any
    source): a tombstone keeps its hash, and the same claim is not re-opened."""
    raw = json.dumps(value, default=str)
    return db.fetchone(
        "SELECT 1 FROM person_sources WHERE person_id = ? AND field_path = ? "
        "AND lens_key IS ? AND rejected_at IS NOT NULL AND value_sha256 = ? LIMIT 1",
        (person_id, field_path, lens_key, _value_sha(raw))) is not None


def _import_claim(source_type: str, bucket: str, key: str) -> None:
    """The rule an owner IMPORT's v1 proposal is judged by at apply: a
    first-person file type, and a FACT (PA3.2 — traits are v2 proposals)."""
    if source_type not in FIRST_PERSON_SOURCE_TYPES:
        raise ValueError(f"Refused: an import proposal is eml, pdf or notes, not `{source_type}`.")
    if key not in _FACT_KEYS.get(bucket, frozenset()):
        raise ValueError(f"Refused: `{bucket}.{key}` is a trait — an import applies facts "
                         "to the record; its traits are profile proposals.")


def _agent_claim(source_type: str, source_ref: str | None, bucket: str, key: str) -> str:
    """The rule an AGENT's claim is judged by — at proposal AND at apply.

    Returns the type the claim is judged and stored as. Facts-only follows
    the SOURCE, not the declared type (reviewer N4): a web ref (:data:`_WEB_REF`,
    with or without a scheme) is a page someone else wrote, so a declared
    pdf/eml/notes on one is judged — and stored — as ``web``, and any claim on
    one may carry facts only. A
    first-person file type needs a ref that resolves to an ingested file.
    Independent of people.strict: privacy must not ride on a rollback lever
    (critic §8); owner routes keep the strict-gated _fact_filter.

    An ``imp:`` ref is reserved for the owner's imports: an agent claiming
    one would pass its proposal off as the owner's import (W2b).
    """
    if (source_ref or "").strip().startswith(IMPORT_REF_PREFIX):
        raise ValueError(
            f"Refused: `{IMPORT_REF_PREFIX}` refs name the owner's own imports — an agent "
            "cannot claim one. Nothing was written."
        )
    on_web = bool(_WEB_REF.match(source_ref or ""))
    judged = "web" if on_web and source_type in _FILE_SOURCE_TYPES else source_type
    if source_type in _FILE_SOURCE_TYPES and not on_web and not _ingested_file(source_ref):
        raise ValueError(
            f"Refused: a `{source_type}` claim from an agent needs source_url = the id "
            "of an ingested file (file_ingest, file_list) — a file the owner can open. "
            "A web page is source_type 'web' with its URL. Nothing was written."
        )
    if (on_web or judged in FACT_ONLY_SOURCE_TYPES) and key not in _FACT_KEYS.get(bucket, frozenset()):
        facts = ", ".join(f"cognitive.{k}" for k in sorted(_FACT_KEYS["cognitive"]))
        where = (f"a {source_type} source (a page someone else wrote)"
                 if source_type in FACT_ONLY_SOURCE_TYPES else
                 f"an http(s) page (declared `{source_type}`) — a page someone else wrote —")
        raise ValueError(
            f"Refused: `{bucket}.{key}` is a trait — {where} may carry facts only: "
            f"{facts}. Nothing was written."
        )
    return judged


def _refuse_slider_path(field_path: str) -> None:
    """Sliders have one typed writer; a source row must not route around it —
    at any depth (``cognitive.sliders.rational`` would write a literal key
    ``"sliders.rational"`` beside the real vector), and under its other names
    (a lens is a context's slider set, slider_provenance their confidence)."""
    bucket, _, key = field_path.partition(".")
    if bucket == "cognitive" and key.split(".", 1)[0] in (
            "sliders", "slider_provenance", "lenses"):
        raise ValueError(
            f"Refused: `{field_path}` is written through person_update_sliders "
            "(validation and per-axis provenance), not as a source claim."
        )


class ProposalApplied(ValueError):
    """The source row is already applied (→ 409)."""

    status_code = 409


class PersonInactive(ValueError):
    """The person is removed or merged away (→ 409): a claim about them
    would land on a record nothing reads."""

    status_code = 409


def _require_active(person_id: str, row: Any = None) -> None:
    """LookupError for no such person, PersonInactive for ``active = 0``."""
    if row is None:
        from okuro.db import get_db

        row = get_db().fetchone("SELECT active FROM persons WHERE id = ?", (person_id,))
    if not row:
        raise LookupError(f"Person not found: {person_id}")
    if not row["active"]:
        raise PersonInactive(
            f"Refused: `{person_id}` is inactive (removed, or merged into another "
            "record) — nothing was written. Find the current record with "
            "person_match and use that one."
        )


def _owner_fact_guard(db: Any, person_id: str, field_path: str, value: Any,
                      replace: bool) -> str | None:
    """NO SILENT OVERWRITE for an import's FACT (owner decision ed15516e,
    class scope), by THE rules in store: :func:`store.capture_outcome` =
    same_value_kept + capture_refusal, over who stands behind the stored
    value (:func:`stored_fact`, rule_origin). Returns ``"unchanged"`` (the
    same value: claim the proposal, write nothing, keep the origin) or None
    (write); raises ProvenanceConflict 409 ``owner_value_exists`` (the owner's
    fact, or one no ledger row explains; ``replace`` lifts it) or
    ``person_authored`` (never lifted) — same codes, same replace semantics
    and same entry shape (store.capture_conflict) as a v2 value."""
    from okuro.peer.profile_v2.store import (
        UNCHANGED, ProvenanceConflict, capture_conflict, capture_outcome)

    cur = _current(db, person_id, field_path)
    if not cur:
        return None
    rule_origin = stored_fact(db, person_id, field_path, cur["value"])["rule_origin"]
    outcome = capture_outcome(rule_origin, same=cur["value"] == value, replace=replace)
    if outcome in (None, UNCHANGED):
        return outcome
    raise ProvenanceConflict([capture_conflict(
        field_path, None, outcome, existing_source=cur["source_class"], existing_writer=None,
        existing_origin=cur["origin"], existing_value=cur["value"], new_value=value)])


def _apply_import_trait(person_id: str, source_id: str, *, replace: bool) -> dict[str, Any]:
    """Accept one import TRAIT proposal (bucket profile_v2) into the v2 store.

    Writes the value through store.write_values — THE write path, so its
    rules bind (owner decision ed15516e, critique B1): source ``your_view``
    (the owner's reading, never ``observed``), writer ``import:<import id>``
    (origin ``import``; see peer.scope RENDER_HOLD_OUT), no silent
    replace of a value the owner or the person set (409 owner_value_exists /
    person_authored; ``replace`` lifts the owner rule only). An identical
    value keeps the existing origin ("unchanged").

    No applied ledger copy: the v2 store is its own ledger (value + history,
    tagged ``your_view@import:<id>``). The proposal leaves the queue by
    pointing ``superseded_by`` at itself — the column is a self-FK, so it
    must name a person_sources row.

    WHAT IT REPLACED (delta review 2 DD1, ruling A): the row the write went
    over (any origin — the owner's on replace, a survey or agent value by the
    rank rules) is kept on the import's item, so Remove restores it.
    """
    from okuro.db import get_db
    from okuro.peer.persons import emit_person_event
    from okuro.peer.profile_v2 import registry as R
    from okuro.peer.profile_v2.store import (
        DEFAULT_CONFIDENCE, IMPORT_WRITER_PREFIX, Write, encode_value, write_values)

    db = get_db()
    row = db.fetchone("SELECT * FROM person_sources WHERE id = ? AND person_id = ?",
                      (source_id, person_id))
    if not row:
        raise LookupError(f"No source `{source_id}` for {person_id}")
    if row["applied"] or row["superseded_by"] or row["rejected_at"]:
        raise ProposalApplied(f"Source `{source_id}` is already applied")
    imp = _import_row(db, row["source_ref"], row["writer"])
    key = row["field_path"].partition(".")[2]
    if imp is None or row["axis"] or key not in R.IMPORT_KEYS:
        raise ValueError(f"Source `{source_id}` ({row['field_path']}) is not a proposal "
                         "this path can apply")
    _require_active(person_id)
    lens = row["lens_key"] or "all"
    value = encode_value(key, json.loads(row["extracted_value"]), "your_view", lens)
    replaced: dict[str, dict[str, Any]] = {}
    outcome = write_values(person_id, lens, [Write(
        key, value, "your_view", DEFAULT_CONFIDENCE["your_view"],
        f"{IMPORT_WRITER_PREFIX}{imp['id']}")], replace_owner=bool(replace),
        replaced=replaced)[key]
    with db.write() as conn:
        if key in replaced:
            from okuro.peer.person_imports import record_replaced

            record_replaced(db, imp["id"], source_id, replaced[key])
        claimed = conn.execute(
            "UPDATE person_sources SET superseded_by = id WHERE id = ? AND applied = 0 "
            "AND superseded_by IS NULL AND rejected_at IS NULL", (source_id,)).rowcount
        if claimed != 1:
            raise ProposalApplied(f"Source `{source_id}` is already applied")
        if outcome != "unchanged":
            emit_person_event(db, person_id, "updated", row["writer"] or "")
    return {"source_id": source_id, "applied_id": source_id,
            "fields_changed": [] if outcome == "unchanged" else [row["field_path"]],
            "outcome": outcome, "key": key, "lens": lens}


def apply_source_proposal(person_id: str, source_id: str, *,
                          replace: bool = False) -> dict[str, Any]:
    """The OWNER applies one proposed source row (applied=0) to the person.

    Re-runs the gates — the tier rules (an ``inferred`` signal stays a
    proposal) and the agent-claim rule (:func:`_agent_claim`) — then
    merges the value into persons.{communication,cognitive} (the key's whole
    value is replaced, as in :func:`apply_profile_delta`). No MCP tool calls
    this; the route that does is localhost + bearer, which any same-host
    agent also holds (memory efdfdca8) — owner-session-only is PEOPLE-NG work.

    The apply writes a FRESH applied copy of the row (new id, new
    created_at) and points the proposal's ``superseded_by`` at it. The
    rebuild after a remove_source replays the latest applied row; with the
    proposal's own, older created_at, removing an older source used to
    silently revert the owner's choice (review d0b98d51 M3). Everything —
    the check, the copy, the claim, the column update and the change event —
    is one write transaction, so two applies land once (m1).

    Raises LookupError (no such person / row), ProposalApplied, PersonInactive
    (a merge moves pending proposals to the kept person), or the gates'
    ValueError. Returns ``{source_id, applied_id, fields_changed}``.

    IMPORTS (W2b). A trait proposal of an owner import (bucket profile_v2)
    is accepted into the v2 store (:func:`_apply_import_trait`). An import's
    FACT applies here under the import rule (:func:`_import_claim`) and never
    silently replaces a fact the owner or the person set (409
    owner_value_exists; ``replace`` is the owner's explicit yes). Every other
    pending row is an agent's proposal, judged by the agent rule.
    """
    from okuro.db import get_db
    from okuro.peer.persons import emit_person_event

    db = get_db()
    head = db.fetchone("SELECT field_path FROM person_sources WHERE id = ? AND person_id = ?",
                       (source_id, person_id))
    if head and (head["field_path"] or "").partition(".")[0] == V2_BUCKET:
        return _apply_import_trait(person_id, source_id, replace=replace)
    with db.write() as conn:
        row = conn.execute("SELECT * FROM person_sources WHERE id = ? AND person_id = ?",
                           (source_id, person_id)).fetchone()
        if not row:
            raise LookupError(f"No source `{source_id}` for {person_id}")
        if row["applied"] or row["superseded_by"]:
            raise ProposalApplied(f"Source `{source_id}` is already applied")
        bucket, _, key = row["field_path"].partition(".")
        if bucket not in ("communication", "cognitive") or not key or row["axis"]:
            raise ValueError(f"Source `{source_id}` ({row['field_path']}) is not a proposal "
                             "this path can apply")
        _refuse_slider_path(row["field_path"])
        value = json.loads(row["extracted_value"])
        _validate_source(row["source_type"], row["source_ref"], apply=True)
        imported = _import_row(db, row["source_ref"], row["writer"]) is not None
        outcome = None
        if imported:
            # The owner's import: facts only, never over the owner's own fact.
            _import_claim(row["source_type"], bucket, key)
            outcome = _owner_fact_guard(db, person_id, row["field_path"], value, replace)
        else:
            # Every other applied=0 row is an agent's proposal, so the agent
            # rule decides — not the declared type.
            _agent_claim(row["source_type"], row["source_ref"], bucket, key)
        person = conn.execute(f"SELECT {bucket}, active FROM persons WHERE id = ?",
                              (person_id,)).fetchone()
        _require_active(person_id, person)
        if outcome == "unchanged":
            # The same value (review 5e3d9bdc F1): no ledger copy, no column
            # write, no relabel — the proposal leaves the queue pointing at
            # itself, as an accepted import trait does.
            claimed = conn.execute(
                "UPDATE person_sources SET superseded_by = id WHERE id = ? AND applied = 0 "
                "AND superseded_by IS NULL AND rejected_at IS NULL", (source_id,)).rowcount
            if claimed != 1:
                raise ProposalApplied(f"Source `{source_id}` is already applied")
            return {"source_id": source_id, "applied_id": source_id, "fields_changed": [],
                    "outcome": "unchanged"}
        try:
            before = json.loads(person[bucket] or "{}").get(key)
        except (TypeError, json.JSONDecodeError, AttributeError):
            before = None
        prior = stored_fact(db, person_id, row["field_path"], before)
        if prior is not None and not prior["explained"]:
            # Review c3a38cf3 DM1 (class: a fact write that leaves no record of
            # what it replaced): a stored value no ledger row explains is the
            # owner's (stored_fact) — write it as the owner's applied row
            # BEFORE the new copy, so a later Remove of this source rebuilds
            # it instead of clearing the field.
            from okuro.peer.profile_v2.store import OWNER_WRITER

            record_applied_value(db, person_id, row["field_path"], before,
                                 source_type="owner",
                                 source_ref=f"{BACKFILL_REF_PREFIX}replaced-by:{source_id}",
                                 confidence=1.0, writer=OWNER_WRITER)

        applied_id = record_applied_value(
            db, person_id, row["field_path"], value, source_type=row["source_type"],
            source_ref=row["source_ref"], confidence=row["confidence"],
            writer=row["writer"])
        claimed = conn.execute(
            "UPDATE person_sources SET superseded_by = ? "
            "WHERE id = ? AND applied = 0 AND superseded_by IS NULL",
            (applied_id, source_id)).rowcount
        if claimed != 1:   # rolls the copy back with the transaction
            raise ProposalApplied(f"Source `{source_id}` is already applied")
        try:
            current = json.loads(person[bucket] or "{}")
        except (TypeError, json.JSONDecodeError):
            current = {}
        current[key] = value
        conn.execute(f"UPDATE persons SET {bucket} = ?, updated_at = datetime('now') "
                     "WHERE id = ?", (json.dumps(current), person_id))
        # Every fact apply records what it replaced (review c3a38cf3 DM1, class).
        record_history(db, person_id, row["field_path"], old_value=before, new_value=value,
                       source=f"accept:{row['source_type']}@{row['writer'] or 'unattributed'}")
        emit_person_event(db, person_id, "updated", "web")

    try:  # best-effort re-embed, as in apply_profile_delta
        from okuro.peer.persons import _embed_person

        r = db.fetchone("SELECT display_name, organization, role, notes, tags "
                        "FROM persons WHERE id = ?", (person_id,))
        _embed_person(person_id, r["display_name"], r["organization"], r["role"],
                      r["notes"], json.loads(r["tags"] or "[]"))
    except Exception as exc:  # pragma: no cover — embed is best-effort
        log.debug("re-embed after proposal apply failed: %s", exc)
    out = {"source_id": source_id, "applied_id": applied_id,
           "fields_changed": [row["field_path"]]}
    if imported:
        out["outcome"] = "written"
    return out


# ── the owner's review queue (RQ, frozen shapes v1 §5.6) ────────────


class ProposalNotPending(ValueError):
    """The row is applied, superseded or rejected already (→ 409 not_pending)."""

    status_code = 409

    def __init__(self, source_id: str):
        self.detail = {"code": "not_pending",
                       "message": f"Source `{source_id}` is not a pending proposal."}
        super().__init__(self.detail["message"])


_PENDING = "applied = 0 AND superseded_by IS NULL AND rejected_at IS NULL"


def field_label(field_path: str) -> str:
    """The words for a ledger field ("cognitive.profession" → "Profession"): the
    ONE label — Proposal.field_label and B2's Owner360 facts[].field_label."""
    return field_path.split(".", 1)[-1].replace("_", " ").capitalize()


def _current_v2(db: Any, person_id: str, key: str, lens: str | None) -> dict[str, Any] | None:
    """What governs a profile_v2 proposal's key now — the OWNER's reader
    (include_held: the owner sees a held-out value). ``source_class`` is
    None: a v2 value carries its own source and origin."""
    from okuro.peer.profile_v2.select import merged_rows
    from okuro.peer.profile_v2.store import origin_of
    from okuro.peer.scope import held_out_for
    from okuro.peer.stamps import iso_z

    try:
        rows = merged_rows(person_id, lens or "all", db=db, include_held=True)
    except Exception:  # noqa: BLE001 — a hat that is gone: nothing governs
        return None
    r = rows.get(key)
    if not r:
        return None
    return {"value": r["value"], "source_class": None, "source": r["source"],
            "origin": origin_of(r["source"], r["writer"]), "at": iso_z(r["updated_at"]),
            "accepted": False,
            "held_out": held_out_for(person_id, db=db)(r["source"], r["writer"])}


def ledger_says(row: Any, stored: Any) -> bool:
    """The ledger row still describes the stored value. When it does not,
    someone wrote the column after the row — the owner's PUT /api/people
    writes no ledger row (delta review R1b) — so the row is not the value's."""
    try:
        return json.loads(row["extracted_value"]) == stored
    except (TypeError, ValueError, KeyError):
        return False


# Who the RULES hold behind a stored v1 value that no applied row explains:
# the owner's edit (PUT /api/people writes no ledger row) or a pre-ledger write.
UNEXPLAINED_RULE_ORIGIN = "owner"
# The DM1 backfill's ledger ref: an unexplained value written as the owner's
# row before an accept replaced it (apply_source_proposal).
BACKFILL_REF_PREFIX = "backfill:"
# What such a value says about itself (delta review 2 dd2): the owner's, but
# from before sources were tracked — never a claim the owner set it here.
NOTE_BEFORE_SOURCES = "from before sources were tracked"


def stored_fact(db: Any, person_id: str, field_path: str, stored: Any) -> dict[str, Any] | None:
    """THE answer to "who stands behind the stored value of a v1 field"
    (review 5e3d9bdc F2) — read by Proposal.current (:func:`_current`),
    persons._field_confidence and the import-fact guard, so they never disagree.

    None when nothing is stored. Else ``{explained, origin, source_class, at,
    accepted, confidence, rule_origin, source_note}``:
      * explained — the latest applied wholesale row still holds the stored
        value (:func:`ledger_says`); that row is then the value's: its origin
        (store.origin_of_source_row), class, time and confidence;
      * unexplained — no such row, or a later write the ledger never saw:
        DISPLAY ``origin`` "unknown" / ``source_class`` "unsourced" (who wrote
        it is not known), but the RULES read ``rule_origin`` "owner" and
        ``confidence`` 1.0 — fail closed: an agent never replaces it, a
        capture tool refuses with owner_value_exists.
      * source_note — :data:`NOTE_BEFORE_SOURCES` when the explaining row is
        the DM1 backfill (origin owner, value from before sources were
        tracked; delta review 2 dd2), else None.
    """
    if stored is None:
        return None
    from okuro.peer.profile_v2.store import accepted_fact, origin_of_source_row, source_class_of
    from okuro.peer.stamps import iso_z

    led = db.fetchone(
        "SELECT source_type, source_ref, writer, created_at, confidence, extracted_value "
        "FROM person_sources "
        "WHERE person_id = ? AND field_path = ? AND applied = 1 AND axis IS NULL "
        "AND lens_key IS NULL ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (person_id, field_path))
    if led and ledger_says(led, stored):
        origin = origin_of_source_row(led["source_type"], led["writer"])
        return {"explained": True, "origin": origin,
                "source_class": source_class_of(led["source_type"]),
                "at": iso_z(led["created_at"]), "accepted": accepted_fact(origin),
                "confidence": 1.0 if led["confidence"] is None else float(led["confidence"]),
                "rule_origin": origin,
                "source_note": NOTE_BEFORE_SOURCES if str(led["source_ref"] or "").startswith(
                    BACKFILL_REF_PREFIX) else None}
    return {"explained": False, "origin": "unknown", "source_class": "unsourced", "at": None,
            "accepted": False, "confidence": 1.0, "rule_origin": UNEXPLAINED_RULE_ORIGIN,
            "source_note": None}


def _current(db: Any, person_id: str, field_path: str,
             lens_key: str | None = None) -> dict[str, Any] | None:
    bucket, _, key = field_path.partition(".")
    if bucket == V2_BUCKET:
        return _current_v2(db, person_id, key, lens_key)
    if bucket not in ("communication", "cognitive"):
        return None
    row = db.fetchone(f"SELECT {bucket} FROM persons WHERE id = ?", (person_id,))
    try:
        stored = (json.loads(row[bucket]) if row and row[bucket] else {}).get(key)
    except (TypeError, json.JSONDecodeError):
        stored = None
    sf = stored_fact(db, person_id, field_path, stored)
    if sf is None:
        return None
    # the ONE attribution (stored_fact): a stored value no ledger row explains
    # is "unsourced" (before provenance), never accepted
    return {"value": stored, "source_class": sf["source_class"], "origin": sf["origin"],
            "at": sf["at"], "accepted": sf["accepted"], "source_note": sf["source_note"]}


def _import_meta(db: Any, r: Any) -> tuple[str, dict[str, Any] | None, str | None]:
    """``(proposed_by, import, evidence)`` for one proposal row (W2b): an
    owner import names its import (no text) and the item's evidence quote;
    an owner-written row that is no import is ``owner`` (PA3.2's queue);
    everything else is an agent's."""
    from okuro.peer.profile_v2.store import origin_of_stored_label
    from okuro.peer.stamps import iso_z

    imp = _import_row(db, r["source_ref"], r["writer"])
    if imp is None:
        owner = origin_of_stored_label(r["writer"]) == "owner"
        return ("owner" if owner else "agent"), None, None
    quote = None
    try:
        for item in json.loads(imp["evidence"] or "[]"):
            if item.get("source_id") == r["id"]:
                quote = item.get("quote")
                break
    except (TypeError, json.JSONDecodeError):
        quote = None
    return "import", {"id": imp["id"], "kind": imp["kind"], "filename": imp["filename"],
                      "source_type": imp["source_type"],
                      "collected_from": imp["collected_from"],
                      "created_at": iso_z(imp["created_at"])}, quote


def list_proposals(person_id: str | None = None, status: str = "pending") -> list[dict[str, Any]]:
    """The owner's queue: one entry per cluster of identical claims
    (person, field, lens, value), oldest first; ``count`` is how many sources
    make the claim (dedupe is per source, review m-7). ``status`` is pending
    or rejected.

    W2b adds, per entry: ``proposed_by`` (agent · import · owner),
    ``import`` (the import's id, kind, file name, attestation — never its
    text) and ``evidence`` (the item's ≤280-char quote) for an import row,
    else null; ``lens_key`` and ``profile_key`` for a profile_v2 trait
    (``current`` then reads the v2 value through the owner's reader)."""
    from okuro.db import get_db
    from okuro.peer.stamps import iso_z

    if status not in ("pending", "rejected"):
        raise ValueError("status must be pending or rejected")
    db = get_db()
    where = ("s.applied = 0 AND s.superseded_by IS NULL AND s.rejected_at IS NULL"
             if status == "pending" else "s.rejected_at IS NOT NULL")
    sql = (f"SELECT s.*, p.display_name FROM person_sources s "
           f"JOIN persons p ON p.id = s.person_id WHERE {where}")
    params: tuple = ()
    if person_id:
        sql += " AND s.person_id = ?"
        params = (person_id,)
    sql += " ORDER BY s.created_at, s.rowid"
    clusters: dict[tuple, dict[str, Any]] = {}
    for r in db.fetchall(sql, params):
        ident = r["value_sha256"] if status == "rejected" else r["extracted_value"]
        k = (r["person_id"], r["field_path"], r["lens_key"], ident)
        if k in clusters:
            clusters[k]["ids"].append(r["id"])
            clusters[k]["count"] += 1
            continue
        try:
            value = json.loads(r["extracted_value"])
        except (TypeError, json.JSONDecodeError):
            value = r["extracted_value"]
        spec = SOURCE_TIERS.get(r["source_type"])
        proposed_by, imp, evidence = _import_meta(db, r)
        bucket, _, key = (r["field_path"] or "").partition(".")
        clusters[k] = {
            "id": r["id"], "ids": [r["id"]], "count": 1,
            "person": {"id": r["person_id"], "display_name": r["display_name"]},
            "field_path": r["field_path"], "field_label": field_label(r["field_path"]),
            "value": value,
            "current": _current(db, r["person_id"], r["field_path"], r["lens_key"]),
            "source_type": r["source_type"], "source_ref": r["source_ref"],
            "confidence": r["confidence"], "tier": spec.tier if spec else None,
            "writer": r["writer"], "created_at": iso_z(r["created_at"]),
            "proposed_by": proposed_by, "import": imp, "evidence": evidence,
            "lens_key": r["lens_key"],
            "profile_key": key if bucket == V2_BUCKET else None,
        }
    return list(clusters.values())


def _cluster(db: Any, person_id: str, source_id: str) -> tuple[Any, list[str]]:
    row = db.fetchone("SELECT * FROM person_sources WHERE id = ? AND person_id = ?",
                      (source_id, person_id))
    if not row:
        raise LookupError(f"No source `{source_id}` for {person_id}")
    if row["applied"] or row["superseded_by"] or row["rejected_at"]:
        raise ProposalNotPending(source_id)
    ids = [r["id"] for r in db.fetchall(
        f"SELECT id FROM person_sources WHERE person_id = ? AND field_path = ? "
        f"AND lens_key IS ? AND extracted_value = ? AND {_PENDING} ORDER BY created_at, rowid",
        (person_id, row["field_path"], row["lens_key"], row["extracted_value"]))]
    return row, ids


def apply_proposal_cluster(person_id: str, source_id: str, *,
                           replace: bool = False) -> dict[str, Any]:
    """Apply one proposal (``apply_source_proposal``, gates and all) and point
    the rest of its cluster at the applied copy. → {applied, superseded_ids}.
    ``replace`` is the owner's explicit "Replace yours?" for an import
    (owner decision ed15516e); an agent's proposal ignores it."""
    from okuro.db import get_db

    db = get_db()
    _row, ids = _cluster(db, person_id, source_id)
    applied = apply_source_proposal(person_id, source_id, replace=replace)
    rest = [i for i in ids if i != source_id]
    if rest:
        with db.write() as conn:
            marks = ", ".join("?" for _ in rest)
            conn.execute(f"UPDATE person_sources SET superseded_by = ? WHERE id IN ({marks}) "
                         f"AND {_PENDING}", (applied["applied_id"], *rest))
    return {"applied": applied, "superseded_ids": rest}


def reject_proposal_cluster(person_id: str, source_id: str) -> dict[str, Any]:
    """Reject a proposal and its whole cluster: each row keeps its coordinates
    and the hash of its value, the value itself is wiped (a tombstone), and
    person_source_add never writes the same claim again. → {rejected_ids}."""
    from okuro.db import get_db

    db = get_db()
    row, ids = _cluster(db, person_id, source_id)
    sha = _value_sha(row["extracted_value"])
    with db.write() as conn:
        marks = ", ".join("?" for _ in ids)
        conn.execute(
            f"UPDATE person_sources SET rejected_at = datetime('now'), value_sha256 = ?, "
            f"extracted_value = 'null' WHERE id IN ({marks}) AND {_PENDING}", (sha, *ids))
    return {"rejected_ids": ids}


# ── Provenance listing ──────────────────────────────────────────────


def list_sources(person_id: str, applied_only: bool = True) -> list[dict[str, Any]]:
    """List the provenance rows for a person — used by the UI chip row.

    Returns newest-first; same field_path may appear multiple times across
    source_types (presets get superseded by self-report, etc).
    """
    from okuro.db import get_db

    db = get_db()
    sql = (
        "SELECT id, source_type, source_ref, field_path, extracted_value, "
        "confidence, applied, superseded_by, created_at, writer, rejected_at "
        "FROM person_sources WHERE person_id = ?"
    )
    params: tuple = (person_id,)
    if applied_only:
        sql += " AND applied = 1"
    # Same tie-break as _rebuild_person_columns, so what the list shows as
    # newest is the row a rebuild would actually replay.
    sql += " ORDER BY created_at DESC, rowid DESC"

    rows = db.fetchall(sql, params)
    out = []
    for r in rows:
        item = dict(r)
        try:
            item["extracted_value"] = json.loads(item.get("extracted_value") or "null")
        except (TypeError, json.JSONDecodeError):
            pass
        out.append(item)
    return out


def list_source_groups(person_id: str) -> list[dict[str, Any]]:
    """Group a person's applied provenance rows by (source_type, source_ref).

    One entry per uploaded file / preset / questionnaire — the removable unit
    the Enrich panel shows. Newest-first by the group's latest write.
    """
    from okuro.db import get_db

    db = get_db()
    rows = db.fetchall(
        "SELECT source_type, source_ref, COUNT(*) AS field_count, "
        "MAX(created_at) AS latest_at, MIN(confidence) AS confidence, "
        "GROUP_CONCAT(field_path) AS fields "
        "FROM person_sources WHERE person_id = ? AND applied = 1 "
        "GROUP BY source_type, source_ref "
        "ORDER BY latest_at DESC",
        (person_id,),
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        raw = item.pop("fields", "") or ""
        item["fields"] = [f for f in raw.split(",") if f]
        out.append(item)
    return out


# The source types the RETIRED v1 writers stored: apply-preset wrote `preset`;
# POST /api/people/{id}/sources wrote the file's type (eml, pdf, notes) or a
# caller-chosen one (R2 D2). Counted apart so the owner sees what is legacy.
RETIRED_V1_SOURCE_TYPES: tuple[str, ...] = ("eml", "notes", "pdf", "preset")


def legacy_source_counts() -> dict[str, Any]:
    """COUNTS ONLY (owner decision ed15516e (2), critique H1): the applied
    person_sources rows behind the v1 columns of ACTIVE persons, by
    source_type and by scope (professional · private · synthetic) — rows and
    persons per cell. No name, id, value or ref leaves here. An import's
    applied facts (ref ``imp:``) are new, not legacy, and are not counted."""
    from okuro.db import get_db
    from okuro.peer.scope import scopes

    db = get_db()
    rows = db.fetchall(
        "SELECT s.person_id, s.source_type, COUNT(*) AS n FROM person_sources s "
        "JOIN persons p ON p.id = s.person_id WHERE s.applied = 1 AND p.active = 1 "
        "AND (s.field_path LIKE 'communication.%' OR s.field_path LIKE 'cognitive.%') "
        "AND (s.source_ref IS NULL OR s.source_ref NOT LIKE ?) "
        "GROUP BY s.person_id, s.source_type", (f"{IMPORT_REF_PREFIX}%",))
    scope_of = scopes({r["person_id"] for r in rows}, db=db)
    names = ("professional", "private", "synthetic")
    by_type: dict[str, dict[str, Any]] = {}
    people: dict[str, set] = {}
    for r in rows:
        t = r["source_type"]
        sc = scope_of.get(r["person_id"], "professional")
        e = by_type.setdefault(t, {
            "source_type": t, "retired_writer": t in RETIRED_V1_SOURCE_TYPES,
            "rows": 0, "persons": 0,
            "by_scope": {n: {"rows": 0, "persons": 0} for n in names}})
        e["rows"] += r["n"]
        e["persons"] += 1
        e["by_scope"][sc]["rows"] += r["n"]
        e["by_scope"][sc]["persons"] += 1
        people.setdefault(sc, set()).add(r["person_id"])
    from okuro.peer.profile_v2.store import source_class_of

    for e in by_type.values():
        e["source_class"] = source_class_of(e["source_type"])
    return {
        "level": "owner",
        "by_source_type": sorted(by_type.values(), key=lambda e: (-e["rows"], e["source_type"])),
        "totals": {"rows": sum(e["rows"] for e in by_type.values()),
                   "persons": len({r["person_id"] for r in rows}),
                   "by_scope": {n: len(people.get(n, ())) for n in names}},
        "retired_writer_types": list(RETIRED_V1_SOURCE_TYPES),
    }


def _rebuild_person_columns(db: Any, person_id: str, field_paths: list[str]) -> list[str]:
    """Recompute `field_paths` on persons.{communication,cognitive} from the
    remaining applied source rows. Latest applied row wins; a field with no
    surviving source is dropped. Returns the field_paths actually reverted.

    Assumes the caller already deleted the rows being removed and holds an open
    transaction (commit is the caller's responsibility).
    """
    row = db.fetchone(
        "SELECT communication, cognitive FROM persons WHERE id = ?", (person_id,)
    )
    if not row:
        return []
    current: dict[str, dict] = {}
    for col in ("communication", "cognitive"):
        raw = row[col] if col in row.keys() else None
        try:
            current[col] = json.loads(raw) if raw else {}
        except (TypeError, json.JSONDecodeError):
            current[col] = {}

    reverted: list[str] = []
    for field_path in field_paths:
        if "." not in field_path:
            continue
        bucket, key = field_path.split(".", 1)
        if bucket not in current:
            continue
        # created_at is second-granularity (`datetime('now')`), so "latest
        # applied row wins" was decided by an ambiguous key: two writes in
        # the same second tied, and the rebuild could resurrect the OLDER
        # value — silently reverting a field to a superseded state. rowid
        # is monotonic per insert and breaks the tie the way wall-clock
        # intended.
        # THREE-level rows first (migration 127). cognitive.lenses is
        # {lens_key: {axis: value}}; rebuilding it with the per-axis branch
        # below would collapse every lens into one axis dict — the exact
        # corruption the lens_key column exists to prevent.
        per_lens = db.fetchall(
            "SELECT lens_key, axis, extracted_value FROM person_sources "
            "WHERE person_id = ? AND field_path = ? AND applied = 1 "
            "AND lens_key IS NOT NULL AND axis IS NOT NULL "
            "ORDER BY created_at ASC, rowid ASC",
            (person_id, field_path),
        )
        if per_lens:
            lenses: dict[str, dict[str, Any]] = {}
            for r in per_lens:
                try:
                    lenses.setdefault(r["lens_key"], {})[r["axis"]] = json.loads(
                        r["extracted_value"])
                except (TypeError, json.JSONDecodeError):
                    continue
            if lenses:
                current[bucket][key] = lenses
            else:
                current[bucket].pop(key, None)
            reverted.append(field_path)
            continue

        per_axis = db.fetchall(
            "SELECT axis, extracted_value FROM person_sources "
            "WHERE person_id = ? AND field_path = ? AND applied = 1 "
            "AND axis IS NOT NULL AND lens_key IS NULL "
            "ORDER BY created_at ASC, rowid ASC",
            (person_id, field_path),
        )
        if per_axis:
            # Per-axis rows (migration 123): rebuild the dict axis by axis,
            # last writer per axis wins. A wholesale replay here would be the
            # bug this shape exists to remove — it would drop every axis whose
            # row happened to be older than some other axis's row.
            rebuilt: dict[str, Any] = {}
            for r in per_axis:
                try:
                    rebuilt[r["axis"]] = json.loads(r["extracted_value"])
                except (TypeError, json.JSONDecodeError):
                    continue
            if rebuilt:
                current[bucket][key] = rebuilt
            else:
                current[bucket].pop(key, None)
            reverted.append(field_path)
            continue

        survivor = db.fetchone(
            "SELECT extracted_value FROM person_sources "
            "WHERE person_id = ? AND field_path = ? AND applied = 1 "
            "AND axis IS NULL "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (person_id, field_path),
        )
        if survivor:
            try:
                current[bucket][key] = json.loads(survivor["extracted_value"])
            except (TypeError, json.JSONDecodeError):
                current[bucket].pop(key, None)
        else:
            current[bucket].pop(key, None)
        reverted.append(field_path)

    db.execute(
        "UPDATE persons SET communication = ?, cognitive = ?, "
        "updated_at = datetime('now') WHERE id = ?",
        (json.dumps(current["communication"]), json.dumps(current["cognitive"]), person_id),
    )
    return reverted


def _column_values(db: Any, person_id: str, field_paths: list[str]) -> dict[str, Any]:
    """``{field_path: value}`` read from persons.{communication,cognitive}."""
    row = db.fetchone("SELECT communication, cognitive FROM persons WHERE id = ?", (person_id,))
    cols: dict[str, dict] = {}
    for col in ("communication", "cognitive"):
        try:
            cols[col] = json.loads(row[col]) if row and row[col] else {}
        except (TypeError, json.JSONDecodeError):
            cols[col] = {}
    out: dict[str, Any] = {}
    for fp in field_paths:
        bucket, _, key = fp.partition(".")
        if bucket in cols:
            out[fp] = cols[bucket].get(key)
    return out


def _json_or_raw(raw: Any) -> Any:
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return raw


def _clear_import_values(db: Any, person_id: str, source_ref: str | None, source_type: str,
                         writer: str | None) -> tuple[list[str], list[str]]:
    """For an ``imp:<id>`` group, every v2 value whose CURRENT row was written
    by that import (writer ``import:<id>``) is undone, with a history row
    each (``remove:<type>@<writer>``):
      * RESTORED when the accept wrote over a row (delta review 2 DD1, ruling
        A — one Remove semantics for facts and values): that row comes back
        exactly as it was (value, source, confidence, writer, time, the
        owner's confirmed_at);
      * CLEARED when the key was empty before the import.
    A value the owner or the person wrote after the import has another
    writer and is never touched. Runs inside the caller's transaction.
    Returns ``(cleared, restored)``, each ``["profile_v2.<lens>.<key>", ...]``."""
    from okuro.peer.person_imports import replaced_rows
    from okuro.peer.profile_v2.store import IMPORT_WRITER_PREFIX

    iid = import_id_of(source_ref)
    if not iid:
        return [], []
    mine = f"{IMPORT_WRITER_PREFIX}{iid}"
    tag = f"remove:{source_type}@{writer or 'unattributed'}"
    before = replaced_rows(db, iid)
    cleared: list[str] = []
    restored: list[str] = []
    for r in db.fetchall(
            "SELECT lens, key, value, source FROM person_profile_values "
            "WHERE person_id = ? AND writer = ? ORDER BY lens, key", (person_id, mine)):
        prev = before.get((r["key"], r["lens"]))
        if prev is not None:
            # confirmed_at (migration 274): the owner's "still true" date comes
            # back with the row; a record kept before 274 has none (NULL).
            db.execute("UPDATE person_profile_values SET value = ?, source = ?, confidence = ?, "
                       "writer = ?, updated_at = ?, confirmed_at = ? WHERE person_id = ? "
                       "AND lens = ? AND key = ? AND writer = ?",
                       (prev["value"], prev["source"], prev["confidence"], prev["writer"],
                        prev["updated_at"], prev.get("confirmed_at"), person_id, r["lens"],
                        r["key"], mine))
            new_value = {"value": _json_or_raw(prev["value"]), "source": prev["source"]}
            restored.append(f"profile_v2.{r['lens']}.{r['key']}")
        else:
            db.execute("DELETE FROM person_profile_values WHERE person_id = ? AND lens = ? "
                       "AND key = ? AND writer = ?", (person_id, r["lens"], r["key"], mine))
            new_value = None
            cleared.append(f"profile_v2.{r['lens']}.{r['key']}")
        record_history(db, person_id, f"profile_v2.{r['lens']}", axis=r["key"],
                       old_value={"value": _json_or_raw(r["value"]), "source": r["source"]},
                       new_value=new_value, source=tag)
    return cleared, restored


class ImportPurged(ValueError):
    """Remove on the group of an import whose record was PURGED (delta review 3
    m2): its undo ended with the record — the values it replaced are gone —
    so nothing is touched (→ 410 import_purged)."""

    status_code = 410

    def __init__(self, import_id: str):
        self.detail = {"code": "import_purged",
                       "message": "This import was deleted for good, so its undo ended. "
                                  "Edit the value in Profile."}
        super().__init__(f"{import_id}: {self.detail['message']}")


def remove_source(
    person_id: str, source_type: str, source_ref: str | None,
    *, writer: str | None = None,
) -> dict[str, Any]:
    """Delete one source group and revert the fields it set.

    Deletes every person_sources row matching (person_id, source_type,
    source_ref), then rebuilds each affected field from the remaining applied
    sources (latest wins; orphaned fields are cleared). Re-embeds the person.

    One transaction (W2b): the delete, the rebuild, a person_profile_history
    row per field whose value the revert changed (source
    ``remove:<source_type>@<writer>``) and the change event. ``writer`` is
    the caller's session (the route passes the owner session's).

    AN IMPORT'S GROUP (``imp:<id>``) is a complete undo of what the owner
    accepted from it: the accepted facts (applied copies + the proposals
    pointing at them, reverted — a fact it replaced is rebuilt) AND the v2
    values whose current row the import wrote (:func:`_clear_import_values`:
    a value it replaced is restored, else cleared) — never its pending items
    or tombstones, never a value changed after the import. The v2 half runs
    for any ``source_type`` given, so an import with only accepted traits (no
    applied ledger row) is removable by its own (source_type, imp:<id>).
    Its items are marked ``undone`` and a withdrawn import left with nothing
    to undo is deleted — AFTER the deletes (delta review 2 DD2 a).

    ANY GROUP (legacy v1 included, review dm1/dd3): a proposal of another
    source that pointed at a row being deleted reopens as pending.

    A PURGED import (no record, but values or fact copies still carry its id)
    raises :class:`ImportPurged` and touches nothing: its undo ended at the
    purge, and without the record a value it replaced cannot be restored
    (delta review 3 m2).

    Returns ``{removed_rows, fields_reverted, values_cleared, values_restored}``.
    """
    from okuro.db import get_db
    from okuro.peer.persons import emit_person_event

    db = get_db()

    ref_clause = "source_ref IS NULL" if source_ref is None else "source_ref = ?"
    if import_id_of(source_ref):
        # An import's group (review n3): remove what was ACCEPTED — the
        # applied copies and the proposals that point at them — never its
        # pending items or rejection tombstones; they stay the import's
        # (DELETE /api/people-ng/owner/imports/{id} withdraws those).
        ref_clause += (" AND rejected_at IS NULL AND (applied = 1 OR "
                       "(superseded_by IS NOT NULL AND superseded_by <> id))")
    where_params: tuple = (
        (person_id, source_type)
        if source_ref is None
        else (person_id, source_type, source_ref)
    )

    iid = import_id_of(source_ref)

    def _bookkeep(group: list[str]) -> None:
        # AFTER the deletes (delta review 2 DD2 a): undoable() must already
        # see what this Remove took, or a withdrawn import is never reaped.
        if iid:
            from okuro.peer.person_imports import mark_undone

            mark_undone(db, iid, source_ids=set(group),
                        fields={(f"{V2_BUCKET}.{c.split('.', 2)[2]}", c.split(".", 2)[1])
                                for c in (*values_cleared, *values_restored)})

    with db.write():
        if iid and not db.fetchone("SELECT 1 FROM person_imports WHERE id = ?", (iid,)):
            from okuro.peer.person_imports import undoable

            if undoable(db, iid):
                raise ImportPurged(iid)
        values_cleared, values_restored = _clear_import_values(
            db, person_id, source_ref, source_type, writer)
        group = [r["id"] for r in db.fetchall(
            f"SELECT id FROM person_sources WHERE person_id = ? AND source_type = ? "
            f"AND {ref_clause}", where_params)]
        affected = db.fetchall(
            f"SELECT DISTINCT field_path FROM person_sources "
            f"WHERE person_id = ? AND source_type = ? AND {ref_clause}",
            where_params,
        )
        field_paths = [r["field_path"] for r in affected]
        if not field_paths:
            _bookkeep(group)
            if values_cleared or values_restored:
                emit_person_event(db, person_id, "updated", writer or "")
            return {"removed_rows": 0, "fields_reverted": [], "values_cleared": values_cleared,
                    "values_restored": values_restored}
        before = _column_values(db, person_id, field_paths)

        # Review dm1: a row OUTSIDE the group that points at a row being
        # deleted (an agent's same-value proposal superseded by this group's
        # applied copy) would fail the self-FK — it reopens as pending.
        marks = ", ".join("?" for _ in group)
        db.execute(f"UPDATE person_sources SET superseded_by = NULL WHERE superseded_by IN "
                   f"({marks}) AND id NOT IN ({marks})", (*group, *group))
        cur = db.execute(
            f"DELETE FROM person_sources "
            f"WHERE person_id = ? AND source_type = ? AND {ref_clause}",
            where_params,
        )
        removed_rows = getattr(cur, "rowcount", 0) or 0

        reverted = _rebuild_person_columns(db, person_id, field_paths)
        after = _column_values(db, person_id, field_paths)
        tag = f"remove:{source_type}@{writer or 'unattributed'}"
        for fp in reverted:
            record_history(db, person_id, fp, old_value=before.get(fp),
                           new_value=after.get(fp), source=tag)
        _bookkeep(group)
        emit_person_event(db, person_id, "updated", writer or "")

    # Re-embed best-effort (mirrors apply_profile_delta).
    try:
        from okuro.peer.persons import _embed_person

        r = db.fetchone(
            "SELECT display_name, organization, role, notes, tags "
            "FROM persons WHERE id = ?",
            (person_id,),
        )
        if r:
            try:
                tags = json.loads(r["tags"] or "[]")
            except (TypeError, json.JSONDecodeError):
                tags = []
            _embed_person(
                person_id, r["display_name"], r["organization"],
                r["role"], r["notes"], tags,
            )
    except Exception as exc:  # pragma: no cover — embed is best-effort
        log.debug("re-embed after source removal failed: %s", exc)

    return {"removed_rows": removed_rows, "fields_reverted": reverted,
            "values_cleared": values_cleared, "values_restored": values_restored}
