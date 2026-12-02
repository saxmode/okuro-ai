# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Managed-corpus lifecycle — add/sync/remove a non-git knowledge source,
#   materialize it as markdown, register it as a project (→ cortex root) and
#   index it. Delta sync driven by per-item version tokens in an on-disk manifest.
# index:
#   def add_corpus
#   def sync_corpus
#   def remove_corpus
#   def list_corpora
#   def get_corpus
#   def _materialize
#   def _read_manifest
#   def _write_manifest
#   def _register_project
#   def _index_cortex
#   def estimate_captions_for
#   def _caption_estimate_shas
#   def estimate_attachments_for
#   def _attachment_estimate
# AGENT_HEADER_END -->
"""Turn any enumerable document source into a cortex-searchable project.

Flow (add_corpus):
  1. build the adapter for source_type from its config
  2. enumerate items (cheap — version tokens only)
  3. materialize changed items as markdown under
     <data-dir>/corpora/<workspace>/<name>   (skipped for non-materializing
     adapters, whose path IS the source directory)
  4. register the directory as a project so it becomes a cortex root
  5. cortex index → searchable via cortex_search(project=<id>)
  6. status: pending → fetching → indexing → ready | error

Images (okuro.vision, caption-then-embed): every sync binds ONE
:class:`okuro.vision.CaptionRun` — ``caption_images`` (None = auto: this
computer's vision engine only; True = explicit opt-in, also the cloud route
when there is no local engine; False = off), a cap
on new vision calls (config ``conventions.vision.caption_cap``, default 200),
and the estimate taken BEFORE any caption call. A materializing adapter
captions inside ``fetch`` (an unchanged page still costs zero requests); a
folder corpus gets its captions written into okuro's state dir
(:mod:`okuro.corpus.captions`). An item whose captions were deferred by the
cap or failed is re-fetched on the next sync until it is done. The run's
summary lands in ``last_change.captions``. :func:`estimate_captions` is the
dry run: counts and provider, no caption call, nothing written.

Attachments (okuro.files, :mod:`okuro.corpus.attachments`): every sync binds
ONE :class:`AttachmentRun` next to the caption run. A materializing adapter's
``attachments(ref)`` is asked only for items this sync FETCHED (an unchanged
page lists nothing); their files are ingested through the files pipeline,
linked in ``corpus_attachments`` and the page text points at them
(``[spec.pdf](okuro-file:<id>)``). A non-materializing adapter's
``enumerate_attachments()`` covers its whole tree. The estimate is taken
before any ingest; the summary lands in ``last_change.attachments``.
:func:`estimate_attachments_for` is the dry run.

Why no new search tool: step 4 is the whole trick. Once the directory is a
project, every cortex_* tool already works on it — cortex_search,
cortex_route, cortex_read_header, cortex_search_code. A dedicated wiki_search
would be a second query surface over the same vectors, in the same embedding
space, with none of the ranking work cortex already does.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from okuro.corpus.adapters import build_adapter, detect_source
from okuro.corpus.adapters.base import frontmatter
from okuro.corpus.paths import corpus_id, corpus_path, safe_segment, slugify

log = logging.getLogger(__name__)

MANIFEST_NAME = ".okuro-corpus.json"

# Fetch failures are per-item and expected at scale (a page deleted between
# enumerate and fetch, a transient 500). A sync that aborts on the first one
# leaves a half-written corpus; a sync that ignores all of them silently ships
# an incomplete index. So: tolerate up to this FRACTION, then fail loudly.
_MAX_FAILURE_RATIO = 0.10


# ── manifest ─────────────────────────────────────────────────────────
#
# {key: {"version": str, "rel_path": str}} — the delta ledger. Kept on disk
# rather than in the DB so it cannot disagree with the files it describes
# (both are written in the same step).
#
# It lives OUTSIDE the indexed tree, under corpora/_state/<slug>/. Inside, it
# would be indexed as content: `.json` is in cortex's default extension set, so
# the first live run indexed a 363-entry ledger of paths and version numbers as
# a searchable document (364 files for 363 pages). A corpus directory holds
# content and nothing else — that also keeps local_folder from dropping a
# dotfile into the user's own vault, which is the same rule, not a special case.


def _state_dir(slug: str) -> Path:
    """Where okuro keeps sync state for a corpus, never inside the corpus."""
    from okuro.corpus.paths import corpora_root

    d = corpora_root() / "_state" / slug
    d.mkdir(parents=True, exist_ok=True)
    return d


def _read_manifest(state: Path) -> dict[str, dict]:
    f = state / MANIFEST_NAME
    if not f.exists():
        return {}
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return data.get("items", {}) if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError) as exc:
        # A corrupt manifest must degrade to "everything is new", never to a
        # crash — the corpus is still fully rebuildable from the source.
        log.warning("corpus manifest unreadable at %s (%s) — treating as empty", f, exc)
        return {}


def _write_manifest(state: Path, items: dict[str, dict], source: dict) -> None:
    payload = {"version": 1, "source": source, "items": items}
    tmp = state / f"{MANIFEST_NAME}.tmp"
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(state / MANIFEST_NAME)  # atomic — a killed sync never truncates it


# ── materialization ──────────────────────────────────────────────────


def _rel_path_for(ref, taken: set[str]) -> str:
    """Build the on-disk relative path for an item, de-duplicating collisions.

    The path mirrors the source hierarchy so a cortex hit's file path reads as
    the breadcrumb ("DRUCKSHOP/Produkte/Artikeltyp: Buch.md"). Two siblings can
    legitimately share a title, so a collision appends the source key — stable
    across syncs, unlike a counter, which would renumber on every reordering
    and churn the whole index.
    """
    parts = [safe_segment(s) for s in ref.segments]
    stem = safe_segment(ref.title, fallback=f"item-{ref.key}")
    candidate = "/".join([*parts, f"{stem}.md"])
    if candidate.lower() in taken:
        candidate = "/".join([*parts, f"{stem} ({safe_segment(ref.key)}).md"])
    taken.add(candidate.lower())
    return candidate


def _owes_captions(adapter, old: dict | None) -> bool:
    """An unchanged item still owes captions (deferred by the cap, or failed)
    and this sync can caption — so it is re-fetched instead of skipped."""
    run = getattr(adapter, "captioner", None)
    if run is None or not old or not (old.get("captioning") or {}).get("pending"):
        return False
    return run.can_call


def _materialize(adapter, root: Path, refs: list, prev: dict[str, dict],
                 force: bool = False, attachments=None) -> tuple[dict[str, dict], dict]:
    """Write changed items to disk; return (new manifest, change summary).

    Only items whose version token differs from the manifest are fetched. An
    item whose file has vanished is re-fetched regardless of token — the token
    tracks the SOURCE, and a missing file means our copy is the stale one.

    ``attachments`` (an :class:`okuro.corpus.attachments.AttachmentRun`): each
    FETCHED item's attachments are ingested and its text linked to the files;
    an unchanged item that still owes attachments is re-fetched while the run
    has budget. None = attachments untouched.
    """
    from okuro.jobs import progress

    root.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, dict] = {}
    taken: set[str] = set()
    added = updated = unchanged = failed = 0
    errors: list[str] = []

    progress.claim("items", len(refs))   # a corpus_sync job counts them; inline: no-op
    for done, ref in enumerate(refs):
        progress.at("items", done)
        rel = _rel_path_for(ref, taken)
        dest = root / rel
        old = prev.get(ref.key)
        fresh = (
            not force
            and old is not None
            and old.get("version") == ref.version
            and (root / old.get("rel_path", "")).exists()
            and not _owes_captions(adapter, old)
            and not (attachments is not None and attachments.owes(old.get("attachments")))
            # a link of this item healed (follow_failed): its page still says "failed"
            and not (attachments is not None and ref.key in attachments.rerender)
        )
        if fresh:
            old_rel = old["rel_path"]
            if old_rel != rel:
                # Title or ancestry changed → the content is the same but its
                # place is not. Move rather than re-fetch.
                src = root / old_rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                try:
                    src.replace(dest)
                except OSError:
                    dest.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
                    src.unlink(missing_ok=True)
            manifest[ref.key] = {"version": ref.version, "rel_path": rel}
            if old.get("captioning"):
                manifest[ref.key]["captioning"] = old["captioning"]
                run = getattr(adapter, "captioner", None)
                if run is not None and old["captioning"].get("pending"):
                    # Owed but not re-fetched (this sync cannot caption): report it.
                    run.owe(sum(1 for i in old["captioning"].get("images") or []
                                if i.get("state") in ("deferred", "failed")))
            if old.get("attachments"):
                manifest[ref.key]["attachments"] = old["attachments"]
                if attachments is not None:
                    attachments.carry(old["attachments"])
            unchanged += 1
            continue

        try:
            item = adapter.fetch(ref)
        except Exception as exc:  # noqa: BLE001 — per-item, budgeted below
            failed += 1
            errors.append(f"{ref.title}: {str(exc)[:120]}")
            log.warning("corpus fetch failed for %s (%s): %s", ref.title, ref.key, exc)
            # Keep the previous copy if we have one — a failed refresh must not
            # silently delete content that is still valid.
            if old and (root / old.get("rel_path", "")).exists():
                manifest[ref.key] = old
            continue

        body, att_state = _item_attachments(adapter, ref, item.body, attachments, errors)

        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(f"{frontmatter(item)}\n\n# {ref.title}\n\n{body}\n", encoding="utf-8")
        manifest[ref.key] = {"version": ref.version, "rel_path": rel}
        if isinstance(item.metadata.get("captioning"), dict):
            manifest[ref.key]["captioning"] = item.metadata["captioning"]
        if att_state is not None:
            manifest[ref.key]["attachments"] = att_state
        if old:
            updated += 1
        else:
            added += 1

    progress.at("items", len(refs))
    # Items that disappeared from the source lose their file, so a deleted wiki
    # page stops being retrievable instead of lingering as a confident answer.
    removed = 0
    dropped: list[str] = []
    live_paths = {m["rel_path"] for m in manifest.values()}
    for key, old in prev.items():
        if key in manifest:
            continue
        stale = old.get("rel_path")
        if stale and stale not in live_paths:
            (root / stale).unlink(missing_ok=True)
            dropped.append(str(root / stale))
            removed += 1

    # Deleting the FILE is not enough: cortex keeps its rows and vectors until
    # something tombstones them, so the page stays retrievable by cortex_search
    # after it is gone from the wiki. Verified live — a manifest file deleted
    # from disk still answered a scoped query afterwards.
    _reclaim_paths(dropped)
    _prune_empty_dirs(root)

    total = len(refs)
    if failed and total and (failed / total) > _MAX_FAILURE_RATIO:
        raise RuntimeError(
            f"{failed}/{total} items failed to fetch (>{_MAX_FAILURE_RATIO:.0%} budget). "
            f"First errors: {'; '.join(errors[:3])}"
        )

    change = {
        "added": added, "updated": updated, "unchanged": unchanged,
        "removed": removed, "failed": failed,
    }
    if errors:
        change["errors"] = errors[:10]
    return manifest, change


def _item_attachments(adapter, ref, body: str, run, errors: list[str]) -> tuple[str, dict | None]:
    """Ingest one fetched item's attachments and link its text to the files.

    Returns ``(body, state)``; state is None when the item carries none (or
    attachments are off) so the manifest stays as small as before. A failed
    LISTING is owed as a retry and sweeps nothing: an attachment that could
    not be listed is not an attachment that was deleted.
    """
    hook = getattr(adapter, "attachments", None)
    if run is None or not run.enabled or hook is None:
        return body, None
    from okuro.corpus.attachments import link_attachments

    try:
        atts = list(hook(ref))
    except Exception as exc:  # noqa: BLE001 — a listing error never fails the page
        log.warning("attachment listing failed for %s (%s): %s", ref.title, ref.key, exc)
        errors.append(f"{ref.title}: attachment listing failed: {str(exc)[:100]}")
        return body, {"owed": {"cap": 0, "media": 0, "retry": 1}, "pending": True}
    infos, state = run.process(atts, item_key=ref.key, item_title=ref.title, item_url=ref.url)
    if not infos and not state["pending"]:
        return body, None
    return link_attachments(body, infos), state


def _reclaim_paths(paths: list[str]) -> None:
    """Tombstone cortex docs for files that no longer exist, and drop vectors.

    Reuses cortex's own hygiene primitive rather than deleting rows here — it
    soft-deletes the doc (preserving history, matching cortex_prune_stale) while
    hard-deleting the vector so the dead row stops bloating every KNN scan.
    Best-effort: a corpus whose files are correct on disk must not fail because
    index cleanup did.
    """
    if not paths:
        return
    try:
        from okuro.cortex.reclaim import tombstone_and_purge
        from okuro.db import get_db

        stats = tombstone_and_purge(get_db(), paths)
        log.info("corpus reclaim: %s", stats)
    except Exception as exc:  # noqa: BLE001 — index hygiene is never fatal
        log.warning("corpus reclaim skipped for %d path(s): %s", len(paths), exc)


def _prune_empty_dirs(root: Path) -> None:
    """Remove directories left empty by a rename or deletion. Best-effort."""
    for d in sorted((p for p in root.rglob("*") if p.is_dir()), key=lambda p: -len(p.parts)):
        try:
            next(d.iterdir())
        except StopIteration:
            d.rmdir()
        except OSError:
            pass


# ── registration / indexing ──────────────────────────────────────────


def _register_project(db, slug: str, name: str, path: Path, source_ref: str) -> None:
    """Register the corpus directory as a project so it becomes a cortex root.

    Mirrors repos.lifecycle._register_project, minus stack detection — a wiki
    has no package.json, and running the detector over prose would just record
    a misleading empty stack. Kept as its own function rather than importing
    the repos private: the two will diverge (corpora will grow a language/
    freshness axis that clones do not have), and a shared private import would
    make that divergence a refactor of someone else's module.
    """
    db.execute(
        "INSERT OR IGNORE INTO projects (id, name, path, url, stack, active) "
        "VALUES (?, ?, ?, ?, ?, 1)",
        (slug, name, str(path), source_ref, json.dumps([])),
    )
    db.execute(
        "UPDATE projects SET path = ?, url = ?, active = 1, indexed = 1 WHERE id = ?",
        (str(path), source_ref, slug),
    )
    db.conn.commit()


def _index_cortex(path: Path, slug: str, force: bool = False,
                  extensions: set[str] | None = None) -> dict:
    """Index the corpus into cortex. Best-effort, same contract as repo add.

    A cortex failure (embed service down) must not fail the whole add — the
    files are on disk and the daemon's next refresh will pick them up. The
    return value reports what actually happened so the caller can say
    "indexed 363" or "deferred", never guess.

    ``extensions`` lets an adapter widen what cortex indexes for ITS corpus
    only. cortex's default set is code-oriented and omits .txt/.rst/.org — fine
    for a repo, wrong for a documents folder, where those files would be
    enumerated by the adapter and then silently missing from search.
    """
    try:
        from okuro.cortex.vectorstore import VectorStore

        kwargs = {"project": slug, "force": force}
        if extensions:
            kwargs["extensions"] = set(extensions)
        total, indexed = VectorStore().index_directory(path, **kwargs)
        return {"indexed": True, "files_seen": total, "files_indexed": indexed}
    except Exception as exc:  # noqa: BLE001 — cortex is best-effort here
        log.warning("cortex index for corpus %s deferred to daemon (%s)", slug, exc)
        return {"indexed": False, "deferred_reason": str(exc)[:300]}


# ── DB helpers ───────────────────────────────────────────────────────


def _row_to_dict(r) -> dict:
    return {
        "id": r["id"],
        "source_type": r["source_type"],
        "source_ref": r["source_ref"],
        "workspace": r["workspace"],
        "name": r["name"],
        "path": r["path"],
        "materialized": bool(r["materialized"]),
        "config": json.loads(r["config"]) if r["config"] else {},
        "status": r["status"],
        "project_id": r["project_id"],
        "token_key": r["token_key"],
        "username": r["username"],
        "item_count": r["item_count"],
        "error": r["error"],
        "last_change": json.loads(r["last_change"]) if r["last_change"] else None,
        "last_synced_at": r["last_synced_at"],
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


def _set_status(db, cid: str, status: str, error: str | None = None) -> None:
    db.execute(
        "UPDATE managed_corpora SET status = ?, error = ?, updated_at = datetime('now') "
        "WHERE id = ?",
        (status, error, cid),
    )
    db.conn.commit()


def _config_with_credentials(config: dict, token_key: str | None, username: str | None) -> dict:
    """Merge credential POINTERS into the adapter config.

    token_key is a keyring entry NAME, never a secret — the token itself is
    resolved inside the adapter at call time and never persisted.
    """
    merged = dict(config)
    if token_key:
        merged["token_key"] = token_key
    if username:
        merged["username"] = username
    return merged


# ── public API ───────────────────────────────────────────────────────


def add_corpus(
    source_type: str | None = None,
    config: dict | None = None,
    name: str | None = None,
    workspace: str = "default",
    token_key: str | None = None,
    username: str | None = None,
    url: str | None = None,
    caption_images: bool | None = None,
    ingest_attachments: bool | None = None,
    ingest_media: bool = False,
) -> dict:
    """Register a document source as a cortex-searchable corpus.

    Args:
        source_type: adapter id — 'confluence' | 'local_folder'. Omit when
                     passing ``url``.
        config:      adapter config. confluence: {base_url, space_key,
                     include_archived?}; local_folder: {path, include?,
                     exclude?, extensions?}.
        name:        corpus name (defaults to the space key / folder name).
        workspace:   grouping bucket. Default 'default'.
        token_key:   keyring entry holding an API token, for private sources.
        username:    Atlassian account EMAIL paired with the token.
        url:         a pasted source url or path. When given, source_type and
                     the base config are DERIVED from it — this is the one-field
                     path the UI uses. Anything in ``config`` still wins, so a
                     caller can paste a link and override include_archived.
        caption_images: None (default) = caption on this computer's vision
                     engine only; True = explicit opt-in that also allows the
                     cloud route (images leave the machine); False = none.
                     The run's summary lands in ``last_change.captions``.
        ingest_attachments: None/True (default) = an item's attachments go
                     through the files pipeline (documents, slides, text);
                     False = none. Summary in ``last_change.attachments``.
        ingest_media: also transcribe audio/video attachments (slow; default
                     False = deferred).

    Returns the managed_corpora row as a dict. Raises on failure, persisting
    status='error' with the message first.
    """
    from okuro.db import get_db

    config = dict(config or {})
    if url:
        detected = detect_source(url)
        source_type = source_type or detected["source_type"]
        config = {**detected["config"], **config}
    if not source_type:
        raise ValueError("pass either source_type + config, or url")

    full_config = _config_with_credentials(config, token_key, username)
    adapter = build_adapter(source_type, full_config)

    name = name or _default_name(source_type, full_config)
    ws = slugify(workspace)
    slug = corpus_id(ws, name)

    db = get_db()
    if db.fetchone("SELECT id FROM managed_corpora WHERE id = ?", (slug,)):
        raise ValueError(f"corpus '{slug}' already managed — use corpus_sync to update")
    if db.fetchone("SELECT id FROM managed_repos WHERE id = ?", (slug,)):
        raise ValueError(
            f"id '{slug}' is already a managed REPO — corpora and repos share the "
            f"project namespace, so pick a different name"
        )

    if adapter.materializes:
        dest = corpus_path(ws, name)
    else:
        if hasattr(adapter, "validate"):
            adapter.validate()
        dest = Path(full_config["path"]).expanduser().resolve()

    source_ref = _source_ref(source_type, full_config)
    db.execute(
        "INSERT INTO managed_corpora "
        "(id, source_type, source_ref, workspace, name, path, materialized, config, "
        " status, project_id, token_key, username) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)",
        (slug, source_type, source_ref, ws, name, str(dest),
         1 if adapter.materializes else 0,
         json.dumps(_redacted_config(full_config)), slug, token_key, username),
    )
    db.conn.commit()

    try:
        result = _run_sync(db, slug, adapter, dest, force=False, caption_images=caption_images,
                           ingest_attachments=ingest_attachments, ingest_media=ingest_media)
    except Exception as exc:
        _set_status(db, slug, "error", str(exc)[:2000])
        raise
    finally:
        _close(adapter)

    log.info("corpus %s ready: %s", slug, result)
    return get_corpus(slug)


def sync_corpus(corpus_id_or_slug: str, full: bool = False,
                caption_images: bool | None = None,
                estimate_captions: bool = False,
                ingest_attachments: bool | None = None,
                ingest_media: bool = False,
                estimate_attachments: bool = False) -> dict:
    """Re-enumerate the source and refresh only what changed.

    ``full=True`` re-fetches every item and forces a cortex re-index — needed
    after a chunking/embedding config change, which the per-item version token
    cannot see (it tracks the source, not our processing of it).

    ``caption_images`` captions the source's images (okuro.vision) within the
    per-sync cap: None = local engine only, True = also the cloud route,
    False = none. The summary lands in ``last_change.captions``.
    ``estimate_captions=True`` is the DRY RUN: the corpus row plus
    ``caption_estimate`` and ``dry_run: true`` — nothing fetched or written,
    no caption call, status untouched.

    ``ingest_attachments`` / ``ingest_media`` as in :func:`add_corpus`; the
    summary lands in ``last_change.attachments``. ``estimate_attachments=True``
    is the attachments DRY RUN (``attachment_estimate``): listings only, no
    download, no ingest. Both estimate flags may be combined in one call.
    """
    from okuro.db import get_db

    db = get_db()
    row = db.fetchone("SELECT * FROM managed_corpora WHERE id = ?", (corpus_id_or_slug,))
    if not row:
        raise ValueError(f"unknown managed corpus '{corpus_id_or_slug}'")
    rec = _row_to_dict(row)

    if estimate_captions or estimate_attachments:
        out = {**rec, "dry_run": True}
        if estimate_captions:
            out["caption_estimate"] = estimate_captions_for(
                rec["id"], full=full, caption_images=caption_images)
        if estimate_attachments:
            out["attachment_estimate"] = estimate_attachments_for(
                rec["id"], full=full, ingest_media=ingest_media)
        return out

    config = _config_with_credentials(rec["config"], rec["token_key"], rec["username"])
    adapter = build_adapter(rec["source_type"], config)
    dest = Path(rec["path"])

    if not adapter.materializes and not dest.exists():
        _set_status(db, rec["id"], "error", f"source folder missing: {dest}")
        raise RuntimeError(f"source folder missing: {dest}")

    try:
        result = _run_sync(db, rec["id"], adapter, dest, force=full,
                           caption_images=caption_images,
                           ingest_attachments=ingest_attachments, ingest_media=ingest_media)
    except Exception as exc:
        _set_status(db, rec["id"], "error", str(exc)[:2000])
        raise
    finally:
        _close(adapter)

    log.info("corpus %s synced: %s", rec["id"], result)
    return get_corpus(rec["id"])


def _run_sync(db, slug: str, adapter, dest: Path, force: bool,
              caption_images: bool | None = None,
              ingest_attachments: bool | None = None,
              ingest_media: bool = False) -> dict:
    """Shared add/sync body: enumerate → materialize → register → index."""
    from okuro.corpus.attachments import AttachmentRun, mark_removed_items
    from okuro.vision import CaptionRun

    from okuro.jobs import progress

    _set_status(db, slug, "fetching")
    refs = list(adapter.enumerate())
    progress.claim("items", len(refs))   # a corpus_sync job counts them; inline: no-op
    state = _state_dir(slug)
    prev = _read_manifest(state)

    # ONE caption budget for this sync, its estimate taken before any call.
    run = CaptionRun(enabled=caption_images is not False, explicit=caption_images is True,
                     project=slug)
    try:
        shas = _caption_estimate_shas(adapter, dest, refs, prev, state, force)
    except Exception as exc:  # noqa: BLE001 — an estimate never fails a sync
        log.warning("caption estimate for %s skipped: %s", slug, exc)
        shas = []
    if shas:
        run.set_estimate(shas)
    if hasattr(adapter, "captioner"):
        adapter.captioner = run

    # ONE attachment budget, its estimate taken before any download or ingest.
    att_run = AttachmentRun(slug, project=slug, source=adapter.source_type,
                            enabled=ingest_attachments is not False,
                            ingest_media=ingest_media, captioner=run)
    if att_run.enabled:
        try:
            att_run.estimate = _attachment_estimate(adapter, dest, refs, prev, force, att_run)
        except Exception as exc:  # noqa: BLE001 — an estimate never fails a sync
            log.warning("attachment estimate for %s skipped: %s", slug, exc)
        # Failed files whose reader changed are read again FIRST, so the items
        # below render the links that healed (an unchanged item is otherwise
        # never revisited).
        try:
            att_run.follow_failed()
        except Exception as exc:  # noqa: BLE001 — attachments never fail the corpus
            log.warning("failed-file re-read for %s skipped: %s", slug, exc)
            att_run.errors.append(f"failed-file re-read skipped: {str(exc)[:200]}")

    if adapter.materializes:
        manifest, change = _materialize(adapter, dest, refs, prev, force=force,
                                        attachments=att_run)
    else:
        # Nothing is copied. The delta is still computed so the caller learns
        # what moved, but cortex's own content hashing is the real gate for
        # what gets re-embedded.
        manifest = {r.key: {"version": r.version, "rel_path": r.key} for r in refs}
        change = {
            "added": len([k for k in manifest if k not in prev]),
            "updated": len([k for k, v in manifest.items()
                            if k in prev and prev[k].get("version") != v["version"]]),
            "unchanged": len([k for k, v in manifest.items()
                              if k in prev and prev[k].get("version") == v["version"]]),
            "removed": len([k for k in prev if k not in manifest]),
            "failed": 0,
        }
        progress.at("items", len(refs))

    _write_manifest(state, manifest, adapter.describe())
    item_count = len(manifest)

    caption_files = None
    if not adapter.materializes and hasattr(adapter, "enumerate_images"):
        from okuro.corpus.captions import caption_folder

        caption_files = caption_folder(adapter, state, run, force=force)
        _reclaim_paths(caption_files.pop("dropped"))

    if att_run.enabled:
        if adapter.materializes:
            # Items gone from the source: their attachments are marked removed
            # (files kept). Compared against the LISTING, not the manifest — an
            # item whose fetch failed is still in the source.
            live = {r.key for r in refs}
            att_run.counts["removed"] += mark_removed_items(
                slug, [k for k in prev if k not in live])
        elif hasattr(adapter, "enumerate_attachments"):
            try:
                att_run.process_tree(adapter.enumerate_attachments(), root_title=dest.name)
            except Exception as exc:  # noqa: BLE001 — attachments never fail the corpus
                log.warning("folder attachments for %s failed: %s", slug, exc)
                att_run.errors.append(f"attachment walk failed: {str(exc)[:200]}")

    _set_status(db, slug, "indexing")
    _register_project(db, slug, slug.split("__", 1)[-1], dest, _describe_ref(adapter))
    index_result = _index_cortex(
        dest, slug, force=force, extensions=getattr(adapter, "index_extensions", None)
    )
    change["cortex"] = index_result
    if caption_files is not None:
        from okuro.corpus.captions import captions_root

        root = captions_root(state)
        if root.exists():
            caption_files["cortex"] = _index_cortex(root, slug, force=force, extensions={".md"})
    if run.images or run.estimate or caption_files:
        change["captions"] = run.summary()
        if caption_files is not None:
            change["captions"]["caption_files"] = caption_files
    change["attachments"] = att_run.summary()
    if getattr(adapter, "attachments_delta", None):
        # token = attachment-only changes are seen; anything else = they need full=true
        change["attachments"]["attachments_delta"] = adapter.attachments_delta

    db.execute(
        "UPDATE managed_corpora SET status = 'ready', item_count = ?, "
        "last_synced_at = datetime('now'), last_change = ?, error = NULL, "
        "updated_at = datetime('now') WHERE id = ?",
        (item_count, json.dumps(change), slug),
    )
    db.conn.commit()
    return change


def remove_corpus(corpus_id_or_slug: str, delete_files: bool = False) -> dict:
    """Remove a corpus from the registry and deactivate its project.

    ``delete_files`` is honoured ONLY for materialized corpora living under the
    corpora root. A local_folder corpus points at the user's own directory, and
    deleting that is never okuro's call — the flag is refused there rather than
    silently ignored, so the caller learns their files are still present.
    """
    from okuro.db import get_db

    db = get_db()
    row = db.fetchone("SELECT * FROM managed_corpora WHERE id = ?", (corpus_id_or_slug,))
    if not row:
        raise ValueError(f"unknown managed corpus '{corpus_id_or_slug}'")
    rec = _row_to_dict(row)

    import shutil

    files_deleted = False
    if delete_files:
        if not rec["materialized"]:
            raise ValueError(
                f"refusing to delete files for '{rec['id']}': this corpus indexes your own "
                f"folder ({rec['path']}) in place. Remove without delete_files, then delete "
                f"the folder yourself if that is what you want."
            )
        from okuro.corpus.paths import corpora_root

        root = Path(rec["path"])
        if corpora_root() in root.parents and root.exists():
            shutil.rmtree(root, ignore_errors=True)
            files_deleted = True

    # Sync state is okuro's own bookkeeping, so it goes whenever the corpus is
    # deregistered — regardless of delete_files, which governs CONTENT only. A
    # surviving manifest would make a later re-add believe 363 pages are already
    # materialized and skip fetching every one of them.
    state = _state_dir(rec["id"])
    if not rec["materialized"]:
        # A folder corpus's caption docs live in okuro's state dir, not in the
        # user's folder: they go with the state, and so must their index rows
        # (the user-file rows stay — see below).
        from okuro.corpus.captions import caption_paths

        _reclaim_paths(caption_paths(state))
    shutil.rmtree(state, ignore_errors=True)

    # Deactivating the project stops FUTURE indexing; it does not retract what
    # is already indexed. Without this, a removed corpus keeps answering
    # cortex_search from rows whose files are gone. Only for materialized
    # corpora: a local_folder's files are the user's and still exist, so their
    # index entries stay valid until they deregister the path itself.
    reclaimed = {}
    if rec["materialized"]:
        reclaimed = _reclaim_project(rec["project_id"] or rec["id"])

    # Attachment links → removed. The FILES stay (never delete files); a re-add
    # under the same id finds the links and does not ingest them again.
    from okuro.corpus.attachments import remove_corpus_links

    rec["attachments_unlinked"] = remove_corpus_links(rec["id"])

    if rec["project_id"]:
        db.execute(
            "UPDATE projects SET active = 0, indexed = 0 WHERE id = ?",
            (rec["project_id"],),
        )
    db.execute("DELETE FROM managed_corpora WHERE id = ?", (rec["id"],))
    db.conn.commit()

    rec["status"] = "removed"
    rec["files_deleted"] = files_deleted
    rec["reclaimed"] = reclaimed
    return rec


def _reclaim_project(project: str) -> dict:
    """Tombstone every live cortex doc belonging to ``project``."""
    try:
        from okuro.cortex.reclaim import tombstone_and_purge
        from okuro.db import get_db

        db = get_db()
        paths = [
            r["file_path"]
            for r in db.fetchall(
                "SELECT DISTINCT file_path FROM cortex_docs "
                "WHERE project = ? AND deleted_at IS NULL",
                (project,),
            )
        ]
        stats = tombstone_and_purge(db, paths)
        log.info("corpus %s reclaimed from cortex: %s", project, stats)
        return stats
    except Exception as exc:  # noqa: BLE001 — index hygiene is never fatal
        log.warning("corpus reclaim for project %s skipped: %s", project, exc)
        return {"error": str(exc)[:200]}


def _caption_estimate_shas(adapter, dest: Path, refs: list, prev: dict, state: Path,
                           force: bool) -> list:
    """One entry per image this sync would caption: its sha256 when known
    (the manifest, or a read-only hash of a local file), None when not yet
    downloaded — so the estimate is an upper bound, never an under-count.

    Materializing adapter: the image attachments of every item this sync will
    FETCH (changed, missing, or owing captions); an attachment whose id and
    version the manifest already holds maps to its known sha256.
    """
    if not adapter.materializes:
        if not hasattr(adapter, "enumerate_images"):
            return []
        from okuro.corpus.captions import estimate_folder

        return estimate_folder(adapter, state, force=force)
    if not hasattr(adapter, "image_attachments"):
        return []
    known = {}
    for v in prev.values():
        for img in (v.get("captioning") or {}).get("images") or []:
            if img.get("sha256"):
                known[(img.get("attachment_id"), img.get("version"))] = img["sha256"]
    out: list = []
    for ref in refs:
        old = prev.get(ref.key)
        fresh = (not force and old is not None and old.get("version") == ref.version
                 and (dest / old.get("rel_path", "")).exists()
                 and not (old.get("captioning") or {}).get("pending"))
        if fresh:
            continue
        for att in adapter.image_attachments(ref.key):
            out.append(known.get((att["id"], att["version"])))
    return out


def estimate_captions_for(corpus_id_or_slug: str, full: bool = False,
                          caption_images: bool | None = None) -> dict:
    """Dry run of a sync's captioning: how many images, how many cached, how
    many would call a vision model, and who runs them (``where`` local = GPU
    time, cloud = money). Lists the source (and, for Confluence, the
    attachments of pages that changed); fetches no body, calls no model,
    writes nothing."""
    from okuro.db import get_db
    from okuro.vision import estimate

    db = get_db()
    row = db.fetchone("SELECT * FROM managed_corpora WHERE id = ?", (corpus_id_or_slug,))
    if not row:
        raise ValueError(f"unknown managed corpus '{corpus_id_or_slug}'")
    rec = _row_to_dict(row)
    config = _config_with_credentials(rec["config"], rec["token_key"], rec["username"])
    adapter = build_adapter(rec["source_type"], config)
    try:
        refs = list(adapter.enumerate())
        state = _state_dir(rec["id"])
        shas = _caption_estimate_shas(adapter, Path(rec["path"]), refs, _read_manifest(state),
                                      state, full)
    finally:
        _close(adapter)
    return estimate(shas, explicit=caption_images is True)


def _attachment_estimate(adapter, dest: Path, refs: list, prev: dict, force: bool,
                         att_run) -> dict:
    """What this sync would do with attachments — listings only, nothing
    downloaded or ingested (:func:`okuro.corpus.attachments.estimate`).

    Materializing adapter: the attachments of every item this sync will FETCH
    (changed, missing, owing captions or attachments). The listing is the
    adapter's cached one, so the fetch that follows reuses it — one listing per
    fetched page, zero for an unchanged one. Folder: the whole tree; a file
    whose token moved is hashed (read-only) to tell a no-op from a new file.
    """
    from okuro.corpus.attachments import _links, estimate
    from okuro.db import get_db
    from okuro.files.store import stale_failed

    db = get_db()
    links = _links(db, att_run.corpus_id)
    retries: dict[str, int] = {}
    # the namespace a sync writes its files into is the corpus slug (_run_sync:
    # project=slug) — not rec["project_id"], which estimate_attachments_for passes
    for r in stale_failed(att_run.corpus_id, media=att_run.ingest_media):
        retries[r["kind"]] = retries.get(r["kind"], 0) + 1
    if not adapter.materializes:
        if not hasattr(adapter, "enumerate_attachments"):
            return estimate([], ingest_media=att_run.ingest_media, cap=att_run.cap,
                        retries=retries)
        import hashlib

        def known(att) -> bool:
            try:
                sha = hashlib.sha256(att.download()).hexdigest()
            except Exception:  # noqa: BLE001 — unknown, counted as new
                return False
            return db.fetchone("SELECT 1 AS x FROM files WHERE sha256 = ? AND project = ?",
                               (sha, att_run.project)) is not None

        atts = adapter.enumerate_attachments()
        return estimate(((a, links.get(a.key)) for a in atts),
                        ingest_media=att_run.ingest_media, cap=att_run.cap, known_sha=known,
                        retries=retries)
    hook = getattr(adapter, "attachments", None)
    if hook is None:
        return estimate([], ingest_media=att_run.ingest_media, cap=att_run.cap,
                        retries=retries)
    pairs = []
    for ref in refs:
        old = prev.get(ref.key)
        fresh = (not force and old is not None and old.get("version") == ref.version
                 and (dest / old.get("rel_path", "")).exists()
                 and not _owes_captions(adapter, old)
                 and not att_run.owes(old.get("attachments")))
        if fresh:
            continue
        pairs.extend((a, links.get(a.key)) for a in hook(ref))
    return estimate(pairs, ingest_media=att_run.ingest_media, cap=att_run.cap,
                        retries=retries)


def estimate_attachments_for(corpus_id_or_slug: str, full: bool = False,
                             ingest_media: bool = False) -> dict:
    """Dry run of a sync's attachment ingest: counts by kind, bytes, new /
    cached / version bumps / unchanged / deferred, over the per-sync cap.
    Lists the source (for Confluence: the attachments of pages that changed);
    downloads nothing, ingests nothing, writes nothing."""
    from okuro.corpus.attachments import AttachmentRun
    from okuro.db import get_db

    db = get_db()
    row = db.fetchone("SELECT * FROM managed_corpora WHERE id = ?", (corpus_id_or_slug,))
    if not row:
        raise ValueError(f"unknown managed corpus '{corpus_id_or_slug}'")
    rec = _row_to_dict(row)
    config = _config_with_credentials(rec["config"], rec["token_key"], rec["username"])
    adapter = build_adapter(rec["source_type"], config)
    att_run = AttachmentRun(rec["id"], project=rec["project_id"] or rec["id"],
                            source=rec["source_type"], ingest_media=ingest_media)
    try:
        refs = list(adapter.enumerate()) if adapter.materializes else []
        state = _state_dir(rec["id"])
        est = _attachment_estimate(adapter, Path(rec["path"]), refs, _read_manifest(state),
                                   full, att_run)
        if getattr(adapter, "attachments_delta", None):
            est["attachments_delta"] = adapter.attachments_delta
        return est
    finally:
        _close(adapter)


def list_corpora(workspace: str | None = None) -> list[dict]:
    """List managed corpora, optionally filtered by workspace."""
    from okuro.db import get_db

    db = get_db()
    if workspace:
        rows = db.fetchall(
            "SELECT * FROM managed_corpora WHERE workspace = ? ORDER BY workspace, name",
            (slugify(workspace),),
        )
    else:
        rows = db.fetchall("SELECT * FROM managed_corpora ORDER BY workspace, name")
    return [_row_to_dict(r) for r in rows]


def get_corpus(corpus_id_or_slug: str) -> dict | None:
    """Fetch one managed corpus by id."""
    from okuro.db import get_db

    db = get_db()
    row = db.fetchone("SELECT * FROM managed_corpora WHERE id = ?", (corpus_id_or_slug,))
    return _row_to_dict(row) if row else None


# ── small helpers ────────────────────────────────────────────────────


def _default_name(source_type: str, config: dict) -> str:
    if source_type == "confluence":
        return config.get("space_key") or "confluence"
    if source_type == "local_folder":
        return Path(config["path"]).expanduser().resolve().name or "folder"
    return source_type


def _source_ref(source_type: str, config: dict) -> str:
    if source_type == "confluence":
        return f"{config.get('base_url', '').rstrip('/')}/spaces/{config.get('space_key', '')}"
    if source_type == "local_folder":
        return str(Path(config["path"]).expanduser().resolve())
    return source_type


def _describe_ref(adapter) -> str:
    d = adapter.describe()
    return d.get("base_url") or d.get("path") or adapter.source_type


def _redacted_config(config: dict) -> dict:
    """Config as persisted. token_key is a NAME and safe; a literal is not.

    Defence in depth: the API takes a keyring name, but a caller who passes a
    raw ``token``/``password`` key anyway must not have it written to the DB.
    """
    return {k: v for k, v in config.items() if k not in ("token", "password", "secret", "api_key")}


def _close(adapter) -> None:
    if hasattr(adapter, "close"):
        try:
            adapter.close()
        except Exception:  # noqa: BLE001 — teardown must never mask a real error
            pass
