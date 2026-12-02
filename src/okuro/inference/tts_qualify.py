# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The TTS qualifier — proves a downloaded voice model actually
#          SYNTHESISES speech on this host BEFORE first use, the speech
#          counterpart to the LLM activation probe and the image dry render.
#          One measured gate: a SYNTH PROBE — render a short clip through the
#          bundle's resolved engine and require non-silent, valid audio. The
#          engine family comes from the bundle's own ingest block (never a
#          per-model list); a family okuro has no registered engine for fails
#          LOUD with a reason, it never guesses. Registers into
#          inference.qualifiers, so activation dispatches tts bundles here with
#          no edit to activation.py (Phase 3A plug-in seam).
# index:
#   _PROBE_* / _SILENCE_RMS constants / _base / _fail / _pending / _persist
#   def _rms / def _valid_speech
#   def _default_synth       (render via the tts engine the bundle names)
#   def qualify_tts          (the probe: resolve engine -> synth -> validate)
#   def _accepts             (capability == "tts")
#   register_tts_qualifier   (called at import; wires into the registry)
# AGENT_HEADER_END -->
"""Qualify a downloaded TTS model by actually making it speak.

``qualify_tts`` is the tts entry in the per-capability qualifier registry
(:mod:`okuro.inference.qualifiers`). It answers one question with evidence: *if
a caller asks this voice model to speak right now, does real audio come out, or
does it fault / return silence?*

Flow (each step short-circuits to a stamped ``failed``/``pending`` with a
reason):

1. **Engine gate** — the bundle's ingest block
   (``prompting.tts.engine``) names the engine family. It MUST resolve to a
   registered TTS engine (:func:`okuro.peer.delivery.tts.engine_spec`). Unknown
   family / no engine → ``failed`` with a reason. No guess.
2. **Synth probe** — render a short fixed line through that engine and require
   the result to be **non-silent** audio (RMS above a floor) of non-zero
   duration. The real-time factor (wall / audio seconds) is measured.

The ``synth`` collaborator is injectable, so the whole probe runs in a unit
test with no GPU, no model download and no audio device — the test hands back a
canned ``(samples, sample_rate)`` and the qualifier's control flow is exercised
end to end.
"""

from __future__ import annotations

import logging
import time
from typing import Callable, Optional

from okuro.inference.activation import (ACTIVATED, FAILED, NEVER_FITS, PENDING, _now_iso,
                                        refusal_kind)
from okuro.inference.probe import QUALIFICATION_SCHEMA
from okuro.inference.qualifiers import Qualifier, invalidate_local_models, register

log = logging.getLogger("okuro.inference.tts_qualify")

#: A synth probe is proof-of-serving, not a real delivery: the shortest line
#: that still exercises the whole load → tokenize → synth → decode path.
_PROBE_TEXT = "Okuro voice check. One, two, three."
#: Below this RMS the clip is silence — the engine "ran" but produced no speech,
#: which is a serve failure, not a success (measured levels leave real speech
#: well above this; digital silence sits at ~0).
_SILENCE_RMS = 1e-4


def _accepts(bundle) -> bool:
    """This qualifier owns any tts-capability bundle."""
    return getattr(bundle, "capability", None) == "tts"


def _persist(bundle, q: dict, *, write: Callable) -> dict:
    bundle.qualification = q
    write(bundle)
    invalidate_local_models()
    return q


def _base(clock, *, tts: Optional[dict] = None) -> dict:
    stamp = {
        "schema": QUALIFICATION_SCHEMA,
        "activated": False,
        "state": FAILED,
        # A TTS engine may be the CPU floor (Kokoro) — VRAM is not a meaningful
        # measure here, so it is left None rather than reported as a guess.
        "measured_vram_gb": None,
        "at": _now_iso(clock),
        "error": None,
    }
    if tts is not None:
        stamp["tts"] = tts
    return stamp


def _fail(bundle, reason: str, *, write, clock, tts: Optional[dict] = None) -> dict:
    q = _base(clock, tts=tts)
    q["error"] = reason
    return _persist(bundle, q, write=write)


def _rms(samples) -> float:
    """RMS level of a clip; 0.0 for empty or unreadable audio."""
    try:
        import numpy as np

        x = np.asarray(samples, dtype="float32").reshape(-1)
        if not x.size:
            return 0.0
        return float(np.sqrt(np.mean(x.astype("float64") ** 2)))
    except Exception:  # noqa: BLE001 — a bad buffer is silence, not a crash
        return 0.0


def _tts_block(bundle) -> dict:
    """The ingested tts serving contract, or an empty dict."""
    return ((bundle.prompting or {}).get("tts") or {}) if bundle.prompting else {}


def _default_synth(bundle, text: str):
    """Render ``text`` through the TTS engine the bundle's ingest block names.

    Ties the qualifier to the data-driven resolver: a bundle qualifies only if
    :mod:`okuro.peer.delivery.tts` has a registered engine for its family, and
    the SAME resolver that will serve it does the rendering. Raises when the
    family has no registered engine (the caller turns that into a loud fail).
    """
    from okuro.peer.delivery import tts

    engine = _tts_block(bundle).get("engine")
    if tts.engine_spec(engine) is None:
        raise LookupError(
            f"no registered TTS engine for family {engine!r} — okuro cannot "
            f"serve this voice model yet")
    return tts.synth(text, engine=engine)


def qualify_tts(
    bundle,
    *,
    write: Callable,
    clock: Optional[Callable[[], float]] = None,
    synth: Optional[Callable] = None,
    probe_text: str = _PROBE_TEXT,
    stamp_pending: bool = True,
    **_ignore,
) -> dict:
    """Prove ``bundle`` synthesises speech; stamp and return its qualification.

    ``synth(bundle, text) -> (samples, sample_rate)`` is injectable (default
    :func:`_default_synth`, which routes through the tts engine resolver) so the
    probe runs with no GPU / model / audio device in a test.
    """
    block = _tts_block(bundle)
    engine = block.get("engine")
    declared_sr = block.get("sample_rate")

    # 1. Engine gate — the family MUST resolve to a registered engine. okuro
    #    will NOT guess a backend for an unknown voice model.
    if not engine:
        return _fail(
            bundle,
            "TTS bundle carries no engine family (ingest did not recognise this "
            "model) — okuro will not guess a synthesis backend.",
            write=write, clock=clock,
            tts={"servable": False, "engine": None, "sample_rate": declared_sr,
                 "measured": False})

    if synth is None:
        synth = _default_synth

    # 2. Synth probe — render a short clip; it must be non-silent, real audio.
    t0 = (clock or time.time)()
    try:
        samples, sr = synth(bundle, probe_text)
    except LookupError as exc:
        # No registered engine for this family: not servable here yet. A loud
        # fail with the reason, exactly like image's unknown-family path.
        return _fail(bundle, str(exc), write=write, clock=clock,
                     tts={"servable": False, "engine": engine,
                          "sample_rate": declared_sr, "measured": False})
    except Exception as exc:  # noqa: BLE001 — any synth error = not proven
        kind = refusal_kind(exc)
        if kind == "busy":            # the card was busy: a wait, not a verdict
            q = _base(clock)
            q.update({"state": PENDING, "reason": f"graphics card busy: {exc}"})
            if not stamp_pending:
                return {**q, "stamped": False}
            return _persist(bundle, q, write=write)
        if kind == NEVER_FITS:
            q = _base(clock)
            q.update({"error": f"does not fit: {exc}", "verdict": NEVER_FITS})
            return _persist(bundle, q, write=write)
        return _fail(bundle, f"synth probe failed: {exc}", write=write, clock=clock,
                     tts={"servable": False, "engine": engine,
                          "sample_rate": declared_sr, "measured": True})
    wall_s = round((clock or time.time)() - t0, 3)

    sr = int(sr or declared_sr or 0)
    rms = _rms(samples)
    n = len(samples) if samples is not None else 0
    audio_s = round(n / sr, 3) if sr else 0.0
    valid_speech = bool(n) and sr > 0 and rms > _SILENCE_RMS
    # Real-time factor: wall seconds per audio second (<1 = faster than realtime).
    rtf = round(wall_s / audio_s, 3) if audio_s > 0 else None

    tts_block = {
        "servable": valid_speech,
        "engine": engine,
        "sample_rate": sr or None,
        "rtf": rtf,
        "valid_speech": valid_speech,
        "audio_s": audio_s,
        "rms": round(rms, 5),
        # MEASURED: the synth probe actually ran and produced these samples.
        "measured": True,
    }

    if not valid_speech:
        why = ("produced no audio" if not n else
               f"produced silence (rms {rms:.2e} <= {_SILENCE_RMS:.0e})"
               if sr else "produced audio with no sample rate")
        return _fail(bundle, f"synth probe {why}", write=write, clock=clock,
                     tts=tts_block)

    q = _base(clock, tts=tts_block)
    q.update({"activated": True, "state": ACTIVATED})
    return _persist(bundle, q, write=write)


def register_tts_qualifier() -> None:
    """Wire the tts qualifier into the registry (called at import)."""
    register(Qualifier(name="tts", accepts=_accepts, run=qualify_tts, capabilities=("tts",)))


register_tts_qualifier()
