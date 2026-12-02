# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The process a work-kind job unit runs (O6):
#          `python -m okuro.jobs.work <kind> <args json>`. Dispatches to the
#          kind's module (pull / test_batch / research / make_set / bring_back /
#          model_store_move /
#          studio_flow / film_join, and the knowledge kinds in jobs/knowledge.py), binds the ambient
#          progress sink, writes its JSON result
#          atomically to $OKURO_JOB_RESULT and exits with the kind's code
#          (0 done; the kinds registry maps the others). A non-zero run's
#          result carries error_class permanent|transient (jobs/failure.py).
# index: WORK | MODULES | def work_module | def work_impl | def write_result | def main
# AGENT_HEADER_END -->
"""Entry point of a work-kind job unit."""

from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path
from typing import Optional

#: kind -> module under okuro.jobs exposing validate(args) and run(args, job_id=)
WORK = ("pull", "test_batch", "research", "file_ingest", "file_claims", "file_rebuild",
        "corpus_sync", "library_discover", "library_fetch", "service_install", "make_set",
        "acceptance", "onboarding_fit", "onboarding_verdict", "onboarding_activation",
        "onboarding_research", "bring_back", "studio_flow", "film_join", "model_store_move")
#: A kind whose module is not named like the kind. ``test_batch`` lives in
#: make_test_batch.py: a file named test_*.py reads as a test file to every
#: tool that selects tests by name — the release zero-tests gate refused it.
#: ``module:ATTR`` names an object in that module carrying validate / run —
#: the knowledge kinds share one module (jobs/knowledge.py).
MODULES = {"test_batch": "make_test_batch",
           "file_ingest": "knowledge:FILE_INGEST", "file_claims": "knowledge:FILE_CLAIMS",
           "file_rebuild": "knowledge:FILE_REBUILD", "corpus_sync": "knowledge:CORPUS_SYNC",
           "library_discover": "knowledge:LIBRARY_DISCOVER",
           "library_fetch": "knowledge:LIBRARY_FETCH",
           "onboarding_fit": "onboarding_steps:FIT",
           "onboarding_verdict": "onboarding_steps:VERDICT",
           "onboarding_activation": "onboarding_steps:ACTIVATION",
           "onboarding_research": "onboarding_steps:RESEARCH"}


def work_module(kind: str) -> str:
    return f"okuro.jobs.{MODULES.get(kind, kind)}"


def work_impl(kind: str):
    """The object with ``validate(args)`` and ``run(args, job_id=)`` for ``kind``."""
    mod, _, attr = work_module(kind).partition(":")
    m = importlib.import_module(mod)
    return getattr(m, attr) if attr else m


def write_result(result: dict, path: Optional[str]) -> None:
    """Write the result atomically (tmp + rename): a reader never sees half."""
    if not path:
        return
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(result, indent=2, sort_keys=True, default=str), encoding="utf-8")
    os.replace(tmp, p)


def main(argv: Optional[list[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 2 or argv[0] not in WORK:
        print(f"usage: python -m okuro.jobs.work {{{'|'.join(WORK)}}} '<args json>'", file=sys.stderr)
        return 64
    kind, raw = argv
    args = json.loads(raw)
    mod = work_impl(kind)
    job_id = os.environ.get("OKURO_JOB_ID") or "local"
    iso, refused = _isolation_of(args)
    if refused:
        result = {"kind": kind, "job_id": job_id, "exit_code": 1, "error": refused,
                  "summary": f"{kind} refused: {refused}"}
        write_result(result, os.environ.get("OKURO_JOB_RESULT"))
        print(f"okuro job work {kind}: exit 1 — {result['summary']}", flush=True)
        return 1
    if iso is not None and kind in OUTPUTS_ONLY:
        # owner 2026-11-01: the onboarding is not coupled to the isolation, only
        # its outputs are saved there — this process runs by okuro's normal rules (no
        # extension word check, normal translator, no lock wait) and only its
        # OUTPUTS land in the isolation's store (no unlocked session needed);
        # a store it cannot write fails the item, never okuro.db
        from okuro.extensions.isolation import outputs_into

        outputs_into(iso)
        return _main(kind, args, mod, job_id)
    if iso is not None:
        from okuro.extensions.isolation import entered

        with entered(iso):
            return _main(kind, args, mod, job_id)
    return _main(kind, args, mod, job_id)


#: Work kinds that carry an isolation for their OUTPUTS only (an isolated
#: Try's test job): they run by normal rules, their results land in its store.
OUTPUTS_ONLY = frozenset({"test_batch"})


def _isolation_of(args: dict):
    """``(Isolation | None, refusal | None)`` — the isolated scope the job was
    started in (okuro.jobs.runner ISO_ARG), rebuilt from its extension. One this
    process cannot rebuild refuses the job: it never runs outside its scope."""
    from okuro.jobs.runner import ISO_ARG

    name = args.pop(ISO_ARG, None)
    if not name:
        return None, None
    from okuro import extensions

    iso = extensions.isolation_named(str(name))
    if iso is None:
        return None, (f"it was started inside {name}, which this process cannot enter — "
                      f"refused rather than run outside it; nothing was made")
    return iso, None


def _main(kind: str, args: dict, mod, job_id: str) -> int:
    try:
        mod.validate(args)
    except ValueError as exc:
        # The args themselves (e.g. a model reference okuro cannot read): the
        # same args fail the same way on every retry — permanent, with a
        # result that says so (it used to end in a bare traceback).
        from okuro.jobs.failure import PERMANENT, typed

        rc, result = 1, {"error": str(exc), "summary": f"{kind} failed: {exc}",
                         "error_class": PERMANENT, "error_cause": "invalid_args",
                         "error_reason": f"the job's arguments are invalid — {str(exc)[:300]}"}
        own = typed(exc)
        if own is not None:            # typed where raised (e.g. testset_subjects)
            result.update(own.to_dict())
        result = {"kind": kind, "job_id": job_id, "exit_code": rc, **result}
        write_result(result, os.environ.get("OKURO_JOB_RESULT"))
        print(f"okuro job work {kind}: exit {rc} — {result['summary']}", flush=True)
        return rc
    from okuro.jobs import progress

    try:
        # Deep code (ingest members, corpus items, discover queries) reports
        # through this sink; a kind that writes its own file (pull) never claims.
        with progress.bind(job_id, label=str(args.get("label") or "")):
            rc, result = mod.run(args, job_id=job_id)
    except Exception as exc:  # noqa: BLE001 — the verdict must reach the result file
        # An exception used to end the unit with a bare traceback and NO
        # result, so nothing structured said why (e.g. acquire's "is gated"
        # AcquisitionError). Keep the traceback in the log, exit 1 as before.
        import traceback

        traceback.print_exc()
        rc, result = 1, {"error": f"{type(exc).__name__}: {exc}",
                         "summary": f"{kind} failed: {exc}"}
        from okuro.jobs.failure import typed

        own = typed(exc)
        if own is not None:
            # typed where it was raised (e.g. acquire.FileRefError): the
            # raiser knows whether a retry can help — never read off the text
            result.update(own.to_dict())
    result = {"kind": kind, "job_id": job_id, "exit_code": rc, **result}
    if rc != 0:
        # F4 — the one classification point stamps permanent / transient into
        # the result, so the engine never has to guess from a log.
        from okuro.jobs.failure import classify_text, classify_units, typed

        verdict = typed(result)
        if verdict is None:
            # untyped: the text rules are the fallback
            verdict = classify_text(result.get("error"), result.get("refused"),
                                    result.get("summary"))
        units = result.get("failed")
        if (not verdict.permanent and isinstance(units, list) and not result.get("results")
                and not result.get("partial")):
            # A batch that produced nothing: its verdict is in the failed runs.
            verdict = classify_units(u for u in units if isinstance(u, dict))
        result.update(verdict.to_dict())
    write_result(result, os.environ.get("OKURO_JOB_RESULT"))
    print(f"okuro job work {kind}: exit {rc} — {result.get('summary', '')}", flush=True)
    return rc


if __name__ == "__main__":
    sys.exit(main())
