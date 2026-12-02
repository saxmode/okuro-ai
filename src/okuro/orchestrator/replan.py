# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Re-plan primitive — CAPTURE (a step's replan_request becomes a
#   SIGNAL for its phase; "blocked" also supersedes the step, never
#   handle_failure) and the PHASE REVIEW (the only re-plan decision point,
#   owner 2026-10-05): at each settled phase decide no / apply / ask the owner.
# index: allowed | request_of | job_request_path | read_job_request | capture |
#   R3 phase review: DEFAULT_INVARIANTS | check_invariants | decompose_replan |
#   renumber_proposal | ask_review | phase_review | apply_owner_choice |
#   close_signals_for_stop | fail_safe | R4: validate_invariants | guard_job_start |
#   R5: signal_view | snapshot_view (the owner's view of re-plans) |
#   rider_lines (only for steps explicitly marked replan_allowed) |
#   WP A4: record_advisory (a no_replan step's request, kept, not planned) |
#   B5: owner_asks | _follow_up_lines | _workflow_fix (the newer-revision offer)
# AGENT_HEADER_END -->
"""Step re-plan signals.

A step ends with ``brief.replan_request`` on its Stream A handover (agent
subtask), or its job writes ``{task_dir}/replan/<subtask id>.json`` and
``job_step.settle_done`` lifts it into the brief it writes. Both meet in
:func:`capture`:

============  ===============================================================
findings      the step FINISHED and its result questions the remaining plan.
              It is marked done as usual; the signal is recorded.
blocked       the step cannot do its work here (missing dependency,
              impossible step). It goes ``superseded`` — not ``failed`` — so
              no retry and no reviewer loop; its same-phase dependents are
              held (``state.held_by_signal``) until the phase review.
============  ===============================================================

The phase review (R3) reads every signal of the phase once the phase settles
(``state.phase_settled``) and swaps the remaining plan
(``state.replace_remaining``) or closes the signals (``state.settle_replans``).

Who may signal (``allowed``): every step of a task the LLM decomposer planned;
on a drawn workflow only a node marked ``replan: true``
(``Subtask.replan_allowed``) — a drawn graph is authored, so opting in is the
author's decision.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


def allowed(task, subtask) -> bool:
    """May this step signal? Decomposed tasks: always. Drawn: only flagged."""
    if getattr(subtask, "replan_allowed", False):
        return True
    return not (getattr(task, "workflow_id", "") or "").strip()


_KINDS = ("findings", "blocked")
_REASON_MAX, _FINDING_MAX, _FINDINGS_MAX, _INSTRUCTION_MAX = 300, 200, 5, 1500
_OPTION_TEXT_MAX, _OPTIONS_MAX, _REQUIRES_MAX = 400, 4, 10
_FENCE = "`" * 3


def _clip(value, limit: int) -> str:
    """Plain text within ``limit`` chars ("…" marks a cut); fenced code is
    defused, since V10 refuses it and a brief never inlines source."""
    text = str(value).replace(_FENCE, "'" * 3).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _malformed(raw, problems: list[str]) -> dict:
    kind = raw.get("kind") if isinstance(raw, dict) and raw.get("kind") in _KINDS else "findings"
    return {"kind": kind, "reason": "a re-plan signal that could not be read",
            "instruction": "", "malformed": True, "problems": problems, "raw": raw}


def _as_list(value) -> list:
    return value if isinstance(value, list) else []


def normalize_request(raw) -> dict:
    """A step's re-plan request made usable — NEVER dropped (live proof
    2026-10-05: one 229-char finding threw away a whole, correct signal).

    * well formed (V10): returned as is;
    * repairable: over-long text cut (marked "…"), lists capped, non-text
      entries dropped, missing reason/instruction filled from what is there;
      the result carries ``repairs`` (what was changed) and ``raw``;
    * unreadable (not an object, an unknown kind, no text at all): a
      ``malformed`` request with ``problems`` and ``raw`` — captured as a
      signal that goes to the owner, not silence.

    The handover validator (V10, MCP write time) stays strict: an agent is
    told to fix its brief. This is the engine side, which must degrade.
    """
    from okuro.sense.handover_validators import validate_replan_request

    if isinstance(raw, dict) and validate_replan_request(raw) is None:
        return dict(raw)
    if not isinstance(raw, dict):
        return _malformed(raw, [f"not an object ({type(raw).__name__})"])
    kind = raw.get("kind")
    if kind not in _KINDS:
        return _malformed(raw, [f"kind {kind!r} is neither findings nor blocked"])
    repairs: list[str] = []

    found = raw.get("findings")
    if found is not None and not isinstance(found, list):
        found = [found]
        repairs.append("findings was not a list")
    findings: list[str] = []
    for i, f in enumerate(found or []):
        if isinstance(f, (dict, list)) or not str(f).strip():
            repairs.append(f"findings[{i}] dropped (not text)")
            continue
        text = str(f)
        cut = _clip(text, _FINDING_MAX)
        if cut != text.strip():
            repairs.append(f"findings[{i}] shortened from {len(text)} chars")
        findings.append(cut)
    if len(findings) > _FINDINGS_MAX:
        repairs.append(f"findings cut from {len(findings)} to {_FINDINGS_MAX}")
        findings = findings[:_FINDINGS_MAX]

    reason = str(raw.get("reason") or "").strip()
    instruction = str(raw.get("instruction") or "").strip()
    if not reason:
        reason = findings[0] if findings else instruction
        if reason:
            repairs.append("reason filled from the request's own text")
    if not instruction:
        instruction = reason
        if instruction:
            repairs.append("instruction filled from the reason")
    if not reason:
        return _malformed(raw, ["no reason, instruction or findings"])
    out: dict = {"kind": kind}
    for key, value, limit in (("reason", reason, _REASON_MAX),
                              ("instruction", instruction, _INSTRUCTION_MAX)):
        out[key] = _clip(value, limit)
        if len(value) > limit:
            repairs.append(f"{key} shortened from {len(value)} chars")
    if findings:
        out["findings"] = findings

    opts: list[dict] = []
    seen: set[str] = set()
    for i, o in enumerate(_as_list(raw.get("options"))):
        oid = str(o.get("id") or "").strip() if isinstance(o, dict) else ""
        label = str(o.get("label") or "").strip() if isinstance(o, dict) else ""
        if not oid or not label or oid in seen:
            repairs.append(f"options[{i}] dropped (needs a unique id and a label)")
            continue
        seen.add(oid)
        opts.append({k: (_clip(v, _OPTION_TEXT_MAX) if isinstance(v, str) else v)
                     for k, v in o.items()})
    if len(opts) > _OPTIONS_MAX:
        repairs.append(f"options cut from {len(opts)} to {_OPTIONS_MAX}")
        opts = opts[:_OPTIONS_MAX]
    if len(opts) >= 2:
        out["options"] = opts
    elif raw.get("options"):
        repairs.append("options dropped (fewer than 2 usable)")

    if "needs_owner" in raw:
        no = raw["needs_owner"]
        out["needs_owner"] = (no if isinstance(no, bool)
                              else str(no).strip().lower() in ("true", "yes", "1"))
    given = _as_list(raw.get("requires"))
    reqs = [r for r in given if isinstance(r, dict) and str(r.get("kind") or "").strip()]
    if len(reqs) != len(given) or (raw.get("requires") and not given):
        repairs.append("requires entries without a kind dropped")
    if len(reqs) > _REQUIRES_MAX:
        repairs.append(f"requires cut from {len(reqs)} to {_REQUIRES_MAX}")
    if reqs:
        out["requires"] = reqs[:_REQUIRES_MAX]

    err = validate_replan_request(out)
    if err:
        return _malformed(raw, [f"still invalid after repair: {err}"])
    out["repairs"] = repairs
    out["raw"] = raw
    return out


def request_of(brief) -> Optional[dict]:
    """The brief's ``replan_request``, normalized (``normalize_request``), or
    None when the brief carries none. Never drops a signal: a repaired one
    says what was repaired, an unreadable one comes back ``malformed``."""
    raw = (brief or {}).get("replan_request") if isinstance(brief, dict) else None
    if raw is None:
        return None
    req = normalize_request(raw)
    if req.get("malformed"):
        logger.warning("replan_request unreadable — captured as malformed: %s", req["problems"])
    elif req.get("repairs"):
        logger.info("replan_request repaired: %s", req["repairs"])
    return req


def split_request(req: dict) -> tuple[dict, dict]:
    """``(request, record extras)``: the clean request the planner and the
    owner see, and the evidence kept beside it in the signal's record."""
    core = {k: v for k, v in req.items() if k not in ("raw", "repairs", "problems", "malformed")}
    extra: dict = {}
    if "raw" in req:
        extra["raw_request"] = req["raw"]
    if req.get("repairs"):
        extra["repairs"] = list(req["repairs"])
    if req.get("problems"):
        extra["problems"] = list(req["problems"])
    return core, extra


def job_request_path(tasks_dir: Path, task_id: str, subtask_id: str) -> Path:
    """Where a job step leaves its request: ``{task_dir}/replan/<sid>.json``."""
    return Path(tasks_dir) / task_id / "replan" / f"{subtask_id}.json"


def used_request_path(path: Path, subtask_id: str) -> Path:
    """Where a consumed request file is kept: beside it, named for the step
    (the args-file rule, job_step.used_args_path)."""
    return path.with_name(f"{path.stem}.{subtask_id}.used.json")


def read_job_request(tasks_dir: Path, task_id: str, subtask_id: str,
                     node_id: str = "") -> Optional[dict]:
    """A job's request file, normalized (``normalize_request``). Looked up by
    subtask id, then by the drawn node id — a drawn prompt can name
    ``replan/<node>.json`` because the node id is stable while subtask ids
    follow canvas position.

    The file is CONSUMED to ``<name>.<subtask>.used.json`` — kept as evidence,
    and never re-read by a later round of the same node (a carried or re-run
    research step that writes no new file must not resend the old signal). A
    retry of the same settle reads its own consumed copy. Missing → None;
    unreadable → a ``malformed`` request carrying the raw text, never None.
    """
    path = job_request_path(tasks_dir, task_id, subtask_id)
    if not path.exists() and node_id:
        path = job_request_path(tasks_dir, task_id, node_id)
    used = used_request_path(path, subtask_id)
    try:
        if path.exists():
            text = path.read_text()
            used.write_text(text)
            path.unlink()
        elif used.exists():
            text = used.read_text()
        else:
            return None
    except OSError as exc:
        logger.warning("[%s/%s] replan request file unreadable (%s)", task_id, subtask_id, exc)
        return _malformed(None, [f"file unreadable: {exc}"])
    try:
        raw = json.loads(text)
    except ValueError as exc:
        logger.warning("[%s/%s] replan request file is not JSON (%s) — captured as malformed",
                       task_id, subtask_id, exc)
        return _malformed(text[:4000], [f"not JSON: {exc}"])
    return request_of({"replan_request": raw})


def _phase_of(task, subtask) -> Optional[int]:
    for phase in getattr(task, "phases", None) or []:
        if any(st.id == subtask.id for st in phase.subtasks):
            return phase.id
    return getattr(subtask, "phase", None)


def capture(task, subtask, request: dict, tasks_dir: Path):
    """Record ``request`` as a signal for the step's phase; supersede the step
    when it is ``blocked``. Returns the signal (an ``Intervention``).

    Idempotent per (step, phase): a retried step that signals again returns
    the signal already pending instead of adding a second one.

    Order matters for a crash: the signal is written BEFORE the step goes
    superseded. A superseded step without its signal would release its
    dependents (superseded counts as satisfied) with nothing to say why.
    """
    from okuro.orchestrator.state import (
        append_log, load_task, pending_replans, record_intervention, update_subtask,
    )

    phase_id = _phase_of(task, subtask)
    fresh = load_task(task.id, tasks_dir)
    malformed = bool(request.get("malformed"))
    request, evidence = split_request(request)
    sig = next((i for i in pending_replans(fresh, phase_id=phase_id)
                if (i.replan or {}).get("from_subtask") == subtask.id), None)
    if sig is None:
        sig = record_intervention(
            task.id, request.get("instruction") or request.get("reason") or "",
            tasks_dir, kind="replan", source=f"step:{subtask.id}",
            replan={"status": "malformed" if malformed else "pending", "phase_id": phase_id,
                    "from_subtask": subtask.id, "request": request, **evidence},
        )
        append_log(task.id, {
            "type": "replan_signal",
            "intervention": sig.id,
            "subtask": subtask.id,
            "phase_id": phase_id,
            "kind": request.get("kind"),
            "reason": request.get("reason", "")[:300],
            **({"malformed": True, "problems": evidence.get("problems", [])} if malformed else {}),
            **({"repairs": evidence["repairs"]} if evidence.get("repairs") else {}),
        }, tasks_dir)

    if request.get("kind") == "blocked":
        cur = next((st for p in fresh.phases for st in p.subtasks if st.id == subtask.id), subtask)
        mark = f"replan:{sig.id}"
        if cur.status != "superseded":
            from okuro.clock import utc_now_naive

            update_subtask(task.id, subtask.id, {
                "status": "superseded",
                "superseded_by": list(cur.superseded_by or []) + [mark],
                "completed_at": utc_now_naive().isoformat(),
                "output_summary": f"cannot proceed here: {request.get('reason', '')}"[:500],
                "error": "",
            }, tasks_dir)
    return sig


def record_advisory(task, subtask, request: dict, tasks_dir: Path) -> None:
    """WP A4 — a step drawn with ``no_replan`` wrote a re-plan request anyway
    (``request`` as :func:`request_of` returns it).
    It never becomes a signal (no planner, no owner gate): it is KEPT as an
    advisory finding — one log row and one activity line — and the step goes
    on through its normal checks, exactly as a drawn step without
    ``replan: true`` always has. Before this it was dropped without a trace."""
    req, _evidence = split_request(request)
    reason = str(req.get("reason") or req.get("instruction") or "")[:300]
    _log(task.id, tasks_dir, {"type": "replan_advisory", "subtask": subtask.id,
                              "phase_id": _phase_of(task, subtask),
                              "kind": req.get("kind"), "reason": reason})
    _activity(task.id, tasks_dir,
              f"Step {subtask.id} reported a finding about the plan (kept, not planned — "
              f"this step never changes the plan): {reason}"[:500],
              stage="replan_advisory", step=subtask.id)


def rider_lines(task, subtask) -> list[str]:
    """Brief rider for a step EXPLICITLY marked ``replan_allowed``.

    Every spawn that carries it pays for its bytes, and the per-spawn ceiling
    (tests/orchestrator/test_m5_replay.py) had ~75c of headroom left, so it is
    shown only where the planner or the flow author marked a step whose
    findings can change the plan (research, probes, use tests) — not on every
    decomposed step. Any allowed step may still signal, and the phase review
    reads every brief of the phase regardless. One line; the full shape is
    enforced by V10, whose rejection names the field that is wrong."""
    if not getattr(subtask, "replan_allowed", False):
        return []
    return [
        "- Optional `replan_request` in the brief when your findings make LATER "
        "steps wrong: {kind: findings|blocked, reason, instruction}. `blocked` = "
        "you cannot do this step here; say so, never fake or retry.\n",
    ]


# ═══════════════════════════════════════════════════════════════════════════
# R3 — the PHASE REVIEW: the one place a re-plan is decided.
# ═══════════════════════════════════════════════════════════════════════════
#
# Runs at the top of both engine work loops, with nothing in flight, once the
# lowest unreviewed phase is SETTLED (every subtask finished or held). It reads
# the phase's signals and briefs and ends in exactly one of:
#
#   declined    no re-plan (signals closed, phase marked reviewed)
#   applied     replace_remaining with a validated new plan + a diff artifact
#   owner gate  an empty phase with a gate-replan-* gate: approve the staged
#               plan (auto_replan off, a non-invariant gate would go, the step
#               asked) or choose how a step that cannot proceed goes on (no
#               valid plan after one re-ask, or the limit reached)

#: Owner invariants every task carries (owner decision 2c5eb537). A task or a
#: drawn workflow may add more (R4: ``task.invariants``), never remove these.
DEFAULT_INVARIANTS: dict[str, dict] = {
    "consent-download": {
        "what": ("a download or install (job kind pull, service_install, model_pull, "
                 "node packs, ComfyUI)"),
        # service_install (W6, d7dab330): a model service's pip / docker / hf / git
        "job_kinds": ["pull", "service_install"],
        # F1: every MCP tool that fetches bytes checks the owner's answer at the
        # effect (authority.check_tool_download); a sweep test holds this list
        # to the handlers that reach a byte primitive.
        "tools": ["model_pull", "comfy_install_nodes", "comfy_install"],
    },
    "make-live": {
        "what": "a live switch (a Recipe or Module made live)",
        "option_flag": "sets_recipe_live",
        "tools": ["recipes_set_live", "modules_set_live"],
    },
    # Onboarding v2 P2 (D4b = A): a model service becomes a runtime only on
    # the owner's own answer about exactly its spec (runtimes as data).
    "register-runtime": {
        "what": "a model service registered as a runtime (runtimes_register)",
        "tools": ["runtimes_register"],
    },
}

#: Applied plan swaps per task. The next one goes to the owner instead.
MAX_APPLIED = 3

_SYSTEM = ("You review a running task plan at a phase boundary. Output ONLY the "
           "requested JSON object.")


_GUARD_KEYS = {"what", "job_kinds", "tools", "option_flag"}


def validate_invariants(raw) -> dict[str, dict]:
    """A declared set of EXTRA owner invariants, checked. Add-only: a system
    default (consent-download, make-live, register-runtime) cannot be
    redefined or dropped.
    Raises ValueError naming what is wrong."""
    if raw in (None, {}):
        return {}
    if not isinstance(raw, dict):
        raise ValueError("invariants must be a mapping {name: {what, job_kinds, tools}}")
    out: dict[str, dict] = {}
    for name, guard in raw.items():
        name = str(name).strip()
        if not name:
            raise ValueError("an invariant needs a name")
        if name in DEFAULT_INVARIANTS:
            raise ValueError(f"invariant {name!r} is a system default — always on, "
                             "it cannot be redefined")
        if not isinstance(guard, dict):
            raise ValueError(f"invariant {name!r} must be a mapping")
        unknown = set(map(str, guard)) - _GUARD_KEYS
        if unknown:
            raise ValueError(f"invariant {name!r} has unknown key(s) {sorted(unknown)}; "
                             f"allowed: {sorted(_GUARD_KEYS)}")
        g: dict = {}
        for k in ("job_kinds", "tools"):
            v = guard.get(k) or []
            if not isinstance(v, (list, tuple)) or not all(isinstance(x, str) for x in v):
                raise ValueError(f"invariant {name!r}: {k} must be a list of names")
            if v:
                g[k] = list(v)
        for k in ("what", "option_flag"):
            if guard.get(k):
                g[k] = str(guard[k])
        if not (g.get("job_kinds") or g.get("tools") or g.get("option_flag")):
            raise ValueError(f"invariant {name!r} guards nothing — give job_kinds, "
                             "tools or option_flag")
        out[name] = g
    return out


def invariants_for(task) -> dict[str, dict]:
    out = {k: dict(v) for k, v in DEFAULT_INVARIANTS.items()}
    for name, guard in (getattr(task, "invariants", None) or {}).items():
        out.setdefault(name, dict(guard or {}))
    return out


def applied_count(task) -> int:
    """Plan swaps already applied: one per distinct ``replan_ids`` group."""
    return len({tuple(p.replan_ids) for p in task.phases if getattr(p, "replan_ids", None)})


def _now() -> str:
    from okuro.clock import utc_now_naive

    return utc_now_naive().isoformat()


def _activity(task_id: str, tasks_dir: Path, label: str, **fields) -> None:
    try:
        path = Path(tasks_dir) / task_id / ".activity.jsonl"
        row = {"type": "thinking", "subtask_id": f"replan:{task_id}", "role": "orchestrator",
               "ts": _now(), "preview": label}
        row.update(fields)
        with open(path, "a") as fh:
            fh.write(json.dumps(row) + "\n")
    except OSError:
        pass


def _log(task_id: str, tasks_dir: Path, row: dict) -> None:
    from okuro.orchestrator.state import append_log

    append_log(task_id, row, tasks_dir)


# ── invariant validator (I1, I4, I5; I3 = arm the gates on apply) ──────────


def check_invariants(plan_dict: dict, task, old_by_id: dict, carry_map: dict) -> None:
    """Refuse (ValueError, planner-readable) a re-plan that breaks an owner
    invariant. Runs inside the planner's re-ask loop, so the first refusal
    is fed back once; a second sends the decision to the owner.

    I1  guarded work (a job kind or a declared ``uses_tools`` entry named by
        an invariant) needs a gate carrying that invariant on its own phase
        or an earlier phase of the NEW plan — consent given for the old plan
        does not cover what the new plan downloads. An option that sets a
        Recipe live must sit on a ``make-live`` gate.
    I4  a gate carrying an invariant offers a ``stop`` option.
    I5  a job step's spec is valid (``job_step.validate_job_spec``).
    """
    from okuro.orchestrator.job_step import validate_job_spec

    inv = invariants_for(task)
    phases = sorted([p for p in (plan_dict.get("phases") or []) if isinstance(p, dict)],
                    key=lambda p: int(p.get("id") or 0))
    seen: set[str] = set()
    for ph in phases:
        gate = ph.get("decision_gate")
        if isinstance(gate, dict):
            name = str(gate.get("invariant") or "")
            opts = [o for o in (gate.get("options") or []) if isinstance(o, dict)]
            if name:
                if name not in inv:
                    raise ValueError(
                        f"INVARIANT: gate {gate.get('id')} names unknown invariant "
                        f"{name!r}; known: {sorted(inv)}")
                if not any(str(o.get("effect") or "") == "stop" for o in opts):
                    raise ValueError(
                        f"INVARIANT I4: gate {gate.get('id')} carries invariant {name} "
                        "and must offer an option with `effect: stop`")
                seen.add(name)
            for o in opts:
                if o.get("sets_recipe_live") and name != "make-live":
                    raise ValueError(
                        f"INVARIANT I1: gate {gate.get('id')} option {o.get('id')} sets a "
                        "Recipe live; it must sit on a gate with `invariant: make-live`")
        for st in ph.get("subtasks") or []:
            if not isinstance(st, dict):
                continue
            sid = str(st.get("id"))
            carried = old_by_id.get(carry_map.get(sid, ""))
            job = dict(st.get("job") or (getattr(carried, "job", None) or {}))
            kind = str(job.get("kind") or "")
            tools = {str(t) for t in (st.get("uses_tools") or [])}
            for name, guard in inv.items():
                hit = kind and kind in (guard.get("job_kinds") or [])
                hit = hit or bool(tools & set(guard.get("tools") or []))
                if hit and name not in seen:
                    raise ValueError(
                        f"INVARIANT I1: subtask {sid} does {guard.get('what', name)}; put a "
                        f"`decision_gate` with `invariant: {name}` (and a `stop` option) "
                        "on its phase or an earlier new phase")
            if job and not carried:
                try:
                    validate_job_spec(job)
                except ValueError as exc:
                    raise ValueError(f"INVARIANT I5: subtask {sid} job: {exc}") from exc

    # I6 — the swap retires every pending gate of the work it replaces; an
    # owner DECISION among them (make-live / Recipe curation) must be re-posed
    # by a gate of the new plan. Same check as the state guard in
    # replace_remaining, here so the planner gets its one re-ask.
    dropped = retired_owner_decisions(task, [ph.get("decision_gate") for ph in phases])
    if dropped:
        raise ValueError(
            "INVARIANT I6: this re-plan retires the owner's decision(s) below and poses no "
            "gate that decides the same thing. Re-pose each as a phase `decision_gate` with "
            "the same `invariant`, the same kind of options (keep the `sets_recipe_live` "
            "option and the `stop` option), `subject_recipe_id` when it had one, and "
            "`subject_from_phase` = the NEW phase whose result the owner judges. A job or "
            "agent step never stands in for the owner's answer:\n"
            + "\n".join(f"- {_auth_describe(g)}" for g in dropped))


def _gate_names(task, gates) -> str:
    """The owner's words for ``gates``: the name of the step that asks each
    (“Verdict — round 3”), never the gate id."""
    from okuro.orchestrator.gate_identity import phase_of

    def name(g) -> str:
        p = phase_of(task, g.id)
        return p.name if p is not None and p.name else g.id

    return ", ".join(f"“{name(g)}”" for g in gates or [])


def retired_owner_decisions(task, new_gates) -> list:
    """Owner decisions a swap of ``task``'s remaining work would retire with
    no successor among ``new_gates`` (authority.dropped_owner_decisions) —
    and the go-live questions the owner answered "improve it" that no gate
    of ``new_gates`` asks again for the new version (golive.not_asked_again:
    that answer is already resolved, so it is no pending gate to retire)."""
    from okuro.orchestrator.authority import dropped_owner_decisions
    from okuro.orchestrator.golive import not_asked_again
    from okuro.orchestrator.state import gates_retired_by_replan

    return dropped_owner_decisions(
        gates_retired_by_replan(getattr(task, "phases", None) or []), new_gates) \
        + not_asked_again(task, new_gates)


def _auth_describe(gate) -> str:
    from okuro.orchestrator.authority import describe_gate

    return describe_gate(gate)


# ── the re-planner ─────────────────────────────────────────────────────────

_CARRY_FIELDS = ("role", "description", "risk", "complexity", "job", "artifact_name",
                 "node_id", "inputs", "outputs", "acceptance_criteria", "target_paths",
                 "contract_id", "mutates_store", "replan_allowed", "uses_tools",
                 # WP A4 — a carried drawn step keeps its workflow-shape options
                 "review_mode", "no_replan", "wall_budget_s", "park_cap", "deliverable")


def _signal_lines(signals) -> list[str]:
    out = []
    for s in signals:
        rp = s.replan or {}
        req = rp.get("request") or {}
        who = rp.get("from_subtask") or s.source
        out.append(f"- {who} [{req.get('kind', 'findings')}]: {req.get('reason', '')}")
        for f in (req.get("findings") or [])[:5]:
            out.append(f"  - finding: {f}")
        out.append(f"  - the remaining plan must: {req.get('instruction', s.text)}")
        if rp.get("owner_choice"):
            out.append(f"  - the OWNER chose: {rp['owner_choice']}")
        for r in req.get("requires") or []:
            out.append(f"  - requires: {json.dumps(r)}")
    return out


def _invariant_lines(task) -> list[str]:
    out = []
    for name, guard in invariants_for(task).items():
        out.append(f"- `{name}`: {guard.get('what', name)} needs a phase `decision_gate` with "
                   f"`invariant: {name}` and an option `effect: stop`, on that phase or "
                   "earlier. Agent subtasks that will call "
                   f"{', '.join(guard.get('tools') or []) or 'such tools'} declare "
                   "`uses_tools: [...]`.")
    return out


def _retiring_decision_lines(task) -> list[str]:
    """The owner decisions this re-plan retires (I6), named up front so the
    planner re-poses them on its first try."""
    gates = retired_owner_decisions(task, [])
    if not gates:
        return []
    return ["", "Owner decisions this re-plan retires — re-pose each as a `decision_gate` "
            "(same invariant, same kind of options, `subject_from_phase` = the new phase "
            "whose result the owner judges), or the plan is refused (I6):",
            *[f"- {_auth_describe(g)}" for g in gates]]


def _follow_up_lines(task, keep: dict) -> list[str]:
    """B5 (P03) — the owner's follow-ups, verbatim: the re-planner reads them
    (it never did) and must keep their steps not started yet."""
    conts = [i for i in (getattr(task, "interventions", None) or [])
             if i.kind == "continuation" and (i.text or "").strip()][-5:]
    if not conts:
        return []
    by_entry: dict[str, list[str]] = {}
    for sid, eid in keep.items():
        by_entry.setdefault(eid, []).append(sid)
    out = ["", "The OWNER's follow-ups — the new plan must still do them:"]
    for i in conts:
        state = (i.change or {}).get("status") or "given"
        out.append(f"- ({state}) {i.text.strip()[:600]}")
        if by_entry.get(i.id):
            out.append(f"  - its steps not started yet — keep each (`carry_from`): "
                       f"{', '.join(sorted(by_entry[i.id]))}")
    return out


def _pending_fanout_lines(task, config) -> list[str]:
    """B5 (P05) — a drawn fan-out not expanded yet is not in the plan but is
    kept: it is added after this plan once its list exists."""
    if not (getattr(task, "workflow_id", "") or "").strip():
        return []
    try:
        from okuro.orchestrator.workflow_run import pending_fanouts

        nodes = sorted(pending_fanouts(task, getattr(config, "tasks_dir", None)))
    except Exception:  # noqa: BLE001 — a prompt line, never the re-plan
        return []
    if not nodes:
        return []
    return ["", "Still to come from the drawn workflow (kept; added after this plan once "
            f"its list exists — do not plan it again): parallel parts of {', '.join(nodes)}"]


def decompose_replan(task, signals, config) -> list:
    """Plan the REMAINING work from the phase's signals.

    Wraps ``decompose_continuation`` in re-plan mode: every not-started
    subtask is listed as to-be-superseded, a subtask may ``carry_from`` one of
    them (job spec, contract and criteria copied verbatim — an LLM re-typing a
    job step is how args drift), and the invariant validator runs in the
    planner's one re-ask. Raises ValueError when no valid plan comes back.
    """
    from okuro.orchestrator.decomposer import decompose_continuation
    from okuro.orchestrator.state import SUPERSEDEABLE_STATUSES

    old_by_id = {st.id: st for p in task.phases for st in p.subtasks
                 if st.status in SUPERSEDEABLE_STATUSES}
    carry_map: dict[str, str] = {}

    def _carry(plan_dict: dict) -> None:
        carry_map.clear()
        for ph in plan_dict.get("phases") or []:
            for st in (ph or {}).get("subtasks") or []:
                cf = str((st or {}).get("carry_from") or "")
                if not cf:
                    continue
                if cf not in old_by_id:
                    raise ValueError(
                        f"CARRY: {st.get('id')} carries {cf}, which is not a remaining "
                        f"subtask; carry only from {sorted(old_by_id)}")
                carry_map[str(st.get("id"))] = cf
                # B2 — what makes a step a job or an agent comes from the
                # carried step NOW, so the plan contract (run after this
                # validator) judges the step that will run, not the planner's
                # re-typing of it. The full copy still happens after planning.
                import copy as _copy

                old = old_by_id[cf]
                st["role"] = old.role
                if old.job:
                    st["job"] = _copy.deepcopy(old.job)
                else:
                    st.pop("job", None)

    def _invariants(plan_dict: dict) -> None:
        check_invariants(plan_dict, task, old_by_id, carry_map)

    from okuro.orchestrator.plan_queue import follow_up_steps

    keep = follow_up_steps(task)

    def _follow_ups(plan_dict: dict) -> None:
        # B5 (P03) — a plan change never drops the owner's follow-up: every
        # not-started step of it is carried into the new plan.
        missing = sorted(sid for sid in keep if sid not in set(carry_map.values()))
        if missing:
            raise ValueError(
                f"FOLLOW-UP: the owner's follow-up step(s) {missing} are missing — keep "
                "each in the new plan with `carry_from: <its id>` (the owner asked for "
                "them; a re-plan never drops them)")

    instructions = "\n".join([
        "Re-plan the REMAINING work of this task. What the finished phase found:",
        *_signal_lines(signals),
        *_follow_up_lines(task, keep),
        *_pending_fanout_lines(task, config),
        "",
        "Owner invariants — a plan that breaks one is refused:",
        *_invariant_lines(task),
        *_retiring_decision_lines(task),
        "",
        "Set `replan_allowed: true` on research, probe, measurement and test steps.",
        "Do not make subtasks depend on finished subtasks; phases already run in order.",
    ])
    phases = decompose_continuation(instructions, task, config,
                                    extra_validators=[_carry, _invariants, _follow_ups],
                                    replan=True)
    for phase in phases:
        for st in phase.subtasks:
            old = old_by_id.get(carry_map.get(st.id, ""))
            if old is None:
                continue
            import copy

            for f in _CARRY_FIELDS:
                setattr(st, f, copy.deepcopy(getattr(old, f)))
    return phases


def renumber_proposal(phase_dicts: list[dict], start: int) -> list[dict]:
    """A staged plan (``_phase_to_dict`` dicts) renumbered from ``start``:
    phase ids, subtask ids ``<phase>.<n>``, dependencies and a gate's
    ``subject_from_phase`` follow. Needed because the owner gate itself took
    the id the plan was first numbered from.

    B2 (P04) — a gate's DEFAULT id ``gate-phase-<id>`` (``plan_to_phases``)
    and an option's ``skip_rounds_until:<id>`` target follow too; before, the
    question sat one phase off and a skip jumped to the wrong phase. An
    authored gate id and a target outside the proposal are left alone."""
    import copy

    dicts = copy.deepcopy(phase_dicts)
    pid_map = {d["id"]: start + i for i, d in enumerate(dicts)}
    sid_map: dict[str, str] = {}
    for d in dicts:
        for n, st in enumerate(d.get("subtasks") or [], 1):
            tail = str(st["id"]).split(".", 1)[1] if "." in str(st["id"]) else str(n)
            sid_map[str(st["id"])] = f"{pid_map[d['id']]}.{tail}"
    for d in dicts:
        new_pid = pid_map[d["id"]]
        d["id"] = new_pid
        d.pop("replan_ids", None)
        d.pop("replan_reviewed", None)
        for st in d.get("subtasks") or []:
            st["id"] = sid_map[str(st["id"])]
            st["phase"] = new_pid
            st["dependencies"] = [sid_map.get(str(x), str(x)) for x in st.get("dependencies") or []]
        gate = d.get("decision_gate")
        if isinstance(gate, dict) and gate.get("subject_from_phase"):
            try:
                gate["subject_from_phase"] = str(pid_map.get(int(gate["subject_from_phase"]),
                                                             gate["subject_from_phase"]))
            except (TypeError, ValueError):
                pass
        if isinstance(gate, dict):
            _renumber_gate(gate, pid_map)
    return dicts


def _mapped_phase(raw, pid_map: dict):
    """The new id of phase ``raw`` (any int-like form), or None."""
    try:
        return pid_map.get(int(str(raw).strip()))
    except (TypeError, ValueError):
        return None


def _renumber_gate(gate: dict, pid_map: dict) -> None:
    from okuro.orchestrator.gate_effects import EFFECT_SKIP_PREFIX

    gid = str(gate.get("id") or "")
    if gid.startswith(_DEFAULT_GATE_PREFIX):
        new = _mapped_phase(gid[len(_DEFAULT_GATE_PREFIX):], pid_map)
        if new is not None:
            gate["id"] = f"{_DEFAULT_GATE_PREFIX}{new}"
    for opt in gate.get("options") or []:
        effect = str((opt or {}).get("effect") or "").strip() if isinstance(opt, dict) else ""
        if effect.startswith(EFFECT_SKIP_PREFIX):
            new = _mapped_phase(effect[len(EFFECT_SKIP_PREFIX):], pid_map)
            if new is not None:
                opt["effect"] = f"{EFFECT_SKIP_PREFIX}{new}"


#: ``plan_to_phases``' id for a gate the planner did not name
_DEFAULT_GATE_PREFIX = "gate-phase-"


# ── the review model ───────────────────────────────────────────────────────


#: What one finished step may contribute to the review prompt, and the whole
#: phase. Bounded: the review runs on a small model.
_REPORT_CHARS = 3000
_DIGEST_CHARS = 12000


def _user_reports(task_id: str, st, ho: Optional[dict]) -> list[dict]:
    """The step's OWN user-facing report(s) — what a person reads — never the
    engine's wrapper. For a job step: ``job_run.report_id`` (the agent's own
    report, attached at settle), then ``summary_id``; for any step: the
    handover's ``artifact_refs`` with audience user. De-duplicated, in that
    order."""
    from okuro.sense.artifacts import artifact_get

    run = getattr(st, "job_run", None) or {}
    ids = [run.get("report_id"), run.get("summary_id"), *((ho or {}).get("artifact_refs") or [])]
    out, seen = [], {run.get("artifact_id")}           # the job wrapper is never a report
    for aid in ids:
        if not aid or aid in seen:
            continue
        seen.add(aid)
        try:
            art = artifact_get(str(aid), include_body=True)
        except Exception:  # noqa: BLE001 — a missing row is just not shown
            art = None
        if art and (art.get("audience") or "user") == "user" and (art.get("body") or "").strip():
            out.append(art)
    return out


def _phase_digest(task, phase) -> str:
    """What the phase review reads about a finished phase: per finished step,
    its brief (summary, decisions, open questions) AND its own user report.

    Live proof 2026-10-05: a job step's brief summary is the engine's
    mechanical wrapper ("research job … finished with exit 0"); the research
    report itself — the only place the finding was — never reached the
    reviewer, which answered "no re-plan". A job step without a report says
    so instead of passing the wrapper off as its findings."""
    lines = []
    try:
        from okuro.sense.role_handover import read_role_handover
    except Exception:  # noqa: BLE001
        read_role_handover = None
    budget = _DIGEST_CHARS
    for st in phase.subtasks:
        if st.status != "done":
            continue
        lines.append(f"- step {st.id} ({st.role}): {st.description[:200]}")
        ho = None
        if read_role_handover is not None:
            try:
                ho = read_role_handover(subtask_id=st.id, task_id=task.id)
            except Exception:  # noqa: BLE001
                ho = None
        brief = (ho or {}).get("brief") or {}
        is_job = bool(getattr(st, "job", None))
        if brief.get("summary"):
            lines.append(f"  {'engine note' if is_job else 'summary'}: {str(brief['summary'])[:600]}")
        for d in (brief.get("decisions") or [])[:5]:
            if isinstance(d, dict) and d.get("decision"):
                lines.append(f"  decision: {d['decision']}")
        for q in (brief.get("open_questions") or [])[:5]:
            lines.append(f"  open question: {q}")
        if not brief and st.output_summary and not is_job:
            lines.append(f"  output: {st.output_summary[:400]}")
        reports = _user_reports(task.id, st, ho) if budget > 0 else []
        for art in reports:
            body = str(art.get("body") or "").strip()
            take = min(_REPORT_CHARS, budget)
            if take <= 0:
                break
            cut = body[:take] + ("\n  [… report continues]" if len(body) > take else "")
            budget -= len(cut)
            lines.append(f"  report \"{str(art.get('title') or '')[:120]}\":")
            lines += [f"    {ln}" for ln in cut.splitlines()]
        if is_job and not reports:
            lines.append("  (no report found for this job step — only the engine note above)")
    return "\n".join(lines) or "(no finished step in this phase)"


def _remaining_digest(task) -> str:
    from okuro.orchestrator.state import SUPERSEDEABLE_STATUSES

    lines = []
    for p in sorted(task.phases, key=lambda p: p.id):
        todo = [st for st in p.subtasks if st.status in SUPERSEDEABLE_STATUSES]
        gate = p.decision_gate if (p.decision_gate and p.decision_gate.status == "pending") else None
        if not todo and not gate:
            continue
        lines.append(f"Phase {p.id} — {p.name}" + (f" [asks the owner: {gate.prompt[:160]}]" if gate else ""))
        lines += [f"- {st.id} ({st.role}): {st.description[:160]}" for st in todo]
    return "\n".join(lines)


def _parse_verdict(text: str) -> Optional[dict]:
    import re

    m = re.search(r"\{.*\}", text or "", re.DOTALL)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def _bridge_invoke(*, prompt: str, capability: str, system_prompt: str, **_):
    """The review model call — a stateless ``okuro.bridge.invoke.invoke``
    (tool=True: no tool surface, it only reads the prompt). One seam, so a
    test package can swap it for a stub (tests/orchestrator/conftest.py)."""
    from okuro.bridge.invoke import invoke

    return invoke(prompt=prompt, capability=capability, tool=True,
                  system_prompt=system_prompt)


def ask_review(task, phase, signals, *, invoke_fn=None) -> dict:
    """The small-model verdict for one settled phase.

    Conservative and evidence-bound: ``replan`` is True only with a quoted
    ``finding`` and the ``source_ref`` it came from. When the model is
    unavailable the answer is "no" — unless a step itself signalled, in which
    case the step's word stands (a lost review must not drop a step's finding).
    """
    prompt = "\n".join([
        f"Task: {task.description[:600]}",
        "",
        f"Phase {phase.id} — {phase.name} — just finished. What its steps reported:",
        _phase_digest(task, phase),
        "",
        "Signals the steps sent (empty = none):",
        *(_signal_lines(signals) or ["(none)"]),
        "",
        "The REMAINING plan:",
        _remaining_digest(task) or "(nothing)",
        "",
        "Does anything reported above CONTRADICT or INVALIDATE a named remaining step "
        "(wrong target, missing dependency, impossible step, a cheaper path the plan "
        "ignores)? Answer no unless a report says so explicitly.",
        'Reply with JSON only: {"replan": true|false, "finding": "<exact quote from a '
        'report>", "source_ref": "<step id>", "instruction": "<what the remaining plan '
        'must achieve instead>"}',
    ])
    if invoke_fn is None:
        invoke_fn = _bridge_invoke
    result = None
    if invoke_fn is not None:
        try:
            result = invoke_fn(prompt=prompt, capability="fast", tool=True, system_prompt=_SYSTEM)
        except Exception as exc:  # noqa: BLE001
            logger.warning("replan review: invoke failed: %r", exc)
    verdict = None
    if isinstance(result, dict) and result.get("success"):
        verdict = _parse_verdict(str(result.get("output", "")))
    if verdict is None:
        return {"replan": bool(signals), "finding": "", "source_ref": "",
                "instruction": "", "note": "review model unavailable"}
    finding = str(verdict.get("finding") or "").strip()
    source = str(verdict.get("source_ref") or "").strip()
    wants = bool(verdict.get("replan"))
    out = {"replan": wants and bool(finding) and bool(source), "finding": finding[:500],
           "source_ref": source[:120], "instruction": str(verdict.get("instruction") or "")[:1500]}
    if wants and not out["replan"]:
        out["note"] = "re-plan asked without a quoted finding — treated as no"
    return out


# ── owner surfaces + the diff ──────────────────────────────────────────────


_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")


def consequence(req: dict, reason: str = "") -> str:
    """What a finding MEANS for the plan, in the signal's own words: the
    first sentence of its ``instruction`` ("re-ask … at the actual total of
    40.1 GB …, since the consent given used 12 GB"), "" when it only repeats
    the reason (a step signal fills the instruction from the reason).

    The owner surfaces state the finding AND this — a bare finding ("12 GB is
    the owner's earlier pre-consent figure", MEASURED task-20261012-104210
    09:01) does not say why the plan changes."""
    text = " ".join(str((req or {}).get("instruction") or "").split())
    reason = " ".join(str(reason or (req or {}).get("reason") or "").split())
    if not text or text.rstrip(".").lower() == reason.rstrip(".").lower():
        return ""
    first = _SENTENCE_END.split(text, maxsplit=1)[0].strip()
    return first if len(first) <= 300 else first[:299].rstrip() + "…"


def _diff_body(task, phase, signals, new_phases, removed_gates, *, applied: bool) -> str:
    from okuro.orchestrator.state import SUPERSEDEABLE_STATUSES

    removed = [(st.id, st.description) for p in task.phases for st in p.subtasks
               if st.status in SUPERSEDEABLE_STATUSES]
    lines = [f"# Plan change after step {phase.id} — {phase.name}", "",
             "**Applied.**" if applied else "**Proposed — waiting for your decision.**", "",
             "## Why"]
    for s in signals:
        req = (s.replan or {}).get("request") or {}
        reason = req.get("reason") or s.text
        lines.append(f"- {reason}")
        # A finding the reason already says is not a second line (MEASURED
        # 09:01: the review's finding IS its reason — it read twice).
        lines += [f"  - {f}" for f in (req.get("findings") or [])[:5]
                  if " ".join(str(f).split()) != " ".join(str(reason).split())]
        what = " ".join(str(req.get("instruction") or "").split())
        if what and consequence(req, reason):
            lines.append(f"- What the plan must do now: {what}")
    lines += ["", "## Steps removed (not started)", "| Step | What |", "|---|---|"]
    lines += [f"| {sid} | {desc[:140]} |" for sid, desc in removed] or ["| — | nothing |"]
    lines += ["", "## Steps added", "| Step | What | Asks you first |", "|---|---|---|"]
    for p in new_phases:
        g = p.decision_gate.prompt[:100] if p.decision_gate else ""
        for st in p.subtasks:
            lines.append(f"| {st.id} | {st.description[:140]} | {g} |")
            g = ""
    if removed_gates:
        lines += ["", "## Questions that would no longer be asked"]
        lines += [f"- {gid}" for gid in removed_gates]
    # B5 (P07) — a drawn step the new plan does not carry loses what its
    # author drew (job, criteria, contracts): say so before anyone answers.
    kept_nodes = {st.node_id for p in new_phases for st in p.subtasks if st.node_id}
    lost = [(st.id, st.node_id, st.description) for p in task.phases for st in p.subtasks
            if st.status in SUPERSEDEABLE_STATUSES and st.node_id and st.node_id not in kept_nodes]
    if lost:
        lines += ["", "## Drawn steps not carried over (their drawn job and criteria go with them)",
                  "| Step | Node | What |", "|---|---|---|"]
        lines += [f"| {sid} | {nid} | {desc[:120]} |" for sid, nid, desc in lost]
    from okuro.orchestrator.plan_queue import follow_up_steps

    kept = follow_up_steps(task)
    if kept:
        lines += ["", "## Your follow-ups — kept", *[f"- {sid}" for sid in sorted(kept)]]
    return "\n".join(lines)


def _write_diff(task, phase, signals, new_phases, removed_gates, *, applied: bool) -> str:
    try:
        from okuro.sense.artifacts import artifact_write

        first = (signals[0].replan or {}) if signals else {}
        reason = ((first.get("request") or {}).get("reason") or "findings")[:120]
        aid = artifact_write(
            kind="plan",
            # Named for the step, as its heading: the question names this
            # document ("This decision is about …") right under its own
            # words — a title carrying the finding said it twice.
            title=f"Plan change after step {phase.id} — {phase.name}"[:200],
            summary=("Applied" if applied else "Proposed") + f" re-plan of the remaining work: {reason}",
            body=_diff_body(task, phase, signals, new_phases, removed_gates, applied=applied),
            media_type="text/markdown", task_id=task.id,
            subtask_id=str(first.get("from_subtask") or "") or None,
            audience="user", created_by="okuro-replan",
        )
        return "" if str(aid).startswith("REJECTED") else str(aid)
    except Exception as exc:  # noqa: BLE001 — the diff is a view, never the gate
        logger.warning("[%s] replan diff artifact not written: %r", task.id, exc)
        return ""


def _arm_gates(task, tasks_dir: Path) -> None:
    """I3 — a plan carrying gates on a task with gates off would have them
    settled by policy (``settle_gates_by_policy``): an invariant answered by
    nobody. Arm the task instead of refusing the plan."""
    from okuro.orchestrator.state import load_task, save_task_meta

    if getattr(task, "gates_enabled", False):
        return
    fresh = load_task(task.id, tasks_dir)
    fresh.gates_enabled = True
    save_task_meta(fresh, tasks_dir)
    task.gates_enabled = True


def _would_change(task) -> tuple[list[str], list[str]]:
    """(not-started subtask ids, pending gate ids of the phases a swap would
    empty) — what a STAGED plan would remove, kept on the signal for the
    owner's view."""
    from okuro.orchestrator.state import FINISHED_STATUSES, SUPERSEDEABLE_STATUSES

    subs = [st.id for p in task.phases for st in p.subtasks if st.status in SUPERSEDEABLE_STATUSES]
    gates = [p.decision_gate.id for p in task.phases
             if p.decision_gate is not None and p.decision_gate.status == "pending"
             and not str(p.decision_gate.id).startswith("gate-replan-")
             and all(st.status in FINISHED_STATUSES or st.status in SUPERSEDEABLE_STATUSES
                     for st in p.subtasks)]
    return subs, gates


def _owner_gate(task, phase, signals, tasks_dir: Path, *, kind: str, note: str,
                proposal: Optional[list] = None, diff_id: str = "",
                unplannable: bool = False) -> str:
    """Append an empty phase carrying the owner's question and close the
    signals as ``needs_owner`` (a blocked step's dependents stay held).
    ``unplannable`` marks the signals as asked BECAUSE no valid plan came
    back — the one question his answer cannot settle a second time."""
    from okuro.orchestrator.state import (
        REPLAN_GATE_PREFIX, DecisionGate, DecisionGateOption, Phase, append_phases,
        load_task, settle_replans,
    )

    first = (signals[0].replan or {}) if signals else {}
    req = first.get("request") or {}
    who = first.get("from_subtask") or f"phase {phase.id}"
    reason = req.get("reason") or (signals[0].text if signals else "")
    gid = f"{REPLAN_GATE_PREFIX}{signals[0].id}" if signals else f"{REPLAN_GATE_PREFIX}{phase.id}"
    # B5 — a re-based proposal is asked again: a fresh question, never the
    # id of the one already answered.
    from okuro.orchestrator.gate_identity import fresh_id, taken_ids

    gid = fresh_id(gid, taken_ids(load_task(task.id, tasks_dir)))
    stop = DecisionGateOption(id="stop", label="stop — end the task here",
                              description="Nothing else runs; the task ends as stopped.",
                              risk="LOW", effect="stop")
    if kind == "workflow_fix":
        # Owner decision 2026-10-11 (path B): offered, never applied unasked.
        to_rev, from_rev = first.get("workflow_rev"), first.get("workflow_from_rev")
        prompt = (f"{reason} — use v{to_rev} for the steps not started yet, keep "
                  f"v{from_rev}, or stop? (The document above shows what changes.)")
        options = [
            DecisionGateOption(id="use", label=f"use v{to_rev}", recommended=True,
                               description=f"The steps not started yet run as v{to_rev} "
                                           "draws them; finished steps stay as they are.",
                               effect="replan"),
            DecisionGateOption(id="keep", label=f"keep v{from_rev}",
                               description=f"This run goes on as v{from_rev}; the fix "
                                           "applies to the next run.",
                               effect="replan_revert"),
            stop,
        ]
    elif kind == "approval":
        so = consequence(req, reason)
        prompt = (f"Step {who} found: {str(reason).rstrip('.')}."
                  + (f" What this changes: {so}" if so else "")
                  + " The rest of the plan was re-made from it "
                  "(the document above shows what changes). Use the new plan?")
        options = [
            DecisionGateOption(id="use", label="use the new plan", recommended=True,
                               description="Replace the steps not yet started with the new ones.",
                               effect="replan"),
            DecisionGateOption(id="keep", label="keep the current plan",
                               description="The planned steps run as they are.",
                               effect="replan_revert"),
            stop,
        ]
    elif kind == "malformed":
        problems = "; ".join(str(p) for s in signals
                             for p in ((s.replan or {}).get("problems") or []))[:200]
        prompt = (f"Step {who} sent a re-plan signal that could not be read"
                  + (f" ({problems})" if problems else "")
                  + ". Its report is above. How should the task continue?")
        options = [
            DecisionGateOption(id="replan", label="re-plan the rest from the step's report",
                               recommended=True, effect="replan",
                               description=f"Re-plan the remaining work from step {who}'s report."),
            DecisionGateOption(id="keep", label="keep the current plan",
                               description="The planned steps run as they are.",
                               effect="replan_revert"),
            stop,
        ]
    else:
        so = consequence(req, reason)
        prompt = (f"Step {who} cannot go on as planned: {str(reason).rstrip('.')}."
                  + (f" What this changes: {so}" if so else "")
                  + " How should the task continue?")
        options = []
        for s in signals:
            for o in ((s.replan or {}).get("request") or {}).get("options") or []:
                # The gate's own stop ends the run; a step option of the same
                # id would be a second, ambiguous answer (live proof
                # 2026-10-05: the research step offered "stop" itself).
                if str(o.get("id")) == "stop" or any(x.id == str(o.get("id")) for x in options):
                    continue
                options.append(DecisionGateOption(
                    id=str(o.get("id")), label=str(o.get("label")),
                    description=str(o.get("instruction") or o.get("description") or o.get("label")),
                    pros=str(o.get("pros") or ""), cons=str(o.get("cons") or ""),
                    risk=str(o.get("risk") or ""), recommended=bool(o.get("recommended")),
                    effect="replan"))
            if options:
                break
        if not options:
            options = [
                DecisionGateOption(id="replan", label="re-plan the rest", recommended=True,
                                   description=req.get("instruction") or reason, effect="replan"),
                DecisionGateOption(id="keep", label="keep the current plan",
                                   description="The planned steps run as they are.",
                                   effect="replan_revert"),
            ]
        options.append(stop)
    gate = DecisionGate(id=gid, prompt=prompt[:600], options=options)
    if diff_id:
        try:
            from okuro.orchestrator.gate_subject import gate_subject_for

            gate.subject_artifact_id, gate.subject_sha256 = gate_subject_for(diff_id)
        except Exception as exc:  # noqa: BLE001 — an unpinned subject still asks
            logger.warning("[%s] replan gate subject not pinned: %r", task.id, exc)
    # B10 (B8 open point O2) — armed FIRST: append_phases saves the plan, and
    # a plan saved with gates off settles every plain question by its
    # recommendation (state.settle_gates_by_policy) — the owner's question
    # was answered "re-plan" by policy before he saw it (MEASURED in
    # test_o2_replan_owner_gate_is_not_settled_by_policy_on_a_gates_off_task).
    _arm_gates(task, tasks_dir)
    fresh = load_task(task.id, tasks_dir)
    next_id = max((p.id for p in fresh.phases), default=0) + 1
    # B4 (P10) — kind "plan_change": a plan change, not a step of work (no
    # parts, never reviewed, a plan-change card in the feed).
    append_phases(fresh, [Phase(id=next_id, name="Plan change — your decision",
                                subtasks=[], decision_gate=gate, replan_reviewed=True,
                                kind="plan_change")], tasks_dir)
    # The id the plan holds: the append re-checks it against the saved plan
    # (gate_identity.unique_gate_ids renames in place) — the signals link to it.
    gid = gate.id
    extra = {"gate_id": gid}
    if unplannable:
        extra[UNPLANNABLE_KEY] = True
    if proposal is not None:
        from okuro.orchestrator.state import current_plan_rev

        extra["proposal"] = proposal
        extra["would_supersede"], extra["would_retire"] = _would_change(task)
        # B5 — the plan revision the proposal was made against: an answer
        # that arrives after the plan moved re-bases it, never applies it.
        extra["proposal_rev"] = current_plan_rev(fresh)
    if diff_id:
        extra["diff_artifact_id"] = diff_id
    settle_replans(task, [s.id for s in signals], "needs_owner", note, tasks_dir, extra=extra)
    # The phase is reviewed; the owner's answer re-opens the signals (status
    # pending), and pending signals bring the review back on their own.
    _mark_reviewed(task, phase.id, tasks_dir)
    _log(task.id, tasks_dir, {"type": "replan_owner_gate", "gate_id": gid, "kind": kind,
                              "signals": [s.id for s in signals], "note": note[:300]})
    _activity(task.id, tasks_dir, f"Plan change needs you: {prompt[:200]}", stage="replan_owner_gate")
    return gid


def signals_for_gate(task, gate_id: str) -> list:
    return [i for i in (getattr(task, "interventions", None) or [])
            if i.kind == "replan" and (i.replan or {}).get("gate_id") == gate_id
            and (i.replan or {}).get("status") == "needs_owner"]


def apply_owner_choice(task, gate, option, *, revert: bool) -> dict:
    """Effect ``replan`` / ``replan_revert`` — IN PLACE on ``task`` inside the
    resolver's lock (``gate_effects.apply_effect``); the caller saves. Only the
    linked signals change; the engine does the work on its next pass."""
    linked = signals_for_gate(task, gate.id)
    from okuro.orchestrator.plan_queue import follow_ups_for_gate

    follow_ups = follow_ups_for_gate(task, gate.id)
    if not linked and not follow_ups:
        raise ValueError(f"gate {gate.id}: no re-plan signal waits on this gate")
    now = _now()
    # B8 (P12) — a follow-up the planner could not plan: "try again" queues
    # it again with a fresh budget, "drop it" closes it unplanned.
    for f in follow_ups:
        ch = dict(f.change or {})
        if revert:
            ch.update(status="dropped", note="the owner dropped it", closed_at=now)
        else:
            ch.update(status="queued", plan_attempts=0, owner_choice=str(option.id))
        f.change = ch
    # "keep the current plan" — "The planned steps run as they are." — means
    # exactly that: a blocked step's held dependents are released and run,
    # as the owner's card says. The skip of state.skip_held_dependents is for
    # closures he did not word (settle_replans: failed / refused-without-swap).
    for s in linked:
        rp = dict(s.replan or {})
        if revert:
            rp.pop("proposal", None)
            rp.update(status="refused", note="the owner kept the current plan", settled_at=now)
        else:
            rp.update(status="pending", owner_choice=str(option.id))
            if rp.get("proposal"):
                rp["approved"] = True
            else:
                req = dict(rp.get("request") or {})
                req["instruction"] = (option.description or option.label or req.get("instruction", ""))
                req["needs_owner"] = False
                rp["request"] = req
        s.replan = rp
    return {"effect": "replan_revert" if revert else "replan",
            "signals": [s.id for s in linked], "follow_ups": [f.id for f in follow_ups]}


def record_owner_answer(task, gate, option, effect: str, tasks_dir: Path) -> bool:
    """A keep or stop answer on a plan-change question leaves its row in the
    activity log, in the shape of the asked / applied rows (fb55aa4a: a plan
    change is no node of the Pipeline, so the log is where every change and
    its outcome stays traceable). Called after the answer is saved; True
    when a row was written."""
    if effect not in ("replan_revert", "stop"):
        return False
    linked = [i for i in (getattr(task, "interventions", None) or [])
              if (i.kind == "replan" and (i.replan or {}).get("gate_id") == gate.id)
              or (i.kind == "continuation" and (getattr(i, "change", None) or {}).get("gate_id") == gate.id)]
    if not linked:
        return False
    if effect == "stop":
        stage, words = "replan_stopped", "Plan change not made: you stopped the task"
    else:
        stage, words = "replan_kept", "Plan change not made: you kept the current plan"
    _activity(task.id, tasks_dir, f"{words} ({getattr(option, 'label', '') or option.id})",
              stage=stage, gate_id=gate.id)
    return True


def close_signals_for_stop(task, gate, why: str) -> bool:
    """Effect ``stop`` on a re-plan gate: close its signals (``refused``).
    Returns True when ``gate`` was a re-plan gate (stop then spans the whole
    remaining plan, not just the phases after the gate)."""
    linked = signals_for_gate(task, gate.id)
    for s in linked:
        rp = dict(s.replan or {})
        rp.pop("proposal", None)
        rp.update(status="refused", note=why, settled_at=_now())
        s.replan = rp
    return bool(linked)


# ── the review itself ──────────────────────────────────────────────────────


def _review_target(task):
    from okuro.orchestrator.state import pending_replans, phase_settled

    for phase in sorted(task.phases, key=lambda p: p.id):
        if not phase_settled(task, phase.id):
            return None
        if pending_replans(task, phase_id=phase.id):
            return phase
        if not phase.replan_reviewed:
            return phase
    return None


def _nothing_to_review(task, phase) -> bool:
    """No LLM for a phase without finished work of its own (empty, all
    superseded) or one the run already moved past (resumed old task)."""
    if not any(st.status == "done" for st in phase.subtasks):
        return True
    later_started = any(st.status not in ("pending", "approved", "superseded")
                        for p in task.phases if p.id > phase.id for st in p.subtasks)
    return later_started


def _mark_reviewed(task, phase_id: int, tasks_dir: Path) -> None:
    from okuro.orchestrator.state import load_task, save_plan

    fresh = load_task(task.id, tasks_dir)
    for p in fresh.phases:
        if p.id == phase_id:
            p.replan_reviewed = True
    save_plan(fresh, tasks_dir)


def _check(task, tasks_dir, phase, verdict: str, **fields) -> None:
    _log(task.id, tasks_dir, {"type": "replan_check", "phase_id": phase.id,
                              "verdict": verdict, **fields})
    # Durable on the phase too, so the owner's view needs no log scan.
    from okuro.orchestrator.state import load_task, save_plan

    fresh = load_task(task.id, tasks_dir)
    for p in fresh.phases:
        if p.id == phase.id:
            p.replan_check = {"verdict": verdict, "at": _now(),
                              **{k: v for k, v in fields.items()
                                 if k in ("reason", "finding", "source_ref", "note") and v}}
    save_plan(fresh, tasks_dir)
    label = {"no": "no re-plan needed", "replan": "re-plan needed",
             "skipped": "skipped", "forced": "a step cannot proceed — re-planning",
             "advisory": "a finding noted; the step never changes the plan"}.get(verdict, verdict)
    _activity(task.id, tasks_dir, f"Plan review after step {phase.id}: {label}",
              stage="replan_check", phase_id=phase.id)


def phase_review(task, config, *, invoke_fn=None) -> bool:
    """Run the review for the lowest settled, unreviewed phase. Returns True
    when it changed anything (the caller reloads and loops), False when there
    is nothing to review."""
    from okuro.orchestrator.state import (
        SUPERSEDEABLE_STATUSES, _phase_to_dict, _phases_from_plan, load_task,
        pending_replans, record_intervention, replace_remaining, settle_replans,
    )

    tasks_dir = config.tasks_dir
    task = load_task(task.id, tasks_dir)
    changed = False
    phase = _review_target(task)
    while phase is not None and not pending_replans(task, phase_id=phase.id) \
            and _nothing_to_review(task, phase):
        _mark_reviewed(task, phase.id, tasks_dir)
        task = load_task(task.id, tasks_dir)
        changed = True
        phase = _review_target(task)
    if phase is None:
        return changed

    signals = pending_replans(task, phase_id=phase.id)
    fixes = [s for s in signals
             if ((s.replan or {}).get("request") or {}).get("kind") == "workflow_fix"]
    if fixes:
        # B5 — a newer workflow revision is its own plan change: compiled,
        # not planned by a model, and never mixed with a step's findings.
        return _workflow_fix(task, phase, fixes[0], tasks_dir)
    unreadable = [s for s in signals if (s.replan or {}).get("status") == "malformed"]
    if unreadable:
        # A signal nobody can read is still a signal: the owner decides,
        # with the step's report as the basis. Never a silent "no".
        _check(task, tasks_dir, phase, "forced", reason="a re-plan signal could not be read")
        _owner_gate(task, phase, signals, tasks_dir, kind="malformed",
                    note="a re-plan signal could not be read")
        return True
    remaining = [st for p in task.phases for st in p.subtasks if st.status in SUPERSEDEABLE_STATUSES]
    blocked = [s for s in signals if ((s.replan or {}).get("request") or {}).get("kind") == "blocked"]
    owner_said = [s for s in signals if (s.replan or {}).get("owner_choice")]

    if not signals:
        if not remaining:
            _check(task, tasks_dir, phase, "skipped", reason="no work left to re-plan")
            _mark_reviewed(task, phase.id, tasks_dir)
            return True
        if applied_count(task) >= MAX_APPLIED:
            _check(task, tasks_dir, phase, "skipped", reason=f"re-plan limit {MAX_APPLIED} reached")
            _mark_reviewed(task, phase.id, tasks_dir)
            return True
        # WP A4 — the phase review switched off for this run (run option /
        # the workflow's graph.replan_review): no model call; a signal a
        # step DID send is still decided (the branches below).
        if not getattr(task, "replan_review", True):
            _check(task, tasks_dir, phase, "skipped",
                   reason="the phase review is off for this run")
            _mark_reviewed(task, phase.id, tasks_dir)
            return True
        # WP A4 — a step drawn with ``no_replan`` never changes the plan: a
        # phase whose finished work is all such steps has nothing the review
        # could act on (no model call), and findings the review sources to
        # such a step close as advisory below.
        fixed = {st.id for st in phase.subtasks if getattr(st, "no_replan", False)}
        if not any(st.status == "done" and st.id not in fixed for st in phase.subtasks):
            _check(task, tasks_dir, phase, "skipped",
                   reason="the steps of this phase never change the plan")
            _mark_reviewed(task, phase.id, tasks_dir)
            return True
        verdict = ask_review(task, phase, [], invoke_fn=invoke_fn)
        if verdict["replan"] and verdict["source_ref"] in fixed:
            _check(task, tasks_dir, phase, "advisory", **{
                **verdict, "note": "the step never changes the plan — finding kept, not planned"})
            _mark_reviewed(task, phase.id, tasks_dir)
            return True
        _check(task, tasks_dir, phase, "replan" if verdict["replan"] else "no", **verdict)
        if not verdict["replan"]:
            _mark_reviewed(task, phase.id, tasks_dir)
            return True
        record_intervention(
            task.id, verdict["instruction"] or verdict["finding"], tasks_dir, kind="replan",
            source=f"engine:phase-{phase.id}",
            replan={"status": "pending", "phase_id": phase.id, "from_subtask": verdict["source_ref"],
                    "request": {"kind": "findings", "reason": verdict["finding"][:300],
                                "findings": [verdict["finding"][:200]],
                                "instruction": verdict["instruction"] or verdict["finding"]}})
        task = load_task(task.id, tasks_dir)
        signals = pending_replans(task, phase_id=phase.id)
    elif blocked or owner_said:
        _check(task, tasks_dir, phase, "forced",
               reason="a step cannot proceed" if blocked else "the owner chose")
    else:
        verdict = ask_review(task, phase, signals, invoke_fn=invoke_fn)
        _check(task, tasks_dir, phase, "replan" if verdict["replan"] else "no", **verdict)
        if not verdict["replan"]:
            settle_replans(task, [s.id for s in signals], "declined",
                           verdict.get("note") or "the phase review found no reason to change the plan",
                           tasks_dir)
            _mark_reviewed(task, phase.id, tasks_dir)
            return True

    ids = [s.id for s in signals]
    approved = next((s for s in signals if (s.replan or {}).get("approved")
                     and (s.replan or {}).get("proposal")), None)
    if approved is not None and _stale(task, approved):
        # B5 — the owner approved a plan made against an older revision of
        # this plan. Applying it would replace steps nobody showed him: it is
        # re-planned on the current plan and decided again below.
        _rebase_staged(task, signals, tasks_dir)
        task = load_task(task.id, tasks_dir)
        signals = pending_replans(task, phase_id=phase.id)
        approved = None
    if approved is not None:
        start = max((p.id for p in task.phases), default=0) + 1
        dicts = renumber_proposal(approved.replan["proposal"], start)
        new_phases = _phases_from_plan({"phases": dicts}, task.id)
        return _apply(task, phase, signals, new_phases, tasks_dir, removed=[])

    # The limit stops okuro re-planning on its own. A signal the OWNER chose
    # ("improve it", his "re-plan" on a question) is planned: asking him the
    # same thing again would loop on his own answer.
    if applied_count(task) >= MAX_APPLIED and not owner_said:
        _owner_gate(task, phase, signals, tasks_dir, kind="question",
                    note=f"re-plan limit {MAX_APPLIED} reached")
        return True
    try:
        new_phases = decompose_replan(task, signals, config)
    except Exception as exc:  # noqa: BLE001 — refused twice, or the planner failed
        _log(task.id, tasks_dir, {"type": "replan_refused", "signals": ids, "error": str(exc)[:500]})
        # Only a signal the owner was asked about BECAUSE no plan came back,
        # and answered, closes here; any other signal of the batch (one
        # recorded while his question was open) is new to him: asked once.
        asked = [s for s in signals if (s.replan or {}).get("owner_choice")
                 and (s.replan or {}).get(UNPLANNABLE_KEY)]
        fresh_ones = [s for s in signals if s not in asked]
        if asked:
            _owner_choice_unplannable(task, phase, asked, exc, tasks_dir)
        if fresh_ones:
            _owner_gate(task, phase, fresh_ones, tasks_dir, kind="question",
                        note=f"no valid plan: {str(exc)[:300]}", unplannable=True)
        return True

    from okuro.orchestrator.gate_identity import taken_ids

    kept_ids = taken_ids(new_phases)
    removed = [p.decision_gate.id for p in task.phases
               if p.decision_gate is not None and p.decision_gate.status == "pending"
               and not p.decision_gate.invariant
               and p.decision_gate.id not in kept_ids
               and p.subtasks and all(st.status in SUPERSEDEABLE_STATUSES or st.status in ("superseded", "skipped")
                                      for st in p.subtasks)]
    asked = any(((s.replan or {}).get("request") or {}).get("needs_owner") for s in signals)
    # B3 / owner decision D4=A — a drawn workflow is the owner's authored
    # plan: the phase review runs on it like on any plan, but re-planning it
    # always asks, never auto-applies (matrix P07: the review could swap
    # authored steps and lose their node_id / job / contracts unasked).
    drawn = bool((getattr(task, "workflow_id", "") or "").strip())
    if not getattr(task, "auto_replan", True) or removed or asked or drawn:
        diff_id = _write_diff(task, phase, signals, new_phases, removed, applied=False)
        why = ("auto_replan is off" if not getattr(task, "auto_replan", True)
               else f"questions would be removed: {', '.join(removed)}" if removed
               else "the step asked for the owner" if asked
               else "a drawn workflow never changes without you")
        _owner_gate(task, phase, signals, tasks_dir, kind="approval", note=why,
                    proposal=[_phase_to_dict(p) for p in new_phases], diff_id=diff_id)
        return True
    return _apply(task, phase, signals, new_phases, tasks_dir, removed=removed)


#: On a re-plan signal: it was put to the owner because the planner found no
#: valid plan (``_owner_gate(unplannable=True)``). Kept through his answer.
UNPLANNABLE_KEY = "asked_unplannable"


def _owner_choice_unplannable(task, phase, signals, exc: BaseException, tasks_dir: Path) -> bool:
    """The planner found no valid plan, the owner was asked how to go on, and
    the planner still found none for his answer. Asking him again would put
    the SAME question to him a second time (task-20261015-114946: the answer
    to gate-replan-…-862583 came back as gate-replan-…-862583-2, word for
    word): a planner failure is okuro's, his answer cannot fix it. A choice
    he made on another question (an "improve it") is still asked once when it
    cannot be planned — that question is new to him. Never loop on it: the
    signals close ``failed`` with the planner's reason, the phase counts as
    reviewed and the rest of the current plan runs on. A blocked step's held
    dependents are skipped, never released (``settle_replans`` →
    ``state.skip_held_dependents``). The note, the log and the activity feed
    say so and name each skipped step with the step it needed; the owner can
    still stop the run."""
    from okuro.orchestrator.state import held_dependents, settle_replans

    held = held_dependents(task, signals)            # what settle_replans skips
    skipped = "; ".join(f"{', '.join(ids)} (needed {src})" for src, ids in held.items())
    note = (f"the plan change you chose could not be made ({str(exc)[:150]}) — the rest "
            "of the current plan runs on" + (f"; skipped: {skipped}" if skipped else ""))
    settle_replans(task, [s.id for s in signals], "failed", note, tasks_dir)
    _mark_reviewed(task, phase.id, tasks_dir)
    _activity(task.id, tasks_dir, f"Plan change not made: {note}"[:500], stage="replan_failed")
    return True


def _apply(task, phase, signals, new_phases, tasks_dir: Path, *, removed) -> bool:
    from okuro.orchestrator.state import replace_remaining

    # I6 at the apply — covers the owner-approved staged proposal too, which
    # never went through the planner's validator. Refused: the owner decides
    # how to go on, the old plan (and its gate) stays as it is.
    dropped = retired_owner_decisions(task, [p.decision_gate for p in new_phases])
    if dropped:
        ids = [s.id for s in signals]
        _log(task.id, tasks_dir, {"type": "replan_refused", "signals": ids,
                                  "error": "I6: owner decision dropped: "
                                           + ", ".join(g.id for g in dropped)})
        _owner_gate(task, phase, signals, tasks_dir, kind="question",
                    note=("the new plan would drop your decision "
                          + ", ".join(g.id for g in dropped)))
        return True
    diff_id = _write_diff(task, phase, signals, new_phases, removed, applied=True)
    if any(p.decision_gate is not None for p in new_phases):
        _arm_gates(task, tasks_dir)
    out = replace_remaining(task, new_phases, [s.id for s in signals], tasks_dir,
                            extra={"diff_artifact_id": diff_id} if diff_id else None,
                            revision_extra=_kept(task, tasks_dir))
    _mark_reviewed(task, phase.id, tasks_dir)
    _activity(task.id, tasks_dir,
              f"Plan changed after step {phase.id}: {len(out['superseded'])} step(s) replaced, "
              f"{sum(len(p.subtasks) for p in new_phases)} new", stage="replan_applied",
              diff_artifact_id=diff_id)
    return True


def _kept(task, tasks_dir: Path) -> dict:
    """B5 — what a plan change keeps that the owner should see on its card:
    the owner's follow-ups (P03) and the drawn fan-outs still waiting for
    their list (P05; they are added after the new plan)."""
    from okuro.orchestrator.plan_queue import follow_up_steps

    out: dict = {}
    kept = sorted(set(follow_up_steps(task).values()))
    if kept:
        out["kept_follow_ups"] = kept
    if (getattr(task, "workflow_id", "") or "").strip():
        try:
            from okuro.orchestrator.workflow_run import pending_fanouts

            fans = sorted(pending_fanouts(task, tasks_dir))
        except Exception:  # noqa: BLE001 — a card detail, never the change
            fans = []
        if fans:
            out["kept_fanouts"] = fans
    return out


def _stale(task, sig) -> bool:
    """A staged proposal made against an older plan revision."""
    from okuro.orchestrator.state import current_plan_rev

    made = (sig.replan or {}).get("proposal_rev")
    return made is not None and int(made) != current_plan_rev(task)


def _rebase_staged(task, signals, tasks_dir: Path) -> None:
    """Drop the stale staged proposal from ``signals`` (the owner's choice
    stays on record) and log the re-base."""
    from okuro.orchestrator.state import (
        _locked_task_dir, current_plan_rev, load_task, save_task_meta,
    )

    ids = {s.id for s in signals}
    with _locked_task_dir(task.id, tasks_dir):
        fresh = load_task(task.id, tasks_dir)
        made = None
        for i in fresh.interventions:
            if i.id in ids and (i.replan or {}).get("proposal"):
                rp = dict(i.replan)
                made = rp.get("proposal_rev", made)
                for k in ("proposal", "approved", "would_supersede", "would_retire"):
                    rp.pop(k, None)
                rp["rebased_from"] = made
                i.replan = rp
        save_task_meta(fresh, tasks_dir)
        now = current_plan_rev(fresh)
    _log(task.id, tasks_dir, {"type": "plan_change_rebased", "entries": sorted(ids),
                              "base_rev": made, "applied_on_rev": now})
    _activity(task.id, tasks_dir, "The plan changed since you approved a plan change — "
              "it is re-made on the current plan and asked again", stage="replan_rebased")


def owner_asks(task, gate) -> bool:
    """B5 — a plan-change question only the OWNER answers: a re-plan of a
    drawn workflow (D4 = A) and the offer of a newer workflow revision
    (2026-10-11, path B). The autopilot never answers them — an answer from
    it would be the auto-apply both decisions rule out."""
    from okuro.orchestrator.state import REPLAN_GATE_PREFIX

    gid = str(getattr(gate, "id", "") or "")
    if not gid.startswith(REPLAN_GATE_PREFIX):
        return False
    if (getattr(task, "workflow_id", "") or "").strip():
        return True
    # B8 (P12) — the owner's own follow-up that could not be planned: only the
    # owner tries it again or drops it (the autopilot would retry forever).
    if any(i.kind == "continuation" and (i.change or {}).get("gate_id") == gid
           for i in (getattr(task, "interventions", None) or [])):
        return True
    # B10 (O1) — the same for a council the planner could not plan.
    graph = getattr(task, "graph", None)
    if graph is not None and any(getattr(n, "plan_gate", "") == gid for n in graph.nodes):
        return True
    return any(((i.replan or {}).get("request") or {}).get("kind") == "workflow_fix"
               for i in (getattr(task, "interventions", None) or [])
               if i.kind == "replan" and (i.replan or {}).get("gate_id") == gid)


def _workflow_fix(task, phase, sig, tasks_dir: Path) -> bool:
    """The offer of a newer revision of the task's workflow (a ``replan``
    signal of kind ``workflow_fix``, recorded by ``plan_queue``).

    Not answered yet → the steps not started are compiled from that revision
    (``workflow_run.workflow_fix_phases``) and put to the owner: use / keep /
    stop. A revision that changes nothing still to run is closed without a
    question. Answered "use" → compiled AGAIN against the current plan (an
    answer after the plan moved is re-based by construction), swapped in by
    ``replace_remaining`` and the run's pin moves to that revision."""
    from okuro.orchestrator.authority import OwnerDecisionDropped
    from okuro.orchestrator.state import (
        _phase_to_dict, current_plan_rev, load_task, replace_remaining, save_task_meta,
        settle_replans,
    )
    from okuro.orchestrator.workflow_run import (
        pinned_rev, same_remaining, unrun_nodes_changed, workflow_fix_phases,
    )

    rp = sig.replan or {}
    rev = int(rp.get("workflow_rev") or 0)
    try:
        new_phases = workflow_fix_phases(task, tasks_dir, rev)
    except Exception as exc:  # noqa: BLE001 — a revision that does not compile
        settle_replans(task, [sig.id], "failed",
                       f"v{rev} could not be compiled for this run: {exc}"[:300], tasks_dir)
        _log(task.id, tasks_dir, {"type": "workflow_fix_failed", "signal": sig.id,
                                  "error": str(exc)[:500]})
        return True
    if rp.get("approved"):
        if _stale(task, sig):
            _log(task.id, tasks_dir, {"type": "plan_change_rebased", "entries": [sig.id],
                                      "base_rev": rp.get("proposal_rev"),
                                      "applied_on_rev": current_plan_rev(task)})
        from_rev = pinned_rev(task)
        try:
            out = replace_remaining(
                task, new_phases, [sig.id], tasks_dir, revision_kind="workflow_fix",
                revision_extra={"workflow_rev": rev, "workflow_from_rev": from_rev,
                                **_kept(task, tasks_dir)})
        except OwnerDecisionDropped as exc:
            settle_replans(task, [sig.id], "refused", str(exc)[:300], tasks_dir)
            # Owner 2026-10-27: an answer okuro cannot apply is never dropped
            # silently — he answered "use v10" and only the task log knew.
            names = _gate_names(task, retired_owner_decisions(
                task, [p.decision_gate for p in new_phases]))
            _activity(task.id, tasks_dir,
                      f"Your answer “use v{rev}” could not be applied: v{rev} would "
                      f"drop your question {names or 'on this run'}. The run goes on with "
                      f"its current plan (v{from_rev}).", stage="replan_refused")
            return True
        fresh = load_task(task.id, tasks_dir)
        fresh.workflow_rev = rev
        save_task_meta(fresh, tasks_dir)
        _mark_reviewed(task, phase.id, tasks_dir)
        _log(task.id, tasks_dir, {"type": "workflow_pinned", "rev": rev, "from_rev": from_rev})
        _activity(task.id, tasks_dir,
                  f"Plan changed: workflow v{rev} runs the steps not started yet "
                  f"({len(out['superseded'])} replaced, "
                  f"{sum(len(p.subtasks) for p in new_phases)} new)", stage="replan_applied")
        return True
    if same_remaining(task, new_phases) and not unrun_nodes_changed(task, tasks_dir, rev):
        settle_replans(task, [sig.id], "declined",
                       f"v{rev} changes nothing this run still has to do", tasks_dir)
        return True
    # Owner 2026-10-27: never offer an answer okuro would refuse. A revision
    # whose steps would drop one of the owner's questions (I6) cannot be
    # applied, so "use" could only be refused — task-20261025-002930 offered
    # it, recommended it, and refused it when he chose it.
    dropped = retired_owner_decisions(task, [p.decision_gate for p in new_phases])
    if dropped:
        from_rev = pinned_rev(task)
        names = _gate_names(task, dropped)
        settle_replans(task, [sig.id], "declined",
                       f"v{rev} would drop your question {names} — this run stays on "
                       f"v{from_rev}"[:300], tasks_dir)
        _log(task.id, tasks_dir, {"type": "workflow_fix_not_offered", "signal": sig.id,
                                  "rev": rev, "dropped": [g.id for g in dropped]})
        _activity(task.id, tasks_dir,
                  f"Workflow v{rev} was not offered: its steps would drop your question "
                  f"{names}. This run stays on v{from_rev}; the next run uses v{rev}.",
                  stage="replan_declined")
        return True
    diff_id = _write_diff(task, phase, [sig], new_phases, [], applied=False)
    _owner_gate(task, phase, [sig], tasks_dir, kind="workflow_fix",
                note=f"workflow v{rev} is offered — never applied without you",
                proposal=[_phase_to_dict(p) for p in new_phases], diff_id=diff_id)
    return True


def fail_safe(task, config, exc: BaseException) -> None:
    """The review crashed: never loop on it. Close the phase's signals as
    ``failed`` and mark the phase reviewed; the log keeps the error."""
    from okuro.orchestrator.state import load_task, pending_replans, settle_replans

    tasks_dir = config.tasks_dir
    _log(task.id, tasks_dir, {"type": "replan_review_failed", "error": str(exc)[:500]})
    fresh = load_task(task.id, tasks_dir)
    phase = _review_target(fresh)
    if phase is None:
        return
    sigs = pending_replans(fresh, phase_id=phase.id)
    if sigs:
        settle_replans(fresh, [s.id for s in sigs], "failed", f"review crashed: {exc}"[:300], tasks_dir)
    _mark_reviewed(fresh, phase.id, tasks_dir)


# ═══════════════════════════════════════════════════════════════════════════
# R4 — the RUNTIME guard: an invariant holds even when no planner was asked.
# ═══════════════════════════════════════════════════════════════════════════


class InvariantRefused(ValueError):
    """A guarded job refused at start: the owner has not answered for it.
    A retry cannot answer for the owner, so it is never retried; the engine
    asks the step's question again instead (``job_step.reask_consent``).
    ``why`` says what is missing or what changed, ``gate_id`` names the
    question that no longer covers the step ("" = none) and ``gate_phase``
    its step (None = not known), ``invariant`` the owner invariant refused."""

    def __init__(self, message: str = "", *, why: str = "", gate_id: str = "",
                 invariant: str = "", gate_phase: Optional[int] = None):
        super().__init__(message)
        self.why, self.gate_id, self.invariant = why, gate_id, invariant
        self.gate_phase = gate_phase


def guard_job_start(task, subtask, args: Optional[dict] = None) -> dict:
    """Refuse (``InvariantRefused``) to start a job whose kind an invariant guards
    (``job_kinds``: pull) unless the OWNER allowed exactly this download.

    B1 (D2=A, D7=A): the yes is the owner's own answer (its decision record:
    actor owner, owner surface, not stop) to a gate on the job's phase or an
    earlier one, carrying that invariant — or, for plans drawn before
    invariants existed, sitting on the job's own phase — given at the CURRENT
    plan revision, naming THIS step with the same subject, for no fewer GB
    than the step will download now (X03). For consent-download, the task's
    pre-consent (D1=B) may cover it instead. An answer from autopilot, the
    gates-off policy or an agent, or one recorded before answers were bound to
    an actor, never counts. ``args`` = the args the job will run with
    (``job_step.resolve_args``); None reads them without consuming.

    The plan validator (``check_invariants``) keeps such a gate in every
    re-plan; this guard is the backstop for every other path (a hand-edited
    plan, an owner-edited stored workflow, a future planner). ``jobs/pull.py``
    itself only checks a boolean. Returns the basis
    ``{"basis": "gate:<id>" | "pre-consent:<id>", "gb": size}`` ({} when no
    invariant guards the job).
    """
    kind = str((getattr(subtask, "job", None) or {}).get("kind") or "")
    if not kind:
        return {}
    guarded = [name for name, g in invariants_for(task).items()
               if kind in (g.get("job_kinds") or [])]
    if not guarded:
        return {}
    from okuro.orchestrator.authority import check_job_consent

    return check_job_consent(task, subtask, guarded, args)


# ═══════════════════════════════════════════════════════════════════════════
# R5 — the owner's view: one normalized record per signal for the snapshot.
# ═══════════════════════════════════════════════════════════════════════════


def _gate_ids_of(phases) -> list[str]:
    out = []
    for p in phases:
        g = p.get("decision_gate") if isinstance(p, dict) else getattr(p, "decision_gate", None)
        gid = (g or {}).get("id") if isinstance(g, dict) else getattr(g, "id", None)
        if gid:
            out.append(str(gid))
    return out


def signal_view(task, sig) -> dict:
    """What the owner needs to read one signal: who, why (the quoted
    finding), what happened, and the plan diff — Removed / Added / Gates
    kept · added · removed — whether the plan was applied or is staged."""
    rp = dict(getattr(sig, "replan", None) or {})
    req = rp.get("request") or {}
    by_id = {st.id: st for p in task.phases for st in p.subtasks}
    status = rp.get("status", "pending")
    added: list[dict] = []
    if status == "applied":
        removed_ids = list(rp.get("superseded") or [])
        new_phases = [p for p in task.phases if sig.id in (p.replan_ids or [])]
        for p in new_phases:
            added += [{"id": st.id, "phase_id": p.id, "description": st.description[:200]}
                      for st in p.subtasks]
        gates_new = _gate_ids_of(new_phases)
        gates_old = list(rp.get("retired_gates") or [])
    elif rp.get("proposal"):
        removed_ids = list(rp.get("would_supersede") or [])
        for p in rp["proposal"]:
            added += [{"id": str(st.get("id")), "phase_id": p.get("id"),
                       "description": str(st.get("description") or "")[:200]}
                      for st in p.get("subtasks") or []]
        gates_new = _gate_ids_of(rp["proposal"])
        gates_old = list(rp.get("would_retire") or [])
    else:
        removed_ids, gates_new, gates_old = [], [], []
    # Gate identity — an applied plan's gate re-asked under a taken id got a
    # fresh id (renamed_gates): it is still the question the planner kept,
    # named as the staged plan named it.
    planned = {new: old for old, new in (rp.get("renamed_gates") or {}).items()}
    as_planned = [planned.get(g, g) for g in gates_new]
    kept = [g for g in as_planned if g in gates_old]
    from okuro.orchestrator.gate_identity import phase_of

    asked_at = phase_of(task, str(rp.get("gate_id") or ""))
    gate_phase = asked_at.id if asked_at is not None else None
    findings = [str(f) for f in (req.get("findings") or [])]
    return {
        "id": sig.id,
        "source": sig.source,
        "from_subtask": rp.get("from_subtask") or "",
        "phase_id": rp.get("phase_id"),
        "kind": req.get("kind", "findings"),
        "status": status,
        "reason": req.get("reason") or sig.text,
        # What the finding means for the plan — the owner reads both.
        "consequence": consequence(req, req.get("reason") or sig.text),
        "finding": findings[0] if findings else "",
        "findings": findings,
        "instruction": req.get("instruction") or "",
        "note": rp.get("note") or "",
        "owner_choice": rp.get("owner_choice") or "",
        "gate_id": rp.get("gate_id") or "",
        "gate_phase_id": gate_phase,
        "diff_artifact_id": rp.get("diff_artifact_id") or "",
        "new_phases": list(rp.get("new_phases") or []),
        "removed": [{"id": i, "description": (by_id[i].description[:200] if i in by_id else "")}
                    for i in removed_ids],
        "added": added,
        "gates": {"kept": kept,
                  "added": [g for g, a in zip(gates_new, as_planned) if a not in gates_old],
                  "removed": [g for g in gates_old if g not in as_planned]},
        "ts": sig.ts,
    }


def snapshot_view(task) -> dict:
    """The snapshot's re-plan fields: ``replans`` (one view per signal),
    ``replan_reviews`` (one per reviewed phase), ``auto_replan`` and the
    effective ``invariants`` (system defaults + the task's own)."""
    reviews = [{"phase_id": p.id, "phase_name": p.name, **(p.replan_check or {})}
               for p in sorted(task.phases, key=lambda p: p.id) if p.replan_check]
    own = set((getattr(task, "invariants", None) or {}))
    return {
        "replans": [signal_view(task, i) for i in task.interventions if i.kind == "replan"],
        "replan_reviews": reviews,
        "auto_replan": bool(getattr(task, "auto_replan", True)),
        "invariants": [{"name": n, "what": g.get("what", n),
                        "source": "task" if n in own else "system"}
                       for n, g in invariants_for(task).items()],
    }
