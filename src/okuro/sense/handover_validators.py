# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Role-handover payload validators V1-V11 — reject a malformed handover
#   before the storage layer or the KG ever sees it.
# index:
#   imports
#   def _has_fenced_code
#   def validate_replan_request (V10)
#   def validate_platform_requests (V13 — no task changes okuro's code)
#   def handover_prompt_rules (V4 path rule rendered for subagent prompts)
#   def _validate_role_handover
# AGENT_HEADER_END -->
"""Structural validation for `write_role_handover` payloads.

EXTRACTED FROM mcp_middleware.py, 2026-09-09. These ~400 lines are payload
schema enforcement for exactly one tool and have nothing to do with session
compliance, which is what the rest of that module does. Living together made
the middleware a 1582-line file with four unrelated jobs, and the gate logic
the file is named for was the smallest of them.

The contract is unchanged and still non-bypassable: `pre_tool_call` calls
:func:`_validate_role_handover` before dispatch, so a rejected handover is
never persisted and inserts no KG triples. `okuro.sense.role_handover` keeps a
thin defence-in-depth check, but the canonical contract is here.

Names keep their leading underscore and are re-exported from
`okuro.sense.mcp_middleware`, because that is where every existing caller and
test imports them from and this move is not the place to break that.
"""

import os

from okuro.sense.guard_log import guard_failed as _guard_failed

# ---------------------------------------------------------------------------
# Role-handover validators V1-V8
# ---------------------------------------------------------------------------
#
# Per artifact 65d87d98 §3 + HR1-HR9 (convention memory). These run in
# `pre_tool_call` for `write_role_handover` and reject malformed payloads
# BEFORE the storage layer ever sees them — no half-written rows, no
# orphan KG triples. The contract is non-bypassable: a producer must
# re-emit a clean handover, the .md (Stream B = artifact_write) is
# unaffected.

_FENCED_CODE_RE = "```"
_HANDOVER_SUMMARY_MAX = 600
_HANDOVER_DECISION_MAX = 200
_HANDOVER_RATIONALE_MAX = 400
_HANDOVER_QUESTION_MAX = 240
_HANDOVER_PURPOSE_MAX = 160
_HANDOVER_DECISIONS_HARDCAP = 25  # soft-warn at 10, hard-fail at 25 (C3)


def _has_fenced_code(text) -> bool:
    if not isinstance(text, str):
        return False
    return _FENCED_CODE_RE in text


# V10 — re-plan primitive. A step may end its brief with a ``replan_request``:
# a SIGNAL for its phase's review (okuro.orchestrator.replan). The engine acts
# on its shape, so the shape is checked here, where every other brief field is.
_REPLAN_KINDS = ("findings", "blocked")
_REPLAN_REASON_MAX = 300
_REPLAN_FINDING_MAX = 200
_REPLAN_FINDINGS_MAX = 5
_REPLAN_INSTRUCTION_MAX = 1500


def validate_replan_request(raw) -> str | None:
    """V10 — the shape of ``brief.replan_request``. ``None`` when valid, else
    the reason (without the REJECTED prefix). Shared with the engine, which
    re-checks a request it reads back from a handover or a job's file."""
    if not isinstance(raw, dict):
        return "must be an object"
    if raw.get("kind") not in _REPLAN_KINDS:
        return f"kind must be one of {list(_REPLAN_KINDS)}"
    for key, cap in (("reason", _REPLAN_REASON_MAX),
                     ("instruction", _REPLAN_INSTRUCTION_MAX)):
        val = raw.get(key)
        if not isinstance(val, str) or not val.strip():
            return f"{key} is required (a plain sentence)"
        if len(val) > cap:
            return f"{key} exceeds {cap} chars"
        if _has_fenced_code(val):
            return f"fenced code block in {key}"
    findings = raw.get("findings", [])
    if not isinstance(findings, list) or len(findings) > _REPLAN_FINDINGS_MAX:
        return f"findings must be a list of at most {_REPLAN_FINDINGS_MAX} strings"
    for i, f in enumerate(findings):
        if not isinstance(f, str) or len(f) > _REPLAN_FINDING_MAX:
            return f"findings[{i}] must be a string of at most {_REPLAN_FINDING_MAX} chars"
        if _has_fenced_code(f):
            return f"fenced code block in findings[{i}]"
    options = raw.get("options")
    if options is not None:
        if not isinstance(options, list) or not 2 <= len(options) <= 4:
            return "options must be a list of 2-4 objects"
        for i, o in enumerate(options):
            if not isinstance(o, dict) or not str(o.get("id") or "").strip() \
                    or not str(o.get("label") or "").strip():
                return f"options[{i}] needs an id and a label"
            for k, v in o.items():
                if isinstance(v, str) and (len(v) > _REPLAN_INSTRUCTION_MAX
                                           or _has_fenced_code(v)):
                    return f"options[{i}].{k} is too long or carries fenced code"
    if "needs_owner" in raw and not isinstance(raw["needs_owner"], bool):
        return "needs_owner must be true or false"
    requires = raw.get("requires")
    if requires is not None:
        if not isinstance(requires, list) or len(requires) > 10:
            return "requires must be a list of at most 10 objects"
        for i, r in enumerate(requires):
            if not isinstance(r, dict) or not str(r.get("kind") or "").strip():
                return f"requires[{i}] needs a kind"
    return None


_OWNER_QUESTIONS_MAX = 5
_OWNER_OPTIONS_MAX = 6


def validate_owner_questions(value) -> str:
    """V12 — the shape of ``brief.owner_questions``; "" when valid or absent.
    ``[{question, options: [{id, label}] (0 or 2-6), recommendation: <an
    option id> (required when there are options), why}]``."""
    if value is None:
        return ""
    if not isinstance(value, list):
        return " must be an array of objects."
    if len(value) > _OWNER_QUESTIONS_MAX:
        return f" has {len(value)} questions; max {_OWNER_QUESTIONS_MAX} — ask what matters most."
    for i, q in enumerate(value):
        if not isinstance(q, dict):
            return f"[{i}] must be an object."
        text = q.get("question")
        if not isinstance(text, str) or not text.strip():
            return f"[{i}].question is required."
        for key in ("question", "why"):
            v = q.get(key) or ""
            if not isinstance(v, str):
                return f"[{i}].{key} must be a string."
            if _has_fenced_code(v):
                return f"[{i}].{key} carries a fenced code block. Never inline source."
            if len(v) > _HANDOVER_QUESTION_MAX:
                return f"[{i}].{key} exceeds {_HANDOVER_QUESTION_MAX} chars."
        options = q.get("options") or []
        if not isinstance(options, list):
            return f"[{i}].options must be an array."
        if len(options) == 1 or len(options) > _OWNER_OPTIONS_MAX:
            return (f"[{i}].options needs 2-{_OWNER_OPTIONS_MAX} options, or none "
                    "for a free answer.")
        ids = []
        for j, o in enumerate(options):
            if not isinstance(o, dict) or not str(o.get("label") or "").strip():
                return f"[{i}].options[{j}] must be an object with a label."
            if len(str(o.get("label"))) > _HANDOVER_QUESTION_MAX:
                return f"[{i}].options[{j}].label exceeds {_HANDOVER_QUESTION_MAX} chars."
            ids.append(str(o.get("id") or "ABCDEF"[j]))
        if len(set(ids)) != len(ids):
            return f"[{i}].options ids must be distinct."
        rec = str(q.get("recommendation") or "")
        if options and rec not in ids:
            return f"[{i}].recommendation must name one option id ({', '.join(ids)})."
    return ""


_PLATFORM_REQUESTS_MAX = 3


def validate_platform_requests(brief: dict) -> str:
    """V13 — owner rule 2026-10-12 (memory 90460cf4): a task never changes
    okuro's own code, so a gap in okuro is ``brief.platform_requests``
    (``[{summary, needed_for?, workaround?}]``, at most 3) and no owner
    question or option may propose changing okuro's code — the option the
    owner picked before commit 38b265ca3 read "Add the 10 backend classes to
    WIDGETS in okuro". "" when valid."""
    value = brief.get("platform_requests")
    if value is not None:
        if not isinstance(value, list):
            return "brief.platform_requests must be an array of objects."
        if len(value) > _PLATFORM_REQUESTS_MAX:
            return (f"brief.platform_requests has {len(value)} entries; max "
                    f"{_PLATFORM_REQUESTS_MAX} — name what blocks this step.")
        for i, r in enumerate(value):
            if not isinstance(r, dict) or not str(r.get("summary") or "").strip():
                return f"brief.platform_requests[{i}] needs a summary (what okuro lacks)."
            for key in ("summary", "needed_for", "workaround"):
                v = r.get(key) or ""
                if not isinstance(v, str):
                    return f"brief.platform_requests[{i}].{key} must be a string."
                if _has_fenced_code(v):
                    return f"brief.platform_requests[{i}].{key} carries a fenced code block."
                if len(v) > _HANDOVER_QUESTION_MAX:
                    return (f"brief.platform_requests[{i}].{key} exceeds "
                            f"{_HANDOVER_QUESTION_MAX} chars.")
    from okuro.orchestrator.product_guard import proposes_product_change

    texts: list[tuple[str, str]] = []
    for i, q in enumerate(brief.get("owner_questions") or []):
        if not isinstance(q, dict):
            continue
        texts.append((f"brief.owner_questions[{i}].question", str(q.get("question") or "")))
        for j, o in enumerate(q.get("options") or []):
            if isinstance(o, dict):
                texts.append((f"brief.owner_questions[{i}].options[{j}]",
                              str(o.get("label") or "")))
    for i, line in enumerate(brief.get("open_questions") or []):
        if isinstance(line, str):
            texts.append((f"brief.open_questions[{i}]", line))
    for where, text in texts:
        if proposes_product_change(text):
            return (f"{where} proposes changing okuro's own code ({text[:80]!r}). "
                    "A task never changes okuro and never offers that to the owner: "
                    "name the gap in brief.platform_requests [{summary, needed_for, "
                    "workaround}], keep the other options, outcome \"partial\".")
    return ""


def handover_prompt_rules(task_dir=None) -> list[str]:
    """The V4 path rule as the subagent reads it (limits: the scaffold renders
    the ``_HANDOVER_*_MAX`` constants directly).

    THE PROMPT USED TO SAY ``path: "<abs or registered-root-relative>"`` — any
    absolute path — while V4 below refuses every path outside a registered
    cortex root. Agents cited their own evidence logs in the task dir and were
    refused: 6 of 31 gate rejections across seven spawns (artifact 238d50b1).
    The dispatcher renders these lines from the constants V1-V8 enforce.

    ``task_dir`` is checked against the live root registry, so the prompt
    names the task dir as unresolvable only when it actually is.
    """
    lines = [
        "- `cortex_refs[].path` MUST resolve under a registered cortex root, "
        "else REJECTED (pre-check with `cortex_read_header(path)`).",
    ]
    if task_dir is not None:
        try:
            from okuro.cortex.roots import resolve_under_roots

            task_dir_resolves = resolve_under_roots(str(task_dir)) is not None
        except Exception as exc:  # noqa: BLE001 — a prompt line, never a gate
            _guard_failed("handover_prompt_rules_resolve", exc)
            task_dir_resolves = True  # unknown: say nothing rather than wrong
        if not task_dir_resolves:
            lines.append(
                "- Your task dir (the Working directory) is NOT under one: "
                "its files go in `brief.produced_files`, never `cortex_refs`."
            )
    return lines


def _validate_role_handover(arguments: dict) -> str | None:
    """Apply V1-V8 to ``write_role_handover`` arguments.

    Returns ``None`` when the payload is acceptable, otherwise a
    user-facing rejection message. The caller (pre_tool_call) returns
    ``allow=False`` with this message.
    """
    if not isinstance(arguments, dict):
        return "REJECTED: write_role_handover arguments must be a JSON object."

    subtask_id = (arguments.get("subtask_id") or "").strip()
    from_role = (arguments.get("from_role") or "").strip()
    brief = arguments.get("brief")

    # V6 — mandatory fields
    if not subtask_id:
        return "REJECTED: write_role_handover requires a non-empty subtask_id."
    if not from_role:
        return "REJECTED: write_role_handover requires a non-empty from_role."
    if not isinstance(brief, dict) or not brief:
        return "REJECTED: brief is required and must be a JSON object."
    summary = (brief.get("summary") or "").strip()
    outcome = brief.get("outcome")
    if not summary or not outcome:
        return (
            "REJECTED: empty role-handover. brief.summary and brief.outcome "
            "are mandatory."
        )

    # V1 — summary length
    if len(summary) > _HANDOVER_SUMMARY_MAX:
        return (
            f"REJECTED: brief.summary is {len(summary)} chars; "
            f"max {_HANDOVER_SUMMARY_MAX}. Compress — refs scale, prose "
            "doesn't. Move depth to cortex_refs."
        )

    # V2 — no fenced code anywhere a human-readable string is allowed
    if _has_fenced_code(summary):
        return (
            "REJECTED: fenced code block in brief.summary. Role-handover "
            "never inlines source. Emit a cortex_ref (path + line range) "
            "instead."
        )
    decisions = brief.get("decisions") or []
    if not isinstance(decisions, list):
        return "REJECTED: brief.decisions must be an array."
    if len(decisions) > _HANDOVER_DECISIONS_HARDCAP:
        return (
            f"REJECTED: brief.decisions has {len(decisions)} rows; max "
            f"{_HANDOVER_DECISIONS_HARDCAP}. If you need more, split the "
            "subtask — handovers are pointers, not transcripts."
        )
    for i, d in enumerate(decisions):
        if not isinstance(d, dict):
            return f"REJECTED: brief.decisions[{i}] must be an object."
        decision = d.get("decision") or ""
        rationale = d.get("rationale") or ""
        if not decision or not rationale:
            return (
                f"REJECTED: brief.decisions[{i}] requires both 'decision' "
                "and 'rationale'."
            )
        if _has_fenced_code(decision) or _has_fenced_code(rationale):
            return (
                f"REJECTED: fenced code block in brief.decisions[{i}]. "
                "Role-handover never inlines source. Emit a cortex_ref."
            )
        # V7 — rationale cap
        if len(decision) > _HANDOVER_DECISION_MAX:
            return (
                f"REJECTED: brief.decisions[{i}].decision exceeds "
                f"{_HANDOVER_DECISION_MAX} chars. Split or compress."
            )
        if len(rationale) > _HANDOVER_RATIONALE_MAX:
            return (
                f"REJECTED: brief.decisions[{i}].rationale exceeds "
                f"{_HANDOVER_RATIONALE_MAX} chars. Split or compress."
            )

    open_questions = brief.get("open_questions") or []
    if not isinstance(open_questions, list):
        return "REJECTED: brief.open_questions must be an array of strings."
    for i, q in enumerate(open_questions):
        if not isinstance(q, str):
            return f"REJECTED: brief.open_questions[{i}] must be a string."
        if _has_fenced_code(q):
            return (
                f"REJECTED: fenced code block in brief.open_questions[{i}]. "
                "Role-handover never inlines source."
            )
        if len(q) > _HANDOVER_QUESTION_MAX:
            return (
                f"REJECTED: brief.open_questions[{i}] exceeds "
                f"{_HANDOVER_QUESTION_MAX} chars. Split or compress."
            )

    # V12 — owner decision A (2026-10-12): structured questions for the
    # OWNER (optional). Each becomes an owner-only question on the task.
    err = validate_owner_questions(brief.get("owner_questions"))
    if err:
        return f"REJECTED: brief.owner_questions{err}"

    # V13 — owner rule 2026-10-12: a gap in okuro is a platform request, and
    # no question offers changing okuro's code.
    err = validate_platform_requests(brief)
    if err:
        return f"REJECTED: {err}"

    # V8 — failed → ≥1 open_question (recovery path)
    if outcome == "failed" and not open_questions:
        return (
            "REJECTED: outcome='failed' must include at least one "
            "open_question describing the recovery path."
        )

    # V10 — re-plan signal shape (only when present).
    if "replan_request" in brief:
        err = validate_replan_request(brief["replan_request"])
        if err:
            return f"REJECTED: brief.replan_request {err}."

    # V9 (wave-3 G7) — produced_files structural validation. The brief is
    # the canonical source for files this subtask materially changed, in
    # the project repo or the task dir alike.
    produced_files = brief.get("produced_files") or []
    if not isinstance(produced_files, list):
        return "REJECTED: brief.produced_files must be an array of strings."
    if len(produced_files) > 100:
        return (
            f"REJECTED: brief.produced_files has {len(produced_files)} entries; "
            "max 100. If you really changed more files, split the subtask."
        )
    seen_produced: set[str] = set()
    for i, p in enumerate(produced_files):
        if not isinstance(p, str):
            return f"REJECTED: brief.produced_files[{i}] must be a string."
        p_stripped = p.strip()
        if not p_stripped:
            return f"REJECTED: brief.produced_files[{i}] is empty."
        if len(p_stripped) > 500:
            return (
                f"REJECTED: brief.produced_files[{i}] exceeds 500 chars. "
                "Use absolute paths, not URLs or descriptions."
            )
        if _has_fenced_code(p_stripped):
            return f"REJECTED: fenced code block in brief.produced_files[{i}]."
        if not p_stripped.startswith("/"):
            return (
                f"REJECTED: brief.produced_files[{i}]='{p_stripped}' must be "
                "an absolute path (start with '/'). Relative paths drift "
                "across subagents."
            )
        if p_stripped in seen_produced:
            return (
                f"REJECTED: brief.produced_files[{i}]='{p_stripped}' is a "
                "duplicate. List each path once."
            )
        seen_produced.add(p_stripped)

    # V11 (umbrella audit 2026-05-14) — produced_files disk-existence. V9
    # enforces shape; V11 enforces that the files actually exist on disk at
    # handover-write time. Without this, a subagent could pass the verify
    # gate (Stream A + Stream B both shipped, outcome='success') while
    # listing phantom paths — downstream then consumes ghost cortex_refs.
    # Three independent auditors (handover / context-preservation /
    # pitfalls) flagged this as the single highest-leverage gap.
    missing_files: list[str] = []
    for p in produced_files:
        p_stripped = p.strip()
        if not os.path.exists(p_stripped):
            missing_files.append(p_stripped)
    if missing_files:
        sample = "; ".join(missing_files[:5])
        return (
            f"REJECTED: {len(missing_files)} brief.produced_files path(s) do "
            f"not exist on disk: {sample}"
            f"{' (and more)' if len(missing_files) > 5 else ''}. "
            "produced_files must point at files that exist when the handover "
            "is written. Either remove phantom paths or write the files first."
        )

    # V10 (wave-4 G9) — contracts structural validation. Fenced code blocks
    # are EXPLICITLY allowed in `schema` only — that's the field's purpose.
    # All other string fields stay text-only.
    contracts = brief.get("contracts") or []
    if not isinstance(contracts, list):
        return "REJECTED: brief.contracts must be an array of objects."
    if len(contracts) > 5:
        return (
            f"REJECTED: brief.contracts has {len(contracts)} entries; max 5. "
            "If you need more typed contracts, split the subtask — handovers "
            "are pointers, not full specs."
        )
    seen_contract_names: set[str] = set()
    _CONTRACT_KINDS = {"api", "schema", "type", "envelope", "event", "config"}
    for i, c in enumerate(contracts):
        if not isinstance(c, dict):
            return f"REJECTED: brief.contracts[{i}] must be an object."
        name = (c.get("name") or "").strip()
        kind = (c.get("kind") or "").strip()
        schema_body = c.get("schema") or ""
        notes = (c.get("notes") or "").strip()
        if not name:
            return f"REJECTED: brief.contracts[{i}].name is required."
        if len(name) > 120:
            return f"REJECTED: brief.contracts[{i}].name exceeds 120 chars."
        if _has_fenced_code(name):
            return f"REJECTED: fenced code block in brief.contracts[{i}].name."
        if name in seen_contract_names:
            return (
                f"REJECTED: brief.contracts[{i}].name='{name}' is a duplicate. "
                "Each contract must have a unique name."
            )
        seen_contract_names.add(name)
        if kind not in _CONTRACT_KINDS:
            return (
                f"REJECTED: brief.contracts[{i}].kind='{kind}' must be one of "
                f"{sorted(_CONTRACT_KINDS)}."
            )
        if not isinstance(schema_body, str) or not schema_body.strip():
            return f"REJECTED: brief.contracts[{i}].schema is required (non-empty string)."
        if len(schema_body) > 4000:
            return (
                f"REJECTED: brief.contracts[{i}].schema is {len(schema_body)} "
                "chars; max 4000. Split, or move bulk to a cortex_ref and "
                "keep only the contract surface here."
            )
        # `schema` allows fenced code (that's its purpose); `notes` does not.
        if notes and len(notes) > 400:
            return f"REJECTED: brief.contracts[{i}].notes exceeds 400 chars."
        if notes and _has_fenced_code(notes):
            return (
                f"REJECTED: fenced code block in brief.contracts[{i}].notes. "
                "Code goes in .schema only."
            )

    # V4/V5 — cortex refs structural validation
    refs = arguments.get("cortex_refs") or []
    if not isinstance(refs, list):
        return "REJECTED: cortex_refs must be an array of objects."

    try:
        from okuro.cortex import resolve_path as _resolve_path
    except Exception as exc:
        _guard_failed("cortex_resolve_path_import", exc)
        _resolve_path = None  # cortex unavailable — V4 soft-passes

    seen_paths: set[str] = set()
    for i, ref in enumerate(refs):
        if not isinstance(ref, dict):
            return f"REJECTED: cortex_refs[{i}] must be an object."
        path = (ref.get("path") or "").strip()
        if not path:
            return (
                f"REJECTED: cortex_refs[{i}].path is required (absolute or "
                "registered-root-relative)."
            )
        s = ref.get("start_line")
        e = ref.get("end_line")
        if not isinstance(s, int) or not isinstance(e, int):
            return (
                f"REJECTED: cortex_refs[{i}] requires integer start_line "
                "and end_line."
            )
        if s < 1 or e < 1:
            return (
                f"REJECTED: cortex_refs[{i}] line numbers must be >= 1 "
                f"(got start_line={s}, end_line={e})."
            )
        if s > e:
            return (
                f"REJECTED: cortex_refs[{i}] has start_line ({s}) > "
                f"end_line ({e})."
            )
        purpose = (ref.get("purpose") or "").strip()
        if not purpose:
            return (
                f"REJECTED: cortex_refs[{i}].purpose is required (<=160 chars)."
            )
        if len(purpose) > _HANDOVER_PURPOSE_MAX:
            return (
                f"REJECTED: cortex_refs[{i}].purpose exceeds "
                f"{_HANDOVER_PURPOSE_MAX} chars."
            )
        if _has_fenced_code(purpose):
            return (
                f"REJECTED: fenced code block in cortex_refs[{i}].purpose. "
                "Role-handover never inlines source."
            )
        # V4 — path must resolve under a registered cortex root.
        if _resolve_path is not None:
            try:
                resolved = _resolve_path(path)
            except FileNotFoundError:
                return (
                    f"REJECTED: cortex_refs[{i}].path '{path}' did not "
                    "resolve under any registered cortex root. Either fix "
                    "the path or remove the ref."
                )
            seen_paths.add(str(resolved))
        else:
            seen_paths.add(path)

    # V3 ("every artifacts/ file needs a cortex_ref") was removed 2026-10-09.
    # V4 refuses task-dir refs, so V3 made a compliant handover impossible;
    # it only ever soft-passed via a Config.load that never existed.
    # Task-dir files go in brief.produced_files, checked by V9 + V11.

    # KG edges structural sanity (no validator number — extension of V6).
    kg_edges = arguments.get("kg_edges") or []
    if not isinstance(kg_edges, list):
        return "REJECTED: kg_edges must be an array of objects."
    for i, edge in enumerate(kg_edges):
        if not isinstance(edge, dict):
            return f"REJECTED: kg_edges[{i}] must be an object."
        for col in ("subject", "predicate", "object"):
            v = (edge.get(col) or "").strip()
            if not v:
                return (
                    f"REJECTED: kg_edges[{i}].{col} is required."
                )
            if _has_fenced_code(v):
                return (
                    f"REJECTED: fenced code block in kg_edges[{i}].{col}."
                )

    return None
