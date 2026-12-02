# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: MCP surface of okuro sources — add / list / update / status / scan.
#          Removal is `source_update(enabled=false)`: history stays, nothing is deleted.
# index: def get_tools | async def handle_tool (delegates to okuro.sources.service)
# AGENT_HEADER_END -->
"""Five tools: register what to follow, see what it produced, and see whether
it is healthy — the observability the external scanner never gave okuro."""

from __future__ import annotations

import json

from mcp.types import TextContent, Tool

_SRC = {"type": "string", "description": "Source id, url, or @handle."}


def _text(data) -> list[TextContent]:
    return [TextContent(type="text", text=data if isinstance(data, str)
                        else json.dumps(data, indent=2, default=str))]


def get_tools() -> list[Tool]:
    return [
        Tool(
            name="source_add",
            description=(
                "Follow a content creator / influencer, or queue a single link, for okuro to scan. "
                "Pass a profile url (tiktok, youtube, x, instagram) or '@handle' + platform → a "
                "creator polled on a cadence; any other url → a link scanned once. Each new post is "
                "transcribed into the searchable sources library and, when it names something worth "
                "acting on, becomes a todo. kind='collection' + secret_key (keyring entry with the "
                "session cookie JSON) follows a logged-in TikTok favourites/collection page."
            ),
            inputSchema={"type": "object", "properties": {
                "source": {"type": "string", "description": "URL or @handle."},
                "platform": {"type": "string", "description": "For a bare @handle: tiktok|youtube|x|instagram (default tiktok)."},
                "kind": {"type": "string", "enum": ["creator", "link", "collection"],
                         "description": "Override the detected kind (needed for 'collection')."},
                "label": {"type": "string"},
                "project": {"type": "string", "description": "okuro project for the todos."},
                "cadence_min": {"type": "integer", "description": "Minutes between polls (creator default 360; link 0 = once)."},
                "expected_min": {"type": "integer", "description": "Fewest entries a working poll returns; below it the poll is 'stale'. Default 0."},
                "secret_key": {"type": "string", "description": "Keyring entry name with the session cookie — never the value."},
            }, "required": ["source"]},
        ),
        Tool(
            name="source_list",
            description="List followed sources with health (new|ok|stale|dead), last poll and last error.",
            inputSchema={"type": "object", "properties": {
                "enabled": {"type": "boolean"}, "platform": {"type": "string"}}},
        ),
        Tool(
            name="source_update",
            description="Change a source: enabled (false = stop following, history kept), label, project, cadence_min, expected_min, secret_key.",
            inputSchema={"type": "object", "properties": {
                "source": _SRC, "enabled": {"type": "boolean"}, "label": {"type": "string"},
                "project": {"type": "string"}, "cadence_min": {"type": "integer"},
                "expected_min": {"type": "integer"}, "secret_key": {"type": "string"}},
                "required": ["source"]},
        ),
        Tool(
            name="source_status",
            description=(
                "Observe the sources pipeline: per-stage backlog (new/transcribed/done/skipped/failed), "
                "recent poll runs with outcome, and the most recently processed items with where they "
                "were routed. Pass source to narrow to one."
            ),
            inputSchema={"type": "object", "properties": {"source": _SRC,
                                                          "limit": {"type": "integer"}}},
        ),
        Tool(
            name="source_scan_now",
            description="Poll one source immediately (outside its cadence) and report what was found. Items are processed by the next sources-ingest tick.",
            inputSchema={"type": "object", "properties": {"source": _SRC}, "required": ["source"]},
        ),
        Tool(
            name="source_briefing",
            description=(
                "The daily email briefing built from sources. action=status → settings, recipients "
                "count, recent sends. action=configure → set any of: enabled, title, sender_name, "
                "kit (an okuro design system id, e.g. okuro-ds|standard|<your kit>), ground (light|dark), "
                "send_at (HH:MM), timezone, limit, min_items, min_score, mail_user, mail_host, "
                "password_key (the NAME of the keyring entry holding the mail password — never the "
                "password itself), apprise_url. "
                "action=add_recipient → email, name, enabled. action=preview → subject + HTML of "
                "what would be sent now (nothing sent). action=send_test → send ONLY to test_to "
                "(list of emails); never consumes the queue. Every email is tagged 'Made with okuro'."
            ),
            inputSchema={"type": "object", "properties": {
                "action": {"type": "string", "enum": ["status", "configure", "add_recipient", "preview", "send_test"]},
                "settings": {"type": "object", "description": "For configure: key → value."},
                "email": {"type": "string"}, "name": {"type": "string"}, "enabled": {"type": "boolean"},
                "test_to": {"type": "array", "items": {"type": "string"}},
            }, "required": ["action"]},
        ),
    ]


async def handle_tool(name: str, arguments: dict) -> list[TextContent]:
    from okuro.sources import service
    from okuro.sources.store import get_store

    a = arguments or {}
    try:
        if name == "source_add":
            return _text(service.add(a["source"], platform=a.get("platform"), kind=a.get("kind"),
                                     label=a.get("label"), project=a.get("project"),
                                     cadence_min=a.get("cadence_min"),
                                     expected_min=a.get("expected_min") or 0,
                                     secret_key=a.get("secret_key")))
        if name == "source_list":
            return _text(get_store().list(enabled=a.get("enabled"), platform=a.get("platform")))
        if name == "source_update":
            return _text(service.update(a.get("source"), **{
                k: a.get(k) for k in ("enabled", "label", "project", "cadence_min",
                                      "expected_min", "secret_key")}))
        if name == "source_status":
            return _text(service.status(a.get("source"), int(a.get("limit") or 15)))
        if name == "source_scan_now":
            return _text(service.scan_now(a.get("source")))
        if name == "source_briefing":
            return _text(_briefing(a))
    except (ValueError, KeyError) as exc:
        return _text({"error": str(exc)})
    return _text({"error": f"unknown tool {name}"})


def _briefing(a: dict) -> dict:
    from okuro.sources import briefing

    store = briefing.BriefingStore()
    action = a.get("action")
    if action == "configure":
        if "kit" in (a.get("settings") or {}) or "ground" in (a.get("settings") or {}):
            cur = store.settings()
            from okuro.sources.email_theme import email_theme

            email_theme(a["settings"].get("kit", cur["kit"]), a["settings"].get("ground", cur["ground"]))
        return {"settings": store.configure(**(a.get("settings") or {}))}
    if action == "add_recipient":
        row = store.add_recipient(a["email"], a.get("name"), a.get("enabled", True))
        return {"recipient": row["email"], "enabled": bool(row["enabled"])}
    if action == "preview":
        s = store.settings()
        items = briefing.select_items(store, limit=int(s["limit"]), min_score=int(s["min_score"]), preview=True)
        subject, html = briefing.render(items, s, test=True)
        return {"subject": subject, "items": len(items), "html": html}
    if action == "send_test":
        to = a.get("test_to") or []
        if not to:
            raise ValueError("send_test needs test_to — at least one address")
        return briefing.send(test_to=to, store=store)
    s = store.settings()
    return {"settings": s, "recipients": len(store.recipients()),
            "recipients_enabled": len(store.recipients(enabled_only=True)), "recent_sends": store.sends(5)}
