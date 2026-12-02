# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: B1 authority binding — WHO may say yes to a download or a live
#   switch, WHAT that yes binds to, and the one check every effect runs. A
#   decision record {gate, rev, invariant, subject hash, actor, surface,
#   basis_sha, licence_evidence} is written at answer time on every answer
#   path; download / make-live / Module effects verify it (or, for downloads
#   only, the owner's pre-consent) at the effect, never by plan position.
# index: actors + surfaces | AuthorityRefused | gate_invariant / owner_only |
#   re-plan successor (OwnerDecisionDropped / owner_decision /
#   dropped_owner_decisions / describe_gate) | check_answer | plan_rev | job subject (job_subject / subject_hash /
#   download_gb / effective_args / guarded_parts) | decision_record |
#   decision_of | answer_lapsed (a plan change keeps a yes whose subject is
#   unchanged) | pre-consent (validate_pre_consent / record_licence_evidence /
#   check_pre_consent_record / pre_consent_check / pre_consent_gap /
#   pre_consent_option / pre_consent_remaining_bytes) | O9 size answer
#   (check_amount / apply_size_answer) |
#   check_job_consent (job start) | check_tool_download (an agent's MCP
#   download / install: model_pull, comfy_install_nodes, comfy_install) |
#   try_basis (owner D1 (a)(b): a Try-started v3 run's Try IS the decision for
#   what its model needs — downloads, node packs, ComfyUI, a Module, a model
#   service; keyed on the calling step's task; _try_run_of caches it per task.yaml
#   stat) | TRY_COVERED_TOOLS / try_covers |
#   check_gate_decision (recipes set_live / Modules / register-runtime: the
#   runtime subject a decision record pins) | answer_surface (HTTP)
# AGENT_HEADER_END -->
"""Authority binding (orchestrator fix plan B1; owner decisions D1=B, D2=A, D7=A).

**The rule.** A download (an invariant whose ``job_kinds`` the step runs —
``consent-download``) or a live switch (``make-live``) happens only on the
OWNER's own answer, bound to the plan revision and the subject it was given
for. Downloads alone may instead be covered by a PRE-CONSENT the owner gave
for a named subject and a GB budget (D1=B, downloads only). Autopilot,
recurring runs, the gates-off policy and AI agents never answer such a
question: the run parks "needs you" (D1c).

**Decision record** (``adr["decision"]``, written by
``state.resolve_decision_gate`` and ``state.settle_gates_by_policy``)::

    {gate, phase_id, rev, invariant, option, stop, actor, surface,
     basis_sha, basis_artifact, subject_hash, parts[], recipe, allowed_gb,
     licence_evidence[], pre_consent_id, via, at}

``actor`` is owner | autopilot | policy | agent | unknown, bound by the
caller from the surface that AUTHENTICATED the answer — never defaulted to
owner. ``parts`` lists every guarded job the yes covers: subtask id, subject
(catalog id, file, node packs, store), its hash and the GB size at answer
time. ``rev`` is :func:`plan_rev` at answer time. A later plan change keeps
the yes when what it was about is unchanged — same parts, same subjects, no
bigger, same Recipe (D2 = A as refined by the owner, 2026-10-12); otherwise
the yes lapses and the question is asked again, saying what changed
(:func:`answer_lapsed`).

**Effects check here** (D7=A, a decision per part, at the effect):
:func:`check_job_consent` (job start), :func:`check_tool_download` (MCP
``model_pull``, ``comfy_install_nodes``, ``comfy_install``), :func:`check_gate_decision` (``recipes.set_live``,
``set_module_live``, ``create_module``, ``refresh_draft_ports``,
``confirm_lever_vocab`` through ``recipes.check_decision_ref``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from okuro.resolve import coerce
from okuro.units import DECIMAL, GB_UNIT, bytes_of, gb_in, gb_of, stamped

logger = logging.getLogger(__name__)

# ── actors + surfaces ──────────────────────────────────────────────────────

OWNER, AUTOPILOT, POLICY, AGENT, UNKNOWN = "owner", "autopilot", "policy", "agent", "unknown"
ACTORS = (OWNER, AUTOPILOT, POLICY, AGENT, UNKNOWN)
#: The owner's answer, given in advance at task start (D1=B, downloads only).
SURFACE_PRE_CONSENT = "pre-consent"
#: Where the owner gives that answer (P1 = A): the model "Try" entry point,
#: next to the licence tick. Set by the server for the master token only.
SURFACE_TRY = "try"
#: Surfaces that may carry an OWNER answer: the web UI / API with the master
#: token, the owner's own shell (CLI) and terminal prompt (TTY), the owner's
#: pre-consent and the Try that gave it. Tests that model the owner say "test".
OWNER_SURFACES = ("api", "web", "cli", "tty", SURFACE_PRE_CONSENT, SURFACE_TRY, "test")
#: The header the MCP shim sends on every orchestrator call: an agent speaks
#: through MCP, so an answer that arrives this way is never the owner's.
SURFACE_HEADER = "x-okuro-surface"

CONSENT = "consent-download"
MAKE_LIVE = "make-live"
#: Onboarding v2 P2 — a model service becomes a runtime (runtimes as data):
#: the owner's answer names the runtime (``gate.subject_runtime``) and its
#: record pins the spec it was given for.
REGISTER_RUNTIME = "register-runtime"


class AuthorityRefused(ValueError):
    """An answer or an effect the authority rules refuse. A ValueError, so the
    resolve endpoint's 409 mapping and the TTY's refusal print carry it."""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ── which questions are the owner's alone ─────────────────────────────────

def gate_invariant(gate) -> str:
    """The owner invariant a gate decides: its ``invariant``, else
    ``make-live`` when an option sets a Recipe live (legacy O7 gates drawn
    before invariants existed), else ""."""
    name = str(getattr(gate, "invariant", "") or "").strip()
    if name:
        return name
    if any(getattr(o, "sets_recipe_live", False) for o in getattr(gate, "options", None) or []):
        return MAKE_LIVE
    return ""


def owner_only(gate) -> bool:
    """Only the owner answers this gate (D1)."""
    return bool(gate_invariant(gate))


# ── a re-plan never drops an owner decision ───────────────────────────────

class OwnerDecisionDropped(ValueError):
    """A plan swap would retire an owner decision with no successor gate.
    Nothing is written; the old gate stays pending."""


def _f(x, name: str):
    """A field of a gate / option given as a dataclass or a plan dict."""
    return x.get(name) if isinstance(x, dict) else getattr(x, name, None)


def _invariant_of(gate) -> str:
    name = str(_f(gate, "invariant") or "").strip()
    if name:
        return name
    return MAKE_LIVE if _sets_live(gate) else ""


def _sets_live(gate) -> bool:
    return any(bool(_f(o, "sets_recipe_live")) for o in (_f(gate, "options") or []))


def owner_decision(gate) -> bool:
    """An owner-only gate whose ANSWER is itself the effect: it sets a Recipe
    live, or writes into a Recipe subject (a curation). Dropping one drops
    the decision. A pure guard in front of work (consent-download) is not
    one: I1 (replan.check_invariants) re-demands it wherever the new plan
    still does that work, and a plan without the work needs no consent.
    register-runtime is one: the answer is what lets a runtime in."""
    if not _invariant_of(gate):
        return False
    return (_invariant_of(gate) in (MAKE_LIVE, REGISTER_RUNTIME) or _sets_live(gate)
            or bool(str(_f(gate, "subject_recipe_id") or "").strip()))


def _succeeds(old, new) -> bool:
    """``new`` decides what ``old`` decided: same invariant, a live option if
    old had one, a Recipe subject if old had one, the same runtime if old
    named one."""
    old_rt = str(_f(old, "subject_runtime") or "").strip()
    return (_invariant_of(new) == _invariant_of(old)
            and (_sets_live(new) or not _sets_live(old))
            and (bool(str(_f(new, "subject_recipe_id") or "").strip())
                 or not str(_f(old, "subject_recipe_id") or "").strip())
            and (not old_rt or str(_f(new, "subject_runtime") or "").strip() == old_rt))


def dropped_owner_decisions(retiring: Iterable, new_gates: Iterable) -> list:
    """The owner decisions in ``retiring`` that no gate of ``new_gates``
    succeeds (:func:`_succeeds`). Gates are dataclasses or plan dicts."""
    new = [g for g in (new_gates or []) if g]
    return [g for g in (retiring or []) if owner_decision(g)
            and not any(_succeeds(g, n) for n in new)]


def describe_gate(gate) -> str:
    """One planner-readable line: id, invariant, options, subject."""
    opts = ", ".join(
        f"{_f(o, 'id')}" + (" (sets_recipe_live: true)" if _f(o, "sets_recipe_live") else "")
        + (f" (effect: {_f(o, 'effect')})" if _f(o, "effect") else "")
        for o in (_f(gate, "options") or []))
    subj = str(_f(gate, "subject_recipe_id") or "")
    rt = str(_f(gate, "subject_runtime") or "")
    return (f"{_f(gate, 'id')} — invariant {_invariant_of(gate)}; options: {opts}"
            + (f"; subject_recipe_id: {subj}" if subj else "")
            + (f"; subject_runtime: {rt}" if rt else "")
            + f"; prompt: {str(_f(gate, 'prompt') or '')[:200]}")


def check_answer(gate, actor: str, surface: str = "") -> None:
    """Refuse a non-owner answer (or skip) to an owner-only gate. Raises
    :class:`AuthorityRefused`; nothing is written, the gate stays open."""
    if actor not in ACTORS:
        raise AuthorityRefused(f"unknown actor {actor!r} — one of {', '.join(ACTORS)}")
    if not owner_only(gate):
        return
    if actor != OWNER:
        who = {AUTOPILOT: "the autopilot", POLICY: "the run policy", AGENT: "an AI agent",
               UNKNOWN: "a caller okuro cannot identify"}.get(actor, actor)
        raise AuthorityRefused(
            f"Gate {gate.id} ({gate_invariant(gate)}) is yours alone to answer — an answer "
            f"from {who} is refused. It stays open for you.")
    if surface and surface not in OWNER_SURFACES:
        raise AuthorityRefused(
            f"Gate {gate.id} ({gate_invariant(gate)}): an owner answer must come from an "
            f"owner surface ({', '.join(OWNER_SURFACES)}), not {surface!r}")


# ── plan revision ─────────────────────────────────────────────────────────

def plan_rev(task) -> str:
    """The plan revision a yes binds to (D2=A), derived from the plan itself.

    Phases are append-only and a plan change supersedes the work it replaces,
    so ``<phases>.<superseded subtasks>`` grows with every re-plan,
    continuation or fan-out append and never moves otherwise. Until the
    PlanRevision model exists (B4/B5) this is the revision."""
    phases = list(getattr(task, "phases", None) or [])
    sup = sum(1 for p in phases for st in (p.subtasks or [])
              if getattr(st, "status", "") == "superseded")
    return f"{len(phases)}.{sup}"


# ── the subject of a download ─────────────────────────────────────────────

def _model_ref(catalog_id, file=None) -> tuple[str, str]:
    """``(catalog id of the repo, file)`` in the ONE reference grammar
    (``ai_models.refs``). A reference that does not read is kept as written
    — the job refuses it at start; a subject is never a reason to raise."""
    from okuro.ai_models.refs import InvalidModelRef, parse_model_ref

    try:
        ref = parse_model_ref(catalog_id, file)
    except InvalidModelRef:
        cid = str(catalog_id or "").strip()
        return (f"huggingface:{cid}" if cid and ":" not in cid else cid,
                str(file or "").strip())
    return ref.catalog_id, ref.file or ""


def norm_catalog_id(ref: str) -> str:
    """``Org/Name``, ``huggingface:Org/Name`` and ``huggingface:Org/Name:<file>``
    are the same model (the repo)."""
    return _model_ref(ref)[0]


def job_subject(args: dict) -> dict:
    """What a download fetches — the part of a pull's args a yes is about, in
    the one reference grammar: ``{catalog_id: <source>:<repo>, file}``. The
    same download written as ``<repo>:<file>`` or as ``<repo>`` + ``file`` is
    ONE subject (live task-20261013-000603: the yes was recorded on the first
    form, the pull runs with the second)."""
    a = args or {}
    if a.get("service") is not None:
        # a model service's install (job kind service_install, W6): the yes is
        # about the service and its exact steps (jobs/service_install.subject)
        from okuro.jobs.service_install import subject

        return subject(a)
    cid, file = _model_ref(a.get("catalog_id") or "", a.get("file"))
    return {"catalog_id": cid, "file": file,
            "nodes": sorted(str(n) for n in (a.get("nodes") or [])),
            "store": str(a.get("store") or "").strip()}


def recorded_hash(rec: dict) -> str:
    """The subject hash a recorded part stands for, in TODAY's grammar: its
    subject re-read by :func:`job_subject` — a yes recorded before the one
    grammar (``huggingface:<repo>:<file>``, file "") still names the same
    download. A record whose subject does not hash to its own stored hash is
    taken as stored (never widened)."""
    subj, stored = rec.get("subject"), str(rec.get("subject_hash") or "")
    if not isinstance(subj, dict) or subject_hash(subj) != stored:
        return stored
    return subject_hash(job_subject(subj))


def subject_hash(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"),
                                     default=str).encode("utf-8")).hexdigest()


#: The job arg a stopped pull records its REAL size in (O3 = C): measured at
#: the source when the pull passed the owner's Try permission. Present wins
#: over every estimate; present and None = the real size is unknown.
MEASURED_KEY = "measured_size_gb"


def download_gb(args: dict, *, offer_fn: Optional[Callable] = None,
                budget_fn: Optional[Callable] = None) -> Optional[float]:
    """GB this pull will download: the size measured when a pull stopped at
    the owner's byte cap (:data:`MEASURED_KEY`), else — for a pull that names
    its file(s) — the pull's own rule (``pull.budget_of``: those files in the
    release manifest first, then the budgets; never an engine offer, which is
    a whole engine), else the engine offer's size when okuro knows the files,
    else the budget the pull runs under (args.budget > onboarding request
    budget). None = unknown (never guessed)."""
    from okuro.jobs import pull as P

    if MEASURED_KEY in (args or {}):
        m = P._num((args or {}).get(MEASURED_KEY))
        return gb_in(args, MEASURED_KEY) if m else None
    if (args or {}).get("service") is not None:
        # a service install: the size it states for the question — its bytes
        # are capped at the answer and MEASURED (jobs/service_install)
        # (decimal GB as the agent writes it: a new key, never a legacy record)
        size = P._num(args.get("size_gb"))
        return float(size) if size else None

    cid, file = P._ref(dict(args or {}))
    try:
        # one file of a repo is never the size of a whole engine
        offer = (offer_fn or P.find_offer)(cid) if cid and not file else None
    except Exception:  # noqa: BLE001 — no offer state is "no offer"
        offer = None
    size = P._num((offer or {}).get("size_gb"))
    if size:
        return gb_in(offer, "size_gb")
    try:
        b = (budget_fn or P.budget_of)(dict(args or {}))
    except Exception:  # noqa: BLE001 — unreadable budget is "unknown"
        return None
    dl = P._num((b or {}).get("download_gb"))
    return float(dl) if dl else None


def effective_args(subtask) -> dict:
    """The args a job step WILL run with — drawn args over its args file (or
    the consumed copy) — read WITHOUT consuming anything."""
    from okuro.orchestrator.job_step import job_spec, used_args_path

    spec = job_spec(subtask)
    args = dict(spec.get("args") or {})
    af = spec.get("args_file")
    if not af:
        return args
    for p in (Path(af), used_args_path(af, subtask.id)):
        try:
            if p.exists():
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return {**data, **args}
        except (OSError, ValueError):
            continue
    return args


def _guarded_kinds(task, invariant: str) -> list[str]:
    from okuro.orchestrator.replan import invariants_for

    return list((invariants_for(task).get(invariant) or {}).get("job_kinds") or [])


def guarded_parts(task, phase_id: int, gate) -> list:
    """The job steps a yes on ``gate`` (on phase ``phase_id``) covers: guarded
    kinds from its phase up to the next gate with the same invariant. A gate
    without an invariant (legacy drawn flows) covers its own phase only."""
    inv = gate_invariant(gate)
    kinds: set[str] = set()
    if inv:
        kinds = set(_guarded_kinds(task, inv))
    else:
        from okuro.orchestrator.replan import invariants_for

        for g in invariants_for(task).values():
            kinds |= set(g.get("job_kinds") or [])
    if not kinds:
        return []
    out = []
    for p in sorted(getattr(task, "phases", None) or [], key=lambda p: p.id):
        if p.id < phase_id:
            continue
        if p.id > phase_id:
            if not inv:
                break
            g = getattr(p, "decision_gate", None)
            if g is not None and gate_invariant(g) == inv:
                break
        for st in p.subtasks:
            if getattr(st, "status", "") in ("superseded", "skipped"):
                continue
            if str((getattr(st, "job", None) or {}).get("kind") or "") in kinds:
                out.append(st)
    return out


def _part(subtask, args: Optional[dict] = None, **size_kw) -> dict:
    a = effective_args(subtask) if args is None else dict(args)
    subject = job_subject(a)
    return {"subtask_id": subtask.id,
            "kind": str((getattr(subtask, "job", None) or {}).get("kind") or ""),
            "subject": subject, "subject_hash": subject_hash(subject),
            "size_gb": download_gb(a, **size_kw), "request_id": str(a.get("request_id") or "")}


# ── licence evidence (776c7b47) ───────────────────────────────────────────

def _evidence_rows(request_ids: Iterable[str] = (), acceptance_ids: Iterable[str] = ()) -> list:
    rids = [r for r in request_ids if r]
    aids = [a for a in acceptance_ids if a]
    if not rids and not aids:
        return []
    try:
        from okuro.ai_models.licence_evidence import evidence_for
        from okuro.db import get_db

        rows = evidence_for(get_db(), request_ids=rids) if rids else \
            evidence_for(get_db(), acceptance_ids=aids)
    except Exception:  # noqa: BLE001 — no evidence store is "no evidence"
        return []
    keep = ("acceptance_id", "catalog_id", "role", "accepted_by", "accepted_at",
            "snapshot_url", "snapshot_sha256", "fetch_error")
    return [{k: r.get(k) for k in keep} for r in rows]


# ── the decision record ───────────────────────────────────────────────────

def _runtime_subject(gate) -> Optional[dict]:
    """``{name, spec_sha256}`` a register-runtime answer is about: the gate's
    ``subject_runtime`` and the spec proposed under that name NOW (the owner
    answers about the spec he was shown). None when the gate names none;
    ``spec_sha256`` None when no spec is proposed — that answer allows
    nothing (``check_gate_decision`` refuses it)."""
    name = str(getattr(gate, "subject_runtime", "") or "").strip()
    if not name:
        return None
    try:
        from okuro.inference.runtime_data import proposed_sha256

        sha = proposed_sha256(name)
    except Exception:  # noqa: BLE001 — no store: nothing pinned, nothing allowed
        sha = None
    return {"name": name, "spec_sha256": sha}


def _subject_of(part_hashes: list, recipe: Optional[dict], runtime: Optional[dict]) -> dict:
    """What a record's ``subject_hash`` hashes — a record with no runtime
    hashes exactly what it hashed before runtimes existed."""
    subj: dict = {"parts": part_hashes, "recipe": recipe}
    if runtime is not None:
        subj["runtime"] = runtime
    return subj


def decision_record(task, phase_id: int, gate, option, *, actor: str, surface: str,
                    pre_consent_id: str = "") -> dict:
    """The record an answer writes (see module doc). Built BEFORE the option's
    effect is applied, after a Recipe subject is pinned. Never raises on a
    lookup it cannot make: a size or evidence it cannot read is recorded as
    None / [] — and then refuses at the effect, never passes."""
    from okuro.orchestrator.gate_effects import parse_effect

    try:
        stop = parse_effect(getattr(option, "effect", ""))[0] == "stop"
    except ValueError:
        stop = False
    parts = [_part(st) for st in guarded_parts(task, phase_id, gate)]
    rec: dict = {"gate": gate.id, "phase_id": phase_id, "rev": plan_rev(task),
                 "invariant": gate_invariant(gate), "option": option.id, "stop": stop,
                 "actor": actor, "surface": surface,
                 "basis_sha": getattr(gate, "subject_sha256", "") or "",
                 "basis_artifact": getattr(gate, "subject_artifact_id", "") or "",
                 "at": _now()}
    if parts:
        rec["parts"] = parts
    rid = str(getattr(gate, "subject_recipe_id", "") or "").strip()
    ver = str(getattr(gate, "subject_recipe_version", "") or "").strip()
    if rid and ver.isdigit():
        rec["recipe"] = {"recipe_id": rid, "version": int(ver)}
    runtime = _runtime_subject(gate)
    if runtime is not None:
        rec["runtime"] = runtime
    rec["subject_hash"] = subject_hash(_subject_of([p["subject_hash"] for p in parts],
                                                   rec.get("recipe"), runtime))
    rec[GB_UNIT] = DECIMAL                      # parts' size_gb: decimal GB
    request_ids = {p["request_id"] for p in parts if p.get("request_id")}
    request_ids |= _task_request_ids(task)
    pc = getattr(task, "pre_consent", None) or {}
    if pre_consent_id:
        # The yes was given in advance where the pre-consent was given (the
        # Try); "via" says it was applied from that pre-consent.
        rec["pre_consent_id"] = pre_consent_id
        rec["surface"] = str(pc.get("surface") or surface)
        rec["via"] = SURFACE_PRE_CONSENT
        rec["licence_evidence"] = list(pc.get("licence_evidence") or [])
    else:
        rec["licence_evidence"] = _evidence_rows(request_ids=sorted(request_ids))
    return rec


def _task_request_ids(task) -> set[str]:
    """The onboarding request(s) a task serves: its request binding (P4,
    ``onboarding_binding.request_id_of`` — a planned run's
    ``onboarding_request_id`` or a retired drawn run's param) and a drawn
    workflow's ``request_id`` param."""
    from okuro.orchestrator.onboarding_binding import request_id_of

    wp = getattr(task, "workflow_params", None) or {}
    return {r for r in (request_id_of(task), str(wp.get("request_id") or "")) if r}


def decision_of(task, gate_id: str, phase_id: Optional[int] = None) -> Optional[dict]:
    """The newest ADR's decision record for the gate ``gate_id`` names on step
    ``phase_id`` — None = the gate the id names now
    (``gate_identity.phase_of``); a record of an older, retired or void gate
    under the same id is never its answer. None = no record — an answer
    written before B1, which no effect accepts."""
    from okuro.orchestrator.gate_identity import adrs_of

    for adr in reversed(adrs_of(task, gate_id, phase_id)):
        d = adr.get("decision")
        return dict(d) if isinstance(d, dict) else None
    return None


def answered_by(adr: dict) -> str:
    """Who locked an ADR: the record's actor, "policy"/"autopilot" from legacy
    markers, else "unknown" — an answer from before B1 is unprovable, never
    assumed to be the owner's."""
    d = adr.get("decision") if isinstance(adr.get("decision"), dict) else {}
    if d.get("actor"):
        return str(d["actor"])
    if adr.get("resolved_by"):
        return str(adr["resolved_by"])
    if str(adr.get("selected_rationale") or "").startswith("autopilot:"):
        return AUTOPILOT
    return UNKNOWN


def _gate_by_id(task, gate_id: str, phase_id=None):
    """The gate a decision record is about: ``gate_id`` on the record's own
    step (``phase_id``), else the gate the id names now."""
    from okuro.orchestrator.gate_identity import gate_of, holders

    if phase_id not in (None, ""):
        p = next((p for p in holders(task, gate_id) if str(p.id) == str(phase_id)), None)
        if p is not None:
            return p.decision_gate
    return gate_of(task, gate_id)


def _ran_args(subtask) -> Optional[dict]:
    """The args a part that already started ran with (its consumed copy):
    a later step rewriting the args file does not change what was
    downloaded. None = not started (read :func:`effective_args`)."""
    from okuro.orchestrator.job_step import job_spec

    run = getattr(subtask, "job_run", None) or {}
    used = run.get("args_file")
    if not used or getattr(subtask, "status", "") not in ("done", "waiting_job", "running"):
        return None
    try:
        data = json.loads(Path(used).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return {**data, **dict(job_spec(subtask).get("args") or {})}


def _subject_words(subject: dict) -> str:
    s = subject or {}
    return f"{s.get('catalog_id') or '?'}" + (f" / {s['file']}" if s.get("file") else "")


def _subject_change(task, d: dict, **size_kw) -> Optional[str]:
    """What changed in the subject a yes was given for, in plain words, or
    None: every part it named still in the plan (not replaced), with the
    same subject hash and no bigger, and the same Recipe version."""
    gate = _gate_by_id(task, str(d.get("gate") or ""), d.get("phase_id"))
    if gate is None:
        return "that question is no longer in the plan"
    subs = {str(st.id): st for p in getattr(task, "phases", None) or [] for st in p.subtasks}
    hashes = []
    for rec in d.get("parts") or []:
        sid = str(rec.get("subtask_id") or "")
        st = subs.get(sid)
        if st is None or getattr(st, "status", "") in ("superseded", "skipped"):
            return f"step {sid} you allowed was replaced"
        if "subject_hash" not in rec:
            continue                      # an accept-anyway part: no subject
        cur = _part(st, _ran_args(st), **size_kw)
        if cur["subject_hash"] != recorded_hash(rec):
            return (f"step {sid} now downloads {_subject_words(cur['subject'])} instead of "
                    f"{_subject_words(rec.get('subject') or {})}")
        # the yes in decimal GB (a record from before 2026-10-12: its 1024**3 GB)
        allowed, actual = gb_in(d, "size_gb", rec.get("size_gb")), cur["size_gb"]
        if allowed is not None and actual is None:
            return f"the size of step {sid} is no longer known"
        if allowed is not None and actual > float(allowed) + 1e-9:
            return (f"step {sid} is bigger now: {actual:.1f} GB instead of "
                    f"{float(allowed):.1f} GB")
        hashes.append(rec["subject_hash"])        # the same download: the record's own hash
    rid = str(getattr(gate, "subject_recipe_id", "") or "").strip()
    ver = str(getattr(gate, "subject_recipe_version", "") or "").strip()
    now = {"recipe_id": rid, "version": int(ver)} if rid and ver.isdigit() else None
    was = d.get("recipe")
    from okuro.orchestrator import golive as _gl

    if was and d.get("answer") and _gl.applies(gate):
        # Go-live per Recipe: the record is about ONE Recipe of the question;
        # it holds while the question still holds that answer for it.
        now = was if any(q["recipe_id"] == was["recipe_id"]
                         and int(q["version"]) == int(was["version"])
                         and q.get("answer") == d.get("answer")
                         for q in _gl.questions(task, gate)) else None
    if (was or now) and now != was:
        def _rw(r):
            return f"{r['recipe_id']} v{r['version']}" if r else "no Recipe"
        return f"the Recipe it is about changed: {_rw(now)} instead of {_rw(was)}"
    rt_now = str(getattr(gate, "subject_runtime", "") or "").strip()
    rt_was = d.get("runtime")
    if (rt_now or rt_was) and rt_now != str((rt_was or {}).get("name") or ""):
        return (f"the runtime it is about changed: {rt_now or 'none'} instead of "
                f"{(rt_was or {}).get('name') or 'none'}")
    if d.get("subject_hash") and len(hashes) == len(d.get("parts") or []) and \
            subject_hash(_subject_of(hashes, was, rt_was)) != d["subject_hash"]:
        return "what it is about changed"
    return None


def answer_lapsed(task, d: dict, **size_kw) -> Optional[str]:
    """Why a plan change since an answer means the yes no longer covers
    what it was given for, or None (D2 = A, refined by the owner on
    2026-10-12 after task-20261012-104210 dead-ended).

    The yes stays valid across a plan change when the consented subject is
    unchanged: every part it named is still in the plan, with the same
    subject hash, no bigger than at the answer, and the same Recipe version
    (:func:`_subject_change`). A plan change alone — a follow-up appended, a
    later step re-planned — never voids it. The words say what changed; the
    engine asks the question again with them (``job_step.reask_consent``)."""
    if d.get("rev") == plan_rev(task):
        return None
    why = _subject_change(task, d, **size_kw)
    if why is None:
        return None
    return f"the plan changed after you answered gate {d.get('gate')}, and {why}"


def _stale_or_foreign(task, d: dict, **size_kw) -> Optional[str]:
    """Why a decision record no longer authorises anything, or None."""
    if d.get("actor") != OWNER:
        who = answered_by({"decision": d})
        return (f"the answer to gate {d.get('gate')} came from {who}, and only your own "
                "answer allows this")
    if d.get("surface") and d["surface"] not in OWNER_SURFACES:
        return f"the answer to gate {d.get('gate')} came through {d['surface']!r}, not you"
    if d.get("stop"):
        return f"gate {d.get('gate')} was answered stop"
    return answer_lapsed(task, d, **size_kw)


# ── pre-consent (D1=B: downloads only, named subject + GB budget) ─────────

def validate_pre_consent(raw: dict, *, surface: str) -> dict:
    """The owner's pre-consent from an owner entry point, checked and shaped.

    ``raw``: ``{subjects: [{catalog_id, file?, nodes?}], budget_gb,
    licence_checked: true}``. ``licence_checked`` is the owner's own tick
    "I have checked the licence myself" (776c7b47) — required. Raises
    ValueError. Licence evidence is attached by :func:`record_licence_evidence`.
    """
    from okuro.ai_models.licence_evidence import CONFIRM_LABEL

    if surface not in OWNER_SURFACES or surface == SURFACE_PRE_CONSENT:
        raise ValueError(f"a pre-consent is the owner's — {surface!r} is not an owner surface")
    if not isinstance(raw, dict):
        raise ValueError("pre_consent must be an object {subjects, budget_gb, licence_checked}")
    subs = raw.get("subjects")
    if not isinstance(subs, list) or not subs:
        raise ValueError("pre_consent.subjects names at least one model "
                         "({catalog_id, file?, nodes?})")
    subjects = []
    for s in subs:
        if not isinstance(s, dict) or not str(s.get("catalog_id") or "").strip():
            raise ValueError("every pre_consent subject needs a catalog_id")
        nodes = s.get("nodes") or []
        if not isinstance(nodes, list) or not all(isinstance(n, str) and n for n in nodes):
            raise ValueError("pre_consent subject nodes must be a list of git URLs")
        from okuro.ai_models.refs import parse_model_ref

        ref = parse_model_ref(s["catalog_id"], s.get("file"))     # ValueError: refused
        subjects.append({"catalog_id": ref.catalog_id, "file": ref.file or "",
                         "nodes": sorted(nodes)})
    try:
        budget = float(raw.get("budget_gb"))
    except (TypeError, ValueError):
        raise ValueError("pre_consent.budget_gb is a number of GB") from None
    if not budget > 0:
        raise ValueError("pre_consent.budget_gb must be more than 0")
    if raw.get("licence_checked") is not True:
        raise ValueError(f"pre_consent needs the owner's own tick: "
                         f"licence_checked=true (\"{CONFIRM_LABEL}\")")
    return {"id": f"pc-{uuid.uuid4().hex[:12]}", "covers": "downloads",
            "subjects": subjects, "budget_gb": budget, GB_UNIT: DECIMAL,
            "licence_checked": True,
            "confirm_label": CONFIRM_LABEL, "licence_evidence": [],
            "given_by": OWNER, "surface": surface, "at": _now()}


def record_licence_evidence(pc: dict, *, db=None, fetch: Optional[Callable] = None) -> dict:
    """Store the licence evidence of every pre-consented model (who, when,
    URL, snapshot sha256 — ``licence_evidence.record_acceptance``) and keep
    the rows on the pre-consent. A text that cannot be fetched is stored as
    that fact, as on a Try."""
    from okuro.ai_models import licence_evidence as LE

    if db is None:
        from okuro.db import get_db

        db = get_db()
    rows: list = []
    for s in pc.get("subjects") or []:
        cid = s["catalog_id"]
        try:
            row = db.fetchone("SELECT * FROM model_discoveries WHERE catalog_id = ?", (cid,))
            row = dict(row) if row else {"catalog_id": cid}
        except Exception:  # noqa: BLE001 — no discovery table: the id alone
            row = {"catalog_id": cid}
        out = LE.record_acceptance(db, row, accepted_by=OWNER, request_id=None, fetch=fetch)
        rows += [{k: d.get(k) for k in ("acceptance_id", "catalog_id", "role", "accepted_by",
                                        "accepted_at", "snapshot_url", "snapshot_sha256",
                                        "fetch_error")} for d in out.get("documents") or []]
    return {**pc, "licence_evidence": rows}


def check_pre_consent_record(pc: Optional[dict]) -> dict:
    """A stored pre-consent, re-checked for shape (create_task / load).
    {} for none. Raises ValueError on one no owner entry point could write."""
    if not pc:
        return {}
    if not isinstance(pc, dict):
        raise ValueError("pre_consent must be an object")
    if pc.get("given_by") != OWNER or pc.get("surface") not in OWNER_SURFACES \
            or pc.get("surface") == SURFACE_PRE_CONSENT:
        raise ValueError("a pre-consent is given by the owner from an owner surface")
    if pc.get("licence_checked") is not True:
        raise ValueError("a pre-consent carries the owner's licence tick")
    if not pc.get("subjects") or not pc.get("id"):
        raise ValueError("a pre-consent names its subjects and has an id")
    float(pc.get("budget_gb"))
    return dict(pc)


def _pre_consent_used_gb(task, exclude: Iterable[str] = ()) -> float:
    pc_id = (getattr(task, "pre_consent", None) or {}).get("id")
    skip = set(exclude)
    used = 0.0
    for p in getattr(task, "phases", None) or []:
        for st in p.subtasks:
            if st.id in skip:
                continue
            c = (getattr(st, "job_run", None) or {}).get("consent") or {}
            if pc_id and c.get("basis") == f"pre-consent:{pc_id}":
                used += gb_in(c, "gb") or 0.0
    return used


#: Why a pre-consent does not cover a download, as a code (the feed words
#: it) — :func:`pre_consent_gap`.
GAP_NONE, GAP_INVALID, GAP_EVIDENCE = "no_pre_consent", "invalid", "no_evidence"
GAP_MODEL, GAP_NODES, GAP_UNKNOWN_SIZE, GAP_OVER = (
    "other_model", "nodes", "unknown_size", "over_budget")


def _covers(allowed: dict, subject: dict) -> bool:
    """An allowed subject (pre-consent / a recorded part) covers ``subject``:
    the same repo, and the same file unless it allowed the whole repo — both
    read in the one reference grammar."""
    a = job_subject(allowed)
    return a["catalog_id"] == subject["catalog_id"] and (not a["file"]
                                                         or a["file"] == subject["file"])


def _gap(task, parts: list, exclude: Iterable[str] = ()) -> Optional[tuple[str, str]]:
    """``(code, plain words)`` when the task's pre-consent does not cover
    every part (subject + total size within what is left of the budget)."""
    pc = getattr(task, "pre_consent", None) or {}
    if not pc:
        return GAP_NONE, "no pre-consent was given for this task"
    try:
        check_pre_consent_record(pc)
    except (TypeError, ValueError) as exc:
        return GAP_INVALID, f"the pre-consent is not valid: {exc}"
    if not pc.get("licence_evidence"):
        return GAP_EVIDENCE, "the pre-consent carries no licence evidence"
    total = 0.0
    for part in parts:
        s = part["subject"]
        hit = next((x for x in pc["subjects"] if _covers(x, s)), None)
        if hit is None:
            return GAP_MODEL, (f"{s['catalog_id']}{(' / ' + s['file']) if s['file'] else ''} "
                               f"is not the model you allowed in advance")
        extra = sorted(set(s["nodes"]) - set(hit.get("nodes") or []))
        if extra:
            return GAP_NODES, f"node packs you did not allow in advance: {', '.join(extra)}"
        if part.get("size_gb") is None:
            return GAP_UNKNOWN_SIZE, (f"the size of {s['catalog_id']} is unknown — okuro does "
                                      "not start a download of unknown size")
        total += float(part["size_gb"])
    used = _pre_consent_used_gb(task, exclude)
    budget = gb_in(pc, "budget_gb")
    if used + total > budget + 1e-9:
        return GAP_OVER, (f"Download bigger than you allowed: {used + total:.1f} GB instead "
                          f"of {budget:.1f} GB")
    return None


#: A pull stopped at its byte cap carries the owner's new cap here (O9 = A):
#: GB its next run may write in total. ``job_step.start`` turns it into
#: ``max_bytes`` whatever the basis — the owner's yes is a cap too.
ALLOWED_KEY = "allowed_gb"
AMOUNT_GB = "gb"


def check_amount(option, amount_gb) -> Optional[float]:
    """The number an answer carries: required (positive, finite — never
    unlimited) by an ``amount: "gb"`` option, refused by any other.
    Raises ValueError (the gate stays pending)."""
    import math

    wants = str(getattr(option, "amount", "") or "") == AMOUNT_GB
    if not wants:
        if amount_gb is not None:
            raise ValueError(f"the answer {option.id!r} takes no GB amount")
        return None
    try:
        gb = float(amount_gb)
    except (TypeError, ValueError):
        gb = float("nan")
    if not math.isfinite(gb) or gb <= 0:
        raise ValueError("enter how many GB more okuro may download — a number above 0 "
                         "(never unlimited)")
    return round(gb, 3)


def apply_size_answer(task, phase_id: int, gate, option, amount_gb: Optional[float]) -> dict:
    """An owner's continue answer to a download question about steps that
    stopped at their byte cap (``job_run.over_cap``): each such step's cap
    becomes the bytes it wrote + ``amount_gb`` (an "allow up to M GB more"),
    or its listed size (an "allow the real size"), written as
    :data:`ALLOWED_KEY` and :data:`MEASURED_KEY` into its args so the
    decision record binds to it. Mutates ``task`` in memory (the caller
    saves). Returns ``{amount_gb, allowed_gb}`` or {}."""
    from okuro.orchestrator.gate_effects import parse_effect

    if gate_invariant(gate) != CONSENT:
        return {}
    try:
        if parse_effect(getattr(option, "effect", ""))[0] == "stop":
            return {}
    except ValueError:
        return {}
    out: dict = {}
    for st in guarded_parts(task, phase_id, gate):
        over = (getattr(st, "job_run", None) or {}).get("over_cap") or {}
        if not over:
            continue
        args = dict((st.job or {}).get("args") or {})
        if amount_gb is not None:
            allowed = round(gb_of(over.get("written_bytes") or 0) + amount_gb, 3)
        else:
            allowed = gb_in(args, MEASURED_KEY) if args.get(MEASURED_KEY) else None
            if not allowed:
                continue                   # no number: X03 refuses at the effect
        st.job = {**dict(st.job or {}), "args": stamped({**args, ALLOWED_KEY: allowed,
                                                         MEASURED_KEY: allowed})}
        out = {"allowed_gb": allowed}
        if amount_gb is not None:
            out["amount_gb"] = amount_gb
    return out


def pre_consent_remaining_bytes(task, *, exclude: Iterable[str] = ()) -> int:
    """Bytes of the owner's Try permission not yet used by the task's other
    pulls — the byte cap a pull under it runs with (O3 = C)."""
    pc = getattr(task, "pre_consent", None) or {}
    # A pre-consent from before 2026-10-12 keeps its exact byte cap: its
    # budget_gb counted 1024**3 bytes (okuro.units.gb_in).
    left = (gb_in(pc, "budget_gb") or 0.0) - _pre_consent_used_gb(task, exclude)
    return max(0, bytes_of(left))


def pre_consent_check(task, parts: list, *, exclude: Iterable[str] = ()) -> Optional[str]:
    """None when the task's pre-consent covers every part (subject + total
    size within what is left of the budget); else why not, in plain words."""
    gap = _gap(task, parts, exclude)
    return gap[1] if gap else None


def pre_consent_gap(task, phase_id: int, gate) -> Optional[str]:
    """Why the task's pre-consent does not answer this download question —
    a ``GAP_*`` code — or None (it does, or there is no pre-consent, or it
    is not a download question). The feed words the code."""
    if gate_invariant(gate) != CONSENT or not getattr(task, "pre_consent", None):
        return None
    parts = [_part(st) for st in guarded_parts(task, phase_id, gate)]
    if not parts:
        return None
    gap = _gap(task, parts)
    return gap[0] if gap else None


def pre_consent_option(task, phase_id: int, gate) -> Optional[str]:
    """The option the owner's pre-consent answers on a consent-download gate,
    or None (no pre-consent, not a download gate, not covered, or the gate has
    no single continue option). Make-live is never answered this way."""
    if gate_invariant(gate) != CONSENT or not getattr(task, "pre_consent", None):
        return None
    parts = [_part(st) for st in guarded_parts(task, phase_id, gate)]
    if not parts or pre_consent_check(task, parts) is not None:
        return None
    from okuro.orchestrator.gate_effects import parse_effect

    go = []
    for o in gate.options:
        try:
            kind, _ = parse_effect(getattr(o, "effect", ""))
        except ValueError:
            continue
        if kind == "continue" and not getattr(o, "sets_recipe_live", False):
            go.append(o)
    if len(go) > 1:
        go = [o for o in go if o.recommended] or go
    return go[0].id if len(go) == 1 else None


# ── effect: job start (download) ──────────────────────────────────────────

#: How every download refusal at job start begins — the engine's revive of a
#: run parked by an older engine on such a refusal recognises it by this.
REFUSED_PREFIX = "Download blocked — no permission given"


def check_job_consent(task, subtask, guarded: list[str], args: Optional[dict] = None,
                      **size_kw) -> dict:
    """The download guard at job start (D7). Raises ``replan.InvariantRefused``
    (permanent, ``consent``) unless, for every invariant guarding this job:
    the task's pre-consent covers it (consent-download only), or the owner
    answered a gate for it — on this phase or an earlier one, not stop, at the
    current plan revision, naming THIS step with the same subject, and the
    download is no bigger than at the answer (X03). Returns the basis,
    ``{"basis": "gate:<id>" | "pre-consent:<id>", "gb": size}`` — size in
    decimal GB, stamped (okuro.units)."""
    from okuro.orchestrator.replan import InvariantRefused

    phase_id = next((p.id for p in task.phases
                     if any(st.id == subtask.id for st in p.subtasks)), None)
    part = _part(subtask, args, **size_kw)
    kind = part["kind"]
    out: dict = {}
    for name in guarded:
        why = "no answer from you on this step or an earlier one"
        gate_id, gate_phase = "", None
        if name == CONSENT and getattr(task, "pre_consent", None):
            pc_why = pre_consent_check(task, [part], exclude=[subtask.id])
            if pc_why is None:
                out = stamped({"basis": f"pre-consent:{task.pre_consent['id']}",
                               "gb": part["size_gb"]})
                continue
            why = f"your pre-consent does not cover it: {pc_why}"
        ok = False
        for p in sorted(task.phases, key=lambda p: p.id):
            g = p.decision_gate
            if g is None or phase_id is None or p.id > phase_id or g.status != "resolved":
                continue
            if not (gate_invariant(g) == name or (not g.invariant and p.id == phase_id)):
                continue
            gate_id, gate_phase = g.id, p.id
            d = decision_of(task, g.id, p.id)
            if d is None:
                why = (f"gate {g.id} was answered before answers were recorded with who "
                       "gave them — it cannot prove it was you")
                continue
            bad = _stale_or_foreign(task, d, **size_kw)
            if bad:
                why = bad
                continue
            mine = next((x for x in d.get("parts") or [] if x.get("subtask_id") == subtask.id),
                        None)
            if mine is None:
                why = f"your answer to gate {g.id} was not about step {subtask.id}"
                continue
            if recorded_hash(mine) != part["subject_hash"]:
                why = (f"step {subtask.id} now downloads something else than what you "
                       f"allowed at gate {g.id}")
                continue
            allowed, actual = gb_in(d, "size_gb", mine.get("size_gb")), part["size_gb"]
            if actual is None or allowed is None:
                # okuro does not start a download of unknown size: a size that
                # is not known cannot be held against what you allowed (X03)
                why = (f"okuro does not start a download of unknown size (size when you "
                       f"answered: {allowed}, now: {actual})")
                continue
            if actual > float(allowed) + 1e-9:
                why = (f"Download bigger than you allowed: {actual:.1f} GB instead of "
                       f"{float(allowed):.1f} GB")
                continue
            ok = True
            out = stamped({"basis": f"gate:{g.id}", "gb": actual})
            break
        if not ok:
            raise InvariantRefused(
                f"{REFUSED_PREFIX}: job {kind!r} of step {subtask.id} "
                f"needs the owner's answer first (invariant {name}: {why})",
                why=why, gate_id=gate_id, invariant=name, gate_phase=gate_phase)
    return out


# ── effect: an agent's MCP download / install (model_pull, node packs) ───

def _pack_repo(item) -> str:
    """The git repo a node pack names — a URL or ``{"repo", "ref"}``, as
    ``comfy_nodes`` reads both — without a trailing ``/`` or ``.git``: two
    spellings of one repo are one pack. Packs are checked by name (O7 = A)."""
    repo = item.get("repo") if isinstance(item, dict) else item
    return str(repo or "").strip().rstrip("/").removesuffix(".git")


def try_basis(task_id: str, tasks_dir: Optional[Path] = None,
              request_id: str = "") -> Optional[dict]:
    """``{basis: "try:<request>", task_id, request_id}`` when ``task_id`` is a
    run a Try started on the v3 workflow (``onboarding_binding.is_try_run``)
    — for ``request_id`` when one is named — else None.

    OWNER DECISION D1 = A (2026-10-22, memory ce08cbfc): (a) the Try covers
    everything the model needs — downloads, node packs, a newer ComfyUI, pip,
    an adapter's base model, any size; (b) a new Module and a new runtime go
    live WITH the owner's verdict, not as separate asks. So inside such a run
    the Try is the decision for those effects; the verdict stays the only live
    switch. Keyed on the TASK of the calling step (work identity), never on a
    tool envelope or on a ref an agent writes."""
    tdir = Path(tasks_dir) if tasks_dir is not None else _tasks_dir()
    if not task_id or not (tdir / task_id / "task.yaml").exists():
        return None
    run = _try_run_of(task_id, tdir)
    if run is None or not run[0]:
        return None
    rid = run[1]
    if request_id and request_id != rid:
        return None
    return {"basis": f"try:{rid}", "task_id": task_id, "request_id": rid}


#: task.yaml path -> (stat signature, (is a Try-started v3 run, request id)).
#: Bounded: one entry per task asked about, oldest dropped past the cap.
_TRY_RUN_CACHE: "dict[str, tuple[tuple, tuple[bool, str]]]" = {}
_TRY_RUN_CACHE_MAX = 512
_TRY_RUN_LOCK = threading.Lock()


def _try_run_of(task_id: str, tdir: Path) -> Optional[tuple[bool, str]]:
    """``(is_try_run, request_id_of)`` of the task, re-read only when its
    task.yaml changed. None when the file is gone.

    WHY A CACHE. The GPU owner verifies every data runtime on every
    housekeeping pass (``runtime_data.honoured``, every 10 s), and each
    verification parsed the run's whole task.yaml through ``load_task`` —
    measured 2026-11-28 on main 94df5cc09: 7 runtime rows, 53 ms a pass, 97 %
    of it YAML. Both answers come only from task.yaml's
    ``onboarding_request_id`` / ``workflow_id`` / ``workflow_params``, so while
    the file is unchanged a pass costs one ``stat`` per row. The signature
    holds inode, size, mtime and ctime in ns: task writers replace the file
    atomically (a new inode), and an in-place rewrite moves the times."""
    path = tdir / task_id / "task.yaml"
    try:
        st = path.stat()
    except OSError:
        return None
    key = str(path)
    sig = (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    with _TRY_RUN_LOCK:
        hit = _TRY_RUN_CACHE.get(key)
    if hit is not None and hit[0] == sig:
        return hit[1]
    from okuro.orchestrator.onboarding_binding import is_try_run, request_id_of
    from okuro.orchestrator.state import load_task

    task = load_task(task_id, tdir)
    out = (bool(is_try_run(task)), str(request_id_of(task) or ""))
    with _TRY_RUN_LOCK:
        _TRY_RUN_CACHE.pop(key, None)
        _TRY_RUN_CACHE[key] = (sig, out)
        while len(_TRY_RUN_CACHE) > _TRY_RUN_CACHE_MAX:
            _TRY_RUN_CACHE.pop(next(iter(_TRY_RUN_CACHE)))
    return out


#: The MCP tools whose bytes a Try-started v3 run's Try covers (D1 (a)): its
#: own downloads, node packs, and ComfyUI itself — a first install or a newer
#: revision built beside the live one (``comfy_install``).
TRY_COVERED_TOOLS = ("model_pull", "comfy_install_nodes", "comfy_install")


def try_covers(tool: str, task_id: str, tasks_dir: Path,
               size_gb: Optional[float] = None) -> Optional[dict]:
    """The Try's cover for ``tool`` called by a step of task ``task_id``, or
    None (then the owner's decision_ref rule decides, unchanged): only a
    :data:`TRY_COVERED_TOOLS` tool, only inside a Try-started v3 run
    (:func:`try_basis`)."""
    if tool not in TRY_COVERED_TOOLS:
        return None
    basis = try_basis(task_id, tasks_dir)
    if basis is None:
        return None
    return stamped({"basis": basis["basis"], "gb": size_gb})


def check_tool_download(args: dict, size_gb: Optional[float], *, decision_ref: str = "",
                        tasks_dir: Optional[Path] = None, identity=None,
                        tool: str = "") -> dict:
    """An agent's download or install through an MCP tool (D7: a decision
    per part) — the ONE check every such tool runs before a byte moves
    (F1: ``model_pull``, ``comfy_install_nodes``, ``comfy_install``; the
    sweep in tests/orchestrator/test_f1_download_tools_consent.py holds every
    handler to it). Allowed only when ``decision_ref`` = ``gate:<task>/<gate>``
    names an owner's current consent-download answer that covers it (and, for
    a dispatched part, the gate is of its own task):

    * a model (``catalog_id``): a recorded part of the same subject at no
      smaller size;
    * git repos cloned with their requirements (``nodes`` — node packs, and
      ComfyUI itself): every repo named by a recorded part of that answer.
      Their size is not counted (O7 = A).

    A tool's own ``consent`` flag is an agent's word and never enough; the
    task's pre-consent never covers an agent's own call (O8 = A) — EXCEPT a
    ``tool`` the Try covers inside a Try-started v3 run (owner D1(a),
    :func:`try_covers`). Raises :class:`AuthorityRefused` with the reason."""
    from okuro.orchestrator.state import load_task

    tdir = Path(tasks_dir) if tasks_dir is not None else _tasks_dir()
    subject = job_subject(args)
    packs = sorted({_pack_repo(n) for n in (args or {}).get("nodes") or []} - {""})
    if identity is None:
        try:
            from okuro.sense.work_identity import resolve_work_identity

            identity = resolve_work_identity()
        except Exception:  # noqa: BLE001
            identity = None
    caller_task = str(getattr(identity, "task_id", "") or "")
    covered = try_covers(tool, caller_task, tdir, size_gb)
    if covered is not None:
        return covered
    # O8 = A (owner, 2026-10-12): outside a Try-started v3 run the Try
    # permission covers the run's PLANNED pull steps only (check_job_consent).
    # An agent's own call names the owner's own answer.
    ref = str(decision_ref or "").strip()
    if not ref.startswith("gate:") or "/" not in ref:
        raise AuthorityRefused(
            "Only you can give download permission: an agent's download or install "
            "(model_pull, comfy_install_nodes, comfy_install) needs "
            "decision_ref=gate:<task>/<gate> (your own answer to a consent-download "
            "question that names exactly this download); your advance permission on Try "
            "covers the run's planned download steps only. Ask the owner, or let the owner "
            "run it from the okuro CLI.")
    if not subject["catalog_id"] and not packs:
        raise AuthorityRefused("this call names nothing to download")
    task_id, gate_id = ref[len("gate:"):].split("/", 1)
    if caller_task and task_id != caller_task:
        raise AuthorityRefused(f"a part of task {caller_task} cannot use task {task_id}'s answer")
    if not task_id or not (tdir / task_id).exists():
        raise AuthorityRefused(f"no orchestrator task {task_id!r}")
    task = load_task(task_id, tdir)
    from okuro.orchestrator.gate_identity import gate_of

    gate = gate_of(task, gate_id)
    if gate is None or gate.status != "resolved":
        raise AuthorityRefused(f"gate {gate_id} of {task_id} is not answered")
    if gate_invariant(gate) != CONSENT:
        raise AuthorityRefused(f"gate {gate_id} is not a download question")
    d = decision_of(task, gate_id)
    if d is None:
        raise AuthorityRefused(f"gate {gate_id} has no record of who answered it")
    bad = _stale_or_foreign(task, d)
    if bad:
        raise AuthorityRefused(bad)
    parts = [x for x in d.get("parts") or [] if isinstance(x.get("subject"), dict)]
    named = {_pack_repo(n) for x in parts for n in x["subject"].get("nodes") or []}
    missing = [p for p in packs if p not in named]
    if missing:
        raise AuthorityRefused(f"your answer to gate {gate_id} did not allow "
                               f"{', '.join(missing)}")
    if not subject["catalog_id"]:
        return stamped({"basis": f"gate:{gate_id}", "gb": None})
    hit = next((x for x in parts if _covers(x["subject"], subject)), None)
    if hit is None:
        raise AuthorityRefused(f"your answer to gate {gate_id} did not allow "
                               f"{subject['catalog_id']}")
    allowed = gb_in(d, "size_gb", hit.get("size_gb"))
    if size_gb is None or allowed is None:
        raise AuthorityRefused("the size of this download is unknown — okuro does not start "
                               "a download of unknown size")
    if size_gb > allowed + 1e-9:
        raise AuthorityRefused(f"Download bigger than you allowed: {size_gb:.1f} GB instead "
                               f"of {allowed:.1f} GB")
    return stamped({"basis": f"gate:{gate_id}", "gb": size_gb})


def _tasks_dir() -> Path:
    import os

    from okuro.db.engine import okuro_home

    root = Path(os.environ.get("OKURO_ROOT", str(okuro_home() / "orchestrator")))
    return root / "tasks"


# ── effect: Recipes and Modules (recipes.check_decision_ref) ──────────────

#: What a gate decision may authorise, per effect. "record" = an audit row
#: that moves nothing (recipes.record_gate_decision): any resolved gate.
PURPOSES = ("set_live", "module_live", "module_create", "module_ports", "lever_vocab",
            "register_runtime", "record", "any")


def check_gate_decision(task, gate, *, purpose: str, recipe: Optional[tuple] = None,
                        module_id: str = "", request_id: str = "",
                        caller_task_id: str = "", runtime: Optional[tuple] = None) -> dict:
    """Verify that ``gate`` of ``task`` authorises ``purpose`` (item 4 / D7).

    * every purpose but ``record``: the newest answer to the gate was the
      OWNER's (decision record, owner surface), not stop, at the current plan
      revision; a dispatched part may only use its own task's answer.
    * ``set_live``: a make-live answer whose Recipe subject is exactly
      ``recipe`` = (recipe_id, version).
    * ``module_live``: a make-live answer about a Recipe of ``module_id``.
    * ``module_create`` / ``module_ports``: a consent-download or make-live
      answer; ``request_id``, when both sides name one, must match.
    * ``register_runtime``: a register-runtime answer whose record pins
      exactly ``runtime`` = (name, spec_sha256).
    Raises :class:`AuthorityRefused`. Returns the decision record."""
    if purpose not in PURPOSES:
        raise AuthorityRefused(f"unknown decision purpose {purpose!r}")
    if caller_task_id and caller_task_id != task.id:
        raise AuthorityRefused(f"a part of task {caller_task_id} cannot use task {task.id}'s "
                               "answer")
    from okuro.orchestrator.gate_identity import phase_holding

    held = phase_holding(task, gate)
    pid = held.id if held is not None else None
    if purpose == "record":
        return decision_of(task, gate.id, pid) or {}
    from okuro.orchestrator import golive as _gl

    per_recipe = _gl.applies(gate) and _gl.has_answers(gate)
    # B3 — an answer whose step a plan change replaced is void: it no longer
    # authorises anything, whatever its record says. Go-live per Recipe: one
    # Recipe's answer is in force while the question still waits on the others.
    status = str(getattr(gate, "status", "") or "")
    if status != "resolved" and not (per_recipe and status == "pending"):
        raise AuthorityRefused(f"gate {gate.id} is {getattr(gate, 'status', '')!r}, not an "
                               "answer in force — a replaced step's answer allows nothing")
    if per_recipe and purpose in ("set_live", "module_live", "any"):
        # Only the owner's live answer about THAT Recipe (or a Recipe of
        # that Module) counts — never another Recipe's answer.
        d = _gl.decision_for(task, gate, recipe=recipe if purpose == "set_live" else None,
                             module_id=module_id if purpose == "module_live" else "")
        if d is None:
            what = (f"{recipe[0]} v{recipe[1]}" if recipe and purpose == "set_live"
                    else f"a Recipe of Module {module_id}" if module_id else "any Recipe")
            raise AuthorityRefused(f"gate {gate.id} has no live answer of yours about {what}")
    else:
        d = decision_of(task, gate.id, pid)
    if d is None:
        raise AuthorityRefused(f"gate {gate.id} has no record of who answered it — an answer "
                               "from before answers were bound cannot authorise this")
    bad = _stale_or_foreign(task, d)
    if bad:
        raise AuthorityRefused(bad)
    inv = d.get("invariant") or gate_invariant(gate)
    if purpose == "set_live":
        if inv != MAKE_LIVE:
            raise AuthorityRefused(f"gate {gate.id} is not a make-live question — only your "
                                   "make-it-live answer for this Recipe version counts")
        want = {"recipe_id": str(recipe[0]), "version": int(recipe[1])} if recipe else None
        if want is None or d.get("recipe") != want:
            raise AuthorityRefused(
                f"gate {gate.id} decided about {d.get('recipe') or 'no Recipe'}, not "
                f"{want['recipe_id']} v{want['version']}" if want else
                f"gate {gate.id}: no Recipe version named")
    elif purpose == "module_live":
        rec = d.get("recipe") or {}
        if inv != MAKE_LIVE or str(rec.get("recipe_id") or "").split("/", 1)[0] != module_id:
            raise AuthorityRefused(f"gate {gate.id} is not your make-live answer for a Recipe "
                                   f"of Module {module_id}")
    elif purpose in ("module_create", "module_ports"):
        if inv not in (CONSENT, MAKE_LIVE):
            raise AuthorityRefused(f"gate {gate.id} is not a download or make-live question")
        theirs = {p.get("request_id") for p in d.get("parts") or [] if p.get("request_id")}
        theirs |= _task_request_ids(task)
        if request_id and theirs and request_id not in theirs:
            raise AuthorityRefused(f"gate {gate.id} was about request "
                                   f"{', '.join(sorted(theirs))}, not {request_id}")
    elif purpose == "register_runtime":
        if inv != REGISTER_RUNTIME:
            raise AuthorityRefused(f"gate {gate.id} is not a register-runtime question — only "
                                   "your answer about this runtime lets it in")
        asked = {"name": str(runtime[0]), "spec_sha256": str(runtime[1])} if runtime else None
        got = d.get("runtime") or {}
        if asked is None or not got.get("spec_sha256") or got != asked:
            raise AuthorityRefused(
                f"gate {gate.id} decided about runtime {got.get('name') or 'none'} "
                f"(spec {str(got.get('spec_sha256') or 'none')[:12]}), not "
                f"{asked['name']} (spec {asked['spec_sha256'][:12]})" if asked else
                f"gate {gate.id}: no runtime named")
    return d


# ── B3 (I01): "accept anyway" on a failed quality check ───────────────────

#: The ADR ``gate_id`` an accept-anyway answer is recorded under.
ACCEPT_ANYWAY_PREFIX = "accept-anyway-p"


#: The one surface the autopilot accepts through: in-process, in the engine.
ENGINE_SURFACE = "engine"


def check_accept_anyway(actor: str, surface: str = "") -> None:
    """Who may accept work that failed its quality check. "Accept anyway" is
    the one explicit override of a failed check (resume / retry / continue
    can never clear one).

    * the owner, from an owner surface;
    * the autopilot, IN THE ENGINE only (owner decision S1 = B, 2026-10-10):
      it is recorded as actor "autopilot", never as the owner, and an
      autopilot claim from any app / API surface is refused;
    * nobody else — an agent, the run policy or an unknown caller.

    Raises :class:`AuthorityRefused`."""
    if actor == AUTOPILOT and surface == ENGINE_SURFACE:
        return
    if actor != OWNER:
        who = {AUTOPILOT: "the autopilot", POLICY: "the run policy", AGENT: "an AI agent",
               UNKNOWN: "a caller okuro cannot identify"}.get(actor, actor)
        raise AuthorityRefused(
            f"Accepting a step that waits for you is yours alone — {who} "
            "cannot. It stays open: try again with a note, accept anyway, or stop.")
    if surface and surface not in OWNER_SURFACES:
        raise AuthorityRefused(
            f"accept anyway must come from an owner surface ({', '.join(OWNER_SURFACES)}), "
            f"not {surface!r}")


def check_owner_question(actor: str, surface: str = "") -> None:
    """Who may answer a question a part's AI addressed to the owner (owner
    decision A, 2026-10-12; ``owner_questions``): the owner, from an owner
    surface — nobody else. Unlike accept anyway, the autopilot has NO engine
    exception here: it may accept the partial work, never answer the
    question. Raises :class:`AuthorityRefused`."""
    if actor != OWNER:
        who = {AUTOPILOT: "the autopilot", POLICY: "the run policy", AGENT: "an AI agent",
               UNKNOWN: "a caller okuro cannot identify"}.get(actor, actor)
        raise AuthorityRefused(
            f"This question was put to you — {who} cannot answer it. It stays open.")
    if surface and surface not in OWNER_SURFACES:
        raise AuthorityRefused(
            f"an answer to your question must come from an owner surface "
            f"({', '.join(OWNER_SURFACES)}), not {surface!r}")


#: What an accept-anyway answer accepted: a failed quality check (B3 / S1)
#: or a part that failed and produced nothing (B4 / O1).
ACCEPT_CAUSES = ("quality_check", "part_failed")


def accept_anyway_adr(task, phase_id: int, subtask_ids: list, *, actor: str, surface: str,
                      findings: Optional[list] = None, cause: str = "quality_check") -> dict:
    """The ADR an accept-anyway answer writes: who, through which surface, on
    which plan revision, about which steps and how many findings — and what
    was accepted (``cause``): a failed check or a failed part."""
    at = _now()
    findings = list(findings or [])
    cause = coerce(cause, ACCEPT_CAUSES, "quality_check",
                   what="authority.accept_anyway.cause")
    if cause == "part_failed":
        prompt = f"Step {phase_id}: a part failed — accept the failure?"
        rationale = "failure accepted"
    else:
        from okuro.orchestrator.gate_messages import CHECK_FAILED_SUBJECT, step_label

        prompt = f"{CHECK_FAILED_SUBJECT.format(step=step_label(phase_id))} — accept it anyway?"
        rationale = f"accepted despite {len(findings)} finding(s)"
    return {
        "gate_id": f"{ACCEPT_ANYWAY_PREFIX}{phase_id}",
        "phase_id": phase_id,
        "prompt": prompt,
        "options": [{"id": "accept", "label": "accept anyway", "description": ""}],
        "selected_option_id": "accept",
        "selected_label": "accept anyway",
        "selected_rationale": rationale,
        "resolved_at": at,
        "resolved_by": actor,
        "source": "accept_anyway",
        "decision": {"gate": f"{ACCEPT_ANYWAY_PREFIX}{phase_id}", "phase_id": phase_id,
                     "rev": plan_rev(task), "invariant": "", "option": "accept",
                     "stop": False, "actor": actor, "surface": surface, "cause": cause,
                     "parts": [{"subtask_id": str(s)} for s in subtask_ids],
                     "findings": len(findings), "at": at},
    }


# ── HTTP: who is answering ────────────────────────────────────────────────

def answer_surface(headers, *, is_master: bool) -> tuple[str, str]:
    """``(actor, surface)`` of an HTTP answer. The MCP shim marks every call
    (``X-Okuro-Surface: mcp``): an agent. The master token without that mark
    is the owner's web UI or the owner's own script (the same trust the
    Recipe owner_action already uses). Any other credential: an agent."""
    mark = str((headers or {}).get(SURFACE_HEADER, "") or "").strip().lower()
    if mark == "mcp":
        return AGENT, "mcp"
    if is_master:
        return OWNER, "api"
    return AGENT, "api-caller"
