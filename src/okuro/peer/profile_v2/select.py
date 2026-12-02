# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.profile_v2.select — which instructions apply to (person, lens):
#   'all' + hat merge, allowlist gate, rank by |v−3| then group order, cap 6,
#   dropped list with reasons, fixed practical lines, the floor. X2b's
#   compiler and the firewall both read this.
# index: CAP | reason codes | translator_system_text | allowlist | pole_state |
#   slider_activity | merged_rows | select_ops |
#   applied_ops | fixed_lines | decision_surface | presentation_lines |
#   merge_presentation | max_words | profile_meta | allowlist_view | effective
# AGENT_HEADER_END -->
"""Instruction selection (draft r3 §4.1–4.2, contract §5).

An instruction applies only when BOTH hold:
  * the value is set and is not 3 (3 and unset = the rules for everyone), and
  * its pole is ACTIVE in profile_ops_allowlist — proven by the L1 probe to
    move its metric. No row = "not active yet — not measured". Until X1's
    probe writes the table, every slider is inactive and only the floor and
    the fixed practical lines reach a model. That is the design, not a gap.

A MEASUREMENT FOLLOWS THE THING IT MEASURED. Each allowlist row carries the
``registry.op_prompt_hash`` of the translator system text and the pole's
instruction texts at measurement time. When either changes, the row is
"stale — re-measure" and the pole is off, whatever ``active`` says. The
current system text comes from X2b's ``compile.translator_system()``; when it
cannot be read, every measured row is stale (fail closed: an unverifiable
measurement is not a measurement).

Applicable instructions rank by distance from 3 (5 and 1 first), ties by
group order then display order, and the first ``CAP`` apply. Access,
language, address form and length are FIXED lines and never count toward the
cap. Everything set but not applied is in ``dropped`` with its reason.

Lens: a hat lens merges over 'all', the hat's row winning per key. A hat that
no longer exists contributes nothing (store.lens_rows).
"""

from __future__ import annotations

from typing import Any, Mapping

from okuro.peer.profile_v2 import registry as R
from okuro.peer.profile_v2.store import ALL_LENS, NONE, lens_rows

CAP = 6

# Pole states and the stable reason codes in ``dropped``.
ACTIVE = "active"
NOT_MEASURED = "not_measured"   # no allowlist row for this pole yet
INACTIVE = "inactive"           # measured, and did not pass L1
STALE = "stale"                 # measured against another prompt — re-measure
OVER_CAP = "cap"                # applicable, but ranked below the cap
HELD_OUT = "held_out"           # stored, not rendered (peer.scope.RENDER_HOLD_OUT)
_DETAIL = {
    NOT_MEASURED: "not active yet — not measured",
    INACTIVE: "not active — measured, did not move its metric",
    STALE: "stale — re-measure",
    OVER_CAP: f"over the cap of {CAP} instructions per render",
    HELD_OUT: "held out — nobody can say who wrote it (professional contact)",
}
_POLE_WORDS = {ACTIVE: "active", NOT_MEASURED: "not measured", INACTIVE: "inactive",
               STALE: "stale — re-measure"}
_CURRENT = object()   # "read the translator system text now"


def pole_of(value: int) -> str:
    return "low" if value < 3 else "high"


def translator_system_text() -> str | None:
    """The text an allowlist row is measured under (X2b
    ``compile.contract_text``: the translator's system text plus the render
    template's fixed wording), or None when it cannot be read — which makes
    every measured row stale."""
    try:
        from okuro.peer.profile_v2.compile import contract_text  # type: ignore[attr-defined]
    except ImportError:
        return None
    try:
        text = contract_text()
    except Exception:  # noqa: BLE001 — unreadable means unverifiable, not a crash
        return None
    return text if isinstance(text, str) and text else None


def allowlist(db=None) -> dict[tuple[str, str], dict[str, Any]]:
    """``{(slider_key, pole): row}`` — empty when the probe has not run."""
    from okuro.db import get_db

    db = db or get_db()
    try:
        rows = db.fetchall(
            "SELECT slider_key, pole, active, effect_ratio, noise, measured_at, run_id, "
            "prompt_hash FROM profile_ops_allowlist")
    except Exception:  # noqa: BLE001 — un-migrated DB: nothing measured, nothing active
        return {}
    return {(r["slider_key"], r["pole"]): dict(r) for r in rows or []}


def pole_state(allow: Mapping[tuple[str, str], Mapping], key: str, pole: str,
               system_text: Any = _CURRENT) -> str:
    """ACTIVE | INACTIVE | STALE | NOT_MEASURED for one slider pole."""
    row = allow.get((key, pole))
    if not row:
        return NOT_MEASURED
    if system_text is _CURRENT:
        system_text = translator_system_text()
    if system_text is None or key not in R.SLIDER_BY_KEY \
            or row.get("prompt_hash") != R.op_prompt_hash(key, pole, system_text):
        return STALE
    return ACTIVE if row.get("active") == 1 else INACTIVE


def pole_active(allow: Mapping[tuple[str, str], Mapping], key: str, pole: str,
                system_text: Any = _CURRENT) -> bool:
    return pole_state(allow, key, pole, system_text) == ACTIVE


def slider_activity(key: str, allow: Mapping[tuple[str, str], Mapping],
                    system_text: Any = _CURRENT) -> tuple[bool, str]:
    """``(active, active_reason)`` for the meta: active when either pole is."""
    if system_text is _CURRENT:
        system_text = translator_system_text()
    states = {p: pole_state(allow, key, p, system_text) for p in ("low", "high")}
    if all(s == NOT_MEASURED for s in states.values()):
        return False, _DETAIL[NOT_MEASURED]
    active = any(s == ACTIVE for s in states.values())
    return active, (f"low pole {_POLE_WORDS[states['low']]}; "
                    f"high pole {_POLE_WORDS[states['high']]}")


def merged_rows(person_id: str, lens: str = ALL_LENS, *, db=None,
                include_held: bool = False) -> dict[str, dict]:
    """The rows that govern (person, lens): 'all', overlaid by the hat's. A
    hat's explicit "none" removes the key for that hat (store.NONE).

    THE RENDER CHOKE POINT (peer.scope.RENDER_HOLD_OUT). Every reader that turns
    values into a render — the firewall (profile_ops_for_llm), the deck seam
    (reader_ops), COMPOSE (compile.person_profile_ops) and container routing
    (comm_needs) — reads here, so by default a row the hold-out names
    (peer.scope.render_held_out over store.origin_of) is dropped: stored,
    shown to the owner, never rendered. The governing row is decided first,
    then judged, so a held-out hat value never lets a weaker 'all' value
    through in its place. Only owner-facing readers pass ``include_held``;
    tests/peer/test_render_hold_out.py pins who they are.
    """
    rows = dict(lens_rows(person_id, ALL_LENS, db=db))
    if lens and lens != ALL_LENS:
        rows.update(lens_rows(person_id, lens, db=db))
    rows = {k: r for k, r in rows.items() if r["value"] != NONE}
    if include_held:
        return rows
    from okuro.peer.scope import held_out_for

    held = held_out_for(person_id, db=db)
    return {k: r for k, r in rows.items() if not held(r["source"], r["writer"])}


def select_ops(values: Mapping[str, int | None],
               allow: Mapping[tuple[str, str], Mapping],
               *, system_text: Any = _CURRENT, cap: int | None = CAP) -> dict[str, list]:
    """Pure selection. ``values`` = {slider_key: int|None}.

    ``cap=None`` ranks every active instruction without capping — for a
    compiler that drops non-applicable ones first and caps what it sends
    (V2 review m3).

    Returns ``{"ops": [{key, value, instruction, active, rank}],
    "dropped": [{key, reason, detail}]}``. ``ops`` lists every slider set to a
    value other than 3, in rank order (applied first); ``rank`` is 1..CAP for
    an applied instruction and None otherwise. A value outside 1..5 is ignored.
    """
    if system_text is _CURRENT:
        system_text = translator_system_text()
    candidates = []
    for s in R.SLIDERS:
        v = values.get(s.key)
        if v is None or v == 3 or isinstance(v, bool) or not isinstance(v, int) \
                or not 1 <= v <= 5:
            continue
        candidates.append((s, v, pole_state(allow, s.key, pole_of(v), system_text)))
    order = sorted(candidates, key=lambda c: (
        c[2] != ACTIVE, -abs(c[1] - 3), R.GROUP_ORDER[c[0].group], R.SLIDER_ORDER[c[0].key]))
    ops: list[dict] = []
    dropped: list[dict] = []
    rank = 0
    for s, v, state in order:
        reason = None
        if state != ACTIVE:
            reason = state
        elif cap is not None and rank >= cap:
            reason = OVER_CAP
        else:
            rank += 1
        ops.append({"key": s.key, "value": v, "instruction": R.instruction_for(s.key, v),
                    "active": state == ACTIVE, "rank": None if reason else rank})
        if reason:
            dropped.append({"key": s.key, "reason": reason, "detail": _DETAIL[reason]})
    return {"ops": ops, "dropped": dropped}


def applied_ops(selection: Mapping[str, list]) -> list[dict[str, str]]:
    """``[{key, instruction}]`` of the instructions that apply, in rank order."""
    return [{"key": o["key"], "instruction": o["instruction"]}
            for o in selection.get("ops") or [] if o.get("rank")]


def fixed_lines(practical: Mapping[str, Any]) -> list[dict[str, str]]:
    """The practical choices as fixed lines, precedence order: access,
    language, address form, length. Only closed-enum text and validated
    language tags; formats never (routing data, not prompt text)."""
    out: list[dict[str, str]] = []
    access = practical.get("access_needs")
    if isinstance(access, dict) and access.get("consent") is True:
        for need in access.get("needs") or []:
            if isinstance(need, str) and need in R.ACCESS_LINES:
                out.append({"key": "access_needs", "instruction": R.ACCESS_LINES[need]})
    langs = practical.get("language")
    if isinstance(langs, list) and langs:
        first = langs[0] if isinstance(langs[0], dict) else {}
        tag = first.get("lang")
        if isinstance(tag, str) and R.LANGUAGE_PATTERN.fullmatch(tag):
            out.append({"key": "language", "instruction": R.LANGUAGE_LINE.format(lang=tag)})
            if first.get("comfort") == "effort":
                out.append({"key": "language", "instruction": R.LANGUAGE_EFFORT_LINE})
    forms = practical.get("address_form")
    if isinstance(forms, dict):
        for tag, form in forms.items():
            if isinstance(tag, str) and R.LANGUAGE_PATTERN.fullmatch(tag) \
                    and isinstance(form, str) and form in R.ADDRESS_LINES:
                out.append({"key": "address_form",
                            "instruction": R.ADDRESS_LINES[form].format(lang=tag)})
    length = practical.get("length")
    if isinstance(length, str) and length in R.LENGTH_LINES:
        out.append({"key": "length", "instruction": R.LENGTH_LINES[length]})
    return out


def decision_surface(practical: Mapping[str, Any]) -> dict[str, Any]:
    """THE read of how a reader must be shown a decision.

    ``{see_the_question, kinds, lead, samples, rules}``. ``see_the_question``
    is True when the stored presentation names at least one decision kind;
    ``samples`` is ``[{kind, instruction}]`` for those kinds in registry order,
    ``rules`` the fidelity split, plain decision words and the leave-it-as-is
    option. Registry text only. A surface that poses a decision to this reader
    honours it by rendering every option of a named kind as a sample of its
    outcome; one that cannot (text-only) says so instead of faking it.

    Never raises; an unreadable value is "no requirement"."""
    pres = practical.get("presentation") if isinstance(practical, Mapping) else None
    kinds = pres.get("decide_by_seeing") if isinstance(pres, dict) else None
    named = [k for k in R.DECISION_KIND_VALUES
             if isinstance(kinds, list) and k in kinds]
    if not named:
        return {"see_the_question": False, "kinds": [], "lead": "", "samples": [], "rules": []}
    return {"see_the_question": True, "kinds": named, "lead": R.DECISION_SURFACE_LEAD,
            "samples": [{"kind": k, "instruction": R.DECISION_KIND_LINES[k]} for k in named],
            "rules": list(R.DECISION_SURFACE_RULES)}


def presentation_lines(practical: Mapping[str, Any]) -> list[dict[str, str]]:
    """The presentation as ``[{key, instruction}]`` lines, for a surface that
    can draw, play or lay out (a deck, a decision page, an agent building
    one) — never the text translator. Modality first, then the decision
    surface (lead, a sample per kind, the rules). Registry text only."""
    out: list[dict[str, str]] = []
    pres = practical.get("presentation") if isinstance(practical, Mapping) else None
    modality = pres.get("modality") if isinstance(pres, dict) else None
    if isinstance(modality, str) and modality in R.PRESENTATION_MODALITY_LINES:
        out.append({"key": "presentation", "instruction": R.PRESENTATION_MODALITY_LINES[modality]})
    surface = decision_surface(practical)
    if surface["see_the_question"]:
        out.append({"key": "presentation", "instruction": surface["lead"]})
        out += [{"key": "presentation", "instruction": s["instruction"]}
                for s in surface["samples"]]
        out += [{"key": "presentation", "instruction": r} for r in surface["rules"]]
    return out


def merge_presentation(values: list[Any]) -> dict[str, Any] | None:
    """One presentation for several readers (General mode, 1→n).

    decide_by_seeing: the UNION — a sample of the outcome costs a reader who
    did not ask for it nothing and is the only way the reader who did can
    answer (most accessible, like access needs). modality: only when every
    member who stated one stated the same; a split leaves it out rather than
    pick a winner. None when nothing is left."""
    kinds: list[str] = []
    modalities: set[str] = set()
    for v in values:
        if not isinstance(v, dict):
            continue
        if isinstance(v.get("modality"), str) and v["modality"] in R.PRESENTATION_MODALITY_VALUES:
            modalities.add(v["modality"])
        for k in v.get("decide_by_seeing") or []:
            if k in R.DECISION_KIND_VALUES and k not in kinds:
                kinds.append(k)
    out: dict[str, Any] = {}
    if len(modalities) == 1:
        out["modality"] = modalities.pop()
    if kinds:
        out["decide_by_seeing"] = [k for k in R.DECISION_KIND_VALUES if k in kinds]
    return out or None


def max_words(practical: Mapping[str, Any]) -> int | None:
    """The main-text word budget from ``length`` (the single owner of it)."""
    length = practical.get("length")
    return R.LENGTH_MAX_WORDS.get(length) if isinstance(length, str) else None


def profile_meta(db=None) -> dict[str, Any]:
    """Contract §4.1: the registry as the configurator reads it, each slider
    with its allowlist standing. Empty allowlist → every slider "not active
    yet — not measured"."""
    import copy

    allow = allowlist(db)
    system_text = translator_system_text()
    groups = []
    for group, label in R.GROUPS:
        sliders = []
        for s in R.SLIDERS:
            if s.group != group:
                continue
            active, reason = slider_activity(s.key, allow, system_text)
            sliders.append({"key": s.key, "group": s.group, "label": s.label,
                            "left": s.left, "right": s.right,
                            "instructions": dict(s.instructions), "check": s.check,
                            "active": active, "active_reason": reason})
        groups.append({"key": group, "label": label, "sliders": sliders})
    return {"groups": groups, "practical": copy.deepcopy(R.PRACTICAL)}


def allowlist_view(db=None) -> dict[str, Any]:
    """Contract §4.6: every slider, both poles, plus ``state`` (active |
    inactive | stale | not_measured). ``active`` is true only for a current
    measurement: a stale row reads ``active: false, state: "stale"``. A pole
    with no row is ``{active: false, effect_ratio: null, measured_at: null,
    state: "not_measured"}``."""
    allow = allowlist(db)
    system_text = translator_system_text()
    out: dict[str, dict] = {}
    for key in R.slider_keys():
        out[key] = {}
        for pole in ("low", "high"):
            row = allow.get((key, pole)) or {}
            state = pole_state(allow, key, pole, system_text)
            out[key][pole] = {"active": state == ACTIVE,
                              "effect_ratio": row.get("effect_ratio"),
                              "measured_at": row.get("measured_at"),
                              "state": state}
    return {"sliders": out}


def effective(person_id: str, lens: str = ALL_LENS, *, db=None) -> dict[str, Any]:
    """Contract §4.2 ``effective``: {ops, dropped, floor} plus ``fixed`` (the
    practical lines, which never count toward the cap) and ``max_words``."""
    from okuro.db import get_db

    db = db or get_db()
    rows = merged_rows(person_id, lens, db=db)
    values = {k: r["value"] for k, r in rows.items() if k in R.SLIDER_BY_KEY}
    practical = {k: r["value"] for k, r in rows.items() if k in R.PRACTICAL_KEYS}
    sel = select_ops(values, allowlist(db))
    # The owner's preview says what the hold-out keeps out, key by key.
    held = [{"key": k, "reason": HELD_OUT, "detail": _DETAIL[HELD_OUT]}
            for k in merged_rows(person_id, lens, db=db, include_held=True) if k not in rows]
    return {
        "ops": sel["ops"],
        "dropped": sel["dropped"] + held,
        "floor": list(R.FLOOR),
        "fixed": fixed_lines(practical),
        "max_words": max_words(practical),
        # For drawing surfaces only — never sent to the text translator.
        "presentation": presentation_lines(practical),
    }


__all__ = [
    "ACTIVE", "CAP", "HELD_OUT", "INACTIVE", "NOT_MEASURED", "OVER_CAP", "STALE", "allowlist",
    "allowlist_view", "applied_ops", "decision_surface", "effective", "fixed_lines",
    "max_words", "merge_presentation", "presentation_lines",
    "merged_rows", "pole_active", "pole_of", "pole_state", "profile_meta",
    "select_ops", "slider_activity", "translator_system_text",
]
