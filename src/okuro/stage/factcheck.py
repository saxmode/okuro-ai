# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The independent fact check of a stage deck — a model from ANOTHER family
#   than the deck's author reads source, reader brief, beat sheet and the rendered
#   on-screen text and reports CORE coverage, distortions and profile leaks. Runs
#   twice and merges, because one run is a sample, not proof.
# index: SCHEMA | BRIEF | pick_checker | screen_text | factcheck | merge
# AGENT_HEADER_END -->
"""Independent fact check for a stage deck.

Why another family and why twice (both measured on 2026-10-27 decks):

* The translation step overgeneralises claims, as the research predicts for language
  models: two of three overstatements in a test came from the reader-facing
  rewrite, one from a label's placement. The author cannot be its own judge.
* The same checker on unchanged decks raised different flags between runs. One run
  is a sample, so ``factcheck`` runs ``runs`` times and returns the union. A flag
  is a QUESTION, not a verdict: the deck's agent adjudicates every flag against the
  source and either fixes it at its origin or records why it is not a distortion.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["core", "distortions", "profile"],
    "properties": {
        "core": {"type": "object", "additionalProperties": {"enum": ["screen", "spoken", "missing"]}},
        "distortions": {"type": "array", "items": {
            "type": "object", "required": ["where", "click", "quote", "problem", "why"],
            "properties": {"where": {"enum": ["screen", "speech"]}, "click": {"type": "string"},
                           "quote": {"type": "string"}, "fact": {"type": "string"},
                           "problem": {"enum": ["contradicts", "overstates", "drops a limit", "not in source"]},
                           "why": {"type": "string"}}}},
        "profile": {"type": "array", "items": {
            "type": "object", "required": ["where", "click", "quote", "why"],
            "properties": {"where": {"enum": ["screen", "speech"]}, "click": {"type": "string"},
                           "quote": {"type": "string"}, "why": {"type": "string"}}}},
    },
}

BRIEF = """You are an independent fact checker. Check one presentation deck against its source.

SOURCE (the only allowed facts):
<source>
{source}
</source>

FACT LIST (the source broken into numbered facts by the deck's author, with the CORE facts every reader must
get; judge statements against the SOURCE above, use this list for the F-numbers and the CORE list):
<facts>
{facts}
</facts>

READER BRIEF (who the deck is for; nothing about this person may appear in the deck):
<reader>
{reader}
</reader>

BEAT SHEET (field "say" = what the presenter says per click; "details" = what the reader can open on request
from a scene; "hint" and "why" are presenter notes):
<beat_sheet>
{show}
</beat_sheet>

ON-SCREEN TEXT (every text visible at each click of the rendered deck):
<screen>
{screen}
</screen>

Answer three questions (speech = the "say" fields; details = the "details" texts; screen = the on-screen text).
Details are checked like speech and screen, but a CORE fact that sits only in details counts as missing:
1. CORE coverage: for each CORE fact, is it conveyed on screen, only in speech, or missing? A fact counts
   as conveyed when its substance is there (the key number or the key point), in any language.
2. Distortions: every statement in speech, details or on screen that contradicts the source, overstates it (stronger,
   wider or more certain than the source), drops a limit the source attaches to it, or states a fact or
   number that is not in the source. Quote it exactly. Do not report wording, style or simplification that
   keeps the meaning.
3. Profile: every statement that describes the reader as a person (views, habits, career, preferences,
   profile). Addressing the reader by name or with "you" / "Sie" is fine.

Reply with JSON only: {{"core": {{"F01": "screen|spoken|missing", ...}}, "distortions": [{{"where": "screen|speech",
"click": "<scene id> <beat from 1>", "quote": "...", "fact": "F..", "problem": "contradicts|overstates|drops a limit|not in source",
"why": "one sentence"}}], "profile": [{{"where": "...", "click": "...", "quote": "...", "why": "..."}}]}}
"""

# Families, so "another family" means something: claude (Anthropic), codex (OpenAI),
# antigravity (Google). The local gateway is its own family but too weak a judge by default.
_PREFERENCE = ("codex", "antigravity", "claude")


def pick_checker(author_provider: str | None, available: list[str] | None = None) -> str:
    """The first available provider whose family differs from the author's."""
    if available is None:
        from okuro.bridge.providers import list_providers
        available = [p["id"] for p in list_providers() if p.get("available")]
    for p in _PREFERENCE:
        if p in available and p != (author_provider or ""):
            return p
    raise RuntimeError(f"no checker from another family than {author_provider!r} is available "
                       f"(available: {available})")


def screen_text(results: dict) -> str:
    """The on-screen text per click, from a ``check()`` result."""
    lines = []
    for b in results["beats"]:
        lines.append(f"== click {b['k'] + 1} · {b['label']}")
        lines += [f"  {t}" for t in b.get("text", [])]
    return "\n".join(lines)


def merge(runs: list[dict]) -> dict:
    """Union of flags over runs; a CORE fact is reported missing if ANY run misses it."""
    order = {"missing": 0, "spoken": 1, "screen": 2}
    core: dict[str, str] = {}
    for r in runs:
        for f, v in (r.get("core") or {}).items():
            core[f] = v if f not in core or order.get(v, 2) < order.get(core[f], 2) else core[f]
    seen, distortions, profile = set(), [], []
    for r in runs:
        for x in r.get("distortions") or []:
            key = (x.get("where"), x.get("click"), x.get("quote"))
            if key not in seen:
                seen.add(key)
                distortions.append(x)
        for x in r.get("profile") or []:
            key = ("p", x.get("where"), x.get("click"), x.get("quote"))
            if key not in seen:
                seen.add(key)
                profile.append(x)
    return {"core": core, "core_missing": sorted(f for f, v in core.items() if v == "missing"),
            "distortions": distortions, "profile": profile}


def factcheck(source: str | Path, reader: str | Path, show: str | Path, results: dict | str | Path, *,
              facts: str | Path | None = None, author_provider: str | None = "claude", checker: str | None = None,
              runs: int = 2, invoke: Callable[..., Any] | None = None) -> dict:
    """Run the independent check ``runs`` times IN PARALLEL and merge. Inputs are file paths
    (or, for ``results``, the dict ``check()`` returned). ``facts`` is the author's numbered
    fact list with its CORE line; without it the source must carry the numbering itself.
    Returns merged flags plus every raw run."""
    from concurrent.futures import ThreadPoolExecutor

    read = lambda p: Path(p).read_text() if not isinstance(p, dict) else p  # noqa: E731
    res = read(results)
    res = json.loads(res) if isinstance(res, str) else res
    prompt = BRIEF.format(source=read(source), facts=read(facts) if facts else "(the source is numbered itself)",
                          reader=read(reader), show=read(show), screen=screen_text(res))
    checker = checker or pick_checker(author_provider)
    if invoke is None:
        from okuro.bridge.structured import invoke_structured as invoke

    def one(_):
        return invoke(prompt, SCHEMA, provider=checker, capability="quality",
                      system_prompt="You check facts. Reply with JSON only.", timeout=1800)

    raw, failures = [], []
    with ThreadPoolExecutor(max_workers=max(1, runs)) as pool:
        replies = list(pool.map(one, range(max(1, runs))))
    for r in replies:
        if getattr(r, "ok", False):
            raw.append(r.data)
        else:
            failures.append(getattr(r, "error", "") or getattr(r, "failure", "") or "unusable reply")
    if not raw:
        raise RuntimeError(f"fact check by {checker} produced no usable run: {failures}")
    return {"checker": checker, "runs": len(raw), "failed_runs": failures, **merge(raw), "raw": raw}
