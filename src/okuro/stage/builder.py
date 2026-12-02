# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Turn one authored deck folder + its beat sheet + a design kit into ONE
#   self-contained HTML file (fonts, tokens, runtime, icons and logo inlined), so it
#   opens with file:// and needs no server.
# index: Kit | load_kit | build | _fonts | _sprite | _logo | TIMING_MERGE
# AGENT_HEADER_END -->
"""Build a stage deck.

A **deck folder** holds only what is authored for this deck:

    deck.html   one ``<section class="scene" id="...">`` per scene of the beat sheet,
                same ids, same order (only the sections)
    deck.css    scene styles
    scenes.js   ``window.SCENES = { <id>: { render(u, el), tick(now, u, el), mark(u) } }``
    carry.js    optional ``window.CARRY``: one object that travels across scenes
    timing.js   optional ``window.TIMING = { <id>: [{ sfx, dur }, ...] }``
    icons.json  optional ``{ "<name>": "<icon id>" }`` from okuro's icon library

The **input folder** holds the beat sheet (``show.js``, ``const SHOW = [...]``) and
``meta.json`` (``title``, ``lang``). The beat sheet is never copied into a deck, so
speech, hints and beat counts stay exactly what the translation step wrote.

A **design kit** is a folder: ``tokens.css`` (the kit contract: colour and type
tokens, type classes, ``.brandmark``) and ``kit.json`` (fonts to embed, optional
logo). okuro ships the neutral ``okuro`` kit; brand kits live with their owner.
"""

from __future__ import annotations

import base64
import html as _html
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

ASSETS = Path(__file__).resolve().parent / "assets"
KITS = Path(__file__).resolve().parent / "kits"
DEFAULT_KIT = KITS / "okuro"

# Runtime order matters: util and the beat sheet first, the engine after the scenes it drives.
TIMING_MERGE = ("if (window.TIMING) SHOW.forEach(s => (TIMING[s.id] || []).forEach((t, i) => { const b = s.beats[i]; "
                "if (b && t) { if (t.sfx !== undefined) b.sfx = t.sfx; if (t.dur !== undefined) b.dur = t.dur; } }));")
_FONT_MIME = {".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf", ".otf": "font/otf"}


class StageError(ValueError):
    """A deck, input or kit that cannot be built as given."""


@dataclass
class Kit:
    root: Path
    name: str
    tokens: str
    fonts: list[dict] = field(default_factory=list)
    logo: Path | None = None
    logo_label: str = ""


def load_kit(kit_dir: str | Path | None = None) -> Kit:
    """Read a design kit folder (``tokens.css`` + ``kit.json``). Font and logo paths
    are relative to the kit folder unless absolute."""
    root = Path(kit_dir).expanduser().resolve() if kit_dir else DEFAULT_KIT
    if not (root / "tokens.css").is_file():
        raise StageError(f"design kit {root} has no tokens.css")
    meta = json.loads((root / "kit.json").read_text()) if (root / "kit.json").is_file() else {}
    fonts = []
    for f in meta.get("fonts") or []:
        p = Path(f["file"]).expanduser()
        p = p if p.is_absolute() else (root / p).resolve()
        if not p.is_file():
            raise StageError(f"design kit {root}: font file {p} not found")
        fonts.append({**f, "file": p})
    logo = None
    if meta.get("logo"):
        logo = (root / meta["logo"]).resolve()
        if not logo.is_file():
            raise StageError(f"design kit {root}: logo {logo} not found")
    return Kit(root=root, name=meta.get("name", root.name), tokens=(root / "tokens.css").read_text(),
               fonts=fonts, logo=logo, logo_label=meta.get("logo_label", ""))


def _fonts(kit: Kit) -> str:
    out = []
    for f in kit.fonts:
        p: Path = f["file"]
        mime = _FONT_MIME.get(p.suffix.lower(), "font/woff2")
        b64 = base64.b64encode(p.read_bytes()).decode()
        out.append(f"@font-face{{font-family:'{f['family']}';font-style:{f.get('style', 'normal')};font-display:block;"
                   f"font-weight:{f.get('weight', 400)};src:url(data:{mime};base64,{b64})}}")
    return "\n".join(out)


def _icon_dir() -> Path | None:
    try:
        from okuro.assets.icons.db import resolve_library_path
        return resolve_library_path() / "icons"
    except Exception:  # no icon library installed: decks without icons.json still build
        return None


def _sprite(deck: Path) -> str:
    f = deck / "icons.json"
    if not f.exists():
        return ""
    icons = _icon_dir()
    if icons is None:
        raise StageError("icons.json names icons, but no icon library is installed")
    out = []
    for name, icon_id in json.loads(f.read_text()).items():
        svg = icons / f"{icon_id}.svg"
        if not svg.is_file():
            raise StageError(f"icon {name!r}: {icon_id} is not in the icon library")
        inner = re.search(r"<svg[^>]*>(.*)</svg>", svg.read_text(), re.S).group(1).strip()
        out.append(f'<symbol id="i-{name}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
                   f'stroke-linecap="round" stroke-linejoin="round">{inner}</symbol>')
    return '<svg width="0" height="0" style="position:absolute" aria-hidden="true"><defs>' + "".join(out) + "</defs></svg>"


def _logo(kit: Kit) -> str:
    if kit.logo is None:
        return ""
    svg = re.sub(r'\s(width|height)="[\d.]+"', "", kit.logo.read_text().strip(), count=2)
    label = kit.logo_label.replace('"', "&quot;")
    return svg.replace("<svg ", f'<svg class="brandmark" role="img" aria-label="{label}" ', 1)


def scene_ids(show_js: str) -> list[str]:
    """Scene ids of a beat sheet, in order (each scene line starts with ``{ id: '...'``)."""
    return re.findall(r"^\s*\{ id: '([\w-]+)'", show_js, re.M)


def build(deck_dir: str | Path, input_dir: str | Path, kit_dir: str | Path | None = None,
          out: str | Path | None = None) -> Path:
    """Build ``<deck_dir>/index.html`` (or ``out``) and return its path."""
    deck, inp = Path(deck_dir).resolve(), Path(input_dir).resolve()
    kit = load_kit(kit_dir)
    meta = json.loads((inp / "meta.json").read_text())
    show = (inp / "show.js").read_text()
    scenes_html = (deck / "deck.html").read_text()
    want = scene_ids(show)
    have = re.findall(r'<section class="scene[^"]*" id="([\w-]+)"', scenes_html)
    if want != have:
        raise StageError(f"deck.html scenes {have} do not match {inp / 'show.js'} {want}")
    js = [("util.js", (ASSETS / "util.js").read_text()), ("show.js", show)]
    if (deck / "timing.js").exists():
        js.append(("timing.js", (deck / "timing.js").read_text() + "\n" + TIMING_MERGE))
    js.append(("sound.js", (ASSETS / "sound.js").read_text()))
    if (deck / "carry.js").exists():
        js.append(("carry.js", (deck / "carry.js").read_text()))
    js += [("scenes.js", (deck / "scenes.js").read_text()), ("engine.js", (ASSETS / "engine.js").read_text()),
           ("views.js", (ASSETS / "views.js").read_text())]
    html = (ASSETS / "shell.html").read_text()
    deck_css = (deck / "deck.css").read_text() if (deck / "deck.css").exists() else ""
    for key, val in (("/*TITLE*/", _html.escape(meta["title"])), ("/*FONTS*/", _fonts(kit)), ("/*TOKENS*/", kit.tokens),
                     ("/*STAGE*/", (ASSETS / "stage.css").read_text()), ("/*CSS*/", deck_css),
                     ("<!--ICONS-->", _sprite(deck)), ("<!--SCENES-->", scenes_html), ("<!--LOGO-->", _logo(kit)),
                     ("/*JS*/", "\n".join(f"// ---- {n} ----\n{t}" for n, t in js))):
        html = html.replace(key, val)
    html = html.replace('<html lang="en">', f'<html lang="{meta.get("lang", "en")}">', 1)
    target = Path(out).resolve() if out else deck / "index.html"
    target.write_text(html)
    return target
