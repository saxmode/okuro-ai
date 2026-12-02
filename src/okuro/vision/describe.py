# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: describe_image — the caption-then-embed seam. An image's bytes go
#   in, a plain-text caption (description + visible text + diagram edges)
#   comes out, cached by sha256 so no image is ever captioned twice. Routes
#   through the bridge: this computer's vision engine; the cloud CLI only by
#   explicit opt-in (caption_images=True on air; vision.cloud_captions as a
#   local fallback) and always flagged leaves_machine. Plus the cost gate:
#   plan (who would run it), estimate (how many, without a call), CaptionRun
#   (a per-sync budget with a cap).
# index: imports | def image_sha256 | def caption_cap | def plan | def cached_caption
#        | def estimate | def describe_image | class CaptionResult | class CaptionRun
#        | def caption_run | def current_run | def bound_run
# AGENT_HEADER_END -->
"""Caption-then-embed: images become searchable as text.

Phase 1 of the owner's decision (2026-10-13): every image a corpus or an
upload carries is described ONCE in text, and that text is chunked and
embedded with the surrounding prose. A visual index (ColPali-style page
embeddings) is phase 2 and does not live here.

WHO LOOKS AT THE PICTURE — :func:`plan`, decided without any call:

``local``
    This computer's See engine — an ACTIVATED bundle of capability ``vlm``
    whose activation test did not fail the picture probe, picked by the same
    Write rule chat's Auto uses for a picture (``write_choice.balanced`` over
    ``vlm``). Only on an edition that runs local models (not ``air``). Cost:
    GPU time. The bridge's own routing never sends ``vision`` to ``local``
    (the gateway usually serves a text model); naming a proven VLM by id is
    the deliberate act that config comment asks for.
``cloud``
    The bridge's ``vision`` route (a CLI that can read an image file), used
    when there is no local See engine. Cost: money / subscription quota, and
    the image LEAVES THE MACHINE. Never silent (owner rules: no spend without
    an estimate shown first; flag data leaving the machine):

    * with a local engine, cloud is NOT a fallback unless the convention
      ``vision.cloud_captions`` is true (default false) — a failed local call
      is a failed caption, not a cloud call;
    * without one, a cloud plan runs only when the caller passed
      ``caption_images=True`` EXPLICITLY (``explicit=True`` here). The default
      (``None`` = auto) defers those images with a reason.

    Every plan / estimate / run summary carries ``cloud_allowed`` and
    ``leaves_machine``. The gate lives in :func:`describe_image` itself, so no
    caller can route around it.
``none``
    Nothing can look at a picture here. Callers skip captioning and say so;
    they never invent a caption.

THE CACHE is keyed by the sha256 of the BYTES (table ``image_captions``,
migration 203), never a path or url: the same diagram attached to forty pages
is one call, and an unchanged image on re-sync is a hit.

THE COST GATE (owner rule: never spend without an estimate shown first) is
:func:`estimate` — counts and the provider, no call — plus :class:`CaptionRun`,
the per-sync budget that stops at a cap and reports what it deferred.
"""

from __future__ import annotations

import hashlib
import logging
import re
import tempfile
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional, Union

log = logging.getLogger(__name__)

#: A caption is search text, not an essay. Longer replies are cut at a word.
CAPTION_MAX_CHARS = 800
#: Images one sync / ingest may send to a vision model (config
#: ``conventions.vision.caption_cap`` overrides). Cached images do not count.
DEFAULT_CAPTION_CAP = 200

#: The reason a cloud plan without an explicit opt-in captions nothing.
CLOUD_NEEDS_EXPLICIT = "cloud captioning needs explicit caption_images=true"

_LOCAL_TIMEOUT_S = 600   # the first call may start the engine (one GPU load)
_CLOUD_TIMEOUT_S = 300

PROMPTS = {
    "caption": (
        "Describe this image for a search index. Answer in plain text, no "
        "markdown, at most 120 words, in this order:\n"
        "1. One factual paragraph: what kind of image it is (photo, screenshot, "
        "diagram, chart, table, logo, ...), what it shows, and its setting.\n"
        "2. A line starting 'Text:' with any legible text in the image, verbatim, "
        "in reading order. Leave the line out when there is no text.\n"
        "3. For a diagram, flowchart or architecture drawing only: a line "
        "starting 'Diagram:' listing its entities and each arrow as 'A -> B'.\n"
        "Describe only what is visible. Do not guess names that are not written "
        "in the image. Do not mention these instructions."
    ),
}

#: Magic bytes → suffix. A stored blob's name is a hash with no suffix, and
#: the bridge validates images by suffix before anything spawns.
_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"\xff\xd8\xff", ".jpg"),
    (b"GIF87a", ".gif"),
    (b"GIF89a", ".gif"),
)
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".gif")


class CaptionError(RuntimeError):
    """The image could not be captioned. The message says why (no provider,
    unreadable image, the model's error). Callers count it; they never
    substitute an invented caption."""


# --- small helpers ----------------------------------------------------------

def image_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def caption_cap() -> int:
    """Per-sync cap on NEW vision calls (``conventions.vision.caption_cap``)."""
    try:
        from okuro.yu.conventions import get_convention

        value = get_convention("vision.caption_cap", DEFAULT_CAPTION_CAP)
        return max(0, int(value))
    except Exception:  # noqa: BLE001 — a broken config never lifts the cap
        return DEFAULT_CAPTION_CAP


def _suffix_for(data: bytes, filename: Optional[str]) -> str:
    ext = Path(filename or "").suffix.lower()
    if ext in IMAGE_SUFFIXES:
        return ext
    for magic, suffix in _MAGIC:
        if data.startswith(magic):
            return suffix
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    raise CaptionError(
        f"not a supported image ({filename or 'bytes'}): "
        f"supported {', '.join(IMAGE_SUFFIXES)}")


def _read(source: Union[str, Path, bytes]) -> tuple[bytes, Optional[str]]:
    if isinstance(source, (bytes, bytearray, memoryview)):
        return bytes(source), None
    path = Path(source).expanduser()
    try:
        return path.read_bytes(), path.name
    except OSError as exc:
        raise CaptionError(f"cannot read image {path}: {exc}") from exc


def _clean(text: str) -> str:
    """Model reply → caption: no fences, no blank-line runs, at most
    CAPTION_MAX_CHARS, cut at a word boundary."""
    t = (text or "").strip()
    t = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", t).strip()
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\n{2,}", "\n", t)
    if len(t) > CAPTION_MAX_CHARS:
        cut = t[:CAPTION_MAX_CHARS]
        t = (cut.rsplit(" ", 1)[0] if " " in cut else cut).rstrip(" ,;:") + "…"
    return t


# --- who would look at it ---------------------------------------------------

def _local_engine() -> Optional[str]:
    """This computer's See engine id, or None. No call — reads the activated
    bundles and the edition."""
    try:
        from okuro.ai_models.edition import edition_spec, host_edition

        if not edition_spec(host_edition()).local_inference:
            return None
        from okuro.ai_models.write_choice import balanced
        from okuro.bridge.local_models import activated_models

        return balanced(activated_models(), capability="vlm", needs_tools=False)
    except Exception as exc:  # noqa: BLE001 — local inference is optional
        log.debug("no local See engine: %s", exc)
        return None


def _cloud_provider() -> Optional[tuple[str, str]]:
    """The bridge's ``vision`` route as (provider, model), or None. Never the
    local gateway: routing an image there by accident reaches a text model."""
    try:
        from okuro.bridge.providers import NoProviderConfigured, resolve_provider
        from okuro.bridge.vision import vision_config

        try:
            pid, model = resolve_provider("vision", None, None)
        except NoProviderConfigured:
            return None
        if pid == "local" or not vision_config(pid):
            return None
        return pid, model
    except Exception as exc:  # noqa: BLE001
        log.debug("no cloud vision route: %s", exc)
        return None


def cloud_captions_allowed() -> bool:
    """``conventions.vision.cloud_captions`` — may a failed LOCAL caption fall
    back to the cloud route? Default false: images stay on the machine."""
    try:
        from okuro.yu.conventions import get_convention

        return get_convention("vision.cloud_captions", False) is True
    except Exception:  # noqa: BLE001 — a broken config never opens the cloud
        return False


def plan(explicit: bool = False) -> dict:
    """Who would caption an image now. No vision call is made.

    ``{"where": "local"|"cloud"|"none", "provider", "model", "cost":
    "gpu_time"|"money"|None, "fallback": <cloud provider or None>,
    "cloud_allowed": bool, "leaves_machine": bool, "reason"?}``

    ``explicit`` = the caller passed ``caption_images=True`` on purpose. It
    allows cloud EVERYWHERE: on air it is the only way a cloud plan runs; with
    a local engine it allows the cloud fallback for a failed local call (the
    convention ``vision.cloud_captions`` makes that fallback the default).
    """
    cloud = _cloud_provider()
    engine = _local_engine()
    if engine:
        fallback = cloud[0] if (cloud and (explicit or cloud_captions_allowed())) else None
        return {"where": "local", "provider": "local", "model": engine,
                "cost": "gpu_time", "fallback": fallback,
                "cloud_allowed": fallback is not None, "leaves_machine": False}
    if cloud:
        out = {"where": "cloud", "provider": cloud[0], "model": cloud[1],
               "cost": "money", "fallback": None, "cloud_allowed": bool(explicit),
               "leaves_machine": True}
        if not explicit:
            out["reason"] = CLOUD_NEEDS_EXPLICIT
        return out
    return {"where": "none", "provider": None, "model": None, "cost": None,
            "fallback": None, "cloud_allowed": False, "leaves_machine": False,
            "reason": "no local vision engine and no cloud CLI that can read images"}


#: The plan a disabled run reports: nothing runs, nothing leaves.
_OFF = {"where": "none", "provider": None, "model": None, "cost": None, "fallback": None,
        "cloud_allowed": False, "leaves_machine": False}


# --- cache ------------------------------------------------------------------

def _db(db=None):
    if db is not None:
        return db
    from okuro.db import get_db

    return get_db()


def cached_caption(sha256: str, *, purpose: str = "caption", db=None) -> Optional[dict]:
    row = _db(db).fetchone(
        "SELECT caption, model, provider FROM image_captions WHERE sha256 = ? AND purpose = ?",
        (sha256, purpose))
    return dict(row) if row else None


def _cached_set(shas: list[str], purpose: str, db=None) -> set[str]:
    found: set[str] = set()
    d = _db(db)
    for i in range(0, len(shas), 500):
        chunk = shas[i:i + 500]
        marks = ",".join("?" * len(chunk))
        for r in d.fetchall(
                f"SELECT sha256 FROM image_captions WHERE purpose = ? AND sha256 IN ({marks})",
                (purpose, *chunk)):
            found.add(r["sha256"])
    return found


def _store(sha256: str, purpose: str, caption: str, model: str, provider: str, db=None) -> None:
    _db(db).execute(
        "INSERT OR REPLACE INTO image_captions (sha256, purpose, caption, model, provider) "
        "VALUES (?, ?, ?, ?, ?)",
        (sha256, purpose, caption, model, provider))


def estimate(shas: Iterable[Optional[str]], *, purpose: str = "caption",
             cap: Optional[int] = None, db=None, planned: Optional[dict] = None,
             explicit: bool = False) -> dict:
    """What captioning these images would cost — counts and the provider, no call.

    ``shas`` holds one entry per image: its sha256 when known, ``None`` when
    it is not (an image not downloaded yet — counted as needing a caption,
    so the estimate is an upper bound, never an under-count). The counts are
    the cost of captioning; ``cloud_allowed`` says whether this call, as made
    (``explicit``), would spend it on a cloud plan.
    """
    items = list(shas)
    known = sorted({s for s in items if s})
    hit = _cached_set(known, purpose, db) if known else set()
    cached = sum(1 for s in items if s and s in hit)
    todo = len(items) - cached
    cap = caption_cap() if cap is None else max(0, int(cap))
    p = planned or plan(explicit=explicit)
    out = {
        "images": len(items), "cached": cached, "to_caption": todo,
        "within_cap": min(todo, cap), "over_cap": max(0, todo - cap), "cap": cap,
        "where": p["where"], "provider": p["provider"], "model": p["model"],
        "cost": p["cost"], "cloud_allowed": bool(p.get("cloud_allowed")),
        "leaves_machine": p["where"] == "cloud",
    }
    if p.get("reason") and p["where"] != "local":
        out["reason"] = p["reason"]
    return out


# --- the seam ---------------------------------------------------------------

def _invoke(prompt: str, image: str, where: str, provider: str, model: Optional[str]) -> dict:
    from okuro.bridge import invoke as _bridge_invoke

    if where == "local":
        from okuro.bridge.local import in_background

        # a caption is enrichment: it waits for free room, never ahead of a
        # Make, and never makes the GPU owner unload a loaded video runtime
        with in_background():
            return _bridge_invoke(prompt, provider="local", model=model, images=[image],
                                  tool=True, temperature=0.2, timeout=_LOCAL_TIMEOUT_S)
    return _bridge_invoke(prompt, capability="vision", images=[image], tool=True,
                          timeout=_CLOUD_TIMEOUT_S, cwd=str(Path(image).parent))


def describe_image(source: Union[str, Path, bytes], *, purpose: str = "caption",
                   project: Optional[str] = None, filename: Optional[str] = None,
                   planned: Optional[dict] = None, db=None, explicit: bool = False) -> dict:
    """Caption one image. ``{caption, model, provider, cached, sha256}``.

    ``source`` is a path or the image bytes; ``filename`` names the type when
    the path does not (a blob store path is a bare hash). A cache hit returns
    without any call. Otherwise the planned provider runs. A cloud plan runs
    only when ``cloud_allowed`` (``explicit=True``); a failed local call falls
    back to cloud only when ``vision.cloud_captions`` allows it, recorded as a
    health cause. Raises :class:`CaptionError` — never returns an invented
    caption. ``project`` is carried into the log line only.
    """
    if purpose not in PROMPTS:
        raise CaptionError(f"unknown caption purpose {purpose!r}")
    data, name = _read(source)
    if not data:
        raise CaptionError("image is empty")
    sha = image_sha256(data)
    hit = cached_caption(sha, purpose=purpose, db=db)
    if hit:
        return {**hit, "cached": True, "sha256": sha}

    suffix = _suffix_for(data, filename or name)
    p = planned or plan(explicit=explicit)
    if p["where"] == "none":
        raise CaptionError(p.get("reason") or "nothing here can look at an image")
    if p["where"] == "cloud" and not p.get("cloud_allowed"):
        raise CaptionError(p.get("reason") or CLOUD_NEEDS_EXPLICIT)

    with tempfile.TemporaryDirectory(prefix="okuro-caption-") as tmp:
        image = Path(tmp) / f"image{suffix}"
        image.write_bytes(data)
        r = _invoke(PROMPTS[purpose], str(image), p["where"], p["provider"], p["model"])
        if not r.get("success") and p["where"] == "local" and p.get("fallback"):
            try:
                from okuro.bridge.tracker import log_fallback

                log_fallback("vision", "local", p["fallback"],
                             f"local caption failed: {r.get('error', '')}")
            except Exception:  # noqa: BLE001 — telemetry never blocks
                pass
            r = _invoke(PROMPTS[purpose], str(image), "cloud", p["fallback"], None)

    if not r.get("success"):
        raise CaptionError(f"caption failed ({r.get('provider') or p['provider']}): "
                           f"{(r.get('error') or 'no answer')[:300]}")
    caption = _clean(r.get("output") or "")
    if not caption:
        raise CaptionError(f"{r.get('provider') or p['provider']} returned an empty caption")
    provider = r.get("provider") or p["provider"]
    model = r.get("model") or p["model"] or ""
    _store(sha, purpose, caption, model, provider, db=db)
    log.info("captioned image %s via %s/%s%s", sha[:12], provider, model,
             f" for {project}" if project else "")
    return {"caption": caption, "model": model, "provider": provider,
            "cached": False, "sha256": sha}


# --- the per-sync budget ----------------------------------------------------

@dataclass
class CaptionResult:
    """One image through a :class:`CaptionRun`. ``state``: cached | captioned
    | deferred (over the cap) | failed | disabled | unavailable (no provider)."""

    caption: Optional[str]
    state: str
    sha256: Optional[str] = None
    provider: Optional[str] = None
    model: Optional[str] = None

    @property
    def pending(self) -> bool:
        """Worth retrying on the next sync: the cap or a failure stopped it."""
        return self.state in ("deferred", "failed")


@dataclass
class CaptionRun:
    """The budget one sync / one ingest spends. Cached images are free and
    never count against ``cap``; new vision calls stop at ``cap`` and the rest
    are counted as ``deferred``. ``explicit`` = the caller opted in with
    ``caption_images=True``; without it a cloud plan defers every uncached
    image with ``reason`` (cached captions are still served)."""

    enabled: bool = True
    explicit: bool = False
    cap: Optional[int] = None
    purpose: str = "caption"
    project: Optional[str] = None
    db: object = None
    images: int = 0
    cached: int = 0
    captioned: int = 0
    failed: int = 0
    deferred: int = 0
    disabled: int = 0
    unavailable: int = 0
    cloud_calls: int = 0
    reason: Optional[str] = None
    errors: list = field(default_factory=list)
    estimate: Optional[dict] = None
    _plan: Optional[dict] = None

    def __post_init__(self) -> None:
        self.cap = caption_cap() if self.cap is None else max(0, int(self.cap))

    @property
    def plan(self) -> dict:
        if self._plan is None:
            self._plan = plan(explicit=self.explicit)
        return self._plan

    @property
    def can_call(self) -> bool:
        """Would this run send an uncached image to a model? False when off,
        when nothing can look, or on a cloud plan without the explicit opt-in."""
        if not self.enabled:
            return False
        where = self.plan["where"]
        return where == "local" or (where == "cloud" and bool(self.plan.get("cloud_allowed")))

    def set_estimate(self, shas: Iterable[Optional[str]]) -> dict:
        """Record the pre-captioning estimate this run reports."""
        self.estimate = estimate(shas, purpose=self.purpose, cap=self.cap, db=self.db,
                                 planned=self.plan if self.enabled else _OFF)
        return self.estimate

    def disabled_result(self) -> CaptionResult:
        """Count an image this run will not caption, without its bytes — so a
        caller can skip downloading it at all."""
        self.images += 1
        self.disabled += 1
        return CaptionResult(None, "disabled")

    def fail(self, label: str, message: str) -> CaptionResult:
        """Count an image that failed before the model was asked (a download
        error). Pending like any failure; counts toward the cap."""
        self.images += 1
        self.failed += 1
        if len(self.errors) < 10:
            self.errors.append(f"{label}: {message[:160]}")
        return CaptionResult(None, "failed")

    def owe(self, n: int = 1) -> None:
        """Count ``n`` images still owed a caption that this run skips without
        reading them, because it cannot call (no provider, or a cloud plan
        without the opt-in). They show as deferred / unavailable with the
        reason, so a skipped debt never reads as "nothing to do"."""
        if n <= 0 or not self.enabled:
            return
        self.images += n
        where = self.plan["where"]
        if where == "none":
            self.unavailable += n
        else:
            self.deferred += n
            if where == "cloud" and not self.plan.get("cloud_allowed"):
                self.reason = self.plan.get("reason") or CLOUD_NEEDS_EXPLICIT

    def caption(self, data: bytes, *, filename: Optional[str] = None) -> CaptionResult:
        if not self.enabled:
            return self.disabled_result()
        self.images += 1
        sha = image_sha256(data)
        hit = cached_caption(sha, purpose=self.purpose, db=self.db)
        if hit:
            self.cached += 1
            return CaptionResult(hit["caption"], "cached", sha, hit.get("provider"),
                                 hit.get("model"))
        if self.plan["where"] == "none":
            self.unavailable += 1
            return CaptionResult(None, "unavailable", sha)
        if self.plan["where"] == "cloud" and not self.plan.get("cloud_allowed"):
            self.deferred += 1
            self.reason = self.plan.get("reason") or CLOUD_NEEDS_EXPLICIT
            return CaptionResult(None, "deferred", sha)
        if self.captioned + self.failed >= self.cap:
            self.deferred += 1
            return CaptionResult(None, "deferred", sha)
        try:
            r = describe_image(data, purpose=self.purpose, project=self.project,
                               filename=filename, planned=self.plan, db=self.db)
        except CaptionError as exc:
            self.failed += 1
            if len(self.errors) < 10:
                self.errors.append(f"{filename or sha[:12]}: {str(exc)[:160]}")
            return CaptionResult(None, "failed", sha)
        state = "cached" if r.get("cached") else "captioned"
        if r.get("cached"):
            self.cached += 1
        else:
            self.captioned += 1
            if r.get("provider") != "local":
                self.cloud_calls += 1
        return CaptionResult(r["caption"], state, sha, r.get("provider"), r.get("model"))

    def summary(self) -> dict:
        p = self.plan if self.enabled else _OFF
        out = {
            "enabled": self.enabled, "cap": self.cap, "images": self.images,
            "cached": self.cached, "captioned": self.captioned, "failed": self.failed,
            "captions_deferred": self.deferred,
            "where": p.get("where"), "provider": p.get("provider"), "model": p.get("model"),
            "cost": p.get("cost"), "cloud_allowed": bool(p.get("cloud_allowed")),
            # where == cloud, or a local failure that fell back (vision.cloud_captions)
            "leaves_machine": p.get("where") == "cloud" or self.cloud_calls > 0,
        }
        if self.cloud_calls:
            out["cloud_calls"] = self.cloud_calls
        if self.reason:
            out["reason"] = self.reason
        if self.unavailable:
            out["unavailable"] = self.unavailable
        if self.estimate is not None:
            out["estimate"] = self.estimate
        if self.errors:
            out["errors"] = list(self.errors)
        return out


_RUN: ContextVar[Optional[CaptionRun]] = ContextVar("okuro_caption_run", default=None)


@contextmanager
def caption_run(enabled: bool = True, cap: Optional[int] = None, *, explicit: bool = False,
                **kw):
    """Bind a :class:`CaptionRun` for the code below — the files pipeline's
    nested ingest (a folder → its members) shares ONE budget this way without
    threading it through every signature. An inner call reuses the outer run."""
    outer = _RUN.get()
    if outer is not None:
        yield outer
        return
    run = CaptionRun(enabled=enabled, cap=cap, explicit=explicit, **kw)
    token = _RUN.set(run)
    try:
        yield run
    finally:
        _RUN.reset(token)


def current_run() -> Optional[CaptionRun]:
    return _RUN.get()


@contextmanager
def bound_run(run: Optional[CaptionRun]):
    """Make an EXISTING run the current one for the code below — a corpus sync
    owns its CaptionRun (adapter.captioner) and its attachment ingest re-enters
    the files pipeline, whose :func:`caption_run` then shares that one budget
    instead of opening a second cap. ``None`` binds nothing."""
    if run is None:
        yield None
        return
    token = _RUN.set(run)
    try:
        yield run
    finally:
        _RUN.reset(token)
