# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: AntigravityStreamAdapter — spawn-per-turn agy CLI subprocess + unified-event translator.
# index:
#   imports
#   def translate_antigravity_line
#   def pick_agy_model
#   def parse_agy_models
#   def inline_mcp_server_name
#   def session_home_dir
#   def write_session_mcp_config
#   def write_session_instructions
#   def write_session_relay_hook
#   class AntigravityStreamAdapter
# AGENT_HEADER_END -->
"""Antigravity CLI (``agy``) streaming adapter for inline web sessions.

``agy`` reaches Google's Gemini models — plus Claude and GPT-OSS — on a
consumer subscription. It replaced the gemini CLI as okuro's Google path
when that CLI stopped serving individual accounts on 2026-06-18.

Everything below was measured against **agy 1.1.4** on 2026-07-18, not
inferred from the contract doc. The three findings that shape this
adapter:

1. **No structured output.** ``agy`` has no ``--output-format``; print
   mode emits prose on stdout, nothing else. There are no tool-call
   events, no usage records, and no token deltas to be had. We forward
   stdout LINES as ``token`` events as they arrive — real data, one
   event per line. We never synthesise a fake delta stream, and we
   never fabricate ``tool_call_start`` / ``usage`` events the CLI
   did not give us — nor ``tool_input_delta``: no partial tool
   arguments from agy. A turn therefore renders as
   ``message_start`` → N × ``token`` → ``message_stop``.

2. **No per-invocation MCP flag.** Unlike codex (``-c mcp_servers…``)
   or claude (``--mcp-config <path>``), ``agy`` has no MCP subcommand
   and no config-override flag. Its only config seam is ``$HOME``:
   it reads ``$HOME/.gemini/config/mcp_config.json``. So each session
   gets a private HOME under the okuro sessions dir, and we write the
   inline server into it. Nothing in the user's real ``~/.gemini`` is
   read, written, or mutated, and concurrent sessions cannot collide.

3. **agy speaks HTTP MCP.** Verified by pointing it at a local probe
   listener: it POSTs to the configured URL with the
   ``Authorization: Bearer …`` header from ``headers``, then falls back
   to OAuth discovery on 401. So the session-scoped bearer model used
   by the other adapters works here unchanged — the token goes in the
   config file's ``headers``, never on the command line (argv is world
   readable via /proc).

**OKURO_HOME MUST be pinned in the spawn env.** This is not a nicety.
okuro resolves its own home from ``$OKURO_HOME`` and falls back to
``$HOME/.okuro``; handing an agent a blank HOME with okuro's MCP
attached and ``--dangerously-skip-permissions`` set caused a 141 GB
clone of the real ``~/.okuro`` (including okuro.db) into the temp dir
during development. :meth:`_build_env` pins it and
``tests/bridge/streaming/test_antigravity_home_isolation.py`` asserts
it. Do not remove that test.

Per-turn invocation::

    agy -p "<user message>"
        --dangerously-skip-permissions
        --model "<display name>"
        [--conversation <id>]        # turns 2..n

``--dangerously-skip-permissions`` is the ``--yolo`` equivalent and is
intentional: okuro gates tool calls at the MCP middleware tier, not at
the CLI. Contract §1.4.

Model names are **display strings** with spaces and parens
("Gemini 3.1 Pro (High)") — passed as one argv element, never shell
interpolated. ``agy models`` lists the live set.

Conversation continuity: ``agy`` stores conversations under
``$HOME/.gemini/antigravity-cli/conversations``. Because the session
HOME is stable across turns, ``--continue`` resumes the same thread
without us tracking an id. We still capture ``--conversation`` support
via :attr:`thread_id` for a future rehydrate path.

Latency: a bare turn measured 10–16 s; a turn that actually exercises
okuro MCP tools measured >100 s (okuro exposes 261 tools and agy loads
them per spawn). The registry already gives non-claude providers a
600 s start budget — do not tighten it for this adapter.

Stderr discipline matches claude/codex: tee to the transcript under an
``stderr`` envelope, never onto the unified event stream — EXCEPT that a
turn which exits non-zero attaches its bounded stderr tail to the
``error`` event. See :meth:`_wait_turn`.

DRIFT NOTE — measured 2026-09-20 against **agy 1.2.7**
------------------------------------------------------
Everything above was measured against agy 1.1.4 and parts of it have since
gone stale. What this revision re-measured and acted on:

* **Finding 3 (HTTP MCP) holds.** The private-HOME MCP seam still works and
  a turn still attaches.
* **The model names moved.** ``"Gemini 3.5 Flash (High)"`` — the literal
  this module and ``registry._default_model_for`` both pinned — no longer
  exists, and agy rejects it at argument validation with rc=1 before it
  reaches auth or the network. This was the whole of the "turn dies in 2s"
  failure. Handled by resolving the model against the live ``agy models``
  list at spawn time rather than by bumping the literal.
* **The private HOME hid okuro's own instructions.** Fixed by seeding, not
  by weakening the isolation — see :func:`write_session_instructions`.
* **Finding 1 (no structured output) and finding 2 (no MCP subcommand) are
  both FALSE as of 1.2.7** and are left standing above only as the record
  of what 1.1.4 did. agy 1.2.7 has ``--output-format text|json|stream-json``,
  ``--json-schema`` and an ``mcp`` subcommand (``agy --help``). This adapter
  still forwards stdout LINES as ``token`` events and still emits no
  ``tool_call`` or ``usage`` events. Moving onto ``stream-json`` would give
  it real ones, and it is the obvious next step — deliberately NOT taken
  here, because it is a rewrite of the translator and this change is scoped
  to making the provider run and be measurable.
* Auth does NOT live in ``$HOME``: a turn from a completely empty private
  HOME returned rc=0 in 4.5 s.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import signal
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator, Optional
from okuro.keyring.redact import redact_event
from okuro.db.engine import okuro_home

from .announce import AdapterAnnouncementFilter, AnnouncementPolicy
from .claude import turn_end_event
from .failure import (  # noqa: F401 — STDERR_TAIL_LINES is a re-export
    STDERR_TAIL_LINES,
    StderrTail,
    turn_failed_event,
)

logger = logging.getLogger(__name__)


async def _guarded_spawn(*cmd, **kwargs):
    """Default subprocess factory: okuro.orchestrator.product_guard.spawn."""
    from okuro.orchestrator.product_guard import spawn

    return await spawn(*cmd, **kwargs)


# STDERR_TAIL_LINES and the failure-event shape moved to .failure on
# 2026-09-30 and are re-exported here so existing importers keep working.
# They left because claude and codex needed the same thing and copying the
# constant a third time is how the three adapters would have drifted — the
# bound, the message shape and the `turn_failed` code now have ONE
# definition. Why 40: enough for agy's "invalid model selection" verdict
# plus its full list of alternatives, the worst real case measured.

# Seconds allowed for the `agy models` probe. It measured 1.4 s on agy 1.2.7.
# On timeout the probe returns nothing and the requested model is used
# verbatim — the probe must never be why a turn fails to start.
MODELS_PROBE_TIMEOUT_SEC = 20.0


# ---------------------------------------------------------------------------
# Event translation
# ---------------------------------------------------------------------------


def translate_antigravity_line(
    line: str, *, seq: int, session_id: str, ts: str, message_id: str
) -> list[dict]:
    """Translate one stdout line into unified events.

    Pure function: no I/O, no clock reads — mirrors the claude / codex
    translators so the same test shape applies.

    ``agy`` gives us prose, so there is exactly one honest mapping: the
    line becomes a ``token``. Callers own the surrounding
    ``message_start`` / ``message_stop`` bracketing because those depend
    on turn lifecycle, not on line content.

    Returns an empty list for blank lines so the caller can forward
    stdout verbatim without pre-filtering.
    """
    if not line.strip():
        return []
    return [
        {
            "type": "token",
            "seq": seq,
            "ts": ts,
            "session_id": session_id,
            "message_id": message_id,
            "text": line,
        }
    ]


# ---------------------------------------------------------------------------
# Model resolution — the CLI is the authority on its own model names
# ---------------------------------------------------------------------------
#
# CLASS OF DEFECT this closes: a provider CLI's model identifiers are pinned
# as literals in okuro, the vendor renames them, and every spawn dies at
# argument validation with a bare non-zero rc. Measured 2026-09-20 against
# agy 1.2.7::
#
#     $ agy -p "…" --model "Gemini 3.5 Flash (High)"
#     error: invalid model selection (--model "Gemini 3.5 Flash (High)"
#     --effort ""): model Gemini 3.5 Flash (High) is not recognized as a
#     known model or custom model in settings
#     rc=1
#
# "Gemini 3.5 Flash (High)" was the literal in this module's DEFAULT_MODEL
# and in registry._default_model_for. It was valid on agy 1.1.4 and is gone
# by 1.2.7. Bumping the literal only moves the next failure out a few
# releases, so the repair happens HERE, at the boundary that spawns the CLI:
# whatever model the caller or the registry names is validated against the
# live `agy models` list and, when it no longer exists, substituted for the
# nearest surviving member of the same family and effort tier. A stale
# literal anywhere upstream becomes self-healing rather than fatal.
#
# Substitution is never silent — :meth:`_resolve_model` emits a ``status``
# event naming both the requested and the resolved model, so a measurement
# can never attribute a turn to a model that did not run it.

_VERSION_TOKEN = re.compile(r"^\d+(?:\.\d+)*$")


def _model_tokens(name: str) -> tuple[frozenset[str], tuple[int, ...]]:
    """Split a model identifier into (family tokens, version tuple).

    Works on BOTH shapes agy accepts, and deliberately maps them onto the
    same key so either can be repaired against either:

    * display string — ``"Gemini 3.8 Flash (High)"``
    * slug          — ``"gemini-3.8-flash-high"``

    Both yield ``({"gemini", "flash", "high"}, (3, 8))``. Tokens that do not
    parse as a dotted number stay in the family set, so ``"GPT-OSS 120B
    (Medium)"`` keeps ``120b`` as an identity token rather than mistaking it
    for a version.
    """
    cleaned = (
        name.lower()
        .replace("-", " ")
        .replace("_", " ")
        .replace("(", " ")
        .replace(")", " ")
    )
    family: set[str] = set()
    version: tuple[int, ...] = ()
    for token in cleaned.split():
        if _VERSION_TOKEN.match(token) and not version:
            version = tuple(int(part) for part in token.split("."))
        else:
            family.add(token)
    return frozenset(family), version


def pick_agy_model(requested: str, available: list[tuple[str, str]]) -> str:
    """Choose a model agy will actually accept.

    Pure — no subprocess, no clock — so the substitution rule is testable
    without a CLI. ``available`` is the ``(slug, display)`` list parsed from
    ``agy models``.

    Rules, in order:

    1. ``requested`` matches a live slug or display name (case-insensitive)
       → return it untouched. The overwhelmingly common path; costs nothing.
    2. ``requested`` names a family + effort tier that still exists at a
       different version → return the HIGHEST surviving version of it.
       This is what turns "Gemini 3.5 Flash (High)" into "Gemini 3.8 Flash
       (High)" instead of into an rc=1.
    3. Nothing recognisable, or ``requested`` is empty → return the first
       model agy listed. agy orders its own list best-first.
    4. ``available`` is empty (the probe failed) → return ``requested``
       unchanged. A failed probe must never be the reason a turn does not
       run; let agy render its own verdict and let the stderr tail report
       it.
    """
    if not available:
        return requested

    wanted = (requested or "").strip()
    if wanted:
        lowered = wanted.lower()
        for slug, display in available:
            if lowered in (slug.lower(), display.lower()):
                return requested

        family, _version = _model_tokens(wanted)
        if family:
            matches = [
                (version, display)
                for slug, display in available
                for tokens, version in (_model_tokens(display),)
                if tokens == family or _model_tokens(slug)[0] == family
            ]
            if matches:
                return max(matches, key=lambda pair: pair[0])[1]

    return available[0][1]


def parse_agy_models(stdout: str) -> list[tuple[str, str]]:
    """Parse ``agy models`` output into ``(slug, display)`` pairs.

    The live format (agy 1.2.7) is a preamble line followed by one
    tab-separated row per model::

        Fetching available models...
        gemini-3.8-flash-high\tGemini 3.8 Flash (High)

    Rows without a tab are preamble or chatter and are dropped, so a future
    banner change costs nothing.
    """
    models: list[tuple[str, str]] = []
    for line in stdout.splitlines():
        if "\t" not in line:
            continue
        slug, _, display = line.partition("\t")
        slug, display = slug.strip(), display.strip()
        if slug and display:
            models.append((slug, display))
    return models


# ---------------------------------------------------------------------------
# Per-session HOME + MCP config
# ---------------------------------------------------------------------------


def _short_session(session_id: str) -> str:
    return session_id[:8]


def inline_mcp_server_name(session_id: str) -> str:
    """Session-unique MCP server key.

    Unique per session even though each session has a private HOME —
    the name shows up in agy's logs and in okuro's MCP access records,
    so a collision-free name keeps those readable.
    """
    return f"okuro-inline-{_short_session(session_id)}"


def session_home_dir(session_id: str, *, okuro_home: Optional[Path] = None) -> Path:
    """Private ``$HOME`` for one agy session.

    Lives under the okuro sessions dir (not /tmp) so it shares the
    transcript's lifecycle and backup posture.
    """
    base = okuro_home or _okuro_home()
    return base / "sessions" / f"agy-home-{session_id}"


def _okuro_home() -> Path:
    home_env = os.environ.get("OKURO_HOME")
    if home_env:
        return Path(home_env)
    return okuro_home()


def write_session_mcp_config(
    home: Path,
    *,
    session_id: str,
    endpoint_url: str,
    bearer_token: str,
) -> Path:
    """Write the inline okuro MCP server into a session's private HOME.

    agy reads ``$HOME/.gemini/config/mcp_config.json``. The bearer goes
    in ``headers`` — a file we chmod 0600 — rather than on argv, which
    is world-readable through /proc.

    Returns the config path written.
    """
    config_dir = home / ".gemini" / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    config_path = config_dir / "mcp_config.json"
    payload = {
        "mcpServers": {
            inline_mcp_server_name(session_id): {
                "url": endpoint_url,
                "headers": {"Authorization": f"Bearer {bearer_token}"},
            }
        }
    }
    config_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    with contextlib.suppress(OSError):
        config_path.chmod(0o600)
    return config_path


# Managed-block markers for the always-on comm directive. Identical to the
# pair in okuro.sense.providers.antigravity so a seeded GEMINI.md is
# byte-comparable with the deployed one.
_GEMINI_BLOCK_BEGIN = "<!-- OKURO:COMM-PROTOCOL:BEGIN — auto-generated, do not edit -->"
_GEMINI_BLOCK_END = "<!-- OKURO:COMM-PROTOCOL:END -->"


def write_session_instructions(home: Path) -> list[Path]:
    """Seed okuro's instruction surface into a session's private HOME.

    WHY THIS EXISTS. The private HOME above is the only seam agy gives us
    for scoping MCP, and it is deliberate — see :meth:`_build_env`. But it
    also hides ``~/.gemini``, and ``~/.gemini`` is where okuro DEPLOYS this
    provider's instructions. Measured 2026-09-20: a streaming agy session
    could not see okuro's ``AGENTS.md`` at all, which made it the one
    provider that could not be compared with the others on
    instruction-following. The isolation is right; the missing instructions
    were the defect.

    The fix seeds rather than un-isolates, and it seeds by REGENERATING from
    the same builders ``okuro.sense.providers.antigravity`` uses, never by
    copying out of the user's ``~/.gemini``. That directory is shared with
    the owner's own agy CLI and is not read, written or swept here.

    WHAT IS SUFFICIENT, and why this set. Measured against agy 1.2.7 by
    planting distinct codewords in a private HOME and asking for them back —
    the session returned BOTH, so agy honours both files from ``$HOME``:

    ===========================  =========  =================================
    surface                      seeded     reason
    ===========================  =========  =================================
    ``.gemini/AGENTS.md``        yes        the instruction file itself; the
                                            thing being measured
    ``.gemini/GEMINI.md``        yes        okuro's system-tier always-on
                                            comm directive; outranks
                                            AGENTS.md, so omitting it would
                                            measure a weaker config than a
                                            real session runs
    ``.gemini/hooks/`` +         NO         (the per-turn context hook; the
    ``config/hooks.json``                   Context Relay hook IS written, by
                                            :func:`write_session_relay_hook`)
                                            the deployed hook body hardcodes
                                            ``~/.okuro/profile-turn-context``
                                            (sense/providers/antigravity.py,
                                            PREINVOCATION_HOOK). Under a
                                            private HOME ``~`` resolves to
                                            THAT home, the path is absent and
                                            the hook emits ``{}``. Seeding it
                                            would add a per-turn subprocess
                                            that injects nothing.
    ===========================  =========  =================================

    In the real deploy GEMINI.md is a user-owned file okuro owns one block
    of; a private HOME has no user half to preserve, so the block is written
    alone, markers included, keeping the two forms comparable.

    Best-effort by design: a profile that yields no directive, or a write
    that fails, costs instructions — never the session. Returns the paths
    actually written.
    """
    written: list[Path] = []
    gemini_dir = home / ".gemini"

    # HARD REFUSAL — never seed into the user's real ~/.gemini. That
    # directory is shared with the owner's own agy CLI: AGENTS.md there is
    # okuro-owned but GEMINI.md is HIS file that okuro owns one block of,
    # and this function writes whole files. One caller passing the wrong
    # home_dir would silently replace both. A private HOME has no user half
    # to preserve, which is the only reason whole-file writes are safe here,
    # so the guard enforces exactly that precondition.
    try:
        user_gemini = (Path.home() / ".gemini").resolve()
        if gemini_dir.resolve() == user_gemini:
            logger.error(
                "agy-stream: REFUSING to seed instructions into the user's own "
                "~/.gemini (home=%s). A session HOME must be private.",
                home,
            )
            return written
    except OSError:
        pass

    try:
        from okuro.sense.bootstrap.sections import build_behavioral_section
        from okuro.sense.providers.template import build_instructions

        body = build_instructions("antigravity", build_behavioral_section())
    except Exception:  # noqa: BLE001
        logger.exception("agy-stream: AGENTS.md render failed; session runs uninstructed")
        body = ""

    if body.strip():
        try:
            gemini_dir.mkdir(parents=True, exist_ok=True)
            agents_md = gemini_dir / "AGENTS.md"
            agents_md.write_text(body, encoding="utf-8")
            written.append(agents_md)
        except OSError:
            logger.exception("agy-stream: AGENTS.md seed write failed home=%s", home)

    try:
        from okuro.sense.providers._profile_compliance import build_comm_directive

        directive = build_comm_directive()
    except Exception:  # noqa: BLE001
        logger.exception("agy-stream: comm directive render failed")
        directive = ""

    if directive.strip():
        block = (
            _GEMINI_BLOCK_BEGIN
            + "\n\n## Communication protocol (okuro — Always-On)\n\n"
            + directive.strip()
            + "\n\n"
            + _GEMINI_BLOCK_END
            + "\n"
        )
        try:
            gemini_dir.mkdir(parents=True, exist_ok=True)
            gemini_md = gemini_dir / "GEMINI.md"
            gemini_md.write_text(block, encoding="utf-8")
            written.append(gemini_md)
        except OSError:
            logger.exception("agy-stream: GEMINI.md seed write failed home=%s", home)

    return written


def write_session_relay_hook(home: Path) -> list[Path]:
    """Register the Context Relay's PreInvocation hook in a session's private HOME.

    The owner's ``~/.gemini/config/hooks.json`` carries the relay, but the
    private HOME hides it, so an okuro-streamed agy session compacted with no
    save request and no reload pointer (todo a7effebe). MEASURED 2026-11-27
    (agy 1.5.18): a PreInvocation hook registered in a private HOME's
    ``.gemini/config/hooks.json`` fires, its payload's transcriptPath lies
    under that HOME, and its injectSteps ephemeralMessage reaches the model.

    The hook keeps its state in the REAL ``~/.okuro/relay`` — it resolves
    through ``$OKURO_HOME``, which :meth:`AntigravityStreamAdapter._build_env`
    pins — so the daemon's retention and the learned compaction points cover
    streamed sessions too. The compaction point itself comes from the spawn
    env (bridge ``env_defaults``), never from a shell profile.

    Same precondition as :func:`write_session_instructions`: never the user's
    real ``~/.gemini``. Best-effort: a failure costs the relay, never the
    session. Returns the paths written.
    """
    gemini_dir = home / ".gemini"
    try:
        if gemini_dir.resolve() == (Path.home() / ".gemini").resolve():
            logger.error(
                "agy-stream: REFUSING to write the relay hook into the user's own "
                "~/.gemini (home=%s). A session HOME must be private.",
                home,
            )
            return []
    except OSError:
        pass
    try:
        from okuro.sense.providers.antigravity import AntigravityAdapter

        return [Path(p) for p in AntigravityAdapter().write_context_relay_hook(str(gemini_dir))]
    except Exception:  # noqa: BLE001
        logger.exception("agy-stream: context relay hook not written home=%s", home)
        return []


# ---------------------------------------------------------------------------
# Adapter
# ---------------------------------------------------------------------------


@dataclass
class _StreamState:
    """Mutable runtime state for one antigravity adapter.

    Duplicated from claude / codex by design — three small dataclasses
    is clearer than one shared with optional fields.
    """

    seq: int = 0
    status: str = "running"
    last_event_at: Optional[str] = None
    started_at: Optional[str] = None
    ended_at: Optional[str] = None
    thread_id: Optional[str] = None
    turn_count: int = 0


class AntigravityStreamAdapter:
    """Spawn-per-turn ``agy`` subprocess + unified-event translator.

    Lifecycle:
      * ``start()`` — primes the transcript, builds the private HOME and
        writes the session-scoped MCP config into it.
      * ``send_input(msg)`` — spawns one ``agy -p`` turn; turns 2..n add
        ``--continue`` so agy resumes the conversation stored in the
        session HOME.
      * ``cancel()`` — SIGTERM/SIGKILL any in-flight subprocess, remove
        the private HOME, push the terminal sentinel.

    Public protocol matches claude + codex.
    """

    DEFAULT_BINARY = "agy"
    # A PREFERENCE, not a pin. Whatever lands here (or arrives from the
    # registry, or from the caller) is validated against the live
    # `agy models` list at spawn time and substituted if the vendor has
    # since renamed it — see pick_agy_model. That is what keeps a stale
    # literal from becoming an rc=1.
    DEFAULT_MODEL = "Gemini 3.8 Flash (High)"

    def __init__(
        self,
        *,
        session_id: str,
        model: str = DEFAULT_MODEL,
        system_prompt: Optional[str] = None,
        transcript_path: Path,
        mcp_endpoint_url: Optional[str] = None,
        mcp_bearer_token: Optional[str] = None,
        binary: Optional[str] = None,
        cwd: Optional[str] = None,
        env: Optional[dict[str, str]] = None,
        subprocess_factory: Optional[Any] = None,
        terminate_grace_sec: float = 2.0,
        home_dir: Optional[Path] = None,
        keep_home: bool = False,
        seed_instructions: bool = True,
        models_probe: Optional[Any] = None,
        resume: bool = False,
    ) -> None:
        self.session_id = session_id
        self.model = model or self.DEFAULT_MODEL
        self.system_prompt = system_prompt
        self.transcript_path = transcript_path
        self.mcp_endpoint_url = mcp_endpoint_url
        self.mcp_bearer_token = mcp_bearer_token
        self.binary = binary or self.DEFAULT_BINARY
        self.cwd = cwd
        self._extra_env = dict(env or {})
        # A task process (OKURO_TASK_ID in spawn env) starts behind the
        # read-only product shim: okuro's own code is not the run's to change.
        self._subprocess_factory = subprocess_factory or _guarded_spawn
        self._terminate_grace_sec = terminate_grace_sec
        # keep_home leaves the private HOME on disk after cancel — for
        # debugging a session's agy logs. Off by default: the dir holds a
        # bearer token.
        self._keep_home = keep_home
        # Re-attach (StreamRegistry.reattach): the session HOME survived the
        # previous adapter, so turn 1 of THIS adapter already continues.
        self._resume = bool(resume)
        self.home_dir = home_dir or session_home_dir(session_id)
        self._seed_instructions = seed_instructions
        self._seeded_instructions: list[str] = []
        # Injectable so the resolution RULE can be tested without a CLI.
        # None means "ask the real agy binary".
        self._models_probe = models_probe
        self._resolved_model: Optional[str] = None
        # True when `agy models` gave us nothing, so the model ran
        # unvalidated. Carried onto the error event: a turn that fails on an
        # unchecked model must not look like a turn that failed on a checked
        # one.
        self._model_probe_failed = False
        # Bounded stderr ring. The live stream never carries stderr — agy is
        # noisy in non-TTY mode and would poison SSE — but on a FAILING rc
        # these lines are the entire diagnosis, so the error event carries
        # the tail. See _wait_turn.
        self._stderr_tail = StderrTail()

        self._state = _StreamState()
        self._process: Any = None
        self._event_queue: asyncio.Queue[Optional[dict]] = asyncio.Queue()
        self._readers: list[asyncio.Task] = []
        self._transcript_lock = asyncio.Lock()
        self._on_event_callbacks: list[Any] = []
        # The registry installs a session-wide seq allocator here
        # (set_seq_allocator). None = standalone use; the adapter then
        # numbers from its own counter, which is correct only when nothing
        # else writes into this session's transcript.
        self._seq_allocator: Optional[Any] = None
        # ONE ANNOUNCER PER CALL. agy emits no tool events today (§1 of
        # this module's header) so the filter is inert — it is wired
        # anyway, because the rule belongs to every adapter and the day
        # agy learns to report tool calls is not the day to remember it.
        self._announce_filter = AdapterAnnouncementFilter(
            AnnouncementPolicy(
                server_key=(
                    inline_mcp_server_name(session_id)
                    if (mcp_endpoint_url and mcp_bearer_token)
                    else None
                )
            )
        )
        self._closed = False
        self._mcp_attached = False
        #: Set the moment ``cancel`` begins: the turn its SIGTERM ends is the
        #: session's end (``cancelled``), not a turn the chat waits on.
        self._cancel_requested = False
        self._current_message_id: Optional[str] = None
        #: Line breaks owed before the next printed line of the current
        #: message (None = nothing printed yet). See :meth:`_read_stdout`.
        self._breaks_owed: Optional[int] = None

    # -- lifecycle ----------------------------------------------------------

    async def start(self) -> None:
        if self._state.started_at is not None:
            raise RuntimeError(
                f"AntigravityStreamAdapter for session {self.session_id!r} already started"
            )

        self.transcript_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.transcript_path.exists():
            self.transcript_path.touch(mode=0o600)

        self._state.started_at = _iso_now()
        self._state.last_event_at = self._state.started_at

        # Private HOME is the ONLY way to scope agy's MCP surface — it has
        # no per-invocation config flag. Build it before the first spawn.
        self.home_dir.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            self.home_dir.chmod(0o700)

        # Seed okuro's instruction surface into the private HOME. Without
        # this the session is the one provider okuro cannot measure on
        # instruction-following, because the private HOME hides the
        # ~/.gemini where those instructions are deployed.
        if self._seed_instructions:
            self._seeded_instructions = [
                str(path) for path in write_session_instructions(self.home_dir)
            ]

        # Context Relay: the private HOME hides the owner's relay hook.
        relay_hook = write_session_relay_hook(self.home_dir)

        if self.mcp_endpoint_url and self.mcp_bearer_token:
            write_session_mcp_config(
                self.home_dir,
                session_id=self.session_id,
                endpoint_url=self.mcp_endpoint_url,
                bearer_token=self.mcp_bearer_token,
            )
            self._mcp_attached = True

        await self._emit(
            {
                "type": "status",
                "state": "running",
                "detail": {
                    "model": self.model,
                    "provider": "antigravity",
                    "mcp_attached": self._mcp_attached,
                    "home_dir": str(self.home_dir),
                    "instructions_seeded": self._seeded_instructions,
                    "context_relay": bool(relay_hook),
                },
            }
        )

    async def send_input(
        self,
        message: str,
        preamble: Optional[str] = None,
        client_id: Optional[str] = None,
        origin: Optional[str] = None,
    ) -> None:
        """Spawn one agy turn. Blocks until the turn completes.

        ``preamble`` (the chat side panel's view block) reaches the model
        ahead of ``message`` but never the ``user_echo``: the transcript
        shows what the user typed, not what okuro added.
        ``client_id`` (the sending browser's bubble id) rides the
        ``user_echo`` so that bubble is adopted, not drawn twice.
        ``origin`` ("guide": okuro's report on a guide the user just followed,
        shell/chat/guide.ts) rides the ``user_echo`` too, so the page shows it
        as okuro's note — never as words the user typed.
        """
        if self._state.started_at is None:
            raise RuntimeError("send_input before start()")
        if self._state.status in {"done", "cancelled", "error"}:
            raise RuntimeError(
                f"session {self.session_id!r} is terminal ({self._state.status})"
            )
        # Google's terms (okuro.system.agy_terms): no turn — and no
        # `agy models` probe — while the install has the route switched off.
        # Before the user_echo, so a refused turn leaves no half-turn behind.
        from okuro.system import agy_terms

        agy_terms.check([self.binary, "-p"])

        await self._emit(
            {
                "type": "user_echo",
                "text": message,
                **({"client_id": client_id} if client_id else {}),
                **({"origin": origin} if origin else {}),
            }
        )

        self._state.turn_count += 1
        message_id = f"asst-{self.session_id[:8]}-{self._state.turn_count}"
        self._current_message_id = message_id
        self._breaks_owed = None
        self._stderr_tail.clear()

        await self._resolve_model()

        cmd = self._build_cmd(f"{preamble}\n\n{message}" if preamble else message)
        spawn_env = self._build_env()

        logger.info(
            "agy-stream: spawning turn=%d session=%s model=%r",
            self._state.turn_count,
            self.session_id,
            self.model,
        )

        await self._emit(
            {
                "type": "message_start",
                "message_id": message_id,
                "role": "assistant",
            }
        )

        # THE TURN ENDS ON THE STREAM, however it ends (claude.turn_end_event):
        # agy prints prose and exits, which says nothing the chat could read
        # as "over" — least of all when the turn fails or its spawn raises.
        ok = False
        try:
            ok = await self._run_turn(cmd, spawn_env)
            await self._emit(
                {
                    "type": "message_stop",
                    "message_id": message_id,
                }
            )
            self._current_message_id = None
        finally:
            await self._end_turn(ok)

    async def _run_turn(self, cmd: list[str], spawn_env: dict[str, str]) -> bool:
        """Spawn this turn's agy and wait for it. True = it succeeded."""
        # Large limit for parity with claude/codex: an agy answer that
        # inlines a cortex_read result arrives as one very long line and
        # would otherwise blow asyncio's 64 KB default and kill the reader.
        self._process = await self._subprocess_factory(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=self.cwd,
            env=spawn_env,
            limit=16 * 1024 * 1024,
            # ROCK-SOLID v5 P4.1/P4.2 — own process group.
            #
            # Without this the subagent lives in the ENGINE's process group,
            # which makes the successor-engine reap unimplementable: a
            # process-group SIGTERM aimed at a subagent would take the engine
            # (and its siblings) with it. The legacy dispatcher.py path has
            # had start_new_session=True at its Popen for a long time; the
            # three streaming adapters — the path most subagents now take —
            # never did.
            #
            # It also stops a Ctrl-C / SIGINT to the engine's terminal being
            # broadcast to every live subagent.
            start_new_session=True,
        )

        # agy takes its prompt via -p and does not read stdin. Leaving the
        # pipe open risks the same "waiting for stdin" stall codex hits.
        if self._process.stdin is not None:
            with contextlib.suppress(Exception):
                self._process.stdin.close()

        proc = self._process
        readers = [
            asyncio.create_task(
                self._read_stdout(proc),
                name=f"agy-{self.session_id}-stdout-{self._state.turn_count}",
            ),
            asyncio.create_task(
                self._read_stderr(proc),
                name=f"agy-{self.session_id}-stderr-{self._state.turn_count}",
            ),
        ]
        self._readers.extend(readers)
        return await self._wait_turn(proc, readers)

    async def _end_turn(self, ok: bool) -> None:
        """Tell the chat this turn is over — unless a cancel ended the session
        (its ``cancelled`` status says so; a ``running`` after it would bring
        the session back to life in the registry row)."""
        if self._cancel_requested or self._closed or self._state.status != "running":
            return
        await self._emit(turn_end_event(ok=ok))

    async def cancel(self) -> None:
        if self._closed:
            return
        self._cancel_requested = True

        if self._process is not None:
            try:
                self._process.send_signal(signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(
                    self._process.wait(), timeout=self._terminate_grace_sec
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "agy-stream: SIGTERM grace expired session=%s — SIGKILL",
                    self.session_id,
                )
                with contextlib.suppress(ProcessLookupError):
                    self._process.kill()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._process.wait(), timeout=2.0)

        if self._state.status not in {"done", "error"}:
            self._state.status = "cancelled"

        await self._emit(
            {
                "type": "status",
                "state": self._state.status,
                "detail": {"reason": "cancel-requested"},
            }
        )

        # The private HOME holds the session bearer in a config file — drop
        # it with the session unless explicitly retained for debugging.
        self._detach_home()
        self._mcp_attached = False

        await self._cleanup_readers()
        await self._event_queue.put(None)
        self._closed = True

    async def aclose(self) -> None:
        await self.cancel()

    def _detach_home(self) -> None:
        if self._keep_home:
            logger.info(
                "agy-stream: keeping session HOME session=%s path=%s (holds a bearer)",
                self.session_id,
                self.home_dir,
            )
            return
        try:
            shutil.rmtree(self.home_dir)
        except FileNotFoundError:
            pass
        except OSError:
            logger.exception(
                "agy-stream: could not remove session HOME session=%s path=%s",
                self.session_id,
                self.home_dir,
            )

    # -- streaming surface ---------------------------------------------------

    async def stream(self) -> AsyncIterator[dict]:
        while True:
            evt = await self._event_queue.get()
            if evt is None:
                return
            yield evt

    def poll_events(self, since_seq: int = 0) -> list[dict]:
        if not self.transcript_path.exists():
            return []
        from .claude import UNIFIED_EVENT_TYPES

        events: list[dict] = []
        for line in self.transcript_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                evt = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(evt, dict):
                continue
            if int(evt.get("seq", -1)) >= since_seq:
                if evt.get("type") in UNIFIED_EVENT_TYPES:
                    events.append(evt)
        return events

    # -- introspection -------------------------------------------------------

    @property
    def status(self) -> str:
        return self._state.status

    @property
    def started_at(self) -> Optional[str]:
        return self._state.started_at

    @property
    def ended_at(self) -> Optional[str]:
        return self._state.ended_at

    @property
    def last_event_at(self) -> Optional[str]:
        return self._state.last_event_at

    @property
    def seq(self) -> int:
        return self._state.seq

    @property
    def thread_id(self) -> Optional[str]:
        """Always ``None`` for agy.

        Present so the registry's ``getattr(adapter, "thread_id", None)``
        probe behaves uniformly. agy has no externally visible thread id:
        continuity comes from the stable session HOME plus ``--continue``,
        not from an id we could persist.
        """
        return self._state.thread_id

    @property
    def turn_count(self) -> int:
        return self._state.turn_count

    # -- internals -----------------------------------------------------------

    def _build_cmd(self, message: str) -> list[str]:
        """Render the per-turn agy command.

        Turn 1 starts fresh; turns 2..n add ``--continue`` so agy picks up
        the conversation it stored in this session's private HOME.

        The model is a display string with spaces ("Gemini 3.1 Pro
        (High)") — it goes in as a single argv element, so there is no
        quoting concern. An empty model means "let agy choose".
        """
        cmd = [self.binary, "-p", message, "--dangerously-skip-permissions"]

        model = (self._resolved_model or self.model or "").strip()
        if model:
            cmd.extend(["--model", model])

        if self._state.turn_count > 1 or self._resume:
            cmd.append("--continue")

        return cmd

    async def _probe_models(self) -> list[tuple[str, str]]:
        """Ask the agy binary which models it currently accepts.

        Runs under the SAME private HOME and sanitised env as a turn, so the
        answer is the one the turn would get. Every failure mode — binary
        missing, non-zero rc, timeout — returns an empty list, which
        :func:`pick_agy_model` treats as "use what you were given".
        """
        if self._models_probe is not None:
            return await self._models_probe()

        self._model_probe_failed = True
        from okuro.system import agy_terms

        if agy_terms.refusal([self.binary, "models"]):
            return []
        try:
            proc = await asyncio.create_subprocess_exec(
                self.binary,
                "models",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                cwd=self.cwd,
                env=self._build_env(),
                start_new_session=True,
            )
        except (OSError, ValueError):
            logger.warning(
                "agy-stream: models probe could not spawn %r session=%s",
                self.binary,
                self.session_id,
            )
            return []

        try:
            stdout, _ = await asyncio.wait_for(
                proc.communicate(), timeout=MODELS_PROBE_TIMEOUT_SEC
            )
        except asyncio.TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            logger.warning(
                "agy-stream: models probe timed out session=%s", self.session_id
            )
            return []

        if proc.returncode != 0:
            logger.warning(
                "agy-stream: models probe exited rc=%s session=%s",
                proc.returncode,
                self.session_id,
            )
            return []

        models = parse_agy_models(stdout.decode("utf-8", errors="replace"))
        if models:
            self._model_probe_failed = False
        return models

    async def _resolve_model(self) -> None:
        """Pin the model this session will actually run, once per session.

        Resolution is lazy — it happens on the first turn, not in
        :meth:`start`, so opening a session stays cheap. A substitution is
        announced on the event stream: a measurement that attributed a turn
        to a model the CLI silently replaced would be worse than the rc=1
        this whole path exists to remove.
        """
        if self._resolved_model is not None:
            return

        requested = (self.model or "").strip()
        self._model_probe_failed = False
        available = await self._probe_models()
        resolved = pick_agy_model(requested, available)
        self._resolved_model = resolved

        if self._model_probe_failed:
            # A SILENT PROBE FAILURE REBUILDS THE ORIGINAL BUG. With no live
            # list the model goes out unvalidated, and if it is the retired
            # literal the turn dies rc=1 again — with the cascade invisible.
            # Say so on the stream, at the moment it happens, so the error
            # below can be read as a consequence rather than a mystery.
            logger.warning(
                "agy-stream: models probe gave nothing; running %r unvalidated "
                "session=%s",
                resolved,
                self.session_id,
            )
            await self._emit(
                {
                    "type": "status",
                    "state": "running",
                    "detail": {
                        "provider": "antigravity",
                        "model": resolved,
                        "model_validated": False,
                        "model_probe_failed": True,
                        "probe_timeout_sec": MODELS_PROBE_TIMEOUT_SEC,
                        "reason": (
                            "`agy models` returned nothing; the model was not "
                            "checked against the live list"
                        ),
                    },
                }
            )
            return

        if resolved != requested:
            logger.info(
                "agy-stream: model %r unavailable; using %r session=%s",
                requested,
                resolved,
                self.session_id,
            )
            await self._emit(
                {
                    "type": "status",
                    "state": "running",
                    "detail": {
                        "provider": "antigravity",
                        "model_requested": requested,
                        "model_resolved": resolved,
                        "model_substituted": True,
                        "reason": "requested model is not in `agy models`",
                    },
                }
            )

    def _build_env(self) -> dict[str, str]:
        """Sanitised env for the agy spawn.

        Three things happen here, and the second is load-bearing:

        1. ``HOME`` points at the session's private dir — the only seam
           agy gives us for scoping its MCP surface.
        2. ``OKURO_HOME`` is pinned to the REAL okuro home. Without this,
           okuro's MCP server resolves its home under the fake HOME,
           finds nothing, and seeds itself from the real one — a 141 GB
           copy of ~/.okuro (okuro.db included) was produced this way
           during development. Never remove this line.
        3. ``GEMINI_*`` / ``ANTIGRAVITY_*`` env is stripped so an agy
           session that spawned us cannot nest its own config into ours.
        """
        from okuro.bridge.child_env import without_provider_credentials

        env = {
            key: value
            for key, value in without_provider_credentials(os.environ).items()
            if not key.startswith(("GEMINI", "ANTIGRAVITY"))
        }
        env["HOME"] = str(self.home_dir)
        env["OKURO_HOME"] = str(_okuro_home())
        env["OKURO_PROVIDER"] = "antigravity"
        # Provider-declared defaults (Context Relay compaction point), the
        # same declaration the non-streaming executor applies.
        try:
            from okuro.bridge.config import get_provider
            for k, v in ((get_provider("antigravity") or {}).get("env_defaults") or {}).items():
                env.setdefault(k, v)
        except Exception:  # a config fault must never block a spawn
            pass
        env.update(self._extra_env)
        return env

    async def _read_stdout(self, proc: Any) -> None:
        """Forward stdout lines as token events.

        agy emits prose, so every non-blank line is real model output.
        We do not attempt to parse structure that is not there.

        THE LINE BREAKS TRAVEL WITH THE LINES. The browser joins a message's
        tokens as they come; stripped of their newlines, agy's lists and
        tables arrived as one run-on line ("| Item | Details ||---|---||")
        and its paragraphs ran together (measured on the chat panel,
        2026-11-05). So every printed line after a message's first carries
        the break that preceded it — one newline, or a paragraph break when
        blank lines came between. Blank lines themselves still emit nothing.
        """
        if proc.stdout is None:
            return
        try:
            async for raw_line in proc.stdout:
                line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                if not line.strip():
                    if self._breaks_owed is not None:
                        self._breaks_owed += 1
                    continue
                lead = "" if self._breaks_owed is None else (
                    "\n\n" if self._breaks_owed > 1 else "\n")
                self._breaks_owed = 1
                events = translate_antigravity_line(
                    lead + line,
                    seq=self._state.seq,
                    session_id=self.session_id,
                    ts=_iso_now(),
                    message_id=self._current_message_id or "asst-unknown",
                )
                for evt in events:
                    await self._emit(evt)
        except Exception:  # noqa: BLE001
            logger.exception(
                "agy-stream: stdout reader crashed session=%s", self.session_id
            )

    async def _read_stderr(self, proc: Any) -> None:
        if proc.stderr is None:
            return
        try:
            async for raw_line in proc.stderr:
                line = raw_line.decode("utf-8", errors="replace").rstrip("\n")
                if not line:
                    continue
                # Retained for the failure path only — never emitted live.
                self._stderr_tail.append(line)
                await self._append_transcript_raw(
                    {
                        "_envelope": "stderr",
                        "session_id": self.session_id,
                        "ts": _iso_now(),
                        "line": line,
                    }
                )
        except Exception:  # noqa: BLE001
            logger.exception(
                "agy-stream: stderr reader crashed session=%s", self.session_id
            )

    async def _wait_turn(self, proc: Any, readers: list[asyncio.Task]) -> bool:
        """Wait for the turn's agy to exit. True = it succeeded."""
        try:
            rc = await proc.wait()
        except Exception:  # noqa: BLE001
            rc = -1
        for task in readers:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(task, timeout=1.0)
        self._process = None
        if rc not in (0, -15):
            # A BARE rc IS NOT A DIAGNOSIS. Until 2026-09-20 this event said
            # only "agy turn exited rc=1" while agy had written the actual
            # verdict — "invalid model selection … is not recognized" — to a
            # stderr stream that went to the transcript and nowhere else.
            # Establishing that took a live session spawn; it should have
            # taken reading one event. The live stream still never carries
            # stderr (agy is noisy in non-TTY mode and would poison SSE);
            # only a FAILING turn attaches its bounded tail.
            await self._emit(
                turn_failed_event(
                    cli="agy",
                    rc=rc,
                    tail=self._stderr_tail.snapshot(),
                    tail_truncated=self._stderr_tail.truncated,
                    detail={
                        "model": self._resolved_model or self.model,
                        "model_validated": not self._model_probe_failed,
                        "source": "process_exit",
                    },
                )
            )
        return rc == 0

    async def _cleanup_readers(self) -> None:
        for task in list(self._readers):
            if task is asyncio.current_task():
                continue
            if not task.done():
                task.cancel()
        await asyncio.gather(*self._readers, return_exceptions=True)

    async def _emit(self, payload: dict) -> None:
        # Dropped before it costs a seq or reaches the transcript — the
        # SSE route replays the transcript, so a later filter would show
        # the duplicate again after a reconnect.
        if self._announce_filter(payload):
            return
        # NO SECRET VALUE IS PERSISTED OR BROADCAST (owner rule 2026-10-14):
        # transcript, queue, SSE bus and listeners all get the redacted event.
        # In place, so a caller holding this dict still sees its stamped seq.
        payload.update(redact_event(payload))
        # The registry's allocator WINS over a pre-stamped seq: the pure
        # translators pre-compute `seq + len(out)` for a fan-out, and those
        # numbers come from the private counter this exists to replace.
        if self._seq_allocator is not None:
            payload["seq"] = self._seq_allocator()
        elif "seq" not in payload:
            payload["seq"] = self._state.seq
        if "ts" not in payload:
            payload["ts"] = _iso_now()
        if "session_id" not in payload:
            payload["session_id"] = self.session_id
        # A USER MESSAGE IS NAMED BY THE SEQ IT GOT, not by this adapter's
        # private counter: a fresh adapter (reattach: /mcp reconnect, /model,
        # /tools) restarts that at 0, and its first echo was `user-0` again —
        # a second message under the first one's id (measured 2026-10-14).
        if payload.get("type") == "user_echo":
            payload["message_id"] = f"user-{payload['seq']}"
        self._state.seq = int(payload["seq"]) + 1
        self._state.last_event_at = payload["ts"]

        if payload.get("type") == "status":
            state = payload.get("state")
            if state in {"done", "cancelled", "error", "paused", "running"}:
                self._state.status = state
                if state in {"done", "cancelled", "error"} and not self._state.ended_at:
                    self._state.ended_at = payload["ts"]

        await self._append_transcript_raw(payload)
        await self._event_queue.put(payload)
        for cb in list(self._on_event_callbacks):
            try:
                cb(payload)
            except Exception:  # noqa: BLE001
                logger.exception("agy-stream: callback error session=%s", self.session_id)

    async def _append_transcript_raw(self, record: dict) -> None:
        record = redact_event(record)  # stderr tee lines too (okuro.keyring.redact)
        async with self._transcript_lock:
            try:
                line = json.dumps(record, default=str)
            except (TypeError, ValueError):
                line = json.dumps(
                    {
                        "_envelope": "unencodable",
                        "session_id": self.session_id,
                        "ts": _iso_now(),
                    }
                )
            with self.transcript_path.open("a", encoding="utf-8") as fp:
                fp.write(line + "\n")

    def set_seq_allocator(self, allocator: Any) -> None:
        """Take sequence numbers from ``allocator`` instead of the local counter.

        Installed by :class:`~okuro.bridge.streaming.registry.StreamRegistry`
        at create() time. The registry also stamps the approval gate's events
        from the same allocator, and BOTH write into this transcript — so a
        private counter here would hand out a seq the gate had already used
        and the SSE route's replay de-dupe would drop one of the two events.
        """
        self._seq_allocator = allocator

    def on_event(self, callback: Any) -> None:
        self._on_event_callbacks.append(callback)


def _iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
