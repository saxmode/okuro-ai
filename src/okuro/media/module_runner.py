# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: THE Make runner of every data Recipe — comfy-graph here, runtime-http
#          through inference/runtime_http (Onboarding v2 P2) — (okuro-produce R7;
#          Onboarding v2 P1): any Module — a data-only one or one of the
#          eight seed Modules — whose job runs a comfy-graph Recipe (its live
#          one, or the version a test run pins) runs here with the Module's
#          PORTS (words, a picture, a sound, a clip). The run's MODE comes
#          from those ports and the Recipe's declared modes; the engine's
#          licence record gates the run. Every saved file of the Module's
#          OUTPUT kind (image, video, audio, 3d, or a derived picture: depth /
#          normal / mask) is kept in Made. One runner per output kind is one
#          code path: ComfyAdapter.run_graph fetches every saved file; the
#          kind decides which ones are results. A derived picture is kept as
#          a PICTURE tagged with its kind; a graph that saves several gives
#          one primary result + linked extras. No model family is read
#          anywhere on this path; the seed Modules' code runners (media/
#          make.py RUNNERS) run only jobs with no graph Recipe.
# index:
#   OUTPUT_EXTS / OUTPUT_MIME / PORT_SLOTS / class RunRefused
#   def recipe_of_job       (pinned version, else the live Recipe; never v0; the
#                            view of the run's mode — from the request's ports)
#   def engine_licence      (the engine bundle's licence record, for run_graph)
#   def empty_slots         (CHAR-R: the slots of the optional ports a request leaves
#                            empty — the run turns them off, comfy_registry.switch_off)
#   def refuse_unread_ports (review B1: a given file port the run's artefact — graph
#                            slot or runtime request — does not read: refused, both runners)
#   def port_inputs         (the request's picture / sound / clip / mask -> uploads +
#                            slot values; the mask port: model shelf M5's extend)
#   def prompt_of           (THE prompt step, okuro-produce P2: the Recipe's translator,
#                            then its rewrite — what the model gets, for both runners;
#                            a "Change it" run's notes go to the translator too, with
#                            the words the model got last time as their base)
#   def written_prompt      (the prompt step written ONCE per job: a run asked again —
#                            a GPU wait — sends the same words, never translates again)
#   def write_prompt        ("More of this" with a count: a take's prompt written AHEAD of
#                            its run, checked as the run checks it; a take's place rides
#                            to the translator — prompt_of's variant) = draft_prompt
#                            (written) + check_prompt (checked): two steps of
#                            media/prompts_ahead
#   def research_notes     (research before writing, every run whose Recipe writes a
#                            prompt: a list row's phrases, else the request's / the term
#                            finder's terms — media/research; latest round + which)
#   def _refuse_minor_subject (test runs: no child or minor in the words the
#                            model would get — ai_models.testset_subjects; isolated
#                            runs: the extension's own word check)
#   def module_knobs        (the Module row's choice / range knobs: their values ride
#                            to the Recipe slot of the same name — values_for)
#   def fill_graph         (Recipe + quality + words + ports -> the graph to submit)
#   def results_of_kind     (saved files -> the ones of the output kind)
#   def picture_role / split_results (derived pictures: primary + extras by name)
#   def made_by_request     (the Made items an identical request already made:
#                            Recipe id + version + the final graph's sha256)
#   def _driver_session / _drive_pre / _drive_post (okuro-produce P2: the
#                            Recipe's driver — agent code in the runtime's own
#                            Python, inference/recipe_driver — pre after the
#                            levers, before fill_graph; post over the saved files)
#   def run_module          (the runner: Make job + progress -> asset ids; lever
#                            values laid over the version, every slot recorded)
# AGENT_HEADER_END -->
"""Run a data-only Module: its Recipe, its ports, its output kind.

**What makes it generic.** Nothing here names a Module. The Module row says
what it takes (``ports``) and makes (``output.type``); the Recipe says how one
model does it (graph + input map + settings per quality). A port's file is
uploaded to the ComfyUI that runs the graph and its stored name is filled into
the Recipe slot named after the port (``image`` — and ``start_image``, the
slot name templates use for a starting picture —, ``audio``, ``video``).

**Derived pictures.** A Module whose output is ``depth``, ``normal`` or
``mask`` keeps its result as an ``image`` asset tagged with that kind (Made
shows a picture; a later mode takes it as its picture). Which saved file is
which comes from the NAME the graph saved it under: ComfyUI's SaveImage
writes ``<filename_prefix>_00001_.png``, so a Recipe graph that saves
several maps names each save node by its kind (``depth``, ``normal``,
``mask``). A file named for the Module's own kind — or for no kind — is a
result; a file named for another derived kind is an EXTRA, kept as a picture
linked to the first result (``meta.extra_of``; the result lists them in
``meta.extras``) and not counted as a result of the run.

**What it refuses.** A Module with no live Recipe for the job's engine, a
Recipe that is not ``comfy-graph`` (only a graph can run without code), a
request whose ports fit no declared mode, a missing required port, a licence
that blocks the use, a run that saved no file of the output kind. The
refusals that a retry would meet again are :class:`RunRefused` — a failed
job carries them as permanent (jobs/failure.py).
"""

from __future__ import annotations

from contextlib import nullcontext
import logging
from pathlib import Path
import re
from typing import Any, Callable, Optional

from okuro.ai_models.modes import PICTURE_OUTPUTS
from okuro.ai_models.recipes import (FILE_MEDIA, GENERIC_OUTPUTS, ROLE_PORTS, output_carrier,
                                     port_slots, store_kind)

log = logging.getLogger("okuro.media.module_runner")

#: Saved-file extensions per media kind (what counts as a result) — and per
#: combined output the registry names, its carrier's (a clip with sound is a
#: video file: recipes.output_carrier).
_PICTURE_EXTS = (".png", ".jpg", ".jpeg", ".webp")
_KIND_EXTS: dict[str, tuple[str, ...]] = {
    "image": _PICTURE_EXTS,
    **{k: _PICTURE_EXTS for k in PICTURE_OUTPUTS},
    "video": (".mp4", ".webm", ".mov", ".mkv"),
    "audio": (".mp3", ".flac", ".wav", ".ogg", ".opus", ".m4a"),
    "3d": (".glb", ".gltf", ".obj", ".ply"),
}
OUTPUT_EXTS: dict[str, tuple[str, ...]] = {
    **_KIND_EXTS,
    **{o: _KIND_EXTS[output_carrier(o)] for o in GENERIC_OUTPUTS if o not in _KIND_EXTS},
}
OUTPUT_MIME: dict[str, str] = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
    ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
    ".mkv": "video/x-matroska", ".mp3": "audio/mpeg", ".flac": "audio/flac",
    ".wav": "audio/wav", ".ogg": "audio/ogg", ".opus": "audio/opus", ".m4a": "audio/mp4",
    ".glb": "model/gltf-binary", ".gltf": "model/gltf+json", ".obj": "model/obj",
    ".ply": "application/octet-stream",
}
#: Port -> (the request setting carrying its Made item id, the Recipe slots
#: its uploaded name fills) for the ports okuro's own surfaces know: one per
#: file medium of the mode registry plus the role ports of the Module
#: contract — DERIVED by the one rule (recipes.port_slots: the setting and the
#: first slot are the port's own name; the start picture also fills
#: start_image). A run reads its Module's OWN declared ports (recipes.
#: file_ports), so a port not in here is honoured the same way, never skipped.
PORT_SLOTS: dict[str, tuple[str, tuple[str, ...]]] = {
    p: port_slots(p)
    for p in (*FILE_MEDIA, *(r for roles in ROLE_PORTS.values() for r in roles))}


class RunRefused(RuntimeError):
    """A refusal before any run that a retry meets again (no Recipe for the
    engine, a mode the request does not fit, a missing port …): permanent."""


#: Asset store kind + Made folder per output kind (a combined output: its
#: carrier's — a clip with sound is kept with the clips).
_KIND_STORE = {"image": ("image", "pictures"), "video": ("video", "clips"),
               "audio": ("audio", "sounds"), "3d": ("3d", "shapes"),
               **{k: ("image", "pictures") for k in PICTURE_OUTPUTS}}
_STORE = {**_KIND_STORE, **{o: _KIND_STORE[output_carrier(o)] for o in GENERIC_OUTPUTS
                            if o not in _KIND_STORE}}


def recipe_of_job(module: str, engine: Optional[str], pin: Optional[dict], *, db=None,
                  mode: Optional[str] = None, settings: Optional[dict] = None,
                  module_row: Optional[dict] = None) -> dict:
    """The Recipe this run uses: the PINNED version (a test run), else the
    live one — as the view of the run's mode (its own graph, when the Recipe
    carries one per mode). The mode is ``mode`` when given, else the one the
    request's ports (``settings``) fit among the Recipe's declared modes
    (:func:`okuro.ai_models.recipes.mode_for`). This runner never wraps code,
    so no Recipe is a refusal, never a fallback (no v0 legacy seed)."""
    from okuro.ai_models import recipes as R

    if pin:
        try:
            rec = R.resolve_pin(pin, module=module, model_ref=engine, db=db)
        except R.RecipeError as exc:
            raise RunRefused(str(exc)) from exc
    else:
        rec = R.recipe_for(module, None, engine or "", db=db)
    if rec is None:
        raise RunRefused(f"{module} has no live way to run on this engine yet")
    if rec.get("runner") not in R.DATA_RUNNERS:
        raise RunRefused(f"{module} runs only a stored artefact — a graph or a runtime "
                         f"request (its Recipe's runner is {rec.get('runner')!r})")
    if mode is None and settings is not None:
        mode = R.mode_for(module, settings, rec=rec, mod=module_row, db=db)
        if mode is None:
            raise RunRefused(R.mode_refusal(module, settings, rec=rec, mod=module_row, db=db))
    try:
        return R.for_mode(rec, mode)
    except R.RecipeError as exc:
        raise RunRefused(str(exc)) from exc


def engine_licence(engine: Optional[str]) -> Optional[dict]:
    """The licence record of the engine that runs — its bundle's (what the
    user accepted at Try). None when the engine has no bundle here."""
    if not engine:
        return None
    from okuro.media.make import _load_engine_bundle

    b = _load_engine_bundle(str(engine))
    lic = getattr(b, "license", None) if b is not None else None
    return lic if isinstance(lic, dict) else None


def _asset_file(asset_id: str, media: str) -> Path:
    from okuro.assets import store

    row = store.get_asset(asset_id)
    # a medium is kept as its store kind (a mask / depth map is a picture)
    kept = store_kind(media)
    kinds = (kept, "illustration") if kept == "image" else (kept,)
    if not row or row.get("kind") not in kinds:
        raise RuntimeError(f"the {media} to start from is not a {media} from Made")
    path = store.resolve_file(row)
    if path is None:
        raise RuntimeError(f"the {media} file is gone")
    return Path(path)


#: The plain noun of a port's medium in a refusal ("needs a picture").
_NOUN = {"image": "picture", "audio": "sound", "video": "clip", "3d": "3D model"}


def _noun(port: str, spec: dict) -> str:
    """A port's plain noun with its article: "a picture", "a last picture",
    "a style picture". A role port says the word okuro said for it before the
    "use as" catalogue (use_as.LEGACY: end_frame -> "last", the word Make's
    own refusal uses — media/make.py "needs a last picture"), else its
    catalogue word. One wording per refusal until Make's says the catalogue
    word too."""
    from okuro.media.use_as import LEGACY, canonical, word_of

    noun = _NOUN.get(spec["media"], spec["media"])
    role = spec.get("role")
    if role:
        old = next((w for w, rid in LEGACY.items() if rid == canonical(role)), None)
        said = f"{old or word_of(role)} {noun}"
    elif spec.get("roles"):
        said = f"reference {noun}"          # a reference port: one of several roles
    else:
        said = noun
    return f"{'an' if said[:1].lower() in 'aeiou' else 'a'} {said}"


def port_inputs(module_row: dict, settings: dict,
                input_map: Optional[dict] = None) -> tuple[dict[str, bytes], dict, dict]:
    """The request's files for the Module's ports — EVERY file port its row
    declares (data, recipes.file_ports; the words come as words).

    Returns ``(uploads, values, user)``: ``uploads`` = placeholder name ->
    bytes for :meth:`ComfyAdapter.run_graph`; ``values`` = Recipe slot ->
    placeholder (``@input:<name>``, replaced by the stored name); ``user`` =
    facts the Recipe's size rule reads (``picture_size``). A required port
    without its file raises ValueError. A port okuro cannot pass, or — with
    the run's ``input_map`` — a given file no slot of the graph reads, is a
    :class:`RunRefused`: a person's file is never dropped silently."""
    from okuro.ai_models import recipes as R

    uploads: dict[str, bytes] = {}
    values: dict = {}
    user: dict = {}
    label = module_row.get("label") or module_row.get("id")
    try:
        ports = R.file_ports(module_row)
    except R.RecipeError as exc:
        raise RunRefused(str(exc)) from exc
    for port, spec in ports.items():
        key, slots = port_slots(port, spec)
        media = spec["media"]
        asset_id = (settings or {}).get(key)
        if not asset_id:
            if spec.get("required"):
                raise ValueError(f"{label} needs {_noun(port, spec)}")
            continue
        if input_map is not None and not any(s in input_map for s in slots):
            raise RunRefused(f"{label} got {_noun(port, spec)} ({port}), but the Recipe's "
                             f"graph has no slot for it ({' or '.join(slots)}) — it would be "
                             f"dropped, so nothing runs")
        path = _asset_file(str(asset_id), media)
        name = f"{port}_{asset_id}{path.suffix.lower()}"
        uploads[name] = path.read_bytes()
        for slot in slots:
            values[slot] = f"@input:{name}"
        if port == "image":
            from okuro.inference.generation import picture_size

            size = picture_size(path)
            if size:
                user["picture_size"] = size
    return uploads, values, user


def empty_slots(module_row: dict, settings: dict) -> set[str]:
    """The Recipe slots of every OPTIONAL file port the request leaves empty
    (CHAR-R): the run turns them OFF (comfy_registry.switch_off — a reference
    picture not brought drops its chain from the graph, never runs the graph's
    own file). A port okuro cannot pass is refused by :func:`port_inputs`."""
    from okuro.ai_models import recipes as R

    try:
        ports = R.file_ports(module_row)
    except R.RecipeError:
        return set()
    out: set[str] = set()
    for port, spec in ports.items():
        key, slots = port_slots(port, spec)
        if not spec.get("required") and not (settings or {}).get(key):
            out |= set(slots)
    return out


def refuse_unread_ports(module_row: dict, rec: dict, settings: dict) -> None:
    """Before EITHER runner (review B1): every file port the request fills
    must be read by the run's artefact — a slot of the mode's graph, or a
    placeholder of its runtime request (recipes._mode_ports reads both). A
    file nothing reads is a :class:`RunRefused` naming the port: a person's
    file is never dropped silently, whichever runner the Recipe uses."""
    from okuro.ai_models import recipes as R

    try:
        ports = R.file_ports(module_row)
    except R.RecipeError as exc:
        raise RunRefused(str(exc)) from exc
    mode = rec.get("served_mode")
    label = module_row.get("label") or module_row.get("id")
    # THE rule (recipes.unread_ports) — a Recipe compare refuses by it too
    for port in R.unread_ports(rec, mode, module_row, settings):
        spec = ports[port]
        slots = port_slots(port, spec)[1]
        what = ("request" if rec.get("runner") == "runtime-http" else
                f"graph ({' or '.join(slots)})")
        raise RunRefused(f"{label} got {_noun(port, spec)} ({port}), but "
                         f"{rec.get('id')} v{rec.get('version')} ({mode}) has no place for "
                         f"it in its {what} — it would be dropped, so nothing runs")


#: A run's frozen Prompt, read once per process (research_facts).
_RUN_PROMPTS: dict = {}


def _row_research(job) -> Optional[tuple[list[str], list[dict]]]:
    """A list run's row: ``(notes, used)`` of its Prompt's phrases (the run
    looked them up ahead of writing); None for anything that is no row."""
    set_row = getattr(job, "set_row", None) or {}
    run_id = set_row.get("run") if isinstance(set_row, dict) else None
    if not run_id:
        return None
    try:
        from okuro.media.prompt_sets import research
        from okuro.media.prompt_sets.run import get_run

        if run_id not in _RUN_PROMPTS:
            if len(_RUN_PROMPTS) > 64:
                _RUN_PROMPTS.clear()
            _RUN_PROMPTS[run_id] = (get_run(run_id) or {}).get("prompt") or {}
        return research.facts_used(_RUN_PROMPTS[run_id], set_row.get("values") or {})
    except Exception as exc:  # noqa: BLE001 — no notes: the writer works as before
        log.debug("research notes of run %s unreadable: %s", run_id, exc)
        return [], []


def research_facts(job) -> list[str]:
    """The research notes of a list run's row (media/prompt_sets/research):
    its run's frozen Prompt researches, and this row's phrases were looked up.
    Empty for anything else. The run's write-ahead step and the row's own
    Make step read the same notes — the same words for the writer, so the
    row's step is a memo hit."""
    got = _row_research(job)
    return got[0] if got else []


def research_notes(job, rec: dict) -> tuple[list[str], Optional[dict]]:
    """Research before writing (owner 2026-11-03), for EVERY run whose
    Recipe writes a prompt: ``(notes for the writer, the record for
    meta.run.prompt.research)``. A list run's row: its Prompt's phrases. Any
    other make: the request's terms (its research choice), else the term
    finder's (media/research.find_terms). New terms are searched on their
    own in normal mode; inside an isolation only the ones the owner ticked.
    Stored terms are reused — researched again (a new round) only when the
    request says so. The writer gets each term's LATEST round; the record
    says which. A test batch's run and a Recipe without a translator do not
    research (nothing would read the notes).

    A make whose request still matches a translate preview's SERVER-side
    ticket (``job.preview``, loaded and matched at submit —
    media/translate_preview.accepted) gets EXACTLY the rounds its preview
    used, and nothing is searched, found or deepened again: the research
    belongs to the words the user saw, and counts once."""
    from okuro.inference.recipe_translator import has_translator
    from okuro.media import research as R

    row = _row_research(job)
    if row is not None:
        notes, used = row
        return notes, ({"by": "list", "used": used} if used else None)
    ticket = getattr(job, "preview", None)
    if isinstance(ticket, dict) and "research" in ticket:
        if ticket["research"] is None:            # the preview researched nothing
            return [], None
        got = R.notes_at(ticket["research"])
        if got is not None:
            notes, used = got
            return notes, ({"by": "preview", "used": used} if used else None)
        # a round of the ticket is gone: research as a make without one
    choice = getattr(job, "research", None)
    from okuro.media.make import TEST_MODE

    if ((choice or {}).get("off") or getattr(job, "mode", None) == TEST_MODE
            or not has_translator((rec or {}).get("prompt"))):
        return [], None
    words = getattr(job, "words", "") or ""
    terms = list((choice or {}).get("terms") or []) if choice else R.find_terms(words)
    if not terms:
        return [], None
    from okuro.extensions.isolation import current

    new = R.pending(terms)
    asked = {R.key_of(t) for t in (choice or {}).get("search") or []}
    search = new if current() is None else [t for t in new if R.key_of(t) in asked]
    record: dict = {"by": "chosen" if choice else "found", "terms": terms}
    if search:
        got = R.research(search)
        record["searched"] = [t for t in search if R.key_of(t) in got["rounds"]]
        for k in ("refused", "failed"):
            if got[k]:
                record[k] = list(got[k])
    held = [t for t in new if t not in search]
    if held:
        record["not_searched"] = held            # an isolation: not ticked
    deep = [t for t in (choice or {}).get("deepen") or []
            if R.key_of(t) not in {R.key_of(s) for s in search}]
    if deep:
        got = R.deepen(deep)
        record["deepened"] = [t for t in deep if R.key_of(t) in got["rounds"]]
        for k in ("refused", "failed"):
            if got[k]:
                record[k] = record.get(k, []) + list(got[k])
    notes, used = R.notes(terms)
    record["used"] = used
    return notes, record


#: why Make's prompt step asks okuro's gateway (GET /okuro/callers, the GPU page)
PURPOSE_PROMPT = "Make · writing a prompt"


def prompt_of(rec: dict, job) -> dict:
    """THE prompt step of this run (okuro-produce P2): the Recipe's
    translator when it has one — Quick and Best alike — then its
    deterministic rewrite (:func:`okuro.inference.recipe_translator.prompt_step`).
    ``{"words", "sent", "translated"[, "translator"]}``; ``sent`` is what the
    model gets. A runtime request takes the words as given unless the Recipe
    translates (it never applied the deterministic rewrite). A "Change it"
    run carries the owner's notes (``job.changes``): the translator works
    them into the words and the step records them — on the words the model
    got last time (``job.base``, package B), or without them and the reason
    (``job.base_why``). Raises ``TranslatorFailed`` before anything is
    sent.

    Model shelf M1: when Make's kind guess rode on THIS engine's translator
    at submit (``job.guess_on`` = the engine), the step asks with the same
    confirmed kinds — the same instruction, so the words come from the memo
    and no second call is made; the kind line never reaches ``sent``. Any
    other run asks exactly as before."""
    from okuro.inference.recipe_driver import handles_prompt
    from okuro.inference.recipe_translator import prompt_step

    if handles_prompt(rec):
        # okuro-produce P2: the Recipe's driver makes the model's words (its
        # pre must return them) — okuro's translator is skipped; a "Change
        # it" run's notes travel to the driver with the words
        from okuro.inference.recipe_translator import notes_of

        if getattr(job, "camera", None):
            # belt and braces: submit refuses this; a camera is never dropped silently
            raise RunRefused("camera: this Recipe writes its own prompt in code (a driver), "
                             "which has no place for a camera")
        said = job.words or ""
        step = {"words": said, "sent": said, "translated": False, "by": "driver"}
        notes = notes_of(getattr(job, "changes", None))
        if notes:
            step.update({"changes": notes,
                         "base": str(getattr(job, "base", None) or "").strip() or None})
        return step
    kinds = None
    if getattr(job, "guess_on", None) and job.guess_on == getattr(job, "engine", None):
        from okuro.ai_models.model_shelf import confirmed_kinds

        kinds = confirmed_kinds(job.ability) or None
    variant = getattr(job, "variant", None)
    from okuro.bridge.local import asking_for
    from okuro.inference.prompt_assistant import for_make, route as assistant
    from okuro.media.make import TEST_MODE

    # a test run keeps the usual writer (onboarding is cloud, owner 2026-11-01);
    # every other make follows the switch on Make (inference/prompt_assistant)
    writer = nullcontext() if getattr(job, "mode", None) == TEST_MODE else for_make()
    # every model call of the step (research, translator) says why it asks (GPU page)
    with asking_for(PURPOSE_PROMPT), writer:
        # research before writing (owner 2026-11-03): the writer gets what the
        # web says its terms look like; the step records which round it used
        facts, researched = research_notes(job, rec)
        # a translate preview's ticket (server-side, matched at submit): its memo
        # row is the answer when it holds the ticket's very words (a take of "More
        # of this" writes its own prompt)
        ticket = getattr(job, "preview", None)
        pinned = ({"key": ticket["memo"], "text": ticket.get("translation")}
                  if isinstance(ticket, dict) and ticket.get("memo") and not variant
                  and not getattr(job, "camera", None) else None)
        step = prompt_step(rec, job.quality, job.words, mode=rec.get("served_mode"),
                           changes=getattr(job, "changes", None),
                           base=getattr(job, "base", None), base_why=getattr(job, "base_why", None),
                           kinds=kinds, facts=facts or None, variant=variant, pinned=pinned,
                           # camera slice: absent = the call of before, argument for argument
                           **({"camera": job.camera,
                               # a runtime request takes the words as given, rewrite not
                               # applied: the camera clause is put in THEM, never dropped
                               "camera_plain": rec.get("runner") == "runtime-http",
                               # Make views: one view of a set whose prompt is shared —
                               # written once, only the camera clause varies (media/views)
                               **({"camera_shared": True} if _shared_view(job) else {})}
                              if getattr(job, "camera", None) else {}))
        if researched:
            step["research"] = researched
        if (rec.get("runner") == "runtime-http" and not step["translated"]
                and "camera" not in step):
            step["sent"] = step["words"]
        if step.get("variant") and isinstance(variant, dict) and variant.get("group"):
            # "More of this": which make of several takes this result belongs to
            step["variant"] = {**step["variant"], "group": variant["group"]}
        if step.get("translated") and assistant() is not None:
            step["assistant"] = True             # the switch on Make wrote these words
        return step


def _shared_view(job) -> bool:
    """Is this job one view of a Make views set whose prompt is shared (media/views)?"""
    views = getattr(job, "views", None)
    if not isinstance(views, dict):
        return False
    from okuro.media.views import shares_prompt

    return shares_prompt(views)


def _prompt_key(rec: dict, job) -> list:
    return [rec.get("id"), rec.get("version"), rec.get("served_mode"),
            "best" if getattr(job, "quality", None) == "best" else "quick"]


def written_prompt(rec: dict, job) -> dict:
    """The prompt step of this run, written ONCE per job: a job asked again
    (it waited for GPU room — owner 2026-11-03) sends the words it already
    got, never translates again; another Recipe version or mode writes anew.
    The kept step is a copy — the run's checks read it like a new one."""
    key = _prompt_key(rec, job)
    kept = getattr(job, "_written", None)
    if isinstance(kept, dict) and kept.get("key") == key and isinstance(kept.get("step"), dict):
        return dict(kept["step"])
    step = prompt_of(rec, job)
    try:
        job._written = {"key": key, "step": dict(step)}
    except AttributeError:          # a job object that takes no attributes: written each run
        pass
    return step


def _refuse_minor_subject(job, step: dict) -> None:
    """Owner rule 2026-10-16: a TEST run (a test batch's pinned run) never
    depicts a child or a minor. Checked on the words the model would get —
    a translator writes English, so one English list reads every input
    language — and on the user's words. Before any runtime call. Inside an
    isolated scope (okuro.extensions.isolation) the extension's own word check
    reads the words the model would get. A Make outside one is checked only
    when the LOCAL PROMPT ASSISTANT wrote its prompt (the switch on Make): many
    local models answer anything, so the rule red holds is held on that path.
    Every other Make is not checked — the owner has not decided that."""
    from okuro.extensions.isolation import READS_MODEL_WORDS, check_texts, current
    from okuro.inference.prompt_assistant import written_locally
    from okuro.media.make import TEST_MODE

    iso = current()
    if iso is not None:
        check_texts(iso, [step.get("sent"), step.get("translation")], reads=READS_MODEL_WORDS)
        return
    testing = getattr(job, "mode", None) == TEST_MODE
    if not testing and not written_locally(step):
        return
    from okuro.ai_models.testset_subjects import RULE, RUN_REFUSED, minor_subjects

    words = minor_subjects(f"{step.get('sent') or ''}\n{step.get('words') or ''}")
    if not words:
        return
    named = ", ".join(repr(w) for w in words)
    if testing:
        raise RunRefused(f"{RUN_REFUSED}: the words the model would get name a child or a "
                         f"minor ({named}) — {RULE}")
    raise RunRefused(f"Refused before anything was sent: these words name a child or a minor "
                     f"({named}), and okuro does not make that from a prompt a local model "
                     f"wrote. Write about adults, or turn off \"Write prompts locally\".")


def module_knobs(module_row: Optional[dict]) -> list[str]:
    """The Module's own choice / range knobs (its row's ``user_params``),
    quality aside — the user's values a run carries to the Recipe."""
    return [k for k, spec in ((module_row or {}).get("user_params") or {}).items()
            if k != "quality" and isinstance(spec, dict)
            and spec.get("kind") in ("choice", "range")]


def fill_graph(rec: dict, *, quality: str, words: str, seed: int, user: dict,
               port_values: dict, engine: str, positive: Optional[str] = None,
               override: Optional[dict] = None, off: Optional[set] = None) -> dict:
    """The graph one run submits: the Recipe's settings for ``quality`` + the
    user's Module params (``values_for``) + the port placeholders, filled
    into the Recipe graph's input map. ``positive`` = the words the model
    gets, made by :func:`prompt_of` (None: the Recipe's deterministic rewrite
    of ``words``). Negative words come from the Recipe's prompt policy only.
    ``override`` = slot values the Recipe's driver set (P2), filled last.
    ``off`` = the slots of the optional ports the request left empty
    (:func:`empty_slots`) — a slot the driver filled is not off."""
    from okuro.inference.comfy_registry import apply_plan
    from okuro.inference.recipe_graph import values_for

    values = values_for(rec, quality, user=user, words=words if positive is None else None)
    values.update(port_values)
    negative = (((rec.get("prompt") or {}).get("negative") or {}).get("text")) or ""
    rewritten = values.pop("positive", words)
    values.update(override or {})
    plan = {"prompt": rewritten if positive is None else positive, "negative": negative,
            "params": {}}
    w, h = values.get("width"), values.get("height")
    off = {s for s in (off or ()) if values.get(s) is None}
    return apply_plan(rec.get("graph") or {}, rec.get("input_map") or {}, plan=plan,
                      ckpt_name=engine, seed=seed, width=w, height=h,
                      batch_size=int(values.get("batch_size") or 1), extra=values,
                      off=off or None)


#: Most pictures one engine run makes (the batch the GPU has carried since
#: Draw counts began); a larger count runs as further batches, new seed each.
BATCH_MAX = 4


def results_of_kind(files: list[dict], kind: str) -> list[dict]:
    exts = OUTPUT_EXTS.get(kind, ())
    return [f for f in files if str(f.get("filename") or "").lower().endswith(exts)]


def picture_role(filename: str) -> Optional[str]:
    """The derived-picture kind a saved file's name declares (the first word
    of it that is one: ``moge_normal_00001_.png`` -> ``normal``), else None."""
    stem = Path(str(filename or "")).stem.lower()
    for word in re.split(r"[^a-z]+", stem):
        if word in PICTURE_OUTPUTS:
            return word
    return None


def split_results(files: list[dict], kind: str) -> tuple[list[dict], list[tuple[str, dict]]]:
    """``(results, extras)`` of one run. For a picture output (``image`` or a
    derived picture) a file named for ANOTHER derived kind is an extra
    ``(kind, file)``; everything else of the output kind is a result. Other
    outputs have no extras."""
    keep = results_of_kind(files, kind)
    if kind != "image" and kind not in PICTURE_OUTPUTS:
        return keep, []
    results: list[dict] = []
    extras: list[tuple[str, dict]] = []
    for f in keep:
        role = picture_role(f.get("filename") or "")
        if role is None or role == kind:
            results.append(f)
        else:
            extras.append((role, f))
    return results, extras


def _adapter():
    from okuro.inference.broker import Broker
    from okuro.inference.comfy import ComfyAdapter

    return ComfyAdapter(Broker())


#: Test seam: () -> an object with ComfyAdapter.run_graph's signature.
ADAPTER: Callable[[], Any] = _adapter
#: Test seam: the endpoint run_graph uses (None = resolve one under a lease).
ENDPOINT: Any = None


def made_by_request(recipe_id: str, version: int, graph_sha: str, *, db=None) -> list[str]:
    """The Made items an IDENTICAL request already made (owner decision
    2026-10-18: an identical repeat is never stored twice): same Recipe id +
    version and the same final graph — words sent, every setting, seed,
    inputs — read from the stored request record (``meta.run``), never from
    a runner's cache. The earliest run's results (not its derived extras);
    [] when none. Never a result okuro made for its OWN use (assets/store
    DERIVED_TAG — a reading's step): served to a person it would be their
    result, and Made never shows it."""
    import json

    from okuro.assets.store import DERIVED_TAG, get_db   # an isolation's own store in its scope

    db = db or get_db()
    rows = db.fetchall(
        "SELECT id, meta FROM assets WHERE json_extract(meta, '$.run.graph_sha256') = ? "
        "AND json_extract(meta, '$.run.recipe_id') = ? "
        "AND json_extract(meta, '$.run.recipe_version') = ? "
        "AND json_extract(meta, '$.extra_of') IS NULL "
        "AND id NOT IN (SELECT asset_id FROM asset_tags WHERE tag = ?) ORDER BY created_at, id",
        (graph_sha, recipe_id, int(version), DERIVED_TAG))
    first, out = None, []
    for r in rows:
        try:
            made_at = (json.loads(r["meta"]).get("recipe") or {}).get("made_at")
        except (TypeError, ValueError):
            made_at = None
        first = made_at if first is None else first
        if made_at == first:
            out.append(r["id"])
    return out


def _driver_session(rec: dict):
    """The run's driver session (okuro-produce P2), or None — a Recipe
    without a driver runs exactly as before. The interpreter is the
    runtime's own (``recipe_driver.PYTHON_FOR``)."""
    from okuro.inference import recipe_driver as RD

    if not RD.has_driver(rec):
        return None
    return RD.Session(rec["driver"], python=RD.PYTHON_FOR(rec))


def _drive_pre(drv, job, rec: dict, mod: dict, step: dict, *, settings: dict,
               uploads: dict, port_values: dict, user: dict) -> tuple[dict, dict, dict, dict]:
    """The driver's ``pre`` — after the levers overlay, before the graph is
    filled. Returns ``(rec, step, values, record)``: the view with the
    driver's graph (its input map bound to it again: markers re-resolved,
    node ids checked — loud), the prompt step with the driver's words, the
    slot values it set (filled last) and ``meta.run.driver``. A driver that
    handles the prompt and returns no words fails the run: the person's
    words never go to the model as written."""
    from okuro.ai_models import recipes as R
    from okuro.inference.recipe_driver import DriverFailed, handles_prompt
    from okuro.inference.recipe_graph import values_for

    q = "best" if job.quality == "best" else "quick"
    inputs: dict = {}
    for port, spec in R.file_ports(mod).items():
        ph = port_values.get(port_slots(port, spec)[1][0])
        if isinstance(ph, str) and ph.startswith("@input:") and ph[7:] in uploads:
            name = ph[7:]
            inputs[port] = {"name": name, "media": spec["media"],
                            "path": str(drv.write_input(name, uploads[name]))}
    request = {
        "mode": rec.get("served_mode"), "quality": q, "seed": int(job.seed),
        "words": step.get("words") or "", "sent_words": step.get("sent") or "",
        **{k: step[k] for k in ("changes", "base") if k in step},
        "settings": settings, "inputs": inputs,
        "graph": rec.get("graph") or {}, "input_map": rec.get("input_map") or {},
        "values": {**values_for(rec, q, user=user), **port_values},
        "recipe_settings": dict(((rec.get("settings") or {}).get(q)) or {}),
        "recipe": {k: rec.get(k) for k in ("id", "version", "module", "model_ref")}}
    out = drv.pre(request)
    changed: list[str] = []
    if "graph" in out:
        declared = rec.get("input_bindings", rec.get("input_map")) or {}
        # lever entries (graph:<node>.<input>) ride along; everything binds again
        extra = {k: v for k, v in (rec.get("input_map") or {}).items() if k not in declared}
        try:
            imap = R.bound_input_map(out["graph"], {**declared, **extra}, check_nodes=True)
        except R.RecipeError as exc:
            raise DriverFailed(f"the Recipe's driver returned a graph its input map does not "
                               f"fit: {exc}") from exc
        rec = {**rec, "graph": out["graph"], "input_map": imap}
        changed.append("graph")
    if "values" in out:
        changed.append("values")
    if "words" in out:
        own = handles_prompt(rec)
        step = {**step, "sent": out["words"], "by": "driver",
                **({"before_driver": step["sent"]}
                   if not own and step.get("sent") != out["words"] else {})}
        changed.append("words")
    elif handles_prompt(rec):
        raise DriverFailed("the Recipe's driver handles the prompt (driver.handles_prompt) but "
                           "its pre returned no words — the person's words never go to the "
                           "model as written")
    record = {"sha256": rec["driver"]["sha256"],
              "handles_prompt": bool(rec["driver"].get("handles_prompt")),
              "python": str(drv.python),
              "pre": {"duration_s": drv.durations.get("pre"), "changed": changed,
                      "notes": out["notes"]}}
    return rec, step, out.get("values") or {}, record


def _drive_post(drv, job, rec: dict, files: list, kind: str) -> tuple[list, dict]:
    """The driver's ``post`` over the run's saved files: the files to keep
    and ``meta.run.driver.post``."""
    kept, meta = drv.post(files, {"kind": kind, "mode": rec.get("served_mode"),
                                  "quality": "best" if job.quality == "best" else "quick"})
    return kept, {"duration_s": drv.durations.get("post"), "kept": len(kept),
                  "of": len(files), "meta": meta}


def _prepared(job, *, module_row: Optional[dict] = None, db=None) -> tuple[dict, dict, dict]:
    """``(Module row, Recipe view, levers)`` of a run — before its prompt step."""
    from okuro.ai_models import recipes as R

    mod = module_row or R.get_module(job.ability, db=db)
    if mod is None:
        raise RunRefused(f"{job.ability} is not a Module here")
    rec = recipe_of_job(job.ability, job.engine, job.recipe_pin, db=db,
                        settings=dict(job.settings or {}), module_row=mod)
    # review B1: a given file the run's artefact does not read is refused here,
    # before the runner branch — the same rule for a graph and a runtime request
    refuse_unread_ports(mod, rec, dict(job.settings or {}))
    # levers W1-runs: the job's lever values laid over the pinned version
    # (graph / settings) before the graph is filled; the stored row is untouched
    from okuro.inference import lever_values as LV

    rec, levers = LV.overlay(rec, getattr(job, "lever_values", None) or None, job.quality)
    return mod, rec, levers


def write_prompt(job, *, module_row: Optional[dict] = None, db=None) -> dict:
    """Write this job's prompt AHEAD of its run ("More of this" with a count,
    the way list runs write every prompt first): the same step its run takes
    (:func:`written_prompt` keeps it, so the run sends exactly these words),
    checked like the run checks it (an isolation's word check, a test's
    minors rule) — a refused one raises here and again in its run."""
    step = draft_prompt(job, module_row=module_row, db=db)
    check_prompt(job, step)
    return step


def draft_prompt(job, *, module_row: Optional[dict] = None, db=None) -> dict:
    """The first half of :func:`write_prompt`: this job's prompt written (kept
    by :func:`written_prompt`), NOT yet checked — :func:`check_prompt` is the
    other half (media/prompts_ahead runs them as two steps)."""
    _mod, rec, _levers = _prepared(job, module_row=module_row, db=db)
    return written_prompt(rec, job)


def check_prompt(job, step: dict) -> None:
    """The second half of :func:`write_prompt`: the check its run makes on
    the words its model would get (raises to refuse)."""
    _refuse_minor_subject(job, step)


def _http_counted(job, progress, *, rec: dict, mod: dict, levers, db, words: str) -> list[str]:
    """A runtime-http Recipe's make, honouring its COUNT (measured live 2026-11-17:
    Draw ×8 on Ldm3D made ONE picture — one request, whatever came back). The same
    rules as the comfy-graph path: requests until the count is kept, a new seed
    each; a template with ``setting.count`` asks the rest in one request, any
    other one result per request; each request's results are kept the moment it
    returns them (MakeJob._on_kept); a request that brings nothing ends the run;
    Pause holds the rest (``_left`` / ``_next_seed``); a job run again makes only
    what it has not kept."""
    from okuro.inference import runtime_http

    asked = max(1, int((job.settings or {}).get("count") or 1))
    before = list(getattr(job, "asset_ids", None) or [])
    if len(before) >= asked:
        return before
    if job.seed is None:
        import os

        job.seed = int.from_bytes(os.urandom(4), "big")
    seed0 = int(job.seed) + len(before)
    batches = "setting.count" in runtime_http.placeholders_of(rec.get("request"))
    ids: list[str] = list(before)
    runs = 0
    while len(ids) < asked and not job._cancel.is_set():
        if runs and getattr(job, "paused", False):
            job._left, job._next_seed = asked - len(ids), seed0 + runs
            break
        n = asked - len(ids) if batches else 1
        job.making, job.pct = n, 0
        if runs:
            have = len(ids)
            progress(f"Making result {have + 1} of {asked}" if n == 1 else
                     f"Making results {have + 1}–{have + n} of {asked}", None)
        try:
            got = runtime_http.run(job, progress, rec=rec, module_row=mod, levers=levers, db=db,
                                   words=words, seed=seed0 + runs,
                                   count=n if (batches or asked > 1) else None)
        finally:
            job.making = None
        runs += 1
        if not got:
            break
        ids += got
        on_kept = getattr(job, "_on_kept", None)
        if callable(on_kept):
            on_kept(list(ids))
        if runs >= asked - len(before):
            break               # never more requests than results still asked
    if len(ids) == len(before):
        raise RuntimeError("the result did not come back")
    if runs > 1:
        job._run_meta = {**(job._run_meta or {}), "pictures_asked": asked, "engine_runs": runs}
    return ids


def run_module(job, progress, *, module_row: Optional[dict] = None, db=None) -> list[str]:
    """The generic runner (a :data:`okuro.media.make.Runner`)."""
    from okuro.ai_models import recipes as R
    from okuro.assets import store
    from okuro.inference import lever_values as LV

    mod, rec, levers = _prepared(job, module_row=module_row, db=db)
    kind = (mod.get("output") or {}).get("type")
    # okuro-produce P2: the user's words never reach a translating Recipe's
    # model as written — one prompt step for both runners, recorded next to
    # the words (meta.run.prompt); a failed translator fails the run here.
    # Written once per job: a run asked again keeps its words (written_prompt)
    step = written_prompt(rec, job)
    job._run_meta = {**(job._run_meta or {}), "prompt": step}
    _refuse_minor_subject(job, step)
    if rec.get("runner") == "runtime-http":
        # Onboarding v2 P2: one HTTP request through the runtime's door
        from okuro.inference import runtime_http
        from okuro.inference.recipe_driver import has_driver

        if has_driver(rec):
            raise RunRefused(f"{rec['id']} carries a driver, which runs only on a comfy-graph "
                             f"Recipe — it is never skipped silently")
        return _http_counted(job, progress, rec=rec, mod=mod, levers=levers, db=db,
                             words=step["sent"])
    if kind not in OUTPUT_EXTS:
        raise RunRefused(f"{mod['label']} makes {kind!r}, which no generic runner makes")
    if job.seed is None:
        import os

        job.seed = int.from_bytes(os.urandom(4), "big")
    settings = dict(job.settings or {})
    uploads, port_values, facts = port_inputs(mod, settings, rec.get("input_map") or {})
    off = empty_slots(mod, settings)
    user = {k: settings[k] for k in ("seconds", "shape", "count", "width", "height")
            if settings.get(k) is not None}
    # every other choice / range knob of the Module's row (Draw's strength of
    # its start picture …) — values_for fills the Recipe slot of its name
    user.update({k: settings[k] for k in module_knobs(mod)
                 if k not in user and settings.get(k) is not None})
    user.update(facts)
    # okuro-produce P2: the Recipe's driver (agent code, a subprocess in the
    # runtime's Python) — pre before the graph is filled, post over the saved
    # files; its scratch dir lives until post (a run that fails between the
    # two drops it with the session — recipe_driver.Session's finalizer)
    drv = _driver_session(rec)
    driven = override = None
    if drv is not None:
        try:
            rec, step, override, driven = _drive_pre(
                drv, job, rec, mod, step, settings=settings, uploads=uploads,
                port_values=port_values, user=user)
            job._run_meta = {**(job._run_meta or {}), "prompt": step}
            _refuse_minor_subject(job, step)
            if "words" in driven["pre"]["changed"]:
                from okuro.inference.recipe_driver import verify_prompt
                from okuro.inference.prompt_assistant import for_make
                from okuro.bridge.local import asking_for
                from okuro.media.make import TEST_MODE

                writer = nullcontext() if getattr(job, "mode", None) == TEST_MODE else for_make()
                with writer, asking_for("checking Recipe driver prompt fidelity"):
                    driven["pre"]["fidelity"] = verify_prompt(step)
        except BaseException:
            drv.close()                 # a failed or refused pre: nothing more runs
            raise
    if settings.get("image"):
        job.from_asset = job.from_asset or settings["image"]
    from okuro.inference.recipe_components import plan_components

    from okuro.media.make import ENGINE_HANDOFF, TEST_MODE, finish_of, measured_run_s

    # a test batch's runs are found by THEIR batch (settings.compare): an
    # identical test run is run and filed, never handed another item
    reuse = None if getattr(job, "mode", None) == TEST_MODE else (
        lambda sha: made_by_request(rec["id"], rec["version"], sha, db=db))
    progress(ENGINE_HANDOFF, None)
    adapter = ADAPTER()
    # b5: the components are planned in the home the run links them into —
    # the pinned revision's (inference/comfy.run_home), never the default one
    from okuro.inference.comfy import run_home

    home_of = getattr(adapter, "run_home", None)
    pin = rec.get("runtime_pin") or None
    home = home_of(pin) if callable(home_of) else run_home(pin)

    # the decode + save share past runs of this shape measured: the bar keeps
    # moving while the result is written (owner 2026-11-17: "measured share")
    finish = finish_of(job)

    def run_once(seed: int, wanted: dict, reuse_by=None):
        graph = fill_graph(rec, quality=job.quality, words=job.words, seed=int(seed),
                           user=wanted, port_values=port_values, engine=str(job.engine or ""),
                           positive=step["sent"], override=override, off=off)
        res = adapter.run_graph(
            graph, caller=f"comfy:{job.engine}", endpoint=ENDPOINT, inputs=uploads or None,
            components_plan=plan_components(rec, home=home), expected_s=measured_run_s(job),
            input_map=rec.get("input_map") or {}, license=engine_licence(job.engine),
            on_progress=lambda ev: progress(ev.get("message") or "Working", ev.get("pct")),
            # a cancel made in another process too (MakeJob.cancelled, step 2b)
            should_cancel=getattr(job, "cancelled", job._cancel.is_set), reuse=reuse_by,
            runtime_pin=rec.get("runtime_pin") or None, work=job.id,
            # Pause while the shot still waits for its GPU turn gives the
            # turn back (MakeJob.withdrawn; asked only until it is on the runtime)
            **({"should_withdraw": job.withdrawn} if callable(getattr(job, "withdrawn", None))
               else {}),
            **({"finish": finish} if finish else {}))
        # this run's two parts, measured: the next run of this shape reads them
        stages = (getattr(res, "meta", None) or {}).get("stages_s") or {}
        if isinstance(stages.get("sample_s"), (int, float)) and \
                isinstance(stages.get("finish_s"), (int, float)):
            job.sample_s, job.finish_s = float(stages["sample_s"]), float(stages["finish_s"])
        return res

    asked = max(1, int(user.get("count") or 1))
    # a picture engine batches up to BATCH_MAX; every other kind (a clip, a
    # sound, a 3D object) runs one result at a time, a new seed each
    per_run = BATCH_MAX if kind == "image" else 1
    # What an earlier attempt of THIS job already kept (owner 2026-11-17: each
    # result is kept as its engine run returns it — so a restart or a GPU wait
    # that runs the job again makes only the rest, never the kept ones twice).
    # Its seeds start past every seed that attempt used (it kept >= 1 per run).
    before = list(getattr(job, "asset_ids", None) or [])
    if len(before) >= asked:
        return before
    seed0 = int(job.seed) + len(before)
    first_n = min(asked - len(before), per_run)
    job.making = first_n
    res = run_once(seed0, {**user, "count": first_n} if "count" in user else user,
                   reuse)
    meta = getattr(res, "meta", None) or {}
    # which runtime (so: which GPU) made it — the GPU page's per-card durations
    job.ran_on = meta.get("runtime") or job.ran_on
    if meta.get("reused"):
        # the identical request's existing Made item: nothing new is stored
        job.served = "made"
        return list(meta["reused"])
    # what the RUNTIME did (ComfyUI's own record) beats okuro's prediction
    if meta.get("cold") is not None:
        job.cold = bool(meta["cold"])
    if meta.get("served"):
        job.served = meta["served"]
    files = list(getattr(res, "files", None) or [])
    runs = 1
    store_kind, folder = _STORE[kind]
    source = {"from_asset": settings["image"]} if settings.get("image") else {}

    def keep_file(f: dict, picture: Optional[str], extra_of: Optional[str] = None) -> str:
        ext = Path(f["filename"]).suffix.lower()
        meta = {"module": job.ability, **source,
                **({"picture_kind": picture} if picture else {}),
                **({"extra_of": extra_of} if extra_of else {})}
        return store.register_asset(
            kind=store_kind, source="studio", folder=folder, data=f["data"],
            mime=OUTPUT_MIME.get(ext), title=(job.words or mod["label"])[:120],
            meta=meta, tags=[picture or kind, "make", job.ability])["id"]

    def run_meta() -> None:
        # the run's record so far — set before each result is kept, so a result
        # kept before the last engine run already carries it (meta.run)
        job._run_meta = {**(job._run_meta or {}),
                         **{k: meta[k] for k in ("executed", "graph_sha256") if k in meta},
                         "recipe_id": rec["id"], "recipe_version": rec["version"],
                         "runtime_pin": rec.get("runtime_pin") or {},
                         "module": job.ability, **R.proof_meta(rec),
                         "levers": levers, "unapplied": LV.unapplied(rec, job.quality),
                         **({"driver": driven} if driven else {}),
                         **({"pictures_asked": asked, "engine_runs": runs} if runs > 1 else {}),
                         **({"pinned": True} if job.recipe_pin else {})}

    derived = kind if kind in PICTURE_OUTPUTS else None
    ids: list[str] = list(before)
    new: list[str] = []         # what THIS attempt kept (its extras link to the first)

    def kept(got: list[dict]) -> None:
        # owner 2026-11-17 ("I wait for the full set to see the images"): each
        # engine run's results are stored the moment it returns them and handed
        # to the queue (MakeJob._on_kept), so the bar's squares, Recently made
        # and Made show them while the rest is still being made
        run_meta()
        for f in got:
            ids.append(keep_file(f, derived))
            new.append(ids[-1])
        on_kept = getattr(job, "_on_kept", None)
        if callable(on_kept):
            on_kept(list(ids))

    extras: list = []
    try:
        if drv is not None and drv.has("post"):
            files, driven["post"] = _drive_post(drv, job, rec, files, kind)
        keep, extras = split_results(files, kind)
        if keep:
            kept(keep)
        # More than one run's batch: the next batches, a new seed each. A
        # graph that returns fewer than its batch cannot carry one (measured
        # 2026-11-03: LUSTIFY's second pass re-encodes through a video VAE,
        # which reads a batch of 4 as 4 frames of ONE clip and keeps 1) —
        # every picture still missing is then made on its own.
        alone = len(keep) < first_n
        from okuro.media.make import _MEDIA_NOUN

        noun = _MEDIA_NOUN.get(kind, "result")
        while new and len(ids) < asked and not job._cancel.is_set():
            if getattr(job, "paused", False):
                # Pause between takes (owner 2026-11-04): the take made is kept,
                # the rest waits in line — Make queues it, paused (MakeQueue._run)
                job._left, job._next_seed = asked - len(ids), seed0 + runs
                break
            n = 1 if alone else min(per_run, asked - len(ids))
            have = len(ids)
            job.making = n
            # the next engine run starts at 0: the last one's 99 % is not its
            # (measured live 2026-11-17: the job bar went 99.5 % -> 56 %)
            job.pct = 0
            progress(f"Making {noun} {have + 1} of {asked}" if n == 1 else
                     f"Making {noun}s {have + 1}–{have + n} of {asked}", None)
            more = list(getattr(run_once(seed0 + runs, {**user, "count": n}),
                                "files", None) or [])
            runs += 1
            if drv is not None and drv.has("post"):
                more, _post = _drive_post(drv, job, rec, more, kind)
            got, more_extras = split_results(more, kind)
            if not got:
                break
            alone = alone or len(got) < n
            kept(got)
            extras += more_extras
    finally:
        job.making = None
        if drv is not None:
            drv.close()
    if not new:
        raise RuntimeError(f"the {kind} did not come back")
    run_meta()
    if extras:
        linked = [{"id": keep_file(f, role, extra_of=new[0]), "kind": role}
                  for role, f in extras]
        store.update_meta(new[0], {"extras": linked})
    return ids


__all__ = ["OUTPUT_EXTS", "OUTPUT_MIME", "PORT_SLOTS", "ADAPTER", "ENDPOINT", "RunRefused",
           "written_prompt", "write_prompt", "research_notes",
           "refuse_unread_ports",
           "recipe_of_job", "engine_licence", "port_inputs", "fill_graph", "results_of_kind",
           "picture_role", "split_results", "made_by_request", "run_module"]
