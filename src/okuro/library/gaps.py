# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The library gap map — what a project asks about that no ingested
#   document covers. Collect the project's open questions (todos, charter,
#   progress, thoughts, role handovers) → ONE LLM call distils them into
#   knowledge needs → each need is searched against the file library and
#   classed covered / thin / missing with the evidence that decided it →
#   a report artifact + one library_gap_runs row.
# index: thresholds | class Need | def collect_needs | def build_prompt |
#        def distil_needs | def score_coverage | def classify |
#        def estimate_gap_map | def run_gap_map | def latest_gap_map |
#        _render_report | _persist
# AGENT_HEADER_END -->
"""Library gap map.

Pipeline::

    collect_needs(project)     raw material, no LLM        → [Need]
    distil_needs(raw)          ONE bridge call             → [{topic, question, why_it_matters}]
    score_coverage(needs, p)   file search, no LLM         → [coverage row]
    run_gap_map(p)             all of the above + report artifact + run row

The distilled needs are cached on the run row: a re-run without ``refresh``
reuses the latest run's needs and makes no LLM call. ``summary.sources_changed``
says when the raw material moved since those needs were distilled.

Honesty rules:

- When the embed service is down, every need is ``unscored`` and the run is
  ``partial`` with the error "not scored — embed service down". A need is
  never called missing because the scorer could not look.
- A text-scan (LIKE) fallback hit carries no similarity, so it cannot prove
  coverage; such a need is ``missing`` with ``text_match_only`` set.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

from okuro.db import get_db

log = logging.getLogger("okuro.library.gaps")

# --- thresholds (cosine similarity of query ↔ best file unit) ---------------
#: covered = best hit at or above this AND at least COVERED_MIN_FILES relevant files
COVERED_MIN_SIMILARITY = 0.62
#: distinct files (similarity ≥ RELEVANT_MIN_SIMILARITY) a covered need needs
COVERED_MIN_FILES = 2
#: thin = best hit in [THIN_MIN_SIMILARITY, COVERED_MIN_SIMILARITY), or covered
#: strength from one file only; below this = missing
THIN_MIN_SIMILARITY = 0.50
#: a file counts towards COVERED_MIN_FILES when one of its units reaches this
RELEVANT_MIN_SIMILARITY = THIN_MIN_SIMILARITY

CLASSES = ("covered", "thin", "missing", "unscored")

#: hits fetched per search (search_files limit), per scope
SEARCH_LIMIT = 8
#: evidence hits kept per need so the owner can check the claim
EVIDENCE_PER_NEED = 3
#: progress history entries read
PROGRESS_HISTORY = 10
#: open thoughts / handovers read
THOUGHT_LIMIT = 30
HANDOVER_LIMIT = 20
#: the LLM is asked for this many needs; more are cut
MIN_NEEDS, MAX_NEEDS = 5, 25
#: raw material sent to the LLM is clipped to this many characters
PROMPT_CHAR_BUDGET = 24_000
_ITEM_CHARS = 600
_CHARTER_CHARS = 4_000

EMBED_DOWN = "not scored — embed service down"

_DISTIL_SYSTEM = (
    "You read a software/knowledge project's open work items and turn them into the "
    "KNOWLEDGE the project needs — the things a book, paper, spec or manual would have "
    "to explain for this work to go well. Return ONLY a JSON array (no prose). Each item: "
    '{"topic": str, "question": str, "why_it_matters": str}. '
    f"Give {MIN_NEEDS}-{MAX_NEEDS} items. topic = 2-6 word noun phrase; question = one "
    "concrete question a document could answer; why_it_matters = one sentence naming the "
    "work item it unblocks. Merge duplicates. Skip pure chores (rename, deploy, fix typo) "
    "that need no outside knowledge. Never invent work that is not in the input."
)

@dataclass
class Need:
    """One piece of raw material: a sentence the project wrote about its work."""
    text: str
    source: str          # todo | charter | progress | thought | handover
    ref: str             # id of the row it came from


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clip(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _project_exists(db, project: str) -> bool:
    return bool(db.fetchone("SELECT id FROM projects WHERE id = ?", (project,)))


# --- 1. collect -------------------------------------------------------------

def collect_needs(project: str) -> list[Need]:
    """The project's open questions, from every place it writes them down.

    Each source is best-effort: one failing source never empties the rest.
    """
    out: list[Need] = []
    for fn in (_from_todos, _from_charter, _from_progress, _from_thoughts, _from_handovers):
        try:
            out.extend(fn(project))
        except Exception as exc:  # noqa: BLE001 — one source must not sink the map
            log.warning("gap map: %s failed for %s: %s", fn.__name__, project, exc)
    return out


def _from_todos(project: str) -> list[Need]:
    from okuro.sense.todos import todo_list

    out = []
    for t in todo_list(project=project, limit=100, verbose=True):  # open + doing
        text = t.get("title") or ""
        if t.get("detail"):
            text += " — " + t["detail"]
        out.append(Need(_clip(text, _ITEM_CHARS), "todo", str(t["id"])))
    return out


def _from_charter(project: str) -> list[Need]:
    from okuro.sense.projects import get_project_charter

    charter = (get_project_charter(project) or "").strip()
    return [Need(_clip(charter, _CHARTER_CHARS), "charter", project)] if charter else []


def _from_progress(project: str) -> list[Need]:
    """Summary / next / blocked lines of the latest progress entry and its history.

    ``get_progress`` renders markdown; the lines that carry intent are kept,
    the bookkeeping (files, branch, timestamps) is not.
    """
    from okuro.sense.progress import get_progress

    text = get_progress(project, history_limit=PROGRESS_HISTORY) or ""
    keep = ("Summary:", "Next:", "Blocked:", "- ")
    out = []
    for i, line in enumerate(text.splitlines()):
        s = line.strip()
        if s.startswith(keep) and not s.startswith("- **"):  # "- **key**:" = linked memory
            out.append(Need(_clip(s, _ITEM_CHARS), "progress", f"{project}:{i}"))
    return out


def _from_thoughts(project: str) -> list[Need]:
    # search_thoughts has no project filter and returns rendered text, so the
    # project's open thoughts are read directly.
    db = get_db()
    rows = db.fetchall(
        "SELECT id, content FROM thoughts WHERE project = ? AND status = 'open' "
        "ORDER BY created_at DESC LIMIT ?",
        (project, THOUGHT_LIMIT),
    )
    return [Need(_clip(r["content"], _ITEM_CHARS), "thought", str(r["id"])) for r in rows]


def _from_handovers(project: str) -> list[Need]:
    """Open questions and gaps from the project's role handovers.

    role_handovers has no project column; the project is recorded on the KG
    lineage edges each handover emits (kg_triples.source_handover_id). A
    handover is "open" when it names open_questions / gaps, or did not end in
    success.
    """
    db = get_db()
    ids = [r["hid"] for r in db.fetchall(
        "SELECT DISTINCT source_handover_id AS hid FROM kg_triples "
        "WHERE project = ? AND source_handover_id IS NOT NULL LIMIT 500",
        (project,),
    )]
    if not ids:
        return []
    qs = ",".join("?" * len(ids))
    rows = db.fetchall(
        f"SELECT id, brief, status FROM role_handovers WHERE id IN ({qs}) "
        f"AND confidence > 0.1 ORDER BY created_at DESC LIMIT ?",
        (*ids, HANDOVER_LIMIT),
    )
    out = []
    for r in rows:
        try:
            brief = json.loads(r["brief"]) if isinstance(r["brief"], str) else (r["brief"] or {})
        except (TypeError, ValueError):
            brief = {}
        items: list[str] = []
        for key in ("open_questions", "gaps"):
            val = brief.get(key)
            if isinstance(val, list):
                items.extend(str(v.get("question") or v.get("text") or v) if isinstance(v, dict)
                             else str(v) for v in val)
            elif isinstance(val, str) and val.strip():
                items.append(val)
        if not items and r.get("status") != "success" and brief.get("summary"):
            items.append(f"({r['status']}) {brief['summary']}")
        out.extend(Need(_clip(t, _ITEM_CHARS), "handover", str(r["id"])) for t in items if t.strip())
    return out


def _sources_hash(raw: list[Need]) -> str:
    h = hashlib.sha256()
    for n in raw:
        h.update(f"{n.source}\x1f{n.ref}\x1f{n.text}\x1e".encode())
    return h.hexdigest()[:16]


def _source_counts(raw: list[Need]) -> dict[str, int]:
    counts = {s: 0 for s in ("todo", "charter", "progress", "thought", "handover")}
    for n in raw:
        counts[n.source] = counts.get(n.source, 0) + 1
    return counts


# --- 2. distil --------------------------------------------------------------

def build_prompt(project: str, raw: list[Need]) -> str:
    """The exact user prompt the distil call sends — the estimate counts this."""
    head = f"Project: {project}\nOpen work items, one per line as [source] text:\n"
    lines, used = [], len(head)
    for n in raw:
        line = f"[{n.source}] {n.text}"
        if used + len(line) + 1 > PROMPT_CHAR_BUDGET:
            break
        lines.append(line)
        used += len(line) + 1
    return head + "\n".join(lines)


def distil_needs(project: str, raw: list[Need], *, provider: Optional[str] = None,
                 timeout: int = 180) -> list[dict]:
    """ONE LLM call: raw material → knowledge needs. Raises RuntimeError on failure."""
    from okuro.bridge.invoke import invoke
    from okuro.resonance.ingest import _extract_json_span

    res = invoke(prompt=build_prompt(project, raw), system_prompt=_DISTIL_SYSTEM,
                 capability="standard", provider=provider, timeout=timeout)
    if not (isinstance(res, dict) and res.get("success")):
        raise RuntimeError(f"distil call failed: {(res or {}).get('error') or 'no answer'}")
    span = _extract_json_span(res.get("output") or "", "[", "]")
    try:
        data = json.loads(span)
    except (ValueError, TypeError):
        try:
            import json_repair
            data = json_repair.loads(span)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError("distil answer was not a JSON list") from exc
    needs, seen = [], set()
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict):
            continue
        topic = _clip(str(item.get("topic") or ""), 120)
        question = _clip(str(item.get("question") or ""), 400)
        if not topic or not question or question.lower() in seen:
            continue
        seen.add(question.lower())
        needs.append({"topic": topic, "question": question,
                      "why_it_matters": _clip(str(item.get("why_it_matters") or ""), 400)})
    if not needs:
        raise RuntimeError("distil answer held no usable needs")
    return needs[:MAX_NEEDS]


# --- 3. score ---------------------------------------------------------------

def _embed_available() -> bool:
    try:
        from okuro.embed.client import embed_query
        embed_query("library gap map probe", instruction="probe")
        return True
    except Exception as exc:  # noqa: BLE001
        log.info("gap map: embed service unavailable: %s", exc)
        return False


def classify(hits: list[dict]) -> str:
    """covered | thin | missing for a need's merged hits (similarity not None)."""
    if not hits:
        return "missing"
    best = max(h["similarity"] for h in hits)
    if best < THIN_MIN_SIMILARITY:
        return "missing"
    relevant = {h["file_id"] for h in hits if h["similarity"] >= RELEVANT_MIN_SIMILARITY}
    if best >= COVERED_MIN_SIMILARITY and len(relevant) >= COVERED_MIN_FILES:
        return "covered"
    return "thin"


def _evidence(hit: dict, project: str) -> dict:
    return {
        "file_id": hit["file_id"],
        "title": hit.get("title") or hit.get("filename"),
        "locator": hit.get("locator"),
        "similarity": hit.get("similarity"),
        "project": hit.get("project"),
        "in_project": hit.get("project") == project,
        "snippet": _clip(hit.get("text") or "", 200),
    }


def score_coverage(needs: list[dict], project: str) -> list[dict]:
    """Search each need against the library — project-scoped AND unscoped (a
    book is often not tagged to a project) — and class it.

    Each row: {topic, question, why_it_matters, class, best_similarity,
    files, text_match_only, evidence: top EVIDENCE_PER_NEED hits}.
    """
    from okuro.files import search_files

    if not _embed_available():
        return [{**n, "class": "unscored", "best_similarity": None, "files": 0,
                 "text_match_only": False, "evidence": [], "error": EMBED_DOWN} for n in needs]
    rows = []
    for n in needs:
        q = n["question"]
        merged: dict[str, dict] = {}
        for scope in (project, None):
            for h in search_files(q, project=scope, limit=SEARCH_LIMIT):
                cur = merged.get(h["file_id"])
                if cur is None or (h.get("similarity") or -1) > (cur.get("similarity") or -1):
                    merged[h["file_id"]] = h
        scored = [h for h in merged.values() if h.get("similarity") is not None]
        text_only = bool(merged) and not scored
        scored.sort(key=lambda h: h["similarity"], reverse=True)
        top = scored or list(merged.values())
        rows.append({
            **n,
            "class": classify(scored),
            "best_similarity": scored[0]["similarity"] if scored else None,
            "files": len({h["file_id"] for h in scored if h["similarity"] >= RELEVANT_MIN_SIMILARITY}),
            "text_match_only": text_only,
            "evidence": [_evidence(h, project) for h in top[:EVIDENCE_PER_NEED]],
        })
    return rows


def _counts(coverage: list[dict]) -> dict[str, int]:
    out = {c: 0 for c in CLASSES}
    for r in coverage:
        out[r["class"]] = out.get(r["class"], 0) + 1
    return out


# --- runs -------------------------------------------------------------------

def _decode(row: dict | None) -> dict | None:
    if not row:
        return None
    out = dict(row)
    for col, default in (("needs_json", []), ("coverage_json", []), ("summary_json", {})):
        try:
            out[col.removesuffix("_json")] = json.loads(out.pop(col) or "null") or default
        except (TypeError, ValueError):
            out[col.removesuffix("_json")] = default
    return out


def latest_gap_map(project: str) -> dict | None:
    """The stored latest run for a project, or None. No LLM, no search."""
    db = get_db()
    return _decode(db.fetchone(
        "SELECT * FROM library_gap_runs WHERE project = ? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (project,),
    ))


def _cached_needs(project: str) -> tuple[list[dict], dict] | None:
    """Needs + summary of the latest run that distilled any."""
    db = get_db()
    row = db.fetchone(
        "SELECT needs_json, summary_json FROM library_gap_runs WHERE project = ? "
        "AND needs_json NOT IN ('', '[]') ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (project,),
    )
    if not row:
        return None
    try:
        return json.loads(row["needs_json"]), json.loads(row["summary_json"] or "{}")
    except (TypeError, ValueError):
        return None


def estimate_gap_map(project: str, *, refresh: bool = False) -> dict:
    """What a run would cost, without running it. No LLM.

    ``llm_calls`` is 0 when cached needs exist and ``refresh`` is false.
    ``approx_tokens`` = input characters / 4 (system prompt + user prompt).
    """
    return _estimate(project, collect_needs(project), refresh=refresh)


def _estimate(project: str, raw: list[Need], *, refresh: bool) -> dict:
    cached = _cached_needs(project) is not None
    calls = 0 if (cached and not refresh) or not raw else 1
    chars = len(_DISTIL_SYSTEM) + len(build_prompt(project, raw)) if raw else 0
    return {
        "project": project,
        "llm_calls": calls,
        "input_chars": chars,
        "approx_tokens": chars // 4,
        "cached_needs": cached,
        "raw_items": len(raw),
        "sources": _source_counts(raw),
    }


def _persist(db, run: dict) -> None:
    with db.write():
        db.execute(
            "INSERT INTO library_gap_runs (id, project, created_at, needs_json, coverage_json, "
            "summary_json, artifact_id, llm_calls, status, error) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (run["id"], run["project"], run["created_at"], json.dumps(run["needs"]),
             json.dumps(run["coverage"]), json.dumps(run["summary"]), run.get("artifact_id"),
             int(run["llm_calls"]), run["status"], run.get("error")),
        )


def run_gap_map(project: str, *, refresh: bool = False, provider: Optional[str] = None,
                created_by: str = "okuro.library.gaps") -> dict:
    """collect → distil (or reuse) → score → report artifact → run row.

    Returns ``{run, artifact_id, estimate}``. A failure is a stored run with
    status ``failed`` and its error, never an exception — except an unknown
    project, which raises ValueError before anything is written.
    """
    db = get_db()
    project = (project or "").strip()
    if not project or not _project_exists(db, project):
        raise ValueError(f"no such project: {project!r}")

    raw = collect_needs(project)
    estimate = _estimate(project, raw, refresh=refresh)
    shash = _sources_hash(raw)
    run: dict[str, Any] = {
        "id": str(uuid.uuid4()), "project": project, "created_at": _now(),
        "needs": [], "coverage": [], "summary": {}, "artifact_id": None,
        "llm_calls": 0, "status": "ok", "error": None,
    }
    summary: dict[str, Any] = {
        "sources": _source_counts(raw), "sources_hash": shash,
        "thresholds": {"covered_min_similarity": COVERED_MIN_SIMILARITY,
                       "covered_min_files": COVERED_MIN_FILES,
                       "thin_min_similarity": THIN_MIN_SIMILARITY},
    }

    cached = None if refresh else _cached_needs(project)
    if cached:
        needs, old = cached
        summary["needs_from"] = "cache"
        summary["sources_hash"] = old.get("sources_hash")
        summary["sources_changed"] = old.get("sources_hash") != shash
    elif not raw:
        run.update(status="failed", error="nothing to read — the project has no open todos, "
                   "charter, progress, thoughts or handovers")
        run["summary"] = summary | {"counts": _counts([])}
        _persist(db, run)
        return {"run": run, "artifact_id": None, "estimate": estimate}
    else:
        run["llm_calls"] = 1
        summary["needs_from"] = "distilled"
        summary["sources_changed"] = False
        try:
            needs = distil_needs(project, raw, provider=provider)
        except Exception as exc:  # noqa: BLE001 — a failed run is a row, not a crash
            run.update(status="failed", error=str(exc))
            run["summary"] = summary | {"counts": _counts([])}
            _persist(db, run)
            return {"run": run, "artifact_id": None, "estimate": estimate}

    run["needs"] = needs
    coverage = score_coverage(needs, project)
    run["coverage"] = coverage
    summary["counts"] = _counts(coverage)
    summary["scored"] = not any(r["class"] == "unscored" for r in coverage)
    if not summary["scored"]:
        run.update(status="partial", error=EMBED_DOWN)
    run["summary"] = summary

    prev = latest_gap_map(project)
    try:
        from okuro.sense.artifacts import artifact_write_strict
        c = summary["counts"]
        run["artifact_id"] = artifact_write_strict(
            kind="report",
            title=f"Gap map — {project} — {run['created_at'][:10]}",
            summary=(f"{len(needs)} knowledge needs of {project} checked against the file "
                     f"library: {c['covered']} covered, {c['thin']} thin, {c['missing']} missing"
                     + (f", {c['unscored']} not scored" if c["unscored"] else "") + "."),
            body=_render_report(project, run),
            project=project,
            created_by=created_by,
            confidence=0.7,
            supersedes=(prev or {}).get("artifact_id") or None,
        )
    except Exception as exc:  # noqa: BLE001 — ArtifactRefused or a store fault
        log.warning("gap map report not stored: %s", exc)
        run["status"] = "partial"
        run["error"] = "; ".join(e for e in (run["error"], f"report not stored: {exc}") if e)

    _persist(db, run)
    return {"run": run, "artifact_id": run["artifact_id"], "estimate": estimate}


# --- report -----------------------------------------------------------------

_SECTION = {
    "missing": ("Missing", "No ingested document answers this."),
    "thin": ("Thin", "One document, or only a weak match."),
    "covered": ("Covered", "Two or more documents answer this."),
    "unscored": ("Not scored", "The embed service was down; nothing was checked."),
}


def _fmt_hit(h: dict) -> str:
    sim = "text match" if h.get("similarity") is None else f"{h['similarity']:.2f}"
    where = "" if h.get("in_project") else (f" · project {h['project']}" if h.get("project") else " · no project")
    loc = f" · {h['locator']}" if h.get("locator") else ""
    return f"{h.get('title') or h['file_id']}{loc} · {sim}{where}"


def _render_report(project: str, run: dict) -> str:
    c = run["summary"]["counts"]
    lines = [
        f"# Gap map — {project} — {run['created_at'][:10]}",
        "",
        "What this project asks about, checked against the ingested file library.",
        "",
        "| Class | Needs |",
        "|---|---|",
        f"| Covered | {c['covered']} |",
        f"| Thin | {c['thin']} |",
        f"| Missing | {c['missing']} |",
    ]
    if c["unscored"]:
        lines.append(f"| Not scored | {c['unscored']} |")
    lines += [
        "",
        f"- **Covered** — best match ≥ {COVERED_MIN_SIMILARITY} and {COVERED_MIN_FILES}+ files "
        f"at ≥ {RELEVANT_MIN_SIMILARITY}.",
        f"- **Thin** — best match {THIN_MIN_SIMILARITY}–{COVERED_MIN_SIMILARITY}, or one file only.",
        f"- **Missing** — best match below {THIN_MIN_SIMILARITY}, no match, or text matches only.",
        f"- Needs: {run['summary'].get('needs_from', '?')}"
        + (" (sources changed since — re-run with refresh)" if run["summary"].get("sources_changed") else "")
        + ".",
    ]
    for cls in ("missing", "thin", "covered", "unscored"):
        rows = [r for r in run["coverage"] if r["class"] == cls]
        if not rows:
            continue
        name, blurb = _SECTION[cls]
        lines += ["", f"## {name} ({len(rows)})", "", blurb]
        for r in rows:
            lines += ["", f"### {r['topic']}", f"- Question: {r['question']}"]
            if r.get("why_it_matters"):
                lines.append(f"- Why: {r['why_it_matters']}")
            if r["evidence"]:
                lines.append("- Evidence:")
                lines += [f"  - {_fmt_hit(h)}" for h in r["evidence"]]
            elif cls != "unscored":
                lines.append("- Evidence: none")
    return "\n".join(lines) + "\n"


__all__ = [
    "Need", "collect_needs", "build_prompt", "distil_needs", "score_coverage", "classify",
    "estimate_gap_map", "run_gap_map", "latest_gap_map",
    "COVERED_MIN_SIMILARITY", "COVERED_MIN_FILES", "THIN_MIN_SIMILARITY",
    "RELEVANT_MIN_SIMILARITY", "EMBED_DOWN",
]
