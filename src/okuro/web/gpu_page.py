# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The GPU page's API (SYSTEM › GPU, P6) — live usage per GPU, who
#          holds each GPU and what allowed it, the history of who held it and
#          why, and the owner's runtime / serving-engine actions. Reads the
#          GPU owner (okuro-gpu) over its control socket and the ledgers it
#          writes; acts only through the owner's own endpoints. Edition-gated:
#          air has no GPU management, so every route answers 404 there.
# index:
#   def allowed_by / requested_by   (what granted a lease, who asked — pure)
#   def shape_now                   (owner status + live metrics -> page rows — pure)
#   def lease_history / governor_history / intruder_history / merge_history
#   plain words (what each holder is doing): okuro.web.gpu_words
#   router: GET /api/gpu/now · GET /api/gpu/plain · GET /api/gpu/history
#           POST /api/gpu/runtimes/{name}/{start|stop|unload}
#           POST /api/gpu/serving/{name}/unload
# AGENT_HEADER_END -->
"""GPU page API.

Data sources, all of them written by the GPU owner — this module adds none:

=================  ===========================================================
what               where
=================  ===========================================================
usage              nvidia-smi (``okuro.system.gpu``)
holders, leases,   ``GET /v1/gpu/status`` on okuro-gpu's control socket
queue, runtimes
lease history      ``leases`` + ``lease_meta`` (inference.db, read-only)
governor actions   ``governor_actions`` (inference.db, read-only)
growth, refusals,  ``gpu_events`` (inference.db, read-only — ``gpu_events``)
runtime stop why
intruders          ``logs/gpu-intruders.jsonl`` (+ its rotated files)
=================  ===========================================================

Actions call the owner's own endpoints (the K2 busy probe answers there:
409 + why). Mutations are loopback-only like every other service control.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from okuro.notify.errors import plain_error
from okuro.web import gpu_words

log = logging.getLogger("okuro.web.gpu_page")

router = APIRouter(prefix="/api/gpu", tags=["gpu"])

#: Where the edition gate sends an air user (the About section's tiers view).
TIERS_ROUTE = "/system/about/tiers"
HISTORY_LIMIT_MAX = 2000
#: The default history window when the page names none.
HISTORY_DEFAULT_S = 24 * 3600.0
#: ``since`` / ``until`` are Unix timestamps. A value below this (2001-09-09)
#: is a DURATION passed by mistake: ``since=432000`` meant "5 days back" and
#: silently became 1970-01-06, so the page answered with the whole ledger —
#: killed leases from July included — and it read as a broken time filter.
_EPOCH_FLOOR = 1e9
#: Intruder log bytes read from its tail — a bounded read however long it grew.
_INTRUDER_TAIL_BYTES = 4 * 1024 * 1024
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:+@-]{0,199}$")


# ---- the gate ----------------------------------------------------------------

def _gate() -> str:
    from okuro.ai_models.edition import gpu_management_enabled, host_edition

    edition = host_edition()
    if not gpu_management_enabled():
        raise HTTPException(404, detail={"gated": True, "edition": edition,
                                         "why": "GPU management is part of Advanced and Pro",
                                         "tiers": TIERS_ROUTE})
    return edition


# ---- what allowed it ---------------------------------------------------------

#: allowed_by -> the sentence the page shows (also the test's vocabulary)
ALLOWED_BY = {
    "runtime": "a runtime okuro started (its lease)",
    "serving": "okuro's serving door loaded an engine",
    "standing": "a standing lease (a service okuro adopted)",
    "gpu-run": "okuro gpu run / lease",
    "legacy-protocol": "the legacy GPU protocol (stand-in)",
    "lease": "a lease asked of okuro directly",
}


def allowed_by(model_id: str, caller: str, kind: Optional[str] = None) -> str:
    """What granted a lease: runtime · serving · standing · gpu-run ·
    legacy-protocol · lease. ``kind`` is the GPU owner's own ``lease_kind``
    when the lease is live; history rows have only the ledger's strings."""
    model, who = str(model_id or ""), str(caller or "")
    if kind == "standing" or model.startswith("standing:"):
        return "standing"
    if kind == "gaso" or who.startswith("gaso:") or model.startswith("gaso:"):
        return "legacy-protocol"
    if kind in ("runtime", "own-comfyui") or model.startswith("runtime:") or model == "comfyui":
        return "runtime"
    if kind == "engine" or who.startswith(("serving:", "local-gateway:")):
        return "serving"
    if who.startswith("okuro-cli:"):
        return "gpu-run"
    return "lease"


def requested_by(caller: str) -> str:
    """The caller without the broker's bookkeeping: ``gaso:render`` ->
    ``render``, ``okuro-cli:p4-smoke`` -> ``p4-smoke``, ``serving:306430``
    -> ``serving door (pid 306430)``, a runtime manager's note dropped."""
    who = str(caller or "").strip()
    who = re.sub(r"\s*\((?:runtime manager|adopted by .*)\)$", "", who)
    for prefix in ("gaso:", "okuro-cli:"):
        if who.startswith(prefix):
            return who[len(prefix):] or who
    m = re.match(r"^(serving|local-gateway):(\d+)$", who)
    if m:
        door = "serving door" if m.group(1) == "serving" else "gateway"
        return f"{door} (pid {m.group(2)})"
    return who


# ---- now -----------------------------------------------------------------------

def _ledger_extra(db_path: Path, lease_ids: list[str]) -> dict[str, dict]:
    """created_at + whole for live leases — the status call does not carry
    when a lease was granted."""
    if not lease_ids or not db_path.exists():
        return {}
    q = ",".join("?" * len(lease_ids))
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
        con.row_factory = sqlite3.Row
        try:
            rows = con.execute(
                f"SELECT l.lease_id, l.created_at, COALESCE(m.whole, 0) AS whole, "
                f"COALESCE(m.priority, '') AS priority FROM leases l "
                f"LEFT JOIN lease_meta m ON m.lease_id=l.lease_id WHERE l.lease_id IN ({q})",
                lease_ids).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return {}
    return {r["lease_id"]: dict(r) for r in rows}


def _lease_row(ln: dict, extra: dict, processes: list[dict]) -> dict:
    kind = allowed_by(ln.get("model_id", ""), ln.get("caller", ""), ln.get("kind"))
    x = extra.get(ln.get("lease_id"), {})
    real = ln.get("attributed_gb")
    if real is None and processes:
        real = round(sum(p.get("used_mb", 0) for p in processes) / 1024, 2)
    booked = ln.get("vram_gb")
    # booked for it but not filled (yet): the page's "planned" part of it. A
    # lease with no process on the card has filled NOTHING — all of it is
    # booked-not-filled (2026-11-08: an `okuro gpu run` that had not started its
    # command booked 18 GB, and with "unknown" here the page called it safety space)
    if real is None and not processes and booked is not None:
        unfilled = round(max(0.0, float(booked)), 2)
    else:
        unfilled = (round(max(0.0, float(booked) - float(real)), 2)
                    if booked is not None and real is not None else None)
    return {
        "type": "lease",
        "lease_id": ln.get("lease_id"),
        "subject": ln.get("model_id"),
        "allowed_by": kind,
        "requested_by": requested_by(ln.get("caller", "")),
        "caller": ln.get("caller", ""),
        "since": x.get("created_at"),
        "booked_gb": ln.get("vram_gb"),
        "planned_gb": ln.get("planned_gb"),
        "real_gb": real,
        "unfilled_gb": unfilled,
        "whole": bool(x.get("whole")) or bool(ln.get("exclusive")),
        "phase": ln.get("phase"),
        "in_flight": ln.get("in_flight", 0),
        "group": ln.get("group") or [],
        "sm_pct": _sm_sum(processes),
        "processes": [{"pid": p.get("pid"), "identity": p.get("identity"),
                       "used_mb": p.get("used_mb", 0), "link": p.get("link"),
                       "sm_pct": p.get("sm_pct")} for p in processes],
    }


def _sm_sum(processes: list[dict]) -> Optional[int]:
    """The compute load the card measured for these processes together
    (capped at 100); None when none of them was measured."""
    seen = [int(p["sm_pct"]) for p in processes if p.get("sm_pct") is not None]
    return min(100, sum(seen)) if seen else None


def memory_model(total_gb: Optional[float], used_gb: Optional[float],
                 admissible_gb: Optional[float], unfilled_gb: float) -> dict:
    """ONE memory picture per GPU, four parts that add up to the card:

    - ``used_gb`` — filled right now (the card's own reading)
    - ``planned_gb`` — booked for a program that has not filled it yet
    - ``kept_gb`` — kept free on purpose (safety headroom, the screen's share)
    - ``free_gb`` — what a new request gets NOW: the broker's admissible
      amount, never a sum of the page's own (a naive total − used − booked
      overstates it, and a load the page called free would wait)

    Clamped so the parts never exceed the card. ``free_gb``/``kept_gb`` are
    None when the broker's numbers are unknown (owner down) — unknown, not 0."""
    if not total_gb or used_gb is None:
        return {"total_gb": total_gb, "used_gb": used_gb, "planned_gb": None,
                "kept_gb": None, "free_gb": None}
    total, used = float(total_gb), min(float(used_gb), float(total_gb))
    room = max(0.0, total - used)
    unfilled = max(0.0, float(unfilled_gb or 0.0))
    if admissible_gb is None:
        planned = min(unfilled, room)
        return {"total_gb": round(total, 2), "used_gb": round(used, 2),
                "planned_gb": round(planned, 2), "kept_gb": None, "free_gb": None}
    free = min(max(0.0, float(admissible_gb)), room)
    planned = min(unfilled, room - free)
    kept = max(0.0, room - free - planned)
    return {"total_gb": round(total, 2), "used_gb": round(used, 2), "planned_gb": round(planned, 2),
            "kept_gb": round(kept, 2), "free_gb": round(free, 2)}


def _need_gb(q: dict) -> Optional[float]:
    """The least a waiting request needs (GB, its cheapest option summed over
    its GPUs) — None when the queue row carries no options."""
    totals = []
    for opt in q.get("options") or []:
        try:
            totals.append(sum(float(v) for v in (opt or {}).values()))
        except (TypeError, ValueError, AttributeError):
            continue
    return round(min(totals), 1) if totals else None


def _busy_pct(procs: list[dict], smi_pct) -> Optional[int]:
    """How busy the GPU is, from the SAME source as each row's "% GPU": the
    per-process measurement summed (capped at 100) — so the header and the
    rows add up. nvidia-smi's own figure only when nothing was measured."""
    measured = _sm_sum(procs)
    return measured if measured is not None else smi_pct


def _usage(metrics: dict) -> dict[int, dict]:
    out = {}
    for g in (metrics or {}).get("gpus") or []:
        vram = g.get("vram") or {}
        power = g.get("power") or {}
        out[int(g.get("id", 0))] = {
            "name": g.get("name"), "model": g.get("model"),
            "util_pct": g.get("utilization_percent"),
            "vram_used_mb": vram.get("used_mb"), "vram_total_mb": vram.get("total_mb"),
            "temp_c": g.get("temperature_c"),
            "power_w": power.get("draw_w"), "power_limit_w": power.get("limit_w"),
        }
    return out


def shape_now(status: Optional[dict], metrics: dict, extra: dict[str, dict]) -> dict:
    """The page's NOW: per GPU its live usage, its leases (each with the
    processes that use it) and every process no lease covers. Pure — the
    route feeds it the owner's status (None = owner down), nvidia-smi and the
    ledger's created_at/whole per live lease."""
    from okuro.notify.vocab import gpu_name

    usage = _usage(metrics)
    st = status or {}
    owner_gpus = st.get("gpus") or {}
    indices = sorted(set(usage) | {int(k) for k in owner_gpus})
    queue = [{"model_id": q.get("model_id"), "requested_by": requested_by(q.get("caller", "")),
              "priority": q.get("priority"), "since": q.get("enqueued_at"),
              "gpus": q.get("gpus"), "reason": q.get("reason"), "need_gb": _need_gb(q)}
             for q in st.get("queue") or []]
    gpus = []
    for idx in indices:
        g = owner_gpus.get(str(idx)) or owner_gpus.get(idx) or {}
        procs = list(g.get("holders") or [])
        by_lease: dict[str, list[dict]] = {}
        for p in procs:
            if p.get("lease_id"):
                by_lease.setdefault(p["lease_id"], []).append(p)
        leases = [_lease_row(ln, extra, by_lease.get(ln.get("lease_id"), []))
                  for ln in list(g.get("okuro_leases") or []) + list(g.get("standing_leases") or [])]
        known = {ln["lease_id"] for ln in leases}
        # a process linked to a lease of ANOTHER GPU's group still shows here
        unleased = [{"type": "process", "class": p.get("class"), "identity": p.get("identity"),
                     "pid": p.get("pid"), "used_mb": p.get("used_mb", 0),
                     "sm_pct": p.get("sm_pct"),
                     "governed": p.get("governed"), "lease_id": p.get("lease_id"),
                     "container": p.get("container"), "unit": p.get("unit")}
                    for p in procs if not p.get("lease_id") or p["lease_id"] not in known]
        use = usage.get(idx, {})
        adm = g.get("admission") or {}
        total = (use["vram_total_mb"] / 1024 if use.get("vram_total_mb") else adm.get("total_gb")
                 or g.get("total_gb"))
        used = (use["vram_used_mb"] / 1024 if use.get("vram_used_mb") is not None else
                (adm["total_gb"] - adm["smi_free_gb"] if adm.get("total_gb") is not None
                 and adm.get("smi_free_gb") is not None else None))
        memory = memory_model(total, used, adm.get("admissible_gb"),
                              sum(float(ln["unfilled_gb"] or 0) for ln in leases))
        gpus.append({"index": idx, **use, "label": gpu_name(idx),
                     "util_pct": _busy_pct(procs, use.get("util_pct")),
                     "util_smi_pct": use.get("util_pct"),
                     "total_gb": g.get("total_gb"), "leases": leases, "processes": unleased,
                     "memory": memory,
                     # who waits for room on this GPU — the same rows as "queue"
                     "waiting": [q for q in queue if idx in (q.get("gpus") or [])],
                     "booked_gb": round(sum(float(ln["booked_gb"] or 0) for ln in leases), 2)})
    engines = [{"bundle": ln["subject"], "gpu": g["index"], "lease_id": ln["lease_id"],
                "in_flight": ln["in_flight"], "booked_gb": ln["booked_gb"], "real_gb": ln["real_gb"]}
               for g in gpus for ln in g["leases"] if ln["allowed_by"] == "serving"]
    return {
        "gpus": gpus,
        # owner-facing GPU names (conventions.gpus: ALPHA / BETA, else "GPU n")
        "names": {str(g["index"]): g["label"] for g in gpus},
        "queue": queue,
        "runtimes": st.get("runtimes") or [],
        "serving": st.get("serving"),
        "engines": engines,
        "intruders": st.get("intruders") or {},
        "governor": {k: (st.get("governor") or {}).get(k) for k in ("mode", "free_bar_gb")},
    }


def _owner_status() -> tuple[Optional[dict], Optional[str]]:
    from okuro.inference.lease_client import LeaseError, owner_call

    try:
        code, body = owner_call("GET", "/v1/gpu/status", timeout=10.0)
    except LeaseError as exc:
        return None, str(exc)
    if code != 200:
        return None, body.get("error") or f"HTTP {code}"
    return body, None


def _db_path() -> Path:
    from okuro.inference.broker import _default_db_path

    return _default_db_path()


def _now_payload(lk) -> dict:
    """The /now payload — shared by /now and /plain (one picture, two reads)."""
    edition = _gate()
    from okuro.system.gpu import get_gpu_status

    status, err = _owner_status()
    lease_ids = [ln.get("lease_id") for g in ((status or {}).get("gpus") or {}).values()
                 for ln in list(g.get("okuro_leases") or []) + list(g.get("standing_leases") or [])]
    out = shape_now(status, get_gpu_status(), _ledger_extra(_db_path(), [i for i in lease_ids if i]))
    gpu_words.describe(out, lk)
    now = time.time()
    _attach_problems(out, now, lk)
    out.update(at=now, edition=edition, owner={"up": status is not None, "error": err})
    return out


@router.get("/now")
def api_gpu_now():
    """Live usage + who holds each GPU and what allowed it + the queue."""
    return _now_payload(gpu_words.Lookups())


@router.get("/plain")
def api_gpu_plain():
    """The page for a first-time user (okuro.web.gpu_plain): what each card
    is doing in plain words, time left, what is next, who waits and why, the
    timeline — every detail one level down."""
    from okuro.web import gpu_plain

    lk = gpu_words.Lookups()
    now = _now_payload(lk)
    view = gpu_plain.build(now, gpu_plain.gather(now, lk, at=now["at"]), lk, at=now["at"])
    view.update(owner=now.get("owner"), edition=now.get("edition"))
    return view


# ---- the past: the plan's scroll-back and the statistics (okuro.web.gpu_past) ------

def _past_names(lk):
    """A span's subject -> the name a person reads (a Make engine or a model id
    -> its display name; a runtime / caller -> gpu_words' one name map)."""
    titles = _runtime_titles()

    def name(ref: Optional[str]) -> str:
        if not ref:
            return ""
        try:
            if "." in ref and ":" not in ref:
                return lk.model_name(ref) or ref
            return gpu_words.subject_title(ref, titles, lk) or ref
        except Exception:  # noqa: BLE001 — an unknown name stays the raw one
            return ref

    return name


def _past_inputs(since: Optional[float], until: Optional[float], default_s: float):
    from okuro.web import gpu_past

    lk = gpu_words.Lookups()
    now = _now_payload(lk)
    try:
        a, b = gpu_past.window(since, until, now["at"], default_s)
    except ValueError as exc:
        raise plain_error(400, "Couldn't show this stretch of time", exc, with_reason=True) from exc
    spans, cards = gpu_past.gather(a, b, now, lk, at=now["at"])
    return gpu_past, spans, cards, a, b, _past_names(lk), now


@router.get("/past")
def api_gpu_past(since: Optional[float] = None, until: Optional[float] = None):
    """What each card DID in [since, until] (Unix times; default the last 4 h):
    the plan's scroll-back — the same lanes and blocks as the live plan."""
    gpu_past, spans, cards, a, b, names, now = _past_inputs(since, until, 4 * 3600)
    out = gpu_past.past_lanes(spans, a, b, cards, names=names)
    out["now"] = now["at"]
    return out


@router.get("/stats")
def api_gpu_stats(since: Optional[float] = None, until: Optional[float] = None):
    """Where the GPU time went in [since, until] (Unix times; default the last
    7 days): per card busy share, hours per kind of work, the models that took
    the most time, items done / failed / that had to wait for room."""
    gpu_past, spans, cards, a, b, names, _now = _past_inputs(since, until, 7 * 86400)
    return gpu_past.stats(spans, a, b, cards, names=names)


# ---- problems in the last hour (on the card, not only in the history) -------------
#
# Owner (2026-11-04, from the first-time-user re-test): "Could not get room ×9"
# sat only in the history while the card said IDLE. Every GPU card now carries
# its last hour of admission problems — counted per program, the reason in
# plain words, and whether it got room afterwards.

PROBLEM_WINDOW_S = 3600.0
#: admission event kind (gpu_events) -> what happened, said of the program
PROBLEM_WORDS = {
    "refused": "could not get room",
    "blocked": "had to wait for room",
    "alerted": "had to wait for room",
    "skipped": "was skipped — no room",
    "gave_up": "gave up waiting for room",
}


def recent_problems(events: list[dict], grants: list[dict], name, words) -> dict:
    """``{gpu: [problem]}`` from gpu_events rows (newest first): one row per
    GPU + program + what happened — ``count``, ``first_at``, ``last_at``, the
    latest reason (``detail``, via ``words``) and ``resolved_at`` when the same
    program got room later (a ``resolved`` event or a lease granted after
    its last problem). ``gpu`` None: a request that could use either card."""
    groups: dict[tuple, dict] = {}
    for e in events:
        label = PROBLEM_WORDS.get(str(e.get("kind")))
        if label is None:
            continue
        key = (e.get("gpu"), e.get("subject") or "", label)
        g = groups.get(key)
        if g is None:
            groups[key] = {"gpu": e.get("gpu"), "subject": e.get("subject") or "",
                           "title": name(e.get("subject") or ""), "label": label, "count": 1,
                           "first_at": e["at"], "last_at": e["at"],
                           "detail": words(e.get("detail") or "", e.get("subject")),
                           "resolved_at": None}
        else:
            g["count"] += 1
            g["first_at"] = min(g["first_at"], e["at"])
            if e["at"] > g["last_at"]:
                g["last_at"], g["detail"] = e["at"], words(e.get("detail") or "", e.get("subject"))
    later = [(e.get("subject") or "", e["at"]) for e in events if e.get("kind") == "resolved"]
    later += [(r.get("subject") or "", r["at"]) for r in grants if r.get("kind") == "granted"]
    out: dict = {}
    for g in groups.values():
        after = [at for subj, at in later if subj == g["subject"] and at > g["last_at"]]
        g["resolved_at"] = min(after) if after else None
        out.setdefault(g["gpu"], []).append(g)
    for rows in out.values():
        rows.sort(key=lambda r: r["last_at"], reverse=True)
    return out


def _attach_problems(out: dict, now: float, lk) -> None:
    """Each GPU card's ``problems``: its own and the ones no GPU was pinned to."""
    from okuro.inference import gpu_events

    db = _db_path()
    try:
        events = gpu_events.read(db, since=now - PROBLEM_WINDOW_S, until=now, limit=HISTORY_LIMIT_MAX)
        grants = lease_history(db, now - PROBLEM_WINDOW_S, now, None)
    except Exception:  # noqa: BLE001 — the live view never fails on its problem line
        log.exception("recent GPU problems not read")
        events, grants = [], []
    titles = out.get("titles") or {}
    probs = recent_problems(events, grants,
                            lambda s: gpu_words.subject_title(s, titles, lk),
                            lambda t, s=None: gpu_words.reason_words(t, titles, lk, s))
    for g in out.get("gpus") or []:
        g["problems"] = probs.get(g["index"], []) + probs.get(None, [])


# ---- history -------------------------------------------------------------------

_LEASE_END = {"released", "expired", "evicted", "killed"}


def lease_history(db_path: Path, since: float, until: float, gpu: Optional[int]) -> list[dict]:
    """Granted and ended events from the lease ledger."""
    if not db_path.exists():
        return []
    q = ("SELECT l.lease_id, l.gpu_index, l.model_id, l.vram_gb, l.state, l.created_at, "
         "l.heartbeat_at, l.caller, COALESCE(m.ended_at, 0) AS ended_at, "
         "COALESCE(m.planned_gb, 0) AS planned_gb, COALESCE(m.whole, 0) AS whole "
         "FROM leases l LEFT JOIN lease_meta m ON m.lease_id=l.lease_id "
         "WHERE ((l.created_at BETWEEN ? AND ?) OR (m.ended_at BETWEEN ? AND ?) "
         "OR (COALESCE(m.ended_at, 0) = 0 AND l.state != 'active' AND l.heartbeat_at BETWEEN ? AND ?))")
    args: list = [since, until] * 3
    if gpu is not None:
        q += " AND l.gpu_index = ?"
        args.append(int(gpu))
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
        con.row_factory = sqlite3.Row
        try:
            rows = [dict(r) for r in con.execute(q, args).fetchall()]
        finally:
            con.close()
    except sqlite3.Error:
        return []
    out = []
    for r in rows:
        base = {"gpu": r["gpu_index"], "source": "lease", "lease_id": r["lease_id"],
                "subject": r["model_id"], "allowed_by": allowed_by(r["model_id"], r["caller"]),
                "requested_by": requested_by(r["caller"]), "whole": bool(r["whole"]),
                "created_at": r["created_at"]}
        if since <= r["created_at"] <= until:
            out.append(dict(base, at=r["created_at"], kind="granted",
                            gb=r["planned_gb"] or r["vram_gb"]))
        if r["state"] in _LEASE_END:
            end = r["ended_at"] or r["heartbeat_at"]
            if since <= end <= until:
                out.append(dict(base, at=end, kind=r["state"], gb=r["vram_gb"]))
    return out


def governor_history(db_path: Path, since: float, until: float, gpu: Optional[int]) -> list[dict]:
    if not db_path.exists():
        return []
    q = "SELECT * FROM governor_actions WHERE at BETWEEN ? AND ?"
    args: list = [since, until]
    if gpu is not None:
        q += " AND gpu = ?"
        args.append(int(gpu))
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
        con.row_factory = sqlite3.Row
        try:
            rows = [dict(r) for r in con.execute(q, args).fetchall()]
        finally:
            con.close()
    except sqlite3.Error:
        return []
    kinds = {"idle_unload": "unloaded", "evict": "freed for a waiter", "free": "unloaded"}
    return [{"at": r["at"], "gpu": r["gpu"], "source": "governor",
             "kind": kinds.get(r["kind"], r["kind"]), "subject": r["tenant"],
             "gb": r.get("held_gb"), "detail": _governor_detail(r.get("result") or ""),
             "mode": r.get("mode")}
            for r in rows]


#: The tail of an overcommit result ("…, nothing idle to free — <why>") reads
#: as the governor's old observe-mode wording; the fact is the first clause.
_NOTHING_TAIL = re.compile(r",\s*nothing\b.*$", re.S)


def _governor_detail(result: str) -> str:
    return _NOTHING_TAIL.sub("", result).strip()


def _iso_ts(value) -> Optional[float]:
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except (TypeError, ValueError):
        return None


#: THE HISTORY IS A RECORD OF LEASES (owner ruling 2026-10-03). A user
#: program enters it only as "user program blocking": when the row itself
#: says it blocked, or when it was on the GPU while a lease was refused there
#: (``_user_programs_only_when_blocking``). "Seen" and "gone" alone are
#: hidden at any size; reclaim-mode events are gone with the mode. The class
#: rename (P5: intruder -> user_program) does not matter here — no class is
#: read, so rows before and after P5 behave the same.
#:   event -> True: blocking by itself · False: only next to a refusal · None: never
_USER_PROGRAM_EVENTS: dict[str, Optional[bool]] = {
    "blocking": True,
    "blocked": True,
    "seen": False,
    "grace_passed": False,
    "gone": None,
    "reclaimed": None,
    "reclaim_failed": None,
}


def intruder_history(log_path: Path, since: float, until: float, gpu: Optional[int]) -> list[dict]:
    """Candidate "user program blocking" rows from the intruder log (current
    file + rotated ``.1``, tails only); ``merge_history`` keeps those that
    really blocked a lease."""
    out = []
    for path in (log_path.with_name(log_path.name + ".1"), log_path):
        try:
            with path.open("rb") as fh:
                fh.seek(0, 2)
                size = fh.tell()
                fh.seek(max(0, size - _INTRUDER_TAIL_BYTES))
                raw = fh.read().decode("utf-8", "replace")
        except OSError:
            continue
        for line in raw.splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue                       # the first line of a tail read may be partial
            at = _iso_ts(ev.get("at"))
            if at is None or not since <= at <= until:
                continue
            event = str(ev.get("event", ""))
            blocking = bool(ev.get("blocked") or ev.get("blocking")) or _USER_PROGRAM_EVENTS.get(event)
            if blocking is None:
                continue
            vram = ev.get("vram_mb") or {}
            for g, mb in (vram.items() or [(None, 0)]):
                gi = None if g is None else int(g)
                if gpu is not None and gi != gpu:
                    continue
                # no detail: the old rows' "would reclaim" / "nothing — observe
                # mode" described a mode that no longer exists
                row = {"at": at, "gpu": gi, "source": "intruder", "kind": "user program blocking",
                       "subject": ev.get("identity") or ev.get("name") or "",
                       "gb": round(float(mb or 0) / 1024, 2), "detail": ""}
                if not blocking:
                    row["_unless_blocked"] = True
                out.append(row)
    return out


def merge_history(*sources: list[dict], events: list[dict], limit: int) -> list[dict]:
    """One timeline, newest first. A runtime's ``released`` event carries the
    WHY of a ledger ``released`` row with the same lease id: it is folded into
    that row instead of listed twice."""
    why = {e["lease_id"]: e.get("detail") or "" for e in events
           if e.get("kind") == "released" and e.get("lease_id")}
    rows = []
    for src in sources:
        for r in src:
            if r.get("source") == "lease" and r["kind"] in _LEASE_END and r["lease_id"] in why:
                r = dict(r, detail=why[r["lease_id"]])
            rows.append(r)
    folded = {r["lease_id"] for r in rows if r.get("source") == "lease" and r.get("detail")}
    for e in events:
        if e.get("kind") == "released" and e.get("lease_id") in folded:
            continue
        rows.append({"at": e["at"], "gpu": e.get("gpu"), "source": "event", "kind": e["kind"],
                     "subject": e.get("subject") or "", "lease_id": e.get("lease_id") or None,
                     "from_gb": e.get("from_gb"), "to_gb": e.get("to_gb"),
                     "detail": e.get("detail") or ""})
    rows = _user_programs_only_when_blocking(rows)
    rows.sort(key=lambda r: r["at"], reverse=True)
    return _collapse_repeats(rows)[:limit]


#: How far apart a refusal and a user program's grace row may be to count as
#: "it was blocking a job", and the span one collapsed run of repeats covers.
_NEAR_S = 300.0
_BLOCK_KINDS = {"refused", "blocked", "alerted", "skipped"}   # gpu_events kinds (P5 admission)


def _user_programs_only_when_blocking(rows: list[dict]) -> list[dict]:
    """Keep a user-program row only when it blocked: by its own say, or a lease
    was refused / skipped / blocked on its GPU within ``_NEAR_S``. One row per
    program and GPU per window — its "seen" and its grace row next to the same
    refusal are one fact."""
    refusals = [(r.get("gpu"), r["at"]) for r in rows
                if r.get("source") == "event" and r.get("kind") in _BLOCK_KINDS]
    out: list[dict] = []
    shown: dict[tuple, float] = {}
    for r in sorted(rows, key=lambda x: x["at"], reverse=True):
        if r.get("source") == "intruder":
            if r.pop("_unless_blocked", False) and not any(
                    (g is None or g == r.get("gpu")) and abs(at - r["at"]) <= _NEAR_S
                    for g, at in refusals):
                continue
            key = (r.get("subject"), r.get("gpu"))
            if key in shown and shown[key] - r["at"] <= _NEAR_S:
                continue
            shown[key] = r["at"]
        out.append(r)
    return out


def _collapse_repeats(rows: list[dict]) -> list[dict]:
    """Back-to-back governor rows of the same kind, holder and GPU within
    ``_NEAR_S`` of the run's newest become one row with a ``count`` and the
    span they cover (``first_at``): an overcommit re-announced every few
    seconds is one fact, not six. The newest row carries the line; ``gb`` is
    the largest of the run."""
    out: list[dict] = []
    for r in rows:
        prev = out[-1] if out else None
        if (prev is not None and r.get("source") == "governor" and prev.get("source") == "governor"
                and (r["kind"], r.get("subject"), r.get("gpu"))
                == (prev["kind"], prev.get("subject"), prev.get("gpu"))
                and prev["at"] - r["at"] <= _NEAR_S):
            prev["count"] = prev.get("count", 1) + 1
            prev["first_at"] = r["at"]
            if (r.get("gb") or 0) > (prev.get("gb") or 0):
                prev["gb"] = r["gb"]
            continue
        out.append(dict(r))
    return out


# ---- the simple history (the default view) -------------------------------------
#
# THE SAME LEDGER, TOLD FOR SOMEONE WHO DOES NOT KNOW IT (owner, 2026-11-04:
# "communicate for the most stupid person in the room"). One row per
# reservation — what held the GPU, from when to when, how it ended — instead
# of its granted / grew / settled / released rows; bookkeeping hidden; a
# routine that repeats (a speech-to-text job every 10 min) folded into one
# row. ``detail=all`` still returns every raw row.

#: What a reservation was, by what allowed it (anything else: a job).
_SPAN_LABEL = {"runtime": "Running", "serving": "Loaded", "standing": "Background service"}
#: How a reservation ended, by its end state and kind.
_ENDED = {
    ("released", "runtime"): "stopped", ("released", "serving"): "unloaded",
    ("released", "standing"): "stopped", ("released", None): "finished",
    ("evicted", "runtime"): "unloaded to make room", ("evicted", "serving"): "unloaded to make room",
    ("evicted", None): "pushed off to make room",
    ("expired", None): "stopped answering", ("killed", None): "stopped by force",
}
#: Non-reservation rows a first-time reader needs, in plain words.
_EVENT_LABEL = {
    "refused": "Could not get room", "blocked": "Waiting for room",
    "alerted": "Waiting for room · you were told", "skipped": "Skipped — no room",
    "resolved": "Got room", "gave_up": "Stopped waiting",
    "yielded": "Made room for a waiting job first",
}
_GOVERNOR_LABEL = {"unloaded": "Unloaded — was idle", "freed for a waiter": "Unloaded to make room",
                   "stop_engine": "Stopped — was idle"}
#: Bookkeeping: true, but says nothing about who used the GPU.
_BOOKKEEPING = {("event", "grown"), ("event", "shrunk"), ("event", "released"),
                ("governor", "overcommit")}
#: Two identical rows (same GPU, holder, label, ending) this close in time are
#: one routine: folded into the newer with a count.
FOLD_S = 3600.0


def _ended(state: str, kind: Optional[str]) -> str:
    return _ENDED.get((state, kind if kind in ("runtime", "serving", "standing") else None)) \
        or _ENDED.get((state, None)) or state


def simple_history(rows: list[dict], name, words=None) -> list[dict]:
    """The default history: ``rows`` = :func:`merge_history`'s timeline,
    ``name`` = subject -> display name (:func:`gpu_words.subject_title`),
    ``words`` = a reason in plain words (:func:`gpu_words.reason_words`).
    Every row gets ``title`` and ``label``; a reservation row also
    ``start_at`` / ``end_at`` (None: still held) / ``ended``."""
    if words is None:
        from okuro.notify.vocab import plain

        def words(text, _subject=None):
            return plain(text)

    spans: dict[str, dict] = {}
    others: list[dict] = []
    for r in rows:
        src, kind = r.get("source"), r.get("kind")
        if (src, kind) in _BOOKKEEPING:
            continue
        if src == "lease" and r.get("lease_id"):
            s = spans.setdefault(r["lease_id"], {
                "gpu": r.get("gpu"), "source": "lease", "lease_id": r["lease_id"],
                "subject": r.get("subject") or "", "allowed_by": r.get("allowed_by"),
                "requested_by": r.get("requested_by"), "start_at": r.get("created_at"),
                "end_at": None, "ended": None, "gb": None, "detail": ""})
            if kind == "granted":
                s["start_at"] = r["at"]
                s["gb"] = r.get("gb") if s["gb"] is None else s["gb"]
            else:
                s["end_at"] = r["at"]
                s["ended"] = _ended(kind, r.get("allowed_by"))
                s["gb"] = s["gb"] if s["gb"] is not None else r.get("gb")
                s["detail"] = words(r.get("detail") or "", r.get("subject"))
            continue
        label = (_EVENT_LABEL.get(kind) if src == "event" else
                 _GOVERNOR_LABEL.get(kind, kind) if src == "governor" else
                 "A program of yours blocked a job" if src == "intruder" else kind)
        if src == "event" and kind not in _EVENT_LABEL:
            label = str(kind)
        others.append(dict(r, label=label, detail=words(r.get("detail") or "", r.get("subject"))))
    out = []
    for s in spans.values():
        s["at"] = s["end_at"] or s["start_at"] or 0.0
        s["kind"] = "span"
        s["label"] = _SPAN_LABEL.get(s.get("allowed_by") or "", "Job")
        out.append(s)
    out += others
    for r in out:
        r["title"] = name(r.get("subject") or "")
    out.sort(key=lambda r: r["at"], reverse=True)
    return _fold(out)


def _fold(rows: list[dict]) -> list[dict]:
    """Identical rows of one routine (same GPU, holder, label, ending), each
    within :data:`FOLD_S` of the next newer one, become the newest row with a
    ``count`` and the oldest's start as ``first_at``."""
    out: list[dict] = []
    last: dict[tuple, dict] = {}
    for r in rows:                                   # newest first
        key = (r.get("gpu"), r.get("title"), r.get("label"), r.get("ended"))
        head = last.get(key)
        if head is not None and head["_oldest"] - r["at"] <= FOLD_S:
            head["count"] = head.get("count", 1) + 1
            head["_oldest"] = r["at"]
            head["first_at"] = r.get("start_at") or r["at"]
            continue
        row = dict(r, _oldest=r["at"])
        last[key] = row
        out.append(row)
    for r in out:
        r.pop("_oldest", None)
    return out


def _runtime_titles() -> dict[str, str]:
    """Runtime name -> its page title, from the GPU owner's last runtime pass
    (its state file: no socket call for a history read)."""
    from okuro.inference.runtimes import read_runtime_state

    lk = gpu_words.Lookups()
    return {rt["name"]: gpu_words.runtime_title(rt, lk)
            for rt in read_runtime_state(max_age_s=3600.0).get("runtimes") or [] if rt.get("name")}


@router.get("/history")
def api_gpu_history(gpu: Optional[int] = None, since: Optional[float] = None,
                    until: Optional[float] = None, limit: int = 500, detail: str = "simple"):
    """Who held which GPU and why, in a time window (default: the last 24 h).
    ``detail=simple`` (default): one row per reservation, bookkeeping hidden,
    routines folded (:func:`simple_history`). ``detail=all``: every raw row."""
    _gate()
    if detail not in ("simple", "all"):
        raise HTTPException(400, "detail is simple or all")
    from okuro.inference import gpu_events
    from okuro.inference.gpu_intruders import default_log_path

    for name, value in (("since", since), ("until", until)):
        if value is not None and float(value) < _EPOCH_FLOOR:
            raise HTTPException(400, f"{name}={value:g} is not a Unix timestamp — for the last "
                                     f"N seconds pass {name}=<now - N>")
    until = float(until) if until is not None else time.time()
    since = float(since) if since is not None else until - HISTORY_DEFAULT_S
    if since > until:
        raise HTTPException(400, "since is after until")
    limit = max(1, min(int(limit), HISTORY_LIMIT_MAX))
    db = _db_path()
    simple = detail == "simple"
    rows = merge_history(lease_history(db, since, until, gpu), governor_history(db, since, until, gpu),
                         intruder_history(default_log_path(), since, until, gpu),
                         events=gpu_events.read(db, since=since, until=until, gpu=gpu,
                                                limit=_RAW_MAX if simple else HISTORY_LIMIT_MAX),
                         # simple folds first: its limit counts rows SHOWN, not raw ones
                         limit=_RAW_MAX if simple else limit)
    titles = _runtime_titles()
    lk = gpu_words.Lookups()

    def name(subject: str) -> str:
        return gpu_words.subject_title(subject, titles, lk)

    if simple:
        rows = simple_history(rows, name, lambda t, s=None: gpu_words.reason_words(t, titles, lk, s))
        full = len(rows)
        rows = rows[:limit]
    else:
        for r in rows:
            r["title"] = name(r.get("subject") or "")
        full = len(rows)
    return {"since": since, "until": until, "gpu": gpu, "detail": detail, "events": rows,
            "truncated": full >= limit,
            "retention": {"events_days": gpu_events.RETENTION_S / 86400}}


#: Raw rows the simple view folds at most (30 days of a busy box measured
#: 2026-11-03: ~936 rows a day).
_RAW_MAX = 60_000


# ---- actions -------------------------------------------------------------------

_starts: dict[str, dict] = {}
_starts_lock = threading.Lock()


def _require_loopback(request: Request) -> None:
    """The orchestrator's loopback guard — the same one every service control
    uses (imported late: the orchestrator module imports this one)."""
    from okuro.orchestrator.api.main import _require_loopback as guard

    guard(request)


def _guard(request: Request, name: str) -> None:
    _gate()
    _require_loopback(request)
    if not _NAME_RE.match(name or ""):
        raise HTTPException(400, "invalid name")


def _owner(method: str, path: str, *, timeout: float) -> JSONResponse:
    from okuro.inference.lease_client import LeaseError, owner_call

    try:
        code, body = owner_call(method, path, timeout=timeout)
    except LeaseError as exc:
        return JSONResponse({"error": str(exc)}, status_code=503)
    return JSONResponse(body, status_code=code)


def _start_in_background(name: str) -> None:
    from okuro.inference.lease_client import LeaseError, owner_call

    try:
        from okuro.inference.comfy import door_hold

        # as long as the owner's own start may take (its patient queue wait
        # included, runtimes.door_hold_s) — a shorter wait reads a false error
        code, body = owner_call("POST", f"/v1/gpu/runtimes/{name}/start",
                                timeout=door_hold(name) or 900.0)
        result = {"ok": code == 200, "status": code, "error": None if code == 200 else
                  (body.get("error") or body.get("why") or f"HTTP {code}")}
    except LeaseError as exc:
        result = {"ok": False, "status": 503, "error": str(exc)}
    with _starts_lock:
        _starts[name] = dict(result, state="done", at=time.time())


@router.post("/runtimes/{name}/start")
def api_gpu_runtime_start(name: str, request: Request):
    """Start a runtime through okuro (lease, start, health). It may wait in
    the GPU queue for minutes, so it runs in the background: 202 now, the
    runtime's state (and ``/start`` GET) says how it went."""
    _guard(request, name)
    with _starts_lock:
        if (_starts.get(name) or {}).get("state") == "running":
            return JSONResponse({"name": name, "starting": True, "already": True}, status_code=202)
        _starts[name] = {"state": "running", "at": time.time()}
    threading.Thread(target=_start_in_background, args=(name,), name=f"gpu-page-start-{name}",
                     daemon=True).start()
    return JSONResponse({"name": name, "starting": True}, status_code=202)


@router.get("/runtimes/{name}/start")
def api_gpu_runtime_start_state(name: str):
    _gate()
    with _starts_lock:
        return dict(_starts.get(name) or {"state": "none"}, name=name)


@router.post("/runtimes/{name}/stop")
def api_gpu_runtime_stop(name: str, request: Request, force: bool = False):
    """Stop a runtime and release its lease — 409 + why while it is busy."""
    _guard(request, name)
    return _owner("POST", f"/v1/gpu/runtimes/{name}/stop" + ("?force=1" if force else ""),
                  timeout=180.0)


@router.post("/runtimes/{name}/unload")
def api_gpu_runtime_unload(name: str, request: Request):
    """Unload a runtime's models (the server stays up) — 409 + why when busy."""
    _guard(request, name)
    return _owner("POST", f"/v1/gpu/runtimes/{name}/unload", timeout=120.0)


@router.post("/serving/{name}/unload")
def api_gpu_serving_unload(name: str, request: Request):
    """Stop a serving engine — 409 while a request runs on it."""
    _guard(request, name)
    return _owner("POST", f"/v1/gpu/serving/{name}/unload", timeout=120.0)


__all__ = ["ALLOWED_BY", "TIERS_ROUTE", "allowed_by", "governor_history", "intruder_history",
           "lease_history", "merge_history", "requested_by", "router", "shape_now"]
