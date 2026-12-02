# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro·prism top-down WORKFLOW RUNNER — wires the recipient-driven nodes
#   over the content-hashed StageCache with resume (--from <node>) and a per-node
#   TRACE for inspectability. Holds no domain logic. Phase B implemented:
#   understand -> recipient -> topicmap. Later phases append to NODE_ORDER.
#   Nodes from gather on are cached PER TOPIC, so a call scoped to one topic
#   computes that topic only (PrismWorkflow._per_topic, author_scope).
# index: NODE_ORDER | NodeTrace | PrismWorkflow | _per_topic | author_scope | run_phase_b
# AGENT_HEADER_END -->
"""The top-down workflow runner.

Same shape as ``compiler.pipeline.PrismCompiler`` on purpose — one cache-aware
wrapper per node, no domain logic in the runner — but a different chain. It runs
in-process and synchronously, so the existing entrypoints (``prism_build_from_artifact``,
``/deck2/compile``) can call it exactly the way they call the compiler today.

**Cache namespace.** ``~/.okuro/prism-workflow/<artifact_id>/``, separate from the
compiler's ``prism-cache``. The two chains have different node names and different
dependency orders; sharing a directory would let one pipeline's ``invalidate_from``
delete the other's work.

**Trace.** Every node records what it did — cached or computed, how long, and a
short summary of its output. This is the inspectability the orchestrator would
have given for free, at a fraction of its cost, and it is what makes a bad deck
diagnosable after the fact rather than only re-runnable.

**Per-topic entries.** understand, recipient and topicmap are one entry per deck.
Every node after them is one entry per TOPIC, keyed on that topic's own inputs
(the re-author loop: per group of topics sharing a source table, the only way
one topic's ladder depends on another's). A call scoped to one topic therefore
computes only that topic, and a whole-deck call is the same per-topic entries
composed in deck order — it reuses what a per-topic call computed and never
diverges from it. Until 2026-11 these nodes were whole-deck entries, and
``prism_deck_author(topic_id=X)`` authored, verified and re-authored EVERY topic
to return one (measured 2026-09-23: 45m32s of server work for one call).
"""

from __future__ import annotations

import dataclasses
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from okuro.prism.compiler.cache import StageCache
from okuro.prism.workflow import author as _author
from okuro.prism.workflow import entail as _entail
from okuro.prism.workflow import gather as _gather
from okuro.prism.workflow import headline as _headline
from okuro.prism.workflow import reauthor as _reauthor
from okuro.prism.workflow import recipient as _recipient
from okuro.prism.workflow import topicmap as _topicmap
from okuro.prism.workflow import understand as _understand
from okuro.prism.workflow.source import SourceText
from okuro.prism.workflow.tables import held_tables, table_groups
from okuro.prism.workflow.types import (
    AuthoredTopic,
    RecipientBrief,
    TopicGathering,
    TopicMap,
    Understanding,
)
from okuro.db.engine import okuro_home

logger = logging.getLogger(__name__)

# The node dependency chain. `invalidate_from(node)` drops it and everything after.
# Phases D-E append here (select, assemble) — never insert silently. `verify` (P1.3)
# judges every authored statement against the source; `reauthor` (P2.5) re-authors
# the levels that break the depth ladder and re-verifies them; `headline` (P3.1)
# writes each level's assertion from its FINAL blocks, after both of those have
# rewritten them; assemble reads its output.
NODE_ORDER: tuple[str, ...] = ("understand", "recipient", "topicmap", "gather", "author",
                               "verify", "reauthor", "headline")


@dataclass
class NodeTrace:
    """What one node did, for after-the-fact diagnosis of a bad deck."""

    node: str
    cached: bool
    ms: int
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


class PrismWorkflow:
    """Runs the top-down recipient loop for one (artifact, recipients, brand) build."""

    def __init__(
        self,
        artifact_id: str,
        recipients: list[str],
        *,
        brand: str = "",
        brand_pins: Optional[dict[str, str]] = None,
        cache_dir: Optional[str | Path] = None,
        provider: Optional[str] = None,
        invoke_fn=None,
    ):
        self.artifact_id = str(artifact_id)
        self.recipients = list(recipients)
        self.brand = brand
        self.brand_pins = brand_pins or {}
        self.provider = provider
        self.invoke_fn = invoke_fn
        root = cache_dir or (okuro_home() / "prism-workflow" / self.artifact_id)
        self.cache = StageCache(root, order=NODE_ORDER)
        self.trace: list[NodeTrace] = []
        self._src: Optional[SourceText] = None

    def _source(self) -> SourceText:
        """The artifact body, fetched once per run — the same fetch understand uses."""
        if self._src is None:
            _, body = _understand.fetch_artifact_body(self.artifact_id)
            self._src = SourceText(body)
        return self._src

    # ── node wrappers (cache-aware + traced) ──────────────────────────────────
    def _node(self, node: str, inputs: Any, compute, summarize) -> Any:
        t0 = time.monotonic()
        hit = self.cache.get(node, inputs)
        if hit is not None:
            self.trace.append(NodeTrace(node=node, cached=True,
                                        ms=int((time.monotonic() - t0) * 1000),
                                        summary=summarize(hit)))
            return hit
        out = compute()
        self.cache.put(node, inputs, out)
        self.trace.append(NodeTrace(node=node, cached=False,
                                    ms=int((time.monotonic() - t0) * 1000),
                                    summary=summarize(out)))
        return out

    def _per_topic(self, node: str, inputs: dict[str, Any],
                   compute: Callable[[list[str]], dict[str, Any]],
                   summarize: Callable[[dict[str, Any]], dict[str, Any]]) -> dict[str, Any]:
        """``_node`` with one cache entry per topic (or per group of topics).

        ``inputs`` maps each id to ITS OWN cache inputs, in deck order. The ids
        the cache does not hold are computed together, in ONE ``compute(missing)``
        call — the node's ``*_all`` function over just those topics, so one
        source fetch and one fail-soft pass — returning ``{id: output}``. An id
        it leaves out failed and is not cached: the next call retries it. A
        refusal raised by ``compute`` caches nothing, exactly as before. One
        trace line per call; ``summary["computed"]`` names what was not a hit.
        """
        t0 = time.monotonic()
        out: dict[str, Any] = {}
        missing: list[str] = []
        for k, inp in inputs.items():
            hit = self.cache.get(node, inp)
            if hit is None:
                missing.append(k)
            else:
                out[k] = hit
        fresh = {k: v for k, v in (compute(missing) if missing else {}).items()
                 if k in inputs}
        for k, v in fresh.items():
            self.cache.put(node, inputs[k], v)
        out.update(fresh)
        ordered = {k: out[k] for k in inputs if k in out}
        self.trace.append(NodeTrace(node=node, cached=not missing,
                                    ms=int((time.monotonic() - t0) * 1000),
                                    summary={**summarize(ordered), "computed": missing}))
        return ordered

    def node_understand(self) -> Understanding:
        out = self._node(
            "understand", {"artifact_id": self.artifact_id},
            lambda: _understand.understand(
                self.artifact_id, provider=self.provider, invoke_fn=self.invoke_fn).to_dict(),
            lambda d: {"sections": len(d.get("sections") or []),
                       "words": d.get("word_count", 0),
                       "chunks": d.get("chunk_count", 0),
                       "kind": d.get("document_kind", "")},
        )
        return Understanding.from_dict(out)

    def node_recipient(self, understanding: Understanding) -> RecipientBrief:
        from okuro.prism.compiler.profile import READER_SOURCE

        # reader_source: a brief cached before engine B read its reader through
        # the people v2 seam was built from the v1 projection — it must miss,
        # not come back as if v2 had shaped it (critique B5).
        inputs = {"recipients": sorted(self.recipients), "brand_pins": self.brand_pins,
                  "brand": self.brand, "understanding": understanding.to_dict(),
                  "reader_source": READER_SOURCE}
        out = self._node(
            "recipient", inputs,
            lambda: _recipient.recipient_brief(
                self.recipients, understanding, brand_pins=self.brand_pins,
                provider=self.provider, invoke_fn=self.invoke_fn).to_dict(),
            lambda d: {"recipients": d.get("recipients") or [],
                       "cares_about": len(d.get("cares_about") or []),
                       "depth_ceiling": d.get("depth_ceiling")},
        )
        return RecipientBrief.from_dict(out)

    def node_topicmap(self, understanding: Understanding, brief: RecipientBrief) -> TopicMap:
        # Which sections ARE tables (P1.8), parsed from the body in code. Keyed
        # into the cache only when there are any, so a table-less source keeps
        # its cached topic map.
        tables = self._source().section_tables(understanding.sections)
        inputs: dict[str, Any] = {"understanding": understanding.to_dict(),
                                  "brief": brief.to_dict()}
        if tables:
            inputs["tables"] = {sid: [[len(t.rows), list(t.columns)] for t in ts]
                                for sid, ts in sorted(tables.items())}
        out = self._node(
            "topicmap", inputs,
            lambda: _topicmap.topic_map(
                understanding, brief, provider=self.provider,
                invoke_fn=self.invoke_fn, tables=tables).to_dict(),
            lambda d: {"topics": len(d.get("topics") or []),
                       "unresolved": sum(len(t.get("unresolved_refs") or [])
                                         for t in d.get("topics") or []),
                       "tables_repaired": d.get("tables_repaired") or []},
        )
        return TopicMap.from_dict(out)

    def node_gather(self, understanding: Understanding, brief: RecipientBrief,
                    tmap: TopicMap, topic_ids: Optional[list[str]] = None,
                    ) -> dict[str, TopicGathering]:
        """Gather every topic of the map, or only ``topic_ids`` — one entry per
        topic, keyed on the understanding, the reader and THAT topic."""
        wanted = None if topic_ids is None else set(topic_ids)
        topics = [t for t in tmap.topics if wanted is None or t.id in wanted]
        by_id = {t.id: t for t in topics}
        u, b = understanding.to_dict(), brief.to_dict()
        out = self._per_topic(
            "gather",
            {t.id: {"understanding": u, "brief": b, "topic": t.to_dict()} for t in topics},
            lambda ids: {tid: g.to_dict() for tid, g in _gather.gather_all(
                [by_id[i] for i in ids], understanding, brief,
                provider=self.provider, invoke_fn=self.invoke_fn).items()},
            lambda d: {"topics": len(d),
                       "facts": sum(len(g.get("facts") or []) for g in d.values()),
                       "empty_topics": sum(1 for g in d.values() if not g.get("facts"))},
        )
        return {tid: TopicGathering.from_dict(g) for tid, g in out.items()}

    def node_author(self, tmap: TopicMap, gatherings: dict[str, TopicGathering],
                    brief: RecipientBrief) -> list[AuthoredTopic]:
        """Author the topics ``gatherings`` holds, in deck order — one entry per
        topic, keyed on the topic, the reader and ITS gathering. A topic that
        cannot be authored is left out and retried on the next call."""
        topics = [t for t in tmap.topics if t.id in gatherings]
        by_id = {t.id: t for t in topics}
        b = brief.to_dict()
        out = self._per_topic(
            "author",
            {t.id: {"topic": t.to_dict(), "brief": b,
                    "gathering": gatherings[t.id].to_dict()} for t in topics},
            lambda ids: {a.topic_id: a.to_dict() for a in _author.author_each(
                [by_id[i] for i in ids], gatherings, brief, artifact_id=self.artifact_id,
                provider=self.provider, invoke_fn=self.invoke_fn)},
            lambda d: {"topics_authored": len(d),
                       "levels": sorted({lv for t in d.values() for lv in (t.get("levels") or {})}),
                       "l4_words": sum((t.get("l4") or {}).get("word_count", 0)
                                       for t in d.values())},
        )
        if not out:
            raise ValueError("author: no topic could be authored")
        return [AuthoredTopic.from_dict(t) for t in out.values()]

    def node_verify(self, understanding: Understanding, brief: RecipientBrief,
                    tmap: TopicMap, authored: list[AuthoredTopic]) -> list[AuthoredTopic]:
        """P1.3: every authored statement against the source, one bounded repair.

        Keyed per topic on its authored output AND the gate version, so
        re-authoring a topic or a changed gate re-verifies it; an unchanged
        topic is a cache hit."""
        by_id = {a.topic_id: a for a in authored}
        workflow_topic = {t.id: t.to_dict() for t in tmap.topics}
        u, b = understanding.to_dict(), brief.to_dict()
        out = self._per_topic(
            "verify",
            {a.topic_id: {"understanding": u, "brief": b,
                          "topic": workflow_topic.get(a.topic_id), "gate": _entail.GATE,
                          "authored": a.to_dict()} for a in authored},
            lambda ids: {t.topic_id: t.to_dict() for t in _entail.verify_all(
                tmap.topics, understanding, [by_id[i] for i in ids], brief,
                provider=self.provider, invoke_fn=self.invoke_fn)},
            lambda d: {v: sum(((t.get("entailment") or {}).get("counts") or {}).get(v, 0)
                              for t in d.values())
                       for v in ("statements", "supported", "unsupported",
                                 "unverified", "repaired")},
        )
        return [AuthoredTopic.from_dict(t) for t in out.values()]

    def node_reauthor(self, understanding: Understanding, brief: RecipientBrief,
                      tmap: TopicMap, gatherings: dict[str, TopicGathering],
                      verified: list[AuthoredTopic]) -> list[AuthoredTopic]:
        """P2.5: the bounded re-author loop over the depth ladder's breaches.

        One entry per group of topics that hold a common source table
        (``tables.table_groups``) — the only way one topic's ladder judgement
        depends on another's — so each group is judged and re-authored exactly
        as it is inside the whole deck. The breaches are judged BEFORE the cache
        lookup and are part of the key: the loop's feedback is an input, so a
        changed gate, loop or verified group re-runs the loop instead of
        returning a cached output built on other breaches. A clean group costs
        one preparation and no model call."""
        from okuro.prism.workflow.layout import derive_family

        family = derive_family(brief).family
        by_id = {v.topic_id: v for v in verified}
        workflow_topic = {t.id: t for t in tmap.topics}
        u, b = understanding.to_dict(), brief.to_dict()
        groups: dict[str, list[str]] = {}
        first: dict[str, dict[str, Any]] = {}
        inputs: dict[str, Any] = {}
        for ids in table_groups({v.topic_id: held_tables(v) for v in verified}):
            key = "+".join(ids)
            group = [by_id[i] for i in ids]
            g = {i: gatherings[i] for i in ids if i in gatherings}
            groups[key] = ids
            first[key] = _reauthor.judge_ladder(group, brief, g, family)
            inputs[key] = {"understanding": u, "brief": b,
                           "topics": [workflow_topic[i].to_dict() for i in ids
                                      if i in workflow_topic],
                           "gatherings": {i: x.to_dict() for i, x in sorted(g.items())},
                           "verified": [t.to_dict() for t in group],
                           "gate": _entail.GATE, "loop": _reauthor.LOOP,
                           "rounds": _reauthor.REAUTHOR_ROUNDS, "family": family,
                           "breaches": first[key]}

        def compute(keys: list[str]) -> dict[str, Any]:
            return {key: [t.to_dict() for t in _reauthor.reauthor_all(
                [workflow_topic[i] for i in groups[key] if i in workflow_topic],
                understanding, [by_id[i] for i in groups[key]],
                {i: gatherings[i] for i in groups[key] if i in gatherings}, brief,
                family=family, first=first[key], provider=self.provider,
                invoke_fn=self.invoke_fn)]
                for key in keys}

        out = self._per_topic("reauthor", inputs, compute,
                              lambda d: _reauthor_summary([t for ts in d.values() for t in ts]))
        final = {t["topic_id"]: t for ts in out.values() for t in ts}
        return [AuthoredTopic.from_dict(final[v.topic_id]) for v in verified
                if v.topic_id in final]

    def node_headline(self, brief: RecipientBrief,
                      final: list[AuthoredTopic]) -> list[AuthoredTopic]:
        """P3.1: the assertion each slide leads with, written from its OWN blocks.

        Keyed per topic on its FINAL authored text and the gate version —
        nothing else moves a headline — so it runs once per topic and re-runs
        when the text it compresses changes. It is last in the chain for that
        reason: verify and reauthor both rewrite blocks, and a headline written
        before them would describe a slide that no longer exists."""
        by_id = {t.topic_id: t for t in final}
        b = brief.to_dict()
        out = self._per_topic(
            "headline",
            {t.topic_id: {"brief": b, "gate": _headline.GATE, "final": t.to_dict()}
             for t in final},
            lambda ids: {t.topic_id: t.to_dict() for t in _headline.headline_all(
                [by_id[i] for i in ids], brief, provider=self.provider,
                invoke_fn=self.invoke_fn)},
            lambda d: {
                "written": sum(len(((t.get("headline") or {}).get("written")) or {})
                               for t in d.values()),
                "dropped": sum(len(((t.get("headline") or {}).get("dropped")) or {})
                               for t in d.values()),
                "levels": sum(len(t.get("levels") or {}) for t in d.values()),
            },
        )
        return [AuthoredTopic.from_dict(t) for t in out.values()]

    def authored(self, understanding: Understanding, brief: RecipientBrief,
                 tmap: TopicMap, gatherings: dict[str, TopicGathering]) -> list[AuthoredTopic]:
        """What the agent chooses components on: authored, verified against the
        source, re-authored where the depth ladder breaks, then headlined — in
        that order."""
        verified = self.node_verify(understanding, brief, tmap,
                                    self.node_author(tmap, gatherings, brief))
        final = self.node_reauthor(understanding, brief, tmap, gatherings, verified)
        return self.node_headline(brief, final)

    def author_scope(self, understanding: Understanding, tmap: TopicMap,
                     topic_id: str) -> list[str]:
        """The topics ``authored`` has to work to return ``topic_id`` exactly as
        the whole deck would: that topic, plus every topic that reads a source
        table it reads (``tables.table_groups`` — the re-author loop judges such
        topics together). Known in code before any model call
        (``gather.table_keys``), so it is the topic alone for a source without
        tables and for a topic that shares none."""
        if not self._source().tables:
            return [topic_id]
        src = self._source()
        held = {t.id: _gather.table_keys(t, understanding, src) for t in tmap.topics}
        return next((ids for ids in table_groups(held) if topic_id in ids), [topic_id])

    # ── phases ────────────────────────────────────────────────────────────────
    def run_phase_b(self, *, from_node: Optional[str] = None) -> dict[str, Any]:
        """Understand -> recipient -> topic-map. Returns the three IRs plus the trace.

        ``from_node`` re-runs that node and everything after it even on identical
        inputs (to re-roll a non-deterministic model call). Raises
        ``NeedsDisambiguation`` from the recipient node — a caller must resolve it
        with ``brand_pins``, because guessing a reader's brand is never correct.
        """
        if from_node:
            self.cache.invalidate_from(from_node)
        understanding = self.node_understand()
        brief = self.node_recipient(understanding)
        tmap = self.node_topicmap(understanding, brief)
        return {
            "artifact_id": self.artifact_id,
            "understanding": understanding.to_dict(),
            "recipient": brief.to_dict(),
            "topic_map": tmap.to_dict(),
            "trace": [t.to_dict() for t in self.trace],
        }

    def run_phase_c(self, *, from_node: Optional[str] = None) -> dict[str, Any]:
        """Phase B, then gather -> author. Returns every IR plus the trace.

        Phase C's output (``authored``) is Phase D's input: each topic carries four
        levels of authored CONTENT with shapes and real item data, and NO component
        choice — selecting components by reasoning over ``prism_library`` is Phase D.
        """
        if from_node:
            self.cache.invalidate_from(from_node)
        understanding = self.node_understand()
        brief = self.node_recipient(understanding)
        tmap = self.node_topicmap(understanding, brief)
        gatherings = self.node_gather(understanding, brief, tmap)
        authored = self.node_author(tmap, gatherings, brief)
        if len(authored) != len(tmap.topics):
            logger.warning("workflow: %d/%d topics survived authoring",
                           len(authored), len(tmap.topics))
        return {
            "artifact_id": self.artifact_id,
            "understanding": understanding.to_dict(),
            "recipient": brief.to_dict(),
            "topic_map": tmap.to_dict(),
            "gatherings": {k: v.to_dict() for k, v in gatherings.items()},
            "authored": [t.to_dict() for t in authored],
            "trace": [t.to_dict() for t in self.trace],
        }

    def write_trace(self, path: Optional[str | Path] = None) -> Path:
        """Persist the run trace next to the cache. Inspectability, on disk."""
        p = Path(path) if path else (self.cache.root / "trace.json")
        p.write_text(json.dumps([t.to_dict() for t in self.trace],
                                ensure_ascii=False, indent=2))
        return p


def _reauthor_summary(d: list[dict[str, Any]]) -> dict[str, Any]:
    """The loop's trace line: rounds, and breaches / dropped levels before and after."""
    rec = [t.get("ladder") or {} for t in d]
    return {"rounds": max((r.get("rounds", 0) for r in rec), default=0),
            "topics_reauthored": sum(1 for r in rec if r.get("reauthored")),
            "breaches_before": sum(len(r.get("before") or []) for r in rec),
            "breaches_after": sum(len(r.get("after") or []) for r in rec),
            "dropped_before": sum(len(r.get("dropped_before") or []) for r in rec),
            "dropped_after": sum(len(r.get("dropped_after") or []) for r in rec),
            "per_topic": {t.get("topic_id", "?"): [len(r.get("before") or []),
                                                   len(r.get("after") or []),
                                                   r.get("rounds", 0)]
                          for t, r in zip(d, rec)}}


def run_phase_b(
    artifact_id: str,
    recipients: list[str],
    *,
    brand: str = "",
    brand_pins: Optional[dict[str, str]] = None,
    cache_dir: Optional[str | Path] = None,
    provider: Optional[str] = None,
    invoke_fn=None,
    from_node: Optional[str] = None,
) -> dict[str, Any]:
    """Module-level convenience entry, mirroring ``compiler.pipeline.compile_deck``."""
    wf = PrismWorkflow(artifact_id, recipients, brand=brand, brand_pins=brand_pins,
                       cache_dir=cache_dir, provider=provider, invoke_fn=invoke_fn)
    return wf.run_phase_b(from_node=from_node)


def run_phase_c(
    artifact_id: str,
    recipients: list[str],
    *,
    brand: str = "",
    brand_pins: Optional[dict[str, str]] = None,
    cache_dir: Optional[str | Path] = None,
    provider: Optional[str] = None,
    invoke_fn=None,
    from_node: Optional[str] = None,
) -> dict[str, Any]:
    """Phase B + gather + author, in one call."""
    wf = PrismWorkflow(artifact_id, recipients, brand=brand, brand_pins=brand_pins,
                       cache_dir=cache_dir, provider=provider, invoke_fn=invoke_fn)
    return wf.run_phase_c(from_node=from_node)
