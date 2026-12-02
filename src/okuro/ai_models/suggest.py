# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Proactive model suggestions — shortlist fit-gated candidates for this
#          box, research the top few against the user's goals (LLM), and persist
#          rationale'd candidates; the one judgement (judgement.py) then decides
#          what is interesting and notifies (signal / morning-brief digest).
# index:
#   class ModelSuggestion
#   def shortlist            (discover + rank → top-k, injectable)
#   def research             (LLM rationale, degrades to deterministic)
#   def build_suggestion
#   def suggest_models       (orchestration)
#   def installed_by_modality | def enrich   (P4; the verdict is judgement.py's)
#   def scan_category        (P4 — one wanted bucket, with its zero-result flag)
#   def run_suggestions      (P4 — every category, LLM budget capped)
#   def publish              (persist + reconcile; notices are judgement.py's)
# AGENT_HEADER_END -->
"""Hybrid model recommender: cheap rank() shortlists what the box can run, then
an agent researches only the top few against the user's goals — why it's worth
running, the use-case, the caveat — and files each as a ``proactive`` signal.

Injectable seams (``discover_fn`` / ``invoke_fn``) keep the orchestration pure
and unit-testable without network or a live provider. The research step degrades
gracefully to a deterministic rationale when no provider is configured, so a
suggestion is always producible.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Callable, Optional

from . import catalog


@dataclass
class ModelSuggestion:
    """One researched, box-fit model recommendation."""

    catalog_id: str
    display_name: str
    modality: str
    min_vram_gb: float
    fit_gpu: str            # named GPU it fits on (e.g. "GPU1 24GB")
    score: float
    rationale: str          # why it's worth running FOR THIS user
    use_case: str
    caveats: str
    source_url: str = ""
    researched: bool = False  # True = LLM rationale, False = deterministic
    commercial_status: str = "unknown"   # commercial|conditional|non_commercial|unknown
    commercial_allowed: bool = False     # conservative gate decision
    license_id: Optional[str] = None
    evidence: dict = field(default_factory=dict)
    # --- P4: which bucket, what line, and is it worth a look ----------------
    category: Optional[str] = None
    family: Optional[str] = None
    version: Optional[str] = None
    params_total_b: Optional[float] = None
    params_active_b: Optional[float] = None
    quant: Optional[str] = None
    variant_tags: list[str] = field(default_factory=list)
    relation: Optional[str] = None
    relation_target: Optional[str] = None
    relation_confidence: Optional[float] = None
    best_placement: Optional[str] = None
    runnable_idle: bool = False
    interesting: Optional[bool] = None
    interesting_why: str = ""
    fit_result: dict = field(default_factory=dict)
    #: True only when `identical` is EVIDENCED, not merely undisputed — see
    #: :func:`proves_same_file`. This, not the relation alone, is what marks a
    #: candidate installed.
    same_file_as_installed: bool = False
    # --- D2: mode evidence (None = not classified, which is not "no modes") --
    pipeline_tag: Optional[str] = None
    source_tags: Optional[list[str]] = None
    base_model: Optional[str] = None
    modes: Optional[list[str]] = None
    mode_claims: Optional[list[dict]] = None
    mode_rung: Optional[int] = None

    @property
    def identity_variants(self) -> list[str]:
        """The tags the Discover feed hides behind the `variants` toggle.

        Tolerates a None — a caller outside the scan (the proactive engine's
        own fixtures, a hand-built suggestion) may not set the field, and an
        absent tag list is an empty one, never an error.
        """
        from .lineage import IDENTITY_VARIANT_TAGS

        return [t for t in (self.variant_tags or []) if t in IDENTITY_VARIANT_TAGS]

    def relation_badge(self) -> str:
        """One short phrase for a list row, a CLI cell or the morning brief.

        Empty when the lineage pass has not judged this row — which is a
        different fact from `unrelated`, and reads as such.
        """
        if not self.relation or self.relation == "unrelated":
            return ""
        target = (self.relation_target or "").split(":", 1)[-1].split("/")[-1]
        return f"{self.relation} {target}".strip() if target else self.relation

    def to_evidence(self) -> dict:
        return {
            # Names this producer for the signal closure registries
            # (sense.signals.producer_id). Rows written before this tag
            # existed are resolved from the source_ref prefix instead.
            "scanner": "model_suggest",
            "catalog_id": self.catalog_id,
            "modality": self.modality,
            "min_vram_gb": self.min_vram_gb,
            "fit_gpu": self.fit_gpu,
            "score": self.score,
            "rationale": self.rationale,
            "use_case": self.use_case,
            "caveats": self.caveats,
            "url": self.source_url,
            "researched": self.researched,
            "commercial_status": self.commercial_status,
            "commercial_allowed": self.commercial_allowed,
            "license_id": self.license_id,
            "category": self.category,
            "variant_tags": list(self.variant_tags or []),
            "relation": self.relation,
            "relation_target": self.relation_target,
            "best_placement": self.best_placement,
            "runnable_idle": self.runnable_idle,
            "interesting": self.interesting,
            "interesting_why": self.interesting_why,
            "pipeline_tag": self.pipeline_tag,
            "base_model": self.base_model,
            "modes": self.modes,
            "mode_rung": self.mode_rung,
        }


def _fit_gpu(min_vram_gb: float, detection: dict) -> str:
    """Smallest servable GPU that fits, as 'NAME NNgb' (or 'none').

    A servable display GPU fits against its VRAM minus the desktop reserve.
    """
    from okuro.capability import is_servable

    def _room(g: dict) -> float:
        return float(g.get("vram_gb", 0) or 0) - float(g.get("reserve_gb", 0) or 0)

    gpus = sorted((g for g in detection.get("gpus", []) if is_servable(g)), key=_room)
    for g in gpus:
        if _room(g) >= min_vram_gb:
            name = g.get("name", "GPU")
            return f"{name} {int(float(g['vram_gb']))}GB"
    return "none"


def shortlist(
    detection: dict,
    *,
    query: Optional[str] = None,
    modality: str = "text",
    k: int = 5,
    sort: str = "popular",
    discover_fn: Optional[Callable] = None,
):
    """Discover candidates and rank them for this box → top-k CatalogEntry.

    ``sort='new'`` gathers recently-published models (the 'what's new' feed);
    rank() still fit-gates + orders, so only new AND runnable AND decent-quality
    models survive.
    """
    if discover_fn is None:
        from .discovery import discover as discover_fn  # lazy: network client
    ents = discover_fn(query=query, modality=modality, limit=max(k * 4, 20), sort=sort)
    return catalog.rank(ents, detection, modality=modality)[:k]


_RESEARCH_SYS = (
    "You advise the operator of an agent-native OS who runs open models on "
    "their own local GPU hardware. Judge whether a specific open model is "
    "worth running LOCALLY for that mission. Be concrete and "
    "skeptical — no hype. Reply as strict JSON with keys rationale, use_case, "
    "caveats (each one short sentence)."
)


def _research_prompt(entry, goals: str) -> str:
    best = entry.best_runnable_format
    return (
        f"Model: {entry.display_name}\n"
        f"Task: {entry.task} · modality: {entry.modality} · family: {entry.family or '?'}\n"
        f"~VRAM: {entry.min_vram_gb:.1f}GB · downloads: {entry.quality_signals.get('downloads', 0)}\n"
        f"Base: {entry.base_model or '?'} · params: {getattr(best, 'param_b', None)}\n"
        f"User goals: {goals}\n\n"
        f"Is this worth running locally, and for what? JSON only."
    )


def _hidden_entry(entry, cat: dict) -> bool:
    """A candidate okuro hides from every view (okuro.ai_models.hidden): it
    is never sent to a language model — the rule its digest keeps too — so
    it gets the deterministic summary, not :func:`research`."""
    from .hidden import row_is_hidden

    return bool(getattr(entry, "nsfw", False)) or row_is_hidden({
        "category": cat.get("name"), "variant_tags": catalog.variant_tags(entry),
        "display_name": entry.display_name, "catalog_id": entry.catalog_id})


def research(entry, goals: str, *, invoke_fn: Optional[Callable] = None) -> dict:
    """Research one candidate → {rationale, use_case, caveats, researched}.

    Uses the bridge to ask a model; degrades to a deterministic rationale
    (purpose summary) when no provider answers, so this never blocks.
    """
    if invoke_fn is None:
        from okuro.bridge import invoke as invoke_fn  # lazy: provider layer
    try:
        res = invoke_fn(
            _research_prompt(entry, goals),
            capability="standard",
            system_prompt=_RESEARCH_SYS,
            timeout=60,
        )
        if res.get("success") and res.get("output"):
            parsed = _parse_research(res["output"])
            if parsed:
                parsed["researched"] = True
                return parsed
    except Exception:
        pass
    # deterministic fallback — always available
    return {
        "rationale": catalog.derive_purpose_summary(entry),
        "use_case": entry.task.replace("-", " "),
        "caveats": "auto-summary (no live research)",
        "researched": False,
    }


def _parse_research(text: str) -> Optional[dict]:
    """Extract {rationale, use_case, caveats} from a model's JSON-ish reply."""
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except (ValueError, TypeError):
        return None
    out = {k: _flatten(data.get(k, "")) for k in ("rationale", "use_case", "caveats")}
    return out if out.get("rationale") else None


def _flatten(value) -> str:
    """Coerce a JSON value to one clean sentence — a model may return a caveat
    as a string OR a list; a bare list-repr in the UI reads as a bug."""
    if isinstance(value, (list, tuple)):
        return "; ".join(str(v).strip() for v in value if str(v).strip())
    return str(value).strip()


def build_suggestion(entry, detection: dict, researched: dict) -> ModelSuggestion:
    from . import licensing

    # Commercial-use verdict at qualification — recorded so the UI can flag a
    # model before it's pulled/run. org_revenue unknown → conditional/none gate
    # to not-allowed (conservative); the status still shows the real tier.
    verdict = licensing.commercial_status(
        entry.license, family=entry.family, base_model=entry.base_model,
    )
    return ModelSuggestion(
        catalog_id=entry.catalog_id,
        display_name=entry.display_name,
        modality=entry.modality,
        min_vram_gb=round(entry.min_vram_gb, 1),
        fit_gpu=_fit_gpu(entry.min_vram_gb, detection),
        score=catalog.score_quality(entry),
        rationale=researched.get("rationale", ""),
        use_case=researched.get("use_case", ""),
        caveats=researched.get("caveats", ""),
        source_url=(entry.provenance or {}).get("url", ""),
        researched=bool(researched.get("researched")),
        commercial_status=verdict["status"],
        commercial_allowed=verdict["allowed"],
        license_id=verdict["license_id"],
        # D2 — carried through verbatim so the row keeps what the source said
        pipeline_tag=getattr(entry, "pipeline_tag", None),
        source_tags=list(getattr(entry, "tags", None) or []),
        base_model=entry.base_model or next(
            iter(getattr(entry, "base_models", None) or []), None),
        modes=list(getattr(entry, "modes", None) or []),
        mode_claims=list(getattr(entry, "mode_claims", None) or []),
        mode_rung=getattr(entry, "mode_rung", None),
    )


def suggest_models(
    detection: dict,
    goals: str,
    *,
    query: Optional[str] = None,
    modality: str = "text",
    k: int = 5,
    sort: str = "popular",
    discover_fn: Optional[Callable] = None,
    invoke_fn: Optional[Callable] = None,
) -> list[ModelSuggestion]:
    """Shortlist → research each → ModelSuggestion list (unpublished)."""
    picks = shortlist(detection, query=query, modality=modality, k=k, sort=sort, discover_fn=discover_fn)
    return [
        build_suggestion(e, detection, research(e, goals, invoke_fn=invoke_fn))
        for e in picks
    ]


# --- P4: lineage, fit, and what "might be interesting" means ----------------

def installed_by_modality() -> dict[str, int]:
    """Installed unit count per modality — how a category is known to be empty.

    A candidate in a category with nothing installed is interesting WITHOUT a
    relation, because you cannot have a newer version of something you do not
    have. Without this the 3d and music buckets could never produce a
    suggestion however good the release.

    Returns ``{}`` when no store is configured, which reads as "nothing is
    known to be installed" and is the honest answer on a host with no stores.
    """
    counts: dict[str, int] = {}
    try:
        from okuro.db import get_db

        from . import fitting

        # every column: the kind reader uses the classified modes and the
        # unit's store before its family and folder
        rows = get_db().fetchall(
            "SELECT * FROM model_units WHERE status != 'missing'")
    except Exception:
        return {}
    for r in rows:
        try:
            m = fitting.unit_modality(dict(r))
        except Exception:
            continue
        counts[m] = counts.get(m, 0) + 1
    return counts


def _relation_for(entry, *, relate_fn: Optional[Callable] = None) -> dict:
    """Best relation between a candidate and what is installed.

    Never raises: a candidate with an unparseable name, or a host with no
    inventory, yields ``{}`` — and NULL relation means "not asked", which is a
    different row from `unrelated`.
    """
    kw: dict = {}
    if relate_fn is None:
        from .lineage import relate_release as relate_fn

        # The category's modality is evidence of KIND the name may not carry
        # (LLaMA-Mesh is 3D on a Llama base) — a unit of another kind is never
        # related (lineage.relate, step 0).
        kw["kind"] = getattr(entry, "modality", None) or None
    try:
        res = relate_fn(entry.display_name or entry.catalog_id, **kw)
    except Exception:
        return {}
    out = {"candidate": res.get("candidate") or {}}
    # A LoRA / VAE / text encoder of the same line is a PART of a pipeline, not
    # a model the user could have instead: it never makes a release "a variant
    # of something you have" (measured: Qwen3.8-27B was a "variant-of" seven
    # image-edit LoRAs). The lineage tool still lists them.
    rels = [r for r in (res.get("relations") or []) if not r.get("component")]
    # The tag test above sees only what the NAME says. A unit that sits in a
    # component directory or is named like one (``z_image_ae``, a ``vae/``
    # file, an ai-toolkit ``keymaps/`` entry, a TRELLIS ``shape_dec`` shard) is
    # a part even when its name parses to the family — measured: Z-Image-Turbo
    # "variant-of" its own VAE, SD3.5-large "newer than" a keymap.
    from .identity import is_component_path

    rels = [r for r in rels
            if not is_component_path(str((r.get("unit") or {}).get("rel_path") or ""))]
    if rels:
        # THE DEDUP QUESTION AND THE DISPLAY QUESTION ARE NOT THE SAME QUESTION,
        # and asking only rels[0] answers the wrong one. P3 sorts
        # `same-family-newer` above `identical` because that is the right order
        # for a badge. MEASURED on this host: a release named
        # `Llama-3.3-70B-Instruct.Q4_K_M` returns a proven identical against the
        # exact file on disk at confidence 0.85 — at index [1], masked by a
        # same-family-newer at 0.64 against an unrelated DeepSeek distill. Taken
        # from rels[0] alone, a model already on disk is published as new.
        #
        # So the whole list is scanned for an EVIDENCED identical, and when one
        # exists it is what gets reported: "you already have this file" is the
        # strongest thing that can be said about a candidate.
        quant = (out["candidate"] or {}).get("quant")
        proven = next(
            (r for r in rels
             if r.get("relation") == "identical"
             and proves_same_file(quant, (r.get("unit") or {}).get("quant"))),
            None)
        top = proven or rels[0]
        out.update({
            "relation": top.get("relation"),
            "relation_target": (top.get("unit") or {}).get("unit_id"),
            "relation_confidence": top.get("confidence"),
            "relation_why": top.get("why"),
            "relation_unit_quant": (top.get("unit") or {}).get("quant"),
            "same_file": proven is not None,
        })
    elif out["candidate"].get("family"):
        # Family parsed, no installed unit of that line. That is a FACT, not a
        # missing answer, and it is exactly what makes an empty line
        # interesting — so it is recorded as `unrelated`, not left NULL.
        out["relation"] = "unrelated"
        out["relation_why"] = "no installed unit of this family"
    return out


def _fit_for(entry, *, fit_fn: Optional[Callable] = None) -> dict:
    """Placement space for a candidate. Nothing is downloaded or opened."""
    if fit_fn is None:
        from .fitting import fit_release as fit_fn
    try:
        best = entry.best_runnable_format
        return fit_fn(
            {"catalog_id": entry.catalog_id,
             "display_name": entry.display_name or entry.catalog_id,
             "modality": entry.modality,
             "size_gb": getattr(best, "size_gb", None)},
            size_gb=getattr(best, "size_gb", None),
        )
    except Exception:
        return {}


def proves_same_file(candidate_quant, unit_quant) -> bool:
    """Is an ``identical`` verdict EVIDENCE of sameness, or absence of difference?

    For two installed UNITS the difference is settled by content — P1 fingerprints
    every unit, and all ten of this host's cross-store twin groups are genuinely
    byte-identical. For a RELEASE there is no content to compare, because nothing
    has been downloaded. So the relation falls through to ``identical`` whenever
    it can find nothing that differs, and its own ``why`` says so: "neither name
    states a quant".

    MEASURED on the real feed 2026-09-15: 4 of 30 published candidates came back
    ``identical`` and all four were wrong — a V5 checkpoint against the installed
    V4, a bf16 repo against a Q8_0 file, a 4B model against a decoder COMPONENT
    of itself, and a v1.5 release against the installed v1. Marking those
    installed buries a genuine discovery, which is the exact failure the
    exact-catalog_id dedup produced from the other side.

    Confidence cannot separate the two: an assumed identical scores 0.51 and so
    does a real same-family-newer. What separates them is whether the compare was
    DECIDED — both sides naming the same quant — or DEFAULTED.
    """
    if not candidate_quant or not unit_quant:
        return False
    return str(candidate_quant).upper() == str(unit_quant).upper()


def enrich(s: ModelSuggestion, entry, installed: dict[str, int], *,
           relate_fn: Optional[Callable] = None,
           fit_fn: Optional[Callable] = None) -> ModelSuggestion:
    """Write lineage and placement onto a suggestion (the evidence the one
    judgement reads; the verdict itself is judgement.py's)."""
    from . import catalog as _catalog

    s.variant_tags = _catalog.variant_tags(entry)

    rel = _relation_for(entry, relate_fn=relate_fn)
    cand = rel.get("candidate") or {}
    s.family = cand.get("family")
    s.version = cand.get("version")
    s.params_total_b = cand.get("params_total_b")
    s.params_active_b = cand.get("params_active_b")
    s.quant = cand.get("quant")
    # The parser sees the name; the source sees its own flags. Union, so a
    # Civitai row flagged by its source keeps that tag even when the name is silent.
    for t in cand.get("variant_tags") or []:
        if t not in s.variant_tags:
            s.variant_tags.append(t)
    s.variant_tags.sort()
    s.relation = rel.get("relation")
    s.relation_target = rel.get("relation_target")
    s.relation_confidence = rel.get("relation_confidence")
    s.same_file_as_installed = bool(rel.get("same_file"))

    fit = _fit_for(entry, fit_fn=fit_fn)
    s.fit_result = fit or {}
    best = (fit or {}).get("best") or {}
    s.best_placement = best.get("mode")
    s.runnable_idle = bool((fit or {}).get("runnable_idle"))

    # No verdict here: whether it is interesting is decided ONCE, for every
    # row, by judgement.judge_discoveries after the chain pass (D5a).
    return s


def publish(
    suggestions: list[ModelSuggestion],
    *,
    existing_refs: Optional[set] = None,
    upsert_fn: Optional[Callable] = None,
    mark_installed_fn: Optional[Callable] = None,
    persist_fits_fn: Optional[Callable] = None,
    reconcile_fn: Optional[Callable] = None,
) -> list[str]:
    """Persist each suggestion to the durable discoveries list, its placement
    space, and its on-disk fact. Returns the catalog ids that are NOT already
    here (the rows the one judgement may notice).

    NO notification is filed here (D5a). The ``model_discoveries`` row is the
    durable LIST; the notice is decided by ``judgement.judge_discoveries``
    after the chain pass, once per candidate + trigger, because T4 (chains)
    and the trigger itself are not known yet at this point.

    ``existing_refs`` = catalog_ids already acquired (caller supplies, or we
    derive from open signals + acquired bundles).
    """
    if upsert_fn is None:
        from .discoveries import upsert_discovery as upsert_fn

        # Content identity runs against the PERSISTED row, so it is on by
        # default only when the row really is persisted. A caller injecting
        # its own upsert (tests, a dry run) opts in with reconcile_fn.
        if reconcile_fn is None:
            reconcile_fn = _run_reconciler()
    if existing_refs is None:
        existing_refs = _known_refs()

    fresh: list[str] = []
    for s in suggestions:
        # Durable list row first — always upsert so the tab reflects the
        # latest scan even for already-notified/acknowledged models.
        try:
            upsert_fn(s)
        except Exception:
            pass
        # The placement space goes to the SAME table P3 stores unit fits in,
        # under subject_kind='release'. One table, one arithmetic, so the
        # Discover card and the unit card cannot disagree about what runs here.
        if s.fit_result.get("placements"):
            try:
                if persist_fits_fn is None:
                    from .fitting import persist_fits as persist_fits_fn
                persist_fits_fn("release", s.catalog_id, s.fit_result)
            except Exception:
                pass
        # SECOND DEDUP AXIS, and the one `_known_refs` structurally cannot see.
        # An EVIDENCED `identical` (``same_file_as_installed``, not the bare
        # relation — see proves_same_file) says the release and the file on
        # disk are one thing: marked installed, never noticed.
        if s.same_file_as_installed:
            if mark_installed_fn is None:
                from .discoveries import mark_installed_if_new as mark_installed_fn
            try:
                mark_installed_fn(s.catalog_id)
            except Exception:
                pass
            existing_refs.add(s.catalog_id)
            continue
        if s.catalog_id in existing_refs:
            continue
        # THIRD DEDUP AXIS: content. The release's own file list against the
        # file index (ai_models.identity). A model already on disk is
        # reconciled to installed and never noticed.
        if reconcile_fn is not None:
            try:
                state = reconcile_fn(s.catalog_id)
            except Exception:
                state = None
            if state == "present":
                existing_refs.add(s.catalog_id)
                continue
        fresh.append(s.catalog_id)
        existing_refs.add(s.catalog_id)
    return fresh


def _run_reconciler() -> Callable[[str], Optional[str]]:
    """``reconcile_one`` bound to ONE local file index and ONE installed map
    for the whole publish run.

    MEASURED (D3 isolated smoke, 273 rows): ``reconcile()`` rebuilt
    ``identity.load_local_index`` and ``installed_by_modality`` on every
    per-row call — publish took 182–234 s of a 295–408 s run against the
    600 s task timeout. Neither input changes while publish runs (it reads
    the files on disk, it does not change them), so both are built lazily
    on the first row that reaches the check and reused. The per-row
    manifest fetch stays (it is cached by ``max_age_days``), and the store's
    file indexing (``index_stores``) is never run from publish.
    """
    from .reconcile import reconcile_one

    shared: dict = {}

    def _one(catalog_id: str) -> Optional[str]:
        if not shared:
            try:
                from okuro.db import get_db

                from . import identity as _ID

                shared["index"] = _ID.load_local_index(get_db())
            except Exception:
                shared["index"] = None   # reconcile() then builds its own
            shared["installed"] = installed_by_modality()
        return reconcile_one(catalog_id, index=shared["index"],
                             installed=shared["installed"])

    return _one


_DEFAULT_GOALS = (
    "Build an agent-native OS; local LLM inference, agent orchestration, "
    "tool-use and coding assistants; run everything locally on the box."
)


def _profile_goals() -> str:
    """The user's goal string for research context — profile main_goal +
    working areas, falling back to a sensible default."""
    try:
        from okuro.yu.profile import get_profile_raw

        p = get_profile_raw() or {}
        goal = (p.get("identity") or {}).get("main_goal")
        strong = ", ".join((p.get("expertise") or {}).get("strong", [])[:4])
        if goal:
            return f"{goal}." + (f" Strengths: {strong}." if strong else "")
    except Exception:
        pass
    return _DEFAULT_GOALS


def scan_category(
    cat: dict,
    detection: dict,
    *,
    sort: str = "trending",
    limit: int = 20,
    search_fn: Optional[Callable] = None,
    ctx=None,
) -> dict:
    """Fetch and gate ONE wanted category. No LLM, no database.

    Returns the ledger row plus the survivors, so the caller can record what a
    category found — including nothing — without re-deriving the counts.

    D3: a mode category keeps only candidates classified INTO its mode, and a
    category with ``tree`` re-admits a candidate too big for every GPU here
    when the HF model tree holds a quant of it that fits one (``ctx`` needed).
    """
    from .discovery import search_category as _search

    fn = search_fn or _search
    try:
        entries = fn(cat, limit=limit, sort=sort,
                     **({"ctx": ctx} if ctx is not None else {})) or []
    except Exception as exc:  # one dead source must not end the run
        return {"category": cat.get("name"), "source": cat.get("source", "hf"),
                "selector": _selector(cat), "fetched": 0, "passed_gate": 0,
                "entries": [], "zero_result": True,
                "note": f"source error: {exc}"[:200]}

    mode = cat.get("mode")
    if mode:
        # The mode, or a mode that refines it: a text-to-audio query returns
        # stable-audio-3-small-sfx, classified `sfx` with `t2a` refined away —
        # still an answer to "what is new in text → sound".
        from . import modes as _modes

        accept = {mode} | {m.id for m in _modes.MODES.values() if mode in m.refines}
        entries = [e for e in entries if accept & set(getattr(e, "modes", None) or [])]

    ranked = catalog.rank(entries, detection, modality=cat.get("modality") or None,
                          min_downloads=cat.get("min_downloads"))
    # Fresh releases of trusted publishers (reputable orgs + the org
    # watchlist), < 72 h old, are judged without the download floor: a day-1
    # release has no downloads yet. Noise, runnability and modality still
    # apply. The floor stays for everyone else.
    fresh_ids: set[str] = set()
    if ctx is not None and mode:
        kept = {e.catalog_id for e in ranked}
        fresh = catalog.rank([e for e in entries if e.catalog_id not in kept
                              and ctx.is_fresh_trusted(e)],
                             detection, modality=cat.get("modality") or None,
                             min_downloads=0)
        ranked.extend(fresh)
        fresh_ids = {e.catalog_id for e in ranked if ctx.is_fresh_trusted(e)}
    rescued = 0
    if ctx is not None and cat.get("tree"):
        kept = {e.catalog_id for e in ranked}
        for e in entries:
            if e.catalog_id in kept or not _oversize_only(e, cat, detection):
                continue
            if ctx.rescue_oversize(
                    e, purpose="shelf" if cat.get("source") == "hf-shelf" else "rescue"):
                ranked.append(e)
                rescued += 1
    requires = {str(t).lower() for t in (cat.get("requires_tags") or [])}
    if requires:
        # Keeps a DEDICATED bucket on topic. Not the drop ruling 3 forbids:
        # the plain bucket for the same modality runs with no tag filter, so
        # nothing excluded here is lost from the feed as a whole.
        ranked = [e for e in ranked
                  if requires & {t.lower() for t in catalog.variant_tags(e)}]

    zero = not ranked
    note = None
    if zero:
        note = (f"no reputable release this run — {len(entries)} candidate(s) "
                f"fetched, none passed the gate"
                if entries else "no reputable release this run — source "
                                "returned nothing for this selector")
    elif rescued:
        note = f"{rescued} admitted via a quant that fits (model tree)"
    return {
        "category": cat.get("name"), "source": cat.get("source", "hf"),
        "selector": _selector(cat), "fetched": len(entries),
        "passed_gate": len(ranked), "entries": ranked,
        "zero_result": zero, "note": note, "fresh_ids": fresh_ids,
    }


def _oversize_only(entry, cat: dict, detection: dict) -> bool:
    """True when the ONLY gate this candidate fails is VRAM: reputable, not
    noise, right modality, a known footprint — just bigger than any GPU."""
    if cat.get("modality") and entry.modality != cat.get("modality"):
        return False
    if catalog._is_noise(entry) or not catalog._is_reputable(
            entry, cat.get("min_downloads")):
        return False
    best = entry.best_runnable_format
    if best is None:
        return False
    return best.min_vram_gb > catalog.usable_vram_gb(detection) * 0.9


def _selector(cat: dict) -> str:
    """One string naming what was asked of the source, for the ledger."""
    bits = []
    for key in ("pipeline_tag", "filter_tag"):
        tag = cat.get(key)
        if tag:
            bits.append(("" if key == "pipeline_tag" else "tag=")
                        + ("+".join(tag) if isinstance(tag, (list, tuple)) else str(tag)))
    from .discovery import FEED_SOURCES

    if cat.get("source") in FEED_SOURCES:
        bits.append(f"feed={cat['source']}")
    if cat.get("types"):
        bits.append("types=" + ",".join(str(t) for t in cat["types"]))
    if cat.get("nsfw"):
        bits.append("nsfw=true")
    if cat.get("query"):
        bits.append(f"q={cat['query']}")
    return " ".join(bits)


#: LLM calls the weekly run may spend, across ALL categories. The research step
#: is the only paid part of the scan; everything else is arithmetic over free
#: HTTP. Ten categories at k=3 would be thirty calls a week for text the user
#: mostly skims, so the budget is small by default and the rationale degrades
#: to the deterministic purpose summary once it is spent — which is what the
#: `researched` flag on every row records.
DEFAULT_MAX_RESEARCH = 6


#: New rows one category may publish per run when neither the category nor
#: the caller names a budget. Already-known rows never count against it.
DEFAULT_CATEGORY_BUDGET = 8


def run_suggestions(*, k: Optional[int] = None, sort: str = "trending",
                    max_research: Optional[int] = None,
                    only_category: Optional[str] = None,
                    search_fn: Optional[Callable] = None,
                    invoke_fn: Optional[Callable] = None,
                    ctx=None, outcome: Optional[dict] = None) -> str:
    """The daily scan (daemon entry: :func:`suggestions_task`; CLI calls this).

    ``outcome``, when given, receives ``skipped`` (a reason: the scan could
    not run) and ``failed`` (a list: parts that broke — a dead source, the
    chain or judgement pass). The returned text says the same for a human.

    D3 — DAILY (06:45, after the GPU quiet window), five feeds: one HF
    category per registry mode (createdAt + trendingScore), the variant
    buckets, the HF org watchlist, recent ComfyUI templates, and Civitai
    Newest/Day; plus the HF model tree for candidates, the Civitai base-model
    diff, a daily trending/likes snapshot and one cost/health line per source
    (:mod:`okuro.ai_models.feeds`). Per candidate it writes the lineage
    relation and placement fit, and from those whether it "might be
    interesting" — decided by the one judgement (``judgement.judge_discoveries``,
    D5a) after the chain pass, which also files the notices.

    Budget: ``k`` (else the category's ``budget``, else
    :data:`DEFAULT_CATEGORY_BUDGET`) caps NEW rows per category. A row already
    in ``model_discoveries`` is refreshed whenever a feed returns it and never
    counts against the budget — the old k=3 cap dropped them.

    An injected ``search_fn`` makes the run offline: the feed context does no
    HTTP and touches no database (that is the test seam, as before).

    A category that yields nothing records a zero-result row saying so —
    silence is ambiguous between "nothing was released" and "this scanner is
    broken", and those need different actions.
    """
    import time as _time

    from .discovery import categories
    from .edition import detect_edition, effective_detection, local_inference_enabled
    from .feeds import FRESH_SLOTS, FeedRun, FeedStore, NullStore

    t0 = _time.monotonic()
    outcome = {} if outcome is None else outcome
    outcome.setdefault("failed", [])
    detect_error = ""
    try:
        from okuro.capability import capabilities

        detection = capabilities()
    except Exception as exc:
        detection = {"gpus": []}
        detect_error = f"{type(exc).__name__}: {exc}"

    if not local_inference_enabled(detection):
        if detect_error:
            # Could not look: GPU detection itself failed, which reads exactly
            # like an edition without local inference. A skip, not a noop.
            outcome["skipped"] = f"GPU detection failed ({detect_error})"
            return f"model-suggestions: skipped — {outcome['skipped']}"
        return (f"model-suggestions: skipped — edition "
                f"'{detect_edition(detection)}' has no local inference")

    eff = effective_detection(detection)
    if ctx is None:
        ctx = (FeedRun(offline=True, store=NullStore(), detection=eff)
               if search_fn is not None else FeedRun(detection=eff))
    else:
        ctx.detection = eff
    ctx.prepare()

    goals = _profile_goals()
    installed = installed_by_modality()
    budget = DEFAULT_MAX_RESEARCH if max_research is None else int(max_research)

    cats = [c for c in categories()
            if not only_category or c.get("name") == only_category]
    claimed: set[str] = set()
    all_sugs: list[ModelSuggestion] = []
    ledger: list[dict] = []
    llm_calls = 0
    n_known = 0
    tree_queue: list = []
    n_fresh = 0

    for cat in cats:
        result = scan_category(cat, eff, sort=sort, search_fn=search_fn, ctx=ctx)
        if str(result.get("note") or "").startswith("source error"):
            outcome["failed"].append(f"{result.get('category')}: {result['note']}")
        fresh = [e for e in result["entries"] if e.catalog_id not in claimed]
        cap = int(k if k is not None else (cat.get("budget") or DEFAULT_CATEGORY_BUDGET))
        # The budget takes the most-adopted new rows first (downloads, likes,
        # trending — catalog.score_quality), not rank()'s VRAM-headroom order:
        # headroom says where a model runs best, not whether it is news.
        #
        # Mode categories reserve FRESH_SLOTS of that budget for releases
        # < 72 h old from trusted publishers, newest first — adoption order
        # alone would never pick a release that is a day old.
        unknown = [e for e in fresh if e.catalog_id not in ctx.known]
        fresh_ids = result.get("fresh_ids") or set()
        reserved = sorted((e for e in unknown if e.catalog_id in fresh_ids),
                          key=lambda e: str(e.quality_signals.get("created_at") or ""),
                          reverse=True)[:min(cap, FRESH_SLOTS)]
        rest = sorted((e for e in unknown if e not in reserved),
                      key=catalog.score_quality, reverse=True)
        new = (reserved + rest)[:cap]
        n_fresh += len(reserved)
        known = [e for e in fresh if e.catalog_id in ctx.known]
        n_known += len(known)
        sugs: list[ModelSuggestion] = []
        for entry in new + known:
            claimed.add(entry.catalog_id)
            hidden = _hidden_entry(entry, cat)
            if budget > 0 and not hidden:
                researched = research(entry, goals, invoke_fn=invoke_fn)
                llm_calls += 1
                budget -= 1
            else:
                researched = {
                    "rationale": catalog.derive_purpose_summary(entry),
                    "use_case": entry.task.replace("-", " "),
                    "caveats": ("auto-summary (never sent to a language model)" if hidden
                                else "auto-summary (research budget spent)"),
                    "researched": False,
                }
            s = build_suggestion(entry, eff, researched)
            s.category = cat.get("name")
            enrich(s, entry, installed)
            sugs.append(s)
        if cat.get("tree"):
            tree_queue.extend(new)

        all_sugs.extend(sugs)
        ledger.append({**{kk: result[kk] for kk in
                          ("category", "source", "selector", "fetched",
                           "passed_gate", "zero_result", "note")},
                       "published": len(sugs), "ids": [s.catalog_id for s in sugs]})

    # Quant children of the published rows (data for D5's T5), most-adopted
    # first, after every category — so no early category can spend the reads.
    for entry in sorted(tree_queue, key=catalog.score_quality, reverse=True):
        ctx.model_tree(entry)

    t_pub = _time.monotonic()
    publish(all_sugs)
    t_pub = _time.monotonic() - t_pub

    ctx.finish()
    chains_note = ""
    judged: dict = {}
    judge_note = ""
    if isinstance(ctx.store, FeedStore):
        # D4: the chains each candidate unlocks with what is installed here.
        # Offline runs (injected search_fn, NullStore) touch no database.
        try:
            from .chains import refresh_discovery_chains

            cr = refresh_discovery_chains()
            chains_note = (f", chains: {cr['with_new']}/{cr['candidates']} "
                           f"candidates unlock new chains")
        except Exception as exc:  # a chain pass must never fail the scan
            import logging

            logging.getLogger("okuro.ai_models.suggest").warning(
                "chain pass failed: %s", exc)
            chains_note = ", chains: error"
            outcome["failed"].append(f"chain pass: {exc}")
        # D5a: THE judgement — every row, after the chains (T4 reads them):
        # verdict, notices (immediate / digest, once per candidate + trigger)
        # and the Can-get-better offers (T3).
        try:
            from .judgement import judge_discoveries

            jr = judge_discoveries()
            judged = {v["catalog_id"]: v["interesting"] for v in jr["verdicts"]}
            t = jr["triggers"]
            n = jr["notices"]
            judge_note = (f", judged {jr['interesting']} interesting "
                          f"(T1 {t['T1']} · T2 {t['T2']} · T3 {t['T3']} · T4 {t['T4']} · "
                          f"T5 {t['T5']}), notices: {n['signals']} immediate signal(s), "
                          f"{n['digest']} digest line(s)"
                          + (f", {jr['offers']} upgrade offer(s)"
                             if jr.get("offers") is not None else ""))
        except Exception as exc:  # the judgement must never fail the scan
            import logging

            logging.getLogger("okuro.ai_models.suggest").warning(
                "judgement pass failed: %s", exc)
            judge_note = ", judgement: error"
            outcome["failed"].append(f"judgement pass: {exc}")
    for row in ledger:
        ids = row.pop("ids", [])
        row["interesting"] = sum(1 for i in ids if judged.get(i))
        try:
            from .discoveries import record_category_scan

            record_category_scan(row)
        except Exception:
            pass
    empty = [r["category"] for r in ledger if r["zero_result"]]
    wall = _time.monotonic() - t0
    return (f"model-suggestions ({sort}): {len(cats)} categories, "
            f"{len(all_sugs)} candidates ({len(all_sugs) - n_known} new, "
            f"{n_known} known, {n_fresh} fresh), {llm_calls} LLM call(s)"
            + (f", new families: {', '.join(ctx.new_families)}"
               if ctx.new_families else "")
            + (f", empty: {', '.join(empty)}" if empty else "")
            + chains_note + judge_note
            + f"; {ctx.cost_line()}; publish {t_pub:.1f}s; wall {wall:.1f}s")


def suggestions_task() -> str:
    """Daemon entry for ``model-suggestions`` — never "ok" when it was not.

    GPU detection that failed = skipped (it read as "no local inference");
    a dead source, or a failed chain / judgement pass (the judgement files the
    notices) = partial, through okuro.system.job_status.
    """
    from okuro.system.job_status import JobPartial, JobSkipped

    outcome: dict = {}
    text = run_suggestions(outcome=outcome)
    if outcome.get("skipped"):
        raise JobSkipped(outcome["skipped"])
    failed = outcome.get("failed") or []
    if failed:
        from .discovery import categories

        parts = len(categories()) + 2          # every category + chains + judgement
        raise JobPartial("; ".join(failed)[:400],
                         done=max(parts - len(failed), 0), failed=len(failed))
    return text


def _known_refs() -> set:
    """catalog_ids already suggested (open signals) or acquired (bundles)."""
    refs: set = set()
    try:
        from okuro.sense.signals import signal_list

        for sig in signal_list(status="open", limit=200):
            if sig.get("source") == "proactive" and sig.get("source_ref"):
                refs.add(sig["source_ref"])
    except Exception:
        pass
    try:
        from . import list_models

        for m in list_models():
            cid = m.get("catalog_id") or (m.get("source_ref") or {}).get("catalog_id")
            if cid:
                refs.add(cid)
    except Exception:
        pass
    return refs
