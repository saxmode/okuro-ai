# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Isolated renders — the one way to run a model call that writes FOR someone other than the owner, with none of the owner's harness context (CLAUDE.md, output style, hooks, MCP, thinking settings).
# index: imports | OWNER_CONTEXT_PARAMS | def invoke_isolated
# AGENT_HEADER_END -->
"""Isolated renders: text addressed to someone other than the owner.

THE CLASS (measured 2026-10-29, okuro main fd465f6e9, report 3d8af417 F4).
A plain ``invoke(prompt, capability=...)`` on the claude CLI runs with only
``-p --permission-mode bypassPermissions --no-session-persistence``, so the
spawned CLI loads the OWNER's Claude Code harness: the user CLAUDE.md, the
user settings (output style "bullets, tables, lead with answer", thinking
and effort level), the UserPromptSubmit hook that injects the owner's reader
profile, the Stop hooks, and every MCP server. person_translate read a median
40,436 input tokens for a ~600-token prompt, and a neutral recipient received
the owner's house shape (bullet ratio 0.63-0.67 from a prose source).

THE CONTRACT. Every render addressed to a third party — a translation for a
recipient, a blind-check variant, a delivery script — goes through
:func:`invoke_isolated`. It is ``invoke(tool=True, system_prompt=...)``:

* ``tool_flags``: ``--strict-mcp-config`` (no MCP), ``--setting-sources ""``
  (no CLAUDE.md, no user/project settings — so no output style, no hooks, no
  thinking/effort preference), ``--exclude-dynamic-system-prompt-sections``
  (no machine/git/memory blocks), ``--no-chrome``;
* an empty built-in tool surface (``--tools=``) and, unless the caller passes a
  ``thinking_tokens`` budget, thinking off — invoke()'s tool mode. A budget does
  not reopen the owner's context: it is a number on the call, not a setting
  file. It is never read from the process environment, which another thread
  may have set for its own call;
* a REQUIRED ``system_prompt``, which replaces the CLI's default agent prompt
  (otherwise the render is written under Claude Code's coding-agent persona).
  The v2 guarantees and the universal floor live in it, so a route without a
  system prompt would also lose those.

FAIL CLOSED. ``tool`` and ``system_prompt`` are passed as ``require=``: a route
that cannot honour them (codex and antigravity today) is skipped for one that
can, or the call is refused before anything spawns — a recipient gets no text
rather than a text written inside the owner's harness without the guarantees.
The result is then ``success: False`` with ``cannot_honour`` and
``isolation.refused``; every caller already treats that as a failed render.
"""

from __future__ import annotations

import importlib
import logging

log = logging.getLogger(__name__)

#: The invoke() parameters that carry the isolation. A route that drops any of
#: them ran the render inside some agent context it was meant to be free of.
OWNER_CONTEXT_PARAMS = ("tool", "system_prompt")

# Parameters that would re-open the context isolation closes (an agent tool
# surface, okuro MCP for a read-only agent) or contradict it.
_REFUSED = ("tool", "isolated", "read_only_tools", "allowed_tools")


def invoke_isolated(
    prompt: str,
    *,
    system_prompt: str,
    capability: str | None = None,
    provider: str | None = None,
    thinking_tokens: int | None = None,
    **kwargs,
) -> dict:
    """Run a third-party render with no owner context. See the module doc.

    ``system_prompt`` is required and must be non-empty. ``thinking_tokens``
    sets the thinking budget (default: off). Every other invoke() parameter passes through except the ones
    that would undo the isolation (``tool``, ``isolated``, ``read_only_tools``,
    ``allowed_tools``); a caller's ``require`` is extended, never replaced.

    Returns invoke()'s result plus ``isolation``: ``{"honoured": bool | None,
    "dropped": [...], "refused": bool}``. A route that could not strip the
    owner's context is refused (``success`` False, no output) — never rendered.
    ``honoured`` is None only when the result carries no route report.
    """
    if not (system_prompt or "").strip():
        raise ValueError("invoke_isolated needs a system_prompt: without one the "
                         "CLI's default agent prompt writes the render")
    clash = [k for k in _REFUSED if k in kwargs]
    if clash:
        raise TypeError(f"invoke_isolated sets the tool surface itself; got {clash}")
    extra = kwargs.pop("require", None) or ()
    extra = (extra,) if isinstance(extra, str) else tuple(extra)
    require = tuple(dict.fromkeys((*OWNER_CONTEXT_PARAMS, *extra)))
    if thinking_tokens is not None:
        kwargs["thinking_tokens"] = thinking_tokens

    # Resolved at call time so a test that patches okuro.bridge.invoke.invoke
    # (the convention across tests/) intercepts this call too.
    invoke = importlib.import_module("okuro.bridge.invoke").invoke
    # Keyword prompt: the test fakes across tests/ take it either way.
    result = invoke(prompt=prompt, capability=capability, provider=provider,
                    system_prompt=system_prompt, tool=True, require=require, **kwargs)

    if isinstance(result, dict):
        rep = result.get("params")
        refused = [p for p in result.get("cannot_honour") or [] if p in OWNER_CONTEXT_PARAMS]
        dropped = [p for p in OWNER_CONTEXT_PARAMS
                   if isinstance(rep, dict) and p in (rep.get("dropped") or [])]
        lost = sorted(set(refused) | set(dropped))
        if lost and result.get("success"):
            # Belt and braces: a route that rendered without the isolation is
            # never delivered, whatever reported it.
            result.update(success=False, output="",
                          error=f"isolated render refused: {result.get('provider')} "
                                f"cannot apply {', '.join(lost)}")
        honoured = (not lost) if (isinstance(rep, dict) or refused) else None
        result["isolation"] = {"honoured": honoured, "dropped": lost, "refused": bool(lost)}
        if lost:
            log.error("isolated render refused on %s/%s: it cannot apply %s",
                      result.get("provider"), result.get("model"), ", ".join(lost))
    return result
