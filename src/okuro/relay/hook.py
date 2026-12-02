# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Context Relay hook adapter — provider stdin in, provider-shaped stdout out.
# index: imports | def _emit_context | def _claude_or_codex | def _antigravity | def _cursor | def run | def main
# AGENT_HEADER_END -->
"""One entry point for every provider's relay hook.

    python -m okuro.relay.hook <provider> <event>   < hook-json-on-stdin

Providers and events wired by the installers:

=============  =======================================  ====================
provider       events                                   output channel
=============  =======================================  ====================
claude-code    PostToolUse, UserPromptSubmit,           hookSpecificOutput.
               SessionStart(compact), PreCompact        additionalContext;
                                                        PreCompact: stdout
                                                        steers the summary,
                                                        exit 2 blocks
codex          PostToolUse, UserPromptSubmit,           hookSpecificOutput.
               SessionStart(compact), PreCompact        additionalContext;
                                                        PreCompact: only a
                                                        systemMessage (UI)
antigravity    PreInvocation                            injectSteps[].
                                                        ephemeralMessage
cursor         preCompact, postToolUse                  preCompact:
                                                        user_message (UI);
                                                        postToolUse:
                                                        additional_context
=============  =======================================  ====================

Codex and Cursor read no model context at their compact event, so there the
relay only records the compaction and tells the USER when no checkpoint was
saved for the context being compacted. Codex never gets continue:false (owner
decision D1: a PreCompact stop aborts its whole turn).

Contract with the host: NEVER fail the agent. Any error -> exit 0 with no
output (agy: ``{}``). ``OKURO_RELAY_DISABLE=1`` turns every hook into a no-op.

Claude Code SUBAGENTS compact on their own windows, so each is a relay session
of its own (``engine.subagent_session``), read from its own transcript
(``transcript.claude_subagent_path``). Measured 2026-11-27 (Claude Code
2.1.332): a subagent's PostToolUse, PreCompact, SessionStart(compact) and
PostCompact all fire with ``agent_id`` and the PARENT's session_id and
transcript_path, and a PostToolUse additionalContext reaches the subagent. Its
PreCompact only steers, never holds (unmeasured for a subagent). Codex
subagent events stay ignored: no codex subagent payload has been measured.
"""

from __future__ import annotations

import json
import os
import re
import sys

from okuro.relay import engine, transcript

#: A subagent id as Claude Code writes it (hex, or a teammate's name-hex).
_AGENT_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _emit_context(event: str, text: str | None) -> None:
    if text:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": event, "additionalContext": text}}))


def _claude_or_codex(provider: str, event: str, data: dict) -> int:
    sid = str(data.get("session_id") or "")
    if not sid:
        return 0
    path, reader = data.get("transcript_path"), None
    agent = str(data.get("agent_id") or "")
    if agent:
        if provider != "claude-code" or not _AGENT_ID_RE.fullmatch(agent):
            return 0  # codex subagents: no payload measured yet
        path = transcript.claude_subagent_path(path, sid, agent)
        sid, reader = engine.subagent_session(sid, agent), "claude-code/subagent"
    state = engine.observe(provider, sid, path, model=data.get("model"), reader=reader)
    rc = 0
    if event == "SessionStart":
        if data.get("source") == "compact":
            engine.announce_compaction(state)
            _emit_context(event, engine.rehydrate(provider, state, force=True))
    elif event == "PreCompact" and provider == "codex":
        notice = engine.compaction_notice(provider, state)
        if notice:
            print(json.dumps({"systemMessage": notice}))
    elif event == "PreCompact":
        out = engine.precompact(provider, sid, state, trigger=data.get("trigger") or "auto",
                                allow_block=not agent)
        if out.block:
            sys.stderr.write(out.block + "\n")
            rc = 2
        elif out.steer:
            print(out.steer)
    elif event in ("PostToolUse", "UserPromptSubmit"):
        _emit_context(event, engine.rehydrate(provider, state)
                      or engine.nudge(provider, sid, state))
    engine.save_state(provider, sid, state)
    return rc


def _antigravity(event: str, data: dict) -> int:
    out: dict = {}
    sid = str(data.get("conversationId") or "")
    if event == "PreInvocation" and sid:
        state = engine.observe("antigravity", sid, data.get("transcriptPath"),
                               model=data.get("modelName"))
        text = engine.rehydrate("antigravity", state) or engine.nudge("antigravity", sid, state)
        engine.save_state("antigravity", sid, state)
        if text:
            out = {"injectSteps": [{"ephemeralMessage": text}]}
    print(json.dumps(out))
    return 0


def _cursor(event: str, data: dict) -> int:
    """Cursor: preCompact is observational (its payload carries the sizes okuro
    has no Cursor transcript parser for); the next postToolUse carries the
    reload pointer to the model as additional_context."""
    out: dict = {}
    sid = str(data.get("conversation_id") or data.get("session_id") or "")
    if event in ("preCompact", "postToolUse") and sid:
        state = engine.observe("cursor", sid, data.get("transcript_path"), model=data.get("model"))
        if event == "preCompact":
            notice = engine.compaction_notice("cursor", state)
            engine.compacted(state, context_tokens=data.get("context_tokens"),
                             window=data.get("context_window_size"),
                             manual=data.get("trigger") == "manual", provider="cursor")
            if notice:
                out = {"user_message": notice}
        else:
            text = engine.rehydrate("cursor", state)
            if text:
                out = {"additional_context": text}
        engine.save_state("cursor", sid, state)
    print(json.dumps(out))
    return 0


def run(provider: str, event: str, raw: str) -> int:
    if os.environ.get("OKURO_RELAY_DISABLE") == "1":
        if provider in ("antigravity", "cursor"):
            print("{}")
        return 0
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    # Claude and Codex name the event in the payload, so one installed script
    # can serve every registration; an explicit argv event wins.
    event = event or str(data.get("hook_event_name") or "")
    if provider == "antigravity":
        return _antigravity(event, data)
    if provider == "cursor":
        return _cursor(event, data)
    if provider in ("claude-code", "codex"):
        return _claude_or_codex(provider, event, data)
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        return 0
    provider, event = argv[0], (argv[1] if len(argv) > 1 else "")
    try:
        raw = sys.stdin.read()
    except Exception:
        raw = ""
    try:
        return run(provider, event, raw)
    except Exception:
        # Never break the agent. The relay is advisory except the one-shot
        # PreCompact hold, and that path returns before anything can raise.
        if provider in ("antigravity", "cursor"):
            print("{}")
        return 0


if __name__ == "__main__":
    sys.exit(main())
