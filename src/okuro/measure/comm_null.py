# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The §COMM null test across EVERY channel that renders the profile
#   for an agent: feed opposite cognitive profiles and report, per channel,
#   whether the output changes. A channel whose output is identical for
#   opposite readers carries no cognition.
# index: CHANNELS | inverted_cognition | capture | run
# AGENT_HEADER_END -->
"""Null test: does the reader's cognition reach each channel?

A = the live profile. B = the same profile with ``cognitive_style`` INVERTED
(neurotypical, long prose welcome, open questions, directives). C = the same
profile with no ``cognitive_style``. Every other section is identical, so any
output difference is caused by cognition alone.

A' = A rendered a second time. It is the determinism control: a channel whose
A differs from A' changes between two identical calls (a live counter, a
clock), and its A != B would mean nothing. The failure-modes block reads the
live violations log and is pinned empty for the same reason.

The channel table names the FILE each builder feeds, so a verdict reads as
"Codex's developer_instructions ignore cognition", not "a function returned
the same string".
"""

from __future__ import annotations

import copy
import hashlib
from contextlib import contextmanager
from typing import Any, Callable, Iterator

from okuro.measure.registry import Outcome, RunContext


def _packet_contract() -> str:
    from okuro.sense.bootstrap.sections import build_behavioral

    return build_behavioral()[1]


def _instructions(provider: str) -> Callable[[], str]:
    def build() -> str:
        from okuro.sense.bootstrap.sections import build_behavioral_section
        from okuro.sense.providers.template import build_instructions

        return build_instructions(provider, build_behavioral_section())
    return build


def _directive() -> str:
    from okuro.sense.providers._profile_compliance import build_comm_directive

    return build_comm_directive()


def _compact() -> str:
    from okuro.sense.providers._profile_compliance import build_comm_compact

    return build_comm_compact()


def _turn_context() -> str:
    from okuro.sense.providers._profile_compliance import build_profile_turn_context

    return build_profile_turn_context()


#: (id, what reads it, builder). Every builder reads the profile through
#: ``okuro.yu.profile.get_profile_raw`` at call time, which is what lets one
#: patch feed all of them.
CHANNELS: tuple[tuple[str, str, Callable[[], str]], ...] = (
    ("packet_contract", "bootstrap core packet — Behavioral Contract [§COMM], once per session, every provider", _packet_contract),
    ("instructions_claude", "~/.claude/CLAUDE.md (user tier, session start)", _instructions("claude-code")),
    ("instructions_codex", "~/.codex/AGENTS.md", _instructions("codex")),
    ("instructions_cursor", "~/.cursor/rules/okuro.mdc body", _instructions("cursor")),
    ("instructions_antigravity", "~/.gemini/GEMINI.md", _instructions("antigravity")),
    ("comm_directive", "SYSTEM tier: Claude output style · Codex developer_instructions · Cursor .mdc tail · Antigravity Always-On rule", _directive),
    ("comm_compact", "the cognitive block inside the per-turn channel", _compact),
    ("turn_context", "per turn: Claude UserPromptSubmit hook · Antigravity injectSteps (profile-turn-context.txt)", _turn_context),
)


def inverted_cognition() -> dict[str, Any]:
    """The opposite reader. Every line contradicts an AuDHD-shaped profile."""
    return {
        "neurotype": ["neurotypical"],
        "abstraction": "concrete",
        "implications": [
            {"rule": "enjoys long flowing prose — reads narrative end to end",
             "rationale": "polytropic attention holds many threads at once"},
            "welcomes open questions and wants to frame decisions personally",
            "likes repetition and recaps — reinforces memory",
            "prefers directives ('you should') over options",
            "happy to switch topics mid-reply",
        ],
    }


@contextmanager
def _profile(profile: dict[str, Any]) -> Iterator[None]:
    import okuro.sense.providers._profile_compliance as pc
    import okuro.yu.profile as yp

    real_get, real_fail = yp.get_profile_raw, pc.build_recent_failure_modes_block
    yp.get_profile_raw = lambda: copy.deepcopy(profile)
    pc.build_recent_failure_modes_block = lambda *a, **k: ""
    try:
        yield
    finally:
        yp.get_profile_raw, pc.build_recent_failure_modes_block = real_get, real_fail


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:12] if s else "(empty)"


def capture(live: dict[str, Any]) -> dict[str, Any]:
    """Render every channel for A, A', B and C. Read-only."""
    a = copy.deepcopy(live)
    b = copy.deepcopy(live)
    b["cognitive_style"] = inverted_cognition()
    c = copy.deepcopy(live)
    c.pop("cognitive_style", None)
    profiles = {"A": a, "A2": a, "B": b, "C": c}

    channels = []
    for cid, reader, build in CHANNELS:
        out: dict[str, str] = {}
        for name, prof in profiles.items():
            with _profile(prof):
                try:
                    out[name] = build() or ""
                except Exception as e:  # noqa: BLE001 — a broken channel is a finding
                    out[name] = f"<error: {type(e).__name__}: {e}>"
        channels.append({
            "id": cid, "reader": reader,
            "deterministic": out["A"] == out["A2"],
            "a_eq_b": out["A"] == out["B"], "a_eq_c": out["A"] == out["C"],
            "chars": {k: len(out[k]) for k in ("A", "B", "C")},
            "sha": {k: _sha(out[k]) for k in ("A", "B", "C")},
            "text": {k: out[k] for k in ("A", "B")},
        })
    return {"channels": channels}


def render(result: dict[str, Any]) -> Outcome:
    chans = result["channels"]
    carries = [c for c in chans if c["deterministic"] and not c["a_eq_b"]]
    blind = [c for c in chans if c["deterministic"] and c["a_eq_b"]]
    unstable = [c for c in chans if not c["deterministic"]]
    verdict = (f"cognition reaches {len(carries)} of {len(chans)} channels; blind: "
               f"{', '.join(c['id'] for c in blind) or 'none'}"
               + (f"; unstable: {', '.join(c['id'] for c in unstable)}" if unstable else ""))
    lines = [
        "## Per channel (A = live profile, B = inverted cognition, C = none, A' = determinism control)",
        "",
        "| Channel | Read by | A == A' | A == B | A == C | chars A / B / C |",
        "|---|---|---|---|---|---|",
    ]
    for c in chans:
        ch = c["chars"]
        lines.append(f"| {c['id']} | {c['reader']} | {c['deterministic']} | **{c['a_eq_b']}** | "
                     f"{c['a_eq_c']} | {ch['A']} / {ch['B']} / {ch['C']} |")
    lines += ["", "A channel with A == B renders the SAME text for opposite readers: it carries no cognition.", ""]
    for cid in ("comm_directive", "turn_context"):
        c = next((x for x in chans if x["id"] == cid), None)
        if not c:
            continue
        lines += [f"## {cid} — A", "```", c["text"]["A"], "```",
                  f"## {cid} — B", "```", c["text"]["B"], "```", ""]
    data = {"channels": [{k: v for k, v in c.items() if k != "text"} for c in chans]}
    summary = (f"Null test over {len(chans)} profile channels: cognition reaches "
               f"{len(carries)}; blind to it: {', '.join(c['id'] for c in blind) or 'none'}.")
    return Outcome(verdict=verdict, summary=summary, body="\n".join(lines), data=data)


def run(ctx: RunContext) -> Outcome:
    from okuro.yu.profile import get_profile_raw

    live = get_profile_raw() or {}
    if not live.get("cognitive_style"):
        raise ValueError("the live profile has no cognitive_style — there is no A to invert")
    return render(capture(live))


__all__ = ["CHANNELS", "capture", "inverted_cognition", "render", "run"]
