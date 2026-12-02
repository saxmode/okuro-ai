# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: THE judgement of a discovered model (Discovery v2, package D5a).
#          One function decides, per candidate, whether it is interesting
#          for this machine, which triggers fired and why in plain words:
#          gates (fits here · not installed · licence usable here) then
#          T1 new family · T2 new mode (suggest a new Module) · T3 upgrade
#          of a live engine (absorbs "Can get better") · T4 chains unlocked ·
#          T5 a smaller version that fits · T6 a kind okuro serves itself
#          (text, vision …: page only, no notice). Also: the notices (immediate
#          signal for T1/T2/large T3, morning-brief digest for the rest,
#          once per candidate + trigger), the "New for you" read model, and
#          the user's decision (try → onboarding request, dismiss, later).
# index:
#   TRIGGERS / IMMEDIATE / MODE_ABILITY / KNOWN_UPGRADES (seed rows of T3)
#   class Context (+ Context.load)          (everything a verdict reads, once)
#   def ability_used | def fits_here | def helps     (T3 gates, from better.py)
#   def upgrade_candidates | def upgrade_verdicts    (T3 for rows + seeds)
#   def judge                                        (ONE row → verdict)
#   def judge_discoveries                            (the pass: persist + notices)
#   def dispatch_notices | def digest_lines | def brief_lines | def mark_briefed
#   def jargon_in | def plain_reasons | def headline (user words vs details)
#   def t3_trust | def trusted_publishers | def publisher_of  (T3 trust, D5d)
#   def rank_key | def new_mode_candidates  (ONE ranking: mode cards + notices)
#   def for_you | def budget | def decide | def list_requests  (API / CLI)
#   def one_variant | def model_variants | def variants  (a release's download per
#                                   variant, one set per model it ships, from its manifest)
# AGENT_HEADER_END -->
"""One judgement for every discovered model.

Before D5a there were two: ``suggest.judge_interesting`` (relation + empty
category) and ``better.scan`` (newer engine of a used ability). They disagreed,
and neither knew about modes, chains or quants. This module replaces both.

**Gates** (all must pass for ``interesting``): it runs on this computer (a
stored placement, or a quantized child that fits) · it is not already here
(``install_state`` / status) · its licence grants use where okuro runs
(``licensing.licence_state`` ≠ ``not_here``). An UNKNOWN licence passes the
gate and is shown with its reason; it is gated where the user accepts the
model (:func:`decide`), never hidden (critique S5).

**Triggers** (at least one must fire):

* **T1 new family** — a Civitai base-model family that appeared in the last
  :data:`FRESH_DAYS` days, a new Comfy-Org repo, or a new ComfyUI template
  that installs from the repo; only for a line nothing here belongs to.
* **T2 new mode** — the candidate produces a mode no live engine covers
  (``installed_modes.covered_modes``) → "suggest a new Module".
* **T3 upgrade** — same mode as a live engine and a newer version of it, at
  full speed here (``better.py``'s gates, moved here; the registered
  :data:`KNOWN_UPGRADES` are its seed rows), published by a trusted lab or
  by the engine's own publisher (:func:`t3_trust`; a re-quanter only for a
  trusted lab's weights; anyone's merge or finetune never). ``large`` when it
  adds something (a stated gain) or jumps a major version; ``small``
  otherwise.
* **T4 chains unlocked** — D4's ``chains_new`` > 0, with the chain labels.
* **T5 a quant that fits** — the full model does not fit, a quantized child
  from the HF model tree does (D3's ``model_quant_children``).
* **T6 a kind okuro serves itself** — the model's modes are a kind a
  registered qualifier serves (text, vision, decision, speech:
  ``qualifiers.served_capabilities`` via ``installed_modes.mode_capabilities``)
  and it is not that exact model again (:data:`NOT_NEW_HERE`). For those kinds
  the model itself is the choice: they share one covered mode, so T1-T5 never
  fire for a new one (owner, 2026-10-15: discovery must show the text and
  code models that run here). Page only: no notice (:data:`PAGE_ONLY`).

**Words.** A verdict's ``reasons`` are what a user reads: plain words, never a
model, family, file, quant or graphics card name, never a word from
:data:`PLAIN_BANNED` (:func:`jargon_in` is the check). The evidence an expert
reads is ``details``. A model name appears only after the mode, in notices
and the brief (the owner, 2026-10-01: "mode first, then the name").
"""

from __future__ import annotations

import functools
import json
import logging
import platform
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from okuro.units import DECIMAL, GB_UNIT, MB, bytes_of, from_gib, gb_of

log = logging.getLogger("okuro.ai_models.judgement")

TRIGGERS: dict[str, str] = {
    "T1": "new family",
    "T2": "new mode",
    "T3": "upgrade",
    "T4": "chains unlocked",
    "T5": "a smaller version fits",
    "T6": "okuro serves it itself, not here yet",
}
TRIGGER_ORDER = ("T1", "T2", "T3", "T4", "T5", "T6")

#: Triggers that only put a model on the discovery page: no notice, no
#: digest line (T6 — every text model that runs here would otherwise flood
#: the owner's inbox).
PAGE_ONLY = frozenset({"T6"})

#: A discovery whose relation says "this exact model is here already" is not
#: news for T6 — an older version, another quant of the same version, a copy.
NOT_NEW_HERE = frozenset({"identical", "same-family-same-version-other-quant",
                          "same-family-older"})

#: A family event / Comfy-Org repo / template is "new" for this many days.
FRESH_DAYS = 14

#: Score weights per trigger (ordering only; a verdict is never a number).
WEIGHTS = {"T1": 0.30, "T2": 0.35, "T3": 0.30, "T3-small": 0.15, "T4": 0.10, "T5": 0.10,
           "T6": 0.05}

#: Relations that say "this line is already here" — a T1 "new family" cannot
#: be one of them.
RELATED = frozenset({"same-family-newer", "same-family-older", "variant-of",
                     "same-family-same-version-other-quant", "identical"})

#: Download speed assumed for the budget estimate (every "New for you" item and
#: every onboarding request — ONE function, :func:`budget`). An ASSUMPTION,
#: stated on every budget (``basis``), never a measurement.
ASSUMED_DOWNLOAD_MB_S = 50.0

#: Words a user-facing reason never contains (design "Local AI — one place",
#: 2026-09-25, §"Words the user never reads again" and the "what the person
#: does NOT think about" column; D5b's card list). Expert text goes to
#: ``details``. Ability names and "Module" are the approved nouns.
PLAIN_BANNED: tuple[str, ...] = (
    "bundle", "tier", "activation", "qualification", "inventory", "consumer",
    "swap plan", "edition", "checkpoint", "workflow", "quantization", "quantized",
    "quant", "context length", "sampler", "lora", "engine", "asset id",
    "discovery feed", "trigger", "comfyui", "comfy-org", "civitai", "hugging face",
    "huggingface", "gguf", "safetensors",
)
_BANNED_RE = re.compile(r"\b(" + "|".join(re.escape(w) for w in PLAIN_BANNED) + r")s?\b",
                        re.IGNORECASE)
#: Quant / precision / file tokens: Q4_K_M, IQ3_XS, fp8, bf16, int4, nf4, awq, *.gguf …
_QUANT_RE = re.compile(r"\b(i?q\d(_[a-z0-9]+)*|fp(4|8|16|32)|bf16|int[248]|nf4|awq|gptq|exl2"
                       r"|e4m3fn|e5m2)\b|\.\w*(safetensors|gguf|ckpt|bin|pt|pth|onnx)\b",
                       re.IGNORECASE)
#: Graphics card words and ids (gpu0, RTX 6000, CUDA, VRAM …).
_GPU_RE = re.compile(r"\b(gpu\s?\d*|rtx|geforce|quadro|nvidia|cuda|vram|blackwell|ada)\b",
                     re.IGNORECASE)
_TRIGGER_ID_RE = re.compile(r"\bT[1-5]\b")


@functools.lru_cache(maxsize=1 << 14)
def _whole_word(name: str) -> "re.Pattern[str]":
    """The whole-word, any-case pattern for one name. Names are model, family,
    repo and GPU names: thousands of distinct ones, far past the ``re`` module's
    own 512-pattern cache, so each read of the discovery page compiled every
    one of them again (4,051 compiles, 0.7 s)."""
    return re.compile(rf"(?<!\w){re.escape(name)}(?!\w)", re.IGNORECASE)


def jargon_in(text: str, *, names: Iterable[str] = ()) -> list[str]:
    """What in ``text`` a user should never read on a card: a banned word, a
    quant/file token, a graphics card word, a trigger id, or one of ``names``
    (model, family, base model, repo, GPU names of THIS row). Empty = plain."""
    hits = [m.group(0) for rx in (_BANNED_RE, _QUANT_RE, _GPU_RE, _TRIGGER_ID_RE)
            for m in rx.finditer(text or "")]
    for n in names:
        n = str(n or "").strip()
        # whole-word match: a model called "Pic" is not in "picture"
        if len(n) >= 3 and _whole_word(n).search(text or ""):
            hits.append(n)
    return hits

_ABILITY_NAME = {"write": "Write", "see": "See", "draw": "Draw", "film": "Film",
                 "speak": "Speak", "listen": "Listen", "compose": "Compose", "shape": "Shape"}
_ABILITY_KIND = {"write": "text", "see": "text", "draw": "image", "film": "video",
                 "speak": "audio", "listen": "audio", "compose": "audio", "shape": "3d"}
#: Legacy bucket → ability, for a row the mode classifier has not seen.
_CATEGORY_ABILITY = {"text": "write", "text-abliterated": "write", "vision": "see",
                     "image": "draw", "video": "film", "music": "compose", "3d": "shape"}


def _mode_ability() -> dict[str, str]:
    """mode id → the ability whose engines produce it (installed_modes seed)."""
    from .installed_modes import ABILITY_SEED

    out: dict[str, str] = {}
    for row in ABILITY_SEED:
        for m in row.get("modes") or []:
            out.setdefault(m, row["ability"])
    # a chain mode belongs to the Module its chain ends in — Make's chain rule
    # asked per mode (studio_readable.chain_modes; the declared chains were
    # retired, migration 271)
    try:
        from okuro.ai_models.recipes import LIVE, list_modules
        from okuro.media.studio_readable import chain_modes

        for m, way in chain_modes(list_modules(status=LIVE)).items():
            out.setdefault(m, way[-1])
    except Exception as exc:  # noqa: BLE001 — no store: no chain mode mapped
        log.debug("chain modes unreadable: %s", exc)
    # Film engines may also start from a picture (seeded only per family).
    out.setdefault("i2v", "film")
    return out


#: Registered upgrades whose gain is STATED, not inferred — T3's seed rows.
#: Empty: a fresh okuro ships no produce model knowledge (owner D6,
#: Onboarding v2 P5) — upgrades come from discovery, never from a code row.
KNOWN_UPGRADES: tuple[dict, ...] = ()


# --- context ------------------------------------------------------------------------


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_ts(ts: Any) -> Optional[datetime]:
    if not ts:
        return None
    s = str(ts).strip().replace("Z", "+00:00")
    for fmt in (None, "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.fromisoformat(s) if fmt is None else datetime.strptime(s, fmt)
        except ValueError:
            continue
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return None


@dataclass
class Context:
    """Everything a verdict reads, loaded ONCE per pass. Every field is
    injectable, so a unit test builds a machine from dicts."""

    covered: dict = field(default_factory=dict)        # mode -> {abilities, engines, via}
    amap: dict = field(default_factory=lambda: {"abilities": []})
    family_events: dict = field(default_factory=dict)  # (source, family) -> first_seen
    template_repos: dict = field(default_factory=dict)  # repo lower -> [(template, date)]
    quants: dict = field(default_factory=dict)         # catalog_id -> [quant child rows]
    fits: dict = field(default_factory=dict)           # catalog_id -> best placement
    territory: Any = ...                               # ... = licensing decides
    now: datetime = field(default_factory=_utcnow)
    used_fn: Optional[Callable[[str], tuple[bool, str]]] = None
    relate_fn: Optional[Callable] = None
    root: Optional[Path] = None                        # bundles root (engine names)
    publishers: Optional[dict] = None                  # T3 trust; None = the static lists
    served: frozenset = field(default_factory=frozenset)   # T6: kinds okuro serves itself
    mode_caps: dict = field(default_factory=dict)          # T6: mode -> bundle capability
    #: catalog_id -> the Try dialog's best fitting version of it (try_choices,
    #: from the release's own files), or None. Asked only when the stored fit
    #: says "does not run" — a fit made without a size must not hide a model.
    variant_fit: Optional[Callable[[str], Optional[dict]]] = None

    def fresh(self, ts: Any) -> bool:
        dt = _parse_ts(ts)
        return dt is not None and self.now - dt <= timedelta(days=FRESH_DAYS)

    @classmethod
    def load(cls, *, db=None, **over) -> "Context":
        """The live machine. Each input fails soft to empty — a missing
        source silences its trigger, it never invents one."""
        if db is None:
            from okuro.db import get_db

            db = get_db()
        ctx = cls(**over)
        if "covered" not in over:
            try:
                from .installed_modes import covered_modes

                ctx.covered = covered_modes()
            except Exception as exc:  # noqa: BLE001
                log.warning("covered modes unavailable: %s", exc)
        if "amap" not in over:
            try:
                from .abilities import ability_map

                ctx.amap = ability_map()
            except Exception as exc:  # noqa: BLE001
                log.warning("ability map unavailable: %s", exc)
        if "family_events" not in over:
            try:
                ctx.family_events = {(r["source"], r["family"]): r["first_seen_at"]
                                     for r in db.fetchall(
                                         "SELECT source, family, first_seen_at "
                                         "FROM model_family_events")}
            except Exception:  # noqa: BLE001
                pass
        if "template_repos" not in over:
            try:
                for r in db.fetchall("SELECT template, repo_id, template_date "
                                     "FROM comfy_template_models WHERE repo_id IS NOT NULL"):
                    ctx.template_repos.setdefault(str(r["repo_id"]).lower(), []).append(
                        (r["template"], r["template_date"]))
            except Exception:  # noqa: BLE001
                pass
        if "quants" not in over:
            try:
                for r in db.fetchall("SELECT * FROM model_quant_children"):
                    d = dict(r)
                    try:
                        d["fits"] = json.loads(d.get("fits") or "[]")
                    except ValueError:
                        d["fits"] = []
                    ctx.quants.setdefault(d["base_catalog_id"], []).append(d)
            except Exception:  # noqa: BLE001
                pass
        if "fits" not in over:
            try:
                from .fitting import best_fits

                ids = [r["catalog_id"] for r in db.fetchall(
                    "SELECT catalog_id FROM model_discoveries")]
                ctx.fits = best_fits(ids, subject_kind="release") if ids else {}
            except Exception:  # noqa: BLE001
                pass
        if "publishers" not in over:
            ctx.publishers = trusted_publishers(_watchlist())
        if "served" not in over:
            try:
                from okuro.inference.qualifiers import served_capabilities

                ctx.served = frozenset(served_capabilities())
            except Exception as exc:  # noqa: BLE001
                log.warning("served kinds unavailable: %s", exc)
        if "mode_caps" not in over:
            from .installed_modes import mode_capabilities

            ctx.mode_caps = mode_capabilities()
        if "variant_fit" not in over:
            ctx.variant_fit = _variant_fit_fn(db)
        return ctx


# --- T3 trust: who may publish an upgrade (D5d) --------------------------------------


def _watchlist() -> list[str]:
    """The discovery org watchlist (host convention, else the feed default)."""
    from .feeds import DEFAULT_ORGS, ORGS_CONVENTION_KEY

    try:
        from okuro.yu.conventions import get_convention

        raw = get_convention(ORGS_CONVENTION_KEY, None)
    except Exception:  # noqa: BLE001
        raw = None
    if isinstance(raw, list) and all(isinstance(o, str) and o for o in raw):
        return list(raw)
    return list(DEFAULT_ORGS)


def trusted_publishers(watchlist: Optional[Iterable[str]] = None) -> dict:
    """``{"labs", "requanters"}`` (lower-case org names). Labs = the reputable
    labs plus the discovery org watchlist; re-quanters are trusted only for a
    lab's weights. Variant publishers (abliterations, merges) are neither:
    their release is an upgrade only of an engine they published themselves."""
    from .catalog import REPUTABLE_LABS, REPUTABLE_REQUANTERS
    from .feeds import DEFAULT_ORGS

    wl = DEFAULT_ORGS if watchlist is None else watchlist
    return {"labs": set(REPUTABLE_LABS) | {str(o).lower() for o in wl},
            "requanters": set(REPUTABLE_REQUANTERS)}


def publisher_of(ref: Any) -> Optional[str]:
    """The organisation that published ``ref`` — the source adapter says
    (``Source.publisher``): ``huggingface:Org/Repo``, a bare ``Org/Repo`` or
    its page URL → ``org``; a source without organisations (a Civitai upload),
    a local path or anything without an org → None (no publisher okuro can
    vouch for)."""
    from . import sources as S

    s = str(ref or "").strip()
    if not s or s.startswith("/"):
        return None
    for a in S.ADAPTERS.values():                 # a page URL names its source
        root = re.sub(r"^https?://(www\.)?", "", a.page_root or "").rstrip("/").lower()
        bare = re.sub(r"^https?://(www\.)?", "", s)
        if root and bare.lower().startswith(root + "/"):
            return a.publisher(bare[len(root) + 1:])
    head, sep, rest = s.partition(":")
    if sep and "/" not in head:
        src = S.adapter(head)
        return src.publisher(rest) if src is not None else None
    return S.adapter(S.BARE).publisher(s)


#: Source tags saying a repo is someone's merge or finetune of a base model.
_DERIVED_TAG_RE = re.compile(r"^(merge|mergekit|base_model:(merge|finetune|adapter):.+)$",
                             re.IGNORECASE)


def _upstreams(row: dict) -> list[str]:
    """Publishers of what a re-packaged repo was made from: the card's
    ``base_model`` and the ``base_model:[quantized:]Org/Name`` tags."""
    out: list[str] = []
    bases = [row.get("base_model")]
    for t in _loads(row.get("source_tags"), []) or []:
        t = str(t)
        if t.startswith("base_model:"):
            bases.append(t.rsplit(":", 1)[-1])
    for b in bases:
        org = publisher_of(b)
        if org and org not in out:
            out.append(org)
    return out


def t3_trust(row: dict, engine_orgs: Iterable[str],
             publishers: Optional[dict] = None) -> tuple[bool, str]:
    """``(trusted, why)`` — may this release count as an UPGRADE of a live
    engine? Yes for the engine's own publisher and for a trusted lab; for a
    re-quanter only when it re-packages a trusted lab's (or the engine
    publisher's) weights and is not a merge or finetune. Everyone else's
    merges and finetunes never count (they may still be T4 / T5 news)."""
    pubs = publishers or trusted_publishers()
    engine_orgs = {o.lower() for o in engine_orgs if o}
    pub = publisher_of(row.get("catalog_id"))
    if not pub:
        return False, "no publisher okuro can vouch for (a community upload)"
    if pub in engine_orgs:
        return True, f"same publisher as the engine it replaces ({pub})"
    if pub in pubs["labs"]:
        return True, f"trusted publisher ({pub})"
    if pub in pubs["requanters"]:
        tags = [str(t) for t in _loads(row.get("source_tags"), []) or []]
        if any(_DERIVED_TAG_RE.match(t) for t in tags):
            return False, f"{pub} re-packages a merge or finetune by others"
        ups = _upstreams(row)
        ok = [u for u in ups if u in pubs["labs"] or u in engine_orgs]
        if ok and len(ok) == len(ups):
            return True, f"{pub} re-packages a release of {ok[0]}"
        return False, (f"{pub} re-packages a release of {', '.join(ups)} (not trusted)"
                       if ups else f"{pub} re-packages something of unknown origin")
    return False, f"publisher {pub} is not trusted and did not make the engine it replaces"


def _engine_org(bundle_id: Optional[str], root: Optional[Path]) -> Optional[str]:
    """The publisher of a live engine, from its bundle's source."""
    if not bundle_id:
        return None
    try:
        from okuro.ai_models.bundle import bundles_root, load_bundle

        b = load_bundle((Path(root) if root is not None else bundles_root()) / bundle_id)
    except Exception:  # noqa: BLE001
        return None
    src = (getattr(b, "source", None) or {}) if b is not None else {}
    pub = src.get("publisher")
    return (str(pub).lower() if pub else None) or publisher_of(src.get("catalog_id"))


# --- T3 gates (moved from better.py: the judgement lives here) ------------------------


def _ts(iso: Optional[str]) -> Optional[float]:
    dt = _parse_ts(iso)
    return dt.timestamp() if dt else None


USED_DAYS = 30


def ability_used(ability: str, *, amap: dict, users: Optional[list[str]] = None,
                 last: Optional[dict[str, str]] = None,
                 now: Optional[float] = None) -> tuple[bool, str]:
    """``(used, why)``: a feature runs on it, or one of its engines has a real
    use (not a test) in the last ``USED_DAYS`` days."""
    from okuro.ai_models import usage as U

    users = U.ability_users(ability) if users is None else users
    if users:
        return True, f"used by {', '.join(users)}"
    row = next((a for a in amap.get("abilities") or [] if a["id"] == ability), None)
    engines = (row or {}).get("details", {}).get("engines") or []
    if last is None:
        try:
            last = U.last_used(engines)
        except Exception:  # noqa: BLE001 — no record: not proven used
            last = {}
    now = time.time() if now is None else now
    recent = [e["id"] for e in engines
              if (_ts(last.get(e["id"])) or 0) >= now - USED_DAYS * 86400]
    if recent:
        return True, f"used in the last {USED_DAYS} days"
    return False, f"no use in the last {USED_DAYS} days"


def fits_here(cand: dict, *, fit_fn: Optional[Callable] = None) -> tuple[bool, str, dict]:
    """``(fits, why, fit)`` — a full-speed placement exists on this computer
    when it is idle (one card or split); an offload placement is not a fit."""
    if fit_fn is None:
        from okuro.ai_models.fitting import fit_release as fit_fn
    try:
        res = fit_fn({"catalog_id": cand.get("ref") or cand.get("catalog_id"),
                      "display_name": cand.get("name") or cand.get("catalog_id"),
                      "modality": cand.get("modality") or _ABILITY_KIND.get(cand["ability"]),
                      "size_gb": cand.get("size_gb")}, size_gb=cand.get("size_gb"))
    except Exception as exc:  # noqa: BLE001 — no answer: not proven to fit
        return False, f"fit unknown ({exc})", {}
    fast = [p for p in (res or {}).get("placements") or []
            if p.get("fits_idle") and (p.get("speed_class") or p.get("speed")) == "fast"]
    if fast:
        return True, f"runs at full speed ({fast[0].get('mode')})", res
    return False, "no full-speed placement on this computer", res or {}


def _engine_names(bundle_id: str, name: str, root: Optional[Path]) -> list[str]:
    names = [name]
    try:
        from okuro.ai_models.bundle import bundles_root, load_bundle

        b = load_bundle((Path(root) if root is not None else bundles_root()) / bundle_id)
        if b is not None:
            names += [f.name for f in b.files if f.role == "weights"][:1]
            if (b.source or {}).get("catalog_id"):
                names.insert(0, b.source["catalog_id"])
    except Exception:  # noqa: BLE001
        pass
    return [n for n in names if n]


def _replaced_engine(ability_row: dict) -> Optional[str]:
    """The engine a new one would take over from: the ability's Quick pick."""
    return ability_row.get("quick") or ability_row.get("best")


def _major(version_key: tuple) -> Optional[int]:
    try:
        return int(version_key[0]) if version_key else None
    except (TypeError, ValueError):
        return None


def helps(cand: dict, ability_row: dict, *, root: Optional[Path] = None,
          relate_fn: Optional[Callable] = None) -> tuple[bool, str, Optional[str]]:
    """``(helps, why, replaces)`` — a newer version (same kind) of an engine the
    ability runs today, or a known upgrade with a stated gain; never one of
    this computer's engines already."""
    res = _helps(cand, ability_row, root=root, relate_fn=relate_fn)
    return res["ok"], res["why"], res["replaces"]


def _helps(cand: dict, ability_row: dict, *, root: Optional[Path] = None,
           relate_fn: Optional[Callable] = None) -> dict:
    from okuro.ai_models import lineage as L

    relate_fn = relate_fn or L.relate
    engines = [e for e in ability_row.get("details", {}).get("engines") or []
               if e.get("kind") == "bundle"]
    ready = [e for e in engines if e.get("status") == "ready" and not e.get("trial")]
    kind = _ABILITY_KIND.get(ability_row["id"])
    cname = cand.get("name") or cand.get("catalog_id") or ""
    best: Optional[tuple[str, str, Any]] = None
    for e in engines:
        for n in _engine_names(e["id"], e.get("name") or "", root):
            r = relate_fn(cname, n, candidate_kind=kind, installed_kind=kind)
            if r.relation == L.REL_IDENTICAL and r.confidence >= 0.5:
                return {"ok": False, "why": "already one of this computer's engines",
                        "replaces": None, "large": False}
            if r.relation == L.REL_NEWER and e in ready and best is None:
                best = (e["id"], r.why, r)
    if cand.get("known"):
        replaces = _replaced_engine(ability_row)
        return {"ok": replaces is not None, "why": cand.get("reason") or "a stated gain",
                "replaces": replaces, "large": bool(cand.get("adds"))}
    if best:
        rel = best[2]
        cm = _major(getattr(getattr(rel, "candidate", None), "version_key", ()) or ())
        im = _major(getattr(getattr(rel, "installed", None), "version_key", ()) or ())
        large = cm is not None and im is not None and cm > im
        return {"ok": True, "why": best[1], "replaces": best[0], "large": large}
    return {"ok": False, "why": "not a newer version of an engine this ability runs",
            "replaces": None, "large": False}


def _upgrade_reason(ability: str, cand: dict) -> str:
    if cand.get("reason"):
        return cand["reason"]
    return f"A newer version of the engine {_ABILITY_NAME[ability]} uses now."


def upgrade_candidates(discoveries: Iterable[dict] = (),
                       known: Iterable[dict] = KNOWN_UPGRADES) -> list[dict]:
    """T3 candidates: each discovery row once per ability its modes feed (the
    legacy bucket when unclassified), then the seed rows."""
    m2a = _mode_ability()
    out: list[dict] = []
    for d in discoveries:
        modes = d.get("modes")
        if isinstance(modes, str):
            try:
                modes = json.loads(modes)
            except ValueError:
                modes = None
        abilities: list[str] = []
        for m in modes or []:
            ab = m2a.get(m)
            if ab and ab not in abilities:
                abilities.append(ab)
        if not abilities and modes is None:
            cat = d.get("category") or ""
            if cat in _CATEGORY_ABILITY:
                ab = _CATEGORY_ABILITY[cat]
            else:                          # an extension's bucket (okuro.extensions)
                from okuro import extensions

                ab = extensions.category_ability(cat)
            abilities = [ab] if ab else []
        for ab in abilities:
            out.append({"id": f"{ab}:{d['catalog_id']}", "ability": ab,
                        "catalog_id": d["catalog_id"], "ref": d["catalog_id"],
                        "name": d.get("display_name") or d["catalog_id"],
                        "modality": d.get("modality"), "size_gb": d.get("size_gb"),
                        "min_vram_gb": d.get("min_vram_gb")})
    for k in known:
        out.append({**k, "known": True, "catalog_id": k.get("ref")})
    return out


def upgrade_verdicts(cands: Iterable[dict], *, amap: dict,
                     used_fn: Optional[Callable[[str], tuple[bool, str]]] = None,
                     fit_fn: Optional[Callable[[dict], tuple[bool, str, dict]]] = None,
                     size_fn: Optional[Callable[[dict], Optional[float]]] = None,
                     relate_fn: Optional[Callable] = None, root: Optional[Path] = None,
                     require_used: bool = True, now: Optional[float] = None) -> list[dict]:
    """T3 verdict per candidate, gates in order: the ability is ready · it is
    used (``require_used``: the "Can get better" offer needs it; the T3
    trigger does not) · it helps · it fits at full speed.

    Each verdict: ``{cand, ability, upgrade, offer, why, used, helps, fits,
    replaces, large}``; ``why`` is the first gate that failed (or None)."""
    rows = {a["id"]: a for a in amap.get("abilities") or []}
    out: list[dict] = []
    for c in cands:
        v = {"cand": c, "ability": c["ability"], "upgrade": False, "offer": False,
             "why": None, "used": None, "helps": None, "fits": None,
             "replaces": None, "large": False}
        out.append(v)
        row = rows.get(c["ability"])
        if row is None or row.get("state") != "ready":
            v["why"] = "the ability has no engine yet (that is 'Can add')"
            continue
        used, why_used = (used_fn or (lambda a: ability_used(a, amap=amap, now=now)))(
            c["ability"])
        v["used"] = why_used
        if not used and require_used:
            v["why"] = why_used
            continue
        h = _helps(c, row, root=root, relate_fn=relate_fn)
        v["helps"], v["replaces"], v["large"] = h["why"], h["replaces"], h["large"]
        if not h["ok"]:
            v["why"] = h["why"]
            continue
        if c.get("size_gb") is None and size_fn is not None:
            try:
                c["size_gb"] = size_fn(c)
            except Exception as exc:  # noqa: BLE001 — offline: size unknown
                log.info("size of %s unknown: %s", c["id"], exc)
        fits, why_fit, _fit = (fit_fn or fits_here)(c)
        v["fits"] = why_fit
        if not fits:
            v["why"] = why_fit
            continue
        v["upgrade"] = True
        v["offer"] = bool(used)
        if not used:
            v["why"] = why_used
        v["reason"] = _upgrade_reason(c["ability"], c)
    return out


# --- the verdict ----------------------------------------------------------------------


def _loads(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (list, dict)):
        return raw
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return default


def _mode_label(mode_id: str) -> str:
    from . import modes as M

    m = M.MODES.get(mode_id)
    return m.label if m else mode_id


def short_name(row: dict) -> str:
    name = row.get("display_name") or str(row.get("catalog_id") or "")
    return name.split(":", 1)[-1].split("/")[-1]


def _licence(row: dict, ctx: Context) -> dict:
    from . import licensing

    ev = _loads(row.get("evidence"), {})
    lid = row.get("license_id") or ev.get("license_id")
    lic = licensing.licence_state(
        lid, family=row.get("family"), base_model=row.get("base_model"),
        name=" ".join(str(x) for x in (row.get("display_name"), row.get("catalog_id")) if x),
        territory=ctx.territory)
    stored = row.get("commercial_status") or ev.get("commercial_status")
    if lic["state"] == "unknown" and stored in _STORED_REASON:
        # Civitai's grant list is read at scan time and not kept on the row;
        # its verdict (commercial_status) is, so it is trusted here.
        return {"state": stored, "reason": _STORED_REASON[stored],
                "revenue_cap_usd": None, "gated": True}
    return lic


_STORED_REASON = {
    "commercial": "okuro's reading: likely allows commercial use (the uploader's "
                  "Civitai permissions)",
    "conditional": "okuro's reading: likely commercial use only under its conditions "
                   "(the uploader's Civitai permissions)",
    "non_commercial": "okuro's reading: likely non-commercial — personal use only without "
                      "the provider's licence (the uploader's Civitai permissions)",
}


#: This computer runs Apple's MLX format (a Mac). Measured once per process.
APPLE_HOST = platform.system() == "Darwin"


def apple_only(row: dict) -> bool:
    """The release ships Apple's MLX format only (the mlx-community publisher,
    or the source's ``mlx`` library tag): it runs on a Mac, not on NVIDIA
    graphics cards — whatever its size says."""
    cid = str(row.get("catalog_id") or "")
    tags = {str(t).lower() for t in _loads(row.get("source_tags"), []) or []}
    return publisher_of(cid) == "mlx-community" or "mlx" in tags


def _fit(row: dict, ctx: Context) -> dict:
    """``{runs, via, best, quant, reason}`` — does it run here, and how. An
    Apple-only (MLX) release runs only on a Mac: on any other computer it is
    not a fit, however small (measured 2026-10-06: mlx-community rows were
    shown as "runs at full speed" because the size arithmetic knows no
    format)."""
    cid = row["catalog_id"]
    if apple_only(row) and not APPLE_HOST:
        return {"runs": False, "via": None, "best": None, "quant": None, "full_speed": None,
                "reason": "made for Apple computers (MLX format) — this computer cannot run it"}
    best = ctx.fits.get(cid)
    ev = _loads(row.get("evidence"), {})
    runs = best is not None or bool(ev.get("runnable_idle"))
    quants = [q for q in ctx.quants.get(cid) or [] if q.get("fits")]
    q = min(quants, key=lambda r: r.get("size_gb") or 1e9) if quants else None
    if runs:
        where = (best or {}).get("gpu") or (best or {}).get("mode") or ev.get("best_placement")
        speed = (best or {}).get("speed_class")
        return {"runs": True, "via": "itself", "best": best, "quant": q,
                "full_speed": speed == "fast" if speed else None,
                "reason": "runs on this computer" + (f" ({where})" if where else "")}
    if q:
        return {"runs": True, "via": "smaller version", "best": None, "quant": q,
                "full_speed": None,
                "reason": f"a smaller version fits ({q.get('quant') or 'quantized'}, "
                          f"{q.get('size_gb') or '?'} GB on {', '.join(q['fits'][:2])})"}
    # Discovery guarantees runnability (owner 398be32d) — so a model is never
    # hidden on a fit that had no size: the release's own files decide, read
    # the way the Try dialog reads them (one reader of one fact). MEASURED
    # 2026-10-24: 62 of 1,389 rows read "too big" / "not measured" although a
    # version of them fits here, most of them models under 1 GB.
    v = ctx.variant_fit(cid) if ctx.variant_fit is not None else None
    if v:
        return {"runs": True, "via": "a version that fits", "best": None, "quant": None,
                "full_speed": v.get("speed") == "fast",
                "reason": f"a version runs on this computer ({v.get('size_text')}, "
                          f"{v.get('speed_text')})"}
    known = best is not None or "runnable_idle" in ev or cid in ctx.quants
    return {"runs": False, "via": None, "best": None, "quant": None, "full_speed": None,
            "reason": ("too big for this computer, and no smaller version fits"
                       if known else "not measured against this computer yet")}


def _variant_fit_fn(db) -> Callable[[str], Optional[dict]]:
    """``catalog_id -> option`` of the Try dialog (``try_choices.choices``,
    stored files only, no network) that runs here — the recommended one when
    it does, else the first that does — or None (none fits, or none readable)."""
    def _fn(cid: str) -> Optional[dict]:
        from .try_choices import choices

        try:
            opts = choices(cid, db=db, network=False)["quality"]["options"]
        except Exception as exc:  # noqa: BLE001 — unreadable: the stored answer stands
            log.debug("variants of %s unreadable: %s", cid, exc)
            return None
        runs = [o for o in opts if o.get("speed") in ("fast", "usable")]
        return next((o for o in runs if o.get("recommended")), runs[0] if runs else None)
    return _fn


def _t1(row: dict, ctx: Context) -> tuple[list[str], Optional[str]]:
    """``(reasons, subject)`` — the subject is what the news is about (one
    family, one template, one Comfy-Org repo), so it is announced once."""
    if row.get("relation") in RELATED:
        return [], None
    reasons: list[str] = []
    subject: Optional[str] = None
    cid = str(row["catalog_id"])
    from . import sources as S

    src = S.source_of(cid)
    if src is not None and row.get("base_model"):
        # a family the source's own feed saw for the first time (feeds:
        # model_family_events, keyed by source)
        ts = ctx.family_events.get((src.name, row["base_model"]))
        if ts and ctx.fresh(ts):
            reasons.append(f"a new model family on {src.label or src.name}: "
                           f"{row['base_model']}")
            subject = subject or f"{src.name}:{row['base_model']}"
    if publisher_of(cid) == "comfy-org" and ctx.fresh(row.get("first_seen_at")):
        reasons.append("a new ComfyUI-ready release")
        subject = subject or f"comfy-org:{cid}"
    if src is not None and src is S.adapter(S.BARE):
        # ComfyUI templates name their models by bare repo id
        repo = cid.split(":", 1)[1].lower()
        new = sorted({t for t, d in ctx.template_repos.get(repo, []) if ctx.fresh(d)})
        if new:
            reasons.append(f"a new ComfyUI workflow uses it ({new[0]})")
            subject = subject or f"template:{new[0]}"
    return reasons, subject


def _t2(modes: list[str], ctx: Context) -> list[str]:
    return [m for m in modes if m not in ctx.covered]


def _t3(row: dict, modes: Optional[list[str]], fit: dict, ctx: Context) -> Optional[dict]:
    full = fit.get("full_speed")

    def _fit_fn(c):
        if fit["via"] != "itself" or full is False:
            return False, "no full-speed placement on this computer", {}
        return True, "runs at full speed", {}

    cands = upgrade_candidates([{**row, "modes": modes}], known=())
    vs = upgrade_verdicts(cands, amap=ctx.amap, used_fn=ctx.used_fn or (lambda a: (False, "")),
                          fit_fn=_fit_fn, relate_fn=ctx.relate_fn, root=ctx.root,
                          require_used=False)
    hits = [v for v in vs if v["upgrade"]]
    if not hits:
        return None
    # D5d: only a trusted publisher's release (or the engine publisher's own)
    # is an upgrade — never someone else's merge or finetune.
    pubs = ctx.publishers or trusted_publishers()
    kept: list[tuple[dict, str]] = []
    refused: list[str] = []
    for v in hits:
        ok, why = t3_trust(row, [_engine_org(v["replaces"], ctx.root)], pubs)
        if ok:
            kept.append((v, why))
        else:
            refused.append(why)
    if not kept:
        return {"id": "T3", "refused": refused}
    large = any(v["large"] for v, _ in kept)
    reasons = [f"a newer version of the engine {_ABILITY_NAME[v['ability']]} uses now — {why}"
               for v, why in kept]
    return {"id": "T3", "size": "large" if large else "small", "reasons": reasons,
            "abilities": [v["ability"] for v, _ in kept],
            "replaces": [v["replaces"] for v, _ in kept]}


def _t4(row: dict) -> list[str]:
    if not (row.get("chains_new") or 0):
        return []
    chains = _loads(row.get("chains"), []) or []
    labels = [c.get("label") for c in chains if c.get("new") and c.get("label")]
    n = int(row["chains_new"])
    head = f"makes {n} new chain{'s' if n != 1 else ''} possible"
    return [head + (": " + "; ".join(labels[:2]) if labels else "")]


def _t6(row: dict, modes: list[str], ctx: Context) -> Optional[dict]:
    """A model of a kind okuro serves itself, and not that exact model again."""
    if not ctx.served or row.get("relation") in NOT_NEW_HERE:
        return None
    kinds = sorted({ctx.mode_caps.get(m) for m in modes} & set(ctx.served))
    if not kinds:
        return None
    return {"id": "T6", "kinds": kinds,
            "reasons": [f"a kind okuro serves itself ({', '.join(kinds)}) that runs here "
                        f"and is not on this computer"]}


def judge(row: dict, ctx: Context) -> dict:
    """ONE row → ``{interesting, triggers, reasons, details, score, licence,
    fit, modes}``. ``reasons`` are plain user words (:func:`plain_reasons`);
    ``details`` the expert evidence (each trigger's own reasons).

    ``row`` is a ``model_discoveries`` row (raw or shaped). Pure: reads only
    ``row`` and ``ctx``."""
    from . import modes as M

    modes_raw = _loads(row.get("modes"), None)
    modes = M.ordered([m for m in modes_raw or [] if m in M.MODES]) if modes_raw else []
    lic = _licence(row, ctx)
    fit = _fit(row, ctx)
    out = {"catalog_id": row["catalog_id"], "interesting": False, "triggers": [],
           "reasons": [], "details": [], "score": 0.0, "licence": lic, "fit": fit,
           "modes": modes, "gates": {}}

    gates = out["gates"]
    status = row.get("status")
    if status == "installed" or row.get("install_state") == "present":
        gates["installed"] = "already on this computer"
    if status == "dismissed":
        gates["dismissed"] = "you dismissed it"
    if not fit["runs"]:
        gates["fit"] = fit["reason"]
    if lic["state"] == "not_here":
        gates["licence"] = lic["reason"]

    trig: list[dict] = []
    t1, t1_subject = _t1(row, ctx)
    if t1:
        trig.append({"id": "T1", "reasons": t1, "subject": t1_subject})
    new_modes = _t2(modes, ctx)
    if new_modes:
        trig.append({"id": "T2", "modes": new_modes,
                     "reasons": [_t2_reason(m) for m in new_modes[:2]]})
    t3 = _t3(row, modes_raw if modes_raw is not None else None, fit, ctx)
    if t3 and t3.get("refused"):
        out["t3_refused"] = t3["refused"]       # evidence only: not a trigger
    elif t3:
        trig.append(t3)
    t4 = _t4(row)
    if t4:
        trig.append({"id": "T4", "reasons": t4})
    if fit["via"] == "smaller version":
        trig.append({"id": "T5", "reasons": [fit["reason"]], "quant": fit["quant"]})
    t6 = _t6(row, modes, ctx)
    if t6:
        trig.append(t6)

    out["triggers"] = trig
    if gates:
        out["reasons"] = out["details"] = list(gates.values())
        return out
    if not trig:
        out["reasons"] = out["details"] = [
            "runs here, but nothing new: no new family, mode, upgrade, chain or "
            "smaller version"]
        return out
    out["interesting"] = True
    # reasons = what a user reads (plain words, mode-first headline beside it);
    # details = the evidence an expert reads (family, repo, quant, card names).
    out["details"] = [r for t in trig for r in t["reasons"]]
    out["reasons"] = plain_reasons(trig, _target(modes, trig, ctx.covered),
                                   chains_new=row.get("chains_new"),
                                   chains=_loads(row.get("chains"), []) or [],
                                   names=_row_names(row, fit))
    base = float(row.get("score") or 0)
    score = 0.3 * min(base, 1.0)
    for t in trig:
        key = "T3-small" if t["id"] == "T3" and t.get("size") == "small" else t["id"]
        score += WEIGHTS[key]
    out["score"] = round(min(score, 1.0), 3)
    return out


def channel_of(trigger: dict) -> str:
    """immediate for T1, T2 and a large T3; ``page`` (no notice at all) for a
    page-only trigger; the morning digest for the rest."""
    if trigger["id"] in PAGE_ONLY:
        return "page"
    if trigger["id"] in ("T1", "T2"):
        return "immediate"
    if trigger["id"] == "T3" and trigger.get("size") == "large":
        return "immediate"
    return "digest"


def notice_text(row: dict, verdict: dict, trigger: dict) -> str:
    """Mode first in plain words, then the model name, then why."""
    mode = (trigger.get("modes") or verdict.get("modes") or [None])[0]
    lead = _mode_label(mode) if mode else (row.get("modality") or "model")
    why = trigger["reasons"][0]
    if trigger["id"] == "T2" and mode:
        why = _t2_reason(mode)        # the reason names the SAME mode as the lead
    return f"{lead} — {short_name(row)}: {why}"


def _t2_reason(mode: str) -> str:
    return f"does something no Module here does yet: {_mode_label(mode)} — suggest a new Module"


# --- the pass -------------------------------------------------------------------------

_JUDGE_COLS = ("triggers", "reasons", "judge_score", "licence_state", "licence_reason",
               "judged_at")


def _has_cols(db) -> bool:
    try:
        have = {r["name"] for r in db.fetchall("PRAGMA table_info(model_discoveries)")}
    except Exception:  # noqa: BLE001
        return False
    return set(_JUDGE_COLS) <= have


def _rows(db) -> list[dict]:
    have = {r["name"] for r in db.fetchall("PRAGMA table_info(model_discoveries)")}
    want = ["catalog_id", "display_name", "modality", "category", "status", "score",
            "min_vram_gb", "family", "version", "base_model", "relation",
            "relation_target", "license_id", "commercial_status", "modes", "evidence",
            "first_seen_at", "install_state", "chains", "chains_new", "source_url",
            "source_tags",
            # a hidden row is never announced (okuro.ai_models.hidden): read its tags
            "variant_tags"]
    cols = [c for c in want if c in have]
    return [dict(r) for r in db.fetchall(
        f"SELECT {', '.join(cols)} FROM model_discoveries")]


def judge_discoveries(*, db=None, ctx: Optional[Context] = None, dry_run: bool = False,
                      notify: bool = True,
                      signal_add_fn: Optional[Callable] = None,
                      offers: bool = True, root: Optional[Path] = None,
                      catalog_ids: Optional[Iterable[str]] = None) -> dict:
    """Judge EVERY discovery row, persist the verdict, file the notices, and
    hand T3 upgrades to the "Can get better" offers (better.py consumes them).

    Runs at the end of model-suggestions, after the chain pass (T4 needs it).
    ``dry_run`` computes and returns, writes nothing (no notices either).
    ``catalog_ids``: judge only these rows (a row added by its link,
    ai_models.by_link) — the same verdict, the rest untouched."""
    if db is None:
        from okuro.db import get_db

        db = get_db()
    ctx = ctx or Context.load(db=db, root=root)
    rows = _rows(db)
    if catalog_ids is not None:
        only = set(catalog_ids)
        rows = [r for r in rows if r["catalog_id"] in only]
    verdicts = []
    counts = {t: 0 for t in TRIGGER_ORDER}
    persist = _has_cols(db) and not dry_run
    for r in rows:
        v = judge(r, ctx)
        verdicts.append((r, v))
        if v["interesting"]:
            for t in v["triggers"]:
                counts[t["id"]] += 1
        if persist:
            db.execute(
                "UPDATE model_discoveries SET interesting = ?, interesting_why = ?, "
                "triggers = ?, reasons = ?, judge_score = ?, licence_state = ?, "
                "licence_reason = ?, judged_at = datetime('now') WHERE catalog_id = ?",
                (1 if v["interesting"] else 0, "; ".join(v["details"])[:400] or None,
                 json.dumps(v["triggers"]), json.dumps(v["reasons"]), v["score"],
                 v["licence"]["state"], v["licence"]["reason"], r["catalog_id"]))
    notices = {"immediate": 0, "digest": 0, "signals": 0, "already": 0}
    if notify and persist:
        from okuro.ai_models.hidden import row_is_hidden

        # a hidden row (okuro.ai_models.hidden) is never announced
        notices = dispatch_notices([(r, v) for r, v in verdicts
                                    if v["interesting"] and not row_is_hidden(r)],
                                   db=db, signal_add_fn=signal_add_fn)
    offered = None
    if offers and not dry_run:
        try:
            from . import better

            ups = [r for r, v in verdicts
                   if any(t["id"] == "T3" for t in v["triggers"]) and v["interesting"]]
            res = better.scan(root=root, amap=ctx.amap, discoveries=ups,
                              used_fn=ctx.used_fn, fit_fn=_stored_fit_fn(ctx),
                              size_fn=_stored_size_fn(db))
            offered = len(res["counted"])
        except Exception as exc:  # noqa: BLE001 — offers must never fail the pass
            log.warning("can-get-better offers not refreshed: %s", exc)
    return {"status": "ok", "dry_run": dry_run, "rows": len(rows),
            "interesting": sum(1 for _, v in verdicts if v["interesting"]),
            "triggers": counts,
            "t3_refused": sum(1 for _, v in verdicts if v.get("t3_refused")), "notices": notices, "offers": offered,
            "verdicts": [v for _, v in verdicts]}


def _stored_fit_fn(ctx: Context) -> Callable:
    """T3 fit from the stored placement; a seed row (no stored fit) is fitted
    the usual way (placement arithmetic, no download, no network)."""
    def _fn(c: dict):
        best = ctx.fits.get(c.get("catalog_id") or "")
        if best is None:
            return fits_here(c)
        if best.get("speed_class") == "fast":
            return True, f"runs at full speed ({best.get('mode')})", {}
        return False, "no full-speed placement on this computer", {}
    return _fn


def _stored_size_fn(db) -> Callable:
    """An offer's size from what is stored (seed file list, release manifest)
    — the pass never asks the network."""
    def _fn(c: dict) -> Optional[float]:
        files = c.get("files") or []
        if files and all(f.get("bytes") for f in files):
            return round(sum(int(f["bytes"]) for f in files) / 1024 ** 3, 1)
        try:
            r = db.fetchone("SELECT SUM(size_bytes) AS b FROM model_release_files "
                            "WHERE catalog_id = ? AND role = 'primary'",
                            (c.get("catalog_id"),))
        except Exception:  # noqa: BLE001
            return None
        return round(float(r["b"]) / 1024 ** 3, 1) if r and r["b"] else None
    return _fn


#: Immediate signals one pass may file; the rest of the news goes to the
#: digest (a first run on a fresh install must not ring 150 times).
MAX_IMMEDIATE_PER_PASS = 10


def rank_key(score: Any, catalog_id: Any) -> tuple:
    """THE candidate order: best judgement score first, then the id (stable)."""
    try:
        sc = float(score or 0)
    except (TypeError, ValueError):
        sc = 0.0
    return (-sc, str(catalog_id))


def _t2_modes(triggers: Iterable[dict]) -> list[str]:
    t2 = next((t for t in triggers or [] if t.get("id") == "T2"), None)
    return [m for m in (t2 or {}).get("modes") or [] if m]


def model_identity(catalog_id: Any) -> str:
    """ONE model across sources and ids (D2e). A HuggingFace repo is its
    packaging-blind name (:func:`identity.name_key`, D1a): Comfy-Org's
    repackage, the lab's release and a community reupload of
    ``MiniMax-H3`` are one model; so are two reuploads of the same upscaler.
    Versions survive the key (``Qwen-Image-2.1`` ≠ ``Qwen-Image``)."""
    from .sources import adapter

    cid = str(catalog_id or "")
    src, _, ref = cid.partition(":")
    a = adapter(src) if ref else None
    key = a.identity_key(ref) if a is not None else None
    return f"model:{key}" if key else cid


def new_mode_candidates(entries: Iterable[tuple[str, Any, Iterable[str]]], *,
                        identity: Optional[Callable[[str], str]] = model_identity
                        ) -> dict[str, list[str]]:
    """THE ranking of candidates per new mode — ONE source of truth for the
    "New for you" mode cards (:func:`for_you`) and for which candidate a new
    mode's notice names (:func:`dispatch_notices`).

    ``entries`` are ``(catalog_id, score, uncovered modes)``. Returns
    ``{mode: [catalog_id, … best first]}``, the modes ordered by their best
    candidate (then by how many candidates they have).

    D2e: one MODEL counts once per mode (``identity``): of several rows of
    the same model only the best-ranked stays; :func:`same_model_rows` names
    the others."""
    by: dict[str, dict[str, tuple]] = {}
    for cid, score, ms in entries:
        key = identity(cid) if identity else cid
        k = rank_key(score, cid)
        for m in ms or []:
            ids = by.setdefault(m, {})
            if key not in ids or k < ids[key]:
                ids[key] = k
    order = sorted(by.items(), key=lambda kv: (min(kv[1].values()), -len(kv[1]), kv[0]))
    return {m: [k[1] for k in sorted(ids.values())] for m, ids in order}


def same_model_rows(catalog_ids: Iterable[str],
                    identity: Callable[[str], str] = model_identity) -> dict[str, list[str]]:
    """``{catalog_id: [other rows of the same model]}`` (only rows that have any)."""
    groups: dict[str, list[str]] = {}
    for cid in catalog_ids:
        groups.setdefault(identity(cid), []).append(cid)
    return {c: [o for o in g if o != c] for g in groups.values() if len(g) > 1 for c in g}


def _subjects(t: dict, row: dict) -> list[str]:
    """What a trigger's news is ABOUT, in preference order. T2 = each new
    mode (a second voice-clone model is not news once the first was said);
    T1 = the family / template / repo; T3 = the candidate itself."""
    if t["id"] == "T2":
        return [f"mode:{m}" for m in t.get("modes") or []]
    if t["id"] == "T1":
        return [t.get("subject") or f"row:{row['catalog_id']}"]
    return [f"row:{row['catalog_id']}"]


def _said_subjects(raw: Optional[str]) -> list[str]:
    """A stored subject; one T2 notice may announce several modes
    (``mode:a,mode:b``)."""
    if not raw:
        return []
    return raw.split(",") if raw.startswith("mode:") else [raw]


def dispatch_notices(pairs: Iterable[tuple[dict, dict]], *, db,
                     signal_add_fn: Optional[Callable] = None,
                     max_immediate: int = MAX_IMMEDIATE_PER_PASS) -> dict:
    """File each NEW (candidate, trigger) once.

    Immediate (T1, T2, large T3) only for the FIRST candidate of its subject
    — a new mode or family is announced once — and at most ``max_immediate``
    signals per pass; everything else, and every digest trigger, becomes a
    morning-brief line. One signal per candidate.

    A new mode is announced with the candidate :func:`new_mode_candidates`
    ranks best for it among those not announced yet — the SAME candidate the
    "New for you" mode card puts first. A candidate best for several new modes
    announces them in one signal."""
    pairs = list(pairs)
    try:
        seen = {(r["catalog_id"], r["trigger"]) for r in db.fetchall(
            "SELECT catalog_id, trigger FROM model_discovery_notices")}
        said = {x for r in db.fetchall(
            "SELECT subject FROM model_discovery_notices "
            "WHERE channel = 'immediate' AND subject IS NOT NULL")
            for x in _said_subjects(r["subject"])}
    except Exception:  # noqa: BLE001 — table predates 179
        return {"immediate": 0, "digest": 0, "signals": 0, "already": 0}
    if signal_add_fn is None:
        from okuro.sense.signals import signal_add as signal_add_fn
    best_for = {m: ids[0] for m, ids in new_mode_candidates(
        (r["catalog_id"], v.get("score"), _t2_modes(v["triggers"]))
        for r, v in pairs if (r["catalog_id"], "T2") not in seen).items()}
    out = {"immediate": 0, "digest": 0, "signals": 0, "already": 0}
    ordered = sorted(pairs, key=lambda p: rank_key(p[1].get("score"), p[0]["catalog_id"]))
    for row, v in ordered:
        cid = row["catalog_id"]
        noticed = [t for t in v["triggers"] if t["id"] not in PAGE_ONLY]
        fresh = [t for t in noticed if (cid, t["id"]) not in seen]
        out["already"] += len(noticed) - len(fresh)
        plan: list[tuple[dict, str, list[str]]] = []   # (trigger, channel, subjects)
        for t in fresh:
            subjects: list[str] = []
            ch = channel_of(t)
            if ch == "immediate":
                if t["id"] == "T2":
                    subjects = [f"mode:{m}" for m in t.get("modes") or []
                                if best_for.get(m) == cid and f"mode:{m}" not in said]
                else:
                    first = next((x for x in _subjects(t, row) if x not in said), None)
                    subjects = [first] if first else []
                if not subjects or out["signals"] >= max_immediate:
                    ch, subjects = "digest", []
            plan.append((t, ch, subjects))
        now_t = [(t, subs) for t, ch, subs in plan if ch == "immediate"]
        sig_id = None
        if now_t:
            t0, subs0 = now_t[0]
            text = notice_text(row, v, _lead(t0, subs0))
            try:
                sig = signal_add_fn(
                    source="proactive", severity="info",
                    summary=f"New for you: {text}"[:280], source_ref=cid,
                    evidence={"scanner": "model_suggest", "catalog_id": cid,
                              "triggers": [t["id"] for t in v["triggers"]],
                              "reasons": v["reasons"], "details": v["details"],
                              "licence": v["licence"]["state"],
                              "modes": v["modes"], "score": v["score"]},
                    suggested_action="okuro models for-you")
                sig_id = (sig or {}).get("id")
                out["signals"] += 1
                said.update(x for _, subs in now_t for x in subs)
            except Exception as exc:  # noqa: BLE001
                log.warning("notice for %s not filed: %s", cid, exc)
                plan = [(t, ch, subs) for t, ch, subs in plan if ch != "immediate"]
        for t, ch, subs in plan:
            db.execute(
                "INSERT OR IGNORE INTO model_discovery_notices "
                "(catalog_id, trigger, channel, size, subject, text, signal_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (cid, t["id"], ch, t.get("size"), ",".join(subs) or None,
                 notice_text(row, v, _lead(t, subs)),
                 sig_id if ch == "immediate" else None))
            out[ch] += 1
    return out


def _lead(t: dict, subjects: list[str]) -> dict:
    """The trigger as the notice leads with it: a T2 announcing chosen modes
    leads with those (the reason names the same mode, critique of D5a)."""
    ms = [x.split(":", 1)[1] for x in subjects if x.startswith("mode:")]
    return {**t, "modes": ms} if ms else t


# --- the brief (ONE channel: digest lines + Can-get-better offers) ---------------------

NOTICE_PREFIX = "notice:"


def digest_lines(*, db=None, limit: int = 8) -> list[dict]:
    """Digest notices the brief has not said yet, best candidates first."""
    if db is None:
        from okuro.db import get_db

        db = get_db()
    try:
        rows = db.fetchall(
            "SELECT n.catalog_id, n.trigger, n.text FROM model_discovery_notices n "
            "LEFT JOIN model_discoveries d ON d.catalog_id = n.catalog_id "
            "WHERE n.channel = 'digest' AND n.briefed_at IS NULL "
            "AND COALESCE(d.status, 'new') NOT IN ('installed', 'dismissed') "
            "ORDER BY COALESCE(d.judge_score, 0) DESC, n.created_at LIMIT ?", (int(limit),))
    except Exception:  # noqa: BLE001
        return []
    return [{"id": f"{NOTICE_PREFIX}{r['catalog_id']}|{r['trigger']}",
             "text": f"New for you: {r['text']}"} for r in rows]


def brief_lines(*, db=None, root: Optional[Path] = None, limit: int = 8) -> list[dict]:
    """Everything the morning brief says about models, each ONCE: tested
    upgrade offers (ability words), then the discovery digest."""
    out: list[dict] = []
    try:
        from .better import brief_lines as offer_lines

        out.extend(offer_lines(root=root))
    except Exception as exc:  # noqa: BLE001
        log.debug("offer lines unavailable: %s", exc)
    out.extend(digest_lines(db=db, limit=limit))
    return out


def mark_briefed(ids: Iterable[str], *, db=None, root: Optional[Path] = None) -> None:
    ids = list(ids)
    offer_ids = [i for i in ids if not str(i).startswith(NOTICE_PREFIX)]
    if offer_ids:
        from .better import mark_briefed as mark_offers

        mark_offers(offer_ids, root=root)
    keys = [str(i)[len(NOTICE_PREFIX):].rsplit("|", 1) for i in ids
            if str(i).startswith(NOTICE_PREFIX)]
    if not keys:
        return
    if db is None:
        from okuro.db import get_db

        db = get_db()
    for cid, trig in keys:
        db.execute("UPDATE model_discovery_notices SET briefed_at = datetime('now') "
                   "WHERE catalog_id = ? AND trigger = ?", (cid, trig))


# --- "New for you" (API / CLI) ---------------------------------------------------------


def _primary(triggers: list[dict]) -> Optional[str]:
    ids = {t["id"] for t in triggers}
    return next((t for t in TRIGGER_ORDER if t in ids), None)


def _target(modes: list[str], triggers: list[dict], covered: dict) -> dict:
    """Which Module the model goes to: an existing one covering its mode, or
    a new Module suggestion for a mode nothing covers."""
    t2 = next((t for t in triggers if t["id"] == "T2"), None)
    # D5d: a row that is news BECAUSE of a new mode goes to a new Module for
    # that mode — never to the Module of the mode it shares with what is here.
    for m in ([] if _primary(triggers) == "T2" and (t2 or {}).get("modes") else modes):
        cov = covered.get(m)
        if cov and not (t2 and m in (t2.get("modes") or [])):
            ab = (cov.get("abilities") or [None])[0]
            return {"kind": "existing", "module": ab, "mode": m,
                    "label": f"add to {_ABILITY_NAME.get(ab, ab)} ({_mode_label(m)})"}
    m = ((t2 or {}).get("modes") or modes or [None])[0]
    return _new_target(m) if m else {"kind": "new", "module": None, "mode": None,
                                     "label": "new Module suggestion"}


def _row_names(row: dict, fit: Optional[dict] = None) -> list[str]:
    """Every name of THIS row a user-facing reason must not carry: model,
    repo, family, base model, smaller-version repo and quant, card names."""
    names = [row.get("display_name"), short_name(row), row.get("family"),
             row.get("base_model")]
    cid = str(row.get("catalog_id") or "")
    if ":" in cid:
        repo = cid.split(":", 1)[1]
        names += [repo, *repo.split("/")]
    q = (fit or {}).get("quant") or {}
    names += [q.get("child_repo"), q.get("quant"), *(q.get("fits") or [])]
    best = (fit or {}).get("best") or {}
    names += [best.get("gpu")]
    return [str(n) for n in names if n]


def _ability_of(triggers: list[dict], target: dict) -> Optional[str]:
    t3 = next((t for t in triggers if t["id"] == "T3"), None)
    ab = ((t3 or {}).get("abilities") or [None])[0] or (
        target.get("module") if target.get("kind") == "existing" else None)
    return ab if ab in _ABILITY_NAME else None


def plain_reasons(triggers: list[dict], target: dict, *, chains_new: Any = None,
                  chains: Optional[list[dict]] = None,
                  names: Iterable[str] = ()) -> list[str]:
    """One or two reasons a user reads on the card, in plain words — never a
    model, family, file, quant or graphics card name (those are ``details``).
    The card's headline (:func:`headline`) leads with the mode; these say why.
    Every reason passes :func:`jargon_in`; a chain label that does not is
    dropped, the sentence stays."""
    primary = _primary(triggers)
    ab = _ability_of(triggers, target)
    ab_name = _ABILITY_NAME.get(ab) if ab else None
    names = list(names)
    out: list[str] = []
    if primary == "T2":
        out.append("Nothing on this machine makes this yet.")
    elif primary == "T1":
        out.append("A new family of models — nothing from it is here yet.")
    elif primary == "T3":
        t3 = next(t for t in triggers if t["id"] == "T3")
        out.append(f"Newer than what {ab_name} uses now." if ab_name
                   else "Newer than what you use now.")
        if t3.get("size") == "large":
            out.append("A big step up.")
    elif primary == "T4":
        new = [c for c in chains or [] if c.get("new")]
        n = int(chains_new or len(new) or 0)
        head = f"Makes {n} new combination{'' if n == 1 else 's'} possible"
        first = next((c.get("label") for c in new if c.get("label")), None)
        line = f"{head}, like {first}." if first else f"{head}."
        out.append(line if not jargon_in(line, names=names) else f"{head}.")
    elif primary == "T5":
        out.append("A smaller version now fits this machine.")
    elif primary == "T6":
        out.append("Runs on this computer and is not here yet.")
    if len(out) < 2:
        if target.get("kind") == "existing" and ab_name:
            out.append(f"It would join {ab_name}.")
        elif target.get("kind") == "new":
            out.append("It would start a new Module.")
    return [r for r in out if not jargon_in(r, names=names)][:2]


def headline(modes: list[str], triggers: list[dict], target: dict) -> str:
    """The card's first line: the mode in plain words. A new mode (T2) names
    the mode(s) nothing here covers — the reason it is news — never the
    model's covered primary mode (D5d)."""
    if _primary(triggers) == "T2":
        t2 = next(t for t in triggers if t["id"] == "T2")
        new = [m for m in t2.get("modes") or [] if m]
        if new:
            labels = [_mode_label(m) for m in new[:2]]
            more = f" (+{len(new) - 2} more)" if len(new) > 2 else ""
            return "okuro could add: " + " and ".join(labels) + more
    mode = target.get("mode") if target.get("mode") in modes else (modes or [None])[0]
    label = _mode_label(mode) if mode else "a new kind of result"
    return f"okuro could add: {label}" if _primary(triggers) == "T2" else label


def _shape(r: dict, covered: dict, fits: dict, decisions: dict,
           manifest: Optional[dict] = None, base_ids: Optional[dict] = None) -> dict:
    """One "New for you" item. ``reasons`` / ``headline`` are computed here
    from the stored triggers with the SAME functions the verdict uses, so a
    row judged before plain reasons existed reads right without a re-judge."""
    from . import licence_evidence
    from . import modes as M

    trig = _loads(r.get("triggers"), []) or []
    modes = M.ordered([m for m in _loads(r.get("modes"), []) or [] if m in M.MODES])
    chains = _loads(r.get("chains"), []) or []
    best = fits.get(r["catalog_id"])
    quant = next((t.get("quant") for t in trig if t["id"] == "T5"), None)
    target = _target(modes, trig, covered)
    names = _row_names(r, {"quant": quant, "best": best})
    return {
        "catalog_id": r["catalog_id"], "name": short_name(r),
        "display_name": r.get("display_name"), "source_url": r.get("source_url"),
        "primary_trigger": _primary(trig), "triggers": trig,
        "headline": headline(modes, trig, target),
        "reasons": plain_reasons(trig, target, chains_new=r.get("chains_new"),
                                 chains=chains, names=names),
        "details": [x for t in trig for x in t.get("reasons") or []],
        "score": r.get("judge_score"),
        "modes": [{"id": m, "label": _mode_label(m),
                   "covered": m in covered} for m in modes],
        "target": target,
        "chains": [{"label": c.get("label"), "new": bool(c.get("new")),
                    "status": c.get("status"), "known_good": bool(c.get("known_good"))}
                   for c in chains[:5]],
        "chains_new": r.get("chains_new"),
        "licence": licence_evidence.view(r, state=r.get("licence_state") or "unknown",
                                         reason=r.get("licence_reason"), base_ids=base_ids),
        "fit": {"runs_via": "smaller version" if quant else "itself",
                "placement": (best or {}).get("mode"), "gpu": (best or {}).get("gpu"),
                "speed": (best or {}).get("speed_class"),
                "est_vram_gb": (best or {}).get("est_vram_gb"),
                "quant": quant},
        "budget": budget(r, manifest=(manifest or {}).get(r["catalog_id"]), best=best,
                         quant=quant),
        "install_state": r.get("install_state"), "status": r.get("status"),
        "last_decision": decisions.get(r["catalog_id"]),
    }


#: Request states after which a "try" no longer holds the row: the run ended
#: without the model going live, so the owner can Try it again.
_CLOSED_REQUEST = ("done", "cancelled", "failed")
#: Written by the owner's produce reset (D10, ``okuro produce reset``) for a
#: model whose engine it forgot: the answers before it no longer hold, so a
#: done/live Try reads as no answer and the row offers Try again. Never a
#: user's answer (not in :data:`DECISIONS`); the request row is not touched.
RESET_DECISION = "reset"


def _decisions(db) -> dict:
    """catalog_id → the user's LAST answer (rows in insert order).

    A "try" whose onboarding request has closed (cancelled, failed, or done
    without going live) is no longer an answer: the row shows Try again
    instead of "Queued" forever (MoGe, 2026-10-04). A ``reset`` row clears
    every answer before it."""
    try:
        rows = db.fetchall(
            "SELECT d.catalog_id, d.decision, d.decided_at, d.request_id, "
            "r.status AS request_status, r.outcome AS request_outcome "
            "FROM model_discovery_decisions d "
            "LEFT JOIN model_onboarding_requests r ON r.id = d.request_id ORDER BY d.id")
    except Exception:  # noqa: BLE001 — requests table predates 179: decisions only
        try:
            rows = db.fetchall("SELECT catalog_id, decision, decided_at, request_id "
                               "FROM model_discovery_decisions ORDER BY id")
        except Exception:  # noqa: BLE001
            return {}
    out: dict = {}
    for r in rows:
        d = dict(r)
        status, outcome = d.pop("request_status", None), d.pop("request_outcome", None)
        if d["decision"] == RESET_DECISION:
            out.pop(d["catalog_id"], None)
            continue
        if d["decision"] == "try" and status in _CLOSED_REQUEST and outcome != "live":
            out.pop(d["catalog_id"], None)
            continue
        out[d["catalog_id"]] = d
    return out


#: Answers that take a row off "New for you". ``dismiss`` also sets the row's
#: status (the SQL filter); ``later`` is only a decision, so it is filtered here.
SET_ASIDE = ("later",)
INCLUDES = ("later",)


def for_you(*, db=None, covered: Optional[dict] = None, limit: int = 100,
            include: Iterable[str] = ()) -> dict:
    """Interesting rows grouped by their primary trigger (T1 → T6), best first,
    except T2: one entry per NEW MODE with its best candidates
    (:func:`_new_mode_group`, D5d). At most ``limit`` rows (T2: modes) PER GROUP (a global cap measured to hide every T3–T5
    row behind 100 T2 rows). Rows the user dismissed or that are installed
    never appear. Rows set aside ("Not now", last answer ``later``) are left
    out and counted in ``set_aside``; ``include=("later",)`` also returns them
    as ``set_aside_items`` (never inside ``groups``). ``total`` and
    ``counts`` count what ``groups`` show."""
    include = {str(i).strip() for i in include or () if str(i).strip()}
    if db is None:
        from okuro.db import get_db

        db = get_db()
    if covered is None:
        try:
            from .installed_modes import covered_modes

            covered = covered_modes()
        except Exception:  # noqa: BLE001
            covered = {}
    have = {r["name"] for r in db.fetchall("PRAGMA table_info(model_discoveries)")}
    if not set(_JUDGE_COLS) <= have:
        return {"groups": [], "total": 0, "judged": False, "set_aside": 0}
    from okuro.ai_models.hidden import visible

    # hidden rows (okuro.ai_models.hidden) are on no view
    rows = visible(dict(r) for r in db.fetchall(
        "SELECT * FROM model_discoveries WHERE interesting = 1 AND judged_at IS NOT NULL "
        "AND status NOT IN ('installed', 'dismissed') "
        "AND COALESCE(install_state, '') != 'present' "
        "ORDER BY judge_score DESC, last_seen_at DESC"))
    dec = _decisions(db)
    aside = [r for r in rows
             if (dec.get(r["catalog_id"]) or {}).get("decision") in SET_ASIDE]
    shown = [r for r in rows
             if (dec.get(r["catalog_id"]) or {}).get("decision") not in SET_ASIDE]
    want = shown + (aside if "later" in include else [])
    try:
        from .fitting import best_fits

        fits = best_fits([r["catalog_id"] for r in want], subject_kind="release") if want else {}
    except Exception:  # noqa: BLE001
        fits = {}
    man = _manifest_sizes(db)
    from .licence_evidence import base_licence_ids

    bases = base_licence_ids(db, (r.get("base_model") for r in want))
    shaped = [_shape(r, covered, fits, dec, man, bases) for r in shown]
    groups = []
    for t in TRIGGER_ORDER:
        if t == "T2":
            g = _new_mode_group(shaped, limit=int(limit))
            if g:
                groups.append(g)
            continue
        items = [s for s in shaped if s["primary_trigger"] == t]
        if items:
            groups.append({"trigger": t, "label": TRIGGERS[t], "count": len(items),
                           "items": items[:int(limit)]})
    out = {"groups": groups, "total": len(shaped), "judged": True,
           "counts": {t: sum(1 for s in shaped
                             if any(x["id"] == t for x in s["triggers"]))
                      for t in TRIGGER_ORDER},
           "set_aside": len(aside)}
    if "later" in include:
        out["set_aside_items"] = [_shape(r, covered, fits, dec, man, bases) for r in aside]
    return out


#: Candidates a new-mode card shows (the rest are counted).
BEST_PER_MODE = 3

#: The plain reasons of a new-mode card (the same words a T2 item carries).
NEW_MODE_REASONS = ("Nothing on this machine makes this yet.", "It would start a new Module.")


def _new_mode_group(shaped: list[dict], *, limit: int = 100) -> Optional[dict]:
    """The T2 group: ONE entry per mode nothing here covers, with its best
    candidates (:func:`new_mode_candidates` — the order the notices use).

    Every interesting row with a T2 trigger is a candidate of each of its new
    modes (also a row whose primary trigger is T1: the best way to a new mode
    may be a new family). ``count`` = new modes; ``candidates`` = distinct
    MODELS (D2e: one model from several sources counts once; the best row
    carries the others in ``same_model``); ``items`` stays empty — a T2 row
    is shown inside its mode cards."""
    t2 = [s for s in shaped if _t2_modes(s["triggers"])]
    if not t2:
        return None
    by_id = {s["catalog_id"]: s for s in t2}
    ranked = new_mode_candidates((s["catalog_id"], s.get("score"), _t2_modes(s["triggers"]))
                                 for s in t2)
    twins = same_model_rows(by_id)
    modes = [_mode_entry(m, [{**by_id[c], "same_model": twins.get(c, [])} for c in ids])
             for m, ids in ranked.items()]
    return {"trigger": "T2", "label": TRIGGERS["T2"], "count": len(modes),
            "candidates": len({model_identity(c) for c in by_id}), "items": [],
            "modes": modes[:limit]}


def _mode_entry(mode: str, cands: list[dict]) -> dict:
    label = _mode_label(mode)
    lic: dict[str, int] = {}
    for c in cands:
        st = c["licence"]["state"]
        lic[st] = lic.get(st, 0) + 1
    fast = sum(1 for c in cands if c["fit"].get("speed") == "fast")
    smaller = sum(1 for c in cands if c["fit"].get("runs_via") == "smaller version")
    n = len(cands)
    bits = [f"{n} model{'' if n == 1 else 's'} could do this"]
    if lic.get("commercial"):
        bits.append(f"{lic['commercial']} likely allow{'s' if lic['commercial'] == 1 else ''} "
                    f"commercial use (okuro's reading)")
    if fast:
        bits.append(f"{fast} run{'s' if fast == 1 else ''} at full speed")
    return {
        "mode": mode, "label": label, "headline": f"okuro could add: {label}",
        "reasons": list(NEW_MODE_REASONS), "candidate_count": n,
        "summary": " · ".join(bits),
        "licence": lic, "fit": {"full_speed": fast, "smaller_version": smaller},
        "best": [{**c, "target": _new_target(mode)} for c in cands[:BEST_PER_MODE]],
    }


def _new_target(mode: str) -> dict:
    return {"kind": "new", "module": mode, "mode": mode,
            "label": f"new Module suggestion: {_mode_label(mode)}"}


def _manifest_sizes(db, ids: Optional[Iterable[str]] = None) -> dict:
    """catalog_id → (bytes, files) of the release manifest's primary +
    component files. One query for the whole list."""
    ids = list(ids) if ids is not None else None
    where, params = "", ()
    if ids is not None:
        if not ids:
            return {}
        where = f" AND catalog_id IN ({', '.join('?' for _ in ids)})"
        params = tuple(ids)
    try:
        rows = db.fetchall(
            "SELECT catalog_id, SUM(size_bytes) AS b, COUNT(*) AS n "
            "FROM model_release_files WHERE role IN ('primary', 'component')"
            f"{where} GROUP BY catalog_id", params)
    except Exception:  # noqa: BLE001 — table predates the manifest
        return {}
    return {r["catalog_id"]: (r["b"], r["n"]) for r in rows if r["b"]}


def _manifest_files(db, ids: Iterable[str]) -> dict[str, list[tuple[str, int, str]]]:
    """catalog_id → [(path, bytes, role)] of the release manifest's primary +
    component files of its default release (:func:`default_files`) — what
    :func:`one_variant` reads. One query."""
    ids = [i for i in ids if i]
    if not ids:
        return {}
    try:
        rows = db.fetchall(
            "SELECT catalog_id, path, size_bytes, role FROM model_release_files "
            "WHERE role IN ('primary', 'component') AND catalog_id IN "
            f"({', '.join('?' for _ in ids)})", tuple(ids))
    except Exception:  # noqa: BLE001 — table predates the manifest
        return {}
    out: dict[str, list[tuple[str, int, str]]] = {}
    for r in rows:
        out.setdefault(r["catalog_id"], []).append(
            (str(r["path"]), int(r["size_bytes"] or 0), str(r["role"])))
    return {cid: default_files(cid, fs) for cid, fs in out.items()}


def default_files(catalog_id: str, files: list[tuple[str, int, str]]
                  ) -> list[tuple[str, int, str]]:
    """The files of the release a Try pulls by default — the source adapter
    says (``Source.default_files``: a Civitai model lists every version it
    ever had; a Try pulls the newest)."""
    from .sources import source_of

    src = source_of(catalog_id)
    return src.default_files(files) if src is not None else list(files)


def _release_note(catalog_id: Optional[str]) -> Optional[str]:
    from .sources import source_of

    src = source_of(str(catalog_id or ""))
    return getattr(src, "default_files_note", None) if src is not None else None


_WEIGHT_EXT = (".safetensors", ".gguf", ".bin", ".pt", ".pth", ".ckpt", ".onnx", ".sft")
#: Another runtime's weights, counted only where the manifest made them the
#: model's own (identity._finish: a repo that ships nothing else). ``.onnx_data``
#: is an ONNX graph's weights, summed with its ``.onnx`` as one logical file.
_EXPORT_EXT = (".onnx_data", ".tflite", ".mlmodel", ".msgpack")
_SHARD_RE = re.compile(r"[-_.]?\d{5}-of-\d{5}", re.IGNORECASE)
#: Precision / quant / packaging words a variant adds to one model's file name.
_VARIANT_WORD_RE = re.compile(
    r"[-_.](bf16|fp16|fp32|f16|f32|fp8(?:mixed|scaled)?|e4m3fn|e5m2|scaled|mixed|int8|int4|convrot|nvfp4|mxfp4(?:_moe)?"
    r"|awq|gptq|w\d+a\d+|i?q\d(?:_[a-z0-9]+)*|k_[sml]|orig|full|pruned)(?=[-_.]|$)",
    re.IGNORECASE)
#: ComfyUI folders: the main weights …
_COMFY_MAIN_DIRS = frozenset({"diffusion_models", "checkpoints", "unet", "unet_gguf"})
#: … and the parts a model NEEDS (one variant of each). Every other folder
#: (loras, model_patches, controlnet, embeddings, upscalers) is an optional extra.
_COMFY_PART_DIRS = frozenset({"text_encoders", "clip", "vae", "audio_encoders",
                              "clip_vision"})
#: Diffusers folders: the denoiser (alternatives when there are several, e.g.
#: ``transformer`` and ``transformer_ref``) — every other folder is needed.
_DIFFUSERS_DENOISER_RE = re.compile(r"^(transformer(_\w+)?|unet|prior|decoder)$", re.IGNORECASE)
_DIFFUSERS_PART_RE = re.compile(
    r"^(transformer(_\w+)?|unet|prior|decoder|text_encoder(_\d)?|vae|audio_vae|video_vae"
    r"|vocoder|connectors|latent_upsampler|image_encoder)$", re.IGNORECASE)
#: More distinct models than this among a repo's primary files = a collection.
COLLECTION_MODELS = 8
#: A main-weights candidate smaller than this share of the largest one in the
#: same release is a side file — a tokenizer, a draft head, a projector, a
#: dense head — never "the model". The most compressed real variant (~1.5 bit
#: per weight) of the biggest one a repo lists (fp32, 32 bit) is ~1/21 of it.
#: MEASURED 2026-10-28: without it ~39 listed models were sized by such a file
#: (a 24B GGUF repo shown as 0.01 GB, a 7B as its 0.38 GB tokenizer).
SIDE_FILE_FRAC = 1 / 25
#: Words naming a SIDE model a repo ships beside its main weights — a
#: speculative-decoding head (MTP, draft, DFlash), a tokenizer, an importance
#: matrix. File-format and technique words, never a model name; a file or
#: folder carrying one is never the model's main weights (MEASURED
#: 2026-10-28: a 12B GGUF shown as its 0.86 GB MTP head, a 27B as its 3.85 GB
#: dflash2/ draft, a 35B as its 1.19 GB MTP quant).
_SIDE_WORD_RE = re.compile(r"(^|[_\-./])(mtp|draft|dflash\d*|tokenizer|imatrix)([_\-./]|$)",
                           re.IGNORECASE)


def _not_side(sizes: Iterable[int], largest: Optional[int] = None) -> list[int]:
    """The sizes that can be a model's main weights: not below
    :data:`SIDE_FILE_FRAC` of ``largest`` (default: the largest of them)."""
    sizes = [b for b in sizes if b]
    if not sizes:
        return []
    floor = (largest or max(sizes)) * SIDE_FILE_FRAC
    return [b for b in sizes if b >= floor]


def _logical_files(files: Iterable[tuple[str, int, str]]) -> list[tuple[str, str, int, str]]:
    """``(dir, name, bytes, role)`` per weight file, shards of one file summed."""
    acc: dict[tuple[str, str, str], int] = {}
    for path, size, role in files:
        low = path.lower()
        if not (low.endswith(_WEIGHT_EXT) or (role != "other" and low.endswith(_EXPORT_EXT))):
            continue
        d, _, name = path.rpartition("/")
        name = _SHARD_RE.sub("", name.rsplit(".", 1)[0])
        acc[(d, name, role)] = acc.get((d, name, role), 0) + int(size or 0)
    return [(d, n, b, r) for (d, n, r), b in acc.items()]


def _stem(name: str) -> str:
    prev = None
    while prev != name:
        prev, name = name, _VARIANT_WORD_RE.sub("", name)
    return name.lower()


_COMFY_EXTRA_DIRS = frozenset({"loras", "lora", "model_patches", "controlnet", "embeddings",
                               "upscale_models", "latent_upscale_models"})


def _comfy_roots(dirs: Iterable[str]) -> set[str]:
    """Folders holding a ComfyUI main-weights folder (``diffusion_models`` …),
    at any depth (``split/diffusion_models``)."""
    out = set()
    for d in dirs:
        parts = d.split("/") if d else []
        for i, p in enumerate(parts):
            if p.lower() in _COMFY_MAIN_DIRS:
                out.add("/".join(parts[:i]))
    return out


def _layout_of(d: str, comfy_roots: set[str] = frozenset()) -> tuple[tuple[str, str], str]:
    """``((layout kind, layout root), part)`` of a file's folder: the ComfyUI
    folder set (beside a main-weights folder), a diffusers pipeline (root =
    the folder above its component folders), or a plain folder."""
    parts = d.split("/") if d else []
    for i, p in enumerate(parts):
        root = "/".join(parts[:i])
        if root in comfy_roots and p.lower() in (_COMFY_MAIN_DIRS | _COMFY_PART_DIRS):
            return ("comfy", root), p.lower()
        if root in comfy_roots and p.lower() in _COMFY_EXTRA_DIRS:
            return ("extra", root), p.lower()
    for i, p in enumerate(parts):
        if _DIFFUSERS_PART_RE.match(p):
            return ("diffusers", "/".join(parts[:i])), p.lower()
    if parts and parts[0].lower() in _COMFY_EXTRA_DIRS:
        return ("extra", ""), parts[0].lower()
    return ("plain", d), d


def _layout_bytes(kind: str, files: list[tuple[str, str, int, str]]) -> Optional[int]:
    """One variant of ONE layout, or None when it has no main weights."""
    if kind == "diffusers":
        best: dict[str, int] = {}
        for part, n, b, _ in files:
            best[part] = min(b, best.get(part, b))
        den = [b for p, b in best.items() if _DIFFUSERS_DENOISER_RE.match(p)]
        if not den:
            return None
        return min(den) + sum(b for p, b in best.items() if not _DIFFUSERS_DENOISER_RE.match(p))
    if kind == "comfy":
        main = [b for part, _, b, _ in files if part in _COMFY_MAIN_DIRS]
        if not main:
            return None
        need: dict[tuple[str, str], int] = {}
        for part, n, b, _ in files:
            if part in _COMFY_PART_DIRS:
                need[(part, _stem(n))] = min(b, need.get((part, _stem(n)), b))
        return min(main) + sum(need.values())
    if kind == "plain":
        main = _not_side(b for _, n, b, role in files
                         if role == "primary" and not _PLAIN_PART_RE.search(n))
        return min(main) if main else None
    return None


def _adapter_bytes(logical: list[tuple[str, str, int, str]]) -> Optional[int]:
    """ONE adapter file of a LoRA release: a weight file outside every
    full-model layout (a diffusers pipeline, a ComfyUI main-weights folder),
    side files left out; the smallest when the repo ships several LoRAs.
    None when the repo ships nothing but a full model."""
    roots = _comfy_roots(d for d, _, _, _ in logical)
    own = [b for d, _, b, _ in logical
           if _layout_of(d, roots)[0][0] in ("plain", "extra")]
    own = _not_side(own)
    return min(own) if own else None


def one_variant(files: Iterable[tuple[str, int, str]], *,
                adapter: bool = False) -> Optional[dict]:
    """The download of ONE usable variant of a release, from its manifest.

    A repo often holds the same model several times (bf16 / fp8 / int8 /
    GGUF quants, sharded or not, a ComfyUI single-file AND a diffusers
    layout) plus optional extras. The sum of all files is not what a Try
    downloads. Rule (stated in ``basis``, never hidden): per layout — a
    diffusers pipeline (the smallest denoiser + every other folder), the
    ComfyUI folders (the smallest main weight + the smallest variant of each
    text encoder / VAE …), a plain folder (its smallest main weight) — and
    the cheapest layout wins. LoRAs, control models and other extras are left
    out. A repo with more than :data:`COLLECTION_MODELS` distinct models is a
    collection: its size depends on which model, so ``gb`` is None. A lower
    bound, not a measurement — the variant okuro picks may be larger.

    A file far smaller than the largest main weights is a side file, never
    the model (:data:`SIDE_FILE_FRAC`). ``adapter`` (the release is a LoRA —
    its source says so): the download is the adapter's own file; a full
    model the repo also ships (a merged copy, a diffusers pipeline) is not
    what a LoRA needs — its base model is counted on its own."""
    logical = [f for f in _logical_files(files)
               if not _SIDE_WORD_RE.search(f"{f[0]}/{f[1]}")]
    if adapter:
        own = _adapter_bytes(logical)
        if own is not None:
            return {"gb": round(gb_of(own), 2), "collection": False,
                    "basis": "the LoRA file itself — the base model it needs is counted "
                             "on its own"}
    primary = [f for f in logical if f[3] == "primary"]
    if not primary:
        return None
    layouts: dict[tuple[str, str], list[tuple[str, str, int, str]]] = {}
    roots = _comfy_roots(d for d, _, _, _ in logical)
    for d, n, b, role in logical:
        key, part = _layout_of(d, roots)
        layouts.setdefault(key, []).append((part, n, b, role))
    # A folder beside a diffusers pipeline's own folders (prompt_enhancer/,
    # duration_head/) belongs to that pipeline, not a model of its own.
    pipes = {root for kind, root in layouts if kind == "diffusers"}
    for kind, d in [k for k in layouts if k[0] == "plain" and k[1]]:
        if d.rpartition("/")[0] in pipes:
            del layouts[(kind, d)]
    models = {(key, _stem(n)) for key, fl in layouts.items() if key[0] == "plain"
              for _, n, _, role in fl if role == "primary"}
    if len(models) > COLLECTION_MODELS:
        return {"gb": None, "collection": True,
                "basis": f"a collection of {len(models)} different models — the download "
                         "depends on which one"}
    sizes = _not_side((b for (kind, _), fl in layouts.items()
                       if (b := _layout_bytes(kind, fl)) is not None),
                      largest=max(b for _, _, b, _ in primary))
    if not sizes:
        return None
    return {"gb": round(gb_of(min(sizes)), 2), "collection": False,
            "basis": "smallest variant of the main weights plus the parts it needs "
                     "(text encoder, VAE …), extras left out — the variant okuro picks "
                     "may be larger"}


#: Two main-weights files within this fraction of each other's size (and with
#: the same precision words) are the same weights repacked.
SAME_WEIGHTS_FRAC = 0.01

#: A plain folder's part a model NEEDS beside its main weights: the vision
#: projector of a multimodal GGUF (a file-format word, not a model name).
_PLAIN_PART_RE = re.compile(r"(^|[_\-.])(mmproj|projector)([_\-.]|$)", re.IGNORECASE)


def _variant_words(name: str) -> str:
    """The precision / quant words of one weights file name ("Q4_K_M",
    "BF16", "FP8 SCALED") — the technical detail, "" when it names none."""
    words, prev = [], None
    while prev != name:
        prev = name
        m = _VARIANT_WORD_RE.search(name)
        if m:
            words.append(m.group(1).upper())
            name = name[:m.start()] + name[m.end():]
    return " ".join(words)


def model_variants(files: Iterable[tuple[str, int, str]]) -> list[dict]:
    """EVERY usable variant of a release, from its manifest, ONE SET PER MODEL
    the release ships — the choices behind :func:`one_variant` (which keeps
    only the cheapest of all).

    A repo often holds several models (a repack of one line's versions, a
    reference and a frame model side by side). Each model is a file stem (its
    name without precision / quant / packaging words, :func:`_stem`; a
    diffusers pipeline is its own model), and each gets every main-weights
    file of it as a variant (shards together), in each layout
    :func:`one_variant` knows, with the parts it needs (the smallest variant
    of each text encoder / VAE / projector …). The same main weights in two
    layouts (a single file AND a diffusers pipeline: within
    :data:`SAME_WEIGHTS_FRAC` of each other's size and the same precision
    words — a repack differs by header bytes) are one variant: the smaller
    download is kept. A model whose biggest file is a side file of the
    release (:data:`SIDE_FILE_FRAC`) is no model. ``[]`` for a collection or a
    release without main weights.

    Order (:func:`_order_models`): the line with the most main files first
    (what this release is mostly about), a tie by name, and within one line —
    models whose names differ only in their numbers — the highest number
    first (the newest version); never by bytes. Each: ``{model, label,
    variants, line, lead}`` — ``lead`` True on the first set only when its
    line leads alone (the Try recommends inside it). ``model`` the stem (or the
    pipeline folder), ``label`` the words that tell it from the release's
    other models (:func:`_model_labels`), ``variants`` smallest first, each
    ``{bytes, files: [{path, bytes}], main_files, main, precision, layout}``:
    ``main_files`` the paths of its main weights (shards; the parts are only
    in ``files``), ``main`` the
    main weights' file name without shard / extension, ``precision`` its
    quant / precision words (:func:`_variant_words`). Names no model: every
    word comes from the files."""
    groups: dict[tuple[str, str, str], dict] = {}
    for path, size, role in files:
        if (role not in ("primary", "component")
                or not path.lower().endswith(_WEIGHT_EXT + _EXPORT_EXT)
                or _SIDE_WORD_RE.search(path.rsplit(".", 1)[0])):
            continue
        d, _, name = path.rpartition("/")
        key = (d, _SHARD_RE.sub("", name.rsplit(".", 1)[0]), role)
        g = groups.setdefault(key, {"bytes": 0, "files": []})
        g["bytes"] += int(size or 0)
        g["files"].append({"path": path, "bytes": int(size or 0)})
    roots = _comfy_roots(d for d, _, _ in groups)
    layouts: dict[tuple[str, str], list[tuple[str, str, str, dict]]] = {}
    for (d, n, role), g in groups.items():
        key, part = _layout_of(d, roots)
        layouts.setdefault(key, []).append((part, n, role, g))
    pipes = {root for kind, root in layouts if kind == "diffusers"}
    for kind, d in [k for k in layouts if k[0] == "plain" and k[1]]:
        if d.rpartition("/")[0] in pipes:
            del layouts[(kind, d)]
    models = {(key, _stem(n)) for key, fl in layouts.items() if key[0] == "plain"
              for _, n, role, _ in fl if role == "primary"}
    if len(models) > COLLECTION_MODELS:
        return []

    def smallest(items: list[tuple[str, str, str, dict]]) -> list[dict]:
        best: dict[tuple[str, str], dict] = {}
        for part, n, _, g in items:
            k = (part, _stem(n))
            if k not in best or g["bytes"] < best[k]["bytes"]:
                best[k] = g
        return list(best.values())

    out: list[dict] = []
    for (kind, root), fl in layouts.items():
        if kind == "plain":
            mains = [f for f in fl if f[2] == "primary" and not _PLAIN_PART_RE.search(f[1])]
            parts = smallest([f for f in fl if _PLAIN_PART_RE.search(f[1])])
        elif kind == "comfy":
            mains = [f for f in fl if f[0] in _COMFY_MAIN_DIRS]
            parts = smallest([f for f in fl if f[0] in _COMFY_PART_DIRS])
        elif kind == "diffusers":
            mains = [f for f in fl if _DIFFUSERS_DENOISER_RE.match(f[0])]
            parts = smallest([f for f in fl if not _DIFFUSERS_DENOISER_RE.match(f[0])])
        else:
            continue
        for part, n, _, g in mains:
            fs = g["files"] + [x for p in parts for x in p["files"]]
            model = ("/".join(x for x in (root, part) if x) if kind == "diffusers"
                     else _stem(n))
            out.append({"bytes": sum(x["bytes"] for x in fs), "main_bytes": g["bytes"],
                        "files": fs, "main_files": [x["path"] for x in g["files"]],
                        "main": n, "precision": _variant_words(n),
                        "layout": kind, "model": model})
    keep: list[dict] = []
    for v in sorted(out, key=lambda v: v["bytes"]):
        # one model's weights repacked, or the same weights in another layout;
        # two models of ONE layout are two models even at the same size
        if not any(k["precision"] == v["precision"]
                   and (k["model"] == v["model"] or k["layout"] != v["layout"])
                   and abs(k["main_bytes"] - v["main_bytes"])
                   <= SAME_WEIGHTS_FRAC * max(k["main_bytes"], v["main_bytes"])
                   for k in keep):
            keep.append(v)
    by_model: dict[str, list[dict]] = {}
    for v in keep:
        by_model.setdefault(v["model"], []).append(v)
    largest = max((v["main_bytes"] for v in keep), default=0)
    sets = _order_models([{"model": m, "variants": vs} for m, vs in by_model.items()
                          if max(v["main_bytes"] for v in vs) >= largest * SIDE_FILE_FRAC])
    labels = _model_labels([s_["model"] for s_ in sets])
    for s_ in sets:
        for v in s_["variants"]:
            del v["main_bytes"]
            del v["model"]
    return [{"model": s_["model"], "label": labels[s_["model"]], "variants": s_["variants"],
             "line": s_["line"], "lead": bool(s_.get("lead"))} for s_ in sets]


#: A model name's number runs: the version words of one model line ("2511",
#: "2.1"). Masked, they leave the line's name.
_NUMBER_RE = re.compile(r"\d+")
#: Where a model name splits into words.
_NAME_WORD_RE = re.compile(r"[_\-.\s]+")


def _line_of(model: str) -> str:
    """The model's line: its name with every number masked — two versions of
    one line share it, another model does not."""
    return _NUMBER_RE.sub("#", model)


def _order_models(sets: list[dict]) -> list[dict]:
    """THE order of a release's models (Try sheet S3: a stated rule, never
    bytes — +2 KB on one file used to flip it): lines by how many main files
    they ship (the line a release is mostly about leads), a tie by the line's
    name; in a line, the highest number first (the newest version), then the
    name. Each set gets ``line`` and ``line_files``; the first set LEADS only
    when its line ships strictly more main files than every other line
    (``lead`` — the Try recommends inside it, else it recommends nothing)."""
    lines: dict[str, list[dict]] = {}
    for s_ in sets:
        lines.setdefault(_line_of(s_["model"]), []).append(s_)
    count = {ln: sum(len(s_["variants"]) for s_ in ms) for ln, ms in lines.items()}

    def version(s_: dict) -> tuple:
        return (tuple(-int(x) for x in _NUMBER_RE.findall(s_["model"])), s_["model"])

    out: list[dict] = []
    for ln in sorted(lines, key=lambda ln: (-count[ln], ln)):
        for s_ in sorted(lines[ln], key=version):
            out.append({**s_, "line": ln, "line_files": count[ln]})
    if out:
        rest = [count[ln] for ln in lines if ln != out[0]["line"]]
        out[0]["lead"] = not rest or out[0]["line_files"] > max(rest)
    return out


def _model_labels(models: list[str]) -> dict[str, str]:
    """What tells each model from the release's other models of its line: the
    name's words they do not share ("2511" beside "2509"); a model alone in
    its line is named in full."""
    lines: dict[str, list[str]] = {}
    for m in models:
        lines.setdefault(_line_of(m), []).append(m)
    out: dict[str, str] = {}
    for ms in lines.values():
        if len(ms) == 1:
            out[ms[0]] = ms[0]
            continue
        words = {m: [w for w in _NAME_WORD_RE.split(m) if w] for m in ms}
        shared = set.intersection(*(set(ws) for ws in words.values()))
        for m in ms:
            own = [w for w in words[m] if w not in shared]
            out[m] = "_".join(own) or m
    return out


def variants(files: Iterable[tuple[str, int, str]]) -> list[dict]:
    """The variants of the release's FIRST model (:func:`model_variants`
    order), smallest first — the one-model view. ``[]`` for a collection or a
    release without main weights."""
    sets = model_variants(files)
    return sets[0]["variants"] if sets else []


def budget(row: dict, *, manifest: Optional[tuple] = None, best: Optional[dict] = None,
           quant: Optional[dict] = None,
           files: Optional[list[tuple[str, int, str]]] = None,
           adapter: bool = False) -> dict:
    """THE download budget — the same object on a "New for you" item and on
    the onboarding request its Try creates. GB to download, the disk it takes
    and the time at :data:`ASSUMED_DOWNLOAD_MB_S`, from the best source known:
    the smaller version that fits (T5: that is what would download) · the
    release manifest · the placement estimate · the source's VRAM figure.

    ``files`` (the manifest's file list) adds ``one_variant_gb`` /
    ``one_variant_basis`` / ``collection``: ONE variant's download
    (:func:`one_variant`), next to ``download_gb``, which stays the sum of
    every file (what a whole-repo pull takes). ``adapter``: the release is a
    LoRA (:func:`one_variant`). ``files`` are the release's DEFAULT files
    (:func:`_manifest_files`: a Civitai model's newest version).

    Every GB here is DECIMAL (okuro.units, owner ruling 2026-10-12) and the
    budget carries the stamp; the quant / VRAM figures it falls back on are
    counted in 1024**3 GB (the fit domain) and converted."""
    gb, basis = None, None
    if quant and quant.get("size_gb"):
        gb = round(from_gib(quant["size_gb"]), 2)
        basis = "size of the smaller version that fits, from the source"
    elif manifest and manifest[0]:
        gb = round(gb_of(manifest[0]), 2)
        basis = (f"release manifest, {manifest[1]} files (a repo with several variants "
                 f"needs only one of them)")
    elif best and best.get("est_vram_gb"):
        gb, basis = round(from_gib(best["est_vram_gb"]), 2), "placement estimate"
    elif row.get("min_vram_gb"):
        gb, basis = round(from_gib(row["min_vram_gb"]), 2), "VRAM estimate from the source"
    minutes = (round(bytes_of(gb) / MB / ASSUMED_DOWNLOAD_MB_S / 60, 1) if gb else None)
    out = {"download_gb": gb, "disk_gb": round(gb * 1.1, 2) if gb else None, GB_UNIT: DECIMAL,
           "est_download_minutes": minutes,
           "basis": (basis or "unknown — no manifest and no size from the source")
           + (f"; time assumes {ASSUMED_DOWNLOAD_MB_S:.0f} MB/s" if minutes else "")}
    if files is not None:
        ov = None if quant and quant.get("size_gb") else one_variant(files, adapter=adapter)
        if ov is None:
            out.update(one_variant_gb=gb, one_variant_basis=out["basis"], collection=False,
                       one_variant_minutes=minutes)
        else:
            vgb = ov["gb"]
            note = _release_note(row.get("catalog_id"))
            out.update(one_variant_gb=vgb,
                       one_variant_basis=ov["basis"] + (f" — {note}" if note else ""),
                       collection=ov["collection"],
                       one_variant_minutes=(round(bytes_of(vgb) / MB / ASSUMED_DOWNLOAD_MB_S
                                                                  / 60, 1) if vgb else None))
    return out


# --- decisions and onboarding requests ------------------------------------------------

DECISIONS = ("try", "dismiss", "later")


class LicenceNotAccepted(PermissionError):
    """A Try the owner has not confirmed with "I have checked the licence
    myself" yet — EVERY Try needs that (owner decision 776c7b47), whatever
    okuro reads the licence as. ``licence`` is the full licence view (tag,
    reading, disclaimer, links, a derivative's base licence)."""

    def __init__(self, licence: dict):
        super().__init__(licence.get("reason") or "licence needs your confirmation")
        self.licence = licence


def _open_request(db, catalog_id: str) -> Optional[dict]:
    r = db.fetchone("SELECT * FROM model_onboarding_requests WHERE catalog_id = ? "
                    "AND status NOT IN ('done', 'cancelled', 'failed') "
                    "ORDER BY created_at DESC LIMIT 1", (catalog_id,))
    return _request_shape(dict(r), db) if r else None


def _request_shape(r: dict, db=None) -> dict:
    for k in ("modes", "chains", "licence", "fit", "budget", "triggers", "pre_consent",
              "quality"):
        r[k] = _loads(r.get(k), None)
    if db is not None:
        from .licence_evidence import evidence_for

        r["licence_evidence"] = evidence_for(db, request_ids=[r["id"]])
    return r


def decide(catalog_id: str, decision: str, *, accept_licence: bool = False,
           db=None, covered: Optional[dict] = None, mode: Optional[str] = None,
           accepted_by: str = "unknown caller",
           fetch_licence: Optional[Callable[[str], dict]] = None,
           download_allowed_gb: Optional[float] = None,
           permission_surface: str = "", quality: Optional[str] = None) -> dict:
    """Record the user's answer. ``try`` creates (or returns the open)
    onboarding request; ``dismiss`` sets the row dismissed; ``later`` only
    logs. Every answer is kept in ``model_discovery_decisions`` for ranking.

    ``mode``: a Try from a new-mode card — the request goes to a new Module
    for THAT mode (one of the row's new modes; anything else is a ValueError).

    ``try`` needs ``accept_licence`` for EVERY licence state (owner decision
    776c7b47 — a licence okuro reads as commercial is no exception). The
    confirmation is recorded with ``accepted_by`` and a snapshot of the
    licence text (``licence_evidence.record_acceptance``; ``fetch_licence``
    replaces the network fetch). ``not_here`` is refused even confirmed.

    ``download_allowed_gb`` (owner decisions P1 = A, P2 = A): the owner's
    "Download allowed up to N GB without asking", given with the licence
    tick. Stored on the request as ``pre_consent``
    (``orchestrator.authority.validate_pre_consent``: this model, N GB, the
    licence evidence of this tick, ``permission_surface`` — the caller binds
    "try" for the owner only) and handed to the run by the consumer. It
    covers the download and the draft Module the onboarding flow creates on
    its download question; making it live always asks. A request already
    started keeps running without it (``pre_consent_note`` says so).

    ``quality`` (owner, 2026-10-15): the Try's quality answer — an option id
    of ``try_choices.choices`` (small | balanced | best | only). Stored on
    the request as ``quality`` (``try_choices.chosen``: its label, size and
    files) for the onboarding prompt; checked before anything is written,
    and, like the permission, only while the request has not started.

    Raises KeyError (unknown id), ValueError (bad decision, or a permission
    that is not the owner's or not a positive GB figure) and
    :class:`LicenceNotAccepted` (try without ``accept_licence``, or a licence
    that does not cover this territory)."""
    if decision not in DECISIONS:
        raise ValueError(f"decision is one of {DECISIONS}")
    if db is None:
        from okuro.db import get_db

        db = get_db()
    r = db.fetchone("SELECT * FROM model_discoveries WHERE catalog_id = ?", (catalog_id,))
    if r is None:
        raise KeyError(catalog_id)
    row = dict(r)
    trig = _loads(row.get("triggers"), []) or []
    out: dict = {"ok": True, "catalog_id": catalog_id, "decision": decision}
    req = None
    if decision == "try":
        from . import licence_evidence

        state = row.get("licence_state") or "unknown"
        view = licence_evidence.view(
            row, state=state, reason=row.get("licence_reason"),
            base_ids=licence_evidence.base_licence_ids(db, [row.get("base_model")]))
        lic = {**view, "accepted": bool(accept_licence)}
        if state == "not_here" or not accept_licence:
            raise LicenceNotAccepted(lic)
        if mode is not None and mode not in _t2_modes(trig):
            raise ValueError(f"{mode} is not a new mode of {catalog_id}")
        qrec = None
        if quality is not None:
            # Checked before anything is written, like the permission.
            from .try_choices import chosen

            qrec = chosen(catalog_id, str(quality), db=db)
        pc = None
        if download_allowed_gb is not None:
            # Checked before anything is written: a refused permission
            # leaves no request behind.
            from okuro.orchestrator.authority import validate_pre_consent

            pc = validate_pre_consent({"subjects": [{"catalog_id": catalog_id}],
                                       "budget_gb": download_allowed_gb,
                                       "licence_checked": True},
                                      surface=permission_surface)
        req = _open_request(db, catalog_id)
        if req is None:
            # The row becomes visible to the consumer complete: evidence and
            # permission are written BEFORE the queued row and its wake.
            rid = _new_request_id()
            ev = licence_evidence.record_acceptance(db, row, accepted_by=accepted_by,
                                                    request_id=rid, licence=view,
                                                    fetch=fetch_licence)
            if pc is not None:
                pc = _with_evidence(pc, rid, ev)
            req = _create_request(db, row, trig, lic, covered=covered, mode=mode, rid=rid,
                                  pre_consent=pc, quality=qrec)
        else:
            ev = licence_evidence.record_acceptance(db, row, accepted_by=accepted_by,
                                                    request_id=req["id"], licence=view,
                                                    fetch=fetch_licence)
            if pc is not None:
                pc = _with_evidence(pc, req["id"], ev)
                # Only while the consumer has not stamped it (same CAS key it
                # uses); it re-reads the row after its stamp.
                db.execute("UPDATE model_onboarding_requests SET pre_consent = ? WHERE id = ? "
                           "AND status = 'queued' AND task_id IS NULL",
                           (json.dumps(pc, sort_keys=True), req["id"]))
                r = db.fetchone("SELECT pre_consent FROM model_onboarding_requests "
                                "WHERE id = ?", (req["id"],))
                if not r or _loads(r["pre_consent"], {}).get("id") != pc["id"]:
                    pc = None
                    out["pre_consent_note"] = ("the onboarding of this model already started "
                                               "— its download question asks you")
                else:
                    req["pre_consent"] = pc
            if qrec is not None:
                b = with_choice(_loads(req.get("budget"), {}) or {}, qrec)
                db.execute("UPDATE model_onboarding_requests SET quality = ?, budget = ? "
                           "WHERE id = ? AND status = 'queued' AND task_id IS NULL",
                           (json.dumps(qrec, sort_keys=True), json.dumps(b), req["id"]))
                r = db.fetchone("SELECT quality FROM model_onboarding_requests "
                                "WHERE id = ?", (req["id"],))
                if r and _loads(r["quality"], None) == qrec:
                    req["quality"] = qrec
                else:
                    qrec = None
        req["licence_evidence"] = licence_evidence.evidence_for(db, request_ids=[req["id"]])
        out["request"] = req
        out["licence_acceptance"] = ev
        if download_allowed_gb is not None:
            out["pre_consent"] = pc
        if quality is not None:
            out["quality"] = qrec
    elif decision == "dismiss":
        from .discoveries import set_status

        set_status(catalog_id, "dismissed")
    db.execute("INSERT INTO model_discovery_decisions (catalog_id, decision, triggers, "
               "request_id) VALUES (?, ?, ?, ?)",
               (catalog_id, decision, json.dumps([t["id"] for t in trig]),
                (req or {}).get("id")))
    return out


def _new_request_id() -> str:
    return f"onb-{uuid.uuid4().hex[:12]}"


def _with_evidence(pc: dict, request_id: str, acceptance: dict) -> dict:
    """The permission with the licence evidence of the tick it was given
    with (``record_acceptance``'s documents, no text) and its request."""
    keep = ("acceptance_id", "catalog_id", "role", "accepted_by", "accepted_at",
            "snapshot_url", "snapshot_sha256", "fetch_error")
    return {**pc, "request_id": request_id,
            "licence_evidence": [{k: d.get(k) for k in keep}
                                 for d in acceptance.get("documents") or []]}


def with_choice(b: dict, quality: Optional[dict]) -> dict:
    """The request's budget once the owner chose a quality on Try: what
    downloads is the chosen files (``quality.size_gb``, decimal GB), not the
    sum of every file in the release (MEASURED onb-07f291f0cbeb: 14.04 GB
    shown, one 6.94 GB file chosen and pulled). The release's own figure
    stays as ``release_gb``. No choice, or one without a size: unchanged."""
    gb = (quality or {}).get("size_gb")
    try:
        gb = round(float(gb), 2) if gb else None
    except (TypeError, ValueError):
        gb = None
    if not gb:
        return b
    minutes = round(bytes_of(gb) / MB / ASSUMED_DOWNLOAD_MB_S / 60, 1)
    return {**b, "release_gb": b.get("download_gb"), "download_gb": gb,
            "disk_gb": round(gb * 1.1, 2), GB_UNIT: DECIMAL, "est_download_minutes": minutes,
            "basis": f"the files chosen on Try ({quality.get('label') or quality.get('choice')})"
                     f"; time assumes {ASSUMED_DOWNLOAD_MB_S:.0f} MB/s"}


def _create_request(db, row: dict, trig: list[dict], lic: dict, *,
                    covered: Optional[dict], mode: Optional[str] = None,
                    rid: Optional[str] = None, pre_consent: Optional[dict] = None,
                    quality: Optional[dict] = None) -> dict:
    from . import modes as M

    if covered is None:
        try:
            from .installed_modes import covered_modes

            covered = covered_modes()
        except Exception:  # noqa: BLE001
            covered = {}
    modes = M.ordered([m for m in _loads(row.get("modes"), []) or [] if m in M.MODES])
    target = _new_target(mode) if mode else _target(modes, trig, covered)
    try:
        from .fitting import best_fits

        best = best_fits([row["catalog_id"]], subject_kind="release").get(row["catalog_id"])
    except Exception:  # noqa: BLE001
        best = None
    chains = [c.get("label") for c in (_loads(row.get("chains"), []) or [])
              if c.get("new")][:5]
    rid = rid or _new_request_id()
    fit = {"placement": (best or {}).get("mode"), "gpu": (best or {}).get("gpu"),
           "speed": (best or {}).get("speed_class"),
           "est_vram_gb": (best or {}).get("est_vram_gb"),
           "quant": next((t.get("quant") for t in trig if t["id"] == "T5"), None)}
    db.execute(
        "INSERT INTO model_onboarding_requests (id, catalog_id, display_name, modes, "
        "target_module, target_kind, target_label, chains, licence, fit, budget, "
        "triggers, pre_consent, quality, isolation, status) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued')",
        (rid, row["catalog_id"], row.get("display_name"), json.dumps(modes),
         target["module"], target["kind"], target["label"], json.dumps(chains),
         json.dumps(lic), json.dumps(fit),
         json.dumps(with_choice(budget(row, manifest=_manifest_sizes(db, [row["catalog_id"]]).get(
             row["catalog_id"]), best=best, quant=fit["quant"]), quality)),
         json.dumps([t["id"] for t in trig]),
         json.dumps(pre_consent, sort_keys=True) if pre_consent else None,
         json.dumps(quality, sort_keys=True) if quality else None,
         _made_inside()))
    _wake_consumer(rid)
    return _request_shape(dict(db.fetchone(
        "SELECT * FROM model_onboarding_requests WHERE id = ?", (rid,))), db)


def _made_inside() -> Optional[str]:
    """The isolation a Try is made inside (okuro.extensions.isolation), or None.
    Recorded on the request: its run happens inside that isolation or not at
    all (onboarding.consume_once — it waits, never runs outside)."""
    from okuro.extensions.isolation import current

    iso = current()
    return iso.name if iso is not None else None


def _wake_consumer(rid: str) -> None:
    """A queued row exists: start it now, not on the consumer's next poll."""
    from .onboarding import notify_request_created

    notify_request_created(rid)


#: Columns a "Start again" copies from the closed request — everything that
#: describes WHAT to onboard. Run bookkeeping (status, task_id, outcome,
#: started/finished) starts empty, so the consumer treats it as a new request.
_START_AGAIN_COLUMNS = ("catalog_id", "display_name", "modes", "target_module",
                        "target_kind", "target_label", "chains", "licence", "fit",
                        "budget", "triggers", "quality")


def start_again(request_id: str, *, db=None, accept_licence: bool = False,
                accepted_by: str = "unknown caller",
                fetch_licence: Optional[Callable[[str], dict]] = None) -> dict:
    """A NEW queued request from a closed one's data (F3, owner 2026-10-04).

    A cancelled onboarding task is never revived — the task stays the record
    of the run that was stopped. This is the fresh start the task page offers
    instead: same model, modes, target, licence answer and budget; a new id, so
    the O8 consumer starts a new planned onboarding task for it. Logged as a
    ``try`` decision so For you shows the row as queued again, exactly as a
    second Try would (``_decisions``).

    Like a Try, a start needs the owner's "I have checked the licence
    myself" (``accept_licence``; owner decision 776c7b47 — every start on
    record): the new request gets the licence as read NOW and its own
    evidence row (``licence_evidence.record_acceptance``).

    Returns ``{ok, request, from_request, reused}``. ``reused`` is True when
    the model already has an open request — that one is returned, never a
    second (nothing starts, so nothing is recorded). Raises KeyError (unknown
    id), ValueError (the request is still open, or it ended with the model
    live — nothing to start again) and :class:`LicenceNotAccepted` (no
    ``accept_licence``, or a licence that does not cover this territory).
    """
    if db is None:
        from okuro.db import get_db

        db = get_db()
    r = db.fetchone("SELECT * FROM model_onboarding_requests WHERE id = ?", (request_id,))
    if r is None:
        raise KeyError(request_id)
    old = dict(r)
    if old.get("status") not in _CLOSED_REQUEST:
        raise ValueError(f"request {request_id} is still {old.get('status')} — "
                         "there is nothing to start again")
    if old.get("outcome") == "live":
        raise ValueError(f"request {request_id} already made the model live")
    row, view = _start_again_licence(db, old)
    if view["state"] == "not_here" or not accept_licence:
        raise LicenceNotAccepted({**view, "accepted": bool(accept_licence)})
    out: dict = {"ok": True, "from_request": request_id, "reused": False}
    current = _open_request(db, old["catalog_id"])
    if current is not None:
        out.update(request=current, reused=True)
        return out
    rid = f"onb-{uuid.uuid4().hex[:12]}"
    cols = ", ".join(_START_AGAIN_COLUMNS)
    marks = ", ".join("?" for _ in _START_AGAIN_COLUMNS)
    data = {**old, "licence": json.dumps({**view, "accepted": True})}
    # a Try made inside an isolation stays one, wherever it is started again
    isolation = _made_inside() or old.get("isolation")
    db.execute(
        f"INSERT INTO model_onboarding_requests (id, {cols}, isolation, status, note) "
        f"VALUES (?, {marks}, ?, 'queued', ?)",
        (rid, *(data.get(c) for c in _START_AGAIN_COLUMNS), isolation,
         f"started again from {request_id}"))
    from . import licence_evidence

    out["licence_acceptance"] = licence_evidence.record_acceptance(
        db, row, accepted_by=accepted_by, request_id=rid, licence=view, fetch=fetch_licence)
    db.execute("INSERT INTO model_discovery_decisions (catalog_id, decision, triggers, "
               "request_id) VALUES (?, 'try', ?, ?)",
               (old["catalog_id"], old.get("triggers") or "[]", rid))
    _wake_consumer(rid)
    out["request"] = _request_shape(dict(db.fetchone(
        "SELECT * FROM model_onboarding_requests WHERE id = ?", (rid,))), db)
    return out


def _start_again_licence(db, old: dict) -> tuple[dict, dict]:
    """The licence of a request's model as read NOW: its discovery row when
    it still exists, else the licence the old request stored."""
    from . import licence_evidence

    r = db.fetchone("SELECT * FROM model_discoveries WHERE catalog_id = ?",
                    (old["catalog_id"],))
    if r is not None:
        row = dict(r)
    else:
        stored = _loads(old.get("licence"), {}) or {}
        row = {"catalog_id": old["catalog_id"], "display_name": old.get("display_name"),
               "licence_state": stored.get("state"), "licence_reason": stored.get("reason")}
    view = licence_evidence.view(
        row, state=row.get("licence_state") or "unknown", reason=row.get("licence_reason"),
        base_ids=licence_evidence.base_licence_ids(db, [row.get("base_model")]))
    return row, view


def requeue_in_isolation(status: str, isolation: str, *, db=None) -> list[str]:
    """Requests parked by hand under ``status`` (no task yet) go back to the
    queue, recorded as made inside ``isolation`` — they then run inside it or
    wait (onboarding.consume_once). A one-off backfill for Tries made inside an
    isolation before requests recorded it. Returns the ids."""
    if db is None:
        from okuro.db import get_db

        db = get_db()
    ids = [r["id"] for r in db.fetchall(
        "SELECT id FROM model_onboarding_requests WHERE status = ? AND task_id IS NULL",
        (str(status),))]
    for rid in ids:
        db.execute("UPDATE model_onboarding_requests SET status = 'queued', isolation = ? "
                   "WHERE id = ? AND status = ?", (str(isolation), rid, str(status)))
    return ids


def list_requests(*, db=None, status: Optional[str] = None, limit: int = 50) -> list[dict]:
    if db is None:
        from okuro.db import get_db

        db = get_db()
    sql = "SELECT * FROM model_onboarding_requests"
    params: tuple = ()
    if status:
        sql += " WHERE status = ?"
        params = (status,)
    sql += " ORDER BY created_at DESC LIMIT ?"
    try:
        rows = db.fetchall(sql, (*params, int(limit)))
    except Exception:  # noqa: BLE001 — table predates 179
        return []
    return [_request_shape(dict(r), db) for r in rows]


__all__ = [
    "TRIGGERS", "TRIGGER_ORDER", "KNOWN_UPGRADES", "FRESH_DAYS", "USED_DAYS",
    "Context", "ability_used", "fits_here", "helps", "upgrade_candidates",
    "upgrade_verdicts", "judge", "channel_of", "notice_text", "judge_discoveries",
    "dispatch_notices", "digest_lines", "brief_lines", "mark_briefed", "for_you",
    "decide", "list_requests", "start_again", "LicenceNotAccepted", "DECISIONS", "PLAIN_BANNED",
    "jargon_in", "plain_reasons", "headline", "budget", "SET_ASIDE", "INCLUDES",
    "t3_trust", "trusted_publishers", "publisher_of", "rank_key", "new_mode_candidates",
    "BEST_PER_MODE",
]
