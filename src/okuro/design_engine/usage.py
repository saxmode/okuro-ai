# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The engine's USAGE answer — the owner's rulebook resolved against one
#   kit: page roles with their live values, element binding, templates, collapse
#   rules and the hierarchy lint. Rules live in rulebook.py; values in the kit.
# index: imports | def role_values | def hierarchy_lint | def usage
# AGENT_HEADER_END -->
"""What the engine's values are FOR, for one kit.

THE GAP (measured 2026-11-19): the engine answered "what is 14px under this kit
and why" and nothing answered "which element gets which role", so every page
picked sizes itself — 3,786 raw size utilities against 243 role uses, and 76 of
87 live views rendering ≥95% of their text at 10–16px.

THIS MODULE HOLDS NO RULE. Every rule — the seven page roles (each one of the
kit's app roles, `adapter.TYPE_ROLES`), the element binding, the role pairs that
touch, the templates, the collapse widths, the thresholds — is read from the
owner's rulebook (`rulebook.tables()`) on every call, so a rule he changes in
one place reaches every reader. What this module adds is the KIT: each role's
size, weight and case at a rung, and the hierarchy lint that measures whether
the kit's ladder can keep touching roles apart (≥2 of size · weight · ink ·
case), the way `colour.lint` measures contrast — a finding informs, never gates.
"""

from __future__ import annotations

from typing import Any

from . import rulebook, sizing
from .adapter import TYPE_ROLES, family_band, line_for
from .schema import TEXT_RUNGS, Brand


def role_values(brand: Brand, rung: str, tables: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """Each live page role resolved for one kit at one rung — read, not recomputed."""
    if rung not in TEXT_RUNGS:
        raise ValueError(f"unknown text rung {rung!r}; expected one of {TEXT_RUNGS}")
    t = tables or rulebook.tables()
    out: dict[str, dict[str, Any]] = {}
    for r in t["role"]:
        style, band = TYPE_ROLES[r["app_role"]]
        out[r["name"]] = {
            "app_role": r["app_role"],
            "px": round(sizing.text_size(brand, rung, style), 2),
            "family": brand.family_of(family_band(r["app_role"])).family,
            "weight": brand.band_weight(band),
            "case": brand.case.css(band),
            "line": line_for(r["app_role"]),
            "ink": r["ink"],
        }
    return out


def hierarchy_lint(brand: Brand, rung: str, tables: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """For each pair of roles that touch: which axes separate it, and is that enough."""
    t = tables or rulebook.tables()
    v = role_values(brand, rung, t)
    size_step = float(t["threshold"].get("size_step", 1.2))
    weight_step = int(t["threshold"].get("weight_step", 200))
    findings: list[dict[str, Any]] = []
    for p in t["pair"]:
        x, y = v[p["a"]], v[p["b"]]
        big, small = max(x["px"], y["px"]), min(x["px"], y["px"])
        ratio = round(big / small, 3) if small else None
        axes = []
        if ratio and ratio >= size_step:
            axes.append("size")
        if abs(int(x["weight"]) - int(y["weight"])) >= weight_step:
            axes.append("weight")
        if x["ink"] != y["ink"]:
            axes.append("ink")
        if x["case"] != y["case"]:
            axes.append("case")
        findings.append({"pair": [p["a"], p["b"]], "where": p.get("where", ""), "size_ratio": ratio,
                         "axes": axes, "ok": len(axes) >= 2, "kept_apart": bool(p.get("kept_apart"))})
    return findings


def usage(brand: Brand, rungs: tuple[str, ...] = ("XL", "L")) -> dict[str, Any]:
    """The rulebook resolved against one kit: roles, binding, templates, lint."""
    t = rulebook.tables()
    roles = {r["name"]: r for r in t["role"]}

    def css_for(role: str, ink: str | None) -> str:
        r = roles[role]
        if not ink or ink == r["ink"]:
            return r["css"]
        return f"type-{r['app_role']} text-{ink}"

    return {
        "kit": brand.id,
        "source": "rulebook (GET /api/design-engine/rulebook)",
        "page_roles": t["role"],
        "values": {rung: role_values(brand, rung, t) for rung in rungs},
        "binding": [{**b, "ink": b.get("ink") or roles[b["role"]]["ink"], "css": css_for(b["role"], b.get("ink"))}
                    for b in t["binding"]],
        "templates": {x["name"]: {"question": x["question"], "regions": x["regions"]} for x in t["template"]},
        "collapse": t["collapse"],
        "thresholds": t["threshold"],
        "hierarchy": {rung: hierarchy_lint(brand, rung, t) for rung in rungs},
        "rules": [x["text"] for x in t["rule"]],
    }
