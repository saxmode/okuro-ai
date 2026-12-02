# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The `pull` job kind (O6). A durable unit that downloads ONE catalog
#          id through okuro's existing pull path — better.pull_engine for a
#          multi-file engine offer, acquire.pull_model otherwise (no new pull
#          logic here) — optionally installs ComfyUI node packs through
#          comfy_nodes.install_custom_nodes ONLY with args.consent_nodes=true.
#          Before it starts (precheck, and again inside the unit) the request
#          budget (download_gb / disk_gb) is checked against the free space of
#          the destination store; a pull that does not fit is refused with the
#          reason. Result: bundle id(s), files, sha check. Running as a job it
#          writes bytes done / total to <job>.progress.json (jobs/progress.py).
# index: is_offer_id / normalize_args (ai_models.refs) | validate | installed_state / skip_installed (O9) |
#        named_file_gb (the named file(s) in the stored release manifest, read by
#        ai_models.sources.select — the resolver's own matcher) |
#        budget_of (named file > args > onboarding request > engine offer) |
#        destination_free | check_budget | find_offer | run / _pull |
#        _Progress / _tracker (bytes into <job>.progress.json)
# AGENT_HEADER_END -->
"""Pull job: catalog id -> bundle, inside the disk budget.

args::

    {"catalog_id": "huggingface:Org/Name",      # required
     "store": "ai-models",                      # optional: the destination store
     "file": "vae/x.safetensors",               # optional: ONE file of the repo (ai_models.refs:
                                                #   "<source>:<repo>:<file>" reads the same)
     "request_id": "...",                       # optional: onboarding request
     "modes": "depth,i23d",                     # optional: researched modes (bucket
                                                #   when the catalog says "unknown")
     "to": "/models/video/x",                   # optional: a folder the runtime reads (W8)
     "kind": "loras",                           # optional: the runtime model folder (W8)
     "budget": {"download_gb": 12, "disk_gb": 13.2},   # optional: overrides
     "nodes": ["https://github.com/..."],       # optional node packs
     "consent_nodes": true,                     # required when nodes are given
     "skip_installed": true,                    # O9: already here -> done, no download
     "max_bytes": 16106127360}                  # O3: the owner's Try permission, in bytes

``skip_installed`` (O9, the onboarding workflow): when discovery's
reconciliation already found the model on this machine (``model_discoveries``
``install_state = 'present'`` or status ``installed``), the job downloads
nothing and finishes done with ``skipped`` in its result — and the budget
precheck does not refuse it, since nothing will land on the disk. Node packs
are still installed (with consent): a model being here does not mean its
packs are.

Budget source, first that has a size: the named ``file`` itself (exact
name or glob) as the release manifest okuro stores lists it
(``model_release_files``) · ``args.budget`` · the onboarding request
(``model_onboarding_requests.budget``, by ``request_id`` or the open request
of the catalog id) · the engine offer's ``size_gb`` (x1.1 on disk, the same
factor :func:`okuro.ai_models.judgement.budget` uses; never for a named file —
an offer is a whole engine). No size known is a refusal too: the hot model
store runs near full, so a download of unknown size is not started blind.
"""

from __future__ import annotations

import functools
from pathlib import Path
from typing import Any, Callable, Optional

from okuro.units import from_gib, gb_in, gb_of, is_legacy

#: disk_gb when only the download size is known (judgement.budget's factor)
DISK_FACTOR = 1.1


#: Why a pull with node packs refuses without consent for them.
NODES_NEED_CONSENT = ("node packs are installed only with args.consent_nodes=true "
                      "(third-party code goes into okuro's ComfyUI)")


def is_offer_id(catalog_id) -> bool:
    """An engine offer's id (``better``: ``<ability>:<...>``, e.g.
    ``film:northwind``) — pulled through ``better.pull_engine``, not a model
    reference."""
    from okuro.ai_models.better import _CAP_OF

    head, sep, _ = str(catalog_id or "").partition(":")
    return bool(sep) and head in _CAP_OF


def normalize_args(args: dict) -> dict:
    """The args with ``catalog_id`` / ``file`` in the ONE reference grammar's
    canonical shape (``ai_models.refs``): the repo in the catalog id, one file
    of it in ``file``. An engine offer id is kept as it is. Raises ValueError
    (``InvalidModelRef``)."""
    from okuro.ai_models.refs import normalize_pull_args

    if is_offer_id((args or {}).get("catalog_id")):
        return dict(args)
    return normalize_pull_args(args)


def validate(args: dict) -> None:
    cid = args.get("catalog_id")
    if not isinstance(cid, str) or not cid.strip():
        raise ValueError("pull needs args.catalog_id (a catalog id, e.g. huggingface:Org/Name)")
    normalize_args(args)                  # the reference must read in the one grammar
    nodes = args.get("nodes")
    if nodes is not None:
        if not isinstance(nodes, list) or not all(isinstance(n, str) and n for n in nodes):
            raise ValueError("args.nodes must be a list of git URLs")
        if nodes and args.get("consent_nodes") is not True:
            raise ValueError(NODES_NEED_CONSENT)
    b = args.get("budget")
    if b is not None and not isinstance(b, dict):
        raise ValueError("args.budget must be an object {download_gb, disk_gb}")
    if args.get("skip_installed") not in (None, True, False):
        raise ValueError("args.skip_installed is true or false")
    mb = args.get("max_bytes")
    if mb is not None and (isinstance(mb, bool) or not isinstance(mb, int) or mb <= 0):
        raise ValueError("args.max_bytes is a whole number of bytes above 0")


# ---- already here (O9) ---------------------------------------------------------

def installed_state(catalog_id: str, db: Any = None) -> Optional[str]:
    """Why ``catalog_id`` counts as installed (a plain sentence), else None.
    Reads what discovery's reconciliation (D1a, migration 173) recorded."""
    if db is None:
        from okuro.db import get_db

        db = get_db()
    try:
        row = db.fetchone("SELECT install_state, status FROM model_discoveries "
                          "WHERE catalog_id = ?", (catalog_id,))
    except Exception:  # noqa: BLE001 — table / column predates 173
        return None
    if not row:
        return None
    if row["install_state"] == "present":
        return f"{catalog_id} is already installed (install_state present)"
    if row["status"] == "installed" and row["install_state"] not in ("gone", "absent"):
        return f"{catalog_id} is already installed (status installed)"
    return None


def _skip_reason(args: dict, installed_fn: Optional[Callable[[str], Optional[str]]] = None
                 ) -> Optional[str]:
    if args.get("skip_installed") is not True:
        return None
    return (installed_fn or installed_state)(args["catalog_id"])


# ---- budget ------------------------------------------------------------------

def _num(v) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f > 0 else None


def _request_budget(catalog_id: str, request_id: Optional[str], db: Any = None) -> Optional[dict]:
    """``budget`` of the onboarding request (by id, else the open one)."""
    from okuro.ai_models import judgement as J

    if db is None:
        from okuro.db import get_db

        db = get_db()
    try:
        if request_id:
            row = db.fetchone("SELECT * FROM model_onboarding_requests WHERE id = ?", (request_id,))
            req = J._request_shape(dict(row)) if row else None
        else:
            req = J._open_request(db, catalog_id)
    except Exception:  # noqa: BLE001 — table predates 179: no request budget
        return None
    return (req or {}).get("budget") or None


def find_offer(catalog_id: str, root: Optional[Path] = None) -> Optional[dict]:
    """The better.py engine offer for this id (its id, or its ref — an
    offer names its repo as a BARE repo id, the grammar of the source a bare
    id names: ``ai_models.sources.BARE``)."""
    from okuro.ai_models import better as B
    from okuro.ai_models import sources as S

    src = S.source_of(catalog_id)
    bare = (catalog_id.split(":", 1)[1] if src is not None and src is S.adapter(S.BARE)
            else catalog_id)
    for o in B.load_state(root)["offers"].values():
        if o.get("id") == catalog_id or (o.get("ref") and o.get("ref") in (catalog_id, bare)):
            return o
    return None


def named_file_gb(catalog_id: str, file: Optional[str], db: Any = None) -> Optional[float]:
    """Decimal GB of the file(s) a pull names, summed from the release
    manifest okuro stores (``model_release_files``, the source's own
    listing) — read by THE matcher the resolver reads it with
    (``ai_models.sources.select``), so the size asked about is the size of
    exactly the files the download fetches. None when the reference names no
    stored file (or names several that would land on one path — the resolver
    refuses those): then the budgets decide, never a guess.

    Read from the store only (no network): this runs on every feed render.
    The manifest's age is not checked — a size is what the source listed, and
    the byte cap at the download counts the real bytes anyway (O3 = C)."""
    from okuro.ai_models import sources as S

    src = S.source_of(catalog_id)
    if not catalog_id or not file or src is None:
        return None
    if db is None:
        from okuro.db import get_db

        db = get_db()
    try:
        rows = db.fetchall("SELECT path, size_bytes FROM model_release_files "
                           "WHERE catalog_id = ?", (catalog_id,))
    except Exception:  # noqa: BLE001 — table predates 173 / no store: unknown
        return None
    try:
        picked = S.select([(str(r["path"]), int(r["size_bytes"] or 0)) for r in rows],
                          file, src.name)
    except S.FileRefError:
        return None
    total = sum(int(f.size or 0) for f in picked)
    return gb_of(total) if total > 0 else None


def budget_of(args: dict, *, request_fn: Optional[Callable[..., Optional[dict]]] = None,
              offer_fn: Optional[Callable[[str], Optional[dict]]] = None,
              file_fn: Optional[Callable[[str, str], Optional[float]]] = None) -> dict:
    """``{download_gb, disk_gb, source}`` in decimal GB (okuro.units) — sizes
    may be None (unknown). A pull that NAMES its file(s) is sized by them
    (:func:`named_file_gb`) before any budget: a request budget is the whole
    repo (MEASURED 2026-10-15: 63.22 GB for one 7.03 GB file of a five-quant
    repo). ``args.budget`` is the planner's, in GB as the source states them
    (decimal); a request budget or an offer size okuro computed before
    2026-10-12 counted 1024**3 bytes and is read so."""
    cid, file = _ref(args)
    if file:
        gb = (file_fn or named_file_gb)(cid, file)
        if gb:
            return _shape({"download_gb": round(gb, 2)}, f"release manifest: {file}")
    b = args.get("budget") or {}
    if _num(b.get("download_gb")) or _num(b.get("disk_gb")):
        return _shape(b, "args.budget")
    req = (request_fn or _request_budget)(cid, args.get("request_id"))
    if req and (_num(req.get("download_gb")) or _num(req.get("disk_gb"))):
        return _shape(req, "onboarding request budget", legacy=is_legacy(req))
    # an engine offer's size is the whole engine — never the size of one file
    offer = None if file else (offer_fn or find_offer)(cid)
    if offer and _num(offer.get("size_gb")):
        return _shape({"download_gb": gb_in(offer, "size_gb")}, "engine offer size")
    return {"download_gb": None, "disk_gb": None, "source": None}


def _ref(args: dict) -> tuple[str, Optional[str]]:
    """``(catalog id of the repo, file | None)`` — the one grammar; an
    unreadable reference is read as written (validate refuses it)."""
    try:
        a = normalize_args(args)
    except ValueError:
        return str(args.get("catalog_id") or ""), (args.get("file") or None)
    return a["catalog_id"], a.get("file")


def _shape(b: dict, source: str, *, legacy: bool = False) -> dict:
    dl, disk = _num(b.get("download_gb")), _num(b.get("disk_gb"))
    if legacy:
        dl = round(from_gib(dl), 2) if dl else dl
        disk = round(from_gib(disk), 2) if disk else disk
    if disk is None and dl is not None:
        disk = round(dl * DISK_FACTOR, 2)
    return {"download_gb": dl, "disk_gb": disk, "source": source}


def destination_free(store: Optional[str] = None) -> tuple[Optional[str], Optional[float], str]:
    """``(store name, free GB, why)`` of the store a pull lands in — the SAME
    rule pull_model uses (acquire.pick_store), measured now."""
    from okuro.ai_models.acquire import pick_store

    s, why = pick_store(store)
    if s is None:
        return None, None, why
    free = s.free()[0]                    # the storage pages' 1024**3 GB ...
    return s.name, (round(from_gib(free), 1) if free is not None else None), why  # ... in decimal


def check_budget(args: dict, *, budget_fn: Optional[Callable[[dict], dict]] = None,
                 free_fn: Optional[Callable[[Optional[str]], tuple]] = None) -> Optional[str]:
    """None when the pull fits; otherwise the refusal reason (plain words)."""
    if _skip_reason(args):
        return None                       # nothing will be downloaded
    b = (budget_fn or budget_of)(args)
    name, free, why = (free_fn or destination_free)(args.get("store"))
    need = b.get("disk_gb") or b.get("download_gb")
    if name is None:
        return f"no destination store: {why}"
    if not need:
        return (f"the size of {args['catalog_id']} is unknown (no args.budget, no onboarding "
                f"request budget, no offer size) — a download of unknown size is not started "
                f"on {name}")
    if free is None:
        return f"free space on the {name} store could not be read"
    if need > free:
        from okuro.ai_models.space import fit_text

        return (f"{fit_text(need, free)} ({b['source']}: download {b.get('download_gb')} GB, "
                f"{need} GB on disk; {name} store has {free:.1f} GB free)")
    return None


# ---- the result ----------------------------------------------------------------

def bundles_of(result: Optional[dict]) -> list[str]:
    """The bundle ids a pull job's result names — ``bundles``, the list
    :func:`run` writes. The one reader of that field: the onboarding audit
    once read a ``bundle.id`` no pull job writes (MEASURED 2026-10-15, check l
    found no bundle in a run whose bundle was activated)."""
    return [str(b) for b in (result or {}).get("bundles") or [] if b]


# ---- run ---------------------------------------------------------------------

def _digest(path: Path) -> Optional[str]:
    from okuro.ai_models.better import _sha256

    try:
        return _sha256(path)
    except OSError:
        return None


def run(args: dict, *, job_id: str = "", check_fn: Optional[Callable[[dict], Optional[str]]] = None,
        offer_fn: Optional[Callable[[str], Optional[dict]]] = None,
        pull_model_fn: Optional[Callable[..., dict]] = None,
        pull_engine_fn: Optional[Callable[..., dict]] = None,
        install_nodes_fn: Optional[Callable[..., dict]] = None,
        digest_fn: Optional[Callable[[Path], Optional[str]]] = None,
        root: Optional[Path] = None,
        installed_fn: Optional[Callable[[str], Optional[str]]] = None) -> tuple[int, dict]:
    """Inside the unit. ``(exit code, result)``.

    ``args.max_bytes`` (O3 = C — set by ``job_step.start`` when the pull runs
    under the owner's Try permission): ONE ``ByteCap`` for every file of the
    pull. Listed files past it download nothing; bytes past it stop the
    transfer (partial kept). Either ends ``EXIT_OVER_CAP`` with
    ``over_cap = {written_bytes, cap_bytes, needed_bytes}``."""
    from okuro.jobs.kinds import EXIT_OVER_CAP, EXIT_REFUSED

    args = normalize_args(args)           # the repo in catalog_id, the file in file
    cid = args["catalog_id"]
    skipped = _skip_reason(args, installed_fn)
    if skipped:
        out: dict = {"catalog_id": cid, "skipped": skipped, "bundles": [], "files": [],
                     "sha": {}}
        if args.get("nodes"):
            out["nodes"] = _install_nodes(args, install_nodes_fn)
        out["summary"] = f"nothing pulled: {skipped}"
        return 0, out
    why = (check_fn or check_budget)(args)
    if why:
        # the disk may have filled since the precheck (another pull, a render)
        return EXIT_REFUSED, {"catalog_id": cid, "refused": why, "summary": f"refused: {why}"}
    if pull_model_fn is None:
        from okuro.ai_models.acquire import pull_model as pull_model_fn
    store = args.get("store")
    pull_fn = functools.partial(pull_model_fn, store=store) if store else pull_model_fn
    # A pull of ONE file is that file, never the whole engine an offer lists.
    offer = None if args.get("file") else (offer_fn or find_offer)(cid)
    out: dict = {"catalog_id": cid, "store": store, "bundles": [], "files": [], "sha": {}}
    tracker = _tracker(job_id, args, offer)
    if tracker is not None:
        unwatched = pull_fn

        def pull_fn(ref, **kw):  # noqa: F811 — the same pull, its bytes into the progress file
            return unwatched(ref, progress_cb=tracker.callback(), **kw)
    rc = 1
    try:
        rc, out = _pull(args, out, pull_fn, offer, pull_engine_fn=pull_engine_fn,
                        digest_fn=digest_fn, root=root, install_nodes_fn=install_nodes_fn)
    finally:
        if tracker is not None:
            tracker.finish(ok=rc == 0)
    return rc, out


def _pull(args: dict, out: dict, pull_fn: Callable[..., dict], offer: Optional[dict], *,
          pull_engine_fn, digest_fn, root, install_nodes_fn) -> tuple[int, dict]:
    """The download itself (``run`` after the skip / budget checks)."""
    from okuro.jobs.kinds import EXIT_OVER_CAP

    cid = args["catalog_id"]
    cap = None
    over: dict = {}
    if args.get("max_bytes"):
        from okuro.ai_models.byte_cap import ByteCap

        cap = ByteCap(int(args["max_bytes"]))
        listed = [int(f.get("bytes") or 0) for f in (offer or {}).get("files") or []]
        if listed and all(listed) and sum(listed) > cap.cap_bytes:
            over = {"written_bytes": 0, "cap_bytes": cap.cap_bytes, "needed_bytes": sum(listed),
                    "passed": False}
            return EXIT_OVER_CAP, _over_cap_result(out, over)
        uncapped = pull_fn

        def pull_fn(ref, **kw):  # noqa: F811 — the same pull, through the one cap
            r = uncapped(ref, byte_cap=cap, **kw) or {}
            if r.get("state") == "over_cap":
                over.update(r.get("over_cap") or {})
            return r
    if offer and offer.get("files"):
        if pull_engine_fn is None:
            from okuro.ai_models.better import pull_engine as pull_engine_fn
        if root is None:
            from okuro.ai_models.bundle import bundles_root

            root = bundles_root()
        # pull_engine assembles the engine's ONE bundle from its files: the
        # per-file pulls download and register only (no per-file orphan, M2)
        engine_fn = functools.partial(pull_fn, make_bundle=False)
        res = pull_engine_fn(offer, pull_fn=engine_fn, root=root) or {}
        if over:
            return EXIT_OVER_CAP, _over_cap_result(out, over)
        out["path"] = "better.pull_engine"
        out["files"] = [f["file"] for f in offer["files"]]
        # the owner's summary says how much landed (job_step.user_summary)
        out["bytes"] = sum(int(f.get("bytes") or 0) for f in offer["files"]) or None
        if res.get("error"):
            out.update(error=res["error"], summary=f"pull failed: {res['error']}")
            return 1, out
        # pull_engine refuses any file whose size / sha256 differs from the source
        out["sha"] = {f["file"]: ("verified against the source" if f.get("sha256")
                                  else "the source publishes no sha256")
                      for f in offer["files"]}
    else:
        modes = args.get("modes") or []
        if isinstance(modes, str):
            modes = [m.strip() for m in modes.split(",") if m.strip()]
        hint = {"modes": modes} if modes else {}
        # P1b: where the file goes (a runtime folder: `to` / `kind`, W8) and
        # the ONE bundle every file of the onboarding request joins (M2)
        hint.update({k: args[k] for k in ("to", "kind", "request_id") if args.get(k)})
        res = pull_fn(cid, file=args.get("file"), **hint) or {}
        if over:
            return EXIT_OVER_CAP, _over_cap_result(out, over)
        out["path"] = "acquire.pull_model"
        out["state"] = res.get("state")
        if not res.get("ok"):
            reason = res.get("reason") or res.get("state") or "download failed"
            out.update(error=reason, summary=f"pull failed: {reason}")
            if res.get("integrity"):
                # a file that failed its source's digest: the record says
                # which, and where it is kept for inspection
                out["sha"] = _sha_record(res["integrity"])
                out["kept"] = [r["kept"] for r in res["integrity"] if r.get("kept")]
            if res.get("error_class"):
                # the resolver's TYPED verdict (a bad reference is permanent);
                # work.main keeps it instead of reading the text
                out.update(error_class=res["error_class"],
                           error_cause=str(res.get("error_cause") or ""),
                           error_reason=str(res.get("error_reason") or reason))
            return 1, out
        dest = Path((res.get("destination") or {}).get("path") or ".")
        # b6 (A6a, acquire 29d0cc8cc): each downloaded row says where THIS
        # pull's file landed, relative to dest — its path names it; two shards
        # of one base name in two folders are two files. A row without a path
        # (an acquire from before b6) is named by its base name, as before.
        out["files"] = [str(f.get("path") or f["name"]) for f in res.get("downloaded") or []]
        out["dest"] = str(dest)
        # where this pull's files are, relative to dest (the source keeps its
        # own folders: a Hugging Face repo path) — the audit and the digest
        # read them there, never at dest/<base name>
        landed = [str(n) for n in res.get("landed_names") or []]
        if landed:
            out["landed"] = landed
        out["bytes"] = _landed_bytes(dest, res.get("downloaded") or [], args.get("file"),
                                     names=res.get("landed_names"))
        # pull_model verified every resolved file against the digest its
        # source publishes (acquire.verify_landed): its verdict and reason
        # are the record. A file it could not verify (no published digest,
        # or not one of the resolved files) gets the digest of what landed,
        # so a later check has a reference.
        dg = digest_fn or _digest
        at = {Path(r).name: dest / r for r in landed}
        checked = _sha_record(res.get("integrity") or [], dest=dest)
        # a base name some record holds under a folder path is that file's,
        # never a same-named file's in another folder
        pathed = {Path(k).name for k in checked if "/" in k}
        out["sha"] = {}
        for n in out["files"]:
            base = Path(n).name
            row = checked.get(n) or (checked.get(base) if n == base or base not in pathed
                                     else None)
            row = dict(row or {"sha256": None, "source_sha256": None, "verified": False,
                               "why": "no source digest was checked for this file"})
            if not row.get("sha256"):
                row["sha256"] = dg(dest / n if n != base else at.get(n, dest / n))
                row["why"] = f"{row['why']} — digest of what landed recorded"
            out["sha"][n] = row
    bid = ((res.get("bundle") or {}).get("id"))
    if bid:
        out["bundles"].append(bid)
    if args.get("nodes"):
        out["nodes"] = _install_nodes(args, install_nodes_fn)
    out["summary"] = (f"{cid} pulled via {out['path']}: bundle {', '.join(out['bundles']) or 'none'}, "
                      f"{len(out['files'])} file(s)")
    return 0, out


class _Progress:
    """Bytes of THIS pull for the job's progress file (okuro.jobs.progress).

    acquire.pull_model's ``progress_cb`` reports the size of the whole
    destination dir (~1x/s). That dir can already hold files of the same model
    (an engine's earlier file, another step's pull of the same repo), so each
    call counts from its own first reading; the job's bytes are the finished
    calls plus the running one. A resumed partial file is in that first
    reading, so it is not counted again."""

    def __init__(self, file, total: Optional[int], *, one_call: bool):
        self.file, self.total, self.one_call = file, total, one_call
        self.before = 0
        self._base: Optional[int] = None
        self._cur = 0
        self._call_total: Optional[int] = None

    def callback(self) -> Callable[[dict], None]:
        self.before += self._cur
        self._base, self._cur = None, 0

        def cb(p: dict) -> None:
            dl = int(p.get("downloaded_bytes") or 0)
            if self._base is None:
                self._base = dl
            self._cur = max(0, dl - self._base)
            if self.one_call:
                self._call_total = int(p.get("total_bytes") or 0) or None
            self._write()
        return cb

    def _total(self) -> Optional[int]:
        return self.total or self._call_total

    def _write(self, *, done: Optional[int] = None, force: bool = False) -> None:
        total = self._total()
        n = self.before + self._cur if done is None else done
        self.file.update(min(n, total) if total else n, total, force=force)

    def finish(self, *, ok: bool) -> None:
        """The last figure, always written once bytes moved: a done pull has
        all its bytes. A pull that never reached the transfer writes none."""
        if self._base is None and not self.before:
            return
        total = self._total()
        self._write(done=total if ok and total else None, force=True)


def _tracker(job_id: str, args: dict, offer: Optional[dict]) -> Optional[_Progress]:
    """The progress writer of a pull running as a job (None outside a job)."""
    if not job_id or job_id == "local":
        return None
    from okuro.jobs.progress import ProgressFile

    files = (offer or {}).get("files") or []
    listed = [int(f.get("bytes") or 0) for f in files]
    total = sum(listed) if listed and all(listed) else None
    cid = args["catalog_id"]
    if args.get("file"):
        label = Path(str(args["file"])).name
    elif offer and offer.get("name"):
        label = str(offer["name"])
    else:
        label = cid.split(":", 1)[-1].rsplit("/", 1)[-1]
    return _Progress(ProgressFile(job_id, unit="bytes", label=label), total,
                     one_call=not files)


def _sha_record(integrity: list, *, dest: Optional[Path] = None) -> dict:
    """pull_model's integrity rows keyed the way the job result names its
    files: ``{sha256, source_sha256, verified, why}`` under the base name and,
    with ``dest``, also under the path relative to it (b6: a file is named by
    where it landed, so two shards of one base name keep their own rows)."""
    out = {}
    for r in integrity or []:
        local = Path(str(r.get("local") or r.get("ref") or ""))
        rec = {k: r.get(k) for k in ("sha256", "source_sha256", "verified", "why")}
        if local.name:
            out[local.name] = rec
        if dest is not None and local.is_absolute():
            try:
                out[local.relative_to(dest).as_posix()] = rec
            except ValueError:
                pass
    return out


def _over_cap_result(out: dict, over: dict) -> dict:
    gb = lambda b: f"{gb_of(b):.1f} GB"  # noqa: E731 — decimal GB (okuro.units)
    need = over.get("needed_bytes")
    out.update(over_cap=dict(over), summary=(
        f"stopped: the download is bigger than you allowed ({gb(over['cap_bytes'])})"
        + (f" — it needs {gb(need)}" if need else " — its full size is unknown")
        + f"; {gb(over.get('written_bytes') or 0)} written and kept"))
    return out


def _landed_bytes(dest: Path, downloaded: list, file: Optional[str] = None, *,
                  names: Optional[list] = None) -> Optional[int]:
    """Total size of what a pull landed in ``dest`` — None when nothing could
    be read (a summary line, never a reason to fail the pull).

    ``downloaded`` is pull_model's list: every file in the folder by its BASE
    name, with ``size_bytes``. A file may sit in a subfolder
    (``text_encoders/…``), so a size it lacks is found under ``dest``, never
    at ``dest/<name>``. A pull of named files counts those files only — the
    folder also holds the model's other files from other steps. ``names`` is
    pull_model's ``landed_names`` (where the resolved files land, by the
    source's own rule); without it a named ``file`` counts its base name."""
    want = ({Path(str(n)).name for n in names} if names
            else {Path(str(file)).name} if file else None)
    total = 0
    for row in downloaded:
        name = str((row or {}).get("name") or "")
        if not name or (want and name not in want):
            continue
        n = int((row or {}).get("size_bytes") or 0)
        if not n:
            hit = next((p for p in (dest / name, *dest.rglob(name)) if p.is_file()), None)
            try:
                n = hit.stat().st_size if hit else 0
            except OSError:
                n = 0
        total += n
    return total or None


def _install_nodes(args: dict, install_nodes_fn=None):
    if install_nodes_fn is None:
        from okuro.inference.comfy_nodes import install_custom_nodes as install_nodes_fn
    try:
        return install_nodes_fn(list(args["nodes"]), consent=args.get("consent_nodes") is True)
    except Exception as exc:  # noqa: BLE001 — the model is in; say what the nodes did
        return {"error": str(exc)}


__all__ = ["DISK_FACTOR", "installed_state", "budget_of", "check_budget", "destination_free", "find_offer",
           "is_offer_id", "named_file_gb", "normalize_args", "run", "validate"]
