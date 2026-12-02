# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Test the BUILT-IN voice engines (Speak: the TTS roster; Listen:
#          faster-whisper) the way bundles are tested — one real round trip,
#          measured — so the ability map can call them Ready on evidence.
# index:
#   def qualify_builtin_voice   (speak a sentence per engine, hear it back, stamp)
#   def _wav_bytes           (float samples -> 16-bit WAV)
# AGENT_HEADER_END -->
"""Speak and Listen, tested with each other.

Each registered TTS engine that reports itself available renders one short
sentence through ITS OWN ``synth_line`` (not the ``synth`` seam, which falls
back to the floor engine on any fault — a pass must be the engine's own
audio). faster-whisper then transcribes that audio; the engine passes when the
transcript holds at least two of the sentence's key words. The recogniser
passes when it heard an engine with a word error rate of at most
``STT_WER_MAX`` against the sentence (p7: Listen's correctness bound). Stamps: ``tts:<engine>`` with the
real-time factor of the synthesis, ``stt:faster-whisper`` with the real-time
factor of the transcription — written beside the bundle store by
:func:`okuro.ai_models.abilities.write_builtin_stamp`.

Explicit only (``okuro models test-voice``). Never on a read path.
"""

from __future__ import annotations

import io
import logging
import time
from typing import Callable, Optional

log = logging.getLogger("okuro.inference.voice_qualify")

_SENTENCE = "Hello, this is a short voice test from okuro."
_KEY_WORDS = ("hello", "short", "voice", "test")
#: Listen passes only when it writes the test sentence down with at most this
#: word error rate (one wrong word in nine is 0.11; two is 0.22).
STT_WER_MAX = 0.15


def word_error_rate(reference: str, heard: str) -> float:
    """Word error rate: (substitutions + deletions + insertions) / reference
    words, over lower-cased words without punctuation (Levenshtein on words)."""
    import re

    ref = re.findall(r"[a-z0-9']+", (reference or "").lower())
    hyp = re.findall(r"[a-z0-9']+", (heard or "").lower())
    if not ref:
        return 0.0 if not hyp else 1.0
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        cur = [i] + [0] * len(hyp)
        for j, h in enumerate(hyp, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h))
        prev = cur
    return round(prev[-1] / len(ref), 3)


def _iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def _wav_bytes(samples, sr: int) -> bytes:
    import wave

    import numpy as np

    pcm = (np.clip(np.asarray(samples, dtype="float32"), -1.0, 1.0) * 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(sr))
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def _heard(text: str) -> int:
    low = (text or "").lower()
    return sum(1 for w in _KEY_WORDS if w in low)


def qualify_builtin_voice(*, engines: Optional[list[str]] = None, root=None,
                       tts_mod=None, transcribe: Optional[Callable[[bytes], str]] = None,
                       write: Optional[Callable[[str, dict], None]] = None,
                       clock: Callable[[], float] = time.monotonic,
                       wall: Callable[[], float] = time.time) -> dict:
    """Round-trip every available TTS engine through the recogniser; stamp both.

    Every collaborator is injectable (``tts_mod`` = the tts module,
    ``transcribe`` = bytes -> text, ``write`` = (engine_id, stamp) -> None).
    Returns ``{engine_id: stamp}``.
    """
    if tts_mod is None:
        from okuro.peer.delivery import tts as tts_mod
    if transcribe is None:
        from okuro.voice.whisper_cpu import transcribe_bytes

        def transcribe(audio: bytes) -> str:          # noqa: E306
            return transcribe_bytes(audio, language="en")
    if write is None:
        from okuro.ai_models.abilities import write_builtin_stamp

        def write(eid: str, stamp: dict) -> None:     # noqa: E306
            write_builtin_stamp(eid, stamp, root)

    names = engines or list(tts_mod.registered_engines())
    out: dict[str, dict] = {}
    stt_best: Optional[dict] = None
    stt_error = None
    for name in names:
        spec = tts_mod.engine_spec(name)
        eid = f"tts:{name}"
        if spec is None:
            continue
        try:
            if not spec.available():
                continue
        except Exception:  # noqa: BLE001
            continue
        stamp: dict = {"ok": False, "at": _iso(wall()), "engine": name}
        try:
            voice = tts_mod.role_voice("narrator", name)
            t0 = clock()
            samples, sr = spec.synth_line(_SENTENCE, voice=voice, speed=1.0,
                                          lang="en-us", role="narrator")
            synth_s = max(clock() - t0, 1e-6)
            audio_s = len(samples) / float(sr) if sr else 0.0
            if audio_s <= 0.2:
                raise RuntimeError(f"no audio ({audio_s:.2f} s)")
            stamp.update({"rtf": round(synth_s / audio_s, 3), "wall_s": round(synth_s, 2),
                          "audio_s": round(audio_s, 2), "sample_rate": int(sr)})
            wav = _wav_bytes(samples, sr)
        except Exception as exc:  # noqa: BLE001 — the engine failed its own test
            stamp["error"] = f"synthesis failed: {exc}"[:300]
            write(eid, stamp)
            out[eid] = stamp
            continue
        try:
            t1 = clock()
            heard = transcribe(wav)
            stt_s = max(clock() - t1, 1e-6)
        except Exception as exc:  # noqa: BLE001 — the recogniser failed, not the voice
            stt_error = f"transcription failed: {exc}"[:300]
            stamp["error"] = "not verified: " + stt_error
            write(eid, stamp)
            out[eid] = stamp
            continue
        hits = _heard(heard)
        stamp["heard"] = heard[:120]
        stamp["ok"] = hits >= 2
        if not stamp["ok"]:
            stamp["error"] = f"speech not recognisable: heard {heard[:80]!r}"
        write(eid, stamp)
        out[eid] = stamp
        wer = word_error_rate(_SENTENCE, heard)
        if stamp["ok"] and wer <= STT_WER_MAX:
            s = {"ok": True, "at": _iso(wall()), "rtf": round(stt_s / stamp["audio_s"], 3),
                 "wall_s": round(stt_s, 2), "heard": heard[:120], "reference": name,
                 "wer": wer, "wer_max": STT_WER_MAX}
            if stt_best is None or s["rtf"] < stt_best["rtf"]:
                stt_best = s
        elif stamp["ok"] and stt_error is None:
            stt_error = f"heard with word error rate {wer} (at most {STT_WER_MAX}): {heard[:80]!r}"
    if stt_best is not None:
        write("stt:faster-whisper", stt_best)
        out["stt:faster-whisper"] = stt_best
    elif stt_error:
        s = {"ok": False, "at": _iso(wall()), "error": stt_error}
        write("stt:faster-whisper", s)
        out["stt:faster-whisper"] = s
    return out


__all__ = ["STT_WER_MAX", "qualify_builtin_voice", "word_error_rate"]
