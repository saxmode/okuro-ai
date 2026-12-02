# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: profile_v2.compose — one source, n recipients (COMPOSE). SPECIFIC:
#   ledger once → n specs → dedupe by spec_hash → bounded parallel renders →
#   per-render checks → version × claim matrix. GENERAL: merge in operation
#   space (r3 §4.6), render once, check against every member; escalate to
#   SPECIFIC on a language / address-form mismatch or conflicting needs.
# index: limits | ledger_view | members (channel, lens, topics, constraints) |
#   merge_general (sliders, practical, topics) | compose | drafts log | matrix
# AGENT_HEADER_END -->
"""COMPOSE: write once, deliver to many — each render checked, none sent.

Every render here is a DRAFT for the owner. It is logged to translation_log
as ``compose_draft`` (edge stats skip it): nothing reached the recipient, so
nothing counts as an interaction.

SPECIFIC
  The ledger is built once (or the owner's confirmed one is used). Each
  recipient compiles to a spec with zero model calls; recipients whose specs
  hash alike share one render (with the empty-profile majority this is most
  of them). Renders run in parallel, at most ``MAX_PARALLEL`` at a time, each
  with its own checks and at most one repair. The matrix says which ledger
  claim each version kept.

GENERAL (draft r3 §4.6, registry ``general_mode``)
  most_accessible  Vocabulary, Pace, Numbers — the lowest member value
  layout           Start with, Altitude, Decisions, Framing — both blocks,
                   neutral (source) order, unless every member stands on the
                   same side
  median           Shape, Focus, Depth
  r3 rules nothing for Reasoning, Visuals, Evidence (median here) or
  Certainty (most accessible here: more nuance kept is the safe side of the
  uncertainty guarantee) — compiler decisions, stated on the result.
  Practical: access needs are the union, the length budget the strictest,
  the container one every stating member can take (comm_needs
  .container_options: never, required, access needs), their shared
  preference first. Topics: the most accessible mode per topic; a topic one
  member has no knowledge of is explained.
  ESCALATION to SPECIFIC: two output languages, two address forms for the
  output language, or no container every member can take (a required-need
  conflict). A member whose safety constraint cannot be honoured escalates
  too.
"""

from __future__ import annotations

import statistics
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Mapping

from okuro.peer.profile_v2 import registry as R

MAX_RECIPIENTS = 25
MAX_PARALLEL = 3
MAX_TEXT_CHARS = 20_000

# r3 §4.6 leaves these unruled (registry general_mode None) — X2b decision.
UNRULED_GENERAL_MODE = {"reasoning": "median", "visuals": "median",
                        "evidence": "median", "certainty": "most_accessible"}
_MODE_RANK = {"explain": 0, "default": 1, "skip": 2}
# Languages whose form of address is a formal/informal choice (T/V).
_TV_LANGS = frozenset({"de", "fr", "it", "es", "nl", "pt"})


def _require_text(text: str) -> str:
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text is empty")
    if len(text) > MAX_TEXT_CHARS:
        raise ValueError(f"text is longer than {MAX_TEXT_CHARS} characters")
    return text


# ── 4.4 ledger ───────────────────────────────────────────────────────────

def _public_claims(ledger: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [{"id": c["id"], "text": c["text"], "tier": c["tier"], "kind": c.get("kind"),
             "source": c.get("source")} for c in ledger.get("claims") or []]


def ledger_view(text: str, *, provider: str | None = None) -> dict[str, Any]:
    """POST /compose/ledger: the claims the owner confirms before COMPOSE."""
    from okuro.peer.profile_v2.ledger import build_ledger

    led = build_ledger(_require_text(text), provider=provider)
    return {"source_hash": led["source_hash"], "claims": _public_claims(led),
            "partial": led["partial"], "lang": led["lang"]}


# ── members ──────────────────────────────────────────────────────────────

def _resolve_member(recipient: Mapping[str, Any], text: str) -> dict[str, Any]:
    """Everything one recipient contributes, read through the firewall.
    LookupError (unknown person / channel) and ValueError (a channel
    refusal) raise — the caller maps them to 404 / 400 before any model
    call. An unsupported safety constraint is carried as ``refusal``."""
    from okuro.db import get_db
    from okuro.peer.cognitive_profile import (
        UnsupportedConstraintError, enforce_constraints, profile_stamp,
    )
    from okuro.peer.comm_needs import container_options
    from okuro.peer.profile_v2.compile import person_profile_ops
    from okuro.peer.reader_view import person_view
    from okuro.peer.translate import SUPPORTED_CONSTRAINTS, channel_context

    person_id = str(recipient.get("person_id") or "").strip()
    channel_id = recipient.get("channel_id") or None
    if not person_id:
        raise ValueError("every recipient needs a person_id")
    if not get_db().fetchone("SELECT id FROM persons WHERE id = ? AND active = 1", (person_id,)):
        raise LookupError(f"Person not found: {person_id}")
    lens_key, hat_lens, channel_ops, via = None, "all", {}, {}
    if channel_id:
        ctx = channel_context(person_id, channel_id)
        if ctx.get("error"):
            if "not found" in ctx["error"].lower():
                raise LookupError(ctx["error"])
            raise ValueError(ctx["error"])
        lens_key, hat_lens, channel_ops, via = (ctx["lens_key"], ctx["hat_lens"],
                                                ctx["channel_ops"], ctx["via"])
    view = person_view(person_id, text=text, lens_key=lens_key)
    refusal = None
    try:
        enforce_constraints(view, SUPPORTED_CONSTRAINTS, surface="compose")
    except UnsupportedConstraintError as exc:
        refusal = str(exc)
    return {"person_id": person_id, "channel_id": channel_id, "lens": hat_lens,
            "channel_ops": channel_ops or {}, "via": via, "topics": view.get("topics") or [],
            "stamp": profile_stamp(view), "refusal": refusal,
            "profile": person_profile_ops(person_id, hat_lens),
            "containers": container_options(person_id, hat_lens)}


# ── GENERAL: merge in operation space ────────────────────────────────────

def _shrink_round(x: float) -> int:
    lo = int(x)
    if x - lo == 0.5:
        return lo + 1 if lo < 3 else lo
    return int(round(x))


def _out_lang(m: Mapping[str, Any]) -> str | None:
    lang = (m["channel_ops"] or {}).get("language")
    if lang:
        return lang
    langs = m["profile"]["practical"].get("language")
    if isinstance(langs, list) and langs and isinstance(langs[0], dict):
        return langs[0].get("lang")
    return None


def _primary(tag: str | None) -> str | None:
    return tag.split("-")[0].lower() if tag else None


def merge_general(members: list[dict[str, Any]], ledger: Mapping[str, Any]) -> dict[str, Any]:
    """Merged values, practical, topics, channel ops and layout keys — or an
    ``escalate`` reason. Pure over the members' firewall reads."""
    if any(m["refusal"] for m in members):
        return {"escalate": "a recipient's safety constraint cannot be honoured in one text"}

    # practical: categorical first — a mismatch escalates. ABSENCE IS NOT
    # AN ASSUMPTION: a member whose language or address form nobody stated
    # never inherits another member's. The text stays in the source language
    # (and a neutral form of address), flagged per unknown member.
    flags: list[str] = []
    langs = {m["person_id"]: _out_lang(m) for m in members}
    distinct = {_primary(v) for v in langs.values() if v}
    if len(distinct) > 1:
        return {"escalate": "language mismatch: " + ", ".join(sorted(distinct))}
    unknown_lang = [pid for pid, v in langs.items() if not v]
    flags += [f"language_unknown:{pid}" for pid in unknown_lang]
    out_lang = None if unknown_lang else next((v for v in langs.values() if v), None)
    target = _primary(out_lang) or _primary(ledger.get("lang"))
    forms: dict[str, str | None] = {}
    if target:
        for m in members:
            stated = m["profile"]["practical"].get("address_form") or {}
            form = next((f for t, f in stated.items() if _primary(t) == target), None)
            forms[m["person_id"]] = form or ({"formal": "formal", "informal": "informal"}
                                             .get((m["channel_ops"] or {}).get("register")))
    known_forms = {f for f in forms.values() if f}
    if len(known_forms) > 1:
        return {"escalate": f"address-form mismatch for {target}: formal and informal"}
    neutral_address = False
    if target in _TV_LANGS and known_forms and any(f is None for f in forms.values()):
        neutral_address = True
        flags += [f"address_form_unknown:{pid}" for pid, f in forms.items() if f is None]
        known_forms = set()

    # Container (V2 review M6): what every member who stated anything can
    # take — never and required and the container-deciding access needs,
    # through the one container rule (comm_needs.container_options). Nothing
    # in common is a required-need conflict: escalate.
    from okuro.peer.comm_needs import DEFAULT_CANONICAL_FORM, MODALITIES

    stated = [m["containers"] for m in members if m["containers"]["stated"]]
    container = None
    if stated:
        common = [c for c in MODALITIES if all(c in o["survivors"] for o in stated)]
        if not common:
            return {"escalate": "conflicting format needs: no container every member can take"}
        shared_pref = [c for c in next((o["preferred"] for o in stated if o["preferred"]), [])
                       if c in common and all(c in o["preferred"] for o in stated if o["preferred"])]
        container = (shared_pref[0] if shared_pref
                     else DEFAULT_CANONICAL_FORM if DEFAULT_CANONICAL_FORM in common else common[0])

    practical: dict[str, Any] = {}
    if out_lang:
        comforts = []
        for m in members:
            for item in m["profile"]["practical"].get("language") or []:
                if isinstance(item, dict) and _primary(item.get("lang")) == _primary(out_lang):
                    comforts.append(item.get("comfort"))
        practical["language"] = [{"lang": out_lang,
                                  "comfort": "effort" if "effort" in comforts else "fine"}]
    if known_forms and target and not neutral_address:
        practical["address_form"] = {out_lang or target: known_forms.pop()}
    needs: list[str] = []
    for m in members:
        a = m["profile"]["practical"].get("access_needs") or {}
        if isinstance(a, dict) and a.get("consent") is True:
            needs += [n for n in a.get("needs") or [] if n not in needs]
    if needs:
        practical["access_needs"] = {"needs": needs, "consent": True}
    budgets = [(R.LENGTH_MAX_WORDS.get(m["profile"]["practical"].get("length")),
                m["profile"]["practical"].get("length")) for m in members]
    capped = [(w, k) for w, k in budgets if w]
    if capped:
        practical["length"] = min(capped)[1]
    # presentation: union of the decisions shown as samples, modality only if
    # unanimous (select.merge_presentation says why). Never escalates.
    from okuro.peer.profile_v2.select import merge_presentation
    pres = merge_presentation([m["profile"]["practical"].get("presentation") for m in members])
    if pres:
        practical["presentation"] = pres

    # sliders: in operation space, per the registry's general_mode
    values: dict[str, int] = {}
    layout: list[str] = []
    merge_rules: dict[str, str] = {}
    for s in R.SLIDERS:
        raw = [m["profile"]["values"].get(s.key) for m in members]
        if all(v is None for v in raw):
            continue
        mode = s.general_mode or UNRULED_GENERAL_MODE[s.key]
        merge_rules[s.key] = mode
        filled = [3 if v is None else int(v) for v in raw]
        if mode == "most_accessible":
            v = min(filled)
        elif mode == "median":
            v = _shrink_round(statistics.median(filled))
        else:  # layout
            sides = {"low" if x < 3 else "high" for x in filled if x != 3}
            if len(sides) == 1 and 3 not in filled:
                v = _shrink_round(statistics.median(filled))
            else:
                layout.append(s.key)
                continue
        if v != 3:
            values[s.key] = v

    # topics: most accessible per label; a topic someone lacks is explained
    by_label: dict[str, list[dict | None]] = {}
    for i, m in enumerate(members):
        for t in m["topics"]:
            if isinstance(t, dict) and t.get("label"):
                by_label.setdefault(t["label"], [None] * len(members))[i] = t
    topics = []
    for label, per in by_label.items():
        known = [t for t in per if t]
        mode = min((t.get("mode") or "default" for t in known), key=lambda x: _MODE_RANK.get(x, 1))
        jargon = min((t.get("jargon") or 3) for t in known)
        if len(known) < len(per):
            mode, jargon = "explain", min(jargon, 3)
        bases = {t.get("basis") for t in known}
        topics.append({"label": label, "mode": mode, "jargon": jargon,
                       "basis": bases.pop() if len(bases) == 1 and len(known) == len(per)
                       else "unknown"})

    # channel: only what every member shares
    shared: dict[str, Any] = {}
    if out_lang:
        shared["language"] = out_lang
    registers = {(m["channel_ops"] or {}).get("register") for m in members}
    if len(registers) == 1 and None not in registers and not neutral_address:
        shared["register"] = registers.pop()
    reqs = [(m["channel_ops"] or {}).get("role_requirements") for m in members]
    if reqs and all(r == reqs[0] for r in reqs) and reqs[0]:
        shared["role_requirements"] = reqs[0]
    # The sender stance (W3b) likewise: one text speaks with one voice, so a
    # stance differing across members — or missing for one — is dropped.
    senders = [(m["channel_ops"] or {}).get("sender") for m in members]
    if senders and all(s == senders[0] for s in senders) and senders[0]:
        shared["sender"] = senders[0]

    return {"escalate": None, "values": values, "practical": practical, "container": container,
            "layout": layout, "topics": topics, "channel_ops": shared, "merge_rules": merge_rules,
            "neutral_address": neutral_address, "flags": flags}


# ── compose ──────────────────────────────────────────────────────────────

def _result(group: list[dict], spec: Mapping[str, Any], render: Mapping[str, Any]) -> dict[str, Any]:
    receipt = render.get("receipt") or {}
    channels = {m["channel_id"] for m in group}
    return {
        "person_ids": [m["person_id"] for m in group],
        "channel_id": channels.pop() if len(channels) == 1 else None,
        "text": render.get("text"),
        "spec_hash": spec["spec_hash"],
        "ops": [{"key": o["key"], "instruction": o["instruction"]} for o in spec["ops"]],
        "dropped": list(spec.get("dropped") or []),
        "checks": list(receipt.get("checks") or []),
        "repaired": bool(receipt.get("repaired")),
        "flags": list(receipt.get("flags") or []),
        "missing_must": list(receipt.get("missing_must") or []),
        "conflicts": list(spec.get("conflicts") or []),
        "success": bool(render.get("success")),
        "error": render.get("error"),
        # Which profile shaped each version (A4.4): the reader-view stamp per
        # person, beside the spec_hash of what was rendered.
        "profiles": {m["person_id"]: {
            "profile_version": m["profile"]["stamp"]["profile_version"],
            "profile_hash": spec["spec_hash"]} for m in group},
    }


def _render_all(jobs: list[tuple[dict, str]], provider: str | None) -> list[dict]:
    from okuro.peer.profile_v2.checks import render_checked

    def one(job):
        spec, source = job
        return render_checked(spec, source, provider=provider)

    if len(jobs) <= 1:
        return [one(j) for j in jobs]
    with ThreadPoolExecutor(max_workers=min(MAX_PARALLEL, len(jobs))) as pool:
        return list(pool.map(one, jobs))


def _matrix(ledger: Mapping[str, Any], results: list[dict], renders: list[dict]) -> list[dict]:
    """Version × claim: which ledger claim each result kept."""
    rows = []
    for c in ledger.get("claims") or []:
        present = []
        for r in renders:
            checks = (r.get("receipt") or {})
            missing = set(checks.get("missing_must") or []) | set(checks.get("missing_may_demote") or [])
            present.append(None if not r.get("success") and r.get("text") is None
                           else c["id"] not in missing)
        rows.append({"claim_id": c["id"], "tier": c["tier"], "present": present})
    return rows


def _log_drafts(results: list[dict], text: str, context: str | None, renders: list[dict]) -> None:
    from okuro.peer.translate import _log_translation

    label = "compose draft" + (f" · {context}" if context else "")
    for res, render in zip(results, renders):
        ids = []
        for pid in res["person_ids"]:
            ids.append(_log_translation(pid, text, res["text"], label, render.get("provider"),
                                        render.get("model"), int(render.get("duration_ms") or 0),
                                        bool(res["success"]), res["error"],
                                        capability="compose_draft"))
        res["log_ids"] = ids


def compose(
    text: str,
    mode: str,
    recipients: list[Mapping[str, Any]],
    *,
    ledger: Mapping[str, Any] | None = None,
    context: str | None = None,
    provider: str | None = None,
) -> dict[str, Any]:
    """POST /compose (contract §4.5). ValueError → 400, LookupError → 404.

    ``ledger`` is ``{source_hash, claims: [...]}`` confirmed by the owner for
    THIS text (a mismatched or missing source_hash is a ValueError), or None
    (built here, one cached model call).
    """
    from okuro.peer.profile_v2.compile import compile_spec, ops_for_values
    from okuro.peer.profile_v2.ledger import build_ledger

    _require_text(text)
    if mode not in ("specific", "general"):
        raise ValueError("mode must be 'specific' or 'general'")
    if not recipients:
        raise ValueError("recipients is empty")
    if len(recipients) > MAX_RECIPIENTS:
        raise ValueError(f"at most {MAX_RECIPIENTS} recipients per compose")
    if ledger is not None:
        # A confirmed ledger belongs to ONE text (V2 review m7): the owner
        # confirmed must-claims for that source, not for this one.
        from okuro.peer.profile_v2.ledger import source_hash

        bound = (ledger or {}).get("source_hash")
        if not bound:
            raise ValueError("a confirmed ledger needs its source_hash (from /compose/ledger)")
        if bound != source_hash(text):
            raise ValueError("the confirmed ledger was made for another text — "
                             "build and confirm the ledger again")
    seen = set()
    for r in recipients:
        key = (r.get("person_id"), r.get("channel_id") or None)
        if key in seen:
            raise ValueError(f"recipient listed twice: {key[0]}")
        seen.add(key)

    # Recipients first: an unknown person or a refused channel is a 404 / 400
    # before the ledger spends a model call.
    members = [_resolve_member(r, text) for r in recipients]
    led = build_ledger(text, confirmed=(ledger or {}).get("claims") if ledger else None,
                       provider=provider)
    out: dict[str, Any] = {"mode": mode, "escalated": False, "escalation_reason": None,
                           "ledger": {"source_hash": led["source_hash"],
                                      "claims": _public_claims(led),
                                      "partial": led["partial"], "confirmed": led["confirmed"]}}

    if mode == "general":
        merged = merge_general(members, led)
        if merged["escalate"]:
            out.update(mode="specific", escalated=True, escalation_reason=merged["escalate"])
        else:
            o = ops_for_values(merged["values"], merged["practical"])
            spec = compile_spec(text, led, ops=o["ops"], fixed=o["fixed"],
                                max_words=o["max_words"], dropped=o["dropped"],
                                channel_ops=merged["channel_ops"], container=merged["container"],
                                topics=merged["topics"], context=context,
                                layout=merged["layout"],
                                neutral_address=merged["neutral_address"])
            (render,) = _render_all([(spec, text)], provider)
            result = _result(members, spec, render)
            result["merge"] = {"rules": merged["merge_rules"], "layout": merged["layout"]}
            result["flags"] += merged["flags"]
            result["member_checks"] = _member_checks(members, led, text, context, render)
            # One fact, one channel: ``checks`` holds the whole-text checks
            # (person_id None); each member's checks live ONLY in
            # ``member_checks`` — repeating them here double-counted (X3).
            result["checks"] = [{**r, "person_id": None} for r in result["checks"]]
            for pid, rows in result["member_checks"].items():
                if any(r["pass"] is False for r in rows):
                    result["flags"].append(f"member_unmet:{pid}")
            results, renders = [result], [render]
            _log_drafts(results, text, context, renders)
            out.update(results=results, matrix=_matrix(led, results, renders))
            return out

    # SPECIFIC: n specs → dedupe → k renders
    from okuro.peer.profile_v2.compile import spec_for_person

    groups: dict[str, tuple[dict, list[dict]]] = {}
    refused: list[dict] = []
    for m in members:
        if m["refusal"]:
            refused.append(m)
            continue
        spec = spec_for_person(m["person_id"], text, led, lens=m["lens"],
                               channel_ops=m["channel_ops"], topics=m["topics"], context=context)
        groups.setdefault(spec["spec_hash"], (spec, []))[1].append(m)
    specs = list(groups.values())
    renders = _render_all([(spec, text) for spec, _ in specs], provider)
    results = [_result(group, spec, render) for (spec, group), render in zip(specs, renders)]
    for m in refused:
        results.append({"person_ids": [m["person_id"]], "channel_id": m["channel_id"],
                        "text": None, "spec_hash": None, "ops": [], "dropped": [], "checks": [],
                        "repaired": False, "flags": ["refused"], "missing_must": [],
                        "conflicts": [], "success": False, "error": m["refusal"],
                        "profiles": {m["person_id"]: m["stamp"]}})
        renders.append({"success": False, "text": None, "receipt": {}})
    _log_drafts(results, text, context, renders)
    out.update(results=results, matrix=_matrix(led, results, renders))
    return out


# Checks every member must pass in a General text: the Pareto-safe ones —
# comprehension sliders, their access needs, their length, the claims and
# the guarantees. Their order and preference sliders were merged by design.
_MEMBER_KEYS = {"vocabulary", "pace", "numbers", "access_needs", "length", "ledger", "guarantee"}


def _member_checks(members, led, text, context, render) -> dict[str, list[dict]]:
    from okuro.peer.profile_v2.checks import run_checks
    from okuro.peer.profile_v2.compile import spec_for_person

    if not render.get("tagged"):
        return {}
    out = {}
    for m in members:
        spec = spec_for_person(m["person_id"], text, led, lens=m["lens"],
                               channel_ops=m["channel_ops"], topics=m["topics"], context=context)
        rows = run_checks(spec, text, render["tagged"], render.get("nonce"))["checks"]
        out[m["person_id"]] = [r for r in rows if r.get("key") in _MEMBER_KEYS]
    return out
