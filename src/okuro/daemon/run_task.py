# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Child-process entry point for one daemon task run, so the scheduler can kill a run that overruns its timeout.
# index: imports | def main
# AGENT_HEADER_END -->
"""Run ONE daemon task handler in its own process.

    python -m okuro.daemon.run_task <task_id> <module:function>

The scheduler starts this in a new session and waits on it with the task's
``timeout_seconds``. Python cannot kill a thread, so a handler running on the
scheduler's thread pool could only ever be waited for — one cortex run held its
slot for 10.5 h that way (2026-10-04). A process can be killed, together with
every child it spawned, and reaped.

Exit status: 0 when the handler returned, 1 when it raised (the traceback is
logged here, on the daemon's own journal stream, and ``failed\t<error>`` goes
to the outcome file below), 2 on a bad invocation,
75 (``EXIT_SKIPPED``) when it raised ``JobSkipped`` or ``JobPartial``. The
outcome of a skip, a partial run or a ``noop()`` return goes to the file named
by ``$OKURO_TASK_OUTCOME_FILE`` as ``<status>\t<reason>`` (a partial run:
``partial\t<done>/<failed>\t<reason>``) for the scheduler to record (an exit
status cannot carry a reason).
A handler returning a dict with a ``deferred`` value has it written to
``$OKURO_TASK_RESULT_FILE`` (the run record keeps it).
"""

from __future__ import annotations

import json
import logging
import os
import sys

RESULT_ENV = "OKURO_TASK_RESULT_FILE"

# Every task child imports numpy (okuro.db imports sqlite_vec, which imports
# numpy), and OpenBLAS starts a spinning thread per core at import — measured
# 2026-11-15 at ~0.35 s CPU per child (0.47 s user+sys → 0.12 s for a bare
# `import okuro.db.sqlite`), paid by every one of the ~65 scheduled tasks on
# every run. So EVERY child gets one BLAS thread, set before any import that
# reaches numpy — except the tasks that do real matrix work. Checked
# 2026-11-15 against every handler that ran in 24 h: only the distill
# pipelines (okuro/sense/distill/cluster.py: similarity over ~12.6k x 1024
# session vectors) do; the other numpy users are single-vector norms.
# A task added here keeps the BLAS default (a thread per core).
MULTI_BLAS_THREAD_TASKS = frozenset({"distill-pipeline", "distill-lessons"})
_BLAS_ENV = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS")


def blas_env_for(task_id: str) -> dict[str, str]:
    """The BLAS thread variables a task child sets (setdefault: an explicit
    value in the environment always wins)."""
    if task_id in MULTI_BLAS_THREAD_TASKS:
        return {}
    return {var: "1" for var in _BLAS_ENV}


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print("usage: python -m okuro.daemon.run_task <task_id> <module:function>",
              file=sys.stderr)
        return 2
    task_id, handler_path = args
    for var, value in blas_env_for(task_id).items():
        os.environ.setdefault(var, value)

    # Same format as the daemon's own stream, so a child's lines read as the
    # daemon's in the journal.
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )
    log = logging.getLogger("okuro.daemon.run_task")

    from okuro.bridge.tracker import attributed_to
    from okuro.bridge.spend_guard import bind_process_run, run_scope
    from okuro.system.job_status import (
        EXIT_SKIPPED, JobPartial, JobSkipped, carried_keys, noop_reason,
    )

    def outcome(status: str, reason: str) -> None:
        path = os.environ.get("OKURO_TASK_OUTCOME_FILE")
        if path:
            try:
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(f"{status}\t{reason}")
            except OSError:
                pass

    from .scheduler import DaemonScheduler

    try:
        handler = DaemonScheduler._resolve_handler(handler_path)
        # attributed_to stamps the task id onto every bridge call the handler
        # makes — the kind-drift alarm checks declarations against it. This
        # process is one run of one job: the spend guard bounds the paid AI
        # calls of that run, threads the handler starts included.
        bind_process_run(task_id)
        with attributed_to(task_id), run_scope(task_id):
            result = handler()
        # Keys of the returned dict the scheduler keeps in the run record
        # (state.yaml runs[task].<key>): what a budgeted handler deferred, and
        # what a handler measured (job_status.CARRIED_KEYS).
        result_file = os.environ.get(RESULT_ENV)
        carried = carried_keys(result)
        if result_file and carried:
            try:
                with open(result_file, "w", encoding="utf-8") as fh:
                    json.dump(carried, fh, default=str)
            except OSError:
                pass
    except JobSkipped as exc:
        reason = str(exc) or "skipped"
        if isinstance(exc, JobPartial):
            # "partial\t<done>/<failed>\t<reason>" — the counts go in the record.
            log.warning("[%s] PARTIAL: %s", task_id, reason)
            outcome("partial", f"{exc.done}/{exc.failed}\t{reason}")
        else:
            log.warning("[%s] SKIPPED: %s", task_id, reason)
            outcome("skipped", reason)
        return EXIT_SKIPPED
    except Exception as exc:
        log.exception("[%s] handler raised", task_id)
        # The bell shows this, not "exit code 1".
        outcome("failed", f"{type(exc).__name__}: {exc}"[:500])
        return 1
    reason = noop_reason(result)
    if reason is not None:
        outcome("noop", reason)
    return 0


if __name__ == "__main__":
    sys.exit(main())
