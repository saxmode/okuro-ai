# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Two synthetic engine-B DeckDocs authored from ONE synthetic source,
#   plus a copy with one planted drop — the known-answer inputs that prove the
#   deck-pair equivalence gate sees a loss and passes a faithful pair.
# index: SOURCE_TEXT | CLAIMS | deck_for | PAINTS | planted_drop
# AGENT_HEADER_END -->
"""Known-answer decks for the equivalence gate.

WHY SYNTHETIC. Measured 2026-09-21: the prism deck2 store holds 9 decks and no
two share a source, so no REAL same-source pair exists to score yet. A gate
that has never been shown a loss is not known to detect one. These fixtures
give it both answers — a faithful pair (must pass) and a pair where one deck
silently lost a claim and its figure (must fail) — in the deck2 shape the
viewer reads: ``topics[].levels.{L0,L1,L2}.slide/provenance`` and
``topics[].l3.sections[].md``, with the accuracy ledger in ``accuracy.cells``.

The content is invented. It names no person, customer or brand.
"""

from __future__ import annotations

import copy
from typing import Any

# The source: four gathered facts, each with atoms the gate can see.
CLAIMS: dict[str, str] = {
    "t1.f1": "Pilot cut median ticket resolution from 42 hours to 18 hours.",
    "t1.f2": "Cost per resolved ticket fell 31% to CHF 12.40.",
    "t2.f1": "Rollout to all 6 regional desks is planned for 2026-11-02.",
    "t2.f2": "Details and raw data: https://example.org/pilot-report",
}

SOURCE_TEXT = "\n".join(CLAIMS.values())


def _slide(title: str, rows: list[str]) -> dict[str, Any]:
    return {"archetype": "disclosure-list",
            "slots": {"title": [{"text": title}],
                      "rows": [{"label": r} for r in rows]}}


def _level(title: str, claim_ids: list[str], rows: list[str]) -> dict[str, Any]:
    return {"slide": _slide(title, rows),
            "provenance": [{"claim": c, "quote": CLAIMS[c]} for c in claim_ids]}


def deck_for(reader: str) -> dict[str, Any]:
    """One deck per synthetic reader, same claims, different STRUCTURE.

    ``"board"`` leads with the outcome figure and keeps the glance rung to one
    number; ``"technical"`` leads with the method and puts every figure on the
    first rung. Both carry every claim and every atom across the ladder, which
    is the property the gate has to confirm.
    """
    if reader == "board":
        topics = [
            {"id": "t1", "title": "Outcome",
             "levels": {
                 "L0": _level("Resolution time more than halved", ["t1.f1"],
                              ["42 hours to 18 hours"]),
                 "L1": _level("What changed", ["t1.f1", "t1.f2"],
                              ["Median resolution: 42 → 18 hours",
                               "Cost per ticket: CHF 12.40 (−31%)"]),
             },
             "l3": {"sections": [{"heading": "Outcome", "md": CLAIMS["t1.f1"] + " " + CLAIMS["t1.f2"]}]}},
            {"id": "t2", "title": "Next step",
             "levels": {
                 "L0": _level("All desks from November", ["t2.f1"],
                              ["6 regional desks — 2026-11-02"]),
                 "L1": _level("Plan and evidence", ["t2.f1", "t2.f2"],
                              ["Start 2026-11-02 across 6 desks",
                               "Full report: https://example.org/pilot-report"]),
             },
             "l3": {"sections": [{"heading": "Rollout", "md": CLAIMS["t2.f1"] + " " + CLAIMS["t2.f2"]}]}},
        ]
    elif reader == "technical":
        topics = [
            {"id": "t2", "title": "Method and data",
             "levels": {
                 "L0": _level("Raw data first", ["t2.f2"],
                              ["https://example.org/pilot-report"]),
                 "L1": _level("Rollout plan", ["t2.f1", "t2.f2"],
                              ["6 regional desks", "Start 2026-11-02",
                               "Report: https://example.org/pilot-report"]),
             },
             "l3": {"sections": [{"heading": "Method", "md": CLAIMS["t2.f2"] + " " + CLAIMS["t2.f1"]}]}},
            {"id": "t1", "title": "Measured effect",
             "levels": {
                 "L0": _level("42 h → 18 h, CHF 12.40, −31%", ["t1.f1", "t1.f2"],
                              ["42 hours", "18 hours", "CHF 12.40", "31%"]),
             },
             "l3": {"sections": [{"heading": "Effect", "md": CLAIMS["t1.f1"] + " " + CLAIMS["t1.f2"]}]}},
        ]
    else:
        raise ValueError(f"unknown synthetic reader {reader!r}")

    cells: dict[str, list[dict[str, Any]]] = {}
    for ti, topic in enumerate(topics):
        for level, body in topic["levels"].items():
            cells[f"{level}-{ti}"] = [
                {"claim": p["claim"], "rendered": 1, "total": 1, "in_l4": True}
                for p in body["provenance"]
            ]
    return {"id": f"synthetic-{reader}", "title": "Support pilot — results",
            "tagline": f"Synthetic deck for the {reader} reader",
            "brand": "okuro", "hero": {"personas": [{"mark": "a", "lens": reader}]},
            "source": {"artifact_id": "synthetic-source"},
            "accuracy": {"levels": {}, "cells": cells},
            # The baked paint, in the shape prism.theme.deck_paint writes since
            # W-design. Different per reader on purpose, with numeric tokens:
            # equivalence must hold ACROSS kits, and 12px must never be a figure.
            **PAINTS[reader],
            "topics": topics}


PAINTS: dict[str, dict[str, Any]] = {
    "board": {"kit": {"id": "okuro-ds", "appearance": "dark", "explicit": True},
              "theme": {"--sh-bg": "#0b0d10", "--sh-radius": "12px", "--sh-text-size": "16px"}},
    "technical": {"kit": {"id": "demo-light", "appearance": "light", "explicit": True},
                  "theme": {"--sh-bg": "#fafafa", "--sh-radius": "4px", "--sh-text-size": "14px"}},
}


def planted_drop(deck: dict[str, Any], claim_id: str = "t1.f2") -> dict[str, Any]:
    """``deck`` with one claim removed everywhere a reader could meet it —
    its provenance, its ledger cells, and every string that carried its
    figures. The loss a fluent rewrite hides."""
    out = copy.deepcopy(deck)
    text = CLAIMS[claim_id]
    for topic in out["topics"]:
        for body in topic["levels"].values():
            body["provenance"] = [p for p in body["provenance"] if p["claim"] != claim_id]
            rows = body["slide"]["slots"]["rows"]
            body["slide"]["slots"]["rows"] = [
                r for r in rows if "12.40" not in r["label"] and "31%" not in r["label"]]
            for t in body["slide"]["slots"]["title"]:
                t["text"] = t["text"].replace(", CHF 12.40, −31%", "")
        for sec in topic["l3"]["sections"]:
            sec["md"] = sec["md"].replace(text, "").strip()
    for key, entries in out["accuracy"]["cells"].items():
        out["accuracy"]["cells"][key] = [e for e in entries if e["claim"] != claim_id]
    return out


__all__ = ["CLAIMS", "PAINTS", "SOURCE_TEXT", "deck_for", "planted_drop"]
