### SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Extract and clean the input-side turns of a trace session; embed them for cross-session clustering.
# index: imports | _NOISE_PATTERNS | _INJECTED_BLOCKS | strip_injected | clean_turn_text | session_kind | iter_turns | iter_session_turns | embed_turns | turn_search
# AGENT_HEADER_END -->
"""The input side of a session: what the human (or parent agent) actually said.

``agent_events`` stores ``type='user'`` rows, but their ``text`` is not what
anyone typed. The harness staples on context the reader never wrote:
``<system-reminder>`` blocks, ``<ide_opened_file>`` notices, slash-command
expansions, the resume ``Caveat:`` preamble, and hook output. Measured over the
corpus: 457 rows carry a system-reminder, 1084 a slash-command block, 415 the
caveat. Feeding that to a detector produces hits on harness furniture; feeding
it to an embedder blurs every turn toward the same boilerplate centroid.

:func:`clean_turn_text` strips the furniture. Everything downstream reads the
cleaned text; the original stays untouched in ``agent_events``.

Two populations
---------------
About half of traced sessions are subagent runs, where the ``type='user'`` turn
is a parent agent's brief rather than a human message. Both are kept — a badly
briefed subagent is as real a problem as a frustrated human, and it is only
visible here. :func:`session_kind` labels which is which so :mod:`.detect` can
run the right detector family.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

# Embedding input cap. Long turns are dominated by pasted logs and file dumps;
# the discriminating signal sits at the top. The full text is never lost — this
# caps only what reaches the embedder.
EMBED_CHAR_CAP = 2000

# Turns shorter than this after cleaning carry no analyzable content ("ok",
# "yes", "continue"). They still count toward turn totals but are not embedded.
MIN_EMBED_CHARS = 24

# Harness-injected blocks, stripped before analysis. Ordered loosely by how
# often they fire so the common cases short-circuit first.
_NOISE_PATTERNS: tuple[re.Pattern, ...] = (
    re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<ide_opened_file>.*?</ide_opened_file>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<ide_selection>.*?</ide_selection>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<command-name>.*?</command-name>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<command-message>.*?</command-message>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<command-args>.*?</command-args>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<local-command-stdout>.*?</local-command-stdout>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<local-command-stderr>.*?</local-command-stderr>", re.DOTALL | re.IGNORECASE),
    # Session-resume preamble, runs to the end of its paragraph.
    re.compile(
        r"Caveat: The messages below were generated.*?(?:\n\s*\n|\Z)",
        re.DOTALL | re.IGNORECASE,
    ),
    # UserPromptSubmit hook output appended by okuro itself.
    re.compile(
        r"Okuro user profile for this turn:.*?(?:\n\s*\n|\Z)",
        re.DOTALL | re.IGNORECASE,
    ),
)


@dataclass(frozen=True)
class _InjectedBlock:
    """One provider- or okuro-injected context block on the user channel.

    ``open`` is anchored at a LINE START, so a block quoted inside prose
    ("strip the `<environment_context>` blocks") is never mistaken for the
    block itself. Measured 2026-11-24: every unclosed occurrence of these tags
    in the store is such a mention, never a real block.

    ``close`` is the end marker. An ``open`` with no ``close`` after it is a
    block the capture cut off (the ingesters cap a row at 200 000 chars). It
    is stripped to the end of the row and REPORTED as truncated, so a caller
    can record a capture defect instead of reading the fragment as something
    the user wrote.
    """

    kind: str
    open: re.Pattern
    close: re.Pattern


# Measured 2026-11-24 over every type='user' row in agent_events (rows / sessions):
#   codex AGENTS.md block          540 / 523   one row per session start
#   codex <environment_context>    653 rows    cwd, shell, date, sandbox policy
#   codex <recommended_plugins>     14 rows    plugin catalogue, precedes AGENTS.md
#   codex <turn_aborted>            42 rows    harness notice after an interrupt
#   claude <local-command-caveat> 1190 rows    wraps every local slash-command echo
#   okuro <okuro-view>             557 rows    the web UI's page context
#   okuro <okuro-guide>             54 rows    a guided tour's step state
#   <system-reminder> at line start            the paired form is a _NOISE_PATTERN;
#                                              listed here for the truncated form
_INJECTED_BLOCKS: tuple[_InjectedBlock, ...] = (
    _InjectedBlock(
        "codex_agents_md",
        re.compile(r"^[ \t]*# AGENTS\.md instructions\b[^\n]*\n\s*<INSTRUCTIONS>", re.M),
        re.compile(r"</INSTRUCTIONS>"),
    ),
    _InjectedBlock(
        "codex_environment_context",
        re.compile(r"^[ \t]*<environment_context>", re.M),
        re.compile(r"</environment_context>"),
    ),
    _InjectedBlock(
        "codex_recommended_plugins",
        re.compile(r"^[ \t]*<recommended_plugins>", re.M),
        re.compile(r"</recommended_plugins>"),
    ),
    _InjectedBlock(
        "codex_turn_aborted",
        re.compile(r"^[ \t]*<turn_aborted>", re.M),
        re.compile(r"</turn_aborted>"),
    ),
    _InjectedBlock(
        "claude_local_command_caveat",
        re.compile(r"^[ \t]*<local-command-caveat>", re.M),
        re.compile(r"</local-command-caveat>"),
    ),
    _InjectedBlock(
        "claude_system_reminder",
        re.compile(r"^[ \t]*<system-reminder>", re.M),
        re.compile(r"</system-reminder>"),
    ),
    _InjectedBlock(
        "okuro_view",
        re.compile(r"^[ \t]*<okuro-view\b[^>\n]*>", re.M),
        re.compile(r"</okuro-view>"),
    ),
    _InjectedBlock(
        "okuro_guide",
        re.compile(r"^[ \t]*<okuro-guide\b[^>\n]*>", re.M),
        re.compile(r"</okuro-guide>"),
    ),
)

# Whole-row injections with no end marker: the row IS the injection.
#
# claude-code skill expansion — "Base directory for this skill: <path>" and then
# the SKILL.md body (79 rows, every one at the row start). The user's own words,
# when any, are the trailing "ARGUMENTS: …" line Claude Code appends; that part
# is kept.
_SKILL_PREAMBLE_RE = re.compile(r"\A\s*Base directory for this skill:")
_SKILL_ARGS_RE = re.compile(r"\n\s*ARGUMENTS:\s*(.*)\Z", re.DOTALL)
# gemini-cli's continuation prompt after a tool loop (34 rows), and the
# antigravity skills-directory config record its protobuf decoder lets through
# as a user step (21 rows, "\x1a,/home/…/antigravity-cli/skills").
#
# claude-code image attachment: an image a tool read comes back as its own
# user row right after the tool result — "[Image: original 1920x1080,
# displayed at 1280x720. Multiply coordinates by 1.50 to map to original
# image.]" (499 rows in the newest 1,500 transcripts, 2026-11-28, one shape).
# Anchored on the whole row: "[Image #2] the chin is moved down" is the
# sender's own words about a pasted image and stays.
_WHOLE_ROW_INJECTIONS: tuple[tuple[str, re.Pattern], ...] = (
    ("gemini_continue", re.compile(r"\A\s*System: Please continue\.\s*\Z")),
    ("antigravity_skills_dir", re.compile(r"\A[\x00-\x1f][^\n]?/\S*/skills\s*\Z")),
    ("claude_image_attachment", re.compile(
        r"\A(?:\s*\[Image: original \d+x\d+, displayed at \d+x\d+\.[^\]\n]*\])+\s*\Z")),
)


@dataclass
class StrippedTurn:
    """What :func:`strip_injected` removed, and what is left."""

    text: str
    stripped: list[str] = field(default_factory=list)
    # Blocks whose end marker never arrived — a capture defect, not something
    # the sender wrote. See :class:`_InjectedBlock`.
    truncated: list[str] = field(default_factory=list)


def strip_injected(raw: str | None) -> StrippedTurn:
    """Strip harness-, provider- and okuro-injected context from one input row.

    ONE definition of "what the sender actually wrote", read by the detectors,
    the turn embedder and the distill facet reader alike. A provider block left
    in place reads, to every one of them, as the user saying it: measured on the
    tier-1 facets, codex sessions were summarised as "the user gave instructions
    but asked nothing" because their AGENTS.md block was the user turn.
    """
    out = StrippedTurn(text="")
    if not raw:
        return out
    text = raw
    # Anchored blocks FIRST. The legacy resume-caveat pattern runs to the end of
    # its paragraph and would eat a </local-command-caveat> it sits inside,
    # leaving an opener with no closer — measured: 905 rows misreported as
    # truncated when the order was reversed.
    for block in _INJECTED_BLOCKS:
        pos = 0
        while True:
            m = block.open.search(text, pos)
            if m is None:
                break
            end = block.close.search(text, m.end())
            if end is None:
                # Cut off by the capture: drop the fragment, report the defect.
                text = text[: m.start()]
                out.truncated.append(block.kind)
                break
            text = text[: m.start()] + " " + text[end.end():]
            out.stripped.append(block.kind)
            pos = m.start()

    for pattern in _NOISE_PATTERNS:
        text = pattern.sub(" ", text)

    if _SKILL_PREAMBLE_RE.match(text):
        args = _SKILL_ARGS_RE.search(text)
        text = args.group(1) if args else ""
        out.stripped.append("claude_skill_preamble")

    for kind, pattern in _WHOLE_ROW_INJECTIONS:
        if pattern.match(text):
            text = ""
            out.stripped.append(kind)
            break

    # Collapse the whitespace the substitutions leave behind.
    text = re.sub(r"\n{3,}", "\n\n", text)
    out.text = text.strip()
    return out


def clean_turn_text(raw: str | None) -> str:
    """Strip harness-injected context, leaving what the sender actually wrote."""
    return strip_injected(raw).text


def session_kind(native_session_id: str) -> str:
    """``'subagent'`` for spawned agent runs, ``'human-facing'`` otherwise.

    Claude Code names subagent transcripts ``agent-<hash>``; a top-level
    session carries a plain uuid. This is the only reliable in-band signal —
    the events themselves look identical.

    CLAUDE-CODE ONLY, and the id prefix is the whole rule. The transcript also
    carries ``isSidechain``; measured on the newest 400 transcripts
    2026-09-17, the two agree 395 times out of the 395 carrying the flag, so
    there is no second rule worth having.

    OTHER PROVIDERS: ``agent_sessions.session_kind`` (migration 161) carries
    the same vocabulary across every provider, filled at ingest from whatever
    marker that provider writes — codex's ``session_meta.originator``, which
    also yields a third value ``'imported'`` for a conversation Codex Desktop
    copied in from elsewhere. A codex id looks like a uuid whether a person or
    ``codex exec`` produced it, so this function would call all 278 of this
    host's ``codex exec`` runs human-facing. Read the column for anything
    that is not claude-code.
    """
    return "subagent" if str(native_session_id).startswith("agent-") else "human-facing"


# Machine-authored turn signatures. A ``type='user'`` event is NOT the same as
# "a human typed this": the harness posts orchestrator briefs, retry blockers,
# and inter-agent messages down the same channel. Measured on the live corpus,
# treating all of them as human produced garbage — "shouted: MECHANISM
# CARDINALITY HARD TEST" scored as user frustration when it was an agent's own
# emphatic brief, and role-assignment templates scored as corrections.
#
# Authorship has to be settled BEFORE detection, not compensated for inside
# each detector; otherwise every new detector re-inherits the same false
# positives.
_MACHINE_AUTHORED: tuple[re.Pattern, ...] = (
    # Inter-agent messages relayed through the user channel.
    re.compile(r"<teammate-message\b", re.IGNORECASE),
    re.compile(r"^\s*Another Claude session sent a message", re.IGNORECASE),
    # Antigravity's inter-agent message (a subagent's brief, a worker's reply to its parent), as the agy
    # transcript ingester puts it on the input channel (todo 3c7aeb44).
    re.compile(r"^\s*\[Message\] timestamp=\S+ sender=\S+"),
    re.compile(r"<task-notification\b", re.IGNORECASE),
    # Orchestrator role dispatch.
    re.compile(r"\*\*Your assigned role:\*\*", re.IGNORECASE),
    re.compile(r"^\s*##\s*Role Identity", re.IGNORECASE | re.MULTILINE),
    re.compile(r"\bcall\s+`roles_get\(", re.IGNORECASE),
    # Orchestrator retry / blocker injections.
    re.compile(r"^\s*#\s*⛔\s*BLOCKER", re.IGNORECASE | re.MULTILINE),
    re.compile(r"your previous turn produced NO okuro-brain artifact", re.IGNORECASE),
    re.compile(r"\bStream-B artifact\b", re.IGNORECASE),
    re.compile(r"^\s*##\s*(?:Subtask|Task) (?:brief|context)\b", re.IGNORECASE | re.MULTILINE),
    # Harness control markers, not prose.
    re.compile(r"^\s*\[Request interrupted by user", re.IGNORECASE),
    re.compile(r"^\s*\[The user (?:sent|has)\b", re.IGNORECASE),
    # okuro's own protocol preamble echoed into a turn. The file was deleted
    # 2026-09-13 and nothing emits this line any more, but five call sites did
    # for months and the transcripts they wrote are what this list classifies.
    # Dropping the pattern would silently reclassify those stored turns as
    # human prose.
    re.compile(r"read\s+~/\.okuro/TOOL-PROTOCOL\.md", re.IGNORECASE),
    # okuro's bootstrap packet, echoed back into an input turn.
    re.compile(r"^\s*#\s*Agent Context\s*—\s*Okuro", re.IGNORECASE | re.MULTILINE),
    re.compile(r"##\s*Bootstrap greeting", re.IGNORECASE),
    re.compile(r"\bOKURO 3\.0\b"),
    re.compile(r"\bis bootstrapped\b", re.IGNORECASE),
    re.compile(r"##\s*Behavioral Contract", re.IGNORECASE),
    # okuro's internal role prompts (WORKFORCE-REVIEWER, suggestion writers,
    # judges). Shape: a SHOUTED-SLUG H1 immediately followed by **Purpose:**.
    re.compile(r"^\s*#\s*[A-Z][A-Z0-9-]{4,}\s*\n+\s*\*\*Purpose:\*\*",
               re.MULTILINE),
    re.compile(r"\*\*Constraints:\*\*\s*Output must be", re.IGNORECASE),
    re.compile(r"^\s*##\s*AGENT_HEADER", re.IGNORECASE | re.MULTILINE),
)

# Session locations that are machine-driven by construction. The orchestrator
# runs agents with its own working directory; no human sits in those sessions,
# whatever their turns look like.
_MACHINE_PATH_RE = re.compile(r"/\.okuro/(?:orchestrator|workforce)\b")


def turn_author(text: str, native_session_id: str,
                project_path: str | None = None) -> str:
    """Classify who actually wrote an input-side turn.

    Returns ``'human'``, ``'orchestrator'`` (a brief, blocker, or relayed
    agent message), or ``'harness'`` (a control marker, not prose).

    Every subagent session's opening turn is by definition a brief, so those
    are ``orchestrator`` regardless of shape — that is the population
    :mod:`.detect` audits for brief quality, not for human friction.
    """
    if not text:
        return "harness"

    head = text[:400]
    if re.match(r"^\s*\[(?:Request interrupted|The user)", head, re.IGNORECASE):
        return "harness"

    # A call okuro's bridge started says so on its first line (okuro.bridge.machine_call).
    from okuro.bridge.machine_call import is_marked

    if is_marked(head):
        return "orchestrator"

    # Structural, and it outranks every textual signal: a subagent transcript
    # has no human in it at all. Whatever arrives on its input channel was
    # written by the parent that spawned it, however conversational it reads.
    if session_kind(native_session_id) == "subagent":
        return "orchestrator"

    # Same reasoning, by location: the orchestrator runs agents out of its own
    # working directory, so nothing originating there was typed by a human.
    if project_path and _MACHINE_PATH_RE.search(project_path):
        return "orchestrator"

    for pattern in _MACHINE_AUTHORED:
        if pattern.search(text):
            return "orchestrator"

    return "human"


def iter_turns(
    since_days: int | None = None,
    kind: str | None = None,
    session_ids: list[str] | None = None,
    min_chars: int = 1,
) -> list[dict]:
    """Return cleaned input-side turns across the trace store.

    Args:
        since_days: Only turns newer than this. None = all history.
        kind: ``'human-facing'`` or ``'subagent'``. None = both.
        session_ids: Restrict to these native session ids.
        min_chars: Drop turns shorter than this after cleaning.

    Returns:
        Dicts with ``event_uuid``, ``native_session_id``, ``session_kind``,
        ``ord``, ``turn_index``, ``ts``, ``text`` (cleaned), ``raw_len``.
    """
    from okuro.db import get_db

    db = get_db()

    where = ["e.type = 'user'", "e.text IS NOT NULL", "e.text != ''"]
    params: list = []

    if since_days is not None:
        where.append("e.timestamp >= date('now', ?)")
        params.append(f"-{int(since_days)} days")

    if kind == "subagent":
        where.append("e.session_id LIKE 'agent-%'")
    elif kind == "human-facing":
        where.append("e.session_id NOT LIKE 'agent-%'")

    if session_ids:
        placeholders = ",".join("?" * len(session_ids))
        where.append(f"e.session_id IN ({placeholders})")
        params.extend(session_ids)

    rows = db.fetchall(
        f"""
        SELECT e.uuid, e.session_id, e.ord, e.timestamp, e.text,
               a.project_path
        FROM agent_events e
        LEFT JOIN agent_sessions a ON a.session_id = e.session_id
        WHERE {' AND '.join(where)}
        ORDER BY e.session_id, e.ord
        """,
        tuple(params),
    )

    out: list[dict] = []
    turn_index: dict[str, int] = {}
    for r in rows:
        cleaned = clean_turn_text(r["text"])
        if len(cleaned) < min_chars:
            continue
        sid = r["session_id"]
        idx = turn_index.get(sid, 0)
        turn_index[sid] = idx + 1
        out.append(
            {
                "event_uuid": r["uuid"],
                "native_session_id": sid,
                "session_kind": session_kind(sid),
                "author": turn_author(cleaned, sid, r["project_path"]),
                "ord": r["ord"],
                "turn_index": idx,
                "ts": r["timestamp"],
                "text": cleaned,
                "raw_len": len(r["text"] or ""),
            }
        )
    return out


def authorship_report(since_days: int | None = None) -> dict:
    """Count input-side turns by author class and session kind.

    Exists because the split is not obvious and gets forgotten: a large share
    of ``type='user'`` rows were never written by a human, and any analysis
    that assumes otherwise reports agent boilerplate as user behaviour.
    """
    turns = iter_turns(since_days=since_days)
    counts: dict[str, dict[str, int]] = {}
    for t in turns:
        bucket = counts.setdefault(t["session_kind"], {})
        bucket[t["author"]] = bucket.get(t["author"], 0) + 1
    return {"total": len(turns), "by_session_kind": counts}


def iter_session_turns(native_session_id: str) -> list[dict]:
    """Cleaned input-side turns for one session, oldest first."""
    return iter_turns(session_ids=[native_session_id])


def embed_turns(since_days: int | None = None, batch_size: int = 64,
                limit: int | None = None) -> dict:
    """Embed input-side turns into ``vec_interaction_turns``.

    Idempotent: turns already present in the vec table are skipped, so this is
    safe to run on a schedule and safe to resume after an interrupt.

    Only turns at least :data:`MIN_EMBED_CHARS` long are embedded — shorter
    ones ("ok", "go ahead") cluster into noise without carrying a problem.

    Failed turns stay pending (retried next run), but the run ends partial —
    or skipped when nothing got through (okuro.system.job_status).
    """
    from okuro.db import get_db
    from okuro.system.job_status import JobSkipped, finish

    db = get_db()

    try:
        from okuro.embed.client import embed as embed_batch
        from okuro.embed.client import to_bytes
    except Exception as exc:  # pragma: no cover - embedding optional
        raise JobSkipped(f"embeddings unavailable: {exc}") from exc

    existing = {
        r["id"]
        for r in db.fetchall("SELECT id FROM vec_interaction_turns")
    }

    turns = [
        t
        for t in iter_turns(since_days=since_days, min_chars=MIN_EMBED_CHARS)
        if t["event_uuid"] not in existing
    ]
    if limit is not None:
        turns = turns[:limit]

    if not turns:
        return {"embedded": 0, "skipped": len(existing), "pending": 0}

    embedded = 0
    failed = 0
    first_error = ""
    for i in range(0, len(turns), batch_size):
        batch = turns[i : i + batch_size]
        texts = [t["text"][:EMBED_CHAR_CAP] for t in batch]
        try:
            vectors = embed_batch(texts)
        except Exception as exc:
            log.warning("embed_turns: batch %d failed (%s)", i // batch_size, exc)
            failed += len(batch)
            first_error = first_error or f"{type(exc).__name__}: {exc}"
            continue
        with db.write():
            for turn, vec in zip(batch, vectors):
                try:
                    db.execute(
                        "INSERT INTO vec_interaction_turns (id, embedding) VALUES (?, ?)",
                        (turn["event_uuid"], to_bytes(vec)),
                    )
                    embedded += 1
                except Exception as exc:
                    # A vector failure must never block the pipeline; the turn
                    # stays searchable via FTS on agent_events.
                    failed += 1
                    first_error = first_error or f"vector write: {exc}"

    finish(embedded, failed, "turn embeds", why=first_error[:200])
    return {
        "embedded": embedded,
        "failed": failed,
        "already_present": len(existing),
        "candidates": len(turns),
    }


def turn_search(query: str, kind: str | None = None, limit: int = 20) -> list[dict]:
    """Semantic search over embedded input-side turns.

    This is the capability the retired ``transcript_search`` promised but never
    had — it runs against the real corpus. Exposed as the ``turn_search`` MCP
    tool (okuro.trace.mcp_tools).
    """
    from okuro.db import get_db

    db = get_db()

    try:
        from okuro.embed.client import embed_query, to_bytes

        # A kind filter runs AFTER the vector search, so ask for more when one
        # is set — otherwise a query whose nearest turns are mostly subagent
        # prompts returns almost nothing for the owner's own turns.
        matches = db.vec_search(
            "vec_interaction_turns", to_bytes(embed_query(query)),
            limit=limit * (10 if kind else 4),
        )
    except Exception as exc:
        log.warning("turn_search: vector path unavailable (%s)", exc)
        return []

    if not matches:
        return []

    distances = {m["id"]: m["distance"] for m in matches}
    ids = list(distances)
    placeholders = ",".join("?" * len(ids))
    rows = db.fetchall(
        f"""
        SELECT e.uuid, e.session_id, e.ord, e.timestamp, e.text,
               a.project_path, a.provider
        FROM agent_events e
        LEFT JOIN agent_sessions a ON a.session_id = e.session_id
        WHERE e.uuid IN ({placeholders})
        """,
        tuple(ids),
    )

    out = []
    for r in rows:
        sid = r["session_id"]
        if kind and session_kind(sid) != kind:
            continue
        out.append(
            {
                "event_uuid": r["uuid"],
                "native_session_id": sid,
                "session_kind": session_kind(sid),
                "ts": r["timestamp"],
                "provider": r["provider"],
                "project_path": r["project_path"],
                "text": clean_turn_text(r["text"])[:600],
                "similarity": 1.0 - distances.get(r["uuid"], 1.0),
            }
        )
    out.sort(key=lambda r: r["similarity"], reverse=True)
    return out[:limit]
