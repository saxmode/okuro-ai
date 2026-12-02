# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Owner notices as queue items — ONE item per problem (table
#          owner_notices, keyed by the notice's dedupe_key) and at most ONE
#          phone push per item: when it is new, or louder. A re-fire updates
#          the item; the source's "fixed", a per-source TTL or the owner's
#          dismiss closes it; a problem back within a day reopens it silently.
#          Quiet hours hold pushes for ONE morning push "N things wait for you".
# index:
#   REOPEN_WINDOW_S / RETRY_FOR_S / INBOX_LINK / PUSHABLE
#   def pushable              (warning/urgent with a real action)
#   def decide                (pure: stored row + notice → event, push?)
#   def notify_owner          (the ONE door: store → push rule → okuro web push)
#   def resolve / dismiss / dismiss_ref   (the source fixed it · the owner dismissed it)
#   def expire                (TTL lapsed → resolved)
#   def flush                 (expire · root jobs' spool · retry failed pushes · the morning push)
#   def open_items / link_of  (readers: the human queue's `notice` kind)
# AGENT_HEADER_END -->
"""Owner notices: one queue item per problem, one push per item.

WHY. Measured 2026-11-01..03 (audit af1a1dce): 27 ntfy pushes in 48 h, 22 of
them telling the owner to run a shell command, and ONE problem pushed 13
times — a health cause flapping NEW → FIXED → NEW, each NEW a new push. Owner
rulings: a phone notice he cannot act on does not work (2026-11-01); phone
notices come from okuro itself, as okuro's own web push (2026-11-03, option A).

THE ITEM. Every owner notice with a real action is ONE row here, keyed by its
``dedupe_key``, and ONE row of the human queue (kind ``notice``) linking to the
okuro place where the action is. A notice whose action is "Nothing to do" is
not an item: it waits on nobody. On the key of an open item it is the source
saying the problem no longer needs the owner (a GPU job started, the cause
changed), and it resolves the item.

LIFECYCLE (one row per key, :func:`decide`)::

    new        no row, or the problem was gone over REOPEN_WINDOW_S → opens
    re-fire    open: last_seen / count / text updated — never a new push
    louder     severity above the loudest seen → pushes again
    resolved   the source reported it fixed (resolve), or its TTL lapsed
    dismissed  the owner dismissed it; a re-fire while the problem never went
               away leaves it dismissed
    reopened   back within REOPEN_WINDOW_S of going away → open again, silent

PUSH RULE. An item pushes only when it is new (or louder) AND its severity is
warning/urgent AND it has a real action. Info and normal never push. Quiet
hours (the GPU night rule): a non-urgent push waits silently; when they end,
:func:`flush` sends ONE push "N things wait for you" — only if something new
waited — whose tap opens the Inbox. Urgent pushes at once.

A failing store never silences a needs-you notice: it is pushed directly.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Optional

from okuro.resolve import coerce

from .notice import AGENT, NORMAL, OWNER, SEVERITIES, URGENT, WARNING, Notice, has_action

log = logging.getLogger("okuro.notify.owner")

#: A problem back within this long of going away reopens its item silently.
REOPEN_WINDOW_S = 24 * 3600.0
#: A push that failed (no keyring here, push service down) is retried this long.
RETRY_FOR_S = 24 * 3600.0
#: Where the morning push opens: the Inbox, filtered to owner notices.
INBOX_LINK = "/start/inbox?kind=notice"
PUSHABLE = (WARNING, URGENT)
#: Push outcomes that are an answer; anything else is retried by :func:`flush`.
FINAL_PUSH = frozenset({"sent", "held", "suppressed", "refused", "skipped"})
TABLE = "owner_notices"


def pushable(n: Notice) -> bool:
    """Would this notice ring the owner's phone if its item were new?"""
    return n.severity in PUSHABLE and has_action(n.action)


def _rank(sev: str) -> int:
    return SEVERITIES.index(sev) if sev in SEVERITIES else 0


def _db(db=None):
    if db is not None:
        return db
    from okuro.db import get_db

    return get_db()


# ---- lifecycle (pure) -------------------------------------------------------------

def _lapsed(row: dict, now: float) -> bool:
    ttl = row.get("ttl_s")
    return bool(ttl) and now - float(row["last_seen"]) > float(ttl)


def _gone_at(row: dict, now: float) -> Optional[float]:
    """When the problem went away — None while it never did."""
    if row["status"] == "resolved":
        return float(row["resolved_at"] or row["last_seen"])
    if row.get("gone_at") is not None:
        return float(row["gone_at"])
    if _lapsed(row, now):
        return float(row["last_seen"]) + float(row["ttl_s"])
    return None


def decide(row: Optional[dict], n: Notice, now: float) -> tuple[str, bool]:
    """``(event, louder_or_new)`` for notice ``n`` against its stored ``row``.

    event: ``new`` · ``updated`` · ``louder`` · ``reopened`` · ``dismissed``
    (the owner dismissed it and the problem never went away). The flag says
    the item earned a push — whether it gets one is :func:`pushable`."""
    if row is None:
        return "new", True
    louder = _rank(n.severity) > _rank(row["top_severity"])
    if row["status"] == "open" and not _lapsed(row, now):
        return ("louder", True) if louder else ("updated", False)
    gone = _gone_at(row, now)
    if gone is None:
        return ("reopened", True) if louder else ("dismissed", False)
    if now - gone <= REOPEN_WINDOW_S:
        return "reopened", louder
    return "new", True


# ---- the store ----------------------------------------------------------------------

_TEXT = ("source", "headline", "action", "details", "link", "severity", "notice", "ttl_s")


def _text(n: Notice, ttl_s: Optional[float]) -> dict:
    return {"source": n.source, "headline": n.headline, "action": n.action,
            "details": n.details, "link": n.link, "severity": n.severity,
            "notice": json.dumps(n.to_dict(), ensure_ascii=False),
            "ttl_s": float(ttl_s) if ttl_s else None}


def _store(n: Notice, ttl_s: Optional[float], now: float, db) -> tuple[str, bool, dict]:
    """Apply ``n`` to its row under the writer lock. Returns (event, flag, row after)."""
    key = n.dedupe_key
    text = _text(n, ttl_s)
    with db.write() as conn:
        row = conn.execute(f"SELECT * FROM {TABLE} WHERE id = ?", (key,)).fetchone()
        row = dict(row) if row is not None else None
        event, flag = decide(row, n, now)
        if row is None:
            conn.execute(
                f"INSERT INTO {TABLE} (id, {', '.join(_TEXT)}, top_severity, status, episode, "
                f"count, first_seen, opened_at, last_seen) VALUES (?, {', '.join('?' for _ in _TEXT)}, "
                f"?, 'open', 1, 1, ?, ?, ?)",
                (key, *(text[k] for k in _TEXT), n.severity, now, now, now))
        elif event in ("new", "reopened"):
            top = n.severity if event == "new" else max(
                (n.severity, row["top_severity"]), key=_rank)
            conn.execute(
                f"UPDATE {TABLE} SET {', '.join(f'{k} = ?' for k in _TEXT)}, top_severity = ?, "
                f"status = 'open', episode = episode + 1, count = 1, opened_at = ?, last_seen = ?, "
                f"resolved_at = NULL, resolved_by = NULL, gone_at = NULL, push = '', "
                f"pushed_at = NULL, held_at = NULL, push_error = NULL WHERE id = ?",
                (*(text[k] for k in _TEXT), top, now, now, key))
        elif event in ("updated", "louder"):
            top = max((n.severity, row["top_severity"]), key=_rank)
            conn.execute(
                f"UPDATE {TABLE} SET {', '.join(f'{k} = ?' for k in _TEXT)}, top_severity = ?, "
                f"count = count + 1, last_seen = ? WHERE id = ?",
                (*(text[k] for k in _TEXT), top, now, key))
        else:  # dismissed, still here: the owner's answer stands
            conn.execute(f"UPDATE {TABLE} SET count = count + 1, last_seen = ?, severity = ?, "
                         f"details = ? WHERE id = ?", (now, n.severity, n.details, key))
        after = dict(conn.execute(f"SELECT * FROM {TABLE} WHERE id = ?", (key,)).fetchone())
    return event, flag, after


def _mark(db, key: str, episode: int, **cols) -> None:
    """Record this episode's push — never over a newer episode of the key."""
    sets = ", ".join(f"{k} = ?" for k in cols)
    db.execute(f"UPDATE {TABLE} SET {sets} WHERE id = ? AND episode = ?",
               (*cols.values(), key, episode))


# ---- push ---------------------------------------------------------------------------

def _quiet(now: float, quiet: Optional[bool]) -> bool:
    if quiet is not None:
        return quiet
    from .deliver import is_quiet

    try:
        return is_quiet(now)
    except Exception:  # noqa: BLE001 — no window config: never hold
        return False


def _push_now(n: Notice, transports, now: float) -> dict:
    """One okuro web push of ``n`` (payload: headline, action, link, key).
    deliver's per-key dedupe is off: the item IS the dedupe (one push per
    episode, louder excepted), and deliver records a claim before the
    transport answers — a failed push would block its own retry."""
    from .deliver import send

    rows = send(n, ["push"], quiet=False, dedupe=False, transports=transports, now=now)
    return next((r for r in rows if r.get("channel") == "push"), None) or {
        "channel": "push", "status": "failed", "error": "no push row"}


def _push_item(item: dict, n: Notice, now: float, db, transports, quiet) -> list[dict]:
    key, episode = item["id"], int(item["episode"])
    if n.severity != URGENT and _quiet(now, quiet):
        _mark(db, key, episode, push="held", held_at=now)
        return [{"channel": "push", "status": "held",
                 "error": "quiet hours — in the morning push"}]
    row = _push_now(n, transports, now)
    status = str(row.get("status") or "failed")
    # Anything not final (a failed send) stays "pending" for the next pass —
    # the design, so the substitution is logged at DEBUG.
    _mark(db, key, episode,
          push=coerce(status, FINAL_PUSH, "pending", what="notify.owner.push_status",
                      severity=logging.DEBUG),
          pushed_at=now if status == "sent" else None,
          push_error=None if status == "sent" else str(row.get("error") or status)[:300])
    return [row]


# ---- the door -----------------------------------------------------------------------

def notify_owner(n: Notice, *, ttl_s: Optional[float] = None, announce: bool = True,
                 now: Optional[float] = None, db=None, transports=None,
                 quiet: Optional[bool] = None) -> dict:
    """Tell the owner: ``n`` becomes (or updates) its queue item, and the
    item pushes when :func:`decide` and :func:`pushable` say so.

    ``ttl_s``: a transient source's lifetime — no re-fire for this long and the
    item resolves by itself. ``announce=False``: keep the item, never push now
    (a problem the owner was already told about elsewhere).

    Returns ``{event, rows}`` — rows in okuro.notify's shape: ``queue`` (the
    item: ``sent`` = stored) and ``push`` when one was decided. An agent notice
    goes to the next agent's bootstrap; a test notice to the ntfy test topic."""
    from .deliver import owner_ntfy_url, send

    ts = time.time() if now is None else now
    if n.test:
        return {"event": "test", "rows": send(n, ["ntfy"], ntfy_url=owner_ntfy_url(),
                                              transports=transports)}
    if n.audience == AGENT:
        return {"event": "agent", "rows": send(n, ["bootstrap"], transports=transports)}
    if not has_action(n.action):
        closed = resolve(n.dedupe_key, why="fixed", now=ts, db=db)
        return {"event": "resolved" if closed else "ignored",
                "rows": [{"channel": "queue", "status": "sent" if closed else "refused",
                          "error": None if closed else "nothing to do — not an item"}]}
    try:
        d = _db(db)
        event, flag, item = _store(n, ttl_s, ts, d)
    except Exception as exc:  # noqa: BLE001 — the store must never silence a needs-you notice
        log.exception("owner notice %s: store failed", n.dedupe_key)
        rows = [{"channel": "queue", "status": "failed", "error": str(exc)[:300]}]
        if announce and pushable(n):
            rows += send(n, ["push"], transports=transports, now=ts)
        return {"event": "store-failed", "rows": rows}
    rows = [{"channel": "queue", "status": "sent", "event": event,
             "ref": f"{item['id']}@{item['episode']}"}]
    if flag and announce and pushable(n):
        try:
            rows += _push_item(item, n, ts, d, transports, quiet)
        except Exception as exc:  # noqa: BLE001 — the item stands; flush retries the push
            log.exception("owner notice %s: push failed", n.dedupe_key)
            _mark(d, item["id"], int(item["episode"]), push="pending", push_error=str(exc)[:300])
            rows.append({"channel": "push", "status": "failed", "error": str(exc)[:300]})
    log.info("owner notice %s: %s → %s", n.dedupe_key, event,
             [(r.get("channel"), r.get("status")) for r in rows])
    return {"event": event, "rows": rows}


def resolve(key: str, *, why: str = "fixed", now: Optional[float] = None, db=None) -> bool:
    """The source says the problem is fixed. True when an open item closed.
    A dismissed item only learns the problem went away (its return within a
    day then reopens it silently)."""
    ts = time.time() if now is None else now
    d = _db(db)
    with d.write() as conn:
        row = conn.execute(f"SELECT status, gone_at FROM {TABLE} WHERE id = ?", (key,)).fetchone()
        if row is None:
            return False
        if row["status"] == "open":
            conn.execute(f"UPDATE {TABLE} SET status = 'resolved', resolved_at = ?, "
                         f"resolved_by = ?, held_at = NULL WHERE id = ?", (ts, why, key))
            return True
        if row["status"] == "dismissed" and row["gone_at"] is None:
            conn.execute(f"UPDATE {TABLE} SET gone_at = ? WHERE id = ?", (ts, key))
    return False


def dismiss(key: str, *, episode: Optional[int] = None, now: Optional[float] = None,
            db=None) -> bool:
    """The owner dismissed the item (Inbox). ``episode``: only that one — an
    old inbox row never dismisses a newer opening of the same problem."""
    ts = time.time() if now is None else now
    sql = (f"UPDATE {TABLE} SET status = 'dismissed', resolved_at = ?, resolved_by = 'owner', "
           f"gone_at = NULL, held_at = NULL WHERE id = ? AND status = 'open'")
    args: tuple = (ts, key)
    if episode is not None:
        sql += " AND episode = ?"
        args += (int(episode),)
    cur = _db(db).execute(sql, args)
    return bool(getattr(cur, "rowcount", 0))


def split_ref(ref_id: str) -> tuple[str, Optional[int]]:
    """``"<key>@<episode>"`` (the inbox ref) → ``(key, episode)``."""
    key, _, ep = str(ref_id or "").rpartition("@")
    if key and ep.isdigit():
        return key, int(ep)
    return str(ref_id or ""), None


def dismiss_ref(db, ref_id: str, action: str) -> Optional[str]:
    """okuro.sense.inbox's producer hook: an Inbox dismiss dismisses the item."""
    if action != "dismiss":
        return None
    key, episode = split_ref(ref_id)
    return "dismissed" if dismiss(key, episode=episode, db=db) else None


def expire(*, now: Optional[float] = None, db=None) -> int:
    """Items whose TTL lapsed without a re-fire → resolved (``ttl``); a
    dismissed one learns its problem went away. Returns how many resolved."""
    ts = time.time() if now is None else now
    d = _db(db)
    # Two single statements, each atomic on its own: this runs every minute,
    # and an empty pass must not take the writer lock for nothing.
    cur = d.execute(
        f"UPDATE {TABLE} SET status = 'resolved', resolved_by = 'ttl', "
        f"resolved_at = last_seen + ttl_s, held_at = NULL "
        f"WHERE status = 'open' AND ttl_s IS NOT NULL AND last_seen + ttl_s < ?", (ts,))
    d.execute(
        f"UPDATE {TABLE} SET gone_at = last_seen + ttl_s WHERE status = 'dismissed' "
        f"AND gone_at IS NULL AND ttl_s IS NOT NULL AND last_seen + ttl_s < ?", (ts,))
    return int(getattr(cur, "rowcount", 0) or 0)


# ---- flush: expiry, retries, the morning push ----------------------------------------

def morning_notice(headlines: list[str], *, only_notices: bool = True) -> Notice:
    """ONE push when quiet hours end, for what waited silently."""
    k = len(headlines)
    return Notice(headline=f"{k} thing{'s wait' if k != 1 else ' waits'} for you",
                  action="Open them in okuro's Inbox.", severity=NORMAL,
                  source="okuro-notify", dedupe_key="notify:morning", repeat_after_s=0.0,
                  link=INBOX_LINK if only_notices else "/start/inbox",
                  details="\n".join(f"• {h}" for h in headlines)[:3000])


def _morning(ts: float, d, transports, held) -> list[dict]:
    from .deliver import HeldQueue

    q = held or HeldQueue()
    waiting = d.fetchone(f"SELECT 1 AS x FROM {TABLE} WHERE status = 'open' "
                         f"AND held_at IS NOT NULL LIMIT 1")
    if waiting is None and not q.path.exists():
        return []
    with d.write() as conn:
        rows = [dict(r) for r in conn.execute(
            f"SELECT id, episode, headline, held_at FROM {TABLE} "
            f"WHERE status = 'open' AND held_at IS NOT NULL ORDER BY held_at").fetchall()]
        for r in rows:
            conn.execute(f"UPDATE {TABLE} SET held_at = NULL, push = 'sent', pushed_at = ? "
                         f"WHERE id = ? AND episode = ?", (ts, r["id"], r["episode"]))
    others = q.take(channel="push") if q.path.exists() else []
    heads = [r["headline"] for r in rows]
    for o in others:
        try:
            heads.append(Notice.from_dict(o["notice"]).headline)
        except (TypeError, ValueError, KeyError):
            continue
    if not heads:
        return []
    row = _push_now(morning_notice(heads, only_notices=not others), transports, ts)
    if row.get("status") not in FINAL_PUSH:
        # not told: hold them again, the next flush tries once more
        for r in rows:
            _mark(d, r["id"], int(r["episode"]), held_at=r["held_at"], push="held")
        for o in others:
            q.hold(Notice.from_dict(o["notice"]), "push", "", float(o.get("at") or ts))
    return [dict(row, digest_of=len(heads))]


def flush(*, now: Optional[float] = None, db=None, transports=None, held=None,
          window=None) -> list[dict]:
    """Expire lapsed items, retry failed pushes, and — outside quiet hours —
    send the ONE morning push, then the rest of the held digest (ntfy/desktop,
    okuro.notify.deliver.flush_held). Called every minute by the reminder
    timer and every 5 min by the health watch (which runs while the daemon is
    down). Returns result rows."""
    from .deliver import flush_held, is_quiet

    ts = time.time() if now is None else now
    d = _db(db)
    out: list[dict] = []
    try:
        n = expire(now=ts, db=d)
        if n:
            out.append({"channel": "queue", "status": "expired", "count": n})
    except Exception as exc:  # noqa: BLE001 — no table yet: nothing to expire
        log.debug("owner notices: expire skipped: %s", exc)
    if db is None and transports is None:
        # root jobs' notices (rkhunter, ClamAV) — only on the real store/phone
        try:
            from .spool import collect

            taken = collect()
            if taken:
                out.append({"channel": "spool", "status": "sent", "count": len(taken)})
        except Exception as exc:  # noqa: BLE001 — a bad spool never stops the flush
            log.exception("owner notices: spool collect failed")
            out.append({"channel": "spool", "status": "failed", "error": str(exc)[:300]})
    try:
        quiet = is_quiet(ts, window=window)
    except Exception:  # noqa: BLE001
        quiet = False
    try:
        pending =[dict(r) for r in d.fetchall(
            f"SELECT id, episode, notice FROM {TABLE} WHERE status = 'open' AND push = 'pending' "
            f"AND opened_at > ?", (ts - RETRY_FOR_S,))]
    except Exception as exc:  # noqa: BLE001
        log.debug("owner notices: retry skipped: %s", exc)
        pending = []
    for r in pending:
        try:
            n = Notice.from_dict(json.loads(r["notice"] or "{}"))
        except (TypeError, ValueError):
            _mark(d, r["id"], int(r["episode"]), push="refused", push_error="unreadable notice")
            continue
        out += _push_item(r, n, ts, d, transports, quiet)
    if not quiet:
        try:
            out += _morning(ts, d, transports, held)
        except Exception as exc:  # noqa: BLE001
            log.exception("owner notices: morning push failed")
            out.append({"channel": "push", "status": "failed", "error": str(exc)[:300]})
    out += flush_held(now=ts, transports=transports, held=held, window=window)
    return out


# ---- readers ------------------------------------------------------------------------

def open_items(*, now: Optional[float] = None, db=None) -> list[dict]:
    """Open items, loudest first — a lapsed TTL counts as closed (pure read)."""
    ts = time.time() if now is None else now
    rows = [dict(r) for r in _db(db).fetchall(
        f"SELECT * FROM {TABLE} WHERE status = 'open' ORDER BY opened_at")]
    return [r for r in rows if not _lapsed(r, ts)]


def link_of(ref_id: str, *, db=None) -> str:
    """The okuro place an item's action is at ("" when it has none)."""
    key, _ = split_ref(ref_id)
    row = _db(db).fetchone(f"SELECT link FROM {TABLE} WHERE id = ?", (key,))
    return str((row or {}).get("link") or "")


__all__ = ["FINAL_PUSH", "INBOX_LINK", "PUSHABLE", "REOPEN_WINDOW_S", "RETRY_FOR_S", "decide",
           "dismiss", "dismiss_ref", "expire", "flush", "link_of", "morning_notice",
           "notify_owner", "open_items", "pushable", "resolve", "split_ref"]
