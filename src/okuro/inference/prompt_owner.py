# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: R12 (slotline step 2b) — every prompt okuro submits to a runtime has
#          a DURABLE owner: one row in inference.db (``runtime_prompts``) per
#          prompt, written BEFORE the POST, naming its work (the Make job id,
#          or a minted one), its runtime and endpoint, the prompt id okuro
#          chose (ComfyUI keeps a client prompt_id) and its state. Any terminal
#          state of the owner — cancel, fail, a poll timeout, a restart without
#          resume, a retry — takes the prompt off the runtime: a TARGETED
#          /interrupt while it runs, a /queue delete while it waits. Only rows
#          okuro wrote are ever stopped: a prompt okuro did not submit (the
#          owner's ComfyUI UI, his own tools) is never touched (OD23/OD24), and
#          no stop is ever a global interrupt or a queue clear.
# index: OKURO_PROMPT_KEY | class PromptBook (open / queued / end / want_stop /
#        open_rows / row / ended (how many rows of a work ended so) / newer: a later
#        attempt of the same work owns its admission) | take_key | stop (one row) |
#        withdraw (a cut POST's row ends ``withdrawn`` at once; two timed looks stop
#        a raced relay) | end_work (every open row of a work) | sweep (dead callers,
#        stops that failed) | ON_END (the job-end seam for the admission authority)
# AGENT_HEADER_END -->
"""Durable prompt ownership.

Row life: ``sending`` (written before the POST — the runtime may or may not
have it) → ``queued`` (the runtime answered with its prompt id) → ended with
one outcome: ``done`` (collected), ``failed`` (the runtime ended it with an
error), ``stopped`` (okuro took it off), ``withdrawn`` (its caller cut the POST
before the runtime had it: Make's Pause), ``refused`` (never queued: the door
or ComfyUI refused the POST), ``gone`` (not live on its runtime when okuro
looked: finished unseen, or lost), ``adopted`` (handed to the run that took
it over — a new row is not written; the same row lives on).

Owner kinds: ``job`` — the caller's own durable work (a Make job): what
happens to it is decided by its job (the takeover adopts or stops it);
``call`` — a minted work id: the calling process is its only owner, so a
dead caller's prompt is stopped by the next :func:`sweep`.

Runtimes without an interrupt (runtime-http services, trellis): okuro sends
one request and holds its connection; a cancel stops waiting at once, the
door drops the request if it was not relayed yet, and a relayed one runs to
completion and its answer is discarded (runtime_http). No row is written for
them: there is nothing a row could stop.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger("okuro.inference.prompt_owner")

#: extra_data key: okuro's own id of the prompt — the row id — so a stop can
#: find it in a runtime's queue even when an older ComfyUI minted its own id
OKURO_PROMPT_KEY = "okuro_prompt"

SENDING, QUEUED, ENDED = "sending", "queued", "ended"
DONE, FAILED, STOPPED, REFUSED, GONE = "done", "failed", "stopped", "refused", "gone"
#: slotline step 3b: the runtime ended it on an OOM — it grew past its
#: booking (a hard cap); its work is re-queued once and books the reach
CAP_EXCEEDED = "cap_exceeded"
#: its caller withdrew it before the runtime had it (Make's Pause, a cut door POST)
WITHDRAWN = "withdrawn"
JOB, CALL = "job", "call"
#: a row still ``sending`` (no answer to its POST yet) is not "gone" when its
#: runtime's queue lacks it until this old: the door may hold a load that long
SENDING_GRACE_S = 3600.0
#: a withdrawn POST's runtime queue is read this long after the cut: a door
#: past its last hang-up check relays within milliseconds, and ComfyUI
#: queues a prompt before it answers the POST
WITHDRAW_SETTLE_S = 2.0
#: the SECOND look at a withdrawn POST's runtime queue, counted from the cut:
#: a relay later than the first look (a prompt running with no booking is an
#: over-commit) is taken off by its own id — off the caller's thread
WITHDRAW_RECHECK_S = 10.0
#: ended rows are kept this long (the GPU page, the guard), then deleted
KEEP_ENDED_S = 7 * 86400.0

_SQL = (
    "CREATE TABLE IF NOT EXISTS runtime_prompts ("
    " id TEXT PRIMARY KEY,"           # okuro's prompt id (sent as ComfyUI's prompt_id)
    " prompt_id TEXT,"                # the runtime's id (= id unless it minted its own)
    " work TEXT NOT NULL,"            # the owner work id (Make job id, or minted)
    " owner TEXT NOT NULL,"           # job | call
    " take TEXT,"                     # the request this prompt runs (take_key)
    " endpoint TEXT NOT NULL,"
    " upstream TEXT,"                 # the runtime's own port: stops never go through its door
    " runtime TEXT,"
    " pid INTEGER NOT NULL DEFAULT 0,"
    " start_ticks INTEGER NOT NULL DEFAULT 0,"
    " state TEXT NOT NULL,"
    " outcome TEXT,"
    " stop_at REAL,"                  # a stop was asked and has not landed yet
    " created_at REAL NOT NULL,"
    " updated_at REAL NOT NULL,"
    " ended_at REAL)",
    "CREATE INDEX IF NOT EXISTS runtime_prompts_work ON runtime_prompts (work, ended_at)",
    "CREATE INDEX IF NOT EXISTS runtime_prompts_open ON runtime_prompts (ended_at)",
)

def end_admitted(row: dict, outcome: str) -> None:
    """R4 job end (slotline step 2a's admission authority): the prompt's work
    ends in the GPU ledger, so its runtime's booking drops back to the idle
    footprint and the next prompt is admitted — ``Broker.end_work(work)``, a
    plain ledger write any process may make (idempotent). A no-op on a
    broker without that API (before step 2a)."""
    from okuro.inference.broker import Broker

    if not callable(getattr(Broker, "end_work", None)) or not row.get("work"):
        return
    if row.get("superseded"):
        # a NEWER prompt of the same work exists (a Resume, a GPU-wait retry):
        # the work's admission is that attempt's now — an older row that ends
        # late (a withdrawn POST the sweep gave up on) never ends it (review B1)
        log.info("prompt %s ended %s after a newer prompt of work %s — its admission stays",
                 row.get("id"), outcome, row.get("work"))
        return
    # its outcome rides along: only a ``done`` prompt's samples may set its
    # job's measured profile (R3, step 3a review B1)
    Broker().end_work(str(row["work"]), outcome=str(outcome or ""))


#: Job-end seam: called once per row, at its terminal transition, as
#: ``hook(row_dict, outcome)`` — the admission authority's job end first. A
#: hook that raises is logged, never fails the run.
ON_END: list[Callable[[dict, str], None]] = [end_admitted]


def _db_path() -> Path:
    from okuro.db.engine import okuro_home

    return Path(os.environ.get("OKURO_INFERENCE_DB", str(okuro_home() / "inference.db")))


def _me() -> tuple[int, int]:
    from okuro.inference.broker import proc_start_ticks

    return os.getpid(), int(proc_start_ticks(os.getpid()) or 0)


def _alive(pid: int, start: int) -> bool:
    from okuro.inference.broker import proc_start_ticks

    now = proc_start_ticks(int(pid))
    return now is not None and (not start or int(now) == int(start))


class PromptBook:
    """``runtime_prompts`` in the inference ledger (the GPU core's own store,
    shared by every scope: a runtime is not an isolation's). Every write is
    best-effort: a ledger problem is logged and never fails a run — the
    in-process owner still stops its own prompt."""

    _ready: set = set()
    _ready_lock = threading.Lock()

    def __init__(self, path: Optional[Path] = None):
        self._path = Path(path) if path is not None else None

    @property
    def path(self) -> Path:
        return self._path if self._path is not None else _db_path()

    def _conn(self) -> sqlite3.Connection:
        path = self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000")
        key = str(path)
        if key not in PromptBook._ready:
            with PromptBook._ready_lock:
                for sql in _SQL:
                    conn.execute(sql)
                cols = {r["name"] for r in conn.execute("PRAGMA table_info(runtime_prompts)")}
                if "upstream" not in cols:          # a ledger an earlier build created
                    conn.execute("ALTER TABLE runtime_prompts ADD COLUMN upstream TEXT")
                conn.commit()
                PromptBook._ready.add(key)
        return conn

    def _run(self, fn, empty):
        for attempt in (1, 2):
            try:
                conn = self._conn()
                try:
                    return fn(conn)
                finally:
                    conn.close()
            except sqlite3.OperationalError as exc:
                if attempt == 1 and "no such table" in str(exc):
                    PromptBook._ready.discard(str(self.path))   # a new file at a known path
                    continue
                log.warning("prompt ledger: %s", exc)
                return empty
            except sqlite3.Error as exc:
                log.warning("prompt ledger: %s", exc)
                return empty
        return empty

    def _write(self, sql: str, args: tuple) -> int:
        def go(conn):
            cur = conn.execute(sql, args)
            conn.commit()
            return int(cur.rowcount or 0)
        return self._run(go, 0)

    def _read(self, sql: str, args: tuple = ()) -> list[dict]:
        return self._run(lambda conn: [dict(r) for r in conn.execute(sql, args).fetchall()], [])

    # -- the row's life -----------------------------------------------------
    def open(self, *, work: str, endpoint: str, runtime: Optional[str] = None,
             take: Optional[str] = None, owner: str = JOB,
             owner_proc: Optional[tuple[int, int]] = None,
             upstream: Optional[str] = None) -> str:
        """Write the row BEFORE the prompt is sent; returns okuro's prompt id
        (a canonical uuid4: ComfyUI >= 0.38 keeps it as its own prompt_id).
        ``upstream``: the runtime's own port when ``endpoint`` is its door —
        where a stop is sent (:func:`stop`)."""
        rid = str(uuid.uuid4())
        pid, start = owner_proc or _me()
        now = time.time()
        self._write("INSERT INTO runtime_prompts (id, prompt_id, work, owner, take, endpoint, "
                    "upstream, runtime, pid, start_ticks, state, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (rid, None, str(work), owner, take, str(endpoint), upstream, runtime,
                     int(pid), int(start), SENDING, now, now))
        return rid

    def queued(self, rid: str, prompt_id: str) -> None:
        self._write("UPDATE runtime_prompts SET prompt_id=?, state=?, updated_at=? "
                    "WHERE id=? AND ended_at IS NULL", (str(prompt_id), QUEUED, time.time(), rid))

    def adopt(self, rid: str, owner_proc: Optional[tuple[int, int]] = None) -> None:
        """The row now belongs to THIS process (a takeover's run polls it)."""
        pid, start = owner_proc or _me()
        self._write("UPDATE runtime_prompts SET pid=?, start_ticks=?, updated_at=? "
                    "WHERE id=? AND ended_at IS NULL", (int(pid), int(start), time.time(), rid))

    def want_stop(self, rid: str) -> None:
        """A stop was asked and did not land (its runtime did not answer):
        :func:`sweep` tries again."""
        self._write("UPDATE runtime_prompts SET stop_at=COALESCE(stop_at, ?), updated_at=? "
                    "WHERE id=? AND ended_at IS NULL", (time.time(), time.time(), rid))

    def end(self, rid: str, outcome: str) -> bool:
        """The row's ONE terminal transition (True when this call made it);
        the job-end hooks (:data:`ON_END`) run then, once."""
        now = time.time()
        if not self._write("UPDATE runtime_prompts SET state=?, outcome=?, ended_at=?, "
                           "updated_at=?, stop_at=NULL WHERE id=? AND ended_at IS NULL",
                           (ENDED, outcome, now, now, rid)):
            return False
        row = self.row(rid) or {"id": rid}
        row["superseded"] = self.newer(row)
        for hook in list(ON_END):
            try:
                hook(row, outcome)
            except Exception:  # noqa: BLE001 — the seam never fails a run
                log.exception("prompt %s: job-end hook failed", rid)
        return True

    def newer(self, row: dict) -> bool:
        """A later prompt row of the same work exists: ``row`` is an older
        attempt's, and the work's admission belongs to the newest one."""
        if not row.get("work") or row.get("created_at") is None:
            return False
        return bool(self._read("SELECT 1 FROM runtime_prompts WHERE work=? AND id<>? "
                               "AND created_at>? LIMIT 1",
                               (str(row["work"]), str(row["id"]), float(row["created_at"]))))

    def prune(self, keep_s: float = KEEP_ENDED_S) -> int:
        """Delete rows that ended more than ``keep_s`` ago."""
        return self._write("DELETE FROM runtime_prompts WHERE ended_at IS NOT NULL AND ended_at < ?",
                           (time.time() - float(keep_s),))

    # -- reads ------------------------------------------------------------------
    def row(self, rid: str) -> Optional[dict]:
        rows = self._read("SELECT * FROM runtime_prompts WHERE id=?", (rid,))
        return rows[0] if rows else None

    def ended(self, work: str, outcome: str) -> int:
        """How many of ``work``'s rows ended with ``outcome``."""
        rows = self._read("SELECT COUNT(*) AS n FROM runtime_prompts WHERE work=? AND outcome=? "
                          "AND ended_at IS NOT NULL", (str(work), str(outcome)))
        return int((rows[0] if rows else {}).get("n") or 0)

    def open_rows(self, *, work: Optional[str] = None) -> list[dict]:
        if work is None:
            return self._read("SELECT * FROM runtime_prompts WHERE ended_at IS NULL "
                              "ORDER BY created_at")
        return self._read("SELECT * FROM runtime_prompts WHERE ended_at IS NULL AND work=? "
                          "ORDER BY created_at", (str(work),))


class MemoryBook(PromptBook):
    """A ledger kept in this object only — for a caller that must open no
    database at all (the recipe replay harness: inside a replay only its
    store copy is opened). Same life, same hooks, nothing durable."""

    def __init__(self):
        super().__init__(Path(":memory:"))
        self._rows: dict[str, dict] = {}
        self._lock = threading.Lock()

    def open(self, *, work: str, endpoint: str, runtime: Optional[str] = None,
             take: Optional[str] = None, owner: str = JOB,
             owner_proc: Optional[tuple[int, int]] = None,
             upstream: Optional[str] = None) -> str:
        rid, now = str(uuid.uuid4()), time.time()
        pid, start = owner_proc or (os.getpid(), 0)
        with self._lock:
            self._rows[rid] = {"id": rid, "prompt_id": None, "work": str(work), "owner": owner,
                               "take": take, "endpoint": str(endpoint), "upstream": upstream,
                               "runtime": runtime,
                               "pid": int(pid), "start_ticks": int(start), "state": SENDING,
                               "outcome": None, "stop_at": None, "created_at": now,
                               "updated_at": now, "ended_at": None}
        return rid

    def _update(self, rid: str, **kw) -> bool:
        with self._lock:
            row = self._rows.get(rid)
            if row is None or row["ended_at"] is not None:
                return False
            row.update(kw, updated_at=time.time())
            return True

    def queued(self, rid: str, prompt_id: str) -> None:
        self._update(rid, prompt_id=str(prompt_id), state=QUEUED)

    def adopt(self, rid: str, owner_proc: Optional[tuple[int, int]] = None) -> None:
        pid, start = owner_proc or (os.getpid(), 0)
        self._update(rid, pid=int(pid), start_ticks=int(start))

    def want_stop(self, rid: str) -> None:
        with self._lock:
            row = self._rows.get(rid)
            if row is not None and row["ended_at"] is None and not row["stop_at"]:
                row["stop_at"] = time.time()

    def end(self, rid: str, outcome: str) -> bool:
        if not self._update(rid, state=ENDED, outcome=outcome, ended_at=time.time(),
                            stop_at=None):
            return False
        row = self.row(rid) or {"id": rid}
        row["superseded"] = self.newer(row)
        for hook in list(ON_END):
            try:
                hook(row, outcome)
            except Exception:  # noqa: BLE001
                log.exception("prompt %s: job-end hook failed", rid)
        return True

    def newer(self, row: dict) -> bool:
        with self._lock:
            return any(r["work"] == row.get("work") and r["id"] != row.get("id")
                       and r["created_at"] > float(row.get("created_at") or 0)
                       for r in self._rows.values())

    def prune(self, keep_s: float = KEEP_ENDED_S) -> int:
        return 0

    def row(self, rid: str) -> Optional[dict]:
        with self._lock:
            row = self._rows.get(rid)
            return dict(row) if row is not None else None

    def ended(self, work: str, outcome: str) -> int:
        with self._lock:
            return sum(1 for r in self._rows.values() if r["ended_at"] is not None
                       and r["work"] == str(work) and r["outcome"] == str(outcome))

    def open_rows(self, *, work: Optional[str] = None) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._rows.values() if r["ended_at"] is None
                    and (work is None or r["work"] == str(work))]


def take_key(graph: dict, inputs: Optional[dict] = None) -> str:
    """The request a prompt runs, before okuro touches it (uploads rename
    inputs, components fill names): the caller's graph and its input files.
    A takeover's run with the same key IS the same take (same seed, same
    words) and adopts the running prompt instead of sending it again."""
    h = hashlib.sha256(json.dumps(graph, sort_keys=True, default=str).encode())
    for name in sorted(inputs or {}):
        h.update(name.encode())
        h.update(hashlib.sha256(bytes((inputs or {})[name])).digest())
    return h.hexdigest()


def _http():
    """The HTTP the stop uses: comfy's module defaults, read at CALL time (a
    test routes them to its fake runtime)."""
    from okuro.inference import comfy

    return comfy._default_get, comfy._default_post


def _queue_item(q: dict, row: dict) -> tuple[Optional[str], Optional[str]]:
    """(phase, the runtime's prompt id) of ``row`` in a GET /queue answer:
    found by its prompt id, okuro's own id (ComfyUI kept it), or the
    :data:`OKURO_PROMPT_KEY` okuro put in its extra_data."""
    want = {x for x in (row.get("prompt_id"), row.get("id")) if x}
    for name, phase in (("queue_running", "running"), ("queue_pending", "pending")):
        for it in q.get(name) or []:
            if not isinstance(it, (list, tuple)) or len(it) < 2:
                continue
            extra = it[3] if len(it) > 3 and isinstance(it[3], dict) else {}
            if it[1] in want or extra.get(OKURO_PROMPT_KEY) == row.get("id"):
                return phase, str(it[1])
    return None, None


def _refused(exc: BaseException) -> bool:
    """A connection the runtime's own port refused (nothing listens there)."""
    reason = getattr(exc, "reason", None)
    return isinstance(exc, ConnectionRefusedError) or isinstance(reason, ConnectionRefusedError)


def stop(row: dict, *, book: Optional[PromptBook] = None, get=None, post=None,
         why: str = "", gone: str = GONE, grace: bool = True) -> str:
    """Take ONE okuro prompt off its runtime: a /queue delete while it waits,
    a TARGETED /interrupt while it runs (never a global one). Its queue is
    read first; unreadable, both calls are sent by its id (each is a no-op
    when it does not apply; delete first, so a prompt that starts in between
    is still interrupted). Returns the outcome: ``stopped``, ``gone`` (not
    live there — nothing to stop) or ``retry`` (the runtime did not answer:
    the row keeps ``stop_at`` and :func:`sweep` tries again).

    Sent to the runtime's OWN port (``upstream``) when the row has one, never
    through its door (review L-0): a door request counts as the runtime's
    activity (it postpones its idle stop) and a door GET STARTS a stopped
    runtime. A runtime whose own port refuses the connection runs no
    prompt (ComfyUI's queue lives in its process): the row ends ``stopped``
    (the runtime stopped) and nothing is started."""
    book = book or PromptBook()
    dget, dpost = _http()
    get, post = get or dget, post or dpost
    upstream = row.get("upstream")
    ep, rid = str(upstream or row["endpoint"]), str(row["id"])
    try:
        q = get(f"{ep}/queue")
    except Exception as exc:  # noqa: BLE001 — unreadable: stop by id below
        if upstream and _refused(exc):
            book.end(rid, STOPPED)
            log.info("prompt %s (work %s) stopped: its runtime stopped (%s is not running — "
                     "nothing is started to stop it)", rid, row.get("work"), ep)
            return STOPPED
        log.debug("prompt %s: queue of %s unreadable: %s", rid, ep, exc)
        q = None
    readable = isinstance(q, dict) and ("queue_running" in q or "queue_pending" in q)
    if readable:
        phase, pid = _queue_item(q, row)
        if phase is None:
            if grace and row.get("state") == SENDING and \
                    time.time() - float(row.get("created_at") or 0) < SENDING_GRACE_S:
                # its POST may still be held at the door (a grow can take
                # minutes): not there YET is not gone — tried again by the sweep
                book.want_stop(rid)
                return "retry"
            # not live there: finished unseen, lost — or, for a caller that
            # just took it off (``gone=STOPPED``), stopped
            book.end(rid, gone)
            return gone
    else:
        phase, pid = None, (row.get("prompt_id") or rid)
    try:
        if phase in (None, "pending"):
            post(f"{ep}/queue", {"delete": [pid]})
        if phase in (None, "running", "pending"):
            # pending too: it may have started since the read (targeted: a
            # no-op unless THIS prompt executes)
            post(f"{ep}/interrupt", {"prompt_id": pid})
    except Exception as exc:  # noqa: BLE001 — tried again by the sweep
        log.warning("prompt %s (work %s) on %s not stopped yet (%s): %s", rid, row.get("work"),
                    ep, why or "stop", exc)
        book.want_stop(rid)
        return "retry"
    book.end(rid, STOPPED)
    log.info("prompt %s (work %s) taken off %s (%s, it was %s)", pid, row.get("work"), ep,
             why or "stop", phase or "unknown")
    return STOPPED


def withdraw(row: dict, *, book: Optional[PromptBook] = None, get=None, post=None,
             settle_s: Optional[float] = None, recheck_s: Optional[float] = None,
             later=None) -> None:
    """End the row of a POST its caller withdrew before the runtime answered
    it (Make's Pause cut the door-held /prompt) — ``withdrawn``, NOW: the
    door drops a load whose client left, so nothing reached the runtime, and
    every open admission of the work is this attempt's at this instant (its
    end hooks run once, here). Never ``sending`` for SENDING_GRACE_S and
    ended an hour later (review B1).

    A relay that raced the cut is caught by two safety looks at its
    runtime's queue, at ``settle_s`` and ``recheck_s`` after the cut
    (:data:`WITHDRAW_SETTLE_S`, :data:`WITHDRAW_RECHECK_S`), both OFF the
    caller's thread (``later(delay, fn)``; default a daemon timer, no lock
    held — a Make worker slot, one per GPU, is free at once): found there,
    or the queue unreadable = taken off by its own id (:func:`stop`, a
    targeted delete + interrupt); the row keeps ``withdrawn``."""
    book = book or PromptBook()
    book.end(str(row["id"]), WITHDRAWN)
    settle = WITHDRAW_SETTLE_S if settle_s is None else float(settle_s)
    recheck = WITHDRAW_RECHECK_S if recheck_s is None else float(recheck_s)

    def look() -> None:
        ep = str(row.get("upstream") or row["endpoint"])
        try:
            q = (get or _http()[0])(f"{ep}/queue")
        except Exception:  # noqa: BLE001 — unreadable: stop by id (targeted, a no-op if absent)
            q = None
        seen = isinstance(q, dict) and ("queue_running" in q or "queue_pending" in q)
        if seen and _queue_item(q, row)[0] is None:
            return                                      # not there: nothing to stop
        if stop(row, book=book, get=get, post=post, why="relayed after its withdraw",
                gone=WITHDRAWN, grace=False) == STOPPED and seen:
            log.warning("prompt %s (work %s) reached its runtime after its withdraw — "
                        "taken off by its id", row.get("id"), row.get("work"))

    for at in sorted({max(0.0, settle), max(0.0, recheck)}):
        if at > 0:
            (later or _timer)(at, look)


def _timer(delay_s: float, fn) -> None:
    """``fn`` on its own daemon thread after ``delay_s`` (never raises)."""
    def run() -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001 — a safety look never fails anyone
            log.exception("withdraw look failed")
    t = threading.Timer(float(delay_s), run)
    t.daemon = True
    t.start()


def end_work(work: str, *, why: str = "", book: Optional[PromptBook] = None,
             get=None, post=None) -> list[str]:
    """Every open prompt of ``work`` off its runtime (its owner reached a
    terminal state). Returns the row ids stopped. Never raises."""
    out: list[str] = []
    try:
        book = book or PromptBook()
        for row in book.open_rows(work=str(work)):
            if stop(row, book=book, get=get, post=post, why=why) == STOPPED:
                out.append(str(row["id"]))
    except Exception:  # noqa: BLE001 — a terminal state is never undone by its cleanup
        log.exception("prompts of work %s not stopped", work)
    return out


def sweep(*, job_ended: Optional[Callable[[str], Optional[bool]]] = None,
          alive: Callable[[int, int], bool] = _alive, book: Optional[PromptBook] = None,
          get=None, post=None) -> list[str]:
    """Stop what no one owns any more (run where takeovers run: the
    orchestrator's start and its 30 s resume loop):

    * a row whose stop did not land (``stop_at``) — tried again;
    * a ``call`` row whose caller process is gone — nobody will collect it;
    * a ``job`` row whose submitter is gone and whose job has ENDED
      (``job_ended(work)`` True; None = not this scope's job: left alone).

    A ``job`` row of a job that is still active is its takeover's: adopted
    by the run that resumes it, or stopped when the job ends."""
    out: list[str] = []
    try:
        book = book or PromptBook()
        book.prune()
        for row in book.open_rows():
            pid, start = int(row.get("pid") or 0), int(row.get("start_ticks") or 0)
            if row.get("stop_at"):
                why = "a stop asked earlier"
            elif alive(pid, start):
                continue
            elif row.get("owner") == CALL:
                why = "its caller is gone"
            elif job_ended is not None and job_ended(str(row["work"])):
                why = "its job ended while its process was gone"
            else:
                continue
            if stop(row, book=book, get=get, post=post, why=why) == STOPPED:
                out.append(str(row["id"]))
    except Exception:  # noqa: BLE001
        log.exception("prompt sweep failed")
    return out


__all__ = ["CALL", "DONE", "ENDED", "FAILED", "GONE", "JOB", "KEEP_ENDED_S", "MemoryBook",
           "OKURO_PROMPT_KEY", "ON_END", "PromptBook", "QUEUED", "REFUSED", "SENDING", "SENDING_GRACE_S", "STOPPED",
           "WITHDRAWN", "WITHDRAW_RECHECK_S", "WITHDRAW_SETTLE_S", "end_work", "stop", "sweep", "take_key",
           "withdraw"]
