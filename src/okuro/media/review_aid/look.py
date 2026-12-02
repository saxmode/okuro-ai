# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: A MODEL'S LOOK at a result (okuro-produce P3a) — the two checks a
#          file measurement cannot make: a vision model's one-line sanity
#          look at a picture ("does it show what the words asked for?") and a
#          speech recognizer's transcript of speech (its word error against
#          the words that were asked). Both are SEAMS — the caller passes the
#          callable, tests pass fakes. The defaults reach only THIS computer's
#          engines, through paths okuro already has: the local See engine via
#          the bridge (vision.describe.plan — never the cloud route, a result
#          never leaves the machine for a check) and faster-whisper forced
#          onto the CPU (int8; never the speech tier's GPU), its first-use
#          model download reported. No engine = no line, said plainly; never
#          an invented answer. The vision line is a SANITY LINE: shown on the
#          sheet and in the result, it never decides acceptance.
# index: ASK / parse_answer | local_vlm | sanity_line | local_asr | heard
# AGENT_HEADER_END -->
"""A vision model's sanity line and a speech recognizer's ear."""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger("okuro.media.review_aid.look")

#: the recognizer model (faster-whisper size or a local path) — the same
#: env pin okuro's own speech-to-text honours
ASR_MODEL_ENV = "OKURO_WHISPER_MODEL"
ASR_MODEL = "small"

#: the one question the vision model is asked about a result
ASK = ("Look at this picture. It was made from these words:\n{words}\n\n"
       "Does the picture show what the words ask for (the main subject and the setting)? "
       "Answer with ONE line: yes or no, then a dash, then at most 15 words saying what "
       "you see.")
#: a local See engine's first call may start it (one GPU load)
VLM_TIMEOUT_S = 600
#: words longer than this are cut before they are asked about
_WORDS_MAX = 600
_ANSWER = re.compile(r"^\W*(yes|no)\b", re.IGNORECASE)

#: ``ask(prompt, image_path) -> {"output", "provider", "model"}``
Ask = Callable[[str, str], dict]
#: ``asr(audio_path) -> transcript``
Asr = Callable[[Path], str]


def parse_answer(text: Optional[str]) -> tuple[str, str]:
    """``(answer, line)``: the first non-empty line of the reply and whether
    it starts with yes or no (else ``unsure``)."""
    line = next((ln.strip() for ln in str(text or "").splitlines() if ln.strip()), "")
    m = _ANSWER.match(line)
    return (m.group(1).lower() if m else "unsure"), line[:200]


def local_vlm() -> Optional[Ask]:
    """This computer's See engine as an ``ask`` callable, or None when there
    is none. Never the cloud vision route (describe.plan's ``cloud`` plan is
    refused here, explicit or not)."""
    try:
        from okuro.vision.describe import plan

        p = plan(explicit=False)
    except Exception as exc:  # noqa: BLE001 — no vision stack: no line
        log.debug("no vision plan: %s", exc)
        return None
    if p.get("where") != "local" or not p.get("model"):
        return None
    model = str(p["model"])

    def ask(prompt: str, image: str) -> dict:
        from okuro.bridge import invoke

        r = invoke(prompt, provider="local", model=model, images=[image], tool=True,
                   temperature=0.0, timeout=VLM_TIMEOUT_S)
        if not r.get("success"):
            raise RuntimeError(str(r.get("error") or "no answer")[:300])
        return {"output": r.get("output") or "", "provider": r.get("provider") or "local",
                "model": r.get("model") or model}
    return ask


def sanity_line(image: Path, words: str, *, ask: Optional[Ask]) -> dict:
    """One vision model's look: ``{"answer": yes|no|unsure, "line",
    "provider", "model"}`` or ``{"error": why}``. Never raises."""
    if ask is None:
        return {"error": "no local vision engine — no sanity line"}
    said = str(words or "").strip()
    if not said:
        return {"error": "no words to compare the picture with"}
    try:
        r = ask(ASK.format(words=said[:_WORDS_MAX]), str(image))
    except Exception as exc:  # noqa: BLE001 — a failed look is a missing line
        return {"error": f"the vision model did not answer: {str(exc)[:200]}"}
    answer, line = parse_answer((r or {}).get("output"))
    if not line:
        return {"error": "the vision model answered nothing"}
    return {"answer": answer, "line": line, "provider": (r or {}).get("provider"),
            "model": (r or {}).get("model")}


def _cached(model: str) -> bool:
    """Is the recognizer's model already on this computer (no download)?"""
    if Path(model).is_dir():
        return True
    try:
        from faster_whisper.utils import download_model

        download_model(model, local_files_only=True)
        return True
    except Exception:  # noqa: BLE001 — not in the cache (or no hub): it downloads
        return False


def local_asr() -> Optional[Asr]:
    """faster-whisper as an ``asr`` callable — ALWAYS on the CPU (int8),
    whatever the speech-to-text tier says (that tier may put the recognizer
    on a GPU through the broker; an acceptance check never takes one). The
    import and the model load happen here, inside the job process, on first
    use. ``asr.info`` names the engine, the model, the device and whether
    the first use downloads the model (from the Hugging Face hub, once —
    reported, never hidden). None when faster-whisper is not installed."""
    try:
        import faster_whisper  # noqa: F401 — lazy: only a job that hears speech pays
    except Exception as exc:  # noqa: BLE001
        log.debug("no speech recognizer: %s", exc)
        return None
    model = os.environ.get(ASR_MODEL_ENV) or ASR_MODEL
    held: dict = {}

    def asr(path: Path) -> str:
        if "model" not in held:
            from faster_whisper import WhisperModel

            held["model"] = WhisperModel(model, device="cpu", compute_type="int8")
        segments, _ = held["model"].transcribe(str(path), beam_size=1, language=None,
                                               vad_filter=True)
        return " ".join(s.text.strip() for s in segments).strip()

    asr.info = {"engine": "faster-whisper", "model": model, "device": "cpu",  # type: ignore[attr-defined]
                "compute_type": "int8", "downloads_on_first_use": not _cached(model)}
    return asr


def heard(audio: Path, words: str, *, asr: Optional[Asr]) -> dict:
    """What a recognizer hears in ``audio`` and its word error rate (%)
    against ``words`` (the words the model was given): ``{"heard", "wer"}``;
    ``{"heard_error": why, "asr_failed": True}`` when the recognizer itself
    failed (okuro's tool, not the model); ``{"heard_error": why}`` without
    a recognizer or words. The metrics measure.auto_checks' ``says_words``
    reads. Never raises."""
    from okuro.media.review_aid.measure import word_error

    if asr is None:
        return {"heard_error": "no speech recognizer here"}
    try:
        text = str(asr(Path(audio)) or "")
    except Exception as exc:  # noqa: BLE001
        return {"heard_error": f"the speech recognizer failed: {str(exc)[:200]}",
                "asr_failed": True}
    wer = word_error(text, str(words or ""))
    if wer is None:
        return {"heard": text[:500], "heard_error": "no words to compare with"}
    return {"heard": text[:500], "wer": wer}


__all__ = ["ASK", "ASR_MODEL", "ASR_MODEL_ENV", "Ask", "Asr", "VLM_TIMEOUT_S", "heard",
           "local_asr", "local_vlm", "parse_answer", "sanity_line"]
