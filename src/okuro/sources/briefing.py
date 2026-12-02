# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The daily email briefing from okuro sources — settings, recipients,
#          item selection (watermark), rendering in a chosen design system,
#          sending through Apprise, and a send log. Daemon entry `sources-briefing`.
# index: DEFAULTS | class BriefingStore | def select_items | def render |
#        def _post_apprise | def _check_login | def send | def tick
# AGENT_HEADER_END -->
"""Daily briefing email for okuro sources.

    sources-briefing (hourly) ── due? ── select (watermark) ── render(kit) ── send ── stamp

* DESIGN SYSTEM IS A SETTING (``kit`` + ``ground``), resolved through
  :mod:`okuro.sources.email_theme` — the email carries the kit's resolved
  values inline, because email clients drop ``<style>`` and ``var()``.
* Every email is tagged "Made with okuro".
* TRANSPORT: Apprise's stateless ``/notify/`` with a ``mailto://`` URL built at
  send time from ``mail_user`` + ``mail_host`` + the keyring entry NAMED by
  ``password_key``. The password exists in exactly one place — the entry the
  user already rotates. (A pre-built URL in its own entry would be a second
  copy; the external scanner's briefing failed for three weeks when one copy
  was rotated and the other was not.)
* WATERMARK: items are stamped ``briefed_at`` only after a REAL send reached at
  least one recipient. A test send never stamps — testing must not eat items.
"""

from __future__ import annotations

import html
import json
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from okuro.clock import utc_iso

log = logging.getLogger(__name__)

_MIGRATION = Path(__file__).resolve().parents[1] / "db" / "migrations" / "188_briefing.sql"

DEFAULTS = {
    "enabled": "0",
    "title": "Briefing",
    "sender_name": "okuro",
    "kit": "okuro-ds",
    "ground": "light",
    "send_at": "07:00",          # HH:MM in `timezone`
    "catch_up_hours": "3",       # a missed send may still go out this long after send_at, never later
    "timezone": "UTC",
    "limit": "5",                # items per email
    "min_items": "3",            # fewer qualifying items → skip (they wait for tomorrow)
    "min_score": "5",            # importance an item needs to be briefed
    "mail_user": "",              # SMTP account, e.g. "name" for name@gmail.com
    "mail_host": "gmail.com",     # Apprise mailto host
    "password_key": "",           # keyring entry NAME holding the SMTP / app password
    "apprise_url": "http://localhost:13106",
}

TAG = "Made with okuro"


# ---- store -------------------------------------------------------------------

class BriefingStore:
    def __init__(self, db=None):
        self._db = db
        self._ready = False

    def db(self):
        if self._db is None:
            from okuro.db import get_db

            self._db = get_db()
        if not self._ready:
            from okuro.sources.store import SourceStore

            SourceStore(db=self._db).db()      # sources tables first (items FK)
            cols = {r["name"] for r in self._db.fetchall("PRAGMA table_info(source_items)", ())}
            text = "\n".join(l for l in _MIGRATION.read_text().splitlines() if not l.lstrip().startswith("--"))
            for stmt in (s.strip() for s in text.split(";") if s.strip()):
                if stmt.upper().startswith("ALTER TABLE SOURCE_ITEMS ADD COLUMN BRIEFED_AT"):
                    if "briefed_at" in cols:
                        continue
                self._db.execute(stmt)
            self._ready = True
        return self._db

    # settings
    def settings(self) -> dict:
        rows = self.db().fetchall("SELECT key, value FROM briefing_settings", ())
        return {**DEFAULTS, **{r["key"]: r["value"] for r in rows}}

    def configure(self, **values) -> dict:
        unknown = set(values) - set(DEFAULTS)
        if unknown:
            raise ValueError(f"unknown setting(s) {sorted(unknown)} — known: {sorted(DEFAULTS)}")
        for k, v in values.items():
            if v is None:
                continue
            self.db().execute("INSERT INTO briefing_settings (key, value) VALUES (?, ?) "
                              "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, str(v)))
        return self.settings()

    # recipients
    def recipients(self, enabled_only: bool = False) -> list[dict]:
        sql = "SELECT * FROM briefing_recipients" + (" WHERE enabled=1" if enabled_only else "")
        return self.db().fetchall(sql + " ORDER BY email", ())

    def add_recipient(self, email: str, name: Optional[str] = None, enabled: bool = True) -> dict:
        email = email.strip()
        if "@" not in email:
            raise ValueError(f"not an email address: {email!r}")
        self.db().execute(
            "INSERT INTO briefing_recipients (email, name, enabled, created_at) VALUES (?,?,?,?) "
            "ON CONFLICT(email) DO UPDATE SET name=COALESCE(excluded.name, name), enabled=excluded.enabled",
            (email, name, 1 if enabled else 0, utc_iso()))
        return self.db().fetchone("SELECT * FROM briefing_recipients WHERE email=?", (email,))

    def remove_recipient(self, email: str) -> bool:
        cur = self.db().execute("DELETE FROM briefing_recipients WHERE email=?", (email.strip(),))
        return (cur.rowcount or 0) > 0

    # sends
    def record(self, *, test: bool, kit: str, items: int, recipients: int, delivered: int,
               outcome: str, error: Optional[str] = None) -> None:
        self.db().execute(
            "INSERT INTO briefing_sends (id, sent_at, test, kit, items, recipients, delivered, outcome, error)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex[:12], utc_iso(), 1 if test else 0, kit, items, recipients, delivered,
             outcome, error))

    def sends(self, limit: int = 10) -> list[dict]:
        return self.db().fetchall("SELECT * FROM briefing_sends ORDER BY sent_at DESC LIMIT ?", (int(limit),))

    def sent_on(self, local_date: str, tz: str) -> bool:
        """A real send (or deliberate skip) already happened on this local date."""
        for r in self.db().fetchall(
                "SELECT sent_at FROM briefing_sends WHERE test=0 AND outcome IN ('sent','partial','skipped')"
                " ORDER BY sent_at DESC LIMIT 5", ()):
            if _local(r["sent_at"], tz).date().isoformat() == local_date:
                return True
        return False


def _local(iso: str, tz: str) -> datetime:
    from zoneinfo import ZoneInfo

    dt = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return dt.astimezone(ZoneInfo(tz))


# ---- selection ------------------------------------------------------------------

def select_items(store: BriefingStore, *, limit: int, min_score: int, preview: bool = False) -> list[dict]:
    """Oldest unbriefed, extracted items at or above ``min_score``. With
    ``preview`` and nothing pending, the newest extracted items instead — so a
    test send always shows real content without consuming the queue."""
    # routed_to='todos' is the ONE definition of "worth surfacing": an item the
    # ingest gates turned away (below score, follow-only, or a subject already
    # tracked — e.g. a name variant) must not reach the email either. Two
    # consumers with two rules is how a merged duplicate reappeared in the
    # preview (2026-10-04).
    base = ("SELECT i.*, s.label AS source_label FROM source_items i JOIN sources s ON s.id=i.source_id"
            " WHERE i.stage='done' AND i.extraction IS NOT NULL AND i.routed_to='todos'"
            " AND CAST(json_extract(i.extraction,'$.importance_score') AS INTEGER) >= ?")
    rows = store.db().fetchall(base + " AND i.briefed_at IS NULL ORDER BY i.first_seen_at ASC LIMIT ?",
                               (int(min_score), int(limit)))
    if not rows and preview:
        rows = store.db().fetchall(base + " ORDER BY i.updated_at DESC LIMIT ?", (int(min_score), int(limit)))
    for r in rows:
        try:
            r["extraction"] = json.loads(r["extraction"])
        except (TypeError, ValueError):
            r["extraction"] = {}
    return rows


# ---- rendering ------------------------------------------------------------------

def _e(s) -> str:
    return html.escape(str(s or ""), quote=True)


def _card(item: dict, t) -> str:
    x = item.get("extraction") or {}
    headline = x.get("tool_name") or x.get("title") or item.get("title") or "Untitled"
    action = x.get("title") or ""
    what = x.get("what_it_is") or ""
    why = x.get("brief") or ""
    score = int(x.get("importance_score") or 0)
    sig = t.signals.get("success" if score >= 8 else "info") or (t.accent_bg, t.accent_fg)
    meta = " · ".join(p for p in (f"@{item.get('author')}" if item.get("author") else "",
                                  item.get("platform") or "",
                                  (item.get("posted_at") or item.get("first_seen_at") or "")[:10]) if p)
    links = [(lbl, x.get(k)) for lbl, k in (("Website", "official_url"), ("Code", "repo_url"), ("Docs", "docs_url"))]
    links = [(lbl, u) for lbl, u in links if u] + [("Source", item.get("url"))]
    link_html = " &nbsp;·&nbsp; ".join(
        f'<a href="{_e(u)}" style="color:{t.foreground};text-decoration:underline;">{_e(lbl)}</a>'
        for lbl, u in links if u)
    body = f'<p style="margin:8px 0 0 0;font-size:{t.size_body}px;line-height:1.5;color:{t.foreground};">{_e(what)}</p>' if what else ""
    whyp = f'<p style="margin:6px 0 0 0;font-size:{t.size_body}px;line-height:1.5;color:{t.muted};">{_e(why)}</p>' if why else ""
    act = f'<p style="margin:10px 0 0 0;font-size:{t.size_meta}px;line-height:1.4;color:{t.foreground};font-weight:{t.weight_heading};">→ {_e(action)}</p>' if action and action != headline else ""
    return f"""
<tr><td style="padding:0 0 16px 0;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{t.surface}" style="background:{t.surface};border:{t.border_px}px solid {t.border};border-radius:{t.radius}px;">
    <tr><td style="padding:20px;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
        <td style="font-family:{t.font_stack};font-size:{t.size_meta}px;color:{t.faint};">{_e(meta)}</td>
        <td align="right" style="font-family:{t.font_stack};">
          <span style="display:inline-block;padding:2px 8px;font-size:{t.size_meta}px;font-weight:{t.weight_heading};background:{sig[0]};color:{sig[1]};border-radius:{t.radius}px;">{score}/10</span>
        </td></tr></table>
      <div style="font-family:{t.font_stack};">
        <p style="margin:10px 0 0 0;font-size:{t.size_heading}px;line-height:1.3;font-weight:{t.weight_heading};color:{t.foreground};">{_e(headline)}</p>
        {body}{whyp}{act}
        <p style="margin:12px 0 0 0;font-size:{t.size_meta}px;line-height:1.4;color:{t.muted};">{link_html}</p>
      </div>
    </td></tr>
  </table>
</td></tr>"""


def render(items: list[dict], settings: dict, *, test: bool = False, now: Optional[datetime] = None) -> tuple[str, str]:
    """(subject, html) — every visual value comes from the configured kit."""
    from okuro.sources.email_theme import email_theme

    t = email_theme(settings["kit"], settings["ground"])
    now = now or datetime.now(timezone.utc)
    title = settings["title"]
    date = now.strftime("%A, %-d %B %Y")
    subject = f"{'[TEST] ' if test else ''}{title} — {len(items)} new · {now.strftime('%-d %b')}"
    cards = "".join(_card(i, t) for i in items) or (
        f'<tr><td style="font-family:{t.font_stack};font-size:{t.size_body}px;color:{t.muted};padding:0 0 16px 0;">Nothing new today.</td></tr>')
    test_banner = (f'<tr><td style="padding:0 0 16px 0;font-family:{t.font_stack};font-size:{t.size_meta}px;'
                   f'color:{t.muted};">Test send — the queue was not consumed.</td></tr>') if test else ""
    doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="{t.ground}"><meta name="supported-color-schemes" content="{t.ground}">
<title>{_e(subject)}</title></head>
<body style="margin:0;padding:0;background:{t.background};" bgcolor="{t.background}">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{t.background}" style="background:{t.background};">
<tr><td align="center" style="padding:24px 12px;">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" style="width:100%;max-width:600px;">
  <tr><td bgcolor="{t.accent_bg}" style="background:{t.accent_bg};padding:24px;border-radius:{t.radius}px;font-family:{t.font_stack};">
    <p style="margin:0;font-size:{t.size_meta}px;letter-spacing:0.08em;text-transform:uppercase;color:{t.accent_fg};">{_e(date)}</p>
    <p style="margin:6px 0 0 0;font-size:{t.size_title}px;line-height:1.15;font-weight:{t.weight_title};color:{t.accent_fg};">{_e(title)}</p>
    <p style="margin:6px 0 0 0;font-size:{t.size_body}px;color:{t.accent_fg};">{len(items)} development{'s' if len(items) != 1 else ''} from the sources you follow</p>
  </td></tr>
  <tr><td style="height:24px;line-height:24px;font-size:0;">&nbsp;</td></tr>
  {test_banner}
  {cards}
  <tr><td style="border-top:{t.border_px}px solid {t.separator};padding:16px 0 0 0;font-family:{t.font_stack};font-size:{t.size_meta}px;line-height:1.5;color:{t.faint};">
    <span style="color:{t.muted};font-weight:{t.weight_heading};">{TAG}</span> &nbsp;·&nbsp; design system: {_e(t.kit)}
  </td></tr>
</table></td></tr></table>
</body></html>"""
    return subject, doc


# ---- sending ---------------------------------------------------------------------

def _post_apprise(apprise_url: str, target: str, subject: str, body: str) -> tuple[bool, str]:
    import requests

    try:
        r = requests.post(f"{apprise_url.rstrip('/')}/notify/",
                          data={"urls": target, "title": subject, "body": body,
                                "type": "info", "format": "html"}, timeout=60)
        return r.status_code == 200, f"HTTP {r.status_code}"
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


def _password(s: dict) -> str:
    if not s["mail_user"] or not s["password_key"]:
        raise ValueError("set mail_user and password_key (the keyring entry holding the mail password)")
    from okuro.keyring import refs

    try:
        # the password goes only to the mail host it belongs to (keyring scope):
        # changing mail_host can not redirect it to another server.
        pw = refs.resolve_for(s["password_key"], f"smtp://smtp.{s['mail_host']}")
    except refs.SecretRefError as exc:
        raise ValueError(f"keyring entry {s['password_key']!r} refused: {exc.reason}") from None
    if not pw:
        raise ValueError(f"keyring entry {s['password_key']!r} is empty")
    return pw


def _transport(s: dict) -> str:
    """``mailto://user:password@host`` from settings + ONE keyring entry."""
    pw = _password(s)
    return f"mailto://{quote(s['mail_user'], safe='')}:{quote(pw, safe='')}@{s['mail_host']}"


class MailLoginRejected(RuntimeError):
    """The mail server refused the password in ``password_key``."""


def _check_login(s: dict) -> None:
    """Log in once (STARTTLS, no mail sent) before posting to every recipient.

    Apprise reports a rejected password as HTTP 424 "connection error" per
    recipient — 2026-10-10..13 the briefing failed four days on that, after the
    app password was rotated into a DIFFERENT keyring entry than this setting
    names. Raises :class:`MailLoginRejected` naming the entry; any other probe
    failure (DNS, network, a host that is not ``smtp.<mail_host>``) is left to
    Apprise, which knows more hosts than this guess.
    """
    import smtplib
    import ssl

    host = f"smtp.{s['mail_host']}"
    user = s["mail_user"] if "@" in s["mail_user"] else f"{s['mail_user']}@{s['mail_host']}"
    try:
        with smtplib.SMTP(host, 587, timeout=15) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            smtp.login(user, _password(s))
    except smtplib.SMTPAuthenticationError as exc:
        raise MailLoginRejected(
            f"mail login rejected by {host} ({exc.smtp_code}): keyring entry "
            f"{s['password_key']!r} holds a password the server no longer accepts — "
            f"store the current app password there, or point password_key at the entry "
            f"that has it (okuro sources briefing set password_key <entry>)") from None
    except (OSError, smtplib.SMTPException) as exc:
        log.warning("sources-briefing: login probe of %s inconclusive (%s); sending anyway",
                    host, exc)


def _target(base: str, email: str, sender_name: str) -> str:
    return f"{base.rstrip('/')}/{quote(email)}?name={quote(sender_name)}"


def send(*, test_to: Optional[list[str]] = None, store: Optional[BriefingStore] = None,
         post=_post_apprise, transport: Optional[str] = None) -> dict:
    """Render and send. ``test_to`` sends ONLY to those addresses, never stamps
    the watermark and is logged as a test. Without it: the enabled recipients."""
    store = store or BriefingStore()
    s = store.settings()
    test = bool(test_to)
    items = select_items(store, limit=int(s["limit"]), min_score=int(s["min_score"]), preview=test)
    if not test and len(items) < int(s["min_items"]):
        store.record(test=False, kit=s["kit"], items=len(items), recipients=0, delivered=0,
                     outcome="skipped", error=f"{len(items)} < min_items {s['min_items']}")
        return {"outcome": "skipped", "items": len(items)}
    subject, body = render(items, s, test=test)
    if transport is None:
        _check_login(s)
        transport = _transport(s)
    to = test_to or [r["email"] for r in store.recipients(enabled_only=True)]
    results = {email: post(s["apprise_url"], _target(transport, email, s["sender_name"]), subject, body)
               for email in to}
    delivered = sum(1 for ok, _ in results.values() if ok)
    outcome = "sent" if delivered == len(to) and to else "partial" if delivered else "failed"
    errors = {e: msg for e, (ok, msg) in results.items() if not ok}
    store.record(test=test, kit=s["kit"], items=len(items), recipients=len(to), delivered=delivered,
                 outcome=outcome, error=json.dumps(errors) if errors else None)
    if not test and delivered:
        now = utc_iso()
        for i in items:
            store.db().execute("UPDATE source_items SET briefed_at=? WHERE id=?", (now, i["id"]))
    # recipient addresses never leave this function in the summary
    return {"outcome": outcome, "test": test, "items": len(items), "recipients": len(to),
            "delivered": delivered, "subject": subject, "kit": s["kit"],
            "errors": list(errors.values())}


def tick(*, now: Optional[datetime] = None, store: Optional[BriefingStore] = None) -> dict:
    """Daemon handler for ``sources-briefing`` (hourly). Sends once per local
    day, at or after ``send_at``.

    Not due / disabled / below ``min_items`` are quiet noops. A send that
    reached nobody RAISES after it is recorded (the run is a failure, and the
    next hour retries — ``sent_on`` ignores failed sends); one that reached
    only some recipients ends ``JobPartial`` (okuro.system.job_status). Before
    2026-10-05 both returned a dict the daemon recorded as "ok".
    """
    store = store or BriefingStore()
    s = store.settings()
    if s["enabled"] not in ("1", "true", "True"):
        return {"due": False, "reason": "disabled"}
    from zoneinfo import ZoneInfo

    local = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(s["timezone"]))
    hh, mm = (int(x) for x in s["send_at"].split(":"))
    if (local.hour, local.minute) < (hh, mm):
        return {"due": False, "reason": f"before {s['send_at']} {s['timezone']}"}
    # A bounded catch-up: a daemon that was down at send_at still sends a few
    # hours late, but enabling the briefing (or recovering from an outage) in
    # the evening must not mail every recipient a surprise briefing.
    due_at = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if (local - due_at).total_seconds() > float(s["catch_up_hours"]) * 3600:
        return {"due": False, "reason": f"past the {s['catch_up_hours']} h catch-up window — next send tomorrow"}
    if store.sent_on(local.date().isoformat(), s["timezone"]):
        return {"due": False, "reason": "already sent today"}
    try:
        out = send(store=store)
    except Exception as exc:  # recorded as a failed send, retried next hour
        log.exception("sources-briefing: send failed")
        store.record(test=False, kit=s["kit"], items=0, recipients=0, delivered=0,
                     outcome="failed", error=f"{type(exc).__name__}: {exc}"[:500])
        raise
    outcome = out.get("outcome")
    errors = "; ".join(out.get("errors") or [])[:300]
    if outcome == "failed":
        raise RuntimeError(f"briefing reached 0 of {out.get('recipients', 0)} recipient(s)"
                           + (f": {errors}" if errors else ""))
    if outcome == "partial":
        from okuro.system.job_status import JobPartial

        delivered = int(out.get("delivered") or 0)
        undelivered = int(out.get("recipients") or 0) - delivered
        raise JobPartial(f"briefing reached {delivered} of {delivered + undelivered} "
                         f"recipient(s)" + (f": {errors}" if errors else ""),
                         done=delivered, failed=undelivered)
    return out


__all__ = ["BriefingStore", "DEFAULTS", "MailLoginRejected", "TAG", "render", "select_items", "send", "tick"]
