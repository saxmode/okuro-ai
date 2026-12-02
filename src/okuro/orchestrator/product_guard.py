# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Task processes never write okuro's own code or install — the marker, the protected paths, the spawn wrapper.
# index:
#   constants (TASK / ONBOARDING spawn profiles; HOME_CONFIG_FILES / USER_CONFIG_PATHS = onboarding only)
#   def task_marker
#   def product_roots
#   def protected_paths
#   def product_writable
#   class OkuroStopping / def refuse_new_spawns (no agent spawn once stopping)
#   def guard_argv
#   def caller_marker
#   async def spawn
#   BRIEF_RULE / PLANNER_RULE / CRITIC_RULE / PLATFORM_OPTIONS
#   def proposes_product_change
# AGENT_HEADER_END -->
"""Agents of a task never change okuro's own code or install.

OWNER RULE (2026-10-12, memory 90460cf4): okuro code changes only
through maintainer branches, verified and merged into releases. A run that
needs a platform change files a platform request and parks or narrows.

TRIGGER. 2026-10-12 17:37, task-20261012-104210 subtask 26.3 (Sonnet 5.5,
claude -p --permission-mode bypassPermissions, cwd = the task dir) edited
<checkout>/src/okuro/inference/recipe_graph.py with Edit/Write and ran
``git commit`` in the deployed checkout — commit 38b265ca3 on main. The
post-commit hook deployed it and restarted okuro under the running task.
Nothing in the spawn stopped a write outside the task's own directory.

THE MARKER. A task process is one whose environment carries a variable that
only okuro's dispatcher or job runner sets (:data:`TASK_ENV_MARKERS`):

  OKURO_TASK_ID / OKURO_SUBTASK_ID  dispatcher.py ``_build_subagent_env`` and
                                    bridge/streaming/registry ``_identity_env``
  OKURO_JOB_TASK_ID                 jobs/runner ``launch_argv`` (a job started
                                    for a task)

A maintainer session (Claude Code in <checkout>/worktrees/*, a human
shell, cron) never has them: nothing in okuro writes them into its own
process environment, only into a child's. The marker is a positive signal,
never an absence: "not a task" is not inferred from anything.

THE EFFECT. :func:`guard_argv` puts ``ro_exec.py`` in front of the command,
which mounts :func:`protected_paths` read-only for that process tree and
then execs it (same pid). Provider-agnostic: it wraps argv, so claude, codex,
agy and whatever comes next are covered at the spawn, not by a prompt.
Inside, the read-only mount is also the marker that cannot be unset:
:func:`product_writable` is False there even with the env scrubbed.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Mapping, Optional

logger = logging.getLogger(__name__)

#: Set only by okuro's dispatcher / job runner, only in a child's env.
TASK_ENV_MARKERS: tuple[str, ...] = ("OKURO_TASK_ID", "OKURO_SUBTASK_ID", "OKURO_JOB_TASK_ID")

#: The exec shim. Run as a script by path, never imported by the child.
SHIM = Path(__file__).with_name("ro_exec.py")

#: ``required``: a task process that cannot be confined does not start.
#: Anything else: it starts unconfined with one stderr line (git hooks and the
#: deploy guard still refuse its commits and deploys). Only ever stricter —
#: there is deliberately no value that turns the guard off.
MODE_ENV = "OKURO_PRODUCT_GUARD"

#: Directories under the okuro home that hold okuro CODE or the guards'
#: own configuration, as opposed to the stores a task writes.
HOME_CODE_DIRS: tuple[str, ...] = ("scripts", "guard")

#: The spawn profiles. ``task`` — every orchestrator task, job and bridge
#: spawn: exactly the protected set this guard has always had. ``onboarding``
#: — a model-onboarding agent (Architecture v2 F1, P3b selects it): the same
#: set PLUS :data:`HOME_CONFIG_FILES` and :data:`USER_CONFIG_PATHS`. Owner
#: decision 2026-10-22: only onboarding agents change; his own sessions and
#: every other task stay as they are.
TASK, ONBOARDING = "task", "onboarding"
PROFILES: tuple[str, ...] = (TASK, ONBOARDING)

#: ONBOARDING only. Files under the okuro home that CONFIGURE okuro: its
#: conventions, runtimes and security settings, and the orchestrator's
#: (~/.okuro/config.yaml was mode 664 and writable by every task process).
#: A bound FILE pins its inode: okuro's writers replace config.yaml atomically
#: (daemon/registry.py os.replace), so a task process keeps reading the
#: config as it was when the process started — never a half-written one.
HOME_CONFIG_FILES: tuple[str, ...] = ("config.yaml", "orchestrator/config.yaml")

#: ONBOARDING only. Entries of the user's HOME whose write runs code or
#: instructions in the OWNER's own sessions and services: Claude Code's settings (hooks,
#: permissions, env), memory file, agents / commands / skills / hooks /
#: output styles / plugins, and the user's systemd units.
#: NOT the whole ~/.claude: the agent CLI that runs INSIDE the guard writes
#: there at runtime (.credentials.json on every OAuth refresh, projects/
#: transcripts, session-env, shell-snapshots, history.jsonl — MEASURED
#: 2026-10-22). Read-only, a refresh that cannot be saved can strand a
#: rotated refresh token and log the owner out of every session.
#: ~/.claude.json (user-scope MCP servers) stays writable for the same reason
#: — the CLI rewrites it at every start; the onboarding envelope's
#: ``--tools ""`` is what keeps an agent from writing it.
USER_CONFIG_PATHS: tuple[str, ...] = (
    ".claude/settings.json", ".claude/settings.local.json", ".claude/CLAUDE.md",
    ".claude/agents", ".claude/commands", ".claude/skills", ".claude/hooks",
    ".claude/output-styles", ".claude/plugins",
    ".config/systemd/user",
)


def task_marker(env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """``NAME=value`` of the first task marker in ``env`` (default: this
    process), or None for a maintainer / owner process."""
    env = os.environ if env is None else env
    for name in TASK_ENV_MARKERS:
        value = env.get(name)
        if value:
            return f"{name}={value}"
    return None


def _common_repo_root(root: Path) -> Optional[Path]:
    """The main repo of a git worktree (``.git`` is a file there)."""
    git = root / ".git"
    if not git.is_file():
        return None
    try:
        line = git.read_text().strip()
    except OSError:
        return None
    if not line.startswith("gitdir:"):
        return None
    gitdir = Path(line.split(":", 1)[1].strip())
    if not gitdir.is_absolute():
        gitdir = (root / gitdir).resolve()
    # <repo>/.git/worktrees/<name> -> <repo>
    if gitdir.parent.name == "worktrees" and gitdir.parent.parent.name == ".git":
        return gitdir.parent.parent.parent
    return None


def product_roots(package_dir: Optional[Path] = None) -> list[Path]:
    """The trees that ARE okuro: the source checkout this code runs from
    (with its .git, worktrees, venv and built web dist), its main repo when
    it runs from a worktree, and the venv when it lives outside the checkout.
    For a wheel install, the installed package directory."""
    pkg = Path(package_dir) if package_dir else Path(__file__).resolve().parent.parent
    src = pkg.parent
    if src.name == "src" and (src.parent / "pyproject.toml").is_file():
        roots = [src.parent]
        # A serving tree (okuro.system.serving) has no .git: the checkout it
        # was cut from is okuro too, and the one task writes would hurt.
        from okuro.system.serving import source_checkout

        checkout = source_checkout(src.parent)
        if checkout != src.parent:
            roots.append(checkout)
        main = _common_repo_root(checkout)
        if main is not None and main not in roots:
            roots.append(main)
    else:
        roots = [pkg]
    if sys.prefix != sys.base_prefix:
        roots.append(Path(sys.prefix))
    return roots


def protected_paths(*, package_dir: Optional[Path] = None,
                    home: Optional[Path] = None,
                    user_home: Optional[Path] = None,
                    profile: str = TASK) -> list[str]:
    """Absolute, existing, non-nested paths a task process may not write:
    okuro's code (:func:`product_roots`, :data:`HOME_CODE_DIRS`). The
    ``onboarding`` profile adds okuro's configuration
    (:data:`HOME_CONFIG_FILES`) and the owner's own agent and service
    configuration (:data:`USER_CONFIG_PATHS` under ``user_home``, default the
    user's HOME). A file is bound read-only like a directory; a path that
    does not exist yet is not protected (nothing to bind)."""
    if profile not in PROFILES:
        raise ValueError(f"unknown spawn profile {profile!r} (one of {', '.join(PROFILES)})")
    if home is None:
        from okuro.db.engine import okuro_home

        home = okuro_home()
    home = Path(home).resolve()
    candidates = [r.resolve() for r in product_roots(package_dir)]
    candidates += [home / d for d in HOME_CODE_DIRS]
    if profile == ONBOARDING:
        user_home = Path(user_home if user_home is not None else Path.home())
        candidates += [home / f for f in HOME_CONFIG_FILES]
        candidates += [user_home / p for p in USER_CONFIG_PATHS]
    out: list[Path] = []
    for p in candidates:
        if not p.exists():
            continue
        if p == home or p in home.parents:
            # okuro's home inside its own checkout (a dev layout): making the
            # checkout read-only would take the task's stores with it.
            logger.warning("product_guard: %s contains okuro home %s — not protected", p, home)
            continue
        out.append(p)
    out.sort(key=lambda p: len(p.parts))
    kept: list[Path] = []
    for p in out:
        if not any(p == k or k in p.parents for k in kept):
            kept.append(p)
    return [str(p) for p in kept]


def product_writable(package_dir: Optional[Path] = None) -> bool:
    """False inside a task's read-only namespace (EROFS), whatever its env says."""
    return os.access(product_roots(package_dir)[0], os.W_OK)


class OkuroStopping(RuntimeError):
    """An agent process was refused: this okuro process is stopping."""


#: Set once, by :func:`refuse_new_spawns`, never cleared: the process is ending.
_STOPPING = False


def refuse_new_spawns() -> None:
    """From now on this process starts no agent process (finding K, report
    9da9754e, measured 2026-11-30 on the test Mac).

    A signalled engine does not stop dispatching: ``sys.exit`` in its SIGTERM
    handler unwinds into ``ThreadPoolExecutor.__exit__``, which waits for every
    running part, and each part goes on to its next model call — a NEW
    ``claude -p`` in its own session (``start_new_session``), which outlives
    the engine when the stop turns into SIGKILL. That is the orphan that
    appeared 17 s after every okuro job was booted out: ppid 1, cwd the
    launcher's ``~/.okuro/orchestrator``. Every agent spawn crosses
    :func:`guard_argv`, so the refusal lives there; the parts in flight fail
    fast and the executor drains.
    """
    global _STOPPING
    _STOPPING = True


def guard_argv(argv: list[str], env: Optional[Mapping[str, str]] = None, *,
               paths: Optional[list[str]] = None, profile: str = TASK) -> list[str]:
    """``argv`` unchanged for a maintainer process; for a task process (marker
    in ``env``, the CHILD's environment) the same command behind the
    read-only shim, binding the protected set of ``profile`` (``onboarding``
    for a model-onboarding agent; every other spawn keeps ``task``)."""
    if profile not in PROFILES:
        raise ValueError(f"unknown spawn profile {profile!r} (one of {', '.join(PROFILES)})")
    # Every agent spawn crosses this seam, so it is also where the Antigravity
    # switch is enforced last (okuro.system.agy_terms): an agy run the install
    # has not switched on raises AntigravityOff instead of reaching exec.
    # Callers refuse earlier with a friendlier answer; this is the backstop
    # for the one that did not.
    if _STOPPING:
        raise OkuroStopping(f"okuro is stopping — no new agent process ({(argv or ['?'])[0]})")
    from okuro.system import agy_terms

    agy_terms.check(argv)
    marker = task_marker({} if env is None else env)
    if not marker or not argv:
        return list(argv)
    if paths is None:
        try:
            paths = protected_paths(profile=profile)
        except Exception:  # noqa: BLE001 — the shim still runs, with --required honoured
            logger.exception("product_guard: resolving protected paths failed")
            paths = []
    shim = [sys.executable, "-I", "-S", str(SHIM)]
    if (os.environ.get(MODE_ENV) or (env or {}).get(MODE_ENV) or "").lower() == "required":
        shim.append("--required")
    for p in paths:
        shim += ["--ro", p]
    return shim + ["--", *argv]


def caller_marker() -> dict:
    """The task marker of whoever this process is working for right now: the
    work identity the MCP transport bound to the request (the daemon serving
    a task agent's ``bridge_invoke``), else this process's own environment.
    ``{}`` for a maintainer or owner caller."""
    try:
        from okuro.sense.work_identity import resolve_work_identity

        wi = resolve_work_identity()
    except Exception:  # noqa: BLE001 — no identity is a human caller
        wi = None
    if wi is not None and (wi.task_id or wi.subtask_id):
        return {"OKURO_TASK_ID": wi.task_id or "?", "OKURO_SUBTASK_ID": wi.subtask_id or ""}
    marker = task_marker()
    return dict([marker.split("=", 1)]) if marker else {}


async def spawn(*cmd: str, env: Optional[Mapping[str, str]] = None, profile: str = TASK, **kwargs):
    """``asyncio.create_subprocess_exec`` with :func:`guard_argv` — the
    default subprocess factory of every streaming adapter. ``profile``:
    see :data:`PROFILES`."""
    import asyncio

    return await asyncio.create_subprocess_exec(*guard_argv(list(cmd), env, profile=profile),
                                                env=env, **kwargs)


#: The subagent brief's rule (dispatcher handover scaffold) — one line, every
#: spawn pays for its bytes. A gap in okuro itself is the handover's
#: ``platform_requests``: the owner question it becomes is
#: :func:`okuro.orchestrator.owner_questions.questions_from_brief`'s, never an
#: option the agent words itself.
BRIEF_RULE = (
    "- okuro's own code and install are READ-ONLY for you (the file system and git "
    "refuse it): never edit, commit or deploy them, and never offer that as an owner "
    "option. If okuro itself lacks what this step needs, name it in "
    "`platform_requests`, do what you can without it, outcome \"partial\"."
)

#: The planner's version: no plan step changes okuro, no gate offers it.
PLANNER_RULE = (
    "okuro's own code is never a step: a plan never edits, commits or deploys okuro's "
    "source and never offers that to the owner. A gap in okuro is a platform request "
    "the step that meets it reports (`platform_requests` in its handover); the plan "
    "narrows around it."
)

#: The critic's version: a platform request is the right outcome, not a defect.
CRITIC_RULE = (
    "- A step that names a gap in okuro ITSELF (a converter table, a CLI flag, a bug) "
    "in `platform_requests` and does what it can without it. okuro's own code is not "
    "the task's to change — never ask, in `suggested_fix` or anywhere, for okuro's "
    "code to be edited, committed or deployed."
)

#: What a platform request offers the owner. Fixed wording on purpose: the
#: agent never words the options, so none of them can read "change okuro".
#: A label names the choice only — what it does depends on the part's state
#: when the card is shown (owner_questions.answer_effect; the feed words it):
#: "this step stays parked" was read 6 h after the part had finished.
PLATFORM_OPTIONS = (
    {"id": "narrow", "label": "Continue without it"},
    {"id": "wait", "label": "Wait for an okuro release that has it"},
)

#: Imperative / infinitive / -ing forms only: "okuro's code was not changed"
#: in a handover is a report, not a proposal.
_CODE_VERB = (r"(?:add(?:s|ing)?|chang(?:e|es|ing)|edit(?:s|ing)?|patch(?:es|ing)?|"
              r"fix(?:es|ing)?|extend(?:s|ing)?|modif(?:y|ies|ying)|implement(?:s|ing)?|"
              r"rewrit(?:e|es|ing)|refactor(?:s|ing)?|commit(?:s|ting)?|hard-?cod(?:e|es|ing)|"
              r"updat(?:e|es|ing)|writ(?:e|es|ing)|insert(?:s|ing)?|register(?:s|ing)?)")
_OKURO_CODE = (r"(?:okuro(?:'s)?\s+(?:own\s+)?(?:code|source|codebase|repo(?:sitory)?|backend|"
               r"converter|install|package|module)\b|\b(?:in|into|inside)\s+okuro\s*(?:[,.;:)]|$|"
               r"then\b|and\b)|\bokuro/[\w/]*\.py\b|src/okuro)")


def _module_names() -> frozenset:
    """okuro's own module names that read as code (``recipe_graph``), for an
    option that names the module rather than okuro."""
    global _MODULES
    if _MODULES is None:
        pkg = Path(__file__).resolve().parent.parent
        _MODULES = frozenset(p.stem for p in pkg.rglob("*.py")
                             if "_" in p.stem.strip("_") and len(p.stem) >= 6)
    return _MODULES


_MODULES: Optional[frozenset] = None


def proposes_product_change(text: str) -> bool:
    """Does an owner option / question propose changing okuro's own code?
    (MEASURED 2026-10-12: "Add the 10 backend classes to WIDGETS in okuro,
    then convert the official templates" and "Add 10 backend classes to
    recipe_graph.WIDGETS" — the option the owner picked before 38b265ca3.)"""
    import re

    t = str(text or "")
    if not re.search(rf"\b{_CODE_VERB}\b", t, re.I):
        return False
    if re.search(_OKURO_CODE, t, re.I):
        return True
    words = set(re.findall(r"\b[a-z][a-z0-9]*_[a-z0-9_]+\b", t))
    return bool(words & _module_names())


__all__ = ["BRIEF_RULE", "CRITIC_RULE", "HOME_CODE_DIRS", "HOME_CONFIG_FILES", "MODE_ENV", "ONBOARDING",
           "PLANNER_RULE", "PROFILES", "TASK",
           "PLATFORM_OPTIONS", "SHIM", "TASK_ENV_MARKERS", "caller_marker", "guard_argv",
           "proposes_product_change", "product_roots", "product_writable", "protected_paths", "spawn",
           "task_marker", "USER_CONFIG_PATHS"]
