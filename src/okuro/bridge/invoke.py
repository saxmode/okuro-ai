# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Unified invoke: routes to CLI or local HTTP based on provider type.
# index: imports | def _call_origin | def _record_usage | def _not_passed_on | def _cannot_honour | def invoke
# AGENT_HEADER_END -->
"""Unified invoke: routes to CLI or local HTTP based on provider type."""

from okuro.llm_hygiene import strip_bootstrap_greeting

from .config import get_prefer_local, get_provider
from . import local_only as _local_only
from .local_only import LocalOnlyRefused
from .providers import (
    NoProviderConfigured,
    cloud_provider_for,
    local_fallback_model,
    passed_over,
    reroute_for,
    resolve_provider,
)
from . import incomplete as _incomplete
from . import params as route_params
from . import spend_guard
from .tracker import log_fallback, log_invocation


def _friendly_error_message(capability: str | None, provider_id: str) -> str:
    cap = capability or "default"
    return (
        f"No detected provider can serve capability={cap}. "
        f"Install one of claude/codex/antigravity and re-run, or set "
        f"routing.default in `~/.okuro/bridge/config.yaml` to a "
        f"configured provider. (last attempted: {provider_id!r})"
    )


def _call_origin(max_frames: int = 3) -> str | None:
    """``module:function`` chain of the code that called the bridge.

    Walks out of ``okuro.bridge`` and names up to ``max_frames`` callers,
    innermost first (``orchestrator.decomposer:call_llm_api<orchestrator
    .suggestions:generate``). Derived here, once, so every call site —
    including ones written later — is attributed without stamping itself.
    """
    import sys

    try:
        frame = sys._getframe(1)
    except ValueError:
        return None
    parts: list[str] = []
    while frame is not None and len(parts) < max_frames:
        mod = frame.f_globals.get("__name__", "") or ""
        if not mod.startswith("okuro.bridge") and mod != "contextlib":
            short = mod[len("okuro."):] if mod.startswith("okuro.") else mod
            parts.append(f"{short}:{frame.f_code.co_name}")
        frame = frame.f_back
    return "<".join(parts) or None


def _record_usage(result: dict, *, provider_id: str, model_name: str,
                  capability: str | None, fallback_from: str | None,
                  activity_sink, label: str | None, role: str | None,
                  params_report: dict | None = None,
                  incomplete: str | None = None) -> None:
    """usage.jsonl row for every call; ``.activity.jsonl`` result row for a
    call bound to a task whose path did not already write one (the
    streaming path writes its own). Telemetry — never raises."""
    from .tracker import current_usage_scope, empty_usage, write_activity_usage

    usage = result.get("usage") or empty_usage()
    origin = _call_origin()
    try:
        scope = current_usage_scope()
    except Exception:  # noqa: BLE001
        scope = {}
    log_invocation(
        provider=provider_id,
        model=model_name,
        duration=result.get("duration", 0.0),
        success=result.get("success", False),
        capability=capability,
        fallback_from=fallback_from,
        usage=usage,
        origin=origin,
        scope=scope,
        label=label,
        params_dropped=(params_report or {}).get("dropped"),
        params_required=(params_report or {}).get("required"),
        incomplete=incomplete,
    )
    if result.get("activity_written"):
        return
    sink = activity_sink or scope.get("activity_sink")
    if not sink:
        return
    first = (origin or "").split("<", 1)[0].split(":", 1)[0]
    component = first.rsplit(".", 1)[-1] or "unknown"
    try:
        write_activity_usage(
            sink, usage=usage, success=result.get("success", False),
            duration=result.get("duration", 0.0),
            label=label or f"bridge:{component}", role=role or component,
            provider=provider_id, model=model_name,
            work_subtask_id=scope.get("subtask_id"),
        )
    except Exception:  # noqa: BLE001
        pass


def _not_passed_on(out: dict, asked: dict) -> dict:
    """A fallback re-invoke deliberately does not pass ``condition`` (the
    conditioning was for the model that failed); a parameter the caller asked
    for that the retry did not pass is reported dropped, not lost."""
    rep = out.get("params")
    if isinstance(rep, dict):
        for name in asked:
            if name not in rep.get("honoured", []) and name not in rep.get("dropped", []):
                rep.setdefault("dropped", []).append(name)
                rep.setdefault("why", {})[name] = "not passed on the fallback re-invoke"
    return out


def _cannot_honour(capability: str | None, provider_id: str, model_name: str,
                   rep: dict, missing: list[str], skipped: dict[str, str],
                   *, named: bool) -> dict:
    """The refusal of a call whose route cannot honour a required parameter:
    nothing ran, and the error says, per route, why not."""
    need = ", ".join(missing)
    whys = "; ".join(f"{n}: {rep['why'][n]}" for n in missing)
    error = (f"capability={capability or 'default'} requires {need}, which "
             f"{provider_id} ({model_name or 'default model'}) cannot honour ({whys})")
    if named:
        error += f" — {provider_id} was named by the caller, so no other route was tried"
    elif skipped:
        error += " — and no other route can: " + "; ".join(
            f"{pid} ({why})" for pid, why in skipped.items())
    else:
        error += " — and no other route is configured"
    return {
        "success": False, "output": "", "duration": 0.0, "error": error,
        "provider": provider_id, "model": model_name,
        "params": rep, "cannot_honour": list(missing),
    }


# local-only: every request of the call bypasses proxies (okuro.bridge.local_only)
@_local_only.sent_direct
def invoke(
    prompt: str | None = None,
    capability: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    prompt_file: str | None = None,
    strip_greeting: bool = True,
    system_prompt: str | None = None,
    cwd: str | None = None,
    timeout: int | None = None,
    activity_sink: "Path | None" = None,
    subtask_id: str | None = None,
    role: str | None = None,
    isolated: bool = False,
    tool: bool = False,
    response_format: str = "text",
    json_schema: dict | None = None,
    tools: list | None = None,
    allowed_tools: list[str] | None = None,
    read_only_tools: list[str] | None = None,
    temperature: float | None = None,
    condition: bool = False,
    images: "list[str] | str | None" = None,
    require: "list[str] | tuple[str, ...] | None" = None,
    thinking_tokens: int | None = None,
    _fallback_from: str | None = None,
    _retry_of: str | None = None,
) -> dict:
    """Invoke an LLM via the bridge.

    Routes to the appropriate provider based on capability/provider/model.
    Logs usage after invocation.

    ``tool=True`` is the "tooling bridge": a stateless tool-function call that
    needs no agent context. For CLI providers it strips MCP servers, CLAUDE.md /
    user-memory auto-discovery, and per-machine system-prompt sections (~3x
    faster on claude). Pair with a minimal ``system_prompt``. Local-http
    providers ignore it (they never load that context).

    ``thinking_tokens`` sets the extended-thinking budget on a CLI that declares
    a ``thinking_env`` (claude). Tool mode otherwise runs with thinking off;
    a budget here keeps a stateless call stateless and still lets it think.

    ``response_format`` / ``tools`` / ``temperature`` are honored by
    local-http (OpenAI-compatible) providers only.

    Honoured or reported — never a silent drop (okuro.bridge.params). Every
    result whose route was resolved carries ``params``: ``{"honoured": [...],
    "dropped": [...], "why": {param: reason}}`` over the route parameters the
    caller asked for (system_prompt, temperature, response_format,
    json_schema, tools, allowed_tools, tool, isolated, read_only_tools,
    images, condition), read from the resolved adapter's own table; the
    usage row names the drop (``params_dropped``). ``require=("temperature",)``
    makes a parameter non-negotiable: a route that cannot honour it is
    skipped for the next one in the runtime fallback order (recorded as a
    fallback with ``cannot_honour``), and when no route can — or the caller
    named the provider or model — the call is refused before anything spawns
    (``success: False``, ``cannot_honour: [...]``, the reason per route). A
    fallback retry never lands on a route that drops a required parameter.

    Structured mode — ``json_schema`` and ``allowed_tools``. Local-http
    providers get ``json_schema`` as JSON mode only together with
    ``response_format="json_schema"`` (otherwise ``params`` reports it
    dropped). CLI providers that declare
    ``structured_flags`` (claude) get it as a hard contract on the command:
    ``--json-schema`` makes the final answer schema-valid JSON and
    ``allowed_tools`` is the ENTIRE built-in tool surface (``[]`` = none).
    Either one implies ``tool=True``: a structured call is a function, not an
    agent session — no MCP, no CLAUDE.md, no okuro protocol. CLIs without
    ``structured_flags`` ignore both; use
    :func:`okuro.bridge.structured.invoke_structured`, which validates the
    reply for every provider.

    ``read_only_tools`` runs a READ-ONLY agent session: okuro MCP is kept but
    only the named okuro tools (bare names) and the provider's read-only
    built-ins can run; every other tool is denied. A CLI provider without a
    ``read_only`` block refuses (ValueError) rather than run unrestricted.

    ``prompt_file`` loads the prompt from a file instead of an inline string —
    the transport already routes any prompt over 96 KiB to the child's stdin, so
    this is the ergonomic entry point for testing full bootstrap packets (~31 KB)
    without inlining them into a tool call. When given, it takes precedence over
    ``prompt``. Exactly one of ``prompt`` / ``prompt_file`` must be provided.

    ``images`` attaches local image files as INPUT — the model looks at them
    and answers in text. Route with ``capability="vision"`` (or name a
    provider). All three CLIs were measured reading a PNG on 2026-09-06;
    each uses a different mechanism, declared in its ``vision`` config block
    and applied by :mod:`okuro.bridge.vision`.

    Images are validated before anything spawns, and a provider that
    declares no vision block is an ERROR, never a silent drop — a model
    scoring a picture it never saw returns confident noise, which is worse
    than a failure. Do not confuse this with :mod:`okuro.bridge.media`,
    which is the opposite direction (prompt in, image files out).

    A capability in the config's ``prefer_local`` list runs on the local
    gateway when it is healthy and serves the tier; otherwise — or when the
    local call fails — it runs on its routing entry. A capability in
    ``fallback_local`` is the mirror image: its routing entry first, the local
    gateway when that provider is unavailable or its call fails. Either
    fallback is recorded (``tracker.log_fallback``) so it surfaces as a
    health cause.

    ``capability="local-only"`` (:mod:`okuro.bridge.local_only`) is none of
    that: the call runs on okuro's own loopback gateway, on an activated
    bundle, or it is refused before anything is sent — ``local_only_refused:
    True`` and a ``local_only_reason`` code. No routing entry, list, reroute,
    retry or fallback applies; a busy gateway is refused too (ask again later).

    Incomplete answers (:mod:`okuro.bridge.incomplete`, lesson 44): an
    overloaded (529), empty or cut-off answer is recorded (``incomplete`` on
    the usage row), retried ONCE — the same call, or a continuation from the
    partial of a cut-off — and, if still not whole, returned ``success:
    False`` with ``incomplete: {reason, retried, recovered}``. A fallback hop,
    the retry itself and a local-only call are not retried again.

    Returns:
        dict with success, output, duration, error, provider, model
        (local-http also returns tool_calls and, for JSON formats, parsed);
        ``fallback_from`` when a preferred provider was passed over;
        ``params`` (see above) once a route was resolved
    """
    hop = _fallback_from  # set only on the bridge's own fallback re-invoke
    if prompt_file:
        from pathlib import Path
        try:
            prompt = Path(prompt_file).expanduser().read_text(encoding="utf-8")
        except OSError as exc:
            return {
                "success": False, "output": "", "duration": 0.0,
                "error": f"prompt_file unreadable ({prompt_file!r}): {exc}",
                "provider": provider or "", "model": model or "",
            }
    if not prompt:
        return {
            "success": False, "output": "", "duration": 0.0,
            "error": "invoke() requires a non-empty prompt or prompt_file",
            "provider": provider or "", "model": model or "",
        }

    # Validate image paths BEFORE routing or spawning: a bad path reaching a
    # CLI becomes an opaque provider-specific error, and reaching a model
    # becomes a confident answer about nothing.
    from .vision import VisionUnsupported, normalize_images

    try:
        image_paths = normalize_images(images)
    except ValueError as exc:
        return {
            "success": False, "output": "", "duration": 0.0,
            "error": f"invalid images: {exc}",
            "provider": provider or "", "model": model or "",
        }

    # What the caller asked of the route, as the CALLER passed it — before any
    # derivation below (structured mode implying tool mode, conditioning).
    asked = route_params.asked(
        system_prompt=system_prompt, temperature=temperature,
        response_format=response_format, json_schema=json_schema, tools=tools,
        allowed_tools=allowed_tools, tool=tool, isolated=isolated,
        read_only_tools=read_only_tools, images=image_paths, condition=condition,
        thinking_tokens=thinking_tokens,
    )
    required, bad_require = route_params.required(require, asked)
    if bad_require:
        return {
            "success": False, "output": "", "duration": 0.0, "error": bad_require,
            "provider": provider or "", "model": model or "",
        }

    # local-only (okuro.bridge.local_only): this computer or not at all — no
    # reroute, no retry, no fallback below; refused with a code at every check.
    local_only = _local_only.is_local_only(capability)
    try:
        provider_id, model_name = resolve_provider(capability, provider, model)
    except LocalOnlyRefused as exc:
        return _local_only.refused(exc.code, exc.message, provider=provider or "local",
                                   model=model)
    except NoProviderConfigured as exc:
        # Runtime fallback exhausted every detected provider — surface the
        # friendly message in the standard dict contract so existing
        # callers (auto_enrich_async, profile_sources, decomposer) keep
        # their `result.get("success")` / `result.get("error")` flow.
        return {
            "success": False,
            "output": "",
            "duration": 0.0,
            "error": str(exc),
            "provider": provider or "",
            "model": model or "",
        }
    skipped = passed_over(capability, provider, model, provider_id)
    if skipped and not _fallback_from:
        preferred, why = skipped
        log_fallback(capability, preferred, provider_id, why)
        _fallback_from = preferred
    # Kept for a retry on the fallback: conditioning below may rewrite both.
    original_prompt, original_system = prompt, system_prompt
    provider_config = get_provider(provider_id)

    if not provider_config:
        return {
            "success": False,
            "output": "",
            "duration": 0.0,
            "error": _friendly_error_message(capability, provider_id),
            "provider": provider_id,
            "model": model_name,
        }

    # Can this route honour what the caller asked? Whatever it cannot is
    # reported; whatever the caller REQUIRED moves the call to a route that
    # can, or refuses it — never a call without it.
    rep = route_params.report(provider_id, provider_config, asked, required)
    missing = route_params.unmet(rep, required)
    if missing and local_only:
        whys = "; ".join(f"{n}: {rep['why'][n]}" for n in missing)
        return _local_only.refused(
            _local_only.CANNOT_HONOUR,
            f"the local route cannot honour {', '.join(missing)} ({whys}), and a local-only "
            f"call is never moved to another route",
            provider=provider_id, model=model_name, params=rep, cannot_honour=list(missing))
    if missing:
        auto_routed = provider is None and model is None and hop is None
        rerouted, skipped = (None, {})
        if auto_routed:
            rerouted, skipped = reroute_for(
                capability,
                lambda pid, cfg: route_params.blocker(pid, cfg, asked, required),
                tried=provider_id,
            )
        if rerouted is None:
            return _cannot_honour(capability, provider_id, model_name, rep, missing,
                                  skipped, named=not auto_routed)
        log_fallback(capability, provider_id, rerouted[0],
                     f"{provider_id} cannot honour {', '.join(missing)}",
                     cannot_honour=missing)
        _fallback_from = _fallback_from or provider_id
        provider_id, model_name = rerouted
        provider_config = get_provider(provider_id)
        rep = route_params.report(provider_id, provider_config, asked, required)

    # The provider is now known — can it actually take the images? A provider
    # with no vision block fails loudly here rather than answering blind.
    try:
        from .vision import check_supported

        vision_block = check_supported(provider_id, image_paths)
    except VisionUnsupported as exc:
        return {
            "success": False, "output": "", "duration": 0.0,
            "error": str(exc), "provider": provider_id, "model": model_name,
            "params": rep,
        }

    ptype = provider_config.get("type", "cli")
    # Isolated work (okuro.extensions.isolation) never leaves this computer.
    # Refused HERE — after every reroute, before anything spawns or is sent —
    # because every route of every call passes this line; a fallback
    # re-invoke passes it again. Nothing is recorded.
    from okuro.extensions.isolation import refuse_route

    iso_refusal = refuse_route(provider_id, provider_config)
    if iso_refusal:
        return {"success": False, "output": "", "duration": 0.0, "error": iso_refusal,
                "provider": provider_id, "model": model_name, "isolation_refused": True,
                "params": rep}
    # local-only, at the same line for the same reason: whatever route the call
    # has now — after any reroute, on any re-invoke — must be okuro's gateway
    # on this computer serving an activated bundle (okuro.bridge.local_only).
    if local_only and (why := _local_only.route_refusal(provider_id, provider_config,
                                                        model_name)):
        return _local_only.refused(*why, provider=provider_id, model=model_name, params=rep)
    effective_timeout = timeout or provider_config.get("default_timeout", 300)

    if ptype == "local-http" and not model_name:
        # The local provider's TIERS are the activated bundles; none activated
        # means no tier resolves — say so instead of POSTing model "". An
        # installed bundle is still callable, by name: the gateway activates it
        # on first use. Naming it is deliberate, which routing by tier is not.
        installed = [m["id"] for m in (provider_config.get("installed_models") or [])]
        by_name = (f" — {len(installed)} installed model(s) can be called by name "
                   f"(the first use activates one): {', '.join(installed[:3])}"
                   if installed else "")
        return {
            "success": False, "output": "", "duration": 0.0,
            "error": (f"provider {provider_id!r} has no activated local model — "
                      f"`okuro models activate <bundle>` (or pull one){by_name}"),
            "provider": provider_id, "model": model_name,
            "tool_calls": [], "params": rep,
        }

    if ptype == "local-http":
        from .local import invoke_local, resolve_endpoint

        # Prefer a live engine registered for this model (the runner may have
        # bound a different port); fall back to the static config endpoint.
        from .config import LOCAL_FALLBACK_ENDPOINT

        static_endpoint = provider_config.get("endpoint", LOCAL_FALLBACK_ENDPOINT)
        endpoint = resolve_endpoint(model_name, static_endpoint)
        # the endpoint the call will really use must be this computer too
        iso_refusal = refuse_route(provider_id, provider_config, endpoint)
        if iso_refusal:
            return {"success": False, "output": "", "duration": 0.0, "error": iso_refusal,
                    "provider": provider_id, "model": model_name, "isolation_refused": True,
                    "params": rep}
        # ... and for local-only it must be okuro's gateway, answering, and
        # listing the model as its own activated bundle — asked, not assumed.
        if local_only and (why := _local_only.endpoint_refusal(endpoint, model_name)):
            return _local_only.refused(*why, provider=provider_id, model=model_name, params=rep)

        # Opt-in model-conditioning: rewrite the prompt for THIS model and pull
        # its tuned stop/sampling from the ingested prompting block. Off by
        # default (zero behavior change); never fatal — a missing block or any
        # error degrades to the raw call.
        cond_stop = None
        cond_sampling = None
        cond_temp = None
        if condition and model_name:
            try:
                from okuro.ai_models.optimize import condition_for_model, to_invoke_params

                plan = condition_for_model(prompt, model_name, system=system_prompt)
                if plan.get("prompt"):
                    prompt = plan["prompt"]
                if plan.get("system"):
                    system_prompt = plan["system"]
                p = to_invoke_params(plan)
                cond_temp = p.get("temperature")
                cond_stop = p.get("stop")
                cond_sampling = p.get("sampling")
            except Exception as exc:  # pragma: no cover - defensive
                # Never fatal — but never silent either: the report says the
                # conditioning the caller asked for did not happen.
                if "condition" in rep["honoured"]:
                    rep["honoured"].remove("condition")
                    rep["dropped"].append("condition")
                    rep["why"]["condition"] = f"model conditioning failed: {exc}"

        # Precedence: an explicit caller temperature wins; else the model's
        # conditioned value; else the 0.7 default.
        if temperature is not None:
            eff_temp = temperature
        elif cond_temp is not None:
            eff_temp = cond_temp
        else:
            eff_temp = 0.7

        result = invoke_local(
            endpoint=endpoint,
            model=model_name,
            prompt=prompt,
            system_prompt=system_prompt,
            timeout=effective_timeout,
            temperature=eff_temp,
            response_format=response_format,
            json_schema=json_schema,
            tools=tools,
            stop=cond_stop,
            sampling=cond_sampling,
            images=image_paths,
        )
        # A busy gateway (no room on the GPU now) is a refusal: the caller
        # decides when to ask again. Any other failure comes back as it is.
        if local_only and (why := _local_only.busy_refusal(result)):
            result = {**result, **_local_only.refused(*why, provider=provider_id,
                                                      model=model_name),
                      "duration": result.get("duration", 0.0)}
    elif refusal := spend_guard.admit(provider_id, local=False):
        # A background job's paid call is counted before it spawns and refused
        # past the job's bound. The refusal is a failed call, so the local
        # fallback below may still take it — local costs nothing.
        result = {
            "success": False, "output": "", "duration": 0.0, "error": refusal,
            "budget_refused": True,
        }
    else:
        from .executor import build_command, execute, execute_streaming

        if json_schema is not None or allowed_tools is not None:
            tool = True
        if tool and allowed_tools is None:
            # R3 — tool mode is a stateless function, so its built-in tool
            # surface is EMPTY unless granted. `tool_flags` alone left 29
            # built-ins reachable (ReportFindings, Agent, Bash, Write —
            # measured, CLI 2.1.283). Image input is the one exception: the
            # path-in-prompt vision mechanism reads the file with Read.
            allowed_tools = ["Read"] if image_paths else []
        # Tooling bridge: a mechanical tool-function needs no extended thinking.
        # Passed as a per-call env override. It used to be written into the
        # process-global os.environ and restored afterwards, which leaked
        # thinking=0 into any concurrent spawn on another thread.
        # Only a CLI that declares where it reads the budget gets one: the
        # others ignore it, and a dropped parameter leaves the request alone.
        thinking_env = provider_config.get("thinking_env")
        env_overrides = None
        if thinking_env and thinking_tokens is not None:
            env_overrides = {thinking_env: str(max(0, int(thinking_tokens)))}
        elif thinking_env and tool:
            env_overrides = {thinking_env: "0"}

        # path-in-prompt providers carry the image paths in the PROMPT, so
        # the fold has to happen before build_command measures its length
        # against PROMPT_ARGV_LIMIT. flag providers are handled inside
        # build_command from the same vision block.
        if image_paths and (vision_block or {}).get("mechanism") == "path-in-prompt":
            from .vision import apply_path_in_prompt

            prompt = apply_path_in_prompt(prompt, image_paths, vision_block)

        # The image grant (tool mode, Read only for the images) is SCOPED where
        # the provider can scope it: those files and nothing else, run from an
        # empty cwd (files under the cwd stay readable — vision.scoped_read).
        read_scope = (image_paths if image_paths and tool and allowed_tools == ["Read"]
                      and (vision_block or {}).get("scoped_read") else None)
        scope_dir = None
        if read_scope and cwd is None:
            import tempfile

            scope_dir = cwd = tempfile.mkdtemp(prefix="okuro-vision-")

        # Every CLI call the bridge starts says so on its first line, so the trace readers tell it from agent work
        # (owner decision 2026-11-28, batch 2 #17 B; okuro.bridge.machine_call).
        from .machine_call import mark as _machine_mark

        prompt = _machine_mark(prompt)
        cmd, stdin_payload = build_command(
            provider_id, model_name, prompt, system_prompt=system_prompt,
            isolated=isolated, tool=tool, images=image_paths,
            allowed_tools=allowed_tools, json_schema=json_schema,
            read_only_tools=read_only_tools, read_scope=read_scope,
        )
        # cli_probe is SSOT for binary resolution. Without threading
        # state.path through to execute(), subprocess.run falls back to
        # the okuro process PATH, which can disagree with the user's
        # interactive shell (volta/nvm/asdf shims). Finding #15.
        resolved_binary: str | None = None
        try:
            from okuro.system import cli_probe

            resolved_binary = cli_probe.detect(provider_id).path
        except ValueError:
            # provider_id outside cli_probe's canonical CLI set (e.g. a
            # custom registered provider) — leave bare-name spawn so
            # subprocess PATH lookup still applies.
            pass

        if activity_sink is not None and provider_id == "claude":
            result = execute_streaming(
                cmd,
                provider_id,
                cwd=cwd,
                timeout=effective_timeout,
                resolved_binary=resolved_binary,
                stdin_input=stdin_payload,
                activity_sink=activity_sink,
                subtask_id=subtask_id,
                role=role,
                env_overrides=env_overrides,
            )
        else:
            try:
                result = execute(
                    cmd,
                    provider_id,
                    cwd=cwd,
                    timeout=effective_timeout,
                    resolved_binary=resolved_binary,
                    stdin_input=stdin_payload,
                    env_overrides=env_overrides,
                )
            finally:
                if scope_dir:
                    import shutil

                    shutil.rmtree(scope_dir, ignore_errors=True)
        spend_guard.settle(result)

    # Lesson 44 — an overloaded, empty or cut-off answer is incomplete, never
    # the result. Decided before the usage row so the row says it.
    result = _incomplete.normalize(result)
    incomplete_reason = _incomplete.classify(result, local=(ptype == "local-http"))
    if incomplete_reason:
        result["incomplete"] = {"reason": incomplete_reason}

    # Log usage — tokens + cost + work identity, one shape for every path.
    # A refused call never ran: it is not usage.
    if not result.get("budget_refused"):
        _record_usage(
            result, provider_id=provider_id, model_name=model_name,
            capability=capability, fallback_from=_fallback_from,
            activity_sink=activity_sink, label=subtask_id, role=role,
            params_report=rep, incomplete=incomplete_reason,
        )

    if incomplete_reason:
        if _retry_of is None and hop is None and not local_only:
            # ONE retry for the missing part, through the whole route again
            # (spend guard, usage row, fallbacks) — then settled, no loop.
            first = dict(result)
            if strip_greeting and isinstance(first.get("output"), str):
                first["output"] = strip_bootstrap_greeting(first["output"])
            partial = _incomplete.partial_of(incomplete_reason, first)
            delay = _incomplete.RETRY_DELAY_S.get(incomplete_reason, 0.0)
            if delay:
                import time as _time
                _time.sleep(delay)
            again = invoke(
                prompt=_incomplete.retry_prompt(original_prompt, partial),
                capability=capability, provider=provider, model=model,
                strip_greeting=strip_greeting, system_prompt=original_system,
                cwd=cwd, timeout=timeout, activity_sink=activity_sink,
                subtask_id=subtask_id, role=role, isolated=isolated, tool=tool,
                response_format=response_format, json_schema=json_schema,
                tools=tools, allowed_tools=allowed_tools,
                read_only_tools=read_only_tools, temperature=temperature,
                condition=condition, images=images, require=require,
                thinking_tokens=thinking_tokens, _retry_of=incomplete_reason,
            )
            return _incomplete.settle(incomplete_reason, first, again, partial=partial)
        result = _incomplete.settle(incomplete_reason, result, None)

    # The local gateway was chosen by preference and failed (restart, engine
    # load, HTTP error): run the call on the capability's routing entry rather
    # than lose it, and record why — okuro works without local inference.
    if (
        not result.get("success")
        and not local_only
        and ptype == "local-http"
        and provider is None
        and model is None
        and _fallback_from is None
        and capability in get_prefer_local()
    ):
        try:
            cloud = cloud_provider_for(capability)
        except NoProviderConfigured:
            cloud = None
        why_not = route_params.blocker(cloud, get_provider(cloud), asked,
                                       required) if cloud and required else ""
        if why_not:
            result["error"] = (f"{result.get('error') or 'local call failed'} (no retry on "
                               f"{cloud}: it cannot honour {why_not})")
        elif cloud:
            log_fallback(capability, provider_id, cloud,
                         f"local call failed: {result.get('error', '')}")
            return _not_passed_on(invoke(
                prompt=original_prompt, capability=capability, provider=cloud,
                strip_greeting=strip_greeting, system_prompt=original_system,
                cwd=cwd, timeout=timeout, activity_sink=activity_sink,
                subtask_id=subtask_id, role=role, isolated=isolated, tool=tool,
                response_format=response_format, json_schema=json_schema,
                tools=tools, allowed_tools=allowed_tools,
                read_only_tools=read_only_tools, temperature=temperature,
                condition=False, images=images, require=require,
                thinking_tokens=thinking_tokens, _fallback_from=provider_id,
            ), asked)

    # The routing provider of a fallback_local capability failed (quota, auth,
    # timeout): the local gateway takes the call, recorded the same way.
    if (
        not result.get("success")
        and not local_only
        and ptype != "local-http"
        and provider is None
        and model is None
        and _fallback_from is None
    ):
        local_model = local_fallback_model(capability)
        why_not = route_params.blocker("local", get_provider("local"), asked,
                                       required) if local_model and required else ""
        if why_not:
            result["error"] = (f"{result.get('error') or f'{provider_id} call failed'} (no "
                               f"retry on local: it cannot honour {why_not})")
        elif local_model:
            refused = spend_guard.refused(result)
            log_fallback(capability, provider_id, "local",
                         f"{provider_id} call {'refused' if refused else 'failed'}: "
                         f"{result.get('error', '')}", refused=refused)
            return _not_passed_on(invoke(
                prompt=original_prompt, capability=capability, provider="local",
                model=local_model, strip_greeting=strip_greeting,
                system_prompt=original_system, cwd=cwd, timeout=timeout,
                activity_sink=activity_sink, subtask_id=subtask_id, role=role,
                isolated=isolated, tool=tool, response_format=response_format,
                json_schema=json_schema, tools=tools, allowed_tools=allowed_tools,
                read_only_tools=read_only_tools,
                temperature=temperature, condition=False, images=images,
                require=require, thinking_tokens=thinking_tokens,
                _fallback_from=provider_id,
            ), asked)

    # Strip the OKURO bootstrap greeting that CLAUDE.md / equivalents
    # force CLIs to emit on every one-shot call. Safe no-op when absent
    # (local-http providers never emit it).
    #
    # ``strip_greeting=False`` keeps the raw reply. Needed when the prompt
    # itself instructs the model to quote the greeting as its first block
    # (e.g. testing a full bootstrap packet) — the strip's blank-line
    # fallback would otherwise remove the model's first real answer along
    # with the greeting.
    if strip_greeting and isinstance(result.get("output"), str):
        result["output"] = strip_bootstrap_greeting(result["output"])

    result["provider"] = provider_id
    result["model"] = model_name
    result["params"] = rep
    if _fallback_from:
        result["fallback_from"] = _fallback_from
    return result
