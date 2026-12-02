# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: PRISM v4 W3 — the CODE LADDER GATE over claim-COVERAGE MAPS (units,
#   not prose — explicitly NOT the dead prose critic.critique_ladder, pre-check
#   REC-3). Checks: (i) every L_n claim traces to the next level with >= its
#   detail; (ii) L1 has exactly one focal; (iii) L4-COVERAGE — every mined claim
#   is verbatim-grounded in the L4 master doc (pre-check REQ-1: the keystone that
#   makes 'all M in L4' a proven fact); the resolution ladder — the SOURCE
#   information a level shows strictly rises L1<L2<L3 — and PADDING: a level that
#   adds too little of it over its shallower sibling restates it (P2.4). It
#   blocks where its caller routes the report through config.warn_or_fail.
# index:
#   LadderViolation / LadderReport / check_ladder / assert_ladder |
#   PADDING_FLOOR / level_information / collapse_padding
# AGENT_HEADER_END -->
"""The resolution-ladder gate — falsifiable, over coverage maps.

This is the gate the whole accuracy affordance rests on. Pairwise traceability
alone proves L1 subset L2 subset L3 (nothing gained upward is lost downward) but
NOT that every mined claim reached the reading level — a claim mined and dropped
from all levels would make "N of M — all M in L4" a lie. Check (iii) closes that
exact truncation-without-indication hole at the root: a mined claim whose verbatim
source slice is absent from the L4 master doc is a gate FAILURE, not a warning.

**Information is measured in the source's own terms (P2.4).** A level's
information is the set of distinct content terms it shows that also occur in the
topic's material (the mined claims, their items, their verbatim quotes). Rewording
adds words but no source terms, so a level that restates its shallower sibling at
greater length does not count as deeper. Items + unit count, the measure this
replaced, both flagged real explanations as flat (an L2 that explains three named
things in three blocks) and passed restatements that repeat the same items.
"""
from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass, field

from okuro.prism.authoring.ladder import (
    LadderDoc, body_signature, shared_same_family,
)
from okuro.prism.authoring.topic import TopicSource
from okuro.prism.solver.schema import validate

_LEVELS = ("L1", "L2", "L3")


@dataclass(frozen=True)
class LadderViolation:
    check: str    # traceability|one-focal|l4-coverage|recomposition|resolution|padding|schema
    level: str
    detail: str
    # Structured for a caller that acts on the breach (the P2.5 re-author loop):
    # the claim a traceability breach is about, and the deeper level of the pair.
    claim: str = ""
    deeper: str = ""


@dataclass
class LadderReport:
    passed: bool
    violations: list[LadderViolation]
    # claim_id -> {level: rendered_items} — the coverage map (auditable evidence).
    coverage: dict[str, dict[str, int]]
    l4_covered: list[str]
    l4_missing: list[str]
    # level -> distinct source terms shown (the resolution axis; evidence).
    information: dict[str, int] = field(default_factory=dict)

    def summary(self) -> str:
        if self.passed:
            return f"ladder OK · {len(self.coverage)} claims · L4-coverage {len(self.l4_covered)}/{len(self.l4_covered)+len(self.l4_missing)}"
        return f"ladder FAIL · {len(self.violations)} violations"


#: A deeper level whose NEW source terms are fewer than this share of its
#: shallower sibling's source terms restates that sibling instead of resolving it.
#: Measured on 40 level steps of 20 topics across four real workflow decks
#: (three artifacts; P2.4 report): the three steps judged by eye to restate their
#: sibling scored 0.09, 0.17 and 0.20; the three lowest judged to add real detail
#: (each restates most of its sibling plus one or two new source points) scored
#: 0.28, 0.30 and 0.32; every other step scored 0.41 or more. 0.25 sits in the
#: gap — a narrow one, so re-measure when more decks exist.
PADDING_FLOOR = 0.25

_TERM = re.compile(r"[^\W_]+(?:['’.][^\W_]+)*")
# Function words carry no information of their own. English + German, the two
# languages decks are authored in; a term shorter than 3 letters without a digit
# is dropped too ("45" and "4u" stay, "of" and "am" go).
_STOPWORDS = frozenset("""
a an and are as at be been being but by can could did do does for from had has have
how if in into is it its itself may might more most much must no nor not of on or
other our out over own same shall should so some such than that the their them then
there these they this those through to too under until up very was we were what when
where which while who whom why will with would you your yours me my he she his her
also just only any all each both few per via vs about above after again against
because before below between during off once here it's that's there's doesn't isn't
aren't don't can't won't
der die das den dem des ein eine einen einem einer eines und oder aber ist sind war
waren wird werden wurde nicht kein keine mit von zu zum zur auf aus bei nach vor
für über unter als wie auch nur noch schon sich sie ihr ihre wir uns ich du er es
man im ins am vom beim dass wenn weil dann denn doch so
""".split())


def _terms(text: str) -> set[str]:
    out: set[str] = set()
    for t in _TERM.findall((text or "").lower()):
        if t in _STOPWORDS or (len(t) < 3 and not any(ch.isdigit() for ch in t)):
            continue
        out.add(t)
    return out


def source_terms(topic: TopicSource) -> frozenset[str]:
    """Every content term the topic's material carries: each mined claim's text and
    items, and its verbatim source quote. NOT the L4 master doc — on the workflow
    path that is authored prose, so its wording would let the same wording at L3
    count as information."""
    out: set[str] = set()
    for cid, c in topic.claims.items():
        out |= _terms(c.text)
        for t in c.content_items():
            out |= _terms(" ".join(x for x in t if x))
        out |= _terms(topic.ground(cid).source_quote)
    return frozenset(out)


def _level_text(ladder: LadderDoc, level: str) -> str:
    """What the reader sees at a level: each unit's rendered claim and the items it
    renders (a shallow level may show N of M)."""
    parts: list[str] = []
    for u in ladder.units.get(level, []):
        c = ladder.claims.get(u.dominant_claim)
        if c is None:
            continue
        parts.append(c.text)
        for t in c.content_items()[: u.rendered_items]:
            parts.extend(x for x in t if x)
    return "\n".join(parts)


def level_information(ladder: LadderDoc, topic: TopicSource) -> dict[str, frozenset[str]]:
    """Per present level: the source terms it shows (see the module docstring)."""
    src = source_terms(topic)
    return {lvl: frozenset(_terms(_level_text(ladder, lvl)) & src)
            for lvl in _LEVELS if lvl in ladder.units}


def _added_share(deep: frozenset[str], shallow: frozenset[str]) -> float:
    return len(deep - shallow) / max(1, len(shallow))


def collapse_padding(ladder: LadderDoc, topic: TopicSource
                     ) -> tuple[LadderDoc, list[dict[str, object]]]:
    """Honest level-collapse (ruling K3, 2026-09-22): a thin topic shows FEWER
    levels, never padded ones.

    Keeps L1, then each deeper level only if it adds at least
    :data:`PADDING_FLOOR` new source information over the last level KEPT. A
    dropped level restated its sibling; the little source material it added is in
    L4, which the L4-coverage check holds to every mined claim. Returns the ladder with only the kept
    levels (``degraded`` set when any was dropped) and one record per dropped
    level, for the caller to report — a collapse is never silent.
    """
    info = level_information(ladder, topic)
    kept = [lvl for lvl in _LEVELS if lvl in ladder.units][:1]
    dropped: list[dict[str, object]] = []
    for lvl in _LEVELS[1:]:
        if lvl not in ladder.units or not kept:
            continue
        prev = kept[-1]
        share = _added_share(info[lvl], info[prev])
        if share < PADDING_FLOOR:
            dropped.append({
                "level": lvl, "against": prev, "added_share": round(share, 2),
                "new_terms": len(info[lvl] - info[prev]), "base_terms": len(info[prev]),
            })
        else:
            kept.append(lvl)
    if not dropped:
        return ladder, []

    def keep(d: dict) -> dict:
        return {k: v for k, v in d.items() if k in kept}

    return dataclasses.replace(
        ladder, plans=keep(ladder.plans), units=keep(ladder.units),
        loads=keep(ladder.loads), densities=keep(ladder.densities), degraded=True,
    ), dropped


def _coverage_map(ladder: LadderDoc, *, own_only: bool = False) -> dict[str, dict[str, int]]:
    """claim_id -> {level: max rendered_items at that level}.

    ``own_only`` keeps only units that RENDER the claim they cover
    (``claim_ids == (dominant_claim,)``): only there is ``rendered_items`` that
    claim's own item count. A workflow unit renders its authored block and covers
    the facts it cites, so its item count belongs to the block — attributing it to
    each cited fact flagged an L1 block naming five things as "5 items" per fact
    and every L2 block explaining one of them as "detail decreases".
    """
    cov: dict[str, dict[str, int]] = {}
    for level in _LEVELS:
        for u in ladder.units.get(level, []):
            if own_only and tuple(u.claim_ids) != (u.dominant_claim,):
                continue
            for cid in u.claim_ids:
                cov.setdefault(cid, {})
                cov[cid][level] = max(cov[cid].get(level, 0), u.rendered_items)
    return cov


def check_ladder(ladder: LadderDoc, topic: TopicSource) -> LadderReport:
    """Run every ladder check. Returns a falsifiable report (passed + violations +
    the coverage map that proves it)."""
    violations: list[LadderViolation] = []
    cov = _coverage_map(ladder)
    own = _coverage_map(ladder, own_only=True)

    # W5 Phase D — a topic may emit a SHORTER ladder (honest level-collapse): only
    # the levels present in ``units`` are gated, and adjacency is over those. A short
    # ladder is CLEAN by construction (its kept levels rise + re-compose); DIRTY only
    # when a PRESENT level fails. L1 (the hook) is always present.
    present = [lvl for lvl in _LEVELS if lvl in ladder.units]
    adjacent = list(zip(present, present[1:]))

    # 0. schema precondition — each present level is a structurally valid SlidePlan.
    for level in present:
        for err in validate(ladder.plans[level], ladder.claims):
            violations.append(LadderViolation("schema", level, err))

    # (ii) L1 has exactly one focal.
    focals = [u for u in ladder.units["L1"] if u.emphasis == "focal"]
    if len(focals) != 1:
        violations.append(LadderViolation(
            "one-focal", "L1", f"expected exactly one focal, found {len(focals)}"))

    # (i) traceability: every L_n claim traces to the NEXT PRESENT level, with >=
    # detail wherever a unit renders the claim itself (see _coverage_map).
    for shallow, deep in adjacent:
        for cid, per_level in cov.items():
            if shallow not in per_level:
                continue
            if deep not in per_level:
                violations.append(LadderViolation(
                    "traceability", shallow,
                    f"claim {cid!r} in {shallow} but absent from {deep} (superset broken)",
                    claim=cid, deeper=deep))
                continue
            mine = own.get(cid, {})
            if shallow in mine and deep in mine and mine[deep] < mine[shallow]:
                violations.append(LadderViolation(
                    "traceability", shallow,
                    f"claim {cid!r}: {deep} renders {mine[deep]} < {shallow} "
                    f"{mine[shallow]} (detail decreases going deeper)",
                    claim=cid, deeper=deep))

    # (iii) L4-COVERAGE — every mined claim verbatim-grounded in the master doc.
    l4_covered: list[str] = []
    l4_missing: list[str] = []
    doc = topic.master_doc or ""
    for cid in topic.mined_claim_ids():
        g = topic.ground(cid)
        quote = (g.source_quote or "").strip()
        if quote and quote in doc:
            l4_covered.append(cid)
        else:
            l4_missing.append(cid)
            violations.append(LadderViolation(
                "l4-coverage", "L4",
                f"mined claim {cid!r} not verbatim-grounded in L4 master doc "
                f"({'empty source_quote' if not quote else 'quote not a substring'})"))

    # R32 — adjacent PRESENT levels must be DISTINCT COMPOSITIONS, not one slide
    # accreting rows: (a) the body macro-skeleton signature (render-family sequence)
    # differs, and (b) a claim shared by adjacent levels RE-COMPOSES (different render
    # family) rather than repeating the identical band. Uses the SAME signature
    # helpers the ladder collapse used to select these levels, so a kept ladder that
    # collapse deemed distinct cannot fail here (single source, no drift).
    for shallow, deep in adjacent:
        su, du = ladder.units[shallow], ladder.units[deep]
        if body_signature(su) == body_signature(du):
            violations.append(LadderViolation(
                "recomposition", shallow,
                f"{shallow} and {deep} share an identical body macro-skeleton "
                f"{body_signature(su)} (accreting rows, not a distinct composition)",
                deeper=deep))
        if shared_same_family(su, du):
            violations.append(LadderViolation(
                "recomposition", shallow,
                f"every claim shared by {shallow}/{deep} keeps the same render family "
                f"(repeated band, not re-composed)", deeper=deep))

    # v4 §1/§3c resolution ladder — INFORMATION strictly rises L1 < L2 < L3 (the
    # "pixeled image -> full resolution" metaphor), measured in source terms (see
    # the module docstring). NOT ink: ink varies by component airiness (a verb-grid
    # of 6 out-inks a tag-wall of 13), so ink monotonicity would fight the
    # information ladder. Ink-ceiling adherence per level is the solver's
    # density_band term. And PADDING: a deeper level must add at least
    # PADDING_FLOOR new source information over its shallower sibling, or it
    # restates that sibling at more length — collapse_padding drops such a level
    # (K3); here it is reported for a ladder that still carries one.
    info = level_information(ladder, topic)
    for shallow, deep in adjacent:
        n_s, n_d = len(info[shallow]), len(info[deep])
        if n_d <= n_s:
            violations.append(LadderViolation(
                "resolution", deep,
                f"{deep} shows {n_d} source terms, {shallow} shows {n_s}: the deeper "
                f"level carries less information, not more", deeper=deep))
        share = _added_share(info[deep], info[shallow])
        if share < PADDING_FLOOR:
            violations.append(LadderViolation(
                "padding", deep,
                f"{deep} adds {len(info[deep] - info[shallow])} new source terms over "
                f"{shallow}'s {n_s} ({share:.0%} < {PADDING_FLOOR:.0%}): it restates "
                f"{shallow} instead of resolving it", deeper=deep))

    return LadderReport(
        passed=not violations, violations=violations, coverage=cov,
        l4_covered=l4_covered, l4_missing=l4_missing,
        information={lvl: len(t) for lvl, t in info.items()},
    )


def assert_ladder(ladder: LadderDoc, topic: TopicSource) -> LadderReport:
    """Blocking form: raise on any violation (pipeline stage guard)."""
    rep = check_ladder(ladder, topic)
    if not rep.passed:
        lines = "\n".join(f"  [{v.check}/{v.level}] {v.detail}" for v in rep.violations)
        raise ValueError(f"ladder gate FAILED ({len(rep.violations)} violations):\n{lines}")
    return rep


__all__ = ["LadderViolation", "LadderReport", "check_ladder", "assert_ladder",
           "PADDING_FLOOR", "level_information", "collapse_padding"]
