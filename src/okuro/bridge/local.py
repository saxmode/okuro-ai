# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Local model invocation via HTTP API (e.g. llama-cpp, vLLM).
# index: imports | PURPOSE_HEADER / clean_purpose / purpose_of_header / asking_for / purpose_headers (why okuro asks its gateway) | def resolve_endpoint | WAITING IS NOT GENERATING: wait_ready / read_ready / ready_max_s (phase 1 at okuro's gateway) | gateway_busy | def invoke_local | PARAM_SUPPORT (what a local-http route honours) | def check_health | def check_http_ok / check_serves (engine readiness + identity) | def stream_chat | def _api_post
# AGENT_HEADER_END -->
"""Local model invocation via HTTP API (e.g. llama-cpp, vLLM)."""

import contextlib
import contextvars
import json
import os
import time
import unicodedata
import urllib.parse
import urllib.request
import urllib.error
from typing import Iterator, Optional

from .params import applied, dropped, inherent
# every request goes through here: straight to the host inside a local-only call
from .local_only import urlopen as _urlopen


# ---------------------------------------------------------------------------
# WHY okuro asks its local gateway (GET /okuro/callers, the GPU page). An okuro
# service names the reason of a call in short plain words; the gateway keeps
# them only when the call comes from an okuro service unit. Inside an
# isolation the reason is always PRIVATE_PURPOSE, never words of the request.
# ---------------------------------------------------------------------------
PURPOSE_HEADER = "X-Okuro-Purpose"
#: a reason's length cap (characters), on both ends of the wire
PURPOSE_MAX = 60
#: the only reason sent from inside an isolation
PRIVATE_PURPOSE = "private work"

#: (purpose, pinned): the reason of the calls made in this context
_PURPOSE: contextvars.ContextVar[Optional[tuple]] = contextvars.ContextVar(
    "okuro_gateway_purpose", default=None)


def clean_purpose(text) -> Optional[str]:
    """Short plain words: control and format characters out, whitespace
    collapsed, cut at :data:`PURPOSE_MAX` characters; None when nothing is left."""
    if not isinstance(text, str):
        return None
    kept = "".join(" " if ch.isspace() else ch for ch in text
                   if ch.isspace() or unicodedata.category(ch) not in ("Cc", "Cf"))
    words = " ".join(kept.split())[:PURPOSE_MAX].rstrip()
    return words or None


def purpose_of_header(raw) -> Optional[str]:
    """A received :data:`PURPOSE_HEADER` value (percent-encoded UTF-8, see
    :func:`purpose_headers`) as clean words."""
    if not isinstance(raw, str):
        return None
    return clean_purpose(urllib.parse.unquote(raw, errors="replace"))


@contextlib.contextmanager
def asking_for(purpose: str, *, pin: bool = False) -> Iterator[None]:
    """The gateway calls made in this block say ``purpose``. An inner block
    names its own step, unless an outer one ``pin``-ned its reason (a Studio
    preview runs Make's prompt step but is not a Make)."""
    held = _PURPOSE.get()
    if held is not None and held[1]:
        yield
        return
    token = _PURPOSE.set((purpose, pin))
    try:
        yield
    finally:
        _PURPOSE.reset(token)


#: The wire name of a scheduled / background caller (gpu_policy.PRIORITY_HEADER).
PRIORITY_HEADER = "X-Okuro-Priority"
#: True inside :func:`in_background`: the gateway calls of the block are
#: background work (captions, indexing) — they load at BACKGROUND priority and
#: never make the GPU owner unload a runtime that holds a loaded model.
_BACKGROUND: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "okuro_gateway_background", default=False)


@contextlib.contextmanager
def in_background() -> Iterator[None]:
    """The gateway calls made in this block are BACKGROUND work. Measured
    2026-11-16: an image-caption run loaded a 38 GB vision model on GPU0 at
    INTERACTIVE priority in the middle of a video batch; the GPU owner
    unloaded the idle video runtime for it, and the next clip loaded cold."""
    token = _BACKGROUND.set(True)
    try:
        yield
    finally:
        _BACKGROUND.reset(token)


def _in_isolation() -> bool:
    try:
        from okuro.extensions.isolation import current
    except Exception:  # noqa: BLE001 — an okuro without isolations
        return False
    return current() is not None


def purpose_headers() -> dict:
    """The headers that tell okuro's gateway why this call asks: the block's
    reason (:func:`asking_for`, the ONE way to set it), exactly
    :data:`PRIVATE_PURPOSE` inside an isolation. Percent-encoded UTF-8 — an
    HTTP client sends ASCII header values only (httpx refuses "·"). Inside
    :func:`in_background` also :data:`PRIORITY_HEADER` ``background``. ``{}``
    when there is neither."""
    if _in_isolation():
        words = PRIVATE_PURPOSE
    else:
        held = _PURPOSE.get()
        words = clean_purpose(held[0] if held else None)
    out = {PURPOSE_HEADER: urllib.parse.quote(words, safe=" ")} if words else {}
    if _BACKGROUND.get():
        out[PRIORITY_HEADER] = "background"       # in_background(): never ahead of the owner
    return out


# ---------------------------------------------------------------------------
# Anti-degeneration sampling — the one place it is defined, applied by every
# okuro path that builds a local completion request.
# ---------------------------------------------------------------------------
# 1.1 / 0.3 are conservative: enough to break a token loop, not so much that
# they distort normal prose. Chosen here, not per call site, so every local
# generation shares one floor and it is tunable in one place.
DEFAULT_REPEAT_PENALTY = 1.1
#: The ``sampling`` keys :func:`invoke_local` puts into the request body.
SAMPLING_KEYS = ("top_p", "top_k", "min_p", "repeat_penalty", "frequency_penalty",
                 "presence_penalty", "max_tokens", "seed")
DEFAULT_FREQUENCY_PENALTY = 0.3


def with_anti_repetition(payload: dict) -> dict:
    """Fill anti-repetition sampling defaults IN PLACE, only where absent.

    THE CLASS THIS FIXES. A local model with no repetition floor loops on its
    own text until it burns the whole ``max_tokens`` budget — measured
    2026-09-24 on the chat: one answer, ``stop_reason=length``, ~8k tokens of
    the same text repeated. llama.cpp defaults ``repeat_penalty`` to 1.0 and
    the OpenAI penalties to 0.0 — i.e. OFF — and okuro sent none, so nothing
    caught it. Every okuro path that POSTs ``/v1/chat/completions`` (the agent
    loop, ``invoke_local``, ``stream_chat``) and the gateway's own proxy call
    this, so the floor holds regardless of which one served the turn.

    BOTH FIELDS ARE SENT ON PURPOSE. ``repeat_penalty`` is llama.cpp's native
    field; ``frequency_penalty`` is the OpenAI one — so the guard holds whether
    a llama-server or a vLLM/OpenAI-shaped server is behind the endpoint, and a
    server ignores the field it does not know.

    ONLY WHAT IS ABSENT is filled, so an explicit caller value — including
    disabling with 1.0 / 0.0 — always wins. Structured output is left
    untouched: a JSON body legitimately repeats tokens (keys, delimiters) and a
    penalty there fights the schema.
    """
    if not isinstance(payload, dict):
        return payload
    if payload.get("response_format"):
        return payload
    payload.setdefault("repeat_penalty", DEFAULT_REPEAT_PENALTY)
    payload.setdefault("frequency_penalty", DEFAULT_FREQUENCY_PENALTY)
    return payload


def with_system_merge(payload: dict) -> bool:
    """Fold a ``system`` message into the first user turn, IN PLACE.

    THE CLASS THIS FIXES. Some GGUF chat templates (measured 2026-11-14 on
    mradermacher's Devstral-Small-2-abliterated repack) render ONLY user,
    assistant and tool roles and ``raise_exception`` on a ``system`` role, so
    llama-server answers HTTP 500 ("Only user, assistant and tool roles are
    supported, got system"). Every agent client (Claude Code, Cursor, …) sends
    a system prompt, so such a model is unusable through the gateway. The
    portable workaround every harness uses: prepend the system text to the
    first user message and drop the system role — the model still gets the
    instructions, in a role its template accepts.

    Returns True when it changed the payload (so the caller re-encodes and can
    cache that this bundle needs the merge). No system message, or a template
    that accepts system, → returns False and nothing is touched.

    Several system messages are concatenated in order. With no user turn at
    all, the merged system text BECOMES a user turn, so the instructions are
    not lost.
    """
    if not isinstance(payload, dict):
        return False
    msgs = payload.get("messages")
    if not isinstance(msgs, list):
        return False
    sys_texts: list[str] = []
    for m in msgs:
        if isinstance(m, dict) and m.get("role") == "system":
            c = m.get("content")
            if isinstance(c, str):
                sys_texts.append(c)
            elif isinstance(c, list):
                sys_texts.extend(str(p.get("text", "")) for p in c
                                 if isinstance(p, dict) and p.get("type") == "text")
    if not sys_texts:
        return False
    block = "\n\n".join(t for t in sys_texts if t)
    kept = [m for m in msgs if not (isinstance(m, dict) and m.get("role") == "system")]
    first_user = next((m for m in kept if isinstance(m, dict) and m.get("role") == "user"), None)
    if first_user is None:
        kept.insert(0, {"role": "user", "content": block})
    else:
        c = first_user.get("content")
        if isinstance(c, str):
            first_user["content"] = f"{block}\n\n{c}" if c else block
        elif isinstance(c, list):
            c.insert(0, {"type": "text", "text": f"{block}\n\n"})
        else:
            first_user["content"] = block
    payload["messages"] = kept
    return True


def with_reasoning_off(payload: dict, reasoning: Optional[dict]) -> dict:
    """Turn a thinking model's reasoning OFF by default, IN PLACE.

    THE CLASS THIS FIXES. A reasoning model (Qwen3, …) spends output tokens on a
    chain of thought before the answer; on an open-ended prompt it can spend the
    WHOLE token budget thinking and emit no answer — measured 2026-09-24:
    content 0 chars, reasoning 6,526, finish=length. For a tool-using agent the
    tools ARE the reasoning, so okuro serves local chat with thinking off.

    ``reasoning`` is the model's switch — ``{"kwarg", "off_value"}`` from the
    model row (detected at ingest from the chat template, see
    ``ai_models/ingest.reasoning_control``). ``None`` = not a thinking model, or
    one whose thinking cannot be switched off → nothing to do. The switch rides
    in ``chat_template_kwargs``, which llama.cpp passes to the Jinja template.

    ONLY set when the caller left it unset, so a client that wants thinking back
    sends ``chat_template_kwargs={"enable_thinking": true}`` and wins.
    """
    if not isinstance(payload, dict) or not reasoning:
        return payload
    marker = reasoning.get("marker")
    if marker:
        # MEASURED switch for templates that honour a soft marker (Qwen3's
        # "/no_think"), stamped by inference.visible: appended to the last user
        # turn unless the caller already wrote a marker of its own.
        msgs = payload.get("messages")
        if isinstance(msgs, list):
            last = next((m for m in reversed(msgs) if isinstance(m, dict)
                         and m.get("role") == "user"), None)
            content = last.get("content") if last is not None else None
            if isinstance(content, str):
                if "/think" not in content and marker not in content:
                    last["content"] = f"{content} {marker}"
            elif isinstance(content, list):
                # A picture + text turn (See): the marker rides on the text part.
                texts = [p for p in content if isinstance(p, dict) and p.get("type") == "text"]
                if texts and not any("/think" in str(p.get("text")) or marker in str(p.get("text"))
                                     for p in texts):
                    texts[-1]["text"] = f"{texts[-1].get('text') or ''} {marker}"
        return payload
    kwarg = reasoning.get("kwarg")
    if not kwarg:
        return payload
    kwargs = payload.setdefault("chat_template_kwargs", {})
    if isinstance(kwargs, dict):
        kwargs.setdefault(kwarg, reasoning.get("off_value", False))
    return payload


# A chat answer's ceiling, shared with the agent loop's default (local_agent).
# One number so the whole system agrees on what "an answer" costs.
ANSWER_BUDGET_TOKENS = 2048


def with_answer_budget(payload: dict, reasoning: Optional[dict],
                       *, cap: int = ANSWER_BUDGET_TOKENS) -> dict:
    """Bound the output of an UNCONTROLLABLE thinker, IN PLACE.

    THE CLASS THIS FIXES. :func:`with_reasoning_off` quiets a thinking model
    whose template exposes a switch that WORKS. A model whose switch is
    ineffective — reasoning ``{"controllable": False}`` — cannot be quieted, so
    on an open-ended prompt it spends its whole budget thinking and never emits
    an answer. Left with a large ``max_tokens`` it burns all of it before the
    engine stops, so the caller waits the full budget for nothing. Capping
    ``max_tokens`` forces the engine to STOP and return what it has — the
    request always completes, and a client that saw the ``reasoning`` field on
    ``/v1/models`` can warn that this model may answer thin.

    Applied ONLY for an uncontrollable thinker, and ONLY when the client set no
    ``max_tokens`` or one LARGER than the cap: a client that asked for less
    keeps it; one that asked for more is clamped to a sane answer budget. A
    controllable or plain model is untouched — its output is already bounded by
    the reasoning-off switch, or by not thinking at all.
    """
    if not isinstance(payload, dict) or not reasoning:
        return payload
    if reasoning.get("controllable") is not False:
        return payload
    cur = payload.get("max_tokens")
    if not isinstance(cur, int) or cur > cap:
        payload["max_tokens"] = cap
    return payload


def _apply_reasoning_off(payload: dict, model: str) -> None:
    """Look up ``model``'s reasoning switch from its row and turn thinking off.

    Split out so ``invoke_local`` and ``stream_chat`` share one path. Never
    raises: if the model row cannot be read, the payload is left as-is (served
    with the model's own default) rather than failing the call."""
    try:
        from .local_models import reasoning_for

        with_reasoning_off(payload, reasoning_for(model))
    except Exception:  # noqa: BLE001 — reasoning control is best-effort, never fatal
        pass


def resolve_endpoint(model: str, default: str) -> str:
    """Endpoint to call for ``model``.

    1. A bundle okuro serves (activated, or installed and awaiting its
       first-use activation), ``default`` being okuro's gateway, and the
       gateway healthy → the gateway (it activates on first use, starts the
       engine on demand and tracks the call for idle unload).
    2. Else a live registered engine for ``model`` (the engine runner
       publishes ``model_id → endpoint`` to ``okuro.inference.engine_registry``;
       a dynamically-launched server binds its own port).
    3. Else ``default``.

    The registry and the gateway are optional infrastructure — any failure
    degrades to the next rung.
    """
    if not model:
        return default
    try:
        from okuro.inference.engine_registry import EngineRegistry

        live = EngineRegistry().resolve(model)
    except Exception:
        live = None
    # An okuro BUNDLE goes through okuro's gateway whenever it is up: the
    # gateway activates it on first use, starts the engine on demand and counts
    # the call toward its idle clock — a caller that went straight to the engine
    # port would be invisible to it, and the model could be unloaded under that
    # caller. An installed-but-unactivated bundle has no engine port at all, so
    # the gateway is the ONLY way it is ever reachable.
    try:
        from .local_models import activated_models, installed_models, serves_bundles

        served = {m["id"] for m in activated_models()} | {m["id"] for m in installed_models()}
        if (serves_bundles({"endpoint": default}) and model in served
                and check_http_ok(f"{default.rstrip('/')}/health").get("healthy")):
            return default
    except Exception:
        pass
    return live or default


# ---------------------------------------------------------------------------
# WAITING IS NOT GENERATING. A call to okuro's gateway may first wait for its
# model's GPU grant — patient, bounded by the broker's deadline (up to
# broker.PATIENCE_CAP_S behind a render) — and only then generate. One socket
# timeout for both cut legitimate waits (Make's translator: 180 s, measured
# 2026-11-15) or, raised to cover the wait, would let a hung generation run
# half an hour. So a call is two phases: POST /okuro/ready streams a keep-alive
# line while the gateway waits (silence = a hung gateway) and ends with ready /
# failed; the request itself then carries X-Okuro-Ready: 1 and its caller's
# own timeout bounds the generation alone. An endpoint that is not an okuro
# gateway (a raw engine port) answers phase 1 404: one phase, as before.
# ---------------------------------------------------------------------------
READY_PATH = "/okuro/ready"
READY_HEADER = "X-Okuro-Ready"
#: Phase 1 with no line for this long = a hung gateway (it writes one every
#: gateway.READY_KEEPALIVE_S while it waits).
READY_SILENCE_S = 60.0
#: Times a request goes back to phase 1 when its engine was unloaded between
#: the phases (409 not_ready).
READY_ROUNDS = 3
#: ``off`` = no phase 1 (the test sandbox: a test must never ask a live gateway).
READY_ENV = "OKURO_GATEWAY_READY"
_LOOPBACK = ("127.0.0.1", "localhost", "::1", "[::1]")
_NOT_GATEWAY: dict = {}
_NOT_GATEWAY_S = 300.0
#: A caller's OWN limit on phase 1 (:func:`wait_at_most`), None = the broker's.
_WAIT_LIMIT: contextvars.ContextVar[Optional[float]] = contextvars.ContextVar(
    "okuro_gateway_wait_limit", default=None)


@contextlib.contextmanager
def wait_at_most(seconds: float) -> Iterator[None]:
    """The ROOT of a call chain may choose to wait less for a GPU grant than
    the broker would (a quick guess that is worth nothing later — Make's kind
    guess at submit): phase 1 then gives up after ``seconds`` and hangs up,
    which gives its queue place back. No hop below the root ever shortens a
    wait; only the caller that knows its job's scale does."""
    token = _WAIT_LIMIT.set(max(0.0, float(seconds)))
    try:
        yield
    finally:
        _WAIT_LIMIT.reset(token)


def ready_max_s() -> float:
    """The outer bound of phase 1 on the client: two patient GPU waits (a
    first-use activation, then the start) and their loads. The real bound is
    the broker's deadline; this only stops a gateway that keeps writing."""
    try:
        from okuro.inference.broker import PATIENCE_CAP_S

        cap = float(PATIENCE_CAP_S)
    except Exception:  # noqa: BLE001 — the inference package is optional
        cap = 1800.0
    return 2 * cap + 1800.0


def _gateway_candidate(endpoint: str) -> bool:
    if os.environ.get(READY_ENV, "").strip().lower() in ("0", "off", "false", "no"):
        return False
    try:
        host = (urllib.parse.urlsplit(endpoint).hostname or "").lower()
    except ValueError:
        return False
    if host not in _LOOPBACK:            # the gateway binds loopback only
        return False
    return _NOT_GATEWAY.get(endpoint.rstrip("/"), 0.0) <= time.monotonic()


class ReadyReader:
    """Phase 1's NDJSON lines, one at a time -> its final line (``state``
    ready | failed). ``feed`` returns the final dict, ``NOT_GATEWAY`` when the
    first line is not the protocol, else None (a keep-alive). Shared by every
    client: urllib here, httpx in the Studio reader and the agent loop."""

    NOT_GATEWAY = object()

    def __init__(self, deadline: Optional[float] = None):
        self.deadline = time.monotonic() + ready_max_s() if deadline is None else deadline
        self.seen = False

    def feed(self, raw):
        line = (raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)).strip()
        if not line:
            return None
        try:
            obj = json.loads(line)
        except ValueError:
            obj = None
        if not isinstance(obj, dict) or "state" not in obj:
            return None if self.seen else self.NOT_GATEWAY
        self.seen = True
        if obj["state"] in ("ready", "failed"):
            return obj
        if time.monotonic() > self.deadline:
            return _ready_failed(f"waited {obj.get('waited_s')} s for the GPU grant — past "
                                 f"the client's outer bound {ready_max_s():.0f} s")
        return None

    def end(self) -> Optional[dict]:
        """The stream ended without a final line."""
        return _ready_failed("the gateway ended the wait without an answer") if self.seen else None


def read_ready(lines, *, deadline: Optional[float] = None) -> Optional[dict]:
    """Phase 1's NDJSON lines -> its final line, or None (not an okuro gateway)."""
    r = ReadyReader(deadline)
    for raw in lines:
        got = r.feed(raw)
        if got is ReadyReader.NOT_GATEWAY:
            return None
        if got is not None:
            return got
    return r.end()


def _ready_failed(message: str, status: int = 504) -> dict:
    return {"state": "failed", "status": status,
            "error": {"message": message, "type": "timeout_error", "kind": "ready_silent"}}


def wait_ready(endpoint: str, model: Optional[str], *, headers: Optional[dict] = None,
               silence_s: Optional[float] = None, decide: bool = False) -> Optional[dict]:
    """PHASE 1 at okuro's gateway: wait for ``model``'s GPU grant (activation
    and start included) and return the final line — ``{"state": "ready"}`` or
    ``{"state": "failed", "status", "error"}`` (the error a one-phase request
    would get). None = not an okuro gateway / unreachable: the caller makes
    the plain one-phase call (which reports its own error). ``decide`` — the
    decision model ``model`` names (None = the default one), as /v1/decide
    picks it. A caller limit (:func:`wait_at_most`) ends the wait early."""
    base = endpoint.rstrip("/")
    silence_s = READY_SILENCE_S if silence_s is None else silence_s
    if (not model and not decide) or not _gateway_candidate(base):
        return None
    limit = _WAIT_LIMIT.get()
    if limit is not None:
        silence_s = min(silence_s, max(1.0, limit))
    body = {"model": model, **({"decide": True} if decide else {})}
    req = urllib.request.Request(
        base + READY_PATH, data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/x-ndjson",
                 **purpose_headers(), **(headers or {})})
    try:
        resp = _urlopen(req, timeout=silence_s)
    except urllib.error.HTTPError as e:
        if e.code in (404, 405, 501):
            _NOT_GATEWAY[base] = time.monotonic() + _NOT_GATEWAY_S
            return None
        try:
            body = json.loads(e.read() or b"{}")
        except Exception:  # noqa: BLE001
            body = {}
        return {"state": "failed", "status": e.code,
                "error": body.get("error") if isinstance(body.get("error"), dict)
                else {"message": str(e)}}
    except (TimeoutError, urllib.error.URLError) as e:
        if isinstance(e, TimeoutError) or isinstance(getattr(e, "reason", None), TimeoutError):
            return _ready_failed(f"the gateway did not answer the wait in {silence_s:.0f} s")
        return None      # refused / unreachable: the plain call says why
    except Exception:  # noqa: BLE001
        return None
    try:
        with resp:
            if "ndjson" not in str(resp.headers.get("Content-Type", "")):
                _NOT_GATEWAY[base] = time.monotonic() + _NOT_GATEWAY_S
                return None
            got = read_ready(resp, deadline=None if limit is None
                             else time.monotonic() + limit)
    except TimeoutError:
        if limit is not None:
            return _ready_failed(f"no GPU grant for {model} within the caller's own "
                                 f"{limit:.0f} s", status=503)
        return _ready_failed(f"the gateway went silent for {silence_s:.0f} s while waiting for "
                             f"the GPU grant of {model}")
    except Exception as exc:  # noqa: BLE001 — a broken stream: the plain call tries
        return _ready_failed(f"the wait for the GPU grant of {model} broke: "
                             f"{type(exc).__name__}: {exc}", status=502)
    if got is None:
        _NOT_GATEWAY[base] = time.monotonic() + _NOT_GATEWAY_S
    return got


def ready_error(ready: dict) -> str:
    """A failed phase 1 in the words a failed request uses."""
    err = ready.get("error") or {}
    msg = err.get("message") if isinstance(err, dict) else str(err)
    return f"HTTP {ready.get('status') or 503}: {msg or 'the GPU grant failed'}"


#: The gateway's 503 kinds that mean "the GPU is busy with other work" — its
#: own wire (inference/gateway.py _start_failed_error): ``overloaded_error``
#: with no kind, ``no_room`` or ``skipped`` (P5: user programs on the GPU). A
#: start that failed says start_failed | backing_off | on_cold_media instead.
BUSY_503_KINDS = (None, "no_room", "skipped")


def gateway_busy(result: dict) -> bool:
    """A failed local call whose gateway was BUSY, not down — the one reading
    of it (lead ruling B, PEOPLE-PORT W2b; callers: peer.extract.extract_v2).

    BUSY: a 409 of ``kind: not_ready`` (the model's engine was taken again
    between its GPU grant and the request, and :func:`invoke_local` asked
    again :data:`READY_ROUNDS` times; measured: six parallel calls,
    2026-11-19), or a 503 of :data:`BUSY_503_KINDS`. Ask again in a few
    minutes. NOT busy: any other 409 (``/okuro/warm`` answers 409
    ``not_activated`` / ``on_cold_media``; delta review 3 n1), a start that
    failed (a parked model among them), a hung (504) or broken (502) wait,
    an unreachable gateway."""
    if not isinstance(result, dict) or result.get("success"):
        return False
    status, kind = result.get("status"), result.get("error_kind")
    return (status == 409 and kind == "not_ready") or (status == 503 and kind in BUSY_503_KINDS)


def invoke_local(
    endpoint: str,
    model: str,
    prompt: str,
    system_prompt: str | None = None,
    timeout: int = 120,
    temperature: float = 0.7,
    response_format: str = "text",
    json_schema: dict | None = None,
    tools: list | None = None,
    stop: list | None = None,
    sampling: dict | None = None,
    images: list[str] | None = None,
) -> dict:
    """Invoke a local model via OpenAI-compatible HTTP API.

    Args:
        endpoint: Base URL (e.g. http://127.0.0.1:13207)
        model: Model name or alias
        prompt: Prompt text
        system_prompt: Optional system prompt
        timeout: Timeout in seconds
        temperature: Sampling temperature (was hardcoded 0.7)
        response_format: "text" | "json_object" | "json_schema". Enables
            server-side constrained decoding so JSON-parsing call sites get
            guaranteed-parseable output instead of prompt-coaxed text.
        json_schema: OpenAI json_schema payload, honored when
            response_format == "json_schema".
        tools: OpenAI tool specs for function-calling. None = no tools.
        stop: Stop sequences (e.g. a model's EOS token from its prompting
            block). None/empty = server default.
        sampling: Extra sampling params — top_p, top_k, min_p (the
            model-conditioned optimizer's tuned values) and repeat_penalty,
            frequency_penalty, presence_penalty, max_tokens, seed (a Recipe's
            settings, okuro-produce levers). An explicit penalty wins over the
            anti-repetition floor. Unknown keys ignored.
        images: Validated absolute image paths (see okuro.bridge.vision). When
            given, the user message becomes an OpenAI multimodal content array
            instead of a plain string. The SERVED model must be a VLM — a text
            model will either reject the parts or ignore them and answer
            confidently about nothing, which is why routing never sends the
            "vision" capability here.

    Returns:
        Result dict with success, output, duration, error, tool_calls, and
        (when a JSON response_format was requested and parseable) parsed. A
        failed HTTP call also carries the gateway's ``status`` and
        ``error_kind`` (:func:`gateway_busy` reads them).
    """
    start_time = time.time()

    try:
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        if images:
            from .vision import to_content_parts

            messages.append({"role": "user", "content": to_content_parts(prompt, images)})
        else:
            messages.append({"role": "user", "content": prompt})

        payload: dict = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
        }
        if stop:
            payload["stop"] = stop
        if sampling:
            for k in SAMPLING_KEYS:
                if sampling.get(k) is not None:
                    payload[k] = sampling[k]
        if response_format == "json_object":
            payload["response_format"] = {"type": "json_object"}
        elif response_format == "json_schema" and json_schema:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": json_schema,
            }
        if tools:
            payload["tools"] = tools
        with_anti_repetition(payload)
        # Thinking OFF by default, sourced from the model's own row. The gateway
        # proxy does this too, but resolve_endpoint can hand back a RAW engine
        # port (rung 2, gateway down) that the proxy never sees — so a thinking
        # model would serve uncontrolled here. setdefault means a caller that
        # already set chat_template_kwargs wins; a no-op when it went through
        # the gateway (already set) or the model is not a thinker (None).
        _apply_reasoning_off(payload, model)

        # Phase 1 (okuro's gateway only): wait for the GPU grant, patient and
        # kept alive; then the request, whose ``timeout`` bounds generation only.
        result = None
        for _round in range(READY_ROUNDS):
            ready = wait_ready(endpoint, model)
            if ready is not None and ready.get("state") != "ready":
                result = {"error": ready_error(ready), "status": ready.get("status"),
                          "error_kind": (ready.get("error") or {}).get("kind")}
                break
            result = _api_post(
                f"{endpoint}/v1/chat/completions",
                payload,
                timeout=timeout,
                **({"headers": {READY_HEADER: "1"}} if ready is not None else {}),
            )
            if ready is None or result.get("error_kind") != "not_ready":
                break

        if "error" in result:
            return {
                "success": False,
                "output": "",
                "duration": round(time.time() - start_time, 2),
                "error": f"Completion failed: {result['error']}",
                "tool_calls": [],
                "status": result.get("status"),
                "error_kind": result.get("error_kind"),
            }

        output = ""
        tool_calls: list = []
        finish = None
        choices = result.get("choices", [])
        if choices:
            message = choices[0].get("message", {}) or {}
            output = message.get("content", "") or ""
            tool_calls = message.get("tool_calls", []) or []
            finish = choices[0].get("finish_reason")

        out: dict = {
            "success": True,
            "output": output,
            "duration": round(time.time() - start_time, 2),
            "error": None,
            "tool_calls": tool_calls,
            # "length" = the answer was cut at the token limit (a caller that
            # needs a whole answer can tell a runaway from an answer)
            "finish_reason": finish,
        }
        # Token usage from the OpenAI-compatible body; null fields when the
        # engine reports none (never 0 — see okuro.bridge.tracker).
        from .tracker import usage_from_openai

        out["usage"] = usage_from_openai(result)

        # Surface parsed JSON when a JSON format was requested and the body
        # is parseable — callers can use result["parsed"] instead of
        # re-parsing result["output"]. Never raises on malformed output.
        if response_format in ("json_object", "json_schema") and output:
            try:
                out["parsed"] = json.loads(output)
            except (ValueError, TypeError):
                out["parsed"] = None

        return out

    except Exception as e:
        return {
            "success": False,
            "output": "",
            "duration": round(time.time() - start_time, 2),
            "error": str(e),
            "tool_calls": [],
        }


# ---------------------------------------------------------------------------
# What this adapter can honour (okuro.bridge.params) — exactly what
# invoke_local puts on the request above. The contract test
# (tests/bridge/test_route_params.py) checks every verdict against the payload.
# ---------------------------------------------------------------------------

def _fixed(verdict: tuple[str, str]):
    """A verdict that does not depend on the request."""
    return lambda pid, cfg, asked: verdict


def _local_response_format(pid: str, cfg: dict, asked: dict):
    v = asked.get("response_format")
    if v == "json_object" or (v == "json_schema" and asked.get("json_schema")):
        return applied()
    if v == "json_schema":
        return dropped("the local HTTP API needs json_schema= with response_format="
                       "'json_schema'")
    return dropped(f"the local HTTP API takes response_format 'json_object' or "
                   f"'json_schema', not {v!r}")


def _local_json_schema(pid: str, cfg: dict, asked: dict):
    if asked.get("response_format") == "json_schema" and asked.get("json_schema"):
        return applied()
    return dropped("the local HTTP API applies a non-empty json_schema only with "
                   "response_format='json_schema'")


def _local_allowed_tools(pid: str, cfg: dict, asked: dict):
    if not asked.get("allowed_tools"):
        return inherent("a local model call has no built-in tools")
    return dropped("a local model call has no built-in tools to grant "
                   f"({', '.join(map(str, asked['allowed_tools']))})")


def _local_images(pid: str, cfg: dict, asked: dict):
    return applied() if cfg.get("vision") else dropped(
        f"provider {pid!r} declares no image input (no vision block)")


PARAM_SUPPORT = {
    "system_prompt": _fixed(applied()),
    "temperature": _fixed(applied()),
    "response_format": _local_response_format,
    "json_schema": _local_json_schema,
    "tools": _fixed(applied()),
    "allowed_tools": _local_allowed_tools,
    "tool": _fixed(inherent("a local model call loads no agent context")),
    "isolated": _fixed(inherent("a local model call loads no MCP servers")),
    "read_only_tools": _fixed(dropped("a local model call runs no tools, so a read-only "
                                      "agent could not read anything")),
    "images": _local_images,
    "condition": _fixed(applied()),
    "thinking_tokens": _fixed(dropped("a local model call takes no thinking budget "
                                      "(okuro switches reasoning off on local calls)")),
}


def check_health(endpoint: str) -> dict:
    """Check local inference daemon health."""
    try:
        req = urllib.request.Request(f"{endpoint}/health", method="GET")
        with _urlopen(req, timeout=2) as resp:
            data = json.loads(resp.read())
            return {"healthy": True, "data": data}
    except Exception as e:
        return {"healthy": False, "error": str(e)}


def check_http_ok(url: str, timeout: int = 2) -> dict:
    """Poll an engine readiness URL: healthy iff it answers HTTP 2xx.

    Different engines expose readiness differently — vLLM/llama-server have
    ``/health``, llama-cpp-python only answers ``/v1/models`` once the model
    is loaded. The engine runner composes ``endpoint + health_path`` and calls
    this, so one probe covers every engine.

    ``status`` is the HTTP code whenever the server answered at all (a
    llama-server still loading its weights answers 503) — it tells "process
    up, still loading" apart from "nothing listening yet".
    """
    try:
        req = urllib.request.Request(url, method="GET")
        with _urlopen(req, timeout=timeout) as resp:
            return {"healthy": 200 <= resp.status < 300, "status": resp.status}
    except urllib.error.HTTPError as e:
        return {"healthy": False, "status": e.code, "error": str(e)}
    except Exception as e:
        return {"healthy": False, "error": str(e)}


def _listed_model_ids(body) -> list[str]:
    """Every name an OpenAI-style ``/v1/models`` answer lists: ``data[].id``
    (llama-server ``--alias``, vLLM ``--served-model-name``, llama-cpp-python
    ``--model_alias``), llama-server's ``data[].aliases`` and its
    ``models[].name`` / ``models[].model``."""
    if not isinstance(body, dict):
        return []
    names: list = []
    for row in body.get("data") or []:
        if isinstance(row, dict):
            names.append(row.get("id"))
            names.extend(row.get("aliases") or [])
    for row in body.get("models") or []:
        if isinstance(row, dict):
            names += [row.get("name"), row.get("model")]
    return sorted({str(n) for n in names if n})


def check_serves(endpoint: str, model_id: str, timeout: int = 2) -> dict:
    """Does the server answering at ``endpoint`` serve ``model_id``?

    A healthy port is not proof of WHICH model answered: two engine starts
    can pick the same port, the second cannot bind and dies, and its
    readiness poll is answered by the first one's model (measured
    2026-11-05, :13300). This asks ``{endpoint}/v1/models``.

    ``serves`` is True or False when the server listed its models (False also
    when its answer is no model list at all), and None when it could not be
    asked (nothing answered, an HTTP error) — the caller decides whether to
    ask again. ``served`` names what it listed.
    """
    try:
        req = urllib.request.Request(f"{endpoint.rstrip('/')}/v1/models", method="GET")
        with _urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        return {"serves": None, "served": [], "status": e.code, "error": str(e)}
    except Exception as e:
        return {"serves": None, "served": [], "error": str(e)}
    try:
        served = _listed_model_ids(json.loads(raw))
    except ValueError:
        served = []
    return {"serves": model_id in served, "served": served}


def stream_chat(
    endpoint: str,
    model: str,
    messages: list,
    *,
    temperature: float = 0.7,
    timeout: int = 300,
):
    """Stream an OpenAI-compatible chat completion, yielding content deltas.

    POSTs ``stream: true`` to ``/v1/chat/completions`` and parses the SSE
    ``data:`` frames, yielding each ``choices[0].delta.content`` token as it
    arrives. ``messages`` is the full conversation ([{role, content}, ...]) so
    the caller gets multi-turn chat. Raises on connection/HTTP failure; the
    caller decides how to surface a mid-stream error.
    """
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "stream": True,
    }
    with_anti_repetition(payload)
    # Thinking OFF by default on the direct-engine path too (see invoke_local).
    _apply_reasoning_off(payload, model)
    # phase 1 at okuro's gateway (see wait_ready): ``timeout`` then bounds the
    # silence between tokens only, never the wait for the GPU
    ready = None
    for _round in range(READY_ROUNDS):
        ready = wait_ready(endpoint, model)
        if ready is not None and ready.get("state") != "ready":
            raise RuntimeError(ready_error(ready))
        req = urllib.request.Request(
            f"{endpoint}/v1/chat/completions",
            data=json.dumps(payload).encode(),
            method="POST",
            headers={"Content-Type": "application/json", "Accept": "text/event-stream",
                     **purpose_headers(),   # why okuro asks (the block's asking_for)
                     **({READY_HEADER: "1"} if ready is not None else {})},
        )
        try:
            resp = _urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            if ready is not None and e.code == 409 and _round + 1 < READY_ROUNDS:
                continue                 # unloaded between the phases: wait again
            raise
        break
    with resp as body:
        for raw in body:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                return
            try:
                obj = json.loads(data)
            except ValueError:
                continue
            delta = (obj.get("choices") or [{}])[0].get("delta", {}).get("content")
            if delta:
                yield delta


def _api_post(url: str, data: dict, timeout: int = 30, headers: Optional[dict] = None) -> dict:
    """POST JSON to URL, return parsed response. Says why okuro asks
    (:func:`purpose_headers`: the block's :func:`asking_for`). An HTTP error
    is ``{"error", "status", "error_kind"}`` (``error_kind``: the gateway's
    ``error.kind`` — not_ready, start_failed, …)."""
    body = json.dumps(data).encode()
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", **purpose_headers(), **(headers or {})},
    )
    try:
        with _urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        try:
            error_body = json.loads(e.read())
            err = error_body.get("error") if isinstance(error_body, dict) else None
            return {"error": error_body.get("detail", str(e)), "status": e.code,
                    "error_kind": err.get("kind") if isinstance(err, dict) else None}
        except Exception:
            return {"error": str(e), "status": e.code}
    except Exception as e:
        return {"error": str(e)}
