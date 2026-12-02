# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Subprocess execution for CLI providers.
# index: imports | def build_command | PARAM_SUPPORT (what a CLI route honours) | def _usage_output_spec | def _parse_usage_envelope | def _envelope_meta | def execute | def execute_streaming
# AGENT_HEADER_END -->
"""Subprocess execution for CLI providers."""

import os
import subprocess
import threading
import time

from .config import get_provider
from .params import applied, dropped

# ---------------------------------------------------------------------------
# Per-provider spawn concurrency limiter
# ---------------------------------------------------------------------------
#
# Codex is spawn-per-turn against a SINGLE ChatGPT subscription: the M3
# reviewer fires critic + scorer as codex bridge calls, and under a busy
# engine those can overlap other codex bridge work (a second phase's review,
# sentinel, the compressor). Concurrent sustained codex inference against one
# account intermittently trips a throttle → the call exits 1 with empty
# stderr → the critic degrades to infra_error → the task lands in
# waiting_user instead of done. Serialize codex bridge spawns so at most
# OKURO_CODEX_MAX_CONCURRENCY run at once (default 1 = fully serial).
#
# This is deadlock-free: the streaming SUBAGENT does NOT go through this
# executor (it uses CodexStreamAdapter), so a long-lived subagent turn never
# holds a slot the reviewer needs. Only bridge_invoke callers (critic /
# scorer / decompose / sentinel / compressor) queue here. Providers absent
# from the cap map are unlimited (claude / gemini are unaffected).

_SPAWN_SEMAPHORES: "dict[str, threading.BoundedSemaphore]" = {}
_SPAWN_SEM_LOCK = threading.Lock()


def _spawn_concurrency_cap(provider_id: str) -> int:
    """Max concurrent bridge spawns for a provider. 0 → unlimited."""
    if provider_id == "codex":
        try:
            return max(1, int(os.environ.get("OKURO_CODEX_MAX_CONCURRENCY", "1")))
        except (TypeError, ValueError):
            return 1
    return 0


def _acquire_spawn_slot(provider_id: str):
    """Block until a spawn slot is free; return the semaphore to release, or
    None when the provider is unlimited."""
    cap = _spawn_concurrency_cap(provider_id)
    if cap <= 0:
        return None
    with _SPAWN_SEM_LOCK:
        sem = _SPAWN_SEMAPHORES.get(provider_id)
        if sem is None:
            sem = threading.BoundedSemaphore(cap)
            _SPAWN_SEMAPHORES[provider_id] = sem
    sem.acquire()
    return sem


PROMPT_ARGV_LIMIT = 96 * 1024
"""Threshold above which the prompt is piped via stdin instead of argv.

Linux ``ARG_MAX`` is reported as 2 MiB by ``getconf`` but the practical
limit (after the env block + argv pointer table) sits near 128 KiB.
Long prompts overflow this and ``execve(2)`` returns ``E2BIG`` (Errno 7)
before the CLI starts. 96 KiB keeps headroom for env vars on every
supported CLI; each one reads the prompt from stdin when no positional
prompt argument is provided.
"""


def _replace_flags(flags: list[str], replace: dict[str, str]) -> list[str]:
    """``flags`` with the value after each flag named in ``replace`` swapped."""
    out: list[str] = []
    skip_next = False
    for i, f in enumerate(flags):
        if skip_next:
            skip_next = False
            continue
        if f in replace:
            out.extend([f, replace[f]])
            skip_next = i + 1 < len(flags)
            continue
        out.append(f)
    return out


def build_command(
    provider_id: str,
    model: str,
    prompt: str,
    system_prompt: str | None = None,
    mcp_config: str | None = None,
    isolated: bool = False,
    tool: bool = False,
    images: list[str] | None = None,
    allowed_tools: list[str] | None = None,
    json_schema: dict | None = None,
    read_only_tools: list[str] | None = None,
    read_scope: list[str] | None = None,
) -> tuple[list[str], str | None]:
    """Build CLI command for subprocess.run().

    Returns ``(cmd, stdin_payload)``. When the prompt is small enough to
    fit in argv it is appended (or paired with the configured
    ``prompt_flag``) and ``stdin_payload`` is ``None``. When the prompt
    exceeds :data:`PROMPT_ARGV_LIMIT` it is omitted from ``cmd`` and
    returned as ``stdin_payload`` instead — every supported CLI reads
    the prompt from stdin when no positional/flag prompt is given,
    which sidesteps the ``execve`` ``E2BIG`` (Errno 7) failure mode on
    long continuation prompts.

    Prompt delivery is otherwise CLI-specific:

    - Claude and Codex take the prompt as a positional trailing argument;
      ``-p`` / ``exec`` are mode switches, not prompt flags.
    - Gemini's ``-p`` / ``--prompt`` IS the prompt flag — the value must
      follow it immediately and is NOT a trailing positional. Providers
      declare this via ``prompt_flag``: when set, we emit
      ``[prompt_flag, prompt]`` in-order and skip the trailing append.
      Without this, gemini exits with
      "not enough arguments following: p" because the flag sits at
      position index 1 with model/system/mcp flags interleaved between
      it and the prompt at the end.

    ``images`` attaches image INPUT (see :mod:`okuro.bridge.vision`). Paths
    must already be validated by ``vision.normalize_images``. Delivery is
    per-provider, read from the provider's ``vision`` block:

    - ``mechanism: flag`` — emits the provider's image flag. Codex's ``-i``
      is VARIADIC, so ``needs_separator`` inserts ``--`` before the trailing
      positional prompt; without it codex parses the prompt as one more
      filename and dies with the misleading "No prompt provided via stdin".
      No separator is emitted when the prompt goes to stdin — there is no
      trailing positional to protect, and a dangling ``--`` is noise.
    - ``mechanism: path-in-prompt`` — the caller (``invoke``) has already
      folded the paths into ``prompt``; nothing to do here.

    ``read_only_tools`` makes the agent READ-ONLY: only the provider's
    read-only built-ins plus these okuro MCP tools (bare names, e.g.
    ``read_memory``) can run; everything else is denied. Fail-closed — a
    provider without a ``read_only`` block raises rather than running with
    its full autonomous surface.

    ``read_scope`` (absolute, validated image paths) limits the file-read tool
    to exactly those files, from the provider's ``vision.scoped_read`` block.
    Fail-closed: a provider without the block, or a path the allow-rule list
    cannot carry (whitespace, comma, parenthesis), raises.
    """
    provider = get_provider(provider_id)
    if not provider:
        raise ValueError(f"Unknown provider: {provider_id}")
    if provider.get("type") == "local-http":
        raise ValueError("Local provider uses HTTP API, not subprocess")

    binary = provider["binary"]
    flags = list(provider.get("autonomous_flags", []))
    model_flag = provider.get("model_flag", "--model")
    extra_flags = provider.get("extra_flags", {})
    prompt_flag = provider.get("prompt_flag")

    read_only = None
    if read_only_tools is not None:
        read_only = provider.get("read_only")
        if not read_only:
            raise ValueError(
                f"provider {provider_id!r} has no read-only mode — refusing to "
                "run a read-only agent with its full autonomous tool surface"
            )
        if tool or isolated or allowed_tools is not None:
            raise ValueError("read_only_tools excludes tool/isolated/allowed_tools")
        flags = _replace_flags(flags, read_only.get("replace_flags") or {})
        drop = set(read_only.get("drop_flags") or ())
        flags = [f for f in flags if f not in drop]

    scoped = None
    if read_scope:
        scoped = (provider.get("vision") or {}).get("scoped_read")
        if not scoped:
            raise ValueError(f"provider {provider_id!r} cannot limit its file read to the "
                             "images — refusing to grant an unscoped read")
        bad = [p for p in read_scope if any(c.isspace() or c in ",()" for c in p)]
        if bad:
            raise ValueError(f"image path cannot be scoped (whitespace, comma or "
                             f"parenthesis): {bad[0]}")
        flags = _replace_flags(flags, scoped.get("replace_flags") or {})

    cmd = [binary, *flags]

    if read_only is not None:
        builtins = list(read_only.get("builtin_tools") or [])
        prefix = read_only.get("mcp_tool_prefix", "")
        cmd.extend(read_only.get("flags") or [])
        if read_only.get("mcp_style") == "codex-config":
            # Codex takes MCP servers and the tool allow-list as config
            # overrides; its sandbox (in ``flags``) confines the shell.
            from .okuro_mcp import codex_read_only_overrides

            cmd.extend(codex_read_only_overrides(read_only_tools))
        elif extra_flags.get("mcp_config"):
            from .okuro_mcp import okuro_stdio_mcp_config

            cmd.extend([extra_flags["mcp_config"], str(okuro_stdio_mcp_config())])
        if read_only.get("allow_flag"):
            # `=` form: both flags are variadic and would swallow the prompt.
            cmd.append(f"--tools={','.join(builtins)}")
            cmd.append(
                f"{read_only['allow_flag']}="
                + ",".join(builtins + [prefix + t for t in read_only_tools])
            )

    # `tool` is the trimmed-for-speed superset of `isolated` (no MCP + no
    # CLAUDE.md/memory + no dynamic env). Mutually exclusive; tool wins.
    if tool:
        cmd.extend(provider.get("tool_flags", provider.get("isolated_flags", [])))
    elif isolated:
        cmd.extend(provider.get("isolated_flags", []))

    if model_flag and model:
        cmd.extend([model_flag, model])

    if system_prompt and extra_flags.get("system_prompt"):
        cmd.extend([extra_flags["system_prompt"], system_prompt])

    if mcp_config and extra_flags.get("mcp_config"):
        cmd.extend([extra_flags["mcp_config"], mcp_config])

    # Structured mode — the tool surface and the output contract are part of
    # the command, not a request in the prompt. `=` form only (see config).
    structured_flags = provider.get("structured_flags") or {}
    if allowed_tools is not None and structured_flags.get("tools"):
        cmd.append(f"{structured_flags['tools']}={','.join(allowed_tools)}")
    if scoped:
        # `=` form: the flag is variadic and would swallow the prompt.
        cmd.append(f"{scoped['allow_flag']}="
                   + ",".join(scoped["rule"].format(path=p) for p in read_scope))
    if json_schema and structured_flags.get("json_schema"):
        import json as _json
        cmd.append(f"{structured_flags['json_schema']}={_json.dumps(json_schema)}")

    # Image attachment for `flag`-mechanism providers. path-in-prompt
    # providers were handled upstream in invoke(); content-parts never
    # reaches this function (local-http takes the HTTP path).
    vision_block = provider.get("vision") or {}
    needs_separator = False
    if images and vision_block.get("mechanism") == "flag":
        from .vision import build_image_argv

        cmd.extend(build_image_argv(vision_block, images))
        needs_separator = bool(vision_block.get("needs_separator"))

    # A prompt that fits argv still goes to STDIN when it begins with '-': a
    # leading dash is parsed as an (unknown) option by the trailing-positional
    # CLIs (Claude/Codex) and as a stray flag value by prompt_flag CLIs (gemini).
    # stdin sidesteps option parsing entirely — the same path the E2BIG guard
    # uses. Fixes Resonance research bullets ("- fact… (source: url)") failing
    # claim extraction with `error: unknown option '- …'` (0 triples ingested).
    if len(prompt) > PROMPT_ARGV_LIMIT or prompt.lstrip().startswith("-"):
        return cmd, prompt

    if prompt_flag:
        cmd.extend([prompt_flag, prompt])
    else:
        if needs_separator:
            cmd.append("--")
        cmd.append(prompt)
    return cmd, None


# ---------------------------------------------------------------------------
# What this adapter can honour (okuro.bridge.params). Read from the SAME
# provider block build_command reads, so the table cannot drift from the
# command: a flag the block declares is applied, a flag it lacks is dropped.
# The contract test (tests/bridge/test_route_params.py) builds the real
# command for every shipped CLI provider and checks each verdict against it.
# ---------------------------------------------------------------------------

def _cli_flag(path: tuple[str, ...], what: str):
    """Applied when the provider block holds ``path`` (the flag build_command
    emits), else dropped."""
    def check(pid: str, cfg: dict, asked: dict):
        node: object = cfg
        for key in path:
            node = node.get(key) if isinstance(node, dict) else None
        return applied() if node else dropped(f"the {pid} CLI has no {what}")
    return check


def _cli_never(what: str):
    return lambda pid, cfg, asked: dropped(f"the {pid} CLI has no {what}")


def _cli_response_format(pid: str, cfg: dict, asked: dict):
    if (asked.get("response_format") == "json_schema" and asked.get("json_schema")
            and (cfg.get("structured_flags") or {}).get("json_schema")):
        return applied()  # --json-schema makes the answer schema-valid JSON
    return dropped(f"the {pid} CLI has no JSON mode for response_format="
                   f"{asked.get('response_format')!r}; only json_schema= on a CLI with a "
                   f"JSON-schema flag constrains its answer")


def _cli_json_schema(pid: str, cfg: dict, asked: dict):
    if not (cfg.get("structured_flags") or {}).get("json_schema"):
        return dropped(f"the {pid} CLI has no JSON-schema flag")
    if not asked.get("json_schema"):
        return dropped("an empty json_schema constrains nothing")
    return applied()


def _cli_tool(pid: str, cfg: dict, asked: dict):
    if cfg.get("tool_flags", cfg.get("isolated_flags")):  # build_command's own lookup
        return applied()
    return dropped(f"the {pid} CLI has no flags to strip agent context (MCP servers, "
                   f"memory files) for a tool-function call")


PARAM_SUPPORT = {
    "system_prompt": _cli_flag(("extra_flags", "system_prompt"), "system-prompt flag"),
    "temperature": _cli_never("temperature option (no sampling control at all)"),
    "response_format": _cli_response_format,
    "json_schema": _cli_json_schema,
    "tools": _cli_never("way to take function-calling tool specs"),
    "allowed_tools": _cli_flag(("structured_flags", "tools"),
                               "flag to set its built-in tool surface"),
    "tool": _cli_tool,
    "isolated": _cli_flag(("isolated_flags",), "flag to run without MCP servers"),
    "read_only_tools": _cli_flag(("read_only",), "read-only agent mode"),
    "images": _cli_flag(("vision",), "image input (no vision block)"),
    "condition": _cli_never("model conditioning (it runs on local models only)"),
    "thinking_tokens": _cli_flag(("thinking_env",), "thinking-budget control"),
}


def _usage_output_spec(provider: dict | None, cmd: list[str]) -> dict | None:
    """The provider's declared usage-reporting output mode, if this command
    can take it. None when the provider declares none, or when the caller
    already chose an output format (theirs wins; usage is then unknown)."""
    spec = (provider or {}).get("usage_output")
    if not isinstance(spec, dict) or not spec.get("flags"):
        return None
    if "--output-format" in cmd:
        return None
    return spec


def _parse_usage_envelope(fmt: str, stdout: str) -> tuple[dict | None, dict]:
    """``(envelope, usage)`` from a usage-reporting stdout.

    ``envelope`` is None when stdout is not the declared shape (an old CLI, a
    crash before the result was printed); usage is then all-null.
    """
    from .tracker import empty_usage, usage_from_claude_result

    if fmt != "claude-json":
        return None, empty_usage()
    import json as _json

    text = (stdout or "").strip()
    obj = None
    try:
        obj = _json.loads(text)
    except (ValueError, TypeError):
        # Tolerate stray lines before the envelope: take the last JSON line.
        for line in reversed(text.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    obj = _json.loads(line)
                except (ValueError, TypeError):
                    obj = None
                break
    if isinstance(obj, list):
        # Some CLI versions print the whole event list; the result is last.
        obj = next((e for e in reversed(obj)
                    if isinstance(e, dict) and e.get("type") == "result"), None)
    if not isinstance(obj, dict) or obj.get("type") != "result":
        return None, empty_usage()
    return obj, usage_from_claude_result(obj)


def _envelope_text(envelope: dict) -> tuple[str, object]:
    """The text a plain-stdout call returned before, plus structured output."""
    import json as _json

    structured = envelope.get("structured_output")
    if structured is not None:
        return _json.dumps(structured), structured
    result = envelope.get("result")
    return (result if isinstance(result, str) else ""), None


def _envelope_meta(envelope: dict | None) -> dict:
    """What the provider said about how its turn ENDED, for the incomplete
    check (okuro.bridge.incomplete): ``stop_reason`` (``max_tokens`` = cut
    off), ``api_error_status`` (529 = overloaded) and ``provider_is_error``
    (an error reported inside a clean exit). Empty when there is no envelope."""
    if not isinstance(envelope, dict):
        return {}
    meta: dict = {}
    if envelope.get("stop_reason"):
        meta["stop_reason"] = envelope["stop_reason"]
    if envelope.get("api_error_status") is not None:
        meta["api_error_status"] = envelope["api_error_status"]
    if envelope.get("is_error"):
        meta["provider_is_error"] = True
    return meta


def _spawn_env(provider: dict | None, env_overrides: dict | None = None) -> dict[str, str]:
    """The environment a provider CLI is spawned with — ONE definition for
    both spawn paths below.

    1. This process's env minus the provider's ``env_strip`` list and every
       ``CLAUDE*`` var (prevents nested-session detection).
    2. The provider's ``env_defaults`` where the env has no value yet
       (setdefault: a value the caller already has always wins). Context
       Relay puts agy's compaction point here.
    3. The spend guard's tags: the budget line this call is counted on
       (``okuro.bridge.spend_guard.spawn_tags``) — empty for a person's call.
    4. ``env_overrides`` on top.
    """
    env_strip = set(provider.get("env_strip", [])) if provider else set()
    from okuro.bridge import spend_guard
    from okuro.bridge.child_env import without_provider_credentials

    env = {
        k: v
        for k, v in without_provider_credentials(os.environ).items()
        if k not in env_strip and not k.startswith("CLAUDE")
    }
    for k, v in ((provider or {}).get("env_defaults") or {}).items():
        env.setdefault(k, v)
    for k in spend_guard.SPAWN_TAGS:  # never an inherited tag: this call's own line or none
        env.pop(k, None)
    env.update(spend_guard.spawn_tags())
    env.update(env_overrides or {})
    return env


def execute(
    cmd: list[str],
    provider_id: str,
    cwd: str | None = None,
    timeout: int = 300,
    resolved_binary: str | None = None,
    stdin_input: str | None = None,
    env_overrides: dict | None = None,
) -> dict:
    """Execute CLI command via subprocess.

    Token usage: when the provider declares ``usage_output`` (claude), the
    command runs in that output mode and the envelope is unwrapped, so
    ``output`` is the same text plain stdout carried before and the returned
    dict gains ``usage`` (:data:`okuro.bridge.tracker.USAGE_FIELDS`). Every
    other provider returns ``usage`` with all fields None — unknown, not 0.

    When ``resolved_binary`` is set, ``cmd[0]`` is replaced with that
    absolute path before spawn. This is the contract that lets cli_probe
    (SSOT for "where does the user's CLI live") flow through to actual
    execution. Without it, subprocess inherits the okuro process PATH,
    which often lacks the user's interactive-shell shims (volta, nvm,
    asdf, .npm-global) — surfaced as "Binary not found: gemini" on PDF
    upload even though the wizard's CLI status board reported gemini
    authenticated. Finding #15.

    ``stdin_input`` carries the prompt when ``build_command`` decided it
    was too large to fit in argv (see :data:`PROMPT_ARGV_LIMIT`).
    """
    provider = get_provider(provider_id)
    env = _spawn_env(provider, env_overrides)

    if resolved_binary:
        cmd = [resolved_binary, *cmd[1:]]

    from .tracker import empty_usage

    # agy while the install has it switched off (Google's terms): answered in
    # the standard dict, never spawned. invoke() refuses a named antigravity
    # earlier; this is the backstop for every other caller of execute().
    from okuro.system import agy_terms

    off = agy_terms.refusal(cmd, provider=provider_id)
    if off:
        return {"success": False, "output": "", "error": off, "duration": 0.0,
                "usage": empty_usage(), "switched_off": True}

    usage_spec = _usage_output_spec(provider, cmd)
    if usage_spec is not None:
        # Appended after the prompt, as execute_streaming appends its own
        # output flags: the CLI parses options after the positional.
        cmd = cmd + list(usage_spec["flags"])

    # bridge_invoke on behalf of a task agent spawns a task agent: okuro's
    # own code is read-only for it too.
    from okuro.orchestrator.product_guard import caller_marker, guard_argv

    cmd = guard_argv(cmd, caller_marker())

    start_time = time.time()

    # Serialize codex (single-account, spawn-per-turn) bridge spawns; no-op
    # for claude/gemini. Acquired OUTSIDE the try so a failure to spawn still
    # releases in the finally only when actually held.
    _slot = _acquire_spawn_slot(provider_id)
    try:
        proc = subprocess.run(
            cmd,
            input=stdin_input,
            # When the prompt rides argv (stdin_input is None), the child's
            # stdin would otherwise inherit the parent's fd. codex exec then
            # prints "Reading additional input from stdin..." and BLOCKS on it
            # unless that fd is already EOF/closed — so a codex bridge_invoke
            # (the M3 reviewer's critic + scorer) hangs to the timeout whenever
            # the parent stdin is a live pipe rather than /dev/null. DEVNULL
            # gives the child immediate EOF. Harmless for claude/gemini (they
            # don't read stdin with a positional prompt). When stdin_input is
            # set, subprocess.run owns stdin (PIPE) to deliver it — leave it.
            stdin=(subprocess.DEVNULL if stdin_input is None else None),
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd or os.getcwd(),
            env=env,
        )
        duration = time.time() - start_time

        stdout = proc.stdout
        stderr = proc.stderr or ""
        usage = empty_usage()
        structured = None
        meta: dict = {}
        if usage_spec is not None:
            envelope, usage = _parse_usage_envelope(usage_spec.get("format", ""), stdout)
            if envelope is not None:
                stdout, structured = _envelope_text(envelope)
                meta = _envelope_meta(envelope)
                if proc.returncode != 0 and not stderr and stdout:
                    # The CLI reports its own error inside the envelope.
                    stderr = stdout

        if proc.returncode == 0:
            out = {
                "success": True,
                "output": stdout,
                "duration": round(duration, 2),
                "error": None,
                "usage": usage,
                **meta,
            }
            if structured is not None:
                out["structured"] = structured
            return out
        return {
            "success": False,
            "output": stdout or stderr,
            "duration": round(duration, 2),
            "error": f"Exit code {proc.returncode}: {stderr[:500] if stderr else ''}",
            "usage": usage,
            **meta,
        }

    except subprocess.TimeoutExpired:
        return {
            "success": False, "output": "", "error": f"Timed out after {timeout}s",
            "duration": round(time.time() - start_time, 2), "usage": empty_usage(),
        }
    except FileNotFoundError:
        return {
            "success": False, "output": "", "error": f"Binary not found: {cmd[0]}",
            "duration": 0.0, "usage": empty_usage(),
        }
    except Exception as e:
        return {
            "success": False, "output": "", "error": str(e),
            "duration": round(time.time() - start_time, 2), "usage": empty_usage(),
        }
    finally:
        if _slot is not None:
            _slot.release()


def execute_streaming(
    cmd: list[str],
    provider_id: str,
    cwd: str | None = None,
    timeout: int = 300,
    resolved_binary: str | None = None,
    stdin_input: str | None = None,
    activity_sink: "Path | None" = None,
    subtask_id: str | None = None,
    role: str | None = None,
    env_overrides: dict | None = None,
) -> dict:
    """Streaming variant of `execute` — pipes each stdout line into the
    task's `.activity.jsonl` as it arrives.

    Used by the M3 reviewer (Critic + Scorer) so multi-minute LLM calls
    are visible in the activity feed instead of silent until completion.
    Falls back to the non-streaming `execute()` for providers other than
    claude (others don't speak --output-format stream-json).

    activity_sink: path to `.activity.jsonl` (the task dir's existing
    file). subtask_id + role are tagged onto every emitted row so the
    UI groups them with the right card/panel — e.g. subtask_id =
    'reviewer:phase1:critic', role = 'critic'.
    """
    if activity_sink is None or provider_id != "claude":
        return execute(cmd, provider_id, cwd=cwd, timeout=timeout,
                       resolved_binary=resolved_binary, stdin_input=stdin_input,
                       env_overrides=env_overrides)

    import json as _json
    from datetime import datetime as _dt
    provider = get_provider(provider_id)
    env = _spawn_env(provider, env_overrides)
    if resolved_binary:
        cmd = [resolved_binary, *cmd[1:]]

    # Inject claude streaming flags if not already present.
    if "--output-format" not in cmd:
        cmd = cmd + ["--output-format", "stream-json", "--verbose"]

    start_time = time.time()
    try:
        af = open(activity_sink, "a") if activity_sink else None
    except OSError:
        af = None

    def _emit(row: dict) -> None:
        if af is None:
            return
        if subtask_id is not None:
            row["subtask_id"] = subtask_id
        if role is not None:
            row["role"] = role
        from okuro.keyring.redact import redact  # no secret value in activity

        try:
            af.write(_json.dumps(redact(row)) + "\n")
            af.flush()
        except OSError:
            pass

    _emit({"ts": _dt.utcnow().isoformat(), "type": "subtask_start",
           "cmd": (cmd[0] or "").split("/")[-1] if cmd else ""})
    from okuro.orchestrator.product_guard import caller_marker, guard_argv

    cmd = guard_argv(cmd, caller_marker())

    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            stdin=subprocess.PIPE if stdin_input else None,
            text=True, cwd=cwd or os.getcwd(), env=env,
            start_new_session=True,
        )
        if stdin_input and proc.stdin:
            try:
                proc.stdin.write(stdin_input)
                proc.stdin.close()
            except (OSError, BrokenPipeError):
                pass

        all_stdout: list[str] = []
        # Accumulate the model's final assistant text across stream-json
        # events so callers (decomposer.parse_plan, critic + scorer
        # parsers) receive the same concatenated text the non-streaming
        # `execute()` path returned before. Without this the streaming
        # path returned raw stream-json envelopes, which yaml/json
        # parsers downstream silently fail to parse.
        text_chunks: list[str] = []
        # The CLI's own final answer (the `result` event). Preferred over the
        # concatenated chunks: those join every turn's text with no separator,
        # so a preamble from turn 1 prefixed the answer from turn 3.
        final_result: str | None = None
        structured: object = None
        result_event: dict | None = None
        deadline = start_time + timeout
        try:
            for line in iter(proc.stdout.readline, ""):
                if not line:
                    break
                all_stdout.append(line)
                # Lazy import — avoid cycle with dispatcher when executor
                # is imported during cold-start.
                try:
                    from okuro.orchestrator.dispatcher import _normalize_event_claude as _norm  # type: ignore
                    obj = _json.loads(line)
                    row = _norm(obj)
                    if row:
                        _emit(row)
                    if isinstance(obj, dict) and obj.get("type") == "result":
                        result_event = obj
                        if isinstance(obj.get("result"), str):
                            final_result = obj["result"]
                        if obj.get("structured_output") is not None:
                            structured = obj["structured_output"]
                    if isinstance(obj, dict) and obj.get("type") == "assistant":
                        for block in obj.get("message", {}).get("content", []) or []:
                            if block.get("type") == "text":
                                txt = block.get("text") or ""
                                if txt:
                                    text_chunks.append(txt)
                except Exception:
                    pass
                if time.time() > deadline:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                    raise subprocess.TimeoutExpired(cmd, timeout)
        finally:
            try:
                proc.stdout.close()  # type: ignore[union-attr]
            except Exception:
                pass

        try:
            stderr = (proc.stderr.read() if proc.stderr else "") or ""
        except Exception:
            stderr = ""
        proc.wait(timeout=10)
        duration = time.time() - start_time
        if structured is not None:
            stdout_full = _json.dumps(structured)
        elif final_result:
            stdout_full = final_result
        else:
            stdout_full = "".join(text_chunks) if text_chunks else "".join(all_stdout)
        from .tracker import empty_usage, usage_from_claude_result

        # The activity row for this call is already written by _emit (the
        # normalized result event); usage here feeds usage.jsonl only.
        usage = (usage_from_claude_result(result_event)
                 if result_event is not None else empty_usage())
        meta = _envelope_meta(result_event)
        if proc.returncode == 0:
            out = {"success": True, "output": stdout_full,
                   "duration": round(duration, 2), "error": None,
                   "usage": usage, "activity_written": True, **meta}
            if structured is not None:
                out["structured"] = structured
            return out
        return {"success": False, "output": stdout_full or stderr,
                "duration": round(duration, 2),
                "error": f"Exit code {proc.returncode}: {stderr[:500]}",
                "usage": usage, "activity_written": True, **meta}

    except subprocess.TimeoutExpired:
        return {"success": False, "output": "",
                "error": f"Timed out after {timeout}s",
                "duration": round(time.time() - start_time, 2)}
    except FileNotFoundError:
        return {"success": False, "output": "",
                "error": f"Binary not found: {cmd[0]}", "duration": 0.0}
    except Exception as e:
        return {"success": False, "output": "", "error": str(e),
                "duration": round(time.time() - start_time, 2)}
    finally:
        if af is not None:
            try:
                af.close()
            except Exception:
                pass
