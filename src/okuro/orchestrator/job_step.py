# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: O5 — the ENGINE JOB STEP. A subtask carrying `job = {kind, args,
#   wait_s?, result_path?}` runs no agent: the engine starts a durable
#   okuro.jobs unit, marks the subtask `waiting_job` and parks engineless on an
#   awaiting of kind `job`. The API's job watcher (api/main.py
#   _job_watch_once) polls the job; on done it writes the Stream-B artifact and
#   the Stream-A handover and marks the subtask done, then clears the awaiting
#   and resumes the engine. A failed job is routed by the resumed engine
#   through handle_failure (normal failure handling). Requeued jobs (night
#   skip, GPU wait, quiet window) keep waiting — never a failure.
# index: constants | validate_job_spec | job_spec | waiting |
#   ISOLATED_RESULT_KINDS / request_isolation (an isolated Try's test job runs in its
#   isolation) | start |
#   rebuild_isolated_review_aids (one-off: text-only aids for isolated runs) |
#   poll | settle_done | failure_result (the job's own reason; the same failure
#   twice on the same input is permanent: args_sig / failure_sig) | park |
#   stop_jobs (B8: an ended run's
#   machine work) | tasks_awaiting_jobs |
#   O9: TEMPLATED_KINDS / template_job / template_texts (run params in work-kind
#   args) | resolve_args (late-bound args_file, consumed on start) |
#   tested_variants + _result_lines (the deliverable renders the job RESULT)
#   | reask_consent (a refused download asks the owner again, never fails)
#   | user_summary + user_doc_of (three streams: wrapper always Internal; the
#   owner gets the job's own report or a deterministic result summary)
#   | review_aid_doc (a test batch's owner document = its REVIEW AID; its
#   compact view is kept on job_run.review_aid for the review gate)
# AGENT_HEADER_END -->
"""Engine job step: one subtask, one durable job.

Single writer of ``Subtask.job_run`` (the persisted projection the snapshot
reads). Both the live engine and the API's watcher call the same functions
here, so there is exactly one definition of "a job step settled".
"""

from __future__ import annotations

import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional

from okuro.clock import utc_now_naive

logger = logging.getLogger(__name__)

#: role label of a job subtask (no agent, so no roles-table lookup)
JOB_ROLE = "job"
#: subtask status while its job is unsettled
WAITING_JOB = "waiting_job"
#: awaiting kind the engine parks on
AWAITING_KIND = "job"
#: bytes of the job log carried into the artifact
_LOG_TAIL_BYTES = 4096
#: job_run keys copied from okuro.jobs.wait_condition
_COND_KEYS = ("state", "reason", "exit_code", "not_before", "log_path", "result_path")


def _now_iso() -> str:
    return utc_now_naive().isoformat()


def _jobs():
    from okuro.jobs import runner as R

    return R.runner()


# ---- contract ----------------------------------------------------------------

#: ``job.label`` — the short owner-facing name of what the step works on
#: ("text encoder"), drawn on the node or written by the planner. Words the
#: feed puts in its rows; never a reason to refuse a plan.
LABEL_MAX = 60


def clean_label(value) -> Optional[str]:
    """A usable ``job.label`` (trimmed, one space, at most LABEL_MAX), else None."""
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())[:LABEL_MAX].strip()
    return text or None


def validate_job_spec(raw) -> dict:
    """Normalize a ``data.job`` / plan ``job`` block or raise ValueError.

    The kind must be registered and its argv must build from ``args`` — the
    same check ``JobRunner.start`` makes, run at compile time so a broken job
    is an authoring error, not a failed unit later.
    """
    if not isinstance(raw, dict):
        raise ValueError(f"job must be an object, got {type(raw).__name__}")
    kind = str(raw.get("kind") or "").strip()
    if not kind:
        raise ValueError("job.kind is required (e.g. 'shell', 'gpu')")
    args = raw.get("args") or {}
    if not isinstance(args, dict):
        raise ValueError("job.args must be an object")
    from okuro.jobs.kinds import get_kind

    spec: dict = {"kind": kind, "args": dict(args)}
    label = clean_label(raw.get("label"))
    if label:
        spec["label"] = label                 # optional; a bad one is dropped, never refused
    if raw.get("wait_s") not in (None, ""):
        try:
            wait_s = float(raw["wait_s"])
        except (TypeError, ValueError):
            raise ValueError(f"job.wait_s must be a number of seconds, got {raw['wait_s']!r}") from None
        if wait_s <= 0:
            raise ValueError("job.wait_s must be > 0")
        spec["wait_s"] = wait_s
    if raw.get("result_path"):
        spec["result_path"] = str(raw["result_path"])
    # O9 — LATE-BOUND ARGS. A step whose inputs an EARLIER phase produces (the
    # Recipe versions a test batch runs, the node packs research found) names
    # the JSON file that phase writes; it is read when the job STARTS, merged
    # under the drawn args (drawn keys win), and the merged args are validated
    # then. Only for the work kinds: their args are JSON handed to a Python
    # entry point, never shell text, so a file can add data but never a command.
    if raw.get("args_file") not in (None, ""):
        if kind not in TEMPLATED_KINDS:
            raise ValueError(f"job.args_file is for the work kinds ({', '.join(TEMPLATED_KINDS)}), "
                             f"not {kind!r} — a file must never supply a shell command")
        if not isinstance(raw["args_file"], str):
            raise ValueError("job.args_file must be a path string")
        spec["args_file"] = raw["args_file"]
    rf = raw.get("report_files")
    if rf not in (None, "", []):
        if not isinstance(rf, list) or not all(isinstance(p, str) and p for p in rf):
            raise ValueError("job.report_files must be a list of path strings")
        spec["report_files"] = list(rf)
    if "args_file" in spec:
        get_kind(kind)                        # the kind exists; args validate at start
    else:
        # The kind's canonical args (pull: the ONE model-reference grammar,
        # ai_models.refs) — a plan, a re-plan and a drawn flow all store them.
        from okuro.jobs.kinds import normalize_args

        spec["args"] = normalize_args(kind, args)
        get_kind(kind).argv(dict(spec["args"]))   # raises ValueError on bad args / kind
    return spec


def job_role(spec: dict, drawn_role) -> tuple[dict, str, str]:
    """F2 — what a role drawn on a job node does: ``(spec, role, note)``.

    A kind that runs an agent (``Kind.agent``: research) runs it AS the drawn
    role — the role is written into ``args.role``, overriding a role the args
    carried, and the subtask carries it too, so the plan, the snapshot and the
    agent agree. Without a drawn role the subtask carries ``args.role``.

    A kind that runs no agent has nothing a role could reach: the role is
    dropped (subtask role ``job``) and ``note`` says so — the designer shows
    the same thing as an authoring issue. Dropped, not refused: a refusal here
    would stop a stored workflow from starting over a label."""
    from okuro.jobs.kinds import get_kind

    role = str(drawn_role or "").strip()
    if role == JOB_ROLE:
        role = ""
    args = dict(spec.get("args") or {})
    if get_kind(spec["kind"]).agent:
        if role:
            note = (f"role {role!r} overrides args.role {args['role']!r}"
                    if args.get("role") and args["role"] != role else "")
            args["role"] = role
            return {**spec, "args": args}, role, note
        return dict(spec), str(args.get("role") or ""), ""
    note = (f"role {role!r} has no effect — a {spec['kind']} job runs no agent; "
            "the step runs as 'job'") if role else ""
    return dict(spec), "", note


#: kinds whose args are JSON for ``okuro.jobs.work`` — templated with the run's
#: params at compile time and allowed an ``args_file`` (never shell / gpu)
TEMPLATED_KINDS = ("pull", "test_batch", "research",
                   "onboarding_fit",          # A1 — the v3 fit names its request / task dir
                   "onboarding_activation",   # the served kind's test, the same
                   "onboarding_research")     # the research's check, the same
#: Download kinds whose stop at the owner's byte cap is a question, not a
#: failure (settle_over_cap). ALWAYS_CAPPED run under a cap even on a plain
#: yes: their size is the planner's statement, the cap makes it binding (W6).
CAPPED_KINDS = ("pull", "service_install")
ALWAYS_CAPPED = ("service_install",)


def _fill(value, fmt):
    if isinstance(value, str):
        return fmt(value)
    if isinstance(value, list):
        return [_fill(v, fmt) for v in value]
    if isinstance(value, dict):
        return {k: _fill(v, fmt) for k, v in value.items()}
    return value


def template_job(spec: dict, fmt) -> dict:
    """``spec`` with ``fmt`` applied to every string of a work kind's args and
    to its ``args_file`` / ``report_files`` paths. Shell / gpu specs come back
    unchanged: a run param inside shell text is an injection."""
    if spec.get("kind") not in TEMPLATED_KINDS:
        return dict(spec)
    out = dict(spec)
    out["args"] = _fill(dict(spec.get("args") or {}), fmt)
    for k in ("args_file", "report_files", "result_path"):
        if spec.get(k):
            out[k] = _fill(spec[k], fmt)
    return out


def template_texts(spec) -> list[str]:
    """Every string ``template_job`` would format (for ``declared_params``)."""
    if not isinstance(spec, dict) or spec.get("kind") not in TEMPLATED_KINDS:
        return []
    out: list[str] = []
    _fill({"a": spec.get("args") or {}, "f": spec.get("args_file") or "",
           "r": spec.get("report_files") or [], "p": spec.get("result_path") or ""},
          lambda s: out.append(s) or s)
    return out


def used_args_path(args_file: str, subtask_id: str) -> Path:
    """Where a consumed args file is kept: beside it, named for the step."""
    p = Path(args_file)
    return p.with_name(f"{p.stem}.{subtask_id}.used.json")


#: The job fields that name files.
PATH_FIELDS = ("args_file", "report_files", "result_path")


def in_task_dir(spec: dict, task_dir: Path) -> dict:
    """``spec`` with every relative file path made absolute under ``task_dir``.

    A job step's relative path names a file of ITS task. Read as written it
    resolved against the service's cwd: on task-20261015-114946 the improve
    round's test batches failed "args_file … does not exist" while the file
    sat in the task's work dir. Absolute, ``~`` and still-templated paths are
    left as written."""
    if not isinstance(spec, dict) or not spec.get("kind"):
        return spec

    def _abs(p):
        if not isinstance(p, str) or not p or p.startswith("~") or "{" in p \
                or Path(p).is_absolute():
            return p
        return str(Path(task_dir) / p)

    out = dict(spec)
    for k in PATH_FIELDS:
        v = out.get(k)
        if isinstance(v, list):
            out[k] = [_abs(x) for x in v]
        elif v:
            out[k] = _abs(v)
    return out


def resolve_args(spec: dict, subtask_id: str, *,
                 nodes_need_owner: bool = False) -> tuple[dict, Optional[str]]:
    """``(args, consumed path)`` — the drawn args merged over the late-bound
    file, validated by the kind. The file is CONSUMED (moved to
    :func:`used_args_path`), so a later round can never re-run a stale one:
    a round that forgot to write its file fails with a reason instead. A
    retry of the same step reads its own consumed copy.

    ``nodes_need_owner`` — the caller (``start``) decides node-pack consent
    from the owner's answer, so a pull's missing ``consent_nodes`` flag is not
    an invalid-args failure here (everything else is still checked)."""
    import json

    args = dict(spec.get("args") or {})
    af = spec.get("args_file")
    if not af:
        return args, None
    src, used = Path(af), used_args_path(af, subtask_id)
    if src.exists():
        try:
            data = json.loads(src.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"args_file {src} is not readable JSON: {exc}") from None
        if not isinstance(data, dict):
            raise ValueError(f"args_file {src} must hold a JSON object")
        used.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
        src.unlink()
    elif used.exists():
        data = json.loads(used.read_text(encoding="utf-8"))
    else:
        raise ValueError(f"args_file {src} does not exist — the step before this one "
                         f"did not write it")
    from okuro.jobs.kinds import get_kind, normalize_args

    # the args file is read in the one grammar too (a file-qualified id from an
    # agent step reads as the repo + its file)
    merged = normalize_args(spec["kind"], {**data, **args})
    check = dict(merged)
    if nodes_need_owner and check.get("nodes"):
        check["consent_nodes"] = True
    get_kind(spec["kind"]).argv(check)            # the full check, on what will run
    return merged, str(used)


def job_spec(subtask) -> dict:
    """The subtask's job block, or {} for an agent subtask."""
    spec = getattr(subtask, "job", None)
    return dict(spec) if isinstance(spec, dict) and spec.get("kind") else {}


def waiting(task) -> list:
    """Subtasks of ``task`` whose job is unsettled."""
    return [st for ph in (getattr(task, "phases", None) or [])
            for st in (getattr(ph, "subtasks", None) or [])
            if getattr(st, "status", "") == WAITING_JOB]


# ---- activity: the job step in the task's live stream ------------------------
#
# A job step is not second-class in the task view: its state changes,
# progress and log heartbeat go into the task's .activity.jsonl through the
# same writer the job's own agent uses (okuro.jobs.activity), tagged with the
# subtask — so the activity feed, /ws and the process view show it like an
# agent step. Written from start / poll / settle, all of which run in the
# engine or the API job watcher, so it keeps flowing across restarts.

#: job states in which the job waits for its turn (machine busy / held)
_TURN_STATES = ("queued", "requeued", "waiting_gpu")


def _last_log_line(path: Optional[str]) -> str:
    for line in reversed(_tail(path).splitlines()):
        line = line.strip()
        if line and not line.startswith("--- okuro job "):
            return line[:200]
    return ""


def _progress(run: dict) -> Optional[dict]:
    """How far the job got, through its kind's reader (okuro.jobs.progress)."""
    from okuro.jobs.progress import read

    return read(str(run.get("kind") or ""), str(run.get("id") or ""))


def _steady(run: dict) -> bool:
    from okuro.jobs.progress import steady

    return steady(str(run.get("kind") or ""))


def _now_s() -> float:
    import time

    return time.time()


def _is_agent_kind(kind: str) -> bool:
    try:
        from okuro.jobs.kinds import get_kind

        return bool(get_kind(kind).agent)
    except Exception:  # noqa: BLE001
        return False


def activity_text(run: dict, progress: Optional[dict] = None, last_line: str = "") -> str:
    """One human line for a job step's state — the feed row's body."""
    kind = run.get("kind") or "job"
    state = str(run.get("state") or "")
    reason = str(run.get("reason") or "").strip()
    if state == "running":
        text = f"{kind} job running"
    elif state == "waiting_gpu":
        text = "waiting for the GPU"
    elif state in ("queued", "requeued"):
        text = f"queued — {reason}" if reason else "queued"
    elif state == "done":
        text = f"{kind} job finished"
    else:
        text = f"{kind} job {state or 'started'}" + (f": {reason}" if reason else "")
    if progress and progress.get("total"):
        settled = int(progress.get("done") or 0) + int(progress.get("failed") or 0)
        text += (f" · {progress.get('variants_done', 0)} of {progress.get('variants_total', 0)} "
                 f"variants · {settled} of {progress['total']} {progress.get('unit') or 'runs'}")
    if last_line:
        text += f" · {last_line}"
    return text


def _emit_activity(task_id: str, subtask, tasks_dir: Path, run: dict, *,
                   progress: Optional[dict] = None, last_line: str = "") -> None:
    from okuro.jobs.activity import append

    append(task_id, subtask.id, {
        "type": "job_state", "job_id": run.get("id"), "kind": run.get("kind"),
        "state": run.get("state"), "reason": run.get("reason"),
        "progress": progress, "preview": activity_text(run, progress, last_line),
    }, tasks_dir=tasks_dir, role=getattr(subtask, "role", "") or JOB_ROLE)


def _emit_progress(task_id: str, subtask, tasks_dir: Path, run: dict, progress: dict) -> dict:
    """A ``job_progress`` row — how far a steady job (a pull's bytes) got, in
    the feed's words — and the record ``row_due`` compares the next one to."""
    from okuro.jobs.activity import append
    from okuro.orchestrator.api.projection import job_progress_text

    label = clean_label(job_spec(subtask).get("label"))   # the step's own words, if any
    append(task_id, subtask.id, {
        "type": "job_progress", "job_id": run.get("id"), "kind": run.get("kind"),
        "progress": progress,
        "preview": job_progress_text(str(run.get("kind") or ""), progress, label=label),
    }, tasks_dir=tasks_dir, role=getattr(subtask, "role", "") or JOB_ROLE)
    return {"job_id": run.get("id"), "done": int(progress.get("done") or 0), "at": _now_s()}


def _progress_heartbeat(task_id: str, subtask, tasks_dir: Path, new: dict, *,
                        end: bool) -> None:
    """Steady progress between state rows: at its start, when it moved ~5 %
    and ~30 s passed (okuro.jobs.progress.row_due), and once at the end with
    the last figure. Mutates ``new["progress_row"]`` (persisted with job_run)."""
    from okuro.jobs.progress import row_due

    progress = _progress(new)
    if not progress:
        return
    last = new.get("progress_row")
    same_job = isinstance(last, dict) and last.get("job_id") == new.get("id")
    if end:
        due = not same_job or int(last.get("done") or 0) != int(progress.get("done") or 0)
    else:
        due = row_due(last if same_job else None, progress, _now_s(), job_id=str(new.get("id")))
    if due:
        new["progress_row"] = _emit_progress(task_id, subtask, tasks_dir, new, progress)


def _activity_sig(run: dict, progress: Optional[dict], last_line: str) -> str:
    import json

    return json.dumps([run.get("state"), run.get("reason"), progress, last_line],
                      sort_keys=True, default=str)


# ---- start -------------------------------------------------------------------

#: Job kinds whose results are Made results: for a Try made inside an
#: isolation they run inside it (job_step.start, jobs/work).
ISOLATED_RESULT_KINDS = frozenset({"test_batch"})


def request_isolation(task) -> str:
    """The isolation the task's onboarding request was made inside
    (model_onboarding_requests.isolation), or "" — none, or no request. A
    request that cannot be read raises: a test job never runs unisolated
    because okuro could not tell."""
    from okuro.orchestrator.onboarding_binding import request_id_of

    rid = request_id_of(task)
    if not rid:
        return ""
    from okuro.db import get_db

    row = get_db().fetchone("SELECT isolation FROM model_onboarding_requests WHERE id = ?", (rid,))
    return str((dict(row) if row else {}).get("isolation") or "").strip()


def isolation_of_task(task_id: str) -> str:
    """:func:`request_isolation` for a task named by id — the job runner asks
    it for every result-writing job, whoever starts it: okuro's test step, or
    the task's agent (`okuro jobs start test_batch`; live audit 2026-11-02: an
    agent's own test of an isolated Try's model wrote its results into normal Made).
    A request that cannot be read raises."""
    from okuro.db import get_db

    row = get_db().fetchone(
        "SELECT isolation FROM model_onboarding_requests WHERE task_id = ? "
        "ORDER BY created_at DESC LIMIT 1", (str(task_id),))
    return str((dict(row) if row else {}).get("isolation") or "").strip()


def start(task, subtask, tasks_dir: Path) -> dict:
    """Start the job and mark the subtask ``waiting_job``. Raises ValueError
    when the spec is broken (the caller routes that through handle_failure)."""
    from okuro.orchestrator.state import append_log, update_subtask

    spec = validate_job_spec(job_spec(subtask) or getattr(subtask, "job", None))
    if getattr(task, "id", ""):
        spec = in_task_dir(spec, Path(tasks_dir) / task.id)
    # Re-plan primitive — an owner invariant (consent before a download) holds
    # at start time too, whatever path produced this step. B1: checked on the
    # args the job WILL run with (subject + size), so it runs after the args
    # file is read; a refused start keeps the consumed copy for its retry.
    from okuro.orchestrator.replan import guard_job_start

    args, used = resolve_args(spec, subtask.id, nodes_need_owner=True)
    consent = guard_job_start(task, subtask, args)
    if args.get("nodes") and args.get("consent_nodes") is not True:
        # The owner's own answer (or Try permission) for THIS subject — its
        # hash names the node packs — is the consent for them; the args flag
        # is a planner's word, never a reason to fail the part. No answer
        # guards the job (the task dropped the invariant): the flag rules.
        if not consent:
            from okuro.jobs.pull import NODES_NEED_CONSENT

            raise ValueError(NODES_NEED_CONSENT)
        args = {**args, "consent_nodes": True}
    from okuro.orchestrator import authority as _auth

    if spec["kind"] == "pull" and not args.get("request_id"):
        # M2: every file an onboarding task pulls joins the request's ONE
        # bundle — the task's own binding names the request (P4)
        from okuro.orchestrator.onboarding_binding import request_id_of

        rid = request_id_of(task)
        if rid:
            args = {**args, "request_id": rid}
    if spec["kind"] in ISOLATED_RESULT_KINDS:
        # owner 2026-11-01: a Try made inside an isolation runs as a normal
        # onboarding, but its TEST RESULTS land inside that isolation — the job
        # carries it for its outputs only (jobs/work OUTPUTS_ONLY: normal rules)
        iso_name = request_isolation(task)
        if iso_name:
            from okuro.jobs.runner import ISO_ARG

            args = {**args, ISO_ARG: iso_name}
    if args.get(_auth.ALLOWED_KEY):
        # O9 = A — the owner raised this step's cap after it stopped: still a
        # byte cap, at the size he allowed (decimal GB; an args file written
        # before 2026-10-12 is read in the 1024**3 GB it was written in).
        from okuro.units import bytes_of, gb_in

        args = {**args, "max_bytes": bytes_of(gb_in(args, _auth.ALLOWED_KEY))}
    elif str((consent or {}).get("basis") or "").startswith("pre-consent:"):
        # O3 = C — under the owner's Try permission the pull counts the bytes
        # it really writes and stops at what is left of the permission.
        args = {**args, "max_bytes": max(1, _auth.pre_consent_remaining_bytes(
            task, exclude=[subtask.id]))}
    elif spec["kind"] in ALWAYS_CAPPED and (consent or {}).get("gb"):
        # W6 — a service install's size is the agent's own statement: it is
        # capped at the size the owner said yes to, and its bytes measured
        from okuro.units import bytes_of, gb_in

        args = {**args, "max_bytes": max(1, bytes_of(gb_in(consent, "gb")))}
    # the attempt before this one, if it failed: its signature (args + its
    # own error) — failure_result stops the ladder when this one repeats it
    prev_failure = failure_sig(dict(getattr(subtask, "job_run", None) or {}))
    runner = _jobs()
    jid = runner.start(spec["kind"], args, task_id=task.id, subtask_id=subtask.id,
                       result_path=spec.get("result_path"))
    job = runner.store.get(jid) or {}
    now = _now_iso()
    run = {"id": jid, "kind": spec["kind"], "state": job.get("state", ""), "since": now,
           "started_at": now, "reason": job.get("reason"), "not_before": job.get("not_before"),
           "exit_code": job.get("exit_code"), "log_path": job.get("log_path"),
           # the runner's default result path (work kinds) when none was drawn
           "result_path": spec.get("result_path") or job.get("result_path"),
           "args_sig": args_sig(spec["kind"], args)}
    if prev_failure:
        run["prev_failure"] = prev_failure
    if used:
        run["args_file"] = used
    if consent:
        # B1 — what allowed this download; a pre-consent's budget counts it
        # (its "gb" in decimal GB, stamped by authority).
        run["consent"] = consent
    try:
        agent = planned_agent(spec["kind"], args)
    except Exception as exc:  # noqa: BLE001 — a label must never stop a start
        logger.warning("[%s] planned agent model not resolved: %r", subtask.id, exc)
        agent = None
    if agent:
        # An agent job (research) is AI work: the feed names its model.
        run["agent"] = agent
    run["activity_sig"] = _activity_sig(run, None, "")
    update_subtask(task.id, subtask.id, {
        "status": WAITING_JOB, "started_at": now, "error": "", "job_run": run,
    }, tasks_dir)
    _emit_activity(task.id, subtask, tasks_dir, run)
    append_log(task.id, {"type": "job_step_started", "subtask": subtask.id, "job_id": jid,
                         "kind": spec["kind"], "state": run["state"]}, tasks_dir)
    return run


# ---- poll --------------------------------------------------------------------

def _elapsed_s(iso: str) -> Optional[float]:
    try:
        return (utc_now_naive() - datetime.fromisoformat(iso)).total_seconds()
    except (TypeError, ValueError):
        return None


def poll(task_id: str, subtask, tasks_dir: Path) -> dict:
    """``okuro.jobs.wait_condition`` for the subtask's job, with the step's
    ``wait_s`` deadline applied, and ``job_run`` persisted when it changed.

    Requeued jobs are NOT settled: a night skip / GPU wait / quiet window only
    delays the step. ``wait_s`` is the one way a wait ends without the job
    settling — the author's explicit deadline (job cancelled, step failed)."""
    from okuro.orchestrator.state import update_subtask

    run = dict(getattr(subtask, "job_run", None) or {})
    jid = run.get("id")
    if not jid:
        return {"settled": True, "state": "missing", "reason": "the step has no job id"}
    runner = _jobs()
    cond = runner.wait_condition(jid)
    spec = job_spec(subtask)
    if not cond.get("settled") and spec.get("wait_s"):
        age = _elapsed_s(run.get("started_at") or "")
        if age is not None and age > float(spec["wait_s"]):
            runner.cancel(jid)
            cond = {**cond, "settled": True, "state": "cancelled",
                    "reason": (f"no result within wait_s={int(spec['wait_s'])}s "
                               f"(job was {cond.get('state')}) — cancelled")}
    new = dict(run)
    for k in _COND_KEYS:
        if k in cond:
            new[k] = cond[k]
    if new.get("state") != run.get("state"):
        new["since"] = _now_iso()
    # Heartbeat into the task's activity: state, progress and (for a job
    # that runs no agent — its agent streams itself) the newest log line,
    # each time any of them moved. The settled row is settle_done's.
    # A steady progress (a pull's bytes) is not part of that signature — it
    # moves on every poll — and gets its own throttled job_progress rows.
    steady = _steady(new)
    if not cond.get("settled"):
        progress = None if steady else _progress(new)
        last = "" if _is_agent_kind(str(new.get("kind") or "")) else _last_log_line(new.get("log_path"))
        sig = _activity_sig(new, progress, last)
        if sig != run.get("activity_sig"):
            new["activity_sig"] = sig
            _emit_activity(task_id, subtask, tasks_dir, new, progress=progress, last_line=last)
        if steady:
            _progress_heartbeat(task_id, subtask, tasks_dir, new, end=False)
    else:
        if steady:
            _progress_heartbeat(task_id, subtask, tasks_dir, new, end=True)
        if new.get("state") != "done" and new.get("state") != run.get("state"):
            _emit_activity(task_id, subtask, tasks_dir, new)
    if new != run:
        update_subtask(task_id, subtask.id, {"job_run": new}, tasks_dir)
        subtask.job_run = new
    return cond


# ---- settle ------------------------------------------------------------------

def _tail(path: Optional[str]) -> str:
    if not path:
        return ""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - _LOG_TAIL_BYTES))
            return fh.read().decode("utf-8", "replace")
    except OSError:
        return ""


def _report(subtask, run: dict) -> tuple[str, str, str]:
    """(title, summary, body) of the Stream-B artifact."""
    kind = run.get("kind", "")
    result_path = run.get("result_path") or ""
    title = f"Job step {subtask.id} — {kind} job done"
    summary = (f"{kind} job {run.get('id')} finished with exit {run.get('exit_code')}"
               + (f"; result at {result_path}" if result_path else ""))
    tail = _tail(run.get("log_path")).rstrip()
    lines = [
        f"# {title}", "",
        f"- **Step:** {subtask.description or subtask.id}",
        f"- **Job:** `{run.get('id')}` · kind `{kind}` · exit `{run.get('exit_code')}`",
        f"- **Result path:** `{result_path}`" if result_path else "- **Result path:** none declared",
        f"- **Log:** `{run.get('log_path') or ''}`",
    ]
    lines += _result_lines(kind, result_path)
    for path in job_spec(subtask).get("report_files") or []:
        lines += _file_lines(path)
    lines += ["", "## Log tail", "", "```", tail or "(empty log)", "```"]
    return title, summary, "\n".join(lines)


# ---- O9: the deliverable carries the RESULT, not only the log ---------------
#
# A later gate binds to this artifact (subject_from_phase) and a later agent
# reads it. A log tail and a path on another process's disk are neither
# reviewable nor pinnable, so the result is rendered into the body.

#: Made, opened on one item (made-tab.tsx reads ?item=<id>)
MADE_URL = "/deliver/produce?view=made&item={id}"


def _is_agent_kind(kind: str) -> bool:
    from okuro.jobs.kinds import KINDS

    k = KINDS.get(kind)
    return bool(k is not None and getattr(k, "agent", False))


def planned_agent(kind: str, args: dict) -> Optional[dict]:
    """``{"cli", "model"}`` an agent job kind (research) is started with —
    the dispatcher's tier model, the same resolution jobs.research uses —
    or None for a kind that runs no agent."""
    if not _is_agent_kind(kind):
        return None
    from okuro.orchestrator.config import get_cli_command_parts, load_config

    cfg = load_config()
    cli = (args or {}).get("cli") or cfg.cli_default
    _binary, _flags, model = get_cli_command_parts(cli, (args or {}).get("tier") or "standard", cfg)
    return {"cli": cli, "model": model or ""}


def agent_record(kind: str, result_path: str) -> dict:
    """The step's ``cli_used`` / ``model_used`` once its job ended: an agent
    kind records the cli and model its result reports; anything else (or no
    result to prove it) records the job, no model."""
    res = _load_json(result_path) if (result_path and _is_agent_kind(kind)) else None
    if res and res.get("model"):
        return {"cli_used": str(res.get("cli") or "job"), "model_used": str(res["model"])}
    return {"cli_used": "job", "model_used": ""}


def _load_json(path: str) -> Optional[dict]:
    import json

    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _file_lines(path: str) -> list[str]:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        used = sorted(Path(path).parent.glob(f"{Path(path).stem}.*.used.json")) \
            if Path(path).parent.is_dir() else []
        if not used:
            return ["", f"## {Path(path).name}", "", f"(not written: `{path}`)"]
        text = used[-1].read_text(encoding="utf-8")
    return ["", f"## {Path(path).name}", "", f"`{path}`", "", "```json", text.rstrip(), "```"]


def tested_variants(result: Optional[dict]) -> list[tuple[str, int]]:
    """The (Recipe id, version) pairs a test batch produced results for, in
    order — "variant K" is the K-th. ONE definition, shared by the rendered
    deliverable and the gate that binds a Recipe from it."""
    pairs = {(str(r.get("recipe_id")), int(r.get("version")))
             for r in (result or {}).get("results") or []
             if r.get("recipe_id") and isinstance(r.get("version"), int)}
    return sorted(pairs)


def _checks(row: dict) -> str:
    ex = row.get("executed") or {}
    if not ex:
        return "no result read"
    bad = []
    for aid, e in ex.items():
        if e.get("error"):
            bad.append(f"{aid}: unreadable")
        elif not e.get("pinned"):
            bad.append(f"{aid}: not pinned")
        elif e.get("mismatch"):
            bad.append(f"{aid}: ran {', '.join(map(str, e['mismatch']))} other than asked")
        elif (e.get("recipe_id"), e.get("version")) not in ((None, None), (row.get("recipe_id"),
                                                                           row.get("version"))):
            bad.append(f"{aid}: ran {e.get('recipe_id')} v{e.get('version')}")
    return "ok — pinned version ran as asked" if not bad else "; ".join(bad)


def _settings(row: dict) -> str:
    for e in (row.get("executed") or {}).values():
        ex = e.get("executed") or {}
        if ex:
            return " ".join(f"{k}={ex[k]}" for k in sorted(ex))[:160]
    return ""


def _result_lines(kind: str, result_path: str) -> list[str]:
    res = _load_json(result_path) if result_path else None
    if res is None:
        return []
    if kind == "test_batch":
        variants = tested_variants(res)
        out = ["", "## Test results", "",
               f"Batch `{res.get('batch')}` · {res.get('summary', '')}", "",
               "Variants (a review gate's \"keep variant K\" means the K-th line):", ""]
        out += [f"- **variant {i}** = `{rid}` v{v}" for i, (rid, v) in enumerate(variants, 1)]
        out += ["", "| variant | version | words | picture | seed | quality | clip (Made) | "
                    "executed settings | automatic check |",
                "|---|---|---|---|---|---|---|---|---|"]
        index = {p: i for i, p in enumerate(variants, 1)}
        for r in res.get("results") or []:
            links = ", ".join(f"[{a}]({MADE_URL.format(id=a)})" for a in r.get("asset_ids") or [])
            out.append("| {} | v{} | {} | {} | {} | {} | {} | {} | {} |".format(
                index.get((r.get("recipe_id"), r.get("version")), "?"), r.get("version"),
                str(r.get("words") or "")[:70].replace("|", "/"), r.get("image") or "—",
                r.get("seed"), r.get("quality"), links or "—", _settings(r) or "—",
                _checks(r)))
        for f in res.get("failed") or []:
            out.append(f"| — | v{f.get('version')} | {str(f.get('words') or '')[:70]} | "
                       f"{f.get('image') or '—'} | {f.get('seed')} | {f.get('quality')} | "
                       f"FAILED | — | {str(f.get('error') or '')[:120]} |")
        return out
    if kind == "research":
        aid = res.get("artifact_id")
        out = ["", "## Research report", "", f"- **Artifact:** `{aid or 'none'}`"]
        if aid:
            try:
                from okuro.sense.artifacts import artifact_get

                body = (artifact_get(aid) or {}).get("body") or ""
            except Exception as exc:  # noqa: BLE001 — the id is still named
                body = f"(could not read the report: {exc})"
            out += ["", body.rstrip()]
        return out
    if kind == "pull":
        out = ["", "## Pull result", ""]
        if res.get("skipped"):
            out.append(f"- **Skipped:** {res['skipped']}")
        for k in ("catalog_id", "path", "bundles", "files", "nodes", "refused", "error"):
            if res.get(k):
                out.append(f"- **{k}:** `{res[k]}`")
        return out
    return []


# ---- the HUMAN summary (Stream B) of a job that wrote no report itself ------
#
# Three streams (owner, 2026-10-04): the engine's wrapper above is agent /
# process data — job id, paths, a log tail — and goes to the Internal tab,
# ALWAYS. When the job wrote no report of its own (pull, test_batch, shell),
# the owner gets this instead: a few plain lines built deterministically from
# the RESULT (no model call), never a log tail or a path on another disk.

def _took(seconds: Optional[float]) -> str:
    if seconds is None or seconds < 0:
        return ""
    s = int(round(seconds))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min"
    return f"{s // 3600} h {s % 3600 // 60} min"


def _gb(n) -> str:
    from okuro.units import size_text

    return size_text(n)


def _model_name(catalog_id: str) -> str:
    from okuro.ai_models.refs import InvalidModelRef, parse_model_ref

    try:
        return parse_model_ref(catalog_id).name
    except InvalidModelRef:
        return (str(catalog_id or "").split(":", 1)[-1].rsplit("/", 1)[-1]) or "the model"


def _first_sentence(text: str) -> str:
    t = " ".join(str(text or "").split())
    for stop in (". ", ": "):
        if stop in t:
            t = t.split(stop, 1)[0]
    return t.rstrip(".") or "Step"


def user_summary(subtask, run: dict) -> tuple[str, str, str]:
    """(title, summary, body) of the owner's document for a job step whose
    job wrote no report of its own. Deterministic; reads only the result.
    The body carries no heading — the viewer shows the title above it."""
    kind = str(run.get("kind") or "")
    res = _load_json(run.get("result_path") or "") or {}
    took = _took(_elapsed_s(run.get("started_at") or ""))
    took_line = [f"Took {took}."] if took else []

    if kind == "pull":
        name = _model_name(res.get("catalog_id") or "")
        files = [str(f) for f in res.get("files") or []]
        nodes = res.get("nodes")
        node_line = []
        if isinstance(nodes, dict) and nodes.get("installed"):
            node_line = [f"Node packs installed: {len(nodes['installed'])}."]
        elif isinstance(nodes, dict) and nodes.get("error"):
            node_line = [f"Node packs could not be installed: {nodes['error']}"]
        if res.get("skipped"):
            title = f"{name} was already installed — nothing downloaded"
            body = [f"Nothing was downloaded: {res['skipped']}."] + node_line + took_line
            return title, title, "\n".join(f"- {b}" for b in body)
        size = _gb(res.get("bytes")) if res.get("bytes") else ""
        title = f"{name} is downloaded" + (f" — {size}" if size else "")
        where = res.get("dest") or (res.get("bundles") or [""])[0]
        body = [
            f"{len(files)} file(s)" + (f", {size}" if size else "") + ": "
            + (", ".join(files[:6]) + (" …" if len(files) > 6 else "") if files else "none listed"),
            f"Stored in {where}." if where else "",
        ] + node_line + took_line
        return title, title, "\n".join(f"- {b}" for b in body if b)

    if kind == "service_install":
        # W6 — what the install MEASURED, per step
        size = _gb(res.get("bytes")) if res.get("bytes") else "0 GB"
        title = f"{res.get('service') or 'The model service'} is installed — {size} downloaded"
        body = [f"{st.get('kind')} {st.get('target')}: {_gb(st.get('bytes') or 0)}"
                for st in res.get("steps") or []] + took_line
        return title, title, "\n".join(f"- {b}" for b in body if b)

    if kind == "test_batch":
        results = res.get("results") or []
        failed = res.get("failed") or []
        quality = ""
        for r in results + failed:
            quality = str(r.get("quality") or "")
            if quality:
                break
        label = {"quick": "Quick test", "best": "Best test"}.get(quality, "Test")
        made = sum(len(r.get("asset_ids") or []) for r in results)
        title = f"{label}: {len(results)} of {len(results) + len(failed)} runs done" + (
            f", {len(failed)} failed" if failed else "")
        lines: list[str] = []
        variants = tested_variants(res)
        if variants:
            lines += ["Rate the clips in Made, then answer the review question.", ""]
        # Several Recipes (e.g. Draw and Edit of one model) are not variants
        # of one another: each is named as its own Recipe.
        several = len({rid for rid, _ in variants}) > 1
        for k, (rid, ver) in enumerate(variants, 1):
            mine = [r for r in results if (r.get("recipe_id"), r.get("version")) == (rid, ver)]
            links = [f"[clip {i}]({MADE_URL.format(id=a)})"
                     for i, a in enumerate((a for r in mine for a in r.get("asset_ids") or []), 1)]
            lines.append((f"- **Recipe** `{rid}` v{ver}" if several
                          else f"- **Variant {k}** = `{rid}` v{ver}")
                         + f" — {len(mine)} run(s)" + (f": {', '.join(links)}" if links else ""))
        if failed:
            lines += ["", f"{len(failed)} run(s) failed — the details are in the Internal tab."]
        lines += ["", *took_line] if took_line else []
        summary = f"{title}; {made} clip(s) in Made"
        return title, summary, "\n".join(lines).rstrip()

    # shell, gpu and any other kind: one line
    title = _first_sentence(getattr(subtask, "description", "") or "") or f"{kind} step"
    line = "Done" + (f" in {took}" if took else "") + "."
    return title, f"{title} — {line}", line


def review_aid_doc(task, subtask, run: dict, *, done_line: str = "",
                   port=None) -> tuple[str, Optional[dict]]:
    """The REVIEW AID of a done test_batch step, written as the owner's
    document: ``(artifact id, gate view)`` or ``("", None)``.

    The unit built it next to its result (result ``review_aid`` = aid.json);
    a batch from before that is measured here, once. Fail-soft everywhere —
    the deterministic user_summary is the fallback."""
    import json

    if str(run.get("kind") or "") != "test_batch":
        return "", None
    res = _load_json(run.get("result_path") or "")
    if not res or not (res.get("results") or []):
        return "", None
    try:
        from okuro.media.review_aid import aid as A

        doc = None
        path = str(res.get("review_aid") or "")
        if path and Path(path).is_file():
            doc = json.loads(Path(path).read_text(encoding="utf-8"))
        # a Try made inside an isolation: its results never leave its store —
        # the aid is text only, no sheet goes into okuro's image store
        isolated = bool(request_isolation(task))
        if not doc and not isolated:
            # measured here, once — never for an isolated run: this process
            # reads okuro.db, where none of its results are
            from okuro.jobs.make_test_batch import review_aid_dir
            from okuro.media.review_aid.ports import LocalPort

            work = review_aid_dir(str(run.get("id") or "")) or (
                Path(str(run.get("result_path"))).with_suffix(".review"))
            doc = A.build(res, port=port or LocalPort(), work_dir=work)
        if not doc:
            return "", None
        aid, view = A.write_artifact(
            doc, task_id=task.id, subtask_id=subtask.id, images=not isolated,
            done_line=(done_line + ". Rate the results in Made, then answer the review "
                       "question.") if done_line else "",
            source=f"okuro review aid — test_batch job {run.get('id')} (task {task.id}, "
                   f"step {subtask.id})",
            created_by="okuro-job-step")
    except Exception as exc:  # noqa: BLE001 — the plain summary still lands
        logger.warning("[%s] review aid not written: %r", subtask.id, exc)
        return "", None
    if not aid or aid.startswith("REJECTED"):
        logger.warning("[%s] review aid refused: %s", subtask.id, aid)
        return "", None
    return aid, view


def rebuild_isolated_review_aids(tasks_dir: Optional[Path] = None) -> list[dict]:
    """One-off backfill (isolated-try-deck, 2026-11-02): every done test step of a
    run whose Try was made inside an isolation gets its review aid written
    again — text only, no sheet in okuro's image store — and its question
    points at it. Returns ``[{task, step, old, new}]``; a step that cannot be
    rebuilt is listed with ``error``."""
    from okuro.orchestrator.state import load_task, update_subtask

    if tasks_dir is None:
        from okuro.orchestrator.api.main import TASKS_DIR as tasks_dir  # noqa: N811
    out: list[dict] = []
    for d in sorted(Path(tasks_dir).iterdir()) if Path(tasks_dir).is_dir() else []:
        if not (d / "task.yaml").is_file():
            continue
        try:
            task = load_task(d.name, Path(tasks_dir))
            if not request_isolation(task):
                continue
        except Exception:  # noqa: BLE001 — not an onboarding run, or unreadable
            continue
        for phase in task.phases or []:
            for st in phase.subtasks or []:
                run = dict(getattr(st, "job_run", None) or {})
                if st.status != "done" or run.get("kind") != "test_batch":
                    continue
                _t, u_summary, _b = user_summary(st, run)
                sid, view = review_aid_doc(task, st, run, done_line=u_summary)
                if not sid:
                    out.append({"task": task.id, "step": st.id, "old": run.get("summary_id"),
                                "error": "the review aid could not be built"})
                    continue
                old = run.get("summary_id")
                run["summary_id"] = sid
                if view:
                    run["review_aid"] = view
                update_subtask(task.id, st.id, {"job_run": run}, Path(tasks_dir))
                out.append({"task": task.id, "step": st.id, "old": old, "new": sid})
    return out


def user_doc_of(subtask) -> str:
    """The owner-facing artifact of a job step, or ``""``: the job's own
    report, else the deterministic summary settle_done wrote for it."""
    from types import SimpleNamespace

    from okuro.orchestrator.gate_subject import own_report_of

    run = getattr(subtask, "job_run", None) or {}
    return (str(run.get("report_id") or "")
            or own_report_of(SimpleNamespace(job_run=run))
            or str(run.get("summary_id") or ""))


def settle_done(task, subtask, cond: dict, tasks_dir: Path) -> bool:
    """A done job → Stream B artifact + Stream A handover (outcome=success)
    → subtask ``done``. Idempotent per job: the written ids are kept on
    ``job_run`` so a crash mid-way never writes the pair twice. Returns False
    (subtask left ``waiting_job``) when the brain refused a write — the engine
    then routes it through handle_failure."""
    from okuro.orchestrator.state import append_log, update_subtask
    from okuro.sense.artifacts import artifact_list, artifact_write
    from okuro.sense.role_handover import read_role_handover, write_role_handover

    run = dict(getattr(subtask, "job_run", None) or {})
    for k in _COND_KEYS:
        if k in cond:
            run[k] = cond[k]
    # Re-plan primitive — a job signals through a file it wrote:
    # {task_dir}/replan/<subtask id>.json. Lifted into the handover below and
    # captured as a signal for the phase review. Opt-in only (a drawn node's
    # ``replan: true``); a file from a step that may not signal is ignored.
    from okuro.orchestrator import replan as _replan
    replan_req = (_replan.read_job_request(tasks_dir, task.id, subtask.id,
                                           getattr(subtask, "node_id", "") or "")
                  if _replan.allowed(task, subtask) else None)
    title, summary, body = _report(subtask, run)
    # DOCUMENTS — three streams. The engine's wrapper (job id, paths, log
    # tail) is agent/process data and ALWAYS goes to the Internal tab
    # (audience agent). The owner's document is the job's OWN report when it
    # wrote one (research: the agent's ARTIFACT_ID line, tagged to this step),
    # else a short deterministic summary of the result (user_summary).
    from types import SimpleNamespace

    from okuro.orchestrator.gate_subject import own_report_of

    own = run.get("report_id") or own_report_of(SimpleNamespace(job_run=run))
    try:
        if own and not run.get("report_id"):
            from okuro.sense.artifacts import artifact_attach

            if artifact_attach(own, task_id=task.id, subtask_id=subtask.id):
                run["report_id"] = own
            else:                     # foreign row: the wrapper stays the user doc
                logger.warning("[%s] job report %s could not be tagged to the step",
                               subtask.id, own)
                own = ""
        if not run.get("artifact_id"):
            run["artifact_id"] = artifact_write(
                kind="report", title=title, summary=summary, body=body,
                media_type="text/markdown", task_id=task.id, subtask_id=subtask.id,
                created_by="okuro-job-step", audience="agent")
            update_subtask(task.id, subtask.id, {"job_run": run}, tasks_dir)
        if not own and not run.get("summary_id"):
            u_title, u_summary, u_body = user_summary(subtask, run)
            # A test batch's owner document is its REVIEW AID (comparison
            # sheet, checks, measured differences, recommendation) — the
            # deterministic summary stays the fallback when none can be built.
            sid, aid_view = review_aid_doc(task, subtask, run, done_line=u_summary)
            if aid_view:
                run["review_aid"] = aid_view
            if not sid:
                sid = artifact_write(
                    kind="report", title=u_title, summary=u_summary, body=u_body,
                    media_type="text/markdown", task_id=task.id, subtask_id=subtask.id,
                    created_by="okuro-job-step", audience="user")
            if str(sid).startswith("REJECTED"):
                logger.warning("[%s] job step summary refused: %s", subtask.id, sid)
                return False
            run["summary_id"] = sid
            update_subtask(task.id, subtask.id, {"job_run": run}, tasks_dir)
        if not run.get("handover_id"):
            result_path = run.get("result_path") or ""
            brief = {
                "outcome": "success",
                "summary": summary,
                "produced_files": [result_path] if result_path and os.path.exists(result_path) else [],
                "decisions": [], "open_questions": [],
                "job": {k: run.get(k) for k in ("id", "kind", "exit_code", "log_path", "result_path")},
            }
            if replan_req:
                # The clean request; the raw file and any repairs live in the
                # signal's record (replan.capture), and in replan/*.used.json.
                brief["replan_request"] = _replan.split_request(replan_req)[0]
            hid = write_role_handover(
                subtask_id=subtask.id, from_role=subtask.role or JOB_ROLE, brief=brief,
                task_id=task.id,
                artifact_refs=[run["artifact_id"]] + ([own] if own else [])
                + ([run["summary_id"]] if run.get("summary_id") else []),
                created_by="okuro-job-step")
            if str(hid).startswith("REJECTED"):
                logger.warning("[%s] job step handover refused: %s", subtask.id, hid)
                return False
            run["handover_id"] = hid
            update_subtask(task.id, subtask.id, {"job_run": run}, tasks_dir)
    except Exception as exc:  # noqa: BLE001 — the engine's retry path decides
        logger.warning("[%s] job step brain write failed: %r", subtask.id, exc)
        return False

    # The same two checks _finalize_subtask makes, against the rows just written.
    ho = read_role_handover(subtask_id=subtask.id, task_id=task.id) or {}
    if not artifact_list(task_id=task.id, subtask_id=subtask.id, limit=1) or \
            ((ho.get("brief") or {}).get("outcome") != "success"):
        logger.warning("[%s] job step streams not readable after write", subtask.id)
        return False

    if replan_req and replan_req["kind"] == "blocked":
        # The job ran, but what it found means its step cannot do its work
        # here: set aside (superseded), never a failure, signal for review.
        update_subtask(task.id, subtask.id, {"job_run": run}, tasks_dir)
        _replan.capture(task, subtask, replan_req, tasks_dir)
        append_log(task.id, {"type": "job_step_done", "subtask": subtask.id,
                             "job_id": run.get("id"), "artifact_id": run.get("artifact_id"),
                             "replan": "blocked"}, tasks_dir)
        return True

    started = run.get("started_at") or ""
    _emit_activity(task.id, subtask, tasks_dir, run)
    update_subtask(task.id, subtask.id, {
        "status": "done",
        "completed_at": _now_iso(),
        "duration": max(0.0, _elapsed_s(started) or 0.0),
        **agent_record(run.get("kind") or "", run.get("result_path") or ""),
        "output_summary": summary[:500],
        "error": "",
        "not_before": "",
        "job_run": run,
    }, tasks_dir)
    append_log(task.id, {"type": "job_step_done", "subtask": subtask.id, "job_id": run.get("id"),
                         "artifact_id": run.get("artifact_id")}, tasks_dir)
    if replan_req and replan_req["kind"] == "findings":
        _replan.capture(task, subtask, replan_req, tasks_dir)
    _end_run_if_asked(task.id, subtask, run, tasks_dir)
    return True


#: Job kinds whose DONE result may end the run (``result.end_run.reason``):
#: a served kind's activation that proved nothing, or research that does not
#: answer the research contract (the honest exit, with okuro's own reason) — done work with a reason, never a failure the recovery
#: ladder asks about. The v3 fit stays listed for runs that started before it
#: became the agent's context (it no longer writes end_run).
ENDS_RUN_KINDS = ("onboarding_fit", "onboarding_activation", "onboarding_research")


def end_run_reason(run: dict) -> str:
    """The ``end_run.reason`` a done job of an :data:`ENDS_RUN_KINDS` kind
    wrote into its result, or ""."""
    import json

    if str(run.get("kind") or "") not in ENDS_RUN_KINDS or not run.get("result_path"):
        return ""
    try:
        res = json.loads(Path(run["result_path"]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    end = res.get("end_run") if isinstance(res, dict) else None
    return str(end.get("reason") or "").strip() if isinstance(end, dict) else ""


def _end_run_if_asked(task_id: str, subtask, run: dict, tasks_dir: Path) -> list[str]:
    """Skip every step (and gate: no card) after ``subtask``'s phase when its
    job ended the run, with the reason; returns the skipped subtask ids."""
    from okuro.orchestrator.gate_effects import _skip_phase
    from okuro.orchestrator.state import (
        _locked_task_dir, append_log, load_task, save_plan, update_subtask,
    )

    reason = end_run_reason(run)
    if not reason:
        return []
    skipped: list[str] = []
    with _locked_task_dir(task_id, tasks_dir):
        task = load_task(task_id, tasks_dir)
        own = int(getattr(subtask, "phase", 0) or str(subtask.id).split(".")[0])
        for ph in task.phases:
            if int(ph.id) > own:
                skipped += _skip_phase(ph, f"run ended: {reason}")[0]
        save_plan(task, tasks_dir)
    update_subtask(task_id, subtask.id, {"job_run": {**run, "end_run": reason}}, tasks_dir)
    append_log(task_id, {"type": "run_ended_by_job", "subtask": subtask.id,
                         "job_id": run.get("id"), "reason": reason[:500],
                         "skipped": skipped}, tasks_dir)
    return skipped


#: Id of the question a pull stopped at the owner's byte cap asks when its
#: step had no download question of its own.
SIZE_GATE_PREFIX = "gate-consent-size-"


def _gb_text(n_bytes) -> str:
    from okuro.units import gb_text

    return gb_text(n_bytes)


def settle_over_cap(task, subtask, cond: dict, tasks_dir: Path) -> bool:
    """O3 = C — a pull stopped at the owner's byte cap is a QUESTION, not a
    failure. When the job's result carries ``over_cap`` and the step's
    question slot is free (no gate, or an answered download question): the
    real size is written into the step's args (``authority.MEASURED_KEY`` —
    None when the source publishes none), the step goes back to pending, and
    its phase's download question is asked AGAIN, owner-only — "allow up to
    M GB more" (the owner enters M; O9 = A) when bytes passed the cap or the
    full size is unknown, else "allow the listed size" — or stop: a new
    decision bound to that cap and the step's subject (D2 = A).
    The partial file stays. Returns False otherwise (normal failure)."""
    from okuro.orchestrator import authority as _auth
    from okuro.orchestrator.state import (
        DecisionGate, DecisionGateOption, _locked_task_dir, append_log, load_task,
        save_plan,
    )

    run = dict(getattr(subtask, "job_run", None) or {})
    if str(run.get("kind") or job_spec(subtask).get("kind") or "") not in CAPPED_KINDS:
        return False
    path = run.get("result_path") or cond.get("result_path") or ""
    over = ((_load_json(path) if path else None) or {}).get("over_cap")
    if not isinstance(over, dict) or not over.get("cap_bytes"):
        return False
    with _locked_task_dir(task.id, tasks_dir):
        t = load_task(task.id, tasks_dir)
        own = next((p for p in t.phases if any(s.id == subtask.id for s in p.subtasks)), None)
        if own is None:
            return False
        # The same slot rule as a refused start (owner, 2026-10-12): the
        # step's own slot, else the question that allowed this pull on its
        # earlier step, else the nearest earlier free slot.
        basis = str((run.get("consent") or {}).get("basis") or "")
        covering = basis[len("gate:"):] if basis.startswith("gate:") else ""
        from types import SimpleNamespace

        phase, old = _reask_slot(t, own, SimpleNamespace(gate_id=covering), _auth.CONSENT)
        if phase is None:
            return False                     # nowhere to ask: a failure
        if old is not None and not (old.status == "resolved"
                                    and _auth.gate_invariant(old) == _auth.CONSENT):
            return False                     # the slot holds another question: a failure
        st = next(s for s in own.subtasks if s.id == subtask.id)
        from okuro.units import gb_of, stamped

        need = over.get("needed_bytes")
        measured = round(gb_of(need), 2) if need else None
        job = dict(st.job or {})
        prev = {k: v for k, v in dict(job.get("args") or {}).items() if k != _auth.ALLOWED_KEY}
        job["args"] = stamped({**prev, _auth.MEASURED_KEY: measured})
        st.job = job
        st.status = "pending"
        written = int(over.get("written_bytes") or 0)
        consent = dict(run.get("consent") or {})
        if consent:
            consent = stamped({**consent, "gb": round(gb_of(written), 3)})   # what it really used
        st.job_run = {**run, "consent": consent, "over_cap": dict(over)}
        subj = _auth.job_subject(job["args"])
        name = (f"the {subj['service']} install" if subj.get("service")
                else _model_name(subj.get("catalog_id") or "the model"))
        # O9 = A — bytes passed the cap, or the full size is unknown: the
        # owner names how many GB more (a number, never unlimited). Only a
        # listed size that would not fit (nothing passed) offers that size.
        if bool(over.get("passed")) or not need:
            size = (f"it lists {_gb_text(need)}, but more came" if need
                    else "okuro cannot tell its full size")
            prompt = (f"The download of {name} passed what you allowed "
                      f"({_gb_text(over['cap_bytes'])}): {size}. {_gb_text(written)} are "
                      "downloaded and kept. How many GB more may okuro download?")
            allow = DecisionGateOption(id="allow_more", label="Allow up to … GB more",
                                       effect="continue", amount=_auth.AMOUNT_GB)
        else:
            prompt = (f"The download of {name} is bigger than you allowed in advance "
                      f"({_gb_text(over['cap_bytes'])}): it needs {_gb_text(need)}. "
                      f"{_gb_text(written)} are downloaded and kept. Allow the real size?")
            allow = DecisionGateOption(id="allow", label=f"Allow {_gb_text(need)}",
                                       effect="continue")
        # The SAME question slot is asked again (its earlier answer stays in
        # the ADRs; decision_of reads the newest): a decision_ref that names
        # it — the onboarding flow's draft Module — then reads the owner's
        # new answer. A step without a question gets its own.
        phase.decision_gate = DecisionGate(
            id=(old.id if old is not None else f"{SIZE_GATE_PREFIX}{subtask.id}"),
            prompt=prompt,
            invariant=_auth.CONSENT, options=[
                allow, DecisionGateOption(id="stop", label="Stop", effect="stop")])
        if getattr(own, "status", "") in ("done", "completed"):
            own.status = "pending"
        save_plan(t, tasks_dir)
    append_log(task.id, {"type": "job_step_over_cap", "subtask": subtask.id,
                         "job_id": run.get("id"), "gate_id": phase.decision_gate.id,
                         **{k: over.get(k) for k in ("written_bytes", "cap_bytes",
                                                     "needed_bytes")}}, tasks_dir)
    return True


#: Id of the question asked on a step whose download no question covered.
REASK_GATE_PREFIX = "gate-consent-ask-"
#: The first line of a question asked again.
REASK_HEAD = "Asked again: "


def _reask_slot(t, phase, exc, inv: str):
    """``(phase, gate or None)`` where the step's question is asked again, or
    ``(None, None)``. One question slot per phase, no new slot model:

    1. the step's own slot, when it is free or holds the question that
       covered the step (that invariant, or a legacy drawn gate);
    2. else the question the refusal names (``exc.gate_id``) — the one that
       covered the step from an earlier step — on its own step;
    3. else the nearest earlier step with a free slot (a per-part question
       there covers the step: nothing with that invariant lies between)."""
    from okuro.orchestrator import authority as _auth
    from okuro.orchestrator.gate_identity import holders, phase_of

    old = phase.decision_gate
    covering = str(getattr(exc, "gate_id", "") or "")
    at = getattr(exc, "gate_phase", None)
    # The covering question: the gate on the step the refusal names, else
    # the one its id names up to this step (a re-planned task can hold
    # several gates under one id).
    named = None
    if covering:
        named = (next((p for p in holders(t, covering) if p.id == at), None)
                 if at is not None else phase_of(t, covering, upto=phase.id))
    if old is None or _auth.gate_invariant(old) == inv or (
            named is not None and named.id == phase.id):
        return phase, old
    if named is not None and named.id < phase.id:
        return named, named.decision_gate
    earlier = sorted((p for p in t.phases if p.id < phase.id), key=lambda p: p.id, reverse=True)
    if not covering:
        for p in earlier:
            if p.decision_gate is None:
                return p, None
    return None, None


def reask_consent(task, subtask, exc, tasks_dir: Path) -> Optional[str]:
    """A guarded job refused at start (``replan.InvariantRefused``) is a
    QUESTION for the owner, never a failed part (owner, 2026-10-12: "never a
    permanent failure with Retry/Override"). Recurring runs too: the run
    parks needs-you (D1c = A); the autopilot never answers it.

    The question that covers the step is asked again, owner-only, in the
    slot :func:`_reask_slot` picks: an existing question under its SAME id —
    its earlier answer stays in the ADRs and a new answer is bound to the
    subject as it is now — or a per-part question (``gate-consent-ask-<part>``)
    where none exists. The question says what changed (``DecisionGate.reask``,
    the refusal's ``why``). The part goes back to pending; nothing is retried,
    nothing is failed; ``state.plan_dispatch`` holds it while the question is
    open. Returns the question's id, or None — the owner answered stop (the
    owner's own answer, not a dead end), or no slot exists (a step whose own
    slot holds another question with every earlier slot taken and no
    covering question) — and the caller fails the part as before."""
    from okuro.orchestrator import authority as _auth
    from okuro.orchestrator.state import (
        DecisionGate, DecisionGateOption, _locked_task_dir, append_log, load_task,
        save_plan,
    )

    inv = str(getattr(exc, "invariant", "") or _auth.CONSENT)
    why = str(getattr(exc, "why", "") or "").strip() or str(exc)
    with _locked_task_dir(task.id, tasks_dir):
        t = load_task(task.id, tasks_dir)
        own = next((p for p in t.phases if any(s.id == subtask.id for s in p.subtasks)), None)
        if own is None:
            return None
        phase, old = _reask_slot(t, own, exc, inv)
        if phase is None:
            return None                       # nowhere to ask: see the docstring
        if old is not None and old.status == "resolved":
            d = _auth.decision_of(t, old.id, phase.id) or {}
            if d.get("stop"):
                return None                   # the owner said stop: never nag
        st = next(s for s in own.subtasks if s.id == subtask.id)
        st.status = "pending"
        st.error = ""
        if old is None:
            args = _auth.effective_args(st)
            if inv == _auth.CONSENT:
                subject = _auth.job_subject(args)
                gb = _auth.download_gb(args)
                size = f"{gb:.2f} GB" if gb else "size unknown — okuro does not start it"
                what = (f"Download {_model_name(subject['catalog_id'])}"
                        f"{(' / ' + subject['file']) if subject['file'] else ''} ({size})"
                        + (f" with node packs {', '.join(subject['nodes'])}"
                           if subject['nodes'] else "") + "?")
                go, stop = "Download it", "Stop, download nothing"
            else:
                kind = str((st.job or {}).get("kind") or "job")
                what = f"Allow the {kind} job of step {st.id} ({inv})?"
                go, stop = "Allow it", "Stop, run nothing"
            from okuro.orchestrator.gate_identity import fresh_id, taken_ids

            gate = DecisionGate(
                id=fresh_id(f"{REASK_GATE_PREFIX}{subtask.id}", taken_ids(t)),
                prompt=f"{REASK_HEAD}{why}\n{what}",
                invariant=inv, reask=why, options=[
                    DecisionGateOption(id="go", label=go, effect="continue"),
                    DecisionGateOption(id="stop", label=stop, effect="stop")])
        elif old.status == "pending":
            gate = old                        # already asked again: one question
            if not gate.reask:
                gate.reask = why
        else:
            prompt = str(old.prompt or "")
            if prompt.startswith(REASK_HEAD):
                prompt = prompt.split("\n", 1)[1] if "\n" in prompt else ""
            old.prompt = f"{REASK_HEAD}{why}\n{prompt}".rstrip()
            old.reask = why
            old.status = "pending"
            old.selected_option_id = ""
            old.selected_rationale = ""
            old.resolved_at = ""
            gate = old
        phase.decision_gate = gate
        if phase is own and getattr(own, "status", "") in ("done", "completed", "blocked_review"):
            own.status = "pending"
        elif getattr(own, "status", "") == "blocked_review":
            own.status = "pending"
        save_plan(t, tasks_dir)
    append_log(task.id, {"type": "consent_reasked", "subtask": subtask.id,
                         "gate_id": gate.id, "step": phase.id, "why": why[:500]}, tasks_dir)
    return gate.id


def args_sig(kind: str, args: dict) -> str:
    """What a job attempt was asked to do: its kind + args (sha256)."""
    import hashlib
    import json

    blob = json.dumps({"kind": kind, "args": args}, sort_keys=True, separators=(",", ":"),
                      default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def failure_sig(run: dict, result: Optional[dict] = None) -> Optional[str]:
    """One failed attempt: its args + the job's OWN error (sha256) — two
    attempts with the same signature failed the same way on the same input.
    None when the attempt did not fail with a reason of its own, or predates
    ``args_sig``."""
    import hashlib

    from okuro.jobs.failure import plain_job_error

    if not run.get("args_sig"):
        return None
    if result is None:
        path = run.get("result_path") or ""
        result = _load_json(path) if path else None
    if not result or not int(result.get("exit_code") or 0):
        return None
    own = plain_job_error(result)
    if not own:
        return None
    return hashlib.sha256(f"{run['args_sig']}\n{own}".encode("utf-8")).hexdigest()


def failure_result(subtask, cond: dict, *, no_deliverable: bool = False) -> dict:
    """The handle_failure result for a failed / cancelled / missing job.

    The error names the job's OWN reason (its result's typed reason /
    summary), never only the runner's "exit 1" — the owner's card reads it
    (``plain_reason``). Typed permanent, or the same failure twice on the
    same input (:func:`failure_sig`, cause ``repeated``), ends the retry
    ladder at once; a failure its kind typed transient keeps it."""
    run = dict(getattr(subtask, "job_run", None) or {})
    path = run.get("result_path") or cond.get("result_path") or ""
    res = None if no_deliverable or not path else _load_json(path)
    own = ""
    if not no_deliverable:
        from okuro.jobs.failure import plain_job_error

        own = plain_job_error(res)
    if no_deliverable:
        err = (f"job {run.get('id')} finished but its artifact / handover could not be "
               "written to the brain")
    else:
        err = (f"{run.get('kind') or 'job'} job {run.get('id') or cond.get('job_id') or '?'} "
               f"{cond.get('state')}"
               + (f" ({cond['reason']})" if own and cond.get("reason") else "")
               + f": {own or cond.get('reason') or 'no reason given'}")
    out = {"success": False, "output": _tail(run.get("log_path"))[-1500:], "duration": 0.0,
           "cli": "job", "model": "", "error": err,
           "failure_kind": "no_deliverable" if no_deliverable else "job"}
    if own:
        out["plain_reason"] = own
    if not no_deliverable:
        # F4 — permanent vs transient, from the ONE classification point.
        from okuro.jobs.failure import PERMANENT, REPEATED, Failure, classify_job, typed

        verdict = classify_job(run.get("kind") or "", cond, res)
        if not verdict.permanent and typed(res or {}) is None:
            sig = failure_sig(run, res)
            if sig and sig == run.get("prev_failure"):
                # nothing changed between the attempts and the job failed the
                # same way: a third attempt runs into the same wall
                verdict = Failure(PERMANENT, REPEATED,
                                  f"it failed the same way twice on the same input — {own}")
        if verdict.permanent:
            out.update(failure_kind=verdict.cls, failure_cause=verdict.cause,
                       error=verdict.reason or err, job_error=err)
    return out


def start_failure_result(exc: BaseException) -> dict:
    from okuro.jobs.failure import classify_start_error

    out = {"success": False, "output": "", "duration": 0.0, "cli": "job", "model": "",
           "error": f"job could not start: {exc}", "failure_kind": "job"}
    from okuro.orchestrator.replan import InvariantRefused

    if isinstance(exc, InvariantRefused):
        # An owner invariant, not the spec: say so plainly, and never retry —
        # a retry cannot answer for the owner.
        from okuro.jobs.failure import PERMANENT

        out.update(failure_kind=PERMANENT, failure_cause="consent", error=str(exc))
        return out
    verdict = classify_start_error(exc)
    if verdict.permanent:
        out.update(failure_kind=verdict.cls, failure_cause=verdict.cause, error=verdict.reason)
    return out


# ---- park --------------------------------------------------------------------

def park(task, tasks_dir: Path) -> None:
    """Persist the awaiting of kind ``job`` (status → waiting_user, the
    coupling every engineless park shares). The caller then exits the engine
    through the SAME park path a headless gate uses."""
    from okuro.orchestrator.gate_messages import humanize_gate
    from okuro.orchestrator.state import set_awaiting

    ws = waiting(task)
    if not ws:
        return
    jobs = [{"subtask_id": st.id, "id": (st.job_run or {}).get("id", ""),
             "kind": (st.job_run or {}).get("kind", ""),
             "state": (st.job_run or {}).get("state", "")} for st in ws]
    gm = humanize_gate(AWAITING_KIND, "", {
        "phase_id": getattr(ws[0], "phase", "?"),
        "subtask_id": ws[0].id if len(ws) == 1 else "",
        "count": len(ws),
        "raw_reason": "; ".join(f"{j['subtask_id']}: {j['kind']} job {j['id']} {j['state']}"
                                for j in jobs),
    })
    set_awaiting(task, tasks_dir, kind=AWAITING_KIND, message=gm.to_message(),
                 endpoint=f"/api/tasks/{task.id}/snapshot", method="GET",
                 payload={"jobs": jobs, "presentation": gm.to_presentation()})


def stop_jobs(task_id: str, tasks_dir: Path, *, note: str) -> list[dict]:
    """B8 (I04) — the run ended (an owner stop): cancel every unsettled job
    of it — its job steps AND jobs an agent started for it — and record the
    stop on each job step (``job_run``, this module's own field). Returns
    ``[{job_id, kind, subtask_id, state}]`` with the state each was in."""
    from okuro.orchestrator.state import load_task, update_subtask

    stopped = _jobs().cancel_for_task(task_id)
    if not stopped:
        return []
    ids = {j["id"] for j in stopped}
    now = _now_iso()
    try:
        task = load_task(task_id, tasks_dir)
        for ph in task.phases:
            for st in ph.subtasks:
                run = dict(getattr(st, "job_run", None) or {})
                if run.get("id") in ids:
                    run.update(state="cancelled", reason=f"stopped with the task — {note}",
                               since=now)
                    update_subtask(task_id, st.id, {"job_run": run}, tasks_dir)
    except Exception as exc:  # noqa: BLE001 — the jobs are stopped either way
        logger.warning("[%s] stop_jobs: job steps not updated: %r", task_id, exc)
    return [{"job_id": j["id"], "kind": j.get("kind") or "", "subtask_id": j.get("subtask_id") or "",
             "state": j.get("state") or ""} for j in stopped]


def tasks_awaiting_jobs(tasks_dir: Path) -> Iterable[str]:
    """Task ids whose task.yaml carries an awaiting of kind ``job``. A
    substring pre-filter keeps the scan cheap; the parse decides."""
    from okuro.orchestrator.yamlfast import yload

    try:
        dirs = sorted(p for p in Path(tasks_dir).iterdir() if p.is_dir())
    except OSError:
        return []
    out = []
    for d in dirs:
        ty = d / "task.yaml"
        try:
            text = ty.read_text()
        except OSError:
            continue
        if "kind: job" not in text:
            continue
        try:
            data = yload(text) or {}
        except Exception:  # noqa: BLE001
            continue
        aw = data.get("awaiting")
        if isinstance(aw, dict) and aw.get("kind") == AWAITING_KIND:
            out.append(d.name)
    return out


__all__ = ["AWAITING_KIND", "JOB_ROLE", "MADE_URL", "TEMPLATED_KINDS", "WAITING_JOB",
           "failure_result", "job_role", "job_spec", "park", "resolve_args", "template_job",
           "template_texts", "tested_variants", "used_args_path",
           "poll", "reask_consent", "settle_done", "start", "start_failure_result", "stop_jobs",
           "tasks_awaiting_jobs",
           "validate_job_spec", "waiting"]
