# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The job kinds registry — data, extensible. A kind turns a job's args
#          into the argv its unit runs and says which outcomes re-queue it.
#          O4 ships `shell` and `gpu`; O6 adds `pull`, `test_batch` and
#          `research` — each runs `python -m okuro.jobs.work <kind> <args json>`
#          in its unit (the work itself lives in jobs/pull.py, test_batch.py,
#          research.py); pull also has a precheck (disk budget) that refuses
#          the job before any row or unit exists. The knowledge kinds
#          (file_ingest, file_claims, file_rebuild, corpus_sync,
#          library_discover, library_fetch) run jobs/knowledge.py.
#          Prompt Sets P3 adds `make_set` (jobs/make_set.py): the rows of one
#          Prompt Set run through Make's line — test_batch's slice loop,
#          rows kept in okuro.db; no agent, no GPU lease of its own.
#          okuro-produce P3a adds `acceptance` (jobs/acceptance.py): a Recipe
#          version's golden set replayed in a fresh container, okuro's checks.
#          Parked models add `bring_back` (jobs/bring_back.py): one parked
#          model copied back to its hot store, verified; precheck = the
#          unit is parked and the hot store has the space.
#          Model store parity (3.3.0) adds `model_store_move`
#          (jobs/model_store_move.py): okuro's models + its downloads moved
#          to the picked store as one transaction; precheck = preflight.
#          okuro-studio v2 S1-b adds `studio_flow` (jobs/studio_flow.py): one
#          run of a Studio flow through Make's queue, in its isolation.
#          Film plan A4 adds `film_join` (jobs/film_join.py): a film's locked
#          clips joined into one Made clip (ffmpeg, CPU), in its isolation.
# index: class Kind | def shell_argv | def gpu_argv | def work_argv | O6 exit codes |
#        def governed_work_kind (okuro's own code, no agent, no free command) |
#        _pull_normalize / normalize_args (one model-reference grammar) |
#        progress readers (_file_progress, _batch_progress, _set_progress) | KINDS |
#        def register_kind | def get_kind
# AGENT_HEADER_END -->
"""Job kinds.

A kind is data, not a subclass: ``argv(args) -> list[str]`` plus the outcome
rules the runner reads. Adding a kind is one :func:`register_kind` call.

Outcome rules (applied by :func:`okuro.jobs.runner.classify`):

- ``requeue_exit``: exit code → seconds until the next try. A re-queue is
  never a failure (night skip, lease timeout, okuro-gpu down).
- ``fail_exit``: exit code → plain-word reason (e.g. 2 = never fits).
- ``requeue_log``: regexes on the tail of the job's log — for a kind whose
  own output marks a re-queue. No okuro kind sets one any more: a GPU wait is
  never read from words (slotline step 2b; the gpu kind's "timed out" pattern
  re-queued real timeouts). A wrapped command that ends on a GPU wait exits
  ``inference.wait_reason.EXIT_WAIT`` (75, EX_TEMPFAIL) — ``requeue_exit``.
- a ``requeue_exit`` value of :data:`UNTIL_QUIET_END` re-queues until the end
  of the quiet window (06:30) instead of after a fixed back-off.
- ``precheck(args) -> reason | None``: run by ``JobRunner.start`` before the
  row is written; a reason refuses the job (:class:`JobRefused`).
- ``result``: the job writes a JSON result; ``start`` gives it a default
  ``result_path`` (``<jobs dir>/<id>.result.json``) passed to the unit as
  ``$OKURO_JOB_RESULT``.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from typing import Callable, Optional

from okuro.inference.gpu_run import EXIT_NEVER_FITS, EXIT_SKIPPED, EXIT_TIMEOUT, EXIT_UNAVAILABLE


@dataclass(frozen=True)
class Kind:
    name: str
    argv: Callable[[dict], list[str]]
    gpu: bool = False
    requeue_exit: dict = field(default_factory=dict)
    fail_exit: dict = field(default_factory=dict)
    requeue_log: tuple = ()
    #: the wrapper's line once a lease is granted — until it appears in the
    #: log a running GPU job is ``waiting_gpu``
    granted_log: str = ""
    #: args -> refusal reason (or None) — checked before the job is recorded
    precheck: Optional[Callable[[dict], Optional[str]]] = None
    #: the job writes a JSON result to $OKURO_JOB_RESULT
    result: bool = False
    #: the job runs an AGENT, whose role is ``args.role`` — so a role drawn on
    #: the job node is that agent's role (flow_compiler). False: the job runs
    #: no agent and a drawn role has no effect (the designer refuses one).
    agent: bool = False
    #: the job occupies a GPU while it runs — through the lease wrapper
    #: (``gpu``) or through Make (``test_batch``). An agent step planned in
    #: the same phase must run after it (``plan_contract.order_after_gpu_jobs``).
    holds_gpu: bool = False
    #: job id -> how far it got ``{done, total, unit, label, ...}`` | None —
    #: the ONE way the job watcher and the feed read a kind's progress
    #: (okuro.jobs.progress.read). None: the kind records no progress.
    progress: Optional[Callable[[str], Optional[dict]]] = None
    #: the progress is a steady stream (bytes): the watcher writes a row only
    #: when it moved ~5 % and ~30 s passed. False: each change is an event
    #: (a run settled) and gets its row.
    steady_progress: bool = False
    #: args -> the same args in the kind's canonical shape (raises ValueError)
    #: — applied wherever a job's args are written or started
    #: (:func:`normalize_args`). pull: the one model-reference grammar.
    normalize: Optional[Callable[[dict], dict]] = None


class JobRefused(ValueError):
    """A kind's precheck refused the job; the message is the reason."""


def _cmd(args: dict) -> list[str]:
    """``cmd`` (argv list) or ``sh`` (one shell string)."""
    if args.get("cmd"):
        cmd = args["cmd"]
        if not isinstance(cmd, list) or not all(isinstance(a, str) for a in cmd):
            raise ValueError("args.cmd must be a list of strings")
        return list(cmd)
    if args.get("sh"):
        return ["/bin/sh", "-c", str(args["sh"])]
    raise ValueError("a job needs args.cmd (argv list) or args.sh (shell string)")


def shell_argv(args: dict) -> list[str]:
    return _cmd(args)


def gpu_argv(args: dict) -> list[str]:
    """The command wrapped in ``okuro gpu run`` (lease, learned peak, P5 policy).
    Priority is always background: a job is a scheduled step, so the night
    rule may skip it (exit 79 → re-queue)."""
    cmd = _cmd(args)
    argv = [sys.executable, "-m", "okuro.cli.main", "gpu", "run",
            "--gpu", str(args.get("gpu", "any")), "--priority", "background"]
    if args.get("name"):
        argv += ["--name", str(args["name"])]
    if args.get("vram_gb") is not None:
        argv += ["--vram", str(float(args["vram_gb"]))]
    if args.get("wait_s") is not None:
        argv += ["--wait", str(float(args["wait_s"]))]
    return argv + ["--", *cmd]


_GPU_REQUEUE_EXIT = {
    EXIT_SKIPPED: 30 * 60,       # 79 night rule skipped it: try again later
    EXIT_TIMEOUT: 15 * 60,       # 75 no grant within --wait
    EXIT_UNAVAILABLE: 5 * 60,    # 69 okuro-gpu not running
}
_GPU_FAIL_EXIT = {EXIT_NEVER_FITS: "never fits on any GPU (okuro gpu run exit 2)"}
# A GPU wait is never read from a job's log words (slotline step 2b): the
# patterns that stood here ("timed out", "waiting for GPU", "no GPU room",
# "without a grant") re-queued real timeouts (p0 S4-04, measured 2026-11-05:
# LongCat Best rows re-run 5x). ``okuro gpu run``'s own waits are its exit
# codes above; a wrapped command that ends on a GPU wait exits EXIT_TIMEOUT
# (75, EX_TEMPFAIL = inference.wait_reason.EXIT_WAIT) — passed through.

# ---- O6 work kinds ---------------------------------------------------------

#: requeue_exit value: re-queue until the quiet window ends (06:30), not after
#: a fixed back-off
UNTIL_QUIET_END = -1.0
#: a work kind stopped submitting because the quiet window began
EXIT_QUIET = 78
#: a work kind refused to start its work (pull: the budget no longer fits)
EXIT_REFUSED = 3
#: a work kind started inside an isolated scope that is closed now: it waits,
#: re-queued. No kind exits with it since 2026-11-01 (an isolated Try's test job
#: writes its outputs into the isolation without an unlocked session —
#: jobs/work OUTPUTS_ONLY); kept so a job started before still re-queues
EXIT_ISOLATION_CLOSED = 77
#: how long a job waits before it asks again whether its scope is open
ISOLATION_RETRY_S = 60.0
#: a work kind ran but produced nothing usable (research: no artifact)
EXIT_NO_RESULT = 4
#: research: the wall budget ran out
EXIT_WALL = 124
#: pull: the bytes passed what the owner allowed in advance (O3 = C); the
#: partial is kept and the run asks the owner about the real size
EXIT_OVER_CAP = 5


def _validator(name: str) -> Callable[[dict], None]:
    """The kind's own ``validate(args)`` — imported lazily so the registry
    stays import-light (the work modules import ai_models / media)."""
    from okuro.jobs.work import work_impl

    return work_impl(name).validate


def work_argv(name: str) -> Callable[[dict], list[str]]:
    """argv of a work kind: ``python -m okuro.jobs.work <name> <args json>``.
    Validates first, so a malformed job fails at start, never in its unit."""
    def argv(args: dict) -> list[str]:
        _validator(name)(dict(args))
        return [sys.executable, "-m", "okuro.jobs.work", name,
                json.dumps(args, sort_keys=True, separators=(",", ":"))]
    return argv


def _pull_normalize(args: dict) -> dict:
    from okuro.jobs import pull

    return pull.normalize_args(args)


def _pull_precheck(args: dict) -> Optional[str]:
    from okuro.jobs import pull

    return pull.check_budget(args)


def _model_store_move_precheck(args: dict) -> Optional[str]:
    from okuro.jobs import model_store_move

    return model_store_move.precheck(args)


def _bring_back_precheck(args: dict) -> Optional[str]:
    from okuro.jobs import bring_back

    return bring_back.precheck(args)


def _test_batch_precheck(args: dict) -> Optional[str]:
    """Owner rule 2026-11-01: okuro's own test inputs are normal content — judged
    here, at the start, before anything runs (ai_models.testset_content). The
    reason is the refusal's sentence (it never quotes the words)."""
    from okuro.ai_models.testset_content import NotNormalContent, check_texts

    items = args.get("items") if isinstance(args.get("items"), list) else []
    try:
        check_texts((f"items[{i}]", str((it or {}).get("words") or ""))
                    for i, it in enumerate(items))
    except NotNormalContent as exc:
        return str(exc)
    return None


def _file_progress(job_id: str) -> Optional[dict]:
    from okuro.jobs.progress import read_file

    return read_file(job_id)


def _batch_progress(job_id: str) -> Optional[dict]:
    from okuro.jobs.make_test_batch import progress

    return progress(job_id)


def _set_progress(job_id: str) -> Optional[dict]:
    from okuro.jobs.make_set import progress

    return progress(job_id)


def _flow_progress(job_id: str) -> Optional[dict]:
    from okuro.jobs.studio_flow import progress

    return progress(job_id)


#: acceptance: a target ran and was not accepted (jobs/acceptance.py)
EXIT_NOT_ACCEPTED = 6


KINDS: dict[str, Kind] = {
    "shell": Kind("shell", shell_argv),
    "gpu": Kind("gpu", gpu_argv, gpu=True, holds_gpu=True, requeue_exit=_GPU_REQUEUE_EXIT,
                fail_exit=_GPU_FAIL_EXIT,
                granted_log=r"okuro gpu run: lease \S+ on gpu"),
    # O6 — model download through better.pull_engine / acquire.pull_model
    # Progress: bytes done / total from <id>.progress.json (jobs/pull.py).
    "pull": Kind("pull", work_argv("pull"), precheck=_pull_precheck, result=True,
                 normalize=_pull_normalize,
                 fail_exit={EXIT_REFUSED: "refused: the download does not fit the disk budget now",
                            EXIT_OVER_CAP: "stopped: the download is bigger than you allowed"},
                 progress=_file_progress, steady_progress=True),
    # O6 — Make runs of pinned Recipe versions in slices of <= 6
    # Progress: runs and variants settled, from its batch state file.
    "test_batch": Kind("test_batch", work_argv("test_batch"), result=True, holds_gpu=True,
                       precheck=_test_batch_precheck,
                       requeue_exit={EXIT_QUIET: UNTIL_QUIET_END,
                                     EXIT_ISOLATION_CLOSED: ISOLATION_RETRY_S},
                       fail_exit={EXIT_REFUSED: "refused: no run could be submitted"},
                       progress=_batch_progress),
    # Prompt Sets P3 — the rows of one Prompt Set run, the range the owner said
    # yes to, through Make's line in the same slices (jobs/make_batch.py). No
    # GPU lease of its own: Make's runs reach the runtime through its door.
    # Progress: the run's rows settled, from the rows table.
    "make_set": Kind("make_set", work_argv("make_set"), result=True, holds_gpu=True,
                     requeue_exit={EXIT_QUIET: UNTIL_QUIET_END},
                     fail_exit={EXIT_REFUSED: "refused: no prompt of the run could be made"},
                     progress=_set_progress),
    # okuro-studio v2 S1-b — one run of a Studio flow (jobs/studio_flow.py): its
    # Module nodes one at a time through Make's queue, in the scope it was
    # started in; the page may close. No GPU lease of its own (Make's runs reach
    # the runtime through its door). No quiet-window exit: the owner's own work,
    # as a make is. No log pattern re-queues it (a GPU wait is a Make queue
    # state, classified narrowly in the job — never a bare "timed out").
    # Progress: the run's steps settled.
    "studio_flow": Kind("studio_flow", work_argv("studio_flow"), result=True, holds_gpu=True,
                        fail_exit={EXIT_REFUSED: "refused: no step of the flow could be made"},
                        progress=_flow_progress),
    # Film plan A4 — one join of a film's locked clips into a new Made clip
    # (jobs/film_join.py): ffmpeg on the CPU, no GPU, no Make, in the scope it
    # was started in. Progress: clips made alike (then the parts are joined).
    "film_join": Kind("film_join", work_argv("film_join"), result=True,
                      fail_exit={EXIT_REFUSED: "refused: a clip of the film is gone or "
                                               "cannot be read"},
                      progress=_file_progress),
    # Onboarding v2 P2 (W6, d7dab330) — a model service's install steps (pip,
    # docker, hf, git): consent-download guards it like a pull, and the same
    # byte cap / "allow N GB more" flow stops it. Progress: measured bytes.
    "service_install": Kind("service_install", work_argv("service_install"), result=True,
                            fail_exit={EXIT_OVER_CAP: "stopped: the install is bigger than "
                                                      "you allowed"},
                            progress=_file_progress, steady_progress=True),
    # okuro-produce P3a — okuro's own proof of a Recipe version: its golden
    # set replayed in a fresh container (network off), checked per media
    # kind, a sheet, peak VRAM. Holds a GPU (the container's lease). No agent:
    # its args name versions and images only; the golden set is the store's.
    # Progress: targets settled.
    "acceptance": Kind("acceptance", work_argv("acceptance"), result=True, holds_gpu=True,
                       fail_exit={EXIT_REFUSED: "refused: nothing could run (no golden set, "
                                                "no container runner, a changed golden input)",
                                  EXIT_NOT_ACCEPTED: "not accepted: a golden input failed "
                                                     "its checks"},
                       progress=_file_progress),
    # okuro-produce A1 — the machine steps of the v3 onboarding workflows
    # (jobs/onboarding_steps.py): fit (the agent's context, never a stop), the
    # step behind the owner's verdict question, and a served kind's test
    # (okuro's own activation). No agent; okuro's own code.
    "onboarding_fit": Kind("onboarding_fit", work_argv("onboarding_fit"), result=True),
    "onboarding_verdict": Kind("onboarding_verdict", work_argv("onboarding_verdict"),
                               result=True),
    "onboarding_activation": Kind("onboarding_activation",
                                  work_argv("onboarding_activation"), result=True),
    "onboarding_research": Kind("onboarding_research", work_argv("onboarding_research"),
                                result=True),
    # Parked models — one unit copied back from the cold store to its hot
    # store, every byte re-read and checked (ai_models/parked.py). No GPU, no
    # agent. Progress: bytes copied + read back, from <id>.progress.json.
    "bring_back": Kind("bring_back", work_argv("bring_back"), precheck=_bring_back_precheck,
                       result=True,
                       fail_exit={EXIT_REFUSED: "refused: the model cannot be brought back now"},
                       progress=_file_progress, steady_progress=True),
    # Model store parity with backups (3.3.0): the model store picked with Move
    # ticked — okuro's models and the folders its pulls downloaded go to the
    # new store as one transaction (ai_models/store_move.py). No GPU, no
    # agent. Progress: bytes copied + read back, from <id>.progress.json.
    "model_store_move": Kind("model_store_move", work_argv("model_store_move"),
                             precheck=_model_store_move_precheck, result=True,
                             fail_exit={EXIT_REFUSED: "refused: the model store cannot "
                                                      "move now"},
                             progress=_file_progress, steady_progress=True),
    # O6 — a headless agent research step with its own wall budget
    # Progress: none — its agent streams its own rows into the task activity.
    "research": Kind("research", work_argv("research"), result=True, agent=True,
                     fail_exit={EXIT_NO_RESULT: "the research agent wrote no artifact",
                                EXIT_WALL: "the research wall budget ran out"}),
}

# Knowledge operations (jobs/knowledge.py) — the long file / corpus / library
# steps that used to hold one HTTP request or one MCP call. Each writes a
# result (outcome ok|noop|skipped|partial|failed) and counts its progress
# through the ambient sink: members or units (ingest), steps (claims, fetch),
# units (rebuild), items or corpora (sync), queries (discover).
for _name in ("file_ingest", "file_claims", "file_rebuild", "corpus_sync",
              "library_discover", "library_fetch"):
    KINDS[_name] = Kind(_name, work_argv(_name), result=True, progress=_file_progress,
                        steady_progress=True)
del _name


def governed_work_kind(name: str) -> bool:
    """A kind that runs okuro's OWN code on validated args: a work kind that
    writes a result, runs no agent, and is no free command line (``shell`` and
    ``gpu`` run whatever they are given). Its writes are the kind's own,
    guarded by the owner's invariants (consent-download, make-live) — a plan's
    write-intent check has nothing to ask of it."""
    k = KINDS.get(str(name or ""))
    return bool(k is not None and k.result and not k.agent
                and k.name not in ("shell", "gpu"))


def register_kind(kind: Kind) -> Kind:
    """Add or replace a kind (later packages: pull, test_batch, research)."""
    KINDS[kind.name] = kind
    return kind


def normalize_args(kind: str, args: dict) -> dict:
    """``args`` in ``kind``'s canonical shape (a copy). Raises ValueError for
    args the kind cannot read; an unknown kind raises too (``get_kind``)."""
    k = get_kind(kind)
    return k.normalize(dict(args or {})) if k.normalize is not None else dict(args or {})


def get_kind(name: str) -> Kind:
    try:
        return KINDS[name]
    except KeyError:
        raise ValueError(f"unknown job kind {name!r} (known: {', '.join(sorted(KINDS))})") from None


__all__ = ["EXIT_NOT_ACCEPTED", "EXIT_NO_RESULT", "EXIT_OVER_CAP", "EXIT_QUIET", "EXIT_REFUSED",
           "EXIT_WALL", "JobRefused", "KINDS", "Kind",
           "UNTIL_QUIET_END", "get_kind", "gpu_argv", "register_kind", "shell_argv", "work_argv"]
