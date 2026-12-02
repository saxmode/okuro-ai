# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The Module contract as data + the versioned Recipe store
#          (okuro-produce R1; design c6fada24 §2b/§3). ONE writer for the
#          `modules`, `recipes`, `recipe_test_runs` and `recipe_events`
#          tables (migrations 180/181) and of `feedback_log` (228). A
#          Recipe says how ONE model is used inside a Module: runner, graph +
#          input map, settings per quality, prompt policy, sources, weaknesses. Versions are immutable once
#          tested; exactly one version per (module, model_ref) is live, and
#          the live pointer moves ONLY on a decision: a resolved orchestrator
#          gate, or the owner's own click on the UI/API.
# index:
#   constants (RUNNERS / STATUSES / QUALITIES) · RecipeError / DecisionRefused
#   modules:  list_modules / get_module
#   lever vocabulary (levers W1): lever_vocab / write_lever_vocab /
#             confirm_lever_vocab (gate | owner, once per Module)
#             W2: draft_lever_vocab (new Module -> draft from the same-output seed)
#   levers W2: write (auto-harvest of a draft) / write_levers (research, draft) /
#             curate_levers (owner curation into the kept version)
#   new Modules (R7): SEED_MODULES / module_contract (mode -> draft row) /
#             create_module (gate | owner) / set_module_live (also via set_live)
#   recipes:  write (recipes_write; + harvest/levers validator) / get / versions / list_recipes / recipe_for
#             setup_records (measured.setup: the runtime changes an onboarding made)
#             resolve_pin (a pinned version for a test run, R5)
#             add_test_run (+ batch link) / test_runs / passing / set_live / events
#   golden sets + feedback (P3a, migration 228): check_golden / set_golden
#             (never moves silently: a replace needs its reason; one event per
#             write, carrying the set's sha256) / golden_sha256 /
#             golden_written_sha256 (tamper evidence) / add_feedback /
#             feedback (append-only feedback_log)
#   modes (class fix 2026-10-12): graph_sha256 / declared_modes / mode_graph /
#             mode_problems (declared modes a graph cannot run) /
#             for_mode (the view a run of ONE mode uses) / proof_meta (what a
#             run records) / coverage + coverage_refusal (every declared mode
#             proven on its own registered graph — promotion needs it)
#   P2 (okuro-produce): bound_input_map (a slot bound by MARKER in a node's
#             title -> its node, at write and in for_mode; 0 or several a loud
#             refusal naming the slot) / _check_driver (the version's driver:
#             compiles, size cap, defines pre; its sha256 is part of
#             artefact_sha256, so a changed driver is proven again)
#   verdicts (R5): verdicts (a QUERY over assets whose meta.run names the
#             Recipe/version: rating + comment + executed settings per clip)
#             export_recipe / import_recipe
#   decisions: check_decision_ref (gate:<task>/<gate> | owner:<surface>:<when>)
#   delete a draft (owner only, never a task process / MCP): draft_references /
#             delete_draft (+ one recipe_events row, kind draft_deleted)
#   run_settings (a Recipe's settings for Quick/Best). No code writes a
#             Recipe (Onboarding v2 P5: the v0 legacy seed and its family
#             builders are gone; REMOVED_RUNNERS are refused at write)
#   the run's mode (v2 P1): request_media / mode_for (the request's ports x the
#             declared modes) / takes_picture (a Recipe declares a mode that
#             starts from a picture) / unread_ports (THE rule of a file a run
#             would drop) / version_fit (mode + dropped ports of one version) /
#             version_takes (the file ports a version reads, per mode)
# AGENT_HEADER_END -->
"""Modules and Recipes.

Rules the store enforces (not the callers):

* ``modules`` is authoritative for the Module list. ``abilities.ABILITIES``
  and ``installed_modes.ABILITY_SEED`` are seed-only; a test pins that the
  seed rows of migration 180 agree with them.
* A Recipe version is **immutable once tested** — a draft may be rewritten
  in place, anything else gets a new version.
* **One live version per (module, model_ref)** — set_live retires the old
  one in the same transaction (and a partial unique index backs it).
* **A declared mode is a proven mode.** A comfy-graph Recipe runs each mode
  on that mode's graph (``graphs[mode]``, else the single ``graph``), and a
  graph that loads a start picture never serves a mode that takes none.
  Promotion (draft -> tested, and set_live) needs a passing test run for
  EVERY declared mode, read from the run's own record (the Made item's
  ``meta.run``: mode + the registered graph's sha256) — :func:`coverage`.
* set_live needs a ``decision_ref``: ``gate:<task_id>/<gate_id>`` naming the
  OWNER's own make-live answer for exactly that Recipe version, at the
  task's current plan revision (B1, ``orchestrator.authority``), or
  ``owner:<surface>:<when>`` — the
  owner's own action, accepted only from the owner surfaces (UI / HTTP API /
  CLI), never from an MCP caller. Every move is a ``recipe_events`` row.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from okuro.ai_models.modes import INPUT_TYPES, PICTURE_OUTPUTS

log = logging.getLogger("okuro.ai_models.recipes")

#: How a Recipe runs. ``comfy-graph`` = a stored graph + input map;
#: ``runtime-http`` = a request template + response map per mode, sent to a
#: runtime through its door (Onboarding v2 P2, inference/runtime_http.py);
#: ``python`` / ``llama`` = okuro's own code runners (Speak, Listen, Write,
#: See — infrastructure, D9).
RUNNERS = ("comfy-graph", "python", "llama", "runtime-http")
#: Runners okuro no longer has. ``comfy-builder:<family>`` was the v0 legacy
#: family builder (removed with the builders, Onboarding v2 P5): a stored row
#: keeps it — user data — but no new version may name it, and a run of one is
#: refused with :data:`REMOVED_BUILDER` (never a silent fallback).
REMOVED_RUNNERS = ("comfy-builder",)
#: What a run of a Recipe on a removed runner is refused with.
REMOVED_BUILDER = "this Recipe used a removed builder — re-onboard the model"
#: Runners that run a stored ARTEFACT per mode, no code: okuro's generic
#: runner runs them (media/module_runner) and a test run proves each mode by
#: its artefact's sha256 (a graph, or a request + response + runtime digest).
DATA_RUNNERS = ("comfy-graph", "runtime-http")
DRAFT, TESTED, LIVE, RETIRED = "draft", "tested", "live", "retired"
STATUSES = (DRAFT, TESTED, LIVE, RETIRED)
QUALITIES = ("quick", "best")
#: The ONE key of a Recipe's ``settings`` that is not a quality's model
#: settings: the length limits THIS model makes, as data —
#: ``{<Module range knob that changes the format>: [lo, hi]}``, e.g.
#: ``{"seconds": [3, 18]}`` (:func:`format_bounds_of`). Absent = the model makes
#: the Module's own range (its row's ``user_params``). A reader of a Recipe's
#: settings goes through :data:`QUALITIES`, never over the keys of ``settings``.
FORMAT_BOUNDS = "format_bounds"
#: Surfaces whose decision_ref may be an owner action token. ``api`` = the
#: orchestrator HTTP API AFTER it proved the caller holds the master API token
#: (the okuro web UI holds that same token — the two cannot be told apart, and
#: need not be); ``cli`` = the owner's own shell. MCP is never one.
OWNER_SURFACES = ("api", "cli")

_MODULE_JSON = ("output", "modes", "when_modes", "chains", "ports", "user_params",
                "quality_checks", "capabilities", "lineage", "lever_vocab")
_MODULE_LISTS = ("modes", "quality_checks", "capabilities", "lever_vocab")
#: Recipe levers W1 (migration 192, plan 74c10a6a §2c): ``harvest`` = the
#: ParamSpec rows of the version's runner (frozen with the version),
#: ``levers`` = the curated 4-7 levers (validated in :func:`write`).
#: ``graphs`` (migration 196) = one graph + input map PER MODE,
#: ``{mode: {graph, input_map}}``; empty = ``graph`` serves every declared mode.
#: ``runtime`` + ``requests`` (migration 208, runner runtime-http) = the
#: runtime it runs on and ``{mode: {request, response}}``.
#: ``driver`` (migration 226, okuro-produce P2) = the agent-written code a
#: version runs around its graph: ``{source, sha256, hooks, handles_prompt,
#: timeout_s?}`` (inference/recipe_driver), immutable with the version; ``{}``
#: = none.
#: ``camera`` (migration 260, okuro-produce camera slice) = how this model is
#: told a camera the person set: ``{v, attributes: {attr: {mode: words | none,
#: steps, phrases, collapse}}, place}`` (inference/camera.check_block); ``{}`` =
#: none, and the shared generic English is used. It is a group of its own and
#: NEVER part of ``prompt``: the translator is sent the prompt block whole, so a
#: camera block stored there would reach it as rules (measured 2026-11-02).
_RECIPE_JSON = ("modes", "runtime_pin", "graph", "input_map", "components", "settings",
                "size_rule", "prompt", "weaknesses", "sources", "measured", "lineage",
                "harvest", "levers", "graphs", "runtime", "requests", "driver", "camera")
RECIPE_GROUPS = _RECIPE_JSON
#: The top-level keys a draft may carry besides its groups (:func:`write`
#: refuses any other by name — none is dropped silently).
_DRAFT_KEYS = ("recipe_id", "id", "module", "model_ref", "runner", "version", "supersedes",
               "created_by")
_RECIPE_DEFAULTS = {"modes": [], "runtime_pin": {}, "graph": None, "input_map": {},
                    "components": {}, "settings": {}, "size_rule": {}, "prompt": {},
                    "weaknesses": [], "sources": [], "measured": {}, "lineage": {},
                    "harvest": [], "levers": [], "graphs": {}, "runtime": "", "requests": {},
                    "driver": {}, "camera": {}}
#: The input-map slot a graph's start picture fills (the ``image`` port also
#: fills it, :func:`port_slots`). A graph's ``image`` port slot is not judged
#: at write — the proof at promotion (:func:`coverage`) still is.
PICTURE_SLOTS = ("start_image",)

# --- Module ports are DATA (class I11) ---------------------------------------
#
# A Module row declares its ports: ``{port: {media, required?, role?, roles?,
# slots?}}``. ``role`` = the ONE "use as" role the port's file plays (an end
# frame); ``roles`` = the roles ONE picture of a REFERENCE port may play (a
# person, an outfit, a place — CHAR-R): the run decides per request which
# kept thing goes there; a port that carries several reference pictures of
# the same roles is several such ports, filled in port order.
# Nothing here lists which ports exist. A port's file comes in the request
# setting named after the port and fills the Recipe slot of the same name (the
# start picture, port ``image``, also fills PICTURE_SLOTS — the slot name the
# templates use); a port may name its own ``slots``. Every port of a FILE
# medium is passed to the run; ``text`` is the words. A port of a medium okuro
# has no word for is refused where it is written — never skipped at a run.

#: Media a port's FILE may carry (the mode registry's inputs, words aside).
FILE_MEDIA = tuple(m for m in INPUT_TYPES if m != "text")
_PORT_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_PORT_KEYS = ("media", "required", "role", "roles", "slots")


def port_media(port: str, spec: Optional[dict] = None) -> str:
    """The medium a port carries: its spec's ``media``, else its own name."""
    return str((spec or {}).get("media") or port)


def port_roles(spec: Optional[dict]) -> tuple[str, ...]:
    """Every "use as" role a (checked) port's file may play: its ``role``,
    then its ``roles`` — in that order, once each."""
    spec = spec or {}
    own = [spec["role"]] if spec.get("role") else []
    more = spec.get("roles") if isinstance(spec.get("roles"), (list, tuple)) else []
    return tuple(dict.fromkeys(str(r) for r in [*own, *more] if r))


def port_slots(port: str, spec: Optional[dict] = None) -> tuple[str, tuple[str, ...]]:
    """``(request setting, Recipe slots)`` of one Module port, read from the
    port itself: the setting is the port's own name and so is the first slot
    it fills; the start picture (port ``image``) also fills
    :data:`PICTURE_SLOTS`; a spec's ``slots`` replace them."""
    own = (spec or {}).get("slots")
    if isinstance(own, (list, tuple)) and own:
        return port, tuple(dict.fromkeys(str(x) for x in own))
    return port, (port, *(PICTURE_SLOTS if port == "image" else ()))


def check_ports(ports, *, where: str = "ports", stored: bool = False) -> dict:
    """A Module's ``ports`` checked as data: ``{port: {media, required?,
    role?, roles?, slots?}}``, every port name a setting name, every medium
    one the mode registry knows (:data:`INPUT_TYPES`), every ``role`` (and
    each of ``roles``, a non-empty list) an id of the "use as" catalogue
    (okuro.media.use_as — an old role word such as ``last`` is read, and
    returned, as the id it means). RecipeError naming the port otherwise — a
    port that could not be passed to a run is never stored.

    ``stored=True`` reads a row already stored (strict on write, lenient on
    read): a role the catalogue does not know — legal before it existed — is
    logged and the port is read WITHOUT it (a role is a label; the file
    still passes). Everything else is refused as on write."""
    from okuro.media.use_as import canonical, ids
    shape = "{media, required?, role?, roles?, slots?}"
    if not isinstance(ports, dict):
        raise RecipeError(f"{where} is {{port: {shape}}}")
    out: dict = {}
    for port, spec in ports.items():
        spec = {} if spec is None else spec
        if not isinstance(port, str) or not _PORT_NAME.match(port):
            raise RecipeError(f"{where}: port {port!r} is not a name (letters, digits, _)")
        if not isinstance(spec, dict) or set(spec) - set(_PORT_KEYS):
            raise RecipeError(f"{where}.{port} is {shape}, not "
                              f"{json.dumps(spec, default=str)}")
        media = port_media(port, spec)
        if media not in INPUT_TYPES:
            raise RecipeError(f"{where}.{port}: medium {media!r} is none the mode registry "
                              f"takes ({', '.join(INPUT_TYPES)}) — a run could not pass it")
        slots = spec.get("slots")
        if slots is not None and (not isinstance(slots, list) or not slots or not all(
                isinstance(x, str) and _PORT_NAME.match(x) for x in slots)):
            raise RecipeError(f"{where}.{port}.slots is a list of slot names")
        out[port] = {**spec, "media": media}
        if "role" in spec:
            role = canonical(spec["role"])
            if role is None and stored:
                log.warning("%s.%s: role %r is no \"use as\" role okuro knows — read without "
                            "a role", where, port, spec["role"])
                out[port].pop("role")
            elif role is None:
                raise RecipeError(f"{where}.{port}.role {spec['role']!r} is no \"use as\" role "
                                  f"okuro knows ({', '.join(ids())})")
            else:
                out[port]["role"] = role
        if "roles" in spec:
            raw = spec["roles"]
            if not isinstance(raw, list) or not raw or not all(isinstance(r, str) for r in raw):
                raise RecipeError(f"{where}.{port}.roles is a non-empty list of \"use as\" roles")
            kept = []
            for r in raw:
                role = canonical(r)
                if role is None and stored:
                    log.warning("%s.%s: role %r is no \"use as\" role okuro knows — read "
                                "without it", where, port, r)
                elif role is None:
                    raise RecipeError(f"{where}.{port}.roles: {r!r} is no \"use as\" role okuro "
                                      f"knows ({', '.join(ids())})")
                elif role not in kept:
                    kept.append(role)
            if kept:
                out[port]["roles"] = kept
            else:
                out[port].pop("roles")
    return out


def file_ports(module_row: Optional[dict]) -> dict[str, dict]:
    """Every declared port of a Module that carries a FILE (all but the
    words), checked (:func:`check_ports`, as a stored row: an unknown role is
    logged and dropped) — a stored row okuro cannot pass is refused loudly
    here, never skipped."""
    ports = check_ports((module_row or {}).get("ports") or {},
                        where=f"Module {(module_row or {}).get('id') or '?'} ports",
                        stored=True)
    return {p: spec for p, spec in ports.items() if spec["media"] != "text"}
#: Where a test run's mode + graph came from: the Made item it names, the
#: compare batch it links, or nothing (a claim — recorded, never proof).
PROOF_ASSET, PROOF_BATCH, PROOF_NONE = "asset", "batch", "none"
#: Onboarding v2 P4 (todo 35279b70) — the DRY VALIDATION an author records
#: per mode on a draft: ``measured.dry_validation = {mode: {ok, schema, at,
#: problems?}}`` (the graph checked against the live runtime schema, before
#: any run). :func:`write` checks its shape and stamps each entry with the
#: mode's ``artefact_sha256``, so a validation of an older graph never reads
#: as one of this graph; :func:`dry_validation` reads it. EVIDENCE, never
#: proof: :func:`coverage` shows it beside the proof and never counts it — a
#: mode without a test run stays MODE NOT PROVEN.
DRY_VALIDATION = "dry_validation"
#: :func:`dry_validation` states per declared mode.
DRY_OK, DRY_FAILED, DRY_STALE, DRY_MISSING = "ok", "failed", "stale", "missing"
#: Onboarding v2 (todo a3ad1437, critic c3bd1b84 "i setup") — every RUNTIME
#: CHANGE an onboarding made, recorded on its draft: ``measured.setup = [
#: {kind, <fields of that kind>}]``, one item per change (``[]`` = none).
#: :func:`write` checks the shape; :func:`setup_records` reads it; the
#: onboarding audit's check i checks each item ON DISK. The store never
#: reads the disk.
SETUP = "setup"
SETUP_KINDS: dict[str, tuple[str, ...]] = {
    "node_pack": ("repo", "commit", "path"),   # a custom-node pack, at the commit it is at
    "file": ("path", "search_dir"),            # a file at or under a dir the runtime reads
    "unit": ("path",),                         # a unit file
}
_SETUP_PATHS = ("path", "search_dir")


class RecipeError(ValueError):
    """A write the store refuses (unknown Module, immutable version, …)."""


class DecisionRefused(PermissionError):
    """set_live without a decision the store can verify."""


def _db(db=None):
    # the catalog is okuro.db's: never an isolation's store, even when a caller
    # inside an isolated scope hands its scoped handle along
    from okuro.extensions.isolation import unscoped

    return unscoped(db)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _loads(v, default):
    if v is None or v == "":
        return default
    if isinstance(v, (dict, list)):
        return v
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return default


# --- modules ----------------------------------------------------------------

def _module_shape(row) -> dict:
    d = dict(row)
    for k in _MODULE_JSON:
        d[k] = _loads(d.get(k), [] if k in _MODULE_LISTS else {})
    d["gpu"] = bool(d.get("gpu"))
    d["lever_vocab_confirmed"] = bool(d.get("lever_vocab_confirmed_at"))
    return d


def list_modules(*, db=None, status: Optional[str] = None) -> list[dict]:
    """Every Module row, in Make's order (placement main first, then position)."""
    sql = "SELECT * FROM modules"
    args: tuple = ()
    if status:
        sql += " WHERE status = ?"
        args = (status,)
    sql += " ORDER BY placement = 'more', position, id"
    return [_module_shape(r) for r in _db(db).fetchall(sql, args)]


def get_module(module_id: str, *, db=None) -> Optional[dict]:
    r = _db(db).fetchone("SELECT * FROM modules WHERE id = ?", (module_id,))
    return _module_shape(r) if r else None


def module_for_capability(capability: str, *, db=None) -> Optional[str]:
    """The Module an engine of this bundle capability belongs to."""
    for m in list_modules(db=db):
        if capability in (m.get("capabilities") or []):
            return m["id"]
    return None


# --- new Modules (R7): a mode no live Module covers becomes a DRAFT row ----------

#: The eight Modules that have their own code (per-ability runners in
#: media/make.py). Every other Module is DATA ONLY: it runs through the
#: generic per-output runner (media/module_runner.py) on its live Recipe.
SEED_MODULES = ("write", "see", "draw", "film", "speak", "listen", "compose", "shape")
#: The MEDIA KINDS the generic runner keeps as a file (a ComfyUI graph that
#: saves one of these). Derived pictures (depth / normal / mask —
#: modes.PICTURE_OUTPUTS) are among them: Made keeps one as a PICTURE (an
#: image asset tagged with its kind, :func:`store_kind`), so it shows and
#: chains like any picture. Not a new media type.
GENERIC_KINDS = ("image", "video", "audio", "3d", *PICTURE_OUTPUTS)
#: Which media kind's FILE carries a stream of which other kinds: one
#: synchronised clip with sound is a video file with an audio stream. A fact
#: about media files, not about any model or mode — it decides what a
#: combined output (``"audio+video"``) is kept as (:func:`output_carrier`).
CARRIES: dict[str, tuple[str, ...]] = {"video": ("audio",)}


def output_parts(output) -> tuple[str, ...]:
    """The media kinds an output kind names: ``"audio+video"`` ->
    ``("audio", "video")`` (the mode registry's notation for one combined
    result); a plain kind -> itself."""
    return tuple(p for p in str(output or "").split("+") if p)


def output_carrier(output) -> Optional[str]:
    """The ONE media kind a result of ``output`` is kept as, or None when the
    generic runner cannot keep it: a plain kind it keeps -> that kind; a
    combination of kinds it keeps -> the part whose file carries every other
    part (:data:`CARRIES`). Read from media kinds only — any combination
    the mode registry names works without a code change."""
    parts = output_parts(output)
    if "" in str(output or "").split("+"):
        return None                     # an empty part ("audio+") names no media kind
    if not parts or len(set(parts)) != len(parts) or any(p not in GENERIC_KINDS for p in parts):
        return None
    if len(parts) == 1:
        return parts[0]
    return next((p for p in parts if set(parts) - {p} <= set(CARRIES.get(p, ()))), None)


def _registry_outputs() -> tuple[str, ...]:
    """Every combined output the mode registry names (its vocabulary and its
    modes' outputs) that the generic runner can keep — derived, never listed."""
    from okuro.ai_models import modes as M

    named = set(M.OUTPUT_TYPES) | {m.output for m in M.MODES.values()}
    return tuple(sorted(o for o in named
                        if len(output_parts(o)) > 1 and output_carrier(o) is not None))


#: Output kinds the generic runner makes: the media kinds it keeps, plus
#: every combination of them the mode registry names whose file one of its
#: parts carries (a clip with sound) — :func:`output_carrier` says how each
#: is kept. Membership is the question every reader asks (``in``).
GENERIC_OUTPUTS = (*GENERIC_KINDS, *_registry_outputs())
PLACEMENTS = ("main", "more")
#: What a Module-level choice / range knob changes, as its ROW says
#: (``user_params.<knob>.changes``; the module-param-changes migration labelled
#: the rows before it, DEFAULT_USER_PARAMS gives it to every new Module). Code
#: reads the field, never a knob's name: a FORMAT knob changes the result's own
#: shape or length (what "Re-make as" offers, model shelf M5), an AMOUNT knob
#: how many results one make gives, an EFFORT knob how hard the model works,
#: an INPUT knob how much of the file the request brings is changed (Draw's
#: strength of its start picture — picture-in, 2026-11-04; never a format).
CHANGES_FORMAT, CHANGES_AMOUNT, CHANGES_EFFORT = "format", "amount", "effort"
CHANGES_INPUT = "input"
PARAM_CHANGES = (CHANGES_FORMAT, CHANGES_AMOUNT, CHANGES_EFFORT, CHANGES_INPUT)
#: The Module-level knobs a new Module gets by OUTPUT kind (the only knobs Make
#: shows; every model setting stays in the Recipe).
_QUALITY = {"kind": "choice", "values": list(QUALITIES), "default": "quick",
            "changes": CHANGES_EFFORT}
#: How many pictures one request may ask for (owner 2026-11-03: up to 32; a
#: run's engine batch stays at media/module_runner.BATCH_MAX).
PICTURE_COUNTS = (1, 2, 4, 8, 16, 32)
DEFAULT_USER_PARAMS: dict[str, dict] = {
    "image": {"quality": _QUALITY, "count": {"kind": "choice",
                                             "values": list(PICTURE_COUNTS),
                                             "default": 1, "changes": CHANGES_AMOUNT}},
    "video": {"quality": _QUALITY, "seconds": {"kind": "range", "range": [1, 7],
                                               "changes": CHANGES_FORMAT}},
    "audio": {"quality": _QUALITY, "seconds": {"kind": "range", "range": [5, 240],
                                               "changes": CHANGES_FORMAT}},
    "3d": {"quality": _QUALITY},
    # one picture in, one map out: an estimator gives the same map every run,
    # so there is no count to choose
    **{k: {"quality": _QUALITY} for k in PICTURE_OUTPUTS},
}
#: The port's user param: a picture / sound the request brings.
#: A port's form field in Make, by its medium. A mask is a picture (white =
#: the area): without a field a Module whose mode takes one (inpaint) could
#: never run from Make.
_PORT_PARAM = {"image": "picture", "mask": "picture", "audio": "sound", "video": "clip"}
#: Role-typed ports a mode adds beside its inputs: a second input of a media kind
#: the mode already takes (flf2v: the LAST picture beside the first). The port
#: key is the Recipe slot / request setting; ``media`` is its kind; ``role`` an
#: id of the "use as" catalogue (okuro.media.use_as; was ``last`` until
#: Studio v2 S3ab — check_ports still reads that word as ``end_frame``).
ROLE_PORTS: dict[str, dict[str, dict]] = {
    "flf2v": {"end_image": {"media": "image", "required": True, "role": "end_frame"}},
}
#: Gates (never rankers) a new Module's results pass, by output kind.
DEFAULT_CHECKS = {"image": ["decodes", "not_blank"], "video": ["decodes"],
                  "audio": ["audible"], "3d": ["min_faces"],
                  # a mask may be all subject (one tone) and still be right
                  "depth": ["decodes", "not_blank"], "normal": ["decodes", "not_blank"],
                  "mask": ["decodes"]}
#: Output kind -> the bundle capability of its engines (an audio mode names
#: its own: music / tts; anything else is plain audio).
#: A derived picture's engines are picture models: a depth / mask model is
#: filed with modality "image" (modes.py) and acquired as capability "image"
#: (acquire.capability_for), so that is what its Module names.
_OUTPUT_CAPABILITY = {"image": "image", "video": "video", "3d": "3d", "text": "llm",
                      **{k: "image" for k in PICTURE_OUTPUTS}}
_AUDIO_CAPABILITY = {"music": "music", "song": "music", "speech": "tts", "clone": "tts"}


def store_kind(output: str) -> str:
    """The asset kind a Module output is kept as: a derived picture is an
    ``image`` (tagged with its own kind); a combined output is its carrier's
    kind (a clip with sound is a ``video``); every other output is itself."""
    if output in PICTURE_OUTPUTS:
        return "image"
    return output_carrier(output) or output


def is_seed(module_id: str) -> bool:
    return module_id in SEED_MODULES


def covering_modules(mode: str, *, db=None, status: Optional[str] = LIVE) -> list[str]:
    """Modules that serve ``mode`` (as a mode, a when-mode, or as the end of
    Make's chain for it — media/studio_readable.chain_modes, THE chain rule:
    t23d ends in Shape, through Draw). The declared ``chains`` column is
    retired (migration 271): one rule, derived from the Module rows."""
    rows = list_modules(db=db, status=status)
    out = [m["id"] for m in rows if mode in (m["modes"] + list(m["when_modes"]))]
    if not out:
        from okuro.media.studio_readable import chain_modes

        way = chain_modes(rows).get(mode)
        if way:
            out.append(way[-1])
    return out


def _plain_label(mode) -> str:
    """A plain product word for a Module of this mode: its variant ("edit" ->
    "Edit"); a generic variant names the output ("3D", "Video" …; a combined
    output its carrier with the rest: "Video with audio")."""
    word = mode.variant if mode.variant not in ("generic", "") else mode.output
    carrier = output_carrier(word)
    if carrier and len(output_parts(word)) > 1:
        rest = [p for p in output_parts(word) if p != carrier]
        word = f"{carrier} with {' and '.join(rest)}"
    word = {"3d": "3D", "sfx": "Sound effects", "inpaint": "Repaint",
            "first-last-frame": "Between"}.get(word, word)
    return word[:1].upper() + word[1:]


def _slug(text: str) -> str:
    import re

    return re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")


def module_contract(mode_id: str, *, label: Optional[str] = None,
                    placement: Optional[str] = None, ports: Optional[dict] = None) -> dict:
    """The DRAFT Module row a mode derives (pure — writes nothing): output,
    modes, ports from the mode's inputs, user params by output kind,
    capabilities, checks. ``ports`` = more ports the Module DECLARES as data
    (``{port: {media, required?, role?, slots?}}`` — a second input of a
    medium the mode takes: a reference picture beside the start picture …).
    Raises RecipeError for an unknown mode, an output the generic runner
    cannot make, or a declared port it could not pass to a run."""
    from okuro.ai_models import modes as M

    mode = M.get(mode_id)
    if mode is None:
        raise RecipeError(f"unknown mode {mode_id!r}")
    carrier = output_carrier(mode.output)
    if carrier is None:
        raise RecipeError(f"a new Module makes {', '.join(GENERIC_KINDS)} or a combination "
                          f"one file carries — {mode_id} makes {mode.output}")
    if placement not in (None, *PLACEMENTS):
        raise RecipeError(f"placement is {' or '.join(PLACEMENTS)}")
    label = (label or "").strip() or _plain_label(mode)
    declared = check_ports(ports or {}, where="ports")
    own = {inp: {"media": inp, "required": True} for inp in mode.inputs}
    own.update({k: dict(v) for k, v in ROLE_PORTS.get(mode.id, {}).items()})
    for port, spec in declared.items():
        if port in own:
            raise RecipeError(f"ports.{port}: {mode_id} already has a port {port!r}")
        if spec["media"] not in mode.inputs:
            raise RecipeError(f"ports.{port}: {mode_id} takes {', '.join(mode.inputs)} — a "
                              f"declared port is a second input of one of those, not "
                              f"{spec['media']}")
    all_ports = {**own, **declared}
    # a combined output is ONE file of its carrier's kind: the carrier's knobs
    # and engines; every part's checks (a clip with sound decodes AND is heard)
    params = dict(DEFAULT_USER_PARAMS[carrier])
    for key, spec in all_ports.items():
        if spec["media"] in _PORT_PARAM:
            params[key] = {"kind": _PORT_PARAM[spec["media"]],
                           "required": bool(spec.get("required", True))}
    cap = (_AUDIO_CAPABILITY.get(mode.variant, "audio") if carrier == "audio"
           else _OUTPUT_CAPABILITY[carrier])
    checks = list(dict.fromkeys(c for part in (carrier, *output_parts(mode.output))
                                for c in DEFAULT_CHECKS[part]))
    return {"label": label, "output": {"type": mode.output}, "modes": [mode.id],
            "when_modes": {}, "chains": {}, "ports": all_ports, "user_params": params,
            "quality_checks": checks, "capabilities": [cap],
            "gpu": True, "judge": "eye", "placement": placement or "more"}


def refresh_draft_ports(module_id: str, decision_ref: str, *, surface: str = "mcp",
                        actor: str = "", db=None, tasks_dir: Optional[Path] = None,
                        caller_task_id: str = "") -> dict:
    """Bring a DRAFT Module's ports + picture/sound params up to what its mode's
    contract now says (:func:`module_contract`) — e.g. a draft made before
    flf2v had its second picture port. Draft only (a live Module is what Make
    runs); same decision rule as :func:`set_live`. Other columns stay."""
    d = _db(db)
    mod = get_module(module_id, db=d)
    if mod is None:
        raise RecipeError(f"no Module {module_id!r}")
    if mod["status"] != DRAFT:
        raise RecipeError(f"Module {module_id} is {mod['status']}; only a draft is refreshed")
    contract = module_contract(mod["modes"][0])
    # ports the Module DECLARED beyond its mode's contract are its data: kept
    extra = {k: v for k, v in (mod.get("ports") or {}).items() if k not in contract["ports"]}
    if extra:
        contract = module_contract(mod["modes"][0], ports=extra)
    decision = check_decision_ref(
        decision_ref, surface=surface, tasks_dir=tasks_dir, purpose="module_ports",
        request_id=str((mod.get("lineage") or {}).get("created_from_request") or ""),
        caller_task_id=caller_task_id)
    if decision.get("kind") == "try":
        decision_ref = decision_ref or decision["basis"]
    params = {**mod["user_params"],
              **{k: v for k, v in contract["user_params"].items() if k not in mod["user_params"]}}
    with d.write():
        d.execute("UPDATE modules SET ports = ?, user_params = ?, updated_at = datetime('now') "
                  "WHERE id = ?", (json.dumps(contract["ports"]), json.dumps(params), module_id))
        _module_event(d, module_id, "module_ports", decision_ref, actor, surface,
                      {**decision, "ports": sorted(contract["ports"])})
    return get_module(module_id, db=d)


def _module_event(d, module_id: str, kind: str, decision_ref: str, actor: str,
                  surface: str, decision: dict) -> None:
    """A Module decision is a ``recipe_events`` row (recipe_id ``module:<id>``,
    version 0) — the same audit trail as a live switch, no second table."""
    d.execute("INSERT INTO recipe_events (recipe_id, version, kind, decision_ref, actor, "
              "surface, decision) VALUES (?, 0, ?, ?, ?, ?, ?)",
              (f"module:{module_id}", kind, decision_ref, actor or surface, surface,
               json.dumps(decision)))


def create_module(mode_id: str, decision_ref: str, *, surface: str = "mcp",
                  actor: str = "", label: Optional[str] = None,
                  placement: Optional[str] = None, request_id: Optional[str] = None,
                  module_id: Optional[str] = None, db=None,
                  tasks_dir: Optional[Path] = None, caller_task_id: str = "",
                  ports: Optional[dict] = None) -> dict:
    """``modules_create``: a DRAFT Module for a mode no live Module covers.

    The same rule as :func:`set_live`: ``decision_ref`` is a RESOLVED gate
    (``gate:<task>/<gate>``) or the owner's own action (``owner:<surface>:…``,
    accepted only from an owner surface). Refused when a live Module already
    serves the mode, or a draft for it exists. ``request_id`` (the onboarding
    request that asked for it) becomes the lineage, and that request's
    ``target_module`` — which held the MODE id — now names the Module.
    A draft is invisible to Make; it goes live with its first kept Recipe
    (:func:`set_live`) or :func:`set_module_live`. ``ports`` = more ports the
    Module declares as data (:func:`module_contract`)."""
    d = _db(db)
    contract = module_contract(mode_id, label=label, placement=placement, ports=ports)
    if covering_modules(mode_id, db=d):
        raise RecipeError(f"{mode_id} is already served by a live Module "
                          f"({', '.join(covering_modules(mode_id, db=d))})")
    drafts = covering_modules(mode_id, db=d, status=DRAFT)
    if drafts:
        raise RecipeError(f"a draft Module for {mode_id} exists: {drafts[0]}")
    decision = check_decision_ref(decision_ref, surface=surface, tasks_dir=tasks_dir,
                                  purpose="module_create", request_id=request_id or "",
                                  caller_task_id=caller_task_id)
    by_try = decision.get("kind") == "try"
    if by_try:
        decision_ref = decision_ref or decision["basis"]
        request_id = request_id or decision["request_id"]
    req = None
    if request_id:
        req = d.fetchone("SELECT id, target_module, target_kind FROM model_onboarding_requests "
                         "WHERE id = ?", (request_id,))
        if req is None:
            raise RecipeError(f"no onboarding request {request_id!r}")
        if req["target_kind"] != "new" or req["target_module"] not in (mode_id, None, ""):
            if not by_try:
                raise RecipeError(f"request {request_id} asks for {req['target_module']!r} "
                                  f"({req['target_kind']}), not a new Module for {mode_id}")
            # inside the Try's run the request's target is discovery's hint:
            # the agent's research outranks it, and the request keeps it
            req = None
    mid = _slug(module_id or contract["label"]) or _slug(mode_id)
    if get_module(mid, db=d) is not None:
        mid = _slug(f"{mid}-{mode_id}")
    if get_module(mid, db=d) is not None:
        raise RecipeError(f"Module id {mid!r} is taken")
    top = d.fetchone("SELECT MAX(position) AS p FROM modules")
    position = int((top["p"] if top and top["p"] is not None else 0) or 0) + 1
    lineage = {"mode": mode_id, "created_from_request": request_id,
               "decision_ref": decision_ref}
    with d.write():
        d.execute(
            "INSERT INTO modules (id, label, output, modes, when_modes, chains, ports, "
            "user_params, quality_checks, capabilities, gpu, judge, status, placement, "
            "position, lineage) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'draft',?,?,?)",
            (mid, contract["label"], json.dumps(contract["output"]),
             json.dumps(contract["modes"]), "{}", "{}", json.dumps(contract["ports"]),
             json.dumps(contract["user_params"]), json.dumps(contract["quality_checks"]),
             json.dumps(contract["capabilities"]), 1, contract["judge"],
             contract["placement"], position, json.dumps(lineage)))
        _module_event(d, mid, "module_create", decision_ref, actor, surface,
                      {**decision, "mode": mode_id, "request_id": request_id})
        if req is not None:
            d.execute("UPDATE model_onboarding_requests SET target_module = ?, "
                      "target_label = ?, updated_at = datetime('now') WHERE id = ?",
                      (mid, f"new Module: {contract['label']}", request_id))
    # Levers W2 (class fix): every new Module starts with a DRAFT lever
    # vocabulary (unconfirmed) — a Module without one cannot carry levers.
    try:
        draft_lever_vocab(mid, actor="modules_create", db=d)
    except RecipeError as exc:  # pragma: no cover — the Module itself stands
        log.warning("Module %s: no draft lever vocabulary — %s", mid, exc)
    return get_module(mid, db=d)


def _contract_params(mod: dict) -> dict:
    """A Module's user params plus every param its mode's contract names
    that it lacks (additive: what the Module has stays) — the rule
    :func:`refresh_draft_ports` applies."""
    try:
        contract = module_contract(mod["modes"][0])
        extra = {k: v for k, v in (mod.get("ports") or {}).items() if k not in contract["ports"]}
        if extra:
            contract = module_contract(mod["modes"][0], ports=extra)
    except (RecipeError, IndexError, KeyError):
        return dict(mod.get("user_params") or {})
    have = dict(mod.get("user_params") or {})
    return {**have, **{k: v for k, v in contract["user_params"].items() if k not in have}}


def _module_live_in_tx(d, module_id: str, decision_ref: str, actor: str, surface: str,
                       decision: dict) -> None:
    # A draft keeps the params it was created with; going live it takes what
    # its contract names now (MEASURED 2026-10-25: Repaint, made before a mask
    # had a Make field, would have gone live with no way to give one).
    mod = get_module(module_id, db=d) or {}
    params = _contract_params(mod) if mod.get("status") == DRAFT else None
    if params is not None and params != (mod.get("user_params") or {}):
        d.execute("UPDATE modules SET user_params = ? WHERE id = ? AND status = 'draft'",
                  (json.dumps(params), module_id))
    d.execute("UPDATE modules SET status = 'live', updated_at = datetime('now') "
              "WHERE id = ? AND status = 'draft'", (module_id,))
    _module_event(d, module_id, "module_live", decision_ref, actor, surface, decision)


def set_module_live(module_id: str, decision_ref: str, *, surface: str = "mcp",
                    actor: str = "", db=None, tasks_dir: Optional[Path] = None,
                    caller_task_id: str = "") -> dict:
    """``modules_set_live``: a DRAFT Module goes live — only on a verified
    decision (resolved gate / owner action, as :func:`set_live`) and only
    with a live Recipe to run (a Module with nothing to run is not offered)."""
    d = _db(db)
    mod = get_module(module_id, db=d)
    if mod is None:
        raise RecipeError(f"no Module {module_id!r}")
    if mod["status"] == LIVE:
        return mod
    if mod["status"] != DRAFT:
        raise RecipeError(f"Module {module_id} is {mod['status']}")
    if not list_recipes(module=module_id, status=LIVE, db=d):
        raise RecipeError(f"Module {module_id} has no live Recipe — keep one first")
    decision = check_decision_ref(decision_ref, surface=surface, tasks_dir=tasks_dir,
                                  purpose="module_live", module_id=module_id,
                                  caller_task_id=caller_task_id)
    with d.write():
        _module_live_in_tx(d, module_id, decision_ref, actor, surface, decision)
    return get_module(module_id, db=d)


# --- lever vocabulary (Recipe levers W1, plan 74c10a6a §2b) ----------------------

def lever_vocab(module_id: str, *, db=None) -> dict:
    """``{module, terms, confirmed, confirmed_at, confirmed_by}`` of one Module."""
    m = get_module(module_id, db=db)
    if m is None:
        raise RecipeError(f"no Module {module_id!r}")
    return {"module": m["id"], "terms": m.get("lever_vocab") or [],
            "confirmed": bool(m.get("lever_vocab_confirmed_at")),
            "confirmed_at": m.get("lever_vocab_confirmed_at"),
            "confirmed_by": m.get("lever_vocab_confirmed_by")}


def write_lever_vocab(module_id: str, terms: list, *, actor: str = "", db=None) -> dict:
    """Replace a Module's DRAFT vocabulary (decision V1: the orchestrator /
    research drafts). Any change clears the owner's confirmation — a
    confirmed vocabulary that changed is no longer what he confirmed."""
    from okuro.ai_models.levers.validate import LeverError, check_vocab

    d = _db(db)
    if get_module(module_id, db=d) is None:
        raise RecipeError(f"no Module {module_id!r}")
    try:
        rows = check_vocab(terms)
    except LeverError as exc:
        raise RecipeError(str(exc)) from exc
    with d.write():
        d.execute("UPDATE modules SET lever_vocab = ?, lever_vocab_confirmed_at = NULL, "
                  "lever_vocab_confirmed_by = NULL, updated_at = datetime('now') WHERE id = ?",
                  (json.dumps(rows), module_id))
        _module_event(d, module_id, "lever_vocab_write", f"draft:{actor or 'code'}",
                      actor, "code", {"terms": [r["term"] for r in rows]})
    return lever_vocab(module_id, db=d)


#: Levers W2 (2.2, class fix): where a NEW Module's draft vocabulary comes
#: from — the seed Module that makes the same output kind (audio by variant).
#: The draft is the starting point the owner confirms once (decision V1);
#: research may rewrite it before he does (write_lever_vocab).
VOCAB_DRAFT_FROM = {"video": "film", "image": "draw", "3d": "shape", "text": "write",
                    "speech": "speak", "clone": "speak", "music": "compose",
                    "song": "compose", "audio": "compose",
                    **{k: "depth" for k in PICTURE_OUTPUTS}}
#: When even that Module has no terms: the words every generator shares.
VOCAB_FALLBACK = [
    {"term": "detail", "label": "Detail", "says": "How fine and clean the result is.",
     "direction": "more = finer detail, slower", "words": ["detail", "sharp", "crisp",
                                                             "blurry", "quality"],
     "kind_hint": "number"},
    {"term": "prompt_strength", "label": "Prompt strength",
     "says": "How closely the result follows the words.",
     "direction": "more = follows the words more literally",
     "words": ["follow the prompt", "stick to the words", "more literal", "looser"],
     "kind_hint": "number"},
    {"term": "variation", "label": "Variation", "says": "How different each result may come out.",
     "direction": "more = more surprising results",
     "words": ["different", "variety", "random", "similar"], "kind_hint": "number"},
]


def draft_vocab_source(module: dict) -> Optional[str]:
    """The seed Module whose vocabulary a Module without one starts from."""
    out = str(((module or {}).get("output") or {}).get("type") or "")
    if out == "audio":
        from okuro.ai_models import modes as M

        variants = [getattr(M.get(m), "variant", "") for m in module.get("modes") or []]
        for v in variants:
            if v in VOCAB_DRAFT_FROM:
                return VOCAB_DRAFT_FROM[v]
    # a combined output (a clip with sound) drafts from its carrier's Module
    return VOCAB_DRAFT_FROM.get(out) or VOCAB_DRAFT_FROM.get(output_carrier(out) or "")


def draft_lever_vocab(module_id: str, *, force: bool = False, actor: str = "",
                      db=None) -> dict:
    """Draft a vocabulary for a Module that has none (levers W2 2.2): the
    terms of the seed Module making the same output kind, else
    :data:`VOCAB_FALLBACK`. Unconfirmed until the owner confirms it. A
    Module that already has terms is left alone unless ``force``. Returns
    :func:`lever_vocab` plus ``drafted_from``."""
    d = _db(db)
    mod = get_module(module_id, db=d)
    if mod is None:
        raise RecipeError(f"no Module {module_id!r}")
    if mod.get("lever_vocab") and not force:
        return {**lever_vocab(module_id, db=d), "drafted_from": None}
    src = draft_vocab_source(mod)
    terms = ((get_module(src, db=d) or {}).get("lever_vocab") or []) if src and \
        src != module_id else []
    origin = src if terms else "fallback"
    out = write_lever_vocab(module_id, [dict(t) for t in (terms or VOCAB_FALLBACK)],
                            actor=actor or f"draft-from:{origin}", db=d)
    return {**out, "drafted_from": origin}


def confirm_lever_vocab(module_id: str, decision_ref: str, *, surface: str = "mcp",
                        actor: str = "", db=None, tasks_dir: Optional[Path] = None,
                        caller_task_id: str = "") -> dict:
    """The owner confirms a Module's vocabulary ONCE (decision V1). The same
    rule as :func:`set_live`: ``decision_ref`` is a RESOLVED gate or the
    owner's own action (owner surfaces only — an MCP caller cannot confirm
    for him). One ``recipe_events`` row (``module:<id>``, kind
    ``lever_vocab_confirm``) records the confirmed terms."""
    d = _db(db)
    cur = lever_vocab(module_id, db=d)
    if not cur["terms"]:
        raise RecipeError(f"Module {module_id} has no lever vocabulary to confirm")
    decision = check_decision_ref(decision_ref, surface=surface, tasks_dir=tasks_dir,
                                  purpose="lever_vocab", caller_task_id=caller_task_id)
    with d.write():
        d.execute("UPDATE modules SET lever_vocab_confirmed_at = ?, "
                  "lever_vocab_confirmed_by = ?, updated_at = datetime('now') WHERE id = ?",
                  (_now(), actor or surface, module_id))
        _module_event(d, module_id, "lever_vocab_confirm", decision_ref, actor, surface,
                      {**decision, "terms": [t.get("term") for t in cur["terms"]]})
    return lever_vocab(module_id, db=d)


# --- recipes ----------------------------------------------------------------

def recipe_id_for(module: str, model_ref: str) -> str:
    """The stable id of every version of (module, model_ref)."""
    return f"{module}/{model_ref}"


def _recipe_shape(row) -> dict:
    d = dict(row)
    for k in _RECIPE_JSON:
        d[k] = _loads(d.get(k), _RECIPE_DEFAULTS[k])
    # P3a (migration 228): the golden set — okuro's, set by set_golden only,
    # never part of the immutable version groups; {} = none (or before 228)
    d["golden"] = _loads(d.get("golden"), {})
    d["family"] = runner_family(d.get("runner"))
    # Computed, never stored: does the negative prompt act at this quality?
    # (CFG <= 1 skips the unconditional pass — design §3a negative.effective.)
    from okuro.inference.recipe_graph import settings_negative_effective

    d["negative_effective"] = {q: settings_negative_effective(d["settings"].get(q) or {})
                               for q in QUALITIES if q in d["settings"]}
    # Computed, never stored: each lever's default per quality, READ from
    # this version's settings / graph (plan §2c "default: read from settings").
    if d["levers"]:
        from okuro.ai_models.levers.validate import lever_defaults

        d["lever_defaults"] = {lv.get("id"): lever_defaults(lv, d) for lv in d["levers"]
                               if isinstance(lv, dict)}
    return d


def runner_family(runner: Optional[str]) -> Optional[str]:
    """The family a stored ``comfy-builder:<family>`` row names (a removed
    runner — read from the row, never acted on); None for every other runner."""
    r = str(runner or "")
    return r.split(":", 1)[1] if r.startswith("comfy-builder:") else None


def is_removed_runner(runner: Optional[str]) -> bool:
    """Does this runner name a runner okuro no longer has (:data:`REMOVED_RUNNERS`)?"""
    return str(runner or "").split(":", 1)[0] in REMOVED_RUNNERS


def _check_runner(runner: str) -> None:
    if is_removed_runner(runner):
        raise RecipeError(f"runner {runner!r} was removed with okuro's family builders — "
                          "write a comfy-graph (or runtime-http) Recipe")
    base = str(runner or "").split(":", 1)[0]
    if base not in RUNNERS:
        raise RecipeError(f"unknown runner {runner!r} (known: {', '.join(RUNNERS)})")


def get(recipe_id: str, version: Optional[int] = None, *, db=None) -> Optional[dict]:
    """One version (``version=None`` = the live one, else the newest)."""
    d = _db(db)
    if version is not None:
        r = d.fetchone("SELECT * FROM recipes WHERE id = ? AND version = ?",
                       (recipe_id, int(version)))
    else:
        r = d.fetchone("SELECT * FROM recipes WHERE id = ? "
                       "ORDER BY status = 'live' DESC, version DESC LIMIT 1", (recipe_id,))
    return _recipe_shape(r) if r else None


def versions(recipe_id: str, *, db=None) -> list[dict]:
    return [_recipe_shape(r) for r in _db(db).fetchall(
        "SELECT * FROM recipes WHERE id = ? ORDER BY version", (recipe_id,))]


def list_recipes(*, module: Optional[str] = None, model_ref: Optional[str] = None,
                 status: Optional[str] = None, db=None) -> list[dict]:
    clauses, args = [], []
    for col, val in (("module", module), ("model_ref", model_ref), ("status", status)):
        if val:
            clauses.append(f"{col} = ?")
            args.append(val)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return [_recipe_shape(r) for r in _db(db).fetchall(
        f"SELECT * FROM recipes{where} ORDER BY module, model_ref, version", tuple(args))]


def recipe_for(module: str, mode: Optional[str], model_ref: str, *, db=None) -> Optional[dict]:
    """The LIVE Recipe of ``model_ref`` inside ``module`` that serves ``mode``.

    None when there is none (the caller keeps today's path). A Recipe whose
    ``modes`` is empty serves every mode of its Module. With ``mode`` given,
    the row is that mode's view (:func:`for_mode`: its own graph)."""
    try:
        r = _db(db).fetchone(
            "SELECT * FROM recipes WHERE module = ? AND model_ref = ? AND status = 'live'",
            (module, model_ref))
    except Exception as exc:  # noqa: BLE001 — store predates 180
        log.debug("recipe_for: no store (%s)", exc)
        return None
    if not r:
        return None
    rec = _recipe_shape(r)
    if mode and rec["modes"] and mode not in rec["modes"]:
        return None
    if not mode:
        return rec
    try:
        return for_mode(rec, mode)
    except RecipeError as exc:
        log.warning("recipe_for: %s", exc)
        return None


def resolve_pin(pin: dict, *, module: str, model_ref: Optional[str] = None,
                db=None) -> dict:
    """The Recipe version a test run is PINNED to (R5): ``pin`` =
    ``{"id": "<module>/<model_ref>", "version": N}``.

    Refused (RecipeError) when the version does not exist, is retired, belongs
    to another Module, or to another model than ``model_ref`` (when given). A
    pin never falls back to live or v0 — a test of v3 that ran v2 would be a
    lie in the verdicts."""
    p = dict(pin or {})
    rid, version = p.get("id") or p.get("recipe_id"), p.get("version")
    if not rid or version is None:
        raise RecipeError("a pinned Recipe names its id and version")
    rec = get(str(rid), int(version), db=db)
    if rec is None:
        raise RecipeError(f"{rid} has no version {version}")
    if rec["status"] == RETIRED:
        raise RecipeError(f"{rid} v{version} is retired")
    if rec["module"] != module:
        raise RecipeError(f"{rid} is a {rec['module']} Recipe, not {module}")
    if model_ref and rec["model_ref"] != model_ref:
        raise RecipeError(f"{rid} is for {rec['model_ref']}, not {model_ref}")
    return rec


def write(draft: dict, *, db=None, created_by: Optional[str] = None,
          auto_harvest: bool = True) -> dict:
    """``recipes_write``: store a draft as a NEW version (or rewrite a draft).

    ``draft`` carries ``module`` + ``model_ref`` (or ``recipe_id``), ``runner``
    and any of the §3a groups. With ``version`` naming an existing DRAFT the
    draft is rewritten in place; a tested/live/retired version is immutable
    and the write is refused. Without ``version`` a new version is created
    (``supersedes`` = the previous newest). Returns the stored row, plus
    ``warnings`` (sentences) when the draft is runnable but something in it
    a person can never fill (:func:`port_check`) — said, never refused.

    Levers W2 (2.1): a draft written WITHOUT a harvest gets one here, from
    the source its runner declares (graph -> object_info, request template,
    declared runner schema) — so every draft carries
    its parameter rows before anyone researches levers on it. A harvest
    that cannot be computed (no node catalogue) leaves it empty, as before;
    ``auto_harvest=False`` (harvest_and_store, which passes its own rows)
    skips it."""
    d = _db(db)
    draft = dict(draft or {})
    unknown = sorted(str(k) for k in draft if k not in _DRAFT_KEYS and k not in _RECIPE_JSON)
    if unknown:
        # memory 17a87227: these were dropped without a word — an author's
        # dry_validation or notes at the top level never reached the store
        raise RecipeError(f"a draft carries no {', '.join(repr(k) for k in unknown)} — its keys "
                          f"are {', '.join(_DRAFT_KEYS)} and the groups "
                          f"{', '.join(_RECIPE_JSON)} (measured.dry_validation, "
                          f"measured.setup … sit inside their group)")
    rid = draft.get("recipe_id") or draft.get("id")
    module, model_ref = draft.get("module"), draft.get("model_ref")
    if rid and not (module and model_ref):
        cur = get(rid, db=d)
        if cur is None:
            raise RecipeError(f"no recipe {rid!r}; give module + model_ref for a new one")
        module, model_ref = cur["module"], cur["model_ref"]
    if not (module and model_ref):
        raise RecipeError("a recipe names its module and model_ref")
    mod = get_module(module, db=d)
    if mod is None:
        raise RecipeError(f"no Module {module!r}")
    rid = rid or recipe_id_for(module, model_ref)
    if rid != recipe_id_for(module, model_ref):
        raise RecipeError(f"recipe id {rid!r} does not match {module}/{model_ref}")
    runner = draft.get("runner")
    if not runner:
        prev = get(rid, db=d)
        runner = prev["runner"] if prev else None
    if not runner:
        raise RecipeError("a recipe names its runner")
    _check_runner(runner)
    modes = list(draft.get("modes") or [])
    # a chain mode is not a Recipe's: a chain runs OTHER Modules (make.chain_plan)
    bad = [m for m in modes if m not in (mod["modes"] + list(mod["when_modes"]))]
    if bad:
        raise RecipeError(f"Module {module!r} does not serve mode(s) {bad} "
                          f"(serves {mod['modes'] + list(mod['when_modes'])})")
    graphs = _check_graphs(mod, runner, draft.get("graphs"))
    if graphs and not modes and not draft.get("graph"):
        # a graph per mode and no shared graph: it serves exactly those modes
        modes = list(graphs)
    requests = _check_requests(mod, runner, draft)
    if requests and not modes:
        modes = list(requests)
    #: what the write carries back without refusing (review N1: a slot no
    #: port fills runs on the graph's own value — said, never a wall)
    warnings: list[str] = []
    if runner == "runtime-http":
        warnings += _check_mode_artefacts(mod, {"id": rid, "runner": runner, "modes": modes,
                                                "requests": requests})
    if runner == "comfy-graph":
        if graphs and not draft.get("graph"):
            pass
        elif not isinstance(draft.get("graph"), dict) or not draft.get("graph"):
            raise RecipeError("a comfy-graph recipe carries its graph (or a graph per mode: "
                              "graphs {mode: {graph, input_map}})")
        else:
            _check_input_map(draft.get("graph"), draft.get("input_map") or {})
        warnings += _check_mode_graphs(mod, {
            "id": rid, "modes": modes, "graph": draft.get("graph"),
            "input_map": draft.get("input_map") or {}, "graphs": graphs,
            "settings": draft.get("settings") or {}, "driver": draft.get("driver") or {}})
    for q in (draft.get("settings") or {}):
        if q not in QUALITIES and q != FORMAT_BOUNDS:
            raise RecipeError(f"settings are per quality ({', '.join(QUALITIES)}) and "
                              f"{FORMAT_BOUNDS}, not {q!r}")
    check_format_bounds((draft.get("settings") or {}).get(FORMAT_BOUNDS), mod)
    values = {k: draft.get(k, _RECIPE_DEFAULTS[k]) for k in _RECIPE_JSON}
    values["modes"] = modes
    values["graphs"] = graphs
    values["requests"] = requests
    values["runtime"] = str(draft.get("runtime") or "") if runner == "runtime-http" else ""
    values["driver"] = _check_driver(runner, draft.get("driver"))
    if auto_harvest and not values.get("harvest"):
        values["harvest"] = _auto_harvest(rid, module, runner, values)
    values["harvest"], values["levers"] = _check_levers(mod, values)
    _check_dry_validation(values, runner, mod, d)
    _check_setup(values)
    _check_size_rule(values.get("size_rule"))
    values["camera"] = _check_camera(values.get("camera"))
    with d.write():
        target = draft.get("version")
        if target is not None:
            row = d.fetchone("SELECT status FROM recipes WHERE id = ? AND version = ?",
                             (rid, int(target)))
            if row is None:
                raise RecipeError(f"{rid} has no version {target}")
            if row["status"] != DRAFT:
                raise RecipeError(f"{rid} v{target} is {row['status']} and immutable — "
                                  f"write a new version")
            sets = ", ".join(f"{k} = ?" for k in _RECIPE_JSON)
            d.execute(f"UPDATE recipes SET runner = ?, {sets} WHERE id = ? AND version = ?",
                      (runner, *[json.dumps(values[k]) for k in _RECIPE_JSON],
                       rid, int(target)))
            version = int(target)
        else:
            top = d.fetchone("SELECT MAX(version) AS v FROM recipes WHERE id = ?", (rid,))
            prev_v = top["v"] if top and top["v"] is not None else None
            version = (prev_v + 1) if prev_v is not None else 1
            # Every version starts as a draft: the live pointer moves only on
            # a decision (set_live, Onboarding v2 W2).
            cols = ["id", "version", "module", "model_ref", "status", "runner",
                    "supersedes", "created_by", *_RECIPE_JSON]
            vals = [rid, version, module, model_ref, DRAFT, runner,
                    draft.get("supersedes", prev_v), created_by or draft.get("created_by"),
                    *[json.dumps(values[k]) for k in _RECIPE_JSON]]
            d.execute(f"INSERT INTO recipes ({', '.join(cols)}) VALUES "
                      f"({', '.join('?' for _ in cols)})", tuple(vals))
    row = get(rid, version, db=d)
    if warnings:
        row["warnings"] = list(dict.fromkeys(warnings))
    return row


def _check_camera(block) -> dict:
    """The ``camera`` group of a draft about to be written (inference/camera.check_block);
    a refusal names the reason. ``{}`` = no block."""
    from okuro.inference import camera as CAM

    try:
        return CAM.check_block(block)
    except CAM.CameraError as exc:
        raise RecipeError(str(exc)) from exc


def _check_dry_validation(values: dict, runner: str, mod: dict, d) -> None:
    """Shape-check ``measured.dry_validation`` and stamp each entry with the
    artefact it validated (P4). Absent = nothing to check; a draft may be
    written before its validation."""
    measured = values.get("measured")
    if not isinstance(measured, dict) or DRY_VALIDATION not in measured:
        return
    raw = measured[DRY_VALIDATION]
    if not isinstance(raw, dict):
        raise RecipeError("measured.dry_validation is {mode: {ok, schema, at, problems}}")
    view = {"runner": runner, "module": mod.get("id"), **{k: values.get(k) for k in (
        "modes", "graph", "input_map", "graphs", "requests", "runtime", "driver")}}
    declared = declared_modes(view, mod)
    out: dict = {}
    for mode, entry in raw.items():
        where = f"measured.dry_validation.{mode}"
        if mode not in declared:
            raise RecipeError(f"{where}: the version does not declare mode {mode!r} "
                              f"(declares {', '.join(declared) or 'none'})")
        if not isinstance(entry, dict) or not isinstance(entry.get("ok"), bool):
            raise RecipeError(f"{where} needs ok: true|false")
        schema, at = str(entry.get("schema") or "").strip(), str(entry.get("at") or "").strip()
        if not schema or not at:
            raise RecipeError(f"{where} names the schema it was checked against "
                              f"(schema) and when (at)")
        problems = entry.get("problems") or []
        if not isinstance(problems, list) or not all(isinstance(x, str) for x in problems):
            raise RecipeError(f"{where}.problems is a list of sentences")
        out[mode] = {**entry, "ok": entry["ok"], "schema": schema, "at": at,
                     "problems": list(problems),
                     "artefact_sha256": artefact_sha256(view, mode, db=d)}
    values["measured"] = {**measured, DRY_VALIDATION: out}


def _check_driver(runner: str, raw) -> dict:
    """The version's driver as stored (okuro-produce P2): it compiles, stays
    under the size cap, defines ``pre`` (``post`` optional); okuro computes
    its sha256 (``inference/recipe_driver.check``). ``{}`` = no driver."""
    from okuro.inference.recipe_driver import DriverError, check

    try:
        return check(raw, runner)
    except DriverError as exc:
        raise RecipeError(str(exc)) from exc


def _check_size_rule(rule) -> None:
    """A size rule may differ per quality: ``size_rule.by_quality.<quick|best>``
    = a rule whose keys override the Recipe-wide ones for that quality
    (:func:`okuro.inference.recipe_graph.size_rule_for`) — Best can render
    larger than Quick for any model. Its shape is checked here."""
    per = (rule or {}).get("by_quality") if isinstance(rule, dict) else None
    if per is None:
        return
    if not isinstance(per, dict):
        raise RecipeError("size_rule.by_quality is {quick|best: {<size rule keys>}}")
    for q, own in per.items():
        if q not in QUALITIES:
            raise RecipeError(f"size_rule.by_quality is per quality ({', '.join(QUALITIES)}), "
                              f"not {q!r}")
        if not isinstance(own, dict) or "by_quality" in own:
            raise RecipeError(f"size_rule.by_quality.{q} is a size rule (kind, area, width, "
                              f"height, multiple, snap, frames …), not {own!r}")


def _check_setup(values: dict) -> None:
    """Shape-check ``measured.setup`` (todo a3ad1437): a list of typed items,
    each carrying every field its kind needs, paths absolute, a pack's commit
    a hex sha, a file at or under its search dir. Absent = no record yet."""
    measured = values.get("measured")
    if not isinstance(measured, dict) or SETUP not in measured:
        return
    items = measured[SETUP]
    if not isinstance(items, list):
        raise RecipeError(f"measured.setup is a list of {{kind, ...}} "
                          f"(kinds: {', '.join(SETUP_KINDS)})")
    for n, item in enumerate(items):
        where = f"measured.setup[{n}]"
        if not isinstance(item, dict):
            raise RecipeError(f"{where} is {{kind, ...}}")
        kind = item.get("kind")
        if kind not in SETUP_KINDS:
            raise RecipeError(f"{where}.kind is one of {', '.join(SETUP_KINDS)}")
        for name in SETUP_KINDS[kind]:
            if not isinstance(item.get(name), str) or not item[name].strip():
                raise RecipeError(f"{where} ({kind}) needs {name}")
            if name in _SETUP_PATHS and not os.path.isabs(item[name]):
                raise RecipeError(f"{where}.{name} is an absolute path")
        sha = item.get("commit") if kind == "node_pack" else None
        if sha is not None and not (7 <= len(sha) <= 40
                                    and all(c in "0123456789abcdef" for c in sha)):
            raise RecipeError(f"{where}.commit is the hex sha the pack is at "
                              f"(git rev-parse HEAD in its dir)")
        if kind == "file":
            p, r = os.path.normpath(item["path"]), os.path.normpath(item["search_dir"])
            if not (p == r or p.startswith(r.rstrip("/") + os.sep)):
                raise RecipeError(f"{where}: {item['path']} is not at or under its "
                                  f"search_dir {item['search_dir']}")


def setup_records(rec: Optional[dict]) -> Optional[list[dict]]:
    """The runtime changes a version records (``measured.setup``), or None
    when it records none — not even ``[]``."""
    measured = (rec or {}).get("measured")
    if not isinstance(measured, dict) or not isinstance(measured.get(SETUP), list):
        return None
    return [dict(i) for i in measured[SETUP] if isinstance(i, dict)]


def dry_validation(rec: Optional[dict], *, db=None) -> dict[str, dict]:
    """The recorded dry validation per DECLARED mode of a version (P4):
    ``{mode: {state, ok?, schema?, at?, problems?}}``, ``state`` one of
    ``ok`` / ``failed`` / ``stale`` (it validated another artefact than the
    one the mode now runs) / ``missing``. Never proof (:func:`coverage`)."""
    if not rec:
        return {}
    got = ((rec.get("measured") or {}) if isinstance(rec.get("measured"), dict)
           else {}).get(DRY_VALIDATION) or {}
    out: dict[str, dict] = {}
    for mode in declared_modes(rec, db=db):
        entry = got.get(mode) if isinstance(got, dict) else None
        if not isinstance(entry, dict):
            out[mode] = {"state": DRY_MISSING}
            continue
        sha = artefact_sha256(rec, mode, db=db)
        if entry.get("artefact_sha256") != sha:
            state = DRY_STALE
        else:
            state = DRY_OK if entry.get("ok") is True else DRY_FAILED
        out[mode] = {**entry, "state": state}
    return out


def _check_levers(mod: dict, values: dict) -> tuple[list, list]:
    """Recipe levers (plan §2c): harvest rows are ParamSpecs; every lever
    targets harvested paths, stays inside harvested bounds, maps to a term of
    the Module's vocabulary; a negative lever is refused where CFG <= 1."""
    from okuro.ai_models.levers.params import ParamSpecError, check_rows
    from okuro.ai_models.levers.validate import LeverError, check_levers
    from okuro.inference.recipe_graph import settings_negative_effective

    try:
        harvest = check_rows(values.get("harvest") or [])
        settings = values.get("settings") or {}
        neg = {q: settings_negative_effective(settings.get(q) or {})
               for q in QUALITIES if q in settings}
        levers = check_levers(values.get("levers") or [], harvest=harvest,
                              vocab=mod.get("lever_vocab") or [], negative_effective=neg)
    except (ParamSpecError, LeverError) as exc:
        raise RecipeError(str(exc)) from exc
    return harvest, levers


def _auto_harvest(rid: str, module: str, runner: str, values: dict) -> list:
    """The ParamSpec rows of a draft about to be written (levers W2 2.1), or
    ``[]`` when its runner has no source or no node catalogue is at hand."""
    from okuro.ai_models.levers.harvest import harvest_recipe

    rec = {"id": rid, "module": module, "runner": runner, **values}
    try:
        rows, _report = harvest_recipe(rec)
    except Exception as exc:  # noqa: BLE001 — a draft without a harvest is still a draft
        log.info("%s: no automatic harvest — %s", rid, exc)
        return []
    return rows


def write_levers(recipe_id: str, version: int, levers: list, *, db=None,
                 created_by: Optional[str] = None) -> dict:
    """Set the ``levers`` of one DRAFT version (levers W2 2.2: the research
    step). Every other group is kept as stored, and the write goes through
    :func:`write`, so the levers validator runs. A tested / live version is
    immutable: its levers change only by owner curation
    (:func:`curate_levers`)."""
    d = _db(db)
    rec = get(recipe_id, int(version), db=d)
    if rec is None:
        raise RecipeError(f"{recipe_id} has no version {version}")
    if rec["status"] != DRAFT:
        raise RecipeError(f"{recipe_id} v{version} is {rec['status']} — levers are researched "
                          f"on a draft; a tested version's levers change only by curation "
                          f"at its keep question")
    groups = {k: rec.get(k) for k in _RECIPE_JSON if k != "levers"}
    return write({"module": rec["module"], "model_ref": rec["model_ref"],
                  "runner": rec["runner"], "version": int(version), **groups,
                  "levers": levers}, db=d, created_by=created_by)


def repin(recipe_id: str, version: int, revision: str, decision_ref: str, *,
          surface: str = "cli", actor: str = "", db=None,
          tasks_dir: Optional[Path] = None) -> dict:
    """Move one version to ComfyUI revision ``revision``
    (``runtime_pin.comfyui_revision``) — the owner's promotion of that
    revision (``comfy_revisions.promote``), after the version's graph passed
    the cheap check against it. Allowed on a tested / live version because
    only WHERE it runs changes: graph, settings and components are untouched.
    Needs a verified decision (:func:`check_decision_ref`). One
    ``recipe_events`` row (kind ``repinned``, from → to)."""
    d = _db(db)
    rec = get(recipe_id, int(version), db=d)
    if rec is None:
        raise RecipeError(f"{recipe_id} has no version {version}")
    decision = check_decision_ref(decision_ref, surface=surface, tasks_dir=tasks_dir,
                                  purpose="any")
    pin = dict(rec.get("runtime_pin") or {})
    before = pin.get("comfyui_revision")
    pin["comfyui_revision"] = str(revision)
    with d.write():
        d.execute("UPDATE recipes SET runtime_pin = ? WHERE id = ? AND version = ?",
                  (json.dumps(pin), recipe_id, int(version)))
        d.execute("INSERT INTO recipe_events (recipe_id, version, kind, decision_ref, actor, "
                  "surface, decision) VALUES (?, ?, 'repinned', ?, ?, ?, ?)",
                  (recipe_id, int(version), decision_ref, actor or surface, surface,
                   json.dumps({**decision, "from": before, "to": str(revision)})))
    return get(recipe_id, int(version), db=d)


def curate_levers(recipe_id: str, version: int, curation: Optional[dict],
                  decision_ref: str, *, surface: str = "orchestrator", actor: str = "",
                  db=None, tasks_dir: Optional[Path] = None,
                  caller_task_id: str = "", measured: Optional[dict] = None) -> dict:
    """The owner's curation at a keep question (levers W2 2.5) written INTO
    the kept version — tested or live included. Allowed on an immutable
    version because curation only drops levers and rewords them
    (levers/curation.apply_curation): targets, values, settings and graph are
    untouched, so the version still runs exactly as tested. ``measured`` =
    ``{lever_id: effect}`` the proof sweep found (its review aid): merged into
    each lever's ``effect`` first, so a no_effect lever is hidden and the
    proof stays on the curated version. Needs a verified
    decision (``check_decision_ref``: the owner's own answer to that gate, or
    the owner's own action). One ``recipe_events`` row (kind
    ``levers_curated``). Returns ``{recipe, report}``."""
    from okuro.ai_models.levers.curation import CurationError, apply_curation

    d = _db(db)
    rec = get(recipe_id, int(version), db=d)
    if rec is None:
        raise RecipeError(f"{recipe_id} has no version {version}")
    current = [{**lv, "effect": {**(lv.get("effect") or {}),
                                 **((measured or {}).get(lv.get("id")) or {})}}
               for lv in rec.get("levers") or []]
    try:
        levers, report = apply_curation(current, curation or {})
    except CurationError as exc:
        raise RecipeError(str(exc)) from exc
    decision = check_decision_ref(decision_ref, surface=surface, tasks_dir=tasks_dir,
                                  purpose="any", caller_task_id=caller_task_id)
    mod = get_module(rec["module"], db=d)
    _harvest, levers = _check_levers(mod or {}, {**rec, "levers": levers})
    with d.write():
        d.execute("UPDATE recipes SET levers = ? WHERE id = ? AND version = ?",
                  (json.dumps(levers), recipe_id, int(version)))
        d.execute("INSERT INTO recipe_events (recipe_id, version, kind, decision_ref, actor, "
                  "surface, decision) VALUES (?, ?, 'levers_curated', ?, ?, ?, ?)",
                  (recipe_id, int(version), decision_ref, actor or surface, surface,
                   json.dumps({**decision, "curation": curation or {}, **report})))
    return {"recipe": get(recipe_id, int(version), db=d), "report": report}


def bound_input_map(graph: dict, input_map: Optional[dict], *,
                    check_nodes: bool = False) -> dict:
    """``input_map`` with every MARKER target bound to its node in ``graph``
    (okuro-produce P2, ``comfy_registry.resolve_markers``); node-id targets
    unchanged — and, with ``check_nodes``, each one must name a node of
    ``graph``. RecipeError naming the slot when a marker names no node or
    several (or a node id names none)."""
    from okuro.inference.comfy_registry import MarkerError, resolve_markers

    try:
        bound = resolve_markers(graph or {}, input_map or {})
    except MarkerError as exc:
        raise RecipeError(str(exc)) from exc
    if check_nodes:
        _check_nodes(graph or {}, bound)
    return bound


def _check_input_map(graph: dict, input_map: dict) -> dict:
    """Every input_map target names a node of the graph — a node id, or a
    MARKER exactly one node's title carries (:func:`bound_input_map`).
    Returns the map with markers bound."""
    return bound_input_map(graph, input_map, check_nodes=True)


def _check_nodes(graph: dict, bound: dict) -> None:
    """Every (bound) target is ``[node, field]`` naming a node of the graph."""
    for slot, target in bound.items():
        targets = target if (isinstance(target, list) and target
                             and isinstance(target[0], (list, tuple))) else [target]
        for t in targets:
            if not (isinstance(t, (list, tuple)) and len(t) == 2):
                raise RecipeError(f"input_map slot {slot!r}: target {t!r} is not [node, field] "
                                  f"or {{marker, field}}")
            if str(t[0]) not in graph:
                raise RecipeError(f"input_map slot {slot!r} names node {t[0]!r}, "
                                  f"which is not in the graph")


# --- modes: one graph per mode, and the proof of each (class fix 2026-10-12) ------

def _served(mod: dict) -> list[str]:
    """Every mode a Module serves with its own engines (chains run another)."""
    return list(dict.fromkeys(list(mod.get("modes") or []) + list(mod.get("when_modes") or {})))


def _check_graphs(mod: dict, runner: str, graphs) -> dict:
    """``graphs`` -> ``{mode: {graph, input_map}}``, every entry a graph of a
    mode the Module serves, its input map pointing into that graph."""
    if not graphs:
        return {}
    if not isinstance(graphs, dict):
        raise RecipeError("graphs is {mode: {graph, input_map}}")
    if runner != "comfy-graph":
        raise RecipeError("a graph per mode belongs to a comfy-graph Recipe")
    out: dict = {}
    for m, entry in graphs.items():
        if m not in _served(mod):
            raise RecipeError(f"graphs.{m}: Module {mod['id']!r} does not serve mode {m} "
                              f"(serves {', '.join(_served(mod))})")
        if not isinstance(entry, dict) or not isinstance(entry.get("graph"), dict) \
                or not entry.get("graph"):
            raise RecipeError(f"graphs.{m} carries its graph: {{graph, input_map}}")
        imap = entry.get("input_map") or {}
        try:
            _check_input_map(entry["graph"], imap)
        except RecipeError as exc:
            raise RecipeError(f"graphs.{m}: {exc}") from exc
        out[m] = {"graph": entry["graph"], "input_map": imap}
    return out


def _check_requests(mod: dict, runner: str, draft: dict) -> dict:
    """runtime-http: ``runtime`` named and ``requests`` ->
    ``{mode: {request, response}}``, every entry a mode the Module serves, its
    request template and response mapping valid for the Module's output kind
    (inference/runtime_http). Any other runner carries none."""
    from okuro.inference.runtime_http import RequestError, check_request, check_response

    raw = draft.get("requests")
    if runner != "runtime-http":
        if raw or draft.get("runtime"):
            raise RecipeError("runtime + requests belong to a runtime-http Recipe")
        return {}
    if draft.get("graph") or draft.get("graphs"):
        raise RecipeError("a runtime-http Recipe carries requests per mode, not a graph")
    if not str(draft.get("runtime") or "").strip():
        raise RecipeError("a runtime-http Recipe names the runtime it runs on (runtime: <name>)")
    if not isinstance(raw, dict) or not raw:
        raise RecipeError("a runtime-http Recipe carries requests {mode: {request, response}}")
    kind = (mod.get("output") or {}).get("type") or ""
    out: dict = {}
    for m, entry in raw.items():
        if m not in _served(mod):
            raise RecipeError(f"requests.{m}: Module {mod['id']!r} does not serve mode {m} "
                              f"(serves {', '.join(_served(mod))})")
        if not isinstance(entry, dict):
            raise RecipeError(f"requests.{m} is {{request, response}}")
        try:
            out[m] = {"request": check_request(entry.get("request"), f"requests.{m}.request"),
                      "response": check_response(entry.get("response"), kind,
                                                 f"requests.{m}.response")}
        except RequestError as exc:
            raise RecipeError(str(exc)) from exc
    return out


def graph_sha256(graph: Optional[dict]) -> Optional[str]:
    """The identity of a REGISTERED graph: sha256 of its canonical JSON. What
    a run records and a proof compares — never the filled, submitted graph."""
    if not graph:
        return None
    import hashlib

    blob = json.dumps(graph, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def declared_modes(rec: dict, mod: Optional[dict] = None, *, db=None) -> list[str]:
    """The modes a Recipe version says it serves: its ``modes``, or — empty —
    every mode its Module serves (modes + when-modes)."""
    if rec.get("modes"):
        return list(rec["modes"])
    mod = mod if mod is not None else get_module(rec.get("module") or "", db=db)
    return _served(mod) if mod else []


def mode_graph(rec: dict, mode: Optional[str]) -> tuple[dict, dict]:
    """``(graph, input_map)`` a run of ``mode`` uses: the mode's own entry in
    ``graphs``, else the single ``graph`` (which then serves every declared
    mode)."""
    entry = (rec.get("graphs") or {}).get(mode) if mode else None
    if entry:
        return entry.get("graph") or {}, entry.get("input_map") or {}
    return rec.get("graph") or {}, rec.get("input_map") or {}


def _mode_refusal(rid: str, mode: str, why: str, runner: str = "comfy-graph") -> str:
    if runner == "runtime-http":
        return (f"{rid} cannot run mode {mode}: {why}. Give {mode} its own request "
                f"(requests.{mode}: the request template + response mapping you author "
                f"for {mode}, written with recipes_write) or do not declare {mode}.")
    return (f"{rid} cannot run mode {mode}: {why}. Give {mode} its own graph "
            f"(graphs.{mode}: the API graph + input map you author for {mode}, "
            f"written with recipes_write) or do not declare {mode}.")


#: A request's port -> the mode input it needs (runtime-http).
_PORT_INPUT = {"image": "image", "end_image": "image", "audio": "audio", "video": "video"}


def mode_problems(rec: dict, mod: Optional[dict] = None, *, db=None) -> dict[str, str]:
    """``{mode: the store's refusal}`` for every declared mode a data-runner
    Recipe cannot run: no graph (comfy-graph) / no request (runtime-http) for
    it, or one that loads a start picture (reads a port) the mode does not
    take (it would wait on a file the run does not have). {} when every
    declared mode can run."""
    from okuro.ai_models import modes as M

    runner = rec.get("runner")
    if runner not in DATA_RUNNERS:
        return {}
    mod = mod if mod is not None else (get_module(rec.get("module") or "", db=db) or {})
    rid = rec.get("id") or mod.get("id") or "?"
    out: dict[str, str] = {}
    for m in declared_modes(rec, mod):
        if runner == "runtime-http":
            from okuro.inference.runtime_http import ports_of

            entry = (rec.get("requests") or {}).get(m)
            if not entry:
                out[m] = _mode_refusal(rid, m, "it has no request", runner)
                continue
            spec = M.get(m)
            wrong = sorted(p for p in ports_of(entry.get("request") or {})
                           if spec is not None and _PORT_INPUT[p] not in spec.inputs)
            if wrong:
                out[m] = _mode_refusal(rid, m, f"{m} takes no {', '.join(wrong)}, but its "
                                               f"request reads it", runner)
            continue
        graph, imap = mode_graph(rec, m)
        if not graph:
            out[m] = _mode_refusal(rid, m, "it has no graph")
            continue
        spec = M.get(m)
        if spec is None or "image" in spec.inputs:
            continue
        slot = next((s for s in PICTURE_SLOTS if s in imap), None)
        if slot is not None:
            out[m] = _mode_refusal(rid, m, f"{m} takes no start picture, but its graph "
                                           f"loads one (slot {slot} -> {json.dumps(imap[slot])})")
    return out


def _check_mode_graphs(mod: dict, rec: dict) -> list[str]:
    """A comfy-graph draft is refused while one declared mode cannot run —
    nor while a required port can never reach it (:func:`port_check`).
    Returns the warnings the write carries back."""
    view = {**rec, "runner": "comfy-graph"}
    problems = mode_problems(view, mod)
    refusals, warnings = port_check(view, mod)
    problems = problems or refusals
    if problems:
        raise RecipeError(next(iter(problems.values())))
    return warnings


def _check_mode_artefacts(mod: dict, rec: dict) -> list[str]:
    """A data-runner draft is refused while one declared mode cannot run —
    nor while a required port can never reach it (:func:`port_check`).
    Returns the warnings the write carries back."""
    problems = mode_problems(rec, mod)
    refusals, warnings = port_check(rec, mod)
    problems = problems or refusals
    if problems:
        raise RecipeError(next(iter(problems.values())))
    return warnings


def _media_exts() -> set[str]:
    """The extensions of the media files okuro keeps (module_runner) — what
    tells a graph value that names a FILE from a setting."""
    from okuro.media.module_runner import OUTPUT_EXTS

    return {e for exts in OUTPUT_EXTS.values() for e in exts}


def port_check(rec: dict, mod: Optional[dict]) -> tuple[dict[str, str], list[str]]:
    """``(refusals {mode: text}, warnings [text])``: where a data Recipe's
    artefact and its Module's ports do not meet (class I11, review B2 + N1).
    Only what can NEVER run is refused; what runs on the graph's own value
    is a warning the write carries back.

    * REFUSED: a REQUIRED file port of a medium the mode takes that the
      artefact does not read — every run brings that file and the run must
      refuse it (module_runner.refuse_unread_ports). The text names the port,
      the slot it needs and both ways out.
    * WARNED: an OPTIONAL port of a medium the mode takes that the artefact
      does not read (a run that brings it is refused); the artefact reads a
      file port the Module does not have, or (a graph) a slot holds a media
      FILE (by its extension) no port of the Module fills — every run uses
      the artefact's own value, a person can never bring one.

    Read from the Module row's ports (data), the graph's input map / the
    request's placeholders and the graph's own values; no node class or
    model is named. A slot the Recipe's settings fill is filled. A version
    with a driver is not judged on media-file slots (its driver may fill
    them)."""
    from okuro.ai_models import modes as M

    runner = rec.get("runner")
    if runner not in DATA_RUNNERS or not mod:
        return {}, []
    ports = file_ports(mod)
    rid, mid = rec.get("id") or "?", mod.get("id")
    names = ", ".join(sorted(ports)) or "none"
    refusals: dict[str, str] = {}
    warnings: list[str] = []
    for m in declared_modes(rec, mod):
        spec = M.get(m)
        takes = (set(spec.inputs) - {"text"}) if spec else set()
        reads = _mode_ports(rec, m, mod)
        if runner == "runtime-http":
            where = f"requests.{m}.request"
        else:
            where = (f"graphs.{m}.input_map" if (rec.get("graphs") or {}).get(m)
                     else "input_map")
        for p, ps in ports.items():
            if ps["media"] not in takes or p in reads:
                continue
            slots = port_slots(p, ps)[1]
            if runner == "runtime-http":
                bind = (f"read it — put {{{{{p}.b64}}}} (or {{{{{p}.data_uri}}}}) in {where}")
            else:
                bind = (f"bind a slot for it — add {slots[0]!r}"
                        + (f" (or {', '.join(repr(x) for x in slots[1:])})" if slots[1:] else "")
                        + f" to {where}, pointing at the node input that loads it")
            if ps.get("required"):
                refusals[m] = (
                    f"{rid} cannot run mode {m}: Module {mid}'s required port {p} "
                    f"({ps['media']}) has no slot in {where} (it needs {slots[0]!r}), so every "
                    f"run would drop the person's {ps['media']}. Either {bind}; or declare "
                    f"{m} without that port — write this Recipe without mode {m}, or for a "
                    f"Module whose {m} has no port {p}.")
                break
            warnings.append(
                f"{rid} {m}: Module {mid}'s port {p} ({ps['media']}, optional) has no slot in "
                f"{where} — a run that brings one is refused; to use it, {bind}")
        if m in refusals:
            continue
        what = "request" if runner == "runtime-http" else "graph"
        for p in sorted(reads - set(ports)):
            warnings.append(f"{rid} {m}: its {what} reads a {p} file, but Module {mid} has no "
                            f"port {p} (its file ports: {names}) — every run uses the {what}'s "
                            f"own value; a person can never bring one")
        if runner != "comfy-graph" or (rec.get("driver") or {}).get("source"):
            continue
        graph, imap = mode_graph(rec, m)
        try:
            bound = bound_input_map(graph, imap)
        except RecipeError:
            continue                                  # the marker check refuses it itself
        from okuro.inference.comfy_registry import is_switch

        for p, ps in ports.items():
            # CHAR-R: an optional port BESIDE the mode's own inputs that the
            # graph reads but cannot switch off — a run that leaves it empty
            # runs the graph's own file instead (a mode's own input port is
            # there whenever the run is that mode: mode_for)
            if ps.get("required") or p not in reads or (spec and p in spec.inputs):
                continue
            tgts = [t for s in port_slots(p, ps)[1] if s in bound
                    for t in (bound[s] if (isinstance(bound[s], list) and bound[s]
                                           and isinstance(bound[s][0], (list, tuple)))
                              else [bound[s]])]
            if tgts and not any(isinstance(t, (list, tuple)) and len(t) == 2
                                and is_switch(t[1]) for t in tgts):
                warnings.append(
                    f"{rid} {m}: Module {mid}'s optional port {p} has a slot but no switch "
                    f"target — a run that leaves it empty uses the graph's own value; add "
                    f"[node, \"@drop:<optional input>\"] to its slot so that run drops it")
        filled = {s for p, ps in ports.items() for s in port_slots(p, ps)[1]}
        filled |= {s for p in reads - set(ports) for s in port_slots(p)[1]}   # said above
        filled |= {k for q in QUALITIES
                   if isinstance((rec.get("settings") or {}).get(q), dict)
                   for k in rec["settings"][q]}
        exts = _media_exts()
        for slot in sorted(set(bound) - filled):
            t = bound[slot]
            pairs = t if (isinstance(t, list) and t and isinstance(t[0], (list, tuple))) else [t]
            v = next((v for v in (((graph.get(str(pr[0])) or {}).get("inputs") or {}).get(pr[1])
                                  for pr in pairs if isinstance(pr, (list, tuple))
                                  and len(pr) == 2)
                      if isinstance(v, str) and Path(v).suffix.lower() in exts), None)
            if v is not None:
                warnings.append(
                    f"{rid} {m}: slot {slot!r} loads a file ({v}) that no port of Module {mid} "
                    f"fills (its file ports: {names}) — every run uses the graph's own file; to "
                    f"let a person bring one, declare a port {slot!r} (modules_create ports)")
    return refusals, warnings


def port_problems(rec: dict, mod: Optional[dict]) -> dict[str, str]:
    """``{mode: refusal}`` — the refusals of :func:`port_check`."""
    return port_check(rec, mod)[0]


def artefact_sha256(rec: Optional[dict], mode: Optional[str], *, db=None) -> Optional[str]:
    """The identity of the ARTEFACT a run of ``mode`` uses — what a test run
    records and :func:`coverage` compares: a comfy-graph mode's registered
    graph (:func:`graph_sha256`); a runtime-http mode's request template +
    response mapping + the spec digest of its runtime as it runs here
    (``runtime_http.artefact_sha256``). None for a code runner."""
    if not rec:
        return None
    runner = rec.get("runner")
    if runner == "comfy-graph":
        # P2: a version's driver is part of what runs — a changed driver is
        # a new artefact, proven again; no driver: the graph alone, as before
        from okuro.inference.recipe_driver import artefact_with

        return artefact_with(graph_sha256(mode_graph(rec, mode)[0]), rec.get("driver"))
    if runner == "runtime-http":
        from okuro.inference.runtime_data import digest_of
        from okuro.inference.runtime_http import artefact_sha256 as http_sha

        entry = (rec.get("requests") or {}).get(mode) if mode else None
        if entry is None and rec.get("request"):
            entry = {"request": rec.get("request"), "response": rec.get("response")}
        return http_sha(entry, digest_of(str(rec.get("runtime") or ""), db=db))
    return None


def for_mode(rec: Optional[dict], mode: Optional[str]) -> Optional[dict]:
    """The Recipe as a run of ONE mode sees it: ``graph`` / ``input_map`` =
    that mode's (:func:`mode_graph`), plus ``served_mode`` and
    ``mode_graph_sha256`` (the registered graph a run records). Raises
    RecipeError for a mode the version does not declare, or one it has no
    graph for. ``mode=None`` is allowed only where it is unambiguous."""
    if rec is None:
        return None
    rid = f"{rec.get('id')} v{rec.get('version')}"
    graphs = rec.get("graphs") or {}
    if mode is None and graphs and not rec.get("graph"):
        if len(graphs) != 1:
            raise RecipeError(f"{rid} has a graph per mode ({', '.join(graphs)}) — "
                              f"a run names its mode")
        mode = next(iter(graphs))
    requests = rec.get("requests") or {}
    if mode is None and requests:
        if len(requests) != 1:
            raise RecipeError(f"{rid} has a request per mode ({', '.join(requests)}) — "
                              f"a run names its mode")
        mode = next(iter(requests))
    if mode and rec.get("modes") and mode not in rec["modes"]:
        raise RecipeError(f"{rid} does not declare mode {mode} "
                          f"(declares {', '.join(rec['modes'])})")
    if rec.get("runner") == "runtime-http":
        entry = requests.get(mode) if mode else None
        if not entry:
            raise RecipeError(_mode_refusal(rid, mode or "?", "it has no request",
                                            "runtime-http"))
        view = {**rec, "request": entry["request"], "response": entry["response"],
                "served_mode": mode, "mode_graph_sha256": None}
        view["mode_artefact_sha256"] = artefact_sha256(view, mode)
        return view
    graph, imap = mode_graph(rec, mode)
    is_graph = rec.get("runner") == "comfy-graph"
    if is_graph and not graph:
        raise RecipeError(_mode_refusal(rid, mode or "?", "it has no graph"))
    if not is_graph:
        return {**rec, "graph": rec.get("graph"), "input_map": rec.get("input_map") or {},
                "served_mode": mode, "mode_graph_sha256": None}
    try:
        # P2: a marker binds at load — the run fills node ids; the map as
        # written stays beside it, to bind a graph the driver hands back
        bound = bound_input_map(graph, imap)
    except RecipeError as exc:
        raise RecipeError(f"{rid}: {exc}") from exc
    view = {**rec, "graph": graph, "input_map": bound, "input_bindings": imap,
            "served_mode": mode, "mode_graph_sha256": graph_sha256(graph)}
    if (rec.get("driver") or {}).get("sha256"):
        view["mode_artefact_sha256"] = artefact_sha256(view, mode)
    return view


#: The ``meta.run`` keys that name the artefact a run proves: the registered
#: graph (comfy-graph) or the request artefact (runtime-http). run_record.
#: build_run carries them into the stored record.
PROOF_KEYS = ("recipe_graph_sha256", "recipe_artefact_sha256")


def proof_meta(view: Optional[dict]) -> dict:
    """What a run of a :func:`for_mode` view records in ``meta.run`` so a
    test run can prove the mode later: ``mode`` + ``recipe_graph_sha256``
    (a graph) or ``recipe_artefact_sha256`` (a runtime-http request)."""
    if not view:
        return {}
    if view.get("runner") == "runtime-http":
        return {"mode": view.get("served_mode"),
                "recipe_artefact_sha256": view.get("mode_artefact_sha256")}
    # P2: a version with a driver proves graph + driver (artefact_sha256)
    return {"mode": view.get("served_mode"),
            "recipe_graph_sha256": view.get("mode_graph_sha256"),
            **({"recipe_artefact_sha256": view["mode_artefact_sha256"]}
               if view.get("mode_artefact_sha256") else {})}


# --- test runs ----------------------------------------------------------------

def add_test_run(recipe_id: str, version: int, run: dict, *, db=None,
                 created_by: Optional[str] = None) -> dict:
    """``recipes_add_test_run``: append one run a version was tested with.

    ``run["batch"]`` links a whole compare batch (the compare group id, R5):
    its results are found by :func:`verdicts` (``batch=``) — the run row
    names the batch, it does not copy the list of results.

    WHICH mode and WHICH registered graph the run proves is read from the
    run's own record — the Made item (``asset_id``) or the batch's items,
    ``meta.run.mode`` / ``recipe_graph_sha256`` written by the runner — never
    taken from the caller: a ``mode`` / ``graph_sha256`` the caller passes is
    only checked against that record (a contradiction is refused) and, with
    no record at all, kept as an unproven claim. A draft becomes ``tested``
    (immutable) only when EVERY declared mode is proven (:func:`coverage`);
    until then it stays a draft and the result says which mode is missing
    (``coverage.refusal``)."""
    d = _db(db)
    rec = get(recipe_id, version, db=d)
    if rec is None:
        raise RecipeError(f"{recipe_id} has no version {version}")
    run = dict(run or {})
    verdict = run.get("verdict")
    if verdict not in (None, "keep", "reject"):
        raise RecipeError("verdict is keep, reject or empty")
    quality = run.get("quality")
    if quality not in (None, *QUALITIES):
        raise RecipeError(f"quality is {' or '.join(QUALITIES)}")
    mode, sha, proof = _run_proof(d, rec, run)
    tid = f"rtr-{uuid.uuid4().hex[:12]}"
    with d.write():
        d.execute(
            "INSERT INTO recipe_test_runs (id, recipe_id, version, asset_id, quality, checks, "
            "measured, verdict, comment, created_by, batch, mode, graph_sha256, proof) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (tid, recipe_id, int(version), run.get("asset_id"), quality,
             json.dumps(run.get("checks") or {}), json.dumps(run.get("measured") or {}),
             verdict, run.get("comment"), created_by or run.get("created_by"),
             run.get("batch"), mode, sha, proof))
    cov = coverage(recipe_id, int(version), db=d)
    if rec["status"] == DRAFT and not cov["missing"]:
        with d.write():
            d.execute("UPDATE recipes SET status = 'tested', tested_at = ? "
                      "WHERE id = ? AND version = ? AND status = 'draft'",
                      (_now(), recipe_id, int(version)))
    row = d.fetchone("SELECT * FROM recipe_test_runs WHERE id = ?", (tid,))
    out = _run_shape(row)
    out["recipe_status"] = (get(recipe_id, int(version), db=d) or {}).get("status")
    out["coverage"] = cov
    return out


def reproof_runs(*, db=None) -> list[dict]:
    """One-off backfill (isolated-try-proof, 2026-11-02): every test run recorded
    with proof "none" for a batch whose items exist where they were written
    (ai_models.run_results — e.g. an isolated Try's store, which the proof
    read past until then) gets its mode / graph proof recomputed from those
    items; a draft whose declared modes are then all proven becomes tested,
    exactly as :func:`add_test_run` does. Store reads only — nothing shown,
    no unlocked session. Returns ``[{run, recipe, version, proof, mode,
    status}]`` (a run whose items contradict it: ``error``)."""
    d = _db(db)
    rows = d.fetchall("SELECT * FROM recipe_test_runs WHERE proof = ? AND batch IS NOT NULL "
                      "AND batch != '' ORDER BY created_at, id", (PROOF_NONE,))
    out: list[dict] = []
    touched: set = set()
    for row in rows:
        row = dict(row)
        rec = get(row["recipe_id"], int(row["version"]), db=d)
        if rec is None:
            continue
        try:
            mode, sha, proof = _run_proof(d, rec, {"batch": row["batch"],
                                                   "asset_id": row.get("asset_id")})
        except RecipeError as exc:
            out.append({"run": row["id"], "recipe": rec["id"], "version": int(rec["version"]),
                        "error": str(exc)})
            continue
        if proof == PROOF_NONE:
            continue
        with d.write():
            d.execute("UPDATE recipe_test_runs SET mode = ?, graph_sha256 = ?, proof = ? "
                      "WHERE id = ? AND proof = ?", (mode, sha, proof, row["id"], PROOF_NONE))
        touched.add((rec["id"], int(rec["version"])))
        out.append({"run": row["id"], "recipe": rec["id"], "version": int(rec["version"]),
                    "proof": proof, "mode": mode})
    for rid, ver in sorted(touched):
        rec = get(rid, ver, db=d)
        if rec and rec["status"] == DRAFT and not coverage(rid, ver, db=d)["missing"]:
            with d.write():
                d.execute("UPDATE recipes SET status = 'tested', tested_at = ? "
                          "WHERE id = ? AND version = ? AND status = 'draft'", (_now(), rid, ver))
        status = (get(rid, ver, db=d) or {}).get("status")
        for o in out:
            if (o["recipe"], o["version"]) == (rid, ver):
                o["status"] = status
    return out


def _evidence(d, recipe_id: str, version: int, *, asset_id: Optional[str] = None,
              batch: Optional[str] = None) -> list[dict]:
    """What the runner recorded for the Made item(s) of one run: per item
    ``{asset_id, recipe_id, version, mode, graph_sha256}`` from ``meta.run``.
    An asset id → that item (whatever Recipe it names); a batch → the items
    of THIS version in that compare group. [] when there is no such record.
    The items are read where they were written (ai_models.run_results): an
    isolated Try's results sit in its isolation's store, not in okuro.db."""
    from okuro.ai_models import run_results

    try:
        if asset_id:
            rows = run_results.query("SELECT id, meta FROM assets WHERE id = ?", (asset_id,),
                                     db=d)
        elif batch:
            rows = run_results.query(
                "SELECT id, meta FROM assets WHERE json_extract(meta, '$.run.recipe_id') = ? "
                "AND json_extract(meta, '$.run.recipe_version') = ? "
                "AND json_extract(meta, '$.recipe.settings.compare') = ? ORDER BY created_at, id",
                (recipe_id, int(version), batch), db=d)
        else:
            return []
    except Exception as exc:  # noqa: BLE001 — no asset store: no record
        log.debug("test-run evidence unavailable: %s", exc)
        return []
    out = []
    for r in rows:
        run = (_loads(r["meta"], {}) or {}).get("run") or {}
        if not run.get("recipe_id"):
            continue
        out.append({"asset_id": r["id"], "recipe_id": run.get("recipe_id"),
                    "version": run.get("recipe_version"), "mode": run.get("mode"),
                    "graph_sha256": run.get("recipe_artefact_sha256")
                    or run.get("recipe_graph_sha256")})
    return out


def _run_proof(d, rec: dict, run: dict) -> tuple[Optional[str], Optional[str], str]:
    """``(mode, graph_sha256, proof)`` a new test run row records. Refuses a
    Made item of another Recipe version, and a caller's mode / graph that the
    record contradicts."""
    rid, ver = rec["id"], int(rec["version"])
    ev = _evidence(d, rid, ver, asset_id=run.get("asset_id"), batch=run.get("batch"))
    for e in ev:
        if (e["recipe_id"], e["version"]) != (rid, ver):
            raise RecipeError(f"Made item {e['asset_id']} is a run of {e['recipe_id']} "
                              f"v{e['version']}, not {rid} v{ver} — it proves nothing here")
    claimed_mode, claimed_sha = run.get("mode"), run.get("graph_sha256")
    if not ev:
        return claimed_mode, claimed_sha, PROOF_NONE
    if claimed_mode and all(e["mode"] != claimed_mode for e in ev):
        raise RecipeError(f"the run's record says mode {', '.join(sorted({str(e['mode']) for e in ev}))}, "
                          f"not {claimed_mode}")
    if claimed_sha and all(e["graph_sha256"] != claimed_sha for e in ev):
        raise RecipeError(f"the run's record names graph "
                          f"{', '.join(sorted({str(e['graph_sha256'])[:12] for e in ev}))}, "
                          f"not {str(claimed_sha)[:12]}")
    pairs = list(dict.fromkeys((e["mode"], e["graph_sha256"]) for e in ev))
    mode, sha = pairs[0] if len(pairs) == 1 else (None, None)
    return mode, sha, PROOF_ASSET if run.get("asset_id") else PROOF_BATCH


def passing(row: dict) -> bool:
    """A run that executed and was not judged a failure: no reject verdict,
    no automatic check that came back False. The ONE rule — coverage counts
    these, and the acceptance job's golden set is built from them."""
    checks = row.get("checks") or {}
    return row.get("verdict") != "reject" and not any(
        v is False for v in (checks.values() if isinstance(checks, dict) else []))


def _proofs_of(d, rec: dict, row: dict, declared: list[str],
               want: dict) -> Iterable[tuple[str, Optional[str], str]]:
    """``(mode, graph_sha256, source)`` a stored run row proves.

    * a row from before migration 196 (``proof`` NULL) on a single-graph
      version declaring ONE mode: that mode on that graph (``legacy``) — it
      could not have run another; never for a version declaring several;
    * a batch row: re-read from the batch's items (a batch may hold modes);
    * an asset row: its recorded mode + graph;
    * an item recorded before runs carried their graph (no sha) of a
      single-graph version: the version's graph (``pin`` — a pinned run of
      that version ran it); a version with a graph per mode needs the sha."""
    by_request = rec.get("runner") == "runtime-http"     # proven by its recorded sha only
    if row.get("proof") is None:
        if len(declared) == 1 and not rec.get("graphs") and not by_request:
            yield declared[0], want.get(declared[0]), "legacy"
        return
    if row["proof"] == PROOF_BATCH:
        items = _evidence(d, rec["id"], int(rec["version"]), batch=row.get("batch"))
    elif row["proof"] == PROOF_ASSET:
        items = [{"mode": row.get("mode"), "graph_sha256": row.get("graph_sha256")}]
    else:
        return
    for e in items:
        m = e.get("mode") or (declared[0] if len(declared) == 1 else None)
        if not m:
            continue
        sha = e.get("graph_sha256")
        if sha is None and not rec.get("graphs") and not by_request:
            yield m, want.get(m), "pin"
        else:
            yield m, sha, row["proof"]


def coverage(recipe_id: str, version: int, *, db=None) -> dict:
    """Is every mode this version declares PROVEN — a passing test run in that
    mode, on that mode's own registered graph (its sha256)?

    ``{recipe_id, version, declared, graphs: {mode: sha256}, proven: {mode:
    {run, proof, graph_sha256}}, missing, runs, refusal}``; ``refusal`` is the
    contract's own sentence (None when complete) — promotion quotes it."""
    d = _db(db)
    rec = get(recipe_id, int(version), db=d)
    if rec is None:
        raise RecipeError(f"{recipe_id} has no version {version}")
    declared = declared_modes(rec, db=d)
    # the artefact each mode must be proven on: its graph / its request (+ runtime)
    expected = {m: artefact_sha256(rec, m, db=d) for m in declared}
    runs = test_runs(recipe_id, int(version), db=d)
    proven: dict = {}
    seen: dict = {}
    for row in runs:
        if not passing(row):
            continue
        for m, sha, source in _proofs_of(d, rec, row, declared, expected):
            seen.setdefault(m, set()).add(sha)
            if m in expected and m not in proven and (expected[m] is None or sha == expected[m]):
                proven[m] = {"run": row["id"], "proof": source, "graph_sha256": sha}
    missing = [m for m in declared if m not in proven]
    out = {"recipe_id": recipe_id, "version": int(version), "declared": declared,
           "graphs": expected, "proven": proven, "missing": missing, "runs": len(runs),
           "refusal": None,
           # P4 — shown beside the proof, never counted as one
           "dry_validation": {m: v["state"] for m, v in dry_validation(rec, db=d).items()}}
    if missing:
        out["refusal"] = coverage_refusal(out, seen, what=("request" if rec.get("runner")
                                                           == "runtime-http" else "graph"))
    return out


#: The words every refusal for an unproven mode starts with — a reviewer, a
#: brief and a test find the contract's sentence by it.
MODE_NOT_PROVEN = "MODE NOT PROVEN"


def coverage_refusal(cov: dict, seen: Optional[dict] = None, *, what: str = "graph") -> str:
    """The contract's sentence for a version with an unproven declared mode.
    ``what`` = the artefact a mode is proven on: graph | request."""
    seen = seen or {}
    parts = []
    noun = what
    for m in cov["missing"]:
        sha = cov["graphs"].get(m)
        ran = sorted(str(s)[:12] for s in seen.get(m, ()) if s and s != sha)
        what = (f"a {m} run ran {noun} {', '.join(ran)}, not this version's" if ran
                else f"no passing run in {m}")
        parts.append(f"{m} (registered {noun} {str(sha)[:12]}: {what})" if sha
                     else f"{m} ({what})")
    return (f"{MODE_NOT_PROVEN} — {cov['recipe_id']} v{cov['version']} declares "
            f"{', '.join(cov['declared'])}; no passing test run proves {'; '.join(parts)}. "
            f"A mode is proven only by a Made item THIS version made in that mode (a pinned "
            f"test run: test_batch items without a start picture for a mode that takes none, "
            f"with one for a mode that does); a run on any other {noun} proves nothing. Run the "
            f"missing mode(s) and record the run again, or write a version that does not "
            f"declare them.")


def _run_shape(row) -> dict:
    d = dict(row)
    d["checks"] = _loads(d.get("checks"), {})
    d["measured"] = _loads(d.get("measured"), {})
    return d


def test_runs(recipe_id: str, version: Optional[int] = None, *, db=None) -> list[dict]:
    sql, args = "SELECT * FROM recipe_test_runs WHERE recipe_id = ?", [recipe_id]
    if version is not None:
        sql += " AND version = ?"
        args.append(int(version))
    return [_run_shape(r) for r in _db(db).fetchall(sql + " ORDER BY created_at, id",
                                                    tuple(args))]


# --- golden sets + feedback log (P3a, migration 228) -----------------------------
#
# The golden set is the yardstick the ACCEPTANCE job (okuro.jobs.acceptance)
# measures a version against: fixed inputs + seeds + the words the model got,
# recorded once. Built by acceptance.build_golden from the store's own test
# records — never from a caller's list — and written here only. It never
# moves silently: a second write needs a reason and every write is an event.

#: schema of ``recipes.golden``
GOLDEN_SCHEMA = 1
#: ``recipe_events`` kind of a golden set write
GOLDEN_SET = "golden_set"
#: who writes ``feedback_log`` rows: the acceptance job, the owner's verdict
#: (P3c), a judge
FEEDBACK_SOURCES = ("acceptance", "owner", "judge")


def check_golden(golden) -> None:
    """The shape every golden set has (RecipeError naming what is wrong):
    ``{schema, recipe_id, recipe_version, inputs: [{n, seed, quality, sent,
    words | image, ...}]}``."""
    if not isinstance(golden, dict) or golden.get("schema") != GOLDEN_SCHEMA:
        raise RecipeError(f"a golden set is an object with schema {GOLDEN_SCHEMA}")
    inputs = golden.get("inputs")
    if not isinstance(inputs, list) or not inputs:
        raise RecipeError("a golden set has at least one input")
    for i, it in enumerate(inputs):
        if not isinstance(it, dict):
            raise RecipeError(f"golden input {i + 1} is not an object")
        if not isinstance(it.get("seed"), int) or isinstance(it.get("seed"), bool):
            raise RecipeError(f"golden input {i + 1}: seed must be an integer")
        if it.get("quality") not in QUALITIES:
            raise RecipeError(f"golden input {i + 1}: quality is {' or '.join(QUALITIES)}")
        if not isinstance(it.get("sent"), str):
            raise RecipeError(f"golden input {i + 1}: the words the model got (sent) are "
                              "recorded once, as text")
        if not (str(it.get("words") or "").strip() or it.get("image")):
            raise RecipeError(f"golden input {i + 1} needs words or a start picture")


def set_golden(recipe_id: str, version: int, golden: dict, *, replace: str = "",
               actor: str = "okuro-acceptance", db=None) -> dict:
    """Store ``golden`` as the version's golden set and return it.

    Refused when the set names another version, or when the version already
    has one and ``replace`` (the reason) is empty. One ``recipe_events`` row
    (kind ``golden_set``, decision_ref ``golden:<batches>``) per write."""
    d = _db(db)
    rec = get(recipe_id, int(version), db=d)
    if rec is None:
        raise RecipeError(f"{recipe_id} has no version {version}")
    check_golden(golden)
    if (golden.get("recipe_id"), golden.get("recipe_version")) != (recipe_id, int(version)):
        raise RecipeError(f"this golden set is for {golden.get('recipe_id')} "
                          f"v{golden.get('recipe_version')}, not {recipe_id} v{version}")
    old = rec.get("golden") or {}
    if old and not str(replace or "").strip():
        raise RecipeError(f"{recipe_id} v{version} already has a golden set (built "
                          f"{old.get('built_at')}) — a golden set never moves silently: "
                          "give the reason to replace it")
    batches = list((golden.get("built_from") or {}).get("batches") or [])
    event = {"inputs": len(golden["inputs"]), "built_from": golden.get("built_from") or {},
             "sha256": golden_sha256(golden),
             **({"replaced": {"built_at": old.get("built_at"), "why": str(replace)}}
                if old else {})}
    with d.write():
        d.execute("UPDATE recipes SET golden = ? WHERE id = ? AND version = ?",
                  (_golden_json(golden), recipe_id, int(version)))
        d.execute("INSERT INTO recipe_events (recipe_id, version, kind, decision_ref, actor, "
                  "surface, decision) VALUES (?, ?, ?, ?, ?, 'code', ?)",
                  (recipe_id, int(version), GOLDEN_SET,
                   "golden:" + (",".join(batches) or "none"), actor, json.dumps(event)))
    return (get(recipe_id, int(version), db=d) or {}).get("golden") or {}


def _golden_json(golden: dict) -> str:
    return json.dumps(golden, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def golden_sha256(golden: dict) -> str:
    """The sha256 of a golden set's canonical JSON — what its ``golden_set``
    event records, so a column changed behind set_golden's back is seen."""
    import hashlib

    return hashlib.sha256(_golden_json(golden).encode("utf-8")).hexdigest()


def golden_written_sha256(recipe_id: str, version: int, *, db=None) -> Optional[str]:
    """The sha256 the LAST ``golden_set`` event of this version recorded
    (None: no event — no golden set was ever written through set_golden)."""
    row = _db(db).fetchone("SELECT decision FROM recipe_events WHERE recipe_id = ? AND "
                           "version = ? AND kind = ? ORDER BY id DESC LIMIT 1",
                           (recipe_id, int(version), GOLDEN_SET))
    return (_loads(row["decision"], {}) or {}).get("sha256") if row else None


def add_feedback(recipe_id: str, version: int, *, source: str, kind: str, words: str = "",
                 detail: Optional[dict] = None, ref: Optional[str] = None,
                 created_by: Optional[str] = None, db=None) -> dict:
    """Append one ``feedback_log`` row (never updated, never deleted) and
    return it."""
    if source not in FEEDBACK_SOURCES:
        raise RecipeError(f"feedback source is one of {', '.join(FEEDBACK_SOURCES)}")
    if not str(kind or "").strip():
        raise RecipeError("feedback needs a kind")
    d = _db(db)
    if get(recipe_id, int(version), db=d) is None:
        raise RecipeError(f"{recipe_id} has no version {version}")
    fid = f"fbl-{uuid.uuid4().hex[:12]}"
    with d.write():
        d.execute("INSERT INTO feedback_log (id, recipe_id, version, source, kind, words, "
                  "detail, ref, created_by) VALUES (?,?,?,?,?,?,?,?,?)",
                  (fid, recipe_id, int(version), source, str(kind), str(words or ""),
                   json.dumps(detail or {}, default=str), ref, created_by))
    return _feedback_shape(d.fetchone("SELECT * FROM feedback_log WHERE id = ?", (fid,)))


def _feedback_shape(row) -> dict:
    out = dict(row)
    out["detail"] = _loads(out.get("detail"), {})
    return out


def feedback(recipe_id: str, version: Optional[int] = None, *, db=None) -> list[dict]:
    """The feedback rows of a Recipe (one version, or all), oldest first."""
    sql, args = "SELECT * FROM feedback_log WHERE recipe_id = ?", [recipe_id]
    if version is not None:
        sql += " AND version = ?"
        args.append(int(version))
    return [_feedback_shape(r) for r in _db(db).fetchall(sql + " ORDER BY created_at, rowid",
                                                         tuple(args))]


# --- verdicts (R5) ----------------------------------------------------------------

def verdicts(recipe_id: str, version: Optional[int] = None, *, batch: Optional[str] = None,
             db=None, assets_db=None) -> list[dict]:
    """Per result of a Recipe: the owner's verdict and what ran.

    A QUERY over the asset store — every asset whose ``meta.run`` names this
    Recipe (and ``version``, when given) — never a copied list, so a rating
    or comment added later is in the next read. ``batch`` = one compare
    group (``meta.recipe.settings.compare``). Each row: asset id, version,
    words, start picture, seed, quality, rating (+1/-1/None), comment,
    executed settings (from the submitted graph), output facts, pinned.
    ``assets_db``: the store the results sit in when it is not okuro.db — an
    isolation's, for a Try made inside it (golive.results_store)."""
    clauses = ["json_extract(meta, '$.run.recipe_id') = ?"]
    args: list = [recipe_id]
    if version is not None:
        clauses.append("json_extract(meta, '$.run.recipe_version') = ?")
        args.append(int(version))
    if batch:
        clauses.append("json_extract(meta, '$.recipe.settings.compare') = ?")
        args.append(batch)
    rows = (assets_db if assets_db is not None else _db(db)).fetchall(
        "SELECT id, kind, meta, created_at FROM assets WHERE " + " AND ".join(clauses)
        + " ORDER BY created_at, id", tuple(args))
    out = []
    modules: dict = {}                       # the Module rows of these results, read once
    for r in rows:
        meta = _loads(r["meta"], {})
        run, req = meta.get("run") or {}, meta.get("recipe") or {}
        settings = req.get("settings") or {}
        out.append({
            "asset_id": r["id"], "kind": r["kind"],
            "url": f"/api/assets/media/{r['id']}/file",
            "recipe_id": run.get("recipe_id"), "version": run.get("recipe_version"),
            "pinned": bool(run.get("pinned")),
            "words": req.get("words") or meta.get("prompt"),
            "image": settings.get("image"), "settings": settings, "seed": req.get("seed"),
            "quality": run.get("quality") or req.get("quality"),
            "batch": settings.get("compare"),
            "rating": meta.get("rating"), "comment": meta.get("comment"),
            "executed": run.get("executed") or {}, "output": run.get("output") or {},
            # the knobs the run was asked for ({"seconds": 9} — a test run's
            # format values too): what the verdict page shows as the length
            "user_params": run.get("user_params") if isinstance(run.get("user_params"), dict)
            else {},
            # the same, in plain words ("9 seconds · 3 hops"; None = made at the
            # Recipe's own default) — media/run_format, the ONE reader every
            # page that shows this result reads
            "format_label": _format_label(run, modules, _db(db)),
            "mismatch": run.get("mismatch") or [], "made_at": req.get("made_at") or r["created_at"],
            "wall_s": req.get("wall_s"),
            # the run's prompt step — {words, sent, translated[, translator]}
            # (okuro-produce P2); {} for a run recorded before it
            "prompt": run.get("prompt") if isinstance(run.get("prompt"), dict) else {},
        })
    return out


def _format_label(run: dict, modules: dict, d) -> Optional[str]:
    """``media.run_format.label`` of one run record, its Module row read once
    per ``modules`` (a display path: a store that cannot say gives no label)."""
    try:
        from okuro.media import run_format

        mid = str(run.get("module") or str(run.get("recipe_id") or "").split("/", 1)[0])
        if mid not in modules:
            modules[mid] = get_module(mid, db=d) if mid else None
        return run_format.label(run, modules[mid])
    except Exception as exc:  # noqa: BLE001 — a label never breaks the verdicts
        log.debug("no format label: %s", exc)
        return None


# --- decisions ------------------------------------------------------------------

def _tasks_dir() -> Path:
    from okuro.db.engine import okuro_home

    root = Path(os.environ.get("OKURO_ROOT", str(okuro_home() / "orchestrator")))
    return root / "tasks"


def owner_token(surface: str) -> str:
    """The decision_ref an owner surface (API with the master token / CLI)
    records for the owner's own action."""
    if surface not in OWNER_SURFACES:
        raise DecisionRefused(f"{surface!r} is not an owner surface")
    return f"owner:{surface}:{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}"


#: Decisions a Try-started v3 run's Try makes itself (owner D1 (b)).
TRY_PURPOSES = ("module_create", "module_ports")


def check_decision_ref(decision_ref: str, *, surface: str = "mcp",
                       tasks_dir: Optional[Path] = None, purpose: str = "any",
                       recipe: Optional[tuple] = None, module_id: str = "",
                       request_id: str = "", caller_task_id: str = "") -> dict:
    """Verify a decision and return what it decided.

    ``gate:<task_id>/<gate_id>`` — the gate must exist and be RESOLVED (a
    skipped or pending gate is not a decision), and (B1, item 4) its answer
    must authorise ``purpose`` — ``orchestrator.authority.check_gate_decision``:
    the OWNER's own answer (decision record), not stop, at the current plan
    revision; for ``set_live`` a make-live answer about exactly ``recipe`` =
    (recipe_id, version); for ``module_live`` one about a Recipe of
    ``module_id``; for ``module_create``/``module_ports`` a download or
    make-live answer about the same request. ``record`` (an audit row that
    moves nothing) accepts any resolved gate. ``caller_task_id`` = the task of
    the orchestrator part delivering the ref: another task's answer is refused.
    ``owner:<surface>:<when>`` — accepted only when the CALLER is that owner
    surface (api/cli): an MCP caller cannot speak for the owner.
    No ref (or ``try:<request>``) for ``module_create`` / ``module_ports``
    from a part of a Try-started v3 run — the Try is the decision
    (``authority.try_basis``, owner D1 (b): a new Module goes live WITH the
    verdict; a draft is invisible to Make until then). A new Module answers
    the run's own request only; a draft's ports any Try run may fill. Raises
    :class:`DecisionRefused`."""
    ref = str(decision_ref or "").strip()
    if purpose in TRY_PURPOSES and (not ref or ref.startswith("try:")):
        from okuro.orchestrator.authority import try_basis

        basis = try_basis(caller_task_id, Path(tasks_dir) if tasks_dir is not None
                          else _tasks_dir(),
                          request_id if purpose == "module_create" else "")
        if basis is not None:
            return {"kind": "try", **basis}
    if ref.startswith("gate:"):
        body = ref[len("gate:"):]
        if "/" not in body:
            raise DecisionRefused("a gate decision_ref is gate:<task_id>/<gate_id>")
        task_id, gate_id = body.split("/", 1)
        from okuro.orchestrator.authority import AuthorityRefused, check_gate_decision
        from okuro.orchestrator.state import load_task

        tdir = Path(tasks_dir) if tasks_dir is not None else _tasks_dir()
        if not task_id or not (tdir / task_id).exists():
            raise DecisionRefused(f"no orchestrator task {task_id!r}")
        task = load_task(task_id, tdir)
        from okuro.orchestrator import golive
        from okuro.orchestrator.gate_identity import gate_of

        # The gate the id names now: a re-plan may have left older gates
        # under the same id, and their answers are not this gate's.
        gate = gate_of(task, gate_id)
        if gate is None:
            raise DecisionRefused(f"task {task_id} has no gate {gate_id!r}")
        # Go-live per Recipe: one Recipe's answer counts while the
        # question still waits on the others (check_gate_decision then
        # takes the answer about exactly that Recipe).
        if gate.status != "resolved" and not (
                gate.status == "pending" and golive.applies(gate)
                and golive.has_answers(gate)):
            raise DecisionRefused(f"gate {gate_id} is {gate.status}, not resolved")
        try:
            record = check_gate_decision(task, gate, purpose=purpose, recipe=recipe,
                                         module_id=module_id, request_id=request_id or "",
                                         caller_task_id=caller_task_id or "")
        except AuthorityRefused as exc:
            raise DecisionRefused(str(exc)) from exc
        label = next((o.label for o in gate.options
                      if o.id == gate.selected_option_id), "")
        out = {"kind": "gate", "task_id": task_id, "gate_id": gate_id,
               "selected_option_id": gate.selected_option_id, "label": label,
               "rationale": gate.selected_rationale, "resolved_at": gate.resolved_at}
        if record:
            out.update(actor=record.get("actor"), answer_surface=record.get("surface"),
                       rev=record.get("rev"), invariant=record.get("invariant"),
                       subject_hash=record.get("subject_hash"))
        return out
    if ref.startswith("owner:"):
        parts = ref.split(":", 2)
        if surface not in OWNER_SURFACES:
            raise DecisionRefused("an owner action token is accepted only from the owner's "
                                  "own surface (web UI / API with the master token / CLI), "
                                  "never from an agent")
        if len(parts) < 3 or parts[1] != surface:
            raise DecisionRefused(f"owner token {ref!r} was not issued by surface {surface!r}")
        return {"kind": "owner", "surface": surface, "at": parts[2]}
    raise DecisionRefused("set_live needs decision_ref gate:<task_id>/<gate_id> "
                          "(a resolved gate) or the owner's own action")


def set_live(recipe_id: str, version: int, decision_ref: str, *, surface: str = "mcp",
             actor: str = "", db=None, tasks_dir: Optional[Path] = None,
             caller_task_id: str = "") -> dict:
    """``recipes_set_live``: make ``version`` the live Recipe of its
    (module, model_ref). Refused unless ``decision_ref`` verifies (see
    :func:`check_decision_ref`) and the version has been tested — EVERY
    mode it declares proven on its own graph (:func:`coverage`; the refusal
    names the missing mode). The previous
    live version is retired in the same transaction; one event row records
    the decision — who (``actor``), how (``surface``), the decision and the
    previous live version. ``surface`` is asserted by the IN-PROCESS caller
    that authenticated the request (the MCP handler always says ``mcp``; the
    HTTP handler says ``api`` only after proving the master token)."""
    d = _db(db)
    rec = get(recipe_id, version, db=d)
    if rec is None:
        raise RecipeError(f"{recipe_id} has no version {version}")
    if rec["status"] == LIVE:
        return rec
    cov = coverage(recipe_id, int(version), db=d)
    if rec["status"] == DRAFT and not cov["runs"]:
        raise RecipeError(f"{recipe_id} v{version} is a draft — test it first")
    if cov["missing"]:
        raise RecipeError(cov["refusal"])
    decision = check_decision_ref(decision_ref, surface=surface, tasks_dir=tasks_dir,
                                  purpose="set_live", recipe=(recipe_id, int(version)),
                                  caller_task_id=caller_task_id)
    mod = get_module(rec["module"], db=d)
    with d.write():
        if mod is not None and mod["status"] == DRAFT:
            # R7: keeping the first Recipe of a DRAFT Module is the decision
            # that makes the Module live too — same decision, same transaction.
            _module_live_in_tx(d, rec["module"], decision_ref, actor, surface,
                               {**decision, "with_recipe": f"{recipe_id}@v{int(version)}"})
        if rec["status"] == DRAFT:
            # proven in every mode after a rewrite (no run recorded since):
            # the proof is what testing means — tested on the way to live
            d.execute("UPDATE recipes SET status = 'tested', tested_at = ? WHERE id = ? "
                      "AND version = ? AND status = 'draft'", (_now(), recipe_id, int(version)))
        prev = d.fetchone("SELECT version FROM recipes WHERE module = ? AND model_ref = ? "
                          "AND status = 'live'", (rec["module"], rec["model_ref"]))
        prev_v = prev["version"] if prev else None
        if prev is not None:
            d.execute("UPDATE recipes SET status = 'retired' WHERE module = ? AND "
                      "model_ref = ? AND status = 'live'", (rec["module"], rec["model_ref"]))
        d.execute("UPDATE recipes SET status = 'live', live_at = ? WHERE id = ? AND version = ?",
                  (_now(), recipe_id, int(version)))
        d.execute("INSERT INTO recipe_events (recipe_id, version, kind, decision_ref, actor, "
                  "surface, decision, previous_live) VALUES (?, ?, 'set_live', ?, ?, ?, ?, ?)",
                  (recipe_id, int(version), decision_ref, actor or surface, surface,
                   json.dumps(decision), prev_v))
    return get(recipe_id, version, db=d)


def record_gate_decision(recipe_id: str, version: int, decision_ref: str, *,
                         effect: str = "", actor: str = "orchestrator-gate",
                         db=None, tasks_dir: Optional[Path] = None) -> int:
    """O7 — one ``recipe_events`` row (kind ``decision``) for a resolved
    orchestrator gate whose subject is this Recipe version: what was picked,
    the rationale and the gate id, copied from the gate by
    :func:`check_decision_ref` (so only a RESOLVED gate can write one). Moves
    nothing — the live pointer moves only through :func:`set_live`. Returns
    the event id."""
    d = _db(db)
    if get(recipe_id, int(version), db=d) is None:
        raise RecipeError(f"{recipe_id} has no version {version}")
    decision = check_decision_ref(decision_ref, surface="orchestrator", tasks_dir=tasks_dir,
                                  purpose="record")
    if decision.get("kind") != "gate":
        raise DecisionRefused("a recipe decision event names a gate, not an owner token")
    if effect:
        decision["effect"] = effect
    with d.write():
        cur = d.execute("INSERT INTO recipe_events (recipe_id, version, kind, decision_ref, "
                        "actor, surface, decision) VALUES (?, ?, 'decision', ?, ?, "
                        "'orchestrator', ?)",
                        (recipe_id, int(version), decision_ref, actor, json.dumps(decision)))
    rid = getattr(cur, "lastrowid", None)
    if rid is None:
        row = d.fetchone("SELECT MAX(id) AS id FROM recipe_events WHERE recipe_id = ? "
                         "AND version = ? AND kind = 'decision'", (recipe_id, int(version)))
        rid = row["id"] if row else 0
    return int(rid or 0)


def events(recipe_id: Optional[str] = None, *, kind: Optional[str] = None,
           limit: int = 200, db=None) -> list[dict]:
    """Decision events — every live switch with who/how/what/previous live.
    Filter by recipe and/or kind (set_live | seed_legacy | decision); newest last."""
    clauses, args = [], []
    if recipe_id:
        clauses.append("recipe_id = ?")
        args.append(recipe_id)
    if kind:
        clauses.append("kind = ?")
        args.append(kind)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    out = []
    for r in _db(db).fetchall(f"SELECT * FROM (SELECT * FROM recipe_events{where} "
                              f"ORDER BY id DESC LIMIT ?) ORDER BY id",
                              (*args, int(limit))):
        e = dict(r)
        e["decision"] = _loads(e.get("decision"), {})
        out.append(e)
    return out


# --- deleting a draft (owner / maintainer only) ------------------------------------
#
# A draft that never became anything (a from-scratch onboarding test, a wrong
# model) is removed by the owner, never by an agent: refused from a task
# process (the product guard's marker) and no MCP tool calls it. Only a version
# NOTHING uses goes: a test run, a Made item it made, a Make / test_batch job
# that pins it, or an open orchestrator gate that judges it each refuse — named.
# ``with_history`` (owner D8, 2026-10-13): FAILED / CANCELLED jobs that pin it
# are history, not use — they go WITH the draft in the same transaction and the
# event lists them. Without the flag they still refuse; a live job never goes.
# Its per-mode graphs, harvest and levers are columns of its own row, so the
# row IS the draft; test-item files (``okuro recipes test-items --out``) live in
# task directories and are left alone. Earlier ``recipe_events`` rows stay
# (append-only audit); one ``draft_deleted`` row records who and why.

#: The ``recipe_events`` kind of a deleted draft.
DRAFT_DELETED = "draft_deleted"

#: Job states that are history: ``with_history`` deletes such a job with the
#: draft it pins (Make jobs and okuro jobs share these two words).
HISTORY_JOB_STATES = ("failed", "cancelled")
#: reference kind → the table its row lives in (only these can be history)
_JOB_TABLES = {"make_job": "make_jobs", "job": "jobs"}


def _pins(obj, recipe_id: str, version: int) -> bool:
    """Does any dict inside ``obj`` name this exact version (``recipe_id`` /
    ``id`` + ``version``) — a test_batch item, a recipe_pin, a compare pin."""
    if isinstance(obj, dict):
        rid = obj.get("recipe_id", obj.get("id"))
        ver = obj.get("version", obj.get("recipe_version"))
        if rid == recipe_id and ver is not None and str(ver) == str(version):
            return True
        return any(_pins(v, recipe_id, version) for v in obj.values())
    if isinstance(obj, (list, tuple)):
        return any(_pins(v, recipe_id, version) for v in obj)
    return False


def _gate_pins(tasks_dir: Path, recipe_id: str, version: int) -> list[dict]:
    """Gates of tasks still in flight whose subject is this version — a
    numbered version, or ``latest`` / ``from_phase`` not yet answered (the
    version is bound when the question is posed). A finished task's gate is
    history; its decision is already a ``recipe_events`` row."""
    from okuro.orchestrator.state import TERMINAL_TASK_STATUSES, load_task

    out: list[dict] = []
    if not tasks_dir.is_dir():
        return out
    for tdir in sorted(tasks_dir.iterdir()):
        plan = tdir / "plan.yaml"
        try:
            if not plan.is_file() or recipe_id not in plan.read_text(encoding="utf-8"):
                continue
            task = load_task(tdir.name, tasks_dir)
        except Exception as exc:  # noqa: BLE001 — an unreadable plan pins nothing provable
            log.warning("delete_draft: %s unreadable (%s)", plan, exc)
            continue
        if task.status in TERMINAL_TASK_STATUSES or task.status == "cancelled":
            continue
        for phase in task.phases:
            gate = getattr(phase, "decision_gate", None)
            if gate is None or str(getattr(gate, "subject_recipe_id", "") or "") != recipe_id:
                continue
            ver = str(getattr(gate, "subject_recipe_version", "") or "")
            if ver == str(version) or (ver in ("", "latest", "from_phase")
                                       and gate.status != "resolved"):
                out.append({"kind": "gate", "id": f"{task.id}/{gate.id}",
                            "text": f"gate {task.id}/{gate.id} ({gate.status}, task "
                                    f"{task.status}) judges v{ver or 'latest'}"})
    return out


def draft_references(recipe_id: str, version: int, *, db=None,
                     tasks_dir: Optional[Path] = None) -> list[dict]:
    """Everything that uses ``recipe_id`` v``version``: ``[{kind, id, text}]``
    — test runs, Made items it made, Make jobs and okuro jobs that pin it
    (these also carry their ``state``), open gates that judge it. Empty =
    nothing would dangle."""
    d = _db(db)
    version = int(version)
    refs: list[dict] = []
    for r in test_runs(recipe_id, version, db=d):
        refs.append({"kind": "test_run", "id": r["id"],
                     "text": f"test run {r['id']} ({r.get('created_at')}, asset "
                             f"{r.get('asset_id') or '—'}, batch {r.get('batch') or '—'})"})
    queries = (
        ("made_item", "SELECT id, created_at AS at FROM assets WHERE "
                      "json_extract(meta, '$.run.recipe_id') = ? AND "
                      "json_extract(meta, '$.run.recipe_version') = ?", (recipe_id, version),
         lambda r: f"Made item {r['id']} ({r['at']}) was made by it"),
        ("make_job", "SELECT id, state AS at, state FROM make_jobs WHERE "
                     "json_extract(data, '$.recipe_pin.id') = ? AND "
                     "json_extract(data, '$.recipe_pin.version') = ?", (recipe_id, version),
         lambda r: f"Make job {r['id']} ({r['at']}) pins it"),
    )
    from okuro.ai_models import run_results

    for kind, sql, args, text in queries:
        try:
            # a Made item may sit in an isolation's store (ai_models.run_results)
            rows = run_results.query(sql, args, db=d) if kind == "made_item" \
                else d.fetchall(sql, args)
        except Exception as exc:  # noqa: BLE001 — table absent on this store: no rows
            log.debug("draft_references: %s unavailable (%s)", kind, exc)
            continue
        refs += [{"kind": kind, "id": r["id"], "text": text(r),
                  **({"state": r["state"]} if kind == "make_job" else {})} for r in rows]
    try:
        jobs = d.fetchall("SELECT id, kind, state, task_id, args FROM jobs "
                          "WHERE args LIKE ?", (f"%{recipe_id}%",))
    except Exception as exc:  # noqa: BLE001
        log.debug("draft_references: jobs unavailable (%s)", exc)
        jobs = []
    for j in jobs:
        if _pins(_loads(j["args"], {}), recipe_id, version):
            refs.append({"kind": "job", "id": j["id"], "state": j["state"],
                         "text": f"{j['kind']} job {j['id']} ({j['state']}, task "
                                 f"{j['task_id'] or '—'}) runs it"})
    refs += _gate_pins(Path(tasks_dir) if tasks_dir is not None else _tasks_dir(),
                       recipe_id, version)
    return refs


def is_history(ref: dict) -> bool:
    """A reference ``with_history`` may delete: a FAILED / CANCELLED job."""
    return ref.get("kind") in _JOB_TABLES and ref.get("state") in HISTORY_JOB_STATES


def delete_draft(recipe_id: str, version: int, *, why: str, actor: str = "owner",
                 surface: str = "cli", dry_run: bool = False, db=None,
                 tasks_dir: Optional[Path] = None, env=None,
                 with_history: bool = False) -> dict:
    """Delete one DRAFT version nothing uses, with a ``draft_deleted`` event.

    Refused (:class:`DecisionRefused`) from a task process — the product
    guard's marker in ``env`` (default: this process) — and from any surface
    but the owner's own (CLI / API). Refused (:class:`RecipeError`) for a
    tested / live / retired version and when :func:`draft_references` finds
    anything, naming each reference — except, with ``with_history``, FAILED /
    CANCELLED jobs that pin it (:func:`is_history`): those rows are deleted in
    the same transaction and listed in the event. ``dry_run`` checks
    everything and writes nothing. Returns ``{recipe_id, version, deleted,
    dry_run, row, history, event_id}``."""
    from okuro.orchestrator.product_guard import task_marker

    marker = task_marker(env)
    if marker:
        raise DecisionRefused(f"deleting a Recipe draft is the owner's action — refused from "
                              f"a task process ({marker})")
    if surface not in OWNER_SURFACES:
        raise DecisionRefused(f"{surface!r} is not an owner surface")
    if not str(why or "").strip():
        raise RecipeError("say why the draft goes (--why)")
    d = _db(db)
    version = int(version)
    rec = get(recipe_id, version, db=d)
    if rec is None:
        raise RecipeError(f"{recipe_id} has no version {version}")
    if rec["status"] != DRAFT:
        raise RecipeError(f"{recipe_id} v{version} is {rec['status']} — only a draft is deleted")
    refs = draft_references(recipe_id, version, db=d, tasks_dir=tasks_dir)
    history = [r for r in refs if with_history and is_history(r)]
    blocking = [r for r in refs if r not in history]
    if blocking:
        hint = ("" if with_history or not any(is_history(r) for r in blocking) else
                "\n  (failed / cancelled jobs go with the draft under --with-history)")
        raise RecipeError(f"{recipe_id} v{version} is in use — nothing deleted:\n"
                          + "\n".join(f"  - {r['text']}" for r in blocking) + hint)
    later = [r["version"] for r in versions(recipe_id, db=d) if r.get("supersedes") == version]
    row = {k: rec[k] for k in ("id", "version", "module", "model_ref", "status", "runner",
                               "modes", "created_by", "created_at")}
    row["graphs"] = sorted(rec.get("graphs") or {})
    gone = [{"kind": r["kind"], "id": r["id"], "state": r["state"]} for r in history]
    out = {"recipe_id": recipe_id, "version": version, "deleted": False, "dry_run": dry_run,
           "row": row, "superseded_by": later, "history": gone, "event_id": None}
    if dry_run:
        return out
    decision = {"why": str(why).strip(), "row": row, "superseded_by": later}
    if gone:
        decision["history_deleted"] = gone
    marks = ",".join("?" * len(HISTORY_JOB_STATES))
    with d.write():
        cur = d.execute("DELETE FROM recipes WHERE id = ? AND version = ? AND status = 'draft'",
                        (recipe_id, version))
        if getattr(cur, "rowcount", 1) == 0:   # raced: promoted or gone since the read
            raise RecipeError(f"{recipe_id} v{version} changed while deleting — nothing deleted")
        for g in gone:
            cur = d.execute(f"DELETE FROM {_JOB_TABLES[g['kind']]} WHERE id = ? "
                            f"AND state IN ({marks})", (g["id"], *HISTORY_JOB_STATES))
            if getattr(cur, "rowcount", 1) == 0:   # requeued / gone since the read
                raise RecipeError(f"{g['kind']} {g['id']} changed while deleting — "
                                  f"nothing deleted")
        ev = d.execute("INSERT INTO recipe_events (recipe_id, version, kind, decision_ref, actor, "
                       "surface, decision) VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (recipe_id, version, DRAFT_DELETED, owner_token(surface),
                        actor or surface, surface, json.dumps(decision)))
    out.update(deleted=True, event_id=getattr(ev, "lastrowid", None))
    return out


# --- export / import ----------------------------------------------------------

#: Fields an export carries per version (what a reviewer or another
#: install needs; never the store's timestamps).
_EXPORT_FIELDS = ("version", "status", "runner", "supersedes", *_RECIPE_JSON)


def export_recipe(recipe_id: str, version: Optional[int] = None, *, db=None) -> dict:
    """JSON for sharing/review — a generated view, never a second home."""
    rows = versions(recipe_id, db=db)
    if version is not None:
        rows = [r for r in rows if r["version"] == int(version)]
    if not rows:
        raise RecipeError(f"no recipe {recipe_id!r}" + (f" v{version}" if version else ""))
    return {"format": "okuro-recipe/1", "id": recipe_id, "module": rows[0]["module"],
            "model_ref": rows[0]["model_ref"],
            "versions": [{k: r.get(k) for k in _EXPORT_FIELDS} for r in rows],
            "test_runs": test_runs(recipe_id, db=db) if version is None
            else test_runs(recipe_id, int(version), db=db)}


def import_recipe(doc: dict, *, db=None, created_by: Optional[str] = "import") -> list[dict]:
    """Write every version of an export as NEW DRAFT versions here.

    An import never makes anything live and never claims a test it did not
    run here: status is always draft, the source version is kept in
    lineage."""
    if (doc or {}).get("format") != "okuro-recipe/1":
        raise RecipeError("not an okuro recipe export (format okuro-recipe/1)")
    out = []
    for v in doc.get("versions") or []:
        draft = {k: v.get(k) for k in _RECIPE_JSON if v.get(k) is not None}
        draft.update(module=doc["module"], model_ref=doc["model_ref"], runner=v["runner"])
        draft["lineage"] = {**(v.get("lineage") or {}),
                            "imported_from": {"id": doc.get("id"), "version": v.get("version"),
                                              "status": v.get("status")}}
        out.append(write(draft, db=db, created_by=created_by))
    return out


#: Request settings that carry a PORT's file, and the medium each brings
#: (``start_image_path`` = a graph run's start picture file; ``mask`` = the
#: area to paint — model shelf M5's extend makes one). A Module's own ports
#: (its row's data, :func:`file_ports`) add to these for its requests.
PORT_MEDIA ={"image": "image", "start_image_path": "image", "end_image": "image",
              "audio": "audio", "video": "video", "mask": "mask"}


def _ports_of(mod: Optional[dict]) -> dict[str, tuple[str, tuple[str, ...]]]:
    """``{port: (medium, slots)}`` a request on this Module may fill: the
    ports okuro's surfaces know (module_runner.PORT_SLOTS) and every FILE
    port the Module row declares (its own data)."""
    from okuro.media.module_runner import PORT_SLOTS

    out = {p: (PORT_MEDIA.get(p, p), slots) for p, (_key, slots) in PORT_SLOTS.items()}
    if mod:
        out.update({p: (spec["media"], port_slots(p, spec)[1])
                    for p, spec in file_ports(mod).items()})
    return out


def request_media(user: Optional[dict] = None,
                  mod: Optional[dict] = None) -> tuple[set[str], set[str]]:
    """``(media, ports)`` a request brings besides words: the input media of
    its port files and the port names that carry one (the Module's declared
    ports included, ``mod``)."""
    u = user or {}
    media_of = {**PORT_MEDIA, **{p: m for p, (m, _s) in _ports_of(mod).items()}}
    ports = {k for k in media_of if u.get(k)}
    if "start_image_path" in ports:
        ports = (ports - {"start_image_path"}) | {"image"}
    return {media_of[k] for k in ports}, ports


def _port_fit(rec: Optional[dict], mode: str, ports: set[str],
              mod: Optional[dict] = None) -> int:
    """How well ``mode``'s graph takes the request's ports: one point per
    given port its input map has a slot for, one off per picture slot it
    has that the request does not fill (an i2v graph for a first + last
    picture request scores below a first-last graph) — unless that slot
    drops out when its port is empty (a switch target, CHAR-R / CHAR-VID:
    an optional reference picture; one reference of three given still runs
    the reference graph)."""
    if not rec:
        return 0
    reads = _mode_ports(rec, mode, mod)
    drops = _switched_ports(rec, mode, mod)
    score = 0
    for port in _ports_of(mod):
        has = port in reads
        if port in ports and has:
            score += 1
        elif port not in ports and has and port != "image" and port not in drops:
            score -= 1
    return score


def _switched_ports(rec: dict, mode: str, mod: Optional[dict] = None) -> set[str]:
    """The ports whose slot in ``mode``'s graph carries a switch target
    (comfy_registry.is_switch: ``@drop:<input>`` / ``@bypass``) — the graph
    runs without them. A runtime request has none."""
    if rec.get("runner") == "runtime-http":
        return set()
    from okuro.inference.comfy_registry import is_switch

    _graph, imap = mode_graph(rec, mode)
    out: set[str] = set()
    for port, (_media, slots) in _ports_of(mod).items():
        for slot in slots:
            t = imap.get(slot)
            pairs = t if (isinstance(t, list) and t and isinstance(t[0], (list, tuple, dict))) \
                else [t]
            if any(isinstance(p, (list, tuple)) and len(p) == 2 and is_switch(p[1])
                   or isinstance(p, dict) and is_switch(p.get("field")) for p in pairs):
                out.add(port)
    return out


def _offered(module: str, rec: Optional[dict], mod: Optional[dict], db=None) -> list[str]:
    """The modes a run may be: the Recipe's declared ones, else the Module's."""
    if rec is not None:
        return declared_modes(rec, mod, db=db)
    mod = mod if mod is not None else get_module(module, db=db)
    return _served(mod) if mod else []


def _mode_media(rec: Optional[dict], mode: str, mod: Optional[dict] = None) -> set[str]:
    """What ``mode`` takes besides words: its registry inputs; a mode the
    registry does not know takes what its graph's input map has slots for."""
    from okuro.ai_models import modes as M

    spec = M.get(mode)
    if spec is not None:
        return set(spec.inputs) - {"text"}
    ports = _ports_of(mod)
    return {ports[p][0] for p in _mode_ports(rec or {}, mode, mod)}


def _mode_ports(rec: dict, mode: str, mod: Optional[dict] = None) -> set[str]:
    """The ports ``mode``'s artefact reads: the ports whose slots its graph's
    input map has (comfy-graph), or whose files its request template reads
    (runtime-http, ``{{image.b64}}`` …)."""
    if rec.get("runner") == "runtime-http":
        from okuro.inference.runtime_http import ports_of

        entry = (rec.get("requests") or {}).get(mode) or {}
        return ports_of(entry.get("request") or rec.get("request") or {})
    _graph, imap = mode_graph(rec, mode)
    return {port for port, (_media, slots) in _ports_of(mod).items()
            if any(slot in imap for slot in slots)}


def unread_ports(rec: dict, mode: Optional[str], mod: Optional[dict],
                 settings: Optional[dict]) -> list[str]:
    """THE rule of a file the run would drop: every FILE port of the Module
    the request fills (its setting is given) that ``mode``'s artefact of
    ``rec`` does not read (:func:`_mode_ports`: a graph slot or a runtime
    request placeholder). What the run refuses (module_runner.
    refuse_unread_ports) and what a surface refuses before it queues (a
    Recipe compare) — one rule. An empty optional port is never one."""
    reads = _mode_ports(rec, mode, mod)
    return [p for p, spec in file_ports(mod).items()
            if (settings or {}).get(port_slots(p, spec)[0]) and p not in reads]


def version_fit(rec: dict, mod: Optional[dict], settings: Optional[dict]) -> dict:
    """How ONE Recipe version would run a request of these port files:
    ``{mode, unread, refusal}`` — the mode the run picks (:func:`mode_for`,
    as module_runner.recipe_of_job does), the ports it would drop
    (:func:`unread_ports`) and, when no declared mode fits, the run's own
    refusal (:func:`mode_refusal`)."""
    module = str((mod or {}).get("id") or rec.get("module") or "")
    mode = mode_for(module, settings or {}, rec=rec, mod=mod)
    if mode is None:
        return {"mode": None, "unread": [],
                "refusal": mode_refusal(module, settings or {}, rec=rec, mod=mod)}
    view = for_mode(rec, mode)
    return {"mode": mode, "unread": unread_ports(view, mode, mod, settings), "refusal": None}


def version_takes(rec: dict, mod: Optional[dict]) -> dict:
    """What ONE Recipe version can read, per declared mode: ``{modes: {mode:
    [file ports]}, reads: [file ports of any mode]}`` in the Module's port
    order — what a surface offers (a Recipe compare) before anything runs."""
    order = list(file_ports(mod))
    modes = {}
    for m in declared_modes(rec, mod):
        got = _mode_ports(rec, m, mod)
        modes[m] = [p for p in order if p in got]
    reads = [p for p in order if any(p in v for v in modes.values())]
    return {"modes": modes, "reads": reads}


def _module_or_none(module: str, db=None) -> Optional[dict]:
    try:
        return get_module(module, db=db)
    except Exception as exc:  # noqa: BLE001 — no store: the ports okuro knows
        log.debug("module %s unreadable: %s", module, exc)
        return None


def mode_for(module: str, user: Optional[dict] = None, *, rec: Optional[dict] = None,
             mod: Optional[dict] = None, db=None) -> Optional[str]:
    """The mode one run IS, from the request's PORTS and the modes on offer
    (Onboarding v2 P1): the Recipe's declared modes (``rec``), else every
    mode its Module (``mod``, else the stored row) serves. A mode fits when
    the media it takes besides words are exactly the media the request
    brings (a start picture -> a mode that takes ``image``; none -> a
    words-only mode). Several fit (i2v and flf2v both take pictures): the
    one whose graph has a slot for every port the request fills wins, then
    declared order. None when no mode on offer fits — the caller refuses
    (:func:`mode_refusal`). The Module's declared ports count as ports."""
    if mod is None and module:
        mod = _module_or_none(module, db)
    media, ports = request_media(user, mod)
    fits = []
    for i, m in enumerate(_offered(module, rec, mod, db=db)):
        if _mode_media(rec, m, mod) == media:
            fits.append((-_port_fit(rec, m, ports, mod), i, m))
    return min(fits)[2] if fits else None


def mode_refusal(module: str, user: Optional[dict] = None, *,
                 rec: Optional[dict] = None, mod: Optional[dict] = None, db=None) -> str:
    """Why no mode on offer fits a request (the sentence :func:`mode_for`'s
    None is refused with)."""
    if mod is None and module:
        mod = _module_or_none(module, db)
    media, _ports = request_media(user, mod)
    brings = " + ".join(sorted(media)) if media else "words alone"
    offered = _offered(module, rec, mod, db=db)
    who = f"{rec.get('id')} v{rec.get('version')}" if rec else module
    return (f"{who} has no mode for a request of {brings} "
            f"(declares {', '.join(offered) or 'no mode'})")


def takes_picture(rec: Optional[dict], *, db=None) -> bool:
    """Does this Recipe declare a mode that starts from a picture? What the
    Make page's "+ add a starting picture" offer reads (Onboarding v2 P1),
    never a model family."""
    from okuro.ai_models import modes as M

    if not rec:
        return False
    for m in declared_modes(rec, db=db):
        spec = M.get(m)
        if spec is not None and "image" in spec.inputs:
            return True
    return False


def recipe_media(rec: Optional[dict], mod: Optional[dict] = None, *, db=None) -> set[str]:
    """Every file medium a Recipe's declared modes take besides words (the
    registry's inputs; a mode it does not know: its graph's port slots) —
    what the picture-in rule (media/picture_in) reads for ONE model."""
    if not rec:
        return set()
    out: set[str] = set()
    for m in declared_modes(rec, mod, db=db):
        out |= _mode_media(rec, m, mod)
    return out


def _bound_pair(value) -> Optional[list]:
    """``[lo, hi]`` as plain numbers (whole ones as ints), or None when
    ``value`` is not two finite numbers with lo not above hi (a bool is none)."""
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    out: list = []
    for x in value:
        if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
            return None
        out.append(int(x) if float(x).is_integer() else float(x))
    return out if out[0] <= out[1] else None


def format_bounds_of(rec: Optional[dict]) -> dict[str, list]:
    """The length limits a Recipe version declares — THE one reader:
    ``{knob: [lo, hi]}`` from ``settings.format_bounds`` (:data:`FORMAT_BOUNDS`),
    {} when it declares none. A knob is a Module range knob that changes the
    result's format (``seconds``); a model without an entry makes the Module's
    own range. Total: an entry that is not a clean ``[lo, hi]`` is left out
    (:func:`check_format_bounds` refuses it where it is written)."""
    raw = ((rec or {}).get("settings") or {})
    raw = raw.get(FORMAT_BOUNDS) if isinstance(raw, dict) else None
    if not isinstance(raw, dict):
        return {}
    return {str(k): pair for k, v in raw.items() if (pair := _bound_pair(v)) is not None}


def check_format_bounds(raw, mod: Optional[dict]) -> None:
    """Shape-check ``settings.format_bounds`` against its Module (called by
    :func:`write`): ``{knob: [lo, hi]}``, each knob a RANGE knob of the Module
    whose row says it changes the format. Absent (None) = nothing declared.
    Raises RecipeError, in plain words."""
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise RecipeError(f"settings.{FORMAT_BOUNDS} is {{<length knob>: [lo, hi]}}, "
                          f"e.g. {{\"seconds\": [3, 18]}} — not {raw!r}")
    knobs = [n for n, spec in ((mod or {}).get("user_params") or {}).items()
             if isinstance(spec, dict) and spec.get("kind") == "range"
             and spec.get("changes") == CHANGES_FORMAT]
    for name, pair in raw.items():
        if name not in knobs:
            raise RecipeError(
                f"settings.{FORMAT_BOUNDS}.{name}: Module {(mod or {}).get('id')} has no "
                f"length knob {name!r} (its length knobs: {', '.join(knobs) or 'none'})")
        if _bound_pair(pair) is None:
            raise RecipeError(f"settings.{FORMAT_BOUNDS}.{name} is [lo, hi] — two numbers, "
                              f"lo not above hi — not {pair!r}")


def run_settings(recipe: Optional[dict], quality: str) -> dict:
    """The Recipe's model settings for Quick/Best ({} when none)."""
    q = "best" if quality == "best" else "quick"
    return dict(((recipe or {}).get("settings") or {}).get(q) or {})


__all__ = [
    "repin",
    "mode_for",
    "PORT_MEDIA", "request_media", "mode_refusal", "takes_picture", "recipe_media",
    "FILE_MEDIA", "port_media", "port_slots", "check_ports", "file_ports",
    "run_settings", "FORMAT_BOUNDS", "format_bounds_of", "check_format_bounds",
    "RUNNERS", "REMOVED_RUNNERS", "REMOVED_BUILDER", "is_removed_runner", "STATUSES", "QUALITIES", "DRAFT", "TESTED", "LIVE", "RETIRED",
    "RecipeError", "DecisionRefused", "list_modules", "get_module", "module_for_capability",
    "recipe_id_for", "runner_family", "get", "versions", "list_recipes", "recipe_for", "write",
    "resolve_pin", "verdicts",
    "add_test_run", "test_runs", "passing", "owner_token", "check_decision_ref", "set_live",
    "events",
    "GOLDEN_SCHEMA", "GOLDEN_SET", "FEEDBACK_SOURCES", "check_golden", "set_golden",
    "golden_sha256", "golden_written_sha256", "add_feedback", "feedback",
    "record_gate_decision",
    "export_recipe", "import_recipe",
    "SEED_MODULES", "GENERIC_OUTPUTS", "GENERIC_KINDS", "CARRIES", "output_parts",
    "output_carrier", "PICTURE_OUTPUTS", "PLACEMENTS",
    "DEFAULT_USER_PARAMS", "DEFAULT_CHECKS", "store_kind", "is_seed",
    "CHANGES_FORMAT", "CHANGES_AMOUNT", "CHANGES_EFFORT", "CHANGES_INPUT", "PARAM_CHANGES",
    "covering_modules", "module_contract", "create_module", "set_module_live",
    "RECIPE_GROUPS", "lever_vocab", "write_lever_vocab", "confirm_lever_vocab",
    "draft_lever_vocab", "draft_vocab_source", "VOCAB_DRAFT_FROM", "write_levers",
    "curate_levers",
    "PICTURE_SLOTS", "graph_sha256", "declared_modes", "mode_graph", "mode_problems",
    "port_check", "port_problems",
    "for_mode", "proof_meta",
    "coverage", "coverage_refusal", "MODE_NOT_PROVEN",
]
