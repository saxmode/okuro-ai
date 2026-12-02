# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Host-wide admission + resource policy for okuro test runs — one heavy
#   run at a time across every worktree and session, one browser-running run at
#   a time, workers clamped, the run niced, and a WATCHDOG: a run that holds a
#   slot or the machine test lock and makes no test progress for silent_s is
#   ended (SIGINT, then SIGKILL of its tree) and named. Dev servers a run
#   starts in their own session are reaped when the run dies. Enforced where
#   pytest starts (tests/governor_plugin.py), not in instructions. Named
#   suite_governor, never test_*: that name is a test file to pytest and to the
#   release's zero-tests gate, and this module ships.
# index: Policy | policy | Holder | holder | SlotBusy | acquire (evicts a silent
#   holder) | release | snapshot | beat | silent_for | WATCHDOG_MARK |
#   end_process | note_ended | adopt_child | drop_child | under_machine_lock |
#   build_once (one frontend build per tree at a time) |
#   clamp_workers | lower_priority | io_class | count_test_files | describe |
#   status_lines
# AGENT_HEADER_END -->
"""Who may run okuro tests right now, and how hard.

WHY THIS EXISTS (measured 2026-11-14 on the owner's 16-thread workstation): one agent ran
``pytest -n 8 tests`` while another session ran ``pytest -n 12 -x tests`` in a
different worktree, next to a Playwright Chrome. Load average 44; the owner's
desktop was unusable; a 40-minute agent timeout killed one run with no summary;
a live-browser test failed under the load and passed alone. Nothing checked
whether a suite was already running. The only protection was what each agent
happened to write in its brief — and every provider (Claude Code, Codex,
Gemini, cron, a human shell) calls pytest, so the guard lives where pytest
starts (``tests/governor_plugin.py``, loaded by ``tests/conftest.py``).

TWO SLOTS, both host-wide (one state file under ``/tmp``, shared by every
worktree of this user):

* ``heavy`` — a run with 2+ xdist workers or ``HEAVY_FILES``+ test files. One
  holder; the rest wait in FIFO order, then are refused naming the holder.
* ``browser`` — a run that launches a browser (Playwright / the dev server).

A slot is owned by a RUN, not a process: xdist workers and nested pytest runs
a test spawns carry the controller's run id (``OKURO_TEST_RUN_ID``) and are
members of it, so they never queue behind their own run.

STALE HOLDERS clear themselves: every read drops a record whose pid is gone or
whose pid now belongs to a different process (start time differs).

A HUNG HOLDER is ended (todo 215272f5, measured 2026-11-22: a live test's
cleanup, Browser.close(), never returned; pytest spun at 100 % CPU with no
output for 49 min holding the browser slot and /tmp/okuro-pytest.lock, and
three other runs queued behind it until a person sent SIGINT). A live pid is
not a live run, so the run also publishes its last test progress (``beat``).
Two layers, both keyed on that progress:

* in the run itself (tests/governor_plugin.py): a thread that sees no test
  progress for ``silent_s`` prints :data:`WATCHDOG_MARK` with every thread's
  stack, sends the run SIGINT, and after ``grace_s`` SIGKILLs its process tree;
* in a waiter (:func:`acquire`): a holder whose published progress is older
  than ``silent_s`` plus the in-run watchdog's own window is ended the same way
  from outside (a run stopped, or a thread that never got the GIL).

Every end is kept in the state (``ended``) and shown by ``okuro tests status``.
A holder that publishes no progress (an older checkout's plugin) is never
judged: silence is only measured where progress is reported.

ORPHANED DEV SERVERS are reaped (todo 9e009498): a fixture that starts a server
in its own session (``pnpm dev``) registers it (:func:`adopt_child`); when the
process that started it is gone, the next read of the state SIGTERMs the group.
Measured 2026-11-29: two ``pnpm dev`` from dead pytest runs still served on
random ports after 3-4.6 h.

SHARED KEYS ONLY ADDED. The state file is shared with every checkout, and
older plugins build ``Holder(**record)`` from slot and queue records — so the
watchdog's data lives in its own top-level keys (``beats``, ``ended``,
``children``), which older code reads past and writes back untouched, and a
key is dropped while it is empty.

OWNER OVERRIDES: ``OKURO_TEST_FULL_SPEED=1`` lifts the worker clamp and the
renice (slots still apply — two full suites at once is the failure itself);
``OKURO_TEST_SILENT_S=0`` turns the watchdog off; ``OKURO_TEST_GOVERNOR=off``
disables everything.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import platform
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Iterator, Optional

from okuro.system import file_lock

SLOTS = ("heavy", "browser")

#: Where every okuro test run on the host meets. A fixed /tmp path on POSIX,
#: NOT tempfile.gettempdir(): each run may set its own TMPDIR, and runs that
#: read different state dirs queue behind nobody. Windows has no /tmp; its
#: temp dir stands in.
DEFAULT_STATE_DIR = ("/tmp/okuro-test-governor" if os.name == "posix"
                     else os.path.join(tempfile.gettempdir(), "okuro-test-governor"))

#: The first words of the line a watchdog end prints — the suite gate reads it
#: to name the hang (scripts/full_suite_gate.py invocation_problem).
WATCHDOG_MARK = "okuro test governor: WATCHDOG"

#: Top-level state keys the watchdog adds (dropped while empty; older code
#: reads past them).
_EXTRA_KEYS = ("beats", "ended", "children")
_ENDED_KEPT = 20


# ── Policy ──────────────────────────────────────────────────────────────────

def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


@dataclass(frozen=True)
class Policy:
    enabled: bool = True
    full_speed: bool = False
    max_workers: int = 2           # owner rule 2026-11-14: at most -n 2
    heavy_files: int = 100         # this many test files is a heavy run
    queue_wait_s: int = 900        # how long a run waits for a slot
    busy_load: float = 0.75        # load1 / cpus at which a run gets 1 worker
    state_dir: Path = Path(DEFAULT_STATE_DIR)
    silent_s: int = 900            # no test progress this long ends a holder (0 = off)
    grace_s: int = 30              # SIGINT -> SIGKILL of the tree


def policy() -> Policy:
    """The policy from the environment; every knob has an owner-rule default."""
    return Policy(
        enabled=os.environ.get("OKURO_TEST_GOVERNOR", "on").strip().lower()
        not in ("off", "0", "false", "no"),
        full_speed=os.environ.get("OKURO_TEST_FULL_SPEED", "").strip().lower()
        in ("1", "true", "yes", "on"),
        max_workers=max(1, _env_int("OKURO_TEST_MAX_WORKERS", 2)),
        heavy_files=max(1, _env_int("OKURO_TEST_HEAVY_FILES", 100)),
        queue_wait_s=max(0, _env_int("OKURO_TEST_QUEUE_WAIT", 900)),
        state_dir=Path(os.environ.get("OKURO_TEST_GOVERNOR_DIR") or DEFAULT_STATE_DIR),
        # 900 s: above every per-test cap in the repo (--timeout=300 in the
        # gates, at most mark.timeout(600)), far below the 49 min measured.
        silent_s=max(0, _env_int("OKURO_TEST_SILENT_S", 900)),
        grace_s=max(1, _env_int("OKURO_TEST_KILL_GRACE_S", 30)),
    )


# ── Holders ─────────────────────────────────────────────────────────────────

def _pid_start(pid: int) -> str:
    """The process start time — tells a live holder from a reused pid."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        return stat.rpartition(")")[2].split()[19]   # field 22, after comm
    except (OSError, IndexError):
        try:
            import psutil
            return f"{psutil.Process(pid).create_time():.2f}"
        except Exception:  # noqa: BLE001 — unknown start = compare pid only
            return ""


def _alive(pid: int, start: str) -> bool:
    from okuro.system.pid import pid_exists

    if not pid_exists(pid):   # another user's process still exists
        return False
    return not start or _pid_start(pid) in ("", start)


@dataclass
class Holder:
    run_id: str
    pid: int
    pid_start: str = ""
    worktree: str = ""
    branch: str = ""
    cmd: str = ""
    workers: int = 0
    files: int = 0
    started: float = field(default_factory=time.time)
    since: float = 0.0             # when it got the slot (0 = still queued)

    def alive(self) -> bool:
        return _alive(self.pid, self.pid_start)


def _git_branch(root: Path) -> str:
    try:
        out = subprocess.run(["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"],
                             capture_output=True, text=True, timeout=3)
        return out.stdout.strip() or "?"
    except (OSError, subprocess.SubprocessError):
        return "?"


def holder(run_id: str, root: Path, cmd: str, workers: int, files: int,
           pid: Optional[int] = None) -> Holder:
    pid = os.getpid() if pid is None else pid
    return Holder(run_id=run_id, pid=pid, pid_start=_pid_start(pid),
                  worktree=str(root), branch=_git_branch(root), cmd=cmd[:300],
                  workers=workers, files=files)


# ── The state file ──────────────────────────────────────────────────────────

def _empty() -> dict:
    return {"slots": {s: None for s in SLOTS}, "queue": {s: [] for s in SLOTS}}


@contextmanager
def _locked(pol: Policy, *, sweep: bool = True) -> Iterator[dict]:
    """Read-modify-write the state under an exclusive flock. Dead holders and
    dead waiters are dropped on every read; ``cleared`` lists them.

    ``sweep=False``: no liveness probe at all — no holder, waiter or beat is
    judged dead and no orphan group is probed or reaped. For the in-run
    watchdog thread (:func:`beat`, ``snapshot(sweep=False)``,
    :func:`note_ended`), which runs INSIDE a test process while its tests
    monkeypatch ``os.kill`` / ``os.killpg`` / psutil process-wide (measured
    2026-11-30: the replay suite's SignalGuard answers every ``os.kill(pid,
    0)`` with "no such process", so a sweep from there freed a LIVE run's
    HEAVY slot and its beat; its blocked ``os.killpg(pgid, 0)`` failed the
    replay at teardown). Every other reader keeps sweeping."""
    pol.state_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(pol.state_dir, 0o700)
    except OSError:
        pass
    path = pol.state_dir / "state.json"
    with open(pol.state_dir / "state.lock", "a+") as lock:
        file_lock.lock(lock)
        try:
            try:
                state = json.loads(path.read_text())
            except (OSError, ValueError):
                state = _empty()
            for s in SLOTS:
                state.setdefault("slots", {}).setdefault(s, None)
                state.setdefault("queue", {}).setdefault(s, [])
            cleared: list[dict] = []
            for s in SLOTS if sweep else ():
                rec = state["slots"][s]
                if rec and not Holder(**rec).alive():
                    cleared.append({"slot": s, **rec})
                    state["slots"][s] = None
                live = [r for r in state["queue"][s] if Holder(**r).alive()]
                cleared += [{"slot": s, "queued": True, **r}
                            for r in state["queue"][s] if r not in live]
                state["queue"][s] = live
            if sweep:
                beats = state.get("beats") or {}
                state["beats"] = {rid: b for rid, b in beats.items()
                                  if _alive(int(b.get("pid", 0) or 0), b.get("pid_start", ""))}
                cleared += _reap_orphans(state)
            state["cleared"] = cleared
            yield state
            state.pop("cleared", None)
            for key in _EXTRA_KEYS:
                if not state.get(key):
                    state.pop(key, None)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, indent=1))
            os.replace(tmp, path)
        finally:
            file_lock.unlock(lock)


class SlotBusy(RuntimeError):
    def __init__(self, slot: str, holder: Optional[Holder], position: int, waited: float):
        self.slot, self.holder, self.position, self.waited = slot, holder, position, waited
        super().__init__(refusal(slot, holder, position, waited))


def acquire(slot: str, me: Holder, pol: Optional[Policy] = None, *,
            wait_s: Optional[float] = None, poll_s: float = 2.0,
            on_wait: Optional[Callable[[Optional[Holder], int, float], None]] = None,
            on_cleared: Optional[Callable[[dict], None]] = None,
            on_evict: Optional[Callable[[dict], None]] = None) -> Holder:
    """Take ``slot`` for ``me.run_id``, waiting FIFO up to ``wait_s``.

    Re-entrant per run id: a worker or a nested run of the holding run gets the
    slot back at once. A holder whose published progress went silent for longer
    than ``silent_s`` plus the in-run watchdog's window is ended from here and
    its slots freed (``on_evict`` gets the record). Raises :class:`SlotBusy`
    (holder + queue position) when the wait runs out; ``wait_s=0`` refuses at
    once."""
    pol = pol or policy()
    wait_s = pol.queue_wait_s if wait_s is None else wait_s
    t0 = time.monotonic()
    while True:
        hung: Optional[dict] = None
        with _locked(pol) as st:
            for c in st["cleared"]:
                if on_cleared:
                    on_cleared(c)
            cur = st["slots"][slot]
            if cur and cur["run_id"] != me.run_id and pol.silent_s:
                quiet = silent_for(st, Holder(**cur))
                b = (st.get("beats") or {}).get(cur["run_id"], {})
                ender = int(b.get("ending") or 0)
                busy = ender and ender != me.pid and _alive(ender, "")
                if quiet is not None and quiet > pol.silent_s + 3 * pol.grace_s and not busy:
                    b["ending"] = me.pid          # one waiter ends it, the others wait
                    hung = {**cur, "slot": slot, "silent_s": int(quiet),
                            "doing": b.get("doing", "")}
        if hung is not None:
            _evict(hung, pol, by=me, on_evict=on_evict)
            continue
        with _locked(pol) as st:
            cur = st["slots"][slot]
            if cur and cur["run_id"] == me.run_id:
                st["queue"][slot] = [r for r in st["queue"][slot] if r["run_id"] != me.run_id]
                return Holder(**cur)
            queue = st["queue"][slot]
            ids = [r["run_id"] for r in queue]
            if cur is None and (not ids or ids[0] == me.run_id):
                me.since = time.time()
                st["slots"][slot] = asdict(me)
                st["queue"][slot] = [r for r in queue if r["run_id"] != me.run_id]
                return me
            waited = time.monotonic() - t0
            if me.run_id not in ids:
                position = len(ids) + 1
            else:
                position = ids.index(me.run_id) + 1
            if waited >= wait_s:
                st["queue"][slot] = [r for r in queue if r["run_id"] != me.run_id]
                raise SlotBusy(slot, Holder(**cur) if cur else None, position, waited)
            if me.run_id not in ids:
                queue.append(asdict(me))
            current = Holder(**cur) if cur else None
        if on_wait:
            on_wait(current, position, waited)
        time.sleep(min(poll_s, max(0.05, wait_s - waited)))


def release(run_id: str, pol: Optional[Policy] = None) -> list[str]:
    """Drop every slot and queue entry of ``run_id``; returns the slots freed."""
    pol = pol or policy()
    freed: list[str] = []
    if not (pol.state_dir / "state.lock").exists():
        return freed
    with _locked(pol) as st:
        for s in SLOTS:
            if st["slots"][s] and st["slots"][s]["run_id"] == run_id:
                st["slots"][s] = None
                freed.append(s)
            st["queue"][s] = [r for r in st["queue"][s] if r["run_id"] != run_id]
        (st.get("beats") or {}).pop(run_id, None)
    return freed


def snapshot(pol: Optional[Policy] = None, *, sweep: bool = True) -> dict:
    """The live state (stale entries already cleared), for status surfaces.
    ``sweep=False``: as stored, nothing probed (the in-run watchdog, see
    :func:`_locked`)."""
    pol = pol or policy()
    if not pol.state_dir.exists():
        return _empty()
    with _locked(pol, sweep=sweep) as st:
        return json.loads(json.dumps({k: v for k, v in st.items()
                                      if k != "cleared" and (k not in _EXTRA_KEYS or v)}))


# ── Watchdog ────────────────────────────────────────────────────────────────

def beat(run_id: str, at: float, doing: str, pol: Optional[Policy] = None,
         pid: Optional[int] = None) -> None:
    """Publish ``run_id``'s last test progress (``at``, wall clock) — what a
    waiter measures a holder's silence by. ``pid`` is the run's owner. Never
    sweeps: it is called from the in-run watchdog thread (see :func:`_locked`)."""
    pol = pol or policy()
    pid = os.getpid() if pid is None else pid
    with _locked(pol, sweep=False) as st:
        st.setdefault("beats", {})[run_id] = {
            "at": at, "doing": doing[:300], "pid": pid, "pid_start": _pid_start(pid)}


def silent_for(state: dict, h: Holder, now: Optional[float] = None) -> Optional[float]:
    """Seconds since ``h``'s run last made test progress (or took the slot),
    None when the run publishes no progress — it is then never judged."""
    b = (state.get("beats") or {}).get(h.run_id)
    if not b:
        return None
    now = time.time() if now is None else now
    return now - max(float(b.get("at") or 0.0), h.since or 0.0)


def _tree(pid: int) -> list:
    try:
        import psutil

        proc = psutil.Process(pid)
        return [proc, *proc.children(recursive=True)]
    except Exception:  # noqa: BLE001 — gone, or no psutil: the pid alone
        return []


def end_process(pid: int, *, grace_s: float, exit_code: int = 2) -> str:
    """End a hung run: SIGINT first (pytest prints where it was and tears
    down), then, if it is still there after ``grace_s``, SIGKILL its whole
    process tree — workers, browsers, dev servers, collected BEFORE the SIGINT,
    since a child whose parent died is no longer findable as one. Children a
    run left behind after obeying SIGINT are killed too. Called on ITSELF (the
    in-run watchdog), the last step is ``os._exit(exit_code)`` instead of a
    SIGKILL, so the run still ends with pytest's "interrupted" code. Returns
    what it took."""
    tree = _tree(pid)
    children = [p for p in tree if p.pid != pid]
    itself = pid == os.getpid()
    try:
        os.kill(pid, signal.SIGINT)
    except ProcessLookupError:
        return "already gone"
    deadline = time.monotonic() + grace_s
    while time.monotonic() < deadline:
        if not itself and not _alive(pid, ""):
            break
        time.sleep(0.2)
    else:
        for child in children:
            try:
                child.kill()
            except Exception:  # noqa: BLE001 — already gone
                pass
        if itself:
            sys.stderr.flush()
            os._exit(exit_code)
        try:
            # SIGTERM where there is no SIGKILL (Windows: both terminate)
            os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        except ProcessLookupError:
            pass
        return f"SIGKILL after {int(grace_s)} s (SIGINT did not end it)"
    for child in children:
        try:
            if child.is_running():
                child.kill()
        except Exception:  # noqa: BLE001
            pass
    return "ended by SIGINT"


def note_ended(record: dict, pol: Optional[Policy] = None) -> None:
    """Keep a watchdog end in the state (the last :data:`_ENDED_KEPT`). Never
    sweeps: the in-run watchdog calls it while a test still runs."""
    pol = pol or policy()
    with _locked(pol, sweep=False) as st:
        ended = list(st.get("ended") or [])
        ended.append({**record, "at": time.time()})
        st["ended"] = ended[-_ENDED_KEPT:]


def _evict(hung: dict, pol: Policy, *, by: Holder,
           on_evict: Optional[Callable[[dict], None]] = None) -> None:
    """End a silent holder from outside, free its slots, keep the record."""
    how = end_process(int(hung["pid"]), grace_s=pol.grace_s)
    rec = {"run_id": hung["run_id"], "pid": hung["pid"], "slot": hung["slot"],
           "cmd": hung.get("cmd", ""), "worktree": hung.get("worktree", ""),
           "branch": hung.get("branch", ""), "silent_s": hung["silent_s"],
           "doing": hung.get("doing", ""), "how": how,
           "by": f"waiter pid {by.pid} ({Path(by.worktree).name or '?'})"}
    with _locked(pol) as st:
        for s in SLOTS:
            if st["slots"][s] and st["slots"][s]["run_id"] == hung["run_id"]:
                st["slots"][s] = None
        (st.get("beats") or {}).pop(hung["run_id"], None)
        ended = list(st.get("ended") or [])
        ended.append({**rec, "at": time.time()})
        st["ended"] = ended[-_ENDED_KEPT:]
    if on_evict:
        on_evict(rec)


def under_machine_lock(pid: Optional[int] = None) -> bool:
    """This process runs under ``flock <the machine test lock>`` (the gates,
    and every agent brief) — it holds that lock while it lives."""
    from okuro.system.main_watch import PYTEST_LOCK

    try:
        import psutil

        for parent in psutil.Process(pid or os.getpid()).parents():
            cmd = parent.cmdline()
            if cmd and Path(cmd[0]).name == "flock" and PYTEST_LOCK in cmd:
                return True
    except Exception:  # noqa: BLE001 — unknown: not under it
        return False
    return False


# ── Children a run started in their own session ─────────────────────────────

def adopt_child(pgid: int, what: str, pol: Optional[Policy] = None,
                owner: Optional[int] = None) -> None:
    """Register a process group this process started detached (``pnpm dev``
    with start_new_session): it is SIGTERMed once ``owner`` is gone."""
    pol = pol or policy()
    owner = os.getpid() if owner is None else owner
    with _locked(pol) as st:
        st.setdefault("children", {})[str(pgid)] = {
            "pgid": pgid, "what": what[:200], "owner": owner,
            "owner_start": _pid_start(owner), "since": time.time()}


def drop_child(pgid: int, pol: Optional[Policy] = None) -> None:
    pol = pol or policy()
    if not (pol.state_dir / "state.lock").exists():
        return
    with _locked(pol) as st:
        (st.get("children") or {}).pop(str(pgid), None)


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except AttributeError:       # Windows: no process groups, nothing registered
        return False


def _reap_orphans(state: dict) -> list[dict]:
    """SIGTERM every registered group whose owner is gone; drop the entries
    of groups that are gone. Returns what was reaped, for ``cleared``."""
    reaped: list[dict] = []
    kept: dict = {}
    for key, c in (state.get("children") or {}).items():
        pgid = int(c.get("pgid") or 0)
        if pgid <= 1 or not _group_alive(pgid):
            continue
        if _alive(int(c.get("owner") or 0), c.get("owner_start", "")):
            kept[key] = c
            continue
        try:
            os.killpg(pgid, signal.SIGTERM)
        except (OSError, AttributeError):    # AttributeError: no killpg (Windows)
            pass
        reaped.append({"slot": "child", "pid": pgid, "cmd": c.get("what", ""),
                       "reaped": True})
    state["children"] = kept
    return reaped


# ── One frontend build per tree ─────────────────────────────────────────────

def build_once(tree: Path, built: Optional[Path], argv: list[str], *, timeout: float,
               pol: Optional[Policy] = None) -> Optional[str]:
    """Run ``argv`` in ``tree`` unless ``built`` exists — at most ONE such build
    per tree at a time, host-wide; a process that waited for another's build
    finds ``built`` and runs nothing. ``built=None``: always build (a fresh
    dist), still one at a time. Returns None, or why it failed.

    WHY (todo 42d736e7, measured 2026-11-14): a test module that builds the SPA
    when dist/ is missing does it at IMPORT, so every xdist worker that
    collected it ran its own ``pnpm build`` (``tsc -b && vite build``) into the
    same dist/ — 13 concurrent ``tsc -b`` at -n 12. The worker clamp cut that to
    two, still two builds racing into one folder; a worktree has no dist/ until
    something builds it (2026-11-29: this one had none)."""
    pol = pol or policy()
    if built is not None and built.exists():
        return None
    pol.state_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(str(Path(tree).resolve()).encode()).hexdigest()[:16]
    with open(pol.state_dir / f"build-{key}.lock", "a+") as lock:
        file_lock.lock(lock)
        try:
            if built is not None and built.exists():
                return None                # built by the process we waited for
            try:
                subprocess.run(argv, cwd=tree, check=True, capture_output=True, text=True,
                               timeout=timeout)
            except FileNotFoundError:
                return f"{argv[0]} is not on PATH"
            except subprocess.CalledProcessError as exc:
                return f"`{' '.join(argv)}` failed:\n{exc.stdout}\n{exc.stderr}"
            except subprocess.TimeoutExpired:
                return f"`{' '.join(argv)}` did not finish within {int(timeout)}s"
            return None
        finally:
            file_lock.unlock(lock)


# ── Resource caps ───────────────────────────────────────────────────────────

def clamp_workers(requested, pol: Optional[Policy] = None, *,
                  load1: Optional[float] = None, cpus: Optional[int] = None
                  ) -> tuple[Optional[int], str]:
    """``-n`` after policy: at most ``max_workers``, 1 when the host is busy.

    ``requested`` is xdist's raw value (None, 0, an int, "auto", "logical").
    Returns (value to set, reason — "" when unchanged)."""
    pol = pol or policy()
    if requested in (None, 0, "0") or pol.full_speed:
        return requested, ""
    cpus = cpus or os.cpu_count() or 1
    n = cpus if requested in ("auto", "logical") else int(requested)
    if load1 is None:
        try:  # Windows has no getloadavg: load unknown, as when it fails
            load1 = os.getloadavg()[0] if hasattr(os, "getloadavg") else 0.0
        except OSError:
            load1 = 0.0
    cap, why = pol.max_workers, f"owner policy max {pol.max_workers}"
    if load1 >= pol.busy_load * cpus:
        cap, why = 1, f"host busy: load {load1:.1f} on {cpus} threads"
    if n <= cap:
        return n, ""
    return cap, f"-n {requested} -> {cap} ({why})"


_IOPRIO_SYSCALLS = {"x86_64": (251, 252), "amd64": (251, 252), "aarch64": (30, 31),
                    "arm64": (30, 31)}
_IOPRIO_CLASS_IDLE = 3


def _ioprio(op: int, value: int = 0) -> int:
    nums = _IOPRIO_SYSCALLS.get(platform.machine().lower())
    if not nums or not sys.platform.startswith("linux"):
        return -1
    libc = ctypes.CDLL(None, use_errno=True)
    if op == 0:
        return libc.syscall(nums[0], 1, 0, value)   # IOPRIO_WHO_PROCESS, self
    return libc.syscall(nums[1], 1, 0)


def io_class() -> int:
    """This process's IO scheduling class (3 = idle), -1 when unknown."""
    r = _ioprio(1)
    return r >> 13 if r >= 0 else -1


def lower_priority() -> tuple[int, int]:
    """nice 19 + idle IO class for this process and every child it starts
    (xdist workers, browsers, dev servers inherit both). Returns (nice, io)."""
    try:
        os.setpriority(os.PRIO_PROCESS, 0, 19)
    except (OSError, AttributeError):
        pass
    if _ioprio(0, _IOPRIO_CLASS_IDLE << 13) != 0 and shutil.which("ionice"):
        subprocess.run(["ionice", "-c3", "-p", str(os.getpid())],
                       capture_output=True, timeout=3)
    try:
        nice = os.getpriority(os.PRIO_PROCESS, 0)
    except (OSError, AttributeError):
        nice = 0
    return nice, io_class()


# ── What a run targets ──────────────────────────────────────────────────────

def count_test_files(args: list[str], root: Path) -> int:
    """Test files a run's positional args reach (node ids count their file)."""
    seen: set[Path] = set()
    for arg in args:
        p = Path(arg.split("::", 1)[0])
        p = p if p.is_absolute() else root / p
        if p.is_dir():
            seen.update(p.rglob("test_*.py"))
        elif p.suffix == ".py":
            seen.add(p)
    return len(seen)


# ── Words ───────────────────────────────────────────────────────────────────

def _ago(ts: float) -> str:
    s = max(0, int(time.time() - ts))
    return f"{s // 3600}h{s % 3600 // 60:02d}m" if s >= 3600 else f"{s // 60}m{s % 60:02d}s"


def describe(h: Holder) -> str:
    since = h.since or h.started
    return (f"pid {h.pid} · {Path(h.worktree).name or '?'} · {h.branch} · "
            f"since {time.strftime('%H:%M:%S', time.localtime(since))} ({_ago(since)}) · "
            f"{h.workers or 1} worker(s), {h.files} file(s) · `{h.cmd}`")


def refusal(slot: str, h: Optional[Holder], position: int, waited: float) -> str:
    who = describe(h) if h else f"{position - 1} run(s) queued ahead"
    return (f"okuro test governor: the {slot.upper()} test slot is busy "
            f"(waited {int(waited)}s, you were #{position} in the queue)\n"
            f"  held by: {who}\n"
            f"  options: run only the tests your change touches: pytest --affected\n"
            f"           wait longer: OKURO_TEST_QUEUE_WAIT=<seconds>\n"
            f"           see every run: okuro tests status")


def status_lines(pol: Optional[Policy] = None) -> list[str]:
    pol = pol or policy()
    st = snapshot(pol)
    lines: list[str] = []
    for s in SLOTS:
        cur = st["slots"][s]
        lines.append(f"{s:7} {'idle' if not cur else 'HELD  ' + describe(Holder(**cur))}")
        quiet = silent_for(st, Holder(**cur)) if cur else None
        if quiet is not None:
            doing = (st.get("beats") or {}).get(cur["run_id"], {}).get("doing", "")
            lines.append(f"        last test progress {int(quiet)}s ago"
                         + (f": {doing}" if doing else "")
                         + (f" — the watchdog ends it at {pol.silent_s}s" if pol.silent_s else ""))
        for i, r in enumerate(st["queue"][s], 1):
            h = Holder(**r)
            lines.append(f"        queued #{i}  pid {h.pid} · {Path(h.worktree).name} · "
                         f"{h.branch} · waiting {_ago(h.started)} · `{h.cmd}`")
    for e in (st.get("ended") or [])[-3:]:
        lines.append(f"ended   {time.strftime('%m-%d %H:%M', time.localtime(e.get('at', 0)))} · "
                     f"pid {e.get('pid')} · {Path(e.get('worktree', '')).name or '?'} · "
                     f"silent {e.get('silent_s')}s in {e.get('doing') or '?'} · {e.get('how', '')} "
                     f"· by {e.get('by', '?')}")
    return lines


__all__ = ["SLOTS", "WATCHDOG_MARK", "Policy", "policy", "Holder", "holder", "SlotBusy",
           "acquire", "release", "snapshot", "beat", "silent_for", "end_process",
           "note_ended", "under_machine_lock", "adopt_child", "drop_child", "build_once",
           "clamp_workers", "lower_priority", "io_class", "count_test_files",
           "describe", "refusal", "status_lines"]
