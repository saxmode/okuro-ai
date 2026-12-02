# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Model identity slice S1 (design 246581d6, option B): is a release
#   here, partly here, on the cold store, parked or absent — per MODEL SET and
#   per VARIANT (judgement.model_variants), never per repo. Hot vs cold is
#   cold_reads.on_cold_media (THE cold-media rule: the device of each file's
#   bytes) over every inventory root (declared stores, the bundle store,
#   observe roots); parked is an exact sha256 in the ledger's
#   .parked-hashes; a remote file is AT a local file by sha where both sides
#   know it, else by the cached 2 MiB identity where both sides have it, else
#   by exact size + a non-generic name. No network. Written to the SHADOW
#   tables (migration 259) beside model_discoveries.install_state, which stays
#   as it is until slice S5 switches over.
# index: states | Ledger / load_ledger | Local / Inventory / load_inventory
#   (hot vs cold: cold_reads.on_cold_media) | at (the match rule) |
#   variant_presence / release_presence | stored_lists | presence_pass
#   (shadow write) | raid_bytes (read-only list)
# AGENT_HEADER_END -->
"""Presence per release × model set × variant — the shadow of ``install_state``.

Why per variant (design §1, measured): a repo that ships several models or
several quants is not "installed" because one of them is here. Per-repo
presence hid 25 partly-here rows' Try, and the all-models fix made 34 rows
falsely absent. Here the release's model sets and their variants are the Try
sheet's own (``judgement.model_variants`` over the source's default files);
a variant is HERE when every main file is at a HOT file, PARKED when every
main file's sha256 is in the ledger, COLD when every main file is at a file
whose bytes are on a cold device, else ABSENT. A shared part (codec, VAE,
text encoder) never makes a model here: only main files decide.

The row: ``here`` (a lead set has a variant here) · ``partly`` (another set
that is a model, not a part, has; the lead sets have not) · ``parked`` /
``cold`` (the lead sets' best) · ``absent`` · ``unknown`` (no stored file
list). The lead sets: :func:`_leads`.

Names no model: every rule reads file names, sizes, hashes and devices.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

from . import identity as ID

log = logging.getLogger("okuro.ai_models.presence")

HERE, PARTLY, COLD, PARKED, ABSENT, UNKNOWN = (
    "here", "partly", "cold", "parked", "absent", "unknown")
#: A set takes its best variant, in this order.
VARIANT_ORDER = (HERE, PARKED, COLD, ABSENT)
ROW_STATES = (HERE, PARTLY, PARKED, COLD, ABSENT, UNKNOWN)

#: Words that name a file's ROLE as a shared part — the codec or vocoder an
#: audio model needs, beside the VAE / encoder / decoder words
#: ``identity.classify_remote_path`` already reads (component vocabulary,
#: never a model's name). Presence only: the reconcile ladder is not changed.
_PART_WORD_RE = re.compile(r"(^|[_\-./])(codec|vocoder)s?([_\-./]|$)", re.I)

RUNG_SHA = ID.RUNG_SHA
RUNG_PARTIAL = ID.RUNG_PARTIAL
RUNG_SIZE_NAME = ID.RUNG_SIZE_NAME

#: A source that lists sizes rounded (Civitai: sizeKB) is matched within this
#: many bytes — the rounding, nothing more.
NEAR_BYTES = 4096

HOT, COLD_TIER = "hot", "cold"


# ── the ledger: parked = exact sha256 ─────────────────────────────────────────


@dataclass
class Ledger:
    """The parked ledger's hashes (``<cold root>/.parked-hashes``)."""

    #: sha256 -> {name, rel, file} of the ledger unit holding that file
    sha: dict[str, dict] = field(default_factory=dict)
    #: realpath of an archive copy -> its recorded sha256 (a local sha for free)
    by_real: dict[str, str] = field(default_factory=dict)
    #: sha256 -> the realpath of its archive copy (where a refusal points)
    archive: dict[str, str] = field(default_factory=dict)
    units: int = 0
    hashed_units: int = 0
    files: int = 0
    #: parked units with weight files their hashes file does not list
    unhashed: list[dict] = field(default_factory=list)

    def summary(self) -> dict:
        return {"parked_units": self.units, "units_with_hashes": self.hashed_units,
                "hashed_files": self.files,
                "units_missing_hashes": len(self.unhashed),
                "missing": self.unhashed[:20]}


def _weight_files(base: Path) -> list[str]:
    """Weight files under an archive copy, relative to it ('' for a file)."""
    from .store_scan import _is_model_file

    if base.is_file():
        return [""] if base.stat().st_size >= ID.MIN_WEIGHT_BYTES else []
    out: list[str] = []
    for dirpath, _dirs, files in os.walk(base, followlinks=False):
        for fn in files:
            if not _is_model_file(fn):
                continue
            p = Path(dirpath) / fn
            try:
                if p.stat().st_size < ID.MIN_WEIGHT_BYTES:
                    continue
            except OSError:
                continue
            out.append(str(p.relative_to(base)))
    return out


def load_ledger(rows: Optional[list[dict]] = None) -> Ledger:
    """Every PARKED ledger unit's recorded hashes. Read-only."""
    from . import parked as P

    led = Ledger()
    if rows is None:
        try:
            rows = P.parked_rows(locate=True)
        except Exception as exc:  # noqa: BLE001 — no ledger: nothing is parked
            log.warning("parked ledger unreadable: %s", exc)
            rows = []
    for r in rows:
        if r.get("state", P.PARKED) != P.PARKED:
            continue
        led.units += 1
        rel = str(r.get("rel") or "")
        root = r.get("archive_root")
        rec = P._recorded_hashes(P._hashes_file(root, rel)) if root else {}
        if rec:
            led.hashed_units += 1
        base = Path(root) / str(r.get("archive_rel") or rel) if root else None
        listed: set[str] = set()       # realpaths the hashes cover
        for hot_rel, sha in rec.items():
            led.files += 1
            led.sha.setdefault(sha, {"name": P.display_name(r), "rel": rel, "file": hot_rel})
            sub = (hot_rel[len(rel):].lstrip("/") if hot_rel == rel or hot_rel.startswith(rel + "/")
                   else os.path.basename(hot_rel))
            if base is not None:
                real = os.path.realpath(base / sub if sub else base)
                led.by_real[real] = sha
                led.archive.setdefault(sha, real)
                listed.add(real)
        if base is None or not (base.exists() or base.is_symlink()):
            if not rec:
                led.unhashed.append({"rel": rel, "files": None})
            continue
        # an HF cache's hashes list its blobs; its snapshot names link to them
        try:
            missing = [s for s in _weight_files(base)
                       if os.path.realpath(base / s if s else base) not in listed]
        except OSError:
            missing = []
        if missing:
            led.unhashed.append({"rel": rel, "files": len(missing)})
    return led


# ── the local side: every inventory root, tier by cold_reads.on_cold_media ────


@dataclass
class Local:
    unit_id: str
    rel_file: str
    name: str
    size: int
    real_path: str
    dev: int
    tier: str                      # hot | cold — cold_reads.on_cold_media
    sha256: Optional[str] = None   # HF-cache blob name or a ledger hash
    identity: Optional[str] = None  # cached 2 MiB identity

    @property
    def store(self) -> str:
        return self.unit_id.split(":", 1)[0]

    def where(self) -> str:
        if self.unit_id.endswith("/" + self.rel_file) or self.unit_id.endswith(":" + self.rel_file):
            return self.unit_id
        return f"{self.unit_id}/{self.rel_file}"


@dataclass
class Inventory:
    files: list[Local] = field(default_factory=list)
    cold_devs: frozenset = frozenset()

    def __post_init__(self) -> None:
        self.by_size: dict[int, list[Local]] = {}
        self.by_sha: dict[str, list[Local]] = {}
        for f in self.files:
            self.by_size.setdefault(f.size, []).append(f)
            if f.sha256:
                self.by_sha.setdefault(f.sha256, []).append(f)

    def near_size(self, size: int, tol: int = NEAR_BYTES) -> list[Local]:
        return [f for s, fs in self.by_size.items() if abs(s - size) <= tol for f in fs]


def load_inventory(db, *, ledger: Optional[Ledger] = None,
                   media=None, stat: Callable = os.stat) -> Inventory:
    """Every indexed weight file of every inventory root (``model_unit_files``
    of the present units: declared stores, bundles, observe roots), judged by
    where its bytes are NOW: the realpath of the indexed path (a link made
    since the index is followed), hot or cold by THE cold-media rule
    (``cold_reads.on_cold_media``: the device of the bytes; on a disk that
    carries a hot and a cold store, the cold store's root). ``media`` is
    ``cold_reads.cold_media()`` when not given. A file gone or resized since
    the index is left out. Stat only."""
    from . import cold_reads as CR

    idx = ID.load_local_index(db)
    media = media if media is not None else CR.cold_media()
    by_real = ledger.by_real if ledger is not None else {}
    out: list[Local] = []
    for lf in idx.files:
        if not lf.real_path:
            continue
        real = os.path.realpath(lf.real_path)
        try:
            st = stat(real)
        except OSError:
            continue
        if st.st_size != lf.size:
            continue
        sha = lf.sha256 or by_real.get(real)
        out.append(Local(lf.unit_id, lf.rel_file, lf.name, lf.size, real, st.st_dev,
                         COLD_TIER if CR.on_cold_media(real, media) else HOT,
                         sha.lower() if sha else None, lf.identity))
    return Inventory(out, media.cold_devs)


# ── the match rule (option B) ─────────────────────────────────────────────────

Match = Callable[[ID.RemoteFile, Inventory], list[tuple[Local, str]]]


def at(rf: ID.RemoteFile, inv: Inventory) -> list[tuple[Local, str]]:
    """The local files a remote file is AT, each with its rung — decided per
    COPY, from every rung, so one copy's proof never hides another copy.

    1. sha256 — where both sides know it; it decides (equal or not).
    2. the cached 2 MiB identity — where both sides have it; it decides.
    3. exact size + the same NON-generic file name (a source that rounds its
       sizes: within :data:`NEAR_BYTES`). A generic name
       (``diffusion_pytorch_model.safetensors``) is no evidence.

    A parked archive copy knows its sha (the ledger), a hot copy outside an
    HF cache does not: the archive copy's sha hit must not stop the hot copy
    from being found by its identity or its name (review 8be906a0 M1)."""
    sha = (rf.sha256 or "").lower() or None
    out: list[tuple[Local, str]] = [(lf, RUNG_SHA) for lf in inv.by_sha.get(sha, [])] if sha else []
    seen = {id(lf) for lf, _ in out}
    cands = inv.by_size.get(rf.size, []) if rf.size_exact else inv.near_size(rf.size)
    for lf in cands:
        if id(lf) in seen:
            continue
        if sha and lf.sha256:          # both known and different
            continue
        if rf.identity and lf.identity:
            if rf.identity == lf.identity:
                out.append((lf, RUNG_PARTIAL))
            continue
        if lf.name.lower() == rf.name.lower() and not ID.is_generic_name(rf.name):
            out.append((lf, RUNG_SIZE_NAME))
    return out


# ── presence of a variant, a set, a release ───────────────────────────────────


def variant_key(v: dict) -> str:
    return "|".join(sorted(v.get("main_files") or []))


def _best(hits: list[tuple[Local, str]]) -> Optional[tuple[Local, str]]:
    """The copy that is used: a store over a bundle view, sha over weaker."""
    order = {RUNG_SHA: 0, RUNG_PARTIAL: 1, RUNG_SIZE_NAME: 2}
    return min(hits, key=lambda h: (h[0].store == "bundles", order.get(h[1], 9),
                                    h[0].unit_id)) if hits else None


def variant_presence(v: dict, remote: dict[str, ID.RemoteFile], inv: Inventory,
                     ledger: Ledger, *, match: Match = at) -> dict:
    """``{state, at[{path, local, rung, tier}], parked}`` of one variant."""
    per = []
    for p in v.get("main_files") or []:
        rf = remote.get(p)
        hits = match(rf, inv) if rf is not None else []
        hot = [h for h in hits if h[0].tier == HOT]
        cold = [h for h in hits if h[0].tier == COLD_TIER]
        sha = ((rf.sha256 or "").lower() if rf is not None else "")
        per.append({"path": p, "hot": hot, "cold": cold,
                    "parked": ledger.sha.get(sha) if sha else None})
    if per and all(x["hot"] for x in per):
        state = HERE
    elif per and all(x["parked"] for x in per):
        state = PARKED
    elif per and all(x["hot"] or x["cold"] for x in per):
        state = COLD
    else:
        state = ABSENT
    where = []
    for x in per:
        b = _best(x["hot"]) or _best(x["cold"])
        where.append({"path": x["path"], "local": b[0].where() if b else None,
                      "real_path": b[0].real_path if b else None,
                      "rung": b[1] if b else None, "tier": b[0].tier if b else None})
    parked = next((x["parked"] for x in per if x["parked"]), None) if state == PARKED else None
    return {"state": state, "at": where, "parked": parked}


def _shard_group_sets(files: list[tuple[str, int, str]]) -> list[dict]:
    """A release no layout reads (a collection): each primary shard group is a
    variant of one set — the design's rule for those (§7)."""
    from .judgement import _SHARD_RE

    groups: dict[tuple[str, str], dict] = {}
    for path, size, role in files:
        if role != "primary":
            continue
        d, _, name = path.rpartition("/")
        k = (d, _SHARD_RE.sub("", name.rsplit(".", 1)[0]))
        g = groups.setdefault(k, {"bytes": 0, "files": [], "main_files": [], "main": k[1],
                                  "precision": "", "layout": "group"})
        g["bytes"] += int(size or 0)
        g["files"].append({"path": path, "bytes": int(size or 0)})
        g["main_files"].append(path)
    if not groups:
        return []
    return [{"model": "", "label": "", "lead": True,
             "variants": sorted(groups.values(), key=lambda g: g["bytes"])}]


def release_sets(catalog_id: str, files: list[ID.RemoteFile]) -> list[dict]:
    """The release's model sets — the Try sheet's (``model_variants`` over
    the source's default files), else one set of its primary shard groups."""
    from .judgement import default_files, model_variants

    dflt = default_files(catalog_id, [(f.path, f.size, f.role) for f in files])
    return model_variants(dflt) or _shard_group_sets(dflt)


def release_presence(catalog_id: str, files: Optional[list[ID.RemoteFile]],
                     inv: Inventory, ledger: Ledger, *, match: Match = at) -> dict:
    """``{catalog_id, state, lead_model, sets[{model, label, lead, part,
    strict_lead, state, variants[{key, main, precision, layout, bytes,
    main_bytes, state, at, parked}]}]}``. The row: ``here`` when a lead set
    (:func:`_leads`) has a variant here · ``partly`` when another set that is
    a model (not a part) has · else the lead sets' ``parked`` / ``cold`` ·
    ``absent``."""
    if not files:
        return {"catalog_id": catalog_id, "state": UNKNOWN, "lead_model": None, "sets": [],
                "why": "no stored file list"}
    sets = release_sets(catalog_id, files)
    if not sets:
        return {"catalog_id": catalog_id, "state": UNKNOWN, "lead_model": None, "sets": [],
                "why": "no main weights in the file list"}
    remote = {f.path: f for f in files}
    out_sets = []
    for s_ in sets:
        vs = []
        for v in s_["variants"]:
            pv = variant_presence(v, remote, inv, ledger, match=match)
            vs.append({"key": variant_key(v), "main": v.get("main"),
                       "precision": v.get("precision"), "layout": v.get("layout"),
                       "bytes": v.get("bytes"), "main_bytes": _main_bytes(v), **pv})
        best = min((VARIANT_ORDER.index(x["state"]) for x in vs), default=len(VARIANT_ORDER) - 1)
        part = all(_is_part(p, remote.get(p))
                   for v in s_["variants"] for p in v.get("main_files") or [])
        out_sets.append({"model": s_["model"], "label": s_.get("label"), "lead": False,
                         "part": part, "strict_lead": bool(s_.get("lead")),
                         "state": VARIANT_ORDER[best], "variants": vs})
    leads = _leads(out_sets)
    for i in leads:
        out_sets[i]["lead"] = True
    lead_states = {out_sets[i]["state"] for i in leads}
    others = [s_ for i, s_ in enumerate(out_sets) if i not in leads and not s_["part"]]
    if HERE in lead_states:
        state = HERE
    elif any(s_["state"] == HERE for s_ in others):
        state = PARTLY
    elif PARKED in lead_states:
        state = PARKED
    elif COLD in lead_states:
        state = COLD
    else:
        state = ABSENT
    return {"catalog_id": catalog_id, "state": state,
            "lead_model": out_sets[leads[0]]["model"], "sets": out_sets}


def _is_part(path: str, rf: Optional[ID.RemoteFile]) -> bool:
    """A file that is a PART, never the model: the manifest calls it a
    component (VAE, text encoder …), or its path names a part role
    (:data:`_PART_WORD_RE`: a codec, a vocoder — measured 2026-11-08: six
    releases whose codec or vocoder outweighs the model led by it)."""
    if rf is not None and rf.role == "component":
        return True
    return bool(_PART_WORD_RE.search(path.rsplit(".", 1)[0]))


def _main_bytes(v: dict) -> int:
    main = set(v.get("main_files") or [])
    return sum(int(f.get("bytes") or 0) for f in v.get("files") or [] if f.get("path") in main)


def _leads(sets: list[dict]) -> list[int]:
    """Which sets the release is ABOUT — they decide here / parked / cold.

    The Try sheet's lead (``model_variants``: its line ships strictly more
    main files than every other line) when there is one and it is a model,
    not a part. Otherwise — 386 of 565 multi-model releases on 2026-11-08
    have no strict lead, and a tie broken by name made a codec or a text
    encoder "the release" — the sets whose main weights are the release's
    largest, within :data:`judgement.SAME_WEIGHTS_FRAC` (the same weights in
    two containers, or two equal models, lead together). A set of parts only
    (:func:`_is_part`: VAE, text encoder, codec, vocoder) never leads unless
    the release ships nothing else.

    Known gap (S2): a shared part whose name says nothing (a VAE folded into
    a word, ``audiovae``) can still lead or make a row partly; telling it from
    a repack's weights needs per-file proofs, not the release graph alone."""
    from .judgement import SAME_WEIGHTS_FRAC

    models = [i for i, s_ in enumerate(sets) if not s_["part"]] or list(range(len(sets)))
    if sets and sets[0]["strict_lead"] and 0 in models:
        return [0]
    size = {i: max((v["main_bytes"] for v in sets[i]["variants"]), default=0) for i in models}
    top = max(size.values(), default=0)
    return [i for i in models if size[i] >= top * (1 - SAME_WEIGHTS_FRAC)] or models[:1]


def here_keys(presence: Optional[dict]) -> set[str]:
    """The variant keys a release has HERE (the shadow Try sheet marks them)."""
    return {v["key"] for s_ in (presence or {}).get("sets") or [] for v in s_["variants"]
            if v["state"] == HERE}


# ── the stored file lists ─────────────────────────────────────────────────────


def stored_lists(db, catalog_ids: Optional[Iterable[str]] = None) -> dict[str, list[ID.RemoteFile]]:
    """``{catalog_id: [RemoteFile]}`` from ``model_release_files``. No network."""
    sql = ("SELECT catalog_id, path, size_bytes, size_exact, sha256, role, file_identity "
           "FROM model_release_files")
    params: tuple = ()
    ids = list(catalog_ids) if catalog_ids is not None else None
    if ids is not None:
        if not ids:
            return {}
        sql += f" WHERE catalog_id IN ({','.join('?' * len(ids))})"
        params = tuple(ids)
    out: dict[str, list[ID.RemoteFile]] = {}
    for r in db.fetchall(sql, params):
        out.setdefault(r["catalog_id"], []).append(ID.RemoteFile(
            path=str(r["path"]), size=int(r["size_bytes"] or 0),
            sha256=(str(r["sha256"]).lower() if r["sha256"] else None),
            role=str(r["role"] or "primary"), size_exact=bool(r["size_exact"]),
            identity=r["file_identity"]))
    return out


# ── the pass: shadow tables only ──────────────────────────────────────────────


def _has_tables(db) -> bool:
    try:
        db.fetchone("SELECT 1 FROM model_presence_rows LIMIT 1")
        return True
    except Exception:  # noqa: BLE001 — migration 259 not applied
        return False


def _write(db, results: dict[str, dict], *, full: bool) -> None:
    rows, vrows = [], []
    for cid, pr in results.items():
        vs = [v for s_ in pr["sets"] for v in s_["variants"]]
        rows.append((cid, pr["state"], pr.get("lead_model"), len(pr["sets"]), len(vs),
                     sum(1 for v in vs if v["state"] == HERE),
                     json.dumps({"why": pr.get("why"),
                                 "here": [{"model": s_["model"], "main": v["main"],
                                           "at": v["at"]} for s_ in pr["sets"]
                                          for v in s_["variants"] if v["state"] == HERE],
                                 "parked": next((v["parked"] for s_ in pr["sets"]
                                                 for v in s_["variants"] if v["parked"]),
                                                None)}, sort_keys=True)))
        for s_ in pr["sets"]:
            for v in s_["variants"]:
                vrows.append((cid, s_["model"], v["key"], int(s_["lead"]), v["state"],
                              v["bytes"], json.dumps(v["at"], sort_keys=True)))
    with db.write() as conn:
        if full:
            conn.execute("DELETE FROM model_presence")
            conn.execute("DELETE FROM model_presence_rows")
        else:
            for cid in results:
                conn.execute("DELETE FROM model_presence WHERE catalog_id = ?", (cid,))
                conn.execute("DELETE FROM model_presence_rows WHERE catalog_id = ?", (cid,))
        conn.executemany(
            "INSERT OR REPLACE INTO model_presence (catalog_id, model, variant, lead, state, "
            "bytes, at_json, checked_at) VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now'))", vrows)
        conn.executemany(
            "INSERT OR REPLACE INTO model_presence_rows (catalog_id, state, lead_model, sets, "
            "variants, here_variants, evidence_json, checked_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now'))", rows)


def compute(db, *, catalog_ids: Optional[Iterable[str]] = None,
            inv: Optional[Inventory] = None, ledger: Optional[Ledger] = None,
            match: Match = at) -> tuple[dict[str, dict], Inventory, Ledger]:
    """Presence of every discovery row (or ``catalog_ids``), nothing written."""
    ledger = ledger if ledger is not None else load_ledger()
    inv = inv if inv is not None else load_inventory(db, ledger=ledger)
    if catalog_ids is None:
        ids = [r["catalog_id"] for r in db.fetchall("SELECT catalog_id FROM model_discoveries")]
    else:
        ids = list(catalog_ids)
    lists = stored_lists(db, ids if catalog_ids is not None else None)
    return ({cid: release_presence(cid, lists.get(cid), inv, ledger, match=match)
             for cid in ids}, inv, ledger)


def presence_pass(*, db=None, catalog_ids: Optional[Iterable[str]] = None,
                  dry_run: bool = False) -> dict:
    """Compute presence and write the SHADOW tables (migration 259) — never
    ``model_discoveries``. ``dry_run`` writes nothing. Returns the counts."""
    if db is None:
        from okuro.db import get_db

        db = get_db()
    if not dry_run and not _has_tables(db):
        return {"status": "skipped", "reason": "migration 259 (model_presence) not applied"}
    ids = list(catalog_ids) if catalog_ids is not None else None
    results, inv, ledger = compute(db, catalog_ids=ids)
    if not dry_run:
        _write(db, results, full=ids is None)
    counts = Counter(pr["state"] for pr in results.values())
    return {"status": "ok", "dry_run": dry_run, "rows": len(results),
            "counts": {s: counts.get(s, 0) for s in ROW_STATES},
            "files_indexed": len(inv.files),
            "files_cold": sum(1 for f in inv.files if f.tier == COLD_TIER),
            "ledger": ledger.summary(),
            **({"presence": results} if dry_run else {})}


def stored_presence(db, catalog_id: str) -> Optional[dict]:
    """The shadow row and its variants as last written, or None."""
    try:
        r = db.fetchone("SELECT * FROM model_presence_rows WHERE catalog_id = ?", (catalog_id,))
    except Exception:  # noqa: BLE001 — migration 259 not applied
        return None
    if r is None:
        return None
    vs = db.fetchall("SELECT * FROM model_presence WHERE catalog_id = ? ORDER BY lead DESC, "
                     "model, variant", (catalog_id,))
    return {**dict(r), "variants": [dict(v) for v in vs]}


# ── the RAID list: bytes okuro treats as hot that sit on the cold device ──────


def raid_bytes(db, *, inv: Optional[Inventory] = None,
               last_used_fn: Optional[Callable[[list[dict]], dict]] = None) -> dict:
    """Every indexed file okuro treats as HOT (its store is not a cold store)
    whose bytes are on a cold device — with its model (unit), size and last
    use where okuro has a record. Read-only: nothing is moved; the owner
    decides per model."""
    from .store_scan import inventory_stores

    inv = inv if inv is not None else load_inventory(db)
    cold_stores = {s.name for s in inventory_stores() if s.tier == COLD_TIER}
    units = {u["unit_id"]: u for u in ID._present_units(db)}
    hits = [f for f in inv.files if f.tier == COLD_TIER and f.store not in cold_stores]
    reverse = [f for f in inv.files if f.tier == HOT and f.store in cold_stores]
    seen: set[str] = set()
    files = []
    for f in sorted(hits, key=lambda f: (-f.size, f.unit_id)):
        files.append({"unit": f.unit_id,
                      "model": _model_of((units.get(f.unit_id) or {}).get("name"), f.rel_file),
                      "store": f.store, "file": f.rel_file, "bytes": f.size,
                      "real_path": f.real_path, "dup": f.real_path in seen})
        seen.add(f.real_path)
    used = (last_used_fn or _last_used)(files)
    for x in files:
        x["last_used"] = used.get(x["real_path"])
    uniq = {x["real_path"]: x["bytes"] for x in files}
    return {"files": files, "count": len(uniq), "bytes": sum(uniq.values()),
            "by_store": dict(Counter(x["store"] for x in files if not x["dup"])),
            "cold_labelled_on_hot": {"count": len({f.real_path for f in reverse}),
                                     "bytes": sum({f.real_path: f.size for f in reverse}.values())}}


def _model_of(unit_name: Optional[str], rel_file: str) -> Optional[str]:
    """The model a file belongs to: an HF cache's ``models--org--name`` folder
    as ``org/name`` (the unit is the whole cache), else the unit's name."""
    for part in rel_file.split("/"):
        if part.startswith("models--") and part.count("--") >= 2:
            return "/".join(part.split("--")[1:3])
    return unit_name


def _last_used(files: list[dict]) -> dict[str, str]:
    """realpath -> last real use (ISO), from okuro's use records
    (ai_models.usage: GPU leases + Made recipes) through the bundles that hold
    the file, or a picture lease naming its file. Absent = no record."""
    try:
        from .bundle import scan_bundles
        from .usage import last_used
    except Exception:  # noqa: BLE001
        return {}
    want = {x["real_path"] for x in files}
    holders: dict[str, set[str]] = {}
    engines: list[dict] = []
    try:
        for b in scan_bundles():
            names = []
            for bf in b.files:
                p = Path(b.path) / "files" / bf.name
                real = os.path.realpath(p)
                names.append(bf.name)
                if real in want:
                    holders.setdefault(real, set()).add(b.id)
            engines.append({"id": b.id, "file_names": names})
    except Exception as exc:  # noqa: BLE001 — no bundles: file leases only
        log.debug("bundles unreadable: %s", exc)
    for x in files:
        engines.append({"id": "file:" + x["real_path"], "file_names": [os.path.basename(x["file"])]})
    try:
        used = last_used(engines)
    except Exception as exc:  # noqa: BLE001 — no use record
        log.debug("use records unreadable: %s", exc)
        return {}
    out: dict[str, str] = {}
    for real in want:
        cands = [used.get("file:" + real)] + [used.get(b) for b in holders.get(real, ())]
        cands = [c for c in cands if c]
        if cands:
            out[real] = max(cands)
    return out


__all__ = ["HERE", "PARTLY", "COLD", "PARKED", "ABSENT", "UNKNOWN", "ROW_STATES",
           "Ledger", "load_ledger", "Local", "Inventory", "load_inventory",
           "at", "variant_key", "variant_presence", "release_sets", "release_presence",
           "here_keys", "stored_lists", "compute", "presence_pass", "stored_presence",
           "raid_bytes"]
