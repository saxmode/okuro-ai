# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Every okuro Python on Windows runs in UTF-8 mode (PEP 540) — the one
#   switch instead of an encoding= on every open().
# index: UTF8_ENV / RERUN_MARK | def windows_environment | def needs_rerun | def rerun
# AGENT_HEADER_END -->
"""UTF-8 mode for every okuro Python on Windows (PEP 540; default from 3.15, PEP 686).

On Windows a bare ``open(path)`` reads and writes the ANSI code page (cp1252),
so okuro's UTF-8 YAML/JSON garbles, and a character outside cp1252 raises
UnicodeEncodeError. Text I/O without ``encoding=`` is in hundreds of places
(todo 2fe889bf), so the fix is the interpreter's switch, set where okuro's
Pythons start on Windows:

* services — :func:`windows_environment` adds ``PYTHONUTF8=1`` to every Task
  Scheduler task (``ServiceSpec.to_scheduled_task_xml``). An environment
  variable, not ``-X utf8``, because a service's Python children (the daemon's
  run_task workers, the orchestrator's agents) inherit it;
* the installer — ``install.ps1`` sets it for the venv, pip and the wizard;
* the CLI — ``okuro`` started without it re-runs itself with ``-X utf8``
  (:func:`needs_rerun` / :func:`rerun`, called from ``okuro.cli.main``).

POSIX is untouched: its locales are UTF-8 already.
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import Callable, Mapping, NoReturn, Optional

#: The one fact: what turns UTF-8 mode on for a Python and its children.
UTF8_ENV: dict[str, str] = {"PYTHONUTF8": "1"}

#: Set on the re-run child so it can never re-run again.
RERUN_MARK = "OKURO_UTF8_RERUN"


def windows_environment(env: Mapping[str, str]) -> dict[str, str]:
    """``env`` plus :data:`UTF8_ENV`, for a process okuro starts on Windows.
    A value the caller set itself wins (``PYTHONUTF8=0`` is PEP 540's opt-out)."""
    return {**UTF8_ENV, **env}


def needs_rerun(*, entry: bool, platform: Optional[str] = None,
                utf8_flag: Optional[int] = None,
                environ: Optional[Mapping[str, str]] = None) -> bool:
    """True when the okuro CLI should re-run itself in UTF-8 mode: on Windows,
    started as the CLI (``entry``), not in UTF-8 mode, and not opted out
    (``PYTHONUTF8=0``, ``OKURO_NO_REEXEC``), under pytest, or already re-run."""
    platform = sys.platform if platform is None else platform
    utf8_flag = sys.flags.utf8_mode if utf8_flag is None else utf8_flag
    environ = os.environ if environ is None else environ
    if not entry or platform != "win32" or utf8_flag:
        return False
    if environ.get("PYTHONUTF8") == "0":
        return False
    if environ.get("OKURO_NO_REEXEC") or "PYTEST_CURRENT_TEST" in environ:
        return False
    return not environ.get(RERUN_MARK)


def rerun(module: str, argv: list[str], *, popen: Callable = subprocess.Popen,
          environ: Optional[Mapping[str, str]] = None) -> NoReturn:
    """Run ``python -X utf8 -m <module> <argv>`` with the same interpreter and
    exit with its code. A child process, not ``os.execv``: on Windows exec
    starts a new process and ends this one at once, so a caller waiting on
    this pid would see it finish before the work did. A Ctrl+C reaches both
    processes from the console; this one keeps waiting and the child decides."""
    environ = os.environ if environ is None else environ
    env = {**environ, **UTF8_ENV, RERUN_MARK: "1"}
    child = popen([sys.executable, "-X", "utf8", "-m", module, *argv], env=env)
    while True:
        try:
            sys.exit(child.wait())
        except KeyboardInterrupt:
            continue


__all__ = ["RERUN_MARK", "UTF8_ENV", "needs_rerun", "rerun", "windows_environment"]
