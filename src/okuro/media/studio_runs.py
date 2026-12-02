# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: STUDIO FLOW RUNS AND TAKES (okuro-studio v2 S1-b, migration 249) — a
#          Studio flow runs on the server as a `studio_flow` job (jobs/
#          studio_flow.py), not in the page: it survives a closed tab and keeps
#          the isolation it was started in (every read and write goes through
#          isolation.scoped_db). A RUN plans its Module nodes at the start (the
#          page's rules, media/studio_plan) as one TAKE row each, in run order.
#          A take is one Make result of one node; the take the person chose
#          flows downstream (a finished take is chosen on its own); a LOCKED
#          node keeps its chosen take and never runs again. STALE: a chosen
#          take whose request differs from the node's request now (the words,
#          the settings, the chosen takes upstream) or whose Recipe has another
#          live version — it is marked, never re-run or kept silently. The
#          owner's controls: Pause (hold "you"), Resume (a new job for exactly
#          the steps still to make, inside the scope it is asked in), Cancel
#          (cascades: the run's Make jobs are cancelled too — the class an
#          onboarding cancel left running, memory e47b658a). NEVER A GHOST:
#          :func:`settle_runs` (the API's resume loop) parks a run whose job
#          ended without finishing ("ended") and cancels what a cancelled run
#          left in Make. A NEW take (``new_take``) gets a fresh seed; a plain
#          re-run keeps a node's stored seed. A run that waits always says why:
#          a parked run by its hold, a waiting one by a shown hold ``quiet``
#          (its job may not start before 06:30) or ``gpu`` (its step waits for
#          room on a card) — never stored, no Resume needed.
# index:
#   states (run, take) · holds · SKIP_* (why a take was skipped) · Refusal / Busy / BadTargets /
#           BadFlow
#   palette (runnable: Make's rule on the scope's ability snapshot) · flow_palette (+ Studio's
#           own nodes and inputs: Combine, Music's Film) · seed_for · results_of · live_version
#   reads   get_run · takes_of · take · takes_of_node · chosen_takes · active_run
#   start   check_targets · plan_of · check_flow (at run start, never at save) · fresh_seed ·
#           start_run (new_take) · new_take (one
#           node, a fresh seed) · runs_of (active + recent) · MakeTimes / estimate (the
#           work + a measured model load, or first_use: "may take longer on first use";
#           a role Maker by every planned step — read steps by the reader's measured time)
#   unit    begin · finish · park · take_submitted / take_done / take_failed /
#           take_skipped / take_cancelled / take_requeued · failed_nodes · reset_gone
#   steps   set_plan · step_take · add_step_take (a role plan's intermediate takes, S3e)
#   status  node_run · steps_of (a role plan's steps) · quiet_says / gpu_says / wait_hold · status ·
#           node_knobs / maker_body (a node's pinned knobs + camera: Film plan A2) · role_request ·
#           stale_of (role Makers: STALE_ROLES) · node_view (facts: A3 · identity: Character I's
#           same-person check, ``waits`` while its run is parked on it)
#   owner   pause_run · release (the job hands a held run back) · resume_run ·
#           cancel_run · choose · lock · unlock — every write names the state it
#           expects; a write that changed nothing re-reads and answers truly ·
#           adopt (REPLACE ON A MAKER, owner F18b "A": a Library item becomes a
#           chosen take of a Maker node — no run, no Make job; run_id ADOPTED)
#   deploy  pause_for_update / resume_after_update (hold update, the list runs' rule)
#   loop    settle_runs (never a ghost; a cancelled run leaves nothing in Make)
# AGENT_HEADER_END -->
"""Studio flow runs: planned at the start, made by a job, one take per node."""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from okuro.media import studio_plan as SP

log = logging.getLogger("okuro.media.studio_runs")

# --- vocabulary -----------------------------------------------------------------------

WAITING, RUNNING, PARKED, DONE, FAILED, CANCELLED = (
    "waiting", "running", "parked", "done", "failed", "cancelled")
RUN_STATES = (WAITING, RUNNING, PARKED, DONE, FAILED, CANCELLED)
#: a run that has not ended
OPEN_RUN = (WAITING, RUNNING, PARKED)
FINISHED = (DONE, FAILED, CANCELLED)

T_WAITING, T_SUBMITTED, T_DONE, T_FAILED, T_SKIPPED, T_CANCELLED = (
    "waiting", "submitted", "done", "failed", "skipped", "cancelled")
TAKE_STATES = (T_WAITING, T_SUBMITTED, T_DONE, T_FAILED, T_SKIPPED, T_CANCELLED)
#: a take still to make: planned, or in Make
OPEN_TAKES = (T_WAITING, T_SUBMITTED)

#: who holds a parked run (each needs the person's Resume; ``says`` names the
#: cause in plain words, never a "Waiting for you:" prefix — the page adds
#: that): the person (Pause), the isolation (closed before a new step), the
#: run's job (it ended before every step was made), a deploy (reserved, not
#: produced: a job unit outlives an API restart — measured 2026-11-05)
HOLD_YOU, HOLD_LOCKED, HOLD_ENDED, HOLD_UPDATE = "you", "locked", "ended", "update"
HOLDS = (HOLD_YOU, HOLD_LOCKED, HOLD_ENDED, HOLD_UPDATE)
#: why a run that is NOT parked waits — shown in its status as a hold
#: {by, says}, never stored, no Resume needed: its job may not start before the
#: night quiet window ends (jobs.runner), or its step waits for GPU room
HOLD_QUIET, HOLD_GPU, HOLD_TONIGHT = "quiet", "gpu", "tonight"
WAIT_HOLDS = (HOLD_QUIET, HOLD_GPU)
PAUSED_SAYS = "Paused by you"
#: the isolation was locked before a new step (the page puts "Waiting for you:" in front)
LOCKED_SAYS = "the private session is locked"

STARTED_BY = ("page", "mcp", "tonight")
BUSY_SAYS = "this flow is running already — pause, resume or cancel that run"

#: why a take was skipped (studio_takes.error_class of a skipped take): what
#: feeds it did not finish (its node counts as failed downstream) · the node
#: is locked (its chosen take flows on) · the node left the flow
SKIP_UPSTREAM, SKIP_LOCKED, SKIP_GONE = "upstream", "locked", "gone"
#: skipped at the START of a Run all: the node lacks a required input, or
#: depends on one that does (OWNER FIX 1, S1 review) — said, never a failure
SKIP_NEEDS = "needs"
SKIPPED_SAYS = "Skipped: what feeds it did not finish"
LOCKED_NODE_SAYS = "Locked: it keeps its chosen take"

#: a run only settle_runs may park: unchanged this long (a run that is
#: starting its job has no job id yet)
SETTLE_AFTER_S = 60.0
#: a cancelled run whose job still runs this long after the cancel: its unit
#: is stopped (it did not see the cancel), then its Make jobs are cancelled
CANCEL_GRACE_S = 180.0
#: how far back settle_runs looks for cancelled runs to clean up after
CANCELLED_LOOKBACK_S = 24 * 3600.0


class Refusal(ValueError):
    """A request that does not apply to the run or node as it is (HTTP 409).
    ``code`` names the case for the page."""

    def __init__(self, message: str, code: str = "refused", **extra):
        super().__init__(message)
        self.code = code
        self.extra = extra


class BadTargets(ValueError):
    """Targets (or ``started_by``) the run cannot read (HTTP 422)."""


class BadFlow(ValueError):
    """What a run cannot make, found at its START (:func:`check_flow`): a
    Module node off the palette or not ready here (studio_plan.node_problems)
    or a saved wire that breaks the page's wire rules (studio_plan.
    wire_problems) — HTTP 422. ``problems`` = ``[{edge, node, port, ports,
    rule, says}]``; the message is their ``says``."""

    def __init__(self, problems: list[dict]):
        super().__init__("; ".join(p["says"] for p in problems))
        self.problems = problems


# --- helpers --------------------------------------------------------------------------

def _db(db: Any = None):
    if db is not None:
        return db
    from okuro.extensions.isolation import scoped_db

    return scoped_db()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _loads(value, default):
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _hold(by: str, says: str, of: Optional[str] = None) -> str:
    return _dumps({"by": by, "says": says, "at": _now(), **({"of": of} if of else {})})


def _older_than(stamp, seconds: float, now: Optional[datetime]) -> bool:
    try:
        at = datetime.strptime(str(stamp), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return True
    return ((now or datetime.now(timezone.utc)) - at).total_seconds() >= seconds


def _run_row(row) -> dict:
    out = dict(row)
    out["targets"] = _loads(out.get("targets"), [])
    out["hold"] = _loads(out.get("hold"), None)
    return out


def _take_row(row) -> dict:
    out = dict(row)
    out["asset_ids"] = _loads(out.get("asset_ids"), [])
    out["chosen"] = bool(out.get("chosen"))
    out["locked"] = bool(out.get("locked"))
    out["step"] = int(out.get("step") or 0)
    out["plan"] = _loads(out.get("plan"), None)
    return out


def _node(doc: dict, node_id: str) -> Optional[dict]:
    return next((n for n in doc.get("nodes") or [] if n.get("id") == node_id), None)


def contract(doc: dict):
    """A stored doc read once by the one request builder (media/studio_request):
    a v2 doc checked against the kinds table and translated into the engine's
    own doc (``.engine``) — any other doc IS the engine's (a v1 doc is refused
    where it would run: :func:`start_run`, :func:`estimate`)."""
    from okuro.media import studio_request as SR

    return SR.contract_of(doc)


def engine_doc(doc: dict) -> dict:
    """The engine's own doc of a stored doc (:func:`contract`)."""
    return contract(doc).engine


def _not_old(doc: dict) -> None:
    """:class:`BadFlow` for a doc the old Studio page wrote (Studio S1: kept as
    stored, never migrated, never run): "Made with the old Studio"."""
    from okuro.media import studio_doc
    from okuro.media import studio_request as SR

    if studio_doc.is_old(doc):
        raise BadFlow(SR.refusals(doc, []))


def _int(value) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


# --- what a run reads -----------------------------------------------------------------

def palette(amap: Optional[dict] = None) -> list[dict]:
    """The live Modules as nodes (studio_plan.palette_of) — what GET /api/make
    lists for each: its name (a Module row keeps it as ``label``, the name the
    page shows), its ports, its output, and whether it can run here NOW: Make's
    own rule (make.makes_now) on the scope's cached ability map
    (ai_models.ability_snapshot, built by the scope's Make queue) — a Module
    that map does not list cannot. ``amap`` = that map, when the caller has it."""
    from okuro.ai_models import recipes as R
    from okuro.media import make, picture_in

    if amap is None:
        from okuro.ai_models import ability_snapshot

        amap = ability_snapshot.snapshot(build=make.QUEUE._map)
    from okuro.ai_models.modes import node_word, variants
    from okuro.ai_models.readiness import for_rows

    rows = {r.get("id"): r for r in amap.get("abilities") or []}
    dm = make.data_modules()
    live = R.list_modules(status=R.LIVE)
    # why a Module cannot run is said in the ONE readiness words (ai_models.readiness)
    ready = for_rows(rows.values(), modules={m["id"]: m for m in live},
                     makes=lambda aid, row: make.makes_now(aid, dict(row), dm=dm))
    out = []
    for m in live:
        row = rows.get(m["id"])
        rd = ready.get(m["id"]) or {}
        out.append({"id": m["id"], "name": m.get("name") or m.get("label"),
                    "ports": m.get("ports") or {},
                    "output": (m.get("output") or {}).get("type"),
                    "runnable": bool(row) and rd.get("state") == "ready",
                    "message": rd.get("says") or (row or {}).get("message"),
                    "label": (row or {}).get("label"),
                    "runs": picture_in.module_runs(m),
                    # what it does (Studio's inputs key on it, never on its id)
                    "variants": variants(m.get("modes") or []),
                    # the node it is, by what it does: the page's name in refusals too
                    "node": node_word(m.get("modes") or [])})
    return SP.palette_of(out)


def flow_palette(amap: Optional[dict] = None) -> list[dict]:
    """The palette a Studio FLOW is planned and run with: :func:`palette` plus
    Studio's own nodes and inputs (studio_plan.studio_abilities — Combine,
    Music's Film). Make's chain rule and the reader read :func:`palette`
    alone: neither is a Make Module."""
    return SP.studio_palette(palette() if amap is None else palette(amap))


def _derived_seed(flow_id: str, node_id: str) -> int:
    raw = hashlib.sha256(f"{flow_id}:{node_id}".encode("utf-8")).hexdigest()
    return int(raw[:8], 16)


def seed_for(flow_id: str, node: dict, chosen: Optional[dict]) -> int:
    """The FIXED seed of a node's next take: the seed the flow pins on the node
    (``node.seed``), else its chosen take's seed (the same look on new inputs;
    an unchanged request is then served from Made, module_runner.made_by_request),
    else one derived from the flow and the node (32-bit, stable)."""
    pinned = _int(node.get("seed"))
    if pinned is not None and pinned >= 0:
        return pinned
    if chosen and _int(chosen.get("seed")) is not None:
        return int(chosen["seed"])
    return _derived_seed(flow_id, str(node.get("id")))


def pinned_seed(node: dict) -> Optional[int]:
    """The seed the flow itself pins on the node (it counts in the input hash)."""
    pinned = _int(node.get("seed"))
    return pinned if pinned is not None and pinned >= 0 else None


def results_of(chosen: dict, doc: dict, pal: list[dict]) -> dict:
    """``{node: {asset, media}}`` — what each node's CHOSEN take feeds on (its
    first Made item; the medium its Module puts out)."""
    out: dict = {}
    for node_id, take in chosen.items():
        assets = take.get("asset_ids") or []
        node = _node(doc, node_id)
        if not assets or node is None:
            continue
        out[node_id] = {"asset": assets[0], "media": SP.output_of(pal, node) or "image"}
    return out


def live_version(recipe_id: Optional[str]) -> Optional[int]:
    """The live version of a Recipe now, or None (no live version)."""
    if not recipe_id:
        return None
    from okuro.ai_models import recipes as R

    rec = R.get(str(recipe_id))
    return int(rec["version"]) if rec and rec.get("status") == R.LIVE else None


def text_of(asset_id: str) -> str:
    """A text result's words — what the page read (GET /api/made/{id} text)."""
    from okuro.media.made import get_made

    got = get_made(str(asset_id)) or {}
    return str(got.get("text") or "")


# --- reads ----------------------------------------------------------------------------

def get_run(run_id: str, *, db: Any = None) -> Optional[dict]:
    row = _db(db).fetchone("SELECT * FROM studio_flow_runs WHERE id = ?", (str(run_id),))
    return _run_row(row) if row else None


def takes_of(run_id: str, *, db: Any = None) -> list[dict]:
    """A run's takes in plan order."""
    return [_take_row(r) for r in _db(db).fetchall(
        "SELECT * FROM studio_takes WHERE run_id = ? ORDER BY rowid", (str(run_id),))]


def take(take_id: str, *, db: Any = None) -> Optional[dict]:
    row = _db(db).fetchone("SELECT * FROM studio_takes WHERE id = ?", (str(take_id),))
    return _take_row(row) if row else None


def takes_of_node(flow_id: str, node_id: str, *, db: Any = None) -> list[dict]:
    """Every take of one node, newest first — the node's own takes (step 0:
    a role plan's intermediate steps are not takes of the node)."""
    return [_take_row(r) for r in _db(db).fetchall(
        "SELECT * FROM studio_takes WHERE flow_id = ? AND node_id = ? AND step = 0 "
        "ORDER BY rowid DESC", (str(flow_id), str(node_id)))]


def chosen_takes(flow_id: str, *, db: Any = None) -> dict:
    """``{node: its chosen take}`` of one flow (only a step-0 take is ever chosen)."""
    return {r["node_id"]: _take_row(r) for r in _db(db).fetchall(
        "SELECT * FROM studio_takes WHERE flow_id = ? AND chosen = 1 AND step = 0",
        (str(flow_id),))}


# --- a role plan's steps (S3e) ----------------------------------------------------------------

def set_plan(take_id: str, plan: Optional[dict], *, db: Any = None) -> None:
    """Keep the compiled role plan (and what its read steps answered) on the
    node's step-0 take."""
    _db(db).execute("UPDATE studio_takes SET plan = ? WHERE id = ?",
                    (None if plan is None else _dumps(plan), str(take_id)))


def step_take(run_id: str, node_id: str, step: int, *, db: Any = None) -> Optional[dict]:
    """The take of one intermediate step of a role plan in this run, or None."""
    row = _db(db).fetchone("SELECT * FROM studio_takes WHERE run_id = ? AND node_id = ? "
                           "AND step = ? ORDER BY rowid DESC LIMIT 1",
                           (str(run_id), str(node_id), int(step)))
    return _take_row(row) if row else None


def add_step_take(run_id: str, flow_id: str, node_id: str, step: int, *, db: Any = None) -> dict:
    """A new (planned) take of an intermediate step ``step`` (1..n)."""
    if int(step) < 1:
        raise ValueError("an intermediate step is 1..n (0 is the Maker's own take)")
    tid = str(uuid.uuid4())
    _db(db).execute("INSERT INTO studio_takes (id, run_id, flow_id, node_id, state, step, "
                    "created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (tid, str(run_id), str(flow_id), str(node_id), T_WAITING, int(step), _now()))
    return take(tid, db=db)


def active_run(flow_id: str, *, db: Any = None) -> Optional[dict]:
    """The flow's run that has not ended (one at a time), or None."""
    row = _db(db).fetchone(
        "SELECT * FROM studio_flow_runs WHERE flow_id = ? AND state IN (?, ?, ?) "
        "ORDER BY created_at DESC LIMIT 1", (str(flow_id), *OPEN_RUN))
    return _run_row(row) if row else None


# --- planning a run -------------------------------------------------------------------

def check_targets(doc: dict, targets) -> Any:
    """``"all"`` or the asked Module node ids (in the order asked, once each);
    :class:`BadTargets` for anything else."""
    if targets == "all":
        return "all"
    if not isinstance(targets, list) or not targets \
            or not all(isinstance(t, str) and t for t in targets):
        raise BadTargets('targets is "all" or a list of node ids')
    modules = {n.get("id") for n in doc.get("nodes") or [] if n.get("kind") == "module"}
    unknown = [t for t in targets if t not in modules]
    if unknown:
        raise BadTargets(f"not a Module node of this flow: {', '.join(unknown)}")
    return list(dict.fromkeys(targets))


def plan_of(flow_id: str, doc: dict, targets, *, pal: list[dict],
            db: Any = None) -> tuple[list[str], list[str]]:
    """``(the nodes a run makes in run order, the asked nodes it keeps because
    they are locked)``: the targets and every Module upstream with no chosen
    take (studio_plan.upstream_modules) — less every locked node."""
    chosen = chosen_takes(flow_id, db=db)
    plan = SP.upstream_modules(doc, targets, results=results_of(chosen, doc, pal))
    locked = {n for n, t in chosen.items() if t["locked"]}
    return [n for n in plan if n not in locked], [n for n in plan if n in locked]


def check_flow(doc: dict, targets, plan: list[str], kept: list[str], pal: list[dict], *,
               contract: Any = None, skip=()) -> None:
    """:class:`BadFlow` when a node this run makes or was asked for cannot be
    made here (off the palette, not ready) or a wire into it breaks the page's
    wire rules — checked against the palette the run is made with
    (:func:`palette`), at the START of a run and never at save (the page
    autosaves a flow half drawn). An asked node the plan left out (a wire from
    a gone node, a loop) is checked too: it is never dropped from a run without
    a word; a locked node it keeps is not (it is not made). A node that cannot
    be made is named once, not again for each of its wires. ``contract`` = the
    stored v2 doc read by the request builder (``doc`` is its engine doc): a
    node whose request is REFUSED as drawn (studio_request.refusals — a wire its
    model does not take as it is, no model, a property of a maker's result) is
    named too: the start check against the MODEL (Studio S1 §3) — and one
    that NEEDS an input nothing is connected to (OWNER FIX 1). ``skip`` = the
    nodes a Run all skips for that (:func:`start_run`): not checked."""
    asked = ({n.get("id") for n in doc.get("nodes") or [] if n.get("kind") == "module"}
             if targets == "all" else set(targets))
    nodes = (set(plan) | asked) - set(kept) - set(skip)
    problems = SP.node_problems(doc, pal, nodes)
    if contract is not None and getattr(contract, "v2", False):
        from okuro.media import studio_request as SR

        problems += SR.refusals(contract.doc, nodes - {p["node"] for p in problems}, pal=pal,
                                contract=contract, asked=asked)
    problems += SP.wire_problems(doc, pal, nodes - {p["node"] for p in problems})
    if problems:
        raise BadFlow(problems)


def _flow(flow_id: str, db: Any = None) -> dict:
    from okuro.media import studio_flows

    flow = studio_flows.get(flow_id, db=db)
    if flow is None:
        raise KeyError(flow_id)
    return flow


def fresh_seed(avoid: Optional[int] = None) -> int:
    """A new random 32-bit seed (never ``avoid``, the node's seed until now)."""
    while True:
        seed = secrets.randbits(32)
        if seed != avoid:
            return seed


def _check_new_take(doc: dict, new_take, plan: list[str], chosen: dict) -> list[str]:
    """The nodes that get a NEW take (a fresh seed) in this run. Each is a
    Module node this run makes (a target, or upstream with no chosen take);
    a locked node or one whose seed the flow pins is refused."""
    if new_take is None:
        return []
    if not isinstance(new_take, list) or not all(isinstance(n, str) and n for n in new_take):
        raise BadTargets("new_take is a list of node ids")
    for node_id in new_take:
        node = _node(doc, node_id)
        if node is None or node.get("kind") != "module":
            raise BadTargets(f"not a Module node of this flow: {node_id}")
        if (chosen.get(node_id) or {}).get("locked"):
            raise Refusal(f"{node_id} is locked to its chosen take — unlock it for a new take",
                          code="locked")
        if pinned_seed(node) is not None:
            raise Refusal(f"the flow pins the seed of {node_id} — remove that seed for a new "
                          "take", code="seed_pinned")
        if node_id not in plan:
            raise BadTargets(f"{node_id} is not made by this run — ask for it in targets too")
    return list(dict.fromkeys(new_take))


def start_run(flow_id: str, targets, *, started_by: str = "page", db: Any = None,
              start_job: Optional[Callable] = None, pal: Optional[list] = None,
              new_take: Optional[list] = None) -> dict:
    """Plan a run of ``targets`` and start its ``studio_flow`` job (inside the
    scope this is called in — jobs.runner stamps the isolation into its args).
    ``new_take`` = nodes of the run that get a NEW take: a fresh seed, kept on
    the take (a plain re-run keeps a node's stored seed). The run's status.
    KeyError: no such flow here · BadTargets · Refusal: a run of this flow
    has not ended (``busy``), nothing is left to make (every node asked for
    is locked: ``nothing_to_run``), a new take of a locked node (``locked``)
    or of one whose seed the flow pins (``seed_pinned``) · BadFlow: a node of
    the run cannot be made here, or a wire breaks the page's wire rules
    (:func:`check_flow`)."""
    if started_by not in STARTED_BY:
        raise BadTargets(f"started_by is one of {', '.join(STARTED_BY)}")
    flow = _flow(flow_id, db)
    _not_old(flow["doc"])
    c = contract(flow["doc"])
    doc = c.engine
    targets = check_targets(doc, targets)
    busy = active_run(flow_id, db=db)
    if busy is not None:
        raise Refusal(BUSY_SAYS, code="busy", run=busy["id"])
    pal = flow_palette() if pal is None else pal
    plan, kept = plan_of(flow_id, doc, targets, pal=pal, db=db)
    # OWNER FIX 1: a node that needs an input never starts. Run all skips it and
    # what depends on it, and says so on each take; a Run of nodes is refused
    from okuro.media import studio_request as SR

    skip = SR.needs_skips(c, plan) if targets == "all" else {}
    check_flow(doc, targets, plan, kept, pal, contract=c, skip=skip)
    if skip and all(n in skip for n in plan):
        raise BadFlow(SR.refusals(c.doc, plan, pal=pal, contract=c, asked=plan))
    chosen = chosen_takes(flow_id, db=db)
    fresh = _check_new_take(doc, new_take, [n for n in plan if n not in skip], chosen)
    if not plan:
        if not kept:
            raise BadTargets("the flow has no Module node to run")
        raise Refusal("nothing to run: every node asked for is locked", code="nothing_to_run")
    d = _db(db)
    run_id, now = str(uuid.uuid4()), _now()
    try:
        # the run and its takes in one transaction; the store's unique index
        # (one open run per flow) settles two starts that both passed the check
        with d.write():
            d.execute(
                "INSERT INTO studio_flow_runs (id, flow_id, flow_version, targets, state, "
                "started_by, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, flow_id, int(flow["version"]), _dumps(targets), WAITING, started_by,
                 now, now))
            for node_id in plan:
                if node_id in skip:
                    # skipped at the start, with why (OWNER FIX 1): never made, never a failure
                    d.execute(
                        "INSERT INTO studio_takes (id, run_id, flow_id, node_id, state, error, "
                        "error_class, created_at, finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (str(uuid.uuid4()), run_id, flow_id, node_id, T_SKIPPED, skip[node_id],
                         SKIP_NEEDS, now, now))
                    continue
                # a new take carries its fresh seed from the plan on; any other
                # take gets the node's seed when it is made (seed_for)
                seed = fresh_seed(_int((chosen.get(node_id) or {}).get("seed"))) \
                    if node_id in fresh else None
                d.execute(
                    "INSERT INTO studio_takes (id, run_id, flow_id, node_id, state, seed, "
                    "created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (str(uuid.uuid4()), run_id, flow_id, node_id, T_WAITING, seed, now))
    except sqlite3.IntegrityError:
        busy = active_run(flow_id, db=db)
        raise Refusal(BUSY_SAYS, code="busy", run=busy["id"] if busy else None) from None
    if start_job is None:
        from okuro import jobs

        start_job = jobs.start
    try:
        # Run tonight (owner 2026-11-24): the job waits for the night rule's start
        later = {"not_before": tonight_start()} if started_by == "tonight" else {}
        job_id = start_job("studio_flow", {"run": run_id}, **later)
    except Exception as exc:  # noqa: BLE001 — the run says why it never started
        d.execute("UPDATE studio_takes SET state = ?, finished_at = ? WHERE run_id = ? "
                  "AND state = ?", (T_CANCELLED, now, run_id, T_WAITING))
        d.execute("UPDATE studio_flow_runs SET state = ?, finished_at = ?, updated_at = ? "
                  "WHERE id = ?", (FAILED, _now(), _now(), run_id))
        raise Refusal(f"the run could not start: {exc}", code="not_started", run=run_id) from exc
    d.execute("UPDATE studio_flow_runs SET job_id = ?, updated_at = ? WHERE id = ?",
              (job_id, _now(), run_id))
    return status(run_id, db=db)


def new_take(flow_id: str, node_id: str, *, started_by: str = "page", db: Any = None,
             start_job: Optional[Callable] = None, pal: Optional[list] = None) -> dict:
    """A NEW take of one node: a run of that node alone whose take gets a
    fresh seed the server chooses. Refused like :func:`start_run` (``busy``,
    ``locked``, ``seed_pinned``; BadTargets for a node that is not a Module
    node of the flow)."""
    return start_run(flow_id, [node_id], started_by=started_by, db=db, start_job=start_job,
                     pal=pal, new_take=[node_id])


#: how many past runs GET /runs lists
RECENT_MAX = 10


def runs_of(flow_id: str, *, db: Any = None, **status_kw) -> dict:
    """GET /runs of a flow — how a reopened page finds its run: ``{active:
    <status of the run that has not ended> | None, recent: [{run, state,
    started_at, finished_at}]}`` (the flow's last :data:`RECENT_MAX` runs,
    newest first, the active one included). KeyError: no such flow here."""
    _flow(flow_id, db)
    busy = active_run(flow_id, db=db)
    rows = _db(db).fetchall(
        "SELECT id, state, created_at, finished_at FROM studio_flow_runs WHERE flow_id = ? "
        "ORDER BY created_at DESC, rowid DESC LIMIT ?", (str(flow_id), RECENT_MAX))
    return {"active": status(busy["id"], db=db, **status_kw) if busy else None,
            "recent": [{"run": r["id"], "state": r["state"], "started_at": r["created_at"],
                        "finished_at": r["finished_at"]} for r in rows]}


class MakeTimes:
    """Make's own measured times for one node — what :func:`estimate` reads
    (a test passes its own). ``amap`` = the scope's ability map. Studio keeps
    no copy of Make's rules: the engine (make.estimate_engine), the work
    (make.estimate) and the load (make.load_for) are Make's answers."""

    def __init__(self, amap: dict):
        self.amap = amap

    def engine(self, module: str, quality: str, pinned: Optional[str]) -> Optional[str]:
        """The engine the node runs on: the one it pins, else the one Make
        times for its quality (None: it cannot run here)."""
        from okuro.media import make

        if pinned:
            return pinned
        try:
            return make.estimate_engine(module, quality, self.amap)
        except (make.NotReady, KeyError):
            return None

    def work(self, module: str, quality: str, *, settings: Optional[dict], words: str,
             engine: Optional[str]) -> Optional[dict]:
        from okuro.media import make

        return make.estimate(module, quality, amap=self.amap, settings=settings, words=words,
                             engine=engine)

    def load(self, module: str, engine: str) -> Optional[dict]:
        """The load a make on ``engine`` pays if it starts now (make.load_for:
        nothing to load / the measured load); None = never measured."""
        from okuro.media import make

        return make.load_for(module, engine)

    def read(self, kind: str) -> Optional[dict]:
        """A role plan's read step: the reader's measured time for a ``kind``
        Thing (studio_roles.read_estimate); None = never timed."""
        from okuro.media import studio_roles as RO

        return RO.read_estimate(kind)

    def plan(self, request: dict) -> dict:
        """A role Maker's plan (use_as_compile.compile_roles — the compile the
        run makes; pure, through the scope's ability snapshot)."""
        from okuro.media.use_as_compile import compile_roles

        return compile_roles(**request)


#: what an estimate says when a node's model must load and its load time
#: was never measured here
FIRST_USE_SAYS = "may take longer on first use"


#: what a role Maker's estimate says when its plan cannot be made yet
PLAN_WAITS_SAYS = "its plan is made once its sources are read"


def _step_time(times, module: str, quality: str, engine_pin: Optional[str], *,
               settings: Optional[dict], words: str, used: set) -> dict:
    """One Make step's ``{seconds, basis, load_s, first_use}``: Make's measured
    work on the engine it runs on, plus the load Make says it pays now unless
    an earlier step of the run used that engine (``used`` grows)."""
    est, load_s, first_use = None, None, False
    try:
        engine = times.engine(module, quality, engine_pin)
        est = times.work(module, quality, settings=settings or None, words=words,
                         engine=engine)
        if engine and engine not in used:
            load = times.load(module, engine)
            if load is None:
                first_use = True
            else:
                load_s = load.get("seconds") or None       # 0: nothing to load
        used.add(engine)
    except Exception as exc:  # noqa: BLE001 — unknown, never invented
        log.debug("studio estimate of %s failed: %s", module, exc)
    return {"seconds": est.get("seconds") if est else None,
            "basis": est.get("basis") if est else None, "load_s": load_s,
            "first_use": first_use}


def _role_steps(times, req: dict, node: dict, used: set) -> Optional[list[dict]]:
    """A role Maker's planned steps (its request's plan, studio_request.build:
    the compile the run makes), each timed — read steps by the reader's
    measured time (none for a source whose main reading is stored), Make steps
    as :func:`_step_time` — or None when the plan cannot be made now (a
    source's reading is not there, the compile says no)."""
    if not req.get("plan") or req.get("refused") or req.get("waiting"):
        return None
    roles = (req.get("request") or {}).get("roles") or []
    quality = node.get("quality") or "quick"
    out = []
    for s in req["plan"]:
        if s.get("module") == "read":
            inp = (s.get("inputs") or [{}])[0]
            i = (inp.get("from") or {}).get("role")
            src = (roles[i].get("from") or {}) if isinstance(i, int) and 0 <= i < len(roles) \
                else {}
            if src.get("reading") and not inp.get("focus"):
                t = {"seconds": 0.0, "basis": "stored", "load_s": None, "first_use": False}
            else:
                from okuro.media.studio_reader import PICTURE   # a role's picture

                got_r = times.read(PICTURE)
                t = {"seconds": (got_r or {}).get("seconds"),
                     "basis": (got_r or {}).get("basis"), "load_s": None, "first_use": False}
        else:
            t = _step_time(times, s.get("module"), quality, s.get("engine"), settings=None,
                           words=s.get("words") or "", used=used)
        out.append({"step": s.get("step"), "module": s.get("module"), **t})
    return out


def estimate(flow_id: str, targets, *, db: Any = None, pal: Optional[list] = None,
             amap: Optional[dict] = None, times: Optional[Any] = None) -> dict:
    """How long a run of ``targets`` takes — ``{seconds | None, first_use,
    per_node: [{node, seconds, basis, load_s, first_use, steps?}]}``: per node,
    Make's own measured time of the work (one after another, on the engine the
    node runs on) and, unless an earlier node or step of this run used that
    model, the load Make says it pays now (make.load_for: none when it is
    loaded or loads nothing here, else its MEASURED load ``load_s``) — or
    ``first_use`` true when that load was never measured (:data:`FIRST_USE_SAYS`;
    counted as 0). A Maker with ROLE edges is timed by EVERY step of its plan
    (``steps``: each read step by the reader's measured time, each Make step
    as a node); a plan that cannot be made yet says so (``says``,
    :data:`PLAN_WAITS_SAYS`) and is unknown. ``seconds`` = work + measured
    loads; None when any node's or step's work was never measured. Nothing is
    invented and nothing is queued; a model another node of the run pushes out
    of memory is not counted."""
    from okuro.media import studio_request as SR

    flow = _flow(flow_id, db)
    _not_old(flow["doc"])
    c = contract(flow["doc"])
    doc = c.engine
    targets = check_targets(doc, targets)
    pal = flow_palette() if pal is None else pal
    plan, _ = plan_of(flow_id, doc, targets, pal=pal, db=db)
    chosen = chosen_takes(flow_id, db=db)
    results = results_of(chosen, doc, pal)
    if times is None:
        if amap is None:
            # the scope's cached ability-map snapshot (S3c: ~0.9 s per live
            # build on the host), built by the scope's own Make queue — never a
            # live ability_map() of its own
            from okuro.ai_models import ability_snapshot
            from okuro.media import make

            amap = ability_snapshot.snapshot(build=make.QUEUE._map)
        times = MakeTimes(amap)
    per_node, total, known, used = [], 0.0, True, set()
    for node_id in plan:
        node = _node(doc, node_id) or {}
        # THE request of the node (studio_request.build): its plan is what the run
        # compiles, its body what the run sends — timed, never queued
        req = SR.build(c.doc, node_id, results=results, pal=pal, contract=c,
                       read_text=text_of, compile_fn=times.plan)
        if req["path"] == "role":
            steps = _role_steps(times, req, node, used)
            if steps is None:
                entry = {"node": node_id, "seconds": None, "basis": None, "load_s": None,
                         "first_use": False, "steps": None, "says": PLAN_WAITS_SAYS}
            else:
                secs = [t["seconds"] for t in steps]
                loads = [t["load_s"] for t in steps if t["load_s"]]
                bases = {t["basis"] for t in steps if t["basis"] not in (None, "stored")}
                entry = {"node": node_id,
                         "seconds": (round(sum(secs), 1) if all(x is not None for x in secs)
                                     else None),
                         "basis": next(iter(bases)) if len(bases) == 1 else
                         ("past" if not bases else "mixed"),
                         "load_s": round(sum(loads), 1) if loads else None,
                         "first_use": any(t["first_use"] for t in steps), "steps": steps}
        else:
            body = req["body"] or {}
            pinned = node.get("engine") if isinstance(node.get("engine"), str) else None
            entry = {"node": node_id,
                     **_step_time(times, node.get("module"), node.get("quality") or "quick",
                                  pinned, settings=body.get("settings"), words=req["words"],
                                  used=used)}
        per_node.append(entry)
        if entry["seconds"] is None:
            known = False
        else:
            total += float(entry["seconds"]) + float(entry["load_s"] or 0.0)
    return {"seconds": round(total, 1) if known and per_node else None,
            "first_use": any(n["first_use"] for n in per_node), "per_node": per_node}


# --- what the run's job writes ----------------------------------------------------------

def begin(run_id: str, *, db: Any = None) -> bool:
    """The run's job takes it up: running — unless it is held (parked) or ended."""
    cur = _db(db).execute(
        "UPDATE studio_flow_runs SET state = ?, updated_at = ? WHERE id = ? AND hold IS NULL "
        "AND state IN (?, ?)", (RUNNING, _now(), str(run_id), WAITING, RUNNING))
    return bool(cur.rowcount)


def failed_nodes(takes: list[dict]) -> set:
    """The nodes whose take in this run feeds nothing on: failed, cancelled, or
    skipped because what fed it did not finish (a locked node is not one).
    Only a node's own take counts (step 0): a role plan's step that fails
    fails its Maker's take; one closed because its Maker ended says nothing
    new (S3e review R2)."""
    return {t["node_id"] for t in takes
            if not t.get("step")
            and (t["state"] in (T_FAILED, T_CANCELLED)
                 or (t["state"] == T_SKIPPED and t.get("error_class") == SKIP_UPSTREAM))}


def _open(takes: list[dict]) -> list[dict]:
    """The takes still to make: a node's own take, and a role plan's step
    only while its Maker's take is still open (a step cannot outlive it)."""
    makers = {t["node_id"] for t in takes if not t.get("step") and t["state"] in OPEN_TAKES}
    return [t for t in takes if t["state"] in OPEN_TAKES
            and (not t.get("step") or t["node_id"] in makers)]


def _unsettled(takes: list[dict]) -> list[dict]:
    """Made takes that are not settled yet (Character I): their same-person
    check is still to come, or it waits for the person (Make again / Keep it
    anyway) — a run holding one is never finished; its job checks it."""
    from okuro.media.studio_identity import T_CHECKING, T_DIFFERENT, take_rec

    return [t for t in takes if t["state"] == T_DONE
            and (take_rec(t) or {}).get("state") in (T_CHECKING, T_DIFFERENT)]


def finish(run_id: str, *, db: Any = None) -> Optional[str]:
    """Every take settled: the run is done — or failed when a node failed (or
    was skipped for it). Never over a hold or a cancel. The state written, or
    None when steps are still open (or a made take's same-person check is
    still to come or waits for the person) or the run is not the job's to
    finish."""
    takes = takes_of(run_id, db=db)
    if _open(takes) or _unsettled(takes):
        return None
    state = FAILED if failed_nodes(takes) else DONE
    cur = _db(db).execute(
        "UPDATE studio_flow_runs SET state = ?, finished_at = ?, updated_at = ? WHERE id = ? "
        "AND hold IS NULL AND state IN (?, ?)", (state, _now(), _now(), str(run_id), WAITING,
                                                 RUNNING))
    return state if cur.rowcount else None


def park(run_id: str, by: str, says: str, *, of: Optional[str] = None, db: Any = None) -> bool:
    """PARKED with a hold ``by`` that says why — never over another hold, a
    cancel or an ended run. ``of`` names what parked it when the page or the
    job must tell (``facts``: Film plan A3's fact check; ``identity``:
    Character I's same-person check; never shown — the page reads exactly
    {by, says})."""
    if by not in HOLDS:
        raise ValueError(f"a hold is by one of {', '.join(HOLDS)}")
    cur = _db(db).execute(
        "UPDATE studio_flow_runs SET state = ?, hold = ?, updated_at = ? WHERE id = ? "
        "AND hold IS NULL AND state IN (?, ?, ?)",
        (PARKED, _hold(by, says, of), _now(), str(run_id), *OPEN_RUN))
    return bool(cur.rowcount)


def take_submitted(take_id: str, make_job_id: str, *, seed: int, input_hash: str,
                   db: Any = None) -> bool:
    """A planned take is in Make now. False when it is no longer planned (the
    run was cancelled meanwhile): the caller cancels that Make job."""
    cur = _db(db).execute(
        "UPDATE studio_takes SET state = ?, make_job_id = ?, seed = ?, input_hash = ?, "
        "error = NULL, error_class = NULL WHERE id = ? AND state = ?",
        (T_SUBMITTED, make_job_id, int(seed), input_hash, str(take_id), T_WAITING))
    return bool(cur.rowcount)


def take_done(take_id: str, *, asset_ids: list[str], engine: Optional[str] = None,
              recipe_id: Optional[str] = None, recipe_version: Optional[int] = None,
              db: Any = None) -> bool:
    """A take made its results: kept, and CHOSEN for its node (it flows
    downstream) — unless the node is locked meanwhile (its locked take stays)."""
    d = _db(db)
    cur = d.execute(
        "UPDATE studio_takes SET state = ?, asset_ids = ?, engine = ?, recipe_id = ?, "
        "recipe_version = ?, error = NULL, error_class = NULL, finished_at = ? "
        "WHERE id = ? AND state = ?",
        (T_DONE, _dumps(list(asset_ids)), engine, recipe_id,
         None if recipe_version is None else int(recipe_version), _now(), str(take_id),
         T_SUBMITTED))
    if not cur.rowcount:
        return False
    t = take(take_id, db=d)
    if t["step"]:
        return True                     # an intermediate step: never the node's take
    d.execute(
        "UPDATE studio_takes SET chosen = CASE WHEN id = ? THEN 1 ELSE 0 END "
        "WHERE flow_id = ? AND node_id = ? AND step = 0 AND NOT EXISTS (SELECT 1 "
        "FROM studio_takes l WHERE l.flow_id = ? AND l.node_id = ? AND l.locked = 1)",
        (t["id"], t["flow_id"], t["node_id"], t["flow_id"], t["node_id"]))
    return True


def _end_take(take_id: str, state: str, error: Optional[str], error_class: Optional[str],
              *, from_states: tuple, db: Any = None) -> bool:
    cur = _db(db).execute(
        "UPDATE studio_takes SET state = ?, error = ?, error_class = ?, finished_at = ? "
        "WHERE id = ? AND state IN (" + ",".join("?" * len(from_states)) + ")",
        (state, None if error is None else str(error)[:2000], error_class, _now(),
         str(take_id), *from_states))
    if cur.rowcount:
        t = take(take_id, db=db)
        if t is not None and not t["step"]:
            close_steps(t["run_id"], t["node_id"], db=db)
    return bool(cur.rowcount)


#: a role plan's step closed because its Maker's take ended (skipped, failed,
#: cancelled) — it is never made, and it never holds the run open
STEP_CLOSED = "its Maker did not go on, so this step was not made"


def close_steps(run_id: str, node_id: str, *, db: Any = None) -> int:
    """Close the open intermediate steps of one Maker in one run (S3e review
    R2: a step left waiting — a GPU-wait requeue, a Pause's withdraw — used
    to outlive its Maker's take, so the run could never finish). Returns how
    many. A step in Make cannot be open here: the job ends a Maker's take only
    while nothing is in flight."""
    cur = _db(db).execute(
        "UPDATE studio_takes SET state = ?, error = ?, finished_at = ? WHERE run_id = ? "
        "AND node_id = ? AND step > 0 AND state IN (?, ?)",
        (T_CANCELLED, STEP_CLOSED, _now(), str(run_id), str(node_id), *OPEN_TAKES))
    return int(cur.rowcount or 0)


def take_failed(take_id: str, error: str, error_class: Optional[str] = None, *,
                db: Any = None) -> bool:
    return _end_take(take_id, T_FAILED, error, error_class, from_states=OPEN_TAKES, db=db)


def take_skipped(take_id: str, why: str, reason: str, *, db: Any = None) -> bool:
    """Skipped, ``reason`` one of SKIP_UPSTREAM / SKIP_LOCKED / SKIP_GONE."""
    return _end_take(take_id, T_SKIPPED, why, reason, from_states=(T_WAITING,), db=db)


def take_cancelled(take_id: str, why: str = "Stopped", *, db: Any = None) -> bool:
    return _end_take(take_id, T_CANCELLED, why, None, from_states=OPEN_TAKES, db=db)


def take_requeued(take_id: str, why: Optional[str] = None, *, db: Any = None) -> bool:
    """Back to planned (a GPU wait, a withdrawn Make job): made again later."""
    cur = _db(db).execute(
        "UPDATE studio_takes SET state = ?, make_job_id = NULL, error = ? WHERE id = ? "
        "AND state = ?", (T_WAITING, why, str(take_id), T_SUBMITTED))
    return bool(cur.rowcount)


def reset_gone(run_id: str, *, standing: Callable[[str], str], cancel: Optional[Callable] = None,
               db: Any = None) -> int:
    """Takes in Make whose Make job is neither live nor made (failed or lost
    with a process that ended) go back to planned, so this job makes them; an
    ORPHAN (its process gone, still waiting or running) is cancelled first
    when ``cancel`` is given. Returns how many."""
    from okuro.media import make

    n = 0
    for t in takes_of(run_id, db=db):
        if t["state"] != T_SUBMITTED or not t.get("make_job_id"):
            continue
        got = standing(t["make_job_id"])
        if got in (make.LIVE_JOB, make.DONE):
            continue
        if got == make.ORPHAN:
            if cancel is None:
                continue                 # the API's own resume loop takes it over
            try:
                cancel(t["make_job_id"])
            except Exception as exc:  # noqa: BLE001 — made again anyway
                log.debug("orphan Make job %s not cancelled: %s", t["make_job_id"], exc)
        n += int(take_requeued(t["id"], "its Make job ended with an earlier process", db=db))
    return n


# --- status -----------------------------------------------------------------------------

#: the job id a step made on the CPU by the run's own job carries (Combine) — it
#: is in no Make line, so a job that ended while it was made has it made again
#: (reset_gone: make.job_standing answers "gone")
CPU_JOB = "cpu:"
#: what such a step says while it is made
CPU_SAYS = "Combining on the processor"


def node_run(t: dict, *, queue=None, gpu_waits: Optional[list] = None) -> dict:
    """One node's run, as the canvas draws it — ``{state, job, pct, message,
    error, take, asset_ids}``; a take in Make reads its Make job (one waiting
    for GPU room adds its ``gpu_wait`` to ``gpu_waits``)."""
    out = {"state": t["state"], "job": t.get("make_job_id"), "pct": None, "message": None,
           "error": t.get("error"), "take": t["id"], "asset_ids": list(t.get("asset_ids") or [])}
    st = t["state"]
    if st == T_WAITING:
        out.update(message=t.get("error") or "Waiting its turn", error=None)
    elif st == T_SUBMITTED and str(t.get("make_job_id") or "").startswith(CPU_JOB):
        out.update(state=RUNNING, message=CPU_SAYS)   # made by the run's own job, never in Make
    elif st == T_SUBMITTED:
        out.update(state=RUNNING, message="In Make")
        job = None
        try:
            from okuro.media import make

            job = (queue or make.QUEUE).get(t["make_job_id"]) if t.get("make_job_id") else None
        except Exception as exc:  # noqa: BLE001 — the bar only misses its detail
            log.debug("studio node run: Make job %s not read: %s", t.get("make_job_id"), exc)
        if job is not None:
            out.update(state=WAITING if job.state == "waiting" else RUNNING, pct=job.pct,
                       message=job.message)
            wait = getattr(job, "gpu_wait", None)
            if job.state == "waiting" and isinstance(wait, dict) and gpu_waits is not None:
                gpu_waits.append(wait)
    elif st == T_DONE:
        out["message"] = "Made"
    elif st == T_SKIPPED:
        out.update(message=t.get("error") or SKIPPED_SAYS, error=None)
    elif st == T_CANCELLED:
        out.update(message=t.get("error") or "Stopped", error=None)
    return out


def quiet_says() -> str:
    """Why a run whose job may not start yet waits, in plain words."""
    from okuro.jobs.runner import QUIET_END

    return f"Waiting for the night quiet window to end ({QUIET_END[0]:02d}:{QUIET_END[1]:02d})"


def gpu_says(wait: dict) -> str:
    """Why a run whose step waits for GPU room waits — the card by its name
    (conventions.gpus). The room it needs stays in the node's Make message."""
    from okuro.notify.vocab import gpu_name

    gpu = wait.get("gpu")
    return f"Waiting for room on {gpu_name(gpu)}" if gpu is not None else "Waiting for GPU room"


def shown_hold(hold: Optional[dict]) -> Optional[dict]:
    """A hold as the page reads it: exactly ``{by, says}``."""
    return {"by": hold.get("by"), "says": hold.get("says")} if isinstance(hold, dict) else None


def tonight_start(now: Optional[float] = None, conv: Optional[dict] = None) -> float:
    """When a "Run tonight" run starts (owner 2026-11-24, A: "01:30"): the
    start of okuro's GPU night rule (``gpu.policy`` night start, default
    01:30, in its zone) — ONE home for "the night", so the hour follows that
    config. Pressed while the night rule is already on: now."""
    from datetime import timedelta

    from okuro.inference import gpu_policy as GP

    cfg = GP.policy_config(conv)
    start, end = cfg["night"] or (GP._hhmm(None, GP.NIGHT_START), GP._hhmm(None, GP.NIGHT_END))
    t = time.time() if now is None else float(now)
    zone = None
    if cfg.get("tz"):
        try:
            from zoneinfo import ZoneInfo

            zone = ZoneInfo(cfg["tz"])
        except Exception:  # noqa: BLE001 — an unknown zone: the system's own
            zone = None
    local = datetime.fromtimestamp(t, zone) if zone else datetime.fromtimestamp(t).astimezone()
    if GP.in_window((local.hour, local.minute), start, end):
        return t
    at = local.replace(hour=start[0], minute=start[1], second=0, microsecond=0)
    if at <= local:
        at += timedelta(days=1)
    return at.timestamp()


def tonight_says(at: float) -> str:
    """Why a "Run tonight" run waits, in plain words."""
    return f"starts tonight at {datetime.fromtimestamp(float(at)).astimezone().strftime('%H:%M')}"


def _waits_for_quiet(job: Optional[dict], now: Optional[float] = None) -> bool:
    """The run's job waits to START because of the quiet window (jobs.runner:
    no job starts 03:30–06:30)."""
    import time as _time

    from okuro.jobs.runner import in_quiet_window
    from okuro.jobs.store import PENDING as JOB_PENDING

    if not job or job.get("state") not in JOB_PENDING:
        return False
    return in_quiet_window(_time.time() if now is None else now) \
        or str(job.get("reason") or "").startswith("quiet window")


def wait_hold(run: dict, gpu_waits: list, *, job_of: Optional[Callable] = None,
              now: Optional[float] = None) -> Optional[dict]:
    """Why a run that is NOT parked waits, as a hold ``{by, says}`` — shown,
    never stored (the run goes on by itself, no Resume): ``quiet`` (its job
    may not start before the quiet window ends), ``gpu`` (its step waits in
    Make for room on a card). None when it does not wait."""
    if run.get("hold") or run["state"] not in (WAITING, RUNNING):
        return None
    job = _job_row(run.get("job_id"), job_of)
    due = float((job or {}).get("not_before") or 0)
    if run.get("started_by") == "tonight" and due > (time.time() if now is None else now):
        return {"by": HOLD_TONIGHT, "says": tonight_says(due)}
    if _waits_for_quiet(job, now):
        return {"by": HOLD_QUIET, "says": quiet_says()}
    if gpu_waits:
        return {"by": HOLD_GPU, "says": gpu_says(gpu_waits[0])}
    return None


def status(run_id: str, *, db: Any = None, queue=None, with_stale: bool = True,
           pal: Optional[list] = None, read_text: Optional[Callable] = None,
           live: Optional[Callable] = None, job_of: Optional[Callable] = None,
           now: Optional[float] = None) -> Optional[dict]:
    """GET /runs/{run}: the run and ``nodes {node: node_run + chosen, locked,
    stale, stale_why}`` — its planned nodes, and the asked nodes it kept
    because they are locked. None for no such run here."""
    run = get_run(run_id, db=db)
    if run is None:
        return None
    gpu_waits: list = []
    takes = takes_of(run_id, db=db)
    nodes: dict = {}
    for t in takes:
        if t["step"] == 0:
            nodes[t["node_id"]] = node_run(t, queue=queue, gpu_waits=gpu_waits)
            facts = _facts_of(t)
            if facts:
                nodes[t["node_id"]]["facts"] = facts    # Film plan A3: its fact check
            same = _identity_in(takes, t["node_id"])
            if same:
                nodes[t["node_id"]]["identity"] = same  # Character I: its same-person check
            steps = steps_of(t, [x for x in takes if x["node_id"] == t["node_id"] and x["step"]],
                             queue=queue, gpu_waits=gpu_waits)
            if steps is not None:
                nodes[t["node_id"]]["steps"] = steps
                _plan_progress(nodes[t["node_id"]], t, steps)
    chosen = chosen_takes(run["flow_id"], db=db)
    from okuro.media import studio_flows

    flow = studio_flows.get(run["flow_id"], db=db)
    stored = (flow or {}).get("doc") or {"nodes": [], "edges": []}
    doc = engine_doc(stored)
    asked = ([n.get("id") for n in doc.get("nodes") or [] if n.get("kind") == "module"]
             if run["targets"] == "all" else list(run["targets"] or []))
    for node_id in asked:
        t = chosen.get(node_id)
        if node_id not in nodes and t is not None and t["locked"]:
            nodes[node_id] = {"state": "locked", "job": t.get("make_job_id"), "pct": None,
                              "message": LOCKED_NODE_SAYS, "error": None, "take": t["id"],
                              "asset_ids": list(t.get("asset_ids") or [])}
    if with_stale and flow is not None and nodes:
        pal = flow_palette() if pal is None else pal
    for node_id, n in nodes.items():
        t = chosen.get(node_id)
        n["chosen"] = t["id"] if t else None
        n["locked"] = bool(t and t["locked"])
        n["stale"], n["stale_why"] = (False, None)
        if with_stale and flow is not None and t is not None and n["take"] == t["id"]:
            n["stale"], n["stale_why"] = stale_of(t, stored, pal=pal, chosen=chosen,
                                                  read_text=read_text, live=live)
    hold = shown_hold(run["hold"]) or wait_hold(run, gpu_waits, job_of=job_of, now=now)
    return {"id": run["id"], "flow_id": run["flow_id"], "flow_version": run["flow_version"],
            "targets": run["targets"], "state": run["state"], "hold": hold,
            "job_id": run.get("job_id"), "started_by": run.get("started_by"),
            "created_at": run.get("created_at"), "updated_at": run.get("updated_at"),
            "finished_at": run.get("finished_at"), "nodes": nodes}


#: a role plan's read step, as a step state
_READ_STATE = {"waiting": WAITING, "reading": RUNNING, "done": T_DONE, "failed": T_FAILED,
               "refused": T_FAILED}


def steps_of(t0: dict, inter: list[dict], *, queue=None,
             gpu_waits: Optional[list] = None) -> Optional[list]:
    """The steps of a Maker whose role plan has more than one step —
    ``[{step, module, state, take?}]`` in plan order (``step`` = the plan's
    step number; the Maker's own step is last and its take is the node's) —
    or None (no plan, or one step)."""
    rec = t0.get("plan") or {}
    plan = rec.get("plan") or []
    if len(plan) <= 1:
        return None
    reads = rec.get("reads") or {}
    by_step = {t["step"]: t for t in inter}
    out = []
    for s in plan:
        n = int(s["step"])
        if s.get("module") == "read":
            r = reads.get(str(n)) or {}
            out.append({"step": n, "module": "read",
                        "state": _READ_STATE.get(r.get("state"), WAITING)})
        elif s is plan[-1]:
            st = node_run(t0, queue=queue)["state"]
            out.append({"step": n, "module": s.get("module"), "state": st, "take": t0["id"]})
        else:
            tk = by_step.get(n)
            st = node_run(tk, queue=queue, gpu_waits=gpu_waits)["state"] if tk else WAITING
            out.append({"step": n, "module": s.get("module"), "state": st,
                        **({"take": tk["id"]} if tk else {})})
    return out


def _plan_progress(n: dict, t0: dict, steps: list) -> None:
    """A Maker whose plan is under way says which step it is on."""
    if t0["state"] != T_WAITING or not any(x["state"] != WAITING for x in steps[:-1]):
        return
    if any(x["state"] in (T_FAILED, T_CANCELLED) for x in steps[:-1]):
        return
    k = next((x for x in steps if x["state"] != T_DONE), steps[-1])
    note = next((s.get("note") for s in (t0.get("plan") or {}).get("plan") or []
                 if int(s["step"]) == k["step"]), None)
    n.update(state=RUNNING, message=f"Step {k['step']} of {len(steps)}"
             + (f": {note}" if note else ""))


STALE_INPUTS = "its words, settings or the takes it was made from changed"
STALE_MISSING = "what it needs is not all there now"
STALE_GONE = "the node is no longer in the flow"
STALE_RECIPE = "its Recipe has another live version now"


def node_knobs(node: dict) -> dict:
    """The knobs a node pins (``node.settings``, Film plan A2: a shot's clip
    sets the clip Module's length knob) — plain values only; a port's file
    is never one of them."""
    got = node.get("settings")
    if not isinstance(got, dict):
        return {}
    return {str(k): v for k, v in got.items() if isinstance(v, (bool, int, float, str))}


def maker_body(doc: dict, pal: list[dict], node_id: str, read_text: Callable[[str], str],
               results: dict, *, reading: Optional[Callable[..., Optional[dict]]] = None,
               strict: bool = True) -> dict:
    """A plain Maker's request (studio_plan.submit_body) — with the engine the
    node pins (``node.engine``, S3e), when it pins one, its pinned knobs
    (``node.settings``; a port's file wins over a knob of the same name) and
    its camera (``node.camera``, camera v1) — Film plan A2. The properties he
    typed himself into it (studio_roles.OWN, owner G2 "A") follow its words, a
    line each, as on the role path (point 5d: every Maker that takes words):
    ``reading(asset=, text=, lens=)`` answers their readings (default: stored
    ones only); studio_roles.ReadingWait while one is read, PropertyNotFound
    when okuro found none. ``strict=False``: a required port that holds nothing
    yet is left out, never refused (studio_plan.submit_body)."""
    from okuro.media import studio_roles as RO

    body = SP.submit_body(doc, pal, node_id, read_text, results=results, strict=strict)
    own = RO.own_edges(doc, node_id)
    if own:
        lines = RO.own_lines(doc, own, reading or (
            lambda asset=None, text=None, lens=None: RO.stored_reading(asset, text, lens=lens)))
        if lines is None:
            raise RO.ReadingWait(node_id)
        words = "\n".join(w for w in (body.get("words") or "", *lines) if w)
        body = {**body, "words": words}
    return with_node_parts(body, _node(doc, node_id) or {})


def node_parts(node: dict) -> dict:
    """What a node adds to its own request WHICHEVER path makes it (the plain
    path's submit_body, or the role path's compiled Maker step): its pinned
    knobs (``node.settings``) and its camera (``node.camera``) — only those it
    has. The role hash counts them (studio_roles.role_hash ``parts``)."""
    out: dict = {}
    knobs = node_knobs(node)
    if knobs:
        out["knobs"] = knobs
    if isinstance(node.get("camera"), dict) and node["camera"]:
        out["camera"] = node["camera"]
    return out


def with_node_parts(body: dict, node: dict) -> dict:
    """THE one assembly of a Maker's own request parts, on both run paths: the
    engine the node pins (when it pins one), its knobs under its files (a
    port's file wins over a knob of the same name) and its camera. A score's
    film (a ``reads`` port) is read after this, on both paths too
    (jobs/studio_flow._score)."""
    out = dict(body)
    if isinstance(node.get("engine"), str) and node["engine"]:
        out["engine"] = node["engine"]
    parts = node_parts(node)
    if parts.get("knobs"):
        out["settings"] = {**parts["knobs"], **(out.get("settings") or {})}
    if parts.get("camera"):
        out["camera"] = parts["camera"]
    return out


def role_request(doc: dict, node: dict, pal: list[dict], chosen: dict, *,
                 reading: Callable[..., Optional[dict]],
                 read_text: Callable[[str], str],
                 frame: Optional[Callable[[str], Optional[str]]] = None,
                 results: Optional[dict] = None,
                 ) -> Optional[tuple[dict, dict]]:
    """A role Maker's compile request now and the file wires it also takes —
    ``(request, files)`` — or None while a source's reading is not there
    (``reading(asset=, text=, lens=)`` answers a done reading or None; a
    property read on demand passes its ``lens``) or a film's last frame is not
    cut (``frame(clip)``: the run cuts it; default: one cut before only). A
    property he typed himself (studio_roles.OWN) is no role: its line
    "<his word>: <what okuro read>" goes to the compile as one of the Maker's
    own ``lines`` (owner G2 "A").
    ``results`` = each Maker's chosen result when the caller has them (else
    read from ``chosen``). studio_roles.RoleError for a role edge the run
    cannot use."""
    from okuro.media import studio_roles as RO

    results = results_of(chosen, doc, pal) if results is None else results
    edges = RO.role_edges(doc, node["id"])
    sources = [RO.source_of(doc, e, reading, frame=frame, results=results) for e in edges]
    if any(src.get("waiting") for src in sources):
        return None
    # a property he typed himself enters as its own line of words (owner G2 "A")
    own = RO.own_lines(doc, RO.own_edges(doc, node["id"]), reading)
    if own is None:
        return None
    words, files = RO.words_of(doc, pal, node, read_text, results)
    return RO.compile_request(doc, node, edges, sources, words, lines=own), files


STALE_ROLES = "what it uses, where that comes from, or its plan changed"


#: the stale check's compile cache (S3e, controller Q1): a compile reads the
#: live ability map — measured ~0.9 s warm on the host — so a GET of a run
#: compiles each role Maker at most once per (its take, the request it would
#: send now) within this many seconds; a changed edge, source, focus or words
#: is a new request and compiles at once. A catalogue change (a new Module)
#: shows within this time.
COMPILE_TTL_S = 60.0
COMPILE_CACHE_MAX = 512
_compiled: dict = {}
_compiled_lock = threading.Lock()


def _compile_cached(take_id: str, request: dict, compile_fn: Callable,
                    clock: Callable[[], float] = time.monotonic) -> dict:
    key = (str(take_id), hashlib.sha256(json.dumps(request, sort_keys=True, ensure_ascii=False,
                                                   default=str).encode("utf-8")).hexdigest())
    now = clock()
    with _compiled_lock:
        hit = _compiled.get(key)
        if hit is not None and now - hit[0] < COMPILE_TTL_S:
            return hit[1]
    plan = compile_fn(**request)
    with _compiled_lock:
        if len(_compiled) >= COMPILE_CACHE_MAX:
            _compiled.clear()
        _compiled[key] = (now, plan)
    return plan


def forget_compiles() -> None:
    """Test seam: the stale check's compile cache, emptied."""
    with _compiled_lock:
        _compiled.clear()


def stale_of(t: dict, doc: dict, *, pal: list[dict], chosen: dict,
             read_text: Optional[Callable[[str], str]] = None,
             live: Optional[Callable[[Optional[str]], Optional[int]]] = None,
             compile_fn: Optional[Callable] = None) -> tuple[bool, Optional[str]]:
    """``(stale, why)`` for a node's take: ONE hash over the node's request now
    (studio_request.build — the words, the settings, the chosen takes
    upstream; for a Maker with ROLE edges: the role edges, their sources'
    readings and focus, and the plan compiled from them, S3e) against the
    take's (``input_hash``), and its Recipe version against the live one.
    ``doc`` = the stored doc. A take that never ran (no hash) is not stale."""
    if not t.get("input_hash"):
        return False, None
    from okuro.media import studio_request as SR

    c = contract(doc)
    if _node(c.engine, t["node_id"]) is None:
        return True, STALE_GONE
    if compile_fn is None:
        from okuro.media.use_as_compile import compile_roles as compile_fn

    try:
        req = SR.build(c.doc, t["node_id"], results=results_of(chosen, c.engine, pal), pal=pal,
                       contract=c, read_text=read_text or text_of,
                       compile_fn=lambda request: _compile_cached(t["id"], request, compile_fn))
    except Exception as exc:  # noqa: BLE001 — a text result that cannot be read
        log.debug("stale check of %s: %s", t["node_id"], exc)
        return True, STALE_MISSING
    if req["refused"] or req["needs"] or req["after"] or req["waiting"] or not req["hash"]:
        return True, STALE_MISSING
    if req["hash"] != t["input_hash"]:
        return True, STALE_ROLES if req["path"] == "role" else STALE_INPUTS
    if t.get("recipe_id"):
        now = (live or live_version)(t["recipe_id"])
        if now != t.get("recipe_version"):
            return True, STALE_RECIPE
    return False, None


def node_view(flow_id: str, node_id: str, *, db: Any = None, pal: Optional[list] = None,
              read_text: Optional[Callable] = None, live: Optional[Callable] = None) -> dict:
    """One node's takes — ``{node, chosen, locked, stale, stale_why, takes}``
    (newest first). KeyError: no such flow here."""
    flow = _flow(flow_id, db)
    takes = takes_of_node(flow_id, node_id, db=db)
    chosen = chosen_takes(flow_id, db=db)
    # stale_of reads the stored doc through the one request builder
    mine = chosen.get(node_id)
    stale, why = False, None
    if mine is not None:
        stale, why = stale_of(mine, flow["doc"], pal=flow_palette() if pal is None else pal,
                              chosen=chosen, read_text=read_text, live=live)
    waits = _identity_waits({t["run_id"] for t in takes}, db)
    return {"node": node_id, "chosen": mine["id"] if mine else None,
            "locked": bool(mine and mine["locked"]), "stale": stale, "stale_why": why,
            "takes": [{**{k: t.get(k) for k in ("id", "run_id", "state", "asset_ids", "make_job_id",
                                                "engine", "seed", "recipe_id", "recipe_version",
                                                "error", "chosen", "locked", "created_at",
                                                "finished_at")},
                       **({"adopted": True} if t.get("run_id") == ADOPTED else {}),
                       **({"facts": _facts_of(t)} if _facts_of(t) else {}),
                       **({"identity": _identity_of(t, t["run_id"] in waits)}
                          if _identity_of(t) else {}),
                       **({"score": _score_of(t)} if _score_of(t) else {})} for t in takes]}


def record_score(take_id: str, rec: dict, *, db: Any = None) -> None:
    """Keep a score's film on its take (``plan.score``) — merged into what the
    plan holds (a fact check stays)."""
    _db(db).execute("UPDATE studio_takes SET plan = json_set(COALESCE(plan, '{}'), '$.score', "
                    "json(?)) WHERE id = ?", (_dumps(rec), str(take_id)))


def _score_of(t: dict) -> Optional[dict]:
    """A score's film (Music's Film, ``plan.score``) as the page reads it: the
    film's length, the music's length, and ``says`` when the length was held
    to what the Module makes."""
    plan = t.get("plan")
    got = plan.get("score") if isinstance(plan, dict) else None
    if not isinstance(got, dict):
        return None
    return {k: got.get(k) for k in ("clip_s", "seconds", "says")}


def _facts_of(t: dict) -> Optional[dict]:
    """A take's fact check (Film plan A3, ``plan.facts``) as the page reads it:
    lost / made anyway / held — what was lost or changed, the words checked."""
    from okuro.media.studio_facts import public

    plan = t.get("plan")
    return public(plan.get("facts")) if isinstance(plan, dict) else None


def _identity_of(t: dict, waits: Optional[bool] = None) -> Optional[dict]:
    """A take's same-person check (Character I, ``plan.identity``) as the page
    reads it; ``waits``: its run is parked on it now (Make again / Keep it
    anyway apply)."""
    from okuro.media.studio_identity import T_DIFFERENT, public_take, take_rec

    rec = take_rec(t)
    if rec is None:
        return None
    return public_take(rec, waits=bool(waits) if rec["state"] == T_DIFFERENT else None)


def _identity_in(takes: list[dict], node_id: str) -> Optional[dict]:
    """A node's same-person check in one run (its own takes and its plan's steps)."""
    from okuro.media.studio_identity import node_identity

    return node_identity(t for t in takes if t["node_id"] == node_id)


def _identity_waits(run_ids: set, db: Any = None) -> set:
    """Which of these runs are parked on a same-person check now."""
    if not run_ids:
        return set()
    ids = sorted(str(r) for r in run_ids if r)
    rows = _db(db).fetchall(
        "SELECT id FROM studio_flow_runs WHERE state = ? AND json_extract(hold, '$.of') = ? "
        f"AND id IN ({','.join('?' * len(ids))})", (PARKED, "identity", *ids))
    return {r["id"] for r in rows}


# --- the owner's controls -------------------------------------------------------------
#
# EVERY owner write carries the state it expects in its WHERE and checks how
# many rows it changed (class fix, review S3): a Cancel that lands inside a
# Resume, or a Pause on a run the job just finished, is never overwritten — a
# write that changed nothing re-reads the run and answers what is true now.

def _job_row(job_id: Optional[str], job_of: Optional[Callable] = None) -> Optional[dict]:
    if not job_id:
        return None
    if job_of is not None:
        return job_of(job_id)
    from okuro.jobs.store import JobStore

    try:
        return JobStore().get(str(job_id))
    except Exception as exc:  # noqa: BLE001 — unreadable: treated as gone
        log.debug("studio run job %s not read: %s", job_id, exc)
        return None


def job_live(job: Optional[dict]) -> bool:
    """The job's unit runs now, or waits to start (queued / re-queued)."""
    from okuro.jobs.store import LIVE, PENDING

    return bool(job) and job.get("state") in (*LIVE, *PENDING)


def unit_running(job: Optional[dict]) -> bool:
    """The job's unit runs NOW (not waiting to start)."""
    from okuro.jobs.store import LIVE

    return bool(job) and job.get("state") in LIVE


#: why a run's job ended (hold ``ended``), in plain words — never an exit code
#: or a raw error (review S5); the raw detail goes to the log only
ENDED_EARLY = "its job ended before every step was made"
ENDED_CANCELLED = "its job was cancelled before every step was made"
ENDED_GONE = "its job is gone, and some of its steps were not made"
ENDED_CRASHED = "its job stopped unexpectedly"
ENDED_LOST = "its job stopped unexpectedly several times, so okuro stopped trying"
ENDED_NOT_STARTED = "its job could not be started"
NOT_RESTARTED = "its job could not start again"
#: a deploy paused it (hold ``update``): it goes on after the restart by itself
UPDATE_SAYS = "okuro is updating — it continues by itself"


def _ended_says(job: Optional[dict]) -> str:
    """The plain-words cause of a job that ended without finishing its run."""
    if not job:
        return ENDED_GONE
    state, reason = job.get("state"), str(job.get("reason") or "")
    if state == "cancelled":
        return ENDED_CANCELLED
    if state == "failed":
        if reason.startswith("unit ended without an exit code"):
            return ENDED_LOST
        if reason.startswith("systemd-run refused"):
            return ENDED_NOT_STARTED
        return ENDED_CRASHED
    return ENDED_EARLY


def _of_flow(flow_id: str, run_id: str, db: Any = None) -> dict:
    run = get_run(run_id, db=db)
    if run is None or run["flow_id"] != flow_id:
        raise KeyError(run_id)
    return run


ENDED_REFUSAL = "an ended run is not resumed — run the flow again"


def pause_run(flow_id: str, run_id: str, *, db: Any = None, job_of: Optional[Callable] = None,
              cancel_job: Optional[Callable] = None) -> dict:
    """Pause: the run takes no new step — its job takes back a step still
    waiting in Make's line, the one being made finishes, then the job hands
    the run back and ends. The hold is in the store, so it survives a
    restart. A job still waiting to start is cancelled. A run parked by
    another hold becomes the person's. Written only over a run that has not
    ended (a run the job just finished is never paused)."""
    _of_flow(flow_id, run_id, db)
    cur = _db(db).execute(
        "UPDATE studio_flow_runs SET state = ?, hold = ?, updated_at = ? WHERE id = ? "
        "AND state IN (?, ?, ?) AND (hold IS NULL OR json_extract(hold, '$.by') != ?)",
        (PARKED, _hold(HOLD_YOU, PAUSED_SAYS), _now(), run_id, *OPEN_RUN, HOLD_YOU))
    run = _of_flow(flow_id, run_id, db)
    if not cur.rowcount:
        if run["state"] in FINISHED:
            raise Refusal("only a run that is still making its steps can be paused")
        return status(run_id, db=db)                 # paused by you already
    from okuro.jobs.store import PENDING as JOB_PENDING

    job = _job_row(run.get("job_id"), job_of)
    if job and job.get("state") in JOB_PENDING:
        if cancel_job is None:
            from okuro.jobs.runner import cancel as cancel_job
        try:
            cancel_job(run["job_id"])
        except Exception as exc:  # noqa: BLE001 — its start finds the hold
            log.warning("studio run %s: its waiting job not cancelled: %s", run_id, exc)
    return status(run_id, db=db)


def release(run_id: str, job_id: Optional[str], *, db: Any = None) -> bool:
    """THE HANDSHAKE (review S4): a job about to end hands its held run back —
    the run's job is cleared, so a Resume starts a new job. True: the job may
    end (released, or there is nothing to hand back: the run ended, or
    another job holds it). False: the hold was lifted meanwhile (a Resume
    reached the live job) — the job goes on. ``job_id`` "local" (no unit:
    run in-process) releases whatever job the run names."""
    mine = job_id not in (None, "", "local")
    cur = _db(db).execute(
        "UPDATE studio_flow_runs SET job_id = NULL, updated_at = ? WHERE id = ? "
        "AND hold IS NOT NULL" + (" AND job_id = ?" if mine else ""),
        (_now(), str(run_id), *((job_id,) if mine else ())))
    if cur.rowcount:
        return True
    run = get_run(run_id, db=db)
    if run is None or run["state"] in FINISHED or run["hold"]:
        return True
    if mine and run.get("job_id") not in (None, job_id):
        return True                                  # another job took it over
    return False


def resume_run(flow_id: str, run_id: str, *, db: Any = None,
               start_job: Optional[Callable] = None, job_of: Optional[Callable] = None,
               standing: Optional[Callable] = None, cancel: Optional[Callable] = None,
               stop_job: Optional[Callable] = None) -> dict:
    """Resume a parked run (paused, locked, ended, update): its hold goes.
    The run's job still runs (finishing a step, about to hand the run back):
    it goes on — the hold is lifted only while the run still names that job.
    Else (no job, or it handed the run back, release()) ONE new job makes
    exactly the steps still to make — started in the scope this is asked in,
    the only way an isolated run is ever taken up again. Nothing left to
    make: the run finishes. A run that is not parked has nothing to resume
    (its status is the answer); an ended one is refused."""
    run = _of_flow(flow_id, run_id, db)
    if run["state"] in FINISHED:
        raise Refusal(ENDED_REFUSAL)
    if run["state"] != PARKED:
        return status(run_id, db=db)
    d = _db(db)
    if run.get("job_id") and job_live(_job_row(run["job_id"], job_of)):
        cur = d.execute(
            "UPDATE studio_flow_runs SET state = ?, hold = NULL, updated_at = ? WHERE id = ? "
            "AND state = ? AND job_id = ?", (RUNNING, _now(), run_id, PARKED, run["job_id"]))
        if cur.rowcount:
            return status(run_id, db=db)
        run = _of_flow(flow_id, run_id, db)          # lost a race: what is true now
        if run["state"] in FINISHED:
            raise Refusal(ENDED_REFUSAL)
        if run["state"] != PARKED or run.get("job_id"):
            return status(run_id, db=db)
        # its job handed the run back meanwhile: a new job takes it over
    from okuro.media import make

    reset_gone(run_id, standing=standing or (lambda jid: make.job_standing(jid)),
               cancel=cancel or (lambda jid: make.QUEUE.cancel(jid)), db=db)
    was = run.get("job_id")
    cur = d.execute(
        "UPDATE studio_flow_runs SET state = ?, hold = NULL, finished_at = NULL, updated_at = ? "
        "WHERE id = ? AND state = ? AND job_id IS ?", (RUNNING, _now(), run_id, PARKED, was))
    if not cur.rowcount:
        if _of_flow(flow_id, run_id, db)["state"] in FINISHED:
            raise Refusal(ENDED_REFUSAL)
        return status(run_id, db=db)                 # someone else resumed it
    takes = takes_of(run_id, db=db)
    if not any(t["state"] in OPEN_TAKES for t in takes) and not _unsettled(takes):
        finish(run_id, db=db)
        return status(run_id, db=db)
    if start_job is None:
        from okuro import jobs

        start_job = jobs.start
    try:
        job_id = start_job("studio_flow", {"run": run_id})
    except Exception as exc:  # noqa: BLE001 — parked, saying why in plain words
        log.warning("studio run %s: its job did not start again: %s", run_id, exc)
        park(run_id, HOLD_ENDED, NOT_RESTARTED, db=db)
        raise Refusal("the run could not start again", code="not_started") from exc
    cur = d.execute("UPDATE studio_flow_runs SET job_id = ?, updated_at = ? WHERE id = ? "
                    "AND state = ? AND job_id IS ?", (job_id, _now(), run_id, RUNNING, was))
    if not cur.rowcount:
        # cancelled or paused while the new job was starting: it must not run on
        if stop_job is None:
            from okuro.jobs.runner import cancel as stop_job
        try:
            stop_job(job_id)
        except Exception as exc:  # noqa: BLE001 — its begin() finds the run ended/held
            log.warning("studio run %s: the job started for it not stopped: %s", run_id, exc)
        if _of_flow(flow_id, run_id, db)["state"] in FINISHED:
            raise Refusal(ENDED_REFUSAL)
    return status(run_id, db=db)


def cancel_run(flow_id: str, run_id: str, *, db: Any = None, queue=None,
               stop_job: Optional[Callable] = None, job_of: Optional[Callable] = None) -> dict:
    """Cancel a run, and with it EVERY Make job it started (class fix: an
    onboarding cancel once left its Make jobs running, re-run after each
    restart — memory e47b658a). Order: the run is cancelled first — only a
    run that has not ended — so no job takes it up again; its planned steps
    are cancelled; then each step in Make: one this process can reach (its
    own, or an orphan whose process ended) is cancelled here; one the run's
    live job holds is cancelled by that job on its next round (it reads the
    cancel). A job still waiting to start is cancelled. settle_runs is the
    net: a job that did not stop is stopped. A run that ended (meanwhile) is
    left as it is and answered as it is."""
    _of_flow(flow_id, run_id, db)
    d = _db(db)
    now = _now()
    cur = d.execute("UPDATE studio_flow_runs SET state = ?, hold = NULL, finished_at = ?, "
                    "updated_at = ? WHERE id = ? AND state IN (?, ?, ?)",
                    (CANCELLED, now, now, run_id, *OPEN_RUN))
    if not cur.rowcount:
        return status(run_id, db=db)
    run = _of_flow(flow_id, run_id, db)
    if queue is None:
        from okuro.media.make import QUEUE as queue
    for t in takes_of(run_id, db=d):
        if t["state"] not in OPEN_TAKES:
            continue
        if t["state"] == T_SUBMITTED and t.get("make_job_id"):
            try:
                queue.cancel(t["make_job_id"])
            except Exception as exc:  # noqa: BLE001 — the run's job / settle_runs try again
                log.warning("studio run %s: Make job %s not cancelled here: %s", run_id,
                            t["make_job_id"], exc)
        take_cancelled(t["id"], "Cancelled", db=d)
    from okuro.jobs.store import PENDING as JOB_PENDING

    job = _job_row(run.get("job_id"), job_of)
    if job and job.get("state") in JOB_PENDING:
        if stop_job is None:
            from okuro.jobs.runner import cancel as stop_job
        try:
            stop_job(run["job_id"])
        except Exception as exc:  # noqa: BLE001
            log.warning("studio run %s: its waiting job not cancelled: %s", run_id, exc)
    return status(run_id, db=db)


def _node_take(flow_id: str, node_id: str, take_id: str, db: Any = None) -> dict:
    t = take(take_id, db=db)
    if t is None or t["flow_id"] != flow_id or t["node_id"] != node_id or t["step"]:
        raise KeyError(take_id)
    return t


def _choosable(flow_id: str, node_id: str, t: dict, db: Any = None) -> None:
    if t["state"] != T_DONE or not t["asset_ids"]:
        raise Refusal("only a take that made something can be chosen", code="not_made")
    mine = chosen_takes(flow_id, db=db).get(node_id)
    if mine is not None and mine["locked"] and mine["id"] != t["id"]:
        raise Refusal("this node is locked to another take — unlock it first", code="locked")


def _pick(flow_id: str, node_id: str, take_id: str, *, lock: bool, db: Any = None) -> None:
    """Choose (and with ``lock`` lock) one take in ONE statement whose WHERE
    says what must be true: the take made something and no other take of the
    node is locked. Changed nothing: the truthful refusal of what is there now."""
    _flow(flow_id, db)
    for _ in range(3):
        t = _node_take(flow_id, node_id, take_id, db)
        _choosable(flow_id, node_id, t, db)
        sets = "chosen = CASE WHEN id = ? THEN 1 ELSE 0 END" + (
            ", locked = CASE WHEN id = ? THEN 1 ELSE 0 END" if lock else "")
        cur = _db(db).execute(
            f"UPDATE studio_takes SET {sets} WHERE flow_id = ? AND node_id = ? AND step = 0 "
            "AND EXISTS (SELECT 1 FROM studio_takes m WHERE m.id = ? AND m.state = ? "
            "AND m.asset_ids NOT IN ('', '[]')) "
            "AND NOT EXISTS (SELECT 1 FROM studio_takes l WHERE l.flow_id = ? "
            "AND l.node_id = ? AND l.locked = 1 AND l.id != ?)",
            (*((take_id, take_id) if lock else (take_id,)), flow_id, node_id, take_id, T_DONE,
             flow_id, node_id, take_id))
        if cur.rowcount:
            return
    raise Refusal("this take changed while it was being chosen — try again", code="refused")


def choose(flow_id: str, node_id: str, take_id: str, *, db: Any = None, **view) -> dict:
    """This take flows downstream from now on (one chosen take per node)."""
    _pick(flow_id, node_id, take_id, lock=False, db=db)
    return node_view(flow_id, node_id, db=db, **view)


def lock(flow_id: str, node_id: str, take_id: str, *, db: Any = None, **view) -> dict:
    """Choose this take and LOCK the node to it: it is kept, and the node is
    never run again until unlocked."""
    _pick(flow_id, node_id, take_id, lock=True, db=db)
    return node_view(flow_id, node_id, db=db, **view)


def unlock(flow_id: str, node_id: str, take_id: str, *, db: Any = None, **view) -> dict:
    """The node may run again; its chosen take stays chosen (a take that is
    not locked stays as it is)."""
    _flow(flow_id, db)
    _node_take(flow_id, node_id, take_id, db)
    _db(db).execute("UPDATE studio_takes SET locked = 0 WHERE id = ? AND flow_id = ? "
                    "AND node_id = ? AND locked = 1", (take_id, flow_id, node_id))
    return node_view(flow_id, node_id, db=db, **view)


# --- REPLACE ON A MAKER: a Library item becomes its chosen take (owner F18b "A") -----------

#: the run_id of a take ADOPTED from the Library: no run made it (studio_takes.run_id is
#: NOT NULL; no runs row carries this id, so no run reads, parks or cancels it)
ADOPTED = "adopted"
#: a Maker's output -> the Library medium that may stand in for it: a mask and a depth
#: map are pictures to a wire (owner Q8 A); the page offers them from the Library's
#: mask / depth shelf (made.MEDIA), so the pick is one
_ADOPT_AS = {"depth": "image", "mask": "image"}
_MEDIUM_WORDS = {"image": "pictures", "video": "films", "audio": "sounds", "text": "words",
                 "3d": "3D objects", "mask": "masks", "depth": "depth maps"}
_ITEM_WORDS = {"image": "a picture", "video": "a film", "audio": "a sound", "text": "words",
               "3d": "a 3D object"}


def _library_item(asset_id: str) -> Optional[dict]:
    """The Made item as the request's scope sees it (normal okuro's read through in red,
    marked ``from_scope``), or None."""
    from okuro.media.made import get_made

    return get_made(asset_id, text_limit=0)


def adopt(flow_id: str, node_id: str, asset_id: str, *, db: Any = None,
          pal: Optional[list] = None, item_of: Optional[Callable[[str], Optional[dict]]] = None,
          **view) -> dict:
    """REPLACE ON A MAKER (owner F18b "A", 2026-11-24; design v2 §3a #8, Q5 A): an
    existing Library item becomes a take of a Maker node and is CHOSEN, so it is
    what flows downstream (:func:`results_of`) and what the node shows. No run, no
    GPU, no Make job. The maker keeps its model, its inputs and its older takes —
    they stay among its versions (Show all). The take is written through the
    request's scope (scoped_db), like every take; an item normal okuro made, read
    through in red, stays that item (its "From normal" mark comes with it).
    Refused in plain words: not a Maker node (BadTargets) · the item is not in the
    Library here (``no_item``) · it is not what the Maker makes (``wrong_medium``; a
    picture stands in for a mask or a depth map) ·
    a run of the flow is on (``busy``) · the node is locked to another take
    (``locked``). Returns the node's view. KeyError: no such flow here."""
    flow = _flow(flow_id, db)
    node = _node(engine_doc(flow["doc"]), node_id)
    if node is None or node.get("kind") != "module":
        raise BadTargets(f"not a Module node of this flow: {node_id}")
    pal = flow_palette() if pal is None else pal
    want = SP.output_of(pal, node)
    item = (item_of or _library_item)(str(asset_id))
    if not item:
        raise Refusal("that item is not in the Library here", code="no_item")
    media, fits = item.get("media"), item.get("fits") or []
    if not want or not (media == want or want in fits or _ADOPT_AS.get(want) == media):
        made = _MEDIUM_WORDS.get(str(want), "something else")
        raise Refusal(f"this node makes {made}, and that item is "
                      f"{_ITEM_WORDS.get(str(media), 'something else')} — pick {made}",
                      code="wrong_medium")
    if active_run(flow_id, db=db) is not None:
        raise Refusal(BUSY_SAYS, code="busy")
    mine = chosen_takes(flow_id, db=db).get(node_id)
    if mine is not None and mine["locked"]:
        raise Refusal("this node is locked to another take — unlock it first", code="locked")
    tid, now = str(uuid.uuid4()), _now()
    _db(db).execute("INSERT INTO studio_takes (id, run_id, flow_id, node_id, state, asset_ids, "
                    "step, created_at, finished_at) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)",
                    (tid, ADOPTED, str(flow_id), str(node_id), T_DONE, _dumps([str(asset_id)]),
                     now, now))
    try:
        _pick(flow_id, node_id, tid, lock=False, db=db)
    except Refusal:
        # a lock that landed in between: the item does not stay as a take nobody chose
        _db(db).execute("DELETE FROM studio_takes WHERE id = ? AND chosen = 0", (tid,))
        raise
    return node_view(flow_id, node_id, db=db, pal=pal, **view)


# --- a deploy: pause for the update, go on after it (make_set's rule) ----------------------

def _stamp(value) -> Optional[datetime]:
    """A UTC time stamp in either okuro format ("…T…Z" or "… …")."""
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(str(value), fmt).replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            continue
    return None


def pause_for_update(*, db: Any = None, job_of: Optional[Callable] = None) -> list[str]:
    """A deploy is about to restart okuro (system/deploy_drain, the list runs'
    rule — prompt_sets.run.pause_for_update): every run whose job runs NOW
    takes no new step — parked with hold ``update`` ("okuro is updating — it
    continues by itself"); its step in Make finishes, the job hands the run
    back and ends. The drain waits for those jobs within its cap; after the
    restart :func:`resume_after_update` takes them up. A run the person
    paused, one parked otherwise, or one whose job waits to start is left as
    it is. Returns the run ids."""
    d = _db(db)
    out = []
    for r in d.fetchall("SELECT id, job_id FROM studio_flow_runs WHERE hold IS NULL "
                        "AND state = ?", (RUNNING,)):
        r = dict(r)
        if not unit_running(_job_row(r.get("job_id"), job_of)):
            continue
        cur = d.execute("UPDATE studio_flow_runs SET state = ?, hold = ?, updated_at = ? "
                        "WHERE id = ? AND hold IS NULL AND state = ?",
                        (PARKED, _hold(HOLD_UPDATE, UPDATE_SAYS), _now(), r["id"], RUNNING))
        if cur.rowcount:
            out.append(r["id"])
    return out


def resume_after_update(*, before: str, db: Any = None, iso=None,
                        start_job: Optional[Callable] = None, job_of: Optional[Callable] = None,
                        standing: Optional[Callable] = None,
                        cancel: Optional[Callable] = None) -> dict:
    """After a restart (the list runs' rule — prompt_sets.run.resume_after_update):
    every run a deploy paused BEFORE ``before`` (this process's start; a
    drain going on now is never undone) goes on by itself. Its job outlived
    the restart: the hold is lifted and the same job goes on. Else a new job
    for exactly its steps still to make (:func:`resume_run`) — inside an
    isolation (``iso``) only while it is open (its work is never taken up
    again on its own), otherwise it waits for the person: hold ``locked``.
    ``{"resumed", "going_on", "stopped"}`` run ids."""
    d = _db(db)
    out: dict = {"resumed": [], "going_on": [], "stopped": []}
    limit = _stamp(before)
    for r in d.fetchall("SELECT * FROM studio_flow_runs WHERE state = ? "
                        "AND json_extract(hold, '$.by') = ?", (PARKED, HOLD_UPDATE)):
        r = _run_row(r)
        at = _stamp((r["hold"] or {}).get("at"))
        if limit is None or at is None or at >= limit:
            continue
        seen = r.get("job_id")
        if seen and job_live(_job_row(seen, job_of)):
            # the same job goes on — only while the run still names THAT job
            # (review R1): one that handed the run back meanwhile (release) has
            # no job any more, so the hold must not be lifted over it
            cur = d.execute("UPDATE studio_flow_runs SET state = ?, hold = NULL, updated_at = ? "
                            "WHERE id = ? AND state = ? AND json_extract(hold, '$.by') = ? "
                            "AND job_id = ?", (RUNNING, _now(), r["id"], PARKED, HOLD_UPDATE,
                                               seen))
            if cur.rowcount:
                out["going_on"].append(r["id"])
                continue
            now = get_run(r["id"], db=db)
            if (now is None or now["state"] != PARKED or now.get("job_id")
                    or (now["hold"] or {}).get("by") != HOLD_UPDATE):
                continue                             # changed otherwise: left as it is
            # handed back meanwhile: released — taken up by a new job below
        if iso is not None and not iso.open():
            cur = d.execute("UPDATE studio_flow_runs SET hold = ?, updated_at = ? WHERE id = ? "
                            "AND state = ? AND json_extract(hold, '$.by') = ?",
                            (_hold(HOLD_LOCKED, LOCKED_SAYS), _now(), r["id"], PARKED,
                             HOLD_UPDATE))
            if cur.rowcount:
                out["stopped"].append(r["id"])
            continue
        try:
            resume_run(r["flow_id"], r["id"], db=db, start_job=start_job, job_of=job_of,
                       standing=standing, cancel=cancel)
            out["resumed"].append(r["id"])
        except (Refusal, KeyError) as exc:           # parked, saying why (resume_run)
            log.warning("studio run %s not taken up after the update: %s", r["id"], exc)
            out["stopped"].append(r["id"])
    return out


# --- the API's loop -------------------------------------------------------------------

def settle_runs(*, db: Any = None, job_of: Optional[Callable] = None, queue=None,
                standing: Optional[Callable] = None, stop_job: Optional[Callable] = None,
                now: Optional[datetime] = None) -> list[str]:
    """NEVER A GHOST, run by the API's Make resume loop for okuro.db and every
    isolation's store. (1) A run still waiting or running, with no hold,
    unchanged for :data:`SETTLE_AFTER_S`, whose job neither runs nor waits to
    start (it ended: cancelled, failed, lost — or gone) is PARKED "ended" and
    waits for Resume or Cancel — never resumed here; one with nothing left to
    make finishes. (2) A cancelled run leaves nothing in Make: a Make job of
    its steps still waiting or running is cancelled once the run's job is no
    longer running; a job that still runs :data:`CANCEL_GRACE_S` after the
    cancel is stopped first. Returns the run ids it changed."""
    from okuro.media import make

    d = _db(db)
    if queue is None:
        queue = make.QUEUE
    standing = standing or (lambda jid: make.job_standing(jid, queue=queue))
    out: list[str] = []
    for r in d.fetchall("SELECT * FROM studio_flow_runs WHERE hold IS NULL AND state IN (?, ?)",
                        (WAITING, RUNNING)):
        r = _run_row(r)
        if not _older_than(r.get("updated_at"), SETTLE_AFTER_S, now):
            continue
        job = _job_row(r.get("job_id"), job_of)
        if job_live(job):
            continue
        if finish(r["id"], db=d) is None and park(r["id"], HOLD_ENDED, _ended_says(job), db=d):
            # the raw detail (exit code, the runner's reason) stays in the log only
            log.info("studio run %s parked: %s (job %s: state %s, reason %r)", r["id"],
                     _ended_says(job), r.get("job_id"), (job or {}).get("state"),
                     (job or {}).get("reason"))
        out.append(r["id"])
    for r in d.fetchall("SELECT * FROM studio_flow_runs WHERE state = ?", (CANCELLED,)):
        r = _run_row(r)
        if _older_than(r.get("finished_at"), CANCELLED_LOOKBACK_S, now):
            continue
        left = [t for t in takes_of(r["id"], db=d) if t.get("make_job_id")
                and standing(t["make_job_id"]) in (make.LIVE_JOB, make.ORPHAN)]
        if not left:
            continue
        job = _job_row(r.get("job_id"), job_of)
        if job_live(job):
            if not _older_than(r.get("finished_at"), CANCEL_GRACE_S, now):
                continue                 # its job cancels them on its next round
            if stop_job is None:
                from okuro.jobs.runner import cancel as stop_job
            try:
                stop_job(r["job_id"])
            except Exception as exc:  # noqa: BLE001 — tried again next round
                log.warning("studio run %s: its job did not stop: %s", r["id"], exc)
                continue
        for t in left:
            try:
                queue.cancel(t["make_job_id"])
            except Exception as exc:  # noqa: BLE001
                log.warning("studio run %s: Make job %s not cancelled: %s", r["id"],
                            t["make_job_id"], exc)
        out.append(r["id"])
    return out


__all__ = ["BadTargets", "CANCELLED", "DONE", "FAILED", "FINISHED", "HOLDS", "HOLD_ENDED",
           "HOLD_LOCKED", "HOLD_UPDATE", "HOLD_YOU", "LOCKED_SAYS", "OPEN_RUN", "OPEN_TAKES",
           "PARKED", "PAUSED_SAYS", "RUNNING", "Refusal", "SKIP_GONE", "SKIP_LOCKED", "SKIP_NEEDS",
           "SKIP_UPSTREAM", "STARTED_BY", "T_CANCELLED", "T_DONE", "T_FAILED", "T_SKIPPED",
           "T_SUBMITTED", "T_WAITING", "WAITING", "active_run", "begin", "cancel_run",
           "check_targets", "choose", "chosen_takes", "estimate", "failed_nodes", "finish",
           "fresh_seed", "new_take", "runs_of", "RECENT_MAX", "shown_hold", "release",
           "set_plan", "step_take", "add_step_take", "steps_of", "maker_body", "close_steps",
           "STEP_CLOSED",
           "role_request", "node_parts", "with_node_parts", "STALE_ROLES", "COMPILE_TTL_S",
           "forget_compiles",
           "pause_for_update", "resume_after_update", "unit_running", "UPDATE_SAYS",
           "ENDED_EARLY", "ENDED_CANCELLED", "ENDED_GONE", "ENDED_CRASHED", "ENDED_LOST",
           "ENDED_NOT_STARTED", "NOT_RESTARTED", "BUSY_SAYS", "gpu_says", "quiet_says", "wait_hold", "HOLD_GPU", "HOLD_QUIET",
           "WAIT_HOLDS",
           "get_run", "job_live", "live_version", "lock", "node_knobs", "node_run", "node_view", "palette",
           "park", "pause_run", "pinned_seed", "plan_of", "reset_gone", "results_of",
           "resume_run", "seed_for", "settle_runs", "stale_of", "start_run", "status", "take",
           "take_cancelled", "take_done", "take_failed", "take_requeued", "take_skipped",
           "take_submitted", "takes_of", "takes_of_node", "text_of", "unlock"]
