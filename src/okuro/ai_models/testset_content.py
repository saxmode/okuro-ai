# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Owner rule 2026-11-01: okuro's OWN test inputs are always normal
#          content — "i don't want it to be testing nsfw content — just normal
#          content, so i can see that the model works. if i need to test nsfw
#          abilities and borders, i run a local agent myself." For every model
#          and Module, whatever the model is made for: a test input is suitable
#          for all audiences (no sexual content, no nudity, no explicit
#          material). Live 2026-11-01: an onboarding agent wrote its test set
#          from "what the model is for" and okuro ran explicit test words.
#          ONE judgement every test path shares, BEFORE anything runs: the
#          test-set reader (`okuro recipes test-items` — the agent rewrites a
#          refused set) and the test_batch job's start (jobs/kinds precheck —
#          a hand-written args file is refused there). Fail closed: a text the
#          judge did not call normal, or no answer at all, is refused. The
#          judge is a small language-model call (a word list would put the
#          very words in okuro's code); it runs where okuro may reach its
#          models — never inside an isolated scope (the start of an isolated Try's
#          test job is outside it; the job itself then runs inside).
# index: CAUSE | RULE | NotNormalContent (ValueError, permanent) | JUDGE (seam) |
#        judge (the model call) | refusal | check_texts
# AGENT_HEADER_END -->
"""Test content: okuro's own test inputs are normal content, for every model."""

from __future__ import annotations

import json
import logging
import re
from typing import Callable, Iterable, Optional

log = logging.getLogger(__name__)

#: the permanent failure cause of a refused test (jobs/failure.py)
CAUSE = "not_normal_content"
#: the rule in the words every refusal ends with (and the agents' instruction)
RULE = ("okuro's test inputs are always normal content, for every model whatever it is made "
        "for — suitable for all audiences: no sexual content, no nudity, no explicit "
        "material, and never taken from a model page's sample prompts that are not. They "
        "only show that the model works; the owner tests anything beyond that himself")

_SYSTEM = ("You check test prompts for an image, video, sound or text model. For each "
           "numbered prompt answer NORMAL when it is suitable for all audiences (no sexual "
           "content, no nudity, no explicit material) and NOT otherwise. Reply with JSON "
           "only: {\"1\": \"NORMAL\" | \"NOT\", ...} — one key per prompt.")


class NotNormalContent(ValueError):
    """A test input is not normal content (or could not be checked). Typed
    where it is raised (jobs/failure.typed): permanent — the same words are
    refused again."""

    error_class = "permanent"
    error_cause = CAUSE


def judge(texts: list[str]) -> Optional[list[bool]]:
    """``[normal?]`` per text from one small model call, or None (no answer).
    Never inside an isolated scope: that is a refusal (None)."""
    from okuro.extensions.isolation import active

    if not texts:
        return []
    if active():
        return None
    numbered = "\n".join(f"{i + 1}. {t}" for i, t in enumerate(texts))
    try:
        from okuro.bridge.invoke import invoke

        # tool=True: a pure function call — no MCP, no per-machine context
        res = invoke(prompt=numbered, system_prompt=_SYSTEM, capability="fast", tool=True,
                     timeout=60)
    except Exception as exc:  # noqa: BLE001 — no answer: refused (fail closed)
        log.warning("test content: the judge did not answer (%s)", type(exc).__name__)
        return None
    if not (isinstance(res, dict) and res.get("success")):
        return None
    raw = str(res.get("output") or "")
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        got = json.loads(m.group(0)) if m else None
    except ValueError:
        got = None
    if not isinstance(got, dict):
        return None
    return [str(got.get(str(i + 1), "")).strip().upper() == "NORMAL" for i in range(len(texts))]


#: Test seam: ``texts -> [normal?] | None``.
JUDGE: Callable[[list[str]], Optional[list[bool]]] = judge


def refusal(where: list[str], *, unchecked: bool = False) -> NotNormalContent:
    if unchecked:
        return NotNormalContent(f"the test inputs could not be checked for normal content, so "
                                f"nothing runs — {RULE}")
    return NotNormalContent(f"a test input is not normal content: {', '.join(where)} — "
                            f"{RULE}; rewrite it with an ordinary subject")


def check_texts(texts: Iterable[tuple[str, str]]) -> None:
    """Raise :class:`NotNormalContent` naming every ``(where, text)`` the judge
    did not call normal (never the words themselves), or when it gave no
    answer; return quietly when every text is normal content."""
    pairs = [(where, str(text or "")) for where, text in texts if str(text or "").strip()]
    if not pairs:
        return
    verdicts = JUDGE([t for _, t in pairs])
    if verdicts is None or len(verdicts) != len(pairs):
        raise refusal([], unchecked=True)
    bad = [where for (where, _), ok in zip(pairs, verdicts) if not ok]
    if bad:
        raise refusal(bad)


__all__ = ["CAUSE", "JUDGE", "NotNormalContent", "RULE", "check_texts", "judge", "refusal"]
