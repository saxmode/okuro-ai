# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: B2 — the strict plan contract every LLM plan source shares
#   (micro, strategic, continuation, re-plan): job steps carry a valid spec
#   (never an AI agent standing in for a job), invariant questions never claim
#   a licence grants use, and okuro — not the planner — writes the words of an
#   invariant question (licence block, size, what each option does). Also the
#   text that TEACHES every planner tier the job + gate schema.
# index: JOB_ROLE | LICENCE_LINE | job_violations | licence_claim_violations |
#   pull_file_problem / file_ref_violations (a pull's named file against the stored
#   manifest, before the consent question) |
#   assert_contract | normalize_job_args | order_after_gpu_jobs |
#   task_catalog_ids / task_licence_urls (the licence links from the TASK's
#   records: accepted licence evidence, its request, consent records, pulls
#   that ran — never plan text) | licence_prompt / pose_licence_line |
#   template_invariant_gates (task=) | planner_rider
# AGENT_HEADER_END -->
"""The plan contract for LLM plans.

A drawn workflow is validated by ``flow_compiler``; an LLM plan was not, and
two things went wrong live (handover b41e093c, matrix M03 / M07):

* a step the planner wrote as ``role: job`` with no ``job`` block was remapped
  to the best-matching AI role, and that agent downloaded 32.79 GB;
* a consent question the planner wrote reached the owner as "Pick an option" /
  "Approve both downloads" — no licence text, no size, no link.

:func:`assert_contract` runs inside the planner's one re-ask
(``decomposer._plan_with_retry``) and again as a backstop in
``decomposer._finish_plan``, so every LLM source is held to it.
:func:`template_invariant_gates` runs in ``_finish_plan`` only: a drawn flow's
questions are authored and keep their words.

Licence wording follows owner rules 1d0f96a3 / 776c7b47: a licence statement
is an AI summary, never legal advice, never a grant, always with a link.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable, Optional

#: the role label of a job step (``job_step.JOB_ROLE``)
JOB_ROLE = "job"
#: the licence block's fixed words on every invariant question
LICENCE_LINE = "Licence: AI summary — not legal advice — check it yourself"
#: the planner default ``plan_to_phases`` writes for a gate with no prompt
_DEFAULT_PROMPT = "Pick an option"
_CONSENT, _LIVE = "consent-download", "make-live"
_TEMPLATED = (_CONSENT, _LIVE)

#: A sentence that states a licence lets someone use the model. okuro never
#: says that (1d0f96a3) — the owner checks the licence himself.
_GRANT = re.compile(
    r"(commercial(ly)?\s+(use\s+)?(is\s+|are\s+)?(use\s+)?"
    r"(permitted|allowed|ok|okay|fine|granted|free))"
    r"|(\b(licen[cs]e|apache|mit|bsd|openrail|cc-by)[^\n]{0,40}\b"
    r"(allows?|permits?|grants?)\b[^\n]{0,40}\b(use|commercial))"
    r"|(free\s+for\s+commercial)",
    re.IGNORECASE)


def _subtasks(plan: dict) -> Iterable[dict]:
    for ph in plan.get("phases") or []:
        if not isinstance(ph, dict):
            continue
        for st in ph.get("subtasks") or []:
            if isinstance(st, dict):
                yield st


def _is_job_shaped(st: dict) -> bool:
    return str(st.get("role") or "").strip().lower() == JOB_ROLE or bool(st.get("job"))


def job_violations(plan: dict) -> list[str]:
    """Every job-shaped step (``role: job`` or a ``job`` key) must carry a
    spec ``job_step.validate_job_spec`` accepts — the same check a drawn job
    node passes at compile time."""
    from okuro.orchestrator.job_step import validate_job_spec

    out: list[str] = []
    for st in _subtasks(plan):
        if not _is_job_shaped(st):
            continue
        sid = st.get("id", "?")
        job = st.get("job")
        if not job:
            out.append(
                f"subtask {sid} is a job step (`role: job`) without a `job:` block — "
                "okuro runs a job step itself and needs its exact spec "
                "(`job: {kind, args}`); it never hands a job to an AI agent")
            continue
        try:
            validate_job_spec(job)
        except ValueError as exc:
            out.append(f"subtask {sid} job: {exc}")
            continue
        af = job.get("args_file") if isinstance(job, dict) else None
        if isinstance(af, str) and not Path(af).is_absolute() and ".." in Path(af).parts:
            out.append(f"subtask {sid} job: args_file {af!r} leaves the task dir — name a "
                       "file inside it, e.g. `work/<name>.json`")
    return out


def normalize_job_args(plan: dict) -> list[dict]:
    """REPAIR, in place: every job step's drawn args in its kind's canonical
    shape (``jobs.kinds.normalize_args``) — for a pull, the ONE model-reference
    grammar (``ai_models.refs``): ``huggingface:<repo>:<file>`` becomes
    ``{catalog_id: huggingface:<repo>, file: <file>}``. Live
    task-20261013-000603: a re-plan wrote that form inline; the owner was
    asked about it, and every pull failed at the resolver. Args a kind cannot
    read are left for :func:`job_violations` (a refusal the planner gets
    back). Returns one row per repaired step."""
    from okuro.jobs.kinds import normalize_args

    rows: list[dict] = []
    for st in _subtasks(plan):
        job = st.get("job")
        if not isinstance(job, dict) or not isinstance(job.get("args"), dict) \
                or job.get("args_file"):
            continue                      # an args file is read (and normalized) at start
        try:
            fixed = normalize_args(str(job.get("kind") or ""), job["args"])
        except ValueError:
            continue
        if fixed != job["args"]:
            before = {k: job["args"].get(k) for k in ("catalog_id", "file") if k in job["args"]}
            job["args"] = fixed
            rows.append({"subtask": str(st.get("id")), "before": before,
                         "after": {k: fixed.get(k) for k in ("catalog_id", "file") if k in fixed},
                         "reason": f"step {st.get('id')}: the model reference was rewritten in "
                                   f"okuro's one grammar (repo in catalog_id, file in file)"})
    return rows


def anchor_args_files(plan: dict, task_dir: Path) -> list[dict]:
    """REPAIR, in place: a RELATIVE job ``args_file`` is a file in the task
    dir (``task_dir / args_file``). A planner does not know the task dir's
    absolute path, and the readers (job_step.resolve_args,
    authority.effective_args) take the path as written, so a relative one
    would resolve against the engine's cwd. ``..`` is refused earlier, by
    :func:`job_violations`. Returns one row per anchored path."""
    rows: list[dict] = []
    for st in _subtasks(plan):
        job = st.get("job")
        af = job.get("args_file") if isinstance(job, dict) else None
        if not isinstance(af, str) or not af or Path(af).is_absolute():
            continue
        job["args_file"] = str(Path(task_dir) / af)
        rows.append({"subtask": str(st.get("id")), "args_file": job["args_file"]})
    return rows


def _gate_texts(gate: dict) -> Iterable[str]:
    yield str(gate.get("prompt") or "")
    for o in gate.get("options") or []:
        if isinstance(o, dict):
            for k in ("label", "description", "pros", "cons"):
                yield str(o.get(k) or "")


def licence_claim_violations(plan: dict) -> list[str]:
    """An invariant question must not state that a licence grants use."""
    out: list[str] = []
    for ph in plan.get("phases") or []:
        gate = (ph or {}).get("decision_gate") if isinstance(ph, dict) else None
        if not isinstance(gate, dict) or not gate.get("invariant"):
            continue
        for text in _gate_texts(gate):
            m = _GRANT.search(text)
            if m:
                out.append(
                    f"gate on phase {ph.get('id', '?')} says {m.group(0)!r} — okuro never "
                    "states that a licence allows use; drop licence verdicts from the "
                    "question (okuro adds the licence block itself)")
                break
    return out


def pull_file_problem(args: dict, db=None) -> Optional[str]:
    """Why a pull's NAMED file cannot be fetched, read from the release
    manifest okuro stores (``model_release_files``) by THE matcher the size
    check and the resolver read it with (``ai_models.sources.select``) — so
    the owner is never asked to consent to a file the download would refuse
    (live task-20261016-092045 6.1: consented, then refused 3x at the
    resolver). None when the pull names no file, names listed files, or okuro
    stores no manifest of the repo (not judged here: the size check then says
    the size is unknown and the resolver decides). Read from the store only."""
    from okuro.ai_models import sources as S
    from okuro.jobs.pull import normalize_args

    try:
        a = normalize_args(dict(args or {}))
    except ValueError:
        return None                       # an unreadable reference: job_violations says so
    cid, file = str(a.get("catalog_id") or ""), a.get("file")
    src = S.source_of(cid)
    if not file or src is None:
        return None
    if db is None:
        from okuro.db import get_db

        db = get_db()
    try:
        man = db.fetchone("SELECT ok, fetched_at FROM model_release_manifests "
                          "WHERE catalog_id = ?", (cid,))
        rows = db.fetchall("SELECT path, size_bytes FROM model_release_files "
                           "WHERE catalog_id = ?", (cid,))
    except Exception:  # noqa: BLE001 — no store / tables predate 173: not judged
        return None
    if not man or not man["ok"] or not rows:
        return None
    try:
        S.select([(str(r["path"]), r["size_bytes"]) for r in rows], str(file), src.name)
    except S.FileRefError as exc:
        return (f"{cid}: {exc} (okuro's stored list, read {man['fetched_at']} UTC) — name "
                f"one file exactly as the list names it")
    return None


def file_ref_violations(plan: dict, db=None) -> list[str]:
    """Every pull step whose drawn args name a file its source does not list
    (:func:`pull_file_problem`). A step with an ``args_file`` is read when
    its question is posed, not here — its file is not written yet."""
    out: list[str] = []
    for st in _subtasks(plan):
        job = st.get("job")
        if not isinstance(job, dict) or job.get("kind") != "pull" \
                or not isinstance(job.get("args"), dict) or job.get("args_file"):
            continue
        why = pull_file_problem(job["args"], db=db)
        if why:
            out.append(f"subtask {st.get('id', '?')}: {why}")
    return out


def assert_contract(plan: dict) -> None:
    """Raise ValueError (planner-readable) on the first broken rule group."""
    jobs = job_violations(plan)
    if jobs:
        raise ValueError("JOB_SPEC: " + "; ".join(jobs))
    # BEFORE okuro writes the consent question: a pull of a file the source
    # does not list is refused here, with the list, not asked about
    refs = file_ref_violations(plan)
    if refs:
        raise ValueError("FILE_REF: " + "; ".join(refs))
    claims = licence_claim_violations(plan)
    if claims:
        raise ValueError("LICENCE_CLAIM: " + "; ".join(claims))


# ── an agent step never runs beside a GPU job of its phase ─────────────────


def gpu_job_kinds() -> list[str]:
    """Job kinds that occupy a GPU while they run (``Kind.holds_gpu``)."""
    from okuro.jobs.kinds import KINDS

    return sorted(name for name, k in KINDS.items() if getattr(k, "holds_gpu", False))


def _ancestors(sid: str, deps: dict[str, list[str]]) -> set[str]:
    seen: set[str] = set()
    stack = list(deps.get(sid, []))
    while stack:
        d = stack.pop()
        if d not in seen:
            seen.add(d)
            stack.extend(deps.get(d, []))
    return seen


def order_after_gpu_jobs(plan: dict) -> list[dict]:
    """REPAIR, in place: inside a phase, an AI agent step depends on every
    job step of that phase whose kind holds a GPU (:func:`gpu_job_kinds`).

    Live (task-20261009-103825, memory e863b1d3): a re-plan put a
    ``test_batch`` sweep and an agent step that needed the GPU side by side.
    The agent waited for the sweep, ended its turn, and was failed three
    times as "never wrote an artifact". Repaired, not refused: a refusal
    re-asks the planner for an edge okuro can add itself. An agent step the
    job already depends on is left alone (the order exists, and the edge
    would be a cycle). Returns one row per added edge."""
    gpu_kinds = set(gpu_job_kinds())
    deps: dict[str, list[str]] = {}
    for st in _subtasks(plan):
        deps[str(st.get("id"))] = [str(d) for d in (st.get("dependencies") or [])]
    repairs: list[dict] = []
    for ph in plan.get("phases") or []:
        if not isinstance(ph, dict):
            continue
        subs = [st for st in ph.get("subtasks") or [] if isinstance(st, dict)]
        jobs = [st for st in subs if _is_job_shaped(st)
                and str((st.get("job") or {}).get("kind") or "") in gpu_kinds]
        for st in subs:
            if _is_job_shaped(st):
                continue
            sid = str(st.get("id"))
            for job in jobs:
                jid = str(job.get("id"))
                if jid in _ancestors(sid, deps) or sid in _ancestors(jid, deps):
                    continue
                deps[sid] = deps.get(sid, []) + [jid]
                st["dependencies"] = list(deps[sid])
                repairs.append({
                    "phase": ph.get("id"), "subtask": sid, "added_dependency": jid,
                    "job_kind": str(job["job"].get("kind")),
                    "reason": f"agent step {sid} would run beside {job['job'].get('kind')} "
                              f"job {jid}, which holds the GPU; it now runs after it",
                })
    return repairs


# ── invariant questions: okuro writes the words ────────────────────────────


def _pull_args(phases: list[dict]) -> list[dict]:
    out = []
    for ph in phases:
        for st in ph.get("subtasks") or []:
            job = (st or {}).get("job") if isinstance(st, dict) else None
            if isinstance(job, dict) and job.get("kind") == "pull":
                args = job.get("args") or {}
                if isinstance(args, dict) and str(args.get("catalog_id") or "").strip():
                    out.append(args)
    return out


def _pull_ref(args: dict) -> tuple[str, str]:
    """``(owner words, catalog id of the repo)`` of one pull's args — the one
    model-reference grammar; an unreadable reference as written."""
    from okuro.ai_models.refs import InvalidModelRef, parse_model_ref

    try:
        ref = parse_model_ref(args.get("catalog_id"), args.get("file"))
    except InvalidModelRef:
        raw = str(args.get("catalog_id") or "")
        return raw, raw
    return ref.text, ref.catalog_id


def _prior_line(pulls: list[dict]) -> str:
    """W7: what okuro's completeness rules find missing among the files the
    plan's pulls name — a heads-up beside the size, never a reason to stop.
    "" when the pulls name no file (a whole repo is sized at the pull)."""
    from okuro.ai_models.completeness import file_set_gaps
    from okuro.ai_models.refs import InvalidModelRef, parse_model_ref

    names = []
    for a in pulls:
        try:
            ref = parse_model_ref(a.get("catalog_id"), a.get("file"))
        except InvalidModelRef:
            continue
        if ref.file:
            names.append(ref.file)
    gaps = file_set_gaps(names) if names else []
    if not gaps:
        return ""
    return ("Heads-up: okuro's completeness rules miss " + "; ".join(gaps)
            + " — the download goes ahead; the model is tested once its parts are here.")


def _pull_steps(phases: list[dict]) -> list[dict]:
    """Every download step of ``phases`` — a pull or a service install (W6) —
    with drawn args or an ``args_file`` a step before it writes
    (prepare-then-run), as ``{args, title, kind}``."""
    out = []
    for ph in phases:
        for st in ph.get("subtasks") or []:
            job = (st or {}).get("job") if isinstance(st, dict) else None
            if isinstance(job, dict) and job.get("kind") in ("pull", "service_install"):
                args = job.get("args") if isinstance(job.get("args"), dict) else {}
                out.append({"args": args, "title": str(st.get("description") or ""),
                            "kind": job["kind"]})
    return out


def _service_words(phases: list[dict]) -> list[str]:
    """Each service install of ``phases`` in the owner's words (W6)."""
    from okuro.jobs.service_install import words

    return [words(s["args"]) for s in _pull_steps(phases)
            if s["kind"] == "service_install" and s["args"].get("service")]


_TITLE_GB = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*GB\b")


def _title_gb(title: str) -> Optional[float]:
    """The size a pull step's title states ("… text encoder (15.69 GB)") —
    decimal GB, as model sources and step titles write it (okuro.units).
    None unless the title names exactly one size."""
    sizes = {float(m) for m in _TITLE_GB.findall(title or "")}
    return sizes.pop() if len(sizes) == 1 else None


def _step_size(step: dict) -> Optional[float]:
    """GB one pull step downloads, from what the plan carries: its drawn args
    (``_size``), else the size its title states. An ``args_file`` is NOT
    read here: a step before this one writes it after the answer (live
    task-20261012-104210: the file on disk still held the pre-consent 12 GB
    the question re-asks)."""
    if step.get("kind") == "service_install":
        try:
            size = float(step["args"].get("size_gb") or 0)
        except (TypeError, ValueError):
            size = 0.0
        return size if size > 0 else _title_gb(step["title"])
    if str(step["args"].get("catalog_id") or "").strip():
        size = _size(step["args"])
        if size is not None:
            return size
    return _title_gb(step["title"])


def _gb_words(gb: float) -> str:
    """40.1 / 32.79 — decimal GB, two places at most, no trailing zeros."""
    return f"{round(gb, 2):g}"


def _size_line(steps: list[dict]) -> str:
    """The question's size line: the sum the plan carries; "unknown" only when
    no pull step has a size (MEASURED task-20261012-104210 09:29: "Size:
    unknown" over four pull steps whose titles state 15.69 / 2.82 / 0.61 GB)."""
    return _size_words([_step_size(s) for s in steps])


def _size_words(sizes: list[Optional[float]], *, posed: bool = False) -> str:
    """The size line for these downloads' sizes (None = not known);
    ``posed``: read when the question is asked, not when the plan was written."""
    known = [s for s in sizes if s is not None]
    if sizes and len(known) == len(sizes):
        return f"Size: {_gb_words(sum(known))} GB download."
    if known:
        n, k = len(sizes), len(sizes) - len(known)
        return (f"Size: {_gb_words(sum(known))} GB for {len(known)} of {n} downloads; "
                f"{k} {'has' if k == 1 else 'have'} no size "
                f"{'known' if posed else 'in the plan yet'} — okuro does not "
                "start a download of unknown size.")
    return (f"Size: unknown{'' if posed else ' when this plan was written'} — okuro does "
            "not start a download of unknown size.")


def pose_size_line(task, phase_id: int, gate) -> bool:
    """Re-read a download question's size line when it is POSED; True when
    it changed (the caller saves the plan).

    The plan's words are written before research names the files: a pull
    planned as prepare-then-run has only an ``args_file``, so the line said
    "Size: unknown when this plan was written" (MEASURED task-20261015-105032)
    while, at the question, the file was named and its size known. Pose time
    reads each covered part the way the answer will record it
    (``authority._part``: the named files first). Only the "Size:" line
    changes; the rest of the question keeps its words."""
    from okuro.orchestrator import authority as A

    if A.gate_invariant(gate) != _CONSENT:
        return False
    lines = str(getattr(gate, "prompt", "") or "").split("\n")
    at = next((i for i, ln in enumerate(lines) if ln.startswith("Size: ")), None)
    if at is None:
        return False
    parts = [A._part(st) for st in A.guarded_parts(task, phase_id, gate)]
    if not parts:
        return False
    words = _size_words([p.get("size_gb") for p in parts], posed=True)
    if lines[at] == words:
        return False
    lines[at] = words
    gate.prompt = "\n".join(lines)
    return True


def _size(args: dict) -> Optional[float]:
    """Download GB by the rule the pull itself is held to (``pull.budget_of``)."""
    try:
        from okuro.jobs.pull import budget_of

        b = budget_of(dict(args))
    except Exception:  # noqa: BLE001 — no DB / no offer: the size is unknown
        return None
    gb = b.get("download_gb") or b.get("disk_gb")
    return float(gb) if gb else None


def _links(catalog_ids: list[str]) -> list[str]:
    try:
        from okuro.ai_models.licence_evidence import links
    except Exception:  # noqa: BLE001
        return []
    urls: list[str] = []
    for cid in catalog_ids:
        for row in links(cid):
            if row.get("url") and row["url"] not in urls:
                urls.append(row["url"])
    return urls


def _licence_line(urls: list[str]) -> str:
    where = "; ".join(urls) if urls else (
        "no link is known for this source — read the licence on the model's own page")
    return f"{LICENCE_LINE}: {where}."


# ── the licence line from the TASK's records (never the plan's text) ───────
#
# MEASURED 2026-10-16 on task-20261016-092045: a re-plan after the download
# has no pull step, so a make-live question templated from the new plan's
# pulls read "no link is known for this source" while the task had accepted
# the licence of civitai:3001317 at its Try. What a question says about the
# model it is about is read from what the TASK recorded: the licence evidence
# the owner accepted, the request it serves, his consent records and the
# pulls that ran.

def _add(out: list, value) -> None:
    v = str(value or "").strip()
    if v and v not in out:
        out.append(v)


def _evidence_rows(task, db) -> list[dict]:
    """The licence evidence the owner accepted for this task: its request(s)'
    acceptances and those its pre-consent carries (rows without text)."""
    from okuro.ai_models.licence_evidence import evidence_for
    from okuro.orchestrator.authority import _task_request_ids

    pc = getattr(task, "pre_consent", None) or {}
    aids = [str(e.get("acceptance_id") or "") for e in pc.get("licence_evidence") or []
            if isinstance(e, dict) and e.get("acceptance_id")]
    rids = sorted(_task_request_ids(task))
    rows: list[dict] = []
    for kw in ({"request_ids": rids} if rids else None,
               {"acceptance_ids": aids} if aids else None):
        if kw:
            try:
                rows += evidence_for(db, **kw)
            except Exception:  # noqa: BLE001 — no evidence store: no evidence rows
                pass
    return rows


def _request_catalog_ids(task, db) -> list[str]:
    from okuro.orchestrator.authority import _task_request_ids

    out: list[str] = []
    for rid in sorted(_task_request_ids(task)):
        try:
            row = db.fetchone("SELECT catalog_id FROM model_onboarding_requests WHERE id = ?",
                              (rid,))
        except Exception:  # noqa: BLE001 — table predates 179
            row = None
        if row is not None:
            _add(out, dict(row).get("catalog_id"))
    return out


def _recorded_catalog_ids(task) -> list[str]:
    """Catalog ids the task's consent records name (ADR decision parts and
    licence evidence) and the pulls it RAN (the args each ran with)."""
    from okuro.orchestrator import authority as A

    out: list[str] = []
    for adr in getattr(task, "adrs", None) or []:
        d = adr.get("decision") if isinstance(adr, dict) else None
        if not isinstance(d, dict):
            continue
        for p in d.get("parts") or []:
            _add(out, ((p or {}).get("subject") or {}).get("catalog_id"))
        for e in d.get("licence_evidence") or []:
            _add(out, (e or {}).get("catalog_id"))
    for ph in getattr(task, "phases", None) or []:
        for st in ph.subtasks:
            job = getattr(st, "job", None) or {}
            if job.get("kind") != "pull" or getattr(st, "status", "") != "done":
                continue
            args = A._ran_args(st) or dict(job.get("args") or {})
            if str(args.get("catalog_id") or "").strip():
                _add(out, _pull_ref(args)[1])
    return out


def task_catalog_ids(task, *, db=None) -> list[str]:
    """The models a task is about, from its OWN records, in this order: the
    licence evidence the owner accepted, the onboarding request it serves,
    its consent records, the pulls that ran. Never the plan's text."""
    if db is None:
        try:
            from okuro.db import get_db

            db = get_db()
        except Exception:  # noqa: BLE001 — no store: the task's own files still count
            db = None
    out: list[str] = []
    if db is not None:
        for row in _evidence_rows(task, db):
            _add(out, row.get("catalog_id"))
        for cid in _request_catalog_ids(task, db):
            _add(out, cid)
    for cid in _recorded_catalog_ids(task):
        _add(out, cid)
    return out


def task_licence_urls(task, *, db=None, catalog_ids: Optional[list[str]] = None) -> list[str]:
    """Where the owner reads the licence of the model(s) a task is about: the
    links stored with the licence he accepted, then the source page of each
    catalog id the task's records name (``catalog_ids`` narrows it to those
    models). [] when the task's records name no model."""
    if db is None:
        try:
            from okuro.db import get_db

            db = get_db()
        except Exception:  # noqa: BLE001
            db = None
    cids = list(catalog_ids) if catalog_ids is not None else task_catalog_ids(task, db=db)
    urls: list[str] = []
    if db is not None:
        want = {_norm(c) for c in cids}
        for row in _evidence_rows(task, db):
            if _norm(row.get("catalog_id")) in want:
                for u in row.get("licence_urls") or []:
                    _add(urls, u)
    for u in _links(cids):
        _add(urls, u)
    return urls


def _norm(cid) -> str:
    """One catalog id per model (``authority.norm_catalog_id``)."""
    from okuro.orchestrator.authority import norm_catalog_id

    try:
        return norm_catalog_id(str(cid or ""))
    except Exception:  # noqa: BLE001 — an unreadable id stays as written
        return str(cid or "")


def _replace_licence_line(prompt: str, urls: list[str]) -> str:
    """``prompt`` with its licence line pointing at ``urls`` (unchanged when it
    has no licence line, or when ``urls`` is empty — nothing better known)."""
    if not urls:
        return prompt
    lines = str(prompt or "").split("\n")
    at = next((i for i, ln in enumerate(lines) if ln.startswith(LICENCE_LINE)), None)
    if at is None:
        return prompt
    lines[at] = _licence_line(urls)
    return "\n".join(lines)


def licence_prompt(task, gate, *, phase_id: Optional[int] = None, db=None) -> str:
    """The question's words with the licence line read from the task's
    records NOW: a make-live question links the model(s) the task is about;
    a download question links the models its covered parts fetch (the args
    each part runs with — a prepare-then-run pull had none in the plan)."""
    from okuro.orchestrator import authority as A

    prompt = str(getattr(gate, "prompt", "") or "")
    inv = A.gate_invariant(gate)
    if inv == _LIVE:
        return _replace_licence_line(prompt, task_licence_urls(task, db=db))
    if inv == _CONSENT:
        if phase_id is None:
            # The step holding THIS gate (gate identity: an id can sit on
            # several steps of a re-planned task).
            from okuro.orchestrator.gate_identity import phase_holding

            held = phase_holding(task, gate)
            phase_id = held.id if held is not None else None
        if phase_id is None:
            return prompt
        cids: list[str] = []
        for st in A.guarded_parts(task, phase_id, gate):
            _add(cids, (A.job_subject(A.effective_args(st)) or {}).get("catalog_id"))
        return _replace_licence_line(prompt, task_licence_urls(task, db=db, catalog_ids=cids)
                                     if cids else [])
    return prompt


def pose_licence_line(task, phase_id: int, gate, *, db=None) -> bool:
    """Re-read an invariant question's licence line when it is POSED; True
    when it changed (the caller saves the plan). Only the "Licence:" line
    changes; the rest of the question keeps its words."""
    words = licence_prompt(task, gate, phase_id=phase_id, db=db)
    if words == str(getattr(gate, "prompt", "") or ""):
        return False
    gate.prompt = words
    return True


def _label(opt: dict, consequence: str) -> None:
    label = str(opt.get("label") or opt.get("id") or "").strip()
    if consequence.lower() not in label.lower():
        opt["label"] = f"{label} — {consequence}" if label else consequence


def _covered(phases: list[dict], i: int, invariant: str) -> list[dict]:
    """The gated phase and the phases after it up to the next gate carrying
    the same invariant — the work this answer stands in front of."""
    out = [phases[i]]
    for ph in phases[i + 1:]:
        g = ph.get("decision_gate")
        if isinstance(g, dict) and str(g.get("invariant") or "") == invariant:
            break
        out.append(ph)
    return out


def template_invariant_gates(plan: dict, *, task=None) -> dict:
    """Write the words of every consent-download / make-live question of an
    LLM plan: headline with what is downloaded, size, the licence block with
    links, and what each option does. The planner's own prompt is kept as the
    reason. Mutates and returns ``plan``. Idempotent.

    ``task`` = the task the plan is for: a make-live question's licence links
    are read from its records (:func:`task_licence_urls`) — a re-plan after
    the download has no pull step of its own. Without a task (a plan checked
    on its own) the plan's pulls are all there is."""
    phases = [p for p in (plan.get("phases") or []) if isinstance(p, dict)]
    for i, ph in enumerate(phases):
        gate = ph.get("decision_gate")
        if not isinstance(gate, dict):
            continue
        inv = str(gate.get("invariant") or "")
        if inv not in _TEMPLATED or LICENCE_LINE in str(gate.get("prompt") or ""):
            continue
        reason = str(gate.get("prompt") or "").strip()
        if reason == _DEFAULT_PROMPT:
            reason = ""
        scope = _covered(phases, i, inv) if inv == _CONSENT else phases
        refs = [_pull_ref(a) for a in _pull_args(scope)]
        # the owner reads each download (repo / file); the licence links name
        # each REPO once (never "<repo>:<file>", a page that does not exist)
        texts = list(dict.fromkeys(t for t, _ in refs))
        cids = list(dict.fromkeys(c for _, c in refs))
        services = _service_words(scope) if inv == _CONSENT else []
        lines: list[str] = []
        if inv == _CONSENT:
            what = ", ".join(texts + services) if texts or services else \
                "the files the next steps fetch"
            lines.append(f"Download and install {what}?" if services else f"Download {what}?")
            lines.append(_size_line(_pull_steps(scope)))
            heads = _prior_line(_pull_args(scope))
            if heads:
                lines.append(heads)
            go, stop = (f"download {what}", "download nothing")
        else:
            lines.append("Make this live?")
            go, stop = ("make it live", "nothing goes live")
        urls = (task_licence_urls(task) if inv == _LIVE and task is not None
                else _links(cids))
        lines.append(_licence_line(urls))
        if reason:
            lines.append(f"Why: {reason}")
        gate["prompt"] = "\n".join(lines)
        for opt in gate.get("options") or []:
            if not isinstance(opt, dict):
                continue
            effect = str(opt.get("effect") or "").strip()
            if effect == "stop":
                _label(opt, stop)
            elif effect in ("", "continue"):
                _label(opt, go)
    return plan


# ── what the planner is taught (every tier) ────────────────────────────────


#: a step whose job args must first be WORKED OUT is two steps, so the job
#: queue does the waiting, never an agent (task-20261009-103825 / 4.2)
PREPARE_THEN_RUN = (
    "When a pull, test batch or research run needs its args worked out first, plan "
    "two steps: an AI agent step that writes them as JSON to a task-dir file "
    "(`work/<name>.json`), then a `role: job` step with `args_file: work/<name>.json` "
    "that depends on it. Never an agent step that starts or waits for the run.")

#: a Recipe declares only modes it executes, one graph per mode (class fix
#: 2026-10-12, task-20261012-104210 / 26.3: "one Recipe for modes t2v and i2v"
#: on one I2V graph could never prove t2v)
RECIPE_MODES = (
    "A Recipe step plans ONE graph per mode the model really executes, each from that "
    "mode's own official template (`graphs: {<mode>: {graph, input_map}}`); a mode the "
    "model cannot execute is not declared — never \"one Recipe for modes X and Y\" by "
    "default. Its test batch runs every declared mode: the store keeps a Recipe a draft "
    "until each mode is proven on its own graph.")


def planner_rider(invariants: Optional[dict] = None) -> str:
    """The job + invariant-gate schema, appended to every planner prompt."""
    from okuro.orchestrator.product_guard import PLANNER_RULE

    if invariants is None:
        from okuro.orchestrator.replan import DEFAULT_INVARIANTS

        invariants = DEFAULT_INVARIANTS
    inv_lines = []
    for name, guard in invariants.items():
        kinds = ", ".join(guard.get("job_kinds") or []) or "—"
        tools = ", ".join(guard.get("tools") or []) or "—"
        inv_lines.append(f"- `{name}`: {guard.get('what', name)} (job kinds: {kinds}; "
                         f"tools: {tools})")
    return (
        "\n\n## Plan contract — job steps and owner questions\n\n"
        "A step okuro runs ITSELF — a download, a test batch, a research job, a "
        "shell or GPU command — is a JOB step, not an AI agent: `role: job` plus a "
        "`job:` block. A `role: job` step without a valid `job:` block is refused. "
        "Downloads run as a `pull` job step.\n\n"
        "```yaml\n"
        "      - id: \"2.1\"\n"
        "        role: job\n"
        "        description: <what the job does>\n"
        "        risk: MED\n"
        "        complexity: fast\n"
        "        job:\n"
        "          kind: pull            # pull | service_install | test_batch | research | shell | gpu\n"
        "          label: text encoder   # optional: what the owner reads\n"
        "          args: {catalog_id: \"huggingface:Org/Name\", file: \"vae/x.safetensors\"}\n"
        "```\n\n"
        "A job may carry `label:` — a short name the owner reads in the activity "
        "log, no article (e.g. `label: text encoder`); write it on every pull.\n\n"
        "Job kinds and their args: `pull` {catalog_id, file?, budget?: {download_gb}} — "
        "`catalog_id` names the REPO only (`huggingface:Org/Name`, `civitai:<id>`); ONE "
        "file of it goes in `file` (its path inside the repo, e.g. "
        "`vae/x.safetensors`), one pull step per file; "
        "`service_install` {service, size_gb, steps: [{kind: pip, venv, packages} | "
        "{kind: docker, image} | {kind: hf, repo, dest, files?} | {kind: git, url, dest}]} — "
        "EVERY download a model service needs (pip, docker, Hugging Face, git) runs as this "
        "job, never in an agent's shell; `size_gb` is what the owner is asked about and the "
        "cap it runs under; "
        "`test_batch` {items: [{recipe_id, version, words, seed}]}; `research` "
        "{prompt, wall_s?}; `shell` {cmd: [argv]}; `gpu` {cmd: [argv], vram_gb?}.\n\n"
        f"{PREPARE_THEN_RUN}\n\n"
        f"{RECIPE_MODES}\n\n"
        f"{PLANNER_RULE}\n\n"
        f"A {' or '.join(f'`{k}`' for k in gpu_job_kinds())} job holds the GPU until it "
        "ends: an AI agent step in the same phase lists that job in its `dependencies`.\n\n"
        "Owner invariants — work they guard needs a phase `decision_gate` with "
        "`invariant: <name>` and an option with `effect: stop`, on that phase or an "
        "earlier one:\n" + "\n".join(inv_lines) + "\n\n"
        "```yaml\n"
        "    decision_gate:\n"
        "      invariant: consent-download\n"
        "      prompt: <why this download is needed>\n"
        "      options:\n"
        "        - {id: go, label: go}\n"
        "        - {id: stop, label: stop, effect: stop}\n"
        "```\n\n"
        "okuro writes the question's licence, size and option wording itself; never "
        "state that a licence allows use. An AI agent step that will call a tool an "
        "invariant names declares it: `uses_tools: [model_pull]`. A `register-runtime` "
        "gate names the runtime it lets in: `subject_runtime: <name>` (the name its "
        "spec was proposed under with runtimes_propose, before the question).\n"
    )
