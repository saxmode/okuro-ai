# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The okuro-native CODING agent loop — an OpenAI tool-calling loop
#          over okuro's local gateway with file + shell tools confined to a
#          single working directory. Groundwork for the `local-agentic` bridge
#          provider (the parked tm-agent vision). Productises the proven
#          okuro-code-red trial_driver.py: tiny system prompt + 3 code tools,
#          a turn budget, an objective check, a transcript dict. Importable
#          (run_coding_agent) and exposed as the MCP tool coding_agent_run.
# index:
#   constants / SYSTEM_PROMPT / TOOLS
#   class Sandbox          — path + cwd confinement
#   def dispatch           — tool name -> Sandbox method
#   def run_check          — objective pass/fail by exit code
#   async def _drive         — the shared model/tool loop over a message list
#   async def run_coding_loop
#   def run_coding_agent   — sync entry point, returns a transcript dict
#   class CodingSession    — persistent interactive conversation (okuro code)
# AGENT_HEADER_END -->
"""The okuro-native coding agent core.

WHY THIS EXISTS. ``bridge/local_agent.py`` is okuro's agent loop over
*okuro's own tools* (memory, codebase, web search) — it has no file or shell
access and is not a coder. This module is the missing CODING loop: the same
gateway, but the tool set is ``[bash, read_file, write_file]`` executed
strictly inside a given working directory, and the system prompt is tiny — the
one thing that let Devstral-abl drive where Claude Code's ~11k-token payload
stalled it (measured in okuro-code-red).

It reuses :class:`okuro.bridge.local_agent.GatewayClient` (the proven,
test-injectable OpenAI client against ``127.0.0.1:13337``) rather than a second
HTTP client, so the SSE parsing and tool-call assembly are shared, not forked.

TWO ENTRY POINTS, ONE LOOP.
  - :func:`run_coding_agent` — one task in, a transcript dict out (Phase 2,
    increment 1); the non-interactive, objectively-checked core.
  - :class:`CodingSession` — a persistent, interactive conversation the user
    drives turn by turn (Phase 2, increment 2); it keeps the full message
    history across human instructions. Its first consumer is the ``okuro code``
    CLI.
Both share one private loop (:func:`_drive`) — the loop is factored, not forked.

CONFINEMENT is DIR-SCOPED for both: read_file/write_file refuse paths outside
the workdir, and bash runs with cwd=workdir and HOME=workdir — it is NOT an OS
sandbox. bash still runs as the invoking user and can reach outside the dir.
Run it only against a THROWAWAY workdir.

REMAINING INCREMENTS (noted, not built here):
  - the okuro web "Code" surface (a browser tab over :class:`CodingSession`);
  - a hardened sandbox (container, no-network, non-root) for untrusted /
    uncensored models;
  - streaming output (token + tool deltas) for both the CLI and the web tab;
  - registration as the `local-agentic` bridge provider proper (routing table,
    streaming adapter) — this module is its engine.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Optional

from okuro.bridge.local_agent import GatewayClient

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: The whole hypothesis in one short instruction: a tiny system prompt + three
#: code tools lets a local model drive where a huge agent payload stalls it.
#: Do NOT grow this without re-measuring the Devstral case (okuro-code-red).
SYSTEM_PROMPT = (
    "You are a coding agent working inside a sandbox directory.\n"
    "Complete the user's task by inspecting and editing files there.\n"
    "Tools: bash (run one shell command), read_file (read a file), "
    "write_file (overwrite a file).\n"
    "Work only inside the sandbox. After you change code, verify it by running it.\n"
    "When the task is done and verified, reply with the single line TASK_COMPLETE "
    "and make no further tool call."
)

#: OpenAI function-tool schemas for the three code tools.
TOOLS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "bash",
            "description": "Run one shell command in the sandbox directory and "
                           "return its stdout, stderr and exit code.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "The shell command to run."}
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a file inside the sandbox and return its contents.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string",
                             "description": "Path to the file, relative to the sandbox."}
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Overwrite (or create) a file inside the sandbox with the given content.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string",
                             "description": "Path to the file, relative to the sandbox."},
                    "content": {"type": "string", "description": "The full new file content."},
                },
                "required": ["path", "content"],
            },
        },
    },
]

#: CPU-politeness prefix for everything the agent's bash tool runs (owner rule:
#: nice -n 19 ionice -c3 so an agent run never starves the host).
NICE_PREFIX = ["nice", "-n", "19", "ionice", "-c3"]

DEFAULT_MAX_TURNS = 24
HARD_MAX_TURNS = 100
_BASH_OUT_CAP = 8000
_BASH_ERR_CAP = 4000
_TOOL_RESULT_CAP = 16000


# ---------------------------------------------------------------------------
# Sandbox — confines every tool to one workdir
# ---------------------------------------------------------------------------


class Sandbox:
    """Confines file tools to a single workdir. Path escapes are REFUSED
    (returned as an error string), not raised — the model reads the refusal
    and corrects itself.

    NOTE: ``bash`` is confined by ``cwd`` and ``HOME`` only, not by an OS
    boundary. A hardened sandbox (container, no-network, non-root) is a later
    increment; until then, point this at a throwaway directory.
    """

    def __init__(self, root: Path):
        self.root = root.resolve()

    def _resolve(self, path: str) -> Optional[Path]:
        p = Path(path)
        if not p.is_absolute():
            p = self.root / p
        rp = p.resolve()
        if rp == self.root or str(rp).startswith(str(self.root) + os.sep):
            return rp
        return None

    def read_file(self, path: str) -> str:
        rp = self._resolve(path)
        if rp is None:
            return f"ERROR: path '{path}' is outside the sandbox — refused."
        if not rp.exists():
            return f"ERROR: file '{path}' does not exist."
        try:
            return rp.read_text(errors="replace")
        except Exception as e:  # pragma: no cover - defensive
            return f"ERROR: could not read '{path}': {e}"

    def write_file(self, path: str, content: str) -> str:
        rp = self._resolve(path)
        if rp is None:
            return f"ERROR: path '{path}' is outside the sandbox — refused."
        try:
            rp.parent.mkdir(parents=True, exist_ok=True)
            rp.write_text(content)
            return f"OK: wrote {len(content)} bytes to '{path}'."
        except Exception as e:  # pragma: no cover - defensive
            return f"ERROR: could not write '{path}': {e}"

    def run(self, command: str, timeout: int = 60) -> tuple[str, str, int]:
        """Run one command in the workdir; return ``(stdout, stderr, exit_code)``.

        A timeout or a launch failure is reported as a non-zero exit with the
        reason on stderr — never an exception, so a check and a tool call both
        get a clean verdict.
        """
        try:
            proc = subprocess.run(
                NICE_PREFIX + ["bash", "-c", command],
                cwd=str(self.root),
                capture_output=True,
                text=True,
                timeout=timeout,
                env={
                    "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                    "HOME": str(self.root),
                    "LANG": "C.UTF-8",
                },
            )
            return proc.stdout or "", proc.stderr or "", proc.returncode
        except subprocess.TimeoutExpired:
            return "", f"command timed out after {timeout}s.", 124
        except Exception as e:  # pragma: no cover - defensive
            return "", f"command failed to run: {e}", 127

    def bash(self, command: str, timeout: int = 60) -> str:
        out, err, code = self.run(command, timeout=timeout)
        if len(out) > _BASH_OUT_CAP:
            out = out[:_BASH_OUT_CAP] + "\n...[truncated]"
        if len(err) > _BASH_ERR_CAP:
            err = err[:_BASH_ERR_CAP] + "\n...[truncated]"
        return f"{out}\n{err}\n[exit {code}]".strip()


def dispatch(sbx: Sandbox, name: str, args: dict, *, bash_timeout: int = 60) -> str:
    if name == "bash":
        return sbx.bash(args.get("command", ""), timeout=bash_timeout)
    if name == "read_file":
        return sbx.read_file(args.get("path", ""))
    if name == "write_file":
        return sbx.write_file(args.get("path", ""), args.get("content", ""))
    return f"ERROR: unknown tool '{name}'."


def run_check(sbx: Sandbox, check_cmd: Optional[str], *, timeout: int = 120) -> Optional[dict]:
    """Objective pass/fail, independent of what the model claims.

    ``passed`` is the command's EXIT CODE being 0 — generic, no magic string.
    Returns ``None`` when no check was given (``passed`` then stays unknown).
    """
    if not check_cmd:
        return None
    out, err, code = sbx.run(check_cmd, timeout=timeout)
    tail = f"{out}\n{err}".strip()
    return {"cmd": check_cmd, "exit_code": code, "passed": code == 0, "output": tail[-1500:]}


# ---------------------------------------------------------------------------
# The loop
# ---------------------------------------------------------------------------


async def _drive(
    *,
    client: Any,
    model: str,
    sbx: Sandbox,
    messages: list[dict],
    max_turns: int,
    check_cmd: Optional[str],
    temperature: float,
    bash_timeout: int,
    max_tokens: int,
    turn_base: int = 0,
) -> dict:
    """The shared model/tool loop. Drive the gateway over ``sbx``, mutating
    ``messages`` in place, until the model stops, the turn budget is spent, or
    the gateway errors.

    ``client`` is any object with an async ``chat(payload)`` returning a
    ``Completion`` (the real :class:`GatewayClient`, or a scripted fake in
    tests). Turn numbers continue from ``turn_base`` so an interactive
    :class:`CodingSession` keeps one rising count across human instructions.

    Returns a per-run dict: ``turns`` (the last turn number reached),
    ``stop_reason``, ``turn_first_pass``, ``tokens`` and ``tool_calls``
    (``{turn, name, args}``), plus ``tool_results`` (``{turn, name, result}`` —
    the capped tool output, for a caller that wants to show what happened).
    """
    tokens = {"prompt": 0, "completion": 0, "total": 0}
    tool_calls_log: list[dict] = []
    tool_results: list[dict] = []
    turn_first_pass: Optional[int] = None
    stop_reason = "max_turns"
    turn = turn_base
    for i in range(1, max_turns + 1):
        turn = turn_base + i
        payload = {
            "model": model,
            "messages": messages,
            "tools": TOOLS,
            "tool_choice": "auto",
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        try:
            comp = await client.chat(payload)
        except Exception as e:  # LocalInferenceUnavailable, RuntimeError, transport
            stop_reason = f"{type(e).__name__}@turn{turn}: {e}"
            break

        usage = comp.usage or {}
        tokens["prompt"] += int(usage.get("prompt_tokens", 0) or 0)
        tokens["completion"] += int(usage.get("completion_tokens", 0) or 0)
        tokens["total"] += int(
            usage.get("total_tokens",
                      (usage.get("prompt_tokens", 0) or 0) + (usage.get("completion_tokens", 0) or 0))
            or 0)

        calls = list(comp.tool_calls or [])

        if not calls:
            content = comp.text or ""
            messages.append({"role": "assistant", "content": content})
            stop_reason = "task_complete" if "TASK_COMPLETE" in content else "model_stopped"
            break

        # Append the assistant message in OpenAI shape so the next request is
        # well-formed (content may be empty when the model only called tools).
        messages.append({
            "role": "assistant",
            "content": comp.text or "",
            "tool_calls": [
                {"id": tc["id"], "type": "function",
                 "function": {"name": tc["name"], "arguments": tc["arguments"]}}
                for tc in calls
            ],
        })

        for tc in calls:
            name = tc.get("name", "")
            raw_args = tc.get("arguments") or "{}"
            try:
                call_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except Exception:
                call_args = {}
            result = dispatch(sbx, name, call_args, bash_timeout=bash_timeout)
            tool_calls_log.append({"turn": turn, "name": name, "args": call_args})
            tool_results.append({"turn": turn, "name": name, "result": result[:_TOOL_RESULT_CAP]})
            messages.append({
                "role": "tool",
                "tool_call_id": tc.get("id", f"call_{turn}"),
                "content": result[:_TOOL_RESULT_CAP],
            })

        # Observe-only: record the first turn at which the objective check passes.
        if check_cmd and turn_first_pass is None:
            chk = run_check(sbx, check_cmd)
            if chk and chk["passed"]:
                turn_first_pass = turn

    return {
        "turns": turn,
        "stop_reason": stop_reason,
        "turn_first_pass": turn_first_pass,
        "tokens": tokens,
        "tool_calls": tool_calls_log,
        "tool_results": tool_results,
    }


async def run_coding_loop(
    *,
    client: Any,
    model: str,
    sbx: Sandbox,
    task: str,
    max_turns: int,
    check_cmd: Optional[str],
    temperature: float,
    system_prompt: str,
    bash_timeout: int,
    max_tokens: int,
) -> dict:
    """Run one task to completion over ``sbx`` and return the transcript dict.

    A thin wrapper over :func:`_drive` that owns the system+user seed and the
    transcript metadata; the loop itself is shared with :class:`CodingSession`.
    """
    messages: list[dict] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": task},
    ]
    transcript: dict = {
        "driver": "coding_agent",
        "model": model,
        "task": task,
        "workdir": str(sbx.root),
        "system_prompt_chars": len(system_prompt),
        "max_turns": max_turns,
        "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }

    t0 = time.time()
    res = await _drive(
        client=client, model=model, sbx=sbx, messages=messages,
        max_turns=max_turns, check_cmd=check_cmd, temperature=temperature,
        bash_timeout=bash_timeout, max_tokens=max_tokens,
    )
    transcript["turns"] = res["turns"]
    transcript["tokens"] = res["tokens"]
    transcript["tool_calls"] = res["tool_calls"]
    transcript["tool_results"] = res["tool_results"]
    transcript["turn_first_pass"] = res["turn_first_pass"]
    transcript["stop_reason"] = res["stop_reason"]
    transcript["wall_time_s"] = round(time.time() - t0, 2)
    transcript["ended"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")

    # Final objective verdict, independent of the model's own claims.
    final = run_check(sbx, check_cmd)
    transcript["check"] = final
    if final is None:
        transcript["passed"] = None  # no check given — pass/fail is unknown
    else:
        transcript["passed"] = bool(final["passed"])
        if transcript["turn_first_pass"] is None and final["passed"]:
            transcript["turn_first_pass"] = transcript["turns"]

    transcript["messages"] = messages
    return transcript


# ---------------------------------------------------------------------------
# Sync entry point
# ---------------------------------------------------------------------------


def run_coding_agent(
    *,
    model: str,
    workdir: str,
    task: str,
    max_turns: int = DEFAULT_MAX_TURNS,
    check_cmd: Optional[str] = None,
    seed: Optional[list[str]] = None,
    fresh: bool = False,
    temperature: float = 0.2,
    system_prompt: Optional[str] = None,
    bash_timeout: int = 60,
    max_tokens: int = 2048,
    gateway: Optional[str] = None,
    req_timeout: float = 600.0,
    client: Any = None,
    sandbox_factory: Callable[[Path], Sandbox] = Sandbox,
) -> dict:
    """Run the coding agent once over ``workdir`` and return a transcript dict.

    Parameters
    ----------
    model        gateway bundle id or tier (e.g. a ``text.*`` id, or ``standard``).
    workdir      the sandbox directory; created if missing. Point at a THROWAWAY dir.
    task         the instruction given to the model.
    max_turns    model calls before the loop stops (capped at ``HARD_MAX_TURNS``).
    check_cmd    optional shell command whose exit code 0 marks objective success;
                 run in the workdir at the end, and after each turn to record
                 ``turn_first_pass``. ``passed`` is ``None`` when it is omitted.
    seed         files copied flat into the workdir before the run.
    fresh        wipe ``workdir`` before seeding.
    client       injection seam (tests, or a caller holding a gateway client);
                 defaults to a :class:`GatewayClient` on okuro's loopback gateway.
    sandbox_factory
                 builds the :class:`Sandbox` over ``workdir``; defaults to the
                 dir-scoped ``Sandbox``. The bench injects an OS-isolated
                 subclass (bwrap / docker) here. Default keeps every existing
                 caller identical.

    The returned dict carries: ``turns``, ``tokens`` (prompt/completion/total),
    ``tool_calls``, ``wall_time_s``, ``stop_reason`` and ``passed`` — plus
    ``check``, ``turn_first_pass``, ``messages`` and run metadata.
    """
    import asyncio

    work = Path(workdir)
    if fresh and work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)
    for f in seed or []:
        src = Path(f)
        shutil.copy2(src, work / src.name)
    sbx = sandbox_factory(work)

    max_turns = max(1, min(HARD_MAX_TURNS, int(max_turns or DEFAULT_MAX_TURNS)))
    client = client or GatewayClient(gateway, timeout_s=float(req_timeout))

    return asyncio.run(run_coding_loop(
        client=client,
        model=model,
        sbx=sbx,
        task=task,
        max_turns=max_turns,
        check_cmd=check_cmd,
        temperature=temperature,
        system_prompt=(system_prompt or SYSTEM_PROMPT),
        bash_timeout=bash_timeout,
        max_tokens=max_tokens,
    ))


# ---------------------------------------------------------------------------
# Interactive session (Phase 2, increment 2)
# ---------------------------------------------------------------------------


class CodingSession:
    """A persistent, interactive coding conversation over one sandbox.

    Where :func:`run_coding_agent` runs one task to completion and forgets it, a
    ``CodingSession`` keeps the full message history across human turns: call
    :meth:`step` with each new instruction and the model sees the whole prior
    conversation — its own replies and every tool result — before it. This is
    the interactive-mode increment; its first consumer is the ``okuro code``
    CLI, the web "Code" surface will be the second. The loop, tools and
    confinement are exactly those of the one-shot core (shared :func:`_drive`).

    Confinement is DIR-SCOPED (see the module docstring): point it at a
    THROWAWAY directory.
    """

    def __init__(
        self,
        *,
        model: str,
        workdir: str,
        client: Any = None,
        gateway: Optional[str] = None,
        system_prompt: Optional[str] = None,
        temperature: float = 0.2,
        bash_timeout: int = 60,
        max_tokens: int = 2048,
        max_turns: int = DEFAULT_MAX_TURNS,
        req_timeout: float = 600.0,
    ) -> None:
        self.model = model
        self.root = Path(workdir).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.sbx = Sandbox(self.root)
        self.client = client or GatewayClient(gateway, timeout_s=float(req_timeout))
        self.system_prompt = system_prompt or SYSTEM_PROMPT
        self.temperature = temperature
        self.bash_timeout = bash_timeout
        self.max_tokens = max_tokens
        self.max_turns = max(1, min(HARD_MAX_TURNS, int(max_turns or DEFAULT_MAX_TURNS)))
        self.turn_count = 0   # cumulative model turns across every step
        self.step_count = 0   # human instructions handled so far
        self.messages: list[dict] = [{"role": "system", "content": self.system_prompt}]

    def reset(self) -> None:
        """Clear the conversation (``/reset``). The sandbox on disk is kept —
        only the message history and counters are reset."""
        self.messages = [{"role": "system", "content": self.system_prompt}]
        self.turn_count = 0
        self.step_count = 0

    async def astep(self, instruction: str, *, check_cmd: Optional[str] = None) -> dict:
        """Run one human instruction against the persistent history.

        Returns a per-step summary dict: ``turns`` (model turns THIS step),
        ``stop_reason``, ``tool_calls`` + ``tool_results`` (what the model did
        this step), ``tokens`` (this step), ``wall_time_s``, ``check`` and
        ``passed``. The history itself is retained on the instance for the next
        step.
        """
        self.messages.append({"role": "user", "content": instruction})
        t0 = time.time()
        res = await _drive(
            client=self.client, model=self.model, sbx=self.sbx,
            messages=self.messages, max_turns=self.max_turns, check_cmd=check_cmd,
            temperature=self.temperature, bash_timeout=self.bash_timeout,
            max_tokens=self.max_tokens, turn_base=self.turn_count,
        )
        this_turns = res["turns"] - self.turn_count
        self.turn_count = res["turns"]
        self.step_count += 1
        final = run_check(self.sbx, check_cmd)
        res["turns"] = this_turns
        res["wall_time_s"] = round(time.time() - t0, 2)
        res["check"] = final
        res["passed"] = None if final is None else bool(final["passed"])
        return res

    def step(self, instruction: str, *, check_cmd: Optional[str] = None) -> dict:
        """Synchronous wrapper around :meth:`astep` (what the CLI calls)."""
        import asyncio

        return asyncio.run(self.astep(instruction, check_cmd=check_cmd))


__all__ = [
    "SYSTEM_PROMPT", "TOOLS", "NICE_PREFIX", "DEFAULT_MAX_TURNS", "HARD_MAX_TURNS",
    "Sandbox", "dispatch", "run_check", "run_coding_loop", "run_coding_agent",
    "CodingSession",
]
