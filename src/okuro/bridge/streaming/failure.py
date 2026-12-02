# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: One shape for "the CLI turn died and here is why" — shared by every stream adapter.
# index:
#   STDERR_TAIL_LINES
#   class StderrTail
#   def turn_failed_event
# AGENT_HEADER_END -->
"""How a failing CLI turn explains itself on the event stream.

THE DEFECT THIS EXISTS TO END. **A BARE rc IS NOT A DIAGNOSIS.** Every
adapter spawns a CLI that says perfectly clearly why it died, and every
adapter used to throw that away and emit the exit code alone:

    {"code": "turn_failed", "message": "agy turn exited rc=1"}

Diagnosing one of those required spawning the CLI by hand, outside okuro,
to read the message okuro had already been handed. It should have taken
reading one event. antigravity was fixed in place on 2026-09-20; this
module is that fix promoted to the shape all three adapters share, so the
next adapter inherits it instead of re-earning it.

WHERE THE DIAGNOSIS ACTUALLY LIVES IS PER-PROVIDER, AND MEASURED. Do not
generalise from one CLI — probed 2026-09-30 against the installed
binaries:

===============  ====================================================
claude 2.x       ``--mcp-config`` pointed at a missing file: **rc=1
                 with ZERO stdout lines**. No ``result`` envelope, so
                 no message, no ``is_error`` — the whole verdict
                 ("Error: Invalid MCP configuration") is on stderr.
                 A bad ``--model`` is the friendlier case: stderr
                 carries ``[claude-code:unrecognized_model]`` AND the
                 ``result`` envelope carries prose.
codex 0.159.0    stderr says only "Reading additional input from
                 stdin...". The verdict is on **stdout**, as typed
                 events: a ``turn.failed`` whose ``error.message``
                 holds the provider's own 400, plus an ``error`` item.
                 **A stderr tail alone would not have fixed codex.**
agy 1.2.7        stderr, at argument validation, before the network.
===============  ====================================================

So the tail below is necessary for claude and agy and merely a backstop
for codex, whose real fix is a translator branch per typed event. Both
land in the same ``turn_failed`` shape because a consumer keying on that
code must not have to know which CLI it is watching.

THE LIVE STREAM STILL NEVER CARRIES STDERR. Contract §1.5 — the CLIs are
noisy in non-TTY mode and would poison SSE. Only a FAILING turn attaches
its bounded tail, and only at the moment of failure.
"""

from __future__ import annotations

from collections import deque
from typing import Any, Iterable, Optional

#: How many trailing stderr lines a failing turn may attach. The tail keeps
#: the END of the stream, which is where a CLI puts its verdict.
STDERR_TAIL_LINES = 40

#: How many non-empty stderr lines may appear in the one-line ``message``.
#: MEASURED, not chosen for neatness: claude's invalid-MCP-config failure
#: needs two ("Error: Invalid MCP configuration:" then the path that is
#: missing), and agy's invalid-model failure reads correctly with three
#: (the error, "Available models:", the first survivor). One is not enough.
#: Everything is in ``detail.stderr_tail`` regardless.
MESSAGE_TAIL_LINES = 3

#: Character ceiling for the assembled ``message``. A message is a headline
#: that lands in a UI row, not a log.
MESSAGE_MAX_CHARS = 400

#: ``detail`` keys this function computes itself. A caller's extras never
#: shadow them — ``rc`` most of all, because the message is built from it and
#: a detail that disagrees with the message is worse than no detail.
_OWNED_DETAIL_KEYS = frozenset({"rc", "stderr_tail", "stderr_truncated"})


class StderrTail:
    """A bounded ring of stderr lines, retained for the failure path only.

    Not a plain ``deque`` at the call site so that "how much do we keep"
    and "is that all of it" have exactly one answer across adapters — a
    per-adapter ``deque(maxlen=...)`` is how the three drifted apart.
    """

    __slots__ = ("_lines",)

    def __init__(self, maxlen: int = STDERR_TAIL_LINES) -> None:
        self._lines: deque[str] = deque(maxlen=maxlen)

    def append(self, line: str) -> None:
        self._lines.append(line)

    def clear(self) -> None:
        """Drop the previous turn's lines.

        Spawn-per-turn adapters (codex, agy) MUST call this when a turn
        starts, or turn two's failure is explained with turn one's noise.
        """
        self._lines.clear()

    def snapshot(self) -> list[str]:
        return list(self._lines)

    @property
    def truncated(self) -> bool:
        # `maxlen or 0` would read "always truncated" for an unbounded ring,
        # since len >= 0 holds for the empty one too. An unbounded ring can
        # never be truncated — say so explicitly.
        maxlen = self._lines.maxlen
        return maxlen is not None and len(self._lines) >= maxlen

    def __len__(self) -> int:
        return len(self._lines)

    def __iter__(self):
        return iter(self._lines)


def _headline(lines: Iterable[str]) -> str:
    """Join the first few non-empty lines into one readable clause."""
    picked: list[str] = []
    for line in lines:
        text = line.strip()
        if not text:
            continue
        picked.append(text)
        if len(picked) >= MESSAGE_TAIL_LINES:
            break
    if not picked:
        return ""
    joined = " | ".join(picked)
    if len(joined) > MESSAGE_MAX_CHARS:
        joined = joined[: MESSAGE_MAX_CHARS - 1].rstrip() + "…"
    return joined


def turn_failed_event(
    *,
    cli: str,
    rc: Optional[int],
    tail: Optional[Iterable[str]] = None,
    tail_truncated: bool = False,
    reason: Optional[str] = None,
    recoverable: bool = True,
    detail: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Build the unified ``error`` payload for a CLI turn that failed.

    ``cli``
        How the binary is named to a human — ``claude``, ``codex``, ``agy``.
    ``rc``
        The exit code, or ``None`` when the failure was reported by the CLI
        itself (codex's ``turn.failed``) rather than observed at exit.
    ``tail`` / ``tail_truncated``
        The bounded stderr tail, usually ``StderrTail.snapshot()`` and
        ``.truncated``.
    ``reason``
        A verdict the CLI stated in a typed event. It OUTRANKS the stderr
        tail in the headline, because a CLI that says why is more reliable
        than a scrape of what it happened to print.
    ``detail``
        Per-provider extras merged into ``detail`` (agy's ``model`` /
        ``model_validated``, codex's ``source``). It can never overwrite the
        keys this function owns — ``rc``, ``stderr_tail``,
        ``stderr_truncated``. Letting a caller shadow ``rc`` in particular
        would let the detail disagree with the message built from it.

    The event is deliberately built here and not in each adapter: the
    ``code`` is the one string cross-provider consumers key on.
    """
    lines = list(tail or ())
    headline = (reason or "").strip() or _headline(lines)

    if rc is None:
        message = f"{cli} turn failed"
    else:
        message = f"{cli} turn exited rc={rc}"
    if headline:
        message = f"{message}: {headline}"

    merged: dict[str, Any] = {
        "rc": rc,
        "stderr_tail": lines,
        "stderr_truncated": bool(tail_truncated),
    }
    if detail:
        for key, value in detail.items():
            if key not in _OWNED_DETAIL_KEYS:
                merged[key] = value

    return {
        "type": "error",
        "code": "turn_failed",
        "message": message,
        "recoverable": recoverable,
        "detail": merged,
    }


__all__ = [
    "MESSAGE_MAX_CHARS",
    "MESSAGE_TAIL_LINES",
    "STDERR_TAIL_LINES",
    "StderrTail",
    "turn_failed_event",
]
