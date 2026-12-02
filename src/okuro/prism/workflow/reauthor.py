# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro·prism workflow NODE 7 (reauthor) — the bounded re-author loop
#   (P2.5). Judges every verified topic's depth ladder with the SAME preparation
#   the save and the dry run use (assemble.prepare_deck), re-authors ONLY the
#   breaching levels with the exact breaches named, re-verifies the new text
#   against the source (entail.verify_topic), at most REAUTHOR_ROUNDS times. It
#   never loosens a gate: what still breaches is refused at assemble under
#   prism.strict exactly as before, and ships with the gate's warning when off.
# index: LOOP | REAUTHOR_ROUNDS | provisional_choices | judge_ladder | asks_for | reauthor_all
# AGENT_HEADER_END -->
"""Node 7 — reauthor: the ladder gate's breaches, fed back to the author.

Since P2.4 the save refuses a deck under ``prism.strict`` when a deeper level
drops a fact the level above cites. Every real deck measured on 2026-09-22 was
refused that way (rack-NAS: 12 breaches in 3 topics — t2 L2 dropped L1's buy
verdict, t3 L3 changed subject). The breaches are specific, fact-level fix
lists; this node hands them back to the author instead of to the reader.

* **One judgment.** Breaches come from ``assemble.prepare_deck`` — the function
  the save and the dry run read — never a copy. Components are not chosen yet
  (that is the agent's step, after this node), so the preparation runs on
  PROVISIONAL choices, and only the checks that judge CONTENT drive the loop:
  traceability (a fact missing at a deeper level), resolution (a deeper level
  showing less), and a level dropped as padding (K3). ``schema`` and
  ``recomposition`` judge component choices; the save judges them on the
  agent's — except two adjacent levels that each show only a focal block,
  which no component choice can compose differently.
* **Only the breaching levels** go back, each with what it must keep (every
  fact the levels above it cite) and what is wrong with it. A padded level may
  come back omitted. L4 is never re-authored.
* **A repair must not invent.** Re-authored text is judged again by the verify
  node's machine; text that did not change keeps its verdict (by ``sha``).
* **Bounded and monotone.** At most ``REAUTHOR_ROUNDS`` rounds. A re-authored
  topic is kept only when it scores better — fewer refusing breaches, then
  fewer unsupported statements, then fewer dropped levels; otherwise the
  previous version stands and the next round starts from it.
* **Visible.** Each topic carries ``ladder``: rounds, breaches and dropped
  levels before and after, and per round what was asked and what changed.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from okuro.prism.authoring.gate import PADDING_FLOOR
from okuro.prism.authoring.translate import choose_component
from okuro.prism.workflow.author import reauthor_levels
from okuro.prism.workflow.entail import judge_sources, verify_topic
from okuro.prism.workflow.kit_budget import LEVEL_BLOCK_CEILING, LEVEL_BLOCK_TARGET
from okuro.prism.workflow.types import (
    AuthoredTopic,
    RecipientBrief,
    TopicGathering,
    Understanding,
    WorkflowTopic,
)

logger = logging.getLogger(__name__)

#: Part of the reauthor node's cache key: bump it when the loop's rules change.
LOOP = "ladder-loop-v3"

#: Re-author rounds per deck. Each round re-authors every still-breaching topic
#: once (one call per topic, only its breaching levels), then re-verifies.
REAUTHOR_ROUNDS = 2

LEVELS = ("L1", "L2", "L3")

#: Checks a rewrite of the levels can fix — the loop's targets.
CONTENT_CHECKS = frozenset({"traceability", "resolution", "overfull"})
#: Checks on the agent's component choices, which do not exist before this node.
#: One recomposition case is content, not choice (``_bare_pair``).
COMPONENT_CHECKS = frozenset({"schema", "recomposition"})


def provisional_choices(authored: list[AuthoredTopic]) -> dict[str, dict[str, list[str]]]:
    """A component per block, only so the shared preparation can build the ladder.

    Every content check is independent of which component carries a block — a
    unit's cited facts and rendered items come from the block — so any choice the
    schema boundary accepts yields the same content verdict. The best-fit
    component for the block's shape (``translate.choose_component``) is one.
    """
    return {t.topic_id: {lv: [choose_component(b.shape, max(1, len(b.items_content)),
                                               b.emphasis)
                              for b in t.levels[lv].blocks]
                         for lv in LEVELS if lv in t.levels}
            for t in authored}


def _bare_pair(topic: AuthoredTopic, shallow: str, deeper: str) -> bool:
    """Both levels show ONLY a focal block. The recomposition check compares the
    non-focal blocks' render families; with none on either side both skeletons
    are empty, and no component choice can make the two slides differ — only a
    level with more to show can (measured: rack-NAS t5, L1 and L2 one block each)."""
    def bare(lv: str) -> bool:
        lvl = topic.levels.get(lv)
        return lvl is not None and all(b.emphasis == "focal" for b in lvl.blocks)
    return bool(shallow and deeper) and bare(shallow) and bare(deeper)


def judge_ladder(authored: list[AuthoredTopic], brief: Optional[Any],
                 gatherings: Optional[dict[str, Any]],
                 family: str) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """Per topic: ``{breaches, dropped, unjudged}`` as the save would judge them.

    ``breaches`` excludes the component checks (see the module docstring),
    except a recomposition breach no component choice can fix (``_bare_pair``);
    ``dropped`` is K3's padded-level record; ``unjudged`` names a topic whose
    provisional choices the schema refused, so its ladder could not be built — a
    reported gap, never a silent pass.
    """
    from okuro.prism.workflow.assemble import prepare_deck

    prep = prepare_deck(authored, provisional_choices(authored), family, brief, gatherings)
    out: dict[str, dict[str, list[dict[str, Any]]]] = {
        t.topic_id: {"breaches": [], "dropped": [], "unjudged": []} for t in authored}
    by_id = {t.topic_id: t for t in authored}
    for b in prep.ladder_breaches:
        if b["topic_id"] not in out:
            continue
        if b["check"] in COMPONENT_CHECKS and not (
                b["check"] == "recomposition"
                and _bare_pair(by_id[b["topic_id"]], b.get("level", ""), b.get("deeper", ""))):
            continue
        out[b["topic_id"]]["breaches"].append({k: v for k, v in b.items() if k != "topic_id"})
    # P3.3 OVERFULL LEVELS. The stage fit is measured at save, by which point the
    # only lever left is component choice — and a level with more blocks than a
    # slide holds cannot be rescued by choosing lighter ones. This is the check
    # that CAN run here: block count needs no render, no component and no
    # projection, and above the ceiling the store has no counterexample at all
    # (0 of 27 cells at 6+ blocks fit). So the loop that already rewrites levels
    # gets the one stage-fit breach it can act on, before the choice is made.
    for t in authored:
        for lv, level in (getattr(t, "levels", None) or {}).items():
            n = len(getattr(level, "blocks", None) or [])
            if lv in LEVELS and n > LEVEL_BLOCK_CEILING and t.topic_id in out:
                out[t.topic_id]["breaches"].append(
                    {"check": "overfull", "level": lv, "blocks": n,
                     "detail": f"{n} blocks; no level of {LEVEL_BLOCK_CEILING + 1} "
                               f"or more has ever fitted the slide"})
    for tid, thin in prep.thin.items():
        if tid in out:
            out[tid]["dropped"] = list(thin.get("dropped") or [])
    for d in prep.defects:
        tid = str(d.get("where", "")).rsplit(".", 1)[0]
        if tid in out:
            out[tid]["unjudged"].append(d)
    return out


def _short(claim: str, topic_id: str, level: str) -> str:
    prefix = f"{topic_id}.{level}."
    return claim[len(prefix):] if claim.startswith(prefix) else claim


def asks_for(topic: AuthoredTopic, judged: dict[str, list[dict[str, Any]]]
             ) -> list[dict[str, Any]]:
    """The judgment as re-author asks: ``[{level, breaches, must_keep, may_omit}]``.

    A fact missing at a deeper level targets that deeper level. A block citing no
    gathered fact targets its OWN level: its render claim is level-scoped, so no
    deeper level can ever keep it. A level showing less of the source than the
    one above, or dropped as padding, targets itself — padding may be answered
    by omitting the level. Every target must keep every fact the levels above it
    cite, so fixing L2 does not open a new break at L3.
    """
    tid = topic.topic_id
    facts = {f.id for f in topic.facts}
    asks: dict[str, dict[str, Any]] = {}

    def ask(level: str) -> dict[str, Any]:
        return asks.setdefault(level, {"level": level, "breaches": [], "must_keep": [],
                                       "may_omit": False})

    for b in judged.get("breaches") or []:
        check, level, deeper = b.get("check"), b.get("level", ""), b.get("deeper", "")
        claim = b.get("claim", "")
        if check == "traceability" and claim in facts and deeper:
            ask(deeper)["breaches"].append(
                f"{level} cites fact {claim} and {deeper} does not: {deeper} must state "
                f"it and cite it")
        elif check == "traceability" and claim:
            ask(level)["breaches"].append(
                f"{level} block {_short(claim, tid, level)} cites no gathered fact, so no "
                f"deeper level can keep it: cite the fact(s) it states, or drop the block")
        elif check == "recomposition" and deeper:
            ask(deeper)["breaches"].append(
                f"{level} and {deeper} each show a single focal block and nothing else, so "
                f"the two slides cannot be composed differently: give {deeper} supporting "
                f"blocks beside its focal statement — the elements {level} names, explained "
                f"with their numbers and conditions, each citing its facts")
        elif check == "resolution":
            ask(level)["breaches"].append(
                f"{level} shows less of the source than the level above it "
                f"({b.get('detail', '')}): it must show MORE")
        elif check == "overfull":
            ask(level)["breaches"].append(
                f"{level} has {b.get('blocks')} blocks and a level is ONE 1600x900 "
                f"slide — measured over every deck built so far, no level of "
                f"{LEVEL_BLOCK_CEILING + 1} or more has ever fitted, and what does "
                f"not fit is cut off the slide. Rewrite {level} as "
                f"{LEVEL_BLOCK_TARGET}-3 blocks: merge blocks that make one point, "
                f"and move the rest to L4, which is a reading page with no height "
                f"limit. Keep every fact — fold it into the blocks that remain or "
                f"into L4, never drop it")
        # l4-coverage (gather's evidence) and one-focal (repaired in code) are
        # not the author's to fix; they stay in the record and refuse as before.
    for d in judged.get("dropped") or []:
        level = d.get("level", "")
        if level not in LEVELS or level == "L1":
            continue
        a = ask(level)
        a["may_omit"] = True
        a["breaches"].append(
            f"{level} adds {d.get('new_terms')} new source terms over "
            f"{d.get('against')}'s {d.get('base_terms')} ({float(d.get('added_share') or 0):.0%}"
            f", the floor is {PADDING_FLOOR:.0%}): it restates {d.get('against')} and is "
            f"dropped from the deck. Add source information {d.get('against')} does not "
            f"show, or omit {level} if the gathered material has nothing more")

    cited = {lv: [f for b in topic.levels[lv].blocks for f in b.fact_ids]
             for lv in LEVELS if lv in topic.levels}
    out = []
    for lv in LEVELS:
        if lv not in asks:
            continue
        above = [f for s in LEVELS[:LEVELS.index(lv)] for f in cited.get(s, [])]
        asks[lv]["must_keep"] = [f for f in dict.fromkeys(above) if f in facts]
        out.append(asks[lv])
    return out


def _refusing(judged: dict[str, list[dict[str, Any]]]) -> int:
    return len(judged.get("breaches") or []) + len(judged.get("unjudged") or [])


def _score(topic: AuthoredTopic, judged: dict[str, list[dict[str, Any]]]) -> tuple[int, int, int]:
    counts = (topic.entailment or {}).get("counts") or {}
    return (_refusing(judged),
            int(counts.get("unsupported", 0)) + int(counts.get("unverified", 0)),
            len(judged.get("dropped") or []))


def reauthor_all(
    topics: list[WorkflowTopic],
    understanding: Understanding,
    authored: list[AuthoredTopic],
    gatherings: dict[str, TopicGathering],
    brief: RecipientBrief,
    *,
    family: str,
    first: Optional[dict[str, dict[str, list[dict[str, Any]]]]] = None,
    body: Optional[str] = None,
    rounds: int = REAUTHOR_ROUNDS,
    provider: Optional[str] = None,
    invoke_fn=None,
    batch_fn=None,
) -> list[AuthoredTopic]:
    """Run the loop over the verified topics; returns them with ``ladder`` set.

    ``first`` is ``judge_ladder`` of ``authored`` when the caller already has it
    (the node computes it for its cache key). A re-author call that fails leaves
    the topic as it was, recorded — one topic must not sink the deck.
    """
    order = [a.topic_id for a in authored]
    by_topic = {t.id: t for t in topics}
    before = first if first is not None else judge_ladder(authored, brief, gatherings, family)
    best = {a.topic_id: a for a in authored}
    best_judged = {tid: before[tid] for tid in order}
    history: dict[str, list[dict[str, Any]]] = {tid: [] for tid in order}
    sources: Optional[dict[str, str]] = None

    for n in range(1, max(0, rounds) + 1):
        work = {tid: a for tid in order if (a := asks_for(best[tid], best_judged[tid]))}
        if not work:
            break
        if sources is None:
            sources = judge_sources(topics, understanding, order, body=body)
        trial = dict(best)
        for tid, asks in work.items():
            entry: dict[str, Any] = {"round": n,
                                     "asked": {a["level"]: a["breaches"] for a in asks}}
            history[tid].append(entry)
            wt, g = by_topic.get(tid), gatherings.get(tid)
            if wt is None or g is None:
                entry["error"] = "no topic or gathering for this id"
                continue
            try:
                new, changed = reauthor_levels(wt, g, brief, best[tid], asks,
                                               provider=provider, invoke_fn=invoke_fn)
            except Exception as exc:  # noqa: BLE001 — the previous version stands
                logger.warning("reauthor: %s round %d failed: %s", tid, n, exc)
                entry["error"] = f"{type(exc).__name__}: {exc}"
                continue
            entry["changed"] = changed
            if changed:
                # A repair must not invent: the new text is judged again; text
                # that did not change keeps its verdict.
                new = verify_topic(new, sources[tid], brief, provider=provider,
                                   invoke_fn=invoke_fn, batch_fn=batch_fn,
                                   prior=best[tid].entailment)
                trial[tid] = new
        now = judge_ladder([trial[t] for t in order], brief, gatherings, family)
        for tid in order:
            if tid in work and trial[tid] is not best[tid]:
                kept = _score(trial[tid], now[tid]) < _score(best[tid], best_judged[tid])
                history[tid][-1]["kept"] = kept
                if kept:
                    best[tid], best_judged[tid] = trial[tid], now[tid]
            elif tid not in work:
                best_judged[tid] = now[tid]

    final = [AuthoredTopic.from_dict(best[tid].to_dict()) for tid in order]
    after = judge_ladder(final, brief, gatherings, family)
    for t in final:
        h = history[t.topic_id]
        t.ladder = {
            "loop": LOOP,
            "rounds": len(h),
            "reauthored": any(e.get("kept") for e in h),
            "before": before[t.topic_id]["breaches"],
            "after": after[t.topic_id]["breaches"],
            "dropped_before": before[t.topic_id]["dropped"],
            "dropped_after": after[t.topic_id]["dropped"],
            "unjudged": after[t.topic_id]["unjudged"],
            "history": h,
        }
        if t.ladder["after"]:
            logger.warning("reauthor: %s still breaks the ladder after %d round(s): %d "
                           "breach(es)", t.topic_id, len(h), len(t.ladder["after"]))
    return final


__all__ = ["LOOP", "REAUTHOR_ROUNDS", "CONTENT_CHECKS", "COMPONENT_CHECKS",
           "provisional_choices", "judge_ladder", "asks_for", "reauthor_all"]
