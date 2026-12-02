# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: FIRST RUN (wireframe 5.7, flow 1) — "Your computer can do a lot on
#          its own." okuro looks at the graphics card and the free space
#          silently, proposes one engine per ability that fits this computer
#          with its real download size, recommends four (Write, Draw, Speak +
#          Listen, See) and, after ONE consented click, sets them up in order of
#          usefulness: Write first, each ability unlocking when its engine passed
#          its test. No graphics card: every ability says "okuro uses your cloud
#          assistants for this".
# index:
#   STARTERS                     (per ability: candidates by graphics memory)
#   def pick                     (the candidate that fits this card)
#   def size_of                  (real bytes from the source's file listing)
#   def download_speed           (measured, never assumed)
#   def plan                     (what the first-run screen shows)
#   def needed / def dismiss     (show it once, on a computer with nothing set up)
#   def start / def status       (the consented set-up, one after another)
# AGENT_HEADER_END -->
"""First run: one screen, one button, Write first.

**Sizes** are the byte counts the source publishes for exactly the files a
set-up fetches (HuggingFace file listing; GitHub/HF content length for the
voice files) — metadata only, nothing is downloaded to size them.

**Times** come from a MEASURED download speed: the last set-up's own speed when
okuro has one, else a short read of the first file (a few MB, discarded — no
file is written). With neither, no time is shown: a time okuro did not measure
is a guess.
"""

from __future__ import annotations

import fnmatch
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

log = logging.getLogger("okuro.ai_models.first_run")

_STATE = ".first-run.json"
PROBE_BYTES = 8 * 1024 * 1024
GiB = 1024 ** 3

#: One entry per group on the screen. ``options`` go strongest first; the
#: first whose ``min_vram_gb`` this card meets is the pick. ``ref`` is a catalog
#: id the pull path understands; ``files`` are the globs one set-up fetches.
STARTERS: tuple[dict, ...] = (
    {"id": "write", "abilities": ["write"], "name": "Write", "recommended": True, "gpu": True,
     "options": [
         {"ref": "huggingface:Qwen/Qwen3-32B-GGUF", "files": ["Qwen3-32B-Q4_K_M.gguf"], "min_vram_gb": 24},
         {"ref": "huggingface:Qwen/Qwen3-14B-GGUF", "files": ["Qwen3-14B-Q4_K_M.gguf"], "min_vram_gb": 12},
         {"ref": "huggingface:Qwen/Qwen3-8B-GGUF", "files": ["Qwen3-8B-Q4_K_M.gguf"], "min_vram_gb": 8},
         {"ref": "huggingface:Qwen/Qwen3-4B-GGUF", "files": ["Qwen3-4B-Q4_K_M.gguf"], "min_vram_gb": 4},
     ]},
    {"id": "draw", "abilities": ["draw"], "name": "Draw", "recommended": True, "gpu": True,
     "options": [
         {"ref": "huggingface:SG161222/RealVisXL_V5.0", "files": ["RealVisXL_V5.0_fp16.safetensors"],
          "min_vram_gb": 8},
     ]},
    {"id": "voice", "abilities": ["speak", "listen"], "name": "Speak + Listen",
     "recommended": True, "gpu": False,
     "options": [{"builtin": "voice", "min_vram_gb": 0}]},
    {"id": "see", "abilities": ["see"], "name": "See", "recommended": True, "gpu": True,
     "options": [
         {"ref": "huggingface:Qwen/Qwen3-VL-8B-Instruct-GGUF",
          "files": ["Qwen3VL-8B-Instruct-Q4_K_M.gguf", "mmproj-Qwen3VL-8B-Instruct-F16.gguf"],
          "min_vram_gb": 10},
     ]},
)

#: The voice engines okuro runs without a bundle: Kokoro (speak) and the
#: faster-whisper model the speech tier picks (listen).
_KOKORO_URLS = (
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx",
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin",
)


def _root(root: Optional[Path]) -> Path:
    from okuro.ai_models.bundle import bundles_root

    return Path(root) if root is not None else bundles_root()


def _state(root: Optional[Path] = None) -> dict:
    try:
        return json.loads((_root(root) / _STATE).read_text())
    except (OSError, ValueError):
        return {}


def _save_state(data: dict, root: Optional[Path] = None) -> None:
    base = _root(root)
    base.mkdir(parents=True, exist_ok=True)
    tmp = base / (_STATE + ".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(base / _STATE)


# --- Picks and sizes ---------------------------------------------------------------

def _card_gb(detection: dict) -> float:
    """The largest servable card's memory okuro can use (GB)."""
    from okuro.capability import is_servable

    best = 0.0
    for g in (detection or {}).get("gpus") or []:
        if is_servable(g):
            best = max(best, float(g.get("vram_gb") or 0) - float(g.get("reserve_gb") or 0))
    return best


def pick(starter: dict, card_gb: float) -> Optional[dict]:
    for opt in starter["options"]:
        if card_gb >= float(opt.get("min_vram_gb") or 0) or not starter["gpu"]:
            return opt
    return None


def _whisper_model(detection: dict) -> str:
    try:
        from okuro.voice.tier import resolve_stt

        return resolve_stt("batch").model_size
    except Exception:  # noqa: BLE001
        return "small"


def _head_size(url: str) -> Optional[int]:
    """The file's size from a HEAD, through THE one client (``source_http``)."""
    from .source_http import client

    with client("first-run", timeout=15).open(url, method="HEAD") as r:
        n = r.headers.get("content-length")
    return int(n) if n else None


def _hf_files(repo: str) -> list[dict]:
    from okuro.ai_models.acquire import _hf_repo_files

    return _hf_repo_files(repo, "main", None)


def size_of(opt: dict, detection: dict, *, hf_files: Callable[[str], list[dict]] = _hf_files,
            head: Callable[[str], Optional[int]] = _head_size) -> dict:
    """``{bytes, gb, urls}`` for one pick — metadata only, never a download."""
    if opt.get("builtin") == "voice":
        urls = list(_KOKORO_URLS)
        total = sum(head(u) or 0 for u in urls)
        model = _whisper_model(detection)
        repo = f"Systran/faster-whisper-{model}"
        wh = [f for f in hf_files(repo) if f.get("size_bytes")]
        total += sum(int(f["size_bytes"]) for f in wh)
        urls.append(f"https://huggingface.co/{repo}/resolve/main/model.bin")
        return {"bytes": total, "gb": round(total / GiB, 1), "urls": urls}
    repo = opt["ref"].split(":", 1)[1]
    files = hf_files(repo)
    chosen = [f for f in files if any(fnmatch.fnmatch(f["name"], g) for g in opt["files"])]
    total = sum(int(f.get("size_bytes") or 0) for f in chosen)
    urls = [f"https://huggingface.co/{repo}/resolve/main/{f['name']}" for f in chosen]
    return {"bytes": total, "gb": round(total / GiB, 1), "urls": urls,
            "files": [f["name"] for f in chosen]}


# --- Speed --------------------------------------------------------------------------

def _probe(url: str, n: int = PROBE_BYTES) -> Optional[float]:
    """Bytes per second reading the first ``n`` bytes of ``url`` (discarded)."""
    from .source_http import client

    t0 = time.monotonic()
    got = 0
    with client("first-run", timeout=30).open(url, start=0, end=n - 1) as r:
        for chunk in r.iter_bytes(1 << 20):
            got += len(chunk)
            if got >= n:
                break
    dt = time.monotonic() - t0
    return got / dt if dt > 0 and got >= (1 << 20) else None


def download_speed(url: Optional[str], *, root: Optional[Path] = None,
                   probe: Callable[[str], Optional[float]] = _probe) -> dict:
    """Measured bytes per second, or ``None``. The last set-up's measurement
    wins; else one short probe of ``url``, kept for later."""
    st = _state(root)
    last = st.get("speed") or {}
    if last.get("bps"):
        return last
    if not url:
        return {"bps": None, "basis": None}
    try:
        bps = probe(url)
    except Exception as exc:  # noqa: BLE001 — offline: no time, not a failure
        log.info("download speed probe failed: %s", exc)
        bps = None
    out = {"bps": bps, "basis": "probe" if bps else None,
           "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    if bps:
        st["speed"] = out
        _save_state(st, root)
    return out


def _minutes(nbytes: int, bps: Optional[float]) -> Optional[int]:
    if not bps or not nbytes:
        return None
    return max(1, round(nbytes / bps / 60))


# --- The plan -------------------------------------------------------------------------

CLOUD_TEXT = "okuro uses your cloud assistants for this"


def plan(*, detection: Optional[dict] = None, root: Optional[Path] = None,
         sizer: Callable[..., dict] = size_of, speed: Optional[Callable[..., dict]] = None,
         free: Optional[float] = None) -> dict:
    """What the first-run screen shows. Nothing is started."""
    from okuro.ai_models.edition import local_inference_enabled
    from okuro.ai_models.space import disk_fit, free_gb

    if detection is None:
        from okuro.capability import capabilities

        detection = capabilities()
    local = bool(local_inference_enabled(detection))
    card = _card_gb(detection) if local else 0.0
    groups = []
    for s in STARTERS:
        opt = pick(s, card) if (local or not s["gpu"]) else None
        g: dict[str, Any] = {"id": s["id"], "name": s["name"], "abilities": s["abilities"],
                             "recommended": s["recommended"], "local": opt is not None}
        if opt is None:
            g["text"] = CLOUD_TEXT
        else:
            try:
                sz = sizer(opt, detection)
                g.update({"gb": sz["gb"], "bytes": sz["bytes"], "_urls": sz.get("urls") or []})
            except Exception as exc:  # noqa: BLE001 — offline: no size, still offered
                log.info("size of %s unknown: %s", s["id"], exc)
                g.update({"gb": None, "bytes": None, "_urls": []})
        groups.append(g)
    rec = [g for g in groups if g["recommended"] and g["local"]]
    rec_bytes = sum(g.get("bytes") or 0 for g in rec)
    write = next((g for g in groups if g["id"] == "write" and g["local"]), None)
    probe_url = (write or {}).get("_urls", [None])[0] if write else None
    sp = (speed or download_speed)(probe_url, root=root) if rec else {"bps": None}
    bps = sp.get("bps")
    for g in groups:
        g["minutes"] = _minutes(g.get("bytes") or 0, bps) if g["local"] else None
        g.pop("_urls", None)
    free = free_gb() if free is None else free
    fit = disk_fit(round(rec_bytes / GiB, 1) if rec_bytes else None, free)
    return {
        "local": local,
        "title": "Your computer can do a lot on its own.",
        "intro": ("We tested your graphics card. Here is what works here, fully "
                  "private, no cloud.") if local else CLOUD_TEXT,
        "groups": groups,
        "recommended": [g["id"] for g in rec],
        "recommended_gb": round(rec_bytes / GiB, 1) if rec_bytes else None,
        "recommended_minutes": _minutes(rec_bytes, bps),
        "write_minutes": _minutes((write or {}).get("bytes") or 0, bps),
        "speed": {"bytes_per_s": round(bps) if bps else None, "basis": sp.get("basis")},
        "free_gb": free,
        "fit": fit,
    }


# --- Show once ---------------------------------------------------------------------------

def needed(amap: dict, *, root: Optional[Path] = None) -> bool:
    """Show first run on a computer where nothing local is set up yet and the
    screen was never finished or dismissed."""
    if _state(root).get("done"):
        return False
    for a in amap.get("abilities") or []:
        for e in (a.get("details") or {}).get("engines") or []:
            # a removed engine counts: this computer was set up once, and the
            # engine stays listed as "Can add again" — no second first run.
            if e.get("kind") == "bundle":
                return False
    return True


def dismiss(root: Optional[Path] = None) -> dict:
    st = _state(root)
    st["done"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    _save_state(st, root)
    return {"ok": True}


# --- The consented set-up -------------------------------------------------------------------

_RUN: dict[str, Any] = {"state": "idle", "steps": []}
_RUN_LOCK = threading.Lock()


def status() -> dict:
    with _RUN_LOCK:
        return json.loads(json.dumps(_RUN))


def _voice_setup() -> None:
    from okuro.peer.delivery import tts
    from okuro.voice import whisper_cpu

    tts._ensure_models()
    if whisper_cpu.is_available():
        whisper_cpu._get_model()


def _pull(ref: str, files: list[str], ability: str) -> None:
    """One download through the same path the pull button uses, waited for."""
    from okuro.web import app as web_app

    # The pull path takes one file glob: the weights. (A vision model's
    # projector is paired by the pull's own GGUF selection — unproven here.)
    job = web_app.api_models_pull({"catalog_id": ref, "file": files[0],
                                   "display_name": ability.capitalize()})
    with web_app._PULL_LOCK:
        web_app._PULL_JOBS[ref]["ability"] = ability
    while True:
        with web_app._PULL_LOCK:
            j = dict(web_app._PULL_JOBS.get(ref) or job)
        if j.get("state") in ("done", "error"):
            if j.get("state") == "error":
                raise RuntimeError(j.get("error") or "download failed")
            return
        time.sleep(2.0)


def start(choice: list[str], *, consent: bool, root: Optional[Path] = None,
          detection: Optional[dict] = None,
          runner: Optional[Callable[[dict], None]] = None) -> dict:
    """Set up the chosen groups, Write first, one after another, in the
    background. ``consent`` is the one click: without it nothing starts."""
    if not consent:
        raise PermissionError("setting up downloads engines; that needs the user's yes")
    if detection is None:
        from okuro.capability import capabilities

        detection = capabilities()
    card = _card_gb(detection)
    order = [s for s in STARTERS if s["id"] in choice]  # STARTERS order: Write first
    steps = []
    for s in order:
        opt = pick(s, card)
        if opt is not None:
            steps.append({"id": s["id"], "name": s["name"], "abilities": s["abilities"],
                          "opt": opt, "state": "waiting", "error": None})
    with _RUN_LOCK:
        if _RUN.get("state") == "running":
            raise RuntimeError("a set-up is already running")
        _RUN.clear()
        _RUN.update({"state": "running", "steps": [{k: v for k, v in st.items() if k != "opt"}
                                                   for st in steps]})

    def _one(step: dict) -> None:
        opt = step["opt"]
        if opt.get("builtin") == "voice":
            _voice_setup()
        else:
            _pull(opt["ref"], opt["files"], step["abilities"][0])

    run_one = runner or _one

    def _work() -> None:
        for i, st in enumerate(steps):
            with _RUN_LOCK:
                _RUN["steps"][i]["state"] = "running"
            try:
                run_one(st)
                state, err = "done", None
            except Exception as exc:  # noqa: BLE001 — next ability still comes
                state, err = "failed", str(exc)
                log.warning("first run: %s failed: %s", st["id"], exc)
            with _RUN_LOCK:
                _RUN["steps"][i].update({"state": state, "error": err})
        with _RUN_LOCK:
            _RUN["state"] = "done"
        dismiss(root)

    t = threading.Thread(target=_work, name="first-run-setup", daemon=True)
    t.start()
    return {"ok": True, "steps": [s["id"] for s in steps], "_thread": t}


__all__ = ["CLOUD_TEXT", "STARTERS", "dismiss", "download_speed", "needed", "pick", "plan",
           "size_of", "start", "status"]
