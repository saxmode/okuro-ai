# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: okuro's own phone notifications (Web Push), the state half: the
#          VAPID key pair (private half in okuro's keyring BY NAME, made once),
#          the devices that turned notifications on (table push_subscriptions),
#          and send_all — one encrypted push per device, devices the push
#          service says are gone (404/410) removed. Only okuro.notify.deliver
#          calls send_all (tests/notify/test_lint.py).
# index:
#   KEYRING_NAME / TTL_S / class Unavailable
#   def vapid_private_key / def public_key / def available   (keys by name)
#   def _safe_endpoint (okuro.net.guard) / parse_subscription / save / remove /
#       devices / is_subscribed                               (the store)
#   def subject                                              (VAPID sub claim)
#   def send_all                                             (encrypt → POST → prune)
# AGENT_HEADER_END -->
"""Web Push for owner notices.

Owner ruling 2026-11-03 (memory 6ec7a3a2): owner phone notifications move
from ntfy to okuro's own web push, so a notice on the phone opens okuro where
he can act on it. This module is the channel's state; the protocol is
:mod:`okuro.notify.webpush`, the rules (audience, quiet hours, dedupe) are
:func:`okuro.notify.deliver.send`.

GRACEFUL ABSENCE. Anything the channel needs and cannot get here — a locked
keyring, an unreadable key — raises :class:`Unavailable` inside this module
and comes back from :func:`send_all` as ``status: "unavailable"`` with a plain
reason. It never raises into a caller.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import time
from typing import Callable, Optional
from urllib.parse import urlsplit

from . import webpush

log = logging.getLogger("okuro.notify.push")

#: The private VAPID key's NAME in okuro's keyring (value: base64url scalar).
KEYRING_NAME = "okuro/push_vapid_key"
#: How long a push service keeps a message for a device that is offline.
TTL_S = 24 * 3600
#: Reuse one signed JWT per push service for this long (Apple: not more often
#: than hourly); it is valid for webpush.JWT_LIFETIME_S.
JWT_REUSE_S = 6 * 3600
#: The push service's answer for a subscription that no longer exists.
GONE = (404, 410)
LABEL_MAX = 60

_jwt_cache: dict = {}


class Unavailable(RuntimeError):
    """The push channel cannot run here; the message is a plain sentence."""


# ---- keys -------------------------------------------------------------------------

def _store():
    if os.environ.get("PYTEST_CURRENT_TEST"):
        # tests pass their own store; the live keyring is never touched from one
        raise Unavailable("no keyring in a test run")
    from okuro.keyring.storage import KeyringStorage

    return KeyringStorage()


@contextlib.contextmanager
def _create_lock():
    from okuro.system import file_lock

    from okuro.db.engine import okuro_home

    path = okuro_home() / "notify" / "push-key.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as lk:
        file_lock.lock(lk)
        try:
            yield
        finally:
            file_lock.unlock(lk)


def vapid_private_key(*, store=None) -> str:
    """The private key, read BY NAME from okuro's keyring — made once, when the
    keyring has none. The value is never logged or returned to a page."""
    s = store if store is not None else _store()
    try:
        key = s.get_key(KEYRING_NAME)
        if not key:
            with _create_lock():
                key = s.get_key(KEYRING_NAME)  # another process may have made it meanwhile
                if not key:
                    key = webpush.new_private_key()
                    s.add_key(KEYRING_NAME, key)
                    log.info("push: made the notification key pair (private half in the "
                             "keyring as %r)", KEYRING_NAME)
    except Unavailable:
        raise
    except Exception as exc:  # noqa: BLE001 — a locked keyring must not crash a caller
        log.debug("push: keyring read failed: %s", type(exc).__name__)
        raise Unavailable("okuro's keyring cannot be read here — unlock it, then try again") from exc
    try:
        webpush.public_key(key)
    except Exception as exc:  # noqa: BLE001
        raise Unavailable(f"the notification key in the keyring ({KEYRING_NAME}) is not valid") from exc
    return key


def public_key(*, store=None) -> str:
    """The browser's ``applicationServerKey`` (base64url)."""
    return webpush.public_key(vapid_private_key(store=store))


def available(*, store=None) -> tuple[bool, str]:
    """``(True, "")`` or ``(False, plain reason)``."""
    try:
        vapid_private_key(store=store)
    except Unavailable as exc:
        return False, str(exc)
    return True, ""


# ---- the store ----------------------------------------------------------------------

def _db(db=None):
    if db is not None:
        return db
    from okuro.db import get_db

    return get_db()


def _safe_endpoint(endpoint: str):
    """``okuro.net.guard`` on the push service's URL — the browser chose it,
    not okuro, so it gets the same check as any URL okuro did not choose: a
    public https host, every address it resolves to globally routable. Returns
    the guard's ``(host, addresses)`` for a pinned connection."""
    from okuro.net.guard import assert_safe_url

    if urlsplit(endpoint).scheme != "https":
        raise ValueError("a push service address starts with https://")
    return assert_safe_url(endpoint)


def parse_subscription(raw: dict) -> tuple[str, str, str]:
    """``(endpoint, p256dh, auth)`` from a browser's ``PushSubscription.toJSON()``,
    or ValueError with a plain sentence."""
    if not isinstance(raw, dict):
        raise ValueError("the subscription is not an object")
    endpoint = str(raw.get("endpoint") or "").strip()
    keys = raw.get("keys") if isinstance(raw.get("keys"), dict) else {}
    p256dh, auth = str(keys.get("p256dh") or "").strip(), str(keys.get("auth") or "").strip()
    try:
        _safe_endpoint(endpoint)
    except Exception as exc:  # noqa: BLE001 — UnsafeURL or a bad URL: one plain refusal
        raise ValueError("the subscription's address is not a public push service") from exc
    try:
        point, secret = webpush.unb64u(p256dh), webpush.unb64u(auth)
    except ValueError as exc:
        raise ValueError("the subscription's keys are not valid") from exc
    if len(point) != 65 or point[0] != 4 or len(secret) != 16:
        raise ValueError("the subscription's keys are not valid")
    return endpoint, p256dh, auth


def save(raw: dict, *, label: str = "", origin: str = "", db=None) -> None:
    """Remember a device (upsert on its endpoint)."""
    endpoint, p256dh, auth = parse_subscription(raw)
    label = " ".join(str(label or "").split())[:LABEL_MAX]
    _db(db).execute(
        "INSERT INTO push_subscriptions (endpoint, p256dh, auth, label, origin) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT(endpoint) DO UPDATE SET "
        "p256dh = excluded.p256dh, auth = excluded.auth, label = excluded.label, "
        "origin = excluded.origin, fail_count = 0",
        (endpoint, p256dh, auth, label, str(origin or "")))


def remove(endpoint: str, *, db=None) -> bool:
    cur = _db(db).execute("DELETE FROM push_subscriptions WHERE endpoint = ?",
                          (str(endpoint or ""),))
    return bool(getattr(cur, "rowcount", 0))


def devices(*, db=None) -> list[dict]:
    return list(_db(db).fetchall(
        "SELECT endpoint, p256dh, auth, label, origin, created_at, last_ok_at, last_status, "
        "fail_count FROM push_subscriptions ORDER BY created_at"))


def is_subscribed(endpoint: str, *, db=None) -> bool:
    if not endpoint:
        return False
    return _db(db).fetchone("SELECT 1 AS x FROM push_subscriptions WHERE endpoint = ?",
                            (str(endpoint),)) is not None


def subject(origin: str, conv: Optional[dict] = None) -> str:
    """VAPID ``sub``: ``notify.push_subject`` in conventions, else the https
    origin the device subscribed from (Apple refuses anything but an
    ``https:``/``mailto:`` URL — an http origin gets no ``sub`` at all)."""
    try:
        from okuro.inference.gpu_governor import _conv

        configured = str(_conv("notify.push_subject", "", conv) or "").strip()
    except Exception:  # noqa: BLE001 — no conventions: fall back to the origin
        configured = ""
    if configured.startswith(("https://", "mailto:")):
        return configured
    o = str(origin or "").strip().rstrip("/")
    return o if o.startswith("https://") else ""


def _authorization(aud: str, sub: str, private_key: str, now: float) -> str:
    pub = webpush.public_key(private_key)
    key = (aud, sub, pub)
    hit = _jwt_cache.get(key)
    if hit and now - hit[0] < JWT_REUSE_S:
        return hit[1]
    value = f"vapid t={webpush.vapid_jwt(aud, private_key, sub=sub, now=now)}, k={pub}"
    _jwt_cache[key] = (now, value)
    return value


def _http_post(url: str, headers: dict, body: bytes) -> tuple[int, str]:
    """POST through okuro's outbound guard, pinned to the address it checked
    (no redirects, no proxy from the environment)."""
    from okuro.net.guard import default_client, pinned_request

    _, addresses = _safe_endpoint(url)
    pinned, host_header, extensions = pinned_request(url, addresses)
    with default_client(connect_seconds=10.0, read_seconds=15.0) as client:
        r = client.send(client.build_request("POST", pinned, content=body,
                                             headers={**headers, **host_header},
                                             extensions=extensions))
    reason = ""
    if r.status_code >= 300:
        try:
            reason = str((r.json() or {}).get("reason") or "")
        except ValueError:
            reason = r.text[:200]
    return r.status_code, reason


def send_all(payload: dict, *, urgency: str = "normal", ttl: int = TTL_S, db=None, store=None,
             post: Optional[Callable[[str, dict, bytes], tuple[int, str]]] = None,
             now: Optional[float] = None) -> dict:
    """One push of ``payload`` (the service worker's JSON) to every device.

    Returns ``{status, error?, devices: [{device, http, reason?, removed?}],
    sent_to}`` — status ``sent`` (at least one device took it) · ``failed`` ·
    ``skipped`` (no device has notifications on) · ``unavailable``."""
    ts = time.time() if now is None else now
    try:
        private_key = vapid_private_key(store=store)
    except Unavailable as exc:
        return {"status": "unavailable", "error": str(exc), "devices": [], "sent_to": 0}
    try:
        subs = devices(db=db)
    except Exception as exc:  # noqa: BLE001 — no table yet (not migrated): not a crash
        log.debug("push: device list unreadable: %s", exc)
        return {"status": "unavailable", "error": "the device list cannot be read here",
                "devices": [], "sent_to": 0}
    if not subs:
        return {"status": "skipped", "error": "no device has notifications turned on",
                "devices": [], "sent_to": 0}
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    topic = webpush.topic_for(payload.get("tag") or "") if payload.get("tag") else ""
    send = post or _http_post
    rows = []
    for s in subs:
        row = {"device": s.get("label") or "a device"}
        try:
            aud = webpush.audience(s["endpoint"])
            auth = _authorization(aud, subject(s.get("origin") or ""), private_key, ts)
            url, headers, data = webpush.build_request(
                s["endpoint"], s["p256dh"], s["auth"], body, authorization=auth, ttl=ttl,
                urgency=urgency, topic=topic)
            code, reason = send(url, headers, data)
        except Exception as exc:  # noqa: BLE001 — one device failing never stops the others
            log.warning("push: sending to %s failed: %s", row["device"], type(exc).__name__)
            code, reason = 0, type(exc).__name__
        row["http"] = int(code)
        if reason:
            row["reason"] = reason
        try:
            if code in GONE:
                row["removed"] = remove(s["endpoint"], db=db)
            elif 200 <= code < 300:
                _db(db).execute("UPDATE push_subscriptions SET last_ok_at = datetime('now'), "
                                "last_status = ?, fail_count = 0 WHERE endpoint = ?",
                                (code, s["endpoint"]))
            else:
                _db(db).execute("UPDATE push_subscriptions SET last_status = ?, "
                                "fail_count = fail_count + 1 WHERE endpoint = ?",
                                (code, s["endpoint"]))
        except Exception:  # noqa: BLE001 — bookkeeping never turns a sent push into an error
            log.exception("push: device bookkeeping failed")
        rows.append(row)
    ok = sum(1 for r in rows if 200 <= r["http"] < 300)
    out = {"status": "sent" if ok else "failed", "devices": rows, "sent_to": ok}
    if not ok:
        out["error"] = "no push service took it"
    return out


__all__ = ["GONE", "KEYRING_NAME", "TTL_S", "Unavailable", "available", "devices",
           "is_subscribed", "parse_subscription", "public_key", "remove", "save", "send_all",
           "subject", "vapid_private_key"]
