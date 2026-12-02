# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The bridge's DECIDE mode — typed decisions (choice / noul / score)
#          with a probability per option. Local first: the loopback gateway's
#          /v1/decide on an okuro decision model (one prefill per question,
#          calibrated). Fallback: an LLM through the bridge, asked for a
#          schema-checked distribution — slower, uncalibrated, and labelled so.
# index:
#   def decide            (local → llm fallback, one result shape)
#   def _local            (gateway POST /v1/decide)
#   def _llm              (invoke_structured, normalised to the same answers)
# AGENT_HEADER_END -->
"""Bridge decide mode.

``decide(state, questions)`` is the one call every okuro subsystem uses when it
needs a DECISION, not text: route this ticket, is this grounded, how urgent.
The answer is typed and carries a probability per option, so the caller
thresholds instead of parsing::

    from okuro.bridge.decide import decide
    r = decide({"ticket": "..."}, {"team": {"type": "choice", "instructions": "Which team?",
                                            "criteria": {"billing": None, "support": None}}})
    r["answers"]["team"]["choice"], r["answers"]["team"]["confidence"]

Providers, in order (``provider="auto"``):

1. ``local`` — the gateway's ``/v1/decide`` on an okuro decision bundle
   (:mod:`okuro.inference.decide`). Calibrated; ``calibrated: True``.
2. ``llm`` — any bridge LLM via :func:`okuro.bridge.structured.invoke_structured`,
   asked for a probability per option. okuro must work without local inference
   (decision 60427203), so this always exists; its probabilities are the
   model's own guess, so ``calibrated: False`` and callers that threshold
   should know it.

The result shape is the same for both: ``{ok, provider, model, calibrated,
answers, elapsed_ms[, error, fallback_reason]}``.
"""

from __future__ import annotations

import json
import time
from typing import Any, Optional

from okuro.inference.decide import (CHOICE, NOUL, PROTOCOLS, SCORE, DecideError,
                                    _options, answer_from_probs)

_LOCAL_TIMEOUT_S = 900.0  # a first use may activate the model (one GPU load)
#: The LLM fallback's capability. Deliberately NOT in the routing table and
#: not prefixed fast-/deep-/long-: resolve_provider() then takes the box's
#: default provider (whichever CLI is detected — no provider named here) at
#: its STANDARD tier (claude -> sonnet). A decision a caller acts on is not a
#: draft, so it never rides the fast tier.
FALLBACK_CAPABILITY = "decision"
#: The same, at the FAST tier ("fast-" prefix, still no routing entry, so
#: still the default provider). For high-volume or low-stakes infrastructure
#: decisions that must not spend the user's subscription on a standard model
#: when no local decision model is ready. Each call site picks one of the two
#: and says why — the tier is a per-call judgement, never a blanket default.
FAST_FALLBACK_CAPABILITY = "fast-decision"


def _gateway_url() -> str:
    from okuro.system.port_registry import local_gateway_port

    return f"http://127.0.0.1:{local_gateway_port()}"


def _local(state: Any, questions: dict, model: Optional[str], timeout: float,
           warm_only: bool = False) -> dict:
    import httpx

    from okuro.inference.gateway import gateway_enabled
    from okuro.net.loopback import httpx_options

    if not gateway_enabled():  # OKURO_LOCAL_GATEWAY=0 — the gateway's own switch
        return {"ok": False, "status": 0, "error": "local gateway disabled (OKURO_LOCAL_GATEWAY)"}
    body = {"state": state, "questions": questions}
    if warm_only:
        body["warm_only"] = True
    if model:
        body["model"] = model
    t0 = time.monotonic()
    from okuro.bridge.local import READY_HEADER, READY_ROUNDS, purpose_headers, wait_ready

    for _round in range(READY_ROUNDS):
        # phase 1 (bridge.local.wait_ready): the GPU grant, patient and kept
        # alive — ``timeout`` then bounds the decision itself. A warm_only ask
        # never loads anything: one phase.
        ready = None if warm_only else wait_ready(_gateway_url(), model, decide=True)
        if ready is not None and ready.get("state") != "ready":
            err = ready.get("error") or {}
            return {"ok": False, "status": ready.get("status") or 503,
                    "error": err.get("message") or "no GPU grant"}
        try:
            url = f"{_gateway_url()}/v1/decide"
            r = httpx.post(url, json=body, timeout=timeout,
                           headers={**purpose_headers(),    # why okuro asks (GPU page)
                                    **({READY_HEADER: "1"} if ready is not None else {})},
                           **httpx_options(url))            # loopback: never through a proxy env var
        except httpx.HTTPError as exc:
            return {"ok": False, "status": 0,
                    "error": f"gateway unreachable: {type(exc).__name__}: {exc}"}
        if not (ready is not None and r.status_code == 409 and "not_ready" in r.text):
            break
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code != 200:
        msg = ((data.get("error") or {}).get("message") if isinstance(data, dict) else None)
        return {"ok": False, "status": r.status_code, "error": msg or r.text[:300]}
    return {"ok": True, "provider": "local", "model": data.get("model"),
            "protocol": data.get("protocol"), "calibrated": True,
            "answers": data.get("answers") or {}, "meta": data.get("meta") or {},
            "elapsed_ms": round((time.monotonic() - t0) * 1000, 1)}


def _llm_prompt(state: Any, plan: dict) -> str:
    lines = ["You are a decision function. For each question, give a probability for EVERY "
             "option (they must sum to 1). Use only the state.", "", "STATE:",
             state if isinstance(state, str) else json.dumps(state, ensure_ascii=False), ""]
    for key, (q, names, pairs) in plan.items():
        lines.append(f"QUESTION {key} ({q['type']}): {q['instructions']}")
        for name, (label, desc) in zip(names, pairs):
            shown = label if q["type"] == SCORE else name
            lines.append(f"  - {name}: {shown}" + (f" — {desc}" if desc else ""))
        lines.append("")
    lines.append('Reply with JSON: {"<question id>": {"<option>": <probability>, ...}, ...}')
    return "\n".join(lines)


def _llm(state: Any, questions: dict, capability: str, timeout: Optional[int]) -> dict:
    from okuro.bridge.structured import invoke_structured

    # The prompt is rendered against the AINode option convention (wire names,
    # noul true/false) — the LLM path has no trained format to match.
    protocol = PROTOCOLS["ainode-v1"]
    plan = {k: (q, *_options(k, q, protocol)) for k, q in questions.items()}
    schema = {"type": "object", "required": list(plan),
              "properties": {k: {"type": "object", "required": names,
                                 "properties": {n: {"type": "number"} for n in names}}
                             for k, (q, names, _p) in plan.items()}}
    t0 = time.monotonic()
    kw = {"capability": capability, "tool": True}
    if timeout:
        kw["timeout"] = timeout
    try:  # the same resolver invoke() uses, so this names what actually ran
        from okuro.bridge.providers import resolve_provider

        used_provider, used_model = resolve_provider(capability=capability)
    except Exception:  # noqa: BLE001 — naming it must never block the call
        used_provider, used_model = None, None
    res = invoke_structured(_llm_prompt(state, plan), schema, **kw)
    if not res.ok:
        return {"ok": False, "provider": "llm", "llm_provider": used_provider,
                "model": used_model, "error": f"{res.failure}: {res.error}"}
    answers = {}
    for key, (q, names, pairs) in plan.items():
        raw = [max(0.0, float(res.data[key].get(n, 0.0))) for n in names]
        z = sum(raw) or 1.0
        answers[key] = answer_from_probs(q, names, [v / z for v in raw], pairs)
    return {"ok": True, "provider": "llm", "llm_provider": used_provider, "model": used_model,
            "capability": capability, "calibrated": False,
            "answers": answers, "elapsed_ms": round((time.monotonic() - t0) * 1000, 1)}


def decide(state: Any, questions: dict, *, model: Optional[str] = None,
           provider: str = "auto", capability: str = FALLBACK_CAPABILITY,
           timeout: Optional[float] = None, warm_only: bool = False) -> dict:
    """Typed decisions about ``state``. See the module docstring.

    ``provider``: ``auto`` (local, then llm), ``local`` (no fallback), ``llm``.
    ``model`` names a local decision bundle; ``capability`` routes the LLM
    fallback (default: the default provider's standard tier). ``warm_only``
    uses the local model only if its engine is already running — for
    opportunistic callers that must not cost a GPU load. A malformed question is refused before any model is called.
    """
    if not isinstance(questions, dict) or not questions:
        return {"ok": False, "error": "'questions' must be a non-empty object of {id: question}"}
    try:
        for k, q in questions.items():
            _options(k, q, PROTOCOLS["ainode-v1"])
    except DecideError as exc:
        return {"ok": False, "error": str(exc)}
    if provider not in ("auto", "local", "llm"):
        return {"ok": False, "error": f"provider must be auto, local or llm (got {provider!r})"}
    why = None
    if provider in ("auto", "local"):
        out = _local(state, questions, model, timeout or _LOCAL_TIMEOUT_S, warm_only)
        if out["ok"] or provider == "local":
            return out
        why = out.get("error")
    out = _llm(state, questions, capability, int(timeout) if timeout else None)
    if why:
        out["fallback_reason"] = why
    return out


__all__ = ["CHOICE", "FALLBACK_CAPABILITY", "FAST_FALLBACK_CAPABILITY", "NOUL", "SCORE",
           "decide"]
