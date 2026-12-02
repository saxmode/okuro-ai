# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The `test_batch` job kind (O6), in make_test_batch.py so no tool takes it for a test file. Runs a list of Make test runs —
#          each an explicit Recipe id + version, words / start picture, seed,
#          quality — in SLICES of <= 6 through the one slice loop of every
#          Make batch (jobs/make_batch.run_slices: owner jobs first, GPU-wait
#          requeue, no slice 03:30–06:30 -> exit 78, re-queued until 06:30);
#          this kind's row store is a file, <jobs dir>/<id>.batch.json.
#          At the end the batch is linked to every tested version through
#          recipes.add_test_run(run={batch}). Result: asset ids per
#          (version, words, seed) + the executed settings from meta.run.
# index: SLICE_MAX | validate (+ no child or minor in the words,
#        ai_models.testset_subjects) | class MakePort (make_batch.MakeLine + submit/executed/link) |
#        is_gpu_wait (make_batch's) | class Batch (the file row store) | progress | run |
#        review_aid_dir / _build_review_aid (the review aid, after the batch)
# AGENT_HEADER_END -->
"""Test batch job.

args::

    {"items": [{"recipe_id": "film/wan-2.2", "version": 3, "words": "...",
                "image": "<asset id>"?, "end_image": "<asset id>"?, "seed": 42, "quality": "quick",
                "lever_values": {"<lever id>": value}?, "sweep": {...}?,
                "format": {"<the Module's format knob>": value}?}, ...],
     "batch": "tb-..."?,          # default tb-<job id>
     "slice": 6?,                 # 1..6
     "requeue_max": 6?,           # GPU-wait resubmits per run before it fails
     "poll_s": 10?}

Exit: 0 when at least one run produced a result (failed runs are listed in the
result), 3 when none could, 78 = quiet window (re-queued until 06:30).
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable, Optional

from okuro.jobs.make_batch import (DONE, FAILED, PENDING, POLL_S, REQUEUE_MAX, SLICE_MAX,
                                   SUBMITTED, MakeLine, is_gpu_wait, run_slices)

QUALITIES = ("quick", "best")
#: An item's keys that are not an input port: every other key names one of
#: the Module's ports (image, end_image, mask, audio, video …) and carries a
#: Made asset id — okuro keeps no list of ports (they are the Module's data).
ITEM_KEYS = frozenset({"recipe_id", "version", "words", "seed", "quality", "lever_values",
                       "sweep", "batch", "format"})


def input_ports(item: dict) -> dict:
    """``{port: asset id}`` — the item's input files by port name."""
    return {k: v for k, v in (item or {}).items() if k not in ITEM_KEYS and v}


def validate(args: dict) -> None:
    items = args.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("test_batch needs args.items: a non-empty list of runs")
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            raise ValueError(f"items[{i}] must be an object")
        if not isinstance(it.get("recipe_id"), str) or not it["recipe_id"]:
            raise ValueError(f"items[{i}].recipe_id is required (an explicit Recipe id)")
        if not isinstance(it.get("version"), int) or isinstance(it.get("version"), bool):
            raise ValueError(f"items[{i}].version must be an integer (an explicit Recipe version)")
        if not (str(it.get("words") or "").strip() or input_ports(it)):
            raise ValueError(f"items[{i}] needs words or an input file (a picture, mask, "
                             "sound or clip by its port name)")
        if not isinstance(it.get("seed"), int) or isinstance(it.get("seed"), bool):
            raise ValueError(f"items[{i}].seed must be an integer (explicit, so versions compare)")
        if it.get("quality", "quick") not in QUALITIES:
            raise ValueError(f"items[{i}].quality is quick or best")
        if it.get("sweep") and it.get("quality", "quick") != "quick":
            raise ValueError(f"items[{i}] is a lever sweep run — Quick only (decision D4)")
    sl = args.get("slice", SLICE_MAX)
    if not isinstance(sl, int) or not 1 <= sl <= SLICE_MAX:
        raise ValueError(f"args.slice is 1..{SLICE_MAX}")
    # owner rule 2026-10-16: no child and no minor as a test subject. Here, so
    # a plan's drawn args, a hand-written args file (read at start) and the
    # unit itself are all refused the same way — typed permanent.
    from okuro.ai_models.testset_subjects import check_texts

    check_texts((f"items[{i}]", str(it.get("words") or "")) for i, it in enumerate(items))
    _check_formats(items)


def _check_formats(items: list) -> None:
    """An item's ``format`` ({"seconds": 9}) is checked against ITS pinned
    version before any run starts: refused with the reason (a length the
    version cannot make, a format the Module does not have), never clamped. A
    version the store does not hold is left to the run."""
    from okuro.ai_models import recipes as R
    from okuro.media import make

    for i, it in enumerate(items):
        fmt = (it or {}).get("format")
        if not fmt:
            continue
        try:
            rec = R.get(str(it["recipe_id"]), int(it["version"]))
        except Exception:  # noqa: BLE001 — no store: the run checks it
            rec = None
        try:
            if rec is not None:
                make.checked_format(rec["module"], fmt, rec)
            elif not isinstance(fmt, dict):
                raise ValueError("format is {<format knob>: value}")
        except ValueError as exc:
            raise ValueError(f"items[{i}] ({it.get('recipe_id')} v{it.get('version')}): "
                             f"{exc}") from None


# ---- the Make seam -----------------------------------------------------------

class MakePort(MakeLine):
    """What the batch needs from Make: :class:`~okuro.jobs.make_batch.MakeLine`
    (a run's state, the owner's line) plus the pinned test run, its executed
    settings and the link to the tested version. The default talks to this
    process's Make queue — tests pass a fake."""

    def submit(self, item: dict, batch: str) -> str:
        from okuro.media import make

        return make.submit_test_run(
            recipe_id=item["recipe_id"], version=item["version"], words=item.get("words") or "",
            seed=item["seed"], quality=item.get("quality", "quick"), image=item.get("image"),
            end_image=item.get("end_image"), batch=batch, queue=self._q(),
            lever_values=item.get("lever_values"), inputs=input_ports(item),
            format=item.get("format")).id

    def executed(self, asset_id: str) -> dict:
        from okuro.assets import store

        meta = (store.get_asset(asset_id) or {}).get("meta") or {}
        if isinstance(meta, str):
            meta = json.loads(meta or "{}")
        run = meta.get("run") or {}
        return {"recipe_id": run.get("recipe_id"), "version": run.get("recipe_version"),
                "pinned": bool(run.get("pinned")), "executed": run.get("executed") or {},
                "mismatch": run.get("mismatch") or []}

    def link(self, recipe_id: str, version: int, run: dict) -> dict:
        from okuro.ai_models import recipes as R

        return R.add_test_run(recipe_id, version, run, created_by="okuro-job-test_batch")


# ---- progress (survives the unit: quiet window, lost unit, restart) ----------

class Batch:
    """The test batch's row store (make_batch.RowStore): one JSON file."""

    def __init__(self, path: Optional[Path], items: list[dict]):
        self.path = path
        self.data = None
        if path and path.exists():
            try:
                self.data = json.loads(path.read_text())
            except (OSError, ValueError):
                self.data = None
        if not self.data or len(self.data.get("runs") or []) != len(items):
            self.data = {"runs": [{"item": dict(it), "status": PENDING, "make_job": None,
                                   "requeues": 0, "asset_ids": [], "error": None}
                                  for it in items],
                         "slices": 0, "linked": []}

    @property
    def runs(self) -> list[dict]:
        return self.data["runs"]

    @property
    def slices(self) -> int:
        return self.data["slices"]

    @slices.setter
    def slices(self, n: int) -> None:
        self.data["slices"] = n

    def save(self) -> None:
        if not self.path:
            return
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self.data, indent=1, sort_keys=True))
        tmp.replace(self.path)


def _default_state_path(job_id: str) -> Optional[Path]:
    if not job_id or job_id == "local":
        return None
    from okuro.jobs.store import jobs_dir

    d = jobs_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{job_id}.batch.json"


def progress(job_id: str) -> Optional[dict]:
    """READ-ONLY: how far a batch got, from its state file, or None.

    ``{"done", "failed", "total", "unit": "runs", "variants_done",
    "variants_total"}`` — a variant (one Recipe id + version) counts as done
    when every run of it settled (done or failed). Never creates the jobs
    dir and never raises: a missing or half-written file is "no progress
    known", which the caller shows as state + elapsed.
    """
    if not job_id or job_id == "local":
        return None
    try:
        from okuro.jobs.store import jobs_dir

        data = json.loads((jobs_dir() / f"{job_id}.batch.json").read_text())
        runs = list(data.get("runs") or [])
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    if not runs:
        return None
    settled = (DONE, FAILED)
    by_variant: dict = {}
    for r in runs:
        item = r.get("item") or {}
        key = (item.get("recipe_id"), item.get("version"))
        by_variant.setdefault(key, []).append(r.get("status") in settled)
    return {
        "done": sum(1 for r in runs if r.get("status") == DONE),
        "failed": sum(1 for r in runs if r.get("status") == FAILED),
        "total": len(runs),
        "unit": "runs",
        "variants_done": sum(1 for v in by_variant.values() if all(v)),
        "variants_total": len(by_variant),
    }


# ---- run ---------------------------------------------------------------------

def run(args: dict, *, job_id: str = "", port: Optional[MakePort] = None,
        clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep,
        tz: Optional[str] = None, state_path: Optional[Path] = None,
        max_loops: Optional[int] = None,
        review_aid: Optional[Callable[[dict, str], Optional[str]]] = None) -> tuple[int, dict]:
    """Inside the unit. ``(exit code, result)``.

    ``review_aid(result, job_id) -> aid.json path`` builds the review aid
    (okuro.media.review_aid) once the batch settled; the unit's own Make line
    (no injected port) uses the real one, a test passes its own or none."""
    from okuro.jobs.kinds import EXIT_QUIET, EXIT_REFUSED

    if port is None and review_aid is None:
        review_aid = _build_review_aid
    port = port or MakePort()
    batch_id = str(args.get("batch") or f"tb-{job_id or int(clock())}")
    size = int(args.get("slice", SLICE_MAX))
    rq_max = int(args.get("requeue_max", REQUEUE_MAX))
    poll = float(args.get("poll_s", POLL_S))
    b = Batch(state_path or _default_state_path(job_id), args["items"])
    # 1.-2. the slice loop every Make batch shares (jobs/make_batch.py)
    quiet, log = run_slices(b, line=port, submit=lambda r: port.submit(r["item"], batch_id),
                            size=size, requeue_max=rq_max, poll=poll, clock=clock, sleep=sleep,
                            tz=tz, max_loops=max_loops, name="test_batch")
    if quiet:
        return EXIT_QUIET, _result(b, batch_id, log, port, partial=True,
                                   summary="quiet window 03:30–06:30 — continues at 06:30")
    # 3. link the batch to every version that produced a result (idempotent)
    for rid, ver in sorted({(r["item"]["recipe_id"], r["item"]["version"])
                            for r in b.runs if r["status"] == DONE}):
        key = f"{rid}@{ver}"
        if key in b.data["linked"]:
            continue
        quals = {r["item"].get("quality", "quick") for r in b.runs
                 if (r["item"]["recipe_id"], r["item"]["version"]) == (rid, ver)}
        run_row = {"batch": batch_id, "comment": f"test_batch job {job_id}"}
        if len(quals) == 1:
            run_row["quality"] = quals.pop()
        port.link(rid, ver, run_row)
        b.data["linked"].append(key)
        b.save()
    done = [r for r in b.runs if r["status"] == DONE]
    res = _result(b, batch_id, log, port, partial=False,
                  summary=f"{len(done)} of {len(b.runs)} run(s) done in {b.data['slices']} top-up(s), "
                          f"{sum(r['requeues'] for r in b.runs)} GPU-wait requeue(s), "
                          f"{b.rounds} round(s) ({b.look_s:.1f} s reading Make's line), "
                          f"batch {batch_id}")
    # 4. the review aid (comparison sheet, checks, measured differences,
    # recommendation) — built here, in the durable unit, so the job watcher
    # that settles the step only stores it. Never fails the batch.
    if done and review_aid is not None:
        try:
            path = review_aid(res, job_id)
        except Exception as exc:  # noqa: BLE001
            path = None
            res["log"] = list(res.get("log") or []) + [f"review aid not built: {exc!r}"[:300]]
        if path:
            res["review_aid"] = path
    return (0 if done else EXIT_REFUSED), res


def review_aid_dir(job_id: str) -> Optional[Path]:
    """<jobs dir>/<id>.review — the aid's working dir (sheets + aid.json).
    Where the outputs land in an isolation, under ITS home: the pictures the
    aid makes from those results (sheets, a clip's frames) never land in
    okuro's folders, also when a build stops halfway."""
    if not job_id or job_id == "local":
        return None
    from okuro.extensions.isolation import output_scope

    iso = output_scope()
    if iso is not None:
        return iso.home / "review" / f"{job_id}.review"
    from okuro.jobs.store import jobs_dir

    return jobs_dir() / f"{job_id}.review"


def _build_review_aid(result: dict, job_id: str) -> Optional[str]:
    d = review_aid_dir(job_id)
    if d is None:
        return None
    from okuro.media.review_aid import prepare

    return prepare(result, work_dir=d)


def _result(b: Batch, batch_id: str, log: list[str], port: MakePort, *, partial: bool,
            summary: str) -> dict:
    results, failed = [], []
    for r in b.runs:
        it = r["item"]
        row = {"recipe_id": it["recipe_id"], "version": it["version"], "words": it.get("words"),
               "image": it.get("image"), "end_image": it.get("end_image"),
               "inputs": input_ports(it),
               "seed": it["seed"], "quality": it.get("quality", "quick"),
               "make_job": r["make_job"], "requeues": r["requeues"], "status": r["status"]}
        for k in ("lever_values", "sweep", "reference", "format"):   # levers W2: grouped by the aid
            if it.get(k):
                row[k] = it[k]
        if r["status"] == DONE:
            row["asset_ids"] = r["asset_ids"]
            ex = {}
            for aid in r["asset_ids"]:
                try:
                    ex[aid] = port.executed(aid)
                except Exception as exc:  # noqa: BLE001 — the asset exists; the read failed
                    ex[aid] = {"error": str(exc)[:200]}
            row["executed"] = ex
            results.append(row)
        elif r["status"] == FAILED:
            failed.append({**row, "error": r["error"], "error_class": r.get("error_class")})
    return {"batch": batch_id, "partial": partial, "slices": b.data["slices"],
            "requeues": sum(r["requeues"] for r in b.runs), "results": results, "failed": failed,
            "linked": list(b.data["linked"]), "log": log[-50:], "summary": summary}


__all__ = ["MakePort", "REQUEUE_MAX", "SLICE_MAX", "is_gpu_wait", "review_aid_dir", "run",
           "validate"]
