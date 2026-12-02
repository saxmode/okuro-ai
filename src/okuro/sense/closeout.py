# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The ONE definition of a session close-out (tool sets, order, plan) and the closeout skill every provider
#   adapter projects into its own skills folder.
# index:
#   CAPTURE_TOOLS
#   REQUIRED_TOOLS
#   ORDER
#   SKILL_NAME
#   FOLLOW_ON_EXEMPT
#   def start_follow_on
#   def follow_on_notice
#   def plan
#   def missing_for_close
#   def render_skill
#   def skill_files
#   BLOCK_FIELDS
#   VERDICT_FIELDS
#   STATUSES
#   UNIT_STATUSES
#   class BlockCheck
#   def check_block
#   def render_block_template
#   def gate_return
# AGENT_HEADER_END -->
"""Session close-out: one definition, one server-side order, one skill projected to every provider.

Why this module exists (the owner, 2026-11-21: a /closeout command "built according to okuro's provider agnostic
design"). Before it, close-out was defined four times with four member lists: principles.yaml ORCH-BRIEF-COMPLETE,
interaction/detect.py's _BRIEF_REQUIREMENTS and _detect_no_closeout, and the dispatcher's subagent brief. The sets
below are now the source the detectors read.

The ORDER is load-bearing, not style: session_report ENDS the okuro session — its row gets ended_at and its score,
and both stay as recorded. So the order is enforced by the `session_closeout` tool on the server, the same for every
provider, instead of living in an instruction the agent may or may not follow.

AFTER THE END: A FOLLOW-ON SESSION (owner decision B2, 2026-11-22). Multi-turn hosts call session_report early — the
rules say "ALWAYS before ending", and an interactive agent ends every reply. Measured 2026-11-21/22: at least 3 chats
then met "already closed" on /closeout, and one sent two reports that both rewrote the same row. Now the next okuro
call after a report (any call but `bootstrap`, which mints its own session) first mints a FOLLOW-ON session linked to
the ended one (`start_follow_on`, run by mcp_middleware.pre_tool_call). The call and everything after it are filed
under the follow-on, the ended session's score stays untouched, the agent is told once, and this tool plans and
closes the follow-on like any session. A second session_report therefore closes the follow-on, never rewrites the
first. Every path that ends a session counts: the idle reaper and the agent cascade write only the sessions row, so
`_end_reason` asks that row at most once a minute (2026-11-22, item 2 of the session-continuity sweep). A full bootstrap() still works too: it mints a NEW session with a clean slate
(`session_state.bind_minted_session`).

The provider-agnostic split follows the seam the instruction caches already use: the LOGIC is here and reached over
MCP by every provider; the TRIGGER is a tiny SKILL.md (the open skills standard Claude Code, Codex, Cursor and
Antigravity all read) that each adapter writes to its own skills folder via `ProviderAdapter.install_skills()`.

THE CLOSEOUT BLOCK (owner decision 2026-11-24, lessons 713 242 182 302 51, report 35e8bd84). The tool calls above
close the okuro SESSION; the block is what the agent's final MESSAGE says to whoever waits on it: STATUS, one status
line per assigned unit, the artifacts and whether each was verified, the verification with its pasted result, the
gates skipped, what is open, what comes next, and for a reviewer or verifier the verdict, its sources and what would
flip it. `gate_return` is the provider-neutral check; Claude Code's SubagentStop hook (providers/claude.py) runs it
and refuses ONE stop of a work subagent whose final message lacks the block. Field parsing is shared with the brief
(`okuro.sense.brief_contract`), so a brief's KIND and UNITS decide which verdict and which unit lines are owed.
"""

from __future__ import annotations

import re
import threading
from contextvars import ContextVar
from dataclasses import dataclass
from dataclasses import field as dataclass_field

#: Any of these makes a session's work findable downstream — the no-closeout detector's set.
CAPTURE_TOOLS: frozenset[str] = frozenset(
    {"write_memory", "log_progress", "session_report", "write_role_handover", "artifact_write"}
)
#: The three every close-out names: operating rules, subagent briefs, the brief detector.
REQUIRED_TOOLS: tuple[str, ...] = ("write_memory", "log_progress", "session_report")
#: The order a close-out runs in. session_report is ALWAYS last: it ends the okuro session.
ORDER: tuple[str, ...] = ("write_memory", "log_progress", "session_report")

SKILL_NAME = "closeout"

#: Calls that never start a follow-on session. `bootstrap` mints a NEW session itself (and rotates the state), so a
#: follow-on minted first would be an empty row ended by nobody. Every other call is work the agent does after the
#: report — reads included: each is recorded against the session (usage telemetry, the score's tool list), and a read
#: filed under the ended session would sit in that session's record after its score was fixed.
FOLLOW_ON_EXEMPT: frozenset[str] = frozenset({"bootstrap"})

_FOLLOW_ON_LOCK = threading.Lock()

#: The calls that ARE the close-out. No "call session_report before ending" reminder rides on them.
CLOSING_TOOLS: frozenset[str] = frozenset({"session_report", "session_closeout"})

#: True while session_closeout runs its steps, so the steps it dispatches are known as part of the close-out.
closeout_running: ContextVar[bool] = ContextVar("okuro_closeout_running", default=False)

#: How often a call looks up whether something OTHER than session_report ended this session's row: the idle
#: reaper (close_orphaned_sessions: 'timeout' / 'ghost') or the agent cascade (close_dead_agents: 'agent_ended').
#: Both run in okuro-daemon's session-hygiene task every 5 minutes and write only the sessions row, never the live
#: state, so the state has to ask. One indexed lookup per session per minute; the first call after a restart or a
#: follow-on always asks.
END_CHECK_INTERVAL_S = 60.0


def _row_end_reason(session_id: str) -> str | None:
    """The end_reason of an ended sessions row, or None while it is open (or cannot be read)."""
    try:
        from okuro.db import get_db

        row = get_db().fetchone("SELECT ended_at, end_reason FROM sessions WHERE session_id = ?", (session_id,))
    except Exception:  # noqa: BLE001 — a lookup never fails a call; the next one asks again
        return None
    if not row or not row["ended_at"]:
        return None
    return row["end_reason"] or "ended"


def _end_reason(state: dict) -> str | None:
    """Why this session has ended, or None while it is open. Every path that ends a session counts the same."""
    sid = state.get("session_id")
    if not sid:
        return None
    if state.get("session_reported"):
        return "reported"
    if not state.get("bootstrapped"):
        return None
    import time as _time

    now = _time.time()
    if now - float(state.get("_end_checked_at") or 0.0) < END_CHECK_INTERVAL_S:
        return None
    state["_end_checked_at"] = now
    return _row_end_reason(sid)


def start_follow_on(tool_name: str) -> str | None:
    """Before ``tool_name`` runs: when this session already ended, mint its follow-on and switch the state to it.

    Returns the one-time notice for the agent, or None when nothing switched. Runs for EVERY caller key the session
    state distinguishes (stdio, relay, inline:, agent:) because it acts on whatever dict ``get_session_state()``
    resolved for this call. A session that never had an id (a chat-page conversation that never bootstrapped) has
    nothing to follow on from and is left alone. Raises when minting fails; the caller degrades to today's behaviour.
    """
    if tool_name in FOLLOW_ON_EXEMPT:
        return None
    from okuro.sense.session_state import get_session_state, persist_relay_state, rotate_to_follow_on

    state = get_session_state()
    reason = _end_reason(state)
    if not reason:
        return None
    ended_sid = state["session_id"]
    with _FOLLOW_ON_LOCK:
        if state.get("session_id") != ended_sid:     # a parallel call of the same agent switched first
            return None
        from okuro.sense.telemetry import mint_session

        new_id = mint_session(provider=state.get("provider") or "unknown", task_hint=state.get("task_hint") or "",
                              project=state.get("project"), predecessor_session_id=state["session_id"])
        ended = rotate_to_follow_on(state, new_id)
        persist_relay_state()
    return follow_on_notice(ended, new_id, reason)


#: How the notice says what ended the session, per sessions.end_reason.
_END_WORDS = {
    "reported": "ended when session_report ran; its score stays as recorded",
    "timeout": "was closed by okuro's idle-session reaper",
    "ghost": "was closed by okuro's idle-session reaper",
    "agent_ended": "was closed when okuro saw its agent process end (this happens after an okuro restart)",
}


def follow_on_notice(ended: str | None, new_id: str, reason: str = "reported") -> str:
    """What the agent is told, once, in the first result after the switch."""
    how = _END_WORDS.get(reason, f"was closed ({reason})")
    return (f"[okuro·session] Session {ended} {how}. This call and all later okuro work are filed under a NEW "
            f"follow-on session {new_id}, linked to it. No bootstrap is needed. When this work is done, close it out "
            "with session_closeout.")


def plan(state: dict) -> dict:
    """What this session's close-out has done and still needs, in order, from the in-process session state."""
    if state.get("session_reported"):
        # Only reachable when the follow-on could not be minted (start_follow_on raised) or for a direct caller.
        return {
            "closed": True,
            "session_id": state.get("session_id"),
            "message": "This okuro session already ended: session_report ran and its score is recorded, and no "
                       "follow-on session could be started. Call bootstrap() without a sections filter (it starts a "
                       "new okuro session), then call session_closeout again.",
        }
    steps = [
        {"step": "write_memory", "done": bool(state.get("memory_written")), "required": False, "pass_as": "memories",
         "what": "Only what a later session could not re-derive: gotchas, conventions, decisions. Facts, not "
                 "documents. A list of write_memory argument objects ({topic, content, project, ...}); [] if nothing "
                 "is new."},
        {"step": "log_progress", "done": bool(state.get("progress_logged")), "required": True, "pass_as": "progress",
         "what": "One object {status, summary, next_steps, files_touched?}. Optional only when log_progress already "
                 "ran this session and nothing changed since."},
        {"step": "session_report", "done": False, "required": True, "pass_as": "feedback",
         "what": "A rating for every okuro tool you used: [{tool_name, used, useful, comment?}]; tools you skipped "
                 "with used=false and a comment saying why. Runs LAST: it ends the okuro session; a later okuro call "
                 "starts a linked follow-on session."},
    ]
    out = {
        "closed": False,
        "project": state.get("project"),
        "steps": steps,
        "next": "Call session_closeout again with memories, progress and feedback. It runs them in this order and "
                "closes the session last. Then remove your temp files (leave git worktrees to okuro, which removes "
                "merged ones by itself; don't ask the user about them) and finish with a plain-text reply.",
    }
    if state.get("predecessor_session_id"):
        # A follow-on (or a re-bootstrap): its close-out covers only the work since the predecessor ended.
        out["follows"] = state["predecessor_session_id"]
    return out


def missing_for_close(state: dict, progress: dict | None, feedback) -> list[str]:
    """Why a close-out call cannot end the session yet ([] = it can)."""
    missing = []
    if not progress and not state.get("progress_logged"):
        missing.append("progress: log_progress has not run this session, so pass {status, summary, next_steps}")
    if not feedback:
        missing.append("feedback: rate the okuro tools you used, [{tool_name, used, useful}]")
    return missing


# How each provider shows okuro's MCP tools to the model. Claude Code prefixes server tools; Codex surfaces them bare
# (both measured, see ~/.claude/CLAUDE.md "Each MCP client labels okuro tools slightly differently"). Cursor and
# Antigravity are NOT verified, so their skill names the tool plainly and says a prefix may appear.
_TOOL_FORM = {
    "claude": "`mcp__okuro__session_closeout`",
    "codex": "`session_closeout`",
}
# How the user starts the skill on purpose. Claude Code: /<name> (measured). Codex: $<name> or the /skills picker
# (developers.openai.com/codex/skills, read 2026-11-21). Antigravity: no user invocation in its installed docs
# (~/.gemini/antigravity-cli/builtin/skills/agy-customizations/docs/skills.md, agy 1.5.14), skills are matched on
# their description; the same holds for Cursor as far as known.
_INVOKE = {
    "claude": "/closeout",
    "codex": "$closeout",
}


def render_skill(provider: str) -> str:
    """The closeout SKILL.md for one provider. Same steps everywhere; only the tool form and frontmatter differ."""
    tool = _TOOL_FORM.get(provider, "okuro's `session_closeout` tool (your client may show it with an okuro prefix)")
    front = [
        "---",
        f"name: {SKILL_NAME}",
        "description: Close out the okuro session - save learnings, log progress, rate the tools used, then end the "
        "session. Use ONLY when the user explicitly asks to close out, wrap up or end the session.",
    ]
    if provider == "claude":
        # user-invoked only: the model must not end an okuro session on its own initiative
        front.append("disable-model-invocation: true")
    front.append("---")
    started = f" (started with `{_INVOKE[provider]}`)" if provider in _INVOKE else ""
    body = f"""
# Close out the okuro session{started}

Generated by okuro (`okuro.sense.closeout`). The logic runs on the okuro server, so the steps and their order are
the same for every agent provider.

1. Call {tool} with no arguments. It returns what this session has already done and what its close-out still needs,
   in order.
2. Call it again with what step 1 asked for:
   - `memories`: a list of write_memory argument objects, only for what a later session could not re-derive; `[]` if
     nothing is new
   - `progress`: `{{status, summary, next_steps}}` for the work this session did
   - `feedback`: a rating for every okuro tool you used, `[{{tool_name, used, useful, comment}}]`

   It writes them in that order and ends the okuro session last.
3. Remove the temp files you created in this session. Leave git worktrees alone and do not ask the user about them:
   okuro removes merged worktrees by itself (`okuro wt prune`, after every merge into main and nightly). Then finish
   with a short plain-text reply: what was done, what is still open, what needs the user's decision.

Never call `session_report` on its own before step 2: it ends the okuro session. If it already ran, your next okuro
call starts a follow-on session linked to the ended one (okuro says so once), and step 1 plans and closes that
follow-on; no bootstrap is needed. The same happens when okuro itself closed the session (idle timeout, restart). Only if step 1 still says the session is closed, call bootstrap
without a `sections` filter, then start again at step 1.
"""
    return "\n".join(front) + "\n" + body.lstrip("\n")


def skill_files(provider: str) -> dict[str, str]:
    """Every file of the closeout skill for one provider, as {relative path: content}."""
    files = {"SKILL.md": render_skill(provider)}
    if provider == "codex":
        # Codex's per-skill policy file: explicit $closeout still works, the model never picks it on its own
        files["agents/openai.yaml"] = (
            "# generated by okuro (okuro.sense.closeout)\n"
            "interface:\n"
            '  display_name: "Close out the okuro session"\n'
            "policy:\n"
            "  allow_implicit_invocation: false\n"
        )
    return files


# ── the closeout block: what a final message carries ─────────────────────────────────────────────────────────────

#: Every closeout block, in order. UNITS is owed only when the brief assigned UNITS (N units in, N statuses out).
BLOCK_FIELDS: tuple[str, ...] = ("STATUS", "UNITS", "ARTIFACTS", "VERIFIED", "SKIPPED", "OPEN", "NEXT")
#: Added for a reviewer or verifier (the brief's KIND review|verify, or any block that states a VERDICT).
VERDICT_FIELDS: tuple[str, ...] = ("VERDICT", "SOURCES", "WOULD-FLIP")
STATUSES: tuple[str, ...] = ("done", "partial", "blocked", "abandoned")
#: Longest first, so "not done" is never read as "done".
UNIT_STATUSES: tuple[str, ...] = ("not attempted", "not found", "not done", "unconfirmed", "partial", "blocked",
                                  "done")
_UNIT_SCALE = "done | partial | blocked | unconfirmed | not done | not found | not attempted"
_BLOCK_NONE_OK = frozenset({"ARTIFACTS", "SKIPPED", "OPEN", "NEXT", "VERIFIED"})
_BLOCK_ALIASES = {"ARTIFACT": "ARTIFACTS", "SOURCE": "SOURCES", "FLIP": "WOULD-FLIP", "WOULD-FLIP-IT": "WOULD-FLIP"}
_BLOCK_HINTS = {
    "STATUS": " | ".join(STATUSES),
    "ARTIFACTS": "each artifact id or path written, marked verified or unverified; or none",
    "VERIFIED": "the command you ran and its pasted result; or none, and why",
    "SKIPPED": "gates or tests you skipped, and why; or none",
    "OPEN": "what is left, including any tool the brief named that you lack, with alternatives; or none",
    "NEXT": "the next step; or none",
    "SOURCES": "what you read or ran to reach the verdict",
    "WOULD-FLIP": "the evidence that would change the verdict",
}


@dataclass
class BlockCheck:
    """What a final message's closeout block is missing. ``ok`` only when nothing is."""

    fields: dict[str, str]
    missing: list[str] = dataclass_field(default_factory=list)
    problems: list[str] = dataclass_field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (self.missing or self.problems)


def _unit_lines(value: str) -> list[tuple[str, str | None]]:
    """UNITS as (unit, status or None) pairs, one per line."""
    from okuro.sense.brief_contract import items

    out = []
    for it in items(value):
        unit, sep, rest = it.partition(":")
        if not sep:
            m = re.match(r"^(?P<unit>.+?)\s+[—–-]\s+(?P<rest>.+)$", it)
            unit, rest = (m.group("unit"), m.group("rest")) if m else (it, "")
        low = rest.strip().strip("`*_").lower()
        status = next((s for s in UNIT_STATUSES if low.startswith(s)), None)
        out.append((unit.strip().strip("`*_"), status))
    return out


def check_block(text: str, *, kind: str | None = None, units: tuple[str, ...] | list[str] = ()) -> BlockCheck:
    """Check the closeout block in ``text``. ``kind`` and ``units`` come from the brief, when it is known."""
    from okuro.sense.brief_contract import VERDICTS, NONE_RX, is_blank, items, parse_fields

    fields = parse_fields(text or "", BLOCK_FIELDS + VERDICT_FIELDS, _BLOCK_ALIASES)
    required = [f for f in BLOCK_FIELDS if f != "UNITS" or units]
    verdict_kind = kind in VERDICTS or not is_blank(fields.get("VERDICT"), "VERDICT")
    if verdict_kind:
        required += list(VERDICT_FIELDS)
    missing = [f for f in required if is_blank(fields.get(f), f, _BLOCK_NONE_OK)]
    problems: list[str] = []

    if "STATUS" not in missing:
        word = (re.findall(r"[a-z]+", fields["STATUS"].lower()) or [""])[0]
        if word not in STATUSES:
            problems.append(f"STATUS: {word!r} is not one of {' | '.join(STATUSES)}")
    if not is_blank(fields.get("UNITS"), "UNITS"):
        lines = _unit_lines(fields["UNITS"])
        for unit, status in lines:
            if status is None:
                problems.append(f"UNITS: {unit[:50]!r} has no status ({_UNIT_SCALE})")
        for want in units:
            rx = re.compile(r"(?<!\w)" + re.escape(want) + r"(?!\w)", re.I)
            if not any(rx.search(u) or (u and re.search(r"(?<!\w)" + re.escape(u) + r"(?!\w)", want, re.I))
                       for u, _ in lines):
                problems.append(f"UNITS: no line for assigned unit {want!r} (say not attempted or not found)")
    if "ARTIFACTS" not in missing and not NONE_RX.match(fields["ARTIFACTS"].strip("`*_ ")):
        for it in items(fields["ARTIFACTS"]):
            if "verified" not in it.lower():
                problems.append(f"ARTIFACTS: mark {it[:60]!r} verified or unverified")
    if "VERIFIED" not in missing and re.fullmatch(r"(?:none|n/?a)[\s.:;,—–-]*", fields["VERIFIED"].strip("`*_ "),
                                                  re.I):
        problems.append("VERIFIED: say why nothing was verified (none, docs only)")
    if verdict_kind and "VERDICT" not in missing:
        scale = VERDICTS.get(kind or "") or tuple(v for vs in VERDICTS.values() for v in vs)
        word = (re.findall(r"[A-Za-z]+", fields["VERDICT"]) or [""])[0]
        if word.lower() not in {v.lower() for v in scale}:
            problems.append(f"VERDICT: {word!r} is not one of {' | '.join(scale)}")
    return BlockCheck(fields=fields, missing=missing, problems=problems)


def render_block_template(kind: str | None = None, units: tuple[str, ...] | list[str] = ()) -> str:
    """The closeout block an agent copies into its final message, with a pre-filled line per assigned unit."""
    from okuro.sense.brief_contract import VERDICTS

    lines = [f"STATUS: <{_BLOCK_HINTS['STATUS']}>", "UNITS:"]
    lines += [f"- {u}: <{_UNIT_SCALE}>" for u in units] or [f"- <unit>: <{_UNIT_SCALE}> (one line per assigned unit)"]
    lines += [f"{f}: <{_BLOCK_HINTS[f]}>" for f in BLOCK_FIELDS[2:]]
    if kind in VERDICTS:
        lines.append(f"VERDICT: <{' | '.join(VERDICTS[kind])}>")
        lines += [f"{f}: <{_BLOCK_HINTS[f]}>" for f in VERDICT_FIELDS[1:]]
    elif kind is None:
        lines.append("# a reviewer or verifier adds:")
        lines.append("VERDICT: <" + " | ".join(v for vs in VERDICTS.values() for v in vs) + ">")
        lines += [f"{f}: <{_BLOCK_HINTS[f]}>" for f in VERDICT_FIELDS[1:]]
    return "\n".join(lines)


def gate_return(final_text: str, *, brief_text: str | None = None, agent_type: str = "") -> tuple[bool, str]:
    """Decide one subagent stop: (True, "") lets it end; (False, message) asks for the closeout block once.

    ``brief_text`` is the prompt the agent was spawned with, when the provider can supply it: its KIND decides the
    verdict fields and its UNITS the unit lines. Exempt agent types are never asked.
    """
    from okuro.sense.brief_contract import kind_of, brief_units, is_exempt, parse_fields

    if is_exempt(agent_type):
        return True, ""
    kind = kind_of(parse_fields(brief_text or "").get("KIND")) if brief_text else None
    units = brief_units(brief_text) if brief_text else []
    check = check_block(final_text or "", kind=kind, units=units)
    if check.ok:
        return True, ""
    out = ["CLOSEOUT MISSING: end your final message with the okuro closeout block before you stop. Asked once; "
           "your next stop is not checked."]
    if not (final_text or "").strip():
        out.append("Your final message is empty: whoever spawned you receives nothing.")
    if check.missing:
        out.append("Missing: " + ", ".join(check.missing))
    if check.problems:
        out.append("Problems:")
        out += [f"  - {p}" for p in check.problems]
    out += ["", "Add this block to your final message (one `FIELD:` per line, fill every <...>):", "",
            render_block_template(kind, units)]
    return False, "\n".join(out)
