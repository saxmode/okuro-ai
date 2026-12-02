# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The `acceptance` job kind (okuro-produce P3a, plan f763cdcd §7):
#          okuro proves a Recipe version works by RUNNING it itself, never
#          from an agent's paperwork. Per target (a Recipe version + the
#          image it runs in) ONE fresh container — network off; image, store
#          and the golden inputs read-only — runs the version's GOLDEN SET:
#          fixed inputs and seeds with the words the model got RECORDED once
#          (replayed, never translated again, so a fixed seed reproduces).
#          THE VERDICT RULE (review c8117a2e): every check must come back
#          True — unknown is never accepted. The runner's report is part of
#          the contract: a missing fact is the PLATFORM failing
#          (runner_failed), a broken promise or a file that is not this run's
#          result is an integrity fault — neither writes a row on the Recipe.
#          Only result checks (okuro's per-kind checks; speech heard on the
#          CPU; the file is what the run declared; the words are the golden
#          set's) judge the model: then a sheet (reference | this run), peak
#          VRAM, one run record per result (accepted / image_digest / lease),
#          the tested_with test-run row and one feedback_log row. A vision
#          model's sanity line is shown, never deciding, within a time budget.
#          The container runner is a SEAM: P1a's cell runner is wired into
#          _default_runner in wave 2; tests pass a fake. Also here, okuro's
#          alone (no MCP tool, no agent args): build_golden (a version's
#          golden set from its last passing test batch per quality) and
#          regression_set (every live Recipe, said what a base change on an
#          arch does with it).
# index: constants / exit codes | runner contract (module docstring) |
#        validate | AcceptancePort (LocalPort + golden_written_sha256 + link +
#        feedback) | _default_runner (the seam, None until P1a) | _Fault
#        (platform / integrity: no Recipe rows) | _Seams (lazy vision + CPU
#        speech) | run | _target (golden intact -> stage -> empty out dir ->
#        plan -> runner -> _report (facts, promises, files) -> _run_of ->
#        sheet) | _foreign (a file that is not this run's result) |
#        _words_used / _words_check | _look (budgeted) | _sheet |
#        _record_target | progress | build_golden / store_golden |
#        recipe_arch / regression_set
# AGENT_HEADER_END -->
"""Acceptance job.

args::

    {"targets": [{"recipe_id": "draw/image.x", "version": 3,
                  "image": {"digest": "sha256:…", "tag": "okuro/comfyui-ada:r3+x"}?}],
     "vlm": true?,        # the vision model's sanity line (default on; local engine only)
     "asr": true?,        # hear speech with the CPU recognizer (default on; speech
                          # without it is refused, never accepted unheard)
     "label": "…"?}

THE RUNNER SEAM — ``runner(plan) -> outcome``, one call per target, one fresh
container per call. ``plan``::

    {"recipe": {id, version, module, model_ref, runner}, "image": {digest, tag} | None,
     "network": "none", "fresh": true, "read_only": [<golden dir>], "store": "read_only",
     "out_dir": "<dir, emptied, the only writable mount>", "words": "replay",
     "items": [{"key", "n", "quality", "seed", "words", "sent", "by", "image": path | None,
                "out_dir"}]}

``words: replay`` — the runner skips the Recipe's prompt step and gives the
model ``sent`` as that step's result (a driver, when the version has one,
still runs after it). ``outcome`` — every field REQUIRED unless marked::

    {"image_digest": "sha256:…", "network": "none", "fresh": true,
     "lease"?: {"id", "gpu", …}, "peak_vram_mb"?: 21500,
     "runs": [{"key", "ok": bool, "error"?, "wall_s"?, "peak_vram_mb"?,
               # when ok:
               "files": [paths under the item's out_dir, written during the run],
               "executed": <run_record.walk_executed of the submitted graph>,
               "prompt": <the prompt step the run used>   # or executed.prompt_sent
               }]}

Exit: 0 every target accepted · 6 a target was judged and not accepted
(permanent ``not_accepted``) · 3 refused or an integrity fault (no golden set,
no runner, speech with no recognizer, a changed golden set / input, another
image, an open network, a file that is not the run's) · 1 the platform failed
(``runner_failed``: the runner crashed or did not report; ``checker_failed``:
okuro's own speech recognizer failed) — transient.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Callable, Optional

from okuro.jobs.kinds import EXIT_NOT_ACCEPTED, EXIT_REFUSED
from okuro.media.review_aid.ports import LocalPort

log = logging.getLogger("okuro.jobs.acceptance")

#: targets one job may carry
MAX_TARGETS = 50
#: who writes the test-run and feedback rows
ACTOR = "okuro-job-acceptance"
#: the base families an image serves -> the Recipe runners that run on it
BASE_RUNNERS = {"comfyui": ("comfy-graph",), "pyapp": ("runtime-http",), "llama": ("llama",)}
#: GPU compute capability -> the arch name of the per-arch base images
#: (plan §3a: okuro/comfyui-ada, okuro/comfyui-bw). A revision row's own
#: ``arch`` (P1c) and a Recipe's ``runtime_pin.arch`` (P3d) win over this.
ARCH_BY_CAP = {"8.9": "ada", "12.0": "bw"}
#: seconds the vision sanity line may take per target, all inputs together
LOOK_BUDGET_S = 300.0
#: a result file counts when written no earlier than this before the run
#: started (filesystem time granularity)
_CLOCK_SLACK_S = 1.0
#: platform failures a retry may clear (exit 1); every other refusal is exit 3
_TRANSIENT_CAUSES = ("runner_failed", "checker_failed")

Runner = Callable[[dict], dict]


# ---- args ----------------------------------------------------------------------

def validate(args: dict) -> None:
    targets = args.get("targets")
    if not isinstance(targets, list) or not targets:
        raise ValueError("acceptance needs args.targets: a non-empty list of Recipe versions")
    if len(targets) > MAX_TARGETS:
        raise ValueError(f"acceptance takes at most {MAX_TARGETS} targets per job")
    for i, t in enumerate(targets):
        if not isinstance(t, dict):
            raise ValueError(f"targets[{i}] must be an object")
        if not isinstance(t.get("recipe_id"), str) or not t["recipe_id"]:
            raise ValueError(f"targets[{i}].recipe_id is required (an explicit Recipe id)")
        if not isinstance(t.get("version"), int) or isinstance(t.get("version"), bool):
            raise ValueError(f"targets[{i}].version must be an integer (an explicit version)")
        img = t.get("image")
        if img is not None and not (isinstance(img, dict) and isinstance(img.get("digest"), str)
                                    and img["digest"].startswith("sha256:")):
            raise ValueError(f"targets[{i}].image is {{digest: 'sha256:…', tag?}} or absent")
    for flag in ("vlm", "asr"):
        if flag in args and not isinstance(args[flag], bool):
            raise ValueError(f"args.{flag} is true or false")


# ---- the store seam --------------------------------------------------------------

class AcceptancePort(LocalPort):
    """What the job reads (LocalPort: Recipe version with its golden set,
    Module, a Made item, an asset's file; the sha256 the last golden_set
    event recorded) and the two rows it writes. Tests pass a fake."""

    def golden_written_sha256(self, recipe_id: str, version: int) -> Optional[str]:
        from okuro.ai_models import recipes as R

        return R.golden_written_sha256(recipe_id, version)

    def link(self, recipe_id: str, version: int, run: dict) -> dict:
        from okuro.ai_models import recipes as R

        return R.add_test_run(recipe_id, version, run, created_by=ACTOR)

    def feedback(self, recipe_id: str, version: int, **row) -> dict:
        from okuro.ai_models import recipes as R

        return R.add_feedback(recipe_id, version, source="acceptance", created_by=ACTOR, **row)


def _default_runner() -> Optional[Runner]:
    """The container runner, or None. Wave 2 wires P1a's cell runner here
    (plan f763cdcd §8: P3a depends on P1a's runner seam); until then the job
    refuses plainly instead of running anything another way."""
    return None


class _Fault(Exception):
    """The target is not judged: okuro's platform failed (runner_failed,
    checker_failed), a promise broke or a file is not the run's
    (integrity), or it cannot run (missing_input, not_runnable,
    invalid_args). Never a row on the Recipe version."""

    def __init__(self, cause: str, why: str):
        super().__init__(why)
        self.cause = cause


class _Seams:
    """The vision and speech seams, resolved lazily: a job that never sees a
    picture never asks for a vision engine, one that never hears speech never
    imports a recognizer. A seam passed in wins; ``vlm`` / ``asr`` false
    turn only the defaults off."""

    def __init__(self, *, ask, asr, vlm: bool, hear: bool):
        self._ask, self._asr = ask, asr
        self._want = {"ask": ask is None and vlm, "asr": asr is None and hear}

    def ask(self):
        if self._want["ask"]:
            from okuro.media.review_aid import look

            self._want["ask"], self._ask = False, look.local_vlm()
        return self._ask

    def asr(self):
        if self._want["asr"]:
            from okuro.media.review_aid import look

            self._want["asr"], self._asr = False, look.local_asr()
        return self._asr


# ---- run -------------------------------------------------------------------------

def run(args: dict, *, job_id: str = "", runner: Optional[Runner] = None,
        port: Optional[AcceptancePort] = None, ask=None, asr=None,
        work_dir: Optional[Path] = None) -> tuple[int, dict]:
    """Inside the unit: ``(exit code, result)``. ``ask`` / ``asr`` are the
    vision and speech seams (review_aid.look); None = this computer's own
    engines when args allow them."""
    from okuro.jobs import progress as P
    from okuro.jobs.failure import PERMANENT, TRANSIENT, failed

    port = port or AcceptancePort()
    runner = runner or _default_runner()
    seams = _Seams(ask=ask, asr=asr, vlm=args.get("vlm", True), hear=args.get("asr", True))
    work = Path(work_dir) if work_dir else _work_dir(job_id)
    work.mkdir(parents=True, exist_ok=True)
    targets = list(args["targets"])
    P.claim("targets", len(targets))
    out: list[dict] = []
    for t in targets:
        try:
            res = _target(t, port=port, runner=runner, work=work, seams=seams)
        except _Fault as f:
            res = {"recipe_id": t["recipe_id"], "version": t["version"], "accepted": False,
                   "judged": False, "refused": str(f), "cause": f.cause}
        out.append(res)
        if res.get("judged"):
            _record_target(res, port=port, job_id=job_id)
        P.advance("targets")
    ok = bool(out) and all(r.get("accepted") for r in out)
    result = {"accepted": ok, "targets": out, "work_dir": str(work),
              "summary": f"{sum(1 for r in out if r.get('accepted'))} of {len(out)} target(s) "
                         f"accepted — " + "; ".join(_line(r) for r in out)}
    (work / "acceptance.json").write_text(json.dumps(result, indent=1, default=str))
    if ok:
        return 0, result
    model = next((r for r in out if r.get("judged") and not r.get("accepted")), None)
    if model is not None:
        return EXIT_NOT_ACCEPTED, {**result, "error": _line(model),
                                   **failed(PERMANENT, "not_accepted", _line(model))}
    first = next(r for r in out if not r.get("accepted"))
    cause, why = first.get("cause") or "not_runnable", first.get("refused") or "nothing ran"
    transient = cause in _TRANSIENT_CAUSES
    return (1 if transient else EXIT_REFUSED), {
        **result, "error": why, **failed(TRANSIENT if transient else PERMANENT, cause, why)}


def _work_dir(job_id: str) -> Path:
    if job_id and job_id != "local":
        from okuro.jobs.store import jobs_dir

        d = jobs_dir() / f"{job_id}.acceptance"
    else:
        d = Path(tempfile.mkdtemp(prefix="okuro-acceptance-"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _fresh_dir(d: Path) -> None:
    """``d`` emptied (a leftover of an earlier run is never a result)."""
    try:
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True)
    except OSError as exc:
        raise _Fault("runner_failed", f"the output dir {d} could not be emptied: {exc}") from exc


def _golden_of(rec: dict, port) -> dict:
    """The version's golden set, refused unless it is whole and is exactly
    what its last golden_set event recorded."""
    from okuro.ai_models import recipes as R

    rid, ver = rec.get("id"), rec.get("version")
    golden = rec.get("golden") or {}
    if not golden.get("inputs"):
        raise _Fault("missing_input", f"{rid} v{ver} has no golden set — build it first "
                                      f"(okuro recipes golden {rid} --version {ver} --write)")
    try:
        R.check_golden(golden)
    except R.RecipeError as exc:
        raise _Fault("integrity", f"{rid} v{ver}'s stored golden set is broken: {exc}") from exc
    written = port.golden_written_sha256(rid, int(ver))
    if written is None:
        raise _Fault("integrity", f"{rid} v{ver}'s golden set has no golden_set event — it was "
                                  "not written through recipes.set_golden; rebuild it")
    if written != R.golden_sha256(golden):
        raise _Fault("integrity", f"{rid} v{ver}'s golden set changed since it was written "
                                  f"(recorded {written[:12]}, now "
                                  f"{R.golden_sha256(golden)[:12]}) — rebuild it with a reason")
    return golden


def _target(t: dict, *, port, runner: Optional[Runner], work: Path, seams: _Seams) -> dict:
    """One Recipe version in one fresh container. Raises :class:`_Fault`
    for anything that is not the model's own result."""
    from okuro.media.review_aid import kinds as K

    rid, ver = t["recipe_id"], int(t["version"])
    rec = port.recipe(rid, ver)
    if rec is None:
        raise _Fault("invalid_args", f"{rid} has no version {ver}")
    golden = _golden_of(rec, port)
    if runner is None:
        raise _Fault("not_runnable", "no container runner is wired yet (P1a's cell runner, "
                                     "wave 2) — okuro runs acceptance in a fresh container only")
    mod = port.module(rec.get("module") or "") or {}
    kind = K.kind_of(None, str((mod.get("output") or {}).get("type") or ""),
                     mod.get("capabilities") or ())
    fam = K.FAMILY.get(kind, "picture")
    asr = seams.asr() if kind == "speech" else None
    if kind == "speech" and asr is None:
        raise _Fault("not_runnable", "speech cannot be accepted unheard: no speech recognizer "
                                     "here (faster-whisper on the CPU) or args.asr is false")
    tdir = work / f"{_slug(rid)}-v{ver}"
    gdir, odir = tdir / "golden", tdir / "out"
    _fresh_dir(gdir)
    _fresh_dir(odir)

    # 1. the golden inputs, staged read-only, each checked against its record;
    # neither they nor the reference results may come back as a "result"
    items, problems, inputs, forbidden = [], [], {}, {}
    for g in golden["inputs"]:
        n = int(g["n"])
        staged = None
        if g.get("image"):
            src = port.file(str(g["image"]))
            if src is None or not Path(src).exists():
                problems.append(f"input {n}: its start picture {g['image']} is gone")
                continue
            if g.get("image_sha256") and _sha256(Path(src)) != g["image_sha256"]:
                problems.append(f"input {n}: its start picture changed since the golden set "
                                "was built")
                continue
            staged = gdir / f"{n}{Path(src).suffix or '.png'}"
            shutil.copyfile(src, staged)
            forbidden[_sha256(staged)] = f"it is golden input {n}'s start picture"
        ref = (g.get("reference") or {}).get("asset_id")
        ref_file = port.file(str(ref)) if ref else None
        if ref_file is not None and Path(ref_file).exists():
            forbidden.setdefault(_sha256(Path(ref_file)), f"it is input {n}'s reference result "
                                                          "from the golden set's test batch")
        inputs[n] = staged
        items.append({"key": f"in{n}", "n": n, "quality": g["quality"], "seed": int(g["seed"]),
                      "words": g.get("words") or "", "sent": g["sent"], "by": g.get("by"),
                      "image": str(staged) if staged else None, "out_dir": str(odir / f"in{n}")})
    if problems:
        raise _Fault("integrity", "the golden set cannot be replayed: " + "; ".join(problems[:3]))

    # 2. one fresh container, network off, the golden words replayed
    plan = {"recipe": {k: rec.get(k) for k in ("id", "version", "module", "model_ref", "runner")},
            "image": t.get("image"), "network": "none", "fresh": True,
            "read_only": [str(gdir)], "store": "read_only", "out_dir": str(odir),
            "words": "replay", "items": items}
    started = time.time()
    try:
        outcome = runner(plan)
    except Exception as exc:  # noqa: BLE001 — the platform failed, not the model
        raise _Fault("runner_failed", f"the container runner failed: {type(exc).__name__}: "
                                      f"{str(exc)[:300]}") from exc

    # 3. the report: every fact present, every promise kept, every file the run's
    by_key, files = _report(outcome, items, rec=rec, want=(t.get("image") or {}).get("digest"),
                            started=started, forbidden=forbidden)
    got = outcome["image_digest"]
    container = [_check("image", True, f"ran {got}"), _check("network_off", True, "network none"),
                 _check("fresh", True, "a fresh container")]

    # 4. the model's results, judged — every check must be True
    budget = {"left": LOOK_BUDGET_S, "stopped": None}
    runs = [_run_of(it, by_key[it["key"]], files[it["key"]], rec=rec, kind=kind, fam=fam,
                    golden=golden, input_path=inputs.get(it["n"]), seams=seams, asr=asr,
                    digest=got, lease=outcome.get("lease"), tdir=tdir, budget=budget)
            for it in items]
    peak = outcome.get("peak_vram_mb")
    if not isinstance(peak, (int, float)):
        peaks = [r["peak_vram_mb"] for r in runs if isinstance(r.get("peak_vram_mb"), (int, float))]
        peak = max(peaks) if peaks else None
    res = {"recipe_id": rid, "version": ver, "module": rec.get("module"),
           "model_ref": rec.get("model_ref"), "kind": kind, "family": fam, "judged": True,
           "accepted": all(r["accepted"] for r in runs), "image": t.get("image"),
           "image_digest": got, "lease": outcome.get("lease") or None, "container": container,
           "peak_vram_gb": round(float(peak) / 1024.0, 2) if peak is not None else None,
           "golden_built_at": golden.get("built_at"), "runs": runs,
           "failures": [f"input {r['n']} ({r['quality']}): {f}" for r in runs
                        for f in r["failures"]],
           **({"asr": dict(getattr(asr, "info", {}) or {})} if asr is not None else {}),
           **({"look_stopped": budget["stopped"]} if budget["stopped"] else {})}
    res["sheets"] = _sheet(res, golden=golden, port=port, inputs=inputs, tdir=tdir)
    return res


def _report(outcome, items: list[dict], *, rec: dict, want: Optional[str], started: float,
            forbidden: dict) -> tuple[dict, dict]:
    """The runner's report checked BEFORE anything is judged: a missing fact
    is ``runner_failed``; another image, an open network, a container that
    is not fresh, a file that is not this run's result are ``integrity``.
    Returns ``(runs by key, the run's files by key)``."""
    if not isinstance(outcome, dict):
        raise _Fault("runner_failed", "the container runner reported nothing")
    missing = [k for k in ("image_digest", "network", "fresh", "runs") if k not in outcome]
    if missing:
        raise _Fault("runner_failed", "the container runner did not report "
                                      + ", ".join(missing) + " — nothing can be judged")
    got = outcome["image_digest"]
    if not (isinstance(got, str) and got.startswith("sha256:")):
        raise _Fault("runner_failed", f"the container runner reported no image digest ({got!r})")
    if want and got != want:
        raise _Fault("integrity", f"the container ran image {got}, not the {want} asked for")
    if outcome["network"] != "none":
        raise _Fault("integrity", f"the container ran with network {outcome['network']!r}, "
                                  "not none")
    if outcome["fresh"] is not True:
        raise _Fault("integrity", "the container was not a fresh one")
    by_key = {str(r.get("key")): r for r in outcome["runs"] or [] if isinstance(r, dict)}
    files: dict[str, list[Path]] = {}
    for it in items:
        n, r = it["n"], by_key.get(it["key"])
        if r is None:
            raise _Fault("runner_failed", f"the container runner reported no run for input {n}")
        if not r.get("ok"):
            files[it["key"]] = []
            continue
        named = [f for f in r.get("files") or [] if f]
        if not named:
            raise _Fault("runner_failed", f"input {n}: the runner says it ran but names no file")
        if not isinstance(r.get("executed"), dict) or not r["executed"]:
            raise _Fault("runner_failed", f"input {n}: the runner recorded no executed graph "
                                          "— what ran cannot be checked")
        if _words_used(it, r, rec) is None:
            raise _Fault("runner_failed", f"input {n}: the runner recorded no words — the "
                                          "replay cannot be checked")
        for f in named:
            why = _foreign(Path(f), Path(it["out_dir"]), started, forbidden)
            if why:
                raise _Fault("integrity", f"input {n}: {f} is not this run's result — {why}")
        files[it["key"]] = [Path(f).resolve() for f in named]
    return by_key, files


def _foreign(f: Path, out_dir: Path, started: float, forbidden: dict) -> Optional[str]:
    """Why ``f`` is not a result of THIS run, or None: it must exist under
    the item's output dir (links resolved), be written no earlier than the
    run started (max of mtime and ctime — a copy keeps an old mtime but gets
    a new ctime), and be neither a golden input nor a reference result."""
    try:
        real = f.resolve(strict=True)
    except (OSError, RuntimeError):
        return "the file does not exist"
    if not real.is_file():
        return "it is not a file"
    root = out_dir.resolve()
    if root not in real.parents:
        return f"it is not under the run's output dir {root}"
    st = real.stat()
    if max(st.st_mtime, st.st_ctime) < started - _CLOCK_SLACK_S:
        return "it is older than the run"
    return forbidden.get(_sha256(real))


def _check(name: str, ok: Optional[bool], detail: str) -> dict:
    return {"name": name, "ok": ok, "detail": detail}


def _same_text(a: str, b: str) -> bool:
    def norm(s: str) -> str:
        return " ".join(re.findall(r"[\w']+", str(s or "").lower()))
    return bool(norm(a)) and norm(a) == norm(b)


def _run_of(it: dict, r: dict, files: list[Path], *, rec: dict, kind: str, fam: str,
            golden: dict, input_path: Optional[Path], seams: _Seams, asr, digest, lease,
            tdir: Path, budget: dict) -> dict:
    """One golden input's run: its checks (every one must be True), its
    sanity line and its record."""
    from okuro.inference.run_record import build_run, mismatches, probe_output
    from okuro.media.review_aid import kinds as K
    from okuro.media.review_aid import look
    from okuro.media.review_aid import measure as M

    checks = [_check("ran", bool(r.get("ok")) and bool(files),
                     "made " + ", ".join(f.name for f in files) if r.get("ok") and files
                     else str(r.get("error") or "no file came out")[:200])]
    metrics, look_line, output = {}, None, {}
    if files:
        f = files[0]
        metrics = M.measure(fam, f, input_path if fam == "picture" else None)
        if kind == "speech":
            heard = look.heard(f, it["sent"] or it["words"], asr=asr)
            if heard.get("asr_failed"):
                raise _Fault("checker_failed", f"input {it['n']}: {heard['heard_error']}")
            metrics.update(heard)
        if fam == "text" and not metrics.get("error"):
            said = f.read_text(encoding="utf-8")
            metrics["echo"] = _same_text(said, it["sent"]) or _same_text(said, it["words"])
        checks += [_check(c["name"], c["ok"], str(c["detail"]))
                   for c in M.auto_checks(K.acceptance_checks(kind), fam, metrics)]
        output = probe_output(f)
        bad = mismatches(r["executed"], output)
        checks.append(_check("as_declared", not bad, "; ".join(bad) if bad
                             else "the file is what the run declared"))
        checks.append(_words_check(it, r, rec))
        if fam in ("picture", "video"):
            look_line = _look(f, fam, it, metrics, ask=seams.ask(), tdir=tdir, budget=budget)
    failures = [f"{c['name']} — {c['detail']}" for c in checks if c["ok"] is not True]
    accepted = not failures
    prompt = {"words": it["words"], "sent": it["sent"], "translated": it.get("by") == "translator",
              "replayed": True, "golden_built_at": golden.get("built_at")}
    record = build_run(
        run_meta={"recipe_id": rec.get("id"), "recipe_version": rec.get("version"),
                  "pinned": True, "executed": r.get("executed") or {}, "prompt": prompt,
                  **{k: r[k] for k in ("mode", "graph_sha256") if r.get(k)}},
        module=str(rec.get("module") or ""), quality=it["quality"],
        model_ref=rec.get("model_ref"), output=output,
        timings={"wall_s": r.get("wall_s")} if r.get("wall_s") is not None else {},
        accepted=accepted, image_digest=digest, lease=lease)
    return {"key": it["key"], "n": it["n"], "quality": it["quality"], "seed": it["seed"],
            "files": [str(f) for f in files], "accepted": accepted, "checks": checks,
            "failures": failures, "metrics": metrics, "look": look_line,
            "wall_s": r.get("wall_s"), "peak_vram_mb": r.get("peak_vram_mb"), "run": record}


def _words_used(it: dict, r: dict, rec: dict) -> Optional[tuple[str, str]]:
    """``(the words the run's model got, the words the replay gave it)``,
    read from what the run recorded: the prompt step it used (before a
    driver, when one changed them; a driver that makes the words gets the
    person's words), else the text at the graph's positive slot. None when
    the run recorded neither."""
    p = r.get("prompt") if isinstance(r.get("prompt"), dict) else {}
    if p.get("before_driver") is not None:
        return str(p["before_driver"]), it["sent"]
    if (rec.get("driver") or {}).get("handles_prompt"):
        return (str(p["words"]), it["words"]) if isinstance(p.get("words"), str) else None
    if isinstance(p.get("sent"), str):
        return p["sent"], it["sent"]
    sent = (r.get("executed") or {}).get("prompt_sent")
    return (sent, it["sent"]) if isinstance(sent, str) else None


def _words_check(it: dict, r: dict, rec: dict) -> dict:
    """Same words in, same words used."""
    pair = _words_used(it, r, rec)
    if pair is None:
        return _check("words_replayed", False, "the run recorded no words")
    used, given = pair
    return _check("words_replayed", used == given, "the model got the golden words"
                  if used == given else "the model got other words than the golden set's — "
                                        "not a replay")


def _look(f: Path, fam: str, it: dict, metrics: dict, *, ask, tdir: Path,
          budget: dict) -> Optional[dict]:
    """The vision model's sanity line on a picture (a clip: its middle
    frame) — within the target's time budget; after the first failure the
    target asks no more."""
    from okuro.media.review_aid import look
    from okuro.media.review_aid import measure as M

    if ask is None:
        return None
    if budget["stopped"]:
        return {"error": f"not asked — {budget['stopped']}"}
    if budget["left"] <= 0:
        budget["stopped"] = f"the look budget ({LOOK_BUDGET_S:g} s per target) is spent"
        return {"error": f"not asked — {budget['stopped']}"}
    image = f
    if fam == "video":
        try:
            image = M.still(f, float(metrics.get("duration_s") or 1.0) / 2,
                            tdir / f"look-{it['key']}.png")
        except Exception as exc:  # noqa: BLE001
            return {"error": f"no frame to look at: {str(exc)[:120]}"}
    t0 = time.monotonic()
    line = look.sanity_line(image, it["words"] or it["sent"], ask=ask)
    budget["left"] -= time.monotonic() - t0
    if line.get("error"):
        budget["stopped"] = f"the vision model failed once ({line['error'][:120]})"
    return line


def _caption(r: dict) -> str:
    head = "✓ accepted" if r["accepted"] else "✗ " + ",".join(
        c["name"] for c in r["checks"] if c["ok"] is not True)
    parts = [head]
    if isinstance(r.get("wall_s"), (int, float)):
        parts.append(f"{r['wall_s']:.0f} s")
    lk = r.get("look") or {}
    if lk.get("answer"):
        parts.append(f"looks: {lk['answer']}")
    return " · ".join(parts)


def _sheet(res: dict, *, golden: dict, port, inputs: dict, tdir: Path) -> list[str]:
    """reference (the golden set's test batch) | this run, one row per golden
    input — the PNG the owner and an agent read. Never fails the job."""
    from okuro.media.review_aid import sheets as S

    by_n = {g.get("n"): g for g in golden.get("inputs") or []}
    rows = []
    for r in res["runs"]:
        g = by_n.get(r["n"]) or {}
        ref = (g.get("reference") or {}).get("asset_id")
        ref_file = port.file(str(ref)) if ref else None
        judged = (g.get("reference") or {}).get("judged")
        rows.append({"label": f"input {r['n']} · {r['quality']} · seed {r['seed']}: "
                              + str(g.get("words") or "")[:80],
                     "input": inputs.get(r["n"]),
                     "files": [ref_file, Path(r["files"][0]) if r["files"] else None],
                     "metrics": [None, r.get("metrics")],
                     "captions": [f"test batch{' · judged ' + judged if judged else ''}",
                                  _caption(r)]})
    tag = (res.get("image") or {}).get("tag") or str(res.get("image_digest") or "")[:19] \
        or "this run"
    try:
        return [str(p) for p in S.files_sheet(
            res["family"], rows, ["reference — the golden set's test batch", f"this run — {tag}"],
            tdir / "sheet.png", work_dir=tdir / "frames",
            title=f"Acceptance — {res['recipe_id']} v{res['version']} "
                  f"({'accepted' if res['accepted'] else 'NOT accepted'})")]
    except Exception as exc:  # noqa: BLE001 — Pillow / numpy missing: the tables remain
        log.warning("acceptance: no sheet for %s v%s: %r", res["recipe_id"], res["version"], exc)
        return []


def _line(res: dict) -> str:
    name = f"{res.get('recipe_id')} v{res.get('version')}"
    if not res.get("judged"):
        return f"{name}: not judged ({res.get('cause')}) — {res.get('refused')}"
    if res.get("accepted"):
        return f"{name}: accepted ({len(res['runs'])} golden input(s))"
    return f"{name}: NOT accepted — " + "; ".join(res.get("failures") or [])[:300]


def _record_target(res: dict, *, port, job_id: str) -> None:
    """The tested_with row (recipe_test_runs: which image, which job, the
    checks) and one feedback_log row — what the onboarding loop reads. Only
    for a JUDGED target: a platform or integrity fault is never the model's."""
    names = sorted({c["name"] for r in res["runs"] for c in r["checks"]}
                   | {c["name"] for c in res["container"]})
    checks = {"accepted": bool(res["accepted"])}
    for name in names:
        oks = [c["ok"] for r in res["runs"] for c in r["checks"] if c["name"] == name] + [
            c["ok"] for c in res["container"] if c["name"] == name]
        checks[name] = bool(oks) and all(o is True for o in oks)
    quals = sorted({r["quality"] for r in res["runs"]})
    measured = {"acceptance": {"job": job_id, "image_digest": res.get("image_digest"),
                               "image": res.get("image"), "lease": res.get("lease"),
                               "peak_vram_gb": res.get("peak_vram_gb"),
                               "golden_built_at": res.get("golden_built_at"),
                               "inputs": len(res["runs"]), "asr": res.get("asr"),
                               "failures": res["failures"][:20]}}
    row = {"comment": f"acceptance job {job_id or 'local'}: "
                      f"{'accepted' if res['accepted'] else 'not accepted'} on "
                      f"{res.get('image_digest')}",
           "checks": checks, "measured": measured,
           **({"quality": quals[0]} if len(quals) == 1 else {})}
    try:
        res["test_run"] = (port.link(res["recipe_id"], res["version"], row) or {}).get("id")
    except Exception as exc:  # noqa: BLE001 — the verdict stands; say the row is missing
        res["test_run_error"] = str(exc)[:200]
    try:
        res["feedback"] = (port.feedback(
            res["recipe_id"], res["version"],
            kind="accepted" if res["accepted"] else "not_accepted", words=_line(res),
            detail={"job": job_id, "image_digest": res.get("image_digest"),
                    "failures": res["failures"][:20], "sheets": res.get("sheets") or []},
            ref=f"job:{job_id}" if job_id else None) or {}).get("id")
    except Exception as exc:  # noqa: BLE001
        res["feedback_error"] = str(exc)[:200]


def progress(job_id: str) -> Optional[dict]:
    from okuro.jobs.progress import read_file

    return read_file(job_id)


# ---- the golden set --------------------------------------------------------------

def _golden_input(n: int, item: dict, rec: dict, *, port, translate) -> dict:
    """One golden input from one test-batch result: its words, picture,
    seed and quality, and the words its model got — RECORDED by that run
    (the translator ran then), else translated now, once."""
    p = item.get("prompt") if isinstance(item.get("prompt"), dict) else {}
    words = str(item.get("words") or "")
    driver = rec.get("driver") or {}
    if p and p.get("before_driver") is not None:
        sent, by = p["before_driver"], "translator" if p.get("translated") else "rewrite"
    elif p and driver.get("handles_prompt"):
        sent, by = words, "driver"            # the driver makes the words, in the container
    elif p and isinstance(p.get("sent"), str):
        sent, by = p["sent"], "translator" if p.get("translated") else "rewrite"
    else:
        step = translate(rec, item.get("quality"), words)
        sent, by, p = step["sent"], "translator" if step.get("translated") else "rewrite", step
    out = {"n": n, "quality": item.get("quality") or "quick", "seed": int(item["seed"]),
           "words": words, "image": item.get("image") or None, "sent": sent, "by": by,
           "recorded": bool(item.get("prompt")),
           "reference": {"asset_id": item.get("asset_id"), "judged": item.get("judged"),
                         "rating": item.get("rating")}}
    if isinstance(p.get("translator"), dict):
        out["translator"] = {k: p["translator"].get(k) for k in ("provider", "model")}
    if out["image"]:
        f = port.file(str(out["image"]))
        if f is None or not Path(f).exists():
            from okuro.ai_models.recipes import RecipeError

            raise RecipeError(f"input {n}: its start picture {out['image']} is gone — a golden "
                              "set never holds an input okuro cannot replay")
        out["image_sha256"] = _sha256(Path(f))
    return out


def build_golden(recipe_id: str, version: int, *, port=None, db=None,
                 translate: Optional[Callable[[dict, Optional[str], str], dict]] = None,
                 now: Optional[str] = None) -> dict:
    """The golden set of one version, built from the store's OWN records:
    per quality, the inputs + seeds of its LAST PASSING test batch (a
    test-run row the test_batch job linked, passing by recipes.passing), with
    the words each run's model got as that run recorded them. Returns the set
    (:func:`store_golden` writes it). RecipeError when the version has no
    passing batch or a start picture is gone."""
    from datetime import datetime, timezone

    from okuro.ai_models import recipes as R

    rec = R.get(recipe_id, int(version), db=db)
    if rec is None:
        raise R.RecipeError(f"{recipe_id} has no version {version}")
    port = port or LocalPort()
    if translate is None:
        from okuro.inference.recipe_translator import prompt_step

        translate = prompt_step
    rows = R.test_runs(recipe_id, int(version), db=db)
    judged = {r["asset_id"]: r.get("verdict") for r in rows if r.get("asset_id")}
    batches = []
    for row in rows:
        if row.get("batch") and row.get("proof") == R.PROOF_BATCH and R.passing(row):
            items = R.verdicts(recipe_id, int(version), batch=row["batch"], db=db)
            # "last" = when the batch RAN (its results' made_at), then when it
            # was linked — never the row id, which is random
            ran = max((str(it.get("made_at") or "") for it in items), default="")
            batches.append((ran, str(row.get("created_at") or ""), row, items))
    picked: dict[str, tuple[str, str, list[dict]]] = {}
    for _, _, row, items in sorted(batches, key=lambda b: b[:2], reverse=True):
        # only the qualities a golden set can hold (recipes.QUALITIES); another
        # word is no input okuro can replay, never a set refused whole later
        for q in sorted({it.get("quality") or "quick" for it in items} & set(R.QUALITIES)):
            if q not in picked:
                picked[q] = (row["batch"], row["id"],
                             sorted((it for it in items if (it.get("quality") or "quick") == q),
                                    key=lambda it: str(it.get("made_at") or "")))
    if not picked:
        raise R.RecipeError(f"{recipe_id} v{version} has no passing test batch — a golden set "
                            "is built from one (run a test_batch of this version first)")
    inputs, seen = [], set()
    for q in [q for q in R.QUALITIES if q in picked]:
        for it in picked[q][2]:
            key = (it.get("words") or "", it.get("image") or "", it.get("seed"), q)
            if key in seen or not isinstance(it.get("seed"), int):
                continue
            seen.add(key)
            inputs.append(_golden_input(len(inputs) + 1,
                                        {**it, "judged": judged.get(it.get("asset_id"))},
                                        rec, port=port, translate=translate))
    return {"schema": R.GOLDEN_SCHEMA, "recipe_id": recipe_id, "recipe_version": int(version),
            "built_at": now or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            "built_from": {"batches": sorted({b for b, _, _ in picked.values()}),
                           "by_quality": {q: b for q, (b, _, _) in picked.items()},
                           "test_runs": sorted({t for _, t, _ in picked.values()})},
            "inputs": inputs}


def store_golden(recipe_id: str, version: int, *, replace: str = "", db=None,
                 **kw) -> dict:
    """Build and store the version's golden set (recipes.set_golden: refused
    over an existing one without the reason)."""
    from okuro.ai_models import recipes as R

    golden = build_golden(recipe_id, version, db=db, **kw)
    return R.set_golden(recipe_id, int(version), golden, replace=replace, actor=ACTOR, db=db)


# ---- regression: what a base change re-runs ----------------------------------------

def arch_of_cap(cap: Optional[str]) -> Optional[str]:
    """``8.9`` -> ``ada``; an unknown capability -> None."""
    return ARCH_BY_CAP.get(str(cap or ""))


def recipe_arch(rec: dict, *, db=None, caps: Optional[dict] = None) -> Optional[str]:
    """The GPU arch a Recipe version runs on, or None (unpinned: it runs on
    whichever studio runtime fits). In order: its runtime pointer's ``arch``
    (P3d), its pinned revision's ``arch`` (P1c), the arch its runtimes' GPUs
    share (None when they differ: it runs on whichever has room)."""
    pin = rec.get("runtime_pin") or {}
    if isinstance(pin, dict) and pin.get("arch"):
        return str(pin["arch"])
    from okuro.inference import comfy_revisions as CR

    name = CR.pinned(pin)
    if not name:
        return None
    row = CR.get(name, db=db)
    if row is None:
        return None
    if row.get("arch"):
        return str(row["arch"])
    # a runtime per GPU: one arch only when every runtime's GPU shares it
    gpus = {int(rt["gpu"]) for rt in CR.runtimes_of(row) if rt.get("gpu") is not None}
    if not gpus:
        return None
    if caps is None:
        from okuro.inference.placement import gpu_compute_caps

        caps = gpu_compute_caps()
    archs = {arch_of_cap(caps.get(g)) for g in gpus}
    return archs.pop() if len(archs) == 1 else None


def _family_of(runner: str) -> Optional[str]:
    base = str(runner or "").split(":", 1)[0]
    if base == "comfy-builder":            # a removed runner that ran on ComfyUI
        return "comfyui"
    return next((f for f, runners in BASE_RUNNERS.items() if base in runners), None)


def regression_set(arch: str, *, family: str = "comfyui", db=None,
                   arch_of: Optional[Callable[[dict], Optional[str]]] = None) -> dict:
    """What a base change on ``arch`` does with EVERY live Recipe version —
    none is silently absent (review c8117a2e F9):

    * ``targets`` — re-run: its runner runs on that base family, it is pinned
      to ``arch`` or unpinned (it may run on any arch's studio runtime), and
      it has a golden set;
    * ``skipped`` — it should be re-run but cannot: no golden set, or a
      removed runner (re-onboard it) — each with what to do;
    * ``others`` — the change does not reach it: another arch, another base
      family, or okuro's own code runners — each with why."""
    from okuro.ai_models import recipes as R

    if family not in BASE_RUNNERS:
        raise ValueError(f"unknown base family {family!r} (known: {', '.join(BASE_RUNNERS)})")
    arch_of = arch_of or (lambda rec: recipe_arch(rec, db=db))
    targets, skipped, others = [], [], []
    for rec in R.list_recipes(status=R.LIVE, db=db):
        runner = str(rec.get("runner") or "")
        row = {"recipe_id": rec["id"], "version": int(rec["version"]),
               "module": rec.get("module"), "model_ref": rec.get("model_ref"), "runner": runner}
        fam = _family_of(runner)
        if fam != family:
            others.append({**row, "why": f"runner {runner} runs on the {fam} base, not {family}"
                                         if fam else f"runner {runner} is okuro's own code — "
                                                     "it runs on no base image"})
            continue
        if R.is_removed_runner(runner):
            skipped.append({**row, "arch": None, "pinned": False,
                            "why": f"runner {runner} was removed — it cannot run on the {family} "
                                   "base; re-onboard the model"})
            continue
        a = arch_of(rec)
        row.update({"arch": a, "pinned": a is not None})
        if a is not None and a != arch:
            others.append({**row, "why": f"pinned to arch {a}, not {arch}"})
        elif not (rec.get("golden") or {}).get("inputs"):
            skipped.append({**row, "why": "no golden set — build it first: okuro recipes "
                                          f"golden {rec['id']} --version {rec['version']} --write"})
        else:
            targets.append(row)
    return {"arch": arch, "family": family, "targets": targets, "skipped": skipped,
            "others": others}


__all__ = ["ACTOR", "ARCH_BY_CAP", "AcceptancePort", "BASE_RUNNERS", "LOOK_BUDGET_S", "MAX_TARGETS",
           "arch_of_cap", "build_golden", "progress", "recipe_arch", "regression_set", "run",
           "store_golden", "validate"]
