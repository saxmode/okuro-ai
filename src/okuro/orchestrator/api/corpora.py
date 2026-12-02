# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Managed-corpora API — add/sync/remove/list non-git document sources
#   backing the /corpora web route. A sync (one corpus or sync-all) is a
#   durable corpus_sync job (okuro.jobs — restart-safe, progress, one per
#   corpus: a second start is a 409 naming the running job); add still runs
#   as a background task. The UI polls status or GET /api/jobs/{job_id}.
#   Includes a /detect probe so the form can resolve a pasted url before
#   committing to it.
# index:
#   models
#   def _list_corpora
#   def _detect
#   def _add_corpus
#   def _start_sync
#   def _sync_corpus
#   def _remove_corpus
#   def _corpus_search
#   def _corpus_attachments
#   def _item_attachments
# AGENT_HEADER_END -->
"""REST surface for managed corpora.

Mirrors the managed-repos API deliberately — same background-task shape, same
poll-until-ready contract — because the two are the same operation over
different source kinds, and a user who has used /repos should not have to learn
a second interaction model.

The one addition is ``POST /api/corpora/detect``: the form's primary input is a
pasted url, so it needs to show what that url resolved to (source type, space
key, folder path) BEFORE the user commits. Detection is pure string parsing —
no network — so it is cheap enough to run on every keystroke pause.
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query
from pydantic import BaseModel

logger = logging.getLogger("okuro.orchestrator.api.corpora")

router = APIRouter(prefix="/api/corpora", tags=["corpora"])

# In-flight states — sync-all skips these so it never double-queues a corpus.
_BUSY = frozenset({"pending", "fetching", "indexing"})


# ── Models ───────────────────────────────────────────────────────────


class CorpusAddRequest(BaseModel):
    url: Optional[str] = None
    source_type: Optional[str] = None
    config: Optional[dict] = None
    name: Optional[str] = None
    workspace: str = "default"
    token_key: Optional[str] = None
    username: Optional[str] = None
    #: None = local vision engine only · True = also cloud (explicit) · False = none
    caption_images: Optional[bool] = None
    #: None/True = attachments go through the files pipeline · False = none
    ingest_attachments: Optional[bool] = None
    #: also transcribe audio/video attachments (slow); default deferred
    ingest_media: bool = False


class CorpusOut(BaseModel):
    id: str
    source_type: str
    source_ref: str
    workspace: str
    name: str
    path: str
    materialized: bool
    config: dict = {}
    status: str
    project_id: Optional[str] = None
    token_key: Optional[str] = None
    username: Optional[str] = None
    item_count: int = 0
    error: Optional[str] = None
    last_change: Optional[dict] = None
    last_synced_at: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    #: the last sync's attachment summary (= last_change.attachments)
    attachments: Optional[dict] = None


def _out(rec: dict) -> CorpusOut:
    return CorpusOut(**{**rec, "attachments": (rec.get("last_change") or {}).get("attachments")})


class CorpusAccepted(BaseModel):
    id: str
    status: str
    message: str
    #: the corpus_sync job (POST /{id}/sync) — poll GET /api/jobs/{job_id}
    job_id: Optional[str] = None
    kind: Optional[str] = None
    label: Optional[str] = None
    reason: Optional[str] = None


class DetectRequest(BaseModel):
    url: str


class DetectResult(BaseModel):
    source_type: str
    config: dict
    suggested_name: str
    label: str


# ── Endpoints ────────────────────────────────────────────────────────


@router.get("", response_model=list[CorpusOut])
def _list_corpora(workspace: Optional[str] = Query(None)) -> list[CorpusOut]:
    from okuro.corpus import list_corpora

    return [_out(c) for c in list_corpora(workspace)]


@router.get("/source-types")
def _source_types() -> dict:
    """What can be added, and which config keys each kind needs."""
    from okuro.corpus import describe_types

    return {"source_types": describe_types()}


@router.post("/detect", response_model=DetectResult)
def _detect(payload: DetectRequest) -> DetectResult:
    """Resolve a pasted url/path to a source type + config. No network.

    400 rather than a guess when nothing matches: silently defaulting to an
    adapter would surface much later as a confusing "space not found" during
    the background fetch, long after the user could connect it to their input.
    """
    from okuro.corpus.adapters import detect_source
    from okuro.corpus.lifecycle import _default_name

    try:
        detected = detect_source(payload.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    st, config = detected["source_type"], detected["config"]
    if st == "confluence":
        label = f"Confluence space {config['space_key']} on {config['base_url']}"
    elif st == "local_folder":
        label = f"Local folder {config['path']}"
    else:
        label = st
    return DetectResult(
        source_type=st,
        config=config,
        suggested_name=_default_name(st, config),
        label=label,
    )


def _bg_add(payload: CorpusAddRequest) -> None:
    from okuro.corpus import add_corpus

    try:
        add_corpus(
            url=payload.url,
            source_type=payload.source_type,
            config=payload.config or {},
            name=payload.name,
            workspace=payload.workspace,
            token_key=payload.token_key,
            username=payload.username,
            caption_images=payload.caption_images,
            ingest_attachments=payload.ingest_attachments,
            ingest_media=payload.ingest_media,
        )
    except Exception as exc:  # noqa: BLE001 — status persisted to the row by add_corpus
        logger.warning("corpus_add background job failed: %s", exc)


def _start_sync(corpus_ids: list[str], label: str, **opts) -> dict:
    """A corpus_sync job — 409 (detail {message, job_id}) when one of the
    corpora already has one queued or running, 503 when the runner refuses.
    sync-all is ONE job that syncs its corpora one at a time (parallel fetch +
    embed would hammer the shared embed service)."""
    from okuro.jobs import JobRefused, knowledge

    try:
        return knowledge.start_corpus_sync(corpus_ids, label=label, **opts)
    except knowledge.CorpusBusy as exc:
        raise HTTPException(status_code=409, detail={"message": str(exc), "job_id": exc.job_id,
                                                     "corpus_id": exc.corpus_id})
    except JobRefused as exc:
        from okuro.notify.errors import plain_error

        raise plain_error(503, "The sync could not start", exc, with_reason=True)


@router.post("", response_model=CorpusAccepted, status_code=202)
def _add_corpus(payload: CorpusAddRequest, background: BackgroundTasks) -> CorpusAccepted:
    """Accept a corpus and start fetch+index in the background.

    Resolution and the duplicate check run SYNCHRONOUSLY so a bad url or an
    already-managed name is a 400/409 the user sees immediately, rather than a
    row that silently lands in status='error' a minute later.
    """
    from okuro.corpus import get_corpus
    from okuro.corpus.adapters import detect_source
    from okuro.corpus.lifecycle import _default_name
    from okuro.corpus.paths import corpus_id, slugify

    source_type = payload.source_type
    config = dict(payload.config or {})
    if payload.url:
        try:
            detected = detect_source(payload.url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        source_type = source_type or detected["source_type"]
        config = {**detected["config"], **config}
    if not source_type:
        raise HTTPException(status_code=400, detail="pass either url, or source_type + config")

    try:
        name = payload.name or _default_name(source_type, config)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"cannot derive a name: {exc}")

    slug = corpus_id(slugify(payload.workspace), name)
    if get_corpus(slug):
        raise HTTPException(status_code=409, detail=f"corpus '{slug}' already managed")

    resolved = payload.model_copy(update={"source_type": source_type, "config": config, "name": name})
    background.add_task(_bg_add, resolved)
    return CorpusAccepted(id=slug, status="pending", message="fetch + index started")


@router.post("/sync-all", status_code=202)
def _sync_all(workspace: Optional[str] = Query(None),
              full: bool = Query(False, description="re-fetch every item and force re-index"),
              caption_images: Optional[bool] = Query(
                  None, description="omit = local vision engine only; true = also cloud; "
                                    "false = none"),
              ingest_attachments: Optional[bool] = Query(
                  None, description="omit/true = attachments through the files pipeline; "
                                    "false = none"),
              ingest_media: bool = Query(False, description="also transcribe audio/video "
                                         "attachments (slow)")) -> dict:
    """Sync every managed corpus (optionally scoped to a workspace) — one
    corpus_sync job over every corpus that is not busy (status in flight or a
    sync job already queued / running)."""
    from okuro.corpus import list_corpora
    from okuro.jobs import knowledge

    ids = [c["id"] for c in list_corpora(workspace)
           if c["status"] not in _BUSY and not knowledge.running_corpus_sync(c["id"])]
    body: dict = {"accepted": len(ids), "ids": ids,
                  "message": ("full re-fetch started" if full else "sync-all started")}
    if ids:
        job = _start_sync(ids, f"sync {len(ids)} corpora" if len(ids) > 1 else "",
                          full=full, caption_images=caption_images,
                          ingest_attachments=ingest_attachments, ingest_media=ingest_media)
        body.update({"job_id": job["job_id"], "kind": job["kind"], "label": job["label"],
                     "status": job["status"], "reason": job["reason"]})
    return body


@router.get("/{corpus_id}", response_model=CorpusOut)
def _get_corpus(corpus_id: str) -> CorpusOut:
    from okuro.corpus import get_corpus

    rec = get_corpus(corpus_id)
    if not rec:
        raise HTTPException(status_code=404, detail="managed corpus not found")
    return _out(rec)


@router.post("/{corpus_id}/sync", response_model=CorpusAccepted, status_code=202)
def _sync_corpus(corpus_id: str,
                 full: bool = Query(False, description="re-fetch every item and force re-index"),
                 caption_images: Optional[bool] = Query(
                     None, description="omit = local vision engine only; true = also cloud "
                                       "(explicit opt-in); false = none"),
                 estimate_captions: bool = Query(False, description="dry run: return the caption "
                                                 "estimate (200), sync nothing"),
                 ingest_attachments: Optional[bool] = Query(
                     None, description="omit/true = attachments through the files pipeline; "
                                       "false = none"),
                 ingest_media: bool = Query(False, description="also transcribe audio/video "
                                            "attachments (slow)"),
                 estimate_attachments: bool = Query(False, description="dry run: return the "
                                                    "attachment estimate (200), sync nothing")):
    """Start a sync as a corpus_sync job (202 with ``job_id``; 409 with the
    running job's id when this corpus already has one; the summaries land in
    ``last_change.captions`` and ``last_change.attachments``, the job's result
    and progress in GET /api/jobs/{job_id}), or — with ``estimate_captions`` and/or
    ``estimate_attachments`` — answer the dry run synchronously (200,
    ``{id, caption_estimate?, attachment_estimate?, dry_run}``): counts, nothing
    downloaded, nothing synced."""
    from fastapi.responses import JSONResponse

    from okuro.corpus import estimate_attachments_for, estimate_captions_for, get_corpus

    rec = get_corpus(corpus_id)
    if not rec:
        raise HTTPException(status_code=404, detail="managed corpus not found")
    if estimate_captions or estimate_attachments:
        body: dict = {"id": corpus_id, "dry_run": True}
        try:
            if estimate_captions:
                body["caption_estimate"] = estimate_captions_for(
                    corpus_id, full=full, caption_images=caption_images)
            if estimate_attachments:
                body["attachment_estimate"] = estimate_attachments_for(
                    corpus_id, full=full, ingest_media=ingest_media)
        except Exception as exc:  # noqa: BLE001 — a source error is the caller's to see
            raise HTTPException(status_code=502, detail=f"estimate failed: {exc}")
        return JSONResponse(body)
    job = _start_sync([rec["id"]], f"sync {rec.get('name') or rec['id']}", full=full,
                      caption_images=caption_images, ingest_attachments=ingest_attachments,
                      ingest_media=ingest_media)
    running = job["status"] in ("running", "waiting_gpu")
    message = ("full re-fetch started" if full else "sync started") if running else \
        f"sync queued — {job['reason'] or job['status']}"
    return CorpusAccepted(id=rec["id"], status="fetching" if running else "queued",
                          message=message, job_id=job["job_id"], kind=job["kind"],
                          label=job["label"], reason=job["reason"])


@router.get("/{corpus_id}/search")
def _corpus_search(corpus_id: str, q: str = Query(..., min_length=1),
                   n: int = Query(12, ge=1, le=50)) -> dict:
    """Semantic search scoped to this corpus.

    The same vectors cortex_search reaches — this endpoint exists so the UI can
    prove a corpus is queryable right after it indexes, not because corpora have
    a private search path.
    """
    from okuro.corpus import get_corpus

    rec = get_corpus(corpus_id)
    if not rec:
        raise HTTPException(status_code=404, detail="managed corpus not found")
    project = rec.get("project_id") or corpus_id
    root = rec.get("path") or ""
    try:
        from okuro.cortex.vectorstore import VectorStore

        results = VectorStore().search(q, n_results=n, project=project)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"search failed: {exc}")

    def rel(p: str) -> str:
        p = str(p)
        return p[len(root) + 1:] if root and p.startswith(root) else p

    return {
        "query": q,
        "project": project,
        "results": [
            {
                "path": rel(r.file_path),
                "score": float(r.relevance),
                "score_scale": r.score_scale,
                "snippet": r.snippet,
                "purpose": r.purpose or None,
            }
            for r in results
        ],
    }


@router.get("/{corpus_id}/attachments")
def _corpus_attachments(corpus_id: str, item_key: Optional[str] = Query(None)) -> dict:
    """Every attachment link of a corpus (or of one item with ``item_key``):
    the link row (item_key, attachment_id, file_id, version, filename, status,
    error, url, item_title, item_url) plus the file's title/kind/unit_count."""
    from okuro.corpus import get_corpus, list_attachments

    if not get_corpus(corpus_id):
        raise HTTPException(status_code=404, detail="managed corpus not found")
    return {"id": corpus_id, "item_key": item_key,
            "attachments": list_attachments(corpus_id, item_key)}


@router.get("/{corpus_id}/items/{item_key:path}/attachments")
def _item_attachments(corpus_id: str, item_key: str) -> dict:
    """One item's files (a page id, or a folder path relative to the corpus
    root — '' is the root, reachable via ``/attachments?item_key=``)."""
    return _corpus_attachments(corpus_id, item_key=item_key)


@router.delete("/{corpus_id}")
def _remove_corpus(corpus_id: str, delete_files: bool = Query(False)) -> dict:
    from okuro.corpus import remove_corpus

    try:
        return remove_corpus(corpus_id, delete_files=delete_files)
    except ValueError as exc:
        # Two distinct causes, two distinct codes: an unknown id is 404, but a
        # refused delete_files on a folder the user owns is a 409 — the corpus
        # exists and the caller asked for something deliberately not allowed.
        msg = str(exc)
        raise HTTPException(status_code=409 if "refusing to delete" in msg else 404, detail=msg)
