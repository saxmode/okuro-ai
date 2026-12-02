# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Lesson 44 — an overloaded (529), empty or cut-off answer from one of
#   okuro's own model calls is INCOMPLETE: recorded, surfaced, retried once for
#   the missing part, and never kept as the result.
# index:
#   reasons + labels | RETRY_DELAY_S
#   def normalize (a provider error reported inside a clean exit)
#   def classify
#   def retry_prompt (the continuation for a cut-off answer)
#   def settle (one result from the first answer and the one retry)
# AGENT_HEADER_END -->
"""Incomplete answers in :func:`okuro.bridge.invoke.invoke`.

The defect: a turn the provider cut off, overloaded or answered with nothing
was handed back as a normal result. ``execute`` judged success on the exit code
alone, so a claude envelope saying ``is_error`` under exit 0, a local answer
stopped at the token limit (``finish_reason: length``) and a blank answer all
came back ``success: True``, and the caller kept the partial as the work.

Three reasons, decided from what the provider itself reported:

``overloaded``  the provider refused for load — HTTP 529 or its "overloaded"
                error (cloud CLIs only: the local gateway's busy 503 is a
                refusal the caller schedules, see bridge.local.gateway_busy).
``cut_off``     the answer stopped before it finished — ``finish_reason:
                length`` (local), ``stop_reason: max_tokens`` (claude
                envelope), or claude's own "exceeded the N output token
                maximum" error (text measured in CLI 2.1.331).
``empty``       a clean exit with no text, no structured output, no tool call.

The bridge retries ONCE (no loop): the same call for ``overloaded`` /
``empty``, a continuation from the partial for a ``cut_off`` that has one.
Whatever comes back, an answer that is still incomplete is ``success: False``
with ``incomplete`` saying why — the partial stays readable in ``output`` but
is never the result.
"""

from __future__ import annotations

import re
from typing import Any, Optional

OVERLOADED = "overloaded"
CUT_OFF = "cut_off"
EMPTY = "empty"

LABELS = {
    OVERLOADED: "the provider was overloaded (529)",
    CUT_OFF: "the answer was cut off before it finished (output token limit)",
    EMPTY: "the provider returned an empty answer",
}

#: Seconds before re-issuing an overloaded call. Tests set it to 0.
RETRY_DELAY_S = {OVERLOADED: 5.0}

#: A partial longer than this is carried into the continuation by its tail.
CONTINUATION_TAIL_CHARS = 60_000

#: How much of the error / output text the matchers read.
_SCAN_CHARS = 4_000

_OVERLOAD_RE = re.compile(r"\boverloaded|(?:api error|http|status)\W{0,3}529\b", re.I)
_MAX_OUTPUT_RE = re.compile(r"exceeded the \d+ output token maximum", re.I)

#: Results that never ran or were refused by okuro itself — nothing to retry. The ONE list: ``classify`` and
#: ``structured.invoke_structured`` both read it through ``refusal``. local-only first: its refusal can be merged
#: onto another result (invoke.py), and its reason code is the one a caller decides on.
REFUSALS = ("local_only_refused", "budget_refused", "isolation_refused", "cannot_honour")


def refusal(result: dict) -> Optional[str]:
    """The refusal flag ``result`` carries (a ``REFUSALS`` name), or None when okuro refused nothing."""
    return next((k for k in REFUSALS if result.get(k)), None)


def normalize(result: dict) -> dict:
    """A provider that reports an error inside a clean exit (claude's envelope
    ``is_error`` under rc 0) did not answer: the call failed."""
    if result.get("success") and result.get("provider_is_error"):
        text = str(result.get("output") or "").strip()
        return {**result, "success": False,
                "error": f"provider reported an error: {text[:500] or 'no message'}"}
    return result


def classify(result: dict, *, local: bool) -> Optional[str]:
    """The reason ``result`` is incomplete, or None when it is a whole answer
    (or a refusal, or a failure that is not one of the three)."""
    if refusal(result):
        return None
    if result.get("finish_reason") == "length" or result.get("stop_reason") == "max_tokens":
        return CUT_OFF
    if not result.get("success"):
        text = f"{result.get('error') or ''}\n{result.get('output') or ''}"[:_SCAN_CHARS]
        if _MAX_OUTPUT_RE.search(text):
            return CUT_OFF
        if not local and (result.get("api_error_status") == 529 or _OVERLOAD_RE.search(text)):
            return OVERLOADED
        return None
    if (not str(result.get("output") or "").strip()
            and result.get("structured") is None
            and not result.get("tool_calls")):
        return EMPTY
    return None


def partial_of(reason: str, result: dict) -> str:
    """The text a continuation can build on: a cut-off answer that ran clean
    and has text. An error result's output is the error message, not work."""
    if reason != CUT_OFF or not result.get("success"):
        return ""
    if result.get("structured") is not None:
        return ""
    return str(result.get("output") or "")


def retry_prompt(prompt: str, partial: str) -> str:
    """The one retry's prompt: the same request, or — with a partial — the
    request plus where the answer stopped, asking for the rest only."""
    if not partial.strip():
        return prompt
    tail = partial[-CONTINUATION_TAIL_CHARS:]
    return (
        f"{prompt}\n\n---\n"
        "Your previous answer to this request was cut off at the output limit. "
        "It ended here:\n<<<\n"
        f"{tail}\n>>>\n"
        "Continue EXACTLY where it stops. Output only the remaining part — do not "
        "repeat anything already written, do not add a preamble."
    )


def settle(reason: str, first: dict, again: Optional[dict], *,
           partial: str = "") -> dict:
    """One result from the incomplete first answer and the single retry.

    ``again`` None means no retry was allowed (a fallback hop, the retry
    itself, a local-only call). A recovered retry is the result — joined to
    the partial when it was a continuation; anything else is a failure that
    names the reason, with whatever text exists left in ``output``.
    """
    label = LABELS.get(reason, reason)
    if again is None:
        out = dict(first)
        out["success"] = False
        out["error"] = f"incomplete: {label} — not retried here ({first.get('error') or 'no error text'})"
        out["incomplete"] = {"reason": reason, "retried": False, "recovered": False}
        return out

    recovered = bool(again.get("success"))
    out: dict[str, Any] = dict(again)
    if partial:
        out["output"] = partial + str(again.get("output") or "")
    elif not out.get("output") and first.get("output"):
        out["output"] = first.get("output")
    info: dict[str, Any] = {"reason": reason, "retried": True, "recovered": recovered,
                            "continuation": bool(partial)}
    if recovered:
        out["error"] = None
    else:
        retry_info = again.get("incomplete") or {}
        if retry_info.get("reason"):
            info["retry_reason"] = retry_info["reason"]
        out["success"] = False
        out["error"] = (f"incomplete: {label} — retried once, still not a whole answer "
                        f"({again.get('error') or 'no error text'})")
    out["incomplete"] = info
    return out


__all__ = [
    "CUT_OFF", "EMPTY", "LABELS", "OVERLOADED", "RETRY_DELAY_S",
    "classify", "normalize", "partial_of", "retry_prompt", "settle",
]
