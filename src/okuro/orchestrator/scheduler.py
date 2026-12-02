# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: oneshot recurring task scheduler
# index: imports | def main
# AGENT_HEADER_END -->
"""
Okuro Orchestrator Recurring Task Scheduler

Oneshot script: checks recurring definitions for overdue tasks and spawns
the orchestrator engine for each one in a detached background process.
"""

import logging
import subprocess
import sys
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("okuro.orchestrator.scheduler")


def recurring_engine_cmd(def_, task_id: str) -> list[str]:
    """The engine invocation for a spawned recurring run.

    ``--yes`` (MED auto-approve, persisted as ``auto_approve_yes``) only for a
    run WITHOUT a workflow: its plan is the one-phase LOW stub and nobody is
    there to answer a prompt. A workflow-bound run's autonomy is the
    workflow's ``run_policy`` (F5), which ``create_recurring_run`` already
    wrote into task.yaml through ``run_options.effective_auto_approve_risk``.
    A hard-coded ``--yes`` there granted MED auto-approval to every scheduled
    workflow whatever it declared.
    """
    cmd = [sys.executable, "-m", "okuro.orchestrator.engine", "--resume", task_id]
    if not (getattr(def_, "workflow_id", "") or "").strip():
        cmd.append("--yes")
    return cmd


def main():
    from okuro.orchestrator.config import load_config
    from okuro.orchestrator.recurring import (
        KIND_COMMAND,
        blocking_run_for_def,
        load_recurring_defs,
        get_overdue_defs,
        create_recurring_run,
        log_blocked_run_once,
        record_outcome,
        run_command_def,
        update_recurring_after_run,
    )

    from okuro.system.job_status import finish

    # A config that cannot load means no recurring task can fire: that is a
    # failed run, not "nothing to do" (it used to log and return).
    config = load_config()

    recurring_dir = config.recurring_dir
    if not recurring_dir or not recurring_dir.exists():
        logger.info("No recurring/ directory — nothing to do")
        return

    defs = load_recurring_defs(recurring_dir)
    if not defs:
        logger.info("No recurring task definitions found")
        return

    overdue = get_overdue_defs(defs)
    if not overdue:
        logger.info(f"No overdue recurring tasks ({len(defs)} definition(s) checked)")
        return

    # Triggers that went through vs. ones that crashed or whose command
    # failed — a run with failures is partial (okuro.system.job_status).
    done, failed, first_error = 0, 0, ""
    for def_ in overdue:
        # ONE LIVE RUN PER DEFINITION.
        #
        # Asked here rather than inside `get_overdue_defs`, because the two
        # questions are different and both answers are wanted separately: that
        # function says whether the CLOCK is due, this says whether the last
        # run is FINISHED. Keeping them apart is also what lets
        # `GET /api/recurring` report the same verdict from the same function,
        # so the panel cannot disagree with the tick.
        blocking = blocking_run_for_def(def_, config.tasks_dir)
        if blocking:
            log_blocked_run_once(def_.id, blocking)
            continue

        logger.info(f"Triggering recurring task: {def_.id!r} (cron: {def_.scheduler!r})")
        try:
            # A command definition never reaches the engine. It has no
            # description to decompose and no judgement to make, so there is
            # nothing for a model to do — see RECURRING_KINDS. The clock is
            # advanced FIRST, exactly as on the LLM path, so a command that
            # crashes every run still only fires on its schedule instead of
            # being retried on every scheduler tick.
            if def_.kind == KIND_COMMAND:
                update_recurring_after_run(def_)
                result = run_command_def(def_)
                record_outcome(
                    def_,
                    run_id=f"cmd-{def_.id}",
                    outcome=result["outcome"],
                    summary=result["summary"],
                )
                log = logger.info if result["outcome"] == "useful" else logger.error
                log(
                    f"Command def {def_.id!r} finished rc={result['returncode']}: "
                    f"{result['summary']}"
                )
                if result["stderr"]:
                    logger.warning(f"{def_.id!r} stderr: {result['stderr'][:2000]}")
                if result["outcome"] == "useful":
                    done += 1
                else:
                    failed += 1
                    first_error = first_error or (
                        f"{def_.id}: rc={result['returncode']} {result['summary']}")
                continue

            task_id = create_recurring_run(def_, config.tasks_dir)
            update_recurring_after_run(def_)

            cmd = recurring_engine_cmd(def_, task_id)
            log_file = config.tasks_dir / task_id / "orchestrator.log"
            log_fh = open(log_file, "a")
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=log_fh,
                    stderr=log_fh,
                    start_new_session=True,
                )
                logger.info(f"Spawned orchestrator for {task_id} (PID {proc.pid}, log: {log_file})")
            finally:
                log_fh.close()
            done += 1

        except Exception as e:
            logger.error(f"Failed to trigger recurring task {def_.id!r}: {e}")
            failed += 1
            first_error = first_error or f"{def_.id}: {e}"

    finish(done, failed, "recurring triggers", why=first_error[:200])


if __name__ == "__main__":
    main()
