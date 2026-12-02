# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: /api/voice/tts/* — read + set the delivery-pipeline voices (podcast /
#   summary / morning brief). Exposes ONE roster: the engine this machine's tier
#   actually renders with (pro -> qwen, air/advanced -> kokoro), its two standard
#   voices (female + male), which of them is okuro, and whether okuro's house
#   post-fx is on. Everything resolves through peer.delivery.tts_settings (single
#   source of truth); this API is a thin read/validate/write + preview-serving
#   surface over it. Mirrors the STT tier API's localhost-write policy.
# index:
#   response models
#   _require_localhost / _engine / _config_response
#   GET /config  PUT /config  POST /previews  GET /preview/{engine}/{voice}
#   _speakable / _tts_unavailable / POST /speak
# AGENT_HEADER_END -->
"""Delivery-voice settings API.

Read-only ``GET /config`` and preview playback are safe from any LAN client
(voice roster + sample clips). The mutating ``PUT /config`` is localhost-only,
matching the STT-tier / keyring policy: a voice change rewrites
``~/.okuro/tts-config.yaml`` and must not be driveable from another LAN host.

**One tier, one roster.** The engine is not a user choice — it follows the
hardware edition (``tts.active_engine``), so offering every engine's voices was
offering voices the machine will never speak in. This surface reports the active
engine and only its roster.

Previews: Kokoro renders lazily on first request (CPU, ~1s/clip). Qwen cannot —
its model load is ~47s, so the whole roster is rendered as one background batch
(``POST /previews``) and the UI polls ``previews`` in ``GET /config`` instead of
holding a request open for two minutes.
"""

from __future__ import annotations

import io
import logging
import re

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from okuro.peer.delivery import tts_previews, tts_settings

logger = logging.getLogger("okuro.orchestrator.api.voice_tts")

router = APIRouter(prefix="/api/voice/tts", tags=["voice"])

#: Hard cap on one spoken passage. Kokoro renders ~4x real time on CPU, so
#: 4000 characters is already ~4 minutes of audio behind a single request.
#: Past this the passage is cut at a sentence boundary and the response says
#: so in ``X-TTS-Truncated`` — silently speaking half a reply would be worse.
SPEAK_MAX_CHARS = 4000


# ── response models ─────────────────────────────────────────────────────
class VoiceOption(BaseModel):
    id: str
    label: str
    gender: str            # female | male
    has_preview: bool


class PreviewStatus(BaseModel):
    ready: bool            # every roster voice has a current clip
    pending: bool          # a batch render is in flight
    missing: list[str]
    total: int


class TTSConfigResponse(BaseModel):
    sample_text: str
    engine: str            # qwen | kokoro — what this machine renders with
    edition: str           # air | advanced | pro
    # current selections
    female: str
    male: str
    okuro_gender: str      # which of the two IS okuro
    speed: float
    # okuro's house post-fx chain — engine-agnostic, one global switch. The tuned
    # values stay in the YAML (a fx-tuner surface, not a settings one); this is
    # only whether any of it is applied.
    fx_enabled: bool
    # the roster for THIS tier
    voices: list[VoiceOption]
    previews: PreviewStatus
    speed_min: float
    speed_max: float


class TTSConfigUpdate(BaseModel):
    female: str | None = None
    male: str | None = None
    okuro_gender: str | None = None
    speed: float | None = None
    fx_enabled: bool | None = None


class SpeakRequest(BaseModel):
    """One passage to read aloud in okuro's own configured voice.

    No voice, engine or gender field — deliberately. Those are settings, and a
    caller that could name them would be a second place the user's voice is
    decided. See the ``POST /speak`` docstring.
    """

    text: str = Field(min_length=1)


class ReadContainerRequest(BaseModel):
    """Read a selected container aloud — either as a spoken summary or full article."""

    text: str = Field(min_length=1)
    mode: str = Field(default="summary", pattern="^(summary|full)$")


def _require_localhost(request: Request) -> None:
    # address alone let a same-box reverse proxy count as local (2026-10-04)
    from okuro.keys.proxy_trust import require_local_or_owner

    require_local_or_owner(request, "TTS voice writes are localhost-only")


def _engine() -> tuple[str, str]:
    """(engine, edition) for this machine — Kokoro floor on any detection fault."""
    try:
        from okuro.peer.delivery import tts
        engine = tts.active_engine()
        edition = tts._edition()
    except Exception as exc:  # noqa: BLE001
        logger.warning("engine detection failed (%s) — reporting the kokoro floor", exc)
        return "kokoro", "air"
    # MOSS/Orpheus are pin-only escape hatches with no gendered roster; the
    # settings surface only speaks for the two engines a tier can select.
    return (engine if engine in ("qwen", "kokoro") else "kokoro"), edition


def _labels(engine: str, ids: list[str]) -> dict[str, dict]:
    """{id: {label, gender}} for a roster — the UI needs both to group and name."""
    if engine == "qwen":
        return {v: dict(meta) for v, meta in tts_settings.QWEN_VOICE_CATALOGUE.items()}
    # Kokoro ids are the label (af_heart, am_michael…) — they're the vocabulary
    # the docs and the community use, so renaming them would only obscure them.
    return {
        v: {"label": v, "gender": tts_settings.kokoro_gender(v) or "female"}
        for v in ids
    }


def _speed_field(engine: str) -> str:
    return "qwen_speed" if engine == "qwen" else "kokoro_speed"


def _config_response() -> TTSConfigResponse:
    engine, edition = _engine()
    s = tts_settings.current()
    ids = tts_previews.roster(engine)
    meta = _labels(engine, ids)
    have = tts_previews.list_previews().get(engine, {})

    voices = [
        VoiceOption(
            id=v,
            label=meta.get(v, {}).get("label", v),
            gender=meta.get(v, {}).get("gender", "female"),
            has_preview=v in have,
        )
        for v in ids
        # A voice with no readable gender can't be placed in either slot, so
        # offering it would be offering an unselectable option.
        if meta.get(v, {}).get("gender") in tts_settings.GENDERS
    ]
    pair = tts_settings.voice_pair(engine, s) or ("", "")

    return TTSConfigResponse(
        sample_text=tts_previews.SAMPLE_TEXT,
        engine=engine,
        edition=edition,
        female=pair[0],
        male=pair[1],
        okuro_gender=s.okuro_gender,
        speed=getattr(s, _speed_field(engine)),
        fx_enabled=bool((s.voice_fx or {}).get("enabled")),
        voices=voices,
        previews=PreviewStatus(**tts_previews.preview_status(engine)),
        speed_min=tts_settings.SPEED_MIN,
        speed_max=tts_settings.SPEED_MAX,
    )


# ── GETs ────────────────────────────────────────────────────────────────
@router.get("/config", response_model=TTSConfigResponse)
def get_config() -> TTSConfigResponse:
    """This tier's engine, its voice roster, the current pair + preview readiness."""
    return _config_response()


@router.get("/preview/{engine}/{voice}")
def get_preview(engine: str, voice: str) -> FileResponse:
    """Serve a voice's ``SAMPLE_TEXT`` preview mp3.

    Kokoro previews render lazily on first request (CPU, ~1s). Qwen previews are
    NOT rendered here — the batch is minutes long; ``POST /previews`` starts it.
    404 while a clip is absent.
    """
    engine = engine.strip().lower()
    if engine == "kokoro":
        tts_previews.ensure_kokoro_previews()  # lazy: fills any missing clip
    path = tts_previews.preview_path(engine, voice)
    if not path.exists():
        raise HTTPException(404, f"no preview for {engine}/{voice}")
    return FileResponse(str(path), media_type="audio/mpeg", filename=path.name)


# ── mutate ──────────────────────────────────────────────────────────────
@router.post("/previews", response_model=PreviewStatus)
def post_previews(request: Request) -> PreviewStatus:
    """Start a background render of this tier's missing previews. Idempotent.

    Localhost-only: it burns a GPU load. Returns immediately — poll
    ``GET /config``. Qwen renders its whole roster on ONE model load, because the
    load is the cost (~47s) and paying it per voice would be ~7 minutes.
    """
    _require_localhost(request)
    engine, _ = _engine()
    started = tts_previews.ensure_previews_async(engine)
    if started:
        logger.info("voice previews: %s batch started", engine)
    return PreviewStatus(**tts_previews.preview_status(engine))


_FENCE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE = re.compile(r"`([^`\n]*)`")
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s*", re.MULTILINE)
_BULLET = re.compile(r"^\s{0,8}([-*+]|\d{1,3}[.)])\s+", re.MULTILINE)
_EMPHASIS = re.compile(r"(\*\*|__|\*|_|~~)")
_TABLE_RULE = re.compile(r"^\s*\|?[\s:|-]{4,}\|?\s*$", re.MULTILINE)


def _speakable(raw: str) -> str:
    """Markdown → something a voice can read without spelling out syntax.

    Light on purpose. This is NOT ``morning_brief_daemon._sanitize``, which
    drops every word containing a digit — correct for a machine-written digest
    of model names and cron symbols, wrong for a reply that says "port 13333"
    or "migration 168", where the number IS the answer.

    A fenced code block becomes the words "code block" rather than being read
    character by character; links keep their text and lose their URL; headings,
    bullets, emphasis and table rules lose their markers and keep their words.
    """
    text = str(raw or "")
    text = _FENCE.sub(" code block. ", text)
    text = _IMAGE.sub(" image. ", text)
    text = _LINK.sub(r"\1", text)
    text = _INLINE_CODE.sub(r"\1", text)
    text = _TABLE_RULE.sub("", text)
    text = _HEADING.sub("", text)
    text = _BULLET.sub("", text)
    text = _EMPHASIS.sub("", text)
    text = text.replace("|", ", ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{2,}", "\n", text)
    return text.strip()


def _truncate(text: str, limit: int | None = None) -> tuple[str, bool]:
    """Cut at the last sentence end inside ``limit``; (text, was_truncated).

    ``limit`` is read from the module at CALL time, not bound as a default —
    a default argument would freeze the cap at import and make it untunable.
    """
    limit = SPEAK_MAX_CHARS if limit is None else limit
    if len(text) <= limit:
        return text, False
    head = text[:limit]
    cut = max(head.rfind(". "), head.rfind("! "), head.rfind("? "), head.rfind("\n"))
    if cut > limit // 2:
        head = head[: cut + 1]
    return head.rstrip(), True


def _tts_unavailable() -> str | None:
    """Why this machine cannot speak, or None when it can.

    The engine ladder degrades to the Kokoro floor on any pro-engine fault, so
    "can okuro speak" is: the floor's package is importable, OR the pro engine
    is installed and this is a pro edition. Plus the encoder — audio that
    cannot be written to mp3 never reaches the browser either.
    """
    try:
        import soundfile  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        return f"the audio encoder is not installed ({exc})"

    engine, _ = _engine()
    try:
        from okuro.peer.delivery import tts
        if tts.available():
            return None
    except Exception as exc:  # noqa: BLE001
        logger.warning("tts availability probe failed: %s", exc)
        return f"the speech engine could not be loaded ({exc})"

    if engine == "qwen":
        try:
            from okuro.peer.delivery import tts_qwen
            if tts_qwen.available():
                return None
        except Exception:  # noqa: BLE001
            pass
    return (
        "no speech engine is installed on this machine — install okuro's voice "
        "extra (kokoro-onnx) to hear replies read aloud"
    )


@router.post("/speak")
def post_speak(body: SpeakRequest) -> Response:
    """Render one passage as mp3 in okuro's OWN voice. Chat read-aloud calls this.

    NO VOICE PARAMETERS, AND THAT IS THE POINT. The engine follows the hardware
    edition, the voice follows the configured female/male pair, and which of the
    pair speaks follows ``okuro_gender`` — all resolved through ``role="narrator"``
    at the same seam a morning brief goes through, house post-fx included. A
    ``voice=`` argument here would be a second place the user's voice is decided,
    and the two would drift.

    503 WHEN THE MACHINE CANNOT SPEAK, with the reason in ``detail``. The caller
    is a button in a chat: it has to be able to say "this install has no voice"
    rather than spin forever or fail as an opaque 500.

    Response headers carry what was actually rendered — ``X-TTS-Engine``,
    ``X-TTS-Voice``, ``X-TTS-Seconds``, ``X-TTS-Truncated`` — so a client (or a
    live check) can report the real engine and voice without a second request.
    """
    text, truncated = _truncate(_speakable(body.text))
    if not text:
        raise HTTPException(422, "nothing to speak — the text is empty once markup is stripped")

    reason = _tts_unavailable()
    if reason:
        raise HTTPException(503, reason)

    from okuro.peer.delivery import tts

    engine, _ = _engine()
    voice = tts.role_voice("narrator", engine)
    # Only the Kokoro branch of ``synth`` reads ``speed``; Qwen applies its own
    # from the same store inside its worker. Passing the Kokoro value is therefore
    # correct both for the floor and for a pro synth that degrades to it mid-call.
    speed = float(getattr(tts_settings.current(), "kokoro_speed", 1.0))

    try:
        samples, sr = tts.synth(text, role="narrator", speed=speed)
    except Exception as exc:  # noqa: BLE001
        logger.warning("speak failed (engine=%s voice=%s): %s", engine, voice, exc)
        raise HTTPException(503, f"speech synthesis failed ({exc})") from exc

    if samples is None or len(samples) == 0:
        raise HTTPException(503, "speech synthesis produced no audio")

    import soundfile as sf

    buf = io.BytesIO()
    sf.write(buf, samples, sr, format="MP3")
    data = buf.getvalue()
    seconds = round(len(samples) / float(sr or 1), 2)
    logger.info(
        "speak: engine=%s voice=%s %.1fs %d bytes%s",
        engine, voice, seconds, len(data), " (truncated)" if truncated else "",
    )
    return Response(
        content=data,
        media_type="audio/mpeg",
        headers={
            "X-TTS-Engine": engine,
            "X-TTS-Voice": voice,
            "X-TTS-Seconds": str(seconds),
            "X-TTS-Truncated": "1" if truncated else "0",
            "Cache-Control": "no-store",
        },
    )


READ_FULL_MAX_CHARS = 12000


def _summarize_for_speech(text: str) -> str:
    """Summarize container text using okuro's audio-summary prompt chain, with deterministic fallback."""
    from okuro.peer.delivery.channels import summary as summary_channel

    cleaned, _ = _truncate(text, limit=READ_FULL_MAX_CHARS)
    prompt = (
        "Turn this article/section into a short, friendly spoken audio summary "
        f"(roughly 150-300 words):\n\n{cleaned}\n\nOutput ONLY the spoken text."
    )
    try:
        from okuro.bridge.isolated import invoke_isolated

        result = invoke_isolated(
            prompt,
            capability="translate",
            system_prompt=summary_channel._SYSTEM,
            timeout=90,
        )
        if isinstance(result, dict) and result.get("success"):
            out = _speakable(str(result.get("output") or "").strip())
            if out:
                return out
    except Exception as exc:  # noqa: BLE001
        logger.info("read summary bridge invoke failed (%s) — using deterministic fallback", exc)

    # Deterministic fallback: take lead sentences up to ~1200 chars
    fallback, _ = _truncate(cleaned, limit=1200)
    return f"Here is a quick summary. {fallback}"


@router.post("/read")
def post_read_container(body: ReadContainerRequest) -> Response:
    """Read a selected page container aloud using the audio-summary chain ('summary' or 'full')."""
    raw_speakable = _speakable(body.text)
    if not raw_speakable:
        raise HTTPException(422, "nothing to speak — the text is empty once markup is stripped")

    reason = _tts_unavailable()
    if reason:
        raise HTTPException(503, reason)

    if body.mode == "summary":
        text = _summarize_for_speech(raw_speakable)
        truncated = False
    else:
        text, truncated = _truncate(raw_speakable, limit=READ_FULL_MAX_CHARS)

    from okuro.peer.delivery import tts
    from okuro.peer.delivery.channels.summary import _segments
    import soundfile as sf

    engine, _ = _engine()
    voice = tts.role_voice("narrator", engine)
    speed = float(getattr(tts_settings.current(), "kokoro_speed", 1.0))

    segments = _segments(text, max_chars=SPEAK_MAX_CHARS) or [text]
    clips: list = []
    sr = tts.SAMPLE_RATE
    try:
        items = [{"text": seg, "role": "narrator", "speed": speed} for seg in segments]
        rendered = tts.synth_many(items, engine=engine)
        for clip in rendered:
            seg_samples, seg_sr = clip
            sr = seg_sr or sr
            if seg_samples is not None and len(seg_samples) > 0:
                clips.append(clip)
    except Exception as exc:  # noqa: BLE001
        logger.warning("read container failed (engine=%s voice=%s mode=%s): %s", engine, voice, body.mode, exc)
        raise HTTPException(503, f"speech synthesis failed ({exc})") from exc

    if not clips:
        raise HTTPException(503, "speech synthesis produced no audio")

    # 240 ms from each speech end; the fx tail rings on under the pause.
    samples = tts.join(clips, sr, 0.24)
    buf = io.BytesIO()
    sf.write(buf, samples, sr, format="MP3")
    data = buf.getvalue()
    seconds = round(len(samples) / float(sr or 1), 2)
    return Response(
        content=data,
        media_type="audio/mpeg",
        headers={
            "X-TTS-Engine": engine,
            "X-TTS-Voice": voice,
            "X-TTS-Seconds": str(seconds),
            "X-TTS-Truncated": "1" if truncated else "0",
            "X-TTS-Mode": body.mode,
            "Cache-Control": "no-store",
        },
    )


@router.put("/config", response_model=TTSConfigResponse)
def put_config(update: TTSConfigUpdate, request: Request) -> TTSConfigResponse:
    """Persist the pair / okuro's gender / pace / fx switch to ``~/.okuro/tts-config.yaml``.

    Partial: only provided fields change, and only for the ACTIVE engine — the
    tier decides the engine, so there is nothing to say about the other one.
    Validated by ``tts_settings``, which falls back rather than raising: an id of
    the wrong gender for its slot reverts to the shipped default instead of
    breaking the next brief. The response is the EFFECTIVE config, so the UI
    always shows what was actually stored.

    Takes effect on the next render.
    """
    _require_localhost(request)
    engine, _ = _engine()
    s = tts_settings.current()
    merged = s.to_dict()
    female_field, male_field, _ = tts_settings._ENGINE_PAIR[engine]
    if update.female:
        merged[female_field] = update.female
    if update.male:
        merged[male_field] = update.male
    if update.okuro_gender:
        merged["okuro_gender"] = update.okuro_gender
    if update.speed is not None:
        merged[_speed_field(engine)] = update.speed
    if update.fx_enabled is not None:
        # Flip the switch, keep the founder's tuned values. The fx block is not
        # an engine field: the chain is applied at the synth seam, so this one
        # flag governs every voice the machine renders, whatever the tier.
        fx = dict(merged.get("voice_fx") or tts_settings.VOICE_FX)
        fx["enabled"] = update.fx_enabled
        merged["voice_fx"] = fx

    try:
        validated = tts_settings._validate(merged)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    tts_settings.write(validated)
    pair = tts_settings.voice_pair(engine, validated) or ("", "")
    logger.info(
        "TTS voices set via web: engine=%s female=%s male=%s okuro=%s @%.2fx fx=%s",
        engine, pair[0], pair[1], validated.okuro_gender,
        getattr(validated, _speed_field(engine)),
        "on" if (validated.voice_fx or {}).get("enabled") else "off",
    )
    return _config_response()
