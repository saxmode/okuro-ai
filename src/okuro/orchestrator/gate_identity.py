# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Gate identity — the ONE answer to "which gate does this gate id
#   name?" and "which decision records are that gate's?", for a plan that
#   holds several gates under one id, plus the rule that keeps every gate a
#   re-plan or a follow-up brings in under an id no gate of the task holds.
# index: holders / split_key / phase_of / gate_of / is_live / gate_key /
#   decision_ref / phase_holding (the live gate of an id; the owner's
#   question id; an effect's exact reference) | adr_phase /
#   adr_matches / adrs_of (the records of exactly one gate) | taken_ids /
#   fresh_id / unique_gate_ids (a new gate never reuses a taken id)
# AGENT_HEADER_END -->
"""Gate identity: one gate id, one gate.

**The defect (MEASURED 2026-10-21, okuro main b6e570b56).** A re-plan brings
in planner-written gates under the ids the planner chose, and the planner
re-asks a question under the id of the question it replaces. MOSS-Image
(task-20261017-133028) ended with three phases whose gate is
``gate-make-live-moss-image``: step 4 (retired), step 11 (retired) and
step 14 (pending, the question the run waits on). Every lookup took the
FIRST phase with that id, so the owner's answer reached step 4 and was
refused ("already retired"), and a decision record was matched by gate id
alone, whatever step it was given on.

**The rules.**

* A gate id names ONE gate: :func:`phase_of` — the pending one (the LOWEST
  step when several are: the one the engine asks first, as
  ``state.pending_decision_gates`` orders them), else the one on the highest
  step. Every lookup by gate id goes through it
  (``tests/orchestrator/test_gate_identity.py`` refuses a new first-match
  lookup anywhere else).
* The owner's page names each question by :func:`gate_key` — the gate id
  for the gate the id names, ``<id>@step-<n>`` for an older one — so a
  reader matching questions by id reaches the live question. An answer's
  own effects hand on the same key (:func:`decision_ref`), and every lookup
  here reads it back to exactly that gate.
* A decision record belongs to the gate on ITS step (``adr["phase_id"]``,
  else ``adr["decision"]["phase_id"]``): :func:`adr_matches`. A record of a
  retired / void / older gate never counts as the live gate's answer. A
  record that names no step counts only while one gate holds the id.
* A gate added to a task (``state.replace_remaining``, ``state.append_phases``,
  a re-asked consent question) gets an id no gate of the task holds —
  retired, void and answered ones included — by the plan-change rule
  ``<id>-<n>`` (:func:`fresh_id`, :func:`unique_gate_ids`). References to the
  old id inside the new phases' parts (a ``decision_ref
  gate:<task>/<id>`` in their words or job args) follow the rename per
  phase; one that two new gates could mean is left as written and logged.

Works on dataclasses (``state.Phase``) and on plan / task dicts (the
onboarding audit reads ``plan.yaml`` as data).
"""

from __future__ import annotations

import logging
import re
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)


def _f(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _gate(phase: Any) -> Any:
    return _f(phase, "decision_gate")


def _gid(gate: Any) -> str:
    return str(_f(gate, "id") or "") if gate is not None else ""


def _pid(phase: Any) -> int:
    try:
        return int(_f(phase, "id") or 0)
    except (TypeError, ValueError):
        return 0


def _phases(src: Any) -> list:
    """The phases of a task, a plan dict or a list of phases."""
    if src is None:
        return []
    if isinstance(src, (list, tuple)):
        return list(src)
    return list(_f(src, "phases") or [])


# ── the live gate of an id ─────────────────────────────────────────────────

def holders(src: Any, gate_id: str) -> list:
    """Every phase whose gate carries ``gate_id``, by step."""
    gid = str(gate_id or "")
    if not gid:
        return []
    return sorted((p for p in _phases(src) if _gid(_gate(p)) == gid), key=_pid)


#: A :func:`gate_key` of an older holder: ``<id>@step-<n>``.
_KEY = re.compile(r"^(?P<id>.+)@step-(?P<step>\d+)$")


def split_key(src: Any, gate_id: str) -> tuple[str, Optional[int]]:
    """``(gate id, step)`` a reference names: a gate id any gate holds is
    itself (step None = the rule of :func:`phase_of`); ``<id>@step-<n>`` (a
    :func:`gate_key`) names the gate ``id`` on step ``n`` exactly."""
    gid = str(gate_id or "")
    m = _KEY.match(gid)
    if m is None or holders(src, gid):
        return gid, None
    return m.group("id"), int(m.group("step"))


def phase_of(src: Any, gate_id: str, *, upto: Optional[int] = None) -> Optional[Any]:
    """THE phase ``gate_id`` names on ``src`` (a task, a plan dict or a list
    of phases): the one whose gate is pending — the LOWEST step when several
    are, the one the engine waits on (``state.pending_decision_gates`` asks
    in plan order and an earlier open question comes first), so an owner's
    answer by id reaches the question that is asked — else the one on the
    highest step. A :func:`gate_key` ``<id>@step-<n>`` names that step's gate
    exactly. ``upto`` = among steps up to that one only (the question that
    covered a step sits on it or before it). None = no gate holds the id."""
    gid, step = split_key(src, gate_id)
    hs = [p for p in holders(src, gid) if (upto is None or _pid(p) <= int(upto))
          and (step is None or _pid(p) == step)]
    if not hs:
        return None
    pending = [p for p in hs if str(_f(_gate(p), "status") or "pending") == "pending"]
    return pending[0] if pending else hs[-1]


def gate_of(src: Any, gate_id: str) -> Optional[Any]:
    """The gate ``gate_id`` names (:func:`phase_of`), or None."""
    p = phase_of(src, gate_id)
    return _gate(p) if p is not None else None


def is_live(src: Any, phase: Any) -> bool:
    """``phase``'s gate is the gate its id names — always, while one phase
    holds the id."""
    gate = _gate(phase)
    if gate is None:
        return False
    live = phase_of(src, _gid(gate))
    return live is not None and _pid(live) == _pid(phase)


def gate_key(src: Any, phase: Any) -> str:
    """The handle of the gate on ``phase`` that no other gate of ``src``
    shares — what the owner's page uses as the question's id: the gate id
    while ``phase`` holds the gate that id names (always, on a task whose ids
    are unique), else ``<id>@step-<n>``. A reader matching questions by id
    (``needs.question_id``, ``projection.waiting_question``, the page) then
    reaches the live question, never an older one under the same id; every
    lookup here reads a key back to exactly that gate (:func:`split_key`)."""
    gid = _gid(_gate(phase))
    return gid if is_live(src, phase) else f"{gid}@step-{_pid(phase)}"


def decision_ref(task_id: str, src: Any, phase: Any) -> str:
    """``gate:<task>/<key>`` — the decision_ref an answer's own effect hands
    on (set_live, lever curation): it names THIS gate even while another
    gate under the same id is the one the id names (two pending holders:
    the lower one answered, the higher one now asked)."""
    return f"gate:{task_id}/{gate_key(src, phase)}"


def taken_ids(src: Any) -> set[str]:
    """Every gate id ``src`` holds (retired, void and answered included)."""
    return {_gid(_gate(p)) for p in _phases(src)} - {""}


def phase_holding(src: Any, gate: Any) -> Optional[Any]:
    """The phase that holds this very gate object, else the phase its id names."""
    for p in _phases(src):
        if _gate(p) is gate:
            return p
    return phase_of(src, _gid(gate))


# ── the decision records of one gate ───────────────────────────────────────

def adr_phase(adr: dict) -> Optional[str]:
    """The step an ADR was given on (``phase_id``, else its decision record's),
    as a string; None = it names none."""
    pid = adr.get("phase_id")
    if pid in (None, ""):
        d = adr.get("decision")
        pid = d.get("phase_id") if isinstance(d, dict) else None
    return None if pid in (None, "") else str(pid)


def adr_matches(src: Any, adr: Any, gate_id: str, phase_id: Any = None) -> bool:
    """``adr`` is a decision record of the gate ``gate_id`` names on step
    ``phase_id`` (None = the step :func:`phase_of` names). An id no gate of
    ``src`` holds (a pseudo-gate such as a blocked-review answer) matches by
    id alone; a record that names no step counts only while ONE gate holds
    the id — it cannot prove which one it answered."""
    gid, step = split_key(src, gate_id)
    if phase_id is None:
        phase_id = step
    if not isinstance(adr, dict) or str(adr.get("gate_id") or "") != gid:
        return False
    hs = holders(src, gid)
    if not hs:
        return True
    if phase_id is None:
        phase_id = _f(phase_of(hs, gid), "id")
    at = adr_phase(adr)
    if at is None:
        return len(hs) == 1
    return at == str(phase_id)


def adrs_of(task: Any, gate_id: str, phase_id: Any = None, *, plan: Any = None) -> list[dict]:
    """The ADRs of exactly one gate (:func:`adr_matches`), oldest first.
    ``plan`` = where the phases are when they are not on ``task`` (the audit
    reads ``task.yaml`` and ``plan.yaml`` apart)."""
    src = task if plan is None else plan
    gid, step = split_key(src, gate_id)
    if phase_id is None:
        phase_id = step if step is not None else _f(phase_of(src, gid), "id")
    return [a for a in _f(task, "adrs") or [] if adr_matches(src, a, gid, phase_id)]


# ── a new gate never reuses a taken id ─────────────────────────────────────

def fresh_id(gate_id: str, taken: Iterable[str]) -> str:
    """``gate_id``, or ``<gate_id>-<n>`` (n = 2, 3, …) while it is taken —
    the rule a plan-change question has always had (B5)."""
    taken = set(taken)
    base = gid = str(gate_id)
    n = 2
    while gid in taken:
        gid, n = f"{base}-{n}", n + 1
    return gid


def _ref_pattern(ids: Iterable[str]) -> "re.Pattern[str]":
    # Each id as a whole token ("gate-x" inside "gate-x-2" is another id), all
    # in ONE pass: a rename never feeds the next one.
    alts = "|".join(re.escape(i) for i in sorted(ids, key=len, reverse=True))
    return re.compile(r"(?<![\w-])(?:" + alts + r")(?![\w-])")


def _strings(st: Any) -> list[str]:
    """Every string of a part's referencing fields."""
    out: list[str] = []

    def walk(v: Any) -> None:
        if isinstance(v, str):
            out.append(v)
        elif isinstance(v, list):
            for x in v:
                walk(x)
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)

    for name in _PART_FIELDS:
        walk(_f(st, name))
    return out


def _rewrite(value: Any, pat: "re.Pattern[str]", renamed: dict) -> Any:
    if isinstance(value, str):
        return pat.sub(lambda m: renamed[m.group(0)], value)
    if isinstance(value, list):
        return [_rewrite(v, pat, renamed) for v in value]
    if isinstance(value, dict):
        return {k: _rewrite(v, pat, renamed) for k, v in value.items()}
    return value


#: The fields of a part that can name a gate (a ``decision_ref`` in its words,
#: its criteria or its job args).
_PART_FIELDS = ("description", "acceptance_criteria", "inputs", "outputs", "job")


def unique_gate_ids(existing: Any, new_phases: list, *,
                    ambiguous: Optional[list] = None) -> dict[str, str]:
    """Give every gate of ``new_phases`` an id that no gate of ``existing``
    (a task or its phases — retired, void and answered gates included) and
    no earlier new phase holds (:func:`fresh_id`). IN PLACE on the new
    phases' gates (dataclass phases: the writers' shape).

    References to a renamed id inside the new phases' parts follow, PER
    PHASE: a part names its own phase's gate under that phase's new id; a
    part naming the id of ONE other new phase's gate follows that rename. An
    id two new phases share is ambiguous from any third phase: the reference
    stays as written, is logged, and is appended to ``ambiguous`` as
    ``{part, gate_id, gates}`` (gates = the ids the new phases now hold).
    Returns ``{old id: new id}`` of the renames — the first, when two new
    phases renamed one id ({} = none)."""
    new_ids = {id(p) for p in new_phases or []}
    taken = taken_ids([p for p in _phases(existing) if id(p) not in new_ids])
    renamed: dict[str, str] = {}
    claims: dict[str, list[str]] = {}          # old id -> the ids its claimants hold now
    own: dict[int, tuple[str, str]] = {}       # id(phase) -> (old id, new id)
    for p in new_phases or []:
        gate = _gate(p)
        gid = _gid(gate)
        if not gid:
            continue
        new = fresh_id(gid, taken)
        taken.add(new)
        claims.setdefault(gid, []).append(new)
        own[id(p)] = (gid, new)
        if new != gid:
            gate.id = new
            renamed.setdefault(gid, new)
    moved = {old for old, now in claims.items() if any(n != old for n in now)}
    if not moved:
        return renamed
    pat = _ref_pattern(moved)
    for p in new_phases:
        mine = own.get(id(p))
        to: dict[str, str] = {}
        for old in moved:
            if mine is not None and mine[0] == old:
                to[old] = mine[1]                  # its own gate
            elif len(claims[old]) == 1:
                to[old] = claims[old][0]           # the one new gate under that id
        for st in _f(p, "subtasks") or []:
            unknown = sorted(old for old in moved if old not in to
                             and any(pat.search(t) for t in _strings(st)))
            for old in unknown:
                logger.warning("gate identity: part %s names %s, which %d new gates share "
                               "(%s) — left as written", _f(st, "id"), old,
                               len(claims[old]), ", ".join(claims[old]))
                if ambiguous is not None:
                    ambiguous.append({"part": str(_f(st, "id") or ""), "gate_id": old,
                                      "gates": list(claims[old])})
            if not to:
                continue
            for name in _PART_FIELDS:
                if hasattr(st, name):
                    setattr(st, name, _rewrite(getattr(st, name), pat,
                                               {**{o: o for o in moved}, **to}))
    return renamed
