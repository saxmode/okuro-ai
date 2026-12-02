# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Deterministic non-work classifier — sessions the harness created that carry no task; excluded from markers, outcome rates, facets and mining.
# index: imports | NON_WORK_KINDS | signatures | MACHINE_OPENINGS | is_machine_call | work_turns | classify | prompt_not_captured | session_non_work
# AGENT_HEADER_END -->
"""Which traced sessions are not work at all.

A trace session is not necessarily a task somebody set. The harness creates
sessions of its own, and every downstream reader scored them as if they were
work that went wrong. Measured on the live store 2026-11-24 (lesson 697): of
the 907 mined lessons, 166 evidence sessions were Claude Code compaction
sidechains and 20 were prompt-suggestion sidechains — scored as abandoned,
underspecified and missing their close-out.

The kinds, each answerable from the store without a model call:

``compaction_sidechain``
    Claude Code's ``/compact`` worker, id ``agent-acompact-*``. It replays the
    parent conversation (tool calls included) and writes a summary. 267
    sessions.
``prompt_suggestion_sidechain``
    The next-prompt suggester, id ``agent-aprompt_suggestion*``. 21 sessions.
    (``agent-aprompt-builder-*`` is a named teammate and IS work.)
``warmup_sidechain``
    Claude Code's cache warm-up: an ``agent-*`` session whose only input is
    the literal ``Warmup``. 15 sessions.
``title_summary_call``
    One input turn, zero tool calls, and the turn is a title- or
    summary-generation prompt (``Generate a short title …`` — okuro's own
    task titler, ~80 sessions; ``Your task is to create a detailed summary of
    the conversation so far`` — the compaction prompt).
``machine_call``
    A call okuro itself started (owner decision 2026-11-28, batch 2 #17
    "B + A"). B: its first input turn opens with the bridge's mark
    (:data:`okuro.bridge.machine_call.MARK`), whatever follows. A, for the
    sessions from before the mark: a single input turn that opens with one
    of the exact openings in :data:`MACHINE_OPENINGS`, measured 2026-11-28 on
    the live store (1,936 sessions) and FROZEN — a prompt that changes its
    wording carries the mark, so the list never needs to follow it.
``no_user_turn``
    Nothing left on the input channel once injected context is stripped
    (:func:`okuro.sense.interaction.turns.strip_injected`) and harness control
    markers are dropped, and no tool call either: a codex session that is only
    its AGENTS.md block and ``<environment_context>``, a Claude Code session
    that is only a ``/clear``. With tool calls the task exists and the capture
    lost it — :func:`prompt_not_captured`, a capture defect, never non-work.

Shape and id first, text second: the id kinds cannot be fooled by content,
and the text kinds require an exact opening, never a keyword anywhere.
"""

from __future__ import annotations

import re
from typing import Iterable

NON_WORK_KINDS: tuple[str, ...] = (
    "compaction_sidechain",
    "prompt_suggestion_sidechain",
    "warmup_sidechain",
    "title_summary_call",
    "machine_call",
    "no_user_turn",
)

_COMPACTION_PREFIX = "agent-acompact-"
_PROMPT_SUGGESTION_PREFIX = "agent-aprompt_suggestion"

# The opening of a title/summary generation prompt. Anchored at the turn start:
# a session that DISCUSSES summaries is work.
_TITLE_SUMMARY_RE = re.compile(
    r"\A\s*(?:Generate a short title\b"
    r"|Your task is to create a detailed summary of the conversation so far\b)",
    re.IGNORECASE,
)


# The exact openings of okuro's own one-shot calls from BEFORE the bridge mark (2026-11-28). Counts are single-turn
# work sessions on the live store that day, all providers. Frozen: never extend it for a new prompt — mark the call.
MACHINE_OPENINGS: tuple[tuple[str, str], ...] = (
    # (what, exact opening regex)
    ("convention probe (sense.providers.probe), 632",
     r"Integration probe\. Call the okuro bootstrap tool once with task_hint="),
    ("research-action extractor (sources.extractor), 408",
     r"You are a research-action extractor with web search\."),
    ("workforce reviewer (orchestrator.suggestions), 413",
     r"(?:## Role Identity\s+)?# WORKFORCE-REVIEWER\s+(?:\*\*Purpose:\*\*|Post-task continuation planner)"),
    ("decomposition planner (orchestrator.decomposer), 206",
     r"<!-- AGENT_HEADER\s+role: doc\s+purpose: provides guidelines for decomposing tasks"),
    ("micro planner (orchestrator.decomposer MICRO_PROMPT_TEMPLATE), 61",
     r"You are a task planner\. This is a simple operational task that needs a minimal execution plan\."),
    ("image tool-prompt (bridge.media), 124",
     r"Call the generate_image tool exactly once, with exactly these arguments"),
    ("model-drift probe (bridge.model_drift), 98",
     r"reply with exactly: OK\s*\Z"),
)
# Up to 8 leading characters a capture may put before a turn (agy's protobuf framing, todo 3c7aeb44) — no letters,
# and none of the characters an opening itself starts with.
_MACHINE_OPENING_RE = re.compile(
    r"\A[^A-Za-z#<]{0,8}(?:" + "|".join(f"(?:{rx})" for _what, rx in MACHINE_OPENINGS) + ")"
)


def is_machine_call(work_texts: list[str]) -> bool:
    """The session is a call okuro started: marked by the bridge, or one turn with a frozen pre-mark opening."""
    from okuro.bridge.machine_call import is_marked

    if not work_texts:
        return False
    if is_marked(work_texts[0]):
        return True
    return len(work_texts) == 1 and _MACHINE_OPENING_RE.match(work_texts[0]) is not None


def work_turns(session_id: str, cleaned_texts: Iterable[str]) -> list[str]:
    """The input turns that count as somebody asking for something.

    Takes texts ALREADY passed through ``clean_turn_text``. Drops what is
    empty after that, and harness control markers ("[Request interrupted by
    user]") — :func:`~okuro.sense.interaction.turns.turn_author` is the one
    definition of those. Orchestrator-authored turns stay: a subagent's brief
    is its task.
    """
    from okuro.sense.interaction.turns import turn_author

    return [
        t for t in cleaned_texts
        if t and t.strip() and turn_author(t, session_id) != "harness"
    ]


def classify(session_id: str, work_texts: list[str], tool_calls: int, *,
             input_rows: int) -> str | None:
    """The non-work kind of a session, or None when it is work.

    ``work_texts`` is :func:`work_turns`' output; ``tool_calls`` counts the
    assistant's tool_use rows; ``input_rows`` counts the ``type='user'`` rows
    that carry ANY body before stripping. Zero of those means the capture
    holds no input side at all — unknown, not empty — so only the id kinds can
    be decided, and ``no_user_turn`` ("everything said was injected context")
    is never concluded from absence.
    """
    sid = str(session_id)
    if sid.startswith(_COMPACTION_PREFIX):
        return "compaction_sidechain"
    if sid.startswith(_PROMPT_SUGGESTION_PREFIX):
        return "prompt_suggestion_sidechain"
    if input_rows <= 0:
        return None
    if not work_texts:
        # Tool work with no task on the input channel is a CAPTURE defect, not
        # a non-work session: measured 2026-11-24, the 2 such sessions (16 and
        # 12 tool calls) are codex multi-agent workers whose task arrived as an
        # `agent_message` the ingester types 'system'. See prompt_not_captured.
        return "no_user_turn" if tool_calls == 0 else None
    if is_machine_call(work_texts):
        return "machine_call"
    if len(work_texts) == 1:
        only = work_texts[0].strip()
        if sid.startswith("agent-") and only == "Warmup":
            return "warmup_sidechain"
        if tool_calls == 0 and _TITLE_SUMMARY_RE.match(only):
            return "title_summary_call"
    return None


def prompt_not_captured(work_texts: list[str], tool_calls: int, *,
                        input_rows: int) -> bool:
    """The input channel holds only injected context, yet the agent worked.

    The task reached the agent some other way the capture did not keep. A
    capture defect: recorded as one, so nothing reads the session as a user
    who asked for nothing.
    """
    return input_rows > 0 and not work_texts and tool_calls > 0


def session_non_work(db, session_id: str) -> str | None:
    """:func:`classify` for one stored session, read from ``agent_events``.

    For callers that hold no turns of their own. The detectors and tier-0
    already read the session and call :func:`classify` on what they have.
    """
    from okuro.sense.interaction.turns import clean_turn_text

    rows = db.fetchall(
        "SELECT type, text, tool_name FROM agent_events WHERE session_id = ? "
        "AND (type = 'user' OR tool_name IS NOT NULL) ORDER BY ord",
        (session_id,),
    )
    raw = [r["text"] for r in rows if r["type"] == "user" and r["text"]]
    tools = sum(1 for r in rows if r["tool_name"])
    texts = [clean_turn_text(t) for t in raw]
    return classify(session_id, work_turns(session_id, texts), tools,
                    input_rows=len(raw))
