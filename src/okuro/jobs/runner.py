# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The durable job runner. A job runs as a transient systemd USER unit
#          okuro-job-<id> (parent = systemd, so it survives the API, the engine
#          and the agent that started it, and every auto-deploy). GPU kinds wrap
#          the command in `okuro gpu run`. Liveness = `systemctl --user show`;
#          the exit code is written by a tiny sh shim to <jobs dir>/<id>.rc so
#          it outlives --collect. reconcile() settles finished units and
#          launches due re-queued jobs; it never starts one in 03:30–06:30.
#          cancel also cancels the Make jobs the job asked for (make.cancel_for_job).
# index: quiet window: in_quiet_window / quiet_end | class Systemd | def unit_name |
#        def launch_argv | def classify | class JobRunner (start, launch, state,
#        wait_condition, cancel, unsettled_for_task, cancel_for_task, reconcile) |
#        module API: start / state / wait_condition / cancel / cancel_for_task / reconcile
# AGENT_HEADER_END -->
"""Durable jobs: one row in ``jobs``, one systemd user unit per run.

Why a transient SERVICE and not a child process: ``okuro gpu run`` gives its
command ``PR_SET_PDEATHSIG`` and makes itself the lease holder (memory
4c8ab40d). Started inline by an agent, the job dies with the agent (subtask
timeout 1200 s) or with the API on an auto-deploy. Started as
``systemd-run --user --unit okuro-job-<id>``, its parent is systemd; nobody's
death but the unit's own ends it.

Contract the engine uses in O5::

    from okuro import jobs
    jid = jobs.start("gpu", {"cmd": [...], "name": "wan-i2v", "vram_gb": 40},
                     task_id=t, subtask_id=s)
    jobs.wait_condition(jid)   # {"settled": bool, "state", "exit_code", ...}

Outcomes (``classify``):

=========================  =====================================
precheck reason            refused at start (JobRefused), no row
exit 0                     done
exit 79 / 75 / 69 (gpu)    requeued, not_before = now + backoff
exit 78 (test_batch)       requeued, not_before = 06:30 (quiet window)
non-zero + GPU-wait log    requeued (a "timed out" while VRAM is held)
exit 2 (gpu)               failed, "never fits"
other non-zero             failed
unit gone, no exit file    requeued (lost) up to LOST_MAX, then failed
=========================  =====================================

The quiet window 03:30–06:30 (local time, the system zone — Europe/Zurich on
the host) is a hard rule: no job STARTS inside it; it is re-queued with
not_before = 06:30. A job already running is not stopped.
"""

from __future__ import annotations

import logging
import os
import re
import shlex
import subprocess
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from okuro.clock import utc_iso
from okuro.inference.gpu_policy import in_window
from okuro.jobs import store as S
from okuro.jobs.kinds import UNTIL_QUIET_END, JobRefused, Kind, get_kind, normalize_args

log = logging.getLogger("okuro.jobs.runner")

#: Quiet window (local wall clock): no job starts in [start, end).
QUIET_START = (3, 30)
QUIET_END = (6, 30)
#: a job whose unit vanished without writing its exit code fails on the LOST_MAX-th time
LOST_MAX = 3
UNIT_PREFIX = "okuro-job-"
#: environment a job unit inherits from its starter (a user unit starts with
#: the user manager's environment, not the caller's)
PASS_ENV = ("OKURO_HOME", "OKURO_CONFIG", "PATH", "HOME", "LANG")
_LOG_TAIL_BYTES = 8192

Clock = Callable[[], float]


# ---- quiet window ----------------------------------------------------------

def _local(ts: float, tz: Optional[str]) -> datetime:
    if tz:
        from zoneinfo import ZoneInfo

        return datetime.fromtimestamp(ts, ZoneInfo(tz))
    return datetime.fromtimestamp(ts, timezone.utc).astimezone()   # the system zone


def in_quiet_window(ts: float, tz: Optional[str] = None) -> bool:
    t = _local(ts, tz)
    return in_window((t.hour, t.minute), QUIET_START, QUIET_END)


def quiet_end(ts: float, tz: Optional[str] = None) -> float:
    """Epoch of the next QUIET_END (06:30 local) at or after ``ts``.

    DST note: Zurich switches at 02:00/03:00, before 03:30, so the offset at
    03:30 and at 06:30 is the same on every day; for a zoneinfo tz the end is
    built in that zone and is exact anyway."""
    t = _local(ts, tz)
    end = t.replace(hour=QUIET_END[0], minute=QUIET_END[1], second=0, microsecond=0)
    if end <= t:
        end = end + timedelta(days=1)
    if tz:
        from zoneinfo import ZoneInfo

        end = end.replace(tzinfo=ZoneInfo(tz))   # re-resolve the offset for that date
    return end.timestamp()


def _iso(ts: float) -> str:
    return utc_iso(datetime.fromtimestamp(ts, timezone.utc))


def _epoch(iso: Optional[str]) -> float:
    if not iso:
        return 0.0
    return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


# ---- systemd ---------------------------------------------------------------

def unit_name(job_id: str) -> str:
    return f"{UNIT_PREFIX}{job_id}"


class Systemd:
    """The two systemd verbs the runner needs. ``run`` is injectable so tests
    use a fake systemctl / systemd-run."""

    def __init__(self, run: Callable = subprocess.run):
        self._run = run

    def start(self, argv: list[str]) -> tuple[int, str]:
        p = self._run(argv, capture_output=True, text=True, timeout=30)
        return p.returncode, (p.stderr or p.stdout or "").strip()

    def show(self, unit: str) -> dict:
        """``{LoadState, ActiveState, SubState, ExecMainStatus, Result}`` of
        ``<unit>.service`` — LoadState not-found once --collect removed it."""
        p = self._run(["systemctl", "--user", "show", f"{unit}.service",
                       "-p", "LoadState,ActiveState,SubState,ExecMainStatus,Result"],
                      capture_output=True, text=True, timeout=15)
        out = {}
        for line in (p.stdout or "").splitlines():
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip()
        return out

    def stop(self, unit: str) -> None:
        self._run(["systemctl", "--user", "stop", f"{unit}.service"],
                  capture_output=True, text=True, timeout=120)


def _download_key(args: dict) -> tuple[str, str]:
    """``(catalog id of the repo, file)`` a pull fetches — the one
    model-reference grammar, so two files of one repo are two downloads and
    one file written two ways is one."""
    from okuro.jobs.pull import _ref

    cid, file = _ref(args)
    return cid, file or ""


def _alive(show: dict) -> bool:
    return show.get("ActiveState") in ("active", "activating", "deactivating", "reloading")


# ---- argv ------------------------------------------------------------------

#: The unit's main process. It runs the job, then writes the exit code
#: atomically to $OKURO_JOB_RC — durable across --collect, which forgets
#: ExecMainStatus with the unit.
_SHIM = 'rc_file="$1"; shift; "$@"; rc=$?; printf "%s\\n" "$rc" > "$rc_file.tmp" && mv -f "$rc_file.tmp" "$rc_file"; exit $rc'


def launch_argv(job_id: str, kind: Kind, args: dict, *, log_path: Path, rc_path: Path,
                env: Optional[dict] = None, result_path: Optional[str] = None,
                task_id: Optional[str] = None, subtask_id: Optional[str] = None) -> list[str]:
    env = os.environ if env is None else env
    argv = ["systemd-run", "--user", "--quiet", "--collect", f"--unit={unit_name(job_id)}",
            f"--description=okuro job {job_id} ({kind.name})",
            "-p", f"StandardOutput=append:{log_path}",
            "-p", f"StandardError=append:{log_path}",
            f"--setenv=OKURO_JOB_ID={job_id}"]
    if result_path:
        argv.append(f"--setenv=OKURO_JOB_RESULT={result_path}")
    # A job started for a task streams its activity into THAT task
    # (okuro.jobs.activity) — from the row, so a relaunch keeps it.
    if task_id:
        argv.append(f"--setenv=OKURO_JOB_TASK_ID={task_id}")
    if subtask_id:
        argv.append(f"--setenv=OKURO_JOB_SUBTASK_ID={subtask_id}")
    if args.get("cwd"):
        argv += ["-p", f"WorkingDirectory={args['cwd']}"]
    for name in PASS_ENV:
        if env.get(name):
            argv.append(f"--setenv={name}={env[name]}")
    unit_cmd = ["/bin/sh", "-c", _SHIM, "okuro-job", str(rc_path), *kind.argv(args)]
    # A job started for a task runs with okuro's own code read-only, exactly
    # like the task's agents: its unit's parent is systemd, so without this a
    # task could reach okuro's tree through `okuro jobs start shell -- ...`.
    from okuro.orchestrator.product_guard import guard_argv

    marker = {"OKURO_JOB_TASK_ID": task_id} if task_id else {}
    return argv + ["--", *guard_argv(unit_cmd, marker)]


# ---- outcomes --------------------------------------------------------------

def classify(kind: Kind, exit_code: int, log_tail: str = "") -> tuple[str, Optional[str], float]:
    """``(state, reason, requeue_after_s)`` for a finished run."""
    if exit_code == 0:
        return S.DONE, None, 0.0
    if exit_code in kind.requeue_exit:
        return S.REQUEUED, f"exit {exit_code} — try again later", float(kind.requeue_exit[exit_code])
    if exit_code in kind.fail_exit:
        return S.FAILED, kind.fail_exit[exit_code], 0.0
    for rx in kind.requeue_log:
        if rx.search(log_tail or ""):
            return S.REQUEUED, f"exit {exit_code} while waiting for the GPU — try again later", 15 * 60.0
    return S.FAILED, f"exit {exit_code}", 0.0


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


def _read_rc(path: Path) -> Optional[int]:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


# ---- runner ----------------------------------------------------------------

class JobRunner:
    def __init__(self, *, store: Optional[S.JobStore] = None, systemd: Optional[Systemd] = None,
                 clock: Clock = time.time, tz: Optional[str] = None,
                 jobs_dir: Optional[Path] = None, env: Optional[dict] = None,
                 cancel_makes: Optional[Callable[[dict], object]] = None):
        self.store = store or S.JobStore()
        self.systemd = systemd or Systemd()
        self.clock = clock
        self.tz = tz
        self._dir = jobs_dir
        self.env = env
        #: ``cancel_makes(job row)`` — the Make side of a cancel (default:
        #: okuro.media.make.cancel_for_job); tests pass their own
        self.cancel_makes = cancel_makes

    @property
    def dir(self) -> Path:
        d = self._dir or S.jobs_dir()
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _rc_path(self, job_id: str) -> Path:
        return self.dir / f"{job_id}.rc"

    # ---- start / launch --------------------------------------------------
    def start(self, kind: str, args: dict, *, task_id: Optional[str] = None,
              subtask_id: Optional[str] = None, result_path: Optional[str] = None,
              not_before: Optional[float] = None) -> str:
        """Record the job and launch it now if allowed; returns its id.

        Started from inside a task process without ``task_id``, the job
        inherits the task from the starter's marker — a job a task starts is
        that task's job, and the read-only product guard follows the row
        through every relaunch. A starter whose okuro tree is read-only but
        whose marker was scrubbed is refused: it is a task process that hid
        which task it belongs to."""
        from okuro.orchestrator import product_guard as PG

        if not task_id:
            # Work identity through its resolver: the transport binding of an
            # HTTP MCP call first (the shared daemon's environment names no
            # task), then the dispatched process's own OKURO_TASK_ID/_SUBTASK_ID.
            from okuro.sense.work_identity import resolve_work_identity

            ident = resolve_work_identity()
            task_id = ((ident.task_id if ident else None)
                       or os.environ.get("OKURO_JOB_TASK_ID") or None)
            if task_id and not subtask_id:
                subtask_id = ((ident.subtask_id if ident else None)
                              or os.environ.get("OKURO_JOB_SUBTASK_ID") or None)
        if not task_id and not PG.product_writable():
            raise JobRefused(
                "job refused: this process runs with okuro's code read-only (a task "
                "process) but names no task — start it with --task-id <the task>")
        k = get_kind(kind)
        # The kind's canonical args (pull: ONE model-reference grammar) are
        # what the row stores — so the one-download rule, the unit and every
        # later reader see one shape.
        args = normalize_args(kind, args)
        # An isolated scope goes with the job into its own process (work.main
        # re-enters it); a GPU job from a request an isolation holds but cannot
        # run is refused, never run outside it (class fix, 2026-11-01).
        from okuro.extensions import isolation as ISO

        held = ISO.denied()
        if k.holds_gpu and held:
            raise JobRefused(f"{k.name} job refused: it does not run inside {held} yet, and "
                             f"{held} is unlocked — nothing was made or sent")
        if ISO.current() is not None:
            args = {**args, ISO_ARG: ISO.current().name}
        elif task_id and not args.get(ISO_ARG):
            # A run's results follow the RUN, not its starter: a test of a Try
            # made inside an isolation writes its outputs there whoever starts
            # it (jobs/work OUTPUTS_ONLY: normal rules, outputs only).
            from okuro.jobs.work import OUTPUTS_ONLY

            if k.name in OUTPUTS_ONLY:
                from okuro.orchestrator.job_step import isolation_of_task

                name = isolation_of_task(task_id)
                if name:
                    args = {**args, ISO_ARG: name}
        k.argv(dict(args))                       # a malformed job fails here, not in its unit
        if k.precheck is not None:
            why = k.precheck(dict(args))
            if why:
                raise JobRefused(f"{k.name} job refused: {why}")
        job_id = uuid.uuid4().hex[:12]
        if k.result and not result_path:
            result_path = str(self.dir / f"{job_id}.result.json")
        now = self.clock()
        self.store.insert({
            "id": job_id, "kind": k.name, "owner_unit": unit_name(job_id), "args": dict(args),
            "state": S.QUEUED, "attempts": 0, "result_path": result_path,
            "log_path": str(self.dir / f"{job_id}.log"), "task_id": task_id,
            "subtask_id": subtask_id, "not_before": _iso(not_before) if not_before else None,
            "created_at": _iso(now), "updated_at": _iso(now)})
        self.launch(job_id)
        return job_id

    def launch(self, job_id: str) -> dict:
        """Start a queued / re-queued job's unit — unless it is not due yet or
        the quiet window holds it (→ requeued until 06:30)."""
        job = self.store.get(job_id)
        if not job or job["state"] not in S.PENDING:
            return job or {}
        now = self.clock()
        if _epoch(job.get("not_before")) > now:
            return job
        if in_quiet_window(now, self.tz) and not runs_through_quiet(job):
            self.store.transition(job_id, S.PENDING, state=S.REQUEUED,
                                  not_before=_iso(quiet_end(now, self.tz)),
                                  reason="quiet window 03:30–06:30 — starts at 06:30",
                                  updated_at=_iso(now))
            return self.store.get(job_id)
        if self._same_download_running(job):
            return self._wait_for_same_download(job, now)
        # claim first: a second reconciler loses here, not at systemd-run
        if not self.store.transition(job_id, S.PENDING, state=S.RUNNING,
                                     attempts=int(job["attempts"]) + 1, started_at=_iso(now),
                                     finished_at=None, exit_code=None, reason=None,
                                     updated_at=_iso(now)):
            return self.store.get(job_id)
        if self._same_download_running(self.store.get(job_id) or job):
            # two launches raced past the check: the later claim steps back
            self.store.transition(job_id, (S.RUNNING,), state=S.QUEUED,
                                  attempts=int(job["attempts"]), started_at=None,
                                  updated_at=_iso(now))
            return self._wait_for_same_download(self.store.get(job_id) or job, now)
        rc_path = self._rc_path(job_id)
        rc_path.unlink(missing_ok=True)
        k = get_kind(job["kind"])
        argv = launch_argv(job_id, k, job["args"], log_path=Path(job["log_path"]),
                           rc_path=rc_path, env=self.env, result_path=job.get("result_path"),
                           task_id=job.get("task_id"), subtask_id=job.get("subtask_id"))
        try:
            with open(job["log_path"], "a") as fh:
                fh.write(f"--- okuro job {job_id} attempt {int(job['attempts']) + 1} "
                         f"at {_iso(now)}: {shlex.join(k.argv(job['args']))}\n")
            rc, err = self.systemd.start(argv)
        except (OSError, subprocess.SubprocessError) as exc:
            rc, err = 1, str(exc)
        if rc != 0:
            self.store.transition(job_id, (S.RUNNING,), state=S.FAILED, finished_at=_iso(now),
                                  reason=f"systemd-run refused: {err}"[:500], updated_at=_iso(now))
        return self.store.get(job_id)

    # ---- one download per model (B1 / X02) ------------------------------
    #: how long a pull waiting for another task's download of the same model
    #: sleeps before it looks again (the reconciler / engine poll launches it)
    SAME_DOWNLOAD_WAIT_S = 120.0

    def _same_download_running(self, job: dict) -> bool:
        """Another LIVE pull of the same catalog id holds the download — two
        tasks onboarding one model must not fetch it twice at once. For a job
        already claimed, only a holder that claimed EARLIER counts, so exactly
        one of two racing launches steps back."""
        if job.get("kind") != "pull":
            return False
        key = _download_key(job.get("args") or {})
        if not key[0]:
            return False
        mine = (str(job.get("started_at") or ""), job["id"]) \
            if job.get("state") in S.LIVE else None
        for other in self.store.list(S.LIVE, limit=1000):
            if other["id"] == job["id"] or other.get("kind") != "pull":
                continue
            if _download_key(other.get("args") or {}) != key:
                continue
            if mine is None or (str(other.get("started_at") or ""), other["id"]) < mine:
                return True
        return False

    def _wait_for_same_download(self, job: dict, now: float) -> dict:
        cid, file = _download_key(job.get("args") or {})
        cid = f"{cid} / {file}" if file else cid
        self.store.transition(job["id"], S.PENDING, state=S.REQUEUED,
                              not_before=_iso(now + self.SAME_DOWNLOAD_WAIT_S),
                              reason=f"another task is downloading {cid} — this one waits",
                              updated_at=_iso(now))
        return self.store.get(job["id"])

    # ---- liveness / settle ----------------------------------------------
    def refresh(self, job_id: str) -> dict:
        """Bring one live row up to date with its unit."""
        job = self.store.get(job_id)
        if not job or job["state"] not in S.LIVE:
            return job or {}
        now = self.clock()
        show = self.systemd.show(job["owner_unit"])
        k = get_kind(job["kind"])
        if _alive(show):
            want = S.RUNNING
            if k.gpu and k.granted_log and not re.search(k.granted_log, _tail(job["log_path"])):
                want = S.WAITING_GPU
            if want != job["state"]:
                self.store.transition(job_id, S.LIVE, state=want, updated_at=_iso(now))
            return self.store.get(job_id)
        rc = _read_rc(self._rc_path(job_id))
        if rc is None and show.get("LoadState") == "loaded" and show.get("ExecMainStatus", "").isdigit():
            # an inactive unit not yet collected: systemd still knows the status
            rc = int(show["ExecMainStatus"])
        if rc is None:
            lost = int(job.get("lost") or 0) + 1
            if lost >= LOST_MAX:
                self.store.transition(job_id, S.LIVE, state=S.FAILED, finished_at=_iso(now), lost=lost,
                                      reason=f"unit ended without an exit code {lost} times",
                                      updated_at=_iso(now))
            else:
                self.store.transition(job_id, S.LIVE, state=S.REQUEUED, not_before=None, lost=lost,
                                      reason="unit ended without an exit code — run again",
                                      updated_at=_iso(now))
            return self.store.get(job_id)
        state, reason, after = classify(k, rc, _tail(job["log_path"]))
        fields = {"state": state, "exit_code": rc, "reason": reason, "finished_at": _iso(now),
                  "updated_at": _iso(now)}
        if state == S.REQUEUED:
            if after == UNTIL_QUIET_END:
                fields["not_before"] = _iso(quiet_end(now, self.tz))
                fields["reason"] = "quiet window 03:30–06:30 — continues at 06:30"
            else:
                fields["not_before"] = _iso(now + after)
        self.store.transition(job_id, S.LIVE, **fields)
        return self.store.get(job_id)

    def state(self, job_id: str) -> dict:
        job = self.refresh(job_id)
        if job and job.get("state") in S.PENDING:
            job = self.launch(job_id)
        return job

    def wait_condition(self, job_id: str) -> dict:
        """What the engine parks on: settled or not, and why."""
        job = self.state(job_id)
        if not job:
            return {"settled": True, "state": "missing", "job_id": job_id}
        return {"settled": job["state"] in S.SETTLED, "job_id": job_id, "state": job["state"],
                "exit_code": job.get("exit_code"), "reason": job.get("reason"),
                "result_path": job.get("result_path"), "log_path": job.get("log_path"),
                "not_before": job.get("not_before")}

    def cancel(self, job_id: str) -> dict:
        """The row first (no reconciler launches it again), then its unit,
        then the Make jobs it asked for (owner 2026-11-05: a cancelled test
        batch's Make jobs ran on for hours) — after the unit stopped, so the
        ones its process held are cancelled in Make's store, never taken over."""
        job = self.store.get(job_id)
        if not job or job["state"] in S.SETTLED:
            return job or {}
        now = self.clock()
        self.store.transition(job_id, (*S.PENDING, *S.LIVE), state=S.CANCELLED,
                              finished_at=_iso(now), reason="cancelled", updated_at=_iso(now))
        if job["state"] in S.LIVE:
            try:
                self.systemd.stop(job["owner_unit"])
            except (OSError, subprocess.SubprocessError):
                pass
        self._cancel_makes(job)
        return self.store.get(job_id)

    def _cancel_makes(self, job: dict) -> None:
        try:
            if self.cancel_makes is not None:
                self.cancel_makes(job)
            else:
                from okuro.media.make import cancel_for_job

                cancel_for_job(job)
        except Exception as exc:  # noqa: BLE001 — the job is cancelled either way
            log.warning("job %s: its Make jobs not cancelled: %r", job.get("id"), exc)

    def unsettled_for_task(self, task_id: str) -> list[dict]:
        """Every job of ``task_id`` that is not settled yet (running, waiting
        for the GPU, queued or re-queued)."""
        return [j for j in self.store.list((*S.LIVE, *S.PENDING), limit=1000)
                if task_id and j.get("task_id") == task_id]

    def cancel_for_task(self, task_id: str) -> list[dict]:
        """B8 (I04) — stop all machine work of a run that ended: cancel every
        unsettled job of ``task_id`` (the row first, so no reconciler launches
        it again, then its unit). Returns the jobs as they were before."""
        out = []
        for job in self.unsettled_for_task(task_id):
            self.cancel(job["id"])
            out.append(job)
        return out

    def reconcile(self) -> dict:
        """Scan every unsettled job: settle finished units, mark lost ones,
        launch due re-queued ones. Run at start-up and on a timer (like
        make's resume loop); safe to run from several processes at once."""
        out = {"checked": 0, "settled": [], "launched": [], "requeued": []}
        for job in self.store.list((*S.LIVE, *S.PENDING), limit=1000):
            out["checked"] += 1
            before = job["state"]
            after = self.state(job["id"]).get("state")
            if after in S.SETTLED and before not in S.SETTLED:
                out["settled"].append(job["id"])
            elif after in S.LIVE and before in S.PENDING:
                out["launched"].append(job["id"])
            elif after == S.REQUEUED and before != S.REQUEUED:
                out["requeued"].append(job["id"])
        return out


# ---- module API (what O5's engine step calls) ------------------------------

_default: Optional[JobRunner] = None


def runner() -> JobRunner:
    global _default
    if _default is None:
        _default = JobRunner()
    return _default


#: the job arg that names the isolated scope a job runs in (okuro.jobs.work)
ISO_ARG = "isolation"
#: the kinds that run through the quiet window inside an isolated scope: the
#: owner's own list runs (owner 2026-11-06: red runs through the night)
THROUGH_QUIET_ISOLATED = frozenset({"make_set"})


def runs_through_quiet(job: dict) -> bool:
    """Does this job ignore the quiet window 03:30–06:30? An owner's list run
    inside an isolated scope does (owner 2026-11-06: "run through the night");
    every other job waits for 06:30."""
    args = job.get("args") or {}
    if isinstance(args, str):
        import json as _json

        try:
            args = _json.loads(args)
        except ValueError:
            args = {}
    return job.get("kind") in THROUGH_QUIET_ISOLATED and bool(args.get(ISO_ARG))


def start(kind: str, args: dict, **kw) -> str:
    return runner().start(kind, args, **kw)


def state(job_id: str) -> dict:
    return runner().state(job_id)


def wait_condition(job_id: str) -> dict:
    return runner().wait_condition(job_id)


def cancel(job_id: str) -> dict:
    return runner().cancel(job_id)


def reconcile() -> dict:
    return runner().reconcile()


def cancel_for_task(task_id: str) -> list[dict]:
    return runner().cancel_for_task(task_id)


__all__ = ["JobRunner", "LOST_MAX", "QUIET_END", "QUIET_START", "Systemd", "cancel",
           "cancel_for_task", "classify",
           "in_quiet_window", "launch_argv", "quiet_end", "reconcile", "runner", "runs_through_quiet",
           "start", "state",
           "unit_name", "wait_condition"]
