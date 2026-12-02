# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: WORDS -> LEVER DELTAS (Recipe levers plan 74c10a6a §4, decision D3
#          A: local LLM via the bridge + a deterministic validator + a
#          word-list fallback). W2 uses it for "fix: <words>" at a review
#          gate; W4's tweak box reuses the same seam. Nothing is applied here:
#          the result is a proposal ({changes, unmatched}) the caller records
#          (the next round's brief) or shows (the tweak box, W4).
# index: translate (entry) · by_words (vocabulary synonyms) · by_llm (bridge,
#        local fast, JSON) · validate_changes · step_value · _llm_default
# AGENT_HEADER_END -->
"""Owner words -> changes to a Recipe version's levers."""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Callable, Optional

from okuro.ai_models.levers.params import value_fits

log = logging.getLogger("okuro.ai_models.levers.translate")

#: OKURO_LEVER_TRANSLATOR=words skips the LLM (tests, offline); default llm.
ENV = "OKURO_LEVER_TRANSLATOR"
UP = re.compile(r"\b(more|higher|increase|stronger|bigger|faster|longer|sharper|livelier|"
                r"raise|boost|not enough|too little|too few|add)\b", re.I)
DOWN = re.compile(r"\b(less|lower|decrease|weaker|smaller|slower|shorter|softer|reduce|"
                  r"fewer|too much|too many|too)\b", re.I)


def _phrases(words: str) -> list[str]:
    parts = re.split(r"[,;\n]|\band\b|\.\s", str(words or ""))
    return [p.strip() for p in parts if p.strip()]


def _contains(phrase: str, word: str) -> bool:
    w = str(word or "").strip().lower().replace("_", " ")
    return bool(w) and re.search(rf"\b{re.escape(w)}\b", phrase.lower()) is not None


def _direction(phrase: str) -> str:
    up, down = UP.search(phrase), DOWN.search(phrase)
    if up and not down:
        return "up"
    if down and not up:
        return "down"
    if up and down:   # "more ... less ..." in one phrase: the first wins
        return "up" if up.start() < down.start() else "down"
    return "unclear"


def _numeric_values(lever: dict, harvest_row: Optional[dict]) -> list:
    v = lever.get("values")
    if isinstance(v, list) and v and all(isinstance(x, (int, float)) and not isinstance(x, bool)
                                         for x in v):
        return sorted(v)
    if isinstance(v, dict):
        return sorted(x for x in (v.get("min"), v.get("max")) if x is not None)
    if harvest_row and harvest_row.get("type") in ("int", "float"):
        return sorted(x for x in (harvest_row.get("min"), harvest_row.get("max"))
                      if x is not None)
    return []


def step_value(lever: dict, direction: str, default: Any, harvest_row: Optional[dict]) -> Any:
    """The next safe value in ``direction`` from ``default`` (inside the
    lever's own values / harvested bounds), or None when there is none."""
    vals = _numeric_values(lever, harvest_row)
    if not vals or direction not in ("up", "down"):
        return None
    if not isinstance(default, (int, float)) or isinstance(default, bool):
        return vals[-1] if direction == "up" else vals[0]
    if direction == "up":
        above = [x for x in vals if x > default]
        return above[0] if above else None
    below = [x for x in vals if x < default]
    return below[-1] if below else None


def by_words(words: str, levers: list, vocab: list) -> dict:
    """Vocabulary synonyms: a phrase naming a term (its id, label or one of
    its words) or a lever's label maps to the levers of that term."""
    terms = {t.get("term"): t for t in vocab or []}
    changes, unmatched, seen = [], [], set()
    for phrase in _phrases(words):
        hit = False
        for lv in levers or []:
            t = terms.get(lv.get("term")) or {}
            names = [lv.get("label"), lv.get("id"), lv.get("term"), t.get("label"),
                     *(t.get("words") or [])]
            match = next((n for n in names if n and _contains(phrase, n)), None)
            if not match or lv.get("id") in seen:
                continue
            seen.add(lv.get("id"))
            hit = True
            direction = _direction(phrase)
            names_term = match in (lv.get("label"), lv.get("id"), lv.get("term"),
                                   t.get("label"))
            if not names_term and not re.search(r"\b(more|less|higher|lower|increase|"
                                                r"decrease|reduce|fewer)\b", phrase, re.I):
                # "too static" names a SYNONYM whose polarity the list does not
                # carry: which way the lever goes is the agent's call
                direction = "unclear"
            changes.append({"lever": lv.get("id"), "term": lv.get("term"),
                            "direction": direction, "why": phrase,
                            "matched": match, "confidence": 0.5})
        if not hit:
            unmatched.append(phrase)
    return {"changes": changes, "unmatched": unmatched}


_SYSTEM = (
    "You map an owner's feedback on a generated result to the named levers of the "
    "recipe that made it. Output ONLY JSON: {\"changes\": [{\"lever\": <lever id>, "
    "\"direction\": \"up\"|\"down\", \"to\": <value or null>, \"why\": <the owner's "
    "phrase>, \"confidence\": 0..1}], \"unmatched\": [<phrases no lever covers>]}. "
    "Use only lever ids listed. \"to\" must be one of the lever's values or inside its "
    "range. A phrase no lever covers goes to unmatched — never invent a lever.")


def _llm_default(prompt: str, system: str) -> str:
    from okuro.bridge.invoke import invoke

    r = invoke(prompt, system_prompt=system, provider="local", capability="fast",
               temperature=0.2, response_format="json", timeout=45)
    return r.get("output", "") if r.get("success") else ""


def _parse(text: str) -> dict:
    try:
        return json.loads(text)
    except Exception:  # noqa: BLE001 — tolerant of prose around the object
        m = re.search(r"\{.*\}", text or "", re.DOTALL)
        try:
            return json.loads(m.group(0)) if m else {}
        except Exception:  # noqa: BLE001
            return {}


def by_llm(words: str, levers: list, vocab: list, defaults: dict,
           llm: Callable[[str, str], str]) -> dict:
    rows = [{"lever": lv.get("id"), "term": lv.get("term"), "label": lv.get("label"),
             "says": lv.get("says"), "values": lv.get("values"),
             "default": defaults.get(lv.get("id"))} for lv in levers or []]
    terms = [{"term": t.get("term"), "label": t.get("label"), "direction": t.get("direction"),
              "words": t.get("words")} for t in vocab or []]
    prompt = (f"Owner feedback: {words}\n\nLevers of this recipe:\n{json.dumps(rows)}\n\n"
              f"Vocabulary of the Module:\n{json.dumps(terms)}")
    doc = _parse(llm(prompt, _SYSTEM) or "")
    return {"changes": list(doc.get("changes") or []),
            "unmatched": [str(u) for u in doc.get("unmatched") or []]}


def validate_changes(changes: list, levers: list, harvest: dict, defaults: dict) -> list:
    """Keep only changes to real levers with a safe ``to`` (the lever's own
    values, else its first target's harvested bounds); a missing ``to`` is
    filled with the next safe step from the default."""
    by_id = {lv.get("id"): lv for lv in levers or []}
    out, seen = [], set()
    for c in changes or []:
        if not isinstance(c, dict):
            continue
        lv = by_id.get(c.get("lever"))
        if lv is None or lv["id"] in seen:
            continue
        direction = c.get("direction") if c.get("direction") in ("up", "down") else "unclear"
        row = harvest.get((lv.get("targets") or [None])[0])
        to = c.get("to")
        allowed = lv.get("values") if isinstance(lv.get("values"), list) else None
        if to is not None:
            bad = (allowed is not None and to not in allowed) or \
                (row is not None and value_fits(row, to) is not None)
            if bad:
                to = None
        if to is None:
            to = step_value(lv, direction, defaults.get(lv["id"]), row)
        seen.add(lv["id"])
        out.append({"lever": lv["id"], "term": lv.get("term"), "label": lv.get("label"),
                    "direction": direction, "from": defaults.get(lv["id"]), "to": to,
                    "why": str(c.get("why") or ""),
                    "confidence": float(c.get("confidence") or 0.5)})
    return out


def translate(words: str, recipe: dict, vocab: list, *,
              llm: Optional[Callable[[str, str], str]] = None) -> dict:
    """``{changes, unmatched, via}`` for ``words`` against the levers of one
    Recipe version (``recipe`` = a stored row: levers, harvest, settings,
    graph). ``via`` = llm | words | none. Never raises on an LLM failure."""
    from okuro.ai_models.levers.validate import lever_defaults

    levers = list(recipe.get("levers") or [])
    if not levers or not str(words or "").strip():
        return {"changes": [], "unmatched": _phrases(words), "via": "none"}
    harvest = {r.get("path"): r for r in recipe.get("harvest") or []}
    defaults = {lv.get("id"): (lever_defaults(lv, recipe) or {}).get("quick")
                for lv in levers}
    got: Optional[dict] = None
    via = "words"
    use_llm = os.environ.get(ENV, "llm").strip().lower() != "words"
    if use_llm:
        try:
            got = by_llm(words, levers, vocab, defaults, llm or _llm_default)
            via = "llm"
        except Exception as exc:  # noqa: BLE001 — the word list still answers
            log.info("lever translator: LLM unavailable (%s) — word list", exc)
            got = None
    changes = validate_changes((got or {}).get("changes") or [], levers, harvest, defaults)
    if not changes:
        got, via = by_words(words, levers, vocab), "words"
        changes = validate_changes(got["changes"], levers, harvest, defaults)
        for c, raw in zip(changes, got["changes"]):
            c["matched"] = raw.get("matched")
    unmatched = list((got or {}).get("unmatched") or [])
    return {"changes": changes, "unmatched": unmatched, "via": via if changes else "none"}


__all__ = ["ENV", "translate", "by_words", "by_llm", "validate_changes", "step_value"]
