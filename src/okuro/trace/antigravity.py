### SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Antigravity (agy) transcript ingester — reads per-conversation SQLite trajectory DBs into the raw-trace store.
# index: imports | PROVIDER | STEP_TYPES | _varint | _walk_fields | _extract_texts | _extract_timestamp | _conversation_dbs | transcript_path | transcript_rows | ingest_file | ingest_antigravity
# AGENT_HEADER_END -->
"""Antigravity transcript ingester — closes okuro's biggest trace blind spot.

Before this module, ``agent_sessions`` held 8663 claude-code, 541 codex and
167 gemini rows and **zero antigravity**, despite antigravity being the live
Google provider since 2026-07-18. Every agy session was invisible to
``trace_index``, ``trace_search``, ``session_trace`` and — once it landed — the
whole ``okuro.sense.interaction`` pipeline, whose findings were therefore
Claude/Codex-only.

Storage shape
-------------
Antigravity does not write JSONL. Each conversation is its own SQLite database
under ``~/.gemini/antigravity-cli/conversations/<uuid>.db`` (121 files at time
of writing). The interesting table is ``steps``::

    steps(idx, step_type, status, metadata, step_payload, step_format, …)

``step_payload`` is a **protobuf** blob with no schema shipped alongside it.

Reading protobuf without the schema
-----------------------------------
Protobuf's wire format is self-describing enough to walk blind: every field
carries a (field_number, wire_type) key, and wire-type 2 is length-delimited.
:func:`_walk_fields` decodes that structure; :func:`_extract_texts` recurses
into nested messages and keeps any length-delimited value that decodes as
mostly-printable UTF-8.

This is a *lossy* read by construction. It recovers the conversational content
— which is what the trace store and the interaction detectors need — and does
not attempt to reconstruct antigravity's full object model. If Google ships
the schema, this module should be replaced rather than extended.

The JSON transcript comes first (todo 3c7aeb44)
-----------------------------------------------
agy also writes ``brain/<conversation>/.system_generated/logs/transcript_full.jsonl`` (518 of 536 conversations on
2026-11-28, back to 2026-08-27): one JSON object per step, its ``step_index`` the same number as ``steps.idx``, typed
(USER_INPUT, PLANNER_RESPONSE, GENERIC, SYSTEM_MESSAGE, ...), a PLANNER_RESPONSE carrying ``content`` (the reply),
``thinking`` (reasoning, kept out) and ``tool_calls`` apart. :func:`transcript_rows` reads it, so an agy session gets
assistant replies with ``content_json`` the facet reader understands, tool calls with a ``tool_name``, reasoning
that never passes for prose, and no protobuf framing bytes in front of a user turn. The protobuf walk below stays as
the fallback for a conversation without that file. Rows keep the uuid ``<session>:<idx>``, so a re-read upserts the
protobuf-era rows instead of adding a second copy.

Step-type mapping is EMPIRICAL
------------------------------
The ``step_type`` integers below were derived by sampling 40 conversation DBs
and reading what each type actually carried. They are not documented anywhere
and could change with an agy release. :data:`STEP_TYPES` is therefore a
best-effort map, unknown types degrade to ``'progress'`` rather than being
dropped, and :func:`ingest_antigravity` reports how many events it could not
classify so the drift is visible rather than silent.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from pathlib import Path
from okuro.db.sentinels import armed_executemany

log = logging.getLogger(__name__)

PROVIDER = "antigravity"
TRANSCRIPT_ROOT = Path.home() / ".gemini" / "antigravity-cli" / "conversations"

# Empirically derived over 40 conversation DBs (2026-07-26). Maps agy's
# step_type to the trace store's event `type` vocabulary.
#
#   14, 23  carry the prompt / bootstrap packet entering the model
#   15      model reasoning and prose output
#    5      generated code / document content authored by the model
#    8,9,21,38,51,101  tool traffic (file read, dir list, command, MCP call,
#                      resource list, task result)
#   17,90,98,132,138   harness-side: model-output errors, ephemeral reminders,
#                      permission grants, question prompts — the agy analogue
#                      of a system turn. 17 and 33 were found by the unknown-
#                      type report on the first live run, which is what that
#                      report exists for.
STEP_TYPES: dict[int, str] = {
    14: "user",
    23: "user",
    15: "assistant",
    5: "assistant",
    33: "assistant",
    8: "tool_result",
    9: "tool_result",
    21: "tool_result",
    38: "tool_result",
    51: "tool_result",
    101: "tool_result",
    17: "system",
    90: "system",
    98: "system",
    132: "system",
    138: "system",
}

# A stored text body is capped like the sibling ingesters cap theirs.
_TEXT_CAP = 200_000
# Text shorter than this is an id, an enum label or a fragment — not content.
_MIN_TEXT = 24
# Guard against a pathological blob recursing forever.
_MAX_DEPTH = 8
_PRINTABLE_RATIO = 0.95


def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    """Decode a protobuf base-128 varint. Returns (value, new_pos)."""
    result = shift = 0
    while True:
        if pos >= len(buf):
            raise IndexError("truncated varint")
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7
        if shift > 63:
            raise ValueError("varint too long")


def _walk_fields(buf: bytes):
    """Yield ``(field_no, wire_type, value)`` for one protobuf message.

    Stops silently at the first malformed byte: these blobs are read without a
    schema, so a partial read is the expected outcome for anything this module
    does not understand, not an error worth raising.
    """
    pos, end = 0, len(buf)
    while pos < end:
        try:
            key, pos = _varint(buf, pos)
        except (IndexError, ValueError):
            return
        field_no, wire = key >> 3, key & 7
        try:
            if wire == 0:
                value, pos = _varint(buf, pos)
                yield field_no, wire, value
            elif wire == 2:
                length, pos = _varint(buf, pos)
                if pos + length > end:
                    return
                yield field_no, wire, buf[pos : pos + length]
                pos += length
            elif wire == 5:
                yield field_no, wire, buf[pos : pos + 4]
                pos += 4
            elif wire == 1:
                yield field_no, wire, buf[pos : pos + 8]
                pos += 8
            else:
                return
        except (IndexError, ValueError):
            return


def _looks_like_text(raw: bytes) -> str | None:
    """Return the decoded string if it reads as human/machine text."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if len(text) < _MIN_TEXT:
        return None
    printable = sum(1 for c in text if c.isprintable() or c in "\n\t\r")
    if printable / len(text) < _PRINTABLE_RATIO:
        return None
    return text


def _extract_texts(buf: bytes, depth: int = 0) -> list[str]:
    """Recover every text-bearing field, recursing into nested messages."""
    found: list[str] = []
    for _, wire, value in _walk_fields(buf):
        if wire != 2 or not isinstance(value, bytes):
            continue
        text = _looks_like_text(value)
        if text is not None:
            found.append(text)
            continue
        if depth < _MAX_DEPTH:
            found.extend(_extract_texts(value, depth + 1))
    return found


def _extract_timestamp(buf: bytes) -> str | None:
    """Recover the first plausible protobuf Timestamp as ISO8601.

    A Timestamp is ``{1: seconds, 2: nanos}``. Scanning for that shape is
    ambiguous in principle; it is disambiguated by requiring the seconds value
    to land in a sane calendar range rather than by trusting the field number.
    """
    from datetime import datetime, timezone

    def scan(b: bytes, depth: int = 0) -> int | None:
        for field_no, wire, value in _walk_fields(b):
            if wire == 0 and field_no == 1 and 1_500_000_000 < value < 2_500_000_000:
                return value
            if wire == 2 and isinstance(value, bytes) and depth < _MAX_DEPTH:
                got = scan(value, depth + 1)
                if got:
                    return got
        return None

    seconds = scan(buf)
    if not seconds:
        return None
    return (
        datetime.fromtimestamp(seconds, tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


# The block on its own line: the preamble sentence before it names the tag too ("The following is a
# <SYSTEM_MESSAGE> not actually sent by the user").
_SYSTEM_WRAPPED = re.compile(r"(?:\A|\n)<SYSTEM_MESSAGE>\n(?P<inner>.*?)\n?</SYSTEM_MESSAGE>", re.S)
# What the person typed; agy appends metadata blocks (<ADDITIONAL_METADATA>, <USER_SETTINGS_CHANGE>) after it.
_USER_WRAPPED = re.compile(r"<USER_REQUEST>\n?(?P<inner>.*?)\n?</USER_REQUEST>", re.S)


def transcript_path(db_path: Path) -> Path:
    """The conversation's JSON transcript, next to agy's brain dir for it (it may not exist)."""
    return db_path.parent.parent / "brain" / db_path.stem / ".system_generated" / "logs" / "transcript_full.jsonl"


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _tool_row_parts(call: dict) -> tuple[str, str]:
    """(tool_name, text) of one PLANNER_RESPONSE tool call; an MCP call is named mcp__<server>__<tool>, the
    envelope okuro.trace.toolnames strips for every provider."""
    name = str(call.get("name") or "")
    args = call.get("args") if isinstance(call.get("args"), dict) else {}
    if name == "call_mcp_tool" and args.get("ToolName"):
        name = f"mcp__{args.get('ServerName') or 'mcp'}__{args['ToolName']}"
    return name, json.dumps(args, ensure_ascii=False)[:_TEXT_CAP]


def transcript_rows(session_id: str, path: Path) -> list[tuple] | None:
    """agent_events rows from agy's JSON transcript, or None when there is none to read.

    One row per step at uuid ``<session>:<idx>`` (ord = idx): USER_INPUT -> user (its <USER_REQUEST> wrapper
    dropped); a SYSTEM message carrying "[Message] ... sender=... content=..." -> user, since it is the input an
    agent receives from another (a subagent's brief, a worker's reply to its parent); any other system, ephemeral,
    checkpoint or error step -> system; GENERIC -> tool_result; PLANNER_RESPONSE -> its reply as an assistant row
    with a text content block, else its first tool call, else a progress row (a thinking-only step: reasoning is
    never stored as text). A response's further tool calls follow at ``<session>:<idx>:<n>``.
    """
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    rows: list[tuple] = []
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        idx = _int(d.get("step_index"))
        if idx is None:
            continue
        kind = d.get("type")
        content = d.get("content") if isinstance(d.get("content"), str) else ""
        ts = d.get("created_at")
        uid = f"{session_id}:{idx}"

        def row(etype, text="", content_json=None, tool=None, model=None, t_in=None, t_out=None, uuid=uid):
            role = etype if etype in ("user", "assistant", "system") else ("user" if etype == "tool_result" else None)
            return (uuid, session_id, None, idx, etype, role, ts, model, text[:_TEXT_CAP],
                    json.dumps(content_json, ensure_ascii=False) if content_json is not None else None,
                    tool, t_in, t_out)

        if kind == "USER_INPUT":
            m = _USER_WRAPPED.search(content)
            rows.append(row("user", m.group("inner") if m else content))
        elif kind == "PLANNER_RESPONSE":
            calls = [c for c in d.get("tool_calls") or [] if isinstance(c, dict)]
            model, t_in, t_out = d.get("model"), _int(d.get("input_tokens")), _int(d.get("output_tokens"))
            if content.strip():
                rows.append(row("assistant", content, {"role": "assistant",
                                                       "content": [{"type": "text", "text": content}]},
                                model=model, t_in=t_in, t_out=t_out))
                rest = calls
            elif calls:
                name, text = _tool_row_parts(calls[0])
                rows.append(row("assistant", text, {"tool_call": calls[0]}, tool=name, model=model,
                                t_in=t_in, t_out=t_out))
                rest = calls[1:]
            else:
                rows.append(row("progress", "[reasoning]", model=model, t_in=t_in, t_out=t_out))
                rest = []
            for n, call in enumerate(rest, 1):
                name, text = _tool_row_parts(call)
                rows.append(row("assistant", text, {"tool_call": call}, tool=name, model=model,
                                uuid=f"{uid}:{n}"))
        elif kind == "GENERIC":
            rows.append(row("tool_result", content))
        else:
            m = _SYSTEM_WRAPPED.search(content)
            inner = m.group("inner") if m else content
            rows.append(row("user" if inner.startswith("[Message] ") else "system", inner))
    return rows or None


def _conversation_dbs(root: Path | None = None) -> list[Path]:
    """Conversation DBs, excluding sqlite -wal/-shm sidecars."""
    base = root or TRANSCRIPT_ROOT
    if not base.exists():
        return []
    return sorted(p for p in base.glob("*.db") if p.is_file())


def ingest_file(db_path: Path, *, force: bool = False) -> dict:
    """Ingest one conversation DB into the trace store. Idempotent on mtime.

    THE WRITER LOCK IS TAKEN ONCE, AROUND THE THREE WRITES AT THE END, AND
    NOWHERE ELSE. Everything above it — the mtime check, opening the source
    DB, and decoding every protobuf step — runs unlocked, because none of it
    writes. This is the shape the three sibling ingesters have had since the
    store shipped; antigravity was the one that read its source *inside* the
    caller's transaction, so a walk held the lock across 143 MB of protobuf
    decoding that never needed it.

    The mtime row is read BY COLUMN NAME. ``SQLiteDB._make_conn`` installs
    ``_dict_factory`` on every connection, so ``fetchone()`` returns a dict
    and a positional ``[0]`` raises ``KeyError(0)`` — whose ``str()`` is the
    bare ``"0"`` that this module logged 1,700 times an hour for seven weeks.
    The three sibling ingesters all use ``.get("source_mtime")``; this one
    did not.
    """
    from okuro.db import get_db

    db = get_db()
    session_id = db_path.stem
    try:
        mtime = db_path.stat().st_mtime
    except OSError:
        return {"session_id": session_id, "skipped": "stat failed"}
    transcript = transcript_path(db_path)
    try:
        mtime = max(mtime, transcript.stat().st_mtime)
    except OSError:
        transcript = None

    if not force:
        # A read, so it takes no writer lock. The old walk held one for the
        # whole pass, which meant an all-unchanged daemon run — the common
        # case, every 10 minutes — blocked every other writer while doing
        # nothing but 265 SELECTs.
        existing = db.fetchone(
            "SELECT source_mtime FROM agent_session_sources WHERE source_path = ?",
            (str(db_path),),
        )
        recorded = existing.get("source_mtime") if existing else None
        if recorded is not None and abs(recorded - mtime) < 1e-6:
            return {"session_id": session_id, "skipped": "unchanged"}

    rows: list[tuple] = []
    unknown_types: set[int] = set()
    first_ts = last_ts = None
    counts = {"user": 0, "assistant": 0}

    from_transcript = transcript_rows(session_id, transcript) if transcript is not None else None
    if from_transcript:
        rows = from_transcript
        stamps = [r[6] for r in rows if r[6]]
        first_ts, last_ts = (min(stamps), max(stamps)) if stamps else (None, None)
        for r in rows:
            if r[4] in counts:
                counts[r[4]] += 1
        return _write(db, db_path, session_id, mtime, rows, first_ts, last_ts, counts, unknown_types,
                      source="transcript")

    try:
        src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        return {"session_id": session_id, "skipped": f"open failed: {exc}"}

    try:
        steps = src.execute(
            "SELECT idx, step_type, step_payload FROM steps "
            "WHERE step_payload IS NOT NULL ORDER BY idx"
        ).fetchall()
    except sqlite3.Error as exc:
        src.close()
        return {"session_id": session_id, "skipped": f"no steps table: {exc}"}

    for idx, step_type, payload in steps:
        etype = STEP_TYPES.get(step_type)
        if etype is None:
            unknown_types.add(step_type)
            etype = "progress"

        texts = _extract_texts(payload or b"")
        # Longest wins: shorter siblings are ids and enum labels, and a step
        # carries at most one piece of real content.
        text = max(texts, key=len) if texts else ""
        ts = _extract_timestamp(payload or b"")

        if ts:
            first_ts = first_ts or ts
            last_ts = ts
        if etype in counts:
            counts[etype] += 1

        rows.append((
            f"{session_id}:{idx}",      # uuid — deterministic, so re-ingest upserts
            session_id, None, idx, etype,
            etype if etype in ("user", "assistant", "system") else None,
            ts, None, text, None, None, None, None,
        ))
    src.close()

    if not rows:
        return {"session_id": session_id, "skipped": "no steps"}
    return _write(db, db_path, session_id, mtime, rows, first_ts, last_ts, counts, unknown_types, source="protobuf")


def _write(db, db_path: Path, session_id: str, mtime: float, rows: list[tuple], first_ts, last_ts, counts: dict,
           unknown_types: set[int], *, source: str) -> dict:
    """The three writes of one conversation, in one transaction (see below)."""
    # ONE transaction per source file, opened only now that the decode is
    # done. The three statements below stay atomic together, and that
    # grouping is the safety property the walk relies on: the
    # agent_session_sources row is the commit marker, so a file is either
    # fully ingested AND recorded, or neither. A run interrupted mid-walk
    # therefore leaves no half-written file — only files not yet reached,
    # which the next pass picks up exactly as it would a new one.
    with db.write() as conn:
        conn.execute(
            """
        INSERT INTO agent_sessions
            (session_id, provider, project_path, git_branch, first_ts, last_ts,
             message_count, user_count, assistant_count, tokens_in, tokens_out,
             model, source_path, source_mtime, indexed_at)
        VALUES (?, ?, NULL, NULL, ?, ?, ?, ?, ?, 0, 0, NULL, ?, ?, datetime('now'))
        ON CONFLICT(session_id) DO UPDATE SET
            first_ts        = excluded.first_ts,
            last_ts         = excluded.last_ts,
            message_count   = excluded.message_count,
            user_count      = excluded.user_count,
            assistant_count = excluded.assistant_count,
            source_mtime    = excluded.source_mtime,
            indexed_at      = datetime('now')
        """,
            (session_id, PROVIDER, first_ts, last_ts, len(rows),
             counts["user"], counts["assistant"], str(db_path), mtime),
        )
        armed_executemany(
            conn,
            """
        INSERT INTO agent_events
            (uuid, session_id, parent_uuid, ord, type, role, timestamp, model,
             text, content_json, tool_name, tokens_in, tokens_out)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(uuid) DO UPDATE SET
            type = excluded.type, role = excluded.role,
            timestamp = excluded.timestamp, text = excluded.text,
            model = excluded.model, content_json = excluded.content_json,
            tool_name = excluded.tool_name, tokens_in = excluded.tokens_in,
            tokens_out = excluded.tokens_out
        """,
            rows,
        )
        conn.execute(
            """
        INSERT INTO agent_session_sources (source_path, session_id, source_mtime, indexed_at)
        VALUES (?, ?, ?, datetime('now'))
        ON CONFLICT(source_path) DO UPDATE SET
            source_mtime = excluded.source_mtime, indexed_at = datetime('now')
        """,
            (str(db_path), session_id, mtime),
        )

    return {
        "session_id": session_id,
        "events": len(rows),
        "source": source,
        "unknown_step_types": sorted(unknown_types),
    }


def ingest_antigravity(root: Path | None = None, *, force: bool = False) -> dict:
    """Walk every conversation DB and ingest it. Safe to run repeatedly.

    ``unknown_step_types`` is surfaced deliberately: the step-type map is
    empirical, so an agy release that adds or renumbers types must show up as
    a reported number rather than as quietly mistyped events.

    ``force`` re-reads a conversation whose mtime the store already holds —
    the ingester contract every sibling implements, and the only way a
    conversation that was captured mid-flight ever gets its later turns.

    ``errors`` is counted SEPARATELY from ``skipped``, and that separation is
    the point. Both used to land in ``skipped``, so a walk that crashed on
    every one of 265 files returned the same summary as a walk where every
    file was already up to date. The daemon task (``okuro.trace:ingest_task``)
    turns ``errors`` into a partial/skipped run record — a run that fails
    totally must not be able to look healthy.
    """
    files = _conversation_dbs(root)
    if not files:
        return {
            "provider": PROVIDER, "files": 0, "sessions": 0, "events": 0,
            "skipped": 0, "errors": 0, "unknown_step_types": [],
        }

    sessions = events = skipped = errors = 0
    unknown: set[int] = set()

    # NO TRANSACTION HERE. Each file opens and commits its own, inside
    # ingest_file. The walk used to run entirely inside one `db.write()`,
    # which made the writer-lock hold scale with the size of the corpus
    # rather than with the size of a file — and held it across the protobuf
    # decode of every source DB, which needs no lock at all.
    for path in files:
        try:
            result = ingest_file(path, force=force)
        except Exception:                   # one bad DB must not stop the walk
            # log.exception, not warning("%s", exc): a bare %s on a
            # KeyError prints its key and nothing else, which is how this
            # walk reported "failed (0)" for seven weeks without naming
            # the line that raised. The three sibling ingesters already
            # log the traceback here.
            log.exception("antigravity: ingest failed for %s", path)
            errors += 1
            continue
        if result.get("skipped"):
            skipped += 1
            continue
        sessions += 1
        events += result.get("events", 0)
        unknown.update(result.get("unknown_step_types") or [])

    return {
        "provider": PROVIDER,
        "files": len(files),
        "sessions": sessions,
        "events": events,
        "skipped": skipped,
        "errors": errors,
        "unknown_step_types": sorted(unknown),
    }
