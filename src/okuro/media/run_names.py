# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: RUN NAMES — a neutral fantasy name for each Made run (owner
#          2026-11-17: "the runs … shall not be named after the model names
#          … neutral fantasy names, that has something to do with the
#          prompt"). A name is a compound of a PREFIX (from the theme the
#          run's words point at: a beach -> Tide/Coral/Gull, a chess pawn ->
#          Rook/Gambit, a portrait -> Cameo/Locket) and a place-like SUFFIX
#          (-haven, -mere, -watch …): "Tidehaven", "Rookwatch", "Cameomere".
#          PRIVACY CONTRACT: a name is built ONLY from the curated words
#          below — never a word copied from the prompt, never a model's name
#          — so it is safe to show wherever Made lists runs. The prompt only
#          picks the theme. Deterministic (sha1 of the run key, no LLM, no
#          GPU): the same run keeps its name; names() hands out unique names
#          oldest first, so a new run never renames an older one.
# index:
#   THEMES / GENERIC / SUFFIXES   (the curated vocabulary)
#   def themes_of                 (the run's words -> its themes, best first)
#   def name                      (one run's name, avoiding names taken)
#   def names                     (unique names for many runs, oldest first)
# AGENT_HEADER_END -->
"""Run names: neutral fantasy names for Made runs, themed by their words."""

from __future__ import annotations

import hashlib
import re
from typing import Iterable, Optional

#: (theme, weight, words in a prompt that point at it, name prefixes). A
#: subject (what is shown) weighs more than an attribute (a colour, the
#: light), so "a red toy knight" is a toy before it is red.
THEMES: tuple[tuple[str, float, frozenset[str], tuple[str, ...]], ...] = (
    ("game", 2.0, frozenset("chess pawn pawns rook knight bishop queen king board game dice "
                            "card cards puzzle checkers".split()),
     ("Rook", "Gambit", "Knight", "Squire", "Ivory", "Ebon")),
    ("toy", 2.0, frozenset("toy toys figure figures figurine collectible vinyl chibi doll dolls "
                           "plush mascot puppet miniature mini stubby cute".split()),
     ("Thimble", "Pebble", "Acorn", "Button", "Tin", "Marble", "Whistle", "Bauble")),
    ("hero", 2.0, frozenset("hero heroes armour armor shield helmet visor cape sword warrior "
                            "weapon weapons battle emblem guard soldier superhero".split()),
     ("Shield", "Helm", "Banner", "Valor", "Aegis", "Oath")),
    ("people", 2.0, frozenset("woman women man men girl boy person people portrait face lady "
                              "child children couple character characters hair smile eyes skin "
                              "fashion dress family friends".split()),
     ("Cameo", "Locket", "Mirror", "Ribbon", "Lark", "Muse")),
    ("sea", 2.0, frozenset("sea ocean beach wave waves shore coast harbor harbour boat ship sail "
                           "island surf underwater fish coral lighthouse lake river".split()),
     ("Tide", "Brine", "Coral", "Gull", "Pearl", "Drift", "Salt", "Anchor")),
    ("forest", 2.0, frozenset("forest tree trees woods jungle leaf leaves garden flower flowers "
                              "plant plants moss grass meadow field park".split()),
     ("Fern", "Oak", "Willow", "Thorn", "Bramble", "Ivy", "Rowan", "Briar")),
    ("stone", 2.0, frozenset("mountain mountains hill hills cliff cliffs rock rocky stone canyon "
                             "valley desert sand dune dunes cave".split()),
     ("Stone", "Crag", "Flint", "Ridge", "Cairn", "Dune", "Slate")),
    ("winter", 2.0, frozenset("snow snowy winter ice icy frost frozen arctic glacier".split()),
     ("Frost", "Rime", "Snow", "Hoar", "Sleet", "Winter")),
    ("city", 2.0, frozenset("city street streets building buildings urban tower car cars robot "
                            "cyber cyberpunk futuristic machine train neon road bridge".split()),
     ("Iron", "Steel", "Gear", "Brass", "Copper", "Cog", "Chrome")),
    ("animal", 2.0, frozenset("cat cats dog dogs horse bird birds wolf fox lion dragon owl bear "
                              "deer animal animals rabbit bunny tiger butterfly".split()),
     ("Fox", "Wolf", "Raven", "Owl", "Hart", "Lynx", "Falcon", "Wren")),
    ("food", 2.0, frozenset("food cake coffee tea fruit bread cookie chocolate pizza cup mug "
                            "breakfast dinner apple".split()),
     ("Honey", "Spice", "Saffron", "Clove", "Cocoa", "Berry", "Mint")),
    ("music", 2.0, frozenset("music song songs voice beat piano guitar jazz drum drums sing "
                             "singing melody orchestra choir rhythm".split()),
     ("Lyre", "Chime", "Harp", "Echo", "Bell", "Reed", "Lute")),
    ("myth", 2.0, frozenset("castle magic wizard fairy medieval kingdom temple ruins ancient "
                            "fantasy elf mythical spell potion".split()),
     ("Rune", "Crown", "Myth", "Sigil", "Grail", "Fable")),
    ("word", 2.0, frozenset("text letter letters story poem write book books document logo "
                            "words title typography sign poster".split()),
     ("Ink", "Scroll", "Page", "Script", "Tome", "Glyph", "Quill")),
    ("home", 2.0, frozenset("room living house home interior window bed bedroom chair table sofa "
                            "lamp door kitchen".split()),
     ("Hearth", "Gable", "Lantern", "Cottage", "Mantel", "Ingle")),
    ("sky", 1.5, frozenset("sky cloud clouds storm wind rain fog mist misty flying".split()),
     ("Cloud", "Storm", "Mist", "Gale", "Thunder", "Zephyr", "Rain")),
    ("night", 1.5, frozenset("night moon moonlight star stars space galaxy planet cosmic "
                             "midnight nebula astronaut".split()),
     ("Moon", "Star", "Comet", "Astra", "Night", "Lumen")),
    ("fire", 1.5, frozenset("fire flame flames lava volcano burning candle ember embers torch "
                            "campfire".split()),
     ("Ember", "Cinder", "Flare", "Pyre", "Blaze", "Ash")),
    ("craft", 1.5, frozenset("glass plastic wooden clay ceramic marble sculpture statue object "
                             "product glossy embossed render".split()),
     ("Clay", "Forge", "Anvil", "Chisel", "Kiln", "Loom")),
    ("light", 1.0, frozenset("sun sunset sunrise golden gold dawn morning summer glowing warm "
                             "sunny daylight".split()),
     ("Dawn", "Sun", "Gold", "Amber", "Sol", "Aurum")),
    ("colour", 0.5, frozenset("red crimson scarlet blue azure green emerald purple violet pink "
                              "silver".split()),
     ("Scarlet", "Azure", "Verdant", "Violet", "Rose", "Silver")),
)

#: When the words point at no theme (or there are none: an upscale, a cutout).
GENERIC: tuple[str, ...] = ("Silver", "Hidden", "Far", "Lost", "Still", "Elder", "Wander", "Bright")

#: Place-like endings: every name is prefix + one of these.
SUFFIXES: tuple[str, ...] = (
    "fall", "haven", "mere", "hollow", "reach", "watch", "crest", "vale", "ford", "spire",
    "glen", "wick", "holm", "gard", "moor", "shire", "wood", "brook", "keep", "rest",
    "light", "song", "veil", "thorne", "field", "gate", "mark", "stead",
)

_NUMERALS = ("II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X")
_TOKEN = re.compile(r"[a-z]+")


def themes_of(words: Iterable[Optional[str]]) -> list[str]:
    """The themes the words point at, best first (weight x how many distinct
    prompt-word hits; ties in THEMES order). ``[]`` = none."""
    score: dict[str, float] = {}
    for text in dict.fromkeys(w.strip().lower() for w in words if isinstance(w, str) and w.strip()):
        tokens = set(_TOKEN.findall(text))
        for theme, weight, triggers, _ in THEMES:
            hits = len(tokens & triggers)
            if hits:
                score[theme] = score.get(theme, 0.0) + weight * hits
    order = {t[0]: i for i, t in enumerate(THEMES)}
    return sorted(score, key=lambda t: (-score[t], order[t]))


def _prefixes(theme: str) -> tuple[str, ...]:
    return next((t[3] for t in THEMES if t[0] == theme), GENERIC)


def _joins(prefix: str, suffix: str) -> bool:
    """A compound that reads: no doubled letter at the seam ("Rookkeep"), no
    word inside itself ("Thornthorne")."""
    p, s = prefix.lower(), suffix.lower()
    return p[-1] != s[0] and p not in s and s not in p


def _candidates(key: str, themes: list[str]):
    """Every name this run may take, in its own order: its themes best first,
    then the generic words; inside one, a place picked by the key's hash."""
    h = int(hashlib.sha1(key.encode("utf-8")).hexdigest(), 16)
    for theme in [*themes, None]:
        prefixes = _prefixes(theme) if theme else GENERIC
        for i in range(len(prefixes)):
            p = prefixes[(h + i) % len(prefixes)]
            for j in range(len(SUFFIXES)):
                s = SUFFIXES[(h // 7 + j) % len(SUFFIXES)]
                if _joins(p, s):
                    yield p + s


def name(key: str, words: Iterable[Optional[str]], taken: Optional[set[str]] = None) -> str:
    """The run's name: the first of its candidates nobody holds; when all are
    held, its first with a numeral ("Tidehaven II"). ``taken`` is not changed."""
    taken = taken or set()
    themes = themes_of(words)
    first: Optional[str] = None
    for cand in _candidates(key, themes):
        if first is None:
            first = cand
        if cand not in taken:
            return cand
    base = first or "Wanderhaven"
    for n in _NUMERALS:
        if f"{base} {n}" not in taken:
            return f"{base} {n}"
    i = len(_NUMERALS) + 2
    while f"{base} {i}" in taken:
        i += 1
    return f"{base} {i}"


def names(runs: Iterable[tuple[str, str, Iterable[Optional[str]]]]) -> dict[str, str]:
    """``{key: name}`` for ``(key, made_at, words)`` runs — unique, handed out
    oldest first (then by key), so a run made later never takes an older
    run's name away."""
    out: dict[str, str] = {}
    taken: set[str] = set()
    for key, _at, words in sorted(runs, key=lambda r: (str(r[1] or ""), str(r[0]))):
        n = name(key, words, taken)
        out[key] = n
        taken.add(n)
    return out


__all__ = ["GENERIC", "SUFFIXES", "THEMES", "name", "names", "themes_of"]
