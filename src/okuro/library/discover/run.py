# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: One library-discover run — intents (by channel) → connectors →
#   licence gate → OpenAlex quality enrichment (one batch for every source)
#   → score → candidate rows grouped by quality tier — plus its cost
#   estimate, a quality-only re-enrichment of stored rows, and pulling one
#   candidate into the file library with its provenance + licence: okuro
#   downloads it (fetch), or the owner downloads it in a browser and attaches
#   the file (attach) when the source refuses this host.
# index: def discover | def estimate_discover | def enrich_project | def fetch_and_ingest | def dismiss |
#        def sources_for | def channels_for | _enabled_sources | _calls_for | _published_alternative |
#        attach: class AttachError | def attach_max_bytes | def safe_filename |
#        def check_attach_candidate | def check_attach_bytes | def ingest_candidate_bytes |
#        def attach_bytes | def attach_path | def attach_hint_for
# AGENT_HEADER_END -->
"""discover / estimate / fetch.

A run never raises for a source that fails: the error is in ``errors`` and
the other sources still answer. Only open-licence candidates are kept —
anything with no licence, an unknown one, or "all rights reserved" is
counted in ``dropped.unlicensed`` and never stored.
"""

from __future__ import annotations

import logging
import os
import re
import unicodedata
from pathlib import Path
from typing import Any, Optional

from okuro.db import get_db
from okuro.library.discover import connectors, quality, store
from okuro.library.discover.connectors import base as cbase
from okuro.library.discover.connectors.base import (
    MAX_DOWNLOAD_BYTES, FetchError, RefusedDownload, expect_document, is_open, normalize_licence,
    pick_filename,
)

log = logging.getLogger("okuro.library.discover.run")

DEFAULT_LIMIT_PER_INTENT = 10


def _project_exists(project: str) -> bool:
    return bool(get_db().fetchone("SELECT id FROM projects WHERE id = ?", (project,)))


def _enabled_sources(sources: Optional[list[str]]) -> list:
    mods = [m for m in connectors.all_connectors() if m.ENABLED]
    if sources:
        unknown = [s for s in sources if s not in connectors.ORDER]
        if unknown:
            raise ValueError(f"unknown source(s): {', '.join(unknown)} — one of {', '.join(connectors.ORDER)}")
        mods = [m for m in mods if m.NAME in sources]
    return mods


def sources_for(intent: dict, mods: list) -> list:
    kinds = set(intent.get("kinds") or [])
    return [m for m in mods if not kinds or kinds & set(m.KINDS)]


def channels_for(channels: Optional[list[str]]) -> list[str]:
    """None / [] → both channels; otherwise the named ones (validated)."""
    if not channels:
        return list(store.CHANNELS)
    bad = [c for c in channels if c not in store.CHANNELS]
    if bad:
        raise ValueError(f"unknown channel(s): {', '.join(bad)} — one of {', '.join(store.CHANNELS)}")
    return [c for c in store.CHANNELS if c in channels]


def _in_channels(intent: dict, channels: list[str]) -> bool:
    return (intent.get("channel") or store.channel_of(intent.get("origin"))) in channels


def _calls_for(mod, limit: int) -> int:
    """HTTP calls one intent costs at this source (upper bound)."""
    return {"doab": 1 + limit, "oapen": 1 + limit, "arxiv": 1, "openstax": 0,
            "otl": 3, "rfc": 3, "openalex": 1}.get(mod.NAME, 1)


#: seconds between calls per source (connector SPACING_S / base default);
#: OpenAlex is paced by its token bucket (10 req/s keyless)
_SPACING = {"arxiv": 3.0, "openalex": 0.1}
#: sources whose candidates may need an OpenAlex title search (no DOI, not a listing, not arXiv)
_TITLE_SOURCES = {"otl"}


def estimate_discover(project: str, *, sources: Optional[list[str]] = None,
                      limit_per_intent: int = DEFAULT_LIMIT_PER_INTENT,
                      refresh_intents: bool = False, channels: Optional[list[str]] = None) -> dict:
    """What a run would cost. No network, no LLM.

    llm_calls: 0 when the cached intents match the current signals, else 1
    (+1 when the project has no gap-map needs yet and the gap map must run).
    http_calls (per source) / approx_seconds are upper bounds from each
    source's call pattern and its politeness spacing. ``enrich_http_calls``
    is the OpenAlex quality lookup: ceil(candidates / 50) DOI batches plus
    at most library.quality.max_title_lookups title searches (only for
    sources that can need one); it is in http_calls_total and
    approx_seconds. ``openalex`` breaks the OpenAlex part down in credits
    (search 10, batch 1, title 10; 1000 a day without a key). No LLM cost.
    """
    import math

    from okuro.library.discover.intents import collect_signals, signals_hash
    from okuro.library.discover.openalex import BATCH, CREDITS_FILTER, CREDITS_SEARCH, KEYLESS_DAILY_CREDITS

    chans = channels_for(channels)
    signals = collect_signals(project, allow_run=False)
    shash = signals_hash(signals)
    current = store.list_intents(project)
    cached = bool(current) and all(i["source_hash"] == shash for i in current) \
        and any(not i["edited"] for i in current)
    from okuro.library import gaps

    gap = gaps.latest_gap_map(project)
    gap_needed = not (gap and gap.get("needs"))
    llm = 0 if (cached and not refresh_intents) else 1 + (1 if gap_needed else 0)
    intents = [i for i in current if i.get("enabled", True) and _in_channels(i, chans)] if cached else []
    # unknown until built: the typical middle of 3-10, halved for one channel
    n_intents = len(intents) or (6 if len(chans) == len(store.CHANNELS) else 3)
    mods = _enabled_sources(sources)
    per_source = {}
    cands_max = 0
    title_max = 0
    for m in mods:
        relevant = sum(1 for i in intents if sources_for(i, [m])) if intents else n_intents
        calls = relevant * _calls_for(m, limit_per_intent) + (1 if m.NAME == "openstax" else 0)
        per_source[m.NAME] = calls
        if m.NAME != "openalex":  # openalex candidates carry their quality already
            cands_max += relevant * limit_per_intent
        if m.NAME in _TITLE_SOURCES:
            title_max += relevant * limit_per_intent
    batches = math.ceil(cands_max / BATCH) if cands_max else 0
    titles = min(title_max, quality.max_title_lookups())
    enrich_calls = batches + titles
    searches = per_source.get("openalex", 0)
    credits = searches * CREDITS_SEARCH + batches * CREDITS_FILTER + titles * CREDITS_SEARCH
    seconds = sum(c * _SPACING.get(n, 1.0) for n, c in per_source.items()) + enrich_calls * _SPACING["openalex"]
    return {
        "project": project, "intents_cached": cached, "intents": len(intents) if cached else None,
        "channels": chans,
        "llm_calls": llm, "gap_map_needed": gap_needed and llm > 0,
        # what POST /intents/rebuild costs: always the intent call, plus the gap map without needs
        "rebuild_llm_calls": 1 + (1 if gap_needed else 0),
        "sources": [m.NAME for m in mods], "http_calls": per_source,
        "enrich_http_calls": enrich_calls,
        "http_calls_total": sum(per_source.values()) + enrich_calls, "approx_seconds": int(seconds),
        "openalex": {"search_calls": searches, "enrich_batches": batches, "title_lookups_max": titles,
                     "credits": credits, "daily_credits_keyless": KEYLESS_DAILY_CREDITS},
        "limit_per_intent": limit_per_intent, "downloads": 0,
        "note": "discover downloads nothing; ingest is a separate step per candidate",
    }


def discover(project: str, *, sources: Optional[list[str]] = None,
             limit_per_intent: int = DEFAULT_LIMIT_PER_INTENT,
             refresh_intents: bool = False, channels: Optional[list[str]] = None) -> dict[str, Any]:
    """intents → connectors → licence gate → quality → score → upsert candidates.

    Returns {intents, candidates (the rows that pass the quality gate —
    convention library.quality.min_tier, default reviewed; new first, then
    by score), groups {reviewed, preprint, unknown} (every row by tier;
    retracted rows are stored but never listed), tier_counts (retracted
    included), min_tier, channels, quality (enrichment stats: OpenAlex calls,
    credits, budget left), dropped: {unlicensed, duplicates, language,
    same_work}, llm_calls, estimate, errors, new_count (every tier),
    sources_queried}. Each candidate carries ``first_seen``, ``quality`` and
    ``tier``.
    """
    from okuro.library.discover.intents import build_intents_meta
    from okuro.library.discover.openalex import norm_doi
    from okuro.library.discover.score import score

    project = (project or "").strip()
    if not project or not _project_exists(project):
        raise ValueError(f"no such project: {project!r}")
    chans = channels_for(channels)
    limit = max(1, min(int(limit_per_intent or DEFAULT_LIMIT_PER_INTENT), 50))
    estimate = estimate_discover(project, sources=sources, limit_per_intent=limit,
                                 refresh_intents=refresh_intents, channels=chans)
    mods = _enabled_sources(sources)
    intents, meta = build_intents_meta(project, refresh=refresh_intents)
    active = [i for i in intents if i.get("enabled", True) and _in_channels(i, chans)]

    from okuro.jobs import progress

    known = store.known_identifiers(project)
    dropped = {"unlicensed": 0, "duplicates": 0, "language": 0, "same_work": 0}
    errors: dict[str, str] = {}
    # a library_discover job counts (intent, source) queries; inline: no-op
    progress.claim("queries", sum(len(sources_for(i, mods)) for i in active))
    queried: set[str] = set()
    per_intent: list[tuple[dict, list[dict]]] = []
    for intent in active:
        found: list[dict] = []
        for mod in sources_for(intent, mods):
            queried.add(mod.NAME)
            try:
                found += [c.to_dict() for c in mod.search(intent, limit=limit)]
            except Exception as exc:  # noqa: BLE001 — one source must not sink the run
                errors[mod.NAME] = f"{type(exc).__name__}: {str(exc)[:200]}"
                log.info("discover: %s failed for intent %s: %s", mod.NAME, intent.get("id"), exc)
            progress.advance("queries")
        langs = set(intent.get("languages") or [])
        kept = []
        for c in found:
            if not is_open(c.get("licence")):
                dropped["unlicensed"] += 1
                continue
            if langs and c.get("language") and c["language"] not in langs:
                dropped["language"] += 1
                continue
            kept.append(c)
        per_intent.append((intent, kept))

    # one quality pass for every unique candidate of every source and intent
    uniq: dict[str, dict] = {}
    for _intent, kept in per_intent:
        for c in kept:
            uniq.setdefault(c["key"], c)
    # the openalex connector finds what the catalogues already list: keep the
    # catalogue's row (its listing is the review), drop the OpenAlex copy
    other_dois = {norm_doi(c.get("doi")) for c in uniq.values() if c["source"] != "openalex"}
    other_dois |= store.candidate_dois(project, exclude_source="openalex")
    other_dois.discard(None)
    same = {k for k, c in uniq.items() if c["source"] == "openalex" and norm_doi(c.get("doi")) in other_dois}
    for k in same:
        del uniq[k]
    qstats = quality.enrich(list(uniq.values()), cached=store.quality_map(project))

    best: dict[str, dict] = {}   # candidate key → best Scored across intents
    for intent, kept in per_intent:
        rated = []
        for c in kept:
            if c["key"] in same:
                dropped["same_work"] += 1
                continue
            (c.get("extra") or {}).pop("quality", None)
            c["quality"] = uniq[c["key"]]["quality"]
            rated.append(c)
        for s in score(intent, rated, project, known=known):
            if s["duplicate"]:
                dropped["duplicates"] += 1
                continue
            prev = best.get(s["key"])
            if prev is None or s["score"] > prev["score"]:
                best[s["key"]] = s

    rows = []
    for s in best.values():
        row, inserted = store.upsert_candidate(project, s)
        row["first_seen"] = inserted
        rows.append(row)
    order = {"new": 0, "failed": 1, "ingested": 2, "dismissed": 3}
    rows.sort(key=lambda r: (order.get(r["status"], 4), not r["first_seen"], -r["score"]))
    floor = quality.min_tier()
    gate = quality.tiers_at_or_above(floor)
    counts = dict.fromkeys(quality.TIERS, 0)
    for r in rows:
        counts[r["tier"]] = counts.get(r["tier"], 0) + 1
    return {
        "project": project, "intents": intents, "intents_from": meta.get("from"),
        "intents_error": meta.get("error"), "channels": chans,
        "candidates": [r for r in rows if r["tier"] in gate],
        "groups": {g: [r for r in rows if r["tier"] == g] for g in quality.GROUPS},
        "tier_counts": counts, "min_tier": floor, "quality": qstats,
        "new_count": sum(1 for r in rows if r["first_seen"]),
        "dropped": dropped, "llm_calls": int(meta.get("llm_calls") or 0),
        "estimate": estimate, "errors": errors, "sources_queried": sorted(queried),
    }


def enrich_project(project: str, *, force: bool = False, status: Optional[str] = None) -> dict[str, Any]:
    """Re-run the OpenAlex quality pass on a project's STORED candidates —
    no connector search, no LLM. Each row gets its quality and a rescored
    authority (relevance and novelty stay as the run measured them).
    Returns {project, candidates, quality (stats), tier_counts, min_tier,
    top_reviewed (5 best new reviewed rows)}."""
    from okuro.library.discover.score import W_AUTHORITY, W_NOVELTY, W_RELEVANCE, authority, why_quality

    project = (project or "").strip()
    if not project or not _project_exists(project):
        raise ValueError(f"no such project: {project!r}")
    rows = store.list_candidates(project, status or None, limit=100_000)
    cached = {r["key"]: r["quality"] for r in rows if r.get("quality")}
    stats = quality.enrich(rows, cached=cached, force=force)
    intents: dict[str, dict] = {}
    for r in rows:
        iid = r.get("intent_id")
        if iid and iid not in intents:
            try:
                intents[iid] = store.get_intent(iid)
            except KeyError:
                intents[iid] = {}
        auth = authority(intents.get(iid) or {}, r)
        sc = dict(r.get("scores") or {})
        sc["authority"] = auth
        final = round(W_RELEVANCE * float(sc.get("relevance") or 0) + W_NOVELTY * float(sc.get("novelty") or 0)
                      + W_AUTHORITY * auth, 4)
        why = {**(r.get("why") or {}), "authority": auth, "quality": why_quality(r)}
        store.set_candidate_quality(r["id"], r["quality"], score=final, scores=sc, why=why)
    top = store.list_candidates(project, "new", limit=5, tiers=["reviewed"])
    return {"project": project, "candidates": len(rows), "quality": stats,
            "tier_counts": store.tier_counts(project), "min_tier": quality.min_tier(),
            "top_reviewed": top}


# --- pulling one candidate into the library: fetch or attach -----------------------

#: default for the convention ``library.attach_max_bytes``
ATTACH_MAX_BYTES_DEFAULT = 200 * 1024 * 1024
#: kinds a candidate's file can be: a container (zip / folder) has no text of
#: its own and would hang the provenance on the box, not the book
_ATTACH_KINDS = {"document", "text", "slides", "audio", "video", "image"}


class AttachError(ValueError):
    """An attach okuro refuses. ``status``: 409 the candidate's state forbids
    it, 413 too large, 415 not a file okuro reads (or not the file at all)."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def attach_max_bytes() -> int:
    """Convention ``library.attach_max_bytes`` (~/.okuro/config.yaml), else 200 MB."""
    from okuro.yu.conventions import get_convention

    try:
        v = int(get_convention("library.attach_max_bytes", ATTACH_MAX_BYTES_DEFAULT))
    except (TypeError, ValueError):
        return ATTACH_MAX_BYTES_DEFAULT
    return v if v > 0 else ATTACH_MAX_BYTES_DEFAULT


def attach_hint_for(cand: dict, exc: RefusedDownload) -> dict:
    """{url, download_url, reason} — url is the page to open (the candidate's
    landing page when it has one), download_url what this host was refused."""
    return {"url": cand.get("url") or exc.url, "download_url": exc.url, "reason": exc.reason}


def safe_filename(name: Optional[str], cand: dict, mime: Optional[str] = None) -> str:
    """The upload's own name, reduced to a plain basename okuro can pick a
    reader from: no directories, no control or shell characters, ≤ 120 chars
    with the extension kept. Nothing usable → the candidate's title slug with
    the extension the mime type says."""
    raw = unicodedata.normalize("NFKC", str(name or ""))
    raw = raw.replace("\\", "/").rsplit("/", 1)[-1]
    raw = "".join(ch for ch in raw if unicodedata.category(ch)[0] != "C")
    raw = re.sub(r"[^\w.\- ()]+", "_", raw).strip(" ._")
    stem, ext = os.path.splitext(raw)
    ext = ext.lower() if re.fullmatch(r"\.[a-z0-9]{1,8}", ext.lower() or "") else ""
    stem = stem.strip(" ._")[: 120 - len(ext)]
    if not stem:
        return pick_filename(cand, mime or "", "file" + ext)
    return stem + ext


_HTML_HEAD = (b"<!doctype html", b"<html", b"<head", b"<?xml version")


def check_attach_bytes(data: bytes, filename: Optional[str], mime: Optional[str], cand: dict) -> tuple[str, str]:
    """Size cap, a reader okuro has, and "is this the file, not the page" —
    on the bytes only, never opened with anything but the extractors later.
    Returns ``(safe filename, kind)``; raises AttachError / ValueError."""
    from okuro.files.extract import kind_for

    if not data:
        raise ValueError("the file is empty")
    cap = attach_max_bytes()
    if len(data) > cap:
        raise AttachError(f"the file is over the {cap // (1024 * 1024)} MB attach cap "
                          f"(convention library.attach_max_bytes)", 413)
    name = safe_filename(filename, cand, mime)
    kind = kind_for(name, mime)
    if kind is None:
        raise AttachError(f"okuro has no reader for '{name}' — attach the PDF, text, document or "
                          f"slides file", 415)
    if kind not in _ATTACH_KINDS:
        raise AttachError(f"'{name}' is a {kind} — attach the book file itself, not a container", 415)
    head = data[:1024].lstrip().lower()
    if head.startswith(_HTML_HEAD) and b"<html" in data[:4096].lower():
        raise AttachError("this is a saved web page, not the book — on the source page use its "
                          "download button and attach that file", 415)
    if name.lower().endswith(".pdf") and b"%PDF-" not in data[:1024]:
        raise AttachError(f"'{name}' is named .pdf but is not a PDF — attach the downloaded file "
                          f"itself", 415)
    return name, kind


def check_attach_candidate(candidate_id: str, project: Optional[str]) -> tuple[dict, Optional[dict]]:
    """``(candidate, existing file row or None)``. A dismissed candidate is
    refused (409); an ingested one answers its file with ``existed: true``."""
    from okuro.files.store import get_file

    cand = store.find_candidate(candidate_id, project)
    if project and cand["project"] != project:
        raise ValueError(f"candidate {candidate_id} belongs to project '{cand['project']}', not '{project}'")
    if cand["status"] == "dismissed":
        raise AttachError(f"'{cand['title']}' is dismissed — nothing is attached to a dismissed candidate", 409)
    if cand["status"] == "ingested" and cand.get("file_id"):
        try:
            row = get_file(cand["file_id"])
        except KeyError:
            row = None  # the file was deleted since — attach again
        if row is not None:
            row["existed"] = True
            row["candidate"] = cand
            row["file_source"] = store.file_source(row["id"])
            return cand, row
    if not is_open(cand.get("licence")):
        raise ValueError(f"'{cand['title']}' has no open licence on record — not ingested")
    return cand, None


def ingest_candidate_bytes(candidate_id: str, data: bytes, *, filename: str, mime: Optional[str],
                           project: Optional[str] = None, claims: bool = False,
                           how: str = "attach", provenance: Optional[dict] = None,
                           version: Optional[str] = None) -> dict[str, Any]:
    """Ingest bytes AS this candidate — the step fetch and attach share.

    okuro.files.store.ingest_bytes stores and reads them (dedup on sha256 per
    project: the same bytes answer the existing row with ``existed``); the
    file_sources row is written from the candidate (source, source_id, url,
    licence, doi, isbn, authors, year — licence as the catalogue records it,
    ``licence_source: "candidate"``); the candidate becomes ``ingested`` with
    its file_id and meta ``ingest`` = {how, sha256, filename, bytes, at}.
    ``how="attach"`` runs check_attach_candidate + check_attach_bytes first.
    ``provenance`` overrides file_sources fields (licence, doi, pdf_url) when
    the bytes are the published version rather than the listed copy;
    ``version`` ("published" | None) is kept in meta ``ingest``.
    Returns the file row plus ``candidate`` and ``file_source``.
    """
    from okuro.files.store import ingest_bytes

    if how not in ("attach", "fetch"):
        raise ValueError(f"how must be 'attach' or 'fetch', not {how!r}")
    if how == "attach":
        cand, existing = check_attach_candidate(candidate_id, project)
        if existing is not None:
            return existing
        filename, _kind = check_attach_bytes(data, filename, mime, cand)
    else:
        cand = store.find_candidate(candidate_id, project)
    row = ingest_bytes(data, filename=filename, mime=mime, project=cand["project"], title=cand["title"],
                       claims=claims,
                       created_by="library.discover" if how == "fetch" else "library.discover.attach")
    store.record_file_source(row["id"], {**cand, **(provenance or {})})
    # Stored but unreadable (scanned PDF, empty text) is still ingested — the
    # original is kept and a re-extract can read it later — but say so.
    note = None if row.get("status") == "ok" else \
        f"stored, but the text could not be read ({row.get('status')}: {row.get('error') or 'no text'})"
    ingest_meta = {"how": how, "sha256": row.get("sha256"), "filename": filename,
                   "bytes": len(data), "at": store.now()}
    if version:
        ingest_meta["version"] = version
    meta = {"ingest": ingest_meta, "attach_hint": None}
    updated = store.set_candidate_status(cand["id"], "ingested", file_id=row["id"], error=note, meta=meta)
    row["candidate"] = updated
    row["file_source"] = store.file_source(row["id"])
    return row


def attach_bytes(candidate_id: str, data: bytes, *, filename: Optional[str], mime: Optional[str] = None,
                 project: Optional[str] = None, claims: bool = False) -> dict[str, Any]:
    """The owner's download of a candidate (HTTP upload) → ingest_candidate_bytes(how="attach").
    A failed attach leaves the candidate as it was: the hint to try again stays."""
    return ingest_candidate_bytes(candidate_id, data, filename=filename or "", mime=mime, project=project,
                                  claims=claims, how="attach")


def attach_path(candidate_id: str, path: str, *, project: Optional[str] = None,
                claims: bool = False) -> dict[str, Any]:
    """A file on this host (agent / MCP) → the same checks and ingest as an upload.
    The size is checked on the inode before anything is read."""
    import mimetypes

    p = Path(os.path.expanduser(str(path or ""))).resolve()
    if not p.is_file():
        raise ValueError(f"no such file: {path}")
    cand, existing = check_attach_candidate(candidate_id, project)
    if existing is not None:
        return existing
    cap = attach_max_bytes()
    if p.stat().st_size > cap:
        raise AttachError(f"{p.name} is over the {cap // (1024 * 1024)} MB attach cap "
                          f"(convention library.attach_max_bytes)", 413)
    with p.open("rb") as fh:
        data = fh.read(cap + 1)
    return attach_bytes(cand["id"], data, filename=p.name, mime=mimetypes.guess_type(p.name)[0],
                        project=project, claims=claims)


def _published_alternative(cand: dict) -> Optional[tuple[str, str]]:
    """``(pdf url, licence)`` of the published version's open PDF when the
    candidate's quality knows one that differs from the listed copy and
    carries an open licence of its own; else None."""
    q = cand.get("quality") or {}
    url = q.get("oa_pdf_url")
    if not (url and q.get("published_version_doi") and q.get("oa_pdf_version") == "publishedVersion"):
        return None
    if url == cand.get("pdf_url"):
        return None
    lic = normalize_licence(q.get("oa_pdf_license"))
    return (url, lic) if is_open(lic) else None


def fetch_and_ingest(candidate_id: str, *, project: Optional[str] = None,
                     claims: bool = False) -> dict[str, Any]:
    """Download one candidate (≤ 200 MB), then ingest_candidate_bytes(how="fetch").

    The bytes are untrusted: the download streams into memory under the cap
    (connectors.base.http_get aborts past it) and goes straight to
    files.store.ingest_bytes, which takes bytes — only its extractors touch
    them; nothing is executed. No temp file: it would be a second copy of
    what the blob store keeps anyway.
    On failure: status ``failed`` with the error, and the error is raised
    (FetchError / ExtractError / ValueError). A RefusedDownload (403, a web
    page, no file listed) also stores meta ``attach_hint`` on the candidate
    and carries it as ``exc.attach_hint`` — the owner downloads the file in a
    browser and attaches it.
    A preprint whose quality names an open published version
    (_published_alternative) downloads that PDF first and records its
    licence + DOI; if that download fails, the listed copy is fetched.
    """
    cand = store.find_candidate(candidate_id, project)
    if project and cand["project"] != project:
        raise ValueError(f"candidate {candidate_id} belongs to project '{cand['project']}', not '{project}'")
    if not is_open(cand.get("licence")):
        raise ValueError(f"'{cand['title']}' has no open licence on record — not downloaded")
    mod = connectors.get(cand["source"])
    provenance, version = None, None
    alt = _published_alternative(cand)
    try:
        data = None
        if alt:
            try:
                res = cbase.http_get(alt[0], max_bytes=MAX_DOWNLOAD_BYTES, timeout=300)
                expect_document(res, alt[0])
                data, filename = res.body, pick_filename(cand, res.content_type, res.url)
                mime = (res.content_type or "").split(";")[0].strip() or "application/pdf"
                provenance = {"licence": alt[1], "doi": cand["quality"]["published_version_doi"],
                              "pdf_url": alt[0]}
                version = "published"
            except FetchError as exc:  # the listed copy is still there
                log.info("discover: published version of %s not fetched (%s) — listed copy", cand["id"], exc)
                data = None
        if data is None:
            data, filename, mime = mod.fetch(cand)
        if len(data) > MAX_DOWNLOAD_BYTES:
            raise FetchError(f"download is over the {MAX_DOWNLOAD_BYTES // (1024 * 1024)} MB cap")
    except RefusedDownload as exc:
        hint = attach_hint_for(cand, exc)
        store.set_candidate_status(cand["id"], "failed", error=f"{type(exc).__name__}: {str(exc)[:300]}",
                                   meta={"attach_hint": hint})
        exc.attach_hint = hint  # type: ignore[attr-defined]
        raise
    except Exception as exc:
        store.set_candidate_status(cand["id"], "failed", error=f"{type(exc).__name__}: {str(exc)[:300]}",
                                   meta={"attach_hint": None})
        raise
    try:
        return ingest_candidate_bytes(cand["id"], data, filename=filename, mime=mime, claims=claims,
                                      how="fetch", provenance=provenance, version=version)
    except Exception as exc:
        store.set_candidate_status(cand["id"], "failed", error=f"{type(exc).__name__}: {str(exc)[:300]}",
                                   meta={"attach_hint": None})
        raise


def dismiss(candidate_id: str, *, project: Optional[str] = None) -> dict:
    cand = store.find_candidate(candidate_id, project)
    return store.set_candidate_status(cand["id"], "dismissed")


__all__ = ["discover", "estimate_discover", "enrich_project", "fetch_and_ingest", "dismiss", "sources_for",
           "channels_for",
           "ingest_candidate_bytes", "attach_bytes", "attach_path", "AttachError", "attach_max_bytes"]
