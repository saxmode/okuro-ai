# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: One auto-deploy at a time. A deploy waits its turn on one lock; a deploy queued behind a newer commit's deploy is skipped, because the newer one carries it.
# index:
#   QUEUE_FILE / LOCK_FILE / def queue_path / def lock_path
#   def is_ancestor            (git merge-base --is-ancestor)
#   def request                (record the newest commit asked for, by ancestry)
#   def waiting                (a deploy that asked for its turn and waits now — a hint for a holder)
#   def serving_sha            (the commit that serves now, from current.json)
#   def take_turn              (block on the deploy lock, then run, coalesce or call it superseded)
#   def finished               (mark a deploy as having run)
#   def main                   (CLI for the hook: lock-path | turn | finished)
# AGENT_HEADER_END -->
"""The deploy queue — so merges minutes apart cannot run deploys side by side.

WHY. Every merge into main started its own detached ``okuro-deploy``, and
nothing made the second one wait for the first. Measured in auto-deploy.log:
24 of 419 deploys since 2026-11-01 started while another deploy (< 30 min old)
had not written its verdict. On 2026-11-18 00:46-00:57 four ran at once: they
swapped dist and restarted okuro-orchestrator concurrently, the newest checked
the orchestrator inside another deploy's restart ("nothing listening on port
13333"), dropped its frontend and ended PARTIAL; an older one finished last
(todo c9f9a413).

THE CONTRACT.

* ONE LOCK. The hook opens ``<okuro home>/state/deploy.lock`` on a file
  descriptor of its background shell and hands the descriptor to
  :func:`take_turn`, which blocks on ``flock`` until no other deploy holds it.
  The lock lives on the open file description the shell keeps, so it is held
  until the deploy's shell exits — however it exits — and released by the
  kernel then. No timer decides anything.
* COALESCED TO THE NEWEST. :func:`request` keeps the newest commit any deploy
  asked for, by ANCESTRY (never by arrival time). A deploy whose turn comes
  while a strictly newer commit has been asked for, by a deploy that is still
  alive or has already run, is skipped: the newer one serves everything it
  carries. So a burst of merges ends in one deploy of the newest commit plus
  the one that was already running.
* Stdlib only at import time: the hook runs it as a FILE with the install's
  python or a bare ``python3`` (fresh clone, test tree).
"""

from __future__ import annotations

import argparse
import errno
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Optional

QUEUE_FILE = "deploy-queue.json"
LOCK_FILE = "deploy.lock"

#: The queue is part of the POSIX deploy hook: its turn is ``flock(2)`` on the
#: hook SHELL's descriptor (fd 9), held until that shell exits. Windows has no
#: ``fcntl``, and a ``msvcrt`` lock lives on one process's handle — it would end
#: when ``take_turn`` returns and let the next deploy run beside this one.
POSIX_ONLY = "the deploy queue locks with flock(2) on the deploy hook's shell descriptor — POSIX only"


def _home() -> Path:
    env = os.environ.get("OKURO_HOME")
    return Path(env) if env else Path.home() / ".okuro"


def queue_path() -> Path:
    return _home() / "state" / QUEUE_FILE


def lock_path() -> Path:
    return _home() / "state" / LOCK_FILE


def is_ancestor(repo: Path, a: str, b: str) -> Optional[bool]:
    """Whether commit ``a`` is an ancestor of (or equal to) ``b``; None when
    git cannot tell (an unknown sha, not a repo)."""
    try:
        r = subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", a, b],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode == 0:
        return True
    if r.returncode == 1:
        return False
    return None


def _alive(pid: Optional[int]) -> bool:
    """``pid_exists`` — never signal 0, which on Windows terminates the holder it checks."""
    from okuro.system.pid import pid_exists

    return pid_exists(pid)


class _QueueFile:
    """The queue record, read and written under its own short lock."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._fd: Optional[int] = None

    def __enter__(self) -> dict:
        if sys.platform == "win32":
            raise OSError(errno.ENOSYS, POSIX_ONLY)
        import fcntl

        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fd = os.open(str(self.path) + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(self._fd, fcntl.LOCK_EX)
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        self.data = data if isinstance(data, dict) else {}
        return self.data

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if exc_type is None:
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.data, indent=1, sort_keys=True), encoding="utf-8")
                os.replace(tmp, self.path)
        finally:
            if self._fd is not None:
                os.close(self._fd)  # releases the flock


def request(repo: Path, sha: str, *, pid: int, now: Optional[float] = None,
            path: Optional[Path] = None) -> dict:
    """Record that ``sha`` asked to be deployed. It becomes the newest when
    there is none, when the recorded one is unknown to git, or when ``sha``
    descends from it. Returns the record's ``newest`` entry."""
    now = time.time() if now is None else now
    with _QueueFile(path or queue_path()) as q:
        cur = q.get("newest") if isinstance(q.get("newest"), dict) else {}
        # Same commit again (a manual re-deploy): this run owns it. A recorded
        # commit git does not know (None) is stale, never a reason to wait.
        take = (not cur.get("sha") or cur["sha"] == sha
                or is_ancestor(repo, cur["sha"], sha) is not False)
        if take:
            q["newest"] = {"sha": sha, "pid": pid, "at": now, "state": "queued"}
        return dict(q["newest"])


def waiting(path: Optional[Path] = None) -> Optional[str]:
    """The commit of a deploy that asked for its turn and waits for the lock
    now — its process alive, not yet running — or None. Read without the
    queue's lock: a hint for a holder deciding to let go (the watch after
    merge stops its browser verdicts at the next file for it), never a
    decision of the queue's own."""
    try:
        q = json.loads((path or queue_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    cur = q.get("newest") if isinstance(q, dict) else None
    if isinstance(cur, dict) and cur.get("state") == "queued" and cur.get("sha") and _alive(cur.get("pid")):
        return str(cur["sha"])
    return None


def serving_sha() -> Optional[str]:
    """The commit that serves now (okuro.system.serving's current.json), or
    None — read here, stdlib only, the way serving.current() reads it."""
    serving = _home() / "run" / "serving"
    try:
        data = json.loads((serving / "current.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    sha = data.get("sha") if isinstance(data, dict) else None
    tree = Path(str(data.get("path") or "")) if isinstance(data, dict) else None
    if not sha or tree is None or not (tree / ".okuro-serving.json").is_file():
        return None
    return str(sha)


def _decide(repo: Path, sha: str, *, pid: int, now: float, path: Path) -> tuple[str, Optional[str]]:
    # Older than what serves (a manual run of an old commit, a deploy whose
    # newer sibling ran first): decided HERE, before any step — migrating with
    # an older tree's code against a newer store raises
    # MigrationNewerThanCodeError, and a drain for nothing refuses calls.
    cur = serving_sha()
    if cur and cur != sha and is_ancestor(repo, sha, cur) is True:
        return "superseded", cur
    with _QueueFile(path) as q:
        cur = q.get("newest") if isinstance(q.get("newest"), dict) else {}
        newer = cur.get("sha")
        if newer and newer != sha and is_ancestor(repo, sha, newer) is True:
            # Strictly newer. It carries this commit only if it will really
            # run: its deploy is alive (queued behind us, or running) or ran.
            if cur.get("state") in ("running", "ran") or _alive(cur.get("pid")):
                return "coalesced", newer
        if newer == sha or not newer:
            q["newest"] = {**cur, "sha": sha, "pid": pid, "at": cur.get("at", now),
                           "state": "running"}
        q["running"] = {"sha": sha, "pid": pid, "since": now}
        return "run", None


def take_turn(fd: int, repo: Path, sha: str, *, pid: int,
              say: Callable[[str], None] = lambda _l: None,
              clock: Callable[[], float] = time.time,
              path: Optional[Path] = None) -> tuple[str, Optional[str]]:
    """Wait for the deploy lock on ``fd``, then say whether to run.

    Returns ``("run", None)``, ``("coalesced", <newer sha>)`` (a newer
    commit's deploy carries this one) or ``("superseded", <serving sha>)`` (a
    newer commit already serves). Blocks for as
    long as another deploy holds the lock — that deploy ends on its own steps
    (its drain says why it waits), never on a timer here.
    """
    if sys.platform == "win32":
        raise OSError(errno.ENOSYS, POSIX_ONLY)
    import fcntl

    path = path or queue_path()
    request(repo, sha, pid=pid, now=clock(), path=path)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        try:
            running = json.loads(path.read_text(encoding="utf-8")).get("running") or {}
        except (OSError, ValueError, AttributeError):
            running = {}
        who = running.get("sha")
        since = running.get("since")
        when = (f", running since {time.strftime('%H:%M:%S', time.localtime(since))}"
                if isinstance(since, (int, float)) else "")
        if who:
            say(f"deploy {sha[:9]} queued behind deploy {str(who)[:9]}{when} — one deploy at a time")
        else:
            # Held with no deploy running: the watch after merge holds deploys
            # off while its browser verdicts run (full_suite_gate.deploys_held).
            say(f"deploy {sha[:9]} waits: no deploy is recorded as running — the deploy lock is held by the "
                f"watch-after-merge browser verdicts (~/.okuro/gates/watch-after-merge.log)")
        t0 = clock()
        fcntl.flock(fd, fcntl.LOCK_EX)
        say(f"deploy {sha[:9]} takes its turn after {clock() - t0:.0f} s")
    return _decide(repo, sha, pid=pid, now=clock(), path=path)


def finished(sha: str, *, path: Optional[Path] = None) -> None:
    """Mark ``sha``'s deploy as having run (called before its verdict line)."""
    with _QueueFile(path or queue_path()) as q:
        cur = q.get("newest") if isinstance(q.get("newest"), dict) else None
        if cur and cur.get("sha") == sha:
            cur["state"] = "ran"
        if isinstance(q.get("running"), dict) and q["running"].get("sha") == sha:
            q.pop("running", None)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="deploy_queue.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("lock-path", help="print the deploy lock file's path")
    t = sub.add_parser("turn", help="wait for this deploy's turn; print 'run' or 'coalesced <sha>'")
    t.add_argument("--sha", required=True)
    t.add_argument("--fd", type=int, required=True)
    t.add_argument("--repo", required=True)
    t.add_argument("--log", default=None)
    f = sub.add_parser("finished", help="mark a deploy as having run")
    f.add_argument("--sha", required=True)
    args = ap.parse_args(argv)

    if args.cmd == "lock-path":
        p = lock_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        print(p)
        return 0
    if args.cmd == "finished":
        finished(args.sha)
        return 0

    def say(line: str) -> None:
        if not args.log:
            return
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(args.log, "a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}]   {line}\n")

    verdict, newer = take_turn(args.fd, Path(args.repo), args.sha, pid=os.getppid(), say=say)
    print("run" if verdict == "run" else f"{verdict} {newer}")
    return 0


if __name__ == "__main__":
    # Run as a file, sys.path[0] is this directory, whose module names would
    # shadow real packages; this module needs none of them.
    _here = Path(__file__).resolve().parent
    sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _here]
    sys.exit(main())
