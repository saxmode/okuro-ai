# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro·prism compiler STAGE 2 (profile) — resolve 1-n named recipients to
#   a single AudienceProfile. Source order: an exact person id -> a target group ->
#   a person by name (ambiguous refuses) -> optional web hook -> role archetype.
#   The reader is read ONLY through the people v2 seam (reader_ops.deck_reader):
#   words for the model, numbers for engine B's own knobs, never for a model.
#   PERSON×BRAND DISAMBIGUATION (canonical brand model): a recipient with roles at
#   >1 brand and no brand pin returns needs_disambiguation — never a silent pick.
# index: profile | NeedsDisambiguation | READER_SOURCE | _resolve_recipient |
#   _active_brands | _v1_confidence | _group_recipient | _blend
# AGENT_HEADER_END -->
"""Stage 2 — profile: recipients -> AudienceProfile.

The deck's brand is NOT necessarily a recipient's lens brand (canonical model
§5): a deck styled for one brand may be read by someone whose primary hat is another.
So brand resolution is per-recipient and, when a recipient wears several hats,
AMBIGUOUS — and ambiguity is surfaced, never guessed. ``brand_pins`` lets a
re-run supply the human's choice (``{recipient_name: brand_slug}``).

THE READER COMES FROM PROFILE v2 ONLY (owner decisions 2026-11-21). One seam
call, ``peer.profile_v2.reader_ops.deck_reader``, gives the WORDS (registry
instruction text, the only thing about the reader a prompt carries:
``Recipient.guidance``) and the NUMBERS (v2 values after the render hold-out).
The numbers set engine B's own knobs — module policy, audience kind, jargon,
depth ceiling, entry rung — on the v1 axis names those knobs speak
(``registry.to_v1``), and are never sent to a model. A reader with no v2 value
is neutral; the safety-constraint gate runs inside the seam (fail closed).

Module preferences reuse ``prism.audience`` (DP10 — one systematic policy, not
per-person special cases). A composite of several recipients is merged by THE
group policy (``prism.audience.aggregate_members``, D-PM1) and every knob is
read off the merged vector; a value one reader marked ``required`` never
floors, and a conflict it causes is surfaced as ``usage_conflicts``. Profile v2
has no per-value usage, so a reader read through the seam marks nothing
``required`` (``value_usage = {}``).
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable, Optional

from okuro.prism.compiler.ir import AudienceProfile, Recipient

logger = logging.getLogger(__name__)

_JARGON_RANK = {"layman": 0, "low": 0, "business": 1, "medium": 1, "expert": 2, "high": 2}

# Depth ceiling per audience kind, on the L1..L4 rung scale (prism.rungs).
# The legacy map capped at 3 on an implicit 1..3 scale, so a technical
# audience could never reach L4 (full doc) through this path — the deepest
# level the deck can render was unreachable for the readers most likely to
# want it. Relative order is preserved; only the ceiling moves.
_ARCHETYPE_DEPTH = {"technical": 4, "board": 2, "exec": 2, "general": 3}
_ARCHETYPE_DEPTH_LEGACY = {"technical": 3, "board": 1, "exec": 1, "general": 2}

# The surface name the seam's constraint gate refuses under. The gate itself —
# and the constraint kinds it can honour — is reader_ops' (cognitive_profile.
# RENDER_GATES lists "prism" against it): this module no longer reads a
# profile, so it holds no SUPPORTED_CONSTRAINTS of its own.
SURFACE = "prism engine B"

#: Where engine B's reader comes from. The workflow's recipient cache keys on
#: it (workflow/run.py, critique B5): a brief cached from the v1 projection
#: before the switch must never be reused as if v2 had shaped it.
READER_SOURCE = "people-v2:reader_ops.deck_reader"


class NeedsDisambiguation(Exception):
    """Raised when >=1 recipient's brand context is ambiguous and unpinned."""

    def __init__(self, options: list[dict[str, Any]]):
        self.options = options
        super().__init__(
            "recipient brand context is ambiguous; pin a brand per recipient: "
            + "; ".join(f"{o['recipient']} -> one of {[b['brand'] for b in o['brands']]}"
                        for o in options)
        )


def _slug(name: str) -> str:
    return "".join(ch.lower() if ch.isalnum() else "-" for ch in (name or "")).strip("-")


def _active_brands(person_id: str) -> list[dict[str, str]]:
    """Active affiliations for a person as [{brand, company, role}] (brand=slug),
    in the people seam's one hat order (relations.HAT_ORDER): the first is the
    current hat (review m-3)."""
    from okuro.db import get_db
    from okuro.peer.relations import hat_refs

    db = get_db()
    rows = [{"role": h["role"], "company": h["company_name"]}
            for h in hat_refs(db, person_id)
            if h["status"] == "active" and h["company_id"] and h["company_name"]]
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for r in rows:
        brand = _slug(r["company"])
        if brand in seen:
            continue
        seen.add(brand)
        out.append({"brand": brand, "company": r["company"], "role": r["role"] or ""})
    return out


def _v1_confidence(values: dict[str, Any], confidence: dict[str, Any]) -> dict[str, float]:
    """``slider_confidence`` for engine B's vector: each v1 axis rated with the
    confidence of the v2 row its value came from (critique Q2), so
    resolve_entry_rung still counts a depth only once it is observed. The
    vector itself is ``registry.to_v1(values)``. Both drive code only — no
    model receives them."""
    from okuro.peer.profile_v2.registry import SLIDER_BY_KEY

    return {o.axis_id: float(c) for key, c in confidence.items()
            if key in values and key in SLIDER_BY_KEY
            and isinstance(c, (int, float)) and not isinstance(c, bool)
            for o in SLIDER_BY_KEY[key].v1_origin}


def _resolve_recipient(
    name: str,
    *,
    brand_pin: str = "",
    web_fn: Optional[Callable[[str], dict[str, Any]]] = None,
) -> tuple[Optional[Recipient], Optional[dict[str, Any]]]:
    """Resolve one recipient. Returns (Recipient, None) on success, or
    (None, disambig-option) when the person's brand context is ambiguous.

    ORDER (critique B3): an exact person id, then a target group (exact id or
    name), then a person by display name or fragment. A reference matching
    more than one person refuses (ReaderRefused, one of reader_ops.REFUSALS)
    — but only once no group answers to it, so a group whose name is also a
    fragment of two people's names still resolves to the group.
    """
    from okuro.peer.cognitive_profile import profile_stamp
    from okuro.peer.profile_v2.reader_ops import ReaderRefused, deck_reader, resolve_person
    from okuro.peer.profile_v2.registry import to_v1
    from okuro.prism.audience import resolve_entry_rung

    ref = (name or "").strip()
    refused: Optional[ReaderRefused] = None
    try:
        pid = resolve_person(ref, surface=SURFACE)
    except ReaderRefused as exc:
        pid, refused = None, exc
    if pid != ref:
        group = _target_group(ref)
        if group is not None:
            return _group_recipient(group), None
        if refused is not None:
            raise refused
    if pid:
        # The seam's constraint gate runs here, before any brand question: a
        # reader who will be refused is not asked which hat they wear.
        reader = deck_reader(pid, surface=SURFACE)
        brands = _active_brands(pid)
        # No active hat: the person's `organization` column stands in only when
        # it names a known company exactly (the seam's `company`). It is
        # owner-level free text, and persons.role is persona prose — neither
        # reaches the deck (G1, D-B1-3).
        if not brands and reader["company"]:
            brands = [{"brand": _slug(reader["company"]), "company": reader["company"],
                       "role": ""}]

        if len(brands) > 1 and not brand_pin:
            return None, {"recipient": reader["name"], "person_id": pid, "brands": brands}

        chosen = None
        if brand_pin:
            chosen = next((b for b in brands if b["brand"] == _slug(brand_pin)), None)
        if chosen is None:
            chosen = brands[0] if brands else {"brand": "", "company": "", "role": ""}

        # The numbers, on the v1 axis names engine B's knobs speak.
        sliders = to_v1(reader["values"])
        rated = _v1_confidence(reader["values"], reader["confidence"])
        return Recipient(
            name=reader["name"], person_id=pid, brand=chosen["brand"],
            role=chosen["role"] or "", guidance=reader["words"],
            sliders=sliders, source="people-graph",
            # No v2 per-value usage: nothing is marked `required` (critique Q2).
            value_usage={},
            # No values, no vote: a neutral reader does not pull a group's entry.
            entry_rung=(resolve_entry_rung({"sliders": sliders, "slider_confidence": rated})
                        if sliders else ""),
            # The vector and its ratings (profile_version moves with the values)
            # and the words (profile_hash moves with them too) — critique Q4.
            **profile_stamp({"sliders": sliders, "slider_confidence": rated,
                             "reader_block": reader["words"]}),
        ), None

    # Not in the people graph — optional web hook, then role archetype. No
    # person stands behind these, but a vector still shaped the deck, so the
    # stamp records that vector.
    if web_fn is not None:
        try:
            w = web_fn(name) or {}
            if w:
                web_sliders = w.get("sliders") or {}
                return Recipient(
                    name=name, brand=_slug(w.get("brand", "")), role=w.get("role", ""),
                    sliders=web_sliders, source="web",
                    **profile_stamp({"sliders": web_sliders}),
                ), None
        except Exception as exc:  # web is best-effort; never fatal
            logger.warning("profile: web_fn failed for %s: %s", name, exc)

    sliders = _archetype_sliders(name)
    return Recipient(name=name, role=name, sliders=sliders, source="archetype",
                     **profile_stamp({"sliders": sliders})), None


def _target_group(name: str) -> Optional[dict[str, Any]]:
    from okuro.peer.target_groups import group_by_ref

    try:
        return group_by_ref(name)
    except Exception as exc:  # noqa: BLE001 — an un-migrated store has no groups
        logger.warning("profile: target-group lookup failed for %s: %s", name, exc)
        return None


def _group_recipient(group: dict[str, Any]) -> Recipient:
    """One reader standing for a whole target group.

    TWO MERGE RULES ON ONE DECK, on purpose. The WORDS are the seam's
    (compose.merge_general — General mode, COMPOSE's merge). The NUMBERS are
    merged member by member by THE group policy (aggregate_members, D-PM1) in
    ``_blend``: ``members`` keeps each member's v2 vector, so a group merged
    WITH other readers is merged member by member — never as a pre-merged
    vector, which would hide a bimodal group. Every member's constraints bind
    the group (fail closed, in the seam).

    * members cannot share one text (``escalate``): no words, neutral numbers.
    * no members at all: the template's role prior (its seed, else the
      role_class default) — a template seed, not person data (critique Q3).
    * members without v2 values: neutral, each member casting no vote.
    """
    from okuro.peer.cognitive_profile import profile_stamp
    from okuro.peer.profile_v2.reader_ops import deck_reader
    from okuro.peer.profile_v2.registry import to_v1
    from okuro.prism.audience import aggregate_members, resolve_entry_rung, shallowest_entry

    gid = group["id"]
    reader = deck_reader(group_id=gid, surface=SURFACE)
    members = [{"sliders": to_v1(m["values"]), "value_usage": {},
                "slider_confidence": _v1_confidence(m["values"], m["confidence"])}
               for m in reader["members"]]
    profiled = [m for m in members if m["sliders"]]
    if reader["escalate"]:
        sliders: dict[str, Any] = {}
        lens = "target group whose members cannot share one text — a neutral deck"
    elif not members:
        seed = group.get("seed_sliders")
        sliders = json.loads(seed) if seed else _archetype_sliders(group.get("role_class") or "")
        lens = (f"target group with no profiled members — the "
                f"'{group.get('role_class') or 'default'}' archetype preset")
    else:
        sliders = aggregate_members([m["sliders"] for m in members], None,
                                    [m["slider_confidence"] for m in members])["sliders"]
        lens = f"target group of {len(profiled)} profiled reader(s)"
    return Recipient(
        name=reader["name"] or group.get("name") or gid, role=group.get("role_class") or "",
        lens=lens, guidance=reader["words"], sliders=sliders, source="target-group",
        members=members,
        # Shallowest member wins; a member with no values casts no vote, and a
        # group with no profiled member casts none at all.
        entry_rung=(shallowest_entry([resolve_entry_rung(m) for m in profiled])
                    if profiled else ""),
        **profile_stamp({"sliders": sliders, "members": members,
                         "reader_block": reader["words"]}),
    )


def _archetype_sliders(role_query: str) -> dict[str, int]:
    """Slider vector for a recipient who is not in the people graph.

    This read ``resolve_preset(...)["sliders"]``, and resolve_preset returns
    ``{role_id, label, domain, description, person_preset}`` — there is no
    top-level ``sliders`` key, and ``person_preset.cognitive`` carries the
    legacy free-text shape, not a vector. So the fallback returned {} for
    EVERY unknown recipient: all modules scored 0, audience_kind came back
    None, and every off-graph reader silently collapsed to "general".

    ``role_default_sliders`` is the function that actually maps a role
    string to a vector — it is what the firewall itself uses to seed an
    unprofiled person (cognitive_profile), and it fills all 17 axes.
    """
    try:
        from okuro.peer.cognitive_profile import role_default_sliders
        return role_default_sliders(role_query) or {}
    except Exception:
        return {}


def _blend(recipients: list[Recipient]) -> dict[str, Any]:
    """The audience envelope: module policy + depth + jargon, from ONE merge.

    The merge is ``prism.audience.aggregate_members`` — THE group policy
    (D-PM1), the same function target groups use. This used to be a fourth,
    private policy: per-recipient module palettes intersected, depth and
    jargon floored member by member. It floored a value a person had marked
    ``required``, so one reader's non-negotiable expert vocabulary was lowered
    to the group's weakest member — measured: jargon "low" where the canonical
    merge holds 5 and reports the conflict.

    Every knob below is now derived from the single merged vector, and a
    required value that exceeds the group floor is SURFACED as a conflict
    (``usage_conflicts``) instead of being resolved silently in either
    direction. ``people.strict: false`` restores the per-recipient envelope.
    """
    from okuro.peer.flags import people_strict_enabled, warn_lenient

    if not people_strict_enabled():
        warn_lenient(
            "prism.compiler.profile.blend",
            "a private per-recipient envelope that floors required values",
        )
        return _blend_legacy(recipients)

    from okuro.prism.audience import aggregate_members, audience_kind, module_policy
    from okuro.prism.rungs import RUNGS, depth_to_rung

    # A target-group reader contributes its MEMBERS, one vector each; a
    # person, or a group with no profiled members, contributes itself.
    readers = [m for r in recipients
               for m in (r.members or [{"sliders": r.sliders, "value_usage": r.value_usage}])]
    merged = aggregate_members(
        [m.get("sliders") or {} for m in readers], [m.get("value_usage") or {} for m in readers])
    prof = {"sliders": merged["sliders"]}
    pol = module_policy(prof)
    kind = audience_kind(prof) or "general"
    depth_ceiling = min(len(RUNGS), _ARCHETYPE_DEPTH.get(kind, _ARCHETYPE_DEPTH["general"]))
    jargon = {0: "low", 1: "medium", 2: "high"}[_slider_jargon(merged["sliders"])]
    from okuro.peer.cognitive_profile import prompt_axes

    conflicts = (merged.get("policy") or {}).get("usage_conflicts") or []
    return {
        "prefer_modules": sorted(pol.get("prefer") or []),
        "avoid_modules": sorted(pol.get("avoid") or []),
        "depth_ceiling": depth_ceiling,
        # The same ceiling in the OTHER namespace. The int and the "L1".."L4"
        # string have carried this name in disjoint halves of the pipeline
        # with no conversion between them; emitting both, from one function,
        # is what makes them one namespace instead of two.
        "depth_ceiling_rung": depth_to_rung(depth_ceiling),
        "jargon_tolerance": jargon,
        # Axis names that reach every prompt (the recipient envelope, the
        # project block, RecipientBrief.project_for_prompt): a prohibited axis
        # never does (critique B2).
        "usage_conflicts": list(prompt_axes(dict.fromkeys(conflicts, True))),
    }


def _blend_legacy(recipients: list[Recipient]) -> dict[str, Any]:
    """The pre-D-PM1 envelope, kept ONLY for ``people.strict: false``.

    Per-recipient palettes intersected, depth and jargon floored member by
    member, required values ignored — reproduced exactly so the rollback is
    the shipped behaviour and not a third variant.
    """
    from okuro.prism.audience import audience_kind, module_policy

    from okuro.peer.flags import people_strict_enabled, warn_lenient
    from okuro.prism.rungs import RUNGS, depth_to_rung

    if people_strict_enabled():
        depth_map, ceiling_start = _ARCHETYPE_DEPTH, len(RUNGS)
    else:
        warn_lenient(
            "prism.compiler.profile.depth_ceiling",
            "depth capped at 3 on the legacy scale — L4 is unreachable",
        )
        depth_map, ceiling_start = _ARCHETYPE_DEPTH_LEGACY, 3

    prefer_sets, avoid_union = [], set()
    depth_ceiling, jargon_rank = ceiling_start, 2
    for r in recipients:
        prof = {"sliders": r.sliders, "jargon_tolerance": None}
        pol = module_policy(prof)
        prefer_sets.append(set(pol.get("prefer") or []))
        avoid_union |= set(pol.get("avoid") or [])
        kind = audience_kind(prof) or "general"
        depth_ceiling = min(depth_ceiling, depth_map.get(kind, depth_map["general"]))
        jargon_rank = min(jargon_rank, _slider_jargon(r.sliders))
    prefer = set.intersection(*prefer_sets) if prefer_sets else set()
    prefer -= avoid_union
    jargon = {0: "low", 1: "medium", 2: "high"}[jargon_rank]
    return {
        "prefer_modules": sorted(prefer),
        "avoid_modules": sorted(avoid_union),
        "depth_ceiling": depth_ceiling,
        "depth_ceiling_rung": depth_to_rung(depth_ceiling),
        "jargon_tolerance": jargon,
        "usage_conflicts": [],
    }


def _slider_jargon(sliders: dict[str, Any]) -> int:
    """Jargon tolerance rank (0=low, 1=medium, 2=high) from the jargon axis.

    Read ``information_depth`` — a different axis entirely — while a
    dedicated ``jargon`` axis exists, is one of the few axes real people
    actually carry, and drives audience_kind, group_policy and the whole
    expertise-reversal design. The compiler's jargon envelope simply
    ignored it. Behind people.strict; the OFF path keeps the old proxy.

    The polarity also differs between the two axes, which is why this is a
    rewrite and not a key swap: jargon runs 1=layman .. 5=expert, so HIGH
    means more jargon, whereas information_depth 1=detailed was being read
    as high tolerance.
    """
    from okuro.peer.flags import people_strict_enabled, warn_lenient

    if not people_strict_enabled():
        warn_lenient(
            "prism.compiler.profile.jargon",
            "jargon inferred from information_depth; the jargon axis is ignored",
        )
        v = sliders.get("information_depth")
        if v is None:
            return 1
        try:
            return 2 if float(v) <= 2 else (0 if float(v) >= 4 else 1)
        except (TypeError, ValueError):
            return 1

    v = sliders.get("jargon")
    if v is None:
        return 1
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 1
    return 2 if f >= 4 else (0 if f <= 2 else 1)


def profile(
    recipients: list[str],
    *,
    brand_pins: Optional[dict[str, str]] = None,
    web_fn: Optional[Callable[[str], dict[str, Any]]] = None,
) -> AudienceProfile:
    """Resolve recipients to one AudienceProfile.

    Raises ``NeedsDisambiguation`` if any recipient wears multiple brand hats and
    no pin is supplied. On a re-run pass ``brand_pins={name: brand_slug}``.
    """
    if not recipients:
        raise ValueError("at least one recipient required")
    brand_pins = {k.lower(): v for k, v in (brand_pins or {}).items()}

    resolved: list[Recipient] = []
    needs: list[dict[str, Any]] = []
    for name in recipients:
        pin = brand_pins.get(name.lower(), "")
        r, ambiguous = _resolve_recipient(name, brand_pin=pin, web_fn=web_fn)
        if ambiguous is not None:
            needs.append(ambiguous)
        elif r is not None:
            resolved.append(r)

    if needs:
        raise NeedsDisambiguation(needs)

    agg = _blend(resolved)
    from okuro.peer.cognitive_profile import combine_profile_stamps
    from okuro.prism.audience import shallowest_entry

    stamp = combine_profile_stamps([
        {"profile_version": r.profile_version, "profile_hash": r.profile_hash}
        for r in resolved])
    return AudienceProfile(
        recipients=resolved,
        jargon_tolerance=agg["jargon_tolerance"],
        depth_ceiling=agg["depth_ceiling"],
        depth_ceiling_rung=agg["depth_ceiling_rung"],
        prefer_modules=agg["prefer_modules"],
        avoid_modules=agg["avoid_modules"],
        usage_conflicts=agg["usage_conflicts"],
        entry_rung=shallowest_entry([r.entry_rung for r in resolved], agg["depth_ceiling_rung"]),
        composite=len(resolved) > 1,
        **stamp,
    )
