# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: CAPABILITY SNAPSHOT of a ComfyUI runtime revision — what its
#          runtime ITSELF reported: the whole /object_info verbatim,
#          /system_stats (ComfyUI / python / torch, devices), when, from which
#          runtime, and the home's git commit + each custom-node pack's commit
#          — with its PROVENANCE: "bound" only when the home's commits read
#          before and after the request are complete and equal, the process
#          answering is the same (pid + start time) before and after, and it
#          started after the home's last change; anything else "unknown",
#          never current. Stored as two files in the revision's home: the
#          latest and the previous DIFFERENT one. Read without a lease, a GPU
#          or a start (CLI `okuro comfy revision show | diff`, MCP
#          comfy_install revision_action show | diff); every answer says
#          whether it is current, stale or unknown.
#          OFF okuro's start/stop path: the runtime manager only notifies
#          (notify = a put on a queue); one thread here takes the captures,
#          every read bounded as a whole. On demand: snapshot_now (may START
#          a runtime through okuro; never stops one).
#          Never okuro's own model of a runtime: no node or model name here.
# index:
#   constants · class SnapshotError / SnapshotMissing
#   which revision: def instance_of · def revision_for_runtime · def runtimes_for ·
#                   def all_runtime_specs
#   identity: def git_state (git files + their change time; errors = unreadable)
#   capture: class Snapshotter (queue + one thread) · def notify · def start_worker ·
#            def take (bounded reads, provenance) · def after_start · def snapshot_now
#   store: def store (latest + previous different, never without a latest) · def load
#   read: def query (summary | classes | node | input) · def compare (diff) ·
#         def freshness · def render
# AGENT_HEADER_END -->
"""Capability snapshots of ComfyUI runtime revisions.

**Why.** An agent planning a model must know whether a revision has the node
classes and loader options the model needs (a loader's ``type`` list, say)
BEFORE anything runs — and starting a runtime to ask means a GPU lease.
ComfyUI answers that question itself in ``/object_info``; this module keeps
its last answer per revision so the question costs a file read.

**What is stored.** Exactly what the runtime said, plus where and when it
said it. ``<home>/okuro-snapshot.json`` is the latest; ``okuro-snapshot.
previous.json`` is the last one that DIFFERED (another ``/object_info`` or
another git state): a restart that changed nothing refreshes the latest's
``taken_at`` and keeps the previous, so a diff always shows the last change.

**Off the lifecycle.** okuro's start and stop are untouched: after a healthy
start the runtime manager calls :func:`notify` — a dict write and a put on an
unbounded queue, no lock held, no I/O, no wait. One thread
(:class:`Snapshotter`) works the queue off, so at most one capture runs at a
time and starts that arrive meanwhile coalesce into one more capture. Every
HTTP read is bounded as a whole (its own thread, joined with the deadline;
past it the socket is shut down) and by a byte cap — refused, never cut.

**Provenance.** A process runs the code that was on disk when it started.
Without a record of the start, okuro ties the answer to the code by reading,
before and after the request, the commits of the home and its packs and the
process (pid + start time from ``/proc``): ``bound`` only when both reads
are complete and equal, the process is the same, and it started after the
newest change of those git files, of the pack set (the ``custom_nodes``
dir) and of its instance env file — a change being the later of mtime and
ctime, so a copy that keeps old mtimes cannot hide one. Anything else is
``unknown`` — reported, never called current.

**Why the home, not the comfy_revisions row.** A snapshot is ~3-4 MB of JSON
(measured 2026-10-21: 1,515 and 1,540 node classes, 3.9 / 3.3 MB). The row
is read on every runtime-manager pass (``runtime_specs``); two such blobs
per row would ride along each time. The home is where the lock
(``okuro-install.json``) already lives, it is one per revision, and the
snapshot goes when the home goes.

**Deferred.** Two instances that run ONE home with different ComfyUI flags
(e.g. custom nodes disabled on one) report different ``/object_info``; the
home keeps the last one taken, by whichever instance (``runtime`` says which).
"""

from __future__ import annotations

import contextlib
import difflib
import hashlib
import json
import logging
import os
import queue
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Iterable, Optional
from urllib.parse import urlparse

log = logging.getLogger("okuro.inference.comfy_snapshot")

SNAPSHOT_FILE = "okuro-snapshot.json"
PREVIOUS_FILE = "okuro-snapshot.previous.json"
#: Held for the whole of one capture of a home, by any process.
CAPTURE_LOCK_FILE = ".okuro-snapshot.capture.lock"
SCHEMA = 3
#: One capture (both reads) ends within this; /system_stats gets at most
#: STATS_TIMEOUT_S of it. /object_info walks every node and model folder
#: (measured 0.15-0.8 s).
CAPTURE_DEADLINE_S = 120.0
STATS_TIMEOUT_S = 10.0
#: Byte cap per answer: far above a real one (3.3-3.9 MB); more is refused, never cut.
MAX_RESPONSE_BYTES = 64 * 1024 * 1024
#: The process must have started this long after the home's last change to be
#: bound to it (clock-tick and file-time resolution, with room to spare).
START_SLACK_S = 1.0
_READ_OP_S = 5.0
_READ_CHUNK = 1 << 16
_LOOPBACK = ("127.0.0.1", "localhost", "::1")
TAKEN_BY_START = "okuro runtime manager (after an okuro start)"
TAKEN_BY_CLI = "okuro comfy revision snapshot"
BOUND, UNKNOWN = "bound", "unknown"
#: Said with every answer read from a snapshot.
SOURCE_NOTE = ("the runtime's own last report (/object_info, /system_stats), read from disk "
               "— no GPU, no lease, nothing started")
_GROUPS = ("required", "optional", "hidden")
_SHA = re.compile(r"[0-9a-f]{40}")


class SnapshotError(RuntimeError):
    """A snapshot could not be taken or read (unknown revision, an unreadable
    file, a runtime that did not answer, a class or input it does not have)."""


class SnapshotMissing(SnapshotError):
    """No snapshot of that revision yet."""


def _not_taken(name: str) -> str:
    return (f"{name}: capability snapshot not taken yet: start the revision once (`okuro comfy "
            f"revision snapshot {name}`, or any run through its runtime) — okuro reports only "
            "what the runtime itself said, never a guess")


def _iso(t: Optional[float]) -> Optional[str]:
    return None if t is None else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def _epoch(iso: str) -> Optional[float]:
    import calendar

    try:
        return float(calendar.timegm(time.strptime(str(iso), "%Y-%m-%dT%H:%M:%SZ")))
    except (TypeError, ValueError):
        return None


# ---- the bounded read ------------------------------------------------------------------

def _bounded_get(url: str, *, deadline_s: float, max_bytes: int) -> tuple[int, object]:
    """One GET to a runtime's LOOPBACK upstream (the only URL a capture reads —
    refused otherwise), bounded as a WHOLE: the request runs on its own thread,
    joined with ``deadline_s``; past it the socket is shut down, so that thread
    ends too, and the read is refused — headers included. More than
    ``max_bytes`` is refused, never cut. ``(status, JSON | None)``; nothing
    answering = ``(0, None)``."""
    import http.client
    import socket

    u = urlparse(url)
    if u.scheme != "http" or (u.hostname or "") not in _LOOPBACK:
        raise SnapshotError(f"{url}: a capture reads only a runtime's loopback upstream")

    class _Conn(http.client.HTTPConnection):
        raw = None

        def connect(self):
            super().connect()
            self.raw = self.sock

    conn = _Conn(u.hostname, u.port or 80, timeout=min(float(deadline_s), _READ_OP_S))
    out: dict = {}

    def work() -> None:
        try:
            conn.request("GET", (u.path or "/") + (f"?{u.query}" if u.query else ""))
            resp = conn.getresponse()
            length = str(resp.getheader("Content-Length") or "").strip()
            if length.isdigit() and int(length) > max_bytes:
                out["refused"] = (f"{url}: {int(length)} bytes, above the {max_bytes}-byte cap "
                                  "— refused, not cut")
                return
            buf = bytearray()
            while True:
                chunk = resp.read1(_READ_CHUNK)
                if not chunk:
                    break
                buf += chunk
                if len(buf) > max_bytes:
                    out["refused"] = f"{url}: more than {max_bytes} bytes — refused, not cut"
                    return
            out["status"], out["body"] = int(resp.status), bytes(buf)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            out["error"] = exc
        finally:
            conn.close()

    reader = threading.Thread(target=work, name="comfy-snapshot-read", daemon=True)
    reader.start()
    reader.join(float(deadline_s))
    if reader.is_alive():
        if conn.raw is not None:
            with contextlib.suppress(OSError):
                conn.raw.shutdown(socket.SHUT_RDWR)
        raise SnapshotError(f"{url}: not answered within {float(deadline_s):g} s — refused")
    if "refused" in out:
        raise SnapshotError(out["refused"])
    if "status" not in out:
        return 0, None
    try:
        return out["status"], (json.loads(out["body"]) if out["body"] else None)
    except ValueError:
        return out["status"], None


def _default_http(url: str, *, deadline_s: float, max_bytes: int):
    return _bounded_get(url, deadline_s=deadline_s, max_bytes=max_bytes)


# ---- identity: which code a home holds, and since when -----------------------------------

def _read_text(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return None


def _resolve_head(path: Path) -> tuple[Optional[str], list[Path]]:
    """``(commit, git files read)`` of a checkout, from its git files (no git
    process): a detached HEAD, a loose or a packed ref, a worktree's ``.git``
    file. The commit is None when any of it is unreadable."""
    path = Path(path)
    gd, files = path / ".git", []
    if gd.is_file():
        files.append(gd)
        text = _read_text(gd) or ""
        if not text.startswith("gitdir:"):
            return None, files
        gd = Path(text[len("gitdir:"):].strip())
        gd = gd if gd.is_absolute() else (path / gd)
    files.append(gd / "HEAD")
    head = _read_text(gd / "HEAD")
    if head is None:
        return None, files
    if _SHA.fullmatch(head):
        return head, files
    if not head.startswith("ref:"):
        return None, files
    ref = head[len("ref:"):].strip()
    common = _read_text(gd / "commondir")
    dirs = [gd] + ([Path(common) if Path(common).is_absolute() else gd / common]
                   if common else [])
    for d in dirs:
        loose = _read_text(d / ref)
        if loose is not None:
            files.append(d / ref)
            return (loose if _SHA.fullmatch(loose) else None), files
    for d in dirs:
        packed = _read_text(d / "packed-refs")
        if packed is None:
            continue
        files.append(d / "packed-refs")
        for line in packed.splitlines():
            sha, _, name = line.partition(" ")
            if name.strip() == ref and _SHA.fullmatch(sha):
                return sha, files
    return None, files


def _default_head(path) -> Optional[str]:
    """The commit a checkout is at, from its git files; None when unreadable."""
    return _resolve_head(Path(path))[0]


def git_state(home: Path, *, head: Optional[Callable] = None, watch: Iterable = ()) -> dict:
    """``{commit, packs: {dir: commit}, unreadable: [...], changed_at}`` of a
    home NOW: its checkout's HEAD and each ``custom_nodes/<dir>``'s, read from
    their git files. A commit that cannot be read is None (a dir without its
    own ``.git`` included — its code has no identity okuro can name); a dir
    that cannot be listed or a file that cannot be read is named in
    ``unreadable`` — never an empty, equal-looking state. ``changed_at`` = the
    newest change (max of mtime and ctime) of those git files, the
    ``custom_nodes`` dir and ``watch`` (e.g. the instance env file)."""
    home = Path(home)
    unreadable: list[str] = []
    times: list[float] = []

    def stamp(f: Path, label: str) -> None:
        try:
            st = f.stat()
            # ctime too: a copy that keeps mtimes (rsync -a, cp -a, tar -x)
            # cannot set it — the kernel does, on every write, rename, chmod
            times.append(max(st.st_mtime, st.st_ctime))
        except FileNotFoundError:
            pass
        except OSError as exc:
            unreadable.append(f"{label}: {f} ({exc.__class__.__name__})")

    def checkout(path: Path, label: str) -> Optional[str]:
        try:
            if not (path / ".git").exists():
                return None
            sha, files = _resolve_head(path)
        except OSError as exc:
            unreadable.append(f"{label}: {path} ({exc.__class__.__name__})")
            return None
        for f in files:
            stamp(f, label)
        if head is not None:
            sha = str(head(path) or "").strip() or None
        return sha

    commit = checkout(home, "ComfyUI")
    packs: dict = {}
    nodes, listed = home / "custom_nodes", True
    try:
        dirs = sorted(p for p in nodes.iterdir()
                      if p.is_dir() and not p.name.startswith((".", "__")))
    except FileNotFoundError:
        dirs = []
    except OSError as exc:
        unreadable.append(f"custom_nodes could not be listed: {nodes} ({exc.__class__.__name__})")
        dirs, listed = [], False
    else:
        # adding, removing or renaming a pack changes the custom_nodes dir
        # itself, not any git file left behind: a pack set that moved after a
        # process started must make that process unbound
        stamp(nodes, "custom_nodes")
    for p in dirs:
        packs[p.name] = checkout(p, f"pack {p.name}")
    for w in watch or ():
        stamp(Path(w), "watched file")
    return {"commit": commit, "packs": packs, "listed": listed, "unreadable": unreadable,
            "changed_at": max(times) if times else None}


def _identity(g: dict) -> str:
    return json.dumps({"commit": (g or {}).get("commit"), "packs": (g or {}).get("packs") or {}},
                      sort_keys=True)


def _identity_diff(then: dict, now: dict) -> tuple[list[str], list[str]]:
    """``(changes, unknown)`` between two git states. A commit not readable,
    or a listing / file that failed, on either side is UNKNOWN, never equal."""
    changes, unknown = [], []
    for side, g in (("in the earlier record", then), ("now", now)):
        unknown += [f"{u} — unreadable {side}" for u in (g or {}).get("unreadable") or []]
    tc, nc = (then or {}).get("commit"), (now or {}).get("commit")
    if tc is None or nc is None:
        unknown.append("ComfyUI's commit is unreadable "
                       + ("now" if nc is None else "in the earlier record"))
    elif tc != nc:
        changes.append(f"ComfyUI moved {tc[:10]} -> {nc[:10]}")
    if (then or {}).get("listed", True) is False or (now or {}).get("listed", True) is False:
        return changes, unknown                  # no pack list to compare: unknown, said above
    old, new = (then or {}).get("packs") or {}, (now or {}).get("packs") or {}
    for name in sorted(set(old) | set(new)):
        if name not in new:
            changes.append(f"pack {name} is gone")
        elif name not in old:
            changes.append(f"pack {name} was added")
        elif old[name] is None or new[name] is None:
            unknown.append(f"pack {name}'s commit is unreadable "
                           + ("now" if new[name] is None else "in the earlier record"))
        elif old[name] != new[name]:
            changes.append(f"pack {name} moved {old[name][:10]} -> {new[name][:10]}")
    return changes, unknown


def _proc_start(pid: int) -> Optional[float]:
    """When process ``pid`` started (epoch seconds, from ``/proc``); None when
    not readable (no such process, no /proc)."""
    try:
        stat = Path(f"/proc/{int(pid)}/stat").read_text()
        ticks = int(stat[stat.rindex(")") + 2:].split()[19])
        btime = next(int(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines()
                     if line.startswith("btime "))
        return btime + ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, StopIteration):
        return None


# ---- which revision a runtime runs ---------------------------------------------------

def instance_of(spec) -> Optional[str]:
    """The ``okuro-comfyui@<instance>`` instance a runtime spec starts, or None."""
    from okuro.inference.comfy_service import UNIT_TEMPLATE

    if getattr(spec, "backend", None) != "systemd-user":
        return None
    prefix = UNIT_TEMPLATE.split("@", 1)[0] + "@"
    m = re.fullmatch(re.escape(prefix) + r"(.+?)(?:\.service)?", str(getattr(spec, "target", "")))
    return m.group(1) if m else None


def _instance_home(spec) -> Optional[Path]:
    from okuro.inference import comfy_service

    if getattr(spec, "activity", None) != "comfyui":
        return None
    inst = instance_of(spec)
    return comfy_service.instance_home(inst) if inst else None


def _env_file(spec) -> list[Path]:
    from okuro.inference import comfy_service

    inst = instance_of(spec)
    return [comfy_service.instance_env_path(inst)] if inst else []


def revision_for_runtime(spec, *, db=None) -> Optional[dict]:
    """The revision whose home this ComfyUI runtime's instance env file names
    (``COMFY_HOME``) NOW. None: not okuro's ComfyUI, or a home no revision has."""
    from okuro.inference import comfy_revisions

    home = _instance_home(spec)
    return comfy_revisions.by_home(home, db=db) if home is not None else None


def all_runtime_specs() -> list:
    """Every runtime the GPU owner knows: the owner's config, the data
    runtimes, the revisions' runtimes (as :class:`runtimes.RuntimeManager` reads them)."""
    from okuro.inference.runtimes import _honoured_data, runtimes_config

    specs = list(runtimes_config())
    more, _ = _honoured_data({s.name for s in specs})
    return specs + more


def runtimes_for(row: dict, specs: Iterable) -> list:
    """The runtime specs whose ComfyUI instance runs ``row``'s home."""
    from okuro.inference import comfy_revisions

    out = []
    for s in specs:
        home = _instance_home(s)
        if home is not None and comfy_revisions.same_home(home, row["home"]):
            out.append(s)
    return out


# ---- capture -----------------------------------------------------------------------------

def _fingerprint(doc: dict) -> tuple:
    return (doc.get("object_info_sha256"), _identity(doc.get("git") or {}))


def _provenance(before: dict, after: dict, proc0: tuple, proc1: tuple) -> dict:
    """Is the process that answered tied to the commits recorded? ``bound``
    only when both identity reads are complete and equal, the process (pid +
    start time) is the same before and after, and it started after the
    newest change of the identity files (it cannot be running older code)."""
    (p0, s0), (p1, s1) = proc0, proc1
    changed = after.get("changed_at")
    out = {"state": UNKNOWN, "pid": p1, "process_started_at": _iso(s1),
           "home_changed_at": _iso(changed)}
    changes, unknown = _identity_diff(before, after)
    if unknown:
        why = "; ".join(unknown)
    elif changes:
        why = "the home moved during the read: " + "; ".join(changes)
    elif p0 is None or p1 is None:
        why = "the runtime's process id is not readable"
    elif p0 != p1:
        why = f"the process changed during the read (pid {p0} -> {p1})"
    elif s0 is None or s1 is None:
        why = f"process {p1}'s start time is not readable"
    elif s0 != s1:
        why = f"the process changed during the read (pid {p1} started again)"
    elif changed is None:
        why = "when the home last changed is not readable"
    elif s1 <= changed + START_SLACK_S:
        why = (f"process {p1} started {_iso(s1)}, not after the home's last change "
               f"{_iso(changed)} — it may run older code")
    else:
        return {**out, "state": BOUND,
                "why": "the same process answered, it started after the home's last change, "
                       "and the home's commits read before and after are complete and equal"}
    return {**out, "why": why}


@contextlib.contextmanager
def _capture_lock(home: Path, wait_s: float):
    """ONE capture of a home at a time, across PROCESSES — the snapshot thread
    in okuro-gpu and ``okuro comfy revision snapshot`` alike: an exclusive
    flock on ``<home>/.okuro-snapshot.capture.lock``, waited for at most
    ``wait_s`` (a capture holds it for its bounded duration only)."""
    try:
        import fcntl
    except ImportError:                       # no flock on this platform: no cross-process lock
        yield
        return
    fd = os.open(str(Path(home) / CAPTURE_LOCK_FILE), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        end = time.monotonic() + float(wait_s)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise SnapshotError(f"another capture of {home} is still running after "
                                        f"{float(wait_s):g} s — not taken") from None
                time.sleep(0.1)
        yield
    finally:
        os.close(fd)                          # closing the descriptor releases the lock


def take(row: dict, upstream: str, *, runtime: Optional[str], taken_by: str,
         lock_wait_s: float = CAPTURE_DEADLINE_S + 10.0, **kw) -> dict:
    """Ask the RUNNING runtime at ``upstream`` (GET only; both reads within
    ``deadline_s`` as a whole, each answer at most ``max_bytes`` — refused,
    not cut) and store its answer as ``row``'s snapshot with its provenance:
    the home's identity and the process (``pid_of``, ``/proc`` start time)
    are read before and after. One capture per home at a time, across the
    snapshot thread and the CLI (:func:`_capture_lock`). Raises
    :class:`SnapshotError` when it does not answer with nodes; nothing is
    stored then."""
    with _capture_lock(Path(row["home"]), lock_wait_s):
        return _capture(row, upstream, runtime=runtime, taken_by=taken_by, **kw)


def _capture(row: dict, upstream: str, *, runtime: Optional[str], taken_by: str,
             pid_of: Optional[Callable[[], Optional[int]]] = None, watch: Iterable = (),
             http_json: Optional[Callable] = None, head: Optional[Callable] = None,
             proc_start: Optional[Callable] = None, now: Callable[[], float] = time.time,
             deadline_s: float = CAPTURE_DEADLINE_S,
             max_bytes: int = MAX_RESPONSE_BYTES) -> dict:
    """One capture, under the home's capture lock (:func:`take`)."""
    http = http_json or _default_http
    pstart = proc_start or _proc_start
    up = str(upstream).rstrip("/")
    home = Path(row["home"])
    t0 = now()
    end = t0 + float(deadline_s)

    def proc() -> tuple:
        try:
            pid = pid_of() if pid_of is not None else None
        except Exception:  # noqa: BLE001 — not readable = not tied
            pid = None
        return (int(pid), pstart(int(pid))) if pid else (None, None)

    def get(path: str, cap_s: Optional[float] = None):
        rest = end - now()
        if rest <= 0:
            raise SnapshotError(f"{up}: capture deadline of {float(deadline_s):g} s passed")
        return http(f"{up}{path}", deadline_s=min(rest, cap_s or rest), max_bytes=max_bytes)

    before, proc0 = git_state(home, head=head, watch=watch), proc()
    status, stats = get("/system_stats", STATS_TIMEOUT_S)
    if status != 200 or not isinstance(stats, dict):
        raise SnapshotError(f"{up}/system_stats answered {status or 'nothing'}")
    status, nodes = get("/object_info")
    if status != 200 or not isinstance(nodes, dict) or not nodes:
        raise SnapshotError(f"{up}/object_info answered {status or 'nothing'} with no node classes")
    after, proc1 = git_state(home, head=head, watch=watch), proc()
    raw = json.dumps(nodes, sort_keys=True, separators=(",", ":")).encode()
    doc = {"schema": SCHEMA, "revision": row["name"], "home": str(row["home"]),
           "taken_at": _iso(now()), "taken_by": taken_by, "took_s": round(now() - t0, 2),
           "runtime": {"name": runtime, "upstream": up},
           "provenance": _provenance(before, after, proc0, proc1), "git": after,
           "object_info_sha256": hashlib.sha256(raw).hexdigest(),
           "system_stats": stats, "object_info": nodes}
    return store(home, doc)


def after_start(rt, *, http_json: Optional[Callable] = None, head: Optional[Callable] = None,
                proc_start: Optional[Callable] = None, db=None) -> Optional[dict]:
    """One capture for a ComfyUI runtime okuro just started (on the snapshot
    thread, never inside the start): the revision its instance env file names,
    the process by its backend's main pid. Best effort — never raises (a
    failure is logged); None when nothing was taken."""
    spec = rt.spec
    try:
        row = revision_for_runtime(spec, db=db)
        if row is None:
            log.debug("runtime %s runs no known ComfyUI revision — no snapshot", spec.name)
            return None
        out = take(row, spec.upstream, runtime=spec.name, taken_by=TAKEN_BY_START,
                   pid_of=rt.backend.main_pid, watch=_env_file(spec), http_json=http_json,
                   head=head, proc_start=proc_start)
    except Exception as exc:  # noqa: BLE001 — a snapshot is best effort
        log.warning("runtime %s: capability snapshot not taken (%s)", spec.name, exc)
        return None
    log.info("runtime %s: capability snapshot of %s taken (%d node classes, %s, provenance %s)",
             spec.name, row["name"], out["classes"], "changed" if out["changed"] else "unchanged",
             out["provenance"])
    return out


class Snapshotter:
    """The capture queue and the ONE thread that works it off. :meth:`notify`
    is what okuro's start calls: a dict write and a put on an unbounded
    :class:`queue.SimpleQueue` — no lock held, no I/O, never waits. Starts
    that arrive while a capture runs coalesce: the runtime is captured once
    more after it (the latest start), never twice at the same time."""

    def __init__(self, capture: Callable[[object], object]):
        self._capture = capture
        self._queue: queue.SimpleQueue = queue.SimpleQueue()
        self._pending: dict = {}
        self._thread: Optional[threading.Thread] = None
        self._start_lock = threading.Lock()          # start() only, never notify()

    def start(self) -> "Snapshotter":
        with self._start_lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._work, name="comfy-snapshot",
                                                daemon=True)
                self._thread.start()
        return self

    def notify(self, rt) -> None:
        if getattr(getattr(rt, "spec", None), "activity", None) != "comfyui":
            return
        self._pending[rt.spec.name] = rt
        self._queue.put_nowait(rt.spec.name)

    def _work(self) -> None:
        while True:
            name = self._queue.get()
            rt = self._pending.pop(name, None)
            if rt is None:
                continue                              # coalesced into the capture before
            try:
                self._capture(rt)
            except Exception:  # noqa: BLE001 — the thread outlives every capture
                log.warning("capability snapshot of %s failed", name, exc_info=True)


_SNAPSHOTTER = Snapshotter(lambda rt: after_start(rt))


def notify(rt) -> None:
    """The runtime manager's post-start notification (``Runtime.on_started``):
    queue ``rt`` for a capture. Never blocks the start."""
    _SNAPSHOTTER.notify(rt)


def start_worker() -> None:
    """Start the capture thread (once; at runtime-manager construction)."""
    _SNAPSHOTTER.start()


def snapshot_now(name: str, *, control: Callable, runtime: Optional[str] = None,
                 specs: Optional[list] = None, http_json: Optional[Callable] = None,
                 head: Optional[Callable] = None, proc_start: Optional[Callable] = None,
                 pid_of: Optional[Callable] = None, db=None) -> dict:
    """Take ``name``'s snapshot now from a runtime that runs its home: one
    already running is used as is; else it is STARTED through okuro's start
    API (``control`` = okuro-gpu's control socket: lease, start, health).
    Nothing is ever stopped here — the runtime's idle policy stops it."""
    from okuro.inference import comfy_revisions
    from okuro.inference.runtimes import make_backend

    row = comfy_revisions.get(name, db=db)
    if row is None:
        raise SnapshotError(f"no ComfyUI revision {name!r} — `okuro comfy revision list`")
    if row["status"] == comfy_revisions.RETIRED:
        raise SnapshotError(f"{name} is retired — its runtime is not started any more")
    cands = runtimes_for(row, all_runtime_specs() if specs is None else specs)
    if runtime:
        cands = [s for s in cands if s.name == runtime]
    if not cands:
        raise SnapshotError(f"no runtime runs {name}'s home {row['home']}"
                            + (f" under the name {runtime!r}" if runtime else "")
                            + f" — give it one per GPU (`okuro comfy revision runtimes {name}`)")
    status, rows = control("GET", "/v1/gpu/runtimes")
    running = {r.get("name") for r in rows if r.get("state") == "running"} \
        if status == 200 and isinstance(rows, list) else set()
    spec = next((s for s in cands if s.name in running), cands[0])
    from okuro.inference.comfy import door_hold

    status, body = control("POST", f"/v1/gpu/runtimes/{spec.name}/start?priority=interactive",
                           timeout=door_hold(spec.name) or 900.0)   # the owner's patient wait
    body = body if isinstance(body, dict) else {}
    if status != 200:
        raise SnapshotError(f"{spec.name} was not started: {body.get('error') or f'HTTP {status}'}")
    out = take(row, spec.upstream, runtime=spec.name, taken_by=TAKEN_BY_CLI,
               pid_of=pid_of or make_backend(spec).main_pid, watch=_env_file(spec),
               http_json=http_json, head=head, proc_start=proc_start)
    idle = f" after {spec.idle_stop_min:g} min idle" if spec.idle_stop_min else ""
    return {**out, "revision": name, "runtime": spec.name, "started": bool(body.get("started")),
            "left_running": True,
            "note": f"this command never stops a runtime — {spec.name}'s idle policy stops it{idle}"}


# ---- store -----------------------------------------------------------------------------

@contextlib.contextmanager
def _locked(home: Path):
    """One writer per home at a time (two instances can run one home).
    Yields True when the lock is held."""
    fd, held = None, False
    try:
        import fcntl

        fd = os.open(str(home), os.O_RDONLY)
        fcntl.flock(fd, fcntl.LOCK_EX)
        held = True
    except (ImportError, OSError):
        log.debug("snapshot lock on %s unavailable — writing without it", home)
    try:
        yield held
    finally:
        if fd is not None:
            os.close(fd)                      # closing the descriptor releases the lock


def _read(path: Path) -> Optional[dict]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise SnapshotError(f"{path} is unreadable ({exc})") from exc
    try:
        doc = json.loads(text)
    except ValueError as exc:
        raise SnapshotError(f"{path} is unreadable (not JSON: {exc})") from exc
    if not isinstance(doc, dict) or not isinstance(doc.get("object_info"), dict):
        raise SnapshotError(f"{path} is unreadable (no object_info in it)")
    return doc


def _fsync_dir(home: Path) -> None:
    try:
        fd = os.open(str(home), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _tmp_name(home: Path, base: str) -> Path:
    return home / f".{base}.{os.getpid()}.{threading.get_ident()}.tmp"


_TMP_PREFIX = "." + SNAPSHOT_FILE.split(".")[0]          # .okuro-snapshot …
_TMP_MAX_AGE_S = 3600.0


def _sweep_tmp(home: Path, *, held: bool) -> None:
    """Remove the temp files a killed writer left (``.okuro-snapshot*.tmp`` —
    a kill skips ``finally``). Under the home's write lock no other writer
    is active, so every one is stale; without the lock only those older than
    an hour."""
    cutoff = time.time() - _TMP_MAX_AGE_S
    try:
        names = [p for p in Path(home).iterdir()
                 if p.name.startswith(_TMP_PREFIX) and p.name.endswith(".tmp")]
    except OSError:
        return
    for p in names:
        with contextlib.suppress(OSError):
            if held or p.stat().st_mtime < cutoff:
                p.unlink()


def store(home: Path, doc: dict) -> dict:
    """Write ``doc`` as the latest snapshot. The latest it replaces becomes the
    previous only when it DIFFERS (object_info or git state); else the latest
    keeps its ``first_taken_at`` and the previous stays. There is always a
    latest on disk: the new file is written and fsynced aside, the old
    latest is LINKED (or copied) to previous, then the new one replaces the
    latest in one rename."""
    home = Path(home)
    latest, prev = home / SNAPSHOT_FILE, home / PREVIOUS_FILE
    with _locked(home) as held:
        _sweep_tmp(home, held=held)
        try:
            old = _read(latest)
        except SnapshotError as exc:
            log.warning("%s — replaced by the new snapshot", exc)
            old = None
        same = old is not None and _fingerprint(old) == _fingerprint(doc)
        doc = {**doc, "first_taken_at": (old.get("first_taken_at") or old.get("taken_at"))
               if same else doc["taken_at"]}
        fd, tmp_s = tempfile.mkstemp(prefix=f".{SNAPSHOT_FILE}.", suffix=".tmp", dir=str(home))
        tmp, ptmp = Path(tmp_s), _tmp_name(home, PREVIOUS_FILE)
        try:
            os.fchmod(fd, 0o644)                 # as a plain write would (mkstemp: 0600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(doc, separators=(",", ":")))
                f.flush()
                os.fsync(f.fileno())
            if old is not None and not same:
                with contextlib.suppress(FileNotFoundError):
                    ptmp.unlink()
                try:
                    os.link(latest, ptmp)
                except OSError:
                    shutil.copyfile(latest, ptmp)
                os.replace(ptmp, prev)
            os.replace(tmp, latest)
            _fsync_dir(home)
        finally:
            for t in (tmp, ptmp):
                with contextlib.suppress(OSError):
                    t.unlink()
    return {"path": str(latest), "taken_at": doc["taken_at"], "changed": not same,
            "previous": old.get("taken_at") if old is not None and not same else None,
            "classes": len(doc["object_info"]),
            "provenance": (doc.get("provenance") or {}).get("state", UNKNOWN)}


def load(home: Path, *, previous: bool = False) -> Optional[dict]:
    """The latest (or previous) snapshot of a home; None when there is none.
    Raises :class:`SnapshotError` for a file that cannot be read."""
    return _read(Path(home) / (PREVIOUS_FILE if previous else SNAPSHOT_FILE))


# ---- read ------------------------------------------------------------------------------

def _row_and_doc(name: str, *, previous: bool, db=None) -> tuple[dict, dict]:
    from okuro.inference import comfy_revisions

    row = comfy_revisions.get(name, db=db)
    if row is None:
        raise SnapshotError(f"no ComfyUI revision {name!r} — `okuro comfy revision list` shows "
                            "the ones this machine has")
    doc = load(Path(row["home"]), previous=previous)
    if doc is None:
        if previous:
            raise SnapshotMissing(f"{name}: no previous capability snapshot — its runtime has "
                                  "reported one capability set so far")
        raise SnapshotMissing(_not_taken(name))
    if previous and _same_as_latest(doc, Path(row["home"])):
        raise SnapshotMissing(f"{name}: no previous capability snapshot — the previous file "
                              "holds the same capabilities as the latest (a rotation was "
                              "interrupted); the next different capture makes one")
    return row, doc


def _same_as_latest(prev: dict, home: Path) -> bool:
    """Is ``prev`` the latest's twin (a kill between store()'s two renames)?"""
    try:
        latest = load(home)
    except SnapshotError:
        return False
    return latest is not None and _fingerprint(latest) == _fingerprint(prev)


def freshness(doc: dict, home: Path, *, head: Optional[Callable] = None) -> dict:
    """``{current: True | False | None, changes, unknown}`` — does what the
    snapshot reports still hold for this home? True only for a ``bound``
    snapshot of a home whose every commit is readable and unchanged since.
    False: something moved. None: not knowable (provenance unknown, or a
    commit unreadable) — said, never assumed equal."""
    prov = doc.get("provenance") or {}
    changes, unknown = _identity_diff(doc.get("git") or {}, git_state(Path(home), head=head))
    if prov.get("state") != BOUND:
        unknown.insert(0, "provenance unknown — " + str(
            prov.get("why") or "this snapshot does not say which commits its process ran"))
    current = False if changes else (None if unknown else True)
    return {"current": current, "changes": changes, "unknown": unknown}


def _meta(row: dict, doc: dict, *, previous: bool, now: Callable[[], float],
          head: Optional[Callable]) -> dict:
    taken = _epoch(doc.get("taken_at"))
    return {"revision": row["name"], "status": row.get("status"), "home": row["home"],
            "snapshot": "previous" if previous else "latest", "taken_at": doc.get("taken_at"),
            "first_taken_at": doc.get("first_taken_at"),
            "age_s": None if taken is None else max(0, int(now() - taken)),
            "taken_by": doc.get("taken_by"), "runtime": doc.get("runtime") or {},
            "provenance": doc.get("provenance") or {"state": UNKNOWN},
            "freshness": freshness(doc, Path(row["home"]), head=head), "source": SOURCE_NOTE}


def _options(spec) -> Optional[list]:
    """A combo's options in either shape (``[[...], {}]`` or ``["COMBO",
    {"options": [...]}]``); None for any other input."""
    if not isinstance(spec, (list, tuple)) or not spec:
        return None
    head = spec[0]
    if isinstance(head, list):
        return list(head)
    opts = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
    if head == "COMBO" and isinstance(opts.get("options"), list):
        return list(opts["options"])
    return None


def _input_row(name: str, group: str, spec) -> dict:
    opts = spec[1] if isinstance(spec, (list, tuple)) and len(spec) > 1 \
        and isinstance(spec[1], dict) else {}
    head = spec[0] if isinstance(spec, (list, tuple)) and spec else spec
    options = _options(spec)
    row = {"name": name, "group": group,
           "type": "COMBO" if options is not None else str(head),
           "options": None if options is None else len(options), "default": opts.get("default")}
    for key in ("min", "max", "step"):
        if key in opts:
            row[key] = opts[key]
    return row


def _inputs(entry: dict) -> list[dict]:
    groups = (entry or {}).get("input") or {}
    return [_input_row(n, g, s) for g in _GROUPS for n, s in (groups.get(g) or {}).items()]


def _node(doc: dict, name: str, cls: str) -> dict:
    nodes = doc["object_info"]
    if cls not in nodes:
        close = difflib.get_close_matches(cls, list(nodes), n=5, cutoff=0.6)
        raise SnapshotError(f"{cls!r} is not a node class in {name}'s snapshot (taken "
                            f"{doc.get('taken_at')})" + (f" — close: {', '.join(close)}"
                                                         if close else "")
                            + " — `--classes --filter <text>` lists them")
    return nodes[cls]


def _split_input(inp: str, node: Optional[str]) -> tuple[str, str]:
    if node:
        return node, inp
    cls, sep, name = str(inp).rpartition(".")
    if not sep or not cls or not name:
        raise SnapshotError(f"input {inp!r}: name it as Class.input (e.g. LoaderName.type), "
                            "or give the class as node")
    return cls, name


def _input_spec(entry: dict, inp: str):
    for group in _GROUPS:
        spec = ((entry.get("input") or {}).get(group) or {}).get(inp)
        if spec is not None:
            return group, spec
    return None, None


def query(name: str, *, classes: bool = False, filter: Optional[str] = None,  # noqa: A002
          node: Optional[str] = None, input: Optional[str] = None,  # noqa: A002
          previous: bool = False, head: Optional[Callable] = None, db=None,
          now: Callable[[], float] = time.time) -> dict:
    """Read ``name``'s snapshot (lease-free): ``input`` (``Class.input``, or
    the input of ``node``) -> its options; ``node`` -> its inputs and outputs;
    ``classes`` / ``filter`` -> the node classes (case-insensitive text over
    name, display name, category and module — a pack's nodes by its name);
    else a summary. Every answer carries its ``freshness``. Raises
    :class:`SnapshotMissing` when none was taken."""
    row, doc = _row_and_doc(name, previous=previous, db=db)
    meta = _meta(row, doc, previous=previous, now=now, head=head)
    nodes = doc["object_info"]
    if input:
        cls, inp = _split_input(input, node)
        entry = _node(doc, name, cls)
        group, spec = _input_spec(entry, inp)
        if group is None:
            have = ", ".join(i["name"] for i in _inputs(entry))
            raise SnapshotError(f"{cls} has no input {inp!r} in {name}'s snapshot — it has: {have}")
        row_ = _input_row(inp, group, spec)
        return {"kind": "input", **meta, "class": cls, "input": inp, "group": group,
                "type": row_["type"], "default": row_["default"], "options": _options(spec),
                "spec": spec}
    if node:
        entry = _node(doc, name, node)
        return {"kind": "node", **meta, "class": node, "display_name": entry.get("display_name"),
                "category": entry.get("category"), "python_module": entry.get("python_module"),
                "inputs": _inputs(entry), "outputs": list(entry.get("output") or []),
                "entry": entry}
    if classes or filter:
        text = str(filter or "").lower()
        out = []
        for cls in sorted(nodes):
            e = nodes[cls] if isinstance(nodes[cls], dict) else {}
            hay = " ".join(str(e.get(k) or "") for k in ("display_name", "category",
                                                           "python_module"))
            if text and text not in f"{cls} {hay}".lower():
                continue
            out.append({"name": cls, "display_name": e.get("display_name"),
                        "category": e.get("category"), "python_module": e.get("python_module")})
        return {"kind": "classes", **meta, "filter": filter, "count": len(out), "classes": out}
    system = (doc.get("system_stats") or {}).get("system") or {}
    prev = None
    if not previous:
        try:
            p = load(Path(row["home"]), previous=True)
        except SnapshotError as exc:
            p = {"taken_at": f"unreadable ({exc})", "object_info": {}}
        if p is not None and _fingerprint(p) != _fingerprint(doc):      # a twin is no previous
            prev = {"taken_at": p.get("taken_at"), "classes": len(p.get("object_info") or {})}
    return {"kind": "summary", **meta, "comfyui_version": system.get("comfyui_version"),
            "python_version": system.get("python_version"),
            "pytorch_version": system.get("pytorch_version"),
            "devices": [d.get("name") for d in (doc.get("system_stats") or {}).get("devices") or []
                        if isinstance(d, dict)],
            "classes": len(nodes), "git": doc.get("git") or {}, "previous": prev}


def compare(a: str, b: Optional[str] = None, *, inputs: Iterable[str] = (), db=None,
            head: Optional[Callable] = None, now: Callable[[], float] = time.time) -> dict:
    """Diff two snapshots (lease-free): revision ``a`` (old) against ``b``
    (new) — or, with no ``b``, ``a``'s previous against its latest. Node
    classes added / removed; for each ``Class.input`` in ``inputs`` the
    options added / removed. Both sides carry their ``freshness``."""
    if b is None:
        (row_o, old), (row_n, new) = (_row_and_doc(a, previous=True, db=db),
                                      _row_and_doc(a, previous=False, db=db))
        po = True
    else:
        (row_o, old), (row_n, new) = (_row_and_doc(a, previous=False, db=db),
                                      _row_and_doc(b, previous=False, db=db))
        po = False
    on, nn = old["object_info"], new["object_info"]
    res = {"kind": "diff", "old": _meta(row_o, old, previous=po, now=now, head=head),
           "new": _meta(row_n, new, previous=False, now=now, head=head),
           "classes_added": sorted(set(nn) - set(on)), "classes_removed": sorted(set(on) - set(nn)),
           "inputs": {}}
    for item in inputs or ():
        cls, inp = _split_input(item, None)
        sides = []
        for label, nodes in ((res["old"], on), (res["new"], nn)):
            entry = nodes.get(cls)
            _, spec = _input_spec(entry, inp) if isinstance(entry, dict) else (None, None)
            where = f"{label['revision']} ({label['snapshot']})"
            if spec is None:
                sides.append((None, f"{where} has no {cls}.{inp}"))
            elif _options(spec) is None:
                sides.append((None, f"{cls}.{inp} is not a list of options in {where}"))
            else:
                sides.append((_options(spec), None))
        (oo, onote), (no, nnote) = sides
        if oo is None or no is None:
            res["inputs"][item] = {"note": "; ".join(n for n in (onote, nnote) if n)}
            continue
        okeys = {json.dumps(v, sort_keys=True) for v in oo}
        nkeys = {json.dumps(v, sort_keys=True) for v in no}
        res["inputs"][item] = {
            "added": [v for v in no if json.dumps(v, sort_keys=True) not in okeys],
            "removed": [v for v in oo if json.dumps(v, sort_keys=True) not in nkeys]}
    return res


# ---- render (plain text: the CLI and the MCP tool) --------------------------------------

def _age(s: Optional[int]) -> str:
    if s is None:
        return "age unknown"
    if s < 3600:
        return f"{s // 60} min ago"
    if s < 2 * 86400:
        return f"{s / 3600:.1f} h ago"
    return f"{s / 86400:.1f} d ago"


def _status(fr: dict) -> str:
    if fr["current"] is True:
        return ("current — bound to the commits its process was started on; the home's commits "
                "and pack set are unchanged since (only those are checked: files outside git "
                "and the venv are not)")
    if fr["current"] is False:
        return ("STALE — " + "; ".join(fr["changes"] + fr["unknown"])
                + " — start the revision once through okuro to refresh")
    return ("UNKNOWN — " + "; ".join(fr["unknown"])
            + " — start the revision once through okuro to bind it")


def _head_line(m: dict) -> str:
    rt = m.get("runtime") or {}
    which = "" if m.get("snapshot") == "latest" else f" [{m.get('snapshot')}]"
    return (f"{m['revision']}{which} — capability snapshot taken {m.get('taken_at')} "
            f"({_age(m.get('age_s'))}) from runtime {rt.get('name') or '?'}\n"
            f"  status: {_status(m['freshness'])}\n"
            f"  source: {SOURCE_NOTE}")


def _render_summary(r: dict) -> list[str]:
    git = r.get("git") or {}
    packs = ", ".join(f"{n}@{str(c or '?')[:10]}" for n, c in (git.get("packs") or {}).items())
    lines = [f"  ComfyUI {r.get('comfyui_version') or '?'} · python "
             f"{r.get('python_version') or '?'} · torch {r.get('pytorch_version') or '?'}",
             f"  devices: {', '.join(d for d in r['devices'] if d) or '?'}",
             f"  {r['classes']} node classes · git {str(git.get('commit') or '?')[:10]}"
             + (f" · packs {packs}" if packs else "")]
    if r.get("previous"):
        lines.append(f"  previous (last different) snapshot: {r['previous']['taken_at']} "
                     f"({r['previous']['classes']} node classes) — `okuro comfy revision diff "
                     f"{r['revision']}`")
    return lines


def _render_classes(r: dict) -> list[str]:
    what = f"matching {r['filter']!r}" if r.get("filter") else "in total"
    lines = [f"  {r['count']} node classes {what}:"]
    for c in r["classes"]:
        extra = " · ".join(str(x) for x in (c.get("category"), c.get("python_module")) if x)
        lines.append(f"  {c['name']}" + (f"  ({extra})" if extra else ""))
    return lines


def _render_input_row(i: dict) -> str:
    bits = [i["type"]]
    if i["options"] is not None:
        bits.append(f"{i['options']} options")
    for key in ("min", "max", "step"):
        if i.get(key) is not None:
            bits.append(f"{key} {i[key]}")
    if i.get("default") is not None:
        bits.append(f"default {i['default']}")
    return f"    {i['name']}: {' · '.join(bits)}"


def _render_node(r: dict) -> list[str]:
    lines = [f"  {r['class']}" + (f" — {r['display_name']}" if r.get("display_name") else "")
             + f" · category {r.get('category') or '?'} · module {r.get('python_module') or '?'}"]
    for group in _GROUPS:
        rows = [i for i in r["inputs"] if i["group"] == group]
        if rows:
            lines.append(f"  {group}:")
            lines += [_render_input_row(i) for i in rows]
    lines.append(f"  outputs: {', '.join(map(str, r['outputs'])) or 'none'}")
    return lines


def _render_input(r: dict) -> list[str]:
    head = f"  {r['class']}.{r['input']} ({r['group']}) · {r['type']}"
    if r.get("default") is not None:
        head += f" · default {r['default']}"
    if r["options"] is None:
        return [head, f"  not a list of options: {json.dumps(r['spec'])}"]
    return [head, f"  {len(r['options'])} options:"] + [f"    {o}" for o in r["options"]]


def _render_diff(r: dict) -> list[str]:
    o, n = r["old"], r["new"]
    lines = [f"diff {o['revision']} [{o['snapshot']} {o['taken_at']}] -> {n['revision']} "
             f"[{n['snapshot']} {n['taken_at']}]",
             f"  old status: {_status(o['freshness'])}",
             f"  new status: {_status(n['freshness'])}",
             f"  source: {SOURCE_NOTE}",
             f"  node classes: {len(r['classes_added'])} added, {len(r['classes_removed'])} removed"]
    lines += [f"    + {c}" for c in r["classes_added"]]
    lines += [f"    - {c}" for c in r["classes_removed"]]
    for item, d in r["inputs"].items():
        if "note" in d:
            lines.append(f"  {item}: {d['note']}")
            continue
        lines.append(f"  {item}: {len(d['added'])} options added, {len(d['removed'])} removed")
        lines += [f"    + {v}" for v in d["added"]]
        lines += [f"    - {v}" for v in d["removed"]]
    return lines


def render(result: dict) -> str:
    """A :func:`query` / :func:`compare` result as plain text."""
    if result["kind"] == "diff":
        return "\n".join(_render_diff(result))
    body = {"summary": _render_summary, "classes": _render_classes, "node": _render_node,
            "input": _render_input}[result["kind"]](result)
    return "\n".join([_head_line(result)] + body)


__all__ = ["BOUND", "CAPTURE_DEADLINE_S", "MAX_RESPONSE_BYTES", "PREVIOUS_FILE", "SNAPSHOT_FILE",
           "SOURCE_NOTE", "STATS_TIMEOUT_S", "TAKEN_BY_CLI", "TAKEN_BY_START", "UNKNOWN",
           "SnapshotError", "SnapshotMissing", "Snapshotter", "after_start", "all_runtime_specs",
           "compare", "freshness", "git_state", "instance_of", "load", "notify", "query",
           "render", "revision_for_runtime", "runtimes_for", "snapshot_now", "start_worker",
           "store", "take"]
