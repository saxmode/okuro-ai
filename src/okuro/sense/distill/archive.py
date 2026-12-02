### SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Cold archive for distilled trace sessions — zstd JSONL, append-only, read back before anything is deleted.
# index: imports | ARCHIVE_ROOT | ArchiveResult | archive_root | archive_path_for | generation_path | archive_generations | serialize_events | write_archive | read_archive | read_session_archive | merge_with_archive | archive_session | archived_bodies | hydrate_rows | replace_redacted | ArchiveError
# AGENT_HEADER_END -->
"""Per-session cold archive for ``agent_events``.

Once the retention gate has run, this file is the only copy of the session's
events that exists anywhere: the DB was measured as a 3.9x superset of what
the provider still keeps on disk, and provider transcripts are themselves
retention-pruned at ~35 days. So the archive is not a backup of a live thing,
it is the thing.

Three properties follow from that, and each is enforced rather than intended:

**Readable, not merely written.** :func:`read_archive` is the same code path
the gate uses to verify an archive before deleting anything. A writer that is
never read is a writer nobody has tested.

**Append-only.** :func:`write_archive` refuses to overwrite an existing archive
whose content differs. Re-archiving the same session with the same events is
idempotent and returns the existing file; re-archiving it with *different*
events is a bug — either the session grew after distillation or the serializer
changed — and it raises rather than quietly replacing the only copy.

**Fails loudly when truncated.** :func:`read_archive` decompresses the whole
buffer in one call, which raises on a short frame. That decoder choice — not
the frame flags — is what makes truncation loud: measured, a streaming reader
on a half-written archive returns 0 bytes and no exception, with or without
content-size and checksum in the frame header. A silent short read is the worst
available outcome here, because the gate would then compare a truncated set
against a truncated set and conclude the archive was complete.

A checksum of our own output is a separate and weaker thing: it proves the
bytes we wrote reached the disk, and says nothing about whether the serializer
emitted every row. That is why the gate compares event-ID sets, not digests.

**Not self-contained, since blob externalization.** ``content_json`` is
serialized AS STORED. Base64 image and document bodies no longer live in that
column — ``db/blobs.py`` moved them to a content-addressed store and left a
``blob_ref`` behind — so an archived session contains POINTERS, NOT IMAGES.
Restoring one whole needs the archive *and* the blob store, which means the
blob store now carries this module's durability requirement: whatever copies
``archive_dir`` must also copy ``blobs.dir``, and the one-liner rsync above
became two. A ref whose blob is gone degrades rather than raising
(``blobs.resolve_content`` names the missing hash), so a lost blob store
costs images and not sessions.

Layout::

    <archive_dir>/<first-2-chars-of-session-id>/<session_id>.jsonl.zst

Sharded on the session id's first two characters because the corpus is ~10 000
sessions and a flat directory of that size is slow to list and unpleasant to
rsync. The shard layout is also why a second copy is a one-liner::

    rsync -a <archive_dir>/ <backup_dir>/

Structuring for that sync is in scope here; running it is not.

``archive_dir`` is resolved by :func:`archive_root`, in order: the
``OKURO_TRACE_ARCHIVE_DIR`` environment variable (tests only), then
``distill.archive_dir`` in ``~/.okuro/config.yaml``, then a directory under
``$OKURO_HOME``. Which volume the archive lives on is an operator decision —
cold storage differs per host, and a path baked into source is wrong on every
machine but one.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

import zstandard

# Tests point this at a tmp_path. Never set in production.
_ARCHIVE_ROOT_ENV = "OKURO_TRACE_ARCHIVE_DIR"

# config.yaml key holding the operator's cold-storage path. The whole
# agent_events corpus is ~4.3 GB uncompressed, so capacity is not usually the
# constraint — room for the second copy is.
_CONFIG_SECTION = "distill"
_CONFIG_KEY = "archive_dir"

# Used only when neither the env var nor config names a directory. Under
# $OKURO_HOME rather than a real cold volume, so a misconfigured host writes
# somewhere harmless and obvious instead of somewhere plausible and wrong.
_FALLBACK_DIRNAME = "trace-archive"

# $OKURO_HOME is on the root filesystem. Landing the cold archive there is
# never what anyone intended, and it is a mistake that hides: the writes
# succeed, the gate's round-trip verifies, tombstones record a real path, and
# the only copy of a deleted corpus quietly accumulates on the wrong disk until
# something fills up. So the fallback is readable but NOT writable — writing to
# it requires saying so out loud.
_ALLOW_FALLBACK_ENV = "OKURO_ALLOW_FALLBACK_ARCHIVE_DIR"

# Level 10 rather than the default 3: this is written once and kept forever,
# so compression time is irrelevant and ratio is not.
_ZSTD_LEVEL = 10

# The columns archived, in a fixed order. Explicit rather than SELECT *: a
# future migration adding a column must consciously decide whether it belongs
# in the only surviving copy, instead of silently changing the archive format.
EVENT_COLUMNS: tuple[str, ...] = (
    "uuid",
    "session_id",
    "parent_uuid",
    "ord",
    "type",
    "role",
    "timestamp",
    "model",
    "text",
    "content_json",
    "tool_name",
    "tokens_in",
    "tokens_out",
)

ARCHIVE_FORMAT_VERSION = 1


class ArchiveError(RuntimeError):
    """Raised when an archive cannot be written, read back, or trusted."""


@dataclass(frozen=True)
class ArchiveResult:
    """What :func:`write_archive` produced, and what the tombstone records."""

    path: Path
    sha256: str          # digest of the compressed file AS WRITTEN to disk
    event_count: int
    already_existed: bool
    # 1 = the original ``<session>.jsonl.zst``; N >= 2 = ``<session>.gN.jsonl.zst``
    # written by :func:`archive_session` when a session changed after an
    # earlier generation was written. :func:`write_archive` only ever writes 1.
    generation: int = 1


def archive_root() -> Path:
    """Resolve the archive root: env override, then config, then $OKURO_HOME.

    Resolved on every call rather than cached at import, matching
    ``db.engine.okuro_home()``: a cached path captured at import time is the
    staleness bug that module's comments already record.
    """
    override = os.environ.get(_ARCHIVE_ROOT_ENV)
    if override:
        return Path(override)

    from okuro.db.engine import _load_config, okuro_home

    configured = (_load_config().get(_CONFIG_SECTION) or {}).get(_CONFIG_KEY)
    if configured:
        return Path(str(configured)).expanduser()
    return okuro_home() / _FALLBACK_DIRNAME


def archive_root_is_fallback() -> bool:
    """True when no operator has chosen a cold-storage directory."""
    if os.environ.get(_ARCHIVE_ROOT_ENV):
        return False
    from okuro.db.engine import _load_config

    return not (_load_config().get(_CONFIG_SECTION) or {}).get(_CONFIG_KEY)


def _assert_writable_root() -> None:
    """Refuse to write the only surviving copy to the default fallback.

    Reading a fallback archive is fine — if one exists, it is real data. It is
    CREATING one there that has to be deliberate.
    """
    if not archive_root_is_fallback():
        return
    if os.environ.get(_ALLOW_FALLBACK_ENV) == "1":
        return
    raise ArchiveError(
        f"refusing to write the cold archive to {archive_root()} — that is the "
        f"$OKURO_HOME fallback on the root filesystem, not cold storage. Set "
        f"`{_CONFIG_SECTION}.{_CONFIG_KEY}` in ~/.okuro/config.yaml to the "
        f"archive volume, or set {_ALLOW_FALLBACK_ENV}=1 if writing there is "
        f"genuinely what you want."
    )


def archive_path_for(session_id: str) -> Path:
    """Deterministic archive path for a session.

    Deterministic matters twice: the gate has to find the archive it wrote on
    a previous pass, and a tombstone's ``archive_path`` has to still resolve
    years later.
    """
    if not session_id or "/" in session_id or session_id in (".", ".."):
        raise ArchiveError(f"unusable session_id for an archive path: {session_id!r}")
    shard = session_id[:2]
    return archive_root() / shard / f"{session_id}.jsonl.zst"


def serialize_events(rows: Iterable[dict[str, Any]]) -> bytes:
    """Render event rows as canonical JSONL bytes.

    One header line carrying the format version, then one line per event in
    ``ord`` order. Keys are sorted so the same rows always produce the same
    bytes — required for the append-only comparison in :func:`write_archive`
    to mean "different events" rather than "different dict ordering".
    """
    # (ord, uuid): ord alone ties for rows a provider wrote without one, and a
    # tie would make the bytes depend on input order — then two generations of
    # the same events would compare different and archive_session would write
    # a new generation on every pass.
    ordered = sorted(
        rows,
        key=lambda r: (
            r.get("ord") if r.get("ord") is not None else -1,
            str(r.get("uuid") or ""),
        ),
    )
    out: list[str] = [
        json.dumps(
            {"_archive_format": ARCHIVE_FORMAT_VERSION, "_columns": list(EVENT_COLUMNS)},
            sort_keys=True,
        )
    ]
    for row in ordered:
        out.append(json.dumps({c: row.get(c) for c in EVENT_COLUMNS}, sort_keys=True))
    return ("\n".join(out) + "\n").encode("utf-8")


def _compress(payload: bytes) -> bytes:
    # Frame-level integrity metadata: content size lets a decoder know how
    # much should have come out, checksum covers the payload. Defence in
    # depth, NOT the mechanism that catches truncation — measured, a truncated
    # frame raises from the whole-buffer decompress() in read_archive whether
    # or not these are set. They are cheap and they make the frame
    # self-describing for any tool that later reads these archives without
    # going through this module.
    cctx = zstandard.ZstdCompressor(
        level=_ZSTD_LEVEL, write_content_size=True, write_checksum=True
    )
    return cctx.compress(payload)


def read_archive(path: str | Path) -> list[dict[str, Any]]:
    """Decompress an archive and return its event rows.

    Raises :class:`ArchiveError` on a missing, truncated, corrupted, or
    malformed archive. Never returns a partial result: a caller that gets rows
    back has the whole file, which is the property the gate depends on.
    """
    p = Path(path)
    try:
        raw = p.read_bytes()
    except FileNotFoundError as exc:
        raise ArchiveError(f"archive missing: {p}") from exc
    except OSError as exc:
        raise ArchiveError(f"archive unreadable: {p}: {exc}") from exc

    try:
        payload = zstandard.ZstdDecompressor().decompress(raw)
    except zstandard.ZstdError as exc:
        # Truncated mid-frame, corrupted byte, or not zstd at all.
        raise ArchiveError(f"archive failed to decompress: {p}: {exc}") from exc

    lines = payload.decode("utf-8").splitlines()
    if not lines:
        raise ArchiveError(f"archive is empty: {p}")

    try:
        header = json.loads(lines[0])
    except json.JSONDecodeError as exc:
        raise ArchiveError(f"archive header is not JSON: {p}: {exc}") from exc
    if header.get("_archive_format") != ARCHIVE_FORMAT_VERSION:
        raise ArchiveError(
            f"archive format {header.get('_archive_format')!r} != "
            f"{ARCHIVE_FORMAT_VERSION} (this okuro cannot read it): {p}"
        )

    rows: list[dict[str, Any]] = []
    for i, line in enumerate(lines[1:], start=2):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ArchiveError(f"archive line {i} is not JSON: {p}: {exc}") from exc
    return rows


def write_archive(
    session_id: str, rows: Sequence[dict[str, Any]]
) -> ArchiveResult:
    """Write (or confirm) the cold archive for one session.

    Append-only. If an archive already exists:

    * identical content -> returns it, ``already_existed=True``, no write
    * different content -> raises :class:`ArchiveError`

    The write itself goes to a sibling temp file, is fsynced, and is then
    renamed into place, so an interrupted run leaves either the previous
    archive or none — never a half-written one that a later round-trip would
    have to catch.
    """
    if not rows:
        # An empty archive would satisfy a round-trip check against an empty
        # delete set and license deleting nothing while recording a tombstone.
        raise ArchiveError(f"refusing to archive zero events for {session_id}")

    _assert_writable_root()

    payload = serialize_events(rows)
    path = archive_path_for(session_id)

    if path.exists():
        existing = read_archive(path)
        if serialize_events(existing) == payload:
            return ArchiveResult(
                path=path,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                event_count=len(rows),
                already_existed=True,
            )
        raise ArchiveError(
            f"archive for {session_id} already exists with DIFFERENT content "
            f"({len(existing)} events on disk vs {len(rows)} offered): {path}. "
            "Archives are append-only; refusing to replace the only copy."
        )

    blob = _compress(payload)
    _write_atomically(path, blob)

    return ArchiveResult(
        path=path,
        sha256=hashlib.sha256(blob).hexdigest(),
        event_count=len(rows),
        already_existed=False,
    )


def _write_atomically(path: Path, blob: bytes) -> None:
    """Write to a sibling temp file, fsync, rename into place, fsync the dir.

    An interrupted run leaves either the previous file or none — never a
    half-written one that a later round-trip would have to catch.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        with open(tmp, "wb") as fh:
            fh.write(blob)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        # fsync the directory too, so the rename itself survives a crash.
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise ArchiveError(f"could not write archive {path}: {exc}") from exc


# ---------------------------------------------------------------------------
# Generations — the archive-first compactor's path (interaction/lifecycle.py)
# ---------------------------------------------------------------------------
#
# write_archive() above is one file per session, forever. That holds for the
# retention gate, which deletes the rows it archived. It does not hold for the
# compactor, which nulls bodies and leaves the rows: a session can be resumed
# after it was archived (a resumed transcript appends rows, and re-ingest
# rewrites bodies from the provider's file while that still exists), and the
# next pass then holds events the first archive never saw.
#
# Replacing the file would break the one promise that matters — the archive is
# the only copy of every body the DB gave up. So a changed session gets a NEW
# file, ``<session>.gN.jsonl.zst``, holding the merge of what the DB has now
# and what the newest generation already holds. The newest generation is
# therefore always the most complete record; older ones are never touched.

_GEN_SUFFIX = ".jsonl.zst"


def generation_path(session_id: str, generation: int) -> Path:
    """Path of one generation. Generation 1 is :func:`archive_path_for`."""
    base = archive_path_for(session_id)
    if generation <= 1:
        return base
    return base.with_name(f"{session_id}.g{int(generation)}{_GEN_SUFFIX}")


def archive_generations(session_id: str) -> list[tuple[int, Path]]:
    """Every generation on disk for a session, oldest first."""
    base = archive_path_for(session_id)
    found: list[tuple[int, Path]] = []
    if base.exists():
        found.append((1, base))
    if base.parent.is_dir():
        pattern = re.compile(re.escape(session_id) + r"\.g(\d+)" + re.escape(_GEN_SUFFIX))
        for entry in base.parent.iterdir():
            m = pattern.fullmatch(entry.name)
            if m and int(m.group(1)) >= 2:
                found.append((int(m.group(1)), entry))
    return sorted(found)


def read_session_archive(session_id: str) -> list[dict[str, Any]] | None:
    """The newest generation's rows, or None when the session was never archived."""
    gens = archive_generations(session_id)
    if not gens:
        return None
    return read_archive(gens[-1][1])


def _has_body(row: dict[str, Any]) -> bool:
    return row.get("text") is not None or row.get("content_json") is not None


def merge_with_archive(
    rows: Sequence[dict[str, Any]], archived: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The most complete record of a session: the DB's rows, with every body
    the DB no longer holds taken from the archive.

    * a DB row with a body wins (it is the current, possibly re-redacted text);
    * a DB row without a body takes the archived body for the same uuid;
    * an archived event the DB no longer has is kept, never dropped.
    """
    by_uuid = {r.get("uuid"): r for r in archived}
    merged: dict[Any, dict[str, Any]] = {}
    for r in rows:
        row = {c: r.get(c) for c in EVENT_COLUMNS}
        old = by_uuid.get(row["uuid"])
        if old is not None and not _has_body(row) and _has_body(old):
            row["text"] = old.get("text")
            row["content_json"] = old.get("content_json")
        merged[row["uuid"]] = row
    for uuid, old in by_uuid.items():
        if uuid not in merged:
            merged[uuid] = {c: old.get(c) for c in EVENT_COLUMNS}
    return list(merged.values())


def archive_session(
    session_id: str, rows: Sequence[dict[str, Any]]
) -> tuple[ArchiveResult, list[dict[str, Any]]]:
    """Make sure the newest generation holds every body in ``rows``.

    Returns the result and the rows READ BACK from disk — the caller may only
    give up a body that is present, byte for byte, in what this returns.

    * nothing archived yet -> writes generation 1
    * newest generation already equals the merge -> no write, ``already_existed``
    * otherwise -> writes generation N+1 holding the merge

    Every write is decompressed again and compared to what was meant to be
    written; a mismatch raises :class:`ArchiveError` and leaves the file for
    inspection rather than letting anything be nulled against it.
    """
    if not rows:
        raise ArchiveError(f"refusing to archive zero events for {session_id}")

    _assert_writable_root()

    gens = archive_generations(session_id)
    archived = read_archive(gens[-1][1]) if gens else []
    merged = merge_with_archive(rows, archived)
    payload = serialize_events(merged)

    if gens and serialize_events(archived) == payload:
        gen, path = gens[-1]
        return (
            ArchiveResult(
                path=path,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                event_count=len(archived),
                already_existed=True,
                generation=gen,
            ),
            archived,
        )

    gen = gens[-1][0] + 1 if gens else 1
    path = generation_path(session_id, gen)
    if path.exists():
        # Only reachable if a generation file appeared between the listing and
        # now — another writer. Never overwrite.
        raise ArchiveError(f"archive generation already exists: {path}")
    blob = _compress(payload)
    _write_atomically(path, blob)

    back = read_archive(path)
    if serialize_events(back) != payload:
        raise ArchiveError(
            f"archive read-back differs from what was written: {path} "
            f"({len(back)} events read, {len(merged)} written)"
        )
    return (
        ArchiveResult(
            path=path,
            sha256=hashlib.sha256(blob).hexdigest(),
            event_count=len(back),
            already_existed=False,
            generation=gen,
        ),
        back,
    )


# ---------------------------------------------------------------------------
# Readers — one seam for every consumer of a body the DB gave up
# ---------------------------------------------------------------------------


def archived_bodies(session_id: str) -> dict[str, tuple[Any, Any]]:
    """uuid -> (text, content_json) from the newest generation; {} if none.

    A reader must not fail because the archive is damaged — the DB skeleton is
    still a valid answer. So damage is logged and read as "no archive", never
    raised; the compactor's own read-back is what refuses to trust a bad file.
    """
    import logging

    try:
        rows = read_session_archive(session_id)
    except ArchiveError as exc:
        logging.getLogger(__name__).warning("archive unreadable for %s: %s", session_id, exc)
        return {}
    if not rows:
        return {}
    return {
        r.get("uuid"): (r.get("text"), r.get("content_json"))
        for r in rows
        if _has_body(r)
    }


def hydrate_rows(session_id: str, rows: list[dict[str, Any]]) -> int:
    """Fill ``text`` / ``content_json`` of rows that hold neither, from the archive.

    Mutates ``rows`` in place and returns how many were filled. Reads the
    archive only when at least one row is bodiless, so a session still in the
    hot window costs nothing. A filled row gets ``from_archive = True``.
    """
    missing = [r for r in rows if r.get("text") is None and r.get("content_json") is None]
    if not missing:
        return 0
    bodies = archived_bodies(session_id)
    if not bodies:
        return 0
    filled = 0
    for r in missing:
        body = bodies.get(r.get("uuid"))
        if body is None:
            continue
        r["text"], r["content_json"] = body
        r["from_archive"] = True
        filled += 1
    return filled


# ---------------------------------------------------------------------------
# The one sanctioned rewrite — secret redaction
# ---------------------------------------------------------------------------


_BODY_COLUMNS = ("text", "content_json")


def replace_redacted(path: str | Path, rows: Sequence[dict[str, Any]]) -> None:
    """Rewrite one existing archive file with REDACTED rows, in place.

    The single exception to append-only, and it exists for one caller: the
    secret scrub (``keyring/scrub.py``). Once compaction has run, the archive
    is the only copy of a body older than 30 days, so a scrub that could not
    rewrite it would leave the value there and report zero residue.

    Refuses (raises :class:`ArchiveError`, file untouched) unless the rewrite
    changes BODIES ONLY: the same event ids, and every other column identical.
    Redaction never adds, drops or re-times an event. The new file is written
    atomically and read back before this returns.
    """
    p = Path(path)
    before = {r.get("uuid"): r for r in read_archive(p)}
    after = {r.get("uuid"): r for r in rows}
    if set(before) != set(after):
        raise ArchiveError(
            f"redaction would change the event set of {p} "
            f"({len(before)} events on disk, {len(after)} offered) — refused"
        )
    for uuid, old in before.items():
        new = after[uuid]
        for col in EVENT_COLUMNS:
            if col not in _BODY_COLUMNS and old.get(col) != new.get(col):
                raise ArchiveError(
                    f"redaction would change column {col!r} of event {uuid} in {p} — refused"
                )
    payload = serialize_events(list(after.values()))
    _write_atomically(p, _compress(payload))
    if serialize_events(read_archive(p)) != payload:
        raise ArchiveError(f"redacted archive read-back differs: {p}")
