# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Compile the tool_routing contract into per-provider gate routes; hold every tool gate's decision once,
#   as source fragments a self-contained emitter splices in AND as neutral cores the hook-spec registry calls.
# index:
#   def compile_system_state_routes / SHELL_ROUTE_MATCHER_SRC / CORTEX_SEQUENCE_SRC / ROUTE_DENIAL_TEMPLATE
#   compile_store_guard / STORE_OPERATIONAL / STORE_DENIAL_TEMPLATE
#   GATE_RULES / GATE_GAPS / gate_coverage / undeclared_gate_gaps / describe_gate_coverage
#   CORTEX_COVERAGE_SRC / HUNT_DETECT_SRC / HUNT_SHELL_DENIAL / HUNT_TOOL_DENIAL_TEMPLATE
#   READ_RULE_SRC / GIT_STASH_RULE_SRC
#   class ToolCall / system_state_gate / store_gate / hunt_gate / read_gate / git_stash_gate (neutral cores)
# AGENT_HEADER_END -->
"""Shared gate compiler — one contract, many provider emitters.

This module exists so the emitters cannot drift. Every adapter that can block
a tool call reads its routes from HERE, and here reads them from the
`tool_routing` actions in ``data/agent_rules.yaml`` — the same list the
bootstrap packet renders into the routing table an agent is shown.

That is the shape the provider-agnosticism rule actually requires: the SPEC is
shared, only the EMITTER is per-provider. A hook hand-written for one CLI is
lock-in; a hook generated from this is not, and a second provider's emitter can
be added without touching the spec. `improve.py` states that as the decidable
test for whether a proposal is lock-in.

Why it was extracted: the compiler was born inside `claude.py`, where it read
as a Claude Code detail. The moment a second provider needed the same routes,
leaving it there would have meant either an adapter importing another adapter
or two copies of the projection — and two copies is exactly the divergence this
whole contract was introduced to end.
"""

from __future__ import annotations


def compile_system_state_routes() -> dict[str, str]:
    """Project the tool_routing contract into {native command: okuro call}.

    Only actions declaring ``protects: [system_state]`` compile, and only when
    they name the native command they replace via ``instead_of``. Adding a row
    to the yaml adds enforcement on the next ``install_hooks()`` for EVERY
    provider with an emitter; no gate code changes anywhere.

    ``enforceable: false`` opts an action out of the gate while keeping it in
    the packet. Not every good routing rule is safely enforceable: ``curl
    localhost`` is real guidance but a general-purpose HTTP client, so a gate
    cannot tell a health check from exercising an endpoint and would deny
    correct work. A gate that denies correct work is one people switch off,
    taking the routes that do hold with it.

    Deliberately NOT compiled here: ``indexed_roots`` actions. Their detection
    is path-coverage (is this tree cortex-indexed), not command identity, and
    it already lives in check-grep's ``_cortex_covers``. Folding two detection
    strategies into one emitter would trade a real invariant for tidiness.
    """
    from okuro.sense.bootstrap.rules import get_actions

    routes: dict[str, str] = {}
    for action in get_actions("tool_routing"):
        if "system_state" not in (action.get("protects") or []):
            continue
        if action.get("enforceable") is False:
            continue
        native = (action.get("instead_of") or "").strip("`").strip()
        call = (action.get("call") or "").strip("`").strip()
        if native and call:
            routes[native] = call
    return routes


# ---------------------------------------------------------------------------
# Shared emitter body
# ---------------------------------------------------------------------------
#
# The ROUTE MATCHING is provider-agnostic; only the I/O contract around it is
# not. Cursor's payload puts the command at top-level `command` and denies with
# {"permission": "deny"}; Claude Code's puts it at `tool_input.command` and
# denies with exit 2. Everything between those two edges — argv extraction,
# pipeline handling, multi-word route matching, default-allow — is identical,
# and a second hand-written copy of it is how two gates that claim to enforce
# one contract end up enforcing two different things.
#
# So the matcher is defined once, here, and each adapter's template splices it
# in via __MATCHER__. An emitter owns its provider's payload shape and denial
# shape. It does not own what counts as a system-state read.
SHELL_ROUTE_MATCHER_SRC = '''
def _leading_argv(command):
    """First segment of a pipeline, as argv. `x | nvidia-smi` is not a state read."""
    head = re.split(r'\\||;|&&|\\n', command, maxsplit=1)[0].strip()
    if not head:
        return []
    try:
        argv = shlex.split(head)
    except ValueError:
        return []
    while argv and ('=' in argv[0] or argv[0] in ('sudo', 'time', 'nice', 'command')):
        argv = argv[1:]
    return argv


def _match(command):
    """Return (native, okuro_call) when the command IS one of the routes.

    Matches on the leading command plus enough of its arguments to be sure:
    `docker ps` routes, `docker build` does not. DEFAULT IS ALLOW — an
    unrecognised command is none of this hook's business.
    """
    argv = _leading_argv(command)
    if not argv:
        return None
    prog = os.path.basename(argv[0])
    joined = ' '.join([prog] + argv[1:])
    for native, call in _ROUTES.items():
        parts = native.split()
        if parts[0] != prog:
            continue
        # Multi-word route (`docker ps`, `df -h`): every declared token must be
        # present, in order, at the start of the invocation.
        if joined == native or joined.startswith(native + ' '):
            return native, call
        if len(parts) == 1:
            return native, call
    return None
'''


# Denial copy, shared for the same reason the matcher is: an agent that meets
# this gate on two providers must be told the same thing, or the rule reads as
# provider trivia rather than as okuro's contract.
# THE SEQUENCE RULE, shared for the same reason the matcher is.
#
# The owner, 2026-09-09: "grep can be used if cortex has been tried first." That
# makes the routing rule a SEQUENCE, and a sequence needs one bit of state the
# gate must read: has this session called a cortex_* tool yet.
#
# WHY IT LIVES HERE AND NOT IN claude.py. It was written into claude.py first.
# Measured the same day: `grep -c 'hunt\|_cortex_covers' cursor.py` returns 0.
# Cursor's gate carries NO hunt detection at all — it enforces the store marker
# and the system-state routes, nothing else. So the sequence rule did not
# diverge across two implementations. It exists in exactly one, and the
# contract it claims to serve is unenforced everywhere else.
#
# That is the sharper version of the class this module was extracted to end: a
# gate whose DECISION is authored per-provider reaches whoever the author
# remembered, and its ABSENCE is silent. The matcher was shared and stayed
# correct on every provider. Every rule left inside an emitter is a rule with
# one provider's worth of coverage and nothing that says so out loud.
#
# An emitter owns its provider's payload shape and its allow shape. It does not
# own WHEN the gate lets a hunt through.
#
# FAILS CLOSED by construction: every error path returns False, so a missing or
# unreadable channel keeps the redirect. A missing marker costs one redirect; a
# wrongly-present one costs the rule.
CORTEX_SEQUENCE_SRC = '''
def _hook_marker_name(key):
    """Filename for a session key -- the SAME rule as the server's
    session_state.hook_marker_name: safe characters; past 80 characters the
    first 63 plus a 16-hex sha256 of the whole key."""
    safe = ''.join(c if c.isalnum() or c in '-_' else '_' for c in key)
    if len(safe) <= 80:
        return safe
    import hashlib
    return safe[:63] + '_' + hashlib.sha256(key.encode('utf-8')).hexdigest()[:16]


def _cortex_already_tried(agent_id=None, session_id=None):
    """Has THIS caller used cortex? The rule is a sequence, not a ban.

    grep is legal AFTER cortex has been tried -- cortex does not index a log
    file, a data dump or a fresh untracked tree, and an agent that already
    asked and got nothing needs a next move rather than a wall.

    okuro's MCP server writes `cortex-used.<key>` when a cortex_* tool
    succeeds, and when the staleness gate refuses one -- a refusal is an asking
    that cannot be answered, which is when the fallback matters most. The
    marker is cleared on bootstrap, so a permission cannot outlive the session
    that earned it.

    ASK THE PAYLOAD FIRST, NOT THE SHARED SLOT. `.current` is ONE file that
    every concurrent agent overwrites at its own bootstrap, so with two agents
    in flight this read returns whoever wrote last -- their marker, not the
    caller's. Measured 2026-09-23: three agents ran in parallel, all three had
    their own `cortex-used.agent_*` marker on disk, and `.current` was EMPTY,
    so every one of them was redirected to cortex it could not reach. The
    PreToolUse payload carries `agent_id` for exactly this reason, and a
    caller's own identity cannot be raced. `.current` stays as the fallback
    for a top-level session, which has no agent_id and no competitor.

    KEYED BY THE CLIENT SESSION when the payload names one. The marker of a
    top-level session used to be `cortex-used.stdio` for EVERY session on the
    machine, so one session's cortex call released grep for all of them, and
    a relay session's marker (`relay:<sid>`) never matched at all. The server
    now writes `relay:<sid>` / `relay:<sid>/agent:<id>` on both transports
    (session_state.hook_state_key), and this reads exactly that. Without a
    session id (a client that sends none) the legacy shared rule stands.

    ONE KEY, BOTH ENDS: `<sid>` is the session THIS payload names, and the
    server takes the same value from the call's own hook slot
    (`.call.<tool_use_id>.sid`), never from the id its process was started
    with -- Claude Code's /clear changes the session id under a running MCP
    server (measured 2026-11-28, todo 170f6940).
    """
    try:
        state_dir = os.path.expanduser(
            os.environ.get('OKURO_AGENT_STATE_DIR')
            or '~/.cache/okuro-agent-bootstrap'
        )

        def _marker(key):
            return os.path.join(state_dir, 'cortex-used.' + _hook_marker_name(key))

        sid = str(session_id or '').strip()
        if sid and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', sid):
            agent = str(agent_id or '').strip()
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', agent):
                agent = ''  # the server adopts only this shape, so neither does this
            key = 'relay:' + sid + ('/agent:' + agent if agent else '')
            if os.path.exists(_marker(key)):
                return True
            # TRANSITIONAL, retire in P6: an in-process server that predates the
            # session key wrote `agent:<id>` for a nested agent. Agent ids are
            # unique, so honouring it leaks nothing. Its `stdio` marker is the
            # shared one and is never honoured here.
            return bool(agent) and os.path.exists(_marker('agent:' + agent))

        raw = str(agent_id or '').strip()
        if not raw:
            try:
                with open(os.path.join(state_dir, '.current')) as _cf:
                    raw = _cf.read().strip()
            except OSError:
                raw = ''
        key = 'agent:' + raw if raw else 'stdio'
        return os.path.exists(_marker(key))
    except Exception:
        return False
'''


ROUTE_DENIAL_TEMPLATE = (
    "`{native}` is a system-state read. okuro answers it directly: {call}\n\n"
    "That returns parsed, structured state instead of text you have to "
    "scrape."
    # REMOVED: "it works the same on every provider" (okuro's portability
    # claim) and "generated from okuro's tool_routing contract — the same
    # source as the routing table in your bootstrap packet" (okuro's build
    # architecture). Both are true and both are addressed to whoever
    # maintains the contract. The agent needs the route and the reason the
    # route is better; how the route was compiled changes nothing it does.
)


# The one path that identifies okuro's store, chosen to survive a collision
# that a naive match walks straight into.
#
# `okuro.db` alone is WRONG. It is also the dotted MODULE path, and okuro's own
# documented migration command is:
#     python -c "... from okuro.db import get_db; print(get_db().migrate())"
# Matching the bare string would deny a documented operational procedure — the
# precise shape of "a gate that denies correct work", which then gets switched
# off along with everything that did work.
#
# The directory component is the discriminator: a FILE reference always carries
# `.okuro/okuro.db`, an IMPORT never does. Verified against both this session's
# real violations (`file:$HOME/.okuro/okuro.db?mode=ro`) and the
# documented migrate command.
OKURO_STORE_PATH_MARKER = ".okuro/okuro.db"

# Operational commands that legitimately touch the store FILE rather than querying it for information an MCP tool
# serves: backups, migrations and integrity checks have no okuro-tool equivalent. The Claude and Cursor emitters
# carry this tuple inline (their scripts are self-contained); tests/providers/test_tool_gates.py holds the copies
# equal to this one.
STORE_OPERATIONAL = ('migrate', 'backup', '.dump', 'vacuum', 'PRAGMA integrity_check',
                     'sqlite3_backup', 'cp ', 'rsync')

# The store denial, as the agent reads it on every provider. Same check as STORE_OPERATIONAL. Claude Code's
# check-store and Cursor's shell gate splice it (repr) into their self-contained scripts; the cores read it here.
# "for what you need", not "instead: <call>": the route list is not always the route — this gate once fired on a
# projects-table read and named five tools, none of which lists project paths (list_projects was the answer).
STORE_DENIAL_TEMPLATE = (
    "That reads okuro's own store directly. Use the typed tool for what you need: {call}\n\n"
    "A typed tool carries the caveats a raw query drops -- window bounds, echo classification, counting notes. "
    "Operational work on the file (migrate, backup, integrity check) is not blocked."
)


def compile_store_guard() -> dict[str, object]:
    """Project the `okuro_store` action into a path-matching guard.

    Second resource class, and the one that closes the interpreter path.
    Command-name gating cannot cover it: the set of programs that can open a
    SQLite file is unbounded, so this matches the RESOURCE — the store's path
    appearing anywhere in the command text, heredoc bodies included.

    Returns {} when the contract carries no such action, so an emitter that
    calls this before the yaml is updated degrades to no guard rather than
    crashing.
    """
    from okuro.sense.bootstrap.rules import get_actions

    for action in get_actions("tool_routing"):
        if "okuro_store" not in (action.get("protects") or []):
            continue
        if action.get("enforceable") is False:
            continue
        return {
            "marker": OKURO_STORE_PATH_MARKER,
            "call": (action.get("call") or "").strip(),
            "okuro": list(action.get("okuro") or []),
        }
    return {}


# ---------------------------------------------------------------------------
# Rule coverage — capability is not coverage
# ---------------------------------------------------------------------------
#
# `enforcement_capability()` answers "can this provider block a tool call".
# That question is a BOOLEAN, and a boolean cannot say WHICH rules a provider
# actually enforces. Measured 2026-09-09: Cursor answers `blocking_pre_tool:
# True` and emits a real gate — covering the system-state routes and the store
# guard, and carrying NO hunt detection at all. The cortex-first rule exists in
# exactly one emitter. Nothing failed, nothing logged, and the capability
# record read as full coverage.
#
# That is the class, stated at its own grain: a rule authored inside a provider
# emitter has one provider's worth of reach, and its ABSENCE everywhere else is
# silent. Rule 4 of the tier model says adapters degrade LOUDLY — it was
# written for a missing SURFACE and never applied to a missing RULE.
#
# So coverage is MEASURED, never declared: `gate_coverage()` renders what a
# provider actually emits and looks for the rule's signature in it. A provider
# cannot claim a rule it does not ship, because nothing here reads a claim.
# A genuine gap is then declared once, in `GATE_GAPS`, where a test can see it.
#
# `spec` names the hook-spec registry spec that carries the rule. A provider whose emitter is the registry's thin
# shim (``run_hook('<spec>', '<provider>')``) ships no fragment text at all — the shim calls the neutral core below,
# which runs the same fragment in process — so the shim's call IS the rule's signature there.
GATE_RULES: dict[str, dict[str, str | None]] = {
    "system_state_routes": {
        "what": "shell reads of system state route to the sysinfo tools",
        "signature": "_ROUTES",
        "shared": "SHELL_ROUTE_MATCHER_SRC",
        "spec": "check-system",
    },
    "okuro_store": {
        "what": "direct reads of okuro's store route to the typed MCP tool",
        "signature": "_OPERATIONAL",
        "shared": "compile_store_guard",
        "spec": "check-store",
    },
    "cortex_first": {
        "what": "a tree hunt in an indexed path waits until cortex was tried",
        "signature": "_cortex_already_tried",
        "shared": "CORTEX_SEQUENCE_SRC",
        "spec": "check-grep",
    },
    "cortex_read": {
        "what": "a whole-file read of a large source file in an indexed tree goes to cortex_read_header",
        "signature": "_read_refusal",
        "shared": "READ_RULE_SRC",
        "spec": "check-read",
    },
    "git_stash": {
        "what": "git stash pop/apply/branch is refused where every worktree shares one stash stack",
        "signature": "_stash_refusal",
        "shared": "GIT_STASH_RULE_SRC",
        "spec": "check-git-stash",
    },
    # "compliance_block" (a reply violating a blocking profile detector is
    # refused at end of turn) LEFT THIS REGISTRY 2026-11-24 with the Claude
    # profile-compliance Stop hook, its only emitter: detection runs at trace
    # ingest for every provider (okuro.trace.detectors), which records and never
    # refuses. Nothing was refused at retirement: the owner switched the forced
    # rewrite off on 2026-09-09 and the installed rules cache read mode=log,
    # block_detectors=[] (measured 2026-11-24). A rule no provider emits is a
    # claim only on paper, so it is gone rather than declared a gap everywhere.
}


# A gap is a rule a provider does not enforce AND has a reason not to. It is
# recorded here rather than in the adapter so that the contract — not the
# emitter — remains the one place the rule set is known, and so that adding a
# rule surfaces every provider that lacks it in one diff.
#
# An entry is a promise that someone LOOKED. It is not permission to stay
# uncovered: the parity test prints the reason on every run.
# The key "*" means EVERY rule, one reason — for a provider that emits no gate
# at all. Spelling three identical reasons out per provider would make the
# record longer without making it truer, and the moment a fourth rule is added
# the wildcard covers it too rather than quietly reading as enforced.
GATE_GAPS: dict[str, dict[str, str]] = {
    # Codex and Antigravity tool gates are emitted by the hook-spec registry since 2026-11-24 (WP4). Codex runs a
    # new or changed hook only after the owner trusts it in /hooks; CodexAdapter.untrusted_hooks() names them.
    "codex": {
        "cortex_read": (
            "Codex has no read-file tool: it reads files through the shell (cat, sed -n, nl), and this rule gates a "
            "read TOOL's whole-file call. A shell read is ungated on every provider (Claude's Bash `cat` included), "
            "so gating it on Codex alone would make Codex stricter than the rest. Declared no-seam (missing tool) "
            "in the hook-spec registry."
        ),
    },
}


def gate_coverage(bodies: dict[str, str]) -> dict[str, bool]:
    """Which contract rules the given gate bodies actually enforce.

    ``bodies`` is {name: rendered source} for every gate a provider emits.
    Coverage is the UNION across them: Claude splits the rules over several
    hook files, Cursor puts two in one, and the contract cares only that the
    rule is reachable on that provider.

    A provider that emits nothing returns every rule False — which is correct
    and is exactly what a provider with no hook surface should report.

    A registry thin shim counts for the rule its spec carries: it ships no
    fragment text, it calls ``run_hook('<spec>', ...)``, whose core runs the
    fragment in process.
    """
    joined = "\n".join(bodies.values())
    return {
        rid: (rule["signature"] in joined
              or bool(rule.get("spec")) and f"run_hook({rule['spec']!r}," in joined)
        for rid, rule in GATE_RULES.items()
    }


def undeclared_gate_gaps(provider: str, bodies: dict[str, str]) -> list[str]:
    """Rules this provider neither enforces nor declares a gap for.

    Empty list is the passing state. A non-empty list is the silent absence
    this whole section exists to make loud.
    """
    covered = gate_coverage(bodies)
    declared = GATE_GAPS.get(provider, {})
    if "*" in declared:
        return []
    return sorted(r for r, ok in covered.items() if not ok and r not in declared)


def describe_gate_coverage(adapters) -> str:
    """One sentence per provider, derived from what each actually emits.

    The onboarding surface used to carry a hand-written paragraph naming which
    provider enforced what. It was corrected twice — once when it still called
    enforcement "Claude-only" after a second adapter gained hooks, once when it
    told users Cursor was hooks-less while Cursor shipped a GA hook system.
    Both times the prose was the last thing updated, because a string is not
    reachable by any coverage-based selection.

    The test that guards it derives WHICH ADAPTERS install hooks — a boolean
    per adapter. That is the same grain problem one level up: codex and
    antigravity install a per-turn injection hook and no gate at all, and both
    satisfy "installs hooks". So the note stayed true by accident.

    This renders the RULE grain instead, from the same measurement the parity
    test uses. A rule ported to a second provider changes this text on the next
    render, with no prose to remember.
    """
    lines = []
    for adapter in adapters:
        covered = [r for r, ok in gate_coverage(adapter.gate_bodies()).items() if ok]
        if not covered:
            lines.append(f"{adapter.name}: no gate — advisory only")
            continue
        missing = sorted(set(GATE_RULES) - set(covered))
        tail = f"; not enforced here: {', '.join(missing)}" if missing else ""
        lines.append(f"{adapter.name}: enforces {', '.join(sorted(covered))}{tail}")
    return " · ".join(lines)


# ---------------------------------------------------------------------------
# Hunt detection — the cortex-first rule, shared
# ---------------------------------------------------------------------------
#
# Everything below decides WHETHER A COMMAND HUNTS A TREE and whether cortex
# already covers that tree. None of it is provider-specific: it is argv
# parsing, shell tokenising and path coverage. It lived in claude.py, so the
# rule reached Claude Code and nowhere else — Cursor's gate carried none of it.
#
# The emitter still owns its provider's payload shape and denial shape. It does
# not own what counts as a hunt.
CORTEX_COVERAGE_SRC = '''
def _indexed_roots():
    # Ask the BRAIN which roots are indexed, not the filesystem whether a
    # sidecar marker happens to sit in cwd. The marker test answered
    # "is there an .okuro-index.yaml under this cwd" — which is False in
    # /tmp, in a worktree, and anywhere the agent was launched from outside
    # the repo, so the blocker went silently inert exactly where an agent is
    # most likely to grep blindly. Measured 2026-07-19: claude made ZERO
    # cortex calls across two runs with this gate in place.
    #
    # Cached for 60s in the user's cache dir: this runs on EVERY Grep/Read,
    # so it must not open the 8 GB brain each time.
    import json as _j, time as _t
    cache = os.path.expanduser('~/.cache/okuro-cortex-roots.json')
    try:
        st = os.stat(cache)
        if _t.time() - st.st_mtime < 60:
            return _j.load(open(cache))
    except Exception:
        pass
    roots = []
    try:
        import sqlite3
        dbp = os.path.expanduser('~/.okuro/okuro.db')
        con = sqlite3.connect(f'file:{dbp}?mode=ro', uri=True, timeout=1.0)
        # Same query cortex.roots.registered_roots() uses: `indexed`, not
        # `active` — this asks what cortex may SCAN, not what agents may see.
        roots = [r[0] for r in con.execute(
            'SELECT path FROM projects WHERE indexed = 1 AND path IS NOT NULL')
            if r[0]]
        con.close()
    except Exception:
        return []
    try:
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        _j.dump(roots, open(cache, 'w'))
    except Exception:
        pass
    return roots


def _marker_present(root):
    # Original signal, KEPT: a tree carrying `.okuro-index.yaml` (or a legacy
    # cortex layout) is indexed, and this needs no database. Correct whenever
    # it fires; the defect was that it was the ONLY signal, so it went silent
    # the moment the agent worked on a path outside its own cwd.
    for sub in ('', 'src', 'tests', 'scripts', 'lib', 'app'):
        if os.path.isfile(os.path.join(root, sub, '.okuro-index.yaml')):
            return True
    for legacy in (
        os.path.join(root, '.okuro-cortex', 'purpose-cache.json'),
        os.path.join(root, '.tm-cortex', 'purpose-cache.json'),
        os.path.join(root, '.tm-cortex', 'cortex.db'),
    ):
        if os.path.isfile(legacy):
            return True
    return False


def _cortex_covers(target, cwd=None):
    # UNION of two signals, because either alone has a blind spot:
    #   * the registered-roots query knows the whole indexed set, including
    #     paths the agent is touching from a different cwd (the /tmp case);
    #   * the on-disk marker works with no database and covers trees that are
    #     indexed but not registered as projects.
    # Replacing the marker with the DB query broke 16 tests that were right to
    # object: a tree with a sidecar IS indexed. Add signals, do not swap them.
    #
    # COVERAGE IS A FACT ABOUT THE TARGET, NEVER ABOUT WHERE THE CALLER STANDS
    # (todo 03dba8f6, 2026-11-28). This used to OR in the marker of the hook
    # PROCESS's cwd, so while a session sat in an indexed tree every target was
    # "covered": `cd /tmp && grep -rn foo .` was refused, and a test passed or
    # failed by the directory pytest ran from (main red, measured from the
    # main checkout). A relative target resolves against the CALL's cwd
    # (the payload's), and the sidecar is looked for from the target up to, not
    # including, the home directory: a deep target in a marked tree is covered,
    # and a stray sidecar in ~ does not cover everything below it.
    try:
        raw = os.path.expanduser(str(target or cwd or os.getcwd()))
        if not os.path.isabs(raw):
            raw = os.path.join(cwd or os.getcwd(), raw)
        real = os.path.realpath(raw)
        home = os.path.realpath(os.path.expanduser('~'))
    except Exception:
        return False
    d = real if os.path.isdir(real) else os.path.dirname(real)
    while d and d != home and d != os.path.dirname(d):
        if _marker_present(d):
            return True
        d = os.path.dirname(d)
    for root in _indexed_roots():
        try:
            r = os.path.realpath(root)
        except Exception:
            continue
        if real == r or real.startswith(r + os.sep):
            return True
    return False'''


# Hunt-shape detection. Splice AFTER CORTEX_COVERAGE_SRC — `_argv_hunt_target`
# needs nothing from it, but `_bash_hunt_target`'s callers do. Needs `os, re,
# shlex` in the host script.
#
# STRUCTURAL, NOT A COMMAND LIST (owner decision 2026-11-28, batch 1 item 7 =
# A; todo 0d1f6f35). The fragment used to look at ONE command name in ONE
# position: the first stage of each pipeline, after `sudo`/`time`. Measured on
# main 0ed4b607e over 16 real hunt shapes in a covered tree, only
# `grep -rn foo src/` was denied. The other 15 reached the same tree through a
# different SHAPE: an exec prefix (timeout, env, xargs), a nested shell
# (`bash -c`, `find -exec`), `git grep`, a glob operand, or an inline program
# that walks the tree (os.walk, rglob, readdirSync recursive). So it now reads
# the structure of the command line: every stage of every pipeline, through
# every prefix chain and nested shell, against the tree each stage names.
#
# DEFAULT IS STILL ALLOW: an unknown shape, an unknown program or a target that
# cannot be named returns None. This is still a vocabulary — a missing entry is
# an allow, never a false deny. What no vocabulary can see (a script file that
# walks the tree) the program-agnostic post-tool check sees by its OUTPUT.
HUNT_DETECT_SRC = r'''
# Commands that search the CONTENT of a tree. `cat`/`head`/`tail` are absent:
# they read a named file, which is check-read's surface.
_HUNT_CMDS = {'grep', 'egrep', 'fgrep', 'rg', 'ripgrep', 'ack', 'ag', 'ugrep', 'ug'}
_RECURSIVE_FLAGS = ('-r', '-R', '--recursive', '--include', '--exclude-dir')
# These walk the tree with NO flag and NO path: `rg x` searches everything
# under cwd.
_RECURSIVE_BY_DEFAULT = {'rg', 'ripgrep', 'ack', 'ag'}
# Finders that list a tree by name with no flag: `fd x` walks cwd.
_FINDERS = {'fd', 'fdfind'}
_FIND_BY_NAME = ('-name', '-iname', '-path', '-ipath', '-regex', '-iregex', '-wholename', '-iwholename')
_FIND_EXEC = ('-exec', '-execdir', '-ok', '-okdir')

# Exec prefixes: commands that RUN the rest of their argv. Per prefix, the
# options that take a separate argument, and how many positionals come before
# the command (`timeout 30 grep ...`). xargs is one of them: its command reads
# the paths an earlier stage printed.
_EXEC_PREFIXES = {
    'sudo': ({'-u', '-g', '-C', '-D', '-h', '-p', '-r', '-t', '-U', '--user', '--group'}, 0),
    'command': (set(), 0), 'builtin': (set(), 0), 'exec': ({'-a'}, 0), 'nohup': (set(), 0),
    'time': ({'-f', '-o', '--format', '--output'}, 0),
    'nice': ({'-n', '--adjustment'}, 0),
    'env': ({'-u', '-C', '-S', '--unset', '--chdir', '--split-string'}, 0),
    'timeout': ({'-k', '-s', '--kill-after', '--signal'}, 1),
    'stdbuf': ({'-i', '-o', '-e', '--input', '--output', '--error'}, 0),
    'ionice': ({'-c', '-n', '-p', '--class', '--classdata', '--pid'}, 0),
    'chrt': (set(), 1), 'taskset': (set(), 1),
    'flock': ({'-w', '-E', '--timeout', '--conflict-exit-code'}, 1),
    'xargs': ({'-a', '-d', '-E', '-e', '-I', '-i', '-L', '-l', '-n', '-P', '-s', '--arg-file', '--delimiter',
               '--eof', '--replace', '--max-lines', '--max-args', '--max-procs', '--max-chars',
               '--process-slot-var'}, 0),
}
_SHELLS = {'sh', 'bash', 'zsh', 'dash', 'ksh', 'fish'}
# Shell words that open a compound command: `if grep -rq x src/; then` runs grep.
_KEYWORDS = {'if', 'then', 'elif', 'else', 'do', 'while', 'until', '!', '{'}
_INTERPRETER_RE = re.compile(r'^(?:python[0-9.]*|pypy[0-9.]*|node|nodejs|perl|ruby|bun|deno)$')
# The calls an inline program walks a tree with. One level (os.listdir,
# readdirSync without recursive) is a listing, not a hunt, and is absent.
_TRAVERSAL_RE = re.compile(
    r'os\.walk\s*\(|\.rglob\s*\(|\bwalkSync\s*\(|File::Find|\bFind\.find\s*\('
    r'|\bglob\w*\s*\([^)]*\*\*|\.glob\s*\([^)]*\*\*|\bDir\s*(?:\.glob\s*\(|\[)[^)\]]*\*\*'
    r'|\brecursive\s*[:=]\s*(?:True|true)\b')
_CWD_RE = re.compile(r'getcwd\s*\(|Path\s*\(\s*\)|Path\.cwd\s*\(|process\.cwd\s*\(|Dir\.pwd')
_SQ_RE = re.compile(r"'([^'\n]{1,400})'")
_DQ_RE = re.compile(r'"([^"\n]{1,400})"')
# A heredoc: `<<WORD` / `<<'WORD'` / `<<-WORD`, the rest of its line, the body,
# and the terminator line. The body is cut out before tokenising (it is not
# shell) and kept as the input an interpreter reading stdin runs.
_HEREDOC_RE = re.compile(r"<<-?[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1([^\n]*)\n(.*?)^[ \t]*\2[ \t]*$",
                         re.S | re.M)


def _is_recursive_flag(a):
    if a in _RECURSIVE_FLAGS or a.startswith('--include='):
        return True
    # Clustered short flags -- `-rn`, `-nr`, `-Ri` all recurse.
    return len(a) > 1 and a[0] == '-' and a[1] != '-' and (
        'r' in a[1:] or 'R' in a[1:])


def _abs_in(p, cwd):
    p = os.path.expanduser(os.path.expandvars(p))
    return p if os.path.isabs(p) else os.path.join(cwd, p)


def _glob_base(a, cwd):
    # The directory a glob operand walks (`src/*.py` -> src, `*.py` -> cwd),
    # or None when it is no glob or its base is not a directory.
    cut = [a.index(c) for c in '*?[' if c in a]
    if not cut:
        return None
    head = a[:min(cut)]
    base = _abs_in(head.rsplit('/', 1)[0], cwd) if '/' in head else cwd
    return base if os.path.isdir(base) else None


def _split_heredocs(command):
    bodies = []

    def _cut(m):
        bodies.append(m.group(4))
        return '<<' + m.group(2) + m.group(3)
    try:
        return _HEREDOC_RE.sub(_cut, command), bodies
    except Exception:
        return command, bodies


def _shell_segments(command):
    # Every PIPELINE in the command, each a list of its stages' argv,
    # quoting-aware: shlex with punctuation chars splits only at a real
    # operator, so `git commit -m "a|b && c"` stays one command. Sequence
    # operators (`;` `&&` `||` `&`, a newline, a subshell paren) start a new
    # pipeline; `|` starts a new stage of the same one. Redirections drop the
    # operator and its target.
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars='();<>|&\n')
        lex.whitespace = ' \t\r'
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        return []
    pipelines, stages, cur = [], [], []
    skip_next = False
    for t in tokens:
        if skip_next:
            skip_next = False
            continue
        if t and set(t) <= set('();<>|&\n'):
            if '<' in t or '>' in t:
                skip_next = True          # the operator AND its target
            elif t in ('|', '|&'):
                stages.append(cur)
                cur = []
            else:
                stages.append(cur)
                pipelines.append([s for s in stages if s])
                stages, cur = [], []
            continue
        cur.append(t)
    stages.append(cur)
    pipelines.append([s for s in stages if s])
    return [p for p in pipelines if p]


def _unwrap(argv):
    # (the argv a prefix chain finally runs, True when xargs is in the chain)
    via_xargs = False
    for _ in range(8):
        while argv and (argv[0] in _KEYWORDS or ('=' in argv[0] and not argv[0].startswith('-')
                                                  and argv[0].split('=', 1)[0].isidentifier())):
            argv = argv[1:]
        if not argv:
            break
        name = os.path.basename(argv[0])
        spec = _EXEC_PREFIXES.get(name)
        if spec is None:
            break
        takes, positionals = spec
        via_xargs = via_xargs or name == 'xargs'
        i = 1
        while i < len(argv):
            a = argv[i]
            if a == '--':
                i += 1
                break
            if name == 'env' and '=' in a and not a.startswith('-'):
                i += 1
                continue
            if not a.startswith('-') or a == '-':
                break
            i += 2 if a in takes else 1
        argv = argv[i + positionals:]
    return argv, via_xargs


def _stage_paths(argv, cwd):
    # The first tree a stage names (an existing directory, or a glob's base).
    argv, _ = _unwrap([a for a in argv if not a.startswith('$(')])
    for a in argv[1:]:
        if a.startswith('-'):
            continue
        p = _abs_in(a, cwd)
        if os.path.isdir(p):
            return p
        g = _glob_base(a, cwd)
        if g:
            return g
    return None


def _git_grep_target(argv, cwd):
    i = 1
    while i < len(argv) and argv[i].startswith('-'):
        a = argv[i]
        if a == '-C' and i + 1 < len(argv):
            cwd = _abs_in(argv[i + 1], cwd)
            i += 2
        elif a in ('-c', '--git-dir', '--work-tree', '--namespace'):
            i += 2
        else:
            i += 1
    if i >= len(argv) or argv[i] != 'grep':
        return None
    rest = argv[i + 1:]
    if '--' in rest:
        paths = [p for p in rest[rest.index('--') + 1:] if p]
        if paths:
            return _abs_in(paths[0], cwd)
    return cwd


def _inline_program_target(argv, cwd, bodies):
    # The tree an inline program walks: `python -c`, `node -e`, or a program
    # read from a heredoc on stdin. A script file is not visible here.
    code = None
    for j, a in enumerate(argv[1:], 1):
        if a in ('-c', '-e', '-E', '--eval', '-p', '--print') and j + 1 < len(argv):
            code = argv[j + 1]
            break
        if not a.startswith('-'):
            break
        if a == '-':
            code = '\n'.join(bodies)
            break
    else:
        if bodies:
            code = '\n'.join(bodies)
    if not code or not _TRAVERSAL_RE.search(code):
        return None
    lits = sorted([(m.start(), m.group(1)) for m in _SQ_RE.finditer(code)]
                  + [(m.start(), m.group(1)) for m in _DQ_RE.finditer(code)])
    for _pos, lit in lits:
        if lit in ('.', './'):
            return cwd
        cut = [lit.index(c) for c in '*?[' if c in lit]
        if cut:
            # A pattern names a tree only through its own directory part:
            # `rglob('*.py')` is relative to a Path this text may not name.
            g = _glob_base(lit, cwd) if '/' in lit[:min(cut)] else None
            if g:
                return g
            continue
        cand = _abs_in(lit, cwd)
        if os.path.isdir(cand):
            return cand
    return cwd if _CWD_RE.search(code) else None


def _argv_hunt_target(argv, cwd, later=False, upstream=None, bodies=(), depth=0):
    # The tree this ONE stage hunts, or None. `later` = a later pipeline stage
    # (it reads stdin, so it hunts only when it names a tree itself);
    # `upstream` = the tree an earlier stage of the pipeline named.
    argv = [a for a in argv if not a.startswith('$(')]
    argv, via_xargs = _unwrap(argv)
    if not argv:
        return None
    cmd = os.path.basename(argv[0])
    args = argv[1:]

    if cmd in _SHELLS:
        for j, a in enumerate(args):
            if a.startswith('-') and not a.startswith('--') and 'c' in a[1:]:
                if j + 1 < len(args) and depth < 3:
                    return _bash_hunt_target(args[j + 1], cwd, depth + 1)
                return None
            if not a.startswith('-'):
                return None
        return None
    if cmd == 'eval':
        return _bash_hunt_target(' '.join(args), cwd, depth + 1) if args and depth < 3 else None
    if _INTERPRETER_RE.match(cmd):
        return _inline_program_target(argv, cwd, bodies)
    if cmd == 'git':
        return _git_grep_target(argv, cwd)
    if cmd == 'find':
        pos = []
        for a in args:
            if a.startswith('-') or a in ('(', '!', ')'):
                break
            pos.append(a)
        target = _abs_in(pos[0], cwd) if pos else cwd
        if any(a in _FIND_BY_NAME for a in args):
            return target
        for j, a in enumerate(args):
            if a in _FIND_EXEC:
                inner, _ = _unwrap(args[j + 1:])
                if inner and (os.path.basename(inner[0]) in _HUNT_CMDS
                              or (os.path.basename(inner[0]) == 'git' and 'grep' in inner[1:4])):
                    return target
        return None
    if cmd in _FINDERS:
        pos = [a for a in args if not a.startswith('-')]
        return _abs_in(pos[1], cwd) if len(pos) > 1 else cwd
    if cmd not in _HUNT_CMDS:
        return None

    pos = [a for a in args if not a.startswith('-')]
    if via_xargs:
        # Its paths arrive on stdin from the stages before it: the hunt is over
        # whatever tree they came from.
        for cand in pos[1:]:
            if os.path.isdir(_abs_in(cand, cwd)):
                return _abs_in(cand, cwd)
        return upstream or cwd
    named = None
    for cand in pos[1:]:
        p = _abs_in(cand, cwd)
        if os.path.isdir(p):
            named = p
            break
        g = _glob_base(cand, cwd)
        if g:
            named = g
            break
    if later:
        return named
    if any(_is_recursive_flag(a) for a in args):
        return _abs_in(pos[1], cwd) if len(pos) > 1 else cwd
    if cmd in _RECURSIVE_BY_DEFAULT and pos:
        return _abs_in(pos[1], cwd) if len(pos) > 1 else cwd
    return named


def _bash_hunt_target(command, cwd=None, depth=0):
    # Return the hunted path, or None when this command is not a hunt.
    #
    # DEFAULT IS ALLOW. Only a positively-identified tree hunt returns a path:
    # registering `Bash` against a body that fell through to `os.getcwd()`
    # once BLOCKED `git commit`, and a gate that denies everything is
    # disabled permanently.
    cwd = cwd or os.getcwd()
    if not isinstance(command, str) or not command:
        return None
    command, bodies = _split_heredocs(command)
    for pipeline in _shell_segments(command):
        first = pipeline[0]
        if len(pipeline) == 1 and first[0] == 'cd':
            dest = first[1] if len(first) > 1 else '~'
            if dest != '-':
                cwd = _abs_in(dest, cwd)
            continue
        upstream = None
        for k, argv in enumerate(pipeline):
            hunted = _argv_hunt_target(argv, cwd, later=k > 0, upstream=upstream, bodies=bodies, depth=depth)
            if hunted is not None:
                return hunted
            if upstream is None:
                upstream = _stage_paths(argv, cwd)
    return None
'''


# The two hunt denials, as the agent reads them on every provider. Claude Code's check-grep and Cursor's shell gate
# splice them (repr) into their self-contained scripts, the cores read them here: one text, never a hand-kept copy.
HUNT_SHELL_DENIAL = (
    "cortex indexes this path. That shell hunt reaches the same code via cortex_search(query, project=...) for "
    "meaning, or cortex_search_code(query) for an exact symbol or string -- both search the whole indexed project "
    "and return ~2 KB instead of ~25 KB. Once you have asked cortex, grep is the sanctioned fallback for what it "
    "could not answer. Piping (`... | grep x`) and grep on one named file are never blocked."
)
#: ``{tool}`` is the provider's own search tool (Grep, grep_search), so the fallback names a tool that exists there.
HUNT_TOOL_DENIAL_TEMPLATE = (
    'cortex indexes this path. Use cortex_search("{pattern}", project=...) for meaning, or '
    'cortex_search_code("{pattern}") for an exact symbol or string — both search the whole indexed project and '
    "return ~2 KB instead of ~25 KB. Once you have asked cortex, {tool} is the sanctioned fallback for what it "
    "could not answer, and it is always correct for a single named file."
)


# ---------------------------------------------------------------------------
# The read rule and the stash rule, shared
# ---------------------------------------------------------------------------
#
# Both lived inline in claude.py (CHECK_READ_HOOK, CHECK_GIT_STASH_HOOK), so they reached one provider. Moved here
# as FUNCTIONS, not as module-level statements, so one definition serves both deliveries: spliced into a
# self-contained script (Claude Code, Cursor's shell gate) and executed in process by the neutral cores below. The
# emitter keeps its payload shape and its deny shape; it does not own what counts as a large read or a foreign
# stash entry.
#
# READ: splice AFTER CORTEX_COVERAGE_SRC (`_cortex_covers`). DEFAULT IS ALLOW at every step.
READ_RULE_SRC = r'''
_LINE_THRESHOLD = 200  # above this, prefer cortex
_ALWAYS_OK_EXTENSIONS = {
    '.md', '.txt', '.json', '.yaml', '.yml', '.toml', '.cfg', '.ini',
    '.env', '.sh', '.sql',
}


def _read_refusal(file_path, limit, project_root):
    """The redirect for a whole-file read of a large source file in an indexed tree, or None."""
    if not file_path:
        return None
    # Allow: a bounded window. A small `limit` is functionally cortex_read_section, and Claude Code's Edit
    # requires a prior Read.
    if isinstance(limit, int) and limit > 0 and limit <= 100:
        return None
    # Allow: a read outside the project tree (user data, temp files, logs).
    try:
        if not os.path.realpath(file_path).startswith(os.path.realpath(project_root) + os.sep):
            return None
    except OSError:
        return None
    # Allow: cortex does not cover it -- no alternative to route to.
    if not _cortex_covers(file_path or project_root, project_root):
        return None
    # Allow: non-source files, where a cortex header adds nothing.
    if os.path.splitext(file_path)[1].lower() in _ALWAYS_OK_EXTENSIONS:
        return None
    # Allow: small enough that a read is cheaper than a cortex round-trip.
    try:
        with open(file_path, 'rb') as f:
            line_count = sum(1 for _ in f)
    except (OSError, ValueError):
        return None
    if line_count <= _LINE_THRESHOLD:
        return None
    rel = os.path.relpath(file_path, project_root)
    return (
        f'Use cortex_read_header("{rel}") to get this file\'s purpose + section '
        f'index ({line_count} lines), then '
        f'cortex_read_section(path, start_line, end_line) '
        f'for the specific range you need. Read(full_file) on files > {_LINE_THRESHOLD} '
        f'lines wastes tokens when cortex can return a targeted slice.'
    )'''


# STASH, CONSUMER SIDE. The git guard (`okuro setup-git-guards`, STASH) refuses NEW entries on refs/stash in its
# reference-transaction hook. It cannot refuse `stash pop` / `apply` / `branch`: those write the index and the tree
# first and touch refs/stash only to drop afterwards (verified 2026-10-08 on git 2.43: apply fires only
# post-index-change, pop's first ref transaction comes after the apply). The gap is pre-execution, so only a
# provider's pre-tool seam can close it, and it is closed on every provider that has one.
#
# Measured 2026-10-08, three agents in three okuro worktrees within ten minutes: `git stash push ...; <tests>; git
# stash pop -q`. The push was refused, `;` carried on, and pop applied another tree's entry as seven modify/delete
# conflicts in each tree. Scope is the repos carrying the okuro shared-ref guard; plain repos keep ordinary stash
# workflows. Escapes: OKURO_ALLOW_STASH in the command or the hook's environment, or an entry named by commit id.
# Resolution failure allows. Needs `os, re, shlex, subprocess` in the host script.
GIT_STASH_RULE_SRC = r'''
_GUARD_MARKER = 'okuro shared-ref guard'
_APPLYING = ('pop', 'apply', 'branch')
_SHA = re.compile(r'^[0-9a-f]{7,40}$')
_WRAPPERS = ('sudo', 'command', 'time', 'nice', 'env')


def _segments(command):
    lex = shlex.shlex(command, posix=True, punctuation_chars='();<>|&\n')
    lex.whitespace = ' \t\r'
    lex.whitespace_split = True
    segs, cur, skip = [], [], False
    for t in lex:
        if skip:
            skip = False
        elif t and set(t) <= set('<>&'):
            if '<' in t or '>' in t:
                skip = True
            else:
                segs.append(cur)
                cur = []
        elif t and set(t) <= set(';|()&\n'):
            segs.append(cur)
            cur = []
        else:
            cur.append(t)
    segs.append(cur)
    return [s for s in segs if s]


def _git(cwd, *args):
    r = subprocess.run(['git', '-C', cwd, *args], capture_output=True, text=True, timeout=5)
    return r.stdout.strip() if r.returncode == 0 else ''


def _guarded(cwd):
    common = _git(cwd, 'rev-parse', '--path-format=absolute', '--git-common-dir')
    if not common:
        return False
    hooks = _git(cwd, 'config', '--get', 'core.hooksPath')
    if hooks:
        top = _git(cwd, 'rev-parse', '--show-toplevel') or cwd
        hooks = os.path.join(top, os.path.expanduser(hooks))
    else:
        hooks = os.path.join(common, 'hooks')
    try:
        with open(os.path.join(hooks, 'reference-transaction'), errors='replace') as fh:
            return _GUARD_MARKER in fh.read()
    except OSError:
        return False


def _stash_apply(argv, cwd):
    """(sub, target_dir) when argv applies a stash entry by position, else None."""
    while argv and ('=' in argv[0] or argv[0] in _WRAPPERS):
        argv = argv[1:]
    if not argv or os.path.basename(argv[0]) != 'git':
        return None
    i = 1
    while i < len(argv) and argv[i].startswith('-'):
        if argv[i] == '-C' and i + 1 < len(argv):
            cwd = os.path.join(cwd, os.path.expanduser(os.path.expandvars(argv[i + 1])))
            i += 2
        elif argv[i] == '-c':
            i += 2
        else:
            i += 1
    if i >= len(argv) or argv[i] != 'stash':
        return None
    rest = [a for a in argv[i + 1:] if not a.startswith('-')]
    if not rest or rest[0] not in _APPLYING:
        return None
    named = rest[2:] if rest[0] == 'branch' else rest[1:]
    if any(_SHA.match(a) for a in named):
        return None
    return rest[0], cwd


def _stash_refusal(command, cwd):
    """The refusal for a `git stash pop|apply|branch` that would apply another tree's entry, or None."""
    if not isinstance(command, str) or 'stash' not in command:
        return None
    if 'OKURO_ALLOW_STASH' in command or os.environ.get('OKURO_ALLOW_STASH'):
        return None
    try:
        for argv in _segments(command):
            if argv[0] == 'cd':
                dest = argv[1] if len(argv) > 1 else '~'
                if dest != '-':
                    cwd = os.path.join(cwd, os.path.expanduser(os.path.expandvars(dest)))
                continue
            hit = _stash_apply(argv, cwd)
            if hit and os.path.isdir(hit[1]) and _guarded(hit[1]):
                sub, where = hit
                top = _git(where, 'stash', 'list', '-1', '--format=%gd %H %gs') or '(empty)'
                break
        else:
            return None
    except Exception:
        return None
    return (
        f"`git stash {sub}` refused before anything in this command ran. In this "
        f"repo the stash stack is ONE stack for the main tree and every sibling "
        f"worktree, and the okuro git guard refuses new entries -- so whatever is "
        f"on top was left by another tree. Top entry right now:\n  {top}\n"
        f"A {sub} here writes that work into YOUR tree.\n\n"
        f"To compare against base without stash:\n"
        f"  git diff -- <files> > /tmp/wip.patch && git checkout -- <files>\n"
        f"  ... run the baseline ...\n"
        f"  git apply /tmp/wip.patch\n"
        f"To restore one specific entry on purpose, name it by commit id: "
        f"git stash apply <sha>. Bypass: OKURO_ALLOW_STASH=1 git stash {sub} ..."
    )'''


# ---------------------------------------------------------------------------
# Neutral cores — the same fragments, executed in process
# ---------------------------------------------------------------------------
#
# The hook-spec registry (`_hook_registry`) names one of these per tool-gate spec as its `core`. A provider's thin
# emitter maps its payload onto a ToolCall and its contract around the verdict; the decision is made here, by the
# SAME source the self-contained Claude Code and Cursor scripts splice in. The fragments are executed rather than
# re-written as ordinary functions because the source strings are the single definition: a second, importable copy
# is the drift this module exists to end.
#
# Every core returns the refusal text the agent reads, or None for "let it run". A kind a core does not gate is None.

from dataclasses import dataclass  # noqa: E402


@dataclass(frozen=True)
class ToolCall:
    """One provider's tool call, provider-blind."""

    #: "shell" (a command line), "search" (a provider's own code-search tool) or "read" (its read-file tool).
    kind: str
    #: The provider's own tool name, so refusal text names a tool that exists there.
    tool: str
    #: The directory the call is relative to (the payload's, never assumed to be the hook process's).
    cwd: str
    command: str | None = None
    path: str | None = None
    pattern: str | None = None
    #: A read's line window when the provider reports one; None = unbounded.
    limit: int | None = None
    #: Caller identity for the cortex-tried marker, as the payload names it; both None = the shared slot (Cursor
    #: only, see hunt_gate).
    agent_id: str | None = None
    session_id: str | None = None
    #: Post-tool only (hook spec "rule-warn"): what the tool printed, and the transcript the payload names. Kind
    #: "edit" is a post-tool call that wrote ``path``.
    output: str | None = None
    transcript_path: str | None = None


_RULES_NS: dict | None = None


def _rules() -> dict:
    """Every shared fragment, executed once into one namespace. They share no names: Cursor's shell gate already
    holds most of them in one script."""
    global _RULES_NS
    if _RULES_NS is None:
        import json
        import os
        import re
        import shlex
        import subprocess
        import sys

        ns: dict = {"__name__": "okuro_gate_rules", "json": json, "os": os, "re": re, "shlex": shlex,
                    "subprocess": subprocess, "sys": sys, "_ROUTES": {}}
        src = "\n\n\n".join(s.strip() for s in (SHELL_ROUTE_MATCHER_SRC, CORTEX_COVERAGE_SRC, HUNT_DETECT_SRC,
                                                 CORTEX_SEQUENCE_SRC, READ_RULE_SRC, GIT_STASH_RULE_SRC)) + "\n"
        exec(compile(src, "<okuro gate rules>", "exec"), ns)  # noqa: S102 — okuro's own constant source
        _RULES_NS = ns
    return _RULES_NS


def _abs(path: str, cwd: str) -> str:
    import os

    return path if os.path.isabs(path) else os.path.join(cwd, path)


def system_state_gate(call: ToolCall) -> str | None:
    """check-system: a shell command that IS a compiled system-state route -> the sysinfo tool."""
    if call.kind != "shell" or not isinstance(call.command, str) or not call.command:
        return None
    ns = _rules()
    ns["_ROUTES"] = compile_system_state_routes()
    hit = ns["_match"](call.command)
    if not hit:
        return None
    native, okuro_call = hit
    return ROUTE_DENIAL_TEMPLATE.format(native=native, call=okuro_call)


def store_gate(call: ToolCall) -> str | None:
    """check-store: a shell command naming okuro's store file, other than an operational one -> the typed tool."""
    if call.kind != "shell" or not isinstance(call.command, str):
        return None
    guard = compile_store_guard()
    if not guard or guard["marker"] not in call.command:
        return None
    if any(op in call.command for op in STORE_OPERATIONAL):
        return None
    return STORE_DENIAL_TEMPLATE.format(call=guard["call"])


def hunt_gate(call: ToolCall) -> str | None:
    """check-grep: a tree hunt (shell, or a provider's own search tool) in a cortex-indexed path, before this
    caller tried cortex -> cortex_search / cortex_search_code.

    THE MARKER KEY is ``relay:<session_id>[/agent:<agent_id>]``, the session and agent the provider's payload names
    (session_state.hook_state_key, one rule for writer and reader). With both None — Cursor only, whose hook path
    awaits the owner (batch 2 item 8) — this reads the shared slot (``.current``, then ``stdio``), one file for every
    session on the machine. Codex and Antigravity pass their payload's ids: their okuro server does not learn those
    ids yet (on the relay it keys by a minted session), so their own cortex call does not release their grep — which
    on the relay was already so — but no other session's ever does (todo 24ead814).
    """
    import os

    ns = _rules()
    if ns["_cortex_already_tried"](call.agent_id, call.session_id):
        return None
    if call.kind == "shell":
        if not isinstance(call.command, str) or not call.command:
            return None
        hunted = ns["_bash_hunt_target"](call.command, call.cwd)
        if hunted is None or not ns["_cortex_covers"](hunted, call.cwd):
            return None
        return HUNT_SHELL_DENIAL
    if call.kind == "search":
        path = _abs(call.path, call.cwd) if isinstance(call.path, str) and call.path else None
        if path and os.path.isfile(path):
            return None  # one named file: what a search tool is for
        if not ns["_cortex_covers"](path or call.cwd, call.cwd):
            return None
        return HUNT_TOOL_DENIAL_TEMPLATE.format(pattern=call.pattern or "", tool=call.tool)
    return None


def read_gate(call: ToolCall) -> str | None:
    """check-read: a whole-file read of a large source file in a cortex-indexed tree -> cortex_read_header."""
    if call.kind != "read" or not isinstance(call.path, str) or not call.path:
        return None
    return _rules()["_read_refusal"](_abs(call.path, call.cwd), call.limit, call.cwd)


def git_stash_gate(call: ToolCall) -> str | None:
    """check-git-stash: `git stash pop|apply|branch` in a repo carrying the okuro shared-ref guard."""
    if call.kind != "shell":
        return None
    return _rules()["_stash_refusal"](call.command, call.cwd)
