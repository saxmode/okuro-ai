# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Discovery v2 D2c — an installed unit is classified from its OWN
#          source repo whenever that repo is knowable from disk, not only when
#          discovery happened to fetch it. Derives the repo (with provenance +
#          confidence), reads the release METADATA through a max-age cache
#          (never weights, bounded new fetches per run, fail-soft offline) and
#          runs the D2 classifier rungs 1-3 over it.
# index:
#   PROVENANCE                        (how a repo was derived → its confidence)
#   class SourceRef
#   def hf_repo_from_path             (models--Org--Name, any store)
#   def local_dir_ledger              (.cache/huggingface/download/*.metadata)
#   def gguf_repo_refs                (general.source / base_model.N repo_url)
#   def card_base_refs | def config_name_ref
#   class SourceResolver              (per-pass: indexes, cache, budget, claims)
#   def trim_hf | def trim_civitai | def fetch_record
# AGENT_HEADER_END -->
"""Which repo did these weights come from — and what does that repo say?

D2b gave a store unit modes from four kinds of evidence; the first was the
release reconcile had matched it to (``model_discoveries.install_unit``). A
unit whose repo discovery never fetched — LatentSync-1.6 in a local-dir
download, faster-whisper in an HF cache with no README — stayed ``unknown``
although its repo is written on disk. That is the class this closes: *a unit
whose own source repo is knowable is classified whether or not discovery saw
the repo*.

**Deriving the repo.** First match is not enough — every derivation is kept,
best first, with the confidence the derivation itself deserves:

=====================  ================================================  =====
provenance             evidence on disk                                  conf
=====================  ================================================  =====
hf-cache               a path part ``models--Org--Name`` (any store,     0.95
                       observe hf-cache, raid, okuro hub)
hf-local-dir-sha       a ``huggingface_hub`` local-dir ledger file's     0.95
                       etag (= LFS sha256) equals a cached release file
hf-local-dir-commit    the ledger's commit sha is a ref / snapshot of    0.90
                       an HF cache on this computer
bundle                 a bundle.json ``source.catalog_id`` whose         0.85
                       ``store_path`` IS the unit (0.75 when inside it)
gguf-source            GGUF ``general.source.repo_url`` / ``.url``       0.85
gguf-base              GGUF ``general.base_model.N.repo_url``            0.75
card-base              README front-matter ``base_model`` (the unit is   0.60
                       a derivative of it)
config-name            config.json ``_name_or_path`` = ``Org/Name``      0.60
=====================  ================================================  =====

README body links are NOT read: a card links its paper, its base, its
competitors and its quantisers alike, so a link names no source.

**Classifying.** The repo's record comes from, in order: the discovery row
for it (already classified, no read), the ``model_release_meta`` cache
(``MAX_AGE_DAYS``), the network — at most ``budget`` new repos per pass,
tokens via :mod:`credentials` only, any failure = no claim this run. The D2
classifier runs rungs 1-3 (templates from the cached feed index, Civitai
baseModel, HF pipeline_tag/tags; base inheritance from cache only). Each claim
becomes ``repo:<catalog_id>|<source>`` capped at the provenance confidence.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Optional

from . import mode_classifier as C

log = logging.getLogger("okuro.ai_models.unit_source")

PROVENANCE: dict[str, float] = {
    "hf-cache": 0.95,
    "hf-local-dir-sha": 0.95,
    "hf-local-dir-commit": 0.90,
    "bundle": 0.85,
    "bundle-inside": 0.75,
    "gguf-source": 0.85,
    "gguf-base": 0.75,
    "card-base": 0.60,
    "config-name": 0.60,
}

#: A cached record is re-read after this long; a failed read after a day.
MAX_AGE_DAYS = 7
FAIL_MAX_AGE_DAYS = 1
#: New repos read from the network per pass. Cached ones are free.
DEFAULT_BUDGET = 20

#: The fields the classifier reads (+ siblings so the same response refreshes
#: the reconcile manifest cache). ``expand`` replaces the default field set.
HF_META_EXPAND = ("pipeline_tag", "tags", "cardData", "library_name", "sha",
                  "gated", "siblings")

_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]*/[A-Za-z0-9][A-Za-z0-9_.\-]*$")
_HF_URL_RE = re.compile(
    r"^https?://(?:www\.)?(?:huggingface\.co|hf\.co)/(?!datasets/|spaces/)"
    r"([A-Za-z0-9][\w.\-]*/[A-Za-z0-9][\w.\-]*)")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")


@dataclass(frozen=True)
class SourceRef:
    catalog_id: str          # huggingface:<org>/<name> | civitai:<id>
    provenance: str
    confidence: float
    evidence: str = ""

    def to_dict(self) -> dict:
        return {"catalog_id": self.catalog_id, "provenance": self.provenance,
                "confidence": self.confidence, "evidence": self.evidence}


def _ref(cid: str, prov: str, evidence: str) -> SourceRef:
    return SourceRef(cid, prov, PROVENANCE[prov], evidence)


def valid_repo(repo: Any) -> bool:
    return isinstance(repo, str) and bool(_REPO_RE.match(repo)) and ".." not in repo


def repo_from_url(url: Any) -> Optional[str]:
    m = _HF_URL_RE.match(str(url or "").strip())
    if not m:
        return None
    repo = m.group(1).removesuffix(".git")
    return repo if valid_repo(repo) else None


# --- derivations ---------------------------------------------------------------------


def hf_repo_from_path(rel_path: str) -> Optional[str]:
    """``Org/Name`` from an HF-cache dir anywhere in the path. HF forbids
    ``--`` in org and repo names, so the split is exact."""
    for part in str(rel_path or "").replace("\\", "/").split("/"):
        if part.startswith("models--"):
            bits = part.split("--")
            if len(bits) == 3 and valid_repo(f"{bits[1]}/{bits[2]}"):
                return f"{bits[1]}/{bits[2]}"
    return None


def hf_cache_commits(cache_dir: str) -> set[str]:
    """Every commit an HF cache dir names: refs/* contents + snapshot dirs."""
    out: set[str] = set()
    refs = os.path.join(cache_dir, "refs")
    try:
        for root, _dirs, files in os.walk(refs):
            for f in files:
                try:
                    with open(os.path.join(root, f), encoding="utf-8") as fh:
                        c = fh.read(64).strip()
                except OSError:
                    continue
                if _COMMIT_RE.match(c):
                    out.add(c)
    except OSError:
        pass
    try:
        out |= {d for d in os.listdir(os.path.join(cache_dir, "snapshots"))
                if _COMMIT_RE.match(d)}
    except OSError:
        pass
    return out


#: Ledger files read per unit (a local-dir download writes one per file).
MAX_LEDGER_FILES = 200


def local_dir_ledger(abs_path: str) -> list[tuple[str, str, str]]:
    """``(file, commit, etag)`` from a ``huggingface_hub`` local-dir download
    ledger (``<dir>/.cache/huggingface/download/<file>.metadata``: line 1 the
    commit, line 2 the etag — the LFS sha256 for weight files). A FILE unit
    reads only its own entry; a bucket dir's other downloads are not it."""
    if os.path.isdir(abs_path):
        base, only = abs_path, None
    else:
        base, only = os.path.dirname(abs_path), os.path.basename(abs_path) + ".metadata"
    led = os.path.join(base, ".cache", "huggingface", "download")
    if not os.path.isdir(led):
        return []
    out: list[tuple[str, str, str]] = []
    for root, _dirs, files in os.walk(led):
        for f in sorted(files):
            if not f.endswith(".metadata") or (only and f != only):
                continue
            try:
                with open(os.path.join(root, f), encoding="utf-8") as fh:
                    lines = fh.read(4096).splitlines()
            except OSError:
                continue
            if len(lines) >= 2 and _COMMIT_RE.match(lines[0].strip()):
                rel = os.path.relpath(os.path.join(root, f[:-len(".metadata")]), led)
                out.append((rel, lines[0].strip(), lines[1].strip().strip('"')))
            if len(out) >= MAX_LEDGER_FILES:
                return out
    return out


def gguf_repo_refs(kv: Optional[dict], where: str = "") -> list[SourceRef]:
    """Repos a GGUF header names: its own source, then its base model(s)."""
    if not kv:
        return []
    out: list[SourceRef] = []
    for key in ("general.source.repo_url", "general.source.url"):
        repo = repo_from_url(kv.get(key))
        if repo:
            out.append(_ref(f"huggingface:{repo}", "gguf-source", f"{where}{key}"))
    repo = kv.get("general.source.huggingface.repository")
    if valid_repo(repo):
        out.append(_ref(f"huggingface:{repo}", "gguf-source",
                        f"{where}general.source.huggingface.repository"))
    try:
        n = int(kv.get("general.base_model.count") or 0)
    except (TypeError, ValueError):
        n = 0
    for i in range(n or 4):     # a writer that omits the count: look at 0-3
        key = f"general.base_model.{i}.repo_url"
        repo = repo_from_url(kv.get(key))
        if repo:
            out.append(_ref(f"huggingface:{repo}", "gguf-base", f"{where}{key}"))
    return out


def card_base_refs(abs_path: str, store_root: Optional[str]) -> list[SourceRef]:
    from .installed_modes import _card_dirs, _front_matter

    for d in _card_dirs(abs_path, store_root):
        for name in ("README.md", "readme.md", "README.MD"):
            p = os.path.join(d, name)
            if not os.path.isfile(p):
                continue
            fm = _front_matter(p) or {}
            raw = fm.get("base_model")
            bases = [b for b in (raw if isinstance(raw, list) else [raw]) if valid_repo(b)]
            short = os.path.relpath(p, store_root) if store_root else p
            return [_ref(f"huggingface:{b}", "card-base", f"{short} base_model")
                    for b in bases]
    return []


def config_name_ref(abs_path: str) -> Optional[SourceRef]:
    if not os.path.isdir(abs_path):
        return None
    p = os.path.join(abs_path, "config.json")
    try:
        with open(p, encoding="utf-8") as fh:
            name = (json.load(fh) or {}).get("_name_or_path")
    except (OSError, ValueError, AttributeError):
        return None
    if valid_repo(name) and not str(name).startswith((".", "/")):
        return _ref(f"huggingface:{name}", "config-name", "config.json _name_or_path")
    return None


# --- the record: trim, fetch ------------------------------------------------------------


def trim_hf(data: dict) -> dict:
    card = data.get("cardData") or {}
    return {"id": data.get("id") or data.get("modelId"), "sha": data.get("sha"),
            "pipeline_tag": data.get("pipeline_tag"), "tags": data.get("tags") or [],
            "library_name": data.get("library_name"), "gated": data.get("gated"),
            "cardData": {"base_model": card.get("base_model")} if isinstance(card, dict)
            else {}}


def trim_civitai(data: dict) -> dict:
    vs = data.get("modelVersions") or [{}]
    return {"id": data.get("id"), "name": data.get("name"), "type": data.get("type"),
            "tags": [t for t in (data.get("tags") or []) if isinstance(t, str)],
            "modelVersions": [{"baseModel": (vs[0] or {}).get("baseModel")}]}


def fetch_record(catalog_id: str, *, get_json: Optional[Callable] = None) -> Any:
    """One metadata GET for a release (never a weight byte), the source
    adapter's (``Source.metadata``). None on failure or an unknown source."""
    from .sources import source_of

    src = source_of(catalog_id)
    ref = catalog_id.partition(":")[2]
    return src.metadata(ref, get_json=get_json) if src is not None and ref else None


def trim_record(catalog_id: str, data: Any) -> Optional[dict]:
    """The cached part of a release's metadata (``Source.trim_metadata``)."""
    from .sources import source_of

    src = source_of(catalog_id)
    return src.trim_metadata(data) if src is not None else None


def evidence_for(catalog_id: str, meta: dict) -> C.ModeEvidence:
    """The classifier's evidence of a (trimmed) record — the source
    adapter's reading (``Source.mode_evidence``)."""
    from .sources import BARE, adapter, source_of

    src = source_of(catalog_id) or adapter(BARE)
    return src.mode_evidence(meta)


def _age_ok(at: Any, days: int) -> bool:
    try:
        t = datetime.fromisoformat(str(at).replace(" ", "T"))
    except ValueError:
        return False
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - t <= timedelta(days=days)


# --- the per-pass resolver ----------------------------------------------------------------


def _has_table(db, name: str) -> bool:
    try:
        return db.fetchone("SELECT 1 AS x FROM sqlite_master WHERE type='table' AND name = ?",
                           (name,)) is not None
    except Exception:  # noqa: BLE001
        return False


class SourceResolver:
    """One per mode pass: the commit index of every HF cache on this computer,
    the bundles' catalog ids, the cached templates index, the metadata cache
    and the network budget. ``network=False`` reads caches only."""

    def __init__(self, db, *, units: Iterable[dict], roots: dict, dry_run: bool = False,
                 network: bool = True, budget: int = DEFAULT_BUDGET,
                 get_json: Optional[Callable] = None, bundles: Optional[list] = None,
                 templates_index: Any = "auto",
                 read_header: Callable[[str], Optional[dict]] = C.read_header):
        self.db = db
        self.dry_run = dry_run
        self.network = network
        self.budget = max(0, int(budget))
        self.get_json = get_json
        self.read_header = read_header
        self.has_meta = _has_table(db, "model_release_meta")
        self.counts = {"units_with_repo": 0, "repos": 0, "from_discovery": 0,
                       "meta_cached": 0, "meta_fetched": 0, "meta_failed": 0,
                       "over_budget": 0, "network_calls": 0}
        self._records: dict[str, Optional[dict]] = {}
        self._commits = self._commit_index(units, roots)
        self._bundles = self._bundle_refs(bundles)
        self._templates = (self._load_templates() if templates_index == "auto"
                           else templates_index)

    # -- indexes --------------------------------------------------------------------

    @staticmethod
    def _commit_index(units: Iterable[dict], roots: dict) -> dict[str, str]:
        """commit sha → repo over every HF cache dir on this computer: the
        hub dirs that hold a unit, and EVERY ``models--*`` sibling in them —
        a ref-only cache (refs, no weights) is often no unit at all, yet its
        refs/main is exactly what names a local-dir download's repo."""
        hubs: set[str] = set()
        for u in units:
            rel = str(u.get("rel_path") or "")
            root = roots.get(u.get("store"))
            if not root or not hf_repo_from_path(rel):
                continue
            parts = rel.replace("\\", "/").split("/")
            i = next(i for i, p in enumerate(parts) if p.startswith("models--"))
            hubs.add(os.path.join(root, *parts[:i]))
        out: dict[str, str] = {}
        for hub in sorted(hubs):
            try:
                names = sorted(os.listdir(hub))
            except OSError:
                continue
            for name in names:
                repo = hf_repo_from_path(name)
                if repo:
                    for c in hf_cache_commits(os.path.join(hub, name)):
                        out.setdefault(c, repo)
        return out

    @staticmethod
    def _bundle_refs(bundles: Optional[list]) -> list[tuple[str, str]]:
        from .sources import source_of

        if bundles is None:
            try:
                from .bundle import scan_bundles

                bundles = scan_bundles()
            except Exception:  # noqa: BLE001 — no bundle store, no bundle refs
                bundles = []
        out = []
        for b in bundles:
            src = getattr(b, "source", None) or {}
            cid, sp = str(src.get("catalog_id") or ""), str(src.get("store_path") or "")
            if sp and source_of(cid) is not None:
                out.append((os.path.realpath(sp), cid))
        return out

    def _load_templates(self) -> Any:
        try:
            from .feeds import FeedStore, _loads, augmented_index

            st = FeedStore()
            row = st.get_state("comfy.index")
            index = _loads(row["value"]) if row and row.get("value") else None
            return augmented_index(index, st.template_models()) if index else None
        except Exception:  # noqa: BLE001 — rung 1 is optional
            return None

    def _sha_owner(self, sha: str) -> Optional[str]:
        """The ONE release whose PRIMARY weights include this exact file.

        Measured on this machine (acc-d2c, 2026-10-02): a tokenizer, a
        spiece.model or a text-encoder shard is shipped byte-identical by many
        repos (umt5-xxl's spiece.model by seven Wan/LongCat/X-Dub repos), so a
        match on a non-primary file named ACE-Step "LongCat-Video" and
        Qwen3-VL-32B "MiniMax-H3". Only a primary file owned by a single
        release names a source."""
        try:
            rows = self.db.fetchall("SELECT DISTINCT catalog_id FROM model_release_files "
                                    "WHERE sha256 = ? AND role = 'primary'", (sha,))
        except Exception:  # noqa: BLE001
            return None
        owners = {r["catalog_id"] for r in rows}
        return owners.pop() if len(owners) == 1 else None

    # -- derivation -----------------------------------------------------------------

    def derive(self, unit: dict, abs_path: Optional[str],
               store_root: Optional[str]) -> list[SourceRef]:
        refs: list[SourceRef] = []
        repo = hf_repo_from_path(unit.get("rel_path") or "")
        if repo:
            part = next(p for p in str(unit["rel_path"]).split("/") if p.startswith("models--"))
            refs.append(_ref(f"huggingface:{repo}", "hf-cache", f"HF cache dir {part}"))
        if abs_path and os.path.exists(abs_path):
            from .installed_modes import unit_is_component

            for f, commit, etag in local_dir_ledger(abs_path):
                if unit_is_component(f):
                    continue        # a text encoder / VAE names its own repo, not this unit's
                owner = self._sha_owner(etag) if _SHA_RE.match(etag) else None
                if owner:
                    refs.append(_ref(owner, "hf-local-dir-sha",
                                     f"local-dir ledger {f}: sha256 {etag[:12]} is a "
                                     f"file of {owner}"))
                if commit in self._commits:
                    r = self._commits[commit]
                    refs.append(_ref(f"huggingface:{r}", "hf-local-dir-commit",
                                     f"local-dir ledger {f}: commit {commit[:9]} is a "
                                     f"ref of HF cache models--{r.replace('/', '--')}"))
            real = os.path.realpath(abs_path)
            for sp, cid in self._bundles:
                if sp == real:
                    refs.append(_ref(cid, "bundle", "bundle.json source.catalog_id"))
                elif sp.startswith(real + os.sep):
                    refs.append(_ref(cid, "bundle-inside",
                                     f"bundle.json source.catalog_id ({os.path.relpath(sp, real)})"))
            for rel, real_f in self._gguf_files(abs_path):
                h = self.read_header(real_f) or {}
                refs += gguf_repo_refs(h.get("kv"), f"{rel}: ")
            refs += card_base_refs(abs_path, store_root)
            cn = config_name_ref(abs_path)
            if cn:
                refs.append(cn)
        best: dict[str, SourceRef] = {}
        for r in refs:
            if r.catalog_id not in best or r.confidence > best[r.catalog_id].confidence:
                best[r.catalog_id] = r
        return sorted(best.values(), key=lambda r: (-r.confidence, r.catalog_id))

    @staticmethod
    def _gguf_files(abs_path: str) -> list[tuple[str, str]]:
        """The largest GGUF of the unit (one header read; shards share it)."""
        if os.path.isfile(abs_path):
            return [(os.path.basename(abs_path), abs_path)] if abs_path.lower().endswith(
                ".gguf") else []
        from .installed_modes import _weight_files

        g = [(rel, real) for rel, real, _ in _weight_files(abs_path)
             if rel.lower().endswith(".gguf")]
        return g[:1]

    # -- the record ------------------------------------------------------------------

    def _from_discovery(self, cid: str) -> Optional[list[C.ModeClaim]]:
        try:
            r = self.db.fetchone("SELECT mode_claims FROM model_discoveries "
                                 "WHERE catalog_id = ? AND mode_claims IS NOT NULL", (cid,))
        except Exception:  # noqa: BLE001
            return None
        if not r:
            return None
        try:
            raw = json.loads(r["mode_claims"] or "[]")
        except ValueError:
            return None
        return [C.ModeClaim(c["mode"], c.get("source") or "", int(c.get("rung") or 3),
                            float(c.get("confidence") or 0), c.get("evidence") or "")
                for c in raw if isinstance(c, dict) and c.get("mode")]

    def _cached(self, cid: str) -> tuple[bool, Optional[dict]]:
        """(fresh row exists, meta or None)."""
        if not self.has_meta:
            return False, None
        try:
            r = self.db.fetchone("SELECT ok, meta, fetched_at FROM model_release_meta "
                                 "WHERE catalog_id = ?", (cid,))
        except Exception:  # noqa: BLE001
            return False, None
        if not r:
            return False, None
        days = MAX_AGE_DAYS if r["ok"] else FAIL_MAX_AGE_DAYS
        if not _age_ok(r["fetched_at"], days):
            return False, None
        try:
            return True, (json.loads(r["meta"]) if r["ok"] and r["meta"] else None)
        except ValueError:
            return False, None

    def _save(self, cid: str, data: Any) -> None:
        if self.dry_run or not self.has_meta:
            return
        source, _, ref = cid.partition(":")
        ok = isinstance(data, dict) and not data.get("error")
        meta = trim_record(cid, data) if ok else None
        try:
            self.db.execute(
                "INSERT INTO model_release_meta (catalog_id, source, ref, ok, meta, note, "
                "fetched_at) VALUES (?, ?, ?, ?, ?, ?, datetime('now')) "
                "ON CONFLICT(catalog_id) DO UPDATE SET ok=excluded.ok, meta=excluded.meta, "
                "note=excluded.note, fetched_at=excluded.fetched_at",
                (cid, source, ref, 1 if ok else 0, json.dumps(meta) if ok else None,
                 None if ok else "metadata unavailable (network, gated or gone)"))
        except Exception as exc:  # noqa: BLE001
            log.warning("release meta cache write for %s failed: %s", cid, exc)
            return
        if ok:
            self._refresh_manifest(cid, source, ref, data)

    def _refresh_manifest(self, cid: str, source: str, ref: str, data: dict) -> None:
        """The same response carries the file list: keep reconcile's cache fresh
        instead of letting it re-ask."""
        from .reconcile import save_manifest
        from .sources import adapter

        if not _has_table(self.db, "model_release_manifests"):
            return
        a = adapter(source)
        if a is None:
            return
        try:
            m = a.manifest_from_record(ref, data)
            if m.ok:
                save_manifest(self.db, m)
        except Exception as exc:  # noqa: BLE001
            log.debug("manifest refresh for %s failed: %s", cid, exc)

    def record(self, cid: str) -> Optional[dict]:
        if cid in self._records:
            return self._records[cid]
        fresh, meta = self._cached(cid)
        if fresh:
            self.counts["meta_cached"] += 1
            self._records[cid] = meta
            return meta
        if not self.network:
            self._records[cid] = None
            return None
        if self.budget <= 0:
            self.counts["over_budget"] += 1
            return None          # not memoised: a later pass may have budget
        self.budget -= 1
        self.counts["network_calls"] += 1
        try:
            data = fetch_record(cid, get_json=self.get_json)
        except Exception as exc:  # noqa: BLE001 — the source is best-effort
            log.debug("release meta for %s failed: %s", cid, exc)
            data = None
        ok = isinstance(data, dict) and not data.get("error")
        self.counts["meta_fetched" if ok else "meta_failed"] += 1
        self._save(cid, data)
        meta = trim_record(cid, data) if ok else None
        self._records[cid] = meta
        return meta

    def _base_lookup(self, base: str) -> Optional[list[str]]:
        """Base inheritance from what is already known — never a network read."""
        from .sources import BARE

        cid = f"{BARE}:{base}"   # a base model is named by its bare repo id
        claims = self._from_discovery(cid)
        if claims:
            return [c.mode for c in claims]
        fresh, meta = self._cached(cid)
        if fresh and meta:
            return C.classify(evidence_for(cid, meta), templates_index=self._templates).modes
        return None

    # -- claims ------------------------------------------------------------------------

    def classify_ref(self, ref: SourceRef) -> list[C.ModeClaim]:
        cid = ref.catalog_id
        raw = self._from_discovery(cid)
        if raw is not None:
            self.counts["from_discovery"] += 1
        else:
            meta = self.record(cid)
            if not meta:
                return []
            raw = C.classify(evidence_for(cid, meta), templates_index=self._templates,
                             base_lookup=self._base_lookup).claims
            raw = [c for c in raw if c.rung <= 3]
        return [C.ModeClaim(c.mode, f"repo:{cid}|{c.source}", c.rung,
                            round(min(c.confidence, ref.confidence), 3),
                            f"{ref.provenance} ({ref.confidence}): {ref.evidence} · "
                            f"{c.evidence}")
                for c in raw]

    def claims(self, unit: dict, abs_path: Optional[str], store_root: Optional[str], *,
               skip: Iterable[str] = ()) -> tuple[list[C.ModeClaim], list[SourceRef]]:
        """Claims from every derived repo not already in ``skip`` (catalog ids
        whose release claims the unit has), and the refs themselves."""
        refs = self.derive(unit, abs_path, store_root)
        if refs:
            self.counts["units_with_repo"] += 1
            self.counts["repos"] += len(refs)
        skip = set(skip)
        out: list[C.ModeClaim] = []
        for r in refs:
            if r.catalog_id in skip:
                continue
            out += self.classify_ref(r)
        return out, refs


__all__ = [
    "PROVENANCE", "MAX_AGE_DAYS", "DEFAULT_BUDGET", "HF_META_EXPAND", "SourceRef",
    "hf_repo_from_path", "hf_cache_commits", "local_dir_ledger", "gguf_repo_refs",
    "card_base_refs", "config_name_ref", "trim_hf", "trim_civitai", "fetch_record",
    "evidence_for", "SourceResolver",
]
