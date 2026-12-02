# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Generation service facade — the ONE call the MCP tool + web UI share
#          for "generate with a model". Ties the pieces together: prompt
#          optimisation (ai_models.optimize.condition_for_model — the model-
#          prompting-expert seam; on a Recipe run the Recipe's OWN prompt
#          step instead — inference/recipe_translator, okuro-produce P2),
#          workflow resolution (the live Recipe of the
#          Module × model when one exists — ai_models.recipes.recipe_for —
#          else the comfy_registry fallback), the
#          edition + 3-state commercial gate, and execution (comfy.ComfyAdapter).
#          Also exposes the UI readiness check ("no workflow for SD3.5-large yet
#          — create one?"). Transport-agnostic: no HTTP/MCP here, just the
#          orchestration, so every entry-point wraps the same logic (DP10).
# index:
#   GenerationRequest / Readiness / GenerationOutcome   (contracts)
#   def picture_size              (start picture -> (w, h) for a Recipe's size_rule)
#   class GenerationService
#     readiness / generate
# AGENT_HEADER_END -->
"""Generation service facade.

The product flow is: choose a model → (workflow ready?) → optimise the prompt for
that model → generate → result. This module is the seam where those steps are
composed once, so the MCP tool, the Models-page UI, and the workflow-designer
orchestration task all call the same thing rather than re-implementing the glue.

Collaborators are injected (adapter, registry, prompt optimiser) so the facade
is unit-testable without a live ComfyUI, and so the prompt optimiser can be the
real ``condition_for_model`` in production or a stub in tests.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

from okuro.inference.comfy import ComfyAdapter, ComfyEndpoint
from okuro.inference.comfy_registry import GenerativeWorkflowRegistry

TEXT_TO_IMAGE = "text-to-image"


@dataclass
class GenerationRequest:
    """A user's request to generate with a chosen model."""

    prompt: str
    model_id: str                       # okuro model id — prompting knowledge + registry key
    ckpt_name: str                      # checkpoint filename as ComfyUI addresses it
    family: Optional[str] = None        # lineage family (licence gate + prompt dialect)
    task: str = TEXT_TO_IMAGE
    license: Optional[dict] = None      # gate input (None = skip commercial gate)
    org_revenue_usd: Optional[float] = None
    base_model: Optional[str] = None
    seed: Optional[int] = None
    width: Optional[int] = None
    height: Optional[int] = None
    params_override: dict = field(default_factory=dict)  # preset tier params (steps/cfg/sampler/…)
    negative_extra: str = ""                             # preset style negatives, merged into the plan
    components: Optional[dict] = None                     # split-weight model {unet, clip:[…], vae}
    batch_size: int = 1                                   # pictures per run (one latent batch, one seed)
    endpoint: Optional[ComfyEndpoint] = None
    # The Recipe seam (okuro-produce R1/R2): the Module this run belongs to and
    # the input set it uses; or an explicit Recipe version (a test/compare run).
    module: Optional[str] = None
    mode: Optional[str] = None
    recipe: Optional[dict] = None
    quality: Optional[str] = None                         # quick | best (the Recipe maps it)
    user_params: dict = field(default_factory=dict)       # Module-level knobs only (seconds, …)
    # MEASURED seconds a run of this shape took here (Make's past runs), when
    # known — informs the execution budget (comfy.execution_budget).
    expected_s: Optional[float] = None


@dataclass
class Readiness:
    """Whether a model+task can be generated now, and why not if not."""

    model_id: str
    task: str
    workflow_ready: bool
    workflow_id: Optional[str]
    reason: str  # user-facing: "ready" | "no workflow yet — create one?"


@dataclass
class GenerationOutcome:
    images: list[bytes]
    prompt_plan: dict
    workflow_id: Optional[str]
    license: dict
    seed: int
    endpoint: str
    meta: dict = field(default_factory=dict)
    # A video graph returns clips, not pictures. Carried here so no
    # caller of the facade can silently drop a rendered clip again (p3 M6).
    videos: list[bytes] = field(default_factory=list)


def picture_size(path) -> Optional[tuple[int, int]]:
    """(width, height) of a picture file — its header only; None when it is
    not a readable picture (the size rule then has no aspect to work from)."""
    try:
        from PIL import Image

        with Image.open(path) as im:
            return int(im.width), int(im.height)
    except Exception:  # noqa: BLE001 — unreadable picture = no aspect
        return None


class GenerationService:
    """Compose prompt-optimise → resolve-workflow → gate → execute for one model."""

    def __init__(
        self,
        adapter: ComfyAdapter,
        registry: GenerativeWorkflowRegistry,
        *,
        optimize: Optional[Callable[..., dict]] = None,
    ):
        self._adapter = adapter
        self._registry = registry
        # Default optimiser = the real model-conditioned prompt planner (loads
        # the bundle's prompting block, inherits family conventions, optimises).
        self._optimize = optimize or self._default_optimize

    @staticmethod
    def _default_optimize(prompt: str, model_id: str) -> dict:
        from okuro.ai_models.optimize import condition_for_model
        return condition_for_model(prompt, model_id)

    def readiness(self, model_id: str, task: str = TEXT_TO_IMAGE) -> Readiness:
        """The UI's pre-generation check. When no workflow exists, the caller
        offers to launch the workflow-designer orchestration task."""
        wf = self._registry.get(model_id, task)
        if wf is not None:
            return Readiness(model_id, task, True, wf.get("workflow_id"),
                             "ready")
        return Readiness(model_id, task, False, None,
                         f"no ComfyUI workflow for {model_id} / {task} yet — create one?")

    @staticmethod
    def _recipe_of(req: GenerationRequest) -> Optional[dict]:
        """The Recipe this run uses — an explicit version, else the live
        Recipe of the Module × model — kept on ``req.recipe``; None = none."""
        recipe = req.recipe
        if recipe is None and req.module:
            from okuro.ai_models.recipes import recipe_for

            recipe = recipe_for(req.module, req.mode, req.model_id)
        if recipe is not None:
            req.recipe = recipe
        return recipe

    @staticmethod
    def _recipe_plan(req: GenerationRequest, recipe: dict) -> dict:
        """The plan of a Recipe run: its OWN prompt step (the translator when
        it has one, then its rewrite — recipe_translator.prompt_step) and its
        own negative words. The bundle optimiser predates Recipes and never
        runs before it: ONE prompt step (okuro-produce P2). Raises
        ``TranslatorFailed`` before anything is sent."""
        from okuro.inference.recipe_translator import prompt_step

        step = prompt_step(recipe, req.quality or "quick", req.prompt, mode=req.mode)
        negative = (((recipe.get("prompt") or {}).get("negative") or {}).get("text")) or ""
        return {"syntax": "recipe", "prompt": step["sent"], "negative": negative,
                "params": {}, "notes": [], "prompt_step": step}

    def _workflow_for(self, req: GenerationRequest,
                      plan: Optional[dict] = None) -> Optional[dict]:
        """The graph this run fills: the Recipe's when one exists (an explicit
        version, else the live Recipe of the Module × model), else a
        registered workflow. A Recipe on a removed runner (a v0 family
        builder, Onboarding v2 P5) is refused — never a silent fallback.

        A comfy-graph Recipe run also reads the Recipe's ``size_rule`` (the
        start picture's aspect) and its ``components`` (each resolved to a
        file on disk NOW — a missing one fails here, before any GPU or
        submit). Its words are the plan's prompt, which :meth:`_recipe_plan`
        made with the Recipe's own prompt step."""
        recipe = self._recipe_of(req)
        if recipe is not None:
            from okuro.ai_models.recipes import REMOVED_BUILDER, is_removed_runner

            if is_removed_runner(recipe.get("runner")):
                raise ValueError(f"{recipe['id']} v{recipe.get('version')}: {REMOVED_BUILDER}")
            if recipe.get("runner") == "runtime-http":
                # Onboarding v2 P2: a runtime serves this model, not ComfyUI
                raise ValueError(f"{recipe['id']} runs on runtime {recipe.get('runtime')!r} "
                                 "through the generic runner (Make), not through ComfyUI")
            if recipe.get("runner") == "comfy-graph":
                from okuro.inference.recipe_graph import values_for

                user = dict(req.user_params or {})
                if req.width and req.height:
                    user.setdefault("width", req.width)
                    user.setdefault("height", req.height)
                if user.get("start_image_path") and not user.get("picture_size"):
                    user["picture_size"] = picture_size(user["start_image_path"])
                values = values_for(recipe, req.quality or "quick", user=user)
                if user.get("start_image_path"):
                    values["start_image_path"] = user["start_image_path"]
                from okuro.inference.recipe_components import plan_components

                return {"workflow_id": f"recipe:{recipe['id']}@v{recipe['version']}",
                        "graph": recipe.get("graph") or {},
                        "input_map": recipe.get("input_map") or {},
                        "recipe": recipe, "values": values,
                        "components_plan": plan_components(recipe)}
            return None
        return self._registry.get(req.model_id, req.task)

    def generate(self, req: GenerationRequest,
                 *, on_progress: Optional[Callable[[dict], None]] = None,
                 should_cancel: Optional[Callable[[], bool]] = None) -> GenerationOutcome:
        """Optimise the prompt for the model — on a Recipe run, the Recipe's
        own prompt step instead (:meth:`_recipe_plan`) — resolve its workflow
        (its Recipe, else a registered one — none is refused by the adapter),
        gate, and execute.

        ``on_progress`` (optional) receives ComfyUI's live step progress as
        ``{phase, message, pct}`` events (Gap C) for a UI progress bar.

        Raises whatever :meth:`ComfyAdapter.generate` raises (edition / licence /
        not-installed / generation errors) — the facade adds no new failure mode.
        """
        recipe = self._recipe_of(req)
        if recipe is not None and recipe.get("runner") == "comfy-graph":
            plan = self._recipe_plan(req, recipe)
        else:
            plan = self._optimize(req.prompt, req.model_id)
        # Layer preset intent onto the model-conditioned plan: tier params
        # override the family defaults; style negatives merge with the family's.
        if req.params_override:
            plan["params"] = {**(plan.get("params") or {}), **req.params_override}
        if req.negative_extra:
            plan["negative"] = ", ".join(
                s for s in (plan.get("negative", ""), req.negative_extra) if s)
        workflow = self._workflow_for(req, plan)
        res = self._adapter.generate(
            req.family, plan,
            ckpt_name=req.ckpt_name,
            seed=req.seed,
            width=req.width, height=req.height,
            license=req.license, org_revenue_usd=req.org_revenue_usd,
            base_model=req.base_model,
            workflow=workflow,
            components=req.components,
            batch_size=req.batch_size,
            endpoint=req.endpoint,
            on_progress=on_progress,
            should_cancel=should_cancel,
            expected_s=req.expected_s,
        )
        return GenerationOutcome(
            images=res.images,
            prompt_plan=plan,
            workflow_id=res.meta.get("workflow_id"),
            license=res.meta.get("license", {}),
            seed=res.meta.get("seed", req.seed or 0),
            endpoint=res.endpoint,
            meta=res.meta,
            videos=list(getattr(res, "videos", None) or []),
        )
