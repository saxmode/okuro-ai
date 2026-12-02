# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: O7 — what a decision gate's chosen option DOES to the rest of the
#   plan (continue | stop | skip_rounds_until:<phase>), and the Decision ->
#   Recipe seam (a gate whose subject is a Recipe version writes a
#   recipe_event per decision; its "keep" option moves the live pointer via
#   recipes.set_live with decision_ref = this gate). One module so the
#   resolver, the engine and the compiler share one definition.
# index: EFFECT_* | parse_effect | validate_effect | stop_option (F1: what a
#   skip resolves as) | apply_effect |
#   stopped_by_owner | has_recipe_subject | RECIPE_FROM_PHASE + recipe_from_phase
#   (O9: Recipe bound from a phase's test result) | pin_recipe_subject (a
#   go-live question per Recipe pins its question SET — golive) |
#   precheck_recipe_keep | on_gate_resolved | gate_review_aid (every test
#   batch of the basis step, combined by quality)
#   levers W2 (2.5): curates_levers | kept_variant | sweep_aids /
#   measured_effects | gate_levers_view (read-only, for the
#   gate panel) | fix_lever_deltas ("fix: <words>" -> lever deltas, BEFORE
#   the lock) | prepare_curation (checked under the lock, refusal = pending)
#   | apply_lever_curation (after the save: curated levers INTO the kept
#   version, decision_ref = this gate)
# AGENT_HEADER_END -->
"""Gate effects and the gate -> Recipe seam.

**Why effects exist.** A flow author who wants "no" needs an explicit option,
and that option needs to say what it does to the plan — which is ``effect``.

**Skip (F1, 2026-10-04).** On a gate that HAS a stop option, a skip resolves as
that option (:func:`stop_option`): the ADR records ``resolved_via: skip`` and
the stop effect runs, so a skip can never set anything live or let a consent
phase run. On a gate WITHOUT a stop option a skip keeps the legacy meaning:
the gate goes ``skipped``, no ADR is written and the gated phase RUNS (memory
a6b42ca9). Effects:

``""`` / ``continue``
    the gated phase runs next (every legacy option).
``stop``
    the task ends as **stopped by owner**: every unfinished subtask in the
    gated phase and every later phase is marked ``skipped``, later pending
    gates are marked ``skipped``, and ``task.halt_reason`` names the gate.
    The engine then finds nothing to run and finalizes; no later phase runs.
``skip_rounds_until:<phase id>``
    jump past the remaining fix rounds: phases from the gated phase up to (not
    including) ``<phase id>`` are marked skipped — never failed — and the
    target phase runs. A pending gate on the target whose basis lies inside the
    skipped range is skipped with them (its subject phase produced nothing, so
    posing it would wedge on ``gate_subject_unbound``).

Effects are applied by :func:`apply_effect` from INSIDE
``state.resolve_decision_gate``'s lock, so the HTTP resolve, the TTY prompt and
autopilot all get them from one place.

**Recipe subjects.** A gate with ``subject_recipe_id`` judges a Recipe version.
Each resolution writes a ``recipe_events`` row of kind ``decision``; an option
with ``sets_recipe_live`` additionally calls ``recipes.set_live`` with
``decision_ref = gate:<task>/<gate>`` — the R1 path, never a second one.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

from okuro.clock import utc_now_naive
from okuro.resolve import coerce

logger = logging.getLogger(__name__)

EFFECT_CONTINUE = "continue"
EFFECT_STOP = "stop"
EFFECT_SKIP_PREFIX = "skip_rounds_until:"
#: Re-plan primitive — the owner's answer to a re-plan gate. ``replan`` = go
#: ahead (apply the staged plan, or re-plan along the option picked);
#: ``replan_revert`` = keep the current plan. Both only touch the linked
#: signals; the engine does the work on its next pass.
EFFECT_REPLAN = "replan"
EFFECT_REPLAN_REVERT = "replan_revert"

#: Subtask statuses an effect may turn into ``skipped``. Anything running or
#: finished is left alone — an effect never rewrites history.
_UNSTARTED = frozenset({"pending", "approved", "waiting_approval"})


def parse_effect(raw: Any) -> tuple[str, Optional[str]]:
    """``(kind, target)``: kind in continue|stop|skip; target is the raw
    phase reference for skip, else None. Raises ValueError on anything else."""
    text = str(raw or "").strip()
    if text in ("", EFFECT_CONTINUE):
        return EFFECT_CONTINUE, None
    if text == EFFECT_STOP:
        return EFFECT_STOP, None
    if text in (EFFECT_REPLAN, EFFECT_REPLAN_REVERT):
        return text, None
    if text.startswith(EFFECT_SKIP_PREFIX):
        target = text[len(EFFECT_SKIP_PREFIX):].strip()
        if not target:
            raise ValueError(
                "skip_rounds_until needs a phase — skip_rounds_until:<phase id>")
        return "skip", target
    raise ValueError(
        f"unknown gate option effect {text!r} — expected continue, stop, "
        f"skip_rounds_until:<phase>, replan or replan_revert")


def validate_effect(raw: Any) -> str:
    """The normalized effect string ("" for continue). Raises ValueError."""
    kind, target = parse_effect(raw)
    if kind == EFFECT_CONTINUE:
        return ""
    if kind in (EFFECT_STOP, EFFECT_REPLAN, EFFECT_REPLAN_REVERT):
        return kind
    return f"{EFFECT_SKIP_PREFIX}{target}"


def stop_option(gate):
    """The option a SKIP resolves as on this gate, or None.

    F1 (owner decision 2026-10-04, memory 28ae9df5): on a gate that offers an
    ``effect: stop`` option, "skip" means STOP — never "proceed without
    deciding". The first stop option in authoring order wins. An option with
    an unparseable effect is ignored here; ``apply_effect`` refuses it if it
    is ever picked explicitly. None = the gate has no stop option, and a skip
    keeps the legacy meaning (a6b42ca9): the gated phase runs undecided.
    """
    for opt in getattr(gate, "options", None) or []:
        try:
            kind, _ = parse_effect(getattr(opt, "effect", ""))
        except ValueError:
            continue
        if kind == EFFECT_STOP:
            return opt
    return None


def _target_phase_id(task, target: str) -> int:
    try:
        tid = int(str(target).strip())
    except (TypeError, ValueError):
        raise ValueError(
            f"skip_rounds_until:{target} — the plan names phases by number")
    if not any(p.id == tid for p in task.phases):
        raise ValueError(f"skip_rounds_until:{tid} — the plan has no phase {tid}")
    return tid


def _skip_phase(phase, why: str) -> tuple[list[str], str]:
    """Mark every unstarted subtask of ``phase`` skipped; a pending gate on it
    too. Returns (skipped subtask ids, skipped gate id or "").

    B4 — a phase left with nothing that ran closes as ``stopped`` (an owner
    stop) or ``skipped`` (skip rounds), never ``done``
    (``state.closed_phase_status``)."""
    from okuro.orchestrator.state import closed_phase_status
    ids: list[str] = []
    for st in phase.subtasks:
        if st.status in _UNSTARTED:
            st.status = "skipped"
            st.output_summary = why
            ids.append(st.id)
    gate_id = ""
    gate = getattr(phase, "decision_gate", None)
    if gate is not None and gate.status == "pending":
        gate.status = "skipped"
        gate.selected_rationale = why
        gate.resolved_at = utc_now_naive().isoformat()
        gate_id = gate.id
    if phase.subtasks and all(
            st.status in ("done", "skipped", "superseded", "failed")
            for st in phase.subtasks):
        # Terminal so the M3 phase review never judges a phase of skips.
        phase.status = closed_phase_status(phase)
    return ids, gate_id


def apply_effect(task, phase_id: int, gate, option) -> dict:
    """Apply ``option.effect`` to ``task`` IN PLACE. Caller holds the task lock
    and saves plan + meta afterwards (``resolve_decision_gate`` does).

    Returns ``{}`` for continue, else a summary that rides into the ADR:
    ``{"effect", "skipped_phases", "skipped_subtasks", "skipped_gates"}``.
    Raises ValueError (gate stays pending) on an effect the plan cannot honour.
    """
    kind, target = parse_effect(getattr(option, "effect", ""))
    if kind == EFFECT_CONTINUE:
        return {}
    if kind in (EFFECT_REPLAN, EFFECT_REPLAN_REVERT):
        from okuro.orchestrator.replan import apply_owner_choice
        return apply_owner_choice(task, gate, option, revert=(kind == EFFECT_REPLAN_REVERT))

    ordered = sorted(task.phases, key=lambda p: p.id)
    if kind == EFFECT_STOP:
        why = f"stopped by owner at gate {gate.id} ({option.label})"
        span = [p for p in ordered if p.id >= phase_id]
        # A re-plan gate is the LAST phase but speaks for the whole remaining
        # plan: stop there ends every unstarted phase, and closes its signals.
        from okuro.orchestrator.replan import close_signals_for_stop
        if close_signals_for_stop(task, gate, why):
            span = ordered
        task.halt_reason = why
        end_before = None
    else:
        end_before = _target_phase_id(task, target)
        if end_before < phase_id:
            raise ValueError(
                f"gate {gate.id}: skip_rounds_until:{end_before} points back "
                f"before phase {phase_id} — an effect only moves forward")
        why = (f"skipped by gate {gate.id} ({option.label}) — "
               f"rounds skipped until phase {end_before}")
        span = [p for p in ordered if phase_id <= p.id < end_before]

    skipped_phases: list[int] = []
    skipped_subtasks: list[str] = []
    skipped_gates: list[str] = []
    for phase in span:
        ids, gid = _skip_phase(phase, why)
        skipped_phases.append(phase.id)
        skipped_subtasks += ids
        if gid:
            skipped_gates.append(gid)

    if end_before is not None:
        # The target's own gate: its basis is gone when it names a phase we
        # just skipped. Posing it would bind against nothing and park forever.
        skipped_ids = set(skipped_phases)
        target_phase = next(p for p in ordered if p.id == end_before)
        tgate = getattr(target_phase, "decision_gate", None)
        if tgate is not None and tgate.status == "pending":
            want = str(getattr(tgate, "subject_from_phase", "") or "").strip()
            try:
                basis = int(want) if want else None
            except ValueError:
                basis = None
            if basis is not None and basis in skipped_ids:
                tgate.status = "skipped"
                tgate.selected_rationale = why
                tgate.resolved_at = utc_now_naive().isoformat()
                skipped_gates.append(tgate.id)

    return {
        "effect": validate_effect(option.effect),
        "skipped_phases": skipped_phases,
        "skipped_subtasks": skipped_subtasks,
        "skipped_gates": skipped_gates,
    }


def stopped_by_owner(task) -> Optional[dict]:
    """The ADR that stopped this task, or None."""
    for adr in reversed(list(getattr(task, "adrs", []) or [])):
        if adr.get("effect") == EFFECT_STOP:
            return adr
    return None


#: Part statuses that mean "this part never ran".
_NEVER_RAN = frozenset({"pending", "approved", "waiting_approval", "skipped", "superseded"})


def stop_in_effect(task) -> Optional[dict]:
    """B4 — the owner stop that ENDS this run, or None.

    The last stop ADR, unless work ran after it: a Continue on a stopped task
    appends phases above every existing one, and once one of their parts ran
    the run is no longer the stopped one. THE rule for the task's terminal
    status (``state.derive_task_status``, ``engine._finalize_task``)."""
    adr = stopped_by_owner(task)
    if adr is None:
        return None
    try:
        at = int(adr.get("phase_id"))
    except (TypeError, ValueError):
        return adr
    for phase in getattr(task, "phases", None) or []:
        if phase.id > at and any(st.status not in _NEVER_RAN for st in phase.subtasks):
            return None
    return adr


# --- Recipe subject -----------------------------------------------------------

#: O9 — ``subject_recipe_id: from_phase``: the Recipe is not known when the
#: plan is written (an onboarding run creates it), so it is bound at pose time
#: from the TEST RESULT of the gate's ``subject_from_phase`` — the one
#: (id, version) that phase's test batch produced results for.
RECIPE_FROM_PHASE = "from_phase"


def has_recipe_subject(gate) -> bool:
    return bool(str(getattr(gate, "subject_recipe_id", "") or "").strip())


def _is_late(version: str) -> bool:
    return str(version or "").strip().lower() in ("", "latest", RECIPE_FROM_PHASE)


def _unbound(gate) -> bool:
    return str(getattr(gate, "subject_recipe_id", "") or "").strip() == RECIPE_FROM_PHASE


def recipe_from_phase(task, phase_ref) -> tuple[str, int]:
    """The one (Recipe id, version) the test-batch job steps of phase
    ``phase_ref`` produced results for. Raises ValueError (plain words) when
    the phase has no such result or tested more than one version — a keep
    must name exactly one."""
    from okuro.orchestrator.job_step import _load_json, tested_variants

    try:
        pid = int(str(phase_ref).strip())
    except (TypeError, ValueError):
        raise ValueError("a Recipe bound from_phase needs subject_from_phase") from None
    phase = next((p for p in getattr(task, "phases", None) or [] if p.id == pid), None)
    if phase is None:
        raise ValueError(f"the plan has no phase {pid} to bind the Recipe from")
    pairs: set = set()
    for st in phase.subtasks:
        run = getattr(st, "job_run", None) or {}
        if st.status == "done" and run.get("kind") == "test_batch" and run.get("result_path"):
            pairs |= set(tested_variants(_load_json(run["result_path"])))
    if not pairs:
        raise ValueError(f"phase {pid} has no test result to bind the Recipe from")
    if len(pairs) > 1:
        raise ValueError(f"phase {pid} tested {len(pairs)} Recipe versions "
                         f"({', '.join(f'{r} v{v}' for r, v in sorted(pairs))}) — "
                         f"a keep names exactly one")
    return next(iter(pairs))


def gate_recipe_view(task, gate) -> Optional[dict]:
    """READ-ONLY: which Recipe version(s) a gate judges, for display.

    ``{"variants": [{"recipe_id", "version"}, ...], "source": ...}`` or None.

    - ``pinned``      the gate carries a bound Recipe subject (gate-live)
    - ``test_result`` a review gate's ``subject_from_phase`` ran a test batch:
                      every version it tested, in order — "keep variant K"
                      is the K-th (the same ``tested_variants`` the
                      deliverable and the keep effect use)

    None for a gate about no Recipe, or one whose test has not run yet.
    Never raises and never writes: the pose-time binding stays the only
    writer (``pin_recipe_subject``).
    """
    if has_recipe_subject(gate) and not _unbound(gate) \
            and not _is_late(getattr(gate, "subject_recipe_version", "")):
        try:
            ver = int(str(gate.subject_recipe_version).strip())
        except ValueError:
            return None
        return {"variants": [{"recipe_id": str(gate.subject_recipe_id), "version": ver}],
                "source": "pinned"}
    want = str(getattr(gate, "subject_from_phase", "") or "").strip()
    if not want or task is None:
        return None
    from okuro.orchestrator.job_step import _load_json, tested_variants

    pairs: list = []
    for phase in getattr(task, "phases", None) or []:
        if str(phase.id) != want:
            continue
        for st in phase.subtasks:
            run = getattr(st, "job_run", None) or {}
            if st.status == "done" and run.get("kind") == "test_batch" and run.get("result_path"):
                for pair in tested_variants(_load_json(run["result_path"])):
                    if pair not in pairs:
                        pairs.append(pair)
    if not pairs:
        return None
    return {"variants": [{"recipe_id": r, "version": v} for r, v in pairs],
            "source": "test_result"}


def gate_review_aid(task, gate) -> Optional[dict]:
    """READ-ONLY: the REVIEW AID a gate is decided on, for display, or None.

    Every done test_batch step of the gate's ``subject_from_phase`` that
    carries one (``job_run.review_aid``, written by job_step.review_aid_doc):
    one sheet as it is, several in ONE view grouped by quality
    (``review_aid.aid.combine`` — Quick and Best side by side, nothing ranked
    across them); a lever sweep only when the step ran no comparison.
    ``option_id`` names the gate option the aid's
    recommendation maps to — ``keep-K`` (several variants) / ``good`` (one),
    ``fix`` for a fix — or "" when the gate has no such option. Display
    only: the recommendation is never applied and never preselected.
    """
    want = str(getattr(gate, "subject_from_phase", "") or "").strip()
    if not want or task is None:
        return None
    sweeps: list = []
    sheets: list = []
    for phase in getattr(task, "phases", None) or []:
        if str(phase.id) != want:
            continue
        for st in phase.subtasks:
            run = getattr(st, "job_run", None) or {}
            if st.status == "done" and run.get("kind") == "test_batch" \
                    and isinstance(run.get("review_aid"), dict):
                # Levers W2 — a phase may run a lever SWEEP next to the
                # comparison (onboarding phase 11): the comparison stays the
                # gate's aid; the sweep's effects reach the gate through
                # gate_levers_view. A sweep alone is still shown.
                if run["review_aid"].get("mode") == "sweep":
                    sweeps.append(run["review_aid"])
                else:
                    sheets.append({"quality": _batch_quality(st, run), "part_id": st.id,
                                   "aid": _with_assets(run["review_aid"], run)})
    if sheets:
        # EVERY batch the step ran (MEASURED task-20261016-092045: Quick and
        # Best were tested, the question showed Best only): one sheet as it
        # is, several in one view grouped by quality.
        if len(sheets) == 1:
            found = sheets[0]["aid"]
        else:
            from okuro.media.review_aid.aid import combine

            found = combine(sheets)
    elif sweeps:
        found = sweeps[-1]
    else:
        return None
    rec = found.get("recommendation") or {}
    ids = [str(o.id) for o in getattr(gate, "options", None) or []]
    oid = ""
    if rec.get("action") == "keep" and rec.get("variant"):
        k = int(rec["variant"])
        if f"keep-{k}" in ids:
            oid = f"keep-{k}"
        elif k == 1 and "good" in ids:
            oid = "good"
    elif rec.get("action") == "fix" and "fix" in ids:
        oid = "fix"
    return {**found, "option_id": oid}


def _with_assets(aid: dict, run: dict) -> dict:
    """An aid stored before the view carried the real assets: read them from
    the batch result (read-only) so the compare lightbox has them."""
    if "cells" in aid:
        return aid
    try:
        from okuro.media.review_aid.aid import compare_sets
        from okuro.orchestrator.job_step import _load_json

        return {**aid, **compare_sets(_load_json(run.get("result_path") or ""))}
    except Exception:  # noqa: BLE001 — the sheet alone still shows
        return aid


def _batch_quality(st, run: dict) -> str:
    """The quality a test batch ran: its aid's own (new aids carry it), else
    the one quality its results name, else its label's first word."""
    from okuro.ai_models.recipes import QUALITIES

    q = str((run.get("review_aid") or {}).get("quality") or "")
    if q:
        return q
    try:
        from okuro.orchestrator.job_step import _load_json

        got = {str(r.get("quality")) for r in (_load_json(run.get("result_path") or "")
                                              or {}).get("results") or [] if r.get("quality")}
        if len(got) == 1:
            return got.pop()
    except Exception:  # noqa: BLE001 — the label still says it
        pass
    word = str((getattr(st, "job", None) or {}).get("label") or "").split(" ")[0].lower()
    # The label's first word names a quality only on a quality run ("Quick …");
    # any other label reads as none — the design, logged at DEBUG.
    return coerce(word, QUALITIES, "", what="gate_effects.label_quality",
                  severity=logging.DEBUG)


def pin_recipe_subject(gate, *, db=None, task=None) -> bool:
    """Pin a late-bound Recipe version IN PLACE (newest version of the id;
    O9: id AND version from ``subject_from_phase``'s test result when the
    id is ``from_phase`` — needs ``task``).

    Returns True when it wrote the gate (the caller saves the plan). A pinned
    version never re-binds: the owner must keep deciding about the version
    they were shown, even if a newer draft lands meanwhile.
    """
    if _unbound(gate):
        if task is None:
            return False
        from okuro.orchestrator import golive

        if golive.applies(gate):
            # Go-live per Recipe: one question per Recipe the test step
            # tested — the SET is pinned, never one Recipe for all of them.
            return golive.pin(task, gate)
        try:
            rid, ver = recipe_from_phase(task, gate.subject_from_phase)
        except ValueError as exc:
            logger.warning("gate %s: Recipe not bound from phase — %s", gate.id, exc)
            return False
        gate.subject_recipe_id, gate.subject_recipe_version = rid, str(ver)
        return True
    if not has_recipe_subject(gate) or not _is_late(gate.subject_recipe_version):
        return False
    from okuro.ai_models import recipes as R

    vs = R.versions(gate.subject_recipe_id, db=db)
    if not vs:
        return False
    gate.subject_recipe_version = str(max(int(v["version"]) for v in vs))
    return True


def precheck_recipe_keep(gate, option, *, db=None, task=None) -> None:
    """Refuse (ValueError, gate stays pending) a keep that cannot land.

    Runs BEFORE the gate is locked: set_live itself can only run after the
    gate is resolved (its decision_ref must name a resolved gate), so a keep
    on a draft or a missing version would otherwise lock an ADR that says
    "kept" while the live pointer never moved.
    """
    if not (has_recipe_subject(gate) and getattr(option, "sets_recipe_live", False)):
        return
    pin_recipe_subject(gate, db=db, task=task)
    if _unbound(gate):
        # Say WHY (the binding's own sentence), not "no version".
        recipe_from_phase(task, gate.subject_from_phase) if task is not None else None
        raise ValueError(f"gate {gate.id}: the Recipe to keep is not bound yet")
    if _is_late(gate.subject_recipe_version):
        raise ValueError(
            f"gate {gate.id}: Recipe {gate.subject_recipe_id} has no version "
            f"to keep")
    from okuro.ai_models import recipes as R

    rec = R.get(gate.subject_recipe_id, int(gate.subject_recipe_version), db=db)
    if rec is None:
        raise ValueError(
            f"gate {gate.id}: Recipe {gate.subject_recipe_id} has no version "
            f"{gate.subject_recipe_version}")
    if rec["status"] == R.DRAFT:
        raise ValueError(
            f"gate {gate.id}: Recipe {gate.subject_recipe_id} "
            f"v{gate.subject_recipe_version} is a draft — test it before keeping it")


def on_gate_resolved(task_id: str, gate, option, tasks_dir: Path, *,
                     effect: str = "", db=None, ref: str = "") -> dict:
    """After the gate is resolved and saved: the Recipe side of the decision.

    Writes one ``recipe_events`` row (kind ``decision``) and, for a keep
    option, calls ``recipes.set_live`` with ``decision_ref = ref`` — the
    resolver's ``gate_identity.decision_ref`` of this gate (default
    ``gate:<task>/<gate id>``). Returns ``{"decision_event": id, "live":
    {...}}`` or ``{}`` for a gate with no Recipe subject. Exceptions
    propagate to the caller, which logs them.
    """
    if not has_recipe_subject(gate) or _unbound(gate) or _is_late(gate.subject_recipe_version):
        return {}
    from okuro.ai_models import recipes as R

    ref = ref or f"gate:{task_id}/{gate.id}"
    rid, ver = gate.subject_recipe_id, int(gate.subject_recipe_version)
    out: dict = {"decision_event": R.record_gate_decision(
        rid, ver, ref, effect=effect, tasks_dir=tasks_dir, db=db)}
    if getattr(option, "sets_recipe_live", False):
        out["live"] = R.set_live(rid, ver, ref, surface="orchestrator",
                                 actor="orchestrator-gate", db=db,
                                 tasks_dir=tasks_dir)
    return out


# --- levers W2 (plan 74c10a6a §3 step 4 / package 2.5) ---------------------------

import re as _re

#: Options that KEEP a Recipe version at a review question: keep-K
#: (onboarding rounds), keep (lever discovery), good (one-variant rounds).
_KEEP_ID = _re.compile(r"^(?:keep(?:-(\d+))?|good)$")


def is_keep_option(option_id: str) -> bool:
    return bool(_KEEP_ID.match(str(option_id or "")))


def curates_levers(option) -> bool:
    """Whether an answer CURATES levers: it keeps a version for good — an
    option that sets it live (onboarding gate-live, one-variant good) or the
    plain ``keep`` of lever discovery. A round's keep-K only picks the
    variant that goes on to Best: its levers are not proven yet (the sweep
    proves the kept version next to its Best test) and the sweep proves only
    uncurated ("selected") levers, so curating there would skip the proof."""
    if option is None:
        return False
    return bool(getattr(option, "sets_recipe_live", False)) or \
        str(getattr(option, "id", "")) == "keep"


def kept_variant(task, gate, option_id: str) -> Optional[tuple[str, int]]:
    """The (Recipe id, version) a keep option keeps: keep-K = the K-th
    version the gate's basis tested (the same ``tested_variants`` order the
    test report prints); keep / good / a make-live option = the one version
    (pinned, or the only one tested). None when the gate judges no Recipe or
    the basis tested several versions and the option names none."""
    m = _KEEP_ID.match(str(option_id or ""))
    view = gate_recipe_view(task, gate)
    variants = (view or {}).get("variants") or []
    if not m:
        return ((str(variants[0]["recipe_id"]), int(variants[0]["version"]))
                if len(variants) == 1 else None)
    k = int(m.group(1)) if m.group(1) else 1
    if not variants or k > len(variants):
        return None
    v = variants[k - 1]
    return str(v["recipe_id"]), int(v["version"])


#: What a sweep's effect row may carry onto a curated lever's ``effect``.
MEASURED_FIELDS = ("status", "visible", "direction", "claim", "cost_s", "verdict", "why",
                   "metric_keys", "batch", "outputs_changed", "acts_like")


def sweep_aids(task, gate) -> list[dict]:
    """The lever-SWEEP review aids (``mode: sweep``, the W2 sweep package's
    gate view: top-level ``recipe_id`` / ``version`` + ``effects`` rows with
    ``id`` and the measured ``status`` / ``verdict`` / ``direction`` /
    ``cost_s`` …) of the gate's basis phase, oldest first."""
    want = str(getattr(gate, "subject_from_phase", "") or "").strip()
    out: list = []
    for phase in getattr(task, "phases", None) or []:
        if not want or str(phase.id) != want:
            continue
        for st in phase.subtasks:
            run = getattr(st, "job_run", None) or {}
            aid = run.get("review_aid")
            if st.status == "done" and run.get("kind") == "test_batch" \
                    and isinstance(aid, dict) and aid.get("mode") == "sweep":
                out.append(aid)
    return out


def _strip_rows(task, gate) -> dict:
    """``{(recipe_id, version, lever_id): effect row}`` from the sweep aids
    (newest wins). Read tolerantly: no sweep = {}."""
    out: dict = {}
    for aid in sweep_aids(task, gate):
        rid, ver = str(aid.get("recipe_id") or ""), str(aid.get("version") or "")
        for r in aid.get("effects") or []:
            if isinstance(r, dict) and r.get("id"):
                out[(rid, ver, str(r["id"]))] = {k: r.get(k) for k in MEASURED_FIELDS
                                                 if k in r}
    return out


def measured_effects(task, gate, recipe_id: str, version: int) -> dict:
    """``{lever_id: measured effect}`` the sweep found for one version."""
    return {lid: row for (rid, ver, lid), row in _strip_rows(task, gate).items()
            if rid == str(recipe_id) and ver == str(version)}


def gate_levers_view(task, gate) -> Optional[dict]:
    """READ-ONLY: the levers a review question proposes, per tested version,
    with their measured effect — what the owner curates at a keep. None for a
    gate that judges no Recipe or whose versions carry no levers. Never
    raises (display only)."""
    try:
        view = gate_recipe_view(task, gate)
        if not view:
            return None
        from okuro.ai_models import recipes as R
        from okuro.ai_models.levers.validate import lever_defaults

        strip = _strip_rows(task, gate)
        variants = []
        for k, v in enumerate(view.get("variants") or [], start=1):
            rec = R.get(v["recipe_id"], int(v["version"]))
            if rec is None or not rec.get("levers"):
                continue
            rows = []
            for lv in rec["levers"]:
                eff = dict(lv.get("effect") or {})
                s = strip.get((str(v["recipe_id"]), str(v["version"]), lv["id"]))
                rows.append({
                    "id": lv["id"], "term": lv.get("term"), "label": lv.get("label"),
                    "says": lv.get("says"), "kind": lv.get("kind"),
                    "values": lv.get("values"), "interacts": lv.get("interacts"),
                    "recommended": lv.get("recommended"),
                    "default": (lever_defaults(lv, rec) or {}).get("quick"),
                    "status": str((s or {}).get("status") or eff.get("status") or "selected"),
                    "effect": {**eff, **({"measured": s} if s else {})}})
            variants.append({"variant": k, "recipe_id": v["recipe_id"],
                             "version": int(v["version"]), "levers": rows})
        return {"variants": variants} if variants else None
    except Exception as exc:  # noqa: BLE001 — display only
        logger.warning("gate %s: levers view not built — %s", getattr(gate, "id", "?"), exc)
        return None


def fix_lever_deltas(task, gate, option_id: str, rationale: str) -> Optional[dict]:
    """"fix: <words>" -> lever deltas for the next round (levers/translate:
    local LLM, word-list fallback, validated against each tested version's
    levers). Called BEFORE the gate lock (an LLM call must not hold it).
    None when the option is not a fix, there are no words, or no version
    carries levers; ``changes`` empty = no word matched a lever (today's
    behaviour: the words alone reach the next brief)."""
    if str(option_id or "") != "fix" or not str(rationale or "").strip():
        return None
    try:
        view = gate_recipe_view(task, gate)
        if not view:
            return None
        from okuro.ai_models import recipes as R
        from okuro.ai_models.levers.translate import translate

        per, unmatched = [], None
        for v in view.get("variants") or []:
            rec = R.get(v["recipe_id"], int(v["version"]))
            if rec is None or not rec.get("levers"):
                continue
            vocab = (R.get_module(rec["module"]) or {}).get("lever_vocab") or []
            got = translate(rationale, rec, vocab)
            per.append({"recipe_id": rec["id"], "version": rec["version"],
                        "changes": got["changes"], "via": got["via"]})
            unmatched = got["unmatched"] if unmatched is None else \
                [u for u in unmatched if u in got["unmatched"]]
        if not per:
            return None
        return {"words": rationale, "variants": per, "unmatched": unmatched or []}
    except Exception as exc:  # noqa: BLE001 — the words still reach the brief
        logger.warning("gate %s: fix words not translated — %s", getattr(gate, "id", "?"), exc)
        return None


def prepare_curation(task, gate, option, rationale: str, levers: Optional[dict]
                     ) -> Optional[dict]:
    """Under the gate lock, BEFORE it resolves: the curation a keep answer
    carries (structured ``levers`` field + curation lines in the words),
    checked against the kept version's levers. Raises ValueError (gate stays
    pending) on a curation that names levers the version does not have.
    Returns ``{recipe_id, version, curation}`` or None (no keep / no levers;
    a keep without curation input still curates: every lever the sweep did
    not find inert is kept)."""
    oid = getattr(option, "id", "") if option is not None else ""
    if not curates_levers(option):
        if levers:
            raise ValueError(f"gate {gate.id}: levers are curated with the answer that keeps "
                             f"a version for good (make live / keep), not with "
                             f"{oid or 'a skip'}")
        return None
    from okuro.ai_models.levers.curation import CurationError, check, merge, normalize, \
        parse_curation

    try:
        cur = merge(normalize(levers), parse_curation(rationale))
    except CurationError as exc:
        raise ValueError(f"gate {gate.id}: {exc}") from exc
    kept = kept_variant(task, gate, oid)
    if kept is None:
        if cur:
            raise ValueError(f"gate {gate.id}: no tested version to curate levers on")
        return None
    from okuro.ai_models import recipes as R

    rec = R.get(kept[0], kept[1])
    if rec is None or not rec.get("levers"):
        if cur:
            raise ValueError(f"gate {gate.id}: {kept[0]} v{kept[1]} has no levers to curate")
        return None
    try:
        check(rec["levers"], cur)
    except CurationError as exc:
        raise ValueError(f"gate {gate.id}: {exc}") from exc
    out = {"recipe_id": kept[0], "version": kept[1], "curation": cur}
    measured = measured_effects(task, gate, kept[0], kept[1])
    if measured:
        out["measured"] = measured
    return out


def apply_lever_curation(task_id: str, gate, prepared: dict, tasks_dir: Path, *,
                         db=None, ref: str = "") -> dict:
    """After the gate is resolved and saved: write the curated levers INTO
    the kept version (recipes.curate_levers, decision_ref = ``ref``, this
    gate's ``gate_identity.decision_ref`` — only the owner's own answer
    authorises it). Exceptions propagate to the caller, which logs them; the
    decision stands either way."""
    from okuro.ai_models import recipes as R

    return R.curate_levers(prepared["recipe_id"], int(prepared["version"]),
                           prepared.get("curation") or {},
                           ref or f"gate:{task_id}/{gate.id}",
                           surface="orchestrator", actor="orchestrator-gate", db=db,
                           tasks_dir=tasks_dir, caller_task_id=task_id,
                           measured=prepared.get("measured"))
