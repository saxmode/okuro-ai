# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The bridge capability `local-only` — a call that can NEVER reach a
#          cloud model. A code constant: no config (inference.providers,
#          routing, prefer_local, fallback_local, ports) and no env var widens
#          it (a proxy env var included: its requests bypass every proxy). It
#          runs on okuro's own loopback gateway, on an activated bundle, or it
#          is refused with a code — never rerouted, retried or downgraded.
# index:
#   LOCAL_ONLY (the name callers pass) / LOCAL_ONLY_CAPABILITIES / def is_local_only
#   no proxy: def direct / def urlopen / def sent_direct (wraps bridge.invoke)
#   refusal codes (result["local_only_reason"])
#   class LocalOnlyRefused (raised by providers.resolve_provider)
#   def route_refusal    (the route, before anything is sent)
#   def endpoint_refusal (the endpoint the call will really use, asked)
#   def busy_refusal     (a gateway that answered busy)
#   def refused          (the refusal result dict)
# AGENT_HEADER_END -->
"""``local-only``: a capability that stays on this computer or does not run.

WHY (plan 42004a51, critique 23f1947c B1, measured 2026-11-23 on a67425447).
``provider="local"`` does not prove a call stays here: an ``inference.providers``
block in config.yaml replaces the shipped map whole, so ``local`` can name any
endpoint and any model (a probe gave ``('local', 'gpt-oss:120b-cloud')`` at
127.0.0.1:11434 — an Ollama cloud model). Loopback is not proof either: a local
proxy forwards to the cloud. And a capability ROUTED to local has four cloud
exits in the bridge: the runtime fallback when the gateway is not detected, the
prefer_local retry, the fallback_local retry and the reroute for a required
parameter.

So the guard asks the facts, not the names. A ``local-only`` call runs only when
ALL of these hold, checked where every route of every call passes
(``bridge.invoke``, beside the isolation guard) and again on the endpoint the
call will really use:

- the provider is ``local`` and of type ``local-http``;
- its endpoint is on loopback AND is okuro's own gateway (``serves_bundles``);
- the gateway is switched on (``OKURO_LOCAL_GATEWAY``) and answers, listing the
  model as an ``okuro-local`` bundle that is activated — a foreign server on
  the gateway's port (one ``ports.local_gateway`` or
  ``OKURO_LOCAL_GATEWAY_PORT`` pointed at) does not list it so;
- the model is an ACTIVATED bundle in okuro's own bundle store.

Every request of a local-only call bypasses proxies (:func:`sent_direct` around
``bridge.invoke``): an ``http_proxy`` env var would otherwise carry a request
for 127.0.0.1, prompt included, while every check above passed on the URL.

Anything else is refused before a word is sent: ``success: False``,
``local_only_refused: True``, ``local_only_reason: <code>``. A gateway that
answers busy (no room on the GPU now) is refused the same way — the caller
decides when to ask again. A failed local call comes back failed. Nothing
falls back, and nothing is written to fallbacks.jsonl.

The GPU lease is the gateway's: it takes it through the broker for every
engine it starts (inference/gateway.py), so this guard needs none of its own.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import inspect
import json
import urllib.request
from typing import Iterator, Optional

#: The capability a caller passes: ``invoke(capability=LOCAL_ONLY)``. Import it
#: rather than typing the string — a typo ("local_only", "Local-Only") is not
#: refused, it is ordinary routing to the default provider.
LOCAL_ONLY = "local-only"
#: The capabilities that never leave this computer. A code constant on
#: purpose: config.yaml cannot add a route, a fallback or a preference to them
#: (config.get_prefer_local / get_fallback_local leave them out).
LOCAL_ONLY_CAPABILITIES = frozenset({LOCAL_ONLY})

LOCAL = "local"
#: what okuro's gateway names as the owner of every model it serves (/v1/models)
GATEWAY_OWNER = "okuro-local"

# --- why a local-only call was refused (result["local_only_reason"]) ---------------------
NAMED_PROVIDER = "named_provider"        # the caller named a provider other than local
NO_LOCAL_PROVIDER = "no_local_provider"  # no `local` provider is configured
NOT_LOCAL_HTTP = "not_local_http"        # `local` is configured as something else (a CLI)
NOT_LOOPBACK = "not_loopback"            # its endpoint is another computer
NOT_OKURO_GATEWAY = "not_okuro_gateway"  # a server here that is not okuro's gateway
GATEWAY_OFF = "gateway_off"              # OKURO_LOCAL_GATEWAY=0, or no inference package
GATEWAY_DOWN = "gateway_down"            # the gateway did not answer
NO_ACTIVATED_MODEL = "no_activated_model"    # no activated bundle serves the tier
MODEL_NOT_ACTIVATED = "model_not_activated"  # the model is not an activated bundle
CANNOT_HONOUR = "cannot_honour"          # a required parameter the local route drops
GPU_BUSY = "gpu_busy"                    # the gateway answered busy: ask again later

#: how long the gateway may take to list its models (loopback, a cached scan)
_LIST_TIMEOUT_S = 3


class LocalOnlyRefused(RuntimeError):
    """A ``local-only`` call that cannot run here; ``code`` says why."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def is_local_only(capability: Optional[str]) -> bool:
    return capability in LOCAL_ONLY_CAPABILITIES


# --- no proxy: a request goes where its URL says -----------------------------------------
#: urllib's default opener sends a request for 127.0.0.1 through ``http_proxy`` /
#: ``HTTP_PROXY`` when one is set — there is no localhost bypass unless ``no_proxy``
#: names it (measured, Python 3.12.12; review e6f692e9 m1). "The endpoint is
#: loopback" then says nothing about where the prompt goes. This opener has no
#: proxy at all: every request of a local-only call is opened by it.
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_DIRECT: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "okuro_local_only_direct", default=False)


@contextlib.contextmanager
def direct() -> Iterator[None]:
    """Inside the block, every request sent through :func:`urlopen` goes
    straight to its host — never through a proxy env var."""
    token = _DIRECT.set(True)
    try:
        yield
    finally:
        _DIRECT.reset(token)


def urlopen(req, timeout):
    """``urllib.request.urlopen`` — but straight to the host inside
    :func:`direct`, and for EVERY loopback URL outside it (owner decision
    2026-11-28, todo 953eaead: prefer_local, fallback_local and plain local
    calls too — okuro.net.loopback). The bridge's requests to a local endpoint
    (``bridge.local``, config's local probe) are sent through here."""
    if _DIRECT.get():
        return _DIRECT_OPENER.open(req, timeout=timeout)
    from okuro.net.loopback import urlopen as loopback_urlopen

    return loopback_urlopen(req, timeout)


def sent_direct(fn):
    """``fn`` (``bridge.invoke.invoke``) runs inside :func:`direct` when its
    ``capability`` is local-only: every request of that call — the detection
    probe, /health, /v1/models, the phase-1 wait and the completion POST —
    bypasses any proxy. Every other call is untouched."""
    sig = inspect.signature(fn)

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            capability = sig.bind_partial(*args, **kwargs).arguments.get("capability")
        except TypeError:        # a bad call: fn itself says why
            capability = None
        if is_local_only(capability):
            with direct():
                return fn(*args, **kwargs)
        return fn(*args, **kwargs)

    return wrapper


def _activated_ids() -> Optional[set]:
    try:
        from .local_models import activated_models

        return {m["id"] for m in activated_models()}
    except Exception:  # noqa: BLE001 — an unreadable store proves nothing: refuse
        return None


def _gateway_enabled() -> bool:
    try:
        from okuro.inference.gateway import gateway_enabled
    except Exception:  # noqa: BLE001 — no inference package: no gateway
        return False
    return gateway_enabled()


def route_refusal(provider_id: Optional[str], provider_config: Optional[dict],
                  model_name: Optional[str]) -> Optional[tuple[str, str]]:
    """``(code, why)`` when this route may NOT take a local-only call, else None.

    Static facts only — nothing is sent. :func:`endpoint_refusal` asks the
    endpoint itself once the bridge has resolved it."""
    from okuro.extensions.isolation import is_loopback

    from .config import LOCAL_FALLBACK_ENDPOINT
    from .local_models import serves_bundles

    if provider_id != LOCAL:
        return NAMED_PROVIDER, (f"{provider_id!r} is not okuro's local gateway; a local-only "
                                f"call runs on provider 'local' or not at all")
    cfg = provider_config or {}
    if not cfg:
        return NO_LOCAL_PROVIDER, "no 'local' provider is configured"
    if cfg.get("type", "cli") != "local-http":
        return NOT_LOCAL_HTTP, (f"provider 'local' is configured as type "
                                f"{cfg.get('type', 'cli')!r}, not an HTTP model server here")
    endpoint = cfg.get("endpoint", LOCAL_FALLBACK_ENDPOINT)
    if not is_loopback(endpoint):
        return NOT_LOOPBACK, f"provider 'local' points at {endpoint or 'no address'}, not this computer"
    if not serves_bundles(cfg):
        return NOT_OKURO_GATEWAY, (f"provider 'local' points at {endpoint}, which is not okuro's "
                                   f"gateway — a server there may forward to the cloud")
    if not _gateway_enabled():
        return GATEWAY_OFF, "okuro's local gateway is switched off (OKURO_LOCAL_GATEWAY=0)"
    if not model_name:
        return NO_ACTIVATED_MODEL, ("no activated local model serves this tier — "
                                    "`okuro models activate <bundle>`")
    activated = _activated_ids()
    if activated is None or model_name not in activated:
        return MODEL_NOT_ACTIVATED, (f"{model_name!r} is not an activated okuro bundle; a "
                                     f"local-only call runs on activated bundles only")
    return None


def _gateway_models(endpoint: str) -> Optional[list]:
    """The rows ``{endpoint}/v1/models`` lists, or None when nothing answered."""
    req = urllib.request.Request(f"{endpoint.rstrip('/')}/v1/models", method="GET")
    try:   # the identity probe never goes through a proxy, inside direct() or not
        with _DIRECT_OPENER.open(req, timeout=_LIST_TIMEOUT_S) as resp:
            body = json.loads(resp.read())
    except Exception:  # noqa: BLE001 — refused, unreachable, HTTP error, not JSON
        return None
    rows = body.get("data") if isinstance(body, dict) else None
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def endpoint_refusal(endpoint: Optional[str], model_name: str) -> Optional[tuple[str, str]]:
    """``(code, why)`` when the endpoint the call will REALLY use (after
    ``bridge.local.resolve_endpoint``) may not take it, else None. Asks it:
    the gateway must answer and list ``model_name`` as its own activated
    bundle."""
    from okuro.extensions.isolation import is_loopback

    from .local_models import serves_bundles

    if not is_loopback(endpoint):
        return NOT_LOOPBACK, f"the call would go to {endpoint or 'no address'}, not this computer"
    if not serves_bundles({"endpoint": endpoint}):
        # resolve_endpoint leaves the gateway only when it did not answer /health
        return GATEWAY_DOWN, (f"okuro's local gateway did not answer, and the call would go to "
                              f"{endpoint} around it")
    rows = _gateway_models(endpoint)
    if rows is None:
        return GATEWAY_DOWN, f"okuro's local gateway at {endpoint} did not answer"
    row = next((r for r in rows if r.get("id") == model_name), None)
    if row is None or row.get("owned_by") != GATEWAY_OWNER:
        return NOT_OKURO_GATEWAY, (f"the server at {endpoint} does not list {model_name!r} as an "
                                   f"okuro bundle — it is not okuro's gateway")
    if row.get("activated") is not True:
        return MODEL_NOT_ACTIVATED, f"okuro's gateway does not list {model_name!r} as activated"
    return None


def busy_refusal(result: dict) -> Optional[tuple[str, str]]:
    """``(GPU_BUSY, why)`` when the gateway answered busy, not down."""
    from .local import gateway_busy

    if gateway_busy(result):
        return GPU_BUSY, (f"okuro's local gateway is busy ({result.get('error') or 'no room'}); "
                          f"ask again later")
    return None


def refused(code: str, why: str, *, provider: Optional[str], model: Optional[str],
            **extra) -> dict:
    """The result of a refused local-only call: nothing ran on any other route."""
    return {
        "success": False, "output": "", "duration": 0.0,
        "error": f"local-only call refused ({code}): {why}",
        "provider": provider or "", "model": model or "",
        "local_only_refused": True, "local_only_reason": code,
        **extra,
    }


__all__ = ["CANNOT_HONOUR", "GATEWAY_DOWN", "GATEWAY_OFF", "GATEWAY_OWNER", "GPU_BUSY",
           "LOCAL_ONLY", "LOCAL_ONLY_CAPABILITIES", "LocalOnlyRefused", "MODEL_NOT_ACTIVATED",
           "NAMED_PROVIDER", "NOT_LOCAL_HTTP", "NOT_LOOPBACK", "NOT_OKURO_GATEWAY",
           "NO_ACTIVATED_MODEL", "NO_LOCAL_PROVIDER", "busy_refusal", "direct",
           "endpoint_refusal", "is_local_only", "refused", "route_refusal", "sent_direct",
           "urlopen"]
