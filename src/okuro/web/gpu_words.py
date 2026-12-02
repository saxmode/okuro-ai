# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The GPU page in the owner's words — what each runtime, reservation,
#          waiting request and program on a GPU is DOING ("Making an image
#          with MOSS-Image"), not its internal id ("runtime:comfyui-alpha").
#          Reads the job a load declared (X-Okuro-Job, carried by the GPU
#          owner's runtime status), okuro's Make records for the words and
#          the progress, and — for ComfyUI — its own /queue. NEVER reads a
#          prompt out of a graph: words come only from Make records, which
#          isolated work never writes, and isolated work says "private work".
# index:
#   def parse_job     (a declared job key -> module / model / mode — pure)
#   def graph_facts   (a ComfyUI graph -> output kind, model file, private — pure)
#   class Lookups     (okuro's stores, read lazily per request; a test replaces it)
#   def card_busy     (okuro says idle, the card measures compute -> "working")
#   def describe      (the /now payload + plain words, in place — pure over Lookups)
#   def subject_title (a history subject -> the name the live view uses)
# AGENT_HEADER_END -->
"""Plain words for the GPU page.

The GPU owner knows WHO holds a GPU (a runtime, a reservation, a program);
what that holder is DOING sits in four places, joined here:

=====================  =======================================================
what                   where
=====================  =======================================================
the job a load names   runtime status ``job`` (the door's ``X-Okuro-Job``):
                       ``comfy:<model>`` · ``<module>/<model>@vN[:<mode>]`` ·
                       ``recipe:<module>/<model>@vN`` · a bare file or name
module + model names   the Recipe store (modules, recipes) and the model
                       bundles (``make.engine_name``)
words, progress        ``make_jobs`` rows of a LIVE owner, state running
a ComfyUI job okuro    ComfyUI's ``/queue`` on the runtime's upstream (never
did not start          its door: a read there would start it / reset its idle
                       clock) — node classes and loader file names only
compute the card       ``sm_pct`` per holder (owner status, ``nvidia-smi
measures               pmon``) — the only one that also sees work okuro did
                       not start; it overrules idle words, never job words
=====================  =======================================================
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.request
from datetime import datetime
from typing import Optional

from okuro.inference.gpu_holders import BUSY_SM_PCT  # the one "working by the card" bar
from okuro.notify import vocab
from okuro.bridge.local import PRIVATE_PURPOSE

log = logging.getLogger("okuro.web.gpu_words")

#: A Module's output type -> what making it is called (the headline's verb).
OUTPUT_WORDS = {
    "image": "Making an image",
    "video": "Making a video",
    "audio": "Making audio",
    "3d": "Making a 3D model",
    "depth": "Making a depth map",
    "mask": "Cutting out",
    "text": "Writing",
    # a graph that takes a video / picture IN and makes it bigger and sharper
    "upscale_video": "Making a video sharper",
    "upscale_image": "Making a picture sharper",
}
#: A ComfyUI graph's save node -> output type (first match wins, in this order).
_SAVE_KINDS = (("video", "video"), ("webm", "video"), ("animated", "video"),
               ("audio", "audio"), ("glb", "3d"), ("mesh", "3d"), ("3d", "3d"),
               ("image", "image"))
#: Node classes that upscale (latent upscales are part of making a picture, not this).
_UPSCALE = ("seedvr", "upscale")
#: Node classes that read a finished video / picture in.
_MEDIA_IN = ("loadvideo", "vhs_loadvideo", "loadimage")
#: Loader inputs that name the model file a graph runs.
_MODEL_INPUTS = ("ckpt_name", "unet_name", "model_name")
_RECIPE_KEY = re.compile(r"^(?:recipe:)?(?P<module>[a-z0-9-]+)/(?P<model>[^@\s]+)"
                         r"@v(?P<version>\d+)(?::(?P<mode>.*))?$")
_WORDS_MAX = 80
_COMFY_TIMEOUT_S = 1.0


# ---- pure ------------------------------------------------------------------------

def parse_job(key: Optional[str]) -> dict:
    """``{"module", "model_ref", "mode"}`` of a declared job key, or
    ``{"file": key}`` for one in no known shape ({} for none)."""
    key = str(key or "").strip()
    if not key:
        return {}
    m = _RECIPE_KEY.match(key)
    if m:
        return {"module": m["module"], "model_ref": m["model"], "mode": m["mode"] or None}
    if key.startswith("comfy:") and len(key) > 6:
        return {"model_ref": key[6:]}
    return {"file": key}


def graph_facts(graph: Optional[dict]) -> dict:
    """What a ComfyUI graph makes and with which model file — read from node
    classes and loader file names only, never from a text input.
    ``{"kind", "model_file", "private"}``."""
    from okuro.extensions.isolation import COMFY_SUBFOLDER

    kind, model, private = None, None, False
    upscale = media_in = False
    for node in (graph or {}).values():
        if not isinstance(node, dict):
            continue
        cls = str(node.get("class_type") or "")
        low = cls.lower()
        inputs = node.get("inputs") or {}
        if any(u in low for u in _UPSCALE) and "latent" not in low:
            upscale = True
        if low.startswith(_MEDIA_IN):
            media_in = True
        if "loader" in low and model is None:
            for k in _MODEL_INPUTS:
                if isinstance(inputs.get(k), str):
                    model = _file_stem(inputs[k])
                    break
        if low.startswith("save") or "combine" in low or "preview" in low:
            prefix = inputs.get("filename_prefix")
            if isinstance(prefix, str) and prefix.startswith(COMFY_SUBFOLDER + "/"):
                private = True
            if kind is None:
                kind = next((k for needle, k in _SAVE_KINDS if needle in low), None)
    # a finished video / picture in, an upscaler, the same kind out: it is made
    # SHARPER, not made (owner 2026-11-06: a SeedVR2 run read "Making a video")
    if upscale and media_in and kind in ("video", "image"):
        kind = f"upscale_{kind}"
    return {"kind": kind, "model_file": model, "private": private}


def _file_stem(name: str) -> str:
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    return re.sub(r"\.(safetensors|ckpt|pt|pth|bin|gguf|sft)$", "", base, flags=re.I)


def _quote(words: str) -> str:
    w = " ".join(str(words or "").split())
    return f"“{w[:_WORDS_MAX - 1]}…”" if len(w) > _WORDS_MAX else f"“{w}”"


def _dur(s: Optional[float]) -> str:
    s = max(0.0, float(s or 0))
    if s < 60:
        return f"{round(s)} s"
    if s < 3600:
        return f"{round(s / 60)} min"
    h, m = divmod(round(s / 60), 60)
    return f"{h} h {m} min" if m else f"{h} h"


def _ts(iso: Optional[str]) -> Optional[float]:
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


# ---- the stores ------------------------------------------------------------------

#: What changes rarely (names, Modules, Recipes, which runtime is ComfyUI) is
#: kept for the process this long; the page polls every 2 s.
_SLOW_TTL_S = 300.0
_slow: dict[str, tuple[float, object]] = {}


def _cached(key: str, read):
    """``read()`` once per :data:`_SLOW_TTL_S` (a failed read: None, retried then)."""
    hit = _slow.get(key)
    now = time.monotonic()
    if hit is not None and now - hit[0] < _SLOW_TTL_S:
        return hit[1]
    try:
        value = read()
    except Exception:  # noqa: BLE001 — unreadable: plainer words, never a failed page
        log.debug("gpu words: %s unreadable", key, exc_info=True)
        value = None
    _slow[key] = (now, value)
    return value


def _bundle_name(model_ref: str) -> str:
    """A model's name as a person reads it — NAME VERSION (SIZE), okuro's
    one humanizer (ai_models.model_names) over the bundle's display name,
    else over the ref itself (a model served only by its runtime has no
    bundle: ``3d.hunyuan3d-omni`` -> "Hunyuan3D Omni")."""
    from okuro.ai_models.bundle import bundles_root, load_bundle
    from okuro.ai_models.model_names import humanize

    try:
        b = load_bundle(bundles_root() / model_ref)
    except Exception:  # noqa: BLE001 — not installed here
        b = None
    name = getattr(b, "display_name", None)
    return humanize(name if name and name != model_ref else model_ref)


class Lookups:
    """okuro's stores. Live state (Make jobs, ComfyUI's queue) is read once
    per instance — one per request; the rest through :func:`_cached`. Every
    read is best-effort: an unreadable store means plainer words, never a
    failed page."""

    def __init__(self):
        self._jobs: Optional[list[dict]] = None

    def module(self, module_id: str) -> Optional[dict]:
        from okuro.ai_models import recipes as R

        return _cached(f"module:{module_id}", lambda: R.get_module(module_id))

    def model_name(self, model_ref: str) -> str:
        # a model no ungated view shows (red, adult, roleplay: ai_models.hidden)
        # is never named on the GPU page (owner 2026-11-06: "red should be hidden")
        if self.hidden(model_ref):
            return PRIVATE_MODEL
        return _cached(f"name:{model_ref}", lambda: _bundle_name(model_ref)) or model_ref

    def hidden(self, model_ref: Optional[str]) -> bool:
        """Is this model one no ungated view shows (okuro.ai_models.hidden)?"""
        if not model_ref:
            return False

        def read() -> bool:
            from okuro.ai_models.hidden import engine_hidden

            return bool(engine_hidden(str(model_ref)))

        return bool(_cached(f"hidden:{model_ref}", read))

    def private_job(self, job_id: Optional[str]) -> bool:
        """Does this background job run isolated work (red: args.isolation)?
        Its words, model and purpose never reach the GPU page."""
        if not job_id:
            return False

        def read() -> bool:
            from okuro.jobs.store import JobStore as DurableStore

            j = DurableStore().get(str(job_id)) or {}
            return bool((j.get("args") or {}).get("isolation"))

        return bool(_cached(f"private-job:{job_id}", read))

    def recipes(self) -> list[dict]:
        from okuro.ai_models import recipes as R

        return _cached("recipes", R.list_recipes) or []

    def make_jobs(self) -> list[dict]:
        """Make jobs RUNNING in a live process: ability, engine, words, pct,
        mode, started (Unix s)."""
        if self._jobs is None:
            self._jobs = []
            try:
                from okuro.media.make import JobStore, _owner_alive

                for row in JobStore().active():
                    if row.get("state") != "running" or not _owner_alive(
                            int(row["owner_pid"]), int(row["owner_start"] or 0)):
                        continue
                    d = json.loads(row["data"])
                    private = self.private_job(owner_job(row.get("owner_pid"), d))
                    self._jobs.append({k: d.get(k) for k in
                                       ("ability", "engine", "words", "pct", "mode")}
                                      | {"started": _ts(d.get("started_at")), "private": private}
                                      | ({"words": None} if private else {}))
            except Exception:  # noqa: BLE001
                log.debug("make jobs unreadable", exc_info=True)
        return self._jobs

    def is_comfy(self, rt: dict) -> bool:
        """okuro's own ComfyUI unit, or a runtime configured ``activity: comfyui``."""
        if str(rt.get("target") or "").startswith("okuro-comfyui@"):
            return True

        def configured() -> set:
            from okuro.inference.runtimes import runtimes_config

            return {s.name for s in runtimes_config() if s.activity == "comfyui"}

        return rt.get("name") in (_cached("comfy-runtimes", configured) or set())

    def comfy_queue(self, upstream: str) -> Optional[dict]:
        """ComfyUI's running job: ``{"okuro_job", "pending", **graph_facts}``,
        None when nothing runs or the read failed. Upstream only."""
        try:
            with urllib.request.urlopen(f"{upstream.rstrip('/')}/queue",
                                        timeout=_COMFY_TIMEOUT_S) as r:
                q = json.loads(r.read())
        except Exception:  # noqa: BLE001
            return None
        running = q.get("queue_running") or []
        if not running or not isinstance(running[0], list) or len(running[0]) < 3:
            return None
        entry = running[0]
        extra = entry[3] if len(entry) > 3 and isinstance(entry[3], dict) else {}
        return {"okuro_job": extra.get("okuro_job"), "pending": len(q.get("queue_pending") or []),
                **graph_facts(entry[2] if isinstance(entry[2], dict) else {})}


# ---- what a job is ---------------------------------------------------------------

#: what the page says instead of a hidden model's name
PRIVATE_MODEL = "a private model"


def owner_job(owner_pid, data: Optional[dict] = None) -> Optional[str]:
    """The background job a Make row's owner process runs in (its systemd unit
    okuro-job-<id>), else a test batch's own id (settings.compare tb-<id>)."""
    import re as _re

    try:
        with open(f"/proc/{int(owner_pid)}/cgroup", encoding="utf-8") as fh:
            m = _re.search(r"okuro-job-([0-9a-f]+)\.service", fh.read())
        if m:
            return m.group(1)
    except (OSError, TypeError, ValueError):
        pass
    cmp_ = str((((data or {}).get("settings") or {}) or {}).get("compare") or "")
    return cmp_[3:] if cmp_.startswith("tb-") else None


def _module_of(parsed: dict, make_job: Optional[dict], lk: Lookups) -> Optional[str]:
    """The Module a job runs in: the key's own, else the Make job's, else the
    one Module whose Recipes use this model (none or several: unknown)."""
    if parsed.get("module"):
        return parsed["module"]
    if make_job and make_job.get("ability"):
        return make_job["ability"]
    ref = parsed.get("model_ref")
    mods = {r.get("module") for r in lk.recipes() if ref and r.get("model_ref") == ref}
    return mods.pop() if len(mods) == 1 else None


def describe_job(key: Optional[str], lk: Lookups, *, comfy: Optional[dict] = None) -> dict:
    """``{"headline", "detail", "kind", "since"}`` for the job a runtime runs
    now. ``comfy``: ComfyUI's own view of it (:meth:`Lookups.comfy_queue`)."""
    comfy = comfy or {}
    parsed = parse_job(key or comfy.get("okuro_job"))
    ref = parsed.get("model_ref")
    private = bool(comfy.get("private"))
    make_job = None
    if ref and not private:
        mine = [j for j in lk.make_jobs() if j.get("engine") == ref]
        make_job = max(mine, key=lambda j: j.get("started") or 0) if mine else None
    if make_job and make_job.get("private"):
        private = True                     # isolated work: no words, no model, no Module
    module_id = None if private else _module_of(parsed, make_job, lk)
    module = lk.module(module_id) if module_id else None
    kind = ((module or {}).get("output") or {}).get("type") or comfy.get("kind")
    file = parsed.get("file") or comfy.get("model_file")
    model = None if private else (lk.model_name(ref) if ref else (_humanize(file) if file else None))
    verb = OUTPUT_WORDS.get(kind or "", "Working")
    headline = f"{verb} with {model}" if model else verb
    detail = [module["label"]] if module and module.get("label") else []
    if not parsed and not private:
        detail.append("started in ComfyUI directly")
    if make_job:
        if make_job.get("mode") == "test":
            detail.append("test run")
        # progress before the words: the words are long, and the end of a
        # line is what gets cut
        if make_job.get("pct") is not None:
            detail.append(f"{make_job['pct']} %")
        if make_job.get("words"):
            detail.append(_quote(make_job["words"]))
    if private:
        detail.append(PRIVATE_PURPOSE)    # the page's one red word
    if comfy.get("pending"):
        detail.append(f"{comfy['pending']} more waiting")
    return {"headline": headline, "detail": " · ".join(detail), "kind": kind,
            "since": (make_job or {}).get("started")}


# ---- names -----------------------------------------------------------------------

def runtime_title(rt: dict, lk: Lookups) -> str:
    """What a runtime is called on the page: ComfyUI by its own name (a test
    revision says so), another runtime by what its Recipes make on it and
    with which model ("Shape · hunyuan3d-omni"), else its configured name."""
    name = str(rt.get("name") or "")
    if lk.is_comfy(rt):
        if rt.get("source") == "comfyui.revisions":
            return f"ComfyUI {name.removeprefix('comfyui-')} · test version"
        return "ComfyUI"
    uses = {(r.get("module"), r.get("model_ref")) for r in lk.recipes()
            if r.get("runtime") == name and r.get("model_ref")}
    if len(uses) == 1:
        module_id, ref = uses.pop()
        label = (lk.module(module_id) or {}).get("label") if module_id else None
        return f"{label} · {lk.model_name(ref)}" if label else lk.model_name(ref)
    return name


def _service(unit: str) -> str:
    return unit.removesuffix(".service")


#: Who asked for a job lease (the ``<caller>:`` of its subject) in plain words.
_JOB_WORDS = {"stt": "Speech-to-text", "tts": "Speech", "tts_qwen": "Speech", "comfy": "",
              "gaso": "", "okuro-cli": "", "activation": "Model check",
              "visible-probe": "Model check"}
_MODEL_REF = re.compile(r"^[a-z0-9][a-z0-9_-]*\.[^\s:/]+$")


def subject_title(subject: str, titles: dict[str, str], lk: Optional["Lookups"] = None) -> str:
    """A ledger subject -> the ONE name every section uses for that holder
    (``titles``: runtime name -> title). runtime:/standing: subjects, a bare
    runtime name (the governor's tenants: ``comfyui-alpha``), a model id
    (``text.mistral-…q5-k-m`` -> the bundle's display name, as on the card)
    and a job caller (``stt:faster-whisper`` -> "Speech-to-text ·
    faster-whisper"). Unknown shapes stay as they are."""
    s = str(subject or "")
    if s.startswith("runtime:"):
        return titles.get(s[8:], s[8:])
    if s.startswith("standing:"):
        return _service(s[9:])
    if s in titles:
        return titles[s]
    head, sep, rest = s.partition(":")
    if sep and head == "comfy" and rest:                         # a ComfyUI job: its model
        return lk.model_name(rest) if lk is not None and _MODEL_REF.match(rest) else _humanize(rest)
    if sep and head in _JOB_WORDS and rest:
        word = _JOB_WORDS[head]
        return f"{word} · {_humanize(rest)}" if word else rest
    if lk is not None and _MODEL_REF.match(s):
        return lk.model_name(s)
    # any other slug ("qwen3-tts-customvoice", "omni-r4-ensemble"): okuro's one
    # humanizer — a raw id is never what a person reads
    return _humanize(s) if re.fullmatch(r"[A-Za-z0-9][\w.@+-]*", s) else s


# ---- the page ----------------------------------------------------------------------

def _runtime_doing(rt: dict, lk: Lookups, queued: dict[str, dict],
                   names: dict[str, str]) -> dict:
    state = rt.get("state")
    gpu = names.get(str(rt.get("gpu")), f"GPU {rt.get('gpu')}")
    if state == "running":
        comfy = lk.comfy_queue(rt["upstream"]) if lk.is_comfy(rt) and rt.get("upstream") else None
        if rt.get("job") or comfy:
            return {"state": "working", **describe_job(rt.get("job"), lk, comfy=comfy)}
        if not lk.is_comfy(rt) and rt.get("in_flight"):
            return {"state": "working", "headline": "Working", "kind": None, "since": None,
                    "detail": f"{rt['in_flight']} request(s) running"}
        idle = [f"idle {_dur(rt.get('idle_s'))}"]
        if rt.get("idle_stop_in_s") is not None:
            idle.append(f"switches off in {_dur(rt['idle_stop_in_s'])} if unused")
        if rt.get("unloaded"):
            headline = "Nothing loaded"
        elif rt.get("last_job"):
            # the GPU owner's word for what stays loaded (runtimes.status)
            last = parse_job(rt["last_job"])
            ref = last.get("model_ref")
            headline = f"{lk.model_name(ref) if ref else last.get('file')} loaded, nothing running"
        else:
            headline = "Nothing running"
        return {"state": "ready", "headline": headline, "detail": " · ".join(idle),
                "kind": None, "since": None}
    if state == "starting":
        q = queued.get(rt.get("name"))
        if q is not None:
            return {"state": "waiting", "headline": f"Waiting for room on {gpu}",
                    "detail": q["detail"], "kind": None, "since": q.get("since")}
        return {"state": "starting", "headline": "Starting…", "detail": "", "kind": None,
                "since": None}
    if state == "stopped":
        return {"state": "off", "headline": "Off", "detail": "starts by itself when something needs it",
                "kind": None, "since": None}
    return {"state": str(state or "unknown"),
            "headline": _STATE_WORDS.get(state, str(state or "unknown").capitalize()),
            "detail": "", "kind": None, "since": None}


#: Runtime states with no sentence of their own above.
_STATE_WORDS = {"failed": "Could not start", "stopping": "Stopping…"}


_HOLDER_REF = re.compile(r"\b(runtime|standing):([\w.@-]+)")


def _humanize(raw: str) -> str:
    from okuro.ai_models.model_names import humanize

    return humanize(raw)


def _ref_in_text():
    from okuro.ai_models.model_names import CAPABILITIES

    caps = "|".join(sorted((re.escape(c) for c in CAPABILITIES), key=len, reverse=True))
    return re.compile(rf"(?<![\w.-])(?:{caps})\.[a-z0-9][a-z0-9._-]*[a-z0-9]")


_REF_IN_TEXT = None
_JOB_IN_TEXT = re.compile(r"(?<![\w-])(" + "|".join(re.escape(k) for k in _JOB_WORDS)
                          + r"):([\w.@-]+)")


def _plain_reason(text: str, subjects: tuple, titles: dict[str, str],
                  lk: Optional["Lookups"] = None) -> str:
    """An owner / broker sentence in plain words: its own subject dropped
    from the front (``comfyui-beta: …``, ``runtime:x needs …``), and every
    holder named as the page names it — ``runtime:x`` / ``standing:y``, a
    bare runtime name (``comfyui-beta``), a model ref
    (``text.qwen3-coder-next.q4-k-m`` -> "Qwen 3 Coder Next") and a job
    caller (``stt:faster-whisper``)."""
    global _REF_IN_TEXT
    text = str(text or "").strip()
    for subject in subjects:
        for sep in (": ", " "):
            if subject and text.startswith(subject + sep):
                text = text[len(subject) + len(sep):]
    text = _HOLDER_REF.sub(lambda m: subject_title(m.group(0), titles), text)
    if _REF_IN_TEXT is None:
        _REF_IN_TEXT = _ref_in_text()
    text = _REF_IN_TEXT.sub(lambda m: lk.model_name(m.group(0)) if lk else _humanize(m.group(0)), text)
    text = _JOB_IN_TEXT.sub(lambda m: subject_title(m.group(0), titles), text)
    for name in sorted(titles, key=len, reverse=True):          # bare runtime names
        text = re.sub(rf"(?<![\w:.-]){re.escape(name)}(?![\w-])", titles[name], text)
    return vocab.plain(text)


def reason_words(text: str, titles: dict[str, str], lk: Optional["Lookups"] = None,
                 subject: Optional[str] = None) -> str:
    """Any owner / broker / governor sentence in plain words, every holder in
    it named as the page names it (see :func:`_plain_reason`). ``subject``:
    the row's own job — the broker writes it twice ("busy: qwen3-tts-customvoice:
    qwen3-tts-customvoice needs 8.0 GB"); the repeat after the verdict goes
    and the job reads by its display name ("busy: Qwen 3 TTS Customvoice
    needs 8.0 GB")."""
    text = str(text or "")
    if subject:
        text = re.sub(rf"(^|:\s+){re.escape(subject)}:\s+", r"\1", text)
        name = subject_title(subject, titles, lk)
        text = re.sub(rf"(?<![\w.:-]){re.escape(subject)}(?![\w-])", lambda _m: name, text)
    return _plain_reason(text, (), titles, lk)


def _queue_detail(q: dict, titles: dict[str, str]) -> str:
    """The broker's reason for a waiting request, in plain words."""
    return _plain_reason(q.get("reason") or "", (str(q.get("model_id") or ""),), titles)


#: Where a "working" without an okuro job comes from.
MEASURED = "measured on the card"
#: The states the card's measurement may overrule (idle words only — never
#: waiting / starting / off, and never a job okuro already names).
_IDLE_STATES = ("ready", "reserved")


def card_busy(target: dict, sm_pct: Optional[int]) -> None:
    """In place: a lease row or a runtime's ``doing`` that okuro's signals
    (job key, Make record, ComfyUI queue, in-flight count) call idle, while
    the card measures its processes computing ≥ ``BUSY_SM_PCT`` → ``working``,
    "Working · 99 % of the GPU". Those signals only see work okuro started;
    an ``okuro gpu run`` job, a client on an engine's port or a program
    okuro does not know read "Reserved"/"nothing running" at any load
    without this."""
    if sm_pct is None or int(sm_pct) < BUSY_SM_PCT or target.get("state") not in _IDLE_STATES:
        return
    target.update(state="working", headline=f"Working · {int(sm_pct)} % of the GPU",
                  detail=" · ".join(x for x in (MEASURED, target.get("detail")) if x))


def describe(out: dict, lk: Optional[Lookups] = None) -> dict:
    """Add the plain words to a ``shape_now`` payload, in place: a runtime's
    ``title`` + ``doing``; a reservation's ``title`` / ``headline`` /
    ``detail`` / ``state``; a waiting request's ``title`` + ``detail``; a
    program's ``name`` + ``busy``. A holder okuro calls idle but the card
    measures computing reads ``working`` (:func:`card_busy`)."""
    lk = lk or Lookups()
    names = out.get("names") or {}
    queued = {str(q["model_id"])[8:]: q for q in out.get("queue") or []
              if str(q.get("model_id") or "").startswith("runtime:")}
    runtimes = out.get("runtimes") or []
    titles = {rt["name"]: runtime_title(rt, lk) for rt in runtimes}
    for q in out.get("queue") or []:
        q["title"] = subject_title(q.get("model_id") or "", titles, lk)
        q["detail"] = _queue_detail(q, titles)
    by_name: dict[str, dict] = {}
    runtime_sm = {str(ln.get("subject"))[8:]: ln.get("sm_pct")
                  for g in out.get("gpus") or [] for ln in g.get("leases") or []
                  if str(ln.get("subject") or "").startswith("runtime:")}
    for rt in runtimes:
        rt["title"] = titles[rt["name"]]
        rt["doing"] = doing = _runtime_doing(rt, lk, queued, names)
        card_busy(doing, runtime_sm.get(rt["name"]))
        if rt.get("last_error") and doing["state"] != "working":
            err = _plain_reason(rt["last_error"], (rt["name"], f"runtime:{rt['name']}"), titles)
            doing["detail"] = " · ".join(x for x in (doing["detail"], err) if x)
        by_name[rt["name"]] = rt
    for g in out.get("gpus") or []:
        for ln in g.get("leases") or []:
            _describe_lease(ln, by_name, titles, lk)
            card_busy(ln, ln.get("sm_pct"))
        for p in g.get("processes") or []:
            p["name"] = vocab.program_name(p.get("identity") or "")
            p["busy"] = p.get("sm_pct") is not None and int(p["sm_pct"]) >= BUSY_SM_PCT
        g["summary"] = gpu_summary(g)
    for e in out.get("engines") or []:
        e["title"] = lk.model_name(e["bundle"])
    out["titles"] = titles
    return out


def _describe_lease(ln: dict, runtimes: dict[str, dict], titles: dict[str, str],
                    lk: Lookups) -> None:
    subject = str(ln.get("subject") or "")
    allowed = ln.get("allowed_by")
    rt = runtimes.get(subject[8:]) if subject.startswith("runtime:") else None
    if rt is not None:
        doing = rt["doing"]
        # since = when its JOB started (None: unknown) — never the lease's
        # creation, which is when the runtime came up, hours before the job
        ln.update(title=rt["title"], headline=doing["headline"], detail=doing["detail"],
                  state=doing["state"], since=doing.get("since"))
        return
    if allowed == "standing":
        ln.update(title=subject_title(subject, titles), headline="Background service",
                  detail="okuro keeps it running on this GPU", state="ready")
        return
    name = lk.model_name(subject) if subject else "unknown"
    if allowed == "serving":
        # the row leads with the model's name (title): the headline says only
        # what it does. since = None: the lease's age is when the MODEL was
        # loaded, and "for 3 min" beside "1 request" read as the request's age
        busy = int(ln.get("in_flight") or 0)
        ln.update(title=name,
                  headline=(f"Answering {_count(busy, 'question')}" if busy
                            else "Loaded, not answering anything"),
                  detail="language model", state="working" if busy else "ready", since=None)
        return
    # who asked (when it is not the name itself) and which program uses it
    who = str(ln.get("requested_by") or "")
    programs = sorted({vocab.program_name(p.get("identity") or "")
                       for p in ln.get("processes") or [] if p.get("identity")})
    detail = ([f"asked by {who}"] if who and who != subject else []) + \
        ([f"used by {', '.join(programs)}"] if programs else [])
    measured_idle = ln.get("sm_pct") is not None        # measured, and below the bar (else card_busy)
    ln.update(title=name, headline="Holding memory, not computing now" if measured_idle
              else "Holding memory", detail=" · ".join(detail), state="reserved")


def _count(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


#: The one sentence each GPU card leads with: busy · waiting · idle · empty.
SUMMARY_STATES = ("busy", "waiting", "idle", "empty")


def gpu_summary(g: dict) -> dict:
    """``{"state", "text"}`` — what this GPU is doing, in one plain sentence,
    from the words already on its rows (call after the rows are described).
    Busy: who works and what it does, and how busy the GPU is (said once).
    Small programs that each stay under the bar but together keep it busy are
    said too — "nothing is working" beside "busy 25 %" read as a lie.
    Waiting: who waits for room and how much it needs. Idle: nothing
    computes, N programs keep memory. Empty."""
    leases = g.get("leases") or []
    procs = g.get("processes") or []
    util = g.get("util_pct")
    util = int(round(util)) if util is not None else None
    working = [(ln.get("title") or "", ln.get("headline") or "") for ln in leases
               if ln.get("state") == "working"]
    working += [("your screen" if p.get("class") == "desktop" else p.get("name") or "a program",
                 f"using {p.get('sm_pct')} % of the GPU") for p in procs if p.get("busy")]
    waiting = g.get("waiting") or []
    wait_txt = ""
    if waiting:
        q = waiting[0]
        need = f" ({q['need_gb']:.1f} GB)" if q.get("need_gb") else ""
        wait_txt = (f" {q.get('title') or q.get('model_id')} is waiting for room{need}"
                    + (f", and {len(waiting) - 1} more" if len(waiting) > 1 else "") + ".")
    if working:
        if len(working) == 1:
            who, what = working[0]
            text = f"{who}: {what[:1].lower() + what[1:]}." if what else f"{who}."
        else:
            text = f"{len(working)} programs working: " + ", ".join(w for w, _ in working) + "."
        if util and "%" not in text:
            text += f" The GPU is {util} % busy."
        if text.startswith("your screen"):             # names keep their own case
            text = "Y" + text[1:]
        return {"state": "busy", "text": text + wait_txt}
    if util is not None and util >= BUSY_SM_PCT:
        return {"state": "busy", "text": "No single program works hard, but together they use "
                                         f"{util} % of the GPU." + wait_txt}
    if waiting:
        return {"state": "waiting", "text": wait_txt.strip()}
    holders = len(leases) + len({p.get("name") for p in procs if p.get("class") != "desktop"})
    if holders:
        return {"state": "idle",
                "text": f"Nothing is working. {_count(holders, 'program')} keep"
                        f"{'s' if holders == 1 else ''} memory loaded."}
    return {"state": "empty", "text": "Nothing is using this GPU."}


__all__ = ["BUSY_SM_PCT", "Lookups", "OUTPUT_WORDS", "SUMMARY_STATES", "card_busy", "describe", "reason_words",
           "describe_job", "gpu_summary", "graph_facts", "parse_job", "runtime_title", "subject_title"]
