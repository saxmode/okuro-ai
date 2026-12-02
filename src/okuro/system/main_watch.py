# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Watch after merge — the STORED main-failure list (the one baseline
#   the nightly gates and the per-merge watch both read), the pure decisions
#   over a run (truth-filtered diff, dedup, re-baseline), the coalescing queue,
#   and the daemon tick that starts the detached worker.
# index:
#   PYTEST_LOCK / def gates_dir / def store_path / def queue_path / def watch_lock_path
#   def load / def save / def update            (the store, flock-serialized)
#   def known_ids / def mark_known / def forget_known
#   def strip_group / def parse_results / def red_ids / def first_failing_line
#   class Rerun / class Report / def judge      (one run -> new store + report)
#   def green_path / def load_green / def seen_passing / def record_green
#                                                (each id's last green run: the
#                                                 start of a new red's range)
#   def deploy_in_flight
#   def enqueue_head / def take_pending / def has_pending / def pending_sha / def requeue
#   def worker_running / def launch_worker / def tick
#   def open_alerts                              (the bell's detector)
# AGENT_HEADER_END -->
"""Watch after merge: keep okuro main green without blocking anyone.

OWNER RULING (decision ccce091e, 2026-10-14). After every merge into main a
background job runs tests under the shared lock, diffs them against the
STORED main-failure list, and posts a bell + todo naming the merge commit that
turned each id red. Merges are never blocked. Rejected: a pre-merge gate
(merges wait, flaky browser tests block) and a nightly-only sweep (up to a day
red, attribution by bisect).

NARROWED 2026-10-27 (owner): "the suite does not even walk after a merge …
run tests that are directly affected by the changes. the full suite must only
run, before push." The job runs only the directly affected test files
(okuro.system.affected_tests); such a run is never ``complete``, so it heals
what it sees passing but never re-baselines or calls main green.

ONE BASELINE. The list of ids allowed to fail used to be ``BASELINE`` in
``scripts/full_suite_gate.py`` — code, so changing it took a commit on main,
and nothing could re-baseline it after a green run. It lives here now, in
``~/.okuro/gates/main-failures.json``, and the nightly ``full-suite`` /
``browser-gates`` tasks read the same ``known`` map the watch does.

WHY A JSON FILE AND NOT A TABLE. The gate is a script that must still reach a
verdict when the brain cannot be written (its reporting is best-effort by
construction), it already keeps its records as JSON beside this file, and a
table would need a migration that every install applies on deploy for data
only this machine's source checkout ever has. Writes are serialized by a flock
and land atomically (tmp + rename), so the owner's ``--mark-known`` and a
finishing watch run can never interleave.

THE BASELINE NEVER GROWS BY ITSELF. A new red is alerted, never absorbed. The
list only shrinks automatically (an entry seen passing leaves; a complete green
run re-baselines to exactly what is still red, which is a subset of what was
known), and grows only when the owner marks an id known.

TRUTH FILTER. Measured 2026-10-13/14: parallel unlocked runs from other
sessions made tests/web, prism e2e and bridge ids fail under load (memories
360caadc, 93c74989). So every red id is re-run ALONE, serially, under the lock,
before it counts. Red alone = new red. Passes alone = load-flake: recorded,
never alerted.

EACH ID'S LAST GREEN RUN (2026-11-28, plan acc084dd row A4). An alert names the
commits since the last green run, and ``last_green`` is set only by a COMPLETE
green run — which nothing has made since 2026-10-27: the watch is affected-only
(never complete) and the pre-push suite writes its own record, not this store.
So every main-red todo said "No green run is recorded yet". A whole-suite green
is the wrong unit anyway: what narrows a red is the last commit THAT test passed
at. Every finished watch run therefore records, per id it saw passing, the sha
(``main-green.json``, apart from the store so the bell's every-tick read stays
small), and a new red's range starts there.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator, Optional

from okuro.system import file_lock

#: The lock every okuro pytest run shares (memory 93c74989 — voluntary for
#: humans, always taken by the gates). A fixed /tmp path on POSIX, NOT
#: tempfile.gettempdir(): a test run sets its own TMPDIR, and two runs locking
#: two files exclude nothing. Windows has no /tmp; its temp dir stands in.
PYTEST_LOCK = ("/tmp/okuro-pytest.lock" if os.name == "posix"
               else os.path.join(tempfile.gettempdir(), "okuro-pytest.lock"))

#: Commits listed in an alert's range before it says "and N more".
RANGE_LIST_MAX = 15

#: A deploy that started but logged no verdict is "in flight" only while the
#: log still moves; after this long it was killed (reboot) and is ignored.
DEPLOY_STALE_S = 45 * 60

#: The transient systemd unit the worker runs in.
WORKER_UNIT = "okuro-watch-after-merge"

#: Environment the worker inherits from the daemon, so the watch runs the
#: suite exactly as the nightly gates do (same PATH for pnpm, same GPU view).
_PASS_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "CUDA_VISIBLE_DEVICES",
             "VIRTUAL_ENV", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")


def gates_dir() -> Path:
    env = os.environ.get("OKURO_HOME")
    return (Path(env) if env else Path.home() / ".okuro") / "gates"


def store_path() -> Path:
    return gates_dir() / "main-failures.json"


def queue_path() -> Path:
    return gates_dir() / "watch-queue.json"


def watch_lock_path() -> Path:
    return gates_dir() / "watch.lock"


def log_path() -> Path:
    return gates_dir() / "watch-after-merge.log"


def green_path() -> Path:
    return gates_dir() / "main-green.json"


def _now() -> str:
    from okuro.clock import utc_iso

    return utc_iso()


# ── the store ────────────────────────────────────────────────────────────────

def _empty() -> dict:
    return {"version": 1, "known": {}, "alerted": {}, "flakes": {},
            "last_green": None, "last_run": None}


def _read_json(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    return data if isinstance(data, dict) else None


def _write_json(path: Path, data: dict) -> None:
    """Atomic: a reader never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


@contextmanager
def _flock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as fh:
        file_lock.lock(fh)
        try:
            yield
        finally:
            file_lock.unlock(fh)


def load(path: Optional[Path] = None) -> dict:
    """The store; an absent file is the empty list (main green, nothing known).

    A file that exists but does not parse RAISES: reading it as empty would
    silently drop every known id and every open alert.
    """
    data = _read_json(path or store_path())
    store = _empty()
    if data:
        store.update(data)
    return store


def save(store: dict, path: Optional[Path] = None) -> None:
    _write_json(path or store_path(), store)


@contextmanager
def update(path: Optional[Path] = None) -> Iterator[dict]:
    """Read-modify-write under the store's own lock."""
    p = path or store_path()
    with _flock(p.with_name(p.name + ".lock")):
        store = load(p)
        yield store
        save(store, p)


def known_ids(store: Optional[dict] = None) -> set[str]:
    return set((store if store is not None else load())["known"])


def mark_known(node: str, reason: str, by: str = "owner", sha: str = "",
               path: Optional[Path] = None) -> dict:
    """The owner accepts ``node`` as allowed to fail. Its bell clears; its todo
    stays open — accepting a red is not fixing it."""
    node = strip_group(node)
    with update(path) as store:
        store["known"][node] = {"reason": reason, "by": by, "at": _now(), "sha": sha}
        dropped = store["alerted"].pop(node, None)
    return {"known": node, "was_alerted": dropped is not None}


def forget_known(node: str, path: Optional[Path] = None) -> bool:
    with update(path) as store:
        return store["known"].pop(strip_group(node), None) is not None


# ── reading pytest output ────────────────────────────────────────────────────

_OUTCOMES = "PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS"
#: ``[gw3] [ 12%] FAILED tests/x.py::t@live-browser`` (-v under xdist)
_XDIST = re.compile(rf"^\[gw\d+\] \[\s*\d+%\] ({_OUTCOMES}) (\S+)", re.M)
#: ``tests/x.py::t FAILED   [ 12%]`` (-v, serial)
_SERIAL = re.compile(rf"^(\S+::\S+) ({_OUTCOMES})\b", re.M)
#: ``FAILED tests/x.py::t - msg`` / ``ERROR tests/x.py`` (the -ra summary)
_SUMMARY = re.compile(r"^(FAILED|ERROR) (\S+)", re.M)
_RED = ("FAILED", "ERROR")


def strip_group(node: str) -> str:
    """``tests/x.py::t[a@b]@browser:tests/x.py`` -> ``tests/x.py::t[a@b]``.

    Under ``--dist loadgroup`` pytest-xdist prints every grouped id with
    ``@<group>`` appended (``@live-browser``, ``@browser:<module>``, conftest).
    The same test would otherwise be two ids depending on how it was run. Only
    an ``@`` AFTER the last ``]`` is a suffix: a parametrize id may hold one.
    """
    at = node.rfind("@")
    if at > node.rfind("]") and "::" in node[:at]:
        return node[:at]
    return node


def parse_results(text: str) -> dict[str, str]:
    """Every id the output names, with its outcome; red wins over green.

    Read from the per-test ``-v`` lines as well as the summary, because an
    xdist INTERNALERROR once ate the whole summary — the progress lines were
    all that was left. A test that passed and then errored in teardown prints
    both; it is red.
    """
    out: dict[str, str] = {}

    def put(node: str, outcome: str) -> None:
        node = strip_group(node)
        if out.get(node) in _RED and outcome not in _RED:
            return
        out[node] = outcome

    for outcome, node in _XDIST.findall(text):
        put(node, outcome)
    for node, outcome in _SERIAL.findall(text):
        put(node, outcome)
    for outcome, node in _SUMMARY.findall(text):
        put(node, outcome)
    return out


def red_ids(results: dict[str, str]) -> set[str]:
    return {n for n, o in results.items() if o in _RED}


def first_failing_line(text: str, node: str = "") -> str:
    """The first ``E   …`` line pytest printed, else the summary message."""
    for line in text.splitlines():
        if line.startswith("E  ") and line[1:].strip():
            return line[1:].strip()[:300]
    for line in text.splitlines():
        m = re.match(r"^(?:FAILED|ERROR) (\S+) - (.*)$", line)
        if m and (not node or strip_group(m.group(1)) == node):
            return m.group(2).strip()[:300]
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return lines[-1][:300] if lines else "(no output)"


# ── the decision ─────────────────────────────────────────────────────────────

@dataclass
class Rerun:
    """One red id, re-run alone. verdict: red | pass | vanished | incomplete
    (the re-run itself did not run — governor refusal, crash, signal — so it
    is evidence of nothing; ``first_line`` says why)."""

    verdict: str
    first_line: str = ""


@dataclass
class Report:
    sha: str
    status: str                       # green | red | incomplete | stopped (at a file boundary: no verdict)
    new: dict[str, dict] = field(default_factory=dict)       # id -> alert entry
    still_red: list[str] = field(default_factory=list)       # already alerted
    known_red: list[str] = field(default_factory=list)
    flakes: list[str] = field(default_factory=list)
    vanished: list[str] = field(default_factory=list)
    healed_known: list[str] = field(default_factory=list)
    healed_alerts: dict[str, Optional[str]] = field(default_factory=dict)  # id -> todo
    unproven: list[str] = field(default_factory=list)     # re-run did not run
    incomplete: list[str] = field(default_factory=list)   # why the run did not finish


def judge(store: dict, *, sha: str, results: dict[str, str], reruns: dict[str, Rerun],
          complete: bool, commit_range: dict, at: str = "",
          finished: bool = True, ranges: Optional[dict[str, dict]] = None) -> Report:
    """Apply one watch run to the store, in place. Pure: no I/O.

    ``results``   every id the run named -> outcome (``parse_results``)
    ``reruns``    every red id of the run, re-run alone
    ``complete``  the run covered the whole suite; only a complete run can
                  prove an id absent, re-baseline, or be green
    ``finished``  every pytest invocation and re-run RAN TO COMPLETION. An
                  unfinished run is never green and heals nothing — no known
                  entry dropped, no alert closed, no last green (2026-11-18: a
                  run the test governor refused still looked judgeable)
    ``commit_range`` {"from": sha|None, "to": sha, "commits": [...]} since the
                  last green run — the alert's attribution
    ``ranges``    id -> the same shape since THAT id was last seen passing
                  (``load_green``); it wins over ``commit_range`` for its id
    """
    at = at or _now()
    complete = complete and finished
    known, alerted, flakes = store["known"], store["alerted"], store["flakes"]

    confirmed = {n: r for n, r in reruns.items() if r.verdict == "red"}
    flaky = sorted(n for n, r in reruns.items() if r.verdict == "pass")
    vanished = sorted(n for n, r in reruns.items() if r.verdict == "vanished")
    passed = {n for n, o in results.items() if o == "PASSED"} | set(flaky)

    unproven = sorted(n for n, r in reruns.items() if r.verdict == "incomplete")
    rep = Report(sha=sha, status="incomplete", flakes=flaky, vanished=vanished,
                 unproven=unproven)

    for n in flaky:
        f = flakes.setdefault(n, {"count": 0})
        f.update(count=int(f.get("count", 0)) + 1, last_sha=sha, last_at=at)

    # Healing. Seen passing always counts. A COMPLETE run also proves absence:
    # an alerted id it did not confirm red is gone (fixed, renamed, deleted).
    healed_alerts = ({n for n in alerted if n in passed or (complete and n not in confirmed)}
                     if finished else set())
    for n in sorted(healed_alerts):
        rep.healed_alerts[n] = alerted.pop(n).get("todo_id")
    healed_known = {n for n in known if n in passed} if finished else set()
    for n in sorted(healed_known):
        known.pop(n)
    rep.healed_known = sorted(healed_known)

    rep.known_red = sorted(n for n in confirmed if n in known)
    rep.still_red = sorted(n for n in confirmed if n in alerted)
    for n in sorted(confirmed):
        if n in known or n in alerted:
            continue
        rng = (ranges or {}).get(n) or commit_range
        entry = {"sha": sha, "at": at, "first_line": confirmed[n].first_line,
                 "range_from": rng.get("from"),
                 "commits": list(rng.get("commits") or []),
                 "todo_id": None}
        alerted[n] = entry
        rep.new[n] = entry

    beyond = [n for n in confirmed if n not in known]
    if complete:
        rep.status = "red" if beyond else "green"
    if rep.status == "green":
        # Re-baseline: exactly what is still red, a subset of what was known.
        for n in [n for n in known if n not in confirmed]:
            known.pop(n)
            rep.healed_known.append(n)
        store["last_green"] = {"sha": sha, "at": at}

    store["last_run"] = {
        "sha": sha, "at": at, "status": rep.status, "complete": complete,
        "red_in_run": len(red_ids(results)), "confirmed": sorted(confirmed),
        "new": sorted(rep.new), "flakes": flaky, "vanished": vanished,
        "unproven": unproven,
    }
    return rep


# ── each id's last green run ─────────────────────────────────────────────────

def load_green(path: Optional[Path] = None) -> dict:
    """``{"version", "since", "ids": {id: sha}}`` — the commit each id was last
    seen passing at; ``since`` is when the first run was recorded. An absent
    file is an empty record (nothing seen yet)."""
    data = _read_json(path or green_path())
    green = {"version": 1, "since": None, "ids": {}}
    if data:
        green.update(data)
    return green


def seen_passing(results: dict[str, str], reruns: dict[str, Rerun]) -> set[str]:
    """Every id this run proved green at its commit: PASSED in the run, or
    passing when re-run alone (a load-flake passes on that code)."""
    return ({n for n, o in results.items() if o == "PASSED"}
            | {n for n, r in reruns.items() if r.verdict == "pass"})


def record_green(ids: set[str], sha: str, *, at: str = "",
                 path: Optional[Path] = None) -> int:
    """Stamp ``sha`` on every id in ``ids``. Called for a FINISHED run only — an
    unfinished one is evidence of nothing, the same rule as its healing."""
    p = path or green_path()
    with _flock(p.with_name(p.name + ".lock")):
        green = load_green(p)
        green["since"] = green.get("since") or at or _now()
        for n in ids:
            green["ids"][n] = sha
        _write_json(p, green)
    return len(ids)


# ── the deploy that precedes a run ───────────────────────────────────────────

_DEPLOY_START = re.compile(r"^\[[^\]]+\] deploy (\S+) — ", re.M)
_DEPLOY_END = re.compile(r"^\[[^\]]+\] deploy (\S+) (?:done|PARTIAL)\b", re.M)


def deploy_in_flight(log_text: str, log_age_s: float) -> list[str]:
    """Short shas whose deploy started and has not logged its verdict yet.

    okuro-deploy writes "deploy <sha> — …" first and "deploy <sha> done" or
    "… PARTIAL — …" last. The suite should run on what the deploy left (the
    rebuilt frontend, the applied migrations), so a run waits these out. A log
    untouched for DEPLOY_STALE_S belongs to a deploy that was killed.
    """
    if log_age_s > DEPLOY_STALE_S:
        return []
    started: list[tuple[int, str]] = [(m.start(), m.group(1)) for m in _DEPLOY_START.finditer(log_text)]
    ended: list[tuple[int, str]] = [(m.start(), m.group(1)) for m in _DEPLOY_END.finditer(log_text)]
    open_: list[str] = []
    for pos, sha in started:
        if not any(e_sha == sha and e_pos > pos for e_pos, e_sha in ended):
            open_.append(sha)
    return open_


# ── the queue: coalescing ────────────────────────────────────────────────────

def enqueue_head(head: str, path: Optional[Path] = None) -> bool:
    """Record a new main head. Returns True when it changed.

    ONE slot, overwritten: merges that land while a run is going leave ONE
    follow-up run on the newest sha, never one per merge. The range in its
    alert covers every merge in between.
    """
    p = path or queue_path()
    with _flock(p.with_name(p.name + ".lock")):
        q = _read_json(p) or {}
        if q.get("seen") == head:
            return False
        q.update(seen=head, pending=head, queued_at=_now())
        _write_json(p, q)
        return True


def take_pending(path: Optional[Path] = None) -> Optional[str]:
    p = path or queue_path()
    with _flock(p.with_name(p.name + ".lock")):
        q = _read_json(p) or {}
        sha = q.get("pending")
        if sha:
            q["pending"] = None
            q["taken_at"] = _now()
            _write_json(p, q)
        return sha


def has_pending(path: Optional[Path] = None) -> bool:
    return bool(pending_sha(path))


def pending_sha(path: Optional[Path] = None) -> Optional[str]:
    """The main head queued for the next run, or None (a run reads it at each file boundary:
    a newer one supersedes it)."""
    return (_read_json(path or queue_path()) or {}).get("pending") or None


def requeue(sha: str, path: Optional[Path] = None) -> bool:
    """Queue ``sha`` again when nothing is queued — a run that stopped for a deploy resumes
    after it. A newer head already queued wins (the queue keeps ONE slot, the newest). Returns
    True when it queued."""
    p = path or queue_path()
    with _flock(p.with_name(p.name + ".lock")):
        q = _read_json(p) or {}
        if q.get("pending"):
            return False
        q.update(pending=sha, queued_at=_now(), requeued=True)
        _write_json(p, q)
        return True


# ── the worker ───────────────────────────────────────────────────────────────

def worker_running(lock: Optional[Path] = None) -> bool:
    """The worker holds WATCH_LOCK for its whole life; probe it, never wait."""
    p = lock or watch_lock_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a") as fh:
        try:
            file_lock.lock(fh, blocking=False)
        except BlockingIOError:
            return True
        file_lock.unlock(fh)
        return False


def worker_argv(repo: Path, python: str = "") -> list[str]:
    return [python or sys.executable, str(repo / "scripts" / "full_suite_gate.py"), "--watch"]


def launch_worker(repo: Path, *, python: str = "",
                  run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> str:
    """Start the worker so that nothing that started it can take it down.

    A transient systemd user unit, not a child: okuro-daemon is restarted by
    every deploy, and a restart kills its whole cgroup — a 40-minute suite
    started as the daemon's child would die at the next merge. Where there is
    no systemd (macOS), a new session is the best available.
    """
    log = log_path()
    log.parent.mkdir(parents=True, exist_ok=True)
    argv = worker_argv(repo, python)
    if shutil.which("systemd-run"):
        env = [f"--setenv={k}={os.environ[k]}" for k in _PASS_ENV if k in os.environ]
        env += [f"--setenv={k}={v}" for k, v in os.environ.items() if k.startswith("OKURO_")]
        proc = run(["systemd-run", "--user", "--quiet", "--collect",
                    f"--unit={WORKER_UNIT}", f"--working-directory={repo}",
                    f"--property=StandardOutput=append:{log}",
                    f"--property=StandardError=append:{log}",
                    *env, "--", *argv],
                   capture_output=True, text=True)
        if proc.returncode == 0:
            return "systemd-run"
        return f"systemd-run refused (exit {proc.returncode}): {(proc.stderr or '').strip()[:200]}"
    with open(log, "ab") as fh:
        subprocess.Popen(argv, cwd=repo, stdout=fh, stderr=fh, stdin=subprocess.DEVNULL,
                         start_new_session=True)
    return "session"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                          text=True).stdout.strip()


def tick(repo: Path, *, launch: Callable[[Path], str] = launch_worker) -> dict:
    """The daemon's every-two-minutes look at main. Cheap: two git reads.

    WHY A DAEMON TICK AND NOT THE MERGE HOOK. Three properties the hook lacks:
    (1) a merge that never runs post-merge still lands — a hook not yet
    re-installed (install.py COPIES hooks; the tracked and installed
    okuro-deploy-guard differ today), a merge done from another tool; the tick
    compares STATE, so a missed event heals at the next tick; (2) the worker
    gets the daemon's environment, the one the nightly gates already run in,
    not whatever shell the merging agent had; (3) test-only merges never reach
    okuro-deploy (post-merge filters on src/okuro), yet they are exactly the
    merges that add a red test.
    """
    if _git(repo, "rev-parse", "--abbrev-ref", "HEAD") != "main":
        return {"ran": False, "why": "the checkout is not on main"}
    head = _git(repo, "rev-parse", "HEAD")
    if not head:
        return {"ran": False, "why": "git rev-parse HEAD failed"}
    queued = enqueue_head(head)
    out = {"ran": True, "head": head[:9], "queued": queued, "launched": None}
    if has_pending() and not worker_running():
        out["launched"] = launch(repo)
    return out


# ── the bell ─────────────────────────────────────────────────────────────────

def open_alerts(store: Optional[dict] = None) -> list[dict]:
    """One entry per alerted id, for the health bell. Empty when main is green.

    The bell persists nothing: it shows an id exactly as long as the store
    holds it alerted, so it clears itself when the id passes or is marked known.
    """
    try:
        s = store if store is not None else load()
    except ValueError:
        return [{"id": "", "unreadable": str(store_path())}]
    return [{"id": n, **e} for n, e in sorted(s["alerted"].items())]
