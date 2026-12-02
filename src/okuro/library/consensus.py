# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The consensus / contradiction pass over the ingested library — for
#   one topic, what each source (book, paper, deck, recording) says, where they
#   agree, where they contradict, with page / slide / timestamp citations.
#   gather (no LLM) → analyse (ONE LLM call) → report artifact → persisted run
#   → optional knowledge-graph triples (opt-in).
# index: constants (PREDICATE_*) | dataclass SourceExcerpt | def gather |
#        def pack_excerpts | def analyse | def estimate_consensus |
#        def run_consensus | def list_consensus_runs | def get_consensus_run |
#        _render_report | _write_kg | _resolve
# AGENT_HEADER_END -->
"""What do the sources say about X — and where do they disagree?

    gather(topic)   top units PER FILE (okuro.files.store.search_units)
         │          no LLM; also what estimate_consensus returns
    analyse()       ONE bridge call; strict JSON: positions, agreements,
         │          contradictions, open questions
    report          artifact(kind="report") — sources table, agreements,
         │          contradictions as source-A / source-B table, open questions
    persist         library_consensus_runs row (migration 198)
    write_kg        OPT-IN: agreements → "supported by", contradictions →
                    "contradicts", each triple carrying a file's evidence
                    artifact as source_artifact_id

The LLM never sees file ids. Each source is labelled ``S1..Sn`` and every
citation it returns is resolved back to a gathered file; a citation naming an
unknown label is dropped and counted (status ``partial``). A locator the LLM
returns that is not among the gathered excerpts of that source is kept but
marked ``verified: false``.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

from okuro.db import get_db

log = logging.getLogger(__name__)

#: KG predicate for an agreement: (claim subject or topic) —supported by→ (claim).
PREDICATE_SUPPORTED_BY = "supported by"
#: KG predicate for a contradiction: (side A position) —contradicts→ (side B position).
PREDICATE_CONTRADICTS = "contradicts"
#: Confidence of a contradiction triple — a disagreement, not a fact.
CONTRADICTION_CONFIDENCE = 0.6

#: Most characters of excerpt text sent to the LLM in one call.
MAX_INPUT_CHARS = 24_000
#: One excerpt never takes more than this, so one long unit cannot crowd out the rest.
MAX_EXCERPT_CHARS = 2_000
#: Label used for a unit without a locator (a plain text file is one unit).
NO_LOCATOR = "text"

_SYSTEM = (
    "You compare what several sources say about ONE topic. You get excerpts, each "
    "headed [S<n> · <locator>] — S<n> names the source, the locator the page, slide "
    "or timestamp. Use ONLY the excerpts; never add outside knowledge.\n"
    "Return ONLY one JSON object, no prose, in exactly this shape:\n"
    '{"positions": [{"source": "S1", "locator": "page 4", "claim": "one line"}],\n'
    ' "agreements": [{"subject": "short noun phrase", "claim": "one line", '
    '"sources": [{"source": "S1", "locator": "page 4"}, {"source": "S2", "locator": "slide 3"}]}],\n'
    ' "contradictions": [{"point": "what they disagree on", "sides": ['
    '{"source": "S1", "locator": "page 4", "position": "one line"}, '
    '{"source": "S2", "locator": "slide 3", "position": "one line"}]}],\n'
    ' "open": ["a question about the topic that no excerpt answers"]}\n'
    "Rules:\n"
    "- positions: one line per source per sub-point of the topic.\n"
    "- agreements: only claims at least TWO different sources make.\n"
    "- contradictions: only when sides from DIFFERENT sources cannot both be true. "
    "A difference in emphasis, scope or detail is not a contradiction.\n"
    "- Copy source labels and locators exactly as they appear in the excerpt headers.\n"
    "- Empty arrays are fine. Short, plain sentences."
)


@dataclass
class SourceExcerpt:
    file_id: str
    title: str
    locator: Optional[str]
    text: str
    similarity: Optional[float]


# --- gather (no LLM) ---------------------------------------------------------

def gather(topic: str, project: Optional[str] = None, *, per_file: int = 4,
           files: int = 8) -> dict[str, Any]:
    """Top ``per_file`` units of each of the top ``files`` files for ``topic``.

    Returns ``{"excerpts": [SourceExcerpt…], "files": [{file_id, title, kind,
    artifact_id, best_similarity, locators}]}`` — files in rank order, the
    order their ``S<n>`` labels follow.
    """
    from okuro.files.store import search_units

    hits = search_units(topic, project, per_file=per_file, files=files)
    excerpts: list[SourceExcerpt] = []
    consulted: dict[str, dict] = {}
    for h in hits:
        excerpts.append(SourceExcerpt(file_id=h["file_id"], title=h["title"],
                                      locator=h.get("locator"), text=h.get("text") or "",
                                      similarity=h.get("similarity")))
        f = consulted.setdefault(h["file_id"], {
            "file_id": h["file_id"], "title": h["title"], "kind": h.get("kind"),
            "artifact_id": h.get("artifact_id"), "best_similarity": h.get("similarity"),
            "locators": [],
        })
        f["locators"].append(h.get("locator"))
    return {"excerpts": excerpts, "files": list(consulted.values())}


def _label_map(excerpts: list[SourceExcerpt]) -> dict[str, str]:
    """file_id → ``S<n>`` in first-seen order (gather returns files ranked)."""
    labels: dict[str, str] = {}
    for e in excerpts:
        if e.file_id not in labels:
            labels[e.file_id] = f"S{len(labels) + 1}"
    return labels


def pack_excerpts(topic: str, excerpts: list[SourceExcerpt],
                  max_chars: int = MAX_INPUT_CHARS) -> tuple[str, list[SourceExcerpt]]:
    """The user prompt for :func:`analyse` and the excerpts that fit in it.

    Excerpts go in by similarity (best first), each truncated to its share of
    the budget; whatever no longer fits is left out. Labels come from the
    full list so ``S<n>`` is stable whatever was cut.
    """
    labels = _label_map(excerpts)
    ordered = sorted(excerpts, key=lambda e: e.similarity if e.similarity is not None else -1.0,
                     reverse=True)
    share = max(400, min(MAX_EXCERPT_CHARS, max_chars // max(1, len(ordered))))
    titles = {e.file_id: e.title for e in excerpts}
    head = f"TOPIC: {topic}\n\nSOURCES:\n" + "\n".join(
        f"{label} = {titles[fid]}" for fid, label in labels.items()) + "\n\nEXCERPTS:\n"
    parts, used, size = [head], [], len(head)
    for e in ordered:
        text = e.text.strip()
        if len(text) > share:
            text = text[:share].rstrip() + " …"
        block = f"\n[{labels[e.file_id]} · {e.locator or NO_LOCATOR}]\n{text}\n"
        if size + len(block) > max_chars and used:
            continue
        parts.append(block)
        used.append(e)
        size += len(block)
    return "".join(parts), used


# --- analyse (one LLM call) --------------------------------------------------

def _parse_object(raw: str) -> Optional[dict]:
    from okuro.resonance.ingest import _extract_json_span

    span = _extract_json_span(raw or "", "{", "}")
    if not span:
        return None
    try:
        data = json.loads(span)
    except (ValueError, TypeError):
        try:
            import json_repair
            data = json_repair.loads(span)
        except Exception:  # noqa: BLE001
            return None
    return data if isinstance(data, dict) else None


def _resolve(cite: Any, by_label: dict[str, str], locators: dict[str, set]) -> Optional[dict]:
    """``{"source": "S2", "locator": …}`` → ``{file_id, locator, verified}``,
    None when the label names no gathered source."""
    if not isinstance(cite, dict):
        return None
    label = str(cite.get("source") or "").strip().upper()
    fid = by_label.get(label)
    if not fid:
        return None
    loc = cite.get("locator")
    loc = None if loc in (None, "", NO_LOCATOR) else str(loc).strip()
    return {"file_id": fid, "locator": loc, "verified": loc in locators.get(fid, set())}


def analyse(topic: str, excerpts: list[SourceExcerpt], *,
            provider: Optional[str] = None) -> dict[str, Any]:
    """ONE LLM call over the packed excerpts → positions, agreements,
    contradictions, open questions — every citation resolved to a file id.

    Returns the result plus ``llm_calls``, ``input_chars``, ``excerpts_used``,
    ``dropped_citations``, ``ok`` and ``error``.
    """
    out: dict[str, Any] = {"positions": [], "agreements": [], "contradictions": [], "open": [],
                           "llm_calls": 0, "input_chars": 0, "excerpts_used": 0,
                           "dropped_citations": 0, "ok": False, "error": None}
    if not excerpts:
        out["error"] = "no source matched the topic"
        return out
    from okuro.bridge.invoke import invoke

    prompt, used = pack_excerpts(topic, excerpts)
    out.update(input_chars=len(prompt), excerpts_used=len(used), llm_calls=1)
    res = invoke(prompt=prompt, system_prompt=_SYSTEM, capability="standard",
                 provider=provider, timeout=300)
    if not (isinstance(res, dict) and res.get("success")):
        out["error"] = f"LLM call failed: {(res or {}).get('error') or 'no answer'}"
        return out
    data = _parse_object(res.get("output") or "")
    if data is None:
        out["error"] = "the LLM answer was not readable JSON"
        return out

    labels = _label_map(excerpts)
    by_label = {v: k for k, v in labels.items()}
    locators: dict[str, set] = {}
    for e in excerpts:
        locators.setdefault(e.file_id, set()).add(e.locator)
    dropped = 0

    for p in data.get("positions") or []:
        c = _resolve(p, by_label, locators)
        if c is None or not (isinstance(p, dict) and p.get("claim")):
            dropped += 1
            continue
        out["positions"].append({**c, "claim": str(p["claim"])[:400]})

    for a in data.get("agreements") or []:
        if not (isinstance(a, dict) and a.get("claim")):
            continue
        cites = []
        for s in a.get("sources") or []:
            c = _resolve(s, by_label, locators)
            if c is None:
                dropped += 1
            else:
                cites.append(c)
        if len({c["file_id"] for c in cites}) < 2:
            continue  # an agreement needs two different sources
        out["agreements"].append({"subject": str(a.get("subject") or "").strip()[:200] or None,
                                  "claim": str(a["claim"])[:400], "sources": cites})

    for k in data.get("contradictions") or []:
        if not isinstance(k, dict):
            continue
        sides = []
        for s in k.get("sides") or []:
            c = _resolve(s, by_label, locators)
            if c is None or not s.get("position"):
                dropped += 1
            else:
                sides.append({**c, "position": str(s["position"])[:400]})
        if len({s["file_id"] for s in sides}) < 2:
            continue  # a contradiction needs two different sources
        out["contradictions"].append({"point": str(k.get("point") or "").strip()[:300],
                                      "sides": sides})

    out["open"] = [str(q)[:300] for q in (data.get("open") or []) if str(q).strip()]
    out.update(dropped_citations=dropped, ok=True)
    return out


# --- estimate (no LLM) -------------------------------------------------------

def estimate_consensus(topic: str, project: Optional[str] = None, *, per_file: int = 4,
                       files: int = 8) -> dict[str, Any]:
    """What a run would cost: gather only, no LLM call."""
    g = gather(topic, project, per_file=per_file, files=files)
    if not g["excerpts"]:
        return {"files": 0, "excerpts": 0, "input_chars": 0, "approx_tokens": 0, "llm_calls": 0}
    prompt, used = pack_excerpts(topic, g["excerpts"])
    chars = len(prompt) + len(_SYSTEM)
    return {"files": len(g["files"]), "excerpts": len(used), "input_chars": chars,
            "approx_tokens": chars // 4, "llm_calls": 1}


# --- report ------------------------------------------------------------------

def _cell(s: Any) -> str:
    return str(s if s is not None else "—").replace("|", "\\|").replace("\n", " ")


def _cite(c: dict, files: dict[str, dict]) -> str:
    f = files.get(c["file_id"], {})
    mark = "" if c.get("verified", True) else " (locator not in excerpts)"
    return f"{f.get('label', '?')} · {c.get('locator') or NO_LOCATOR}{mark}"


def _render_report(topic: str, date: str, consulted: list[dict], result: dict) -> str:
    files = {f["file_id"]: f for f in consulted}
    lines = [f"# Sources on {topic} — {date}", "",
             f"{len(consulted)} sources · {result.get('excerpts_used', 0)} excerpts · "
             f"{result.get('llm_calls', 0)} LLM call", "",
             "## Sources consulted", "",
             "| # | Source | Kind | Locators | Best match |", "|---|---|---|---|---|"]
    for f in consulted:
        locs = ", ".join(dict.fromkeys(l or NO_LOCATOR for l in f["locators"]))
        sim = "—" if f.get("best_similarity") is None else f"{f['best_similarity']:.2f}"
        lines.append(f"| {f['label']} | {_cell(f['title'])} | {_cell(f.get('kind'))} | "
                     f"{_cell(locs)} | {sim} |")

    lines += ["", "## Agreements", ""]
    if result["agreements"]:
        for a in result["agreements"]:
            cites = "; ".join(_cite(c, files) for c in a["sources"])
            lines.append(f"- {a['claim']} — {cites}")
    else:
        lines.append("No claim is made by two or more sources.")

    lines += ["", "## Contradictions", ""]
    if result["contradictions"]:
        lines += ["| Point | Source A says | Source B says |", "|---|---|---|"]
        for k in result["contradictions"]:
            a = k["sides"][0]
            for b in k["sides"][1:]:
                if b["file_id"] == a["file_id"]:
                    continue
                lines.append(f"| {_cell(k['point'])} | {_cell(a['position'])} ({_cite(a, files)}) | "
                             f"{_cell(b['position'])} ({_cite(b, files)}) |")
    else:
        lines.append("No contradiction between sources found.")

    lines += ["", "## Open questions", ""]
    lines += [f"- {q}" for q in result["open"]] or ["None named."]
    if result.get("dropped_citations"):
        lines += ["", f"_{result['dropped_citations']} citation(s) named no gathered source and "
                      f"were dropped._"]
    return "\n".join(lines) + "\n"


# --- knowledge graph (opt-in) ------------------------------------------------

def _write_kg(topic: str, project: Optional[str], result: dict,
              artifacts: dict[str, Optional[str]]) -> int:
    """Agreements and contradictions as triples. Each triple carries ONE
    source_artifact_id: kg_add is idempotent on (s, p, o, valid_from), so the
    same claim cannot be written once per source — the first cited source
    (best ranked) is the provenance, the source count sets the confidence."""
    from okuro.sense.kg import kg_add

    written = 0
    for a in result["agreements"]:
        fids = list(dict.fromkeys(c["file_id"] for c in a["sources"]))
        try:
            r = kg_add(subject=(a.get("subject") or topic)[:200], predicate=PREDICATE_SUPPORTED_BY,
                       object=a["claim"][:400], project=project,
                       source_artifact_id=artifacts.get(fids[0]),
                       confidence=min(0.95, 0.5 + 0.15 * len(fids)))
            written += 0 if str(r).startswith("Triple already exists") else 1
        except Exception as exc:  # noqa: BLE001 — one bad triple must not stop the rest
            log.info("consensus kg_add (agreement) failed: %s", exc)
    for k in result["contradictions"]:
        a = k["sides"][0]
        for b in k["sides"][1:]:
            if b["file_id"] == a["file_id"]:
                continue
            try:
                r = kg_add(subject=a["position"][:200], predicate=PREDICATE_CONTRADICTS,
                           object=b["position"][:400], project=project,
                           source_artifact_id=artifacts.get(a["file_id"]),
                           confidence=CONTRADICTION_CONFIDENCE)
                written += 0 if str(r).startswith("Triple already exists") else 1
            except Exception as exc:  # noqa: BLE001
                log.info("consensus kg_add (contradiction) failed: %s", exc)
    return written


# --- run + persistence -------------------------------------------------------

def run_consensus(topic: str, project: Optional[str] = None, *, write_kg: bool = False,
                  per_file: int = 4, files: int = 8,
                  provider: Optional[str] = None) -> dict[str, Any]:
    """gather → analyse → report artifact → persisted run (→ KG when
    ``write_kg``). Returns the run as :func:`get_consensus_run` does."""
    topic = (topic or "").strip()
    if len(topic) < 3:
        raise ValueError("topic must be at least 3 characters")
    project = project or None
    g = gather(topic, project, per_file=per_file, files=files)
    labels = _label_map(g["excerpts"])
    consulted = [{**f, "label": labels[f["file_id"]]} for f in g["files"]]
    result = analyse(topic, g["excerpts"], provider=provider)

    if not result["ok"]:
        status, error = "failed", result["error"]
    else:
        status, error = ("partial" if result["dropped_citations"] else "ok"), None

    artifact_id: Optional[str] = None
    kg_written = 0
    if result["ok"]:
        from okuro.sense.artifacts import artifact_write_strict

        date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        body = _render_report(topic, date, consulted, result)
        try:
            artifact_id = artifact_write_strict(
                kind="report", title=f"Sources on {topic} — {date}"[:200],
                summary=(f"{len(consulted)} sources · {len(result['agreements'])} agreements · "
                         f"{len(result['contradictions'])} contradictions on {topic}")[:400],
                body=body, project=project, created_by="library.consensus", confidence=0.7)
        except ValueError as exc:  # ArtifactRefused
            status, error = "partial", f"report artifact refused: {exc}"
        if write_kg:
            kg_written = _write_kg(topic, project, result,
                                   {f["file_id"]: f.get("artifact_id") for f in consulted})

    stored = {k: result[k] for k in ("positions", "agreements", "contradictions", "open",
                                     "dropped_citations", "input_chars", "excerpts_used")}
    run_id = str(uuid.uuid4())
    db = get_db()
    with db.write():
        db.execute(
            "INSERT INTO library_consensus_runs (id, project, topic, files_json, result_json, "
            "artifact_id, llm_calls, status, error, kg_written) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (run_id, project, topic, json.dumps(consulted, default=str),
             json.dumps(stored, default=str), artifact_id, result["llm_calls"], status, error,
             kg_written),
        )
    return get_consensus_run(run_id)


def _run_row(row: dict, *, full: bool) -> dict[str, Any]:
    out = dict(row)
    files = json.loads(out.pop("files_json") or "[]")
    result = json.loads(out.pop("result_json") or "{}")
    if full:
        out["files"], out["result"] = files, result
    else:
        out["file_count"] = len(files)
        out["agreement_count"] = len(result.get("agreements") or [])
        out["contradiction_count"] = len(result.get("contradictions") or [])
    return out


def get_consensus_run(run_id: str) -> dict[str, Any]:
    row = get_db().fetchone("SELECT * FROM library_consensus_runs WHERE id = ?", (run_id,))
    if not row:
        raise KeyError(f"unknown consensus run {run_id}")
    return _run_row(row, full=True)


def list_consensus_runs(project: Optional[str] = None, limit: int = 50) -> list[dict[str, Any]]:
    """Newest first, without the full result (counts instead)."""
    sql, params = "SELECT * FROM library_consensus_runs", []
    if project:
        sql += " WHERE project = ?"
        params.append(project)
    sql += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
    params.append(int(limit))
    return [_run_row(r, full=False) for r in get_db().fetchall(sql, tuple(params))]


__all__ = ["PREDICATE_SUPPORTED_BY", "PREDICATE_CONTRADICTS", "CONTRADICTION_CONFIDENCE",
           "SourceExcerpt", "gather", "pack_excerpts", "analyse", "estimate_consensus",
           "run_consensus", "list_consensus_runs", "get_consensus_run"]
