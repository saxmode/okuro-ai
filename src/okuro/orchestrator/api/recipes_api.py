# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: HTTP surface of the Module contract + Recipe store (okuro-produce
#          R1). Reads for the UI; the same writes the MCP tools offer; and the
#          OWNER's live switch. owner_action is honoured ONLY when the request
#          carries the master API token (keyring okuro/api_token — the token the
#          okuro web UI session holds, handed out by /api/auth/token to a
#          trusted local UID, okuro.keys.local_trust) — the same single
#          credential BearerAuthMiddleware checks. Anything else (a tool token
#          of any scope, a session bearer, nothing) is not the owner. The GPU
#          owner's token store is deliberately NOT imported here (merge-safety
#          rule, tests/inference/test_gpu_owner_merge_safety.py). An agent's
#          route to live is a resolved gate (gate:<task>/<gate>).
# index:
#   router_modules  GET /api/modules · GET /api/modules/{id}
#                   POST /api/modules (a DRAFT Module for a mode, R7 — owner / gate)
#                   POST /api/modules/{id}/live (draft -> live — owner / gate)
#                   GET /api/modules/{id}/lever-vocab · POST …/lever-vocab/confirm
#                   (levers W1: the owner confirms a Module's vocabulary once)
#   router_recipes  GET /api/recipes · GET /api/recipes/{id}[?version=]
#                   GET /api/recipes/{id}/export · POST /api/recipes (draft)
#                   POST /api/recipes/{id}/test-runs · POST /api/recipes/{id}/live
#                   GET /api/recipes/events (decision events: who / how / previous live)
#                   POST /api/recipes/{id}/compare (owner: 2-3 versions x prompts, R5;
#                   every file port of the Module as shared inputs; refused at
#                   submit when a version cannot use a given file)
#                   GET /api/recipes/{id}/takes (the file ports each version reads)
#                   GET /api/recipes/{id}/verdicts[?version=&batch=] (rating + comment
#                   + executed settings per result — a query over assets, R5)
#                   POST /api/recipes/{id}/harvest {version?, dry_run} (levers W1)
#   def owner_caller  (master API token -> the owner; any other credential -> 403)
# AGENT_HEADER_END -->
"""/api/modules + /api/recipes."""

from __future__ import annotations

import hmac
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

router_modules = APIRouter(prefix="/api/modules", tags=["modules"])
router_recipes = APIRouter(prefix="/api/recipes", tags=["recipes"])


def _fail(exc: Exception) -> HTTPException:
    from okuro.ai_models import recipes as R

    if isinstance(exc, R.DecisionRefused):
        return HTTPException(status_code=403, detail=str(exc))
    return HTTPException(status_code=409, detail=str(exc))


@router_modules.get("")
def modules_list(status: Optional[str] = None) -> dict:
    from okuro.ai_models import recipes as R

    return {"modules": R.list_modules(status=status)}


class ModuleBody(BaseModel):
    """A DRAFT Module for a mode no live Module covers (R7). Exactly one of
    ``decision_ref`` (a resolved gate) or ``owner_action`` (the owner's own
    click — master API token only)."""
    mode: str
    label: Optional[str] = None
    placement: Optional[str] = None
    request_id: Optional[str] = None
    decision_ref: Optional[str] = None
    owner_action: bool = False
    #: more ports the Module declares as data ({port: {media, required?, role?,
    #: slots?}}) — checked by the store (recipes.check_ports), refused loudly
    ports: Optional[dict] = None


def _decision(request: Request, decision_ref: Optional[str], owner_action: bool
              ) -> tuple[str, str, str]:
    """(decision_ref, surface, actor) — the SAME rule as the Recipe live
    switch: an owner claim needs the master token (a tool token of any scope
    is refused, 403); a gate ref decides by itself."""
    from okuro.ai_models import recipes as R

    if bool(owner_action) == bool(decision_ref):
        raise HTTPException(400, "give decision_ref (gate:<task>/<gate>) or owner_action=true")
    if owner_action or str(decision_ref).startswith("owner:"):
        who = owner_caller(request)
        return R.owner_token("api"), "api", who["actor"]
    actor = "master_token" if _is_master(_presented_token(request)) else "api-caller"
    return str(decision_ref), "api-gate", actor


@router_modules.post("")
def modules_create(body: ModuleBody, request: Request) -> dict:
    """Create a DRAFT Module (owner or resolved gate only)."""
    from okuro.ai_models import recipes as R

    ref, surface, actor = _decision(request, body.decision_ref, body.owner_action)
    try:
        return R.create_module(body.mode, ref, surface=surface, actor=actor, label=body.label,
                               placement=body.placement, request_id=body.request_id,
                               ports=body.ports)
    except (R.RecipeError, R.DecisionRefused) as exc:
        raise _fail(exc)


class ModuleLiveBody(BaseModel):
    decision_ref: Optional[str] = None
    owner_action: bool = False


@router_modules.post("/{module_id}/live")
def modules_set_live(module_id: str, body: ModuleLiveBody, request: Request) -> dict:
    """A DRAFT Module goes live (needs a live Recipe; owner or resolved gate)."""
    from okuro.ai_models import recipes as R

    ref, surface, actor = _decision(request, body.decision_ref, body.owner_action)
    try:
        return R.set_module_live(module_id, ref, surface=surface, actor=actor)
    except (R.RecipeError, R.DecisionRefused) as exc:
        raise _fail(exc)


@router_modules.get("/{module_id}/lever-vocab")
def modules_lever_vocab(module_id: str) -> dict:
    """A Module's lever vocabulary + whether the owner confirmed it (levers W1)."""
    from okuro.ai_models import recipes as R

    try:
        return R.lever_vocab(module_id)
    except R.RecipeError as exc:
        raise HTTPException(404, str(exc))


@router_modules.post("/{module_id}/lever-vocab/confirm")
def modules_lever_vocab_confirm(module_id: str, body: ModuleLiveBody,
                                request: Request) -> dict:
    """The owner confirms a Module's lever vocabulary once (owner or resolved gate)."""
    from okuro.ai_models import recipes as R

    ref, surface, actor = _decision(request, body.decision_ref, body.owner_action)
    try:
        return R.confirm_lever_vocab(module_id, ref, surface=surface, actor=actor)
    except (R.RecipeError, R.DecisionRefused) as exc:
        raise _fail(exc)


@router_modules.get("/{module_id}")
def modules_get(module_id: str) -> dict:
    from okuro.ai_models import recipes as R

    m = R.get_module(module_id)
    if m is None:
        raise HTTPException(404, f"no Module {module_id}")
    return m


@router_recipes.get("")
def recipes_list(module: Optional[str] = None, model_ref: Optional[str] = None,
                 status: Optional[str] = None) -> dict:
    from okuro.ai_models import recipes as R

    rows = R.list_recipes(module=module, model_ref=model_ref, status=status)
    for r in rows:
        r.pop("graph", None)   # the list stays light; GET /{id} carries the graph
    return {"recipes": rows}


@router_recipes.get("/{recipe_id:path}/export")
def recipes_export(recipe_id: str, version: Optional[int] = None) -> dict:
    from okuro.ai_models import recipes as R

    try:
        return R.export_recipe(recipe_id, version)
    except R.RecipeError as exc:
        raise HTTPException(404, str(exc))


class DraftBody(BaseModel):
    draft: dict


@router_recipes.post("")
def recipes_write(body: DraftBody) -> dict:
    from okuro.ai_models import recipes as R

    try:
        return R.write(body.draft, created_by="api")
    except R.RecipeError as exc:
        raise _fail(exc)


class TestRunBody(BaseModel):
    version: int
    run: dict


@router_recipes.post("/{recipe_id:path}/test-runs")
def recipes_add_test_run(recipe_id: str, body: TestRunBody) -> dict:
    from okuro.ai_models import recipes as R

    try:
        return R.add_test_run(recipe_id, body.version, body.run, created_by="api")
    except R.RecipeError as exc:
        raise _fail(exc)


class ComparePrompt(BaseModel):
    words: str = ""
    #: a Made picture to start from (Film from a picture)
    image: Optional[str] = None


class CompareBody(BaseModel):
    """2-3 versions of this Recipe x 0-6 prompt rows; each row runs every
    version with the same words, the same input files and the same seed."""
    versions: list[int]
    prompts: list[ComparePrompt] = []
    #: the input files every row and version gets, by the Module's port name
    #: ({port: Made item id}: the start picture, a mask, a reference picture,
    #: a sound …) — the request settings Make reads for each declared port
    inputs: dict[str, str] = {}
    quality: str = "quick"
    #: one seed for every row; omitted = each row draws its own
    seed: Optional[int] = None


def _compare_rows(mod: dict, body: CompareBody) -> list[tuple[str, dict]]:
    """``[(words, settings)]`` per row — every file port read from the
    Module's row (data): a port the Module does not have, a required port left
    empty, a Module that needs words with no words, is a 422 naming it. A
    Module that takes no words (a picture-only Upscale) runs ONE row of its
    files."""
    from okuro.ai_models import recipes as R

    try:
        ports = R.check_ports(mod.get("ports") or {}, where=f"Module {mod.get('id')} ports",
                              stored=True)
    except R.RecipeError as exc:
        raise HTTPException(422, str(exc))
    files = {p: s for p, s in ports.items() if s["media"] != "text"}
    words_port = next((s for s in ports.values() if s["media"] == "text"), None)
    given = {str(k): str(v) for k, v in (body.inputs or {}).items() if v}
    unknown = sorted(set(given) - set(files))
    if unknown:
        raise HTTPException(422, f"{mod.get('label') or mod.get('id')} has no file port "
                                 f"{', '.join(unknown)} (its file ports: {', '.join(files) or 'none'})")
    prompts = list(body.prompts or [])
    if not prompts:
        if words_port is not None and words_port.get("required", True):
            raise HTTPException(422, "give at least one row of words")
        if not given:
            raise HTTPException(422, "give the files it starts from")
        prompts = [ComparePrompt(words="")]
    if words_port is not None and words_port.get("required", True) and any(
            not (p.words or "").strip() for p in prompts):
        raise HTTPException(422, "every prompt row has words")
    rows = []
    for p in prompts:
        settings = dict(given)
        if p.image:
            settings["image"] = p.image
        missing = [port for port, s in files.items() if s.get("required") and not settings.get(port)]
        if missing:
            raise HTTPException(422, f"{mod.get('label') or mod.get('id')} needs "
                                     f"{', '.join(missing)} to run — give it in inputs")
        rows.append((str(p.words or "").strip(), settings))
    return rows


#: rows per compare (each row = 2-3 GPU runs on Make's line)
COMPARE_MAX_ROWS = 6


def _refuse_unfit(recipe_id: str, mod: dict, versions: list[int],
                  plan: list[tuple[str, dict]]) -> None:
    """Before anything is queued: every version must be able to use every
    file a row brings — the run's own rule (recipes.version_fit: the mode it
    would pick, the ports it would drop). Otherwise ONE 422 naming each
    version and what it cannot use ("version 6 cannot use a reference
    picture (ref_1)") — never doomed runs on Make's line. An empty optional
    port is never one."""
    from okuro.ai_models import recipes as R
    from okuro.media.module_runner import _noun

    ports = R.file_ports(mod)
    problems: list[str] = []
    for v in versions:
        rec = R.get(recipe_id, int(v))
        if rec is None:
            raise HTTPException(404, f"no recipe {recipe_id} v{v}")
        said: list[str] = []
        for _words, settings in plan:
            fit = R.version_fit(rec, mod, settings)
            if fit["refusal"]:
                said.append(fit["refusal"])
            for port in fit["unread"]:
                said.append(f"{_noun(port, ports[port])} ({port})")
        if said:
            problems.append(f"version {v} cannot use " + ", ".join(dict.fromkeys(said)))
    if problems:
        raise HTTPException(422, "; ".join(problems) + " — take those files away or pick "
                                 "versions that can use them")


@router_recipes.post("/{recipe_id:path}/compare", status_code=202)
def recipes_compare(recipe_id: str, body: CompareBody, request: Request) -> dict:
    """Run Recipe VERSIONS side by side (R5) without touching live. OWNER
    only (master API token = the okuro web UI session / the owner's scripts):
    a test run of a draft is the owner's / orchestrator's call, never the
    public Make page's. One batch id (``group``) covers every row."""
    import time as _time

    from okuro.ai_models import better as B
    from okuro.ai_models import recipes as R
    from okuro.media import make

    owner_caller(request)
    if len(body.prompts or []) > COMPARE_MAX_ROWS:
        raise HTTPException(422, f"give up to {COMPARE_MAX_ROWS} prompts")
    if body.quality not in R.QUALITIES:
        raise HTTPException(422, "quality is quick or best")
    first = R.get(recipe_id)
    if first is None:
        raise HTTPException(404, f"no recipe {recipe_id}")
    mod = R.get_module(first["module"])
    if mod is None:
        raise HTTPException(404, f"no Module {first['module']}")
    plan = _compare_rows(mod, body)
    _refuse_unfit(recipe_id, mod, body.versions, plan)
    group = f"cmp-{int(_time.time() * 1000)}"
    rows = []
    try:
        # every port file goes in as Make takes it (settings[port] = Made item
        # id, routed by the pinned Recipe); Make's own input checks run on each
        # submit (picture-in rule, an isolation's input check)
        for words, settings in plan:
            row = B.compare(first["module"], words,
                            recipe_versions=[(recipe_id, v) for v in body.versions],
                            seed=body.seed, quality=body.quality, settings=settings or None,
                            group=group)
            rows.append({**row, "inputs": dict(settings)})
    except make.NotReady as exc:
        raise HTTPException(409, str(exc))
    except (R.RecipeError, ValueError) as exc:
        raise HTTPException(422, str(exc))
    return {"group": group, "recipe_id": recipe_id, "module": first["module"],
            "versions": list(body.versions), "quality": body.quality, "rows": rows}


class HarvestBody(BaseModel):
    version: Optional[int] = None
    dry_run: bool = True


@router_recipes.post("/{recipe_id:path}/harvest")
def recipes_harvest(recipe_id: str, body: HarvestBody) -> dict:
    """ParamSpec rows of one version (levers W1). dry_run (default) writes
    nothing; else a draft in place, a tested/live version -> a NEW draft."""
    from okuro.ai_models import recipes as R
    from okuro.ai_models.levers.harvest import HarvestError, harvest_and_store

    try:
        return harvest_and_store(recipe_id, body.version, dry_run=body.dry_run,
                                 created_by="api")
    except (HarvestError, R.RecipeError) as exc:
        raise _fail(exc)


@router_recipes.get("/{recipe_id:path}/takes")
def recipes_takes(recipe_id: str) -> dict:
    """What each version of this Recipe can read — the file ports per
    declared mode and over all of them (recipes.version_takes) — and the
    Module's file ports: what a side-by-side setup offers before anything
    runs."""
    from okuro.ai_models import recipes as R

    rows = R.versions(recipe_id)
    if not rows:
        raise HTTPException(404, f"no recipe {recipe_id}")
    mod = R.get_module(rows[0]["module"])
    if mod is None:
        raise HTTPException(404, f"no Module {rows[0]['module']}")
    try:
        files = R.file_ports(mod)
    except R.RecipeError as exc:
        raise HTTPException(422, str(exc))
    return {"recipe_id": recipe_id, "module": mod["id"], "ports": files,
            "versions": [{"version": r["version"], "status": r["status"],
                          **R.version_takes(r, mod)} for r in rows]}


@router_recipes.get("/{recipe_id:path}/proof")
def recipes_proof(recipe_id: str, version: int) -> dict:
    """One version named by its test, as every go-live confirm names it
    (ai_models.readiness.proof_says): ``{recipe, version, says, proof}`` —
    the test runs and the owner's own ratings of its results, never a model
    name in ``says``. Read only."""
    from okuro.ai_models import readiness as RD
    from okuro.ai_models import recipes as R

    if R.get(recipe_id, version) is None:
        raise HTTPException(404, f"no recipe {recipe_id} v{version}")
    [choice] = RD.name_choices([{"recipe": recipe_id, "version": int(version)}])
    return {"recipe": recipe_id, "version": int(version), "says": choice["says"],
            "proof": choice["proof"]}


@router_recipes.get("/{recipe_id:path}/verdicts")
def recipes_verdicts(recipe_id: str, version: Optional[int] = None,
                     batch: Optional[str] = None) -> dict:
    """Per result of this Recipe (or one version / one compare batch): the
    owner's rating + comment and the executed settings from meta.run."""
    from okuro.ai_models import recipes as R

    return {"recipe_id": recipe_id, "version": version, "batch": batch,
            "verdicts": R.verdicts(recipe_id, version, batch=batch)}


def _master_token() -> Optional[str]:
    """The orchestrator's master API token (keyring ``okuro/api_token``) —
    the one BearerAuthMiddleware checks; read from the running app, never a
    second copy."""
    from okuro.orchestrator.api import main

    return getattr(main, "_API_TOKEN", None)


def _presented_token(request: Request) -> Optional[str]:
    """The bearer the request carries — read exactly where
    BearerAuthMiddleware reads it: ``Authorization: Bearer <t>`` or ``?token=``."""
    auth = request.headers.get("authorization", "")
    if auth.startswith("Bearer "):
        return auth[7:] or None
    return request.query_params.get("token") or None


def _is_master(token: Optional[str]) -> bool:
    master = _master_token()
    return bool(token and master and hmac.compare_digest(token.encode(), master.encode()))


def owner_caller(request: Request) -> dict:
    """Prove the caller is the OWNER, or raise 403.

    The owner = whoever presents the master API token: the okuro web UI
    session (it fetched that token from /api/auth/token as a trusted local
    UID) or the owner's own scripts using keyring ``okuro/api_token``. Every
    other credential — a tool token of any scope, a per-session bearer, none —
    is refused, even if a future middleware lets it reach this route."""
    if _is_master(_presented_token(request)):
        return {"actor": "master_token", "surface": "api"}
    raise HTTPException(403, "owner_action needs the owner's web UI session or the master API "
                             "token — a tool token or any other credential cannot act for the "
                             "owner")


class LiveBody(BaseModel):
    """Exactly one of ``decision_ref`` (a resolved gate) or ``owner_action``
    (the owner's own click on his UI)."""
    version: int
    decision_ref: Optional[str] = None
    owner_action: bool = False


@router_recipes.post("/{recipe_id:path}/live")
def recipes_set_live(recipe_id: str, body: LiveBody, request: Request) -> dict:
    """Move live. ``owner_action`` (or an ``owner:`` decision_ref) only with
    the master API token; a ``gate:<task>/<gate>`` ref of a RESOLVED gate from
    any authenticated caller. Either way one decision event names who/how."""
    from okuro.ai_models import recipes as R

    if bool(body.owner_action) == bool(body.decision_ref):
        raise HTTPException(400, "give decision_ref (gate:<task>/<gate>) or owner_action=true")
    owner_claim = body.owner_action or str(body.decision_ref).startswith("owner:")
    if owner_claim:
        who = owner_caller(request)
        ref, surface, actor = R.owner_token("api"), "api", who["actor"]
    else:
        ref = str(body.decision_ref)
        actor = "master_token" if _is_master(_presented_token(request)) else "api-caller"
        # a gate ref decides by itself; the caller only delivers it, so the
        # surface is NOT an owner surface (an owner: ref would be refused)
        surface = "api-gate"
    try:
        return R.set_live(recipe_id, body.version, ref, surface=surface, actor=actor)
    except (R.RecipeError, R.DecisionRefused) as exc:
        raise _fail(exc)


@router_recipes.get("/events")
def recipes_events(recipe_id: Optional[str] = None, kind: Optional[str] = None,
                   limit: int = 200) -> dict:
    """Decision events across Recipes: who (actor), how (surface), what
    (decision_ref + decision), recipe id/version, previous live."""
    from okuro.ai_models import recipes as R

    return {"events": R.events(recipe_id, kind=kind, limit=limit)}


@router_recipes.get("/{recipe_id:path}")
def recipes_get(recipe_id: str, version: Optional[int] = None) -> dict:
    from okuro.ai_models import recipes as R

    row = R.get(recipe_id, version)
    if row is None:
        raise HTTPException(404, f"no recipe {recipe_id}")
    row["versions"] = [{"version": v["version"], "status": v["status"]}
                       for v in R.versions(recipe_id)]
    row["test_runs"] = R.test_runs(recipe_id, row["version"])
    # which declared modes a run proved, and the contract's refusal for the rest
    row["coverage"] = R.coverage(recipe_id, row["version"])
    row["events"] = R.events(recipe_id)
    return row
