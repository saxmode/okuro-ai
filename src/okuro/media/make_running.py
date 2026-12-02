# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Make's jobs, read back from the SERVER (owner requirement 2026-11-01,
#          memory 26763ccf; design report 092fe06a §5b J-B1..J-B3). ONE read
#          across Make's two job systems: the makes on Make's queue, read
#          from its store so an API restart or more than 20 requests loses
#          none (J-B4, MakeQueue.listed; one job per request; a make of
#          several models is ONE job)
#          and the Prompt Set list runs (their rows run in the make_set worker:
#          rows table + make_jobs, read by propose.run_view). Each job: its
#          Module, a short description, done / failed of total, one progress
#          figure, what it does now, its items (each with its own progress,
#          — where okuro has them — the words its model gets, and on a failed
#          item the reason okuro recorded, ``error``) and the time
#          left: the server's stored estimate and its basis minus what is
#          done, or unknown — never invented. A finished job comes back only
#          when it finished at or after ``done_since`` (the time of the page's
#          last visit, in the server's own clock from ``now``), so a finished
#          bar stays until the next visit to Make. Oldest first. A failed
#          make's item carries ``retry`` (owner 2026-11-03: recommended or
#          not, make.retry_offer); a retried one stands aside for its retry
#          (one bar: ``retry_of``); a GPU wait says what it waits for. The
#          takes of "More of this" with a count (``variant.group``) are ONE
#          job, each item with its own prompt step (writing / written). A make
#          with a count is ONE ITEM PER RESULT (owner 2026-11-17, _results_of):
#          each kept result done as its engine run returns it, the ones being
#          made producing, the rest waiting; ``job`` names the Make job.
#          Prompts stream (owner 2026-11-04): a list run's items say
#          "writing" for the ONE row it writes now ("checking" while an
#          isolation's check reads it — migration 246's prompt_step, the
#          pipeline's own word), "written" each as it
#          passed, "refused" for a row the check refused before it was made;
#          the bar counts "Prompts written k of N" (propose.stage_of, and the
#          running take's message for "More of this").
#          THE OWNER'S CONTROLS (owner decisions 2026-11-04): every job says
#          which apply now (``actions``: pause · resume · cancel · remove),
#          whether the owner paused it (``paused``) and, for a list run whose
#          job ended without finishing, why it is ``stopped`` (Resume or
#          Cancel); an item says whether it can be skipped (``skip``), a failed
#          list row carries Retry like a make. A removed job never comes back.
# index: running | make_jobs (makes -> jobs) | run_job (a list run -> a job)
#        | left_words (an estimate's basis in words) | row_offers
# AGENT_HEADER_END -->
"""GET /api/make/running — what runs in Make, and how long it still takes."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Callable, Optional

log = logging.getLogger(__name__)

ACTIVE_MAKE = ("waiting", "running")
ACTIVE_RUN = ("running", "paused")
#: a row of a list run that still has work ahead
ACTIVE_ROW = ("pending", "queued", "running")
#: how many of the newest runs one read looks at
RUNS_LOOK = 100
#: what the page says of a paused run (the make_set quiet window)
PAUSED_NOW = "Paused for the quiet hours"


def _when(value) -> Optional[datetime]:
    """A stored time — ``2026-11-01T17:42:48Z`` (Make) or ``2026-11-01
    17:42:48`` (runs), both UTC — as an aware datetime; None when absent or
    unreadable."""
    if not value:
        return None
    s = str(value).strip().replace("Z", "+00:00")
    if "T" not in s and " " in s:
        s = s.replace(" ", "T", 1)
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _iso(d: Optional[datetime]) -> Optional[str]:
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if d else None


def _shown(state: str, finished_at, active: tuple, since: Optional[datetime]) -> bool:
    if state in active:
        return True
    done = _when(finished_at)
    return since is not None and done is not None and done >= since


def _item_pct(state: str, pct) -> Optional[float]:
    """An item's own progress: made 100, running its percent (None = not
    said), still ahead 0, not made (failed / cancelled) None."""
    if state == "done":
        return 100.0
    if state == "running":
        return float(pct) if isinstance(pct, (int, float)) else None
    if state in ("waiting", "pending", "queued"):
        return 0.0
    return None


def _overall(items: list[dict]) -> float:
    """One figure for the job: finished items whole (made or not), the running
    one's percent, the rest nothing."""
    if not items:
        return 0.0
    got = 0.0
    for it in items:
        if it["state"] in ("done", "failed", "cancelled"):
            got += 1
        elif it["state"] == "running" and it["pct"] is not None:
            got += it["pct"] / 100
    return round(100 * got / len(items), 1)


def _counts(items: list[dict]) -> dict:
    return {"total": len(items),
            "done": sum(1 for it in items if it["state"] == "done"),
            "failed": sum(1 for it in items if it["state"] == "failed"),
            "cancelled": sum(1 for it in items if it["state"] == "cancelled")}


def _why(state: str, error) -> Optional[str]:
    """Why an item could not be made, as okuro recorded it — only on a failed
    item, never paraphrased (the page shows it in the item's info bubble)."""
    if state != "failed" or not isinstance(error, str) or not error.strip():
        return None
    return error.strip()


def _differs(model_words, words) -> Optional[str]:
    if not isinstance(model_words, str) or not model_words.strip():
        return None
    return None if model_words.strip() == (words or "").strip() else model_words


def left_words(est: dict) -> str:
    """The basis of a make's estimate (:func:`okuro.media.make.estimate`) in
    the words a list run's estimate uses (prompt_sets.propose.estimate)."""
    from okuro.media.make import counted

    if est.get("basis") == "past" and est.get("n"):
        return f"from your last {counted(int(est['n']), 'run')} of this model"
    if est.get("basis") == "test":
        return "from this model's own test"
    return "from this model's measured speed"


UNKNOWN = {"seconds": None, "basis": None}


# --- the makes on Make's queue ---------------------------------------------------------

def _make_left(jobs: list[dict], estimate: Callable[[dict], Optional[dict]],
               now: datetime) -> Optional[dict]:
    """The time a make still takes: each waiting or running request's measured
    estimate, a running one less its percent (or less the time it has run,
    when it says no percent). Unknown when any of them was never measured.
    None when nothing is left."""
    active = [j for j in jobs if j["state"] in ACTIVE_MAKE]
    if not active:
        return None
    seconds, bases = 0.0, set()
    for j in active:
        est = estimate(j)
        if not est or not est.get("seconds"):
            return dict(UNKNOWN)
        sec = float(est["seconds"])
        if j["state"] == "running":
            if isinstance(j.get("pct"), (int, float)):
                sec *= 1 - float(j["pct"]) / 100
            else:
                began = _when(j.get("started_at"))
                if began is not None:
                    sec = max(0.0, sec - (now - began).total_seconds())
        seconds += sec
        bases.add(left_words(est))
    basis = bases.pop() if len(bases) == 1 else "from your past runs of each model"
    return {"seconds": round(seconds, 1), "basis": basis}


def _make_now(jobs: list[dict], *, paused: bool = False) -> Optional[str]:
    run = next((j for j in jobs if j["state"] == "running"), None)
    if paused:
        waiting = sum(1 for j in jobs if j["state"] == "waiting")
        if run is not None and int((run.get("settings") or {}).get("count") or 1) > 1:
            return "Pausing — the take being made finishes, then the rest waits for Resume"
        if run is not None:
            return f"Pausing — the one being made finishes, {waiting} wait"
        return f"Paused by you · {waiting} waiting"
    if run is not None:
        bits = [run.get("message") or "Making"]
        if isinstance(run.get("pct"), (int, float)):
            bits.append(f"{int(run['pct'])} %")
        return " · ".join(bits)
    wait = next((j for j in jobs if j["state"] == "waiting"), None)
    if wait is not None:
        if wait.get("gpu_wait"):
            # a GPU wait is a queue state (owner 2026-11-03): say what it waits for
            return (wait["gpu_wait"].get("says") or wait.get("message")
                    or "Waiting for GPU room")
        return f"In line · {wait['ahead']} ahead" if wait.get("ahead") else "In line"
    return None


def _state_of(states: list[str], *, active: tuple) -> str:
    if "running" in states:
        return "running"
    for s in active:
        if s in states:
            return s
    if "done" in states:
        return "done"
    if "failed" in states:
        return "failed"
    return states[0] if states else "done"


def make_jobs(listed: list[dict], *, names: dict, estimate: Callable[[dict], Optional[dict]],
              since: Optional[datetime], now: datetime, checks: bool = False) -> list[dict]:
    """The queue's requests as jobs: one per request, a make of several models
    (``compare.group``) as ONE job with one item per model, in its order.
    Test runs and Prompt Set rows are left out — a test is no one's make, and a
    row belongs to its list run's job."""
    from okuro.media.make import SET_MODE, TEST_MODE

    groups: dict[str, list[dict]] = {}
    order: list[str] = []
    for j in listed:
        if j.get("mode") in (TEST_MODE, SET_MODE):
            continue
        if j.get("retried_by") or j.get("removed"):
            continue            # tried again: its retry stands in its place; removed: gone
        key = (f"compare:{j['compare']['group']}" if j.get("compare")
               # "More of this" with a count: its takes are ONE job
               else f"more:{j['variant']['group']}" if (j.get("variant") or {}).get("group")
               else f"make:{j.get('retry_of') or j['id']}")
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(j)
    out = []
    for key in order:
        js = sorted(groups[key], key=lambda j: ((j.get("compare") or {}).get("index")
                                                or (j.get("variant") or {}).get("index") or 0))
        takes = key.startswith("more:")
        if not any(_shown(j["state"], j.get("finished_at"), ACTIVE_MAKE, since) for j in js):
            continue
        first = js[0]
        items = []
        for j in js:
            for it in _results_of(j, takes=takes, several=len(js) > 1):
                items.append({**it, "n": len(items) + 1})
        states = [j["state"] for j in js]
        started = min((_when(j.get("created_at")) for j in js if _when(j.get("created_at"))),
                      default=None)
        ends = [_when(j.get("finished_at")) for j in js]
        state = _state_of(states, active=ACTIVE_MAKE)
        waiting = [j for j in js if j["state"] == "waiting"]
        # a running count job: Pause holds it between takes (owner 2026-11-04)
        counting = [j for j in js if j["state"] == "running"
                    and int((j.get("settings") or {}).get("count") or 1) > 1]
        held = waiting + counting
        # paused by the owner: every take still in line is held (a running one finishes)
        paused = bool(held) and all(j.get("paused") for j in held)
        out.append({
            "key": key, "kind": "make", "module": first["ability"],
            "module_name": names.get(first["ability"]) or first["ability"],
            "description": first.get("words") or "",
            **_counts(items), "state": state, "pct": _overall(items),
            "now": _make_now(js, paused=paused),
            "time_left": (None if paused and "running" not in states
                          else _make_left(js, estimate, now)),
            "started_at": _iso(started),
            "finished_at": None if state in ACTIVE_MAKE or None in ends else _iso(max(ends)),
            "items": items, "job_ids": [j["id"] for j in js if j["state"] in ACTIVE_MAKE],
            "compare": (first.get("compare") or {}).get("group"), "run": None,
            # "More of this" takes write ahead through the same pipeline
            "checks": checks and takes,
            "paused": paused, "stopped": None,
            "actions": _make_actions(state, held),
        })
    return out


def _asked(j: dict) -> int:
    """How many results a make asked for: its count (Draw's pictures, any
    kind's count), else one."""
    try:
        return max(1, int((j.get("settings") or {}).get("count") or 1))
    except (TypeError, ValueError):
        return 1


def _results_of(j: dict, *, takes: bool, several: bool) -> list[dict]:
    """A make's items — ONE PER RESULT it asked for (owner 2026-11-17: "8
    images = 8 thumbnails, each with its status"), each with its own stage:
    a kept result is done and shows itself AS it is made (module_runner keeps
    each engine run's results at once); the results the engine run makes now
    (``making``) are producing; the rest wait — or, once the make ended, are
    the ones it could not make (failed) or that were stopped (cancelled). A
    finished make lists what it kept: the rest of a paused count waits as its
    own job in the same bar. ``key`` is unique per item (the job id itself
    when it asked for one result); ``job`` is the Make job the item's
    controls act on (Retry, Skip, Remove) — Retry sits only on the job's
    first item that could not be made, so one job is never retried twice."""
    state = j["state"]
    ids = [a for a in (j.get("asset_ids") or []) if a]
    asked = _asked(j)
    if j.get("served") == "made" or state == "done":
        total = max(1, len(ids))
    else:
        total = max(asked, len(ids))
    making = max(1, int(j.get("making") or 1)) if state == "running" else 0
    times = {k: _iso(_when(j.get(f))) for k, f in
             (("queued", "created_at"), ("started", "started_at"),
              ("finished", "finished_at")) if _when(j.get(f))}
    out = []
    for i in range(total):
        if i < len(ids):
            st = "done"
        elif state == "running":
            st = "running" if i < len(ids) + making else "waiting"
        elif state == "done":
            st = "done"         # a made result with no kept id (an older row)
        else:
            st = state          # waiting · failed · cancelled: the rest is
        lead = i == min(len(ids), total - 1) if st != "done" else i == 0
        out.append({
            "key": j["id"] if total == 1 else f"{j['id']}/{i + 1}", "job": j["id"],
            "words": j.get("words") or "",
            "model_words": _differs(j.get("model_words"), j.get("words")),
            "model": (j.get("pick") or {}).get("name"), "state": st,
            "pct": _item_pct(st, j.get("pct")),
            "message": j.get("message"),
            "asset_id": ids[i] if i < len(ids) else None,
            # why it could not be made: every failed item of the job says it
            "error": _why(st, j.get("error")),
            # a make writes its prompt inside its own run: no separate step —
            # but the takes of "More of this" write theirs first, like a list run
            "prompt": ((j.get("prompt") or ("writing" if state == "running" else None))
                       if takes else None),
            # Retry (owner 2026-11-03): on a failed item, recommended or not —
            # once per job, its first item that could not be made
            "retry": j.get("retry") if st == "failed" and lead else None,
            "gpu_wait": (j.get("gpu_wait") or {}).get("says") if st == "waiting" else None,
            # Skip (owner 2026-11-04): a take still in line, in a job of
            # several — a whole take, so only where the take is ONE item
            "skip": st == "waiting" and several and total == 1,
            "paused": bool(j.get("paused")) and state in ACTIVE_MAKE and st != "done",
            "times": times,
        })
    return out


def _make_actions(state: str, held: list[dict]) -> list[str]:
    """What the owner can do with a make's bar now (owner 2026-11-04):
    ``held`` = the jobs Pause can hold (still in line, or a count job between
    its takes)."""
    if state not in ACTIVE_MAKE:
        return ["remove"]
    out = []
    if any(not j.get("paused") for j in held):
        out.append("pause")
    if any(j.get("paused") for j in held):
        out.append("resume")
    return out + ["cancel"]


# --- a Prompt Set list run -------------------------------------------------------------

def _described(prompt: dict) -> str:
    """The run's Prompt in one line, each set as {its name}."""
    names = {s.get("id"): s.get("name") or "set" for s in prompt.get("sets") or []}
    bits = []
    for seg in prompt.get("segments") or []:
        if seg.get("text") is not None:
            bits.append(str(seg["text"]))
        elif seg.get("set") is not None:
            bits.append("{" + str(names.get(seg["set"]) or "set") + "}")
    return "".join(bits).strip()


def _per_row(view: dict) -> Optional[float]:
    """Seconds per row of the range the owner said yes to last: the stored
    estimate of that yes (estimate_s covers exactly its rows — the proposal's
    first..upto) over its row count. None when it was never measured."""
    from okuro.media.prompt_sets.propose import parse_token

    est = view.get("estimate_s")
    if not isinstance(est, (int, float)) or est <= 0:
        return None
    try:
        _run, first, upto, _sha = parse_token(str(view.get("proposal") or ""))
        span = upto - first
    except Exception:  # noqa: BLE001 — no readable range: every row asked
        span = int(view.get("count") or 0)
    return float(est) / span if span > 0 else None


def row_offers(view: dict, db) -> dict:
    """Retry's offer per failed row's Make job ({make job id: offer}) — the
    same offer a failed make carries (make.offer_of: recommended unless the
    failure is permanent). A row with no Make job (never submitted) or an
    unreadable one is offered, recommended."""
    from okuro.media.make import offer_of

    ids = sorted({r["make_job_id"] for r in view.get("rows") or []
                  if r.get("asked") and r["state"] == "failed" and r.get("make_job_id")})
    if not ids:
        return {}
    try:
        got = db.fetchall("SELECT id, data FROM make_jobs WHERE id IN ("
                          + ",".join("?" * len(ids)) + ")", tuple(ids))
    except Exception:  # noqa: BLE001 — no job table: offered, recommended
        return {}
    out = {}
    for row in got:
        try:
            data = json.loads(row["data"] or "{}")
        except (TypeError, ValueError):
            data = {}
        out[row["id"]] = offer_of(data.get("error_class"), data.get("error_cause"))
    return out


def row_times(view: dict, db) -> dict:
    """{make job id: {"queued", "started", "finished"}} — when each asked
    row's picture went in line, began and ended (its Make job's own times),
    for the square's details (owner 2026-11-06). Unreadable: {}."""
    ids = sorted({r["make_job_id"] for r in view.get("rows") or []
                  if r.get("asked") and r.get("make_job_id")})
    if not ids:
        return {}
    try:
        got = db.fetchall("SELECT id, data FROM make_jobs WHERE id IN ("
                          + ",".join("?" * len(ids)) + ")", tuple(ids))
    except Exception:  # noqa: BLE001 — no job table: no picture times
        return {}
    out = {}
    for row in got:
        try:
            data = json.loads(row["data"] or "{}")
        except (TypeError, ValueError):
            data = {}
        out[row["id"]] = {k: _iso(_when(data.get(f))) for k, f in
                          (("queued", "created_at"), ("started", "started_at"),
                           ("finished", "finished_at")) if _when(data.get(f))}
    return out


#: the prompt steps a square's details name, in the order a row passes them
PROMPT_TIMES = ("writing", "written", "checking", "kept")


def _times_of(r: dict, picture: dict) -> dict:
    """One row's times: its prompt steps (migration 247), then its picture."""
    got = r.get("prompt_times") if isinstance(r.get("prompt_times"), dict) else {}
    out = {k: got[k] for k in PROMPT_TIMES if isinstance(got.get(k), str)}
    out.update(picture or {})
    return out


def run_job(view: dict, *, names: dict, made_words: dict,
            offers: Optional[dict] = None, checks: bool = False,
            times: Optional[dict] = None, waits: Optional[dict] = None) -> dict:
    """One list run (:func:`okuro.media.prompt_sets.propose.run_view`) as a job:
    the rows the owner said yes to are its items. ``checks``: the run checks
    every prompt before it is kept (inside an isolation) — a kept prompt then
    says "passed", else "written". ``waits`` (:func:`models_loading`): a run
    whose job waits for a model to load says so on the row it writes — it
    WAITS, it does not write yet."""
    from okuro.media.make import offer_of
    from okuro.media.prompt_sets.propose import writing_row
    from okuro.media.prompt_sets.run import (FINISHED, HOLD_ENDED, HOLD_LINE, HOLD_UPDATE,
                                             HOLD_YOU, PROMPT_STEPS)
    from okuro.media.prompts_ahead import refused_ahead

    models = {e.get("engine"): e.get("name") for e in view.get("engines") or []}
    rows = [r for r in view.get("rows") or [] if r.get("asked")]
    hold = view.get("hold") if isinstance(view.get("hold"), dict) else None
    finished = view["state"] in FINISHED
    # the run writes every prompt first (owner decision A), one row after the
    # other, each kept the moment it passed (owner 2026-11-04): the row being
    # written now — no other — says so
    writes = view["state"] == "running" and not hold
    # the step the run's prompt pipeline says per row (migration 246) — only
    # while the run writes; a step left by an ended job says nothing
    steps = {r["idx"]: r.get("prompt_step") for r in rows
             if writes and r["state"] == "pending" and r.get("prompt_step") in PROMPT_STEPS}
    # the row being written, guessed (the first without words) only when the
    # pipeline tells no row's step — a job from before migration 246; a guess
    # next to the told step showed a second "writing" square elsewhere
    now_writing = writing_row(rows) if writes and not steps else None
    # the job waits for a model to load (the writer, its judge): the row it
    # writes says that, never "writing prompt" (owner 2026-11-22)
    loading = (waits or {}).get(str(view.get("job_id") or "")) if writes else None
    items = []
    for r in rows:
        live = r.get("live") or {}
        model_words = r.get("model_words") or made_words.get(r.get("asset_id"))
        step = steps.get(r["idx"])
        # owner 2026-11-06: writing prompt → prompt ready ("written") →
        # checking → checks pass ("passed") → producing → its picture
        prompt = ("refused" if r["state"] == "failed" and refused_ahead(r.get("error")) else
                  ("passed" if checks else "written") if model_words else
                  step if step else
                  "writing" if now_writing is not None and r["idx"] == now_writing["idx"]
                  else None)
        waits_load = bool(loading) and prompt in ("writing", "checking")
        if waits_load:
            prompt = None
        items.append({
            "key": f"{view['id']}:{r['idx']}", "n": int(r.get("n") or r["idx"] + 1),
            "words": r.get("words") or "",
            "model_words": _differs(model_words, r.get("words")),
            "model": models.get(r.get("engine")), "state": r["state"],
            "pct": _item_pct(r["state"], live.get("pct")),
            "message": live.get("message") or (r.get("error") if r["state"] == "failed" else None),
            "asset_id": r.get("asset_id"), "prompt": prompt,
            "error": _why(r["state"], r.get("error")),
            # when it passed each step (owner 2026-11-06: the square's details)
            "times": _times_of(r, (times or {}).get(r.get("make_job_id"))),
            "gpu_wait": loading if waits_load else live.get("gpu_wait"),
            # the owner's controls (2026-11-04): skip a row still to make, retry a
            # failed one — by its row (``row``: the run's idx)
            "row": int(r["idx"]),
            "skip": not finished and r["state"] in ("pending", "queued"),
            "retry": ((offers or {}).get(r.get("make_job_id"))
                      or offer_of(None, None)) if r["state"] == "failed"
            and view["state"] != "cancelled" else None,
        })
    per = _per_row(view)
    ahead = [it for it in items if it["state"] in ACTIVE_ROW]
    if view["state"] not in ACTIVE_RUN or not ahead or hold:
        left = None
    elif per is None or not view.get("estimate_basis"):
        left = dict(UNKNOWN)
    else:
        left = {"seconds": round(sum(per * (1 - (it["pct"] or 0) / 100) for it in ahead), 1),
                "basis": view["estimate_basis"]}
    by = (hold or {}).get("by")
    if by == HOLD_ENDED:
        now = f"Stopped — {hold.get('says') or 'its job ended'} · Resume or Cancel"
    elif by == HOLD_LINE:
        now = f"{hold.get('says') or 'Waits for the list run before it'} · {len(ahead)} to make"
    elif by in (HOLD_YOU, HOLD_UPDATE):
        busy = any(it["state"] == "running" for it in items)
        why = "for an update — it goes on after the restart" if by == HOLD_UPDATE else "by you"
        now = (f"Pausing {why.split(' — ')[0]} — the one being made finishes, "
               f"{len(ahead) - 1} wait" if busy
               else f"Paused {why} · {len(ahead)} still to make")
    else:
        now = view.get("stage") or (PAUSED_NOW if view["state"] == "paused" else None)
    actions = []
    if not finished:
        # a run waiting in line: Pause keeps it from starting on its own
        actions += ["resume"] if hold and by != HOLD_LINE else ["pause"]
        actions.append("cancel")
    else:
        actions.append("remove")
    return {
        "key": f"run:{view['id']}", "kind": "list", "module": view.get("module"),
        "module_name": names.get(view.get("module")) or view.get("module"),
        "description": _described(view.get("prompt") or {}) or (rows[0]["words"] if rows else ""),
        **_counts(items), "state": view["state"], "pct": _overall(items), "now": now,
        "time_left": left,
        "started_at": _iso(_when(view.get("confirmed_at") or view.get("created_at"))),
        "finished_at": _iso(_when(view.get("finished_at"))) if view["state"] not in ACTIVE_RUN
        else None,
        "items": items, "job_ids": [], "compare": None, "run": view["id"],
        "checks": checks,
        "paused": by in (HOLD_YOU, HOLD_UPDATE),
        "stopped": (hold.get("says") or "its job ended") if by == HOLD_ENDED else None,
        "actions": actions,
    }


#: an ask counts for a load that began at most this long after it (the gateway
#: notes the ask on arrival, the engine books its lease a moment later)
ASK_BEFORE_LOAD_S = 30.0


def _loading_leases(db_path=None) -> list[dict]:
    """The models whose GPU lease is still LOADING (``lease_meta.phase``) —
    read-only from okuro's GPU ledger; [] when it cannot be read."""
    import sqlite3

    from okuro.inference.broker import _default_db_path

    path = db_path or _default_db_path()
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
        try:
            return [{"model": r[0], "gpu": r[1], "since": float(r[2] or 0)} for r in con.execute(
                "SELECT l.model_id, l.gpu_index, MIN(l.created_at) FROM leases l JOIN lease_meta m "
                "ON m.lease_id=l.lease_id WHERE l.state='active' AND m.phase='loading' "
                "GROUP BY m.group_id").fetchall()]
        finally:
            con.close()
    except sqlite3.Error as exc:
        log.debug("running: loading leases not read: %s", exc)
        return []


def _gateway_callers() -> dict:
    """Who asked each language model lately (okuro's model gateway records it:
    ``{model: [{at, job?, ...}]}``); {} when the gateway does not answer."""
    import urllib.request

    from okuro.system.port_registry import local_gateway_port

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{local_gateway_port()}/okuro/callers",
                                    timeout=1.0) as r:
            return json.loads(r.read()).get("callers") or {}
    except Exception as exc:  # noqa: BLE001 — an older gateway: nobody is named
        log.debug("running: gateway callers not read: %s", exc)
        return {}


def models_loading(*, at: Optional[float] = None, leases: Optional[list] = None,
                   callers: Optional[dict] = None) -> dict[str, str]:
    """``{okuro job id: what it waits for}`` — a job that asked a language
    model which is still LOADING waits for that load, not for its own work
    (owner 2026-11-22: the writer loaded 2 min 8 s while the row said
    "writing prompt" and the GPU page "ready"). Read from the GPU ledger (the
    lease's phase) and the gateway's record of who asked; best effort."""
    import time as _t

    at = float(at if at is not None else _t.time())
    leases = _loading_leases() if leases is None else leases
    if not leases:
        return {}
    callers = _gateway_callers() if callers is None else callers
    from okuro.ai_models.model_names import humanize

    out: dict[str, str] = {}
    for ln in leases:
        asked = [c for c in callers.get(ln["model"]) or []
                 if c.get("job") and float(c.get("at") or 0) >= ln["since"] - ASK_BEFORE_LOAD_S]
        try:
            name = humanize(ln["model"]) or ln["model"]
        except Exception:  # noqa: BLE001 — the id itself, never nothing
            name = ln["model"]
        for c in asked:
            out.setdefault(str(c["job"]), f"{name} is loading ({max(0, round(at - ln['since']))} s so far)")
    return out


# --- the one read ----------------------------------------------------------------------

def running(*, done_since: Optional[str] = None, queue=None, amap: Optional[dict] = None,
            db=None, now: Optional[datetime] = None) -> dict:
    """``{"now", "jobs"}`` — every job that waits or runs in Make, plus those
    that finished at or after ``done_since``, oldest first. ``now`` is the
    server's clock: the page keeps the last one it saw as its next
    ``done_since``."""
    from okuro.media import make
    from okuro.media.made import model_words_of
    from okuro.media.prompt_sets import propose as P
    from okuro.media.prompt_sets import run as RUNS

    now = now or datetime.now(timezone.utc)
    since = _when(done_since)
    q = queue or make.QUEUE
    # J-B4: the store's view — an API restart or more than the newest 20
    # requests loses no job (MakeQueue.listed)
    listed = q.listed(since=since.timestamp() if since is not None else None)
    d = RUNS._db(db)
    try:
        runs = [r for r in RUNS.all_runs(db=d, limit=RUNS_LOOK)
                if not r.get("removed_at")
                and _shown(r["state"], r.get("finished_at"), ACTIVE_RUN, since)]
    except Exception as exc:  # noqa: BLE001 — no run store here: the makes still show
        log.debug("running: list runs not read: %s", exc)
        runs = []
    keep = [j for j in listed if j.get("mode") not in (make.TEST_MODE, make.SET_MODE)
            and _shown(j["state"], j.get("finished_at"), ACTIVE_MAKE, since)]
    if not keep and not runs:
        return {"now": _iso(now), "jobs": []}
    if amap is None:
        from okuro.ai_models.abilities import ability_map

        amap = ability_map()
    names = {row.get("id"): row.get("name") for row in amap.get("abilities") or []}
    memo: dict = {}

    def estimate(j: dict) -> Optional[dict]:
        job = q.get(j["id"])
        engine = getattr(job, "engine", None) or (j.get("pick") or {}).get("model")
        key = (j["ability"], j["quality"], engine, json.dumps(j.get("settings") or {},
                                                               sort_keys=True, default=str),
               j.get("words") or "")
        if key not in memo:
            try:
                memo[key] = make.estimate(j["ability"], j["quality"], amap=amap,
                                          settings=j.get("settings"), words=j.get("words") or "",
                                          engine=engine)
            except Exception as exc:  # noqa: BLE001 — unknown, never invented
                log.debug("running: no estimate for %s: %s", j["id"], exc)
                memo[key] = None
        return memo[key]

    # inside an isolation every prompt written ahead is checked before it is
    # kept (jobs/make_set, make._write_ahead): the squares show the check
    from okuro.extensions.isolation import active as isolated

    checks = isolated()
    jobs = make_jobs(listed, names=names, estimate=estimate, since=since, now=now,
                     checks=checks)
    # a running list run's job that waits for a model to load (read once)
    waits = models_loading() if any(r["state"] == "running" for r in runs) else {}
    for r in runs:
        try:
            view = P.run_view(r["id"], db=d)
        except P.Refused:
            continue
        done = {row["asset_id"]: row.get("words") for row in view["rows"]
                if row.get("asked") and row.get("asset_id") and not row.get("model_words")}
        try:
            made_words = model_words_of(done, db=d) if done else {}
        except Exception as exc:  # noqa: BLE001 — the info button only misses them
            log.debug("running: model words of run %s not read: %s", r["id"], exc)
            made_words = {}
        jobs.append(run_job(view, names=names, made_words=made_words,
                            offers=row_offers(view, d), checks=checks,
                            times=row_times(view, d), waits=waits))
    jobs.sort(key=lambda j: (j["started_at"] or "", j["key"]))
    return {"now": _iso(now), "jobs": jobs}


__all__ = ["ACTIVE_MAKE", "ACTIVE_RUN", "ASK_BEFORE_LOAD_S", "PAUSED_NOW", "PROMPT_TIMES",
           "left_words", "make_jobs", "models_loading", "row_offers", "row_times", "run_job",
           "running"]
