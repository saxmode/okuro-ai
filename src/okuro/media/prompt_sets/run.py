# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The RUN of a Prompt Set on okuro.db (Prompt Sets P3, plan 98062cf7
#          §2/§3; tables prompt_set_runs + prompt_set_rows of migration 216).
#          A run starts as a PROPOSAL (state proposed: the Prompt and lists as
#          proposed, the Recipe version a yes would pin, the time shown). The
#          owner's yes FREEZES it in one transaction: ONE image seed (owner
#          decision a6f9ceed), every row it writes, state running. A make_set
#          job then runs a RANGE of its rows (first <= idx < upto): "Try 3
#          first" is the range 0..3, "Run the rest" a later range of the SAME
#          run (same seed, same pin). `count` = the rows the owner has said yes
#          to so far — always a prefix 0..count. RunRows is the slice loop's
#          row store (jobs/make_batch.RowStore) over prompt_set_rows, so a
#          restarted unit resumes from the table. Nothing here names a Module,
#          a model or a list. THE OWNER'S CONTROLS (owner decisions 2026-11-04,
#          migration 242): Pause (``hold`` by you: the run's job takes no new
#          row, the running one finishes, the job ends; the hold is in the
#          store, so it survives a restart), Resume (a new make_set job for
#          exactly the unfinished rows — the prompts already written are
#          reused), Skip a row still to make, Retry failed rows (the run-level
#          way), Remove a finished bar from Make's list. NEVER A GHOST: a run
#          whose job ended without finishing (a crash, a restart, a cancelled
#          unit) is STOPPED by :func:`settle_runs` — ``hold`` ended — and
#          waits for Resume or Cancel; an isolated run is only ever resumed by
#          the owner (jobs/make_set).
# index:
#   STATUS_OF / STATE_OF   table row state <-> slice-loop status
#   def new_run · find_proposed · get_run · all_runs · rows_of · freeze · agree
#       · release · set_state · set_job · set_model_words (a row's words as its
#       model gets them, kept when translated ahead)
#   controls  hold_of · begin · finish · quiet · held_by_owner · is_held · pause_run ·
#             stop_run · resume_run · skip_rows · retry_rows · remove_run ·
#             start_from · settle_runs (the ghost settle, run by the API's loop) ·
#             pause_for_update / resume_after_update (a deploy is safe for runs:
#             the drain pauses, the restarted API takes them up — isolated ones
#             only while their isolation is open)
#   def item_of / pin_of   run + row -> the Make request the row is (model chips: the
#                          row's model's frozen Recipe — run.engines / rows.engine; its
#                          words in Make's spelling, make.canonical_words)
#   def engines_view       the models a run makes with (frozen engines, else its one pin)
#   def translator_view    pinned version -> the Recipe view its runs translate with (or None)
#   class RunRows          the make_set job's row store (model chips: a range runs BY
#                          MODEL — all rows of one model, then the next)
#   ONE LINE (owner 2026-11-20: "as long as job1 is still running, job2 should not
#   start"): line_busy · wait_in_line · take_next — one list run at a time over
#   okuro.db and every isolation's store (the GPUs are one); a yes or a Resume
#   while another run holds the line waits (hold ``line``), the oldest waiting one
#   is taken up when the line frees (its job's end, the API's loop)
# AGENT_HEADER_END -->
"""Prompt Set runs: proposed → frozen at the owner's yes → rows run by a job."""

from __future__ import annotations

import json
import os
import uuid
import logging
from datetime import datetime, timezone
from typing import Callable, Optional

from okuro.jobs.make_batch import DONE, FAILED, PENDING, SUBMITTED

log = logging.getLogger("okuro.media.prompt_sets.run")

#: prompt_set_rows.state -> the slice loop's status (rows skipped / cancelled
#: are not run)
STATUS_OF = {"pending": PENDING, "queued": SUBMITTED, "running": SUBMITTED, "done": DONE,
             "failed": FAILED}
#: the slice loop's status -> prompt_set_rows.state
STATE_OF = {PENDING: "pending", SUBMITTED: "queued", DONE: "done", FAILED: "failed"}

PROPOSED, RUNNING, PAUSED = "proposed", "running", "paused"
FINISHED = ("done", "failed", "cancelled")
#: rows a stopped run cancels (not made yet)
OPEN_ROWS = ("pending", "queued", "running")


def _db(db=None):
    if db is not None:
        return db
    from okuro.extensions.isolation import scoped_db

    return scoped_db()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _loads(value, default):
    if value in (None, ""):
        return default
    return json.loads(value)


def _dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _run_of(row) -> dict:
    r = dict(row)
    r["prompt"] = _loads(r.get("prompt"), {})
    r["lists"] = _loads(r.get("lists"), {})
    if "engines" in r:
        r["engines"] = _loads(r.get("engines"), None)
    if "hold" in r:
        r["hold"] = hold_of(r)
    if "options" in r:
        # the request options (migration 261): a run without any reads exactly as before — the
        # key is absent, never None (a store from before 261 has no column at all)
        opts = _loads(r.get("options"), None)
        if opts:
            r["options"] = opts
        else:
            r.pop("options")
    return r


def _engines_json(engines: Optional[list[dict]]) -> Optional[str]:
    return _dumps(list(engines)) if engines else None


class OptionsUnavailable(RuntimeError):
    """The store has no ``options`` column yet (migration 261 not applied): a run that carries
    options cannot be kept. A run without options never meets this."""


def new_run(*, prompt_set_id: Optional[str], prompt: dict, lists: dict, module: str,
            quality: str, recipe: dict, pick_seed: int, engines: Optional[list[dict]] = None,
            options: Optional[dict] = None, db=None) -> str:
    """A run in state ``proposed``: what the owner is asked about. Returns its id.
    ``engines`` (model chips: rows x models): each model's Recipe a yes would
    pin, ``[{engine, name, recipe_id, version}]`` in the order the run makes
    them; ``recipe`` is then the first of them. None = today's one pin.
    ``options`` (the request options, migration 261: the camera): frozen with the run —
    only when set; a run without options writes the INSERT it always did, so a store from
    before 261 takes it. Options on such a store raise :class:`OptionsUnavailable`."""
    run_id = uuid.uuid4().hex
    d = _db(db)
    if not options:
        d.execute(
            "INSERT INTO prompt_set_runs (id, prompt_set_id, prompt, lists, module, quality,"
            " recipe_id, recipe_version, pick_seed, engines, state, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, prompt_set_id, _dumps(prompt), _dumps(lists), module, quality,
             recipe["id"], int(recipe["version"]), int(pick_seed), _engines_json(engines),
             PROPOSED, _now(), _now()))
        return run_id
    try:
        d.execute(
            "INSERT INTO prompt_set_runs (id, prompt_set_id, prompt, lists, module, quality,"
            " recipe_id, recipe_version, pick_seed, engines, options, state, created_at,"
            " updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, prompt_set_id, _dumps(prompt), _dumps(lists), module, quality,
             recipe["id"], int(recipe["version"]), int(pick_seed), _engines_json(engines),
             _dumps(options), PROPOSED, _now(), _now()))
    except Exception as exc:  # noqa: BLE001 — only the missing column is this module's to name
        if "options" in str(exc).lower():
            raise OptionsUnavailable(str(exc)) from exc
        raise
    return run_id


def find_proposed(suffix: str, *, prompt_set_id: Optional[str] = None, db=None) -> Optional[str]:
    """The id of a still-proposed run of the same stored Prompt (or of none)
    whose token ends with ``suffix`` — the same proposal asked twice is one
    run. A token holds hex digits, digits and dots only, so the suffix needs
    no LIKE escaping."""
    row = _db(db).fetchone(
        "SELECT id FROM prompt_set_runs WHERE state = ? AND prompt_set_id IS ?"
        " AND proposal LIKE ? ORDER BY created_at DESC LIMIT 1",
        (PROPOSED, prompt_set_id, "%" + suffix))
    return dict(row)["id"] if row else None


def set_proposal(run_id: str, *, token: str, count: int, estimate_s: Optional[float],
                 estimate_basis: Optional[str], db=None) -> None:
    """The proposal a proposed run carries (its token, the rows asked, the time shown)."""
    _db(db).execute(
        "UPDATE prompt_set_runs SET proposal = ?, count = ?, estimate_s = ?, estimate_basis = ?,"
        " updated_at = ? WHERE id = ? AND state = ?",
        (token, int(count), estimate_s, estimate_basis, _now(), run_id, PROPOSED))


def get_run(run_id: str, *, db=None) -> Optional[dict]:
    row = _db(db).fetchone("SELECT * FROM prompt_set_runs WHERE id = ?", (run_id,))
    return _run_of(row) if row else None


def all_runs(*, db=None, limit: int = 100, proposed: bool = False) -> list[dict]:
    """Runs, the most recent first, without their frozen Prompt and lists —
    only the ones said yes to, unless ``proposed`` also asks for the runs
    still in state proposed (abandoned ask-first cards; P5)."""
    where = "" if proposed else " WHERE state != ?"
    params = ((), (PROPOSED,))[not proposed] + (int(limit),)
    rows = _db(db).fetchall(
        "SELECT id, prompt_set_id, module, quality, recipe_id, recipe_version, image_seed,"
        " pick_seed, count, estimate_s, estimate_basis, state, job_id, created_at,"
        " confirmed_at, finished_at, updated_at, engines, hold, removed_at,"
        " (SELECT COUNT(*) FROM prompt_set_rows r WHERE r.run_id = prompt_set_runs.id) AS total"
        f" FROM prompt_set_runs{where} ORDER BY created_at DESC, id LIMIT ?", params)
    out = []
    for r in rows:
        r = dict(r)
        r["engines"] = _loads(r.get("engines"), None)
        r["hold"] = hold_of(r)
        out.append(r)
    return out


def rows_of(run_id: str, *, db=None) -> list[dict]:
    rows = _db(db).fetchall(
        "SELECT idx, set_values, words, engine, state, make_job_id, asset_id, error, model_words,"
        " prompt_step, prompt_times, updated_at FROM prompt_set_rows WHERE run_id = ?"
        " ORDER BY idx", (run_id,))
    out = []
    for r in rows:
        r = dict(r)
        r["values"] = _loads(r.pop("set_values"), {})
        r["prompt_times"] = _loads(r.get("prompt_times"), {})
        out.append(r)
    return out


def row_total(run_id: str, *, db=None) -> int:
    return int(_db(db).fetchone("SELECT COUNT(*) AS n FROM prompt_set_rows WHERE run_id = ?",
                                (run_id,))["n"])


def freeze(run_id: str, *, prompt: dict, lists: dict, rows: list[dict], token: str, upto: int,
           image_seed: Optional[int] = None, engines: Optional[list[dict]] = None,
           db=None) -> Optional[int]:
    """The owner's yes on a proposed run, in ONE transaction: the Prompt and
    lists as they are now (unchanged since the proposal — the caller checked
    the token), ONE image seed, every row the run writes (state pending),
    ``count`` = ``upto`` (the rows the yes covers), state running. Returns
    the image seed; None when the run was no longer proposed (a second yes
    on the same proposal changes nothing). Model chips: ``engines`` = each
    model's LIVE Recipe at the yes (``[{engine, name, recipe_id, version}]``)
    and every row carries its ``engine``; the run's recipe_id / version are
    the first model's. Without them the run keeps today's one pin."""
    seed = int.from_bytes(os.urandom(4), "big") if image_seed is None else int(image_seed)
    d = _db(db)
    now = _now()
    first = (engines or [None])[0]
    with d.transaction():
        if first is not None:
            cur = d.execute(
                "UPDATE prompt_set_runs SET prompt = ?, lists = ?, image_seed = ?, proposal = ?,"
                " count = ?, engines = ?, recipe_id = ?, recipe_version = ?, state = ?,"
                " confirmed_at = ?, updated_at = ? WHERE id = ? AND state = ?",
                (_dumps(prompt), _dumps(lists), seed, token, int(upto), _engines_json(engines),
                 first["recipe_id"], int(first["version"]), RUNNING, now, now, run_id, PROPOSED))
        else:
            cur = d.execute(
                "UPDATE prompt_set_runs SET prompt = ?, lists = ?, image_seed = ?, proposal = ?,"
                " count = ?, state = ?, confirmed_at = ?, updated_at = ? WHERE id = ?"
                " AND state = ?",
                (_dumps(prompt), _dumps(lists), seed, token, int(upto), RUNNING, now, now, run_id,
                 PROPOSED))
        if not cur.rowcount:
            return None
        for r in rows:
            d.execute(
                "INSERT INTO prompt_set_rows (run_id, idx, set_values, words, engine, state,"
                " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                (run_id, int(r["index"]), _dumps(r["values"]), r["words"], r.get("engine"),
                 "pending", now, now))
    return seed


def agree(run_id: str, *, token: str, first: int, upto: int, estimate_s: Optional[float],
          estimate_basis: Optional[str], db=None) -> bool:
    """The owner's yes on a LATER range of a frozen run ("Run the rest"):
    ``count`` first -> upto, state running. False when the run is not at
    ``first`` any more or is running (a second yes changes nothing). A yes
    on a paused or stopped run is the owner's go: its hold is cleared."""
    cur = _db(db).execute(
        "UPDATE prompt_set_runs SET count = ?, proposal = ?, estimate_s = ?, estimate_basis = ?,"
        " state = ?, hold = NULL, finished_at = NULL, updated_at = ? WHERE id = ? AND count = ?"
        " AND state NOT IN (?, ?)",
        (int(upto), token, estimate_s, estimate_basis, RUNNING, _now(), run_id, int(first),
         PROPOSED, RUNNING))
    return bool(cur.rowcount)


def release(run_id: str, *, count: int, db=None) -> None:
    """A yes whose job could not start: its rows go back to "not asked"
    (``count`` back to where it was) and the run is failed — the owner can
    ask for them again on the SAME run (same seed, same pin)."""
    _db(db).execute(
        "UPDATE prompt_set_runs SET count = ?, state = 'failed', finished_at = ?, updated_at = ?"
        " WHERE id = ?", (int(count), _now(), _now(), run_id))


def set_state(run_id: str, state: str, *, db=None) -> None:
    finished = _now() if state in FINISHED else None
    _db(db).execute(
        "UPDATE prompt_set_runs SET state = ?, finished_at = ?, updated_at = ? WHERE id = ?",
        (state, finished, _now(), run_id))


def cancel_run(run_id: str, *, db=None, stop_job=None, queue=None) -> dict:
    """Stop a list run (owner 2026-11-03: a job in line can be removed): its
    make_set job first — the row is cancelled before its unit stops, so no
    reconciler starts it again — then the Make job of every row not finished
    (an orphan once its process stopped: cancelled in the store, never
    resumed), then those rows and the run itself. Rows already made stay.
    ``{"run", "cancelled_rows"}``; a finished run is left as it is."""
    run = get_run(run_id, db=db)
    if run is None:
        raise KeyError(run_id)
    if run["state"] in FINISHED:
        return {"run": run, "cancelled_rows": 0}
    if run.get("job_id"):
        if stop_job is None:
            from okuro.jobs.runner import cancel as stop_job
        try:
            stop_job(run["job_id"])
        except Exception as exc:  # noqa: BLE001 — the rows below still stop
            log.warning("list run %s: its job %s did not stop: %s", run_id, run["job_id"], exc)
    if queue is None:
        from okuro.media.make import QUEUE as queue
    open_rows = [r for r in rows_of(run_id, db=db) if r["state"] in OPEN_ROWS]
    for r in open_rows:
        if r.get("make_job_id"):
            queue.cancel(r["make_job_id"])
    d = _db(db)
    d.execute("UPDATE prompt_set_rows SET state = 'cancelled' WHERE run_id = ? AND state IN ("
              + ",".join("?" * len(OPEN_ROWS)) + ")", (run_id, *OPEN_ROWS))
    set_state(run_id, "cancelled", db=db)
    return {"run": get_run(run_id, db=db), "cancelled_rows": len(open_rows)}


def set_job(run_id: str, job_id: Optional[str], *, db=None) -> None:
    _db(db).execute("UPDATE prompt_set_runs SET job_id = ?, updated_at = ? WHERE id = ?",
                    (job_id, _now(), run_id))


def _stamp() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


#: SQL: prompt_times with step ``?`` stamped ``?`` (migration 247)
_STAMPED = "json_set(COALESCE(prompt_times, '{}'), '$.' || ?, ?)"


def set_model_words(run_id: str, idx: int, words: str, *, db=None) -> None:
    """The words row ``idx``'s model will get (the prompt step's ``sent``),
    kept when the run translates it ahead — what the row's info button shows
    while it still waits (migration 234); the time it was kept (247)."""
    _db(db).execute(f"UPDATE prompt_set_rows SET model_words = ?, prompt_times = {_STAMPED}"
                    " WHERE run_id = ? AND idx = ?",
                    (words, "kept", _stamp(), run_id, int(idx)))


#: the steps a row's prompt is in while it is written ahead (migration 246):
#: being written, written and waiting for its check ("written" — owner
#: 2026-11-06: writing prompt, prompt ready, checking, checks pass), checked
PROMPT_STEPS = ("writing", "written", "checking")


def set_prompt_step(run_id: str, idxs, step: Optional[str], *, db=None) -> None:
    """Rows ``idxs`` are in prompt step ``step`` now ("writing" / "written" /
    "checking", None = in none: kept or dropped) — what Make's batch view shows per item
    while the run writes its prompts ahead (migration 246)."""
    rows = [int(i) for i in idxs if i is not None]
    if not rows or (step is not None and step not in PROMPT_STEPS):
        return
    if step is None:
        _db(db).execute(
            "UPDATE prompt_set_rows SET prompt_step = NULL WHERE run_id = ? AND idx IN ("
            + ",".join("?" * len(rows)) + ")", (run_id, *rows))
        return
    # the time the row began this step (migration 247: the square's details)
    _db(db).execute(
        f"UPDATE prompt_set_rows SET prompt_step = ?, prompt_times = {_STAMPED}"
        " WHERE run_id = ? AND idx IN (" + ",".join("?" * len(rows)) + ")",
        (step, step, _stamp(), run_id, *rows))


# --- the owner's controls (owner decisions 2026-11-04, migration 242) -----------------
#
# A run that does not move on its own is state ``paused`` with a ``hold``: by
# you (Pause) or ended (its job ended without finishing — settle_runs). A
# paused run WITHOUT a hold is the quiet window (normal mode: it continues at
# 06:30 on its own). The 216 state CHECK is untouched on purpose (an
# isolation's store keeps its first one).

HOLD_YOU, HOLD_ENDED = "you", "ended"
#: a deploy paused it (system/deploy_drain): the API takes it up after the restart
HOLD_UPDATE = "update"
#: the holds a run's job stops taking rows for
HELD_BY = (HOLD_YOU, HOLD_UPDATE)
#: waits for the list run before it (owner 2026-11-20: one list run at a time —
#: the models within a run work in parallel, the runs one after the other)
HOLD_LINE = "line"
#: what a paused run's bar says, by its hold
PAUSED_SAYS = "Paused by you"
LINE_SAYS = "Waits for the list run before it — it starts when that one is through"
UPDATE_SAYS = "okuro is updating — it goes on after the restart"
UPDATE_STOPPED = ("okuro restarted for an update while it ran, and work inside {name} is never "
                  "run again on its own — Resume it")
#: a run only settle_runs may stop: older than this since its last change (a
#: yes that is starting its job has no job id yet)
SETTLE_AFTER_S = 60.0
#: rows the owner may skip (not being made yet)
SKIPPABLE = ("pending", "queued")


class Refusal(ValueError):
    """A control that does not apply to the run as it is (the route: 409)."""


def hold_of(run: Optional[dict]) -> Optional[dict]:
    """The run's hold — ``{"by", "says", "at"}`` — or None."""
    raw = (run or {}).get("hold")
    if isinstance(raw, dict):
        return raw
    try:
        got = _loads(raw, None)
    except (TypeError, ValueError):
        return None
    return got if isinstance(got, dict) else None


def _hold(by: str, says: str, *, research=None) -> str:
    """A hold; ``research``: the owner's research choice of a yes whose job has
    not started yet (a run waiting in line) — its job gets it when it starts."""
    return _dumps({"by": by, "says": says, "at": _now(),
                   **({"research": research} if research is not None else {})})


def _open_rows(run_id: str, *, db=None) -> list[dict]:
    """The rows the owner said yes to that are not settled yet."""
    d = _db(db)
    run = d.fetchone("SELECT count FROM prompt_set_runs WHERE id = ?", (run_id,))
    if not run:
        return []
    return [dict(r) for r in d.fetchall(
        "SELECT idx, state, make_job_id FROM prompt_set_rows WHERE run_id = ? AND idx < ?"
        " AND state IN (" + ",".join("?" * len(OPEN_ROWS)) + ") ORDER BY idx",
        (run_id, int(dict(run)["count"] or 0), *OPEN_ROWS))]


def held_by_owner(run_id: str, *, db=None) -> bool:
    """Has the owner paused this run (its job stops taking rows)?"""
    row = _db(db).fetchone("SELECT hold FROM prompt_set_runs WHERE id = ?", (run_id,))
    return (hold_of(dict(row)) or {}).get("by") == HOLD_YOU if row else False


def is_held(run_id: str, *, db=None) -> bool:
    """Does this run's job stop taking rows — paused by the owner, or by a
    deploy for its restart?"""
    row = _db(db).fetchone("SELECT hold FROM prompt_set_runs WHERE id = ?", (run_id,))
    return (hold_of(dict(row)) or {}).get("by") in HELD_BY if row else False


def begin(run_id: str, *, db=None) -> bool:
    """The run's job takes it up: state running — unless the run is paused by
    the owner or stopped (a hold), or cancelled. False then: the job makes
    nothing (a relaunch of a held run, a quiet-window job whose run was
    paused meanwhile)."""
    cur = _db(db).execute(
        "UPDATE prompt_set_runs SET state = ?, updated_at = ? WHERE id = ? AND hold IS NULL"
        " AND state NOT IN ('cancelled', ?)", (RUNNING, _now(), run_id, PROPOSED))
    return bool(cur.rowcount)


def finish(run_id: str, state: str, *, db=None) -> None:
    """The run's job is through its rows: done or failed — never over the
    owner's Pause while rows are still open (Resume goes on), never over a
    cancel."""
    run = get_run(run_id, db=db)
    if run is None or run["state"] in ("cancelled", PROPOSED):
        return
    if hold_of(run) and _open_rows(run_id, db=db):
        return
    _db(db).execute(
        "UPDATE prompt_set_runs SET state = ?, hold = NULL, finished_at = ?, updated_at = ?"
        " WHERE id = ?", (state, _now(), _now(), run_id))


def quiet(run_id: str, *, db=None) -> None:
    """The quiet window paused the run (it continues at 06:30) — unless the
    owner paused or it was stopped meanwhile (its hold stays)."""
    _db(db).execute(
        "UPDATE prompt_set_runs SET state = ?, updated_at = ? WHERE id = ? AND hold IS NULL"
        " AND state = ?", (PAUSED, _now(), run_id, RUNNING))


def stop_run(run_id: str, says: str, *, db=None) -> bool:
    """STOPPED: the run's job ended without finishing — paused with a hold
    ``ended`` that says why, until the owner presses Resume or Cancel. Never
    over the owner's own Pause, a cancel or a finished run."""
    cur = _db(db).execute(
        "UPDATE prompt_set_runs SET state = ?, hold = ?, updated_at = ? WHERE id = ?"
        " AND hold IS NULL AND state IN (?, ?, 'done', 'failed')",
        (PAUSED, _hold(HOLD_ENDED, says), _now(), run_id, RUNNING, PAUSED))
    return bool(cur.rowcount)


def job_row(job_id: Optional[str], job_of: Optional[Callable] = None) -> Optional[dict]:
    """The okuro.jobs row of a run's job (okuro.db, whatever the scope), or None."""
    if not job_id:
        return None
    if job_of is not None:
        return job_of(job_id)
    from okuro.jobs.store import JobStore

    try:
        return JobStore().get(str(job_id))
    except Exception as exc:  # noqa: BLE001 — unreadable: treated as gone
        log.debug("list run job %s not read: %s", job_id, exc)
        return None


def job_live(job: Optional[dict]) -> bool:
    from okuro.jobs.store import LIVE, PENDING as JOB_PENDING

    return bool(job) and job.get("state") in (*LIVE, *JOB_PENDING)


def unit_running(job: Optional[dict]) -> bool:
    """Is the job's unit running NOW (not waiting to start)?"""
    from okuro.jobs.store import LIVE

    return bool(job) and job.get("state") in LIVE


def _ended_says(job: Optional[dict]) -> str:
    """Why a run's job ended without finishing, in plain words."""
    if not job:
        return "its job is gone, and some of its prompts were not made"
    state = job.get("state")
    if state == "cancelled":
        return "its job was cancelled before every prompt was made"
    if state == "failed":
        why = str(job.get("reason") or "").strip()
        return f"its job ended ({why})" if why else "its job ended before every prompt was made"
    return "its job ended before every prompt was made"


def pause_run(run_id: str, *, db=None, job_of: Optional[Callable] = None,
              cancel_job: Optional[Callable] = None) -> dict:
    """Pause (owner 2026-11-04): the run takes no new row — its job withdraws
    the rows still in line, the one being made finishes, then the job ends
    (jobs/make_set). The hold is in the store: it survives a restart. A job
    waiting to start again (the quiet window) is cancelled, so 06:30 does not
    take the run up. A run already paused or stopped stays as it is."""
    run = get_run(run_id, db=db)
    if run is None:
        raise KeyError(run_id)
    if run["state"] not in (RUNNING, PAUSED):
        raise Refusal("only a run that is still making its prompts can be paused")
    was = hold_of(run)
    if was and was.get("by") not in (HOLD_UPDATE, HOLD_LINE):
        return run
    # (a deploy's hold becomes the owner's: no restart takes it up then; a run
    # waiting in line stays where it is until the owner's Resume)
    _db(db).execute(
        "UPDATE prompt_set_runs SET state = ?, hold = ?, updated_at = ? WHERE id = ?",
        (PAUSED, _hold(HOLD_YOU, PAUSED_SAYS, research=(was or {}).get("research")), _now(),
         run_id))
    from okuro.jobs.store import PENDING as JOB_PENDING

    job = job_row(run.get("job_id"), job_of)
    if job and job.get("state") in JOB_PENDING:
        if cancel_job is None:
            from okuro.jobs.runner import cancel as cancel_job
        try:
            cancel_job(run["job_id"])
        except Exception as exc:  # noqa: BLE001 — its relaunch then finds the hold
            log.warning("list run %s: its waiting job %s not cancelled: %s", run_id,
                        run["job_id"], exc)
    return get_run(run_id, db=db)


def reset_stale(run_id: str, *, db=None, standing: Optional[Callable] = None,
                 queue=None) -> int:
    """Rows in line or being made whose Make job is neither live nor made
    (their job's process ended) go back to pending, so the next job makes
    them; an orphaned Make job of such a row is cancelled in the store (its
    process is gone — nothing else runs it again). Returns how many."""
    from okuro.media import make

    standing = standing or (lambda jid: make.job_standing(jid, queue=queue))
    n = 0
    for r in _open_rows(run_id, db=db):
        if r["state"] == "pending":
            continue
        got = standing(r["make_job_id"]) if r.get("make_job_id") else make.GONE
        if got in (make.LIVE_JOB, make.DONE):
            continue
        if got == make.ORPHAN:
            try:
                (queue or make.QUEUE).cancel(r["make_job_id"])
            except Exception as exc:  # noqa: BLE001 — the row is made again anyway
                log.debug("orphan Make job %s not cancelled: %s", r["make_job_id"], exc)
        _db(db).execute(
            "UPDATE prompt_set_rows SET state = 'pending', make_job_id = NULL, updated_at = ?"
            " WHERE run_id = ? AND idx = ?", (_now(), run_id, int(r["idx"])))
        n += 1
    return n


def start_from(run_id: str, first: int, *, db=None) -> int:
    """Where a job for the rows up to the run's count starts: ``first`` —
    or 0 when a row before it is still to make (a stopped or paused run:
    the new job makes those too; made rows are never made again)."""
    return 0 if any(int(r["idx"]) < int(first) for r in _open_rows(run_id, db=db)) else int(first)


def resume_run(run_id: str, *, db=None, start_job: Optional[Callable] = None,
               job_of: Optional[Callable] = None, standing: Optional[Callable] = None,
               queue=None, stores: Optional[list] = None, ignore=()) -> dict:
    """Resume (owner 2026-11-04) a paused or stopped run: its hold goes and
    ONE make_set job makes exactly the rows still to make (0..count; made,
    failed and skipped rows are not made again) — the prompts already written
    are reused (the translator's memo, the rows' kept words). A job that still
    runs (the owner paused, the running row still finishing) simply goes on.
    Nothing left to make: the run is done. Another list run holding the line
    (:func:`line_busy`): it waits in line instead (hold ``line``) and starts
    when that one is through (:func:`take_next`). ``{"run", "started": job id |
    None}``. Inside an isolation this is the owner's click in its unlocked
    scope — the only way an isolated run is ever taken up again."""
    run = get_run(run_id, db=db)
    if run is None:
        raise KeyError(run_id)
    if run["state"] in ("cancelled", PROPOSED):
        raise Refusal("a cancelled run is not resumed — start it again from its Prompt")
    job = job_row(run.get("job_id"), job_of)
    d = _db(db)
    if job_live(job):
        if (hold_of(run) or {}).get("by") in HELD_BY:
            d.execute("UPDATE prompt_set_runs SET state = ?, hold = NULL, updated_at = ?"
                      " WHERE id = ?", (RUNNING, _now(), run_id))
        return {"run": get_run(run_id, db=db), "started": None}
    reset_stale(run_id, db=db, standing=standing, queue=queue)
    if not _open_rows(run_id, db=db):
        d.execute("UPDATE prompt_set_runs SET hold = NULL, updated_at = ? WHERE id = ?",
                  (_now(), run_id))
        done = any(r["state"] == "done" for r in rows_of(run_id, db=db))
        finish(run_id, "done" if done else "failed", db=db)
        return {"run": get_run(run_id, db=db), "started": None}
    research = (hold_of(run) or {}).get("research")
    if line_busy(run_id, stores=stores, ignore=ignore):
        wait_in_line(run_id, db=db, research=research)
        return {"run": get_run(run_id, db=db), "started": None}
    d.execute("UPDATE prompt_set_runs SET state = ?, hold = NULL, finished_at = NULL,"
              " updated_at = ? WHERE id = ?", (RUNNING, _now(), run_id))
    if start_job is None:
        from okuro import jobs

        start_job = jobs.start
    args = {"run": run_id, "first": 0, "upto": int(run["count"])}
    if research is not None:
        args["research"] = research
    try:
        job_id = start_job("make_set", args)
    except Exception as exc:  # noqa: BLE001 — stays stopped, saying why
        stop_run(run_id, f"it could not start again ({exc})"[:300], db=db)
        raise Refusal(f"the run could not start again: {exc}") from exc
    set_job(run_id, job_id, db=db)
    return {"run": get_run(run_id, db=db), "started": job_id}


def skip_rows(run_id: str, idxs, *, db=None, job_of: Optional[Callable] = None) -> int:
    """Skip rows still to make (owner 2026-11-04): pending or in line — they
    are never made (a row already being made finishes). A run with nothing
    left to make and no job going on is finished. Returns how many."""
    run = get_run(run_id, db=db)
    if run is None:
        raise KeyError(run_id)
    if run["state"] in FINISHED or run["state"] == PROPOSED:
        raise Refusal("only a run that is still making its prompts has rows to skip")
    want = sorted({int(i) for i in idxs})
    if not want:
        return 0
    cur = _db(db).execute(
        "UPDATE prompt_set_rows SET state = 'skipped', updated_at = ? WHERE run_id = ?"
        " AND idx < ? AND state IN (" + ",".join("?" * len(SKIPPABLE)) + ")"
        " AND idx IN (" + ",".join("?" * len(want)) + ")",
        (_now(), run_id, int(run["count"] or 0), *SKIPPABLE, *want))
    if not _open_rows(run_id, db=db) and not job_live(job_row(run.get("job_id"), job_of)):
        done = any(r["state"] == "done" for r in rows_of(run_id, db=db))
        _db(db).execute("UPDATE prompt_set_runs SET hold = NULL WHERE id = ?", (run_id,))
        finish(run_id, "done" if done else "failed", db=db)
    return int(cur.rowcount or 0)


def retry_rows(run_id: str, idxs=None, *, db=None, start_job: Optional[Callable] = None,
               job_of: Optional[Callable] = None, standing: Optional[Callable] = None,
               queue=None) -> dict:
    """Retry failed rows (owner 2026-11-04: the run-level way; one row or
    every failed one): they go back to pending — their kept words too, so
    their prompts are reused — and the run makes them: its job picks them up
    when it still runs, else :func:`resume_run` starts one. ``{"retried", "run",
    "started"}``."""
    run = get_run(run_id, db=db)
    if run is None:
        raise KeyError(run_id)
    if run["state"] in ("cancelled", PROPOSED):
        raise Refusal("a cancelled run is not tried again — start it again from its Prompt")
    want = None if idxs is None else sorted({int(i) for i in idxs})
    params: list = [_now(), run_id, int(run["count"] or 0)]
    extra = ""
    if want is not None:
        if not want:
            return {"retried": 0, "run": run, "started": None}
        extra = " AND idx IN (" + ",".join("?" * len(want)) + ")"
        params += want
    cur = _db(db).execute(
        "UPDATE prompt_set_rows SET state = 'pending', make_job_id = NULL, asset_id = NULL,"
        " error = NULL, updated_at = ? WHERE run_id = ? AND idx < ? AND state = 'failed'"
        + extra, tuple(params))
    n = int(cur.rowcount or 0)
    if not n:
        raise Refusal("no row of this run could not be made — nothing to try again")
    out = resume_run(run_id, db=db, start_job=start_job, job_of=job_of, standing=standing,
                     queue=queue)
    return {"retried": n, **out}


def remove_run(run_id: str, *, db=None) -> dict:
    """Remove a finished bar from Make's list for good (owner 2026-11-04): the
    run, its rows and its results in Made stay."""
    run = get_run(run_id, db=db)
    if run is None:
        raise KeyError(run_id)
    if run["state"] not in FINISHED:
        raise Refusal("only a finished run leaves the list — pause or cancel it first")
    _db(db).execute("UPDATE prompt_set_runs SET removed_at = ? WHERE id = ?", (_now(), run_id))
    return get_run(run_id, db=db)


def pause_for_update(*, db=None, job_of: Optional[Callable] = None) -> list[str]:
    """A deploy is about to restart okuro (system/deploy_drain, team-lead
    2026-11-04: an auto-deploy cost a 225-picture red list run its write
    pass): every run whose job runs NOW takes no new row — an update hold;
    the row being made finishes and the job ends (jobs/make_set). The drain
    waits for those jobs within its cap; after the restart
    :func:`resume_after_update` takes them up. A run the owner paused, one
    stopped, or one whose job waits to start (the quiet window: the runner
    starts it, whoever restarts) is left as it is. Returns the run ids."""
    d = _db(db)
    out = []
    for r in d.fetchall("SELECT id, job_id FROM prompt_set_runs WHERE hold IS NULL AND state = ?",
                        (RUNNING,)):
        r = dict(r)
        if not unit_running(job_row(r.get("job_id"), job_of)):
            continue
        cur = d.execute("UPDATE prompt_set_runs SET hold = ?, updated_at = ? WHERE id = ?"
                        " AND hold IS NULL", (_hold(HOLD_UPDATE, UPDATE_SAYS), _now(), r["id"]))
        if cur.rowcount:
            out.append(r["id"])
    return out


def resume_after_update(*, before: str, db=None, iso=None, start_job: Optional[Callable] = None,
                        job_of: Optional[Callable] = None, standing: Optional[Callable] = None,
                        queue=None) -> dict:
    """After a restart: every run a deploy paused BEFORE ``before`` (this
    process's start, ``YYYY-MM-DD HH:MM:SS`` UTC — a drain going on now is
    never undone) goes on. Its job outlived the restart (the drain's cap ran
    out): the hold is lifted and the same job goes on. Else a new job for
    exactly its rows still to make (:func:`resume_run`) — inside an isolation
    (``iso``) too, locked or not (owner 2026-11-06: what runs keeps running;
    a locked scope only means nobody sees it). One line: a second run waits
    for the first (``waiting``, only when one waits). ``{"resumed", "going_on",
    "stopped"[, "waiting"]}`` run ids."""
    d = _db(db)
    out: dict = {"resumed": [], "going_on": [], "stopped": []}
    # in the order of their yes: the first goes on, the next waits in line —
    # a run this pass has not reached yet (also paused by the update) does
    # not hold the line against one before it
    rows = [dict(r) for r in d.fetchall(
        "SELECT id, job_id, hold, state FROM prompt_set_runs"
        " WHERE hold IS NOT NULL AND state NOT IN ('cancelled', ?)"
        " ORDER BY confirmed_at, created_at, rowid", (PROPOSED,))]
    pending = {r["id"] for r in rows if (hold_of(r) or {}).get("by") == HOLD_UPDATE}
    for r in rows:
        pending.discard(r["id"])
        hold = hold_of(r) or {}
        if hold.get("by") != HOLD_UPDATE or str(hold.get("at") or "") >= str(before):
            continue
        if job_live(job_row(r.get("job_id"), job_of)):
            d.execute("UPDATE prompt_set_runs SET hold = NULL, state = ?, updated_at = ?"
                      " WHERE id = ?", (RUNNING, _now(), r["id"]))
            out["going_on"].append(r["id"])
            continue
        # owner 2026-11-06: what is running, is running — a locked isolation
        # only means nobody can see it: a run the update paused goes on,
        # inside an isolation too, locked or not (a restart locks every
        # session, so the old rule stopped every isolated run on every deploy)
        try:
            got = resume_run(r["id"], db=db, start_job=start_job, job_of=job_of,
                             standing=standing, queue=queue, ignore=pending)
            # one line: a run whose turn has not come waits in line (not resumed yet)
            waits = got.get("started") is None and (hold_of(got.get("run")) or {}).get(
                "by") == HOLD_LINE
            if waits:
                out.setdefault("waiting", []).append(r["id"])
            else:
                out["resumed"].append(r["id"])
        except Refusal as exc:           # stays stopped, saying why (resume_run)
            log.warning("list run %s not taken up after the update: %s", r["id"], exc)
            out["stopped"].append(r["id"])
    return out


def _older_than(stamp, seconds: float, now: Optional[datetime]) -> bool:
    try:
        at = datetime.strptime(str(stamp), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return True
    return ((now or datetime.now(timezone.utc)) - at).total_seconds() >= seconds


# --- one line: one list run at a time ------------------------------------------------

def _active_ids(d) -> list[str]:
    """The runs in store ``d`` that hold the line: running, or paused by a
    deploy or the quiet window (they go on by themselves). A run the owner
    paused, a stopped one and one waiting in line do not."""
    out = []
    for r in d.fetchall("SELECT id, hold FROM prompt_set_runs WHERE state IN (?, ?)",
                        (RUNNING, PAUSED)):
        hold = hold_of(dict(r))
        if hold is None or hold.get("by") == HOLD_UPDATE:
            out.append(str(r["id"]))
    return out


def _stores() -> list[tuple]:
    """``[(isolation or None, its store)]`` — okuro.db and every isolation's:
    the line is one, the GPUs are one. An isolation whose store does not open
    is left out (logged)."""
    from okuro.db import get_db

    out: list[tuple] = [(None, get_db())]
    try:
        from okuro.extensions import isolations

        for iso in isolations():
            try:
                out.append((iso, iso.db()))
            except Exception as exc:  # noqa: BLE001 — one store never stops the line
                log.warning("list run line: %s's store not read: %s", getattr(iso, "name", "?"),
                            exc)
    except Exception as exc:  # noqa: BLE001 — no extension seam: okuro's store only
        log.debug("list run line: no isolations: %s", exc)
    return out


def line_busy(run_id: Optional[str] = None, *, stores: Optional[list] = None,
              ignore=()) -> Optional[str]:
    """The id of a list run other than ``run_id`` (and not in ``ignore``)
    that holds the line (in any store), or None."""
    skip = {run_id, *ignore}
    for _iso, d in (stores if stores is not None else _stores()):
        for rid in _active_ids(d):
            if rid not in skip:
                return rid
    return None


def wait_in_line(run_id: str, *, db=None, research=None) -> None:
    """The run waits for the run before it: paused, hold ``line`` (no job;
    :func:`take_next` starts it). ``research``: the yes's research choice,
    kept for the job that starts it."""
    _db(db).execute(
        "UPDATE prompt_set_runs SET state = ?, hold = ?, updated_at = ? WHERE id = ?"
        " AND state NOT IN ('cancelled', 'done', 'failed', ?)",
        (PAUSED, _hold(HOLD_LINE, LINE_SAYS, research=research), _now(), run_id, PROPOSED))
    log.info("list run %s waits in line", run_id)


def take_next(*, stores: Optional[list] = None, start_job: Optional[Callable] = None,
              job_of: Optional[Callable] = None, standing: Optional[Callable] = None,
              queue=None) -> Optional[str]:
    """The line is free: take up the run that has waited longest (its yes
    first) — in its own store and isolation (:func:`resume_run`). A waiting run
    of another scope than the caller's is left for a caller in that scope (the
    API's loop takes up every store). Returns the run id taken up, or None."""
    from okuro.extensions.isolation import current, entered

    stores = stores if stores is not None else _stores()
    if line_busy(None, stores=stores):
        return None
    waiting = []
    for iso, d in stores:
        # the stamps have second resolution: two yeses in the same second keep
        # the order they were written in (rowid), never a random id's
        for r in d.fetchall("SELECT id, hold, confirmed_at, created_at, rowid AS n"
                            " FROM prompt_set_runs WHERE state = ? AND hold IS NOT NULL",
                            (PAUSED,)):
            if (hold_of(dict(r)) or {}).get("by") == HOLD_LINE:
                waiting.append((str(r["confirmed_at"] or r["created_at"] or ""), int(r["n"]),
                                iso, d, str(r["id"])))
    if not waiting:
        return None
    _at, _n, iso, d, run_id = min(waiting, key=lambda w: (w[0], w[1]))
    here = current()
    same = (here is None and iso is None) or (
        here is not None and iso is not None and getattr(here, "name", None) == iso.name)
    if here is not None and not same:
        return None        # inside an isolation only its own runs; the API's loop the rest
    kw = dict(db=d, start_job=start_job, job_of=job_of, standing=standing, queue=queue,
              stores=stores)
    if iso is not None and here is None:
        with entered(iso):
            resume_run(run_id, **kw)
    else:
        resume_run(run_id, **kw)
    log.info("list run %s taken up: the line is free", run_id)
    return run_id


def settle_runs(*, db=None, job_of: Optional[Callable] = None,
                now: Optional[datetime] = None) -> list[str]:
    """NEVER A GHOST (class fix, measured 2026-11-04): a run whose rows the
    owner said yes to are not all settled, with no hold, whose job is not
    running or waiting to start again (ended: cancelled, failed, lost, done
    early — or gone) is STOPPED, saying why — it waits for Resume or Cancel
    and is never resumed here. Before, only the run's own unit wrote its
    state, so a unit that ended any other way left it "running" for good. A
    run changed in the last :data:`SETTLE_AFTER_S` is left alone (a yes still
    starting its job). The API runs this on its Make resume loop for okuro.db
    and for every isolation's store. Returns the run ids stopped."""
    d = _db(db)
    rows = d.fetchall(
        "SELECT r.id, r.job_id, r.updated_at FROM prompt_set_runs r WHERE r.hold IS NULL"
        " AND r.state IN (?, ?, 'done', 'failed') AND EXISTS (SELECT 1 FROM prompt_set_rows w"
        " WHERE w.run_id = r.id AND w.idx < r.count AND w.state IN ("
        + ",".join("?" * len(OPEN_ROWS)) + "))", (RUNNING, PAUSED, *OPEN_ROWS))
    out = []
    for r in rows:
        r = dict(r)
        if not _older_than(r.get("updated_at"), SETTLE_AFTER_S, now):
            continue
        job = job_row(r.get("job_id"), job_of)
        if job_live(job):
            continue
        if stop_run(r["id"], _ended_says(job), db=db):
            log.info("list run %s stopped: %s", r["id"], _ended_says(job))
            out.append(r["id"])
    return out


def engines_view(run: dict) -> list[dict]:
    """The models a run makes with, in the order it makes them —
    ``[{engine, name, recipe_id, version}]``: its frozen ``engines`` (model
    chips: rows x models), else its ONE pinned Recipe's model (a run of
    today's single pin; a Recipe id is ``<module>/<model>`` —
    ai_models.recipes.recipe_id_for). What the run view and Made's group
    summary show."""
    frozen = run.get("engines")
    if isinstance(frozen, str):
        frozen = _loads(frozen, None)
    if frozen:
        return list(frozen)
    rid = run.get("recipe_id")
    if not rid:
        return []
    from okuro.media.make import engine_name

    engine = str(rid).split("/", 1)[-1]
    version = run.get("recipe_version")
    return [{"engine": engine, "name": engine_name(engine) or engine, "recipe_id": rid,
             "version": int(version) if version is not None else None}]


def pin_of(run: dict, engine: Optional[str] = None) -> tuple[str, int]:
    """The Recipe version a row runs: its model's frozen one (model chips:
    ``run.engines``), else the run's one pin."""
    for e in run.get("engines") or ():
        if engine is not None and e.get("engine") == engine:
            return e["recipe_id"], int(e["version"])
    return run["recipe_id"], int(run["recipe_version"])


def item_of(run: dict, *, idx: int, words: str, values: dict,
            engine: Optional[str] = None) -> dict:
    """The Make request one row is: the pinned Recipe version of its model
    (:func:`pin_of`), the run's quality and ONE image seed, the row's words —
    and the row as ``set_row``, which Make records in meta.run.set and never
    in the request settings. A run that froze options (``run["options"]``) puts them
    on every row's request: the ``camera``, and as ``settings`` what a single Make would send
    in its own — the Module settings (Draw's shape, a data Module's knobs) and the run's start
    file under its port's name (``image`` / ``audio``: the SAME picture on every row, so
    Make's picture-in rule and an isolation's input check meet it on every row's job).

    The words are Make's own spelling of them (make.canonical_words, owner decision
    2026-11-25 A): what the row's job will carry, so the run's write-ahead translates
    and checks exactly the words the job then looks up (a row of an older run whose
    stored words keep a trailing space included — measured 2026-11-24, 593b15303efd)."""
    from okuro.media.make import canonical_words

    recipe_id, version = pin_of(run, engine)
    item = {"recipe_id": recipe_id, "version": version,
            "words": canonical_words(words), "seed": int(run["image_seed"]),
            "quality": run.get("quality") or "quick",
            "set_row": {"run": run["id"], "row": int(idx), "values": values}}
    # the run's request options reach EVERY row (the camera): a run without any is the item it was
    from okuro.media.prompt_sets.options import camera_of, row_settings

    camera = camera_of(run.get("options"))
    if camera:
        item["camera"] = camera
    settings = row_settings(run.get("options"))
    if settings:
        item["settings"] = settings          # shape, knobs and the start file every row's job takes
    return item


def translator_view(recipe_id: str, version: int, quality: str,
                    settings: Optional[dict] = None) -> Optional[dict]:
    """The Recipe view a run of this pinned version translates its words with
    — the SAME view the run's own prompt step reads (module_runner: the pinned
    version for the mode its ports fit, the Module's own defaults as the
    request's settings, no lever values) — or None when the version runs no
    data Recipe or has no translator (nothing to translate ahead). ``settings`` = what the run's
    rows send (options.row_settings: its Module settings and its start file), laid over those
    defaults as a single Make's job lays its request's: the view is read exactly as the row's
    own step reads it — a run that starts from a picture translates for the mode a picture
    runs (i2i / i2v), never for words alone."""
    from okuro.ai_models import recipes as R
    from okuro.inference import lever_values as LV
    from okuro.inference.recipe_translator import has_translator
    from okuro.media import make
    from okuro.media.module_runner import recipe_of_job

    rec = R.get(str(recipe_id), int(version))
    if rec is None or rec.get("runner") not in R.DATA_RUNNERS:
        return None
    mod = R.get_module(rec["module"])
    view = recipe_of_job(rec["module"], rec["model_ref"],
                         {"id": rec["id"], "version": rec["version"]},
                         settings=make.graph_settings(mod, settings or {}), module_row=mod)
    view, _ = LV.overlay(view, None, quality)
    if not has_translator((view or {}).get("prompt")):
        return None
    return view


def run_order(engines) -> Callable[[dict], tuple]:
    """THE order a run makes its rows — every row of its first model, then
    the next (``engines`` order), within a model row order — as a sort key
    over rows (``engine``, ``idx``). The run's job makes them in it and every
    view lists and numbers them in it (owner 2026-11-03: the list showed
    model 1, 2, 3, 1 … while the run went by model)."""
    place = {e.get("engine"): i for i, e in enumerate(engines or ())}
    return lambda r: (place.get(r.get("engine"), len(place)), int(r["idx"]))


class RunRows:
    """The rows one make_set job runs (``first <= idx < upto``) as the slice
    loop reads them, kept in prompt_set_rows: each status change is an UPDATE
    of its row, so a unit that comes back (quiet window, lost unit, restart)
    resumes from the table. GPU-wait requeues are counted in this unit only —
    the table has no column for them; a unit that comes back starts them at
    0 again (at most REQUEUE_MAX more per row and start).

    Model chips: a run of rows x models runs its range BY MODEL — every row
    of its first model, then the next, in ``run.engines`` order, never
    interleaved (one model load per model: the make-runtime rule "one model
    load per batch"); within a model, row order."""

    def __init__(self, run: dict, first: int, upto: int, *, db=None):
        self.run_id = run["id"]
        self._db = db
        self._range = (int(first), int(upto))
        self.slices = 0
        found = _db(db).fetchall(
            "SELECT idx, set_values, words, engine, state, make_job_id, asset_id, error"
            " FROM prompt_set_rows WHERE run_id = ? AND idx >= ? AND idx < ? ORDER BY idx",
            (self.run_id, int(first), int(upto)))
        self.runs: list[dict] = []
        for r in found:
            r = dict(r)
            if r["state"] not in STATUS_OF:
                continue
            item = item_of(run, idx=r["idx"], words=r["words"],
                           values=_loads(r["set_values"], {}), engine=r.get("engine"))
            self.runs.append({"idx": r["idx"], "item": item, "engine": r.get("engine"),
                              "status": STATUS_OF[r["state"]], "make_job": r["make_job_id"],
                              "requeues": 0,
                              "asset_ids": [r["asset_id"]] if r["asset_id"] else [],
                              "error": r["error"]})
        self.runs.sort(key=run_order(run.get("engines")))
        self._kept = {r["idx"]: self._key(r) for r in self.runs}

    @staticmethod
    def _key(r: dict) -> tuple:
        first_asset = (r.get("asset_ids") or [None])[0]
        return (STATE_OF[r["status"]], r.get("make_job"), first_asset, r.get("error"))

    def save(self) -> None:
        changed = [r for r in self.runs if self._key(r) != self._kept.get(r["idx"])]
        if not changed:
            return
        d = _db(self._db)
        now = _now()
        with d.transaction():
            for r in changed:
                state, make_job, asset, error = self._key(r)
                d.execute(
                    "UPDATE prompt_set_rows SET state = ?, make_job_id = ?, asset_id = ?,"
                    " error = ?, updated_at = ? WHERE run_id = ? AND idx = ?",
                    (state, make_job, asset, error, now, self.run_id, r["idx"]))
        for r in changed:
            self._kept[r["idx"]] = self._key(r)

    def refresh(self, line=None) -> list[str]:
        """What the owner changed in the table since this unit read it (owner
        2026-11-04): a row SKIPPED leaves the run — its Make job still in line
        is withdrawn (``line.withdraw``); one already being made finishes — and
        a failed row TRIED AGAIN is pending again. Log lines of what changed."""
        first, upto = self._range
        now = {r["idx"]: r["state"] for r in _db(self._db).fetchall(
            "SELECT idx, state FROM prompt_set_rows WHERE run_id = ? AND idx >= ? AND idx < ?",
            (self.run_id, first, upto))}
        out: list[str] = []
        keep: list[dict] = []
        for r in self.runs:
            state = now.get(r["idx"])
            if state in ("skipped", "cancelled") and r["status"] in (PENDING, SUBMITTED):
                withdrawn = r["status"] == PENDING or bool(
                    line is not None and r.get("make_job")
                    and getattr(line, "withdraw", None) and line.withdraw(r["make_job"]))
                if not withdrawn:
                    keep.append(r)              # already being made: it finishes
                    continue
                self._kept.pop(r["idx"], None)
                out.append(f"row {r['idx']}: skipped")
                continue
            if state == "pending" and r["status"] == FAILED:
                r.update(status=PENDING, requeues=0, error=None, make_job=None, asset_ids=[])
                r.pop("error_class", None)
                self._kept[r["idx"]] = self._key(r)      # the table says so already
                out.append(f"row {r['idx']}: tried again")
            keep.append(r)
        self.runs[:] = keep
        return out


__all__ = ["HOLD_LINE", "LINE_SAYS", "line_busy", "take_next", "wait_in_line",
           "FINISHED", "HOLD_ENDED", "HOLD_YOU", "OptionsUnavailable", "PAUSED", "PAUSED_SAYS",
           "PROPOSED", "RUNNING",
           "Refusal", "RunRows", "SETTLE_AFTER_S", "STATE_OF", "STATUS_OF",
           "agree", "all_runs", "begin", "engines_view", "find_proposed", "finish", "freeze",
           "get_run", "held_by_owner", "hold_of", "is_held", "item_of",
           "new_run", "pause_for_update", "pause_run", "pin_of", "quiet", "release", "remove_run",
           "resume_after_update", "resume_run", "unit_running", "HOLD_UPDATE",
           "retry_rows", "row_total", "rows_of", "set_job", "set_model_words", "set_prompt_step",
           "PROMPT_STEPS", "set_proposal",
           "set_state", "settle_runs", "skip_rows", "start_from", "stop_run",
           "translator_view"]
