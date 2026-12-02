# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Context Relay saves — write, read and render a session checkpoint.
# index: imports | MARKER | def marker_line | def _decisions (whose word each is) |
#   def write_checkpoint | def get_checkpoint | def latest_checkpoint | def render_checkpoint
# AGENT_HEADER_END -->
"""Context Relay saves — the state an agent writes before its context compacts.

WHY THIS EXISTS. A long session's working state lived only in the context
window. Compaction replaced it with a lossy summary, and the only save okuro
asked for came AFTER the loss (the old PreCompact marker -> next-prompt
directive). A checkpoint is written ahead of the loss, when the provider hook
sees the context cross the save line, and the agent reloads it after the
compaction through ``bootstrap(resume=<id>)``.

KEYED BY THE NATIVE SESSION ID. The hook knows the provider's own session id
(Claude ``session_id``, Codex thread id, Antigravity ``conversationId``) and
hands it to the agent in the nudge. okuro's server-side session identity is
not used as the key: under the relay a Codex or agy MCP session cannot be
mapped to its transcript, and nested CLIs have been measured writing onto each
other's telemetry rows (memory cde44d54).

THE MARKER IS THE JOIN. The tool result carries :data:`MARKER` with the id and
the native session id. Every provider writes tool results into its transcript,
so the hook finds the checkpoint by reading the transcript — no MCP-side join.

EVERY DECISION SAYS WHOSE WORD IT IS (disaster guard P2, owner "all rec"
2026-11-28, report 899b2917). On 17 Nov the compaction summary wrote "They
approved the target design" and the checkpoint made that design the Goal; no
owner message approved it, and the resumed session built on it. A decision is
stored as ``{text, authority, owner_quote?}`` in okuro.sense.provenance's
vocabulary: a plain string is the agent's (``agent_proposal`` — nothing infers
the owner's word), ``owner_decision`` needs his verbatim words. The resume
renders the two apart, owner decisions through the same quote check every
store uses (okuro.sense.quote_check), agent decisions under "Agent assumptions
— NOT approved by the owner".
"""

from __future__ import annotations

import json
import logging
import re
import uuid

log = logging.getLogger(__name__)

#: Literal prefix the relay hooks search transcripts for.
MARKER = "RELAY-CHECKPOINT"
#: ``RELAY-CHECKPOINT ck-<hex12> session=<native id>``
MARKER_RE = re.compile(r"RELAY-CHECKPOINT (ck-[0-9a-f]{12}) session=([A-Za-z0-9_.:-]{1,128})")

_LIST_FIELDS = ("done", "open_threads", "decisions", "files", "owner_questions")
_TEXT_FIELDS = ("goal", "state", "next_step", "notes")
_REQUIRED = ("goal", "state", "next_step")
_NATIVE_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


def marker_line(checkpoint_id: str, native_session_id: str) -> str:
    return f"{MARKER} {checkpoint_id} session={native_session_id}"


def _clean_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    out = []
    for item in value:
        if isinstance(item, dict):
            # decisions may arrive as {decision, rationale}
            text = " — ".join(str(v) for v in item.values() if v)
        else:
            text = str(item)
        text = text.strip()
        if text:
            out.append(text)
    return out


def _decisions(value) -> list[dict]:
    """Decisions as ``{text, authority, owner_quote?}``; ValueError on a refused pair.

    A string, or a dict without ``authority``, is the agent's: ``agent_proposal``.
    ``owner_decision`` needs ``owner_quote`` (his words, verbatim, where/when);
    a quote on any other row is refused — it would read as his approval.
    """
    from okuro.sense import provenance

    if value is None:
        return []
    if isinstance(value, (str, dict)):
        value = [value]
    out: list[dict] = []
    for item in value:
        if isinstance(item, dict):
            authority, quote = provenance.normalize(item.get("authority"), item.get("owner_quote"))
            rest = {k: v for k, v in item.items() if k not in ("authority", "owner_quote")}
            text = " — ".join(str(v).strip() for v in rest.values() if v and str(v).strip())
        else:
            authority, quote, text = None, None, str(item).strip()
        if not text:
            continue
        authority = authority or provenance.infer(decision_shaped=True)
        why = provenance.refusal(authority, quote)
        if why:
            raise ValueError(f"decision {text[:60]!r}: {why}")
        row = {"text": text, "authority": authority}
        if quote:
            row["owner_quote"] = quote
        out.append(row)
    return out


def write_checkpoint(
    native_session_id: str,
    goal: str,
    state: str,
    next_step: str,
    provider: str = "unknown",
    project: str | None = None,
    context_tokens: int | None = None,
    done=None,
    open_threads=None,
    decisions=None,
    files=None,
    owner_questions=None,
    notes: str | None = None,
) -> str:
    """Store one checkpoint, supersede the session's previous one, return the reply.

    When ``project`` is given the session's progress row is updated in the same
    call (status ``implementing``, summary = ``state``), so one checkpoint is
    also the progress milestone — the agent does not owe a second call.
    """
    native = (native_session_id or "").strip()
    if not _NATIVE_RE.match(native):
        raise ValueError(
            "native_session_id is missing or malformed — copy it exactly from "
            "the relay note that asked for this checkpoint"
        )
    brief = {"goal": goal, "state": state, "next_step": next_step, "notes": notes}
    missing = [k for k in _REQUIRED if not (brief.get(k) or "").strip()]
    if missing:
        raise ValueError(f"checkpoint needs {', '.join(missing)}")
    brief = {k: (brief[k] or "").strip() for k in _TEXT_FIELDS if (brief.get(k) or "").strip()}
    for key, value in zip(_LIST_FIELDS, (done, open_threads, decisions, files, owner_questions)):
        cleaned = _decisions(value) if key == "decisions" else _clean_list(value)
        if cleaned:
            brief[key] = cleaned

    okuro_session_id = None
    try:
        from okuro.sense.session_state import get_session_state
        okuro_session_id = get_session_state().get("session_id")
    except Exception:
        pass

    from okuro.db import get_db
    db = get_db()
    previous = db.fetchone(
        "SELECT id FROM session_checkpoints WHERE native_session_id = ? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (native,),
    )
    checkpoint_id = f"ck-{uuid.uuid4().hex[:12]}"
    with db.write():
        db.execute(
            "INSERT INTO session_checkpoints (id, native_session_id, provider, "
            "okuro_session_id, project, context_tokens, brief_json, supersedes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (checkpoint_id, native, provider or "unknown", okuro_session_id,
             project, int(context_tokens) if context_tokens else None,
             json.dumps(brief, ensure_ascii=True),
             previous["id"] if previous else None),
        )

    lines = [marker_line(checkpoint_id, native) + " saved."]
    if previous:
        lines.append(f"It replaces {previous['id']}.")
    if project:
        try:
            from okuro.sense.progress import log_progress
            log_progress(
                project=project, status="implementing",
                summary=f"[checkpoint {checkpoint_id}] {brief['state']}"[:500],
                agent=provider or "unknown",
                next_steps=brief["next_step"][:500],
                files_touched=brief.get("files"),
            )
            lines.append(f"Progress row for {project} updated.")
        except Exception as exc:  # the checkpoint itself is already stored
            log.warning("checkpoint %s: progress update failed: %s", checkpoint_id, exc)
            lines.append(f"Progress row NOT updated ({exc}); the checkpoint is stored.")
    lines.append(
        "Keep working. If your context is compacted, reload with "
        f'bootstrap(..., resume="{checkpoint_id}").'
    )
    return "\n".join(lines)


def _row(row) -> dict | None:
    if not row:
        return None
    out = dict(row)
    try:
        out["brief"] = json.loads(out.pop("brief_json") or "{}")
    except (TypeError, ValueError):
        out["brief"] = {}
    return out


def get_checkpoint(checkpoint_id: str) -> dict | None:
    from okuro.db import get_db
    return _row(get_db().fetchone(
        "SELECT * FROM session_checkpoints WHERE id = ?", (checkpoint_id,)))


def latest_checkpoint(native_session_id: str) -> dict | None:
    from okuro.db import get_db
    return _row(get_db().fetchone(
        "SELECT * FROM session_checkpoints WHERE native_session_id = ? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (native_session_id,)))


_LABELS = (
    ("goal", "Goal"), ("state", "State when saved"), ("next_step", "Next step"),
    ("done", "Done"), ("open_threads", "Open threads"), ("decisions", "Decisions"),
    ("files", "Files, branches, worktrees"), ("owner_questions", "Waiting on the owner"),
    ("notes", "Notes"),
)


def _quote_status(cp: dict, quote: str) -> str:
    """found / not_found / unchecked for an owner quote, checked at resume time
    against the owner's own messages of the saving session (okuro.sense.quote_check)."""
    try:
        from okuro.db import get_db
        from okuro.sense import quote_check

        return quote_check.check_row(get_db(), quote, cp.get("okuro_session_id"),
                                     cp.get("created_at"))
    except Exception:  # noqa: BLE001 — unknown is "unchecked", never trusted
        return "unchecked"


def _decision_lines(cp: dict, value: list) -> tuple[list[str], list[str]]:
    """(owner lines, agent lines). A pre-P2 string decision is the agent's, unverified."""
    from okuro.sense import provenance

    owner, agent = [], []
    for d in value:
        if not isinstance(d, dict):
            agent.append(f"- {d} — {provenance.label(None)}")
            continue
        if d.get("authority") == "owner_decision":
            status = _quote_status(cp, d.get("owner_quote") or "")
            owner.append(f"- {d.get('text')} — "
                         f"{provenance.label('owner_decision', d.get('owner_quote'), status)}")
        else:
            agent.append(f"- {d.get('text')} — {provenance.label(d.get('authority'))}")
    return owner, agent


def render_checkpoint(cp: dict) -> str:
    """Markdown section appended to a resumed bootstrap packet."""
    brief = cp.get("brief") or {}
    head = (
        f"## Resume — checkpoint {cp['id']}\n"
        f"Saved {cp.get('created_at')} UTC by {cp.get('provider')}"
        + (f" at {cp['context_tokens']:,} tokens" if cp.get("context_tokens") else "")
        + (f" · project {cp['project']}" if cp.get("project") else "")
        + ".\nYour context was compacted. This checkpoint is the authoritative "
        "state; the compaction summary is secondary. Continue from **Next step**; "
        "do not redo **Done**. Only **Owner decisions** carry the owner's word.\n"
    )
    parts = [head]
    for key, label in _LABELS:
        value = brief.get(key)
        if not value:
            continue
        if key == "decisions":
            owner, agent = _decision_lines(cp, value if isinstance(value, list) else [value])
            if owner:
                parts.append("**Owner decisions (his words):**\n" + "\n".join(owner))
            if agent:
                parts.append("**Agent assumptions — NOT approved by the owner:**\n"
                             + "\n".join(agent))
        elif isinstance(value, list):
            parts.append(f"**{label}:**\n" + "\n".join(f"- {v}" for v in value))
        else:
            parts.append(f"**{label}:** {value}")
    return "\n\n".join(parts)
