# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: TIME TO VISIBLE ANSWER — what a user of a local text engine actually
#          waits for. Measures, per Write engine: cold start (load until ready),
#          time to the first ~200 VISIBLE tokens (thinking excluded:
#          reasoning_content and <think> blocks), whether a visible answer
#          arrives within a generation budget at all, and the engine's thinking
#          behaviour (none / switchable / always-on) with the switch or budget
#          okuro can apply. Stamped as qualification["visible"]; the Write rule
#          (ai_models.write_choice) ranks engines by it.
# index:
#   PROMPT / TARGET_VISIBLE / VISIBLE_BUDGET / MIN_VISIBLE / THINK_BUDGET
#   class Stream / def parse_stream / def stream_visible
#   def served_payload        (what the gateway would send: reasoning-off + budget)
#   def thinking_behaviour    (none / switchable / always from 2-3 probes)
#   def load_rates / from_disk / comparable  (every cold start on one basis: from disk)
#   def cold_context          (placement, weights mount, page cache, free RAM at the grant)
#   def measure_engine        (start, probe cold + warm, classify, budget, stop, stamp)
# AGENT_HEADER_END -->
"""Time to visible answer, measured.

**Why not tok/s.** Ranking by decode speed made "Quick" an engine with a 144 s
cold start holding 42 GB, and "Auto" an engine whose 256-token answer was
all hidden thinking (measured 2026-09-28). A user waits for the first words
they can read; that is what this module measures.

**Fields** (``qualification["visible"]``):

- ``cold_start_s`` — lease granted → engine healthy (queue wait excluded).
  Stamps before 2026-11-05 polled readiness every 2 s, so they sit on 2 s
  steps; ``cold_context.poll_s`` says the resolution of a newer one.
- ``cold_context`` — what that cold start ran against (:func:`cold_context`,
  taken at the grant): ``placement`` / ``gpus``, ``weights_gb``,
  ``weights_mounts``, ``page_cache_pct`` (share of the weights already in the
  page cache — a load from RAM or from disk), ``mem_available_gb``; and how
  the start split: ``http_up_s`` (spawn → the server answers HTTP),
  ``http_to_ready_s`` (→ healthy; llama-server's 503 "Loading model"),
  ``ready_s``, ``poll_s``.
- ``ttv_cold_s`` — first request after the load: time until
  ``TARGET_VISIBLE`` visible tokens (or the end of a shorter complete answer).
- ``ttv_s`` — the same on the next request (warm).
- ``first_visible_s`` — warm time to the first visible token.
- ``visible_ok`` — a visible answer of at least ``MIN_VISIBLE`` tokens arrived
  within ``VISIBLE_BUDGET`` generated tokens, AS SERVED (with the switch or
  budget okuro applies).
- ``thinking`` — ``none`` (never thinks) · ``switchable`` (a switch okuro
  applies turns it off: ``switch.kind`` = ``kwarg`` via chat_template_kwargs,
  or ``no_think`` via the /no_think marker) · ``always`` (nothing turns it
  off; ``switch.kind`` = ``budget`` when llama-server's
  ``--reasoning-budget`` bounds it so an answer arrives, else ``None``).
- ``reasoning_tokens`` / ``visible_tokens`` / ``visible_tok_s`` — warm probe.
- ``budget`` — ``VISIBLE_BUDGET``; ``target`` — ``TARGET_VISIBLE``.
- ``answer_ok`` / ``answer_head`` — See only: the request carries the red test
  picture (``SEE_PROMPT``) and the answer must name its colour, cold and warm.
  ``None`` for Write.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field, replace
from typing import Callable, Iterable, Optional

log = logging.getLogger("okuro.inference.visible")

PROMPT = "In about 150 words, explain how a red fox survives a cold winter."
#: See engines get the test picture (a solid red square, activation's own
#: probe image) with this question; the answer must name the colour.
SEE_PROMPT = ("Describe this picture in about 150 words. Start with its main colour, "
              "then what it could be used for.")
#: Words that prove a See engine looked at the red test picture.
SEE_EXPECT = ("red", "crimson", "scarlet")
#: Visible tokens that count as "the answer is here" (a readable paragraph).
TARGET_VISIBLE = 200
#: Generation budget (thinking + answer) within which a visible answer must come.
VISIBLE_BUDGET = 1024
#: Fewer visible tokens than this within the budget is not an answer.
MIN_VISIBLE = 50
#: llama-server --reasoning-budget tried for an always-on thinker.
THINK_BUDGET = 256
NO_THINK = "/no_think"
SCHEMA = "okuro.visible/v1"


@dataclass
class Stream:
    """One streamed completion, split into what the user sees and what not."""

    visible_tokens: int = 0
    reasoning_tokens: int = 0
    first_visible_s: Optional[float] = None
    ttv_s: Optional[float] = None       # TARGET_VISIBLE reached, or a complete shorter answer
    total_s: float = 0.0
    finish: Optional[str] = None
    text: str = ""
    error: Optional[str] = None
    _marks: list = field(default_factory=list, repr=False)

    @property
    def visible_tok_s(self) -> Optional[float]:
        if self.first_visible_s is None or self.visible_tokens < 2:
            return None
        span = self.total_s - self.first_visible_s
        return round((self.visible_tokens - 1) / span, 1) if span > 0 else None

    def to_dict(self) -> dict:
        return {"visible_tokens": self.visible_tokens, "reasoning_tokens": self.reasoning_tokens,
                "first_visible_s": _r(self.first_visible_s), "ttv_s": _r(self.ttv_s),
                "total_s": _r(self.total_s), "finish": self.finish,
                "visible_tok_s": self.visible_tok_s, "error": self.error}


def _r(v):
    return round(v, 2) if isinstance(v, (int, float)) else v


def parse_stream(events: Iterable[tuple[float, dict]], *, target: int = TARGET_VISIBLE) -> Stream:
    """Fold ``(elapsed_s, chunk)`` pairs of an OpenAI stream into a :class:`Stream`.

    A ``reasoning_content`` delta is thinking. A ``content`` delta is thinking
    while inside ``<think>…</think>`` (templates that leave the tags in the
    text), visible otherwise. One delta ≈ one token (llama-server streams per
    token).
    """
    s = Stream()
    in_think = False
    for t, chunk in events:
        s.total_s = t
        for ch in chunk.get("choices") or []:
            delta = ch.get("delta") or {}
            if ch.get("finish_reason"):
                s.finish = ch["finish_reason"]
            if delta.get("reasoning_content"):
                s.reasoning_tokens += 1
            piece = delta.get("content") or ""
            if not piece:
                continue
            visible = ""
            thought = False
            rest = piece
            while rest:
                if in_think:
                    thought = True
                    end = rest.find("</think>")
                    if end < 0:
                        rest = ""
                    else:
                        in_think, rest = False, rest[end + len("</think>"):]
                else:
                    start = rest.find("<think>")
                    if start < 0:
                        visible += rest
                        rest = ""
                    else:
                        visible += rest[:start]
                        thought = True
                        in_think, rest = True, rest[start + len("<think>"):]
            if visible.strip():
                s.visible_tokens += 1
                s.text += visible
                if s.first_visible_s is None:
                    s.first_visible_s = t
                if s.ttv_s is None and s.visible_tokens >= target:
                    s.ttv_s = t
            elif thought:
                s.reasoning_tokens += 1
    if s.ttv_s is None and s.visible_tokens >= MIN_VISIBLE:
        s.ttv_s = s.total_s        # an answer shorter than the target: its end
    return s


def stream_visible(endpoint: str, payload: dict, *, timeout: float = 600.0,
                   clock: Callable[[], float] = time.monotonic) -> Stream:
    """POST ``payload`` (stream forced on) to ``endpoint``/v1/chat/completions."""
    import httpx

    body = {**payload, "stream": True}
    t0 = clock()

    def events():
        with httpx.stream("POST", f"{endpoint.rstrip('/')}/v1/chat/completions", json=body,
                          timeout=timeout) as r:
            if r.status_code >= 400:
                raise RuntimeError(f"HTTP {r.status_code}: {r.read()[:200]!r}")
            for line in r.iter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    yield clock() - t0, json.loads(data)
                except ValueError:
                    continue

    try:
        return parse_stream(events())
    except Exception as exc:  # noqa: BLE001 — a failed probe is a result, not a crash
        s = Stream(total_s=clock() - t0, error=f"{type(exc).__name__}: {exc}")
        return s


def served_payload(model: str, reasoning: Optional[dict], *, no_think: bool = False,
                   raw: bool = False, max_tokens: int = VISIBLE_BUDGET,
                   image: Optional[str] = None) -> dict:
    """The request as okuro's gateway serves it (thinking off where a switch
    exists, bounded when it cannot be switched off) — or ``raw`` (no switch).
    ``image`` (a data URI) makes it a See request: picture + ``SEE_PROMPT``."""
    from okuro.bridge.local import with_answer_budget, with_reasoning_off

    text = (SEE_PROMPT if image else PROMPT) + (f" {NO_THINK}" if no_think else "")
    content = ([{"type": "image_url", "image_url": {"url": image}},
                {"type": "text", "text": text}] if image else text)
    payload = {"model": model, "max_tokens": max_tokens,
               "messages": [{"role": "user", "content": content}]}
    if not raw:
        with_reasoning_off(payload, reasoning)
        with_answer_budget(payload, reasoning)
        payload["max_tokens"] = max_tokens   # the probe's budget, not the gateway's cap
    return payload


def visible_ok(s: Stream) -> bool:
    return s.error is None and s.visible_tokens >= MIN_VISIBLE


#: Meta-text a model leaks when its own deliberation reaches the VISIBLE answer
#: ("Wait, need to check …", "The user wants …"). Matched at the start of a
#: sentence or line only — "wait" inside an ordinary sentence is not self-talk.
_SELF_TALK = re.compile(
    r"(?:^|[.!?]\s+|\n\s*)(?P<p>"
    r"(?:but |ok(?:ay)?,? )?wait[,.!:]?\s+(?:i |we |need|let|that|no|actually|the|maybe|is)"
    r"|hmm+[,.]"
    r"|let me (?:think|check|re-?read|reconsider|recount|verify)\b"
    r"|i (?:need|have) to (?:figure out|think|check|make sure|recall)\b"
    r"|we need to (?:answer|respond|write|figure|check|produce)\b"
    r"|the user (?:wants|is asking|asked|asks|says|said)\b"
    r"|okay,? so the (?:user|question|task)\b"
    r"|(?:first|now),? i(?:'ll| will) (?:think|reason|draft)\b"
    r")", re.I)


def self_talk(text: str) -> Optional[str]:
    """The first leaked self-talk phrase in a visible answer, or None.

    A pre-test (and every Write / See test) fails an engine whose visible
    answer carries its own deliberation: the user would read it."""
    m = _SELF_TALK.search(text or "")
    if not m:
        return None
    start = m.start("p")
    return (text[start:start + 60]).strip()


def answer_ok(s: Stream, expect: Optional[tuple] = None) -> Optional[bool]:
    """Did the visible answer say what the test requires (See: the colour of
    the red test picture)? ``None`` when there is nothing to check."""
    if not expect:
        return None
    return visible_ok(s) and any(w in s.text.lower() for w in expect)


def thinking_behaviour(served: Stream, raw: Optional[Stream],
                       no_think: Optional[Stream], reasoning: Optional[dict]) -> dict:
    """``{"thinking", "switch"}`` from the probes (budget decided by the caller)."""
    if served.reasoning_tokens == 0:
        if raw is not None and raw.reasoning_tokens > 0 and (reasoning or {}).get("kwarg"):
            return {"thinking": "switchable",
                    "switch": {"kind": "kwarg", "kwarg": reasoning["kwarg"],
                               "off_value": reasoning.get("off_value", False)}}
        return {"thinking": "none", "switch": None}
    if no_think is not None and no_think.reasoning_tokens == 0 and visible_ok(no_think):
        return {"thinking": "switchable", "switch": {"kind": "no_think"}}
    return {"thinking": "always", "switch": None}


def _weight_files(bundle) -> list:
    """The files the engine reads its weights from (llama-server: the one
    .gguf; vLLM: every file in files/), symlinks resolved."""
    import os
    from pathlib import Path

    from okuro.inference.engine import _weights_target

    try:
        target = Path(_weights_target(bundle))
    except Exception:  # noqa: BLE001 — no weights to describe
        return []
    if target.is_dir():
        return [Path(os.path.realpath(p)) for p in sorted(target.rglob("*")) if p.is_file()]
    return [Path(os.path.realpath(target))] if target.exists() else []


def _resident_bytes(path) -> Optional[tuple]:
    """``(resident, size)`` bytes of ``path`` in the Linux page cache (mincore
    over a read-only mapping — touches no page, reads nothing). None where
    that cannot be asked (not Linux, no libc, mapping refused)."""
    import ctypes
    import ctypes.util
    import mmap
    import os

    try:
        libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
        libc.mmap.restype = ctypes.c_void_p
        libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int,
                              ctypes.c_int, ctypes.c_int, ctypes.c_long]
        libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        libc.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
        fd = os.open(str(path), os.O_RDONLY)
    except Exception:  # noqa: BLE001
        return None
    try:
        size = os.fstat(fd).st_size
        if size == 0:
            return 0, 0
        addr = libc.mmap(None, size, mmap.PROT_READ, mmap.MAP_SHARED, fd, 0)
        if addr is None or addr == ctypes.c_void_p(-1).value:
            return None
        try:
            pages = (size + mmap.PAGESIZE - 1) // mmap.PAGESIZE
            vec = (ctypes.c_ubyte * pages)()
            if libc.mincore(ctypes.c_void_p(addr), size, vec) != 0:
                return None
            # Only the low bit means "resident"; the rest are reserved.
            low = bytes(vec).translate(bytes(b & 1 for b in range(256)))
            return min(size, low.count(1) * mmap.PAGESIZE), size
        finally:
            libc.munmap(ctypes.c_void_p(addr), size)
    except Exception:  # noqa: BLE001
        return None
    finally:
        os.close(fd)


def _mount_of(path) -> str:
    import os

    p = os.path.realpath(str(path))
    while not os.path.ismount(p):
        p = os.path.dirname(p)
    return p


def _mem_available_gb() -> Optional[float]:
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return round(int(line.split()[1]) / 1024 / 1024, 1)
    except OSError:
        pass
    return None


# ── one comparable cold start ───────────────────────────────────────────────
#: Below this many GB a load is mostly fixed cost — no read rate is learned from it.
RATE_MIN_GB = 4.0
#: Stamps needed in EACH state (from disk / from RAM) before a rate is trusted.
RATE_MIN_SAMPLES = 3


def load_rates(stamps: Iterable[Optional[dict]]) -> Optional[tuple]:
    """This host's weight-read rates in GB/s — ``(from_disk, from_ram)`` — out of
    the stamps' own ``cold_context`` (weights ≤5 % / ≥95 % in the page cache).
    None until each state has :data:`RATE_MIN_SAMPLES` stamps: no rate is
    assumed. Measured 2026-11-05 here: ~0.6 GB/s from disk, ~4.9 from RAM."""
    disk, ram = [], []
    for s in stamps:
        c = (s or {}).get("cold_context") or {}
        gb, pct, load = c.get("weights_gb"), c.get("page_cache_pct"), c.get("http_to_ready_s")
        if not gb or gb < RATE_MIN_GB or pct is None or not load or load <= 0:
            continue
        if pct <= 5:
            disk.append(gb / load)
        elif pct >= 95:
            ram.append(gb / load)
    if len(disk) < RATE_MIN_SAMPLES or len(ram) < RATE_MIN_SAMPLES:
        return None
    disk.sort()
    ram.sort()
    return disk[len(disk) // 2], ram[len(ram) // 2]


def from_disk(stamp: Optional[dict], rates: Optional[tuple]) -> Optional[dict]:
    """The stamp with ``cold_start_s`` as a load FROM DISK — the one state every
    engine is compared in (owner, 2026-11-08: rank by the wait you actually get;
    the 2026-11-05 re-measure found 15 of 24 engines' weights under 1 % in the
    page cache). A load measured with share ``c`` of its ``B`` GB in RAM read
    ``c·B`` at the RAM rate; from disk it would read them at the disk rate:
    ``+ c·B·(1/disk − 1/ram)``. The measured value stays in
    ``cold_start_measured_s``; ``cold_start_basis`` says which one
    ``cold_start_s`` is (``as-measured`` when the stamp has no context or the
    host no rates yet)."""
    if not stamp or stamp.get("cold_start_s") is None:
        return stamp
    out = dict(stamp)
    raw = float(stamp["cold_start_s"])
    out["cold_start_measured_s"] = raw
    out["cold_start_basis"] = "as-measured"
    c = stamp.get("cold_context") or {}
    gb, pct = c.get("weights_gb"), c.get("page_cache_pct")
    if rates and gb and pct is not None and rates[0] < rates[1]:
        rd, rr = rates
        out["cold_start_s"] = round(raw + float(gb) * float(pct) / 100.0 * (1.0 / rd - 1.0 / rr), 2)
        out["cold_start_basis"] = "from-disk"
    return out


def comparable(stamps: list) -> list:
    """Every stamp on one basis (:func:`from_disk`), the rates learned from all
    of them — what each engine list hands its ranking and its readers."""
    rates = load_rates(stamps)
    return [from_disk(s, rates) for s in stamps]


def cold_context(bundle, place) -> dict:
    """What a cold start ran against, taken at the grant (before the spawn):
    where it was placed, where the weights live, how much of them the page
    cache already held, and how much RAM was free. These are the conditions
    that decide whether a load reads RAM or disk — without them two cold
    starts of the same size cannot be compared."""
    files = _weight_files(bundle)
    sizes = [_resident_bytes(f) for f in files]
    known = [s for s in sizes if s is not None]
    total = sum(s[1] for s in known)
    resident = sum(s[0] for s in known)
    to_dict = getattr(place, "to_dict", None)
    return {
        "placement": to_dict() if callable(to_dict) else None,
        "gpus": list(getattr(place, "gpus", ()) or ()),
        "weights_gb": round(total / 1e9, 2) if known else None,
        "weights_mounts": sorted({_mount_of(f) for f in files}),
        "page_cache_pct": (round(100.0 * resident / total, 1)
                           if known and len(known) == len(sizes) and total else None),
        "mem_available_gb": _mem_available_gb(),
    }


def _start(bundle, *, runner, priority, wait_s, placements) -> tuple:
    """Start ``bundle``; returns ``(engine, cold_start_s, context)`` — grant to
    healthy, and the :func:`cold_context` taken at the grant plus the start's
    phases. The context is read before the clock starts, so it costs the
    measured time nothing."""
    granted: dict = {}

    def on_granted(lease, place) -> None:
        try:
            granted["ctx"] = cold_context(bundle, place)
        except Exception as exc:  # noqa: BLE001 — context must never stop a measurement
            log.debug("cold context for %s failed: %s", bundle.id, exc)
            granted["ctx"] = {}
        granted["t"] = time.monotonic()

    eng = runner.start(bundle, placements=placements, caller="visible-probe",
                       priority=priority, wait_s=wait_s, on_granted=on_granted)
    cold = round(time.monotonic() - granted.get("t", time.monotonic()), 2)
    ctx = dict(granted.get("ctx") or {})
    ctx.update(getattr(eng, "start_phases", None) or {})
    ctx["poll_s"] = getattr(runner, "health_poll_s", None)
    return eng, cold, ctx


def _placements(bundle, broker=None):
    from okuro.inference import placement as P

    q = bundle.qualification or {}
    ctx = int(q.get("serving_ctx") or bundle.context_length or 8192)
    served = replace(bundle, context_length=ctx)
    # sized like activation: minus VRAM nothing can free (gateway._placements)
    resident = P.resident_gb(broker) if broker is not None else None
    return served, P.speed_first(P.plan(served, ctx=ctx, prefer_gpu=q.get("gpu"),
                                        resident=resident))


def measure_engine(bundle_id: str, *, runner=None, priority: Optional[str] = None,
                   wait_s: float = 900.0, write: bool = True, root=None,
                   try_budget: bool = True) -> dict:
    """Measure one activated Write or See engine and stamp ``qualification["visible"]``.

    A See engine (capability ``vlm``) is asked about the red test picture and
    its answer must name the colour (``answer_ok``).

    One GPU load (two for an always-on thinker: the second with
    ``--reasoning-budget THINK_BUDGET``). Through okuro's broker at
    ``priority`` (background by default); the engine is always stopped.
    """
    from okuro.ai_models.bundle import bundles_root, load_bundle, write_bundle
    from okuro.bridge.local_models import _reasoning_of
    from okuro.inference.broker import BACKGROUND

    base = root or bundles_root()
    bundle = load_bundle(base / bundle_id)
    if bundle is None or (bundle.qualification or {}).get("activated") is not True:
        return {"ok": False, "error": f"{bundle_id} is not an activated engine"}
    if runner is None:
        from okuro.inference.broker import Broker
        from okuro.inference.engine import EngineRunner

        runner = EngineRunner(Broker())
    priority = priority or BACKGROUND
    reasoning = _reasoning_of(bundle)
    see = bundle.capability == "vlm"
    image = None
    expect: Optional[tuple] = None
    if see:
        from okuro.inference.activation import _probe_png

        image, expect = _probe_png(), SEE_EXPECT

    def good(st: Stream) -> bool:
        return visible_ok(st) and answer_ok(st, expect) is not False

    def run(b, *, marker: bool = False) -> dict:
        served, places = _placements(b, getattr(runner, "_broker", None))
        eng, cold, ctx = _start(served, runner=runner, priority=priority, wait_s=wait_s,
                                placements=places)
        try:
            cold_s = stream_visible(eng.endpoint, served_payload(
                b.id, reasoning, no_think=marker, image=image))
            warm_s = stream_visible(eng.endpoint, served_payload(
                b.id, reasoning, no_think=marker, image=image))
            raw = (stream_visible(eng.endpoint, served_payload(b.id, reasoning, raw=True,
                                                               image=image))
                   if warm_s.reasoning_tokens == 0 and (reasoning or {}).get("kwarg") else None)
            nothink = (stream_visible(eng.endpoint, served_payload(
                b.id, reasoning, no_think=True, image=image))
                       if warm_s.reasoning_tokens > 0 and not marker else None)
        finally:
            runner.stop(b.id)
        return {"cold_start_s": cold, "cold_context": ctx, "cold": cold_s, "warm": warm_s,
                "raw": raw, "no_think": nothink}

    first = run(bundle)
    beh = thinking_behaviour(first["warm"], first["raw"], first["no_think"], reasoning)
    chosen, budget_used = first, None
    if beh["thinking"] == "switchable" and beh["switch"]["kind"] == "no_think":
        # It thinks unless the marker is sent; the gateway sends it once this is
        # stamped (bridge.local.with_reasoning_off). Cold and warm numbers are
        # measured again WITH the marker, on a fresh load.
        chosen = run(bundle, marker=True)
    if beh["thinking"] == "always" and try_budget:
        # 0 first: thinking OFF where the template honours a zero budget (the
        # gateway serves thinking off by default; measured 2026-11-03: a 12B
        # writer at 256 spent ~256 hidden tokens per prompt, 12.6–25.5 s, and
        # at 0 answered in 0.9–3.3 s) — else a bounded 256 so an answer arrives
        for budget in (0, THINK_BUDGET):
            args = dict(bundle.engine_args or {})
            args["reasoning-budget"] = str(budget)
            second = run(replace(bundle, engine_args=args))
            if good(second["warm"]):
                beh["switch"] = {"kind": "budget", "flag": "reasoning-budget",
                                 "value": budget}
                chosen, budget_used = second, args
                break
    warm, cold = chosen["warm"], chosen["cold"]
    stamp = {
        "schema": SCHEMA,
        "cold_start_s": chosen["cold_start_s"],
        "cold_context": chosen.get("cold_context") or {},
        "ttv_cold_s": _r(cold.ttv_s),
        "ttv_s": _r(warm.ttv_s),
        "first_visible_s": _r(warm.first_visible_s),
        "visible_ok": visible_ok(warm),
        # See: the answer named the test picture's colour (warm AND cold); a
        # fast wrong answer is never picked. None for Write (nothing to check).
        "answer_ok": (None if expect is None
                      else bool(answer_ok(warm, expect) and answer_ok(cold, expect))),
        "answer_head": warm.text.strip()[:120] if see else None,
        # leaked self-talk in the visible answer (cold or warm): not an answer
        "self_talk": self_talk(warm.text) or self_talk(cold.text),
        "visible_tokens": warm.visible_tokens,
        "reasoning_tokens": warm.reasoning_tokens,
        "visible_tok_s": warm.visible_tok_s,
        "thinking": beh["thinking"],
        "switch": beh["switch"],
        "budget": VISIBLE_BUDGET,
        "target": TARGET_VISIBLE,
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "probes": {k: (v.to_dict() if isinstance(v, Stream) else None)
                   for k, v in (("cold", first["cold"]), ("warm", first["warm"]),
                                ("raw", first["raw"]), ("no_think", first["no_think"]))},
    }
    if write:
        fresh = load_bundle(base / bundle_id) or bundle
        if fresh.capability != bundle.capability:
            # The bundle was re-purposed while this ran (measured 2026-10-01: a
            # chat model turned into a decide model mid-measurement). The stamp
            # describes the old purpose — writing it would undo the new one.
            log.info("%s changed capability during the visible measurement — not stamped",
                     bundle_id)
            return {"ok": False, "bundle_id": bundle_id,
                    "error": "capability changed during the measurement"}
        fresh.qualification = {**(fresh.qualification or {}), "visible": stamp}
        if budget_used is not None:
            # Only the key this measurement owns: the rest of the snapshot taken
            # at the start may be stale (a lost update overwrote engine_args).
            fresh.engine_args = {**(fresh.engine_args or {}),
                                 "reasoning-budget": budget_used["reasoning-budget"]}
        write_bundle(fresh, root=base)
        try:
            from okuro.bridge.local_models import invalidate

            invalidate()
        except Exception:  # noqa: BLE001
            pass
    return {"ok": True, "bundle_id": bundle_id, **stamp}


__all__ = ["MIN_VISIBLE", "PROMPT", "SCHEMA", "SEE_EXPECT", "SEE_PROMPT", "Stream",
           "answer_ok", "self_talk", "TARGET_VISIBLE", "THINK_BUDGET",
           "VISIBLE_BUDGET", "comparable", "from_disk", "load_rates", "measure_engine",
           "parse_stream", "served_payload", "stream_visible", "thinking_behaviour",
           "visible_ok"]
