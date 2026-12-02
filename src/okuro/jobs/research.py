# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The `research` job kind (O6). A headless agent research step run
#          as a durable job — no 1200 s subtask cap: its own wall budget
#          (args.wall_s). The command is the dispatcher's own: config.
#          get_cli_command_parts + dispatcher.build_cli_command, the env from
#          dispatcher._build_subagent_env, executed by dispatcher.execute_command
#          (env strip, process group kill at the wall budget, stderr drain).
#          Nothing here hand-rolls a `claude -p` line. Result: the artifact id
#          the agent wrote (its ARTIFACT_ID line, verified in the brain).
# index: WALL_DEFAULT_S / WALL_MAX_S | validate | research_prompt | research_command |
#        artifact_id_from | run
# AGENT_HEADER_END -->
"""Research job.

args::

    {"prompt": "Research ...",       # required
     "wall_s": 3600?,                # own wall budget (60 .. WALL_MAX_S)
     "tier": "standard"?,            # the dispatcher's tier (fast|standard|strategic|critical)
     "cli": "claude"?,               # default: the orchestrator's cli_default
     "effort": "high"?,              # mapped through the provider's effort_map
     "role": "researcher"?,          # OKURO_SUBTASK_ROLE for the agent's gate
     "task_id": "...", "subtask_id": "...", "cwd": "..."}
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable, Optional

WALL_DEFAULT_S = 3600
#: one research step never holds a unit longer than this
WALL_MAX_S = 6 * 3600
#: the line the agent ends with — how the job learns which artifact it wrote
ARTIFACT_LINE = "ARTIFACT_ID:"
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def validate(args: dict) -> None:
    if not str(args.get("prompt") or "").strip():
        raise ValueError("research needs args.prompt")
    w = args.get("wall_s", WALL_DEFAULT_S)
    if not isinstance(w, (int, float)) or isinstance(w, bool) or not 60 <= w <= WALL_MAX_S:
        raise ValueError(f"args.wall_s is 60..{WALL_MAX_S} seconds")


def research_prompt(prompt: str) -> str:
    """The step's prompt plus the one closing rule the job parses."""
    return (f"{prompt.rstrip()}\n\n"
            "Write your deliverable with artifact_write(kind=\"report\", ...). "
            f"End your final reply with one line: {ARTIFACT_LINE} <the artifact id>")


def _config(config=None):
    if config is not None:
        return config
    from okuro.orchestrator.config import load_config

    return load_config()


def research_command(args: dict, config=None) -> tuple[list[str], str, str]:
    """``(argv, cli, model)`` — the exact command the dispatcher builds for a
    subagent of this tier (dispatch_position's path)."""
    from okuro.orchestrator.config import get_cli_command_parts, get_cli_effort_parts
    from okuro.orchestrator.dispatcher import build_cli_command

    cfg = _config(config)
    cli = args.get("cli") or cfg.cli_default
    binary, flags, model = get_cli_command_parts(cli, args.get("tier") or "standard", cfg)
    flags = list(flags)
    if args.get("effort"):
        flags += get_cli_effort_parts(cli, args["effort"], cfg)
    model_flag = cfg.cli_tools[cli].model_flag
    return build_cli_command(binary, flags, model_flag, model, research_prompt(args["prompt"])), cli, model


def artifact_id_from(output: str) -> Optional[str]:
    """The id after the last ARTIFACT_ID line; else the last uuid in the output."""
    found = None
    for line in (output or "").splitlines():
        if ARTIFACT_LINE in line:
            m = _UUID.search(line.split(ARTIFACT_LINE, 1)[1])
            if m:
                found = m.group(0)
    if found:
        return found
    ids = _UUID.findall(output or "")
    return ids[-1] if ids else None


def _artifact_exists(aid: str) -> bool:
    from okuro.sense.artifacts import artifact_get

    return bool(artifact_get(aid, include_body=False))


def run(args: dict, *, job_id: str = "", config=None,
        execute_fn: Optional[Callable[..., dict]] = None,
        env_fn: Optional[Callable[..., dict]] = None,
        exists_fn: Optional[Callable[[str], bool]] = None) -> tuple[int, dict]:
    """Inside the unit. ``(exit code, result)``."""
    from okuro.jobs.failure import PERMANENT, TRANSIENT, failed
    from okuro.jobs.kinds import EXIT_NO_RESULT, EXIT_WALL

    cfg = _config(config)
    try:
        cmd, cli, model = research_command(args, cfg)
    except (KeyError, ValueError) as exc:
        # the args name a CLI this okuro has no command for: the same args
        # fail the same way on every retry
        why = f"no CLI named {args.get('cli')!r} is configured for research ({exc})"
        return 1, {"error": why, "summary": f"research failed: {why}",
                   **failed(PERMANENT, "invalid_args", f"the job's arguments are invalid — {why}")}
    wall = int(args.get("wall_s", WALL_DEFAULT_S))
    role = args.get("role") or "researcher"
    from okuro.jobs.activity import job_task, task_activity_path

    task_id, subtask_id = job_task(args)
    if env_fn is None:
        from okuro.orchestrator.dispatcher import _build_subagent_env as env_fn
    extra_env = env_fn(role, None, cfg, task_id=task_id, subtask_id=subtask_id)
    if execute_fn is None:
        from okuro.orchestrator.dispatcher import execute_command as execute_fn
    cwd = Path(args.get("cwd") or _workdir(job_id))
    cwd.mkdir(parents=True, exist_ok=True)
    # Started for a task: the agent's activity goes into the TASK's stream,
    # tagged with its subtask — exactly what a dispatched subagent writes.
    # Without a task (or a task dir) it stays in the job's own workdir.
    activity = task_activity_path(task_id, getattr(cfg, "tasks_dir", None)) if task_id else None
    kw = {"activity_path": activity} if activity is not None else {}
    res = execute_fn(cmd, cwd, wall, extra_env=extra_env,
                     subtask_id=(subtask_id or None) if activity is not None else None,
                     role=role, provider=cli, **kw) or {}
    out = {"cli": cli, "model": model, "wall_s": wall, "duration_s": round(res.get("duration") or 0, 1),
           "cwd": str(cwd)}
    print((res.get("output") or "")[-4000:], flush=True)        # the unit log keeps the tail
    # every ending typed where it is known (okuro.jobs.failure): the
    # dispatcher's own verdict, never the text of the agent's transcript
    err = str(res.get("error") or "")
    if err.startswith("Timed out"):
        out.update(error=err, summary=f"wall budget {wall}s ran out",
                   **failed(TRANSIENT, "wall_budget",
                            f"the research ran out of its {wall} s wall budget"))
        return EXIT_WALL, out
    if not res.get("success"):
        out.update(error=err or "the agent exited non-zero",
                   summary=f"research agent failed: {err or 'non-zero exit'}")
        if res.get("auth_failure"):
            from okuro.orchestrator.unattended_auth import REASON_CLI_LOGIN

            out.update(failed(PERMANENT, "auth", REASON_CLI_LOGIN))
        elif err.startswith("Binary not found"):
            out.update(failed(PERMANENT, "not_runnable",
                              f"the research CLI cannot run here — {err}"))
        else:
            out.update(failed(TRANSIENT, "agent_failed",
                              f"the research agent failed — {err or 'non-zero exit'}"))
        return 1, out
    aid = artifact_id_from(res.get("output") or "")
    if not aid or not (exists_fn or _artifact_exists)(aid):
        out.update(error=f"no artifact found (parsed {aid!r})",
                   summary="the research agent wrote no artifact",
                   **failed(TRANSIENT, "no_result", "the research agent wrote no artifact"))
        return EXIT_NO_RESULT, out
    out.update(artifact_id=aid, summary=f"research artifact {aid}")
    return 0, out


def _workdir(job_id: str) -> Path:
    from okuro.jobs.store import jobs_dir

    return jobs_dir() / f"{job_id or 'local'}-research"


__all__ = ["ARTIFACT_LINE", "WALL_DEFAULT_S", "WALL_MAX_S", "artifact_id_from", "research_command",
           "research_prompt", "run", "validate"]
