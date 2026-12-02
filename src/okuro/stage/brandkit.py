# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Write a stage design kit (tokens.css + kit.json) from a brand's design
#   profile: the kit contract's colour tokens from the profile's palette, the type
#   classes of okuro's neutral kit, every installed upright face of the brand font
#   (fontconfig), and the brand logo when one is stored as SVG.
# index: write_kit | font_faces | _fc_list | palette_tokens | _mix | _css_weight
# AGENT_HEADER_END -->
"""A design kit generated from a brand, so a deck takes its reader's look without a
hand-made kit.

Input is a design profile as ``okuro.stack.resolve_brand`` returns it in its design
slot (``visual.palette`` and/or ``design_system``). The kit contract (builder.py) is
fixed: the same token names and type classes as the neutral kit, only the values
change. Values the profile does not give are mixed from its background and
foreground, so a sparse profile still yields every token.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from okuro.stage.builder import DEFAULT_KIT

MONO = 'ui-monospace, "SF Mono", "JetBrains Mono", Menlo, Consolas, monospace'
FALLBACK = '"Helvetica Neue", Helvetica, Arial, sans-serif'

# fontconfig weight -> CSS weight (fontconfig.h FC_WEIGHT_*)
_FC_WEIGHTS = {0: 100, 40: 200, 50: 300, 55: 350, 75: 400, 80: 400, 100: 500, 180: 600,
               200: 700, 205: 800, 210: 900, 212.5: 950, 215: 950}


def _hex(c: str) -> tuple[int, int, int] | None:
    m = re.fullmatch(r"#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})", (c or "").strip())
    if not m:
        return None
    h = m.group(1)
    h = "".join(x * 2 for x in h) if len(h) == 3 else h
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _mix(bg: str, fg: str, t: float) -> str:
    """``t`` of the way from ``bg`` to ``fg``, as #rrggbb."""
    a, b = _hex(bg), _hex(fg)
    if not a or not b:
        return fg
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(a, b))


def _luminance(c: str) -> float:
    rgb = _hex(c) or (0, 0, 0)
    return (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255


def palette_tokens(profile: dict[str, Any]) -> dict[str, str]:
    """The kit contract's colour tokens from a design profile."""
    ds = profile.get("design_system") or {}
    pal = (profile.get("visual") or {}).get("palette") or {}
    bgs, fgs, borders = pal.get("background") or {}, pal.get("foreground") or {}, pal.get("borders") or {}
    bg = bgs.get("base") or ds.get("background") or "#030303"
    fg = fgs.get("primary") or ds.get("foreground") or "#e8e8e8"
    accent = pal.get("accent") or (ds.get("accent_dark") if _luminance(bg) < .5 else ds.get("accent_light")) or fg
    r, g, b = _hex(accent) or (250, 250, 250)
    return {
        "--bg": bg, "--ink": fg,
        "--ink2": fgs.get("secondary") or _mix(bg, fg, .68),
        "--ink3": fgs.get("tertiary") or _mix(bg, fg, .45),
        "--ink4": borders.get("hover") or _mix(bg, fg, .24),
        "--line": borders.get("subtle") or _mix(bg, fg, .1),
        "--panel": bgs.get("subtle") or _mix(bg, fg, .04),
        "--panel2": _mix(bg, fg, .07),
        "--accent": accent, "--accent2": f"rgba({r}, {g}, {b}, .16)", "--accent3": f"rgba({r}, {g}, {b}, .5)",
    }


def _css_weight(fc: float) -> int:
    return _FC_WEIGHTS[min(_FC_WEIGHTS, key=lambda k: abs(k - fc))]


def _fc_list(family: str) -> str:
    """fontconfig's upright faces of ``family`` as ``file: families:weight=N`` lines ("" without fontconfig)."""
    if not shutil.which("fc-list"):
        return ""
    try:
        return subprocess.run(["fc-list", f"{family}:slant=0", "file", "weight", "family"],
                              capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def font_faces(family: str) -> list[dict[str, Any]]:
    """Every installed upright face of ``family``, one per CSS weight (fontconfig)."""
    if not family:
        return []
    faces: dict[int, Path] = {}
    for line in sorted(_fc_list(family).splitlines()):
        m = re.match(r"(.+?): (.*?):weight=([\d.]+)", line)
        if not m or Path(m.group(1)).suffix.lower() not in (".otf", ".ttf", ".woff", ".woff2"):
            continue
        if family.lower() not in m.group(2).lower():
            continue
        w = _css_weight(float(m.group(3)))
        p = Path(m.group(1))
        # Duplicate installs of one face (1Name.otf next to Name.otf): keep the shortest file name.
        if w not in faces or len(p.name) < len(faces[w].name):
            faces[w] = p
    return [{"family": family, "weight": w, "file": str(p)} for w, p in sorted(faces.items())]


def _type_classes() -> str:
    """The neutral kit's type classes and brand mark: the part of the contract that is not colour."""
    text = (DEFAULT_KIT / "tokens.css").read_text()
    return text[text.index("/* ---------- type ---------- */"):]


def write_kit(out_dir: str | Path, *, name: str, label: str, profile: dict[str, Any], rules: str = "",
              logo_svg: str | Path | None = None, logo_label: str = "") -> Path:
    """Write ``tokens.css`` + ``kit.json`` (and ``logo.svg``) into ``out_dir``; return it."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    vis = profile.get("visual") or {}
    family = (vis.get("typography") or {}).get("primary") or (profile.get("design_system") or {}).get("font") or ""
    fonts = font_faces(family)
    sans = (f'"{family}", ' if family else "") + FALLBACK
    tokens = palette_tokens(profile)
    scheme = "dark" if _luminance(tokens["--bg"]) < .5 else "light"
    # tokens.css is embedded in every deck the reader receives, so the brand's own rules (internal
    # notes) stay out of it: they go to kit.json, which the builder never embeds.
    head = (f"/* {label}: generated from the brand's design profile for okuro.stage. Kit contract as in okuro's "
            f"neutral kit; only the values are the brand's. */\n")
    body = ":root {\n" + "".join(f"  {k}: {v};\n" for k, v in tokens.items()) + \
        f"  --sans: {sans};\n  --mono: {MONO};\n  color-scheme: {scheme};\n}}\n\n"
    (out / "tokens.css").write_text(head + body + _type_classes())
    logo = None
    if logo_svg and Path(logo_svg).is_file() and Path(logo_svg).suffix.lower() == ".svg":
        shutil.copyfile(logo_svg, out / "logo.svg")
        logo = "logo.svg"
    meta = {"name": name, "label": label, "fonts": fonts, "logo": logo, "logo_label": logo_label if logo else "",
            "generated_from": "brand design profile", "rules": (rules or "").strip(),
            "warnings": [] if fonts or not family else [f"font {family!r} is not installed: decks fall back to {FALLBACK}"]}
    (out / "kit.json").write_text(json.dumps(meta, indent=1))
    return out
