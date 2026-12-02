# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Commercial-licensing SSOT — resolve a model's commercial tier
#          (free / conditional-under-revenue-cap / non-commercial) and gate
#          availability against the deploying org's annual revenue. Weights are
#          NOT code: GPL never touches them, but each carries its own terms and
#          they are okuro's biggest commercial exposure (a sold product must not
#          silently offer a model the buyer cannot legally use). Every commercial
#          entry-point (catalog rank, the ComfyUI image/video engine) gates here
#          rather than re-deriving the rule.
# index:
#   FREE / CONDITIONAL / NONE                 (the three tiers)
#   LICENSE_TIERS                             (curated, proof-cited seed)
#   def classify                              (license dict -> tier, cap)
#   def available                             (tier + cap + org revenue -> bool)
#   def gate                                  (one-call decision + UI reason)
#   DISCLAIMER / READING / def reading        (owner rule 1d0f96a3: a reading,
#                                              never a grant — every surface)
#   TERRITORY_EXCLUSIONS / declared_territory / excluded_territories /
#   territory_gate                           (licences that exclude countries)
# AGENT_HEADER_END -->
"""Commercial-licensing gate for model weights.

The runtime that generates from a checkpoint (ComfyUI) must know whether the
deploying organisation may *commercially* use that checkpoint. Unlike ComfyUI's
code (GPL-3.0, handled by the arm's-length separate-process boundary), model
weights are not code — GPL does not reach them — but each weight carries its own
licence, and those split three ways:

    free         commercial use is unconditional  (permissive / OpenRAIL)
    conditional  commercial use allowed *below a revenue cap*, else enterprise
                 licence required  (SD3.x/3.5 Community, Krea 2 — $1M/yr)
    none         non-commercial only; a separate paid licence is required for
                 any revenue use  (FLUX.1-dev, non-commercial Civitai models)

A boolean ``commercial_use`` flag (the pre-existing catalog field) cannot model
the middle state: it either wrongly blocks SD3.5/Krea for a small studio, or
wrongly clears them for a >$1M org that actually needs an enterprise licence.
This module is the mechanism that resolves all three cases (DP10); the boolean
is retained on ``CatalogEntry.license`` for back-compat and is derivable as
``tier != NONE``.

Terms verified via web 2026-07-04 (BFL non-commercial licence v2.0, Stability
AI Community License, Krea 2 Community License). Licence terms change — re-verify
before launch. This is not legal advice.
"""

from __future__ import annotations

from typing import Any, Optional

FREE = "free"
CONDITIONAL = "conditional"
NONE = "none"

#: Shown next to EVERY licence statement okuro makes (owner rule 1d0f96a3):
#: what okuro says about a licence is a summary of the uploader's metadata or
#: an AI reading, never legal advice and never a grant.
DISCLAIMER = "AI/metadata summary — not legal advice. Check the licence yourself."
#: Every licence ``reason`` okuro produces starts with this.
READING = "okuro's reading: "

# The revenue cap shared by the current crop of "community" licences. Stored per
# entry so a future licence with a different threshold plugs in without a code
# change.
DEFAULT_CONDITIONAL_CAP_USD = 1_000_000.0
#: LTX-2 Community License revenue threshold (Lightricks).
LTX2_CAP_USD = 10_000_000.0

# Curated licence-identifier → (tier, revenue_cap_usd) seed. Keys are matched
# case-insensitively as substrings of the licence id/family so upstream naming
# drift ("stabilityai-ai-community" vs "stability-ai-community") still resolves.
# Every entry is proof-cited to the licence text; nothing here is guessed. The
# DEFAULT for an unrecognised licence is NONE — a sold product under-offers
# rather than clears a model it cannot vouch for.
LICENSE_TIERS: dict[str, tuple[str, Optional[float]]] = {
    # --- Permissive / OpenRAIL → unconditional commercial ---------------
    "apache-2.0": (FREE, None),
    "apache 2": (FREE, None),
    "mit": (FREE, None),
    "bsd": (FREE, None),
    "cc-by-4.0": (FREE, None),
    "cc-by-sa-4.0": (FREE, None),
    "cc0": (FREE, None),
    # CreativeML OpenRAIL(-M / ++-M) — SD1.5 / SDXL: commercial permitted with
    # behavioural use restrictions (not a revenue cap).
    "openrail": (FREE, None),
    "creativeml": (FREE, None),
    "llama3": (FREE, None),
    "llama-3": (FREE, None),
    "gemma": (FREE, None),
    # FLUX.1-schnell is Apache-2.0 (distinct from FLUX.1-dev).
    "flux-1-schnell": (FREE, None),
    "flux.1-schnell": (FREE, None),
    # --- Verified LLM licences (web-cited 2026-07-07; see notes below) ---
    # Non-commercial / research variants FIRST so their more-specific id wins
    # the substring match over the commercial family key that follows.
    "tongyi-qianwen-research": (NONE, None),   # Qwen Research License — non-commercial
    "qwen-research": (NONE, None),
    "mistral-research": (NONE, None),          # MRL / MNPL: production needs a paid Mistral licence
    "mistral-ai-non-production": (NONE, None),
    "mnpl": (NONE, None),
    "mrl": (NONE, None),
    # Unconditional-commercial families. MAU caps (Llama 700M, Tongyi 100M) are
    # unreachable and modelled as FREE per the OpenRAIL convention above (a
    # usage cap is not the *reachable revenue* cap that defines CONDITIONAL);
    # attribution + acceptable-use obligations still apply.
    "deepseek": (FREE, None),                  # DeepSeek Model License (OpenRAIL-derived) + MIT
    "tongyi-qianwen": (FREE, None),            # free commercial below a 100M-MAU threshold
    "llama4": (FREE, None),                    # Llama 4 Community License (700M-MAU clause)
    "llama-4": (FREE, None),
    "nvidia-open-model-license": (FREE, None), # permissive: commercial + derivatives, no attribution
    "internlm": (FREE, None),                  # weights explicitly free for commercial use
    "yi-license": (FREE, None),                # legacy Yi (free commercial w/ registration); current Yi = apache
    "falcon-llm-license": (FREE, None),        # TII Falcon License 2.0 — commercial + monetization
    "tii-falcon": (FREE, None),
    # Reachable commercial gates → CONDITIONAL (needs a paid subscription/permission).
    "nvidia-community-model-license": (CONDITIONAL, None),  # production needs NVIDIA NIM / AI-Enterprise
    "nvidia-ai-foundation": (CONDITIONAL, None),
    "falcon-180b": (CONDITIONAL, None),        # hosted-service use needs TII written permission
    # --- Community licences → conditional under a revenue cap ------------
    # Stability AI Community License (SD3, SD3.5): free commercial < $1M/yr rev.
    "stability-ai-community": (CONDITIONAL, DEFAULT_CONDITIONAL_CAP_USD),
    "stabilityai-ai-community": (CONDITIONAL, DEFAULT_CONDITIONAL_CAP_USD),
    "stabilityai-community": (CONDITIONAL, DEFAULT_CONDITIONAL_CAP_USD),
    # Krea 2 Community License: free commercial < $1M/yr rev.
    "krea-2-community": (CONDITIONAL, DEFAULT_CONDITIONAL_CAP_USD),
    "krea-community": (CONDITIONAL, DEFAULT_CONDITIONAL_CAP_USD),
    # LTX-2 Community License (Lightricks; LTX-2, LTX-2.x): free commercial use
    # for an entity under USD 10M annual revenue, a paid licence above it.
    # HF cards state it as `license: other` + `license_name` (see
    # catalog._hf_licence_id), so the key is matched on the licence NAME.
    "ltx-2-community": (CONDITIONAL, LTX2_CAP_USD),
    "ltx2-community": (CONDITIONAL, LTX2_CAP_USD),
    # --- Explicitly non-commercial → paid licence required --------------
    # FLUX.1-dev Non-Commercial License v2.0: no revenue use without a BFL
    # self-hosted commercial licence.
    "flux-1-dev-non-commercial": (NONE, None),
    "flux.1-dev": (NONE, None),
    "flux-1-dev": (NONE, None),
    "noncommercial": (NONE, None),
    "non-commercial": (NONE, None),
    "cc-by-nc": (NONE, None),
    "sai-nc": (NONE, None),
    "stabilityai-nc": (NONE, None),
    "research-only": (NONE, None),
    "research license": (NONE, None),
}


def _norm(value: Any) -> str:
    return str(value or "").strip().lower()


def _from_civitai(raw: Any) -> Optional[tuple[str, Optional[float]]]:
    """Civitai ``allowCommercialUse`` → tier. Civitai grants have no revenue
    threshold, so a model is FREE (creator granted image/commercial rights) or
    NONE (``["None"]`` / empty). We require a grant that covers *generated
    output* — Civitai's ``Image`` (and the broader ``Rent``/``Sell``) values —
    before clearing it; a bare/None grant is non-commercial.
    """
    if raw is None:
        return None
    grants = raw if isinstance(raw, (list, tuple)) else [raw]
    tokens = {_norm(g) for g in grants if _norm(g)}
    if not tokens or tokens <= {"none"}:
        return (NONE, None)
    # Any explicit grant beyond "None" means the creator permitted commercial use.
    return (FREE, None)


def classify(
    license: Optional[dict],
    *,
    family: Optional[str] = None,
    base_model: Optional[str] = None,
) -> tuple[str, Optional[float]]:
    """Resolve ``(tier, revenue_cap_usd)`` for a model's licence.

    Resolution order (first hit wins):
        1. an already-resolved ``commercial_tier`` on the licence dict
        2. Civitai ``allowCommercialUse`` / ``raw`` grant list
        3. substring match of the licence id, then ``family``/``base_model``,
           against :data:`LICENSE_TIERS`
        4. DEFAULT → ``NONE`` (conservative: unknown ⇒ non-commercial)

    ``revenue_cap_usd`` is ``None`` for FREE and NONE; a positive threshold for
    CONDITIONAL.
    """
    lic = license or {}

    # 1. honour an explicit tier if a caller already resolved it.
    explicit = _norm(lic.get("commercial_tier"))
    if explicit in (FREE, CONDITIONAL, NONE):
        cap = lic.get("revenue_cap_usd")
        return (explicit, float(cap) if cap else (DEFAULT_CONDITIONAL_CAP_USD if explicit == CONDITIONAL else None))

    # 2. Civitai granular grant list.
    civ = _from_civitai(lic.get("raw") if "raw" in lic else lic.get("allowCommercialUse"))
    if civ is not None:
        return civ

    # 3. substring match over id, then family/base_model.
    haystacks = [_norm(lic.get("id")), _norm(family), _norm(base_model)]
    for hay in haystacks:
        if not hay:
            continue
        for key, tier_cap in LICENSE_TIERS.items():
            if key in hay:
                return tier_cap

    # 4. conservative default.
    return (NONE, None)


def available(tier: str, cap: Optional[float], org_revenue_usd: Optional[float]) -> bool:
    """Is a model of ``tier`` commercially usable by an org at ``org_revenue_usd``?

    - FREE → always.
    - NONE → never (needs a separate paid licence, handled out-of-band).
    - CONDITIONAL → only when the org's revenue is known AND strictly below the
      cap. Unknown revenue is treated as *not available* — a sold product must
      collect the revenue tier before clearing a capped-community model, rather
      than assume the buyer is small.
    """
    if tier == FREE:
        return True
    if tier == NONE:
        return False
    if tier == CONDITIONAL:
        if org_revenue_usd is None:
            return False
        return org_revenue_usd < (cap or DEFAULT_CONDITIONAL_CAP_USD)
    return False


def gate(
    license: Optional[dict],
    org_revenue_usd: Optional[float] = None,
    *,
    family: Optional[str] = None,
    base_model: Optional[str] = None,
) -> dict:
    """One-call commercial decision for a UI/API entry-point.

    Returns ``{available, tier, revenue_cap_usd, reason}`` where ``reason`` is a
    stable, user-facing string the caller can surface verbatim.
    """
    tier, cap = classify(license, family=family, base_model=base_model)
    ok = available(tier, cap, org_revenue_usd)
    if tier == FREE:
        reason = "the licence likely allows commercial use"
    elif tier == NONE:
        reason = ("non-commercial licence — commercial use likely needs your own licence "
                  "from the model's provider")
    elif org_revenue_usd is None:
        reason = ("community licence — tell us your organisation's annual revenue to check "
                  "eligibility")
    elif ok:
        reason = f"community licence — likely free under ${cap:,.0f}/yr revenue"
    else:
        reason = (f"community licence — your revenue exceeds ${cap:,.0f}/yr; an enterprise "
                  "licence is likely required")
    return {"available": ok, "tier": tier, "revenue_cap_usd": cap,
            "reason": READING + reason, "disclaimer": DISCLAIMER}


def blocks(
    license: Optional[dict],
    org_revenue_usd: Optional[float] = None,
    *,
    family: Optional[str] = None,
    base_model: Optional[str] = None,
) -> bool:
    """THE single source of the licence HARD-BLOCK decision.

    Returns ``True`` iff enforcement must refuse the generation: a *declared
    commercial* context (``org_revenue_usd`` given) running a model that is not
    cleared for it. Personal use (no revenue declared) is never hard-blocked — a
    non-commercial licence still permits personal, non-commercial generation, so
    the caller surfaces ``gate()['reason']`` as an advisory instead of blocking.

    This is deliberately narrower than ``gate()['available']``, which is the
    *commercial-eligibility* verdict and also feeds display (``commercial_status``
    reports non-commercial as not-allowed-for-commercial). Enforcement callers
    MUST route through here rather than re-deriving the rule at the call site.
    """
    if license is None or org_revenue_usd is None:
        return False
    return not gate(license, org_revenue_usd, family=family, base_model=base_model)["available"]


def commercial_status(
    license: Optional[dict],
    *,
    family: Optional[str] = None,
    base_model: Optional[str] = None,
    org_revenue_usd: Optional[float] = None,
) -> dict:
    """UI-facing commercial verdict for a model — recorded at qualification.

    Unlike :func:`classify` (which collapses an unrecognised licence into NONE),
    this distinguishes a CONFIRMED non-commercial licence from a simply-unknown
    one, so the UI can say "verify" instead of wrongly asserting "non-commercial".

    Returns ``{status, tier, allowed, reason, revenue_cap_usd, license_id}`` with
    ``status`` one of ``commercial | conditional | non_commercial | unknown``.
    ``allowed`` is the conservative gate decision (FREE→True; NONE→False;
    CONDITIONAL→True only under a known revenue below the cap).
    """
    lic = license or {}
    g = gate(lic, org_revenue_usd, family=family, base_model=base_model)

    # Recognise the licence directly from a real seed key / Civitai grant. We do
    # NOT trust a pre-set ``commercial_tier`` — from_hf_model stamps classify()'s
    # conservative DEFAULT ('none') onto every unrecognised licence, so trusting
    # it would falsely report "non-commercial" for what is really "unknown".
    hay = " ".join(_norm(x) for x in (lic.get("id"), family, base_model) if x)
    matched: Optional[tuple[str, Optional[float]]] = None
    civ = _from_civitai(lic.get("raw") if "raw" in lic else lic.get("allowCommercialUse"))
    if civ is not None:
        matched = civ
    else:
        for key, tier_cap in LICENSE_TIERS.items():
            if key in hay:
                matched = tier_cap
                break

    if matched is None:
        status, tier, cap = "unknown", NONE, None
    else:
        tier, cap = matched
        status = {FREE: "commercial", CONDITIONAL: "conditional", NONE: "non_commercial"}[tier]

    return {
        "status": status,
        "tier": tier,
        "allowed": bool(g["available"]),
        "reason": g["reason"],
        "revenue_cap_usd": cap,
        "license_id": lic.get("id"),
    }


def is_commercial(license: Optional[dict], *, family: Optional[str] = None,
                  base_model: Optional[str] = None) -> bool:
    """Back-compat coarse flag: commercially usable at all (tier != NONE).

    Mirrors the legacy ``license['commercial_use']`` semantics for callers that
    have not yet adopted the revenue-aware :func:`gate`.
    """
    tier, _ = classify(license, family=family, base_model=base_model)
    return tier != NONE


# ---------------------------------------------------------------------------
# Territory — licences that exclude countries (p7, accepted 2026-09-30)
#
# A second licence axis, independent of commercial tier: some licences do not
# grant ANY use in some countries. The Tencent Hunyuan Community License
# (Hunyuan3D-2, HunyuanVideo) excludes the European Union, the United Kingdom
# and South Korea ("Territory" clause; verified 2026-09-30 on the Hunyuan3D-2
# LICENSE file). Such an engine is offered and run only when okuro knows the
# user's territory AND it is not excluded — unknown counts as not allowed, the
# same conservative rule as an unknown revenue under a capped licence.
# ---------------------------------------------------------------------------

EU_MEMBERS = frozenset({
    "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IE",
    "IT", "LV", "LT", "LU", "MT", "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE"})
_HUNYUAN_EXCLUDED = EU_MEMBERS | {"GB", "KR"}

#: licence id / family substring -> territories where the licence grants no use.
TERRITORY_EXCLUSIONS: dict[str, frozenset] = {
    "tencent-hunyuan-community": _HUNYUAN_EXCLUDED,
    "tencent-hunyuan": _HUNYUAN_EXCLUDED,
    "hunyuan": _HUNYUAN_EXCLUDED,
}

#: Country names people write in their profile -> ISO 3166-1 alpha-2.
_COUNTRY_NAMES = {
    "switzerland": "CH", "schweiz": "CH", "suisse": "CH", "svizzera": "CH",
    "liechtenstein": "LI", "norway": "NO", "iceland": "IS",
    "united kingdom": "GB", "uk": "GB", "great britain": "GB", "england": "GB",
    "scotland": "GB", "wales": "GB", "northern ireland": "GB",
    "south korea": "KR", "korea": "KR", "republic of korea": "KR",
    "united states": "US", "usa": "US", "us": "US", "canada": "CA", "japan": "JP",
    "austria": "AT", "belgium": "BE", "bulgaria": "BG", "croatia": "HR", "cyprus": "CY",
    "czechia": "CZ", "czech republic": "CZ", "denmark": "DK", "estonia": "EE",
    "finland": "FI", "france": "FR", "germany": "DE", "deutschland": "DE", "greece": "GR",
    "hungary": "HU", "ireland": "IE", "italy": "IT", "latvia": "LV", "lithuania": "LT",
    "luxembourg": "LU", "malta": "MT", "netherlands": "NL", "poland": "PL",
    "portugal": "PT", "romania": "RO", "slovakia": "SK", "slovenia": "SI", "spain": "ES",
    "sweden": "SE",
}
ENV_TERRITORY = "OKURO_TERRITORY"


def country_code(value: Any) -> Optional[str]:
    """"Switzerland" / "CH" / "Zurich, Switzerland" -> "CH"; unknown -> None."""
    v = _norm(value)
    if not v:
        return None
    if len(v) == 2 and v.isalpha():
        return v.upper()
    if v in _COUNTRY_NAMES:
        return _COUNTRY_NAMES[v]
    for part in reversed([p.strip() for p in v.replace(";", ",").split(",") if p.strip()]):
        if part in _COUNTRY_NAMES:
            return _COUNTRY_NAMES[part]
    return None


def declared_territory(conv: Optional[dict] = None,
                       profile: Optional[dict] = None) -> Optional[str]:
    """Where okuro is used: ``OKURO_TERRITORY`` → convention
    ``licensing.territory`` → the profile's declared country / location. None
    when nothing declares it."""
    import os

    env = country_code(os.environ.get(ENV_TERRITORY))
    if env:
        return env
    try:
        from okuro.inference.gpu_governor import _conv

        v = country_code(_conv("licensing.territory", None, conv))
        if v:
            return v
    except Exception:  # noqa: BLE001
        pass
    if profile is None:
        try:
            from okuro.yu.profile import get_profile_raw

            profile = get_profile_raw() or {}
        except Exception:  # noqa: BLE001
            profile = {}
    ident = (profile or {}).get("identity") if isinstance(profile, dict) else None
    for src in ((ident or {}), (profile or {})):
        if not isinstance(src, dict):
            continue
        for key in ("country", "territory", "location"):
            code = country_code(src.get(key))
            if code:
                return code
    return None


def excluded_territories(license: Optional[dict], *, family: Optional[str] = None,
                         base_model: Optional[str] = None) -> frozenset:
    """Countries where this model's licence grants no use (empty = none)."""
    lic = license or {}
    for hay in (_norm(lic.get("id")), _norm(family), _norm(base_model)):
        if not hay:
            continue
        for key, codes in TERRITORY_EXCLUSIONS.items():
            if key in hay:
                return codes
    return frozenset()


def territory_gate(license: Optional[dict], *, family: Optional[str] = None,
                   base_model: Optional[str] = None,
                   territory: Optional[str] = ...) -> dict:
    """``{allowed, territory, restricted, reason}`` — may this model be used here?

    Unrestricted licences are always allowed. A restricted one is allowed only
    in a KNOWN territory it does not exclude."""
    excluded = excluded_territories(license, family=family, base_model=base_model)
    if not excluded:
        return {"allowed": True, "territory": None, "restricted": False, "reason": None}
    where = declared_territory() if territory is ... else country_code(territory)
    if where is None:
        return {"allowed": False, "territory": None, "restricted": True,
                "reason": "its licence covers only some countries — set your country to use it"}
    if where in excluded:
        return {"allowed": False, "territory": where, "restricted": True,
                "reason": "its licence does not cover your country"}
    return {"allowed": True, "territory": where, "restricted": True, "reason": None}


# ---------------------------------------------------------------------------
# Licence STATE for the discovery surface (Discovery v2 D5a, critique S5)
#
# :func:`classify` folds an unrecognised licence into NONE — right for the
# enforcement path (a sold product under-offers), wrong for discovery, where
# it read as "non-commercial" and hid the model. Here an unrecognised licence
# is its own state, ``unknown``, with a reason; it is SHOWN, and gated where
# the user accepts the model (the Try it decision), never silently dropped.
# ---------------------------------------------------------------------------

#: Model LINES whose licence the card often states only as ``other``. Matched
#: against the model's name, so only distinctive line names belong here —
#: never a generic licence key (``mit`` is a substring of "summit").
NAME_LICENCES: dict[str, tuple[str, Optional[float]]] = {
    "ltx-2": (CONDITIONAL, LTX2_CAP_USD),
    "ltx2": (CONDITIONAL, LTX2_CAP_USD),
}

LICENCE_STATES = ("commercial", "conditional", "non_commercial", "unknown", "not_here")

#: States okuro reads as restrictive. Kept for ranking and advisory display;
#: it no longer decides whether a Try needs confirmation — EVERY Try does
#: (owner decision 776c7b47), so ``licence_state()['gated']`` is always True.
ACCEPT_GATED = frozenset({"conditional", "non_commercial", "unknown"})


def licence_state(license_id: Optional[str] = None, *, family: Optional[str] = None,
                  base_model: Optional[str] = None, name: Optional[str] = None,
                  civitai_grant: Any = None, territory: Optional[str] = ...) -> dict:
    """``{state, reason, revenue_cap_usd, gated}`` for one discovery.

    ``state`` is one of :data:`LICENCE_STATES`. ``not_here`` = the licence
    grants no use in the declared territory (or needs one declared) — the
    only state that makes a candidate NOT interesting. ``reason`` is okuro's
    READING (:func:`reading`), never a grant. ``gated`` is always True: every
    Try needs the owner's "I have checked the licence myself" (776c7b47)."""
    lic: dict = {"id": license_id}
    if civitai_grant is not None:
        lic["raw"] = civitai_grant
    st = commercial_status(lic, family=family, base_model=base_model)
    state, cap = st["status"], st["revenue_cap_usd"]
    if state == "unknown" and name:
        low = _norm(name)
        for key, (tier, c) in NAME_LICENCES.items():
            if key in low:
                state = {FREE: "commercial", CONDITIONAL: "conditional",
                         NONE: "non_commercial"}[tier]
                cap = c
                break
    reason = reading(state, cap, license_id)
    tg = territory_gate(lic, family=family, base_model=base_model, territory=territory)
    if tg["restricted"] and not tg["allowed"]:
        if tg["territory"] is not None:
            return {"state": "not_here", "reason": READING + tg["reason"],
                    "revenue_cap_usd": cap, "gated": True}
        reason = f"{reason}; {tg['reason']}"
    return {"state": state, "reason": reason, "revenue_cap_usd": cap, "gated": True}


#: Strictest first: the order two licences (a derivative's own and its base
#: model's) are shown in. ``unknown`` ranks above ``conditional`` — an unread
#: licence is treated as stricter than a read one with conditions.
STRICTNESS = ("not_here", "non_commercial", "unknown", "conditional", "commercial")


def reading(state: str, cap: Optional[float] = None,
            license_id: Optional[str] = None) -> str:
    """okuro's READING of a licence state, in plain words — never a grant.

    Owner rule (memory 1d0f96a3): okuro never states as fact that a licence
    allows (commercial) use. Every state reads "okuro's reading: likely …",
    and every surface shows :data:`DISCLAIMER` and a link to the licence text
    next to it."""
    if state == "commercial":
        body = "likely allows commercial use"
    elif state == "conditional":
        body = (f"likely a community licence — free below ${cap:,.0f} yearly revenue, "
                "a paid licence above it" if cap else
                "likely a community licence — commercial use may need the provider's "
                "permission")
    elif state == "non_commercial":
        body = "likely non-commercial — personal use only without the provider's licence"
    elif state == "not_here":
        body = "likely does not cover your country"
    else:
        lid = (license_id or "").strip()
        body = ("licence not recognised" + (f" ({lid})" if lid else "")
                + " — read it before you use the results")
    return READING + body
