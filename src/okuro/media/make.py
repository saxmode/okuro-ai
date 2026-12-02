# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: MAKE — the one box. Takes words (and a dropped picture or sound) +
#          an ability (Draw, Film, Speak, Write, Compose, Shape, See, Listen) +
#          Quick/Best, picks the ability's engine from the ability map,
#          runs it through okuro's existing generation paths (ComfyUI adapter
#          under a broker lease, the voice seam, the local text server), and
#          files every result in the single asset store WITH ITS RECIPE: words,
#          ability, engine, seed, settings and wall time. Requests wait in line
#          and run one at a time; progress is readable while they run. Time
#          estimates come only from measured speed — the engine's own test, or
#          this computer's past results — never from a constant.
# index:
#   ABILITY_WORDS / RUNNABLE
#   class NotReady / class MakeJob / class MakeQueue (submit, run_and_wait) / QUEUE
#   def canonical_words     (THE spelling of a request's words: _prepare keeps it on the
#                            job; every path that computes ahead for a Make spells
#                            them with it — owner decision 2026-11-25, A)
#   class ScopedQueue        (QUEUE: the one queue, or an isolation's inside its scope)
#   restart-clean: class JobStore (make_jobs) / resume_orphans / running_elsewhere
#   a Make job never outlives what asked for it (owner 2026-11-05): def owner_of
#            (a list run row's run · a background job's origin · a test run's
#            tb-<job id>) / owner_ended (read back from its store; unreadable is
#            never ended) — checked at the takeover and when a worker takes the
#            job (_run); MakeQueue.cancel_owned_by / def cancel_for_job (the
#            Make side of okuro.jobs.runner's cancel)
#   GPU wait = a queue state (owner 2026-11-03): def gpu_wait_of / gpu_wait_says —
#            a job refused for GPU room goes back to WAITING (MakeJob.gpu_wait,
#            retry_at), keeps its words, written prompt and settings, never
#            blocks the jobs behind it; failure_cause (a licence: fixed outside)
#   Retry: def retry_offer (offered on every failed make; recommended unless
#            permanent — owner decision 5ccd6f35) / request_of / MakeQueue.retry
#   code runners (okuro's own — infrastructure, D9): speak / write / see /
#            listen (a sound or video file -> text), and Draw's cloud picture
#            route. Draw / Film / Compose / Shape on THIS computer run only
#            through their data Recipe (generic runner): okuro ships no family
#            builder (Onboarding v2 P5); an engine without one is refused
#            (run_refusal — a removed builder's Recipe says so, never a fallback)
#   def _recipe_settings    (the live Recipe's settings for Module x engine x quality;
#                            none -> the runner's own defaults; no code writes one)
#   def recipe_of / run_of  (meta.recipe = the request, kept as is · meta.run = what
#                            ran: Recipe id/version, executed graph values, probe)
#   def save_input          (a dropped file -> the store, never shown in Made)
#   def settings_for        (Quick/Best -> the request settings a code run uses)
#   def draw_options        (picture shapes + counts the page offers)
#   MULTI_KINDS / def counts_for (how many results a make of a Module may ask for:
#                            Draw's count knob, else every generic-runner output
#                            where several make sense — Film, Compose, Shape …)
#   def own_engines         (the user's own tested engines, picked by name)
#   def cloud_route / choose_engine (ability map -> the engine Quick/Best means;
#                                    Draw with no local engine -> cloud, Q6)
#   model shelf M1: def pick_engine (THE LADDER: pin -> favourite for the kind ->
#                            suggestion for the kind -> suggestion for the Module;
#                            never a benched engine; cloud last) / class AllBenched /
#                            def guess_kind (the kind rides on the translator call,
#                            else one short bridge call; never blocks) / def pick_of /
#                            pick_record (MakeJob.pick -> the make answer + meta.run.pick)
#                            / def user_kind_of (the user's kind stays on again/tweak/change)
#   model chips (owner decisions 672cee4e, 6c6c7dd8): def models_of (the chip row:
#                            every READY model, benched marked, paid marked —
#                            price_of; the cloud route where it is what runs) /
#                            def pin_gate (THE gate of a model chosen by hand) /
#                            MakeQueue.submit_many (one make of several models: a
#                            pin each, ONE seed, grouped, MakeJob.compare ->
#                            meta.run.compare; atomic) / def estimate_many + load_times
#                            (sum + one measured load each) / pick_says + engine_name
#                            (what Made says from meta.run.pick)
#   def estimate            (measured seconds, or None; a cache-served run never counts)
#   def estimate_engine     (the engine estimate times when none is pinned)
#   def load_for            (THE load rule: cloud 0 / loaded now 0 / measured / None)
#   def makes_now           (THE runnable rule of GET /api/make: (runnable, cloud))
#   def engine_loaded / load_source / start_estimate (a RUNTIME says whether an engine is
#                            loaded — okuro's engine registry, its model service, ComfyUI:
#                            running + not unloaded + ComfyUI's own history names
#                            its job last; the start time of past cold runs)
#   ENGINE_HANDOFF / timings_of (a run's measured prep_s · start_s from the engine
#                            hand-off · run_s · cold · served)
#   def check_untested_pin  (a pinned Recipe test on an engine not yet tested:
#                            the Recipe's own data — the run mode's artefact,
#                            components on disk or its runtime's door)
#   def submit_test_run / owner_jobs_active (O6 test_batch: a pinned Recipe
#                            version run, mode "test"; the owner's non-test line)
#   SET_MODE / def submit_set_row (Prompt Sets P3: one row of a Prompt Set run —
#                            the owner's own work, mode "set": the run's pinned
#                            version and ONE seed; MakeJob.set_row -> meta.run.set)
#   model shelf M2 — Try other models: COMPARE_MODE / def compare_from_asset (a Made
#                            result's request on other models of its Module — the
#                            person's words (def user_words_of: set row > prompt step >
#                            request; never what a model got), its settings, seed and
#                            kind, no pin; submit_many(origin=) makes the item index 0
#                            via made.join_compare) / def model_of / _join_served (an
#                            identical repeat served from Made joins the compare too)
#                            / def model_named + MODEL_NOT_RECORDED (the ONE reader of
#                            the model that made a Made result — Made items' `model`)
#   def recipe_from_asset   (Make again / more like this / animate longer — the
#                            person's words, def user_words_of, translated fresh)
#   def tweak_from_asset    (levers W1-runs: the same-seed TWEAK re-run of a Made
#                            result — same pinned Recipe version, the person's words,
#                            inputs, seed — with new lever_values, linked by
#                            tweak_of/tweak_group)
#   def change_from_asset   ("Change it", owner decision C: the same-seed re-run of a
#                            Made result with the owner's note worked into the
#                            ORIGINAL words by the Recipe's translator — the tweak seam;
#                            package B: + the words the model got for that result as
#                            the base the note edits, or base None with the reason)
#   def edit_modules / edit_module / edit_from_asset ("Edit this": the result + the
#                            note go to the LIVE Edit Module of its kind — a mode of
#                            variant "edit" taking that media + words; linked by
#                            tweak_of/tweak_group; edit_modules = every such Module)
#   Make views (media/views): MakeJob.views (one view of a set -> meta.run.views) /
#                            def _ahead_group (a shared-prompt set is written ahead like
#                            a count's takes) / MakeQueue._after (an ended job's seam)
#   def change_ways         (what a Made card's one "Change" entry offers, in plain words)
#   model shelf M5 (owner decision 8e360ef3) — format in "Change it": def format_params
#                            (the Module's OWN formats: the user_params whose row
#                            says ``changes`` = format — never a knob's name) /
#                            current_format / format_change / def remake_from_asset
#                            ("Re-make as <format>": same words, inputs, model, SEED,
#                            new format — a NEW result; meta.run.changes) / def
#                            extend_module + extend_from_asset ("keep it, extend it":
#                            only while a LIVE Module offers a mode the registry files
#                            under "outpainting"; the result padded + the mask of the
#                            new area to its ports) / def formats_of (the GET body)
#   model shelf M4a — def format_values (each value {value, label}: the label from
#                            def format_word, THE one reader of a value's words) /
#                            def range_values (a range's offered values: both bounds
#                            + round steps, at most RANGE_STEPS)
#   *_APPLIES               (per code runner: the Recipe settings it applies —
#                            kwargs / request body; anything else is recorded in
#                            meta.run.unapplied, never silently dropped)
#   def state               (what the Make page reads in one call; each row carries
#                            its Module contract: placement, user params, ports)
#   R7: data_modules / module_needs (live data-only Modules run through the
#       generic runner media/module_runner.run_module; RUNNERS_SEED = code ones)
#   v2 P1: graph_recipe / graph_settings — a job whose Recipe is comfy-graph
#       (live or pinned) runs through run_module for EVERY Module, seed ones
#       included, with the request's own settings only (no code table, no
#       family); its mode comes from the request's ports; a deterministic
#       refusal is classed permanent (MakeJob.error_class)
#   picture-in (owner 2026-11-04, media/picture_in): _prepare refuses a request
#       whose file the Module or the model cannot take (module_files_refusal /
#       model_files_refusal) — never a silent drop; the ladder passes over a
#       model that cannot take it (pick_engine ``fits``); a knob of a port
#       (user_params.<knob>.port) goes only with that port's file; state()
#       says what each Module and model takes and each Module's picture group
#   length rule (a Recipe's settings.format_bounds, recipes.format_bounds_of): a
#       model makes the range its Recipe declares for a Module range format
#       (Film's seconds), else the Module's own; state() offers the UNION over
#       the Ready models with its basis (format_bounds_view); _prepare refuses
#       a length the model that runs cannot make (length_refusal), the ladder
#       passes over such a model (``fits`` / ``why_not``, SKIP_LENGTH) — never
#       clamped; format_params(row, rec) reads one model's range (Re-make as …)
# AGENT_HEADER_END -->
"""Make: words in, a result with its recipe out.

Make SAYS which model ran and why (model shelf M1, owner decision a53b0c2e;
it replaces the 2026-10-14 rule "nothing names an engine okuro picked"): the
job's ``pick`` — the model, the kind of the make and the rule that chose the
model — is in the make answer and in the result's ``meta.run.pick``. The
ability CARD still names no model until the shelf's screens (M4). Which
model runs is the ladder (:func:`pick_engine`); okuro's own suggestion is
the ability map's (``ai_models.abilities``: Quick = the fastest passed
engine, Best = the strongest, biased by the owner's thumbs, never a benched
one), so Make only runs what the map calls Ready; anything else is answered
with the ability's own state, which the page turns into the set-up card.
"""

from __future__ import annotations

import io
import logging
import math
import os
from contextvars import ContextVar
import re
import statistics
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

log = logging.getLogger("okuro.media.make")

#: Abilities Make can run from words alone. Shape also takes a picture
#: (``settings["image"]``); without one it draws the object first (p7).
RUNNABLE = ("draw", "film", "speak", "write", "compose", "shape")
#: Abilities that also need a picture to run: See looks at one (``settings
#: ["image"]`` = the asset id of the picture). Chat calls it (p5, C4).
NEEDS_PICTURE = ("see",)
#: Abilities that need a sound (or video) file: Listen writes down what is
#: said in it (``settings["audio"]`` = the asset id of the file, p7).
NEEDS_SOUND = ("listen",)
#: What each ability needs besides words, for the page ("picture" / "sound").
NEEDS = {**{a: "picture" for a in NEEDS_PICTURE}, **{a: "sound" for a in NEEDS_SOUND}}


# --- data-only Modules (okuro-produce R7) -------------------------------------------

def data_modules() -> dict[str, dict]:
    """LIVE Modules with no code of their own (created from a mode no live
    Module covered), by id: they run through the generic runner
    (media/module_runner.py) on their live Recipe. The eight seed Modules
    are never in here. {} when the Module store is unreachable."""
    try:
        from okuro.ai_models import recipes as R

        return {m["id"]: m for m in R.list_modules(status=R.LIVE)
                if not R.is_seed(m["id"])
                and (m.get("output") or {}).get("type") in R.GENERIC_OUTPUTS}
    except Exception as exc:  # noqa: BLE001 — no store: the seed Modules only
        log.debug("module store unavailable: %s", exc)
        return {}


def data_module(ability: str, *, drafts: bool = False) -> Optional[dict]:
    """One data-only Module row: a LIVE one, or — ``drafts=True``, only for a
    pinned Recipe test run, which is how a draft Module gets tested — a
    DRAFT one too. None for a seed Module or anything else."""
    if ability in RUNNABLE or ability in NEEDS:
        return None
    if not drafts:
        return data_modules().get(ability)
    try:
        from okuro.ai_models import recipes as R

        m = R.get_module(ability)
    except Exception:  # noqa: BLE001
        return None
    if (m and not R.is_seed(ability) and m["status"] in (R.LIVE, R.DRAFT)
            and (m.get("output") or {}).get("type") in R.GENERIC_OUTPUTS):
        return m
    return None


def module_needs(module_row: Optional[dict]) -> Optional[str]:
    """What a data-only Module needs besides words ("picture" / "sound"),
    from its REQUIRED ports."""
    ports = (module_row or {}).get("ports") or {}
    for port, noun in (("image", "picture"), ("audio", "sound")):
        if (ports.get(port) or {}).get("required"):
            return noun
    return None


def words_optional(ability: str, module_row: Optional[dict] = None) -> bool:
    """Does this Module start without words? Its DATA says so: a words port
    (``text``) that is declared and not required (Shape; Film since migration
    279). A Module with no words port, or no reachable row, is not."""
    row = module_row if module_row is not None else _module_row(ability)
    text = ((row or {}).get("ports") or {}).get("text")
    return isinstance(text, dict) and not text.get("required")


def _needs_of(ability: str, dm: Optional[dict] = None) -> Optional[str]:
    if ability in NEEDS:
        return NEEDS[ability]
    dm = data_modules() if dm is None else dm
    return module_needs(dm.get(ability))

# --- comfy-graph Recipes run on the generic runner (Onboarding v2 P1) --------------

def graph_recipe(ability: str, engine: Optional[str],
                 recipe_pin: Optional[dict] = None) -> Optional[dict]:
    """The DATA Recipe (comfy-graph, or runtime-http — Onboarding v2 P2) a
    Make job of ``ability`` on ``engine`` runs — the PINNED version, else the
    live one — or None (the Module's own code runner runs: a builder / python
    / llama Recipe, no Recipe, the cloud route). Such a job runs through
    :func:`okuro.media.module_runner.run_module` for every Module, seed or
    not; no model family is read on that path. A pin that does not resolve
    raises (RecipeError) — a test never falls back."""
    if not engine or engine == CLOUD_DRAW:
        return None
    from okuro.ai_models import recipes as R

    if recipe_pin:
        rec = R.resolve_pin(recipe_pin, module=ability, model_ref=engine)
    else:
        try:
            rec = R.recipe_for(ability, None, engine)
        except Exception as exc:  # noqa: BLE001 — no store: the code runner
            log.debug("recipe store unavailable for %s: %s", engine, exc)
            return None
    return rec if rec is not None and rec.get("runner") in R.DATA_RUNNERS else None


def _serves(runner: Callable, engine: Optional[str]) -> bool:
    """Does this code runner run ``engine``? A runner that names its
    ``engines`` runs only those (Draw's cloud route: the cloud engine)."""
    only = getattr(runner, "engines", None)
    return only is None or engine in only


def run_refusal(ability: str, engine: Optional[str], recipe_pin: Optional[dict] = None, *,
                runners: Optional[dict] = None) -> Optional[str]:
    """Why a run of ``ability`` on ``engine`` with NO data Recipe cannot run —
    None when a code runner of okuro's own runs it (Speak, Write, See,
    Listen, Draw's cloud route). okuro ships no family builder (Onboarding v2
    P5): a produce engine runs only through its data Recipe. A pinned or
    live Recipe on a removed runner says so ("re-onboard the model") —
    never a silent fallback."""
    from okuro.ai_models import recipes as R

    rec = None
    try:
        if recipe_pin:
            rec = R.resolve_pin(recipe_pin, module=ability, model_ref=engine)
        elif engine:
            rec = R.recipe_for(ability, None, engine)
    except R.RecipeError as exc:
        return str(exc)
    except Exception as exc:  # noqa: BLE001 — no store: no Recipe to name
        log.debug("recipe store unavailable for %s: %s", engine, exc)
    if rec is not None and R.is_removed_runner(rec.get("runner")):
        return f"{rec['id']} v{rec['version']}: {R.REMOVED_BUILDER}"
    runner = (RUNNERS if runners is None else runners).get(ability)
    if runner is not None and _serves(runner, engine):
        return None
    return (f"{ability} has no Recipe for {engine!r} on this computer — "
            "onboard the model to make with it")


def _refused(why: str) -> "Runner":
    """A runner that refuses before any run (a permanent failure)."""
    def refuse(job, progress):
        from okuro.media.module_runner import RunRefused

        raise RunRefused(why)
    return refuse


def _module_row(ability: str) -> Optional[dict]:
    try:
        from okuro.ai_models import recipes as R

        return R.get_module(ability)
    except Exception:  # noqa: BLE001
        return None


def graph_settings(module_row: Optional[dict], given: Optional[dict], *,
                   ranges: Optional[dict] = None) -> dict:
    """The settings a comfy-graph run carries: what the request gave, plus
    the Module's own user-parameter defaults, each checked against the
    Module row (a choice keeps its values, a range is clamped). Never a code
    table's model settings — steps, fps, size and frames are the Recipe's.
    ``ranges`` = ``{knob: [lo, hi]}`` the model that runs makes
    (``recipes.format_bounds_of``): a range knob is clamped to THAT, not to
    the Module's own range (a length outside it was refused before this)."""
    s = {k: v for k, v in (given or {}).items() if v is not None}
    for name, spec in ((module_row or {}).get("user_params") or {}).items():
        spec = spec or {}
        if name in ("quality", "engine"):
            continue
        port = spec.get("port")
        if port and not s.get(port):
            # a knob OF a port (Draw's strength of its start picture) goes
            # only with that port's file: without it the knob means nothing
            s.pop(name, None)
            continue
        if name not in s and "default" in spec:
            s[name] = spec["default"]
        if name not in s:
            continue
        values = spec.get("values")
        if spec.get("kind") == "choice" and values and s[name] not in values:
            if "default" in spec:
                s[name] = spec["default"]
            else:
                s.pop(name)
        rng = spec.get("range")
        if spec.get("kind") == "range" and isinstance(rng, (list, tuple)) and len(rng) == 2:
            try:
                v = float(s[name])
            except (TypeError, ValueError):
                s.pop(name)
                continue
            lo, hi = (ranges or {}).get(name) or rng
            v = max(float(lo), min(v, float(hi)))
            s[name] = int(v) if v.is_integer() else v
    return s


def _file_takers(media: set[str]) -> list[str]:
    """The labels of the LIVE Modules that take every one of ``media``, in
    Make's order — what a refusal offers instead (picture-in rule)."""
    from okuro.media import picture_in

    try:
        from okuro.ai_models import recipes as R

        mods = R.list_modules(status=R.LIVE)
    except Exception as exc:  # noqa: BLE001 — no store: the refusal names none
        log.debug("module store unavailable: %s", exc)
        return []
    return [str(m.get("label") or m["id"]) for m in mods
            if media <= picture_in.module_takes(m)]


def module_files_refusal(ability: str, given: Optional[dict],
                         mod: Optional[dict]) -> Optional[str]:
    """The picture-in rule, step 1 (media/picture_in): why the Module cannot
    take a file the request brings — None when it takes them all, or the
    request brings none."""
    from okuro.media import picture_in

    media = picture_in.brought(given, mod)
    if not media:
        return None
    takes = picture_in.module_takes(mod)
    if media <= takes:
        return None
    return picture_in.module_refusal(str((mod or {}).get("label") or ability), media, takes,
                                     _file_takers(media))


def engine_takes(ability: str, engine: Optional[str], mod: Optional[dict],
                 rec: Optional[dict] = None) -> set[str]:
    """What ONE model takes in ``ability`` (picture_in.model_takes): the data
    Recipe it runs — ``rec`` (a pinned version), else its live one — else
    the Module's own code runner's media."""
    from okuro.media import picture_in

    if rec is None:
        try:
            rec = graph_recipe(ability, engine)
        except Exception as exc:  # noqa: BLE001 — unreadable: the code runner's media
            log.debug("recipe of %s unreadable: %s", engine, exc)
            rec = None
    return picture_in.model_takes(rec, mod)


def model_files_refusal(ability: str, given: Optional[dict], engine: Optional[str],
                        rec: Optional[dict], mod: Optional[dict],
                        amap: Optional[dict]) -> Optional[str]:
    """The picture-in rule, step 2: why the model that would run cannot take
    a file the request brings, naming the Module's Ready models that can —
    None when it takes them all, or the request brings none."""
    from okuro.media import picture_in

    media = picture_in.brought(given, mod)
    if not media:
        return None
    takes = engine_takes(ability, engine, mod, rec)
    if media <= takes:
        return None
    try:
        row = _ability_row(ability, amap or {})
    except KeyError:
        row = {"id": ability}
    label = str((mod or {}).get("label") or row.get("name") or ability)
    name = (CLOUD_NAME if engine == CLOUD_DRAW
            else _humanize((_engine_row(row, str(engine)) or {}).get("name") or str(engine)))
    names = engine_names(row)
    able = [names.get(e["id"]) or _humanize(e.get("name") or e["id"])
            for e in (row.get("details") or {}).get("engines") or []
            if e.get("status") == "ready" and e.get("id") != engine
            and media <= engine_takes(ability, e["id"], mod)]
    return picture_in.model_refusal(label, name, media, takes, able)


# --- the length rule: a model makes the lengths its Recipe declares ----------------------
#
# A Module's RANGE formats (Film's ``seconds``: a ``user_params`` knob of kind
# "range" whose row says it changes the format) hold the range the Module's
# own row offers. A Recipe version may declare the range ITS model makes —
# ``settings.format_bounds`` (recipes.format_bounds_of); a model that declares
# none makes the Module's own range. okuro knows no model's length: it reads
# those two kinds of data and nothing else. Make OFFERS the union over the
# Module's Ready models (:func:`format_bounds_view`, in state()); a REQUEST
# is checked per model — the pick ladder passes over a model that cannot make
# the length (``fits``), a model named by hand or the only one left is refused
# with the reason (:func:`length_refusal`). A length is never clamped.

def _row_range(spec: dict) -> Optional[list]:
    """``[lo, hi]`` of a range knob's row (plain numbers), None when it is not
    two numbers."""
    try:
        lo, hi = sorted(float(x) for x in spec["range"])
    except (KeyError, TypeError, ValueError):
        return None
    return [_plain_number(lo), _plain_number(hi)]


def range_formats(mod: Optional[dict]) -> dict[str, dict]:
    """The Module's RANGE formats: ``{knob: its row}`` — the knobs a length
    limit can be declared for (:func:`format_params`, ranges only)."""
    return {n: s for n, s in format_params(mod).items()
            if s.get("kind") == "range" and _row_range(s) is not None}


def _recipe_or_none(ability: str, engine: Optional[str]) -> Optional[dict]:
    try:
        return graph_recipe(ability, engine)
    except Exception as exc:  # noqa: BLE001 — unreadable: the Module's own range
        log.debug("recipe of %s unreadable: %s", engine, exc)
        return None


def engine_lengths(ability: str, engine: Optional[str], mod: Optional[dict],
                   rec: Optional[dict] = None) -> dict[str, list]:
    """What ONE model makes of each range format of the Module:
    ``{knob: [lo, hi]}`` — its Recipe's declared bounds (``rec`` = a pinned
    version, else its live one), else the Module's own range. {} when the
    Module has no range format."""
    own = range_formats(mod)
    if not own:
        return {}
    from okuro.ai_models.recipes import format_bounds_of

    declared = format_bounds_of(rec if rec is not None else _recipe_or_none(ability, engine))
    return {n: declared.get(n) or _row_range(s) for n, s in own.items()}


def asked_lengths(given: Optional[dict], mod: Optional[dict]) -> dict[str, float]:
    """The lengths a request ASKS: ``{knob: number}`` for every range format
    of the Module the request's settings name (a default the Module fills in
    is not asked; a value that is no number is left to :func:`graph_settings`,
    as before)."""
    out: dict[str, float] = {}
    for name in range_formats(mod):
        v = (given or {}).get(name)
        if v is None or isinstance(v, bool):
            continue
        try:
            out[name] = float(v)
        except (TypeError, ValueError):
            continue
    return out


def lengths_fit(have: dict[str, list], asked: dict[str, float]) -> bool:
    """Is every length asked inside what the model makes (``have``)?"""
    return all(lo <= asked[n] <= hi for n, (lo, hi) in have.items() if n in asked)


def _length_said(name: str, formats: dict[str, dict], have: dict[str, list],
                 asked: dict[str, float]) -> str:
    """"Wan 5B makes 1–7 seconds; asked 12 seconds" — one clause per length
    the model cannot make (THE sentence of the length rule, whoever refuses)."""
    said = []
    for n in asked:
        if n in have and not lengths_fit({n: have[n]}, asked):
            unit = str(formats[n].get("label") or n)
            lo, hi = have[n]
            said.append(f"{name} makes {lo}–{hi} {unit}; asked {_plain_number(asked[n])} {unit}")
    return "; ".join(said)


def length_refusal(ability: str, asked: dict[str, float], engine: Optional[str],
                   rec: Optional[dict], mod: Optional[dict], amap: Optional[dict]) -> Optional[str]:
    """Why the model that would run cannot make the length asked, naming the
    Module's Ready models that can — "Wan 5B makes 1–7 seconds; asked 12
    seconds. Film's models that can: LTX." None when it makes it, or none
    is asked. The length rule's counterpart of :func:`model_files_refusal`."""
    have = engine_lengths(ability, engine, mod, rec)
    if not asked or lengths_fit(have, asked):
        return None
    formats = range_formats(mod)
    try:
        row = _ability_row(ability, amap or {})
    except KeyError:
        row = {"id": ability}
    label = str((mod or {}).get("label") or row.get("name") or ability)
    name = (CLOUD_NAME if engine == CLOUD_DRAW
            else _humanize((_engine_row(row, str(engine)) or {}).get("name") or str(engine)))
    names = engine_names(row)
    able = [names.get(e["id"]) or _humanize(e.get("name") or e["id"])
            for e in (row.get("details") or {}).get("engines") or []
            if e.get("status") == "ready" and e.get("id") != engine
            and lengths_fit(engine_lengths(ability, e["id"], mod), asked)]
    tail = f" {label}'s models that can: {', '.join(able)}." if able else (
        f" None of {label}'s models can.")
    return _length_said(name, formats, have, asked) + "." + tail


def checked_format(ability: str, fmt: Optional[dict], rec: Optional[dict] = None) -> dict:
    """The format values of a TEST RUN (a test-set entry's ``format``,
    ``{"seconds": 9}``), checked against the Module's own formats as the
    pinned Recipe version ``rec`` makes them: ``{knob: value}`` ready for the
    run's settings. ValueError, in plain words, for a value that is not a
    format of the Module, a choice it does not offer, a range value that is no
    number, or a length the version cannot make (the length rule's sentence —
    never clamped)."""
    if fmt in (None, {}):
        return {}
    if not isinstance(fmt, dict):
        raise ValueError('a test run\'s format is {<format knob>: value}, e.g. {"seconds": 9}')
    mod = _module_row(ability)
    params = format_params(mod, rec)
    out: dict = {}
    for name, value in fmt.items():
        spec = params.get(name)
        if spec is None:
            label = str((mod or {}).get("label") or ability)
            raise ValueError(f"{name} is not a format of {label} (its formats: "
                             f"{', '.join(params) or 'none'})")
        if spec.get("kind") == "range":
            if not _is_number(value):
                raise ValueError(f"{name} is a number, not {value!r}")
            out[name] = _plain_number(float(value))
        else:
            out[name] = _format_value(name, spec, value)
    asked = {n: float(v) for n, v in out.items() if params[n].get("kind") == "range"}
    have = engine_lengths(ability, (rec or {}).get("model_ref"), mod, rec)
    if asked and not lengths_fit(have, asked):
        raise ValueError(_length_said(_humanize(str((rec or {}).get("model_ref") or ability)),
                                      range_formats(mod), have, asked) + ".")
    return out


def format_bounds_view(ability: str, mod: Optional[dict], row: dict) -> dict[str, dict]:
    """What Make OFFERS of each range format of the Module, and why — state()'s
    ``format_bounds``: ``{knob: {"range": [lo, hi], "own": [lo, hi], "offers":
    [values], "models": [{id, name, range, declared, benched}]}}``. ``range`` =
    the union of the Module row's own range (``own``) and the range every
    Ready model of the Module declares; ``offers`` = the values the page can
    offer, in round steps over that union (:func:`range_values`); ``models``
    = what each Ready model makes (``declared`` = its Recipe says so, else it
    makes the Module's own range) — the basis of "up to 18 seconds with
    <model>". {} when the Module has no range format."""
    from okuro.ai_models.recipes import format_bounds_of

    formats = range_formats(mod)
    if not formats:
        return {}
    ready = [e for e in (row.get("details") or {}).get("engines") or []
             if e.get("status") == "ready"]
    declared = {e["id"]: format_bounds_of(_recipe_or_none(ability, e["id"])) for e in ready}
    names = engine_names(row)
    out: dict[str, dict] = {}
    for knob, spec in formats.items():
        own = _row_range(spec)
        lo, hi = own
        models = []
        for e in ready:
            got = declared[e["id"]].get(knob)
            if got:
                lo, hi = min(lo, got[0]), max(hi, got[1])
            models.append({"id": e["id"], "name": names.get(e["id"]) or _humanize(e.get("name") or e["id"]),
                           "range": list(got or own), "declared": bool(got),
                           "benched": bool(e.get("benched"))})
        union = [_plain_number(lo), _plain_number(hi)]
        out[knob] = {"range": union, "own": own,
                     "offers": range_values({**spec, "range": union}), "models": models}
    return out


def _run_mode(ability: str, given: dict, rec: dict) -> str:
    """The mode a run of ``rec`` is, from the request's ports — refused here,
    before the queue, when no declared mode fits (never at the GPU)."""
    from okuro.ai_models import recipes as R

    mode = R.mode_for(ability, given, rec=rec)
    if mode is None:
        raise ValueError(R.mode_refusal(ability, given, rec=rec))
    try:
        R.for_mode(rec, mode)
    except R.RecipeError as exc:
        raise ValueError(str(exc)) from exc
    return mode


#: A port a chain fills when its job runs (draw-first): what the checks before
#: the queue see in its place. Never stored on a job — the run sets the real item.
CHAIN_PENDING = "@chain"


def scope_palette(amap: dict) -> list[dict]:
    """The palette the chain rule reads: the scope's live Modules as Studio
    has them (media/studio_runs.palette — ports, output, runnable by Make's
    own rule, readiness words, ``runs``)."""
    from okuro.media.studio_runs import palette

    return palette(amap)


def chain_plan(ability: str, words: str, given: dict, media: set, mod: Optional[dict],
               palette: Callable[[], list]) -> Optional[dict]:
    """THE chain rule (draw-first, owner 2026-11-19: "any Make whose Module
    needs a medium the request lacks, but which the shortest chain from what
    was given can produce, runs that chain first"). When no mode the Module
    serves runs what the request brings (picture_in.module_runs: Shape's one
    mode takes a picture; words came), the best way from the request's words
    that ends in this Module (studio_readable.way_through, Studio's goal
    search's twin) runs first: ``{start, port, name, makes, says, steps:
    [{module, name, port, from, to}]}``. None: it runs what was given, there
    are no words to start from, or the request brings a FILE — a file the
    Module cannot take stays the picture-in rule's (refused, never rerouted
    through another Module; media/picture_in). Refused HERE, in plain
    words, never failed silently: nothing makes what it needs from what was
    given (``no_chain_says``), or a step of the way is not ready (which, and
    its readiness words). A way that only gives back what was given (Listen
    from words, through Speak) is no way: the Module's own refusal stands.
    Nothing names a Module, a port or a model: the palette decides."""
    from okuro.media import picture_in
    from okuro.media import studio_plan as SP
    from okuro.media import studio_readable as SR

    runs = picture_in.module_runs(mod)
    if runs is None or media or not words or [] in [list(r) for r in runs]:
        return None
    start = "text"
    try:
        pal = palette()
    except Exception as exc:  # noqa: BLE001 — no palette: Make's own rules decide
        log.warning("chain for %s: no palette (%s)", ability, exc)
        return None
    entry = next((e for e in pal if e.get("module") == ability), None)
    name = (entry or {}).get("name") or (mod or {}).get("label") or ability
    needs = min((r for r in runs if r), key=len, default=[])
    way = SR.way_through(start, ability, pal, words=bool(words))
    if way is None:
        reach = [w for w in SR.ways_from(start, pal, words=bool(words))
                 if any(SP.feeds(w[-1]["to"], m) for m in needs)]
        if needs and not reach:
            raise ValueError(SR.no_chain_says(name, list(needs), start))
        return None
    if len(way) < 2 or way[-2]["to"] == "text":
        # one step: it runs what was given; words handed to the Module itself
        # would rewrite the request's words (never: test_make_user_words)
        return None
    port_media = next((p.get("media") for p in (entry or {}).get("inputs") or []
                       if p.get("port") == way[-1]["port"]), None)
    needs = [port_media] if port_media else list(needs)
    makes = (entry or {}).get("output")
    if not all(s["ready"] for s in way[:-1]):
        raise ValueError(SR.not_ready_says(name, needs, start, way[:-1]))
    return {"start": start, "port": way[-1]["port"], "says": SR.chain_says(start, way), "name": name,
            "makes": makes,
            "steps": [{k: s[k] for k in ("module", "name", "port", "from", "to")} for s in way[:-1]]}


def chain_given(given: dict, plan: dict) -> dict:
    """The request as the checks before the queue see it once its chain is
    planned: the port the chain fills is :data:`CHAIN_PENDING`."""
    return {**given, plan["port"]: CHAIN_PENDING}


def chain_view(plan: Optional[dict]) -> Optional[dict]:
    """A job's chain as Make's running list shows it: its line and its steps
    (each with the item it made, once made)."""
    if not plan:
        return None
    return {"says": plan.get("says"),
            "steps": [{"module": s.get("module"), "name": s.get("name"), "to": s.get("to"),
                       "asset": s.get("asset")} for s in plan.get("steps") or []]}


def failure_class(exc: BaseException) -> Optional[str]:
    """"permanent" for a failure a retry meets again — a refusal before any
    run (a bad request, a Recipe / mode / lever refusal, the generic
    runner's :class:`~okuro.media.module_runner.RunRefused`) or a licence
    block; None otherwise (GPU, network, a crash: may pass on a retry)."""
    from okuro.inference.comfy import ComfyLicenseBlocked
    from okuro.jobs.failure import PERMANENT
    from okuro.media.module_runner import RunRefused

    if isinstance(exc, (ValueError, RunRefused, ComfyLicenseBlocked)):
        return PERMANENT
    return None


#: A permanent failure whose fix lies OUTSIDE the request (owner decision
#: 5ccd6f35, gate_messages.FIXED_OUTSIDE_THE_PLAN): once the owner fixed it,
#: the same request is the answer — Retry stays recommended. Make types one:
#: a model licence not accepted (ComfyLicenseBlocked).
LICENCE_CAUSE = "licence"


def failure_cause(exc: BaseException) -> Optional[str]:
    """The typed cause of a PERMANENT Make failure, where Make can name one
    (:data:`LICENCE_CAUSE`); None otherwise."""
    from okuro.inference.comfy import ComfyLicenseBlocked

    return LICENCE_CAUSE if isinstance(exc, ComfyLicenseBlocked) else None


RETRY_SAYS = "Try it again: the same words, model, Recipe version and settings."
RETRY_FIXED_SAYS = "Fix the cause, then try it again: the same request."
RETRY_REFUSED_SAYS = ("A retry meets the same refusal — the request itself was refused. "
                      "Change the words, model or settings instead.")


def retry_offer(job: "MakeJob") -> Optional[dict]:
    """Retry on a failed Make job (owner 2026-11-03): offered on every failed
    make; ``recommended`` unless the failure is permanent (owner decision
    5ccd6f35) — except a cause the owner fixes outside the request
    (gate_messages.FIXED_OUTSIDE_THE_PLAN: a licence). None for a job that is
    not failed, was tried again already, or is a test / list row (those
    retry through their own batch)."""
    if job.state != FAILED or job.retried_by or job.mode in (TEST_MODE, SET_MODE):
        return None
    return offer_of(job.error_class, job.error_cause)


def offer_of(error_class: Optional[str], error_cause: Optional[str]) -> dict:
    """Retry's offer for a failure of this class and cause — a failed make,
    or a list run row (owner 2026-11-04: rows retry through their run)."""
    from okuro.jobs.failure import PERMANENT
    from okuro.orchestrator.gate_messages import FIXED_OUTSIDE_THE_PLAN

    if error_class != PERMANENT:
        return {"recommended": True, "says": RETRY_SAYS}
    if error_cause in FIXED_OUTSIDE_THE_PLAN:
        return {"recommended": True, "says": RETRY_FIXED_SAYS}
    return {"recommended": False, "says": RETRY_REFUSED_SAYS}


def camera_route_refusal(graph: Optional[dict], mode: Optional[str] = None) -> Optional[str]:
    """Why the route this run takes cannot carry a camera, or None. A camera rides the
    Recipe's prompt step (the words channel); a run that has none must REFUSE the
    camera at submit with this reason — an accepted camera that is dropped later would
    pass for one that was sent (fix round M3)."""
    from okuro.ai_models.recipes import DATA_RUNNERS
    from okuro.inference.recipe_driver import handles_prompt

    if graph is None or graph.get("runner") not in DATA_RUNNERS:
        return ("camera: this model runs on okuro's own code route, which sends only your "
                "words and has no place for a camera. Pick a model that runs from a Recipe, "
                "or clear the camera.")
    if handles_prompt(graph):
        return ("camera: this model's Recipe writes its own prompt in code (a driver), which "
                "has no place for a camera. Pick another model, or clear the camera.")
    if graph.get("runner") == "comfy-graph":
        # a graph with no ``positive`` slot in the run's mode never receives the words, so a
        # camera set in them would reach nothing while the record said it was sent (N3)
        from okuro.ai_models.recipes import mode_graph

        maps = ([mode_graph(graph, mode)[1]] if mode else
                [graph.get("input_map") or {}, *[(g or {}).get("input_map") or {}
                                                 for g in (graph.get("graphs") or {}).values()]])
        if not any("positive" in (m or {}) for m in maps):
            return ("camera: this model's Recipe has no place in its graph for the words "
                    "(no positive slot), so nothing about a camera could reach it. Pick "
                    "another model, or clear the camera.")
    return None


def camera_checked(ability: str, camera: Optional[dict]) -> Optional[dict]:
    """The request's ``camera`` (camera v1) checked against the shared vocabulary
    and the Module's output, normalised; None when none was given. A camera okuro
    cannot use is a ``ValueError`` (``CameraError``) with its reason — never
    dropped: a result without the camera the person set would pass for one with it."""
    if camera in (None, {}):
        return None
    from okuro.inference import camera as CAM

    out_type = ((_module_row(ability) or {}).get("output") or {}).get("type")
    if out_type and out_type not in ("image", "video"):
        raise CAM.CameraError(f"camera: {ability} makes {out_type}, which has no camera")
    return CAM.validate(camera, medium=out_type if out_type in ("image", "video") else None)


#: A job's settings that are the record of a run, not part of its request.
_RUN_RECORD_KEYS = ("frames", "duration_s", "language")


def request_of(job: "MakeJob") -> dict:
    """The SAME request a job made, for :meth:`MakeQueue.submit` — words,
    engine (pinned: the model that ran), Recipe pin, settings, seed, lever
    values, notes and their base, kind, links. Retry sends this."""
    settings = {k: v for k, v in (job.settings or {}).items() if k not in _RUN_RECORD_KEYS}
    req = {"ability": job.ability, "words": job.words, "quality": job.quality,
           "settings": settings or None, "seed": job.seed, "engine": job.engine,
           "from_asset": job.from_asset, "mode": job.mode, "recipe_pin": job.recipe_pin,
           "lever_values": job.lever_values, "camera": job.camera, "tweak_of": job.tweak_of,
           "tweak_words": job.tweak_words, "tweak_group": job.tweak_group,
           "changes": job.changes, "base": job.base, "base_why": job.base_why,
           "kind": job.kind, "run_changes": job.run_changes,
           # the same research — reused, never researched again by a retry
           "research": ({**job.research, "deepen": []} if job.research else None)}
    return {k: v for k, v in req.items() if v is not None}


# --- a GPU wait is a queue state, not a failure (owner 2026-11-03) -----------------
#
# Measured 2026-11-03: 81 Make jobs and 19 list rows failed for good on a GPU
# wait ("<runtime>: no GPU room to load — … waited 120s in the GPU queue
# without a grant", ComfyNoGpuRoom), a red film Make among them (41 GB on a
# card with 35 GB usable). Such a job goes back to WAITING with its words, its
# written prompt and its settings, asks again when room may exist, and stays
# until it runs or the person cancels. Never stops another engine: models that
# need the same GPU run one after another.

#: A verdict, not a wait: larger than the GPU even when empty — a failure.
#: Kept for readers of old text (studio_flow); classification reads
#: inference/wait_reason, never words.
GPU_NEVER_FITS = re.compile(r"can never fit|never fits", re.I)
GPU_WAIT_HEAD = "Waiting for GPU room"
#: Seconds before a GPU-waiting job asks again, by how often it asked; the
#: last one repeats. A finished job of the same line asks at once (its model's
#: room may be free now).
GPU_RETRY_S = (15.0, 30.0, 60.0, 120.0)
#: The night rule skipped it (user programs hold the GPU): ask less often.
GPU_SKIPPED_RETRY_S = 300.0
#: Handed back because its only runtime was busy with another job while
#: another job of the line could use a free card (comfy.hand_back_when): ask
#: again soon — and at once when a job of the line ends (_room_may_exist).
GPU_BUSY_RETRY_S = 10.0


def _chain(exc: BaseException):
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or exc.__context__


def _explain_of(chain: list) -> dict:
    """Who holds the GPU, from the first exception of the chain that says
    (a door's / the broker's / the GPU owner's structured reason)."""
    for e in chain:
        for got in (getattr(e, "explain", None),
                    (getattr(e, "queue", None) or {}).get("explain")
                    if isinstance(getattr(e, "queue", None), dict) else None,
                    (getattr(e, "body", None) or {}).get("explain")
                    if isinstance(getattr(e, "body", None), dict) else None):
            if isinstance(got, dict) and got:
                return dict(got)
    return {}


def withdrawn_of(exc: BaseException) -> bool:
    """The run gave its GPU turn back before its work reached the runtime
    (:meth:`MakeJob.withdrawn`; comfy.ComfyWithdrawn says ``withdrawn``) —
    decided by the exception, never by its words."""
    return any(getattr(e, "withdrawn", False) is True for e in _chain(exc))


def gpu_wait_of(exc: BaseException) -> Optional[dict]:
    """``{"explain", "skipped", "text", "reason"}`` when ``exc`` is a GPU WAIT,
    else None — decided by inference/wait_reason (the exception's type, an
    explicit ``wait_reason``, a door's 503 ``reason``), NEVER by its words
    (slotline step 2b: four text classifiers disagreed, p0 S4-02/S4-04). A
    "never fits" verdict, a failed or absent runtime and a real timeout of
    the work are failures."""
    from okuro.inference import wait_reason as W

    reason = W.reason_of(exc)
    if not W.is_wait(reason):
        return None
    return {"explain": _explain_of(list(_chain(exc))), "text": str(exc), "reason": reason,
            "skipped": reason == W.GPU_SKIPPED}


def _usable_gb(explain: dict) -> Optional[float]:
    """What the card the job needs has usable now: the broker's own figure
    for that option, else free less okuro's safety margin."""
    gpu = explain.get("gpu")
    for opt in explain.get("options") or []:
        if isinstance(opt, dict) and opt.get("gpu") == gpu and opt.get("usable_gb") is not None:
            return float(opt["usable_gb"])
    free = explain.get("free_gb")
    if free is None:
        return None
    return max(0.0, float(free) - float(explain.get("margin_gb") or 0.0))


def gpu_wait_says(wait: dict) -> str:
    """"Waiting for GPU room — needs 41.0 GB on GPU 0, 35.0 GB usable": the
    broker's numbers when it gave them, else its own words."""
    from okuro.notify.vocab import gb, gpu_name

    ex = wait.get("explain") or {}
    need = ex.get("need_gb")
    if need is not None and ex.get("gpu") is not None:
        says = f"needs {gb(need)} on {gpu_name(ex['gpu'])}"
        usable = _usable_gb(ex)
        if usable is not None:
            says += f", {gb(usable)} usable"
        return f"{GPU_WAIT_HEAD} — {says}"
    if ex.get("text"):
        return f"{GPU_WAIT_HEAD} — {ex['text']}"
    return GPU_WAIT_HEAD


#: The engine id of the cloud picture route — the image engine the old Studio
#: used (a bridge media provider, today Antigravity). Draw runs there when its
#: state is "Uses your cloud assistant" (Q6, 2026-09-26): no local engine.
CLOUD_DRAW = "cloud:image"
#: The curated style the cloud picture route renders with (the Studio's Photo
#: style carries the cloud choice).
CLOUD_DRAW_STYLE = "photo"

#: The noun each ability adds to this computer — the set-up card's first words.
ABILITY_ADDS = {
    "write": "Adds writing.", "see": "Adds understanding pictures.",
    "draw": "Adds picture making.", "film": "Adds video clips.",
    "speak": "Adds reading aloud.", "listen": "Adds speech to text.",
    "compose": "Adds music making.", "shape": "Adds 3D objects.",
}

#: The longest clip "animate longer" asks for (Film's ``seconds`` knob).
FILM_MAX_SECONDS = 7
#: Draw: a picture SHAPE and how many pictures one run makes. The pixel size
#: is not chosen here — it is the engine's Recipe's size rule (its
#: ``size_rule`` reads the shape), so the user never needs to know a model's
#: sizes.
DRAW_SETTINGS = {"shape": "square", "count": 1}
#: Shape -> its label and the 1-megapixel size the page shows for it (the
#: aspect a Recipe's size rule reads — inference/recipe_graph.SHAPE_ASPECT).
DRAW_SHAPES = {
    "square": ("Square", 1024, 1024),
    "portrait": ("Portrait", 896, 1152),
    "landscape": ("Landscape", 1152, 896),
    "tall": ("Tall", 768, 1344),
    "wide": ("Wide", 1344, 768),
}
#: Pictures per request (recipes.PICTURE_COUNTS, owner 2026-11-03: up to 32).
#: The engine gets at most module_runner.BATCH_MAX per run; more come as
#: further runs.
DRAW_COUNTS = (1, 2, 4, 8, 16, 32)
#: "More of this": at most this many results of one request (owner 2026-11-03)
MORE_MAX = 32
#: Output kinds where several results of one request make sense (owner
#: 2026-11-03: counts for Film and every such kind, not only Draw). Each result
#: is its own Made item; a picture engine batches up to module_runner.BATCH_MAX
#: per run, every other kind runs one at a time.
MULTI_KINDS = ("image", "video", "audio", "3d")


def counts_for(ability: str, module_row: Optional[dict] = None) -> list[int]:
    """How many results one make of this Module may ask for: its own count
    knob's values (Draw's row), else :data:`okuro.ai_models.recipes.
    PICTURE_COUNTS` when it makes a :data:`MULTI_KINDS` output through the
    generic runner (no code runner of okuro's own: Speak, Write, See and
    Listen make one); [] otherwise — a derived picture (one map per
    picture) included."""
    from okuro.ai_models import recipes as R
    from okuro.ai_models.modes import PICTURE_OUTPUTS

    mod = module_row if module_row is not None else (_module_row(ability) or {})
    own = (mod.get("user_params") or {}).get("count") or {}
    if own.get("kind") == "choice" and own.get("values"):
        return sorted({int(v) for v in own["values"]
                       if isinstance(v, (int, float)) and int(v) >= 1})
    if ability in RUNNERS:
        return []
    out = (mod.get("output") or {}).get("type")
    if not out or out in PICTURE_OUTPUTS or R.output_carrier(out) not in MULTI_KINDS:
        return []
    return list(R.PICTURE_COUNTS)


def _counted(n, allowed: list[int]) -> Optional[int]:
    """The largest allowed count not above ``n`` (None: none allowed)."""
    try:
        n = max(1, int(n))
    except (TypeError, ValueError):
        n = 1
    fit = [c for c in allowed if c <= n]
    return max(fit) if fit else (min(allowed) if allowed else None)


#: Listen: Quick = greedy decoding, Best = beam search (fewer wrong words).
LISTEN_SETTINGS = {"quick": {"beam": 1}, "best": {"beam": 5}}

WAITING, RUNNING, DONE, FAILED, CANCELLED = "waiting", "running", "done", "failed", "cancelled"
ACTIVE = (WAITING, RUNNING)


class NotReady(Exception):
    """The ability cannot run now. ``ability`` is its row from the ability map
    (state, label, message) — what the set-up card shows."""

    def __init__(self, ability: dict):
        self.ability = ability
        super().__init__(f"{ability.get('name')} is {ability.get('label')}")


# --- settings, engines, estimates -------------------------------------------

def settings_for(ability: str, quality: str, override: Optional[dict] = None) -> dict:
    """The request settings one run carries — the user's own knobs (Draw's
    shape + count, Listen's beam); never a model setting: those are the
    engine's Recipe's. ``override`` (from a recipe) wins."""
    q = "best" if quality == "best" else "quick"
    if ability == "draw":
        s = dict(DRAW_SETTINGS)
    elif ability == "listen":
        s = dict(LISTEN_SETTINGS[q])
    else:
        s = {}
    s.update({k: v for k, v in (override or {}).items() if v is not None})
    if ability == "draw":
        if s.get("shape") not in DRAW_SHAPES:
            s["shape"] = DRAW_SETTINGS["shape"]
        try:
            n = int(s.get("count") or 1)
        except (TypeError, ValueError):
            n = 1
        s["count"] = max(c for c in DRAW_COUNTS if c <= max(1, n))
    return s


def _load_engine_bundle(engine: str):
    try:
        from okuro.ai_models.bundle import bundles_root, load_bundle

        return load_bundle(bundles_root() / engine)
    except Exception as exc:  # noqa: BLE001 — unreadable = not installed
        log.debug("bundle %s unreadable: %s", engine, exc)
        return None


def check_untested_pin(rec: dict, ability: str, mode: Optional[str] = None) -> None:
    """What a pinned Recipe test run needs when its engine has NOT passed a
    test here (onboarding a new model — the test run is what tests it),
    read from the Recipe's OWN data: the version declares the run's ``mode``
    and has its native artefact for it; a runtime-http Recipe's runtime is
    registered here with a door; a comfy-graph Recipe's components resolve
    to files on disk for THAT mode's graph (R4b's own pre-submit check,
    :func:`okuro.inference.recipe_components.plan_components`) — the files
    on disk are what proves the model is here.

    Not okuro's own kind tables (owner D1 = C, 45d9033d: no code that gates
    or runs a model may depend on capability-keyed okuro keys): a bundle's
    capability is what the pull's modality table guessed, and requiring it
    to be one of the Module's refused 195 of 1,170 produce (model, mode)
    pairs on the 2026-10-24 discovery population — a video model that makes
    sound, a 3-D model making depth, every audio-to-audio and speech model
    (no bundle at all). That the Recipe belongs to this Module and declares
    the mode is checked by ``recipes.resolve_pin`` / ``for_mode``.
    Raises ``ValueError`` naming what is missing. Qualification is not
    touched; the public Make path never reaches this."""
    from okuro.ai_models import recipes as R

    try:
        rec = R.for_mode(rec, mode)
    except R.RecipeError as exc:
        raise ValueError(str(exc)) from exc
    if rec.get("runner") == "runtime-http":
        # the model lives in its RUNTIME (a model service, a llama.cpp / vLLM
        # server): what the test needs is that runtime registered here with
        # a door
        from okuro.inference.runtime_data import door_url

        if not door_url(str(rec.get("runtime") or "")):
            raise ValueError(f"{rec['id']} runs on runtime {rec.get('runtime')!r}, which is "
                             "not registered here with a door — a Recipe test needs it")
        return
    if rec.get("runner") == "comfy-graph":
        from okuro.inference.comfy import run_home
        from okuro.inference.comfy_revisions import RevisionError
        from okuro.inference.recipe_components import ComponentError, plan_components

        try:
            # b5: planned in the home the run will use (a pinned revision's)
            home = run_home(rec.get("runtime_pin") or None)
        except RevisionError:
            return      # an unknown / retired pin: the run refuses it, permanently
        try:
            plan_components(rec, home=home)
        except ComponentError as exc:
            raise ValueError(str(exc)) from exc


def _ability_row(ability: str, amap: dict) -> dict:
    for a in amap.get("abilities") or []:
        if a.get("id") == ability:
            return a
    raise KeyError(ability)


def cloud_draw_available() -> bool:
    """Is the cloud picture engine (the old Studio's) installed and signed in?
    Never for isolated work (okuro.extensions.isolation): it stays on this computer."""
    from okuro.extensions.isolation import active

    if active():
        return False
    try:
        from okuro.bridge import media

        return bool(media.availability(media.IMAGE)["available"])
    except Exception:  # noqa: BLE001 — unknown counts as not available
        return False


def cloud_route(ability: str, row: dict, *, available: Optional[Callable[[], bool]] = None) -> bool:
    """Q6: Draw with no local engine ("Uses your cloud assistant") runs on the
    cloud picture engine — only when that engine is actually usable now."""
    return (ability == "draw" and row.get("state") == "not_here"
            and row.get("reason") == "uses_cloud"
            and (available or cloud_draw_available)())


# --- the pick ladder (model shelf M1, plan 4697741f; owner decisions a53b0c2e,
# 53352c1a, d4d2e134) ----------------------------------------------------------------
#
# Which model runs a make: 1 the pin for this make (the caller's engine) -> 2 the
# owner's favourite for the kind -> 3 okuro's suggestion for the kind -> 4 kind
# unsure: okuro's suggestion for the Module; the cloud picture route stays the
# last resort. A pin and a favourite win whatever Quick / Best says; steps 3 and
# 4 are the ability map's pick for the quality (Quick = fastest measured, Best =
# the strongest, both biased by the owner's thumbs — abilities._quick_best),
# never a benched engine. The bench is per Module, and only a pin runs an
# engine benched for the Module: a favourite benched there is SKIPPED, the
# ladder goes on to okuro's suggestion and the make says "Your favourite <name>
# is benched." (model shelf M1b, owner decision 1c3348c3 (1) — it reverses
# M1's "a benched favourite still wins"). Until ratings per kind exist (M3)
# step 3 reads the overall thumbs, so it names the same engine as step 4; it
# differs once they do. A pinned Recipe run (a test batch, a set row, a tweak, a change) never
# climbs the ladder and the bench never touches it (MakeQueue.submit).

PIN, FAVOURITE, SUGGESTION, MODULE = "pin", "favourite", "suggestion", "module"
#: How the kind of a make is known: the user said it, the guess read it from
#: the words, or neither (the make goes on; "kind: unsure").
KIND_USER, KIND_GUESS, KIND_UNSURE = "user", "guess", "unsure"
#: The plain words of each rule (the make answer's ``pick.says``).
PICK_SAYS = {PIN: "{model} — you picked it for this make.",
             FAVOURITE: "{model} — your favourite for {kind}.",
             SUGGESTION: "{model} — the suggestion for {kind}.",
             MODULE: "{model} — the suggestion for {module}."}
CLOUD_SAYS = "Your cloud assistant makes it."
#: Why the owner's favourite was passed over when it is benched for the Module
#: (``pick.skipped[].why``), and the sentence the make adds to ``pick.says``.
SKIP_BENCHED = "it is benched"
#: Why the ladder passed over a model (``pick.skipped[].why``): the request
#: brings a file it cannot take (the picture-in rule, media/picture_in).
SKIP_FILES = "it can't use the file this make brings"
#: ... or the length the request asks of a range format (Film's seconds) is
#: outside what that model makes (its Recipe's ``settings.format_bounds``).
SKIP_LENGTH = "it can't make the length this make asks for"
FAVOURITE_BENCHED = "Your favourite {model} is benched."
BENCHED_TEXT = ("Every ready model of this ability is on the bench: pick one by hand, or take "
                "one off the bench.")
#: A kind guess at submit waits at most this long, then the make goes on unsure.
GUESS_TIMEOUT_S = 60


class AllBenched(NotReady):
    """The ability is Ready, but the owner benched every Ready engine: okuro
    has no pick of its own (a hand pick still runs)."""

    def __init__(self, ability: dict):
        super().__init__({**ability, "reason": "benched", "message": BENCHED_TEXT})


def _favourite(ability: str, kind: str) -> Optional[str]:
    from okuro.ai_models.model_shelf import favourite

    return favourite(ability, kind)


def pick_engine(ability: str, quality: str, amap: dict, *,
                runnable: tuple = RUNNABLE,
                cloud: Optional[Callable[[], bool]] = None,
                kind: Optional[str] = None,
                favourite: Optional[Callable[[str, str], Optional[str]]] = None,
                fits: Optional[Callable[[str], bool]] = None,
                why_not: Optional[Callable[[str], str]] = None
                ) -> tuple[str, dict]:
    """THE LADDER for a make with no pin: ``(engine, {"rule"[, "skipped"]})``.

    2 ``kind`` given and the owner has a favourite for it that is Ready (or
    being tried) here and NOT benched for this Module -> it (``favourite``).
    3 a kind -> the ability map's pick for ``quality`` (``suggestion``). 4 no
    kind -> the same pick (``module``). A favourite benched for this Module
    (owner decision 1c3348c3: only a pin runs a benched engine) or one that
    cannot run now is passed over and named in ``skipped`` (``why``:
    :data:`SKIP_BENCHED` for the bench). No local engine: the cloud picture
    route (Q6). Raises :class:`NotReady` (the ability row) when it cannot run,
    :class:`AllBenched` when every Ready engine is benched.

    ``fits`` (the picture-in rule): can this model take the file the request
    brings? A favourite or suggestion that cannot is passed over
    (:data:`SKIP_FILES`) for the first Ready, unbenched model that can; none
    can -> the suggestion stays and the make refuses it with the reason
    (:func:`model_files_refusal`). ONE ``fits`` for every per-model rule of a
    request: ``why_not(model)`` names the rule a model failed in
    ``skipped[].why`` (:data:`SKIP_FILES` when not given; the length rule,
    :data:`SKIP_LENGTH`, is the second — :func:`length_refusal`)."""
    row = _ability_row(ability, amap)
    if ability not in runnable:
        raise NotReady(row)
    if row.get("state") != "ready":
        if cloud_route(ability, row, available=cloud):
            return CLOUD_DRAW, {"rule": MODULE}
        raise NotReady(row)
    skipped: list[dict] = []
    if kind:
        fav = (favourite or _favourite)(ability, kind)
        if fav:
            e = _engine_row(row, fav)
            usable = bool(e) and e.get("status") in ("ready", "trial")
            takes = fits is None or fits(fav)
            if usable and not e.get("benched") and takes:
                return fav, {"rule": FAVOURITE}
            skipped.append({"rule": FAVOURITE, "model": fav,
                            "why": SKIP_BENCHED if usable and e.get("benched") else
                            (why_not(fav) if why_not else SKIP_FILES) if usable else
                            "it cannot run here now" if e else
                            "it is not a model of this ability here"})
    engine = row.get("best") if quality == "best" else row.get("quick")
    engine = engine or row.get("quick") or row.get("best")
    engines = (row.get("details") or {}).get("engines") or []
    if not engine:
        if any(e.get("status") == "ready" and e.get("benched") for e in engines):
            raise AllBenched(row)
        raise NotReady(row)
    rule = SUGGESTION if kind else MODULE
    if fits is not None and not fits(engine):
        # the picture-in rule: okuro's pick is a model that takes the file
        order = [row.get("quick"), row.get("best"), *(e.get("id") for e in engines)]
        ready = {e.get("id") for e in engines
                 if e.get("status") == "ready" and not e.get("benched")}
        alt = next((x for x in dict.fromkeys(order) if x and x != engine and x in ready
                    and fits(x)), None)
        if alt:
            skipped.append({"rule": rule, "model": engine,
                            "why": why_not(engine) if why_not else SKIP_FILES})
            engine = alt
    return engine, {"rule": rule, **({"skipped": skipped} if skipped else {})}


def choose_engine(ability: str, quality: str, amap: dict, *,
                  runnable: tuple = RUNNABLE,
                  cloud: Optional[Callable[[], bool]] = None,
                  kind: Optional[str] = None) -> str:
    """The engine the ladder picks (:func:`pick_engine`) — with no kind, the
    engine Quick or Best means for this ability (the ability map's picks,
    never a benched one), or the cloud picture route for a Draw with no
    local engine (Q6).

    Raises :class:`NotReady` with the ability row when it cannot run.
    """
    return pick_engine(ability, quality, amap, runnable=runnable, cloud=cloud, kind=kind)[0]


def shelf_kinds(ability: str) -> list[dict]:
    """The Module's CONFIRMED kinds (``[]``: no kinds, every make unsure)."""
    from okuro.ai_models.model_shelf import confirmed_kinds

    return confirmed_kinds(ability)


def guess_kind(ability: str, engine: Optional[str], words: str, given: Optional[dict],
               kinds: list[dict], *, ask: bool = True) -> dict:
    """The kind of ``words`` among the Module's confirmed ``kinds``:
    ``{"kind", "kind_by", "guess_on"}``. Rides on the translator call the
    run makes anyway: when ``engine``'s live Recipe translates, ITS
    translator is asked now with the kinds (``guess_on`` = ``engine``) — the
    same instruction and words the run sends, so the run reads the remembered
    words and no second call happens when that engine runs. Otherwise one
    short bridge call (:func:`okuro.ai_models.model_shelf.guess_by_bridge`).
    Inside an isolation whose word check has not passed for these words
    (``isolation.words_passed``: the pick preview, before any make) nothing
    is asked — unsure; the make's own guess runs after its check.
    ``ask=False`` (the pick preview's GET, class A11): only a guess already
    REMEMBERED for these words is read — no translator or bridge call,
    nothing stored; none remembered = unsure.
    Never raises and never blocks: anything but a listed kind is unsure."""
    out = {"kind": None, "kind_by": KIND_UNSURE, "guess_on": None}
    if not kinds or not str(words or "").strip() or not engine or engine == CLOUD_DRAW:
        return out
    from okuro.extensions.isolation import words_passed

    if not words_passed():
        return out
    from okuro.inference import recipe_translator as T
    from okuro.inference.prompt_assistant import for_make

    try:
        # the guess reads the words too: it asks whoever writes this Make's prompt
        with for_make():
            rec = graph_recipe(ability, engine)
            if rec is not None and T.has_translator(rec.get("prompt")):
                from okuro.media.module_runner import recipe_of_job

                view = recipe_of_job(ability, engine, None, settings=dict(given or {}),
                                     module_row=_module_row(ability))
                if not ask:
                    known, kind = T.recalled_kind(words, view.get("prompt") or {},
                                                  mode=view.get("served_mode"), kinds=kinds)
                    return {"kind": kind, "kind_by": KIND_GUESS if kind else KIND_UNSURE,
                            "guess_on": engine if known else None}
                from okuro.bridge.local import wait_at_most

                # a guess at submit is worth nothing later: it waits for the
                # writer's GPU grant at most GUESS_TIMEOUT_S (its own choice, the
                # root of the chain), then hangs up and gives the place back
                with wait_at_most(GUESS_TIMEOUT_S):
                    got = T.translate(words, view.get("prompt") or {},
                                      mode=view.get("served_mode"),
                                      recipe=f"{view.get('id')} v{view.get('version')}",
                                      kinds=kinds, timeout=GUESS_TIMEOUT_S)
                kind = got.get("kind")
                return {"kind": kind, "kind_by": KIND_GUESS if kind else KIND_UNSURE,
                        "guess_on": engine}
            from okuro.ai_models.model_shelf import guess_by_bridge, recalled_by_bridge

            kind = guess_by_bridge(words, kinds).get("kind") if ask else recalled_by_bridge(words, kinds)
            return {**out, "kind": kind, "kind_by": KIND_GUESS if kind else KIND_UNSURE}
    except Exception as exc:  # noqa: BLE001 — a guess never blocks a make
        log.warning("kind guess for %s failed, the make goes on unsure: %s", ability, exc)
        return out


def pick_of(amap: dict, ability: str, engine: str, rule: str, *, kind: Optional[str],
            kind_by: str, kinds: Optional[list[dict]] = None,
            skipped: Optional[list] = None) -> dict:
    """What a make says about its model: ``{model, kind, kind_by, rule}`` —
    the run record's ``meta.run.pick`` — plus, for the make answer, the
    model's ``name``, the kind's ``kind_name``, ``says`` (plain words) and
    any favourite passed over (``skipped``). A favourite skipped because it
    is benched for the Module adds :data:`FAVOURITE_BENCHED` to ``says``."""
    try:
        row = _ability_row(ability, amap)
    except KeyError:
        row = {"id": ability}
    e = _engine_row(row, engine) or {}
    name = None if engine == CLOUD_DRAW else _humanize(e.get("name") or engine)
    kname = next((k.get("name") for k in kinds or () if k.get("id") == kind), None)
    says = pick_says(engine, rule, name=name, kind=kname or kind,
                     module=row.get("name") or ability)
    for s in skipped or ():
        if s.get("rule") == FAVOURITE and s.get("why") == SKIP_BENCHED:
            fav = s.get("model")
            says += " " + FAVOURITE_BENCHED.format(
                model=_humanize((_engine_row(row, fav) or {}).get("name") or fav))
    return {"model": engine, "kind": kind, "kind_by": kind_by, "rule": rule,
            "name": name, "kind_name": kname, "says": says,
            **({"skipped": list(skipped)} if skipped else {})}


def _humanize(name: str) -> str:
    """okuro's one model-name humanizer (ai_models.model_names)."""
    from okuro.ai_models.model_names import humanize

    return humanize(name) or name


def _name_of(row: dict) -> str:
    """THE name a listed model row is shown by (model_names.name_of): its own
    name, else its id — humanized, never a raw id."""
    from okuro.ai_models.model_names import name_of

    return name_of(row)


#: the engine statuses a Module's model lists show: Ready, and installed +
#: proven but waiting for room on the graphics card (abilities.E_WAITING)
LISTED = ("ready", "waiting")


def engine_names(row: dict) -> dict[str, str]:
    """THE names of a Module's models, told apart within the Module
    (model_names.names_of over every engine its lists can show, :data:`LISTED`):
    the chips, the waiting ones, the user's own, "its models that can: …" —
    every list names one model the same way and no two the same ("Qwen 3.6
    (35B) · claude opus abliterated" / "Qwen 3.6 (35B) · ud")."""
    from okuro.ai_models.model_names import names_of

    seen: dict[str, dict] = {}
    for e in (row.get("details") or {}).get("engines") or []:
        if e.get("id") and e.get("status") in LISTED:
            seen.setdefault(e["id"], e)               # one model listed once
    return dict(zip(seen, names_of(list(seen.values()))))


def pick_says(engine: Optional[str], rule: Optional[str], *, name: Optional[str],
              kind: Optional[str], module: str) -> Optional[str]:
    """The plain words of a pick's rule (:data:`PICK_SAYS`) — what a make
    answer says and what a Made item says from its ``meta.run.pick`` (model
    chips). The cloud picture route: :data:`CLOUD_SAYS`. None for a rule
    this okuro has no words for."""
    if engine == CLOUD_DRAW:
        return CLOUD_SAYS
    if rule not in PICK_SAYS:
        return None
    return PICK_SAYS[rule].format(model=name, kind=kind or "", module=module)


def engine_name(engine: Optional[str]) -> Optional[str]:
    """The name a model goes by, read where the ability map reads it: its
    bundle's display name, a built-in engine's name, else its id (a model
    served only by its runtime is named by its id there too). None for the
    cloud picture route (it is no model of this computer) — what Made says
    a result was made with, from ``meta.run.pick``."""
    if not engine or engine == CLOUD_DRAW:
        return None
    from okuro.ai_models.model_names import humanize

    b = _load_engine_bundle(engine)
    if b is not None:
        # okuro's one humanizer: "Gemma 4 (12B)", never "gemma-4-12B-it-…-GGUF (Q4_K_M)"
        return humanize(getattr(b, "display_name", None) or engine)
    try:
        from okuro.ai_models.abilities import builtin_engines

        for r in builtin_engines():
            if r.get("id") == engine:
                return _name_of(r)
    except Exception as exc:  # noqa: BLE001 — unknown: the id names it
        log.debug("built-in engines unreadable: %s", exc)
    return humanize(engine)


def is_cloud_route(engine: Optional[str]) -> bool:
    """Is this engine id the cloud picture route (Q6) — no model of this
    computer, named :data:`CLOUD_NAME` wherever a page names it."""
    return engine == CLOUD_DRAW


# --- model chips (owner decisions 672cee4e, 6c6c7dd8; contract of the package) -------
#
# The Make box's chip row lists every READY model of the Module; every active
# chip makes. No chip = okuro picks (the ladder), one chip = a pin, two or
# more = one make per model (MakeQueue.submit_many): the same words and
# settings, ONE seed drawn once (owner decisions 8e360ef3, a6f9ceed), each a
# pin, grouped by model on the line, linked by MakeJob.compare.

#: The cloud picture route's chip (Q6): it is no model of this computer.
CLOUD_NAME = "Cloud assistant"


def price_of(engine: Optional[str]) -> tuple[bool, Optional[str]]:
    """``(paid, price)`` of a model chip. Paid = a route that costs money per
    make: the cloud picture route (:data:`CLOUD_DRAW` — the cloud assistant's
    account pays). ``price`` = the known price as plain words the page shows
    as they are ("$0.04 a picture" — never a bare number), or None ("paid
    route, price unknown"). okuro holds no per-call price of any runtime or
    Recipe (no such field in a RuntimeSpec or a Recipe row), so no price is
    known and no runtime engine is paid here yet."""
    return engine == CLOUD_DRAW, None


#: One model chip, every field (the Make page's ``MakeModel``). The ONE place the
#: chip's shape is written: :func:`models_of` builds every chip from it, and the
#: tests read it from here (2026-11-07: three tests re-typed the shape and went
#: red when ``takes`` joined it on 11-04).
CHIP_FIELDS = ("id", "name", "family", "own", "benched", "paid", "price", "takes")


def models_of(row: dict, *, cloud: bool = False,
              takes: Optional[Callable[[str], list]] = None,
              status: str = "ready") -> list[dict]:
    """The model chips of one Module: every READY engine of its row, the
    benched ones too (out of okuro's own picks, still picked by hand) and
    the user's own; a trial (pre-test) or failed one never. ``cloud``: the
    cloud picture route is what this Module runs now (:func:`cloud_route`) —
    its chip is listed, paid. ``takes(engine)``: the files that model takes
    (the picture-in rule), ``[]`` when not given. ``status="waiting"``: the
    models installed and proven here that wait for room on the graphics card
    (listed, never a pin now: :func:`pin_gate`). Each chip has exactly
    :data:`CHIP_FIELDS`, named by :func:`engine_names` (unique in the Module)."""
    def chip(eid: str, name, family, own: bool, benched: bool) -> dict:
        paid, price = price_of(eid)
        c = {"id": eid, "name": name, "family": family, "own": own, "benched": benched,
             "paid": paid, "price": price, "takes": sorted(takes(eid)) if takes else []}
        return {k: c[k] for k in CHIP_FIELDS}

    names = engine_names(row)
    seen: set = set()
    out = [chip(e["id"], names.get(e["id"]) or _name_of(e), e.get("family"), bool(e.get("own")),
                bool(e.get("benched")))
           for e in (row.get("details") or {}).get("engines") or []
           if e.get("status") == status and e.get("id") not in seen and not seen.add(e.get("id"))]
    if cloud and status == "ready":
        out.append(chip(CLOUD_DRAW, CLOUD_NAME, None, False, False))
    return out


def pin_gate(ability: str, engine: str, row: dict, *, allowed: Optional[tuple] = None,
             pinned: bool = False) -> tuple[Optional[dict], bool]:
    """The gate a model chosen by hand passes — one pin, each model of a make
    with several, each model of a Prompt Set run: ``(its engine row, tested)``.
    It must be a TESTED engine of ``ability`` here (Ready, or a pre-test one
    being tried), never a failed or untested one — or the cloud picture
    route where it is what the Module runs. ``pinned`` (a pinned Recipe
    version runs: a test, a set row, a tweak) lets an untested engine
    through — the caller then checks :func:`check_untested_pin`. ``allowed``
    = the abilities this request may run (None: not checked). Raises
    ``ValueError`` with the reason."""
    e = _engine_row(row, engine)
    tested = bool(e) and e.get("status") in ("ready", "trial")
    if engine == CLOUD_DRAW and not pinned and cloud_route(ability, row):
        tested = True
    if e and e.get("status") == "needs_onboarding" and not pinned:
        # its live Recipe ran a removed builder (owner e56ad13f)
        raise ValueError(run_refusal(ability, engine) or
                         f"{engine!r} needs to be onboarded again")
    if (allowed is not None and ability not in allowed) or (not tested and not pinned):
        raise ValueError(f"{engine!r} is not a tested engine of {ability}")
    return e, tested


def checked_kind(ability: str, kind: Optional[str],
                 kinds: Optional[list[dict]] = None) -> Optional[str]:
    """The user's kind, stripped — it must be an id of the Module's
    CONFIRMED kinds (``ValueError`` names them). None stays None."""
    kind = (str(kind).strip() or None) if kind is not None else None
    if not kind:
        return None
    kinds = shelf_kinds(ability) if kinds is None else kinds
    if kind not in {k["id"] for k in kinds}:
        raise ValueError(f"{kind!r} is not one of the confirmed kinds of {ability}"
                         + (f" ({', '.join(k['id'] for k in kinds)})" if kinds
                            else " (it has none confirmed)"))
    return kind


def pick_for(ability: str, words: str, quality: str, amap: dict, *,
             kind: Optional[str] = None, engine: Optional[str] = None,
             given: Optional[dict] = None, runnable: tuple = RUNNABLE,
             cloud: Optional[Callable[[], bool]] = None,
             fits: Optional[Callable[[str], bool]] = None,
             why_not: Optional[Callable[[str], str]] = None,
             ask: bool = True
             ) -> tuple[str, dict, Optional[str]]:
    """One make's model, with its kind: ``(engine, pick, guess_on)`` — what
    :meth:`MakeQueue.submit` runs and the shelf's pick preview shows, the
    same code. ``engine`` = the pin for this make (step 1); else the ladder
    (:func:`pick_engine`). The kind: ``kind`` (the user's, checked), else
    the guess (:func:`guess_kind` — on the pinned engine's translator, or on
    the translator of okuro's suggestion for the Module, the engine a make
    with no favourite runs on), else unsure. ``guess_on`` = the engine whose
    translator answered, when that engine runs (the run then reads the
    remembered words). ``fits`` / ``why_not``: the per-model rules' test of a
    model and the rule it failed (:func:`pick_engine`). ``ask=False``: the
    kind guess only reads a remembered one (:func:`guess_kind`) — the pick
    preview of words the person did not type."""
    kinds = shelf_kinds(ability)
    kind = checked_kind(ability, kind, kinds)
    guessed = {"kind": kind, "kind_by": KIND_USER if kind else KIND_UNSURE, "guess_on": None}
    if engine is not None:
        if not kind:
            guessed = guess_kind(ability, engine, words, given, kinds, ask=ask)
        return (engine, pick_of(amap, ability, engine, PIN, kind=guessed["kind"],
                                kind_by=guessed["kind_by"], kinds=kinds),
                guessed["guess_on"])
    if not kind and kinds:
        try:
            base = choose_engine(ability, quality, amap, runnable=runnable, cloud=cloud)
        except NotReady:
            base = None             # pick_engine below says why it cannot run
        guessed = guess_kind(ability, base, words, given, kinds, ask=ask)
    engine, how = pick_engine(ability, quality, amap, runnable=runnable, cloud=cloud,
                              kind=guessed["kind"], fits=fits, why_not=why_not)
    pick = pick_of(amap, ability, engine, how["rule"], kind=guessed["kind"],
                   kind_by=guessed["kind_by"], kinds=kinds, skipped=how.get("skipped"))
    return engine, pick, guessed["guess_on"] if guessed["guess_on"] == engine else None


#: The run record's part of a pick (``meta.run.pick``).
PICK_RECORD = ("model", "kind", "kind_by", "rule")


def pick_record(pick: Optional[dict]) -> Optional[dict]:
    return {k: pick.get(k) for k in PICK_RECORD} if pick else None


def _engine_row(ability_row: dict, engine: str) -> Optional[dict]:
    for e in (ability_row.get("details") or {}).get("engines") or []:
        if e.get("id") == engine:
            return e
    return None


#: the newest past results a time is measured from
PAST_MAX = 20


#: (store paths, ability, engine) -> (freshness token, monotonic time, recipes)
_PAST_MEMO: dict = {}
_PAST_MEMO_LOCK = threading.Lock()
#: A remembered history is re-read at the latest after this long (a recipe
#: attached to an EXISTING result adds no row the freshness token sees).
PAST_MEMO_TTL_S = 120.0


def _store_key(store) -> str:
    return str(getattr(store, "_path", None) or getattr(store, "path", None) or id(store))


def _stores_token(stores: list) -> tuple:
    """Each store's newest asset row (O(1)): a new result changes it."""
    out = []
    for s in stores:
        try:
            got = s.fetchall("SELECT MAX(rowid) AS m FROM assets")
            out.append(dict(got[0]).get("m") if got else None)
        except Exception:  # noqa: BLE001 — an unanswering store: no token
            out.append(None)
    return tuple(out)


def _past_walls(ability: str, engine: str, settings: dict, *, db=None) -> list[dict]:
    """Recipes of this computer's past Make results for this ability + engine,
    newest first — read in the running scope's stores (run_results.readable:
    inside an isolation its own results, then okuro's; outside okuro's only),
    so a run made inside an isolation counts there and never outside.

    REMEMBERED per (stores, ability, engine) until a store gains a result
    (its newest row id moves) or :data:`PAST_MEMO_TTL_S` passes. Measured
    2026-11-16 (py-spy): the json_extract scan over every store's assets ran
    on each Make state poll — ~30 % of a core in okuro-orchestrator."""
    try:
        from okuro.ai_models import run_results

        among = run_results.readable(db)
    except Exception as exc:  # noqa: BLE001 — no store: no history
        log.debug("past walls unavailable: %s", exc)
        return []
    key = (tuple(_store_key(x) for x in among), ability, engine)
    token = _stores_token(among)
    now = time.monotonic()
    with _PAST_MEMO_LOCK:
        hit = _PAST_MEMO.get(key)
        if hit is not None and hit[0] == token and now - hit[1] < PAST_MEMO_TTL_S:
            return [dict(r) for r in hit[2]]
    out = _read_past_walls(ability, engine, among)
    with _PAST_MEMO_LOCK:
        if len(_PAST_MEMO) > 512:
            _PAST_MEMO.clear()
        _PAST_MEMO[key] = (token, now, [dict(r) for r in out])
    return out


def _read_past_walls(ability: str, engine: str, among: list) -> list[dict]:
    try:
        from okuro.ai_models import run_results

        rows = run_results.query(
            "SELECT id, meta, created_at FROM assets "
            "WHERE json_extract(meta, '$.recipe.ability') = ? "
            "AND json_extract(meta, '$.recipe.engine') = ? "
            "AND json_extract(meta, '$.recipe.wall_s') IS NOT NULL "
            "ORDER BY created_at DESC LIMIT ?", (ability, engine, PAST_MAX),
            among=among)
    except Exception as exc:  # noqa: BLE001 — no store: no history
        log.debug("past walls unavailable: %s", exc)
        return []
    import json

    rows = sorted(rows, key=lambda r: str(r["created_at"] or ""), reverse=True)[:PAST_MAX]
    out = []
    for r in rows:
        try:
            out.append(json.loads(r["meta"])["recipe"])
        except (TypeError, ValueError, KeyError):
            continue
    return out


#: What a runner announces with ``progress(ENGINE_HANDOFF)`` the moment it
#: hands the work to the engine: the run's start time counts from here.
ENGINE_HANDOFF = "Starting"


def _comfy_runtimes() -> list:
    """The names of every runtime a Make run's ComfyUI work can go to:
    okuro's install's instance on each GPU (:func:`okuro.inference.comfy.
    studio_runtimes`) and each ComfyUI revision's runtimes. Empty = no
    runtime configured (okuro's own spawned instance)."""
    from okuro.inference.comfy import studio_runtimes

    names = [rt["name"] for rt in studio_runtimes()]
    if not names:
        return []
    try:
        from okuro.inference import comfy_revisions

        for row in comfy_revisions.list_revisions():
            names += [rt["name"] for rt in comfy_revisions.runtimes_of(row) if rt.get("door")]
    except Exception as exc:  # noqa: BLE001 — no revisions readable: the install's own
        log.debug("comfy revisions unreadable: %s", exc)
    return names


def _runtime_state() -> dict:
    """The GPU owner's last pass over its runtimes ({} when not fresh)."""
    from okuro.inference.runtimes import read_runtime_state

    return read_runtime_state()


def _http_get_json(url: str) -> dict:
    import json
    import urllib.request

    with urllib.request.urlopen(url, timeout=2) as resp:  # noqa: S310 — loopback
        return json.loads(resp.read() or b"{}")


def _comfy_holding() -> list:
    """The endpoints of okuro's ComfyUI runtimes that may hold a model right
    now — a run goes to any GPU's (comfy.pick_runtime). A runtime instance:
    the GPU owner's state says RUNNING and not UNLOADED (its upstream — never
    the door, which would start it or reset its idle clock). No runtime
    configured: the own spawned instance's row."""
    names = _comfy_runtimes()
    if names:
        rows = {r.get("name"): r for r in (_runtime_state().get("runtimes") or [])}
        return [rows[n]["upstream"] for n in names
                if n in rows and rows[n].get("state") == "running"
                and not rows[n].get("unloaded") and rows[n].get("upstream")]
    from okuro.inference.engine_registry import EngineRegistry

    own = next((r for r in EngineRegistry().list_running() if r.get("model_id") == "comfyui"),
               None)
    return [own["endpoint"]] if (own or {}).get("endpoint") else []


def _comfy_last_job(endpoint: str) -> Optional[str]:
    """The okuro job ComfyUI ran LAST, from ComfyUI's own history (every
    okuro submit names it in ``extra_data.okuro_job``). A runtime restarted
    since has no history: None."""
    hist = _http_get_json(f"{endpoint.rstrip('/')}/history?max_items=1") or {}
    for entry in hist.values():
        prompt = (entry or {}).get("prompt") or []
        extra = prompt[3] if len(prompt) > 3 and isinstance(prompt[3], dict) else {}
        return extra.get("okuro_job")
    return None


#: Who can say an engine is loaded (:func:`load_source`), by where it runs.
SOURCE_ENGINES = "okuro's engines"
SOURCE_COMFYUI = "ComfyUI"
SOURCE_SERVICE = "its model service"
SOURCE_OWN_PROCESS = "the process that makes it"


def _service_of(ability: str, engine: str) -> Optional[str]:
    """The model service (a runtime of the GPU owner) the engine's live Recipe
    runs on — its ``runtime`` when it is not a ComfyUI graph — or None."""
    try:
        from okuro.ai_models import recipes as R

        rec = R.recipe_for(ability, None, engine)
    except Exception as exc:  # noqa: BLE001 — no store: no Recipe
        log.debug("recipe of %s/%s unreadable: %s", ability, engine, exc)
        return None
    runtime = (rec or {}).get("runtime")
    runner = str((rec or {}).get("runner") or "")
    return runtime if runtime and not runner.startswith("comfy") else None


def _registry_models() -> set:
    """Every engine okuro started that serves now, in any process (the
    engine registry: the gateway's llama servers, the Studio's own)."""
    from okuro.inference.engine_registry import EngineRegistry

    return {r.get("model_id") for r in EngineRegistry().list_running()}


def _service_running(name: str) -> bool:
    row = next((r for r in (_runtime_state().get("runtimes") or []) if r.get("name") == name),
               None)
    return bool(row and row.get("state") == "running" and not row.get("unloaded"))


def engine_loaded(ability: str, engine: Optional[str]) -> bool:
    """Is this engine loaded and ready right now (no start time to pay)?

    A RUNTIME says so, whichever runs it — read from the runtimes, never from
    the Module's id:

    * okuro's engine registry: an engine okuro started serves it now (the
      gateway's llama servers — Write, See, any language or vision model);
    * its model service (the live Recipe's ``runtime``, not a ComfyUI graph):
      the GPU owner says that runtime is running and not unloaded;
    * a ComfyUI runtime holding a model ran this engine's job last (ComfyUI's
      own history: a Make run's job is ``comfy:<engine>``).

    An engine that loads inside the process making it (no registry row, no
    runtime) is not loaded for the next make, which may run in another
    process (a Studio run's job). Unknown counts as not loaded."""
    if not engine:
        return False
    try:
        if engine in _registry_models():
            return True
        service = _service_of(ability, engine)
        if service is not None:
            return _service_running(service)
        return any(_comfy_last_job(ep) == f"comfy:{engine}" for ep in _comfy_holding())
    except Exception as exc:  # noqa: BLE001 — unknown counts as not loaded
        log.debug("engine_loaded(%s) unknown: %s", engine, exc)
        return False


def load_source(ability: str, engine: str, *, kind: Optional[str] = None) -> str:
    """Who can say whether ``engine`` is loaded (:func:`engine_loaded`), by
    where it runs: its model service, ComfyUI (a graph Recipe), okuro's
    engines (a model okuro serves itself: ``kind`` "bundle" on the ability
    map), else the process that makes it (it loads there; never counted as
    loaded)."""
    try:
        from okuro.ai_models import recipes as R

        rec = R.recipe_for(ability, None, engine)
    except Exception:  # noqa: BLE001 — no store: no Recipe
        rec = None
    if rec is not None:
        if str(rec.get("runner") or "").startswith("comfy"):
            return SOURCE_COMFYUI
        if rec.get("runtime"):
            return SOURCE_SERVICE
    return SOURCE_ENGINES if kind == "bundle" else SOURCE_OWN_PROCESS


def start_estimate(ability: str, engine: str, *, past: Optional[Callable[..., list]] = None,
                   loaded: Optional[Callable[[str, Optional[str]], bool]] = None) -> Optional[dict]:
    """Seconds to START this engine when it is not loaded, or None.

    MEASURED only: the median ``start_s`` of this computer's past Make runs of
    this engine that started cold. Loaded now, or never measured cold -> None.
    """
    if (loaded or engine_loaded)(ability, engine):
        return None
    return load_estimate(ability, engine, past=past)


def load_estimate(ability: str, engine: str, *,
                  past: Optional[Callable[..., list]] = None) -> Optional[dict]:
    """MEASURED seconds to load this engine: the median ``start_s`` of this
    computer's past Make runs of it that started cold (a run's timings —
    :func:`timings_of`, kept in ``meta.recipe`` and ``meta.run.timings``
    alike; a cache-served run never counts). Never measured -> None."""
    recipes = (past or _past_walls)(ability, engine, {})
    starts = [float(r["start_s"]) for r in recipes
              if r.get("cold") and r.get("start_s") and not r.get("served")]
    if not starts:
        return None
    return {"seconds": round(statistics.median(starts), 1), "basis": "past", "n": len(starts)}


def load_times(ability: str, engines: list[str], *,
               past: Optional[Callable[..., list]] = None,
               loaded: Optional[Callable[[str, Optional[str]], bool]] = None
               ) -> list[Optional[dict]]:
    """ONE model load per engine of a make with several models, in the
    order they run (one GPU, one after another — the make-runtime rule "one
    model load per batch"): :func:`load_estimate` for each; the FIRST costs
    none when it is loaded right now (``basis`` "loaded"), and the cloud
    picture route loads nothing here. None = never measured."""
    return [load_for(ability, engine, may_be_loaded=i == 0, past=past, loaded=loaded)
            for i, engine in enumerate(engines)]


def load_for(ability: str, engine: str, *, may_be_loaded: bool = True,
             past: Optional[Callable[..., list]] = None,
             loaded: Optional[Callable[[str, Optional[str]], bool]] = None) -> Optional[dict]:
    """THE load rule — the model load a make on ``engine`` pays if it starts
    now: the cloud picture route loads nothing here (``{"seconds": 0.0,
    "basis": "cloud"}``); an engine loaded right now costs none (``basis``
    "loaded" — asked only when it ``may_be_loaded``: a model after another one
    on the same GPU is not); else its MEASURED load (:func:`load_estimate`,
    ``basis`` "past"). None = never measured here: the first use may take
    longer. :func:`load_times` and a Studio run's estimate both ask this."""
    if engine == CLOUD_DRAW:
        return {"seconds": 0.0, "basis": "cloud"}
    if may_be_loaded and (loaded or engine_loaded)(ability, engine):
        return {"seconds": 0.0, "basis": "loaded"}
    return load_estimate(ability, engine, past=past)


def model_name(row: dict, engine: str) -> Optional[str]:
    """A model's name on its ability row — the chip's (:data:`CLOUD_NAME`
    for the cloud picture route)."""
    if engine == CLOUD_DRAW:
        return CLOUD_NAME
    return _name_of(_engine_row(row, engine) or {"id": engine})


#: what a model's estimate says when its load was never measured (counted as 0)
LOAD_UNKNOWN = "load time unknown"


def counted(n: int, noun: str) -> str:
    """A count in plain words: "1 run", "2 runs" (the nouns these estimates
    say take an s)."""
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def models_basis(n: int) -> str:
    """How the time of a make on ``n`` models adds up, in plain words."""
    if n == 1:
        return "1 model with one model load"
    return f"{counted(n, 'model')} one after another, each with one model load"


def model_basis(est: Optional[dict], load: Optional[dict]) -> str:
    """One model's estimate basis in plain words: where its time comes from,
    and :data:`LOAD_UNKNOWN` when its load was never measured."""
    if not est or est.get("seconds") is None:
        said = "time unknown — never measured here"
    elif est.get("basis") == "test":
        said = "from this model's own test"
    elif est.get("n"):
        said = f"from your last {counted(int(est['n']), 'run')} of this model"
    else:
        said = "from this model's measured speed"
    if load is None:
        said += f"; {LOAD_UNKNOWN}"
    elif load.get("basis") == "loaded":
        said += "; loaded now"
    return said


def estimate_many(ability: str, quality: str, engines: list[str], *, amap: dict,
                  settings: Optional[dict] = None, words: str = "",
                  past: Optional[Callable[..., list]] = None,
                  loaded: Optional[Callable[[str, Optional[str]], bool]] = None) -> dict:
    """Seconds a make with several models takes on THIS computer:
    ``{"seconds", "basis", "per_model": [{model, name, seconds, basis, load_s,
    price}]}``. Each model's own measured time (:func:`estimate`) WITHOUT its
    load, and its load apart (:func:`load_times`); its ``basis`` in plain
    words (:func:`model_basis`). ``seconds`` = the sum of time + load, one
    after another on one GPU — a load never measured counts as 0 (that
    model's basis says :data:`LOAD_UNKNOWN`, the total's names it); None when
    any model's time is unknown (``basis`` names which) — never invented."""
    past = past or _past_walls
    try:
        row = _ability_row(ability, amap)
    except KeyError:
        row = {"id": ability}
    loads = load_times(ability, list(engines), past=past, loaded=loaded)
    per = []
    for engine, load in zip(engines, loads):
        est = estimate(ability, quality, amap=amap, settings=settings, words=words, past=past,
                       engine=engine)
        per.append({"model": engine, "name": model_name(row, engine),
                    "seconds": est["seconds"] if est else None,
                    "basis": model_basis(est, load),
                    "load_s": load["seconds"] if load else None,
                    "price": price_of(engine)[1]})
    unknown = [p["name"] or p["model"] for p in per if p["seconds"] is None]
    if unknown:
        return {"seconds": None, "per_model": per,
                "basis": f"time unknown for {', '.join(unknown)} — never measured here"}
    no_load = [p["name"] or p["model"] for p in per if p["load_s"] is None]
    seconds = round(sum(p["seconds"] for p in per) + sum(p["load_s"] or 0.0 for p in per), 1)
    basis = models_basis(len(per))
    if no_load:
        basis += f" — the load of {', '.join(no_load)} was never measured and is not counted"
    return {"seconds": seconds, "basis": basis, "per_model": per}


def _quality(value) -> str:
    """A request's / a past run's quality as Make reads it: Best, else Quick
    (:func:`settings_for` — a run without one was made at Quick)."""
    return "best" if value == "best" else "quick"


def estimate_engine(ability: str, quality: str, amap: dict) -> str:
    """The engine :func:`estimate` times when none is pinned: the one a make
    at ``quality`` runs on, for every Module that makes (the seed runners,
    the ones that need a file, every data Module). Raises :class:`NotReady`
    / KeyError as :func:`choose_engine`."""
    return choose_engine(ability, quality, amap,
                         runnable=RUNNABLE + tuple(NEEDS) + tuple(data_modules()))


def estimate(ability: str, quality: str, *, amap: dict, settings: Optional[dict] = None,
             words: str = "", past: Optional[Callable[..., list]] = None,
             engine: Optional[str] = None) -> Optional[dict]:
    """Seconds a run will take on THIS computer, from measured speed only.

    Source: the median wall time of this computer's past results with the
    same engine, quality and request knobs (``basis="past"``); Listen also
    reads its engine's measured real-time factor. Anything else — a tiny
    proof render, a guess — gives None: the page then says nothing rather
    than invent a time. ``engine`` = a pinned engine (one of
    the user's own) instead of the one Quick / Best means.
    """
    try:
        engine = engine or estimate_engine(ability, quality, amap)
        row = _ability_row(ability, amap)
    except (NotReady, KeyError):
        return None
    s = settings_for(ability, quality, settings)
    e = _engine_row(row, engine) or {}
    speed = e.get("speed") or {}
    if ability == "listen":
        return _listen_estimate(engine, s, speed, past or _past_walls)
    past = past or _past_walls
    recipes = past(ability, engine, s)
    # the request's own knobs: a produce engine's model settings (size,
    # steps …) are its Recipe's, never Make's (Onboarding v2 P5)
    keys = {"draw": ("shape", "count"), "film": ("seconds",), "compose": ("seconds",)}
    # A recipe from before pictures had a count made one picture.
    norm = {"count": 1}
    match = keys.get(ability, ())
    times = 1
    if ability != "draw":
        # several results of another kind run one at a time: one result's
        # measured time, that many times (past runs of one result only)
        try:
            times = max(1, int(s.get("count") or 1))
        except (TypeError, ValueError):
            times = 1
        s = {**s, "count": 1}
        match = (*match, "count")
    # a result the runtime served from its cache did no work: never a speed.
    # Quality picks the Recipe's settings (steps, CFG …), so a past run counts
    # only at the SAME quality — measured 2026-11-05: LongCat Best (50 steps,
    # 2 CFG passes) was timed from Quick runs (16 steps) and never finished.
    q = _quality(quality)
    same = [r for r in recipes if not r.get("served")
            and _quality(r.get("quality")) == q
            and all({**norm, **(r.get("settings") or {})}.get(k) == s.get(k)
                    for k in match)]
    if not same:
        return None
    if ability in ("speak", "write"):
        # Time grows with the words: seconds per character, measured.
        rates = [(r.get("run_s") or r["wall_s"]) / max(1, len(r.get("words") or ""))
                 for r in same if r.get("wall_s")]
        if not rates or not words:
            return None
        return {"seconds": round(statistics.median(rates) * len(words) * times, 1),
                "basis": "past", "n": len(rates)}
    # The work itself: a past run's start time is counted apart (start_estimate).
    walls = [float(r.get("run_s") or r["wall_s"]) for r in same if r.get("wall_s")]
    if not walls:
        return None
    return {"seconds": round(statistics.median(walls) * times, 1), "basis": "past",
            "n": len(walls)}


def measured_run_s(job) -> Optional[float]:
    """MEASURED seconds a run of this job's shape took on this computer
    (:func:`estimate` — the engine's test or past runs, never a guess), or
    None. It informs the ComfyUI execution budget and can only RAISE it:
    comfy.execution_budget takes the larger of this and the graph's own
    estimate."""
    try:
        from okuro.ai_models.abilities import ability_map

        est = estimate(job.ability, job.quality, amap=ability_map(),
                       settings=job.settings, words=job.words or "", engine=job.engine)
    except Exception as exc:  # noqa: BLE001 — unknown: the graph estimate decides
        log.debug("measured run time unknown: %s", exc)
        return None
    return float(est["seconds"]) if est and est.get("seconds") else None


def _made_text(asset_id: Optional[str]) -> str:
    """A text result's words (what Made shows of it) — a chain step that hands words on."""
    if not asset_id:
        return ""
    try:
        from okuro.media.made import get_made

        return str((get_made(str(asset_id)) or {}).get("text") or "").strip()
    except Exception:  # noqa: BLE001 — unreadable: the request's own words stay
        return ""


def _said_media(media: Optional[str]) -> str:
    from okuro.media.studio_plan import _said

    return _said(media)


def input_title(asset_id: Optional[str]) -> str:
    """The name a dropped file came with ("meeting-2026-09-29.m4a" -> "meeting
    2026 09 29"), for a request made from the file alone."""
    try:
        from okuro.assets import store

        row = store.get_asset(asset_id) if asset_id else None
        title = (row or {}).get("title") or ""
    except Exception:  # noqa: BLE001
        title = ""
    import re

    stem = re.sub(r"\.[A-Za-z0-9]{2,4}$", "", title)
    return re.sub(r"[_\-]+", " ", stem).strip() or "your file"


def input_seconds(asset_id: Optional[str]) -> Optional[float]:
    """How long a dropped sound / video file plays (its container says), or None."""
    if not asset_id:
        return None
    try:
        from okuro.assets import store

        row = store.get_asset(asset_id) or {}
        meta = row.get("meta") or {}
        if meta.get("duration"):
            return float(meta["duration"])
        path = store.resolve_file(row) if row else None
        if path is None:
            return None
        import av

        with av.open(str(path)) as c:
            if c.duration:
                return round(c.duration / 1_000_000, 1)
    except Exception as exc:  # noqa: BLE001 — unknown length: no estimate
        log.debug("input length unknown: %s", exc)
    return None


def _listen_estimate(engine: str, s: dict, speed: dict, past) -> Optional[dict]:
    """Seconds to write down a file: its length x a MEASURED real-time factor —
    this computer's past files at this setting, else the engine's own test."""
    length = input_seconds(s.get("audio"))
    if not length:
        return None
    rates = [float(r.get("run_s") or r["wall_s"]) / float(r["settings"]["duration_s"])
             for r in past("listen", engine, s)
             if r.get("wall_s") and (r.get("settings") or {}).get("duration_s")
             and (r.get("settings") or {}).get("beam") == s.get("beam")]
    if rates:
        return {"seconds": round(statistics.median(rates) * length, 1), "basis": "past",
                "n": len(rates)}
    if speed.get("metric") == "real_time_factor" and speed.get("value"):
        return {"seconds": round(float(speed["value"]) * length, 1), "basis": "test"}
    return None


# --- jobs -------------------------------------------------------------------

def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


#: An entry point that knows better than the call's own identity binds who
#: asks (the web API: the browser or program behind the request) — a callable,
#: resolved only when a make is actually created.
current_origin: "ContextVar[Optional[Callable[[], Optional[dict]]]]" = ContextVar(
    "okuro_make_origin", default=None)
#: programs that are a person at a page (a browser; the LAN reverse proxy)
_PAGE_PROGRAMS = ("chrome", "chromium", "firefox", "safari", "okuro-dashboard", "caddy")


def origin_of_process(caller: Optional[dict]) -> dict:
    """A process identity (``door_caller.starter_of`` / ``who_is``) as a make's
    origin: a background job, a task agent, an AI CLI session, a browser — else
    the program."""
    c = caller or {}
    if c.get("job"):
        return {"by": "job", "job": c["job"]}
    if c.get("task"):
        return {"by": "task", "task": c["task"]}
    if c.get("agent") and c.get("agent_session"):
        return {"by": "agent", "agent": c["agent"], "agent_session": c["agent_session"]}
    program = str(c.get("program") or "")
    if any(program.lower().startswith(p) for p in _PAGE_PROGRAMS):
        return {"by": "page"}
    return {"by": "program", "unit": c.get("unit"), "program": program or None}


def origin_now() -> dict:
    """WHO asks for a make now, from the call's own identity — never from its
    words. First match: an entry point's binding (:data:`current_origin`) ·
    dispatched work (the task an orchestrator agent works on) · okuro's chat
    panel (an inline session) · an AI CLI session behind the relay · the
    process itself (a background job's unit, a task agent's scope, its CLI
    session variables, else its program). Never raises."""
    bound = current_origin.get()
    if bound is not None:
        try:
            got = bound()
            if got:
                return dict(got)
        except Exception:  # noqa: BLE001 — a binding that fails says less, never refuses a make
            log.debug("make origin binding failed", exc_info=True)
    try:
        from okuro.sense import session_state as S
        from okuro.sense.work_identity import resolve_agent_provider, resolve_work_identity

        wi = resolve_work_identity()
        if wi is not None and wi.task_id:
            return {"by": "task", "task": wi.task_id, "subtask": wi.subtask_id}
        key = S.current_session_id.get() or ""
        if key.startswith(S.INLINE_KEY_PREFIX):
            return {"by": "chat", "session": key[len(S.INLINE_KEY_PREFIX):]}
        if S.relay_base_session.get():
            provider = resolve_agent_provider() or S.get_session_state().get("provider")
            return {"by": "agent", "agent": provider if provider not in (None, "", "unknown") else None,
                    "agent_session": S.client_session_id()}
    except Exception:  # noqa: BLE001
        log.debug("make origin: call identity unreadable", exc_info=True)
    try:
        from okuro.inference.door_caller import starter_of

        return origin_of_process(starter_of(os.getpid()))
    except Exception:  # noqa: BLE001
        return {"by": "program", "unit": None, "program": None}


@dataclass
class MakeJob:
    id: str
    ability: str
    words: str
    quality: str
    settings: dict
    seed: Optional[int] = None
    engine: Optional[str] = None
    state: str = WAITING
    message: str = "Waiting in line"
    pct: Optional[int] = None
    created_at: str = field(default_factory=_now)
    #: EVER TAKEN (owner/lead 2026-11-24): when the queue first started work
    #: for this job — a worker took it (:meth:`MakeQueue._take`) or its prompt
    #: was written ahead (:meth:`MakeQueue._write_ahead`); persisted before
    #: any work and never cleared. None = provably nothing of it ran, so a
    #: batch that takes it back may drop its record (:meth:`MakeQueue.take_back`)
    taken_at: Optional[str] = None
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    wall_s: Optional[float] = None
    asset_ids: list[str] = field(default_factory=list)
    error: Optional[str] = None
    from_asset: Optional[str] = None
    mode: str = "new"
    #: seconds from the engine HAND-OFF (:data:`ENGINE_HANDOFF`; the run's
    #: start when a runner announces none) until the engine was working (the
    #: first sampling step / first token) — the MEASURED start time
    start_s: Optional[float] = None
    #: seconds before the hand-off: the prompt step (the Recipe's translator),
    #: the request's inputs — None when the runner announces no hand-off
    prep_s: Optional[float] = None
    #: the run loaded its model: the RUNTIME's answer when the runner has one
    #: (ComfyUI: a model-file loader executed), else okuro's prediction at start
    cold: Optional[bool] = None
    #: "cache" = the runtime served the whole result from its cache (no work);
    #: "made" = the identical request's EXISTING Made item was returned and
    #: nothing new was stored (never decided from a runner's cache)
    served: Optional[str] = None
    #: the runtime that ran it (``gpu.runtimes`` name, e.g. a ComfyUI) — so
    #: the GPU page can say how long this kind of item takes on WHICH card
    ran_on: Optional[str] = None
    #: how many results the engine run being made NOW makes (a count make's
    #: batch, module_runner) — the bar's squares of those say producing; None
    #: when no engine run is under way
    making: Optional[int] = None
    #: a ComfyUI run's two MEASURED parts (inference/comfy.GraphProgress): its
    #: sampling passes and its decode + save, in seconds — the next run of
    #: this shape moves its bar through the decode by them (:func:`finish_of`)
    sample_s: Optional[float] = None
    finish_s: Optional[float] = None
    _cancel: threading.Event = field(default_factory=threading.Event, repr=False)
    #: set by the queue that runs it: called with every result kept so far as
    #: each engine run returns (owner 2026-11-17: each picture shows as it is
    #: made, not when the whole count is) — :meth:`MakeQueue._kept`
    _on_kept: Optional[Callable[[list], None]] = field(default=None, repr=False, compare=False)
    #: what the run executed (Recipe id/version, the submitted graph's
    #: values) — becomes meta.run on every result (okuro-produce R3)
    _run_meta: Optional[dict] = field(default=None, repr=False)
    #: Draw: a pixel size the REQUEST pinned (Make again of an older item);
    #: otherwise the Draw Recipe's size rule turns the shape into pixels
    #: a Recipe VERSION this run must use instead of the live one —
    #: {"id": "<module>/<model_ref>", "version": N}. Set only by the owner /
    #: orchestrator path (better.compare with recipe_versions, R5); the public
    #: Make API has no field for it. Persisted, so a resumed run keeps it.
    recipe_pin: Optional[dict] = None
    #: levers W1-runs: {lever_id: value} — the ONLY model settings Make may
    #: send; validated against the pinned Recipe version's levers at submit
    #: (which pins the version) and laid over it when the runner reads it
    lever_values: Optional[dict] = None
    #: camera v1 (okuro-produce camera slice, design report 17394c70): the shot
    #: or move the person set, validated at submit (inference/camera.validate).
    #: A FIELD beside the words, never ``settings`` and never words: the Recipe's
    #: own ``camera`` block turns it into clauses, the translator is told them
    #: as binding, a lint checks the sent text. None = nothing set = a request
    #: exactly as before.
    camera: Optional[dict] = None
    #: a same-seed tweak re-run: the Made result it re-runs, the owner's words
    #: for the change (W4 translator), and the group every tweak of one
    #: original shares (= the original's id) — the compare lightbox groups by it
    tweak_of: Optional[str] = None
    tweak_words: Optional[str] = None
    #: scheduled work's GPU priority ("quiet" for a Studio Run tonight, owner
    #: 2026-11-24); None = the owner at the keyboard (interactive)
    priority: Optional[str] = None
    tweak_group: Optional[str] = None
    #: "Change it" (owner decision C): the owner's notes on the result this run
    #: changes, oldest first — the Recipe's translator works them into the
    #: words (recipe_translator.prompt_step); kept in meta.recipe, so "More like
    #: this" of a changed result keeps the change
    changes: Optional[list] = None
    #: package B (owner decision 1d8e7d64): the words the model got for the
    #: result this run changes — the description the notes edit
    #: (recipe_translator.base_of; the result is ``tweak_of``) — or None with
    #: ``base_why``; only with ``changes``
    base: Optional[str] = None
    base_why: Optional[str] = None
    #: a failure a retry meets again (a refusal before any run, a licence
    #: block) is "permanent" (jobs/failure.py); None = may pass on a retry
    error_class: Optional[str] = None
    #: Prompt Sets P3: the row of a Prompt Set run this job makes —
    #: {"run", "row", "values"} — recorded as meta.run.set. Never in
    #: ``settings``: Make again copies those (recipe_from_asset), and a result
    #: made again belongs to no run
    set_row: Optional[dict] = None
    #: model shelf M1: the kind the USER chose for this make (a kind id of the
    #: Module's confirmed list) — a field, never ``settings``
    kind: Optional[str] = None
    #: model shelf M1: which model runs and why — {model, kind, kind_by, rule,
    #: name, kind_name, says[, skipped]} (:func:`pick_of`); its first four keys
    #: are ``meta.run.pick``. None for a test batch's run (not a make)
    pick: Optional[dict] = None
    #: the engine whose translator answered the kind guess at submit: the run
    #: on that engine asks with the same kinds, so its words come from the memo
    guess_on: Optional[str] = None
    #: model chips: one make of several models — {"group", "index", "total"}
    #: (:meth:`MakeQueue.submit_many`), recorded as meta.run.compare. Never in
    #: ``settings``: Make again copies those (recipe_from_asset), and a result
    #: made again belongs to no compare
    compare: Optional[dict] = None
    #: model shelf M5: what this run changed about the result it comes from —
    #: {"way": "remake" | "extend", "format": {param: {"from", "to"}}[, "size",
    #: "module"]} (:func:`remake_from_asset` / :func:`extend_from_asset`),
    #: recorded as meta.run.changes. A field, never ``settings``
    run_changes: Optional[dict] = None
    #: a GPU wait (owner 2026-11-03): the job is WAITING again, not failed —
    #: {"since", "tries", "says", "gpu", "need_gb", "usable_gb"}; None once it
    #: never waited. ``retry_at`` (epoch seconds): not taken before then
    gpu_wait: Optional[dict] = None
    retry_at: Optional[float] = None
    #: the typed cause of a permanent failure, when Make can name one
    #: (:func:`failure_cause`) — a licence is fixed outside the request
    error_cause: Optional[str] = None
    #: the ONE machine-readable reason of a failure (inference/wait_reason:
    #: timeout, start_failed, never_fits, …; None = a plain failure). A GPU
    #: wait is never a failure — the job waits — so a FAILED job never
    #: carries a wait code, and nothing re-queues it as one (slotline step 2b)
    error_reason: Optional[str] = None
    #: Retry (owner 2026-11-03): ``retry_of`` = the FIRST job of the request
    #: this job tries again (a retry of a retry names the same one — the
    #: running list keeps one bar), ``retried_by`` = the job that tried this
    #: failed one again
    retry_of: Optional[str] = None
    retried_by: Optional[str] = None
    #: WHO asked for this make (:func:`origin_now`, stamped once when it is
    #: made — owner 2026-11-06: "I don't see who started it"): {"by": page |
    #: chat | agent | task | job | program, …}. Read by the GPU page.
    origin: Optional[dict] = None
    #: A make okuro asked for its OWN use (D10 = B: a reading's step) —
    #: ``{for, from, way}``; its results are marked derived as they are stored
    #: (assets/store.deriving) and never show as the user's work.
    derived: Optional[dict] = None
    #: draw-first (owner 2026-11-19): the steps this job runs BEFORE its own
    #: Module, because no mode of it runs what the request brought (chain_plan)
    #: — ``{start, port, name, makes, says, steps: [{module, name, port, from, to,
    #: asset?, engine?}]}``; a step that made its item keeps it (a GPU wait
    #: runs the rest only). Its items are the user's (Made), not derived.
    chain: Optional[dict] = None
    #: "More of this" with a count (owner 2026-11-03): {"group", "index",
    #: "total"} — this result's take; its own prompt from the same words (the
    #: translator gets the take's place: recipe_translator.VARIANT). A field,
    #: never ``settings``
    variant: Optional[dict] = None
    #: Make views (media/views): this job is ONE view of a set — {"set", "index",
    #: "total", "side", "height", "mechanism"} (recorded as meta.run.views) plus the
    #: plan the set's later steps read ("sides", "of", "cast", "refs", "made").
    #: A field, never ``settings``: Make again copies those, and a result made
    #: again belongs to no set
    views: Optional[dict] = None
    #: research before writing (owner 2026-11-03): the request's choice —
    #: {"terms", "search", "deepen"} (research.choice_of; the terms stand in
    #: the words) or {"off": True}; None = okuro decides (the term finder;
    #: normal mode searches new terms, an isolation only reuses)
    research: Optional[dict] = None
    #: the server's translate-preview ticket this make's request still matches
    #: (media/translate_preview.accepted, loaded from the scope's store by the
    #: id the request brought) — its run sends the previewed words and reuses
    #: the preview's research rounds
    preview: Optional[dict] = None
    #: Pause (owner 2026-11-04): a waiting job the owner paused is not taken
    #: until Resume — kept in the store, so it survives a restart; a running
    #: one finishes
    paused: bool = False
    #: "Remove from list" (owner 2026-11-04): a finished job's bar is gone
    #: from Make's running list for good; its results in Made stay
    removed: bool = False
    #: the prompt step this job already wrote ({"key", "step"}): a run asked
    #: again (a GPU wait) sends the same words, never translates again
    _written: Optional[dict] = field(default=None, repr=False)
    #: its prompt is being written ahead (its take's group): not taken yet
    _held: bool = field(default=False, repr=False)
    #: its prompt step ahead, as the bar shows it: "writing" (its unit is being
    #: written and checked now), "written" (passed) — None = not reached yet
    _prompt: Optional[str] = field(default=None, repr=False)
    #: paused between the takes of a count (module_runner): how many results
    #: are still to make, and the seed the next take starts from
    _left: int = field(default=0, repr=False)
    _next_seed: Optional[int] = field(default=None, repr=False)
    #: set by the queue that runs it: has a cancel landed in the STORE (from
    #: another process: the page, a task stop)? (:meth:`cancelled`)
    _cancel_probe: Optional[Callable[..., bool]] = field(default=None, repr=False, compare=False)

    def cancelled(self, *, at_once: bool = False) -> bool:
        """Cancelled — here (``_cancel``) or in the store by another process
        (slotline step 2b, p0 S4-17: a cancel acted on a store copy and the
        live job ran on). The store answer sets ``_cancel``, so every other
        check of this job sees it too. The store is read at most every
        :data:`CANCEL_PROBE_S` (a poll loop asks every second) — ``at_once``
        reads it now (the run's end decides its state on it)."""
        if self._cancel.is_set():
            return True
        probe = self._cancel_probe
        if probe is not None:
            try:
                if probe(at_once=at_once):
                    self._cancel.set()
                    return True
            except Exception:  # noqa: BLE001 — an unreadable store cancels nothing
                return False
        return False

    def withdrawn(self) -> bool:
        """Pause (owner, todo fb0f0ad7, measured 2026-11-17 12:28→12:36): a
        shot that has NOT reached its runtime gives its GPU turn back — its
        engine run asks this while it waits (comfy ``should_withdraw``) and
        never after the work is on the runtime, which finishes as before."""
        return bool(self.paused)

    def to_dict(self, *, ahead: int = 0) -> dict:
        return {
            "id": self.id, "ability": self.ability, "words": self.words,
            "quality": self.quality, "settings": self.settings, "state": self.state,
            "message": self.message, "pct": self.pct, "ahead": ahead,
            "created_at": self.created_at, "started_at": self.started_at,
            "finished_at": self.finished_at, "wall_s": self.wall_s,
            "asset_ids": list(self.asset_ids), "error": self.error,
            "from_asset": self.from_asset, "mode": self.mode,
            "lever_values": self.lever_values, "tweak_of": self.tweak_of,
            **({"camera": dict(self.camera)} if self.camera else {}),
            "tweak_group": self.tweak_group, "error_class": self.error_class,
            "served": self.served, "changes": self.changes,
            # model shelf M1: the model that runs and why (owner decision a53b0c2e)
            "pick": dict(self.pick) if self.pick else None,
            # model chips: this make's place in a make of several models
            "compare": dict(self.compare) if self.compare else None,
            # model shelf M5: what a re-make / an extend changed (meta.run.changes)
            "run_changes": dict(self.run_changes) if self.run_changes else None,
            # a GPU wait: waiting again, not failed (owner 2026-11-03)
            "gpu_wait": dict(self.gpu_wait) if self.gpu_wait and self.state == WAITING else None,
            "error_cause": self.error_cause,
            "retry_of": self.retry_of, "retried_by": self.retried_by,
            "retry": retry_offer(self),
            # "More of this" with a count: its take, and its own prompt step
            "variant": dict(self.variant) if self.variant else None,
            # Make views: this job's view of its set, with the set's plan (media/views)
            "views": _views_record(self.views, plan=True),
            "research": dict(self.research) if self.research else None,
            # the owner's controls (owner 2026-11-04): held in line; gone from the list
            "paused": bool(self.paused) and self.state in ACTIVE,
            "removed": bool(self.removed),
            "prompt": self.prompt_state(),
            # what the model gets, once the run's prompt step made it — None
            # before, or when it gets the words as typed (Made's model_words)
            "model_words": self.model_words(),
            # a count make: how many results its engine run makes now
            "making": self.making if self.state == RUNNING else None,
            # draw-first: what it makes first, and what each step made
            "chain": chain_view(self.chain),
        }

    def prompt_state(self) -> Optional[str]:
        """Its prompt step as the bar shows it: "refused" (the check refused
        it before it was made), "writing" / "written" / "checking" / "passed"
        (written ahead — media/prompts_ahead; "passed" = written and checked,
        inside an isolation), "written" once its own run wrote it, else None."""
        from okuro.media.prompts_ahead import refused_ahead

        if self.state == FAILED and refused_ahead(self.error):
            return "refused"
        return self._prompt or ("written" if self._written else None)

    def model_words(self) -> Optional[str]:
        """The words the model gets for this run (its prompt step's ``sent``,
        the same reading as a Made item's ``model_words``), once the step ran;
        None before it, or when the model gets the words exactly as typed."""
        step = (self._run_meta or {}).get("prompt")
        if not isinstance(step, dict):
            return None
        from okuro.media.made import _model_words

        return _model_words({"run": {"prompt": step}}, self.words)[0]


Runner = Callable[[MakeJob, Callable[[str, Optional[int]], None]], list[str]]


# --- jobs survive a restart (restart-clean, 2026-09-30) --------------------------
#
# Measured: every auto-deploy restart aborted the Make/chat ability jobs of the
# restarted process ("Could not finish this one" on a See run). Two parts:
#
# * PERSISTED — every job is written to ``make_jobs`` (okuro.db) with its OWNER
#   process (pid + start time). A job whose owner is provably gone while it was
#   waiting or running is claimed by the next living queue (the orchestrator
#   checks at start and every 30 s) and RE-RUN under the SAME id, so a page
#   polling that id simply sees it start again; after ``RESUME_MAX`` attempts it
#   fails for real.
# * DRAINED — the deploy hook waits (``okuro service drain``) until no job is
#   waiting or running, however long that takes (owner 2026-11-25; before, at
#   most 600 s), before it restarts anything: a deploy lets jobs finish
#   instead of re-running them.

RESUME_MAX = 3
RESUMED_MESSAGE = "Starting again after an update"
#: how often a running job reads the store for a cancel made elsewhere (s)
CANCEL_PROBE_S = 2.0
_JOBS_SQL = ("CREATE TABLE IF NOT EXISTS make_jobs (id TEXT PRIMARY KEY, data TEXT NOT NULL, "
             "state TEXT NOT NULL, owner_pid INTEGER NOT NULL, owner_start INTEGER NOT NULL "
             "DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL)")
#: what the running-jobs read asks the store on every poll (JobStore.listed): the
#: active rows and the rows changed since a time, without reading the whole table
_JOBS_INDEXES = ("CREATE INDEX IF NOT EXISTS make_jobs_state ON make_jobs (state)",
                 "CREATE INDEX IF NOT EXISTS make_jobs_updated ON make_jobs (updated_at)")
_JOB_FIELDS = ("id", "ability", "words", "quality", "settings", "seed", "engine", "state",
               "message", "pct", "created_at", "taken_at", "started_at", "finished_at", "wall_s",
               "asset_ids", "error", "from_asset", "mode", "start_s", "cold", "recipe_pin",
               "lever_values", "tweak_of", "tweak_words", "tweak_group", "error_class",
               "prep_s", "served", "changes", "base", "base_why", "set_row", "kind", "pick",
               "guess_on", "compare", "run_changes", "gpu_wait", "retry_at", "error_cause",
               "retry_of", "retried_by", "variant", "research", "paused", "removed", "ran_on",
               "preview", "origin", "derived", "camera", "error_reason", "making",
               "sample_s", "finish_s", "views", "chain")


def _me() -> tuple[int, int]:
    from okuro.inference.broker import proc_start_ticks

    return os.getpid(), int(proc_start_ticks(os.getpid()) or 0)


def _owner_alive(pid: int, start: int) -> bool:
    from okuro.inference.broker import proc_start_ticks

    now = proc_start_ticks(int(pid))
    return now is not None and (not start or int(now) == int(start))


class JobStore:
    """``make_jobs`` in okuro.db. Every call is best-effort: a store problem
    never fails a job (it only loses restart-survival for it)."""

    def __init__(self, db: Any = None):
        self._db = db
        self._ready = False

    def db(self):
        if self._db is None:
            from okuro.db import get_db

            self._db = get_db()
        if not self._ready:
            self._db.execute(_JOBS_SQL)
            for sql in _JOBS_INDEXES:
                self._db.execute(sql)
            # slotline step 2b: a cancel is durable apart from the job's data
            # (expand-only, OD21: an older reader ignores the column)
            try:
                cols = {str(r["name"]) for r in
                        self._db.fetchall("PRAGMA table_info(make_jobs)")}
                if "cancel_at" not in cols:
                    self._db.execute("ALTER TABLE make_jobs ADD COLUMN cancel_at REAL")
            except Exception as exc:  # noqa: BLE001 — another process added it first
                log.debug("make_jobs.cancel_at not added: %s", exc)
            self._ready = True
        return self._db

    def save(self, job: "MakeJob", *, owner: Optional[tuple[int, int]] = None) -> None:
        """Upsert the job. A row whose cancel was asked (:meth:`request_cancel`)
        takes no other state any more — the live owner's next save can never
        overwrite CANCELLED (p0 S4-17). A job saved in an END state gets every
        prompt it still has on a runtime taken off (inference/prompt_owner,
        R12): this is the one place every end of a Make job — run, cancel,
        takeover, an isolation's settle — becomes durable."""
        import json

        try:
            db = self.db()
            data = json.dumps({k: getattr(job, k) for k in _JOB_FIELDS}, default=str)
            pid, start = owner or _me()
            with db.write():
                db.execute(
                    "INSERT INTO make_jobs (id, data, state, owner_pid, owner_start, attempts, "
                    "updated_at) VALUES (?,?,?,?,?,0,?) ON CONFLICT(id) DO UPDATE SET "
                    "data=excluded.data, state=excluded.state, updated_at=excluded.updated_at "
                    "WHERE make_jobs.cancel_at IS NULL OR excluded.state = 'cancelled'",
                    (job.id, data, job.state, pid, start, time.time()))
        except Exception as exc:  # noqa: BLE001
            log.debug("make job %s not persisted: %s", job.id, exc)
        if job.state in (DONE, FAILED, CANCELLED):
            _end_prompts(job.id, why=f"its Make job {job.state}")

    def forget(self, job_id: str) -> bool:
        """Drop the row of a job that never ran — taken back by the batch that
        sent it (:meth:`MakeQueue.take_back`) — as if it was never sent, so no
        owner-facing list shows it. Check-and-delete in ONE write transaction:
        the row goes only while it is still 'waiting' and its STORED record
        carries an empty ever-taken marker (:func:`never_ran_record`);
        anything else keeps it (False)."""
        import json

        try:
            db = self.db()
            with db.write():
                row = db.fetchone("SELECT state, data FROM make_jobs WHERE id=?", (str(job_id),))
                if row is None or row["state"] != "waiting" \
                        or not never_ran_record(json.loads(row["data"] or "{}")):
                    return False
                cur = db.execute("DELETE FROM make_jobs WHERE id=? AND state='waiting'",
                                 (str(job_id),))
            return bool(getattr(cur, "rowcount", 0))
        except Exception as exc:  # noqa: BLE001
            log.debug("make job %s not forgotten: %s", job_id, exc)
            return False

    def request_cancel(self, job_id: str) -> bool:
        """Make a cancel of ``job_id`` durable (``cancel_at``): it sticks
        against any later save that is not CANCELLED, the job's live owner
        reads it (:meth:`cancel_requested`), a takeover never runs it again."""
        try:
            db = self.db()
            with db.write():
                cur = db.execute("UPDATE make_jobs SET cancel_at=? WHERE id=? AND cancel_at IS NULL",
                                 (time.time(), str(job_id)))
            return bool(getattr(cur, "rowcount", 0))
        except Exception as exc:  # noqa: BLE001
            log.debug("make job %s: cancel not recorded: %s", job_id, exc)
            return False

    def cancel_requested(self, job_id: str) -> bool:
        try:
            row = self.db().fetchone("SELECT cancel_at FROM make_jobs WHERE id=?", (str(job_id),))
        except Exception:  # noqa: BLE001 — unreadable: not cancelled
            return False
        return bool(row and row["cancel_at"])

    def load(self, job_id: str) -> Optional[dict]:
        try:
            row = self.db().fetchone("SELECT * FROM make_jobs WHERE id=?", (job_id,))
        except Exception:  # noqa: BLE001
            return None
        return dict(row) if row else None

    def active(self) -> list[dict]:
        try:
            rows = self.db().fetchall(
                "SELECT * FROM make_jobs WHERE state IN ('waiting','running') "
                "ORDER BY updated_at")
        except Exception:  # noqa: BLE001
            return []
        return [dict(r) for r in rows]

    def listed(self, since: Optional[float] = None) -> list[dict]:
        """Rows waiting or running, plus every row changed at or after
        ``since`` (epoch seconds) — any process's, oldest change first."""
        try:
            db = self.db()
            active = db.fetchall("SELECT * FROM make_jobs WHERE state IN ('waiting','running')")
            changed = (db.fetchall("SELECT * FROM make_jobs WHERE updated_at >= ?", (float(since),))
                       if since is not None else [])
        except Exception:  # noqa: BLE001
            return []
        rows = {r["id"]: dict(r) for r in [*active, *changed]}
        return sorted(rows.values(), key=lambda r: r["updated_at"])

    def claim(self, row: dict, owner: tuple[int, int]) -> bool:
        """Take an orphaned job over atomically (only one process wins)."""
        try:
            db = self.db()
            with db.write():
                cur = db.execute(
                    "UPDATE make_jobs SET owner_pid=?, owner_start=?, attempts=attempts+1, "
                    "updated_at=? WHERE id=? AND owner_pid=? AND owner_start=?",
                    (owner[0], owner[1], time.time(), row["id"], row["owner_pid"],
                     row["owner_start"]))
            return bool(getattr(cur, "rowcount", 0))
        except Exception as exc:  # noqa: BLE001
            log.debug("make job %s not claimed: %s", row.get("id"), exc)
            return False


#: how long an END save waits for its prompts' stops (a hung runtime answers a
#: queue read in 10 s and a POST in 30 s): the rest goes on in the background
END_PROMPTS_WAIT_S = 5.0


def _end_prompts(job_id: str, *, why: str) -> None:
    """Take every prompt a Make job still has on a runtime off it
    (inference/prompt_owner.end_work) — at once, without holding the saving
    thread (a page's cancel, a worker's end) longer than
    :data:`END_PROMPTS_WAIT_S` when a runtime does not answer: the stop goes
    on in the background, and a stop a dead process left open is the next
    sweep's (resume_orphans). Never raises."""
    from okuro.inference import prompt_owner as PO

    try:
        if not PO.PromptBook().open_rows(work=str(job_id)):
            return
    except Exception:  # noqa: BLE001 — the ledger never fails a job's save
        return
    t = threading.Thread(target=PO.end_work, args=(str(job_id),), kwargs={"why": why},
                         name=f"make-end-prompts-{job_id}", daemon=True)
    t.start()
    t.join(END_PROMPTS_WAIT_S)


def never_ran_record(rec: dict) -> bool:
    """A stored job record (make_jobs.data) of a job that provably never ran:
    it carries the ever-taken marker (:attr:`MakeJob.taken_at`) — a record
    from before the marker existed carries no key and is never taken for
    one — and the marker is empty."""
    return "taken_at" in rec and not rec.get("taken_at")


def never_ran(job: "MakeJob") -> bool:
    """``job`` provably never ran: the queue never started work for it
    (:attr:`MakeJob.taken_at` is empty)."""
    return not getattr(job, "taken_at", None)


def job_from_row(row: dict) -> "MakeJob":
    import json

    data = json.loads(row["data"])
    return MakeJob(**{k: data.get(k) for k in _JOB_FIELDS if k in data})


def _waits_for_gpu(row: dict) -> bool:
    """A store row waiting for GPU room (:attr:`MakeJob.gpu_wait`)."""
    import json

    if row.get("state") != WAITING:
        return False
    try:
        return bool((json.loads(row.get("data") or "{}") or {}).get("gpu_wait"))
    except (TypeError, ValueError):
        return False


def _paused_row(row: dict) -> bool:
    """A store row the owner paused while it waited (:attr:`MakeJob.paused`)."""
    import json

    if row.get("state") != WAITING:
        return False
    try:
        return bool((json.loads(row.get("data") or "{}") or {}).get("paused"))
    except (TypeError, ValueError):
        return False


def running_elsewhere(store: Optional[JobStore] = None) -> list[dict]:
    """Jobs waiting or running in a LIVE process — what a deploy waits for.
    A job waiting for GPU room is not: it may wait for hours, does no work,
    and the next process takes it over (an isolation settles it). Nor is a
    job the owner paused: it waits for his Resume, and the next process keeps
    it paused."""
    store = store or JobStore()
    out = []
    for r in store.active():
        if _waits_for_gpu(r) or _paused_row(r):
            continue
        if _owner_alive(int(r["owner_pid"]), int(r["owner_start"] or 0)):
            out.append({"id": r["id"], "state": r["state"], "owner_pid": r["owner_pid"]})
    return out


def backlog(store: Optional[JobStore] = None, *, private: bool = False) -> dict:
    """What one Make line holds right now, for the GPU status: ``{running,
    waiting, gpu_waiting, paused, says}`` over its LIVE rows (a dead owner's
    row is no backlog). ``says`` = up to three distinct GPU-wait reasons in
    plain words; ``private`` (an isolation) gives counts only, never a reason
    — a reason can carry a model name the line keeps to itself."""
    import json

    store = store or JobStore()
    out = {"running": 0, "waiting": 0, "gpu_waiting": 0, "paused": 0, "says": []}
    for r in store.active():
        if not _owner_alive(int(r.get("owner_pid") or 0), int(r.get("owner_start") or 0)):
            continue
        if r.get("state") == RUNNING:
            out["running"] += 1
            continue
        if _paused_row(r):
            out["paused"] += 1
            continue
        out["waiting"] += 1
        if _waits_for_gpu(r):
            out["gpu_waiting"] += 1
            if not private:
                try:
                    says = ((json.loads(r.get("data") or "{}") or {}).get("gpu_wait") or {}).get("says")
                except (TypeError, ValueError):
                    says = None
                if says and says not in out["says"] and len(out["says"]) < 3:
                    out["says"].append(str(says))
    return out


def all_backlogs() -> list[dict]:
    """:func:`backlog` of okuro's line and of every isolation's (counts only)
    — the GPU status's "who waits" beyond the broker's own queue. Measured
    2026-11-04 and again 2026-11-16: ``okuro gpu status`` said "No job is
    waiting for a GPU" while four of an isolation's Make jobs waited (one
    10 min for its card): a Make job waits in its LINE or in a runtime's door,
    never in the broker's queue, until its growth asks."""
    out = []
    try:
        b = backlog()
        if any(b[k] for k in ("running", "waiting", "paused")):
            out.append({"line": "make", **b})
    except Exception:  # noqa: BLE001 — an unreadable store: nothing to say
        log.debug("make backlog unreadable", exc_info=True)
    try:
        from okuro.extensions import isolations
        from okuro.extensions.isolation import queue_types

        store_type = queue_types()[0]
        for iso in isolations():
            b = backlog(store_type(iso), private=True)
            if any(b[k] for k in ("running", "waiting", "paused")):
                out.append({"line": "private", **b})
    except Exception:  # noqa: BLE001 — no isolation seam / unreadable store
        log.debug("isolation backlogs unreadable", exc_info=True)
    return out


#: how a Make job stands for the list run row it makes (:func:`job_standing`)
LIVE_JOB, ORPHAN, GONE = "live", "orphan", "gone"


def job_standing(job_id: str, *, queue=None) -> str:
    """Where a Make job stands, read from the running scope's line: ``done``
    (made), ``live`` (waiting or running in a living process), ``orphan``
    (waiting or running, its process gone) or ``gone`` (failed, cancelled,
    unknown) — what a list run's Resume asks of a row in line (owner
    2026-11-04: Resume makes exactly the rows still to make)."""
    q = queue or QUEUE
    q = q.current() if hasattr(q, "current") else q
    with q._lock:
        job = q._jobs.get(job_id)
    if job is not None:
        return DONE if job.state == DONE else LIVE_JOB if job.state in ACTIVE else GONE
    row = q._store.load(job_id) if q._store is not None else None
    if not row:
        return GONE
    if row["state"] == DONE:
        return DONE
    if row["state"] in ACTIVE:
        alive = _owner_alive(int(row["owner_pid"]), int(row["owner_start"] or 0))
        return LIVE_JOB if alive else ORPHAN
    return GONE


# --- who asked for a Make job: it never outlives it -------------------------------
#
# Measured 2026-11-05: an onboarding task was cancelled and its test batch job
# went "cancelled", but the 6 Make jobs the batch had submitted were taken over
# on every restart, waited hours for GPU room (cold-loading a vision model on
# each try) and ran to "done" for nobody. The rule: before a Make job is run
# again (the takeover) or started (a worker takes it), the thing that asked for
# it is read back from its own store — one that ENDED ends the Make job too,
# cancelled and saying why. A Make job whose asker cannot be read as ended runs
# as before: the person's own makes (a page, an agent, a task's agent) name no
# such asker, and they still start again after a restart.

#: the askers :func:`owner_of` reads
OWNER_JOB, OWNER_LIST_RUN = "job", "list_run"


def owner_of(job: "MakeJob") -> Optional[dict]:
    """The thing that asked for ``job`` and keeps its own record —
    ``{"kind", "id"}`` — or None (the person's own make):

    * a list run row (``set_row.run``): the LIST RUN — its make_set job is only
      its worker (a Resume starts another one for the same rows);
    * a background okuro job (``origin`` by job: its unit asked — a test
      batch, a Studio flow run …): that job (okuro.jobs);
    * a test run kept before Make recorded origins: ``settings.compare``
      ``tb-<job id>`` (the test batch's own batch id)."""
    row = job.set_row if isinstance(job.set_row, dict) else {}
    if row.get("run"):
        return {"kind": OWNER_LIST_RUN, "id": str(row["run"])}
    origin = job.origin if isinstance(job.origin, dict) else {}
    if origin.get("by") == "job" and origin.get("job"):
        return {"kind": OWNER_JOB, "id": str(origin["job"])}
    batch = job.settings.get("compare") if isinstance(job.settings, dict) else None
    if job.mode == TEST_MODE and isinstance(batch, str) and batch.startswith("tb-") and batch[3:]:
        return {"kind": OWNER_JOB, "id": batch[3:]}
    return None


def _durable_job(job_id: str) -> Optional[dict]:
    from okuro.jobs.store import JobStore as DurableJobs

    return DurableJobs().get(job_id)


def _list_run(run_id: str) -> Optional[dict]:
    from okuro.media.prompt_sets.run import get_run

    return get_run(run_id)


def ended_says(kind: Optional[str], state: Optional[str]) -> str:
    """Why a Make job ends with the background job that asked for it."""
    what = "its test run" if kind == "test_batch" else "the job that asked for it"
    return f"{what} was stopped" if state == CANCELLED else f"{what} ended"


def owner_ended(job: "MakeJob", *, job_of: Optional[Callable[[str], Optional[dict]]] = None,
                run_of: Optional[Callable[[str], Optional[dict]]] = None) -> Optional[str]:
    """Why the thing that asked for ``job`` (:func:`owner_of`) has ENDED, in
    plain words — or None: no asker, an asker still going (running, waiting
    for the GPU, queued or re-queued to run again, a list run paused or
    stopped: it can be resumed), or one that cannot be read (no row, a store
    error). Never raises: what cannot be read is never "ended"."""
    own = owner_of(job)
    if own is None:
        return None
    try:
        if own["kind"] == OWNER_LIST_RUN:
            run = (run_of or _list_run)(own["id"])
            return "its list run was cancelled" if run and run.get("state") == CANCELLED else None
        row = (job_of or _durable_job)(own["id"])
    except Exception as exc:  # noqa: BLE001 — unreadable: the Make job goes on
        log.debug("make job %s: its asker %s not read: %s", job.id, own, exc)
        return None
    from okuro.jobs.store import SETTLED

    if not row or row.get("state") not in SETTLED:
        return None
    return ended_says(row.get("kind"), row.get("state"))


def _end_with_owner(job: "MakeJob", says: str) -> None:
    """``job`` is cancelled because its asker ended (the caller saves it)."""
    job._cancel.set()
    job.state, job.message, job.pct = CANCELLED, f"Cancelled — {says}", None
    job.finished_at, job.retry_at, job.paused = _now(), None, False


class _TakeGone(Exception):
    """A take of "More of this" was cancelled or taken meanwhile: nothing to
    write ahead for it (MakeQueue._write_ahead)."""


def canonical_words(words: Optional[str]) -> str:
    """THE spelling of a request's words (owner decision 2026-11-25, A): what
    Make's submit check (:meth:`MakeQueue._prepare`) keeps on the job, so what
    its prompt step translates, its memo keys on and its checks read. Every
    path that computes AHEAD for a Make — a list run's rows (prompt_sets
    run.item_of), its write-ahead (jobs/make_set MakeSetPort.prepare), its
    proposal's memo count, an isolation's word check at submit and in a
    translate preview — spells the words with this function, so its result is
    found under the key the Make looks up. Measured 2026-11-24 (list run
    593b15303efd): a row's words kept a trailing space, the write-ahead keyed
    its translation on them and every row's job, on the stripped words,
    translated again. Surrounding whitespace off — nothing else: words
    already spelled so are returned unchanged (their memo keys stay)."""
    return (words or "").strip()


class MakeQueue:
    """Requests wait in line, in order. ``workers`` run at once: 1 (the
    default) — or 0, one per GPU okuro sees (okuro's own lines: QUEUE and an
    isolation's). Measured 2026-11-03: with one worker a batch never used the
    second GPU (idle all run) while the first ran at 100 %. Worker ``k``
    prefers card ``k`` (comfy.preferred_slot); a second worker starts only
    when a second job waits."""

    def __init__(self, runners: Optional[dict[str, Runner]] = None,
                 ability_map: Optional[Callable[[], dict]] = None,
                 clock: Callable[[], float] = time.monotonic,
                 loaded: Optional[Callable[[str, Optional[str]], bool]] = None,
                 store: Optional[JobStore] = None, workers: int = 1):
        #: jobs survive a restart when a store is given (QUEUE has one)
        self._store = store
        self._saved_at: dict[str, float] = {}
        self._runners = runners
        self._loaded = loaded
        self._ability_map = ability_map
        self._clock = clock
        self._jobs: dict[str, MakeJob] = {}
        self._order: list[str] = []
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._max_workers = int(workers)
        self._slots: dict[int, threading.Thread] = {}
        #: jobs of this line whose load their run's WRITING holds (K1)
        self._held: set[str] = set()

    # -- public
    def submit(self, *, ability: str, words: str, quality: str = "quick",
               settings: Optional[dict] = None, seed: Optional[int] = None,
               from_asset: Optional[str] = None, mode: str = "new",
               amap: Optional[dict] = None, engine: Optional[str] = None,
               recipe_pin: Optional[dict] = None, lever_values: Optional[dict] = None,
               tweak_of: Optional[str] = None, tweak_words: Optional[str] = None,
               tweak_group: Optional[str] = None,
               changes: Optional[list] = None, base: Optional[str] = None,
               base_why: Optional[str] = None, set_row: Optional[dict] = None,
               kind: Optional[str] = None, run_changes: Optional[dict] = None,
               research: Optional[dict] = None, preview=None,
               derived: Optional[dict] = None, camera: Optional[dict] = None,
               priority: Optional[str] = None) -> MakeJob:
        """Queue one request. Raises :class:`NotReady` when the ability cannot
        run now, ``ValueError`` for empty words.

        Model shelf M1 — which model runs (:func:`pick_engine`, the ladder):
        ``engine`` given = the pin for this make; else the owner's favourite
        for the kind unless it is benched for the Module (then it is skipped
        and named, M1b), else okuro's suggestion (never a benched engine). The
        kind is ``kind`` (the user's, one of the Module's confirmed kinds —
        anything else raises ``ValueError``), else the guess from the words
        (:func:`guess_kind`), else unsure — never a refusal. The job carries
        the answer as ``pick`` (the make answer names the model and why;
        ``meta.run.pick`` records it). A ``recipe_pin`` run (a test batch, a
        set row, a tweak, a change) climbs no ladder, guesses nothing and
        ignores the bench: its pick is the pin; a test batch's run has none.

        ``engine`` pins one engine of the ability (side by side / Compare, p6):
        it must be one that passed its test here — Ready, or a pre-test engine
        being tried — never a failed or untested one. The one exception is a
        ``recipe_pin`` run (a Recipe test, which is how an engine gets tested):
        an engine not (yet) tested is accepted when :func:`check_untested_pin`
        passes — bundle installed, capability of this Module, components on
        disk.

        ``recipe_pin`` ({"id", "version"}) runs THAT Recipe version (a draft
        or tested one, for a test) instead of the live one; live is not
        touched. Its Module must be ``ability`` and its model the engine the
        job runs on (``engine`` defaults to the Recipe's model). Callers: the
        owner/orchestrator path only (``better.compare``) — never the public
        Make API.

        ``lever_values`` ({lever_id: value}, levers W1-runs) are checked
        against the Recipe version the run will use — the pinned one, else the
        live Recipe of the chosen engine, which then becomes the pin, so the
        version checked is the version run. A version without levers, an
        unknown lever or an out-of-range value raises ``ValueError``.
        ``tweak_of`` / ``tweak_words`` / ``tweak_group`` link a same-seed tweak
        re-run to its original (:func:`tweak_from_asset`).

        ``camera`` (camera v1, inference/camera.py): the shot of a picture or the
        move of a clip. Checked here against the shared vocabulary and the
        Module's output — a camera okuro cannot use raises ``ValueError`` with
        the reason (the API answers 400) — then kept on the job as a field.

        ``changes`` ("Change it", :func:`change_from_asset`): the owner's notes,
        oldest first, that the Recipe's translator works into the words. Only a
        data Recipe with a translator can take them — anything else raises
        ``ValueError`` (a note is never appended verbatim or dropped).
        ``base`` / ``base_why`` (package B): the words the model got for the
        result being changed, which the notes edit, or why there are none —
        kept only with ``changes`` (a base alone is no change).
        ``set_row`` (Prompt Sets P3, :func:`submit_set_row`): the Prompt Set
        run row this job makes — recorded as ``meta.run.set``. ``run_changes``
        (model shelf M5): what a re-make in another format or an extend
        changed — recorded as ``meta.run.changes``. ``preview`` (Studio v2): the
        ticket id POST /api/make/translate answered — when the server's ticket
        of that id still matches this request, the run sends exactly those
        words and reuses its research rounds (media/translate_preview.accepted);
        otherwise it is ignored. ``derived`` (D10 = B): a make okuro asks for
        its OWN use (a reading's step, media/studio_readable) — ``{for, from,
        way}``; what it makes is marked derived as it is stored (assets/store
        DERIVED_TAG) and never shows as the user's work in Made."""
        job = self._prepare(ability=ability, words=words, quality=quality, settings=settings,
                            seed=seed, from_asset=from_asset, mode=mode, amap=amap,
                            engine=engine, recipe_pin=recipe_pin, lever_values=lever_values,
                            tweak_of=tweak_of, tweak_words=tweak_words,
                            tweak_group=tweak_group, changes=changes, base=base,
                            base_why=base_why, set_row=set_row, kind=kind,
                            run_changes=run_changes, research=research, preview=preview,
                            camera=camera)
        job.derived = dict(derived) if derived else None
        job.priority = priority   # scheduled work's GPU priority (Run tonight: quiet)
        self._enqueue([job])
        return job

    def submit_many(self, *, ability: str, words: str, engines: list[str],
                    quality: str = "quick", settings: Optional[dict] = None,
                    seed: Optional[int] = None, lever_values: Optional[dict] = None,
                    kind: Optional[str] = None, origin: Optional[str] = None,
                    mode: str = "new", changes: Optional[list] = None,
                    base_why: Optional[str] = None, research: Optional[dict] = None,
                    camera: Optional[dict] = None) -> dict:
        """Model chips: ONE make of several models (owner decisions 672cee4e,
        8e360ef3) — one job per model in ``engines`` (two or more, each named
        once; one model is :meth:`submit`'s ``engine``), the same words and
        settings, ONE seed (``seed``, else drawn once here), each model a pin
        through the gate a single pin passes (:func:`pin_gate`), so its pick
        rule is "pin". ATOMIC: every job is prepared — checked, its kind
        guessed — before any is queued, so one model that cannot run queues
        nothing (``ValueError`` / :class:`NotReady` as :meth:`submit`). Queued
        together, in ``engines`` order: all of one model, then the next
        (one model load each). Each job carries ``compare`` {group, index,
        total} — a FIELD, recorded as ``meta.run.compare``, never in
        settings. Returns ``{"jobs": [MakeJob], "compare": {group, total}}``.

        Model shelf M2 — ``origin`` (a Made item's id, "Try other models",
        :func:`compare_from_asset`): that item is the group's index 0 — never
        made again, it JOINS the group (``made.join_compare``) once every job
        is prepared and before any is queued — and the jobs are 1..N; one
        model is then enough (the original is the other). ``mode`` /
        ``changes`` / ``base_why`` reach every job as :meth:`submit` takes
        them, ``from_asset`` is ``origin``."""
        names = [str(e or "").strip() for e in (engines or [])]
        first = 1 if origin else 0
        if len(names) < 2 - first:
            raise ValueError("say which models to try" if origin else
                             "a make with several models takes two or more "
                             "(one model is a pin of its own)")
        if not all(names) or len(set(names)) != len(names):
            raise ValueError("each model of a make is named once, by its id")
        seed = int(seed) if seed is not None else int.from_bytes(os.urandom(4), "big")
        amap = self._map()
        jobs = [self._prepare(ability=ability, words=words, quality=quality,
                              settings=dict(settings) if settings else None, seed=seed,
                              amap=amap, engine=name, lever_values=lever_values, kind=kind,
                              from_asset=origin, mode=mode,
                              changes=list(changes) if changes else None, base_why=base_why,
                              camera=camera,
                              research=(research if i == 0 or not research
                                        # researched again ONCE: the other models reuse it
                                        else {**research, "deepen": []}))
                for i, name in enumerate(names)]
        group = uuid.uuid4().hex
        total = len(jobs) + first
        for i, job in enumerate(jobs):
            job.compare = {"group": group, "index": i + first, "total": total}
        if origin:
            from okuro.media.made import join_compare

            join_compare(origin, {"group": group, "index": 0, "total": total})
        self._enqueue(jobs)
        return {"jobs": jobs, "compare": {"group": group, "total": total}}

    def submit_more(self, *, count: int = 1, fresh: bool = False, **request) -> dict:
        """"More of this" with a count (owner 2026-11-03): ``count`` (1–32)
        results of ONE request — each its own job and Made item, a new seed
        each, and each its OWN prompt written by the Recipe's translator from
        the same words (the job's ``variant`` {group, index, total} is its
        take; recipe_translator.VARIANT). Prepared once — :meth:`submit`'s
        whole check, an isolation's word check included — then queued
        together, in order; their prompts are written first (the way list
        runs write every prompt first), each checked as its run checks it.
        One result is :meth:`submit` (no take: the plain request). Returns
        ``{"jobs": [MakeJob], "more": {group, total} | None}``.

        ``fresh`` ("new prompts", owner 2026-11-04): by default the same words
        and take reuse their remembered prompts (a second "More ×4" sends the
        same four); fresh makes the takes a NEW set — its name in the
        writer's message (recipe_translator.VARIANT_SET) — so every take gets
        a new prompt, one result too, and the earlier set stays remembered."""
        import copy

        try:
            n = int(count)
        except (TypeError, ValueError):
            raise ValueError("say how many: 1 to 32") from None
        if not 1 <= n <= MORE_MAX:
            raise ValueError(f"say how many: 1 to {MORE_MAX}")
        first = self._prepare(**request)
        group = uuid.uuid4().hex
        if n == 1:
            if fresh:
                first.variant = {"group": group, "index": 1, "total": 1, "set": group[:8]}
            self._enqueue([first])
            return {"jobs": [first], "more": None}
        jobs = []
        for i in range(n):
            job = first if i == 0 else MakeJob(**{k: copy.deepcopy(getattr(first, k))
                                                   for k in _JOB_FIELDS if k != "id"},
                                               id=uuid.uuid4().hex)
            job.seed = None if request.get("seed") is None else int(request["seed"]) + i
            job.variant = {"group": group, "index": i + 1, "total": n,
                           **({"set": group[:8]} if fresh else {})}
            if i and job.research and job.research.get("deepen"):
                # researched again ONCE, by the first take: the others reuse it
                job.research = {**job.research, "deepen": []}
            jobs.append(job)
        self._enqueue(jobs)
        return {"jobs": jobs, "more": {"group": group, "total": n}}

    def _prepare(self, *, ability: str, words: str, quality: str = "quick",
                 settings: Optional[dict] = None, seed: Optional[int] = None,
                 from_asset: Optional[str] = None, mode: str = "new",
                 amap: Optional[dict] = None, engine: Optional[str] = None,
                 recipe_pin: Optional[dict] = None, lever_values: Optional[dict] = None,
                 tweak_of: Optional[str] = None, tweak_words: Optional[str] = None,
                 tweak_group: Optional[str] = None,
                 changes: Optional[list] = None, base: Optional[str] = None,
                 base_why: Optional[str] = None, set_row: Optional[dict] = None,
                 kind: Optional[str] = None, run_changes: Optional[dict] = None,
                 research: Optional[dict] = None, preview=None,
                 camera: Optional[dict] = None) -> MakeJob:
        """:meth:`submit`'s whole check, without queueing: the job it would run."""
        words = canonical_words(words)
        camera = camera_checked(ability, camera)
        from okuro.media.research import choice_of

        # research before writing: the request's choice, its terms in the words
        research = choice_of(research, words)
        pinned_rec: Optional[dict] = None
        if recipe_pin is not None:
            from okuro.ai_models import recipes as R

            pinned_rec = R.resolve_pin(recipe_pin, module=ability, model_ref=engine)
            if R.is_removed_runner(pinned_rec.get("runner")):
                raise ValueError(f"{pinned_rec['id']} v{pinned_rec['version']}: "
                                 f"{R.REMOVED_BUILDER}")
            engine = pinned_rec["model_ref"]
            recipe_pin = {"id": pinned_rec["id"], "version": pinned_rec["version"]}
        given = settings or {}
        run_mode = None
        # THE picture-in rule (media/picture_in), for every surface: a file the
        # request brings is taken by the Module and by the model that runs, or
        # the request is refused here — never dropped, never rerouted
        from okuro.media import picture_in

        files_mod = _module_row(ability)
        # no row (an unknown Module, no store): the ability lookup below says so
        media = picture_in.brought(given, files_mod) if files_mod else set()
        # THE chain rule (draw-first, chain_plan): no mode of the Module runs what
        # the request brings -> the best way from what was given runs first; every
        # check below sees the port it fills as given
        chain = None
        if files_mod and pinned_rec is None:
            chain = chain_plan(ability, words, given, media, files_mod,
                               palette=lambda: scope_palette(amap if amap is not None
                                                             else self._map()))
            if chain is not None:
                given = chain_given(given, chain)
                media = picture_in.brought(given, files_mod)
        if media:
            refusal = module_files_refusal(ability, given, files_mod)
            if refusal:
                raise ValueError(refusal)
        # (an isolated scope's INPUT check on these files runs once, in
        # IsolatedQueue._prepare — never a second time here)

        def refuse_model(eng: Optional[str], rec: Optional[dict]) -> None:
            nonlocal amap
            if media and not media <= engine_takes(ability, eng, files_mod, rec):
                amap = amap if amap is not None else self._map()
                raise ValueError(model_files_refusal(ability, given, eng, rec, files_mod, amap))

        # THE length rule (a Recipe's settings.format_bounds), through the same
        # seams: a length the request asks of a range format (Film's seconds)
        # is made by the model that runs, else it is refused here — never
        # clamped; the ladder passes over a model that cannot make it
        asked = asked_lengths(given, files_mod) if files_mod else {}

        def refuse_length(eng: Optional[str], rec: Optional[dict]) -> None:
            nonlocal amap
            if asked and not lengths_fit(engine_lengths(ability, eng, files_mod, rec), asked):
                amap = amap if amap is not None else self._map()
                raise ValueError(length_refusal(ability, asked, eng, rec, files_mod, amap))

        def takes_file(e: str) -> bool:
            return not media or (media <= engine_takes(ability, e, files_mod)
                                 and reads_ports(e))

        # CHAR-R: the ladder passes over a model whose Recipe reads no slot
        # for a port the request fills (an edit's reference pictures are all
        # pictures: the medium cannot tell) — its run would refuse the file
        ports = picture_in.brought_ports(given, files_mod) if media else set()

        def reads_ports(e: str) -> bool:
            if not ports:
                return True
            try:
                got = picture_in.model_reads(graph_recipe(ability, e), files_mod)
            except Exception as exc:  # noqa: BLE001 — unreadable: the media rule decides
                log.debug("ports of %s unreadable: %s", e, exc)
                return True
            return got is None or ports <= got

        def makes_length(e: str) -> bool:
            return not asked or lengths_fit(engine_lengths(ability, e, files_mod), asked)

        fits = (lambda e: takes_file(e) and makes_length(e)) if (media or asked) else None
        why_not = lambda e: SKIP_FILES if not takes_file(e) else SKIP_LENGTH  # noqa: E731
        if pinned_rec is not None:
            refuse_model(engine, pinned_rec)
            refuse_length(engine, pinned_rec)
            run_mode = _run_mode(ability, given, pinned_rec)
        # A data-only Module (R7) runs through the generic runner; what it
        # needs besides words comes from its required ports.
        mod = data_module(ability, drafts=pinned_rec is not None)
        generic = mod is not None
        need = module_needs(mod)
        if (ability in NEEDS_PICTURE or need == "picture") and not given.get("image"):
            raise ValueError(f"{ability} needs a picture")
        if (ability in NEEDS_SOUND or need == "sound") and not given.get("audio"):
            raise ValueError(f"{ability} needs a sound or video file")
        for port, spec in ((mod or {}).get("ports") or {}).items():
            if port == "end_image" and (spec or {}).get("required") and not given.get(port):
                raise ValueError(f"{ability} needs a last picture")
        if not words:
            # A dropped file can be the whole request: See describes the
            # picture, Listen writes down the sound, and a Module whose words
            # port is OPTIONAL in its data starts from the file it was given
            # (Shape builds the object, Film animates the picture — migration
            # 279; no Module is named here).
            if ability in NEEDS_PICTURE:
                words = SEE_DEFAULT_QUESTION
            elif (ability in NEEDS_SOUND
                  or ((generic or words_optional(ability, mod))
                      and (given.get("image") or given.get("audio")))):
                words = input_title(given.get("audio") or given.get("image"))
            else:
                raise ValueError("words are required")
        amap = amap if amap is not None else self._map()
        allowed = (RUNNABLE + (NEEDS_PICTURE if given.get("image") else ())
                   + (NEEDS_SOUND if given.get("audio") else ())
                   + ((ability,) if generic else ()))
        run_settings = settings_for(ability, quality, settings)
        # model shelf M1: a run of a pinned Recipe version climbs no ladder
        # and guesses nothing; its user kind (a tweak / change keeps it) is
        # still checked against the Module's confirmed kinds
        kind = checked_kind(ability, kind) if pinned_rec is not None else kind
        pick: Optional[dict] = None
        guess_on: Optional[str] = None
        if engine is not None:
            try:
                row = _ability_row(ability, amap)
            except KeyError:
                if not (generic and pinned_rec is not None):
                    raise
                row = {"id": ability}      # a DRAFT Module under test: not on Make yet
            # the one gate of a model chosen by hand (model chips: each model
            # of a make with several passes it too)
            e, tested = pin_gate(ability, engine, row, allowed=allowed,
                                 pinned=pinned_rec is not None)
            if not tested:
                # A pinned Recipe test run IS how an engine gets tested
                # (onboarding): it needs the model installed for this Module
                # and the Recipe's files on disk — not a passed test.
                check_untested_pin(pinned_rec, ability, run_mode)
            if e and e.get("own"):
                # One of the user's own engines, chosen by its name: Make again
                # and "more like this" use it again, not Quick / Best. (okuro's
                # engines pinned by Compare stay unnamed in the recipe.)
                run_settings["engine"] = engine
            else:
                run_settings.pop("engine", None)
            if pinned_rec is None:
                # the pin for this make (step 1): the kind still rides on ITS
                # translator
                engine, pick, guess_on = pick_for(ability, words, quality, amap, kind=kind,
                                                  engine=engine, given=given, runnable=allowed,
                                                  fits=fits, why_not=why_not)
            elif mode != TEST_MODE:
                pick = pick_of(amap, ability, engine, PIN, kind=kind,
                               kind_by=KIND_USER if kind else KIND_UNSURE,
                               kinds=shelf_kinds(ability) if kind else [])
        else:
            run_settings.pop("engine", None)
            engine, pick, guess_on = pick_for(ability, words, quality, amap, kind=kind,
                                              given=given, runnable=allowed, fits=fits,
                                              why_not=why_not)
        graph = pinned_rec if pinned_rec is not None else graph_recipe(ability, engine)
        if pinned_rec is None:
            refuse_model(engine, graph)
            refuse_length(engine, graph)
        if camera:
            # a route with no words channel (code route, a driver that writes the prompt) is
            # refused before anything else is resolved; the run's own mode is checked below
            why = camera_route_refusal(graph)
            if why:
                raise ValueError(why)
        from okuro.ai_models.recipes import DATA_RUNNERS

        if graph is not None and graph.get("runner") in DATA_RUNNERS:
            # a data Recipe runs (a graph, or a runtime request): the request's
            # own settings only — the Recipe holds the model settings (no code
            # table, no family size)
            own = run_settings.get("engine")
            module_row = mod or _module_row(ability)
            from okuro.ai_models.recipes import format_bounds_of

            run_settings = graph_settings(module_row, given, ranges=format_bounds_of(graph))
            run_settings.pop("engine", None)
            if own:
                run_settings["engine"] = own
            if "count" in run_settings:
                # how many results: one of the Module's counts (counts_for),
                # never more than it offers; none offered = one
                n = _counted(run_settings["count"], counts_for(ability, module_row or {}))
                if n is None or n == 1 and "count" not in (module_row or {}).get(
                        "user_params", {}):
                    run_settings.pop("count")
                else:
                    run_settings["count"] = n
            if run_mode is None:
                run_mode = _run_mode(ability, given, graph)
        elif not generic:
            # no data Recipe: only okuro's own code runner may run it — a
            # produce engine without one is refused here, before the queue
            refusal = run_refusal(ability, engine, runners=self._runners or RUNNERS)
            if refusal:
                raise ValueError(refusal)
        if camera:
            # the route must carry it: refused here, before the queue, with the reason
            why = camera_route_refusal(graph, run_mode)
            if why:
                raise ValueError(why)
        from okuro.inference.recipe_translator import NO_TRANSLATOR, notes_of

        changes = notes_of(changes) or None
        if changes and not _translates(graph):
            raise ValueError(f"{(graph or {}).get('id') or ability} {NO_TRANSLATOR}")
        base = (str(base or "").strip() or None) if changes else None
        base_why = (str(base_why or "").strip() or None) if changes and not base else None
        lever_values = dict(lever_values or {}) or None
        if lever_values:
            recipe_pin = _pin_for_levers(ability, engine, pinned_rec, lever_values,
                                         mode=run_mode)
        if chain is not None:
            # the chain's item takes this place when the job runs (_run_chain)
            run_settings = {k: v for k, v in run_settings.items() if v != CHAIN_PENDING}
        job = MakeJob(id=uuid.uuid4().hex, ability=ability, words=words,
                      quality="best" if quality == "best" else "quick",
                      settings=run_settings,
                      seed=seed, engine=engine, from_asset=from_asset, mode=mode,
                      recipe_pin=recipe_pin, lever_values=lever_values, camera=camera,
                      tweak_of=tweak_of, tweak_words=(tweak_words or None),
                      tweak_group=tweak_group, changes=changes, base=base,
                      base_why=base_why, set_row=dict(set_row) if set_row else None,
                      kind=(pick or {}).get("kind") if (pick or {}).get("kind_by") == KIND_USER
                      else None,
                      pick=pick, guess_on=guess_on,
                      run_changes=dict(run_changes) if run_changes else None,
                      research=research)
        job.origin = origin_now()
        job.chain = chain
        if preview is not None:
            from okuro.media.translate_preview import accepted

            job.preview = accepted(preview, job)
        return job

    def _enqueue(self, jobs: list[MakeJob]) -> None:
        """Into the line, together and in order (under one lock: no other
        request lands between them) — after the isolation's admission: no Make
        from a request an isolation holds but cannot run, no hidden model
        outside an isolation that shows it (okuro.extensions.isolation.admit_make)."""
        from okuro.extensions.isolation import admit_make

        admit_make([j.engine for j in jobs], queue_iso=getattr(self, "iso", None))
        with self._lock:
            for job in jobs:
                self._jobs[job.id] = job
                self._order.append(job.id)
        for job in jobs:
            self._save(job)
        self._ensure_worker()
        self._wake.set()

    def get(self, job_id: str) -> Optional[MakeJob]:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is not None or self._store is None:
            return job
        # A job of an earlier process (or another one): read it from the store.
        # Orphaned while active, it is about to be taken over and run again.
        row = self._store.load(job_id)
        if not row:
            return None
        job = job_from_row(row)
        if job.state in ACTIVE and not _owner_alive(int(row["owner_pid"]),
                                                    int(row["owner_start"] or 0)):
            job.state, job.message, job.pct = WAITING, RESUMED_MESSAGE, None
        return job

    def _save(self, job: MakeJob, *, force: bool = True) -> None:
        if self._store is None:
            return
        now = time.monotonic()
        if not force and now - self._saved_at.get(job.id, 0.0) < 2.0:
            return
        self._saved_at[job.id] = now
        self._store.save(job)

    def resume_orphans(self) -> list[str]:
        """Take over jobs whose process is gone while they waited or ran, and
        run them again under the SAME id (the page keeps following it) —
        unless what asked for one has ended (:func:`owner_ended`: a cancelled
        test batch, list run …): that one is cancelled, saying why."""
        if self._store is None:
            return []
        me = _me()
        resumed = []
        for row in self._store.active():
            pid, start = int(row["owner_pid"]), int(row["owner_start"] or 0)
            if (pid, start) == me or _owner_alive(pid, start):
                continue
            if not self._store.claim(row, me):
                continue
            job = job_from_row(row)
            ended = owner_ended(job) or ("it was cancelled" if
                                         self._store.cancel_requested(job.id) else None)
            if ended:
                _end_with_owner(job, ended)
                self._store.save(job, owner=me)
                log.info("make job %s (%s) not run again: %s", job.id, job.ability, ended)
                continue
            # a job that only WAITED (in line, or for GPU room) cannot have
            # stopped its process: restarts count against a running one only
            if row.get("state") == RUNNING and int(row.get("attempts") or 0) + 1 > RESUME_MAX:
                job.state, job.error = FAILED, "stopped by restarts too many times"
                job.message, job.finished_at = "Could not finish this one", _now()
                self._store.save(job, owner=me)
                continue
            # a paused job stays paused (owner 2026-11-04: Pause survives a
            # restart) — it waits in this line for Resume
            waited = row.get("state") == WAITING and (job.gpu_wait or job.paused)
            job.state, job.pct = WAITING, None
            job.message = job.message if waited else RESUMED_MESSAGE
            job.retry_at = None             # a restart may have freed the room
            job.started_at, job.finished_at, job.error = None, None, None
            job.start_s = job.cold = job.prep_s = job.served = None
            with self._lock:
                if job.id not in self._jobs:
                    self._jobs[job.id] = job
                    self._order.append(job.id)
            self._store.save(job, owner=me)
            resumed.append(job.id)
            log.info("make job %s (%s) taken over after its process ended — running it again",
                     job.id, job.ability)
        # R12: what no one owns any more goes off its runtime — a dead caller's
        # prompt, a stop that did not land, an ended job's (a RESUMED job's
        # prompt stays: its run takes it over, ComfyAdapter._adoptable)
        from okuro.inference.prompt_owner import sweep

        sweep(job_ended=self._job_ended, alive=_owner_alive)
        if resumed:
            self._ensure_worker()
            self._wake.set()
        return resumed

    def _job_ended(self, job_id: str) -> Optional[bool]:
        """For the prompt sweep: has Make job ``job_id`` of THIS line's store
        ended? None = not this store's job (another scope's)."""
        row = self._store.load(job_id) if self._store is not None else None
        if not row:
            return None
        return row.get("state") not in ACTIVE

    def ahead_of(self, job_id: str) -> int:
        with self._lock:
            waiting = [j for j in self._order
                       if self._jobs[j].state in ACTIVE]
            return waiting.index(job_id) if job_id in waiting else 0

    def list(self, *, limit: int = 20) -> list[dict]:
        with self._lock:
            ids = list(reversed(self._order))[:limit]
            jobs = [self._jobs[i] for i in ids]
        return [j.to_dict(ahead=self.ahead_of(j.id) if j.state in ACTIVE else 0)
                for j in jobs]

    def listed(self, *, since: Optional[float] = None) -> list[dict]:
        """Every request waiting or running, and those that finished at or
        after ``since`` (epoch seconds) — read from the store when the queue
        has one, so a job of an earlier process (an API restart) and one past
        :meth:`list`'s newest 20 are there; this process's own jobs as they
        are now. A job whose process is gone while it was active reads as
        waiting to start again (as :meth:`get` says). Oldest first, each with
        its place in line (``ahead``)."""
        with self._lock:
            jobs = {i: self._jobs[i] for i in self._order}
        if self._store is not None:
            for row in self._store.listed(since):
                if row["id"] in jobs:
                    continue
                job = job_from_row(row)
                if job.state in ACTIVE and not _owner_alive(int(row["owner_pid"]),
                                                            int(row["owner_start"] or 0)):
                    job.state, job.message, job.pct = WAITING, RESUMED_MESSAGE, None
                jobs[row["id"]] = job

        def finished_since(job: MakeJob) -> bool:
            if since is None or not job.finished_at:
                return False
            import calendar

            try:
                at = calendar.timegm(time.strptime(job.finished_at, "%Y-%m-%dT%H:%M:%SZ"))
            except (TypeError, ValueError):
                return False
            return at >= since

        keep = sorted((j for j in jobs.values() if j.state in ACTIVE or finished_since(j)),
                      key=lambda j: j.created_at or "")
        line = [j.id for j in keep if j.state in ACTIVE]
        return [j.to_dict(ahead=line.index(j.id) if j.id in line else 0) for j in keep]

    def cancel(self, job_id: str) -> bool:
        """Cancel a job. One THIS process runs ends at its run's next check
        (its poll takes its prompt off the runtime at once). Any other — one
        waiting, or one another process holds, live or gone — is CANCELLED in
        the store now; either way the cancel is DURABLE
        (:meth:`JobStore.request_cancel`): a live owner reads it and its saves
        can no longer overwrite it (p0 S4-17), a takeover never runs it again,
        and the END save takes its prompts off their runtimes (R12)."""
        with self._lock:
            mine = self._jobs.get(job_id)
        job = mine if mine is not None else self.get(job_id)
        if job is None or job.state not in ACTIVE:
            return False
        job._cancel.set()
        if self._store is not None:
            self._store.request_cancel(job.id)
        if mine is not None and job.state == RUNNING:
            return True
        job.state, job.message, job.pct = CANCELLED, "Cancelled", None
        job.finished_at, job.retry_at, job.paused = _now(), None, False
        self._save(job)
        return True

    def cancel_owned_by(self, job_id: str, says: str) -> list[str]:
        """The background job ``job_id`` was cancelled: so is every Make job
        it asked for (:func:`owner_of`) that still waits or runs. One in THIS
        process's line: :meth:`cancel` (a waiting one ends now, a running one
        at its runner's next check). One another process holds — gone (then
        claimed first, so no queue takes it over) or LIVE (memory 82367761:
        its render ran on to 19:02 after the cancel at 18:55) — is cancelled
        durably in the store, and that END takes its prompts off their
        runtimes now (JobStore.save, R12); a live holder's run reads the
        cancel and ends. Returns the ids cancelled."""
        if self._store is None:
            return []
        me, out = _me(), []
        want = {"kind": OWNER_JOB, "id": str(job_id)}
        for row in self._store.active():
            try:
                job = job_from_row(row)
            except (TypeError, ValueError):
                continue
            if owner_of(job) != want:
                continue
            with self._lock:
                mine = self._jobs.get(job.id)
            if mine is not None:
                if self.cancel(mine.id):
                    if mine.state == CANCELLED:
                        mine.message = f"Cancelled — {says}"
                        self._save(mine)
                    out.append(mine.id)
                continue
            self._store.request_cancel(job.id)
            if not _owner_alive(int(row["owner_pid"]), int(row["owner_start"] or 0)) \
                    and not self._store.claim(row, me):
                continue
            _end_with_owner(job, says)
            self._store.save(job, owner=me)
            out.append(job.id)
        if out:
            log.info("make: %d job(s) cancelled with job %s: %s", len(out), job_id, ", ".join(out))
        return out

    def retry(self, job_id: str) -> MakeJob:
        """Retry (owner 2026-11-03): the SAME request of a failed job again —
        :func:`request_of`, through :meth:`submit`'s whole check (an
        isolation's word check included). The new job keeps the failed one's
        place in a make of several models (``compare``) or of several takes
        (``variant``); ``retry_of`` names
        the request's first job, the failed one says ``retried_by``. Offered
        whatever the failure (:func:`retry_offer` says whether it is
        recommended). Raises ``KeyError`` for an unknown job, ``ValueError``
        for one that did not fail, was tried again already, or is a test /
        list row; :class:`NotReady` as :meth:`submit`."""
        old = self.get(job_id)
        if old is None:
            raise KeyError(job_id)
        if old.state != FAILED:
            raise ValueError("only a request that could not be made is tried again")
        if old.retried_by:
            raise ValueError("this request was tried again already")
        if old.mode in (TEST_MODE, SET_MODE):
            raise ValueError("a test run or a list row is tried again by its own batch")
        job = self._prepare(**request_of(old))
        # a count make that failed part-way kept what it made (owner
        # 2026-11-17): its retry makes only the rest, from the next seeds —
        # set after the check, as a paused count's rest is (_rest_later): the
        # check rounds a count to the Module's offered ones (8 - 3 is no offer)
        made = len(old.asset_ids or [])
        count = int((old.settings or {}).get("count") or 1)
        if made and count > made and "count" in (job.settings or {}):
            job.settings = {**job.settings, "count": count - made}
            if old.seed is not None:
                job.seed = int(old.seed) + made
        # R12: whatever the failed job still has on a runtime goes before its
        # retry sends the same request again
        from okuro.inference.prompt_owner import end_work

        end_work(old.id, why="its request is tried again")
        job.compare = dict(old.compare) if old.compare else None
        # a take of "More of this" stays that take: its group, its own prompt
        job.variant = dict(old.variant) if old.variant else None
        # a view of a Make views set stays that view: its place, its plan
        job.views = dict(old.views) if old.views else None
        job.retry_of = old.retry_of or old.id
        self._enqueue([job])
        old.retried_by = job.id
        self._save(old)             # an existing row keeps its owner (JobStore.save)
        return job

    # -- the owner's controls (owner decisions 2026-11-04) -----------------------
    def _adopt(self, job_id: str, *, paused_only: bool = False) -> Optional[MakeJob]:
        """The job as THIS queue holds it: its own, or — an orphan of a
        process that is gone while it waited or ran — claimed into this line
        PAUSED (taken over only to be paused, resumed or skipped: adopting
        never makes a job run, so an isolation's orphan is never run on its
        own). ``paused_only``: adopt an orphan only when the owner paused it.
        None for a job another LIVE process holds (its own queue decides) or
        no job."""
        with self._lock:
            job = self._jobs.get(job_id)
        if job is not None or self._store is None:
            return job
        row = self._store.load(job_id)
        if not row:
            return None
        if row["state"] not in ACTIVE:
            return job_from_row(row)                     # finished: nothing to hold
        if _owner_alive(int(row["owner_pid"]), int(row["owner_start"] or 0)):
            return None
        job = job_from_row(row)
        if paused_only and not job.paused:
            return None
        if not self._store.claim(row, _me()):
            return None
        job.state, job.pct, job.retry_at, job.paused = WAITING, None, None, True
        job.started_at = job.finished_at = job.error = None
        job.message = "Paused"
        with self._lock:
            self._jobs[job.id] = job
            self._order.append(job.id)
        self._store.save(job, owner=_me())
        return job

    def pause(self, job_id: str) -> bool:
        """Pause a job of this line: a WAITING one is not taken until
        :meth:`resume` (it keeps its place; the flag is in the store, so it
        survives a restart); a RUNNING one finishes its take — a count job
        then leaves the rest in line, paused (:meth:`_rest_later`) — unless
        its shot still waits for its GPU turn: that one gives the turn back
        and the job waits in line, paused (:meth:`MakeJob.withdrawn`,
        :meth:`_back_in_line`). False for a finished or unknown job, or one
        another live process holds."""
        job = self._adopt(job_id)
        if job is None or job.state not in ACTIVE:
            return False
        job.paused = True
        if job.state == WAITING:
            job.message = "Paused"
        self._save(job)
        return True

    def _kept(self, job: MakeJob, ids: list) -> None:
        """Results a running job kept so far (owner 2026-11-17: "8 images =
        8 thumbnails", seen as each is made, not when the whole count is):
        on the job at once and saved, so the bar's squares and Made show
        them; each new one gets its request record now (the job's end writes
        it again with the run's whole timings). Never raises: the run goes
        on whatever this does."""
        try:
            fresh = [a for a in ids if a not in job.asset_ids]
            job.asset_ids = list(ids)
            if job.served != "made":
                for aid in fresh:
                    _attach_recipe(aid, job)
            self._save(job)
        except Exception as exc:  # noqa: BLE001 — the run goes on
            log.warning("make job %s: a kept result was not recorded yet: %s", job.id, exc)

    def _rest_later(self, job: MakeJob) -> MakeJob:
        """Pause between takes (owner 2026-11-04): ``job`` made part of its
        count and stopped after its take; the REST waits in line as its own
        job — the same request with the count still to make and the next
        seeds, paused, in the same bar (``retry_of``: the request's first job)
        — a queue state like any paused job: it holds no worker and no GPU and
        survives a restart. Its prompt comes back from the translator's memo."""
        import copy

        rest = MakeJob(**{k: copy.deepcopy(getattr(job, k)) for k in _JOB_FIELDS if k != "id"},
                       id=uuid.uuid4().hex)
        rest.settings = {**(rest.settings or {}), "count": int(job._left)}
        rest.seed = job._next_seed
        rest.state, rest.paused, rest.pct = WAITING, True, None
        rest.message = f"Paused by you — {job._left} still to make"
        rest.created_at, rest.started_at, rest.finished_at = _now(), None, None
        rest.asset_ids, rest.error, rest.wall_s = [], None, None
        rest.error_reason = None
        rest.start_s = rest.prep_s = rest.cold = rest.served = None
        rest.retry_of, rest.retried_by = job.retry_of or job.id, None
        job.paused = False
        self._enqueue([rest])
        return rest

    def resume(self, job_id: str) -> bool:
        """Resume a paused job: it is due again, in its place in line (one
        paused by a process that is gone is taken over here first). A count
        job paused while it runs goes on with its next take."""
        job = self._adopt(job_id, paused_only=True)
        if job is not None and job.state == RUNNING and job.paused:
            job.paused = False
            self._save(job)
            return True
        if job is None or job.state != WAITING or not job.paused:
            return False
        job.paused = False
        job.message = "Waiting in line"
        self._save(job)
        self._ensure_worker()
        self._wake.set()
        return True

    def withdraw(self, job_id: str) -> bool:
        """Skip a job still in line (owner 2026-11-04): a WAITING one leaves
        the line ("Skipped"); one already taken is left to finish (False) —
        decided under the lock a worker takes jobs under, so no job is skipped
        while it starts."""
        job = self._adopt(job_id)
        if job is None:
            return False
        with self._lock:
            if job.state != WAITING:
                return False
            job.state, job.message, job.pct = CANCELLED, "Skipped", None
            job.finished_at = _now()
            job._cancel.set()
        self._save(job)
        self._room_may_exist()
        return True

    def take_back(self, job_id: str) -> bool:
        """A run its BATCH takes back before it ran (owner first, Pause —
        owner 2026-11-24, A): it leaves the line, and when it PROVABLY never
        ran (:func:`never_ran`: no ever-taken marker, decided under the lock
        a worker takes jobs under) its record goes too — as if it was never sent: no "Skipped"
        entry, nothing for an owner-facing list to show (the GPU page's batch
        plan painted such a row "failed"). A job the queue ever started work
        for (a count's kept take, a written prompt, a GPU wait, a started
        shot — :attr:`MakeJob.taken_at`) keeps its record, CANCELLED
        "Skipped", as :meth:`withdraw` leaves it. One
        already taken is left to finish (False). Only the batch's own paths
        call this; the owner's Skip, Studio and a list row's skip stay
        :meth:`withdraw`."""
        job = self._adopt(job_id)
        if job is None:
            return False
        with self._lock:
            if job.state != WAITING:
                return False
            gone = never_ran(job)
            self._jobs.pop(job.id, None)
            if job.id in self._order:
                self._order.remove(job.id)
            job.state, job.message, job.pct = CANCELLED, "Skipped", None
            job.finished_at = _now()
            job._cancel.set()
        forgot = False
        if gone and self._store is not None:
            forgot = self._store.forget(job.id)
        if not forgot and self._store is not None:
            self._save(job)                  # it ran something, or the store said no: kept
        _end_prompts(job.id, why="taken back by its batch before it ran")
        self._room_may_exist()
        return True

    def remove(self, job_ids) -> list[str]:
        """"Remove from list" (owner 2026-11-04): these FINISHED jobs leave
        Make's running list for good; their results in Made stay. A job still
        waiting or running is left (cancel or pause it first). Returns the ids
        removed."""
        out = []
        for jid in job_ids:
            job = self.get(str(jid))
            if job is None or job.state in ACTIVE:
                continue
            job.removed = True
            if self._store is not None:
                self._store.save(job)       # an existing row keeps its owner
            out.append(job.id)
        return out

    def wait_idle(self, timeout: float = 5.0) -> bool:
        """Test helper: block until nothing is waiting or running."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self._lock:
                if not any(j.state in ACTIVE for j in self._jobs.values()):
                    return True
            time.sleep(0.01)
        return False

    def run_and_wait(self, *, timeout: float = 900.0, poll: float = 0.5,
                     on_progress: Optional[Callable[[MakeJob], None]] = None,
                     **request) -> MakeJob:
        """Queue one request and wait for it to finish (or ``timeout``).

        The one ability-call path chat uses (p5, C4): the same line, engines,
        runners and recipes as the Make page. Raises :class:`NotReady` as
        :meth:`submit` does; a timeout leaves the job running and returns it
        (``state`` still ``waiting``/``running``) — it lands in Made anyway.
        """
        job = self.submit(**request)
        end = time.monotonic() + timeout
        seen = None
        while job.state in ACTIVE and time.monotonic() < end:
            if on_progress is not None and (job.state, job.message, job.pct) != seen:
                seen = (job.state, job.message, job.pct)
                try:
                    on_progress(job)
                except Exception:  # noqa: BLE001 — a progress sink never stops the job
                    pass
            time.sleep(poll)
        return job

    # -- internals
    def _map(self) -> dict:
        if self._ability_map is not None:
            return self._ability_map()
        from okuro.ai_models.abilities import ability_map

        return ability_map()

    def set_held(self, job_ids) -> None:
        """K1 (owner 2026-11-24, plan item 5): ``job_ids`` = the jobs of this
        line whose load their run's WRITING holds — the slice loop reads it
        every look and says so here. Such a job keeps its worker waiting at
        the runtime's door, so it does not count against the pool: one more
        worker may run per held job (bounded by how many are held), and an
        extra one ends once fewer are held. No timer: the loop's look and the
        held job's own end are the events."""
        ids = {str(j) for j in job_ids or ()}
        with self._lock:
            if ids == self._held:
                return
            self._held = ids
        self._ensure_worker()
        self._wake.set()

    def _held_n(self) -> int:
        """How many held jobs are still being made (call under the lock)."""
        return sum(1 for jid in self._held
                   if (j := self._jobs.get(jid)) is not None and j.state == RUNNING)

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._max_workers <= 0:
                from okuro.inference.comfy_revisions import visible_gpus

                self._max_workers = max(1, len(visible_gpus()))
            live = {i: t for i, t in self._slots.items() if t.is_alive()}
            self._slots = live
            busy = sum(1 for j in self._jobs.values()
                       if j.state == RUNNING or j.state == WAITING and not j.paused)
            # a job its writing holds does not take a place of the pool (K1)
            pool = self._max_workers + self._held_n()
            want = min(pool, max(1, busy))
            for slot in range(pool):
                if len(self._slots) >= want:
                    break
                if slot in self._slots:
                    continue
                t = threading.Thread(target=self._loop, args=(slot,),
                                     name=f"okuro-make-{slot}", daemon=True)
                self._slots[slot] = t
                t.start()

    def _cancel_probe_for(self, job: MakeJob) -> Optional[Callable[[], bool]]:
        """How a job this line runs hears a cancel made in another process:
        the store's durable flag, read at most every :data:`CANCEL_PROBE_S`."""
        store = self._store
        if store is None:
            return None
        last = [float("-inf")]

        def probe(*, at_once: bool = False) -> bool:
            now = time.monotonic()
            if not at_once and now - last[0] < CANCEL_PROBE_S:
                return False
            last[0] = now
            return store.cancel_requested(job.id)
        return probe

    def _due(self, job: MakeJob, now: float) -> bool:
        return (job.state == WAITING and not job._held and not job.paused
                and (job.retry_at is None or job.retry_at <= now))

    def _others_due(self, job: MakeJob) -> bool:
        """Whether another job of this line, on ANOTHER model, could start now
        — the only case where handing ``job`` back frees its worker for useful
        work (comfy.hand_back_when). A job of the same model needs the same
        room, so it never counts."""
        now = time.time()
        with self._lock:
            return any(o is not job and o.engine != job.engine and self._due(o, now)
                       for o in self._jobs.values())

    def _take(self) -> Optional[MakeJob]:
        """The next waiting job that is due, taken (RUNNING) under the lock —
        two workers never take the same one. A job waiting for GPU room is
        skipped until its ``retry_at``: it keeps its place in line, and a job
        behind it that fits elsewhere runs meanwhile."""
        now = time.time()
        with self._lock:
            for jid in self._order:
                job = self._jobs[jid]
                if self._due(job, now):
                    job.state = RUNNING
                    # ever taken: stamped before any work, saved by _run's
                    # first save (nothing runs before it)
                    job.taken_at = job.taken_at or _now()
                    return job
        return None

    def _idle_wait(self) -> float:
        """How long an idle worker sleeps: until the first GPU-waiting job is
        due (a submit or a finished job wakes it sooner), at most 30 s."""
        now = time.time()
        with self._lock:
            due = [j.retry_at for j in self._jobs.values()
                   if j.state == WAITING and j.retry_at is not None]
        return max(0.05, min([30.0, *(t - now for t in due)]))

    def _room_may_exist(self) -> None:
        """A job of this line ended: the room it held may be free, so every
        job waiting for GPU room asks again now."""
        woke = False
        with self._lock:
            for job in self._jobs.values():
                if job.state == WAITING and job.retry_at is not None:
                    job.retry_at = None
                    woke = True
        if woke:
            self._wake.set()

    def _back_in_line(self, job: MakeJob) -> None:
        """Pause reached a run whose shot still waited for its GPU turn
        (:func:`withdrawn_of`): nothing of it ran, so the job is WAITING again
        in its place — paused until Resume, which asks for the GPU anew (a new
        request). What it kept before (a count's earlier takes) stays kept."""
        job.state, job.pct, job.retry_at, job.gpu_wait = WAITING, None, None, None
        job.message = "Paused" if job.paused else "Waiting in line"
        job.started_at = job.wall_s = job.start_s = job.prep_s = job.cold = None
        job.error = job.error_class = job.error_cause = None
        log.info("make %s %s: paused before its shot reached the GPU — back in line, %s",
                 job.ability, job.id, "paused" if job.paused else "due again")

    def _wait_for_gpu(self, job: MakeJob, wait: dict) -> None:
        """The run was refused for GPU room: back to WAITING — its words, its
        written prompt, settings and place in line kept — until it is due."""
        ex = wait.get("explain") or {}
        tries = int((job.gpu_wait or {}).get("tries") or 0) + 1
        delay = (GPU_SKIPPED_RETRY_S if wait.get("skipped")
                 else GPU_BUSY_RETRY_S if ex.get("busy")
                 else GPU_RETRY_S[min(tries, len(GPU_RETRY_S)) - 1])
        says = gpu_wait_says(wait)
        job.gpu_wait = {"since": (job.gpu_wait or {}).get("since") or _now(), "tries": tries,
                        "says": says, "gpu": ex.get("gpu"), "need_gb": ex.get("need_gb"),
                        "usable_gb": _usable_gb(ex) if ex else None,
                        "error": str(wait.get("text") or "")[:500]}
        job.retry_at = time.time() + delay
        # the same model needs the same room: its other jobs wait behind this
        # one (one after another), never each in the GPU queue on its own
        with self._lock:
            for other in self._jobs.values():
                if (other is not job and other.state == WAITING and other.engine == job.engine
                        and (other.retry_at or 0.0) < job.retry_at):
                    other.retry_at = job.retry_at
        job.state, job.message, job.pct = WAITING, says, None
        job.started_at = job.wall_s = job.start_s = job.prep_s = job.cold = None
        job.error = job.error_class = job.error_cause = None
        log.info("make %s %s waits for GPU room (try %d, again in %.0f s): %s",
                 job.ability, job.id, tries, delay, wait.get("text"))

    def _write_ahead(self, job: MakeJob, runner, progress) -> None:
        """"More of this" with a count: before the first take of a group runs,
        every take still waiting gets its prompt written — this one first,
        then the others in order — the way a list run writes every prompt
        first, through the SAME pipeline (media/prompts_ahead: each take
        written, then checked as its run checks it, then ready — one take at
        a time while the GPU broker records no eviction, in chunks while it
        does). A take whose prompt is being written is not taken (``_held``);
        each is released as soon as its words passed, so another worker can
        start it, and the bar counts "Prompts written k of N". A take whose
        prompt the check refused fails at once (owner 2026-11-04: shown
        refused right away, the others go on); one whose writing fails keeps
        no words: its own run writes them and fails with the reason. This
        take's own failure fails its run. Only the generic runner writes
        prompts. The views of one Make views set with a shared prompt are a
        group too (:func:`_ahead_group`)."""
        from okuro.media import module_runner as MR
        from okuro.media.prompts_ahead import Step, stream_prompts

        from okuro.extensions.isolation import active as isolated

        group = _ahead_group(job)
        if not group or runner is not MR.run_module or job._written is not None:
            return
        # only inside an isolation is a prompt checked before it is made
        checks = isolated()
        with self._lock:
            mates = [self._jobs[j] for j in self._order
                     if _ahead_group(self._jobs[j]) == group
                     and self._jobs[j].state == WAITING and self._jobs[j]._written is None]
            for m in mates:
                m._held = True
        takes = [job, *mates]
        own: list = []                              # this take's failure: fails its run
        written = [0]

        def release(m: MakeJob) -> None:
            if m is not job:
                m._held = False
                self._wake.set()

        def draft(m: MakeJob, _carried) -> dict:
            if m is not job and (m._cancel.is_set() or m.state != WAITING):
                raise _TakeGone()
            if m.taken_at is None:
                # ever taken: its prompt is about to be written — its own work,
                # stamped and saved before it starts
                with self._lock:
                    m.taken_at = m.taken_at or _now()
                self._save(m)
            m._prompt = "writing"
            step = MR.draft_prompt(m)
            m._prompt = "written"             # prompt ready, its check ahead
            return step

        def check(m: MakeJob, step: dict) -> dict:
            if checks:
                m._prompt = "checking"        # Make's batch view: its step now
            MR.check_prompt(m, step)
            return step

        def keep(m: MakeJob, _step: dict) -> None:
            # owner 2026-11-06: writing prompt, prompt ready, checking, checks pass
            m._prompt = "passed" if checks else "written"
            written[0] += 1
            progress(f"Prompts written {written[0]} of {len(takes)}", None)
            release(m)

        def dropped(m: MakeJob, step: str, exc: BaseException) -> None:
            m._prompt = None
            if m is job:
                own.append(exc)
            elif step == "check":
                self._refused_ahead(m, exc)
            elif not isinstance(exc, _TakeGone):
                # its own run writes and says why
                log.info("make %s: prompt of take %s not written ahead: %s", job.ability,
                         (m.variant or {}).get("index"), exc)
            release(m)

        try:
            progress(f"Prompts written 0 of {len(takes)}", None)
            for line in stream_prompts(takes, [Step("draft", draft), Step("check", check)],
                                    keep=keep, dropped=dropped,
                                    stop=lambda: bool(own) or job._cancel.is_set(),
                                    name=f"make {job.id} prompts"):
                log.info("%s", line)
        finally:
            for m in mates:
                m._held = False
            self._wake.set()
        if own:
            raise own[0]

    def _refused_ahead(self, job: MakeJob, exc: BaseException) -> None:
        """A take whose prompt the check refused while it was written ahead
        fails NOW, saying the check's own words (owner 2026-11-04) — it is
        never taken."""
        from okuro.media.prompts_ahead import REFUSED_AHEAD

        with self._lock:
            if job.state != WAITING:
                return
            job.state, job.error = FAILED, f"{REFUSED_AHEAD}{exc}"
            job.error_class, job.error_cause = failure_class(exc), failure_cause(exc)
            job.message = "Could not finish this one"
            job.finished_at, job.retry_at, job.paused = _now(), None, False
        log.info("make %s: take %s refused before it was made: %s", job.ability,
                 (job.variant or {}).get("index"), exc)
        self._save(job)
        self._room_may_exist()

    def _loop(self, slot: int = 0) -> None:
        from okuro.inference.comfy import hand_back_when, preferred_slot

        with preferred_slot(slot if self._max_workers > 1 else None):
            while True:
                if slot >= self._max_workers:
                    with self._lock:
                        # an extra worker (K1) ends once the held wait it stands
                        # in for is over — before it takes another job
                        if slot >= self._max_workers + self._held_n():
                            self._slots.pop(slot, None)
                            return
                job = self._take()
                if job is None:
                    self._wake.wait(timeout=self._idle_wait())
                    self._wake.clear()
                    with self._lock:
                        # Decided under the lock submit appends under, so a
                        # request can never land between "nothing waits" and exit.
                        # A paused job waits for Resume, which starts a worker.
                        if not any(j.state == WAITING and not j.paused
                                   for j in self._jobs.values()):
                            self._slots.pop(slot, None)
                            return      # idle: the next submit starts a worker again
                    continue
                # a run that could only queue behind a busy runtime goes back
                # in line when another job of the line could use a free card
                with hand_back_when((lambda j=job: self._others_due(j))
                                    if self._max_workers > 1 else None):
                    self._run(job)

    def _run_chain(self, job: MakeJob, progress) -> None:
        """draw-first: run the steps of ``job.chain`` before the job's own
        Module, here in its worker — each one a Make of its Module through this
        queue's own checks (:meth:`_prepare`: the scope, the isolation's input
        check, the Quick pick), fed the request's words or the item the step
        before made. Each result keeps its make record and lands in Made: the
        user asked for it (a step okuro needed for its own reading is the
        reader's, D10). A step that made its item keeps it — a GPU wait runs
        the rest only. The last item fills the port the chain was planned for.
        The job's words are NEVER rewritten (they stay as typed — owner rule,
        test_make_user_words): words a step makes go to the NEXT step only, as
        that step's own ``words`` (a separate field); a chain never hands words
        to the job's own Module (chain_plan plans none)."""
        plan = job.chain
        if not plan:
            return
        steps = plan.get("steps") or []
        prev, prev_media = None, plan.get("start")
        total = len(steps) + 1
        for i, step in enumerate(steps):
            if step.get("asset"):
                prev, prev_media = step["asset"], step["to"]
                continue
            settings = {}
            if step["from"] == "text":
                if prev is not None and not step.get("words"):
                    # the words the step before made: this step's own input, never the job's
                    step["words"] = _made_text(prev) or None
            else:
                settings[step["port"]] = prev
            words = step.get("words") or job.words
            at = (f"Step {i + 1} of {total} · {step.get('name') or step['module']} makes "
                  f"{_said_media(step['to'])}")
            progress(at, None)
            sub = self._prepare(ability=step["module"], words=words, quality="quick",
                                settings=settings or None)
            sub.origin, sub.derived = job.origin, job.derived
            sub._cancel, sub._cancel_probe = job._cancel, job._cancel_probe
            runner = self._runner_of(sub)
            if runner is None:
                raise RuntimeError(f"{step.get('name') or step['module']} cannot be made here yet")
            ids = list(runner(sub, lambda m, p=None, at=at: progress(f"{at} · {m}" if m else at, p)))
            if not ids:
                raise RuntimeError(f"{step.get('name') or step['module']} made nothing, "
                                   f"so this cannot go on")
            if sub.served != "made":
                for aid in ids:
                    _attach_recipe(aid, sub)
            step["asset"], step["engine"] = ids[0], sub.engine
            self._save(job)
            prev, prev_media = ids[0], step["to"]
        if prev_media == "text":
            # never planned (chain_plan): the job's words stay as typed
            raise RuntimeError("this chain would hand words to the Module itself — okuro does not "
                               "rewrite a request's words")
        job.settings = {**(job.settings or {}), plan["port"]: prev}
        progress(f"Step {total} of {total} · {plan.get('name') or job.ability} makes "
                 f"{_said_media(plan.get('makes'))}" if plan.get("makes")
                 else f"Step {total} of {total} · {plan.get('name') or job.ability}", None)

    def _runner_of(self, job: MakeJob) -> Optional[Runner]:
        """A job whose Recipe is a data one (live or pinned) runs through the
        generic runner — for EVERY Module, before any code runner (Onboarding
        v2 P1); else the Module's own code runner, or the generic one for a
        data-only Module (which refuses without a Recipe). A produce engine
        with neither — a removed builder's Recipe, or none — is refused with
        :func:`run_refusal` (a job queued before the builders left)."""
        from okuro.media.module_runner import run_module

        if graph_recipe(job.ability, job.engine, job.recipe_pin) is not None:
            return run_module
        if job.changes:
            # a note only a translating data Recipe can work in (submit checked;
            # a job resumed after its Recipe changed meets it here)
            from okuro.inference.recipe_translator import NO_TRANSLATOR

            return _refused(f"{job.ability} on this engine {NO_TRANSLATOR}")
        if data_module(job.ability, drafts=bool(job.recipe_pin)):
            return run_module            # a data-only Module (R7) without a Recipe: it refuses
        runners = self._runners or RUNNERS
        refusal = run_refusal(job.ability, job.engine, job.recipe_pin, runners=runners)
        if refusal:
            return _refused(refusal)
        return runners.get(job.ability)

    def _run(self, job: MakeJob) -> None:
        # what asked for it may have ended while it waited (in line, for GPU
        # room, paused): then it is not started — the takeover's rule, here
        # for a job this process already holds
        job._cancel_probe = self._cancel_probe_for(job)
        ended = owner_ended(job) or ("it was cancelled" if job.cancelled(at_once=True) else None)
        if ended:
            _end_with_owner(job, ended)
            self._save(job)
            log.info("make job %s (%s) not started: %s", job.id, job.ability, ended)
            self._room_may_exist()
            return
        job.state, job.started_at, job.message = RUNNING, _now(), "Starting"
        self._save(job)
        try:
            job.cold = not (self._loaded or engine_loaded)(job.ability, job.engine)
        except Exception:  # noqa: BLE001 — unknown: not recorded
            job.cold = None
        t0 = self._clock()
        handoff: list[float] = []

        def progress(message: str, pct: Optional[int] = None) -> None:
            job.message = message or job.message
            if pct is not None:
                job.pct = max(0, min(100, int(pct)))
            # The engine's start is counted from the moment the runner hands
            # it the work — the prompt step before it (a cloud translator:
            # 4-6 s MEASURED) is prep_s, never an engine start.
            if message == ENGINE_HANDOFF and not handoff:
                handoff.append(self._clock())
                job.prep_s = round(handoff[0] - t0, 1)
            # The engine is loaded and working at the first sampling step
            # (pictures, clips) or the first "Generating…" (text).
            # pct > 0: ComfyUI can report step 0 while weights still load.
            if job.start_s is None and ((pct or 0) > 0 or (pct is None and message == "Generating…")):
                job.start_s = round(self._clock() - (handoff[0] if handoff else t0), 1)
            self._save(job, force=False)

        try:
            runner = self._runner_of(job)
            if runner is None:
                raise RuntimeError(f"{job.ability} cannot be made here yet")
            self._write_ahead(job, runner, progress)
            # why its gateway calls ask (the GPU page): the Module it makes —
            # an inner step names its own (writing a prompt, translating)
            from okuro.assets import store as _store
            from okuro.bridge.local import asking_for

            # each result as its engine run returns it (owner 2026-11-17)
            job._on_kept = lambda kept: self._kept(job, kept)
            # a make okuro asked for its own use: what it stores is derived
            # from the moment it is inserted (D10 = B)
            from okuro.inference.gpu_policy import job_priority

            with asking_for(purpose_of(job.ability)), _store.deriving(job.derived), \
                    job_priority(job.priority):
                self._run_chain(job, progress)
                ids = runner(job, progress)
            job.wall_s = round(self._clock() - t0, 1)
            job.asset_ids = list(ids)
            if job.derived and job.served != "made":
                # and every result it answers with — one a runner stored outside
                # this thread too; never an existing item it was served (that
                # one is the user's)
                for aid in job.asset_ids:
                    _store.mark_derived(aid, job.derived)
            if job.served == "cache" and job.start_s is None:
                job.start_s = 0.0           # nothing had to start: the cache answered
            if job.served != "made":
                # an identical request's existing item keeps ITS record
                for aid in job.asset_ids:
                    _attach_recipe(aid, job)
            elif job.compare:
                # ... and joins this job's compare (model shelf M2): the group
                # shows every model it asked for
                _join_served(job)
            job.state, job.pct = DONE, 100
            job.message = "Already made — here it is" if job.served == "made" else "Done"
            if job._left > 0 and not job._cancel.is_set():
                self._rest_later(job)
        except Exception as exc:  # noqa: BLE001 — surfaced on the job
            job.wall_s = round(self._clock() - t0, 1)
            cancelled = job.cancelled(at_once=True)
            back = not cancelled and withdrawn_of(exc)
            wait = None if cancelled or back else gpu_wait_of(exc)
            if cancelled:
                job.state, job.message = CANCELLED, "Cancelled"
            elif back:
                self._back_in_line(job)           # paused before it started: a queue state
            elif wait is not None:
                self._wait_for_gpu(job, wait)     # a queue state, not a failure
            else:
                from okuro.inference.wait_reason import reason_of

                log.warning("make %s failed: %s", job.ability, exc)
                job.state, job.error = FAILED, str(exc)
                job.error_class = failure_class(exc)
                job.error_cause = failure_cause(exc)
                job.error_reason = reason_of(exc)
                job.message = "Could not finish this one"
        finally:
            if job.state != WAITING:
                job.finished_at = _now()
                job.retry_at = None
                job.paused = False          # nothing of it is left to hold
            self._save(job)
            if job.state != WAITING:
                self._room_may_exist()
            else:
                self._wake.set()
        self._after(job)

    def _after(self, job: MakeJob) -> None:
        """What acts on a job that ENDED, in its own scope (this queue's): a view
        of a Make views set adds itself to the kept person, tells the per-view
        hooks and starts the next view of a chain (media/views.after_job). Never
        raises: the job is over either way."""
        if not job.views or job.state not in (DONE, FAILED, CANCELLED):
            return
        try:
            from okuro.media.views import after_job

            after_job(job, self)
        except Exception as exc:  # noqa: BLE001 — the result exists regardless
            log.warning("views of %s: %s", job.id, exc)


def _ahead_group(job: MakeJob) -> Optional[str]:
    """The group whose prompts :meth:`MakeQueue._write_ahead` writes together, in
    order, before the first runs: the takes of one "More of this" count
    (``variant.group``), or the views of one Make views set whose prompt is
    shared (``views.set``, media/views) — the first writes it, every other view
    reuses it from the memo, so the writer is asked ONCE even with two workers.
    None for every other job."""
    group = (job.variant or {}).get("group")
    if group:
        return f"variant:{group}"
    v = job.views or {}
    if v.get("set"):
        from okuro.media.views import shares_prompt

        if shares_prompt(v):
            return f"views:{v['set']}"
    return None


def _views_record(views: Optional[dict], *, plan: bool = False) -> Optional[dict]:
    """A Make views job's record — its place in its set (media/views.record_of;
    ``plan`` adds the set's sides, picture and kept thing for a page); None for
    every other job."""
    if not views:
        return None
    from okuro.media.views import record_of

    return record_of(views, plan=plan)


def recipe_of(job: MakeJob) -> dict:
    """What Make again needs, and what the Made detail line shows."""
    return {
        "words": job.words, "ability": job.ability, "engine": job.engine,
        "quality": job.quality, "seed": job.seed, "settings": job.settings,
        "wall_s": job.wall_s, "made_at": job.finished_at or _now(),
        **timings_of(job),
        "mode": job.mode, "from_asset": job.from_asset,
        **({"changes": list(job.changes)} if job.changes else {}),
        # camera v1: the request's own field, kept with the request record so every
        # re-run reads it from ONE place (:func:`camera_of`); only when one was set
        **({"camera": dict(job.camera)} if job.camera else {}),
    }


def timings_of(job: MakeJob) -> dict:
    """One run's MEASURED times: ``prep_s`` (before the engine hand-off),
    ``start_s`` (hand-off -> the engine works), ``run_s`` (the work: the rest
    of the wall time), ``cold`` and ``served`` (:attr:`MakeJob.served`)."""
    run_s = None
    if job.wall_s is not None and job.start_s is not None:
        run_s = round(max(0.0, job.wall_s - (job.prep_s or 0.0) - job.start_s), 1)
    out = {"start_s": job.start_s, "cold": job.cold, "run_s": run_s, "prep_s": job.prep_s}
    if job.served:
        out["served"] = job.served
    # a ComfyUI run's passes and its decode + save, measured (finish_of reads them)
    if job.sample_s is not None and job.finish_s is not None:
        out["sample_s"], out["finish_s"] = job.sample_s, job.finish_s
    return out


#: How many past runs :func:`finish_of` reads, newest first.
FINISH_LOOK = 10


def finish_of(job, *, past: Optional[Callable[..., list]] = None) -> Optional[dict]:
    """The MEASURED finishing share of this job's shape (owner 2026-11-17:
    "measured share" — the bar keeps moving while a video is decoded and
    saved): ``{"share", "seconds", "n"}`` = the median part of a run its
    decode + save took, and their median seconds, over this computer's past
    results of the same model, quality and request knobs (the ones
    :func:`estimate` matches: shape, seconds), each with both parts measured
    (:func:`timings_of`). None when no such run was ever measured — the bar
    then holds at 99 % while the result is written. Never raises."""
    try:
        s = dict(job.settings or {})
        recipes = (past or _past_walls)(job.ability, job.engine, s)
        q = _quality(job.quality)
        same = [r for r in recipes if not r.get("served")
                and _quality(r.get("quality")) == q
                and all((r.get("settings") or {}).get(k) == s.get(k) for k in ("shape", "seconds"))
                and isinstance(r.get("sample_s"), (int, float))
                and isinstance(r.get("finish_s"), (int, float))
                and r["sample_s"] + r["finish_s"] > 0][:FINISH_LOOK]
        if not same:
            return None
        shares = [r["finish_s"] / (r["sample_s"] + r["finish_s"]) for r in same]
        return {"share": round(statistics.median(shares), 3),
                "seconds": round(statistics.median(r["finish_s"] for r in same), 1),
                "n": len(same)}
    except Exception as exc:  # noqa: BLE001 — unknown: the bar holds at 99 %
        log.debug("finishing share unknown: %s", exc)
        return None


#: The Module-level user parameters a Make job carries (everything else in
#: job.settings is the request record, not a knob the user set).
_USER_KEYS = ("seconds", "shape", "count", "image", "audio", "engine")


def run_of(job: MakeJob, asset: Optional[dict] = None) -> dict:
    """``meta.run`` (okuro-produce R3): the Recipe that ran, the values the
    SUBMITTED graph carried, and the facts of the saved file — next to
    ``meta.recipe`` (the request record), which stays exactly as it is."""
    from okuro.inference.run_record import build_run, probe_output

    output: dict = {}
    if asset is not None:
        try:
            from okuro.assets import store

            path = store.resolve_file(asset)
            kind = {"image": "image", "video": "video", "audio": "audio",
                    "3d": "3d"}.get(asset.get("kind") or "")
            if path is not None and kind:
                output = probe_output(path, kind)
        except Exception as exc:  # noqa: BLE001 — a probe never fails the record
            output = {"error": str(exc)[:200]}
    s = job.settings or {}
    return build_run(
        run_meta=job._run_meta, module=job.ability, quality=job.quality,
        model_ref=job.engine,
        # the knobs of a make, and every format knob the Module's row names (a
        # test run's format values, a length asked): recorded as run
        user_params={k: s[k] for k in (*_USER_KEYS, *(
            n for n in format_params(_module_row(job.ability)) if n not in _USER_KEYS))
                     if s.get(k) is not None},
        output=output,
        tweak={"tweak_of": job.tweak_of, "tweak_words": job.tweak_words,
               "tweak_group": job.tweak_group},
        timings={"wall_s": job.wall_s, **timings_of(job)}, set_row=job.set_row,
        pick=pick_record(job.pick), compare=job.compare, changes=job.run_changes,
        views=_views_record(job.views))


def _join_served(job: MakeJob) -> None:
    """A job of a compare that Made answered with an item it already had
    (an identical request, ``served: "made"``): that item joins the job's
    compare at the job's place (``made.join_compare``). Best effort: the
    result exists either way."""
    from okuro.media.made import join_compare

    for aid in job.asset_ids:
        try:
            join_compare(aid, job.compare)
        except Exception as exc:  # noqa: BLE001 — the job is done regardless
            log.warning("%s did not join compare %s: %s", aid, (job.compare or {}).get("group"),
                        exc)


def _attach_recipe(asset_id: str, job: MakeJob) -> None:
    try:
        from okuro.assets import store

        patch: dict = {"recipe": recipe_of(job), "made_with": "make"}
        try:
            patch["run"] = run_of(job, store.get_asset(asset_id))
        except Exception as exc:  # noqa: BLE001 — meta.recipe is stored regardless
            log.warning("run record not built for %s: %s", asset_id, exc)
        store.update_meta(asset_id, patch)
    except Exception as exc:  # noqa: BLE001 — the result exists even if this fails
        log.warning("recipe not stored for %s: %s", asset_id, exc)


# --- runners (one per ability) ------------------------------------------------

def _run_cloud_picture(job: MakeJob, progress) -> list[str]:
    """Q6 — Draw on the cloud picture engine the old Studio used."""
    from okuro.inference import comfy_presets as cp
    from okuro.inference import gen_tools

    choice, resolved = gen_tools.choice_for(CLOUD_DRAW_STYLE, gen_tools._CLOUD_MODEL_ID)
    if not resolved or resolved.get("engine") != cp.ENGINE_CLOUD:
        raise RuntimeError("the cloud picture engine is not available")
    spec = cp.resolve(CLOUD_DRAW_STYLE, choice=choice)
    r = gen_tools.run_from_cloud_preset(
        job.words, spec,
        on_progress=lambda ev: progress(ev.get("message") or "Working", ev.get("pct")))
    ids = r.get("asset_ids") or []
    if not ids:
        raise RuntimeError("the picture did not come back")
    return ids


#: Draw's code runner is the cloud route only: a picture on THIS computer is
#: its engine's data Recipe's run (the generic runner).
_run_cloud_picture.engines = (CLOUD_DRAW,)


def film_starts_from_picture(row: dict, engine: Optional[str]) -> bool:
    """Does the Film engine that would run start from a picture here? Only
    when its data Recipe declares a mode that takes a picture (Onboarding v2
    P1); an engine without one claims nothing (no family builder to ask)."""
    if not engine or engine == CLOUD_DRAW:
        return False
    try:
        from okuro.ai_models import recipes as R

        rec = graph_recipe(str(row.get("id") or ""), engine)
        return bool(rec is not None and R.takes_picture(rec))
    except Exception:  # noqa: BLE001
        return False


#: Recipe settings Speak applies — ``peer.delivery.tts.synth`` kwargs.
SPEAK_APPLIES = ("speed", "voice", "lang")


def _run_speak(job: MakeJob, progress) -> list[str]:
    from okuro.assets import store
    from okuro.peer.delivery import tts

    engine = (job.engine or "").split(":", 1)[-1] or None
    rs = _recipe_settings(job, applies=SPEAK_APPLIES)
    kwargs = {k: rs[k] for k in SPEAK_APPLIES if rs.get(k) is not None}
    _executed(job, "tts.synth", {"engine": engine, "role": "narrator",
                                 **_applied(tts.synth, kwargs, SPEAK_APPLIES)})
    progress("Reading it aloud", None)
    samples, sr = tts.synth(job.words, engine=engine, role="narrator", **kwargs)
    import soundfile as sf

    buf = io.BytesIO()
    sf.write(buf, samples, sr, format="MP3")
    duration = round(len(samples) / float(sr or 24_000), 1)
    job.settings = {**job.settings, "duration_s": duration}
    row = store.register_asset(
        kind="audio", source="studio", folder="voice", data=buf.getvalue(),
        mime="audio/mpeg", title=job.words[:120],
        meta={"duration": duration}, tags=["voice", "make"])
    return [row["id"]]


#: Sampling a llama server takes in the OpenAI-compatible body (llama.cpp
#: server: temperature/top_p/top_k/min_p/repeat_penalty/max_tokens/seed and
#: the OpenAI penalties) — what Write and See apply from their Recipe.
LLAMA_SAMPLING = ("top_p", "top_k", "min_p", "repeat_penalty", "frequency_penalty",
                  "presence_penalty", "max_tokens")
#: Recipe settings Write applies (text_serve.generate_text).
WRITE_APPLIES = ("temperature", "system_prompt") + LLAMA_SAMPLING


def _llama_params(rs: dict) -> tuple[dict, dict]:
    """Recipe settings -> (``temperature``/``system_prompt`` given, sampling)."""
    top = {k: rs[k] for k in ("temperature", "system_prompt") if rs.get(k) is not None}
    sampling = {k: rs[k] for k in LLAMA_SAMPLING if rs.get(k) is not None}
    return top, sampling


def _run_write(job: MakeJob, progress) -> list[str]:
    from okuro.assets import store
    from okuro.inference.text_serve import generate_text

    rs = _recipe_settings(job, applies=WRITE_APPLIES)
    top, sampling = _llama_params(rs)
    # a seed on every run: the same-seed tweak re-run asks for it again
    sampling["seed"] = _seed(job)
    _executed(job, "text_serve.generate_text",
              {**_applied(generate_text, top, ("temperature", "system_prompt")), **sampling})
    progress("Writing", None)
    r = generate_text(job.engine, job.words, on_status=lambda m: progress(m, None),
                      timeout=600, sampling=sampling, **top)
    if not r.get("success"):
        raise RuntimeError(r.get("error") or "writing failed")
    text = (r.get("text") or "").strip()
    row = store.register_asset(
        kind="text", source="studio", folder="writing", data=text.encode("utf-8"),
        mime="text/markdown", title=job.words[:120], tags=["text", "make"])
    return [row["id"]]


#: What See answers when no question comes with the picture.
SEE_DEFAULT_QUESTION = "Describe this picture."
#: See's answer length when its Recipe sets no ``max_tokens`` (was fixed).
SEE_MAX_TOKENS = 1024
#: Recipe settings See applies (the chat-completions body).
SEE_APPLIES = WRITE_APPLIES


def _picture_data_uri(asset_id: str) -> str:
    import base64

    from okuro.assets import store

    row = store.get_asset(asset_id)
    if not row or row.get("kind") != "image":
        raise RuntimeError("See needs a picture")
    path = store.resolve_file(row)
    if path is None:
        raise RuntimeError("the picture's file is gone")
    mime = row.get("mime") or "image/png"
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def _run_see(job: MakeJob, progress) -> list[str]:
    """See: this computer's vision engine looks at a picture and answers.

    Through the local gateway (one address, the GPU queue, first-use start),
    the picture as an image part of the message. The answer is kept in Made
    as text, its recipe pointing at the picture (``from_asset``)."""
    import httpx

    from okuro.assets import store
    from okuro.bridge.local_agent import gateway_url

    image_id = (job.settings or {}).get("image")
    if not image_id:
        raise RuntimeError("See needs a picture")
    job.from_asset = job.from_asset or image_id
    question = job.words or SEE_DEFAULT_QUESTION
    rs = _recipe_settings(job, applies=SEE_APPLIES)
    top, sampling = _llama_params(rs)
    params = {"max_tokens": SEE_MAX_TOKENS, **sampling, "seed": _seed(job)}
    if top.get("temperature") is not None:
        params["temperature"] = top["temperature"]
    _executed(job, "gateway /v1/chat/completions",
              {**params, **({"system_prompt": top["system_prompt"]}
                            if top.get("system_prompt") else {})})
    progress("Looking at the picture", None)
    messages = ([{"role": "system", "content": top["system_prompt"]}]
                if top.get("system_prompt") else [])
    messages.append({"role": "user", "content": [
        {"type": "text", "text": question},
        {"type": "image_url", "image_url": {"url": _picture_data_uri(image_id)}}]})
    body = {"model": job.engine, "stream": False, **params, "messages": messages}
    from okuro.bridge.local import READY_HEADER, READY_ROUNDS, purpose_headers, wait_ready

    for _round in range(READY_ROUNDS):
        # phase 1: the GPU grant (patient, kept alive); 900 s then bounds the answer
        ready = wait_ready(gateway_url(), job.engine)
        if ready is not None and ready.get("state") != "ready":
            raise RuntimeError(f"See could not answer ({ready.get('status')}): "
                               f"{(ready.get('error') or {}).get('message') or 'no GPU grant'}")
        r = httpx.post(f"{gateway_url()}/v1/chat/completions", json=body, timeout=900.0,
                       headers={**purpose_headers(),   # why okuro asks (the GPU page)
                                **({READY_HEADER: "1"} if ready is not None else {})})
        if not (ready is not None and r.status_code == 409 and "not_ready" in r.text):
            break
    if r.status_code >= 400:
        raise RuntimeError(f"See could not answer ({r.status_code})")
    progress("Generating…", None)
    msg = ((r.json().get("choices") or [{}])[0].get("message") or {})
    text = (msg.get("content") or "").strip()
    if not text:
        raise RuntimeError("See gave no answer")
    row = store.register_asset(
        kind="text", source="studio", folder="writing", data=text.encode("utf-8"),
        mime="text/markdown", title=question[:120], tags=["text", "make", "see"],
        meta={"from_asset": image_id})
    return [row["id"]]


def _seed(job: MakeJob) -> int:
    if job.seed is None:
        job.seed = int.from_bytes(os.urandom(4), "big")
    return int(job.seed)


def _pin_for_levers(ability: str, engine: Optional[str], pinned_rec: Optional[dict],
                    lever_values: dict, *, mode: Optional[str] = None) -> dict:
    """The Recipe version a job with ``lever_values`` runs — the pinned one,
    else the live Recipe of ``engine`` — after checking the values against its
    levers on the graph of the run's ``mode``. Returned as the job's pin: the
    version checked is the version run."""
    from okuro.ai_models import recipes as R
    from okuro.inference import lever_values as LV

    rec = pinned_rec
    if rec is None:
        rec = R.recipe_for(ability, None, engine or "") if engine else None
        if rec is None:
            raise LV.LeverError(f"{ability} has no Recipe with levers on this engine")
    try:
        view = R.for_mode(rec, mode)
    except R.RecipeError as exc:
        raise LV.LeverError(str(exc)) from exc
    LV.validate(view, lever_values)
    return {"id": rec["id"], "version": rec["version"]}


def _recipe_settings(job: MakeJob, *, applies: Optional[tuple] = None) -> dict:
    """The live Recipe's settings for this Module x engine at the job's
    quality, with the job's ``lever_values`` laid over them (levers W1-runs).
    Records which Recipe ran, ``levers`` and the settings this runner has no
    place for (``unapplied``, against ``applies``) on the job. {} when the
    engine has no live Recipe (the runner's own defaults run — no code writes
    a Recipe, Onboarding v2 P5) or no Recipe store is reachable; lever values
    without a Recipe FAIL the run."""
    from okuro.inference import lever_values as LV

    try:
        from okuro.ai_models import recipes as R

        if job.recipe_pin:
            # a pinned version (R5 test run) — a missing one FAILS the run,
            # it never silently falls back to live
            rec = R.resolve_pin(job.recipe_pin, module=job.ability, model_ref=job.engine)
        else:
            rec = R.recipe_for(job.ability, None, job.engine)
    except Exception as exc:  # noqa: BLE001 — no store: today's settings
        if job.recipe_pin or job.lever_values:
            raise
        log.debug("recipe settings unavailable for %s: %s", job.engine, exc)
        return {}
    if rec is None:
        if job.lever_values:
            raise LV.LeverError(f"{job.ability} has no Recipe to take lever values")
        return {}
    rec, levers = LV.overlay(rec, job.lever_values or None, job.quality)
    job._run_meta = {**(job._run_meta or {}), "recipe_id": rec["id"],
                     "recipe_version": rec["version"], "levers": levers,
                     # the mode this run proves (a test run reads it back)
                     "mode": R.mode_for(job.ability, job.settings, rec=rec),
                     "unapplied": LV.unapplied(rec, job.quality, applies),
                     **({"pinned": True} if job.recipe_pin else {})}
    return R.run_settings(rec, job.quality)


def _applied(fn: Callable, given: dict, names: tuple) -> dict:
    """The value of every parameter ``names`` a call to ``fn`` ran with: the
    one given, else ``fn``'s own default (for the run record)."""
    import inspect

    try:
        sig = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        sig = {}
    out = {}
    for n in names:
        if n in given:
            out[n] = given[n]
        elif n in sig and sig[n].default is not inspect.Parameter.empty:
            out[n] = sig[n].default
    return out


def _executed(job: MakeJob, call: str, params: dict) -> None:
    """``meta.run.executed`` for a code runner: the call and EVERY parameter
    it ran with (levers W1-runs: Python and llama runners record their
    kwargs / request body, as a graph run records its submitted graph)."""
    job._run_meta = {**(job._run_meta or {}),
                     "executed": {"call": call, "params": params}}


#: faster-whisper ``WhisperModel.transcribe`` options Listen applies from its
#: Recipe (faster-whisper 1.2.1 signature); ``beam`` is the v0 name of
#: ``beam_size``. vad_filter stays on unless the Recipe turns it off.
LISTEN_OPTIONS = ("beam_size", "best_of", "patience", "length_penalty", "repetition_penalty",
                  "no_repeat_ngram_size", "temperature", "compression_ratio_threshold",
                  "log_prob_threshold", "no_speech_threshold", "condition_on_previous_text",
                  "prompt_reset_on_temperature", "initial_prompt", "language", "task",
                  "vad_filter", "vad_parameters", "hotwords", "hallucination_silence_threshold",
                  "max_new_tokens", "chunk_length", "without_timestamps", "suppress_blank",
                  "language_detection_threshold")
LISTEN_APPLIES = ("beam",) + LISTEN_OPTIONS


def listen_kwargs(rs: dict, settings: Optional[dict] = None) -> dict:
    """Listen's Recipe settings -> ``transcribe`` kwargs (beam -> beam_size;
    greedy and VAD on when the Recipe says nothing — today's behaviour)."""
    kw = {k: rs[k] for k in LISTEN_OPTIONS if rs.get(k) is not None}
    beam = kw.pop("beam_size", None) or rs.get("beam") or (settings or {}).get("beam")
    kw["beam_size"] = int(beam or 1)
    kw.setdefault("vad_filter", True)
    if isinstance(kw.get("temperature"), list):
        kw["temperature"] = tuple(kw["temperature"])
    return kw


def _run_listen(job: MakeJob, progress) -> list[str]:
    """Listen: write down what is said in a sound or video file (this
    computer's recogniser — the one dictation uses), kept in Made as text."""
    from okuro.assets import store
    from okuro.voice import whisper_cpu

    audio_id = (job.settings or {}).get("audio")
    row = store.get_asset(audio_id) if audio_id else None
    path = store.resolve_file(row) if row else None
    if path is None:
        raise RuntimeError("the file to listen to is gone")
    job.from_asset = job.from_asset or audio_id
    progress("Listening", 0)
    # The recogniser dictation uses — on a graphics card it holds one broker
    # lease while loaded and is dropped after the idle limit (voice.stt_gpu).
    model = whisper_cpu._get_model()
    rs = _recipe_settings(job, applies=LISTEN_APPLIES)
    kwargs = listen_kwargs(rs, job.settings)
    _executed(job, "faster_whisper.transcribe", dict(kwargs))
    segments, info = model.transcribe(str(path), **kwargs)
    total = float(getattr(info, "duration", 0) or 0) or None
    lines: list[str] = []
    for seg in segments:
        if job._cancel.is_set():
            raise RuntimeError("cancelled")
        text = (seg.text or "").strip()
        if text:
            lines.append(text)
        if total:
            progress("Writing it down", int(100 * min(1.0, seg.end / total)))
    text = "\n\n".join(_paragraphs(lines)).strip()
    if not text:
        raise RuntimeError("no speech was heard in this file")
    job.settings = {**job.settings, "duration_s": round(total, 1) if total else None,
                    "language": getattr(info, "language", None)}
    out = store.register_asset(
        kind="text", source="studio", folder="writing", data=text.encode("utf-8"),
        mime="text/markdown", title=job.words[:120], tags=["text", "make", "listen"],
        meta={"from_asset": audio_id})
    return [out["id"]]


def _paragraphs(lines: list[str], size: int = 5) -> list[str]:
    """Recognised sentences grouped into short paragraphs (readable, not one wall)."""
    return [" ".join(lines[i:i + size]) for i in range(0, len(lines), size)]


#: levers W1-runs — the APPLY half of the runner contract: per code runner,
#: the Recipe settings (= ParamSpec names, W1-data runner_params.PARAMS) it
#: passes to its backend. ComfyUI graph runners apply every input-map slot.
RUNNER_APPLIES: dict[str, tuple] = {
    "speak": SPEAK_APPLIES, "write": WRITE_APPLIES, "see": SEE_APPLIES,
    "listen": LISTEN_APPLIES,
}

#: okuro's own code runners (infrastructure, D9). Draw / Film / Compose /
#: Shape on this computer have none: their engines run their data Recipe.
RUNNERS: dict[str, Runner] = {
    "draw": _run_cloud_picture,
    "speak": _run_speak,
    "write": _run_write,
    "see": _run_see,
    "listen": _run_listen,
}
#: The eight seed Modules (recipes.SEED_MODULES); anything else is data-only (R7).
RUNNERS_SEED = frozenset(("write", "see", "draw", "film", "speak", "listen", "compose", "shape"))


#: Folder dropped files are kept in — inputs, never shown in Made.
INPUT_FOLDER = "make-input"
_INPUT_KINDS = {"image": "image", "audio": "audio", "video": "video"}


def save_input(data: bytes, *, filename: str, mime: Optional[str]) -> dict:
    """A file dropped on Make (a picture to look at or build from, a sound or
    video to write down) -> the store. Returns ``{"id", "kind", "needs"}``;
    raises ``ValueError`` for an empty or unsupported file."""
    from okuro.assets import store

    if not data:
        raise ValueError("the file is empty")
    mime = (mime or "").lower()
    major = mime.split("/", 1)[0]
    if major not in _INPUT_KINDS:
        guess = store._KIND_BY_EXT.get(os.path.splitext(filename or "")[1].lower())
        if guess:
            major, mime = guess[0], guess[1]
    if major not in _INPUT_KINDS:
        raise ValueError("Make takes a picture, a sound or a video file")
    row = store.register_asset(kind=_INPUT_KINDS[major], source="upload", folder=INPUT_FOLDER,
                               data=data, mime=mime or None, title=(filename or "file")[:120],
                               tags=["make-input"])
    from okuro.media.file_media import fits_of, media_of

    return {"id": row["id"], "kind": "picture" if major == "image" else "sound",
            "name": row.get("title"), "url": f"/api/assets/media/{row['id']}/file",
            # what the file IS for a Studio wire (a clip is a clip) and the
            # other ports it fits (a two-tone picture: a mask port) — read
            # when the store kept it (media/file_media)
            "media": media_of(row), "fits": fits_of(row)}

class ScopedQueue:
    """``QUEUE``: Make's one queue — or, inside an isolated scope
    (okuro.extensions.isolation), that isolation's own queue (jobs in its
    store, runs in its scope, its word check before any call). Every caller
    of ``QUEUE`` reaches the right one unchanged; outside a scope nothing
    differs."""

    def __init__(self, queue: MakeQueue):
        self._queue = queue

    def current(self) -> MakeQueue:
        from okuro.extensions.isolation import current

        iso = current()
        return iso.queue() if iso is not None else self._queue

    def __getattr__(self, name: str):
        return getattr(self.current(), name)


QUEUE = ScopedQueue(MakeQueue(store=JobStore(), workers=0))


# --- test runs of a pinned Recipe version (O6 test_batch) ------------------------

#: mode of a Make job a test batch submitted — never the owner's own work
TEST_MODE = "test"


def submit_test_run(*, recipe_id: str, version: int, words: str, seed: int,
                    quality: str = "quick", image: Optional[str] = None,
                    end_image: Optional[str] = None,
                    batch: Optional[str] = None, queue: Optional[MakeQueue] = None,
                    lever_values: Optional[dict] = None,
                    inputs: Optional[dict] = None,
                    format: Optional[dict] = None) -> MakeJob:
    """One Make run of Recipe ``recipe_id`` v``version`` (pinned — live is
    not touched) on these words / start picture / seed. ``format`` = values for
    the Module's format knobs (``{"seconds": 9}``): checked against THIS
    version (:func:`checked_format` — a length it cannot make is refused with
    the reason, never clamped), they join the run's settings and are recorded
    in ``meta.run.user_params``; none = the Recipe's own default. ``inputs`` = every
    other input file by the Module's port name (a mask, a sound, a clip …:
    ``{port: Made asset id}``) — the request settings the Make runner reads
    for every port its Module declares (module_runner.port_inputs). ``batch``
    lands in ``settings.compare`` so :func:`okuro.ai_models.recipes.verdicts`
    finds the results by batch, exactly like an R5 compare group. Owner/
    orchestrator path only (the okuro.jobs ``test_batch`` kind), never the
    public Make API."""
    from okuro.ai_models import recipes as R

    rec = R.get(str(recipe_id), int(version))
    if rec is None:
        raise R.RecipeError(f"{recipe_id} has no version {version}")
    settings: dict = dict(checked_format(rec["module"], format, rec))
    if batch:
        settings["compare"] = batch
    if image:
        settings["image"] = image
    if end_image:
        settings["end_image"] = end_image
    for port, asset_id in (inputs or {}).items():
        if asset_id:
            settings.setdefault(str(port), str(asset_id))
    return (queue or QUEUE).submit(
        ability=rec["module"], words=words, quality=quality, engine=rec["model_ref"],
        mode=TEST_MODE, settings=settings or None, seed=int(seed),
        recipe_pin={"id": rec["id"], "version": rec["version"]},
        lever_values=dict(lever_values) if lever_values else None)  # levers W2 sweep


#: mode of a Make job a Prompt Set run submitted (Prompt Sets P3) — the
#: owner's OWN work (he said yes to the run): it is on the owner's line
#: (:func:`owner_jobs_active`), an identical request is answered with its
#: existing Made item (module_runner.made_by_request), and no test-subject
#: check applies (that is the test batch's rule)
SET_MODE = "set"


def submit_set_row(*, recipe_id: str, version: int, words: str, seed: int,
                   quality: str = "quick", set_row: dict,
                   queue: Optional[MakeQueue] = None,
                   camera: Optional[dict] = None,
                   settings: Optional[dict] = None) -> MakeJob:
    """One row of a Prompt Set run: Recipe ``recipe_id`` v``version`` (the
    version the run pinned at the owner's yes), the row's words and the
    run's ONE seed. ``set_row`` = ``{"run", "row", "values"}`` lands in
    ``meta.run.set`` — never in ``settings`` (Make again copies those). The
    owner path only (the okuro.jobs ``make_set`` kind), never the public
    Make API. ``camera`` = the run's (camera v1, frozen on the run at its yes): the row's job
    carries it like a single Make's, so the same prompt step — lint, retry, forced clause,
    record — applies to every row. ``settings`` = the run's Module settings (Draw's shape, a
    data Module's knobs, frozen with the camera): the row's job takes them as a single Make's
    request does, so they reach its graph and its record (``meta.recipe.settings``)."""
    from okuro.ai_models import recipes as R

    rec = R.get(str(recipe_id), int(version))
    if rec is None:
        raise R.RecipeError(f"{recipe_id} has no version {version}")
    return (queue or QUEUE).submit(
        ability=rec["module"], words=words, quality=quality, engine=rec["model_ref"],
        mode=SET_MODE, seed=int(seed),
        recipe_pin={"id": rec["id"], "version": rec["version"]}, set_row=set_row,
        # only when the run has them: a row without options is the request it was
        **({"camera": camera} if camera else {}),
        **({"settings": dict(settings)} if settings else {}))


def owner_jobs_active(store: Optional[JobStore] = None) -> list[dict]:
    """Make jobs waiting or running in a LIVE process that are NOT test runs
    — the owner's own line. A test batch submits its next slice only when
    this is empty (owner jobs first). A job the owner paused is not on it: it
    would hold every batch until his Resume."""
    import json

    store = store or JobStore()
    out = []
    for r in store.active():
        try:
            mode = (json.loads(r.get("data") or "{}") or {}).get("mode")
        except (TypeError, ValueError):
            mode = None
        if mode == TEST_MODE or _paused_row(r):
            continue
        if _owner_alive(int(r["owner_pid"]), int(r["owner_start"] or 0)):
            out.append({"id": r["id"], "state": r["state"], "owner_pid": r["owner_pid"]})
    return out


def cancel_for_job(job: dict, *, queue: Optional[MakeQueue] = None) -> list[str]:
    """The Make side of cancelling background job ``job`` (its okuro.jobs
    row): every Make job it asked for that still waits or runs is cancelled
    (:meth:`MakeQueue.cancel_owned_by` on the running scope's line). Called
    by okuro.jobs.runner's cancel after the job's unit stopped — every task
    stop and ``okuro jobs cancel`` go through it. Never raises."""
    try:
        return (queue or QUEUE).cancel_owned_by(
            str(job["id"]), ended_says(job.get("kind"), CANCELLED))
    except Exception as exc:  # noqa: BLE001 — the takeover still never runs them again
        log.warning("make jobs of job %s not cancelled: %s", job.get("id"), exc)
        return []


# --- Try other models (model shelf M2) -------------------------------------------
#
# A Made card's "Try other models" (owner decision 8e360ef3, place 3): the same
# request on other models of its Module, side by side WITH the original — one
# compare machinery with the model chips (MakeQueue.submit_many). Words never
# go raw and each translator is tuned per model, so every model gets the
# person's OWN words and its own live Recipe translates them; another model's
# words (meta.run.prompt.sent, a translation, package B's base) are never sent.

#: The mode of a job "Try other models" queued (``meta.recipe.mode``; better.
#: past_prompts does not count its words again — they are the original's).
COMPARE_MODE = "compare"
#: Why a note on a changed result reaches another model without a base: the
#: words the original's model got are that model's, not this one's.
COMPARE_BASE_WHY = ("another model made the result being changed; its words are that "
                    "model's, so this model's translator starts from your words")


def _set_row_words(set_row: dict) -> Optional[str]:
    """The words of the Prompt Set run row a result was made for, while the
    run keeps it (``meta.run.set`` {run, row})."""
    try:
        from okuro.media.prompt_sets.run import rows_of

        for r in rows_of(str(set_row["run"])):
            if int(r["idx"]) == int(set_row["row"]):
                return r.get("words")
    except Exception as exc:  # noqa: BLE001 — no store: the run's own record answers
        log.debug("set row %s not read: %s", set_row, exc)
    return None


def camera_of(asset: dict) -> Optional[dict]:
    """The camera a Made result was ASKED for — the ONE reader, as
    :func:`user_words_of` is of its words: the request record's (``meta.recipe.camera``,
    written by :func:`recipe_of`), else what the run's prompt step recorded as
    requested (``meta.run.prompt.camera.requested``; an item made before the record
    carried it). Never the clauses a model got. None when no camera was set.
    Every request rebuilt from a Made result reads its camera here."""
    meta = asset.get("meta") or {}
    cam = (meta.get("recipe") or {}).get("camera")
    if not isinstance(cam, dict) or not cam:
        step = (meta.get("run") or {}).get("prompt")
        rec = step.get("camera") if isinstance(step, dict) else None
        cam = rec.get("requested") if isinstance(rec, dict) else None
    return dict(cam) if isinstance(cam, dict) and cam else None


def carries_camera(build):
    """Decorator of every builder that rebuilds a request from a Made result: the
    request it returns carries the item's camera (:func:`camera_of`) — a re-run
    changes only what it says it changes (a Tweak is "same seed, only the lever
    differs"), never the shot. tests/media/test_make_camera_paths.py walks every
    ``*_from_asset`` builder of this module, so a new one cannot forget it."""
    import functools

    @functools.wraps(build)
    def inner(asset, *args, **kwargs):
        req = build(asset, *args, **kwargs)
        cam = camera_of(asset)
        if cam and isinstance(req, dict):
            req = {**req, "camera": cam}
        return req

    return inner


def user_words_of(asset: dict) -> Optional[str]:
    """The PERSON's words of a Made result — what another model's own Recipe
    translates for itself: the Prompt Set row's words for a set-row result,
    else the words the run's prompt step was given (``meta.run.prompt.words``),
    else the request record's (``meta.recipe.words``, a run with no prompt
    step — written once by :func:`recipe_of` from the submitted words, so
    the words the person typed). Never ``meta.run.prompt.sent`` or any
    translation: those are the words ONE model got. None when the item kept
    none. Every make from a Made result reads its words here."""
    meta = asset.get("meta") or {}
    run = meta.get("run") or {}
    candidates = []
    row = run.get("set")
    if isinstance(row, dict) and row.get("run") is not None and row.get("row") is not None:
        candidates.append(_set_row_words(row))
    step = run.get("prompt")
    if isinstance(step, dict):
        candidates.append(step.get("words"))
    candidates.append((meta.get("recipe") or {}).get("words"))
    return next((w for w in candidates if isinstance(w, str) and w.strip()), None)


def model_of(asset: dict) -> Optional[str]:
    """The model that made a Made result: its pick (``meta.run.pick``), else
    the run's or the request's engine."""
    meta = asset.get("meta") or {}
    run = meta.get("run") or {}
    pick = run.get("pick") if isinstance(run.get("pick"), dict) else {}
    return (pick.get("model") or run.get("model_ref")
            or (meta.get("recipe") or {}).get("engine") or None)


#: What a Made result says when its record names no model (made before okuro
#: kept one, or by another tool) — plain words, never a guessed name.
MODEL_NOT_RECORDED = "model not recorded"


def model_named(asset: dict, *, name: Optional[Callable[[str], Optional[str]]] = None) -> dict:
    """The model that made a Made result as every page shows it — THE one
    reader (:func:`model_of`, which "Try other models" refuses as the item's
    own): ``{"id", "name", "cloud"}``. The cloud route as the record says
    (:func:`is_cloud_route`, named :data:`CLOUD_NAME`); a record naming no
    model: ``id`` None and :data:`MODEL_NOT_RECORDED`. ``name`` reads a
    model's name (default :func:`engine_name`; Made passes a memo)."""
    mid = model_of(asset)
    if not mid:
        return {"id": None, "name": MODEL_NOT_RECORDED, "cloud": False}
    if is_cloud_route(mid):
        return {"id": mid, "name": CLOUD_NAME, "cloud": True}
    return {"id": mid, "name": (name or engine_name)(mid) or mid, "cloud": False}


@carries_camera
def compare_from_asset(asset: dict, engines: Optional[list]) -> dict:
    """The request of "Try other models" on a Made result: the keyword
    arguments of :meth:`MakeQueue.submit_many` — one make on EACH of
    ``engines`` (one or more other models of its Module; a benched one runs
    when ticked, like any pin) with the item's own words
    (:func:`user_words_of`), its request settings and seed, its quality and
    the kind the user chose; ``origin`` = this item, the group's index 0
    (never made again). No Recipe pin, no lever values (both are the
    original model's): each model runs its own live Recipe. A changed result
    carries its notes (each model's translator works them in, as "More like
    this" keeps them) but never its base (:data:`COMPARE_BASE_WHY`).

    Raises ``ValueError``: no recipe or words kept, no model named, or the
    item's own model named (it is already first)."""
    from okuro.inference.recipe_translator import notes_of

    meta = asset.get("meta") or {}
    recipe = meta.get("recipe") or {}
    words = user_words_of(asset)
    if not recipe.get("ability") or not words:
        raise ValueError("no recipe kept for this item")
    names = [str(e or "").strip() for e in (engines or [])]
    own = model_of(asset)
    if own and own in names:
        raise ValueError(f"{engine_name(own) or own} made this one — it is already first "
                         "in the compare")
    settings = dict(recipe.get("settings") or {})
    for k in ("frames", "duration_s", "language", "engine", "compare"):
        settings.pop(k, None)              # the original model's, or the record's own
    req = {"ability": recipe["ability"], "words": words, "engines": names,
           "quality": recipe.get("quality") or "quick", "settings": settings or None,
           "seed": recipe.get("seed"), "origin": asset.get("id"), "mode": COMPARE_MODE}
    notes = notes_of(recipe.get("changes"))
    if notes:
        req["changes"] = notes
        req["base_why"] = COMPARE_BASE_WHY
    kind = user_kind_of(asset)
    if kind:
        req["kind"] = kind
    return req


# --- Make again / more like this / animate longer -------------------------------

@carries_camera
def recipe_from_asset(asset: dict, mode: str) -> dict:
    """The request a Made item's action makes.

    ``again`` and ``more`` = the same words and settings, a NEW seed: a new
    result (owner decision 2026-10-18 — "Make again" makes a new image, like
    "More like this"; a same-seed re-run is a Tweak only,
    :func:`tweak_from_asset`). ``longer`` = a clip of the same recipe, twice
    as long (capped). The words are the PERSON's (:func:`user_words_of`,
    owner decision A 2026-10-20): the Recipe of the model that runs
    translates them fresh — never the words one model got. Raises
    ``ValueError`` when the item has no recipe or kept no words.
    """
    recipe = (asset.get("meta") or {}).get("recipe")
    words = user_words_of(asset)
    if not recipe or not words or not recipe.get("ability"):
        raise ValueError("no recipe kept for this item")
    settings = dict(recipe.get("settings") or {})
    settings.pop("frames", None)
    settings.pop("duration_s", None)
    pinned = settings.pop("engine", None)
    req = {"ability": recipe["ability"], "words": words,
           "quality": recipe.get("quality") or "quick", "settings": settings,
           "seed": recipe.get("seed"), "from_asset": asset.get("id"), "mode": mode}
    if pinned:
        req["engine"] = pinned
    # A result made with lever values is made again with the SAME values on
    # the SAME Recipe version (levers W1-runs) — never silently at defaults.
    run = (asset.get("meta") or {}).get("run") or {}
    changed = {k: v.get("value") for k, v in (run.get("levers") or {}).items()
               if isinstance(v, dict) and v.get("changed")}
    if changed and run.get("recipe_id") and run.get("recipe_version") is not None:
        req["lever_values"] = changed
        req["recipe_pin"] = {"id": run["recipe_id"], "version": int(run["recipe_version"])}
    # A CHANGED result ("Change it") is made again WITH its notes, on the Recipe
    # version whose translator worked them in — like lever values, never
    # silently without them.
    from okuro.inference.recipe_translator import notes_of

    notes = notes_of(recipe.get("changes"))
    if notes:
        req["changes"] = notes
        # ... and on the SAME base its translator started from (package B):
        # the same message, so the remembered words come back
        step = run.get("prompt") if isinstance(run.get("prompt"), dict) else {}
        if step.get("base"):
            req["base"] = step["base"]
        elif step.get("base_why"):
            req["base_why"] = step["base_why"]
        if run.get("recipe_id") and run.get("recipe_version") is not None:
            req["recipe_pin"] = {"id": run["recipe_id"],
                                 "version": int(run["recipe_version"])}
    kind = user_kind_of(asset)
    if kind:
        req["kind"] = kind          # model shelf M1: the kind the user chose stays
    if mode in ("again", "more"):
        req["seed"] = None
    elif mode == "longer":
        if recipe["ability"] != "film":
            raise ValueError("only clips can be animated longer")
        # twice as long, up to the longest the clip's own model makes (its
        # Recipe's format_bounds, else the Module's range; FILM_MAX_SECONDS
        # where none says) — never shorter than the clip itself
        top = FILM_MAX_SECONDS
        got = format_params(_module_row(recipe["ability"]),
                            _result_recipe(asset)).get("seconds") or {}
        if got.get("kind") == "range" and _row_range(got):
            top = _row_range(got)[1]
        settings["seconds"] = max(int(settings.get("seconds") or 3),
                                  min(top, int(settings.get("seconds") or 3) * 2))
    else:
        raise ValueError(f"unknown action {mode!r}")
    return req


# --- "More of this" opens the Make dialog (owner 2026-11-03) --------------------
#
# The same dialog in normal okuro and inside an isolation, prefilled from the Made item: the same
# model (engine pin) and Recipe version (pin), the person's ORIGINAL words
# (user_words_of), the same settings, levers and kind; an optional note with
# "Change it" semantics (the translator works it in, on the words the model got
# for this item); a count 1–32 — each result its own job, Made item, seed and
# prompt (MakeQueue.submit_more). No note and one result = the same request.

MORE_MODE = "more"
MORE_SAYS = ("More of this: the same words, model, Recipe version and settings — a new "
             "result each, and each its own prompt written from your words.")
#: A note on a result whose Recipe has no translator: nobody works it in.
MORE_NO_NOTE = ("this result's Recipe has no translator, so a note cannot be worked into "
                "its words — More of this makes the same request")


def _more_recipe(asset: dict) -> Optional[dict]:
    """The Recipe version that made a Made result (its record), or None."""
    run = (asset.get("meta") or {}).get("run") or {}
    if not run.get("recipe_id") or run.get("recipe_version") is None:
        return None
    try:
        from okuro.ai_models import recipes as R

        return R.get(run["recipe_id"], int(run["recipe_version"]))
    except Exception:  # noqa: BLE001 — no store / gone: no pin, no note
        return None


@carries_camera
def more_from_asset(asset: dict, note: Optional[str] = None) -> dict:
    """The request of "More of this" on a Made result — the keyword arguments
    of :meth:`MakeQueue.submit_more` (without ``count``): the person's
    words, the SAME model (pinned) and Recipe version (pinned, when the
    record names one), the item's settings (one result each: no count), its
    lever values and kind, a NEW seed. Notes the item carries stay with
    their base (like Make again); ``note`` adds one with "Change it"
    semantics — the Recipe's translator works it into the ORIGINAL words,
    on the words the model got for THIS item (recipe_translator.base_of).

    Raises ``ValueError``: no recipe or words kept, or a note on a Recipe
    without a translator."""
    from okuro.inference.recipe_translator import base_of, notes_of

    meta = asset.get("meta") or {}
    recipe = meta.get("recipe") or {}
    run = meta.get("run") or {}
    words = user_words_of(asset)
    if not recipe.get("ability") or not words:
        raise ValueError("no recipe kept for this item")
    settings = dict(recipe.get("settings") or {})
    for k in (*_RUN_RECORD_KEYS, "engine", "compare", "count"):
        settings.pop(k, None)
    quality = recipe.get("quality") or "quick"
    req: dict = {"ability": recipe["ability"], "words": words, "quality": quality,
                 "settings": settings or None, "seed": None, "from_asset": asset.get("id"),
                 "mode": MORE_MODE}
    engine = model_of(asset)
    if engine:
        req["engine"] = engine
    rec = _more_recipe(asset)
    if rec is not None:
        req["recipe_pin"] = {"id": rec["id"], "version": int(rec["version"])}
    levers = {k: v.get("value") for k, v in (run.get("levers") or {}).items()
              if isinstance(v, dict) and v.get("changed")}
    if levers and rec is not None:
        req["lever_values"] = levers
    notes = notes_of(recipe.get("changes"))
    step = run.get("prompt") if isinstance(run.get("prompt"), dict) else {}
    text = (note or "").strip()
    if text:
        if not _translates(rec):
            raise ValueError(MORE_NO_NOTE)
        req["changes"] = notes + [text]
        req["base"], req["base_why"] = base_of(step, rec.get("prompt"), quality)
    elif notes:
        req["changes"] = notes
        if step.get("base"):
            req["base"] = step["base"]
        elif step.get("base_why"):
            req["base_why"] = step["base_why"]
    kind = user_kind_of(asset)
    if kind:
        req["kind"] = kind
    return {k: v for k, v in req.items() if v is not None or k == "seed"}


def more_prefill(asset: dict) -> dict:
    """What the "More of this" dialog shows, prefilled from the Made result:
    the person's words, the model and Recipe version that made it, its
    settings, lever values and kind, the notes it carries, whether a note can
    be worked in (``can_note``; else ``note_why``), the counts (1–32), what
    it does (``says``) and the research chip of its words (``research``). Raises ``ValueError`` like
    :func:`more_from_asset`."""
    req = more_from_asset(asset)
    rec = _more_recipe(asset)
    named = model_named(asset)
    can_note = _translates(rec)
    pin = req.get("recipe_pin")
    count = ((((asset.get("meta") or {}).get("recipe") or {}).get("settings") or {})
             .get("count"))
    return {
        "id": asset.get("id"), "ability": req["ability"], "words": req["words"],
        "quality": req["quality"], "settings": req.get("settings") or {},
        # Open in Make (owner 2026-11-04) fills the box from THIS prefill: the
        # original's count too (More of this asks its own 1–32 instead)
        "count": int(count) if isinstance(count, (int, float)) and count >= 1 else None,
        "model": named, "recipe": dict(pin) if pin else None,
        "levers": dict(req.get("lever_values") or {}), "kind": req.get("kind"),
        "camera": req.get("camera"),
        "notes": list(req.get("changes") or []),
        "can_note": can_note, "note_why": None if can_note else MORE_NO_NOTE,
        "counts": [c for c in DRAW_COUNTS if c <= MORE_MAX], "says": MORE_SAYS,
        # research before writing: the chip of these words as known (nothing asked, nothing searched)
        "research": _research_view(req["words"]),
    }


def open_pin(asset: dict, engine: Optional[str]) -> Optional[dict]:
    """Open in Make (owner 2026-11-04): the Recipe version a Made result ran,
    pinned for the person's EDITED request — only while it runs on the SAME
    model (:func:`model_of`); another model drops the pin (it has its own
    Recipe). None when the record names no version. The request itself goes
    through :meth:`MakeQueue.submit` like any make (an isolation's word check
    reads the edited words) — the pin is read from the item's own record,
    never taken from the request."""
    if not engine or str(engine) != str(model_of(asset) or ""):
        return None
    rec = _more_recipe(asset)
    return {"id": rec["id"], "version": int(rec["version"])} if rec else None


def _research_view(words: str) -> Optional[dict]:
    """The research chip of these words as far as it is ALREADY KNOWN
    (media/research.view of research.stored_terms, plus ``asked``: false when
    the finder was never asked for them) — read only, as GET
    /api/make/research answers it: opening the More dialog (a GET) never asks
    the writer or stores a row (class A11; the make finds its terms when it
    runs, module_runner). None when the store cannot answer — no chip."""
    try:
        from okuro.media import research

        terms = research.stored_terms(words)
        return {**research.view(terms or []), "asked": terms is not None}
    except Exception as exc:  # noqa: BLE001 — no chip, the make still runs
        log.debug("research chip not read: %s", exc)
        return None


def user_kind_of(asset: dict) -> Optional[str]:
    """Model shelf M1: the kind the USER chose for this result
    (``meta.run.pick``), while it is still one of its Module's confirmed
    kinds — what Make again, a tweak and a change keep. None otherwise (a
    guessed kind is guessed again from the same words: the memo answers)."""
    meta = asset.get("meta") or {}
    pick = (meta.get("run") or {}).get("pick") or {}
    kind = pick.get("kind")
    if pick.get("kind_by") != KIND_USER or not kind:
        return None
    ability = (meta.get("recipe") or {}).get("ability")
    return kind if kind in {k["id"] for k in shelf_kinds(str(ability or ""))} else None


TWEAK_MODE = "tweak"


@carries_camera
def tweak_from_asset(asset: dict, lever_values: dict, *,
                     words: Optional[str] = None) -> dict:
    """The request of a same-seed TWEAK re-run of a Made result (levers
    W1-runs, plan 74c10a6a §2d / D1 A): the SAME pinned Recipe version, the
    same words (the person's, :func:`user_words_of` — its translator turns
    them into the model's words again) and inputs (picture, sound, seconds,
    shape, count), the same seed — only ``lever_values`` differ. The new
    result links back through ``tweak_of`` (this item) and ``tweak_group``
    (the original every tweak of one result shares — the compare lightbox's
    Before · After group). ``words`` = the owner's words for the change
    (kept as ``tweak_words``).

    Raises ``ValueError`` when the item has no request record or kept no
    words, no Recipe version or no seed to re-run, or no lever values are
    given."""
    if not lever_values:
        raise ValueError("a tweak needs at least one lever value")
    meta = asset.get("meta") or {}
    recipe = meta.get("recipe") or {}
    run = meta.get("run") or {}
    said = user_words_of(asset)
    if not recipe.get("ability") or said is None:
        raise ValueError("no recipe kept for this item")
    if not run.get("recipe_id") or run.get("recipe_version") is None:
        raise ValueError("this item has no Recipe version to re-run")
    if recipe.get("seed") is None:
        raise ValueError("this item has no seed to re-run with")
    settings = dict(recipe.get("settings") or {})
    for k in ("frames", "duration_s", "language", "engine", "compare"):
        settings.pop(k, None)
    # earlier lever values of this item stay unless the tweak changes them
    base = {k: v.get("value") for k, v in (run.get("levers") or {}).items()
            if isinstance(v, dict) and v.get("changed")}
    kind = user_kind_of(asset)
    return {"ability": recipe["ability"], "words": said,
            "quality": recipe.get("quality") or "quick", "settings": settings,
            "seed": int(recipe["seed"]), "from_asset": asset.get("id"), "mode": TWEAK_MODE,
            "recipe_pin": {"id": run["recipe_id"], "version": int(run["recipe_version"])},
            "lever_values": {**base, **dict(lever_values)},
            "tweak_of": asset.get("id"),
            "tweak_group": run.get("tweak_group") or asset.get("id"),
            "tweak_words": (words or "").strip() or None,
            **({"kind": kind} if kind else {})}


# --- Change it · Edit this (owner decision C, 2026-10-18) -------------------------
#
# One "Change" entry per Made card, two ways behind it, both generic over every
# Module and every model:
# * Change it — the owner's note + the ORIGINAL words go to the Recipe's own
#   translator (one generic change instruction, recipe_translator.CHANGE); the
#   same seed, inputs and pinned Recipe version run again. Recorded through the
#   tweak seam (tweak_of / tweak_words = the note / tweak_group), so the
#   original's group is the Before · After. Not pixel-exact: new words move
#   the picture. Only a Recipe with a translator offers it; without one there
#   is no one to work the note in, and sending it verbatim would put words the
#   Recipe never researched in front of its model — the card hides it.
# * Edit this — the result itself + the note go to the LIVE Edit Module of its
#   kind (picture -> picture): the Module's own live Recipe and translator.

CHANGE_MODE = "change"
EDIT_MODE = "edit"
#: The mode registry's variant that names "edit a result by a note"
#: (ai_models.modes): a Module with such a mode for the result's media is the
#: Edit of that kind. okuro's own mode vocabulary — no model or Module name.
EDIT_VARIANT = "edit"
#: What "Change it" does, in the owner's words (the card shows it).
CHANGE_SAYS = ("A new one from the same seed and settings, with your note worked into "
               "the words. It stays close to this one, but it is not identical.")
#: A store row's kind -> the media a mode takes (ai_models.modes INPUT_TYPES).
_MEDIA_OF = {"image": "image", "illustration": "image", "video": "video", "audio": "audio",
             "3d": "3d", "text": "text"}
_MEDIA_NOUN = {"image": "picture", "video": "clip", "audio": "sound", "3d": "3D object",
               "text": "text"}


def _translates(rec: Optional[dict]) -> bool:
    """Does this Recipe version work a note into the words? A data Recipe
    (it runs the prompt step) whose prompt block carries a translator."""
    from okuro.ai_models.recipes import DATA_RUNNERS
    from okuro.inference.recipe_translator import has_translator

    return bool(rec) and rec.get("runner") in DATA_RUNNERS and has_translator(rec.get("prompt"))


def _note(note: Optional[str], way: str) -> str:
    text = (note or "").strip()
    if not text:
        raise ValueError(f"{way} needs a note: say what should change")
    return text


@carries_camera
def change_from_asset(asset: dict, note: Optional[str]) -> dict:
    """The request of "Change it" on a Made result: the SAME pinned Recipe
    version, words, inputs, seed and lever values (:func:`tweak_from_asset`'s
    rules), plus ``changes`` = the notes earlier changes of this result
    carried + ``note`` — the Recipe's translator works them into the ORIGINAL
    words: the person's (:func:`user_words_of`), never the words one model
    got. Linked through the tweak seam: ``tweak_of`` = this item,
    ``tweak_group`` = the original every change of it shares, ``tweak_words``
    = the note.

    Package B (owner decision 1d8e7d64): ``base`` = the words the model got
    for THIS item (its ``meta.run.prompt``, read by
    :func:`okuro.inference.recipe_translator.base_of`) — the description the
    notes edit, so what no note names stays. A change of a change: the
    original's words + every note oldest first (D4) + the LAST result's model
    words. An item whose words cannot serve gets ``base`` None and
    ``base_why`` — the change runs as before, never refused for it.

    Raises ``ValueError`` for an empty note, an item with no request record,
    Recipe version or seed, or a Recipe version without a translator."""
    from okuro.ai_models import recipes as R
    from okuro.inference.recipe_translator import base_of, notes_of

    text = _note(note, "Change it")
    meta = asset.get("meta") or {}
    recipe = meta.get("recipe") or {}
    run = meta.get("run") or {}
    words = user_words_of(asset)
    if not recipe.get("ability") or words is None:
        raise ValueError("no recipe kept for this item")
    if not run.get("recipe_id") or run.get("recipe_version") is None:
        raise ValueError("this item has no Recipe version to re-run")
    if recipe.get("seed") is None:
        raise ValueError("this item has no seed to re-run with")
    rec = R.get(run["recipe_id"], int(run["recipe_version"]))
    if not _translates(rec):
        raise ValueError("this result's Recipe has no translator, so a change note cannot "
                         "be worked into its words")
    settings = dict(recipe.get("settings") or {})
    for k in ("frames", "duration_s", "language", "engine", "compare"):
        settings.pop(k, None)
    levers = {k: v.get("value") for k, v in (run.get("levers") or {}).items()
              if isinstance(v, dict) and v.get("changed")}
    quality = recipe.get("quality") or "quick"
    base, base_why = base_of(run.get("prompt"), rec.get("prompt"), quality)
    kind = user_kind_of(asset)
    return {"ability": recipe["ability"], "words": words,
            "quality": quality, "settings": settings,
            "seed": int(recipe["seed"]), "from_asset": asset.get("id"), "mode": CHANGE_MODE,
            "recipe_pin": {"id": run["recipe_id"], "version": int(run["recipe_version"])},
            "lever_values": levers or None,
            "changes": notes_of(recipe.get("changes")) + [text],
            "base": base, "base_why": base_why,
            "tweak_of": asset.get("id"),
            "tweak_group": run.get("tweak_group") or asset.get("id"),
            "tweak_words": text,
            **({"kind": kind} if kind else {})}


def media_of(asset: dict) -> Optional[str]:
    """The media a Made row is, in the mode registry's words."""
    return _MEDIA_OF.get(str(asset.get("kind") or ""))


def edit_modules(media: Optional[str]) -> list[dict]:
    """Every LIVE Module that edits a result of ``media`` by a note, in the
    store's order: one of its modes is of variant :data:`EDIT_VARIANT`, takes
    exactly that media and words, and makes that media — and it has a live
    Recipe to run. Each row carries ``edit_mode`` = that mode's id. Read from
    data only (the mode registry and the store), never by a Module's name."""
    if not media:
        return []
    out: list[dict] = []
    try:
        from okuro.ai_models import modes as M
        from okuro.ai_models import recipes as R

        for mod in R.list_modules(status=R.LIVE):
            for mode_id in mod.get("modes") or []:
                mode = M.get(mode_id)
                if (mode is not None and mode.variant == EDIT_VARIANT
                        and mode.output == media and set(mode.inputs) == {media, "text"}
                        and R.list_recipes(module=mod["id"], status=R.LIVE)):
                    out.append({**mod, "edit_mode": mode_id})
                    break
    except Exception as exc:  # noqa: BLE001 — no store: no Edit offered
        log.debug("edit Module lookup failed: %s", exc)
    return out


def edit_module(media: Optional[str]) -> Optional[dict]:
    """The LIVE Module that edits a result of ``media`` by a note — the first
    of :func:`edit_modules`. None when none is live (the card offers no "Edit
    this")."""
    found = edit_modules(media)
    return found[0] if found else None


def _edit_port(mod: dict, media: str) -> str:
    """The request key the Edit Module takes the result under (its port of
    that media — media/module_runner.PORT_SLOTS)."""
    from okuro.media.module_runner import PORT_SLOTS

    for port, spec in (mod.get("ports") or {}).items():
        if (spec or {}).get("media", port) == media and port in PORT_SLOTS:
            return PORT_SLOTS[port][0]
    return media


def edit_says(mod: dict, media: Optional[str]) -> str:
    """What "Edit this" does, in the owner's words."""
    noun = _MEDIA_NOUN.get(media or "", "result")
    return f"{mod.get('label') or 'Edit'} keeps this {noun} and changes what your note names."


def edit_from_asset(asset: dict, note: Optional[str]) -> dict:
    """The request of "Edit this": the result itself + the note go to the
    LIVE Edit Module of its kind (:func:`edit_module`) — its live Recipe and
    that Recipe's translator read the note as the words. A new seed. Linked to
    the original like a change (``tweak_of`` = this item, ``tweak_group`` =
    its group, ``tweak_words`` = the note), so the Before · After group shows
    every change of one result whichever way it was made; ``from_asset`` and
    the request's picture name the input as for any picture-in run.

    Raises ``ValueError`` for an empty note or when no Edit is live for the
    result's kind."""
    text = _note(note, "Edit this")
    media = media_of(asset)
    mod = edit_module(media)
    if mod is None:
        raise ValueError(f"no Edit Recipe is live for a {_MEDIA_NOUN.get(media or '', 'result')} "
                         "yet, so it cannot be edited here")
    meta = asset.get("meta") or {}
    run = meta.get("run") or {}
    return {"ability": mod["id"], "words": text,
            "quality": (meta.get("recipe") or {}).get("quality") or "quick",
            "settings": {_edit_port(mod, media): asset.get("id")}, "seed": None,
            "from_asset": asset.get("id"), "mode": EDIT_MODE,
            "tweak_of": asset.get("id"),
            "tweak_group": run.get("tweak_group") or asset.get("id"),
            "tweak_words": text}


def change_ways(asset: dict, *, memo: Optional[dict] = None) -> list[dict]:
    """What the ONE "Change" entry of a Made card offers, in order:
    ``{"action": "change", "says"}`` when the result kept the person's words
    (:func:`user_words_of` — the words "Change it" sends) and its Recipe
    version has a translator (and a seed to keep), ``{"action": "edit",
    "says"}`` when an Edit is live for its kind. [] = no entry. ``memo``
    caches the Recipe and Edit lookups across one listing."""
    memo = {} if memo is None else memo
    meta = asset.get("meta") or {}
    recipe = meta.get("recipe") or {}
    run = meta.get("run") or {}
    ways: list[dict] = []
    rid, ver = run.get("recipe_id"), run.get("recipe_version")
    if (recipe.get("ability") and recipe.get("seed") is not None and rid and ver is not None
            and user_words_of(asset) is not None):
        key = ("recipe", rid, int(ver))
        if key not in memo:
            try:
                from okuro.ai_models import recipes as R

                memo[key] = _translates(R.get(rid, int(ver)))
            except Exception as exc:  # noqa: BLE001 — no store: no change offered
                log.debug("recipe lookup failed for %s v%s: %s", rid, ver, exc)
                memo[key] = False
        if memo[key]:
            ways.append({"action": CHANGE_MODE, "says": CHANGE_SAYS})
    media = media_of(asset)
    if ("edit", media) not in memo:
        memo[("edit", media)] = edit_module(media)
    mod = memo[("edit", media)]
    if mod is not None:
        ways.append({"action": EDIT_MODE, "says": edit_says(mod, media)})
    return ways


def says_for(asset: dict, action: str) -> Optional[str]:
    """The plain sentence of one way of the "Change" entry (None for others)."""
    return next((w["says"] for w in change_ways(asset) if w["action"] == action), None)


# --- format in "Change it" (model shelf M5, owner decision 8e360ef3) ------------------
#
# A Made result offers its Module's OWN format choices, read from the Module
# row's user params — never from a table here: every choice / range knob the
# row says changes the result's format (``changes``, recipes.PARAM_CHANGES; how
# many results and Quick/Best say otherwise). Two ways, each saying what it
# really makes:
# * Re-make as <format> (``action=change`` + ``format``) — a NEW result from the
#   same words (the user's, never the translated text: the translator's memo
#   gives the same model words back), the same seed, inputs, lever values and
#   pinned Recipe version (= the same model — for one item of a make of
#   several, THAT item's model only), in the new format. Same words + same
#   seed in a new size is a new result: its content re-flows. Linked through
#   the tweak seam; meta.run.changes names what changed, meta.run.pick the pin.
# * Keep the picture, extend it (``action=extend``) — only while a LIVE Module
#   offers a mode the mode registry files under :data:`OUTPAINT_TERM`, reachable
#   like "Edit this" (a live Recipe whose graph reads the picture and the
#   mask): the result padded to the new format's proportions + the mask of the
#   new area go to that Module's ports. Absent otherwise — never claimed.

#: The user-param kinds a format is (a port's file or the own-model pick is not).
FORMAT_KINDS = ("choice", "range")
REMAKE_WAY, EXTEND_WAY = "remake", "extend"
#: The job mode of an extend (a re-make in another format is a change).
EXTEND_MODE = "extend"
#: The word the mode registry files outpainting under — a source tag of a mode
#: (ai_models.modes ``synonym:`` / ``comfy-tag:``): okuro's own vocabulary.
OUTPAINT_TERM = "outpainting"
#: The inputs okuro makes itself for an extend, beside the result: the mask of
#: the new area (white = paint, black = keep).
EXTEND_MAKES = ("mask",)
#: The media okuro pads for an extend (a picture; a clip is never padded here).
EXTEND_PADS = ("image",)
#: The grey the new area of a padded picture starts from (it is also
#: transparent there, so a graph may read the mask from the picture itself).
_PAD_GREY = (127, 127, 127, 0)
#: A string that is a number ("4", "2.5"): said with its knob's name.
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
REMAKE_SAYS = ("Re-make in another format: a new {noun} from the same words and the same "
               "seed. Its content re-flows; it is not this {noun} reshaped.")
NO_EXTEND = "no live Module can extend a {noun} here, so there is no way to keep it and extend it"


class NoExtend(LookupError):
    """No LIVE Module extends a result of this kind (the option is absent)."""


def format_params(module_row: Optional[dict], rec: Optional[dict] = None) -> dict[str, dict]:
    """The Module's OWN format choices, from its row's ``user_params``: every
    knob of a :data:`FORMAT_KINDS` kind whose row says it changes the result's
    format (``changes`` = recipes.CHANGES_FORMAT — how many results or how hard
    the model works is not one), with its values (a choice) or its two bounds
    (a range). A knob whose row says nothing is not offered. {} = the Module
    offers none. ``rec`` = the Recipe version of ONE model (the result's own):
    a range it declares in ``settings.format_bounds`` replaces the row's range
    for that knob — what THAT model makes."""
    from okuro.ai_models.recipes import CHANGES_FORMAT, format_bounds_of

    bounds = format_bounds_of(rec) if rec else {}
    out: dict[str, dict] = {}
    for name, spec in ((module_row or {}).get("user_params") or {}).items():
        spec = spec if isinstance(spec, dict) else {}
        if spec.get("changes") != CHANGES_FORMAT or spec.get("kind") not in FORMAT_KINDS:
            continue
        rng = spec.get("range")
        has_values = bool(spec.get("values")) if spec["kind"] == "choice" else (
            isinstance(rng, (list, tuple)) and len(rng) == 2)
        if has_values:
            out[name] = dict(spec)
            if spec["kind"] == "range" and bounds.get(name):
                out[name]["range"] = list(bounds[name])
    return out


def _format_value(name: str, spec: dict, value):
    """``value`` as one of the Module's own (a choice keeps the row's value,
    "4" = 4; a range keeps a number inside its bounds) — else ValueError."""
    if spec.get("kind") == "choice":
        for v in spec.get("values") or []:
            if v == value or str(v) == str(value):
                return v
        raise ValueError(f"{name} is one of {', '.join(str(v) for v in spec['values'])}, "
                         f"not {value!r}")
    lo, hi = spec["range"]
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} is a number from {lo} to {hi}, not {value!r}") from None
    if not float(lo) <= v <= float(hi):
        raise ValueError(f"{name} is from {lo} to {hi}, not {value}")
    return int(v) if v.is_integer() else v


def current_format(asset: dict, params: dict[str, dict]) -> dict:
    """The result's own value of each format: its request record, else what
    its run recorded, else the Module's default (None when none says)."""
    meta = asset.get("meta") or {}
    given = (meta.get("recipe") or {}).get("settings") or {}
    ran = (meta.get("run") or {}).get("user_params") or {}
    out = {}
    for name, spec in params.items():
        v = given.get(name, ran.get(name, spec.get("default")))
        try:
            out[name] = _format_value(name, spec, v) if v is not None else None
        except ValueError:
            out[name] = v                 # recorded before the row changed: kept as is
    return out


def _is_number(value) -> bool:
    """A number, or a string that is one ("4", "2.5") — never a bool."""
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    return bool(_NUMBER.fullmatch(str(value).strip()))


def _shared_word(name: str, value, params: Optional[dict]) -> bool:
    """Another format of the Module (``params``) offers this same word."""
    return any(str(value) in {str(v) for v in (spec or {}).get("values") or []}
               for other, spec in (params or {}).items() if other != name)


def format_word(name: str, value, spec: Optional[dict] = None, *,
                params: Optional[dict] = None) -> str:
    """One format value in plain words — THE one reader of a value's label
    (GET formats' ``values``, "Re-make as …", "this result already is …"):
    a word names itself ("portrait") unless another format of the Module
    (``params``) offers the same word; a number alone names nothing. Then
    the knob's own label (else its name) follows it ("5 seconds", "wide
    crop"), one of a number singular ("1 second")."""
    number = _is_number(value)
    if not number and not _shared_word(name, value, params):
        return str(value)
    unit = str((spec or {}).get("label") or name)
    if number and float(value) == 1 and unit.endswith("s"):
        unit = unit[:-1]
    return f"{value} {unit}"


def format_words(changed: dict, params: Optional[dict] = None) -> str:
    """``{param: {"to": v}}`` in plain words (:func:`format_word`): "portrait",
    "5 seconds" — the knob's name only where the value alone says nothing."""
    return ", ".join(format_word(n, c.get("to"), (params or {}).get(n), params=params)
                     for n, c in changed.items())


#: A range format offers at most this many values, its two bounds included.
RANGE_STEPS = 10
#: A range is thinned on its step unit times 1, 2, 5, then 10, 20, 50, …
_THIN = (1, 2, 5)


def _plain_number(x: float):
    x = round(float(x), 6)
    return int(x) if x.is_integer() else x


def range_values(spec: dict) -> list:
    """The values a RANGE format offers (model shelf M4a): both bounds, and
    between them every multiple of the smallest step — the unit times 1, 2,
    5, 10, 20, 50, … — that keeps the list at :data:`RANGE_STEPS` or fewer.
    The unit is the row's own ``step`` (counted from the low bound) when it
    has one, else 1 for whole bounds (counted from 0, so round numbers: 1 to
    7 offers each second, 5 to 240 offers 5, 50, 100, 150, 200, 240), else
    0.1. Each value is one a re-make accepts (inside the row's bounds)."""
    lo, hi = sorted(float(x) for x in spec["range"])
    ends = [_plain_number(lo)] if lo == hi else [_plain_number(lo), _plain_number(hi)]
    if not (math.isfinite(lo) and math.isfinite(hi)):
        return ends
    step = spec.get("step")
    own = isinstance(step, (int, float)) and not isinstance(step, bool) and step > 0
    unit = float(step) if own else (1.0 if lo.is_integer() and hi.is_integer() else 0.1)
    start = lo if own else 0.0
    scale = 1
    while True:
        for times in _THIN:
            s = unit * times * scale
            first = math.floor((lo - start) / s) + 1
            last = math.ceil((hi - start) / s) - 1
            if last - first + 1 > RANGE_STEPS + 2:          # too many: never built
                continue
            inner = [v for v in (_plain_number(start + i * s) for i in range(first, last + 1))
                     if lo < v < hi]
            if len(inner) + len(ends) <= RANGE_STEPS:
                return [ends[0], *inner, *ends[1:]]
        scale *= 10


def format_values(name: str, spec: dict, params: Optional[dict] = None) -> list[dict]:
    """``[{value, label}]`` — the values one format offers (a choice's own
    values in the row's order, a range's :func:`range_values`), each with
    its words from :func:`format_word`. The client shows the label as given
    and never builds one (model shelf M4a, the owner's single-source rule)."""
    values = (list(spec.get("values") or []) if spec.get("kind") == "choice"
              else range_values(spec))
    return [{"value": v, "label": format_word(name, v, spec, params=params)} for v in values]


def _result_recipe(asset: dict) -> Optional[dict]:
    """The Recipe version that made this result (its run record's), None when
    the record names none or the store cannot say."""
    run = (asset.get("meta") or {}).get("run") or {}
    if not run.get("recipe_id") or run.get("recipe_version") is None:
        return None
    try:
        from okuro.ai_models import recipes as R

        return R.get(run["recipe_id"], int(run["recipe_version"]))
    except Exception as exc:  # noqa: BLE001 — no store: the Module's own range
        log.debug("recipe of a result unreadable: %s", exc)
        return None


def _params_of(asset: dict) -> dict[str, dict]:
    """The formats of the result's own Module (:func:`format_params`), {} when
    its record names none — a range as ITS model makes it (:func:`_result_recipe`)."""
    ability = ((asset.get("meta") or {}).get("recipe") or {}).get("ability")
    return format_params(_module_row(ability), _result_recipe(asset)) if ability else {}


def format_change(params: dict[str, dict], current: dict, fmt: Optional[dict]) -> dict:
    """The asked format, checked against the Module's own: ``{param: {"from",
    "to"}}`` for every value that differs from the result's. ValueError for no
    format, a param that is not one of the Module's formats, a value outside
    the row, or a format the result already has."""
    if not isinstance(fmt, dict) or not fmt:
        raise ValueError("say which format: {name: value} of this result's formats")
    unknown = sorted(set(fmt) - set(params))
    if unknown:
        raise ValueError(f"{', '.join(unknown)} is not a format of this result "
                         f"(its formats: {', '.join(params) or 'none'})")
    changed = {}
    for name, value in fmt.items():
        v = _format_value(name, params[name], value)
        if v != current.get(name):
            changed[name] = {"from": current.get(name), "to": v}
    if not changed:
        raise ValueError("this result already is " + format_words(
            {n: {"to": current.get(n)} for n in fmt}, params))
    return changed


def remake_refusal(asset: dict) -> Optional[str]:
    """Why this result cannot be re-made in another format (None = it can):
    it needs its request record, its Recipe version and its seed — and a data
    Recipe, the runner that reads a Module's formats."""
    from okuro.ai_models import recipes as R

    meta = asset.get("meta") or {}
    recipe = meta.get("recipe") or {}
    run = meta.get("run") or {}
    if not recipe.get("ability") or user_words_of(asset) is None:
        return "no recipe kept for this item"
    if not run.get("recipe_id") or run.get("recipe_version") is None:
        return "this item has no Recipe version to re-make"
    if recipe.get("seed") is None:
        return "this item has no seed to keep"
    try:
        rec = R.get(run["recipe_id"], int(run["recipe_version"]))
    except Exception:  # noqa: BLE001 — no store: nothing to re-make with
        rec = None
    if rec is None or rec.get("runner") not in R.DATA_RUNNERS:
        return "this result's model runs no Recipe that reads a format"
    return None


def remake_says(asset: dict, changed: dict, params: Optional[dict] = None) -> str:
    """What "Re-make as <format>" does, in the owner's words: "Re-make as
    portrait", "Re-make as 5 seconds" (:func:`format_words`; ``params``
    default: the result's own Module's formats, so a row's label is used)."""
    noun = _MEDIA_NOUN.get(media_of(asset) or "", "result")
    params = _params_of(asset) if params is None else params
    return (f"Re-make as {format_words(changed, params)}. A new {noun} from the same words "
            f"and the same seed: its content re-flows, so it is not this {noun} reshaped.")


@carries_camera
def remake_from_asset(asset: dict, fmt: Optional[dict], note: Optional[str] = None) -> dict:
    """The request of "Re-make as <format>" (``action=change`` with a format):
    a NEW make on "Change it"'s base — the user's words (:func:`user_words_of`,
    never the translated text), the same inputs, lever values, pinned Recipe version (the same
    model: an item of a make of several re-makes on ITS model only, alone)
    and the SAME seed — with the Module's format values of ``fmt``.

    Without ``note``: the notes the result already carries go again with the
    base its translator started from (as "More like this" sends them), so the
    translator's memo gives the same model words. With ``note``: "Change it"
    (:func:`change_from_asset` — package B's base) in the new format. A pixel
    size the original pinned is dropped: the new format's size is the
    Recipe's. ``run_changes`` = {"way": "remake", "format": {param: {from,
    to}}} -> meta.run.changes. Linked through the tweak seam.

    Raises ``ValueError`` (:func:`remake_refusal`, :func:`format_change`)."""
    from okuro.inference.recipe_translator import notes_of

    why = remake_refusal(asset)
    if why:
        raise ValueError(why)
    meta = asset.get("meta") or {}
    recipe = meta.get("recipe") or {}
    run = meta.get("run") or {}
    params = format_params(_module_row(recipe["ability"]), _result_recipe(asset))
    changed = format_change(params, current_format(asset, params), fmt)
    if (note or "").strip():
        req = change_from_asset(asset, note)
    else:
        settings = dict(recipe.get("settings") or {})
        for k in ("frames", "duration_s", "language", "engine", "compare"):
            settings.pop(k, None)
        levers = {k: v.get("value") for k, v in (run.get("levers") or {}).items()
                  if isinstance(v, dict) and v.get("changed")}
        kind = user_kind_of(asset)
        req = {"ability": recipe["ability"], "words": user_words_of(asset),
               "quality": recipe.get("quality") or "quick", "settings": settings,
               "seed": int(recipe["seed"]), "from_asset": asset.get("id"),
               "mode": CHANGE_MODE,
               "recipe_pin": {"id": run["recipe_id"], "version": int(run["recipe_version"])},
               "lever_values": levers or None,
               "tweak_of": asset.get("id"),
               "tweak_group": run.get("tweak_group") or asset.get("id"),
               "tweak_words": None,
               **({"kind": kind} if kind else {})}
        notes = notes_of(recipe.get("changes"))
        if notes:
            step = run.get("prompt") if isinstance(run.get("prompt"), dict) else {}
            req["changes"] = notes
            if step.get("base"):
                req["base"] = step["base"]
            elif step.get("base_why"):
                req["base_why"] = step["base_why"]
    settings = {k: v for k, v in (req.get("settings") or {}).items()
                if k not in ("width", "height")}
    settings.update({n: c["to"] for n, c in changed.items()})
    req["settings"] = settings
    req["run_changes"] = {"way": REMAKE_WAY, "format": changed}
    return req


def _outpaints(mode) -> bool:
    """Does the mode registry file this mode under :data:`OUTPAINT_TERM`?"""
    return any(str(src).partition(":")[2].strip().lower() == OUTPAINT_TERM
               for src in getattr(mode, "sources", ()) or ())


def _port_of(mod: dict, media: str) -> Optional[str]:
    """The Module's port that takes ``media`` (one Make can fill)."""
    from okuro.media.module_runner import PORT_SLOTS

    for port, spec in (mod.get("ports") or {}).items():
        if (spec or {}).get("media", port) == media and port in PORT_SLOTS:
            return port
    return None


def extend_module(media: Optional[str]) -> Optional[dict]:
    """The LIVE way to extend a result of ``media``: ``{"module", "mode",
    "recipe", "ports": {media: port}}`` — a live Module with a live Recipe
    that declares a mode the registry files under :data:`OUTPAINT_TERM`, which
    makes ``media`` from ``media`` + only what okuro makes for it
    (:data:`EXTEND_MAKES`) + words, and whose graph reads each of those ports
    (a request of them runs as that mode). None when there is none: the
    option is absent."""
    if media not in EXTEND_PADS:
        return None
    try:
        from okuro.ai_models import modes as M
        from okuro.ai_models import recipes as R
        from okuro.media.module_runner import PORT_SLOTS

        for mod in R.list_modules(status=R.LIVE):
            for rec in R.list_recipes(module=mod["id"], status=R.LIVE):
                for mode_id in R.declared_modes(rec, mod):
                    mode = M.get(mode_id)
                    if (mode is None or not _outpaints(mode) or mode.output != media
                            or media not in mode.inputs
                            or set(mode.inputs) - {media, "text", *EXTEND_MAKES}):
                        continue
                    takes = [m for m in mode.inputs if m != "text"]
                    ports = {m: _port_of(mod, m) for m in takes}
                    if not all(ports.values()):
                        continue
                    if not set(ports.values()) <= R._mode_ports(rec, mode_id):
                        continue
                    probe = {PORT_SLOTS[p][0]: "x" for p in ports.values()}
                    if R.mode_for(mod["id"], probe, rec=rec, mod=mod) != mode_id:
                        continue
                    return {"module": mod, "mode": mode_id, "recipe": rec, "ports": ports}
    except Exception as exc:  # noqa: BLE001 — no store: no extend offered
        log.debug("extend Module lookup failed: %s", exc)
    return None


def _size_in(rec: dict, quality: str, values: dict) -> Optional[tuple[int, int]]:
    """The pixel size ``rec``'s own size rule gives a run of these format
    values (None when the rule decides no size)."""
    from okuro.inference.recipe_graph import values_for

    v = values_for(rec, quality, user={k: x for k, x in values.items() if x is not None})
    w, h = v.get("width"), v.get("height")
    return (int(w), int(h)) if w and h else None


def extend_params(asset: dict, params: dict[str, dict], current: dict) -> list[str]:
    """The formats whose values change the PROPORTIONS the result's own Recipe
    makes (by its size rule) — the ones an extend can reach; [] when the
    Recipe decides no size or none of them changes it."""
    from okuro.ai_models import recipes as R

    run = (asset.get("meta") or {}).get("run") or {}
    quality = ((asset.get("meta") or {}).get("recipe") or {}).get("quality") or "quick"
    try:
        rec = (R.get(run["recipe_id"], int(run["recipe_version"]))
               if run.get("recipe_id") and run.get("recipe_version") is not None else None)
    except Exception:  # noqa: BLE001 — no store: no proportions known
        rec = None
    if rec is None:
        return []
    out = []
    for name, spec in params.items():
        samples = spec.get("values") if spec.get("kind") == "choice" else list(spec["range"])
        ratios = set()
        for value in samples or []:
            size = _size_in(rec, quality, {**current, name: value})
            if size is None:
                break
            ratios.add(round(size[0] / size[1], 3))
        else:
            if len(ratios) > 1:
                out.append(name)
    return out


def _padded(path, target: tuple[int, int]) -> tuple[bytes, bytes, list, list]:
    """The picture at ``path`` on a canvas of ``target``'s proportions —
    every pixel kept, centred; the new area grey and transparent — and the
    mask of the new area (white = paint, black = keep). Returns (picture PNG,
    mask PNG, [w, h] before, [w, h] after)."""
    from PIL import Image

    with Image.open(path) as im:
        pic = im.convert("RGBA")
    w, h = pic.size
    tw, th = target
    if tw * h > th * w:
        cw, ch = int(round(h * tw / th)), h
    else:
        cw, ch = w, int(round(w * th / tw))
    canvas = Image.new("RGBA", (cw, ch), _PAD_GREY)
    x, y = (cw - w) // 2, (ch - h) // 2
    canvas.paste(pic, (x, y))
    mask = Image.new("L", (cw, ch), 255)
    mask.paste(0, (x, y, x + w, y + h))
    out = []
    for img in (canvas, mask):
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        out.append(buf.getvalue())
    return out[0], out[1], [w, h], [cw, ch]


def extend_says(mod: dict, asset: dict, changed: Optional[dict] = None,
                params: Optional[dict] = None) -> str:
    """What "Keep it, extend it" does, in the owner's words ("… extends it to
    portrait", :func:`format_words`)."""
    noun = _MEDIA_NOUN.get(media_of(asset) or "", "result")
    if changed and params is None:
        params = _params_of(asset)
    to = f" to {format_words(changed, params)}" if changed else " to another format"
    return (f"{mod.get('label') or mod.get('id')} keeps this {noun} and extends it{to}. "
            f"Only the new area around it is painted.")


def extend_from_asset(asset: dict, fmt: Optional[dict]) -> dict:
    """The request of "Keep the picture, extend it" (``action=extend``): the
    result padded to the proportions its own Recipe gives the new format, and
    the mask of the new area, go to the ports of the LIVE extending Module
    (:func:`extend_module`) with the user's words (:func:`user_words_of`) —
    "Edit this"'s seam: a new
    seed, linked by ``tweak_of`` / ``tweak_group``. ``run_changes`` = {"way":
    "extend", "format", "size": {from, to}, "module"} -> meta.run.changes.

    Raises :class:`NoExtend` when no live Module extends this kind of result,
    ``ValueError`` when the result cannot be extended to that format."""
    from okuro.ai_models import recipes as R
    from okuro.assets import store
    from okuro.media.module_runner import PORT_SLOTS

    media = media_of(asset)
    way = extend_module(media)
    if way is None:
        raise NoExtend(NO_EXTEND.format(noun=_MEDIA_NOUN.get(media or "", "result")))
    meta = asset.get("meta") or {}
    recipe = meta.get("recipe") or {}
    run = meta.get("run") or {}
    words = user_words_of(asset)
    if not recipe.get("ability") or words is None:
        raise ValueError("no recipe kept for this item")
    params = format_params(_module_row(recipe["ability"]), _result_recipe(asset))
    current = current_format(asset, params)
    can = extend_params(asset, params, current)
    if not can:
        raise ValueError("none of this result's formats changes its proportions, so there "
                         "is nothing to extend")
    if isinstance(fmt, dict) and set(fmt) - set(can):
        raise ValueError(f"extending keeps this result, so only {', '.join(can)} can change "
                         "that way")
    changed = format_change({n: params[n] for n in can}, current, fmt)
    quality = recipe.get("quality") or "quick"
    rec = R.get(run["recipe_id"], int(run["recipe_version"]))   # extend_params read it
    target = _size_in(rec, quality, {**current, **{n: c["to"] for n, c in changed.items()}})
    path = store.resolve_file(asset)
    if target is None or path is None:
        raise ValueError("this result's file or its new size is not known here")
    pic, mask, before, after = _padded(path, target)
    if before == after:
        raise ValueError("this result already has that format's proportions")
    mod = way["module"]
    port_pic, port_mask = way["ports"][media], way["ports"][EXTEND_MAKES[0]]
    pic_id = save_input(pic, filename=f"extend-{asset.get('id')}.png", mime="image/png")["id"]
    mask_id = save_input(mask, filename=f"extend-mask-{asset.get('id')}.png",
                         mime="image/png")["id"]
    return {"ability": mod["id"], "words": words, "quality": quality,
            "settings": {PORT_SLOTS[port_pic][0]: pic_id, PORT_SLOTS[port_mask][0]: mask_id},
            "seed": None, "from_asset": asset.get("id"), "mode": EXTEND_MODE,
            "tweak_of": asset.get("id"),
            "tweak_group": run.get("tweak_group") or asset.get("id"),
            "tweak_words": None,
            "run_changes": {"way": EXTEND_WAY, "format": changed,
                            "size": {"from": before, "to": after}, "module": mod["id"]}}


def formats_of(asset: dict) -> dict:
    """GET /api/make/from/{id}/formats: the result's Module's OWN format
    choices — each with the values it offers as ``{value, label}``
    (:func:`format_values`; a range's offered steps too) — with the
    result's values, whether it can be re-made in another
    format (``remake`` + its words, or None and ``why``), and whether a live
    Module can extend it (``extend_available``; ``extend`` only then — the
    formats it reaches, the Module, its words). Never a claim the data does
    not back."""
    recipe = (asset.get("meta") or {}).get("recipe") or {}
    ability = recipe.get("ability")
    params = format_params(_module_row(ability) if ability else None, _result_recipe(asset))
    current = current_format(asset, params)
    noun = _MEDIA_NOUN.get(media_of(asset) or "", "result")
    keep = ("kind", "range", "default", "label")
    why = remake_refusal(asset) if params else (
        "this result's Module offers no format" if ability else "no recipe kept for this item")
    out: dict = {
        "module": ability,
        "formats": [{"param": n, **{k: v for k, v in spec.items() if k in keep},
                     "values": format_values(n, spec, params),
                     "current": current.get(n)} for n, spec in params.items()],
        "current": current,
        "remake": None if why else {"action": CHANGE_MODE, "says": REMAKE_SAYS.format(noun=noun)},
        "why": why,
        "extend_available": False,
    }
    way = extend_module(media_of(asset)) if params else None
    can = extend_params(asset, params, current) if way is not None else []
    if way is not None and can:
        mod = way["module"]
        out["extend_available"] = True
        out["extend"] = {"action": EXTEND_MODE, "module": mod["id"],
                         "label": mod.get("label"), "formats": can,
                         "says": extend_says(mod, asset)}
    return out


# --- the page's one read ---------------------------------------------------------

def _free_gb() -> Optional[float]:
    """Free space on the disk a set-up downloads to (GiB, shown as GB) — the
    first model store, not the bundle store, which may be another disk."""
    try:
        from okuro.ai_models.space import free_gb

        return free_gb()
    except Exception:  # noqa: BLE001
        return None


#: Draw's set-up card: where a picture model comes from (decision Q2 = A).
ONBOARD_PICTURE = "Onboard a picture model in Discoveries."


def _setup_offer(row: dict) -> dict:
    """What the inline set-up card can promise, with nothing invented.

    ``can_setup`` is never true: okuro sets up no model of its own choice — a
    picture model is onboarded in Discoveries (owner D6; Onboarding v2 P5,
    decision Q2 = A), and Draw's card says so. Other abilities get the card
    with the button off and ``note`` saying why.
    """
    from okuro.ai_models.space import disk_fit

    size = row.get("size_gb")
    free = _free_gb()
    fit = disk_fit(size, free)
    can = False
    if row.get("state") == "can_add":
        note = (ONBOARD_PICTURE if row.get("id") == "draw"
                else "Set-up for this ability is not built yet.")
    else:
        note = row.get("message")
    return {
        "fits": fit["fits"],
        "fit_text": fit["text"],
        "adds": ABILITY_ADDS.get(row.get("id") or "", ""),
        "size_gb": size if size else None,
        "time_s": row.get("time_s"),
        "free_gb": free,
        "free_after_gb": round(free - size, 1) if (free is not None and size) else None,
        "can_setup": can,
        "note": note,
    }


def makes_now(aid: str, row: dict, *, dm=None) -> tuple[bool, bool]:
    """``(runnable, cloud)`` — can a make of this ability start on this
    computer now, as GET /api/make says (``runnable``): a Module that makes
    (a seed runner, one that needs a file, a data Module) whose ability row is
    ready, or one the cloud picture route runs (``cloud``, Q6). THE rule the
    Make page and a Studio run's palette both read."""
    dm = data_modules() if dm is None else dm
    cloud = bool(aid in RUNNABLE and row.get("state") != "ready" and cloud_route(aid, row))
    makes = aid in RUNNABLE or aid in NEEDS or aid in dm
    return bool(makes and (row.get("state") == "ready" or cloud)), cloud


def state(*, amap: Optional[dict] = None, queue: Optional[MakeQueue] = None) -> dict:
    """Everything the Make page needs in one read: each ability's state and
    set-up offer, the Quick/Best estimates (measured, or absent), the line —
    and each Module's ``readiness`` (ai_models.readiness: state, says, action)."""
    if amap is None:
        from okuro.ai_models.abilities import ability_map

        amap = ability_map()
    from okuro.media import picture_in

    q = queue or QUEUE
    out = []
    dm = data_modules()
    mods = _module_rows()
    # the picture-in rule as the page reads it: what a Module does with a
    # picture (its group's label is data: the registry and the Modules' names)
    group_label = picture_in.group_labels(mods.values())
    verdicts: dict = {}
    for row in amap.get("abilities") or []:
        aid = row.get("id")
        ests = {}
        sets = {}
        starts = {}
        picture = {}
        for quality in ("quick", "best"):
            sets[quality] = settings_for(aid, quality)
            ests[quality] = estimate(aid, quality, amap=amap)
            try:
                eng = choose_engine(aid, quality, amap)
                starts[quality] = None if eng == CLOUD_DRAW else start_estimate(aid, eng)
                picture[quality] = aid == "film" and film_starts_from_picture(row, eng)
            except (NotReady, KeyError):
                starts[quality] = None
                picture[quality] = False
        runnable, cloud = makes_now(aid, row, dm=dm)
        verdicts[aid] = (runnable, cloud)
        mod = mods.get(aid) or {}
        # the picture-in rule, per model: the files it takes (its data
        # Recipe's modes) — Make offers only these once a file is chosen
        models = models_of(row, cloud=cloud,
                           takes=lambda eng, aid=aid, mod=mod: engine_takes(aid, eng, mod or None))
        group = picture_in.group_of(mod) if mod else None
        # the length rule: what the Module offers of each range format (Film's
        # seconds) = the union over its Ready models' Recipes (format_bounds),
        # with the basis; the knob's range in user_params is that union
        bounds = format_bounds_view(aid, mod, row) if mod else {}
        user_params = mod.get("user_params") or {}
        lifted = {k: {**user_params[k], "range": b["range"]} for k, b in bounds.items()
                  if b["range"] != b["own"]}
        out.append({
            "id": aid, "name": row.get("name"), "state": row.get("state"),
            "label": row.get("label"), "message": row.get("message"),
            # See / Listen run once a picture / sound is dropped ("needs").
            "runnable": runnable,
            "needs": _needs_of(aid, dm),
            # The Module contract (R7): where the Make tab lists it, the only
            # knobs it shows, what it takes and makes; seed = has its own code.
            "placement": mod.get("placement"), "position": mod.get("position"),
            "user_params": {**user_params, **lifted}, "ports": mod.get("ports") or {},
            "format_bounds": bounds,
            "output": (mod.get("output") or {}).get("type"),
            # what it DOES — the mode registry's variants of its modes ("music",
            # "speech" …): a page keys behaviour on this, never on the Module's id
            "variants": _variants(mod.get("modes") or []),
            # the node it is in Studio, by what it does (the registry's word; None = its name)
            "node": _node_word(mod.get("modes") or []),
            # how many results one make may ask for (Draw's count, Film's …)
            "counts": counts_for(aid, mod) if mod else [],
            "seed": aid in RUNNERS_SEED,
            # Q6: the result comes from the cloud picture engine, not this computer
            "cloud": cloud,
            "estimates": ests, "starts": starts, "settings": sets,
            # Film: the engine Quick / Best runs can start from a picture
            "starts_from_picture": picture,
            "setup": None if (row.get("state") == "ready" or cloud) else _setup_offer(row),
            # The user's own engines (added from their files) that passed their
            # test: never Quick / Best, chosen by name on the Make page.
            "own_engines": own_engines(row),
            # model chips: every READY model of the Module (benched ones
            # marked, paid routes marked) — every active chip makes; each says
            # the files it takes (``takes``)
            "models": models,
            # its models installed and proven here that WAIT for room on the
            # graphics card: listed (a busy card is not "no model"), never a pin now
            "waiting_models": models_of(row, status="waiting",
                                        takes=lambda eng, aid=aid, mod=mod: engine_takes(aid, eng, mod or None)),
            # picture-in: the files the Module takes (modes, when-modes, ports)
            # and what it does with a picture — {id, label} or None
            "takes": sorted(picture_in.module_takes(mod)) if mod else [],
            # the file sets its modes RUN (picture_in.module_runs): Shape's ports
            # take words or a picture, its one mode a picture — [["image"]];
            # a request none of them runs runs its chain first (draw-first)
            "runs": picture_in.module_runs(mod) if mod else None,
            "picture_group": ({"id": group, "label": group_label.get(group, group)}
                              if group else None),
        })
    # ONE readiness truth (ai_models.readiness): usable, why not, the one fix —
    # the object Studio, Abilities and Models read too
    from okuro.ai_models import readiness as RD

    ready = RD.for_rows(amap.get("abilities") or [], modules=mods,
                        makes=lambda aid, _row: verdicts[aid])
    for a in out:
        a["readiness"] = ready.get(a["id"])
    return {"abilities": out, "jobs": q.list(), "draw": draw_options(),
            "picture_groups": picture_in.groups(mods.values())}


def _variants(mode_ids) -> list[str]:
    from okuro.ai_models.modes import variants

    return variants(mode_ids)


def _node_word(mode_ids) -> Optional[str]:
    from okuro.ai_models.modes import node_word

    return node_word(mode_ids)


def purpose_of(ability: str) -> str:
    """Why a make of ``ability`` asks okuro's gateway, in the GPU page's words:
    "Make · <the Module's name>" (its label; the id when it has none)."""
    try:
        from okuro.ai_models import recipes as R

        mod = R.get_module(str(ability)) or {}
    except Exception:  # noqa: BLE001 — no store: the id
        mod = {}
    return f"Make · {mod.get('label') or mod.get('name') or ability}"


def _module_rows() -> dict[str, dict]:
    """Every LIVE Module row by id ({} when the store is unreachable)."""
    try:
        from okuro.ai_models import recipes as R

        return {m["id"]: m for m in R.list_modules(status=R.LIVE)}
    except Exception as exc:  # noqa: BLE001
        log.debug("module rows unavailable: %s", exc)
        return {}


def own_engines(row: dict) -> list[dict]:
    """The ability's engines the user added from their own files and that
    passed their test here — what Make's engine choice offers."""
    names = engine_names(row)
    return [{"id": e["id"], "name": names.get(e["id"]) or _name_of(e), "family": e.get("family")}
            for e in (row.get("details") or {}).get("engines") or []
            if e.get("own") and e.get("status") == "ready"]


def draw_options() -> dict:
    """The picture shapes and counts Make offers, with each shape's size on a
    1-megapixel engine (the size shown; the engine's Recipe sets the real one)."""
    return {"shapes": [{"id": k, "label": v[0], "width": v[1], "height": v[2]}
                       for k, v in DRAW_SHAPES.items()],
            "counts": list(DRAW_COUNTS), "default": dict(DRAW_SETTINGS)}


__all__ = ["ABILITY_ADDS", "CHIP_FIELDS", "current_origin", "origin_now", "origin_of_process",
           "CLOUD_DRAW", "DRAW_COUNTS", "DRAW_SETTINGS",
           "DRAW_SHAPES", "FILM_MAX_SECONDS", "INPUT_FOLDER", "MULTI_KINDS", "counts_for",
           "LISTEN_SETTINGS", "MakeJob", "MakeQueue", "NEEDS", "NEEDS_PICTURE", "NEEDS_SOUND",
           "NotReady", "QUEUE", "RUNNABLE", "ScopedQueue", "RUNNERS_SEED", "data_modules", "module_needs", "choose_engine", "cloud_route",
           "canonical_words",
           "draw_options", "estimate", "input_seconds", "run_refusal",
           "input_title", "own_engines", "recipe_from_asset", "recipe_of", "tweak_from_asset",
           "TWEAK_MODE", "CHANGE_MODE", "CHANGE_SAYS", "EDIT_MODE", "EDIT_VARIANT",
           "change_from_asset", "change_ways", "edit_from_asset", "edit_module", "edit_says",
           "media_of", "says_for", "SPEAK_APPLIES", "WRITE_APPLIES", "SEE_APPLIES", "LISTEN_APPLIES",
           "RUNNER_APPLIES", "SEE_MAX_TOKENS", "listen_kwargs",
           "save_input", "settings_for", "state",
           # model shelf M1
           "AllBenched", "PIN", "FAVOURITE", "SUGGESTION", "MODULE", "KIND_USER", "KIND_GUESS",
           "KIND_UNSURE", "PICK_RECORD", "checked_kind", "guess_kind", "pick_engine", "pick_for",
           "pick_of", "pick_record", "shelf_kinds", "user_kind_of",
           # model chips
           "CLOUD_NAME", "engine_name", "estimate_many", "load_estimate", "load_times",
           "model_name", "models_of", "engine_names", "LISTED", "pin_gate", "pick_says", "price_of",
           "LOAD_UNKNOWN",
           "model_basis", "counted", "models_basis",
           # model shelf M2
           "COMPARE_BASE_WHY", "COMPARE_MODE", "compare_from_asset", "model_of",
           "user_words_of", "MODEL_NOT_RECORDED", "is_cloud_route", "model_named",
           # model shelf M5
           "EXTEND_MODE", "EXTEND_WAY", "REMAKE_WAY", "NoExtend", "current_format",
           "extend_from_asset", "extend_module", "extend_params", "extend_says",
           "format_change", "format_params", "format_words", "formats_of",
           "remake_from_asset", "remake_refusal", "remake_says",
           "RANGE_STEPS", "format_values", "format_word", "range_values",
           # length rule (Recipe settings.format_bounds)
           "SKIP_LENGTH", "range_formats", "engine_lengths", "asked_lengths",
           "lengths_fit",
           "length_refusal", "format_bounds_view", "checked_format"]
