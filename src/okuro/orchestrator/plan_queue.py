# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: B5 — THE plan-change queue. Every way a running task's plan changes
#   enters it as an ordered entry carrying the plan revision it was made
#   against (base_rev): an owner follow-up (continuation), a step's re-plan
#   signal or the review's verdict (replan), a drawn fan-out (fanout) and the
#   offer of a newer workflow revision (a replan signal of kind workflow_fix).
#   drain() applies the head entry at the step boundary, in record order; an
#   entry made against an older revision is re-based, never applied blind.
# index: queue | head | follow_up_phase_ids | follow_up_steps | commit |
#   B8: FOLLOW_UP_PLAN_ATTEMPTS + record_planning_failure + follow_ups_for_gate |
#   WP A4: _close_unplannable (never re-ask after the owner's "try again") |
#   B10: record_council_planning_failure + COUNCIL_RETRY |
#   enqueue_fanout | enqueue_fanouts | apply_fanout | offer_workflow_fix |
#   owner decision A: is_redispatch + apply_redispatch |
#   owner D1(c), WP A1: is_round + apply_round (improve on a drawn workflow) | drain
# AGENT_HEADER_END -->
"""The ordered plan-change queue (system map 2026-10-07, root causes R4 + R7).

Before B5 five paths changed a running plan, each on its own: the follow-up
drain, the step signal and the review verdict (both through the phase review),
the fan-out expansion at the bottom of the pass, and nothing at all for a
workflow fixed mid-run. They raced: a follow-up queued as "the phase after the
last one" vanished when anything else appended first (P02), the re-planner
never saw the follow-up (P03), a re-plan's phase numbers swallowed a withheld
fan-out (P05), and a fan-out compiled from the live, edited workflow (P06).

The queue is ``task.interventions`` itself — the durable, ordered record every
path already wrote (``state.record_intervention``):

=============  ===============================================================
continuation   the owner's follow-up; ``change.status`` queued → applied
replan         a step signal or the review's verdict; ``replan.status`` (the
               re-plan primitive's own lifecycle); kind ``workflow_fix`` = a
               newer workflow revision offered as a plan-change question
fanout         a drawn fan-out whose items appeared; ``change.nodes`` = items
=============  ===============================================================

``drain`` (the engine's loop top, nothing in flight) takes the HEAD entry: a
follow-up is planned and appended, a fan-out is compiled from the pinned
revision and appended, a re-plan entry goes to the phase review (which waits
for its step's boundary). Later entries wait behind it. A phase produced by an
entry carries its id (``Phase.change_ids`` / ``replan_ids``) — the crash-safe
drained marker, written before the entry's status.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger("okuro.orchestrator.plan_queue")


# ── reading the queue ──────────────────────────────────────────────────────


def _queued_fanouts(task) -> list:
    from okuro.orchestrator.state import change_stamped

    stamped = change_stamped(task)
    return [i for i in (getattr(task, "interventions", None) or [])
            if i.kind == "fanout" and (i.change or {}).get("status") == "queued"
            and i.id not in stamped]


def queue(task) -> list:
    """The entries not yet applied, in record order (oldest first): queued
    follow-ups, open re-plan signals (pending, unreadable, or waiting for the
    owner's answer) and queued fan-outs."""
    from okuro.orchestrator.state import open_replans, pending_continuations

    order = {i.id: n for n, i in enumerate(getattr(task, "interventions", None) or [])}
    entries = pending_continuations(task) + open_replans(task) + _queued_fanouts(task)
    return sorted(entries, key=lambda i: (str(i.ts or ""), order.get(i.id, 0)))


def head(task):
    q = queue(task)
    return q[0] if q else None


def follow_up_phase_ids(task) -> set[int]:
    """Phases produced by an owner follow-up applied through the queue."""
    ids = {i.id for i in (getattr(task, "interventions", None) or [])
           if i.kind == "continuation"}
    return {p.id for p in (getattr(task, "phases", None) or [])
            if set(getattr(p, "change_ids", None) or []) & ids}


def follow_up_steps(task) -> dict[str, str]:
    """Not-started steps of the owner's follow-ups: {subtask id: entry id}.
    A plan change keeps every one of them (P03)."""
    from okuro.orchestrator.state import SUPERSEDEABLE_STATUSES

    conts = {i.id for i in (getattr(task, "interventions", None) or [])
             if i.kind == "continuation"}
    out: dict[str, str] = {}
    for p in getattr(task, "phases", None) or []:
        owner = next((c for c in (getattr(p, "change_ids", None) or []) if c in conts), "")
        if not owner:
            continue
        for st in p.subtasks:
            if st.status in SUPERSEDEABLE_STATUSES:
                out[st.id] = owner
    return out


# ── the one writer of queue-applied phases ─────────────────────────────────


def commit(task, entries: list, new_phases: list, tasks_dir: Path, *, kind: str, by: str,
           why: str, replaced=(), extra: Optional[dict] = None) -> dict:
    """Append ``new_phases`` for the queue ``entries`` and close them.

    1. every new phase is stamped with the entries' ids (``change_ids``) and
       appended (``state.append_phases`` — the deliberate DAG is extended);
    2. then, in task.yaml: each entry becomes ``applied`` with its new phases
       and its card moves above the first of them (``before_phase_id``), and
       one revision record is added (B4 ``task.revisions``, ``kind``) — with
       ``rebased_from`` when an entry was made against an older revision.

    The plan is written first, so a crash in between leaves stamped phases
    and the entries are not applied twice. ``task`` is updated in place.
    Returns the revision record."""
    from okuro import clock
    from okuro.orchestrator.state import (
        _locked_task_dir, _revision_record, append_log, append_phases, current_plan_rev,
        load_task, save_task_meta,
    )

    ids = [e.id for e in entries]
    # verdict-has-examples — agent work added to an onboarding run is followed
    # by okuro's test and the owner's verdict (golive.verdict_round); the
    # round's verdict replaces an unasked one before it (its successor).
    # A change that brings a verdict (this round, or an improve round)
    # replaces the rounds still waiting before it (golive.replace_waiting).
    from okuro.orchestrator.golive import replace_waiting, verdict_round

    if new_phases:
        tail = verdict_round(task, new_phases)
        if tail and isinstance(new_phases, list):
            new_phases.extend(tail)     # the caller's list: its logs name every step
        elif tail:
            new_phases = list(new_phases) + tail
        replaced = list(replaced) + replace_waiting(task, new_phases, tasks_dir)
    for p in new_phases:
        p.change_ids = list(dict.fromkeys(list(getattr(p, "change_ids", None) or []) + ids))
    append_phases(task, new_phases, tasks_dir)
    new_ids = [p.id for p in new_phases]
    with _locked_task_dir(task.id, tasks_dir):
        fresh = load_task(task.id, tasks_dir)
        now_rev = current_plan_rev(fresh)
        bases = [e.base_rev for e in entries if getattr(e, "base_rev", None) is not None]
        rebased_from = min(bases) if bases and min(bases) < now_rev else None
        at = clock.utc_now_naive().isoformat()
        for e in fresh.interventions:
            if e.id in ids:
                e.change = {**(e.change or {}), "status": "applied", "applied_at": at,
                            "new_phases": new_ids, "applied_rev": now_rev + 1,
                            **({"rebased_from": rebased_from}
                               if rebased_from is not None else {})}
                if new_ids:
                    e.before_phase_id = new_ids[0]
        rec = _revision_record(fresh, kind=kind, by=by, why=why, replaced=replaced,
                               added_steps=new_ids, changes=ids, **(extra or {}))
        if rebased_from is not None:
            rec["rebased_from"] = rebased_from
        fresh.revisions = list(fresh.revisions or []) + [rec]
        save_task_meta(fresh, tasks_dir)
    append_log(task.id, {"type": "plan_revised",
                         **{k: v for k, v in rec.items() if k != "id"}}, tasks_dir)
    if rebased_from is not None:
        append_log(task.id, {"type": "plan_change_rebased", "entries": ids,
                             "base_rev": rebased_from, "applied_on_rev": now_rev}, tasks_dir)
    task.interventions = fresh.interventions
    task.revisions = fresh.revisions
    return rec


# ── a follow-up the planner could not plan (B8, matrix P12) ────────────────

#: Planning attempts per follow-up before the owner is asked: one retry
#: (system map §3g "continuation drain | attempt budget (1 retry), then an
#: owner question"). Before B8 the planner re-ran on every idle pass and the
#: run could end done with the follow-up never planned (MEASURED P7).
FOLLOW_UP_PLAN_ATTEMPTS = 2


def record_planning_failure(task, entries: list, error: str, tasks_dir: Path) -> Optional[str]:
    """Count one failed planning attempt on each follow-up in ``entries``.
    When every one has used its budget, they are put to the owner as ONE
    plan-change question — "try again" (effect ``replan``: queued again,
    count reset) or "drop it" (effect ``replan_revert``: dropped) — and the
    entries wait as ``needs_owner``. A follow-up the owner already answered
    "try again" for is never asked again: when its fresh budget is used too
    it closes ``failed`` (``_close_unplannable``). Returns the question id
    when asked, else None (the next idle pass tries again). ``task`` is
    updated in place."""
    from okuro import clock
    from okuro.orchestrator.state import _locked_task_dir, load_task, save_task_meta

    ids = [e.id for e in entries]
    at = clock.utc_now_naive().isoformat()
    if not (Path(tasks_dir) / task.id / "task.yaml").exists():
        # A task built in memory (no task dir yet): count on the object only.
        for e in entries:
            ch = dict(e.change or {})
            ch.update(plan_attempts=int(ch.get("plan_attempts") or 0) + 1,
                      plan_error=str(error or "")[:300], last_attempt_at=at)
            e.change = ch
        return None
    with _locked_task_dir(task.id, tasks_dir):
        fresh = load_task(task.id, tasks_dir)
        mine = [e for e in fresh.interventions if e.id in ids]
        for e in mine:
            ch = dict(e.change or {})
            ch.update(plan_attempts=int(ch.get("plan_attempts") or 0) + 1,
                      plan_error=str(error or "")[:300], last_attempt_at=at)
            e.change = ch
        save_task_meta(fresh, tasks_dir)
    task.interventions = fresh.interventions
    if not mine or any(int(e.change["plan_attempts"]) < FOLLOW_UP_PLAN_ATTEMPTS for e in mine):
        return None
    # WP A4 (14th ask path; the class of A7's incident 1) — a follow-up the
    # owner already answered "try again" for, that the planner again could
    # not plan, is NOT turned back into the same question: his answer cannot
    # fix okuro's planner. It closes ``failed`` with the planner's reason, and
    # the run goes on. A follow-up recorded while his question was open is new
    # to him and is still asked once.
    answered = [e for e in mine if (e.change or {}).get("owner_choice")]
    new = [e for e in mine if e not in answered]
    if answered:
        _close_unplannable(task, answered, error, tasks_dir)
    return _ask_about_follow_ups(task, new, error, tasks_dir) if new else None


def _close_unplannable(task, entries: list, error: str, tasks_dir: Path) -> None:
    """Close follow-ups the planner could not plan even after the owner said
    "try again": status ``failed``, the planner's reason as the note; one log
    row and one activity line say so (nothing of them ran). ``task`` is
    updated in place."""
    from okuro import clock
    from okuro.orchestrator.replan import _activity
    from okuro.orchestrator.state import _locked_task_dir, append_log, load_task, save_task_meta

    ids = {e.id for e in entries}
    at = clock.utc_now_naive().isoformat()
    note = (f"okuro could not plan it again after you said try again: "
            f"{str(error or '')[:200]} — nothing of it ran; the plan runs as it is")
    with _locked_task_dir(task.id, tasks_dir):
        fresh = load_task(task.id, tasks_dir)
        for e in fresh.interventions:
            if e.id in ids:
                e.change = {**(e.change or {}), "status": "failed", "note": note,
                            "closed_at": at}
        save_task_meta(fresh, tasks_dir)
    task.interventions = fresh.interventions
    append_log(task.id, {"type": "follow_up_not_planned", "interventions": sorted(ids),
                         "error": str(error or "")[:500]}, tasks_dir)
    text = " / ".join(str(e.text or "") for e in entries)
    _activity(task.id, tasks_dir, f'Your follow-up "{text[:200]}" was not planned: {note}'[:500],
              stage="follow_up_not_planned")


def _ask_about_follow_ups(task, entries: list, error: str, tasks_dir: Path) -> str:
    from okuro.orchestrator.state import (
        DecisionGateOption, _locked_task_dir, append_log, load_task, save_task_meta,
    )

    text = " / ".join(str(e.text or "") for e in entries)
    prompt = (f'Your follow-up "{text[:300]}" could not be planned: {str(error or "")[:200]}. '
              "Nothing of it ran. Try again, or drop it?")
    gid = _ask_owner(task, entries[0].id, prompt, [
        DecisionGateOption(id="retry", label="try again", recommended=True, effect="replan",
                           description="okuro plans your follow-up again."),
        DecisionGateOption(id="drop", label="drop it", effect="replan_revert",
                           description="Your follow-up is dropped; the plan runs as it is."),
    ], tasks_dir)
    ids = {e.id for e in entries}
    with _locked_task_dir(task.id, tasks_dir):
        fresh = load_task(task.id, tasks_dir)
        for e in fresh.interventions:
            if e.id in ids:
                e.change = {**(e.change or {}), "status": "needs_owner", "gate_id": gid}
        save_task_meta(fresh, tasks_dir)
    fresh = load_task(task.id, tasks_dir)
    task.interventions, task.phases = fresh.interventions, fresh.phases
    append_log(task.id, {"type": "follow_up_needs_owner", "interventions": sorted(ids),
                         "gate_id": gid, "error": str(error or "")[:500]}, tasks_dir)
    return gid


def _ask_owner(task, seed: str, prompt: str, options: list, tasks_dir: Path) -> str:
    """Put a planning question to the owner: an empty plan-change phase whose
    gate id is ``REPLAN_GATE_PREFIX + seed`` (made unique). A plan-change
    question is asked first and has no Skip (B3, D3 = B). Returns its id."""
    from okuro.orchestrator.gate_identity import fresh_id, taken_ids
    from okuro.orchestrator.replan import _arm_gates
    from okuro.orchestrator.state import (
        REPLAN_GATE_PREFIX, DecisionGate, Phase, append_phases, load_task,
    )

    gid = fresh_id(f"{REPLAN_GATE_PREFIX}{seed}", taken_ids(load_task(task.id, tasks_dir)))
    gate = DecisionGate(id=gid, prompt=prompt[:600], options=list(options))
    # Armed FIRST: a plan saved with gates off settles every plain question by
    # its recommendation (state.settle_gates_by_policy) — "try again" would be
    # answered for the owner before the question exists for them.
    _arm_gates(task, tasks_dir)
    fresh = load_task(task.id, tasks_dir)
    next_id = max((p.id for p in fresh.phases), default=0) + 1
    # B4 (P10) — a plan-change question phase: no parts, never reviewed.
    append_phases(fresh, [Phase(id=next_id, name="Plan change — your decision", subtasks=[],
                                decision_gate=gate, replan_reviewed=True,
                                kind="plan_change")], tasks_dir)
    # The id the plan holds: the append re-checks it against the saved plan
    # (gate_identity.unique_gate_ids renames in place).
    return gate.id


#: The option id of "try again" on a council planning question
#: (``record_council_planning_failure``): a fresh attempt budget.
COUNCIL_RETRY = "retry"


def record_council_planning_failure(task, node_id: str, error: str,
                                    tasks_dir: Path) -> Optional[str]:
    """B10 (B8 open point O1) — the planner could not turn a resolved
    council (deliberate mode, a discussion with no follow-up behind it) into
    steps. The SAME budget as a follow-up (``FOLLOW_UP_PLAN_ATTEMPTS``):
    count one attempt on the discussion node; when the budget is used, put
    ONE plan-change question to the owner — "try again" (a fresh budget) or
    "stop" (the run ends stopped: nothing of the council's plan ran). Returns
    the question id when asked, else None (the next pass tries again).

    Before B10 the deliberate loop logged ``decompose_failed`` and went on:
    the graph read complete and the task ended ``done`` with zero steps."""
    from okuro.orchestrator.state import (
        DecisionGateOption, append_log, load_task, update_node,
    )

    fresh = load_task(task.id, tasks_dir)
    node = fresh.graph.get_node(node_id) if fresh.graph else None
    if node is None:
        return None
    attempts = int(node.plan_attempts or 0)
    if node.plan_gate:
        # The owner already said "try again" (council_plan_state reads that
        # as "plan"): this failure starts a fresh budget.
        attempts = 0
    attempts += 1
    update_node(task.id, node_id, {"plan_attempts": attempts, "plan_gate": "",
                                   "plan_error": str(error or "")[:300]}, tasks_dir)
    if attempts < FOLLOW_UP_PLAN_ATTEMPTS:
        return None
    prompt = (f"The council's decision could not be turned into steps: "
              f"{str(error or '')[:200]}. Nothing of it ran. Try again, or stop?")
    gid = _ask_owner(task, node_id, prompt, [
        DecisionGateOption(id=COUNCIL_RETRY, label="try again", recommended=True,
                           description="okuro plans the council's decision again."),
        DecisionGateOption(id="stop", label="stop — end the task here", effect="stop",
                           description="Nothing runs; the task ends as stopped."),
    ], tasks_dir)
    update_node(task.id, node_id, {"plan_gate": gid}, tasks_dir)
    fresh = load_task(task.id, tasks_dir)
    task.phases, task.graph = fresh.phases, fresh.graph
    task.gates_enabled = fresh.gates_enabled
    append_log(task.id, {"type": "council_plan_needs_owner", "discussion": node_id,
                         "gate_id": gid, "error": str(error or "")[:500]}, tasks_dir)
    return gid


def follow_ups_for_gate(task, gate_id: str, *, status: str = "needs_owner") -> list:
    """The follow-ups a planning-failure question speaks for."""
    return [i for i in (getattr(task, "interventions", None) or [])
            if i.kind == "continuation" and (i.change or {}).get("gate_id") == gate_id
            and (i.change or {}).get("status") == status]


# ── fan-out ────────────────────────────────────────────────────────────────


def enqueue_fanout(task, tasks_dir: Path, items_by_node: dict[str, list[dict]]):
    """Record a fan-out entry carrying its items. Returns it."""
    from okuro.orchestrator.state import load_task, record_intervention

    n = sum(len(v or []) for v in items_by_node.values())
    entry = record_intervention(
        task.id, f"Parallel parts of {', '.join(sorted(items_by_node))}: {n} item(s)",
        tasks_dir, kind="fanout", source="workflow",
        change={"status": "queued", "nodes": {k: list(v or []) for k, v in items_by_node.items()}})
    task.interventions = load_task(task.id, tasks_dir).interventions
    return entry


def enqueue_fanouts(task, tasks_dir: Path) -> list:
    """Queue every pending fan-out whose item list appeared and that is not
    queued yet. Returns the recorded entries."""
    from okuro.orchestrator.workflow_run import collect_fanout_items

    if not (getattr(task, "workflow_id", "") or "").strip():
        return []
    items = collect_fanout_items(task, tasks_dir)
    queued = {n for e in _queued_fanouts(task) for n in ((e.change or {}).get("nodes") or {})}
    items = {k: v for k, v in items.items() if k not in queued}
    return [enqueue_fanout(task, tasks_dir, items)] if items else []


def apply_fanout(task, entry, tasks_dir: Path, *, strict: bool = True) -> list:
    """Compile the entry's fan-out from the pinned revision, re-based onto the
    current plan (``workflow_run.fanout_phases``), and commit it. Nothing new
    = the entry closes with no phases."""
    from okuro.orchestrator.workflow_run import fanout_phases

    nodes = dict((entry.change or {}).get("nodes") or {})
    phases = fanout_phases(task, tasks_dir, nodes, strict=strict)
    n = sum(len(p.subtasks) for p in phases)
    commit(task, [entry], phases, tasks_dir, kind="fan_out", by="okuro",
           why=f"the parallel parts of {', '.join(sorted(nodes))} were added ({n})")
    return phases


# ── a newer workflow revision ──────────────────────────────────────────────


def _boundary_phase(task) -> Optional[int]:
    """The step boundary an offer is asked at: the last step of the settled
    run so far (its later steps wait for the answer), else the first step."""
    from okuro.orchestrator.state import phase_settled

    last = None
    for p in sorted(getattr(task, "phases", None) or [], key=lambda p: p.id):
        if getattr(p, "kind", "") == "plan_change":
            continue
        if not phase_settled(task, p.id):
            return last if last is not None else p.id
        last = p.id
    return last


def offer_workflow_fix(task, tasks_dir: Path):
    """Owner decision 2026-10-11 (path B): a running task stays on the
    workflow revision it started with; a NEWER revision is offered at the next
    step boundary as a plan-change question "Workflow v{r} has a fix — use /
    keep / stop". Never applied without the answer, never offered twice for
    the same revision. Records the offer as a ``replan`` signal of kind
    ``workflow_fix`` (the snapshot of that revision is kept in the task dir)
    and returns it; None when there is nothing to offer.

    Owner 2026-10-27 ("A"): a run a Try started is never offered one — it
    finishes on the revision it started with, and the next Try runs the newer
    one. A Try asks the owner at its own moments only (Try, verdict, honest
    exit, drift alert); every deploy that changes the shipped onboarding
    workflow raises its revision, and the "use / keep" question landed in the
    middle of an improve round (task-20261025-002930, v2 -> v10)."""
    from okuro.orchestrator.onboarding_binding import is_try_run
    from okuro.orchestrator.state import load_task, record_intervention
    from okuro.orchestrator.workflow_run import pinned_rev, pinned_workflow, snapshot_revision
    from okuro.orchestrator.workflow_store import get_workflow

    wf_id = (getattr(task, "workflow_id", "") or "").strip()
    if not wf_id or not getattr(task, "phases", None):
        return None
    if is_try_run(task):
        return None
    if pinned_workflow(task, tasks_dir) is None:
        return None
    pin = pinned_rev(task)
    live = get_workflow(wf_id)
    if live is None or not pin or int(live.rev or 0) <= pin:
        return None
    for i in task.interventions:
        rp = i.replan or {}
        if (i.kind == "replan" and (rp.get("request") or {}).get("kind") == "workflow_fix"
                and int(rp.get("workflow_rev") or 0) >= int(live.rev)):
            return None
    phase_id = _boundary_phase(task)
    if phase_id is None:
        return None
    snapshot_revision(task, tasks_dir, live)
    name = live.name or getattr(task, "workflow_name", "") or wf_id
    reason = f"Workflow {name} v{live.rev} has a fix"
    sig = record_intervention(
        task.id, reason, tasks_dir, kind="replan", source=f"workflow:v{live.rev}",
        replan={"status": "pending", "phase_id": phase_id, "from_subtask": "",
                "workflow_rev": int(live.rev), "workflow_from_rev": pin,
                "request": {"kind": "workflow_fix", "reason": reason,
                            "instruction": f"run the steps not started yet from v{live.rev}",
                            "needs_owner": True}})
    task.interventions = load_task(task.id, tasks_dir).interventions
    return sig


# ── the owner's answer to a part's question (owner decision A) ────────────


def is_redispatch(entry) -> bool:
    """A follow-up that runs a part again with the owner's answer
    (``owner_questions.answer``): applied as recorded, never planned."""
    return (getattr(entry, "kind", "") == "continuation"
            and bool((getattr(entry, "change", None) or {}).get("redispatch")))


def apply_redispatch(task, entry, tasks_dir: Path) -> list:
    """Add the asking part again as the next step (HR9 option a, the answer
    resolved) and commit it as the owner's follow-up. The part is gone =
    the entry closes ``failed`` and nothing runs."""
    from okuro.orchestrator.owner_questions import redispatch_phase

    phase = redispatch_phase(task, entry)
    if phase is None:
        _close(task, entry, tasks_dir, "failed", "the part that asked is no longer in the plan")
        return []
    commit(task, [entry], [phase], tasks_dir, kind="follow_up", by="owner",
           why=str(entry.text or ""))
    return [phase]


def is_round(entry) -> bool:
    """The owner's "improve" on a drawn workflow's go-live question
    (``golive._queue_round``, owner D1(c)): applied as recorded, never planned."""
    return (getattr(entry, "kind", "") == "continuation"
            and bool((getattr(entry, "change", None) or {}).get("round")))


def apply_round(task, entry, tasks_dir: Path) -> list:
    """Add the drawn round again (``golive.round_phases``) and commit it as the
    owner's follow-up. The round is gone = the entry closes ``failed``."""
    from okuro.orchestrator.golive import round_phases

    phases = round_phases(task, entry, tasks_dir)
    if not phases:
        _close(task, entry, tasks_dir, "failed", "the round to repeat is no longer in the plan")
        return []
    commit(task, [entry], phases, tasks_dir, kind="follow_up", by="owner",
           why=str(entry.text or ""))
    return phases


# ── the drain ──────────────────────────────────────────────────────────────


def drain(task, config, *, continuations: Callable[..., bool],
          review: Callable[[Any, Any], bool]) -> bool:
    """Apply the queue's HEAD entry; True when the task changed (the caller
    reloads and loops). Called by both engine work loops with nothing in
    flight, before the completion check.

    * the workflow-fix offer and fan-outs whose items appeared are recorded
      first (they become entries like any other);
    * head = follow-up(s) → ``continuations(task, config, only=[ids])`` plans
      the consecutive follow-ups at the head; if planning produced nothing the
      queue moves on (a failing planner must not hold every later entry);
    * head = fan-out → compiled from the pinned revision and committed;
    * head = re-plan signal, or nothing queued → the phase review: it waits
      for the signal's step boundary, decides, applies or asks. A question
      already put to the owner holds the entries behind it.
    """
    tasks_dir = config.tasks_dir
    changed = False
    try:
        if offer_workflow_fix(task, tasks_dir) is not None:
            changed = True
        if enqueue_fanouts(task, tasks_dir):
            changed = True
    except Exception as exc:  # noqa: BLE001 — recording an entry must not kill the run
        logger.warning("[%s] plan queue: recording an entry failed: %r", task.id, exc)
        from okuro.orchestrator.state import append_log

        append_log(task.id, {"type": "plan_queue_failed", "error": str(exc)[:500]}, tasks_dir)
    q = queue(task)
    first = q[0] if q else None
    if first is not None and (is_redispatch(first) or is_round(first)):
        (apply_round if is_round(first) else apply_redispatch)(task, first, tasks_dir)
        return True
    if first is not None and first.kind == "continuation":
        run = []
        for e in q:
            if e.kind != "continuation" or is_redispatch(e) or is_round(e):
                break
            run.append(e.id)
        if continuations(task, config, only=run):
            return True
        # Planning produced nothing: the next entry is not held behind it.
        first = q[len(run)] if len(q) > len(run) else None
    if first is not None and first.kind == "fanout":
        try:
            apply_fanout(task, first, tasks_dir)
        except Exception as exc:  # noqa: BLE001 — same contract as the old expansion
            from okuro.orchestrator.state import append_log

            logger.warning("[%s] fan-out expansion failed: %r", task.id, exc)
            append_log(task.id, {"type": "workflow_fanout_failed", "entry": first.id,
                                 "error": str(exc)[:500]}, tasks_dir)
            _close(task, first, tasks_dir, "failed", str(exc)[:300])
        return True
    return review(task, config) or changed


def _close(task, entry, tasks_dir: Path, status: str, note: str) -> None:
    from okuro import clock
    from okuro.orchestrator.state import _locked_task_dir, load_task, save_task_meta

    with _locked_task_dir(task.id, tasks_dir):
        fresh = load_task(task.id, tasks_dir)
        for e in fresh.interventions:
            if e.id == entry.id:
                e.change = {**(e.change or {}), "status": status, "note": note,
                            "closed_at": clock.utc_now_naive().isoformat()}
        save_task_meta(fresh, tasks_dir)
    task.interventions = fresh.interventions
