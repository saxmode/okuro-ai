# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The hook-spec registry. Every okuro hook declared once (intent, neutral core, event kind, tool class,
#   tier, substrate fallback); the per-provider emission table (emitted on a named seam, or declared no-seam with
#   the substrate fallback that carries it there); the thin script each emission installs; and the payload shims
#   that map each provider's input onto the neutral core and the core's verdict onto the provider's contract.
# index:
#   EVENT_KINDS / TIERS
#   class HookSpec / SPECS / TOOL_GATES / spec
#   class EventCapability
#   class Emission / class NoSeam / EMISSIONS / emissions_for / entries / emission / emission_list / iter_emissions
#   scripts_for / CLAUDE_ONLY_GUARD / claude_only / render_emission
#   UNREGISTERED_CLAUDE_HOOKS
#   def render_script
#   tool-gate shims (_tool_call, _answer_pre_tool, _tool_gate_hook)
#   per-turn profile + Context Relay shims (_turn_profile_hook, _relay_hook)
#   behaviour-rule warning shim (_tool_output, _post_tool_call, _rule_warn_hook)
#   def run_hook                      (what every installed emitter calls)
#   def claude_transcript / codex_transcript
# AGENT_HEADER_END -->
"""One hook-spec registry: same spec, different emitter, for every provider.

WHY (owner decision 2026-11-24, option A; plan d363dfbf, analysis e052cf03, provider matrix 4ece2788). Owner rule
385064c9: no hook in one provider for something every agent must get; per-provider hooks are generated from one
neutral core for every adapter. Tier rule 932d561d: the substrate carries invariants, native hooks only accelerate.
Before this module the adapter layer had the pattern twice (``_gate_contract``, ``keyring.agent_deny``) and applied
it to 2 of 13 hooks; the subagent contract's two hooks existed on Claude Code only.

THREE TABLES, one place each:

  SPECS       what okuro wants to hold, provider-blind: the intent, the neutral core (a callable in okuro that
              decides), the lifecycle moment (event kind), what a tool matcher must select when the moment is gated
              as a tool call, the tier, and the substrate fallback that carries the invariant where no seam exists.
  EMISSIONS   per provider, per spec: the seam it is emitted on (event kind + native event + matcher + script
              name), or a NoSeam declaration naming the fallback. A provider absent here emits nothing, and the
              parity ratchet (tests/providers/test_hook_registry.py) fails for it.
  capability  per provider, per event kind: can it block, the contract shim, provenance. It lives with each
              adapter (``ProviderAdapter.event_capabilities``) because it is a fact about the provider, not about
              okuro; the ratchet checks every emission lands on a seam that can carry it.

THE EMITTED SCRIPT is a thin shim: shebang baked to okuro's interpreter, one import, one call to :func:`run_hook`.
The payload shapes and the deny/continue contracts live HERE, as importable functions, so they are unit-tested in
process and the installed file never needs editing. Any failure to import or run lets the action through, in the
form the provider reads as "allow" (agy reads a missing decision as deny; Cursor blocks on invalid JSON).
Hooks that predate the registry (tool gates, per-turn profile, Context Relay, the nested-agent bootstrap gate) are
declared here too, with their existing self-contained ``body`` and, where the provider's config shape must not move
(Codex trust hashes, agy hook names), ``adapter_installed``: the registry owns their names, events and matchers.
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass

#: The lifecycle moments a spec can bind to; every adapter declares a capability for each one.
EVENT_KINDS: tuple[str, ...] = (
    "session_start", "pre_turn", "pre_tool", "post_tool", "stop", "subagent_start", "subagent_stop", "pre_compact",
)

#: Tier rule 932d561d. SUBSTRATE may carry an invariant alone; an ACCELERATOR is a native hook that only speeds up
#: what the substrate already holds; ADVISORY is instruction text and carries nothing.
SUBSTRATE, ACCELERATOR, ADVISORY = "substrate-carried", "native-accelerator", "advisory"
TIERS: tuple[str, ...] = (SUBSTRATE, ACCELERATOR, ADVISORY)


@dataclass(frozen=True)
class HookSpec:
    """One okuro hook, provider-blind."""

    id: str
    intent: str
    #: ``module:function`` — the neutral callable every emitter hands its payload to.
    core: str
    #: The lifecycle moment the spec protects (one of EVENT_KINDS).
    event: str
    #: What a ``pre_tool`` matcher must select when the moment is gated as a tool call; None when it never is.
    tool_class: str | None
    tier: str
    #: What carries the invariant on a provider with no seam for it.
    substrate_fallback: str
    #: True when the spec must REFUSE (a spawn, a stop); the seam's capability must then say ``can_block``.
    blocking: bool = True
    #: Event kinds allowed to carry it; empty = only ``event``.
    seams: tuple[str, ...] = ()
    #: True when the spec must put text in front of the MODEL; at least one of its emissions per provider must
    #: then ride a seam whose capability says ``can_inject``.
    injects: bool = False

    def eligible_seams(self) -> tuple[str, ...]:
        return self.seams or (self.event,)

    def core_callable(self):
        import importlib

        module, _, name = self.core.partition(":")
        return getattr(importlib.import_module(module), name)


SUBAGENT_BRIEF = "subagent-brief"
SUBAGENT_CLOSEOUT = "subagent-closeout"
CHECK_SYSTEM = "check-system"
CHECK_STORE = "check-store"
CHECK_GREP = "check-grep"
CHECK_READ = "check-read"
CHECK_GIT_STASH = "check-git-stash"
TURN_PROFILE = "turn-profile"
CONTEXT_RELAY = "context-relay"
SUBAGENT_BOOTSTRAP = "subagent-bootstrap"
RULE_WARN = "rule-warn"

#: The tool gates, in the order Claude Code's PreToolUse matchers have always been registered.
TOOL_GATES: tuple[str, ...] = (CHECK_GREP, CHECK_SYSTEM, CHECK_STORE, CHECK_GIT_STASH, CHECK_READ)

_SHELL = "shell: the tool that runs a shell command"
_GATES = "okuro.sense.providers._gate_contract"

SPECS: tuple[HookSpec, ...] = (
    HookSpec(
        id=SUBAGENT_BOOTSTRAP,
        intent="a nested agent reaches okuro's tools only after its own bootstrap; the okuro server learns which "
               "agent makes each call",
        # The gate decides in its self-contained body; this is the okuro side that reads what it publishes.
        core="okuro.sense.session_state:caller_identity_path",
        event="pre_tool",
        tool_class="okuro's MCP tools (mcp__okuro__*) called from inside a nested agent",
        tier=ACCELERATOR,
        substrate_fallback="the subagent protocol in every instruction file (a subagent bootstraps itself) + "
                           "mcp_middleware's A8 gate, which covers the top-level session only",
    ),
    HookSpec(
        id=TURN_PROFILE,
        intent="the profile's style-critical rules are in front of the model before it drafts each answer",
        # The emitters read this builder's output from ~/.okuro/profile-turn-context.txt, which every adapter's
        # install_hooks() refreshes: one text for every provider.
        core="okuro.sense.providers._profile_compliance:build_profile_turn_context",
        event="pre_turn",
        tool_class=None,
        tier=ACCELERATOR,
        substrate_fallback="the profile in each provider's instruction file and system-tier channel (output "
                           "style, developer_instructions, Always-On block, rules file) + the [okuro·rules] "
                           "prefix on okuro MCP results",
        blocking=False,
        injects=True,
        # session_start carries it once per session where no pre-turn event can inject (Cursor).
        seams=("pre_turn", "session_start"),
    ),
    HookSpec(
        id=CONTEXT_RELAY,
        intent="no work is lost to a context compaction: the agent is asked for a session_checkpoint before it, "
               "the compaction is steered or recorded where the provider lets a hook see it, and the agent is "
               "pointed to bootstrap(resume=...) after it",
        core="okuro.relay.hook:run",
        event="pre_compact",
        tool_class=None,
        tier=ACCELERATOR,
        substrate_fallback="the Context Relay rule in each provider's instruction file + session_checkpoint and "
                           "bootstrap(resume=...) on okuro's MCP server",
        blocking=False,
        injects=True,
        seams=("post_tool", "pre_turn", "pre_compact", "session_start"),
    ),
    HookSpec(
        id=SUBAGENT_BRIEF,
        intent="a work subagent is spawned only with a complete okuro brief, and RE-TASKING an existing agent is a "
               "spawn (owner decision 2026-11-28, batch 2 #10 A); an incomplete brief is refused with the missing "
               "fields and the fill-in template",
        core="okuro.sense.brief_contract:gate_spawn",
        event="subagent_start",
        tool_class="subagent spawn or re-task: the tool a provider starts a subagent through, or gives an existing "
                   "one a new task through, whose text is the brief",
        tier=ACCELERATOR,
        substrate_fallback="brief check at subagent bootstrap + okuro dispatch (orchestrator, coding_agent_run, "
                           "local_agent_run, handover)",
        seams=("subagent_start", "pre_tool"),
    ),
    HookSpec(
        id=SUBAGENT_CLOSEOUT,
        intent="a work subagent ends with the okuro closeout block; a stop without it is asked for it once, "
               "never twice",
        core="okuro.sense.closeout:gate_return",
        event="subagent_stop",
        tool_class=None,
        tier=ACCELERATOR,
        substrate_fallback="session_closeout + provisional closeout reconciler",
        # A provider with no subagent-stop event may carry it on its Stop when that fires inside the subagent's own
        # conversation (Antigravity, measured 2026-11-28).
        seams=("subagent_stop", "stop"),
    ),
    # The tool gates (WP4, plan d363dfbf). A native tool call never reaches okuro's MCP server, so no substrate can
    # refuse it: the pre-tool seam is the only enforcement point, and the bootstrap tool-routing table carries the
    # same route as instruction. Each decision is ONE definition in _gate_contract, spliced into the self-contained
    # Claude Code / Cursor scripts and executed in process by the cores named here.
    HookSpec(
        id=CHECK_SYSTEM,
        intent="a shell read of system state (nvidia-smi, docker ps, df -h, ...) goes to the sysinfo tools; routes "
               "compiled from the tool_routing contract",
        core=f"{_GATES}:system_state_gate",
        event="pre_tool",
        tool_class=_SHELL,
        tier=ACCELERATOR,
        substrate_fallback="none: client-side action (the bootstrap tool-routing table states the sysinfo route)",
    ),
    HookSpec(
        id=CHECK_STORE,
        intent="a direct read of okuro's store goes to the typed MCP tool; operational work on the file passes",
        core=f"{_GATES}:store_gate",
        event="pre_tool",
        tool_class=_SHELL,
        tier=ACCELERATOR,
        substrate_fallback="none: client-side action (the bootstrap tool-routing table names the typed store "
                           "tools)",
    ),
    HookSpec(
        id=CHECK_GREP,
        intent="a code hunt in a cortex-indexed tree goes to cortex first; grep is the sanctioned fallback once "
               "cortex was tried",
        core=f"{_GATES}:hunt_gate",
        event="pre_tool",
        tool_class="code search: a shell tree hunt (grep -r, rg, find -name) and a provider's own search tool",
        tier=ACCELERATOR,
        substrate_fallback="after the fact: the codebase-intel detector at trace ingest, every provider",
    ),
    HookSpec(
        id=CHECK_READ,
        intent="a whole-file read of a large source file in a cortex-indexed tree goes to cortex_read_header + "
               "cortex_read_section",
        core=f"{_GATES}:read_gate",
        event="pre_tool",
        tool_class="file read: a provider's own read-file tool (a shell `cat` is ungated on every provider)",
        tier=ACCELERATOR,
        substrate_fallback="none: client-side action (the bootstrap tool-routing table names cortex_read_header)",
    ),
    HookSpec(
        id=CHECK_GIT_STASH,
        intent="git stash pop/apply/branch is refused in a repo whose stash stack every worktree shares; an entry "
               "named by commit id and OKURO_ALLOW_STASH pass",
        core=f"{_GATES}:git_stash_gate",
        event="pre_tool",
        tool_class=_SHELL,
        tier=ACCELERATOR,
        substrate_fallback="the okuro git guard refuses NEW stash entries on every provider; applying an existing "
                           "one is a client-side action",
    ),
    # Owner decision 2026-11-28 (default B for todos 0ba621ed, 430781c5; option C of todo 0d1f6f35): the behaviour
    # detectors of okuro.trace.rule_detectors also WARN the agent in session. Program-agnostic: a shell result
    # that lists files under an indexed tree before any cortex call is a hunt whatever program printed it.
    HookSpec(
        id=RULE_WARN,
        intent="an agent is told in session when its own trace breaks a behaviour rule — a shell result listing "
               "files under a cortex-indexed tree before any cortex call; a coordinator message that grew a running "
               "agent's working set; a warning, never a refusal",
        core="okuro.trace.rule_detectors:live_warning",
        event="post_tool",
        tool_class=None,
        tier=ACCELERATOR,
        substrate_fallback="the rule detectors at trace ingest (okuro.trace.rule_detectors.run, every claude-code "
                           "session incl. subagents; log ~/.okuro/rule-findings.jsonl)",
        blocking=False,
        injects=True,
    ),
)

_SPECS_BY_ID = {s.id: s for s in SPECS}


def spec(spec_id: str) -> HookSpec:
    return _SPECS_BY_ID[spec_id]


@dataclass(frozen=True)
class EventCapability:
    """What one provider can do at one event kind. ``native`` None = the provider has no event there."""

    native: str | None
    can_block: bool
    #: The deny / continue / context shape the provider reads, in its own words.
    contract: str | None
    #: Where the claim comes from: M measured, D documented, U unverified, with the source and date.
    provenance: str
    #: Further native events of the same kind (Cursor gates the shell on ``beforeShellExecution`` beside
    #: ``preToolUse``).
    also: tuple[str, ...] = ()
    #: True when a hook's output there reaches the MODEL as context (a user-facing message does not count).
    can_inject: bool = False


@dataclass(frozen=True)
class Emission:
    """A spec emitted on one provider: the seam, the native registration, the installed script."""

    spec: str
    provider: str
    #: The event kind actually carrying it (a spawn may ride ``pre_tool`` on the spawn tool).
    seam: str
    native_event: str
    #: The provider's matcher; "" or None = every occurrence of the event.
    matcher: str | None
    filename: str
    #: ``module:ATTR`` naming a SELF-CONTAINED script to install instead of the thin :func:`render_script` shim: a
    #: zero-arg callable returning it, or the str itself; ``__OKURO_PYTHON__`` becomes okuro's interpreter. Used
    #: where a script predates the registry and its bytes are part of the contract (Claude Code's tool gates: no
    #: okuro import on the hot path of every Bash call; the per-turn and relay hooks) or one script carries several
    #: specs (Cursor's shell gate). Several emissions may name the same file; it is written once.
    body: str | None = None
    #: True when the adapter's own installer writes the provider config for it, not the generic registry
    #: installer: the config shape it already had (Codex command string = its trust hash, agy hook name) is
    #: kept. The registry still names its script, event and matcher.
    adapter_installed: bool = False


@dataclass(frozen=True)
class NoSeam:
    """A spec this provider cannot carry natively, declared loudly, with what carries it instead.

    ``seam`` set = only that ONE moment is missing while the spec is emitted on others (it sits in a tuple beside
    the Emissions)."""

    spec: str
    provider: str
    reason: str
    fallback: str
    #: "event": no event kind that can carry it. "tool": the event exists, the provider has no tool of the spec's
    #: tool class (Codex has no read-file tool). "input": the event and tool exist, yet okuro does not emit there —
    #: the payload lacks what the core needs, or the provider already holds the invariant; the reason then OPENS
    #: with how that is known (M/D/U + source + date), because the capability map cannot see it.
    missing: str = "event"
    seam: str | None = None


_CLAUDE = "okuro.sense.providers.claude"

Entry = Emission | NoSeam

_BOOTSTRAP_FALLBACK = ("the subagent protocol in every instruction file (a subagent bootstraps itself) + "
                       "mcp_middleware's A8 gate, which covers the top-level session only")

#: Per provider, per spec: an Emission, a TUPLE (one spec on several registrations: Claude's check-grep on Grep AND
#: Bash; a seam-level NoSeam beside them names the one moment that provider lacks), or a NoSeam. Declaration order
#: is install order: within one native event (Claude PreToolUse, UserPromptSubmit) the matchers keep the order they
#: had before the registry declared them.
EMISSIONS: dict[str, dict[str, Entry | tuple[Entry, ...]]] = {
    "claude": {
        # Tool gates: Claude Code's self-contained scripts, files and matchers exactly as before the registry. A
        # gate protects an ACTION, and a matcher names a TOOL, so every tool reaching the action gets its own row:
        # check-grep on Grep alone bound nothing (the Grep tool went to 0 uses while `grep -r` in Bash carried 4290
        # unpoliced hunts). check-system is command identity, check-store matches the resource (the store path,
        # heredocs included), check-git-stash is pre-execution, the only point that can stop a pop.
        CHECK_GREP: (
            Emission(CHECK_GREP, "claude", "pre_tool", "PreToolUse", "Grep", "check-grep.py",
                     body=f"{_CLAUDE}:build_check_grep_hook"),
            Emission(CHECK_GREP, "claude", "pre_tool", "PreToolUse", "Bash", "check-grep.py",
                     body=f"{_CLAUDE}:build_check_grep_hook"),
        ),
        CHECK_SYSTEM: Emission(CHECK_SYSTEM, "claude", "pre_tool", "PreToolUse", "Bash", "check-system.py",
                               body=f"{_CLAUDE}:build_check_system_hook"),
        CHECK_STORE: Emission(CHECK_STORE, "claude", "pre_tool", "PreToolUse", "Bash", "check-store.py",
                              body=f"{_CLAUDE}:build_check_store_hook"),
        CHECK_GIT_STASH: Emission(CHECK_GIT_STASH, "claude", "pre_tool", "PreToolUse", "Bash", "check-git-stash.py",
                                  body=f"{_CLAUDE}:build_check_git_stash_hook"),
        CHECK_READ: Emission(CHECK_READ, "claude", "pre_tool", "PreToolUse", "Read", "check-read.py",
                             body=f"{_CLAUDE}:build_check_read_hook"),
        # MEASURED 2026-07-28: PreToolUse carries agent_id/agent_type for a nested agent and omits them for the
        # top-level session; matchers fire on mcp__okuro__* names. The body predates the registry.
        SUBAGENT_BOOTSTRAP: Emission(SUBAGENT_BOOTSTRAP, "claude", "pre_tool", "PreToolUse", "mcp__okuro__.*",
                                     "check-agent-bootstrap.py",
                                     body="okuro.sense.providers.claude:build_check_agent_bootstrap_hook"),
        # Per-turn profile (UserPromptSubmit additionalContext). The installed script predates the registry.
        TURN_PROFILE: Emission(TURN_PROFILE, "claude", "pre_turn", "UserPromptSubmit", "", "user-prompt-profile.py",
                               body="okuro.sense.providers.claude:USER_PROMPT_PROFILE_HOOK"),
        # Context Relay: ONE script on four events (okuro.relay.hook names the event from the payload).
        CONTEXT_RELAY: tuple(
            Emission(CONTEXT_RELAY, "claude", seam, event, matcher, "context-relay.py",
                     body="okuro.sense.providers.claude:CONTEXT_RELAY_HOOK")
            for seam, event, matcher in (("pre_turn", "UserPromptSubmit", ""), ("post_tool", "PostToolUse", ""),
                                         ("pre_compact", "PreCompact", ""), ("session_start", "SessionStart",
                                                                             "compact"))
        ),
        # "Agent|Task" is Claude Code's exact-name alternation (Task = the tool's old name). Claude's SubagentStart
        # cannot block (context only), so the spawn is gated as a tool call. Re-tasking is a spawn (owner batch 2
        # #10 A): Claude Code has no re-task call of its own — SendMessage carries a course correction and a new
        # task alike — so a SendMessage is checked only when its message DECLARES itself a brief (a KIND: line);
        # every other message passes (todo aa5752ce, option A; _claude_retask).
        SUBAGENT_BRIEF: Emission(SUBAGENT_BRIEF, "claude", "pre_tool", "PreToolUse", "Agent|Task|SendMessage",
                                 "check-agent-brief.py"),
        SUBAGENT_CLOSEOUT: Emission(SUBAGENT_CLOSEOUT, "claude", "subagent_stop", "SubagentStop", "",
                                    "subagent-closeout.py"),
        # The behaviour-rule warning: PostToolUse on the shell and the edit tools, a thin run_hook shim. Its
        # additionalContext reaches the model after the tool result, a subagent's the subagent (measured
        # 2026-11-27 for the relay, okuro.relay.hook).
        RULE_WARN: Emission(RULE_WARN, "claude", "post_tool", "PostToolUse", "Bash|Edit|Write|MultiEdit|NotebookEdit",
                            "rule-warn.py"),
    },
    "codex": {
        SUBAGENT_BOOTSTRAP: NoSeam(
            SUBAGENT_BOOTSTRAP, "codex",
            reason="M live probe 2026-11-24 (codex 0.170.0 exec, isolated CODEX_HOME): a subagent's PreToolUse DOES "
                   "carry agent_id + agent_type, but the child inherits its parent's conversation (rollout: 'The "
                   "preceding conversation is inherited parent context', session_meta forked_from_id; the parent's "
                   "tool calls and outputs are in it), so the bootstrap packet the gate exists to force is already "
                   "in the child's context",
            fallback=_BOOTSTRAP_FALLBACK,
            missing="input",
        ),
        # Both predate the registry and are TRUSTED by hash in the owner's Codex (/hooks): command strings and
        # group placement are written by the adapter's own installers, unchanged, so the trust survives.
        TURN_PROFILE: Emission(TURN_PROFILE, "codex", "pre_turn", "UserPromptSubmit", None, "okuro-user-prompt.py",
                               body="okuro.sense.providers.codex:USER_PROMPT_HOOK", adapter_installed=True),
        # PreCompact (new 2026-11-24) only records the compaction and warns the user when no checkpoint exists:
        # Codex reads no model context there, and a continue:false would abort the turn (owner decision D1).
        CONTEXT_RELAY: tuple(
            Emission(CONTEXT_RELAY, "codex", seam, event, matcher, "okuro-context-relay.py",
                     body="okuro.sense.providers.codex:CONTEXT_RELAY_HOOK", adapter_installed=True)
            for seam, event, matcher in (("post_tool", "PostToolUse", None), ("pre_turn", "UserPromptSubmit", None),
                                         ("session_start", "SessionStart", "compact"),
                                         ("pre_compact", "PreCompact", None))
        ),
        # Owner decision 2026-11-24 (todo a3931a14, option A): no native Codex hook can read a brief. The
        # okuro-subagent-brief.py emitter that rode PreToolUse(spawn_agent|Agent) until then is retired
        # (codex._RETIRED_HOOK_FILENAMES), so a reinstall removes it from hooks.json and the trust notice.
        SUBAGENT_BRIEF: NoSeam(
            SUBAGENT_BRIEF, "codex",
            reason="M live probe 2026-11-24 (codex 0.170.0 exec, gpt-6.2-sol, isolated CODEX_HOME): spawn payload "
                   "is encrypted and the tool is namespaced collaborationspawn_agent on Codex 0.170. PreToolUse "
                   "sees tool_input.message 'gAAAAAB...', and the child rollout holds the task only as "
                   "encrypted_content, so no Codex hook can read the brief. SubagentStart cannot stop a spawn. "
                   "Re-tasking (followup_task / send_message to an existing agent) carries the same encrypted "
                   "message (owner batch 2 #10), so it is no-seam for the same reason",
            fallback="brief check at subagent bootstrap + okuro dispatch (orchestrator, coding_agent_run, "
                     "local_agent_run, handover)",
            missing="input",
        ),
        SUBAGENT_CLOSEOUT: Emission(SUBAGENT_CLOSEOUT, "codex", "subagent_stop", "SubagentStop", None,
                                    "okuro-subagent-closeout.py"),
        # Codex serialises its shell (shell + unified exec) as tool_name "Bash" with tool_input.command, Claude
        # Code's exact input shape (live payload 2026-07-27, memory ebafeb30). It has no Grep or Read tool: code
        # search and file reads are shell commands. One group per spec, appended after okuro's existing groups, so
        # no existing trust key (event:group:handler) moves.
        CHECK_SYSTEM: Emission(CHECK_SYSTEM, "codex", "pre_tool", "PreToolUse", "Bash", "okuro-check-system.py"),
        CHECK_STORE: Emission(CHECK_STORE, "codex", "pre_tool", "PreToolUse", "Bash", "okuro-check-store.py"),
        CHECK_GREP: Emission(CHECK_GREP, "codex", "pre_tool", "PreToolUse", "Bash", "okuro-check-grep.py"),
        CHECK_GIT_STASH: Emission(CHECK_GIT_STASH, "codex", "pre_tool", "PreToolUse", "Bash",
                                  "okuro-check-git-stash.py"),
        CHECK_READ: NoSeam(
            CHECK_READ, "codex",
            reason="Codex has no read-file tool: it reads files through the shell (cat, sed -n, nl), and the spec "
                   "gates a read TOOL's whole-file call. Shell reads are ungated on every provider (Claude's Bash "
                   "`cat` included), so a Codex-only shell read gate would make Codex stricter than the rest.",
            fallback=spec(CHECK_READ).substrate_fallback,
            missing="tool",
        ),
        # PostToolUse(Bash) with tool_input.command and tool_response, Claude Code's shape (D learn.chatgpt.com/docs/
        # hooks; U at runtime: no Codex post-tool payload has been captured). hookSpecificOutput.additionalContext
        # reaches the model, as for the relay. Only the shell half: Codex edits through apply_patch, and the
        # running-agent rule reads a Claude transcript.
        RULE_WARN: Emission(RULE_WARN, "codex", "post_tool", "PostToolUse", "Bash", "okuro-rule-warn.py"),
    },
    "antigravity": {
        SUBAGENT_BOOTSTRAP: NoSeam(
            SUBAGENT_BOOTSTRAP, "antigravity",
            reason="D antigravity.google/docs/hooks.md (artifact 4ece2788): PreToolUse input is conversationId, "
                   "toolCall, stepIdx + common fields, nothing that says the caller is a subagent. M live probe "
                   "2026-11-24 (agy 1.5.16): a subagent runs as its own conversation (cascade 1f588fe3 beside "
                   "parent 4c1fc858). U: whether parent and subagent share one okuro MCP connection",
            fallback=_BOOTSTRAP_FALLBACK,
            missing="input",
        ),
        # Both ride PreInvocation (before every model call), under their own named keys in hooks.json, written by
        # the adapter's own installers as before.
        TURN_PROFILE: Emission(TURN_PROFILE, "antigravity", "pre_turn", "PreInvocation", None,
                               "okuro-preinvocation.py", body="okuro.sense.providers.antigravity:PREINVOCATION_HOOK",
                               adapter_installed=True),
        CONTEXT_RELAY: (
            Emission(CONTEXT_RELAY, "antigravity", "pre_turn", "PreInvocation", None, "okuro-context-relay.py",
                     body="okuro.sense.providers.antigravity:CONTEXT_RELAY_HOOK", adapter_installed=True),
            NoSeam(CONTEXT_RELAY, "antigravity", seam="pre_compact",
                   reason="Antigravity has no compact event: 6-event set in its docs, 0 hits in the agy 1.5.16 "
                          "binary (artifact 4ece2788)",
                   fallback="PreInvocation sees the compaction as a new CHECKPOINT transcript row (measured "
                            "2026-11-08, agy 1.5.3): the save request before it and the reload pointer after it"),
        ),
        # No subagent event exists; the spawn tool is gated through PreToolUse (a deny taking effect at runtime is
        # unverified, artifact 4ece2788). Re-tasking is a spawn (owner batch 2 #10 A): swarm{action:"add", name,
        # brief} posts a worker's brief on the swarm board. M agy 1.5.19 probe 2026-11-28: PreToolUse sees the tool
        # as toolCall {name: "swarm", args: {action: ...}}; D the add action's args (name, brief, channels) are the
        # agy build's own skill text — no add was run in the probe (a worker would keep running).
        SUBAGENT_BRIEF: Emission(SUBAGENT_BRIEF, "antigravity", "pre_tool", "PreToolUse", "invoke_subagent|swarm",
                                 "okuro-subagent-brief.py"),
        # M agy 1.5.19 probes 2026-11-28 (scratch workspace, project .agents/hooks.json): Stop fires inside a
        # subagent's own conversation (its own conversationId, lastUserInput "", a transcript with no USER_INPUT
        # step whose first SYSTEM message is "[Message] ... sender=<parent> ... content=<brief>"), and
        # {"decision": "continue", "reason"} there runs the subagent again — the parent received the continued
        # answer. A Stop entry registered inside a matcher group never fired: it is written flat.
        SUBAGENT_CLOSEOUT: Emission(SUBAGENT_CLOSEOUT, "antigravity", "stop", "Stop", None,
                                    "okuro-subagent-closeout.py"),
        # agy names a PreToolUse tool by its step type, lowercased, CORTEX_STEP_TYPE_ dropped (installed hooks.md):
        # run_command (args.CommandLine, args.Cwd), grep_search, view_file — all three step types are in the agy
        # 1.5.16 binary. Measured 2026-11-24: that build's MODEL tool set has read_file {Path, StartLine, EndLine}
        # and no grep tool, so read_file is matched too in case a hook is named by the model tool. The matcher is a
        # regex. Each spec is its own named hook beside okuro-secret-guard / okuro-comm-protocol.
        CHECK_SYSTEM: Emission(CHECK_SYSTEM, "antigravity", "pre_tool", "PreToolUse", "run_command",
                               "okuro-check-system.py"),
        CHECK_STORE: Emission(CHECK_STORE, "antigravity", "pre_tool", "PreToolUse", "run_command",
                              "okuro-check-store.py"),
        CHECK_GREP: Emission(CHECK_GREP, "antigravity", "pre_tool", "PreToolUse", "run_command|grep_search",
                             "okuro-check-grep.py"),
        CHECK_GIT_STASH: Emission(CHECK_GIT_STASH, "antigravity", "pre_tool", "PreToolUse", "run_command",
                                  "okuro-check-git-stash.py"),
        CHECK_READ: Emission(CHECK_READ, "antigravity", "pre_tool", "PreToolUse", "view_file|read_file",
                             "okuro-check-read.py"),
        RULE_WARN: NoSeam(
            RULE_WARN, "antigravity",
            reason="Antigravity's PostToolUse output has no control fields (stdout {}; antigravity.google/docs/"
                   "hooks.md, artifact 4ece2788): a warning there reaches neither the model nor the user",
            fallback=spec(RULE_WARN).substrate_fallback,
        ),
    },
    "cursor": {
        SUBAGENT_BOOTSTRAP: NoSeam(
            SUBAGENT_BOOTSTRAP, "cursor",
            reason="D cursor.com/docs/hooks.md (artifact 4ece2788): preToolUse input documents no subagent field "
                   "(subagent_id exists on subagentStart/subagentStop only). U at runtime: no headless Cursor build "
                   "with hooks exists on this machine (cursor-agent 2025.11.06 has none) to capture a subagent's "
                   "tool call",
            fallback=_BOOTSTRAP_FALLBACK,
            missing="input",
        ),
        TURN_PROFILE: (
            NoSeam(TURN_PROFILE, "cursor", seam="pre_turn",
                   reason="beforeSubmitPrompt has no context field (cursor.com/docs/hooks.md, artifact 4ece2788)",
                   fallback="sessionStart context + rules file"),
            Emission(TURN_PROFILE, "cursor", "session_start", "sessionStart", None, "okuro-turn-profile.py"),
        ),
        # preCompact is observational ({"user_message"} reaches the user, not the model): the relay records the
        # compaction and tells the user when no okuro checkpoint exists for the context being compacted. The
        # next postToolUse (additional_context) carries the reload pointer to the model. No save request: Cursor
        # sends no context size before the compaction, and okuro has no Cursor transcript parser.
        CONTEXT_RELAY: tuple(
            Emission(CONTEXT_RELAY, "cursor", seam, event, None, "okuro-context-relay.py")
            for seam, event in (("pre_compact", "preCompact"), ("post_tool", "postToolUse"))
        ),
        # Cursor is the one provider with a BLOCKING spawn event. Its stop is continuation-only (followup_message).
        # Both installed live from this core (~/.cursor/hooks.json subagentStart/subagentStop). No re-task call is
        # known on Cursor (WP1, 2026-11-24: only Codex followup_task and agy swarm add re-task an agent).
        SUBAGENT_BRIEF: Emission(SUBAGENT_BRIEF, "cursor", "subagent_start", "subagentStart", None,
                                 "okuro-subagent-brief.py"),
        SUBAGENT_CLOSEOUT: Emission(SUBAGENT_CLOSEOUT, "cursor", "subagent_stop", "subagentStop", None,
                                    "okuro-subagent-closeout.py"),
        # The shell rules ride the existing beforeShellExecution gate (one self-contained script, command at the
        # payload's top level). Grep and Read ride preToolUse; the agent-exec bundle 3.31.15 builds their
        # tool_input as {pattern, file_path, glob, output_mode} and {file_path} (measured 2026-11-24).
        CHECK_SYSTEM: Emission(CHECK_SYSTEM, "cursor", "pre_tool", "beforeShellExecution", None,
                               "okuro-shell-gate.py", body="okuro.sense.providers.cursor:build_shell_gate_hook"),
        CHECK_STORE: Emission(CHECK_STORE, "cursor", "pre_tool", "beforeShellExecution", None,
                              "okuro-shell-gate.py", body="okuro.sense.providers.cursor:build_shell_gate_hook"),
        CHECK_GIT_STASH: Emission(CHECK_GIT_STASH, "cursor", "pre_tool", "beforeShellExecution", None,
                                  "okuro-shell-gate.py", body="okuro.sense.providers.cursor:build_shell_gate_hook"),
        CHECK_GREP: (
            Emission(CHECK_GREP, "cursor", "pre_tool", "beforeShellExecution", None,
                     "okuro-shell-gate.py", body="okuro.sense.providers.cursor:build_shell_gate_hook"),
            Emission(CHECK_GREP, "cursor", "pre_tool", "preToolUse", "Grep", "okuro-check-grep.py"),
        ),
        CHECK_READ: Emission(CHECK_READ, "cursor", "pre_tool", "preToolUse", "Read", "okuro-check-read.py"),
        # postToolUse(Shell): tool_output is the JSON-stringified result ({"exitCode", "stdout"}), and
        # additional_context is injected after the tool result (D cursor.com/docs/hooks.md, read 2026-11-28).
        RULE_WARN: Emission(RULE_WARN, "cursor", "post_tool", "postToolUse", "Shell", "okuro-rule-warn.py"),
    },
}


def emissions_for(provider: str) -> dict[str, Entry | tuple[Entry, ...]]:
    """Every spec's entry for ``provider`` ({} for a provider the registry does not know: the ratchet fails it)."""
    return dict(EMISSIONS.get(provider, {}))


def entries(provider: str, spec_id: str) -> tuple[Entry, ...]:
    """``spec_id``'s entries on ``provider`` as a tuple (empty when the provider declares nothing for it)."""
    found = EMISSIONS.get(provider, {}).get(spec_id)
    if found is None:
        return ()
    return found if isinstance(found, tuple) else (found,)


def emission_list(entry) -> tuple[Emission, ...]:
    """The Emissions of one EMISSIONS entry: () for a NoSeam, one for an Emission, the Emissions of a tuple."""
    if isinstance(entry, Emission):
        return (entry,)
    if isinstance(entry, tuple):
        return tuple(e for e in entry if isinstance(e, Emission))
    return ()


def iter_emissions(provider: str) -> list[Emission]:
    """Every Emission ``provider`` registers, in declaration order (a spec on several seams appears several times)."""
    return [em for entry in EMISSIONS.get(provider, {}).values() for em in emission_list(entry)]


def emission(provider: str, spec_id: str, seam: str | None = None) -> Emission:
    """The emitted seam of ``spec_id`` on ``provider`` — its FIRST registration when it rides several (see
    :func:`emission_list`), or the one on ``seam``; KeyError when the provider declares nothing, TypeError when it
    is not emitted there."""
    found = entries(provider, spec_id)
    if not found:
        raise KeyError(f"{provider} declares nothing for {spec_id}")
    for e in found:
        if isinstance(e, Emission) and (seam is None or e.seam == seam):
            return e
    reasons = "; ".join(e.reason for e in found if isinstance(e, NoSeam))
    raise TypeError(f"{spec_id} is not emitted on {provider}{' at ' + seam if seam else ''}: {reasons}")


def scripts_for(provider: str, spec_ids: tuple[str, ...] | None = None) -> dict[str, Emission]:
    """{script filename: the first Emission naming it}, in declaration order — what an installer WRITES (each file
    once, however many registrations share it). ``spec_ids`` limits it to those specs, in that order."""
    table = EMISSIONS.get(provider, {})
    out: dict[str, Emission] = {}
    for spec_id in (spec_ids if spec_ids is not None else tuple(table)):
        for em in emission_list(table.get(spec_id)):
            out.setdefault(em.filename, em)
    return out


#: CURSOR RUNS ONLY ITS OWN OKURO HOOKS (owner decision 2026-11-28, batch 2 item 8 = A, todo 2fdfaee7). The Cursor
#: app imports Claude Code's user hooks from ~/.claude/settings.json while "Include Third-Party Plugins, Skills, and
#: Other Configs" is on, which is the default (cursor.com/docs/reference/third-party-hooks.md, read 2026-11-28);
#: measured in Cursor's own hooks log 2026-11-15: "Loaded Claude user hooks", and context-relay.py ran "from
#: claude-user config" on sessionStart, writing relay state under Cursor's conversation id. Okuro emits Cursor's
#: own hooks from this registry, so a Claude script run by Cursor is a second copy of a rule, under the wrong CLI.
#: Every Claude script okuro writes therefore opens with this guard: a payload carrying ``cursor_version`` — a base
#: field of every Cursor hook input (cursor.com/docs/hooks.md), never sent by Claude Code — gets Cursor's neutral
#: reply at once and runs nothing else. A permission hook answers ``allow``, as okuro's own Cursor emitters do on a
#: pass (``_FAIL_OPEN``): an import can never override them, they sit higher in Cursor's merge order.
CLAUDE_ONLY_GUARD = '''\
# okuro: a Claude Code hook. Cursor also runs Claude's user hooks but has okuro's own (the hook-spec registry's
# CLAUDE_ONLY_GUARD), so a Cursor payload (it carries cursor_version) is answered neutrally and goes no further.
import io as _okuro_io, json as _okuro_json, sys as _okuro_sys
_okuro_raw = _okuro_sys.stdin.read()
try:
    _okuro_in = _okuro_json.loads(_okuro_raw)
except Exception:
    _okuro_in = None
if isinstance(_okuro_in, dict) and 'cursor_version' in _okuro_in:
    _okuro_ev = str(_okuro_in.get('hook_event_name') or '').lower()
    if _okuro_ev in ('pretooluse', 'beforeshellexecution', 'beforemcpexecution', 'beforereadfile', 'subagentstart'):
        print('{"permission": "allow"}')
    elif _okuro_ev in ('beforesubmitprompt', 'userpromptsubmit'):
        print('{"continue": true}')
    else:
        print('{}')
    _okuro_sys.exit(0)
_okuro_sys.stdin = _okuro_io.StringIO(_okuro_raw)
'''


def claude_only(text: str) -> str:
    """``text`` (a Claude hook script) with :data:`CLAUDE_ONLY_GUARD` right after its shebang. An empty body stays
    empty: it means "write no file" (check-store without a store guard)."""
    if not text:
        return text
    first, nl, rest = text.partition("\n")
    if not first.startswith("#!"):
        return CLAUDE_ONLY_GUARD + text
    return first + nl + CLAUDE_ONLY_GUARD + rest


def render_emission(em: Emission, python: str | None = None) -> str:
    """The script installed for ``em``: its declared self-contained body, else the thin run_hook shim. A Claude
    script opens with :data:`CLAUDE_ONLY_GUARD`."""
    if em.body:
        import importlib

        module, _, name = em.body.partition(":")
        value = getattr(importlib.import_module(module), name)
        text = value() if callable(value) else value
        text = text.replace("__OKURO_PYTHON__", python or sys.executable, 1)
    else:
        text = render_script(em, python)
    return claude_only(text) if em.provider == "claude" else text


#: Claude Code hook scripts that predate the registry and are not generated from it yet, with the work package
#: that ports them. A RATCHET: the parity test fails on a Claude hook in neither the registry nor this table, and on
#: this table growing. EMPTY since 2026-11-24 (WP4 moved the tool gates in; WP5 moved the per-turn profile, the
#: Context Relay and the nested-agent bootstrap gate in and retired session-compliance.py, profile-compliance.py and
#: codebase-intel.py — claude._RETIRED_HOOK_FILENAMES says what carries them now): every Claude hook comes from here.
UNREGISTERED_CLAUDE_HOOKS: dict[str, str] = {}


# ── the installed script ─────────────────────────────────────────────────────────────────────────────────────────

#: What the script prints when okuro cannot be imported — the provider's own "allow".
_FAIL_OPEN: dict[tuple[str, str], str | None] = {
    ("antigravity", "pre_tool"): '{"decision": "allow"}',
    ("antigravity", "stop"): "{}",
    ("cursor", "pre_tool"): '{"permission": "allow"}',
    ("cursor", "subagent_start"): '{"permission": "allow"}',
    ("cursor", "subagent_stop"): "{}",
    ("cursor", "session_start"): "{}",
    ("cursor", "pre_compact"): "{}",
    ("cursor", "post_tool"): "{}",
}


def fail_open_output(provider: str, seam: str) -> str | None:
    """The stdout that means "allow" on this provider's seam, or None when silence already does."""
    return _FAIL_OPEN.get((provider, seam))


def render_script(em: Emission, python: str | None = None) -> str:
    """The thin script installed for ``em``: shebang = okuro's interpreter, all logic in :func:`run_hook`."""
    s = spec(em.spec)
    # One file may serve several events of the same spec (the Cursor relay): name them all, so every emission of
    # the file renders the same bytes. On an import error only a single-seam file can print a seam's "allow".
    same_file = [e for e in entries(em.provider, em.spec) if isinstance(e, Emission) and e.filename == em.filename]
    events = ", ".join(e.native_event for e in same_file) or em.native_event
    seams = {e.seam for e in same_file} or {em.seam}
    fail_open = fail_open_output(em.provider, em.seam) if len(seams) == 1 else None
    on_import_error = f"    print({fail_open!r})\n" if fail_open else ""
    return (
        f"#!{python or sys.executable}\n"
        f"# {em.provider} {events} hook, spec {em.spec}: {s.intent.split(';')[0]}.\n"
        "# Auto-generated by okuro from the hook-spec registry (okuro.sense.providers._hook_registry).\n"
        f"# Do not edit manually. Logic: {s.core}; this file only hands the payload over.\n"
        "import sys\n"
        "try:\n"
        "    from okuro.sense.providers._hook_registry import run_hook\n"
        "except Exception:\n"
        f"{on_import_error}"
        "    sys.exit(0)\n"
        f"sys.exit(run_hook({em.spec!r}, {em.provider!r}))\n"
    )


# ── runtime: payload shims ───────────────────────────────────────────────────────────────────────────────────────

def _ci(d: object, key: str):
    """``d[key]`` matching the key case-insensitively (agy tool args are PascalCase, docs show both)."""
    if not isinstance(d, dict):
        return None
    if key in d:
        return d[key]
    low = key.lower()
    for k, v in d.items():
        if isinstance(k, str) and k.lower() == low:
            return v
    return None


def _as_dict(value: object) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            loaded = json.loads(value)
        except ValueError:
            return {}
        return loaded if isinstance(loaded, dict) else {}
    return {}


def _claude_retask(tool_input: dict) -> str | None:
    """The brief a Claude Code SendMessage re-tasks an agent with, or None for an ordinary message. A message is a
    re-task when it declares itself a brief: a ``KIND:`` label line (an unknown kind is then refused by the brief
    check, like any spawn). ``kind`` in prose is not a label. A structured protocol message
    (shutdown_request, plan_approval_response) is a dict, never a brief."""
    from okuro.sense.brief_contract import kind_of, parse_fields

    message = tool_input.get("message")
    if not isinstance(message, str):
        return None
    return message if kind_of(parse_fields(message).get("KIND")) else None


def _spawns(provider: str, data: dict) -> tuple[list[tuple[str, str]], str | None] | None:
    """([(prompt, agent_type)] for each subagent this call starts, session id), or None when it starts none."""
    if provider == "claude":
        tool_input = data.get("tool_input") or {}
        if not isinstance(tool_input, dict):
            return None
        if data.get("tool_name") == "SendMessage":
            brief = _claude_retask(tool_input)
            return ([(brief, "")], data.get("session_id")) if brief is not None else None
        prompt = tool_input.get("prompt")
        if data.get("tool_name") not in ("Agent", "Task") or not isinstance(prompt, str):
            return None
        return [(prompt, str(tool_input.get("subagent_type") or ""))], data.get("session_id")
    # No Codex branch: Codex's subagent brief is declared no-seam (its spawn payload is encrypted).
    if provider == "antigravity":
        call = data.get("toolCall") if isinstance(data.get("toolCall"), dict) else {}
        args = _as_dict(call.get("args"))
        if call.get("name") == "swarm":
            # Re-tasking is a spawn: an `add` posts a new worker's brief; every other swarm action is not a task.
            brief = _ci(args, "brief")
            if str(_ci(args, "action") or "").lower() != "add" or not isinstance(brief, str):
                return None
            return [(brief, str(_ci(args, "name") or ""))], data.get("conversationId")
        if call.get("name") != "invoke_subagent":
            return None
        subs = _ci(args, "Subagents")
        items = subs if isinstance(subs, list) else [args]
        out = []
        for it in items:
            prompt = _ci(it, "Prompt")
            if isinstance(prompt, str):
                out.append((prompt, str(_ci(it, "TypeName") or _ci(it, "Role") or "")))
        return (out, data.get("conversationId")) if out else None
    if provider == "cursor":
        task = data.get("task")
        if not isinstance(task, str):
            return None
        return [(task, str(data.get("subagent_type") or ""))], data.get("parent_conversation_id")
    return None


def _gate_spawns(spawns: list[tuple[str, str]], session_id) -> str | None:
    """The refusal text, or None when every subagent in the call may start."""
    from okuro.sense.brief_contract import gate_spawn

    refusals = []
    for i, (prompt, agent_type) in enumerate(spawns, 1):
        ok, message = gate_spawn(prompt, agent_type, session_id=session_id)
        if not ok:
            refusals.append(message if len(spawns) == 1 else f"Subagent {i} of {len(spawns)}:\n{message}")
    return "\n\n".join(refusals) or None


def _answer_pre_tool(provider: str, refusal: str | None, out, err, short: str | None = None) -> int:
    """A pre-tool verdict in the provider's own contract; returns the exit code. ``short`` is Cursor's
    user-facing line (the agent reads ``refusal``)."""
    if provider == "claude":
        if refusal:
            print(refusal, file=err)
            return 2
        return 0
    if provider == "codex":
        if refusal:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                     "permissionDecisionReason": refusal}}), file=out)
        return 0
    if provider == "antigravity":
        print(json.dumps({"decision": "deny", "reason": refusal} if refusal else {"decision": "allow"}), file=out)
        return 0
    if provider == "cursor":
        print(json.dumps({"permission": "deny", "user_message": short or refusal, "agent_message": refusal}
                         if refusal else {"permission": "allow"}), file=out)
        return 0
    return 0


def _spawn_hook(provider: str, data, out, err) -> int:
    found = _spawns(provider, data) if isinstance(data, dict) else None
    refusal = _gate_spawns(*found) if found else None
    if provider == "cursor":
        # subagentStart's output schema is exactly {permission, user_message}: an off-schema key blocks the spawn.
        print(json.dumps({"permission": "deny", "user_message": refusal} if refusal else {"permission": "allow"}),
              file=out)
        return 0
    return _answer_pre_tool(provider, refusal, out, err)


# ── tool gates: each provider's tool call -> one ToolCall -> the spec's core -> the provider's contract ──────────

#: The shell tool's name in each provider's pre-tool payload.
_SHELL_TOOLS = {"claude": ("Bash",), "codex": ("Bash",), "cursor": ("Shell",)}

#: Cursor's user-facing line per gate; the agent gets the full refusal as agent_message.
_SHORT = {
    CHECK_SYSTEM: "okuro: this system-state read has a typed sysinfo tool",
    CHECK_STORE: "okuro: use the typed MCP tool instead of reading the store directly",
    CHECK_GREP: "okuro: ask cortex first — the search stays available afterwards",
    CHECK_READ: "okuro: read this large file through cortex_read_header + cortex_read_section",
    CHECK_GIT_STASH: "okuro: git stash pop/apply refused — this repo's stash stack is shared by every worktree",
}


def _first_root(roots) -> str | None:
    if isinstance(roots, list) and roots:
        first = roots[0]
        if isinstance(first, dict):
            first = first.get("path") or first.get("uri")
        if isinstance(first, str) and first:
            return first[len("file://"):] if first.startswith("file://") else first
    return None


def _command_text(value) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        import shlex

        return shlex.join(value)
    return None


def _tool_call(provider: str, data):
    """The provider's tool call as a neutral ToolCall, or None for a call no tool gate reads."""
    from ._gate_contract import ToolCall

    if not isinstance(data, dict):
        return None
    if provider == "antigravity":
        call = data.get("toolCall") if isinstance(data.get("toolCall"), dict) else {}
        name = call.get("name")
        args = _as_dict(call.get("args"))
        cwd = str(data.get("cwd") or _first_root(data.get("workspacePaths")) or os.getcwd())
        # The session this payload names (a subagent runs as its own conversation, measured 2026-11-24): the ONE key
        # rule, as below.
        sid = {"session_id": data.get("conversationId")}
        if name == "run_command":
            return ToolCall("shell", name, str(_ci(args, "Cwd") or cwd), command=_command_text(_ci(args, "CommandLine")),
                            **sid)
        if name == "grep_search":
            path = _ci(args, "SearchPath") or _ci(args, "SearchDirectory") or _ci(args, "DirectoryPath")
            pattern = _ci(args, "Query") or _ci(args, "Pattern")
            return ToolCall("search", name, cwd, path=path if isinstance(path, str) else None,
                            pattern=pattern if isinstance(pattern, str) else None, **sid)
        if name in ("view_file", "read_file"):
            path = _ci(args, "AbsolutePath") or _ci(args, "Path") or _ci(args, "AbsolutePathUri")
            if isinstance(path, str) and path.startswith("file://"):
                path = path[len("file://"):]
            start, end = _ci(args, "StartLine"), _ci(args, "EndLine")
            limit = end - start + 1 if isinstance(start, int) and isinstance(end, int) and end >= start else None
            return ToolCall("read", name, cwd, path=path if isinstance(path, str) else None, limit=limit)
        return None
    if provider not in _SHELL_TOOLS:
        return None
    cwd = str(data.get("cwd") or _first_root(data.get("workspace_roots")) or os.getcwd())
    # THE ONE KEY RULE (session_state.hook_state_key): the cortex-tried marker is keyed by the session THIS payload
    # names, on every provider. The shared slot the core reads with no ids is one file for every session of every
    # provider, so one session's cortex call released grep for all of them (todo 24ead814). Cursor alone keeps it:
    # whether Cursor runs okuro's hooks this way is the owner's open decision (batch 2 item 8).
    ids = {} if provider == "cursor" else {"agent_id": data.get("agent_id"), "session_id": data.get("session_id")}
    name = data.get("tool_name")
    if provider == "cursor" and name is None and "command" in data:  # beforeShellExecution: command at top level
        return ToolCall("shell", "Shell", cwd, command=_command_text(data.get("command")))
    ti = _as_dict(data.get("tool_input"))
    if name in _SHELL_TOOLS[provider]:
        wd = ti.get("workdir") or ti.get("working_directory") or ti.get("cwd")
        return ToolCall("shell", name, str(wd) if isinstance(wd, str) and wd else cwd,
                        command=_command_text(ti.get("command")), **ids)
    if name == "Grep":
        path = ti.get("path") or ti.get("file_path")
        pattern = ti.get("pattern")
        return ToolCall("search", name, cwd, path=path if isinstance(path, str) else None,
                        pattern=pattern if isinstance(pattern, str) else None, **ids)
    if name == "Read":
        path = ti.get("file_path") or ti.get("path")
        limit = ti.get("limit")
        return ToolCall("read", name, cwd, path=path if isinstance(path, str) else None,
                        limit=limit if isinstance(limit, int) and not isinstance(limit, bool) else None, **ids)
    return None


def _tool_gate_hook(spec_id: str, provider: str, data, out, err) -> int:
    call = _tool_call(provider, data)
    refusal = spec(spec_id).core_callable()(call) if call is not None else None
    return _answer_pre_tool(provider, refusal, out, err, _SHORT.get(spec_id))


# ── the behaviour-rule warning: each provider's post-tool payload -> one ToolCall -> live_warning ────────────────

_EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")


def _tool_output(value) -> str:
    """The text a tool printed, from a post-tool payload: Claude Code's ``tool_response`` ({stdout, stderr}),
    Cursor's JSON-stringified ``tool_output`` ({exitCode, stdout}), or a plain string."""
    if isinstance(value, str):
        try:
            loaded = json.loads(value)
        except ValueError:
            return value
        value = loaded
    if isinstance(value, dict):
        parts = [value.get(k) for k in ("stdout", "output", "stderr")]
        return "\n".join(p for p in parts if isinstance(p, str) and p)
    if isinstance(value, list):
        return "\n".join(p.get("text", "") for p in value if isinstance(p, dict) and isinstance(p.get("text"), str))
    return ""


def _post_tool_call(provider: str, data):
    """The provider's post-tool payload as a neutral ToolCall carrying the output, or None for a call the rule
    warning does not read."""
    from ._gate_contract import ToolCall

    if not isinstance(data, dict) or provider not in _SHELL_TOOLS:
        return None
    cwd = str(data.get("cwd") or _first_root(data.get("workspace_roots")) or os.getcwd())
    # The cortex-tried marker key, as the pre-tool gates read it (Cursor: the shared slot, batch 2 item 8).
    ids = {} if provider == "cursor" else {"agent_id": data.get("agent_id"), "session_id": data.get("session_id")}
    name = data.get("tool_name")
    ti = _as_dict(data.get("tool_input"))
    if name in _SHELL_TOOLS[provider]:
        output = _tool_output(data.get("tool_output") if provider == "cursor" else data.get("tool_response"))
        return ToolCall("shell", name, cwd, command=_command_text(ti.get("command")), output=output or None, **ids)
    if provider == "claude" and name in _EDIT_TOOLS:
        path = ti.get("file_path") or ti.get("notebook_path")
        transcript = data.get("transcript_path")
        return ToolCall("edit", name, cwd, path=path if isinstance(path, str) else None,
                        transcript_path=transcript if isinstance(transcript, str) else None, **ids)
    return None


def _rule_warn_hook(provider: str, data, out, err) -> int:
    from okuro.trace.rule_detectors import live_warning

    call = _post_tool_call(provider, data)
    # Warn once per CONVERSATION, also where the cortex marker is the shared slot (Cursor).
    key = f"cursor:{data.get('conversation_id')}" if provider == "cursor" and data.get("conversation_id") else None
    text = live_warning(call, provider, key=key) if call is not None else None
    if provider in ("claude", "codex"):
        if text:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}}),
                  file=out)
        return 0
    if provider == "cursor":
        print(json.dumps({"additional_context": text} if text else {}), file=out)
    return 0


def _state_dir() -> str:
    """Where once-per-agent markers live; resolved per call, so a test's HOME applies."""
    return os.path.expanduser("~/.cache/okuro-subagent-closeout")


_TTL = 86400  # agent ids are single-use; forget them after a day
_AGENT_ID_RX = re.compile(r"[A-Za-z0-9_-]{1,128}")


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return chr(10).join(p.get("text") or "" for p in content
                            if isinstance(p, dict) and p.get("type") == "text")
    return ""


def claude_transcript(path: str, want_last: bool) -> tuple[str | None, str | None]:
    """Claude Code agent transcript: (brief = first user message with text, last assistant message with text)."""
    brief, last = None, None
    try:
        with open(path) as f:
            for line in f:
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                m = d.get("message") or {}
                role = m.get("role") or d.get("type")
                if role == "user" and brief is None:
                    brief = _text(m.get("content")) or None
                    if brief and not want_last:
                        break
                elif role == "assistant" and want_last:
                    t = _text(m.get("content"))
                    if t:
                        last = t
    except (OSError, TypeError, ValueError):
        pass
    return brief, last


def _has_kind(text: str) -> bool:
    from okuro.sense.brief_contract import is_blank, parse_fields

    return not is_blank(parse_fields(text).get("KIND"), "KIND")


def codex_transcript(path: str, want_last: bool) -> tuple[str | None, str | None]:
    """Codex rollout JSONL: (brief, last assistant message).

    A subagent rollout's first user message also carries injected context (AGENTS.md, environment), so the brief is
    the first user text part that carries a KIND field. The last message is the last assistant output text, or a
    ``task_complete`` event's ``last_agent_message`` when that comes later.
    """
    brief, last = None, None
    try:
        with open(path) as f:
            for line in f:
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                p = d.get("payload") if isinstance(d.get("payload"), dict) else {}
                if d.get("type") == "response_item" and p.get("type") == "message":
                    texts = [c.get("text") for c in p.get("content") or []
                             if isinstance(c, dict) and isinstance(c.get("text"), str)]
                    if p.get("role") == "user" and brief is None:
                        brief = next((t for t in texts if _has_kind(t)), None)
                    elif p.get("role") == "assistant" and want_last:
                        t = "\n".join(texts)
                        if t.strip():
                            last = t
                elif (want_last and d.get("type") == "event_msg" and p.get("type") == "task_complete"
                      and isinstance(p.get("last_agent_message"), str) and p["last_agent_message"].strip()):
                    last = p["last_agent_message"]
                if brief and not want_last:
                    break
    except (OSError, TypeError, ValueError):
        pass
    return brief, last


_AGY_MESSAGE_RX = re.compile(r"\[Message\][^\n]*?\bsender=\S+[^\n]*?\bcontent=(?P<brief>.*?)\n?</SYSTEM_MESSAGE>", re.S)


def antigravity_transcript(path: str) -> tuple[str | None, str | None, bool]:
    """agy ``transcript_full.jsonl``: (brief, last reply, spawned by another conversation).

    Measured 2026-11-28 (agy 1.5.19): a subagent's conversation has no USER_INPUT step, and its brief arrives as a
    SYSTEM message "[Message] timestamp=... sender=<parent conversation> ... content=<brief>"; its replies are
    PLANNER_RESPONSE steps. A top-level conversation opens with USER_INPUT and is never one okuro asks to close out.
    """
    brief, last, user_input = None, None, False
    try:
        with open(path) as f:
            for line in f:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                kind, content = d.get("type"), d.get("content")
                if not isinstance(content, str):
                    continue
                if kind == "USER_INPUT":
                    user_input = True
                elif kind == "SYSTEM_MESSAGE" and brief is None and d.get("source") == "SYSTEM":
                    m = _AGY_MESSAGE_RX.search(content)
                    if m:
                        brief = m.group("brief").strip()
                elif kind == "PLANNER_RESPONSE" and content.strip():
                    last = content
    except (OSError, TypeError):
        pass
    return brief, last, bool(brief) and not user_input


def _mark(marker: str) -> None:
    import time

    try:
        state_dir = os.path.dirname(marker)
        os.makedirs(state_dir, exist_ok=True)
        open(marker, "w").close()
        now = time.time()
        for name in os.listdir(state_dir):
            p = os.path.join(state_dir, name)
            try:
                if now - os.stat(p).st_mtime > _TTL:
                    os.unlink(p)
            except OSError:
                pass
    except OSError:
        pass


def _stop_inputs(provider: str, data: dict) -> tuple[str, str | None, str, str | None] | None:
    """(final message, brief, agent type, once-marker path) for a stop to check, or None to let it end unasked."""
    if provider in ("claude", "codex"):
        if data.get("stop_hook_active"):
            return None
        agent_id = str(data.get("agent_id") or "")
        marker = None
        if _AGENT_ID_RX.fullmatch(agent_id):
            # Claude's marker name is the bare agent id (unchanged from the hand-written hook).
            marker = os.path.join(_state_dir(), agent_id if provider == "claude" else f"{provider}-{agent_id}")
            if os.path.exists(marker):
                return None
        final = data.get("last_assistant_message")
        brief, last = None, None
        path = data.get("agent_transcript_path")
        if path:
            reader = claude_transcript if provider == "claude" else codex_transcript
            brief, last = reader(path, not isinstance(final, str))
        if not isinstance(final, str):
            final = last or ""
        return final, brief, str(data.get("agent_type") or ""), marker
    if provider == "antigravity":
        # Stop fires for every conversation; only a subagent's is checked, once, and only when it is really done.
        if not data.get("fullyIdle") or data.get("continuationActive") or (data.get("executionNum") or 0) > 0:
            return None
        conv = str(data.get("conversationId") or "")
        path = data.get("transcriptPath")
        if not _AGENT_ID_RX.fullmatch(conv) or not isinstance(path, str):
            return None
        marker = os.path.join(_state_dir(), f"antigravity-{conv}")
        if os.path.exists(marker):
            return None
        brief, last, spawned = antigravity_transcript(path)
        if not spawned:
            return None
        return last or "", brief, "", marker
    if provider == "cursor":
        # followup_message is consumed only for a completed subagent; loop_count > 0 = it was already asked once.
        if data.get("status") != "completed" or (data.get("loop_count") or 0) > 0:
            return None
        task = data.get("task")
        summary = data.get("summary")
        return (summary if isinstance(summary, str) else "", task if isinstance(task, str) else None,
                str(data.get("subagent_type") or ""), None)
    return None


def _stop_hook(provider: str, data, out, err) -> int:
    found = _stop_inputs(provider, data) if isinstance(data, dict) else None
    message = None
    if found:
        from okuro.sense.closeout import gate_return

        final, brief, agent_type, marker = found
        ok, text = gate_return(final, brief_text=brief, agent_type=agent_type)
        if not ok:
            message = text
            if marker:
                _mark(marker)
    if provider in ("claude", "codex"):
        if message:
            print(json.dumps({"decision": "block", "reason": message}), file=out)
        return 0
    if provider == "cursor":
        print(json.dumps({"followup_message": message} if message else {}), file=out)
        return 0
    if provider == "antigravity":
        print(json.dumps({"decision": "continue", "reason": message} if message else {}), file=out)
        return 0
    return 0


# ── per-turn profile + Context Relay: the emissions that run through run_hook ────────────────────────────────────
# (Claude, Codex and Antigravity install self-contained bodies for both; see their EMISSIONS rows.)

def _turn_profile_hook(provider: str, data, out, err) -> int:
    """Cursor sessionStart: the shared per-turn profile text as ``additional_context``, once per session."""
    from okuro.sense.providers._profile_compliance import _turn_context_path

    try:
        with open(_turn_context_path()) as f:
            text = f.read().strip()
    except OSError:
        text = ""
    if provider == "cursor":
        print(json.dumps({"additional_context": text} if text else {}), file=out)
    return 0


def _relay_hook(provider: str, data, out, err) -> int:
    """Hand the payload to the Context Relay core; it names the event from the payload's hook_event_name."""
    import io
    from contextlib import redirect_stdout

    from okuro.relay.hook import run
    from okuro.sense.providers._instruction_ledger import ADAPTER_TO_PROVIDER

    # okuro.relay names a provider the way its trace does: the ledger's label.
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = run(ADAPTER_TO_PROVIDER.get(provider, provider), "", json.dumps(data if isinstance(data, dict) else {}))
    out.write(buf.getvalue())
    return rc


_SHIMS = {
    SUBAGENT_BRIEF: _spawn_hook,
    SUBAGENT_CLOSEOUT: _stop_hook,
    TURN_PROFILE: _turn_profile_hook,
    CONTEXT_RELAY: _relay_hook,
    RULE_WARN: _rule_warn_hook,
    **{g: (lambda provider, data, out, err, _g=g: _tool_gate_hook(_g, provider, data, out, err)) for g in TOOL_GATES},
}


def run_hook(spec_id: str, provider: str, stdin=None, stdout=None, stderr=None) -> int:
    """Run one installed emitter: read the provider's payload, decide with the spec's core, answer in the
    provider's contract. Returns the exit code. Never raises: any failure answers "allow" in the provider's form."""
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    try:
        data = json.load(stdin)
    except Exception:
        data = None
    try:
        return _SHIMS[spec_id](provider, data, stdout, stderr)
    except Exception:
        # The seam this call came in on: the payload's event names it when the spec rides several.
        event = data.get("hook_event_name") if isinstance(data, dict) else None
        ems = emission_list(EMISSIONS.get(provider, {}).get(spec_id))
        seams = {e.seam for e in ems if event in (None, e.native_event)} or {e.seam for e in ems}
        fail_open = fail_open_output(provider, seams.pop()) if len(seams) == 1 else None
        if fail_open:
            print(fail_open, file=stdout)
        return 0


__all__ = [
    "ACCELERATOR", "ADVISORY", "CHECK_GIT_STASH", "CHECK_GREP", "CHECK_READ", "CHECK_STORE", "CHECK_SYSTEM",
    "CLAUDE_ONLY_GUARD", "CONTEXT_RELAY", "EMISSIONS", "EVENT_KINDS", "Emission", "Entry", "EventCapability",
    "HookSpec", "NoSeam", "RULE_WARN", "SPECS", "SUBAGENT_BOOTSTRAP", "SUBAGENT_BRIEF", "SUBAGENT_CLOSEOUT",
    "SUBSTRATE", "TIERS", "TOOL_GATES", "TURN_PROFILE", "UNREGISTERED_CLAUDE_HOOKS", "claude_only",
    "claude_transcript", "codex_transcript", "emission", "emission_list", "emissions_for", "entries",
    "fail_open_output", "iter_emissions", "render_emission", "render_script", "run_hook", "scripts_for", "spec",
]
