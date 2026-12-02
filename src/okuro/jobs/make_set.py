# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The `make_set` job kind (Prompt Sets P3): the rows of ONE Prompt Set
#          run — a range first..upto of its prompt_set_rows, the range the
#          owner said yes to — made through Make's line by the one slice loop
#          of every Make batch (jobs/make_batch.run_slices: <= 6 at a time,
#          owner jobs first, GPU-wait requeue, no slice 03:30–06:30 -> exit 78,
#          re-queued until 06:30). Its row store is the rows table
#          (media/prompt_sets/run.RunRows), so a unit that comes back resumes
#          from it. Every row runs the run's pinned Recipe version with its
#          ONE image seed, mode "set" (make.submit_set_row). One slice ahead of
#          the GPU the next rows' words go through the pinned version's
#          translator, so each run's own prompt step reuses them (memo hit;
#          the words spelled as Make's submit spells them, make.canonical_words),
#          and each row keeps the words its model will get (model_words,
#          migration 234) — what Make's running-jobs bars show while it waits.
#          The first preparation writes EVERY row's prompt (owner decision A)
#          and keeps each one the moment it passed (owner 2026-11-04: they
#          stream to the page) — media/prompts_ahead: one row at a time while
#          the GPU broker records no eviction, in chunks while it does; a row
#          whose words or prompt the isolation's check refused fails at once.
#          Model chips (rows x models): each row runs ITS model's frozen
#          Recipe and is translated with that model's view (one view per
#          model, cached by Recipe version); the range runs BY MODEL
#          (RunRows' order: all rows of one model, then the next).
#          No agent; NO GPU lease of its own — its runs reach the runtime
#          through the runtime's door, which holds the one lease (d3f5c278).
#          The owner's controls (owner 2026-11-04): a run he PAUSED takes no
#          new row (what waits in line goes back, the running row finishes,
#          the unit ends — Resume starts a new job); a row he SKIPPED leaves
#          the run, a failed row he RETRIED is made again (read from the table
#          every round). Inside an isolation a RELAUNCH (a lost unit, the
#          06:30 start after the quiet window) makes nothing and the quiet
#          window STOPS the run: an isolated run is only taken up again by the
#          owner's Resume.
# index: validate | class MakeSetPort (make_batch.MakeLine + submit / prepare) |
#        progress | run
# AGENT_HEADER_END -->
"""Prompt Set run job.

args::

    {"run": "<prompt_set_runs id>", "first": 0, "upto": 3,
     "slice": 6?, "requeue_max": 6?, "poll_s": 10?,
     "research": {"search": [phrases ticked], "deepen": bool}?}

Exit: 0 when at least one row has a result (failed rows are listed), 3 when
none could, 78 = quiet window (re-queued until 06:30).
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Callable, Optional

from okuro.jobs.make_batch import (DONE, FAILED, HELD, PENDING, POLL_S, QUIET, REQUEUE_MAX,
                                   SLICE_MAX, MakeLine, run_slices)


def _int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate(args: dict) -> None:
    if not isinstance(args.get("run"), str) or not args["run"]:
        raise ValueError("make_set needs args.run: a Prompt Set run id")
    first, upto = args.get("first"), args.get("upto")
    if not _int(first) or not _int(upto) or not 0 <= first < upto:
        raise ValueError("make_set needs args.first < args.upto: the range of rows to make")
    sl = args.get("slice", SLICE_MAX)
    if not _int(sl) or not 1 <= sl <= SLICE_MAX:
        raise ValueError(f"args.slice is 1..{SLICE_MAX}")
    research = args.get("research")
    if research is not None and (not isinstance(research, dict)
                                 or not isinstance(research.get("search", []), list)):
        raise ValueError("args.research is {search: [phrases], deepen: bool}")


def warm_writer(*, ready: Optional[Callable] = None):
    """Start loading the run's prompt writer NOW, in the background (owner B1,
    2026-11-23): the run's first step checks its words (that loads the judge)
    and only then drafts, so the writer was asked one load later — measured
    2026-11-22: the judge was up 23:29:19 after 93 s, the writer was asked 1 s
    later and loaded 128 s. Started at the run's begin, both load at once and
    the first prompt waits for the slower one, never the sum.

    Through the gateway's own wait (``POST /okuro/ready``, bridge.local
    .wait_ready): a normal grant, queued like any ask; once up the engine idles
    on its clock like any loaded model. The route is read HERE, in the run's
    thread (an isolation is a context variable a new thread would not see).
    Returns the thread, or None when no local writer is planned."""
    import contextvars
    import logging
    import threading

    from okuro.inference import prompt_assistant

    route = prompt_assistant.planned()
    if not route or route[0] != prompt_assistant.LOCAL or not route[1]:
        return None
    model = str(route[1])
    if ready is None:
        from okuro.bridge.local import wait_ready as ready
    from okuro.system.port_registry import local_gateway_port

    endpoint = f"http://127.0.0.1:{local_gateway_port()}"
    log = logging.getLogger("okuro.jobs.make_set")

    def go() -> None:
        try:
            got = ready(endpoint, model)
            log.info("make_set: writer %s warmed at the run's begin: %s", model,
                     (got or {}).get("state", "no gateway wait"))
        except Exception as exc:  # noqa: BLE001 — a warm-up never fails the run
            log.info("make_set: writer %s not warmed: %s", model, exc)

    t = threading.Thread(target=contextvars.copy_context().run, args=(go,),
                         name="make-set-warm-writer", daemon=True)
    t.start()
    return t


class MakeSetPort(MakeLine):
    """What a Prompt Set run needs from Make: a run's state, the owner's line
    (MakeLine), one row's run (``submit``) and its words translated ahead
    (``prepare``). The default talks to this process's Make queue — tests
    pass a fake."""

    def __init__(self, queue=None, *, db=None):
        super().__init__(queue)
        self._views: dict = {}
        self._db = db
        #: the owner's research choice on the yes (args.research): the
        #: phrases ticked, "research again"; None = okuro decides
        self.research_choice: Optional[dict] = None
        #: ``on_refused(item, exc)`` — the isolation's check refused a row's
        #: words or its written prompt while it was written ahead: the run
        #: fails that row at once (:func:`run`); None = only logged
        self.on_refused: Optional[Callable[[dict, BaseException], None]] = None
        #: ``paused()`` — the owner paused the run: the writing stops between rows.
        #: Not ``held``: that name is MakeLine.held(job_ids), the K1 note the
        #: slice loop calls with the runs the writing holds (an instance
        #: attribute of that name shadowed it and crashed every list run)
        self.paused: Optional[Callable[[], bool]] = None
        #: the items :meth:`prepare` took up (a set the caller hands in): one
        #: it stopped before (``paused`` true) is not in it — still unwritten
        self.reached: Optional[set] = None
        self._lists: dict = {}
        #: the unit (and job) this job declared writing in (:meth:`writing_begins`)
        self._writing_unit: Optional[str] = None
        self._writing_job: str = ""

    def warm_writer(self):
        """The run begins: its prompt writer starts loading (:func:`warm_writer`)."""
        return warm_writer()

    def writing_begins(self, *, run: str = "", job: str = "") -> bool:
        """The run writes its prompts from now on (THE WRITING GUARD, owner
        rule 2026-11-20): the writing guard's record says that THIS job's unit
        writes (writing_guard.declare, owned by this process: pid + start
        ticks) — its own picture loads then never unload the models it writes
        with, a picture that does not fit beside them waits. Not a hold, no
        GPU lease: nothing is booked or kept loaded. False (nothing declared)
        outside a background job's unit."""
        import os

        from okuro.inference import writing_guard
        from okuro.inference.door_caller import job_unit_of

        unit = job_unit_of(os.getpid())
        if not unit:
            return False
        self._writing_unit, self._writing_job = unit, job
        return bool(writing_guard.declare(unit, job=job, run=run))

    def writing_ends(self) -> None:
        """Every prompt is written or the job ends: the declaration goes —
        with this process's helper records (S1, owner 2026-11-23), also those
        a Pause kept — and a picture waiting for it is planned again."""
        if self._writing_unit:
            from okuro.inference import writing_guard

            writing_guard.end(self._writing_unit, job=self._writing_job)

    def writing_pauses(self) -> None:
        """The owner paused the run: the declaration goes (a picture waiting
        for it is planned again), its helper records stay for this process —
        a Pause lifted in this unit is protected again at once."""
        if self._writing_unit:
            from okuro.inference import writing_guard

            writing_guard.end(self._writing_unit, keep_helpers=True, job=self._writing_job)

    def submit(self, item: dict, run_id: str) -> str:
        from okuro.media import make

        return make.submit_set_row(
            recipe_id=item["recipe_id"], version=item["version"], words=item["words"],
            seed=item["seed"], quality=item["quality"], set_row=item["set_row"],
            queue=self._q(),
            # the run's frozen options (run.item_of): every row of the run carries them
            **({"camera": item["camera"]} if item.get("camera") else {}),
            **({"settings": item["settings"]} if item.get("settings") else {})).id

    def _view(self, item: dict) -> Optional[dict]:
        from okuro.media.prompt_sets.run import translator_view

        import json

        settings = item.get("settings") or None
        key = (item["recipe_id"], item["version"], item["quality"],
               json.dumps(settings, sort_keys=True) if settings else None)
        if key not in self._views:
            self._views[key] = translator_view(*key[:3], **({"settings": settings} if settings else {}))
        return self._views[key]

    def _phrases(self, items: list[dict]) -> list[str]:
        """The research phrases of these rows — none unless their run's
        Prompt researches."""
        from okuro.media.prompt_sets import research
        from okuro.media.prompt_sets.run import get_run

        runs = {(it.get("set_row") or {}).get("run") for it in items} - {None}
        out: list[str] = []
        for run_id in sorted(runs):
            prompt = (get_run(run_id, db=self._db) or {}).get("prompt") or {}
            if not prompt.get("research"):
                continue
            rows = [{"values": (it.get("set_row") or {}).get("values") or {}} for it in items
                    if (it.get("set_row") or {}).get("run") == run_id]
            out += [p for p in research.phrases_of_rows(prompt, rows) if p not in out]
            self._lists.update(research.list_of(prompt, rows))
        return out

    def _research(self, phrases: list[str]) -> list[str]:
        """Look up the run's phrases before any prompt is written (owner
        2026-11-03 (3)): normal mode every new phrase; inside an isolation
        only the new phrases the owner ticked. "Research again for more
        detail" (the yes said so) DEEPENS every phrase already researched — a
        new round each, the earlier ones kept. Each round names its list."""
        from okuro.extensions.isolation import current
        from okuro.media import research as core
        from okuro.media.prompt_sets import research

        choice = self.research_choice or {}
        new = research.pending(phrases, db=self._db)
        if current() is not None:
            ticked = {core.key_of(p) for p in choice.get("search") or []}
            held = [p for p in new if core.key_of(p) not in ticked]
            new = [p for p in new if core.key_of(p) in ticked]
        else:
            held = []
        lines: list[str] = []
        if held:
            lines.append(f"prompt research: {len(held)} new phrase(s) not ticked — not looked up")
        if new:
            try:
                got = research.research(new, db=self._db, list_of=self._lists)
            except Exception as exc:  # noqa: BLE001 — the run writes without notes, said
                return lines + [f"prompt research failed: {exc}"[:300]]
            lines.append(f"prompt research: {got['searched']} looked up, {got['found']} described")
            lines += [f"not looked up: {f}" for f in got["failed"]]
        if choice.get("deepen"):
            again = [p for p in phrases if p not in new and p not in held]
            if again:
                try:
                    got = core.deepen(again, db=self._db, list_of=self._lists)
                except Exception as exc:  # noqa: BLE001
                    return lines + [f"research again failed: {exc}"[:300]]
                lines.append(f"research again: {got['deepened']} phrase(s) got a new round")
                lines += [f"not researched again: {f}" for f in got["failed"]]
        return lines

    def prepare(self, items: list[dict]) -> list[str]:
        """Translate these rows' words NOW, ahead of their Make runs, with the
        same prompt step their runs take (module_runner.prompt_of on the
        pinned version's view) — so each run's own step is a memo hit
        (``reuse: "reused"``) — and keep on the row the words its model
        will get (``model_words``) THE MOMENT its prompt passed, so the page
        counts the prompts up one by one and the row's info button shows
        them while it waits (owner 2026-11-04). Nothing to translate (no data
        Recipe, no translator): nothing happens. A writer failure is logged,
        never raised — the run's own step meets it again and fails the run
        with it.

        One pipeline, normal mode and inside an isolated scope alike
        (media/prompts_ahead): per row the words, the writer, what it wrote —
        one row at a time while the GPU broker records no eviction, else in
        chunks (owner decision A by measurement: the writer and the scope's
        check do not take turns loading per row). Inside an isolated scope the
        row's words go through the scope's word check first (only words that
        passed reach the writer) and every written prompt is checked before
        it is kept; a refusal is :attr:`on_refused` at once — the row fails
        now, the others go on. The rows' own Make steps then ask the same
        texts again and pass unasked (isolation.check_texts). The owner's
        Pause (:attr:`paused`) stops the writing between rows.

        A Prompt that researches (media/prompt_sets/research): its phrases
        are checked, then looked up — before any prompt is written, with the
        writer's own model — and each row's writer gets the notes of its
        phrases."""
        from okuro.extensions.isolation import (READS_MODEL_WORDS, READS_RESEARCH, READS_WORDS,
                                                check_texts, checked_words, checking, current)
        from okuro.media.make import canonical_words
        from okuro.media.module_runner import prompt_of
        from okuro.media.prompt_sets.run import set_model_words, set_prompt_step
        from okuro.media.prompts_ahead import Step, stream_prompts

        iso = current()
        lines: list[str] = []
        phrases = self._phrases(items)
        if iso is not None:                      # the phrases are checked first
            for p in phrases:
                try:
                    check_texts(iso, [p], reads=READS_RESEARCH)
                except Exception as exc:  # noqa: BLE001 — refused: never searched
                    lines.append(f"phrase {p!r} not looked up: {exc}"[:300])
        if phrases:
            lines.extend(self._research(phrases))

        def row_of(it: dict):
            return (it.get("set_row") or {}).get("row")

        def said(it: dict) -> str:
            # the words as the row's own Make job will carry them (Make's
            # spelling, owner decision 2026-11-25 A): its memo key and its
            # word check are the keys written here
            return canonical_words(it["words"])

        def view(it: dict, _carried) -> dict:
            if self.reached is not None:
                self.reached.add(id(it))
            got = self._view(it)
            if got is None:
                raise _Nothing()
            return got

        def words(it: dict, got: dict) -> dict:
            with checking(set_row=_row_of(it), recipe=it.get("recipe_id")):
                check_texts(iso, [said(it)], reads=READS_WORDS)
            return got

        def mark(it: dict, step: Optional[str]) -> None:
            # ONE row's step, for Make's batch view — never stops the writing
            run = (it.get("set_row") or {}).get("run")
            if run:
                try:
                    set_prompt_step(run, [row_of(it)], step, db=self._db)
                except Exception as exc:  # noqa: BLE001 — only the batch view misses it
                    lines.append(f"row {row_of(it)}: step {step} not told: {exc}"[:300])

        def draft(it: dict, got: dict) -> dict:
            # the row's own Make step asks with the same set row: the same
            # research notes, the same words for the writer (memo hit)
            job = SimpleNamespace(quality=it["quality"], words=said(it),
                                  set_row=it.get("set_row"),
                                  # the camera of the run: the same prompt step as the row's
                                  # own, so its translation (and retry) is the one it will read
                                  **({"camera": it["camera"]} if it.get("camera") else {}))
            if iso is None:
                return prompt_of(got, job)
            with checking(set_row=_row_of(it), recipe=it.get("recipe_id")), \
                    checked_words(iso, [said(it)], reads=READS_WORDS):
                step = prompt_of(got, job)
            # written, its check still ahead: "Prompt ready" (owner 2026-11-06)
            mark(it, "written")
            return step

        def written(it: dict, step: dict) -> dict:
            mark(it, "checking")                 # this row's check, now
            with checking(set_row=_row_of(it), recipe=it.get("recipe_id")):
                check_texts(iso, [step.get("sent"), step.get("translation")],
                            reads=READS_MODEL_WORDS)
            return step

        def stepped(its: list, name: str) -> None:
            # each row's step, for Make's batch view (owner 2026-11-06: writing
            # prompt, prompt ready, checking, checks pass): everything before
            # and during the draft is the writing (the words' own check
            # included); the check of what was written is told per row by
            # ``written`` when it starts, so a chunk's rows are not all
            # "checking" while one of them is
            if name == CHECK_PROMPT:
                return
            by_run: dict = {}
            for it in its:
                run = (it.get("set_row") or {}).get("run")
                if run:
                    by_run.setdefault(run, []).append(row_of(it))
            for run, idxs in by_run.items():
                set_prompt_step(run, idxs, "writing", db=self._db)

        def unstep(it: dict) -> None:
            mark(it, None)

        def keep(it: dict, step: dict) -> None:
            unstep(it)
            row = row_of(it)
            lines.append(f"row {row}: words translated ahead ({step.get('reuse')})")
            sent = step.get("sent")
            if isinstance(sent, str) and sent.strip():
                try:
                    set_model_words(it["set_row"]["run"], int(row), sent, db=self._db)
                except Exception as exc:  # noqa: BLE001 — only the info button misses them
                    lines.append(f"row {row}: words not kept: {exc}"[:300])

        def dropped(it: dict, step: str, exc: BaseException) -> None:
            unstep(it)
            if isinstance(exc, _Nothing):
                return                           # nothing to translate: nothing happens
            row = row_of(it)
            if step in (CHECK_WORDS, CHECK_PROMPT):
                what = "its words were" if step == CHECK_WORDS else "its prompt was"
                lines.append(f"row {row}: {what} refused: {exc}"[:300])
                if self.on_refused is not None:
                    self.on_refused(it, exc)
                return
            # the run's own step decides
            lines.append(f"row {row}: not translated ahead: {exc}"[:300])

        steps = [Step("view", view), Step(CHECK_WORDS, words), Step("draft", draft),
                 Step(CHECK_PROMPT, written)] if iso is not None \
            else [Step("view", view), Step("draft", draft)]
        lines.extend(stream_prompts(items, steps, keep=keep, dropped=dropped, stop=self.paused,
                                 name="prompts", on_step=stepped))
        return lines


#: the steps of a row written ahead where the isolation's check reads: the
#: row's own words, the prompt the writer wrote (a refusal fails the row now)
CHECK_WORDS, CHECK_PROMPT = "check words", "check prompt"


class _Nothing(Exception):
    """This row has nothing to translate (no data Recipe, no translator)."""


class _Writing:
    """The run's writing declaration (THE WRITING GUARD, owner rule
    2026-11-20: a picture model that does not fit beside the writer waits; the
    writer goes on until ALL prompts are written) through the port's
    ``writing_begins`` / ``writing_ends``. Begun at the run's begin, ended
    when every prompt is written (``ahead`` finds none), at the owner's Pause
    (``held``) and when the job ends; begun again when a Pause is lifted in the
    same unit with prompts still to write. A Pause ends it through the port's
    ``writing_pauses`` when it has one (S1: the helper records stay for this
    process; the job's end drops them); every other end drops them.
    Idempotent; never fails the run."""

    def __init__(self, port, *, run: str, job: str):
        self.port, self.run, self.job = port, run, job
        self.on = False
        #: nothing to declare here (not a job's unit, an unreadable identity,
        #: a failed write): never asked again — the run goes on as before
        self.never = False
        #: a Pause ended it and kept its helper records (writing_pauses): the
        #: next end that is not a Pause drops them
        self.kept = False

    def begin(self) -> None:
        fn = getattr(self.port, "writing_begins", None)
        if not callable(fn):
            self.never = True                # a port that declares nothing
        if self.on or self.never:
            return
        try:
            self.on = bool(fn(run=self.run, job=self.job))
        except Exception:  # noqa: BLE001 — the guard never fails the run
            import logging

            logging.getLogger("okuro.jobs.make_set").warning(
                "make_set: run %s: its writing was not declared", self.run, exc_info=True)
        self.never = not self.on

    def end(self, *, pause: bool = False) -> None:
        fn = getattr(self.port, "writing_ends", None)
        paused = getattr(self.port, "writing_pauses", None) if pause else None
        # nothing declared, or paused again: what a Pause kept stays kept
        if not callable(fn) or not (self.on or (self.kept and not pause)):
            return
        self.on, self.kept = False, callable(paused)
        try:
            (paused if callable(paused) else fn)()
        except Exception:  # noqa: BLE001 — a dead job's declaration counts for nothing
            import logging

            logging.getLogger("okuro.jobs.make_set").warning(
                "make_set: run %s: the end of its writing was not told", self.run, exc_info=True)


def _row_of(item: dict) -> Optional[dict]:
    """The Prompt Set row an item makes, as ids (isolation.checking)."""
    row = item.get("set_row") or {}
    return {"run": row["run"], "row": row.get("row")} if row.get("run") else None


def progress(job_id: str) -> Optional[dict]:
    """READ-ONLY: how far the run of this job got — the rows the owner said
    yes to, from the rows table — or None. Never raises."""
    if not job_id or job_id == "local":
        return None
    try:
        from okuro.db import get_db

        d = get_db()
        run = d.fetchone("SELECT id, count FROM prompt_set_runs WHERE job_id = ?", (job_id,))
        if not run:
            return None
        run = dict(run)
        rows = [dict(r) for r in d.fetchall(
            "SELECT state FROM prompt_set_rows WHERE run_id = ? AND idx < ?",
            (run["id"], int(run["count"] or 0)))]
    except Exception:  # noqa: BLE001 — no progress known
        return None
    if not rows:
        return None
    return {"done": sum(1 for r in rows if r["state"] == "done"),
            "failed": sum(1 for r in rows if r["state"] == "failed"),
            "total": len(rows), "unit": "prompts"}


def _result(rows, run_id: str, log: list[str], *, partial: bool, summary: str) -> dict:
    results, failed = [], []
    for r in rows.runs:
        it = r["item"]
        row = {"row": r["idx"], "words": it["words"], "values": it["set_row"]["values"],
               "seed": it["seed"], "recipe_id": it["recipe_id"], "version": it["version"],
               "quality": it["quality"], "make_job": r["make_job"], "requeues": r["requeues"],
               "status": r["status"],
               # model chips: the model this row ran on (a run of rows x models)
               **({"engine": r["engine"]} if r.get("engine") else {})}
        if r["status"] == DONE:
            results.append({**row, "asset_ids": list(r["asset_ids"])})
        elif r["status"] == FAILED:
            failed.append({**row, "error": r["error"], "error_class": r.get("error_class")})
    return {"run": run_id, "partial": partial, "slices": rows.slices,
            "requeues": sum(r["requeues"] for r in rows.runs), "results": results,
            "failed": failed, "log": log[-50:], "summary": summary}


def run(args: dict, *, job_id: str = "", port: Optional[MakeSetPort] = None,
        clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep,
        tz: Optional[str] = None, max_loops: Optional[int] = None, db=None) -> tuple[int, dict]:
    """Inside the unit. ``(exit code, result)``."""
    from okuro.jobs.kinds import EXIT_REFUSED
    from okuro.media.prompt_sets import run as RUNS

    run_id = str(args["run"])
    first, upto = int(args["first"]), int(args["upto"])
    rec = RUNS.get_run(run_id, db=db)
    if rec is None or rec.get("image_seed") is None:
        why = "there is no such run" if rec is None else "the run was never frozen (no yes)"
        return EXIT_REFUSED, {"run": run_id, "error": why, "summary": f"make_set refused: {why}",
                              "results": [], "failed": [], "error_class": "permanent",
                              "error_cause": "invalid_args", "error_reason": why}
    port = port or MakeSetPort(db=db)
    if args.get("research") is not None and hasattr(port, "research_choice"):
        port.research_choice = dict(args["research"])
    rows = RUNS.RunRows(rec, first, upto, db=db)
    if not rows.runs:
        why = f"the run has no rows {first}..{upto - 1} to make"
        return EXIT_REFUSED, {"run": run_id, "error": why, "summary": f"make_set refused: {why}",
                              "results": [], "failed": [], "error_class": "permanent",
                              "error_cause": "invalid_args", "error_reason": why}
    from okuro.extensions.isolation import current

    iso = current()
    if iso is not None and _relaunched(job_id):
        # red's rule (owner 2026-11-04): an isolated run is never taken up
        # again on its own — a lost unit or the quiet window's 06:30 relaunch
        # makes nothing; the run is STOPPED until the owner's Resume
        RUNS.stop_run(run_id, NOT_AGAIN.format(name=iso.name), db=db)
        return 0, _nothing(run_id, f"not run again on its own inside {iso.name} — the run "
                                   f"is stopped until you resume it")
    if not RUNS.begin(run_id, db=db):
        # paused by the owner, stopped or finished meanwhile: nothing is made
        return 0, _nothing(run_id, "the run is paused or stopped — nothing made")
    # THE WRITING GUARD (owner rule 2026-11-20): from its begin until every
    # prompt is written this job's unit writes prompts — its own pictures never
    # unload the models it writes with; the job's end ends it whatever happens
    writing = _Writing(port, run=run_id, job=job_id)
    writing.begin()
    try:
        return _begun(args, run_id=run_id, rows=rows, port=port, iso=iso, writing=writing,
                      clock=clock, sleep=sleep, tz=tz, max_loops=max_loops, db=db)
    finally:
        writing.end()


def _begun(args: dict, *, run_id: str, rows, port, iso, writing: _Writing,
           clock: Callable[[], float], sleep: Callable[[float], None], tz: Optional[str],
           max_loops: Optional[int], db) -> tuple[int, dict]:
    """The run after its begin (:func:`run` holds its writing declaration
    around it). ``(exit code, result)``."""
    from okuro.jobs.kinds import EXIT_QUIET, EXIT_REFUSED
    from okuro.media.prompt_sets import run as RUNS

    # owner B1: the writer loads beside the first word check, not after it
    warm = getattr(port, "warm_writer", None)
    if callable(warm):
        try:
            warm()
        except Exception:  # noqa: BLE001 — a warm-up never fails the run
            pass
    log: list[str] = []
    readied: set = set()
    size = int(args.get("slice", SLICE_MAX))
    # (no hold on the models that write and check prompts: an engine is busy
    # only while one of its requests is open — GPU architecture v1, step 1c)

    def held() -> bool:
        # the owner's Pause, or a deploy's (system/deploy_drain): no new row.
        # The writing guard follows it: a Pause ends the declaration (the
        # writing stops), a Pause lifted in this unit with prompts still to
        # write begins it again
        if RUNS.is_held(run_id, db=db):
            writing.end(pause=True)
            return True
        if not writing.on and not writing.never and unwritten():
            writing.begin()
        return False

    def unwritten() -> bool:
        return any(r["status"] == PENDING and r["idx"] not in readied for r in rows.runs)

    def prepare(batch: list[dict], yield_to: Optional[Callable[[], bool]] = None) -> None:
        # Pictures start while prompts are written (owner 2026-11-06, option
        # A — replaces "write every prompt first", 2026-11-03): a call readies
        # the rows it is given; the slice loop gives the first slice, then
        # the next rows while pictures are made (``ahead``). Each row's prompt
        # is kept (shown) as soon as it passed (owner 2026-11-04).
        # ``yield_to()`` true = stop writing between rows: the GPU waits
        todo = [r for r in batch if r["idx"] not in readied and r["status"] not in (DONE, FAILED)]
        if not todo:
            return
        readied.update(r["idx"] for r in todo)
        by_item = {id(r["item"]): r for r in todo}

        def refused(item: dict, exc: BaseException) -> None:
            # red's rule (owner 2026-11-04): a refused row shows refused right
            # away, never submitted; the others go on
            from okuro.media.make import failure_class
            from okuro.media.prompts_ahead import REFUSED_AHEAD

            r = by_item.get(id(item))
            if r is None or r["status"] != PENDING:
                return
            r.update(status=FAILED, error=f"{REFUSED_AHEAD}{exc}"[:2000],
                     error_class=failure_class(exc))
            rows.save()

        if hasattr(port, "on_refused"):
            port.on_refused = refused
        if hasattr(port, "paused"):
            port.paused = held if yield_to is None else (lambda: held() or yield_to())
        reached: Optional[set] = set() if hasattr(port, "reached") else None
        if reached is not None:
            port.reached = reached
        log.extend(port.prepare([r["item"] for r in todo]))
        if held():
            # paused while the prompts were written: a Resume in this unit
            # readies the rows still to make again (a written one is a memo hit)
            readied.difference_update(r["idx"] for r in todo if r["status"] == PENDING)
        elif reached is not None:
            # stopped for the GPU: the rows it did not reach are still to write
            readied.difference_update(r["idx"] for r in todo if r["status"] == PENDING
                                      and id(r["item"]) not in reached)

    def ahead(yield_to: Callable[[], bool]) -> bool:
        # while pictures are made: write the next rows still to write, in the
        # order the run makes them; False = every row is written
        nxt = [r for r in rows.runs if r["status"] == PENDING and r["idx"] not in readied][:size]
        if not nxt:
            # every prompt is written: the run's pictures may now unload what
            # it wrote with (owner Q2: the judge too) — the declaration ends
            writing.end()
            return False
        prepare(nxt, yield_to)
        return True

    def refresh() -> None:
        log.extend(rows.refresh(port))

    while True:
        stop, loop_log = run_slices(
            rows, line=port, submit=lambda r: port.submit(r["item"], run_id),
            size=size, ahead=ahead,
            requeue_max=int(args.get("requeue_max", REQUEUE_MAX)),
            poll=float(args.get("poll_s", POLL_S)), clock=clock, sleep=sleep, tz=tz,
            max_loops=max_loops, prepare=prepare, name="make_set", held=held,
            refresh=refresh,
            # red runs through the night (owner 2026-11-06)
            quiet=iso is None)
        log.extend(loop_log)
        # Resumed while the running row finished: the same unit goes on
        if stop != HELD or held():
            break
    if stop == HELD:
        # Pause (owner 2026-11-04): what waited went back, the running one
        # finished — the hold stays in the store, Resume starts a new job
        left = sum(1 for r in rows.runs if r["status"] not in (DONE, FAILED))
        by = (RUNS.hold_of(RUNS.get_run(run_id, db=db)) or {}).get("by")
        who = "for an update — it goes on after the restart" if by == RUNS.HOLD_UPDATE \
            else "by you"
        return 0, _result(rows, run_id, log, partial=True,
                          summary=f"paused {who} — {left} prompt(s) still to make")
    if stop == QUIET:
        if iso is not None:
            RUNS.stop_run(run_id, QUIET_STOPPED.format(name=iso.name), db=db)
            return 0, _result(rows, run_id, log, partial=True,
                              summary=f"the quiet hours began — stopped inside {iso.name}, "
                                      "never run again on its own")
        RUNS.quiet(run_id, db=db)
        return EXIT_QUIET, _result(rows, run_id, log, partial=True,
                                   summary="quiet window 03:30–06:30 — continues at 06:30")
    done = [r for r in rows.runs if r["status"] == DONE]
    # every row the owner skipped is no failure: nothing was left to make
    made = bool(done) or not any(r["status"] == FAILED for r in rows.runs)
    RUNS.finish(run_id, "done" if made else "failed", db=db)
    # ONE LINE (owner 2026-11-20): the run that waited longest starts now (in
    # this scope; the API's loop takes up the others)
    try:
        nxt = RUNS.take_next()
        if nxt:
            log.append(f"the line is free: list run {nxt} starts")
    except Exception as exc:  # noqa: BLE001 — the API's loop takes it up
        log.append(f"the next list run was not started here ({exc}); the API's loop takes it up")
    res = _result(rows, run_id, log, partial=False,
                  summary=f"{len(done)} of {len(rows.runs)} prompt(s) made in {rows.slices} "
                          f"top-up(s), {sum(r['requeues'] for r in rows.runs)} GPU-wait "
                          f"requeue(s), {rows.rounds} round(s) ({rows.look_s:.1f} s reading "
                          f"Make's line), run {run_id}")
    return (0 if made else EXIT_REFUSED), res


#: what a stopped isolated run says (red's rule: never taken up again on its own)
NOT_AGAIN = ("okuro started its job again after it ended, and work inside {name} is never "
             "run again on its own — Resume it")
QUIET_STOPPED = ("the quiet hours 03:30–06:30 began, and work inside {name} is never run "
                 "again on its own — Resume it after 06:30")


def _relaunched(job_id: str) -> bool:
    """Is this unit a RELAUNCH of its job (attempt 2 or later: a lost unit
    taken up again, the quiet window's 06:30 start) rather than its first
    start? Asked only inside an isolation, where an unreadable answer counts
    as a relaunch (fail closed: the owner resumes)."""
    if not job_id or job_id == "local":
        return False
    try:
        from okuro.jobs.store import JobStore

        row = JobStore().get(job_id)
    except Exception:  # noqa: BLE001 — cannot tell: closed
        return True
    return row is None or int(row.get("attempts") or 0) > 1


def _nothing(run_id: str, summary: str) -> dict:
    return {"run": run_id, "partial": True, "slices": 0, "requeues": 0, "results": [],
            "failed": [], "log": [], "summary": summary}


__all__ = ["MakeSetPort", "progress", "run", "validate"]
