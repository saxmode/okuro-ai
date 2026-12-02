# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Secret hygiene rule 2 at the CLI — a command that would PRINT a
#   secret value refuses to run inside an agent session (Claude Code, Codex,
#   Antigravity, okuro's own task/inline spawns); a human terminal still works.
# index: AGENT_ENV_MARKERS | agent_session_marker | refuse_in_agent_session
# AGENT_HEADER_END -->
"""Agents never see a value (owner rule 98357b4c, model d40558f6).

Whatever an agent's shell prints lands in its transcript, its session file and
the cloud model. ``okuro keys get NAME`` prints the value, so from an agent it
is a leak by construction — refused, pointing at ``okuro secret run``, which
hands the value to the child process instead.

Detection is by environment markers the agent CLIs set on every command they
run (measured 2026-10-14; see each entry). There is deliberately NO bypass
variable: an agent reads the bypass in the refusal and sets it. A human who
needs the value runs the command in their own terminal, which carries none of
these markers.
"""

from __future__ import annotations

import os
import sys
from typing import Mapping, Optional

#: (variable, required value or None for "set and non-empty", who sets it).
AGENT_ENV_MARKERS: tuple[tuple[str, Optional[str], str], ...] = (
    # Claude Code 2.1.x: set in every Bash tool call (measured: CLAUDECODE=1,
    # CLAUDE_CODE_ENTRYPOINT=cli, AI_AGENT=claude-code_<ver>_agent).
    ("CLAUDECODE", None, "Claude Code"),
    ("CLAUDE_CODE_ENTRYPOINT", None, "Claude Code"),
    ("AI_AGENT", None, "agent CLI (generic AI_AGENT convention)"),
    # Codex CLI 0.x on Linux: exported to every shell command it runs
    # (measured 2026-10-14: CODEX_CI, CODEX_THREAD_ID, CODEX_SESSION_ID,
    # CODEX_SANDBOX_NETWORK_DISABLED, CODEX_VERSION).
    ("CODEX_CI", None, "Codex"),
    ("CODEX_THREAD_ID", None, "Codex"),
    ("CODEX_SESSION_ID", None, "Codex"),
    ("CODEX_SANDBOX_NETWORK_DISABLED", None, "Codex"),
    # macOS seatbelt sandbox marker — documented by Codex, not set on Linux.
    ("CODEX_SANDBOX", None, "Codex (macOS)"),
    # Antigravity CLI `agy` (measured 2026-10-14: ANTIGRAVITY_AGENT,
    # ANTIGRAVITY_CONVERSATION_ID, ANTIGRAVITY_TRAJECTORY_ID, ...).
    ("ANTIGRAVITY_AGENT", None, "Antigravity"),
    ("ANTIGRAVITY_CONVERSATION_ID", None, "Antigravity"),
    # Gemini CLI — documented marker, NOT measured here.
    ("GEMINI_CLI", None, "Gemini CLI"),
    # okuro's own spawns: tasks, jobs, subagents, inline sessions.
    ("OKURO_TASK_ID", None, "okuro task"),
    ("OKURO_SUBTASK_ID", None, "okuro subtask"),
    ("OKURO_JOB_TASK_ID", None, "okuro job"),
    ("OKURO_SESSION_TYPE", None, "okuro agent session"),
    ("OKURO_AGENT_NONINTERACTIVE", None, "okuro-spawned agent"),
    ("OKURO_PARENT_SESSION_ID", None, "okuro-spawned agent"),
    ("OKURO_SUBTASK_ROLE", None, "okuro subtask"),
    ("OKURO_INLINE_MCP_URL", None, "okuro inline session"),
)

REFUSAL = (
    "{cmd}: refused — this shell belongs to an agent session ({marker}, {who}).\n"
    "Whatever an agent's shell prints reaches its transcript and the model, so a\n"
    "secret value is never printed here (okuro secret hygiene, rule 2).\n"
    "Use the secret BY NAME instead:\n"
    "    okuro secret run VAR=<name> -- <command>\n"
    "    okuro secret run VAR=<name> --shell '<command using $VAR>'\n"
    "A human who needs the value: run it in your own terminal."
)


def agent_session_marker(env: Optional[Mapping[str, str]] = None) -> Optional[tuple[str, str]]:
    """``(variable, who)`` of the first agent marker in ``env``, else None."""
    env = os.environ if env is None else env
    for var, required, who in AGENT_ENV_MARKERS:
        val = env.get(var)
        if val and (required is None or val == required):
            return var, who
    return None


def refuse_in_agent_session(cmd: str, env: Optional[Mapping[str, str]] = None) -> None:
    """Exit 3 with the refusal when called from an agent session."""
    hit = agent_session_marker(env)
    if hit is None:
        return
    var, who = hit
    print(REFUSAL.format(cmd=cmd, marker=var, who=who), file=sys.stderr)
    raise SystemExit(3)


__all__ = ["AGENT_ENV_MARKERS", "REFUSAL", "agent_session_marker", "refuse_in_agent_session"]
