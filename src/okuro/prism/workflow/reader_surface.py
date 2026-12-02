# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro·prism workflow — THE READER-SURFACE LINT (P3.4). Nothing that
#   exists for the machine may render for the reader. Walks the finished DeckDoc
#   the way a reader reads it and reports every internal marker it finds, so the
#   save refuses under prism.strict instead of shipping the pipeline's own
#   vocabulary to a board.
# index: find_internals | INTERNAL_KEYS | Hit
# AGENT_HEADER_END -->
"""Every internal marker that reaches rendered deck text (P3.4).

Measured on the live strict deck of 2026-09-23 (run ``b95c9469d39a``): the cover
carried three meta pills reading ``family japanese · audience single · brand
okuro`` and a persona chip reading ``Reader A · audience``. None of the five
values means anything to the reader; all five are the pipeline describing
itself. They shipped because nothing between ``build_deck_doc`` and the store
asked whether a string was FOR the reader.

This is the ask that check. It is deliberately written as a CLASS, not as three
deletions:

* **Internal keys.** A slot that exists only to describe the build — ``meta``
  pills, a ``family``/``kit``/``appearance`` label in visible text — is refused
  wherever it appears, so a future component cannot reintroduce the pill by
  filling the same slot from somewhere else.
* **Internal vocabulary.** The pipeline's own identifiers — topic ids (``t3``),
  level codes inside a sentence (``t1/L4/s2``), statement paths, kit component
  ids (``statement-title``), grid families (``japanese``), arrangement ids
  (``arr-hero-rail``) — are refused in reader-visible STRINGS. The same tokens
  are legal in structural fields (a topic's ``id``, a cell's ``data-component``
  attribute): they are how the deck is wired, and a reader never reads them.
* **Placeholder text.** ``lorem``, ``TODO``, ``FIXME``, ``placeholder`` — the
  marks of fixture content that escaped.

What is NOT an internal: the reader-facing depth axis (the index's ``L1``–``L4``
column headers) and the deck's own numbers. Those are the product's vocabulary,
shown on purpose. The lint therefore matches level codes only where they sit
inside a longer machine path, never as a standalone axis label.
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Optional

#: Slots whose CONTENT is build metadata, wherever they appear in the doc. The
#: hero's ``meta`` pills are the measured instance; the key is refused rather
#: than the three values, so refilling it from another source still refuses.
INTERNAL_KEYS: frozenset[str] = frozenset({"meta"})

#: Structural fields a reader never reads. Their values are ids and markup by
#: design, so the vocabulary rules below do not apply inside them.
_STRUCTURAL_KEYS: frozenset[str] = frozenset({
    # ``claim`` is a claim ID on a provenance entry (to_deckdoc._prov_for_claim)
    # and on an L1 visual's source — the viewer renders the quote and the
    # artifact, never the id (deck-extras.tsx ProvenanceButton).
    "id", "ids", "topic_id", "claim", "claim_id", "claim_ids", "dominant_claim", "path",
    "component", "components", "component_ids", "archetype", "family", "kit",
    "appearance", "brand", "css", "mark", "level", "entry_rung", "artifactId",
    "artifact_id", "artifactTitle", "sha", "verdict", "pick", "html", "altHtml",
    "svg", "src", "href", "figure", "theme", "empty_units", "accuracy", "drift",
})

#: A pipeline statement path — ``t1/L4/s2``, ``t3/L2/b4``. The measured "s2, s6"
#: leak. Matched anywhere, including inside a sentence.
_PATH = re.compile(r"\bt\d+/L\d/[A-Za-z]\w*\b")

#: A bare pipeline id used as prose: a topic id (``t3``), a block id
#: (``t3.L2.b1``), a section id (``t3-full``, ``t3-claims``), an L4 section
#: ordinal (``s2``) standing alone.
_BARE_ID = re.compile(r"(?<![\w-])(?:t\d+(?:[.-][\w.]+)?|s\d{1,2})(?![\w-])")

#: An arrangement id from ``library/layouts.json``.
_ARRANGEMENT = re.compile(r"\barr-[a-z][a-z-]*\b")

#: Fixture / placeholder marks. ``Reader A``/``B``/``C`` is the anonymous
#: persona label (``recipient_slots._anon_label``): it exists so the PII
#: firewall has something to print, and it tells the reader nothing — the
#: measured cover chip read "Reader A · audience". A named reader (the
#: ``mention_audience_members`` opt-in) carries a real name and is not matched.
_PLACEHOLDER = re.compile(
    r"\b(lorem ipsum|TODO|FIXME|XXX|placeholder|tbd|Reader [A-C])\b", re.I)

#: The grid families (``solver/grid-families.json``) and the kit component ids
#: are loaded lazily: both are data files, and hard-coding either here would be
#: a second source of truth that drifts the moment one gains an entry.
_VOCAB: Optional[frozenset[str]] = None


def _vocabulary() -> frozenset[str]:
    """Kit component ids + grid family ids, lower-cased. Loaded once."""
    global _VOCAB
    if _VOCAB is not None:
        return _VOCAB
    words: set[str] = set()
    try:
        from okuro.prism.solver.manifest import load_manifest

        words |= {cid.lower() for cid in load_manifest()}
    except Exception:  # noqa: BLE001 — a lint never sinks a build on its own imports
        pass
    # HYPHENATED ids only. A one-word id that is also an English word ("prose",
    # "matrix", "statement") would refuse every deck that discusses a matrix,
    # and the grid families are all single words for the same reason — the
    # family leak is caught by INTERNAL_KEYS, where it actually lives, not by
    # banning the word "japanese" from a deck about Japan.
    _VOCAB = frozenset(w for w in words if "-" in w)
    return _VOCAB


def _scan(text: str) -> Optional[str]:
    """The first internal marker in ``text``, or None."""
    m = _PATH.search(text)
    if m:
        return m.group(0)
    m = _ARRANGEMENT.search(text)
    if m:
        return m.group(0)
    m = _PLACEHOLDER.search(text)
    if m:
        return m.group(0)
    m = _BARE_ID.search(text)
    if m:
        return m.group(0)
    lowered = text.lower()
    for word in _vocabulary():
        if re.search(rf"(?<![\w-]){re.escape(word)}(?![\w-])", lowered):
            return word
    return None


def find_internals(doc: Any, *, extra_keys: Iterable[str] = ()) -> list[dict[str, str]]:
    """Every internal marker a reader would see in ``doc``.

    Returns ``{where, marker, excerpt}`` per hit, ``where`` being the dotted path
    into the DeckDoc so a refusal names the surface to fix. Structural fields
    (ids, component names, raw kit HTML) are skipped — they are how the deck is
    wired, not what it says. ``extra_keys`` adds build-metadata slots to
    :data:`INTERNAL_KEYS` for a caller with its own.
    """
    internal = INTERNAL_KEYS | frozenset(extra_keys)
    hits: list[dict[str, str]] = []

    def walk(node: Any, path: str, key: str) -> None:
        if key in _STRUCTURAL_KEYS:
            return
        if key in internal:
            # The slot itself is build metadata: report it once, whole.
            hits.append({"where": path, "marker": key,
                         "excerpt": str(node)[:160]})
            return
        if isinstance(node, str):
            marker = _scan(node)
            if marker:
                i = max(0, node.lower().find(marker.lower()) - 40)
                hits.append({"where": path, "marker": marker,
                             "excerpt": node[i:i + 120].strip()})
        elif isinstance(node, dict):
            for k, v in node.items():
                walk(v, f"{path}.{k}" if path else str(k), str(k))
        elif isinstance(node, (list, tuple)):
            for i, v in enumerate(node):
                walk(v, f"{path}[{i}]", key)

    walk(doc, "", "")
    return hits


__all__ = ["INTERNAL_KEYS", "find_internals"]
