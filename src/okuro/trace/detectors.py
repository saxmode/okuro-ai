# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The two Stop-time detectors (profile compliance, codebase-intel bypass) run at trace ingest over every provider's stored replies, written to the shared violations log with hook dedup.
# index: imports | constants | neutral events (claude, codex, antigravity, generic) | turns | evaluate_session | LogIndex | records | run | scan | equivalence | readonly_db | main
# AGENT_HEADER_END -->
"""Profile-compliance and codebase-intel detectors, at trace ingest.

WHY. Both detectors ran only as Claude Code Stop hooks, so a Codex or
Antigravity reply was never scored and the "Violations you have repeated"
block described one provider. ``okuro.trace`` already stores every provider's
transcript every 10 minutes; running the same detectors over what it stored
makes detection provider-agnostic without a hook in any provider. Both
detectors are LOG mode — they record, they never refuse — so a detector that
runs after the turn loses nothing a Stop hook had.

THE SAME LOGIC, NOT A NEW ONE.
  * profile compliance — ``_profile_compliance.detect_profile_violations``, a
    transcription of the hook body pinned to it by a parity test.
  * codebase-intel — ``_codebase_intel.detect_codebase_intel_bypass``, the
    provider-neutral core the Claude hook itself calls.
This module only turns each provider's stored events into the neutral event
stream those cores read, and picks the reply a Stop hook would have scored.

THE UNIT IS A TURN, AS THE HOOK SEES IT. A turn ends at the next input event
(``type='user'``). Its reply is the LAST assistant record carrying reply text
in that span — the record the hook reads as ``last_text``. A turn is scored
once it is SETTLED: another input event follows it, or the session has been
quiet for ``SETTLE_SECONDS``. An unsettled tail is held in ``pending`` and
re-read on the next run, because a long turn's interim text ("now checking X")
is not its reply.

ONE STORE, NO DOUBLE COUNT. Records go to ``profile-violations.jsonl`` — the
log ``build_recent_failure_modes_block`` reads — with ``source: "ingest"`` and
the trace provider name. Dedup, in order:
  1. an ``event_uuid`` already logged by ingest is never logged again;
  2. a claude-code turn the retired profile Stop hook could have logged — one
     no later than that session's LAST hook row — gets no turn record from
     ingest; every later turn does (see :func:`records_for`). The hook was
     retired 2026-11-24, so from then on ingest scores every Claude session;
  3. a codebase-intel finding the codebase-intel hook already logged (same
     violation string, within the match window) is not logged again. A
     finding the hook missed, on a turn the hook counted, goes in a
     ``detector`` record, which the reader does not count as a turn.

POPULATION. Non-work sessions (``nonwork.classify``) are skipped, and so are
``subagent`` and ``imported`` sessions: the Claude Stop hook fires for main
sessions only (0 of 17,961 hook rows name a subagent transcript, measured
2026-11-24), and a subagent's final message is addressed to its coordinator,
not to the user whose profile these rules come from.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

logger = logging.getLogger(__name__)

#: The ``source`` value every ingest-written record carries.
SOURCE = "ingest"

#: Replies older than this are never written: the failure-modes block reads a
#: 7-day window, so an older record changes nothing an agent sees and would
#: only flood the log on a first run.
LOOKBACK_SECONDS = 7 * 24 * 3600

#: A tail turn with no input after it counts as finished after this much quiet.
SETTLE_SECONDS = 30 * 60

#: A hook record matches an ingest turn when its time falls in
#: [reply ts - BEFORE, reply ts + AFTER]. The hook floors to seconds and fires
#: at Stop, after the reply record was written.
MATCH_BEFORE_SECONDS = 120
MATCH_AFTER_SECONDS = 900

#: Wall-clock budget for one daemon run. The watermark only advances past
#: sessions actually read, so a run that stops early resumes where it stopped.
RUN_BUDGET_SECONDS = 120.0

STATE_FILENAME = "trace-detectors-state.json"

#: Session kinds outside the population (see module docstring).
EXCLUDED_SESSION_KINDS = frozenset({"subagent", "imported"})

#: Provider tool names that mean "run a shell command", mapped onto a name the
#: codebase-intel core already treats as a shell (its _SHELL_TOOL_NAMES).
_SHELL_ALIASES = {
    "exec_command": "shell",
    "shell_command": "shell",
    "shell": "shell",
    "local_shell": "shell",
}


# ── small helpers ─────────────────────────────────────────────────────────────


def _epoch(ts: Any) -> float | None:
    """ISO-8601 (``Z``, ms or not) -> epoch seconds; None when unparseable."""
    if not isinstance(ts, str) or not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _log_ts(epoch: float) -> str:
    """The violations log's timestamp format (the reader strptime's exactly this)."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def _sql_dt(epoch: float) -> str:
    """``agent_sessions.indexed_at`` format: SQLite ``datetime('now')``, UTC."""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(epoch))


def _canon(name: str | None, *, canonical: bool) -> str:
    """The neutral tool name. ``canonical=False`` keeps the stored spelling —
    the Claude hook's normalizer passed ``mcp__okuro__cortex_scope`` through
    unchanged until 2026-11-28 (it now canonicalises too), and the
    equivalence measurement reproduces that for hook-log rows written before."""
    raw = name or ""
    if not canonical:
        return raw
    from okuro.trace.toolnames import normalise

    norm = normalise(raw) or ""
    return _SHELL_ALIASES.get(norm, norm)


def _json(blob: Any) -> Any:
    if not isinstance(blob, str) or not blob:
        return None
    try:
        return json.loads(blob)
    except (ValueError, TypeError):
        return None


def _has_control_chars(text: str) -> bool:
    return any(ord(c) < 32 and c not in "\n\t\r" for c in text)


# ── neutral events, one adapter per stored shape ─────────────────────────────
#
# Event: {"kind": "user"|"text"|"tool", "boundary": bool, "uuid", "ts"}
#   user  — boundary=True for an input event (a turn edge), False for a tool
#           result. The codebase-intel core treats both as "user" exactly as
#           normalize_claude_transcript does (a tool_result is a user record
#           in a Claude transcript), which is what makes its "current turn"
#           the reply's final segment in both places.
#   text  — assistant prose block; the record's LAST text event carries
#           "reply": the record-level text the profile hook would score.
#   tool  — {"name", "input_text"}.


def _boundary(row: dict) -> dict:
    """An input row. Whether it ENDS a turn is decided in :func:`turns`, from
    what came before it."""
    return {"kind": "user", "boundary": True, "uuid": row.get("uuid"),
            "ts": _epoch(row.get("timestamp")), "head": (row.get("text") or "")[:160]}


def _tool_result(row: dict) -> dict:
    return {"kind": "user", "boundary": False, "uuid": row.get("uuid"),
            "ts": _epoch(row.get("timestamp"))}


def _texts(row: dict, blocks: list[str], reply: str | None) -> list[dict]:
    """Text events for one record; the last carries the record's reply text."""
    out = [{"kind": "text", "text": b, "uuid": row.get("uuid"),
            "ts": _epoch(row.get("timestamp"))} for b in blocks]
    if out and reply and reply.strip():
        out[-1]["reply"] = reply
    return out


def claude_events(rows: Iterable[dict], *, canonical: bool = True) -> list[dict]:
    """claude-code: ``content_json`` is the API message; blocks are read in
    order, as the hook and ``normalize_claude_transcript`` read the JSONL."""
    events: list[dict] = []
    for row in rows:
        etype = row.get("type")
        if etype == "user":
            events.append(_boundary(row))
            continue
        if etype == "tool_result":
            events.append(_tool_result(row))
            continue
        if etype != "assistant":
            continue
        msg = _json(row.get("content_json"))
        content = msg.get("content") if isinstance(msg, dict) else None
        if isinstance(content, str):
            if content.strip():
                events.extend(_texts(row, [content], content))
            continue
        if not isinstance(content, list):
            continue
        parts: list[str] = []
        record: list[dict] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text":
                txt = block.get("text", "")
                if isinstance(txt, str):
                    parts.append(txt)
                if isinstance(txt, str) and txt.strip():
                    record.append({"kind": "text", "text": txt,
                                   "uuid": row.get("uuid"),
                                   "ts": _epoch(row.get("timestamp"))})
            elif btype == "tool_use":
                record.append({
                    "kind": "tool",
                    "name": _canon(block.get("name", ""), canonical=canonical),
                    "input_text": json.dumps(block.get("input", {}), ensure_ascii=False),
                    "uuid": row.get("uuid"), "ts": _epoch(row.get("timestamp")),
                })
        # The hook's last_text for this record: text parts joined by "\n".
        joined = "\n".join(p for p in parts if p)
        if joined.strip():
            last_text = [e for e in record if e["kind"] == "text"]
            if last_text:
                last_text[-1]["reply"] = joined
        events.extend(record)
    return events


_TOOLS_CALL_RE = re.compile(r"\btools\.([A-Za-z_][\w\-]*)\s*\(")
_CMD_ARG_RE = re.compile(
    r"""["']?(?:cmd|command)["']?\s*:\s*"""
    r"""(\[[^\]]*\]|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|`[^`]*`)"""
)


def _codex_exec_tools(code: str, row: dict, *, canonical: bool) -> list[dict]:
    """codex ``exec``: one JavaScript cell that calls ``tools.<name>(...)``.

    Each call becomes one tool event. A shell call's input is its ``cmd`` /
    ``command`` argument only — the cell around it routinely holds
    ``ALL_TOOLS.find(...)``, and the core's shell-search pattern would read
    that ``find`` as a search.
    """
    out: list[dict] = []
    matches = list(_TOOLS_CALL_RE.finditer(code))
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(code)
        arg = code[m.end():end]
        name = _canon(m.group(1), canonical=canonical)
        if name == "shell" or m.group(1) in _SHELL_ALIASES:
            got = _CMD_ARG_RE.search(arg)
            arg = got.group(1) if got else arg.split("\n", 1)[0]
        out.append({"kind": "tool", "name": name, "input_text": arg[:4000],
                    "uuid": row.get("uuid"), "ts": _epoch(row.get("timestamp"))})
    return out


def codex_events(rows: Iterable[dict], *, canonical: bool = True) -> list[dict]:
    """codex: a reply is a ``message`` payload; ``reasoning`` is thinking."""
    events: list[dict] = []
    for row in rows:
        etype = row.get("type")
        if etype == "user":
            events.append(_boundary(row))
            continue
        if etype == "tool_result":
            events.append(_tool_result(row))
            continue
        if etype != "assistant":
            continue
        text = row.get("text") or ""
        tool = row.get("tool_name")
        if tool:
            body = text.split("] ", 1)[1] if text.startswith("[tool_use ") and "] " in text else text
            if tool in ("exec", "js"):
                events.extend(_codex_exec_tools(body, row, canonical=canonical))
            else:
                events.append({"kind": "tool", "name": _canon(tool, canonical=canonical),
                               "input_text": body[:4000], "uuid": row.get("uuid"),
                               "ts": _epoch(row.get("timestamp"))})
            continue
        raw = _json(row.get("content_json"))
        payload = raw.get("payload") if isinstance(raw, dict) else None
        ptype = payload.get("type") if isinstance(payload, dict) else None
        if ptype != "message":
            continue  # reasoning — never a reply
        if text.strip():
            events.extend(_texts(row, [text], text))
    return events


def antigravity_events(rows: Iterable[dict], *, canonical: bool = True) -> list[dict]:
    """antigravity: rows read from agy's JSON transcript name their tool call (``tool_name``) and keep the reply
    apart from the reasoning. Rows from the protobuf fallback hold the longest decoded string per step:

    A JSON object is a tool call (``ToolName`` = an MCP call, ``CommandLine``
    = a shell command, other shapes = a native tool's arguments). A string with
    control characters is protobuf residue, not text. The rest is prose — the
    LOSSY part: agy's reasoning and its reply share a step type, so the reply
    is the last prose step of a turn, which is what a reader of the turn saw
    last.
    """
    events: list[dict] = []
    for row in rows:
        etype = row.get("type")
        if etype == "user":
            events.append(_boundary(row))
            continue
        if etype == "tool_result":
            events.append(_tool_result(row))
            continue
        if etype != "assistant":
            continue
        text = row.get("text") or ""
        stripped = text.strip()
        if row.get("tool_name"):
            # The JSON-transcript ingest (todo 3c7aeb44): the call is named; its text is the arguments.
            obj = _json(stripped)
            args = obj if isinstance(obj, dict) else {}
            if "CommandLine" in args:
                name, arg = "shell", str(args.get("CommandLine") or "")
            else:
                name = _canon(str(row["tool_name"]), canonical=canonical)
                arg = json.dumps(args.get("Arguments", args), ensure_ascii=False) if args else stripped
            events.append({"kind": "tool", "name": name, "input_text": arg[:4000],
                           "uuid": row.get("uuid"), "ts": _epoch(row.get("timestamp"))})
            continue
        if not stripped:
            continue
        if stripped.startswith("{"):
            obj = _json(stripped)
            if isinstance(obj, dict):
                if obj.get("ToolName"):
                    name = _canon(str(obj["ToolName"]), canonical=canonical)
                    arg = json.dumps(obj.get("Arguments", {}), ensure_ascii=False)
                elif "CommandLine" in obj:
                    name, arg = "shell", str(obj.get("CommandLine") or "")
                else:
                    name, arg = "", stripped
                events.append({"kind": "tool", "name": name, "input_text": arg[:4000],
                               "uuid": row.get("uuid"), "ts": _epoch(row.get("timestamp"))})
                continue
        if _has_control_chars(text):
            continue
        events.extend(_texts(row, [text], text))
    return events


def generic_events(rows: Iterable[dict], *, canonical: bool = True) -> list[dict]:
    """Any other provider (gemini's frozen archive, a future cursor ingester):
    an assistant row with ``tool_name`` is a tool call, without one a reply."""
    events: list[dict] = []
    for row in rows:
        etype = row.get("type")
        if etype == "user":
            events.append(_boundary(row))
        elif etype == "tool_result":
            events.append(_tool_result(row))
        elif etype == "assistant":
            text = row.get("text") or ""
            if row.get("tool_name"):
                events.append({"kind": "tool", "name": _canon(row["tool_name"], canonical=canonical),
                               "input_text": text[:4000], "uuid": row.get("uuid"),
                               "ts": _epoch(row.get("timestamp"))})
            elif text.strip():
                events.extend(_texts(row, [text], text))
    return events


ADAPTERS: dict[str, Callable[..., list[dict]]] = {
    "claude-code": claude_events,
    "codex": codex_events,
    "antigravity": antigravity_events,
}


def neutral_events(provider: str, rows: Iterable[dict], *, canonical: bool = True) -> list[dict]:
    """The neutral event stream for one session's stored rows."""
    return ADAPTERS.get(provider, generic_events)(rows, canonical=canonical)


# ── turns ─────────────────────────────────────────────────────────────────────


@dataclass
class Turn:
    """One scored turn: its reply record and the event prefix up to its end."""

    uuid: str
    ts: float
    text: str
    end: int            # events[:end] is everything up to the next input
    settled: bool
    next_head: str = ""  # the first chars of the input that closed the turn
    next_ts: float | None = None  # when that input arrived
    # First lines of the turn's EARLIER text records, oldest first. The Claude
    # Stop hook often reads the transcript before the final text is flushed
    # and scores one of these instead — the equivalence needs to see that.
    earlier: list[str] = field(default_factory=list)


def turns(events: list[dict], *, now: float, settle: float = SETTLE_SECONDS) -> list[Turn]:
    """Split at input events; each span's last reply record is its reply.

    AN INPUT RIGHT AFTER A TOOL RESULT IS PART OF THAT TOOL EXCHANGE, not a
    new turn: Claude Code appends an image a tool read, or a skill's body, as
    its own user row directly behind the tool result, mid-turn, with no Stop.
    An input that arrives after the agent's own output — a prompt, or a
    notification that wakes an idle agent — starts a turn, and a Stop ended
    the one before it. Measured 2026-11-24 on 14 days of claude-code against
    the Stop hook's rows: the "authored text" rule (nonwork.work_turns) paired
    fewer hook rows than this one, because a notification that wakes an idle
    agent carries no authored text and yet ends a Stop-closed turn.
    """
    last_ts = max((e["ts"] for e in events if e.get("ts") is not None), default=None)
    quiet = last_ts is not None and now - last_ts >= settle
    from okuro.sense.providers._profile_compliance import first_nonempty_line

    out: list[Turn] = []
    reply: dict | None = None
    reply_ts: float | None = None
    seen_ts: float | None = None
    earlier: list[str] = []
    prev: dict | None = None
    for i, ev in enumerate(events + [None]):
        if ev is not None and ev.get("ts") is not None:
            seen_ts = ev["ts"]
        is_edge = (ev is None or (
            ev["kind"] == "user" and ev.get("boundary")
            and not (prev is not None and prev["kind"] == "user" and not prev.get("boundary"))
        ))
        if ev is not None:
            prev = ev
        if not is_edge:
            if ev["kind"] == "text" and "reply" in ev:
                if reply is not None:
                    earlier.append(first_nonempty_line(reply["reply"])[:200])
                # A step with no timestamp of its own (agy decodes one per
                # step, not always) takes the last time seen before it.
                reply, reply_ts = ev, ev.get("ts") if ev.get("ts") is not None else seen_ts
            continue
        if reply is not None and reply.get("uuid") and reply_ts is not None:
            out.append(Turn(
                uuid=reply["uuid"], ts=reply_ts, text=reply["reply"], end=i,
                settled=ev is not None or quiet,
                next_head=(ev or {}).get("head", ""),
                next_ts=(ev or {}).get("ts"),
                earlier=earlier,
            ))
        reply, earlier = None, []
    return out


# ── evaluation ────────────────────────────────────────────────────────────────


@dataclass
class Finding:
    turn: Turn
    first_line: str
    profile: list[str] | None   # None = the hook would write no record
    ci: list[str]


_EVENT_SQL = (
    "SELECT uuid, ord, type, timestamp, tool_name, "
    "CASE WHEN type IN ('assistant', 'user') THEN text END AS text, "
    "CASE WHEN type = 'assistant' THEN content_json END AS content_json "
    "FROM agent_events WHERE session_id = ? "
)


def session_rows(db, session_id: str, provider: str) -> list[dict]:
    """A session's events in transcript order. claude-code orders by time
    first: a resumed session can hold two source files whose line numbers
    (``ord``) overlap."""
    order = "ORDER BY timestamp, ord" if provider == "claude-code" else "ORDER BY ord"
    return db.fetchall(_EVENT_SQL + order, (session_id,))


def evaluate_session(
    db,
    session_id: str,
    provider: str,
    *,
    rules: dict | None,
    now: float,
    canonical: bool = True,
    settle: float = SETTLE_SECONDS,
    rows: list[dict] | None = None,
) -> list[Finding]:
    """Score every turn of one stored session with both detectors."""
    from okuro.sense.providers._codebase_intel import detect_codebase_intel_bypass
    from okuro.sense.providers._profile_compliance import (
        detect_profile_violations,
        first_nonempty_line,
    )

    if rows is None:
        rows = session_rows(db, session_id, provider)
    events = neutral_events(provider, rows, canonical=canonical)
    out: list[Finding] = []
    for t in turns(events, now=now, settle=settle):
        profile = detect_profile_violations(t.text, rules) if rules else None
        ci = detect_codebase_intel_bypass(events[: t.end])
        out.append(Finding(t, first_nonempty_line(t.text)[:200], profile, ci))
    return out


# ── the log: what is already there ───────────────────────────────────────────


@dataclass
class LogIndex:
    """What the violations log already holds, for dedup."""

    ingest_uuids: set[str] = field(default_factory=set)
    # claude Stop-hook turn records by session id: [(epoch, first_line)]
    hook_turns: dict[str, list[tuple[float, str]]] = field(default_factory=dict)
    # codebase-intel Stop-hook records: [(epoch, violations tuple)]
    hook_ci: list[tuple[float, tuple[str, ...]]] = field(default_factory=list)

    def hook_owns(self, session_id: str, ts: float) -> bool:
        """Is this claude turn one the profile Stop hook could have logged: is it no
        later than the session's last hook row? The hook floors its ts to seconds."""
        rows = self.hook_turns.get(session_id)
        return bool(rows) and ts <= max(r[0] for r in rows) + 1.0

    def hook_ci_match(self, ts: float, violations: list[str]) -> bool:
        lo, hi = ts - MATCH_BEFORE_SECONDS, ts + MATCH_AFTER_SECONDS
        want = tuple(violations)
        return any(lo <= h_ts <= hi and v == want for h_ts, v in self.hook_ci)


def load_log_index(path: str | Path) -> LogIndex:
    """Read the violations log once. Best-effort: bad lines are skipped."""
    index = LogIndex()
    p = Path(path)
    if not p.is_file():
        return index
    with p.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if not isinstance(rec, dict):
                continue
            if rec.get("source") == SOURCE:
                if rec.get("event_uuid"):
                    index.ingest_uuids.add(str(rec["event_uuid"]))
                continue
            ts = _epoch(rec.get("ts"))
            if ts is None:
                continue
            if "detector" in rec:
                index.hook_ci.append((ts, tuple(rec.get("violations") or ())))
                continue
            tp = rec.get("transcript_path")
            if rec.get("provider") == "claude" and isinstance(tp, str) and tp:
                index.hook_turns.setdefault(Path(tp).stem, []).append(
                    (ts, (rec.get("first_line") or "")[:200]))
    return index


def records_for(
    finding: Finding, *, provider: str, session_id: str, index: LogIndex,
) -> tuple[list[dict], dict[str, int]]:
    """The records to append for one finding, after dedup, plus dedup counts.

    WHY THE CLAUDE TURN DEDUP IS "UP TO THE SESSION'S LAST HOOK ROW", NOT PER
    TURN. A per-turn write decision needs a hook row to be matched to "its"
    turn, and both obvious keys fail. By first line: the hook scores a STALE
    text in most turns (it reads the transcript before the final text is
    flushed), so over 2 days 256 of 536 turns looked uncovered that the hook
    had counted. By time (:func:`_pair_by_time`, measured over 14 days): 99.3%
    of hook rows pair, yet 214 of 3,070 ingest turns still have no hook row —
    interrupts and inputs that arrive mid-turn, where Claude Code fires no
    Stop. So the span the hook was live in a session — up to its last row —
    stays the hook's, and ingest adds only the codebase-intel findings the
    hook did not log there.

    Since the hook's retirement (2026-11-24) it writes no row, so every turn
    after a session's last one, and every session started since, is scored by
    ingest like any other provider's. Bounded by the last row rather than
    dropped: a session that was live across the retirement, or is re-read
    inside the 7-day window, would otherwise count its hook-era turns twice.
    """
    from okuro.sense.providers._codebase_intel import BUCKET

    stat = {"hook_turn": 0, "hook_ci": 0, "already": 0}
    t = finding.turn
    if t.uuid in index.ingest_uuids:
        stat["already"] = 1
        return [], stat
    base = {"ts": _log_ts(t.ts), "provider": provider, "source": SOURCE,
            "session_id": session_id, "event_uuid": t.uuid}
    is_claude = provider == "claude-code"
    hook_turn = is_claude and index.hook_owns(session_id, t.ts)
    ci = list(finding.ci)
    if ci and is_claude and index.hook_ci_match(t.ts, ci):
        stat["hook_ci"] = 1
        ci = []
    out: list[dict] = []
    if finding.profile is not None and not hook_turn:
        out.append({**base, "first_line": finding.first_line,
                    "violations": list(finding.profile) + ci})
    else:
        if hook_turn:
            stat["hook_turn"] = 1
        if ci:
            out.append({**base, "detector": BUCKET, "violations": ci})
    return out, stat


def _bucket(violation: str) -> str:
    from okuro.sense.providers._profile_compliance import _bucket_for_violation

    return _bucket_for_violation(violation) or str(violation).split(None, 1)[0]


# ── population ────────────────────────────────────────────────────────────────


def _excluded(db, session: dict) -> str | None:
    """Why a session is outside the population, or None when it is in."""
    kind = session.get("session_kind")
    if kind in EXCLUDED_SESSION_KINDS:
        return f"kind:{kind}"
    from okuro.sense.interaction.nonwork import session_non_work
    from okuro.sense.interaction.turns import clean_turn_text, turn_author

    sid = session["session_id"]
    non_work = session_non_work(db, sid)
    if non_work:
        return f"non_work:{non_work}"
    # A machine talking to an agent — an orchestrator task agent run as its own
    # top-level session, a relayed brief — is the same population the subagent
    # exclusion removes, reached by a different route. Decided by okuro's ONE
    # definition of who wrote an input turn, on the session's first one.
    meta = db.fetchone("SELECT project_path FROM agent_sessions WHERE session_id = ?", (sid,)) or {}
    for row in db.fetchall(
        "SELECT text FROM agent_events WHERE session_id = ? AND type = 'user' "
        "ORDER BY ord LIMIT 5", (sid,),
    ):
        text = clean_turn_text(row.get("text"))
        if not text:
            continue
        if turn_author(text, sid, meta.get("project_path")) == "orchestrator":
            return "machine_authored"
        break
    return None


def _new_summary() -> dict:
    return {"sessions": 0, "excluded": {}, "turns": 0, "unsettled": 0,
            "records": 0, "detector_records": 0,
            "dedup": {"hook_turn": 0, "hook_ci": 0, "already": 0},
            "violations": {}}


def _tally(summary: dict, records: list[dict]) -> None:
    for rec in records:
        if "detector" in rec:
            summary["detector_records"] += 1
        else:
            summary["records"] += 1
        for b in {_bucket(v) for v in rec.get("violations") or ()}:
            summary["violations"][b] = summary["violations"].get(b, 0) + 1


# ── scan: the shared core of the daemon run and the dry run ──────────────────


def scan(
    db,
    sessions: list[dict],
    *,
    rules: dict | None,
    index: LogIndex,
    now: float,
    lookback: float = LOOKBACK_SECONDS,
    settle: float = SETTLE_SECONDS,
    deadline: float | None = None,
) -> tuple[list[dict], dict[str, dict], set[str], list[dict]]:
    """Evaluate ``sessions``; return (records, per-provider summary, pending ids,
    sessions processed). Writes nothing."""
    records: list[dict] = []
    summary: dict[str, dict] = {}
    pending: set[str] = set()
    done: list[dict] = []
    cutoff = now - lookback
    for s in sessions:
        if deadline is not None and time.monotonic() > deadline:
            break
        sid, provider = s["session_id"], s.get("provider") or ""
        prov = summary.setdefault(provider, _new_summary())
        try:
            why = _excluded(db, s)
            findings = [] if why else evaluate_session(
                db, sid, provider, rules=rules, now=now, settle=settle)
        except Exception as exc:  # one unreadable session must not stall the run
            logger.exception("trace detectors: session %s failed", sid)
            prov["errors"] = prov.get("errors", 0) + 1
            prov.setdefault("error_samples", []).append(f"{sid}: {type(exc).__name__}: {exc}"[:200])
            done.append(s)
            continue
        if why:
            prov["excluded"][why] = prov["excluded"].get(why, 0) + 1
            done.append(s)
            continue
        prov["sessions"] += 1
        for f in findings:
            if f.turn.ts < cutoff:
                continue
            if not f.turn.settled:
                prov["unsettled"] += 1
                pending.add(sid)
                continue
            prov["turns"] += 1
            recs, stat = records_for(f, provider=provider, session_id=sid, index=index)
            for k, v in stat.items():
                prov["dedup"][k] += v
            for r in recs:
                index.ingest_uuids.add(r["event_uuid"])
            _tally(prov, recs)
            records.extend(recs)
        done.append(s)
    return records, summary, pending, done


# ── the daemon run ───────────────────────────────────────────────────────────


def _paths(home: Path | None) -> tuple[Path, Path, Path]:
    from okuro.db.engine import okuro_home

    base = Path(home) if home is not None else okuro_home()
    return (base / "profile-violations.jsonl", base / STATE_FILENAME,
            base / "profile-hook-rules.json")


def _load_state(path: Path) -> dict:
    try:
        state = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def append_records(log_path: Path, records: list[dict]) -> None:
    """Append one JSON line per record — one write per line, as the hook does,
    so a concurrent Stop-hook append never interleaves inside a line."""
    if not records:
        return
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()


def run(
    db=None,
    *,
    since: str | None = None,
    now: float | None = None,
    home: Path | None = None,
    budget: float = RUN_BUDGET_SECONDS,
) -> dict:
    """Score every session ingested since the last run; append new records.

    ``since`` (an ``indexed_at`` value) seeds the watermark on a FIRST run so
    the first run covers only the ingest that just happened — no backfill of
    history. The watermark advances to the ``indexed_at`` of the last session
    read, so a run that hits its budget resumes where it stopped; a turn that
    was not settled stays ``pending`` and is re-read until it is.
    """
    from okuro.sense.providers._profile_compliance import (
        atomic_write_json,
        read_profile_hook_rules,
    )

    if db is None:
        from okuro.db import get_db

        db = get_db()
    now = time.time() if now is None else now
    log_path, state_path, rules_path = _paths(home)
    state = _load_state(state_path)
    # The store's own clock, because the watermark is compared with
    # indexed_at, which the store's datetime('now') wrote.
    db_now = (db.fetchone("SELECT datetime('now') AS t") or {}).get("t") or _sql_dt(now)
    watermark = state.get("watermark") or since or db_now
    pending_prev: dict[str, str] = dict(state.get("pending") or {})

    fresh = db.fetchall(
        "SELECT session_id, provider, session_kind, indexed_at FROM agent_sessions "
        "WHERE indexed_at >= ? ORDER BY indexed_at, session_id",
        (watermark,),
    )
    fresh_ids = {s["session_id"] for s in fresh}
    held: list[dict] = []
    if pending_prev:
        marks = ",".join("?" * len(pending_prev))
        held = [s for s in db.fetchall(
            "SELECT session_id, provider, session_kind, indexed_at FROM agent_sessions "
            f"WHERE session_id IN ({marks})", tuple(pending_prev),
        ) if s["session_id"] not in fresh_ids]
    sessions = held + fresh

    rules = read_profile_hook_rules(str(rules_path))
    index = load_log_index(log_path)
    records, summary, pending, done = scan(
        db, sessions, rules=rules, index=index, now=now,
        deadline=time.monotonic() + budget,
    )
    append_records(log_path, records)

    # A session not reached keeps its pending entry; a reached one is pending
    # only while it still holds an unsettled tail.
    reached = {s["session_id"] for s in done}
    new_pending = {sid: p for sid, p in pending_prev.items() if sid not in reached}
    new_pending.update({s["session_id"]: s.get("provider") or ""
                        for s in done if s["session_id"] in pending})
    # Complete: everything up to this run's start is read. Stopped early: the
    # last fresh session read is the new floor (inclusive, so it is re-read —
    # harmless, every write is deduped by event uuid).
    read_fresh = [s["indexed_at"] for s in done if s["session_id"] in fresh_ids and s.get("indexed_at")]
    if len(done) == len(sessions):
        new_watermark = db_now
    else:
        new_watermark = max(read_fresh) if read_fresh else watermark
    atomic_write_json(str(state_path), {
        "watermark": new_watermark,
        "pending": new_pending,
        "updated_at": _log_ts(now),
    })
    return {
        "sessions_read": len(done),
        "sessions_left": len(sessions) - len(done),
        "records_written": len(records),
        "rules": rules is not None,
        # Top level so ingest_task's outcome sees it: a session that cannot be
        # read is a failed unit, not a silent skip.
        "errors": sum(p.get("errors", 0) for p in summary.values()),
        "providers": summary,
    }


# ── read-only views over a window: the dry run and the equivalence ───────────


def window_sessions(db, *, days: float, now: float) -> list[dict]:
    """Every stored session with activity in the last ``days``."""
    start = datetime.fromtimestamp(now - days * 86400, tz=timezone.utc)
    return db.fetchall(
        "SELECT session_id, provider, session_kind, indexed_at FROM agent_sessions "
        "WHERE last_ts >= ? ORDER BY provider, last_ts",
        (start.strftime("%Y-%m-%dT%H:%M:%S"),),
    )


def dry_run(db, *, days: float = 14, now: float | None = None,
            home: Path | None = None) -> dict:
    """What ingest WOULD write for the last ``days``, against the live log's
    dedup state, writing nothing."""
    from okuro.sense.providers._profile_compliance import read_profile_hook_rules

    now = time.time() if now is None else now
    log_path, _state, rules_path = _paths(home)
    rules = read_profile_hook_rules(str(rules_path))
    index = load_log_index(log_path)
    t0 = time.monotonic()
    records, summary, pending, done = scan(
        db, window_sessions(db, days=days, now=now), rules=rules, index=index,
        now=now, lookback=days * 86400,
    )
    return {"days": days, "seconds": round(time.monotonic() - t0, 1),
            "sessions_read": len(done), "would_write": len(records),
            "pending": len(pending), "rules": rules is not None,
            "providers": summary}


#: The hook fires at Stop, after the reply record exists; its timestamp is
#: floored to the second. A hook row earlier than this before its reply
#: belongs to another turn.
PAIR_EARLY_SECONDS = 5


def _pair_by_time(hook: list[tuple[float, str, set[str]]],
                  ing: list[tuple[float, str, set[str], Turn]]):
    """One-to-one: each ingest turn takes the nearest unused hook row whose
    time falls between its reply and the input that closed it.

    BY TIME, NOT BY TEXT. The hook frequently scores a different text of the
    same turn (it reads the transcript before the final text is flushed), so
    a first-line match would call the same turn two different turns. Which
    text the hook scored is a property of the pair, reported separately.
    """
    used: set[int] = set()
    pairs, ing_only = [], []
    for it in ing:
        t: Turn = it[3]
        lo = t.ts - PAIR_EARLY_SECONDS
        hi = t.ts + MATCH_AFTER_SECONDS
        if t.next_ts is not None:
            hi = min(hi, t.next_ts + 2)
        best, best_d = None, None
        for j, h in enumerate(hook):
            if j in used or not lo <= h[0] <= hi:
                continue
            d = abs(h[0] - t.ts)
            if best_d is None or d < best_d:
                best, best_d = j, d
        if best is None:
            ing_only.append(it)
        else:
            used.add(best)
            pairs.append((hook[best], it))
    hook_only = [h for j, h in enumerate(hook) if j not in used]
    return pairs, ing_only, hook_only


def _classify_ingest_only(t: Turn, session_has_hook: bool) -> str:
    if not session_has_hook:
        return "no hook row in this session"
    head = (t.next_head or "").lstrip()
    if not head:
        return "session tail (no input after the reply)"
    if head.startswith("[Request interrupted"):
        return "turn interrupted by the user (no Stop)"
    if head.startswith("<") or head.startswith("Caveat:") or head.startswith("This session is being continued"):
        return "harness-injected input mid-turn (no Stop)"
    return "input arrived with no Stop logged"


def _confusion(per: dict, hb: set[str], ib: set[str]) -> None:
    for b in hb | ib:
        d = per.setdefault(b, {"both": 0, "hook_only": 0, "ingest_only": 0})
        d["both" if b in hb and b in ib else "hook_only" if b in hb else "ingest_only"] += 1


def equivalence(db, *, days: float = 14, now: float | None = None,
                home: Path | None = None, sample: int = 10) -> dict:
    """Ingest-side findings vs what the Claude Stop hooks logged, same sessions.

    Population: claude-code human-facing work sessions active in the window;
    hook rows and ingest turns both restricted to the window. Turns pair
    one-to-one BY TIME (:func:`_pair_by_time`). Each pair is then one of:

    * ``same_text``  — the hook scored the reply ingest scored. Their findings
      must agree: this is the equivalence of the detector logic.
    * ``stale_text`` — the hook scored an EARLIER text of the same turn (the
      transcript it read did not yet hold the final text).
    * ``previous_turn_text`` — the same race one step further: the turn's
      only text was its final reply, so the newest text the hook could read
      was the previous turn's reply.
    * ``other_text`` — none of these.

    Codebase-intel is compared twice: with the hook's own tool spelling
    (``canonical=False``) and with canonical names (what ingest ships).
    """
    from okuro.sense.providers._profile_compliance import read_profile_hook_rules

    now = time.time() if now is None else now
    start = now - days * 86400
    log_path, _state, rules_path = _paths(home)
    rules = read_profile_hook_rules(str(rules_path))

    hook_by_sid: dict[str, list[tuple[float, str, set[str]]]] = {}
    hook_ci: list[tuple[float, tuple[str, ...]]] = []
    hook_rows_window = 0
    if log_path.is_file():
        with log_path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict) or rec.get("source") == SOURCE:
                    continue
                ts = _epoch(rec.get("ts"))
                if ts is None or ts < start or ts > now:
                    continue
                if "detector" in rec:
                    hook_ci.append((ts, tuple(rec.get("violations") or ())))
                    continue
                tp = rec.get("transcript_path")
                if rec.get("provider") == "claude" and isinstance(tp, str) and tp:
                    hook_rows_window += 1
                    hook_by_sid.setdefault(Path(tp).stem, []).append(
                        (ts, (rec.get("first_line") or "")[:200],
                         {_bucket(v) for v in rec.get("violations") or ()}))

    sessions = [s for s in window_sessions(db, days=days, now=now)
                if s.get("provider") == "claude-code"]
    st = {"sessions": 0, "excluded": 0, "hook_rows_in_window": hook_rows_window,
          "hook_rows": 0, "ingest_turns": 0, "matched": 0, "same_text": 0,
          "stale_text": 0, "previous_turn_text": 0, "other_text": 0,
          "same_text_findings_equal": 0,
          "matched_findings_equal": 0, "hook_only": 0, "ingest_only": 0}
    per_same: dict[str, dict[str, int]] = {}
    per_all: dict[str, dict[str, int]] = {}
    ingest_only_why: dict[str, int] = {}
    hook_only_why: dict[str, int] = {}
    lags: list[float] = []
    samples: dict[str, list[dict]] = {"same_text_diff": [], "stale_text": [], "other_text": [],
                                      "ingest_only": [], "hook_only": [], "ci_ingest_only": []}
    ing_ci = {"raw": [], "canonical": []}

    def _add(kind: str, item: dict) -> None:
        if len(samples[kind]) < sample:
            samples[kind].append(item)

    for s in sessions:
        sid = s["session_id"]
        if _excluded(db, s):
            st["excluded"] += 1
            continue
        st["sessions"] += 1
        rows = session_rows(db, sid, "claude-code")
        canon_f = evaluate_session(db, sid, "claude-code", rules=rules, now=now, rows=rows)
        raw_f = evaluate_session(db, sid, "claude-code", rules=rules, now=now,
                                 canonical=False, rows=rows)
        for key, fs in (("raw", raw_f), ("canonical", canon_f)):
            ing_ci[key].extend((f.turn.ts, tuple(f.ci), sid) for f in fs
                               if f.turn.ts >= start and f.ci)
        ing = [(f.turn.ts, f.first_line, {_bucket(v) for v in f.profile}, f.turn)
               for f in canon_f if f.turn.ts >= start and f.profile is not None]
        hook = sorted(hook_by_sid.get(sid, []))
        st["hook_rows"] += len(hook)
        st["ingest_turns"] += len(ing)
        pairs, ing_only, hook_only = _pair_by_time(hook, ing)
        prev_line = {id(it[3]): (ing[i - 1][1] if i else None) for i, it in enumerate(ing)}
        st["matched"] += len(pairs)
        st["ingest_only"] += len(ing_only)
        st["hook_only"] += len(hook_only)
        for h, it in pairs:
            t: Turn = it[3]
            lags.append(h[0] - t.ts)
            hb, ib = h[2], it[2]
            equal = hb == ib
            st["matched_findings_equal"] += equal
            _confusion(per_all, hb, ib)
            if h[1] == it[1]:
                st["same_text"] += 1
                st["same_text_findings_equal"] += equal
                _confusion(per_same, hb, ib)
                if not equal:
                    _add("same_text_diff", {"session": sid, "ts": _log_ts(t.ts),
                                            "first_line": it[1][:80],
                                            "hook": sorted(hb), "ingest": sorted(ib)})
            elif h[1] in t.earlier:
                st["stale_text"] += 1
                _add("stale_text", {"session": sid, "ts": _log_ts(t.ts),
                                    "hook_scored": h[1][:70], "final_reply": it[1][:70]})
            elif h[1] == prev_line.get(id(t)):
                st["previous_turn_text"] += 1
            else:
                st["other_text"] += 1
                _add("other_text", {"session": sid, "ts": _log_ts(t.ts),
                                    "hook_scored": h[1][:70], "final_reply": it[1][:70]})
        for it in ing_only:
            why = _classify_ingest_only(it[3], bool(hook))
            ingest_only_why[why] = ingest_only_why.get(why, 0) + 1
            _add("ingest_only", {"session": sid, "ts": _log_ts(it[0]),
                                 "first_line": it[1][:80], "why": why})
        turn_lines = [(it[0], it[1]) for it in ing]
        for h in hook_only:
            rescored = any(fl == h[1] and ts < h[0] - PAIR_EARLY_SECONDS for ts, fl in turn_lines)
            why = ("hook re-scored an earlier reply (a turn with no text)" if rescored
                   else "no ingest turn ends in its window")
            hook_only_why[why] = hook_only_why.get(why, 0) + 1
            _add("hook_only", {"session": sid, "ts": _log_ts(h[0]),
                               "first_line": h[1][:80], "why": why})

    def _ci_match(ing_list, *, keep_unmatched: bool = False):
        used, n = set(), 0
        for ts, v, sid in ing_list:
            hit = None
            for j, (h_ts, hv) in enumerate(hook_ci):
                if j not in used and hv == v and -MATCH_BEFORE_SECONDS <= h_ts - ts <= MATCH_AFTER_SECONDS:
                    hit = j
                    break
            if hit is None:
                if keep_unmatched:
                    _add("ci_ingest_only", {"session": sid, "ts": _log_ts(ts),
                                            "violation": v[0][:160] if v else ""})
                continue
            used.add(hit)
            n += 1
        return n

    lags.sort()
    m = st["matched"]
    return {
        "days": days,
        "window_start": _log_ts(start),
        "turns": st,
        "turn_pairing_rate_of_hook_rows": round(m / st["hook_rows"], 4) if st["hook_rows"] else None,
        "logic_agreement_same_text": (round(st["same_text_findings_equal"] / st["same_text"], 4)
                                      if st["same_text"] else None),
        "finding_agreement_all_pairs": round(st["matched_findings_equal"] / m, 4) if m else None,
        "stale_text_rate_of_pairs": (round((st["stale_text"] + st["previous_turn_text"]) / m, 4)
                                     if m else None),
        "hook_lag_seconds": ({"min": round(lags[0], 1), "p50": round(lags[len(lags) // 2], 1),
                              "p95": round(lags[int(len(lags) * .95)], 1), "max": round(lags[-1], 1)}
                             if lags else None),
        "per_detector_same_text": per_same,
        "per_detector_all_pairs": per_all,
        "ingest_only_reasons": ingest_only_why,
        "hook_only_reasons": hook_only_why,
        "codebase_intel": {
            "hook_rows": len(hook_ci),
            "ingest_hook_spelling": len(ing_ci["raw"]),
            "ingest_canonical": len(ing_ci["canonical"]),
            "matched_hook_spelling": _ci_match(ing_ci["raw"]),
            "matched_canonical": _ci_match(ing_ci["canonical"], keep_unmatched=True),
        },
        "samples": samples,
    }


# ── read-only access to the live store, for the dry run and the equivalence ──


class _ReadOnlyDB:
    """The two read calls this module makes, over a ``mode=ro`` connection.
    The dry run and the equivalence must not be able to write the store."""

    def __init__(self, path: Path):
        self._conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
        self._conn.row_factory = lambda cur, row: {
            d[0]: v for d, v in zip(cur.description, row)}

    def fetchall(self, sql: str, params: tuple = ()) -> list[dict]:
        return self._conn.execute(sql, params).fetchall()

    def fetchone(self, sql: str, params: tuple = ()) -> dict | None:
        return self._conn.execute(sql, params).fetchone()

    def close(self) -> None:
        self._conn.close()


def readonly_db(path: Path | None = None) -> _ReadOnlyDB:
    from okuro.db.engine import default_db_path

    return _ReadOnlyDB(Path(path) if path else default_db_path())


def main(argv: list[str] | None = None) -> int:
    """``python -m okuro.trace.detectors dry-run|equivalence [--days N]`` —
    read-only views over the live store; prints JSON."""
    import argparse

    ap = argparse.ArgumentParser(prog="okuro.trace.detectors")
    ap.add_argument("view", choices=("dry-run", "equivalence"))
    ap.add_argument("--days", type=float, default=14)
    args = ap.parse_args(argv)
    db = readonly_db()
    try:
        fn = dry_run if args.view == "dry-run" else equivalence
        print(json.dumps(fn(db, days=args.days), indent=2, ensure_ascii=False))
    finally:
        db.close()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "Finding", "LogIndex", "SOURCE", "Turn", "append_records", "claude_events",
    "codex_events", "antigravity_events", "dry_run", "equivalence",
    "evaluate_session", "generic_events", "load_log_index", "neutral_events",
    "readonly_db", "records_for", "run", "scan", "session_rows", "turns",
    "window_sessions",
]
