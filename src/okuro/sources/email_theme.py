# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: An okuro design system (design-engine kit) resolved into the flat,
#          concrete values an HTML email can carry inline — hex colours,
#          px sizes, numeric weights, one font stack. No CSS variables.
# index: class EmailTheme | def email_theme | def _rung
# AGENT_HEADER_END -->
"""Design system → email theme.

WHY A SECOND PROJECTION OF THE SAME ENGINE. The app consumes the engine as a
CSS sheet full of custom properties and classes. Email clients cannot: Gmail
strips ``<style>`` in many contexts and ignores ``var()``, Outlook desktop
renders with Word's engine. So the email gets the engine's RESOLVED values —
every number below is read from ``design_engine.api.resolved_model``, the same
computation the sheet is emitted from; nothing here invents a colour or a size.

Translucency is the one thing email cannot take, so every alpha step uses the
engine's own pre-blended ``over`` hex (the colour the step produces on that
ground) instead of ``rgba()``.

``ground`` picks which of the brand's two user-choice roots the email sits on
(light | dark). Light is the default: many clients force-invert dark mail, and
an inverted dark design is worse than a light one left alone.
"""

from __future__ import annotations

from dataclasses import dataclass, field

#: size band used for email — chosen by measurement: band M gives a 14 px body
#: and 18 px headline, the conventional email reading sizes
BAND = "M"


@dataclass(frozen=True)
class EmailTheme:
    kit: str
    ground: str
    background: str
    foreground: str
    muted: str            # secondary text (60 % ink, pre-blended)
    faint: str            # tertiary text / meta (30 % ink, pre-blended)
    separator: str
    border: str
    surface: str          # a card on the ground (5 % ink, pre-blended)
    accent_bg: str        # branded highlight
    accent_fg: str
    signals: dict = field(default_factory=dict)   # name -> (background, foreground)
    font_stack: str = "Arial, sans-serif"
    weight_title: int = 700
    weight_heading: int = 700
    weight_body: int = 400
    size_title: float = 28
    size_heading: float = 18
    size_body: float = 14
    size_meta: float = 12
    radius: float = 0
    border_px: float = 1


def _step(alt: dict, percent: float) -> str:
    """The alternate step closest to ``percent`` — its blended ``over`` hex."""
    steps = alt.get("steps") or []
    best = min(steps, key=lambda s: abs(float(s["percent"]) - percent))
    return best["over"]


def _rung(text: dict, name: str, fallback: float) -> float:
    try:
        return float(text[name])
    except (KeyError, TypeError, ValueError):
        return fallback


def email_theme(kit_id: str, ground: str = "light") -> EmailTheme:
    """Resolve ``kit_id`` through the design engine. Raises ValueError for an
    unknown kit or ground — a briefing must never silently fall back to an
    unstyled default the user did not choose."""
    from okuro.design_engine import store
    from okuro.design_engine.api import resolved_model

    try:
        brand = store.load(kit_id)
    except Exception as exc:  # noqa: BLE001 — store raises its own types
        known = ", ".join(sorted(k.get("id") for k in store.list_kits()))
        raise ValueError(f"unknown design system {kit_id!r} (known: {known})") from exc
    m = resolved_model(brand)
    root = next((r for r in m["roots"] if r["id"] == ground), None)
    if root is None:
        raise ValueError(f"ground must be one of {[r['id'] for r in m['roots'] if r.get('user_choice')]}")
    grounds = {g["key"]: g for g in m["grounds"]}
    p = grounds[root["key"]]["palette"]
    alt = p["alternate"]

    slots = {s["slot"]: int(s["numeric"]) for s in m["type"]["slots"]}
    weights = brand.weights if hasattr(brand, "weights") else None
    w = lambda role, default: slots.get(getattr(weights, role, None) or 0, default)  # noqa: E731

    text = m["sizes"]["text"].get(BAND) or {}
    family = m["type"].get("family")
    stack = m["type"].get("stack") or "Arial, sans-serif"
    font_stack = f"'{family}', {stack}" if family else stack

    sig_bg = p.get("signal_backgrounds") or {}
    sig_fg = p.get("signal_foregrounds") or {}
    return EmailTheme(
        kit=kit_id, ground=ground,
        background=p["background"], foreground=p["foreground"],
        muted=_step(alt, 60), faint=_step(alt, 30),
        separator=p["separator"]["over"], border=p["border_half"]["over"],
        surface=_step(alt, 5),
        accent_bg=p["highlight_branded_background"], accent_fg=p["highlight_branded_foreground"],
        signals={k: (sig_bg[k], sig_fg.get(k, p["foreground"])) for k in sig_bg},
        font_stack=font_stack,
        weight_title=w("titles", 700), weight_heading=w("headings", 700),
        weight_body=w("paragraphs", 400),
        size_title=_rung(text, "H5", 28), size_heading=_rung(text, "N3", 18),
        size_body=_rung(text, "N5", 14), size_meta=max(12.0, _rung(text, "N6", 12)),
        radius=float(brand.radius.outer("M")),
        border_px=float((m["border"]["weights"] or [{"px": 1}])[0]["px"]),
    )


__all__ = ["EmailTheme", "email_theme", "BAND"]
