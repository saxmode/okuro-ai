# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro·prism top-down WORKFLOW IR — the typed values the recipient-driven
#   deck loop passes between nodes: Understanding (holistic comprehension of the
#   whole artifact), RecipientBrief (who reads it + what they need), TopicMap
#   (recipient-relevant topics, NOT a claim partition). Deliberately carries NO
#   caps: every collection is as large as the source x recipient warrant.
# index: Section | Understanding | RecipientBrief | WorkflowTopic | TopicMap
# AGENT_HEADER_END -->
"""Workflow IR for the top-down, recipient-driven deck loop.

Contrast with ``compiler.ir``, which is bottom-up: it models atomized *claims*
and a strict claim->topic partition. This IR models what a designer actually
holds in their head — what the document IS, who it is for, and which topics
serve that reader. Two consequences follow, and both are load-bearing:

* **No partition.** A fact may serve several topics. ``WorkflowTopic.section_refs``
  therefore MAY overlap between topics, and nothing repairs that "conflict" —
  the overlap is correct, not a defect to be normalized away.
* **No caps.** No field here has a maximum length, and no schema that produces
  one sets ``maxItems``. Output size is a function of input x audience. A
  46k-word reference is free to yield many sections and many topics; a memo,
  few. Capping topics at 7 is what crushed a book into a pamphlet.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Section:
    """One coherent stretch of the source document, as understood (not extracted).

    ``id`` is assigned in code (``s1``..``sN``) across ALL chunks, never by the
    model — per-chunk numbering restarts at 1 and silently cross-wires refs.
    """

    id: str
    heading: str
    gist: str
    covers: list[str] = field(default_factory=list)
    #: The section's opening words, VERBATIM from the source — how
    #: ``workflow.source`` finds the section in the body so gather reads the
    #: text, not the gist. "" on understandings cached before it existed; the
    #: locator then falls back to the source's own heading.
    anchor: str = ""

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Section":
        return cls(id=d.get("id", ""), heading=d.get("heading", ""),
                   gist=d.get("gist", ""), covers=list(d.get("covers") or []),
                   anchor=d.get("anchor", "") or "")


@dataclass
class Understanding:
    """Holistic comprehension of the WHOLE artifact, before any recipient exists.

    This is step 1 of the loop and it is deliberately recipient-agnostic: what the
    document is, what it argues, how it is built. Slanting it toward a reader here
    would leak the recipient into every downstream node and make the same source
    un-reusable for a second audience.
    """

    source_artifact_id: str = ""
    source_title: str = ""
    document_kind: str = ""          # "reference manual" | "strategy memo" | …
    what_it_is: str = ""             # holistic, 1-2 sentences
    thesis: str = ""                 # the central argument of the whole document
    domain: str = ""
    sections: list[Section] = field(default_factory=list)
    through_lines: list[str] = field(default_factory=list)   # ideas recurring across sections
    key_entities: list[str] = field(default_factory=list)
    open_questions: list[str] = field(default_factory=list)
    word_count: int = 0
    chunk_count: int = 0

    def section_ids(self) -> list[str]:
        return [s.id for s in self.sections]

    def to_dict(self) -> dict[str, Any]:
        d = dataclasses.asdict(self)
        d["sections"] = [s.to_dict() for s in self.sections]
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Understanding":
        d = dict(d)
        d["sections"] = [Section.from_dict(s) for s in d.get("sections") or []]
        known = {f.name for f in dataclasses.fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in known})


@dataclass
class RecipientBrief:
    """Who the deck is for, and what that implies for what gets said.

    ``audience`` is the verbatim ``AudienceProfile`` dict from the existing
    ``compiler.profile`` stage — reused rather than re-derived, so the people
    graph, the cognitive-lens PII firewall, and person x brand disambiguation
    keep working exactly once (DP10). The LLM-authored fields sit alongside it.
    """

    recipients: list[str] = field(default_factory=list)
    audience: dict[str, Any] = field(default_factory=dict)   # AudienceProfile.to_dict()
    cares_about: list[str] = field(default_factory=list)
    decisions_faced: list[str] = field(default_factory=list)
    lead_with: str = ""
    suppress: list[str] = field(default_factory=list)
    delivery: str = ""               # how this reader wants information delivered
    jargon_tolerance: str = "medium"
    depth_ceiling: int = 3
    # The ceiling in the L-rung vocabulary the author/writer prompts speak.
    # Carried explicitly rather than re-derived per node, so the two depth
    # namespaces stay converted in exactly one place (prism.rungs).
    depth_ceiling_rung: str = "L3"
    # May the deck NAME its readers? Default False: a recipient's identity is
    # firewalled everywhere else, so naming them is an opt-in, never a
    # default. People ships the field and the pass-through; prism owns the
    # setter and the no-attribution lint.
    mention_audience_members: bool = False

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "RecipientBrief":
        known = {f.name for f in dataclasses.fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in known})

    def project_for_prompt(self, *, exclude: "Iterable[str]" = ()) -> dict[str, Any]:
        """Every reader-shape field, or a loud failure. Never a hand-picked subset.

        Each node used to build its own ad-hoc reader dict: author took 5 of
        9 fields, gather took 1, assemble took 0. So depth_ceiling was
        computed and dropped at the node that writes all four depth levels,
        decisions_faced never reached a prompt at all, and
        prefer_modules/avoid_modules — the entire output of the 14-axis
        module-affinity matrix — never reached the component chooser.
        Producers wrote, no consumer read: nine instances of one class.

        This projection is exhaustive by construction. A field added to the
        dataclass enters every prompt automatically; a field a node does not
        want must be NAMED in ``exclude``, and naming a field that does not
        exist raises. There is no silent drop left.

        ``recipients`` and ``audience`` are structural rather than
        reader-shape — ``recipients`` carries names (identity, firewalled
        everywhere else) and ``audience`` is the nested AudienceProfile —
        so they are withheld by default. The audience POLICY it contains is
        flattened up, because that is the part a prompt has to see.
        """
        known = {f.name for f in dataclasses.fields(self)}
        excluded = set(exclude)
        unknown = excluded - known
        if unknown:
            raise ValueError(
                f"RecipientBrief.project_for_prompt: unknown field(s) in exclude: "
                f"{', '.join(sorted(unknown))}. Known: {', '.join(sorted(known))}."
            )

        out: dict[str, Any] = {}
        for f in dataclasses.fields(self):
            if f.name in _STRUCTURAL_FIELDS or f.name in excluded:
                continue
            out[f.name] = getattr(self, f.name)

        policy = self.audience if isinstance(self.audience, dict) else {}
        for key in ("prefer_modules", "avoid_modules", "usage_conflicts"):
            if key in excluded:
                continue
            value = policy.get(key)
            if value:
                out[key] = value
        return out


# Withheld from prompts by default: `recipients` is identity, `audience` is a
# nested structure whose load-bearing keys are flattened up instead.
_STRUCTURAL_FIELDS = frozenset({"recipients", "audience"})

#: How a CONTENT node must read the brief's form fields. ``delivery``,
#: ``prefer_modules`` and ``avoid_modules`` say how material is PRESENTED — the
#: component, chosen at the component step — never whether it is in the deck.
#: Measured 2026-09-22: a reader whose brief said "no tables" got a topic map in
#: which the source's 6x12 ranked table was referenced by no topic at all, so its
#: data reached no slide. One rule, stated once, read by every content node.
READER_FORM_RULE = (
    "The reader's delivery preferences and prefer/avoid lists (for example \"no "
    "tables\") govern FORM — wording, density, and which component later renders a "
    "block. They are never a reason to leave material out: data the reader needs "
    "stays in, and its form is decided at the component step.")


def reader_avoid(brief: "Any") -> tuple[str, ...]:
    """The reader's ``avoid_modules``, in engine-A module names.

    ONE reader of the field, for the three places that must agree on it: the
    table guarantee's form choice, the quotas, and the dry run's repair. Each
    used to dig into ``brief.audience`` itself (or, in two of the three, not at
    all), which is how the list ended up enforced nowhere.
    ``solver.manifest.avoided_components`` turns it into kit component ids.

    getattr/dict-get throughout: a caller may hand in a brief double, and
    reading a PREFERENCE must never be why a save that would work explodes.
    """
    pol = getattr(brief, "audience", None)
    if not isinstance(pol, dict):
        return ()
    return tuple(str(m).strip() for m in (pol.get("avoid_modules") or [])
                 if str(m).strip())


@dataclass
class WorkflowTopic:
    """One topic of the deck, chosen FOR a recipient — not a cluster of claims.

    ``section_refs`` points into ``Understanding.sections``. It may overlap with
    another topic's refs: one fact legitimately serves more than one topic, and
    forcing a partition is what made topics arbitrary.
    """

    id: str = ""
    title: str = ""
    question_it_answers: str = ""
    why_this_recipient: str = ""
    section_refs: list[str] = field(default_factory=list)
    priority: float = 0.5            # 0..1, ordering weight for this reader
    order: int = 0
    unresolved_refs: list[str] = field(default_factory=list)  # refs no section matched

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "WorkflowTopic":
        known = {f.name for f in dataclasses.fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in known})


@dataclass
class TopicMap:
    """The ordered set of recipient-relevant topics plus the arc joining them."""

    arc: str = ""
    topics: list[WorkflowTopic] = field(default_factory=list)
    #: Sections holding a source table that the model referenced from no topic
    #: even when asked again, so code gave each a topic of its own. A table's
    #: data always reaches the deck; this records where the reasoning missed it.
    tables_repaired: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"arc": self.arc, "topics": [t.to_dict() for t in self.topics],
                "tables_repaired": list(self.tables_repaired)}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "TopicMap":
        return cls(arc=d.get("arc", ""),
                   topics=[WorkflowTopic.from_dict(t) for t in d.get("topics") or []],
                   tables_repaired=list(d.get("tables_repaired") or []))


@dataclass
class GatheredFact:
    """One piece of the artifact's material, pulled because a topic needs it.

    A fact is NOT a claim in the compiler's sense: it is not the atomic unit the
    whole deck is built from, it is material gathered in service of a topic that
    already exists. The same fact may be gathered for several topics — ``for_topics``
    records that rather than forcing an owner.

    ``shape`` is one of the 11 kit shapes, and ``items_content`` holds the REAL
    per-item ``(label, detail, meta)`` triples the kit components bind to. Both
    exist so Phase D can reason about which component carries this well; neither
    picks a component here.

    **A table is one fact.** When ``columns`` is set, ``items_content`` holds the
    source table's rows at FULL width — one cell per column, verbatim — instead of
    triples. A 6x12 ranked table travels as one fact with 12 columns, never as six
    one-row facts or as rows cut to three cells.
    """

    id: str = ""
    text: str = ""
    shape: str = "narrative"
    items_content: list[list[str]] = field(default_factory=list)  # (label, detail, meta) | table rows
    #: The table's column headers, verbatim. "" / [] = the rows are triples.
    columns: list[str] = field(default_factory=list)
    source_refs: list[str] = field(default_factory=list)          # Understanding section ids
    #: A LITERAL slice of the artifact body, or "" — never a paraphrase. Gather
    #: resolves the model's quote against the source (``workflow.source``); a
    #: quote that is not in the source does not get to sit in this slot, because
    #: the deck shows it to the reader as a "verbatim quote".
    evidence: str = ""
    #: The model's own quote, kept only when it differs from ``evidence`` (a
    #: markup/whitespace variant, or not in the source at all). Diagnosis only.
    evidence_raw: str = ""
    salience: float = 0.5
    for_topics: list[str] = field(default_factory=list)
    #: The model returned no shape, or one outside the 11-value enum, and
    #: "narrative" was substituted. Carried in the IR rather than logged because
    #: gather runs behind a cache — a log line is gone by the time the deck is
    #: assembled, and `narrative` is the shape whose fit-set is 8/10 pure text.
    shape_defaulted: bool = False
    #: The offending value when ``shape_defaulted`` — "" for a missing shape.
    shape_raw: str = ""

    @property
    def items(self) -> int:
        return max(1, len(self.items_content))

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "GatheredFact":
        known = {f.name for f in dataclasses.fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in known})


@dataclass
class TopicGathering:
    """Everything the artifact offers for ONE topic, before any level is authored."""

    topic_id: str = ""
    facts: list[GatheredFact] = field(default_factory=list)
    coverage_note: str = ""
    #: Share of this topic's facts whose ``evidence`` span traces VERBATIM to the
    #: source body. Measured at gather and carried here because the same span is
    #: attached to the deck as a per-cell "verbatim quote" provenance affordance
    #: — a paraphrase in that slot contradicts a user-visible claim, so the rate
    #: has to reach the deck rather than a logger. Measured 3/32 on the first
    #: real run: the model returns faithful REWRITES, not quotes.
    grounding_rate: float = 1.0
    #: What the model was given to read: the verbatim text of the topic's
    #: sections, or the full body — and why, when it was the full body.
    source_view: str = ""
    #: Facts gather REFUSED TO EMIT because no verbatim span of the source could
    #: be resolved for them — ``{id, text, quote, source_refs}`` each. They are
    #: not in ``facts`` and never reach a deck. Counted here rather than logged
    #: because the alternative — keeping them — surfaced two nodes later as an
    #: l4-coverage refusal at assemble, with the source body out of scope and no
    #: prism_deck_* tool able to re-run this stage.
    dropped: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"topic_id": self.topic_id, "coverage_note": self.coverage_note,
                "grounding_rate": self.grounding_rate, "source_view": self.source_view,
                "dropped": list(self.dropped),
                "facts": [f.to_dict() for f in self.facts]}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "TopicGathering":
        return cls(topic_id=d.get("topic_id", ""),
                   coverage_note=d.get("coverage_note", ""),
                   grounding_rate=float(d.get("grounding_rate", 1.0)),
                   source_view=d.get("source_view", "") or "",
                   dropped=list(d.get("dropped") or []),
                   facts=[GatheredFact.from_dict(f) for f in d.get("facts") or []])


@dataclass
class AuthoredBlock:
    """One authored unit of content on one level. Carries NO component.

    Component selection is Phase D's job, by reasoning over ``prism_library``.
    A block states WHAT is being said and what SHAPE the content has; which of the
    37 kit components renders it is decided later, with the library's guides in
    hand. Baking a component in here would resurrect the frozen fit-table.
    """

    id: str = ""
    job: str = ""                 # what this block does ON THIS LEVEL
    text: str = ""
    shape: str = "narrative"
    items_content: list[list[str]] = field(default_factory=list)
    #: Set when the block shows a table: its column headers, and ``items_content``
    #: rows one cell per column (see ``GatheredFact.columns``).
    columns: list[str] = field(default_factory=list)
    emphasis: str = "supporting"  # focal | primary | supporting | aside
    tier: int = 1                 # 0 = most important
    fact_ids: list[str] = field(default_factory=list)
    source_refs: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "AuthoredBlock":
        known = {f.name for f in dataclasses.fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in known})


@dataclass
class AuthoredLevel:
    """One depth level of one topic, authored BY JOB.

    The level exists because its JOB exists, not because enough claims survived to
    fill it. That inversion is the whole point of Phase C: the old ladder built
    depth from claim DENSITY and dropped a level when the material was thin
    (``authoring/ladder.py`` ``select_kept_levels``), which made shallow topics
    silently lose their deep levels.
    """

    level: str = ""               # L1 | L2 | L3
    job: str = ""                 # the job this level performs for the reader
    blocks: list[AuthoredBlock] = field(default_factory=list)
    #: P3.1 — the slide's own claim, in the title band. Written by the headline
    #: node from THIS level's blocks and entailed by them; empty until that node
    #: ran, or when it could not write one the blocks support.
    headline: str = ""
    #: The one supporting line under it (the gold anatomy is headline + lede).
    subhead: str = ""

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"level": self.level, "job": self.job,
                             "blocks": [b.to_dict() for b in self.blocks]}
        # Only when set. The verify and reauthor nodes key their caches on this
        # dict, and an always-present empty field would re-run both LLM stages
        # for every deck already in the cache.
        if self.headline:
            d["headline"] = self.headline
        if self.subhead:
            d["subhead"] = self.subhead
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "AuthoredLevel":
        return cls(level=d.get("level", ""), job=d.get("job", ""),
                   headline=(d.get("headline") or "").strip(),
                   subhead=(d.get("subhead") or "").strip(),
                   blocks=[AuthoredBlock.from_dict(b) for b in d.get("blocks") or []])


@dataclass
class L4Section:
    heading: str = ""
    body: str = ""

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclass
class L4Doc:
    """L4 — full prose, as a navigable book-entry rather than a slide.

    ``artifact_id`` is what the viewer's "open the full original" overlay opens.
    That overlay is reachable from EVERY level, not only from L4, so the reader
    can always drop from any depth straight to the unabridged source.
    """

    topic_id: str = ""
    title: str = ""
    sections: list[L4Section] = field(default_factory=list)
    artifact_id: str = ""         # the full original, openable as an overlay
    word_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {"topic_id": self.topic_id, "title": self.title,
                "artifact_id": self.artifact_id, "word_count": self.word_count,
                "sections": [s.to_dict() for s in self.sections]}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "L4Doc":
        return cls(topic_id=d.get("topic_id", ""), title=d.get("title", ""),
                   artifact_id=d.get("artifact_id", ""),
                   word_count=int(d.get("word_count", 0) or 0),
                   sections=[L4Section(heading=s.get("heading", ""), body=s.get("body", ""))
                             for s in d.get("sections") or []])


@dataclass
class AuthoredTopic:
    """One topic authored across all four depth levels. Phase D's input."""

    topic_id: str = ""
    title: str = ""
    levels: dict[str, AuthoredLevel] = field(default_factory=dict)   # "L1"|"L2"|"L3"
    l4: L4Doc = field(default_factory=L4Doc)
    facts: list[GatheredFact] = field(default_factory=list)
    #: The verify node's per-statement verdicts against the source (P1.3):
    #: ``{gate, passed, counts, checks: [{path, level, verdict, added, sha, …}]}``.
    #: Empty until verified — and an empty record is UNVERIFIED, never a pass.
    entailment: dict[str, Any] = field(default_factory=dict)
    #: The re-author loop's record (P2.5, workflow/reauthor.py): ``{loop, rounds,
    #: before, after, dropped_before, dropped_after, history, kept}``. Empty until
    #: the loop ran.
    ladder: dict[str, Any] = field(default_factory=dict)
    #: The headline node's record (P3.1, workflow/headline.py): ``{gate, written,
    #: dropped, repaired}`` — which levels got a headline, which lost one and on
    #: what offence. Empty until that node ran.
    headline: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = {"topic_id": self.topic_id, "title": self.title,
             "levels": {k: v.to_dict() for k, v in self.levels.items()},
             "l4": self.l4.to_dict(),
             "facts": [f.to_dict() for f in self.facts],
             "entailment": self.entailment}
        # Only when set: the verify node keys its cache on this dict, and a new
        # empty key would re-verify every cached deck for nothing.
        if self.ladder:
            d["ladder"] = self.ladder
        if self.headline:
            d["headline"] = self.headline
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "AuthoredTopic":
        return cls(
            topic_id=d.get("topic_id", ""), title=d.get("title", ""),
            levels={k: AuthoredLevel.from_dict(v) for k, v in (d.get("levels") or {}).items()},
            l4=L4Doc.from_dict(d.get("l4") or {}),
            facts=[GatheredFact.from_dict(f) for f in d.get("facts") or []],
            entailment=dict(d.get("entailment") or {}),
            ladder=dict(d.get("ladder") or {}),
            headline=dict(d.get("headline") or {}),
        )


__all__ = [
    "READER_FORM_RULE",
    "reader_avoid",
    "Section", "Understanding", "RecipientBrief", "WorkflowTopic", "TopicMap",
    "GatheredFact", "TopicGathering", "AuthoredBlock", "AuthoredLevel",
    "L4Section", "L4Doc", "AuthoredTopic",
]
