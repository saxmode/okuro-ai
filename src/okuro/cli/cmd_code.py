# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: `okuro code` — an interactive terminal REPL that drives an
#          okuro-served local model as a coding agent over a working dir,
#          keeping the conversation across human turns. Orchestration + I/O
#          only: the agent loop, the tools and the dir-confinement all come
#          from okuro.bridge.coding_agent.CodingSession (Phase 2, increment 2).
# index: imports | helpers (gateway/workdir/git) | render | run_repl | code cmd
# AGENT_HEADER_END -->
"""`okuro code` — interactive coding REPL on the okuro coding-agent core.

This module is deliberately thin. All the hard parts — the model/tool loop,
the three code tools (bash / read_file / write_file), and the DIR-SCOPED
confinement — live in :class:`okuro.bridge.coding_agent.CodingSession`. Here we
only read instructions, drive one :meth:`CodingSession.step` per instruction,
and print what the model did. The loop is factored out of the click command
into :func:`run_repl` so it can be unit-tested with an injected reader/writer
and a scripted gateway client — no TTY, no real model, no GPU.

REMAINING INCREMENTS (in coding_agent.py's docstring): a web "Code" tab over
the same session, a hardened container sandbox, and streaming output.
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path
from typing import Callable, Optional

import click

from okuro.bridge.coding_agent import DEFAULT_MAX_TURNS

_HELP = (
    "commands:\n"
    "  <text>    give the agent an instruction (keeps the conversation)\n"
    "  /diff     git diff of the working dir\n"
    "  /reset    clear the conversation history (keeps files on disk)\n"
    "  /help     show this help\n"
    "  exit      quit (Ctrl-D also quits)"
)

_STEP_RESULT_CAP = 600
_CLOSING_TEXT_CAP = 400


# ---------------------------------------------------------------------------
# helpers — gateway url, default workdir, git
# ---------------------------------------------------------------------------


def _gateway_url(spec: str) -> str:
    """Accept ``host:port`` (default) or a full URL; return a URL with scheme."""
    spec = (spec or "").strip()
    if "://" in spec:
        return spec
    return f"http://{spec}"


def default_workdir() -> str:
    """A fresh throwaway sandbox under ``~/.okuro-code-red/sessions/<ts>``."""
    ts = time.strftime("%Y%m%d-%H%M%S")
    return str(Path.home() / ".okuro-code-red" / "sessions" / ts)


def _git(root: Path, *args: str) -> tuple[str, int]:
    try:
        p = subprocess.run(["git", "-C", str(root), *args],
                           capture_output=True, text=True, timeout=15)
        return (p.stdout or "") + (p.stderr or ""), p.returncode
    except Exception as e:  # pragma: no cover - defensive
        return f"(git error: {e})", 1


def _is_git_repo(root: Path) -> bool:
    _, code = _git(root, "rev-parse", "--is-inside-work-tree")
    return code == 0


def git_diff(root: Path) -> str:
    """Full ``git diff`` of the workdir for ``/diff`` (friendly note if no repo)."""
    if not _is_git_repo(root):
        return ("(not a git repository — no diff. Point --dir at a repo, or run "
                "`git init` in the sandbox, for /diff to show changes.)")
    out, _ = _git(root, "diff")
    return out.strip() or "(no changes)"


def _git_diff_stat(root: Path) -> str:
    """A short per-step diffstat, or '' when the workdir is not a git repo."""
    if not _is_git_repo(root):
        return ""
    out, _ = _git(root, "diff", "--stat")
    return out.strip()


def _cap(text: str, n: int) -> str:
    text = text or ""
    return text if len(text) <= n else text[:n] + "\n    ...[truncated]"


def _indent(text: str, prefix: str = "    ") -> str:
    return "\n".join(prefix + ln for ln in (text or "").splitlines())


# ---------------------------------------------------------------------------
# render one step
# ---------------------------------------------------------------------------


def render_step(res: dict, session) -> str:
    """Turn a :meth:`CodingSession.step` result into what the user sees:
    the tool calls applied (files touched, bash output), the model's closing
    words, a short diff, and a one-line footer."""
    lines: list[str] = []
    tcs = res.get("tool_calls", [])
    trs = res.get("tool_results", [])
    for i, tc in enumerate(tcs):
        name = tc.get("name", "")
        args = tc.get("args", {}) or {}
        result = trs[i]["result"] if i < len(trs) else ""
        if name == "bash":
            lines.append(f"  $ {args.get('command', '')}")
            out = (result or "").strip()
            if out:
                lines.append(_indent(_cap(out, _STEP_RESULT_CAP)))
        elif name == "write_file":
            lines.append(f"  ~ wrote {args.get('path', '?')}")
        elif name == "read_file":
            lines.append(f"  . read {args.get('path', '?')}")
        else:
            lines.append(f"  ? {name} {args}")

    # The model's closing words (when it stopped without a tool call).
    final = session.messages[-1] if session.messages else {}
    if final.get("role") == "assistant" and (final.get("content") or "").strip():
        txt = final["content"].strip()
        if txt != "TASK_COMPLETE":
            lines.append(f"  model: {_cap(txt, _CLOSING_TEXT_CAP)}")

    touched = sorted({
        tc["args"]["path"] for tc in tcs
        if tc.get("name") == "write_file" and (tc.get("args") or {}).get("path")
    })
    if touched:
        lines.append(f"  files touched: {', '.join(touched)}")

    stat = _git_diff_stat(session.root)
    if stat:
        lines.append(_indent(stat))

    tok = res.get("tokens", {}) or {}
    lines.append(
        f"  [stop: {res.get('stop_reason')} · turns: {res.get('turns')} · "
        f"tok: {tok.get('total', 0)} · {res.get('wall_time_s')}s]"
    )
    return "\n".join(lines)


def banner(session) -> str:
    return (
        f"okuro code — model {session.model}\n"
        f"workdir: {session.root}  (tools confined here; bash runs as you)\n"
        "type an instruction, or /help. exit or Ctrl-D to quit.\n"
    )


# ---------------------------------------------------------------------------
# the REPL (decoupled from stdin/stdout for tests)
# ---------------------------------------------------------------------------


def run_repl(
    session,
    *,
    reader: Optional[Callable[[], str]] = None,
    writer: Optional[Callable[[str], None]] = None,
) -> None:
    """The interactive loop over a :class:`CodingSession`.

    ``reader()`` returns the next instruction line and raises ``EOFError`` to
    quit (Ctrl-D); ``writer(text)`` emits a line. Both default to stdin/stdout
    but are injected in tests so the loop runs without a TTY or a real model.
    """
    reader = reader or (lambda: input("okuro code> "))
    writer = writer or click.echo

    writer(banner(session))
    while True:
        try:
            line = reader()
        except (EOFError, KeyboardInterrupt):
            writer("bye.")
            return
        if line is None:  # a reader may signal end with None instead of EOFError
            writer("bye.")
            return

        cmd = line.strip()
        if not cmd:
            continue
        low = cmd.lower()

        if low in ("exit", "quit", "/exit", "/quit"):
            writer("bye.")
            return
        if low in ("/help", "help", "?"):
            writer(_HELP)
            continue
        if low == "/reset":
            session.reset()
            writer("history cleared.")
            continue
        if low == "/diff":
            writer(git_diff(session.root))
            continue

        # A real instruction: run the agent loop, keep the conversation.
        try:
            res = session.step(cmd)
        except Exception as e:  # a gateway/transport failure must not kill the REPL
            writer(f"  [error: {type(e).__name__}: {e}]")
            continue
        writer(render_step(res, session))


# ---------------------------------------------------------------------------
# the command
# ---------------------------------------------------------------------------


@click.command("code")
@click.option("--model", required=True,
              help="Gateway bundle id or tier to drive (e.g. a text.* id, or 'standard').")
@click.option("--dir", "workdir", default=None, type=click.Path(file_okay=False),
              help="Working dir the agent is confined to. "
                   "Default: a fresh sandbox under ~/.okuro-code-red/sessions/<ts>.")
@click.option("--max-tokens", "max_tokens", default=8192, show_default=True, type=int,
              help="Max tokens per model reply.")
@click.option("--gateway", default="127.0.0.1:13337", show_default=True,
              help="okuro local gateway host:port (or a full URL).")
@click.option("--max-turns", "max_turns", default=DEFAULT_MAX_TURNS, show_default=True, type=int,
              help="Agent tool-loop turns per instruction before it pauses for you.")
def code(model, workdir, max_tokens, gateway, max_turns):
    """Interactive coding REPL driven by an okuro-served local model.

    Reads an instruction, runs the agent loop (bash / read_file / write_file,
    all confined to --dir) applying what the model does, and returns to the
    prompt KEEPING the full conversation so the next instruction has context.

    Slash commands: /diff (git diff of the workdir) · /reset (clear history) ·
    /help. exit or Ctrl-D quits.

    The sandbox is DIR-SCOPED only: file tools refuse paths outside --dir, but
    bash runs as you. Point --dir at a throwaway directory.
    """
    from okuro.bridge.coding_agent import CodingSession

    workdir = workdir or default_workdir()
    session = CodingSession(
        model=model,
        workdir=workdir,
        gateway=_gateway_url(gateway),
        max_tokens=max_tokens,
        max_turns=max_turns,
    )
    run_repl(session)
