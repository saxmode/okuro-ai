# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Provider registry and capability routing.
# index: imports | def tier_for | def _resolve_local_only (local-only: no route but the gateway) | def resolve_provider | def passed_over | def cloud_provider_for | def local_fallback_model | def reroute_for | def tier_of_model | def list_providers | def get_routing_table | class NoProviderConfigured
# AGENT_HEADER_END -->
"""Provider registry and capability routing."""

import logging
from typing import Callable, Optional

from .config import (
    _PROVIDER_PRIORITY,
    _detect_provider,
    get_fallback_local,
    get_prefer_local,
    get_provider,
    get_routing,
    load_config,
    resolve_default_provider,
    validate_binaries,
)
from .local_only import NAMED_PROVIDER, LocalOnlyRefused, is_local_only, route_refusal

LOCAL = "local"


log = logging.getLogger(__name__)


class NoProviderConfigured(RuntimeError):
    """Raised when no detected provider can serve a capability.

    Friendly because the runtime fallback already walks the priority
    list — by the time this fires, every adapter said "not installed".
    The message tells the user exactly what to do (install one of the
    CLIs OR set routing.default explicitly).
    """


def _friendly_no_provider_error(capability: str | None) -> NoProviderConfigured:
    cap = capability or "default"
    return NoProviderConfigured(
        f"No detected provider can serve capability={cap}. "
        f"Install one of claude/codex/antigravity and re-run, or set "
        f"routing.default in `~/.okuro/bridge/config.yaml` to a "
        f"configured provider."
    )


def _select_runtime_provider(
    requested: str,
    capability: str | None,
    providers_map: dict,
) -> str:
    """Walk to a usable provider when ``requested`` is missing or undetected.

    1. If ``requested`` is configured AND its adapter detects it → return it.
    2. Otherwise scan ``_PROVIDER_PRIORITY`` for a configured + detected
       provider, log a warning naming the substitution, return its id.
    3. Nothing detected → raise ``NoProviderConfigured`` with a friendly
       message so the bridge_invoke caller can surface it to the user.
    """
    if requested in providers_map and _detect_provider(requested):
        return requested

    for candidate in _PROVIDER_PRIORITY:
        if candidate == requested:
            continue
        if candidate not in providers_map:
            continue
        if _detect_provider(candidate):
            log.warning(
                "bridge: configured provider %r for capability=%s is not "
                "available; falling through to %r",
                requested, capability, candidate,
            )
            return candidate

    raise _friendly_no_provider_error(capability)


def tier_for(capability: str | None) -> str:
    """The model tier a capability name asks for.

    "fast-*" picks the provider's "fast" model (money-efficient per DP01);
    "deep-*" and "quality" pick "quality"; "long-*" / "*context" pick
    "long-ctx"; everything else picks "standard".
    """
    tier = "standard"
    if capability:
        cap_lower = capability.lower()
        if cap_lower.startswith("fast") or cap_lower.endswith("fast"):
            tier = "fast"
        elif cap_lower.startswith("deep") or cap_lower == "quality":
            tier = "quality"
        elif cap_lower.startswith("long") or cap_lower.endswith("context"):
            tier = "long-ctx"
    return tier


def _local_tier_model(providers: dict, tier: str) -> tuple[Optional[str], Optional[str]]:
    """``(model, "")`` when the local gateway serves ``tier`` right now, else
    ``(None, why-not)``. ``(None, None)`` when the gateway is switched off on
    purpose (OKURO_LOCAL_GATEWAY=0, its own switch): nothing is preferred then,
    so nothing is a fallback."""
    try:
        from okuro.inference.gateway import gateway_enabled

        if not gateway_enabled():
            return None, None
    except Exception:  # noqa: BLE001 — no inference package: local is simply absent
        return None, None
    local = providers.get(LOCAL)
    if not local:
        return None, "no local provider configured"
    model = (local.get("models") or {}).get(tier)
    if not model:
        return None, f"no activated local model for tier {tier!r}"
    if not _detect_provider(LOCAL):
        return None, "local gateway not answering /health"
    return model, ""


def _resolve_local_only(providers: dict, provider: str | None, model: str | None,
                        tier: str) -> tuple[str, str]:
    """``("local", activated bundle)`` for a ``local-only`` capability, or
    :class:`~okuro.bridge.local_only.LocalOnlyRefused`. Reads no routing entry,
    no prefer/fallback list and walks no runtime fallback: there is no other
    route to fall to (okuro.bridge.local_only)."""
    if provider and provider != LOCAL:
        raise LocalOnlyRefused(NAMED_PROVIDER, f"{provider!r} was named; a local-only call "
                                               f"runs on provider 'local' or not at all")
    cfg = providers.get(LOCAL)
    models = (cfg or {}).get("models") or {}
    model_name = models.get(model, model) if model else models.get(tier, "")
    refusal = route_refusal(LOCAL, cfg, model_name)
    if refusal:
        raise LocalOnlyRefused(*refusal)
    return LOCAL, model_name


def resolve_provider(
    capability: str | None = None,
    provider: str | None = None,
    model: str | None = None,
) -> tuple[str, str]:
    """Resolve provider and model from capability/provider/model hints.

    Resolution order:
    1. Explicit provider → use it (no fallback — caller asked by name)
    2. Capability listed in ``prefer_local`` (and no model named) → the local
       gateway's model for the capability's tier, when it is healthy and
       serves that tier; otherwise on to the routing entry
       (:func:`passed_over` says why, for the fallback record).
       Capability listed in ``fallback_local`` → its routing entry when that
       provider is detected; otherwise the local gateway's tier model before
       any other CLI (free beats paid as the fallback).
    3. Capability → look up routing table, then runtime-fallback if the
       configured provider isn't detected on this box
    4. Neither → routing.default with the same fallback dance

    Returns:
        (provider_id, model_name)

    A ``local-only`` capability (okuro.bridge.local_only) is none of these: it
    resolves to the local gateway's activated bundle, or raises
    ``LocalOnlyRefused`` — config cannot route, prefer or fall back for it.

    Raises:
        ValueError: explicit ``provider`` not in the configured map
        NoProviderConfigured: capability/default lookup fell through
            every priority entry without finding a detected provider
        LocalOnlyRefused: a ``local-only`` capability cannot run here
    """
    config = load_config()
    routing = config.get("routing", {})
    providers = config.get("providers", {})
    tier = tier_for(capability)

    if is_local_only(capability):
        return _resolve_local_only(providers, provider, model, tier)

    if provider:
        provider_id = provider
        if provider_id not in providers:
            raise ValueError(f"Unknown provider: {provider_id}")
        # Named by the caller, so no fallback — but agy off (Google's terms,
        # okuro.system.agy_terms) is refused HERE, with how to turn it on,
        # rather than at the spawn. Routed calls never get this far: detection
        # reports agy not ready and the runtime fallback walks past it.
        if provider_id == "antigravity":
            from okuro.system import agy_terms

            if not agy_terms.enabled():
                raise NoProviderConfigured(agy_terms.off_message())
    else:
        if capability and not model and capability in get_prefer_local():
            local_model, _why_not = _local_tier_model(providers, tier)
            if local_model:
                return LOCAL, local_model
        if capability:
            requested = routing.get(
                capability,
                routing.get("default", resolve_default_provider()),
            )
        else:
            requested = routing.get("default", resolve_default_provider())
        if (capability and not model and capability in get_fallback_local()
                and not (requested in providers and _detect_provider(requested))):
            local_model, _why_not = _local_tier_model(providers, tier)
            if local_model:
                return LOCAL, local_model
        provider_id = _select_runtime_provider(requested, capability, providers)

    provider_config = providers[provider_id]
    models = provider_config.get("models", {})

    if model:
        model_name = models.get(model, model)
    else:
        # Falls through gracefully if the provider doesn't declare that tier.
        model_name = models.get(tier, models.get("standard", next(iter(models.values()), "")))

    return provider_id, model_name


def passed_over(
    capability: str | None,
    provider: str | None,
    model: str | None,
    provider_id: str,
) -> Optional[tuple[str, str]]:
    """``(preferred, why)`` when a call did NOT get its preferred provider.

    ``prefer_local`` capabilities prefer the local gateway; ``fallback_local``
    capabilities prefer their routing entry and are passed over when it is
    not detected and the call landed on local. None when nothing was
    preferred (a provider or model was named, the capability is in neither
    list, the gateway is switched off on purpose) or the preferred one ran.
    """
    if provider or model or not capability:
        return None
    if capability in get_fallback_local():
        if provider_id != LOCAL:
            return None
        config = load_config()
        routing = config.get("routing", {})
        requested = routing.get(capability, routing.get("default", resolve_default_provider()))
        if requested == LOCAL:
            return None
        return requested, f"{requested} not available (not installed or not signed in)"
    if provider_id == LOCAL or capability not in get_prefer_local():
        return None
    local_model, why_not = _local_tier_model(load_config().get("providers", {}),
                                             tier_for(capability))
    if why_not is None and local_model is None:
        return None  # switched off on purpose — not preferred, not a fallback
    return LOCAL, why_not or "local gateway passed over"


def local_fallback_model(capability: str | None) -> Optional[str]:
    """The local tier model a ``fallback_local`` capability retries on after
    its routing provider's call failed, or None (not listed, gateway off or
    not serving that tier)."""
    if not capability or capability not in get_fallback_local():
        return None
    model, _why_not = _local_tier_model(load_config().get("providers", {}),
                                        tier_for(capability))
    return model


def cloud_provider_for(capability: str | None) -> str:
    """The provider a ``prefer_local`` capability falls back to: its routing
    entry, walked through the runtime fallback, never local itself."""
    config = load_config()
    routing = config.get("routing", {})
    requested = routing.get(capability or "default",
                            routing.get("default", resolve_default_provider()))
    providers = {k: v for k, v in config.get("providers", {}).items() if k != LOCAL}
    if requested == LOCAL:
        requested = routing.get("default", resolve_default_provider())
    return _select_runtime_provider(requested, capability, providers)


def reroute_for(
    capability: str | None,
    blocker: Callable[[str, dict], str],
    *,
    tried: str,
) -> tuple[Optional[tuple[str, str]], dict[str, str]]:
    """The next route for ``capability`` whose adapter honours what the caller
    required, after ``tried`` could not.

    ``blocker(provider_id, provider_config)`` is "" when a route honours every
    required parameter, else why not (okuro.bridge.params.blocker). The walk
    is the runtime fallback's own order (``_PROVIDER_PRIORITY``), with the
    local gateway first for a ``prefer_local`` / ``fallback_local``
    capability — the same place the routing rules give it. A CLI must be
    detected; the local gateway must serve the capability's tier. The model
    is the provider's model for that tier, as :func:`resolve_provider` picks it.

    Returns ``((provider_id, model), skipped)`` or ``(None, skipped)``;
    ``skipped`` says, per provider passed over, why.
    """
    config = load_config()
    providers = config.get("providers", {})
    tier = tier_for(capability)
    order = [p for p in _PROVIDER_PRIORITY if p != tried]
    if capability and LOCAL in order and (capability in get_prefer_local()
                                          or capability in get_fallback_local()):
        order.remove(LOCAL)
        order.insert(0, LOCAL)
    skipped: dict[str, str] = {}
    for pid in order:
        cfg = providers.get(pid)
        if not cfg:
            continue
        why = blocker(pid, cfg)
        if why:
            skipped[pid] = f"cannot honour {why}"
            continue
        if pid == LOCAL:
            model, why_not = _local_tier_model(providers, tier)
            if not model:
                skipped[pid] = why_not or "local gateway switched off (OKURO_LOCAL_GATEWAY=0)"
                continue
        else:
            if not _detect_provider(pid):
                skipped[pid] = "not available (not installed or not signed in)"
                continue
            models = cfg.get("models", {})
            model = models.get(tier, models.get("standard", next(iter(models.values()), "")))
        return (pid, model), skipped
    return None, skipped


def tier_of_model(provider: str, model: str) -> str | None:
    """Reverse the tier→model map: which tier did *model* come from?

    Deliberately keyed on the model that actually ran, not on the capability
    string. resolve_provider only infers a tier when no explicit `model=` is
    passed (see the branch above), so re-deriving a tier from the capability
    would silently misreport every overridden call. Given codex maps all tiers
    to "" (let the CLI choose), ambiguity is real — hence the first-match walk
    and a None for "can't say", which callers must treat as unknown rather than
    as a mismatch.
    """
    if not model:
        return None
    try:
        provider_config = get_provider(provider) or {}
    except Exception:  # noqa: BLE001 — a config read must never break an alarm
        return None
    models = provider_config.get("models", {}) or {}
    for tier, name in models.items():
        if name and name == model:
            return tier
    return None


def list_providers() -> list[dict]:
    """List all providers with availability info."""
    config = load_config()
    available = validate_binaries()

    out = []
    for name, prov in config.get("providers", {}).items():
        row = {
            "id": name,
            "type": prov.get("type", "cli"),
            "available": available.get(name, False),
            "models": prov.get("models", {}),
            "capabilities": prov.get("capabilities", []),
            "default_timeout": prov.get("default_timeout", 300),
        }
        # The local provider's models are the ACTIVATED bundles — say which,
        # with what okuro measured, so bridge_providers answers "what can I
        # run locally" without a second call. The INSTALLED ones ride along:
        # usable by name, at the cost of a first-use activation.
        if "activated_models" in prov:
            row["activated_models"] = prov["activated_models"]
            row["installed_models"] = prov.get("installed_models") or []
            row["endpoint"] = prov.get("endpoint")
        if name == "antigravity":
            row.update(_agy_switch_row())
        out.append(row)
    return out


def _agy_switch_row() -> dict:
    """The antigravity row's switch fields: ``switch`` (the okuro.features
    name a UI flips), ``switched_on``, and — while it is off and agy is
    installed — ``state: "off"`` with the words every surface shows."""
    from okuro.system import agy_terms

    on = agy_terms.enabled()
    row: dict = {"switch": agy_terms.FEATURE, "switched_on": on}
    if not on:
        try:
            from okuro.system.cli_probe import detect

            installed = detect("antigravity").on_path
        except Exception:  # noqa: BLE001 — a status row never breaks the listing
            installed = False
        if installed:
            row["state"] = agy_terms.OFF_STATE
            row["detail"] = agy_terms.OFF_DETAIL
    return row


def get_routing_table() -> dict:
    """Get capability routing table."""
    return load_config().get("routing", {})
