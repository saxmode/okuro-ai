# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The ONE way an okuro job says "I skipped my real work" or "part of it failed" — never a plain success.
# index: EXIT_SKIPPED | class JobSkipped | class JobPartial | def finish | def noop | noop_reason | CARRIED_KEYS | carried_keys
# AGENT_HEADER_END -->
"""A job that skips its real work must not report plain success.

Before this (2026-10-05), okuro-db-vacuum refused to run without a fresh
backup, printed "skip" and exited 0 — systemd recorded success every week and
nothing anywhere could tell a skipped run from a done one.

THE CONVENTION, for every okuro job:

* NOTHING TO DO is success. Below a threshold, an empty queue, nothing
  changed — return normally / exit 0. A daemon task may say so explicitly by
  returning :func:`noop` — recorded as ``status: noop`` with the reason, so
  "did its work" and "had none to do" stay distinguishable.
* SKIPPED is not. The job meant to work and could not because a precondition
  is missing (a rollback point, a mount, a service, a model): raise
  :class:`JobSkipped` with the reason (daemon tasks), or exit
  :data:`EXIT_SKIPPED` (systemd oneshot scripts, whose unit declares
  ``SuccessExitStatus=75`` so a skip is not a *failure* either).
* PARTIAL is not either. The job worked, but some items failed — raise
  :class:`JobPartial` with the counts (``done``, ``failed``). :func:`finish`
  does it from the counts: no failures returns, all failed is a skip, some
  failed is partial. A systemd oneshot exits :data:`EXIT_SKIPPED` for a
  partial run too and prints the counts.
* DEFERRED is neither failed nor done: a bound (the bridge spend guard,
  ``okuro.bridge.spend_guard.exhausted``) stopped the run and the item waits
  for the next one. Pass it as ``finish(deferred=)`` — never in ``failed``.

Where it surfaces:

* daemon tasks — ``okuro.daemon.run_task`` turns the exception into exit 75;
  the scheduler records ``status: skipped`` (or ``partial`` with ``done`` /
  ``failed``) with ``reason`` and
  ``consecutive_skips`` in ``~/.okuro/daemon/state.yaml``; ``health_alerts``
  raises ``daemon-task-skipping`` at ``SKIP_ALERT_AFTER`` skips in a row.
* systemd timers — ``health_alerts`` raises ``timer-skipped:<service>`` when
  the last run exited 75 (systemd keeps only the last run, so there is no
  "in a row" there; such jobs are weekly-scale, one skip is already news).
"""

from __future__ import annotations

#: EX_TEMPFAIL (sysexits.h) — "try again later", which is what a skip is.
EXIT_SKIPPED = 75


class JobSkipped(Exception):
    """Raised by a daemon task handler that skipped its real work.

    ``str(exc)`` is the reason, worded for the owner ("no restic dump newer
    than 3 h"), never a bare "skip".
    """


class JobPartial(JobSkipped):
    """Raised by a daemon task handler whose run did only part of its work.

    A subclass of :class:`JobSkipped` so every place that handles a skip
    handles this too; the scheduler records it as ``partial`` with the counts.
    """

    def __init__(self, reason: str, *, done: int, failed: int) -> None:
        super().__init__(reason)
        self.done = int(done)
        self.failed = int(failed)


def finish(done: int, failed: int, what: str, *, why: str = "",
           deferred: int = 0) -> None:
    """Turn a run's counts into its outcome.

    ``failed == 0`` returns (ok, or noop when ``done`` is 0 too);
    ``done == 0`` raises :class:`JobSkipped` — nothing got through, so the run
    did not do its work; otherwise :class:`JobPartial`. ``what`` names the
    items ("embeds", "sessions"); ``why`` is the first error, for the owner.
    ``deferred`` items were left for the next run by a bound: they are never
    a failure, and only named in the reason when something else failed.
    """
    if failed <= 0:
        return
    tail = f" — {why}" if why else ""
    if deferred > 0:
        tail += f" ({deferred} deferred to the next run)"
    if done <= 0:
        raise JobSkipped(f"all {failed} {what} failed{tail}")
    raise JobPartial(f"{failed} of {done + failed} {what} failed{tail}",
                     done=done, failed=failed)


#: Key of the dict :func:`noop` returns — read by run_task and the scheduler.
NOOP_KEY = "okuro_job_noop"


def noop(reason: str) -> dict:
    """Return this from a daemon task handler that had nothing to do."""
    return {NOOP_KEY: reason or "nothing to do"}


def noop_reason(result: object) -> str | None:
    """The reason when ``result`` came from :func:`noop`, else None."""
    if isinstance(result, dict) and isinstance(result.get(NOOP_KEY), str):
        return result[NOOP_KEY]
    return None


#: Keys of a handler's returned dict that the scheduler copies into the run
#: record (state.yaml runs[task].<key>): ``deferred`` — what a budgeted run left
#: for its next run; ``measured`` — the numbers a run measured and acted on
#: (db-vacuum: slack, path taken, chunk timings).
CARRIED_KEYS = ("deferred", "measured")


def carried_keys(result: object) -> dict:
    """The CARRIED_KEYS present (not None) in a handler's result, else {}."""
    if not isinstance(result, dict):
        return {}
    return {k: result[k] for k in CARRIED_KEYS if result.get(k) is not None}
