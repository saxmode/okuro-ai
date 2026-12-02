# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: `okuro models identity-eval` — the model identity design's §0 table
#   (246581d6) re-run over ALL rows, against content-proven truth. Today's
#   install_state and the shadow presence (option B, ai_models.presence) are
#   both scored against the truth: a remote file is at a local file when
#   sha256 is equal (both known), or the exact size AND the 2 MiB head/tail
#   identity are equal — the identity proven by HTTP Range reads (remote) and
#   2 MiB local reads, ONLY for same-size candidates no hash decides. Civitai
#   lists rounded sizes and no Range identity: distinctive name + size within
#   4 KiB stands in, marked inferred. READ-ONLY: the live DB is opened through
#   reconcile.read_only_db (any write raises); proofs are kept in memory.
# index: Proofs (collect / run / match_for) | _remote_identity | _score |
#   copy_same / hot_copy / variant_check (the independent per-copy rule) |
#   parked_refusals (false refusals measured) | _variant_agreement |
#   lead_report | evaluate | _case
# AGENT_HEADER_END -->
"""The acceptance of identity slice S1: one table, measured over every row.

Columns: ``today`` (``install_state``, present = here) and ``shadow``
(:mod:`okuro.ai_models.presence`, the S1 rule). Rows: here · false here (of
them a RAID copy) · false absent (of them the lead model here, of them an
activated bundle, the re-download a Try would cause) · cold missed / false
cold · partly here (and whether the rest gets a Try) · parked refusals over
every stored file list. The truth is the design's option A rule; its cost
(Range reads, local reads, seconds, failures) is part of the output.
"""

from __future__ import annotations

import logging
import os
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Iterable, Optional

from . import identity as ID
from . import presence as PR

log = logging.getLogger("okuro.ai_models.identity_eval")

#: The truth's rung for a pair decided by the 2 MiB identity.
RUNG_PROVEN = "partial-identity"
#: Civitai: distinctive name + size within 4 KiB — inferred, not proven.
RUNG_NAME_NEAR = "name+near-size [I]"
#: A same-size pair no proof could decide (a Range read failed): B's rule.
RUNG_UNPROVEN = "unproven"
#: What a metric reads when the eval could not measure it — never a 0.
NOT_MEASURED = "not measured"

PARALLEL = 6


class Proofs:
    """The 2 MiB identities the truth needs, read once, held in memory."""

    def __init__(self, inv: PR.Inventory, revisions: dict[str, Optional[str]], *,
                 network: bool = True,
                 remote_fn: Optional[Callable] = None,
                 local_fn: Optional[Callable[[str], Optional[str]]] = None) -> None:
        self.inv = inv
        self.revisions = revisions
        self.network = network
        self.remote_fn = remote_fn or _remote_identity
        self.local_fn = local_fn or ID.file_identity
        self.remote: dict[tuple[str, str], Optional[str]] = {}
        self.local: dict[str, Optional[str]] = {}
        self._want_remote: dict[tuple[str, str], ID.RemoteFile] = {}
        self._want_local: set[str] = set()
        self.unproven: set[tuple[str, str, str]] = set()
        self.cost = {"range_reads": 0, "range_failed": 0, "range_s": 0.0,
                     "local_reads": 0, "local_failed": 0, "local_s": 0.0}

    def collect(self, cid: str, files: Iterable[ID.RemoteFile]) -> None:
        """Note the same-size pairs of these (main) files no hash decides."""
        for rf in files:
            sha = (rf.sha256 or "").lower()
            if not rf.size_exact:
                continue
            # every copy without a hash is proven on its own, even when another
            # copy (a parked archive) already matches by sha
            for lf in self.inv.by_size.get(rf.size, []):
                if sha and lf.sha256:
                    continue
                if rf.identity and lf.identity:
                    continue
                if not rf.identity:
                    self._want_remote[(cid, rf.path)] = rf
                if not lf.identity:
                    self._want_local.add(lf.real_path)

    def run(self) -> None:
        t = time.monotonic()
        for p in sorted(self._want_local):
            self.cost["local_reads"] += 1
            try:
                self.local[p] = self.local_fn(p)
            except OSError:
                self.local[p] = None
            if not self.local[p]:
                self.cost["local_failed"] += 1
        self.cost["local_s"] = round(time.monotonic() - t, 1)
        if not self.network:
            return
        t = time.monotonic()
        todo = sorted(self._want_remote.items())

        def one(item):
            (cid, path), rf = item
            try:
                return (cid, path), self.remote_fn(cid, rf, self.revisions.get(cid))
            except Exception as exc:  # noqa: BLE001 — a failed read is an unproven pair
                log.debug("range read %s %s: %s", cid, path, exc)
                return (cid, path), None

        with ThreadPoolExecutor(max_workers=PARALLEL) as ex:
            for key, ident in ex.map(one, todo):
                self.cost["range_reads"] += 1
                self.remote[key] = ident
                if not ident:
                    self.cost["range_failed"] += 1
        self.cost["range_s"] = round(time.monotonic() - t, 1)

    def match_for(self, cid: str) -> PR.Match:
        """The truth's match rule (design option A) for one release's files."""

        def match(rf: ID.RemoteFile, inv: PR.Inventory) -> list:
            sha = (rf.sha256 or "").lower() or None
            out = [(lf, PR.RUNG_SHA) for lf in inv.by_sha.get(sha, [])] if sha else []
            seen = {id(lf) for lf, _ in out}
            if not rf.size_exact:
                for lf in inv.near_size(rf.size):
                    if id(lf) in seen or (sha and lf.sha256):
                        continue
                    if lf.name.lower() == rf.name.lower() and not ID.is_generic_name(rf.name):
                        out.append((lf, RUNG_NAME_NEAR))
                return out
            for lf in inv.by_size.get(rf.size, []):
                if id(lf) in seen or (sha and lf.sha256):
                    continue
                rid = rf.identity or self.remote.get((cid, rf.path))
                lid = lf.identity or self.local.get(lf.real_path)
                if rid and lid:
                    if rid == lid:
                        out.append((lf, RUNG_PROVEN))
                    continue
                self.unproven.add((cid, rf.path, lf.real_path))
                if lf.name.lower() == rf.name.lower() and not ID.is_generic_name(rf.name):
                    out.append((lf, RUNG_UNPROVEN))
            return out

        return match


def _remote_identity(cid: str, rf: ID.RemoteFile, revision: Optional[str]) -> Optional[str]:
    """The 2 MiB identity of a remote file through its source's adapter
    (``Source.remote_identity``: HTTP Range reads where the source has them)."""
    from types import SimpleNamespace

    from .sources import source_of

    src = source_of(cid)
    if src is None:
        return None
    return src.remote_identity(SimpleNamespace(ref=cid.split(":", 1)[-1], revision=revision), rf)


def _main_files(cid: str, files: list[ID.RemoteFile]) -> list[ID.RemoteFile]:
    by = {f.path: f for f in files}
    return [by[p] for s_ in PR.release_sets(cid, files) for v in s_["variants"]
            for p in v.get("main_files") or [] if p in by]


def _activated_reals() -> Optional[set[str]]:
    """realpaths of every ACTIVATED bundle's files; None when the bundles
    could not be read (then the metric is not measured, never 0)."""
    from pathlib import Path

    from .bundle import scan_bundles

    out: set[str] = set()
    try:
        for b in scan_bundles():
            if (b.qualification or {}).get("activated") is not True:
                continue
            for bf in b.files:
                out.add(os.path.realpath(Path(b.path) / "files" / bf.name))
    except Exception as exc:  # noqa: BLE001 — unreadable: not measured
        log.warning("bundles unreadable, activated bundles not measured: %s", exc)
        return None
    return out


def _here_reals(pr: dict) -> set[str]:
    return {a["real_path"] for s_ in pr["sets"] for v in s_["variants"]
            if v["state"] == PR.HERE for a in v["at"] if a.get("real_path")}


def _smallest_here(pr: dict) -> int:
    return min((v["bytes"] or 0 for s_ in pr["sets"] for v in s_["variants"]
                if v["state"] == PR.HERE), default=0)


def _today(state: Optional[str]) -> str:
    return {"present": PR.HERE, "absent": PR.ABSENT, "gone": PR.ABSENT}.get(
        str(state or ""), PR.UNKNOWN)


def _score(pred: dict[str, str], truth: dict[str, dict], *,
           activated: Optional[set[str]], unproven: set[str] = frozenset(),
           offers_rest: Optional[dict[str, bool]] = None) -> dict:
    """One column of the table: ``pred`` cid -> row state, against the truth.

    A row whose truth rests on a same-size pair no proof decided (``unproven``)
    is not scored: it is counted under ``rows_not_measured``, never as right."""
    scored = {c: s for c, s in pred.items() if c not in unproven}
    here = [c for c, s in pred.items() if s == PR.HERE]
    false_here = [c for c in here if c in scored and truth[c]["state"] != PR.HERE]
    false_absent = [c for c, s in scored.items() if s in (PR.ABSENT, PR.UNKNOWN)
                    and truth[c]["state"] in (PR.HERE, PR.PARTLY)]
    coldish = (PR.COLD, PR.PARKED)
    partly_true = [c for c, t in truth.items() if t["state"] == PR.PARTLY and c in scored]
    out = {
        "rows_here": len(here),
        "rows_not_measured": len(set(pred) & set(unproven)),
        "false_here": len(false_here),
        "false_here_raid_copy": sum(1 for c in false_here if truth[c]["state"] in coldish),
        "false_absent": len(false_absent),
        "false_absent_lead_here": sum(1 for c in false_absent if truth[c]["state"] == PR.HERE),
        "false_absent_activated_bundles": (
            sum(1 for c in false_absent if _here_reals(truth[c]) & activated)
            if activated is not None else NOT_MEASURED),
        "redownload_bytes_false_absent": sum(_smallest_here(truth[c]) for c in false_absent),
        "rows_cold_or_parked": sum(1 for s in pred.values() if s in coldish),
        "false_cold": sum(1 for c, s in scored.items()
                          if s in coldish and truth[c]["state"] not in coldish),
        "cold_missed": sum(1 for c, t in truth.items()
                           if c in scored and t["state"] in coldish
                           and pred.get(c) not in coldish),
        "rows_partly": sum(1 for s in pred.values() if s == PR.PARTLY),
        "truly_partly": len(partly_true),
        "truly_partly_no_try": sum(1 for c in partly_true if pred.get(c) == PR.HERE),
        "partly_offering_the_rest": (sum(1 for v in offers_rest.values() if v)
                                     if offers_rest is not None else NOT_MEASURED),
        "examples": {"false_here": sorted(false_here)[:12],
                     "false_absent": sorted(false_absent)[:12],
                     "not_measured": sorted(set(pred) & set(unproven))[:12]},
    }
    if offers_rest is not None:
        out["partly_without_an_offer"] = sorted(c for c, v in offers_rest.items() if not v)
    return out


def _archived(rf: Optional[ID.RemoteFile], ledger: PR.Ledger,
              stat: Callable = os.stat) -> Optional[bool]:
    """Is this file's ledger copy really there: the archive file its sha names
    exists at the file's size. None when the ledger names no archive path."""
    sha = (rf.sha256 or "").lower() if rf is not None else ""
    path = ledger.archive.get(sha) if sha else None
    if not path:
        return None
    try:
        st = stat(path)
    except OSError:
        return False
    return st.st_size == rf.size if rf.size_exact else abs(st.st_size - rf.size) <= PR.NEAR_BYTES


def copy_same(cid: str, rf: ID.RemoteFile, lf: PR.Local, proofs: "Proofs") -> Optional[bool]:
    """Is THIS local copy the remote file? The eval's own rule, one copy at a
    time and with no rung order (independent of presence.at, so a bug in
    at's order shows up as a disagreement): sha256 where both sides know it,
    else the 2 MiB identity (cached or proven), else — a source that rounds
    its sizes — distinctive name + size within its rounding [I]. None when
    nothing decides."""
    rs = (rf.sha256 or "").lower()
    if rs and lf.sha256:
        return rs == lf.sha256
    if not rf.size_exact:
        if abs(lf.size - rf.size) > PR.NEAR_BYTES:
            return False
        return lf.name.lower() == rf.name.lower() and not ID.is_generic_name(rf.name)
    if lf.size != rf.size:
        return False
    rid = rf.identity or proofs.remote.get((cid, rf.path))
    lid = lf.identity or proofs.local.get(lf.real_path)
    if rid and lid:
        return rid == lid
    return None


def _copies(rf: ID.RemoteFile, inv: PR.Inventory) -> list[PR.Local]:
    """Every local file that could be a copy: the same sha or the same size."""
    sha = (rf.sha256 or "").lower()
    pool = {id(lf): lf for lf in (inv.by_sha.get(sha, []) if sha else [])}
    for lf in (inv.by_size.get(rf.size, []) if rf.size_exact else inv.near_size(rf.size)):
        pool[id(lf)] = lf
    return list(pool.values())


def hot_copy(cid: str, rf: Optional[ID.RemoteFile], inv: PR.Inventory,
             proofs: "Proofs") -> bool:
    """Does a HOT local copy of this file exist (the eval's own rule)?"""
    return rf is not None and any(lf.tier == PR.HOT and copy_same(cid, rf, lf, proofs)
                                  for lf in _copies(rf, inv))


def variant_check(cid: str, files: list[ID.RemoteFile], inv: PR.Inventory,
                  ledger: PR.Ledger, proofs: "Proofs") -> dict[str, Optional[str]]:
    """Each variant's state by :func:`copy_same` — here (every main file has
    a hot copy) · parked (every main file's sha is a ledger hash) · cold
    (every main file has a copy) · absent — or None when a copy nothing
    decided could change it. Shares only the variants with presence."""
    by = {f.path: f for f in files}
    out: dict[str, Optional[str]] = {}
    for s_ in PR.release_sets(cid, files):
        for v in s_["variants"]:
            hot, anyc, parked, unsure = [], [], [], False
            for p in v.get("main_files") or []:
                rf = by.get(p)
                verdicts = [(lf, copy_same(cid, rf, lf, proofs)) for lf in _copies(rf, inv)] \
                    if rf is not None else []
                h = any(t and lf.tier == PR.HOT for lf, t in verdicts)
                hot.append(h)
                anyc.append(any(t for _lf, t in verdicts))
                parked.append(bool(rf is not None and rf.sha256
                                   and rf.sha256.lower() in ledger.sha))
                unsure = unsure or (not h and any(t is None for _lf, t in verdicts))
            if not hot:
                state = PR.ABSENT
            elif all(hot):
                state = PR.HERE
            elif all(parked):
                state = PR.PARKED
            elif all(anyc):
                state = PR.COLD
            else:
                state = PR.ABSENT
            out[PR.variant_key(v)] = None if unsure and state != PR.HERE else state
    return out


def parked_refusals(lists: dict[str, list[ID.RemoteFile]], ledger: PR.Ledger, *,
                    inv: Optional[PR.Inventory] = None,
                    has_hot_copy: Optional[Callable[[str, ID.RemoteFile], bool]] = None,
                    stat: Callable = os.stat) -> dict:
    """Over EVERY stored file list: the releases a download of their model
    would refuse — a LEAD set (presence._leads: the model, never a shared
    codec or a part) has a PARKED variant: every main file's sha256 is a
    ledger file and no hot copy of it is here (``inv``; none when omitted) —
    and the ledger unit the refusal names.

    ``false`` is MEASURED: a refusal is false when a refused main file's
    archive copy (the path its ledger sha names) is missing or has another
    size, or when ``has_hot_copy`` (the eval's own per-copy rule) finds a hot
    copy of it — a refusal must never stand in front of a model that is
    here. A refusal whose ledger names no archive path is ``not_measured``."""
    inv = inv if inv is not None else PR.Inventory()
    hits = []
    false = not_measured = 0
    for cid, files in lists.items():
        pr = PR.release_presence(cid, files, inv, ledger)
        by = {f.path: f for f in files}
        refused = [v for s_ in pr["sets"] if s_["lead"] for v in s_["variants"]
                   if v["state"] == PR.PARKED and v["parked"]]
        if not refused:
            continue
        mains = [by.get(p) for v in refused for p in v["key"].split("|") if p]
        there = [_archived(rf, ledger, stat) for rf in mains]
        hot = bool(has_hot_copy) and any(has_hot_copy(cid, rf) for rf in mains if rf)
        verdict = (False if hot or any(t is False for t in there)
                   else None if any(t is None for t in there) else True)
        false += verdict is False
        not_measured += verdict is None
        hits.append({"catalog_id": cid, "ledger_units": sorted({v["parked"]["rel"]
                                                                for v in refused}),
                     "archive_copy": {True: "there", False: "MISSING", None: NOT_MEASURED}[
                         None if verdict is None else not any(t is False for t in there)],
                     "hot_copy": hot})
    return {"lists": len(lists), "refusals": len(hits), "false": false,
            "not_measured": not_measured,
            "basis": "a refusal needs every main file of a lead-set variant to equal a "
                     "ledger hash (sha256) and no hot copy here; it is false when that "
                     "file's archive copy is missing or another size, or a hot copy of it "
                     "is here by the eval's own per-copy rule",
            "rows": hits}


def _variant_agreement(ids: Iterable[str], lists: dict, truth: dict, inv: PR.Inventory,
                       ledger: PR.Ledger, proofs: "Proofs") -> dict:
    """The truth's variant states against :func:`variant_check` — the eval's
    independent per-copy rule. A disagreement is a bug in one of them."""
    agree = disagree = unmeasured = 0
    examples = []
    for cid in ids:
        mine = variant_check(cid, lists[cid], inv, ledger, proofs)
        for s_ in truth[cid]["sets"]:
            for v in s_["variants"]:
                other = mine.get(v["key"])
                if other is None:
                    unmeasured += 1
                elif other == v["state"]:
                    agree += 1
                else:
                    disagree += 1
                    if len(examples) < 20:
                        examples.append({"catalog_id": cid, "variant": v["main"],
                                         "truth": v["state"], "per_copy": other})
    return {"variants": agree + disagree + unmeasured, "agree": agree,
            "disagree": disagree, "not_measured": unmeasured, "examples": examples}


def _set_shas(files: list[ID.RemoteFile], s_: dict) -> set[str]:
    by = {f.path: f for f in files}
    return {by[p].sha256 for v in s_["variants"] for p in v["key"].split("|")
            if p in by and by[p].sha256}


def lead_report(lists: dict[str, list[ID.RemoteFile]], presence: dict[str, dict]) -> dict:
    """How the lead sets were chosen — the one decision the truth cannot
    check, because truth and shadow share :func:`presence.release_presence`.

    Per release with several sets: the Try sheet's strict lead, or the
    largest model sets. ``lead_shared_elsewhere``: a lead set whose main
    file's sha256 is listed by another release BESIDE OTHER MODELS (none of
    this release's own) — the shape of a shared codec, vocoder or encoder,
    and also of a repack's weights; ``decides`` = such a lead decides the
    row (its state is the row's here / parked / cold)."""
    sets_of = {}
    for cid, files in lists.items():
        pr = presence.get(cid)
        if pr is None:
            pr = PR.release_presence(cid, files, PR.Inventory(), PR.Ledger())
        sets_of[cid] = [(s_, _set_shas(files, s_)) for s_ in pr["sets"]]
    holders: dict[str, set[str]] = {}
    for cid, ss in sets_of.items():
        for _s, shas in ss:
            for h in shas:
                holders.setdefault(h, set()).add(cid)

    def others_models(cid: str, h: str) -> set[str]:
        return set().union(*[shas for s_, shas in sets_of[cid]
                             if h not in shas and not s_["part"]] or [set()])

    multi = strict = largest = 0
    shared, decides = [], []
    for cid, pr in presence.items():
        ss = sets_of.get(cid) or []
        if len(ss) < 2:
            continue
        multi += 1
        if ss[0][0]["strict_lead"] and ss[0][0]["lead"]:
            strict += 1
            continue
        largest += 1
        for s_, shas in ss:
            if not s_["lead"]:
                continue
            mine_hit = False
            for h in shas:
                mine = others_models(cid, h)
                for o in holders.get(h, set()) - {cid}:
                    theirs = others_models(o, h)
                    if theirs and not (mine & theirs):
                        mine_hit = True
                        break
                if mine_hit:
                    break
            if mine_hit:
                shared.append({"catalog_id": cid, "lead": s_["model"], "state": s_["state"]})
                if s_["state"] != PR.ABSENT and pr["state"] == s_["state"]:
                    decides.append(cid)
    return {"multi_set_releases": multi, "strict_lead": strict, "largest_sets": largest,
            "lead_shared_elsewhere": len(shared), "decides_the_row": len(decides),
            "decided_rows": sorted(decides), "examples": shared[:20]}


def _case(cid: str, db, inv: PR.Inventory, ledger: PR.Ledger, proofs: Proofs,
          files: list[ID.RemoteFile], row: Optional[dict]) -> dict:
    from . import try_choices as TC
    from .judgement import default_files

    shadow = PR.release_presence(cid, files, inv, ledger)
    truth = PR.release_presence(cid, files, inv, ledger, match=proofs.match_for(cid))
    no_row = row is None
    stand_in = ({"catalog_id": cid, "display_name": cid.split(":", 1)[-1], "modality": None}
                if no_row else None)
    try:
        c = TC.choices(cid, db=db, network=False, presence=shadow, row=stand_in,
                       files=default_files(cid, [(f.path, f.size, f.role) for f in files]))
        sheet = [{k: o.get(k) for k in ("id", "label", "presence", "offer", "recommended",
                                         "size_text")}
                 for o in c["quality"]["options"]]
    except Exception as exc:  # noqa: BLE001 — a case is reported, never fatal
        sheet = [{"error": repr(exc)}]

    def sets(pr):
        return [{"model": s_["model"], "state": s_["state"],
                 "variants": [{"main": v["main"], "state": v["state"],
                               "at": [a["local"] for a in v["at"] if a["local"]]}
                              for v in s_["variants"]]} for s_ in pr["sets"]]

    return {"catalog_id": cid, "row": not no_row,
            "today": (row or {}).get("install_state") if not no_row else None,
            "shadow": shadow["state"], "truth": truth["state"],
            "shadow_sets": sets(shadow), "truth_sets": sets(truth), "try_sheet": sheet}


def evaluate(*, network: bool = True, cases: Iterable[str] = (),
             db=None, remote_fn: Optional[Callable] = None,
             local_fn: Optional[Callable] = None,
             with_offers: bool = True) -> dict:
    """The table. Read-only; ``network`` False leaves unproven pairs to B's rule."""
    from contextlib import nullcontext

    from .reconcile import read_only_db

    t0 = time.monotonic()
    ctx = nullcontext(db) if db is not None else read_only_db()
    with ctx as rdb:
        rows = {r["catalog_id"]: dict(r) for r in rdb.fetchall(
            "SELECT catalog_id, install_state, status FROM model_discoveries")}
        lists = PR.stored_lists(rdb)
        revisions = {r["catalog_id"]: r["revision"] for r in rdb.fetchall(
            "SELECT catalog_id, revision FROM model_release_manifests")}
        ledger = PR.load_ledger()
        inv = PR.load_inventory(rdb, ledger=ledger)
        ids = sorted(c for c in rows if lists.get(c))
        case_files: dict[str, list[ID.RemoteFile]] = {}
        for cid in cases:
            if lists.get(cid):
                case_files[cid] = lists[cid]
            elif network:
                m = ID.fetch_manifest(cid)          # read, never stored
                if m is not None and m.ok:
                    case_files[cid] = m.files
                    revisions.setdefault(cid, m.revision)
        proofs = Proofs(inv, revisions, network=network, remote_fn=remote_fn,
                        local_fn=local_fn)
        for cid in set(ids) | set(case_files):
            fs = case_files.get(cid) or lists[cid]
            proofs.collect(cid, _main_files(cid, fs))
        proofs.run()

        shadow = {c: PR.release_presence(c, lists[c], inv, ledger) for c in ids}
        truth = {c: PR.release_presence(c, lists[c], inv, ledger, match=proofs.match_for(c))
                 for c in ids}
        activated = _activated_reals()
        offers: Optional[dict[str, bool]] = None
        if with_offers:
            from . import try_choices as TC

            offers = {}
            for c in ids:
                if shadow[c]["state"] != PR.PARTLY:
                    continue
                try:
                    ch = TC.choices(c, db=rdb, network=False, presence=shadow[c])
                    offers[c] = any(o.get("offer") == "download"
                                    for o in ch["quality"]["options"])
                except Exception as exc:  # noqa: BLE001
                    log.debug("try sheet of %s: %s", c, exc)
                    offers[c] = False
        today = {c: _today(rows[c].get("install_state")) for c in ids}
        refusals = parked_refusals(
            lists, ledger, inv=inv,
            has_hot_copy=lambda cid, rf: hot_copy(cid, rf, inv, proofs))
        check = _variant_agreement(ids, lists, truth, inv, ledger, proofs)
        unproven = {c for c, _p, _r in proofs.unproven}
        out = {
            "rows": len(rows), "rows_with_file_list": len(ids),
            "lists": len(lists),
            "today": _score(today, truth, activated=activated, unproven=unproven),
            "shadow": _score({c: p["state"] for c, p in shadow.items()}, truth,
                             activated=activated, unproven=unproven, offers_rest=offers),
            "leads": lead_report(lists, {c: shadow[c] for c in ids}),
            "variant_check": check,
            "truth": {"rows": dict(Counter(t["state"] for t in truth.values())),
                      "rule": "sha256 (both known) · exact size + 2 MiB identity (Range-"
                              "proven) · Civitai: distinctive name + size within 4 KiB [I]",
                      "unproven_pairs": len(proofs.unproven), **proofs.cost},
            "shadow_rows": dict(Counter(p["state"] for p in shadow.values())),
            "parked": {**ledger.summary(), **{k: v for k, v in refusals.items()
                                              if k != "rows"},
                       "refused": refusals["rows"]},
            "cases": [_case(c, rdb, inv, ledger, proofs, case_files[c],
                            dict(rows[c]) if c in rows else None)
                      for c in cases if c in case_files],
            "cases_unread": [c for c in cases if c not in case_files],
            "seconds": round(time.monotonic() - t0, 1),
        }
    return out


__all__ = ["NOT_MEASURED", "Proofs", "copy_same", "evaluate", "hot_copy", "lead_report",
           "parked_refusals", "variant_check"]
