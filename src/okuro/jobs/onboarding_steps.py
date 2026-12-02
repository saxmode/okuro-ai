# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The two MACHINE steps of the v3 onboarding workflow
#          (workflow_defs/model-onboarding-v3.yaml): onboarding_fit (step 1:
#          fit_release on the request's model at its REAL size — the files
#          the Try chose, else the release's primary files; the answer is the
#          agent's context, a miss records fit feedback for discovery and
#          never ends the run) and onboarding_verdict (the step
#          behind the owner's verdict question: it runs once every Recipe has
#          its answer and records the round's end). Each is a work kind:
#          `python -m okuro.jobs.work <kind>`. Salvaged from feat/p3b-workflow
#          (onboarding_steps.py), without its acceptance / verdict-poll steps
#          and without the cell import.
# index: FIT / RESEARCH / VERDICT / ACTIVATION (Work; RESEARCH = okuro's check of
#        the research before any Recipe; ACTIVATION = the served kind's
#        test: okuro's own activation) | def fit_size (what the fit places) |
#        def record_fit_feedback (task dir + P3d's fitting.record_fit_feedback
#        when that writer exists)
# AGENT_HEADER_END -->
"""Onboarding machine steps (v3). A fit miss is not a failure and not a stop:
the owner's rule is "Discovery guarantees runnability … Mistakes → tune
discovery, never gates in the workflow" (398be32d). The miss goes to
discovery as fit feedback; the run goes on and the agent, who reads the
model's real files, takes an honest exit when it proves the model cannot run
here."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger("okuro.jobs.onboarding_steps")


@dataclass(frozen=True)
class Work:
    """What jobs/work.py calls for a kind (the knowledge kinds' shape)."""

    validate: Callable[[dict], None]
    run: Callable[..., tuple[int, dict]]
    label: Callable[[dict], str]


def _arg(args: dict, key: str) -> str:
    v = args.get(key)
    if not isinstance(v, str) or not v.strip():
        raise ValueError(f"args.{key} is required")
    return v.strip()


def record_fit_feedback(request: dict, finding: dict, task_dir: Path) -> str:
    """Keep a finding about the model's fit: always in the task dir
    (``onboarding/fit-feedback.json``), and through P3d's writer
    ``fitting.record_fit_feedback(request_id, catalog_id, fit_result)`` when
    this install has it (discovery learns from that row). Returns where it went."""
    path = task_dir / "onboarding" / "fit-feedback.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    cid = str(request.get("catalog_id") or "")
    path.write_text(json.dumps({"request_id": request["id"], "catalog_id": cid,
                                "finding": finding}, indent=1, default=str), encoding="utf-8")
    try:
        from okuro.ai_models import fitting

        writer = getattr(fitting, "record_fit_feedback", None)
        row = writer(request_id=str(request["id"]), catalog_id=cid,
                     fit_result=finding) if writer else None
    except Exception as exc:  # noqa: BLE001 — the file stands; the row is the writer's
        log.warning("onboarding %s: fit feedback row not written: %s", request.get("id"), exc)
        row = None
    rid = row.get("id") if isinstance(row, dict) else row
    return str(rid or path)


# -- step 1: fit -----------------------------------------------------------------


def _fit_validate(args: dict) -> None:
    _arg(args, "request_id")
    _arg(args, "task_dir")


def fit_size(req: dict, db) -> tuple[Optional[float], str]:
    """``(GiB, where it came from)`` — what the fit places, in the fit's own
    unit (VRAM / storage GiB): the files the Try chose (the request's quality
    record, owner GB = decimal), else the release's primary files (exact
    bytes) — the sizes the Discovery page's Try choices are fitted on
    (try_choices). Never rounded: a 5 MB model is 5 MB, not "no size".
    ``(None, why)`` when nothing records a size; the agent measures."""
    from okuro.ai_models.fitting import _GiB
    from okuro.units import GB

    q = req.get("quality")
    if isinstance(q, str):
        try:
            q = json.loads(q)
        except ValueError:
            q = None
    files = [f for f in (q.get("files") or []) if isinstance(f, dict)] \
        if isinstance(q, dict) else []
    sized = [float(f["size_gb"]) for f in files if f.get("size_gb")]
    if sized:
        return sum(sized) * GB / _GiB, "the files chosen on Try"
    try:
        r = db.fetchone("SELECT SUM(size_bytes) AS b FROM model_release_files "
                        "WHERE catalog_id = ? AND role = 'primary'",
                        (str(req.get("catalog_id") or ""),))
    except Exception:  # noqa: BLE001 — table predates 173: no recorded size
        r = None
    if r and r["b"]:
        return float(r["b"]) / _GiB, "the release's primary files"
    return None, "no file size is recorded for this model"


def _fit_run(args: dict, *, job_id: str = "", db=None,
             fit_release: Optional[Callable] = None) -> tuple[int, dict]:
    from okuro.db import get_db

    d = db if db is not None else get_db()
    row = d.fetchone("SELECT * FROM model_onboarding_requests WHERE id = ?",
                     (_arg(args, "request_id"),))
    if row is None:
        raise ValueError(f"no onboarding request {args['request_id']}")
    req = dict(row)
    cid = str(req.get("catalog_id") or "")
    try:
        disc = d.fetchone("SELECT * FROM model_discoveries WHERE catalog_id = ?", (cid,))
    except Exception:  # noqa: BLE001 — no discovery table: fit_release reads the name
        disc = None
    if fit_release is None:
        from okuro.ai_models.fitting import fit_release
    size, size_from = fit_size(req, d)
    res = fit_release(dict(disc) if disc else cid, size_gb=size)
    best = res.get("best") or {}
    name = req.get("display_name") or cid
    sized = f"{size:.1f} GiB from {size_from}" if size else size_from
    if res.get("runnable_idle"):
        return 0, {"fits": True, "catalog_id": cid, "best": best, "size_gib": size,
                   "summary": f"{name} fits this machine: {best.get('mode')} on "
                              f"{best.get('gpu') or 'CPU'} ({best.get('speed_class')}; "
                              f"{sized})"}
    why = res.get("reason") or next(
        (p.get("why") for p in res.get("placements") or [] if p.get("why")), None) \
        or "no placement fits the GPUs, RAM and disk of this machine"
    where = record_fit_feedback(req, {"source": "fit", "why": why, "fit": res},
                                Path(_arg(args, "task_dir")))
    return 0, {"fits": False, "catalog_id": cid, "why": why, "feedback": where,
               "size_gib": size,
               "summary": f"{name}: okuro's fit found no placement ({sized}) — {why}. "
                          "The run goes on: the agent reads the model's real files."}


FIT = Work(_fit_validate, _fit_run, lambda args: f"fit {args.get('request_id')}")


# -- the step behind the verdict question ---------------------------------------


def _verdict_run(args: dict, *, job_id: str = "") -> tuple[int, dict]:
    return 0, {"summary": "The owner's verdict is recorded on the question before this step."}


VERDICT = Work(lambda args: None, _verdict_run, lambda args: "verdict recorded")


# -- the research's check: before any Recipe ---------------------------------------


def _research_validate(args: dict) -> None:
    _arg(args, "request_id")
    _arg(args, "task_dir")


def _research_run(args: dict, *, job_id: str = "") -> tuple[int, dict]:
    """okuro's quality check of the run's research (owner decisions
    a672aaaa, 2026-10-25 "B"): the research step's report answers the five
    points with sources, or NOT FOUND with where it was looked for. PASS: the
    agent that writes the Recipe starts from it. FAIL: the run ends with the
    points that are missing — the honest exit, never a Recipe written from
    a guess and never a question of its own."""
    from okuro.ai_models import research_check as RC

    path = Path(_arg(args, "task_dir")) / RC.RESEARCH_FILE
    if not path.exists():
        reason = f"the research step handed over no research ({RC.RESEARCH_FILE})"
        return 0, {"passed": False, "end_run": {"reason": reason}, "summary": reason}
    result = RC.check(path.read_text(encoding="utf-8"))
    if result["passed"]:
        return 0, {"passed": True, "points": result["points"], "research": str(path),
                   "summary": "the research answers all five points, each sourced"}
    reason = ("the research is incomplete — not answered with sources: "
              + "; ".join(f"{p['title']} ({p['why']})" for p in result["points"]
                          if not p["ok"]))
    return 0, {"passed": False, "points": result["points"], "research": str(path),
               "end_run": {"reason": reason}, "summary": reason}


RESEARCH = Work(_research_validate, _research_run,
                lambda args: f"research check {args.get('request_id')}")


# -- the served kind's test: okuro's own activation -------------------------------

#: Where the served workflow's agent hands over the bundles it pulled, one id
#: per line (workflow_defs/model-onboarding-served.yaml).
SERVED_HANDOVER = "work/okuro-served.txt"


def _activation_validate(args: dict) -> None:
    _arg(args, "request_id")
    _arg(args, "task_dir")


def _activation_run(args: dict, *, job_id: str = "", activate: Optional[Callable] = None,
                    root: Optional[Path] = None) -> tuple[int, dict]:
    """okuro's own test of a kind it serves itself: each bundle the agent
    handed over is activated under okuro's GPU broker (inference.activation:
    started, proved — chat, tools, speed; a picture for a vision model; a
    voice for speech — and stamped). Activated = served from now on, the
    owner's standing decision (c3724cfd: no Recipe, no go-live question). No
    activated bundle ends the run with okuro's own reason — the honest exit —
    never a gap patched by hand."""
    from okuro.ai_models.bundle import bundles_root, load_bundle
    from okuro.inference import activation as A

    hand = Path(_arg(args, "task_dir")) / SERVED_HANDOVER
    ids = list(dict.fromkeys(ln.strip() for ln in (
        hand.read_text(encoding="utf-8").splitlines() if hand.exists() else []) if ln.strip()))
    base = Path(root) if root is not None else Path(bundles_root())
    results: list[dict] = []
    for bid in ids:
        b = load_bundle(base / bid)
        if b is None:
            results.append({"bundle": bid, "state": "missing", "why": "no such bundle here"})
            continue
        if not A.is_activatable(b):
            results.append({"bundle": bid, "state": "none", "why": (
                f"okuro has no qualifier for a {b.capability} model: it cannot serve one yet")})
            continue
        if not A.is_activated(b):
            try:
                (activate or A.activate_bundle)(bid)
            except Exception as exc:  # noqa: BLE001 — its stamp or this says why
                log.warning("activation of %s raised: %r", bid, exc)
            b = load_bundle(base / bid) or b
        q = getattr(b, "qualification", None) or {}
        state = A.activation_state(b)
        results.append({"bundle": bid, "state": state,
                        "why": "" if state == "activated" else str(q.get("error") or state)})
    done = [r["bundle"] for r in results if r["state"] == "activated"]
    if done:
        return 0, {"activated": done, "results": results,
                   "summary": f"activated: {', '.join(done)} — okuro serves it from now on"}
    why = ("the agent handed over no bundle" if not ids else
           "; ".join(f"{r['bundle']}: {r['why']}" for r in results))
    return 0, {"activated": [], "results": results,
               "end_run": {"reason": f"okuro could not activate the model — {why}"},
               "summary": f"not activated — {why}"}


ACTIVATION = Work(_activation_validate, _activation_run,
                  lambda args: f"activation {args.get('request_id')}")

__all__ = ["ACTIVATION", "FIT", "RESEARCH", "SERVED_HANDOVER", "VERDICT", "Work",
           "record_fit_feedback"]
