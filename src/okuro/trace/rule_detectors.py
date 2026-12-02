# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Behaviour detectors for agent-protocol rules, over the stored trace
#   of EVERY session (subagents included), each keyed on the resource the rule
#   protects — an indexed code tree, a running agent — never on a command name.
#   Log only: findings go to ~/.okuro/rule-findings.jsonl; nothing is refused.
# index: constants | RULES | session events | cortex_first | running_agent_message |
#   evaluate_session | run | measure | main
# AGENT_HEADER_END -->
"""Rules checked by behaviour, not by text (plan class B6).

WHY. A rule that lives as prose ("to LOCATE code go to cortex FIRST"; "side
findings go to ONE later list, never to a running agent") or as a command
denylist (``_HUNT_CMDS``) is only checked where its wording or its command
name appears. Interpreters, subagents and coordinators pass unchecked:
measured 2026-10-12, nine subagents made 21 cortex calls against 1,004 shell
searches (todo 0ba621ed); 2026-11-24/25 a lead sent ~9 tester findings to
running builders as new work (todo 430781c5). Both were found by hand.

HOW. Each detector reads what a session DID to a resource:

``cortex_first`` — the resource is an indexed code tree (a cortex root). A
    hunt is a native search tool over the tree (Grep/Glob) or a shell call
    whose OUTPUT lists at least :data:`HUNT_MIN_FILES` existing files under
    it — whatever program produced the list (grep, rg, git grep, find, xargs,
    ``python -c os.walk``...). It fires once per (session, tree) when the
    first hunt there comes before any cortex call whose scope covers the tree
    (a cortex call for another project does not count).

``running_agent_message`` — the resource is a running agent's working set:
    the files it edits. In the agent's own trace, every coordinator message
    after its brief (``<teammate-message>``) is followed until the next one;
    when the edits in that span reach files the agent had not touched before
    the message, the message grew a running agent's scope — the new work the
    rule sends to a later list instead. A correction of work in progress edits
    files already in the set and is not counted. Whether a message's new scope
    was the owner's own answer is a judgement about content: the finding
    carries the message summary so a reader can tell, the detector does not.

LIMITS, stated. claude-code sessions only: it is the one provider whose
stored trace carries both a tool call's input and its output, and the
teammate-message envelope. Other providers are counted as skipped, never
guessed. "The acceptance bar rises per round" is a judgement about content,
not a resource: no detector here claims it.

Log only by construction. Whether a finding ever feeds the failure-modes block
or a gate is the owner's call (todo 430781c5), so nothing here does either.
"""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

FINDINGS_FILENAME = "rule-findings.jsonl"
STATE_FILENAME = "rule-detectors-state.json"
RUN_BUDGET_SECONDS = 60.0

#: A shell output naming at least this many existing files under one tree is
#: a hunt over that tree.
HUNT_MIN_FILES = 3

RULE_CORTEX_FIRST = "cortex_first"
RULE_RUNNING_AGENT = "running_agent_message"

#: The rule each detector checks, as the bootstrap Operating Rules state it.
RULES = {
    RULE_CORTEX_FIRST: "To LOCATE code you have not read, go to cortex FIRST; "
                       "shell search is the fallback once cortex was tried.",
    RULE_RUNNING_AGENT: "New requirements and side findings go to ONE later list "
                        "(todo_add), never to a running agent.",
}

SUPPORTED_PROVIDERS = frozenset({"claude-code"})

_NATIVE_SEARCH = frozenset({"Grep", "Glob", "search_file_content", "codebase_search"})
_SHELL = frozenset({"Bash", "shell", "run_terminal_cmd", "execute_command",
                    "run_command", "exec_command"})
_EDIT = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})

#: One location per output line: ``dir/path``, ``path:12`` or ``path:12:text``
#: — the shape every lister and searcher prints. ``path::name`` (pytest node
#: ids) and ``path ....`` (pytest progress) are not locations, and neither is
#: a bare name with no directory and no line (an ``ls`` listing: its base is
#: the listed directory, which the output does not say).
_LOCATION_RE = re.compile(
    r"^(?:\./)?(?P<p>[^\s:'\"<>|]+\.[A-Za-z0-9]{1,10})(?P<line>:\d+)?(?::(?!:)|$)")
_CD_RE = re.compile(r"^\s*cd\s+(?P<d>(?:\"[^\"]+\"|'[^']+'|[^\s;&|]+))\s*(?:&&|;)")
_TEAMMATE_RE = re.compile(
    r"<teammate-message\s+teammate_id=\"(?P<id>[^\"]+)\"(?P<attrs>[^>]*)>", re.S)
_SUMMARY_RE = re.compile(r"summary=\"(?P<s>[^\"]*)\"")



# ── session events ───────────────────────────────────────────────────────────


def _json(blob: Any) -> Any:
    if isinstance(blob, (dict, list)):
        return blob
    try:
        return json.loads(blob) if blob else None
    except (TypeError, ValueError):
        return None


def _result_text(block: dict) -> str:
    content = block.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(c.get("text", "") for c in content
                         if isinstance(c, dict) and isinstance(c.get("text"), str))
    return ""


def session_events(rows: Iterable[dict]) -> list[dict]:
    """claude-code rows → ordered events:

    * ``{"kind": "tool", "id", "name", "input": dict, "output": str, "uuid"}``
      (the output is filled from the matching tool_result);
    * ``{"kind": "incoming", "sender", "summary", "uuid", "block"}`` per
      ``<teammate-message>`` block in an input row;
    * ``{"kind": "user", "uuid"}`` for any other input row.
    """
    from okuro.trace.toolnames import normalise

    events: list[dict] = []
    by_id: dict[str, dict] = {}
    for row in rows:
        etype = row.get("type")
        msg = _json(row.get("content_json"))
        content = msg.get("content") if isinstance(msg, dict) else None
        if etype == "assistant":
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        ev = {"kind": "tool", "id": block.get("id"),
                              "name": normalise(block.get("name")) or "",
                              "input": block.get("input") if isinstance(block.get("input"), dict) else {},
                              "output": "", "uuid": row.get("uuid")}
                        events.append(ev)
                        if ev["id"]:
                            by_id[ev["id"]] = ev
            continue
        if etype == "tool_result":
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        ev = by_id.get(block.get("tool_use_id"))
                        if ev is not None:
                            ev["output"] += _result_text(block)
            continue
        if etype == "user":
            text = row.get("text") or ""
            if not text and isinstance(content, str):
                text = content
            blocks = list(_TEAMMATE_RE.finditer(text))
            if not blocks:
                events.append({"kind": "user", "uuid": row.get("uuid")})
                continue
            for i, m in enumerate(blocks):
                summary = _SUMMARY_RE.search(m.group("attrs") or "")
                events.append({"kind": "incoming", "sender": m.group("id"),
                               "summary": summary.group("s") if summary else "",
                               "uuid": row.get("uuid"), "block": i})
    return events


# ── cortex_first ─────────────────────────────────────────────────────────────


def _root_of(path: Path, roots: list[tuple[Path, Optional[str]]]) -> Optional[tuple[Path, Optional[str]]]:
    """The most specific root holding ``path``."""
    best = None
    for root, slug in roots:
        try:
            path.relative_to(root)
        except ValueError:
            continue
        if best is None or len(root.parts) > len(best[0].parts):
            best = (root, slug)
    return best


def _cwd_of(command: str, cwd: Path) -> Path:
    m = _CD_RE.match(command or "")
    if not m:
        return cwd
    d = Path(m.group("d").strip("\"'")).expanduser()
    return d if d.is_absolute() else (cwd / d)


def _hunted_roots(ev: dict, cwd: Path, roots) -> dict[Path, tuple[Optional[str], int]]:
    """{root: (slug, files)} this tool call hunted in; empty when it is no hunt."""
    name, inp = ev["name"], ev["input"]
    if name in _NATIVE_SEARCH:
        target = Path(str(inp.get("path") or cwd)).expanduser()
        hit = _root_of(target if target.is_absolute() else cwd / target, roots)
        return {hit[0]: (hit[1], 0)} if hit else {}
    if name not in _SHELL:
        return {}
    base = _cwd_of(str(inp.get("command") or inp.get("cmd") or ""), cwd)
    return listed_roots(ev.get("output") or "", base, roots)


#: Output lines a listing is read for, at most: the live check runs after
#: every shell call, and a hunt shows itself in its first lines.
_MAX_LISTING_LINES = 4000


def listed_roots(output: str, base: Path, roots) -> dict[Path, tuple[Optional[str], int]]:
    """{root: (slug, files)} for every tree the OUTPUT lists at least
    :data:`HUNT_MIN_FILES` existing files under — whatever program printed it.
    One definition for the ingest detector and the in-session warning."""
    files: dict[Path, set[Path]] = {}
    slugs: dict[Path, Optional[str]] = {}
    for line in output.splitlines()[:_MAX_LISTING_LINES]:
        m = _LOCATION_RE.match(line.strip("\r"))
        if not m or ("/" not in m.group("p") and not m.group("line")):
            continue
        p = Path(m.group("p"))
        p = p if p.is_absolute() else base / p
        hit = _root_of(p, roots)
        if hit is None or not p.is_file():
            continue
        files.setdefault(hit[0], set()).add(p)
        slugs[hit[0]] = hit[1]
    return {r: (slugs[r], len(fs)) for r, fs in files.items() if len(fs) >= HUNT_MIN_FILES}


def _cortex_covers(ev: dict, cwd: Path, roots) -> Optional[set]:
    """The roots a cortex call covers; ``None`` = every root (no scope given)."""
    if not ev["name"].startswith("cortex_"):
        return set()
    inp = ev["input"]
    project = str(inp.get("project") or "").split("@", 1)[0]
    path = inp.get("path") or inp.get("path_prefix")
    if not project and not path:
        return None
    covered = {r for r, slug in roots if project and slug == project}
    if path:
        p = Path(str(path)).expanduser()
        hit = _root_of(p if p.is_absolute() else cwd / p, roots)
        if hit:
            covered.add(hit[0])
    return covered


def cortex_first(events: list[dict], cwd: Path, roots) -> list[dict]:
    """One finding per tree whose first hunt came before cortex covered it."""
    covered: set = set()
    everything = False
    first: dict[Path, dict] = {}
    for ev in events:
        if ev["kind"] != "tool":
            continue
        cov = _cortex_covers(ev, cwd, roots)
        if cov is None:
            everything = True
        else:
            covered |= cov
        if everything:
            continue
        for root, (slug, n) in _hunted_roots(ev, cwd, roots).items():
            if root in covered:
                continue
            f = first.setdefault(root, {"rule": RULE_CORTEX_FIRST, "resource": str(root),
                                        "slug": slug, "event_uuid": ev["uuid"],
                                        "tool": ev["name"], "hunts_before_cortex": 0,
                                        "files_listed": n})
            f["hunts_before_cortex"] += 1
    return list(first.values())


# ── running_agent_message ────────────────────────────────────────────────────


def _edited(ev: dict) -> Optional[str]:
    """The file a tool call writes, or None."""
    if ev["kind"] != "tool" or ev["name"] not in _EDIT:
        return None
    path = ev["input"].get("file_path") or ev["input"].get("notebook_path")
    return str(path) if path else None


def running_agent_message(events: list[dict]) -> list[dict]:
    """One finding per coordinator message after the brief that was followed
    by edits to files the agent had not touched before it."""
    out: list[dict] = []
    touched: set[str] = set()
    current: Optional[dict] = None   # the message whose span we are in
    span: set[str] = set()

    def close() -> None:
        if current is not None:
            fresh = sorted(span - touched)
            if fresh:
                out.append({"rule": RULE_RUNNING_AGENT, "resource": "running agent",
                            "sender": current["sender"], "summary": current["summary"][:160],
                            "event_uuid": current["uuid"], "block": current["block"],
                            "new_files": len(fresh), "sample": fresh[:3]})
        touched.update(span)
        span.clear()

    first_input = next((e for e in events if e["kind"] in ("user", "incoming")), None)
    if first_input is None or first_input["kind"] != "incoming":
        return out          # briefed by a person, not a coordinator: no running-agent rule
    seen_brief = False
    for ev in events:
        if ev["kind"] == "incoming":
            if not seen_brief:
                seen_brief = True
                continue
            close()
            current = ev
            continue
        path = _edited(ev)
        if path:
            (span if current is not None else touched).add(path)
    close()
    return out


# ── in session: the same detectors, warned to the agent as it works ─────────
#
# Owner decision 2026-11-28 (default B for todos 0ba621ed, 430781c5; option C
# of todo 0d1f6f35): both detectors also WARN the agent in session, from the
# provider's post-tool seam (hook spec "rule-warn"). A warning is context the
# model reads after the tool result; nothing is refused, nothing is undone.
# The ingest run above stays the record of every session.

WARNINGS_FILENAME = "rule-warnings.jsonl"

#: What the agent reads. ``{...}`` fields are filled per warning.
WARNING_TEXT = {
    RULE_CORTEX_FIRST: (
        "okuro rule (cortex first): this output lists {files} files under {root}, a cortex-indexed tree, and this "
        "session has not asked cortex yet. To LOCATE code, cortex_search(query, project=...) for meaning or "
        "cortex_search_code(query) for an exact string searches the whole tree and returns ~2 KB; shell search is "
        "the fallback once cortex was tried. This is a warning: nothing was refused."
    ),
    RULE_RUNNING_AGENT: (
        "okuro rule (a running agent's scope): after your brief, the message from {sender} (\"{summary}\") has you "
        "editing {new_files} file(s) outside the work you had before it ({sample}). The protocol sends new "
        "requirements and side findings to ONE later list (todo_add), never to a running agent. If this is new "
        "scope rather than a correction of your brief's work, finish the brief and file the rest with todo_add, or "
        "ask the sender. This is a warning: nothing was refused."
    ),
}


def _state_dir() -> Path:
    import os

    return Path(os.path.expanduser("~/.cache/okuro-rule-warn"))


def _caller_key(call) -> str:
    sid = str(call.session_id or "") or "shared"
    return sid + (f"/agent:{call.agent_id}" if call.agent_id else "")


def _load_state(key: str) -> tuple[Path, dict]:
    from okuro.sense.providers._gate_contract import _rules

    path = _state_dir() / (_rules()["_hook_marker_name"](key) + ".json")
    try:
        state = json.loads(path.read_text())
    except (OSError, ValueError):
        state = {}
    return path, state if isinstance(state, dict) else {}


def _save_state(path: Path, state: dict) -> None:
    from okuro.sense.providers._profile_compliance import atomic_write_json

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(str(path), state)
    except OSError:
        pass


def _record(call, provider: str, finding: dict) -> None:
    """Append one delivered warning to ``<okuro home>/rule-warnings.jsonl``."""
    from okuro.db.engine import okuro_home

    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "provider": provider,
           "session_id": call.session_id, "agent_id": call.agent_id, "delivery": "warn", **finding}
    try:
        path = okuro_home() / WARNINGS_FILENAME
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _live_roots(base: Path) -> list[tuple[Path, Optional[str]]]:
    """The indexed trees the hook can see without opening the brain: the gate's 60 s cached root list, plus the
    nearest tree above ``base`` that carries a cortex sidecar (the gate's other coverage signal)."""
    from okuro.sense.providers._gate_contract import _rules

    ns = _rules()
    roots: list[tuple[Path, Optional[str]]] = []
    for r in ns["_indexed_roots"]() or []:
        try:
            roots.append((Path(r).resolve(), None))
        except (OSError, RuntimeError):
            continue
    for d in (base, *base.parents):
        if d == Path(d.anchor) or d == Path.home():
            break
        if ns["_marker_present"](str(d)):
            roots.append((d.resolve(), None))
            break
    return roots


def _live_cortex_first(call, state: dict) -> Optional[dict]:
    from okuro.sense.providers._gate_contract import _rules

    if _rules()["_cortex_already_tried"](call.agent_id, call.session_id):
        return None
    base = _cwd_of(call.command or "", Path(call.cwd))
    hits = listed_roots(call.output or "", base, _live_roots(base))
    warned = set(state.get("roots") or [])
    for root, (_slug, n) in sorted(hits.items(), key=lambda kv: -kv[1][1]):
        if str(root) in warned:
            continue
        state["roots"] = sorted(warned | {str(root)})
        return {"rule": RULE_CORTEX_FIRST, "resource": str(root), "files": n, "tool": call.tool}
    return None


def _transcript_events(lines: Iterable[str]) -> list[dict]:
    """A Claude Code transcript's rows as the events :func:`running_agent_message` reads (incoming coordinator
    messages, other user input, edit tool calls)."""
    from okuro.trace.toolnames import normalise

    out: list[dict] = []
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if not isinstance(d, dict) or d.get("isMeta"):
            continue
        msg = d.get("message") if isinstance(d.get("message"), dict) else {}
        content = msg.get("content")
        if d.get("type") == "assistant" and isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    name = normalise(block.get("name")) or ""
                    inp = block.get("input") if isinstance(block.get("input"), dict) else {}
                    if name in _EDIT:
                        out.append({"kind": "tool", "name": name, "uuid": d.get("uuid"),
                                    "input": {k: inp[k] for k in ("file_path", "notebook_path") if k in inp}})
        elif d.get("type") == "user":
            if isinstance(content, list):
                if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
                    continue
                text = "\n".join(b.get("text", "") for b in content
                                 if isinstance(b, dict) and isinstance(b.get("text"), str))
            else:
                text = content if isinstance(content, str) else ""
            blocks = list(_TEAMMATE_RE.finditer(text))
            if not blocks:
                out.append({"kind": "user", "uuid": d.get("uuid")})
            for i, m in enumerate(blocks):
                summary = _SUMMARY_RE.search(m.group("attrs") or "")
                out.append({"kind": "incoming", "sender": m.group("id"),
                            "summary": summary.group("s") if summary else "", "uuid": d.get("uuid"), "block": i})
    return out


def _live_running_agent(call, state: dict) -> Optional[dict]:
    """Read the agent's own transcript from where the last call stopped; a coordinator message that grew its
    working set is warned once."""
    import os

    path = call.transcript_path
    if path and call.agent_id:
        from okuro.relay.transcript import claude_subagent_path

        path = claude_subagent_path(path, str(call.session_id or ""), str(call.agent_id))
    if not path or not os.path.isfile(path):
        return None
    events = state.get("events") if isinstance(state.get("events"), list) else []
    offset = state.get("offset") if isinstance(state.get("offset"), int) else 0
    try:
        size = os.path.getsize(path)
        if size < offset:
            events, offset = [], 0
        with open(path, "rb") as fh:
            fh.seek(offset)
            chunk = fh.read()
    except OSError:
        return None
    end = chunk.rfind(b"\n") + 1          # a row still being written waits for the next call
    events += _transcript_events(chunk[:end].decode("utf-8", errors="replace").splitlines())
    state["offset"], state["events"] = offset + end, events
    current = {"kind": "tool", "name": "Edit", "input": {"file_path": call.path}, "uuid": None}
    warned = set(state.get("messages") or [])
    for f in running_agent_message(events + [current]):
        key = f"{f['event_uuid']}#{f['block']}"
        if key in warned:
            continue
        state["messages"] = sorted(warned | {key})
        return {**f, "sample": ", ".join(f["sample"])}
    return None


def live_warning(call, provider: str = "", key: Optional[str] = None) -> Optional[str]:
    """The hook-spec core of "rule-warn": the warning text for this tool call, or None.

    ``call`` is the provider-blind ToolCall (``okuro.sense.providers._gate_contract``) a post-tool shim builds:
    kind "shell" with the command and its OUTPUT, or kind "edit" with the file written and the transcript the
    provider names. Each rule warns at most once per caller (``key``, default the call's session and agent) and
    resource; every warning is recorded.
    """
    if call is None:
        return None
    rule = None
    if call.kind == "shell" and call.output:
        rule = _live_cortex_first
    elif call.kind == "edit" and call.path and call.transcript_path:
        rule = _live_running_agent
    if rule is None:
        return None
    path, state = _load_state(key or _caller_key(call))
    finding = rule(call, state)
    _save_state(path, state)
    if not finding:
        return None
    _record(call, provider, finding)
    fields = {k: finding.get(k, "") for k in ("files", "sender", "summary", "new_files", "sample")}
    return WARNING_TEXT[finding["rule"]].format(root=finding.get("resource", ""), **fields)


# ── one session, the run, the measurement ────────────────────────────────────


_ROWS_SQL = ("SELECT uuid, ord, type, timestamp, text, content_json FROM agent_events "
             "WHERE session_id = ? ORDER BY timestamp, ord")


def load_roots() -> list[tuple[Path, Optional[str]]]:
    from okuro.cortex.roots import registered_roots

    return [(Path(r.path).resolve(), r.project) for r in registered_roots()]


def evaluate_session(db, session: dict, roots) -> list[dict]:
    """Every rule over one stored session → findings stamped with the session."""
    rows = db.fetchall(_ROWS_SQL, (session["session_id"],))
    events = session_events(rows)
    cwd = Path(session.get("project_path") or "/")
    found = cortex_first(events, cwd, roots) + running_agent_message(events)
    stamp = {"session_id": session["session_id"], "provider": session.get("provider"),
             "session_kind": session.get("session_kind")}
    return [{**stamp, **f} for f in found]


def _key(f: dict) -> str:
    return f"{f['rule']}|{f['session_id']}|{f.get('resource')}|{f.get('event_uuid')}|{f.get('block', '')}"


def _paths(home: Optional[Path]) -> tuple[Path, Path]:
    from okuro.db.engine import okuro_home

    base = Path(home) if home is not None else okuro_home()
    return base / FINDINGS_FILENAME, base / STATE_FILENAME


def _logged_keys(path: Path) -> set[str]:
    keys: set[str] = set()
    if not path.is_file():
        return keys
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            keys.add(_key(json.loads(line)))
        except (ValueError, KeyError, TypeError):
            continue
    return keys


def run(db=None, *, since: Optional[str] = None, now: Optional[float] = None,
        home: Optional[Path] = None, roots=None,
        budget: float = RUN_BUDGET_SECONDS) -> dict:
    """Evaluate every session indexed since the last run; append NEW findings.

    A session is re-read whenever ingest re-indexes it (a growing session), and
    a finding already logged is never logged again. ``since`` seeds the
    watermark on a first run, as :func:`okuro.trace.detectors.run` does.
    """
    from okuro.sense.providers._profile_compliance import atomic_write_json

    if db is None:
        from okuro.db import get_db

        db = get_db()
    now = time.time() if now is None else now
    log_path, state_path = _paths(home)
    try:
        state = json.loads(state_path.read_text())
    except (OSError, ValueError):
        state = {}
    db_now = (db.fetchone("SELECT datetime('now') AS t") or {}).get("t")
    watermark = state.get("watermark") or since or db_now
    sessions = db.fetchall(
        "SELECT session_id, provider, session_kind, project_path, indexed_at "
        "FROM agent_sessions WHERE indexed_at >= ? ORDER BY indexed_at, session_id",
        (watermark,))
    roots = load_roots() if roots is None else roots
    logged = _logged_keys(log_path)
    deadline = time.monotonic() + budget
    new: list[dict] = []
    done: list[dict] = []
    summary: dict[str, Any] = {"sessions": 0, "skipped_provider": 0, "errors": 0,
                               "findings": {}}
    for s in sessions:
        if time.monotonic() > deadline:
            break
        done.append(s)
        if s.get("provider") not in SUPPORTED_PROVIDERS:
            summary["skipped_provider"] += 1
            continue
        try:
            found = evaluate_session(db, s, roots)
        except Exception:  # noqa: BLE001 — one unreadable session must not stall the run
            logger.exception("rule detectors: session %s failed", s["session_id"])
            summary["errors"] += 1
            continue
        summary["sessions"] += 1
        for f in found:
            k = _key(f)
            if k in logged:
                continue
            logged.add(k)
            new.append({"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)), **f})
            summary["findings"][f["rule"]] = summary["findings"].get(f["rule"], 0) + 1
    if new:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as fh:
            for rec in new:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    finished = len(done) == len(sessions)
    read = [s["indexed_at"] for s in done if s.get("indexed_at")]
    atomic_write_json(str(state_path), {
        "watermark": db_now if finished else (max(read) if read else watermark),
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
    })
    return {"sessions_read": len(done), "sessions_left": len(sessions) - len(done),
            "records_written": len(new), **summary}


def measure(db, *, days: float = 30, roots=None) -> dict:
    """Read-only: every rule over every claude-code session active in the
    last ``days`` → counts per rule and session kind, plus each session's
    findings. Writes nothing."""
    from datetime import datetime, timedelta, timezone

    start = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    sessions = db.fetchall(
        "SELECT session_id, provider, session_kind, project_path, indexed_at "
        "FROM agent_sessions WHERE provider = 'claude-code' AND last_ts >= ?", (start,))
    roots = load_roots() if roots is None else roots
    counts: dict[str, dict[str, int]] = {}
    per_session: dict[str, list[dict]] = {}
    for s in sessions:
        try:
            found = evaluate_session(db, s, roots)
        except Exception:  # noqa: BLE001
            continue
        for f in found:
            kind = f.get("session_kind") or "unknown"
            counts.setdefault(f["rule"], {}).setdefault(kind, 0)
            counts[f["rule"]][kind] += 1
        if found:
            per_session[s["session_id"]] = found
    return {"sessions": len(sessions), "counts": counts, "per_session": per_session}


def main(argv: Optional[list[str]] = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Rule detectors over the stored trace (read-only).")
    ap.add_argument("--days", type=float, default=30)
    args = ap.parse_args(argv)
    from okuro.db import get_db

    out = measure(get_db(), days=args.days)
    print(json.dumps({"sessions": out["sessions"], "counts": out["counts"]}, indent=1))
    return 0


__all__ = ["RULES", "RULE_CORTEX_FIRST", "RULE_RUNNING_AGENT", "session_events",
           "cortex_first", "running_agent_message", "evaluate_session", "run",
           "measure", "load_roots"]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
