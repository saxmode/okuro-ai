# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro·prism workflow NODE 6 (assemble) — the SAVE stage the drawn
#   workflow was missing. Takes the run's authored topics + the AGENT's component
#   choices (reasoned over prism_library, Phase D), builds solver SlidePlans,
#   validates them against the typed boundary (schema.validate — a wrong choice is
#   REFUSED with defects, never repaired silently), runs the ladder gate + accuracy
#   accounting, composes the v4 kit via build_deck_doc, and persists to the deck2
#   store. The ONLY way a workflow deck is saved; legacy facet tools are sealed.
# index: convert_topic | _refuse_profile_wording | assemble_deck
# AGENT_HEADER_END -->
"""Assemble the workflow's authored topics into a saved deck2 deck.

Levels exist BY JOB (Phase C) — this module never re-authors them. It drops one
only when it restates its shallower sibling (K3, gate.collapse_padding).
The agent owns component choice; code owns validation, geometry and persistence.
Hard refusals: schema boundary violations (wrong component for a shape, no focal,
bad reading order). Refused under ``prism.strict``: ladder-gate breaches (P2.4).
Reported, not refused: accuracy deficits, and a padded level dropped from a thin
topic (K3).

**One content IR, author to render (P1.2).** Every authored block becomes its
OWN render claim — its text, its shape, its items — and that is what the solver
lays out, the schema validates and the kit paints. The gathered facts it cites
ride along as PROVENANCE: they are the unit's ``claim_ids`` (the cross-level
identity the ladder gate's superset check needs) and the source of its verbatim
quotes. Until P1.2 the unit rendered the cited FACT instead, so the text written
for each level was dropped at save and every level repeated the same gathered
sentences ("Don't buy yet", authored at t1.L1, appeared 0 times in the deck).
"""
from __future__ import annotations

import logging
from typing import Any, Optional
from urllib.parse import quote

from okuro.prism.authoring.accuracy import AccuracyReport, account
from okuro.prism.authoring.gate import check_ladder, collapse_padding
from okuro.prism.authoring.ladder import L4Doc, LadderDoc, RenderedUnit
from okuro.prism.authoring.topic import ClaimGrounding, TopicSource
from okuro.prism.depth import display_map
from okuro.prism.solver.density import slide_density
from okuro.prism.solver.schema import Claim, InformationUnit, SlidePlan, validate
from okuro.prism.workflow.gather import GROUNDING_FLOOR
from okuro.prism.workflow.kit_budget import shape_budget, unrenderable
from okuro.prism.workflow.layout import derive_family, reading_order
from okuro.prism.workflow.tables import place_tables, rows_already_shown
from okuro.prism.workflow.types import AuthoredTopic, reader_avoid

logger = logging.getLogger(__name__)

LEVELS = ("L1", "L2", "L3")


class AssembleDefects(ValueError):
    """The save was refused. ``defects`` name every violation, agent-fixable."""

    def __init__(self, defects: list[dict[str, str]]):
        self.defects = defects
        super().__init__(f"{len(defects)} defect(s) — save refused")


def _refuse_profile_wording(doc: dict[str, Any]) -> list[dict[str, str]]:
    """Refuse a built deck that describes the reader's profile back to them.

    The CHECKER is people's (``peer.privacy``) — it owns the vocabulary, which
    is derived from the axis registry, so prism cannot drift from it by adding
    an axis. What prism owns is the shape of the refusal: an
    :class:`AssembleDefects` the agent can act on, like every other boundary
    violation in this module, rather than a foreign exception escaping the
    save. Under ``people.strict`` off, the checker warns and this returns the
    hits so they ship with the deck's warnings.

    Runs on the BUILT doc, which is the only place it can run: the leak may be
    in a title the author wrote or a cell the composer produced, not just in
    something this module put there. Same reason as the attribution lint.

    What comes BACK are the report-severity hits — a lone axis name, a lone
    "(measured)". Measured against all 18 stored decks, refusing those would
    have blocked two real ones (okuro's own reference deck lists its axes; a
    research deck annotates figures "(measured)"), so they ship as warnings
    with the deck, the way an accuracy deficit does.
    """
    from okuro.peer.privacy import ProfileWordingLeak, enforce_no_profile_wording

    try:
        return enforce_no_profile_wording(doc, surface="prism assemble")
    except ProfileWordingLeak as exc:
        raise AssembleDefects([
            {"where": h["where"],
             "what": f"{h['match']!r} — {h['why']}; the deck tells its reader "
                     f"how okuro profiled them",
             "fix": "re-author the cell in the reader's own subject matter — "
                    "the profile shapes the words, it is never one of them"}
            for h in exc.hits[:10]
        ]) from exc


def _claims_for(topic: AuthoredTopic) -> tuple[dict[str, Claim], dict[str, ClaimGrounding]]:
    """One Claim per gathered fact (fact ids are the cross-level identity that
    makes superset checks meaningful). Tier: the most important block that cites
    the fact wins; a fact no block cites stays tier 1 (L4-only material)."""
    tier_by_fact: dict[str, int] = {}
    for lvl in topic.levels.values():
        for b in lvl.blocks:
            for fid in b.fact_ids:
                tier_by_fact[fid] = min(tier_by_fact.get(fid, b.tier), b.tier)
    claims: dict[str, Claim] = {}
    grounding: dict[str, ClaimGrounding] = {}
    for f in topic.facts:
        claims[f.id] = Claim(
            id=f.id, text=f.text, shape=f.shape,
            tier=tier_by_fact.get(f.id, 1), items=f.items, chars=len(f.text),
            # Full width: a table fact's rows keep every column (P1.8).
            items_content=tuple(tuple(t) for t in f.items_content),
            columns=tuple(f.columns),
        )
        grounding[f.id] = ClaimGrounding(source_quote=f.evidence)
    return claims, grounding


def _block_claim(block: Any, level: str, topic_id: str, facts: dict[str, Claim],
                 claims: dict[str, Claim],
                 grounding: dict[str, ClaimGrounding]) -> tuple[str, list[str]]:
    """The block's RENDER claim, plus the fact ids it cites (its provenance).

    The render claim is the block exactly as authored for this level — text,
    shape, items. Its grounding carries the first cited fact's verbatim quote; a
    block citing no fact is flagged synthesized so accuracy reports it, never
    hides it. Returns ``(render_claim_id, provenance_ids)``; with no cited fact
    the provenance is the render claim itself, as before.
    """
    # Level-scoped: the SAME block id may be authored on several levels, and each
    # level's text is its own. The author's ids already carry the prefix.
    base = block.id if (block.id or "").startswith(f"{topic_id}.{level}.") \
        else f"{topic_id}.{level}.{block.id or block.job or 'anon'}"
    cid, n = base, 1
    while cid in claims:
        n += 1
        cid = f"{base}~{n}"
    cited = [fid for fid in block.fact_ids if fid in facts]
    claims[cid] = Claim(
        id=cid, text=block.text, shape=block.shape, tier=block.tier,
        items=max(1, len(block.items_content)), chars=len(block.text),
        items_content=tuple(tuple(t) for t in block.items_content),
        columns=tuple(getattr(block, "columns", None) or ()),
    )
    quote = next((grounding[f].source_quote for f in cited
                  if f in grounding and grounding[f].source_quote), "")
    grounding[cid] = (ClaimGrounding(source_quote=quote) if cited
                      else ClaimGrounding(synthesized=True))
    return cid, (cited or [cid])


def convert_topic(
    topic: AuthoredTopic,
    choices: dict[str, list[str]],
    family: str,
    arrangements: Optional[dict[str, str]] = None,
    topic_num: int = 0,
) -> tuple[Optional[LadderDoc], Optional[TopicSource], list[dict[str, str]]]:
    """Authored levels + per-block component choices -> LadderDoc.

    ``choices`` maps level -> component id per block, in block order. Every
    boundary violation becomes a defect naming the level/block; any defect means
    no LadderDoc (refusal, not repair).
    """
    defects: list[dict[str, str]] = []
    facts, fact_grounding = _claims_for(topic)
    # `claims` is everything the deck can render or cite: the facts (provenance,
    # the L4 digest) plus one render claim per authored block, added below.
    claims: dict[str, Claim] = dict(facts)
    grounding: dict[str, ClaimGrounding] = dict(fact_grounding)
    plans: dict[str, SlidePlan] = {}
    units: dict[str, list[RenderedUnit]] = {}

    for lvl in LEVELS:
        authored = topic.levels.get(lvl)
        if authored is None or not authored.blocks:
            # K3 (2026-09-22): a thin topic shows fewer levels, never padded ones,
            # so only the hook is required. A deeper level may be absent.
            if lvl == "L1":
                defects.append({"where": f"{topic.topic_id}.{lvl}",
                                "what": "level missing or empty",
                                "fix": "author L1 — every topic opens on its hook"})
            continue
        comps = choices.get(lvl) or []
        if len(comps) != len(authored.blocks):
            defects.append({
                "where": f"{topic.topic_id}.{lvl}",
                "what": f"{len(authored.blocks)} blocks but {len(comps)} component choices",
                "fix": "pass exactly one component id per block, in block order",
            })
            continue
        ius: list[InformationUnit] = []
        rus: list[RenderedUnit] = []
        for b, comp in zip(authored.blocks, comps):
            rid, prov = _block_claim(b, lvl, topic.topic_id, facts, claims, grounding)
            n_items = max(1, len(b.items_content)) if b.items_content else None
            # The solver, schema and kit see the AUTHORED block ...
            ius.append(InformationUnit([rid], comp, b.emphasis, items=n_items))
            rendered = n_items or claims[rid].items
            # ... the gate and accuracy see what it covers: the cited facts are
            # the cross-level identity, and the most items any of them carries is
            # the M in "N of M — all M in L4".
            total = max((claims[f].items for f in prov), default=rendered)
            # A table block: how many of the cited source table's columns it shows.
            shown_cols = len(claims[rid].columns)
            all_cols = max((len(claims[f].columns) for f in prov), default=0)
            rus.append(RenderedUnit(
                claim_ids=tuple(prov), component=comp, emphasis=b.emphasis,
                rendered_items=rendered, total_items=max(total, rendered),
                dominant_claim=rid,
                rendered_columns=shown_cols if all_cols else 0,
                total_columns=max(all_cols, shown_cols) if all_cols else 0,
            ))
        # Answer first: the focal unit is read first even when it was authored
        # second. Was `list(range(n))` — a permutation validator that only ever
        # saw the identity.
        # P3.3 THE ARRANGEMENT REACHES THE SOLVER. `SlidePlan.arrangement` and
        # `solve._resolve_arrangement` have existed since P4.1 and had no caller:
        # this line built every plan with arrangement=None, so the library's
        # layout-signature table was advice the agent could read and never act on.
        # It can only ever RESTRICT the beam to that arrangement's spans intersected
        # with the family whitelist — never widen the freeze.
        # P3.1: the level's own assertion rides on the plan as CHROME — it adds
        # no unit, so every validator below sees the same slide it always did.
        # The eyebrow names the SECTION this slide belongs to. The viewer shows
        # that in its breadcrumb, but an exported deck and a screenshot have no
        # breadcrumb, and the reference decks put it on the slide itself.
        plan = SlidePlan(lvl, family, ius, reading_order(ius),
                         arrangement=(arrangements or {}).get(lvl) or None,
                         headline=getattr(authored, "headline", "") or "",
                         subhead=getattr(authored, "subhead", "") or "",
                         eyebrow=topic.title or "",
                         eyebrow_num=f"{topic_num:02d}" if topic_num else "")
        for err in validate(plan, claims):
            defects.append({"where": f"{topic.topic_id}.{lvl}", "what": err,
                            "fix": "re-choose via prism_library so the component "
                                   "fits the block's shape and emphasis rules hold"})
        plans[lvl] = plan
        units[lvl] = rus

    if defects:
        return None, None, defects

    body = "\n\n".join(
        (f"## {s.heading}\n\n{s.body}" if s.heading else s.body)
        for s in topic.l4.sections
    )
    # The L4-coverage gate proves each mined quote appears in the master doc; the
    # workflow's L4 is authored prose, so append the verbatim spans — the same rule
    # the product path applies in authoring/from_mine.py. The FACTS' spans: a
    # block's quote is one of them, so reading the blocks too only duplicated.
    spans = list(dict.fromkeys(g.source_quote for g in fact_grounding.values()
                               if g.source_quote and g.source_quote not in body))
    if spans:
        body += "\n\n## Evidence\n\n" + "\n\n".join(f"> {s}" for s in spans)

    # The M in "all M in L4" is the gathered facts, not the blocks written from them.
    l4 = L4Doc(topic.topic_id, topic.title, body, tuple(facts))
    loads = {lvl: float(sum(u.rendered_items for u in us) + len(us))
             for lvl, us in units.items()}
    densities = {
        lvl: slide_density([(u.component, u.rendered_items, 6) for u in us])
        for lvl, us in units.items()
    }
    ladder = LadderDoc(
        topic_id=topic.topic_id, family=family, claims=claims, grounding=grounding,
        plans=plans, units=units, loads=loads, densities=densities, l4=l4,
    )
    # The source's claims are the MINED material only — the facts. A block's
    # render claim is written from them; counting it as mined would inflate M.
    source = TopicSource(
        topic_id=topic.topic_id, title=topic.title, claims=facts,
        master_doc=body, grounding=grounding,
    )
    return ladder, source, []


class PreparedDeck:
    """The deck as a save will judge it, before any refusal.

    Built once by ``prepare_deck`` and read by BOTH ``assemble_deck`` and the
    dry run (``preflight``). Two copies of this preparation drifted the moment
    P2.4 dropped padded levels in one of them: the dry run then predicted
    breaches on levels the save no longer ships.
    """

    def __init__(self) -> None:
        self.authored: list[AuthoredTopic] = []
        self.choices: dict[str, dict[str, list[str]]] = {}
        self.tables_placed: list[Any] = []
        self.tables_unplaced: list[Any] = []
        #: Tables whose form the reader's envelope rules out with nothing left
        #: in the kit to carry them. A warning that names what is missing — the
        #: data ships regardless (READER_FORM_RULE).
        self.table_kit_gaps: list[str] = []
        #: (topic, level, block index) of every block code placed — the agent
        #: chose no component for it, so a repair must neither move it nor
        #: hand its component back in the agent's choices.
        self.placed_blocks: frozenset[tuple[str, str, int]] = frozenset()
        self.ladders: list[LadderDoc] = []
        self.sources: list[TopicSource] = []
        self.accuracies: list[AccuracyReport] = []
        self.defects: list[dict[str, str]] = []
        self.ladder_breaches: list[dict[str, str]] = []
        self.thin: dict[str, dict[str, Any]] = {}
        self.quota_input: list[tuple[str, dict[str, list[Any]], dict[str, Any]]] = []


def prepare_deck(authored: list[AuthoredTopic], choices: dict[str, dict[str, list[str]]],
                 family: str, brief: Any = None,
                 gatherings: Optional[dict[str, Any]] = None,
                 arrangements: Optional[dict[str, dict[str, str]]] = None) -> PreparedDeck:
    """Place tables, convert every topic, drop padding (K3), judge the ladder."""
    prep = PreparedDeck()
    # P1.8: every gathered table reaches a slide with its whole content — placed
    # in code where no block on that rung carries it, never left to the author's
    # choice. The rung is the topic's DEEPEST, because K3 may have dropped L3.
    (prep.authored, prep.choices, prep.tables_placed, prep.tables_unplaced,
     prep.table_kit_gaps) = place_tables(authored, choices, brief, gatherings)
    # getattr: a caller may hand in a topic double without levels. Keyed on each
    # placement's OWN level — hardcoding "L3" here silently failed to freeze a
    # table placed on L2, and an unfrozen code-placed block is one a repair may
    # move or hand back as an agent choice.
    by_level = {(t.topic_id, lv): [b.id for b in rung.blocks]
                for t in prep.authored
                for lv, rung in (getattr(t, "levels", None) or {}).items()}
    prep.placed_blocks = frozenset(
        (p.topic, p.level, by_level[(p.topic, p.level)].index(p.block))
        for p in prep.tables_placed
        if p.block in by_level.get((p.topic, p.level), []))

    for n, t in enumerate(prep.authored, 1):
        ladder, source, defs = convert_topic(
            t, prep.choices.get(t.topic_id) or {}, family,
            (arrangements or {}).get(t.topic_id), topic_num=n)
        if defs:
            prep.defects.extend(defs)
            continue
        # K3: a level that only restates its sibling is dropped, not shipped, and
        # the payload says so. The gate then judges the levels the reader gets.
        ladder, dropped = collapse_padding(ladder, source)
        kept = getattr(ladder, "units", None)
        if kept is not None and len(kept) < len(LEVELS):
            prep.thin[t.topic_id] = {"levels": list(kept), "dropped": dropped}
        report = check_ladder(ladder, source)
        prep.ladder_breaches.extend(
            {"topic_id": t.topic_id, "check": v.check, "level": v.level, "detail": v.detail,
             # What the re-author loop (P2.5) acts on; getattr for a report double.
             "claim": getattr(v, "claim", ""), "deeper": getattr(v, "deeper", "")}
            for v in getattr(report, "violations", None) or [])
        prep.accuracies.append(account(ladder, report))
        prep.ladders.append(ladder)
        prep.sources.append(source)
        # DECK ORDER, not sorted: adjacency is a property of the sequence the
        # reader walks, so re-ordering here would check a deck nobody sees.
        # getattr, because a caller may hand in a ladder double — a quota check
        # must never be the reason a save that would otherwise work explodes.
        prep.quota_input.append((t.topic_id, getattr(ladder, "units", {}) or {},
                                 getattr(ladder, "claims", {}) or {}))
    return prep


def _quality_signals(authored: list[AuthoredTopic],
                     gatherings: Optional[dict[str, Any]]) -> list[str]:
    """Signals gather measured and used to log-and-forget.

    Both cross a CACHE boundary — gather runs once and its result is reused —
    so they are carried in the IR and read here rather than emitted where they
    were measured. A log line from a cached stage is gone by the time the deck
    exists.
    """
    out: list[str] = []
    for t in authored:
        # getattr throughout: a REPORTING pass must never be the reason a save
        # that would otherwise succeed explodes.
        bad = [f.id for f in (getattr(t, "facts", None) or [])
               if getattr(f, "shape_defaulted", False)]
        if bad:
            out.append(
                f"shape_defaulted: {getattr(t, 'topic_id', '?')} — {len(bad)} fact(s) "
                f"had no usable shape and render as 'narrative' "
                f"(fit-set 8/10 pure text): {bad[:5]}")
    # Blocks the kit cannot carry AS WRITTEN. The quota layer reports the
    # downstream symptom (a component out of its depth or capacity) as a kit
    # gap, correctly — the agent choosing it had no legal option. This names the
    # cause: a block was authored that the rung cannot express.
    for t in authored:
        for level, lv in sorted((getattr(t, "levels", None) or {}).items()):
            for b in getattr(lv, "blocks", None) or []:
                n = len(getattr(b, "items_content", None) or []) or 1
                if unrenderable(level, getattr(b, "shape", ""), n):
                    budget = shape_budget(level, getattr(b, "shape", ""))
                    out.append(
                        f"unrenderable_block: {getattr(t, 'topic_id', '?')}.{level} "
                        f"block {getattr(b, 'id', '?')} is shape "
                        f"{getattr(b, 'shape', '')!r} with {n} item(s); this rung "
                        + (f"holds {budget[0]}-{budget[1]}" if budget
                           else "has NO component for that shape"))

    # A source table no slide in the DECK shows as a table (P1.8). One source
    # table gathered by several topics is one table (same header row + columns).
    held: dict[tuple, list[str]] = {}
    shown: set[tuple] = set()
    for t in authored:
        facts = {f.id: f for f in (getattr(t, "facts", None) or [])
                 if getattr(f, "columns", None)}
        for f in facts.values():
            held.setdefault((f.evidence, tuple(f.columns)), []).append(
                f"{getattr(t, 'topic_id', '?')}/{f.id}")
        for lv in (getattr(t, "levels", None) or {}).values():
            for b in getattr(lv, "blocks", None) or []:
                if getattr(b, "columns", None):
                    shown |= {(facts[fid].evidence, tuple(facts[fid].columns))
                              for fid in getattr(b, "fact_ids", []) if fid in facts}
        # ... and the same content test the placement uses. This signal asked
        # "did anything render it AS a table" and then said the data "reaches
        # no slide", which is a different and, for a rung showing every row
        # individually, false claim. Third site of one root cause: shown is a
        # property of the CONTENT, not of the component.
        shown |= {(f.evidence, tuple(f.columns)) for f in facts.values()
                  if rows_already_shown(t, f)}
    for key, where in held.items():
        if key not in shown:
            out.append(f"table_not_on_slide: source table {', '.join(where)} reaches "
                       "no L1-L3 slide — neither as a table nor row by row (L4 only)")

    for tid, g in (gatherings or {}).items():
        rate = getattr(g, "grounding_rate", 1.0)
        if rate < GROUNDING_FLOOR:
            out.append(
                f"low_grounding: {tid} — only {rate:.0%} of evidence spans trace "
                "verbatim to the source, yet they ship as the deck's per-cell "
                "'verbatim quote' provenance affordance")
        # Material the source HAS and this deck does not: gather refused to emit
        # a fact it could not trace to a verbatim span. A deliberate loss is only
        # honest if it is counted where the deck is read, not in a cached stage's
        # log — the same reason grounding_rate rides the IR.
        lost = getattr(g, "dropped", None) or []
        if lost:
            out.append(
                f"fact_dropped_ungrounded: {tid} — {len(lost)} fact(s) the model "
                "asserted resolved to no verbatim span of the source and are not in "
                f"this deck: {[d.get('id') for d in lost[:5]]}")
    return out


def assemble_deck(
    authored: list[AuthoredTopic],
    choices: dict[str, dict[str, list[str]]],
    *,
    title: str,
    subtext: str = "",
    brand: str = "okuro",
    family: str = "",          # "" = derive from the reader; see workflow/layout.py
    deck_id: str = "",
    artifact_id: str = "",
    artifact_title: str = "",
    brief: Optional[Any] = None,
    mention_audience_members: bool = False,
    gatherings: Optional[dict[str, Any]] = None,
    arrangements: Optional[dict[str, dict[str, str]]] = None,
    kit: str = "",
    appearance: str = "",
    source_body: Optional[str] = None,
) -> dict[str, Any]:
    """Build + persist the deck. Refuses (AssembleDefects) on any boundary
    violation, and (warn_or_fail) on ladder-gate breaches; accuracy deficits ship
    WITH the deck, and ``thin`` names every level dropped as padding.

    ``brief`` is the run's ``RecipientBrief``. Until it was threaded here the
    save dropped every recipient-shaped structure on the floor — the deck
    reached the right store carrying none of what made it recipient-driven, so
    tailoring survived only as the LLM's word choices in stages 2-5.

    ``mention_audience_members`` is D-P1's per-deck toggle, default OFF: chips
    carry the anonymized lens under a generic label unless the deck's owner has
    judged that naming the reader is safe. The lint that proves the toggle is
    what suppresses the name runs in this same call — a gate that lands a phase
    after the thing it gates is not a gate.

    NOT wired here, deliberately: ``lenses`` needs per-persona re-authoring
    through the compiler's deterministic engine, which the workflow replaced —
    that is P5.3 on the workflow's own authoring path. ``illustrate_fn`` is
    dropped rather than plumbed: measured, NO caller in the repo supplies a
    concrete callable, so threading it would wire None to None.
    """
    from okuro.prism.authoring.lenses import resolve_brand_logo
    from okuro.prism.authoring.recipient_slots import (
        audience_from_brief,
        find_attribution,
        personas_from_audience,
        recipient_names,
    )
    from okuro.prism.authoring.to_deckdoc import build_deck_doc
    from okuro.prism.compiler.deck_store import assert_landed, save_deck
    from okuro.prism.config import collect_warnings, strict_enabled, warn_or_fail
    from okuro.prism.workflow.drift import deck_drift, refuse_drift
    from okuro.prism.workflow.reader_surface import find_internals
    from okuro.prism.workflow.quotas import check_quotas

    if not title.strip():
        raise AssembleDefects([{"where": "deck", "what": "no title",
                                "fix": "pass the reader's-entry-point title"}])
    # PAINT: one kit per delivery (``kit`` + ``appearance``, baked by
    # build_deck_doc). A kit that does not resolve is a defect the caller can
    # fix, not a deck quietly painted in okuro's colours.
    if kit:
        from okuro.prism.theme import ResolveError, resolve_kit_theme
        try:
            resolve_kit_theme(kit, appearance or None)
        except ResolveError as exc:
            raise AssembleDefects([{"where": "deck", "what": str(exc),
                                    "fix": "name a kit from `okuro design list`, "
                                           "appearance 'light' or 'dark'"}]) from exc

    # FAMILY. Was the literal "swiss" for every deck ever built. An explicit
    # agent choice still wins — layout choice is the agent's job by design —
    # but an unstated one is now DERIVED from the reader rather than defaulted
    # in silence, and the deck records which of the three happened.
    fam = derive_family(brief, chosen=family)
    family = fam.family
    # ONE preparation for save and dry run alike: tables placed, padded levels
    # dropped, the ladder judged. The dry run must predict THIS deck.
    prep = prepare_deck(authored, choices, family, brief, gatherings, arrangements)
    authored, choices = prep.authored, prep.choices
    tables_placed, tables_unplaced = prep.tables_placed, prep.tables_unplaced
    ladders, sources, accuracies = prep.ladders, prep.sources, prep.accuracies
    defects, ladder_breaches, thin = prep.defects, prep.ladder_breaches, prep.thin
    quota_input = prep.quota_input
    warnings: list[str] = []

    if defects:
        raise AssembleDefects(defects)
    if not ladders:
        raise AssembleDefects([{"where": "deck", "what": "no topics survived",
                                "fix": "author at least one topic before assembling"}])

    # Recipient structure, split by attribution class (D-P1). brand_logo is a
    # property of the DECK — no name can leak through it, so it wires
    # unconditionally. personas carry a reader identity, so they obey the toggle.
    # The BRIEF is the setter of record. People ships
    # RecipientBrief.mention_audience_members and passes it through; prism owns
    # the toggle's meaning and the no-attribution lint. An explicit argument
    # still wins so a caller can force it, but a brief that carries the field
    # must not be ignored — that would be the declared-but-unread failure again,
    # this time across a module boundary.
    #
    # P3.4: with the toggle OFF the chips carried "Reader A · audience" — a
    # label that exists so the PII firewall has something to print, telling the
    # reader nothing. No chip is the honest render; the named chip stays.
    mention_audience_members = bool(
        mention_audience_members or getattr(brief, "mention_audience_members", False))
    audience = audience_from_brief(brief)
    personas = (personas_from_audience(audience, mention_names=True)
                if audience is not None and mention_audience_members else None)

    # Every degradation the build tolerates (compose fallback, un-measured layout,
    # a cell rendering fixture text) reports through warn_or_fail. Collect them so
    # they ship WITH the deck instead of dying in a log line the reader never sees.
    # The sink stays open across the LINT too. Closing it after build_deck_doc
    # left the attribution warning with nowhere to go, so with strict off it
    # logged and vanished — the same "dies in a log line" failure this phase
    # exists to remove. Scope the collection around everything that can degrade.
    # Quality signals gather measured behind the cache. Reported, never
    # refusing: a defaulted shape becomes a hard error in P3, where a claim can
    # be typed correctly rather than merely rejected.
    warnings.extend(_quality_signals(authored, gatherings))
    # A table the reader's avoid list leaves no form for. Not a refusal: the
    # content is on the slide either way, and the deck says which preference it
    # could not honour rather than breaking it in silence.
    warnings.extend(f"kit_gap: {g}" for g in prep.table_kit_gaps)

    with collect_warnings() as degradations:
        # THE DEPTH LADDER, every topic's breaches in one refusal. Was appended to
        # `warnings` and never refused: a deck whose L3 showed less than its L2
        # saved under prism.strict (F1, the dominant failure since 07-13).
        if ladder_breaches:
            warn_or_fail(
                "ladder_gate",
                f"the depth ladder breaks in {len({b['topic_id'] for b in ladder_breaches})} "
                f"topic(s) — each level must show more of the source than the one above "
                f"it and keep every fact that one cites; re-author these levels:\n"
                + "\n".join(f"  {b['topic_id']}.{b['level']} [{b['check']}] {b['detail']}"
                             for b in ladder_breaches),
                breaches=ladder_breaches,
            )
        for u in tables_unplaced:
            warn_or_fail("table_not_placed",
                         f"source table {u} — its data reaches no slide", table=u)
        # ANTI-SAMENESS. The compiler's assert_quotas enforces exactly this and
        # cannot be called here (it takes a PagePlan keyed by archetype), so the
        # rules are ported to components in workflow/quotas.py. A breach the KIT
        # made unavoidable is reported as a library gap rather than refusing a
        # build the agent had no way to fix.
        violations = check_quotas(quota_input, family=family,
                                  avoid=reader_avoid(brief),
                                  placed=prep.placed_blocks)
        for v in violations:
            if v.kit_gap:
                logger.warning("prism quota %s — kit gap: %s", v.code, v)
                warnings.append(f"{v.code} [kit gap]: {v}")
        # P2.2: under strict, EVERY blocking breach at once, each with fixes the
        # solver has placed — not the first one as an exception string.
        blocking = [v for v in violations if not v.kit_gap]
        if blocking and strict_enabled():
            from okuro.prism.workflow.preflight import blocking_defects

            raise AssembleDefects(blocking_defects(
                violations, ladders, family, [t.topic_id for t in authored],
                prep.placed_blocks, reader_avoid(brief)))
        for v in blocking:
            warn_or_fail(v.code, str(v), where=v.where)

        # P1.3 + P1.4: every statement the deck shows, against the source —
        # refused under strict, shipped as the deck's drift report either way.
        drift = deck_drift(authored, title=title, subtext=subtext,
                           body=source_body, artifact_id=artifact_id)
        refuse_drift(drift)

        doc = build_deck_doc(
            ladders, accuracies, deck_id=deck_id or title, title=title, brand=brand,
            tagline=subtext, sources=sources,
            artifact_id=artifact_id, artifact_title=artifact_title,
            personas=personas,
            brand_logo=resolve_brand_logo(brand),
            kit=kit or None, appearance=appearance or None,
        )
        # P5.1: where the reader enters, as resolved by the recipient node.
        entry = (getattr(brief, "audience", None) or {}).get("entry_rung")
        if entry:
            doc["entry_rung"] = entry
        # Which profile shaped this deck (peer.cognitive_profile.profile_stamp,
        # combined over the readers by the profile stage). Absent = a profile
        # cached before the stamp existed; readers must tolerate that.
        for key in ("profile_version", "profile_hash"):
            value = (getattr(brief, "audience", None) or {}).get(key)
            if value:
                doc[key] = value
        doc["drift"] = drift

        # THE LINT, in the same phase as the wiring it gates. Walks the whole
        # built DeckDoc, not just the chips this module produced — a name is a
        # hazard wherever a reader meets it, including a title the author wrote
        # or a composed fragment.
        # Its sibling, one profile deeper: the attribution lint keeps the
        # reader's NAME out of the deck, this keeps the reader's PROFILE out.
        warnings.extend(f"profile_wording: {h['where']}: {h['match']}"
                        for h in _refuse_profile_wording(doc))
        if audience is not None and not mention_audience_members:
            hits = find_attribution(doc, recipient_names(audience))
            if hits:
                warn_or_fail(
                    "audience_attribution",
                    f"deck names {len({h['name'] for h in hits})} audience member(s) in "
                    f"{len(hits)} place(s) with mention_audience_members OFF — "
                    f"first: {hits[0]['where']} → {hits[0]['excerpt']!r}",
                    hits=hits[:10],
                )
        # THE THIRD LINT OF THE SAME FAMILY (P3.4). The two above keep the
        # READER out of the deck; this one keeps the MACHINE out. Measured on
        # run b95c9469d39a: the cover shipped "family japanese · audience
        # single · brand okuro" and a "Reader A · audience" chip. Both were
        # deleted at their source in the same change — this check is what stops
        # a future component putting them back, and it walks the whole doc for
        # the same reason its siblings do.
        internals = find_internals(doc)
        if internals:
            warn_or_fail(
                "reader_internals",
                f"{len(internals)} internal marker(s) reach the reader — "
                f"pipeline ids, build metadata or placeholder text render as deck "
                f"content; first: {internals[0]['where']} → "
                f"{internals[0]['marker']!r} in {internals[0]['excerpt']!r}",
                hits=internals[:10],
            )
    warnings.extend(f"{d['code']}: {d['message']}" for d in degradations)
    saved_id = save_deck(doc)
    # The destination is asserted as a FACT, at the boundary the agent sees.
    # The July-27 wrong-engine run closed `done` on three LLM-judged text
    # criteria, none of which asked which store the deck reached. A returned id
    # is a claim; a file under prism-deck2 is evidence.
    landed = assert_landed(saved_id)
    # The agent reads this payload, so it speaks the reader's dialect (L1-L4),
    # not the deck2 store's L0-L2. The round trip is correct either way; what
    # was wrong is that every intermediate surface spoke a different language.
    # P3.3: the MEASURED height per level, not a bare True/False. A boolean cannot
    # tell a cell 12px over the stage from one 3100px over, and the two are
    # different jobs — the first is a packing near-miss, the second means the level
    # holds more than a slide can hold. The agent reading this payload is the one
    # who has to decide which, so it gets the number.
    def _fit(composed: dict[str, Any]) -> Any:
        """None = un-measured · False = fits the stage · int = the px it renders to."""
        over = composed.get("overflow")
        if over is None:
            return None
        return (composed.get("height_px") or True) if over else False

    overflow = {
        t["id"]: display_map({lvl: _fit(c["composed"])
                              for lvl, c in (t.get("levels") or {}).items()
                              if c.get("composed")})
        for t in doc.get("topics", [])
    }
    # P3.4: the url was the constant "/prism/deck" — it opened the viewer with
    # no deck named, so the agent handing it to a reader handed them whatever
    # the viewer loads by default. The canonical shell route carries the id.
    url = "/deliver/prism?view=deck&id=" + quote(saved_id, safe="")
    return {"deck_id": saved_id, "url": url, "topics": len(ladders),
            "store": "deck2", "path": str(landed),
            "family": fam.family, "family_source": fam.source,
            "family_rationale": fam.rationale,
            "tables_placed": [str(p) for p in tables_placed],
            "overflow": overflow, "thin": thin, "drift": drift["counts"],
            "reauthor": _reauthor_record(authored),
            "warnings": warnings}


def _reauthor_record(authored: list[AuthoredTopic]) -> dict[str, dict[str, Any]]:
    """Per topic, what the re-author loop (P2.5) did: rounds, and the ladder
    breaches and dropped levels before and after it. Empty for a deck whose
    topics never went through the loop."""
    out: dict[str, dict[str, Any]] = {}
    for t in authored:
        rec = getattr(t, "ladder", None) or {}
        if not rec:
            continue
        out[t.topic_id] = {
            "rounds": rec.get("rounds", 0), "reauthored": bool(rec.get("reauthored")),
            "breaches_before": len(rec.get("before") or []),
            "breaches_after": len(rec.get("after") or []),
            "dropped_before": [d.get("level") for d in rec.get("dropped_before") or []],
            "dropped_after": [d.get("level") for d in rec.get("dropped_after") or []],
        }
    return out


__all__ = ["AssembleDefects", "PreparedDeck", "convert_topic", "prepare_deck", "assemble_deck"]
