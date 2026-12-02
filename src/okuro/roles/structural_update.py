# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The fleet update pipeline — a PLAN ARTIFACT becomes a diff, a
#   generated migration for the roles a migration carries, in-store writes for
#   the rest, and a verification measured against a baseline the caller never
#   supplied.
# index:
#   PLAN_FENCE / def load_plan / def _write_artifact
#   def plan      (compute -> baseline -> plan artifact)
#   def dry_run
#   def implement (recompute split -> emit -> write -> receipt)
#   def verify
#   def restore
# AGENT_HEADER_END -->
"""What happens after somebody says yes — with no state machine of its own.

THE PLAN ARTIFACT IS THE UNIT OF WORK. Every function here is entered with a
plan artifact id (``restore`` with an implement receipt id), reads the payload
out of it, and returns a dict. There is no row, no state column and no
transition: S5 deleted ``roles/actions.py``, the hand-rolled second
orchestrator this module used to be the back half of. Ordering, approval and
review are the real orchestrator's job — a flow with a decision gate — and
this module is the part of the work that is genuinely code.

**The payload travels inside the artifact.** ``artifacts`` stores markdown and
nothing structured, so ``plan`` appends one fenced ``json`` block under a
stable heading and ``load_plan`` reads it back. The document a person reads and
the object the pipeline computes from are therefore the same row, which is the
property the old ``plan_json`` column was there for and the reason a second
store for it is not wanted.

Every step still refuses what it refused before:

=============  =========================================================
step           what it refuses to do
=============  =========================================================
``plan``       compute a change without recording the reading it will
               later be judged against — the baseline is taken HERE,
               before any write, and stored in the plan artifact
``dry_run``    summarise. Explicit ids grouped by carrier, five FULL
               before/after bodies, budgets, gate audit and a guard
               scan per body. A count is not a diff.
``implement``  trust a carrier split computed on another host. It is
               recomputed here and a disagreement is a refusal.
``verify``     compare against a number the caller chose, or across a
               rubric that moved, or while the migration half is still
               an unapplied file.
``restore``    guess which snapshot. It is named by the receipt, or by
               the caller, and never inferred.
=============  =========================================================

THE SPLIT, AND WHY IT IS COMPUTED TWICE FROM THE SAME TWO FACTS.

The owner ruled Q2: the fleet update splits by origin. A role some migration
already carries keeps being carried by a migration, so its repaired body ships
as SQL in the repo and a fresh install gets it. A role that exists only in this
store is written in this store.

But origin may not be READ: E3 ruled the column out and migration 162 dropped
it, so anything that outlives one migration has to compute the answer —
there is no column left to fall back on. ``repair_plan.carrier_for``
does, from two facts — membership in the role-id set the migration files
INSERT, and whether the CONTENT guard finds a private token in this particular
body. Both have to allow it. A role whose text names a real customer is
written in the database however it got there, because the migration file is
read by the release-by-export pipeline and the ruling on names is not a
preference.

WHAT THIS MODULE DOES NOT DO. It does not approve, and it no longer snapshots.
Approval is a decision gate in the flow that calls this. The way back is S4's
per-table store snapshot, taken by the orchestrator around a subtask that
declares ``mutates_store``; ``implement`` records the path it was given in its
receipt so ``restore`` can be pointed at it, and refuses nothing on its
absence because taking one is not this function's job any more.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from okuro.roles.repair_plan import (
    CARRIER_DATABASE,
    CARRIER_MIGRATION,
    Plan,
    PlanRefused,
    carrier_for,
    guard_hits,
    guard_is_armed,
    migration_carried_ids,
    plan_for_roles,
)

logger = logging.getLogger("okuro.roles.structural_update")


class UpdateRefused(RuntimeError):
    """A pipeline gate said no. Nothing was written.

    A plain exception family now. It used to subclass ``ActionRefused`` so the
    MCP verb's ``{"refused": …}`` shape and the API's 409 caught both with one
    clause; S5 removed both surfaces along with the engine behind them, and a
    base class whose only subclass is this one is a dependency without a
    reader.
    """


#: How many full before/after bodies the dry-run diff carries. The owner's
#: number. Five is enough to see what the change looks like in practice and
#: few enough that the artifact stays readable; the remaining roles are listed
#: by id with their character deltas, never rolled into an average.
DIFF_SAMPLES = 5

#: The heading the machine-readable payload sits under, in both the plan
#: artifact and the implement receipt. A HEADING and not a bare fence: the
#: artifact is read by people too, and an unlabelled wall of JSON at the foot
#: of a document reads as debris rather than as the thing the next step runs
#: on.
PAYLOAD_HEADING = "## Machine payload"

_PAYLOAD_RE = re.compile(
    re.escape(PAYLOAD_HEADING) + r"\s*\n+```json\n(.*?)\n```",
    re.DOTALL,
)


def _payload_block(payload: dict) -> str:
    """The payload, fenced, under its heading. Appended to an artifact body."""
    return (
        f"{PAYLOAD_HEADING}\n\n"
        "```json\n"
        + json.dumps(payload, indent=2, default=str)
        + "\n```\n"
    )


def load_payload(artifact_id: str, *, what: str = "payload") -> dict:
    """Read an artifact and parse the fenced payload out of its body.

    Refuses on a missing artifact and on an artifact that carries no payload,
    and says which of the two it was. "Nothing happened" with no reason is the
    failure this pipeline exists to not produce.
    """
    from okuro.sense.artifacts import artifact_get

    got = artifact_get(str(artifact_id))
    if not got:
        raise UpdateRefused(
            f"no artifact {artifact_id!r}, so there is no {what} to run on"
        )
    match = _PAYLOAD_RE.search(got.get("body") or "")
    if not match:
        raise UpdateRefused(
            f"artifact {artifact_id!r} ({got.get('kind')}: {got.get('title')}) "
            f"carries no '{PAYLOAD_HEADING}' block, so it is not a {what} this "
            f"pipeline wrote. Every step reads the computation, never a prose "
            f"summary of it."
        )
    try:
        return json.loads(match.group(1))
    except ValueError as exc:
        raise UpdateRefused(
            f"the {what} block in artifact {artifact_id!r} is not valid JSON: "
            f"{exc}"
        ) from exc


def load_plan(plan_artifact_id: str) -> dict:
    """The plan payload, checked for the keys every later step reads."""
    payload = load_payload(plan_artifact_id, what="plan")
    for key in ("roles", "summary", "affected_role_ids", "rubric_version"):
        if key not in payload:
            raise UpdateRefused(
                f"the plan in artifact {plan_artifact_id!r} is missing {key!r}. "
                f"It was not written by this module's plan(), and the steps "
                f"after it read that key rather than recomputing it."
            )
    if not payload["affected_role_ids"]:
        raise UpdateRefused(
            "this plan names no affected roles. 'Some roles need this' is not "
            "a change that can be diffed, written or reversed — the explicit "
            "list is what the payload exists to carry."
        )
    return payload


def _write_artifact(**kwargs) -> str:
    from okuro.sense.artifacts import artifact_write

    got = artifact_write(project="okuro", **kwargs)
    if isinstance(got, str) and got.startswith("REJECTED"):
        raise UpdateRefused(got)
    return got


# ── small helpers ────────────────────────────────────────────────────

def _now_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def _short(action_id: str) -> str:
    """The action id, short enough for a filename and still unique in practice."""
    return str(action_id).replace("-", "")[:8]

def _role_rows(db, role_ids: list[str]) -> dict[str, dict]:
    marks = ", ".join("?" for _ in role_ids)
    rows = db.fetchall(
        f"SELECT role_id, domain, tier, maintenance_schedule, prompt, "
        f"lean_prompt, micro_prompt FROM roles WHERE role_id IN ({marks})",
        tuple(role_ids),
    )
    return {dict(r)["role_id"]: dict(r) for r in rows}


def _fit_snapshot(db, role_ids: list[str]) -> list[dict]:
    """One whole ``compute_fit`` result per role, each carrying its rubric.

    The WHOLE result rather than the structure score alone, because A5's
    refusal is stated over the snapshot's own ``rubric_version`` and a
    snapshot reduced to a number cannot be refused for being incomparable — it
    would just compare.
    """
    from okuro.roles.fit import compute_fit

    rows = _role_rows(db, role_ids)
    marks = ", ".join("?" for _ in role_ids)
    knowledge: dict[str, list[dict]] = {rid: [] for rid in role_ids}
    for k in db.fetchall(
        f"SELECT role_id, content, source_url, created_at, confidence "
        f"FROM role_knowledge WHERE role_id IN ({marks})",
        tuple(role_ids),
    ):
        knowledge.setdefault(dict(k)["role_id"], []).append(dict(k))

    out = []
    for rid in role_ids:
        row = rows.get(rid)
        if not row:
            continue
        out.append(compute_fit(row, knowledge.get(rid, [])))
    return out


# ── plan ─────────────────────────────────────────────────────────────


def plan(db, role_ids, *, instructions, actor: str, title: str,
         element: str | None = None, evidence_url: str | None = None,
         invoke=None) -> dict:
    """Compute the change, take the baseline, write the plan artifact.

    ``instructions`` is the structural change, in ``repair_plan``'s operations
    vocabulary. There is nowhere to re-read it from any more: the row that used
    to remember the last instruction is gone, so a re-plan restates it, which
    is what makes a re-plan a repeat of the same instruction rather than a
    second chance to write a different one.

    THE BASELINE IS TAKEN HERE AND NOWHERE ELSE. Migration 158's own header
    named the hole this closes: ``→ verified`` compared against a
    caller-supplied ``fit_before``, so the party asking to be verified chose
    the number it was measured against. Taken at plan time, before a single
    body is written, the reading is of the fleet as it actually is.

    RETURNS the plan artifact id. Everything after this step is entered with
    it and reads the payload back out.
    """
    from okuro.roles.fit import rubric_version

    role_ids = [str(r) for r in (role_ids or [])]
    if not role_ids:
        raise UpdateRefused(
            "plan() needs the explicit ids it is planning for. A count, or "
            "'the stale ones', is not a set a later step can diff or reverse."
        )
    if instructions is None:
        raise UpdateRefused(
            "plan() needs the operations to perform. A statement that "
            "something changed outside okuro does not yet say what okuro "
            "would do about it, and the planner will not invent the answer."
        )

    current_rubric = rubric_version()

    try:
        computed: Plan = plan_for_roles(
            db, role_ids, instructions=instructions, invoke=invoke)
    except PlanRefused as exc:
        raise UpdateRefused(str(exc)) from exc

    if not any(rp.changed for rp in computed.roles.values()):
        raise UpdateRefused(
            "the plan changes nothing on any of the named roles. That is a "
            "real answer — the fleet may already say what the source now says "
            "— but it is a rejection, not a plan: "
            + "; ".join(
                f"{rid}: {rp.refused or 'no change'}"
                for rid, rp in sorted(computed.roles.items())
            )[:600]
        )

    payload = {
        "title": title,
        "okuro_element": element,
        "evidence_url": evidence_url,
        "affected_role_ids": role_ids,
        "instructions": (instructions if isinstance(instructions, dict)
                         else {"operations": instructions}),
        "summary": computed.summary(),
        "roles": {rid: rp.to_emit_entry() for rid, rp in computed.roles.items()},
        "fit_baseline": _fit_snapshot(db, role_ids),
        "computed_at": datetime.now(timezone.utc).isoformat(),
        "rubric_version": current_rubric,
        "planned_by": actor,
    }

    body = _render_plan(payload, computed) + "\n" + _payload_block(payload)
    artifact_id = _write_artifact(
        kind="plan",
        title=f"Structure plan — {title}"[:200],
        summary=(
            f"{computed.summary()['changed']} of {len(role_ids)} roles change; "
            f"{len(computed.by_carrier()[CARRIER_MIGRATION])} carried by a "
            f"migration, "
            f"{len(computed.by_carrier()[CARRIER_DATABASE])} written in the store."
        ),
        body=body,
        created_by=actor,
    )
    logger.info("structure plan %s: %d of %d roles change",
                artifact_id, computed.summary()["changed"], len(role_ids))
    return {
        "plan_artifact_id": artifact_id,
        "summary": payload["summary"],
        "affected_role_ids": role_ids,
        "rubric_version": current_rubric,
    }


def _render_plan(payload: dict, computed: Plan) -> str:
    split = computed.by_carrier()
    lines = [
        f"# Structure plan — {payload['title']}",
        "",
        f"- okuro element: `{payload.get('okuro_element') or '—'}`",
        f"- affected roles: {len(computed.roles)} "
        f"({', '.join(sorted(computed.roles)) or 'none'})",
        f"- guard armed on this host: {computed.guard_armed}",
        f"- rubric: `{payload['rubric_version']}`",
        "",
        "## Operations",
        "",
    ]
    lines += [f"{i}. {op.describe()}" for i, op in enumerate(computed.operations, 1)]
    lines += ["", "## Split by carrier", "",
              "| carrier | roles |", "|---|---|",
              f"| migration | {', '.join(split[CARRIER_MIGRATION]) or '—'} |",
              f"| database | {', '.join(split[CARRIER_DATABASE]) or '—'} |",
              "", "## Per role", "",
              "| role | changed | carrier | full | lean | micro | why |",
              "|---|---|---|---|---|---|---|"]
    for rid, rp in sorted(computed.roles.items()):
        why = rp.refused or "; ".join(rp.reasons) or "no change"
        lines.append(
            f"| {rid} | {'yes' if rp.changed else 'no'} | {rp.carrier} | "
            f"{rp.before['chars']['full']}→{rp.after['chars']['full']} | "
            f"{rp.before['chars']['lean']}→{rp.after['chars']['lean']} | "
            f"{rp.before['chars']['micro']}→{rp.after['chars']['micro']} | "
            f"{why[:180]} |"
        )
    if computed.unknown_role_ids:
        lines += ["", "## Named but not in the store", "",
                  "These ids were planned for and the store does not have "
                  "them. That is a finding about the plan.", ""]
        lines += [f"- `{r}`" for r in computed.unknown_role_ids]
    return "\n".join(lines) + "\n"


# ── the diff ─────────────────────────────────────────────────────────

def changed_sections(before: str, after: str) -> list[tuple[str, str, str]]:
    """``[(heading, before_body, after_body), ...]`` for what actually moved.

    Per SECTION rather than per body, because a role brief is thousands of
    characters and one operation usually touches one section of it. Sending
    the whole body to a reviewer with a size limit spends the budget on text
    nobody changed; sending the changed sections spends it on the change.

    A section present on one side only comes back with ``""`` for the other,
    which is how an addition and a removal read differently in the rendering.
    """
    from okuro.roles.repair_plan import split_h2

    _, before_secs = split_h2(before or "")
    _, after_secs = split_h2(after or "")
    b = {h.strip().upper(): body for h, body in before_secs}
    a = {h.strip().upper(): body for h, body in after_secs}
    out: list[tuple[str, str, str]] = []
    for heading in list(a) + [h for h in b if h not in a]:
        if b.get(heading, "").strip() != a.get(heading, "").strip():
            out.append((heading, b.get(heading, ""), a.get(heading, "")))
    return out

def _grade_diff_block(grade: str, before: str, after: str) -> list[str]:
    """One grade's changed sections, before beside after.

    THE DIFF USED TO SHOW ONLY THE `AFTER` BODIES. A reviewer reading the
    proposed text with nothing to compare it against is reading a draft, not a
    diff — the word in the artifact's title was doing work the document did
    not do, and the one question approval turns on ("what is different") had
    to be answered from memory of a role brief nobody memorises.
    """
    sections = changed_sections(before, after)
    if not sections:
        return []
    lines = [f"#### {grade}", ""]
    for heading, was, now in sections:
        if not was.strip():
            lines += [f"**{heading}** — added", "", "```markdown",
                      now.rstrip(), "```", ""]
        elif not now.strip():
            lines += [f"**{heading}** — removed", "", "```markdown",
                      was.rstrip(), "```", ""]
        else:
            lines += [f"**{heading}** — before", "", "```markdown",
                      was.rstrip(), "```", "",
                      f"**{heading}** — after", "", "```markdown",
                      now.rstrip(), "```", ""]
    return lines


def _render_diff(payload: dict, *, samples: int) -> str:
    roles = payload.get("roles") or {}
    summary = payload.get("summary") or {}
    changed = sorted(r for r, e in roles.items() if e["changed"])
    armed = guard_is_armed()

    lines = [
        f"# Structure plan — {payload['title']} — dry run",
        "",
        "Nothing below has been written. This is what `implement` would do.",
        "",
        "## The split, by carrier",
        "",
        "A role goes into the migration only when a migration already carries "
        "it AND the CONTENT guard finds nothing private in its text. Either "
        "fact alone sends it to the in-store half. Both are recomputed at "
        "implement time on the host that writes, and a disagreement with what "
        "is below is a refusal rather than a silent correction.",
        "",
        "| carrier | count | role ids |",
        "|---|---|---|",
        f"| migration | {len(summary.get('migration_carried') or [])} | "
        f"{', '.join(summary.get('migration_carried') or []) or '—'} |",
        f"| database | {len(summary.get('database_only') or [])} | "
        f"{', '.join(summary.get('database_only') or []) or '—'} |",
        "",
        "## Guard scan",
        "",
        f"Guard armed on this host: **{armed}**."
        + ("" if armed else
           "  \n**The guard loaded no tokens, so it cannot judge.** Nothing "
           "may enter the migration half under that condition — `implement` "
           "refuses rather than shipping bodies nobody checked."),
        "",
        "| role | private tokens found |",
        "|---|---|",
    ]
    for rid in sorted(roles):
        n = len(roles[rid].get("private_tokens") or [])
        # The COUNT, never the tokens. A note about private data is not exempt
        # from the rule it is explaining.
        lines.append(f"| {rid} | {n} |")

    lines += ["", "## Budgets and gates, before and after", "",
              "| role | full | lean | micro | structure ok | gate |",
              "|---|---|---|---|---|---|"]
    for rid in sorted(roles):
        e = roles[rid]
        lines.append(
            f"| {rid} | {e['before']['chars']['full']}→{e['after']['chars']['full']} "
            f"| {e['before']['chars']['lean']}→{e['after']['chars']['lean']} "
            f"| {e['before']['chars']['micro']}→{e['after']['chars']['micro']} "
            f"| {e['before']['ok']}→{e['after']['ok']} "
            f"| {'ok' if e['after'].get('gate_ok') else e['after'].get('gate_error')} |"
        )

    shown = changed[:samples]
    lines += ["", f"## {len(shown)} role(s) in full, before beside after", "",
              "Whole sections, not excerpts. An excerpt of a role brief is "
              "the part the author chose to show.", ""]
    for rid in shown:
        e = roles[rid]
        lines += [f"### {rid}", "",
                  "REASONS: " + ("; ".join(e["reasons"]) or "—"), ""]
        before = e.get("_body_before") or {}
        for grade in ("full", "lean", "micro"):
            block = _grade_diff_block(
                grade, before.get(grade, ""), e["_body"][grade])
            if block:
                lines += block
            elif before.get(grade, "") != e["_body"][grade]:
                # Changed with no section boundary moving — a preamble edit or
                # a sweep. Show both whole bodies rather than claim no change.
                lines += [f"#### {grade} — whole body", "",
                          "**before**", "", "```markdown",
                          (before.get(grade) or "").rstrip(), "```", "",
                          "**after**", "", "```markdown",
                          e["_body"][grade].rstrip(), "```", ""]
    if len(changed) > samples:
        lines += [f"_The other {len(changed) - samples} changed role(s) are "
                  f"listed by id in the tables above; their bodies are in the "
                  f"plan artifact._", ""]
    return "\n".join(lines) + "\n"


def dry_run(db, plan_artifact_id: str, *, samples: int = DIFF_SAMPLES) -> dict:
    """The diff the gate decides on. Explicit, whole-bodied and never averaged.

    A summary is what this refuses to be. "34 roles affected, structure up 12
    points" is the shape of claim that started this workstream: it cannot be
    checked, and every part of it could be wrong without anybody noticing. So
    the artifact carries the explicit ids grouped by carrier, five complete
    before AND after bodies, the budget and gate readings on both sides, and
    the guard's answer for every single body — including the ones that are
    clean, because "the guard found nothing" and "the guard was not armed" are
    different facts and only one of them is safe.

    RE-RUNNING PRODUCES A NEW ARTIFACT AND NEVER REPLACES THE OLD ONE. The
    diff a decision was taken on is the document that decision was about;
    that used to be protected by freezing a column on an approved row, and it
    is now protected by artifacts being append-only. The gate cites the id it
    was posed with.
    """
    payload = load_plan(plan_artifact_id)
    summary = payload["summary"]
    body = _render_diff(payload, samples=samples)

    artifact_id = _write_artifact(
        kind="evidence",
        title=f"Structure plan {_short(plan_artifact_id)} — dry-run diff",
        summary=(
            f"{summary['changed']} of {summary['roles']} roles change. "
            f"Migration half: {len(summary['migration_carried'])}; "
            f"database half: {len(summary['database_only'])}."
        ),
        body=body,
        created_by="structural-update",
    )
    return {
        "plan_artifact_id": plan_artifact_id,
        "diff_artifact_id": artifact_id,
        "summary": summary,
        "affected_role_ids": payload["affected_role_ids"],
    }


# ── implement ────────────────────────────────────────────────────────


_GENERATED_HEADER = """-- <!-- AGENT_HEADER
-- role: code
-- purpose: {purpose}
-- index: content
-- AGENT_HEADER_END -->
--
-- GENERATED. Do not edit by hand.
--
-- Produced by `okuro.roles.structural_update.implement` from plan artifact
-- {plan_artifact}, implemented by {actor} on {implemented_at}.
--
--   title    : {title}
--   element  : {element}
--   evidence : {evidence}
--
-- WHY THESE ROLES AND NOT THE OTHERS. This file carries the roles a migration
-- already carries AND whose text the CONTENT guard found nothing private in.
-- The rest of the affected roles were written directly in the database by the
-- same run: they exist only in that store, or their own text names something
-- that may not enter this repo. Both halves come from ONE computed plan, so
-- the bodies are the same bodies either way.
--
-- The reviewed diff is artifact {diff_artifact}. Whoever approved the change
-- approved that document; this file is what the approved plan computes to.
"""


def _recompute_split(changed: dict) -> tuple[dict, list[str]]:
    """Ask the carrier question again, HERE, on the host that is writing.

    THE CLASS THIS FIXES: A WRITE-SIDE DECISION TAKEN SOMEWHERE ELSE.

    ``ships_in_migration`` was computed by ``plan()``, which may have run on a
    different machine, at a different commit, minutes or days earlier. Two of
    its inputs can move in that window and both move in the dangerous
    direction:

    * the CONTENT guard's token list is per host. A plan computed where the
      guard was unarmed marks every body clean, and implementing that plan
      here would put real names into a file the release-by-export pipeline
      reads — the exact outcome ruling E1 exists to prevent;
    * the set of role ids a migration carries is parsed from the migration
      FILES, so it changes with the checkout.

    So the split is recomputed from the bodies that are about to be written,
    and disagreement with the plan is a REFUSAL rather than a silent
    correction. Correcting it silently would implement a split nobody
    reviewed — the dry-run diff the owner approved names which roles go where.

    Returns ``(recomputed, disagreements)``.
    """
    carried = migration_carried_ids()
    recomputed: dict[str, str] = {}
    disagreements: list[str] = []
    for rid, entry in sorted(changed.items()):
        body = entry["_body"]
        tokens = sorted(
            guard_hits(body["full"]) | guard_hits(body["lean"])
            | guard_hits(body["micro"]))
        now = carrier_for(rid in carried, tokens)
        recomputed[rid] = now
        planned = (CARRIER_MIGRATION if entry["ships_in_migration"]
                   else CARRIER_DATABASE)
        if now != planned:
            # The COUNT of tokens, never the tokens. A refusal explaining that
            # a body carries private names must not quote them.
            disagreements.append(
                f"{rid}: planned {planned}, recomputed {now} "
                f"(carried={rid in carried}, private tokens={len(tokens)})"
            )
    return recomputed, disagreements


def outbox_dir() -> Path:
    """Where a generated migration is LEFT for review. Never a checkout.

    ``~/.okuro/orchestrator/outbox/migrations/``, created on demand.
    """
    from okuro.db.engine import okuro_home

    return okuro_home() / "orchestrator" / "outbox" / "migrations"


def _running_tree() -> Path:
    """The checkout this module's install runs — src/okuro/roles → root, or,
    from a serving tree (okuro.system.serving), the checkout it was cut from:
    the CLI migrates from the checkout, so that is the tree to protect."""
    from okuro.system.serving import source_checkout

    return source_checkout(Path(__file__).resolve().parents[3])


def _resolve_write_target(worktree) -> tuple[Path, str]:
    """Where the generated migration goes. Returns ``(directory, kind)``.

    NOTHING IS EVER WRITTEN INTO THE TREE THIS PROCESS IS RUNNING FROM.

    The default used to be exactly that — ``worktree or _repo_root()`` — which
    put a generated migration into the live ``src/okuro/db/migrations`` of the
    checkout the daemon runs from. The next restart migrates, the runner finds
    a numbered file it has never applied, and applies it. SQL nobody read
    would reach the store by way of a service restart, and the review this
    pipeline is built around ("left for the orchestrator to commit and merge")
    would be skipped by the runner rather than by anybody's decision.

    So the default is an outbox outside every checkout. An explicit worktree
    is still accepted, because the orchestrator legitimately has one, but only
    when it is a BOUND worktree: it carries ``.okuro-worktree`` and it is not
    the tree this code was imported from. An unbound directory is somebody's
    guess at a path, and the running tree is the accident above.
    """
    from okuro.cortex.worktrees import MARKER

    if not worktree:
        target = outbox_dir()
        target.mkdir(parents=True, exist_ok=True)
        return target, "outbox"

    tree = Path(worktree).expanduser().resolve()
    running = _running_tree()
    if tree == running or running in tree.parents or tree in running.parents:
        raise UpdateRefused(
            f"{tree} is (or contains) the checkout this okuro is running "
            f"from. A generated migration written there is applied by the "
            f"next service restart, before anyone has read it. Leave it in "
            f"the outbox ({outbox_dir()}) or name a bound worktree."
        )
    if not (tree / MARKER).is_file():
        raise UpdateRefused(
            f"{tree} carries no {MARKER}, so it is not a bound worktree. "
            f"`okuro wt add <topic>` creates one; without the marker there is "
            f"nothing saying which branch a commit there would land on."
        )
    mdir = tree / "src" / "okuro" / "db" / "migrations"
    if not mdir.is_dir():
        raise UpdateRefused(f"no migrations directory at {mdir}")
    return mdir, "worktree"



def implement(db, plan_artifact_id: str, actor: str, *, worktree=None,
              diff_artifact_id: str | None = None,
              snapshot: str | None = None) -> dict:
    """Write the change. Recompute, emit, write, then record a receipt.

    THE ORDER OF THE FIRST TWO STEPS IS ITSELF A FIX. The emitter can refuse
    — an unarmed guard, or generated SQL assigning a runtime-owned column —
    and it used to be asked AFTER the store had been snapshotted. A refusal
    then left a multi-gigabyte copy on disk for work that never happened. So
    the SQL is produced in memory FIRST, and the copy is not this function's
    business at all any more: S4's ``mutates_store`` sidecar takes it around
    the subtask that calls this, and ``snapshot`` is simply the path to record
    in the receipt so ``restore`` can be pointed back at it.

    THIS FUNCTION DOES NOT CHECK THAT ANYBODY APPROVED. It used to refuse from
    any state but ``approved``, as the fourth fence in front of a human gate
    it also owned. The gate is now a decision gate in the flow, which does not
    run the step behind it until it resolves — a fence made of control flow
    rather than of a column this module both wrote and read.

    The generated migration is left in the outbox for review, commit and
    merge. It is never written into the running checkout — see
    :func:`_resolve_write_target`.
    """
    from okuro.roles.repair_plan import EmitRefused, emit_migration_sql
    from okuro.roles.write import update_role_fields

    payload = load_plan(plan_artifact_id)
    roles = payload.get("roles") or {}
    changed = {rid: e for rid, e in roles.items() if e["changed"]}
    if not changed:
        raise UpdateRefused(
            "the plan changes nothing; there is nothing to implement"
        )

    # ── the split, recomputed HERE ───────────────────────────────────
    recomputed, disagreements = _recompute_split(changed)
    if disagreements:
        raise UpdateRefused(
            "the carrier split computed on this host disagrees with the "
            "approved plan's, so implementing it would apply a split nobody "
            "reviewed. Re-plan here and have the new diff approved. "
            + "; ".join(disagreements)
        )

    migration_half = {
        rid: e for rid, e in changed.items()
        if recomputed[rid] == CARRIER_MIGRATION}
    database_half = {
        rid: e for rid, e in changed.items()
        if recomputed[rid] == CARRIER_DATABASE}

    # THE GUARD MUST BE ABLE TO JUDGE ON THIS HOST, and that is a different
    # question from whether it found anything: a host with no token files
    # reads every body as clean. Asked only when something would enter a
    # migration — a database-only change needs no such judgement.
    if migration_half and not guard_is_armed():
        raise UpdateRefused(
            "the CONTENT guard loaded no tokens on this host, so which bodies "
            "may enter the repo cannot be computed. Run implement on the "
            "machine whose ~/.okuro/guard token files define what is private, "
            "or the migration half would ship unchecked."
        )

    # ── produce the SQL before anything is written ───────────────────
    migration_name = None
    migration_sql = None
    target_dir = None
    target_kind = None
    if migration_half:
        target_dir, target_kind = _resolve_write_target(worktree)
        # NO NUMBER. Whoever reviews and commits the file numbers it —
        # numbering it here would mean guessing the next free number in a
        # checkout this process is deliberately not looking at. The STEM is
        # stable, and `verify` matches the migration ledger on it.
        migration_name = f"structure_plan_{_short(plan_artifact_id)}.sql"
        header = _GENERATED_HEADER.format(
            purpose=(
                f"Structural role update from plan "
                f"{_short(plan_artifact_id)} — {payload['title']}"),
            plan_artifact=plan_artifact_id,
            actor=actor,
            implemented_at=datetime.now(timezone.utc).isoformat(),
            title=payload["title"],
            element=payload.get("okuro_element") or "—",
            evidence=payload.get("evidence_url") or "—",
            diff_artifact=diff_artifact_id or "—",
        )
        try:
            migration_sql = emit_migration_sql(migration_half, header)
        except EmitRefused as exc:
            # A normal answer to a normal question, and nothing has been
            # written for work that did not happen.
            raise UpdateRefused(str(exc)) from exc

    before_bodies = {
        rid: dict(_role_rows(db, [rid]).get(rid) or {}) for rid in changed}

    # ── the migration half: a file to review, not a file to apply ────
    outbox_path = None
    if migration_sql is not None:
        written_file = target_dir / migration_name
        written_file.write_text(migration_sql, encoding="utf-8")
        outbox_path = str(written_file)
        # The diff goes NEXT TO IT. Whoever opens that directory is the person
        # deciding whether this SQL should be committed, and sending them to
        # an artifact id in another system to find out what it changes is how
        # a generated file gets committed unread.
        (target_dir / f"structure_plan_{_short(plan_artifact_id)}.diff.md").write_text(
            _render_diff(payload, samples=DIFF_SAMPLES), encoding="utf-8")
        logger.info("plan %s left %s in the %s (%d role(s))",
                    plan_artifact_id, written_file, target_kind,
                    len(migration_half))

    # ── the database half ────────────────────────────────────────────
    written: list[str] = []
    written_columns: dict[str, list[str]] = {}
    for rid, entry in sorted(database_half.items()):
        fields = {
            "prompt": entry["_body"]["full"],
            "lean_prompt": entry["_body"]["lean"],
            "micro_prompt": entry["_body"]["micro"],
        }
        fields.update(entry["after"].get("fields") or {})
        if entry["after"].get("tier"):
            fields["tier"] = entry["after"]["tier"]
        update_role_fields(rid, fields, actor=actor)
        written.append(rid)
        # WHAT WAS WRITTEN, not what is usually written. `restore` reverted a
        # hard-coded three bodies and the tier, which was right until an
        # operation touched `model` or `maintenance_schedule` — and then wrong
        # silently, leaving the row half reversed.
        written_columns[rid] = sorted(fields)

    receipt = {
        "plan_artifact_id": plan_artifact_id,
        "diff_artifact_id": diff_artifact_id,
        "affected_role_ids": payload["affected_role_ids"],
        "rubric_version": payload["rubric_version"],
        "fit_baseline": payload.get("fit_baseline") or [],
        "migration": migration_name,
        "migration_outbox_path": outbox_path,
        "database_writes": written,
        "written_columns": written_columns,
        "snapshot": snapshot,
        "implemented_by": actor,
        "implemented_at": datetime.now(timezone.utc).isoformat(),
    }
    receipt_id = _write_artifact(
        kind="evidence",
        title=f"Structure plan {_short(plan_artifact_id)} — implement receipt",
        summary=(
            f"{len(changed)} role(s) changed: {len(written)} written in the "
            f"store, {len(migration_half)} left as "
            f"{migration_name or 'no migration'}. Carries the bodies as they "
            f"were and the columns that were written."
        ),
        body=_render_pre_change(payload, before_bodies, receipt)
             + "\n" + _payload_block(receipt),
        created_by=actor,
    )
    return {
        **receipt,
        "receipt_artifact_id": receipt_id,
    }


def _render_pre_change(payload: dict, bodies: dict, receipt: dict) -> str:
    snap = receipt.get("snapshot")
    lines = [f"# Structure plan — {payload['title']} — implement receipt", "",
             f"Plan artifact: `{receipt['plan_artifact_id']}`", ""]
    if snap:
        lines += [f"Store snapshot taken around this write: `{snap}`",
                  "",
                  "`okuro tasks restore` puts the snapshotted tables back; "
                  "`structural_update.restore` puts back only the roles this "
                  "plan named, from the same file.", ""]
    else:
        lines += ["**No snapshot path was recorded for this write.** The "
                  "caller takes it (S4 `mutates_store`); a restore therefore "
                  "has to be pointed at a file by hand.", ""]
    lines += ["## Bodies before the write", ""]
    for rid, b in sorted(bodies.items()):
        lines += [f"### {rid}", ""]
        for col, grade in (("prompt", "full"), ("lean_prompt", "lean"),
                           ("micro_prompt", "micro")):
            lines += [f"#### {grade}", "", "```markdown",
                      (b.get(col) or "").rstrip(), "```", ""]
    return "\n".join(lines) + "\n"


# ── verify ───────────────────────────────────────────────────────────


def migration_applied(db, migration_id: str | None) -> str | None:
    """The ledger name of the applied migration carrying this action, or None.

    Matched on the STEM rather than on the whole filename, because the file
    this pipeline leaves in the outbox is unnumbered on purpose and whoever
    commits it gives it its number. ``structure_action_4f2a9c1b`` survives
    that; ``structure_action_4f2a9c1b.sql`` does not.
    """
    if not migration_id:
        return None
    stem = str(migration_id).rsplit("/", 1)[-1]
    if stem.endswith(".sql"):
        stem = stem[:-4]
    row = db.fetchone(
        "SELECT name FROM _migrations WHERE name LIKE ? "
        "ORDER BY applied_at DESC LIMIT 1",
        (f"%{stem}%",),
    )
    return (row or {}).get("name")



def _structure_score(fit: dict):
    """The structure segment out of a ``compute_fit`` result, or None."""
    segments = (fit or {}).get("segments") or {}
    return ((segments.get("structure") or {})).get("score")


def _check_verified(rubric: str, affected: list[str], fit_before, fit_after) -> str:
    """The verification gate. Returns the audit line. Raises on a refusal.

    Moved here verbatim in substance from the deleted ``roles/actions.py``,
    because it is the measurement rather than the state machine. Two
    conditions, and the first is amendment A5:

    * every snapshot on both sides carries the plan's own ``rubric_version``.
      A score taken under a different rubric is not a worse or better score,
      it is a different measurement, and comparing the two would let a rubric
      edit verify a change that did nothing;
    * every affected role's ``structure`` segment is no lower after than
      before.

    The baseline is no longer caller-supplied, which was the limit the old
    docstring had to state out loud: it comes from the plan artifact, taken
    before any write.
    """
    if not fit_after:
        raise UpdateRefused(
            "verification needs a fit snapshot of the affected roles taken "
            "after the change; without one 'verified' is a word, not a "
            "measurement"
        )
    if not fit_before:
        raise UpdateRefused(
            "verification needs the BEFORE snapshot too — 'structure score "
            "not lower' has no meaning against a single reading"
        )
    if not rubric:
        raise UpdateRefused(
            "this plan carries no rubric_version, so no fit comparison "
            "against it is valid"
        )
    if not affected:
        raise UpdateRefused(
            "this plan names no affected roles, so there is nothing for a "
            "verification to measure"
        )

    before = {f.get("role_id"): f for f in fit_before if f.get("role_id")}
    after = {f.get("role_id"): f for f in fit_after if f.get("role_id")}

    for label, snapshots in (("before", fit_before), ("after", fit_after)):
        for fit in snapshots:
            got = fit.get("rubric_version")
            if got != rubric:
                raise UpdateRefused(
                    f"the {label} snapshot for {fit.get('role_id')!r} was taken "
                    f"under rubric {got!r} and this plan was computed under "
                    f"{rubric!r}. Scores are only comparable within one rubric; "
                    f"a rubric change is its own change and verifies nothing."
                )

    lines = []
    for role_id in affected:
        if role_id not in before or role_id not in after:
            raise UpdateRefused(
                f"role {role_id!r} is named as affected but is missing from the "
                f"{'before' if role_id not in before else 'after'} snapshot"
            )
        was = _structure_score(before[role_id])
        now = _structure_score(after[role_id])
        if was is None or now is None:
            raise UpdateRefused(
                f"role {role_id!r} has no structure score on one side of the "
                f"comparison"
            )
        if now < was:
            raise UpdateRefused(
                f"role {role_id!r} structure went {was} → {now}. A change that "
                f"lowers the score it was meant to raise is not verified."
            )
        lines.append(f"{role_id} {was}→{now}")

    return "structure " + ", ".join(lines)


def verify(db, receipt_artifact_id: str, actor: str) -> dict:
    """Re-score the affected roles and compare against the STORED baseline.

    The caller supplies nothing but the receipt. Both readings come from this
    module — the baseline from ``plan``, before any write, and the fresh one
    from the store as it is now.

    IT ALSO REFUSES WHILE THE MIGRATION HALF IS STILL A FILE. `implement`
    writes the database half into the store and leaves the migration half in
    the outbox for review, so the roles that half carries are UNCHANGED here
    until somebody commits, merges and applies it. Re-scoring them in that
    window compares a body against itself: "structure did not drop" is
    trivially true, and the verification would certify a change that has not
    happened anywhere. So the ledger is consulted first, and a pending
    migration is a refusal naming what is missing.

    A REFUSAL COMES BACK AS A RESULT, NOT AS AN EXCEPTION. An implemented
    change that does not verify is a real state and the caller should be able
    to record it; the write happened, and raising here would make the two
    outcomes look like a working call and a broken one.
    """
    receipt = load_payload(receipt_artifact_id, what="implement receipt")
    role_ids = list(receipt.get("affected_role_ids") or [])
    baseline = receipt.get("fit_baseline") or []
    rubric = receipt.get("rubric_version") or ""

    if not baseline:
        return {
            "receipt_artifact_id": receipt_artifact_id,
            "refused": (
                "this receipt carries no fit baseline, so there is nothing to "
                "compare against. It was implemented outside this pipeline — "
                "the baseline is taken at plan time precisely so the party "
                "asking to be verified does not choose it."
            ),
            "verified_roles": [],
            "migration_applied": None,
        }

    migration_id = receipt.get("migration")
    if migration_id:
        applied = migration_applied(db, migration_id)
        if not applied:
            refusal = (
                f"migration pending: {migration_id} has not been applied to "
                f"this store, so the roles it carries still hold their old "
                f"bodies. Verifying now would compare them against "
                f"themselves and pass on a change that has not happened. "
                f"Commit and merge the file"
                + (f" ({receipt['migration_outbox_path']})"
                   if receipt.get("migration_outbox_path") else "")
                + ", let the migration apply, then verify."
            )
            logger.info("plan %s not verified: %s",
                        receipt.get("plan_artifact_id"), refusal)
            return {
                "receipt_artifact_id": receipt_artifact_id,
                "refused": refusal,
                "verified_roles": [],
                "migration_applied": None,
            }

    after = _fit_snapshot(db, role_ids)
    try:
        audit = _check_verified(rubric, role_ids, baseline, after)
    except UpdateRefused as exc:
        logger.warning("plan %s did not verify: %s",
                       receipt.get("plan_artifact_id"), exc)
        return {
            "receipt_artifact_id": receipt_artifact_id,
            "refused": str(exc),
            "verified_roles": [],
            "migration_applied": migration_applied(db, migration_id),
        }

    # WHICH ROLES WERE ACTUALLY RE-SCORED, named rather than counted. A caller
    # reading "verified" over a change whose roles it cannot list is reading
    # the same unfalsifiable claim this workstream removed everywhere else.
    return {
        "receipt_artifact_id": receipt_artifact_id,
        "verified": True,
        "audit": audit,
        "verified_by": actor,
        "verified_roles": [f.get("role_id") for f in after],
        "migration_applied": migration_applied(db, migration_id),
    }


# ── restore ──────────────────────────────────────────────────────────


def _restore_columns(receipt: dict) -> dict[str, list[str]]:
    """Which roles to put back, and which columns of each.

    BOTH HALVES COME FROM ``written_columns``, which ``implement`` recorded.

    The columns first, because that is the older of the two fixes: the set
    used to be a hard-coded three bodies plus the tier, which was right until
    an operation touched ``model`` or ``maintenance_schedule`` and then wrong
    silently — those columns kept their new values while the bodies went
    back, leaving a row in neither state and nothing saying so.

    THE ROLES, FOR THE SAME REASON ONE LEVEL UP. This used to iterate the
    plan's ``affected_role_ids``, which includes the migration half — roles
    ``implement`` deliberately did NOT write, because their new bodies are
    SQL in an outbox waiting to be reviewed. Putting those back means writing
    an old body over the current one to reverse a change that never reached
    the store, and it fails outright on a snapshot row the vocabulary gate
    refuses. A rollback undoes writes; a role that was not written has
    nothing to undo.

    The fallback is a receipt with no map at all — then, and only then, the
    plan's named ids and the four default columns.
    """
    recorded = receipt.get("written_columns")
    if isinstance(recorded, dict) and recorded:
        return {rid: list(cols) for rid, cols in recorded.items()}
    default = ["prompt", "lean_prompt", "micro_prompt", "tier"]
    return {rid: list(default)
            for rid in (receipt.get("affected_role_ids") or [])}


def restore(db, receipt_artifact_id: str, *, actor: str = "restore",
            snapshot: str | None = None) -> dict:
    """Put the affected roles back, from the snapshot the receipt names.

    ONLY THE ROWS THAT WERE WRITTEN, and never the whole file. Restoring the
    whole store would undo everything else that happened since the write —
    other sessions' memories, todos, progress — to reverse a change to a
    dozen role bodies. The snapshot is a whole-store copy because that is the
    only consistent thing to take; what comes BACK out of it is scoped by
    ``implement``'s own record of what it wrote, role and column. See
    :func:`_restore_columns`.

    THE SNAPSHOT IS NAMED, NEVER INFERRED. This used to glob a backups
    directory for the newest file whose name carried the action id, which only
    worked because the same function had taken it. S4 owns the copy now, so
    the path comes from the receipt or from the caller, and its absence is a
    refusal rather than a guess at somebody else's file.

    Goes through ``update_role_fields`` rather than an UPDATE written here, so
    the restored rows get the same tag derivation, re-embedding and
    ``updated_at`` every other write path gives them. A row restored by raw
    SQL keeps a vector describing text it no longer holds.

    ONE EXCEPTION, AND IT IS DELIBERATE: the vocabulary gate. A snapshot can
    hold a tier outside ``CANONICAL_TIERS`` — that is exactly what migration
    156's tier normalisation was repairing — and the write funnel refuses one.
    Refusing here would mean a rollback that cannot roll back the rows it most
    needs to, and would abort mid-loop leaving some roles restored and some
    not. So the tier goes around the gate, alone, with a warning in the log:
    putting a row back as it was is not the same act as writing a new value,
    and the gate exists for the second.
    """
    from okuro.roles.write import RoleWriteRefused, update_role_fields

    receipt = load_payload(receipt_artifact_id, what="implement receipt")
    wanted = _restore_columns(receipt)
    role_ids = sorted(wanted)
    if not role_ids:
        raise UpdateRefused(
            f"receipt {receipt_artifact_id!r} records no role the store was "
            f"written for, so there is nothing scoped to restore. A plan "
            f"whose whole change went into a migration file is reversed by "
            f"not committing that file."
        )

    chosen = snapshot or receipt.get("snapshot")
    if not chosen:
        raise UpdateRefused(
            f"receipt {receipt_artifact_id!r} records no snapshot path and "
            f"none was given. The copy is taken by the caller (S4 "
            f"`mutates_store`), so there is nothing here to infer it from — "
            f"and restoring from another run's snapshot would write bodies "
            f"this plan never touched."
        )
    path = Path(chosen)
    if not path.exists():
        raise UpdateRefused(f"no snapshot file at {path}")

    columns = sorted({c for cols in wanted.values() for c in cols})
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        marks = ", ".join("?" for _ in role_ids)
        select = ", ".join(["role_id", *columns])
        old = {
            r["role_id"]: dict(r)
            for r in con.execute(
                f"SELECT {select} FROM roles WHERE role_id IN ({marks})",
                tuple(role_ids))
        }
    finally:
        con.close()

    missing = [r for r in role_ids if r not in old]
    restored: list[str] = []
    bypassed: list[str] = []
    for rid, before in sorted(old.items()):
        fields = {c: before[c] for c in wanted[rid] if c in before}
        if not fields:
            continue
        try:
            update_role_fields(rid, fields, actor=actor)
        except (RoleWriteRefused, ValueError) as exc:
            # The vocabulary gate, almost always on `tier`. Put back
            # everything the funnel accepts, then the refused column alone,
            # loudly. An abort here would leave the fleet half reversed.
            refused_cols = _gate_refused_columns(rid, fields, exc)
            keep = {k: v for k, v in fields.items() if k not in refused_cols}
            if keep:
                update_role_fields(rid, keep, actor=actor)
            for column in refused_cols:
                db.execute(
                    f"UPDATE roles SET {column} = ?, updated_at = ? "
                    f"WHERE role_id = ?",
                    (fields[column], datetime.now(timezone.utc).isoformat(), rid),
                )
            bypassed.append(f"{rid}:{','.join(sorted(refused_cols))}")
            logger.warning(
                "restore of %s wrote %s around the vocabulary gate — the "
                "snapshot holds a value the gate refuses (%s). A rollback "
                "restores what WAS, which is not the same act as writing a "
                "new value.", rid, sorted(refused_cols), exc)
        restored.append(rid)

    logger.info("receipt %s restored %d role(s) from %s",
                receipt_artifact_id, len(restored), path)
    return {
        "receipt_artifact_id": receipt_artifact_id,
        "plan_artifact_id": receipt.get("plan_artifact_id"),
        "snapshot": str(path),
        "restored": restored,
        "restored_columns": wanted,
        "not_in_snapshot": missing,
        "gate_bypassed": bypassed,
    }


def _gate_refused_columns(role_id: str, fields: dict, exc: Exception) -> set[str]:
    """Which column the write funnel objected to.

    Read off the message rather than guessed, and falling back to the two the
    funnel validates. ``update_role_fields`` raises one exception for the
    whole payload, so a restore that dropped the entire payload on a tier
    complaint would leave the bodies unreversed — which is the failure the
    bypass exists to avoid, reintroduced one level up.
    """
    text = str(exc).lower()
    hit = {c for c in ("tier", "tools") if c in text and c in fields}
    return hit or ({"tier"} if "tier" in fields else set())
