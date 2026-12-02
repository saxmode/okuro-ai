# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: GO-LIVE PER RECIPE (owner decision 2026-10-15). A make-live question
#   whose Recipe is bound from a test step (``subject_recipe_id: from_phase``)
#   is put to the owner ONCE PER RECIPE that step tested, one at a time, each
#   with three answers: live / improve it / drop. Keyed on data (what the test
#   step tested), never on how the plan writer worded the question.
#   live    -> that version goes live now (recipes.set_live, decision_ref = the
#              gate; the record names the Recipe).
#   improve -> needs the owner's note; when every Recipe has its answer: on a
#              DRAWN workflow its own round is filed as the owner's follow-up,
#              applied as recorded by the plan queue (owner D1(c), WP A1:
#              plan_queue.apply_round, the agent steps handed the owner's
#              words — no planner, no plan-change question); on a planned task
#              a FINDINGS REQUEST is filed through the re-plan primitive (the
#              owner's words, his Made ratings, what the round delivers and
#              the facts) and the PLANNER plans the round (owner D3); a plan
#              that does not ask the same question again for the new version
#              is refused (replan I6 via not_asked_again).
#   drop    -> nothing moves; recorded. When every Recipe was dropped and none
#              of the task's Recipes went live, the task stops (nothing goes live).
# index: LIVE/IMPROVE/DROP | applies | questions | pin | open_questions | current |
#   answer_of | answer_options | recipe_name | question_prompt | answer (under
#   the lock) | after_answer (after the save) | decision_for (authority) |
#   answered_live | recipe_aid (every batch of the test step, grouped by
#   quality) | judge_recommendation (the judge's verdicts on the shown
#   results, never "keep") | awaiting_fields / refresh_awaiting (the parked
#   payload asks what the owner is asked: overlay "per-recipe") | gate_view |
#   made_by | verdict_lines | judged_items | improve_request | _queue_improve |
#   ROUND_RUN_STATE | round_words | round_of | _queue_round | round_phases
#   (improve on a drawn workflow) | QUALIFY_RATINGS / QUALIFY_INSTRUCTION |
#   test_batches | comparisons (one per test input, every result) | qualify /
#   record_qualify (the owner's rating + comment per comparison) | qualify_lines
# AGENT_HEADER_END -->
"""Go-live per Recipe: one question per Recipe, answered live / improve it / drop.

The answers live ON the gate (``DecisionGate.recipe_answers``, one entry per
Recipe question, keyed ``<recipe id>@v<version>``) and each one writes its own
ADR whose decision record names its Recipe. The gate stays pending until
every Recipe has an answer; only then does the step behind it run (or the
plan change for "improve it" happen), so the steps after the question run
once, about every Recipe at once.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, replace
from pathlib import Path
from typing import Optional

from okuro.clock import utc_now_naive

logger = logging.getLogger(__name__)

LIVE, IMPROVE, DROP = "live", "improve", "drop"
ANSWERS = (LIVE, IMPROVE, DROP)

#: A fix-round question (keep variant K / fix) compares versions of ONE Recipe;
#: it is not a go-live question about each Recipe.
_ROUND_ID = re.compile(r"^(?:keep-\d+|fix)$")

#: The three answers, worded for the owner. ``live`` carries
#: ``sets_recipe_live`` so every reader of an ADR ("did a Recipe go live?")
#: reads it the way it reads a plan's make-live option.
_WORDS = {
    LIVE: ("live", "This version goes live now; Make uses it from then on."),
    # Only what okuro guarantees: the planner plans the round (owner D3), and
    # a plan that does not ask again is refused (replan I6, not_asked_again).
    IMPROVE: ("improve it",
              "Your note, with your ratings in Made, goes to the run. This question comes "
              "back for the new version."),
    DROP: ("drop", "This Recipe does not go live. The task's other Recipes are not affected."),
}


APPEND_WORDS = ("The agent makes another round with your words and ratings; this question "
                "comes back for its new version.")


def answer_options(mode: str = "") -> list:
    """The three answers as gate options (for views and ADRs)."""
    from okuro.orchestrator.state import DecisionGateOption

    return [DecisionGateOption(id=a, label=_WORDS[a][0], sets_recipe_live=(a == LIVE),
                               description=APPEND_WORDS if (a, mode) == (IMPROVE, "append")
                               else _WORDS[a][1]) for a in ANSWERS]


def _option(answer: str):
    return next(o for o in answer_options() if o.id == answer)


# ── which questions ─────────────────────────────────────────────────────────

def applies(gate) -> bool:
    """A make-live question bound from a test step (or one that already holds
    per-Recipe answers) is asked per Recipe. A fix-round question is not."""
    if gate is None:
        return False
    if getattr(gate, "recipe_answers", None):
        return True
    from okuro.orchestrator import authority as A
    from okuro.orchestrator.gate_effects import RECIPE_FROM_PHASE

    if str(getattr(gate, "subject_recipe_id", "") or "").strip() != RECIPE_FROM_PHASE:
        return False
    if not str(getattr(gate, "subject_from_phase", "") or "").strip():
        return False
    if A.gate_invariant(gate) != A.MAKE_LIVE:
        return False
    return not any(_ROUND_ID.match(str(getattr(o, "id", ""))) for o in gate.options or [])


def _qid(recipe_id: str, version) -> str:
    return f"{recipe_id}@v{int(version)}"


def _tested(task, gate) -> list[tuple[str, int]]:
    """(Recipe id, version) pairs the gate's test step produced results for,
    in the order the test report lists them."""
    from okuro.orchestrator.gate_effects import gate_recipe_view

    view = gate_recipe_view(task, gate) or {}
    if view.get("source") != "test_result":
        return []
    return [(str(v["recipe_id"]), int(v["version"])) for v in view.get("variants") or []]


def questions(task, gate) -> list[dict]:
    """One entry per Recipe question: the pinned set when the gate holds one,
    else derived from the test step. Copies — callers never mutate the gate
    through them."""
    pinned = [dict(e) for e in getattr(gate, "recipe_answers", None) or [] if isinstance(e, dict)]
    if pinned:
        return pinned
    return [{"id": _qid(r, v), "recipe_id": r, "version": v, "answer": "", "note": "",
             "actor": "", "surface": "", "at": ""}
            for r, v in _tested(task, gate)]


def pin(task, gate) -> bool:
    """Pin the question set onto the gate (pose time, or the first answer):
    the owner keeps deciding about the versions they were shown. True when the
    gate was written (the caller saves the plan)."""
    if getattr(gate, "recipe_answers", None) or not applies(gate):
        return False
    qs = questions(task, gate)
    if not qs:
        return False
    gate.recipe_answers = qs
    return True


def open_questions(task, gate) -> list[dict]:
    return [q for q in questions(task, gate) if not q.get("answer")]


def current(task, gate) -> Optional[dict]:
    """The Recipe question the owner is asked now (the first unanswered)."""
    qs = open_questions(task, gate)
    return qs[0] if qs else None


def answer_of(gate, option_id: str) -> Optional[str]:
    """``live`` / ``improve`` / ``drop`` for an answer to this gate, or None.
    A plan option that sets the Recipe live is the per-Recipe ``live`` (a
    plan written before this rule, an older caller); a plan's stop option is
    not a per-Recipe answer — it stops the whole question (the gate's legacy
    meaning, still honoured)."""
    oid = str(option_id or "")
    if oid in ANSWERS:
        return oid
    opt = next((o for o in getattr(gate, "options", None) or [] if o.id == oid), None)
    if opt is not None and getattr(opt, "sets_recipe_live", False):
        return LIVE
    return None


# ── words ───────────────────────────────────────────────────────────────────

def recipe_name(recipe_id: str, version, *, db=None) -> str:
    """"Draw · flux-2-klein-4b v2" — the Module's label, the model, the version."""
    module, _, model_ref = str(recipe_id).partition("/")
    label = module[:1].upper() + module[1:]
    try:
        from okuro.ai_models import recipes as R

        label = str((R.get_module(module, db=db) or {}).get("label") or label)
    except Exception:  # noqa: BLE001 — words only
        pass
    model = model_ref.split(".", 1)[1] if "." in model_ref else model_ref
    return f"{label} · {model} v{int(version)}"


def question_prompt(gate, recipe_id: str, version, task=None) -> str:
    """The plan's question about ONE Recipe: its first line names the Recipe;
    the licence and why lines okuro wrote stay — with ``task``, the licence
    line links what the TASK's records name (plan_contract.licence_prompt:
    a re-plan after the download has no pull step to read it from)."""
    prompt, brought = str(getattr(gate, "prompt", "") or ""), []
    if task is not None:
        try:
            from okuro.orchestrator.plan_contract import licence_prompt

            prompt = licence_prompt(task, gate)
            brought = (brought_lines(task, gate) + with_live_lines(task, gate)
                       + noted_lines(task) + lacked_lines(task))
        except Exception as exc:  # noqa: BLE001 — words only: the plan's line stays
            logger.warning("gate %s: licence line not read from the task — %s",
                           getattr(gate, "id", "?"), exc)
    lines = prompt.split("\n")
    head = f"Make {recipe_name(recipe_id, version)} live?"
    rest = lines[1:] if lines and lines[0].strip().lower().startswith("make this live") else lines
    return "\n".join([head] + [x for x in rest if x.strip()] + brought)


def brought_lines(task, gate) -> list[str]:
    """What this run downloaded or installed, read from its own records (its
    sessions' okuro tool calls, the tested versions' runtime pins): one line each."""
    from okuro.ai_models import recipes as R
    from okuro.db import get_db

    rows = get_db().fetchall(
        "SELECT ti.tool_name, ti.args, ti.result FROM tool_invocations ti JOIN sessions_inline s"
        " ON s.id = ti.session_id WHERE s.task_id = ? AND ti.error IS NULL AND ti.tool_name IN"
        " ('model_pull', 'comfy_install_nodes') ORDER BY ti.executed_at", (task.id,))
    out: list[str] = []
    for r in rows:
        args, res = json.loads(r["args"] or "{}"), str(r["result"] or "")
        if res.startswith("⚠"):
            continue                                    # refused or failed: nothing landed
        if r["tool_name"] == "model_pull" and "— dry run" not in res.split("\n", 1)[0]:
            size = re.search(r"\| files \| \d+, ([\d.]+ GB)", res)
            name = " ".join(str(x) for x in (args.get("ref"), args.get("file")) if x)
            out.append(f"- model {name}: {size.group(1) if size else 'size not published'}")
        elif r["tool_name"] == "comfy_install_nodes":
            out += [f"- node pack {x.get('repo') if isinstance(x, dict) else x}"
                    for x in args.get("repos") or []]
    for q in questions(task, gate):
        pin = (R.get(q["recipe_id"], int(q["version"])) or {}).get("runtime_pin") or {}
        if pin.get("comfyui_revision"):
            out.append(f"- runtime version {pin['comfyui_revision']}")
    out = list(dict.fromkeys(out))
    return ["This run brought onto the machine:", *out] if out else []


#: How many of okuro's own gaps the verdict card names (the run's document
#: "What okuro lacked in this run" holds them all).
LACKED_SHOWN = 5


def lacked_lines(task) -> list[str]:
    """What okuro itself lacked while this run worked (its platform requests,
    noted — never a card of their own in a Try-started run): one line each,
    in the agent's words, kept for okuro's maintainers."""
    from okuro.orchestrator.owner_questions import platform_requests_of

    rows = [r for r in platform_requests_of(task) if r.get("summary")]
    if not rows:
        return []
    out = [f"- {r['summary']}" for r in rows[:LACKED_SHOWN]]
    if len(rows) > LACKED_SHOWN:
        out.append(f"- and {len(rows) - LACKED_SHOWN} more (this run's documents list them)")
    return ["okuro itself lacked, kept for its maintainers:", *out]


def noted_lines(task) -> list[str]:
    """What the run's agent noted beside its question (a scope it left out, a
    check to keep) — never a card of its own in a Try-started run, so the
    verdict is where the owner reads it."""
    from okuro.orchestrator.owner_questions import agent_notes_of

    rows = list(dict.fromkeys(agent_notes_of(task)))
    if not rows:
        return []
    out = [f"- {r}" for r in rows[:LACKED_SHOWN]]
    if len(rows) > LACKED_SHOWN:
        out.append(f"- and {len(rows) - LACKED_SHOWN} more (the run's hand-over lists them)")
    return ["The agent noted:", *out]


def with_live_lines(task, gate) -> list[str]:
    """What the answer ``live`` switches on besides the Recipe (owner D1 = A
    (b): a new Module and a new runtime go live WITH the verdict, not as
    separate asks): the DRAFT Module a Recipe of this question lives in, and
    a model service this run registered on its Try (``try:<request>``) that a
    Recipe runs on. Read from the records; nothing listed = nothing extra."""
    from okuro.ai_models import recipes as R

    out: list[str] = []
    for q in questions(task, gate):
        rec = R.get(q["recipe_id"], int(q["version"])) or {}
        mod = R.get_module(str(rec.get("module") or "")) or {}
        if mod.get("status") == R.DRAFT:
            out.append(f"- the new Module {mod.get('label') or mod['id']} ({mod['id']})")
        name = str(rec.get("runtime") or "")
        if name:
            from okuro.inference.runtime_data import try_request_of

            if try_request_of(name):
                out.append(f"- the model service {name} (it stays only with live)")
    out = list(dict.fromkeys(out))
    return ["With live, these go live too:", *out] if out else []


# ── answering ───────────────────────────────────────────────────────────────

def _basis_phase(gate) -> Optional[int]:
    try:
        return int(str(getattr(gate, "subject_from_phase", "") or "").strip())
    except ValueError:
        return None


def answer(task, phase_id: int, gate, *, option_id: str, note: str, actor: str,
           surface: str, tasks_dir: Path, recipe_id: str = "",
           recipe_version: Optional[int] = None, levers: Optional[dict] = None) -> dict:
    """Record one Recipe's answer IN PLACE. The caller holds the task lock,
    has checked who answers (authority.check_answer), saves afterwards and
    then calls :func:`after_answer`.

    Returns ``{"adr", "entry", "resolved", "curation"}``. Raises ValueError —
    nothing changed, the question stays open — for an answer that is not
    live / improve / drop, a Recipe the gate does not ask about or already
    answered, "improve it" without a note, or a live answer that cannot land."""
    from okuro.orchestrator import authority as A
    from okuro.orchestrator import gate_effects as GE

    ans = answer_of(gate, option_id)
    if ans is None:
        raise ValueError(f"Gate {gate.id} asks about each Recipe on its own — answer live, "
                         f"improve it or drop (not {option_id!r})")
    pin(task, gate)
    qs = [dict(e) for e in getattr(gate, "recipe_answers", None) or []]
    if not qs:
        raise ValueError(f"Gate {gate.id}: step {gate.subject_from_phase} has no tested "
                         "Recipe to ask about yet")
    if recipe_id:
        target = next((q for q in qs if q["recipe_id"] == str(recipe_id) and (
            recipe_version is None or int(q["version"]) == int(recipe_version))), None)
        if target is None:
            raise ValueError(f"Gate {gate.id} does not ask about {recipe_id}"
                             + (f" v{recipe_version}" if recipe_version is not None else ""))
    else:
        target = next((q for q in qs if not q.get("answer")), None)
        if target is None:
            raise ValueError(f"Gate {gate.id}: every Recipe already has your answer")
    if target.get("answer"):
        raise ValueError(f"{recipe_name(target['recipe_id'], target['version'])} already has "
                         f"your answer: {target['answer']}")
    note = str(note or "").strip()
    if ans == IMPROVE and not note and not _qualified(target):
        raise ValueError("\"improve it\" needs your note — say what should change, or "
                         "rate the comparisons")
    rid, ver = str(target["recipe_id"]), int(target["version"])
    if ans != LIVE and levers:
        raise ValueError(f"gate {gate.id}: levers are curated with the answer live, not {ans}")
    # The gate as it reads for THIS Recipe: pinned to it, so the decision
    # record, the keep check and the lever curation name exactly this version.
    one = replace(gate, subject_recipe_id=rid, subject_recipe_version=str(ver),
                  recipe_answers=[])
    option = _option(ans)
    curation = None
    before: list = []
    if ans == LIVE:
        # The later "live" wins: set_live retires the version that went live
        # before (owner 2026-11-02 pressed live on v2 after v1 and got a 409
        # with no way out — no answer can be changed, no other path lets v2 go
        # live). The earlier answer stays as it was given, marked replaced.
        before = [q for q in qs if q.get("answer") == LIVE and q["recipe_id"] == rid]
        GE.precheck_recipe_keep(one, option, task=task)
        curation = GE.prepare_curation(task, one, option, note, levers)
    now = utc_now_naive().isoformat()
    record = A.decision_record(task, phase_id, one, option, actor=actor, surface=surface)
    # The answer IS its effect (the version goes live now, a drop is final):
    # it does not stand in front of the steps behind the question, so a plan
    # change that replaces them never lapses it. Its subject is the Recipe.
    record.pop("parts", None)
    record["subject_hash"] = A.subject_hash(A._subject_of([], record.get("recipe"), None))
    record["answer"] = ans
    target.update(answer=ans, note=note, actor=actor, surface=surface, at=now)
    for q in qs:
        if q["id"] == target["id"]:
            q.update(target)
        elif any(q["id"] == b["id"] for b in before):
            q["replaced_by"] = target["id"]
    gate.recipe_answers = qs
    adr = {
        "gate_id": gate.id,
        "phase_id": phase_id,
        "prompt": question_prompt(gate, rid, ver, task),
        "options": [asdict(o) for o in answer_options(improve_mode(task, gate, tasks_dir))],
        "selected_option_id": ans,
        "selected_label": option.label,
        "selected_rationale": note,
        "resolved_at": now,
        "resolved_by": actor,
        "decision": record,
        "recipe_question": target["id"],
        "subject_recipe_id": rid,
        "subject_recipe_version": str(ver),
    }
    if curation:
        adr["levers_curation"] = curation
    resolved = all(q.get("answer") for q in qs)
    if resolved:
        adr.update(_close(task, phase_id, gate, qs, now, tasks_dir))
    task.adrs = list(task.adrs) + [adr]
    return {"adr": adr, "entry": target, "resolved": resolved, "curation": curation,
            "gate": one}


def answered_live(task) -> bool:
    """A Recipe of this task went live through a per-Recipe answer."""
    return any(a.get("recipe_question") and a.get("selected_option_id") == LIVE
               for a in getattr(task, "adrs", None) or [])


def _close(task, phase_id: int, gate, qs: list[dict], now: str, tasks_dir: Path) -> dict:
    """Every Recipe has its answer: the gate resolves. Returns what rides in
    the last answer's ADR (the gate-level effect)."""
    from okuro.orchestrator import gate_effects as GE
    from okuro.orchestrator.state import DecisionGateOption

    improve = [q for q in qs if q.get("answer") == IMPROVE]
    lives = [q for q in qs if q.get("answer") == LIVE]
    gate.status = "resolved"
    gate.resolved_at = now
    gate.selected_option_id = IMPROVE if improve else LIVE if lives else DROP
    gate.selected_rationale = "; ".join(
        f"{recipe_name(q['recipe_id'], q['version'])}: {q['answer']}" for q in qs)
    if improve:
        if round_of(task, phase_id, tasks_dir):
            sig = _queue_round(task, phase_id, gate, improve)
            return {"effect": IMPROVE, "signal": sig.id, "improve": [q["id"] for q in improve]}
        sig = _queue_improve(task, phase_id, gate, improve, tasks_dir)
        return {"effect": IMPROVE, "signal": sig.id, "improve": [q["id"] for q in improve]}
    if lives or answered_live(task):
        return {}
    # Nothing of this task goes live: the steps behind the question have
    # nothing to act on — the old "stop — nothing goes live".
    stop = DecisionGateOption(id=DROP, label="drop — nothing goes live", effect="stop")
    return GE.apply_effect(task, phase_id, gate, stop)


def after_answer(task_id: str, out: dict, tasks_dir: Path, *, db=None, ref: str = "") -> dict:
    """After the save: the Recipe side of one answer. A ``recipe_events`` row
    for every answer; ``live`` moves the live pointer (recipes.set_live, which
    verifies this answer through check_decision_ref with ``ref``, this gate's
    ``gate_identity.decision_ref``). Exceptions propagate to the caller, which
    logs them — the answer stands either way."""
    from okuro.ai_models import recipes as R

    gate = out["gate"]
    ref = ref or f"gate:{task_id}/{gate.id}"
    rid, ver = gate.subject_recipe_id, int(gate.subject_recipe_version)
    ans = out["entry"]["answer"]
    res: dict = {"decision_event": R.record_gate_decision(
        rid, ver, ref, effect=ans, tasks_dir=tasks_dir, db=db)}
    if ans == LIVE:
        res["live"] = R.set_live(rid, ver, ref, surface="orchestrator",
                                 actor="orchestrator-gate", db=db, tasks_dir=tasks_dir)
    return res


def decision_for(task, gate, *, recipe: Optional[tuple] = None, module_id: str = "",
                 live_only: bool = True) -> Optional[dict]:
    """The owner's per-Recipe decision record on ``gate`` that an effect may
    use: the newest answer about ``recipe`` = (id, version) — or about a
    Recipe of ``module_id`` — that is ``live`` (``live_only``). None = no such
    answer. Read by authority.check_gate_decision."""
    from okuro.orchestrator.gate_identity import adrs_of, phase_holding

    want = {"recipe_id": str(recipe[0]), "version": int(recipe[1])} if recipe else None
    held = phase_holding(task, gate)
    for adr in reversed(adrs_of(task, gate.id, held.id if held is not None else None)):
        if not adr.get("recipe_question"):
            continue
        d = adr.get("decision")
        if not isinstance(d, dict):
            continue
        if want is not None and d.get("recipe") != want:
            continue
        if module_id and str((d.get("recipe") or {}).get("recipe_id") or "").split(
                "/", 1)[0] != module_id:
            continue
        if live_only and adr.get("selected_option_id") != LIVE:
            continue
        return dict(d)
    return None


def has_answers(gate) -> bool:
    return any(isinstance(e, dict) and e.get("answer")
               for e in getattr(gate, "recipe_answers", None) or [])


# ── "improve it": a findings request the planner plans ──────────────────────
#
# Owner decisions D3 (21aa2c35, the planner plans every step) and 2623453a
# (2026-10-16): okuro writes no plan for the round. It files the owner's
# words, his ratings and the facts as a findings request; the phase review
# hands it to the planner (replan.decompose_replan), and replan's I6 refuses a
# plan that does not ask the go-live question again for the new version
# (:func:`not_asked_again`).

def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")


def _cut(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _subtask_of(task, ref: str):
    """The (task, subtask) a lineage ``<task id>/<subtask id>`` names."""
    tid, _, sid = str(ref or "").partition("/")
    if not sid:
        return None
    if tid == getattr(task, "id", None):
        return next((st for p in task.phases for st in p.subtasks if st.id == sid), None)
    return None


def made_by(task, recipe_id: str, version: int, *, db=None) -> str:
    """Who made this Recipe version, as its lineage names it: the parts of
    THIS task and their roles ("" when it names none). A fact — the planner
    picks who does the round."""
    from okuro.ai_models import recipes as R

    lin = (R.get(recipe_id, int(version), db=db) or {}).get("lineage") or {}
    out = []
    for key, words in (("task", "made by"), ("prompt_task", "its prompting by")):
        st = _subtask_of(task, lin.get(key))
        if st is not None:
            out.append(f"{words} part {st.id} ({st.role})")
    return ", ".join(out)


def verdict_lines(recipe_id: str, version: int, *, db=None, assets_db=None) -> list[str]:
    """The owner's ratings and comments in Made for this version, one line
    each; a count of the results left unrated. ``assets_db``: the store the
    run's results are in (:func:`run_store`)."""
    from okuro.ai_models import recipes as R

    rows = R.verdicts(recipe_id, int(version), db=db, assets_db=assets_db)
    out = []
    for r in rows:
        rating = r.get("rating")
        if rating is None and not r.get("comment"):
            continue
        word = {1: "+1 (good)", -1: "-1 (bad)"}.get(rating, "no rating")
        words = str(r.get("words") or "")[:120]
        out.append(f"- {r.get('quality') or 'run'} result {r.get('asset_id')}: {word}"
                   + (f", comment: \"{r['comment']}\"" if r.get("comment") else "")
                   + (f" — words: \"{words}\"" if words else ""))
    unrated = len(rows) - len(out)
    if not rows:
        out.append("- no result of this version is in Made")
    elif unrated:
        out.append(f"- {unrated} result(s) without a rating or comment")
    return out


def _args_path(tasks_dir: Path, task_id: str, raw: str) -> Optional[Path]:
    """A job's args file: the task's own copy first (``work/<name>``), then
    the path as written (relative paths are task-dir relative)."""
    if not raw:
        return None
    p = Path(str(raw))
    own = Path(tasks_dir) / task_id / "work" / p.name
    for cand in (own, p if p.is_absolute() else Path(tasks_dir) / task_id / p):
        if cand.is_file():
            return cand
    return None


def judged_items(task, gate, recipe_id: str, version: int, tasks_dir: Path) -> dict:
    """``{quality: [items]}`` — the test items the judged version ran in the
    gate's test step, read from each test batch's consumed args file."""
    pid = _basis_phase(gate)
    out: dict = {}
    for p in getattr(task, "phases", None) or []:
        if p.id != pid:
            continue
        for st in p.subtasks:
            run = getattr(st, "job_run", None) or {}
            if st.status != "done" or run.get("kind") != "test_batch":
                continue
            path = _args_path(tasks_dir, task.id, run.get("args_file")
                              or (getattr(st, "job", None) or {}).get("args_file") or "")
            try:
                items = json.loads(path.read_text(encoding="utf-8")).get("items") or [] \
                    if path else []
            except (OSError, ValueError, AttributeError):
                items = []
            for it in items:
                if str(it.get("recipe_id")) == recipe_id and it.get("version") == int(version):
                    q = str(it.get("quality") or (st.job or {}).get("label", "").split()[0]
                            or "quick")
                    out.setdefault(q, []).append(it)
    return out


def _run_files(recipe_id: str, version: int) -> tuple[str, str]:
    """Where the new version's Quick and Best test runs are written, task-dir
    relative (``job_step.in_task_dir`` makes a plan's paths absolute)."""
    slug = _slug(recipe_id)
    return (f"work/improve-{slug}-from-v{int(version)}-quick.json",
            f"work/improve-{slug}-from-v{int(version)}-best.json")


#: What the round must deliver before the question comes back (owner decision
#: 2623453a, 2026-10-16). Its first sentence is what the owner reads on the
#: plan change (replan.consequence).
_DELIVERABLES = (
    "Find the root cause of what the owner saw, fix it in the Recipe, prove it on the "
    "owner's case and on other inputs of the same class, then ask the go-live question "
    "again for the new version.",
    "",
    "The owner answered \"improve it\". Before that question comes back, the round delivers:",
    "1. Diagnosis — the owner's note names a symptom; find what in the Recipe produced it.",
    "2. Class — name the class of failure it belongs to (for example \"anatomy of a "
    "person not translated\", not \"the foot\").",
    "3. Research — research that class in the model's own sources (its paper, the "
    "makers' prompting guide, its text encoder, official examples) and in this task's "
    "research.",
    "4. Fix — fix it in the Recipe where the cause lies (its translator / prompting, its "
    "settings or its graph) as a new version — or say why it cannot be fixed in the "
    "Recipe.",
    "5. Proof — the new version on the owner's case AND on other inputs of the same "
    "class, with fixed seeds, in Quick and Best test batches (job steps) that read the "
    "test files below, so the owner judges them side by side (a contact sheet).",
    "Then the go-live question again, for the new version: a phase `decision_gate` with "
    "`invariant: make-live`, `subject_recipe_id: from_phase` and `subject_from_phase` = "
    "the new test step.",
    "Hand the parts that do this work the owner's words and the facts below as they are.",
)


def _facts(task, gate, q: dict, tasks_dir: Path) -> list[str]:
    """The facts about ONE Recipe the owner asked to improve: data, never a
    procedure (owner, 2026-10-15: "you've installed a model, you produced an
    image, this is the comment of the user")."""
    rid, ver = q["recipe_id"], int(q["version"])
    quick, best = _run_files(rid, ver)
    items = judged_items(task, gate, rid, ver, tasks_dir)
    who = made_by(task, rid, ver)
    lines = [
        f"The model {rid.split('/', 1)[-1]} is installed; okuro made results with its "
        f"Recipe {rid} v{ver} ({recipe_name(rid, ver)}). The owner judged them and says:",
        f"\"{q.get('note') or ''}\"",
        "Facts:",
        f"- the results the owner judged: `okuro recipes verdicts {rid} --version {ver}` "
        "(each one is a file in Made); the owner's ratings and comments:",
        *[f"  {line}" for line in verdict_lines(rid, ver, assets_db=run_store(task))],
        f"- the Recipe: `okuro recipes show {rid} --version {ver}`"
        + (f"; {who}" if who else "") + "; this task's reports: artifact_list",
        "- to try a change: a draft version via recipes_write, run with "
        "`okuro jobs start test_batch --args-json @<file>`",
        "- the runs the owner judged (seed, words) are in the files below; the new "
        "version's Quick and Best test batches read their runs from them — set "
        "\"version\" to the new version and add other inputs of the same class:",
    ]
    for path, qual in ((quick, "quick"), (best, "best")):
        its = items.get(qual) or items.get("quick") or []
        lines.append(f"  - `{path}`: {json.dumps({'items': its}, ensure_ascii=False)}")
    return lines


def improve_request(task, gate, entries: list[dict], tasks_dir: Path) -> dict:
    """The findings request "improve it" files: ``reason`` = the owner's
    words, ``findings`` = his ratings and comments in Made, ``instruction`` =
    what the round delivers + the facts of each Recipe."""
    from okuro.orchestrator.owner_questions import OWNER_WORDS_RULE

    reason = "; ".join(f"the owner on {recipe_name(q['recipe_id'], q['version'])}: "
                       f"\"{q.get('note') or ''}\"" for q in entries)
    findings = []
    adb = run_store(task)
    for q in entries:
        name = recipe_name(q["recipe_id"], q["version"])
        for line in verdict_lines(q["recipe_id"], int(q["version"]), assets_db=adb):
            text = line[2:] if line.startswith("- ") else line
            findings.append(_cut(f"{name}: {text}" if len(entries) > 1 else text, 200))
    instruction = [*_DELIVERABLES, "", OWNER_WORDS_RULE]
    for q in entries:
        instruction += ["", *_facts(task, gate, q, tasks_dir)]
        if _qualified(q):
            # the ratings of each comparison reach this round too, not only a
            # drawn workflow's (audit 2026-11-02: an improve answered with
            # ratings alone filed an empty note here)
            instruction += ["", "The owner rated each comparison of okuro's test — "
                                f"{recipe_name(q['recipe_id'], q['version'])}:", *qualify_lines(q)]
    if any(_qualified(q) for q in entries):
        instruction += ["", QUALIFY_INSTRUCTION]
    instruction += ["", "Never answer the owner's question yourself and never make "
                        "anything live."]
    return {"kind": "findings", "reason": _cut(reason, 300), "findings": findings[:5],
            "instruction": "\n".join(instruction)}


def _queue_improve(task, phase_id: int, gate, entries: list[dict], tasks_dir: Path):
    """File "improve it" as a findings request on the test step's boundary
    (the re-plan primitive) — no plan of its own. The phase review takes the
    owner's choice as its reason to re-plan and hands the request to the
    planner. IN PLACE on ``task``; the caller saves."""
    from okuro.orchestrator.state import Intervention, current_plan_rev

    now = utc_now_naive()
    req = improve_request(task, gate, entries, tasks_dir)
    sig = Intervention(
        id=f"int-{now.strftime('%Y%m%d-%H%M%S-%f')}", ts=now.isoformat(), kind="replan",
        text=req["reason"], before_phase_id=max((p.id for p in task.phases), default=0) + 1,
        source=f"gate:{gate.id}", base_rev=current_plan_rev(task),
        replan={"status": "pending", "phase_id": _basis_phase(gate) or phase_id,
                "from_subtask": "", "gate_id": gate.id, "owner_choice": IMPROVE,
                "request": req})
    task.interventions = list(task.interventions) + [sig]
    return sig


# ── "improve it" on a DRAWN workflow: its round again (owner D1(c)) ─────────

#: Subtask fields that are RUN STATE: an appended round's copy starts them
#: fresh. Every other field is the plan's and is carried (the drawn node's
#: options, its job spec, its node id), so a field added later is carried by
#: default; tests/orchestrator/test_a1_skeleton.py holds every field to a side.
ROUND_RUN_STATE = ("status", "superseded_by", "cli_used", "model_used", "output_summary",
                   "started_at", "completed_at", "duration", "retries", "error",
                   "review_findings", "open_findings", "recovery_attempts", "not_before",
                   "restart_requeues", "rereview", "decision_guidance", "review_state",
                   "job_run", "model_ran", "parked_on_job", "job_wait_done", "park_count",
                   "budget_run", "continued_from")


def round_words(entries: list[dict], rnd: int, *, assets_db=None) -> str:
    """What the next round's agent steps are handed: the owner's words and
    ratings, as they are (``assets_db``: :func:`run_store`)."""
    lines = [f"## The owner's verdict on round {rnd - 1}: improve", "",
             "The owner judged okuro's test and said, in the owner's own words:"]
    for q in entries:
        lines.append(f"- {recipe_name(q['recipe_id'], q['version'])}: \"{q.get('note') or ''}\"")
        lines += [f"  {line}" for line in verdict_lines(q["recipe_id"], int(q["version"]),
                                                        assets_db=assets_db)]
    rated = [q for q in entries if _qualified(q)]
    for q in rated:
        lines += ["", f"## The owner rated each comparison of okuro's test — "
                  f"{recipe_name(q['recipe_id'], q['version'])}", ""]
        lines += qualify_lines(q)
    lines += ["", QUALIFY_INSTRUCTION if rated else
              "The words name a symptom. Find its class, fix the Recipe at that level as a "
              "new version, and hand that version to okuro's test as before."]
    return "\n".join(lines)


def improve_mode(task, gate, tasks_dir=None) -> str:
    """The drawn workflow AUTHOR's ``improve`` on this question's node, from the
    revision the run runs: "append" = the round again; "" = the findings round."""
    from okuro.orchestrator.gate_identity import phase_holding
    from okuro.orchestrator.workflow_run import load_revision, pinned_rev

    held = phase_holding(task, gate) if getattr(task, "workflow_id", "") else None
    doc = load_revision(task, pinned_rev(task), tasks_dir) if held is not None else None
    data = {n.get("id"): n.get("data") or {} for n in (doc.graph.get("nodes") or [])} if doc else {}
    return next((str(data.get(st.node_id, {}).get("improve") or "") for st in held.subtasks
                 if st.node_id), "") if held is not None else ""


def round_of(task, phase_id: int, tasks_dir=None) -> list:
    """The round a DRAWN workflow's question on ``phase_id`` closes: from the
    last agent step before the question's test step up to the question's own
    step. ``[]`` unless its author declared ``improve: append``."""
    held = next((p for p in task.phases if p.id == phase_id), None)
    test = _basis_phase(held.decision_gate) if held and held.decision_gate else None
    agents = [p.id for p in task.phases if test is not None and p.id < test
              and any(not st.job for st in p.subtasks)]
    if not agents or improve_mode(task, held.decision_gate, tasks_dir) != "append":
        return []
    return [p for p in sorted(task.phases, key=lambda p: p.id) if max(agents) <= p.id <= phase_id]


def _queue_round(task, phase_id: int, gate, entries: list[dict]):
    """"improve" on a drawn workflow = the OWNER's follow-up, applied as
    recorded (plan_queue.apply_round), never planned. IN PLACE; caller saves."""
    from okuro.orchestrator.state import Intervention, current_plan_rev

    now = utc_now_naive()
    sig = Intervention(
        id=f"int-{now.strftime('%Y%m%d-%H%M%S-%f')}", ts=now.isoformat(), kind="continuation",
        text="; ".join(f"improve {recipe_name(q['recipe_id'], q['version'])}: "
                       f"\"{q.get('note') or ''}\"" for q in entries),
        before_phase_id=max((p.id for p in task.phases), default=0) + 1,
        source=f"gate:{gate.id}", base_rev=current_plan_rev(task),
        change={"status": "queued", "round": {"phase_id": phase_id, "gate_id": gate.id}})
    task.interventions = list(task.interventions) + [sig]
    return sig


def round_phases(task, entry, tasks_dir=None) -> list:
    """A queued round entry's phases: the round again, fresh run state, agent
    steps handed the owner's words, the question bound to the new test step."""
    import copy

    from okuro.orchestrator.state import Phase, Subtask

    phase_id = int(((entry.change or {}).get("round") or {}).get("phase_id") or 0)
    old = round_of(task, phase_id, tasks_dir)
    if not old:
        return []
    entries = [q for q in old[-1].decision_gate.recipe_answers if q.get("answer") == IMPROVE]
    base = max(p.id for p in task.phases)
    pmap = {p.id: base + i + 1 for i, p in enumerate(old)}
    smap = {st.id: f"{pmap[p.id]}.{st.id.split('.', 1)[-1]}" for p in old for st in p.subtasks}
    rnd = 1 + sum(1 for p in task.phases if p.decision_gate is not None
                  and applies(p.decision_gate))
    words = round_words(entries, rnd, assets_db=run_store(task))
    blank = Subtask(id="", role="", description="", risk="", complexity="", status="pending")
    new = []
    for p in old:
        subs = [replace(copy.deepcopy(st), id=smap[st.id], phase=pmap[p.id],
                        dependencies=[smap.get(d, d) for d in st.dependencies],
                        description=(st.description if st.job
                                     else f"{st.description.rstrip()}\n\n{words}"),
                        **{k: getattr(blank, k) for k in ROUND_RUN_STATE})
                for st in p.subtasks]
        g = p.decision_gate
        fresh = None if g is None else replace(
            copy.deepcopy(g), status="pending", selected_option_id="", selected_rationale="",
            resolved_at="", subject_artifact_id="", subject_sha256="", reask="",
            recipe_answers=[],
            subject_from_phase=str(pmap.get(_basis_phase(g)) or g.subject_from_phase))
        new.append(Phase(id=pmap[p.id], name=f"{p.name.split(' — round ')[0]} — round {rnd}",
                         subtasks=subs, serialize=p.serialize, kind=p.kind,
                         quote_verification=p.quote_verification, decision_gate=fresh))
    return new


# ── every Recipe change ends in okuro's test and the owner's verdict ─────────
# verdict-has-examples (2026-11-04). The onboarding instruction promises "the
# run ends with okuro's own test of the versions you hand over, then the
# owner's verdict". Only the drawn plan and an "improve" round kept it
# (MEASURED 2026-11-03): an owner's answer re-ran the asking part AFTER the
# verdict (redispatch_phase appends after the last step), a follow-up the
# planner planned ran a test nobody was asked about, and a test that made
# nothing put "Make this live?" to the owner with nothing to judge (every
# answer 409). One rule at both chokepoints, the round improve already uses
# (Onboard → Test → Verdict):
#   verdict_round(task, new_phases)  plan_queue.commit — agent work added to
#       an onboarding run is followed by the round; an unasked verdict before
#       it is replaced by the round's verdict (its successor).
#   route_back(task, gate)           the engine, before posing — a verdict
#       whose test made no result is never asked; the round runs instead.

#: Times one run goes back to its agent for a verdict with nothing to judge;
#: past it the question stays as it is (and says why it cannot be answered).
ROUTE_BACK_MAX = 2
#: Log event of one route back.
ROUTED_BACK = "verdict_routed_back"


def _agent_phase(p) -> bool:
    return bool(p.subtasks) and any(not st.job for st in p.subtasks)


def _drawn_round(task) -> Optional[tuple]:
    """``(chain, test, verdict)``: the drawn plan's phases up to its FIRST
    make-live question bound from a step whose parts are all okuro jobs, that
    test step and that question. None when the run has none (not an
    onboarding plan)."""
    by_id = {p.id: p for p in task.phases}
    for vp in sorted(task.phases, key=lambda p: p.id):
        if not applies(vp.decision_gate):
            continue
        tp = by_id.get(_basis_phase(vp.decision_gate))
        if tp is None or not tp.subtasks or not all(st.job for st in tp.subtasks):
            continue
        chain = [p for p in sorted(task.phases, key=lambda p: p.id) if p.id <= vp.id]
        if any(_agent_phase(p) for p in chain if p.id < tp.id):
            return chain, tp, vp
    return None


def verdict_template(task) -> Optional[tuple]:
    """``(onboard, test, verdict)`` of the drawn round: the agent step right
    before okuro's test, the test, the question."""
    drawn = _drawn_round(task)
    if drawn is None:
        return None
    chain, tp, vp = drawn
    return max((p for p in chain if p.id < tp.id and _agent_phase(p)), key=lambda p: p.id), tp, vp


def _latest(task, drawn_phase):
    """The newest phase running ``drawn_phase``'s nodes again (a round copy
    keeps its node ids — and the words handed to it, e.g. the owner's improve
    note), or the drawn phase itself."""
    nids = {st.node_id for st in drawn_phase.subtasks if st.node_id}
    if not nids:
        return drawn_phase
    runs = [p for p in task.phases if any(st.node_id in nids for st in p.subtasks)]
    return max(runs, key=lambda p: p.id) if runs else drawn_phase


def _same_work(a: str, b: str) -> bool:
    a, b = str(a or ""), str(b or "")
    return bool(a and b) and (a.startswith(b) or b.startswith(a))


def _rerun_index(chain, phase) -> Optional[int]:
    """Index in ``chain`` of the drawn agent step ``phase`` runs again (a
    redispatch copies role and description; a round appends words), or None."""
    mine = [(st.role, st.description) for st in phase.subtasks if not st.job]
    hits = [i for i, dp in enumerate(chain) for st in dp.subtasks if not st.job
            and any(r == st.role and _same_work(d, st.description) for r, d in mine)]
    return max(hits) if hits else None


def _posed_phase(task) -> Optional[int]:
    """The step whose question is put to the owner now (the parked payload),
    or None."""
    aw = getattr(task, "awaiting", None)
    if aw is None or getattr(aw, "kind", "") != "decision_gate":
        return None
    payload = getattr(aw, "payload", None) or {}
    try:
        return int(payload.get("phase_id"))
    except (TypeError, ValueError):
        from okuro.orchestrator.gate_identity import phase_of

        held = phase_of(task, str(payload.get("gate_id") or ""))
        return held.id if held is not None else None


def _replaced_verdicts(task, *, ignore_posed: Optional[int] = None) -> tuple[list[str], list[int]]:
    """What a newly added round replaces: ``(part ids, step ids whose question
    sits on a step with no parts)``. Every make-live question the owner has not touched (no
    answer, no rating, not the one put to him now) whose step has not started;
    its test step when that has not run either; then the agent step right
    before that test when it has not started — they would test and ask about
    work the new round redoes (it brings its own, so a waiting one would make
    the agent run twice). ``ignore_posed``: the step of a question okuro
    itself withdraws (route back) — replaced even while it is put to the owner."""
    from okuro.orchestrator.state import SUPERSEDEABLE_STATUSES

    def waiting(p) -> bool:
        return bool(p and p.subtasks) and all(st.status in SUPERSEDEABLE_STATUSES
                                              for st in p.subtasks)

    by_id = {p.id: p for p in task.phases}
    posed = _posed_phase(task)
    if posed is not None and posed == ignore_posed:
        posed = None
    parts: list[str] = []
    empty: list[int] = []
    for p in task.phases:
        g = p.decision_gate
        if not applies(g) or g.status != "pending" or p.id == posed:
            continue
        entries = [e for e in getattr(g, "recipe_answers", None) or [] if isinstance(e, dict)]
        if any(e.get("answer") or _qualified(e) for e in entries):
            continue
        if not p.subtasks:
            empty.append(p.id)
        elif waiting(p):
            parts += [st.id for st in p.subtasks]
        else:
            continue
        tp = by_id.get(_basis_phase(g))
        if not waiting(tp):
            continue
        parts += [st.id for st in tp.subtasks]
        before = [q for q in task.phases if q.id < tp.id and _agent_phase(q)]
        ap = max(before, key=lambda q: q.id) if before else None
        if waiting(ap):
            parts += [st.id for st in ap.subtasks]
    return list(dict.fromkeys(parts)), empty


#: The words a round's agent steps are handed start with this heading; a copy
#: of a copy replaces them instead of stacking them.
_WHY_HEAD = "## Why this step runs again"
_WHY_BLOCK = re.compile(r"\n\n## Why this step runs again\n\n.*?\(honest exit\)\.", re.S)


def verdict_round(task, new_phases: list, *, why: str = "") -> list:
    """The phases that must follow ``new_phases`` in an onboarding run so the
    owner judges what they make: the drawn path from after the step the new
    work runs again (Research again → its check, Onboard, Test, Verdict;
    Onboard again → Test, Verdict; any other agent work → Onboard, Test,
    Verdict), each from its newest copy so words an earlier round handed it
    stay, fresh. ``[]`` when the task is no onboarding run, the new work has
    no agent step, or it already asks the verdict after its last agent step.
    ``why``: words the copied agent steps are handed (default: the plan
    changed after the last test). Pure — nothing is written; what the round
    replaces is decided where it is committed (:func:`replace_waiting`)."""
    import copy

    from okuro.orchestrator.onboarding_binding import request_id_of
    from okuro.orchestrator.state import Phase, Subtask

    new_phases = list(new_phases or [])
    if not request_id_of(task):
        return []
    agents = [p for p in new_phases if _agent_phase(p)]
    if new_phases and not agents:
        return []
    last = max((p.id for p in agents), default=0)
    if any(p.id > last and applies(p.decision_gate) for p in new_phases):
        return []
    drawn = _drawn_round(task)
    if drawn is None:
        logger.warning("[%s] agent work added with no Test → Verdict to follow it: "
                       "the run has no okuro test to copy", getattr(task, "id", "?"))
        return []
    chain, test, verdict = drawn
    la = max(agents, key=lambda p: p.id) if agents else None
    k = _rerun_index(chain, la) if la is not None else None
    if k is None or chain[k].id >= test.id:
        onboard = max((p for p in chain if p.id < test.id and _agent_phase(p)),
                      key=lambda p: p.id)
        steps = [p for p in chain if p.id >= onboard.id]
        rerun = None
    else:
        steps = [p for p in chain if p.id > chain[k].id]
        rerun = chain[k]
    steps = [p for p in steps if p.subtasks or p is verdict]
    src = [_latest(task, p) for p in steps]
    base = max([p.id for p in task.phases] + [p.id for p in new_phases])
    pmap = {p.id: base + i + 1 for i, p in enumerate(src)}
    smap = {st.id: f"{pmap[p.id]}.{st.id.split('.', 1)[-1]}" for p in src for st in p.subtasks}
    after = [st.id for st in (max(new_phases, key=lambda p: p.id).subtasks if new_phases else [])]
    if rerun is not None and after:
        # the new work runs that step again: what waited for it waits for the new run
        for p in {id(rerun): rerun, id(_latest(task, rerun)): _latest(task, rerun)}.values():
            for st in p.subtasks:
                smap.setdefault(st.id, after[-1])
    rnd = 1 + sum(1 for p in task.phases if applies(p.decision_gate))
    if not why:
        names = ", ".join(f"{p.id} “{p.name}”" for p in new_phases)
        why = (f"The plan changed after okuro's last test (step(s) {names}). What they "
               "changed reaches the owner only through okuro's test.")
    words = (f"{_WHY_HEAD}\n\n{why}\n\nHand the Recipe version(s) the run has now to "
             "okuro's test exactly as the instruction above says (when nothing changed, "
             "hand over the version tested last). If this model cannot be run here, say "
             "so as an owner question with your options (honest exit).")
    blank = Subtask(id="", role="", description="", risk="", complexity="", status="pending")
    out = []
    for i, p in enumerate(src):
        subs = []
        for st in p.subtasks:
            deps = [smap.get(d, d) for d in st.dependencies]
            if i == 0:
                deps += [d for d in after if d not in deps]
            own = _WHY_BLOCK.sub("", str(st.description or "")).rstrip()
            subs.append(replace(copy.deepcopy(st), id=smap[st.id], phase=pmap[p.id],
                                dependencies=list(dict.fromkeys(deps)),
                                description=(st.description if st.job else f"{own}\n\n{words}"),
                                **{key: getattr(blank, key) for key in ROUND_RUN_STATE}))
        g = p.decision_gate
        fresh = None if g is None else replace(
            copy.deepcopy(g), status="pending", selected_option_id="", selected_rationale="",
            resolved_at="", subject_artifact_id="", subject_sha256="", reask="",
            recipe_answers=[],
            subject_from_phase=str(pmap.get(_latest(task, test).id) or g.subject_from_phase))
        out.append(Phase(id=pmap[p.id], name=f"{p.name.split(' — ')[0]} — round {rnd}",
                         subtasks=subs, serialize=p.serialize, kind=p.kind,
                         quote_verification=p.quote_verification, decision_gate=fresh,
                         supersedes=[]))
    return out


def replace_waiting(task, incoming: list, tasks_dir: Path, *,
                    ignore_posed: Optional[int] = None) -> list[str]:
    """A round the owner will be asked about is being added (``incoming`` holds
    its verdict): the rounds still waiting before it are replaced — their parts
    superseded, their questions retired, since ``incoming`` brings the
    successor (state.apply_supersedes). Returns the superseded part ids. No-op
    outside an onboarding run or when ``incoming`` asks no verdict."""
    from okuro.orchestrator.onboarding_binding import request_id_of
    from okuro.orchestrator.state import apply_supersedes

    asking = [p for p in incoming if applies(p.decision_gate)]
    if not asking or not request_id_of(task):
        return []
    from okuro.orchestrator.state import Phase

    parts, empty = _replaced_verdicts(task, ignore_posed=ignore_posed)
    holder = asking[-1]
    replaced: list[str] = []
    if parts:
        # a carrier with only these targets: the holder's own (a planner's)
        # supersedes were applied by its caller and are not applied twice
        carrier = Phase(id=holder.id, name=holder.name, subtasks=[], supersedes=parts,
                        decision_gate=holder.decision_gate)
        replaced = apply_supersedes(task, [carrier], tasks_dir)
        holder.supersedes = list(dict.fromkeys(list(holder.supersedes or []) + replaced))
    if empty:
        retire_gates(task, empty, f"replaced by the question of step {holder.id}", tasks_dir)
    return replaced


def retire_gates(task, phase_ids, why: str, tasks_dir: Path) -> list[str]:
    """Retire the pending, untouched questions of these steps under the task
    lock (a step with no parts, which apply_supersedes cannot empty). Mirrors
    the result onto ``task``. Returns the gate ids retired."""
    from okuro.clock import utc_now_naive as _now
    from okuro.orchestrator.state import (
        GATE_RETIRED, _locked_task_dir, append_log, load_task, save_plan,
    )

    ids = {int(x) for x in phase_ids}
    done: list[str] = []
    with _locked_task_dir(task.id, tasks_dir):
        fresh = load_task(task.id, tasks_dir)
        for p in fresh.phases:
            g = p.decision_gate
            if g is None or p.id not in ids or g.status != "pending":
                continue
            if any(isinstance(e, dict) and (e.get("answer") or _qualified(e))
                   for e in getattr(g, "recipe_answers", None) or []):
                continue
            g.status = GATE_RETIRED
            g.selected_rationale = f"no longer needed — {why}"
            g.resolved_at = _now().isoformat()
            done.append(g.id)
        if done:
            save_plan(fresh, tasks_dir)
    if done:
        for p in task.phases:
            m = next((q for q in fresh.phases if q.id == p.id), None)
            if m is not None and p.decision_gate is not None and m.decision_gate is not None:
                p.decision_gate = m.decision_gate
        append_log(task.id, {"type": "gates_retired", "gates": done, "why": why}, tasks_dir)
    return done


def _routed_back(task_id: str, tasks_dir: Path) -> int:
    path = Path(tasks_dir) / task_id / "log.jsonl"
    try:
        return sum(1 for line in path.read_text(encoding="utf-8").splitlines()
                   if f'"{ROUTED_BACK}"' in line)
    except OSError:
        return 0


def route_back(task, phase_id: int, gate, tasks_dir: Path) -> list:
    """A make-live question about to be posed whose test step made no result
    is never put to the owner (nothing to judge): a round runs instead —
    handed why — committed through the plan queue, which replaces this
    question with the round's. Returns the new phases, or ``[]`` (asked as it
    stands: it has results, is no onboarding run, the owner already answered
    or rated, or the run went back ROUTE_BACK_MAX times)."""
    from okuro.orchestrator.onboarding_binding import request_id_of
    from okuro.orchestrator.state import SUPERSEDEABLE_STATUSES, append_log

    if not applies(gate) or not request_id_of(task) or test_batches(task, gate):
        return []
    if any(isinstance(e, dict) and (e.get("answer") or _qualified(e))
           for e in getattr(gate, "recipe_answers", None) or []):
        return []
    if _routed_back(task.id, tasks_dir) >= ROUTE_BACK_MAX:
        return []
    tid = _basis_phase(gate)
    tp = next((p for p in task.phases if p.id == tid), None)
    errs = [str(st.error or "").strip() for st in (tp.subtasks if tp else []) if st.error]
    reason = errs[0] if errs else "the test step made no result"
    why = (f"okuro's test (step {tid}) has nothing for the owner to judge — {reason}. The "
           "owner's verdict is never asked without examples, so the run comes back to you.")
    # agent work already waiting after this question (a plan written before
    # this rule appended an owner's answer there) is the work the round follows
    later = [p for p in task.phases if p.id > phase_id and _agent_phase(p)
             and any(st.status in SUPERSEDEABLE_STATUSES for st in p.subtasks)]
    phases = verdict_round(task, later, why=why)
    if not phases:
        return []
    from okuro.orchestrator import plan_queue

    # this question is withdrawn by okuro, so it is replaced even while posed
    replaced = replace_waiting(task, phases, tasks_dir, ignore_posed=phase_id)
    plan_queue.commit(task, [], phases, tasks_dir, kind="follow_up", by="okuro",
                      why=f"okuro's test had nothing to judge — {_cut(reason, 160)}",
                      replaced=replaced)
    if gate.status == "pending":
        # it held no part the round could replace: retired by id, so the loop
        # never picks it again
        retire_gates(task, [phase_id], "okuro's test had nothing to judge", tasks_dir)
    append_log(task.id, {"type": ROUTED_BACK, "phase_id": phase_id, "gate_id": gate.id,
                         "test_phase": tid, "reason": _cut(reason, 300),
                         "new_phases": [p.id for p in phases]}, tasks_dir)
    return phases


def not_asked_again(task, new_gates) -> list:
    """The go-live questions answered "improve it" whose plan change is still
    to come, when no gate of ``new_gates`` (dataclasses or plan dicts) asks
    the question again about the NEW version: a make-live gate with a live
    option, ``subject_recipe_id: from_phase`` and ``subject_from_phase`` a
    step of the new plan (above every step the task has now — bound from the
    old test step it would ask about the version just judged). Read by
    replan's I6 (``retired_owner_decisions``): the planner is told up front,
    and a plan without the question is refused, planned or applied."""
    from okuro.orchestrator import authority as A
    from okuro.orchestrator.gate_effects import RECIPE_FROM_PHASE
    from okuro.orchestrator.gate_identity import phase_of
    from okuro.orchestrator.state import pending_replans

    waiting = {str((s.replan or {}).get("gate_id") or "") for s in pending_replans(task)
               if (s.replan or {}).get("owner_choice") == IMPROVE}
    asked = sorted((p for p in (phase_of(task, gid) for gid in waiting) if p is not None),
                   key=lambda p: p.id)
    gates = [p.decision_gate for p in asked]
    if not gates:
        return []
    last = max(p.id for p in task.phases)

    def _again(g) -> bool:
        try:
            src = int(str(A._f(g, "subject_from_phase") or "").strip())
        except ValueError:
            return False
        return (A._invariant_of(g) == A.MAKE_LIVE and A._sets_live(g)
                and str(A._f(g, "subject_recipe_id") or "").strip() == RECIPE_FROM_PHASE
                and src > last)

    if any(_again(g) for g in new_gates or [] if g):
        return []
    return gates


# ── views (read-only) ───────────────────────────────────────────────────────

def recipe_aid(task, gate, recipe_id: str, version: int, *, db=None) -> Optional[dict]:
    """The review aid of ONE Recipe version, over every batch its test step
    ran (Quick and Best side by side — gate_review_aid): its own section of
    a per-Recipe aid, or that aid narrowed to the Recipe's results. Its
    recommendation is the JUDGE's verdicts on exactly these results
    (:func:`judge_recommendation`), never a ranking from file checks."""
    from okuro.orchestrator.gate_effects import gate_review_aid

    aid = gate_review_aid(task, gate)
    if not aid:
        return None
    one = _narrow(aid, recipe_id, version)
    if one is None:
        return None
    checked = [str(a.get("name")) for a in (aid.get("auto") or one.get("auto") or [])
               if a.get("name")]
    one["recommendation"] = judge_recommendation(recipe_id, version, one, checked=checked,
                                                 db=db)
    return one


def _narrow(aid: dict, recipe_id: str, version: int) -> Optional[dict]:
    for grp in aid.get("groups") or []:
        if any(str(v.get("recipe_id")) == recipe_id for v in grp.get("variants") or []):
            return {**grp, "option_id": ""}
    vs = [v for v in aid.get("variants") or [] if str(v.get("recipe_id")) == recipe_id
          and int(v.get("version") or 0) == int(version)]
    if not vs:
        return None
    if len(vs) == len(aid.get("variants") or []):
        return {**aid, "option_id": ""}
    # This Recipe's versions become V1..Vn of its own view.
    knew = {int(v["k"]): n for n, v in enumerate(vs, 1)}
    cells = [{**c, "k": knew[int(c["k"])]} for c in aid.get("cells") or []
             if int(c.get("k") or 0) in knew]
    used = {int(c.get("input") or 0) for c in cells}
    return {
        **{k: aid[k] for k in ("aid_version", "kind", "kind_words") if k in aid},
        "variants": [{**v, "k": knew[int(v["k"])]} for v in vs],
        "cells": cells,
        "inputs": [i for i in aid.get("inputs") or [] if int(i.get("n") or 0) - 1 in used],
        "checks": [{**r, "values": {str(knew[int(k)]): v for k, v in (r.get("values") or {}).items()
                                    if str(k).isdigit() and int(k) in knew}}
                   for r in aid.get("checks") or []],
        # the stored counts are over every Recipe of the sheet: not this one's
        "auto": [],
        "images": aid.get("images") or [],
        # An aid from before Recipes were judged apart ranked them against
        # each other; that ranking is dropped, never shown on one Recipe.
        "recommendation": {"action": "none", "variant": None, "problem": "",
                           "reasons": ["Measured with the task's other Recipes in one sheet; "
                                       "it is not ranked against them."],
                           "headline": "one version of this Recipe — nothing to compare it "
                                       "with; judge it yourself"},
        "option_id": "",
        "narrowed": True,
    }


def _verdicts(recipe_id: str, version: int, assets: set, *, db=None) -> dict:
    """``{asset id: newest judged test run}`` of this version on ``assets``
    (``recipes_add_test_run`` rows with verdict keep / reject)."""
    from okuro.ai_models import recipes as R

    try:
        rows = R.test_runs(recipe_id, int(version), db=db)
    except Exception as exc:  # noqa: BLE001 — no store: no verdict is known
        logger.warning("judge's verdicts of %s v%s not read — %s", recipe_id, version, exc)
        return {}
    out: dict = {}
    for r in rows:                                        # oldest first: the newest wins
        if r.get("asset_id") in assets and r.get("verdict") in ("keep", "reject"):
            out[r["asset_id"]] = r
    return out


def judge_recommendation(recipe_id: str, version: int, aid: dict, *, checked=(),
                         db=None) -> dict:
    """What the go-live question says about ONE Recipe version's results:
    the judge's verdicts on exactly the results the aid shows (Quick and
    Best), or — when no judge recorded one — that only the automatic file
    checks ran. Never "keep": the owner answers (MEASURED task-20261016-092045:
    "keep variant 1" was shown on decode / not-blank alone while the judge
    had rejected 2 of 22 results)."""
    from okuro.media.review_aid.aid import auto_words
    from okuro.media.review_aid.kinds import FAMILY

    quality = {int(v["k"]): str(v.get("quality") or "") for v in aid.get("variants") or []}
    words_of = {int(i.get("n") or 0) - 1: str(i.get("words") or "")
                for i in aid.get("inputs") or []}
    shown = [(c["asset_id"], quality.get(int(c.get("k") or 0), ""))
             for c in aid.get("cells") or [] if c.get("asset_id")]
    q_of = dict(shown)
    input_of = {c["asset_id"]: int(c.get("input") or 0) for c in aid.get("cells") or []
                if c.get("asset_id")}
    runs = _verdicts(recipe_id, version, set(q_of), db=db)
    total = len(q_of)
    kept = [a for a in q_of if a in runs and runs[a]["verdict"] == "keep"]
    order = [a for a, _ in shown if a in runs]                # the order the owner sees
    rejected = [{"asset_id": a, "quality": q_of.get(a, ""), "input": input_of.get(a, 0) + 1,
                 "words": words_of.get(input_of.get(a, -1), ""),
                 "comment": str(runs[a].get("comment") or "")}
                for a in order if runs[a]["verdict"] == "reject"]
    unjudged = total - len(runs)

    def word(q: str) -> str:
        return q.capitalize() if q else "Result"

    reasons: list[str] = []
    if rejected:
        head = (f"The judge rejected {len(rejected)} of {total} results — look at them "
                "before you answer")
        for r in rejected[:4]:
            said = f" \"{_cut(r['words'], 60)}\"" if r["words"] else ""
            line = (f"{word(r['quality'])}, input {r['input']}{said}: rejected"
                    + (f" — {_cut(r['comment'], 160)}" if r["comment"] else ""))
            reasons.append(line if line.endswith((".", "…", "!", "?")) else line + ".")
        if len(rejected) > 4:
            reasons.append(f"{len(rejected) - 4} more rejected — every verdict is in the "
                           "test sheets.")
    elif runs and not unjudged:
        per = {}
        for a in kept:
            per[q_of.get(a, "")] = per.get(q_of.get(a, ""), 0) + 1
        split = ", ".join(f"{word(q)} {n}" for q, n in per.items() if q)
        head = f"The judge kept all {total} results" + (f" ({split})" if len(per) > 1 else "")
    elif runs:
        head = f"The judge kept {len(kept)} of {total} results; {unjudged} have no verdict"
    else:
        head = ("No judge looked at these results — only the automatic file checks ran; "
                "judge them yourself")
    if runs and unjudged:
        reasons.append(f"{unjudged} of {total} results have no judge verdict.")
    words = auto_words(list(checked), FAMILY.get(str(aid.get("kind") or "")))
    if words:
        reasons.append("Checked automatically on every result: " + ", ".join(words)
                       + " — file checks only.")
    times = [f"{word(str(v.get('quality') or ''))} {v['time_s']:g} s"
             for v in aid.get("variants") or [] if isinstance(v.get("time_s"), (int, float))]
    if times:
        reasons.append("Time per result (median): " + " · ".join(times) + ".")
    return {"action": "none", "variant": None,
            "problem": "judge_rejected" if rejected else "" if runs else "not_judged",
            "reasons": reasons[:6], "headline": head,
            "judge": {"total": total, "kept": len(kept), "rejected": rejected,
                      "unjudged": unjudged,
                      "by": sorted({str(r.get("created_by")) for r in runs.values()
                                    if r.get("created_by")})}}


def judged_results(recipe_id: str, version: int, *, db=None, assets_db=None) -> list[dict]:
    """Every result of this version in Made, with the owner's words and the
    words the model got side by side (owner decision C, 2026-10-15).
    ``model_words`` = the run's prompt step (``meta.run.prompt.sent``,
    okuro-produce P2), else — a run recorded before it — the text the
    submitted graph carried (``run.executed.prompt_sent``); "" when neither
    was recorded. ``same`` = the model got the words as written."""
    from okuro.ai_models import recipes as R

    out = []
    for r in R.verdicts(recipe_id, int(version), db=db, assets_db=assets_db):
        step = r.get("prompt") if isinstance(r.get("prompt"), dict) else {}
        words = str(step.get("words") or r.get("words") or "")
        sent = str((step.get("sent") if step else (r.get("executed") or {}).get("prompt_sent"))
                   or "")
        out.append({"asset_id": r.get("asset_id"), "url": r.get("url"),
                    "quality": r.get("quality") or "", "seed": r.get("seed"),
                    "format_label": r.get("format_label"),
                    "rating": r.get("rating"), "comment": r.get("comment") or "",
                    "your_words": words, "model_words": sent,
                    "translated": bool(step.get("translated")),
                    "same": bool(sent.strip()) and sent.strip() == words.strip()})
    return out


def test_sheets(task, gate) -> list[dict]:
    """The test sheets (owner documents) of the gate's test step."""
    pid = _basis_phase(gate)
    out = []
    for p in getattr(task, "phases", None) or []:
        if p.id != pid:
            continue
        for st in p.subtasks:
            run = getattr(st, "job_run", None) or {}
            if st.status == "done" and run.get("kind") == "test_batch" and run.get("summary_id"):
                out.append({"artifact_id": str(run["summary_id"]), "part_id": st.id,
                            "label": str((st.job or {}).get("label") or "test")})
    return out


def answers_view(task, gate) -> list[dict]:
    return [{"id": q["id"], "recipe_id": q["recipe_id"], "version": int(q["version"]),
             "name": recipe_name(q["recipe_id"], q["version"]),
             "answer": str(q.get("answer") or ""), "note": str(q.get("note") or ""),
             "actor": str(q.get("actor") or ""), "surface": str(q.get("surface") or ""),
             "at": str(q.get("at") or "")}
            for q in questions(task, gate)]


#: Marks a parked payload whose question is asked per Recipe: its prompt,
#: options and ``recipe_question`` are the Recipe asked NOW (golive), not
#: the plan's own words.
OVERLAY = "per-recipe"


def awaiting_fields(task, gate) -> dict:
    """What the STORED awaiting payload of a per-Recipe question says — the
    same question the owner's page asks (MEASURED 2026-10-17: the payload
    held the plan's live / stop with "live" recommended while the owner was
    asked live / improve it / drop about one Recipe). {} for any other gate
    or when no Recipe is open. Never raises."""
    try:
        if not applies(gate):
            return {}
        cur = current(task, gate)
        if cur is None:
            return {}
        rid, ver = str(cur["recipe_id"]), int(cur["version"])
        qs = questions(task, gate)
        return {
            "overlay": OVERLAY,
            "prompt": question_prompt(gate, rid, ver, task),
            "options": [{"id": o.id, "label": o.label, "description": o.description,
                         "pros": "", "cons": "", "recommended": False,
                         "needs_note": o.id == IMPROVE}
                        for o in answer_options(improve_mode(task, gate))],
            "recipe_question": {"id": cur["id"], "recipe_id": rid, "version": ver,
                                "name": recipe_name(rid, ver),
                                "n": [q["id"] for q in qs].index(cur["id"]) + 1,
                                "of": len(qs)},
        }
    except Exception as exc:  # noqa: BLE001 — the plan's payload stays
        logger.warning("gate %s: per-Recipe payload not built — %s", getattr(gate, "id", "?"), exc)
        return {}


def refresh_awaiting(task, gate) -> bool:
    """After one Recipe's answer the question goes on with the next: the
    parked payload (and its card) is rewritten to ask about it. IN PLACE on
    ``task``; the caller saves. False when the task is not parked on this
    gate or nothing is left to ask."""
    from okuro.orchestrator.gate_identity import phase_holding, phase_of

    aw = getattr(task, "awaiting", None)
    if aw is None or aw.kind != "decision_gate":
        return False
    parked, held = phase_of(task, str((aw.payload or {}).get("gate_id") or "")), \
        phase_holding(task, gate)
    if parked is None or held is None or parked.id != held.id:
        return False
    fields = awaiting_fields(task, gate)
    if not fields:
        return False
    from dataclasses import replace as _replace

    from okuro.orchestrator.gate_messages import humanize_gate

    payload = {**(aw.payload or {}), **fields}
    message = aw.message
    try:
        gm = humanize_gate("decision_gate", "", {
            "phase_id": payload.get("phase_id"), "prompt": fields["prompt"],
            "raw_reason": f"gate {gate.id}",
            "subject_artifact_id": payload.get("subject_artifact_id") or "",
            "subject_title": payload.get("subject_title") or "",
            "basis_moved": bool(payload.get("basis_moved")),
            "basis_refusal": payload.get("basis_refusal") or ""})
        payload["presentation"] = gm.to_presentation()
        message = gm.to_message()
    except Exception as exc:  # noqa: BLE001 — the fields still say it
        logger.warning("gate %s: card not re-worded — %s", gate.id, exc)
    task.awaiting = _replace(aw, payload=payload, message=message)
    return True


def gate_view(task, gate) -> dict:
    """What the gate list shows for a per-Recipe question instead of the
    plan's own words: the CURRENT Recipe's question (one at a time), the
    three answers, that Recipe's subject, review aid, levers and test sheets,
    and every Recipe's answer so far. Read-only, never raises."""
    from okuro.orchestrator.gate_effects import gate_levers_view

    try:
        answers = answers_view(task, gate)
        cur = next((a for a in answers if not a["answer"]), None)
        out: dict = {
            "options": [{"id": o.id, "label": o.label, "description": o.description,
                         "pros": "", "cons": "", "risk": "", "recommended": False,
                         "effect": "", "sets_recipe_live": o.sets_recipe_live, "amount": "",
                         "needs_note": o.id == IMPROVE}
                        for o in answer_options(improve_mode(task, gate))],
            "skippable": False,
            "recipe_answers": answers,
            "recipe_question": None,
        }
        if cur is None or gate.status != "pending":
            return out
        rid, ver = cur["recipe_id"], cur["version"]
        one = replace(gate, subject_recipe_id=rid, subject_recipe_version=str(ver),
                      recipe_answers=[])
        # what okuro's test made is read where it is, for THIS viewer: a run
        # whose results are inside an isolation shows them only to a request
        # served inside it (the broadcast projection carries none of them)
        adb, locked = results_store(task)
        out.update({
            "prompt": question_prompt(gate, rid, ver, task),
            "subject_recipe": {"variants": [{"recipe_id": rid, "version": ver}],
                               "source": "question"},
            "review_aid": None if locked else recipe_aid(task, gate, rid, ver),
            "levers": gate_levers_view(task, one),
            "recipe_question": {
                "id": cur["id"], "recipe_id": rid, "version": ver, "name": cur["name"],
                "n": answers.index(cur) + 1, "of": len(answers),
                "test_sheets": [] if locked else test_sheets(task, gate),
                "results": [] if locked else judged_results(rid, ver, assets_db=adb),
                **({"locked": locked} if locked else {})},
        })
        return out
    except Exception as exc:  # noqa: BLE001 — display only
        logger.warning("gate %s: per-Recipe view not built — %s", getattr(gate, "id", "?"), exc)
        return {}


# ── the owner's rating of each comparison (owner, 2026-10-25) ───────────────
#
# "I need to be able to give input for every pair, straight underneath the
# comparison … when the full qualification is done, this goes back to the
# workflow with the instruction to not hack the details so that they work,
# but to take the inputs and fix the configuration classes."
# One comparison = one test input (its picture and every other file it
# brought — a mask, a sound — and its words) with EVERY result okuro's test
# made of it (each quality, each seed). Its rating and comment are stored on
# the Recipe question they judge (``recipe_answers[i]["qualify"]``), keyed by
# the input, with the words and result ids as the owner saw them.

#: The owner's rating of one comparison.
QUALIFY_RATINGS = ("good", "wrong", "unusable")
QUALIFY_WORDS = {"good": "good", "wrong": "wrong", "unusable": "unusable"}
#: What a round the owner qualified is told to do with the ratings.
QUALIFY_INSTRUCTION = (
    "Do not tune the Recipe until these pictures pass — they are a sample, not the target. "
    "Each rating and comment names a symptom. For each, name its class: the translator's "
    "prompt is not precise enough for the model, the model needs other wording or settings "
    "that okuro's translator should produce, or the model cannot do it. Fix the Recipe's "
    "configuration for that class (the translator's instructions, the Recipe's settings) as "
    "a new version; a class the model cannot do goes into the Recipe's known weaknesses and "
    "the translator's notice, never into a special case for one input. Say in your report "
    "which class each comment fell into and what changed for it. Hand the new version to "
    "okuro's test as before.")
_QUALITY_ORDER = {"quick": 0, "best": 1}


def test_batches(task, gate) -> list[str]:
    """The compare batches okuro's test step made (each done test_batch part
    of the gate's test step; its result file names the batch)."""
    pid = _basis_phase(gate)
    out = []
    for p in getattr(task, "phases", None) or []:
        if p.id != pid:
            continue
        for st in p.subtasks:
            run = getattr(st, "job_run", None) or {}
            if st.status != "done" or run.get("kind") != "test_batch" or not run.get("result_path"):
                continue
            try:
                batch = json.loads(Path(run["result_path"]).read_text(encoding="utf-8")).get("batch")
            except (OSError, ValueError):
                batch = None
            if batch:
                out.append(str(batch))
    return out


def _file_ports_of(recipe_id: str, version: int, db=None) -> list[str]:
    from okuro.ai_models import recipes as R

    rec = R.get(recipe_id, int(version), db=db) or {}
    try:
        return list(R.file_ports(R.get_module(str(rec.get("module") or ""), db=db) or {}))
    except R.RecipeError:
        return []


def _input_key(files: list[tuple[str, str]], words: str) -> str:
    import hashlib

    raw = json.dumps({"files": files, "words": words}, sort_keys=True)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def _asset_kind(asset_id: str, db=None) -> str:
    """The media kind of an input file (image, video, audio, 3d …), "" when unknown."""
    from okuro.assets import store

    try:
        row = store.get_asset(str(asset_id), db=db)
    except Exception:  # noqa: BLE001 — an unknown kind shows as a picture, as before
        row = None
    return str((row or {}).get("kind") or "")


#: What the feed says instead of a Try's results while they cannot be shown.
LOCKED = ("This Try was made in {name}: its test results are kept there. Unlock {name} to "
          "see and rate them.")


def results_store(task) -> tuple:
    """``(assets db or None, locked sentence or "")`` — where this run's test
    results are read. A normal run: (None, "") = okuro.db. A run whose Try was
    made inside an isolation (isolated-try-deck, 2026-11-02): that isolation's
    store — only while THIS request is served inside it (its own scope, or an
    unlocked session of it on another path: isolation.denied); otherwise
    (None, LOCKED) and nothing is read, shown or copied. A request that
    cannot be read counts as locked."""
    from okuro.orchestrator.job_step import request_isolation

    try:
        name = request_isolation(task)
    except Exception as exc:  # noqa: BLE001 — cannot tell: nothing is shown
        logger.warning("results store of %s not read — %s", getattr(task, "id", "?"), exc)
        return None, LOCKED.format(name="its isolation")
    if not name:
        return None, ""
    from okuro import extensions
    from okuro.extensions import isolation as ISO

    here = ISO.current()
    inside = (here is not None and here.name == name) or ISO.denied() == name
    iso = extensions.isolation_named(name) if inside else None
    if iso is None:
        return None, LOCKED.format(name=name)
    return iso.db(), ""


def run_store(task):
    """The store holding this run's test results, for what the run hands its
    OWN next round (the owner's ratings and comments in Made): None (okuro.db)
    for a normal run, else its isolation's store, whoever is looking — never
    for display (that is :func:`results_store`, per viewer). Unreadable, or an
    isolation not installed here: None, and nothing of it is read."""
    try:
        name = run_isolation(task)
        if not name or name == "?":
            return None
        from okuro import extensions

        iso = extensions.isolation_named(name)
        return iso.db() if iso is not None else None
    except Exception as exc:  # noqa: BLE001 — the round still gets the owner's words
        logger.warning("run store of %s not opened — %s", getattr(task, "id", "?"), exc)
        return None


def run_isolation(task) -> str:
    """The isolation a run's Try was made inside, or "" — a fact of the RUN,
    not of who looks: what a broadcast may carry. Unreadable = "?" (treated
    as isolated: nothing of its results rides along)."""
    from okuro.orchestrator.job_step import request_isolation

    try:
        return request_isolation(task)
    except Exception as exc:  # noqa: BLE001 — cannot tell: treat as isolated
        logger.warning("run isolation of %s not read — %s", getattr(task, "id", "?"), exc)
        return "?"


def deck(task, gate, recipe_id: str, version: int, *, db=None) -> dict:
    """The rating deck of one Recipe question for THIS request:
    ``{comparisons, qualify, ratings}``, or ``{locked}`` when the run's results
    are inside an isolation this request is not served in, or {} when the
    test made no result (golive.results_store decides per request — never
    call it from a broadcast)."""
    comps = comparisons(task, gate, recipe_id, version, db=db)
    if not comps:
        _, locked = results_store(task)
        return {"locked": locked} if locked else {}
    entry = next((q for q in questions(task, gate) if q["recipe_id"] == str(recipe_id)
                  and int(q["version"]) == int(version)), {})
    done = {k: {"rating": v.get("rating") or "", "comment": v.get("comment") or ""}
            for k, v in (entry.get("qualify") or {}).items()}
    return {"comparisons": comps, "qualify": done, "ratings": list(QUALIFY_RATINGS)}


def comparisons(task, gate, recipe_id: str, version: int, *, db=None) -> list[dict]:
    """One comparison per test input of okuro's test of this version: the
    input's files (every file port of the Module — a mask is part of the
    input), its words, and every result of it (quality, then seed). ``key``
    names the input across reads. [] when the test made no result. Every
    input and result carries its media ``kind`` (owner 2026-10-27: the
    verdict screen must play sound, not only show pictures and clips)."""
    from okuro.ai_models import recipes as R

    adb, locked = results_store(task)
    if locked:
        return []
    rows = []
    for batch in test_batches(task, gate):
        rows += R.verdicts(recipe_id, int(version), batch=batch, db=db, assets_db=adb)
    if not rows:
        return []
    ports = _file_ports_of(recipe_id, version, db=db) or ["image"]
    groups: dict[str, dict] = {}
    kinds: dict[str, str] = {}
    for r in rows:
        settings = r.get("settings") or {}
        files = [(p, str(settings[p])) for p in ports if settings.get(p)]
        words = str(r.get("words") or "")
        key = _input_key(files, words)
        g = groups.setdefault(key, {
            "key": key, "words": words,
            "inputs": [{"port": p, "asset_id": a, "url": f"/api/assets/media/{a}/file",
                        "kind": kinds.setdefault(a, (adb is not None and _asset_kind(a, db=adb))
                                                 or _asset_kind(a, db=db))}
                       for p, a in files],
            "results": []})
        step = r.get("prompt") if isinstance(r.get("prompt"), dict) else {}
        sent = str(step.get("sent") or (r.get("executed") or {}).get("prompt_sent") or "")
        g["results"].append({"asset_id": r["asset_id"], "url": r["url"],
                             "kind": str(r.get("kind") or ""),
                             "quality": r.get("quality") or "", "seed": r.get("seed"),
                             # what the run was asked for in words ("9 seconds · 3 hops"),
                             # None = the Recipe's own default (media/run_format)
                             "format_label": r.get("format_label"),
                             "model_words": sent, "same": bool(sent.strip())
                             and sent.strip() == words.strip()})
    out = []
    for n, g in enumerate(groups.values(), 1):
        g["results"].sort(key=lambda x: (_QUALITY_ORDER.get(x["quality"], 9), _seed_key(x)))
        out.append({**g, "n": n})
    return out


def _seed_key(result: dict) -> tuple:
    try:
        return (0, int(result.get("seed")))
    except (TypeError, ValueError):
        return (1, str(result.get("seed") or ""))


def _qualified(entry: dict) -> bool:
    """The owner rated or commented at least one comparison of this Recipe."""
    return any(v.get("rating") or v.get("comment")
               for v in ((entry or {}).get("qualify") or {}).values())


def qualify(task, gate, *, recipe_id: str, version: int, key: str, rating: str = "",
            comment: str = "", actor: str = "", db=None) -> dict:
    """Record the owner's rating and comment of ONE comparison IN PLACE (the
    caller holds the task lock and saves the plan). An empty rating and
    comment clears it. Returns the Recipe question's whole ``qualify`` map.
    ValueError: a rating okuro does not know, a Recipe the question does not
    ask about or already answered, a key that is no comparison of its test."""
    rating = str(rating or "").strip().lower()
    if rating and rating not in QUALIFY_RATINGS:
        raise ValueError(f"a comparison is rated {', '.join(QUALIFY_RATINGS)} — not {rating!r}")
    pin(task, gate)
    qs = [dict(e) for e in getattr(gate, "recipe_answers", None) or []]
    target = next((q for q in qs if q["recipe_id"] == str(recipe_id)
                   and int(q["version"]) == int(version)), None)
    if target is None:
        raise ValueError(f"Gate {gate.id} does not ask about {recipe_id} v{version}")
    if target.get("answer"):
        raise ValueError(f"{recipe_name(recipe_id, version)} already has your answer: "
                         f"{target['answer']}")
    comp = next((c for c in comparisons(task, gate, recipe_id, version, db=db)
                 if c["key"] == key), None)
    if comp is None:
        raise ValueError(f"no comparison {key!r} in okuro's test of {recipe_id} v{version}")
    done = dict(target.get("qualify") or {})
    comment = str(comment or "").strip()[:2000]
    if not rating and not comment:
        done.pop(key, None)
    else:
        done[key] = {"n": comp["n"], "words": comp["words"][:300], "rating": rating,
                     "comment": comment, "actor": actor, "at": utc_now_naive().isoformat(),
                     "results": [f"{x['quality']} seed {x['seed']}: {x['asset_id']}"
                                 for x in comp["results"]]}
    target["qualify"] = done
    gate.recipe_answers = [target if q["id"] == target["id"] else q for q in qs]
    return done


def record_qualify(task_id: str, gate_id: str, tasks_dir: Path, **kw) -> dict:
    """:func:`qualify` under the task lock, saved — the route's body."""
    from okuro.orchestrator.gate_identity import phase_of
    from okuro.orchestrator.state import _locked_task_dir, load_task, save_plan

    with _locked_task_dir(task_id, tasks_dir):
        task = load_task(task_id, tasks_dir)
        phase = phase_of(task, gate_id)
        gate = getattr(phase, "decision_gate", None) if phase is not None else None
        if gate is None or not applies(gate):
            raise ValueError(f"Gate {gate_id} asks about no Recipe")
        if getattr(gate, "status", "") != "pending":
            raise ValueError(f"Gate {gate_id} is already answered")
        done = qualify(task, gate, **kw)
        save_plan(task, tasks_dir)
    return done


def qualify_lines(entry: dict) -> list[str]:
    """The owner's ratings of one Recipe question, one line per comparison,
    in the order okuro's test showed them."""
    rows = sorted(((entry or {}).get("qualify") or {}).values(), key=lambda v: v.get("n") or 0)
    out = []
    for v in rows:
        if not (v.get("rating") or v.get("comment")):
            continue
        line = (f"- comparison {v.get('n')}: \"{v.get('words') or ''}\" — "
                f"{QUALIFY_WORDS.get(v.get('rating'), 'no rating')}")
        if v.get("comment"):
            line += f"; the owner: \"{v['comment']}\""
        out.append(line)
        if v.get("results"):
            out.append(f"  results: {'; '.join(v['results'])}")
    return out

