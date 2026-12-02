# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The GPU page's memory (owner 2026-11-06: "the plan needs to keep the
#          historical data, i need to scroll back, and i need a statistics
#          overview"). What each graphics card DID — the plan's scroll-back —
#          and where the GPU time went over a period: busy share, hours per kind
#          of work, the models that took the most time, items done / failed,
#          items that had to wait for room. Only data okuro already keeps:
#          finished Make work (make_jobs) and the GPU owner's lease ledger.
# index:
#   def subject_kind   (a lease subject -> kind of work)
#   def make_spans / lease_spans / work_spans   (rows -> spans — pure)
#   def union_s        (seconds covered by spans, overlaps once)
#   def past_lanes     (spans -> timeline lanes for one window — pure)
#   def stats          (spans -> where the GPU time went — pure)
#   def gather         (reads make_jobs + the lease ledger — the only I/O)
# AGENT_HEADER_END -->
"""What each graphics card did, and where the GPU time went.

A SPAN is one piece of work on one card: ``{gpu, kind, start, end, subject,
source, state, waited}``.

=========  =====================================================  =================
source     what it is                                             since
=========  =====================================================  =================
make       a Make item (picture, video, sound …) from start to    2026-09-30; its
           end — real work                                        card since
                                                                  2026-11-05
lease      a model okuro loaded to answer (language, vision,      2026-08-08
           speech) or a GPU job, from load to unload
=========  =====================================================  =================

A ComfyUI runtime's own booking and okuro's standing helpers are NOT work:
the Make items are the runtime's work, the standing helpers are always there.
A Make item from before okuro recorded its card (``ran_on``) is never guessed
onto a card — it sits in its own lane, "card not recorded".
"""

from __future__ import annotations

import json
import logging
import math
import sqlite3
from pathlib import Path
from typing import Iterable, Optional

from okuro.resolve import coerce
from okuro.web.gpu_plain import JOB_LEASES, KINDS, _kind_for_make, _model_name, _pack, _ts, kind_of_ref, quiet_bands

log = logging.getLogger(__name__)

#: the longest window one request may ask for
MAX_WINDOW_S = 92 * 86400
#: the lane for work whose card okuro did not record
UNKNOWN_CARD = "card not recorded"
#: lease kinds that are work (gpu_page.allowed_by); runtime + standing are not
WORK_LEASES = {"serving", *JOB_LEASES}
#: a lease that ended (gpu_page._LEASE_END)
LEASE_END = {"released", "expired", "evicted", "killed"}
#: two spans of one kind closer than this (or 1/300 of the window) read as one block
MERGE_S = 10 * 60
#: the top models listed per card
TOP_N = 5


def subject_kind(subject: Optional[str]) -> str:
    """A lease subject -> kind of work: ``text.qwen…`` text, ``vision.…``
    pictures, ``stt:faster-whisper`` listen, ``qwen3-tts-…`` speak."""
    s = str(subject or "").lower()
    head = s.split(":", 1)[0] if ":" in s else s.split(".", 1)[0]
    if head in ("stt", "asr") or "whisper" in s:
        return "listen"
    if head.startswith("tts") or "-tts" in s or "tts-" in s:
        return "speak"
    return kind_of_ref(s)


# ---- rows -> spans (pure) -----------------------------------------------------------

def make_spans(rows: Iterable[dict], gpu_of, lk=None) -> list[dict]:
    """Finished Make items (done / failed) as spans. ``gpu_of(runtime name)``
    -> card index or None."""
    out = []
    for r in rows:
        if r.get("state") not in ("done", "failed"):
            continue
        end = _ts(r.get("finished_at"))
        start = _ts(r.get("started_at"))
        if end is None or start is None or end < start:
            continue
        gpu = gpu_of(r.get("ran_on")) if r.get("ran_on") else None
        kind = _kind_for_make(r, lk)
        kind = coerce(kind, KINDS, "other", what="gpu_past.kind", severity=logging.DEBUG)
        out.append({"gpu": gpu, "kind": kind, "start": start, "end": end,
                    "subject": r.get("engine") or "", "source": "make", "state": r["state"],
                    "waited": bool(r.get("gpu_wait")), "id": f"make:{r.get('id')}"})
    return out


def lease_spans(rows: Iterable[dict], at: float) -> list[dict]:
    """Lease ledger rows (see :func:`gather`) as spans; a lease still held
    ends at ``at``."""
    out = []
    for r in rows:
        if r.get("allowed_by") not in WORK_LEASES:
            continue
        start = float(r["created_at"])
        if r.get("state") in LEASE_END:
            end = float(r.get("ended_at") or r.get("heartbeat_at") or start)
        elif r.get("state") == "active":
            end = at
        else:
            end = float(r.get("heartbeat_at") or start)
        if end < start:
            continue
        kind = subject_kind(r.get("subject"))
        if kind == "other" and r.get("allowed_by") == "serving":
            kind = "text"           # okuro's model gateway serves language models (a judge, a decider)
        kind = coerce(kind, KINDS, "other", what="gpu_past.kind", severity=logging.DEBUG)
        out.append({"gpu": r.get("gpu"), "kind": kind, "start": start,
                    "end": end, "subject": r.get("subject") or "", "source": "lease",
                    "state": "held", "waited": False, "id": f"lease:{r.get('lease_id')}"})
    return out


def work_spans(make_rows: Iterable[dict], lease_rows: Iterable[dict], gpu_of, *, at: float,
               lk=None) -> list[dict]:
    return make_spans(make_rows, gpu_of, lk) + lease_spans(lease_rows, at)


def _clip(spans: Iterable[dict], since: float, until: float) -> list[dict]:
    out = []
    for s in spans:
        a, b = max(s["start"], since), min(s["end"], until)
        if b > a or (b == a and since <= a <= until and s["end"] == s["start"]):
            out.append(dict(s, start=a, end=b))
    return out


def union_s(spans: Iterable[dict]) -> float:
    """Seconds covered by the spans — two that overlap count once."""
    total, cur_a, cur_b = 0.0, None, None
    for s in sorted(spans, key=lambda s: s["start"]):
        if cur_b is None or s["start"] > cur_b:
            if cur_b is not None:
                total += cur_b - cur_a
            cur_a, cur_b = s["start"], s["end"]
        else:
            cur_b = max(cur_b, s["end"])
    if cur_b is not None:
        total += cur_b - cur_a
    return total


# ---- the plan's scroll-back (pure) --------------------------------------------------

def _slot(kind: str) -> Optional[str]:
    """A kind's colour slot; "other" stays neutral — it never shares a colour
    with a named kind (KINDS gives it text's slot on the live page)."""
    return None if kind == "other" else KINDS[kind]["slot"]


def _verb(kind: str, loaded_only: bool) -> str:
    """What a kind of time is called: a model that was only LOADED is "ready
    to …" (it answered when asked), never "writing text" for 12 idle hours."""
    k = KINDS.get(kind, KINDS["other"])
    return (k.get("ready") or k["verb"]) if loaded_only else k["verb"]


def _label(kind: str, n_items: int, source: str) -> str:
    k = KINDS.get(kind, KINDS["other"])
    if source == "make":
        return f"{n_items} {k['plural']}" if n_items > 1 else k["noun"].capitalize()
    return _verb(kind, loaded_only=True)


def _merge(spans: list[dict], gap_s: float) -> list[dict]:
    """Spans of one kind and one source closer than ``gap_s`` become one block."""
    out: list[dict] = []
    for s in sorted(spans, key=lambda s: (s["kind"], s["source"], s["start"])):
        last = out[-1] if out else None
        if (last and last["kind"] == s["kind"] and last["source"] == s["source"]
                and s["start"] - last["end"] <= gap_s):
            last["end"] = max(last["end"], s["end"])
            last["n"] += 1
            last["failed"] += s["state"] == "failed"
            last["models"].add(s["subject"])
            continue
        out.append(dict(s, n=1, failed=int(s["state"] == "failed"), models={s["subject"]}))
    return out


def past_lanes(spans: list[dict], since: float, until: float, cards: dict[int, str], *,
               names=None) -> dict:
    """The timeline lanes for [since, until]: one lane per card (and one for
    work with no recorded card, only when there is some). Blocks carry the
    page's PlainBlock shape (state "past") plus ``n``, ``failed`` and the
    models' names."""
    gap = max(MERGE_S, (until - since) / 300)
    clipped = _clip(spans, since, until)
    lanes = []
    keys: list[Optional[int]] = sorted(cards) + ([None] if any(s["gpu"] not in cards for s in clipped) else [])
    for g in keys:
        mine = [s for s in clipped if (s["gpu"] == g if g is not None else s["gpu"] not in cards)]
        blocks = []
        for i, b in enumerate(_merge(mine, gap)):
            kind = b["kind"] if b["kind"] in KINDS else "other"
            models = sorted({(names(m) if names else m) or m for m in b["models"] if m})
            blocks.append({"id": f"past:{g}:{i}:{int(b['start'])}", "kind": kind,
                           "slot": _slot(kind), "state": "past",
                           "label": _label(kind, b["n"], b["source"]), "start": b["start"],
                           "end": b["end"], "open": False, "n": b["n"], "failed": b["failed"],
                           "models": models[:4]})
        lanes.append({"gpu": g, "card": cards[g] if g is not None else UNKNOWN_CARD,
                      "rows": _pack(blocks)})
    return {"from": since, "to": until, "night": quiet_bands(since, until), "lanes": lanes}


# ---- where the GPU time went (pure) -------------------------------------------------

def _card_stats(spans: list[dict], window_s: float, names) -> dict:
    by_kind = {}
    for kind in sorted({s["kind"] for s in spans}):
        sec = union_s([s for s in spans if s["kind"] == kind])
        if sec > 0:
            by_kind[kind] = sec
    models: dict[str, dict] = {}
    for s in spans:                 # one row per name a person reads ("a private model" once)
        name = ((names(s["subject"]) if names else s["subject"]) or s["subject"] or "?")
        m = models.setdefault(name, {"seconds": 0.0, "items": 0, "source": s["source"],
                                     "kind": s["kind"], "ref": s["subject"]})
        m["seconds"] += s["end"] - s["start"]
        m["items"] += 1
    top = sorted(models.items(), key=lambda kv: -kv[1]["seconds"])[:TOP_N]
    make = [s for s in spans if s["source"] == "make"]
    busy = union_s(spans)
    return {
        "busy_s": round(busy, 1),
        "busy_pct": round(100 * busy / window_s, 1) if window_s > 0 else None,
        "by_kind": [{"kind": k, "slot": _slot(k),
                     "verb": _verb(k, loaded_only=all(s["source"] == "lease" for s in spans if s["kind"] == k)),
                     "seconds": round(v, 1)}
                    for k, v in sorted(by_kind.items(), key=lambda kv: -kv[1])],
        "top": [{"name": name, "kind": v["kind"],
                 "slot": _slot(v["kind"]), "seconds": round(v["seconds"], 1), "items": v["items"],
                 "unit": "items" if v["source"] == "make" else "loads"} for name, v in top],
        "done": sum(1 for s in make if s["state"] == "done"),
        "failed": sum(1 for s in make if s["state"] == "failed"),
        "waited": sum(1 for s in make if s["waited"]),
    }


def stats(spans: list[dict], since: float, until: float, cards: dict[int, str], *, names=None) -> dict:
    """Where the GPU time went in [since, until], per card. ``busy`` is the
    time the card did work (overlaps once); hours per kind can add up to more
    than ``busy`` when two kinds ran at once."""
    window = max(0.0, until - since)
    clipped = _clip(spans, since, until)
    out_cards = []
    for g in sorted(cards):
        out_cards.append(dict(_card_stats([s for s in clipped if s["gpu"] == g], window, names),
                              gpu=g, card=cards[g]))
    rest = [s for s in clipped if s["gpu"] not in cards]
    return {
        "from": since, "to": until, "window_s": window, "cards": out_cards,
        "unknown": (dict(_card_stats(rest, window, names), gpu=None, card=UNKNOWN_CARD) if rest else None),
        "basis": ("In use = a Make item ran, or a model okuro loaded to answer was on the card "
                  "(\u201cready to \u2026\u201d: loaded, answering when asked). "
                  "Make items carry their card since 5 Nov 2026; older ones count under "
                  f"“{UNKNOWN_CARD}”. Loaded models since 8 Aug 2026."),
    }


# ---- the only I/O --------------------------------------------------------------------

def _lease_rows(db_path: Path, since: float, until: float) -> list[dict]:
    """Leases that overlap [since, until] (inference.db, read-only)."""
    from okuro.web.gpu_page import allowed_by

    if not db_path.exists():
        return []
    q = ("SELECT l.lease_id, l.gpu_index, l.model_id, l.state, l.created_at, l.heartbeat_at, l.caller, "
         "COALESCE(m.ended_at, 0) AS ended_at FROM leases l LEFT JOIN lease_meta m ON m.lease_id=l.lease_id "
         "WHERE l.created_at <= ? AND (l.state = 'active' OR COALESCE(NULLIF(m.ended_at, 0), l.heartbeat_at) >= ?)")
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
        con.row_factory = sqlite3.Row
        try:
            rows = [dict(r) for r in con.execute(q, (until, since)).fetchall()]
        finally:
            con.close()
    except sqlite3.Error:
        log.debug("lease ledger unreadable", exc_info=True)
        return []
    return [{"lease_id": r["lease_id"], "gpu": r["gpu_index"], "subject": r["model_id"],
             "allowed_by": allowed_by(r["model_id"], r["caller"]), "state": r["state"],
             "created_at": r["created_at"], "heartbeat_at": r["heartbeat_at"], "ended_at": r["ended_at"]}
            for r in rows]


def _make_rows(since: float) -> list[dict]:
    """Make items updated since ``since`` (a finished item is last updated
    when it finished)."""
    try:
        from okuro.db import get_db

        rows = get_db().fetchall("SELECT data FROM make_jobs WHERE updated_at >= ?", (since,))
    except Exception:  # noqa: BLE001 — no store: no Make work
        log.debug("make_jobs unreadable", exc_info=True)
        return []
    out = []
    for r in rows:
        try:
            out.append(json.loads(r["data"] or "{}"))
        except (TypeError, ValueError):
            continue
    return out


def gather(since: float, until: float, now: dict, lk=None, *, at: float) -> tuple[list[dict], dict[int, str]]:
    """Spans overlapping [since, until] and the cards' names, from ``now``
    (the /api/gpu/now payload: card names, runtime -> card)."""
    from okuro.web.gpu_page import _db_path

    names = {str(k): v for k, v in (now.get("names") or {}).items()}
    cards = {int(g["index"]): names.get(str(g["index"]), f"GPU {g['index']}") for g in now.get("gpus") or []}
    rt_gpu = {rt["name"]: rt.get("gpu") for rt in now.get("runtimes") or [] if rt.get("name")}

    def gpu_of(name: Optional[str]) -> Optional[int]:
        try:
            return int(rt_gpu[name]) if rt_gpu.get(name) is not None else None
        except (TypeError, ValueError):
            return None

    spans = work_spans(_make_rows(since), _lease_rows(_db_path(), since, until), gpu_of, at=at, lk=lk)
    return spans, cards


def window(since: Optional[float], until: Optional[float], at: float, default_s: float) -> tuple[float, float]:
    """[since, until] as absolute Unix times; ValueError for a duration passed
    as a time, a reversed or an over-long window."""
    until = float(until if until is not None else at)
    since = float(since if since is not None else until - default_s)
    for v in (since, until):
        if not math.isfinite(v) or v < 1e9:
            raise ValueError("since/until are Unix timestamps — pass since=<now - N>")
    if since >= until:
        raise ValueError("since must be before until")
    if until - since > MAX_WINDOW_S:
        raise ValueError(f"a window is at most {MAX_WINDOW_S // 86400} days")
    return since, until


__all__ = ["MAX_WINDOW_S", "UNKNOWN_CARD", "gather", "lease_spans", "make_spans", "past_lanes", "stats",
           "subject_kind", "union_s", "window", "work_spans"]
