# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The diff map between two versions of one file — which pages /
#   slides / passages were added, removed or changed, and which claims came or
#   went. Read-only: nothing here touches the knowledge graph or the files
#   tables. okuro.files.store owns the versions themselves.
# index: const VECTOR_SAME | const TEXT_SAME | def diff_versions | _pair_units |
#        _similarity | _load_vectors | _unit_diff | _claim_set | _scheme
# AGENT_HEADER_END -->
"""What changed between v1 and v2 of a document.

Units are paired in four passes; each pass only sees what the earlier ones
left unpaired:

    1. identical text (whitespace ignored)          → unchanged
    2. same locator AND similar enough               → changed
    3. most similar remaining pair, anywhere         → changed (moved too)
    4. leftover units at the same page/slide number  → changed (rewritten slot)

"Similar enough" is cosine ≥ :data:`VECTOR_SAME` between the two stored
vectors (vec_file_units — same table, same embedder, so one embedding space),
or, when either unit has no vector yet, a word-level difflib ratio ≥
:data:`TEXT_SAME`. Locators only decide WHERE to look first: a slide inserted
in the middle shifts every later number, and pass 3 still finds the moved
slides. Whatever stays unpaired is added (new) or removed (old).

Claims: the set of (subject, predicate, object) each version stands for —
``okuro.files.store.CLAIMS_SQL``, the same rows ``claim_count`` counts: live
KG triples citing its evidence artifact plus ``file_claims`` (what its own
extraction said; the KG stores a repeated claim once, citing the first
artifact). Removing a v1-only claim from the KG is NOT done here — that is
the owner's call.
"""

from __future__ import annotations

import difflib
import math
import re
from array import array
from typing import Any, Optional

try:  # numpy is not a core dependency; it only makes big diffs faster
    import numpy as _np
except ImportError:  # pragma: no cover — exercised on a numpy-less install
    _np = None

from okuro.db import get_db
from okuro.files.extract import CONTAINER_KINDS

#: Cosine at or above which two units are "the same unit, maybe edited".
VECTOR_SAME = 0.85
#: Word-level difflib ratio used instead when a unit has no vector yet.
TEXT_SAME = 0.5
#: Lines of unified diff shown per changed unit.
DIFF_MAX_LINES = 30
#: Characters of unit text shown per added / removed unit.
TEXT_PREVIEW = 500

_PAGE_RE = re.compile(r"^(page|slide) (\d+)")
_TIME_RE = re.compile(r"^\d{1,2}:\d{2}(:\d{2})?")


def _norm(text: str) -> str:
    return " ".join((text or "").split())


def _scheme(locator: Optional[str]) -> Optional[str]:
    """'page' / 'slide' / 'time' / 'part' / None — what a locator counts."""
    if not locator:
        return None
    m = _PAGE_RE.match(locator)
    if m:
        return m.group(1)
    if _TIME_RE.match(locator):
        return "time"
    return "part"


def _unit_vec(blob: bytes):
    """float32 bytes → a unit-length vector (numpy array, or a list without numpy)."""
    if _np is not None:
        v = _np.frombuffer(blob, dtype=_np.float32)
        n = float(_np.linalg.norm(v))
        return v / n if n > 0 else None
    v = array("f")
    v.frombytes(blob)
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v] if n > 0 else None


def _dot(a, b) -> float:
    if _np is not None:
        return float(a @ b)
    return sum(x * y for x, y in zip(a, b))


def _load_vectors(db, unit_ids: list[str]) -> dict[str, Any]:
    """unit id → unit-length vector. {} when the vec table is absent."""
    from okuro.files.store import VEC_TABLE

    out: dict[str, Any] = {}
    for i in range(0, len(unit_ids), 500):
        part = unit_ids[i:i + 500]
        marks = ",".join("?" * len(part))
        try:
            rows = db.fetchall(f"SELECT id, embedding FROM {VEC_TABLE} WHERE id IN ({marks})", tuple(part))
        except Exception:  # noqa: BLE001 — table absent on a fresh DB
            return {}
        for r in rows:
            v = _unit_vec(r["embedding"])
            if v is not None:
                out[r["id"]] = v
    return out


class _Sim:
    """Similarity between an old and a new unit — cosine when both have a
    vector of the same size, else a word-level difflib ratio."""

    def __init__(self, old: list[dict], new: list[dict], vecs: dict[str, Any]):
        self.old, self.new, self.vecs = old, new, vecs
        self.words_old = [u["norm"].split() for u in old]
        self.words_new = [u["norm"].split() for u in new]
        self.vector_pairs = 0
        self.text_pairs = 0

    def __call__(self, i: int, j: int) -> tuple[float, float, str]:
        """``(similarity, threshold, measure)``."""
        a, b = self.vecs.get(self.old[i]["id"]), self.vecs.get(self.new[j]["id"])
        if a is not None and b is not None and len(a) == len(b):
            self.vector_pairs += 1
            return _dot(a, b), VECTOR_SAME, "vector"
        self.text_pairs += 1
        sm = difflib.SequenceMatcher(None, self.words_old[i], self.words_new[j], autojunk=False)
        if sm.real_quick_ratio() < TEXT_SAME or sm.quick_ratio() < TEXT_SAME:
            return 0.0, TEXT_SAME, "text"
        return sm.ratio(), TEXT_SAME, "text"


def _pair_units(old: list[dict], new: list[dict], sim: _Sim) -> tuple[list[tuple], set, set]:
    """Returns ``(pairs, old_left, new_left)``; a pair is
    ``(i, j, similarity, measure, matched_by)``."""
    pairs: list[tuple] = []
    old_left = set(range(len(old)))
    new_left = set(range(len(new)))

    def take(i, j, s, measure, how):
        pairs.append((i, j, s, measure, how))
        old_left.discard(i)
        new_left.discard(j)

    # 1 — identical text: prefer the same locator, then the nearest position.
    by_text: dict[str, list[int]] = {}
    for j in sorted(new_left):
        by_text.setdefault(new[j]["norm"], []).append(j)
    for i in sorted(old_left):
        cands = [j for j in by_text.get(old[i]["norm"], []) if j in new_left]
        if cands:
            j = min(cands, key=lambda j: (new[j]["locator"] != old[i]["locator"], abs(j - i)))
            take(i, j, 1.0, "identical", "text")

    # 2 — same locator, similar enough.
    new_by_loc: dict[str, int] = {}
    for j in sorted(new_left):
        if new[j]["locator"]:
            new_by_loc.setdefault(new[j]["locator"], j)
    for i in sorted(old_left):
        j = new_by_loc.get(old[i]["locator"] or "")
        if j is None or j not in new_left:
            continue
        s, thr, measure = sim(i, j)
        if s >= thr:
            take(i, j, s, measure, "locator")

    # 3 — most similar remaining pair anywhere (greedy on margin over threshold).
    cands = []
    for i in old_left:
        for j in new_left:
            s, thr, measure = sim(i, j)
            if s >= thr:
                cands.append((s - thr, -abs(i - j), i, j, s, measure))
    cands.sort(reverse=True)
    for _m, _d, i, j, s, measure in cands:
        if i in old_left and j in new_left:
            take(i, j, s, measure, "similarity")

    # 4 — the same page / slide number (or the only unit) left over on both
    #     sides: that slot was rewritten. Not for 'part N' chunks or timestamps,
    #     whose numbers say nothing about content.
    for i in sorted(old_left):
        loc, scheme = old[i]["locator"], _scheme(old[i]["locator"])
        if scheme in ("page", "slide"):
            j = next((j for j in sorted(new_left) if new[j]["locator"] == loc), None)
        elif scheme is None and len(old) == 1 and len(new) == 1 and new_left:
            j = next(iter(new_left))
        else:
            j = None
        if j is not None:
            s, _thr, measure = sim(i, j)
            take(i, j, s, measure, "position")
    return pairs, old_left, new_left


def _split(text: str) -> list[str]:
    lines = [ln.rstrip() for ln in (text or "").splitlines() if ln.strip()]
    if len(lines) <= 3:  # a slide or a one-paragraph unit: compare sentences instead
        lines = [s for s in re.split(r"(?<=[.!?;:])\s+", _norm(text)) if s]
    return lines


def _unit_diff(a: str, b: str) -> tuple[list[str], bool]:
    """Compact unified diff (no file headers, one line of context), capped."""
    out = []
    for line in difflib.unified_diff(_split(a), _split(b), lineterm="", n=1):
        if line.startswith(("---", "+++")):
            continue
        out.append(line if len(line) <= 300 else line[:299] + "…")
    truncated = len(out) > DIFF_MAX_LINES
    return out[:DIFF_MAX_LINES], truncated


def _claim_set(db, row: dict) -> set[tuple[str, str, str]]:
    """The claims one version stands for — the same rows claim_count counts."""
    from okuro.files.store import CLAIMS_SQL

    return {(r["subject"], r["predicate"], r["object"])
            for r in db.fetchall(CLAIMS_SQL.format(marks="?"), (row["id"], row["id"]))}


def _side(row: dict) -> dict:
    return {k: row.get(k) for k in ("id", "title", "filename", "version", "created_at",
                                    "unit_count", "is_current")}


def _preview(u: dict) -> dict:
    t = u["text"] or ""
    return {"unit_idx": u["unit_idx"], "locator": u["locator"],
            "text": t if len(t) <= TEXT_PREVIEW else t[:TEXT_PREVIEW - 1] + "…"}


def diff_versions(old_id: str, new_id: Optional[str] = None) -> dict[str, Any]:
    """Diff map from ``old_id`` to ``new_id`` (two versions of ONE file).

    ``new_id`` omitted: ``old_id`` is taken as the NEWER side and compared
    against the version it replaced. Raises KeyError (unknown id) or
    ValueError (different lineage, a container, no earlier version).
    """
    from okuro.files.store import get_file

    db = get_db()
    if new_id is None:
        newer = get_file(old_id, db=db)
        if not newer.get("supersedes_id"):
            raise ValueError(f"'{newer['title']}' is the first version — nothing to compare against")
        old_row, new_row = get_file(newer["supersedes_id"], db=db), newer
    else:
        old_row, new_row = get_file(old_id, db=db), get_file(new_id, db=db)
    if old_row["id"] == new_row["id"]:
        raise ValueError("pick two different versions")
    if old_row["kind"] in CONTAINER_KINDS or new_row["kind"] in CONTAINER_KINDS:
        raise ValueError("a zip or folder has no versions — compare the files inside it")
    if old_row["lineage_id"] != new_row["lineage_id"]:
        raise ValueError(f"'{old_row['title']}' and '{new_row['title']}' are not versions of the same file")

    def units(fid):
        return [dict(r, norm=_norm(r["text"])) for r in db.fetchall(
            "SELECT id, unit_idx, locator, text FROM file_units WHERE file_id = ? ORDER BY unit_idx",
            (fid,))]

    old_u, new_u = units(old_row["id"]), units(new_row["id"])
    sim = _Sim(old_u, new_u, _load_vectors(db, [u["id"] for u in old_u + new_u]))
    pairs, old_left, new_left = _pair_units(old_u, new_u, sim)

    changed, unchanged = [], 0
    for i, j, s, measure, how in sorted(pairs, key=lambda p: p[1]):
        a, b = old_u[i], new_u[j]
        if a["norm"] == b["norm"]:
            unchanged += 1
            continue
        diff, truncated = _unit_diff(a["text"], b["text"])
        changed.append({"old_locator": a["locator"], "new_locator": b["locator"],
                        "old_unit_idx": a["unit_idx"], "new_unit_idx": b["unit_idx"],
                        "similarity": round(s, 3), "measure": measure, "matched_by": how,
                        "diff": diff, "diff_truncated": truncated})
    added = [_preview(new_u[j]) for j in sorted(new_left)]
    removed = [_preview(old_u[i]) for i in sorted(old_left)]

    c_old, c_new = _claim_set(db, old_row), _claim_set(db, new_row)

    def as_dict(t):
        return {"subject": t[0], "predicate": t[1], "object": t[2]}

    claims_note = None
    if c_old and not c_new:
        claims_note = (f"v{new_row['version']} has no claims yet — extract claims on it to compare")

    return {
        "old": _side(old_row),
        "new": _side(new_row),
        "summary": {
            "units_old": len(old_u), "units_new": len(new_u),
            "added": len(added), "removed": len(removed), "changed": len(changed),
            "unchanged": unchanged,
            # share of the OLD version's units that survive word for word
            "percent_unchanged": round(100.0 * unchanged / len(old_u), 1) if old_u else None,
            "claims_old": len(c_old), "claims_new": len(c_new),
            "claims_added": len(c_new - c_old) if not claims_note else 0,
            "claims_removed": len(c_old - c_new) if not claims_note else 0,
            "claims_kept": len(c_old & c_new),
        },
        "method": {"vector_threshold": VECTOR_SAME, "text_threshold": TEXT_SAME,
                   "vector_pairs": sim.vector_pairs, "text_pairs": sim.text_pairs},
        "added": added,
        "removed": removed,
        "changed": changed,
        "claims": {
            "added": [] if claims_note else [as_dict(t) for t in sorted(c_new - c_old)],
            "removed": [] if claims_note else [as_dict(t) for t in sorted(c_old - c_new)],
            "kept": len(c_old & c_new),
            "note": claims_note,
        },
    }


__all__ = ["diff_versions", "VECTOR_SAME", "TEXT_SAME"]
