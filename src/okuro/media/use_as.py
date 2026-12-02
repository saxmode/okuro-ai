# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: THE "use as" catalogue (okuro-studio v2, package S3ab; concept
#          report "okuro-studio, rethought" §3c) — the 24 roles a thing can
#          play on a Maker ("use it as …"), in plain words, in five families
#          (who, look, time, sound, words). A Module port's ``role`` is one of
#          these ids (recipes.check_ports); what a Recipe honours per role is
#          media/use_as_coverage. Pure data, no I/O — like ai_models/modes.py.
# index:
#   FAMILIES · HOW (EXACT / TWO_STEP / BY_WORDS / NONE, the badge ladder)
#   class UseAs (id, family, label, takes, shapes, words)
#   USE_AS (the catalogue, ordered) · LEGACY (old role words -> catalogue id)
#   def get / def ids / def canonical / def word_of / def catalogue
# AGENT_HEADER_END -->
"""The "use as" catalogue: what a thing can be used AS on a Maker.

Concept (report "okuro-studio, rethought", §2): *Take THIS → what's in it →
which part → USE IT AS → in THAT Maker*. This module is the fourth slot's
vocabulary. It is not a list of models and not a list of ports: a role says
what a thing does in a result ("the person", "the end frame", "the beat"),
whatever medium carries it.

Each entry:

* ``family`` — who | look | time | sound | words (the concept's §3c rows).
* ``label`` — the plain word a page shows.
* ``takes`` — the media of a thing that can BE this role as it is (the mode
  registry's input vocabulary, :data:`okuro.ai_models.modes.INPUT_TYPES`): a
  person comes as a picture or a clip, a voice as a sound or a clip.
* ``shapes`` — the result media this role can steer (a voice steers sound,
  never a silent picture). A role on a Maker whose result has none of these
  is not possible there.
* ``words`` — can a description carry it? True = a Recipe's translator can
  write it into the prompt ("by words", badge ladder §6a); False = only the
  thing itself can (an end frame, a melody, a depth outline).

The badge ladder (:data:`HOW`): ``exact`` (the model takes the role natively),
``two_step`` (okuro reads or cuts first, then feeds a model), ``by_words``
(okuro describes it, the Recipe writes it into the prompt), ``none`` (no
installed or allowed model can honour it).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from okuro.ai_models.modes import INPUT_TYPES

#: The five families, in the order a page lists them.
FAMILIES = ("who", "look", "time", "sound", "words")

#: The badge ladder, best first (concept report §6a; recipe_use_as.how).
EXACT, TWO_STEP, BY_WORDS, NONE = "exact", "two_step", "by_words", "none"
HOW = (EXACT, TWO_STEP, BY_WORDS, NONE)

#: Result media a role can steer — the media kinds a Module's output names
#: (recipes.output_parts: "audio+video" steers both).
RESULT_MEDIA = ("image", "video", "audio", "text", "3d")

_VISUAL = ("image", "video")


@dataclass(frozen=True)
class UseAs:
    """One role of the catalogue."""

    id: str
    family: str
    label: str
    takes: tuple[str, ...]
    shapes: tuple[str, ...]
    words: bool

    def to_dict(self) -> dict:
        return {"id": self.id, "family": self.family, "label": self.label,
                "takes": list(self.takes), "shapes": list(self.shapes), "words": self.words}


def _u(id, family, label, takes, shapes, words=True):
    return UseAs(id, family, label, tuple(takes), tuple(shapes), bool(words))


# ORDER IS MEANINGFUL: families in FAMILIES order, roles in the concept's
# order inside each — the order every page and every coverage answer uses.
USE_AS: tuple[UseAs, ...] = (
    # --- who and what --------------------------------------------------------
    _u("person", "who", "Person", ["image", "video"], _VISUAL),
    _u("outfit", "who", "Outfit", ["image", "video"], _VISUAL),
    _u("object", "who", "Object", ["image", "video", "3d"], (*_VISUAL, "3d")),
    _u("place", "who", "Place", ["image", "video"], _VISUAL),
    # --- look ----------------------------------------------------------------
    # style also steers music (genre words, S0-A3 atlas: Compose style by words)
    _u("style", "look", "Style", ["image", "video", "audio"], (*_VISUAL, "audio", "3d")),
    _u("colours", "look", "Colours", ["image", "video"], (*_VISUAL, "3d")),
    _u("light", "look", "Light", ["image", "video"], _VISUAL),
    _u("framing", "look", "Framing", ["image", "video"], _VISUAL),
    _u("pose", "look", "Pose", ["image", "video"], _VISUAL),
    # depth, outline, mask, pose skeleton — "the shape of it"; words cannot
    # carry an outline (atlas: none on every Maker that has only words)
    _u("shape", "look", "Shape", ["image", "video", "mask", "3d"], (*_VISUAL, "3d"),
       words=False),
    # --- time ----------------------------------------------------------------
    # the picture a result starts from: a clip's first frame, a repaint's base
    _u("start_frame", "time", "Start frame", ["image"], _VISUAL, words=False),
    _u("end_frame", "time", "End frame", ["image"], ("video",), words=False),
    _u("motion", "time", "Motion", ["video"], ("video",)),
    _u("camera_move", "time", "Camera move", ["video"], ("video",)),
    # how long and how fast: a clip's or a song's length; pacing inside a shot
    # by words
    _u("pace", "time", "Pace", ["video", "audio"], ("video", "audio")),
    # --- sound ---------------------------------------------------------------
    _u("voice", "sound", "Voice", ["audio", "video"], ("audio",)),
    _u("lines", "sound", "Lines", ["text", "audio", "video"], ("audio",)),
    _u("melody", "sound", "Melody", ["audio"], ("audio",), words=False),
    _u("rhythm", "sound", "Rhythm", ["audio", "video"], ("audio",)),
    _u("sound_bed", "sound", "Sound bed", ["audio", "video"], ("audio",)),
    _u("mood", "sound", "Mood", ["image", "video", "audio", "text"], RESULT_MEDIA),
    # --- words ---------------------------------------------------------------
    _u("topic", "words", "Topic", ["text"], RESULT_MEDIA),
    _u("tone", "words", "Tone", ["text", "audio"], ("image", "video", "audio", "text")),
    _u("text_on_screen", "words", "Text on screen", ["text"], _VISUAL),
)

_BY_ID: dict[str, UseAs] = {u.id: u for u in USE_AS}

#: Role words a Module port carried before this catalogue -> the catalogue id
#: they mean. ``last`` was the one role in code (recipes.ROLE_PORTS: flf2v's
#: second picture, 2026-10-07); migration recipe_use_as rewrote the stored
#: rows, this keeps an old export or caller working (recipes.check_ports
#: stores the catalogue id, never the old word).
LEGACY: dict[str, str] = {"last": "end_frame"}


def get(role_id: str) -> Optional[UseAs]:
    """The role ``role_id`` (an old word is read as its catalogue id)."""
    return _BY_ID.get(canonical(role_id) or "")


def ids() -> tuple[str, ...]:
    return tuple(u.id for u in USE_AS)


def canonical(role) -> Optional[str]:
    """The catalogue id ``role`` names — itself, or the id an old word
    (:data:`LEGACY`) means; None for anything else."""
    r = str(role or "").strip()
    r = LEGACY.get(r, r)
    return r if r in _BY_ID else None


def word_of(role) -> str:
    """The plain word of a role for a sentence ("end frame"), lower case;
    an unknown role is said as given."""
    u = get(role)
    return u.label.lower() if u else str(role or "")


def catalogue() -> dict:
    """The whole catalogue as GET /api/make/use-as answers it."""
    return {"families": list(FAMILIES), "how": list(HOW),
            "use_as": [u.to_dict() for u in USE_AS]}


def _check() -> None:
    """The catalogue's own invariants, checked at import: a typo in the data
    above fails every import loudly, never a page later."""
    problems = [p for p, ok in (
        ("use-as ids are unique", len(_BY_ID) == len(USE_AS)),
        ("every role is in a family", all(u.family in FAMILIES for u in USE_AS)),
        ("takes names input media", all(set(u.takes) <= set(INPUT_TYPES) for u in USE_AS)),
        ("shapes names result media",
         all(u.shapes and set(u.shapes) <= set(RESULT_MEDIA) for u in USE_AS)),
        ("a legacy word names a catalogue id", all(v in _BY_ID for v in LEGACY.values())),
    ) if not ok]
    if problems:
        raise ValueError(f"the use-as catalogue is broken: {', '.join(problems)}")


_check()

__all__ = ["BY_WORDS", "EXACT", "FAMILIES", "HOW", "LEGACY", "NONE", "RESULT_MEDIA",
           "TWO_STEP", "USE_AS", "UseAs", "canonical", "catalogue", "get", "ids", "word_of"]
