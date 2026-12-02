# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: /api/push — what the "Notifications on this device" switch talks
#   to: the public key and this device's state (status), turning a device on
#   (subscribe) and off (unsubscribe), and one test notification to every
#   device (test, through okuro.notify.deliver like every other notice).
# index: router | def status_endpoint | def subscribe_endpoint |
#   def unsubscribe_endpoint | def test_endpoint | def _origin | TEST_NOTICE
# AGENT_HEADER_END -->
"""okuro's own notifications — the settings page's routes.

Every route sits behind the API bearer like the rest of /api/*. The private
VAPID key never leaves the server; the page gets the public half only.
"""

from __future__ import annotations

import logging
from typing import Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from pydantic import BaseModel

from okuro.notify.errors import plain_error

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/push", tags=["notify"])

#: Tests set this to fake transports; None = the real ones (deliver.send's own
#: test-run guard then refuses push under pytest).
TRANSPORTS = None

#: Where the test notification's tap lands: the page that sent it.
SETTINGS_LINK = "/system/settings?view=notifications"


def _origin(request: Request) -> str:
    """The okuro address this page runs on — the browser's Origin header, else
    the proxy's forwarded scheme + Host. Never a configured host name."""
    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    u = urlsplit(origin)
    if u.scheme in ("http", "https") and u.hostname:
        return f"{u.scheme}://{u.netloc}"
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http").split(",")[0]
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    return f"{proto.strip()}://{host.split(',')[0].strip()}" if host else ""


def _devices() -> int:
    from okuro.notify import push

    return len(push.devices())


@router.get("/status")
def status_endpoint(endpoint: str = "") -> dict:
    """``{available, reason, public_key, subscribed, devices}`` — subscribed is
    about the device whose subscription ``endpoint`` the page passes."""
    from okuro.notify import push

    ok, reason = push.available()
    try:
        return {"available": ok, "reason": reason,
                "public_key": push.public_key() if ok else "",
                "subscribed": push.is_subscribed(endpoint), "devices": _devices()}
    except Exception as exc:  # noqa: BLE001
        logger.exception("push status failed")
        raise plain_error(500, "Couldn't read the notification settings.", exc) from exc


class SubscribeBody(BaseModel):
    subscription: dict
    label: str = ""


@router.post("/subscribe")
def subscribe_endpoint(body: SubscribeBody, request: Request) -> dict:
    """Remember this device. 400 when the subscription is not one a push
    service handed out."""
    from okuro.notify import push

    try:
        push.save(body.subscription, label=body.label, origin=_origin(request))
    except ValueError as exc:
        raise plain_error(400, "This device's notification address is not valid.", exc,
                          with_reason=True) from exc
    return {"subscribed": True, "devices": _devices()}


class UnsubscribeBody(BaseModel):
    endpoint: str


@router.post("/unsubscribe")
def unsubscribe_endpoint(body: UnsubscribeBody) -> dict:
    """Forget this device (no error when okuro did not know it)."""
    from okuro.notify import push

    push.remove(body.endpoint)
    return {"subscribed": False, "devices": _devices()}


def test_notice():
    from okuro.notify.notice import Notice

    return Notice(headline="Test from okuro: notifications are on",
                  action="Nothing to do. Tap to open okuro.", severity="normal",
                  source="okuro-push", dedupe_key="push:test", link=SETTINGS_LINK)


def _sentence(row: dict) -> str:
    st = row.get("status")
    if st == "sent":
        k = int(row.get("sent_to") or 0)
        return f"Sent to {k} device{'s' if k != 1 else ''}."
    if st == "skipped":
        return "No device has notifications turned on yet."
    if st == "unavailable":
        return f"Notifications can't be sent right now: {row.get('error') or 'unknown reason'}."
    if st == "refused":
        return "This test was not sent to your devices."
    return "The push service did not take it. Try again in a minute."


@router.post("/test")
def test_endpoint() -> dict:
    """One test notification to every device, through okuro.notify.deliver.
    The owner pressed the button, so it is never held for the morning and
    never suppressed as a repeat."""
    from okuro.notify.deliver import send

    rows = send(test_notice(), ["push"], transports=TRANSPORTS, quiet=False, dedupe=False)
    row: Optional[dict] = next((r for r in rows if r.get("channel") == "push"), None) or {}
    return {"status": row.get("status", "failed"), "message": _sentence(row),
            "sent_to": int(row.get("sent_to") or 0), "devices": _devices()}
