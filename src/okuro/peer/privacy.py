# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.privacy — refuse to SHIP text that describes the reader's
#   profile back to the reader. Profile wording (basis words, axis names,
#   mode phrasing, x/5 scores) belongs in the prompt and nowhere else.
# index: ProfileWordingLeak | BASIS_WORDS | MODE_PHRASES | REFUSE/REPORT |
#   _RULES | def scan_profile_wording | def enforce_no_profile_wording
# AGENT_HEADER_END -->
"""The reader must never read their own profile.

WHAT THIS GUARDS. Every adaptation path in okuro writes the recipient's
cognitive profile into a PROMPT: ``jargon=3/5``, ``information_depth``,
``(assumed)``, ``(prior)``, "skip the basics — no background or definitions".
That is correct — it is how the model learns the shape to write in. What is
never correct is the model copying that vocabulary into its OUTPUT, because
the output is the thing the person actually receives. A deck cell reading
"jargon 3/5 (assumed)", or a translated email that opens "explaining the
basics, since your knowledge here is assumed", tells the recipient they have
been profiled, shows them the grade, and shows them the grade's confidence.
A guess, presented to its subject as a measurement.

IT GUARDS OUTPUT, NEVER THE PROMPT. The translate prompt legitimately carries
every word in this module, and so does the reader view it is built from.
Scanning either would refuse the correct behaviour. Both call sites pass text
that is already finished — a built DeckDoc, a returned translation.

WHY IT LIVES IN PEOPLE. The vocabulary is the people module's, derived from
``peer.axis_registry`` where it can be. A copy in prism and a copy in
translate would drift the moment an axis is added, and the surface that
forgot to update would be the one that ships the leak. One checker, two
callers — prism's ``assemble_deck`` and ``peer.translate.person_translate``.

PRECISION IS THE WHOLE DESIGN. A refusal that fires on an ordinary English
word is worse than no guard: it would block real decks, and the fix everyone
reaches for is to delete the guard. So:

  * single-word axis ids ("format", "jargon", "pace", "density") are NOT
    matched bare — only carrying a score, which is what makes them profile
    output rather than English;
  * basis words ("measured", "extracted") are NOT matched bare — a deck may
    legitimately say a latency was measured. They match only as an
    ANNOTATION: parenthesised, after "basis:", or after an axis id;
  * a lone profile word REPORTS rather than refuses. Measured against all 18
    stored decks, the two single-element rules would have blocked two real
    decks and the composite rules blocked none — see the note above _RULES.

Gated by ``people.strict`` like every other behaviour change in this module:
lenient warns and ships, so one config line rolls it back without a deploy.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

from okuro.peer.axis_registry import axis_ids


class ProfileWordingLeak(ValueError):
    """Raised when finished, recipient-facing text describes the profile.

    ``hits`` carries every match: ``{"rule", "match", "where"}``.
    """

    def __init__(self, message: str, hits: list[dict[str, str]]):
        super().__init__(message)
        self.hits = hits


# The basis vocabulary — peer.cognitive_profile.BASIS_BY_SOURCE's values, plus
# "prior", which is the same channel by another name: format_sliders_for_prompt
# appends "(prior)" to any axis nobody confirmed.
BASIS_WORDS: tuple[str, ...] = (
    "assumed", "measured", "self-reported", "self reported", "extracted", "prior",
)

# Mode phrasing. These are fragments of the per-topic guidance the translate
# prompt carries (peer.translate._MODE_WORDS) — the lines most likely to be
# echoed, because they are instructions written in the output's own language.
# tests/peer/test_privacy_guard.py pins that every phrase _MODE_WORDS emits is
# covered here, so the two cannot drift apart silently.
MODE_PHRASES: tuple[str, ...] = (
    "explain the basics",
    "skip the basics",
    "no background or definitions",
    "define its terms",
    "add one plain example",
    "nothing known about them here",
)

_AXES: tuple[str, ...] = axis_ids()
# Only the compound ids. A bare "format" or "pace" is English.
_COMPOUND_AXES: tuple[str, ...] = tuple(a for a in _AXES if "_" in a)

_ANY_AXIS = "|".join(re.escape(a) for a in sorted(_AXES, key=len, reverse=True))

# SEVERITY, AND WHY IT EXISTS. Measured 2026-09-23 against all 18 decks in
# ~/.okuro/prism-deck2: a rule that fires on ONE profile word alone refused 2
# of them, and both refusals were wrong.
#
#   * "OKURO — The Complete Reference" lists need_for_cognition and
#     regulatory_focus in a table of axes and their backing instruments. The
#     axis names are that deck's SUBJECT, not its reader's grade.
#   * "Prism: sound design, broken execution" annotates research figures
#     "0.17-0.35 _(measured)_". That is a data provenance note, the ordinary
#     meaning of the word.
#
# A composite — two profile elements bound together, "jargon 3/5", "basis:
# assumed" — fired on NONE of the 18. That is the shape prose does not produce
# by accident, and it is every shape the prompt actually emits. So composites
# REFUSE and singles REPORT: the single still surfaces (a deck warning, a log
# line), it just does not block a deck that was only talking about okuro.
REFUSE, REPORT = "refuse", "report"

_RULES: tuple[tuple[str, re.Pattern[str], str, str], ...] = (
    (
        "axis_score",
        # "jargon 3/5", "jargon=3/5", "jargon: 3 / 5", "jargon 3 out of 5".
        re.compile(r"\b(?:" + _ANY_AXIS + r")\b\s*[:=]?\s*[0-5]\s*(?:/|\bout of\b)\s*5\b",
                   re.IGNORECASE),
        "an axis with its score — the reader's own grade",
        REFUSE,
    ),
    (
        "basis_labelled",
        re.compile(r"\bbasis\b\s*[:=]\s*(?:" + "|".join(re.escape(w) for w in BASIS_WORDS)
                   + r")\b", re.IGNORECASE),
        "a provenance basis, labelled",
        REFUSE,
    ),
    (
        "axis_basis",
        # "jargon: assumed", "information_depth = measured".
        re.compile(r"\b(?:" + _ANY_AXIS + r")\b\s*[:=]\s*(?:"
                   + "|".join(re.escape(w) for w in BASIS_WORDS) + r")\b", re.IGNORECASE),
        "a provenance basis, next to the axis it grades",
        REFUSE,
    ),
    (
        "mode_phrasing",
        re.compile("|".join(re.escape(p) for p in MODE_PHRASES), re.IGNORECASE),
        "per-topic mode guidance, meant for the model",
        REFUSE,
    ),
    (
        "axis_name",
        re.compile(r"\b(?:" + "|".join(re.escape(a) for a in _COMPOUND_AXES) + r")\b",
                   re.IGNORECASE),
        "an axis id — the profile's internal vocabulary",
        REPORT,
    ),
    (
        "basis_annotation",
        # Parenthesised, which is how the prompt renders it — and also how a
        # research table annotates a figure, hence REPORT.
        re.compile(r"[(\[]\s*(?:" + "|".join(re.escape(w) for w in BASIS_WORDS)
                   + r")\s*[)\]]", re.IGNORECASE),
        "a provenance basis — how sure okuro is about the reader",
        REPORT,
    ),
)


def _strings(obj: Any, path: str = "") -> Iterator[tuple[str, str]]:
    """Every string VALUE in a nested structure, with its dotted path.

    Keys are skipped: a dict key is structure, not text anybody reads.
    """
    if isinstance(obj, str):
        yield path or "text", obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _strings(v, f"{path}.{k}" if path else str(k))
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            yield from _strings(v, f"{path}[{i}]")


def scan_profile_wording(obj: Any) -> list[dict[str, str]]:
    """Find profile wording in finished, recipient-facing content.

    ``obj`` may be a string or any nesting of dicts / lists holding strings —
    a built DeckDoc, one cell, a translated message. Pure: it decides nothing
    and raises nothing, so a caller that only wants to look can call it.
    """
    hits: list[dict[str, str]] = []
    for where, text in _strings(obj):
        if not text:
            continue
        for rule, pattern, why, severity in _RULES:
            for m in pattern.finditer(text):
                hits.append({"rule": rule, "match": m.group(0).strip(),
                             "where": where, "why": why, "severity": severity})
    return hits


def enforce_no_profile_wording(obj: Any, *, surface: str) -> list[dict[str, str]]:
    """Refuse ``obj`` under ``people.strict`` if it describes the profile.

    Raises :class:`ProfileWordingLeak` on a ``REFUSE`` hit under strict.
    ALWAYS returns the hits it did not raise on — the ``REPORT`` ones — so the
    caller can ship them as a warning. A clean scan returns ``[]``.
    """
    from okuro.peer.flags import people_strict_enabled, warn_lenient

    hits = scan_profile_wording(obj)
    if not hits:
        return []
    blocking = [h for h in hits if h["severity"] == REFUSE]

    if not people_strict_enabled():
        warn_lenient(
            f"peer.privacy.{surface}",
            f"{len(hits)} piece(s) of profile wording ship to the reader, "
            f"first: {hits[0]['match']!r} at {hits[0]['where']}",
        )
        return hits
    if not blocking:
        return hits

    shown = blocking[:8]
    detail = "\n".join(f"  {h['where']}: {h['match']!r} — {h['why']}" for h in shown)
    more = f"\n  … and {len(blocking) - len(shown)} more" if len(blocking) > len(shown) else ""
    raise ProfileWordingLeak(
        f"{surface}: the output describes the reader's own profile back to "
        f"them in {len(blocking)} place(s). This vocabulary belongs in the prompt, "
        f"never in what the person receives — it shows them they were graded, "
        f"and how sure okuro is about the grade.\n" + detail + more,
        blocking,
    )


__all__ = [
    "BASIS_WORDS",
    "MODE_PHRASES",
    "REFUSE",
    "REPORT",
    "ProfileWordingLeak",
    "enforce_no_profile_wording",
    "scan_profile_wording",
]
