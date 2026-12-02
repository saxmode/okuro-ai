# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro MEDIA MCP tools — expose the native illustration capability
#   (okuro.media.illustrate) as a first-class delivery tool any agent can call:
#   topic → on-brand vector "Architecture Noir" SVG (or photoreal ComfyUI raster),
#   on okuro's own models, indexed in the okuro asset store. And `make` — the
#   abilities (Draw, Film, Speak, Write, See) on the SAME path as PRODUCE's Make
#   page: result kept in Made with its recipe, or the set-up card's facts when
#   the ability is not set up (okuro-ai-abilities p5, C4/C5). `make` lists
#   every LIVE Module and takes `image` (a picture to start from) for any of
#   them: one that cannot take it refuses with the reason (picture-in rule,
#   media/picture_in, owner 2026-11-04) — the tool never drops it.
#   And the Recipe write path for agents (okuro-produce R1): recipes_write
#   (a new draft version), recipes_add_test_run, recipes_set_live (only with a
#   RESOLVED orchestrator gate — an agent never speaks for the owner).
#   And the new-Module path (R7): modules_create (a DRAFT Module for a mode no
#   live Module covers) and modules_set_live — same rule, a resolved gate only.
#   Recipe levers W1: recipes_harvest (ParamSpec rows; dry_run default) and the
#   Module lever vocabulary: modules_lever_vocab (read) / _write (draft) /
#   _confirm (resolved gate only — the owner confirms on his own surface).
#   WP A6b: recipes_translate — a dry run of a version's translator (no lease,
#   no GPU; it only seeds the memo for that version's next test batch, never
#   replaces remembered words).
# index: imports | SEED_ABILITIES | _make_schema | _live_abilities | _make_tool |
#   MAKE_TOOL | BEST_ENGINE_TOOL | RECIPE_TOOLS | def best_engine_result |
#   def get_tools | def make_result | def recipe_tool_result | async def handle_tool
# AGENT_HEADER_END -->
"""MCP surface for okuro's illustration capability."""

import json

from mcp.types import Tool, TextContent


#: Where a Made item opens (PRODUCE · Made, the item's card).
MADE_URL = "/deliver/produce?view=made&item={id}"

#: The seed Modules — the ``make`` tool's ability list when the Module store
#: cannot be read (otherwise: every LIVE Module, :func:`_make_tool`).
SEED_ABILITIES = ["draw", "film", "speak", "write", "see", "compose", "shape"]

_MAKE_DESCRIPTION = (
    "Make something with this computer's abilities, exactly as the user's "
    "Make page does: ability='draw' (a picture), 'film' (a short clip), "
    "'speak' (read words aloud), 'write' (a text), 'see' (look at a picture "
    "and answer about it — the question as `words`), 'compose' (music), "
    "'shape' (a 3D object), or any other live Module listed in `ability` "
    "(upscale, cutout, depth, repaint …). Use it when the user asks to make a "
    "picture, read something aloud, make a clip or a song, or look at or "
    "change a picture. "
    "`image` = the Made item id of a picture to START FROM: any Module that "
    "takes a picture uses it (see, film, shape, a picture Module; draw "
    "with a model that has a picture-to-picture mode). A Module or model "
    "that cannot use a picture REFUSES the request and says why — the picture "
    "is never dropped, so never retry the same request without it. "
    "The result is saved in Made with its recipe and shown to the user "
    "inline; reply with a short line about it (do not repeat long text). "
    "When the ability is not set up the result says so "
    "(needs_setup) and the user sees the set-up card — do not retry. "
    "`lever_values` sets named levers of the Recipe that runs; `tweak_of` "
    "re-runs that Made item with the same Recipe version, inputs and seed "
    "and only the given `lever_values` changed (its ability and words are "
    "the item's)."
)


def _make_schema(abilities: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {
            "ability": {"type": "string", "enum": list(abilities)},
            "words": {"type": "string",
                      "description": "what to make / the words to read / the question "
                                     "about the picture / how to change the picture."},
            "quality": {"type": "string", "enum": ["quick", "best"],
                        "description": "quick (default) or best."},
            "image": {"type": "string",
                      "description": "the Made item id of a picture to start from — for "
                                     "a Module that takes a picture (else refused, "
                                     "with the reason)."},
            "strength": {"type": "number", "minimum": 0, "maximum": 1,
                         "description": "with image, on a Module that offers it (draw's "
                                        "picture-to-picture): how much of the picture "
                                        "changes, 0 (nothing) to 1 (all of it)."},
            "seconds": {"type": "integer",
                        "description": "film only: clip length in seconds. How long a clip "
                                       "can be depends on the model: okuro picks one that "
                                       "makes the length; a model you name that cannot is "
                                       "refused with the lengths it makes (GET /api/make "
                                       "lists them per model)."},
            "shape": {"type": "string",
                      "enum": ["square", "portrait", "landscape", "tall", "wide"],
                      "description": "draw only: picture shape (default square)."},
            "count": {"type": "integer", "enum": [1, 2, 4, 8, 16, 32],
                      "description": "draw only: pictures per request (default 1)."},
            "lever_values": {"type": "object",
                             "description": "{lever_id: value} — named levers of the "
                                            "Recipe that runs (checked against it)."},
            "camera": {"type": "object",
                       "description": "camera v1 — {v: 1, shot: {size, side, height, lens, "
                                      "subject_at, focus} | move: {name, amount?, speed?}, "
                                      "set: [what you set]}: a picture's shot or a clip's "
                                      "move. Checked like the Make page's; refused with the "
                                      "reason when this model's route cannot take it."},
            "tweak_of": {"type": "string",
                         "description": "a Made item id: re-run it with the same seed, "
                                        "Recipe version and inputs, changing only "
                                        "lever_values."},
            "tweak_words": {"type": "string",
                            "description": "with tweak_of: the user's words for the change."},
        },
        "required": ["ability", "words"],
    }


def _live_abilities() -> list[str]:
    """Every LIVE Module id in Make's order; the seed list when the store
    cannot be read."""
    try:
        from okuro.ai_models import recipes as R

        ids = [m["id"] for m in R.list_modules(status=R.LIVE)]
    except Exception:  # noqa: BLE001 — no store: the seed Modules
        ids = []
    return ids or list(SEED_ABILITIES)


def _make_tool(abilities: list[str]) -> Tool:
    return Tool(name="make", description=_MAKE_DESCRIPTION, inputSchema=_make_schema(abilities))


#: The ``make`` tool as an import-time constant (the seed Modules);
#: :func:`get_tools` lists the live ones.
MAKE_TOOL = _make_tool(SEED_ABILITIES)


BEST_ENGINE_TOOL = Tool(
    name="best_engine",
    description=(
        "Answer 'which engine is best for X' on THIS computer (e.g. 'What is "
        "best for logos?'): the engine okuro would use, why (what it is made "
        "for, okuro's own test here, the user's thumbs on past results) and its "
        "measured speed here. Reply with the `answer` line in the user's words; "
        "never read out model names. To show it on the user's own work, the "
        "Make page's Compare runs the same words on the top two or three."
    ),
    inputSchema={
        "type": "object",
        "properties": {"question": {"type": "string",
                                    "description": "the user's question, e.g. "
                                                   "'what is best for logos?'"}},
        "required": ["question"],
    },
)


RECIPE_TOOLS = [
    Tool(
        name="recipes_write",
        description=(
            "Store a Recipe draft — how ONE model is used inside a Module (film, draw, "
            "compose …) — as a NEW version (or rewrite a draft by passing its `version`). "
            "A tested/live version is immutable: write a new one. Fields: module, "
            "model_ref, runner (comfy-graph | runtime-http | comfy-builder:<family> | python "
            "| llama), modes, graph + input_map (comfy-graph) — or graphs {<mode>: {graph, "
            "input_map}}: ONE graph per mode, each from that mode's own official template; "
            "declare only modes the model executes —; runtime-http: runtime (a registered "
            "runtime's name) + requests {<mode>: {request: {method, path, headers?, body with "
            "{{words}} {{seed}} {{setting.<name>}} {{image.b64|data_uri|mime}}}, response: "
            "{from: json|body, path, as: text|base64|bytes, ext}}}; settings {quick{}, best{}, "
            "format_bounds{<the Module's length knob>: [lo, hi]} (the lengths THIS model "
            "makes, e.g. {seconds: [3, 18]}; absent = the Module's own range; Make offers "
            "the union over the live models and skips or refuses a model for a length it "
            "cannot make)}, "
            "size_rule (by_quality {quick|best: {...}} overrides its keys per quality), prompt, "
            "weaknesses, sources, lineage (e.g. {from_gate: 'gate:<task>/<gate>', "
            "rationale}). An input_map target is [node_id, field] or a MARKER {marker?, "
            "field}: the ONE node whose _meta.title carries in:<marker> (default: the slot "
            "name) — survives a re-export; 0 or several such nodes is refused. comfy-graph "
            "may carry a driver {source: Python defining pre(request) [and post(outputs)], "
            "handles_prompt?: true = it makes the model's words itself (okuro's translator "
            "is skipped), timeout_s?}: it runs in the runtime's own Python as a subprocess "
            "(JSON in/out, 8 MB output cap, timeout; okuro's local gateway at "
            "$OKURO_GATEWAY_URL) and may replace the graph and return values {slot: value}, "
            "words and notes; its sha256 is part of what a test run proves. A driver is CODE "
            "with the owner's privileges — same user, same files; the loopback-only network "
            "rule binds Python sockets only — so write and review it as such: no reads "
            "outside its scratch dir and inputs, no network beyond the gateway. Nothing goes "
            "live from here: see recipes_set_live."
        ),
        inputSchema={
            "type": "object",
            "properties": {"draft": {"type": "object",
                                     "description": "the Recipe fields (see description)."}},
            "required": ["draft"],
        },
    ),
    Tool(
        name="recipes_add_test_run",
        description=(
            "Record one test run of a Recipe version: the Made item (asset_id), "
            "quality, automatic checks, measured facts, and — when the owner judged "
            "it — verdict keep|reject + his words. Which mode and which registered "
            "graph it proves are read from the Made item's own run record. A draft "
            "becomes tested (immutable) only when EVERY declared mode is proven; "
            "otherwise the result's coverage.refusal names the missing mode."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "recipe_id": {"type": "string"},
                "version": {"type": "integer"},
                "run": {"type": "object", "description": "{asset_id, quality, checks, "
                                                        "measured, verdict, comment, batch} — "
                                                        "batch = a compare group id: links "
                                                        "every result of that batch (found by "
                                                        "`okuro recipes verdicts --batch`)"},
            },
            "required": ["recipe_id", "version", "run"],
        },
    ),
    Tool(
        name="recipes_set_live",
        description=(
            "Make a TESTED Recipe version the live one for its Module and model "
            "(the previous live version is retired). Refused unless decision_ref "
            "names a RESOLVED orchestrator decision gate as 'gate:<task_id>/<gate_id>'. "
            "The owner's own click goes through his UI, never through this tool."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "recipe_id": {"type": "string"},
                "version": {"type": "integer"},
                "decision_ref": {"type": "string",
                                 "description": "gate:<task_id>/<gate_id> of a resolved gate"},
            },
            "required": ["recipe_id", "version", "decision_ref"],
        },
    ),
    Tool(
        name="modules_create",
        description=(
            "Create a DRAFT Module for a mode no live Module covers (e.g. mode "
            "'i2i-edit' = edit a picture by instruction): its ports, output and user "
            "knobs are derived from the mode. Refused unless decision_ref names a "
            "RESOLVED orchestrator decision gate ('gate:<task_id>/<gate_id>'). "
            "request_id = the onboarding request that asked for it (its target then "
            "names the new Module). ports = MORE ports the Module declares beyond the "
            "mode's own, as data: {port: {media, required?, role?, slots?}} — a second "
            "input of a medium the mode takes (a reference picture beside the start "
            "picture); its file comes in the request setting of the port's name and fills "
            "the Recipe slot of that name (or its slots). A medium no run can pass is "
            "refused here. A draft is not offered on Make; it goes live with its first "
            "kept Recipe (recipes_set_live) or modules_set_live."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "mode": {"type": "string", "description": "a mode id (ai_models/modes.py)"},
                "decision_ref": {"type": "string",
                                 "description": "gate:<task_id>/<gate_id> of a resolved gate"},
                "label": {"type": "string", "description": "plain product word (default "
                                                           "from the mode, e.g. 'Edit')"},
                "placement": {"type": "string", "enum": ["main", "more"]},
                "request_id": {"type": "string"},
                "ports": {"type": "object",
                          "description": "{port: {media, required?, role?, slots?}} the "
                                         "Module declares beyond its mode's ports"},
            },
            "required": ["mode", "decision_ref"],
        },
    ),
    Tool(
        name="modules_set_live",
        description=(
            "Make a DRAFT Module live (listed on Make). Needs a live Recipe in it and "
            "a decision_ref naming a RESOLVED orchestrator gate. The owner's own click "
            "goes through his UI, never through this tool."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "module_id": {"type": "string"},
                "decision_ref": {"type": "string"},
            },
            "required": ["module_id", "decision_ref"],
        },
    ),
]
# Recipe levers W1 (plan 74c10a6a): harvest + the Module lever vocabulary.
RECIPE_TOOLS += [
    Tool(
        name="recipes_harvest",
        description=(
            "Harvest the parameter schema (ParamSpec rows: name, type, min/max/step, "
            "default, options, description, path, control, source) of one Recipe "
            "version from its runner's source — ComfyUI object_info (cached; never "
            "starts ComfyUI), a builder's dry graph, OpenAPI, or a Python runner's "
            "declared schema. dry_run=true writes nothing. Otherwise a draft gets "
            "its harvest in place; a tested/live version gets a NEW draft version."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "recipe_id": {"type": "string"},
                "version": {"type": "integer", "description": "default: live, else newest"},
                "dry_run": {"type": "boolean", "default": True},
            },
            "required": ["recipe_id"],
        },
    ),
    Tool(
        name="modules_lever_vocab",
        description=(
            "Read a Module's lever vocabulary — the shared terms (term, label, says, "
            "direction, words, kind_hint) every Recipe lever of that Module maps to — "
            "and whether the owner has confirmed it. No module = every Module."
        ),
        inputSchema={"type": "object",
                     "properties": {"module_id": {"type": "string"}}},
    ),
    Tool(
        name="modules_lever_vocab_write",
        description=(
            "Replace a Module's DRAFT lever vocabulary (list of {term, label, says, "
            "direction, words[], kind_hint number|choice|toggle|text}). Any change "
            "clears the owner's confirmation."
        ),
        inputSchema={
            "type": "object",
            "properties": {"module_id": {"type": "string"},
                           "terms": {"type": "array", "items": {"type": "object"}}},
            "required": ["module_id", "terms"],
        },
    ),
    Tool(
        name="modules_lever_vocab_confirm",
        description=(
            "Confirm a Module's lever vocabulary (once per Module). Refused unless "
            "decision_ref names a RESOLVED orchestrator decision gate "
            "('gate:<task_id>/<gate_id>'). The owner's own confirmation goes through "
            "his UI / CLI, never through this tool."
        ),
        inputSchema={
            "type": "object",
            "properties": {"module_id": {"type": "string"},
                           "decision_ref": {"type": "string"}},
            "required": ["module_id", "decision_ref"],
        },
    ),
]
# Onboarding v2 P2 (D4b = A): a model service becomes a runtime as DATA, on
# the owner's own answer about exactly its spec.
RECIPE_TOOLS += [
    Tool(
        name="runtimes_propose",
        description=(
            "Propose a model service you packaged as a runtime: the runtime spec "
            "(name, backend docker|systemd-user, target, upstream http://127.0.0.1:<port>, "
            "health, gpu or null, vram_gb, door {port}, idle_unload_min, idle_stop_min, "
            "busy, free). The door listens on 127.0.0.1 only. Nothing runs from a "
            "proposal: ask the owner with a phase decision_gate `invariant: "
            "register-runtime`, `subject_runtime: <name>`, then runtimes_register. "
            "Returns the spec_sha256 his answer binds to — a changed spec needs a new answer."
        ),
        inputSchema={
            "type": "object",
            "properties": {"spec": {"type": "object", "description": "the runtime spec"}},
            "required": ["spec"],
        },
    ),
    Tool(
        name="runtimes_register",
        description=(
            "Register a PROPOSED runtime so okuro starts, leases and serves it through "
            "its door (no restart). Inside a model-onboarding-v3 run the owner started "
            "with Try, the Try covers it (a model service the model needs) and no "
            "decision_ref is needed: the run's tests use it, and it stays registered only "
            "when the owner's verdict is live. Anywhere else it is refused unless "
            "decision_ref names the owner's own answer to a register-runtime question about "
            "exactly this runtime and spec ('gate:<task_id>/<gate_id>')."
        ),
        inputSchema={
            "type": "object",
            "properties": {"name": {"type": "string"},
                           "decision_ref": {"type": "string", "description": "Outside a "
                                            "Try-started model-onboarding-v3 run: the owner's "
                                            "register-runtime answer, gate:<task_id>/<gate_id>."}},
            "required": ["name"],
        },
    ),
]
# WP A6a (gap a6): ADVICE before any GPU — a graph against the stored capability
# snapshot of the revision that would run it. Read-only; never a gate.
RECIPE_TOOLS += [
    Tool(
        name="recipes_dry_check",
        description=(
            "ADVICE, no lease, no GPU, nothing written: check a comfy-graph Recipe's graph "
            "per declared mode — each quality's settings filled in the way a run fills them "
            "— against the STORED capability snapshot of the ComfyUI revision that would run "
            "it (its runtime_pin's revision, else the install unpinned runs use; or "
            "`revision`): node classes, required inputs, links, option values, min/max, "
            "input-map targets. Files okuro supplies at the run (linked components, a "
            "person's files) are noted, not judged. Give recipe_id (+ version) or an unsaved "
            "`draft` (the recipes_write shape). The answer carries record_as: what you may "
            "write as measured.dry_validation.<mode> with recipes_write. It never blocks a "
            "write or a test run; only a test run proves a mode."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "recipe_id": {"type": "string"},
                "version": {"type": "integer", "description": "default: live, else newest"},
                "draft": {"type": "object", "description": "an unsaved recipes_write draft"},
                "revision": {"type": "string", "description": "a ComfyUI revision name"},
            },
        },
    ),
]
# WP A6b (gap a4): a DRY RUN of a Recipe's translator — the words a test batch
# of one version would send, before anything runs. No lease, no GPU.
RECIPE_TOOLS += [
    Tool(
        name="recipes_translate",
        description=(
            "DRY RUN of a Recipe version's translator — no lease, no GPU, the model never "
            "runs: the words its model would get for these words (`sent`: the translator, "
            "then the Recipe's fixed rewrite) and the translator's own lines when it gave "
            "them: aspect (W:H), params ({setting: value}) and notice (the words are too weak "
            "for this model, and what it needs instead — information for the person, never a "
            "refusal). It never replaces remembered words: when these words already have "
            "remembered words under this translator and route (a live Recipe's included), it "
            "returns them and asks no one (`memo: remembered`); otherwise it translates once and "
            "remembers the answer (`memo: seeded`), so the next test batch of this version with "
            "the same words and mode gets exactly these words, Quick and Best alike. `mode` "
            "defaults to the mode a request of words alone runs; give the mode a test item "
            "with a picture will run."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "recipe_id": {"type": "string"},
                "version": {"type": "integer", "description": "default: live, else newest"},
                "words": {"type": "string",
                          "description": "the words exactly as the test item gives them"},
                "quality": {"type": "string", "enum": ["quick", "best"],
                            "description": "quick (default) or best: which fixed rewrite "
                                           "follows the translation"},
                "mode": {"type": "string",
                         "description": "the mode the test run will be (default: words alone)"},
            },
            "required": ["recipe_id", "words"],
        },
    ),
]
RECIPE_TOOL_NAMES = {t.name for t in RECIPE_TOOLS}


def _caller_task_id() -> str:
    """B1 (D7) — the orchestrator task of the part making this MCP call ("" for
    a session that is not a dispatched part): a part may only deliver its own
    task's decision."""
    try:
        from okuro.sense.work_identity import resolve_work_identity

        ident = resolve_work_identity()
    except Exception:  # noqa: BLE001 — no identity is a plain session
        return ""
    return str(getattr(ident, "task_id", "") or "")


def _dry_check_subject(arguments: dict) -> dict:
    """The Recipe recipes_dry_check reads: a stored version, or an unsaved
    draft shaped as recipes_write takes it (nothing is stored)."""
    from okuro.ai_models import recipes as R

    draft = arguments.get("draft")
    if isinstance(draft, dict) and draft:
        d = dict(draft)
        rid = d.get("recipe_id") or d.get("id")
        if rid and not (d.get("module") and d.get("model_ref")):
            cur = R.get(str(rid)) or {}
            d.setdefault("module", cur.get("module"))
            d.setdefault("model_ref", cur.get("model_ref"))
        return {**{k: d.get(k) for k in R.RECIPE_GROUPS},
                "id": rid or R.recipe_id_for(str(d.get("module")), str(d.get("model_ref"))),
                "version": d.get("version"), "module": d.get("module"),
                "model_ref": d.get("model_ref"), "runner": d.get("runner") or "comfy-graph"}
    rid = str(arguments.get("recipe_id") or "")
    v = arguments.get("version")
    rec = R.get(rid, int(v) if v is not None else None)
    if rec is None:
        raise R.RecipeError(f"no recipe {rid!r}" + (f" v{v}" if v is not None else ""))
    return rec


def recipe_tool_result(name: str, arguments: dict) -> dict:
    """The Recipe + Module tools. MCP callers are agents: ``surface='mcp'``, so
    an owner action token is refused here by the store itself, and a gate ref
    counts only as the owner's own answer for exactly this effect (B1)."""
    from okuro.ai_models import recipes as R

    if name in ("runtimes_propose", "runtimes_register"):
        return runtime_tool_result(name, arguments)
    try:
        if name == "recipes_write":
            row = R.write(arguments.get("draft") or {}, created_by="mcp")
            # review N1: what the write warns about reaches the author
            return {"success": True, "recipe": _recipe_brief(row),
                    **({"warnings": row["warnings"]} if row.get("warnings") else {})}
        if name == "recipes_add_test_run":
            run = R.add_test_run(str(arguments.get("recipe_id") or ""),
                                 int(arguments.get("version") or 0),
                                 arguments.get("run") or {}, created_by="mcp")
            return {"success": True, "test_run": run}
        if name == "recipes_set_live":
            row = R.set_live(str(arguments.get("recipe_id") or ""),
                             int(arguments.get("version") or 0),
                             str(arguments.get("decision_ref") or ""), surface="mcp",
                             actor="mcp", caller_task_id=_caller_task_id())
            return {"success": True, "recipe": _recipe_brief(row)}
        if name == "recipes_dry_check":
            from okuro.inference.recipe_dry_check import dry_check

            return {"success": True, **dry_check(_dry_check_subject(arguments),
                                                 revision=arguments.get("revision"))}
        if name == "modules_create":
            row = R.create_module(str(arguments.get("mode") or ""),
                                  str(arguments.get("decision_ref") or ""), surface="mcp",
                                  actor="mcp", label=arguments.get("label"),
                                  placement=arguments.get("placement"),
                                  request_id=arguments.get("request_id"),
                                  caller_task_id=_caller_task_id(),
                                  ports=arguments.get("ports") or None)
            return {"success": True, "module": row}
        if name == "modules_set_live":
            row = R.set_module_live(str(arguments.get("module_id") or ""),
                                    str(arguments.get("decision_ref") or ""), surface="mcp",
                                    actor="mcp", caller_task_id=_caller_task_id())
            return {"success": True, "module": row}
        if name == "recipes_harvest":
            from okuro.ai_models.levers.harvest import HarvestError, harvest_and_store

            v = arguments.get("version")
            try:
                out = harvest_and_store(str(arguments.get("recipe_id") or ""),
                                        int(v) if v is not None else None,
                                        dry_run=bool(arguments.get("dry_run", True)),
                                        created_by="mcp")
            except HarvestError as exc:
                return {"success": False, "error": str(exc)}
            return {"success": True, **out}
        if name == "modules_lever_vocab":
            mid = arguments.get("module_id")
            if mid:
                return {"success": True, "vocab": R.lever_vocab(str(mid))}
            return {"success": True, "vocab": [R.lever_vocab(m["id"])
                                               for m in R.list_modules()]}
        if name == "modules_lever_vocab_write":
            return {"success": True, "vocab": R.write_lever_vocab(
                str(arguments.get("module_id") or ""), arguments.get("terms") or [],
                actor="mcp")}
        if name == "modules_lever_vocab_confirm":
            return {"success": True, "vocab": R.confirm_lever_vocab(
                str(arguments.get("module_id") or ""), str(arguments.get("decision_ref") or ""),
                surface="mcp", actor="mcp", caller_task_id=_caller_task_id())}
        if name == "recipes_translate":
            from okuro.inference.recipe_translator import TranslatorFailed, dry_run
            from okuro.media.module_runner import RunRefused

            v = arguments.get("version")
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, str))
                                  or not str(v).strip().isdigit()):
                return {"success": False, "error": f"version is a whole number, not {v!r}"}
            try:
                out = dry_run(str(arguments.get("recipe_id") or ""),
                              str(arguments.get("words") or ""),
                              version=int(v) if v is not None else None,
                              quality=arguments.get("quality"), mode=arguments.get("mode"))
            except (TranslatorFailed, RunRefused, ValueError) as exc:
                return {"success": False, "error": str(exc)}
            return {"success": True, **out}
    except (R.RecipeError, R.DecisionRefused) as exc:
        return {"success": False, "error": str(exc)}
    return {"success": False, "error": f"unknown tool {name}"}


def runtime_tool_result(name: str, arguments: dict) -> dict:
    """runtimes_propose / runtimes_register (runtimes as data). An MCP caller
    is an agent: registering needs the owner's own register-runtime answer."""
    from okuro.inference import runtime_data as RD

    try:
        if name == "runtimes_propose":
            row = RD.propose(arguments.get("spec") or {}, created_by="mcp")
        else:
            row = RD.register(str(arguments.get("name") or ""),
                              str(arguments.get("decision_ref") or ""),
                              caller_task_id=_caller_task_id(), actor="mcp")
    except RD.RuntimeDataError as exc:
        return {"success": False, "error": str(exc)}
    return {"success": True, "runtime": {k: row.get(k) for k in
                                         ("name", "status", "spec_sha256", "spec",
                                          "decision_ref", "registered_at")}}


def _recipe_brief(row: dict) -> dict:
    keys = ("id", "version", "module", "model_ref", "modes", "status", "runner",
            "supersedes", "settings", "lineage")
    out = {k: row.get(k) for k in keys}
    out["graph_per_mode"] = sorted(row.get("graphs") or {})
    return out


def best_engine_result(arguments: dict) -> dict:
    """The "best for X" answer without engine ids (those stay in Details)."""
    from okuro.ai_models.better import best_for

    ans = best_for(str(arguments.get("question") or ""))
    return {k: ans.get(k) for k in ("ability", "ability_name", "topic", "answer",
                                    "reason", "speed_text", "label")}


def get_tools() -> list[Tool]:
    return [
        _make_tool(_live_abilities()),
        BEST_ENGINE_TOOL,
        *RECIPE_TOOLS,
        Tool(
            name="illustrate",
            description=(
                "Create an illustration for a TOPIC on-box, on okuro's own models, "
                "and index it in the okuro asset store. style='noir' (default) "
                "composes a mono 'Architecture Noir' VECTOR SVG (GPU-free, on-brand "
                "for okuro / architecture-noir) via okuro's native "
                "bridge; style='photoreal' renders a raster image via okuro's local "
                "ComfyUI (GPU + edition/licence-gated). fmt=svg|png|webm for noir "
                "(raster is png). Returns the inline svg / data-URI plus the asset id "
                "(a durable, reusable deliverable). Returns an error envelope when "
                "the requested engine is unavailable — nothing is created."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "topic": {"type": "string", "description": "what to illustrate."},
                    "style": {"type": "string", "enum": ["noir", "vector", "auto", "photoreal", "raster"], "description": "noir/vector (default) or photoreal (ComfyUI)."},
                    "fmt": {"type": "string", "enum": ["svg", "png", "webm"], "description": "noir output format (default svg); raster is always png."},
                    "category": {"type": "string", "description": "optional visual template hint (architecture|flow|comparison|hierarchy|network|concept|…)."},
                    "caption": {"type": "string"},
                    "persist": {"type": "boolean", "description": "index in the asset store (default true)."},
                },
                "required": ["topic"],
            },
        ),
        Tool(
            name="narrate",
            description=(
                "Turn TEXT into a spoken audio clip on-box via okuro's local TTS "
                "(Orpheus/Kokoro — no API key, no GPU) and index it in the okuro "
                "asset store as a first-class STUDIO audio asset (source=studio, "
                "kind=audio). The studio-audio parallel of `illustrate` — a podcast/"
                "narration becomes a durable, reusable media asset. Returns the "
                "audio data-URI + duration + the asset id, or an error envelope when "
                "TTS is unavailable."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "the text to speak."},
                    "voice": {"type": "string", "description": "optional voice id (default the narrator voice)."},
                    "title": {"type": "string", "description": "asset title (default: opening words)."},
                    "persist": {"type": "boolean", "description": "index in the asset store (default true)."},
                },
                "required": ["text"],
            },
        ),
    ]


def make_result(arguments: dict, *, queue=None, timeout: float = 900.0) -> dict:
    """Run one ability through Make's line and describe the outcome.

    ``done`` → the results as Made items (kind, name, file url, the Made
    link) and, for text answers, the text; ``needs_setup`` → the ability's
    state and the set-up card's facts (the chat renders the SAME card as
    Make); ``waiting``/``running`` when it outlives ``timeout`` (it still
    lands in Made); ``failed`` with the reason.
    """
    from okuro.media import made, make

    q = queue or make.QUEUE
    ability = str(arguments.get("ability") or "").strip().lower()
    words = str(arguments.get("words") or "").strip()
    quality = "best" if arguments.get("quality") == "best" else "quick"
    settings: dict = {}
    if arguments.get("image"):
        # a picture to start from, for ANY Module: one that cannot take it
        # refuses with the reason (the picture-in rule, media/picture_in)
        settings["image"] = str(arguments["image"]).strip()
    if arguments.get("strength") is not None:
        try:
            settings["strength"] = float(arguments["strength"])
        except (TypeError, ValueError):
            return {"success": False, "error": "strength is a number from 0 to 1"}
    if ability == "film" and arguments.get("seconds"):
        settings["seconds"] = int(arguments["seconds"])
    if ability == "draw":
        if arguments.get("shape"):
            settings["shape"] = str(arguments["shape"]).strip().lower()
        if arguments.get("count"):
            settings["count"] = int(arguments["count"])
    if ability == "see" and not words:
        words = make.SEE_DEFAULT_QUESTION
    lever_values = arguments.get("lever_values") or None
    if lever_values is not None and not isinstance(lever_values, dict):
        return {"success": False, "error": "lever_values must be an object {lever_id: value}"}
    request: dict = {"ability": ability, "words": words, "quality": quality,
                     "settings": settings or None, "lever_values": lever_values}
    camera = arguments.get("camera") or None
    if camera is not None:
        if not isinstance(camera, dict):
            return {"success": False, "error": "camera must be an object {v, shot|move, set}"}
        if arguments.get("tweak_of"):
            return {"success": False, "error": "a tweak changes only lever_values: it keeps "
                                               "the item's own camera"}
        request["camera"] = camera
    if arguments.get("tweak_of"):
        from okuro.assets import store

        row = store.get_asset(str(arguments["tweak_of"]).strip())
        if not row:
            return {"success": False, "error": "unknown Made item to tweak"}
        try:
            request = make.tweak_from_asset(row, lever_values or {},
                                            words=arguments.get("tweak_words"))
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
    try:
        job = q.run_and_wait(timeout=timeout, **request)
    except make.NotReady as exc:
        row = exc.ability
        return {"success": False, "needs_setup": row.get("state") != "ready",
                "ability": row.get("id") or ability, "name": row.get("name"),
                "state": row.get("state"), "label": row.get("label"),
                "message": row.get("message"),
                "setup": make._setup_offer(row) if row.get("state") != "ready" else None}
    except KeyError:
        return {"success": False, "error": f"unknown ability {ability!r}"}
    except ValueError as exc:
        return {"success": False, "error": str(exc)}
    out: dict = {"success": job.state == make.DONE, "ability": job.ability,
                 "state": job.state, "job_id": job.id, "wall_s": job.wall_s,
                 "cloud": job.engine == make.CLOUD_DRAW}
    if job.state == make.FAILED:
        out["error"] = job.error or "could not finish this one"
        return out
    if job.state != make.DONE:
        # a GPU wait is a queue state (owner 2026-11-03): say what it waits for
        out["message"] = (f"{job.message} — it stays in line and will be in Made when it is "
                          "done." if job.gpu_wait and job.state == make.WAITING else
                          "Still working — it will be in Made when it is done.")
        return out
    items = []
    for aid in job.asset_ids:
        it = made.get_made(aid, text_limit=4000)
        if not it:
            continue
        entry = {"made_id": it["id"], "kind": it["kind"], "name": it["name"],
                 "url": it["url"], "mime": it.get("mime"),
                 "made_url": MADE_URL.format(id=it["id"])}
        if it.get("text"):
            entry["text"] = it["text"]
        items.append(entry)
    out["made"] = items
    return out


async def handle_tool(name: str, arguments: dict) -> list[TextContent]:
    if name == "make":
        return [TextContent(type="text", text=json.dumps(make_result(arguments)))]
    if name == "best_engine":
        return [TextContent(type="text", text=json.dumps(best_engine_result(arguments)))]
    if name in RECIPE_TOOL_NAMES:
        return [TextContent(type="text", text=json.dumps(
            recipe_tool_result(name, arguments), default=str))]

    if name == "narrate":
        from okuro.media.audio import narrate

        text = (arguments.get("text") or "").strip()
        if not text:
            return [TextContent(type="text", text=json.dumps({"error": "text required"}))]
        block = narrate(
            text,
            voice=(arguments.get("voice") or None),
            title=(arguments.get("title") or None),
            persist=arguments.get("persist", True),
        )
        if not block:
            return [TextContent(type="text", text=json.dumps({
                "error": "TTS unavailable (no engine/voice ready).",
            }))]
        # NEVER return the base64 data-URI here — it is ~100KB+ and blows the tool
        # channel. The asset_id is the durable handle: fetch bytes via the asset
        # store / GET /api/assets/media/{id}/file.
        return [TextContent(type="text", text=json.dumps({
            "success": True,
            "kind": "audio",
            "duration": block.get("duration"),
            "voice": block.get("voice"),
            "caption": block.get("caption"),
            "asset_id": block.get("asset_id"),
            "data_bytes": len(block.get("src") or ""),
        }))]

    if name != "illustrate":
        return [TextContent(type="text", text=f"Unknown tool: {name}")]

    from okuro.media.illustrate import illustrate

    topic = (arguments.get("topic") or "").strip()
    if not topic:
        return [TextContent(type="text", text=json.dumps({"error": "topic required"}))]

    block = illustrate(
        topic,
        style=(arguments.get("style") or "noir"),
        fmt=(arguments.get("fmt") or "svg"),
        category=(arguments.get("category") or None),
        caption=(arguments.get("caption") or None),
        persist=arguments.get("persist", True),
    )
    if not block:
        return [TextContent(type="text", text=json.dumps({
            "error": "illustration engine unavailable for the requested style "
                     "(photoreal needs a ready ComfyUI + edition; noir needs the bridge).",
        }))]

    # The inline svg / data-URI can be large (a raster data-URI is ~100KB+) — do
    # NOT return it on the tool channel. The asset_id is the durable handle; fetch
    # bytes via the asset store / GET /api/assets/media/{id}/file.
    return [TextContent(type="text", text=json.dumps({
        "success": True,
        "style": block.get("style"),
        "fmt": block.get("fmt"),
        "mime": block.get("mime"),
        "caption": block.get("caption"),
        "asset_id": block.get("asset_id"),
        "cache_hit": block.get("cache_hit"),
        "data_bytes": len(block.get("svg") or block.get("src") or ""),
    }))]
