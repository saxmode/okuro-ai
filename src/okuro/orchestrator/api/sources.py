# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: REST surface of okuro sources for the /know/sources page — list,
#          add, update, status, scan-now. Thin: every operation is
#          okuro.sources.service, the same code the MCP tools call.
# index: models | list | add | update | status | scan | detect | briefing (status, settings, kits,
#        recipients add/patch/delete, preview, test)
# AGENT_HEADER_END -->
"""REST surface for okuro sources."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

router = APIRouter(prefix="/api/sources", tags=["sources"])


class SourceAdd(BaseModel):
    source: str
    platform: Optional[str] = None
    kind: Optional[str] = None
    label: Optional[str] = None
    project: Optional[str] = None
    cadence_min: Optional[int] = None
    expected_min: int = 0
    secret_key: Optional[str] = None


class SourcePatch(BaseModel):
    enabled: Optional[bool] = None
    label: Optional[str] = None
    project: Optional[str] = None
    cadence_min: Optional[int] = None
    expected_min: Optional[int] = None
    secret_key: Optional[str] = None


class Detect(BaseModel):
    source: str
    platform: Optional[str] = None


def _call(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("")
def list_sources(enabled: Optional[bool] = None):
    from okuro.features import feature_enabled
    from okuro.sources.store import get_store

    return {"feature_enabled": feature_enabled("sources"),
            "sources": get_store().list(enabled=enabled)}


@router.post("/detect")
def detect(body: Detect):
    """What a pasted url / @handle resolves to — pure parsing, no network."""
    from okuro.sources import platforms

    return _call(platforms.classify, body.source, body.platform)


@router.post("")
def add_source(body: SourceAdd):
    from okuro.sources import service

    return _call(service.add, body.source, platform=body.platform, kind=body.kind, label=body.label,
                 project=body.project, cadence_min=body.cadence_min,
                 expected_min=body.expected_min, secret_key=body.secret_key)


@router.patch("/{source_id}")
def update_source(source_id: str, body: SourcePatch):
    from okuro.sources import service

    return _call(service.update, source_id, **body.model_dump())


@router.get("/status")
def status(source: Optional[str] = None, limit: int = 15):
    from okuro.sources import service

    return _call(service.status, source, limit)


@router.post("/{source_id}/scan")
def scan(source_id: str):
    from okuro.sources import service

    return _call(service.scan_now, source_id)


# ---- briefing (the daily email) ---------------------------------------------

class BriefingSettings(BaseModel):
    settings: dict


class Recipient(BaseModel):
    email: str
    name: Optional[str] = None
    enabled: bool = True


class RecipientPatch(BaseModel):
    name: Optional[str] = None
    enabled: Optional[bool] = None


class TestSend(BaseModel):
    to: list[str]


def _bstore():
    from okuro.sources.briefing import BriefingStore

    return BriefingStore()


#: settings the UI may change — the transport fields (mail_user, mail_host,
#: password_key, apprise_url) stay CLI/MCP-only: they wire credentials.
_UI_SETTINGS = ("enabled", "title", "sender_name", "kit", "ground", "send_at", "timezone",
                "catch_up_hours", "limit", "min_items", "min_score")


@router.get("/briefing")
def briefing_status():
    b = _bstore()
    s = b.settings()
    return {"settings": {k: s[k] for k in _UI_SETTINGS},
            "transport_ready": bool(s.get("mail_user") and s.get("password_key")),
            "recipients": b.recipients(), "sends": b.sends(10)}


@router.get("/briefing/kits")
def briefing_kits():
    """The design systems an email can be styled in."""
    from okuro.design_engine import store

    return [{"id": k["id"], "origin": k.get("origin")} for k in store.list_kits()]


@router.patch("/briefing/settings")
def briefing_settings(body: BriefingSettings):
    bad = set(body.settings) - set(_UI_SETTINGS)
    if bad:
        raise HTTPException(status_code=400, detail=f"not settable here: {sorted(bad)}")
    b = _bstore()
    cur = b.settings()
    if "kit" in body.settings or "ground" in body.settings:
        from okuro.sources.email_theme import email_theme

        _call(email_theme, body.settings.get("kit", cur["kit"]), body.settings.get("ground", cur["ground"]))
    _call(b.configure, **{k: str(v) for k, v in body.settings.items()})
    return briefing_status()


@router.post("/briefing/recipients")
def briefing_add_recipient(body: Recipient):
    _call(_bstore().add_recipient, body.email, body.name, body.enabled)
    return briefing_status()


@router.patch("/briefing/recipients/{email}")
def briefing_patch_recipient(email: str, body: RecipientPatch):
    b = _bstore()
    row = b.db().fetchone("SELECT * FROM briefing_recipients WHERE email=?", (email,))
    if not row:
        raise HTTPException(status_code=404, detail="no such recipient")
    b.add_recipient(email, body.name if body.name is not None else row["name"],
                    bool(row["enabled"]) if body.enabled is None else body.enabled)
    return briefing_status()


@router.delete("/briefing/recipients/{email}")
def briefing_delete_recipient(email: str):
    if not _bstore().remove_recipient(email):
        raise HTTPException(status_code=404, detail="no such recipient")
    return briefing_status()


@router.get("/briefing/preview")
def briefing_preview(kit: Optional[str] = None, ground: Optional[str] = None):
    """The email as it would render now — optionally in another kit/ground,
    without saving, so the picker can show a live preview. Nothing is sent."""
    from fastapi.responses import HTMLResponse
    from okuro.sources import briefing

    b = _bstore()
    s = {**b.settings(), **({"kit": kit} if kit else {}), **({"ground": ground} if ground else {})}
    items = briefing.select_items(b, limit=int(s["limit"]), min_score=int(s["min_score"]), preview=True)
    subject, html = _call(briefing.render, items, s, test=True)
    from urllib.parse import quote

    # URL-encoded: headers are latin-1, the subject is not (em dash, middot)
    return HTMLResponse(html, headers={"X-Briefing-Subject": quote(subject),
                                       "Cache-Control": "no-store"})


@router.post("/briefing/test")
def briefing_test(body: TestSend):
    from okuro.sources import briefing

    if not body.to:
        raise HTTPException(status_code=400, detail="give at least one address")
    return _call(briefing.send, test_to=body.to)
