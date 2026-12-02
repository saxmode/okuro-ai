# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The subagent contract (brief in, closeout block out) at the seams EVERY provider passes: okuro's bootstrap,
#   session_closeout / session_report, and the MCP tools that start agent work. Provider hooks only accelerate.
# index:
#   def is_subagent_session
#   def bootstrap_brief
#   def render_brief_incomplete
#   def block_template
#   def with_closeout_step
#   def closeout_missing
#   def closeout_record
#   def record_closeout
#   def recorded_closeout
#   def tool_brief_refusal
# AGENT_HEADER_END -->
"""The subagent contract at okuro's own seams — the ones every provider passes.

WHY (owner decision 2026-11-24, option A; plan d363dfbf, provider matrix 4ece2788). The brief format
(``okuro.sense.brief_contract``) and the closeout block (``okuro.sense.closeout``) were enforced by two Claude Code
hooks only. Antigravity had no known subagent-stop seam (its Stop inside a subagent was measured 2026-11-28 and is
emitted since), Cursor's installed CLI runs no hooks, and Codex skips a
rewritten hook until the user trusts it again. Tier rule 932d561d: the substrate carries the invariants and a native
hook only accelerates. So the same checks run here, inside calls every agent of every provider already makes:

* ``bootstrap(brief=...)`` — the subagent's first call. The brief it was spawned with is checked; an incomplete
  one puts a BRIEF INCOMPLETE block FIRST in the packet. Bootstrap itself is never refused: the full protocol is
  still delivered, so the agent can do the one right thing, which is to report back blocked. A session okuro
  dispatched is never blocked for leaving ``brief`` out (see VERIFIED DISPATCH).
* ``session_closeout(closeout=...)`` — refuses to close a subagent session without a valid block.
* ``session_report`` — never refuses; it records what it saw (``closeout_record``), so a subagent session that ended
  without a block is a fact in the sessions row, not an absence.
* ``coding_agent_run`` / ``local_agent_run`` / ``handover_send`` (orchestrator target) — refuse an incomplete brief at
  the MCP boundary only; internal Python callers are not checked here.

HOW A SUBAGENT IS KNOWN. Two signals, both provider-neutral. (1) okuro dispatched it: the work identity bound at the
transport says session_type "subagent" (the same signal the bootstrap's subagent slice reads). (2) It passed
``brief`` to bootstrap: passing one declares it. A spawn okuro did not make and whose agent passes no brief is
invisible here; only a provider hook can see that spawn (WP1). That is the documented limit, not an oversight.

VERIFIED DISPATCH (review 2026-11-24). The signal is the work identity the transport binds from the session row:
session_type "subagent" WITH a task_id and subtask_id (``_okuro_dispatch``). The only code that binds it is
``dispatcher_streaming.dispatch_subtask_streaming``, and that function runs ``dispatcher.brief_refusal`` on the very
brief it renders BEFORE the spawn that binds it (pinned by tests/orchestrator/test_dispatch_brief_contract.py). So
for that session the brief was verified by okuro already, and a missing ``brief=`` is a protocol slip, not a gap:
blocking it stopped the agent and failed a dispatch the dispatcher had passed. Deliberation positions carry the same
dispatch identity (stdio env); since 2026-11-27 their prompt carries a brief too, checked by
``dispatcher.position_brief_refusal`` before the spawn, so the same reasoning holds for them. A separate "verified"
column would need a migration through the stream registry, the work identity and the relay allowlist, and it would
change no decision here: every okuro dispatch is let through on a missing ``brief=``.

The format modules are reused, never forked: every field name, template and check comes from them.
"""

from __future__ import annotations

import json
import logging
import os

logger = logging.getLogger(__name__)

#: How much of a closeout block the sessions row keeps. A block is a dozen lines; this only bounds a pasted log.
BLOCK_CAP = 8000

#: The heading the bootstrap packet leads with when the brief is missing or incomplete. Tests and readers key on it.
BRIEF_INCOMPLETE_HEADING = "## ⛔ BRIEF INCOMPLETE — do not start the work"


def _dispatched() -> bool:
    """okuro's orchestrator dispatched this session (transport-bound work identity, env under stdio)."""
    try:
        from okuro.sense.work_identity import resolve_session_type

        return (resolve_session_type() or "").strip().lower() == "subagent"
    except Exception:  # noqa: BLE001 — an unknown answer is "not dispatched", the pre-existing behaviour
        return False


def _okuro_dispatch() -> bool:
    """A VERIFIED okuro dispatch: session_type "subagent" plus the task and subtask it was dispatched for.

    The task/subtask ids are required as well, so an environment that only says OKURO_SESSION_TYPE=subagent is not
    taken as a dispatch whose brief okuro checked.
    """
    if not _dispatched():
        return False
    try:
        from okuro.sense.work_identity import resolve_work_identity

        wi = resolve_work_identity()
    except Exception:  # noqa: BLE001
        return False
    return bool(wi and wi.task_id and wi.subtask_id)


def is_subagent_session(state: dict) -> bool:
    """True when this okuro session belongs to a subagent: its bootstrap took a brief, or okuro dispatched it."""
    return bool(state.get("subagent")) or _dispatched()


def bootstrap_brief(state: dict, brief: str | None, *, resumed: bool = False) -> str:
    """Check the brief a bootstrap received and bind what the closeout check needs. Returns the block to lead the
    packet with, or "" when there is nothing to say.

    ``brief`` None means the argument was not passed. Nothing is blocked then: a top-level session has no brief,
    a resumed bootstrap (Context Relay) is the same run, and a verified okuro dispatch had its brief checked by the
    dispatcher before the spawn (VERIFIED DISPATCH above). The dispatch is still bound as a subagent session, so
    its close-out owes the block.
    """
    if brief is None:
        if not resumed and _okuro_dispatch():
            state["subagent"] = True
            # The dispatched brief is not in reach here, and it never carries UNITS: dispatch_brief_fields renders
            # none (pinned by tests/orchestrator/test_dispatch_brief_contract.py), so the closeout owes no unit lines.
            state["brief_units"] = []
            _persist()
        return ""
    from okuro.sense.brief_contract import brief_units, check_brief

    text = brief if isinstance(brief, str) else ""
    check = check_brief(text)
    state["subagent"] = True
    state["brief_kind"] = check.kind
    state["brief_units"] = brief_units(text)
    _persist()
    if check.ok:
        return ""
    if not (check.missing or check.problems) and _dispatched():
        # The SAME rule as the dispatcher's brief_refusal: okuro rendered this brief from the plan, so a "cut off"
        # sign is an unmatched bracket in the owner's or planner's words, never a cut. Blocking it here would stop
        # an agent the dispatcher had just let through.
        return ""
    return render_brief_incomplete(check, passed=bool(text.strip()))


def _persist() -> None:
    try:
        from okuro.sense.session_state import persist_relay_state

        persist_relay_state()
    except Exception:  # noqa: BLE001 — persistence is an optimisation; the in-process state is already set
        logger.debug("contract_seams: relay persist failed", exc_info=True)


def render_brief_incomplete(check, *, passed: bool) -> str:
    """The block a subagent with an unusable brief reads FIRST: what is missing, what to do, the template."""
    from okuro.sense.brief_contract import render_template

    lines = [BRIEF_INCOMPLETE_HEADING, ""]
    if passed:
        lines.append("You are a subagent and the brief you passed to bootstrap is not a complete okuro brief.")
    else:
        lines.append("You are a subagent and the brief you passed to bootstrap (argument `brief`) is empty.")
    if check.missing:
        lines.append("Missing: " + ", ".join(check.missing))
    if check.problems:
        lines.append("Problems:")
        lines += [f"  - {p}" for p in check.problems]
    if check.truncation:
        lines.append("Looks cut off: " + "; ".join(check.truncation))
    lines += [
        "",
        "Return to whoever spawned you now. End with the closeout block, STATUS blocked, its OPEN naming the fields "
        "above, and pass the same block to session_closeout as `closeout`. If your prompt does carry a complete "
        "brief, call bootstrap again with it, verbatim, as `brief`.",
        "",
        "What a complete brief looks like (the spawner fills every <...>):",
        "",
        render_template(check.kind),
        "",
        "The full okuro protocol follows.",
    ]
    return "\n".join(lines)


def block_template(state: dict) -> str:
    from okuro.sense.closeout import render_block_template

    return render_block_template(state.get("brief_kind"), state.get("brief_units") or [])


def with_closeout_step(status: dict, state: dict) -> dict:
    """session_closeout's plan, plus the closeout block step a subagent session owes (first: it is checked before
    anything is written)."""
    if status.get("closed") or not is_subagent_session(state):
        return status
    step = {"step": "closeout", "done": False, "required": True, "pass_as": "closeout",
            "what": "Your closeout block, the same text your final message ends with. Checked before anything is "
                    "written; an incomplete block refuses the close.",
            "template": block_template(state)}
    return {**status, "steps": [step, *status.get("steps", [])]}


def _check(state: dict, text: str):
    from okuro.sense.closeout import check_block

    return check_block(text, kind=state.get("brief_kind"), units=state.get("brief_units") or [])


def closeout_missing(state: dict, closeout) -> list[str]:
    """Why session_closeout cannot close yet because of the closeout block ([] = it can).

    A block that is passed is always checked. No block refuses only a subagent session: a top-level session's
    final reply is read by a person, and its /closeout never asked for one.
    """
    if closeout is None:
        if is_subagent_session(state):
            return ["closeout: this is a subagent session; pass the closeout block your final message ends with"]
        return []
    if not isinstance(closeout, str):
        return ["closeout: pass the block as text, one `FIELD:` per line"]
    check = _check(state, closeout)
    if check.ok:
        return []
    out = []
    if check.missing:
        out.append("closeout: missing " + ", ".join(check.missing))
    out += [f"closeout: {p}" for p in check.problems]
    return out


def closeout_record(state: dict, closeout) -> dict | None:
    """What session_report records about the block, or None when there is nothing to record (a top-level session
    that passed none). Never a refusal."""
    text = closeout if isinstance(closeout, str) else None
    if text is None and not is_subagent_session(state):
        return None
    check = _check(state, text or "")
    ok = bool(text and text.strip()) and check.ok
    return {
        "closeout_status": "valid" if ok else "incomplete",
        "closeout_block": (text or "")[:BLOCK_CAP] or None,
        "closeout_missing": [] if ok else (check.missing + check.problems),
    }


def record_closeout(session_id: str | None, record: dict | None) -> bool:
    """Write ``record`` into the sessions row's ``metadata`` JSON (no migration: the column exists and holds ``{}``).

    The row exists from the bootstrap that minted the session, so this does not race session_report's own write.
    Best-effort: a failed write never fails the report. Returns whether a row was updated.
    """
    if not session_id or not record:
        return False
    try:
        from okuro.db import get_db

        db = get_db()
        cur = db.execute(
            """UPDATE sessions
                  SET metadata = json_set(COALESCE(NULLIF(metadata, ''), '{}'),
                                          '$.closeout_status', ?,
                                          '$.closeout_block', ?,
                                          '$.closeout_missing', json(?))
                WHERE session_id = ?""",
            (record["closeout_status"], record.get("closeout_block"),
             json.dumps(record.get("closeout_missing") or []), session_id),
        )
        db.conn.commit()
        return bool(getattr(cur, "rowcount", 0))
    except Exception:  # noqa: BLE001 — the report itself already succeeded or failed on its own terms
        logger.warning("contract_seams: could not record the closeout for %s", session_id, exc_info=True)
        return False


def recorded_closeout(task_id: str, subtask_id: str) -> str | None:
    """The newest VALID closeout block a session dispatched for (task, subtask) recorded, or None."""
    if not (task_id and subtask_id):
        return None
    try:
        from okuro.db import get_db

        row = get_db().fetchone(
            """SELECT json_extract(metadata, '$.closeout_block') AS block
                 FROM sessions
                WHERE task_id = ? AND subtask_id = ?
                  AND json_extract(metadata, '$.closeout_status') = 'valid'
                ORDER BY started_at DESC
                LIMIT 1""",
            (task_id, subtask_id),
        )
    except Exception:  # noqa: BLE001
        logger.debug("contract_seams: recorded closeout lookup failed", exc_info=True)
        return None
    return (row["block"] if row else None) or None


def tool_brief_refusal(tool: str, text, *, created_paths: tuple[str, ...] = ()) -> dict | None:
    """Refuse a tool call whose brief/task argument is not a complete okuro brief: the structured error, or None.

    ``created_paths`` are paths the TOOL creates itself (coding_agent_run's workdir): a brief naming one is not told
    it does not exist yet.
    """
    from okuro.sense.brief_contract import check_brief, render_template

    check = check_brief(text if isinstance(text, str) else "")
    created = {os.path.normpath(os.path.expanduser(p)) for p in created_paths if isinstance(p, str) and p.strip()}

    def _about_a_created_path(problem: str) -> bool:
        head, _, rest = problem.partition(": ")
        token = rest.split(" ", 1)[0]
        return (rest.endswith("does not exist; resolve and check every input before the spawn")
                and os.path.normpath(os.path.expanduser(token)) in created)

    problems = [p for p in check.problems if not _about_a_created_path(p)]
    if not (check.missing or problems or check.truncation):
        return None
    detail = [f"{tool} refused: its brief is not a complete okuro brief (KIND {check.kind or 'unknown'}). "
              "Nothing was started."]
    if check.missing:
        detail.append("Missing: " + ", ".join(check.missing))
    if problems:
        detail.append("Problems: " + "; ".join(problems))
    if check.truncation:
        detail.append("Looks cut off: " + "; ".join(check.truncation))
    detail.append("Write it as `FIELD:` lines (template below) and call again.")
    return {
        "error": "brief_incomplete",
        "detail": " ".join(detail),
        "missing": list(check.missing),
        "problems": problems,
        "truncation": list(check.truncation),
        "template": render_template(check.kind),
    }
