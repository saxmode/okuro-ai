# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Artifacts — first-class storage for reports, evidence, and plans.
# index: imports | def _embed_text | def artifact_write | def artifact_get | def artifact_search | def artifact_list | def artifact_stats | def artifact_supersede | def artifact_evict | def artifact_delete
# AGENT_HEADER_END -->
"""Artifacts — first-class storage for reports, evidence, and plans.

Parallel to agent_memory. Agent memories are POINTERS (atomic facts,
<800 chars, rejected if they look like documents). Artifacts are the
correct shape for long attributable compositions: audit reports,
pentest protocols, evidence dumps, execution plans.

**What DOES NOT belong here — code.** Shell scripts, Python modules,
SQL migrations, templates, generated configs: those live in the
relevant git repo (okuro itself or the target project). Git has
versioning, diffing, review, and executable semantics; artifacts
has none of those. The `deliverable` kind was a category error in
the original 026 design and was removed in 027.

Embedding input is ``title + summary + first ~500 chars of body`` to
keep the relevance signal concentrated in the intro; full-body
embeddings dilute.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from okuro.clock import to_sql_bound
from okuro.sense.retrieval import candidate_pool, scoped_vec_search, vec_write

# Structural supersede exclusion — the FK twin of the confidence gate.
# artifact_supersede lowers a superseded row to confidence 0.1, and the read
# paths hide `confidence <= 0.1`. But the two can drift: a supersede whose
# confidence UPDATE never fired, or a target pointed at by a later insert,
# leaves the OLD row at full confidence and rendering as current (measured
# 2026-07-20: 3 such rows at confidence 0.8-0.95). agent_memory guards this
# with a structural filter (sense/memory.py _EXCLUDE_SUPERSEDED), not confidence
# alone; artifacts claimed to mirror it but only ever checked confidence. This
# closes that gap: a row anyone points at via supersedes is hidden regardless
# of its confidence. Column name varies by query (`id` vs `a.id`), so it is a
# format string.
_EXCLUDE_SUPERSEDED = (
    " AND {col} NOT IN "
    "(SELECT supersedes FROM artifacts WHERE supersedes IS NOT NULL AND supersedes != '')"
)


# Kinds with distinct lifecycle, consumer, AND supersession semantics:
#   report   = post-execution synthesis (audits, retros, research output)
#   evidence = raw captured output a report cites (logs, traces, probes)
#   plan     = pre-execution document (migration plans, design specs, ADRs);
#              superseded as scope shifts, closed when executed (034)
# Adding a new kind requires all three of those axes to differ — otherwise
# reuse an existing kind. `deliverable` was removed in 027 because code
# belongs in git. Schema CHECK enforces at the DB layer; this set mirrors
# at the python layer so the error surfaces early instead of as a cryptic
# SQLite CHECK failure.
_ALLOWED_KINDS = {"report", "evidence", "plan"}
_ALLOWED_AUDIENCES = {"user", "process", "agent"}
# partial = saved in parts, more sections to come; final = complete. Mirrors
# the artifact_status migration's CHECK (owner decision 2026-11-24, lesson 170):
# a long deliverable is a skeleton first, re-saved per section, then final.
_ALLOWED_STATUSES = {"partial", "final"}

# Whose word an artifact carries — migration 287 (owner decision 2026-11-27).
# The vocabulary, check and label live in okuro.sense.provenance, shared with
# every other store; this module only decides what an artifact infers.
from okuro.sense import provenance as _prov  # noqa: E402


def authority_refusal(arguments: dict) -> str | None:
    """The MCP-boundary requirement: an agent must SAY whose word it writes.

    Python callers (engine, reviewer, tailor) may omit it and get the honest
    inference in :func:`artifact_write`; an agent over MCP may not, because an
    agent is exactly the writer whose recommendation got read as the owner's.
    Returns the refusal text, or None when the call may proceed.
    """
    return _prov.required_refusal(arguments, what="artifact_write")


def _infer_authority(kind: str, source: Any) -> tuple[str, str | None]:
    """(authority, owner_quote) for a caller that did not say.

    A derived version keeps its source's provenance, quote included — the same
    rule R10 applies to audience and project. With no source, `evidence` rows
    are captured output by definition; everything else an agent or script
    wrote is its own proposal. Nothing in okuro writes on the owner's behalf
    (see :func:`_claims_owner`), so the inference never yields owner_decision.
    """
    if source is not None:
        src_auth = _col(source, "authority", 0)
        if src_auth in _prov.ALL:
            return src_auth, _col(source, "owner_quote", 1)
    return _prov.infer(decision_shaped=kind != "evidence"), None


def _col(row: Any, name: str, idx: int) -> Any:
    """One column of a row that may be a dict, a sqlite3.Row or a tuple."""
    if row is None:
        return None
    if isinstance(row, dict):
        return row.get(name)
    try:
        return row[name]
    except (IndexError, KeyError, TypeError):
        try:
            return row[idx]
        except (IndexError, TypeError):
            return None


def _derive_session_id() -> str | None:
    """The active okuro telemetry session, or None outside one (as memory.py)."""
    try:
        from okuro.sense.session_state import current_audit_session_id

        return current_audit_session_id()
    except Exception:  # noqa: BLE001 — provenance must never fail a write
        return None

# Authors whose artifacts are machine/pipeline output, not user deliverables.
# Kept in sync with migration 077's backfill — one rule, both places (DP10).
_AGENT_AUTHORS = {"compressor"}
# ROCK-SOLID v5 P5.3 — authors whose writes are MACHINERY, not deliverables.
#
# The plan asked to "default machine-shaped authors to process". Measured
# against the real store before implementing it, that rule is unsound: the
# artifacts actually in there are authored by `claude-code/fable-5`,
# `claude-code/opus-5`, `rock-solid-mappers-opus`, `orch-researcher`,
# `visual-communication-expert` — every one machine-shaped, and every one a
# genuine user-facing report. `created_by` names the AGENT, and agents write
# both traces and deliverables; it does not distinguish stream. A
# shape-based default would have demoted nearly every deliverable in the
# store, including the ones the P5.1 preview detector now looks for.
#
# So this stays an explicit allowlist, extended with the internal writers
# found in the codebase rather than guessed at. Each is a named call site
# that emits bookkeeping: verdicts, traces, prompts, escalations.
_PROCESS_AUTHORS = {
    "reviewer-autofix", "critic", "scorer",
    "phase-summarizer", "documenter", "workforce-reviewer",
    # Engine + reviewer machinery (P5.3).
    "reviewer-pipeline", "dispatcher_streaming", "engine-phase-gate",
    "orchestrator-detector", "dispatcher.build_role_prompt",
    "bootstrap.assembler", "roles_get.mcp", "capability_gap.escalate",
}


# An author string made only of owner words claims the OWNER wrote the row.
# Nothing in okuro writes artifacts on the owner's behalf: the web UI has no
# artifact-body edit path, so every write arrives from an agent or a script.
# Found 2026-11-12: a test script stamped its simulated edit "owner-edit", and
# the version history then said the owner had edited a deliverable he never
# touched. Agents may still MENTION the owner ("owner via survey; stored by
# driver", "claude-code (session with the owner)") — only an author string
# that names nobody else is refused.
_OWNER_WORDS = {"owner", "user", "human", "me", "myself"}
_OWNER_FILLER = {"edit", "edited", "edits", "write", "written", "wrote", "by", "the",
                 "change", "changed", "update", "updated", "manual", "ui", "web"}


def _claims_owner(created_by: str | None) -> bool:
    """True when ``created_by`` names the owner and nobody else."""
    import re
    words = [w for w in re.split(r"[^a-z0-9]+", (created_by or "").lower()) if w]
    return (bool(words) and any(w in _OWNER_WORDS for w in words)
            and all(w in _OWNER_WORDS or w in _OWNER_FILLER for w in words))


def _is_ac_evidence_title(title: str | None) -> bool:
    """True for the reviewer-evidence title the M3 contract reserves.

    Matches the terminal phrase rather than the whole shape, because the
    contract's `"<subtask> — AC evidence"` has a free-text subtask segment
    and observed titles vary in the separator ("1.1 — name — AC evidence").
    """
    return (title or "").strip().lower().endswith("ac evidence")


def _infer_audience(created_by: str | None, kind: str, title: str) -> str:
    """Which communication stream this artifact belongs to when the caller
    didn't say.

    Conservative BY DESIGN, and P5.3 keeps it that way after measuring: only
    demote KNOWN machine authors, never machine-SHAPED ones. Getting this
    wrong in the demoting direction is the worse failure — a deliverable
    filed as `process` disappears from the artifacts tab and from the preview
    proposer, while a trace filed as `user` is merely noise the reader can
    see and ignore.

    The caller passing `audience=` explicitly always wins over this.
    """
    cb = (created_by or "").strip()
    if cb in _AGENT_AUTHORS or (kind == "plan" and (title or "").startswith("Decision trace")):
        return "agent"
    if cb in _PROCESS_AUTHORS:
        return "process"
    # The AC-evidence artifact of the M3 evidentiary contract.
    #
    # Found live 2026-08-01: an AC-evidence artifact — grep commands, byte
    # counts, "0 matches" tables — was DELIVERED to a customer board member
    # through Stream C. The contract in dispatcher.py prescribes BOTH
    # `audience="agent"` AND `title="<subtask> — AC evidence"` in the same
    # prompt block. The subagent honoured the title and omitted the audience,
    # so this function defaulted it to "user".
    #
    # That is discipline where a mechanism belongs: the contract asked, and
    # nothing enforced. The title is prescribed by the same contract as the
    # audience, so it is a reliable stand-in when the audience is absent —
    # and this function is the single place that decides audience when the
    # caller did not, so fixing it here reaches the delivery fan-out, the
    # preview proposer and the artifacts tab at once rather than one filter
    # at a time.
    #
    # An explicit `audience=` from the caller still wins, per the docstring.
    # A genuine user deliverable whose title ends in "AC evidence" would be
    # demoted — accepted, because that title is reserved by the contract.
    if _is_ac_evidence_title(title):
        return "agent"
    return "user"
_EMBED_BODY_PREFIX_CHARS = 500


def _embed_text(title: str, summary: str | None, body: str | None) -> str:
    """Compose the text used for the vector embedding.

    Only the intro of ``body`` is included — relevance signal lives in
    the title + summary + first few hundred chars. Full-body embedding
    dilutes similarity across large artifacts.
    """
    parts: list[str] = [title.strip()]
    if summary and summary.strip():
        parts.append(summary.strip())
    if body:
        snippet = body[:_EMBED_BODY_PREFIX_CHARS].strip()
        if snippet:
            parts.append(snippet)
    return "\n\n".join(parts)


def _vec_bytes(text: str) -> bytes | None:
    """Embed a DOCUMENT and return float32 bytes, or None if embedding fails.

    Documents embed raw. Retrieval queries must NOT use this — see
    :func:`_query_vec_bytes`.
    """
    try:
        from okuro.embed.client import embed_one, to_bytes
        return to_bytes(embed_one(text))
    except Exception:
        return None


def _query_vec_bytes(text: str) -> bytes | None:
    """Embed a retrieval QUERY (asymmetric) and return float32 bytes.

    Qwen3-Embedding is instruction-tuned: a query must be wrapped while
    documents stay raw. Sharing one raw helper across both sides
    collapses discrimination (embed/client.py:255-266).
    """
    try:
        from okuro.embed.client import embed_query, to_bytes
        return to_bytes(embed_query(text))
    except Exception:
        return None


def _row_to_dict(row: dict) -> dict:
    """Parse JSON columns on a raw artifact row."""
    out = dict(row)
    refs = out.get("memory_refs")
    if isinstance(refs, str):
        try:
            out["memory_refs"] = json.loads(refs) if refs else []
        except (TypeError, ValueError):
            out["memory_refs"] = []
    return out


# ---------------------------------------------------------------------------
# write
# ---------------------------------------------------------------------------

#: Writers whose rows are engine-generated stand-ins, not authored work —
#: they never auto-supersede an authored row (F2).
_GENERATED_CREATORS = frozenset({"okuro-job-step"})


def artifact_write(
    *,
    kind: str,
    title: str,
    summary: str | None = None,
    body: str | None = None,
    body_blob: bytes | None = None,
    media_type: str | None = None,
    project: str | None = None,
    parent_id: str | None = None,
    supersedes: str | None = None,
    memory_refs: list[str] | None = None,
    confidence: float = 0.8,
    created_by: str | None = None,
    audience: str | None = None,
    artifact_id: str | None = None,
    task_id: str | None = None,
    subtask_id: str | None = None,
    dispatch_epoch: str | None = None,
    images: list[dict] | None = None,
    status: str = "final",
    authority: str | None = None,
    owner_quote: str | None = None,
    session_id: str | None = None,
) -> str:
    """Store an artifact. Returns the artifact id (str).

    ``authority`` — whose word the row carries (migration 287):
    ``owner_decision`` (needs ``owner_quote``, the owner's own words),
    ``agent_proposal`` or ``evidence``. Required over MCP
    (:func:`authority_refusal`); a Python caller that omits it gets
    :func:`_infer_authority`. ``session_id`` defaults to the active okuro
    session and is not on the MCP schema — an agent cannot know its own
    telemetry id, and an asserted one would be a claim, not a fact.

    ``status`` — ``final`` (default) or ``partial``. A long deliverable is
    written in parts: a skeleton saved as ``partial``, re-saved with
    ``supersedes=<previous id>`` as each section lands, ``final`` when done.
    A session that dies mid-document then leaves its finished sections.

    ``images`` — the image files this artifact shows, each
    ``{path, source, caption?, viewport?, theme?, git_sha?, taken_at?}``.
    They go to okuro's image store (``okuro.sense.artifact_images``) and the
    body places them with ``![caption](image:N)``. A body that links a local
    image file is REFUSED: a path is not a reference that survives.

    ``task_id`` / ``subtask_id`` route Stream B (user-facing subagent
    deliverables) into ``artifacts`` instead of disk .md. ArtifactsViewer
    queries via ``artifact_list(task_id=…)``. No FK — orchestrator state
    is JSON-on-disk.

    ``dispatch_epoch`` (C12) — ISO timestamp of the dispatch generation
    the writer believes it belongs to. When supplied, the row is
    silently superseded on insert (confidence=0.1) if a later supersede
    sweep already happened for the same ``(task_id, subtask_id)`` —
    closes the V7 race where a prior-retry subagent's MCP write lands
    AFTER ``artifact_supersede_subtask`` has run and the new row would
    otherwise read as current truth to the next M3 reviewer. The
    engine advances the epoch implicitly via ``artifact_supersede_subtask``;
    direct callers without a dispatch_epoch (legacy / non-engine
    writers) keep the historical behaviour.
    """
    if kind not in _ALLOWED_KINDS:
        hint = (
            "Code (shell scripts, Python, SQL, templates) belongs in a git repo "
            "(okuro/scripts, okuro/src, your project). `deliverable` was removed "
            "in migration 027 because it created overlap with git. "
            if kind == "deliverable"
            else ""
        )
        return (
            f"REJECTED: kind={kind!r} is not one of {sorted(_ALLOWED_KINDS)}. "
            f"{hint}"
            "Artifacts classify only synthesized work product: "
            "report=narrative (audit/pentest/retro), "
            "evidence=raw captured output a report cites (probe logs, traces), "
            "plan=pre-execution document (migration plan, design spec, ADR)."
        )
    if not title or not title.strip():
        return "REJECTED: title is required (min 3 chars after trim)."
    status = (status or "final").strip().lower()
    if status not in _ALLOWED_STATUSES:
        return (
            f"REJECTED: status={status!r} is not one of {sorted(_ALLOWED_STATUSES)}. "
            "partial = saved in parts, more sections to come; final = complete."
        )
    if _claims_owner(created_by):
        return (
            f"REJECTED: created_by={created_by!r} names the owner as the author. "
            "Artifacts are written by agents and scripts; name the real writer "
            "(agent, session, script), e.g. 'claude-code (test edit, session X)'."
        )
    authority, owner_quote = _prov.normalize(authority, owner_quote)
    refused = _prov.refusal(authority, owner_quote)
    if refused:
        return refused

    from okuro.db import get_db

    db = get_db()
    aid = artifact_id or str(uuid.uuid4())

    # Images first, outside the row's transaction: a refused image or a local
    # file link rejects the whole write before anything lands.
    from okuro.sense.artifact_images import ImageError, prepare_body

    try:
        body, _image_ids = prepare_body(body, images, aid)
    except ImageError as exc:
        return f"REJECTED: {exc}"

    refs_json = json.dumps(list(memory_refs) if memory_refs else [])

    embed_input = _embed_text(title, summary, body)
    vec_bytes = _vec_bytes(embed_input) if embed_input else None

    with db.write():
        # R10 — a version's identity is (task, subtask, kind, AUDIENCE), and a
        # derived version inherits its source's audience and project. Decided
        # BEFORE the slot lookup below. The slot used to ignore audience, so a
        # subtask's AC evidence and its user deliverable retired each other by
        # write order, and derived writes (reviewer autofix, tailor) dropped
        # the source's audience or project — the deliverable left the User tab
        # or its project's listings (system map 2026-09-27).
        source = None
        if supersedes:
            source = db.fetchone(
                "SELECT audience, project FROM artifacts WHERE id = ?", (supersedes,))
        aud = (audience or "").strip().lower()
        if aud not in _ALLOWED_AUDIENCES:
            inherited = (source["audience"] if isinstance(source, dict)
                         else (source[0] if source else None))
            aud = (inherited if inherited in _ALLOWED_AUDIENCES
                   else _infer_audience(created_by, kind, title))

        # Provenance, decided at the same point and by the same rule as
        # audience: explicit wins, a derived version inherits its source.
        quote_status = quote_session_id = None
        if authority is None:
            prov = (db.fetchone(
                "SELECT authority, owner_quote, quote_status, quote_session_id "
                "FROM artifacts WHERE id = ?",
                (supersedes,)) if supersedes else None)
            authority, owner_quote = _infer_authority(kind, prov)
            if owner_quote and prov is not None:
                # A derived version keeps where his words were said (and what
                # the check found there), not where the copy is written.
                quote_status = _col(prov, "quote_status", 2) or "unchecked"
                quote_session_id = _col(prov, "quote_session_id", 3)
        if session_id is None:
            session_id = _derive_session_id()
        if owner_quote and quote_status is None:
            quote_status, quote_session_id = _prov.initial_quote_status(owner_quote), session_id
        # Only the owner's words retire what the owner endorsed (a derived
        # version inherits his authority above, so tailors and autofix pass).
        if supersedes:
            old = db.fetchone("SELECT authority FROM artifacts WHERE id = ?", (supersedes,))
            refused = _prov.retire_refusal(_col(old, "authority", 0), authority,
                                           what=f"artifact {supersedes[:8]}")
            if refused:
                return refused

        # Inherit the project when the caller did not name one. 2278 of the
        # 2287 untagged artifacts measured 2026-08-07 carried a task_id, so the
        # attribution was present at write time and simply never read.
        from okuro.sense.progress import resolve_write_project

        project = resolve_write_project(db, project, task_id=task_id)

        # Wave-5 G13 — supersede-on-conflict for orchestrator artifacts.
        # When two writes target the same (task_id, subtask_id, kind)
        # logical slot — typical causes: parallel calls, retried subagent
        # that already shipped before kill, double-finalize race —
        # automatically mark the older row as superseded (confidence=0.1)
        # and link the new row to it. Without this _has_brain_artifact
        # passes wrongly with limit=1, ArtifactsViewer renders both, and
        # cortex returns duplicates → contract drift.
        if (task_id and subtask_id and not supersedes
                and kind in ("report", "evidence", "plan")):
            # F2 = A (owner 2026-10-10) — an engine-GENERATED stub (the job
            # step's summary or wrapper) is never a newer version of a
            # document an author wrote: it may only retire an earlier stub
            # of its own kind. MEASURED task-20261004-090903: the job step's
            # summary auto-superseded the research report the job's agent
            # wrote on the same step, and the report left the User tab.
            generated = (created_by or "") in _GENERATED_CREATORS
            existing = db.fetchone(
                """SELECT id, project FROM artifacts
                       WHERE task_id = ? AND subtask_id = ? AND kind = ?
                         AND audience = ? AND confidence > 0.1
                         AND """ + _prov.NOT_OWNER_ENDORSED
                + (" AND created_by = ?" if generated else "")
                + """
                       ORDER BY created_at DESC LIMIT 1""",
                (task_id, subtask_id, kind, aud) + ((created_by,) if generated else ()),
            )
            if existing:
                old_id = existing[0] if not isinstance(existing, dict) else existing.get("id")
                if old_id:
                    db.execute(
                        "UPDATE artifacts SET confidence = 0.1 WHERE id = ?",
                        (old_id,),
                    )
                    supersedes = old_id
                    source = existing

        # A version keeps its source's project when neither the caller nor
        # the task named one (the tailored head used to land project=NULL).
        if not project and source:
            project = (source.get("project") if isinstance(source, dict)
                       else (source[-1] if len(source) > 1 else None)) or None
        if project:
            from okuro.sense.progress import _ensure_project
            _ensure_project(db, project)

        if supersedes:
            db.execute(
                "UPDATE artifacts SET confidence = 0.1 WHERE id = ?",
                (supersedes,),
            )

        # C12 — write-epoch fence. A writer whose dispatch generation began
        # BEFORE the engine's last sweep of this (task_id, subtask_id) is a
        # straggler from a prior attempt: its row lands at confidence=0.1 so
        # the next reviewer pass and ``artifact_list(include_superseded=
        # False)`` skip it. The sweep time is the engine's own stamp
        # (subtask_sweeps, migration 194) — never inferred from updated_at,
        # which this writer's own supersede above has just bumped.
        if (dispatch_epoch and task_id and subtask_id
                and swept_after_epoch(db, task_id, subtask_id, dispatch_epoch)):
            confidence = 0.1

        db.execute(
            """INSERT INTO artifacts (
                    id, kind, title, summary, body, body_blob, media_type,
                    project, created_by, parent_id, supersedes, memory_refs,
                    confidence, task_id, subtask_id, audience, status,
                    authority, owner_quote, session_id,
                    quote_status, quote_session_id
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                aid, kind, title.strip(), summary, body, body_blob, media_type,
                project, created_by, parent_id, supersedes, refs_json, confidence,
                task_id, subtask_id, aud, status,
                authority, owner_quote, session_id,
                quote_status, quote_session_id,
            ),
        )

        if vec_bytes is not None:
            try:
                # `project` rides along as the partition value so a scoped
                # search can filter inside the KNN scan. A row written
                # without it is indexed and unreachable — see retrieval.py.
                vec_write(
                    db, "vec_artifacts", aid, vec_bytes,
                    partition=("project", project),
                )
            except Exception:
                pass

    if supersedes:
        # a flow linking the replaced version hears of it on its live feed
        # (flow_designer/sync.py) — the same channel as its own saves.
        # After the write transaction: the notice opens one of its own.
        from okuro.flow_designer.sync import notify_artifact_changed

        notify_artifact_changed(supersedes, aid, origin=f"artifact:{created_by or 'agent'}")

    return aid


# ---------------------------------------------------------------------------
# get
# ---------------------------------------------------------------------------

class ArtifactRefused(ValueError):
    """``artifact_write`` refused the row. ``str(exc)`` is the REJECTED reason."""


def artifact_write_strict(**kw: Any) -> str:
    """``artifact_write`` for PROGRAMMATIC callers: raises instead of returning
    a refusal string.

    ``artifact_write`` answers agents over MCP, where a "REJECTED: …" string
    is the right reply. Code that stores the returned value as an id is a
    different caller: measured 2026-10-12, a markdown upload with a local
    image link landed ``files.artifact_id = "REJECTED: …"`` with status ok.
    Route every code path that keeps the id through here.
    """
    out = artifact_write(**kw)
    if not isinstance(out, str) or out.startswith("REJECTED"):
        raise ArtifactRefused(str(out))
    return out


def artifact_get(artifact_id: str, include_body: bool = True) -> dict | None:
    """Fetch a single artifact by id. Returns None if missing.

    ``audience`` is in the select list deliberately. It was absent until
    2026-08-01, so every caller checking an artifact's audience through THIS
    function saw ``None`` while ``artifact_list`` returned the real value —
    and ``None`` is indistinguishable from "not addressed to anyone". Found
    while diagnosing a delivery that reached a person it should not have;
    the missing column briefly made the wrong diagnosis look right.
    """
    from okuro.db import get_db

    db = get_db()
    cols = (
        "id, kind, title, summary, body, media_type, project, created_at, "
        "updated_at, created_by, parent_id, supersedes, memory_refs, "
        "confidence, task_id, subtask_id, audience, status, "
        "authority, owner_quote, session_id, quote_status"
    )
    if not include_body:
        cols = cols.replace("body, ", "")

    row = db.fetchone(
        f"SELECT {cols} FROM artifacts WHERE id = ?",
        (artifact_id,),
    )
    if row is None:
        # A SHORT ID IS HOW OKURO PRINTS AN ARTIFACT EVERYWHERE ELSE — role
        # references, memory bodies and reports all cite the 8-char head of
        # the uuid, and until 2026-11-19 every one of those citations answered
        # "not found" here while `read_memory(memory_id=...)` resolved the same
        # shape for memories. A UNIQUE prefix now resolves; an ambiguous one
        # still misses (see `artifact_id_candidates` for the explicit answer).
        # Read path only: supersede and delete keep exact ids on purpose.
        hits = artifact_id_candidates(artifact_id, limit=2)
        if len(hits) == 1:
            row = db.fetchone(
                f"SELECT {cols} FROM artifacts WHERE id = ?",
                (hits[0],),
            )
    return _row_to_dict(row) if row else None


#: The shortest prefix a lookup will expand — the length okuro prints.
ARTIFACT_ID_MIN_PREFIX = 8
_ID_CHARS = frozenset("0123456789abcdef-")


def artifact_id_candidates(prefix: str, limit: int = 6) -> list[str]:
    """Full ids that start with ``prefix`` (≥ 8 chars, uuid alphabet only).

    The alphabet check is also what makes the ``LIKE`` safe: a uuid prefix
    can carry neither ``%`` nor ``_``. Anything else returns ``[]``.
    """
    from okuro.db import get_db

    p = (prefix or "").strip().lower()
    if len(p) < ARTIFACT_ID_MIN_PREFIX or not set(p) <= _ID_CHARS:
        return []
    rows = get_db().fetchall(
        "SELECT id FROM artifacts WHERE id LIKE ? || '%' ORDER BY id LIMIT ?",
        (p, int(limit)),
    )
    return [r["id"] for r in rows]


# ---------------------------------------------------------------------------
# search (semantic) + list (filter)
# ---------------------------------------------------------------------------

def artifact_search(
    query: str,
    *,
    kind: str | None = None,
    project: str | None = None,
    parent_id: str | None = None,
    limit: int = 10,
    min_confidence: float = 0.0,
    audience: str | None = None,
    include_superseded: bool = False,
) -> list[dict]:
    """Semantic search over artifacts. Falls back to empty when embedding fails.

    ``include_superseded=False`` (default) drops rows with confidence
    <= 0.1 — the threshold ``artifact_supersede`` stamps. Without it a
    superseded artifact competes with, and can outrank, the very row
    that replaced it. This mirrors ``read_memory``'s _EXCLUDE_SUPERSEDED
    (sense/memory.py:848); the two sibling stores had diverged.

    ``audience`` filters to 'user' / 'agent' / 'process'.
    """
    from okuro.db import get_db


    db = get_db()
    vec = _query_vec_bytes(query)
    if vec is None:
        return []

    # Every narrowing below (project / kind / audience / confidence /
    # supersede) runs AFTER this scan, so the pool must carry headroom for
    # what they will discard. `limit * 3` did not: at limit=2 it asked for six
    # store-wide neighbours and a project filter emptied all six, which is how
    # a handover written 90 seconds earlier read as "never written". See
    # sense/retrieval.py.
    scoped = bool(project or kind or audience or parent_id
                  or not include_superseded)
    matches = scoped_vec_search(
        db, "vec_artifacts", vec,
        limit=candidate_pool(limit, scoped=scoped),
        partition=("project", project) if project else None,
    )
    if not matches:
        return []

    order = {m["id"]: (i, 1 - m["distance"]) for i, m in enumerate(matches)}
    ids = list(order.keys())
    placeholders = ", ".join("?" * len(ids))

    sql = (
        "SELECT id, kind, title, summary, project, created_at, updated_at, "
        "parent_id, supersedes, confidence, task_id, subtask_id, status, "
        "created_by, authority, owner_quote, session_id, quote_status, "
        # The host conversation the writing session ran in (migration 086):
        # a conversation's subagents and follow-on sessions share it, so it
        # groups one conversation as one source.
        "(SELECT s.provider_session_id FROM sessions s "
        " WHERE s.session_id = artifacts.session_id) AS conversation_id "
        f"FROM artifacts WHERE id IN ({placeholders}) AND confidence >= ?"
    )
    params: list[Any] = [*ids, min_confidence]
    if kind:
        sql += " AND kind = ?"
        params.append(kind)
    if project:
        sql += " AND project = ?"
        params.append(project)
    if parent_id:
        sql += " AND parent_id = ?"
        params.append(parent_id)
    if audience:
        sql += " AND audience = ?"
        params.append(audience)
    if not include_superseded:
        sql += " AND confidence > 0.1" + _EXCLUDE_SUPERSEDED.format(col="id")

    rows = db.fetchall(sql, tuple(params))
    enriched = []
    for r in rows:
        d = _row_to_dict(r)
        d["relevance"] = order[r["id"]][1]
        enriched.append(d)
    enriched.sort(key=lambda d: order[d["id"]][0])
    return _flag_same_source(enriched[:limit])


def _source_key(row: dict) -> str | None:
    """What one result shares with another when both came from one writer.

    An orchestrated task is one source across its subtasks (one brief, one
    run). An interactive write is its HOST CONVERSATION when okuro knows it
    (sessions.provider_session_id): in-process subagents and follow-on
    sessions share their parent's connection and so its conversation id —
    measured need 2026-11-27, three researcher reports from one conversation
    read as three sources. Otherwise the okuro session. Rows written before
    migration 287 carry none of these and are never grouped — a guess at a
    shared source would be a claim, not a measurement.
    """
    if row.get("task_id"):
        return f"task:{row['task_id']}"
    if row.get("conversation_id"):
        return f"conversation:{row['conversation_id']}"
    if row.get("session_id"):
        return f"session:{row['session_id']}"
    return None


def _flag_same_source(rows: list[dict]) -> list[dict]:
    """Mark results that share a source: ``same_source_as`` = the 1-based
    ranks of the OTHER results from the same task or session.

    Measured 2026-11-27: three reports from one conversation filled the top
    five of an approval question, and two models read their agreement as
    corroboration. They were one voice. The flag lets a reader count sources
    instead of hits. Only set when there is a match, so a lone row stays as
    it was.
    """
    ranks: dict[str, list[int]] = {}
    for i, row in enumerate(rows, start=1):
        key = _source_key(row)
        if key:
            ranks.setdefault(key, []).append(i)
    for i, row in enumerate(rows, start=1):
        key = _source_key(row)
        others = [r for r in ranks.get(key, []) if r != i] if key else []
        if others:
            row["same_source_as"] = others
    return rows


def artifact_list(
    *,
    kind: str | None = None,
    project: str | None = None,
    parent_id: str | None = None,
    task_id: str | None = None,
    subtask_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
    order: str = "created_at_desc",
    include_superseded: bool = True,
    audience: str | None = None,
    created_after: str | None = None,
    created_before: str | None = None,
) -> list[dict]:
    """List artifacts with filters. Does not return body/body_blob.

    ``created_after`` / ``created_before`` (ISO dates or datetimes,
    inclusive of ``created_after``, exclusive of ``created_before``) and
    ``offset`` exist because without them a mid-store window was
    STRUCTURALLY UNREACHABLE. Measured 2026-07-29: an audit of the
    2026-05-10..07-17 blind window could page 50 rows from the newest end
    (reaching back only to 07-27) and 50 from the oldest end (stopping at
    05-29 with a kind filter), and had no way to address anything between.
    It reported "in-window report and evidence artifacts are entirely
    unenumerated — a tool limitation, not a time limitation".

    An observability gap in the sanctioned path is not neutral: the agent
    either reports the hole (best case, and what happened) or reaches for
    raw SQL, which the store hook correctly refuses. Either way the
    measurement does not get made.

    ``task_id`` / ``subtask_id`` filter Stream B subagent deliverables.
    ArtifactsViewer reads via ``task_id`` to render the per-task panel
    that previously walked ``tasks/{id}/artifacts/`` on disk.

    ``include_superseded=False`` filters out rows with confidence <= 0.1
    — the same threshold ``artifact_supersede`` uses. The M3 reviewer
    passes False so it never reads prior-loop deliverables as truth
    (audit gap from docs/audit-2026-05-26/03-m3-review-loop.md fix
    applied at the systemic layer, not as a per-task heuristic).
    Default True preserves backward compat for the ArtifactsViewer +
    audit trails.
    """
    from okuro.db import get_db

    db = get_db()
    # Project length(body) + length(body_blob) so the UI can show real
    # sizes without fetching the body itself. SQLite length() on NULL
    # returns NULL — coalesce so the sum is always an integer.
    sql = (
        "SELECT id, kind, title, summary, project, created_at, updated_at, "
        "parent_id, supersedes, confidence, media_type, task_id, subtask_id, "
        "created_by, audience, status, authority, owner_quote, session_id, quote_status, "
        "COALESCE(length(body), 0) + COALESCE(length(body_blob), 0) AS body_len "
        "FROM artifacts WHERE 1 = 1"
    )
    params: list[Any] = []
    if kind:
        sql += " AND kind = ?"
        params.append(kind)
    if project:
        sql += " AND project = ?"
        params.append(project)
    if parent_id:
        sql += " AND parent_id = ?"
        params.append(parent_id)
    if task_id:
        sql += " AND task_id = ?"
        params.append(task_id)
    if subtask_id:
        sql += " AND subtask_id = ?"
        params.append(subtask_id)
    if not include_superseded:
        sql += " AND confidence > 0.1" + _EXCLUDE_SUPERSEDED.format(col="id")
    if audience:
        sql += " AND audience = ?"
        params.append(audience)
    # Bounds compare as INSTANTS, never as raw strings (okuro.clock.to_sql_bound).
    if created_after:
        sql += " AND datetime(created_at) >= ?"
        params.append(to_sql_bound(created_after, name="created_after"))
    if created_before:
        sql += " AND datetime(created_at) < ?"
        params.append(to_sql_bound(created_before, name="created_before"))

    # ``created_at`` DEFAULTS TO datetime('now') — WHOLE SECONDS. Two
    # artifacts written in the same second tie, and SQLite then returns
    # them in whatever order it likes, so "the newest" was not a
    # well-defined answer for any caller. ``rowid`` is insertion order and
    # breaks the tie the way a reader means it. Non-tied rows are
    # unaffected, so no existing ordering changes.
    order_clause = {
        "created_at_desc": " ORDER BY created_at DESC, rowid DESC",
        "created_at_asc":  " ORDER BY created_at ASC, rowid ASC",
        "updated_at_desc": " ORDER BY updated_at DESC",
        "confidence_desc": " ORDER BY confidence DESC, created_at DESC",
    }.get(order, " ORDER BY created_at DESC")

    sql += order_clause + " LIMIT ? OFFSET ?"
    params.append(limit)
    params.append(max(0, int(offset or 0)))

    rows = db.fetchall(sql, tuple(params))
    return [_row_to_dict(r) for r in rows]


def artifact_stats(
    *,
    group_by: str = "week",
    since: str | None = None,
    until: str | None = None,
    project: str | None = None,
    kind: str | None = None,
) -> dict:
    """Creation counts per period, split active vs superseded. READ-ONLY.

    The aggregate half of the same gap ``artifact_list``'s date window
    closes. Paging a nine-week window one 50-row page at a time answers
    "which artifacts" but not "how many, and how many of them were later
    retracted" — and the second question is the one an audit of a blind
    window actually asks.

    ``group_by``: "day" | "week" | "month". Weeks are ISO-ish
    (``strftime('%Y-W%W')``); the grouping key is returned verbatim so a
    caller never has to re-derive it. ``since`` is inclusive, ``until``
    exclusive, both ISO strings.

    Superseded is the same threshold every other artifact surface uses:
    confidence <= 0.1, as set by ``artifact_supersede``.
    """
    from okuro.db import get_db

    fmt = {
        "day": "%Y-%m-%d",
        "week": "%Y-W%W",
        "month": "%Y-%m",
    }.get(group_by)
    if fmt is None:
        raise ValueError(
            f"group_by must be day|week|month, got {group_by!r}"
        )

    sql = (
        f"SELECT strftime('{fmt}', created_at) AS period, "
        "COUNT(*) AS total, "
        "SUM(CASE WHEN confidence <= 0.1 THEN 1 ELSE 0 END) AS superseded, "
        "SUM(CASE WHEN confidence > 0.1 THEN 1 ELSE 0 END) AS active "
        "FROM artifacts WHERE 1 = 1"
    )
    params: list[Any] = []
    if since:
        sql += " AND datetime(created_at) >= ?"
        params.append(to_sql_bound(since, name="since"))
    if until:
        sql += " AND datetime(created_at) < ?"
        params.append(to_sql_bound(until, name="until"))
    if project:
        sql += " AND project = ?"
        params.append(project)
    if kind:
        sql += " AND kind = ?"
        params.append(kind)
    sql += " GROUP BY period ORDER BY period ASC"

    rows = [dict(r) for r in get_db().fetchall(sql, tuple(params))]
    return {
        "group_by": group_by,
        "since": since,
        "until": until,
        "project": project,
        "kind": kind,
        "periods": rows,
        "total": sum(r["total"] for r in rows),
        "active": sum(r["active"] for r in rows),
        "superseded": sum(r["superseded"] for r in rows),
    }


# ---------------------------------------------------------------------------
# supersede + delete
# ---------------------------------------------------------------------------

def stamp_sweep(db, task_id: str, subtask_id: str) -> None:
    """Record that the engine swept this subtask NOW (C12 watermark).

    Called inside the caller's write transaction by the two sweep functions —
    ``artifact_supersede_subtask`` and ``supersede_role_handovers_for_subtask``
    — and by nothing else, so the stamp means exactly "a new dispatch
    generation starts after this". Best-effort: a store without migration 194
    keeps the sweep itself working and the fence simply stays open.
    """
    try:
        db.execute(
            "INSERT INTO subtask_sweeps (task_id, subtask_id, swept_at) "
            "VALUES (?, ?, datetime('now')) "
            "ON CONFLICT(task_id, subtask_id) DO UPDATE SET swept_at = excluded.swept_at",
            (task_id, subtask_id),
        )
    except Exception as exc:  # noqa: BLE001 — never block the sweep
        import logging

        logging.getLogger(__name__).warning(
            "C12: could not stamp sweep for %s/%s: %s", task_id, subtask_id, exc)


def swept_after_epoch(db, task_id: str, subtask_id: str, dispatch_epoch: str) -> bool:
    """True when the engine swept this subtask AFTER ``dispatch_epoch``.

    Compared as instants: the column through SQL ``datetime()`` and the epoch
    through :func:`okuro.clock.to_sql_utc` (the epoch is a Python isoformat
    with 'T', the stamp SQLite's space form — as strings they do not order).
    False on any failure: the fence must never block a write.
    """
    try:
        from okuro.clock import to_sql_utc

        epoch = to_sql_utc(dispatch_epoch)
        if not epoch:
            return False
        row = db.fetchone(
            "SELECT 1 FROM subtask_sweeps WHERE task_id = ? AND subtask_id = ? "
            "AND datetime(swept_at) > ?",
            (task_id, subtask_id, epoch),
        )
        return bool(row)
    except Exception:  # noqa: BLE001 — defence in depth, see docstring
        return False


def artifact_supersede_subtask(task_id: str, subtask_id: str) -> int:
    """Mark every active artifact for ``(task_id, subtask_id)`` as
    superseded by dropping its confidence to 0.1.

    Called by the engine when a subtask is reset via the M3 retry path
    (`reviewer/pipeline.py::rerun_subtasks_from_verdict`). Without this,
    the brain-canonical reviewer accumulates artifacts across loops and
    flags the (correct) contradictions between current and prior work
    as load-bearing critic findings — guaranteeing a permanent FAIL
    loop for any task that retries. See audit
    docs/audit-2026-05-26/03-m3-review-loop.md and the systematic-fix
    discussion in the canonical-state migration.

    Scoped to (task_id, subtask_id) only — cannot touch artifacts for
    any other subtask or any other task. Returns the row count touched.
    """
    from okuro.db import get_db
    db = get_db()
    with db.write():
        stamp_sweep(db, task_id, subtask_id)
        cursor = db.execute(
            "UPDATE artifacts SET confidence = 0.1 "
            "WHERE task_id = ? AND subtask_id = ? AND confidence > 0.1 "
            "AND " + _prov.NOT_OWNER_ENDORSED,
            (task_id, subtask_id),
        )
        try:
            return int(getattr(cursor, "rowcount", 0) or 0)
        except Exception:
            return 0


def artifact_attach(artifact_id: str, *, task_id: str, subtask_id: str) -> bool:
    """Tag an EXISTING artifact with the (task, subtask) that produced it.

    For a deliverable written by a process that could not tag it itself — a
    durable job's agent (the research job's ARTIFACT_ID report) runs outside
    the dispatcher, so its row lands with ``subtask_id`` NULL and the task
    view cannot place it at its step (two-streams: Stream B is keyed by
    task_id/subtask_id). Fills only what is EMPTY or already equal: a row
    tagged for another task or subtask is never re-homed. True when the row
    now carries both ids.
    """
    from okuro.db import get_db

    if not (artifact_id and task_id and subtask_id):
        return False
    db = get_db()
    with db.write():
        db.execute(
            "UPDATE artifacts SET task_id = ?, subtask_id = ? WHERE id = ? "
            "AND (task_id IS NULL OR task_id = '' OR task_id = ?) "
            "AND (subtask_id IS NULL OR subtask_id = '' OR subtask_id = ?)",
            (task_id, subtask_id, artifact_id, task_id, subtask_id),
        )
        row = db.fetchone(
            "SELECT task_id, subtask_id FROM artifacts WHERE id = ?", (artifact_id,))
    if not row:
        return False
    got = tuple(row) if not isinstance(row, dict) else (row.get("task_id"), row.get("subtask_id"))
    return got == (task_id, subtask_id)


def artifact_supersede(old_id: str, new_id: str) -> str:
    """Point ``new_id`` at ``old_id`` and drop old confidence to 0.1.

    Prefer this over delete when history matters (it does, for audit
    trails). The vec row for the old id is kept so semantic search can
    still surface the supersede chain.
    """
    from okuro.db import get_db

    db = get_db()
    with db.write():
        existing_old = db.fetchone(
            "SELECT id, authority FROM artifacts WHERE id = ?", (old_id,),
        )
        existing_new = db.fetchone(
            "SELECT id, authority FROM artifacts WHERE id = ?", (new_id,),
        )
        if not existing_old:
            return f"REJECTED: old_id={old_id!r} does not exist."
        if not existing_new:
            return f"REJECTED: new_id={new_id!r} does not exist."
        refused = _prov.retire_refusal(_col(existing_old, "authority", 1),
                                       _col(existing_new, "authority", 1),
                                       what=f"artifact {old_id[:8]}")
        if refused:
            return refused
        db.execute(
            "UPDATE artifacts SET supersedes = ? WHERE id = ?",
            (old_id, new_id),
        )
        db.execute(
            "UPDATE artifacts SET confidence = 0.1 WHERE id = ?",
            (old_id,),
        )
    from okuro.flow_designer.sync import notify_artifact_changed

    notify_artifact_changed(old_id, new_id, origin="artifact:supersede")
    return f"Superseded: {old_id} -> {new_id}"


def artifact_successor(artifact_id: str, *, max_depth: int = 50) -> str:
    """The id of the NEWEST artifact that replaced this one, or ``""``.

    Lives here because this module owns supersede semantics: it is what
    writes the link (``artifact_supersede`` sets ``supersedes`` on the NEW
    row) and what NULLs it again (``artifact_delete``, ``artifact_evict``).
    A caller reading the column itself would be a second reader of a rule
    that has already moved once.

    Walks the CHAIN, not one hop. A → B → C answers C, because a reader
    sent to B would still be reading a version that has been replaced.
    Ordered by ``created_at`` so a row that superseded the same parent
    twice resolves to the later one; ``id`` breaks ties, because two rows
    written in the same second must not answer differently per query.
    Cycles and runaway chains terminate on ``max_depth`` or a repeat.
    """
    from okuro.db import get_db

    db = get_db()
    seen = {artifact_id}
    current = artifact_id
    for _ in range(max_depth):
        row = db.fetchone(
            "SELECT id FROM artifacts WHERE supersedes = ? "
            "ORDER BY created_at DESC, id DESC LIMIT 1",
            (current,),
        )
        if not row:
            break
        nxt = str(row["id"])
        if nxt in seen:
            break
        seen.add(nxt)
        current = nxt
    return "" if current == artifact_id else current


def artifact_body_parts(artifact_id: str) -> tuple[str | None, bytes | None] | None:
    """Return ``(body, body_blob)`` for content hashing, or None if absent.

    ``artifact_get`` deliberately does not select ``body_blob`` — it is
    the row a human or an LLM reads, and a megabyte of bytes has no place
    there. But an artifact whose content lives ENTIRELY in the blob (an
    image, a PDF) would hash as the empty string through that path, so
    anything asking "did this content change" has to see both columns.
    """
    from okuro.db import get_db

    row = get_db().fetchone(
        "SELECT body, body_blob FROM artifacts WHERE id = ?",
        (artifact_id,),
    )
    if not row:
        return None
    return row["body"], row["body_blob"]


def artifact_evict(dry_run: bool = True, min_age_days: int = 7,
                   limit: int = 500) -> dict:
    """Evict superseded artifacts — the mirror of ``memory_hygiene``'s prune.

    WHY THIS EXISTS. 54.4% of the artifact store is superseded history and
    nothing ever removed any of it; ``agent_memory`` has had a prune pass since
    2026-07-16 and artifacts never got the twin. Measured 2026-07-29 for the
    2026-05-10..07-17 window alone: 2,374 artifacts, 1,334 of them superseded.

    ``dry_run=True`` IS THE DEFAULT AND IS DELIBERATE. This ships as a built,
    tested, callable path that does nothing until someone passes
    ``dry_run=False``. Eviction is destructive and the store is the audit trail
    for every investigation in the system, so arming it is a human decision.

    TARGETING mirrors memory_hygiene exactly, including the inversion it had to
    fix: evict rows that ARE POINTED AT (``id IN (SELECT supersedes ...)``) —
    the superseded originals — never rows that CARRY a pointer, which are the
    corrections. That bug deleted the fix and kept the error for months on the
    memory side; it is not repeated here.

    ``min_age_days`` gates on the REPLACEMENT's age, so a correction gets an
    audit window before its predecessor disappears.

    Vectors go with the rows. ``vec_artifacts`` has no FK or cascade to
    ``artifacts``, so a plain DELETE orphans the vector and the orphan keeps
    ranking in ``artifact_search`` — the same defect that had superseded
    memories ranking above their own replacements.
    """
    from datetime import datetime, timedelta, timezone

    from okuro.clock import to_sql_utc
    from okuro.db import get_db

    db = get_db()
    # In created_at's own shape. An isoformat() cutoff ('T', '+00:00') against
    # the space-separated column made every replacement written on the
    # cutoff's DATE count as old enough, whatever its time — the audit window
    # silently shrank by up to a day on a destructive path. Inclusive (<=)
    # because both sides are whole seconds: a replacement written in the
    # cutoff's own second IS min_age_days old.
    cutoff = to_sql_utc(
        datetime.now(timezone.utc) - timedelta(days=int(min_age_days))
    )

    rows = db.fetchall(
        """SELECT a.id, a.kind, a.project, substr(a.title, 1, 90) AS title,
                  a.created_at
           FROM artifacts a
           WHERE a.confidence <= 0.1 AND a.id IN (
               SELECT supersedes FROM artifacts
               WHERE supersedes IS NOT NULL AND created_at <= ?
           )
           ORDER BY a.created_at ASC
           LIMIT ?""",
        (cutoff, int(limit)),
    )
    candidates = [dict(r) for r in rows]

    total_superseded = (db.fetchone(
        "SELECT COUNT(*) AS n FROM artifacts WHERE confidence <= 0.1"
    ) or {}).get("n")

    result = {
        "dry_run": bool(dry_run),
        "min_age_days": int(min_age_days),
        "limit": int(limit),
        "total_superseded_in_store": total_superseded,
        "eligible": len(candidates),
        # Named so a caller can see WHAT would go, not just how many. A count
        # alone is how a destructive sweep gets approved without being read.
        "candidates": candidates,
        "evicted": 0,
    }
    if dry_run or not candidates:
        return result

    ids = [c["id"] for c in candidates]
    placeholders = ", ".join("?" * len(ids))
    with db.write():
        db.execute(
            f"UPDATE artifacts SET parent_id = NULL "
            f"WHERE parent_id IN ({placeholders})", tuple(ids),
        )
        db.execute(
            f"UPDATE artifacts SET supersedes = NULL "
            f"WHERE supersedes IN ({placeholders})", tuple(ids),
        )
        db.execute(
            f"DELETE FROM artifacts WHERE id IN ({placeholders})", tuple(ids),
        )
        try:
            db.execute(
                f"DELETE FROM vec_artifacts WHERE id IN ({placeholders})",
                tuple(ids),
            )
        except Exception:
            pass
    result["evicted"] = len(ids)
    return result


def artifact_delete(artifact_id: str) -> str:
    """Hard-delete an artifact and its vector row."""
    from okuro.db import get_db

    db = get_db()
    with db.write():
        existing = db.fetchone(
            "SELECT id FROM artifacts WHERE id = ?", (artifact_id,),
        )
        if not existing:
            return f"REJECTED: artifact_id={artifact_id!r} does not exist."
        db.execute(
            "UPDATE artifacts SET parent_id = NULL WHERE parent_id = ?",
            (artifact_id,),
        )
        db.execute(
            "UPDATE artifacts SET supersedes = NULL WHERE supersedes = ?",
            (artifact_id,),
        )
        db.execute("DELETE FROM artifacts WHERE id = ?", (artifact_id,))
        try:
            db.execute("DELETE FROM vec_artifacts WHERE id = ?", (artifact_id,))
        except Exception:
            pass
    return f"Deleted: {artifact_id}"
