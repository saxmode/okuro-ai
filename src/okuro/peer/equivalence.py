# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.equivalence — informational-equivalence gate for rewrites.
#   A per-recipient translation may change format, tone, length and
#   vocabulary. It may not change WHAT IS TRUE. This extracts the atoms a
#   rewrite must preserve and reports what a translation dropped.
# index: Atom kinds | extract_atom_spans | extract_atoms | deck_text | deck_claims |
#   equivalence_report | deck_pair_report | equivalence_clause | extractor_fingerprint
# AGENT_HEADER_END -->
"""Did the rewrite keep every fact?

``person_translate`` hands an LLM a source text and asks for it back in
another register. Its own prompt says "preserve every fact and every ask",
and until now nothing checked. A dropped figure, a lost deadline or a
vanished URL reads as a perfectly fluent message — the failure mode is
invisible precisely because the output is well written, which is the
worst possible shape for a defect in a delivery path.

DETERMINISTIC ON PURPOSE. Asking a second LLM whether the first one kept
the facts adds a second thing that can be wrong and no way to tell which.
Numbers, dates, URLs and money are extractable by pattern with no
judgement, and they are what a rewrite actually loses. This is a smoke
alarm, not a proof: it cannot see a dropped *nuance*, and it does not
claim to.

WHAT IT DOES NOT DO: reject. It reports. A rewrite that drops an atom may
be correct — the atom may have been in a sentence the recipient's profile
says to suppress. The caller decides; the gate makes the loss visible
instead of silent.

DECKS TOO (2026-09-21). The thesis claim is that one source rendered for two
recipients changes shape and drops nothing. A prism engine-B DeckDoc is not a
string, so either side of :func:`equivalence_report` may now be a deck: its
reader-visible text is extracted (:func:`deck_text`) and, when both sides are
decks, their CLAIM SETS are compared as well (:func:`deck_claims`). Claim ids
are gathered-fact ids, so two decks authored from the same gather share an id
space and "the deck for B lost claim t2.f3" is a set difference, not a
judgement. :func:`deck_pair_report` runs both directions plus each deck
against the source.
"""

from __future__ import annotations

import hashlib
import inspect
import re
from typing import Any, Optional, Union

# Atoms a faithful rewrite must carry through. Each pattern is deliberately
# narrow: a false alarm costs a reader's attention, and this runs on every
# translation.
_PATTERNS: dict[str, re.Pattern[str]] = {
    # http(s) links — a dropped link is a dropped call to action
    "url": re.compile(r"https?://[^\s<>\"'\)\]]+"),
    # ISO dates and common written dates
    "date": re.compile(
        r"\b\d{4}-\d{2}-\d{2}\b"
        r"|\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b"
        r"|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},?\s+\d{4}\b",
        re.IGNORECASE,
    ),
    # money, with the symbol or code attached either side
    "money": re.compile(
        r"(?:(?:CHF|EUR|USD|GBP|\$|€|£)\s?\d[\d'’,. ]*\d|\d[\d'’,. ]*\d\s?(?:CHF|EUR|USD|GBP))",
        re.IGNORECASE,
    ),
    "percent": re.compile(r"\b\d+(?:[.,]\d+)?\s?%"),
}

# Bare numbers are extracted last, after the richer kinds have claimed their
# spans, so "CHF 1'200" does not also surface as the number 1200.
_NUMBER = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)?(?![\w%])")


def _normalise(kind: str, raw: str) -> str:
    """Canonical form, so formatting differences are not reported as loss.

    A rewrite is ALLOWED to reformat: "1'200 CHF" and "CHF 1200" are the
    same fact, and flagging that would train the reader to ignore the gate.
    """
    text = raw.strip().lower()
    if kind in ("money", "percent", "number"):
        # Strip grouping marks and unify the decimal comma.
        text = re.sub(r"[\s'’]", "", text)
        text = re.sub(r",(?=\d{3}\b)", "", text)
        text = text.replace(",", ".")
        text = re.sub(r"(\.\d*?)0+\b", r"\1", text)
        text = re.sub(r"\.$", "", text)
    if kind == "url":
        text = text.rstrip("/.,;")
    return text


def extract_atom_spans(text: str | None) -> list[tuple[str, str, str, int]]:
    """``[(kind, raw, normalised, start)]`` in text order. Never raises.

    The same extraction as :func:`extract_atoms`, keeping the surface form
    and position — the claim ledger shows an atom as the reader saw it.
    """
    if not isinstance(text, str) or not text.strip():
        return []
    found: list[tuple[str, str, str, int]] = []
    claimed: list[tuple[int, int]] = []
    for kind, pattern in _PATTERNS.items():
        for m in pattern.finditer(text):
            found.append((kind, m.group(), _normalise(kind, m.group()), m.start()))
            claimed.append(m.span())
    for m in _NUMBER.finditer(text):
        start, end = m.span()
        if any(s <= start and end <= e for s, e in claimed):
            continue
        found.append(("number", m.group(), _normalise("number", m.group()), start))
    found.sort(key=lambda a: a[3])
    return found


def extract_atoms(text: str | None) -> dict[str, set[str]]:
    """``{kind: {normalised atom}}`` for one text. Never raises."""
    out: dict[str, set[str]] = {k: set() for k in (*_PATTERNS, "number")}
    for kind, _raw, norm, _start in extract_atom_spans(text):
        out[kind].add(norm)
    return out


# ── decks ───────────────────────────────────────────────────────────────
#
# Keys whose string values a reader never sees as content: identifiers,
# component and layout vocabulary, pre-rendered markup (whose CSS numbers
# would flood the atom set), recipient chips, and provenance QUOTES — a quote
# is the source speaking, not the deck, so counting it would let a deck that
# dropped a claim "keep" its figures through the evidence drawer.
_DECK_SKIP_KEYS = frozenset({
    "id", "claim", "claims", "archetype", "component", "component_ids",
    "emphasis", "affordance", "artifactId", "artifactTitle", "artifact_id",
    "html", "altHtml", "svg", "dark", "light", "width", "family", "kind",
    "state", "mark", "color", "corner", "variant", "tone", "numState", "icon",
    "stage", "actor", "tool", "method", "path", "brand", "synthesized",
    "content_gaps", "toggle", "num", "quote", "provenance", "visual",
    "kit", "theme",
})
# Top-level delivery fields are never walked: ``deck_text`` reads ``title``,
# ``tagline`` and ``topics`` only. Everything else describes the delivery, not
# the content, and differs between recipients BY DESIGN — persona chips (hero),
# lens tabs, the accuracy ledger, and since W-design the baked ``kit`` +
# ``theme`` paint. Paint is orthogonal to content by the thesis itself: a deck
# repainted in another kit must stay equivalent, and a theme token like
# ``--radius: 12px`` must never count as a figure.

Deck = dict
TextOrDeck = Union[str, Deck, None]


def _is_deck(obj: Any) -> bool:
    return isinstance(obj, dict) and isinstance(obj.get("topics"), list)


def deck_text(doc: Deck, *, rungs: tuple[str, ...] | None = None) -> str:
    """Every reader-visible content string of a deck2 DeckDoc, one per line.

    ``rungs`` restricts to some depth rungs — the slide levels as stored
    (``"L0"``, ``"L1"``, ``"L2"``) and ``"l3"`` for the full-prose rung. The
    default is the whole deck: the superset ladder promises nothing is lost
    ACROSS the rungs, so the union is what equivalence is judged on.
    """
    out: list[str] = []

    def walk(node: Any, key: str | None) -> None:
        if key in _DECK_SKIP_KEYS:
            return
        if isinstance(node, str):
            if node.strip():
                out.append(node.strip())
        elif isinstance(node, dict):
            for k, v in node.items():
                walk(v, k)
        elif isinstance(node, list):
            for v in node:
                walk(v, key)

    if not isinstance(doc, dict):
        return ""
    if rungs is None:
        for k in ("title", "tagline"):
            walk(doc.get(k), k)
    for topic in doc.get("topics") or []:
        if not isinstance(topic, dict):
            continue
        if rungs is None:
            walk(topic.get("title"), "title")
        for level, body in (topic.get("levels") or {}).items():
            if rungs is None or level in rungs:
                walk(body, level)
        if rungs is None or "l3" in rungs:
            walk(topic.get("l3"), "l3")
    return "\n".join(out)


def deck_claims(doc: Deck) -> dict[str, dict[str, Any]]:
    """``{claim_id: {"in_l4": bool | None, "cells": int}}`` for one deck.

    Read from the two places engine B records which gathered fact a surface
    renders: each rung's ``provenance`` and the accuracy ledger's ``cells``.
    ``__title__`` is the deck's own heading, not a claim.
    """
    claims: dict[str, dict[str, Any]] = {}

    def note(cid: Any, in_l4: Any = None) -> None:
        if not isinstance(cid, str) or not cid or cid.startswith("__"):
            return
        entry = claims.setdefault(cid, {"in_l4": None, "cells": 0})
        entry["cells"] += 1
        if isinstance(in_l4, bool):
            entry["in_l4"] = bool(entry["in_l4"]) or in_l4

    for topic in (doc.get("topics") or []) if isinstance(doc, dict) else []:
        for body in ((topic or {}).get("levels") or {}).values():
            for prov in (body or {}).get("provenance") or []:
                note((prov or {}).get("claim"))
    cells = ((doc.get("accuracy") or {}).get("cells") or {}) if isinstance(doc, dict) else {}
    for entries in cells.values():
        for e in entries or []:
            if isinstance(e, dict):
                note(e.get("claim"), e.get("in_l4"))
    return claims


def _as_text(obj: TextOrDeck) -> str | None:
    return deck_text(obj) if _is_deck(obj) else obj  # type: ignore[return-value]


def equivalence_report(source: TextOrDeck, rewritten: TextOrDeck) -> dict[str, Any]:
    """What the rewrite dropped, and what it invented.

    ``dropped`` is the real signal. ``added`` is weaker but worth having:
    a figure in the output that was not in the input is a hallucination,
    and this is the cheapest place in the pipeline to notice one.

    ``equivalent`` is True only when nothing was dropped. An empty source
    is trivially equivalent — there was nothing to lose.

    Either side may be a deck2 DeckDoc. When BOTH are, the report also
    carries ``claims`` and a claim the source deck renders that the rewrite
    does not is a drop like any atom.
    """
    src = extract_atoms(_as_text(source))
    out = extract_atoms(_as_text(rewritten))
    dropped = {k: sorted(v - out[k]) for k, v in src.items() if v - out[k]}
    added = {k: sorted(v - src[k]) for k, v in out.items() if v - src[k]}
    report: dict[str, Any] = {
        "equivalent": not dropped,
        "dropped": dropped,
        "added": added,
        "atoms_checked": sum(len(v) for v in src.values()),
    }
    if _is_deck(source) and _is_deck(rewritten):
        a, b = deck_claims(source), deck_claims(rewritten)  # type: ignore[arg-type]
        lost = sorted(set(a) - set(b))
        report["claims"] = {
            "source": len(a),
            "rewritten": len(b),
            "shared": len(set(a) & set(b)),
            "dropped": lost,
            "added": sorted(set(b) - set(a)),
            "not_in_l4": sorted(c for c, e in b.items() if e.get("in_l4") is False),
        }
        if lost:
            report["dropped"]["claim"] = lost
            report["equivalent"] = False
    return report


def deck_pair_report(
    deck_a: Deck, deck_b: Deck, *, source: TextOrDeck = None
) -> dict[str, Any]:
    """Two decks from one source: did either drop what the other kept, or
    what the source said?

    ``equivalent`` holds only when BOTH directions are clean and, given a
    source, each deck keeps every source atom. Direction matters because a
    one-sided check lets the richer deck hide the poorer one's loss.
    """
    report: dict[str, Any] = {
        "a_vs_b": equivalence_report(deck_a, deck_b),
        "b_vs_a": equivalence_report(deck_b, deck_a),
    }
    if source is not None:
        report["source_vs_a"] = equivalence_report(source, deck_a)
        report["source_vs_b"] = equivalence_report(source, deck_b)
    report["equivalent"] = all(r["equivalent"] for r in report.values())
    # Recorded, never scored: which kit each deck was baked in. Equivalence
    # across DIFFERENT paints is the content-orthogonal-to-paint claim shown.
    report["paint"] = {"a": _paint(deck_a), "b": _paint(deck_b)}
    report["paint"]["same"] = report["paint"]["a"] == report["paint"]["b"]
    return report


def _paint(doc: Deck) -> Optional[dict[str, Any]]:
    kit = doc.get("kit") if isinstance(doc, dict) else None
    return {"id": kit.get("id"), "appearance": kit.get("appearance")} if isinstance(kit, dict) else None


def extractor_fingerprint() -> str:
    """Short hash of the atom patterns, so a stored result says WHICH
    extractor produced it. A result computed with other patterns is a
    different measurement, and nothing else would tell you."""
    src = "".join(p.pattern for p in _PATTERNS.values()) + _NUMBER.pattern
    src += inspect.getsource(_normalise)
    return hashlib.sha256(src.encode("utf-8")).hexdigest()[:12]


def equivalence_clause(report: dict[str, Any] | None) -> str:
    """One line for a log or a caller, or "" when there is nothing to say."""
    if not report or report.get("equivalent"):
        return ""
    bits = [f"{kind}: {', '.join(vals)}" for kind, vals in
            (report.get("dropped") or {}).items()]
    return "rewrite dropped — " + " · ".join(bits)
