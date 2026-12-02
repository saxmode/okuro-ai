# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The bridge's `local` provider models — the ACTIVATED bundles, and
#          beside them the INSTALLED ones that are not activated yet (usable,
#          at the cost of a first-use activation). Maps the bridge tiers
#          (fast / standard / quality / long-ctx) onto the activated ones only
#          — an explicit config mapping wins when it names an activated bundle,
#          otherwise the Write rule (ai_models.write_choice, measured data).
# index:
#   def activated_models / installed_models / local_models / invalidate
#   def tier_map (the Write rule's picks as bridge aliases)
#   def serves_bundles
# AGENT_HEADER_END -->
"""Local provider models, derived from what okuro has on disk and has run.

Until 2026-09-22 the ``local`` provider named four static tm-inference aliases
(``qwen2-5-coder-7b`` …) that matched no bundle and pointed at a port nothing
listened on. Now its model list is DATA: every bundle whose
``qualification.activated`` is true, served through the loopback gateway
(``okuro.inference.gateway``), which starts the engine on demand.

Two states, both offerable:

- **activated** — okuro has run this bundle here and it answered (chat, speed,
  tools). It is routable, it carries a measured serving context and VRAM, and
  it is what the tiers map onto.
- **installed** — the weights are on disk and a text engine can serve them,
  but nothing has proved it yet. A picker may offer it; the first request for
  it pays an activation (one GPU load through the lease queue) before the
  answer. Never a tier target: routing must not silently pick an unproven
  model.

Tier map (no config needed), over the ACTIVATED text models only, by the
Write rule (``okuro.ai_models.write_choice``, measured data):

- ``fast``      — Local Quick: the fastest engine of >= 7B on one card
- ``standard``  — Auto's text pick: the strongest engine on one card
- ``quality``   — the strongest engine on one card
- ``long-ctx``  — the largest serving context on one card
(A two-card engine never fills an alias; Local Best in the picker reaches it.)

``inference.providers.local.models`` in ``config.yaml`` still wins for a tier
when the name it gives is an activated bundle id. A name that is not (a stale
alias, a model since removed, an installed-but-unactivated bundle) is ignored
rather than routed into a 404 or into an unproven model.
"""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from typing import Optional

TIERS = ("fast", "standard", "quality", "long-ctx")
#: Capabilities a chat client may be offered. A ``decide`` bundle is served by
#: the same engine but answers one letter: it is listed only to callers that
#: ask for decision models (the gateway's /v1/decide, :func:`decision_models`).
CHAT_CAPS = ("llm", "vlm")
SERVED_CAPS = CHAT_CAPS + ("decide",)
_TTL_S = 10.0
_cache: dict = {}
_lock = threading.Lock()


def _params_b(parameters: Optional[str]) -> Optional[float]:
    m = re.match(r"\s*(\d+(?:\.\d+)?)", parameters or "")
    return float(m.group(1)) if m else None


def _reasoning_of(bundle) -> Optional[dict]:
    """The reasoning-off switch for this model, or None if not a thinking model.

    Prefers the value ingest stored on the bundle; falls back to deriving it
    from the embedded template so a model installed BEFORE reasoning detection
    landed still serves with thinking controlled — no re-ingest needed.
    """
    # MEASURED at activation wins — it proves the switch works (or that a
    # thinker cannot be quieted), where the template can only guess. The key is
    # present after activation even when the value is None ("measured: not a
    # thinker"), so presence, not truthiness, decides.
    q = getattr(bundle, "qualification", None) or {}
    # The time-to-visible probe (inference.visible) is the most direct
    # measurement: the switch it found that actually yields a visible answer.
    sw = ((q.get("visible") or {}).get("switch") or {})
    if sw.get("kind") == "no_think":
        return {"marker": "/no_think", "measured": True}
    if sw.get("kind") == "kwarg" and sw.get("kwarg"):
        return {"kwarg": sw["kwarg"], "off_value": sw.get("off_value", False), "measured": True}
    if "reasoning" in q:
        return q["reasoning"]

    prompting = getattr(bundle, "prompting", None) or {}
    rc = (prompting.get("constraints") or {}).get("reasoning")
    if rc:
        return rc
    from okuro.ai_models.ingest import reasoning_control

    # Read the template that is ACTUALLY SERVED. A repack often ships a broken
    # or empty embedded template and okuro's repair writes the upstream one to
    # engine_args['chat-template-file'] (measured on the Qwen3 bundle: embedded
    # len 0, served file carries enable_thinking). The embedded copy on the
    # prompting block is only the fallback when no served file was written.
    served = (getattr(bundle, "engine_args", None) or {}).get("chat-template-file")
    if served:
        try:
            from pathlib import Path

            return reasoning_control(Path(served).read_text())
        except OSError:
            pass
    return reasoning_control((prompting.get("chat_template") or {}).get("template"))


def _row(bundle) -> dict:
    from okuro.ai_models.bundle import activation_state_of

    q = bundle.qualification or {}
    state = activation_state_of(q)
    return {
        "id": bundle.id,
        "display_name": bundle.display_name or bundle.id,
        "capability": bundle.capability,
        "parameters": bundle.parameters,
        "params_b": _params_b(bundle.parameters),
        "vram_gb": q.get("measured_vram_gb") or q.get("estimate_gb"),
        "serving_ctx": q.get("serving_ctx"),
        "context_length": bundle.context_length,
        "tools_ok": q.get("tools_ok"),
        "vision_ok": q.get("vision_ok"),
        # Time to visible answer (inference.visible): what the Write rule ranks by.
        "visible": q.get("visible"),
        "reasoning": _reasoning_of(bundle),
        "tok_s": q.get("tok_s"),
        "gpu": q.get("gpu"),
        # Where the test ran it (one card, split, offload) and how fast that
        # placement is — what the Write rule (ai_models.write_choice) reads.
        "placement": {k: (q.get("placement") or {}).get(k) for k in ("mode", "gpus", "speed")}
        if isinstance(q.get("placement"), dict) else None,
        "size_gb": getattr(bundle, "size_gb", None),
        "quant": getattr(bundle, "quant", None),
        "activated_at": q.get("at"),
        # activation state, so a caller can tell a proven model from one that
        # still owes a first-use activation.
        "state": state,
        "activated": state == "activated",
        "at": q.get("at") or q.get("queued_at"),
        "error": q.get("error"),
        "reason": q.get("reason"),
        # a pre-test engine ("can get better") the user has not kept: never an alias
        "trial": bool((bundle.source or {}).get("trial")),
        # a decide bundle's protocol + its measured probe (inference/decide.py)
        "decision": ((bundle.prompting or {}).get("decision") if bundle.capability == "decide"
                     else None),
        "decide": q.get("decide"),
    }


def _scan(base: Path) -> tuple[list[dict], list[dict]]:
    """``(activated, installed)`` rows for ``base``, cached for a few seconds.

    One directory walk answers both: the bridge reads its config on every
    invoke and the gateway lists models on every request.
    """
    from okuro.ai_models.bundle import scan_bundles
    from okuro.inference.activation import is_activatable

    key = str(base)
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit is not None and now - hit[0] < _TTL_S:
            return hit[1], hit[2]
    activated: list[dict] = []
    installed: list[dict] = []
    for b in scan_bundles(base):
        if b.capability not in SERVED_CAPS:
            continue
        if (b.qualification or {}).get("activated") is True:
            activated.append(_row(b))
        elif is_activatable(b):
            # On disk, servable by a text engine, never proved: offerable at
            # the cost of a first-use activation.
            installed.append(_row(b))
    activated.sort(key=lambda r: r["id"])
    installed.sort(key=lambda r: r["id"])
    # Every cold start on ONE basis (from disk) before anything ranks or shows
    # it: a stamp measured with the weights in RAM is not compared as-is with
    # one that read them from disk (inference.visible.from_disk).
    from okuro.inference.visible import comparable

    rows = activated + installed
    for r, v in zip(rows, comparable([r.get("visible") for r in rows])):
        r["visible"] = v
    with _lock:
        _cache[key] = (now, activated, installed)
    return activated, installed


def _rows(root: Optional[Path], use_cache: bool, index: int,
          caps: tuple = CHAT_CAPS) -> list[dict]:
    from okuro.ai_models.bundle import bundles_root

    base = Path(root) if root is not None else bundles_root()
    if not use_cache:
        invalidate()
    return [dict(r) for r in _scan(base)[index] if r.get("capability") in caps]


def activated_models(root: Optional[Path] = None, *, use_cache: bool = True,
                     include_decide: bool = False) -> list[dict]:
    """Activated LLM/VLM bundles, one row each, sorted by id.

    Cached for a few seconds per bundle root — the bridge reads its config on
    every invoke, and a bundle scan is a directory walk. :func:`invalidate`
    drops the cache (activation calls it after stamping). ``include_decide``
    adds the decision bundles (the gateway serves both).
    """
    return _rows(root, use_cache, 0, SERVED_CAPS if include_decide else CHAT_CAPS)


def installed_models(root: Optional[Path] = None, *, use_cache: bool = True,
                     include_decide: bool = False) -> list[dict]:
    """Installed-but-not-yet-activated LLM/VLM bundles, one row each.

    Weights on disk, served by a text engine, no proof they run here. The
    gateway offers them and activates one the first time it is asked for;
    :func:`tier_map` never routes to them.
    """
    return _rows(root, use_cache, 1, SERVED_CAPS if include_decide else CHAT_CAPS)


def decision_models(root: Optional[Path] = None, *, use_cache: bool = True) -> dict:
    """``{"activated": [...], "installed": [...]}`` — the decide bundles only."""
    return {"activated": _rows(root, use_cache, 0, ("decide",)),
            "installed": _rows(root, True, 1, ("decide",))}


def local_models(root: Optional[Path] = None, *, use_cache: bool = True) -> dict:
    """``{"activated": [...], "installed": [...]}`` from one scan."""
    rows = _rows(root, use_cache, 0), _rows(root, True, 1)
    return {"activated": rows[0], "installed": rows[1]}


def invalidate() -> None:
    with _lock:
        _cache.clear()


#: Capabilities that never fill a chat tier: a vision model belongs to See,
#: and an 8B VLM would otherwise win ``fast`` on size alone.
_NOT_A_CHAT_TIER = ("vlm", "decide")


def tier_map(activated: list[dict], explicit: Optional[dict] = None) -> dict:
    """``{tier: bundle_id}`` for the local provider. Empty when no activated
    text model exists.

    The aliases follow THE Write rule (:mod:`okuro.ai_models.write_choice`,
    measured data only — p5 "Chat joins" replaced the 2026-09-26 pin with it):
    ``fast`` = Local Quick (fastest of >= 7B on one card), ``standard`` =
    Auto's text pick (strongest on one card), ``quality`` = the strongest on
    one card, ``long-ctx`` = the longest serving context on one card. A
    two-card engine never fills an alias (background work calls them); it is
    reached only through Local Best in the chat picker. An explicit config mapping
    still wins for a tier when it names an activated text bundle.
    """
    from okuro.ai_models.write_choice import tier_picks

    # The rows are the ACTIVATED ones by contract; a caller's row that does
    # not repeat it (or its capability) is still an activated text model.
    text = [{**m, "activated": m.get("activated", True),
             "capability": m.get("capability") or "llm"}
            for m in activated if m.get("capability") not in _NOT_A_CHAT_TIER
            and not m.get("trial")]
    if not text:
        return {}
    ids = {m["id"] for m in text}
    out = tier_picks(text)
    one_card = [m for m in text if len((m.get("placement") or {}).get("gpus") or [0]) == 1]
    if not out and one_card:
        # Nothing at full speed on one card (every stamp an offload one): the
        # aliases still resolve, to the fastest measured one-card engine,
        # rather than to nothing. A two-card engine never fills an alias.
        top = max(one_card, key=lambda m: (m.get("tok_s") or 0, m["id"]))["id"]
        out = {t: top for t in TIERS}
    for tier, name in (explicit or {}).items():
        if isinstance(name, str) and name in ids:
            out[tier] = name
    return out


def reasoning_for(model_id: Optional[str], root: Optional[Path] = None) -> Optional[dict]:
    """The reasoning-off switch for ``model_id`` (id or tier alias), or None.

    The DIRECT-ENGINE path — ``bridge.local.resolve_endpoint`` rung 2, taken
    when the gateway is down — reaches an engine port without passing through
    the gateway, so the gateway's reasoning-off default never runs.
    ``invoke_local`` / ``stream_chat`` call this to apply the same default from
    the model's own row. Resolves an activated or installed bundle by id, or a
    bridge tier alias onto the activated set. None for an unknown name — nothing
    to control. Never raises: a scan failure degrades to None (serve as-is)."""
    if not model_id:
        return None
    try:
        activated = activated_models(root)
        installed = installed_models(root)
    except Exception:  # noqa: BLE001 — an unreadable store never blocks a serve
        return None
    name = model_id.split("/", 1)[1] if model_id.startswith("local/") else model_id
    for m in activated + installed:
        if m["id"] == name:
            return m.get("reasoning")
    if name in TIERS:
        tid = tier_map(activated).get(name)
        if tid:
            for m in activated:
                if m["id"] == tid:
                    return m.get("reasoning")
    return None


def serves_bundles(provider: dict) -> bool:
    """Is this local-http provider okuro's own gateway (so it serves bundles)?

    A local-http provider pointed at somebody else's server (an Ollama, a
    hand-run llama.cpp on another port) keeps its configured model names
    verbatim — those are that server's models, not okuro's bundles.
    """
    from okuro.system.port_registry import local_gateway_port

    from .config import LOCAL_FALLBACK_ENDPOINT

    endpoint = str(provider.get("endpoint") or LOCAL_FALLBACK_ENDPOINT).rstrip("/")
    port = local_gateway_port()
    return endpoint in (LOCAL_FALLBACK_ENDPOINT, f"http://127.0.0.1:{port}",
                        f"http://localhost:{port}")


__all__ = ["CHAT_CAPS", "SERVED_CAPS", "TIERS", "activated_models", "decision_models",
           "installed_models", "invalidate", "local_models",
           "reasoning_for", "serves_bundles", "tier_map"]
