# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Activation — the step between "downloaded" and "usable". Pick the
#          serving context and placements (placement planner), wait for the
#          GPU in the broker queue at BACKGROUND priority, start the engine,
#          prove it chats (and calls tools, if it claims to), measure VRAM +
#          speed, stop it, and stamp bundle.qualification. Queued after a pull
#          or an adopt (the daemon runs that queue one bundle at a time), and
#          run on FIRST USE by the gateway at INTERACTIVE priority.
# index:
#   constants
#   manifest helpers   is_activatable / is_activated / activation_state /
#                      queue_activation / failure_cooldown_s / recent_failure /
#                      failure_retry_after (Retry-After of a failed stamp) · START_REFUSED
#                      (start guard refused before any lease: pending, never a GPU verdict)
#   placement          _failed_gpus (planning lives in inference/placement.py)
#   serving checks     _chat_check / _tool_round_trip / _mtp_from_timings
#   def activate_bundle
#   def pending_bundles / run_pending_activations
#   def activation_task   (daemon entry: skipped / partial, never a silent ok)
# AGENT_HEADER_END -->
"""Activate a local model bundle.

A bundle on disk is *servable* (weights + recipe); it is *activated* once okuro
has actually run it here and it answered. Only activated bundles are offered
to the bridge's ``local`` provider and the loopback gateway, so nothing
downstream ever routes to a model that was never seen working.

Activation, in order:

1. **Placement** — :func:`okuro.inference.placement.choose_serving_ctx`: the
   bundle's own ``context_length`` if a fast placement (one GPU, or a split)
   holds it on the servable GPUs this engine binary can run on, sized to
   their CAPACITY (``vram − reserve_gb``), else the largest power of two that
   does (never below 4096). A GPU whose engine could not start this bundle
   before (recorded in ``gpu_results``) is excluded.
2. **Wait + probe** — :func:`okuro.inference.probe.probe_bundle` starts the
   engine through the broker's lease cycle at BACKGROUND priority: it waits
   its turn in the GPU queue (interactive requests go first) for up to
   ``ACTIVATION_WAIT_S``, then loads, runs a first completion, measures VRAM,
   and — while the engine is still up — runs the serving checks: a
   throughput completion (tok/s, MTP draft acceptance when present) and,
   when the prompting block says ``supports_tools``, one full tool round trip
   (tool_calls returned, tool result answered).
3. **Stop** — the probe tears the engine down on every path. Activation never
   leaves an engine running.
4. **Stamp** — ``bundle.qualification`` (okuro.qualification/v1) records
   ``activated, state, gpu, serving_ctx, measured_vram_gb, tok_s, tools_ok,
   tools_error, capabilities, mtp, at, error`` plus the per-GPU results.
   Capabilities are separate: chat passed + tools failed is ``activated``
   for chat with ``tools_ok: False`` — never offered where tools are needed.

An engine that fails to START on one GPU (EngineStartError — e.g. a binary
built without that GPU's CUDA arch) is recorded and the remaining placements
are tried. A start the night rule skipped (P5, BrokerSkipped) marks no GPU
failed, nor does a start whose port another engine answered (EnginePortTaken:
retried on a fresh port, then pending). When the queue wait times out, the stamp is ``state: pending`` and
the daemon task ``local-model-activation`` puts it back in the queue. A bundle
no servable GPU could hold even when idle fails instead of pending forever.
No GPU at all (okuro-air) is ``pending`` — okuro works without local
inference; nothing fails.

**Who calls this, and how.** Three callers, one function:

- a pull or an adopt stamps ``pending`` and the daemon task drains that queue
  at BACKGROUND priority — only bundles somebody explicitly brought in;
- ``okuro models activate <id>`` runs one, explicitly, and always retries a
  past failure;
- the loopback gateway runs one on FIRST USE, at INTERACTIVE priority with
  ``stamp_pending=False``: a caller is blocked on it, so it takes its turn in
  front of background work, and a queue timeout is reported to that caller
  instead of enqueueing background work nobody asked for. A FAILED stamp
  holds off the next automatic attempt for :func:`failure_cooldown_s`
  (:func:`recent_failure`) so a client loop cannot turn one broken bundle into
  a stream of GPU loads.
"""

from __future__ import annotations

import contextlib
import json
import logging
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator, Optional

from okuro.inference.probe import QUALIFICATION_SCHEMA

log = logging.getLogger("okuro.inference.activation")

ACTIVATED, PENDING, FAILED = "activated", "pending", "failed"
ACTIVATION_CALLER = "activation"
from okuro.inference.placement import MIN_SERVING_CTX  # one floor, one owner  # noqa: E402
#: How long one activation waits in the GPU queue before it goes back to
#: ``pending`` (background priority: every interactive request goes first).
ACTIVATION_WAIT_S = 300.0
#: After a FAILED activation, how long an automatic (first-use) activation of
#: that bundle stays refused — a failure costs a GPU load, so it is not repeated
#: on the next request. ``okuro models activate <id>`` always retries.
FAILURE_COOLDOWN_S = 30 * 60.0
#: The daemon task's 1800 s timeout, minus a margin: a queue run stops
#: starting new waits once this is spent.
_QUEUE_BUDGET_S = 1500.0
_TEXT_ENGINES = ("llama-server", "vllm", "llama-cpp-python")
# "decide": a decision model (inference/decide.py) — served by the same text
# engine, proved by decision probes instead of chat/tools/reasoning checks.
_ACTIVATABLE_CAPS = ("llm", "vlm", "decide")
# A start failure that says one of these ran out of memory is about the
# moment, not about the GPU — it must not blacklist the card for the bundle.
_OOM_MARKERS = ("out of memory", "cudamalloc failed", "oom", "failed to allocate")

_Post = Callable[..., dict]


def _now_iso(clock: Optional[Callable[[], float]] = None) -> str:
    t = (clock or time.time)()
    return datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_epoch(value: Optional[str]) -> Optional[float]:
    """``2026-09-23T09:06:27Z`` → epoch seconds; None when unreadable."""
    if not value:
        return None
    try:
        return datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def failure_cooldown_s() -> float:
    """How long a failed activation blocks the automatic retry."""
    import os

    raw = os.environ.get("OKURO_LOCAL_ACTIVATION_COOLDOWN_S", "").strip()
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            log.warning("OKURO_LOCAL_ACTIVATION_COOLDOWN_S=%r is not a number", raw)
    return FAILURE_COOLDOWN_S


def recent_failure(qualification: Optional[dict], *, now: Optional[float] = None,
                   cooldown_s: Optional[float] = None) -> Optional[str]:
    """Why an AUTOMATIC activation of this bundle must not run again yet.

    A failed activation is a GPU load that ended in an error; repeating it on
    the next request would be a hot loop that keeps a card busy failing the
    same way. Within ``cooldown_s`` of the stamp, the recorded reason is
    returned instead — the caller reports it rather than trying again. An
    explicit ``okuro models activate <id>`` does not consult this.

    ``None`` when the stamp is not a failure, when the cooldown is spent, or
    when the stamp carries no readable timestamp (an unprovable age never
    blocks a retry).
    """
    q = qualification or {}
    if q.get("activated") is True or q.get("state") != FAILED:
        return None
    at = _iso_epoch(q.get("at") or q.get("queued_at"))
    if at is None:
        return None
    window = failure_cooldown_s() if cooldown_s is None else cooldown_s
    age = (time.time() if now is None else now) - at
    if age >= window:
        return None
    return (f"activation failed {int(age)}s ago: "
            f"{q.get('error') or q.get('reason') or 'no reason recorded'}")


def failure_retry_after(qualification: Optional[dict], *, now: Optional[float] = None,
                        cooldown_s: Optional[float] = None) -> Optional[float]:
    """Seconds left of a failed activation's cooldown (:func:`recent_failure`)
    — the ``Retry-After`` a caller gets while it holds. None when the stamp
    is not a failure or carries no readable time; 0 once spent."""
    q = qualification or {}
    if q.get("activated") is True or q.get("state") != FAILED:
        return None
    at = _iso_epoch(q.get("at") or q.get("queued_at"))
    if at is None:
        return None
    window = failure_cooldown_s() if cooldown_s is None else cooldown_s
    age = (time.time() if now is None else now) - at
    return round(max(0.0, window - age), 1)


# ---------------------------------------------------------------------------
# Manifest helpers
# ---------------------------------------------------------------------------

def _llm_accepts(bundle) -> bool:
    """An LLM/VLM bundle served by an OpenAI-compatible text engine. The
    ``accepts`` predicate of the llm/vlm qualifier — the original activation
    gate, now one entry in the per-capability registry."""
    return (getattr(bundle, "capability", None) in _ACTIVATABLE_CAPS
            and getattr(bundle, "engine", None) in _TEXT_ENGINES)


def is_activatable(bundle) -> bool:
    """Is any registered qualifier able to prove this bundle here?

    Generic across capabilities: llm/vlm (this module) and tts
    (:mod:`okuro.inference.tts_qualify`). The old hardcoded ``capability in
    ("llm","vlm")`` gate is now the llm qualifier's ``accepts``. A produce
    model (picture, clip, music, 3D) has none: its test is a Recipe test run
    (Onboarding v2 P5).
    """
    from okuro.inference import qualifiers

    return qualifiers.is_qualifiable(bundle)


def is_activated(bundle) -> bool:
    return (getattr(bundle, "qualification", None) or {}).get("activated") is True


def activation_state(bundle) -> str:
    """``activated`` | ``pending`` | ``failed`` | ``probed`` | ``none``."""
    from okuro.ai_models.bundle import activation_state_of

    return activation_state_of(getattr(bundle, "qualification", None))


def queue_activation(bundle, *, reason: str = "queued after download",
                     clock: Optional[Callable[[], float]] = None, again: bool = False) -> bool:
    """Mark ``bundle`` pending activation (in memory; the caller writes it).

    No-op (False) for a bundle that is not activatable or is already
    activated. Keeps the per-GPU results of an earlier attempt, so a GPU the
    engine cannot run on stays skipped. ``again=True`` queues an ACTIVATED
    bundle once more (how it is served changed, e.g. a raised context cap):
    its measurements stay until the new activation stamps over them.
    """
    if not is_activatable(bundle) or (is_activated(bundle) and not again):
        return False
    prev = dict(getattr(bundle, "qualification", None) or {})
    if again and is_activated(bundle):
        bundle.qualification = {**prev, "activated": False, "state": PENDING, "reason": reason,
                                "queued_at": _now_iso(clock), "error": None}
        return True
    bundle.qualification = {
        "schema": QUALIFICATION_SCHEMA,
        "activated": False,
        "state": PENDING,
        "reason": reason,
        "queued_at": _now_iso(clock),
        "error": None,
        "gpu_results": prev.get("gpu_results") or {},
    }
    return True


# ---------------------------------------------------------------------------
# Placement
# ---------------------------------------------------------------------------

def _failed_gpus(qualification: Optional[dict]) -> set[int]:
    """GPUs where this bundle's engine could not start (not OOM, not busy)."""
    out: set[int] = set()
    for key, res in ((qualification or {}).get("gpu_results") or {}).items():
        if isinstance(res, dict) and res.get("ok") is False and res.get("kind") == "start":
            try:
                out.add(int(key))
            except (TypeError, ValueError):
                continue
    return out


# ---------------------------------------------------------------------------
# Serving checks (run while the probe's engine is up)
# ---------------------------------------------------------------------------

_THROUGHPUT_PROMPT = ("Count from 1 to 60, separated by single spaces. "
                      "Output only the numbers.")
_TOOL = {
    "type": "function",
    "function": {
        "name": "get_time",
        "description": "Current local time in a city.",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string", "description": "City name"}},
            "required": ["city"],
        },
    },
}
_TOOL_PROMPT = "What time is it in Zurich right now? Use the get_time tool."
_TOOL_RESULT_TIME = "14:05"


def _default_post(url: str, payload: dict, timeout: int = 300) -> dict:
    from okuro.bridge.local import _api_post

    return _api_post(url, payload, timeout=timeout)


def _message(resp: dict) -> dict:
    choices = resp.get("choices") or []
    return (choices[0].get("message") or {}) if choices else {}


def _mtp_from_timings(timings: dict, expected: bool) -> Optional[dict]:
    """Speculative-decoding acceptance as llama-server reports it, if any."""
    n = timings.get("draft_n")
    acc = timings.get("draft_n_accepted")
    if n is None and not expected:
        return None
    return {
        "enabled": bool(expected),
        "draft_n": n,
        "draft_accepted": acc,
        "acceptance": round(acc / n, 3) if n and acc is not None else None,
    }


def _chat_check(endpoint: str, model: str, *, post: _Post, mtp_expected: bool,
                clock: Callable[[], float] = time.monotonic) -> dict:
    t0 = clock()
    r = post(f"{endpoint}/v1/chat/completions", {
        "model": model,
        "messages": [{"role": "user", "content": _THROUGHPUT_PROMPT}],
        "max_tokens": 2048,
        "temperature": 0,
    }, timeout=300)
    dt = max(clock() - t0, 1e-6)
    if "error" in r:
        return {"chat_ok": False, "chat_error": str(r["error"])}
    msg = _message(r)
    # A REAL answer, not thinking. reasoning_content is the chain-of-thought
    # channel; a runaway thinker fills it and emits no content, yet counting it
    # here let such a model pass activation and then hang every serve. Require
    # message.content — a legitimate thinking model still emits it after its
    # thinking (thinking is ON here, the served default, and the prompt is
    # closed). The open-ended runaway behaviour is measured separately by
    # _reasoning_check; this gate only asks "did it produce an answer at all".
    text = msg.get("content") or ""
    timings = r.get("timings") or {}
    usage = r.get("usage") or {}
    tok_s = timings.get("predicted_per_second")
    if tok_s is None and usage.get("completion_tokens"):
        tok_s = usage["completion_tokens"] / dt
    out = {"chat_ok": bool(text.strip()),
           "tok_s": round(float(tok_s), 1) if tok_s is not None else None,
           "mtp": _mtp_from_timings(timings, mtp_expected)}
    if not out["chat_ok"]:
        out["chat_error"] = "empty completion"
    return out


def _tool_round_trip(endpoint: str, model: str, *, post: _Post) -> tuple[bool, Optional[str]]:
    """One full round trip: the model calls get_time, then answers its result."""
    url = f"{endpoint}/v1/chat/completions"
    messages = [{"role": "user", "content": _TOOL_PROMPT}]
    r1 = post(url, {"model": model, "messages": messages, "tools": [_TOOL],
                    "tool_choice": "auto", "max_tokens": 4096, "temperature": 0},
              timeout=300)
    if "error" in r1:
        return False, f"tool call request failed: {r1['error']}"
    msg = _message(r1)
    calls = msg.get("tool_calls") or []
    if not calls:
        return False, "no tool_calls returned"
    call = calls[0]
    fn = (call.get("function") or {})
    if fn.get("name") != "get_time":
        return False, f"called {fn.get('name')!r}, expected 'get_time'"
    try:
        args = json.loads(fn.get("arguments") or "{}")
    except (TypeError, ValueError):
        return False, f"tool arguments are not JSON: {fn.get('arguments')!r}"
    if not isinstance(args, dict):
        return False, f"tool arguments are not an object: {args!r}"
    messages = messages + [
        {"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls},
        {"role": "tool", "tool_call_id": call.get("id") or "call_0",
         "content": json.dumps({"city": args.get("city") or "Zurich",
                                "time": _TOOL_RESULT_TIME})},
    ]
    r2 = post(url, {"model": model, "messages": messages, "tools": [_TOOL],
                    "max_tokens": 4096, "temperature": 0}, timeout=300)
    if "error" in r2:
        return False, f"tool result request failed: {r2['error']}"
    final = _message(r2)
    if not (final.get("content") or "").strip():
        again = bool(final.get("tool_calls"))
        return False, ("called the tool again instead of answering" if again
                       else "empty answer to the tool result")
    return True, None


#: An open-ended prompt that gives a thinking model room to run away. The
#: throughput prompt ("count to 60") is too closed to reveal it — a reasoning
#: model answers that briefly and passes, then loops on real chat. This one
#: does not.
_REASONING_PROMPT = (
    "Explain, step by step and in as much detail as you can, how a modern CPU "
    "executes a single machine instruction.")


def _served_template(bundle) -> Optional[str]:
    """The chat template llama-server will actually use — the repaired file if
    ingest wrote one, else the embedded copy on the prompting block."""
    served = (bundle.engine_args or {}).get("chat-template-file")
    if served:
        try:
            return Path(served).read_text()
        except OSError:
            pass
    return ((bundle.prompting or {}).get("chat_template") or {}).get("template")


def _reasoning_check(endpoint: str, model: str, *, post: _Post,
                     toggle: Optional[dict]) -> Optional[dict]:
    """MEASURE how a model reasons, so okuro serves ANY downloaded LLM correctly.

    A thinking model can spend its whole budget on a chain of thought and emit
    no answer (measured 2026-09-24: content 0, reasoning 6.5k, finish=length).
    This proves the behaviour empirically instead of trusting a name list:

      * ``toggle`` present (the template exposes an off-switch) → probe WITH
        thinking off. An answer with no thinking shown (no reasoning channel,
        no ``<think>`` block) ⇒ the switch works: record it — however long the
        answer runs. Still thinking ⇒ the switch is ineffective for these
        weights ⇒ uncontrollable.
      * no toggle → probe as served. An answer with no thinking shown ⇒ not a
        thinker (``None``). Otherwise it thinks and cannot be switched off ⇒
        ``{"controllable": False}``, which okuro records and surfaces rather
        than pretending it can quiet it.

    Returns the value for ``qualification.reasoning``; ``None`` = nothing to
    control. A probe error returns ``None`` (never blocks activation).
    """
    def probe(extra: dict) -> Optional[dict]:
        body = {"model": model, "messages": [{"role": "user", "content": _REASONING_PROMPT}],
                "max_tokens": 512, "temperature": 0}
        body.update(extra)
        r = post(f"{endpoint}/v1/chat/completions", body, timeout=300)
        if "error" in r:
            return None
        msg = _message(r)
        content = (msg.get("content") or "").strip()
        reasoning = (msg.get("reasoning_content") or "").strip()
        # Thinking SHOWN: a reasoning channel, or a <think> block in content
        # (no reasoning parser). A long answer without either is an answer:
        # the probe asks for "as much detail as you can" in 512 tokens, and a
        # plain model that fills them with its answer is not a runaway.
        # Measured 2026-11-29: reading finish_reason=length as a runaway
        # tagged 30 of 40 models (Qwen3-Coder, Devstral …) uncontrollable, so
        # the gateway cut each of their answers to 2048 tokens.
        thinks = bool(reasoning) or "<think>" in content.lower()
        return {"quiet": bool(content) and not thinks, "reasoning_len": len(reasoning)}

    if toggle:
        res = probe({"chat_template_kwargs": {toggle["kwarg"]: toggle.get("off_value", False)}})
        if res is None:
            return None
        if res["quiet"]:
            return {**toggle, "measured": True}
        return {"controllable": False, "measured": True, "note": "toggle ineffective"}

    res = probe({})
    if res is None:
        return None
    if res["quiet"]:
        return None
    return {"controllable": False, "measured": True}


def _probe_png(rgb: tuple[int, int, int] = (220, 20, 20), size: int = 64) -> str:
    """A solid-colour PNG as a base64 data URL — stdlib only, no image library."""
    import base64
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    row = b"\x00" + bytes(rgb) * size
    raw = zlib.compress(row * size, 9)
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", raw) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(png).decode()


_VISION_PROMPT = "What colour is this image? Answer with one word."
#: Words that count as seeing the probe image (a solid red square).
_VISION_EXPECT = ("red", "crimson", "scarlet")


def _vision_check(endpoint: str, model: str, *, post: _Post,
                  toggle: Optional[dict]) -> dict:
    """Prove a VLM SEES: send a solid red image, require the answer to name it.

    A vision model served without its projector (or with one that does not fit)
    either rejects the image or answers blind; both fail here, so a ``vlm``
    bundle is never activated on text alone.
    """
    body = {"model": model, "temperature": 0, "max_tokens": 1024,
            "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": _probe_png()}},
                {"type": "text", "text": _VISION_PROMPT}]}]}
    if toggle:
        body["chat_template_kwargs"] = {toggle["kwarg"]: toggle.get("off_value", False)}
    r = post(f"{endpoint}/v1/chat/completions", body, timeout=300)
    if "error" in r:
        return {"vision_ok": False, "vision_error": f"image request failed: {r['error']}"}
    answer = (_message(r).get("content") or "").strip()
    ok = any(w in answer.lower() for w in _VISION_EXPECT)
    out = {"vision_ok": ok, "vision_answer": answer[:80]}
    if not ok:
        out["vision_error"] = f"did not name the colour of a red test image: {answer[:80]!r}"
    return out


def _serving_checks(bundle, *, post: _Post) -> Callable[[object], dict]:
    if getattr(bundle, "capability", None) == "decide":
        # A decision model is asked one letter, never chatted with: its proof
        # is that the probe decisions come back right through the readout.
        from okuro.inference.decide import decision_checks

        return decision_checks(bundle, post=post)
    constraints = ((bundle.prompting or {}).get("constraints") or {})
    supports_tools = constraints.get("supports_tools") is True
    mtp_expected = "mtp" in str((bundle.engine_args or {}).get("spec-type") or "").lower()
    from okuro.ai_models.ingest import reasoning_control

    toggle = reasoning_control(_served_template(bundle))

    def run(eng) -> dict:
        out = _chat_check(eng.endpoint, bundle.id, post=post, mtp_expected=mtp_expected)
        if supports_tools:
            ok, err = _tool_round_trip(eng.endpoint, bundle.id, post=post)
            out["tools_ok"], out["tools_error"] = ok, err
        else:
            out["tools_ok"] = None
        # MEASURED reasoning contract — authoritative over the template guess.
        out["reasoning"] = _reasoning_check(eng.endpoint, bundle.id, post=post, toggle=toggle)
        if getattr(bundle, "capability", None) == "vlm":
            out.update(_vision_check(eng.endpoint, bundle.id, post=post, toggle=toggle))
        return out

    return run


# ---------------------------------------------------------------------------
# Activation
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def _activation_lock(bundle_dir: Path) -> Iterator[bool]:
    """Cross-process: one activation per bundle at a time. Yields False if held."""
    import fcntl

    path = Path(bundle_dir) / ".activation.lock"
    try:
        fh = open(path, "a+")
    except OSError:
        yield True  # read-only store: nothing to lock against, proceed
        return
    try:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    finally:
        fh.close()


#: A start the admission policy skipped (P5 night rule, user programs on the card).
SKIPPED = "skipped"

#: The qualification ``verdict`` for a bundle no GPU can ever hold. Stamped with
#: ``state: failed`` — terminal: the daemon queue only drains ``pending``, and
#: the ability map counts the engine as "needs a stronger graphics card".
NEVER_FITS = "never_fits"

#: The start's port was answered by another engine (two starts shared it,
#: EnginePortTaken). Transient: retried on a fresh port, never counted
#: against the GPU — a GPU marked "start" is skipped for this bundle until
#: --retry-gpus. Still taken after the retries: pending, the queue retries.
PORT_TAKEN = "port_taken"
_PORT_TAKEN_RETRIES = 2

#: The start guard (inference/start_guard) refused the start BEFORE any lease:
#: its breaker is open (earlier starts failed) or a file it opens is missing /
#: on the RAID. Not a verdict on any GPU (none is marked failed) and not a
#: busy card: pending, with the guard's Retry-After — the daemon queue's next
#: pass is refused again at the cost of a stat, never a lease.
START_REFUSED = "start_refused"


def refusal_kind(exc: BaseException) -> Optional[str]:
    """``never_fits`` / ``busy`` when ``exc`` is — or was raised FROM — a GPU
    broker refusal, else None. Engines re-raise a refusal as their own error
    (``tts_qwen``: RuntimeError("GPU busy …") from BrokerRejection), so the
    cause chain is walked: a busy card must become ``pending`` and a verdict
    terminal, never the other way round."""
    from okuro.inference.broker import BrokerNeverFits, BrokerRejection

    seen = 0
    while exc is not None and seen < 8:
        if isinstance(exc, BrokerNeverFits):
            return NEVER_FITS
        if isinstance(exc, BrokerRejection):
            return "busy"
        exc = exc.__cause__ or exc.__context__
        seen += 1
    return None


def _classify_start_failure(res: dict) -> str:
    # A verdict first: BrokerNeverFits is a BrokerRejection subclass, and
    # reading it as "busy" stamped it pending and re-queued it forever.
    if res.get("error_type") == "BrokerNeverFits":
        return NEVER_FITS
    # P5: the night rule skipped a scheduled start because user programs held
    # the card — the engine never tried, so no GPU is marked failed.
    if res.get("error_type") == "BrokerSkipped":
        return SKIPPED
    if res.get("error_type") in ("BrokerRejection", "BrokerTimeout"):
        return "busy"
    if res.get("error_type") == "EnginePortTaken":
        return PORT_TAKEN
    if res.get("start_refused"):
        return START_REFUSED
    err = str(res.get("error") or "").lower()
    if any(m in err for m in _OOM_MARKERS):
        return "oom"
    return "start"


def _stamp(bundle, fields: dict, *, write: Callable, clock) -> dict:
    prev = dict(bundle.qualification or {})
    q = {
        "schema": QUALIFICATION_SCHEMA,
        "activated": False,
        "state": FAILED,
        "gpu": None,
        "serving_ctx": None,
        "measured_vram_gb": None,
        "tok_s": None,
        "tools_ok": None,
        "mtp": None,
        "at": _now_iso(clock),
        "error": None,
        "gpu_results": prev.get("gpu_results") or {},
    }
    q.update(fields)
    bundle.qualification = q
    write(bundle)
    try:  # the bridge's local model list is derived from these stamps
        from okuro.bridge.local_models import invalidate

        invalidate()
    except Exception:  # noqa: BLE001
        pass
    return q


def _pending(bundle, reason: str, *, write: Callable, clock, stamp: bool = True) -> dict:
    """Stamp ``pending`` — unless the bundle is already activated.

    "Cannot place it right now" says nothing about a model that already proved
    itself: a re-activation that finds every GPU busy keeps the old stamp (and
    the bridge keeps offering the model) instead of demoting it to pending.

    ``stamp=False`` reports the same outcome without writing it: a first-use
    activation that could not get the GPU in time must not enqueue the bundle
    for the daemon — nothing is activated in the background that the user did
    not ask for right now.
    """
    if is_activated(bundle):
        return {**bundle.qualification, "retry_reason": reason}
    if not stamp:
        return {**(bundle.qualification or {}), "activated": False,
                "state": PENDING, "reason": reason, "stamped": False}
    return _stamp(bundle, {"state": PENDING, "reason": reason}, write=write, clock=clock)


def activate_bundle(
    bundle_id: str,
    *,
    root: Optional[Path] = None,
    broker=None,
    runner=None,
    detection: Optional[dict] = None,
    post: Optional[_Post] = None,
    vram_reader: Optional[Callable[[int], float]] = None,
    registry=None,
    retry_failed_gpus: bool = False,
    clock: Optional[Callable[[], float]] = None,
    wait_s: float = ACTIVATION_WAIT_S,
    priority: Optional[str] = None,
    stamp_pending: bool = True,
    on_wait: Optional[Callable[[dict], None]] = None,
    caps: Optional[dict] = None,
    archs=...,
    ram: Optional[tuple] = None,
    comfy=None,
    should_continue: Optional[Callable[[], bool]] = None,
) -> dict:
    """Activate one bundle and stamp its qualification. Returns the stamp.

    ``wait_s`` bounds the wait in the GPU queue and ``priority`` is the place
    it takes in it — BACKGROUND by default (a queued activation yields to
    every interactive request); the gateway passes INTERACTIVE when a caller
    is waiting on this activation to answer their request.
    ``stamp_pending=False`` reports "could not get the GPU" without writing
    ``pending``, so a first-use activation never enqueues background work.
    ``on_wait(status)`` sees the queue status while it waits.
    ``should_continue`` is polled between GPU-queue rounds: False (the
    request that asked for this first use hung up) gives the queue place back.
    ``wait_s=None`` waits patiently (the broker's deadline). ``caps`` /
    ``archs`` / ``ram`` override the GPU compute capabilities, engine kernel
    list and (total, available) RAM the planner would read from this host.

    Every collaborator is injectable (broker, runner, detection, HTTP post,
    VRAM reader, engine registry, ComfyUI client) so the control flow is
    testable without a GPU or a live service. The returned dict is the
    qualification that was written, plus ``bundle_id``; a bundle that cannot be
    qualified at all (unknown, no qualifier for its capability, locked by
    another activation, already running) returns ``{"ok": False, "error": ...}``
    and stamps nothing.

    Modality-generic: the capability's qualifier
    (:mod:`okuro.inference.qualifiers`) decides how to prove the bundle — GPU
    placement + serving checks for llm/vlm, a voice probe for tts. The lock
    below is the one thing they share.
    """
    from okuro.ai_models.bundle import bundles_root, load_bundle, write_bundle
    from okuro.inference import qualifiers

    base = Path(root) if root is not None else bundles_root()
    bundle = load_bundle(base / bundle_id)
    if bundle is None:
        return {"ok": False, "bundle_id": bundle_id, "error": f"unknown bundle: {bundle_id}"}
    qualifier = qualifiers.qualifier_for(bundle)
    if qualifier is None:
        return {"ok": False, "bundle_id": bundle_id,
                "error": f"{bundle_id} has no qualifier for its capability "
                         f"(capability={bundle.capability}, engine={bundle.engine})"}

    def write(b) -> None:
        write_bundle(b, root=base)

    # A half bundle never costs a GPU load: the missing parts are named and
    # stamped as the failure, the same finding a pull now refuses up front.
    from okuro.ai_models.completeness import missing_parts

    missing = missing_parts(bundle)
    if missing:
        with _activation_lock(bundle.path) as got:
            if not got:
                return {"ok": False, "bundle_id": bundle_id,
                        "error": "another activation of this bundle is running"}
            q = _stamp(bundle, {"state": FAILED, "incomplete": missing,
                                "error": "incomplete model: " + "; ".join(missing)},
                       write=write, clock=clock)
        return {"ok": False, "bundle_id": bundle_id, **q}

    with _activation_lock(bundle.path) as got:
        if not got:
            return {"ok": False, "bundle_id": bundle_id,
                    "error": "another activation of this bundle is running"}
        result = qualifier.run(
            bundle, root=base, write=write, broker=broker, runner=runner,
            detection=detection, post=post, vram_reader=vram_reader,
            registry=registry, retry_failed_gpus=retry_failed_gpus, clock=clock,
            wait_s=wait_s, priority=priority, stamp_pending=stamp_pending,
            on_wait=on_wait, comfy=comfy,
            plan_kw={"caps": caps, "archs": archs, "ram": ram},
            **({"should_continue": should_continue} if should_continue else {}))
    if (result.get("activated") is True and bundle.capability in ("llm", "vlm")
            and runner is None and post is None):
        # Time to visible answer (inference.visible): the Write rule ranks by
        # it, so a freshly proved text engine is measured right away (one more
        # load, same queue priority). Real infrastructure only — an injected
        # runner/post is a test double that cannot serve a stream.
        try:
            from okuro.inference.visible import measure_engine

            vis = measure_engine(bundle_id, priority=priority, root=base,
                                 wait_s=wait_s or ACTIVATION_WAIT_S)
            if vis.get("ok"):
                result = {**result, "visible": {k: v for k, v in vis.items()
                                                if k not in ("ok", "bundle_id", "probes")}}
        except Exception as exc:  # noqa: BLE001 — activation stands; the rank waits
            log.warning("time-to-visible measurement of %s failed: %s", bundle_id, exc)
    return {"ok": result.get("activated") is True, "bundle_id": bundle_id, **result}


def _activate_locked(bundle, *, broker, runner, detection, post, vram_reader,
                     retry_failed_gpus, write, clock, wait_s, priority, stamp_pending,
                     on_wait, plan_kw, should_continue=None) -> dict:
    from okuro.ai_models.edition import detect_edition, local_inference_enabled
    from okuro.inference import placement as P
    from okuro.inference.broker import BACKGROUND
    from okuro.inference.probe import probe_bundle

    priority = priority or BACKGROUND
    if detection is None:
        from okuro.capability import capabilities

        detection = capabilities()
    if not local_inference_enabled(detection):
        return _pending(bundle, f"no local GPU (okuro-{detect_edition(detection)})",
                        write=write, clock=clock, stamp=stamp_pending)
    if broker is None:
        from okuro.inference.broker import Broker

        broker = Broker()
    if runner is None:
        from okuro.inference.engine import EngineRunner

        runner = EngineRunner(broker)

    prev = bundle.qualification or {}
    gpu_results: dict = {} if retry_failed_gpus else dict(prev.get("gpu_results") or {})
    bundle.qualification = {**prev, "gpu_results": gpu_results}
    skip = set() if retry_failed_gpus else _failed_gpus(prev)
    checks = _serving_checks(bundle, post=post)
    if "resident" not in plan_kw:
        plan_kw = {**plan_kw, "resident": P.resident_gb(broker, detection=detection)}
    last_error = None
    last_cause = None
    tried = False
    port_taken = 0
    while True:
        ctx, placements = P.choose_serving_ctx(bundle, detection=detection, exclude_gpus=skip,
                                               min_ctx=MIN_SERVING_CTX, **plan_kw)
        if ctx is None:
            break
        tried = True
        replan = False
        while placements and not replan:
            served = replace(bundle, context_length=ctx, qualification=None)
            log.info("activating %s @ ctx %d — %s", bundle.id, ctx,
                     " | ".join(p.label() for p in placements))
            res = probe_bundle(served, placements=placements, runner=runner,
                               vram_reader=vram_reader, caller=ACTIVATION_CALLER, checks=checks,
                               priority=priority, wait_s=wait_s, on_wait=on_wait,
                               **({"should_continue": should_continue}
                                  if should_continue else {}))
            at = _now_iso(clock)
            place = next((p for p in placements if list(p.gpus) == res.get("gpus")), None)
            if res.get("failed_stage") != "start":
                for g in res.get("gpus") or []:
                    gpu_results[str(g)] = {"ok": True, "at": at}
                fields = _outcome(res, ctx, place)
                # WHY this context/placement (one GPU at a reduced context,
                # a split, or offload) — p5's Quick/Best reads it.
                fields["placement_rule"] = P.placement_rule(
                    ctx, [place] if place is not None else placements,
                    bundle.context_length)
                return _stamp(bundle, fields, write=write, clock=clock)
            kind = _classify_start_failure(res)
            if kind == NEVER_FITS:
                return _stamp(bundle, {"state": FAILED, "verdict": NEVER_FITS,
                                       "error": f"does not fit: {res.get('error')}"},
                              write=write, clock=clock)
            if kind == "busy":
                return _pending(bundle, f"waited in the GPU queue: {res.get('error')}",
                                write=write, clock=clock, stamp=stamp_pending)
            if kind == PORT_TAKEN:
                port_taken += 1
                if port_taken <= _PORT_TAKEN_RETRIES:
                    log.info("%s: its port was answered by another engine — retrying "
                             "(%d/%d)", bundle.id, port_taken, _PORT_TAKEN_RETRIES)
                    continue  # same placements; the start picks a fresh port
                return _pending(bundle, f"its port kept being taken by another engine: "
                                f"{res.get('error')}", write=write, clock=clock,
                                stamp=stamp_pending)
            if kind == SKIPPED:
                out = _pending(bundle, f"skipped: {res.get('error')}", write=write, clock=clock,
                               stamp=stamp_pending)
                return {**out, "skipped": True, "explain": res.get("explain")}
            if kind == START_REFUSED:
                out = _pending(bundle, f"not started: {res.get('error')}", write=write,
                               clock=clock, stamp=stamp_pending)
                backing = res.get("error_type") == "EngineBackingOff"
                return {**out, "start_refused": "backing_off" if backing else (
                            "on_cold_media" if res.get("error_type") == "EngineOnColdMedia"
                            else "start_failed"),
                        "cause": res.get("cause"), "retry_after_s": res.get("retry_after_s")}
            gpus = res.get("gpus") or list(placements[0].gpus)
            for g in gpus:
                gpu_results[str(g)] = {"ok": False, "kind": kind, "error": res.get("error"),
                                       "at": at}
            last_error = res.get("error")
            last_cause = res.get("cause") or last_cause
            if kind == "start":
                # This engine cannot run there: plan again without those GPUs
                # (the serving context may change with the cards left).
                skip |= set(gpus)
                replan = True
            else:  # out of memory at that moment: the next placement, same context
                placements = [p for p in placements if list(p.gpus) != list(gpus)]
        if not replan:
            break

    if not tried:
        allowed = P.engine_gpus(bundle.engine, detection, exclude=skip,
                                **{k: v for k, v in plan_kw.items() if k in ("caps", "archs")})
        why = ("no servable GPU this engine can run on" if not allowed else
               "larger than every servable GPU it can run on (and system RAM) "
               f"even at ctx {MIN_SERVING_CTX}")
        return _stamp(bundle, {"state": FAILED, "verdict": NEVER_FITS,
                               "error": f"does not fit any servable GPU: {why}"},
                      write=write, clock=clock)
    return _stamp(bundle, {"state": FAILED, "cause": last_cause,
                           "error": f"engine did not start on any GPU: {last_error}"},
                  write=write, clock=clock)


def _llm_qualify(bundle, *, write, broker=None, runner=None, detection=None,
                 post=None, vram_reader=None, registry=None, retry_failed_gpus=False,
                 clock=None, wait_s=ACTIVATION_WAIT_S, priority=None,
                 stamp_pending=True, on_wait=None, plan_kw=None, root=None,
                 comfy=None, should_continue=None, **_ignore) -> dict:
    """The llm/vlm qualifier's ``run`` — GPU placement, probe, serving checks.

    Behaviour-identical to the pre-registry ``activate_bundle`` body: refuse if
    an engine for this bundle is already running (a fresh start is what
    qualification measures), else drive :func:`_activate_locked`. Runs INSIDE
    the activation lock the dispatcher holds. ``comfy``/``root`` are part of the
    modality-agnostic call surface and unused here.
    """
    if registry is None:
        from okuro.inference.engine_registry import EngineRegistry

        registry = EngineRegistry(getattr(broker, "db_path", None))
    if registry.resolve(bundle.id):
        return {"ok": False, "bundle_id": bundle.id,
                "error": "an engine for this bundle is already running — "
                         "stop it first (activation measures a fresh start)"}
    return _activate_locked(
        bundle, broker=broker, runner=runner, detection=detection,
        post=post or _default_post, vram_reader=vram_reader,
        retry_failed_gpus=retry_failed_gpus, write=write, clock=clock,
        wait_s=wait_s, priority=priority, stamp_pending=stamp_pending,
        on_wait=on_wait, plan_kw=plan_kw or {}, should_continue=should_continue)


def _outcome(res: dict, ctx: int, place) -> dict:
    """Fold a served probe (+ checks) into the activation stamp fields.

    Capabilities are recorded separately: a model that served and answered
    the chat check is ACTIVATED even when its tool round trip failed — it is
    stamped ``tools_ok: False`` + ``tools_error`` and ``capabilities`` says
    what it proved. What it did not prove is never offered: the Write rule
    and the bridge aliases need ``tools_ok is True`` for anything with tools
    (:mod:`okuro.ai_models.write_choice`), and the gateway refuses a request
    carrying tools for it. Chat, vision (a vlm) and decisions (a decide
    bundle) remain the bundle's core: their failure fails the activation."""
    tools_ok = res.get("tools_ok")
    error = res.get("error")
    if error is None and res.get("chat_ok") is False:
        error = f"chat check failed: {res.get('chat_error')}"
    if error is None and res.get("vision_ok") is False:
        error = f"vision check failed: {res.get('vision_error')}"
    if error is None and res.get("decide_ok") is False:
        error = f"decision check failed: {res.get('decide_error')}"
    activated = bool(res.get("serving_ready")) and error is None
    gpus = res.get("gpus") or []
    return {
        "activated": activated,
        "state": ACTIVATED if activated else FAILED,
        "gpu": min(gpus) if gpus else None,
        "serving_ctx": ctx,
        "measured_vram_gb": res.get("measured_vram_gb"),
        "tok_s": res.get("tok_s"),
        "tools_ok": tools_ok,
        # why the tool round trip failed, when it did (the model still serves chat)
        "tools_error": (f"tool round trip failed: {res.get('tools_error')}"
                        if tools_ok is False else None),
        # what this activation PROVED, one flag per capability (None = not
        # claimed / not checked)
        "capabilities": {"chat": bool(res.get("serving_ready")) and res.get("chat_ok") is not False,
                         "tools": tools_ok},
        "mtp": res.get("mtp"),
        # The MEASURED reasoning contract: the switch that quiets a thinking
        # model, {"controllable": False} for one that cannot be quieted, or None
        # for a plain model. Authoritative over the template guess (local_models).
        "reasoning": res.get("reasoning"),
        # MEASURED for a vlm bundle: did it name the colour of a test image.
        "vision": ({"ok": res.get("vision_ok"), "answer": res.get("vision_answer")}
                   if "vision_ok" in res else None),
        # MEASURED for a decide bundle: protocol, probe latencies, misses.
        "decide": ({"ok": res.get("decide_ok"), **(res.get("decide") or {})}
                   if "decide_ok" in res else None),
        "error": error,
        "placement": res.get("placement"),
        # the probe's own fields, kept so the load-probe consumers still read it
        "serving_ready": bool(res.get("serving_ready")),
        "max_context_verified": ctx,
        "latency_s": res.get("latency_s"),
        "engine": res.get("engine"),
        "estimate_gb": round(sum(place.need_gb.values()), 2) if place is not None else None,
    }


# ---------------------------------------------------------------------------
# The queue (daemon task)
# ---------------------------------------------------------------------------

def pending_bundles(root: Optional[Path] = None) -> list:
    """Bundles stamped ``state: pending``, oldest queue entry first."""
    from okuro.ai_models.bundle import scan_bundles

    found = [b for b in scan_bundles(root) if is_activatable(b)
             and activation_state(b) == PENDING]
    found.sort(key=lambda b: str((b.qualification or {}).get("queued_at") or ""))
    return found


def run_pending_activations(root: Optional[Path] = None, *, detection: Optional[dict] = None,
                            **kw) -> dict:
    """Daemon task ``local-model-activation``: activate every pending bundle.

    Returns immediately when nothing is pending or this host has no local
    GPU — the no-GPU case must cost nothing and stamp nothing.
    """
    pending = pending_bundles(root)
    if not pending:
        return {"pending": 0}
    from okuro.ai_models.edition import local_inference_enabled

    if detection is None:
        from okuro.capability import capabilities

        detection = capabilities()
    if not local_inference_enabled(detection):
        return {"pending": len(pending), "skipped": "no local GPU"}
    results = {}
    per_wait = float(kw.pop("wait_s", ACTIVATION_WAIT_S))
    deadline = time.monotonic() + _QUEUE_BUDGET_S
    for b in pending:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            results[b.id] = "pending (queue budget spent — next run)"
            continue
        try:
            q = activate_bundle(b.id, root=root, detection=detection,
                                wait_s=min(per_wait, remaining), **kw)
        except Exception as exc:  # noqa: BLE001 — one bundle must not stop the queue
            log.exception("activation of %s crashed", b.id)
            q = {"ok": False, "error": str(exc)}
        results[b.id] = q.get("state") or ("error: " + str(q.get("error")))
    log.info("local-model-activation: %s", results)
    return {"pending": len(pending), "results": results}


def activation_task(root: Optional[Path] = None, *, detection: Optional[dict] = None,
                    **kw) -> dict:
    """Daemon entry for ``local-model-activation`` (the CLI keeps
    :func:`run_pending_activations` and its plain summary).

    * a CONFIGURED bundle store that is not there (an unmounted disk) reads as
      "nothing pending" — could not look: skipped;
    * a bundle whose activation crashed or errored: partial.

    Pending bundles on a host with no local GPU stay a noop: that is the
    designed state of an air edition (the bundle waits, nothing is stamped),
    and capabilities() itself raising already fails the run.
    """
    from okuro.ai_models.bundle import bundles_root, missing_root_reason
    from okuro.system.job_status import JobSkipped, finish

    base = Path(root) if root is not None else bundles_root()
    # absent where it was never made (the default place, a freshly chosen
    # store's okuro folder) = a noop; absent anywhere else = could not look
    why = missing_root_reason(base)
    if why:
        raise JobSkipped(why)
    out = run_pending_activations(root, detection=detection, **kw)
    results = out.get("results") or {}
    errors = [f"{bid}: {state}" for bid, state in results.items()
              if str(state).startswith("error")]
    finish(len(results) - len(errors), len(errors), "bundle activations",
           why=errors[0][:200] if errors else "")
    return out


def register_llm_qualifier() -> None:
    """Wire the llm/vlm qualifier into the registry (called at import)."""
    from okuro.inference.qualifiers import Qualifier, register

    register(Qualifier(name="llm", accepts=_llm_accepts, run=_llm_qualify,
                       capabilities=_ACTIVATABLE_CAPS))


register_llm_qualifier()


__all__ = [
    "ACTIVATED", "ACTIVATION_WAIT_S", "FAILED", "FAILURE_COOLDOWN_S", "NEVER_FITS", "PENDING",
    "MIN_SERVING_CTX", "activate_bundle", "activation_state", "failure_cooldown_s",
    "is_activatable", "is_activated", "pending_bundles", "queue_activation",
    "recent_failure", "register_llm_qualifier", "run_pending_activations",
    "activation_task",
]
