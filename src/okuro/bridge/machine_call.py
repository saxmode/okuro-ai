# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The mark every one-shot CLI call okuro starts carries in its prompt, so trace readers know a machine call from agent work.
# index: MARK | mark | is_marked | SITES
# AGENT_HEADER_END -->
"""The machine-call mark (owner decision 2026-11-28, batch 2 #17 option B; todo 1d736cca).

About 1,230 single-turn sessions in the trace store were okuro's own machine calls — the workforce reviewer, the
research-action extractor, the decomposition planner, image and model probes, the convention probe — and lesson
mining scored them as agent work. A list of their openings breaks the moment a prompt's wording changes, so every
call okuro STARTS now carries one fixed first line, and the non-work classifier
(:mod:`okuro.sense.interaction.nonwork`) keys on it, whatever the prompt says after it.

Why in the prompt: it is the one channel every provider's transcript keeps (claude, codex, agy and gemini all store
the input turn), so the mark survives into ``agent_events`` with no per-provider work. It is one short line the model
reads as a label; nothing parses it but okuro.

THE SITES (checked 2026-11-28 — the list of callers, before building). Every one-shot CLI call okuro makes goes
through one of these, and each stamps the mark:

* :func:`okuro.bridge.invoke.invoke` — every CLI route. Its callers include the workforce reviewer and task titles
  (orchestrator.decomposer.call_llm_api), the decomposition planner (decomposer.call_llm, and its direct-spawn
  fallback), the research-action extractor (sources.extractor), bridge_invoke and the web chat;
* :mod:`okuro.bridge.media` — the agy ``generate_image`` tool-prompt (spawns ``agy -p`` itself);
* :mod:`okuro.bridge.model_drift` — the "reply with exactly: OK" model probe (spawns ``claude -p`` itself);
* :mod:`okuro.sense.providers.probe` — the convention probe (spawns claude/codex/agy itself; NOT bridge code, so the
  mark is applied there explicitly).

NOT machine calls, never marked: agent runs whose session is the work — orchestrator subtasks (bridge.streaming
sessions), coding_agent_run and local_agent_run, a person's own CLI session.
"""

from __future__ import annotations

import re

#: The first line of every machine call's prompt. Changing it orphans every past mark: add, never edit.
MARK = "[okuro machine call]"

# The mark may sit behind a few characters a capture put in front of it (agy's protobuf tag/length bytes, todo
# 3c7aeb44; leading whitespace) — never behind prose: no ASCII letter may precede it.
_LEAD = 24
_PROSE_RE = re.compile(r"[A-Za-z]")

SITES: tuple[str, ...] = (
    "okuro.bridge.invoke:invoke",
    "okuro.bridge.media:_build_instruction",
    "okuro.bridge.model_drift:_PROBE_PROMPT",
    "okuro.sense.providers.probe:_PROBE_PROMPT",
    "okuro.orchestrator.decomposer:call_llm",
)


def mark(prompt: str) -> str:
    """``prompt`` with the mark as its first line (unchanged when it already carries it)."""
    text = prompt or ""
    if is_marked(text):
        return text
    return f"{MARK}\n{text}"


def is_marked(text: str | None) -> bool:
    """True when ``text`` (an input turn as captured) opens with the mark."""
    if not text:
        return False
    at = text.find(MARK, 0, _LEAD + len(MARK))
    return at >= 0 and not _PROSE_RE.search(text[:at])


__all__ = ["MARK", "SITES", "is_marked", "mark"]
