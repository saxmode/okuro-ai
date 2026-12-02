# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Knowledge operations as durable jobs — file_ingest, file_claims,
#          file_rebuild, corpus_sync, library_discover, library_fetch. Each is
#          a Work (validate / run / label) the job unit runs through
#          okuro.jobs.work; run returns (exit code, result) with the outcome
#          convention ok|noop|skipped|partial|failed (exit 1 only for failed).
#          Also: the size threshold that sends an HTTP request to a job
#          (should_run_as_job, weigh_bytes, weigh_folder), start() (label +
#          the 202 body) and the one-sync-per-corpus guard (start_corpus_sync).
# index: thresholds ASYNC_* | weigh_bytes | weigh_folder | should_run_as_job |
#        clean_label | start | accepted | CorpusBusy | running_corpus_sync |
#        start_corpus_sync | ingest_outcome | Work | FILE_INGEST | FILE_CLAIMS |
#        FILE_REBUILD | CORPUS_SYNC | LIBRARY_DISCOVER | LIBRARY_FETCH
# AGENT_HEADER_END -->
"""Long knowledge steps off the request.

A file upload, a folder, a corpus sync or a discover run can outlive an HTTP
request or an MCP call (whisper on a recording, LibreOffice on a legacy deck,
a wiki space with attachments). Each becomes a job row plus a transient
systemd unit (okuro.jobs.runner), so it survives the API restarting and
reports how far it got (okuro.jobs.progress — the deep code claims and
advances the ambient sink).

Uploaded bytes are put in the blob store BEFORE the job starts; the job
names the blob (sha256), never a temp file that could vanish.
"""

from __future__ import annotations

import io
import threading
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

# ---- thresholds: when an HTTP request becomes a job ------------------------

#: a single upload above this many bytes runs as a job
ASYNC_BYTES = 25 * 1024 ** 2
#: a zip or folder with more members than this runs as a job
ASYNC_MEMBERS = 20
#: file kinds whose reader is slow per byte (whisper transcription)
ASYNC_KINDS = frozenset({"audio", "video"})
#: a discover run whose own estimate (an upper bound from each source's call
#: pattern and politeness spacing) is longer than this runs as a job. Chosen,
#: not measured: a typical project estimates ~70 s and keeps the answer-now
#: path the current Discover page reads; a wide multi-source run goes to a job.
ASYNC_SECONDS = 120
LABEL_MAX = 60


def weigh_bytes(data: bytes, filename: str, mime: Optional[str] = None) -> dict:
    """``{kind, bytes, members, member_kinds}`` of an upload — a zip's member
    list is read from its directory (no member is decompressed)."""
    from okuro.files.extract import kind_for

    kind = kind_for(filename, mime)
    out = {"kind": kind, "bytes": len(data), "members": None, "member_kinds": []}
    if kind == "archive":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                infos = [i for i in zf.infolist() if not i.is_dir()]
        except zipfile.BadZipFile:
            return out
        out["members"] = len(infos)
        out["bytes"] = max(len(data), sum(i.file_size for i in infos))
        out["member_kinds"] = sorted({k for k in (kind_for(i.filename) for i in infos) if k})
    return out


def weigh_folder(path: str | Path, recursive: bool = True) -> dict:
    """``{kind: folder, bytes, members, member_kinds}`` — stat only, nothing read."""
    from okuro.files.extract import kind_for
    from okuro.files.store import _folder_paths

    root = Path(path).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"no such folder: {root}")
    paths = _folder_paths(root, recursive)
    total = 0
    for p in paths:
        try:
            total += p.stat().st_size
        except OSError:
            continue
    return {"kind": "folder", "bytes": total, "members": len(paths),
            "member_kinds": sorted({k for k in (kind_for(p.name) for p in paths) if k})}


def should_run_as_job(requested: Optional[bool], weight: dict) -> tuple[bool, str]:
    """``(as_job, why)``. ``requested`` is the caller's ``async``: True / False
    decide; None applies the threshold to ``weight`` (weigh_bytes / weigh_folder)."""
    if requested is True:
        return True, "async=true"
    if requested is False:
        return False, "async=false"
    kinds = {weight.get("kind"), *(weight.get("member_kinds") or [])}
    slow = sorted(k for k in kinds if k in ASYNC_KINDS)
    if slow:
        return True, f"{'/'.join(slow)} is transcribed — that can take longer than a request"
    if int(weight.get("bytes") or 0) > ASYNC_BYTES:
        return True, f"larger than {ASYNC_BYTES // 1024 ** 2} MB"
    if (weight.get("members") or 0) > ASYNC_MEMBERS:
        return True, f"more than {ASYNC_MEMBERS} files"
    return False, "small enough to answer now"


# ---- start -----------------------------------------------------------------

def clean_label(value: Any) -> str:
    """One line, at most LABEL_MAX characters (the job.label convention)."""
    return " ".join(str(value or "").split())[:LABEL_MAX].strip()


def start(kind: str, args: dict, *, label: Optional[str] = None) -> dict:
    """Start a knowledge job; returns the 202 body (``accepted``)."""
    from okuro.jobs import runner

    args = {k: v for k, v in dict(args).items() if v is not None}
    args["label"] = clean_label(label or WORKS[kind].label(args)) or kind
    job_id = runner.start(kind, args)
    return accepted(runner.runner().store.get(job_id) or {"id": job_id, "kind": kind,
                                                          "args": args})


def accepted(job: dict, why: str = "") -> dict:
    """``{job_id, kind, label, status, reason, not_before, poll}`` — what a 202
    answers. ``status`` is the job's own state: a job started in the quiet
    window (03:30–06:30) is ``requeued`` until 06:30 and ``reason`` says so."""
    body = {"job_id": job.get("id"), "kind": job.get("kind"),
            "label": (job.get("args") or {}).get("label") or job.get("kind"),
            "status": job.get("state") or "queued", "reason": job.get("reason"),
            "not_before": job.get("not_before"), "poll": f"/api/jobs/{job.get('id')}"}
    if why:
        body["why"] = why
    return body


class CorpusBusy(RuntimeError):
    """A corpus_sync job for this corpus is already queued or running."""

    def __init__(self, corpus_id: str, job_id: str):
        super().__init__(f"corpus '{corpus_id}' is already syncing (job {job_id})")
        self.corpus_id, self.job_id = corpus_id, job_id


_SYNC_LOCK = threading.Lock()


def _corpus_ids(args: dict) -> list[str]:
    ids = list(args.get("corpus_ids") or [])
    if args.get("corpus_id"):
        ids.insert(0, args["corpus_id"])
    return [str(i) for i in ids]


def running_corpus_sync(corpus_id: str) -> Optional[str]:
    """Id of the unsettled corpus_sync job covering ``corpus_id`` (refreshed
    from its unit first — a row whose unit died is not "running"), or None."""
    from okuro.jobs import runner
    from okuro.jobs import store as S

    r = runner.runner()
    for job in r.store.list((*S.LIVE, *S.PENDING), limit=1000):
        if job.get("kind") != "corpus_sync" or corpus_id not in _corpus_ids(job.get("args") or {}):
            continue
        if (r.state(job["id"]) or {}).get("state") not in S.SETTLED:
            return job["id"]
    return None


def start_corpus_sync(corpus_ids: list[str], *, label: str, **opts: Any) -> dict:
    """One corpus_sync job for ``corpus_ids`` (synced one after the other in
    that unit). Raises CorpusBusy when any of them already has one."""
    with _SYNC_LOCK:
        for cid in corpus_ids:
            busy = running_corpus_sync(cid)
            if busy:
                raise CorpusBusy(cid, busy)
        args = {"corpus_id": corpus_ids[0]} if len(corpus_ids) == 1 else {"corpus_ids": corpus_ids}
        return start("corpus_sync", {**args, **opts}, label=label)


# ---- outcomes --------------------------------------------------------------

def _result(outcome: str, summary: str, **fields: Any) -> tuple[int, dict]:
    """``(exit code, result)`` — only ``failed`` exits non-zero: a partial
    ingest did real work and must not read as a failed unit."""
    return (1 if outcome == "failed" else 0), {"outcome": outcome, "summary": summary, **fields}


def _typed(cls: str, cause: str, reason: str) -> dict:
    """A failed outcome typed where it ends (okuro.jobs.failure)."""
    from okuro.jobs.failure import failed

    return failed(cls, cause, reason)


def _gone(what: str):
    """The job's input is not there any more: permanent."""
    from okuro.jobs.failure import PERMANENT, TypedFailure

    return TypedFailure(what, error_class=PERMANENT, error_cause="missing_input")


def _file_brief(row: dict) -> dict:
    keys = ("id", "title", "filename", "kind", "status", "error", "project", "artifact_id",
            "existed", "units", "vectors", "claims_added", "version_candidate", "kept_current",
            "version_error", "captions")
    return {k: row.get(k) for k in keys if k in row}


def ingest_outcome(row: dict) -> tuple[int, dict]:
    """The outcome of one ingest / reextract row. A container is ``partial``
    when some members failed (read failed or raised) and others were read,
    ``failed`` when none were, ``noop`` when it was already ingested."""
    from okuro.files.extract import CONTAINER_KINDS

    brief = _file_brief(row)
    name = row.get("title") or row.get("filename") or row.get("id")
    if row.get("kind") in CONTAINER_KINDS:
        if row.get("existed") and "skipped" not in row:
            return _result("noop", f"{name} was already ingested", file=brief)
        children = list(row.get("children") or [])
        skipped = list(row.get("skipped") or [])
        failed = ([{"name": c.get("member") or c.get("filename"), "why": c.get("error") or "unreadable"}
                   for c in children if c.get("status") == "failed"]
                  + [{"name": s.get("name"), "why": s.get("why")} for s in skipped if s.get("error")])
        done = sum(1 for c in children if c.get("status") != "failed")
        members = {"total": len(children) + len(skipped), "read": done, "failed": len(failed),
                   "skipped": sum(1 for s in skipped if not s.get("error"))}
        fields = {"file": brief, "members": members, "failed_members": failed[:20]}
        if failed and not done:
            return _result("failed", f"no file in {name} could be read", **fields,
                           error=f"all {len(failed)} files failed",
                           **_typed("permanent", "unreadable",
                                    f"no file in {name} could be read — "
                                    f"{failed[0].get('why') or 'unreadable'}"))
        if failed:
            return _result("partial", f"{done} of {done + len(failed)} files read from {name}",
                           **fields)
        if not done:
            return _result("noop", f"{name} holds no file okuro reads", **fields)
        return _result("ok", f"{done} files read from {name}", **fields)
    if row.get("existed"):
        return _result("noop", f"{name} was already ingested", file=brief)
    status = row.get("status")
    if status == "failed":
        why = row.get("version_error") or row.get("error") or "unreadable"
        return _result("failed", f"{name} could not be read", file=brief, error=why,
                       **_typed("permanent", "unreadable", f"{name} could not be read — {why}"))
    if status == "empty":
        return _result("skipped", f"{name} holds no text", file=brief)
    n = int(row.get("units") or 0)
    return _result("ok", f"{name}: {n} unit{'' if n == 1 else 's'}", file=brief)


# ---- the kinds -------------------------------------------------------------

@dataclass(frozen=True)
class Work:
    validate: Callable[[dict], None]
    run: Callable[..., tuple[int, dict]]
    label: Callable[[dict], str]


def _opt_bool(args: dict, key: str) -> None:
    if args.get(key) is not None and not isinstance(args[key], bool):
        raise ValueError(f"args.{key} must be true, false or omitted")


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _need_str(args: dict, key: str) -> None:
    if not isinstance(args.get(key), str) or not args[key].strip():
        raise ValueError(f"args.{key} is required")


# file_ingest ---------------------------------------------------------------

def _ingest_validate(args: dict) -> None:
    if bool(args.get("path")) == bool(args.get("blob")):
        raise ValueError("file_ingest needs exactly one of args.path or args.blob")
    if args.get("blob"):
        if not _is_sha256(args["blob"]):
            raise ValueError("args.blob must be a sha256 hex digest")
        _need_str(args, "filename")
    for key in ("claims", "force", "recursive", "caption_images"):
        _opt_bool(args, key)


def _ingest_run(args: dict, *, job_id: str = "") -> tuple[int, dict]:
    from okuro.files import store

    kw: dict[str, Any] = {"project": args.get("project"), "title": args.get("title"),
                          "claims": bool(args.get("claims")), "force": bool(args.get("force")),
                          "caption_images": args.get("caption_images"),
                          "created_by": args.get("created_by") or "jobs.file_ingest"}
    if args.get("supersedes"):
        kw["supersedes"] = args["supersedes"]
    if args.get("blob"):
        from okuro.db.blobs import get_bytes

        data = get_bytes(args["blob"])
        if data is None:
            raise _gone(f"blob {args['blob']} is not in the blob store")
        row = store.ingest_bytes(data, filename=args["filename"], mime=args.get("mime"), **kw)
    else:
        try:
            row = store.ingest_file(args["path"], recursive=bool(args.get("recursive", True)),
                                    **kw)
        except FileNotFoundError as exc:
            raise _gone(str(exc)) from exc
    return ingest_outcome(row)


def _ingest_label(args: dict) -> str:
    return f"ingest {args.get('filename') or Path(str(args.get('path') or '')).name or 'file'}"


# file_claims ---------------------------------------------------------------

def _claims_validate(args: dict) -> None:
    _need_str(args, "file_id")


def _claims_outcome(row: dict) -> tuple[int, dict]:
    claims = list(row.get("claims") or [])
    brief = _file_brief(row)
    name = row.get("title") or row.get("id")
    if not claims:
        # best-effort extractor: an empty list is "could not look" (no
        # provider, unparseable reply), never "the file asserts nothing"
        return _result("skipped", f"no claims came back for {name}", file=brief,
                       claims_added=0, error="the claim extractor returned nothing — LLM "
                       "unavailable or its reply unreadable")
    return _result("ok", f"{row.get('claims_added', 0)} claims from {name}", file=brief,
                   claims_added=row.get("claims_added", 0), claims=claims[:50])


def _claims_run(args: dict, *, job_id: str = "") -> tuple[int, dict]:
    from okuro.files import store
    from okuro.jobs import progress

    # one LLM call over the units (resonance reads the first 12k characters)
    progress.claim("steps", 1)
    row = store.extract_claims(args["file_id"])
    progress.advance("steps")
    return _claims_outcome(row)


def _claims_label(args: dict) -> str:
    return f"claims {args.get('file_id', '')[:8]}"


# file_rebuild --------------------------------------------------------------

REBUILD_MODES = ("reembed", "reextract", "claims")


def _rebuild_validate(args: dict) -> None:
    mode = args.get("mode") or "reembed"
    if mode not in REBUILD_MODES:
        raise ValueError(f"args.mode is one of {', '.join(REBUILD_MODES)}")
    if mode != "reembed":
        _need_str(args, "file_id")
    for key in ("claims", "caption_images"):
        _opt_bool(args, key)


def _rebuild_run(args: dict, *, job_id: str = "") -> tuple[int, dict]:
    from okuro.files import store

    mode = args.get("mode") or "reembed"
    if mode == "reextract":
        return ingest_outcome(store.reextract(args["file_id"], claims=bool(args.get("claims")),
                                              caption_images=args.get("caption_images")))
    if mode == "claims":
        return _claims_run(args, job_id=job_id)
    r = store.reembed(args.get("file_id"))
    units, vectors = int(r["units"]), int(r["vectors"])
    if not units:
        return _result("noop", "no units to embed", **r)
    if not vectors:
        return _result("skipped", f"0 of {units} units embedded", **r,
                       error="embed service down or vector write refused")
    if vectors < units:
        return _result("partial", f"{vectors} of {units} units embedded", **r)
    return _result("ok", f"{vectors} units embedded", **r)


def _rebuild_label(args: dict) -> str:
    return f"{args.get('mode') or 'reembed'} {str(args.get('file_id') or 'all files')[:8]}"


# corpus_sync ---------------------------------------------------------------

def _sync_validate(args: dict) -> None:
    ids = _corpus_ids(args)
    if not ids or not all(i.strip() for i in ids):
        raise ValueError("corpus_sync needs args.corpus_id or args.corpus_ids")
    for key in ("full", "caption_images", "ingest_attachments", "ingest_media"):
        _opt_bool(args, key)


def _sync_outcome(rec: dict) -> tuple[str, str]:
    change = rec.get("last_change") or {}
    att = change.get("attachments") or {}
    failed = int(change.get("failed") or 0) + int(att.get("failed") or 0)
    moved = sum(int(change.get(k) or 0) for k in ("added", "updated", "removed")) \
        + int(att.get("ingested") or 0) + int(att.get("versioned") or 0)
    name = rec.get("name") or rec.get("id")
    if failed:
        return "partial", f"{name}: {failed} items or attachments failed"
    if not moved:
        return "noop", f"{name}: nothing changed"
    return "ok", f"{name}: {change.get('added', 0)} added, {change.get('updated', 0)} updated, " \
                 f"{change.get('removed', 0)} removed"


def _sync_run(args: dict, *, job_id: str = "") -> tuple[int, dict]:
    from okuro.corpus import sync_corpus
    from okuro.jobs import progress

    ids = _corpus_ids(args)
    opts = {"full": bool(args.get("full")), "caption_images": args.get("caption_images"),
            "ingest_attachments": args.get("ingest_attachments"),
            "ingest_media": bool(args.get("ingest_media"))}
    if len(ids) == 1:
        try:
            rec = sync_corpus(ids[0], **opts)  # raises -> failed (the row says error)
        except Exception as exc:  # noqa: BLE001 — typed where it ends; the row keeps the error
            from okuro.jobs.failure import TRANSIENT, TypedFailure

            raise TypedFailure(f"sync of {ids[0]} failed: {exc}", error_class=TRANSIENT,
                               error_cause="sync_failed") from exc
        outcome, summary = _sync_outcome(rec)
        return _result(outcome, summary, corpus_id=rec["id"], status=rec.get("status"),
                       item_count=rec.get("item_count"), last_change=rec.get("last_change"))
    progress.claim("corpora", len(ids))
    corpora, failed = [], []
    for cid in ids:
        try:
            rec = sync_corpus(cid, **opts)
            outcome, summary = _sync_outcome(rec)
            corpora.append({"corpus_id": cid, "outcome": outcome, "summary": summary})
            if outcome == "partial":
                failed.append(cid)
        except Exception as exc:  # noqa: BLE001 — one corpus must not stop the rest
            corpora.append({"corpus_id": cid, "outcome": "failed", "error": str(exc)[:300]})
            failed.append(cid)
        progress.advance("corpora")
    errored = [c for c in corpora if c["outcome"] == "failed"]
    if len(errored) == len(ids):
        return _result("failed", f"all {len(ids)} corpora failed", corpora=corpora,
                       error=errored[0].get("error"),
                       **_typed("transient", "sync_failed",
                                f"all {len(ids)} corpora failed — {errored[0].get('error')}"))
    if failed:
        return _result("partial", f"{len(ids) - len(failed)} of {len(ids)} corpora synced cleanly",
                       corpora=corpora)
    if all(c["outcome"] == "noop" for c in corpora):
        return _result("noop", f"{len(ids)} corpora: nothing changed", corpora=corpora)
    return _result("ok", f"{len(ids)} corpora synced", corpora=corpora)


def _sync_label(args: dict) -> str:
    ids = _corpus_ids(args)
    return f"sync {ids[0].split('__', 1)[-1]}" if len(ids) == 1 else f"sync {len(ids)} corpora"


# library_discover ----------------------------------------------------------

def _discover_validate(args: dict) -> None:
    _need_str(args, "project")
    src = args.get("sources")
    if src is not None and not (isinstance(src, list) and all(isinstance(s, str) for s in src)):
        raise ValueError("args.sources must be a list of source names")
    ch = args.get("channels")
    if ch is not None and not (isinstance(ch, list) and all(isinstance(c, str) for c in ch)):
        raise ValueError("args.channels must be a list of channel names (work, interest)")
    _opt_bool(args, "refresh_intents")


def _discover_run(args: dict, *, job_id: str = "") -> tuple[int, dict]:
    from okuro.library.discover import discover

    r = discover(args["project"], sources=args.get("sources") or None,
                 limit_per_intent=int(args.get("limit_per_intent") or 10),
                 refresh_intents=bool(args.get("refresh_intents")),
                 channels=args.get("channels") or None)
    fields = {"project": r["project"], "new_count": r["new_count"],
              "candidates": len(r["candidates"]), "dropped": r["dropped"],
              "tier_counts": r.get("tier_counts"),
              "llm_calls": r["llm_calls"], "errors": r["errors"],
              "intents": len(r["intents"] or []), "intents_from": r.get("intents_from")}
    queried = set(r.get("sources_queried") or [])
    if r["errors"] and queried and set(r["errors"]) >= queried:
        return _result("skipped", "every source failed — nothing could be looked up", **fields,
                       error="; ".join(f"{k}: {v}" for k, v in r["errors"].items())[:500])
    if r["errors"]:
        return _result("partial", f"{r['new_count']} new candidates; "
                       f"{len(r['errors'])} sources failed", **fields)
    if not r["new_count"]:
        return _result("noop", "no new candidates", **fields)
    return _result("ok", f"{r['new_count']} new candidates", **fields)


def _discover_label(args: dict) -> str:
    return f"discover {args.get('project', '')}"


# library_fetch -------------------------------------------------------------

def _fetch_validate(args: dict) -> None:
    _need_str(args, "candidate_id")
    if args.get("blob"):
        if not _is_sha256(args["blob"]):
            raise ValueError("args.blob must be a sha256 hex digest")
    _opt_bool(args, "claims")


def _fetch_run(args: dict, *, job_id: str = "") -> tuple[int, dict]:
    """Download + ingest (fetch), or ingest the owner's attached bytes from
    the blob store (``blob`` set: attach) — with the candidate's provenance."""
    from okuro.jobs import progress
    from okuro.library.discover import attach_bytes, fetch_and_ingest
    from okuro.library.discover.connectors.base import RefusedDownload

    progress.claim("steps", 2)
    try:
        if args.get("blob"):
            from okuro.db.blobs import get_bytes

            data = get_bytes(args["blob"])
            if data is None:
                raise _gone(f"blob {args['blob']} is not in the blob store")
            progress.advance("steps")
            row = attach_bytes(args["candidate_id"], data, filename=args.get("filename"),
                               mime=args.get("mime"), project=args.get("project"),
                               claims=bool(args.get("claims")))
        else:
            row = fetch_and_ingest(args["candidate_id"], project=args.get("project"),
                                   claims=bool(args.get("claims")))
    except RefusedDownload as exc:
        # the source will not give this host the file: a retry meets the same
        # refusal — the owner attaches the file he downloaded instead
        return _result("failed", f"the source refused this host: {exc.reason}",
                       error=str(exc), attach_hint=getattr(exc, "attach_hint", None),
                       **_typed("permanent", "refused",
                                f"the source refused this host ({exc.reason}) — download it "
                                f"in a browser and attach it"))
    progress.advance("steps", 2)
    rc, result = ingest_outcome(row)
    cand = row.get("candidate") or {}
    result["candidate"] = {k: cand.get(k) for k in ("id", "title", "status", "file_id", "error")}
    return rc, result


def _fetch_label(args: dict) -> str:
    return f"{'attach' if args.get('blob') else 'fetch'} {args.get('candidate_id', '')[:8]}"


FILE_INGEST = Work(_ingest_validate, _ingest_run, _ingest_label)
FILE_CLAIMS = Work(_claims_validate, _claims_run, _claims_label)
FILE_REBUILD = Work(_rebuild_validate, _rebuild_run, _rebuild_label)
CORPUS_SYNC = Work(_sync_validate, _sync_run, _sync_label)
LIBRARY_DISCOVER = Work(_discover_validate, _discover_run, _discover_label)
LIBRARY_FETCH = Work(_fetch_validate, _fetch_run, _fetch_label)

WORKS: dict[str, Work] = {"file_ingest": FILE_INGEST, "file_claims": FILE_CLAIMS,
                          "file_rebuild": FILE_REBUILD, "corpus_sync": CORPUS_SYNC,
                          "library_discover": LIBRARY_DISCOVER, "library_fetch": LIBRARY_FETCH}

__all__ = ["ASYNC_BYTES", "ASYNC_KINDS", "ASYNC_MEMBERS", "ASYNC_SECONDS", "CORPUS_SYNC",
           "CorpusBusy", "FILE_CLAIMS", "FILE_INGEST", "FILE_REBUILD", "LIBRARY_DISCOVER",
           "LIBRARY_FETCH", "WORKS", "Work", "accepted", "clean_label", "ingest_outcome",
           "running_corpus_sync", "should_run_as_job", "start", "start_corpus_sync",
           "weigh_bytes", "weigh_folder"]
