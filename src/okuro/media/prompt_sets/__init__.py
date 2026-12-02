# SPDX-License-Identifier: Apache-2.0
"""Prompt Sets — one prompt with sets in it writes many prompts (okuro-produce P1).

model  — the ONE stored Prompt: words with sets; per set a list, a rule
         (every · random · together · fixed), item weights; exclusions; one
         pick seed; Module + quality; layout (view state only)
expand — Prompt → the exact rows that will run (count == len(rows))
rng    — the study's mulberry32, so a pick seed reproduces forever
store  — Prompt CRUD on okuro.db (table prompt_sets, migration 216)
"""

from okuro.media.prompt_sets.expand import MAX_ROWS, Expansion, TooManyPrompts, expand
from okuro.media.prompt_sets.model import (Exclusion, Prompt, PromptList, PromptWithDrafts,
                                           Segment, SetSpec)

__all__ = ["MAX_ROWS", "Exclusion", "Expansion", "Prompt", "PromptList", "PromptWithDrafts",
           "Segment", "SetSpec", "TooManyPrompts", "expand"]
