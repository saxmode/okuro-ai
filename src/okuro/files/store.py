# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The file-ingestion pipeline — bytes → blob (kept forever) → units →
#   evidence artifact + vectors. ingest_bytes is the ONE entry every surface
#   (MCP tool, HTTP upload, CLI) calls; a zip or a folder becomes a container
#   row whose members go through the same entry. Re-extract and re-embed
#   rebuild the derived layers from the stored original.
# index: def ingest_bytes | def ingest_file | def ingest_folder | def reextract |
#        def reembed | def backfill_missing_vectors | def stale_failed | def reread_failed |
#        def daemon_reread_failed | def search_files | def search_units |
#        def search_file_set | def search_in_file | _snippet |
#        def list_files | def list_units | def read_units | def get_file | _file_source | _corpus_links |
#        def rename_file | def list_claims |
#        def extract_claims | def list_versions | def link_version | _version_target |
#        _version_candidate | _version_info | _ingest_archive |
#        _units_for | _embed_units | _captioned | def estimate_captions
# AGENT_HEADER_END -->
"""Upload a file; keep the knowledge; keep the file.

Three layers, each rebuildable from the one below:

    vec_file_units      vectors          ← reembed()        (embedder changed)
    file_units          text units       ← reextract()      (extractor changed)
    artifacts[evidence] full text        ← reextract()
    blobs/<sha256>      THE ORIGINAL     ← never rewritten, never deleted

Dedup is on (sha256, project) and is enforced by a UNIQUE index: two uploads
of the same bytes into one project converge on one row even when they race.
``force`` re-reads the original and replaces the derived layers in place
(same file id), superseding the old evidence artifact — and when the re-read
FAILS, the old units, vectors and artifact are kept: a failed extractor must
never delete knowledge that was already there.

Containers: a .zip (or a folder on this machine) becomes a row of kind
``archive`` / ``folder`` with no units; every member is ingested through
``ingest_bytes`` with ``parent_id`` pointing at it.

Versions: ``supersedes=<file id>`` stores new bytes as a NEW row in the same
lineage (``lineage_id`` = the first version's id, ``supersedes_id`` = the row
it replaces). The old row keeps its original, units, vectors and artifact; it
only drops out of default listing and search. "Current" = no row has
``supersedes_id`` pointing at it (see :data:`_CURRENT`). A plain upload whose
filename matches a current row with different bytes carries
``version_candidate`` — never linked automatically; the owner decides.

Images: a picture's one unit is its caption (okuro.vision). Every top-level
ingest binds ONE caption budget (:func:`_captioned`) that its members share,
reports the estimate made before any caption call, and stops new calls at the
cap; ``caption_images=False`` skips captioning. :func:`estimate_captions` is
the dry run — counts and provider, nothing stored, nothing called.

Embedding is best-effort, like notes: a unit with no vector is "not yet
searchable" and :func:`backfill_missing_vectors` (a daemon task) repairs it.
The row, the units and the artifact never wait on the embed service.
"""

from __future__ import annotations

import functools
import hashlib
import io
import json
import logging
import sqlite3
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from okuro.db import get_db
from okuro.files.extract import (
    CONTAINER_KINDS,
    Extraction,
    ExtractError,
    ReadDeferred,
    Unit,
    document_title,
    extract,
    kind_for,
    reader_for,
    reader_stamp,
)
from okuro.sense.retrieval import exhaustive_pool, scoped_vec_search, vec_write

log = logging.getLogger(__name__)

VEC_TABLE = "vec_file_units"
#: SQL predicate on alias ``f``: the row has not been replaced by a newer version.
_CURRENT = "NOT EXISTS (SELECT 1 FROM files nv WHERE nv.supersedes_id = f.id)"
_EMBED_BATCH = 32
#: Source label on the evidence artifact; the blob key makes the original findable.
_SOURCE_REF = "blob:sha256:{sha} · {name}"
#: A zip inside a zip is expanded this many levels deep, then stored unread.
MAX_ARCHIVE_DEPTH = 2
#: Most members one container ingests; the rest are listed as skipped.
MAX_CONTAINER_MEMBERS = 500
#: Members (and folder files) larger than this are skipped, not read.
MAX_MEMBER_BYTES = 2 * 1024 ** 3


# --- units -----------------------------------------------------------------

def _units_for(ex: Extraction) -> list[Unit]:
    """Extractor units, split so no unit exceeds one embed window.

    Pages, slides and speech windows mostly fit already; a 20-page PDF page
    of dense text or a whole .docx does not. Re-uses the notes chunker so
    files and notes land in the same shape (same window, same overlap).
    """
    from okuro.notes.storage import _chunk as chunk_text  # one chunker, two surfaces

    out: list[Unit] = []
    for u in ex.units:
        pieces = chunk_text(u.text)
        if len(pieces) <= 1:
            if pieces:
                out.append(Unit(u.locator, pieces[0]))
            continue
        for i, p in enumerate(pieces, start=1):
            loc = f"{u.locator} · part {i}" if u.locator else f"part {i}"
            out.append(Unit(loc, p))
    return out


# --- embedding (best-effort) ----------------------------------------------

def _embed_units(db, unit_ids: list[str], texts: list[str], project: Optional[str],
                 *, replace: bool = False) -> int:
    """Embed in batches and write vectors. Returns how many were written.

    A unit deleted while its batch was embedding (a force re-ingest landed in
    between) is skipped: a vector with no unit is an orphan the search would
    still return. ``replace`` deletes the unit's old vector in the same
    transaction as the new insert, so a failed embed leaves the OLD vector in
    place instead of a hole.
    """
    if not unit_ids:
        return 0
    try:
        from okuro.embed.client import embed, to_bytes
    except Exception as exc:  # noqa: BLE001
        log.warning("file units not embedded (client unavailable): %s", exc)
        return 0
    from okuro.jobs import progress

    progress.claim("units", len(unit_ids))     # a job unit counts them; inline: no-op
    written = 0
    for i in range(0, len(unit_ids), _EMBED_BATCH):
        ids = unit_ids[i:i + _EMBED_BATCH]
        try:
            vecs = embed(texts[i:i + _EMBED_BATCH])
        except Exception as exc:  # noqa: BLE001
            log.warning("file unit embed batch failed: %s", exc)
            progress.advance("units", len(ids))
            continue
        with db.write():
            for uid, vec in zip(ids, vecs):
                still_there = db.fetchone("SELECT 1 AS ok FROM file_units WHERE id = ?", (uid,))
                if not still_there:
                    continue
                try:
                    if replace:
                        db.execute(f"DELETE FROM {VEC_TABLE} WHERE id = ?", (uid,))
                    vec_write(db, VEC_TABLE, uid, to_bytes(vec), partition=("project", project))
                    written += 1
                except Exception as exc:  # noqa: BLE001 — vec table may not exist yet
                    log.warning("file unit vector write refused: %s", exc)
                    break
        progress.advance("units", len(ids))
    return written


def _drop_vectors(db, unit_ids: list[str]) -> None:
    if not unit_ids:
        return
    try:
        qs = ",".join("?" * len(unit_ids))
        db.execute(f"DELETE FROM {VEC_TABLE} WHERE id IN ({qs})", tuple(unit_ids))
    except Exception:  # noqa: BLE001 — table absent on a fresh DB
        pass


def _embed_grouped(db, rows: list[dict], *, replace: bool = False) -> int:
    """Embed unit rows ``{id, text, project}`` grouped by project (the partition)."""
    by_project: dict[Optional[str], list[dict]] = {}
    for r in rows:
        by_project.setdefault(r["project"], []).append(r)
    written = 0
    for project, group in by_project.items():
        written += _embed_units(db, [r["id"] for r in group], [r["text"] for r in group],
                                project, replace=replace)
    return written


# --- ingest ----------------------------------------------------------------

def _title_for(title: Optional[str], filename: str) -> str:
    """A human title, at least 3 characters (artifacts.title CHECK): the given
    one, else the filename stem, else the whole filename."""
    t = (title or "").strip()
    if len(t) < 3:
        t = Path(filename).stem.replace("_", " ").replace("-", " ").strip()
    if len(t) < 3:
        t = filename.strip()
    if len(t) < 3:
        t = f"file {t}"
    return t[:200]


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _adopt_into_container(db, file_id: str, parent_id: Optional[str]) -> None:
    """A file that was ingested on its own and now arrives inside a zip or
    folder joins that container. One row has one parent: a file already inside
    another container stays there (the new container still lists it among its
    ``children`` on the ingest result, flagged ``existed``)."""
    if not parent_id:
        return
    with db.write():
        db.execute("UPDATE files SET parent_id = ? WHERE id = ? AND parent_id IS NULL",
                   (parent_id, file_id))


def _find_dup(db, sha: str, project: Optional[str]) -> Optional[dict]:
    return db.fetchone(
        "SELECT id, artifact_id FROM files WHERE sha256 = ? "
        "AND COALESCE(project, '') = COALESCE(?, '')",
        (sha, project),
    )


# --- images: one caption budget per top-level ingest -------------------------

def _shas_in_bytes(data: bytes, *, filename: str, mime: Optional[str] = None,
                   **_ignored: Any) -> list[str]:
    """sha256 of every image these bytes will caption: the file itself, or the
    image members of a zip (nested zips are not opened — an estimate, not a read)."""
    k = kind_for(filename, mime)
    if k == "image":
        return [hashlib.sha256(data).hexdigest()]
    if k != "archive":
        return []
    out: list[str] = []
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            for info in zf.infolist()[:MAX_CONTAINER_MEMBERS]:
                if (not info.is_dir() and not _skip_member(info.filename)
                        and kind_for(info.filename) == "image"
                        and info.file_size <= MAX_MEMBER_BYTES):
                    out.append(hashlib.sha256(zf.read(info)).hexdigest())
    except zipfile.BadZipFile:
        return []
    return out


def _folder_paths(root: Path, recursive: bool) -> list[Path]:
    paths = sorted(p for p in (root.rglob("*") if recursive else root.glob("*")) if p.is_file())
    return [p for p in paths if not _skip_member(str(p.relative_to(root)))]


def _shas_in_folder(path: str | Path, *, recursive: bool = True, **_ignored: Any) -> list[str]:
    root = Path(path).expanduser().resolve()
    if not root.is_dir():
        return []
    out: list[str] = []
    for p in _folder_paths(root, recursive)[:MAX_CONTAINER_MEMBERS]:
        if kind_for(p.name) != "image":
            continue
        try:
            if p.stat().st_size <= MAX_MEMBER_BYTES:
                out.append(hashlib.sha256(p.read_bytes()).hexdigest())
        except OSError:
            continue
    return out


def _captioned(shas_for):
    """Give an ingest entry a ``caption_images`` flag and ONE caption budget.

    The outermost call binds a :class:`okuro.vision.CaptionRun` (members of a
    zip or folder re-enter through ``ingest_bytes`` and share it), records the
    estimate BEFORE any caption call, and returns ``captions`` on the row:
    the estimate plus what the run did (captioned / cached / failed /
    captions_deferred) — only when the ingest holds images at all.
    """
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args: Any, caption_images: Optional[bool] = None,
                    **kw: Any) -> dict[str, Any]:
            from okuro.vision import caption_run, current_run

            owner = current_run() is None
            # None = auto (local engine yes, cloud no) · True = explicit opt-in
            # (cloud allowed) · False = off.
            with caption_run(enabled=caption_images is not False,
                             explicit=caption_images is True,
                             project=kw.get("project")) as run:
                if owner:
                    try:
                        shas = shas_for(*args, **kw)
                    except Exception as exc:  # noqa: BLE001 — an estimate never blocks an ingest
                        log.debug("caption estimate skipped: %s", exc)
                        shas = []
                    if shas:
                        run.set_estimate(shas)
                row = fn(*args, **kw)
            if owner and (run.images or run.estimate):
                row["captions"] = run.summary()
            return row
        return wrapper
    return deco


def estimate_captions(path: str | Path, *, recursive: bool = True,
                      caption_images: Optional[bool] = None) -> dict[str, Any]:
    """Dry run of an ingest's captioning: how many images, how many are cached,
    how many would call a vision model, and who (local GPU or cloud).
    ``cloud_allowed`` reflects ``caption_images`` as the real ingest would get
    it. Reads the files to hash them; stores nothing and calls no model."""
    from okuro.vision import estimate

    p = Path(path).expanduser()
    if p.is_dir():
        shas = _shas_in_folder(p, recursive=recursive)
    elif p.is_file():
        shas = _shas_in_bytes(p.read_bytes(), filename=p.name)
    else:
        raise FileNotFoundError(f"no such file or folder: {p}")
    return estimate(shas, explicit=caption_images is True)


@_captioned(_shas_in_bytes)
def ingest_bytes(
    data: bytes,
    *,
    filename: str,
    mime: Optional[str] = None,
    project: Optional[str] = None,
    title: Optional[str] = None,
    claims: bool = False,
    force: bool = False,
    created_by: str = "files.ingest",
    parent_id: Optional[str] = None,
    supersedes: Optional[str] = None,
    _depth: int = 0,
) -> dict[str, Any]:
    """Store ``data`` as a file and turn it into knowledge.

    ``supersedes`` makes the bytes a new VERSION of that (current, non-container)
    file: a new row in its lineage, same project, title defaulting to the old
    title; the old evidence artifact is superseded by the new one. The same
    bytes as the old version return the old row (``existed``). Wrong project,
    a replaced row or a container raise ValueError. A new version that cannot
    be READ (status failed / empty) is stored as a row of its own and does NOT
    replace anything: the old version stays current and searchable, and the
    result carries ``kept_current`` (the old id) and ``version_error``.

    ``claims`` runs the LLM claim extractor into the knowledge graph (slow on
    a long transcript — opt in). A .zip becomes a container row and every
    member is ingested through this same function (``children`` on the
    result). Returns the file row plus ``existed``, ``units``, ``vectors``
    and ``claims_added``.

    ``caption_images`` (keyword, added by :func:`_captioned`): None (default)
    captions on this computer's vision engine only; True also allows the cloud
    route when there is no local engine; False captions nothing. The row then
    carries ``captions``.
    """
    if not data:
        raise ValueError("the file is empty")
    if not filename:
        raise ValueError("filename is required — the reader is picked from it")
    kind = kind_for(filename, mime)
    if kind is None:
        raise ExtractError(f"no reader for '{filename}'")
    if supersedes and kind in CONTAINER_KINDS:
        raise ValueError("a zip or folder cannot be a new version — version the files inside it")
    if kind == "archive":
        return _ingest_archive(data, filename=filename, project=project, title=title,
                               claims=claims, force=force, created_by=created_by,
                               parent_id=parent_id, depth=_depth)

    from okuro.db.blobs import put_bytes

    db = get_db()
    prior: Optional[dict] = None
    if supersedes:
        prior = _version_target(db, supersedes, project)
        project = prior["project"]
        same = _find_dup(db, hashlib.sha256(data).hexdigest(), project)
        if same and same["id"] == prior["id"]:
            row = get_file(prior["id"], db=db)
            row["existed"] = True
            return row
        if same:
            other = get_file(same["id"], db=db)
            raise ValueError(f"these bytes are already stored as '{other['title']}' "
                             f"({other['id']}) in this project")
        force = False  # a version is always a new row
        title = title or prior["title"]
        parent_id = parent_id or prior["parent_id"]

    sha, blob_path, _existed = put_bytes(data)
    dup = _find_dup(db, sha, project)
    if dup and not force:
        _adopt_into_container(db, dup["id"], parent_id)
        row = get_file(dup["id"], db=db)
        row["existed"] = True
        return row

    stamp = _stamp(filename, mime)   # WHICH reader reads it — written on every outcome
    status, error, ex = "ok", None, None
    try:
        ex = extract(blob_path, filename=filename, mime=mime)
        if not ex.units:
            status = "empty"
    except ExtractError as exc:
        status, error = "failed", str(exc)
        if isinstance(exc, ReadDeferred) and stamp:
            # this read's budget ran out — not the reader's verdict; a marker no
            # real stamp equals, so the next read with budget takes it up
            stamp = stamp.split("@", 1)[0] + "@deferred"
    except Exception as exc:  # noqa: BLE001 — a broken file must land as a row, not a crash
        status, error = "failed", f"{type(exc).__name__}: {exc}"
        log.warning("extract failed for %s: %s", filename, exc)
    # The caller's title, else the one the file carries (metadata, first
    # heading), else the filename — never a path the caller composed.
    title = _title_for(title or (document_title(ex, filename=filename) if ex is not None else None), filename)

    artifact_id: Optional[str] = None
    claims_added = 0
    claim_rows: list[dict] = []
    units: list[Unit] = []
    if ex is not None and ex.units:
        units = _units_for(ex)
        from okuro.resonance.ingest import ingest_document

        try:
            r = ingest_document(
                ex.text, title=title,
                source_ref=_SOURCE_REF.format(sha=sha, name=filename),
                project=project, extract_claims=claims, provider=None,
            )
            artifact_id = r["artifact_id"]
            claims_added = int(r.get("claims_added") or 0)
            claim_rows = list(r.get("claims") or [])
        except ValueError as exc:  # ArtifactRefused: the evidence row was refused
            status, error, units = "failed", f"evidence artifact refused: {exc}", []

    # A re-read that produced nothing keeps what the previous read produced:
    # a failed extractor must never delete knowledge that was already there.
    keep_old = bool(dup) and status != "ok"
    # Same rule for a new version: an unreadable one is kept as its own row
    # (the original is never lost) but must not push the readable one out of
    # search. It is not linked; once a re-extract reads it, link_version can.
    unread_version: Optional[dict] = None
    if prior is not None and status != "ok":
        unread_version, prior = prior, None
    file_id = dup["id"] if dup else str(uuid.uuid4())
    now = _now()
    unit_rows = [] if keep_old else \
        [(str(uuid.uuid4()), file_id, i, u.locator, u.text) for i, u in enumerate(units)]
    meta_json = json.dumps(ex.meta if ex else {}, default=str)
    extractor = ex.extractor if ex else None
    extractor_version = ex.extractor_version if ex else None

    raced: Optional[dict] = None
    with db.write():
        if dup:
            if keep_old:
                db.execute(
                    "UPDATE files SET status = ?, error = ?, extracted_at = ?, reader_stamp = ? "
                    "WHERE id = ?",
                    (status, error, now, stamp, file_id),
                )
            else:
                old = [r["id"] for r in db.fetchall(
                    "SELECT id FROM file_units WHERE file_id = ?", (file_id,))]
                _drop_vectors(db, old)
                db.execute("DELETE FROM file_units WHERE file_id = ?", (file_id,))
                db.execute(
                    "UPDATE files SET filename = ?, mime = ?, byte_size = ?, kind = ?, title = ?, "
                    "artifact_id = COALESCE(?, artifact_id), extractor = ?, extractor_version = ?, "
                    "extract_meta = ?, status = ?, error = ?, extracted_at = ?, reader_stamp = ?, "
                    "parent_id = COALESCE(?, parent_id) WHERE id = ?",
                    (filename, mime, len(data), kind, title, artifact_id, extractor,
                     extractor_version, meta_json, status, error, now, stamp, parent_id, file_id),
                )
        else:
            lineage = (prior.get("lineage_id") or prior["id"]) if prior else file_id
            try:
                db.execute(
                    "INSERT INTO files (id, sha256, filename, mime, byte_size, kind, project, "
                    "parent_id, title, artifact_id, extractor, extractor_version, extract_meta, "
                    "status, error, extracted_at, supersedes_id, lineage_id, reader_stamp, "
                    "pending_supersedes) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (file_id, sha, filename, mime, len(data), kind, project, parent_id, title,
                     artifact_id, extractor, extractor_version, meta_json, status, error, now,
                     prior["id"] if prior else None, lineage, stamp,
                     # the version it was meant to replace: a re-read that reads
                     # it links it there instead of leaving a 2nd current file
                     unread_version["id"] if unread_version else None),
                )
            except sqlite3.IntegrityError:
                # Lost a race: either a concurrent upload of the same bytes
                # (the sha UNIQUE index kept one row — hand back the winner's)
                # or a concurrent new version of the same file (the
                # supersedes UNIQUE index keeps the lineage a straight line).
                raced = _find_dup(db, sha, project)
                unit_rows = []
                if raced is None:
                    raced = {"_version_race": True}
        if unit_rows:
            # db.executemany takes the writer lock itself; inside write() use the raw connection.
            db.conn.executemany(
                "INSERT INTO file_units (id, file_id, unit_idx, locator, text) VALUES (?,?,?,?,?)",
                unit_rows,
            )

    if raced is not None and raced.get("_version_race"):
        raise ValueError(f"'{prior['title']}' was just replaced by another version — reload and retry")
    if raced is not None:
        if artifact_id and raced.get("artifact_id") and raced["artifact_id"] != artifact_id:
            from okuro.sense.artifacts import artifact_supersede
            artifact_supersede(artifact_id, raced["artifact_id"])
        row = get_file(raced["id"], db=db)
        row["existed"] = True
        return row

    # Supersede AFTER the row points at the new artifact: a crash in between
    # leaves two live artifacts, never a row pointing at a superseded one.
    if not keep_old and dup and dup.get("artifact_id") and artifact_id \
            and dup["artifact_id"] != artifact_id:
        from okuro.sense.artifacts import artifact_supersede
        artifact_supersede(dup["artifact_id"], artifact_id)
    # A new version: the old evidence artifact points forward to the new one.
    # Its KG triples are NOT touched — dropping v1-only claims is the owner's call.
    if prior is not None and prior.get("artifact_id") and artifact_id:
        from okuro.sense.artifacts import artifact_supersede
        artifact_supersede(prior["artifact_id"], artifact_id)

    _record_claims(db, file_id, claim_rows)
    vectors = _embed_units(db, [r[0] for r in unit_rows], [r[4] for r in unit_rows], project)
    row = get_file(file_id, db=db)
    row.update({"existed": False, "claims_added": claims_added,
                "units": row["unit_count"] if keep_old else len(unit_rows),
                "vectors": vectors})
    if unread_version is not None:
        row["kept_current"] = unread_version["id"]
        row["version_error"] = _UNREAD_VERSION
    elif prior is None and not dup:
        cand = _version_candidate(db, row)
        if cand:
            row["version_candidate"] = cand
    return row


# --- versions --------------------------------------------------------------

_UNREAD_VERSION = "this version could not be read — the current version is kept"

def _version_target(db, file_id: str, project: Optional[str]) -> dict:
    """The row a new version will replace — or ValueError/KeyError saying
    why it cannot be: unknown, a container, another project, already replaced."""
    row = db.fetchone("SELECT * FROM files WHERE id = ?", (file_id,))
    if not row:
        raise KeyError(f"unknown file {file_id}")
    row = dict(row)
    if row["kind"] in CONTAINER_KINDS:
        raise ValueError("a zip or folder cannot get a new version — version the files inside it")
    if project and (row["project"] or None) != project:
        raise ValueError(f"'{row['title']}' belongs to project '{row['project'] or '(none)'}', "
                         f"not '{project}'")
    nxt = db.fetchone("SELECT id FROM files WHERE supersedes_id = ?", (file_id,))
    if nxt:
        raise ValueError(f"'{row['title']}' was already replaced by a newer version "
                         f"({nxt['id']}) — add the new version to that one")
    return row


def _version_candidate(db, row: dict) -> Optional[dict]:
    """A file in the same project whose filename — in ANY of its versions —
    equals this one's (any case), with different bytes: probably an older
    version of what was just uploaded. Answers with that lineage's CURRENT
    version, since only the current one can be replaced. Only a hint for the
    UI — nothing is linked. An upload that could not be read is never offered:
    link_version would refuse it."""
    if row["kind"] in CONTAINER_KINDS or row.get("status") != "ok":
        return None
    hit = db.fetchone(
        "SELECT COALESCE(f.lineage_id, f.id) AS lin FROM files f "
        "WHERE lower(f.filename) = lower(?) AND f.sha256 != ? AND f.id != ? "
        "AND COALESCE(f.project, '') = COALESCE(?, '') AND f.kind NOT IN ('archive', 'folder') "
        "AND f.status = 'ok' ORDER BY f.created_at DESC, f.rowid DESC LIMIT 1",
        (row["filename"], row["sha256"], row["id"], row["project"]))
    if not hit:
        return None
    cur = db.fetchone(
        f"SELECT f.id FROM files f WHERE COALESCE(f.lineage_id, f.id) = ? AND {_CURRENT} LIMIT 1",
        (hit["lin"],))
    if not cur or cur["id"] == row["id"]:
        return None
    other = get_file(cur["id"], db=db)
    return {"id": other["id"], "title": other["title"], "version": other["version"]}


def _record_claims(db, file_id: str, claims: list[dict]) -> None:
    """Remember which claims THIS file's extraction produced. The KG stores a
    repeated (subject, predicate, object) once, citing the first artifact, so
    the triples alone cannot say what a later version claims."""
    rows = [(file_id, str(c["subject"]), str(c.get("predicate") or "relates to"), str(c["object"]))
            for c in claims if c.get("subject") and c.get("object")]
    if not rows:
        return
    with db.write():
        db.conn.executemany(
            "INSERT OR IGNORE INTO file_claims (file_id, subject, predicate, object) VALUES (?,?,?,?)",
            rows)


def _version_info(db, rows: list[dict]) -> None:
    """Add ``version`` (1-based), ``version_count``, ``superseded_by`` and
    ``is_current`` to rows, from one lookup over their lineages."""
    lineages = sorted({r.get("lineage_id") or r["id"] for r in rows})
    if not lineages:
        return
    prev: dict[str, Optional[str]] = {}
    nxt: dict[str, str] = {}
    size: dict[str, int] = {}
    for i in range(0, len(lineages), 500):
        part = lineages[i:i + 500]
        marks = ",".join("?" * len(part))
        for m in db.fetchall(
                f"SELECT id, supersedes_id, COALESCE(lineage_id, id) AS lin FROM files "
                f"WHERE COALESCE(lineage_id, id) IN ({marks})", tuple(part)):
            prev[m["id"]] = m["supersedes_id"]
            if m["supersedes_id"]:
                nxt[m["supersedes_id"]] = m["id"]
            size[m["lin"]] = size.get(m["lin"], 0) + 1
    for r in rows:
        n, cur, seen = 1, r["id"], set()
        while prev.get(cur) and cur not in seen:
            seen.add(cur)
            cur = prev[cur]
            n += 1
        r["lineage_id"] = r.get("lineage_id") or r["id"]
        r["version"] = n
        r["version_count"] = size.get(r["lineage_id"], 1)
        r["superseded_by"] = nxt.get(r["id"])
        r["is_current"] = r["superseded_by"] is None


def link_version(file_id: str, supersedes: str) -> dict[str, Any]:
    """Make an ALREADY uploaded file the new version of ``supersedes`` — the
    "replace it?" answer to a ``version_candidate``. Nothing is re-read: the
    row joins the old one's lineage, takes its title (the evidence artifact
    follows) and the old artifact is superseded by this one. The file must
    stand alone (not a version of anything, not replaced by anything)."""
    db = get_db()
    row = db.fetchone("SELECT * FROM files WHERE id = ?", (file_id,))
    if not row:
        raise KeyError(f"unknown file {file_id}")
    row = dict(row)
    if row["kind"] in CONTAINER_KINDS:
        raise ValueError("a zip or folder cannot be a new version — version the files inside it")
    if file_id == supersedes:
        raise ValueError("a file cannot be a new version of itself")
    if row["status"] != "ok":
        raise ValueError(_UNREAD_VERSION)
    prior = _version_target(db, supersedes, row["project"] or None)
    if (prior["project"] or None) != (row["project"] or None):
        raise ValueError(f"'{prior['title']}' belongs to project '{prior['project'] or '(none)'}', "
                         f"not '{row['project'] or '(none)'}'")
    if row["supersedes_id"] or db.fetchone("SELECT 1 AS x FROM files WHERE supersedes_id = ?", (file_id,)):
        raise ValueError(f"'{row['title']}' already has versions — only a file on its own can be linked")
    try:
        with db.write():
            db.conn.execute(
                "UPDATE files SET supersedes_id = ?, lineage_id = ? WHERE id = ?",
                (prior["id"], prior.get("lineage_id") or prior["id"], file_id))
    except sqlite3.IntegrityError:
        raise ValueError(f"'{prior['title']}' was just replaced by another version — reload and retry")
    if row["title"] != prior["title"]:
        rename_file(file_id, prior["title"])
    if prior.get("artifact_id") and row.get("artifact_id"):
        from okuro.sense.artifacts import artifact_supersede
        artifact_supersede(prior["artifact_id"], row["artifact_id"])
    return get_file(file_id, db=db)


def list_versions(file_id: str) -> list[dict]:
    """Every version in ``file_id``'s lineage, oldest → newest, each with
    ``unit_count``, ``claim_count`` and the version fields of :func:`get_file`."""
    db = get_db()
    row = db.fetchone("SELECT id, COALESCE(lineage_id, id) AS lin FROM files WHERE id = ?", (file_id,))
    if not row:
        raise KeyError(f"unknown file {file_id}")
    rows = _annotate(db, [_row(r) for r in db.fetchall(
        _LIST_SQL + " AND COALESCE(f.lineage_id, f.id) = ?", (row["lin"],))])
    return sorted(rows, key=lambda r: r["version"])


def ingest_file(path: str | Path, **kw: Any) -> dict[str, Any]:
    """Ingest a file — or a folder — on this machine. ``kw`` as
    :func:`ingest_bytes` minus data/filename (plus ``recursive`` for folders)."""
    p = Path(path).expanduser()
    if p.is_dir():
        if kw.get("supersedes"):
            raise ValueError("a zip or folder cannot be a new version — version the files inside it")
        return ingest_folder(p, **kw)
    if not p.is_file():
        raise FileNotFoundError(f"no such file: {p}")
    kw.pop("recursive", None)
    kw.setdefault("filename", p.name)
    return ingest_bytes(p.read_bytes(), **kw)


# --- containers: zip and folder --------------------------------------------

_SKIP_PARTS = {"__MACOSX", ".git", "node_modules", "__pycache__", ".venv", "venv"}


def _skip_member(rel: str) -> bool:
    parts = Path(rel).parts
    return any(p in _SKIP_PARTS or p.startswith(".") for p in parts)


def _container_row(db, *, kind: str, sha: str, filename: str, byte_size: int,
                   project: Optional[str], title: str, parent_id: Optional[str],
                   meta: dict, force: bool) -> tuple[dict, bool]:
    """Insert (or, on the same sha+project, reuse) the container row.
    Returns ``(row, existed)``."""
    dup = _find_dup(db, sha, project)
    if dup and not force:
        return get_file(dup["id"], db=db), True
    file_id = dup["id"] if dup else str(uuid.uuid4())
    now = _now()
    with db.write():
        if dup:
            db.execute(
                "UPDATE files SET filename = ?, byte_size = ?, title = ?, extract_meta = ?, "
                "status = 'ok', error = NULL, extracted_at = ? WHERE id = ?",
                (filename, byte_size, title, json.dumps(meta, default=str), now, file_id),
            )
        else:
            try:
                db.execute(
                    "INSERT INTO files (id, sha256, filename, mime, byte_size, kind, project, "
                    "parent_id, title, extract_meta, status, extracted_at, lineage_id) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,'ok',?,?)",
                    (file_id, sha, filename, "application/zip" if kind == "archive" else None,
                     byte_size, kind, project, parent_id, title,
                     json.dumps(meta, default=str), now, file_id),
                )
            except sqlite3.IntegrityError:
                raced = _find_dup(db, sha, project)
                return get_file(raced["id"], db=db), True
    return get_file(file_id, db=db), False


def _finish_container(db, row: dict, children: list[dict], skipped: list[dict],
                      existed: bool) -> dict:
    meta = dict(row.get("extract_meta") or {})
    meta.update({
        "members": len(children) + len(skipped),
        "ingested": sum(1 for c in children if c.get("status") == "ok"),
        "failed": sum(1 for c in children if c.get("status") != "ok"),
        "skipped": skipped[:50],
    })
    with db.write():
        db.execute("UPDATE files SET extract_meta = ? WHERE id = ?",
                   (json.dumps(meta, default=str), row["id"]))
    row = get_file(row["id"], db=db)
    row.update({"existed": existed, "children": children, "skipped": skipped,
                "units": 0, "vectors": 0,
                "claims_added": sum(int(c.get("claims_added") or 0) for c in children)})
    return row


def _ingest_members(members, *, project, claims, force, created_by, parent_id, depth,
                    total: Optional[int] = None):
    """``members`` yields ``(relative_name, bytes_loader)``; returns (children, skipped).
    A member that RAISED is skipped with ``error: True`` (a failure, not a
    filter); ``total`` is the member count a job unit reports progress against."""
    from okuro.jobs import progress

    progress.claim("members", total)
    children: list[dict] = []
    skipped: list[dict] = []
    for done, (rel, size, load) in enumerate(members):
        progress.at("members", done)
        if len(children) >= MAX_CONTAINER_MEMBERS:
            skipped.append({"name": rel, "why": f"over {MAX_CONTAINER_MEMBERS} members"})
            continue
        if _skip_member(rel):
            skipped.append({"name": rel, "why": "hidden or tool folder"})
            continue
        if size is not None and size > MAX_MEMBER_BYTES:
            skipped.append({"name": rel, "why": "larger than 2 GB"})
            continue
        k = kind_for(rel)
        if k is None:
            skipped.append({"name": rel, "why": "no reader"})
            continue
        if k == "archive" and depth + 1 >= MAX_ARCHIVE_DEPTH:
            skipped.append({"name": rel, "why": f"nested deeper than {MAX_ARCHIVE_DEPTH}"})
            continue
        try:
            data = load()
            if not data:
                skipped.append({"name": rel, "why": "empty"})
                continue
            child = ingest_bytes(data, filename=Path(rel).name, project=project,
                                 title=None, claims=claims, force=force,
                                 created_by=created_by, parent_id=parent_id,
                                 _depth=depth + 1)
            child["member"] = rel
            children.append(child)
        except Exception as exc:  # noqa: BLE001 — one bad member must not stop the batch
            log.warning("container member %s failed: %s", rel, exc)
            skipped.append({"name": rel, "why": f"{type(exc).__name__}: {str(exc)[:160]}",
                            "error": True})
    progress.at("members", len(children) + len(skipped))
    return children, skipped


def _ingest_archive(data: bytes, *, filename: str, project: Optional[str], title: Optional[str],
                    claims: bool, force: bool, created_by: str, parent_id: Optional[str],
                    depth: int) -> dict[str, Any]:
    """A .zip: the archive itself is kept as the original; each member becomes
    a child row through :func:`ingest_bytes`."""
    from okuro.db.blobs import put_bytes

    sha, _path, _existed = put_bytes(data)
    db = get_db()
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ExtractError(f"'{filename}' is not a zip file")
    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        row, existed = _container_row(
            db, kind="archive", sha=sha, filename=filename, byte_size=len(data),
            project=project, title=_title_for(title, filename), parent_id=parent_id,
            meta={"members": len(infos)}, force=force)
        if existed and not force:
            row["existed"] = True
            row["children"] = list_children(row["id"])
            return row
        members = ((i.filename, i.file_size, (lambda i=i: zf.read(i))) for i in infos)
        children, skipped = _ingest_members(
            members, project=project, claims=claims, force=force, created_by=created_by,
            parent_id=row["id"], depth=depth, total=len(infos))
    return _finish_container(db, row, children, skipped, existed)


@_captioned(_shas_in_folder)
def ingest_folder(path: str | Path, *, project: Optional[str] = None, title: Optional[str] = None,
                  claims: bool = False, force: bool = False, recursive: bool = True,
                  created_by: str = "files.ingest", **_ignored: Any) -> dict[str, Any]:
    """A folder on this machine: a container row (kind ``folder``) plus one
    child per readable file. The folder has no bytes of its own, so its sha256
    is over its member list (path + each member's hash) — the same folder
    content ingested twice into one project is one container."""
    root = Path(path).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"no such folder: {root}")
    paths = _folder_paths(root, recursive)
    h = hashlib.sha256(f"folder:{root}\n".encode())
    total = 0
    for p in paths[:MAX_CONTAINER_MEMBERS]:
        try:
            st = p.stat()
        except OSError:
            continue
        total += st.st_size
        h.update(f"{p.relative_to(root)}\t{st.st_size}\t{int(st.st_mtime)}\n".encode())
    db = get_db()
    row, existed = _container_row(
        db, kind="folder", sha=h.hexdigest(), filename=root.name or str(root), byte_size=total,
        project=project, title=_title_for(title, root.name or str(root)), parent_id=None,
        meta={"path": str(root), "members": len(paths), "recursive": recursive}, force=force)
    if existed and not force:
        row["existed"] = True
        row["children"] = list_children(row["id"])
        return row
    members = ((str(p.relative_to(root)), p.stat().st_size, (lambda p=p: p.read_bytes()))
               for p in paths)
    children, skipped = _ingest_members(
        members, project=project, claims=claims, force=force, created_by=created_by,
        parent_id=row["id"], depth=0, total=len(paths))
    return _finish_container(db, row, children, skipped, existed)


# --- rebuild the derived layers --------------------------------------------

def reextract(file_id: str, *, claims: bool = False,
              caption_images: Optional[bool] = None) -> dict[str, Any]:
    """Re-read the stored original with today's extractors; replace units,
    vectors and evidence artifact in place. A container re-reads its members."""
    db = get_db()
    row = db.fetchone("SELECT * FROM files WHERE id = ?", (file_id,))
    if not row:
        raise KeyError(f"unknown file {file_id}")
    if row["kind"] == "folder":
        meta = json.loads(row["extract_meta"] or "{}")
        return ingest_folder(meta.get("path", ""), project=row["project"], title=row["title"],
                             claims=claims, force=True, recursive=bool(meta.get("recursive", True)),
                             caption_images=caption_images)
    from okuro.db.blobs import get_bytes

    data = get_bytes(row["sha256"])
    if data is None:
        raise RuntimeError(f"original blob {row['sha256']} is missing from the blob store")
    out = ingest_bytes(data, filename=row["filename"], mime=row["mime"], project=row["project"],
                       title=row["title"], claims=claims, force=True, parent_id=row["parent_id"],
                       caption_images=caption_images)
    if out.get("status") == "ok" and row.get("pending_supersedes"):
        out.update(_finish_pending_version(db, file_id, row["pending_supersedes"]))
    return out


def _finish_pending_version(db, file_id: str, target: str) -> dict[str, Any]:
    """An unreadable new version now reads: it becomes the version it was meant
    to be (link_version), instead of a second current file next to its
    predecessor. A predecessor replaced in the meantime is not overruled — the
    file stays on its own and says why."""
    t = db.fetchone(f"SELECT f.id FROM files f WHERE f.id = ? AND {_CURRENT}", (target,))
    if t is None:
        return {"version_note": f"meant to replace {target}, which has since been replaced "
                                f"or removed — not linked; link_version decides"}
    try:
        linked = link_version(file_id, supersedes=target)
    except (ValueError, KeyError) as exc:
        return {"version_note": f"meant to replace {target}; link refused: {exc}"}
    with db.write():
        db.execute("UPDATE files SET pending_supersedes = NULL WHERE id = ?", (file_id,))
    return {"linked_version": target, "supersedes_id": linked.get("supersedes_id", target)}


#: Written when the stamp itself cannot be computed. The same value on both
#: sides of the comparison, so an unknown reader never re-reads in a loop —
#: NULL stays reserved for rows read before migration 209.
UNKNOWN_STAMP = "unknown"


def _stamp(filename: str, mime: Optional[str]) -> Optional[str]:
    """None only for containers / unreadable types (no reader at all)."""
    try:
        return reader_stamp(filename, mime)
    except Exception as exc:  # noqa: BLE001 — a stamp never fails an ingest
        log.warning("reader stamp for %s unavailable: %s", filename, exc)
        return UNKNOWN_STAMP


# --- re-read failures whose reader changed --------------------------------------

#: Kinds whose read is a transcription (slow): only re-read when asked.
_MEDIA_KINDS = ("audio", "video")
DEFAULT_REREAD_CAP = 20


def stale_failed(project: Optional[str] = None, *, media: bool = False,
                 limit: Optional[int] = None) -> list[dict[str, Any]]:
    """Failed (and empty) files whose reader has changed since their read —
    the ones a re-read could now get right. Oldest read first. Kind filter
    BEFORE the limit, so slow kinds left out never hold the queue.

    Left out: a failed new version whose intended predecessor was replaced in
    the meantime (re-reading it would only create a second current file)."""
    db = get_db()
    sql = ("SELECT f.id, f.filename, f.mime, f.kind, f.project, f.reader_stamp, "
           "f.pending_supersedes, f.extracted_at FROM files f "
           "WHERE f.status IN ('failed', 'empty') AND f.kind NOT IN ('archive', 'folder')")
    params: list[Any] = []
    if not media:
        sql += " AND f.kind NOT IN ('audio', 'video')"
    if project is not None:
        sql += " AND f.project = ?"
        params.append(project)
    sql += (f" AND (f.pending_supersedes IS NULL OR EXISTS (SELECT 1 FROM files t "
            f"WHERE t.id = f.pending_supersedes AND NOT EXISTS (SELECT 1 FROM files nv "
            f"WHERE nv.supersedes_id = t.id)))"
            " ORDER BY COALESCE(f.extracted_at, '')")
    out = []
    today: dict[Optional[str], str] = {}     # one stamp per reader, not per row
    for r in db.fetchall(sql, tuple(params)):
        r = dict(r)
        reader = reader_for(r["filename"], r["mime"])
        if reader not in today:
            today[reader] = _stamp(r["filename"], r["mime"]) or ""
        if (r["reader_stamp"] or "") != today[reader]:
            out.append(r)
            if limit is not None and len(out) >= limit:
                break
    return out


def reread_failed(project: Optional[str] = None, *, limit: Optional[int] = None,
                  media: bool = False) -> dict[str, Any]:
    """Read each :func:`stale_failed` file once more from its stored original.

    Every outcome moves the file's stamp to today's reader — a read that fails
    again (ingest_bytes writes it), and a read that cannot even start (missing
    blob: written here) — so a file is re-read once per reader change, never
    on every run."""
    rows = stale_failed(project, media=media, limit=limit)
    out: dict[str, Any] = {"reread": 0, "ok": 0, "failed": 0, "empty": 0, "by_kind": {},
                           "files": [], "version_candidates": []}
    db = get_db()
    for r in rows:
        out["reread"] += 1
        out["by_kind"][r["kind"]] = out["by_kind"].get(r["kind"], 0) + 1
        cand = None
        try:
            res = reextract(r["id"])
            ok = res.get("status") == "ok"
            empty = res.get("status") == "empty"
            err = None if ok else (res.get("error") or ("read, but no text in it" if empty else None))
            if ok and r["reader_stamp"] is None and not r["pending_supersedes"] \
                    and not res.get("linked_version"):
                # NULL stamp = read before migration 209 (nothing else writes
                # NULL): if it was an unreadable new version, nothing says of
                # what. Say it — callers carry it to the owner — instead of
                # leaving a silent second current file.
                cand = _version_candidate(db, get_file(r["id"], db=db))
                if cand:
                    log.warning("re-read %s (%s) reads now and looks like a version of %s — "
                                "link_version decides", r["filename"], r["id"], cand)
        except Exception as exc:  # noqa: BLE001 — one file never stops the run
            ok, empty, err = False, False, f"{type(exc).__name__}: {str(exc)[:200]}"
            with db.write():
                db.execute("UPDATE files SET reader_stamp = ?, error = ?, extracted_at = ? "
                           "WHERE id = ?", (_stamp(r["filename"], r["mime"]), err, _now(), r["id"]))
        out["ok" if ok else "empty" if empty else "failed"] += 1
        out["files"].append({"id": r["id"], "filename": r["filename"], "ok": ok, "error": err,
                             **({"version_candidate": cand} if cand else {})})
        if cand:
            out["version_candidates"].append(
                {"file": r["id"], "filename": r["filename"], "candidate": cand.get("id"),
                 "note": "reads now and looks like a new version — link_version decides"})
    return out


def reread_cap() -> int:
    """Per-run cap on re-reads (``conventions.files.reread_cap``)."""
    try:
        from okuro.yu.conventions import get_convention

        return max(0, int(get_convention("files.reread_cap", DEFAULT_REREAD_CAP)))
    except Exception:  # noqa: BLE001 — a broken config never lifts the cap
        return DEFAULT_REREAD_CAP


def daemon_reread_failed() -> dict:
    """Daemon task: re-read failed files whose reader changed, all projects,
    capped, audio/video left to an explicit sync (slow).

    A file that is still unreadable is the FILE's state (its row says why),
    not a failed run — so it never turns the task red; the counts go in
    ``measured``."""
    from okuro.system.job_status import noop

    res = reread_failed(limit=reread_cap(), media=False)
    if not res["reread"]:
        return noop("no failed file has a newer reader")
    left = len(stale_failed(media=False))
    return {"measured": {"reread": res["reread"], "ok": res["ok"], "still_failed": res["failed"],
                         "still_empty": res["empty"], "by_kind": res["by_kind"],
                         "version_candidates": res["version_candidates"]},
            "deferred": left}


def reembed(file_id: Optional[str] = None) -> dict[str, int]:
    """Rewrite the vectors of one file (or every file) from file_units.

    Each unit's old vector is replaced in the same transaction as its new one,
    so an embed service that is down leaves the index as it was — never empty.
    For a DIMENSION change ``okuro.embed.repair.ensure_vec_dims`` already
    rebuilds the table; this is for a same-dimension model swap.
    """
    db = get_db()
    if file_id:
        rows = db.fetchall(
            "SELECT u.id, u.text, f.project FROM file_units u JOIN files f ON f.id = u.file_id "
            "WHERE u.file_id = ? ORDER BY u.unit_idx", (file_id,))
    else:
        rows = db.fetchall(
            "SELECT u.id, u.text, f.project FROM file_units u JOIN files f ON f.id = u.file_id "
            "ORDER BY f.created_at, u.unit_idx")
    from okuro.jobs import progress

    progress.claim("units", len(rows))   # one count across every project's batches
    written = _embed_grouped(db, rows, replace=True)
    return {"units": len(rows), "vectors": written}


def backfill_missing_vectors(limit: int = 500) -> int:
    """Embed file units that have no vector yet. Daemon task; safe to repeat.

    Reports through ``okuro.system.job_status`` like the notes backfill: all
    failed → skipped, some failed → partial, nothing missing → noop.
    """
    from okuro.system.job_status import JobSkipped, finish

    db = get_db()
    try:
        rows = db.fetchall(
            f"SELECT u.id, u.text, f.project FROM file_units u "
            f"JOIN files f ON f.id = u.file_id "
            f"LEFT JOIN {VEC_TABLE} v ON v.id = u.id WHERE v.id IS NULL LIMIT ?",
            (limit,),
        )
    except Exception as exc:  # noqa: BLE001 — vec table absent on a fresh DB
        raise JobSkipped(f"could not look for missing file vectors: {exc}") from exc
    if not rows:
        return 0
    written = _embed_grouped(db, rows)
    finish(written, len(rows) - written, "file unit embeds",
           why="embed service down or vector write refused (see journal)")
    return written


# --- read ------------------------------------------------------------------

def _row(row: dict, db=None) -> dict[str, Any]:
    out = dict(row)
    try:
        out["extract_meta"] = json.loads(out.get("extract_meta") or "{}")
    except (TypeError, ValueError):
        out["extract_meta"] = {}
    return out


def _vector_counts(db, file_ids: list[str]) -> dict[str, int]:
    """file id → how many of its units have a vector. {} when the vec table
    is not there yet (fresh DB before ensure_vec_dims ran)."""
    if not file_ids:
        return {}
    marks = ",".join("?" * len(file_ids))
    try:
        rows = db.fetchall(
            f"SELECT u.file_id AS fid, COUNT(*) AS n FROM file_units u "
            f"JOIN {VEC_TABLE} v ON v.id = u.id WHERE u.file_id IN ({marks}) GROUP BY u.file_id",
            tuple(file_ids))
    except Exception as exc:  # noqa: BLE001
        log.debug("vector count unavailable: %s", exc)
        return {}
    return {r["fid"]: int(r["n"]) for r in rows}


#: The claims ONE file stands for, as (fid, subject, predicate, object) rows:
#: live KG triples citing its evidence artifact, plus what its own extraction
#: said (file_claims) while the KG still holds that claim live. The second half
#: is what a v2 needs: kg_add stores a repeated (s, p, o) once, citing v1.
#: UNION de-duplicates. Two placeholders per file id list: ``{marks}``.
CLAIMS_SQL = (
    "SELECT f.id AS fid, t.subject, t.predicate, t.object FROM files f "
    "JOIN kg_triples t ON t.source_artifact_id = f.artifact_id AND t.invalidated_at IS NULL "
    "WHERE f.id IN ({marks}) "
    "UNION "
    "SELECT fc.file_id AS fid, fc.subject, fc.predicate, fc.object FROM file_claims fc "
    "WHERE fc.file_id IN ({marks}) AND EXISTS (SELECT 1 FROM kg_triples t "
    "WHERE t.subject = fc.subject AND t.predicate = fc.predicate AND t.object = fc.object "
    "AND t.invalidated_at IS NULL)"
)


def _claim_counts(db, file_ids: list[str]) -> dict[str, int]:
    """file id → distinct live claims it stands for (see :data:`CLAIMS_SQL`)."""
    if not file_ids:
        return {}
    out: dict[str, int] = {}
    for i in range(0, len(file_ids), 400):
        part = file_ids[i:i + 400]
        marks = ",".join("?" * len(part))
        for r in db.fetchall(
                f"SELECT fid, COUNT(*) AS n FROM ({CLAIMS_SQL.format(marks=marks)}) GROUP BY fid",
                tuple(part) * 2):
            out[r["fid"]] = int(r["n"])
    return out


def list_claims(file_id: str, limit: int = 100, offset: int = 0) -> dict[str, Any]:
    """The claims one file stands for, from the same two sources as
    :func:`_claim_counts` (so ``count`` equals the row's ``claim_count``):
    live KG triples citing its evidence artifact, plus claims its own
    extraction produced (file_claims) that the KG still holds live — a v2
    claim the KG files under v1's artifact.

    Each claim: ``{triple_id, subject, predicate, object, confidence,
    created_at, cites_file, source_artifact_id}``; ``cites_file`` False means
    the KG row cites another artifact (an earlier version). The unit a claim
    came from is NOT recorded anywhere (claims are extracted from the whole
    text), so there is no locator. Ordered by confidence, then subject.
    Returns ``{file_id, count, limit, offset, claims}``. Unknown file → KeyError.
    """
    db = get_db()
    row = db.fetchone("SELECT id, artifact_id FROM files WHERE id = ?", (file_id,))
    if not row:
        raise KeyError(f"unknown file {file_id}")
    limit = max(1, min(int(limit or 100), 500))
    offset = max(0, int(offset or 0))
    # One live triple per (s, p, o) normally (kg_add is idempotent); GROUP BY
    # keeps the answer distinct even when the KG holds a duplicate.
    base = (
        "FROM kg_triples t WHERE t.invalidated_at IS NULL AND ("
        "(? IS NOT NULL AND t.source_artifact_id = ?) OR EXISTS (SELECT 1 FROM file_claims fc "
        "WHERE fc.file_id = ? AND fc.subject = t.subject AND fc.predicate = t.predicate "
        "AND fc.object = t.object))")
    art = row["artifact_id"]
    params = (art, art, file_id)
    count = db.fetchone(
        f"SELECT COUNT(*) AS n FROM (SELECT 1 {base} GROUP BY t.subject, t.predicate, t.object)",
        params)["n"]
    rows = db.fetchall(
        f"SELECT MIN(t.id) AS triple_id, t.subject, t.predicate, t.object, "
        f"MAX(t.confidence) AS confidence, MIN(t.created_at) AS created_at, "
        f"MAX(CASE WHEN t.source_artifact_id = ? THEN 1 ELSE 0 END) AS cites_file, "
        f"MIN(t.source_artifact_id) AS source_artifact_id {base} "
        f"GROUP BY t.subject, t.predicate, t.object "
        f"ORDER BY confidence DESC, t.subject, t.predicate, t.object LIMIT ? OFFSET ?",
        (art, *params, limit, offset))
    claims = [{**dict(r), "cites_file": bool(r["cites_file"])} for r in rows]
    return {"file_id": file_id, "count": int(count), "limit": limit, "offset": offset,
            "claims": claims}


def _corpus_links(db, rows: list[dict]) -> dict[str, dict]:
    """file id → ``{corpus_id, item_key, title, url}`` for files a corpus
    attachment became (corpus_attachments, migration 204). Matched on the
    LINEAGE, so every version of a linked file shows the page it came from,
    not only the current one. {} before migration 204."""
    lineages = sorted({r.get("lineage_id") or r["id"] for r in rows})
    by_lin: dict[str, dict] = {}
    try:
        for i in range(0, len(lineages), 400):
            part = lineages[i:i + 400]
            marks = ",".join("?" * len(part))
            for m in db.fetchall(
                    f"SELECT ca.corpus_id, ca.item_key, ca.item_title, ca.item_url, ca.url, "
                    f"COALESCE(f.lineage_id, f.id) AS lin FROM corpus_attachments ca "
                    f"JOIN files f ON f.id = ca.file_id "
                    f"WHERE COALESCE(f.lineage_id, f.id) IN ({marks}) "
                    f"ORDER BY (ca.status = 'removed'), ca.updated_at DESC", tuple(part)):
                by_lin.setdefault(m["lin"], {
                    "corpus_id": m["corpus_id"], "item_key": m["item_key"],
                    "title": m["item_title"], "url": m["item_url"] or m["url"]})
    except Exception as exc:  # noqa: BLE001 — table absent before migration 204
        log.debug("corpus link lookup unavailable: %s", exc)
        return {}
    return {r["id"]: by_lin[r.get("lineage_id") or r["id"]]
            for r in rows if (r.get("lineage_id") or r["id"]) in by_lin}


def _annotate(db, rows: list[dict]) -> list[dict]:
    """Add ``vector_count``, ``claim_count`` and ``search_ready`` to rows that
    already carry ``unit_count``. A file is ready for search when every unit
    has a vector; a container is never searched itself. ``corpus`` names the
    corpus item the file came from (None when it was not an attachment)."""
    vecs = _vector_counts(db, [r["id"] for r in rows if r["kind"] not in CONTAINER_KINDS])
    claims = _claim_counts(db, [r["id"] for r in rows if r["kind"] not in CONTAINER_KINDS])
    for r in rows:
        r["vector_count"] = vecs.get(r["id"], 0)
        r["claim_count"] = claims.get(r["id"], 0)
        units = int(r.get("unit_count") or 0)
        r["search_ready"] = r["kind"] not in CONTAINER_KINDS and units > 0 and r["vector_count"] >= units
    _version_info(db, rows)
    links = _corpus_links(db, rows) if rows else {}
    for r in rows:
        r["corpus"] = links.get(r["id"])
    return rows


def get_file(file_id: str, *, db=None) -> dict[str, Any]:
    db = db or get_db()
    row = db.fetchone("SELECT * FROM files WHERE id = ?", (file_id,))
    if not row:
        raise KeyError(f"unknown file {file_id}")
    out = _row(row)
    out["unit_count"] = db.fetchone(
        "SELECT COUNT(*) AS n FROM file_units WHERE file_id = ?", (file_id,))["n"]
    if out["kind"] in CONTAINER_KINDS:
        out["child_count"] = db.fetchone(
            f"SELECT COUNT(*) AS n FROM files f WHERE f.parent_id = ? AND {_CURRENT}",
            (file_id,))["n"]
    out["file_source"] = _file_source(db, file_id)
    return _annotate(db, [out])[0]


def _file_source(db, file_id: str) -> Optional[dict]:
    """Where the file came from and under which licence (file_sources, written
    by okuro.library.discover) — None for an upload. {source, source_id, url,
    licence, doi, isbn, authors, year, fetched_at}."""
    try:
        r = db.fetchone(
            "SELECT source, source_id, url, licence, doi, isbn, authors, year, fetched_at "
            "FROM file_sources WHERE file_id = ?", (file_id,))
    except Exception:  # noqa: BLE001 — table absent before migration 202
        return None
    if not r:
        return None
    out = dict(r)
    try:
        out["authors"] = json.loads(out.get("authors") or "[]")
    except (TypeError, ValueError):
        out["authors"] = []
    return out


def rename_file(file_id: str, title: str) -> dict[str, Any]:
    """Give a file a new title. The evidence artifact follows, so search hits,
    the artifact page and the file row keep saying the same name."""
    title = (title or "").strip()
    if len(title) < 3:
        raise ValueError("title must be at least 3 characters")
    db = get_db()
    row = db.fetchone("SELECT id, artifact_id FROM files WHERE id = ?", (file_id,))
    if not row:
        raise KeyError(f"unknown file {file_id}")
    with db.write():
        db.conn.execute("UPDATE files SET title = ? WHERE id = ?", (title, file_id))
        if row["artifact_id"]:
            db.conn.execute("UPDATE artifacts SET title = ? WHERE id = ?", (title, row["artifact_id"]))
    return get_file(file_id)


def extract_claims(file_id: str) -> dict[str, Any]:
    """Run the LLM claim extractor over an ALREADY ingested file — the step the
    upload skips unless ``claims`` was set. Reads the units, not the original,
    so it costs one LLM call and no re-extraction. Safe to repeat: the KG is
    idempotent on (subject, predicate, object).

    Returns the file row plus ``claims_added`` and ``claims``.
    """
    from okuro.resonance.ingest import add_claims

    row = get_file(file_id)
    if row["kind"] in CONTAINER_KINDS:
        raise ValueError("a container has no text of its own — extract claims on its files")
    if not row.get("artifact_id"):
        raise ValueError("nothing was read from this file, so there is nothing to extract claims from")
    units = list_units(file_id)
    text = "\n\n".join(f"## {u['locator']}\n\n{u['text']}" if u["locator"] else u["text"]
                        for u in units).strip()
    if not text:
        raise ValueError("this file has no units to extract claims from")
    r = add_claims(text, artifact_id=row["artifact_id"], project=row["project"])
    _record_claims(get_db(), file_id, r.get("claims") or [])
    out = get_file(file_id)
    out.update({"claims_added": r["claims_added"], "claims": r["claims"]})
    return out


_LIST_SQL = ("SELECT f.*, (SELECT COUNT(*) FROM file_units u WHERE u.file_id = f.id) AS unit_count, "
             "(SELECT COUNT(*) FROM files c WHERE c.parent_id = f.id AND NOT EXISTS "
             "(SELECT 1 FROM files cn WHERE cn.supersedes_id = c.id)) AS child_count "
             "FROM files f WHERE 1=1")


def list_files(project: Optional[str] = None, limit: int = 50, kind: Optional[str] = None,
               parent_id: Optional[str] = None, include_versions: bool = False) -> list[dict]:
    """Newest first. Each row carries ``unit_count`` and ``child_count`` like
    :func:`get_file`; rows inside a container carry ``parent_id``. Pass
    ``parent_id`` to list one container's members. Replaced versions are left
    out unless ``include_versions``."""
    db = get_db()
    sql = _LIST_SQL
    params: list = []
    if not include_versions:
        sql += f" AND {_CURRENT}"
    if project:
        sql += " AND f.project = ?"
        params.append(project)
    if kind:
        sql += " AND f.kind = ?"
        params.append(kind)
    if parent_id:
        sql += " AND f.parent_id = ?"
        params.append(parent_id)
    # created_at has one-second resolution; rowid keeps a same-second batch in upload order.
    sql += " ORDER BY f.created_at DESC, f.rowid DESC LIMIT ?"
    params.append(int(limit))
    return _annotate(db, [_row(r) for r in db.fetchall(sql, tuple(params))])


def list_children(file_id: str, include_versions: bool = False) -> list[dict]:
    """A container's members in ingest order (current versions only unless
    ``include_versions``)."""
    db = get_db()
    cur = "" if include_versions else f" AND {_CURRENT}"
    return _annotate(db, [_row(r) for r in db.fetchall(
        _LIST_SQL + cur + " AND f.parent_id = ? ORDER BY f.rowid", (file_id,))])


def list_units(file_id: str) -> list[dict]:
    """The units of one file in reading order — what was actually ingested."""
    db = get_db()
    return [dict(r) for r in db.fetchall(
        "SELECT unit_idx, locator, text FROM file_units WHERE file_id = ? ORDER BY unit_idx",
        (file_id,),
    )]


#: Most units one read_units window returns; the default window when no limit is given.
MAX_UNIT_WINDOW = 500
DEFAULT_UNIT_WINDOW = 50


def read_units(file_id: str, start: int = 0, end: Optional[int] = None,
               limit: Optional[int] = None) -> dict[str, Any]:
    """A WINDOW of one file's units by index, so a reader (or an agent) loads
    a page range instead of the whole document.

    ``start`` is the first 0-based ``unit_idx`` returned (inclusive), ``end``
    the first one NOT returned (exclusive, like a slice). ``limit`` caps the
    window (default :data:`DEFAULT_UNIT_WINDOW`, at most
    :data:`MAX_UNIT_WINDOW`) whatever the range. Returns ``{file_id, total,
    start, end, next, units}`` — ``total`` is the file's unit count, ``end``
    the exclusive end actually served, ``next`` the ``start`` of the following
    window or None at the end. Each unit: ``{unit_idx, locator, text}``.
    Unknown file → KeyError.
    """
    db = get_db()
    if not db.fetchone("SELECT 1 AS ok FROM files WHERE id = ?", (file_id,)):
        raise KeyError(f"unknown file {file_id}")
    total = int(db.fetchone("SELECT COUNT(*) AS n FROM file_units WHERE file_id = ?",
                            (file_id,))["n"])
    start = max(0, int(start or 0))
    cap = DEFAULT_UNIT_WINDOW if limit is None else int(limit)
    cap = max(1, min(cap, MAX_UNIT_WINDOW))
    stop = start + cap if end is None else min(max(start, int(end)), start + cap)
    units = [dict(r) for r in db.fetchall(
        "SELECT unit_idx, locator, text FROM file_units WHERE file_id = ? "
        "AND unit_idx >= ? AND unit_idx < ? ORDER BY unit_idx",
        (file_id, start, stop))]
    served = min(stop, total) if total else start
    return {"file_id": file_id, "total": total, "start": start, "end": max(served, start),
            "next": served if served < total else None, "units": units}


def search_files(query: str, project: Optional[str] = None, limit: int = 8,
                 include_versions: bool = False,
                 file_ids: Optional[list[str]] = None) -> list[dict]:
    """Semantic search over file units, collapsed to the best unit per file.

    Each hit carries the file, the unit's locator (page / slide / timestamp)
    and the unit text, so the answer can be checked against the original.
    Falls back to a LIKE scan when the embed service is unavailable. Units of
    replaced versions are skipped unless ``include_versions``.

    ``file_ids`` restricts the search to that set of files (a role's shelf);
    an empty list matches nothing. See :func:`search_file_set`.
    """
    if file_ids is not None:
        return search_file_set(query, file_ids, limit=limit, per_file=1)
    cur = "" if include_versions else f" AND {_CURRENT}"
    db = get_db()
    query = (query or "").strip()
    if not query:
        return []
    try:
        from okuro.embed.client import embed_query, to_bytes
        qvec = to_bytes(embed_query(
            query,
            instruction="Given a question, retrieve the passage of a document, slide deck or recording that answers it."))
    except Exception:  # noqa: BLE001
        return _search_like(db, query, project, limit, cur)
    try:
        rows = scoped_vec_search(
            db, VEC_TABLE, qvec,
            limit=exhaustive_pool(db, VEC_TABLE, limit, scoped=True),
            partition=("project", project) if project else None,
        )
    except Exception:  # noqa: BLE001 — vec table absent
        rows = []
    if not rows:
        return _search_like(db, query, project, limit, cur)
    dist = {r["id"]: r["distance"] for r in rows}
    qs = ",".join("?" * len(dist))
    units = db.fetchall(
        f"SELECT u.id, u.file_id, u.unit_idx, u.locator, u.text, f.title, f.filename, f.kind, "
        f"f.project, f.artifact_id, f.parent_id FROM file_units u JOIN files f ON f.id = u.file_id "
        f"WHERE u.id IN ({qs}){cur}",
        tuple(dist.keys()),
    )
    best: dict[str, dict] = {}
    for u in units:
        if project and u["project"] != project:
            continue
        d = dist.get(u["id"], 9e9)
        cur = best.get(u["file_id"])
        if cur is None or d < cur["_d"]:
            best[u["file_id"]] = {**dict(u), "_d": d}
    out = []
    for hit in best.values():
        d = hit.pop("_d")
        hit["similarity"] = round(1.0 - d, 4)
        out.append(hit)
    out.sort(key=lambda h: h["similarity"], reverse=True)
    return out[:limit]


def search_units(query: str, project: Optional[str] = None, *, per_file: int = 4,
                 files: int = 8) -> list[dict]:
    """Semantic search over file units, keeping the top ``per_file`` units of
    each of the top ``files`` files — the shape a cross-source comparison
    needs, which :func:`search_files` collapses to one unit per file.

    Files are ranked by their best unit; within a file units are ordered by
    similarity. Each hit carries the same keys as a :func:`search_files` hit.
    Falls back to a LIKE scan (``similarity`` None) when the embed service is
    unavailable. Only CURRENT versions are searched, like :func:`search_files`.
    """
    db = get_db()
    query = (query or "").strip()
    per_file, files = max(1, int(per_file)), max(1, int(files))
    if not query:
        return []
    try:
        from okuro.embed.client import embed_query, to_bytes
        qvec = to_bytes(embed_query(
            query,
            instruction="Given a question, retrieve the passage of a document, slide deck or recording that answers it."))
    except Exception:  # noqa: BLE001
        return _search_units_like(db, query, project, per_file, files)
    try:
        rows = scoped_vec_search(
            db, VEC_TABLE, qvec,
            limit=exhaustive_pool(db, VEC_TABLE, per_file * files, scoped=True),
            partition=("project", project) if project else None,
        )
    except Exception:  # noqa: BLE001 — vec table absent
        rows = []
    if not rows:
        return _search_units_like(db, query, project, per_file, files)
    dist = {r["id"]: r["distance"] for r in rows}
    qs = ",".join("?" * len(dist))
    units = db.fetchall(
        f"SELECT u.id, u.file_id, u.unit_idx, u.locator, u.text, f.title, f.filename, f.kind, "
        f"f.project, f.artifact_id, f.parent_id FROM file_units u JOIN files f ON f.id = u.file_id "
        f"WHERE u.id IN ({qs}) AND {_CURRENT}",
        tuple(dist.keys()),
    )
    by_file: dict[str, list[dict]] = {}
    for u in units:
        if project and u["project"] != project:
            continue
        hit = dict(u)
        hit["similarity"] = round(1.0 - dist.get(u["id"], 9e9), 4)
        by_file.setdefault(u["file_id"], []).append(hit)
    ranked = sorted(by_file.values(), key=lambda hs: max(h["similarity"] for h in hs), reverse=True)
    out: list[dict] = []
    for hits in ranked[:files]:
        hits.sort(key=lambda h: h["similarity"], reverse=True)
        out.extend(hits[:per_file])
    return out


def _search_units_like(db, query: str, project: Optional[str], per_file: int,
                       files: int) -> list[dict]:
    sql = ("SELECT u.id, u.file_id, u.unit_idx, u.locator, u.text, f.title, f.filename, f.kind, "
           "f.project, f.artifact_id, f.parent_id FROM file_units u JOIN files f ON f.id = u.file_id "
           "WHERE u.text LIKE ? ESCAPE '\\' AND " + _CURRENT)
    params: list = [_like_phrase(query)]
    if project:
        sql += " AND f.project = ?"
        params.append(project)
    # No SQL LIMIT: the pattern is looser than the phrase, so rows are re-checked here.
    sql += " ORDER BY f.created_at DESC, f.rowid DESC, u.unit_idx"
    counts: dict[str, int] = {}
    out = []
    for r in db.fetchall(sql, tuple(params)):
        if not _has_phrase(r["text"], query):
            continue
        fid = r["file_id"]
        if fid not in counts and len(counts) >= files:
            continue
        if counts.get(fid, 0) >= per_file:
            continue
        counts[fid] = counts.get(fid, 0) + 1
        out.append({**dict(r), "similarity": None})
    return out


_UNIT_COLS = ("u.id, u.file_id, u.unit_idx, u.locator, u.text, f.title, f.filename, f.kind, "
              "f.project, f.artifact_id, f.parent_id")
#: Unit ids per IN (...) — far below SQLite's bound-parameter limit.
_ID_CHUNK = 500


def search_file_set(query: str, file_ids: list[str], *, limit: int = 6,
                    per_file: int = 3) -> list[dict]:
    """Semantic search over the units of a SET of files — exact, not pooled.

    The global KNN in :func:`search_files` returns the nearest units store-wide
    and filters afterwards; for a handful of files among thousands that pool
    can hold none of them (the false-empty defect okuro.sense.retrieval
    documents). A set is small and known, so this scores every unit of every
    file in it directly — ``vec_distance_cosine`` on each stored vector — and
    the answer is exact whatever the rest of the store holds.

    Returns up to ``limit`` units, at most ``per_file`` from any one file,
    best first. Each hit carries ``similarity`` (cosine; ``None`` on the LIKE
    fallback used when the embedder is down or no unit has a vector yet).
    """
    ids = sorted({f for f in (file_ids or []) if f})
    query = (query or "").strip()
    if not ids or not query or limit <= 0:
        return []
    db = get_db()
    marks = ",".join("?" * len(ids))
    units = db.fetchall(
        f"SELECT {_UNIT_COLS} FROM file_units u JOIN files f ON f.id = u.file_id "
        f"WHERE u.file_id IN ({marks})", tuple(ids))
    if not units:
        return []
    dist: dict[str, float] = {}
    try:
        from okuro.embed.client import embed_query, to_bytes
        qvec = to_bytes(embed_query(
            query,
            instruction="Given a question, retrieve the passage of a document, slide deck or recording that answers it."))
        unit_ids = [u["id"] for u in units]
        for i in range(0, len(unit_ids), _ID_CHUNK):
            chunk = unit_ids[i:i + _ID_CHUNK]
            qs = ",".join("?" * len(chunk))
            for r in db.fetchall(
                    f"SELECT id, vec_distance_cosine(embedding, ?) AS distance "
                    f"FROM {VEC_TABLE} WHERE id IN ({qs})", (qvec, *chunk)):
                dist[r["id"]] = float(r["distance"])
    except Exception as exc:  # noqa: BLE001 — embedder down or vec table absent
        log.debug("file-set search falls back to text scan: %s", exc)
        dist = {}
    if not dist:
        return _like_in_set(units, query, limit, per_file)
    scored = sorted((u for u in units if u["id"] in dist), key=lambda u: dist[u["id"]])
    out: list[dict] = []
    taken: dict[str, int] = {}
    for u in scored:
        if taken.get(u["file_id"], 0) >= per_file:
            continue
        taken[u["file_id"]] = taken.get(u["file_id"], 0) + 1
        out.append({**dict(u), "similarity": round(1.0 - dist[u["id"]], 4)})
        if len(out) >= limit:
            break
    return out


def _ws(text: str) -> str:
    """``text`` with every whitespace run collapsed to one space, lower-cased —
    the one form every phrase check compares in. Extracted PDF text wraps a
    phrase across a line ("bottom line \\nup front"); a raw substring check
    misses it."""
    return " ".join((text or "").split()).lower()


def _has_phrase(text: str, phrase: str) -> bool:
    """True when ``phrase`` occurs in ``text``, case- and whitespace-blind."""
    needle = _ws(phrase)
    return bool(needle) and needle in _ws(text)


def _like_phrase(query: str) -> str:
    """A LIKE pattern for ``query`` whose word gaps match any run of
    characters, so a phrase wrapped across a line break still qualifies. It is
    looser than the phrase: callers re-check each row with :func:`_has_phrase`."""
    words = [w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
             for w in (query or "").split()]
    return "%" + "%".join(words) + "%"


def _like_in_set(units: list, query: str, limit: int, per_file: int) -> list[dict]:
    """Case- and whitespace-blind phrase match over already-loaded units, in reading order."""
    out: list[dict] = []
    taken: dict[str, int] = {}
    for u in sorted(units, key=lambda u: (u["file_id"], u["unit_idx"])):
        if not _has_phrase(u["text"], query) or taken.get(u["file_id"], 0) >= per_file:
            continue
        taken[u["file_id"]] = taken.get(u["file_id"], 0) + 1
        out.append({**dict(u), "similarity": None})
        if len(out) >= limit:
            break
    return out


#: Characters of context a search_in_file snippet shows around the match.
SNIPPET_CHARS = 240


def _snippet(text: str, query: str, width: int = SNIPPET_CHARS) -> str:
    """A short window of ``text`` around the first occurrence of the query
    (or of its first word of 3+ letters that occurs), else its opening.
    Ellipses mark the cut ends; whitespace is collapsed."""
    flat = " ".join((text or "").split())
    if len(flat) <= width:
        return flat
    low = flat.lower()
    pos = low.find(_ws(query)) if _ws(query) else -1
    if pos < 0:
        for word in (query or "").lower().split():
            if len(word) >= 3 and (pos := low.find(word)) >= 0:
                break
    if pos < 0:
        return flat[:width].rstrip() + "…"
    begin = max(0, pos - width // 3)
    end = min(len(flat), begin + width)
    begin = max(0, end - width)
    return ("…" if begin else "") + flat[begin:end].strip() + ("…" if end < len(flat) else "")


def search_in_file(file_id: str, query: str, limit: int = 20) -> dict[str, Any]:
    """Semantic search WITHIN one file — the reader's find-in-file.

    Scores every unit of the file directly (:func:`search_file_set`, exact,
    any version — a replaced version is searchable when named by id), best
    first; falls back to a case-insensitive text match in reading order when
    the embedder is down or the file has no vectors yet (``similarity`` None,
    ``mode`` "text"). Returns ``{file_id, query, mode, hits}``; each hit:
    ``{unit_idx, locator, similarity, exact, snippet}`` — ``exact`` says the
    query text itself occurs in the unit, case- and whitespace-blind (a
    semantic hit may not contain it). Exact units lead, each group in its own
    order: a find-in-file for a phrase the file holds returns that unit even
    when a short caption page is nearer in embedding space.
    Unknown file → KeyError.
    """
    db = get_db()
    if not db.fetchone("SELECT 1 AS ok FROM files WHERE id = ?", (file_id,)):
        raise KeyError(f"unknown file {file_id}")
    limit = max(1, min(int(limit or 20), 100))
    # Every unit, ranked: the phrase check must see units the dense cut drops.
    ranked = search_file_set(query, [file_id], limit=_EVERY_UNIT, per_file=_EVERY_UNIT)
    mode = "semantic" if ranked and ranked[0].get("similarity") is not None else "text"
    flagged = sorted(((h, _has_phrase(h["text"], query)) for h in ranked),
                     key=lambda pair: not pair[1])[:limit]
    return {"file_id": file_id, "query": (query or "").strip(), "mode": mode,
            "hits": [{"unit_idx": h["unit_idx"], "locator": h["locator"],
                      "similarity": h["similarity"], "exact": exact,
                      "snippet": _snippet(h["text"], query)}
                     for h, exact in flagged]}


#: search_in_file ranks the whole file, then cuts — no file holds this many units.
_EVERY_UNIT = 1_000_000


def _search_like(db, query: str, project: Optional[str], limit: int, cur: str = "") -> list[dict]:
    sql = ("SELECT u.id, u.file_id, u.unit_idx, u.locator, u.text, f.title, f.filename, f.kind, "
           "f.project, f.artifact_id, f.parent_id FROM file_units u JOIN files f ON f.id = u.file_id "
           "WHERE u.text LIKE ? ESCAPE '\\'" + cur)
    params: list = [_like_phrase(query)]
    if project:
        sql += " AND f.project = ?"
        params.append(project)
    # created_at has one-second resolution; rowid keeps a same-second batch in upload order.
    # No SQL LIMIT: the pattern is looser than the phrase, so rows are re-checked here.
    sql += " ORDER BY f.created_at DESC, f.rowid DESC, u.unit_idx"
    out = []
    seen: set[str] = set()
    for r in db.fetchall(sql, tuple(params)):
        if r["file_id"] in seen or not _has_phrase(r["text"], query):
            continue
        seen.add(r["file_id"])
        out.append({**dict(r), "similarity": None})
        if len(out) >= int(limit):
            break
    return out


__all__ = ["ingest_bytes", "ingest_file", "ingest_folder", "reextract", "reembed",
           "backfill_missing_vectors", "search_files", "search_file_set", "search_in_file", "list_files", "list_children",
           "list_units", "read_units", "list_claims", "get_file", "list_versions", "link_version", "VEC_TABLE", "ExtractError"]
