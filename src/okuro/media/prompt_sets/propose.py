# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: ASK FIRST, then FREEZE — the run of a Prompt Set (Prompt Sets P3,
#          plan 98062cf7 §3; owner decisions 11a7699f every run asks first,
#          119d44b4 Q3 the time, a6f9ceed one image seed). propose: the Prompt
#          (its words, or a stored one) + its lists -> the exact rows, the
#          Recipe version a yes pins, the time per Q3 with its basis in words,
#          how many translations it needs, and a TOKEN = run id + the row range
#          + sha256 of the frozen Prompt, lists, Module, quality, pin and range.
#          confirm(token): 409 when the Prompt, a list or the live Recipe
#          changed since the proposal; else FREEZE (one image seed, every row
#          stored) and start the make_set job on the range. "Try 3 first" =
#          limit 3; "Run the rest" = a proposal on the SAME run for the rows
#          after its count (same seed, same pin). An AI list nobody said "Looks
#          right" to is refused (422) — P2's rule, read here until P2's shared
#          helper lands. A set whose list was deleted (in neither the request's
#          lists, a stored Prompt's own drafts, nor the library) is refused
#          (422) with library.ListDeleted's sentence, naming the set — stored
#          Prompts never block a delete (owner 2026-10-19 14:06 CEST "B").
#          A run may START FROM A FILE (options.input, owner 2026-11-17 "Lists
#          need to work in edit mode"): the same picture or sound on every row,
#          refused at the ask — with a single Make's sentence (media/picture_in)
#          — when the Module or any model cannot take it; okuro's pick then
#          passes over a model that cannot (make.pick_engine fits=).
#          Nothing here names a Module, a model or a list.
# index:
#   class Refused (422) · Stale (409) · Unknown (404) · NotStarted (503)
#   class MakeSide           what a proposal asks Make: the engine + live Recipe a
#                            yes pins; a frozen pin still runnable; the time from
#                            the model's measured speed
#   def frozen / digest / token_of / parse_token
#   def unchecked_ai_lists   the "Looks right" rule (checked_at NULL -> refused)
#   VERSION_RUNS / UNKNOWN_TIME / def measured_seconds / def estimate (Q3)
#   def translations         distinct words to translate, how many the memo has
#   model chips (rows x models): MakeSide.pin_engine / load_times · def model_rows
#       (prompt-major) · estimate_models (each model on its own version + one
#       load each) · translations_models · _plan
#   run options: normal_options (input_checked · settings_checked · the camera) ·
#       routes_checked (EVERY pinned model takes the start file and carries the camera) ·
#       start_view ("Start picture: …") · options_line
#   def propose · propose_rest · confirm · run_view
#   def stage_of (what a running run does now: "Prompts written k of N" beside
#       what is being made — pictures start while prompts are written) · writing_row (the row being written now)
# AGENT_HEADER_END -->
"""The ask-first proposal of a Prompt Set run, and the owner's yes."""

from __future__ import annotations

import hashlib
import json
import statistics
from typing import Callable, Iterable, Optional

from okuro.media.prompt_sets import options as OPT
from okuro.media.prompt_sets import run as RUNS
from okuro.media.prompt_sets.model import Prompt, PromptList
from okuro.media.prompts_ahead import refused_ahead

#: Q3 (119d44b4): the time comes from the Recipe VERSION once it has this
#: many measured runs, else from the model
VERSION_RUNS = 3
#: the newest measured runs read (make.estimate reads 20 as well)
MEASURED_MAX = 20
#: what the proposal says when nothing was ever measured — never a guess
UNKNOWN_TIME = "time unknown — Try 3 first measures it"
#: no live Recipe to pin
NO_PIN = ("a Prompt Set run pins a Recipe version, and this Module has no live Recipe "
          "on the model it would use")
#: model chips: a chosen model without a live Recipe in the Module
NO_PIN_MODEL = ("a Prompt Set run pins a Recipe version, and {model} has no live Recipe "
                "in this Module")


class Refused(ValueError):
    """A proposal or a yes okuro will not take; ``detail`` is what the page shows."""

    status = 422

    def __init__(self, message: str, *, detail=None):
        super().__init__(message)
        self.detail = detail if detail is not None else message


class Stale(Refused):
    """The proposal no longer matches what a yes would run."""

    status = 409


class Unknown(Refused):
    status = 404


class NotStarted(Refused):
    """Frozen, but the job could not be started."""

    status = 503


def _db(db=None):
    if db is not None:
        return db
    from okuro.extensions.isolation import scoped_db

    return scoped_db()


# --- what a proposal asks Make ------------------------------------------------------

class MakeSide:
    """The engine Quick / Best means for a Module now, its live Recipe (the
    version a yes pins) and the time from the model's measured speed — read
    from Make exactly as a Make run would. Tests pass a fake."""

    def __init__(self, amap: Optional[dict] = None):
        #: the ability map a caller already read (model shelf M3: the shelf's
        #: facts and their speed read ONE map); None = read it on first use
        self._amap: Optional[dict] = amap

    def _map(self) -> dict:
        if self._amap is None:
            from okuro.ai_models.abilities import ability_map

            self._amap = ability_map()
        return self._amap

    def pin(self, module: str, quality: str, files: Optional[dict] = None) -> dict:
        """``{"engine", "recipe"}`` — the live Recipe a yes pins. Refused when
        the Module cannot run now or has no live Recipe on that engine. ``files``
        (the run's start file, ``{port: store id}``): okuro's pick is a model that
        takes it, as a single Make's ladder picks (make.pick_engine ``fits``) —
        none can: the pick stays and the proposal refuses it by name."""
        from okuro.ai_models import recipes as R
        from okuro.media import make

        runnable = make.RUNNABLE + tuple(make.NEEDS) + tuple(make.data_modules())
        try:
            if files:
                from okuro.media import picture_in

                mod = R.get_module(module)
                media = picture_in.brought(files, mod)
                engine = make.pick_engine(
                    module, quality, self._map(), runnable=runnable,
                    fits=lambda e: media <= make.engine_takes(module, e, mod))[0]
            else:
                engine = make.choose_engine(module, quality, self._map(), runnable=runnable)
        except make.NotReady as exc:
            raise Refused(f"this Module cannot run now ({exc})") from exc
        except KeyError as exc:
            raise Refused("this Module is not on Make") from exc
        rec = R.recipe_for(module, None, engine) if engine else None
        if rec is None:
            raise Refused(NO_PIN)
        return {"engine": engine, "recipe": rec}

    def pin_engine(self, module: str, quality: str, engine: str) -> dict:
        """Model chips: ``{"engine", "name", "recipe"}`` — the live Recipe of
        ONE model the owner chose, the version a yes pins. The model passes
        the gate every model chosen by hand passes (make.pin_gate: a tested
        engine of this Module here); Refused otherwise, or when it has no
        live Recipe in the Module."""
        from okuro.ai_models import recipes as R
        from okuro.media import make

        try:
            row = make._ability_row(module, self._map())
        except KeyError as exc:
            raise Refused("this Module is not on Make") from exc
        try:
            make.pin_gate(module, engine, row)
        except ValueError as exc:
            raise Refused(str(exc)) from exc
        rec = R.recipe_for(module, None, engine)
        if rec is None:
            raise Refused(NO_PIN_MODEL.format(model=make.model_name(row, engine)))
        return {"engine": engine, "name": make.model_name(row, engine), "recipe": rec}

    def recipe_row(self, recipe: dict) -> Optional[dict]:
        """The stored Recipe version a pin names — the exact row a run's rows run (what a
        row's Make job reads: ``make.submit_set_row``). Read for what the Recipe can carry
        (a camera), never for what it costs."""
        from okuro.ai_models import recipes as R

        return R.get(str(recipe["id"]), int(recipe["version"]))

    def files_refusal(self, module: str, files: dict, engine: str, rec: Optional[dict],
                      mod: Optional[dict]) -> Optional[str]:
        """Why this model (its pinned Recipe ``rec``) cannot take the run's start file — a
        single Make's sentence, naming the Module's Ready models that can
        (make.model_files_refusal) — or None when it takes it."""
        from okuro.media import make

        return make.model_files_refusal(module, files, engine, rec, mod, self._map())

    def load_times(self, module: str, engines: list[str]) -> list[Optional[dict]]:
        """One measured model load per model, in the order the run makes them
        (make.load_times: the first costs none when it is loaded now)."""
        from okuro.media import make

        return make.load_times(module, list(engines))

    def pinned(self, recipe: dict, module: str) -> dict:
        """The Recipe version a frozen run pinned, still runnable (its row:
        ``model_ref`` is the engine) — Stale when it can no longer run."""
        from okuro.ai_models import recipes as R

        try:
            return R.resolve_pin({"id": recipe["id"], "version": int(recipe["version"])},
                                 module=module)
        except R.RecipeError as exc:
            raise Stale(f"the Recipe version this run pinned can no longer run ({exc})") from exc

    def model_time(self, module: str, quality: str, engine: str,
                   words: list[str], settings: Optional[dict] = None) -> Optional[dict]:
        """Seconds for these prompts from the MODEL's measured speed
        (make.estimate: this computer's past runs of it, or its own test),
        ``{"seconds", "per_prompt", "basis": "past" | "test", "runs"}`` — None
        when any prompt has no measured time."""
        from okuro.ai_models import recipes as R
        from okuro.media import make

        if not words:
            return None
        past_of: dict = {}

        def past(a, e, s):          # make.estimate's own reader, read once per model
            if (a, e) not in past_of:
                past_of[(a, e)] = make._past_walls(a, e, s)
            return past_of[(a, e)]

        # the run's own settings (Draw's shape, a clip's length ...) set the time as they do a
        # single Make's: the same graph_settings read, with the Module's defaults under them
        settings = make.graph_settings(R.get_module(module), settings or {})
        total, basis, runs = 0.0, None, None
        for w in words:
            est = make.estimate(module, quality, amap=self._map(), settings=settings, words=w,
                                past=past, engine=engine)
            if not est or not est.get("seconds"):
                return None
            total += float(est["seconds"])
            basis, runs = est.get("basis"), est.get("n")
        return {"seconds": round(total, 1), "per_prompt": round(total / len(words), 1),
                "basis": basis, "runs": runs}


# --- the token ------------------------------------------------------------------------

def frozen(prompt: Prompt) -> dict:
    """The Prompt as a run keeps it: everything but ``layout`` (view state).
    Its ``engines`` only when it names models (a Prompt of today's one pin
    freezes exactly as before)."""
    d = prompt.model_dump(mode="json")
    d["segments"] = [seg.model_dump(mode="json", exclude_none=True) for seg in prompt.segments]
    d.pop("layout", None)
    if not d.get("engines"):
        d.pop("engines", None)
    if not d.get("research"):
        d.pop("research", None)          # a Prompt that does not research freezes as before
    return d


def _items(lists: dict) -> dict:
    return {k: list(v.get("items") or []) for k, v in sorted(lists.items())}


def _sha(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def _rows_part(prompt: dict) -> dict:
    """What the rows depend on: the frozen Prompt without its name."""
    return {k: v for k, v in prompt.items() if k not in ("name", "layout")}


def digest(prompt: dict, lists: dict, module: str, quality: str, recipe: dict, first: int,
           upto: int, engines: Optional[list[dict]] = None,
           options: Optional[dict] = None) -> str:
    """sha256 of everything a yes would run: the frozen Prompt (not its name
    or layout), the list items, Module, quality, the pinned Recipe version and
    the row range — with several models (``engines``, model chips), EVERY
    model's pinned Recipe version, in order — and the run's request options (the camera)
    when it has any: a run without them hashes exactly as it always did."""
    pinned: dict = {"recipe": {"id": recipe["id"], "version": int(recipe["version"])}}
    if engines:
        pinned = {"recipes": [{"engine": e["engine"], "id": e["recipe_id"],
                               "version": int(e["version"])} for e in engines]}
    opts = OPT.frozen(options)
    return _sha({"prompt": _rows_part(prompt), "lists": _items(lists), "module": module,
                 "quality": quality, **pinned, "first": int(first), "upto": int(upto),
                 **({"options": opts} if opts else {})})


def token_of(run_id: str, first: int, upto: int, sha: str) -> str:
    return f"{run_id}.{int(first)}.{int(upto)}.{sha}"


def parse_token(token: str) -> tuple[str, int, int, str]:
    parts = str(token or "").split(".")
    if len(parts) != 4 or not all(parts) or not parts[1].isdigit() or not parts[2].isdigit():
        raise Unknown("this proposal is not known — ask again")
    return parts[0], int(parts[1]), int(parts[2]), parts[3]


# --- lists ---------------------------------------------------------------------------

def _library(list_ids: Iterable[str], db) -> dict:
    ids = sorted(set(list_ids))
    if not ids:
        return {}
    from okuro.media.prompt_sets.store import list_rows

    keep = ("id", "name", "items", "origin", "checked_at")
    return {r["id"]: {**{k: r.get(k) for k in keep}, "items": json.loads(r["items"] or "[]")}
            for r in list_rows(ids, db=db)}


def unchecked_ai_lists(list_ids: Iterable[str], *, db=None) -> list[dict]:
    """The lists among ``list_ids`` an AI made that nobody said "Looks
    right" to (origin ai, checked_at NULL) — a run refuses them. P2 owns the
    shared rule (its helper replaces this read when it lands)."""
    ids = sorted(set(list_ids))
    if not ids:
        return []
    from okuro.media.prompt_sets.store import list_rows

    return [{"id": r["id"], "name": r["name"]} for r in list_rows(ids, db=_db(db))
            if r.get("origin") == "ai" and r.get("checked_at") is None]


def _refuse_unchecked(list_ids: Iterable[str], db) -> None:
    bad = unchecked_ai_lists(list_ids, db=db)
    if bad:
        names = ", ".join(f"“{b['name'] or b['id']}”" for b in bad)
        msg = (f"an AI made {names} and nobody has said “Looks right” to it yet — "
               "check it before a run uses it")
        raise Refused(msg, detail={"message": msg, "lists": bad})


def _lists_for(prompt: Prompt, given: Iterable[PromptList], db) -> dict:
    """{list id: {"name", "items", "from": "request" | "library"}} for every
    list the Prompt uses that exists — the body's first (as expand reads
    them), then the list library. A list in neither writes no row."""
    used = sorted({s.list for s in prompt.sets})
    body = {L.id: L for L in given}
    lib = _library([i for i in used if i not in body], db)
    out: dict = {}
    for i in used:
        if i in body:
            out[i] = {"name": body[i].name, "items": list(body[i].items), "from": "request"}
        elif i in lib:
            out[i] = {"name": lib[i]["name"], "items": lib[i]["items"], "from": "library"}
    return out


def _lists_now(snapshot: dict, db) -> dict:
    """The run's lists as they are NOW: the ones the request carried stay as
    sent; the library ones are read again."""
    lib = _library([k for k, v in snapshot.items() if v.get("from") == "library"], db)
    out: dict = {}
    for k, v in snapshot.items():
        if v.get("from") != "library":
            out[k] = v
        elif k in lib:
            out[k] = {"name": lib[k]["name"], "items": lib[k]["items"], "from": "library"}
    return out


# --- the Module ------------------------------------------------------------------------

def _module(module_id: str, quality: Optional[str], db,
            files: Optional[dict] = None) -> tuple[dict, str]:
    """The Module row and the quality a run uses (the asked one, else the
    Module's default). Refused for an unknown Module, a quality it does not
    declare, or a Module that needs more than words — unless the run's start file
    (``files``, options.input) brings what it needs (See's picture)."""
    from okuro.ai_models import recipes as R

    mod = R.get_module(module_id, db=db)   # the catalog resolves its own store
    if mod is None:
        raise Refused(f"there is no Module “{module_id}”")
    spec = (mod.get("user_params") or {}).get("quality") or {}
    choices = spec.get("values") or []
    q = quality or spec.get("default") or (choices[0] if choices else "quick")
    if choices and q not in choices:
        raise Refused(f"the Module “{module_id}” has no quality “{q}” (it has {choices})")
    needs = sorted({(p or {}).get("media") or name for name, p in (mod.get("ports") or {}).items()
                    if (p or {}).get("required") and ((p or {}).get("media") or name) != "text"})
    if needs and files:
        try:
            brought = R.request_media(files, mod)[0]
        except R.RecipeError:
            brought = set()
        needs = [n for n in needs if n not in brought]
    if needs:
        raise Refused(f"the Module “{module_id}” needs {' and '.join(needs)} as well as words — "
                      "this run brings words only: choose the file every row starts from")
    return mod, q


# --- the time (owner Q3) -----------------------------------------------------------------

def measured_seconds(recipe: dict, quality: str, *, db=None) -> list[float]:
    """The measured work time of this Recipe VERSION's newest results at this
    quality (Make, test and set runs alike) — the run's ``run_s``, else its
    wall time; a result the runtime served from its cache did no work and
    never counts. Read in the running scope's stores (run_results.readable:
    inside an isolation its own results, then okuro's; outside okuro's only)
    — whatever store handle ``db`` is."""
    from okuro.ai_models import run_results

    rows = run_results.query(
        "SELECT id, meta, created_at FROM assets WHERE json_extract(meta, '$.run.recipe_id') = ?"
        " AND json_extract(meta, '$.run.recipe_version') = ?"
        " AND json_extract(meta, '$.run.quality') = ?"
        " AND json_extract(meta, '$.extra_of') IS NULL ORDER BY created_at DESC LIMIT ?",
        (recipe["id"], int(recipe["version"]), quality, MEASURED_MAX),
        among=run_results.readable(_db(db)))
    rows = sorted(rows, key=lambda r: str(dict(r)["created_at"] or ""),
                  reverse=True)[:MEASURED_MAX]
    out: list[float] = []
    for r in rows:
        try:
            t = (json.loads(dict(r)["meta"]).get("run") or {}).get("timings") or {}
        except (TypeError, ValueError):
            continue
        if t.get("served"):
            continue
        s = t.get("run_s") or t.get("wall_s")
        if s:
            out.append(float(s))
    return out


def estimate(count: int, *, recipe: Optional[dict], quality: str,
             model_time: Callable[[], Optional[dict]], db=None,
             unknown: str = UNKNOWN_TIME) -> dict:
    """The time a yes costs (owner Q3, 119d44b4): per Recipe VERSION once it
    has :data:`VERSION_RUNS` measured runs, else per model (Make's own
    estimate), with the basis in words; unknown when nothing was measured —
    never invented. ``{"seconds", "per_prompt", "source": version | model |
    None, "runs", "basis"}``. THE ask-first reader: the model shelf's speed
    (M3) reads it too — ``recipe`` None (a model with no live Recipe in the
    Module) skips the version step; ``unknown`` = the words for "never
    measured" where the caller has no "Try 3 first"."""
    from okuro.media.make import counted

    secs = measured_seconds(recipe, quality, db=db) if recipe else []
    if len(secs) >= VERSION_RUNS:
        per = statistics.median(secs)
        return {"seconds": round(per * count, 1), "per_prompt": round(per, 1),
                "source": "version", "runs": len(secs),
                "basis": f"from your last {counted(len(secs), f'{quality} run')} of this version"}
    m = model_time()
    if m and m.get("seconds"):
        if m.get("basis") == "past" and m.get("runs"):
            basis = f"from your last {counted(int(m['runs']), 'run')} of this model"
        elif m.get("basis") == "test":
            basis = "from this model's own test"
        else:
            basis = "from this model's measured speed"
        return {"seconds": m["seconds"], "per_prompt": m.get("per_prompt"), "source": "model",
                "runs": m.get("runs"), "basis": basis}
    return {"seconds": None, "per_prompt": None, "source": None, "runs": len(secs),
            "basis": unknown}


def translations(words: list[str], recipe: dict, quality: str,
                 camera: Optional[dict] = None, settings: Optional[dict] = None) -> dict:
    """How many prompts the pinned version's translator turns into the
    model's words before they run, and how many it already did (the memo
    answers those). ``remembered`` / ``fresh`` None: no route resolves now,
    so nobody can say. ``camera`` (the run's): the memo is read under the keys the camera's
    prompt step writes (its message carries the camera section), so a prompt translated
    for another camera — or none — is not counted as done. The words are counted and looked
    up as each row's Make job carries them (make.canonical_words, owner decision 2026-11-25
    A): a row whose words keep a trailing space is the prompt its job translates."""
    from okuro.inference.recipe_translator import remembered, remembered_with_camera
    from okuro.media.make import canonical_words

    try:
        view = RUNS.translator_view(recipe["id"], recipe["version"], quality,
                                    **({"settings": settings} if settings else {}))
    except Exception as exc:  # noqa: BLE001 — a run that cannot run is no proposal
        raise Refused(f"the pinned Recipe cannot run these prompts ({exc})") from exc
    if view is None:
        return {"translator": False, "prompts": 0, "fresh": 0, "remembered": 0}
    distinct = {canonical_words(w) for w in words}
    known = (remembered_with_camera(distinct, view, camera, mode=view.get("served_mode"))
             if camera else remembered(distinct, view.get("prompt"), mode=view.get("served_mode")))
    if known is None:
        return {"translator": True, "prompts": len(distinct), "fresh": None, "remembered": None}
    return {"translator": True, "prompts": len(distinct), "fresh": len(distinct) - len(known),
            "remembered": len(known)}


# --- model chips: rows x models (owner decision 672cee4e, "list * chosen models") ---------
#
# A Prompt that names models (``engines``) runs every prompt on every model:
# rows x models, ONE image seed for the run (a6f9ceed). Rows are PROMPT-MAJOR
# (row ``i * models + k`` = prompt ``i`` on model ``k``), so P3's prefix rule
# holds unchanged — ``count`` is a prefix, "Try 3 first" (limit 3) is the
# first 3 prompts on EVERY model, "Run the rest" the next prompts on every
# model. The make_set job runs each range BY MODEL (run.RunRows).

def _pins(side, module: str, quality: str, engines: list[str]) -> list[dict]:
    """``run.engines`` a yes would freeze: each model's LIVE Recipe, in the
    owner's order — ``[{engine, name, recipe_id, version}]``. Refused when a
    model cannot be pinned (MakeSide.pin_engine)."""
    out = []
    for engine in engines:
        got = side.pin_engine(module, quality, engine)
        out.append({"engine": got["engine"], "name": got.get("name") or got["engine"],
                    "recipe_id": got["recipe"]["id"], "version": int(got["recipe"]["version"])})
    return out


def _recipe(e: dict) -> dict:
    return {"id": e["recipe_id"], "version": int(e["version"])}


def model_rows(rows: list[dict], engines: list[dict]) -> list[dict]:
    """The rows of a run of rows x models, prompt-major: prompt ``i`` on
    model ``k`` is row ``i * len(engines) + k``, carrying its ``engine``."""
    m = len(engines)
    return [{"index": i * m + k, "values": r["values"], "words": r["words"],
             "engine": e["engine"]}
            for i, r in enumerate(rows) for k, e in enumerate(engines)]


def _span(limit: Optional[int], first: int, total: int, models: int) -> int:
    """``upto`` of a range: ``limit`` counts PROMPTS — on every model."""
    return min(total, first + int(limit) * models) if limit else total


def estimate_models(rows: list[dict], engines: list[dict], *, module: str, quality: str,
                    side, db, settings: Optional[dict] = None) -> tuple[dict, list[dict]]:
    """The time of these rows of a run of rows x models: each model's own
    rows timed on ITS pinned version (Q3 — the version's measured runs, else
    the model's), plus ONE model load each (MakeSide.load_times), one model
    after another on one GPU. ``(estimate, per_model)``; the estimate is
    unknown (``seconds`` None, ``basis`` naming the model) when any model's
    time is; a load never measured is not counted and ``basis`` says so —
    never invented."""
    from okuro.media.make import LOAD_UNKNOWN, price_of

    loads = side.load_times(module, [e["engine"] for e in engines])
    per = []
    for e, load in zip(engines, loads):
        words = [r["words"] for r in rows if r.get("engine") == e["engine"]]
        est = estimate(len(words), recipe=_recipe(e), quality=quality, db=db,
                       model_time=lambda e=e, words=words: _timed(
                           side, module, quality, e["engine"], words, settings))
        # POST /api/make/estimate's per_model shape (+ the Recipe and the count):
        # seconds WITHOUT the load; a load never measured counts as 0 and says so
        per.append({"model": e["engine"], "name": e["name"], "seconds": est["seconds"],
                    "basis": est["basis"] + (f"; {LOAD_UNKNOWN}" if load is None else ""),
                    "load_s": load.get("seconds") if load else None,
                    "price": price_of(e["engine"])[1], "recipe": _recipe(e),
                    "count": len(words)})
    unknown = [p["name"] for p in per if p["seconds"] is None]
    count = sum(p["count"] for p in per)
    if unknown:
        return ({"seconds": None, "per_prompt": None, "source": None, "runs": None,
                 "basis": f"time unknown for {', '.join(unknown)} — Try 3 first measures it"},
                per)
    no_load = [p["name"] for p in per if p["load_s"] is None]
    from okuro.media.make import models_basis

    seconds = round(sum(p["seconds"] for p in per) + sum(p["load_s"] or 0.0 for p in per), 1)
    basis = models_basis(len(per))
    if no_load:
        basis += f" — the load of {', '.join(no_load)} was never measured and is not counted"
    return ({"seconds": seconds, "per_prompt": round(seconds / count, 1) if count else None,
             "source": "models", "runs": None, "basis": basis}, per)


def translations_models(rows: list[dict], engines: list[dict], quality: str,
                        camera: Optional[dict] = None, settings: Optional[dict] = None) -> dict:
    """:func:`translations` per model (each model's pinned version has its
    own translator), summed; ``per_model`` keeps each."""
    per = []
    for e in engines:
        words = [r["words"] for r in rows if r.get("engine") == e["engine"]]
        per.append({"model": e["engine"],
                    **translations(words, _recipe(e), quality, camera, settings)})

    def total(key):
        return None if any(t[key] is None for t in per) else sum(t[key] for t in per)

    return {"translator": any(t["translator"] for t in per),
            "prompts": sum(t["prompts"] for t in per), "fresh": total("fresh"),
            "remembered": total("remembered"), "per_model": per}


def _plan(rows: list[dict], engines: Optional[list[dict]], *, module: str, quality: str,
          recipe: dict, model_time, side, db,
          camera: Optional[dict] = None,
          settings: Optional[dict] = None) -> tuple[dict, dict, dict]:
    """``(estimate, translations, more)`` of the rows a proposal asks: P3's
    one pin, or rows x models (``more`` = the proposal's ``engines`` and
    ``per_model``). ``camera`` = the run's: its translations are counted under the camera's
    memo keys. ``settings`` = the run's Module settings: the translator's view and the model's
    time are read with them, as a single Make reads its own."""
    if not engines:
        words = [r["words"] for r in rows]
        return (estimate(len(rows), recipe=recipe, quality=quality, db=db,
                         model_time=lambda: model_time(words)),
                translations(words, recipe, quality, camera, settings), {})
    est, per = estimate_models(rows, engines, module=module, quality=quality, side=side, db=db,
                               settings=settings)
    return est, translations_models(rows, engines, quality, camera, settings), {
        "engines": engines, "per_model": per}


def _timed(side, module: str, quality: str, engine: str, words: list[str],
           settings: Optional[dict] = None) -> Optional[dict]:
    """``side.model_time`` for these words — with the run's settings when it has any (a side
    that does not know settings is called exactly as before)."""
    if settings:
        return side.model_time(module, quality, engine, words, settings=settings)
    return side.model_time(module, quality, engine, words)


# --- the run's request options (the camera on Lists) -----------------------------------------
#
# A Lists run carries what a single Make sends beside its words (prompt_set_runs.options,
# migration 261): ONE block, frozen on the run, read by every row. The camera is validated
# here with the rules of a single Make — the vocabulary, the Module's output, and the route
# of EVERY model the run uses — so a camera that some row could not carry is refused BEFORE
# anything is kept, naming the model; it is part of the digest, so the yes is a yes to this
# camera; and "Run the rest" reads the run's frozen one.

#: an option's name in a sentence, where its key is not plain words
_SAID = {"input": "start file"}


def options_unavailable(opts: Optional[dict]) -> str:
    """The sentence of an install that has not applied migration 261 yet (it cannot keep a run's
    options): it names what the run asked to carry — the camera, the settings, the start file."""
    named = " and ".join(_SAID.get(k, k) for k in OPT.OPTION_KEYS if (opts or {}).get(k)) \
        or "options"
    return (f"a list run cannot carry its {named} on this install yet: okuro has not "
            f"applied the update that keeps it — restart okuro, or clear the {named}")


def _route_mode(module: str, rec: Optional[dict], files: Optional[dict] = None) -> Optional[str]:
    """The mode a row of this Recipe runs — with the run's start file (``files``) when it has one,
    else words alone — as a single Make decides it."""
    from okuro.media import make

    if rec is None:
        return None
    try:
        return make._run_mode(module, dict(files or {}), rec)
    except Exception:  # noqa: BLE001 — a Recipe with no mode cannot run at all: not the camera's to say
        return None


def _raw_files(options) -> dict:
    """The start file a request names, unchecked (``{}`` when none or when the block is not even
    valid — :func:`normal_options` says why) — read before the Module is checked, so a Module that
    needs a picture (See) is not refused for a run that brings one."""
    try:
        return OPT.input_of(OPT.frozen(options))
    except (TypeError, ValueError):
        return {}


def _medium_of(port: str, mod: Optional[dict]) -> str:
    """The medium a start file's port carries (``image`` -> image; a Module's own file port: its
    declared medium)."""
    from okuro.ai_models import recipes as R

    media = R.request_media({port: "x"}, mod)[0]
    return next(iter(media)) if media else port


def input_checked(files, module: str, mod: dict) -> dict:
    """The start file(s) a run carries (``options.input``), checked like a single Make's file
    before anything is kept — ``{port: store id}``:

    * each port is one a Make request on this Module fills (recipes.request_media: okuro's own
      ports and the Module row's file ports) — anything else is refused by name;
    * the Module takes every medium (make.module_files_refusal: a single Make's sentence, naming
      the Modules that would);
    * each id names a file of that medium in Made with its bytes on disk — read by the row's own
      reader (module_runner._asset_file), so what the ask accepts is what every row's run reads.

    Whether each MODEL takes it is checked on the pins (:func:`routes_checked`)."""
    from okuro.ai_models import recipes as R
    from okuro.media import make
    from okuro.media.picture_in import NOUNS

    if not isinstance(files, dict):
        raise Refused("input is {port: the id of a picture or sound from Made}")
    out: dict = {}
    for port, asset_id in files.items():
        port = str(port)
        if port not in R.request_media({port: "x"}, mod)[1]:
            raise Refused(f"“{port}” is not a file a run on “{module}” can start from")
        if not isinstance(asset_id, str) or not asset_id.strip():
            raise Refused(f"the run's start file “{port}” names no file — choose it again")
        out[port] = asset_id.strip()
    why = make.module_files_refusal(module, out, mod)
    if why:
        raise Refused(why)
    from okuro.media.module_runner import _asset_file

    for port, asset_id in out.items():
        media = _medium_of(port, mod)
        try:
            _asset_file(asset_id, media)
        except RuntimeError as exc:
            noun = NOUNS.get(media, media)
            raise Refused(f"the {noun} this run starts from is not a {noun} in Made any more — "
                          "choose it again", detail={"message": f"the {noun} this run starts from "
                                                                f"cannot be read ({exc}) — choose it "
                                                                "again", "input": port}) from exc
    return out


def start_view(options: Optional[dict], mod: Optional[dict]) -> Optional[list[dict]]:
    """What the proposal and the run card say of the run's start file: per port its medium, its
    noun, its name in Made and one sentence ("Start picture: harbour.png"). None without one."""
    from okuro.assets import store
    from okuro.media.picture_in import NOUNS

    files = OPT.input_of(options)
    if not files:
        return None
    out = []
    for port, asset_id in files.items():
        try:
            media = _medium_of(port, mod)
        except Exception:  # noqa: BLE001 — a Module row okuro cannot read: the port says it
            media = port
        try:
            row = store.get_asset(asset_id) or {}
        except Exception:  # noqa: BLE001 — no store here: the id says it
            row = {}
        name = (row.get("title") or (row.get("rel_path") or row.get("abs_path") or "")
                .rsplit("/", 1)[-1] or asset_id)
        noun = NOUNS.get(media, media)
        out.append({"port": port, "asset": asset_id, "media": media, "noun": noun, "name": name,
                    "sentence": f"Start {noun}: {name}"})
    return out


def _pin_name(pin: dict) -> str:
    from okuro.media.make import engine_name

    from okuro.ai_models.model_names import humanize

    return pin.get("name") or engine_name(pin["engine"]) or humanize(pin["engine"])


def _one_pin(engine: str, rec: dict) -> list[dict]:
    """A run of today's ONE pin as the pins a camera is checked on."""
    return [{"engine": engine, "name": None, "recipe_id": rec["id"], "version": int(rec["version"])}]


def _plain(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def settings_checked(settings, module: str, mod: dict, files: Optional[dict] = None) -> dict:
    """The Module settings a run carries, validated against the Module row's own declared
    ``user_params`` — the knobs a single Make's page shows (Draw's ``shape``, a data Module's
    choices and short ranges). A choice must be one of its values and a range a number inside it
    (a single Make's page cannot send anything else; its API silently replaces what is wrong —
    a list run says so instead). A setting that is the Module's own default is not kept: it is
    what the rows do anyway, so a run that sets nothing differing freezes, hashes and reads as it
    always did. ``count`` (a list run makes one result per row; its count is its prompts),
    ``quality`` (the Prompt's), ``engine`` (the model chips) and a file (it is the run's start
    file, ``options.input``) are refused by name. A knob OF a file's port (Draw's ``strength`` of
    its start picture) is carried only when the run starts from that file (``files``) — a single
    Make sends it only then too."""
    if not isinstance(settings, dict):
        raise Refused("settings is {name: value}")
    params = mod.get("user_params") or {}
    files = files or {}
    out: dict = {}
    for name, value in settings.items():
        if name == "count":
            raise Refused("a list run makes one result per row, so it does not carry a count "
                          "(its count is the number of prompts)")
        if name in ("quality", "engine"):
            raise Refused(f"“{name}” is not a setting of a list run: "
                          f"{'quality comes with the Prompt' if name == 'quality' else 'models are its chips'}")
        spec = params.get(name)
        if not isinstance(spec, dict):
            have = sorted(k for k, p in params.items()
                          if isinstance(p, dict) and p.get("kind") in ("choice", "range")
                          and (not p.get("port") or p.get("port") in files)
                          and k not in ("count", "quality", "engine"))
            raise Refused(f"the Module “{module}” has no setting “{name}” a list run can carry"
                          + (f" (it has: {', '.join(have)})" if have else ""))
        if spec.get("kind") not in ("choice", "range"):
            raise Refused(f"“{name}” is a file a run starts from: it goes in the run's start file "
                          "(input), not in its settings")
        if spec.get("port") and spec["port"] not in files:
            raise Refused(f"“{name}” goes with the {spec['port']} a run starts from, and this run "
                          "starts from none — choose the file first")
        if spec["kind"] == "choice":
            values = spec.get("values") or []
            hit = next((v for v in values if v == value and _plain(v) == _plain(value)), None)
            if hit is None:
                raise Refused(f"{name} is {value!r}; it can be one of {', '.join(map(str, values))}")
            value = hit
        else:
            rng = spec.get("range") or [0, 0]
            if not _plain(value) or not float(rng[0]) <= float(value) <= float(rng[1]):
                raise Refused(f"{name} is {value!r}; it can be a number from {rng[0]} to {rng[1]}")
            value = int(value) if float(value).is_integer() else float(value)
        if "default" in spec and value == spec["default"]:
            continue                                    # what the rows do anyway
        out[name] = value
    return out


def normal_options(options, *, module: str, mod: dict) -> dict:
    """The options of a request as a run keeps them: each validated like a single Make's
    (input: the start file, :func:`input_checked`; camera: the shared vocabulary and the Module's
    output; settings: the Module's declared knobs — a knob of the start file's port with it),
    canonical, ``{}`` when nothing is left. No route is read here."""
    from okuro.media import make

    try:
        opts = OPT.frozen(options)
    except (TypeError, ValueError) as exc:
        raise Refused(str(exc)) from exc
    out = dict(opts)
    files: dict = {}
    if "input" in opts:
        files = input_checked(opts["input"], module, mod)
        out["input"] = files
    if opts.get("camera"):
        try:
            out["camera"] = make.camera_checked(module, opts["camera"])
        except ValueError as exc:
            raise Refused(str(exc)) from exc
    if "settings" in opts:
        got = settings_checked(opts["settings"], module, mod, files)
        if got:
            out["settings"] = got
        else:
            out.pop("settings")
    return out


def _files_refusal(side, module: str, files: dict, engine: str, rec: Optional[dict],
                   mod: Optional[dict]) -> Optional[str]:
    """Why ONE model cannot take the run's start file (a single Make's sentence), or None — the
    side's own answer (:meth:`MakeSide.files_refusal`: it names the Module's Ready models that
    can), else the same rule with no ability map (a side that does not know files)."""
    ask = getattr(side, "files_refusal", None)
    if ask is not None:
        return ask(module, files, engine, rec, mod)
    from okuro.media import make

    return make.model_files_refusal(module, files, engine, rec, mod, None)


def routes_checked(opts: dict, *, module: str, mod: dict, pins: list[dict], side) -> dict:
    """Normal run options (:func:`normal_options`) checked on EVERY pinned model, as a single
    Make checks its own model: the start file (it takes the file — make.model_files_refusal, the
    single Make's sentence) and the camera's route (``make.camera_route_refusal``, on the mode the
    row runs: with the start file, its picture mode). The first model that cannot refuses the
    proposal, by name."""
    from okuro.media import make

    files = OPT.input_of(opts)
    if not opts.get("camera") and not files:
        return opts
    for pin in pins:
        rec = side.recipe_row({"id": pin["recipe_id"], "version": pin["version"]})
        if files:
            why = _files_refusal(side, module, files, pin["engine"], rec, mod)
            if why:
                raise Refused(why)
        if opts.get("camera"):
            why = make.camera_route_refusal(rec, _route_mode(module, rec, files))
            if why:
                raise Refused(f"camera: {_pin_name(pin)} cannot take it — "
                              f"{why.removeprefix('camera: ')}")
    return opts


def checked_options(options, *, module: str, mod: dict, pins: list[dict], side) -> dict:
    """The run options of a proposal, validated; ``{}`` when none is set (:func:`normal_options`),
    then on EVERY pinned model (:func:`routes_checked`)."""
    return routes_checked(normal_options(options, module=module, mod=mod), module=module, mod=mod,
                          pins=pins, side=side)


def camera_view(options: Optional[dict], pins: list[dict], side) -> Optional[dict]:
    """What the proposal shows of the run's camera: the sentence ("Camera: ... on every row")
    and, per model, how that model takes each setting (exact / close / by words / none, with
    its note) — read from each model's own Recipe, nothing dropped silently. None without one."""
    from okuro.inference import camera as C

    camera = OPT.camera_of(options)
    if not camera:
        return None
    models = []
    for pin in pins:
        rec = side.recipe_row({"id": pin["recipe_id"], "version": pin["version"]}) or {}
        try:
            block = C.check_block(rec.get("camera"))
        except C.CameraError:
            block = {}
        attrs = C.render(camera, block)["attrs"]
        models.append({"model": pin["engine"], "name": _pin_name(pin),
                       "attrs": [{k: a[k] for k in ("attr", "badge", "note", "text")} for a in attrs]})
    return {"requested": camera, "sentence": C.sentence(camera), "models": models}


# --- propose ----------------------------------------------------------------------------

def _prompt_of(stored: dict) -> Prompt:
    keys = ("name", "module", "quality", "pick_seed", "segments", "sets", "exclusions", "layout",
            "engines", "research")
    return Prompt.model_validate({k: stored.get(k) for k in keys if k in stored})


def _expand(prompt: Prompt, lists: dict):
    from okuro.media.prompt_sets.expand import TooManyPrompts, expand

    try:
        return expand(prompt, _items(lists))
    except TooManyPrompts as exc:
        raise Refused(str(exc), detail=exc.detail()) from exc


def _research_view(prompt: dict, rows: list[dict], db) -> Optional[dict]:
    """What a researching Prompt's run looks up before it writes (owner
    decision 2026-11-03, A: shown before the yes): the phrases not looked up
    yet, how many are known already, and where the words go — plus the
    research chip (media/research.view, owner 2026-11-03 (3)): each phrase
    ``stored`` or ``new``, ``auto`` (normal mode searches new phrases on its
    own; an isolation only the ones the owner ticks), ``ask`` "Research
    again for more detail?" when phrases or lists were researched already
    (default: reuse), and the run's lists with ``researched``. None when the
    Prompt does not research."""
    if not (prompt or {}).get("research"):
        return None
    from okuro.media import research as core
    from okuro.media.prompt_sets import research

    phrases = research.phrases_of_rows(prompt, rows)
    new = research.pending(phrases, db=db)
    chip = core.view(phrases, db=db)
    lists = sorted(set(research.list_of(prompt, rows).values()))
    done = core.researched_lists(lists, db=db)
    return {"phrases": new, "known": len(phrases) - len(new), "where": chip["where"],
            "terms": chip["terms"], "auto": chip["auto"],
            "ask": chip["ask"] or (core.AGAIN if done else None),
            "lists": [{"id": lid, "researched": lid in done} for lid in lists]}


def research_choice(choice: Optional[dict]) -> Optional[dict]:
    """The owner's research choice on a list run's yes, checked:
    ``{"search": [phrases ticked], "deepen": bool}`` — deepen = "research
    again for more detail" for EVERY phrase of the range (the whole list).
    None = as okuro decides (normal mode: every new phrase; an isolation:
    none — a new phrase is searched only once ticked)."""
    if choice is None:
        return None
    if not isinstance(choice, dict):
        raise Refused("research is {search, deepen}")
    search = choice.get("search") or []
    if not isinstance(search, list) or not all(isinstance(p, str) for p in search):
        raise Refused("research.search is a list of phrases")
    return {"search": [p for p in search if p.strip()][:200],
            "deepen": bool(choice.get("deepen"))}


def _proposal(run_id: str, *, first: int, upto: int, total: int, rows: list[dict], module: str,
              quality: str, recipe: dict, est: dict, tr: dict, sha: str, **more) -> dict:
    return {"token": token_of(run_id, first, upto, sha), "run": run_id, "first": first,
            "upto": upto, "count": upto - first, "total": total, "rest": total - upto,
            "rows": rows, "module": module, "quality": quality,
            "recipe": {"id": recipe["id"], "version": int(recipe["version"])},
            "estimate": est, "translations": tr, **more}


def propose(*, prompt: Optional[Prompt] = None, prompt_id: Optional[str] = None,
            lists: Iterable[PromptList] = (), module: Optional[str] = None,
            quality: Optional[str] = None, limit: Optional[int] = None,
            make_side: Optional[MakeSide] = None, db=None, options=None) -> dict:
    """The ask-first proposal of a NEW run: the exact rows (the first
    ``limit`` — "Try 3 first" — or all), the Recipe version a yes pins, the
    time, the translations, the token. Kept as a run in state proposed (the
    same proposal asked twice is the same run); nothing runs.

    ``options`` (camera on Lists): the request options every row carries — the camera, checked
    like a single Make's on EVERY model before anything is kept (a refusal names the model),
    frozen on the run, part of the token's digest, shown by the proposal (``camera``). The start
    file (``options.input``) likewise: the Module and every model must take it (a single Make's
    sentence otherwise), okuro's pick is a model that does, and the proposal says it
    (``start``: "Start picture: …")."""
    from okuro.media.prompt_sets import store

    from okuro.media.prompt_sets import library

    d = _db(db)
    if (prompt is None) == (prompt_id is None):
        raise Refused("a proposal names ONE Prompt: its words (prompt) or a stored one (prompt_id)")
    given = list(lists)
    if prompt_id is not None:
        stored = store.get(prompt_id, db=d)
        if stored is None:
            raise Unknown("there is no such Prompt")
        prompt = _prompt_of(stored)
        # its own draft lists (Prompt persistence); a list the request carries wins
        sent = {L.id for L in given}
        given += [PromptList.model_validate(x) for x in stored.get("drafts") or []
                  if isinstance(x, dict) and x.get("id") not in sent]
    module_id = module or prompt.module
    if not module_id:
        raise Refused("a Prompt Set run needs a Module")
    _mod, q = _module(module_id, quality or (prompt.quality if prompt.module == module_id
                                             else None), d, files=_raw_files(options))
    used = _lists_for(prompt, given, d)
    lost = library.lost_sets(prompt, used)
    if lost:  # a set whose list was deleted: said, naming the set
        gone = library.ListDeleted(lost)
        raise Refused(str(gone), detail=gone.detail())
    _refuse_unchecked(used, d)
    exp = _expand(prompt, used)
    if not exp.rows:
        raise Refused("this Prompt writes no prompts",
                      detail={"message": "this Prompt writes no prompts", "notes": exp.notes})
    side = make_side or MakeSide()
    # the options as the run keeps them — before any model is asked: a start file the Module
    # cannot take is said with the Module's sentence, and okuro's pick is a model that takes it
    opts = normal_options(options, module=module_id, mod=_mod)
    files = OPT.input_of(opts)
    engines: Optional[list[dict]] = None
    if prompt.engines:
        # model chips: rows x models, each model on its own live Recipe
        engines = _pins(side, module_id, q, list(prompt.engines))
        rec, engine = _recipe(engines[0]), engines[0]["engine"]
        every = model_rows(exp.rows, engines)
    else:
        pinned = side.pin(module_id, q, **({"files": files} if files else {}))
        rec = {"id": pinned["recipe"]["id"], "version": int(pinned["recipe"]["version"])}
        engine, every = pinned["engine"], exp.rows
    total = len(every)
    first, upto = 0, _span(limit, 0, total, len(engines or ()) or 1)
    keep = frozen(prompt)
    pins = engines or _one_pin(engine, rec)
    opts = routes_checked(opts, module=module_id, mod=_mod, pins=pins, side=side)
    sha = digest(keep, used, module_id, q, rec, first, upto, engines=engines, options=opts)
    try:
        run_id = (RUNS.find_proposed(f".{first}.{upto}.{sha}", prompt_set_id=prompt_id, db=d)
                  or RUNS.new_run(prompt_set_id=prompt_id, prompt=keep, lists=used,
                                  module=module_id, quality=q, recipe=rec,
                                  pick_seed=prompt.pick_seed, engines=engines,
                                  **({"options": opts} if opts else {}), db=d))
    except RUNS.OptionsUnavailable as exc:
        raise Refused(options_unavailable(opts)) from exc
    rows = every[first:upto]
    # the rows' own request settings (the knobs and the start file): the translator's view is the
    # view of the mode the rows run (a start picture: its picture mode), the time theirs
    sends = OPT.row_settings(opts)
    est, tr, more = _plan(rows, engines, module=module_id, quality=q, recipe=rec, side=side,
                          db=d, model_time=lambda words: _timed(side, module_id, q, engine, words,
                                                                sends),
                          camera=OPT.camera_of(opts), settings=sends)
    if opts:
        more = {**more, "options": opts, "camera": camera_view(opts, pins, side),
                **({"start": start_view(opts, _mod)} if files else {})}
    RUNS.set_proposal(run_id, token=token_of(run_id, first, upto, sha), count=upto,
                      estimate_s=est["seconds"], estimate_basis=est["basis"], db=d)
    return _proposal(run_id, first=first, upto=upto, total=total, rows=rows, module=module_id,
                     quality=q, recipe=rec, est=est, tr=tr, sha=sha, state=RUNS.PROPOSED,
                     factors=exp.factors, nominal=exp.nominal, excluded=exp.excluded,
                     notes=exp.notes, research=_research_view(keep, rows, d), **more)


def _frozen_run(run_id: str, d) -> dict:
    run = RUNS.get_run(run_id, db=d)
    if run is None:
        raise Unknown("there is no such run")
    if run["state"] == RUNS.PROPOSED:
        raise Stale("this run is not frozen yet — say yes to its proposal first")
    if run["state"] == RUNS.RUNNING or RUNS.job_live(RUNS.job_row(run.get("job_id"))):
        # a paused run whose job still finishes its row (or waits for 06:30):
        # one job per run, never two
        raise Stale("this run is still making its prompts — the rest can be asked when they "
                    "are done")
    return run


def propose_rest(run_id: str, *, limit: Optional[int] = None,
                 make_side: Optional[MakeSide] = None, db=None) -> dict:
    """"Run the rest": a proposal on the SAME frozen run for the rows after
    its count (the next ``limit``, or all) — same seed, same pin."""
    d = _db(db)
    run = _frozen_run(run_id, d)
    total = RUNS.row_total(run_id, db=d)
    first = int(run["count"])
    if first >= total:
        raise Stale("every prompt of this run has been asked already")
    engines = run.get("engines") or None
    upto = _span(limit, first, total, len(engines or ()) or 1)
    side = make_side or MakeSide()
    rec = {"id": run["recipe_id"], "version": int(run["recipe_version"])}
    rec_rows = [side.pinned(_recipe(e), run["module"]) for e in engines or [
        {"recipe_id": rec["id"], "version": rec["version"]}]]
    rows = [{"index": r["idx"], "values": r["values"], "words": r["words"],
             **({"engine": r["engine"]} if engines else {})}
            for r in RUNS.rows_of(run_id, db=d) if first <= r["idx"] < upto]
    q = run["quality"]
    opts = run.get("options") or {}
    sends = OPT.row_settings(opts)
    est, tr, more = _plan(rows, engines, module=run["module"], quality=q, recipe=rec, side=side,
                          db=d, model_time=lambda words: _timed(
                              side, run["module"], q, rec_rows[0]["model_ref"], words, sends),
                          camera=OPT.camera_of(opts), settings=sends)
    if opts:
        # the rest of a run is made with the camera and the start file the run FROZE, never
        # ones asked again
        more = {**more, "options": opts,
                "camera": camera_view(opts, engines or _one_pin(rec_rows[0]["model_ref"], rec),
                                      side)}
        if OPT.input_of(opts):
            more["start"] = start_view(opts, _module_row(run["module"]))
    sha = digest(run["prompt"], run["lists"], run["module"], q, rec, first, upto, engines=engines,
                 options=opts)
    return _proposal(run_id, first=first, upto=upto, total=total, rows=rows,
                     module=run["module"], quality=q, recipe=rec, est=est, tr=tr, sha=sha,
                     state=run["state"], image_seed=run["image_seed"],
                     research=_research_view(run["prompt"], rows, d), **more)


# --- the yes -----------------------------------------------------------------------------

def _start_job(kind: str, args: dict) -> str:
    from okuro import jobs

    return jobs.start(kind, args)


def _started(run_id: str, first: int, upto: int, start: Callable[[str, dict], str], d,
             research: Optional[dict] = None, *, asked: Optional[int] = None) -> None:
    """Start make_set on rows first..upto; ``asked`` = the count the yes
    started from (default ``first``) — a refused start gives it back. ONE
    LINE (owner 2026-11-20): while another list run holds the line the run
    waits in line instead (no job yet; RUNS.take_next starts it with these
    rows and the research choice) — unless its own job still runs."""
    run = RUNS.get_run(run_id, db=d) or {}
    if not RUNS.job_live(RUNS.job_row(run.get("job_id"))) and RUNS.line_busy(run_id):
        RUNS.wait_in_line(run_id, db=d, research=research)
        return
    args: dict = {"run": run_id, "first": first, "upto": upto}
    if research is not None:
        args["research"] = research          # the owner's ticks / "research again"
    try:
        job_id = start("make_set", args)
    except Exception as exc:  # noqa: BLE001 — frozen, but nothing runs: say so
        RUNS.release(run_id, count=first if asked is None else asked, db=d)  # ask again
        raise NotStarted(f"the run is frozen but could not start ({exc}) — "
                         "ask for its prompts again") from exc
    RUNS.set_job(run_id, job_id, db=d)


def _pinned_versions(run: dict, rec: dict, engines: Optional[list[dict]]) -> list[tuple]:
    if engines:
        return [(e["engine"], e["recipe_id"], int(e["version"])) for e in engines]
    return [(None, rec["id"], int(rec["version"]))]


def _what_changed(run: dict, prompt_now: dict, lists_now: dict, rec_now: dict,
                  engines_now: Optional[list[dict]] = None,
                  options_now: Optional[dict] = None) -> list[str]:
    """What differs from the proposal. ``options_now`` = the options the caller says it is
    saying yes to (None = it says nothing): a camera that is not the proposal's is a change."""
    changed = []
    if _sha(_rows_part(prompt_now)) != _sha(_rows_part(run["prompt"])):
        changed.append("prompt")
    if _items(lists_now) != _items(run["lists"]):
        changed.append("lists")
    then = {"id": run["recipe_id"], "version": int(run["recipe_version"])}
    if (_pinned_versions(run, rec_now, engines_now)
            != _pinned_versions(run, then, run.get("engines") or None)):
        changed.append("recipe")
    if options_now is not None:
        then_opts = OPT.frozen(run.get("options"))
        changed += [k for k in OPT.OPTION_KEYS
                    if _sha(options_now.get(k)) != _sha(then_opts.get(k))]
    return changed


def _asserted_options(options, module: str, mod: dict) -> Optional[dict]:
    """The options a yes says it is for, as a run keeps them — None when it says nothing. Each
    key is normalised on its own; one that is not even valid is replaced by a marker that matches
    nothing, so it differs (never an error here: the yes answers 409 changed, not 422)."""
    if options is None:
        return None
    try:
        opts = OPT.frozen(options)
    except (TypeError, ValueError):
        return {k: {"invalid": True} for k in OPT.OPTION_KEYS}
    out: dict = {}
    for key in opts:
        part = {key: opts[key]}
        if key == "settings" and "input" in opts:
            part["input"] = opts["input"]        # a knob of the start file is checked with it
        try:
            got = normal_options(part, module=module, mod=mod)
        except Refused:
            out[key] = {"invalid": True}
            continue
        if key in got:
            out[key] = got[key]
    return out


def _input_still_there(run: dict, d) -> None:
    """The yes re-reads the run's start file (owner 2026-11-17: "yes, re-check"): one
    deleted from Made, or whose bytes are gone, since the ask is refused with the ask's own
    sentence — never a run whose every row then fails on it. Nothing for a run without one."""
    from okuro.ai_models import recipes as R

    files = OPT.input_of(run.get("options"))
    if files:
        input_checked(files, run["module"], R.get_module(run["module"], db=d) or {})


def confirm(token: str, *, make_side: Optional[MakeSide] = None,
            start_job: Optional[Callable[[str, dict], str]] = None, db=None,
            research: Optional[dict] = None, options=None) -> dict:
    """The owner's yes. A proposed run: 409 when the Prompt, a list or the
    live Recipe changed since the proposal; else FREEZE (one image seed, every
    row) and start make_set on the proposed range. A frozen run ("Run the
    rest"): start make_set on the next range. A second yes on the same
    proposal starts nothing and answers with the run. ``research``: the
    owner's choice on the research chip (:func:`research_choice`).
    ``options``: the request options (the camera) the caller is saying yes to — when given
    and not the proposal's, the yes is 409 ``changed: [camera]``; the rest of a frozen run
    always uses the camera the run froze."""
    from okuro.ai_models import recipes as R
    from okuro.media.prompt_sets import store

    research = research_choice(research)
    d = _db(db)
    start = start_job or _start_job
    run_id, first, upto, sha = parse_token(token)
    run = RUNS.get_run(run_id, db=d)
    if run is None:
        raise Unknown("this proposal is not known — ask again")
    if run["state"] != RUNS.PROPOSED:
        return _confirm_rest(run, token, first, upto, sha, make_side, start, d, research)
    if run.get("proposal") != token:
        raise Stale("this proposal was replaced — ask again")
    prompt_now = run["prompt"]
    if run.get("prompt_set_id"):
        stored = store.get(run["prompt_set_id"], db=d)
        if stored is None:
            raise Stale("the Prompt was deleted since the proposal",
                        detail={"message": "the Prompt was deleted since the proposal",
                                "changed": ["prompt"]})
        prompt_now = frozen(_prompt_of(stored))
    lists_now = _lists_now(run["lists"], d)
    _refuse_unchecked(lists_now, d)
    _input_still_there(run, d)
    side = make_side or MakeSide()
    then = run.get("engines") or None
    engines_now: Optional[list[dict]] = None
    if then:
        # model chips: each model's LIVE Recipe at the yes — the one it freezes
        engines_now = _pins(side, run["module"], run["quality"], [e["engine"] for e in then])
        rec_now = _recipe(engines_now[0])
    else:
        # the pick the proposal made: with the run's start file, a model that takes it
        files = OPT.input_of(run.get("options"))
        pinned = side.pin(run["module"], run["quality"], **({"files": files} if files else {}))
        rec_now = {"id": pinned["recipe"]["id"], "version": int(pinned["recipe"]["version"])}
    changed = _what_changed(run, prompt_now, lists_now, rec_now, engines_now,
                            _asserted_options(options, run["module"],
                                              R.get_module(run["module"], db=d) or {}))
    if changed:
        msg = f"changed since the proposal: {', '.join(changed)} — ask again"
        raise Stale(msg, detail={"message": msg, "changed": changed})
    if digest(prompt_now, lists_now, run["module"], run["quality"], rec_now, first, upto,
              engines=engines_now, options=run.get("options")) != sha:
        raise Stale("this proposal does not match its run — ask again")
    exp = _expand(Prompt.model_validate(prompt_now), lists_now)
    every = model_rows(exp.rows, engines_now) if engines_now else exp.rows
    if not 0 <= first < upto <= len(every):
        raise Stale("this proposal does not match its run — ask again")
    seed = RUNS.freeze(run_id, prompt=prompt_now, lists=lists_now, rows=every, token=token,
                       upto=upto, engines=engines_now, db=d)
    if seed is not None:
        _started(run_id, first, upto, start, d, research)
    return run_view(run_id, db=d)


def _confirm_rest(run: dict, token: str, first: int, upto: int, sha: str,
                  make_side: Optional[MakeSide], start, d,
                  research: Optional[dict] = None) -> dict:
    run_id = run["id"]
    if int(run["count"]) >= upto and run.get("proposal") == token:
        return run_view(run_id, db=d)             # said yes already
    run = _frozen_run(run_id, d)
    if first != int(run["count"]):
        raise Stale("this proposal is out of date — ask for the rest again")
    rec = {"id": run["recipe_id"], "version": int(run["recipe_version"])}
    engines = run.get("engines") or None
    if digest(run["prompt"], run["lists"], run["module"], run["quality"], rec, first,
              upto, engines=engines, options=run.get("options")) != sha \
            or upto > RUNS.row_total(run_id, db=d):
        raise Stale("this proposal does not match its run — ask again")
    _input_still_there(run, d)
    side = make_side or MakeSide()
    rec_rows = [side.pinned(_recipe(e), run["module"]) for e in engines or [
        {"recipe_id": rec["id"], "version": rec["version"]}]]
    rows = [r for r in RUNS.rows_of(run_id, db=d) if first <= r["idx"] < upto]
    settings = OPT.row_settings(run.get("options"))
    if engines:
        est, _per = estimate_models(rows, engines, module=run["module"],
                                    quality=run["quality"], side=side, db=d, settings=settings)
    else:
        words = [r["words"] for r in rows]
        est = estimate(len(words), recipe=rec, quality=run["quality"], db=d,
                       model_time=lambda: _timed(side, run["module"], run["quality"],
                                                 rec_rows[0]["model_ref"], words, settings))
    # a paused or stopped run's rows still to make go with the rest (one job)
    begin_at = RUNS.start_from(run_id, first, db=d) if RUNS.hold_of(run) else first
    if RUNS.agree(run_id, token=token, first=first, upto=upto, estimate_s=est["seconds"],
                  estimate_basis=est["basis"], db=d):
        if begin_at < first:
            RUNS.reset_stale(run_id, db=d)
        _started(run_id, begin_at, upto, start, d, research, asked=first)
    return run_view(run_id, db=d)


def run_view(run_id: str, *, db=None) -> dict:
    """A run, its rows and how many are in each state. ``asked`` = the rows
    the owner said yes to (always the first ``count``). Model chips: the run
    names the models it makes with (``engines``, RUNS.engines_view — its one
    pin too), every row its ``engine`` and the ``pick`` its result records
    (None until it has one)."""
    from okuro.media.made import picks

    d = _db(db)
    run = RUNS.get_run(run_id, db=d)
    if run is None:
        raise Unknown("there is no such run")
    rows = RUNS.rows_of(run_id, db=d)
    engines = RUNS.engines_view(run)
    picked = picks([r["asset_id"] for r in rows if r.get("asset_id")], db=d)
    live = _live_jobs([r["make_job_id"] for r in rows
                       if r.get("make_job_id") and r["state"] in ("queued", "running")], d)
    states: dict = {}
    for r in rows:
        states[r["state"]] = states.get(r["state"], 0) + 1
        r["asked"] = r["idx"] < int(run["count"] or 0)
        if r.get("engine") is None and len(engines) == 1:
            r["engine"] = engines[0]["engine"]
        r["pick"] = picked.get(r["asset_id"]) if r.get("asset_id") else None
        r["live"] = live.get(r.get("make_job_id")) if r["state"] in ("queued", "running") else None
    # listed and numbered in the order the run makes them (by model)
    rows.sort(key=RUNS.run_order(run.get("engines")))
    for n, r in enumerate(rows, 1):
        r["n"] = n
    view = {**run, "engines": engines, "total": len(rows), "states": states, "rows": rows,
            "noun": result_noun(run.get("module"))}
    view["stage"] = stage_of(view)
    line = options_line(run.get("options"),
                        _module_row(run.get("module")) if OPT.input_of(run.get("options")) else None)
    if line:
        view["options_line"] = line
    return view


def _module_row(module_id: Optional[str]) -> Optional[dict]:
    """The Module row of a run (None when it cannot be read: a start file then reads by its port)."""
    from okuro.ai_models import recipes as R

    try:
        return R.get_module(str(module_id)) if module_id else None
    except Exception:  # noqa: BLE001 — no Module store: the port names the file
        return None


def options_line(options: Optional[dict], mod: Optional[dict] = None) -> Optional[str]:
    """What a run was started with besides its words, in one plain line for the run card — the
    start file it was made from ("Start picture: harbour.png"), the camera's sentence and the
    picture shape / knobs the run froze. None for a run without any. ``mod`` = the run's Module
    row (what a start file's port carries)."""
    from okuro.inference import camera as C

    parts = [s["sentence"] for s in start_view(options, mod) or []]
    camera = OPT.camera_of(options)
    if camera:
        parts.append("Camera: " + C.sentence(camera).rstrip("."))
    settings = OPT.settings_of(options)
    if settings:
        parts.append("Settings: " + " · ".join(f"{k.replace('_', ' ')} {v}" for k, v in settings.items()))
    return " · ".join(parts) or None


def _live_jobs(job_ids: list[str], d) -> dict:
    """{make job id: {state, message, pct, gpu_wait}} — what each row's Make job says NOW
    (the queue keeps it in make_jobs as it runs, in whatever process runs it)."""
    ids = sorted(set(job_ids))
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    try:
        rows = d.fetchall(f"SELECT id, state, data FROM make_jobs WHERE id IN ({marks})", tuple(ids))
    except Exception:  # noqa: BLE001 — no job table here: no live line
        return {}
    out = {}
    for r in rows:
        try:
            data = json.loads(r["data"] or "{}")
        except (TypeError, ValueError):
            data = {}
        pct = data.get("pct")
        out[r["id"]] = {"state": r["state"], "message": data.get("message") or None,
                        "pct": int(pct) if isinstance(pct, (int, float)) else None}
        says = (data.get("gpu_wait") or {}).get("says") if r["state"] == "waiting" else None
        if says:
            # a GPU wait is a queue state (owner 2026-11-03): what it waits for
            out[r["id"]]["gpu_wait"] = says
    return out


def result_noun(module_id: Optional[str]) -> str:
    """What one row of a run makes, in one word, read from its Module's OUTPUT
    type (data — never the Module's name): picture · clip · sound · text ·
    3D object (make._MEDIA_NOUN; a combined output is its carrier's, a
    derived picture a picture); "result" when the Module names none."""
    from okuro.ai_models import recipes as R
    from okuro.ai_models.modes import PICTURE_OUTPUTS
    from okuro.media.make import _MEDIA_NOUN

    try:
        mod = R.get_module(str(module_id)) if module_id else None
    except Exception:  # noqa: BLE001 — no Module store: the neutral word
        mod = None
    out = ((mod or {}).get("output") or {}).get("type")
    kind = "text" if out == "text" else R.output_carrier(out)
    if kind in PICTURE_OUTPUTS:
        kind = "image"
    return _MEDIA_NOUN.get(kind or "", "result")


def stage_of(view: dict) -> Optional[str]:
    """One plain line: what a running run is doing right now (owner, 2026-11-01:
    "the status needs to show what is happening and the progress of each image"),
    in the words of what the run makes (``noun``, :func:`result_noun` —
    "Making clip 3 of 6"; J-B5). None when it is not running."""
    if view.get("state") != "running":
        return None
    noun = view.get("noun") or "result"
    asked = [r for r in view.get("rows") or [] if r.get("asked")]
    n = len(asked)
    todo = [r for r in asked if r["state"] not in ("skipped", "cancelled")]
    written = sum(1 for r in todo if r.get("model_words"))
    refused = sum(1 for r in todo if r["state"] == "failed" and refused_ahead(r.get("error")))
    # pictures are made while prompts are written (owner 2026-11-06): the
    # count goes up one by one beside what is being made
    unwritten = any(r["state"] in ("pending", "queued") and not r.get("model_words")
                    for r in todo)
    count = f"prompts written {written} of {len(todo)}" + (f" · {refused} refused" if refused
                                                           else "")
    running = [r for r in asked if r["state"] == "running"]
    if running:
        r = running[0]
        lv = r.get("live") or {}
        bits = [f"Making {noun} {r.get('n') or r['idx'] + 1} of {n}"]
        if lv.get("message"):
            bits.append(str(lv["message"]))
        if lv.get("pct") is not None:
            bits.append(f"{lv['pct']} %")
        if unwritten and written:
            bits.append(count)
        return " · ".join(bits)
    if any(r["state"] == "queued" for r in asked):
        line = f"Waiting for the {noun} model to be ready · {n} {noun}s in line"
        return f"{line} · {count}" if unwritten and written else line
    if writing_row(asked) is not None or (unwritten and written):
        made = sum(1 for r in todo if r["state"] == "done")
        line = count[0].upper() + count[1:]
        return (f"{line} · {made} {noun}s made" if made
                else f"{line} — each {noun} starts once its prompt is ready")
    return None


def writing_row(asked: list[dict]) -> Optional[dict]:
    """The row whose prompt a run is writing NOW, or None when it writes none
    (``asked``: the run's rows the owner said yes to, in the order it makes
    them). A run writes every prompt first, in that order, before any of them
    goes to its model (jobs/make_set, owner decision A): nothing is in line or
    being made, and the first row still to make without its model's words is
    the one being written. A run whose rows never get such words (a Module
    with no translator) writes none — once one of its rows is made."""
    if any(r["state"] in ("queued", "running") for r in asked):
        return None
    nxt = next((r for r in asked if r["state"] == "pending" and not r.get("model_words")), None)
    if nxt is None:
        return None
    if any(r.get("model_words") for r in asked) or not any(r["state"] == "done" for r in asked):
        return nxt
    return None


__all__ = ["MEASURED_MAX", "MakeSide", "NO_PIN", "NO_PIN_MODEL", "NotStarted", "Refused",
           "Stale", "UNKNOWN_TIME", "Unknown", "VERSION_RUNS", "confirm", "digest", "estimate",
           "estimate_models", "frozen", "measured_seconds", "model_rows", "parse_token",
           "propose", "propose_rest", "result_noun", "run_view", "stage_of", "token_of",
           "translations", "translations_models", "unchecked_ai_lists", "writing_row"]
