# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The `studio_flow` job kind (okuro-studio v2 S1-b): ONE run of a Studio
#          flow, made on the server — the page may close. Its unit re-enters
#          the isolation the run was started in (jobs/work: ISO_ARG), so its
#          Make jobs go to that isolation's queue and store. The run's takes
#          were planned at the start (media/studio_runs.start_run, the page's
#          rules — media/studio_plan); the job makes them ONE AT A TIME in plan
#          order, as the page did: each node's request is built from the flow
#          as it is NOW and the CHOSEN take of what feeds it, with a FIXED seed
#          (an unchanged request is served from Made), and submitted through
#          make.QUEUE.submit (make_set's internal path). A failed node skips
#          the nodes it feeds; the others go on. Before each NEW step inside an
#          isolation it asks okuro's API whether the isolation is still open
#          (isolation.open_now — this process cannot see its sessions); closed
#          = the run PARKS (hold locked) and the job ends. Inside an
#          isolation a RELAUNCH (attempt 2+) makes nothing and parks "ended":
#          an isolated run is only taken up again by the person's Resume. The
#          person's Pause takes back a step still waiting in Make's line; the
#          step being made finishes. A step ALREADY in Make when the isolation
#          locks finishes too (owner 2026-11-01: the lock wait was removed, an
#          isolated Make job in line runs on) — only no NEW step starts. Before
#          it ends on a hold the job hands the run back (studio_runs.release):
#          a Resume then starts a new job; one that came first is taken up. Cancel: every Make job of the run still
#          waiting or running is cancelled here, then the job ends. A GPU wait
#          is read from the Make job's ONE machine-readable reason
#          (inference/wait_reason, slotline step 2b) — never from its words.
#          A Maker with ROLE edges (S3e) runs its compiled role plan step by
#          step (_role_step): ok:false parks it for the person; a read step
#          uses the S2-a reader, every Make step is a take of its step index.
#          COMBINE (design v2 §6) is made HERE, on the CPU, never in Make
#          (_combine_step: media/studio_combine through the port) — a take like
#          any Maker's. A port the run READS (Music's Film, a score for a film)
#          is read into the step's words by the reader, and the film's length
#          sets the step's length, held to what the Module makes and said so
#          (_score); Make is given words and a length, never the film.
# index: POLL_S / REQUEUE_MAX / CANCEL_WAIT_S / READ_WAIT_S / WAIT | validate | is_gpu_wait |
#        class FlowPort (make_batch.MakeLine + submit / cancel / standing /
#        text_of / recipe_of / palette / is_open / compile / read / reading_of / last_frame /
#        combine / seconds_of / lengths) | progress |
#        run | _step / _submit / _locked_now | _combine_step | _score (SCORE_WORDS, LENGTH_KNOB) |
#        _role_step (+ _read_more: a field the reading lacks, read on demand — gap G1;
#        _park_you, _inputs, _step_seed)
# AGENT_HEADER_END -->
"""Studio flow run job.

args::

    {"run": "<studio_flow_runs id>", "poll_s": 2.0?}

Exit: 0 when the run ended its way (done, parked, cancelled) or made at least
one step; 3 when there is no such run, or no step of a failed run was made.
"""

from __future__ import annotations

import json
import time
from typing import Callable, Optional

from okuro.jobs.make_batch import MakeLine

#: how often the job reads the run (the person's Pause / Cancel) and its Make job
POLL_S = 2.0
#: a step whose Make job failed on a GPU wait is made again at most this often
REQUEUE_MAX = 6
#: after a cancel, how long the job waits for its Make jobs to stop
CANCEL_WAIT_S = 120.0
#: how long one read of a role plan waits in the job before it polls again
READ_WAIT_S = 2.0
#: _step's answer: nothing started, something is being read — poll again
WAIT = "wait"

#: an isolated relaunch, in plain words (hold "ended"; the page shows Resume)
NOT_AGAIN = ("its job ended and was started again, and work in the private session never runs "
             "again on its own")


def validate(args: dict) -> None:
    if not isinstance(args.get("run"), str) or not args["run"]:
        raise ValueError("studio_flow needs args.run: a Studio flow run id")
    poll = args.get("poll_s", POLL_S)
    if isinstance(poll, bool) or not isinstance(poll, (int, float)) or poll <= 0:
        raise ValueError("args.poll_s is a number of seconds above 0")


def is_gpu_wait(reason: Optional[str]) -> bool:
    """A Make run that ended on a GPU WAIT — by its ONE machine-readable
    reason (MakeJob.error_reason, inference/wait_reason), never by its words.
    Make keeps a GPU-waiting job WAITING in its own line, so a FAILED job
    carries no wait code: a budget timeout or a failed start is never made
    again as one (memory 1f8247e7, p0 S4-04)."""
    from okuro.inference.wait_reason import is_wait

    return is_wait(reason)


class FlowPort(MakeLine):
    """What a flow run needs from Make and okuro: one node's run (``submit``),
    a Make job's state, cancel / withdraw, the Live Modules as nodes, a text
    result's words, the Recipe a result ran, and whether the isolation is
    still open. The default talks to this process's Make queue — tests pass a
    fake."""

    def submit(self, body: dict, seed: int, *, preview: Optional[str] = None,
               priority: Optional[str] = None) -> str:
        """One Make: ``body`` {ability, words, quality, settings?, engine?,
        camera?} — ``engine`` pins the model; ``camera`` is the node's camera
        v1 (Film plan A2: a shot's clip move); ``preview`` is a translate-
        preview ticket id (S3ab: Make reuses the previewed words when the
        request still matches the ticket, else it writes them fresh)."""
        return self._q().submit(ability=body["ability"], words=body["words"],
                                quality=body["quality"], settings=body.get("settings"),
                                seed=int(seed), engine=body.get("engine") or None,
                                **({"camera": body["camera"]} if body.get("camera") else {}),
                                **({"preview": preview} if preview else {}),
                                **({"priority": priority} if priority else {})).id

    def preview(self, body: dict) -> dict:
        """The FINAL words one step's Make will send (Film plan A3's fact
        check) — the existing translate preview, in this unit's scope (inside
        an isolation: its word check and its own local writer, nothing leaves
        it): ``{sent, preview (the ticket id), …}``. Raises as Make's submit."""
        from okuro.media import translate_preview

        return translate_preview.preview(ability=body["ability"], words=body.get("words") or "",
                                         quality=body.get("quality") or "quick",
                                         engine=body.get("engine") or None,
                                         settings=body.get("settings"), camera=body.get("camera"))

    def same_person(self, asset: str, entry: dict) -> dict:
        """THE SAME-PERSON CHECK (Character I) of one made result against a
        kept person's views — in this unit's scope (inside an isolation: its
        picture rules, a local route only, its store). Answers at once when it
        is cached; else it waits a little and answers waiting / checking (the
        job polls)."""
        from okuro.media import studio_identity

        return studio_identity.check(asset, entry, wait_s=READ_WAIT_S)

    # --- a Maker with role edges (S3e) ------------------------------------------------------
    def compile(self, request: dict) -> dict:
        """The role compiler, in process (it is pure)."""
        from okuro.media.use_as_compile import compile_roles

        return compile_roles(**request)

    def read(self, asset: Optional[str] = None, text: Optional[str] = None,
             focus: Optional[str] = None, lens: Optional[dict] = None) -> dict:
        """The S2-a reader (never Make): the reading of a picture or words —
        cached, else read now; waits a little, then answers its state.
        ``lens``: one named property read on demand (studio_reader.property_lens)."""
        from okuro.media import studio_reader

        return studio_reader.read(asset=asset, text=text, lens=lens,
                                  focus={"text": focus} if focus else None, wait_s=READ_WAIT_S)

    def reading_of(self, asset: Optional[str] = None, text: Optional[str] = None,
                   lens: Optional[dict] = None) -> Optional[dict]:
        """A source Thing's done MAIN reading (no lens, no focus) — with
        ``lens``, that property read on demand (gaps G1/G2): its stored one,
        else read now — None while it is being read."""
        from okuro.media import studio_reader
        from okuro.media import studio_roles as RO

        got = RO.stored_reading(asset, text, lens=lens)
        if got is not None:
            return got
        try:
            ans = self.read(asset=asset, text=text, **({"lens": lens} if lens else {}))
        except (studio_reader.EngineDown, studio_reader.EngineBusy):
            return None                       # the reader comes back: asked again
        except Exception as exc:  # noqa: BLE001 — ReaderError / NotFound: the person fixes it
            raise RO.RoleError(f"okuro could not read something this step is given ({exc})") from exc
        if ans.get("state") == "done":
            return ans
        if ans.get("state") in ("failed", "refused"):
            raise RO.RoleError("okuro could not read something this step is given")
        return None

    def last_frame(self, clip: str) -> str:
        """A film's LAST frame as a derived picture (gap G7: a "Last frame"
        connection) — THE frame path, in this unit's scope (inside an
        isolation: its store); CPU only, never Make."""
        from okuro.media.studio_readable import last_frame_of

        return last_frame_of(clip)

    def get(self, job_id: str) -> dict:
        job = self._q().get(job_id)
        if job is None:
            return {"state": "missing", "error": "Make job not found"}
        return {"state": job.state, "error": job.error, "asset_ids": list(job.asset_ids),
                "error_class": getattr(job, "error_class", None),
                "reason": getattr(job, "error_reason", None),
                "engine": getattr(job, "engine", None)}

    def cancel(self, job_id: str) -> bool:
        return bool(self._q().cancel(job_id))

    def standing(self, job_id: str) -> str:
        from okuro.media import make

        return make.job_standing(job_id, queue=self._q())

    def text_of(self, asset_id: str) -> str:
        from okuro.media.studio_runs import text_of

        return text_of(asset_id)

    def recipe_of(self, asset_ids: list[str]) -> tuple[Optional[str], Optional[int]]:
        """The Recipe id and version the first result ran (``meta.run``)."""
        from okuro.assets import store

        row = store.get_asset(asset_ids[0]) if asset_ids else None
        meta = (row or {}).get("meta") or {}
        run = meta.get("run") if isinstance(meta, dict) else None
        if not isinstance(run, dict):
            return None, None
        ver = run.get("recipe_version")
        return run.get("recipe_id"), int(ver) if isinstance(ver, int) else None

    def palette(self) -> list[dict]:
        """The flow's palette: the live Modules plus Studio's own nodes and inputs."""
        from okuro.media.studio_runs import flow_palette

        return flow_palette()

    def combine(self, films: list[str], sounds: list[str]) -> dict:
        """COMBINE on the CPU, in this unit's scope (inside an isolation: its
        store only): ``{asset, …}`` — media/studio_combine.make."""
        from okuro.media import studio_combine

        return studio_combine.make(films, sounds)

    def clips_of(self, asset: str) -> list[str]:
        """The clips a Combine result was made from, in order (its Made meta
        ``combine.films``); [] for any other film (owner D3, 2026-11-24)."""
        import json as _json

        from okuro.assets import store
        from okuro.media import studio_combine

        meta = (store.get_asset(asset) or {}).get("meta") or {}
        if isinstance(meta, str):
            try:
                meta = _json.loads(meta)
            except ValueError:
                return []
        films = ((meta or {}).get(studio_combine.META_KEY) or {}).get("films") or []
        return [str(f) for f in films if f]

    def seconds_of(self, asset: str) -> Optional[float]:
        """A film's length in seconds, or None when it cannot be read."""
        from okuro.media import studio_combine

        return studio_combine.seconds_of(asset)

    def lengths(self, ability: str, engine: Optional[str]) -> dict:
        """What the Module makes of each length knob — ``{knob: [lo, hi]}``:
        the pinned model's declared range, else the Module's own (Make's own
        rule, make.engine_lengths); {} when it has none."""
        from okuro.ai_models import recipes as R
        from okuro.media import make

        return make.engine_lengths(ability, engine, R.get_module(ability))

    def is_open(self, iso) -> bool:
        from okuro.extensions.isolation import open_now

        return open_now(iso.name)


def progress(job_id: str) -> Optional[dict]:
    """READ-ONLY: how far the run of this job got — its steps settled, from
    okuro.db's takes (an isolated run's are in its own store: None) — or
    None. Never raises."""
    if not job_id or job_id == "local":
        return None
    try:
        from okuro.db import get_db

        d = get_db()
        run = d.fetchone("SELECT id FROM studio_flow_runs WHERE job_id = ?", (job_id,))
        if not run:
            return None
        rows = [dict(r) for r in d.fetchall("SELECT state FROM studio_takes WHERE run_id = ?",
                                            (dict(run)["id"],))]
    except Exception:  # noqa: BLE001 — no progress known
        return None
    if not rows:
        return None
    return {"done": sum(1 for r in rows if r["state"] == "done"),
            "failed": sum(1 for r in rows if r["state"] in ("failed", "skipped", "cancelled")),
            "total": len(rows), "unit": "steps"}


def _relaunched(job_id: str) -> bool:
    """Is this unit a RELAUNCH of its job (attempt 2+: a lost unit taken up
    again) rather than its first start? Asked inside an isolation only, where
    an unreadable answer counts as one (fail closed: the person resumes)."""
    if not job_id or job_id == "local":
        return False
    try:
        from okuro.jobs.store import JobStore

        row = JobStore().get(job_id)
    except Exception:  # noqa: BLE001 — cannot tell: closed
        return True
    return row is None or int(row.get("attempts") or 0) > 1


def _result(run_id: str, takes: list[dict], log: list[str], summary: str,
            state: Optional[str] = None) -> dict:
    done = [t for t in takes if t["state"] == "done"]
    bad = [t for t in takes if t["state"] in ("failed", "cancelled")]
    return {"run": run_id, "state": state,
            "results": [{"node": t["node_id"], "take": t["id"], "asset_ids": t["asset_ids"]}
                        for t in done],
            "failed": [{"node": t["node_id"], "take": t["id"], "error": t.get("error"),
                        "error_class": t.get("error_class")} for t in bad],
            "log": log[-50:], "summary": summary}


def run(args: dict, *, job_id: str = "", port: Optional[FlowPort] = None,
        clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
        max_loops: Optional[int] = None, db=None) -> tuple[int, dict]:
    """Inside the unit. ``(exit code, result)``."""
    from okuro.extensions.isolation import current
    from okuro.jobs.kinds import EXIT_REFUSED
    from okuro.media import studio_runs as RUNS

    run_id = str(args["run"])
    if RUNS.get_run(run_id, db=db) is None:
        why = "there is no such run"
        return EXIT_REFUSED, {"run": run_id, "error": why, "summary": f"studio_flow refused: {why}",
                              "results": [], "failed": [], "error_class": "permanent",
                              "error_cause": "invalid_args", "error_reason": why}
    iso = current()
    if iso is not None and _relaunched(job_id):
        # an isolated run is never taken up again on its own (make_set's rule)
        RUNS.park(run_id, RUNS.HOLD_ENDED, NOT_AGAIN, db=db)
        if RUNS.release(run_id, job_id, db=db):
            return 0, _result(run_id, RUNS.takes_of(run_id, db=db), [],
                              f"not run again on its own inside {iso.name} — parked until "
                              "you resume it", RUNS.PARKED)
        # the person resumed it meanwhile (their click in the open scope): go on
    for _ in range(3):
        if RUNS.begin(run_id, db=db):
            break
        # held or ended: hand it back (release) — unless a Resume lifted the
        # hold meanwhile, then take it up after all
        if RUNS.release(run_id, job_id, db=db):
            return 0, _result(run_id, RUNS.takes_of(run_id, db=db), [],
                              "the run is parked, cancelled or ended — nothing made",
                              (RUNS.get_run(run_id, db=db) or {}).get("state"))
    else:
        return 0, _result(run_id, RUNS.takes_of(run_id, db=db), [],
                          "the run could not be taken up — nothing made",
                          (RUNS.get_run(run_id, db=db) or {}).get("state"))
    port = port or FlowPort()
    poll = float(args.get("poll_s", POLL_S))
    log: list[str] = []
    requeues: dict = {}
    # a step whose Make job failed or was lost while no job watched it is made again
    RUNS.reset_gone(run_id, standing=port.standing, db=db)
    loops = 0
    while True:
        loops += 1
        if max_loops is not None and loops > max_loops:
            raise RuntimeError("studio_flow: loop limit reached (test guard)")
        run_row = RUNS.get_run(run_id, db=db)
        if run_row is None:
            return EXIT_REFUSED, _result(run_id, [], log, "the run is gone")
        if run_row["state"] == RUNS.CANCELLED:
            _cancel_all(run_id, port, clock=clock, sleep=sleep, poll=poll, log=log, db=db)
            return 0, _result(run_id, RUNS.takes_of(run_id, db=db), log,
                              "cancelled — its Make jobs were cancelled too", RUNS.CANCELLED)
        for t in RUNS.takes_of(run_id, db=db):
            if t["state"] == RUNS.T_SUBMITTED:
                _settle(t, port, requeues, log, db=db)
        takes = RUNS.takes_of(run_id, db=db)
        inflight = [t for t in takes if t["state"] == RUNS.T_SUBMITTED]
        if run_row.get("hold"):
            # parked (Pause, a closed isolation): nothing new starts; a step
            # still waiting in Make's line comes back, the one being made finishes
            for t in inflight:
                if port.withdraw(t["make_job_id"]):
                    RUNS.take_requeued(t["id"], "Paused before it started", db=db)
                    log.append(f"paused: {t['node_id']} back to waiting")
            if not any(t["state"] == RUNS.T_SUBMITTED for t in RUNS.takes_of(run_id, db=db)):
                # THE HANDSHAKE (review S4): hand the run back before ending, so
                # a Resume starts a new job; a Resume that came first goes on here
                if not RUNS.release(run_id, job_id, db=db):
                    log.append("resumed while it was handed back: going on")
                    continue
                return 0, _result(run_id, RUNS.takes_of(run_id, db=db), log,
                                  f"parked — {_said(run_row['hold'], 'parked')}", RUNS.PARKED)
            sleep(poll)
            continue
        if inflight:
            sleep(poll)
            continue
        # Character I: a made picture or clip of a kept person is checked before
        # anything goes on — it may park the run for the person
        got = _identity_gate(run_row, takes, port, iso, log, db=db)
        if got == WAIT:
            sleep(poll)                      # a same-person check is under way
            continue
        if got == RUNS.PARKED:
            if not RUNS.release(run_id, job_id, db=db):
                continue                     # resumed meanwhile: go on
            hold = (RUNS.get_run(run_id, db=db) or {}).get("hold")
            return 0, _result(run_id, RUNS.takes_of(run_id, db=db), log,
                              f"parked — {_said(hold, RUNS.LOCKED_SAYS)}", RUNS.PARKED)
        # the node's own takes in plan order; a role plan's intermediate steps
        # are driven from their Maker's take (_role_step). A take made again
        # (Character I: Make again) comes where its node's first take came —
        # before anything that waits on it
        nxt = _next_take(takes)
        if nxt is None:
            state = RUNS.finish(run_id, db=db)
            if state is None:
                now = RUNS.get_run(run_id, db=db) or {}
                if now.get("hold") or now.get("state") == RUNS.CANCELLED:
                    continue                 # paused or cancelled meanwhile: answered above
                state = now.get("state")
            takes = RUNS.takes_of(run_id, db=db)
            made = any(t["state"] == "done" for t in takes)
            summary = (f"{sum(1 for t in takes if t['state'] == 'done')} of {len(takes)} "
                       f"step(s) made — run {state or 'unchanged'}")
            rc = EXIT_REFUSED if state == RUNS.FAILED and not made else 0
            return rc, _result(run_id, takes, log, summary, state)
        got = _step(nxt, run_row, takes, port, iso, log, db=db)
        if got == WAIT:
            sleep(poll)                      # a role plan's reading is under way
            continue
        if got == RUNS.PARKED:
            if not RUNS.release(run_id, job_id, db=db):
                continue                     # resumed meanwhile: go on
            hold = (RUNS.get_run(run_id, db=db) or {}).get("hold")
            return 0, _result(run_id, RUNS.takes_of(run_id, db=db), log,
                              f"parked — {_said(hold, RUNS.LOCKED_SAYS)}", RUNS.PARKED)


#: a run parked on lost facts, in the JOB's summary: never the facts themselves —
#: the job's row lives in okuro.db, also for a run made inside an isolation
FACTS_PARKED = "the words lost what you keep — the step says which"
#: a run parked on a same-person check, in the job's summary: never the person or why
IDENTITY_PARKED = "a result may not show the same person — the step says why"


def _said(hold, default: str) -> str:
    """A hold's words for the job's summary (the run's own row keeps them all)."""
    hold = hold if isinstance(hold, dict) else {}
    if hold.get("of") == "facts":
        return FACTS_PARKED
    if hold.get("of") == "identity":
        return IDENTITY_PARKED
    return hold.get("says") or default


def _next_take(takes: list[dict]) -> Optional[dict]:
    """The next node take to make: a waiting step-0 take, in the order its
    node's FIRST take of the run has (the plan's order) — so a take made again
    (a later row of an earlier node) goes before what that node feeds."""
    first: dict = {}
    for i, t in enumerate(takes):
        first.setdefault(t["node_id"], i)
    waiting = [t for t in takes if t["state"] == "waiting" and not t["step"]]
    return min(waiting, key=lambda t: first[t["node_id"]]) if waiting else None


def _identity_gate(run_row: dict, takes: list[dict], port, iso, log: list[str], *,
                   db=None) -> Optional[str]:
    """Character I: the same-person gate (media/studio_identity.gate) with this
    job's port and its isolation's lock check (a check never starts in a
    locked scope)."""
    from okuro.media import studio_identity as ID

    if not any(ID.take_rec(t) for t in takes):
        return None
    return ID.gate(run_row, takes, ask=port.same_person,
                   locked=lambda: _locked_now(run_row, port, iso, log, "a same-person check",
                                              db=db),
                   db=db, log_=log)


def _arm_identity(t: dict, node: dict, body: dict, pictures: dict, *, db=None, **roles) -> None:
    """Character I: a step that takes a kept PERSON gets its result checked once
    it is made (the take's ``plan.identity``)."""
    from okuro.media import studio_identity as ID

    ID.arm(t["id"], ID.who_of(node, body, pictures=pictures, **roles), db=db)


def _settle(t: dict, port, requeues: dict, log: list[str], *, db=None) -> None:
    """One step in Make: made, failed, or back to waiting (a GPU wait)."""
    from okuro.media import studio_runs as RUNS

    j = port.get(t["make_job_id"])
    st = j.get("state")
    if st == "done":
        assets = list(j.get("asset_ids") or [])
        if not assets:
            RUNS.take_failed(t["id"], "it made nothing", db=db)
            return
        try:
            recipe_id, version = port.recipe_of(assets)
        except Exception as exc:  # noqa: BLE001 — the stale check then skips the Recipe
            log.append(f"{t['node_id']}: Recipe of its result not read: {exc}"[:300])
            recipe_id, version = None, None
        RUNS.take_done(t["id"], asset_ids=assets, engine=j.get("engine"), recipe_id=recipe_id,
                       recipe_version=version, db=db)
        log.append(f"{t['node_id']}: made {len(assets)}")
    elif st in ("failed", "cancelled", "missing"):
        err = j.get("error") or st
        n = requeues.get(t["id"], 0)
        if st == "failed" and j.get("error_class") != "permanent" and is_gpu_wait(j.get("reason")) \
                and n < REQUEUE_MAX:
            requeues[t["id"]] = n + 1
            RUNS.take_requeued(t["id"], f"waiting for GPU room: {err}"[:300], db=db)
            log.append(f"requeue {t['make_job_id']} (GPU wait): {err}"[:300])
        elif st == "cancelled":
            RUNS.take_cancelled(t["id"], "Cancelled in Make", db=db)
        else:
            RUNS.take_failed(t["id"], err, j.get("error_class"), db=db)
            log.append(f"{t['node_id']}: failed: {err}"[:300])


def _step(t: dict, run_row: dict, takes: list[dict], port, iso, log: list[str], *,
          db=None) -> Optional[str]:
    """Start the next planned step — or skip it, fail it, or park the run
    (returns PARKED), or answer WAIT (a role plan's reading is under way)."""
    from okuro.media import studio_flows
    from okuro.media import studio_plan as SP
    from okuro.media import studio_runs as RUNS

    flow = studio_flows.get(run_row["flow_id"], db=db)
    if flow is None:
        RUNS.take_failed(t["id"], "the flow was deleted", "permanent", db=db)
        return None
    # the flow as it is NOW, read by the one request builder (a v2 doc translated
    # into the engine's own doc; any other doc is the engine's already)
    contract = RUNS.contract(flow["doc"])
    doc = contract.engine
    node_id = t["node_id"]
    node = next((n for n in doc.get("nodes") or [] if n.get("id") == node_id), None)
    if node is None:
        RUNS.take_skipped(t["id"], "the node is no longer in the flow", RUNS.SKIP_GONE, db=db)
        return None
    chosen = RUNS.chosen_takes(run_row["flow_id"], db=db)
    if (chosen.get(node_id) or {}).get("locked"):
        RUNS.take_skipped(t["id"], RUNS.LOCKED_NODE_SAYS, RUNS.SKIP_LOCKED, db=db)
        return None
    failed = RUNS.failed_nodes(takes)
    # what orders the run (studio_plan.order_edges): port wires, and a role edge
    # from a Maker (a film's last frame, G7); a handle wire with no use_as feeds no run
    if any(e.get("from") in failed for e in SP.order_edges(doc) if e.get("to") == node_id):
        RUNS.take_skipped(t["id"], RUNS.SKIPPED_SAYS, RUNS.SKIP_UPSTREAM, db=db)
        return None
    from okuro.media import studio_request as SR

    if SR.path_of(doc, node_id) == "role":
        return _role_step(t, run_row, doc, node, chosen, port, iso, log, db=db,
                          contract=contract)
    if _locked_now(run_row, port, iso, log, node_id, db=db):
        return RUNS.PARKED
    pal = port.palette()
    try:
        # THE request (studio_request.build): a property he typed is read now if it
        # must be (his own words), through this unit's reader
        req = SR.build(contract.doc, node_id, results=RUNS.results_of(chosen, doc, pal), pal=pal,
                       contract=contract, read_text=port.text_of,
                       reading=lambda **kw: port.reading_of(**kw),
                       frame=lambda clip: port.last_frame(clip),
                       compile_fn=lambda request: port.compile(request))
    except Exception as exc:  # noqa: BLE001 — a text result that cannot be read
        RUNS.take_failed(t["id"], f"its input could not be read: {exc}", db=db)
        return None
    verdict = _request_verdict(t, req, run_row, log, db=db)
    if verdict is not None:
        return None if verdict == GATE_FAILED else verdict
    body = req["body"]
    # a NEW take carries its fresh seed from the plan; a step made again (a GPU
    # wait, a resume) keeps the seed it had; else the node's seed (seed_for)
    seed = t["seed"] if t.get("seed") is not None \
        else RUNS.seed_for(run_row["flow_id"], node, chosen.get(node_id))
    # the request as the FLOW holds it is the take's hash — the stale check's
    # (stale_of, the same build): a score's film is read into words below, never
    # hashed as words
    ihash = req["hash"]
    if node.get("module") == SP.COMBINE:
        return _combine_step(t, node, body, seed, ihash, log, port=port, db=db)
    verdict, body = _score(t, node, body, pal, port, log, db=db)
    if verdict is not None:
        return None if verdict == GATE_FAILED else verdict
    # Film plan A3: a step that takes a kept thing has its final words checked first
    from okuro.media import studio_facts as FACTS

    pictures = FACTS.by_picture()
    keeps = FACTS.keeps_of(node, body, pictures=pictures)
    verdict, ticket = _facts_gate(t, t, 0, body, keeps, run_row, port, log, db=db)
    if verdict is not None:
        return None if verdict == GATE_FAILED else verdict
    _arm_identity(t, node, body, pictures, db=db)
    return _submit(t, body, seed, ihash, port, log, preview=ticket or node.get("preview"),
                   priority=_priority_of(run_row), db=db)


def _request_verdict(t: dict, req: dict, run_row: dict, log: list[str], *,
                     db=None) -> Optional[str]:
    """What a node's request (studio_request.build) that cannot be sent now does
    to its step: WAIT (a reading or a frame is under way), PARKED (refused as
    the person must fix it: a role the run cannot use, a plan the compiler
    refused), GATE_FAILED (the take failed: refused for good — okuro found none
    of a property, a connection its model does not take — or a required input
    holds nothing), None (send it)."""
    from okuro.media import studio_runs as RUNS

    if req["refused"]:
        if req["park"]:
            return _park_you(run_row, req["refused"][0], log, db=db)
        RUNS.take_failed(t["id"], req["refused"][0], "permanent", db=db)
        return GATE_FAILED
    if req["waiting"]:
        return WAIT
    gap = req["needs"] + req["after"]
    if gap:
        RUNS.take_failed(t["id"], gap[0], "permanent", db=db)
        return GATE_FAILED
    return None


# --- Combine: made here, on the CPU (design v2 §6) ------------------------------------------

#: a Combine that could not be made, in plain words
NOT_COMBINED = "could not combine: {why}"


def _combine_step(t: dict, node: dict, body: dict, seed: int, ihash: str, log: list[str], *,
                  port, db=None) -> None:
    """COMBINE: the films in its numbered ports, in number order, joined; the
    sounds laid over them from 0:00, mixed with the films' own sound (owner
    decision d9c36794 "A") — made by THIS job on the CPU (port.combine), never
    in Make. Its take is a take like any Maker's: it is chosen when done, its
    hash is the node's request (studio_plan.submit_body: the Made items in its
    ports), so versions, the stale check and Run all read it as they read
    any. A job that ends while it is made leaves it submitted with a
    ``cpu:`` job id Make does not know — the next job makes it again
    (studio_runs.reset_gone)."""
    from okuro.media import studio_combine
    from okuro.media import studio_plan as SP
    from okuro.media import studio_runs as RUNS

    settings = body.get("settings") or {}
    # Combine's ports are named by medium (studio_plan.COMBINE_PORTS): films, then sounds
    (film_media, _n), (sound_media, _m) = SP.COMBINE_PORTS
    films, sounds = SP.numbered(settings, film_media), SP.numbered(settings, sound_media)
    job = f"{RUNS.CPU_JOB}{t['id']}"
    if not RUNS.take_submitted(t["id"], job, seed=seed, input_hash=ihash, db=db):
        log.append(f"{node['id']}: cancelled before it was combined")
        return None
    try:
        got = port.combine(films, sounds)
    except Exception as exc:  # noqa: BLE001 — an item it cannot use, a failed ffmpeg step
        permanent = isinstance(exc, studio_combine.CombineError)
        RUNS.take_failed(t["id"], NOT_COMBINED.format(why=exc)[:2000],
                         "permanent" if permanent else None, db=db)
        log.append(f"{node['id']}: not combined: {exc}"[:300])
        return None
    if not RUNS.take_done(t["id"], asset_ids=[got["asset"]], engine="ffmpeg", db=db):
        log.append(f"{node['id']}: combined, but the run was cancelled meanwhile")
        return None
    log.append(f"{node['id']}: combined {len(films)} film(s) and {len(sounds)} sound(s) "
               "on the CPU")
    return None


# --- Music's Film: a score for a film (owner 2026-11-24) ------------------------------------

#: what a score's film adds to its words: its length and what okuro read in it
SCORE_WORDS = "Music for a film of {seconds} seconds. The film shows: {shows}"
#: the length knob a film's length sets (a Module's range format of this name)
LENGTH_KNOB = "seconds"
NO_FILM_READ = "okuro could not read the film this music is for"
NO_FILM_LENGTH = "okuro could not read the length of the film this music is for"
HELD_LONG = "the film is {film} s and {name} makes at most {hi} s, so the music is {hi} s"
HELD_SHORT = "the film is {film} s and {name} makes at least {lo} s, so the music is {lo} s"


def _shows(ans: dict) -> str:
    """A reading in one line: its description, then what each handle saw."""
    parts = [f"{h.get('name')}: {h.get('peek')}" for h in ans.get("handles") or []
             if h.get("name") and h.get("peek")]
    line = str(ans.get("description") or "").strip().rstrip(".")
    return f"{line} ({'; '.join(parts)})" if parts and line else line or "; ".join(parts)


def _plain_s(value: float) -> str:
    return f"{value:.1f}".rstrip("0").rstrip(".")


def _score(t: dict, node: dict, body: dict, pal: list[dict], port, log: list[str], *,
           db=None) -> tuple[Optional[str], dict]:
    """A SCORE FOR A FILM: every port of the node the run READS (``reads``,
    studio_plan.STUDIO_INPUTS — a music Module's Film) that holds an item is read by
    the S2-a reader into the step's words (after its own words), and the
    film's length sets the length knob (:data:`LENGTH_KNOB`), held to what
    the Module makes (port.lengths — Make never clamps) and said so on the
    take (``plan.score``). The item itself leaves the request: Make is given
    words and a length. ``(verdict, body)``: None = go on with the body;
    WAIT = the film is being read (the job polls); GATE_FAILED = the take
    failed (the film or its length cannot be read)."""
    import math

    from okuro.media import studio_plan as SP
    from okuro.media import studio_reader
    from okuro.media import studio_runs as RUNS

    settings = dict(body.get("settings") or {})
    reads = [p for p in SP.reads_ports(pal, node) if settings.get(p)]
    if not reads:
        return None, body
    lines, rec = [], None
    for p in reads:
        asset = settings.pop(p)
        # a merge is read clip by clip, in order (owner D3, 2026-11-24): the
        # music follows the whole story; any other film is read as it is
        clips = getattr(port, "clips_of", lambda _a: [])(asset)
        scenes, ans = [], None
        for clip in (clips or [asset]):
            try:
                got = port.read(asset=clip)
            except (studio_reader.EngineDown, studio_reader.EngineBusy):
                return WAIT, body              # the reader comes back: asked again
            except Exception as exc:  # noqa: BLE001 — ReaderError / NotFound
                if clips:
                    log.append(f"{node['id']}: a clip of the merge was not read: {exc}"[:300])
                    continue
                RUNS.take_failed(t["id"], f"{NO_FILM_READ} ({exc})"[:2000], "permanent", db=db)
                return GATE_FAILED, body
            state = (got or {}).get("state")
            if state in ("failed", "refused"):
                if clips:
                    log.append(f"{node['id']}: a clip of the merge could not be read")
                    continue
                RUNS.take_failed(t["id"], NO_FILM_READ, db=db)
                return GATE_FAILED, body
            if state != "done":
                return WAIT, body
            ans = ans or got
            scenes.append(_shows(got))
        if ans is None:                        # no clip of the merge could be read
            RUNS.take_failed(t["id"], NO_FILM_READ, db=db)
            return GATE_FAILED, body
        shows = "; ".join(f"scene {i}: {w}" for i, w in enumerate(scenes, 1)) if clips else scenes[0]
        film_s = port.seconds_of(asset)
        if not film_s:
            RUNS.take_failed(t["id"], NO_FILM_LENGTH, "permanent", db=db)
            return GATE_FAILED, body
        if rec is None:                        # the first film sets the length
            seconds, says = film_s, None
            try:
                have = (port.lengths(body["ability"], body.get("engine")) or {}).get(LENGTH_KNOB)
            except Exception as exc:  # noqa: BLE001 — no range known: Make's own check decides
                log.append(f"{node['id']}: length range not read: {exc}"[:300])
                have = None
            if have:
                lo, hi = have
                seconds = min(max(math.ceil(film_s), lo), hi)
                entry = next((e for e in pal if e.get("module") == node.get("module")), None)
                name = SP.node_name(entry, pal) if entry else str(node.get("module"))
                if math.ceil(film_s) > hi:
                    says = HELD_LONG.format(film=_plain_s(film_s), name=name, hi=_plain_s(hi))
                elif math.ceil(film_s) < lo:
                    says = HELD_SHORT.format(film=_plain_s(film_s), name=name, lo=_plain_s(lo))
                settings[LENGTH_KNOB] = int(seconds) if float(seconds).is_integer() else seconds
            rec = {"port": p, "clip": asset, "clip_s": film_s,
                   "seconds": settings.get(LENGTH_KNOB), "says": says,
                   "reading": (ans or {}).get("id")}
        lines.append(SCORE_WORDS.format(seconds=_plain_s(float(seconds)), shows=shows))
    RUNS.record_score(t["id"], rec, db=db)
    if rec.get("says"):
        log.append(f"{node['id']}: {rec['says']}")
    words = "\n".join([w for w in (body.get("words") or "",) if w] + lines)
    out = {**body, "words": words}
    if settings:
        out["settings"] = settings
    else:
        out.pop("settings", None)
    return None, out


# --- Film plan A3: the fact check before a Make step ---------------------------------------

#: _facts_gate's verdict when the step's take failed (its words could not be written)
GATE_FAILED = "failed"


def _facts_gate(tk: dict, t0: dict, n: int, body: dict, keeps: list[dict], run_row: dict,
                port, log: list[str], *, db=None) -> tuple[Optional[str], Optional[str]]:
    """THE FACT CHECK before one Make step (Film plan A3): with no kept thing
    taken, nothing happens. Else the step's FINAL words come from the existing
    translate preview (port.preview: Make's own prompt step, earlier — in this
    scope, under its word check) and are checked against every kept fact
    (media/studio_facts.check). All hold: go on, sending exactly those words
    (the preview's ticket). A fact lost or changed: the run PARKS for the
    person (hold you, plain words) unless they said MAKE ANYWAY for this very
    request (on this take or an earlier take of the node). Every check is kept
    on the node's take (``plan.facts``). ``(verdict, ticket)``: verdict None =
    go on; PARKED; or GATE_FAILED (the take failed: the words could not be
    written — the Make would have failed the same way)."""
    from okuro.media import make
    from okuro.media import studio_facts as FACTS
    from okuro.media import studio_runs as RUNS

    if not keeps:
        return None, None
    what = tk["node_id"] + (f" step {tk['step']}" if tk.get("step") else "")
    try:
        pv = port.preview(body)
    except Exception as exc:  # noqa: BLE001 — NotReady / refused words / a failed translator
        RUNS.take_failed(tk["id"], f"not submitted: {exc}", make.failure_class(exc), db=db)
        log.append(f"{what}: its words could not be written ({type(exc).__name__})")
        return GATE_FAILED, None
    sent = str(pv.get("sent") if pv.get("sent") is not None else body.get("words") or "")
    found = FACTS.check(body.get("words") or "", sent, keeps)
    was = ((t0.get("plan") or {}).get("facts") or {}) if isinstance(t0.get("plan"), dict) else {}
    rec = {**found, "step": n, "for": FACTS.request_key(n, body, keeps), "sent": sent,
           "keeps": [{"cast": k["cast"], "name": k.get("name"), "how": k["how"]} for k in keeps],
           "at": FACTS._now(), **({"anyway": was["anyway"]} if was.get("anyway") else {})}
    ticket = pv.get("preview")
    if found["state"] == FACTS.OK:
        FACTS.record(t0["id"], rec, db=db)
        log.append(f"{what}: {found['checked']} kept fact(s) hold in its words")
        return None, ticket
    said = FACTS.anyway_covers(
        FACTS.prior_anyway(RUNS.takes_of_node(run_row["flow_id"], t0["node_id"], db=db)),
        rec["for"], found)
    if said is not None:
        if not any(a is said or a == said for a in rec.get("anyway") or []):
            rec["anyway"] = [*(rec.get("anyway") or []), said][-FACTS.MAX_ANYWAY:]
        FACTS.record(t0["id"], {**rec, "state": FACTS.ANYWAY}, db=db)
        log.append(f"{what}: made anyway, as you said ({len(found['lost'])} lost, "
                   f"{len(found['changed'])} changed)")
        return None, ticket
    says = FACTS.says_of(found)
    FACTS.record(t0["id"], {**rec, "state": FACTS.LOST, "says": says}, db=db)
    RUNS.park(run_row["id"], RUNS.HOLD_YOU, says, of="facts", db=db)
    # counts only: the job's own log lives outside an isolation's store
    log.append(f"{what}: parked for you — {len(found['lost'])} kept fact(s) lost, "
               f"{len(found['changed'])} changed in its words")
    return RUNS.PARKED, None


def _locked_now(run_row: dict, port, iso, log: list[str], what: str, *, db=None) -> bool:
    """D11: inside an isolation, asked before each NEW step — a closed one
    parks the run (hold locked), never runs on in a locked scope."""
    from okuro.media import studio_runs as RUNS

    if iso is None or port.is_open(iso):
        return False
    RUNS.park(run_row["id"], RUNS.HOLD_LOCKED, RUNS.LOCKED_SAYS, db=db)
    log.append(f"{iso.name} is locked: parked before {what}")
    return True


def _priority_of(run_row: Optional[dict]) -> Optional[str]:
    """A "Run tonight" run's Make steps are QUIET work (owner 2026-11-24, route
    B): they wait for the graphics card without alerting, never skipped."""
    return "quiet" if (run_row or {}).get("started_by") == "tonight" else None


def _submit(t: dict, body: dict, seed: int, ihash: str, port, log: list[str], *,
            preview: Optional[str] = None, priority: Optional[str] = None, db=None) -> None:
    """Hand one take's request to Make; a refusal fails that take."""
    from okuro.media import make
    from okuro.media import studio_runs as RUNS

    what = t["node_id"] + (f" step {t['step']}" if t.get("step") else "")
    try:
        kw = {**({"preview": preview} if preview else {}), **({"priority": priority} if priority else {})}
        job = port.submit(body, seed, **kw)
    except Exception as exc:  # noqa: BLE001 — NotReady / a refused request: this step fails
        RUNS.take_failed(t["id"], f"not submitted: {exc}", make.failure_class(exc), db=db)
        log.append(f"{what}: not submitted: {exc}"[:300])
        return None
    if not RUNS.take_submitted(t["id"], job, seed=seed, input_hash=ihash, db=db):
        port.cancel(job)                  # cancelled meanwhile: nothing is made for it
        log.append(f"{what}: cancelled while it was submitted — Make job {job} cancelled")
        return None
    log.append(f"{what}: Make job {job} (seed {seed})")
    return None


# --- a Maker with role edges: its compiled plan, step by step (S3e) ---------------------------

#: why a role Maker's run parks or fails, in plain words
NOT_PLANNED = "okuro could not plan what this step uses"
NO_READING = "okuro could not read the picture for step {n}"
STEP_FAILED = "step {n} ({module}) could not be made"
NO_INPUT = "step {n} has nothing for its {port}"


def _role_step(t0: dict, run_row: dict, doc: dict, node: dict, chosen: dict, port, iso,
               log: list[str], *, db=None, contract=None) -> Optional[str]:
    """A Maker with ROLE edges: compile its plan once (the compile is pure;
    ``ok: false`` parks the run for the person — never half a plan), keep it
    on the node's take, then make it step by step: a read step reuses the
    picture's stored reading or reads it now (S2-a, never Make); a Make step
    goes to Make with its file inputs (a role's picture, an earlier step's
    result) and its own engine pinned, its result a take of its step; the
    Maker's own step sends the compiled words with every read slot filled,
    and the node's ``preview`` ticket. A closed isolation parks before each
    new step. Answers PARKED, WAIT (a reading under way) or None."""
    from okuro.media import studio_plan as SP
    from okuro.media import studio_roles as RO
    from okuro.media import studio_runs as RUNS

    pal = port.palette()
    # before ANY work — a source's reading, the compile, a step — and on every
    # poll of a reading under way (S3e review I2: a never-read source was read
    # in a locked scope)
    if _locked_now(run_row, port, iso, log, node["id"], db=db):
        return RUNS.PARKED
    began = False                            # a step started in THIS call: ask again
    rec = t0.get("plan")
    from okuro.media import studio_facts as FACTS

    earlier, kept = None, {}
    if rec and rec.get("plan") and (rec.get("facts") or {}).get("state") == FACTS.LOST:
        # parked on lost facts (Film plan A3): the person may have edited the
        # words since — the plan is compiled again from the flow as it is now;
        # its earlier steps must stay what they were (their takes are reused)
        earlier = _earlier(rec["plan"])
        kept = {k: rec[k] for k in ("facts", "reads") if k in rec}
        rec = None
    if not rec or not rec.get("plan"):
        from okuro.media import studio_request as SR

        c = contract if contract is not None else RUNS.contract(doc)
        try:
            # THE request (studio_request.build): its compile request and plan — a source
            # is read now through this unit's reader, a film's last frame cut now
            req = SR.build(c.doc, node["id"], results=RUNS.results_of(chosen, c.engine, pal),
                           pal=pal, contract=c, read_text=port.text_of,
                           reading=port.reading_of, frame=lambda clip: port.last_frame(clip),
                           compile_fn=lambda request: port.compile(request))
        except Exception as exc:  # noqa: BLE001 — the compile says why in plain words
            log.append(f"{node['id']}: compile refused: {exc}"[:300])
            return _park_you(run_row, _plain(exc), log, db=db)
        if req["refused"] and req["park"]:
            log.append(f"{node['id']}: not planned: {req['refused'][0]}"[:300])
        verdict = _request_verdict(t0, req, run_row, log, db=db)
        if verdict is not None:
            return None if verdict == GATE_FAILED else verdict
        request, files = req["request"], req["files"]
        if earlier is not None and _earlier(req["plan"]) != earlier:
            RUNS.take_failed(t0["id"], ROLES_CHANGED, "permanent", db=db)
            return None
        rec = {"reads": {}, **kept, "request": request, "files": files, "plan": req["plan"],
               "badges": req["badges"] or {}}
        RUNS.set_plan(t0["id"], rec, db=db)
        log.append(f"{node['id']}: role plan of {len(req['plan'])} step(s)")
    steps = rec["plan"]
    quality = node.get("quality") or "quick"
    readings: dict = {}
    for s in steps[:-1]:
        n = int(s["step"])
        if s.get("module") == "read":
            got = (rec.get("reads") or {}).get(str(n)) or {}
            inp = (s.get("inputs") or [{}])[0]
            asset = _role_asset(rec, (inp.get("from") or {}).get("role"))
            if got.get("state") != "done":
                if began and _locked_now(run_row, port, iso, log, f"{node['id']} step {n}",
                                         db=db):
                    return RUNS.PARKED
                began = True
                try:
                    ans = port.read(asset=asset, focus=inp.get("focus")) if asset else None
                except Exception as exc:  # noqa: BLE001 — the reader refused or broke
                    log.append(f"{node['id']} step {n}: read failed: {exc}"[:300])
                    ans = {"state": "failed"}
                state = (ans or {}).get("state") or "failed"
                rec.setdefault("reads", {})[str(n)] = (
                    {"state": "done", "reading": ans.get("id"),
                     "description": ans.get("description") or "",
                     "handles": [{"name": h.get("name"), "peek": h.get("peek")}
                                 for h in ans.get("handles") or []]}
                    if state == "done" else {"state": state, "reading": (ans or {}).get("id")})
                RUNS.set_plan(t0["id"], rec, db=db)
                if state in ("failed", "refused"):
                    RUNS.take_failed(t0["id"], NO_READING.format(n=n), db=db)
                    return None
                if state != "done":
                    return WAIT
                got = rec["reads"][str(n)]
            # G1: a field this step reads that the reading does not hold (the
            # reader picks 1-5 of 12) is read on demand — never a line left out
            for name in RO.missing_fields(got, s.get("output")):
                if began and _locked_now(run_row, port, iso, log, f"{node['id']} step {n}",
                                         db=db):
                    return RUNS.PARKED
                began = True
                got = _read_more(t0, run_row, rec, n, got, name, asset, inp.get("focus"), port,
                                 log, db=db)
                if not isinstance(got, dict):
                    return got
            readings[n] = got
            continue
        tk = RUNS.step_take(run_row["id"], node["id"], n, db=db)
        if tk is not None and tk["state"] == RUNS.T_DONE:
            continue
        if tk is not None and tk["state"] in (RUNS.T_FAILED, RUNS.T_CANCELLED, RUNS.T_SKIPPED):
            RUNS.take_failed(t0["id"], STEP_FAILED.format(n=n, module=s.get("module")),
                             tk.get("error_class"), db=db)
            return None
        if tk is not None and tk["state"] == RUNS.T_SUBMITTED:
            return WAIT
        if began and _locked_now(run_row, port, iso, log, f"{node['id']} step {n}", db=db):
            return RUNS.PARKED
        settings = _inputs(s, rec, run_row, node)
        if isinstance(settings, str):
            RUNS.take_failed(t0["id"], settings, "permanent", db=db)
            return None
        body = {"ability": s["module"], "words": s.get("words") or "", "quality": quality,
                **({"settings": settings} if settings else {}),
                **({"engine": s["engine"]} if s.get("engine") else {})}
        tk = tk or RUNS.add_step_take(run_row["id"], run_row["flow_id"], node["id"], n, db=db)
        # Film plan A3: a kept picture this step is given — its words must not contradict it
        pictures = FACTS.by_picture()
        verdict, ticket = _facts_gate(tk, t0, n, body, FACTS.keeps_of(
            {}, body, pictures=pictures), run_row, port, log, db=db)
        if verdict == GATE_FAILED:
            RUNS.take_failed(t0["id"], STEP_FAILED.format(n=n, module=s.get("module")), db=db)
            return None
        if verdict is not None:
            return verdict
        _arm_identity(tk, {}, body, pictures, db=db)
        seed = tk["seed"] if tk.get("seed") is not None else _step_seed(run_row, node, t0, n)
        return _submit(tk, body, seed, SP.input_hash(body), port, log, preview=ticket,
                       priority=_priority_of(run_row), db=db)
    # the Maker's own step
    if began and _locked_now(run_row, port, iso, log, node["id"], db=db):
        return RUNS.PARKED
    final = steps[-1]
    settings = _inputs(final, rec, run_row, node, base=dict(rec.get("files") or {}))
    if isinstance(settings, str):
        RUNS.take_failed(t0["id"], settings, "permanent", db=db)
        return None
    body = {"ability": final["module"], "words": RO.fill_slots(final.get("words") or "", readings),
            "quality": quality, **({"settings": settings} if settings else {}),
            **({"engine": final["engine"]} if final.get("engine") else {})}
    # THE one assembly of the node's own parts (knobs, camera) — as the plain
    # path's maker_body does — then a score's film is read, as on the plain path
    body = RUNS.with_node_parts(body, node)
    ihash = RO.role_hash(rec["request"], steps, rec.get("files") or {}, RUNS.node_parts(node))
    verdict, body = _score(t0, node, body, pal, port, log, db=db)
    if verdict is not None:
        return None if verdict == GATE_FAILED else verdict
    # Film plan A3: the kept things its roles are given (a kept picture as that
    # thing's own role, or as the whole picture) — by words: their facts must
    # be in the final words; exact: the words must not contradict them
    roles = (rec.get("request") or {}).get("roles") or []
    pictures = FACTS.by_picture()
    given = [{"from": {"asset": _role_asset(rec, i)}} for i in range(len(roles))]
    keeps = FACTS.keeps_of(node, body, pictures=pictures, roles=given,
                           badges=rec.get("badges") or {})
    verdict, ticket = _facts_gate(t0, t0, int(final.get("step") or 0), body, keeps, run_row, port,
                                  log, db=db)
    if verdict is not None:
        return None if verdict == GATE_FAILED else verdict
    _arm_identity(t0, node, body, pictures, db=db, roles=given, badges=rec.get("badges") or {})
    seed = t0["seed"] if t0.get("seed") is not None \
        else RUNS.seed_for(run_row["flow_id"], node, chosen.get(node["id"]))
    return _submit(t0, body, seed, ihash, port, log, preview=ticket or node.get("preview"),
                   priority=_priority_of(run_row), db=db)


def _read_more(t0: dict, run_row: dict, rec: dict, n: int, got: dict, name: str,
               asset: Optional[str], focus: Optional[str], port, log: list[str], *,
               db=None):
    """G1: one field read step ``n`` reads that its reading ``got`` does not
    hold — the reader picks 1-5 of its 12 handles — read ON DEMAND by its own
    lens (studio_reader.property_lens: one handle, that name) and kept on the
    step's reading as a handle (``got.more`` says how each was read). Answers
    the reading with it, WAIT while it is read, or None: the read failed, or
    okuro found none in the picture — the step fails with that, in plain
    words (never a line silently left out)."""
    from okuro.media import studio_reader as SRD
    from okuro.media import studio_roles as RO
    from okuro.media import studio_runs as RUNS

    lens = SRD.property_lens(SRD.PICTURE, name)
    try:
        ans = port.read(asset=asset, focus=focus, lens=lens) if asset else None
    except Exception as exc:  # noqa: BLE001 — the reader refused or broke
        log.append(f"{run_row['id']} step {n}: reading the {name} failed: {exc}"[:300])
        ans = {"state": "failed"}
    state = (ans or {}).get("state") or "failed"
    got.setdefault("more", {})[name] = {"state": state, "reading": (ans or {}).get("id")}
    peek = next((h.get("peek") for h in (ans or {}).get("handles") or []
                 if str(h.get("name") or "").casefold() == lens["name"].casefold()), None)
    if state == "done" and peek and SRD.property_found(SRD.PICTURE, lens["name"], peek):
        got.setdefault("handles", []).append({"name": name, "peek": peek})
        RUNS.set_plan(t0["id"], rec, db=db)
        return got
    RUNS.set_plan(t0["id"], rec, db=db)
    if state == "done":
        RUNS.take_failed(t0["id"], RO.NOT_FOUND.format(name=name.lower(), thing="the picture"),
                         "permanent", db=db)
        return None
    if state in ("failed", "refused"):
        RUNS.take_failed(t0["id"], NO_READING.format(n=n), db=db)
        return None
    return WAIT


#: a role Maker parked on lost facts whose roles changed while it waited (its
#: earlier steps' takes no longer fit the plan)
ROLES_CHANGED = "what its steps are given changed while it waited — make it again"


def _earlier(plan: list) -> str:
    """A role plan's steps before the Maker's own, as one comparable text."""
    return json.dumps([{k: v for k, v in s.items() if k != "note"} for s in (plan or [])[:-1]],
                      sort_keys=True, default=str)


def _park_you(run_row: dict, says: str, log: list[str], *, db=None) -> str:
    """A plan the person has to change: the run parks for them (hold you)."""
    from okuro.media import studio_runs as RUNS

    RUNS.park(run_row["id"], RUNS.HOLD_YOU, says, db=db)
    log.append(f"parked for you: {says}"[:300])
    return RUNS.PARKED


def _plain(exc: BaseException) -> str:
    """A compile refusal in plain words (studio_request.plain_refusal: its own
    messages are sentences)."""
    from okuro.media import studio_request as SR

    return SR.plain_refusal(exc)


def _role_asset(rec: dict, i) -> Optional[str]:
    """The picture role ``i`` was given (an item, or the item a reading read)."""
    roles = (rec.get("request") or {}).get("roles") or []
    if not isinstance(i, int) or not 0 <= i < len(roles):
        return None
    src = roles[i].get("from") or {}
    if src.get("asset"):
        return src["asset"]
    if src.get("reading"):
        from okuro.extensions.isolation import scoped_db

        row = scoped_db().fetchone("SELECT asset_id FROM studio_readings WHERE id = ?",
                                   (str(src["reading"].get("id")),))
        return dict(row)["asset_id"] if row else None
    return None


def _inputs(s: dict, rec: dict, run_row: dict, node: dict, *, base: Optional[dict] = None):
    """A Make step's file inputs ``{port: Made item}`` — a role's picture, an
    earlier step's result (its take), or an item — over ``base`` (the
    Maker's own file wires); a plain sentence when one is missing."""
    from okuro.media import studio_runs as RUNS

    out = dict(base or {})
    for inp in s.get("inputs") or []:
        src = inp.get("from") or {}
        asset = None
        if "role" in src:
            asset = _role_asset(rec, src["role"])
        elif "step" in src:
            tk = RUNS.step_take(run_row["id"], node["id"], int(src["step"]))
            asset = (tk.get("asset_ids") or [None])[0] if tk and tk["state"] == RUNS.T_DONE \
                else None
        elif src.get("asset"):
            asset = src["asset"]
        if not asset:
            return NO_INPUT.format(n=s.get("step"), port=inp.get("port"))
        out[inp["port"]] = asset
    return out


def _step_seed(run_row: dict, node: dict, t0: dict, n: int) -> int:
    """The fixed seed of an intermediate step: follows a NEW take's fresh
    seed, else stable per (flow, node, step) — an unchanged re-run is served
    from Made."""
    from okuro.media import studio_runs as RUNS

    if t0.get("seed") is not None:
        return (int(t0["seed"]) + n) % (2 ** 32)
    return RUNS._derived_seed(run_row["flow_id"], f"{node['id']}#{n}")


def _cancel_all(run_id: str, port, *, clock, sleep, poll: float, log: list[str],
                db=None) -> None:
    """The run was cancelled: every Make job of its steps still waiting or
    running in THIS process is cancelled, then the job waits (bounded) until
    they stopped — a running one is interrupted by its runner, which needs this
    process alive."""
    from okuro.media import studio_runs as RUNS

    jobs = [t["make_job_id"] for t in RUNS.takes_of(run_id, db=db) if t.get("make_job_id")]
    live = [j for j in jobs if port.get(j).get("state") in ("waiting", "running")]
    for j in live:
        try:
            port.cancel(j)
            log.append(f"cancelled Make job {j}")
        except Exception as exc:  # noqa: BLE001 — settle_runs tries again
            log.append(f"Make job {j} not cancelled: {exc}"[:300])
    end = clock() + CANCEL_WAIT_S
    while live and clock() < end:
        live = [j for j in live if port.get(j).get("state") in ("waiting", "running")]
        if live:
            sleep(poll)
    for t in RUNS.takes_of(run_id, db=db):
        if t["state"] in RUNS.OPEN_TAKES:
            RUNS.take_cancelled(t["id"], "Cancelled", db=db)


__all__ = ["FlowPort", "is_gpu_wait", "progress", "run", "validate"]
