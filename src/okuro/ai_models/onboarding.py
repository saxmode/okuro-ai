# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The onboarding request consumer (okuro-produce O8). A "Try it"
#          writes a queued row to model_onboarding_requests (judgement.decide);
#          this module turns the oldest queued row into ONE onboarding task
#          bound to the request (Task.onboarding_request_id): a PRODUCE kind
#          runs the drawn v3 workflow (WP A1: fit -> one agent loop -> okuro's
#          test -> the owner's verdict; ai_models.onboarding_prompt_v3 as its
#          context); a served kind keeps the planned task (Onboarding v2 P4,
#          ai_models.onboarding_prompt). It mirrors that task's
#          life back onto the row: researching → testing → waiting (an owner
#          gate) → done (outcome live | rejected | stopped) | failed |
#          cancelled. One run at a time; never two tasks for one request.
#          Driven by the orchestrator API's job-watch loop (api/main.py).
# index:
#   STAGES | ACTIVE | CLOSED | OUTCOMES
#   def run_state            (task -> (status, outcome, note))
#   def _served_activated    (a served kind's bundle this run activated -> usable)
#   def outcome_of           (finished task -> live | rejected | stopped)
#   def try_holds            (does what a Try brought still stand: run going or live)
#   def _missing_task_note   (no task.yaml: "never started" only without any trace)
#   def ended_by             (the fit ended the run: its reason)
#   def run_options          (request row -> the planned task's RunOptions: binding,
#                             Try permission, run policy, gates)
#   def is_produce | def is_served | def run_options_v3 | def ensure_workflow
#                            (every Try starts a drawn v3 workflow: produce or served)
#   def _permission_of       (request row -> the Try's pre-consent or None)
#   def consume_once         (one pass: settle runs, then maybe start one)
#   def on_request_created | def notify_request_created  (wake the consumer now)
# AGENT_HEADER_END -->
"""Onboarding request consumer.

Before O8 the request table had a writer (``judgement._create_request``) and
two readers (``okuro models requests``, ``GET …/onboarding-requests``) and no
consumer: a Try stayed ``queued`` forever.

**The closed set is judgement's.** ``judgement._open_request`` treats
``done / cancelled / failed`` as closed and everything else as open — an open
request blocks a new Try for the same model. So every END of a run lands on
one of those three; *how* it ended (live / rejected / stopped) is the separate
``outcome`` column, never a status. A ``live`` or ``rejected`` status would
keep the model blocked forever.

**Never two tasks for one request.** The task id is generated first and
stamped on the row by a compare-and-set (``status='queued' AND task_id IS
NULL``) BEFORE the engine is spawned. A watcher restart sees ``researching``
+ a task id and only follows it; a crash between stamp and spawn surfaces as
a task that never appears and fails after ``START_GRACE_S``.

**One at a time.** The next queued request starts only when no request is
``researching`` or ``testing`` — a run parked on the owner (``waiting``) does
not hold the queue.

**A Try made inside an isolation runs as a normal onboarding** (owner
2026-11-01, cloud agents); its request records the isolation (``isolation``)
and only its test results land inside it (orchestrator/job_step.py) — the test
job runs by normal rules and writes its outputs into the isolation's store,
locked or not (jobs/work OUTPUTS_ONLY). okuro's test inputs are normal
content for every Try (ai_models/testset_content.py).

**A planned task, not a drawn flow (P4).** The retired drawn flow keyed its
start on a workflow being installed; a missing row left every Try queued
with one log line (critic 1e01eef0, W3). The run is now a normal planned
task: its description is the onboarding prompt, its binding is the request
id, and nothing has to be installed for it to start.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger("okuro.ai_models.onboarding")

#: Statuses of a request whose task is alive, in run order.
STAGES = ("researching", "testing", "waiting")
#: A request in one of these holds the queue (the owner is not being waited on).
ACTIVE = ("researching", "testing")
#: MUST equal judgement._open_request's closed set (pinned by a test).
CLOSED = ("done", "cancelled", "failed")
#: How a ``done`` run ended.
OUTCOMES = ("live", "rejected", "stopped")
#: A stamped request whose task.yaml has not appeared after this long failed
#: to start (the engine died before create_task, or a crash between the stamp
#: and the spawn).
START_GRACE_S = float(os.environ.get("OKURO_ONBOARDING_START_GRACE_S", "900") or 900)

# --- wake on a new request ----------------------------------------------------
#
# The consumer rides the API's job-watch loop (every OKURO_JOB_WATCH_EVERY_S,
# 20 s), so a Try used to wait up to 20 s before anything started — measured
# 2026-10-04 (memory 7524192d). Every writer of a queued row calls
# ``notify_request_created``; the API loop listens and runs a pass at once.
# The poll stays: a request written by another process (CLI, MCP) has no
# listener here and is picked up by the next tick.
_listeners: list[Callable[[str], None]] = []


def on_request_created(fn: Callable[[str], None]) -> Callable[[], None]:
    """Call ``fn(request_id)`` whenever a queued request is written in this
    process. Returns the unsubscribe."""
    _listeners.append(fn)

    def _off() -> None:
        with contextlib.suppress(ValueError):
            _listeners.remove(fn)

    return _off


def notify_request_created(request_id: str) -> None:
    """A queued request now exists — wake the consumer. Never raises: a
    listener's failure leaves the request to the next poll."""
    for fn in list(_listeners):
        try:
            fn(request_id)
        except Exception as exc:  # noqa: BLE001
            logger.debug("onboarding wake listener failed: %r", exc)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")       # same shape as datetime('now')


def _parse(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# --- task -> request state ------------------------------------------------------

def _went_live(task) -> bool:
    """A resolved gate whose chosen option made a Recipe live (O7 keep)."""
    for adr in getattr(task, "adrs", None) or []:
        sel = adr.get("selected_option_id")
        for opt in adr.get("options") or []:
            if opt.get("id") == sel and opt.get("sets_recipe_live"):
                return True
    return False


def _stopped(task) -> bool:
    try:
        from okuro.orchestrator.gate_effects import stopped_by_owner

        return stopped_by_owner(task) is not None
    except Exception:  # noqa: BLE001 — same rule, without the import
        return any(a.get("effect") == "stop" for a in getattr(task, "adrs", None) or [])


def _served_activated(task) -> bool:
    """A kind okuro serves itself (path A of the onboarding prompt: an LLM,
    a VLM) ends usable with no Recipe and no go-live question: a bundle a
    pull of this run made carries an ``activated`` stamp from okuro's own
    qualifier. Read from what the run did — each done pull step's job result
    names its bundles (``jobs.pull.bundles_of``) — and from the bundle's own
    manifest; capabilities come from the registered qualifiers, never from
    a model name. Measured 2026-10-15: the text-model Try of task-20261015-105032
    was activated at 09:40:56Z and recorded ``rejected``, because only a
    make-live answer counted as usable."""
    try:
        from okuro.ai_models.bundle import activation_state_of, bundles_root, load_bundle
        from okuro.inference.qualifiers import served_capabilities
        from okuro.jobs.pull import bundles_of

        served = set(served_capabilities())
        root = Path(bundles_root())
    except Exception as exc:  # noqa: BLE001 — no store, no qualifiers: nothing served
        logger.debug("onboarding: served check unavailable: %r", exc)
        return False
    for ph in getattr(task, "phases", None) or []:
        for st in getattr(ph, "subtasks", None) or []:
            run = getattr(st, "job_run", None) or {}
            kind = run.get("kind")
            if (st.status != "done" or kind not in ("pull", "onboarding_activation")
                    or not run.get("result_path")):
                continue
            try:
                result = json.loads(Path(run["result_path"]).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            # the served workflow's test step names what okuro activated
            ids = (list(result.get("activated") or []) if kind == "onboarding_activation"
                   else bundles_of(result))
            for bid in ids:
                b = load_bundle(root / bid)
                if (b is not None and b.capability in served
                        and activation_state_of(b.qualification) == "activated"):
                    return True
    return False


def outcome_of(task) -> str:
    """The run's final decision: ``stopped`` (an owner stop, O7 effect)
    beats ``live`` — a keep that set a Recipe live, or a kind okuro serves
    itself whose bundle this run activated; anything else that ran to the end
    is ``rejected`` — nothing was kept."""
    if _stopped(task):
        return "stopped"
    if _went_live(task) or _served_activated(task):
        return "live"
    return "rejected"


def _testing(task) -> bool:
    for ph in getattr(task, "phases", None) or []:
        for st in getattr(ph, "subtasks", None) or []:
            job = getattr(st, "job", None) or {}
            if job.get("kind") == "test_batch" and st.status in ("running", "waiting_job"):
                return True
    return False


def ended_by(task) -> Optional[str]:
    """The reason a machine step ended the run early (``job_step.end_run``:
    the v3 fit found the model does not fit), or None."""
    for ph in getattr(task, "phases", None) or []:
        for st in getattr(ph, "subtasks", None) or []:
            reason = (getattr(st, "job_run", None) or {}).get("end_run")
            if reason:
                return str(reason)
    return None


def run_state(task, current: str) -> tuple[str, Optional[str], Optional[str]]:
    """``(status, outcome, note)`` for a request whose task is ``task``.

    ``current`` is returned unchanged when the task says nothing new (an
    engine crash that the daemon resumes is not an end)."""
    ts = getattr(task, "status", "") or ""
    halt = getattr(task, "halt_reason", "") or ""
    if ts == "done":
        ended = ended_by(task)
        if ended:
            # the fit ended the run honestly: no version, no owner verdict;
            # the reason (fit feedback) is the request's note
            return "failed", None, ended
        return "done", outcome_of(task), None
    if ts == "stopped":
        # B4 — the orchestrator's own end for an owner stop and a cancel.
        if halt == "cancelled":
            return "cancelled", None, "the onboarding task was cancelled"
        return "done", "stopped", None
    if ts == "completed_partial":
        out = outcome_of(task)
        if out in ("live", "stopped"):
            return "done", out, None
        return "failed", None, "the onboarding run ended with steps that failed"
    if ts == "failed":
        return "failed", None, halt or "the onboarding task failed"
    if ts == "cancelled":
        return "cancelled", None, halt or None
    if ts == "halted":
        if halt == "cancelled":
            return "cancelled", None, "the onboarding task was cancelled"
        try:
            from okuro.orchestrator.state import CRASH_HALT_REASON
        except Exception:  # noqa: BLE001
            CRASH_HALT_REASON = "engine_crash"
        if halt == CRASH_HALT_REASON:
            return current, None, None           # resumed automatically
        return "failed", None, halt or "the onboarding task was halted"
    from okuro.orchestrator.state import waiting_on

    if waiting_on(getattr(task, "awaiting", None)) == "user":
        return "waiting", None, None
    if _testing(task):
        return "testing", None, None
    return "researching", None, None


# --- request -> start ---------------------------------------------------------------

def try_holds(request_id: str, *, db=None) -> tuple[Optional[str], str]:
    """``(task_id, why_not)`` — does what the Try of ``request_id`` brought
    still stand? Yes (why_not "") while its run goes on and after the owner's
    ``live`` verdict; a run that ended any other way (dropped, stopped,
    failed) leaves why_not saying so. ``(None, why)`` for an unknown request.
    Owner D1 (b): what a Try brings goes live WITH the verdict."""
    if db is None:
        from okuro.db import get_db

        db = get_db()
    row = db.fetchone("SELECT task_id, status, outcome FROM model_onboarding_requests "
                      "WHERE id = ?", (request_id,))
    if row is None:
        return None, f"no onboarding request {request_id}"
    if row["status"] in CLOSED and row["outcome"] != "live":
        return row["task_id"], (f"request {request_id} ended without the owner's live verdict "
                                f"({row['status']}, {row['outcome'] or 'no outcome'})")
    return row["task_id"], ""


def _permission_of(req: dict) -> Optional[dict]:
    """The owner's advance download permission the Try stored on the request
    (``judgement.decide``, migration 195), or None — an old request, or a Try
    without it: the run asks at its download question."""
    raw = req.get("pre_consent")
    if not raw:
        return None
    try:
        pc = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        logger.warning("onboarding %s: unreadable pre_consent ignored — the run asks",
                       req.get("id"))
        return None
    return pc if isinstance(pc, dict) and pc else None


def run_options(req: dict):
    """The planned onboarding task's options (``run_options.RunOptions``):

    * the request binding (``onboarding_request_id``) every onboarding reader
      asks (``orchestrator.onboarding_binding``);
    * the Try's download permission, as before (B1 / D1c);
    * the run policy the retired flow declared (MED steps unasked) and the
      planner's questions armed — a planned review question waits for the
      owner like the drawn ones did; owner invariants ask in any case;
    * intelligence ``max`` (owner decision 94588b99, 2026-10-16): the
      strategic planner, every part at the strategic tier and the reviewer's
      raised floor — necessary for a deep understanding of the model, not
      sufficient: the prompt's research contract carries the depth.
    """
    from okuro.orchestrator.onboarding_binding import RUN_POLICY
    from okuro.orchestrator.run_options import RunOptions

    pc = _permission_of(req)
    return RunOptions(
        source="onboarding",
        onboarding_request_id=str(req["id"]),
        auto_approve_risk=RUN_POLICY["auto_approve_risk"],
        intelligence="max",
        enable_gates=True,
        pre_consent=dict(pc or {}),
    )


def is_produce(req: dict) -> bool:
    """A Try of a PRODUCE kind, which runs the drawn v3 workflow: EVERY mode
    discovery saw is produce. One mode's kind:

    * the ability seed names its capability (``installed_modes.
      mode_capabilities``): the served authority answers — a capability in
      ``qualifiers.served_capabilities`` is served (a voice too), any other
      is produce (the path hint of the planned prompt reads the same);
    * otherwise the mode registry's output (``modes.makes_media``): media
      out is produce, text or a vector is served.

    Anything else is not produce by its modes: :func:`is_served` decides
    between the served workflow and the v3 one (a Try never starts the old
    planned run)."""
    try:
        from okuro.ai_models.installed_modes import mode_capabilities
        from okuro.ai_models.modes import makes_media
        from okuro.ai_models.onboarding_prompt_v3 import _modes
        from okuro.inference.qualifiers import served_capabilities

        modes, cap_of, served = _modes(req), mode_capabilities(), set(served_capabilities())
        unknown = [m for m in modes if makes_media(m) is None]
        if unknown:
            logger.warning("onboarding %s: mode(s) %s not in the mode registry — not "
                           "produce by its modes", req.get("id"), ", ".join(unknown))
            return False
        return bool(modes) and all(cap_of[m] not in served if m in cap_of else makes_media(m)
                                   for m in modes)
    except Exception as exc:  # noqa: BLE001 — unreadable: today's path
        logger.warning("onboarding %s: kind not read (%r) — the planned run", req.get("id"), exc)
        return False


def is_served(req: dict, *, db=None) -> bool:
    """A Try of a kind okuro serves ITSELF (``qualifiers.served_capabilities``:
    a language, vision-language or speech model), which runs the served
    workflow: every mode discovery saw is served by okuro or makes no media
    (text, a vector); with no mode, discovery's modality read as the pull
    will read it (``acquire.capability_for``). Shared vocabulary and the
    discovery record only — a hint the agent's research outranks; anything
    unreadable is not served (the v3 workflow: the agent researches it)."""
    try:
        from okuro.ai_models.acquire import capability_for
        from okuro.ai_models.catalog import _HF_PIPELINE_MAP
        from okuro.ai_models.installed_modes import mode_capabilities
        from okuro.ai_models.modes import makes_media
        from okuro.ai_models.onboarding_prompt_v3 import _modes
        from okuro.inference.qualifiers import served_capabilities

        modes, served = _modes(req), set(served_capabilities())
        if modes:
            cap_of = mode_capabilities()
            return all(cap_of[m] in served if m in cap_of else makes_media(m) is False
                       for m in modes)
        if db is None:
            from okuro.db import get_db

            db = get_db()
        row = db.fetchone("SELECT modality, pipeline_tag FROM model_discoveries "
                          "WHERE catalog_id = ?", (str(req.get("catalog_id") or ""),))
        if row is None or not row["modality"] or row["modality"] == "unknown":
            return False
        task = (_HF_PIPELINE_MAP.get(str(row["pipeline_tag"] or "")) or (None, None))[1]
        return capability_for(row["modality"], task) in served
    except Exception as exc:  # noqa: BLE001 — unreadable: the agent researches it (v3)
        logger.warning("onboarding %s: served kind not read (%r) — v3", req.get("id"), exc)
        return False


def run_options_v3(req: dict, workflow: str = ""):
    """The v3 run's options: the drawn workflow (``workflow``, default the
    produce one) and its request param, the binding, the Try's permission as
    recorded. Autonomy and the re-plan review come from the workflow itself
    (run_policy, replan_review)."""
    from okuro.orchestrator.onboarding_binding import WORKFLOW
    from okuro.orchestrator.run_options import RunOptions

    return RunOptions(source="onboarding", workflow_id=workflow or WORKFLOW,
                      workflow_params={"request_id": str(req["id"])},
                      onboarding_request_id=str(req["id"]), intelligence="max",  # 94588b99
                      pre_consent=dict(_permission_of(req) or {}))


def ensure_workflow(workflow: str = "") -> None:
    """The bundled v3 workflow (``workflow``, default the produce one) is in
    the store AS SHIPPED: installed when the
    row is missing, and brought up to the shipped graph when nobody edited it
    (``workflow_store.refresh_bundled_workflows`` — an owner's edit wins and
    is logged). Without the refresh a shipped change reached a machine only on
    ``okuro init``: every Try after an update ran the graph of the install day.
    Raises ``RuntimeError`` when it still cannot be found — the request then
    FAILS with that reason instead of staying queued."""
    from okuro.orchestrator import onboarding_binding as OB
    from okuro.orchestrator.workflow_store import (
        get_workflow, install_bundled_workflows, refresh_bundled_workflows,
    )

    wf = workflow or OB.WORKFLOW
    if get_workflow(wf) is None and wf not in install_bundled_workflows():
        raise RuntimeError(f"the onboarding workflow {wf!r} is not installed")
    out = refresh_bundled_workflows(only=(wf,))
    if out["refreshed"]:
        logger.info("onboarding workflow %s refreshed to the shipped graph", wf)


def _load(task_id: str, tasks_dir: Path):
    if not (tasks_dir / task_id / "task.yaml").exists():
        return None
    from okuro.orchestrator.state import load_task

    return load_task(task_id, tasks_dir)


def _update(db, rid: str, expect: str, **cols) -> bool:
    """Compare-and-set on status. True when this call wrote the row."""
    cols["updated_at"] = _iso(_now())
    sets = ", ".join(f"{k} = ?" for k in cols)
    db.execute(f"UPDATE model_onboarding_requests SET {sets} WHERE id = ? AND status = ?",
               (*cols.values(), rid, expect))
    r = db.fetchone("SELECT status FROM model_onboarding_requests WHERE id = ?", (rid,))
    return bool(r) and r["status"] == cols.get("status", expect)


def _missing_task_note(db, tid: str, tasks_dir: Path) -> str:
    """Why a stamped request has no task.yaml past the start grace — "never
    started" only when nothing of the task was ever recorded. A run whose
    task record was removed after it ran still left its events (the
    ``task_events`` table) or its log: measured 2026-10-22, the request
    onb-d19a4a6a8e74 said "never started" while task_events held 91 events
    of task-20261007-005040 and its Recipe was tested."""
    n = 0
    try:
        row = db.fetchone("SELECT COUNT(*) AS n FROM task_events WHERE task_id = ?", (tid,))
        n = int((dict(row) if row is not None else {}).get("n") or 0)
    except Exception as exc:  # noqa: BLE001 — no events table: the log is the other trace
        logger.debug("onboarding: task_events unreadable for %s: %r", tid, exc)
    if n or (Path(tasks_dir) / tid / "log.jsonl").exists():
        ran = f"{n} recorded events" if n else "its log is kept"
        return (f"the onboarding task {tid} ran ({ran}), but its task record is gone — "
                "how it ended cannot be read")
    return f"the onboarding task {tid} never started"


def _settle(db, req: dict, tasks_dir: Path, now: datetime) -> Optional[str]:
    """Mirror one running request's task onto its row; the new status or None."""
    tid = req.get("task_id")
    try:
        task = _load(tid, tasks_dir)
    except Exception as exc:  # noqa: BLE001 — a half-written yaml: next pass
        logger.debug("onboarding %s: task %s unreadable: %r", req["id"], tid, exc)
        return None
    if task is None:
        started = _parse(req.get("started_at") or req.get("updated_at"))
        if started is None or now - started < timedelta(seconds=START_GRACE_S):
            return None
        status, outcome, note = "failed", None, _missing_task_note(db, tid, tasks_dir)
    else:
        status, outcome, note = run_state(task, req["status"])
    if status == req["status"]:
        return None
    cols: dict[str, Any] = {"status": status}
    if status in CLOSED:
        cols.update(outcome=outcome, note=note, finished_at=_iso(now))
    if _update(db, req["id"], req["status"], **cols):
        logger.info("onboarding %s: %s -> %s%s", req["id"], req["status"], status,
                    f" ({outcome})" if outcome else "")
        return status
    return None


def consume_once(*, db=None, tasks_dir: Optional[Path] = None,
                 start: Optional[Callable[..., dict]] = None,
                 now: Optional[datetime] = None) -> dict:
    """One pass. 1) settle every running request from its task; 2) when none
    holds the queue, start the oldest queued one as a planned task.

    ``start(description, opts, task_id=)`` defaults to
    ``workflow_start.start_planned``; ``tasks_dir`` to the orchestrator's
    tasks directory. Returns ``{settled, started, held_by}``."""
    if db is None:
        from okuro.db import get_db

        db = get_db()
    if tasks_dir is None:
        from okuro.orchestrator.api.main import TASKS_DIR as tasks_dir  # noqa: N811
    tasks_dir = Path(tasks_dir)
    now = now or _now()
    out: dict = {"settled": [], "started": None, "held_by": None}
    try:
        running = db.fetchall(
            "SELECT * FROM model_onboarding_requests WHERE status IN (?, ?, ?) "
            "AND task_id IS NOT NULL ORDER BY created_at, rowid", STAGES)
    except Exception as exc:  # noqa: BLE001 — table/columns predate 179/184
        logger.debug("onboarding consumer: no request table yet (%r)", exc)
        return out
    held = None
    for r in running:
        req = dict(r)
        new = _settle(db, req, tasks_dir, now)
        if new:
            out["settled"].append(f"{req['id']}:{new}")
        if (new or req["status"]) in ACTIVE and held is None:
            held = req["id"]
    if held:
        out["held_by"] = held
        return out
    # A Try made inside an isolation runs like any other — a normal
    # onboarding with cloud agents (owner 2026-11-01); only its test results
    # land inside the isolation (job_step.request_isolation).
    q = db.fetchone("SELECT * FROM model_onboarding_requests WHERE status = 'queued' "
                    "AND task_id IS NULL ORDER BY created_at, rowid LIMIT 1")
    if q is None:
        return out
    req = dict(q)
    from okuro.orchestrator import workflow_start as ws

    tid = ws.new_task_id()
    if (tasks_dir / tid).exists():
        tid = f"{tid}-{req['id'][-6:]}"
    # A "waits: …" note says why the request has NOT started; starting it makes
    # that sentence false, so the stamp clears it (seen 2026-11-01: 7 isolated
    # Tries kept "waits: … cannot run inside <isolation> yet" while running).
    # Any other note — "started again from …" — is the request's history and
    # stays.
    db.execute("UPDATE model_onboarding_requests SET status = 'researching', task_id = ?, "
               "started_at = ?, updated_at = ?, "
               "note = CASE WHEN note LIKE 'waits:%' THEN NULL ELSE note END "
               "WHERE id = ? AND status = 'queued' "
               "AND task_id IS NULL", (tid, _iso(now), _iso(now), req["id"]))
    mine = db.fetchone("SELECT * FROM model_onboarding_requests WHERE id = ?",
                       (req["id"],))
    if not mine or mine["task_id"] != tid:
        return out                                  # another watcher claimed it
    # Read AFTER the stamp: a permission a Try wrote before the stamp is
    # here; a later one cannot land (its write needs task_id IS NULL).
    req = {**req, **dict(mine)}
    from okuro.orchestrator import start_token

    try:
        # Every Try starts a drawn v3 workflow — never the old planned run
        # (okuro-produce I1/I6): a kind okuro serves itself runs the served
        # one (okuro's activation is its test), every other kind the produce
        # one (a Recipe, okuro's test, the owner's verdict). The one agent's
        # context is the workflow's instruction (the task description).
        from okuro.ai_models import onboarding_prompt_v3 as V3
        from okuro.orchestrator.onboarding_binding import WORKFLOW_SERVED

        if not is_produce(req) and is_served(req, db=db):
            ensure_workflow(WORKFLOW_SERVED)
            description = V3.build_served_instruction(req, db=db)
            opts = run_options_v3(req, WORKFLOW_SERVED)
        else:
            ensure_workflow()
            description, opts = V3.build_instruction(req, db=db), run_options_v3(req)
        begin = start or ws.start_drawn
        # The request id is this start's correlation token: the Try click got
        # it back, so its "Starting task…" toast can find the task_started
        # frame (start_token, owner rule 2026-10-04).
        with start_token.bound(req["id"]):
            begin(description, opts, task_id=tid)
    except Exception as exc:  # noqa: BLE001 — refused or the engine did not start
        _update(db, req["id"], "researching", status="failed",
                note=f"could not start the onboarding task: {exc}", finished_at=_iso(now))
        logger.warning("onboarding %s: start refused: %s", req["id"], exc)
        out["settled"].append(f"{req['id']}:failed")
        out["start_failed"] = {"request_id": req["id"],
                               "reason": f"could not start the onboarding task: {exc}"}
        return out
    logger.info("onboarding %s: started the onboarding task %s (%s)", req["id"], tid,
                opts.workflow_id or "planned")
    out["started"] = {"request_id": req["id"], "task_id": tid}
    return out


__all__ = ["STAGES", "ACTIVE", "CLOSED", "OUTCOMES", "run_state", "ended_by", "try_holds",
           "outcome_of", "run_options", "run_options_v3", "is_produce", "is_served",
           "ensure_workflow",
           "consume_once", "on_request_created", "notify_request_created"]
