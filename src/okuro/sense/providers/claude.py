# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Claude Code provider adapter.
# index: imports | def _safe_archive_segment | class ClaudeAdapter
# AGENT_HEADER_END -->
"""Claude Code provider adapter."""

import json
import logging
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

try:
    import fcntl  # POSIX-only; falls back to no-lock on Windows
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None  # type: ignore[assignment]

from . import register
from ._hook_registry import iter_emissions, render_emission, scripts_for
from .base import ProviderAdapter


log = logging.getLogger(__name__)


# THE single declaration of every hook script okuro writes under
# `~/.claude/hooks/`: filename -> a callable returning that script's body.
# Four things read it and none of them may disagree with the others:
#
#   install_hooks()        writes exactly these files, in this order
#   _strip_okuro_from_event  recognises de-tagged entries by these basenames
#   _purge_stale_project_overrides  archives project-local copies of them
#   okuro_gate_hook_entries  hands the same matchers to isolated spawns
#
# Bodies are callables so this table can sit above the constants and builders
# it names — each name resolves at call time, not at import time.
#
# WHY DERIVED, AND NOT A HAND-WRITTEN SET (the defect this replaced).
# The filename set below used to be typed out by hand. `check-system.py` and
# `check-store.py` were added to the installer without being added to it, so
# the marker-free basename sweep could not see de-tagged copies of those two.
# Something rewrites settings.json through a schema that drops unknown keys —
# okuro's `_okuro` / `meta` markers included — and every install then re-added
# a tagged copy beside the stale untagged one it could no longer recognise.
# Measured 2026-08-27: 92 PreToolUse matchers, check-system.py x44 and
# check-store.py x44, i.e. 88 hook processes per Bash call, doubling roughly
# every 16 days. The nine names that WERE listed all sat at count 1.
# Adding a hook here now updates the installer, the sweep and the purge in one
# edit; there is no second list left to forget.
_OKURO_HOOK_SCRIPTS: tuple[tuple[str, Callable[[], str]], ...] = (
    # EVERY Claude hook script is GENERATED from the hook-spec registry, the
    # declaration every other provider's emitters come from; script names,
    # events and matchers live there, not here. Declaration order:
    #   check-grep / check-system / check-store / check-git-stash / check-read
    #       the tool gates; each Claude emission names its body builder below,
    #       so these stay Claude Code's self-contained scripts. check-store
    #       compiles to an empty body when the contract yields no store guard —
    #       then the file is not written, but its path stays registered.
    #   check-agent-bootstrap.py  nested agents must bootstrap for themselves
    #       (PreToolUse mcp__okuro__.*). The middleware's A8 gate is keyed on
    #       the transport, so a subagent inherits it already satisfied; only
    #       the hook layer can see `agent_id` and tell callers apart.
    #   user-prompt-profile.py  per-turn profile (UserPromptSubmit additionalContext)
    #   context-relay.py  Context Relay, ONE script on PostToolUse,
    #       UserPromptSubmit, PreCompact, SessionStart(compact)
    #   check-agent-brief.py / subagent-closeout.py  the subagent contract
    # No main-session Stop hook (retired 2026-11-24, see _RETIRED_HOOK_FILENAMES).
    # One file per script name: context-relay.py serves four registrations.
    *(
        (name, (lambda em=em: render_emission(em)))
        for name, em in scripts_for("claude").items()
    ),
)


# DERIVED — never hand-edit. Project-local copies with these names are stale
# overrides — see `_purge_stale_project_overrides`.
_OKURO_HOOK_FILENAMES = frozenset(name for name, _ in _OKURO_HOOK_SCRIPTS)

# Scripts okuro no longer installs. Still recognised as okuro's by the
# settings.json sweep (every event, not only the ones okuro still writes), so
# an entry pointing at one is retired instead of firing a stale script forever,
# and install_hooks() deletes the file itself when it carries okuro's
# generated-file line. Retired 2026-11-24 (hook parity, owner option A):
#   profile-compliance.py, codebase-intel.py  -> trace-ingest detection for
#     every provider (okuro.trace.detectors); report 5f4cf5fa measured the hook
#     scoring a stale text in 83% of turns, so ingest is the more accurate check.
#     PROFILE_COMPLIANCE_HOOK stays below as the reference that transcription is
#     pinned to; it is no longer installed.
#   session-compliance.py -> the MCP "Session-end reminder" on okuro tool
#     results + the provisional closeout reconciler.
_RETIRED_HOOK_FILENAMES = frozenset({
    "precompact-save.py", "user-prompt-compaction.py",
    "session-compliance.py", "profile-compliance.py", "codebase-intel.py",
})

#: The line every okuro-written hook script carries; a retired file without it
#: is not okuro's to delete.
_GENERATED_MARK = "Auto-generated by okuro"


def _safe_archive_segment(slug: str) -> str:
    """Collapse a project slug into ONE filesystem-safe path segment.

    ``Path(root) / slug`` SILENTLY DISCARDS ``root`` when ``slug`` is absolute —
    that is not an error, it is documented pathlib behaviour. A project row
    whose id was an absolute path therefore archived into that path itself
    instead of under ``~/.okuro/archive/``, which is how 83 timestamped folders
    appeared there on 2026-09-17. Separators and traversal are replaced rather
    than rejected, so the archive can never escape its root whatever the slug.
    """
    safe = "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in slug)
    return safe.strip("._-") or "_unnamed"


# Marker used to identify okuro-managed hook entries inside settings.json. We
# tag both the matcher and each inner hook so a user duplicating the matcher
# name (e.g. their own "Grep" matcher) cannot be confused with ours.
_OKURO_MARKER_KEY = "_okuro"
_OKURO_MARKER_VALUE = "managed"


class SettingsCorruptError(RuntimeError):
    """Raised when ~/.claude/settings.json cannot be parsed.

    A copy of the unparseable file is written alongside the original (so the
    user can recover) and the path is exposed as `corrupt_copy_path`. Refusing
    to write protects the user from a single corrupt char nuking their config.
    """

    def __init__(self, settings_path: str, corrupt_copy_path: str, parse_error: Exception):
        self.settings_path = settings_path
        self.corrupt_copy_path = corrupt_copy_path
        self.parse_error = parse_error
        super().__init__(
            f"Refusing to overwrite unparseable {settings_path}: {parse_error}. "
            f"Original copied to {corrupt_copy_path} for recovery."
        )


# Canonical stub content written to `~/.claude/projects/*/memory/MEMORY.md`.
# Claude Code auto-injects this file into every session; by replacing its
# contents we turn the per-project memory folder from "active secondary
# memory store" into "pointer to okuro". A1: single memory store.
# AUTO-INJECTED INTO EVERY SESSION, so every line is agent-addressed or gone.
# Removed: the folder's history ("historically used by Claude Code's
# per-project auto-memory" — the agent was not there and cannot act on it);
# the archive path with "recover from there if needed", which is a recovery
# instruction to the owner; the "every 5 min" refresh interval, which is okuro's
# internal cadence; and the self-referential "(other than this MEMORY.md
# stub)". What remains is the rule and the two calls that satisfy it.
_CLAUDE_MEMORY_STUB = """\
# Memory lives in okuro.db

Do NOT write files into this folder. Anything you create here is moved out
automatically and will never be read back.

## Read
```
mcp__okuro__read_memory(query="...", topic="gotcha|convention|decision|learning|architecture")
```

## Write
```
mcp__okuro__write_memory(topic="gotcha", content="<what you learned>", project="<slug>")
```
"""


# Instruction body now lives in providers/template.py — see build_instructions().
# This adapter retains only Claude-specific concerns (hooks, memory stub, etc.).


# The cortex-coverage probe MOVED to _gate_contract.py. It is argv- and
# path-level detection with nothing Claude-specific in it, and while it
# lived here the cortex-first rule reached exactly one provider.
# Re-exported under the old name so both splice points below keep working.
from ._gate_contract import CORTEX_COVERAGE_SRC as _CORTEX_DETECT_FN  # noqa: E402


# The compiler moved to _gate_contract.py when Antigravity needed the same
# routes: leaving it here would have meant an adapter importing another
# adapter, or two copies of the projection. Re-exported so existing
# importers and tests keep working.
from ._gate_contract import compile_system_state_routes  # noqa: E402


CHECK_SYSTEM_HOOK_TEMPLATE = '''\
#!/usr/bin/env python3
# PreToolUse hook: system-state shell commands -> okuro sysinfo tools
# Auto-generated by okuro from data/agent_rules.yaml. Do not edit manually.
# Exit 0 = allow, Exit 2 = block with feedback
#
# COMPILED, NOT HAND-WRITTEN. The routes below are projected from the
# `tool_routing` actions that declare `protects: [system_state]`. The packet
# renderer builds its table from the same list, so the rule an agent reads and
# the rule enforced here are one definition. Add an action to the yaml and this
# file gains a route on the next install.
#
# Scope is deliberately narrow. Each route is an unambiguous state READ with an
# exact okuro equivalent, so a deny is never a judgement call and the agent is
# never left without a route — the failure mode that turns a gate into a thing
# people switch off.
import sys, json, re, shlex, os

_ROUTES = {routes!r}

__MATCHER__

try:
    data = json.load(sys.stdin)
    command = (data.get('tool_input') or {{}}).get('command', '')
except Exception:
    sys.exit(0)

if not command:
    sys.exit(0)

hit = _match(command)
if hit:
    native, call = hit
    print(__DENIAL__.format(native=native, call=call), file=sys.stderr)
    sys.exit(2)

sys.exit(0)
'''


# THE DENIAL IS SPLICED, like the matcher. Until 2026-11-27 this template
# carried its own copy of the route denial, and it kept two sentences that
# `_gate_contract.ROUTE_DENIAL_TEMPLATE` had removed as maintainer-addressed
# (okuro's portability claim, okuro's build architecture). Cursor, Codex and
# Antigravity read the contract's text; Claude Code — the provider with the
# most gates — read the stale one, and the purity scan never saw it because it
# scans the constant, not this copy. A copy held equal by hand is a second rule.
def build_check_system_hook() -> str:
    """Render the system-state hook with the compiled routes embedded.

    The matcher body and the denial text are spliced from ``_gate_contract``
    rather than written here: Cursor's emitter needs the identical
    route-matching semantics behind a different payload and denial shape, and
    two hand-written copies of "what counts as a system-state read" (or of what
    the agent is told when it is one) is the drift this contract exists to end.
    """
    from ._gate_contract import ROUTE_DENIAL_TEMPLATE, SHELL_ROUTE_MATCHER_SRC
    rendered = CHECK_SYSTEM_HOOK_TEMPLATE.format(
        routes=compile_system_state_routes()
    )
    # Blank lines around the splice reproduce the previous inline layout
    # exactly, so the extraction is provably a no-op on the emitted hook.
    return rendered.replace(
        "__MATCHER__", "\n" + SHELL_ROUTE_MATCHER_SRC.strip() + "\n"
    ).replace("__DENIAL__", repr(ROUTE_DENIAL_TEMPLATE))


# NO BENCHMARK IN THE EMITTED MESSAGES. Both denial prints below once carried
# "Measured on 25 ground-truth queries in this codebase: cortex recall@5 0.92
# vs ripgrep 0.28". That is the evidence which justified BUILDING this gate —
# a maintainer's number. Quoted at the agent it invites the cost-benefit
# judgement the rule does not offer, and 0.28 is a figure an agent can weigh
# against its own confidence. The SIZE claim (~2 KB vs ~25 KB) stays: that is
# a fact about what the route returns, which is the agent's business.
#
# THIS COMMENT LIVES OUTSIDE THE STRING ON PURPOSE. The hook body is a
# triple-quoted literal, so a `#` line written inside it is emitted into
# ~/.claude/hooks/check-grep.py — which is how rationale meant for a
# maintainer ends up shipped. Measured: the first version of this very fix
# wrote its explanation inside the literal and leaked it.
CHECK_GREP_HOOK_TEMPLATE = """\
#!/usr/bin/env python3
# PreToolUse hook: redirects broad code hunting to cortex_search
# Auto-generated by okuro. Do not edit manually.
# Exit 0 = allow, Exit 2 = block with feedback
#
# Bound to the ACTION (hunting for code), not to a tool NAME. Registered on
# BOTH `Grep` and `Bash`, because binding to `Grep` alone bound nothing: the
# Grep tool went to 0 uses in 30 days (from 1792/month) while `grep -r` and
# `find` inside Bash carried 4290 unpoliced hunts over the same window. The
# capability simply moved to the unmatched surface. Third hole of this class
# in this hook -- see the two comments in _cortex_covers below for holes 1-2.
import sys, json, os, re, shlex
""" + _CORTEX_DETECT_FN + """

__HUNT_DETECT__


__CORTEX_SEQUENCE__


try:
    data = json.load(sys.stdin)
    ti = data.get('tool_input', {})
    path = ti.get('path', '')
    pattern = ti.get('pattern', '')
    command = ti.get('command', '')
    # Resolve relative paths against the SESSION's cwd, which the payload
    # carries, not the hook process's -- they are not guaranteed to match, and
    # every directory test below depends on getting this right.
    session_cwd = data.get('cwd') or os.getcwd()
    # WHOSE session this is. Nested agents share one MCP connection and one
    # `.current` slot, so the payload's own agent_id is the only identity here
    # that another agent cannot overwrite mid-flight; session_id says which
    # client session, so another session's cortex use never counts as ours.
    caller_agent = data.get('agent_id')
    caller_session = data.get('session_id')
except Exception:
    sys.exit(0)

# Cortex has been tried by THIS caller -- grep is the sanctioned fallback now.
if _cortex_already_tried(caller_agent, caller_session):
    sys.exit(0)

if command:
    # Bash surface. Anything that is not a recognised tree hunt passes.
    hunted = _bash_hunt_target(command, session_cwd)
    if hunted is None:
        sys.exit(0)
    if not _cortex_covers(hunted, session_cwd):
        sys.exit(0)
    print(__HUNT_SHELL_DENIAL__, file=sys.stderr)
    sys.exit(2)

# A relative path is the SESSION's, like every path in the payload.
if path and not os.path.isabs(path):
    path = os.path.join(session_cwd, path)

# Allow: targeting one specific file — that is what Grep is for.
if path and os.path.isfile(path):
    sys.exit(0)

# A directory search is BROAD regardless of depth. The previous rule allowed
# any path that was not the repo root, so `Grep(path="src")` sailed through
# and the blocker only ever fired on a bare repo-root search — which agents
# rarely issue. That hole is why the hook produced no measurable behaviour
# change in the okuro repo itself.
target = path or session_cwd
if _cortex_covers(target, session_cwd):
    print(__HUNT_TOOL_DENIAL__.format(pattern=pattern, tool='Grep'), file=sys.stderr)
    sys.exit(2)

sys.exit(0)
"""


CHECK_STORE_HOOK_SRC = '#!/usr/bin/env python3\n# PreToolUse hook: direct reads of okuro\'s store -> the typed MCP tool\n# Auto-generated by okuro from data/agent_rules.yaml. Do not edit manually.\n# Exit 0 = allow, Exit 2 = block with feedback\n#\n# THE INTERPRETER PATH. Gating command NAMES cannot close this: an agent\n# reaches the store through python, sqlite3, node, perl, jq -- the set of\n# programs that can open a SQLite file is unbounded because a shell is\n# Turing-complete. What IS bounded is the RESOURCE, so this matches the\n# store\'s path anywhere in the command text, INCLUDING inside a heredoc body\n# where argv parsing never looks. Every real violation this session hid the\n# path in a `python3 - <<PY` body.\n#\n# WHY THE MARKER CARRIES A DIRECTORY. `okuro.db` alone is also the dotted\n# module path, and okuro\'s own documented migration command is\n# `python -c "... from okuro.db import get_db; ... migrate()"`. Matching the\n# bare string would deny a documented operational procedure. A file reference\n# always carries `.okuro/okuro.db`; an import never does.\nimport sys, json\n\n_MARKER = __MARKER__\n_CALL = __CALL__\n\n# Operational commands that legitimately touch the store FILE rather than\n# querying it for information an MCP tool serves. Backups, migrations and\n# integrity checks have no okuro-tool equivalent, so denying them would leave\n# the agent with no route -- which is how a gate stops being trusted.\n_OPERATIONAL = (\'migrate\', \'backup\', \'.dump\', \'vacuum\', \'PRAGMA integrity_check\',\n                \'sqlite3_backup\', \'cp \', \'rsync\')\n\n\ntry:\n    data = json.load(sys.stdin)\n    command = (data.get(\'tool_input\') or {}).get(\'command\', \'\')\nexcept Exception:\n    sys.exit(0)\n\nif not command or _MARKER not in command:\n    sys.exit(0)\n\nif any(op in command for op in _OPERATIONAL):\n    sys.exit(0)\n\nprint(__DENIAL__.format(call=_CALL), file=sys.stderr)\nsys.exit(2)\n'


def build_check_store_hook() -> str:
    """Render the store guard with its marker, route and denial embedded.

    The denial is ``_gate_contract.STORE_DENIAL_TEMPLATE``, spliced: the
    neutral core every other provider runs reads the same constant.
    """
    from ._gate_contract import STORE_DENIAL_TEMPLATE, compile_store_guard
    guard = compile_store_guard()
    if not guard:
        return ""
    return CHECK_STORE_HOOK_SRC.replace(
        "__MARKER__", repr(guard["marker"])
    ).replace("__CALL__", repr(guard["call"])).replace(
        "__DENIAL__", repr(STORE_DENIAL_TEMPLATE)
    )


# Tools an unbootstrapped caller may still reach. Mirrors
# mcp_middleware._PRE_BOOTSTRAP_ALLOWLIST -- the middleware owns the top-level
# session, this hook owns nested agents, and the two must not disagree about
# what bootstrap itself needs.
_AGENT_GATE_ALLOWLIST = ("bootstrap", "get_profile", "list_projects", "get_project")


CHECK_AGENT_BOOTSTRAP_HOOK = """\
#!/usr/bin/env python3
# PreToolUse hook: nested agents must bootstrap before reaching okuro tools.
# Auto-generated by okuro. Do not edit manually.
# Exit 0 = allow, Exit 2 = block with feedback
#
# WHY THIS EXISTS AT THE HOOK LAYER AND NOT IN mcp_middleware.
#
# The middleware's A8 gate reads get_session_state()["bootstrapped"], and
# session_state is keyed by TRANSPORT. Under stdio there is exactly one key, so
# a nested agent spawned in the client's own process arrives at a gate the
# parent already opened -- it reaches every okuro tool having never received
# the behavioural contract, the routing table or the Recent section. That is
# pinned by tests/sense/test_bootstrap_gate_nesting.py, whose strict xfail is
# the desired behaviour this hook supplies.
#
# The middleware cannot fix it: over one transport it cannot tell callers
# apart. Four detection strategies were evaluated and rejected (artifact
# aad04e81); the decisive objection was that a second bootstrap on a live
# transport is also what a human produces after /clear, so gating on it would
# trade a machine-only bug for a human-facing regression.
#
# The hook layer does not have that problem. Measured 2026-07-28: the
# PreToolUse payload carries `agent_id` and `agent_type` for a nested agent and
# omits them for the top-level session, while session_id, transcript_path, cwd,
# prompt_id and the whole CLAUDE_* environment are IDENTICAL for both. agent_id
# is therefore an unambiguous discriminator, and a human after /clear never has
# one. Confirmed in the same run: PreToolUse matchers do fire on mcp__okuro__*
# tool names, and settings.json is re-read live.
#
# Scope discipline: absent agent_id this hook exits 0 immediately. The
# top-level session keeps the middleware's gate untouched, and okuro's
# provider-agnostic _NONINTERACTIVE_ENV spawn contract is not involved at all.
import sys, json, os, re, time

_ALLOWLIST = __ALLOWLIST__
_PREFIX = 'mcp__okuro__'
_STATE_DIR = os.path.expanduser('~/.cache/okuro-agent-bootstrap')
_TTL = 86400  # agent ids are single-use; forget them after a day
_CALL_TTL = 600  # a per-call slot lives for one call; a server consumes it at once


def _marker(agent_id):
    return os.path.join(_STATE_DIR, agent_id)


def _sweep_calls():
    # Per-call slots a server did not consume (one older than this hook's
    # contract, a call that never arrived). One per okuro call, so they are
    # swept on every write, not once a day. Never fatal.
    try:
        now = time.time()
        for name in os.listdir(_STATE_DIR):
            if not name.startswith('.call.'):
                continue
            p = os.path.join(_STATE_DIR, name)
            try:
                if now - os.stat(p).st_mtime > _CALL_TTL:
                    os.unlink(p)
            except OSError:
                pass
    except OSError:
        pass


def _sweep():
    # Unbounded growth otherwise: every subagent mints a fresh id. Best-effort
    # and never fatal -- a failed sweep must not block a tool call.
    try:
        now = time.time()
        for name in os.listdir(_STATE_DIR):
            p = os.path.join(_STATE_DIR, name)
            try:
                if now - os.stat(p).st_mtime > _TTL:
                    os.unlink(p)
            except OSError:
                pass
    except OSError:
        pass


try:
    data = json.load(sys.stdin)
except Exception:
    sys.exit(0)

agent_id = data.get('agent_id')
tool = data.get('tool_name') or ''

# WHO IS CALLING -- published for the MCP server, which cannot tell.
#
# Under stdio the server is a child of the client, so the parent session and
# every nested agent share one connection and therefore one compliance state
# dict. Rotating that dict on each new bootstrap stopped children inheriting a
# parent's counters, but left the mirror defect: when the parent resumes after
# a child exits, it is holding the CHILD's state -- its own memory_consulted,
# tool_calls and compliance flags are gone. Forcing subagents to bootstrap made
# that the common case rather than the rare one.
#
# The prior analysis concluded a fix "needs a parent signal stdio does not
# carry". It does not carry one -- but this hook has it. agent_id is present
# for a nested agent and absent for the top-level session, and PreToolUse runs
# BEFORE the server handles the call, so writing it here is ordered correctly.
#
# NOT single-writer: parallel nested agents of ONE session each write it.
# Measured 2026-10-19 (relay P6): two parallel subagents' calls interleaved on
# one MCP server, so between agent A's write and A's call reaching the server,
# agent B could overwrite the slot. Hence the per-CALL slot below.
#
# ONE SLOT PER CALL, `.call.<tool_use_id>`, read first. The payload's
# tool_use_id IS the `_meta["claudecode/toolUseId"]` of the MCP tools/call that
# follows (measured 8 of 8, verbatim), and the server holds that id for the
# call it serves, so it reads exactly its own call's agent and deletes the
# slot. Race-free, whatever the other agents of the session do.
#
# THE CALL'S CLIENT SESSION, `.call.<tool_use_id>.sid`, written first (the
# agent file is the commit). The server cannot know which client session a
# call belongs to: it holds the id its process was STARTED with, and Claude
# Code's /clear mints a new session id inside the same process without
# restarting its MCP children. Measured 2026-11-28: shim a014d6af..., every
# payload 7c93d48a..., so the cortex-tried marker went under the old id and
# check-grep, which keys by this payload's session_id, refused every hunt.
# This payload's own session_id, carried by the same call id, ends that.
#
# ONE SLOT PER CLIENT SESSION, `.current.<session_id>`, the fallback. The bare `.current` is
# one file for every Claude Code session on the machine; under the relay one
# okuro service reads it for all of them, so session B's call adopted session
# A's nested agent. The server reads the slot of the session it serves
# (session_state.caller_identity_path). Written via rename, so a reader never
# sees a half-written id. The bare file is still written for servers that
# predate the slots, until none of those runs any more.
if tool.startswith(_PREFIX):
    try:
        os.makedirs(_STATE_DIR, exist_ok=True)
        with open(os.path.join(_STATE_DIR, '.current'), 'w') as _cf:
            _cf.write(str(agent_id or ''))
        _sid = str(data.get('session_id') or '')
        if re.fullmatch(r'[A-Za-z0-9_-]{1,128}', _sid):
            _slot = os.path.join(_STATE_DIR, '.current.' + _sid)
            _tmp = _slot + '.' + str(os.getpid()) + '.tmp'
            with open(_tmp, 'w') as _sf:
                _sf.write(str(agent_id or ''))
            os.replace(_tmp, _slot)
        _tuid = str(data.get('tool_use_id') or '')
        if re.fullmatch(r'[A-Za-z0-9_-]{1,128}', _tuid):
            _call = os.path.join(_STATE_DIR, '.call.' + _tuid)
            if re.fullmatch(r'[A-Za-z0-9_-]{1,128}', _sid):
                _tmp = _call + '.sid.' + str(os.getpid()) + '.tmp'
                with open(_tmp, 'w') as _sf:
                    _sf.write(_sid)
                os.replace(_tmp, _call + '.sid')
            _tmp = _call + '.' + str(os.getpid()) + '.tmp'
            with open(_tmp, 'w') as _sf:
                _sf.write(str(agent_id or ''))
            os.replace(_tmp, _call)
            _sweep_calls()
    except OSError:
        pass  # the server falls back to one shared dict -- today's behaviour

# Top-level session -- mcp_middleware's A8 gate already covers it.
if not agent_id or not tool.startswith(_PREFIX):
    sys.exit(0)

# Defensive: the id becomes a filename. Anything unexpected, allow rather than
# risk a path escape or a spurious refusal.
if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', str(agent_id)):
    sys.exit(0)

short = tool[len(_PREFIX):]

if short in _ALLOWLIST:
    if short == 'bootstrap':
        # Marked optimistically: PreToolUse runs before the call, so a failed
        # bootstrap still clears the gate. Acceptable -- the agent sees the
        # error itself, and the alternative is refusing an agent that DID
        # bootstrap because okuro happened to be briefly unavailable.
        try:
            os.makedirs(_STATE_DIR, exist_ok=True)
            open(_marker(agent_id), 'w').close()
            _sweep()
        except OSError:
            pass
    sys.exit(0)

if os.path.exists(_marker(agent_id)):
    sys.exit(0)

print(
    'REJECTED: `' + tool + '` is not available to a subagent before bootstrap.'
    + chr(10) + chr(10)
    + '>> CALL THIS NOW:' + chr(10)
    + "   mcp__okuro__bootstrap(task_hint='<your task>', provider='claude-code')"
    + chr(10) + chr(10)
    + '>> You are a SUBAGENT. You did not inherit your parent bootstrap -- it'
    + chr(10)
    + '   loaded the contract into the parent context, not yours. Without your'
    + chr(10)
    + '   own call you have no behavioural contract, no tool-routing table and'
    + chr(10)
    + '   no record of what changed recently.' + chr(10) + chr(10)
    + '>> Do NOT work around this by importing okuro Python directly or reading'
    + chr(10)
    + '   ~/.okuro/okuro.db yourself. Skipping bootstrap means working without'
    + chr(10)
    + '   the rules, not merely without the data.',
    file=sys.stderr,
)
sys.exit(2)
"""


def build_check_grep_hook() -> str:
    """Splice the SHARED sequence check into the grep gate.

    Same reason `build_check_system_hook` splices the matcher: the emitter owns
    the payload and allow shape, the contract owns the DECISION.

    The template alone is NOT a runnable hook -- it still carries the
    `__CORTEX_SEQUENCE__` placeholder. That is why the constant is named
    `..._TEMPLATE`: a test wrote the raw string to disk and got a NameError at
    the placeholder line, which is the right failure but only because the name
    was wrong first.
    """
    from ._gate_contract import (
        CORTEX_SEQUENCE_SRC,
        HUNT_DETECT_SRC,
        HUNT_SHELL_DENIAL,
        HUNT_TOOL_DENIAL_TEMPLATE,
    )

    return (
        CHECK_GREP_HOOK_TEMPLATE
        .replace("__HUNT_DETECT__", HUNT_DETECT_SRC.strip())
        .replace("__CORTEX_SEQUENCE__", CORTEX_SEQUENCE_SRC.strip())
        # The denials too: the contract owns what the agent is told, the
        # template owns only the payload and the exit code.
        .replace("__HUNT_SHELL_DENIAL__", repr(HUNT_SHELL_DENIAL))
        .replace("__HUNT_TOOL_DENIAL__", repr(HUNT_TOOL_DENIAL_TEMPLATE))
    )


def build_check_agent_bootstrap_hook() -> str:
    return CHECK_AGENT_BOOTSTRAP_HOOK.replace(
        "__ALLOWLIST__", repr(_AGENT_GATE_ALLOWLIST)
    )


# STASH, CONSUMER SIDE. The rule (why pop/apply/branch can only be refused
# pre-execution, the 2026-10-08 incident, scope and escapes) moved to
# `_gate_contract.GIT_STASH_RULE_SRC` so every provider's shell gate carries
# it. Claude Code sees the whole command before any of it runs, so refusing
# here stops the chain at its first segment; this template is only the payload
# shim around the shared `_stash_refusal`.
CHECK_GIT_STASH_TEMPLATE = r'''#!/usr/bin/env python3
# PreToolUse hook: `git stash pop|apply|branch` in a repo whose stash stack is shared by every worktree
# Auto-generated by okuro. Do not edit manually.
# Exit 0 = allow, Exit 2 = block with feedback
import json, os, re, shlex, subprocess, sys

__STASH_RULE__


try:
    data = json.load(sys.stdin)
    command = (data.get('tool_input') or {}).get('command', '')
    cwd = data.get('cwd') or os.getcwd()
except Exception:
    sys.exit(0)

refusal = _stash_refusal(command, cwd)
if refusal:
    print(refusal, file=sys.stderr)
    sys.exit(2)
sys.exit(0)
'''


def build_check_git_stash_hook() -> str:
    """Splice the SHARED stash rule (``_gate_contract.GIT_STASH_RULE_SRC``) into Claude Code's payload shim."""
    from ._gate_contract import GIT_STASH_RULE_SRC

    return CHECK_GIT_STASH_TEMPLATE.replace("__STASH_RULE__", GIT_STASH_RULE_SRC.strip())


CHECK_GIT_STASH_HOOK = build_check_git_stash_hook()


CHECK_READ_TEMPLATE = """\
#!/usr/bin/env python3
# PreToolUse hook: redirects large Read calls to cortex_read_header + cortex_read_section
# Auto-generated by okuro. Do not edit manually.
# Exit 0 = allow, Exit 2 = block with feedback
#
# Rationale: `Read(full_file)` on large source files blows token budget when
# `cortex_read_header(path)` + `cortex_read_section(path, start_line, end_line)`
# do the same job with 5-10x less context. This hook blocks large in-project
# Reads so agents reach for cortex first. Small files (configs, READMEs,
# short source) pass through — cortex header on a 50-line file is overkill.
import sys, json, os
""" + _CORTEX_DETECT_FN + """

__READ_RULE__


try:
    data = json.load(sys.stdin)
    ti = data.get('tool_input', {})
    file_path = ti.get('file_path', '')
    offset = ti.get('offset')
    limit = ti.get('limit')
    # The session's directory, from the payload: the hook process's own cwd is
    # not guaranteed to be it (todo 03dba8f6).
    session_cwd = data.get('cwd') or os.getcwd()
except Exception:
    sys.exit(0)

refusal = _read_refusal(file_path, limit, session_cwd)
if refusal:
    print(refusal, file=sys.stderr)
    sys.exit(2)
sys.exit(0)
"""


def build_check_read_hook() -> str:
    """Splice the SHARED read rule (``_gate_contract.READ_RULE_SRC``) into Claude Code's payload shim. The project
    root is the payload's cwd (the session's directory), the hook process's cwd only when the payload has none."""
    from ._gate_contract import READ_RULE_SRC

    return CHECK_READ_TEMPLATE.replace("__READ_RULE__", READ_RULE_SRC.strip())


CHECK_READ_HOOK = build_check_read_hook()


USER_PROMPT_PROFILE_HOOK = r"""#!/usr/bin/env python3
# UserPromptSubmit hook: inject concise user-profile context for this turn.
# Auto-generated by okuro. Do not edit manually.
import sys, json, os

CONTEXT_PATH = os.path.expanduser("~/.okuro/profile-turn-context.txt")


def _exit_clean():
    sys.exit(0)


if not os.path.isfile(CONTEXT_PATH):
    _exit_clean()

try:
    with open(CONTEXT_PATH) as _f:
        context = _f.read().strip()
except Exception:
    _exit_clean()

if not context:
    _exit_clean()

try:
    json.load(sys.stdin)
except Exception:
    pass

print(json.dumps({
    "hookSpecificOutput": {
        "hookEventName": "UserPromptSubmit",
        "additionalContext": context,
    }
}))
sys.exit(0)
"""


# NOT INSTALLED since 2026-11-24 (see _RETIRED_HOOK_FILENAMES). Kept as the
# reference text: okuro.sense.providers._profile_compliance.detect_profile_violations
# is a line-for-line transcription of it, pinned by tests/trace/test_ingest_detectors.py,
# and okuro.measure.comm replays it. What it did as a Stop hook:
# Stop hook that enforces the active user profile's communication preferences.
# Reads ~/.okuro/profile-hook-rules.json (written at install time + on profile
# update). Inspects the last assistant message in the transcript and runs
# deterministic detectors. On a violation: appends a JSONL entry to the
# violations log (~/.okuro/profile-violations.jsonl) and exits clean (0).
# We never emit decision:block — forcing redrafts costs more output tokens
# than the original (already-emitted) violation. Logging gives full
# observability for tuning without doubling the API bill. Also exits
# clean on any error, missing rules file, or `stop_hook_active` flag.
PROFILE_COMPLIANCE_HOOK = r"""#!/usr/bin/env python3
# Stop hook: log user profile communication violations (no redraft).
# Auto-generated by okuro. Do not edit manually.
import sys, json, os, re, time

RULES_PATH = os.path.expanduser("~/.okuro/profile-hook-rules.json")
DEFAULT_LOG_PATH = os.path.expanduser("~/.okuro/profile-violations.jsonl")


def _exit_clean():
    sys.exit(0)


# Soft-fail when rules cache is missing — a stale install must never block.
if not os.path.isfile(RULES_PATH):
    _exit_clean()

try:
    with open(RULES_PATH) as _f:
        rules = json.load(_f)
except Exception:
    _exit_clean()

if not isinstance(rules, dict) or not rules.get("enabled", True):
    _exit_clean()

try:
    data = json.load(sys.stdin)
except Exception:
    _exit_clean()

# Loop guard: Claude Code sets stop_hook_active=True when re-firing after a
# block. We never block twice in a row — one nudge is enforcement, two is a
# trap.
if data.get("stop_hook_active"):
    _exit_clean()

transcript_path = data.get("transcript_path")
if not transcript_path or not os.path.isfile(transcript_path):
    _exit_clean()

last_text = None
try:
    with open(transcript_path) as _t:
        for _line in _t:
            _line = _line.strip()
            if not _line:
                continue
            try:
                rec = json.loads(_line)
            except Exception:
                continue
            if rec.get("type") != "assistant":
                continue
            msg = rec.get("message") or {}
            content = msg.get("content")
            if isinstance(content, list):
                parts = [
                    c.get("text", "")
                    for c in content
                    if isinstance(c, dict) and c.get("type") == "text"
                ]
                joined = "\n".join(p for p in parts if p)
                if joined.strip():
                    last_text = joined
            elif isinstance(content, str) and content.strip():
                last_text = content
except Exception:
    _exit_clean()

if not last_text:
    _exit_clean()

# Escape hatch: agent (or user, by quoting) can flag intentional verbose output.
if "[verbose-ok]" in last_text or "<no-compliance-check>" in last_text:
    _exit_clean()

violations = []

first_line = ""
for _line in last_text.splitlines():
    _line = _line.strip()
    if _line:
        first_line = _line
        break


# SHARED LIST-BLOCK CLASSIFIER — one definition, every detector.
#
# CLASS this fixes: a markdown block classifier that enumerates UNORDERED list
# markers and forgets ORDERED ones. "-*+" was recognised as list syntax; "1."
# and "1)" were not. Two detectors shared the assumption and failed in
# OPPOSITE directions from it:
#
#   items_per_level  under-fired — `^\s*[-*+]\s+\S` never matched "1. ", so a
#                    numbered list of any length never tripped the cap.
#   long_paragraph   over-fired — a block starting with a digit was treated as
#                    prose, and the sentence splitter then counted the markers
#                    themselves ("1. ", "2. ", "3. ") as sentence boundaries.
#                    A 3-item numbered list therefore opened at 3 phantom
#                    sentences against max_sentences=4.
#
# MEASURED 2026-09-08 over 30 days of ~/.okuro/profile-violations.jsonl (3,927
# turns, 16 long_paragraph hits): 8 of the 12 resolvable hits were ordered
# lists — 67% of the signal was the detector punishing the exact format the
# profile ASKS for. Same failure the retired bare-hex show_ids arm was retired
# for: do not penalise the desired output.
#
# Keep both marker sets here. A detector that needs "is this a list?" must ask
# this function, never re-derive a marker set of its own.
_LIST_LINE_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+\S")


def _is_list_line(line):
    # True when `line` opens a markdown list item, ordered or unordered.
    return bool(_LIST_LINE_RE.match(line))


def _is_list_block(para):
    # True when a paragraph's first non-empty line opens a list item.
    for _pl in para.splitlines():
        if _pl.strip():
            return _is_list_line(_pl)
    return False


# SHARED FENCE STRIPPER — one definition, same rule as _is_list_line above.
#
# A detector that needs "is this prose?" must not re-derive fence tracking of
# its own. long_paragraph already tracked fences; section_numbering scanned the
# RAW text, so a Python comment inside a code block --
#
#     ```python
#     # 1. claim the task
#     ```
#
# -- matches ^#{1,6}\\s*\\d+[.)]\\s exactly like a markdown heading does, and
# fired a violation on a code sample. That is the same defect twice retired in
# this file already: the bare-hex show_ids arm, and long_paragraph counting
# ordered-list markers as sentences. Do not penalise the desired output.
#
# Caught 2026-09-09 while measuring section_numbering for block mode. Blocking
# it un-fixed would have refused a turn over a code comment.
def _strip_fences(text):
    # Drop fenced code blocks. An unterminated fence swallows the rest, which
    # is the safe direction: it can only SUPPRESS a finding, never invent one.
    _out, _fence = [], False
    for _line in text.splitlines():
        if _line.lstrip().startswith("```"):
            _fence = not _fence
            continue
        if not _fence:
            _out.append(_line)
    return "\n".join(_out)


_prose_text = _strip_fences(last_text)

# Detector: numbered section headings ("## 1. Foo", "### 2) Bar")
if rules.get("section_numbering") is False:
    if re.search(r"^#{1,6}\s*\d+[\.\)]\s", _prose_text, re.M):
        violations.append(
            "section_numbering=false but heading like '## 1.' / '### 2)' detected"
        )

# Detector: IDs in body (UUIDs, short hex hashes wrapped in backticks)
if rules.get("show_ids") is False:
    if re.search(
        r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b",
        last_text,
    ):
        violations.append("show_ids=false but UUID present in body")
    # The bare-hex arm was RETIRED 2026-07-19. It fired on 24.8% of all
    # assistant messages (90 of 363 sampled) and every single match was a
    # commit hash, artifact id or handover id doing referential work — the
    # exact identifiers the tool protocol mandates creating and the Working
    # Rules mandate committing. okuro required the id, then logged a violation for
    # reporting it, so compliance made the output strictly worse: the user
    # could no longer locate their own commit or artifact.
    #
    # The regex cannot distinguish USE from MENTION and never could: `a5d6f50a`
    # in "committed a5d6f50a" is the payload, not clutter. It also caught bare
    # decimals — an epoch, a byte count, a max_tokens value.
    #
    # The UUID arm above is kept. That IS the stated pet peeve: a 36-char
    # opaque identifier inlined in prose is clutter with no referential value
    # to a human reader, and okuro's own renderers shorten them to 8 chars.
    #
    # If this is ever reinstated, it must gate on the id being unexplained —
    # not on its mere presence. Do not reintroduce a rule that penalises
    # citing evidence.
    pass

# Detector: contiguous list block exceeds items_per_level
ipl = rules.get("items_per_level")
if isinstance(ipl, int) and ipl > 0:
    run = 0
    max_run = 0
    for _line in last_text.splitlines():
        if _is_list_line(_line):
            run += 1
            if run > max_run:
                max_run = run
        else:
            run = 0
    if max_run > ipl:
        violations.append(
            "items_per_level=" + str(ipl) + " but list block has " + str(max_run) + " items"
        )

# Detector: long prose paragraphs (when profile prefers tables/bullets)
if rules.get("avoid_long_paragraphs"):
    max_sentences = int(rules.get("max_sentences_per_paragraph", 4))
    min_chars = int(rules.get("long_paragraph_min_chars", 400))
    paragraphs = re.split(r"\n\s*\n", last_text)
    # PROSE IS A PROPERTY OF A LINE, NOT OF A PARAGRAPH'S FIRST CHARACTER.
    #
    # The old classifier read `ps[0]` and decided the whole block. That is
    # wrong in both directions, because one blank-line-delimited paragraph
    # routinely holds several block types:
    #
    #   "**What should fire:**\n```\n…code…\n```"   label + fence, one paragraph
    #   "**The point:**\n- a\n- b"                   bold lead-in + list
    #
    # First-char classification either skipped the whole thing on a `*` it
    # did not understand (missing real prose) or, once `*` was removed from
    # the set, counted an entire fenced block as prose. Both were observed.
    #
    # So: walk lines, drop every non-prose line, count what is left. Fence
    # state is tracked across the WHOLE text because a paragraph can open a
    # fence its successor closes.
    _fence = False
    for _p in paragraphs:
        _kept = []
        _in_list = False
        for _l in _p.splitlines():
            _s = _l.strip()
            if _s.startswith("```"):
                _fence = not _fence
                _in_list = False
                continue
            if _fence or not _s:
                continue
            if _is_list_line(_l):
                _in_list = True
                continue
            # An indented line under a list item is that item's continuation,
            # not a new prose sentence.
            if _in_list and _l[:1] in " \t":
                continue
            if _s[0] in "|#>":
                continue
            _in_list = False
            _kept.append(_s)
        ps = " ".join(_kept).strip()
        if not ps:
            continue
        sentence_count = len(re.findall(r"[.!?](?:\s|$)", ps))
        if sentence_count > max_sentences and len(ps) >= min_chars:
            violations.append(
                "long_paragraph: " + str(sentence_count) +
                "-sentence prose paragraph (" + str(len(ps)) + " chars; profile prefers tables/bullets)"
            )
            break

# Detector: profile says lead with answer/no filler, but response opens with filler.
if rules.get("avoid_preamble"):
    if re.match(
        r"(?i)^(sure|certainly|absolutely|of course|happy to|i['’]?d be happy to|"
        r"i can help|let me|great question|good question)\b",
        first_line,
    ):
        violations.append(
            "avoid_preamble=true but response starts with filler/preamble"
        )

# Detector: profile dislikes restating the question/request as the opening.
if rules.get("avoid_question_restatement"):
    if re.match(
        r"(?i)^(you asked|you want(?:ed)?|your request|the request|the question)\b",
        first_line,
    ):
        violations.append(
            "avoid_question_restatement=true but response opens by restating the request"
        )

# Detector: REPLY VOLUME — log-only (2026-07-29, WP5/I12).
#
# The gap this closes: every one of the seven replies the user identified as
# failures fired ZERO detectors. They were not preamble, not long single
# paragraphs, not ID clutter — they were simply too much text, 2,032-3,560
# prose chars each. A stated preference with no instrument cannot be measured,
# improved, or argued with.
#
# PROSE CHARS, not total: fenced code and table rows are the formats the
# profile ASKS for, so counting them would penalise the desired shape. A
# 3,000-char reply that is mostly a table is a good reply.
#
# 2,000 is PROVISIONAL, derived from the labelled session's floor (2,032) and
# nothing else. LOG ONLY, like every detector here since the forced-rewrite
# switch was removed (2026-11-28).
_rv_min = int(rules.get("reply_volume_min_chars", 0) or 0)
if _rv_min > 0:
    _prose = 0
    _in_fence = False
    for _line in last_text.splitlines():
        _s = _line.strip()
        if _s.startswith("```"):
            _in_fence = not _in_fence
            continue
        if _in_fence or _s.startswith("|"):
            continue
        _prose += len(_s)
    if _prose >= _rv_min:
        violations.append(
            "reply_volume: " + str(_prose) + " prose chars (excl. code fences "
            "and table rows; log-only threshold " + str(_rv_min) + ")"
        )

# ALWAYS log, violation or not — the record IS the denominator.
#
# This used to exit before logging when a turn was clean, so the log held only
# turns that failed. Every rate computed from it was therefore
# violations-per-violating-turn, i.e. 100% by construction, and the
# failure-modes block could only ever print bare counts. "13" reads as a
# crisis at 30 turns and as noise at 3,000.
log_path = rules.get("violations_log_path") or DEFAULT_LOG_PATH
try:
    log_dir = os.path.dirname(log_path)
    if log_dir:
        os.makedirs(log_dir, exist_ok=True)
    record = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "provider": "claude",
        "transcript_path": transcript_path,
        "first_line": first_line[:200],
        "violations": violations,
    }
    with open(log_path, "a") as _lf:
        _lf.write(json.dumps(record) + "\n")
except Exception:
    pass  # logging is best-effort — never break the user's session

# NO REFUSAL. This reference body once refused a finished reply when the rules
# said `mode: "block"` or named it in `block_detectors` (the forced rewrite).
# The hook retired 2026-11-24 and the owner removed the switch 2026-11-28
# (batch 2 item 9 = A, todo 64a75ef8): it only detects and logs, which is all
# okuro.measure.comm replays it for.

_exit_clean()
"""


# --------------------------------------------------------------------------
# Context Relay hook — every relay event. The event name is read from the
# payload's `hook_event_name`, so one script serves all four registrations.
# Exit 0 with no output on any failure: the relay must never break the agent.
# The one deliberate non-zero exit (2) is the PreCompact hold, decided inside
# okuro.relay.engine.
# --------------------------------------------------------------------------
CONTEXT_RELAY_HOOK = """#!__OKURO_PYTHON__
# Context Relay hook (PostToolUse, UserPromptSubmit, PreCompact, SessionStart).
# Auto-generated by okuro. Do not edit manually.
import sys
try:
    from okuro.relay.hook import main
except Exception:
    sys.exit(0)
sys.exit(main(["claude-code"]))
"""


# --------------------------------------------------------------------------
# Subagent contract (owner decision 2026-11-24, report 35e8bd84). The two
# hooks (check-agent-brief.py on PreToolUse(Agent|Task), subagent-closeout.py
# on SubagentStop) are GENERATED from okuro.sense.providers._hook_registry:
# the spec there names the neutral core (okuro.sense.brief_contract.gate_spawn,
# okuro.sense.closeout.gate_return), the Claude emission names the event and
# matcher, and run_hook() holds Claude Code's payload shim and contract (exit 2
# + stderr for a refused spawn; {"decision": "block"} once per agent_id for a
# stop). Codex, Antigravity and Cursor are emitted from the same specs.
# --------------------------------------------------------------------------


@register
class ClaudeAdapter(ProviderAdapter):
    name = "claude"

    def skills_dir(self) -> str:
        """Claude Code reads user skills from ~/.claude/skills/<name>/SKILL.md; /<name> starts one."""
        return os.path.expanduser("~/.claude/skills")

    def footprint(self) -> list[dict]:
        """Everything okuro writes for Claude Code. settings.json is the user's: okuro's hooks (marker or script
        name), its outputStyle and autoCompactWindow values and its deny rules go — every other key stays."""
        from okuro.keyring.agent_deny import claude_deny_rules
        from okuro.relay.policy import CLAUDE_COMPACT_AT

        from . import _footprint as fp

        scripts, names = fp.hook_scripts(self.name, ".claude/hooks", retired=_RETIRED_HOOK_FILENAMES)
        return [
            fp.owned_file(".claude/CLAUDE.md", role="instructions"),
            fp.owned_file(f".claude/output-styles/{self._OUTPUT_STYLE_FILENAME}", guard=self._OUTPUT_STYLE_NAME),
            *scripts,
            fp.owned_hooks(".claude/settings.json", names),
            fp.owned_json_values(
                ".claude/settings.json",
                equals={"outputStyle": self._OUTPUT_STYLE_NAME, "autoCompactWindow": CLAUDE_COMPACT_AT},
                members={"permissions.deny": claude_deny_rules()},
            ),
            fp.owned_file(".claude/.settings.json.okuro.lock", guard=None),
            fp.owned_file(".claude/settings.json.okuro.bak", guard=None,
                          when="settings.json held the user's own hooks at okuro's first merge"),
            fp.owned_file(".claude/projects/*/memory/MEMORY.md", guard=_CLAUDE_MEMORY_STUB.splitlines()[0],
                          when="a Claude Code project memory folder exists"),
            *fp.skill_files(self.name, ".claude/skills"),
            *fp.mcp_entries(self.name),
            fp.owned_mcp(".mcp.json", "json", "mcpServers", fp.server_names(),
                         legacy="Claude Code project-scope entry canon wrote before 2026-07-17; deploy strips it"),
        ]

    def detect(self) -> bool:
        return shutil.which("claude") is not None

    def generate_instructions(self) -> list[str]:
        from ..bootstrap.sections import build_behavioral_section
        from ._deployment import write_managed
        from .template import build_instructions
        generated = []

        # User-level ~/.claude/CLAUDE.md (auto-loaded by Claude Code for every session)
        #
        # write_managed records the written file's hash in the provenance
        # manifest under ~/.okuro. That record is what `okuro doctor` reads to
        # decide the file is deployed — the "# Auto-generated by okuro" banner
        # it replaced was a maintainer note living inside an agent's
        # highest-priority instructions (see _deployment.py).
        behavioral = build_behavioral_section()
        claude_dir = os.path.expanduser("~/.claude")
        os.makedirs(claude_dir, exist_ok=True)
        claude_md_path = os.path.join(claude_dir, "CLAUDE.md")
        generated.append(
            write_managed(
                claude_md_path,
                build_instructions("claude-code", behavioral),
                self.name,
            )
        )

        # System-tier Output Style — the highest-weight channel. Claude Code
        # APPENDS an output style's body to the SYSTEM prompt, above the
        # user-message tier where CLAUDE.md and the per-turn hook land. This
        # is generated from the SAME profile-driven directive as the hook
        # payload, and activated merge-safely in settings.json. Lives in
        # generate_instructions() (not install_hooks) so the settings-edit
        # regen path — which calls only generate_instructions — keeps it in
        # sync for existing users too.
        generated.extend(self._write_output_style(claude_dir))

        # A1: enforce single memory store. Claude Code's per-project
        # auto-memory folder has historically accumulated stale .md files
        # with references to dead MCPs (tm-launcher, tm-cortex, ...).
        # Archive any non-stub file and (re)write the MEMORY.md pointer.
        generated.extend(self._sync_project_memory(claude_dir))

        # D2b: AGENT-CONTEXT.md is deprecated — bootstrap() is the live
        # context. Delete any copies we can reach.
        generated.extend(self._wipe_agent_context_files())

        return generated

    # -----------------------------------------------------------------
    # System-tier Output Style — highest instruction weight
    # -----------------------------------------------------------------

    # The style name is what settings.json `outputStyle` references and what
    # Claude Code shows in the `/config` picker. Keep it stable — renaming it
    # orphans the activation. Filename == name-without-extension by Claude
    # Code's own default, but we set the frontmatter `name` explicitly.
    _OUTPUT_STYLE_NAME = "Okuro Communication"
    _OUTPUT_STYLE_FILENAME = "okuro-communication.md"

    def _write_output_style(self, claude_dir: str) -> list[str]:
        """Write ~/.claude/output-styles/okuro-communication.md and activate it.

        The body is the shared profile-driven communication directive — the
        same builder that feeds the per-turn hook — so the system-tier and
        context-tier channels can never drift. Activation sets settings.json
        `outputStyle` to the style name, merge-safely (only that one key).

        Best-effort: a failure to write or activate is logged and skipped so
        it never blocks CLAUDE.md / hook generation.
        """
        from ._deployment import write_managed
        from ._profile_compliance import build_comm_directive

        touched: list[str] = []
        try:
            styles_dir = os.path.join(claude_dir, "output-styles")
            os.makedirs(styles_dir, exist_ok=True)
            directive = build_comm_directive()
            style_path = os.path.join(styles_dir, self._OUTPUT_STYLE_FILENAME)
            # Recorded like CLAUDE.md: okuro owns every byte of this file and
            # rewrites it every 5 min, so a hand edit here vanishes just as
            # silently — and this one is system-tier.
            touched.append(
                write_managed(
                    style_path, self._render_output_style(directive), self.name
                )
            )
        except OSError as e:
            log.warning("output-style file write failed: %s", e)
            return touched

        settings_path = os.path.join(claude_dir, "settings.json")
        try:
            if self._activate_output_style(settings_path, self._OUTPUT_STYLE_NAME):
                touched.append(settings_path)
        except SettingsCorruptError as e:
            # A corrupt settings.json must not nuke instruction regen. The
            # style file is already written; activation resumes once the user
            # repairs the file (a .corrupt-<ts> copy was dropped alongside).
            log.warning("output-style activation skipped — %s", e)
        except Exception as e:  # noqa: BLE001
            log.warning("output-style activation failed: %s", e)
        return touched

    @classmethod
    def _render_output_style(cls, directive: str) -> str:
        """Render the output-style markdown: YAML frontmatter + directive body.

        ``keep-coding-instructions: true`` is REQUIRED. Without it, activating
        an output style makes Claude Code STRIP its built-in software-
        engineering instructions (scoping, verification, comment discipline) —
        which would cripple code work. We only add a communication layer, so
        the coding instructions must stay.
        """
        body = directive.strip() if directive and directive.strip() else (
            "Lead with the answer. Prefer tables and bullet lists over prose. "
            "Keep replies concise."
        )
        # THIS FILE IS APPENDED TO THE SYSTEM PROMPT — the highest-weight
        # channel okuro owns. It carried, in its first body line, an install
        # instruction addressed to the owner: "Do not edit manually — edits are
        # overwritten on the next profile change or `okuro install`." The model
        # cannot edit the file and cannot run the installer; the sentence did
        # nothing except spend system-prompt weight telling the agent about
        # okuro's build process. Verified first-person: it was readable in a
        # live session's own system prompt.
        #
        # Frontmatter is the ONE place a generated-file note is defensible —
        # it is metadata a human sees when opening the file — but the
        # description string is also rendered in Claude Code's style picker,
        # so it says what the style DOES and nothing about how it was made.
        return (
            "---\n"
            f"name: {cls._OUTPUT_STYLE_NAME}\n"
            "description: Okuro communication protocol — answer-first, "
            "tables/bullets, concise.\n"
            "keep-coding-instructions: true\n"
            "---\n"
            "\n"
            + body
            + "\n"
        )

    def _activate_output_style(self, settings_path: str, style_name: str) -> bool:
        """Merge-safely set ``outputStyle`` in settings.json. Returns True if written.

        Touches ONLY the ``outputStyle`` key — every other key (hooks, user
        config) is preserved. Idempotent: if already set to ``style_name`` we
        skip the rewrite so a burst of regens doesn't churn the file. Shares
        the same advisory lock as the hook merge so the two settings writers
        never race.
        """
        claude_dir = os.path.dirname(settings_path)
        os.makedirs(claude_dir, exist_ok=True)
        lock_path = os.path.join(claude_dir, ".settings.json.okuro.lock")
        with self._settings_lock(lock_path):
            existing = self._read_existing_settings(settings_path)
            if existing.get("outputStyle") == style_name:
                return False
            new_settings = dict(existing)
            new_settings["outputStyle"] = style_name
            self._atomic_write_json(settings_path, new_settings)
        return True

    # -----------------------------------------------------------------
    # A1 — project-memory folder as a pointer, not a store
    # -----------------------------------------------------------------

    def _sync_project_memory(self, claude_dir: str) -> list[str]:
        """Archive legacy .md files under `~/.claude/projects/*/memory/` and
        (re)write the canonical MEMORY.md stub.

        Idempotent: on a fresh install, the project dirs simply don't exist
        and we write nothing. On a system with legacy content, we archive
        all non-stub files under `~/.okuro/archive/claude-memory/<slug>/`
        with per-file collision resolution.
        """
        touched: list[str] = []
        projects_dir = Path(claude_dir) / "projects"
        if not projects_dir.is_dir():
            return touched

        home = Path(os.path.expanduser("~"))
        archive_root = home / ".okuro" / "archive" / "claude-memory"
        timestamp = time.strftime("%Y%m%dT%H%M%S")

        for project_dir in sorted(projects_dir.iterdir()):
            memory_dir = project_dir / "memory"
            if not memory_dir.is_dir():
                continue

            slug = project_dir.name
            for entry in sorted(memory_dir.iterdir()):
                if not entry.is_file():
                    continue
                if entry.name == "MEMORY.md":
                    # The stub is re-written below; legacy MEMORY.md content
                    # is archived too.
                    if entry.read_text() == _CLAUDE_MEMORY_STUB:
                        continue

                dst_dir = archive_root / slug
                dst_dir.mkdir(parents=True, exist_ok=True)
                dst = dst_dir / entry.name
                if dst.exists():
                    dst = dst_dir / f"{entry.stem}.{timestamp}{entry.suffix}"
                shutil.move(str(entry), str(dst))
                touched.append(str(dst))

            # (Re)write the canonical stub.
            stub_path = memory_dir / "MEMORY.md"
            stub_path.write_text(_CLAUDE_MEMORY_STUB)
            touched.append(str(stub_path))

        return touched

    # -----------------------------------------------------------------
    # D2b — wipe AGENT-CONTEXT.md
    # -----------------------------------------------------------------

    # Repo-relative context files to wipe; personal workspaces add theirs
    # via the ``providers.agent_context_paths`` convention.
    @staticmethod
    def _agent_context_paths() -> tuple[str, ...]:
        from okuro.yu.conventions import get_convention

        extra = get_convention("providers.agent_context_paths", []) or []
        return ("AGENT-CONTEXT.md", *[str(p) for p in extra])

    _AGENT_CONTEXT_PATHS = _agent_context_paths()

    def _wipe_agent_context_files(self) -> list[str]:
        touched: list[str] = []
        home = Path(os.path.expanduser("~"))
        for rel in self._AGENT_CONTEXT_PATHS:
            p = home / rel
            if p.is_file():
                p.unlink()
                touched.append(f"deleted:{p}")
        return touched

    def gate_bodies(self) -> dict[str, str]:
        """Rendered from the SAME table install_hooks() writes from.

        Not a second list. A hook added to `_OKURO_HOOK_SCRIPTS` is measured
        for rule coverage on the next test run without touching this method.
        """
        bodies: dict[str, str] = {}
        for name, build in _OKURO_HOOK_SCRIPTS:
            try:
                bodies[name] = build()
            except Exception:  # a body that cannot render enforces nothing
                bodies[name] = ""
        return bodies

    def enforcement_capability(self) -> dict:
        return {
            "provider": self.name,
            "blocking_pre_tool": True,
            "shell_tool": "Bash",
            "command_field": "tool_input.command",
            "deny_contract": "exit 2, message on stderr",
            # Not a claim from documentation: check-grep and check-system are
            # installed here, and tests/hooks exercises their exit codes
            # against real payloads.
            "verified": "2026-07-27 — gates shipped and exercised in tests/hooks",
            "degradation": None,
        }

    def event_capabilities(self) -> dict:
        """Per event kind (artifact 4ece2788, re-measured 2026-11-24 against code.claude.com/docs/en/hooks and
        the 2.1.331 binary). M = measured, D = documented."""
        from ._hook_registry import EventCapability as C

        src = "D code.claude.com/docs/en/hooks + M binary 2.1.331 strings (artifact 4ece2788, 2026-11-24)"
        return {
            "session_start": C("SessionStart", False, "hookSpecificOutput.additionalContext; exit 2 only shows "
                                                     "stderr to the user", src, can_inject=True),
            "pre_turn": C("UserPromptSubmit", True, '{"decision": "block", "reason"} or exit 2; '
                                                    "additionalContext or plain stdout injects context", src, can_inject=True),
            "pre_tool": C("PreToolUse", True, "exit 2 + stderr, or hookSpecificOutput.permissionDecision "
                                              '"deny" + permissionDecisionReason',
                          "M okuro gates shipped and exercised in tests/hooks since 2026-07-27; " + src, can_inject=True),
            "post_tool": C("PostToolUse", False, 'decision "block" + reason is fed to Claude; no undo', src, can_inject=True),
            "stop": C("Stop", True, '{"decision": "block", "reason"} or exit 2; capped at 8 continuations', src, can_inject=True),
            "subagent_start": C("SubagentStart", False, "hookSpecificOutput.additionalContext into the subagent "
                                                        "only; the spawn is gated as PreToolUse(Agent)", src, can_inject=True),
            "subagent_stop": C("SubagentStop", True, '{"decision": "block", "reason"}: the reason becomes the '
                                                     "subagent's next instruction; or exit 2",
                               "M subagent-closeout.py tests 2026-11-24; " + src, can_inject=True),
            "pre_compact": C("PreCompact", True, 'exit 2 or decision "block"; stdout on exit 0 = summary '
                                                 "instructions", src, can_inject=True),
        }

    def install_hooks(self) -> list[str]:
        generated = []
        hooks_dir = os.path.expanduser("~/.claude/hooks")
        os.makedirs(hooks_dir, exist_ok=True)

        # 1. Write every declared hook script — one loop over ONE declaration.
        #    `_OKURO_HOOK_SCRIPTS` is also what `_OKURO_HOOK_FILENAMES` is
        #    derived from, so the settings.json sweep and the project-override
        #    purge cannot fall behind this installer the way they did for
        #    check-system.py and check-store.py. Per-hook rationale lives with
        #    the declaration; do not re-inline it here.
        #
        #    An empty body means the hook compiled to nothing (check-store.py
        #    when the tool_routing contract yields no store guard). We skip the
        #    write but still keep its path, so the matcher registered below is
        #    unchanged from before this loop existed.
        #    Swapped in whole, never rewritten in place: every Claude Code
        #    session launches these per tool call, and one launched between a
        #    truncate and a write read an empty or half script (todo 94915bbe).
        from ._profile_compliance import atomic_write_text

        hook_paths: dict[str, str] = {}
        for hook_filename, build_body in _OKURO_HOOK_SCRIPTS:
            path = os.path.join(hooks_dir, hook_filename)
            hook_paths[hook_filename] = path
            body = build_body()
            if not body:
                continue
            atomic_write_text(path, body, mode=0o755)
            generated.append(path)

        grep_hook_path = hook_paths["check-grep.py"]
        system_hook_path = hook_paths["check-system.py"]
        store_hook_path = hook_paths["check-store.py"]
        read_hook_path = hook_paths["check-read.py"]
        git_stash_hook_path = hook_paths["check-git-stash.py"]
        generated.extend(self._remove_retired_scripts(hooks_dir))

        # 6. Refresh profile caches from the active profile. The rules cache is
        #    what the trace-ingest detectors score every provider's replies
        #    against; the per-turn text is what every per-turn hook injects.
        try:
            rules_path = self._write_profile_hook_rules()
            generated.append(rules_path)
        except Exception as e:
            log.warning("profile-hook-rules.json write failed: %s", e)

        try:
            turn_context_path = self._write_profile_turn_context()
            generated.append(turn_context_path)
        except Exception as e:
            log.warning("profile-turn-context.txt write failed: %s", e)

        # 7. Merge okuro hook entries into ~/.claude/settings.json. The merge
        #    is locked (fcntl.flock on a sibling lockfile), atomic (write to
        #    temp + os.replace), and preserves any user-authored matchers
        #    under the events we touch. See `_merge_settings_hooks`.
        settings_path = os.path.expanduser("~/.claude/settings.json")
        okuro_entries = self._build_okuro_hook_entries(
            grep_hook_path, system_hook_path, store_hook_path, read_hook_path,
            git_stash_hook_path,
        )
        self._merge_settings_hooks(settings_path, okuro_entries)
        # Context Relay: compact at okuro's configured point, so the relay's
        # save line sits ahead of it (owner 2026-11-08: save 800k, compact 880k).
        self.merge_settings_auto_compact(settings_path)
        # Secret hygiene rule 2: deny rules for the vault, its key material
        # and value-printing commands (okuro.keyring.agent_deny).
        self.merge_settings_deny(settings_path)
        generated.append(settings_path)

        # Heal registered projects that still carry legacy in-repo hook
        # wiring (.claude/settings.json + .claude/hooks/*.py). Without this,
        # project-level overrides double-execute with the canonical user-level
        # hooks and drift as okuro updates its hook logic.
        generated.extend(self._purge_stale_project_overrides())

        return generated

    @staticmethod
    def _remove_retired_scripts(hooks_dir: str) -> list[str]:
        """Delete retired okuro hook scripts from ``hooks_dir``: only files that
        carry okuro's generated-file line, so a user's own file of the same name
        stays. Their settings.json entries go in the merge (every event)."""
        removed: list[str] = []
        for name in sorted(_RETIRED_HOOK_FILENAMES):
            path = os.path.join(hooks_dir, name)
            try:
                with open(path, errors="replace") as f:
                    ours = _GENERATED_MARK in f.read(4096)
                if ours:
                    os.unlink(path)
                    removed.append(f"deleted:{path}")
            except OSError:
                continue
        return removed

    def okuro_gate_hook_entries(
        self,
        events: tuple[str, ...] = ("PreToolUse", "Stop"),
        hooks_dir: str | None = None,
        *,
        always: tuple[str, ...] = (),
    ) -> dict[str, list[dict]]:
        """okuro's hook matchers for ``events``, for a spawn's ``--settings``.

        READ-ONLY twin of :meth:`install_hooks`: the same declaration
        (``_OKURO_HOOK_SCRIPTS`` -> :meth:`_build_okuro_hook_entries`), the
        same installed script paths, nothing written. Exists for spawns that
        drop user settings (``--setting-sources ""``) and so lose every hook
        ``install_hooks`` merged into ~/.claude/settings.json — the
        orchestrator puts the gates back through ``--settings`` with this.

        An inner hook whose script is not on disk is dropped (and its
        matcher with it when nothing is left): a ``--settings`` file naming
        a missing command would error on every matching tool call.
        ``check-store.py`` legitimately compiles to nothing on some installs.

        ``always`` names hooks (``meta.okuro_hook``) kept on EVERY event they
        are registered on, whatever ``events`` says — the Context Relay
        (``context-relay``) must ride every launch path, while the per-turn
        profile on the same UserPromptSubmit event stays out (todo 3157f463).
        """
        hooks_dir = hooks_dir or os.path.expanduser("~/.claude/hooks")
        p = {name: os.path.join(hooks_dir, name) for name, _ in _OKURO_HOOK_SCRIPTS}
        entries = self._build_okuro_hook_entries(
            p["check-grep.py"], p["check-system.py"], p["check-store.py"],
            p["check-read.py"], p["check-git-stash.py"],
        )
        out: dict[str, list[dict]] = {}
        wanted = [*events, *(e for e in entries if e not in events)]
        for event in wanted:
            kept = []
            for m in entries.get(event, []):
                if event not in events and (m.get("meta") or {}).get("okuro_hook") not in always:
                    continue
                inner = [h for h in m.get("hooks", []) if os.path.isfile(h.get("command", ""))]
                if inner:
                    kept.append({**m, "hooks": inner})
            if kept:
                out[event] = kept
        return out

    # -----------------------------------------------------------------
    # ~/.claude/settings.json merge — atomic, locked, non-destructive
    # -----------------------------------------------------------------

    @staticmethod
    def _okuro_marker(name: str) -> dict:
        return {"managed_by": "okuro", "okuro_hook": name}

    @staticmethod
    def _is_okuro_managed(entry: dict) -> bool:
        """True if this matcher OR inner-hook entry carries the okuro marker."""
        if not isinstance(entry, dict):
            return False
        if entry.get(_OKURO_MARKER_KEY) == _OKURO_MARKER_VALUE:
            return True
        meta = entry.get("meta")
        if isinstance(meta, dict) and meta.get("managed_by") == "okuro":
            return True
        return False

    def _build_okuro_hook_entries(
        self,
        grep_hook_path: str,
        system_hook_path: str,
        store_hook_path: str,
        read_hook_path: str,
        git_stash_hook_path: str | None = None,
    ) -> dict[str, list[dict]]:
        """Return the okuro-managed matcher entries grouped by event name.

        Each matcher and each inner hook carries an `_okuro: "managed"` tag
        and a `meta.okuro_hook` name so we can identify ours unambiguously
        even if a user later adds their own matcher with the same name.

        ``git_stash_hook_path`` and every other hook-spec registry script live
        in the hooks dir the paths passed in live in.
        """
        hooks_dir = os.path.dirname(grep_hook_path)
        if git_stash_hook_path is None:
            git_stash_hook_path = os.path.join(hooks_dir, "check-git-stash.py")
        def matcher(matcher_name: str, hook_name: str, command: str) -> dict:
            return {
                "matcher": matcher_name,
                _OKURO_MARKER_KEY: _OKURO_MARKER_VALUE,
                "meta": self._okuro_marker(hook_name),
                "hooks": [
                    {
                        "type": "command",
                        "command": os.path.abspath(command),
                        _OKURO_MARKER_KEY: _OKURO_MARKER_VALUE,
                        "meta": self._okuro_marker(hook_name),
                    }
                ],
            }

        # Every hook-spec registry emission, in declaration order: the tool
        # gates (Grep and Bash check-grep, check-system, check-store,
        # check-git-stash, check-read), the nested-agent bootstrap gate on
        # mcp__okuro__.* (matched on the okuro tool surface itself: verified
        # 2026-07-28 that PreToolUse matchers fire on mcp__okuro__* names), the
        # per-turn profile, the Context Relay on its four events, the subagent
        # brief and closeout. So PreToolUse and UserPromptSubmit keep the
        # matcher order they always had. Event, matcher and script name come
        # from the registry's Claude rows, never typed here; the gate paths
        # passed in win, so a caller's hooks dir is honoured. okuro registers
        # no main-session Stop hook.
        gate_paths = {
            "check-grep.py": grep_hook_path, "check-system.py": system_hook_path,
            "check-store.py": store_hook_path, "check-git-stash.py": git_stash_hook_path,
            "check-read.py": read_hook_path,
        }
        entries: dict[str, list[dict]] = {}
        for em in iter_emissions("claude"):
            path = gate_paths.get(em.filename) or os.path.join(hooks_dir, em.filename)
            entries.setdefault(em.native_event, []).append(
                matcher(em.matcher or "", os.path.splitext(em.filename)[0], path))
        return entries

    @staticmethod
    def _strip_okuro_from_event(matchers: list) -> list:
        """Remove okuro-tagged matchers/hooks from one event's matcher list.

        - Drop matchers that carry the okuro marker outright.
        - For other matchers, drop only the inner hooks that carry the marker
          OR whose ``command`` basename is in ``_OKURO_HOOK_FILENAMES``;
          if all inner hooks were ours, drop the matcher entirely.
        - Non-dict entries are preserved as-is (we don't second-guess shape).

        Why the basename sweep: pre-marker installs (before commit fc28ddb)
        wrote untagged matcher entries whose inner hook command pointed at
        ``~/.claude/hooks/<our-script>.py``. Those entries had no
        ``_okuro: "managed"`` tag and were therefore preserved by every
        subsequent merge — leading to duplicate matchers (untagged stale +
        tagged current) firing the same script twice on every event. The
        basename sweep retires those legacy duplicates without touching
        any user-authored hook (user hooks point at user-owned scripts).
        """
        def _ours(h) -> bool:
            if not isinstance(h, dict):
                return False
            if ClaudeAdapter._is_okuro_managed(h):
                return True
            return ClaudeAdapter._is_okuro_hook_command(h.get("command", ""))

        kept: list = []
        for matcher in matchers:
            if not isinstance(matcher, dict):
                kept.append(matcher)
                continue
            if ClaudeAdapter._is_okuro_managed(matcher):
                continue
            inner = matcher.get("hooks")
            if not isinstance(inner, list):
                kept.append(matcher)
                continue
            # If every inner hook points at one of our scripts, the whole
            # matcher is ours by transitive ownership — drop it even if the
            # matcher itself is untagged. This catches pre-marker installs
            # where the matcher wrapper never received the okuro tag.
            if inner and all(_ours(h) for h in inner):
                continue
            cleaned_inner = [h for h in inner if not _ours(h)]
            if not cleaned_inner and len(inner) > 0:
                # All inner hooks were okuro's — drop the whole matcher.
                continue
            new_matcher = dict(matcher)
            new_matcher["hooks"] = cleaned_inner
            kept.append(new_matcher)
        return kept

    @classmethod
    def _has_user_authored_hooks(cls, hooks_block) -> bool:
        """True if any hook entry in the block lacks the okuro marker."""
        if not isinstance(hooks_block, dict):
            return False
        for matchers in hooks_block.values():
            if not isinstance(matchers, list):
                continue
            for matcher in matchers:
                if not isinstance(matcher, dict):
                    continue
                if cls._is_okuro_managed(matcher):
                    continue
                inner = matcher.get("hooks")
                if isinstance(inner, list):
                    for h in inner:
                        if isinstance(h, dict) and not cls._is_okuro_managed(h):
                            return True
                else:
                    # An odd-shape matcher we don't own — treat as user-authored.
                    return True
        return False

    def _merge_settings_hooks(
        self,
        settings_path: str,
        okuro_entries: dict[str, list[dict]],
    ) -> None:
        """Read existing settings.json, drop okuro-tagged entries from the
        events we manage, re-insert current okuro entries, write atomically
        under an advisory file lock.

        On JSON parse failure: a `.corrupt-<ts>` snapshot of the unreadable
        file is created and `SettingsCorruptError` is raised. We do NOT
        overwrite — better to fail loudly than silently destroy user config.

        On first observed divergence (existing settings.json contains
        non-okuro entries under any event we touch AND no `.okuro.bak`
        snapshot exists yet), a `.okuro.bak` of the original file is
        written for one-shot recovery.
        """
        claude_dir = os.path.dirname(settings_path)
        os.makedirs(claude_dir, exist_ok=True)

        lock_path = os.path.join(claude_dir, ".settings.json.okuro.lock")
        with self._settings_lock(lock_path):
            existing = self._read_existing_settings(settings_path)

            hooks_block = existing.get("hooks") if isinstance(existing, dict) else None
            if not isinstance(hooks_block, dict):
                hooks_block = {}

            # One-shot backup the first time we encounter a non-okuro hook
            # under any event — gives the user a snapshot of pre-okuro state.
            backup_path = settings_path + ".okuro.bak"
            if (
                os.path.isfile(settings_path)
                and not os.path.isfile(backup_path)
                and self._has_user_authored_hooks(hooks_block)
            ):
                try:
                    shutil.copy2(settings_path, backup_path)
                except OSError as e:
                    log.warning("settings.json backup to %s failed: %s", backup_path, e)

            new_hooks_block = dict(hooks_block)
            # Every event, not only the ones okuro writes now: a hook okuro
            # stopped registering (the retired Stop hooks) must leave too. An
            # event emptied only by removing okuro's own entries is dropped.
            for event in list(new_hooks_block):
                current = new_hooks_block[event]
                if event in okuro_entries or not isinstance(current, list):
                    continue
                cleaned = self._strip_okuro_from_event(current)
                if cleaned != current:
                    if cleaned:
                        new_hooks_block[event] = cleaned
                    else:
                        del new_hooks_block[event]
            for event, okuro_matchers in okuro_entries.items():
                current = new_hooks_block.get(event)
                if isinstance(current, list):
                    cleaned = self._strip_okuro_from_event(current)
                else:
                    cleaned = []
                new_hooks_block[event] = cleaned + list(okuro_matchers)

            new_settings = dict(existing) if isinstance(existing, dict) else {}
            new_settings["hooks"] = new_hooks_block

            self._atomic_write_json(settings_path, new_settings)

    def merge_settings_deny(self, settings_path: str) -> int:
        """Add okuro's secret deny rules to ``permissions.deny`` (union —
        a user's own rules are never removed). Locked + atomic like the hook
        merge. Returns the number of rules added."""
        from okuro.keyring.agent_deny import merge_claude_deny

        claude_dir = os.path.dirname(settings_path)
        os.makedirs(claude_dir, exist_ok=True)
        lock_path = os.path.join(claude_dir, ".settings.json.okuro.lock")
        with self._settings_lock(lock_path):
            existing = self._read_existing_settings(settings_path)
            merged, added = merge_claude_deny(existing)
            if added:
                self._atomic_write_json(settings_path, merged)
        return added

    def merge_settings_auto_compact(self, settings_path: str) -> bool:
        """Set ``autoCompactWindow`` to the Context Relay's compaction point
        when the user has set none. Never overrides a value they chose (a
        ``/autocompact`` per-model window also beats this key, per Claude
        Code's docs). Locked + atomic like the hook merge. True when written."""
        from okuro.relay.policy import CLAUDE_COMPACT_AT

        claude_dir = os.path.dirname(settings_path)
        os.makedirs(claude_dir, exist_ok=True)
        lock_path = os.path.join(claude_dir, ".settings.json.okuro.lock")
        with self._settings_lock(lock_path):
            existing = self._read_existing_settings(settings_path)
            if "autoCompactWindow" in existing:
                return False
            merged = dict(existing)
            merged["autoCompactWindow"] = CLAUDE_COMPACT_AT
            self._atomic_write_json(settings_path, merged)
        return True

    def _read_existing_settings(self, settings_path: str) -> dict:
        """Return parsed settings.json, or `{}` if the file is absent.

        Raises `SettingsCorruptError` (after dropping a `.corrupt-<ts>` copy
        of the unparseable file) if the file exists but cannot be parsed.
        """
        if not os.path.isfile(settings_path):
            return {}
        try:
            with open(settings_path) as f:
                data = json.load(f)
        except json.JSONDecodeError as e:
            ts = time.strftime("%Y%m%dT%H%M%S")
            corrupt_copy = f"{settings_path}.corrupt-{ts}"
            try:
                shutil.copy2(settings_path, corrupt_copy)
            except OSError as copy_err:
                log.error(
                    "settings.json corrupt and copy-out failed: %s; original at %s",
                    copy_err, settings_path,
                )
                # Re-raise with what we have — corrupt_copy may not exist.
                raise SettingsCorruptError(settings_path, corrupt_copy, e) from e
            log.error(
                "settings.json corrupt; refusing to overwrite. "
                "Original copied to %s. Parse error: %s",
                corrupt_copy, e,
            )
            raise SettingsCorruptError(settings_path, corrupt_copy, e) from e
        except OSError as e:
            log.warning("settings.json unreadable (%s); treating as empty", e)
            return {}
        if not isinstance(data, dict):
            log.warning(
                "settings.json root is %s, not dict; treating as empty",
                type(data).__name__,
            )
            return {}
        return data

    @staticmethod
    def _atomic_write_json(target_path: str, payload: dict) -> None:
        """Write `payload` as JSON to `target_path` atomically.

        Strategy: write to `<target>.tmp.<pid>.<ts>` in the same directory,
        then `os.replace()` onto the target. `os.replace` is atomic on POSIX
        and on Windows when source and target sit on the same volume — so
        concurrent readers either see the old file or the new one, never a
        truncated mid-write.
        """
        directory = os.path.dirname(target_path) or "."
        ts = time.strftime("%Y%m%dT%H%M%S")
        tmp_path = os.path.join(
            directory,
            f"{os.path.basename(target_path)}.tmp.{os.getpid()}.{ts}",
        )
        try:
            with open(tmp_path, "w") as f:
                json.dump(payload, f, indent=2)
                f.write("\n")
                f.flush()
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass  # fsync optional — atomicity comes from rename
            os.replace(tmp_path, target_path)
        except Exception:
            # Best-effort tmp cleanup on failure — never leave a stray file.
            try:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
            except OSError:
                pass
            raise

    # -----------------------------------------------------------------
    # Profile-compliance hook rules cache
    # -----------------------------------------------------------------
    # Helpers live in `_profile_compliance` so gemini's AfterAgent hook
    # can refresh the same cache. See that module for the extraction +
    # write logic.

    @staticmethod
    def _write_profile_hook_rules() -> str:
        from ._profile_compliance import write_profile_hook_rules
        return write_profile_hook_rules()

    @staticmethod
    def _write_profile_turn_context() -> str:
        from ._profile_compliance import write_profile_turn_context
        return write_profile_turn_context()

    @staticmethod
    def _settings_lock(lock_path: str):
        """Return a context manager that holds an advisory exclusive lock.

        Uses `fcntl.flock` on a sibling lockfile so concurrent okuro
        processes (CLI + daemon) serialize their settings.json rewrites.
        Falls back to a no-op (with a logged warning) on platforms without
        `fcntl` so the install path stays usable on Windows.
        """
        from contextlib import contextmanager

        @contextmanager
        def _ctx():
            if fcntl is None:
                log.warning(
                    "fcntl unavailable; settings.json merge running without lock"
                )
                yield
                return
            # Open in append+read so the file is created if missing without
            # truncating an existing lockfile.
            fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                # Bounded retry: up to ~5 s of contention, then give up loudly.
                deadline = time.monotonic() + 5.0
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(
                                f"timed out acquiring settings lock at {lock_path}"
                            )
                        time.sleep(0.05)
                try:
                    yield
                finally:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    except OSError:
                        pass
            finally:
                try:
                    os.close(fd)
                except OSError:
                    pass

        return _ctx()

    # -----------------------------------------------------------------
    # Heal legacy per-project hook overrides
    # -----------------------------------------------------------------

    def _purge_stale_project_overrides(self) -> list[str]:
        """Remove okuro-canonical hook wiring from registered projects' `.claude/`.

        Scope per registered project:
          - `<proj>/.claude/settings.json`: strip `hooks.{PreToolUse,Stop}[*]`
            entries whose command basename matches an okuro-managed hook
            (see `_OKURO_HOOK_FILENAMES`). Preserve other keys and other
            matcher entries. Archive the pre-cleanup file first.
          - `<proj>/.claude/hooks/<name>.py`: if `<name>` matches and the
            file is **untracked** by git, archive + delete. If git-tracked,
            log a warning and leave alone (deleting would dirty the user's
            working tree and fight with git).
          - Archive root: `~/.okuro/archive/project-claude-overrides/<safe-slug>/<ts>/`
          - SKIPPED entirely for a project whose `.claude` resolves to the
            user's GLOBAL `~/.claude` — that is okuro's own install, not an
            override, and purging it deletes the hooks just written.
        """
        touched: list[str] = []
        home = Path(os.path.expanduser("~"))
        archive_root = home / ".okuro" / "archive" / "project-claude-overrides"
        timestamp = time.strftime("%Y%m%dT%H%M%S")

        try:
            from okuro.db import get_db
            db = get_db()
            rows = db.fetchall(
                "SELECT id, path FROM projects WHERE active = 1 AND path IS NOT NULL"
            )
        except Exception as e:
            log.warning("purge_stale_project_overrides: project query failed: %s", e)
            return touched

        global_claude = (home / ".claude").resolve()

        for row in rows:
            slug = row["id"]
            path_str = row["path"]
            if not path_str:
                continue
            proj = Path(path_str)
            if not proj.is_dir():
                continue

            # `<proj>/.claude` IS the global install when the project path is
            # $HOME (or symlinks there). Purging it deletes the hooks this same
            # daemon pass installs — a self-erasing loop, measured 2026-09-17.
            try:
                if (proj / ".claude").resolve() == global_claude:
                    log.warning(
                        "project %s resolves .claude to the global %s; skipping "
                        "override purge (it would delete okuro's own hooks)",
                        slug, global_claude,
                    )
                    continue
            except (OSError, RuntimeError):
                continue

            proj_archive = archive_root / _safe_archive_segment(slug) / timestamp

            # --- settings.json ---
            settings_path = proj / ".claude" / "settings.json"
            if settings_path.is_file():
                cleaned, changed = self._clean_settings_hooks(settings_path)
                if changed:
                    proj_archive.mkdir(parents=True, exist_ok=True)
                    orig_dst = proj_archive / "settings.json.orig"
                    try:
                        shutil.copy2(str(settings_path), str(orig_dst))
                    except OSError as e:
                        log.warning("archive settings.json failed for %s: %s", slug, e)
                    if cleaned is None:
                        settings_path.unlink()
                        touched.append(f"deleted:{settings_path}")
                    else:
                        settings_path.write_text(json.dumps(cleaned, indent=2) + "\n")
                        touched.append(f"cleaned:{settings_path}")

            # --- hook files ---
            hooks_dir = proj / ".claude" / "hooks"
            if hooks_dir.is_dir():
                for entry in sorted(hooks_dir.iterdir()):
                    if not entry.is_file():
                        continue
                    if entry.name not in _OKURO_HOOK_FILENAMES | _RETIRED_HOOK_FILENAMES:
                        continue

                    if self._is_git_tracked(proj, entry):
                        log.warning(
                            "project %s has git-tracked stale hook %s; "
                            "commit its removal to eliminate drift (not auto-removed)",
                            slug, entry,
                        )
                        touched.append(f"warn-tracked:{entry}")
                        continue

                    proj_archive.mkdir(parents=True, exist_ok=True)
                    dst = proj_archive / entry.name
                    if dst.exists():
                        dst = proj_archive / f"{entry.stem}.{timestamp}{entry.suffix}"
                    shutil.move(str(entry), str(dst))
                    touched.append(f"archived:{dst}")

        return touched

    @staticmethod
    def _is_git_tracked(proj: Path, file_path: Path) -> bool:
        """True if `file_path` is tracked in the git repo at `proj`."""
        try:
            rel = file_path.relative_to(proj)
        except ValueError:
            return False
        try:
            result = subprocess.run(
                ["git", "-C", str(proj), "ls-files", "--error-unmatch", str(rel)],
                capture_output=True, text=True, timeout=5,
            )
            return result.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    @staticmethod
    def _is_okuro_hook_command(cmd) -> bool:
        if not isinstance(cmd, str) or not cmd:
            return False
        name = os.path.basename(cmd)
        return name in _OKURO_HOOK_FILENAMES or name in _RETIRED_HOOK_FILENAMES

    def _clean_settings_hooks(self, settings_path: Path):
        """Strip okuro-canonical hook entries from a project settings.json.

        Returns `(cleaned_dict_or_None, had_changes)`. `None` signals the
        file should be deleted (became empty after cleanup).
        """
        try:
            original = json.loads(settings_path.read_text())
        except (json.JSONDecodeError, OSError):
            return None, False
        if not isinstance(original, dict):
            return original, False

        data = json.loads(json.dumps(original))  # deep copy
        hooks_block = data.get("hooks")
        if not isinstance(hooks_block, dict):
            return data, False

        cleaned_events: dict = {}
        for event_name, matchers in hooks_block.items():
            if not isinstance(matchers, list):
                cleaned_events[event_name] = matchers
                continue
            cleaned_matchers: list = []
            for matcher in matchers:
                if not isinstance(matcher, dict):
                    cleaned_matchers.append(matcher)
                    continue
                inner = matcher.get("hooks", [])
                if not isinstance(inner, list):
                    cleaned_matchers.append(matcher)
                    continue
                kept = [
                    h for h in inner
                    if not (
                        isinstance(h, dict)
                        and self._is_okuro_hook_command(h.get("command", ""))
                    )
                ]
                if kept:
                    new_matcher = dict(matcher)
                    new_matcher["hooks"] = kept
                    cleaned_matchers.append(new_matcher)
                # else: drop the entire matcher entry — all its hooks were okuro's
            if cleaned_matchers:
                cleaned_events[event_name] = cleaned_matchers

        if cleaned_events:
            data["hooks"] = cleaned_events
        else:
            data.pop("hooks", None)

        had_changes = data != original
        if data == {}:
            return None, had_changes
        return data, had_changes

    def get_subagent_protocol(self, bootstrap_context: str) -> str:
        # `bootstrap_context` is ignored. Subagents are hard-gated by middleware
        # to call bootstrap() themselves as their first action.
        from .template import build_subagent_protocol
        return build_subagent_protocol()
