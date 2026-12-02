# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The slice loop every Make batch runs — extracted from make_test_batch
#          (Prompt Sets P3) so a test batch and a Prompt Set run share ONE loop:
#          <= 6 runs out at a time, and the moment one settles the next pending
#          run takes its place (PER-CARD REFILL, owner 2026-11-24 option a: no
#          run-wide slice barrier — a slower card never paces a faster one;
#          one top-up counts as a slice) — only while the owner's own Make
#          line is empty (owner first); a
#          run whose machine-readable reason is a GPU wait goes back to pending
#          (never its words: a real timeout fails, step 2b); no run goes out 03:30–06:30 (the
#          caller exits 78 and the runner re-queues the unit until 06:30).
#          A run its own WRITING holds (F1, owner 2026-11-23: the writing
#          guard's TYPED wait, wait_reason.GPU_WRITING, through line.get)
#          takes no place: the models whose prompts are
#          ready keep producing where they fit while the writer writes; the
#          held model's other runs are not sent to wait behind it (unless one
#          of them was made while it was held: it fits elsewhere); at most
#          ``size`` (<= 6) runs out that the writing does not hold, twice that
#          in all.
#          WHERE the runs are kept is the caller's row store (a port): a file
#          for test_batch, okuro.db rows for a Prompt Set run. A batch takes NO
#          GPU lease of its own — its runs reach the runtime through the
#          runtime's door, which holds the one lease (gotcha d3f5c278).
# index: SLICE_MAX / REQUEUE_MAX / POLL_S | PENDING SUBMITTED DONE FAILED |
#        is_gpu_wait | writing_holds | class RowStore (the port) | class MakeLine
#        (get [+ its typed wait] on this process's Make queue / owner_busy(own):
#        live non-test Make jobs the batch did not submit) |
#        def run_slices
# AGENT_HEADER_END -->
"""The slice loop of a Make batch, over a row store."""

from __future__ import annotations

from typing import Callable, Optional, Protocol

#: most Make runs in one slice (critique L7: a deploy drain waits for them)
SLICE_MAX = 6
REQUEUE_MAX = 6
POLL_S = 10.0

PENDING, SUBMITTED, DONE, FAILED = "pending", "submitted", "done", "failed"


def is_gpu_wait(reason: Optional[str]) -> bool:
    """A Make run that ended on a GPU WAIT — by its ONE machine-readable
    reason (MakeJob.error_reason, inference/wait_reason), never by its words
    (p0 S4-04: "timed out" re-queued a row up to 6x while its prompt still
    rendered). Make keeps a GPU-waiting job WAITING in its own line, so a
    FAILED job carries no wait code and is never re-queued as one."""
    from okuro.inference.wait_reason import is_wait

    return is_wait(reason)


def writing_holds(answer: dict) -> bool:
    """A Make run still on its way whose load its own run's WRITING holds —
    by its TYPED wait only (``line.get``'s ``wait`` = wait_reason.GPU_WRITING:
    the writing guard keeps it out until every prompt is written), never by
    words (F1)."""
    from okuro.inference.wait_reason import GPU_WRITING

    return answer.get("state") in ("waiting", "running") and answer.get("wait") == GPU_WRITING


class RowStore(Protocol):
    """Where a batch keeps its runs. ``runs``: one dict per run —
    ``{"item", "status", "make_job", "requeues", "asset_ids", "error"
    [, "error_class", "engine"]}`` (``engine``: the model it is made with —
    absent = the batch's one model), ``status`` one of PENDING / SUBMITTED / DONE /
    FAILED; ``slices``: how many times the loop sent runs to Make (one top-up
    of 1..size runs — per-card refill, 2026-11-24); ``save()`` makes the
    current state survive the unit (a quiet-window exit, a lost unit, a
    restart). The loop sets ``rounds`` / ``look_s`` as it returns: the rounds
    this unit's loop went and the seconds it spent reading Make's line
    (summed over its calls in the unit) — the job's final line reports them."""

    runs: list[dict]
    slices: int

    def save(self) -> None: ...


class MakeLine:
    """What a batch reads from Make: a run's state and whether the owner's
    own line is busy. The default talks to this process's Make queue (the
    unit owns its runs; make_jobs makes them survive it) — tests pass a fake.
    Each kind adds its own ``submit``."""

    def __init__(self, queue=None):
        self._queue = queue

    def _q(self):
        if self._queue is None:
            from okuro.media import make

            self._queue = make.QUEUE
        return self._queue

    def get(self, job_id: str) -> dict:
        return self._read([job_id])[str(job_id)]

    def answers(self, job_ids) -> dict:
        """``{job id: answer}`` for every run on its way, read at once (plan
        item 4). A port that answers with its own ``get`` is asked through it,
        one run at a time — its own answer is never bypassed."""
        if type(self).get is not MakeLine.get:
            return {str(j): self.get(j) for j in job_ids}
        return self._read(job_ids)

    def _read(self, job_ids) -> dict:
        """Each job from this process's Make queue, and the TYPED wait of the
        ones being made (F1: wait_reason.GPU_WRITING while the GPU owner's
        queue keeps their load out for their run's writing — work id = the
        Make job's id) from ONE writing-guard read for all of them: no per-run
        inference.db open in the polling loop. A run still in Make's line has
        no load yet, so no wait."""
        from okuro.inference.wait_reason import GPU_WRITING

        q = self._q()
        jobs = {str(j): q.get(j) for j in job_ids}
        making = [jid for jid, job in jobs.items()
                  if job is not None and getattr(job, "state", None) == "running"]
        held: set = set()
        if making:
            from okuro.inference import writing_guard

            held = {str(w) for w in writing_guard.held_works(making)}
        out = {}
        for jid, job in jobs.items():
            if job is None:
                out[jid] = {"state": "missing", "error": "Make job not found"}
                continue
            out[jid] = {"state": job.state, "error": job.error,
                        "asset_ids": list(job.asset_ids),
                        "error_class": getattr(job, "error_class", None),
                        "reason": getattr(job, "error_reason", None),
                        "wait": GPU_WRITING if jid in held else None}
        return out

    def owner_busy(self, own=()) -> bool:
        """The owner's own Make line is busy: a live Make job that is no test
        run (make.owner_jobs_active) and none of ``own`` — the Make job ids
        the batch itself submitted (store.runs[].make_job, declared by
        run_slices; never inferred from a mode or a process). A normal list
        run's rows are mode "set" — the owner's own work to every other
        batch — and would keep its own refill waiting (2026-11-24; a red
        run's rows are in its isolation's store, never listed)."""
        from okuro.media import make

        mine = {str(j) for j in own}
        return any(str(j["id"]) not in mine for j in make.owner_jobs_active())

    def withdraw(self, job_id: str) -> bool:
        """Take a Make job that still waits out of this process's line (a row
        the owner skipped or paused); one already being made is left (False)."""
        return bool(self._q().withdraw(job_id))

    def take_back(self, job_id: str) -> bool:
        """Take a run the batch sent back before it ran (owner first, Pause):
        it leaves this process's line and Make's store — no "Skipped" entry
        anywhere (owner 2026-11-24); one already being made is left (False).
        :meth:`withdraw` stays the owner's own skip."""
        return bool(self._q().take_back(job_id))

    def held(self, job_ids) -> None:
        """Tell this process's Make queue which of its jobs their run's
        writing holds (K1, plan item 5): they do not count against its worker
        pool, so a waiting run that fits beside the writing finds a worker."""
        self._q().set_held(list(job_ids))


#: why :func:`run_slices` stopped before every run settled
QUIET, HELD = "quiet", "held"


def run_slices(store: RowStore, *, line, submit: Callable[[dict], str], size: int = SLICE_MAX,
               requeue_max: int = REQUEUE_MAX, poll: float = POLL_S,
               clock: Callable[[], float], sleep: Callable[[float], None],
               tz: Optional[str] = None, max_loops: Optional[int] = None,
               prepare: Optional[Callable[[list[dict]], None]] = None,
               name: str = "batch", held: Optional[Callable[[], bool]] = None,
               refresh: Optional[Callable[[], None]] = None,
               ahead: Optional[Callable[[Callable[[], bool]], bool]] = None,
               quiet: bool = True) -> tuple:
    """Run every pending run of ``store`` through Make, at most ``size`` at a
    time, until each one settled (done or failed) — or until the quiet
    window: then ``(QUIET, log)`` and the caller exits
    :data:`okuro.jobs.kinds.EXIT_QUIET`. ``(False, log)`` when everything
    settled.

    PER-CARD REFILL (owner 2026-11-24, option a): the moment a run settles,
    its place goes to the next pending run — never "the next slice when the
    whole last one settled". Make's line then always holds a waiting run, so
    a card whose run is done takes the next one at once and a slower card
    never paces a faster one (measured on red list run 38489e262345: gpu0
    idled 30-31 s nine times waiting for gpu1's last run of the slice). One
    top-up of 1..``size`` runs counts as one slice (``store.slices``).

    ``line`` answers ``get(make job id)`` and ``owner_busy(own)`` (``own``:
    the Make job ids this batch submitted — the batch DECLARES its own work,
    so its own rows are never taken for the owner's); a line with
    ``answers(job ids)`` is read once per look for every run out (the real
    one: one writing-guard read, not one per run), and a line with
    ``held(job ids)`` is told each look which runs the writing holds (the
    real one: they free their Make worker — K1); a line with
    ``take_back(job id)`` takes a run back WITHOUT a trace (Pause, owner
    first: the real one drops the never-run job from Make's store — no
    "Skipped" entry), else ``withdraw``;
    ``submit(run) -> make job id`` hands one run to Make (an exception fails
    that run: "not submitted: …"). ``prepare(runs)`` (optional) readies the
    next ``size`` pending runs while the ones out are on the GPU — and the
    first ones before they are submitted; it must not raise (an error is
    logged and the runs go on).

    The owner's controls (owner 2026-11-04), both optional: ``refresh()``
    first on every round — the store reads what the owner changed (a row
    skipped, a failed row tried again); ``held()`` true = Pause: no new
    run goes out (asked again once runs got ready — getting ready can take
    long: a list run writes every prompt first), every run still waiting in
    Make's line is withdrawn
    (taken back: back to pending, no trace), the ones being made finish — then
    ``(HELD, log)``.

    ``ahead(yield_to)`` (optional; owner 2026-11-06: pictures start while
    prompts are written): while runs are on the GPU the loop writes the
    next rows instead of sleeping; ``yield_to()`` turns true the moment a
    run can go out (one on its way settled and a pending run may take its
    place), so writing stops between two rows and no card is kept waiting.
    False = nothing left to write. (While the owner's own Make jobs go
    first, nothing of the batch runs — not even its writing.)
    ``quiet=False``: the quiet window does not stop it (an isolated list run,
    owner 2026-11-06).

    OWNER FIRST FOR QUEUED WORK (owner 2026-11-24): while the owner's own
    Make line is busy, no run goes out AND every run still waiting in Make's
    line goes back to pending (taken back, the Pause path; its prompt
    is kept) — the owner's job then waits behind at most the one run each
    card is making. Noticed at the next round, or while the batch writes
    ahead at the next row.

    THE WRITING GUARD (F1, owner 2026-11-23): a run whose load its own run's
    writing holds (:func:`writing_holds` — the typed wait ``line.get``
    carries) takes no place of the ``size``: it goes on by itself once
    every prompt is written. No run of a model the writing holds goes out
    meanwhile — it would only wait behind it — unless a run of that model
    was made while another was held (it fits beside the writing elsewhere:
    22:26 on 2026-11-23, gpu0 had room for the model its gpu1 run waited
    with). Bounded: at most ``size`` runs out that the writing does not
    hold, ``2 * size`` out in all; no run goes out in the quiet window, and
    QUIET comes only once nothing is out."""
    from okuro.jobs.runner import in_quiet_window

    log: list[str] = []
    loops = 0
    #: seconds this call spent reading Make's line (look), for the final line
    looked = [0.0]
    #: the runs the line was last told its writing holds (K1)
    told: list[frozenset] = [frozenset()]

    def take_back(job_id) -> bool:
        # a run the batch takes back before it ran leaves no trace (owner
        # 2026-11-24); a line without take_back withdraws it (read only when
        # needed: a line that never withdraws need not have either)
        fn = getattr(line, "take_back", None)
        return bool(fn(job_id) if fn is not None else line.withdraw(job_id))
    rounds0, look0 = int(getattr(store, "rounds", 0) or 0), float(getattr(store, "look_s", 0) or 0)

    def finish(stop):
        # every way out: the rounds and the reading time go to the store
        store.rounds = rounds0 + loops
        store.look_s = look0 + looked[0]
        return stop, log
    #: models one run of which was made while another of theirs was held by
    #: the writing: they fit beside it somewhere — their runs keep going out
    fits: set = set()

    def model(r: dict):
        return r.get("engine")

    def mine() -> frozenset:
        # the Make jobs this batch submitted: its own work, declared
        return frozenset(str(r["make_job"]) for r in store.runs if r.get("make_job"))

    def ready(runs: list[dict]) -> None:
        if prepare is None or not runs:
            return
        try:
            prepare(runs)
        except Exception as exc:  # noqa: BLE001 — getting ready never stops the batch
            log.append(f"prepare failed: {exc!r}"[:300])

    def look() -> dict:
        # what Make says of every run on its way, read once: {id(run): answer}
        t0 = clock()
        out = [r for r in store.runs if r["status"] == SUBMITTED]
        many = getattr(line, "answers", None)
        got = many([r["make_job"] for r in out]) if many is not None and out else {}
        seen = {id(r): got.get(str(r["make_job"])) or line.get(r["make_job"]) for r in out}
        held_now = {model(r) for r in out if writing_holds(seen[id(r)])}
        fits.update(model(r) for r in out
                    if seen[id(r)].get("state") == "done" and model(r) in held_now)
        note = getattr(line, "held", None)
        now_held = frozenset(str(r["make_job"]) for r in out if writing_holds(seen[id(r)]))
        if note is not None and now_held != told[0]:
            # K1: the runs the writing holds free their Make worker — said
            # when the set changes (a hold begins or ends), not every look
            note(sorted(now_held))
            told[0] = now_held
        looked[0] += max(0.0, clock() - t0)
        return seen

    def next_rows(seen: dict) -> list[dict]:
        # the runs that go out now, [] = none (per-card refill): every run on
        # its way that the writing does not hold takes one of ``size`` places,
        # a settled one frees its place AT ONCE — no wait for the others; none
        # of a model the writing holds (unless it fits elsewhere); at most
        # ``size`` runs out that the writing does not hold, ``2 * size`` in all
        out = [r for r in store.runs if r["status"] == SUBMITTED]
        answers = [seen.get(id(r)) or {} for r in out]
        kept = [r for r, a in zip(out, answers) if writing_holds(a)]
        busy = sum(1 for a in answers
                   if a.get("state") in ("waiting", "running") and not writing_holds(a))
        waits = {model(r) for r in kept} - fits
        room = min(size - busy, 2 * size - busy - len(kept))
        if room <= 0:
            return []
        return [r for r in store.runs if r["status"] == PENDING and model(r) not in waits][:room]

    def in_line(seen: dict) -> list[dict]:
        # the runs still WAITING in Make's line (no worker took them yet)
        return [r for r in store.runs if r["status"] == SUBMITTED
                and (seen.get(id(r)) or {}).get("state") == "waiting"
                and not writing_holds(seen.get(id(r)) or {})]

    def may_start() -> bool:
        # the writing ahead stops between two rows: a run can go out now (one
        # on its way settled and a pending one takes its place), or the runs
        # still in Make's line must go back for the owner's own job
        if quiet and in_quiet_window(clock(), tz):
            return False
        seen = look()
        return bool(next_rows(seen)) or (bool(in_line(seen)) and line.owner_busy(own=mine()))

    def wrote_ahead(yield_to: Callable[[], bool]) -> bool:
        # the wait goes to the next rows' prompts (False: none is left)
        if ahead is None:
            return False
        try:
            return bool(ahead(yield_to))
        except Exception as exc:  # noqa: BLE001 — the prompts ahead never stop the batch
            log.append(f"ahead failed: {exc!r}"[:300])
            return False

    while True:
        loops += 1
        if max_loops is not None and loops > max_loops:
            raise RuntimeError(f"{name}: loop limit reached (test guard)")
        if refresh is not None:
            refresh()
        seen = look()
        # 1. settle what is in flight
        for r in store.runs:
            if r["status"] != SUBMITTED:
                continue
            j = seen.get(id(r)) or line.get(r["make_job"])
            st = j.get("state")
            if st == "done":
                r.update(status=DONE, asset_ids=list(j.get("asset_ids") or []), error=None)
            elif st in ("failed", "cancelled", "missing"):
                if st == "failed" and is_gpu_wait(j.get("reason")) and r["requeues"] < requeue_max:
                    r.update(status=PENDING, requeues=r["requeues"] + 1, error=j.get("error"))
                    log.append(f"requeue {r['make_job']} (GPU wait): {j.get('error')}")
                else:
                    r.update(status=FAILED, error=j.get("error") or st,
                             error_class=j.get("error_class"))
        store.save()
        inflight = [r for r in store.runs if r["status"] == SUBMITTED]
        pending = [r for r in store.runs if r["status"] == PENDING]
        if not inflight and not pending:
            return finish(False)
        # the owner paused: nothing new starts; what waits in line goes back
        if held is not None and held():
            for r in inflight:
                if take_back(r["make_job"]):
                    log.append(f"paused: {r['make_job']} back to pending")
                    r.update(status=PENDING, make_job=None, error=None)
            store.save()
            if not any(r["status"] == SUBMITTED for r in store.runs):
                return finish(HELD)
            sleep(poll)                     # the one being made finishes
            continue
        # 2. top up: a place a settled run freed is filled at once — no wait
        #    for the other runs on their way (per-card refill), a run its own
        #    writing holds aside (F1) — and only while the owner's line is empty
        batch = next_rows(seen)
        queued = in_line(seen)
        if batch and quiet and in_quiet_window(clock(), tz):
            if not inflight:
                store.save()
                return finish(QUIET)
            batch = []                      # nothing goes out in the window; what is out goes on
        if (batch or queued) and line.owner_busy(own=mine()):
            # OWNER FIRST for queued work too (owner 2026-11-24, plan item 2):
            # nothing new goes out, and what still waits in Make's line goes
            # back to pending (the Pause path; its prompt is kept) — the
            # owner's own job then waits behind at most the one run each card
            # is making
            for r in queued:
                if take_back(r["make_job"]):
                    log.append(f"owner first: {r['make_job']} back to pending")
                    r.update(status=PENDING, make_job=None, error=None)
            store.save()
            sleep(poll)
            continue
        if batch:
            ready(batch)
            if held is not None and held():
                continue                    # paused while it got ready: nothing new starts
            # rows that failed while they got ready (a refused prompt) are not submitted
            batch = [r for r in batch if r["status"] == PENDING]
            if not batch:
                store.save()
                continue
            store.slices += 1
            for r in batch:
                try:
                    r["make_job"] = submit(r)
                    r["status"] = SUBMITTED
                except Exception as exc:  # noqa: BLE001 — NotReady / RecipeError: this run fails
                    from okuro.media.make import failure_class

                    # a refused request (ValueError: no fitting mode, a bad pin)
                    # is refused again on a retry; NotReady may pass later
                    r.update(status=FAILED, error=f"not submitted: {exc}",
                             error_class=failure_class(exc))
            store.save()
            # ``size`` runs ahead of the GPU: the next ones get ready while these run
            ready([r for r in store.runs if r["status"] == PENDING][:size])
            continue
        if not wrote_ahead(may_start):
            sleep(poll)


__all__ = ["DONE", "FAILED", "HELD", "MakeLine", "PENDING", "POLL_S", "QUIET", "REQUEUE_MAX",
           "RowStore", "SLICE_MAX", "SUBMITTED", "is_gpu_wait", "run_slices", "writing_holds"]
