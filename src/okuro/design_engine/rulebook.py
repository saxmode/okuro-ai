# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: THE RULEBOOK — the owner's design USAGE rules as data: one editable,
#   versioned source that the usage API, the roles, the component catalogue and
#   the layout library all read live. Values stay in the kits; meaning lives here.
# index: imports | KINDS | paths | def default_rules | def current | def get |
#   def set_rule | def revert | def history | def tables | errors
# AGENT_HEADER_END -->
"""The owner's design rules, as data.

WHY IT EXISTS (owner decision A, 2026-11-20). The usage rules — which type role
an element takes, which regions a template has, where a pane collapses, what a
component is for — lived in five places: Python constants, the okuro-ui-designer
role's prose, the okuro-web component manifest, a static library page and an
old doctrine report. Changing his mind meant editing all five, and the copies
drifted (the role's colour table was wrong within three weeks).

ONE SOURCE, TWO LAYERS, LIKE THE KITS:

- the SHIPPED default — ``defaults/rulebook.json`` in this package, git-tracked
  (a subfolder: the package top level must hold no JSON, the kit-leak guard);
- the OWNER's edits — ``~/.okuro/design-engine/rulebook.json``, a map of rule id
  to {value, reason, ruled_by, ruled_at}; a rule he never touched reads the
  default, so a shipped improvement still reaches him;
- the HISTORY — ``rulebook.history.jsonl`` beside it, append-only: every set,
  retire and revert with the old value, so a change of mind is reversible and
  the reason survives.

Every consumer reads `current()` / `tables()` at call time. Nothing copies.

A rule is ``{id, kind, value}``. The id is ``<kind>.<slug>``; the kind fixes the
value's shape, checked by `_validate` — and the whole book is re-checked after
every write, so a binding can never point at a role that no longer exists.
A value of ``None`` RETIRES a rule (it drops out of every table); `revert`
returns it to the shipped default.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from okuro.db.engine import okuro_home

from .adapter import TYPE_ROLES

KINDS = ("role", "binding", "pair", "template", "collapse", "threshold", "rule", "component")
INKS = ("fg", "fg-muted")
DEFAULT_FILE = Path(__file__).parent / "defaults" / "rulebook.json"
ENV_PATH = "OKURO_DESIGN_ENGINE_DIR"  # the same override the kit store honours
_ID = re.compile(r"^(?P<kind>[a-z]+)\.(?P<slug>[a-z0-9]+(?:[-_][a-z0-9]+)*)$")


class RuleError(ValueError):
    """A write that would leave the rulebook inconsistent, or an unknown rule."""


# ── paths ──────────────────────────────────────────────────────────────────
def _root() -> Path:
    override = os.environ.get(ENV_PATH)
    return Path(override) if override else okuro_home() / "design-engine"


def overrides_path() -> Path:
    return _root() / "rulebook.json"


def history_path() -> Path:
    return _root() / "rulebook.history.jsonl"


def slug(text: str) -> str:
    """The id half of a rule from a human label: 'row title' -> 'row-title'."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


# ── read ───────────────────────────────────────────────────────────────────
def default_rules() -> list[dict[str, Any]]:
    """The shipped rules, in their authored order."""
    return json.loads(DEFAULT_FILE.read_text(encoding="utf-8"))["rules"]


def _overrides() -> dict[str, dict[str, Any]]:
    p = overrides_path()
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:  # a hand-edited file must not take the UI down
        raise RuleError(f"{p} is not valid JSON: {exc}") from exc
    return data if isinstance(data, dict) else {}


def current(*, include_retired: bool = False) -> list[dict[str, Any]]:
    """Every rule as it stands now: default merged with the owner's edits."""
    defaults = default_rules()
    over = _overrides()
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for d in defaults:
        rid = d["id"]
        seen.add(rid)
        o = over.get(rid)
        row = {"id": rid, "kind": d["kind"], "value": d["value"], "default": d["value"],
               "overridden": o is not None, "reason": d.get("reason"), "ruled_by": None, "ruled_at": None}
        if o is not None:
            row.update(value=o.get("value"), reason=o.get("reason"),
                       ruled_by=o.get("ruled_by"), ruled_at=o.get("ruled_at"))
        out.append(row)
    for rid, o in over.items():  # rules the owner ADDED
        if rid in seen:
            continue
        m = _ID.match(rid)
        out.append({"id": rid, "kind": m["kind"] if m else "?", "value": o.get("value"), "default": None,
                    "overridden": True, "reason": o.get("reason"), "ruled_by": o.get("ruled_by"),
                    "ruled_at": o.get("ruled_at")})
    return out if include_retired else [r for r in out if r["value"] is not None]


def get(rule_id: str) -> dict[str, Any]:
    for r in current(include_retired=True):
        if r["id"] == rule_id:
            return r
    raise RuleError(f"no rule {rule_id!r}")


def history(limit: int = 50) -> list[dict[str, Any]]:
    p = history_path()
    if not p.is_file():
        return []
    lines = p.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines[-limit:] if line.strip()][::-1]


# ── validation ─────────────────────────────────────────────────────────────
def _need(cond: bool, msg: str) -> None:
    if not cond:
        raise RuleError(msg)


def _validate(kind: str, value: Any, rule_id: str) -> None:
    if value is None:  # retiring is always shape-valid; integrity is checked on the whole book
        return
    if kind == "role":
        _need(isinstance(value, dict), f"{rule_id}: a role is an object")
        _need(value.get("app_role") in TYPE_ROLES, f"{rule_id}: app_role must be one of {sorted(TYPE_ROLES)}")
        _need(value.get("ink") in INKS, f"{rule_id}: ink must be one of {INKS}")
        _need(isinstance(value.get("use"), str) and value["use"].strip(), f"{rule_id}: say what the role is for (use)")
    elif kind == "binding":
        _need(isinstance(value, dict) and isinstance(value.get("element"), str), f"{rule_id}: a binding names its element")
        _need(isinstance(value.get("role"), str), f"{rule_id}: a binding names a role")
        _need(value.get("ink") in (None, *INKS), f"{rule_id}: ink must be null or one of {INKS}")
    elif kind == "pair":
        _need(isinstance(value, dict) and isinstance(value.get("a"), str) and isinstance(value.get("b"), str),
              f"{rule_id}: a pair names roles a and b")
    elif kind == "template":
        _need(isinstance(value, dict) and isinstance(value.get("question"), str), f"{rule_id}: a template states its question")
        regions = value.get("regions")
        _need(isinstance(regions, list) and regions and all(isinstance(x, str) and x.strip() for x in regions),
              f"{rule_id}: a template lists its regions")
    elif kind == "collapse":
        _need(isinstance(value, dict) and isinstance(value.get("rule"), str), f"{rule_id}: a collapse rule says what collapses")
        _need(isinstance(value.get("below_px"), int) and 200 <= value["below_px"] <= 4000,
              f"{rule_id}: below_px is a pane width between 200 and 4000")
    elif kind == "threshold":
        _need(isinstance(value, (int, float)) and value > 0, f"{rule_id}: a threshold is a positive number")
    elif kind == "rule":
        _need(isinstance(value, dict) and isinstance(value.get("text"), str) and value["text"].strip(),
              f"{rule_id}: a rule has text")
    elif kind == "component":
        _need(isinstance(value, dict) and all(isinstance(value.get(k), str) for k in ("when", "never", "tune")),
              f"{rule_id}: a component rule has when, never and tune")


def _check_integrity(rules: list[dict[str, Any]]) -> None:
    """Re-checked after every write: no reference may dangle."""
    live = [r for r in rules if r["value"] is not None]
    roles = {r["id"].split(".", 1)[1] for r in live if r["kind"] == "role"}
    _need(bool(roles), "the rulebook must keep at least one type role")
    for r in live:
        v = r["value"]
        if r["kind"] == "binding":
            _need(v["role"] in roles, f"{r['id']}: binds to role {v['role']!r}, which is not a live role")
        if r["kind"] == "pair":
            _need(v["a"] in roles and v["b"] in roles, f"{r['id']}: names a role that is not live")


# ── write ──────────────────────────────────────────────────────────────────
def _write(over: dict[str, dict[str, Any]], event: dict[str, Any]) -> None:
    root = _root()
    root.mkdir(parents=True, exist_ok=True)
    tmp = overrides_path().with_suffix(".json.tmp")
    tmp.write_text(json.dumps(over, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(overrides_path())
    with history_path().open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + "\n")


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def set_rule(rule_id: str, value: Any, *, reason: str, ruled_by: str) -> dict[str, Any]:
    """Set (or, with ``value=None``, retire) one rule. A reason is required:
    the history is how a later reader learns why the rule is what it is."""
    m = _ID.match(rule_id or "")
    _need(bool(m), f"rule id {rule_id!r} must be '<kind>.<slug>'")
    kind = m["kind"]
    _need(kind in KINDS, f"unknown kind {kind!r}; the kinds are {KINDS}")
    _need(bool(reason and reason.strip()), "a rule change needs a reason")
    _need(bool(ruled_by and ruled_by.strip()), "a rule change names who ruled it")
    _validate(kind, value, rule_id)
    before = {r["id"]: r for r in current(include_retired=True)}
    old = before.get(rule_id)
    over = _overrides()
    stamp = _now()
    over[rule_id] = {"value": value, "reason": reason.strip(), "ruled_by": ruled_by.strip(), "ruled_at": stamp}
    after = [dict(r) for r in before.values()]
    if old is None:
        after.append({"id": rule_id, "kind": kind, "value": value})
    else:
        for r in after:
            if r["id"] == rule_id:
                r["value"] = value
    _check_integrity(after)
    _write(over, {"at": stamp, "action": "retire" if value is None else ("add" if old is None else "set"),
                  "id": rule_id, "old": None if old is None else old["value"], "new": value,
                  "reason": reason.strip(), "ruled_by": ruled_by.strip()})
    return get(rule_id)


def revert(rule_id: str, *, reason: str, ruled_by: str) -> dict[str, Any]:
    """Drop the owner's edit; the rule reads its shipped default again."""
    over = _overrides()
    _need(rule_id in over, f"{rule_id!r} has no edit to revert")
    _need(bool(reason and reason.strip()), "a revert needs a reason")
    old = get(rule_id)
    defaults = {d["id"] for d in default_rules()}
    rest = {k: v for k, v in over.items() if k != rule_id}
    after = [dict(r) for r in current(include_retired=True)]
    if rule_id in defaults:
        dv = next(d["value"] for d in default_rules() if d["id"] == rule_id)
        for r in after:
            if r["id"] == rule_id:
                r["value"] = dv
    else:
        after = [r for r in after if r["id"] != rule_id]
    _check_integrity(after)
    stamp = _now()
    _write(rest, {"at": stamp, "action": "revert", "id": rule_id, "old": old["value"],
                  "new": None if rule_id not in defaults else old["default"],
                  "reason": reason.strip(), "ruled_by": ruled_by.strip()})
    return get(rule_id) if rule_id in defaults else {"id": rule_id, "removed": True}


# ── tables: the shape consumers read ─────────────────────────────────────────
def tables() -> dict[str, Any]:
    """The live rulebook, grouped by kind, in authored order."""
    t: dict[str, Any] = {k: [] for k in KINDS}
    for r in current():
        name = r["id"].split(".", 1)[1]
        t[r["kind"]].append({"name": name, **r["value"]} if isinstance(r["value"], dict)
                            else {"name": name, "value": r["value"]})
    t["threshold"] = {x["name"]: x["value"] for x in t["threshold"]}
    return t
