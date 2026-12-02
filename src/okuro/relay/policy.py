# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Where the Context Relay saves — per provider, relative to where it compacts.
# index: imports | constants | Lines | def compaction_point | def lines_for
# AGENT_HEADER_END -->
"""Where to save, expressed against each provider's COMPACTION POINT.

An absolute "save at 800k" is wrong for most sessions: Antigravity compacted
9 times in 90 minutes in one measured session, Codex compacts at 82–94 % of
its model window (measured over 27 compactions), and a model's window can be
128k or 1M. So every line here is "save this far BEFORE the point where this
provider will compact", and the point itself comes from, in order:

1. the smallest compaction actually OBSERVED for this provider + model
   (``learned``) — model-agnostic, and right for windows okuro has no table for;
2. the point okuro CONFIGURED for the provider (Claude ``autoCompactWindow``,
   Antigravity ``AGY_CLI_AUTO_COMPACT_OVERRIDE``);
3. the provider's measured default.

Owner decisions (2026-11-08): Claude saves at 800k and compacts at 880k on a
1M window; Codex is never blocked (a PreCompact stop aborts its whole turn).
"""

from __future__ import annotations

import os
from dataclasses import dataclass

#: Claude: the window okuro writes as ``autoCompactWindow`` (owner: 800–900k).
CLAUDE_COMPACT_AT = 880_000
#: Antigravity: the value okuro exports as AGY_CLI_AUTO_COMPACT_OVERRIDE.
AGY_COMPACT_AT = 880_000
#: Antigravity default when no override is set: issue #1317 says "~256K",
#: UNVERIFIED — the first observed compaction replaces it.
AGY_DEFAULT_COMPACT_AT = 256_000
#: Codex compacts at >= 82 % of its window (measured minimum).
CODEX_COMPACT_FRACTION = 0.82
CODEX_DEFAULT_WINDOW = 258_400

#: Save this many tokens before the compaction point (owner: 800k of 880k).
SAVE_MARGIN = 80_000
#: ... but never more than this share of the point, for small windows.
SAVE_MARGIN_MAX_SHARE = 0.30
#: Ask for a fresh save once the context grew this much past the last one.
REFRESH_EVERY = 60_000
#: Repeat an unanswered save request at most every this many tokens.
RENUDGE_EVERY = 15_000
#: A Claude PreCompact block is only allowed this close above the point —
#: further up it may be a recovery compaction, which must never be blocked.
GATE_HEADROOM = 50_000

AGY_ENV = "AGY_CLI_AUTO_COMPACT_OVERRIDE"
#: Override for Claude's configured point — keep it equal to the
#: autoCompactWindow in force. Used for end-to-end tests on a small context.
CLAUDE_ENV = "OKURO_RELAY_CLAUDE_COMPACT_AT"


@dataclass(frozen=True)
class Lines:
    compact_at: int     # where the provider will compact
    save_at: int        # where the relay asks for a checkpoint
    configured: bool    # True when okuro set compact_at (a proactive point)
    gate: bool          # True when a PreCompact block is allowed at all


def _env_int(name: str) -> int | None:
    try:
        v = int(os.environ.get(name, "").strip())
        return v if v > 0 else None
    except ValueError:
        return None


def compaction_point(provider: str, window: int | None = None,
                     learned: int | None = None) -> tuple[int, bool]:
    """(compaction point, configured_by_okuro)."""
    if provider == "claude-code":
        configured_at = _env_int(CLAUDE_ENV) or CLAUDE_COMPACT_AT
        point, configured = configured_at, True
        if window:
            point = min(point, window)
            configured = window > configured_at
    elif provider == "antigravity":
        env = _env_int(AGY_ENV)
        point, configured = (env, True) if env else (AGY_DEFAULT_COMPACT_AT, False)
    elif provider == "codex":
        point = int((window or CODEX_DEFAULT_WINDOW) * CODEX_COMPACT_FRACTION)
        configured = False
    else:
        return 0, False
    if learned and learned < point * 0.97:
        # The provider compacted earlier than the configured point: the real
        # point is the observed one, and okuro no longer controls it.
        return learned, False
    return point, configured


def lines_for(provider: str, window: int | None = None,
              learned: int | None = None) -> Lines | None:
    point, configured = compaction_point(provider, window, learned)
    if point <= 0:
        return None
    margin = min(SAVE_MARGIN, int(point * SAVE_MARGIN_MAX_SHARE))
    return Lines(
        compact_at=point,
        save_at=point - margin,
        configured=configured,
        # Codex: never (owner D1). Claude: only at a point okuro configured,
        # because only then is a compaction there known to be PROACTIVE.
        gate=(provider == "claude-code" and configured),
    )
