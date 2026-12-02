# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: `okuro gpu run` — run any command (script, service, container) under
#          an okuro GPU lease: acquire (waiting in the queue), launch it in the
#          transient unit okuro-lease-<id> with only the granted GPU visible,
#          stream its output, return its exit code, release the lease on every
#          exit path. --docker: the container is labelled okuro.lease=<id> and
#          pinned to the granted GPU.
# index:
#   def default_name        (the learned-peak key when --name is not given)
#   def docker_argv         (label + --gpus device=N into `docker run|create`; refuse -d)
#   def scope_available / scope_argv  (systemd-run --user --scope; cron-safe bus env)
#   def run_leased          (acquire → launch → forward signals → wait → clean up → release)
#   def run_worker          (the same host for okuro's own worker processes: output kept,
#                            NotAdmitted / TimeoutExpired raised, the caller's signals untouched)
# AGENT_HEADER_END -->
"""Run a command under an okuro GPU lease.

Every GPU user enters through the same contract (lease_client): this is its
process-level shape. One change at a launch site — prefix the command:

    okuro gpu run --gpu 1 --vram 8 --name my-job -- python job.py --x 1

What the job gets: ``CUDA_VISIBLE_DEVICES`` = the granted GPU,
``CUDA_DEVICE_ORDER=PCI_BUS_ID`` (indexes as nvidia-smi numbers them),
``OKURO_LEASE_ID``, ``OKURO_GPU``. What okuro gets: every process of the job
in the transient scope unit ``okuro-lease-<id>`` — the GPU owner links each
one to the lease by that unit (gpu_truth "lease unit"), books its real use,
learns its peak under ``--name`` and never mistakes it for a user program.

Exit paths (the lease must not leak):

- the job exits → leftovers in its unit are stopped, the lease released, the
  job's exit code returned (a signal → 128 + signal);
- SIGTERM / SIGHUP to the wrapper → forwarded to the job, then as above;
  Ctrl-C reaches the job from the terminal (forwarded only when it would not);
- the night rule skips it (P5: a scheduled job blocked by user programs) →
  the job never runs, exit 79 (:data:`EXIT_SKIPPED`) with the reason;
- the wrapper is killed outright → the lease's holder pid (the wrapper) is
  gone, so the GPU owner releases the lease at its next pass; the job gets
  SIGTERM from the kernel (parent-death signal).

Containers (``--docker``): ``docker run|create`` gets ``--label
okuro.lease=<id>`` and ``--gpus device=<granted>`` (any ``--gpus`` given is
replaced); a detached run is refused — the lease lives as long as the
attached client. Compose cannot be rewritten: a compose service declares
``labels: {okuro.lease: ${OKURO_LEASE_ID}}`` and
``device_ids: ["${OKURO_GPU}"]``, which this wrapper's environment fills.
After the client exits every container still labelled with the lease is
stopped.
"""

from __future__ import annotations

import functools
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Callable, Optional

from okuro.inference import lease_client as LC

log = logging.getLogger("okuro.inference.gpu_run")


class NotAdmitted(RuntimeError):
    """No lease was granted (never fits, skipped by the night rule, the GPU
    owner unreachable, or the caller's own wait ran out): the job never ran."""

#: Exit codes when no lease was granted (the job never ran).
EXIT_NEVER_FITS = 2
EXIT_UNAVAILABLE = 69          # EX_UNAVAILABLE: okuro-gpu not running
EXIT_TIMEOUT = 75              # EX_TEMPFAIL: waited --wait without a grant
#: P5 night rule: a scheduled job blocked by user programs was skipped — a
#: clean skip (run it another time), not a failure. Outside sysexits' range.
EXIT_SKIPPED = 79

_INTERPRETERS = re.compile(r"^(python[0-9.]*|bash|sh|zsh|uv|node|blender)$")
#: ``docker run`` options that take a value (so the image can be found).
_DOCKER_VALUE_OPTS = {
    "-e", "--env", "--env-file", "-v", "--volume", "-p", "--publish", "--name", "--gpus", "-w",
    "--workdir", "--entrypoint", "--network", "--net", "-u", "--user", "-l", "--label",
    "--label-file", "--shm-size", "--ipc", "--mount", "--device", "--runtime", "-m", "--memory",
    "--cpus", "--restart", "--add-host", "--platform", "--pull", "--ulimit", "--cap-add",
    "--cap-drop", "--security-opt", "-h", "--hostname", "--log-driver", "--log-opt", "--tmpfs",
    "--volumes-from", "--cidfile", "--group-add", "--pid", "--uts", "--stop-signal",
    "--stop-timeout", "--health-cmd", "--cgroupns", "--memory-swap", "--dns",
}


def default_name(cmd: list[str]) -> str:
    """The job's name (its learned-peak key) when ``--name`` is not given:
    the script an interpreter runs, else the program."""
    if not cmd:
        return "job"
    first = os.path.basename(cmd[0])
    if first == "docker":
        image = _docker_image(cmd)
        return f"docker:{image.rsplit('/', 1)[-1]}" if image else "docker"
    if _INTERPRETERS.match(first):
        for arg in cmd[1:]:
            if not arg.startswith("-"):
                return os.path.basename(arg)
    return first


def _docker_sub(cmd: list[str]) -> tuple[int, str]:
    """Index of the docker subcommand and its name (``run``/``create``/
    ``compose``/...); ``container run`` counts as ``run``."""
    for i, arg in enumerate(cmd[1:], 1):
        if arg.startswith("-"):
            continue
        if arg == "container" and i + 1 < len(cmd):
            return i + 1, cmd[i + 1]
        return i, arg
    return -1, ""


def _docker_image(cmd: list[str]) -> Optional[str]:
    i, sub = _docker_sub(cmd)
    if sub not in ("run", "create"):
        return None
    j = i + 1
    while j < len(cmd):
        arg = cmd[j]
        if arg == "--":
            return cmd[j + 1] if j + 1 < len(cmd) else None
        if arg.startswith("-"):
            if "=" not in arg and arg in _DOCKER_VALUE_OPTS:
                j += 2
                continue
            j += 1
            continue
        return arg
    return None


def docker_argv(cmd: list[str], lease_id: str, gpus: list[int]) -> list[str]:
    """``docker run|create ...`` with the lease label and the granted GPU.
    Other docker commands (compose) pass unchanged: they read
    ``OKURO_LEASE_ID`` / ``OKURO_GPU`` from the environment."""
    if not cmd or os.path.basename(cmd[0]) != "docker":
        raise LC.LeaseError("--docker expects the command to start with `docker`")
    i, sub = _docker_sub(cmd)
    if sub not in ("run", "create"):
        return list(cmd)
    out = list(cmd[:i + 1])
    rest = list(cmd[i + 1:])
    opts: list[str] = []
    j = 0
    while j < len(rest):
        arg = rest[j]
        if arg == "--" or not arg.startswith("-"):
            break                                   # the image: options end here
        if arg in ("-d", "--detach", "--detach=true") or re.fullmatch(r"-[a-zA-Z]*d[a-zA-Z]*", arg):
            raise LC.LeaseError(
                "okuro gpu run --docker runs the container attached: the lease lives as long as "
                f"the docker client. Drop {arg!r} (detached containers would outlive their lease).")
        if arg == "--gpus":
            j += 2                                  # replaced by the granted GPU
            continue
        if arg.startswith("--gpus="):
            j += 1
            continue
        if "=" not in arg and arg in _DOCKER_VALUE_OPTS and j + 1 < len(rest):
            opts += [arg, rest[j + 1]]
            j += 2
            continue
        opts.append(arg)
        j += 1
    devices = ",".join(str(g) for g in gpus)
    return out + ["--label", f"{LC.LABEL}={lease_id}", "--gpus", f"device={devices}"] + opts + rest[j:]


def _runtime_dir() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")


def scope_available() -> bool:
    """systemd-run and the user manager's bus are there (a cron job has no
    XDG_RUNTIME_DIR in its environment — the bus is found by uid)."""
    return bool(shutil.which("systemd-run")) and (_runtime_dir() / "bus").exists()


def scope_argv(cmd: list[str], lease_id: str, name: str) -> list[str]:
    return ["systemd-run", "--user", "--scope", "--quiet", "--collect",
            f"--unit={LC.lease_unit_name(lease_id)}",
            f"--description=okuro lease {lease_id}: {name}"[:200], "--", *cmd]


def _bus_env(env: dict) -> dict:
    run = _runtime_dir()
    env.setdefault("XDG_RUNTIME_DIR", str(run))
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={run / 'bus'}")
    return env


def _parent_death_term() -> None:
    """In the child before exec: SIGTERM when the wrapper dies (survives the
    exec of systemd-run --scope into the command)."""
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        libc.prctl(1, signal.SIGTERM, 0, 0, 0)     # PR_SET_PDEATHSIG
    except Exception:  # noqa: BLE001 — best effort; the holder pid still ends the lease
        pass


def _stop_leftovers(lease_id: str, *, docker: bool, scoped: bool,
                    run: Callable = subprocess.run) -> list[str]:
    """Stop whatever of the job outlived it: its scope unit, containers
    carrying its lease label. Returns what was stopped."""
    stopped = []
    if scoped:
        unit = f"{LC.lease_unit_name(lease_id)}.scope"
        try:
            if run(["systemctl", "--user", "is-active", "--quiet", unit], timeout=10).returncode == 0:
                run(["systemctl", "--user", "stop", unit], timeout=60)
                stopped.append(unit)
        except (OSError, subprocess.SubprocessError):
            pass
    if docker:
        try:
            ids = run(["docker", "ps", "-q", "--filter", f"label={LC.LABEL}={lease_id}"],
                      capture_output=True, text=True, timeout=20).stdout.split()
            if ids:
                run(["docker", "stop", *ids], capture_output=True, timeout=120)
                stopped += [f"container {c}" for c in ids]
        except (OSError, subprocess.SubprocessError):
            pass
    return stopped


def _stop_child(child) -> None:
    """Stop a job that ran past its caller's deadline: TERM, then KILL."""
    try:
        child.terminate()
        child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()
    except (ProcessLookupError, OSError):
        pass


def run_leased(cmd: list[str], *, name: Optional[str] = None, gpu: str = "any",
               vram_gb: Optional[float] = None, wait_s: float = LC.DEFAULT_WAIT_S,
               docker: bool = False, priority: str = "background", scope: Optional[bool] = None,
               say: Optional[Callable[[str], None]] = None, client=LC,
               popen: Callable = subprocess.Popen, heartbeat_s: float = 60.0,
               base_env: Optional[dict] = None, timeout_s: Optional[float] = None,
               raise_errors: bool = False, forward_signals: bool = True,
               parent_death: bool = True) -> int:
    """Run ``cmd`` under a lease; returns its exit code (or one of the
    ``EXIT_*`` codes when no lease was granted).

    For okuro code that runs a worker (:func:`run_worker`), not the CLI:
    ``base_env`` — the environment the job starts from (the lease's GPU
    variables are set on top); ``timeout_s`` — the job is stopped after it and
    :class:`subprocess.TimeoutExpired` raised (the lease is still released);
    ``raise_errors`` — no lease raises :class:`NotAdmitted` instead of an
    ``EXIT_*`` code; ``forward_signals=False`` — never touch the calling
    process's signal handlers (a service must keep its own);
    ``parent_death=False`` — no ``preexec_fn`` (unsafe in a process with
    threads; the lease still ends with its holder)."""
    if not cmd:
        raise LC.LeaseError("no command given (okuro gpu run [options] -- <command>)")
    say = say or (lambda m: print(f"okuro gpu run: {m}", file=sys.stderr, flush=True))
    name = name or default_name(cmd)
    if docker:
        docker_argv(cmd, "check", [0])      # a refused shape fails before any lease
    try:
        lease = client.acquire(name, gpu=gpu, vram_gb=vram_gb, wait_s=wait_s,
                               holder_pid=os.getpid(), ttl_s=LC.HEARTBEAT_TTL_S, priority=priority)
    except LC.LeaseError as exc:
        if raise_errors:
            raise NotAdmitted(f"{name}: no GPU lease — {exc}") from exc
        if isinstance(exc, LC.LeaseNeverFits):
            say(f"refused — {exc}")
            return EXIT_NEVER_FITS
        if isinstance(exc, LC.LeaseSkipped):
            say(f"{exc} — exit {EXIT_SKIPPED} (skipped, run it another time)")
            return EXIT_SKIPPED
        if isinstance(exc, LC.OwnerUnavailable):
            say(f"no lease — {exc}")
            return EXIT_UNAVAILABLE
        if isinstance(exc, LC.LeaseTimeout):
            say(f"no lease after {wait_s:.0f}s in the GPU queue — {exc}")
            return EXIT_TIMEOUT
        raise
    lease_id = str(lease["lease_id"])
    gpus = [int(g) for g in (lease.get("gpus") or [lease["gpu_index"]])]
    b = lease.get("booking") or {}
    say(f"lease {lease_id} on gpu{','.join(map(str, gpus))} — "
        + (f"{b['gb']:.1f} GB" if b.get("gb") is not None else "whole GPU")
        + f" ({b.get('basis', '?')}) as {name!r}")
    for note in b.get("notes") or ():
        say(note)
    stop = threading.Event()

    def beat():
        while not stop.wait(heartbeat_s):
            try:
                client.heartbeat(lease_id)
            except LC.LeaseError as exc:
                say(f"heartbeat failed: {exc}")

    scoped = False
    child = None
    old = {}
    try:
        argv = docker_argv(cmd, lease_id, gpus) if docker else list(cmd)
        env = LC.lease_env(lease, base=base_env)
        scoped = scope_available() if scope is None else bool(scope)
        if scoped:
            argv = scope_argv(argv, lease_id, name)
            env = _bus_env(env)
        else:
            say("systemd user manager not reachable — the job runs as this process's child "
                "(linked to the lease by ancestry, not by its own unit)")
        threading.Thread(target=beat, name=f"lease-{lease_id}", daemon=True).start()
        child = popen(argv, env=env, **({"preexec_fn": _parent_death_term} if parent_death else {}))

        def forward(sig, _frame):
            if sig == signal.SIGINT:
                try:   # the terminal already delivered Ctrl-C to the job
                    if os.isatty(0) and os.tcgetpgrp(0) == os.getpgrp():
                        return
                except OSError:
                    pass
            try:
                child.send_signal(sig)
            except (ProcessLookupError, OSError):
                pass

        if forward_signals and threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
                old[sig] = signal.signal(sig, forward)
        try:
            rc = child.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            say(f"{name}: still running after {timeout_s:.0f}s — stopped")
            _stop_child(child)
            raise
        return 128 + (-rc) if rc < 0 else rc
    except LC.LeaseError as exc:
        if raise_errors:
            raise NotAdmitted(f"{name}: {exc}") from exc
        say(str(exc))
        return EXIT_NEVER_FITS
    finally:
        stop.set()
        for sig, h in old.items():
            signal.signal(sig, h)
        left = _stop_leftovers(lease_id, docker=docker, scoped=scoped and child is not None)
        if left:
            say("stopped what outlived the job: " + ", ".join(left))
        try:
            ok = client.release(lease_id)
            say(f"lease {lease_id} released" if ok else f"lease {lease_id} was already gone")
        except LC.LeaseError as exc:
            say(f"release failed ({exc}) — the GPU owner ends it when this process is gone")


def run_worker(cmd: list[str], *, name: str, vram_gb: Optional[float], gpu: str = "any",
               wait_s: float = LC.DEFAULT_WAIT_S, priority: str = "interactive",
               env: Optional[dict] = None, timeout_s: Optional[float] = None,
               scope: Optional[bool] = None, client=LC,
               popen: Callable = subprocess.Popen) -> subprocess.CompletedProcess:
    """Run an okuro WORKER — a model okuro code runs in a process of its own
    (the TTS engines) — through the one process host, :func:`run_leased`.

    The worker never books anything itself: the host books it with the GPU
    owner before it starts (``vram_gb`` is only the estimate — the measured
    profile sizes it), runs it on the granted card only (PCI bus order), in
    its lease's unit so the owner measures THAT process, and releases the
    lease on every exit path. Its output is kept (files, never a pipe that
    can fill). A service calling this keeps its own signal handlers and runs
    no ``preexec_fn``.

    Returns the finished process. Raises :class:`NotAdmitted` when no lease
    was granted (the worker never ran) and :class:`subprocess.TimeoutExpired`
    after ``timeout_s`` (the worker was stopped)."""
    with tempfile.TemporaryFile("w+") as out, tempfile.TemporaryFile("w+") as err:
        rc = run_leased(list(cmd), name=name, gpu=gpu, vram_gb=vram_gb, wait_s=wait_s,
                        priority=priority, scope=scope, client=client, say=log.info,
                        popen=functools.partial(popen, stdout=out, stderr=err, text=True),
                        base_env=env, timeout_s=timeout_s, raise_errors=True,
                        forward_signals=False, parent_death=False)
        out.seek(0)
        err.seek(0)
        return subprocess.CompletedProcess(list(cmd), rc, out.read(), err.read())


__all__ = ["EXIT_NEVER_FITS", "EXIT_SKIPPED", "EXIT_TIMEOUT", "EXIT_UNAVAILABLE", "NotAdmitted",
           "default_name", "docker_argv", "run_leased", "run_worker", "scope_argv",
           "scope_available"]
