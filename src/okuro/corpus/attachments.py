# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Corpus attachments → okuro.files. The files a corpus item carries
#   (a wiki page's spec.pdf, the deck next to a note) are ingested through the
#   files pipeline, linked to their item in corpus_attachments (migration 204),
#   re-ingested as a NEW VERSION when the source's version token moves, marked
#   removed (never deleted) when they disappear. Cost gate: an estimate before
#   any ingest, audio/video deferred unless asked, a per-sync cap, no claims.
# index: def attachment_cap | class AttachmentRun | def estimate | def link_attachments
#        | def list_attachments | def mark_removed_items | def remove_corpus_links
#        | AttachmentRun.follow_failed
# AGENT_HEADER_END -->
"""An item's files become knowledge, linked back to the item.

The corpus layer owns "an item can carry attachments"; every adapter may
supply them (:class:`okuro.corpus.adapters.base.AttachmentRef`). This module is
the ONE place they turn into ``files`` rows — always through
:func:`okuro.files.store.ingest_bytes`, never a parallel ingest.

LINK. ``corpus_attachments`` holds one row per (corpus, source attachment id):
the item that carries it, the CURRENT file id, the version token those bytes
had, and what the last sync did (status ok | failed | deferred | unsupported |
removed). Origin goes to ``file_sources`` (source = the adapter's source_type,
source_id = the attachment id, url, licence NULL).

VERSIONING. Same token → nothing is downloaded. New token → the bytes are
ingested with ``supersedes=<previous file id>``: a new row in the old one's
lineage, so the old version stays readable and diffable. The same bytes under
a new token are a no-op (the files pipeline dedups on sha256). An attachment
gone from the source is marked ``removed`` — its file is NEVER deleted.

FAILED FILES. A file that could not be read keeps its token: it is not
downloaded again. It is read again from its stored original once its READER
changes (okuro.files.extract.reader_stamp), by :meth:`AttachmentRun.follow_failed`
at the start of a sync (and the files daemon between syncs). A failed link
records the file it failed ON (``failed_file_id``) — its ``file_id`` may be
the old readable version — and follows that file when it reads.

COST GATE (owner rule: no spend without an estimate shown first). Before any
ingest a sync computes :func:`estimate` (counts by kind, bytes, new / cached /
version bumps / unchanged / deferred, over the cap). Documents, slides and
text are ingested by default; audio and video (whisper) only with
``ingest_media=True``; ``claims`` (LLM calls) is never run from a sync. At most
``conventions.corpus.attachment_cap`` (default 100) ingests per sync; the rest
are ``deferred`` and the item is revisited on the next sync until done.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Iterable, Optional

from okuro.corpus.adapters.base import AttachmentRef

log = logging.getLogger(__name__)

DEFAULT_ATTACHMENT_CAP = 100
CREATED_BY = "corpus.attachments"
#: Kinds that need a speech recogniser — slow, deferred unless ingest_media.
MEDIA_KINDS = frozenset({"audio", "video"})
#: Read through LibreOffice headless — slow, flagged in the estimate.
LEGACY_EXT = frozenset({".doc", ".rtf", ".ppt"})

MEDIA_DEFERRED = "audio/video is deferred — sync with ingest_media=true to transcribe it"
UNSUPPORTED = "no reader for this file type"


def attachment_cap() -> int:
    """Per-sync cap on attachment ingests (``conventions.corpus.attachment_cap``)."""
    try:
        from okuro.yu.conventions import get_convention

        return max(0, int(get_convention("corpus.attachment_cap", DEFAULT_ATTACHMENT_CAP)))
    except Exception:  # noqa: BLE001 — a broken config never lifts the cap
        return DEFAULT_ATTACHMENT_CAP


def _kind(att: AttachmentRef) -> Optional[str]:
    from okuro.files.extract import kind_for

    return kind_for(att.filename, att.media_type)


def _done(prev: Optional[dict], att: AttachmentRef) -> bool:
    """These bytes are already linked: same token, a file row exists. A row
    whose LAST read failed counts too — re-reading the same bytes would fail
    the same way; a new token or the files pipeline's own rebuild retries."""
    return bool(prev and prev.get("file_id") and prev.get("version") == att.version
                and prev.get("status") in ("ok", "failed", "removed"))


def _deleted_by_owner(prev: Optional[dict], att: AttachmentRef) -> bool:
    """The owner deleted the file these bytes became, and the source still
    carries the same version: leave it deleted."""
    from okuro.files.delete import DELETED_BY_OWNER

    return bool(prev and not prev.get("file_id") and prev.get("status") == "removed"
                and prev.get("error") == DELETED_BY_OWNER and prev.get("version") == att.version)


# --- link table -----------------------------------------------------------------

def _links(db, corpus_id: str, item_key: Optional[str] = None) -> dict[str, dict]:
    sql = "SELECT * FROM corpus_attachments WHERE corpus_id = ?"
    params: list = [corpus_id]
    if item_key is not None:
        sql += " AND item_key = ?"
        params.append(item_key)
    return {r["attachment_id"]: dict(r) for r in db.fetchall(sql, tuple(params))}


def _upsert(db, corpus_id: str, item_key: str, att: AttachmentRef, *, file_id: Optional[str],
            version: Optional[str], status: str, error: Optional[str],
            item_title: Optional[str], item_url: Optional[str],
            failed_file_id: Optional[str] = None) -> None:
    with db.write():
        db.execute(
            "INSERT INTO corpus_attachments (corpus_id, item_key, attachment_id, file_id, version, "
            "filename, media_type, url, item_title, item_url, status, error, failed_file_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(corpus_id, attachment_id) DO UPDATE SET item_key = excluded.item_key, "
            "file_id = excluded.file_id, version = excluded.version, filename = excluded.filename, "
            "media_type = excluded.media_type, url = excluded.url, "
            "item_title = excluded.item_title, item_url = excluded.item_url, "
            "status = excluded.status, error = excluded.error, "
            "failed_file_id = excluded.failed_file_id, updated_at = datetime('now')",
            (corpus_id, item_key, att.key, file_id, version, att.filename, att.media_type,
             att.url, item_title, item_url, status, error, failed_file_id),
        )


def _record_source(db, file_id: str, source: str, att: AttachmentRef) -> None:
    """Provenance row (migration 202). First origin wins: a file that already
    has one (an upload, a library pull) keeps it."""
    try:
        with db.write():
            db.execute(
                "INSERT OR IGNORE INTO file_sources (file_id, source, source_id, url, licence, "
                "authors) VALUES (?, ?, ?, ?, NULL, '[]')",
                (file_id, source, att.key, att.url),
            )
    except Exception as exc:  # noqa: BLE001 — provenance never fails an ingest
        log.warning("file_sources row for %s skipped: %s", file_id, exc)


def mark_removed_items(corpus_id: str, item_keys: Iterable[str]) -> int:
    """Items gone from the source: every attachment they carried → removed.
    Files are kept. Returns how many link rows changed."""
    from okuro.db import get_db

    keys = list(item_keys)
    if not keys:
        return 0
    db = get_db()
    n = 0
    with db.write():
        for i in range(0, len(keys), 400):
            part = keys[i:i + 400]
            marks = ",".join("?" * len(part))
            cur = db.execute(
                f"UPDATE corpus_attachments SET status = 'removed', error = NULL, "
                f"updated_at = datetime('now') WHERE corpus_id = ? AND status != 'removed' "
                f"AND item_key IN ({marks})", (corpus_id, *part))
            n += max(0, getattr(cur, "rowcount", 0) or 0)
    return n


def remove_corpus_links(corpus_id: str) -> int:
    """The corpus itself was removed: its links → removed, files kept. A
    re-add under the same id finds them and does not re-ingest."""
    from okuro.db import get_db

    db = get_db()
    try:
        with db.write():
            cur = db.execute(
                "UPDATE corpus_attachments SET status = 'removed', updated_at = datetime('now') "
                "WHERE corpus_id = ? AND status != 'removed'", (corpus_id,))
        return max(0, getattr(cur, "rowcount", 0) or 0)
    except Exception as exc:  # noqa: BLE001 — table absent before migration 204
        log.debug("corpus_attachments unavailable: %s", exc)
        return 0


def list_attachments(corpus_id: str, item_key: Optional[str] = None) -> list[dict]:
    """A corpus's (or one item's) attachments: the link row plus the file's
    ``title``, ``kind``, ``unit_count``, ``file_status`` when a file exists."""
    from okuro.db import get_db

    db = get_db()
    sql = ("SELECT ca.*, f.title AS file_title, f.kind AS file_kind, f.status AS file_status, "
           "(SELECT COUNT(*) FROM file_units u WHERE u.file_id = ca.file_id) AS unit_count "
           "FROM corpus_attachments ca LEFT JOIN files f ON f.id = ca.file_id "
           "WHERE ca.corpus_id = ?")
    params: list = [corpus_id]
    if item_key is not None:
        sql += " AND ca.item_key = ?"
        params.append(item_key)
    sql += " ORDER BY ca.item_key, ca.filename"
    return [dict(r) for r in db.fetchall(sql, tuple(params))]


# --- estimate -------------------------------------------------------------------

def estimate(pairs: Iterable[tuple[AttachmentRef, Optional[dict]]], *, ingest_media: bool = False,
             cap: Optional[int] = None, known_sha=None,
             retries: Optional[dict] = None) -> dict:
    """Dry run over ``(attachment, its link row or None)``: what a sync would
    do, without downloading or ingesting anything. ``retries`` = failed files
    of the corpus a sync reads once more, by kind (okuro.files.store.
    stale_failed: their reader changed) — counted by the caller, they belong to
    no pair.

    ``known_sha(att) -> bool | None`` (local folders): True when the bytes are
    already a file in the project (a no-op ingest), None when unknown — a
    remote source cannot know a sha before downloading, so its estimate counts
    those as ``new``: an upper bound, never an under-count.
    """
    cap = attachment_cap() if cap is None else max(0, int(cap))
    out = {"attachments": 0, "by_kind": {}, "bytes": 0, "new": 0, "cached": 0,
           "version_bumps": 0, "retries": sum((retries or {}).values()),
           "retries_by_kind": dict(retries or {}),
           "unchanged": 0, "media_deferred": 0, "unsupported": 0,
           "to_ingest": 0, "within_cap": 0, "over_cap": 0, "cap": cap,
           "ingest_media": bool(ingest_media), "claims": False, "llm_calls": 0,
           "slow": {"audio_video": 0, "legacy_office": 0}}
    for att, prev in pairs:
        kind = _kind(att)
        if kind == "image":
            continue        # captioned by okuro.vision, not a file row
        out["attachments"] += 1
        out["by_kind"][kind or "unsupported"] = out["by_kind"].get(kind or "unsupported", 0) + 1
        out["bytes"] += int(att.size or 0)
        if kind is None:
            out["unsupported"] += 1
        elif _done(prev, att):
            out["unchanged"] += 1
        elif kind in MEDIA_KINDS and not ingest_media:
            out["media_deferred"] += 1
        else:
            if prev and prev.get("file_id"):
                out["version_bumps"] += 1
            elif known_sha is not None and known_sha(att):
                out["cached"] += 1
            else:
                out["new"] += 1
            if kind in MEDIA_KINDS:
                out["slow"]["audio_video"] += 1
            if Path(att.filename).suffix.lower() in LEGACY_EXT:
                out["slow"]["legacy_office"] += 1
    out["to_ingest"] = out["new"] + out["cached"] + out["version_bumps"] + out["retries"]
    out["within_cap"] = min(out["to_ingest"], cap)
    out["over_cap"] = out["to_ingest"] - out["within_cap"]
    return out


# --- one sync -------------------------------------------------------------------

class AttachmentRun:
    """One sync's attachment budget and tally.

    Bound by the lifecycle; ``process`` is called once per item this sync
    fetched (or once per folder for a non-materializing corpus).
    """

    def __init__(self, corpus_id: str, *, project: str, source: str, enabled: bool = True,
                 ingest_media: bool = False, cap: Optional[int] = None,
                 captioner=None) -> None:
        self.corpus_id = corpus_id
        self.project = project
        self.source = source
        self.enabled = enabled
        self.ingest_media = bool(ingest_media)
        self.cap = attachment_cap() if cap is None else max(0, int(cap))
        #: the sync's okuro.vision.CaptionRun — images inside an ingested zip
        #: share the corpus's caption budget instead of opening a second one.
        self.captioner = captioner
        self.calls = 0
        self.counts = {"ingested": 0, "versioned": 0, "unchanged": 0, "deferred": 0,
                       "failed": 0, "removed": 0, "unsupported": 0}
        self.errors: list[str] = []
        self.estimate: Optional[dict] = None
        self.touched = False
        #: items whose page text must be written again: a link of theirs
        #: healed in :meth:`follow_failed` (their markdown still says "failed")
        self.rerender: set[str] = set()

    # -- budget ------------------------------------------------------------
    @property
    def can_ingest(self) -> bool:
        return self.enabled and self.calls < self.cap

    def owes(self, old_state: Optional[dict]) -> bool:
        """An unchanged item still owes attachments (cap-deferred, a failed
        download, media now asked for) and this sync can ingest them."""
        owed = ((old_state or {}).get("owed")) or {}
        if not self.can_ingest:
            return False
        return bool(owed.get("cap") or owed.get("retry")
                    or (owed.get("media") and self.ingest_media))

    def carry(self, old_state: Optional[dict]) -> None:
        """An item NOT revisited this sync: its outstanding deferrals still
        count, so the summary never reads "done" while files are owed."""
        owed = ((old_state or {}).get("owed")) or {}
        n = int(owed.get("cap") or 0) + int(owed.get("media") or 0)
        if n:
            self.counts["deferred"] += n
            self.touched = True

    # -- work --------------------------------------------------------------
    def process(self, atts: list[AttachmentRef], *, item_key: str, item_title: str,
                item_url: Optional[str] = None, sweep: bool = True) -> tuple[dict, dict]:
        """Ingest one item's attachments. Returns ``(infos, state)``:
        ``infos`` = filename → what the page text should say about it,
        ``state`` = ``{"owed": {cap, media, retry}, "pending": bool}`` for the
        manifest. ``sweep`` marks the item's links missing from ``atts`` removed."""
        from okuro.db import get_db

        db = get_db()
        links = _links(db, self.corpus_id, item_key)
        owed = {"cap": 0, "media": 0, "retry": 0}
        infos: dict[str, dict] = {}
        seen: set[str] = set()
        for att in atts:
            kind = _kind(att)
            if kind == "image":
                continue
            self.touched = True
            seen.add(att.key)
            prev = links.get(att.key) or _links_one(db, self.corpus_id, att.key)
            info = self._one(db, att, kind, prev, owed, item_key=item_key,
                             item_title=item_title, item_url=item_url)
            infos.setdefault(att.filename, info)
        if sweep:
            for key, row in links.items():
                if key not in seen and row.get("status") != "removed":
                    self._set_removed(db, key)
        state = {"owed": owed, "pending": any(owed.values())}
        return infos, state

    def process_tree(self, atts: list[AttachmentRef], *, root_title: str) -> None:
        """A non-materializing corpus: every attachment of the tree, grouped by
        ``item_key``, then ONE sweep over the whole corpus — a folder that lost
        its last file has no group left to sweep it."""
        from okuro.db import get_db

        groups: dict[str, list[AttachmentRef]] = {}
        for att in atts:
            groups.setdefault(att.item_key, []).append(att)
        seen: set[str] = set()
        for key, group in sorted(groups.items()):
            title = f"{root_title}/{key}" if key else root_title
            self.process(group, item_key=key, item_title=title, sweep=False)
            seen.update(a.key for a in group)
        db = get_db()
        for key, row in _links(db, self.corpus_id).items():
            if key not in seen and row.get("status") != "removed":
                self._set_removed(db, key)

    def _set_removed(self, db, attachment_id: str) -> None:
        with db.write():
            db.execute(
                "UPDATE corpus_attachments SET status = 'removed', error = NULL, "
                "updated_at = datetime('now') WHERE corpus_id = ? AND attachment_id = ?",
                (self.corpus_id, attachment_id))
        self.counts["removed"] += 1
        self.touched = True

    def _one(self, db, att: AttachmentRef, kind: Optional[str], prev: Optional[dict],
             owed: dict, *, item_key: str, item_title: str, item_url: Optional[str]) -> dict:
        keep_file = (prev or {}).get("file_id")
        keep_version = (prev or {}).get("version")

        def link(status, error=None, file_id=keep_file, version=keep_version, failed_file_id=None):
            # failed_file_id = the file this link failed ON, when there is one to
            # re-read. NOT file_id: a failed link keeps pointing at the old
            # readable version (download failed, unread new version).
            _upsert(db, self.corpus_id, item_key, att, file_id=file_id, version=version,
                    status=status, error=error, item_title=item_title, item_url=item_url,
                    failed_file_id=failed_file_id)

        if kind is None:
            self.counts["unsupported"] += 1
            link("unsupported", UNSUPPORTED, version=att.version)
            return _info(db, att, kind, None, note=UNSUPPORTED)
        if _deleted_by_owner(prev, att):
            # The owner deleted this file (okuro.files.delete); the same bytes
            # are not fetched back. A new version token on the source is new
            # content and is ingested as usual.
            self.counts["unchanged"] += 1
            return _info(db, att, kind, None, note="deleted by owner")
        if _done(prev, att):
            self.counts["unchanged"] += 1
            status = "ok" if prev["status"] == "removed" else prev["status"]
            link(status, prev.get("error") if status != "ok" else None,
                 failed_file_id=prev.get("failed_file_id") if status == "failed" else None)
            return _info(db, att, kind, prev["file_id"])
        if kind in MEDIA_KINDS and not self.ingest_media:
            self.counts["deferred"] += 1
            owed["media"] += 1
            link("deferred", MEDIA_DEFERRED)
            return _info(db, att, kind, keep_file, note="deferred (audio/video)")
        if not self.can_ingest:
            self.counts["deferred"] += 1
            owed["cap"] += 1
            why = f"per-sync attachment cap ({self.cap}) reached — the next sync continues"
            link("deferred", why)
            return _info(db, att, kind, keep_file, note="deferred (cap)")

        self.calls += 1
        try:
            if att.download is None:
                raise RuntimeError("the adapter supplied no download")
            data = att.download()
        except Exception as exc:  # noqa: BLE001 — one attachment never fails the page
            self.counts["failed"] += 1
            owed["retry"] += 1
            err = f"download failed: {str(exc)[:200]}"
            self.errors.append(f"{att.filename}: {err}")
            log.warning("corpus attachment %s (%s): %s", att.filename, item_key, err)
            link("failed", err)
            return _info(db, att, kind, keep_file, note="download failed")

        supersedes = keep_file if (keep_file and kind != "archive") else None
        try:
            row = self._ingest(data, att, supersedes)
        except Exception as exc:  # noqa: BLE001 — a broken file is a status, not a crash
            self.counts["failed"] += 1
            err = f"{type(exc).__name__}: {str(exc)[:200]}"
            self.errors.append(f"{att.filename}: {err}")
            log.warning("corpus attachment ingest %s (%s): %s", att.filename, item_key, err)
            link("failed", err, version=att.version)
            return _info(db, att, kind, keep_file, note="could not be read")

        if row.get("kept_current"):
            # The new version could not be read: the files pipeline kept it as
            # a row of its own and left the old one current. The link stays on
            # the readable one; the token moves on so the same bytes are not
            # downloaded again every sync.
            self.counts["failed"] += 1
            err = f"{row.get('version_error')} (unread version: {row['id']})"
            self.errors.append(f"{att.filename}: {err}")
            _record_source(db, row["id"], self.source, att)
            link("failed", err, file_id=row["kept_current"], version=att.version,
                 failed_file_id=row["id"])
            return _info(db, att, kind, row["kept_current"], note="latest version unreadable")

        file_id = row["id"]
        _record_source(db, file_id, self.source, att)
        if row.get("status") == "failed":
            self.counts["failed"] += 1
            self.errors.append(f"{att.filename}: {row.get('error')}")
            link("failed", row.get("error"), file_id=file_id, version=att.version,
                 failed_file_id=file_id)
            return _info(db, att, kind, file_id, note="could not be read")
        if row.get("existed"):
            self.counts["unchanged"] += 1            # same bytes: dedup by sha, a no-op
        elif row.get("supersedes_id"):
            self.counts["versioned"] += 1
        else:
            self.counts["ingested"] += 1
        link("ok", None, file_id=file_id, version=att.version)
        return _info(db, att, kind, file_id)

    def follow_failed(self) -> None:
        """BEFORE the items: failed files of this corpus whose reader changed
        are read once more (okuro.files.store.reread_failed, under this sync's
        cap; audio/video only with ingest_media), then every failed link
        follows the file it failed ON (``failed_file_id``, never ``file_id``):

        - that file reads now and IS the link's file → link ok
        - it is the unread new version and now heads the lineage of the
          link's file → the link moves to it
        - else → unchanged

        A healed link's item is marked for re-render, so its page stops saying
        the attachment could not be read. Corpus-wide because an unchanged
        item is never revisited; re-reads are per FILE, so two links to one
        file cost one read."""
        if not self.enabled:
            return
        from okuro.files.store import reread_failed
        from okuro.vision import bound_run

        budget = max(0, self.cap - self.calls)
        if budget:
            with bound_run(self.captioner):
                res = reread_failed(self.corpus_id, limit=budget, media=self.ingest_media)
            self.calls += res["reread"]
            self.counts["ingested"] += res["ok"]
            self.counts["failed"] += res["failed"] + res["empty"]
            self.errors += [f"{f['filename']}: {f['error']}" for f in res["files"] if not f["ok"]]
            self.errors += [f"{v['filename']}: {v['note']} ({v['candidate']})"
                            for v in res["version_candidates"]]
            if res["reread"]:
                self.touched = True
        from okuro.db import get_db

        db = get_db()
        rows = db.fetchall(
            "SELECT ca.attachment_id, ca.item_key, ca.file_id, ca.failed_file_id, "
            "f.status AS failed_status, f.supersedes_id AS failed_supersedes "
            "FROM corpus_attachments ca JOIN files f ON f.id = ca.failed_file_id "
            "WHERE ca.corpus_id = ? AND ca.status = 'failed'", (self.corpus_id,))
        for r in rows:
            if r["failed_status"] != "ok":
                continue
            if r["failed_file_id"] == r["file_id"]:
                new_file = r["file_id"]
            elif r["failed_supersedes"] and r["failed_supersedes"] == r["file_id"]:
                new_file = r["failed_file_id"]          # the unread version is current now
            elif r["file_id"] and not r["failed_supersedes"]:
                # It reads but was never linked (read by hand before it knew
                # what it replaces). The LINK is the record of intent: the
                # unread version of the link's file. Link it; refused → say why.
                from okuro.files.store import link_version

                try:
                    link_version(r["failed_file_id"], supersedes=r["file_id"])
                except (ValueError, KeyError) as exc:
                    self.errors.append(f"{r['attachment_id']}: reads now, not linked as the new "
                                       f"version of {r['file_id']}: {exc}")
                    continue
                new_file = r["failed_file_id"]
            else:
                continue
            with db.write():
                db.execute("UPDATE corpus_attachments SET status = 'ok', error = NULL, "
                           "file_id = ?, failed_file_id = NULL, updated_at = datetime('now') "
                           "WHERE corpus_id = ? AND attachment_id = ?",
                           (new_file, self.corpus_id, r["attachment_id"]))
            self.rerender.add(r["item_key"])
            self.touched = True

    def _ingest(self, data: bytes, att: AttachmentRef, supersedes: Optional[str]) -> dict:
        from okuro.files.store import ingest_bytes
        from okuro.vision import bound_run

        # No title: the store names the file from what it carries (metadata,
        # first heading), else its filename. The page or folder it came from is
        # corpus_attachments.item_title, served on the row as `corpus.title` —
        # it was glued in front of the filename here, and the Files list had to
        # cut it back off (todo a82de6e2).
        kw = dict(filename=att.filename, mime=att.media_type, project=self.project,
                  claims=False, created_by=CREATED_BY)
        with bound_run(self.captioner):
            if supersedes:
                try:
                    return ingest_bytes(data, supersedes=supersedes, **kw)
                except (ValueError, KeyError) as exc:
                    # The previous file was replaced elsewhere, or these bytes
                    # are already another file of the project: link to what
                    # the plain ingest lands on instead of failing the page.
                    log.info("attachment %s not versioned onto %s (%s) — plain ingest",
                             att.filename, supersedes, exc)
            return ingest_bytes(data, **kw)

    # -- report ------------------------------------------------------------
    def summary(self) -> dict:
        out = {**self.counts, "enabled": self.enabled, "ingest_media": self.ingest_media,
               "cap": self.cap, "estimate": self.estimate}
        if self.errors:
            out["errors"] = self.errors[:10]
        return out


def _links_one(db, corpus_id: str, attachment_id: str) -> Optional[dict]:
    """An attachment that moved to another item keeps its link (and version)."""
    r = db.fetchone("SELECT * FROM corpus_attachments WHERE corpus_id = ? AND attachment_id = ?",
                    (corpus_id, attachment_id))
    return dict(r) if r else None


# --- page text ------------------------------------------------------------------

_NOUN = {"slides": "slides", "audio": "segments", "video": "segments", "archive": "files"}


def _info(db, att: AttachmentRef, kind: Optional[str], file_id: Optional[str],
          note: Optional[str] = None) -> dict:
    units = None
    if file_id:
        r = db.fetchone(
            "SELECT kind, (SELECT COUNT(*) FROM file_units u WHERE u.file_id = f.id) AS units, "
            "(SELECT COUNT(*) FROM files c WHERE c.parent_id = f.id) AS children "
            "FROM files f WHERE f.id = ?", (file_id,))
        if r:
            kind = r["kind"]
            units = r["children"] if kind == "archive" else r["units"]
        else:
            file_id = None
    noun = "pages" if Path(att.filename).suffix.lower() == ".pdf" else _NOUN.get(kind or "", "units")
    return {"filename": att.filename, "file_id": file_id, "kind": kind or "unsupported",
            "units": units, "noun": noun, "note": note}


def _describe(info: dict) -> str:
    parts = [info["kind"]]
    if info.get("units") is not None and info.get("file_id"):
        parts.append(f"{info['units']} {info['noun']}")
    if info.get("note"):
        parts.append(info["note"] if info.get("file_id") else f"not ingested: {info['note']}")
    return ", ".join(parts)


def _label(name: str) -> str:
    return name.replace("[", "(").replace("]", ")")


def _target(info: dict) -> str:
    name = info["filename"]
    return f"[{_label(name)}](okuro-file:{info['file_id']})" if info.get("file_id") else f"`{name}`"


def link_attachments(markdown: str, infos: dict[str, dict]) -> str:
    """Point the page text at the files its attachments became.

    Generic over the converter: an attachment reference is ``![…](name)`` or
    ``[…](name)`` with the attachment's exact filename as target. Each becomes
    ``[name](okuro-file:<file id>)`` followed by ``> Attachment: name — <kind>,
    <n> pages/units`` (held until a markdown table ends, so a row stays intact).
    Attachments the text never references are listed under a closing
    ``## Attachments`` section, so a cortex hit on the page still reaches them.
    """
    if not infos:
        return markdown
    pats = {name: re.compile(r"!?\[[^\]\n]*\]\(" + re.escape(name) + r"\)")
            for name in infos}
    referenced: set[str] = set()
    out: list[str] = []
    held: list[str] = []
    for line in markdown.split("\n"):
        in_table = line.lstrip().startswith("|")
        if held and not in_table:
            out.extend(["", *held, ""])
            held = []
        blocks: list[str] = []
        for name, pat in pats.items():
            if not pat.search(line):
                continue
            line = pat.sub(lambda _m, n=name: _target(infos[n]), line)
            if name not in referenced:
                blocks.append(f"> Attachment: {name} — {_describe(infos[name])}")
            referenced.add(name)
        out.append(line)
        if blocks:
            if in_table:
                held.extend(blocks)
            else:
                out.extend(["", *blocks, ""])
    if held:
        out.extend(["", *held])
    rest = [n for n in infos if n not in referenced]
    if rest:
        while out and not out[-1].strip():
            out.pop()
        out.extend(["", "## Attachments", ""])
        out.extend(f"- {_target(infos[n])} — {_describe(infos[n])}" for n in rest)
    return "\n".join(out)
