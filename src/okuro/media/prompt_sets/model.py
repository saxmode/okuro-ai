# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The ONE stored model of Prompt Sets (plan 98062cf7 §2; owner
#          decisions 119d44b4 Q4/Q5, ef96f7e6, 3abefaa2, 292962c9). A Prompt
#          holds the user's words with sets in them; each set points to a list
#          and has a rule, item weights, and the Prompt holds the "never X with
#          Y" exclusions between sets and one pick seed. The chips of the Make
#          box and the nodes of a canvas are two views of this one shape; the
#          canvas positions live in `layout`, which no rule ever reads.
# index:
#   RULES            every · random · together · fixed
#   class Segment    {"text": …} | {"set": <set id>} — the words, in order
#   class SetSpec    one set: id, name, list, rule, n, fixed, weights
#   class Exclusion  "never <item> of <set> with <with_item> of <with_set>"
#   class Prompt     the stored Prompt (validated as a whole); model chips: its
#                    `engines` — the models a run makes rows x models on
#   class PromptList a list as expand() reads it: id, name, items
#   class PromptWithDrafts  a Prompt + the draft lists its sets read, as the
#                    Make box stores it (Prompt persistence; never in the library)
#   def set_order    the sets in the order the rules read them
# AGENT_HEADER_END -->
"""The stored Prompt — words with sets, rules, weights, exclusions, pick seed.

Rules (the study's five, owner decision 292962c9):

========== ======================================================== =========
rule       meaning                                                  rows
========== ======================================================== =========
every      every item of the list                                   × N
random     ``n`` = 1: one random item ("one random");               × min(n, N)
           ``n`` > 1: n different items, each its own prompt
together   n different random items, all in ONE prompt              × 1
fixed      the one item named in ``fixed``                          × 1
========== ======================================================== =========

Nothing here names a Module, a model or a list: a Prompt carries the Module as
an opaque id that the store checks against the ``modules`` table.

A set keeps ``fixed`` and ``weights`` whatever its rule, so switching the rule
back and forth keeps the user's choice; only the rules that use them read them
(weights change random picks only, ``fixed`` is read by the fixed rule only).

The order of ``sets`` carries no meaning. The rules read the sets in the order
they first appear in the words (``set_order``) — the study's ``slotIds()``.
"""

from __future__ import annotations

import math
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from okuro.media.prompt_sets.rng import SEED_MAX

RULES = ("every", "random", "together", "fixed")

Rule = Literal["every", "random", "together", "fixed"]


class Segment(BaseModel):
    """One piece of the words: plain text, or the place of a set."""

    model_config = ConfigDict(extra="forbid")

    text: Optional[str] = None
    set: Optional[str] = None

    @model_validator(mode="after")
    def _exactly_one(self) -> "Segment":
        if (self.text is None) == (self.set is None):
            raise ValueError('a segment is either {"text": …} or {"set": <set id>}')
        return self


class SetSpec(BaseModel):
    """One set: which list it draws from and how (its rule)."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    list: str = Field(min_length=1)
    rule: Rule
    n: int = Field(default=1, ge=1, strict=True)
    fixed: Optional[str] = None
    weights: dict[str, float] = Field(default_factory=dict)

    @field_validator("weights")
    @classmethod
    def _positive_weights(cls, v: dict[str, float]) -> dict[str, float]:
        for item, w in v.items():
            if not math.isfinite(w) or w <= 0:
                raise ValueError(f"the weight of “{item}” must be a number above 0")
        return v

    @model_validator(mode="after")
    def _fixed_names_an_item(self) -> "SetSpec":
        if self.rule == "fixed" and not self.fixed:
            raise ValueError(f"set “{self.name}” is fixed but names no item")
        return self


class Exclusion(BaseModel):
    """Never ``item`` (of ``set``) in the same prompt as ``with_item`` (of ``with_set``)."""

    model_config = ConfigDict(extra="forbid")

    set: str = Field(min_length=1)
    item: str
    with_set: str = Field(min_length=1)
    with_item: str

    @model_validator(mode="after")
    def _between_two_sets(self) -> "Exclusion":
        if self.set == self.with_set:
            raise ValueError("an exclusion is between two different sets")
        return self


class Prompt(BaseModel):
    """The stored Prompt. ``layout`` is view state only (canvas positions)."""

    model_config = ConfigDict(extra="forbid")

    name: str = ""
    module: Optional[str] = None
    quality: Optional[str] = None
    pick_seed: int = Field(ge=0, le=SEED_MAX, strict=True)
    segments: list[Segment] = Field(min_length=1)
    sets: list[SetSpec] = Field(default_factory=list)
    exclusions: list[Exclusion] = Field(default_factory=list)
    layout: dict = Field(default_factory=dict)
    #: model chips (owner decision 672cee4e): the models the Prompt runs on,
    #: in the owner's order — a run makes rows x models. None (or empty) =
    #: okuro's one pin
    engines: Optional[list[str]] = None
    #: prompt research (owner 2026-11-03): before a run writes its prompts,
    #: look up what its phrases mean (media/prompt_sets/research). ON unless
    #: the owner turns it off for this Prompt (owner 2026-11-04: "before the
    #: prompt is written, there should be a web search" — measured: off by
    #: default, red had 0 researched phrases over 12 list runs)
    research: bool = True

    @field_validator("engines")
    @classmethod
    def _each_model_once(cls, v: Optional[list[str]]) -> Optional[list[str]]:
        if not v:
            return None
        named = [str(e).strip() for e in v]
        if not all(named):
            raise ValueError("a model is named by its id")
        twice = sorted({e for e in named if named.count(e) > 1})
        if twice:
            raise ValueError(f"a model is named twice: {twice}")
        return named

    @model_validator(mode="after")
    def _consistent(self) -> "Prompt":
        ids = [s.id for s in self.sets]
        dup = sorted({i for i in ids if ids.count(i) > 1})
        if dup:
            raise ValueError(f"two sets share the id {dup}")
        known = set(ids)
        used = {seg.set for seg in self.segments if seg.set is not None}
        unknown = sorted(used - known)
        if unknown:
            raise ValueError(f"the words name sets that do not exist: {unknown}")
        unplaced = sorted(known - used)
        if unplaced:
            raise ValueError(f"sets that have no place in the words: {unplaced}")
        for ex in self.exclusions:
            missing = sorted({ex.set, ex.with_set} - known)
            if missing:
                raise ValueError(f"an exclusion names sets that do not exist: {missing}")
        if self.quality is not None and self.module is None:
            raise ValueError("a quality needs a Module")
        if self.engines and self.module is None:
            raise ValueError("models need a Module")
        return self


class PromptList(BaseModel):
    """A list as the rules read it (the list library owns the rest of its row)."""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=1)
    name: str = ""
    items: list[str] = Field(default_factory=list)


class PromptWithDrafts(Prompt):
    """A Prompt as the Make box keeps it (Prompt persistence): the Prompt and
    the DRAFT lists its sets read — lists made from marked words that are not
    in the library. They are stored WITH the Prompt, never in the library:
    only "Keep in your lists" writes a list there (P4's merged design: draft
    lists, "Keep in your lists"). expand and propose never take this model;
    they read a Prompt and the lists their body carries."""

    drafts: list[PromptList] = Field(default_factory=list)

    @field_validator("drafts")
    @classmethod
    def _each_draft_once(cls, v: list[PromptList]) -> list[PromptList]:
        ids = [d.id for d in v]
        twice = sorted({i for i in ids if ids.count(i) > 1})
        if twice:
            raise ValueError(f"two draft lists share the id {twice}")
        return v


def set_order(prompt: Prompt) -> list[SetSpec]:
    """The sets in the order they first appear in the words."""
    by_id = {s.id: s for s in prompt.sets}
    seen: dict[str, SetSpec] = {}
    for seg in prompt.segments:
        if seg.set is not None and seg.set not in seen:
            seen[seg.set] = by_id[seg.set]
    return list(seen.values())
