# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: STUDIO READER (okuro-studio v2 S2-a) — a Thing dropped in Studio is
#          READ into 3-5 handles plus a one-line description, and the reading
#          is cached. A picture is read by a local vision engine, words by a
#          local text engine, both through okuro's loopback gateway
#          (/v1/chat/completions), NEVER through Make: a reading writes no Made
#          item (plan D10 — make._run_see keeps a Made text per call).
#          Method from S0-A2 (report 47eb45e3): longest side 512 px, the picture
#          first and the question last (read, focus and lens share the
#          [system][picture] prefix, so llama-server's prompt cache makes a
#          follow-up ~1 s), prompt v2 (Style names the medium of a non-photo),
#          a whitespace-free GBNF with the handles first and every peek capped
#          by WORD count in the grammar; ``family`` is derived here from the
#          fixed vocabulary, never asked of the model. The answer is validated
#          and repaired here as well — an engine that ignores ``grammar`` (a
#          non-llama.cpp server) still yields the same shape or a clear failure.
#          No room on the GPU is never a silent failure: the reading is
#          ``waiting`` and a worker keeps asking while someone polls.
#          Inside an isolation: the picture passes its input check, the
#          person's words (focus, lens, typed words) its word check, words are
#          read by the isolation's own writer (Isolation.writer — the
#          translator's rule, never the configured words engine), the call
#          goes only to a local-http route on this computer
#          (isolation.refuse_route on the engine's real provider config), and
#          the reading lives in the isolation's store.
# index:
#   VOCAB / FAMILIES / LENS_FAMILY / family_of / vocabulary (GET /api/make/handles)
#   PICTURE_SIDE / PICTURE_QUALITY / MAX_TOKENS / MAX_WORDS_CHARS / ... constants
#   class ReaderError (422) / NotFound (404) / LensTaken (409)
#   engines: class EngineBusy (EngineStartFailed: the start failed — Retry-After) /
#            EngineDown / EngineFailed / EngineCold / NoReader ·
#            class GatewayEngine (route · running · warm · chat) · ENGINE_KINDS ·
#            def configured_engine (env, convention, then the rule: words = the fast
#            tier, pictures = def see_quick — no model names) · def writer_engine (an
#            isolation's writer reads words) · def engine_for (the seam a standing
#            reader engine plugs into)
#   def grammar / def system_prompt / def question / def build_body / def picture_data_uri
#   def parse_answer (validate + repair -> handles, description, repairs) / def trim_words /
#   QUOTED / DESCRIPTIVE / FILLER / HANDLE_NOUNS / JUNK / def is_filler / def quoted /
#   def judged (filler judged only on descriptive peeks; never quotes or answers)
#   def rules_fingerprint / rules_globals (the parse rules, derived from the code) /
#   def reader_recipe / def reader_version (derived) / def lens_key / def focus_key
#   a property on demand: vocab_name / property_lens / property_found (gaps G1, G2)
#   def read / def get (the API) · lenses: list_lenses / add_lens / delete_lens
#   pre-load: def warm (keep the readers ready, free room only) · W_* states · retry_s
#   worker: _arm / _work / _seen (says: loading the reader… / reading…) · test seams:
#   reset / drain / drain_warm
# AGENT_HEADER_END -->
"""Studio reader: a picture or words -> at most 5 handles and a line, cached."""

from __future__ import annotations

import base64
import contextlib
import dis
import hashlib
import inspect
import io
import json
import logging
import os
import re
import threading
import time
import types
import uuid
import queue
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Optional

from okuro.bridge.local import asking_for

log = logging.getLogger(__name__)

#: why a reading asks okuro's gateway (GET /okuro/callers, the GPU page)
PURPOSE_PICTURE = "Studio · reading a picture"
PURPOSE_WORDS = "Studio · reading words"
PURPOSE_READY = "Studio · keeping the reader ready"
#: What an open reading says it is doing, in plain words (the page shows it).
SAYS_LOADING, SAYS_READING = "loading the reader…", "reading…"

# --- the fixed vocabulary -----------------------------------------------------------------

#: The Thing kinds the reader reads. Clips and sounds are not read yet.
PICTURE, WORDS = "picture", "words"
THINGS = (PICTURE, WORDS)
#: Handle name -> family, per Thing kind, in the order shown. Picture names
#: and families are S0-A2's (who · look · words); words names are the
#: concept's §3b (Meaning · Tone · Characters · Places · Story beats · Lines).
VOCAB: dict[str, tuple[tuple[str, str], ...]] = {
    PICTURE: (("Person", "who"), ("People", "who"), ("Clothes", "who"), ("Object", "who"),
              ("Place", "who"), ("Style", "look"), ("Colours", "look"), ("Light", "look"),
              ("Pose", "look"), ("Framing", "look"), ("Mood", "look"), ("Text", "words")),
    WORDS: (("Meaning", "words"), ("Tone", "look"), ("Characters", "who"), ("Places", "who"),
            ("Story beats", "words"), ("Lines", "words")),
}
FAMILIES = ("who", "look", "words")
#: The family of a handle a user lens produced (its name is the lens's own).
LENS_FAMILY = "lens"
#: Names an engine that ignores the grammar may write for a vocabulary name.
_ALIASES = {
    PICTURE: {"color": "Colours", "colors": "Colours", "colour": "Colours", "objects": "Object",
              "places": "Place", "setting": "Place", "background": "Place", "persons": "People",
              "lighting": "Light", "composition": "Framing", "texts": "Text", "styles": "Style",
              "moods": "Mood", "poses": "Pose", "clothing": "Clothes", "outfit": "Clothes"},
    WORDS: {"character": "Characters", "place": "Places", "story beat": "Story beats",
            "beats": "Story beats", "line": "Lines", "quotes": "Lines", "tones": "Tone"},
}


def family_of(kind: str, name: str) -> Optional[str]:
    """The family of vocabulary handle ``name`` on a ``kind`` Thing, or None."""
    return dict(VOCAB.get(kind, ())).get(name)


def vocabulary() -> dict:
    """The fixed handles per Thing kind (GET /api/make/handles), and which
    media a dropped Thing may be: ``readable`` = every medium a file can be
    that the reader reads as it is or through a way the live palette has
    (media/studio_readable — a sound through a Module that writes it down, a
    clip through its frame), ``not_read_yet`` = the others, ``reads_as`` = the
    reader each readable medium needs (``picture`` | ``words``, SR.reads_as)."""
    from okuro.media import studio_readable as SR
    from okuro.media.file_media import FILE_MEDIA
    from okuro.media.studio_runs import palette

    live = list(palette())
    ways = SR.readable(live, sorted(FILE_MEDIA))
    return {"things": {k: [{"name": n, "family": f} for n, f in VOCAB[k]] for k in THINGS},
            "families": list(FAMILIES), "lens_family": LENS_FAMILY,
            "max_shown": MAX_HANDLES,
            "readable": sorted(m for m, w in ways.items() if w is not None),
            "not_read_yet": sorted(m for m, w in ways.items() if w is None),
            # which reader each readable medium needs — THE rule (SR.reads_as), the
            # same one a Thing of that medium is read by: the page asks it, never its own
            "reads_as": {m: SR.reads_as(m, live) for m in sorted(FILE_MEDIA)
                         if ways.get(m) is not None}}


# --- versions and limits ------------------------------------------------------------------

# No version is typed by hand: reader_version is DERIVED from what the reader
# sends (reader_recipe) — prompt texts, questions, grammar, max_tokens,
# sampling, the model, the picture's size and quality — so any edit makes a
# new cache key and an old reading is never served for a changed reader.
# (The prompt is S0-A2's "prompt v2": Style names the medium of a non-photo.)
#: Longest side of the picture sent (S0-A2: -0.55 s prefill on a 24 GB card, same handles).
PICTURE_SIDE = 512
PICTURE_QUALITY = 90
#: Handles per reading. The minimum is 1, not 3: a grammar that DEMANDS 3
#: handles makes a Thing with fewer real aspects fill the rest with "None." /
#: "Not applicable." or template junk (measured 2026-11-05: 4 of 10 answers
#: with placeholder peeks, 1 with "0. Description: …" junk). Forced output is
#: the class; the prompt asks only for what is really there.
MIN_HANDLES, MAX_HANDLES = 1, 5
#: What is SHOWN, and asked for in the prompt: a peek <= 12 words, a line <= 20.
PEEK_WORDS, DESCRIPTION_WORDS = 12, 20
#: What the GRAMMAR allows — about twice the ask, on purpose. A grammar cap AT
#: the asked length forced the model's continuation when it ran out of words
#: mid-thought: on the last allowed word it glued words together or switched to
#: a script without spaces (measured 2026-11-05: 1 of 9 answers Chinese, 3 of 9
#: glued — every case on the cap's last word). The server trims to the shown
#: caps at a word boundary afterwards (:func:`trim_words`).
GRAMMAR_PEEK_WORDS, GRAMMAR_DESCRIPTION_WORDS = 24, 36
#: The longest word the grammar allows (no runaway token soup in one "word").
WORD_CHARS = 32
#: Typed or stored words read at once; longer is refused, never cut silently.
MAX_WORDS_CHARS = 12_000
MAX_LENS_NAME, MAX_LENS_QUESTION, MAX_FOCUS_CHARS = 40, 300, 300
#: Output budget: what the GRAMMAR allows must fit, or a long answer is cut
#: mid-JSON — 5 handles x (24 words ~40 tokens + ~10) + 36 words ~60 is ~310;
#: a typical read is ~110 (S0-A2).
MAX_TOKENS = 512
TEMPERATURE, SEED = 0.2, 7

#: The words reader when nothing is configured: the gateway's ``fast`` tier —
#: the Write rule's Quick pick (ai_models.write_choice), resolved to the bundle
#: it names. The picture reader has no tier alias: it is derived the same way,
#: the See rule's Quick pick over the activated vision models
#: (:func:`see_quick`). Never a model name here (owner: no model names in code).
WORDS_DEFAULT = "fast"
_ENV = {PICTURE: "OKURO_STUDIO_READER_PICTURE", WORDS: "OKURO_STUDIO_READER_WORDS"}
_CONVENTION = {PICTURE: "studio.reader.picture", WORDS: "studio.reader.words"}

#: How long POST /api/make/read waits for a reading before answering
#: ``waiting`` (a warm read on a 24 GB card: 3.37 s p50 / 4.03 s p90, S0-A2).
INLINE_WAIT_S = float(os.environ.get("OKURO_STUDIO_READ_WAIT_S") or 8.0)
#: Readings worked at once (the shared vision engine runs --parallel 1).
WORKERS = 2
#: One engine call's GENERATION ceiling. Waiting for the GPU grant is phase 1
#: (gateway POST /okuro/ready, bridge.local.wait_ready): patient, bounded by
#: the broker's deadline and kept alive — never cut by this timeout.
CALL_TIMEOUT_S = 300.0
#: After a "no room" answer, ask again after this long (the gateway itself
#: waited in the GPU queue before answering, so this only re-enters it).
BUSY_RETRY_S = 2.0
#: The reader's engine could not START (the gateway's 503 ``kind``
#: start_failed / backing_off / on_cold_media): asked again only after the
#: gateway's Retry-After — never every BUSY_RETRY_S (measured 2026-11-12..14:
#: a 2 s re-ask of a reader whose GGUF was missing drove 105,405 starts). A
#: Retry-After longer than START_WAIT_MAX_S, or more than START_RETRIES
#: failed starts in a row, fails the reading with the reason; asking it again
#: reads it again (refused at once, no lease, while the backoff holds).
START_WAIT_MAX_S = 120.0
START_RETRIES = 2
START_RETRY_DEFAULT_S = 60.0
#: An engine that does not answer (a daemon restart, a dying engine): asked
#: again after these pauses, then the reading fails with the reason.
DOWN_RETRIES_S = (5.0, 10.0, 20.0, 30.0, 45.0)
#: A call that ran into the client timeout (a stalled engine) is asked at most
#: this many more times — 6 x CALL_TIMEOUT_S would hold a worker ~30 min.
TIMEOUT_RETRIES = 1
#: Nobody asked about an open reading for this long: its worker stops — on
#: EVERY waiting path (in line, no GPU room, an engine that does not answer);
#: the next POST or GET starts it again.
ABANDON_S = 180.0

#: PRE-LOAD (Studio speed, owner 2026-11-08): while Studio is shown, the page
#: asks :func:`warm` for its readers; a reader that is up is TOUCHED (its idle
#: clock in the gateway starts again), one that is not is loaded into FREE room
#: only (gateway POST /okuro/warm — opportunistic, background: nothing is ever
#: evicted, queued or alerted for it; a picture that needs the room still stops
#: it). The page asks again after ``retry_s``: a touch well inside the idle
#: clock while ready, soon while loading, now and then while there is no room.
WARM_TOUCH_MAX_S = 300.0
WARM_LOADING_RETRY_S = 5.0
WARM_NO_ROOM_RETRY_S = 30.0
#: Warm states, per engine (and overall: the least ready one wins).
W_READY, W_LOADING, W_NO_ROOM, W_COLD, W_REFUSED, W_UNREACHABLE = (
    "ready", "loading", "waiting_room", "cold", "refused", "unreachable")

WAITING, READING, DONE, FAILED, REFUSED = "waiting", "reading", "done", "failed", "refused"
STATES = (WAITING, READING, DONE, FAILED, REFUSED)
OPEN_STATES = (WAITING, READING)


class ReaderError(ValueError):
    """A read the reader will not do as asked (422), in plain words."""


class NotFound(LookupError):
    """No such asset, lens or reading here (404)."""


class LensTaken(ValueError):
    """A lens of that name exists already (409); ``current`` is it."""

    def __init__(self, current: dict):
        super().__init__(f"there is a question named {current['name']!r} already")
        self.current = current


# --- engines (the seam) -------------------------------------------------------------------

class EngineBusy(RuntimeError):
    """No room on the GPU now — ask again (never a failure)."""


class EngineStartFailed(EngineBusy):
    """The reader's engine could not be STARTED — not "no room": its start
    failed or backs off after failing (the gateway's 503 ``kind``
    start_failed / backing_off / on_cold_media). ``retry_after_s`` is the
    gateway's Retry-After: asking sooner is refused without a lease anyway.
    A subclass of EngineBusy only so a caller that knows no better still
    treats it as "not now", never as a broken reading."""

    def __init__(self, message: str, *, retry_after_s: Optional[float] = None,
                 cause: Optional[str] = None, kind: str = "start_failed"):
        super().__init__(message)
        self.retry_after_s = retry_after_s
        self.cause = cause
        self.kind = kind


#: The gateway's error ``kind`` values of a failed start (gateway.START_FAILURE_KINDS).
START_FAILURE_KINDS = ("start_failed", "backing_off", "on_cold_media")


def _start_failure(r) -> Optional[EngineStartFailed]:
    """A gateway 503 that says the engine's START failed, as EngineStartFailed
    (with the Retry-After it carries) — None for a plain "no room"."""
    kind = _error_kind(r)
    if kind not in START_FAILURE_KINDS:
        return None
    retry = _error_field(r, "retry_after_s")
    if retry is None:
        try:
            retry = float(r.headers.get("retry-after"))
        except (TypeError, ValueError, AttributeError):
            retry = None
    return EngineStartFailed(_error_text(r) or "the reader's engine did not start",
                             retry_after_s=float(retry) if retry is not None else None,
                             cause=_error_field(r, "cause"), kind=kind)


class EngineDown(RuntimeError):
    """The engine or the gateway did not answer — a restart or a dying engine."""


class EngineTimeout(EngineDown):
    """The call ran into the client's timeout — an engine that stalls."""


class EngineFailed(RuntimeError):
    """The engine refused the request for good (not installed, bad request)."""


class EngineCold(EngineFailed):
    """A warm for a model that is not activated: its first reading activates it."""


class EngineOnRaid(EngineFailed):
    """A warm refused because the reader's weights are on the RAID (okuro
    never runs a model from there). Refused quietly: a warm is nobody's
    request, so no "Bring back" lands in the owner's queue — the words say
    what to do. ``parked``: the bytes are a parked unit's archive copy."""

    def __init__(self, message: str, *, parked: bool = False):
        super().__init__(message)
        self.parked = parked


#: What a shown Studio says of a reader whose weights are on the RAID.
SAYS_PARKED = "the reader is parked on the RAID — bring it back (Settings → Models)"
SAYS_ON_RAID = "the reader's weights are on the RAID — move them to the NVMe model store"


class NoReader(EngineFailed):
    """Nothing on this computer can read this kind of Thing: none configured and
    no activated model the rule can pick (a picture needs one that can see)."""


def _gateway_base() -> str:
    from okuro.bridge.local_agent import gateway_url

    return gateway_url().rstrip("/")


def _tier_aliases() -> tuple:
    from okuro.inference import gateway

    return tuple(getattr(gateway, "_TIER_ALIASES", ()))


#: Test seam: an httpx transport for every gateway call (None = the network).
TRANSPORT: Any = None


@dataclass
class GatewayEngine:
    """A reader engine served by okuro's loopback gateway: ``name`` is a
    bundle id or a gateway tier alias. ``id`` is the bundle that answers
    (the alias resolved through GET /v1/models), part of reader_version."""

    name: str
    base: str = field(default_factory=lambda: _gateway_base())
    kind: str = "gateway"
    #: the bridge provider this engine is reached as, and its config — what
    #: an isolation's route guard judges (isolation.refuse_route); None =
    #: okuro's gateway, local-http at ``base``
    provider: str = "okuro-gateway"
    config: Optional[dict] = None

    @property
    def endpoint(self) -> str:
        return self.base

    @property
    def route(self) -> tuple[str, dict]:
        return self.provider, (self.config if self.config is not None
                               else {"type": "local-http", "endpoint": self.base})

    def _client(self, timeout: float):
        import httpx

        from okuro.net.loopback import httpx_options

        # loopback: never through a proxy env var (todo 953eaead)
        return httpx.Client(timeout=httpx.Timeout(timeout, connect=5.0), transport=TRANSPORT,
                            **httpx_options(self.base))

    @property
    def id(self) -> str:
        if self.name not in _tier_aliases():
            return self.name
        return _resolve_alias(self.base, self.name, self._client)

    def running(self) -> Optional[bool]:
        """Is an engine process serving this model right now? (The engine
        registry — what the gateway itself trusts — not the gateway's own
        record, which says no for an engine another process serves.) None =
        cannot tell."""
        try:
            return _engine_up(self.id)
        except Exception:  # noqa: BLE001 — a question about the GPU never stops a reading
            return None

    def warm(self, *, timeout: float = CALL_TIMEOUT_S) -> dict:
        """Keep this engine ready: the gateway's POST /okuro/warm — load it into
        FREE room (never evicting, never waiting) or touch it when it is up ->
        ``{model, state: started | ready, gpu}``; EngineBusy (no free room
        now), EngineCold (not activated: its first reading activates it),
        EngineOnRaid (its weights are on the RAID — refused, no need marked),
        EngineFailed (unknown / a gateway that cannot keep models ready),
        EngineDown."""
        import httpx

        from okuro.bridge.local import purpose_headers
        from okuro.inference.gpu_policy import PRIORITY_HEADER

        try:
            with asking_for(PURPOSE_READY):
                headers = {**purpose_headers(), PRIORITY_HEADER: "background"}
            with self._client(timeout) as c:
                r = c.post(f"{self.base}/okuro/warm", json={"model": self.id}, headers=headers)
        except httpx.TimeoutException as exc:
            raise EngineTimeout(f"the reader did not load in time ({type(exc).__name__})") from exc
        except httpx.HTTPError as exc:
            raise EngineDown(f"okuro's local models did not answer ({type(exc).__name__})") from exc
        if r.status_code == 200:
            return r.json()
        if r.status_code == 503:
            raise _start_failure(r) or EngineBusy(_error_text(r) or "no free room on the GPU")
        if r.status_code == 409 and _error_kind(r) == "on_cold_media":
            parked = bool(_error_field(r, "parked"))
            raise EngineOnRaid(SAYS_PARKED if parked else SAYS_ON_RAID, parked=parked)
        if r.status_code == 409:
            raise EngineCold(_error_text(r) or "the reader is not activated yet")
        if r.status_code == 404 and "error" not in (r.text or ""):
            raise EngineFailed("okuro's local models cannot keep a reader ready yet")
        raise EngineFailed(f"keeping the reader ready failed ({r.status_code}): "
                           f"{_error_text(r) or 'no reason given'}")

    def wait_ready(self) -> Optional[dict]:
        """PHASE 1 (bridge.local.wait_ready over httpx): wait for this
        reader's GPU grant at the gateway — patient, kept alive — and return
        its final line; None = not an okuro gateway (one-phase call)."""
        import httpx

        from okuro.bridge.local import (READY_PATH, READY_SILENCE_S, ReadyReader,
                                         _gateway_candidate, _ready_failed, purpose_headers)

        if not _gateway_candidate(self.base):
            return None
        reader = ReadyReader()
        try:
            with self._client(READY_SILENCE_S) as c, \
                    c.stream("POST", f"{self.base}{READY_PATH}", json={"model": self.id},
                             headers=purpose_headers()) as r:
                if r.status_code in (404, 405, 501):
                    return None
                if r.status_code != 200:
                    r.read()
                    return {"state": "failed", "status": r.status_code,
                            "error": (_json_or_empty(r).get("error") or
                                      {"message": r.text[:300]}),
                            "retry_after": r.headers.get("retry-after")}
                for line in r.iter_lines():
                    got = reader.feed(line)
                    if got is ReadyReader.NOT_GATEWAY:
                        return None
                    if got is not None:
                        return got
        except httpx.TimeoutException:
            return _ready_failed(f"the gateway went silent for {READY_SILENCE_S:.0f} s while "
                                 f"the reader waited for the GPU")
        except httpx.HTTPError:
            return None
        return reader.end()

    def chat(self, body: dict, *, timeout: float = CALL_TIMEOUT_S) -> dict:
        """POST /v1/chat/completions -> the completion JSON, or EngineBusy /
        EngineDown / EngineFailed. Phase 1 first (:meth:`wait_ready`): the
        ``timeout`` bounds the generation, never the wait for the GPU."""
        import httpx

        from okuro.bridge.local import READY_HEADER, READY_ROUNDS

        for _round in range(READY_ROUNDS):
            ready = self.wait_ready()
            if ready is not None and ready.get("state") != "ready":
                r = httpx.Response(int(ready.get("status") or 503),
                                   json={"error": ready.get("error") or {}},
                                   headers={"retry-after": str(ready["retry_after"])}
                                   if ready.get("retry_after") else None)
                break
            try:
                from okuro.bridge.local import purpose_headers

                with self._client(timeout) as c:
                    r = c.post(f"{self.base}/v1/chat/completions", json=body,
                               headers={**purpose_headers(),   # why okuro asks (GPU page)
                                        **({READY_HEADER: "1"} if ready is not None else {})})
            except httpx.TimeoutException as exc:
                raise EngineTimeout(
                    f"the reader did not answer in time ({type(exc).__name__})") from exc
            except httpx.HTTPError as exc:
                raise EngineDown(f"okuro's local models did not answer ({type(exc).__name__})") from exc
            if ready is None or not (r.status_code == 409 and _error_kind(r) == "not_ready"):
                break
        if r.status_code == 503:
            raise _start_failure(r) or EngineBusy(_error_text(r) or "no room on the GPU")
        if r.status_code in (502, 504):
            raise EngineDown(_error_text(r) or f"the engine did not answer ({r.status_code})")
        if r.status_code >= 400:
            # the engine's own words, with its status — e.g. a picture sent to
            # an engine without its vision projector answers 500 "image input
            # is not supported … mmproj": a failed reading that says so, never
            # an empty one (a POST asks again once the engine is right)
            raise EngineFailed(f"the reader's engine answered {r.status_code}: "
                               f"{_error_text(r) or 'no reason given'}")
        try:
            return r.json()
        except ValueError as exc:
            raise EngineDown("the reader answered something that is not JSON") from exc


def _engine_up(model_id: str) -> bool:
    """A live engine process serves ``model_id`` (the engine registry)."""
    from okuro.inference.engine_registry import EngineRegistry

    return EngineRegistry().resolve(model_id) is not None


def _error_field(r, key: str):
    try:
        return (r.json().get("error") or {}).get(key)
    except Exception:  # noqa: BLE001
        return None


def _json_or_empty(r) -> dict:
    try:
        got = r.json()
        return got if isinstance(got, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _error_kind(r) -> Optional[str]:
    kind = _error_field(r, "kind")
    return str(kind) if kind else None


def _error_text(r) -> str:
    try:
        err = r.json().get("error")
        return str((err or {}).get("message") or err or "")[:300]
    except Exception:  # noqa: BLE001
        return (r.text or "")[:300]


_ALIAS_CACHE: dict = {}
_ALIAS_TTL_S = 60.0


def _resolve_alias(base: str, alias: str, client: Callable) -> str:
    """The bundle a gateway tier alias names (GET /v1/models, cached 60 s)."""
    import httpx

    hit = _ALIAS_CACHE.get((base, alias))
    if hit and time.monotonic() - hit[1] < _ALIAS_TTL_S:
        return hit[0]
    try:
        with client(10.0) as c:
            rows = c.get(f"{base}/v1/models").json().get("data") or []
    except (httpx.HTTPError, ValueError) as exc:
        raise EngineDown(f"okuro's local models did not answer ({type(exc).__name__})") from exc
    for row in rows:
        if alias in (row.get("tiers") or []) and not row.get("alias_of"):
            _ALIAS_CACHE[(base, alias)] = (row["id"], time.monotonic())
            return row["id"]
    raise EngineFailed(f"no local model is set as the {alias!r} model")


#: Engine kinds by the prefix of a configured engine (``<kind>:<name>``; no
#: prefix = ``gateway``). A standing reader engine (its own llama-server on
#: a standing GPU lease, after the owner's Try of a smaller quant) registers
#: here as another kind with the same ``id`` / ``endpoint`` / ``chat`` — the
#: API, the cache and the waiting path do not change.
ENGINE_KINDS: dict[str, Callable[[str], Any]] = {"gateway": lambda name: GatewayEngine(name)}


def see_quick() -> Optional[str]:
    """The picture reader when none is configured: the See rule's Quick pick —
    the activated vision (``vlm``) engine whose first answer comes soonest, on
    one card (ai_models.write_choice.quick, the rule behind the ``fast`` tier
    the words reader uses) — over this computer's activated bundles. None when
    this edition runs no local models or no activated model can see."""
    from okuro.ai_models.edition import edition_spec, host_edition
    from okuro.ai_models.write_choice import quick
    from okuro.bridge.local_models import activated_models

    if not edition_spec(host_edition()).local_inference:
        return None
    return quick(activated_models(), capability="vlm", needs_tools=False)


def configured_engine(kind: str) -> str:
    """The engine spec that reads ``kind``: ``OKURO_STUDIO_READER_<KIND>``, then
    the convention ``studio.reader.<kind>``, then the rule (words: the ``fast``
    tier; pictures: :func:`see_quick`). Nothing to pick -> :class:`NoReader`."""
    raw = os.environ.get(_ENV[kind], "").strip()
    if raw:
        return raw
    try:
        from okuro.yu.conventions import get_convention

        got = get_convention(_CONVENTION[kind], None)
        if isinstance(got, str) and got.strip():
            return got.strip()
    except Exception:  # noqa: BLE001 — config must never stop a reading
        pass
    if kind == WORDS:
        return WORDS_DEFAULT
    try:
        picked = see_quick()
    except Exception as exc:  # noqa: BLE001 — a broken bundle scan says so, plainly
        raise NoReader(f"okuro could not look for a model that can see pictures here "
                       f"({type(exc).__name__})") from exc
    if not picked:
        raise NoReader("no model on this computer can read pictures yet; activate one "
                       f"that can see, or name one in {_CONVENTION[PICTURE]}")
    return picked


def _engine_for(kind: str):
    spec = configured_engine(kind)
    prefix, _, rest = spec.partition(":")
    if rest and prefix in ENGINE_KINDS:
        return ENGINE_KINDS[prefix](rest)
    return ENGINE_KINDS["gateway"](spec)


#: Test seam: (Thing kind) -> the engine that reads it outside an isolation.
ENGINE_FOR: Callable[[str], Any] = _engine_for


def writer_engine(iso):
    """The isolation's effective writer (selected helper or mode default) as
    a reader engine — the rule the translator follows: inside an isolation a
    language-model step NAMES the isolation's writer, never okuro's routing.
    Reached at the endpoint the bridge config gives that provider (default:
    okuro's gateway); the isolation's route guard judges that real config,
    so a writer that is not a local-http provider on this computer is
    refused, never swapped for another model."""
    from okuro.bridge import config as bridge_config
    from okuro.inference.prompt_assistant import isolation_writer

    provider, model = isolation_writer(iso)
    cfg = dict(bridge_config.get_provider(provider) or {})
    base = str(cfg.get("endpoint") or bridge_config.LOCAL_FALLBACK_ENDPOINT).rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    return GatewayEngine(model, base=base, kind="writer", provider=provider, config=cfg)


def engine_for(kind: str):
    """The engine that reads a ``kind`` Thing here: inside an isolation,
    words go to its writer (picture readings keep the configured vision
    engine); otherwise the configured engine (:data:`ENGINE_FOR`)."""
    if kind == WORDS:
        from okuro.extensions.isolation import current

        iso = current()
        if iso is not None:
            return writer_engine(iso)
    return ENGINE_FOR(kind)


# --- prompt and grammar -------------------------------------------------------------------

_PICTURE_SYSTEM = (
    "You read pictures for a creative canvas. You answer with JSON only.\n"
    "Pick up to 5 handles that are most useful to reuse from THIS picture, most useful first. "
    "Name only what is really in it: never a handle for something that is not there, and "
    "never a placeholder such as none or not applicable.\n"
    "Handle names (family): who: Person, People, Clothes, Object, Place; look: Style, Colours, "
    "Light, Pose, Framing, Mood; words: Text.\n"
    "If the picture is not a plain photo (painting, watercolour, drawing, 3D render, poster), "
    "Style is one of the handles and its peek names the medium. "
    "Use Person for one person, People for several. Use Text only when readable text is in the "
    "picture.\n"
    "Each handle has a peek: what this picture holds for that handle, at most 12 words, concrete "
    "(colours, materials, counts), no full sentences.\n"
    "description: one line, at most 20 words.")
_WORDS_SYSTEM = (
    "You read texts for a creative canvas. You answer with JSON only.\n"
    "Pick up to 5 handles that are most useful to reuse from THIS text, most useful first. "
    "Name only what is really in it: never a handle for something that is not there, and "
    "never a placeholder such as none or not applicable.\n"
    "Handle names: Meaning, Tone, Characters, Places, Story beats, Lines.\n"
    "Use Characters only when people or beings are in the text, Places only when places are, "
    "Lines only for lines worth reusing word for word (shortened, no quote marks).\n"
    "Each handle has a peek: what this text holds for that handle, at most 12 words, concrete, "
    "no full sentences.\n"
    "description: one line, at most 20 words.")


def system_prompt(kind: str) -> str:
    """The system turn — the SAME for read, focus and lens on a kind, so the
    [system][Thing] prefix is shared and cached by the engine."""
    return _PICTURE_SYSTEM if kind == PICTURE else _WORDS_SYSTEM


def question(kind: str, lens: Optional[dict] = None, focus: Optional[dict] = None) -> str:
    """The last turn: what is asked of the Thing (after it)."""
    noun = "picture" if kind == PICTURE else "text"
    part = f" Only this part of the {noun}: {focus['text']}." if focus else ""
    if lens:
        return (f"{lens['question']}{part} Answer with one handle named {lens['name']}: its peek "
                f"answers in at most 12 words; the description answers in one line.")
    if focus:
        return (f"Read only this part of the {noun}: {focus['text']}. Pick 1 to 5 handles about "
                f"that part only; the description says what that part is.")
    return f"Read this {noun}."


def _lit(text: str) -> str:
    """A GBNF string literal matching ``text`` exactly."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def grammar(kind: str, *, lens: Optional[dict] = None, focus: Optional[dict] = None) -> str:
    """The GBNF the engine answers in: no whitespace, handles first, then the
    description; names from the vocabulary (a lens: its own name, one
    handle); every peek and the description capped by WORD count."""
    if lens:
        names, low, high = [lens["name"]], 1, 1
    else:
        names = [n for n, _ in VOCAB[kind]]
        low, high = (1 if focus else MIN_HANDLES), MAX_HANDLES
    more = f' ("," handle){{{low - 1},{high - 1}}}' if high > 1 else ""
    return "\n".join([
        'root ::= "{\\"handles\\":[" handle' + more
        + ' "],\\"description\\":\\"" line "\\"}"',
        'handle ::= "{\\"name\\":" name ",\\"peek\\":\\"" peek "\\"}"',
        "name ::= " + " | ".join(_lit(json.dumps(n, ensure_ascii=False)) for n in names),
        f'peek ::= word (" " word){{0,{GRAMMAR_PEEK_WORDS - 1}}}',
        f'line ::= word (" " word){{0,{GRAMMAR_DESCRIPTION_WORDS - 1}}}',
        r'word ::= [^ "\\\n\r\t]{1,' + str(WORD_CHARS) + "}",
    ])


def picture_data_uri(path, *, side: int = PICTURE_SIDE) -> str:
    """The picture as a JPEG data URI, longest side ``side`` px (never enlarged)."""
    from PIL import Image, ImageOps

    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        r = side / max(im.size)
        if r < 1:
            im = im.resize((max(1, round(im.size[0] * r)), max(1, round(im.size[1] * r))),
                           Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=PICTURE_QUALITY)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def build_body(engine_id: str, kind: str, thing_part: Any, *, lens: Optional[dict] = None,
               focus: Optional[dict] = None) -> dict:
    """The chat-completions body: [system][the Thing][the question].
    Penalties are set neutral on purpose: the gateway fills a repetition
    penalty for any request without ``response_format`` (bridge.local.
    with_anti_repetition), and under a grammar it only pushes away from the
    quote that closes a peek — longer answers, slower reads."""
    if kind == PICTURE:
        content = [{"type": "image_url", "image_url": {"url": thing_part}},
                   {"type": "text", "text": question(kind, lens, focus)}]
    else:
        content = f"{thing_part}\n\n---\n{question(kind, lens, focus)}"
    return {"model": engine_id, "stream": False, "max_tokens": MAX_TOKENS,
            "temperature": TEMPERATURE, "seed": SEED,
            "repeat_penalty": 1.0, "frequency_penalty": 0.0, "presence_penalty": 0.0,
            "grammar": grammar(kind, lens=lens, focus=focus),
            "messages": [{"role": "system", "content": system_prompt(kind)},
                         {"role": "user", "content": content}]}


# --- the answer: validate and repair ------------------------------------------------------

#: WHICH peeks the filler filter may judge (review v2 B1): only the handles
#: that DESCRIBE the Thing in the model's own words. Never a QUOTED handle —
#: picture Text, a words Lines peek found in the words read — and never a lens
#: or focus answer: those are content or the answer to the person's own
#: question, where "None visible", "Nothing", "Name: Anna Keller", "Tel:044 …",
#: "@john_doe" or "No survivors were found" are real. A Lines peek that is NOT
#: in the words read is the model's own text and is judged.
QUOTED = {PICTURE: frozenset({"Text"}), WORDS: frozenset({"Lines"})}
DESCRIPTIVE = {k: frozenset(n for n, _ in VOCAB[k]) - QUOTED[k] for k in THINGS}

#: A descriptive peek that says "nothing here" — forced-output filler, never
#: shown. A GRAMMAR of absence on the WHOLE peek (case-folded, outer
#: punctuation and brackets stripped), not a phrase list:
#:   - a negation alone ("none", "n/a", "keine");
#:   - an ELLIPTICAL absence: negation + up to 3 words + a status word ("none
#:     available", "no characters mentioned", "nicht vorhanden"). A finite verb
#:     makes it a sentence, not a placeholder: "No survivors were found" stays;
#:   - "there are none", "not in the text", a lone "unknown" / "empty";
#:   - a sentence that is ONLY about the Thing lacking something ("the text does
#:     not mention any characters", "the picture shows no people", "Der Text
#:     nennt keine Figuren", "Es gibt keine Orte"); "the picture shows no fear,
#:     only calm" goes on, so it stays;
#:   - an UNKNOWN status, alone or after up to 2 words ("Unspecified", "Place
#:     unknown", "Ort unbekannt", "not specified in text"); "Unknown man in a
#:     coat" goes on, so it stays;
#:   - nothing / nowhere in particular ("Nothing in particular", "Nowhere in
#:     particular", "nichts Besonderes", "nirgends").
_NEG = (r"(?:none|nothing|nobody|no one|no|not|n\.? ?/?a\.?|nil|null|kein(?:e[rs]?)?|nichts|"
        r"niemand|nicht)")
_STATUS = (r"(?:available|applicable|mentioned|present|shown|given|found|visible|stated|"
           r"described|named|provided|specified|identified|included|known|relevant|listed|"
           r"depicted|erwähnt|vorhanden|genannt|zutreffend|angegeben|angabe|angaben|bekannt|"
           r"sichtbar)")
_AUX = (r"(?:is|are|was|were|be|been|being|has|have|had|ist|sind|war|waren|wird|wurde|"
        r"wurden|hat|haben)")
_THING_WORD = r"(?:text|picture|image|photo)"
_UNKNOWN = (r"(?:unknown|unclear|unspecified|undefined|unnamed|not specified|not stated|"
            r"not given|unbekannt|unklar|unbenannt|nicht angegeben|nicht bekannt|nicht genannt)")
_KEIN = r"(?:kein(?:e[nrs]?)?)"
_IN_THING = rf"(?: in (?:(?:the|this) )?{_THING_WORD}| im (?:text|bild))?"
FILLER = re.compile(
    rf"^(?:{_NEG}(?:(?: (?!{_AUX}\b)\w+){{0,3}} {_STATUS})?"
    rf"|unknown|unclear|empty|unbekannt|unklar|leer|k\.? ?a\.?"
    rf"|there (?:are|is) (?:none|nothing|no \w+)"
    rf"|not (?:in|from|part of) (?:the|this) {_THING_WORD}"
    rf"|(?:the|this) {_THING_WORD} (?:does not|doesn't) (?:mention|contain|show|have|include|"
    rf"name|depict)(?: any| a| an)?(?: \w+){{0,2}}"
    rf"|(?:the|this) {_THING_WORD} (?:has|contains|shows|mentions|names|lists|includes) no"
    rf"(?: \w+){{1,2}}"
    rf"|(?:der|dieser) text (?:nennt|erwähnt|enthält|beschreibt|zeigt|hat) {_KEIN}(?: \w+){{0,2}}"
    rf"|(?:das|dieses) (?:bild|foto) (?:zeigt|enthält|hat) {_KEIN}(?: \w+){{0,2}}"
    rf"|es gibt {_KEIN}(?: \w+){{0,2}}"
    rf"|(?:\w+ ){{0,2}}{_UNKNOWN}{_IN_THING}"
    rf"|(?:nothing|nichts|nowhere|nirgends|nirgendwo)(?: (?:in particular|special|specific|"
    rf"of note|notable|besonderes|bestimmtes|auffälliges))?)$")
#: "No <the handle's own noun>" is filler for THAT handle, whatever follows of
#: status ("No characters", "Keine Charaktere", "No characters are mentioned in
#: the text"); "No colours, only black and white" goes on, so it stays.
HANDLE_NOUNS = {
    "Person": r"person|people|one|someone|personen?|menschen?",
    "People": r"people|persons?|personen|menschen|leute",
    "Clothes": r"clothes|clothing|garments?|kleidung",
    "Object": r"objects?|items?|things?|gegenst(?:a|ä)nde?|objekte?",
    "Place": r"places?|locations?|settings?|backgrounds?|orte?",
    "Style": r"style|stil",
    "Colours": r"colou?rs?|farben?",
    "Light": r"light|lighting|licht",
    "Pose": r"poses?",
    "Framing": r"framing",
    "Mood": r"mood|stimmung",
    "Meaning": r"meaning|bedeutung",
    "Tone": r"tone|ton",
    "Characters": r"characters?|people|persons?|figures?|charaktere|figuren|personen",
    "Places": r"places?|locations?|settings?|orte?",
    "Story beats": r"story|story beats?|beats?|events?|plot|handlung",
}
#: Handles whose aspect CAN be an absence: "No colours" on a black-and-white
#: picture, "No light" on a dark one, is real information — the negated-noun
#: rule never applies to them (review v3 N14).
ABSENCE_IS_AN_ASPECT = frozenset({"Colours", "Light"})
_NOUN_RX = {name: re.compile(
    rf"^{_NEG}(?: \w+)? (?:{nouns})(?:(?: {_AUX})? {_STATUS})?"
    rf"(?: in (?:the|this) {_THING_WORD})?$") for name, nouns in HANDLE_NOUNS.items()}
#: Fragments of the READING'S OWN JSON format leaking into a descriptive peek
#: (measured: "0. Description: …", "0._description:_lines:Recipe:500"). Only
#: our own shape: an underscore + one of our keys, a position number before a
#: key, a run of key: fragments, braces, a quoted key. An ordinary "Word:
#: value" ("Name: Anna Keller", "Tel:044 …", "SKU:12345", "Today: Oat Latte")
#: is not ours and stays.
JUNK = (r"(?<![a-z0-9])_(?:description|peek|handles|name|lines)\b",
        r"\b\d+\.\s?_?(?:description|peek|handles|name|lines)\s*:",
        r"\b[a-z_]+:[a-z_]\w*:",
        r"[{}]",
        r'"(?:handles|name|peek|description)"\s*:')
_JUNK_RX = [re.compile(rx, re.I) for rx in JUNK]
_OUTER = " \t.,:;!?()[]{}'\"«»„“”‚‘’–—-*"


def is_filler(text: str, handle: Optional[str] = None) -> bool:
    """Is this DESCRIPTIVE peek filler — a fragment of our own JSON format, no
    word at all ("-", "?"), an absence (:data:`FILLER`), or the absence of
    ``handle``'s own noun? Callers
    ask it only for peeks the filter may judge (:func:`judged`)."""
    t = " ".join(str(text or "").split())
    if any(rx.search(t) for rx in _JUNK_RX):
        return True
    t = t.casefold().strip(_OUTER)
    if not t or FILLER.match(t):          # no word at all ("-", "?"), or an absence
        return True
    if handle in ABSENCE_IS_AN_ASPECT:
        return False
    rx = _NOUN_RX.get(handle or "")
    return bool(rx and rx.match(t))


_QUOTE_MARKS = str.maketrans({c: " " for c in "\"'«»„“”‚‘’`"})


def _plain(text: str) -> str:
    return " ".join(str(text or "").translate(_QUOTE_MARKS).casefold().split()).strip(_OUTER)


def quoted(peek: str, source: Optional[str]) -> bool:
    """Is ``peek`` quoted from ``source`` — every fragment (split at "...",
    "…" and ";", the ways a model joins or shortens quotes) found in it?"""
    if not source:
        return False
    src = _plain(source)
    frags = [f for f in (_plain(x) for x in re.split(r"\.\.\.|…|;", str(peek or ""))) if f]
    return bool(frags) and all(f in src for f in frags)


def judged(kind: str, name: str, peek: str, *, answer: bool = False,
           source: Optional[str] = None) -> bool:
    """May the filler filter judge this peek? Never a lens or focus answer
    (``answer``), never picture Text, never a Lines peek quoted from the words
    read; every descriptive handle, and a Lines peek that is not in them."""
    if answer:
        return False
    if name in DESCRIPTIVE.get(kind, ()):
        return True
    if name in QUOTED.get(kind, ()):
        return kind == WORDS and source is not None and not quoted(peek, source)
    return False


#: Free-standing marks a trimmed text never ends on ("a - b -" -> "a - b");
#: a WORD keeps its own marks ("C++", "A+").
_DANGLING = frozenset({"-", "–", "—", "/", "&", "+", "|", "·"})
#: Separators stripped from the last word of a cut text ("wind," -> "wind").
_CUT_STRIP = ",;:"


def trim_words(text: Any, cap: int) -> str:
    """``text`` cut to at most ``cap`` WHOLE words (split on whitespace, never
    inside a word), quote marks and backslashes dropped; a cut text does not
    end on a free-standing mark or a separator ("rain, wind," -> "rain, wind";
    "a - b -" -> "a - b"; "eleven C++" stays)."""
    words = str(text or "").replace('"', "").replace("\\", "").split()
    if len(words) <= cap:
        return " ".join(words)
    kept = words[:cap]
    while kept and kept[-1] in _DANGLING:
        kept.pop()
    if kept:
        kept[-1] = kept[-1].rstrip(_CUT_STRIP) or kept[-1]
    return " ".join(w for w in kept if w)


_HANDLE_RX = re.compile(r'\{\s*"name"\s*:\s*"((?:[^"\\]|\\.)*)"\s*,\s*"peek"\s*:\s*"((?:[^"\\]|\\.)*)"')
_DESC_RX = re.compile(r'"description"\s*:\s*"((?:[^"\\]|\\.)*)"')


def _loose(text: str) -> tuple[list, Optional[str]]:
    """What a broken or cut answer still holds: every complete handle and
    the description, read pattern by pattern."""
    def un(s: str) -> str:
        try:
            return json.loads(f'"{s}"')
        except ValueError:
            return s

    handles = [{"name": un(n), "peek": un(p)} for n, p in _HANDLE_RX.findall(text)]
    d = _DESC_RX.search(text)
    return handles, (un(d.group(1)) if d else None)


def parse_answer(text: str, kind: str, *, lens: Optional[dict] = None,
                 focus: Optional[dict] = None, source: Optional[str] = None) -> tuple:
    """``(handles [{name, family, peek}], description, repairs [str])`` from
    an engine's answer. The grammar makes the answer exact on llama.cpp; this
    holds the shape for any engine: JSON found inside fences or prose, a cut
    answer read up to its last whole handle, names mapped to the vocabulary
    (aliases, case), unknown names and duplicates dropped, peeks and the
    description cut to their word caps, at most 5 handles; filler dropped
    only where :func:`judged` allows it (``source``: the words read, for a
    words Thing). ReaderError when no handle okuro knows is left."""
    repairs: list[str] = []
    raw = str(text or "").strip()
    data = None
    start, end = raw.find("{"), raw.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(raw[start:end + 1])
        except ValueError:
            data = None
    if start > 0 or (end >= 0 and end < len(raw) - 1):
        repairs.append("text around the JSON")
    if isinstance(data, dict) and isinstance(data.get("handles"), list):
        items, desc = data["handles"], data.get("description")
    else:
        items, desc = _loose(raw)
        repairs.append("answer was not whole JSON")
    known = {n.casefold(): n for n, _ in VOCAB[kind]}
    aliases = _ALIASES.get(kind, {})
    handles: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            repairs.append("a handle was not an object")
            continue
        got = " ".join(str(item.get("name") or "").split())
        if lens:
            # one handle, named by the lens — an engine without the grammar
            # may name it otherwise; the first one is the lens's answer
            name, family = lens["name"], LENS_FAMILY
        else:
            name = known.get(got.casefold()) or aliases.get(got.casefold())
            family = family_of(kind, name) if name else None
        if name is None:
            repairs.append(f"unknown handle {got[:40]!r}")
            continue
        if name != got:
            repairs.append(f"name {got[:40]!r} -> {name!r}")
        if any(h["name"] == name for h in handles):
            repairs.append(f"second {name!r}")
            continue
        # judged on the whole peek (junk may sit past the shown cap), then
        # trimmed to the shown cap: expected (the grammar allows more), not a repair
        answer = bool(lens or focus)
        if (judged(kind, name, item.get("peek"), answer=answer, source=source)
                and is_filler(item.get("peek"), handle=name)):
            repairs.append(f"filler peek for {name!r} dropped")
            continue
        peek = trim_words(item.get("peek"), PEEK_WORDS)
        if not peek:
            repairs.append(f"empty peek for {name!r}")
            continue
        handles.append({"name": name, "family": family, "peek": peek})
    if len(handles) > (1 if lens else MAX_HANDLES):
        repairs.append(f"{len(handles)} handles cut")
        handles = handles[:1 if lens else MAX_HANDLES]
    if not handles:
        dropped = sum(r.startswith("filler peek") for r in repairs)
        raise ReaderError("the reader's answer named no part okuro knows"
                          + (f" ({dropped} filler peek{'s' if dropped != 1 else ''} dropped)"
                             if dropped else ""))
    # a plain read's description is the model's own words; a lens or focus
    # description answers the person's question and is never judged
    if not (lens or focus) and desc and is_filler(desc):
        repairs.append("filler description dropped")
        desc = ""
    description = trim_words(desc, DESCRIPTION_WORDS)
    if not description:
        repairs.append("no description")
    return handles, description, repairs


# --- keys ---------------------------------------------------------------------------------

def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _global_loads(code: types.CodeType) -> set[str]:
    """The module globals a function READS (LOAD_GLOBAL / LOAD_NAME — not
    attribute names), nested code (lambdas, generators) included."""
    names = {i.argval for i in dis.get_instructions(code)
             if i.opname in ("LOAD_GLOBAL", "LOAD_NAME") and isinstance(i.argval, str)}
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            names |= _global_loads(const)
    return names


def _fp(value: Any) -> Any:
    """A JSON-able, order-stable picture of a rule value."""
    if isinstance(value, re.Pattern):
        return ["re", value.pattern, int(value.flags)]
    if isinstance(value, dict):
        return ["dict", sorted([json.dumps(_fp(k), sort_keys=True),
                                json.dumps(_fp(v), sort_keys=True)] for k, v in value.items())]
    if isinstance(value, (set, frozenset)):
        return ["set", sorted(json.dumps(_fp(v), sort_keys=True) for v in value)]
    if isinstance(value, (list, tuple)):
        return ["seq", [_fp(v) for v in value]]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if callable(value):
        mod, name = getattr(value, "__module__", ""), getattr(value, "__qualname__", "")
        return ["callable", f"{mod}.{name}"]
    return ["value", repr(value)]


def _walk_rules(entry: Callable) -> tuple[dict, dict]:
    """From ``entry``: every function of this module it reaches (by global
    reads, transitively) -> its source, and every other global they read ->
    its value. Modules, classes and loggers are not rules."""
    g = globals()
    todo, sources, values = [entry], {}, {}
    while todo:
        fn = todo.pop()
        key = f"{fn.__module__}.{fn.__qualname__}"
        if key in sources:
            continue
        try:
            sources[key] = inspect.getsource(fn)
        except (OSError, TypeError):
            sources[key] = repr(fn)
        for name in sorted(_global_loads(fn.__code__)):
            if name not in g:
                continue
            value = g[name]
            if isinstance(value, types.FunctionType):
                if value.__module__ == __name__:
                    todo.append(value)
                else:
                    sources[f"{value.__module__}.{value.__qualname__}"] = (
                        inspect.getsource(value) if value.__code__ else repr(value))
            elif not isinstance(value, (types.ModuleType, type, logging.Logger)):
                values[name] = value
    return sources, values


def rules_globals() -> list[str]:
    """The module constants the parse rules read (names), for tests."""
    return sorted(_walk_rules(parse_answer)[1])


def rules_fingerprint() -> dict:
    """What the server applies to an engine's answer, DERIVED: the source of
    every function :func:`parse_answer` reaches and the value of every module
    constant they read (filler grammar, noun rules, quote marks, junk, trim
    marks, vocabulary, caps …). A rule added or edited anywhere on that path
    changes reader_version — none can be forgotten (review S2-a v3 S5)."""
    sources, values = _walk_rules(parse_answer)
    return {"code": sources, "values": {k: _fp(v) for k, v in sorted(values.items())}}


#: What varies per request is a key part of its own (the Thing's sha, the
#: lens, the focus); the reader is derived with these in their place.
_V_PART = {PICTURE: "{picture}", WORDS: "{words}"}
_V_LENS = {"name": "{lens}", "question": "{question}"}
_V_FOCUS = {"text": "{focus}"}


def reader_recipe(engine_id: str, kind: str) -> dict:
    """Everything that makes a reading what it is, but the request's own
    parts: the exact bodies sent for a read, a focus, a lens and both
    (:func:`build_body` — model, system prompt, question texts, grammar,
    max_tokens, temperature, seed, penalties), everything the server applies
    to the answer (:func:`rules_fingerprint`: trim, filler, junk, vocabulary,
    caps), and how a picture is prepared (longest side, JPEG quality)."""
    bodies = [build_body(engine_id, kind, _V_PART[kind], lens=lens, focus=focus)
              for lens, focus in ((None, None), (None, _V_FOCUS), (_V_LENS, None),
                                  (_V_LENS, _V_FOCUS))]
    # what the server keeps of an answer (trim, filler, junk, vocabulary …) is
    # part of the reader too — DERIVED from the parse code, never listed by hand
    recipe: dict = {"kind": kind, "bodies": bodies, "parse": rules_fingerprint()}
    if kind == PICTURE:
        recipe["picture"] = {"side": PICTURE_SIDE, "format": "JPEG", "quality": PICTURE_QUALITY}
    return recipe


def reader_version(engine_id: str, kind: str) -> str:
    """hash(:func:`reader_recipe`) — derived, never typed: a reading is served
    only for the exact reader that made it."""
    return _sha(json.dumps(reader_recipe(engine_id, kind), sort_keys=True,
                           ensure_ascii=False).encode("utf-8"))[:16]


def _norm(text: Any) -> str:
    return " ".join(str(text or "").split())


def lens_key(lens: Optional[dict]) -> str:
    """'' or the lens as canonical JSON {name, question} (a renamed or
    re-worded lens is another key)."""
    if not lens:
        return ""
    return json.dumps({"name": lens["name"], "question": lens["question"]},
                      sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def focus_key(focus: Optional[dict]) -> str:
    if not focus:
        return ""
    return _sha(json.dumps({"text": focus["text"].casefold()}, sort_keys=True,
                           ensure_ascii=False).encode())[:16]


# --- the store ----------------------------------------------------------------------------

def _db():
    from okuro.extensions.isolation import scoped_db

    return scoped_db()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _set(db, reading_id: str, **cols) -> None:
    cols["updated_at"] = _now()
    names = ", ".join(f"{k} = ?" for k in cols)
    db.execute(f"UPDATE studio_readings SET {names} WHERE id = ?", (*cols.values(), reading_id))


def _row(db, reading_id: str) -> Optional[dict]:
    row = db.fetchone("SELECT * FROM studio_readings WHERE id = ?", (str(reading_id),))
    return dict(row) if row else None


def _answer(row: dict, *, cached: bool = False) -> dict:
    """The reading as the API answers it."""
    handles = json.loads(row["handles"]) if row.get("handles") else []
    lens = json.loads(row["lens"]) if row.get("lens") else None
    return {
        "id": row["id"], "state": row["state"], "thing": row["thing"],
        "asset": row.get("asset_id"), "cached": cached,
        "handles": [{"id": f"{row['id']}.{i}", "name": h["name"], "family": h["family"],
                     "peek": h["peek"]} for i, h in enumerate(handles)],
        "description": row.get("description") or "", "reader": row["reader"],
        "reader_version": row["reader_version"], "ms": row.get("ms"),
        "lens": lens, "focus": json.loads(row["focus"]) if row.get("focus") else None,
        "says": row.get("says") if row["state"] in OPEN_STATES else None,
        "error": row.get("error") if row["state"] in (FAILED, REFUSED) else None,
    }


# --- what is read -------------------------------------------------------------------------

@dataclass
class _Thing:
    kind: str
    sha: str
    asset: Optional[str] = None
    words: Optional[str] = None
    #: the way to a picture or words of a kind not read as it is
    #: (media/studio_readable.via_of) — None: read as it is
    via: Optional[str] = None


def _words_of_asset(row: dict, path) -> str:
    text = path.read_bytes().decode("utf-8", errors="replace")
    return _checked_words_len(text)


def _checked_words_len(text: str) -> str:
    text = text.replace("\r\n", "\n").strip()
    if not text:
        raise ReaderError("there are no words to read")
    if len(text) > MAX_WORDS_CHARS:
        raise ReaderError(f"these words are too long to read at once ({len(text)} characters; "
                          f"at most {MAX_WORDS_CHARS})")
    return text


def _thing(asset: Optional[str], text: Optional[str]) -> _Thing:
    if bool(asset) == bool(text and str(text).strip()):
        raise ReaderError("read needs a picture (asset) or words (text) — one of them")
    if text:
        words = _checked_words_len(str(text))
        return _Thing(WORDS, _sha(words.encode("utf-8")), words=words)
    from okuro.assets import store

    row = store.get_asset(str(asset))
    if not row:
        raise NotFound("there is no such item here")
    path = store.resolve_file(row)
    if path is None:
        raise NotFound("this item's file is gone")
    from okuro.media import studio_readable as SR

    # which reader: THE rule (SR.reads_as) — the one the page asks through
    # GET /api/make/handles. A medium read as it is needs no palette.
    media = SR._media_of_row(row)
    if not SR.reads_directly(media):
        return _derived_thing(row, path)
    if SR.reads_as(media) == PICTURE:
        if (row.get("mime") or "").endswith("svg+xml"):
            raise ReaderError("a drawing in SVG is not read yet")
        return _Thing(PICTURE, _sha(path.read_bytes()), asset=row["id"])
    words = _words_of_asset(row, path)
    return _Thing(WORDS, _sha(words.encode("utf-8")), asset=row["id"], words=None)


def _derived_thing(row: dict, path) -> _Thing:
    """Any other kind: read through the shortest way the live palette has to a
    picture or words (media/studio_readable — C2 G3), or a plain refusal that
    says why. The cache key is the file AND its way: another way is another
    reading."""
    from okuro.media import studio_readable as SR
    from okuro.media.studio_runs import palette

    media = SR._media_of_row(row)
    live = list(palette())
    steps = SR.path_to_words(media, live)
    if not steps:
        raise ReaderError(SR.unreadable_says(media))
    via = SR.via_of(steps)
    sha = _sha(f"{SR.file_sha(path)}|{via}".encode("utf-8"))
    return _Thing(SR.reads_as(media, live), sha, asset=row["id"], via=via)


def _lens(lens: Any, db) -> Optional[dict]:
    """None, a saved lens (by id or name), or an ad-hoc {name, question}."""
    if lens is None or lens == "":
        return None
    if isinstance(lens, str):
        row = db.fetchone("SELECT id, name, question FROM studio_lenses WHERE id = ? OR name = ?",
                          (lens, _norm(lens)))
        if not row:
            raise NotFound(f"there is no question {lens!r} here")
        return {"name": row["name"], "question": row["question"]}
    if isinstance(lens, dict):
        return _clean_lens(lens.get("name"), lens.get("question"))
    raise ReaderError("a question is a saved question's id or name, or {name, question}")


def _clean_lens(name: Any, q: Any) -> dict:
    name = _norm(name)
    if not name:
        raise ReaderError("a question needs a name")
    if len(name) > MAX_LENS_NAME:
        raise ReaderError(f"a question's name has at most {MAX_LENS_NAME} characters")
    if '"' in name or "\\" in name:
        raise ReaderError("a question's name has no quote marks or backslashes")
    q = _norm(q) or f"How would you describe the {name} of this?"
    if len(q) > MAX_LENS_QUESTION:
        raise ReaderError(f"a question has at most {MAX_LENS_QUESTION} characters")
    return {"name": name, "question": q}


# --- a property read on demand (okuro-studio gaps G1 / G2) --------------------------------

def vocab_name(kind: str, word: Any) -> Optional[str]:
    """The vocabulary handle ``word`` names on a ``kind`` Thing — its own name
    or an alias ("lighting" -> Light), any case — or None (a word of the
    person's own, "energy")."""
    w = _norm(word).casefold()
    if not w:
        return None
    name = next((n for n, _f in VOCAB.get(kind, ()) if n.casefold() == w), None)
    return name or _ALIASES.get(kind, {}).get(w)


def property_lens(kind: str, word: Any) -> dict:
    """THE question one named property is read by on demand: a lens named by
    the vocabulary handle the word means (G1: a handle the main reading did not
    pick — it holds 1-5 of 12), else by the word itself (G2: "+ Property"),
    asking the default question. One rule for both, so a property read once is
    found again by its name: the lens is the reading's cache key."""
    return _clean_lens(vocab_name(kind, word) or word, None)


def property_found(kind: str, name: str, peek: Any) -> bool:
    """Did an on-demand read of property ``name`` find it? :func:`parse_answer`
    never judges a lens answer as filler (it answers the person's question),
    but a VOCABULARY property asked on demand is descriptive: "no person
    visible" says it is not there (:func:`judged` + :func:`is_filler`). A word
    of the person's own is always an answer."""
    return not (judged(kind, name, str(peek or "")) and is_filler(peek, handle=name))


def _focus(focus: Any) -> Optional[dict]:
    if focus is None or focus == {}:
        return None
    if not isinstance(focus, dict) or set(focus) - {"text"}:
        raise ReaderError("focus is {text} — a few words naming the part (a point or a mask "
                          "is not read yet)")
    text = _norm(focus.get("text"))
    if not text:
        return None
    if len(text) > MAX_FOCUS_CHARS:
        raise ReaderError(f"a focus has at most {MAX_FOCUS_CHARS} characters")
    return {"text": text}


# --- the worker ---------------------------------------------------------------------------

_lock = threading.Lock()
_inflight: dict[str, Future] = {}
_seen: dict[str, float] = {}
_pool: list = []
#: Test seam: how the worker pauses between asks.
SLEEP: Callable[[float], None] = time.sleep
#: Test seam: the clock abandonment is measured on.
CLOCK: Callable[[], float] = time.monotonic


class _DaemonPool:
    """``workers`` DAEMON threads taking (future, fn, args) from one queue.
    Daemon on purpose — MakeQueue's rule (media/make.py): a reading in
    flight never holds the API process at exit; an open reading is re-armed
    by the next GET or POST after the restart, so a dropped one costs
    nothing. (A ThreadPoolExecutor's workers are joined at interpreter exit,
    queued items included — review S2-a S3 measured 3 x sleep(3) -> 6.07 s;
    one engine call may last CALL_TIMEOUT_S.)"""

    def __init__(self, workers: int):
        self._q: "queue.SimpleQueue" = queue.SimpleQueue()
        self._threads = [threading.Thread(target=self._loop, name=f"studio-reader-{i}",
                                          daemon=True) for i in range(max(1, workers))]
        for t in self._threads:
            t.start()

    def submit(self, fn: Callable, *args: Any) -> Future:
        fut: Future = Future()
        self._q.put((fut, fn, args))
        return fut

    def _loop(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                return
            fut, fn, args = item
            if not fut.set_running_or_notify_cancel():     # cancelled while queued
                continue
            try:
                fut.set_result(fn(*args))
            except BaseException as exc:  # noqa: BLE001 — handed to the future
                fut.set_exception(exc)

    def shutdown(self, *, wait: bool = True, cancel_futures: bool = False,
                 timeout: float = 30.0) -> None:
        if cancel_futures:
            while True:
                try:
                    item = self._q.get_nowait()
                except queue.Empty:
                    break
                if item is not None:
                    item[0].cancel()
        for _ in self._threads:
            self._q.put(None)
        if wait:
            for t in self._threads:
                t.join(timeout)


def _executor() -> _DaemonPool:
    with _lock:
        if not _pool:
            _pool.append(_DaemonPool(WORKERS))
        return _pool[0]


def _touch(reading_id: str) -> None:
    with _lock:
        _seen[reading_id] = CLOCK()


def _abandoned(reading_id: str) -> bool:
    with _lock:
        return CLOCK() - _seen.get(reading_id, 0.0) > ABANDON_S


def _pause(db, reading_id: str, why: str) -> None:
    """Nobody is waiting: stop here, keep the reading open (waiting) — the
    next POST or GET starts it again."""
    _set(db, reading_id, state=WAITING,
         says=f"paused: {why} and nobody is waiting — asking again starts it")


def _arm(reading_id: str, iso) -> Future:
    """Start the reading's worker unless one runs for it already."""
    with _lock:
        fut = _inflight.get(reading_id)
        if fut is not None and not fut.done():
            return fut
    ex = _executor()
    with _lock:
        fut = _inflight.get(reading_id)
        if fut is not None and not fut.done():
            return fut
        fut = ex.submit(_work, reading_id, iso)
        _inflight[reading_id] = fut
    fut.add_done_callback(lambda f, rid=reading_id: _forget(rid, f))
    return fut


def _forget(reading_id: str, fut: Future) -> None:
    with _lock:
        if _inflight.get(reading_id) is fut:
            _inflight.pop(reading_id, None)


def _in_flight(reading_id: str) -> bool:
    with _lock:
        fut = _inflight.get(reading_id)
        return fut is not None and not fut.done()


def _work(reading_id: str, iso) -> None:
    from okuro.extensions import isolation

    scope = isolation.entered(iso) if iso is not None else contextlib.nullcontext()
    with scope:
        db = _db()
        try:
            _work_in_scope(db, reading_id, iso)
        except Exception as exc:  # noqa: BLE001 — a reading never stays open on a bug
            log.exception("studio reader: reading %s failed", reading_id)
            _set(db, reading_id, state=FAILED, says=None,
                 error=f"the reading broke: {type(exc).__name__}: {exc}"[:500])


def _work_in_scope(db, reading_id: str, iso) -> None:
    from okuro.extensions import isolation

    row = _row(db, reading_id)
    if row is None or row["state"] not in OPEN_STATES:
        return
    if _abandoned(reading_id):          # waited in line while nobody asked about it
        _pause(db, reading_id, "it waited in line")
        return
    kind = row["thing"]
    lens = json.loads(row["lens"]) if row["lens"] else None
    focus = json.loads(row["focus"]) if row["focus"] else None
    try:
        engine = engine_for(kind)
    except NoReader as exc:             # nothing here can read it: say so, plainly
        _set(db, reading_id, state=FAILED, says=None, error=str(exc)[:500])
        return
    # honest words for the wait: a reader that is not up loads first
    _set(db, reading_id, state=READING, error=None,
         says=SAYS_LOADING if getattr(engine, "running", lambda: None)() is False
         else SAYS_READING)
    # what reaches the model: the Thing (a picture's file, or words) and the
    # person's own words (focus, lens) — checked first inside an isolation
    words = row["words"]
    picture_path = None
    if row["asset_id"]:
        from okuro.assets import store

        asset = store.get_asset(row["asset_id"])
        path = store.resolve_file(asset) if asset else None
        if path is None:
            _set(db, reading_id, state=FAILED, says=None, error="the item's file is gone")
            return
        if asset.get("kind") not in ("image", "illustration", "text"):
            # a kind read through a way to a picture or words (C2 G3)
            from okuro.media import studio_readable as SR
            from okuro.media.studio_runs import palette

            steps = SR.path_to_words(SR._media_of_row(asset), palette())
            if not steps:
                _set(db, reading_id, state=FAILED, says=None,
                     error=SR.unreadable_says(SR._media_of_row(asset)))
                return
            _set(db, reading_id, says=SR.says_for(steps))
            try:
                picture_path, got_words = SR.derive(asset, path, steps)
                if got_words is not None:
                    words = _checked_words_len(got_words)
            except (SR.CannotDerive, ReaderError) as exc:
                _set(db, reading_id, state=FAILED, says=None, error=str(exc)[:500])
                return
        elif kind == PICTURE:
            picture_path = path
        else:
            words = _words_of_asset(asset, path)
    texts = [t for t in ((focus or {}).get("text"), (lens or {}).get("name"),
                         (lens or {}).get("question"), words) if t]
    with contextlib.ExitStack() as stack:
        if iso is not None:
            try:
                if picture_path is not None:
                    file = isolation.asset_input(row["asset_id"], port="read")
                    if file is None:        # fail closed: an unchecked picture is never read
                        raise ReaderError("the picture could not be handed to the input check")
                    isolation.check_inputs(iso, [file], reads=isolation.READS_INPUT)
                stack.enter_context(isolation.checked_words(iso, texts,
                                                            reads=isolation.READS_WORDS))
            except Exception as exc:  # noqa: BLE001 — the isolation's refusal, in its words
                _set(db, reading_id, state=REFUSED, says=None, error=str(exc)[:500] or "refused")
                return
            # the engine's real route (its provider config — a writer that is
            # a CLI provider is a cloud model) and the endpoint the call uses
            provider, cfg = (getattr(engine, "route", None)
                             or ("okuro-gateway", {"type": "local-http",
                                                   "endpoint": engine.endpoint}))
            why = isolation.refuse_route(provider, cfg, engine.endpoint)
            if why:
                _set(db, reading_id, state=REFUSED, says=None, error=why)
                return
        _ask(db, reading_id, row, engine, kind, picture_path, words, lens, focus)


def _in_words(seconds: float) -> str:
    """``45 s`` / ``5 min``."""
    s = max(0.0, float(seconds or 0.0))
    return f"{int(round(s))} s" if s < 90 else f"{int(round(s / 60))} min"


def _ask(db, reading_id, row, engine, kind, picture_path, words, lens, focus) -> None:
    """Ask the engine until it answers. Every wait (no GPU room, an engine
    that does not answer) is followed by the abandonment check: nobody asked
    for ABANDON_S -> paused, never another ask."""
    busy = down = timeouts = starts = 0
    while True:
        try:
            engine_id = engine.id
            if reader_version(engine_id, kind) != row["reader_version"]:
                _set(db, reading_id, state=FAILED, says=None,
                     error="the reader changed since this reading was asked — read it again")
                return
            part = picture_data_uri(picture_path) if kind == PICTURE else words
            body = build_body(engine_id, kind, part, lens=lens, focus=focus)
            t0 = time.monotonic()
            with asking_for(PURPOSE_PICTURE if kind == PICTURE else PURPOSE_WORDS):
                got = engine.chat(body)
            ms = int((time.monotonic() - t0) * 1000)
        except EngineStartFailed as exc:
            # NOT "no room": the engine's start failed — honour Retry-After
            starts += 1
            wait = exc.retry_after_s if exc.retry_after_s is not None else START_RETRY_DEFAULT_S
            if starts > START_RETRIES or wait > START_WAIT_MAX_S:
                when = f" — okuro tries its start again in {_in_words(wait)}" if wait else ""
                _set(db, reading_id, state=FAILED, says=None,
                     error=f"the reader could not start: {exc}{when}"[:500])
                log.info("studio reader: %s failed — its engine did not start (%s, retry "
                         "after %.0fs)", reading_id, exc.cause or exc.kind, wait)
                return
            _set(db, reading_id, state=WAITING,
                 says=f"the reader did not start — trying again in {_in_words(wait)}"[:300])
            SLEEP(max(wait, BUSY_RETRY_S))
            if _abandoned(reading_id):
                _pause(db, reading_id, "the reader did not start")
                return
            continue
        except EngineBusy as exc:
            busy += 1
            _set(db, reading_id, state=WAITING,
                 says=f"no room on the GPU yet — waiting for it (asked {busy}×)")
            log.info("studio reader: %s waits for GPU room (%s)", reading_id, exc)
            SLEEP(BUSY_RETRY_S)
            if _abandoned(reading_id):
                _pause(db, reading_id, "no room on the GPU")
                return
            continue
        except EngineDown as exc:
            timeouts += isinstance(exc, EngineTimeout)
            if down >= len(DOWN_RETRIES_S) or timeouts > TIMEOUT_RETRIES:
                _set(db, reading_id, state=FAILED, says=None, error=str(exc)[:500])
                return
            _set(db, reading_id, state=WAITING,
                 says=f"the reader is not answering — trying again ({exc})"[:300])
            SLEEP(DOWN_RETRIES_S[down])
            down += 1
            if _abandoned(reading_id):
                _pause(db, reading_id, "the reader is not answering")
                return
            continue
        except EngineFailed as exc:
            _set(db, reading_id, state=FAILED, says=None, error=str(exc)[:500])
            return
        choice = (got.get("choices") or [{}])[0]
        text = ((choice.get("message") or {}).get("content") or "")
        try:
            handles, description, repairs = parse_answer(
                text, kind, lens=lens, focus=focus, source=words if kind == WORDS else None)
        except ReaderError as exc:
            _set(db, reading_id, state=FAILED, says=None, error=str(exc))
            return
        if repairs:
            log.info("studio reader: %s repaired (%s): %s", reading_id, engine_id,
                     "; ".join(repairs)[:300])
        _set(db, reading_id, state=DONE, says=None, error=None, ms=ms,
             handles=json.dumps([{k: h[k] for k in ("name", "family", "peek")} for h in handles],
                                ensure_ascii=False),
             description=description)
        return


# --- the API ------------------------------------------------------------------------------

def read(asset: Optional[str] = None, text: Optional[str] = None, *, lens: Any = None,
         focus: Any = None, wait_s: Optional[float] = None) -> dict:
    """Read a Thing (a store item, or typed words) -> the reading. A cached
    reading answers at once (``cached`` true). Otherwise the reading's worker
    starts (or keeps running) and this waits up to ``wait_s`` for it; a
    reading not done by then answers ``waiting`` / ``reading`` — poll
    :func:`get`. A failed or refused reading asked again is read again.
    The cache is per CONTENT, the answer per REQUEST: ``asset`` is the item
    asked about, even when another item with the same bytes was read first."""
    from okuro.extensions import isolation

    isolation.refuse_if_denied("Reading")
    iso = isolation.current()
    db = _db()
    thing = _thing(asset, text)
    lens_v = _lens(lens, db)
    if isinstance(lens, dict) and lens_v and not _norm(lens.get("question")):
        # a property named without a question (+ Property, a handle read on
        # demand): THE property lens — the same word is the same reading
        lens_v = property_lens(thing.kind, lens_v["name"])
    focus_v = _focus(focus)
    engine = engine_for(thing.kind)
    try:
        engine_id = engine.id
    except (EngineDown, EngineBusy) as exc:
        raise EngineDown(f"the reader cannot be named now: {exc}") from exc
    version = reader_version(engine_id, thing.kind)
    key = (thing.sha, version, lens_key(lens_v), focus_key(focus_v))
    found = db.fetchone(
        "SELECT * FROM studio_readings WHERE content_sha = ? AND reader_version = ? "
        "AND lens = ? AND focus_key = ?", key)
    if found and found["state"] == DONE:
        return _asked(_answer(dict(found), cached=True), thing)
    if found is None:
        db.execute(
            "INSERT OR IGNORE INTO studio_readings (id, asset_id, content_sha, thing, words, "
            "reader, reader_version, lens, focus_key, focus, state, says) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (str(uuid.uuid4()), thing.asset, thing.sha, thing.kind, thing.words, engine_id,
             version, key[2], key[3], json.dumps(focus_v, ensure_ascii=False) if focus_v else None,
             WAITING, "in line to be read"))
        found = db.fetchone(
            "SELECT * FROM studio_readings WHERE content_sha = ? AND reader_version = ? "
            "AND lens = ? AND focus_key = ?", key)
        if found["state"] == DONE:
            return _asked(_answer(dict(found), cached=True), thing)
    elif found["state"] in (FAILED, REFUSED):
        _set(db, found["id"], state=WAITING, says="in line to be read", error=None,
             asset_id=thing.asset or found["asset_id"])
    reading_id = found["id"]
    _touch(reading_id)
    fut = _arm(reading_id, iso)
    wait = INLINE_WAIT_S if wait_s is None else max(0.0, float(wait_s))
    if wait:
        try:
            fut.result(timeout=wait)
        except Exception:  # noqa: BLE001 — not done in time (or broke): the row says which
            pass
    return _asked(_answer(_row(db, reading_id)), thing)


#: The answer of :func:`stored` when okuro has not read this Thing (by this
#: reader, with this question) yet: nothing is started by asking.
UNREAD = "unread"


def stored(asset: Optional[str] = None, text: Optional[str] = None, *, lens: Any = None,
           focus: Any = None) -> dict:
    """The reading of a Thing okuro ALREADY HAS — read only (class A11: opening a
    page never writes). The DONE reading :func:`read` would answer at once
    (``cached`` true) for the same content, reader version, question and focus;
    anything else (never read, still open, failed, or the reader cannot be named
    now) answers ``{state: "unread", asset, says}``. No row is written, no worker
    is armed, no reader is loaded: a page shows what it has and starts a reading
    (:func:`read`) only when the person asks for one."""
    from okuro.extensions import isolation

    isolation.refuse_if_denied("Reading")
    db = _db()
    thing = _thing(asset, text)
    lens_v = _lens(lens, db)
    if isinstance(lens, dict) and lens_v and not _norm(lens.get("question")):
        lens_v = property_lens(thing.kind, lens_v["name"])
    focus_v = _focus(focus)
    unread = {"state": UNREAD, "asset": thing.asset, "says": "okuro has not read this yet"}
    try:
        engine_id = engine_for(thing.kind).id
    except Exception:  # noqa: BLE001 — no reader named now: nothing is known for it
        return unread
    key = (thing.sha, reader_version(engine_id, thing.kind), lens_key(lens_v), focus_key(focus_v))
    found = db.fetchone(
        "SELECT * FROM studio_readings WHERE content_sha = ? AND reader_version = ? "
        "AND lens = ? AND focus_key = ?", key)
    if found and found["state"] == DONE:
        return _asked(_answer(dict(found), cached=True), thing)
    return unread


def _asked(answer: dict, thing: "_Thing") -> dict:
    """The answer to THIS request: its own item (None for typed words). The
    row's ``asset_id`` is the item the worker reads the bytes from."""
    answer["asset"] = thing.asset
    return answer


def get(reading_id: str, asset: Optional[str] = None) -> dict:
    """A reading of this scope -> its answer (NotFound). An open reading
    whose worker is gone (okuro restarted, or it paused because nobody was
    waiting) is started again. ``asset``: the item the poll asks about — the
    answer names it, as POST did (the cache is per content, the answer per
    request); an item whose content is not what this reading read is refused
    (ReaderError). Without it, ``asset`` is the item whose bytes were read."""
    from okuro.extensions import isolation

    db = _db()
    row = _row(db, reading_id)
    if row is None:
        raise NotFound("there is no such reading here")
    asked = None
    if asset:
        asked = _thing(asset, None)
        if asked.sha != row["content_sha"]:
            raise ReaderError("this item is not what this reading read")
    if row["state"] in OPEN_STATES:
        _touch(reading_id)
        if not _in_flight(reading_id):
            _arm(reading_id, isolation.current())
    answer = _answer(row)
    return _asked(answer, asked) if asked is not None else answer


# --- pre-load: keep the readers ready while Studio is shown ----------------------------

_warm_lock = threading.Lock()
#: engine id -> {state, says, gpu, thread}: what this process knows of each reader
_WARM: dict[str, dict] = {}
_WARM_SAYS = {
    W_READY: None,
    W_LOADING: SAYS_LOADING,
    W_NO_ROOM: "no free room on the GPU now — it loads when there is room",
    W_COLD: "the reader loads on its first reading",
}


def _touch_s() -> float:
    """How often a shown Studio touches a ready reader: well inside the
    gateway's idle clock (a third of it), at most WARM_TOUCH_MAX_S."""
    try:
        from okuro.inference.gateway import idle_unload_s

        idle = float(idle_unload_s())
    except Exception:  # noqa: BLE001
        idle = 0.0
    return min(WARM_TOUCH_MAX_S, max(30.0, idle / 3.0)) if idle > 0 else WARM_TOUCH_MAX_S


def _warm_refused(iso, engine) -> Optional[str]:
    """Inside an isolation: may this engine be loaded at all? Only a local-http
    route on this computer (the route rule of isolation.refuse_route — a warm
    carries no words, so there is no word check to pass)."""
    from okuro.extensions import isolation

    provider, cfg = (getattr(engine, "route", None)
                     or ("okuro-gateway", {"type": "local-http", "endpoint": engine.endpoint}))
    if (cfg or {}).get("type", "cli") != "local-http":
        return isolation.REFUSED_CLOUD.format(provider=provider or "this provider")
    if not isolation.is_loopback(engine.endpoint):
        return isolation.REFUSED_ENDPOINT.format(provider=provider or "this provider",
                                                 endpoint=engine.endpoint or "no address")
    return None


def _warm_worker(engine_id: str, engine, iso=None) -> None:
    from okuro.extensions import isolation

    # inside the isolation it was asked from: its calls say only "private work"
    scope = isolation.entered(iso) if iso is not None else contextlib.nullcontext()
    try:
        with scope:
            got = engine.warm()
        update = {"state": W_READY, "gpu": got.get("gpu"), "retry_s": None}
    except EngineStartFailed as exc:
        # its start failed: not "waiting for room" — say why, ask after Retry-After
        update = {"state": W_UNREACHABLE, "says": f"the reader did not start: {exc}"[:300],
                  "retry_s": exc.retry_after_s}
    except EngineBusy:
        update = {"state": W_NO_ROOM}
    except EngineOnRaid as exc:
        update = {"state": W_REFUSED, "says": str(exc)}
    except EngineCold:
        update = {"state": W_COLD}
    except EngineDown as exc:
        update = {"state": W_UNREACHABLE, "says": str(exc)[:300]}
    except EngineFailed as exc:
        update = {"state": W_UNREACHABLE, "says": str(exc)[:300]}
    except Exception as exc:  # noqa: BLE001 — a warm never breaks anything
        log.exception("studio reader: keeping %s ready failed", engine_id)
        update = {"state": W_UNREACHABLE, "says": f"{type(exc).__name__}: {exc}"[:300]}
    update.setdefault("says", _WARM_SAYS.get(update["state"]))
    update.setdefault("retry_s", None)
    with _warm_lock:
        entry = _WARM.setdefault(engine_id, {})
        entry.update(update)
        entry.pop("thread", None)


def _warm_one(engine_id: str, engine, iso=None) -> dict:
    """Ask for ``engine`` to be kept ready (one background attempt at a
    time) -> what is known of it now."""
    with _warm_lock:
        entry = _WARM.setdefault(engine_id, {"state": None})
        thread = entry.get("thread")
        if thread is None or not thread.is_alive():
            # what to say while this attempt runs: up already (another reading,
            # another process) = ready; else the LAST outcome (no room, cold …)
            # stands until this attempt ends; nothing known yet = loading
            if entry.get("state") != W_READY:
                if getattr(engine, "running", lambda: None)():
                    entry["state"] = W_READY
                elif entry.get("state") is None:
                    entry["state"] = W_LOADING
                entry["says"] = entry.get("says") if entry["state"] in (W_UNREACHABLE, W_REFUSED) \
                    else _WARM_SAYS.get(entry["state"])
            thread = threading.Thread(target=_warm_worker, args=(engine_id, engine, iso),
                                      name=f"studio-reader-warm-{engine_id[:24]}", daemon=True)
            entry["thread"] = thread
            thread.start()
        return {k: entry.get(k) for k in ("state", "says", "gpu", "retry_s")}


_WARM_ORDER = (W_LOADING, W_NO_ROOM, W_COLD, W_UNREACHABLE, W_REFUSED, W_READY)


def warm(kinds: Optional[Iterable[str]] = None) -> dict:
    """Keep the reader engine(s) for ``kinds`` (default: every Thing kind the
    reader reads, :data:`THINGS`) ready — engines named by the reader's own
    config (:func:`engine_for`; inside an isolation words are its writer), never
    by name here. Answers at once; a load runs in the background, into free
    room only, one kind after the other (:data:`THINGS` order). ``{state, engines: [{kinds, engine, state, says, gpu}],
    retry_s}`` — ask again after ``retry_s`` while Studio is shown."""
    from okuro.extensions import isolation

    want = list(kinds) if kinds is not None else list(THINGS)
    bad = [k for k in want if k not in THINGS]
    if bad:
        raise ReaderError(f"{', '.join(map(str, bad))} is not read yet — "
                          f"{' and '.join(THINGS)} are")
    iso = isolation.current()
    out: list[dict] = []
    by_id: dict[str, dict] = {}
    for kind in dict.fromkeys(want):
        try:
            engine = engine_for(kind)
        except NoReader as exc:         # nothing here can read this kind: nothing to keep ready
            out.append({"kinds": [kind], "engine": None, "state": W_UNREACHABLE,
                        "says": str(exc)[:300], "gpu": None})
            continue
        why = _warm_refused(iso, engine) if iso is not None else None
        if why:
            out.append({"kinds": [kind], "engine": getattr(engine, "name", None),
                        "state": W_REFUSED, "says": why, "gpu": None})
            continue
        if not hasattr(engine, "warm"):
            # an engine kind that cannot be kept ready: it loads on its first reading
            out.append({"kinds": [kind], "engine": getattr(engine, "name", None),
                        "state": W_COLD, "says": _WARM_SAYS[W_COLD], "gpu": None})
            continue
        try:
            engine_id = engine.id
        except (EngineDown, EngineFailed) as exc:
            out.append({"kinds": [kind], "engine": getattr(engine, "name", None),
                        "state": W_UNREACHABLE, "says": str(exc)[:300], "gpu": None})
            continue
        by_id.setdefault(engine_id, {"engine": engine, "kinds": []})["kinds"].append(kind)
    # IN KIND ORDER: a later reader loads only once every earlier one is no
    # longer waiting — on a busy machine the free room goes to the picture
    # reader (the one a drop needs first), never raced away by the words one.
    # A later reader that is UP is still touched (a touch loads nothing).
    first_waiting: Optional[list] = None
    for engine_id, e in by_id.items():
        if first_waiting is not None and not getattr(e["engine"], "running", lambda: None)():
            out.append({"kinds": e["kinds"], "engine": engine_id, "state": W_NO_ROOM,
                        "says": f"loads after the {' and '.join(first_waiting)} reader",
                        "gpu": None})
            continue
        got = _warm_one(engine_id, e["engine"], iso)
        out.append({"kinds": e["kinds"], "engine": engine_id, **got})
        if first_waiting is None and got["state"] in (W_LOADING, W_NO_ROOM):
            first_waiting = e["kinds"]
    states = [o["state"] for o in out]
    state = next((s for s in _WARM_ORDER if s in states), W_READY)
    retry = {W_LOADING: WARM_LOADING_RETRY_S, W_NO_ROOM: WARM_NO_ROOM_RETRY_S}.get(state, _touch_s())
    # a reader whose start failed is asked again no sooner than its Retry-After
    held = [float(o["retry_s"]) for o in out if o.get("retry_s")]
    if held:
        retry = max(retry, max(held))
    for o in out:
        o.pop("retry_s", None)
    return {"state": state, "engines": out, "retry_s": retry}


def drain_warm(timeout: float = 10.0) -> None:
    """Wait for every warm attempt to end (tests)."""
    deadline = time.monotonic() + timeout
    while True:
        with _warm_lock:
            alive = [e["thread"] for e in _WARM.values() if e.get("thread") is not None
                     and e["thread"].is_alive()]
        if not alive:
            return
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("studio reader warm attempts still running")
        alive[0].join(left)


def list_lenses() -> list[dict]:
    return [dict(r) for r in _db().fetchall(
        "SELECT id, name, question, created_at FROM studio_lenses ORDER BY created_at, name")]


def add_lens(name: Any, q: Any = None) -> dict:
    """A saved lens {id, name, question, created_at}; LensTaken for a name in use."""
    lens = _clean_lens(name, q)
    db = _db()
    taken = db.fetchone("SELECT id, name, question, created_at FROM studio_lenses WHERE name = ?",
                        (lens["name"],))
    if taken:
        raise LensTaken(dict(taken))
    lid, now = str(uuid.uuid4()), _now()
    db.execute("INSERT INTO studio_lenses (id, name, question, created_at) VALUES (?, ?, ?, ?)",
               (lid, lens["name"], lens["question"], now))
    return {"id": lid, **lens, "created_at": now}


def delete_lens(lens_id: str) -> bool:
    cur = _db().execute("DELETE FROM studio_lenses WHERE id = ?", (str(lens_id),))
    return int(getattr(cur, "rowcount", 0) or 0) == 1


# --- test seams ---------------------------------------------------------------------------

def drain(timeout: float = 10.0) -> None:
    """Wait for every reading worker to end (tests)."""
    deadline = time.monotonic() + timeout
    while True:
        with _lock:
            futs = [f for f in _inflight.values() if not f.done()]
        if not futs:
            return
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("studio reader workers still running")
        futs[0].result(timeout=left)


def reset() -> None:
    """Forget workers, the pool and the alias cache (tests)."""
    global ENGINE_FOR, SLEEP, CLOCK
    with _lock:
        pools = list(_pool)
        _pool.clear()
        _inflight.clear()
        _seen.clear()
    for p in pools:
        p.shutdown(wait=True, cancel_futures=True)
    _ALIAS_CACHE.clear()
    with _warm_lock:
        _WARM.clear()
    ENGINE_FOR = _engine_for
    SLEEP = time.sleep
    CLOCK = time.monotonic


__all__ = ["ABSENCE_IS_AN_ASPECT", "DESCRIPTIVE", "DONE", "ENGINE_FOR",
           "ENGINE_KINDS", "EngineBusy", "EngineCold", "EngineDown", "EngineFailed",
           "EngineStartFailed",
           "EngineTimeout", "FAILED", "FAMILIES", "FILLER", "GatewayEngine", "HANDLE_NOUNS",
           "JUNK", "LENS_FAMILY", "LensTaken", "NoReader", "NotFound", "PICTURE", "QUOTED",
           "READING",
           "REFUSED", "ReaderError", "SAYS_LOADING", "SAYS_READING", "VOCAB", "WAITING", "WORDS",
           "WORDS_DEFAULT",
           "add_lens", "build_body", "configured_engine", "delete_lens", "drain", "drain_warm",
           "engine_for", "family_of", "focus_key", "get", "grammar", "is_filler", "judged",
           "lens_key", "list_lenses", "parse_answer", "picture_data_uri", "question", "quoted",
           "read", "reader_recipe", "reader_version", "reset", "rules_fingerprint",
           "rules_globals", "see_quick", "system_prompt", "trim_words", "vocabulary", "warm",
           "writer_engine"]
