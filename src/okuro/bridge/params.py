# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Route parameters — what an invoke() caller asked for that only some routes can do; per call, which ones the resolved route honoured and which it dropped (never silently), and which the caller required.
# index: ROUTE_PARAMS | PLUMBING | ADAPTER_TYPES | verdicts (applied / inherent / dropped) | def asked | def table_for | def decide | def report | def required | def unmet | def honours
# AGENT_HEADER_END -->
"""Route parameters: honoured or reported, never silently dropped.

THE CLASS (found 2026-10-16 on the Recipe translator). ``invoke()`` accepts
parameters whose effect depends on the route it resolves to. The translator
passed ``temperature=0.0`` for repeatable words; the capability routed to the
claude CLI, which has no temperature option, and the value vanished without a
word — the caller believed it had greedy decoding. The same held for json mode,
function tools, the built-in tool surface, the system prompt on CLIs without a
system flag, and agent-context stripping on CLIs without such flags.

THE CONTRACT.

* :data:`ROUTE_PARAMS` names every ``invoke()`` parameter whose effect depends
  on the route, with the test for "the caller asked for it". Every other
  ``invoke()`` parameter is :data:`PLUMBING`. A test pins that the two cover
  ``invoke()``'s signature exactly, so a new parameter must be classified.
* Each provider ADAPTER declares, beside its own code, a table
  ``{param: check(provider_id, provider_config, asked) -> verdict}``:
  ``okuro.bridge.executor.PARAM_SUPPORT`` for type ``cli`` (driven by the same
  provider block ``build_command`` reads) and ``okuro.bridge.local
  .PARAM_SUPPORT`` for type ``local-http``. An adapter type with no table
  reports every parameter dropped (fail closed).
* Every ``invoke()`` result whose route was resolved carries
  ``result["params"] = {"honoured": [...], "dropped": [...], "why": {param:
  reason}}`` (plus ``"required"`` when the caller required any), and the
  usage log names the drop. A caller that cannot live without a parameter
  passes ``require=("temperature",)``: routing then skips a route that cannot
  honour it, or refuses with the reason — never a call without it.

Verdicts: ``applied`` — the adapter puts it on the request; ``inherent`` — the
route honours it by its nature (a local HTTP call loads no MCP servers, so
``tool=True`` asks for nothing more); ``dropped`` — it cannot, and ``why``
says so in plain words.
"""

from __future__ import annotations

from typing import Any, Callable, Iterable, Optional

#: invoke() parameters whose effect depends on the route — name -> "did the
#: caller ask for it?" (False for the value that means "not asked"). Ordered:
#: reports list parameters in this order.
ROUTE_PARAMS: dict[str, Callable[[Any], bool]] = {
    "system_prompt": lambda v: bool(v),
    "temperature": lambda v: v is not None,
    "response_format": lambda v: bool(v) and v != "text",
    "json_schema": lambda v: v is not None,
    "tools": lambda v: bool(v),
    "allowed_tools": lambda v: v is not None,
    "tool": lambda v: bool(v),
    "isolated": lambda v: bool(v),
    "read_only_tools": lambda v: v is not None,
    "images": lambda v: bool(v),
    "condition": lambda v: bool(v),
    "thinking_tokens": lambda v: v is not None,
}

#: invoke() parameters that pick, feed or account for the call — no route
#: can fail to honour them.
PLUMBING = frozenset({
    "prompt", "prompt_file", "capability", "provider", "model", "strip_greeting",
    "cwd", "timeout", "activity_sink", "subtask_id", "role", "require",
    "_fallback_from", "_retry_of",
})

#: The provider types invoke() dispatches on, each with an adapter table.
ADAPTER_TYPES = ("cli", "local-http")

APPLIED, INHERENT, DROPPED = "applied", "inherent", "dropped"


def applied() -> tuple[str, str]:
    return APPLIED, ""


def inherent(why: str) -> tuple[str, str]:
    return INHERENT, why


def dropped(why: str) -> tuple[str, str]:
    return DROPPED, why


def asked(**values: Any) -> dict:
    """The route parameters among ``values`` that the caller asked for."""
    unknown = set(values) - set(ROUTE_PARAMS)
    if unknown:
        raise KeyError(f"not route parameters: {sorted(unknown)}")
    return {k: v for k, v in values.items() if ROUTE_PARAMS[k](v)}


def table_for(provider_config: Optional[dict]) -> Optional[dict]:
    """The parameter table of the adapter that serves ``provider_config``'s
    type, or None when no adapter of that type declares one."""
    ptype = (provider_config or {}).get("type", "cli")
    if ptype == "cli":
        from .executor import PARAM_SUPPORT
    elif ptype == "local-http":
        from .local import PARAM_SUPPORT
    else:
        return None
    return PARAM_SUPPORT


def decide(provider_id: str, provider_config: Optional[dict],
           asked_params: dict) -> dict[str, tuple[str, str]]:
    """``{param: (verdict, why)}`` for every asked parameter on this route."""
    cfg = provider_config or {}
    table = table_for(cfg)
    out: dict[str, tuple[str, str]] = {}
    for name in ROUTE_PARAMS:
        if name not in asked_params:
            continue
        check = (table or {}).get(name)
        if check is None:
            out[name] = dropped(
                f"no parameter table entry for {name} on adapter type "
                f"{cfg.get('type', 'cli')!r} ({provider_id})")
        else:
            out[name] = check(provider_id, cfg, asked_params)
    return out


def report(provider_id: str, provider_config: Optional[dict], asked_params: dict,
           required: Iterable[str] = ()) -> dict:
    """``{"honoured", "dropped", "why"}`` (+ ``"required"``) for one route."""
    rep: dict = {"honoured": [], "dropped": [], "why": {}}
    for name, (verdict, why) in decide(provider_id, provider_config, asked_params).items():
        if verdict == DROPPED:
            rep["dropped"].append(name)
            rep["why"][name] = why
        else:
            rep["honoured"].append(name)
    req = list(required)
    if req:
        rep["required"] = req
    return rep


def required(require: Optional[Iterable[str]], asked_params: dict) -> tuple[list[str], str]:
    """``(names, error)`` — the required parameters in ROUTE_PARAMS order, or
    the reason ``require`` is not usable: an unknown name, or a parameter the
    caller did not ask for (requiring nothing is a mistake, not a no-op)."""
    if not require:
        return [], ""
    names = [require] if isinstance(require, str) else list(require)
    unknown = [n for n in names if n not in ROUTE_PARAMS]
    if unknown:
        return [], (f"require names {', '.join(map(repr, unknown))}, which "
                    f"{'is' if len(unknown) == 1 else 'are'} not a route parameter "
                    f"(route parameters: {', '.join(ROUTE_PARAMS)})")
    missing = [n for n in names if n not in asked_params]
    if missing:
        return [], (f"require names {', '.join(missing)} but the call does not ask for "
                    f"{'it' if len(missing) == 1 else 'them'} — pass a value or drop "
                    f"the requirement")
    return [n for n in ROUTE_PARAMS if n in names], ""


def unmet(rep: dict, required_names: Iterable[str]) -> list[str]:
    """The required parameters this route's report dropped."""
    dropped_names = set(rep.get("dropped") or [])
    return [n for n in required_names if n in dropped_names]


def blocker(provider_id: str, provider_config: Optional[dict], asked_params: dict,
            required_names: Iterable[str]) -> str:
    """"" when this route honours every required parameter, else why not."""
    rep = report(provider_id, provider_config, asked_params)
    missing = unmet(rep, required_names)
    return "; ".join(f"{n}: {rep['why'][n]}" for n in missing)


def honours(provider_id: str, **values: Any) -> bool:
    """Would ``provider_id``'s route honour every one of ``values``? Asked of
    the same adapter tables invoke() reports from — for a caller that needs
    the answer without making a call (e.g. a remembered result)."""
    if not provider_id:
        return False
    try:
        from .config import get_provider

        cfg = get_provider(provider_id)
    except Exception:  # noqa: BLE001 — no config: nothing is honoured
        return False
    if not cfg:
        return False
    want = asked(**values)
    if not want:
        return False
    rep = report(provider_id, cfg, want)
    return not rep["dropped"]


__all__ = ["ADAPTER_TYPES", "APPLIED", "DROPPED", "INHERENT", "PLUMBING", "ROUTE_PARAMS",
           "applied", "asked", "blocker", "decide", "dropped", "honours", "inherent",
           "report", "required", "table_for", "unmet"]
