# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Informational-equivalence measurements — retro-score every stored
#   person_translate rewrite, prove the deck-pair gate on known answers, and
#   score real same-source deck pairs once any exist.
# index: text_retro | run_text_retro | run_deck_calibration |
#   same_source_decks | deck_pair_blockers | run_deck_pair
# AGENT_HEADER_END -->
"""Equivalence results, stored as evidence.

WHY EVIDENCE AND NOT A COLUMN (decided 2026-09-21). ``person_translate``
computes an equivalence report on every call and, until now, dropped it. The
two candidate homes were a ``translation_log`` column and an evidence
artifact per measurement run:

* The report is a PURE FUNCTION of two strings ``translation_log`` already
  stores. A stored copy is a cache, and a cache goes stale the day the
  extractor improves — silently, because the old verdict still reads as a
  verdict. Recomputing at measurement time with the current extractor, and
  recording which one (``extractor_fingerprint``), cannot drift.
* A deck pair has no row at all. One sink for text pairs and deck pairs is
  one query for the video, not two.
* No migration, so nothing in this wave can move the live schema ahead of
  the code that reads it.

Recurring weekly, so a translation made on Monday is in a stored result by
the following week.
"""

from __future__ import annotations

import json
from collections import Counter
from itertools import combinations
from pathlib import Path
from typing import Any, Optional

from okuro.fsutil import data_entries
from okuro.measure.registry import Outcome, RunContext


def text_retro(rows: list[dict[str, Any]]) -> dict[str, Any]:
    from okuro.peer.equivalence import equivalence_report, extractor_fingerprint

    ok = [r for r in rows if r.get("success") and r.get("translated_text")]
    dropped_kinds: Counter = Counter()
    per_row = []
    with_atoms = equivalent = added_rows = atoms = 0
    for r in ok:
        rep = equivalence_report(r.get("source_text"), r.get("translated_text"))
        atoms += rep["atoms_checked"]
        with_atoms += bool(rep["atoms_checked"])
        equivalent += bool(rep["equivalent"])
        added_rows += bool(rep["added"])
        for k, v in rep["dropped"].items():
            dropped_kinds[k] += len(v)
        per_row.append({"id": str(r.get("id", ""))[:8], "created_at": r.get("created_at"),
                        "equivalent": rep["equivalent"], "atoms": rep["atoms_checked"],
                        "dropped": rep["dropped"], "added": rep["added"]})
    return {
        "extractor": extractor_fingerprint(),
        "rows": len(rows), "successful": len(ok),
        "first": ok[0].get("created_at") if ok else None,
        "last": ok[-1].get("created_at") if ok else None,
        "equivalent": equivalent, "with_atoms": with_atoms,
        "equivalent_with_atoms": sum(1 for p in per_row if p["atoms"] and p["equivalent"]),
        "atoms_checked": atoms, "dropped_by_kind": dict(dropped_kinds),
        "rows_with_added": added_rows, "per_row": per_row,
    }


def render_text_retro(res: dict[str, Any]) -> Outcome:
    n, eq = res["successful"], res["equivalent"]
    wa, ewa = res["with_atoms"], res["equivalent_with_atoms"]
    pct = f"{100 * eq / n:.0f}%" if n else "n/a"
    verdict = (f"{eq}/{n} rewrites equivalent ({pct}); {ewa}/{wa} of those with atoms; "
               f"{sum(res['dropped_by_kind'].values())} atoms dropped")
    lines = [
        f"- Extractor fingerprint: `{res['extractor']}`",
        f"- translation_log: {res['rows']} rows, {n} successful, {res['first']} → {res['last']}",
        f"- Equivalent: **{eq}/{n}**; among rewrites with ≥1 atom: **{ewa}/{wa}**",
        f"- Atoms checked: {res['atoms_checked']}; dropped by kind: {res['dropped_by_kind']}; "
        f"rewrites that added atoms: {res['rows_with_added']}",
        "- A dropped atom may be legitimate (the profile suppressed that sentence). "
        "The gate reports; it does not judge.",
        "",
        "## Rewrites that dropped atoms",
        "| Log id | Created | Atoms | Dropped |", "|---|---|---|---|",
    ]
    for p in res["per_row"]:
        if not p["equivalent"]:
            lines.append(f"| {p['id']} | {p['created_at']} | {p['atoms']} | "
                         f"{json.dumps(p['dropped'], ensure_ascii=False)} |")
    summary = (f"Equivalence retro-score over translation_log: {eq}/{n} rewrites kept every "
               f"number, date, amount and link ({ewa}/{wa} among rewrites that had any).")
    return Outcome(verdict=verdict, summary=summary, body="\n".join(lines), data=res)


def run_text_retro(ctx: RunContext) -> Outcome:
    from okuro.db import get_db

    rows = get_db().fetchall(
        "SELECT id, person_id, source_text, translated_text, success, created_at "
        "FROM translation_log ORDER BY created_at"
    ) or []
    return render_text_retro(text_retro([dict(r) for r in rows]))


# ── deck pairs ───────────────────────────────────────────────────────────


def run_deck_calibration(ctx: RunContext) -> Outcome:
    """Known answers: the faithful pair must pass, the planted drop must fail."""
    from okuro.measure.synthetic_decks import SOURCE_TEXT, deck_for, planted_drop
    from okuro.peer.equivalence import deck_pair_report, extractor_fingerprint

    a, b = deck_for("board"), deck_for("technical")
    faithful = deck_pair_report(a, b, source=SOURCE_TEXT)
    planted = deck_pair_report(a, planted_drop(b), source=SOURCE_TEXT)
    caught = planted["a_vs_b"]["dropped"].get("claim") == ["t1.f2"]
    passed = faithful["equivalent"] and not planted["equivalent"] and caught
    verdict = ("gate CALIBRATED — faithful pair equivalent, planted drop caught"
               if passed else "gate FAILED calibration")
    lines = [
        f"- Extractor fingerprint: `{extractor_fingerprint()}`",
        "- Inputs are SYNTHETIC (okuro.measure.synthetic_decks): one source, two engine-B-shaped "
        "decks with different structure, plus a copy of deck B with claim t1.f2 and its figures removed.",
        "",
        "| Case | Expected | Observed | Dropped (deck A vs deck B) | Dropped (source vs deck B) |",
        "|---|---|---|---|---|",
        f"| faithful pair | equivalent | {faithful['equivalent']} | "
        f"{faithful['a_vs_b']['dropped'] or '—'} | {faithful['source_vs_b']['dropped'] or '—'} |",
        f"| planted drop | not equivalent, claim t1.f2 named | {planted['equivalent']} | "
        f"{planted['a_vs_b']['dropped']} | {planted['source_vs_b']['dropped']} |",
        "",
        f"Claims shared by the faithful pair: {faithful['a_vs_b']['claims']['shared']} of "
        f"{faithful['a_vs_b']['claims']['source']}. Reverse direction on the planted pair: "
        f"{'clean' if planted['b_vs_a']['equivalent'] else 'dirty'} — a one-way check would have missed the loss.",
        "",
        f"Paint (baked kit, never scored): deck A {faithful['paint']['a']}, deck B "
        f"{faithful['paint']['b']} — the faithful pair is equivalent ACROSS kits, which is the "
        "content-orthogonal-to-paint claim on known answers.",
    ]
    return Outcome(verdict=verdict,
                   summary="Deck-pair equivalence gate on known answers: " + verdict + ".",
                   body="\n".join(lines),
                   data={"faithful": faithful, "planted": planted, "passed": passed})


def _deck_store() -> Path:
    from okuro.db.engine import okuro_home

    return okuro_home() / "prism-deck2"


def same_source_decks(store: Optional[Path] = None) -> dict[str, list[Path]]:
    """``{source artifact id: [deck paths]}`` for sources with 2+ decks."""
    store = store or _deck_store()
    by: dict[str, list[Path]] = {}
    for p in data_entries(store, suffixes=(".json",)):
        try:
            doc = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        src = (doc.get("source") or {}).get("artifact_id") if isinstance(doc, dict) else None
        if src:
            by.setdefault(src, []).append(p)
    return {k: v for k, v in by.items() if len(v) >= 2}


def deck_pair_blockers(store: Optional[Path] = None) -> list[str]:
    store = store or _deck_store()
    if same_source_decks(store):
        return []
    n = len(data_entries(store, suffixes=(".json",)))
    return [f"no two engine-B decks share a source: {n} decks in {store}, 0 pairs with the "
            "same source.artifact_id. Build one source for two recipients (W-proof)."]


def run_deck_pair(ctx: RunContext) -> Outcome:
    from okuro.peer.equivalence import deck_pair_report, extractor_fingerprint

    pairs = []
    for src, paths in same_source_decks().items():
        docs = {p.name: json.loads(p.read_text()) for p in paths}
        for (na, da), (nb, db) in combinations(docs.items(), 2):
            r = deck_pair_report(da, db)
            pairs.append({"source": src, "a": na, "b": nb, "equivalent": r["equivalent"],
                          "a_vs_b": r["a_vs_b"]["dropped"], "b_vs_a": r["b_vs_a"]["dropped"],
                          "claims": r["a_vs_b"].get("claims")})
    ok = sum(p["equivalent"] for p in pairs)
    lines = [f"- Extractor fingerprint: `{extractor_fingerprint()}`", "",
             "| Source | Deck A | Deck B | Equivalent | A drops vs B | B drops vs A |",
             "|---|---|---|---|---|---|"]
    lines += [f"| {p['source'][:8]} | {p['a']} | {p['b']} | {p['equivalent']} | {p['a_vs_b'] or '—'} | "
              f"{p['b_vs_a'] or '—'} |" for p in pairs]
    return Outcome(verdict=f"{ok}/{len(pairs)} same-source deck pairs equivalent",
                   summary=f"Real deck pairs: {ok}/{len(pairs)} equivalent.",
                   body="\n".join(lines), data={"pairs": pairs})


__all__ = ["deck_pair_blockers", "render_text_retro", "run_deck_calibration", "run_deck_pair",
           "run_text_retro", "same_source_decks", "text_retro"]
