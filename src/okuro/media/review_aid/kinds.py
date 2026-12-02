# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: WHAT A REVIEWER CHECKS, per output kind — data, not code. One
#          table per kind ("what this output must get right" + where to look
#          + which measurement backs it), the kind of a Made item, and the
#          Module quality_checks this package can run automatically.
#          Extend a kind by adding rows; add a kind by adding a table and a
#          FAMILY entry. Nothing here knows a model.
# index: FAMILY | kind_of | CHECKLISTS | AUTO_CHECKS | ACCEPTANCE / ACCEPTANCE_KIND
#        (what the acceptance job checks per media kind, P3a) | checklist |
#        acceptance_checks
# AGENT_HEADER_END -->
"""Per-kind review checklists (owner decision 13677e0b, 2026-10-04)."""

from __future__ import annotations

from typing import Iterable, Optional

#: review kind -> measurement family (how its files are read and compared)
FAMILY = {
    "picture": "picture", "depth": "picture", "normal": "picture", "mask": "picture",
    "video": "video",
    "speech": "audio", "music": "audio", "audio": "audio",
    "3d": "3d",
    "text": "text",
}

#: Made item kind -> review kind (a derived picture names itself: picture_kind)
_MADE_KIND = {"picture": "picture", "clip": "video", "voice": "speech", "music": "music",
              "text": "text", "3d": "3d", "audio": "audio"}
#: Module output type -> review kind
_OUTPUT_KIND = {"image": "picture", "video": "video", "audio": "audio", "3d": "3d",
                "text": "text", "depth": "depth", "normal": "normal", "mask": "mask"}
#: Module capability -> the audio review kind its results are (Speak: tts)
_AUDIO_CAPS = {"tts": "speech", "music": "music"}


def kind_of(item: Optional[dict], module_output: str = "",
            capabilities: Iterable[str] = ()) -> str:
    """The review kind of one result: the Made item's own kind (a derived
    picture's ``picture_kind`` first), else the Module's output type, else
    ``picture``. A Module that says ``audio`` is refined by the item
    (speech / music), else by the Module's capabilities (tts / music)."""
    it = item or {}
    pk = str(it.get("picture_kind") or "")
    if pk in FAMILY:
        return pk
    k = _MADE_KIND.get(str(it.get("kind") or ""))
    out = _OUTPUT_KIND.get(str(module_output or ""), "")
    if out == "audio":
        out = next((_AUDIO_CAPS[c] for c in capabilities or () if c in _AUDIO_CAPS), out)
    if k and (not out or FAMILY.get(k) == FAMILY.get(out)):
        return k
    return out or k or "picture"


# Each row: id · check (what must be right, in plain words) · look (where to
# look in the comparison) · metric (the measurement that backs it, or "" =
# eyes only). A metric named here is computed by measure.py for that family.
CHECKLISTS: dict[str, list[dict]] = {
    "picture": [
        {"id": "asked", "check": "Shows what the words asked for — subject, count, setting",
         "look": "each cell against its row's words", "metric": ""},
        {"id": "anatomy", "check": "Hands, faces, limbs and objects are whole and plausible",
         "look": "zoom into faces and hands", "metric": ""},
        {"id": "sharp", "check": "Sharp where it should be — no mush or smear",
         "look": "fine detail (hair, text, edges)", "metric": "sharpness"},
        {"id": "exposure", "check": "Not blown out or crushed — highlights and shadows keep detail",
         "look": "bright skies, dark corners", "metric": "clipped_pct"},
        {"id": "artifacts", "check": "No seams, tiling, banding, stray text or watermarks",
         "look": "flat areas and borders", "metric": ""},
    ],
    "depth": [
        {"id": "order", "check": "Near is one tone, far the other — consistently, across the whole picture",
         "look": "subject vs background: the subject must stand out", "metric": "range_pct"},
        {"id": "outlines", "check": "Depth edges sit on the object outlines — no halo, bleed or offset",
         "look": "hair, shoulders, fingers against the background", "metric": "edge_agree"},
        {"id": "smooth", "check": "Smooth surfaces are smooth gradients — no banding, blocks or speckle",
         "look": "cheeks, walls, floor", "metric": "edge_strength"},
        {"id": "detail", "check": "Fine structures survive (hair strands, thin objects)",
         "look": "thin parts of the subject", "metric": ""},
        {"id": "invalid", "check": "Masked / invalid areas (sky, glass) are flat and expected — not holes in the subject",
         "look": "black or flat patches", "metric": "clipped_pct"},
    ],
    "normal": [
        {"id": "orientation", "check": "Colours encode direction consistently (same facing = same colour)",
         "look": "left vs right sides of the subject", "metric": ""},
        {"id": "outlines", "check": "Surface edges sit on the object outlines",
         "look": "silhouette against the background", "metric": "edge_agree"},
        {"id": "smooth", "check": "Curved surfaces change colour smoothly — no noise or facets",
         "look": "cheeks, round objects", "metric": "edge_strength"},
    ],
    "mask": [
        {"id": "cover", "check": "The whole subject is inside the mask — no missing parts",
         "look": "hands, hair, thin objects", "metric": "range_pct"},
        {"id": "edges", "check": "Edges follow the outline tightly — no halo of background",
         "look": "hair and soft edges", "metric": "edge_agree"},
        {"id": "holes", "check": "No holes inside the subject, no islands outside it",
         "look": "the middle of the subject, empty background", "metric": ""},
    ],
    "video": [
        {"id": "start", "check": "Starts from the given picture / matches the words",
         "look": "first frame of each strip vs the input", "metric": ""},
        {"id": "motion", "check": "Motion is plausible and actually happens — not a frozen still",
         "look": "first vs middle vs last frame", "metric": "motion"},
        {"id": "flicker", "check": "No flicker or brightness pumping between frames",
         "look": "play the clip; compare frame brightness", "metric": "flicker"},
        {"id": "identity", "check": "The subject stays the same person / object to the end",
         "look": "faces in the last frame", "metric": ""},
        {"id": "exposure", "check": "Not glowy or overexposed (a known Film weakness)",
         "look": "bright areas in the middle frame", "metric": "clipped_pct"},
        {"id": "length", "check": "Length is what was asked", "look": "duration column",
         "metric": "duration_s"},
    ],
    "speech": [
        {"id": "words", "check": "Every word is said, correctly pronounced, nothing added",
         "look": "listen with the words in front of you", "metric": ""},
        {"id": "natural", "check": "Natural rhythm and stress — not robotic, not rushed",
         "look": "listen", "metric": "duration_s"},
        {"id": "clean", "check": "No clicks, glitches, metallic buzz or clipping",
         "look": "spikes in the waveform", "metric": "clipped_pct"},
        {"id": "silence", "check": "No long gaps or cut-off endings", "look": "flat stretches in the waveform",
         "metric": "silence_pct"},
        {"id": "level", "check": "Loud enough and even across variants", "look": "loudness column",
         "metric": "rms_db"},
    ],
    "music": [
        {"id": "asked", "check": "Genre, mood and instruments match the words", "look": "listen",
         "metric": ""},
        {"id": "structure", "check": "Has a shape (intro, development, ending) — no abrupt cut",
         "look": "waveform envelope, last seconds", "metric": "duration_s"},
        {"id": "clean", "check": "No clipping, warble or garbled sections", "look": "spectrogram smears",
         "metric": "clipped_pct"},
        {"id": "level", "check": "Loudness is sensible and even across variants",
         "look": "loudness column", "metric": "rms_db"},
    ],
    "audio": [
        {"id": "asked", "check": "Sounds like what the words asked for", "look": "listen", "metric": ""},
        {"id": "clean", "check": "No clipping or glitches", "look": "waveform spikes",
         "metric": "clipped_pct"},
        {"id": "silence", "check": "No unintended silence", "look": "flat stretches",
         "metric": "silence_pct"},
    ],
    "3d": [
        {"id": "shape", "check": "The shape matches the input picture from the front AND makes sense from the side/back",
         "look": "the four views", "metric": ""},
        {"id": "whole", "check": "No missing parts, floating fragments or holes", "look": "side views",
         "metric": "faces"},
        {"id": "surface", "check": "Surfaces are clean — no spikes, lumps or noise", "look": "silhouette edges",
         "metric": ""},
    ],
    "text": [
        {"id": "answers", "check": "Does what was asked — complete, on topic", "look": "read each answer",
         "metric": ""},
        {"id": "true", "check": "Nothing made up; facts and names are right", "look": "names, numbers",
         "metric": ""},
        {"id": "form", "check": "Length and format fit the request", "look": "words column",
         "metric": "words"},
    ],
}

#: Module quality_checks this package can evaluate per file, by family:
#: check name -> (families it applies to, plain words)
AUTO_CHECKS = {
    "decodes": (("picture", "video", "audio", "3d", "text"), "the file opens"),
    "not_blank": (("picture", "video"), "not one flat tone"),
    "audible": (("audio", "video"), "has sound above the noise floor"),
    "min_faces": (("3d",), "the mesh has faces"),
    # okuro-produce P3a — the acceptance job's per-kind checks
    "not_noise": (("picture",), "a picture, not noise — neighbouring pixels agree"),
    "moves": (("video",), "the clip moves — not a frozen still"),
    "has_text": (("text",), "the answer has words"),
    "says_words": (("audio",), "a speech recognizer hears the words that were asked"),
}

#: What the ACCEPTANCE job (okuro.jobs.acceptance) checks on EVERY result,
#: per measurement family — at least one rule per media kind (okuro-produce
#: P3a). A review kind may add its own on top (ACCEPTANCE_KIND). The job adds
#: its own to every kind: the run made a file, the file is what the run
#: declared (no mismatch), the words the model got are the golden set's.
#: EVERY one of them must come back True — unknown is not accepted.
ACCEPTANCE = {
    "picture": ("decodes", "not_blank", "not_noise"),
    "video": ("decodes", "not_blank", "moves"),
    "audio": ("decodes", "audible"),
    "3d": ("decodes", "min_faces"),
    "text": ("decodes", "has_text"),
}
#: review kind -> the checks it adds to its family's (speech is heard)
ACCEPTANCE_KIND = {"speech": ("says_words",)}


def checklist(kind: str) -> list[dict]:
    """The rows for ``kind`` (a copy), falling back to its family's table."""
    rows = CHECKLISTS.get(kind) or CHECKLISTS.get(FAMILY.get(kind, ""), []) \
        or CHECKLISTS["picture"]
    return [dict(r) for r in rows]


def acceptance_checks(kind: str) -> list[str]:
    """The automatic checks an acceptance run of ``kind`` must pass."""
    fam = FAMILY.get(kind, "picture")
    return list(ACCEPTANCE.get(fam, ACCEPTANCE["picture"])) + list(ACCEPTANCE_KIND.get(kind, ()))


__all__ = ["ACCEPTANCE", "ACCEPTANCE_KIND", "AUTO_CHECKS", "CHECKLISTS", "FAMILY",
           "acceptance_checks", "checklist", "kind_of"]
