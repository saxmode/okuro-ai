# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The keyword screen for private context (salary, medical, …): a pure
#   word list and its pattern, shared by the owner's person-page memory links
#   and the nightly new-names scan. No store, no person, no model call — so a
#   reader of it reaches neither of those modules.
# index: KEYWORD_SCREEN | KEYWORD_RX | is_private_context
# AGENT_HEADER_END -->
"""Topics a memory is held back for before any person reading (r1 §4 step 3).

One definition: the owner's person page holds such a row as
``private_context``; the new-names scan never reads it.
"""

from __future__ import annotations

import re

KEYWORD_SCREEN: tuple[str, ...] = (
    "salary", "salaries", "bonus", "compensation", "gehalt", "lohn", "löhne",
    "verhandlung", "negotiation", "negotiate", "equity", "severance", "kündigung",
    "termination", "diagnosis", "diagnose", "medical", "krankheit",
)
KEYWORD_RX = re.compile(r"(?<![\w-])(" + "|".join(re.escape(k) for k in KEYWORD_SCREEN)
                        + r")(?![\w-])", re.IGNORECASE)


def is_private_context(text: str | None) -> bool:
    """True when the text names a screened topic."""
    return bool(KEYWORD_RX.search(text or ""))


__all__ = ["KEYWORD_RX", "KEYWORD_SCREEN", "is_private_context"]
