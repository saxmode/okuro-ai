# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Installed modes (Discovery v2, package D2b) — every model unit and
#          bundle on this computer gets modes[] in the SAME per-claim shape as a
#          discovery ({mode, source, rung, confidence, evidence}). Seed table
#          for the eight live abilities (the seed of the future Module
#          contract), the unit evidence ladder, the persisted backfill pass,
#          and the two queries chains (D4) and the new-mode trigger (D5) read.
# index:
#   ABILITY_SEED                      (ability → bundle capability → modes, data)
#   def mode_capabilities             (mode → bundle capability, from the seed)
#   class UnitModes
#   def seed_claims                   (bundle → declared claims)
#   def unit_is_component             (VAE, text encoder, LoRA … are not models)
#   def card_evidence                 (local README front-matter, HF model card)
#   def pipeline_class_claims         (diffusers model_index.json _class_name)
#   def release_claims                (unit → reconciled release → its modes)
#   (step a2, the unit's own source repo: unit_source.SourceResolver — D2c)
#   def classify_unit | def classify_bundle
#   def classify_units                (the pass + backfill; dry_run reads only)
#   def installed_modes | def covered_modes   (the query API; + live data-only Modules, R7)
# AGENT_HEADER_END -->
"""What can the models ON THIS COMPUTER turn into what?

The candidate side got modes in D2 (:mod:`mode_classifier`). The installed
side had only a bundle ``capability`` and a lineage ``family``, so "which
installed model takes a picture" (chains, D4) and "which mode does no live
Module serve" (new-mode trigger T2, D5) had nothing to join on (critique
ae03c32a L2).

**Two kinds of subject, two kinds of truth.**

* A **bundle** is an engine of an ability. Its modes are DECLARED by the seed
  table: they say what the ability SERVES with it (rung 0). Film serves t2v,
  and i2v only when its engine can start from a picture on this computer —
  the same test the Make page uses: the engine's comfy-graph Recipe declares
  a mode that takes a picture (``recipes.takes_picture``, Onboarding v2 P1);
  an engine with no graph Recipe claims no i2v.
* A **store unit** is weights on disk. Its modes are what the weights ARE,
  from evidence, first match per ladder step, all merged:

  ====  ===========================================  =====================
  step  evidence                                     claim rung / conf
  ====  ===========================================  =====================
  a     the release reconcile matched it to          the release's own claim,
        (``model_discoveries.install_unit``)         conf capped by identity
  a2    the unit's OWN source repo, derived from     rungs 1-3 of the repo's
        disk (HF cache dir, local-dir ledger,        metadata, conf capped by
        bundle, GGUF repo_url, card base_model,      the derivation (D2c,
        config _name_or_path) — only while a-c       :mod:`unit_source`)
        hold no claim >= 0.8
  b     the publisher's model card on disk           3 · 0.70–0.75
        (README front-matter: pipeline_tag, tags)
  c     diffusers ``model_index.json`` _class_name   4 · 0.85
  d     header fingerprint (GGUF architecture,       4 · 0.80–0.85
        safetensors tensor names) — only when a–c
        hold no claim >= 0.8
  ====  ===========================================  =====================

  No evidence → ``unknown``. A unit is never given a mode from its name.

The two can disagree, and that is information: the Wan2.2-S2V weights back a
Film bundle that serves t2v (memory 784d23e8). The bundle row names the unit
it is backed by so a reader can see both.

**Components are not models.** A VAE, a text encoder, a LoRA, a CLIP-vision
encoder, a latent upscaler … gets ``mode_state = 'component'`` and no modes.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

from . import mode_classifier as C
from . import modes as M

log = logging.getLogger("okuro.ai_models.installed_modes")

STATE_CLASSIFIED, STATE_COMPONENT, STATE_UNKNOWN = "classified", "component", "unknown"

#: The rung of a claim the seed table DECLARES (not observed evidence).
RUNG_DECLARED = 0
CONF_DECLARED = 0.95
CONF_PIPELINE_CLASS = 0.85

# --- the seed: abilities → modes --------------------------------------------------

#: One row per live ability. ``capability`` is the bundle capability its
#: engines carry (abilities.ABILITIES); ``modes`` what every engine of it
#: serves; ``when`` modes served only when a named engine check passes;
#: A mode served by running another ability first (Shape makes a 3D object
#: from words through Draw's picture) is NOT declared here any more: it is
#: Make's chain rule asked per mode (media/studio_readable.chain_modes, the
#: rule make.chain_plan runs), derived from the live Module rows — the
#: declared ``chains`` were retired (migration 271), one rule. Data, not
#: if-chains: the future Module contract starts from these rows.
ABILITY_SEED: tuple[dict, ...] = (
    {"ability": "write", "capability": "llm", "modes": ("text",)},
    {"ability": "see", "capability": "vlm", "modes": ("vlm",)},
    # picture-to-picture: only a model whose live Recipe declares it (migration
    # *_draw_picture_to_picture, owner 2026-11-04)
    {"ability": "draw", "capability": "image", "modes": ("t2i",),
     "when": {"i2i": "starts_from_picture"}},
    # reference pictures -> video: only a model whose live Recipe declares it
    # (migration *_film_reference_ports, CHAR-VID 2026-11-19); a clip -> video
    # (continuing a clip) the same way (migration *_film_clip_port, 2026-11-25)
    {"ability": "film", "capability": "video", "modes": ("t2v",),
     "when": {"i2v": "starts_from_picture", "r2v": "declares_mode",
              "v2v": "declares_mode"}},
    {"ability": "speak", "capability": "tts", "modes": ("tts",)},
    {"ability": "listen", "capability": "stt", "modes": ("stt",)},
    {"ability": "compose", "capability": "music", "modes": ("t2m-music",)},
    {"ability": "shape", "capability": "3d", "modes": ("i23d",)},
)

_SEED_BY_CAP = {r["capability"]: r for r in ABILITY_SEED}
_SEED_BY_ABILITY = {r["ability"]: r for r in ABILITY_SEED}


def mode_capabilities() -> dict[str, str]:
    """``{mode: bundle capability}`` from the seed rows (a mode an ability
    serves, also through an engine check): which KIND of model a discovered
    mode is. A mode no seed row names (a data-only Module's) is absent."""
    out: dict[str, str] = {}
    for row in ABILITY_SEED:
        for m in tuple(row.get("modes") or ()) + tuple(row.get("when") or {}):
            out.setdefault(m, row["capability"])
    return out


def _starts_from_picture(family: Optional[str], *, engine: Optional[str] = None,
                         ability: Optional[str] = None, **_kw) -> bool:
    """Can this engine start from a picture? Only its live data Recipe in the
    ability can say so, by its declared modes; an engine with none claims
    nothing (okuro ships no family builder to ask — Onboarding v2 P5)."""
    if not (engine and ability):
        return False
    try:
        from .recipes import DATA_RUNNERS, recipe_for, takes_picture

        rec = recipe_for(ability, None, engine)
    except Exception:  # noqa: BLE001 — no store: not claimed
        return False
    return bool(rec is not None and rec.get("runner") in DATA_RUNNERS and takes_picture(rec))


def _declares_mode(family: Optional[str], *, engine: Optional[str] = None,
                   ability: Optional[str] = None, mode: Optional[str] = None, **_kw) -> bool:
    """Does this engine's live data Recipe in the ability declare ``mode``
    itself? A mode no other check can infer (reference pictures -> video
    takes a picture exactly as picture -> video does) is claimed only by a
    Recipe that names it (its own ``modes`` — an empty list, which means
    "every mode of the Module", names none)."""
    if not (engine and ability and mode):
        return False
    try:
        from .recipes import DATA_RUNNERS, recipe_for

        rec = recipe_for(ability, None, engine)
    except Exception:  # noqa: BLE001 — no store: not claimed
        return False
    return bool(rec is not None and rec.get("runner") in DATA_RUNNERS
                and mode in (rec.get("modes") or []))


#: Engine checks a seed row's ``when`` may name: ``fn(family, engine=,
#: ability=, mode=) -> bool`` (``mode`` = the when-mode being claimed). A seam
#: for tests.
ENGINE_CHECKS: dict[str, Callable[..., bool]] = {
    "starts_from_picture": _starts_from_picture,
    "declares_mode": _declares_mode,
}


def seed_claims(capability: Optional[str], family: Optional[str] = None, *,
                checks: Optional[dict] = None,
                engine: Optional[str] = None) -> list[C.ModeClaim]:
    """Declared claims for one bundle (``engine``) of ``capability``."""
    row = _SEED_BY_CAP.get(str(capability or ""))
    if row is None:
        return []
    checks = checks if checks is not None else ENGINE_CHECKS
    out = [C.ModeClaim(m, f"seed:{row['ability']}", RUNG_DECLARED, CONF_DECLARED,
                       f"ability {row['ability']} serves it (capability "
                       f"'{capability}')") for m in row["modes"]]
    for mode, check in (row.get("when") or {}).items():
        fn = checks.get(check)
        if fn is not None and fn(family, engine=engine, ability=row["ability"], mode=mode):
            out.append(C.ModeClaim(mode, f"seed:{row['ability']}+{check}",
                                   RUNG_DECLARED, CONF_DECLARED,
                                   f"engine {engine or family!r} passes {check}"))
    return out


# --- components ----------------------------------------------------------------------

#: Path parts that name a PART of a model. Plural-tolerant, unlike the
#: release-side rule in identity.py, because unit dirs are named by people
#: (``qwen-2511-loras``, ``audio_encoders``). Upscalers are NOT here: an
#: image upscaler is a model with the mode ``upscale``. A LATENT upscaler is
#: a part of its video pipeline.
_UNIT_COMPONENT_RE = re.compile(
    r"(^|[_\-.])(loras?|lycoris|vaes?|ae|text[_-]?encoders?|audio[_-]?encoders?|"
    r"image[_-]?encoders?|clip[_-]?vision|clip|clip[_-]?[lg]|t5|t5xxl|umt5|"
    r"controlnets?|latent[_-]?upscale[_-]?models?|model[_-]?patches|embeddings|"
    r"tokenizers?|mmproj|projectors?|wav2vec2?|keymaps?|sd-vae-ft-mse)([_\-.]|$)",
    re.I)


def unit_is_component(rel_path: str) -> bool:
    """Is this unit a part of a model rather than a model?"""
    from .identity import _COMPONENT_DIRS, _COMPONENT_NAME_RE

    parts = [p for p in str(rel_path or "").replace("\\", "/").split("/") if p]
    dirs = tuple(d for d in _COMPONENT_DIRS if not d.startswith("upscale"))
    for p in parts:
        stem = re.sub(r"\.(safetensors|gguf|bin|pt|pth|ckpt|onnx)$", "", p, flags=re.I)
        low = stem.lower()
        if any(low.startswith(d) for d in dirs):
            return True
        if _UNIT_COMPONENT_RE.search(stem):
            return True
        m = _COMPONENT_NAME_RE.search(stem)
        if m and not m.group(2).lower().startswith("upscal"):
            return True
    return False


# --- step b: the publisher's model card on disk -----------------------------------------

#: How far above a unit a model card may sit and still describe it
#: (``LTX-2.5/README.md`` describes ``LTX-2.5/diffusion_models/x.safetensors``).
CARD_MAX_UP = 2


def _front_matter(path: str) -> Optional[dict]:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read(256 * 1024)
    except OSError:
        return None
    if not text.startswith("---"):
        return None
    end = text.find("\n---", 3)
    if end < 0:
        return None
    try:
        import yaml

        data = yaml.safe_load(text[3:end])
    except Exception:  # noqa: BLE001 — a broken card is no card
        return None
    return data if isinstance(data, dict) else None


def _card_dirs(abs_path: str, store_root: Optional[str]) -> list[str]:
    """Where a card for this unit may live, nearest first, never above the
    store root. An HF cache's card is in its newest snapshot."""
    out: list[str] = []
    if os.path.isdir(os.path.join(abs_path, "snapshots")):
        snaps = os.path.join(abs_path, "snapshots")
        try:
            revs = sorted((os.path.join(snaps, d) for d in os.listdir(snaps)),
                          key=lambda p: os.stat(p).st_mtime, reverse=True)
        except OSError:
            revs = []
        return revs
    d = abs_path if os.path.isdir(abs_path) else os.path.dirname(abs_path)
    root = os.path.realpath(store_root) if store_root else None
    for _ in range(CARD_MAX_UP + 1):
        if root and not (os.path.realpath(d) + os.sep).startswith(root + os.sep):
            break
        if root and os.path.realpath(d) == root:
            break
        out.append(d)
        d = os.path.dirname(d)
    return out


def card_evidence(abs_path: str, store_root: Optional[str] = None
                  ) -> Optional[tuple[str, C.ModeEvidence]]:
    """The nearest README whose front-matter carries task metadata, as
    classifier evidence. Only cards that state ``pipeline_tag`` or ``tags``
    count — a README without them describes nothing the ladder can read."""
    for d in _card_dirs(abs_path, store_root):
        for name in ("README.md", "readme.md", "README.MD"):
            p = os.path.join(d, name)
            if not os.path.isfile(p):
                continue
            fm = _front_matter(p)
            if not fm or not (fm.get("pipeline_tag") or fm.get("tags")):
                continue
            tags = fm.get("tags") or []
            tags = [str(t) for t in (tags if isinstance(tags, list) else [tags]) if t]
            raw = fm.get("base_model")
            bases = [b for b in (raw if isinstance(raw, list) else [raw])
                     if isinstance(b, str) and b]
            return p, C.ModeEvidence(source="local-card", name=os.path.basename(d),
                                     pipeline_tag=fm.get("pipeline_tag") or None,
                                     tags=tags, base_models=bases)
    return None


# --- step c: diffusers pipeline class -----------------------------------------------------

#: ``model_index.json`` ``_class_name`` → mode ids. Only the unit's own root
#: is read: a nested pipeline (Hunyuan3D-2's texture painter is a
#: StableDiffusionPipeline) describes a part, not the unit.
#: The table lives in :mod:`mode_classifier` (D2d) — candidates read the same
#: class from HF's ``diffusers:<Class>`` tag. Re-exported for callers.
PIPELINE_CLASS_MODES: dict[str, tuple[str, ...]] = C.PIPELINE_CLASS_MODES


def pipeline_class_claims(abs_path: str) -> list[C.ModeClaim]:
    roots = [abs_path]
    if os.path.isdir(os.path.join(abs_path, "snapshots")):
        roots = _card_dirs(abs_path, None)
    for r in roots:
        p = os.path.join(r, "model_index.json")
        if not os.path.isfile(p):
            continue
        try:
            with open(p, encoding="utf-8") as fh:
                cls = (json.load(fh) or {}).get("_class_name")
        except (OSError, ValueError, AttributeError):
            continue
        return [C.ModeClaim(m, f"diffusers:{cls}", 4, CONF_PIPELINE_CLASS,
                            "model_index.json _class_name")
                for m in PIPELINE_CLASS_MODES.get(str(cls), ())]
    return []


# --- step a: the release this unit was matched to ------------------------------------------


def _evidence(r: dict) -> dict:
    ev = r.get("install_evidence")
    try:
        ev = json.loads(ev) if isinstance(ev, str) else (ev or {})
    except ValueError:
        ev = {}
    return ev if isinstance(ev, dict) else {}


def _nested_only(ev: dict, unit_id: str) -> Optional[bool]:
    """Did the release match this unit only through files in a SUBFOLDER of
    the release (``Qwen3-Embedding-0.6B/model.safetensors`` inside ACE-Step)?
    None when the evidence names no matched files for the unit."""
    remotes = [str(m.get("remote") or "") for m in ev.get("matched") or []
               if isinstance(m, dict) and m.get("unit") in (unit_id, None)]
    remotes = [x for x in remotes if x]
    if not remotes:
        return None
    return all("/" in x for x in remotes)


def release_claims(unit_id: str, releases: Iterable[dict],
                   helper_of: Optional[list] = None) -> list[C.ModeClaim]:
    """Claims inherited from every reconciled release that names this unit.

    ``releases`` are ``model_discoveries`` rows with ``install_state =
    'present'`` and classified ``mode_claims``. A claim keeps its own rung and
    source (prefixed with the release) and is capped at the confidence of the
    identity match that tied the unit to the release — a name-rung match
    (0.6) cannot make a template claim (0.9) worth more than 0.6.

    D2d — a release that matched the unit only through a SUBFOLDER of its own
    files, while another release matched the same unit at its root, carries
    the unit as a PART: ACE-Step 1.5 ships Qwen3-Embedding-0.6B as its text
    encoder; the unit is Qwen3-Embedding, helper of ACE-Step, and gets none of
    ACE-Step's music modes. The release is appended to ``helper_of``."""
    named = []
    for r in releases:
        ev = _evidence(r)
        units = set(ev.get("units") or []) | {r.get("install_unit")}
        if unit_id in units:
            named.append((r, ev, _nested_only(ev, unit_id)))
    root_match = any(n is False for _, _, n in named)
    out: list[C.ModeClaim] = []
    for r, ev, nested in named:
        cid = r.get("catalog_id")
        if nested and root_match:
            if helper_of is not None and cid not in helper_of:
                helper_of.append(cid)
            continue
        cap = float(ev.get("confidence") or 0.0) or 0.6
        try:
            claims = json.loads(r.get("mode_claims") or "[]")
        except ValueError:
            claims = []
        for c in claims:
            if not isinstance(c, dict) or c.get("mode") not in M.MODES:
                continue
            out.append(C.ModeClaim(
                c["mode"], f"release:{cid}|{c.get('source')}", int(c.get("rung") or 3),
                round(min(float(c.get("confidence") or 0.0), cap), 3),
                f"identity {ev.get('rung') or '?'} ({cap}) · {c.get('evidence') or ''}"))
    return out


# --- the unit ladder ------------------------------------------------------------------------


@dataclass
class UnitModes:
    unit_id: str
    state: str
    modes: list[str] = field(default_factory=list)
    claims: list[C.ModeClaim] = field(default_factory=list)
    rung: Optional[int] = None
    refined_away: dict[str, str] = field(default_factory=dict)
    note: str = ""
    #: D2c — every repo the unit was derived to come from (SourceRef dicts).
    source_refs: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"unit_id": self.unit_id, "state": self.state, "modes": list(self.modes),
                "rung": self.rung, "claims": [c.to_dict() for c in self.claims],
                "refined_away": dict(self.refined_away), "note": self.note,
                "source_refs": list(self.source_refs)}


def _merge(unit_id: str, claims: list[C.ModeClaim], note: str = "") -> UnitModes:
    if not claims:
        return UnitModes(unit_id, STATE_UNKNOWN, note=note or "no evidence")
    kept, dropped = M.refined(c.mode for c in claims)
    kept_claims = sorted((c for c in claims if c.mode in kept),
                         key=lambda c: (kept.index(c.mode), c.rung, -c.confidence))
    hi = [c.rung for c in kept_claims if c.confidence >= C.HIGH_CONFIDENCE]
    rung = min(hi) if hi else min(c.rung for c in kept_claims)
    return UnitModes(unit_id, STATE_CLASSIFIED, kept, kept_claims, rung, dropped, note)


#: Source-repo derivations that name the unit's BASE model, not the unit.
BASE_PROVENANCE = frozenset({"card-base", "gguf-base"})

#: Header reads per unit: the largest non-component weight files. A unit dir
#: holding a whole pipeline names its model in the biggest file.
HEADER_FILES = 3


def _weight_files(abs_path: str) -> list[tuple[str, str, int]]:
    from .identity import _walk_unit_files

    files = [(rel, real, size) for rel, real, size, _ in _walk_unit_files(abs_path)
             if not unit_is_component(rel)]
    return sorted(files, key=lambda f: -f[2])


def header_claims(abs_path: str, *, files: Optional[list] = None,
                  read_header: Callable[[str], Optional[dict]] = C.read_header
                  ) -> tuple[list[C.ModeClaim], bool]:
    """Rung-4 claims from the biggest weight files, and whether EVERY file
    read is an adapter (a LoRA dir is a component however it is named)."""
    files = files if files is not None else _weight_files(abs_path)
    claims: list[C.ModeClaim] = []
    read = adapters = 0
    for rel, real, _size in files[:HEADER_FILES]:
        h = read_header(real)
        if not h:
            continue
        read += 1
        if h.get("format") == "safetensors" and C.safetensors_is_adapter(h):
            adapters += 1
            continue
        for c in C.rung4_header(C.ModeEvidence(header=h)):
            claims.append(C.ModeClaim(c.mode, c.source, c.rung, c.confidence,
                                      f"{rel}: {c.evidence}"))
        if claims:
            break
    return claims, (read > 0 and adapters == read)


def _high(claims: list[C.ModeClaim]) -> bool:
    return any(c.confidence >= C.HIGH_CONFIDENCE for c in claims)


def classify_unit(unit: dict, *, releases: Iterable[dict] = (),
                  abs_path: Optional[str] = None, store_root: Optional[str] = None,
                  read_header: Callable[[str], Optional[dict]] = C.read_header,
                  resolver: Any = None) -> UnitModes:
    """One store unit → its modes. See the module docstring for the ladder.

    ``resolver`` (a :class:`unit_source.SourceResolver`) adds step a2: the
    unit's OWN source repo, derived from disk, classified from the repo's
    release metadata — consulted only while steps a-c hold no claim >= 0.8
    (the classifier's own escalation rule), so a well-evidenced unit never
    spends a network read."""
    uid = unit["unit_id"]
    rel = str(unit.get("rel_path") or "")
    if unit_is_component(rel):
        return UnitModes(uid, STATE_COMPONENT, note="component path")
    helper_of: list = []
    claims = release_claims(uid, releases, helper_of)
    refs: list = []
    if abs_path and os.path.exists(abs_path):
        card = card_evidence(abs_path, store_root)
        if card is not None:
            path, ev = card
            short = os.path.relpath(path, store_root) if store_root else path
            for c in C.rung3_hf(ev):
                claims.append(C.ModeClaim(c.mode, f"card:{c.source}", c.rung,
                                          c.confidence, f"{short} · {c.evidence}"))
        claims += pipeline_class_claims(abs_path)
    if resolver is not None:
        if _high(claims):
            refs = resolver.derive(unit, abs_path, store_root)
        else:
            known = {c.source.split("|", 1)[0].removeprefix("release:")
                     for c in claims if c.source.startswith("release:")}
            rc, refs = resolver.claims(unit, abs_path, store_root, skip=known)
            if claims:
                # D2d: a BASE model named on disk (README / GGUF base_model) is
                # not the unit. A unit that already states its own job keeps
                # it: Qwen3-Embedding is a fine-tune of Qwen3-0.6B-Base and
                # embeds; it does not chat.
                base = {f"repo:{r.catalog_id}" for r in refs
                        if r.provenance in BASE_PROVENANCE}
                rc = [c for c in rc if c.source.split("|", 1)[0] not in base]
            claims += rc
    if abs_path and os.path.exists(abs_path) and not _high(claims):
        hc, all_adapters = header_claims(abs_path, read_header=read_header)
        if all_adapters and not claims:
            um = UnitModes(uid, STATE_COMPONENT, note="adapter weights (LoRA)")
            um.source_refs = [r.to_dict() for r in refs]
            return um
        claims += hc
    um = _merge(uid, claims, note=("helper of " + ", ".join(helper_of))
                if helper_of else "")
    um.source_refs = [r.to_dict() for r in refs]
    return um


def classify_bundle(unit: dict, bundle: Any, *, checks: Optional[dict] = None,
                    backing: Optional[str] = None) -> UnitModes:
    """One bundle → its declared modes (rung 0)."""
    from .abilities import bundle_family

    fam = bundle_family(bundle) if bundle is not None else None
    cap = getattr(bundle, "capability", None)
    claims = seed_claims(cap, fam, checks=checks, engine=getattr(bundle, "id", None))
    note = f"backed by {backing}" if backing else ""
    if not claims:
        return UnitModes(unit["unit_id"], STATE_UNKNOWN,
                         note=f"capability '{cap}' has no seed row")
    um = _merge(unit["unit_id"], claims, note)
    return um


# --- the pass ---------------------------------------------------------------------------------


def _has_columns(db) -> bool:
    try:
        cols = {r["name"] for r in db.fetchall("PRAGMA table_info(model_units)")}
    except Exception:  # noqa: BLE001
        return False
    return "mode_state" in cols


def _releases(db) -> list[dict]:
    try:
        cols = {r["name"] for r in db.fetchall("PRAGMA table_info(model_discoveries)")}
    except Exception:  # noqa: BLE001
        return []
    if not {"install_state", "mode_claims"} <= cols:
        return []
    return [dict(r) for r in db.fetchall(
        "SELECT catalog_id, install_unit, install_evidence, mode_claims "
        "FROM model_discoveries WHERE install_state = 'present' "
        "AND mode_claims IS NOT NULL")]


def _bundle_backing(bundle: Any, units: list[dict], roots: dict) -> Optional[str]:
    """The store unit a bundle is a view onto (``source.store_path``)."""
    sp = str(((getattr(bundle, "source", None) or {}).get("store_path")) or "")
    if not sp:
        return None
    sp = os.path.realpath(sp)
    best = None
    for u in units:
        if u["store"] == "bundles":
            continue
        root = roots.get(u["store"])
        if not root:
            continue
        p = os.path.realpath(os.path.join(root, u["rel_path"]))
        inside = sp == p or sp.startswith(p + os.sep) or p.startswith(sp + os.sep)
        if inside and not unit_is_component(u["rel_path"]):
            if best is None or len(p) > len(best[1]):
                best = (u["unit_id"], p)
    return best[0] if best else None


def classify_units(*, dry_run: bool = False, stores: Optional[Iterable[str]] = None,
                   unit_ids: Optional[Iterable[str]] = None, db=None,
                   checks: Optional[dict] = None,
                   read_header: Callable[[str], Optional[dict]] = C.read_header,
                   network: bool = True, budget: Optional[int] = None,
                   get_json: Optional[Callable] = None,
                   resolver_kw: Optional[dict] = None) -> dict:
    """Derive and persist modes for present units (all, or of ``stores``).

    ``dry_run`` computes everything and writes nothing — every ``get_db()``
    caller goes through :class:`reconcile.ReadOnlyDB`, so a write raises —
    and runs before migration 176 (it then reports, never persists).

    D2c: ``network`` / ``budget`` / ``get_json`` steer the source-repo step
    (:mod:`unit_source`): at most ``budget`` new release-metadata reads per
    pass, none at all with ``network=False``; a dry run may read the network
    but caches nothing."""
    kw = dict(checks=checks, read_header=read_header, network=network,
              budget=budget, get_json=get_json, resolver_kw=resolver_kw or {})
    if db is None:
        if dry_run:
            from .reconcile import read_only_db

            with read_only_db() as ro:
                return _classify(ro, dry_run=True, stores=stores, unit_ids=unit_ids, **kw)
        from okuro.db import get_db

        db = get_db()
    return _classify(db, dry_run=dry_run, stores=stores, unit_ids=unit_ids, **kw)


def _has_source_refs(db) -> bool:
    try:
        return any(r["name"] == "source_refs"
                   for r in db.fetchall("PRAGMA table_info(model_units)"))
    except Exception:  # noqa: BLE001
        return False


def _classify(db, *, dry_run, stores, unit_ids, checks, read_header, network=True,
              budget=None, get_json=None, resolver_kw=None) -> dict:
    from .bundle import load_bundle
    from .store_scan import inventory_stores

    schema = _has_columns(db)
    if not dry_run and not schema:
        return {"status": "skipped",
                "reason": "migration 176 not applied — run `okuro migrate`"}
    roots = {s.name: str(s.path) for s in inventory_stores()}
    sql = ("SELECT unit_id, name, store, rel_path, format, layout, family"
           + (", modes, mode_state" if schema else "")
           + " FROM model_units WHERE status != 'missing'")
    all_units = [dict(r) for r in db.fetchall(sql + " ORDER BY unit_id")]
    want_stores = set(stores) if stores else None
    want_ids = set(unit_ids) if unit_ids else None
    units = [u for u in all_units
             if (want_stores is None or u["store"] in want_stores)
             and (want_ids is None or u["unit_id"] in want_ids)]
    releases = _releases(db)
    from .unit_source import DEFAULT_BUDGET, SourceResolver

    try:
        resolver = SourceResolver(
            db, units=all_units, roots=roots, dry_run=dry_run, network=network,
            budget=DEFAULT_BUDGET if budget is None else budget, get_json=get_json,
            read_header=read_header, **(resolver_kw or {}))
    except Exception as exc:  # noqa: BLE001 — D2c must never stop the D2b pass
        log.warning("source resolver unavailable: %s", exc)
        resolver = None
    with_refs = _has_source_refs(db)
    counts = {"units": len(units), STATE_CLASSIFIED: 0, STATE_COMPONENT: 0,
              STATE_UNKNOWN: 0, "changed": 0}
    rows: list[dict] = []
    for u in units:
        root = roots.get(u["store"])
        abs_path = os.path.join(root, u["rel_path"]) if root else None
        try:
            if u["store"] == "bundles":
                b = load_bundle(abs_path) if abs_path else None
                um = classify_bundle(u, b, checks=checks,
                                     backing=_bundle_backing(b, all_units, roots)
                                     if b is not None else None)
            else:
                um = classify_unit(u, releases=releases, abs_path=abs_path,
                                   store_root=root, read_header=read_header,
                                   resolver=resolver)
        except Exception as exc:  # one unit must not stop the pass
            log.warning("mode classification of %s failed: %s", u["unit_id"], exc)
            um = UnitModes(u["unit_id"], STATE_UNKNOWN, note=f"error: {exc}")
        counts[um.state] += 1
        before = (u.get("mode_state"), u.get("modes"))
        after = (um.state, json.dumps(um.modes))
        if before != after:
            counts["changed"] += 1
        rows.append({**um.to_dict(), "name": u["name"], "store": u["store"]})
        if not dry_run:
            db.execute(
                "UPDATE model_units SET modes = ?, mode_claims = ?, mode_rung = ?, "
                "mode_state = ?, modes_checked_at = datetime('now') WHERE unit_id = ?",
                (json.dumps(um.modes),
                 json.dumps([c.to_dict() for c in um.claims] +
                            ([{"note": um.note}] if um.note else []))[:20000],
                 um.rung, um.state, um.unit_id))
            if with_refs and u["store"] != "bundles":
                db.execute("UPDATE model_units SET source_refs = ? WHERE unit_id = ?",
                           (json.dumps(um.source_refs), um.unit_id))
    return {"status": "ok", "dry_run": dry_run, "persisted": not dry_run and schema,
            **counts, "source": dict(resolver.counts) if resolver else None,
            "rows": rows}


# --- the query API (D4 chains, D5 new-mode trigger) -------------------------------------------


def _persisted(db) -> list[dict]:
    if not _has_columns(db):
        return []
    out = []
    for r in db.fetchall(
            "SELECT unit_id, name, store, rel_path, modes, mode_claims, mode_rung, "
            "mode_state FROM model_units WHERE status != 'missing' "
            "AND mode_state = 'classified'"):
        d = dict(r)
        try:
            d["modes"] = json.loads(d.get("modes") or "[]")
            d["mode_claims"] = json.loads(d.get("mode_claims") or "[]")
        except ValueError:
            continue
        out.append(d)
    return out


def _entry(row: dict, mode: str) -> dict:
    claims = [c for c in row["mode_claims"] if c.get("mode") == mode]
    best = max(claims, key=lambda c: c.get("confidence") or 0, default={})
    note = next((c["note"] for c in row["mode_claims"] if "note" in c), "")
    return {"kind": "bundle" if row["store"] == "bundles" else "unit",
            "id": row["unit_id"], "name": row["name"], "store": row["store"],
            "confidence": best.get("confidence"), "rung": best.get("rung"),
            "source": best.get("source"), "note": note}


def installed_modes(*, db=None, kinds: Iterable[str] = ("unit", "bundle"),
                    min_confidence: float = 0.0) -> dict[str, list[dict]]:
    """``{mode: [unit / bundle entries]}`` over everything on this computer,
    in registry order. Read from the persisted pass — no file is opened."""
    if db is None:
        from okuro.db import get_db

        db = get_db()
    kinds = set(kinds)
    out: dict[str, list[dict]] = {}
    for row in _persisted(db):
        for m in row["modes"]:
            e = _entry(row, m)
            if e["kind"] not in kinds or (e["confidence"] or 0) < min_confidence:
                continue
            out.setdefault(m, []).append(e)
    return {m: sorted(out[m], key=lambda e: (e["kind"] != "bundle",
                                             -(e["confidence"] or 0), e["id"]))
            for m in M.ordered(out)}


def _live_bundles(bundles: Optional[Iterable[Any]], require_tested: bool) -> list[Any]:
    from .better import is_trial
    from .bundle import activation_state_of, scan_bundles

    out = []
    for b in (bundles if bundles is not None else scan_bundles()):
        if is_trial(b):
            continue
        if require_tested and activation_state_of(b.qualification) != "activated":
            continue
        out.append(b)
    return out


def _live_builtins(require_tested: bool) -> dict[str, list[str]]:
    """Speak / Listen engines that are not bundles (voice stack)."""
    try:
        from .abilities import builtin_engines

        rows = builtin_engines()
    except Exception:  # noqa: BLE001
        return {}
    out: dict[str, list[str]] = {}
    for r in rows:
        if require_tested and r.get("status") != "ready":
            continue
        cap = r.get("capability")
        if cap in _SEED_BY_CAP:
            out.setdefault(cap, []).append(str(r.get("id")))
    return out


def covered_modes(*, bundles: Optional[Iterable[Any]] = None, require_tested: bool = True,
                  builtins: Optional[dict[str, list[str]]] = None,
                  checks: Optional[dict] = None) -> dict[str, dict]:
    """Modes a LIVE ability serves now: ``{mode: {"abilities": [...],
    "engines": [...], "via": "engine" | "chain"}}``.

    Live = an engine of the ability that passed its test here
    (``require_tested``, default) and is not a pre-test trial; built-in voice
    engines count for Speak / Listen. A chain mode (t23d) is covered only when
    every ability in its chain is live. A LIVE data-only Module (R7, a row of
    the ``modules`` table beyond the seed) covers its modes once it has a live
    Recipe on an installed model. This is the set the new-mode trigger (T2)
    subtracts from."""
    from .abilities import bundle_family

    live: dict[str, list[str]] = {}
    out: dict[str, dict] = {}
    for b in _live_bundles(bundles, require_tested):
        row = _SEED_BY_CAP.get(b.capability)
        if row is None:
            continue
        live.setdefault(row["ability"], []).append(b.id)
        for c in seed_claims(b.capability, bundle_family(b), checks=checks, engine=b.id):
            e = out.setdefault(c.mode, {"abilities": [], "engines": [], "via": "engine"})
            if row["ability"] not in e["abilities"]:
                e["abilities"].append(row["ability"])
            e["engines"].append(b.id)
    for cap, ids in (builtins if builtins is not None
                     else _live_builtins(require_tested)).items():
        row = _SEED_BY_CAP[cap]
        live.setdefault(row["ability"], []).extend(ids)
        for m in row["modes"]:
            e = out.setdefault(m, {"abilities": [], "engines": [], "via": "engine"})
            if row["ability"] not in e["abilities"]:
                e["abilities"].append(row["ability"])
            e["engines"].extend(ids)
    for mode, entry in _data_module_modes(bundles).items():
        e = out.setdefault(mode, {"abilities": [], "engines": [], "via": "engine"})
        for a in entry["abilities"]:
            if a not in e["abilities"]:
                e["abilities"].append(a)
        e["engines"].extend(x for x in entry["engines"] if x not in e["engines"])
    # a chain mode: Make's chain rule asked per mode (studio_readable.chain_modes)
    # over the live Module rows, every step a LIVE ability — covered only then
    can_run = set(live) | {a for e in out.values() for a in e["abilities"]}
    for mode, chain in _chain_modes(can_run).items():
        if mode not in out:
            out[mode] = {"abilities": list(chain), "engines": [], "via": "chain"}
    return {m: out[m] for m in M.ordered(out)}


def _chain_modes(live: set) -> dict[str, list[str]]:
    """The modes Make's chain rule serves with the abilities in ``live``
    (media/studio_readable.chain_modes over the live Module rows); none when
    the rows cannot be read."""
    try:
        from okuro.ai_models.recipes import LIVE, list_modules
        from okuro.media.studio_readable import chain_modes

        return chain_modes(list_modules(status=LIVE), live=live)
    except Exception as exc:  # noqa: BLE001 — no store: no chain counted
        log.debug("chain modes unreadable: %s", exc)
        return {}


def _data_module_modes(bundles: Optional[Iterable[Any]] = None) -> dict[str, dict]:
    """Modes served by LIVE data-only Modules (okuro-produce R7, rows of the
    ``modules`` table beyond the seed): a mode counts when its Module is live
    AND has a live Recipe whose model is installed here (a bundle). The seed
    Modules are counted above from ABILITY_SEED, unchanged."""
    try:
        from . import recipes as R
        from .bundle import scan_bundles

        mods = [m for m in R.list_modules(status=R.LIVE) if not R.is_seed(m["id"])]
        if not mods:
            return {}
        installed = {b.id for b in (bundles if bundles is not None else scan_bundles())}
        out: dict[str, dict] = {}
        for m in mods:
            engines = sorted({r["model_ref"] for r in R.list_recipes(module=m["id"],
                                                                     status=R.LIVE)}
                             & installed)
            if not engines:
                continue
            for mode in m["modes"]:
                e = out.setdefault(mode, {"abilities": [], "engines": [], "via": "engine"})
                e["abilities"].append(m["id"])
                e["engines"].extend(engines)
        return out
    except Exception as exc:  # noqa: BLE001 — no store: the seed Modules only
        log.debug("data-only Module modes unavailable: %s", exc)
        return {}


__all__ = [
    "ABILITY_SEED", "ENGINE_CHECKS", "PIPELINE_CLASS_MODES", "UnitModes",
    "STATE_CLASSIFIED", "STATE_COMPONENT", "STATE_UNKNOWN",
    "seed_claims", "unit_is_component", "card_evidence", "pipeline_class_claims",
    "release_claims", "header_claims", "classify_unit", "classify_bundle",
    "classify_units", "installed_modes", "covered_modes", "mode_capabilities",
]
