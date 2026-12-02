# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: CURATION at the keep gate (Recipe levers plan 74c10a6a §3 step 4,
#          wave W2 package 2.5): the owner keeps / renames / drops the levers
#          research proposed. Pure functions — no store, no gate: parse the
#          owner's words or the gate answer's structured `levers` field into
#          one curation dict, check it against the version's levers, and
#          apply it. Curation may only REMOVE levers and change their words
#          (label / says / vocabulary term) + effect status; it never touches
#          targets, values, settings or the graph — so a curated tested
#          version still runs exactly as tested (recipes.curate_levers relies
#          on that). `term` is how the owner takes up the sweep's "acts like:
#          <term>" proposal; the store's validator checks the Module vocab.
# index: CurationError · CURATION_KEYS · parse_curation (owner words) ·
#        normalize (structured field) · check (ids exist) · apply_curation
# AGENT_HEADER_END -->
"""Lever curation (plan §3 step 4)."""

from __future__ import annotations

import re
from typing import Any, Optional

#: ``keep`` = exactly these (the rest dropped) · ``drop`` = these out ·
#: ``rename`` = {id: new label} · ``says`` = {id: new plain sentence} ·
#: ``term`` = {id: vocabulary term} (the sweep's "acts like" proposal)
CURATION_KEYS = ("keep", "drop", "rename", "says", "term")
_TEXT_KEYS = ("rename", "says", "term")
#: a lever the sweep found inert is not offered unless the owner keeps it
HIDDEN_STATUSES = ("no_effect",)


class CurationError(ValueError):
    """A curation the store cannot apply (unknown lever, malformed field)."""


_LINE = re.compile(r"^\s*(keep|drop|rename|says|term)\s*(?:levers?)?\s*:\s*(.+)$", re.I)


def parse_curation(text: Optional[str]) -> dict:
    """Curation lines in the owner's answer, one per line or ``;``-free
    segment: ``drop: steps, shift`` · ``keep: motion, camera`` ·
    ``rename: motion = Movement, camera = Camera move`` ·
    ``term: speed_boost = motion``. Words that are not
    such a line are left alone (they stay the rationale). ``{}`` = none."""
    out: dict = {}
    for raw in str(text or "").splitlines():
        m = _LINE.match(raw)
        if not m:
            continue
        key, rest = m.group(1).lower(), m.group(2)
        if key in ("keep", "drop"):
            ids = [s.strip() for s in re.split(r"[,\s]+", rest) if s.strip()]
            out.setdefault(key, [])
            out[key] += [i for i in ids if i not in out[key]]
        else:
            pairs = out.setdefault(key, {})
            for part in rest.split(","):
                lid, sep, new = part.partition("=")
                if sep and lid.strip() and new.strip():
                    pairs[lid.strip()] = new.strip()
    return out


def normalize(curation: Any) -> dict:
    """The structured ``levers`` field of a gate answer, checked for shape."""
    if curation in (None, {}, ""):
        return {}
    if not isinstance(curation, dict):
        raise CurationError("levers curation is an object {keep|drop: [ids], "
                            "rename|says|term: {id: text}}")
    extra = set(curation) - set(CURATION_KEYS)
    if extra:
        raise CurationError(f"levers curation: unknown field(s) {sorted(extra)}")
    out: dict = {}
    for key in ("keep", "drop"):
        v = curation.get(key)
        if v is None:
            continue
        if not isinstance(v, list) or not all(isinstance(i, str) for i in v):
            raise CurationError(f"levers curation: {key} is a list of lever ids")
        out[key] = list(dict.fromkeys(v))
    for key in _TEXT_KEYS:
        v = curation.get(key)
        if v is None:
            continue
        if not isinstance(v, dict) or not all(isinstance(t, str) and t.strip()
                                              for t in v.values()):
            raise CurationError(f"levers curation: {key} maps lever id -> text")
        out[key] = {str(k): str(t).strip() for k, t in v.items()}
    if "keep" in out and "drop" in out and set(out["keep"]) & set(out["drop"]):
        raise CurationError("levers curation: a lever is both kept and dropped")
    return out


def merge(structured: dict, words: dict) -> dict:
    """The structured field wins per key; words fill what it leaves out."""
    return {**words, **structured}


def check(levers: list, curation: dict) -> None:
    """Every id the curation names is a lever of this version."""
    ids = {lv.get("id") for lv in levers or []}
    named = set(curation.get("keep") or []) | set(curation.get("drop") or []) \
        | set(curation.get("rename") or {}) | set(curation.get("says") or {}) \
        | set(curation.get("term") or {})
    unknown = sorted(named - ids)
    if unknown:
        raise CurationError(f"levers curation names {', '.join(unknown)} — this version's "
                            f"levers are {', '.join(sorted(i for i in ids if i)) or 'none'}")


def apply_curation(levers: list, curation: Optional[dict]) -> tuple[list, dict]:
    """``(curated levers, report)``. No curation = keep every lever the sweep
    did not find inert. A kept lever gets ``effect.status = curated`` and
    remembers what it was before in ``effect.before_curation`` (proven ·
    selected …), so the proof survives the owner's tick."""
    cur = curation or {}
    check(levers, cur)
    keep = set(cur["keep"]) if "keep" in cur else None
    drop = set(cur.get("drop") or [])
    out, kept, dropped, renamed, retermed = [], [], [], [], []
    for lv in levers or []:
        lid = lv.get("id")
        status = str((lv.get("effect") or {}).get("status") or "selected")
        if keep is not None:
            wanted = lid in keep
        else:
            wanted = lid not in drop and status not in HIDDEN_STATUSES
        if not wanted:
            dropped.append(lid)
            continue
        new = {**lv, "effect": dict(lv.get("effect") or {})}
        if status != "curated":
            new["effect"]["before_curation"] = status
        new["effect"]["status"] = "curated"
        if lid in (cur.get("rename") or {}):
            new["label"] = cur["rename"][lid]
            renamed.append(lid)
        if lid in (cur.get("says") or {}):
            new["says"] = cur["says"][lid]
        if lid in (cur.get("term") or {}) and cur["term"][lid] != lv.get("term"):
            new["effect"]["term_before"] = lv.get("term")
            new["term"] = cur["term"][lid]
            retermed.append(lid)
        out.append(new)
        kept.append(lid)
    return out, {"kept": kept, "dropped": dropped, "renamed": renamed, "retermed": retermed}


__all__ = ["CURATION_KEYS", "HIDDEN_STATUSES", "CurationError", "parse_curation",
           "normalize", "merge", "check", "apply_curation"]
