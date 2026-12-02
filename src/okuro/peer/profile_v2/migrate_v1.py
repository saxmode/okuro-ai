# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.profile_v2.migrate_v1 — map v1 slider values that have a REAL
#   source (survey answers, attributed manual writes) into v2 rows through the
#   registry's v1 origins. Idempotent; dry-run by default; never maps priors.
# index: Statement | collect | collect_comm_needs | plan | migrate
# AGENT_HEADER_END -->
"""v1 → v2 slider migration (draft r3 §6, contract X2a row).

WHAT COUNTS AS A REAL SOURCE — measured from the writers, not assumed:

  survey   the latest applied ``person_sources`` row of type
           ``questionnaire`` for ``cognitive.slider_provenance``
           (peer/survey.py writes it whole, per axis {value, confidence,
           source, updated_at}). Only entries whose own source is
           ``questionnaire`` AND whose confidence is ≥ the prior threshold
           (0.6) count: the survey records seniority PRIORS under the same
           label at 0.50, and a prior is exactly what must not be mapped.
           A questionnaire ``cognitive.sliders`` row without that provenance
           (the legacy free-text path, LLM-extracted) is not mapped — its
           dict merges answers with whatever was stored before.
  manual   per-axis ``person_sources`` rows of type ``manual`` (written by
           person_update_sliders) whose source_ref names a writer
           (``…@<writer>``, PA3.3). A manual row without a writer is not
           attributable and is not mapped.

PEOPLE-NG LEGACY ROWS (lead ruling O2): person_modality / person_comm_needs
move into the v2 practical ``formats`` and ``length`` through the same map
peer.comm_needs uses (rows_to_formats, length_for_minutes): basis
self_stated → stated, owner_observed → your_view, proposal → skipped (a
proposal is not a fact). The default canonical form ('page') is not a
preference and is not stored.

NEVER MAPPED: role priors (seeded at read, never stored), unrated legacy
vectors (stored with no ledger row), survey priors, writer-less manual rows,
and the two v1 axes the registry PROHIBITED (risk_framing, certainty) — they
never drove output, and one such row awaits an owner decision; the owner sets
them by hand in the configurator if wanted. Each lands in ``skipped`` with
its reason, so the dry run is the audit.

PER AXIS, the latest statement wins (survey entry ``updated_at`` vs manual
row ``created_at``). A slider with two origins maps their mean (registry
from_v1, ties shrink to 3); its source is ``v1_manual`` when any
contributing statement is manual, else ``v1_survey`` at the weakest
contributing confidence.

IDEMPOTENT, AND A CLEAR STAYS A CLEAR (review M8): --apply records every key
it handled in profile_v2_migrated. A handled key is never written again —
not when it still holds the migrated value, and not when the owner cleared
it afterwards. An existing v2 row is never touched, whatever its source.
Check and insert happen in one transaction (store.write_values).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from okuro.peer.profile_v2 import registry as R
from okuro.peer.profile_v2.store import ALL_LENS, DEFAULT_CONFIDENCE

SURVEY_SOURCE = "questionnaire"


@dataclass(frozen=True)
class Statement:
    """One v1 axis value with a real source."""

    axis_id: str
    value: int
    kind: str            # "survey" | "manual"
    confidence: float
    at: datetime
    writer: str
    lens: str = ALL_LENS


def _ts(raw: Any) -> datetime:
    try:
        stamp = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=timezone.utc)
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def _int15(v: Any) -> int | None:
    try:
        v = json.loads(v) if isinstance(v, str) else v
    except (TypeError, ValueError):
        return None
    return v if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 5 else None


def _survey_writer(db, source_ref: str | None) -> str:
    """``survey:<questionnaire id>``. The ref is the magic-link TOKEN, a
    credential — it is never copied into another table."""
    if source_ref:
        row = db.fetchone("SELECT id FROM person_questionnaires WHERE token = ?", (source_ref,))
        if row:
            return f"survey:{row['id']}"
        return "survey:" + hashlib.sha256(source_ref.encode()).hexdigest()[:12]
    return "survey:unknown"


def _hat_for_v1_lens(db, person_id: str, lens_key: str) -> str | None:
    """A v1 lens key (company id or project slug) → the person's ONE hat at
    that company, else None."""
    rows = db.fetchall("SELECT id FROM affiliations WHERE person_id = ? AND company_id = ?",
                       (person_id, lens_key))
    return rows[0]["id"] if len(rows) == 1 else None


def collect(db, person_id: str) -> tuple[list[Statement], list[dict[str, Any]]]:
    """Every real-source v1 statement for one person, plus what was skipped."""
    from okuro.peer.axis_registry import prohibited_axes
    from okuro.peer.cognitive_profile import PRIOR_CONFIDENCE_THRESHOLD

    banned = prohibited_axes()
    statements: list[Statement] = []
    skipped: list[dict[str, Any]] = []

    def skip(axis: str | None, reason: str, **extra: Any) -> None:
        skipped.append({"person_id": person_id, "axis": axis, "reason": reason, **extra})

    # ── survey: the latest per-axis provenance row ──
    prov_row = db.fetchone(
        "SELECT extracted_value, source_ref, created_at FROM person_sources "
        "WHERE person_id = ? AND source_type = ? AND applied = 1 AND superseded_by IS NULL "
        "AND field_path = 'cognitive.slider_provenance' "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (person_id, SURVEY_SOURCE))
    if prov_row:
        try:
            prov = json.loads(prov_row["extracted_value"])
        except (TypeError, ValueError):
            prov = {}
        writer = _survey_writer(db, prov_row["source_ref"])
        for axis, entry in (prov.items() if isinstance(prov, dict) else []):
            if not isinstance(entry, dict) or entry.get("source") != SURVEY_SOURCE:
                continue
            value, conf = _int15(entry.get("value")), entry.get("confidence")
            if value is None or not isinstance(conf, (int, float)):
                skip(axis, "survey entry malformed")
            elif conf < PRIOR_CONFIDENCE_THRESHOLD:
                skip(axis, f"survey prior (confidence {conf} < {PRIOR_CONFIDENCE_THRESHOLD})")
            elif axis in banned:
                skip(axis, "v1 axis was prohibited (never drove output)")
            else:
                statements.append(Statement(axis, value, "survey", float(conf),
                                            _ts(entry.get("updated_at") or prov_row["created_at"]),
                                            writer))
    elif db.fetchone(
            "SELECT 1 FROM person_sources WHERE person_id = ? AND source_type = ? "
            "AND applied = 1 AND field_path = 'cognitive.sliders'", (person_id, SURVEY_SOURCE)):
        skip(None, "survey row without per-axis provenance (answers cannot be separated "
                   "from merged values)")

    # ── manual: per-axis rows with a writer ──
    for r in db.fetchall(
            "SELECT axis, extracted_value, source_ref, created_at, field_path, lens_key "
            "FROM person_sources WHERE person_id = ? AND source_type = 'manual' "
            "AND applied = 1 AND superseded_by IS NULL AND axis IS NOT NULL "
            "AND field_path IN ('cognitive.sliders', 'cognitive.lenses') "
            "ORDER BY created_at, rowid", (person_id,)):
        axis, ref = r["axis"], r["source_ref"] or ""
        writer = ref.rsplit("@", 1)[1].strip() if "@" in ref else ""
        value = _int15(r["extracted_value"])
        lens = ALL_LENS
        if r["field_path"] == "cognitive.lenses":
            hat = _hat_for_v1_lens(db, person_id, r["lens_key"] or "")
            if not hat:
                skip(axis, "v1 lens key matches no single hat of this person")
                continue
            lens = hat
        if not writer:
            skip(axis, "manual row without a writer (not attributable)", lens=lens)
        elif value is None:
            skip(axis, "manual row value malformed", lens=lens)
        elif axis in banned:
            skip(axis, "v1 axis was prohibited (never drove output)", lens=lens)
        else:
            statements.append(Statement(axis, value, "manual", DEFAULT_CONFIDENCE["v1_manual"],
                                        _ts(r["created_at"]), writer, lens))

    # ── what the v1 store holds that no real source backs ──
    row = db.fetchone("SELECT cognitive FROM persons WHERE id = ?", (person_id,))
    try:
        cog = json.loads(row["cognitive"]) if row and row["cognitive"] else {}
    except (TypeError, ValueError):
        cog = {}
    stored = cog.get("sliders") if isinstance(cog, dict) else None
    backed = {s.axis_id for s in statements if s.lens == ALL_LENS}
    noted = {(s["axis"], s.get("lens", ALL_LENS)) for s in skipped}
    if isinstance(stored, dict) and stored:
        for axis in stored:
            if axis not in backed and (axis, ALL_LENS) not in noted:
                skip(axis, "unrated legacy value (no ledger row)")
    elif not statements:
        skip(None, "no stored vector — role prior at read only")
    return statements, skipped


def collect_comm_needs(db, person_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The legacy PEOPLE-NG comm-needs rows as v2 practical rows (no action yet)."""
    from okuro.peer.comm_needs import rows_to_formats
    from okuro.peer.profile_v2.store import DEFAULT_CONFIDENCE

    rows: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    try:
        mods = [dict(r) for r in db.fetchall(
            "SELECT modality, usage, rank, basis FROM person_modality WHERE person_id = ? "
            "ORDER BY usage, rank IS NULL, rank, modality", (person_id,))]
        need = db.fetchone("SELECT time_budget_minutes, canonical_form FROM person_comm_needs "
                           "WHERE person_id = ?", (person_id,))
    except Exception:  # noqa: BLE001 — a store without the PEOPLE-NG tables has nothing to move
        return rows, skipped
    kept = []
    for m in mods:
        if m.get("basis") == "proposal":
            skipped.append({"person_id": person_id, "axis": None,
                            "reason": "legacy modality is a proposal — not a fact",
                            "modality": m["modality"]})
        else:
            kept.append(m)
    base = {"person_id": person_id, "lens": ALL_LENS}
    try:
        formats, source = rows_to_formats(kept, need["canonical_form"] if need else None)
    except ValueError as exc:
        skipped.append({"person_id": person_id, "axis": None,
                        "reason": f"legacy modality rows invalid: {exc}"})
        formats, source = None, None
    if formats:
        rows.append({**base, "key": "formats", "value": formats, "source": source,
                     "confidence": DEFAULT_CONFIDENCE[source],
                     "writer": "legacy:person_modality",
                     "from": [f"{m['modality']} {m['usage']} ({m['basis']})" for m in kept]})
    minutes = need["time_budget_minutes"] if need else None
    if isinstance(minutes, int) and not isinstance(minutes, bool) and minutes >= 1:
        rows.append({**base, "key": "length", "value": R.length_for_minutes(minutes),
                     "source": "your_view", "confidence": DEFAULT_CONFIDENCE["your_view"],
                     "writer": "legacy:person_comm_needs",
                     "from": [f"time_budget_minutes={minutes}"]})
    return rows, skipped


def plan(db, person_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The v2 rows the person's statements map to, each with its action."""
    statements, skipped = collect(db, person_id)
    legacy_rows, legacy_skipped = collect_comm_needs(db, person_id)
    skipped += legacy_skipped
    by_lens: dict[str, dict[str, Statement]] = {}
    for s in sorted(statements, key=lambda s: s.at):
        by_lens.setdefault(s.lens, {})[s.axis_id] = s   # latest wins per axis
    existing = {(r["lens"], r["key"]) for r in db.fetchall(
        "SELECT lens, key FROM person_profile_values WHERE person_id = ?", (person_id,))}
    handled = {(r["lens"], r["key"]) for r in db.fetchall(
        "SELECT lens, key FROM profile_v2_migrated WHERE person_id = ?", (person_id,))}

    def action(lens: str, key: str) -> str:
        if (lens, key) in handled:
            return "migrated_before"
        return "exists" if (lens, key) in existing else "insert"

    rows: list[dict[str, Any]] = []
    for lens, latest in by_lens.items():
        for slider in R.SLIDERS:
            used = [latest[o.axis_id] for o in slider.v1_origin if o.axis_id in latest]
            if not used:
                continue
            value = R.from_v1({s.axis_id: s.value for s in used}).get(slider.key)
            if value is None:
                continue
            manual = any(s.kind == "manual" for s in used)
            rows.append({
                "person_id": person_id, "lens": lens, "key": slider.key, "value": value,
                "source": "v1_manual" if manual else "v1_survey",
                "confidence": (DEFAULT_CONFIDENCE["v1_manual"] if manual
                               else min(s.confidence for s in used)),
                "writer": "+".join(sorted({s.writer for s in used})),
                "from": [f"{s.axis_id}={s.value} ({s.kind})" for s in used],
                "action": action(lens, slider.key),
            })
    for r in legacy_rows:
        r["action"] = action(r["lens"], r["key"])
        rows.append(r)
    return rows, skipped


def migrate(*, apply: bool = False, person_id: str | None = None) -> dict[str, Any]:
    """Dry run (default) or apply. Returns the report: rows with their action,
    skipped statements with their reason, and counts."""
    from okuro.db import get_db
    from okuro.peer.profile_v2.store import Write, encode_value, write_values

    db = get_db()
    if person_id:
        persons = [r["id"] for r in db.fetchall(
            "SELECT id FROM persons WHERE id = ? AND active = 1", (person_id,))]
    else:
        persons = [r["id"] for r in db.fetchall(
            "SELECT id FROM persons WHERE active = 1 ORDER BY id")]
    rows: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for pid in persons:
        p_rows, p_skipped = plan(db, pid)
        rows += p_rows
        skipped += p_skipped
    written = 0
    if apply:
        # One transaction per (person, lens), insert-only, decided inside the
        # transaction: a key already handled by an earlier run is never
        # written again, so a value the owner cleared stays cleared (M8).
        groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for r in rows:
            if r["action"] != "migrated_before":
                groups.setdefault((r["person_id"], r["lens"]), []).append(r)
        for (pid, lens), group in groups.items():
            outcomes = write_values(pid, lens, [
                Write(r["key"], encode_value(r["key"], r["value"], r["source"], lens),
                      r["source"], float(r["confidence"]), r["writer"])
                for r in group], migration=True)
            for r in group:
                r["action"] = {"inserted": "inserted", "existed": "exists"}.get(
                    outcomes.get(r["key"]), outcomes.get(r["key"], r["action"]))
                written += r["action"] == "inserted"
    reasons: dict[str, int] = {}
    for s in skipped:
        reasons[s["reason"]] = reasons.get(s["reason"], 0) + 1
    return {
        "mode": "apply" if apply else "dry_run",
        "persons_scanned": len(persons),
        "rows": rows,
        "skipped": skipped,
        "counts": {
            "insert": sum(r["action"] == "insert" for r in rows),
            "inserted": written,
            "exists": sum(r["action"] == "exists" for r in rows),
            "migrated_before": sum(r["action"] == "migrated_before" for r in rows),
            "skipped": len(skipped),
            "skipped_by_reason": reasons,
        },
    }


__all__ = ["Statement", "collect", "collect_comm_needs", "migrate", "plan"]
