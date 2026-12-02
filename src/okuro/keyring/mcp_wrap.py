# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Rewrite a stdio MCP server entry so its credentials are NAMES:
#   `okuro secret run VAR=<keyring-name> -- <original command>`. One helper for
#   okuro's own config writer (cli/mcp_config) and the one-time migration of
#   live client configs (keyring/config_migrate).
# index: okuro_exe | is_wrapped | wrapped_parts | wrap_stdio | SecretArg
# AGENT_HEADER_END -->
"""Secret hygiene rule 1: a client config holds names, never values.

A stdio MCP server that needs a credential is launched as::

    <okuro> secret run VAR=<name> [VAR2=<name2> ...] <command> <args...>

``okuro secret run`` resolves each name in its own process, puts the value in
the child's ENVIRONMENT only and redacts the child's output. When a value was
an ARGUMENT (``postgres-mcp <connection-string>``, ``--api-key <key>``) the
entry uses the ``--shell`` form instead, with the argument replaced by
``"${VAR}"`` and ``exec`` so the server is the shell's direct replacement.
"""

from __future__ import annotations

import shlex
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


def okuro_exe() -> str:
    """Absolute path of the ``okuro`` executable a client should spawn.

    Clients spawn MCP servers without the user's login PATH, so a bare
    ``okuro`` is not enough. The venv's own script first (process-independent,
    like ``mcp_config._okuro_python``), then PATH.
    """
    cand = Path(sys.prefix) / "bin" / "okuro"
    if cand.exists():
        return str(cand)
    found = shutil.which("okuro")
    return found or "okuro"


def is_wrapped(entry: dict) -> bool:
    args = entry.get("args") or []
    cmd = str(entry.get("command") or "")
    return (cmd == "okuro" or cmd.endswith("/okuro")) and list(args[:2]) == ["secret", "run"]


def wrapped_parts(entry: dict) -> tuple[dict[str, str], list[str], Optional[str]]:
    """``({VAR: name}, inner_argv, shell_cmd)`` of an already wrapped entry."""
    from okuro.cli.cmd_secret import parse_assignments

    rest = list((entry.get("args") or [])[2:])
    assigns, after = parse_assignments(rest)
    if after[:1] == ["--shell"] and len(after) == 2:
        return assigns, [], after[1]
    if after[:1] == ["--"]:
        after = after[1:]
    return assigns, after, None


@dataclass
class SecretArg:
    """Argument ``index`` carries ``value`` (a secret) — inject it as ``var``."""

    index: int
    value: str
    var: str
    name: str


def _dq(text: str) -> str:
    """Escape for the inside of a POSIX double-quoted string."""
    out = []
    for ch in text:
        if ch in '\\"$`':
            out.append("\\")
        out.append(ch)
    return "".join(out)


def _shell_word(arg: str, subs: list[tuple[str, str]]) -> str:
    """One argv word for ``sh -c``: values in ``subs`` become ``${VAR}``."""
    hit = [(v, var) for v, var in subs if v and v in arg]
    if not hit:
        return shlex.quote(arg)
    pieces = [arg]
    for value, var in hit:
        nxt = []
        for p in pieces:
            if isinstance(p, tuple):
                nxt.append(p)
                continue
            parts = p.split(value)
            for i, part in enumerate(parts):
                if i:
                    nxt.append(("var", var))
                nxt.append(part)
        pieces = nxt
    body = "".join(
        "${" + p[1] + "}" if isinstance(p, tuple) else _dq(p) for p in pieces
    )
    return f'"{body}"'


def wrap_stdio(
    entry: dict,
    secret_env: dict[str, str],
    secret_args: Optional[list[SecretArg]] = None,
    *,
    exe: Optional[str] = None,
) -> dict:
    """A copy of stdio ``entry`` launched through ``okuro secret run``.

    ``secret_env`` maps an env var of the entry to the keyring NAME holding
    its value; those vars leave ``env``. ``secret_args`` move a value out of
    ``args``. An entry that is already wrapped gains the new assignments.
    Non-secret ``env`` stays as it was.
    """
    secret_args = list(secret_args or [])
    out = dict(entry)
    env = dict(out.get("env") or {})
    for var in secret_env:
        env.pop(var, None)

    if is_wrapped(entry):
        assigns, inner, shell_cmd = wrapped_parts(entry)
    else:
        assigns = {}
        inner = [str(entry.get("command") or "")] + [str(a) for a in entry.get("args") or []]
        shell_cmd = None
    assigns = {**assigns, **secret_env}
    for sa in secret_args:
        assigns[sa.var] = sa.name

    if secret_args and shell_cmd is None:
        subs = [(sa.value, sa.var) for sa in secret_args]
        shell_cmd = "exec " + " ".join(_shell_word(a, subs) for a in inner)
    elif secret_args and shell_cmd is not None:
        raise ValueError("entry already uses --shell; cannot move more argument values")

    new_args = ["secret", "run"] + [f"{var}={name}" for var, name in assigns.items()]
    if shell_cmd is not None:
        new_args += ["--shell", shell_cmd]
    else:
        # No `--` separator: the first word that is not VAR=name starts the
        # command anyway, and okuro installs before 2026-10-15 exec'd a `--`
        # as the command (exit 127). A command word never has the VAR=x shape.
        if inner and "=" in inner[0] and not inner[0].startswith(("/", ".")):
            raise ValueError(f"command {inner[0]!r} looks like an assignment; cannot wrap")
        new_args += inner
    out["command"] = exe or okuro_exe()
    out["args"] = new_args
    if env:
        out["env"] = env
    else:
        out.pop("env", None)
    return out


def without_separator(entry: dict) -> Optional[dict]:
    """A wrapped entry written with the `--` separator, rewritten without it
    (None when there is nothing to change). See :func:`wrap_stdio`."""
    if not is_wrapped(entry):
        return None
    from okuro.cli.cmd_secret import parse_assignments

    args = list(entry.get("args") or [])
    assigns, after = parse_assignments(args[2:])
    if after[:1] != ["--"]:
        return None
    out = dict(entry)
    out["args"] = args[: 2 + len(assigns)] + after[1:]
    return out


__all__ = ["SecretArg", "is_wrapped", "okuro_exe", "without_separator", "wrap_stdio", "wrapped_parts"]
