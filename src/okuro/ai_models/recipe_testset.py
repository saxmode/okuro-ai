# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: A Module's fixed test set -> the items of a `test_batch` job
#          (okuro-produce; an onboarding run's test_batch steps). Finds the test
#          set (docs/research/*/test-set.json, format okuro-recipe-testset/1)
#          or reads one an agent generated in the same format, turns every
#          start picture into a Made asset FIRST (pilot lesson 74f01312: a
#          Film start picture must be a Made asset — a path fails the run),
#          and writes {"items", "batch"} for the job's args_file. One
#          deterministic step instead of an agent hand-writing run lists.
#          A test set whose words name a child or a minor is refused
#          (ai_models.testset_subjects, owner rule 2026-10-16), and so is one whose
#          words are not normal content (ai_models.testset_content, 2026-11-01).
# index: FORMAT | testsets_dir | find_test_set | load_test_set (+ the test
#        subjects check) | made_asset |
#        build_items (only the inputs of each version's declared modes; a
#        declared mode with no input is refused) | inputs_of_declared_modes |
#        write_args
# AGENT_HEADER_END -->
"""Recipe test set -> test_batch items.

Test set (``okuro-recipe-testset/1``)::

    {"format": "okuro-recipe-testset/1", "module": "film", "mode": "i2v",
     "seeds": [424242, 20261004],
     "pictures": [{"kind": "portrait", "path": "~/x.jpg" | "asset_id": "...",
                   "prompt": "...", "files": {...}?}],   # start-picture modes
     "prompts": [{"kind": "...", "prompt": "...", "files": {...}?}],  # words first
     "inputs": [{"kind": "...", "prompt": "...", "files": {...}}]}    # files only

An entry may carry ``"format": {"seconds": 9}`` — values for the Module's format
knobs (Film's length …): the run asks for them, checked against EACH tested
version (a length a version cannot make refuses the whole set, naming it —
never clamped); an entry without it runs the Recipe's own default.

``files`` = the run's other inputs by the Module's port name — a mask beside
the picture, a sound, a clip: ``{"mask": "~/m.png" | {"path"|"asset_id"}}``.
A port name of the Recipe's Module written straight on the entry
(``"mask": {"path": ...}``) is the same (what an agent writes first: MEASURED
task-20261025-002930, every picture carried its mask that way).
Every port a Module declares reaches okuro's test this way (the Make runner
reads every declared port, ``module_runner.port_inputs``); ``prompt`` is the
input's description, words for a model that reads words.

Items run seed-major, then picture/prompt, then version — so a slice of six
compares the versions on the same input side by side (the pilot's plan).
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
from pathlib import Path
from typing import Callable, Iterable, Optional

FORMAT = "okuro-recipe-testset/1"


def testsets_dir() -> Path:
    """``$OKURO_TEST_SETS_DIR`` or the repo's ``docs/research``."""
    env = os.environ.get("OKURO_TEST_SETS_DIR")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[3] / "docs" / "research"


def find_test_set(module: str, mode: Optional[str] = None, *,
                  root: Optional[Path] = None) -> Optional[Path]:
    """The newest fixed test set of ``module`` (and ``mode`` when given)."""
    base = root or testsets_dir()
    found: list[tuple[str, str, Path]] = []
    for p in sorted(base.glob("*/test-set.json")) if base.is_dir() else []:
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if d.get("format") != FORMAT or d.get("module") != module:
            continue
        if mode and d.get("mode") not in (None, mode):
            continue
        found.append((str(d.get("created") or ""), str(p), p))
    return max(found)[2] if found else None


def load_test_set(path: Path) -> dict:
    """Read and check a test set; ValueError names what is wrong."""
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"test set {path} is not readable JSON: {exc}") from None
    if d.get("format") != FORMAT:
        raise ValueError(f"test set {path} is not {FORMAT}")
    seeds = d.get("seeds")
    if not isinstance(seeds, list) or not seeds or not all(
            isinstance(s, int) and not isinstance(s, bool) for s in seeds):
        raise ValueError(f"test set {path} needs seeds: a list of integers")
    inputs = (d.get("pictures") or []) + (d.get("prompts") or []) + (d.get("inputs") or [])
    if not inputs:
        raise ValueError(f"test set {path} has no pictures and no prompts")
    for i, it in enumerate(inputs):
        if not str((it or {}).get("prompt") or "").strip():
            raise ValueError(f"test set {path}: input {i + 1} has no prompt")
        if (it or {}).get("format") is not None and not isinstance(it["format"], dict):
            raise ValueError(f"test set {path}: input {i + 1} format is "
                             f"{{<format knob>: value}}, e.g. {{\"seconds\": 9}}")
    # owner rule 2026-10-16: no child and no minor as a test subject — refused
    # here, before any picture is uploaded or any item is written
    from okuro.ai_models.testset_subjects import check_texts

    check_texts((f"{Path(path).name} input {i + 1}", str(it["prompt"]))
                for i, it in enumerate(inputs))
    # owner rule 2026-11-01: okuro's own test inputs are normal content — a
    # refused set is rewritten by the agent, never run (ai_models.testset_content)
    from okuro.ai_models import testset_content

    testset_content.check_texts((f"{Path(path).name} input {i + 1}", str(it["prompt"]))
                             for i, it in enumerate(inputs))
    return d


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def made_asset(picture: dict, *, cache: dict, save: Optional[Callable[..., dict]] = None) -> str:
    """The Made asset id of a start picture — uploaded once (``cache`` maps
    the file's sha256 to the asset id it became). A picture that already
    names an ``asset_id`` is used as is. A missing file is an error here,
    before any GPU time is spent on a run that would fail on it."""
    if picture.get("asset_id"):
        return str(picture["asset_id"])
    raw = str(picture.get("path") or "")
    if not raw:
        raise ValueError(f"picture {picture.get('kind') or '?'} has neither path nor asset_id")
    path = Path(os.path.expandvars(os.path.expanduser(raw)))
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ValueError(f"start picture {raw} cannot be read: {exc}") from None
    key = _sha(data)
    if key in cache:
        return cache[key]
    if save is None:
        from okuro.media.make import save_input as save
    mime = mimetypes.guess_type(path.name)[0] or "image/png"
    row = save(data, filename=path.name, mime=mime)
    cache[key] = row["id"]
    return row["id"]


def build_items(test_set: dict, recipe_id: str, versions: Iterable[int], *,
                quality: str = "quick", limit: Optional[int] = None,
                cache: Optional[dict] = None,
                save: Optional[Callable[..., dict]] = None) -> list[dict]:
    """The test_batch items: every seed x input x version — each version
    only on the inputs of a mode it DECLARES (Film: a picture = i2v, words
    only = t2v), and refused (ValueError) when a declared mode has no input:
    a batch that skips a declared mode can never prove it (recipes.coverage)."""
    vs = [int(v) for v in versions]
    if not vs:
        raise ValueError("name at least one Recipe version to test")
    cache = {} if cache is None else cache
    ports = module_ports(recipe_id, vs)
    inputs = []
    for pic in test_set.get("pictures") or []:
        inp = {"words": pic["prompt"], "image": made_asset(pic, cache=cache, save=save)}
        if pic.get("end"):  # a last picture (first-last Modules): {"path"|"asset_id"}
            inp["end_image"] = made_asset(pic["end"], cache=cache, save=save)
        inp.update(_files(pic, ports, cache=cache, save=save))
        if pic.get("format"):
            inp["format"] = dict(pic["format"])
        inputs.append(inp)
    for pr in (test_set.get("prompts") or []) + (test_set.get("inputs") or []):
        inputs.append({"words": pr["prompt"], **_files(pr, ports, cache=cache, save=save),
                       **({"format": dict(pr["format"])} if pr.get("format") else {})})
    runs_on = {v: inputs_of_declared_modes(recipe_id, v, inputs) for v in vs}
    _check_formats(recipe_id, vs, inputs, runs_on)
    items = [{"recipe_id": recipe_id, "version": v, "seed": int(seed), "quality": quality, **inp}
             for seed in test_set["seeds"] for i, inp in enumerate(inputs) for v in vs
             if i in runs_on[v]]
    return items[:limit] if limit else items


#: An entry's own keys — never a port, whatever the Module calls its ports.
ENTRY_KEYS = frozenset({"kind", "path", "asset_id", "prompt", "note", "end", "files", "image",
                        "format"})


def _check_formats(recipe_id: str, versions: list[int], inputs: list[dict],
                   runs_on: dict[int, set[int]]) -> None:
    """Every input's ``format`` against every version that will run it — the
    length rule (make.checked_format): refused here, before the batch is
    written, naming the version. A version the store does not hold is skipped
    (nothing to check against)."""
    from okuro.ai_models import recipes as R
    from okuro.media import make

    for v in versions:
        rec = R.get(recipe_id, int(v))
        if rec is None:
            continue
        for i, inp in enumerate(inputs):
            if inp.get("format") and i in runs_on[v]:
                try:
                    make.checked_format(rec["module"], inp["format"], rec)
                except ValueError as exc:
                    raise ValueError(f"{recipe_id} v{v}, input {i + 1}: {exc}") from None


def module_ports(recipe_id: str, versions: Iterable[int]) -> dict:
    """The file ports of the Recipe's Module (``recipes.file_ports``, the
    Module's own data); ``{}`` when no version is stored."""
    from okuro.ai_models import recipes as R

    for v in versions:
        rec = R.get(recipe_id, int(v))
        if rec:
            try:
                return R.file_ports(R.get_module(str(rec.get("module") or "")) or {})
            except R.RecipeError:
                return {}
    return {}


def _files(entry: dict, ports: Optional[dict] = None, *, cache: dict,
           save: Optional[Callable[..., dict]]) -> dict:
    """``{port: Made asset id}`` for an input's ``files`` and for every port
    name of the Module written straight on the entry — each a path or
    ``{"path"|"asset_id"}``; a port name is the Module's own (data, never a
    list okuro keeps)."""
    out = {}
    given = dict(entry.get("files") or {})
    for key, spec in entry.items():
        if key in (ports or {}) and key not in ENTRY_KEYS and key not in given and spec:
            given[key] = spec
    for port, spec in given.items():
        pic = {"path": spec} if isinstance(spec, str) else dict(spec or {})
        pic.setdefault("kind", str(port))
        out[str(port)] = made_asset(pic, cache=cache, save=save)
    return out


def inputs_of_declared_modes(recipe_id: str, version: int, inputs: list[dict], *,
                             every_mode: bool = True) -> set[int]:
    """Indexes of ``inputs`` whose mode ``version`` declares; with
    ``every_mode`` a ValueError names a declared mode no input exercises.
    Every input when the version is not in the store (nothing to check)."""
    from okuro.ai_models import recipes as R

    rec = R.get(recipe_id, int(version))
    if rec is None:
        return set(range(len(inputs)))
    declared = R.declared_modes(rec)
    # the run's own rule (make / module_runner pass the Recipe): two declared
    # modes that take the same media (i2v and r2v) are told apart by which
    # ports each mode's graph reads — without the Recipe the Module's order wins
    modes = [R.mode_for(rec["module"], inp, rec=rec) for inp in inputs]
    keep = {i for i, m in enumerate(modes) if not declared or m in declared}
    missing = [m for m in declared if m not in {modes[i] for i in keep}]
    if missing and every_mode:
        given = {k for inp in inputs for k in inp}
        absent = [p for p in R.file_ports(R.get_module(str(rec.get("module") or "")) or {})
                  if p not in given] if rec.get("module") else []
        how = (f"; its Module takes {', '.join(absent)} too: give each input that file by "
               f"its port name — \"{absent[0]}\": \"<path>\" (or files: {{port: path}})"
               if absent else "")
        raise ValueError(f"{recipe_id} v{version} declares {', '.join(declared)}, but the "
                         f"test set has no input for {', '.join(missing)} (pictures for a "
                         f"mode that starts from one, prompts for one that does not{how}) — "
                         f"add one, or write a version that does not declare it")
    return keep


def write_args(out: Path, items: list[dict], *, batch: Optional[str] = None) -> dict:
    """Write ``{"items", "batch"?}`` atomically (the job reads it at start)."""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc: dict = {"items": items}
    if batch:
        doc["batch"] = batch
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, out)
    return doc


def _cache_path(out: Path) -> Path:
    return Path(out).with_name("made-assets.json")


def load_cache(out: Path) -> dict:
    try:
        return json.loads(_cache_path(out).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_cache(out: Path, cache: dict) -> None:
    p = _cache_path(out)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cache, indent=1, sort_keys=True), encoding="utf-8")


__all__ = ["ENTRY_KEYS", "FORMAT", "build_items", "module_ports", "find_test_set", "load_cache", "load_test_set",
           "made_asset", "save_cache", "testsets_dir", "write_args"]
