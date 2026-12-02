# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: WHO sent a load through a runtime door — the local process behind
#          the TCP peer, named by its systemd unit: an okuro background job
#          (okuro-job-<id>.service), an orchestrator task's agent
#          (okuro-task-<task>-<n>.scope), or any other unit / program. The
#          door records it per load, so the GPU page can say who started work
#          that came in without an okuro job label (owner 2026-11-06: "both
#          GPUs make a video with SeedVR2, I don't see who started it").
# index:
#   def caller_from_cgroup  (cgroup text + program name -> caller — pure)
#   def socket_inode        (/proc/net/tcp*: the inode of one loopback connection)
#   def pid_of_inode        (the process holding a socket inode)
#   def who_is              (peer port + door port -> caller, best effort, bounded)
#   def job_unit_of         (the okuro-job-<id>.service a process runs in, or None)
#   def agent_of            (the AI CLI session a process came from: the nearest CLI up its tree, by its env)
#   def starter_of          (who started a process: job / task up its tree + agent)
# AGENT_HEADER_END -->
"""The caller of a door request, from the kernel's own records.

Loopback only: the peer is a local process. Best effort and bounded — a
caller that cannot be found is None; the lookup never holds a load longer
than :data:`WALK_BUDGET_S` (measured ~50 ms with 1,440 processes).
"""

from __future__ import annotations

import os
import re
import time
from typing import Optional

#: an okuro background job's unit and an orchestrator task agent's scope
_JOB_UNIT = re.compile(r"okuro-job-([0-9a-f]+)\.service")
_TASK_SCOPE = re.compile(r"okuro-task-(task-\d{8}-\d{6})(?:-\d+)?\.scope")
#: the /proc walk gives up after this long (seconds): a load is never held for it
WALK_BUDGET_S = 0.25


def caller_from_cgroup(cgroup: str, program: Optional[str] = None) -> dict:
    """``{"job"?, "task"?, "unit", "program"}`` from a process's cgroup text.
    A background job wins over its task (the job names the task itself)."""
    leaf = ""
    for line in (cgroup or "").splitlines():
        path = line.split("::", 1)[-1] if "::" in line else line.rsplit(":", 1)[-1]
        if path:
            leaf = path
    unit = leaf.rsplit("/", 1)[-1] if leaf else ""
    out: dict = {"unit": unit or None, "program": program or None}
    m = _JOB_UNIT.search(leaf)
    if m:
        out["job"] = m.group(1)
        return out
    m = _TASK_SCOPE.search(leaf)
    if m:
        out["task"] = m.group(1)
    return out


def _hex_addr(port: int) -> str:
    """127.0.0.1:<port> as /proc/net/tcp writes it."""
    return f"0100007F:{port:04X}"


def socket_inode(local_port: int, remote_port: int, *, proc: str = "/proc") -> Optional[int]:
    """The inode of the loopback connection 127.0.0.1:local -> 127.0.0.1:remote."""
    want_local, want_remote = _hex_addr(local_port), _hex_addr(remote_port)
    for table in ("net/tcp", "net/tcp6"):
        try:
            with open(os.path.join(proc, table), encoding="ascii") as fh:
                next(fh, None)
                for line in fh:
                    parts = line.split()
                    if len(parts) < 10:
                        continue
                    local, remote = parts[1].upper(), parts[2].upper()
                    # tcp6 writes a v4-mapped loopback with this prefix
                    local = local[-13:] if len(local) > 13 else local
                    remote = remote[-13:] if len(remote) > 13 else remote
                    if local == want_local and remote == want_remote:
                        return int(parts[9])
        except OSError:
            continue
    return None


def pid_of_inode(inode: int, *, proc: str = "/proc", budget_s: float = WALK_BUDGET_S) -> Optional[int]:
    """The process holding socket ``inode`` (own user's processes only)."""
    target = f"socket:[{inode}]"
    deadline = time.monotonic() + budget_s
    uid = os.getuid()
    try:
        pids = [p for p in os.listdir(proc) if p.isdigit()]
    except OSError:
        return None
    for pid in pids:
        if time.monotonic() > deadline:
            return None
        base = os.path.join(proc, pid)
        try:
            if os.stat(base).st_uid != uid:
                continue
            for fd in os.listdir(os.path.join(base, "fd")):
                try:
                    if os.readlink(os.path.join(base, "fd", fd)) == target:
                        return int(pid)
                except OSError:
                    continue
        except OSError:
            continue
    return None


def who_is(peer_port: int, door_port: int, *, proc: str = "/proc") -> Optional[dict]:
    """The caller behind a door connection, or None when it cannot be told."""
    inode = socket_inode(peer_port, door_port, proc=proc)
    if inode is None:
        return None
    pid = pid_of_inode(inode, proc=proc)
    if pid is None:
        return None
    return {"pid": pid, **_unit_of(pid, proc), **(agent_of(pid, proc=proc) or {})}


def job_unit_of(pid: int, *, proc: str = "/proc") -> Optional[str]:
    """The systemd unit of an okuro background job's process
    (``okuro-job-<id>.service``) — the very name this module gives its loads
    and the gateway its asks — or None when ``pid`` runs in no job unit."""
    got = _unit_of(int(pid), proc)
    return str(got["unit"]) if got.get("job") and got.get("unit") else None


def _unit_of(pid: int, proc: str) -> dict:
    """:func:`caller_from_cgroup` of one live process."""
    try:
        with open(os.path.join(proc, str(pid), "cgroup"), encoding="utf-8") as fh:
            cgroup = fh.read()
    except OSError:
        cgroup = ""
    try:
        with open(os.path.join(proc, str(pid), "comm"), encoding="utf-8") as fh:
            program = fh.read().strip()
    except OSError:
        program = None
    return caller_from_cgroup(cgroup, program)


def _parent(pid: int, proc: str) -> Optional[int]:
    """A process's parent pid (``/proc/<pid>/stat``; the name may hold spaces)."""
    try:
        with open(os.path.join(proc, str(pid), "stat"), encoding="utf-8") as fh:
            return int(fh.read().rsplit(")", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return None


def agent_session(environ: dict, provider: Optional[str] = None) -> Optional[dict]:
    """``{"agent", "agent_session"}``: the AI CLI session a process was started
    from — its CLI puts its native session id in the environment
    (``CLAUDE_CODE_SESSION_ID``, …; the provider map is
    ``okuro.sense.telemetry._PROVIDER_SESSION_ENV``, one place) — or None.

    ``provider`` given (the nearest CLI, :func:`agent_of`): only that
    provider's variables are read, and a provider exporting none is None —
    never another CLI's id that happens to be inherited."""
    from okuro.sense.telemetry import _PROVIDER_SESSION_ENV

    providers = (_PROVIDER_SESSION_ENV.items() if provider is None
                 else [(provider, _PROVIDER_SESSION_ENV.get(provider) or ())])
    for name_of, names in providers:
        for name in names:
            sid = str(environ.get(name) or "").strip()
            if sid:
                return {"agent": name_of, "agent_session": sid}
    return None


#: ``/proc/<pid>/comm`` of each AI CLI okuro installs into -> its provider
#: (telemetry's names). Measured 2026-11-28 on this host as the parents of the
#: running okuro shims: ``claude``, ``codex``, ``agy``.
CLI_PROGRAMS = {"claude": "claude-code", "codex": "codex", "agy": "antigravity-cli"}


def _nearest_cli(pid: int, proc: str) -> Optional[str]:
    """The provider of the nearest AI CLI ABOVE ``pid`` in its process tree, or
    None when none is found within :data:`UP_MAX` steps."""
    p = _parent(pid, proc)
    for _ in range(UP_MAX):
        if p is None or p <= 1:
            return None
        try:
            with open(os.path.join(proc, str(p), "comm"), encoding="utf-8") as fh:
                provider = CLI_PROGRAMS.get(fh.read().strip())
        except OSError:
            provider = None
        if provider:
            return provider
        p = _parent(p, proc)
    return None


def agent_of(pid: int, *, proc: str = "/proc") -> Optional[dict]:
    """:func:`agent_session` of a live process. Only the session variables are
    read out of its environment — nothing else (it may hold secrets).

    THE NEAREST CLI, not the first variable found. Every descendant of a
    Claude Code session inherits ``CLAUDE_CODE_SESSION_ID`` — an ``agy`` or
    ``codex`` run from its Bash tool too, and whatever THAT CLI starts — so
    reading the map in order named the Claude ancestor for a process a nested
    CLI started (todo f9d5e76a; the class lane A2 closed for the relay shim,
    d79f7b0c). The CLI that started the process is the first one up its
    tree; only its own variables count. No known CLI up the tree: the map's
    order, as before."""
    from okuro.sense.telemetry import _PROVIDER_SESSION_ENV

    wanted = {n for names in _PROVIDER_SESSION_ENV.values() for n in names}
    try:
        with open(os.path.join(proc, str(pid), "environ"), "rb") as fh:
            raw = fh.read()
    except OSError:
        return None
    env: dict = {}
    for item in raw.split(b"\0"):
        key, sep, value = item.partition(b"=")
        name = key.decode("utf-8", "replace")
        if sep and name in wanted:
            env[name] = value.decode("utf-8", "replace")
    return agent_session(env, _nearest_cli(pid, proc))


#: how far up its process tree a process's starter is looked for
UP_MAX = 16


def starter_of(pid: int, *, proc: str = "/proc") -> dict:
    """Who started a process: the okuro background job or task agent it runs
    under — looked for UP its process tree, since ``okuro gpu run`` moves its
    command into an ``okuro-lease-<id>.scope`` of its own — else the process's
    own unit and program; plus the AI CLI session it came from (:func:`agent_of`).
    ``{"pid", "unit", "program", "job"?, "task"?, "agent"?, "agent_session"?}``."""
    own = _unit_of(pid, proc)
    out = {"pid": pid, **own}
    p: Optional[int] = pid
    for _ in range(UP_MAX):
        if p is None or p <= 1:
            break
        c = own if p == pid else _unit_of(p, proc)
        if c.get("job") or c.get("task"):
            out.update({k: c[k] for k in ("job", "task") if c.get(k)}, unit=c.get("unit"))
            break
        p = _parent(p, proc)
    return {**out, **(agent_of(pid, proc=proc) or {})}


__all__ = ["UP_MAX", "WALK_BUDGET_S", "agent_of", "agent_session", "caller_from_cgroup", "job_unit_of",
           "pid_of_inode", "socket_inode", "starter_of", "who_is"]
