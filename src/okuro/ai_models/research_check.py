# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro's own quality check of an onboarding run's RESEARCH (owner
#          decisions 2026-10-16 a672aaaa and 2026-10-25 "B"): before any
#          Recipe is written the research answers five points — what the
#          model is, how it reads words, what its makers say, what it cannot
#          do, how it runs here — every claim with its source and the date it
#          was read, or NOT FOUND with where it was looked for. Deterministic
#          and model-neutral: it reads the report's shape, never its subject.
#          The research step runs it until it passes; the job after the step
#          (onboarding_steps.RESEARCH) runs it again before the Recipe agent.
# index: POINTS | RESEARCH_FILE | MIN_WORDS | check | render
# AGENT_HEADER_END -->
"""The research contract's check: five sections, each sourced or NOT FOUND."""

from __future__ import annotations

import re

#: The five points, in the contract's order and words (a672aaaa).
POINTS: tuple[str, ...] = (
    "What the model is",
    "How it reads words",
    "What its makers say",
    "What it cannot do",
    "How it runs here",
)
#: Where a run's research is handed over, relative to the task dir.
RESEARCH_FILE = "work/research.md"
#: A point answered in fewer words than this is a heading, not an answer.
MIN_WORDS = 30

_HEADING = re.compile(r"^#{1,3}\s*([1-5])[.):]\s*(.*)$", re.M)
_URL = re.compile(r"https?://\S+")
_PATH = re.compile(r"(^|\s|`)(~|\.{0,2}/)[\w.\-/]+")
_DATE = re.compile(r"\b20\d\d-\d\d-\d\d\b")
_NOT_FOUND = "NOT FOUND"


def _sections(text: str) -> dict[int, str]:
    """``{point number: its body}`` — the text under each ``## <n>.`` heading
    up to the next numbered heading."""
    marks = [(int(m.group(1)), m.start(), m.end()) for m in _HEADING.finditer(text or "")]
    out: dict[int, str] = {}
    for i, (n, _start, end) in enumerate(marks):
        stop = marks[i + 1][1] if i + 1 < len(marks) else len(text)
        out.setdefault(n, text[end:stop])
    return out


def _point(n: int, body: str) -> dict:
    sourced = bool(_URL.search(body) or _PATH.search(body))
    dated = bool(_DATE.search(body))
    if _NOT_FOUND in body:
        ok = sourced                       # NOT FOUND says where it was looked for
        why = "" if ok else "NOT FOUND without where it was looked for"
    elif len(body.split()) < MIN_WORDS:
        ok, why = False, f"fewer than {MIN_WORDS} words"
    elif not sourced:
        ok, why = False, "no source (a URL or a file path read)"
    elif not dated:
        ok, why = False, "no date the source was read (YYYY-MM-DD)"
    else:
        ok, why = True, ""
    return {"point": n, "title": POINTS[n - 1], "ok": ok, "why": why}


def check(text: str) -> dict:
    """``{passed, points: [{point, title, ok, why}], missing: [titles]}`` for
    one research report (markdown with ``## 1.`` … ``## 5.`` headings)."""
    secs = _sections(text)
    points = [(_point(n, secs[n]) if n in secs else
               {"point": n, "title": POINTS[n - 1], "ok": False, "why": "missing"})
              for n in range(1, len(POINTS) + 1)]
    missing = [p["title"] for p in points if not p["ok"]]
    return {"passed": not missing, "points": points, "missing": missing}


def render(result: dict) -> str:
    """The check as lines a person or an agent reads."""
    lines = ["PASS — the research answers all five points." if result["passed"] else
             "FAIL — the research does not answer every point yet."]
    for p in result["points"]:
        lines.append(f"  {p['point']}. {p['title']}: " + ("ok" if p["ok"] else p["why"]))
    return "\n".join(lines)


__all__ = ["POINTS", "RESEARCH_FILE", "MIN_WORDS", "check", "render"]
