# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The levers validator recipes.write runs (Recipe levers plan
#          74c10a6a §2c): every lever targets harvested ParamSpec paths, its
#          values stay inside the harvested bounds, its term is in the
#          Module's lever vocabulary, a negative-prompt lever is refused where
#          CFG <= 1, at most 7 levers, and `default` is never stored (it is
#          READ from the version's settings — lever_defaults).
#          Also the vocabulary row check (modules.lever_vocab).
# index: LEVER_KINDS / EFFECT_STATUSES / LEVER_FIELDS / VOCAB_FIELDS / KIND_HINTS
#        LeverError · check_vocab · check_levers · lever_defaults
# AGENT_HEADER_END -->
"""Validation of ``recipes.levers`` and ``modules.lever_vocab`` rows."""

from __future__ import annotations

import re
from typing import Any, Optional

from okuro.ai_models.levers.params import ParamSpecError, check_rows, parse_path, value_fits

LEVER_KINDS = ("setting", "prompt", "negative", "component")
#: harvested -> selected -> proven | no_effect -> curated
EFFECT_STATUSES = ("harvested", "selected", "proven", "no_effect", "curated")
LEVER_FIELDS = ("id", "term", "label", "says", "targets", "kind", "values", "interacts",
                "cost", "effect", "recommended")
MAX_LEVERS = 7
VOCAB_FIELDS = ("term", "label", "says", "direction", "words", "kind_hint")
KIND_HINTS = ("number", "choice", "toggle", "text")
_TERM = re.compile(r"^[a-z][a-z0-9_]*$")


class LeverError(ValueError):
    """A levers / vocabulary write the store refuses."""


def check_vocab(terms: Any) -> list[dict]:
    """``modules.lever_vocab``: a list of ``{term, label, says, direction,
    words[], kind_hint}``; terms unique snake_case ids."""
    if not isinstance(terms, list):
        raise LeverError("lever_vocab is a list of terms")
    out, seen = [], set()
    for t in terms:
        if not isinstance(t, dict):
            raise LeverError("a vocabulary term is an object")
        extra = set(t) - set(VOCAB_FIELDS)
        if extra:
            raise LeverError(f"term {t.get('term')!r}: unknown field(s) {sorted(extra)}")
        term = str(t.get("term") or "")
        if not _TERM.match(term):
            raise LeverError(f"term {term!r} is not a snake_case id")
        if term in seen:
            raise LeverError(f"term {term!r} listed twice")
        seen.add(term)
        for k in ("label", "says", "direction"):
            if not str(t.get(k) or "").strip():
                raise LeverError(f"term {term!r} needs {k}")
        words = t.get("words") or []
        if not isinstance(words, list) or not all(isinstance(w, str) for w in words):
            raise LeverError(f"term {term!r}: words is a list of strings")
        if t.get("kind_hint") not in KIND_HINTS:
            raise LeverError(f"term {term!r}: kind_hint is one of {', '.join(KIND_HINTS)}")
        out.append({k: t.get(k) for k in VOCAB_FIELDS} | {"words": list(words)})
    return out


def _values(lever: dict) -> list:
    v = lever.get("values")
    if v is None:
        return []
    if isinstance(v, list):
        return v
    if isinstance(v, dict) and set(v) <= {"min", "max", "step"}:
        return [x for x in (v.get("min"), v.get("max")) if x is not None]
    raise LeverError(f"lever {lever.get('id')!r}: values is a list or {{min, max, step}}")


def check_levers(levers: Any, *, harvest: list, vocab: list, negative_effective: dict
                 ) -> list[dict]:
    """Refuse levers the store cannot stand behind; return them normalised
    (effect.status defaults to ``selected``)."""
    if levers in (None, []):
        return []
    if not isinstance(levers, list):
        raise LeverError("levers is a list")
    if len(levers) > MAX_LEVERS:
        raise LeverError(f"a Recipe version carries at most {MAX_LEVERS} levers "
                         f"({len(levers)} given) — research picks 4-7")
    try:
        rows = {r["path"]: r for r in check_rows(harvest or [])}
    except ParamSpecError as exc:
        raise LeverError(f"harvest: {exc}") from exc
    if not rows:
        raise LeverError("levers need a harvest: target paths are checked against it")
    terms = {t.get("term") for t in (vocab or [])}
    if not terms:
        raise LeverError("this Module has no lever vocabulary — a lever maps to a term")
    out, ids = [], set()
    for lv in levers:
        if not isinstance(lv, dict):
            raise LeverError("a lever is an object")
        lid = str(lv.get("id") or "")
        if not _TERM.match(lid):
            raise LeverError(f"lever id {lid!r} is not a snake_case id")
        if lid in ids:
            raise LeverError(f"lever {lid!r} listed twice")
        ids.add(lid)
        if "default" in lv:
            raise LeverError(f"lever {lid!r}: default is read from the version's settings, "
                             f"never stored")
        extra = set(lv) - set(LEVER_FIELDS)
        if extra:
            raise LeverError(f"lever {lid!r}: unknown field(s) {sorted(extra)}")
        if lv.get("term") not in terms:
            raise LeverError(f"lever {lid!r}: term {lv.get('term')!r} is not in the Module's "
                             f"vocabulary ({', '.join(sorted(t for t in terms if t))})")
        kind = lv.get("kind") or "setting"
        if kind not in LEVER_KINDS:
            raise LeverError(f"lever {lid!r}: kind is one of {', '.join(LEVER_KINDS)}")
        if kind == "negative":
            dead = sorted(q for q, eff in (negative_effective or {}).items() if not eff)
            if dead or not negative_effective:
                raise LeverError(f"lever {lid!r}: a negative-prompt lever is inert where "
                                 f"CFG <= 1 ({', '.join(dead) or 'no CFG > 1 quality'})")
        targets = lv.get("targets")
        if not isinstance(targets, list) or not targets:
            raise LeverError(f"lever {lid!r}: targets names one or more harvested paths")
        for t in targets:
            try:
                parse_path(t)
            except ParamSpecError as exc:
                raise LeverError(f"lever {lid!r}: {exc}") from exc
            if t not in rows:
                raise LeverError(f"lever {lid!r}: target {t} is not in this version's harvest")
        for value in _values(lv):
            for t in targets:
                why = value_fits(rows[t], value)
                if why:
                    raise LeverError(f"lever {lid!r}: {why}")
        effect = dict(lv.get("effect") or {})
        effect.setdefault("status", "selected")
        if effect["status"] not in EFFECT_STATUSES:
            raise LeverError(f"lever {lid!r}: effect.status is one of "
                             f"{', '.join(EFFECT_STATUSES)}")
        for k in ("label", "says"):
            if not str(lv.get(k) or "").strip():
                raise LeverError(f"lever {lid!r} needs {k}")
        # W2 2.2 — a recommended value (model card, community) names its
        # source: {value, source} or a list of them; no source = no claim.
        rec = lv.get("recommended")
        if rec not in (None, {}, []):
            recs = rec if isinstance(rec, list) else [rec]
            if not all(isinstance(r, dict) and str(r.get("source") or "").strip()
                       for r in recs):
                raise LeverError(f"lever {lid!r}: recommended is {{value, source}} (or a "
                                 f"list of them) — every recommended value names its source")
        out.append({**{k: lv[k] for k in LEVER_FIELDS if k in lv}, "kind": kind,
                    "effect": effect})
    return out


def lever_defaults(lever: dict, recipe: dict) -> dict:
    """A lever's default per quality, READ (never stored) from the version:
    ``slot:<s>`` / ``runner:<k>`` / ``body:<k>`` -> ``settings[q][name]``,
    ``graph:<n>.<i>`` -> the stored graph's value; else the harvested default."""
    settings = recipe.get("settings") or {}
    harvest = {r.get("path"): r for r in recipe.get("harvest") or []}
    graph = recipe.get("graph") or {}
    target = (lever.get("targets") or [None])[0]
    if not target:
        return {}
    kind, parts = parse_path(target)
    from okuro.ai_models.recipes import QUALITIES

    out: dict = {}
    # the qualities the version has settings for — settings also carries
    # format_bounds, which is no quality (recipes.FORMAT_BOUNDS)
    for q in ([q for q in QUALITIES if q in settings] or ["quick"]):
        s = settings.get(q) or {}
        v: Optional[Any] = None
        if kind in ("slot", "runner", "body") and parts[-1].split(".")[-1] in s:
            v = s[parts[-1].split(".")[-1]]
        elif kind == "graph":
            v = ((graph.get(parts[0]) or {}).get("inputs") or {}).get(parts[1])
        if v is None:
            v = (harvest.get(target) or {}).get("default")
        out[q] = v
    return out


__all__ = ["LEVER_KINDS", "EFFECT_STATUSES", "LEVER_FIELDS", "MAX_LEVERS", "VOCAB_FIELDS",
           "KIND_HINTS", "LeverError", "check_vocab", "check_levers", "lever_defaults"]
