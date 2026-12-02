# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: `okuro sources` — status, run a poll/ingest tick by hand, import
#          history from another scanner (JSONL).
# index: group sources | status | poll | ingest | import
# AGENT_HEADER_END -->
"""okuro sources CLI."""

from __future__ import annotations

import json

import click


@click.group()
def sources():
    """Followed creators, links and collections."""


@sources.command("status")
def status_cmd():
    """Health, backlog and recent runs."""
    from okuro.sources import service

    click.echo(json.dumps(service.status(limit=10), indent=2, default=str))


@sources.command("poll")
def poll_cmd():
    """Run one sources-poll tick now."""
    from okuro.sources.poll import poll_once

    click.echo(json.dumps(poll_once(), indent=2, default=str))


@sources.command("ingest")
@click.option("--max", "max_items", default=6, show_default=True)
def ingest_cmd(max_items: int):
    """Run one sources-ingest tick now."""
    from okuro.sources.ingest import ingest_once

    click.echo(json.dumps(ingest_once(max_items), indent=2, default=str))


@sources.command("import")
@click.argument("path", type=click.Path(exists=True, dir_okay=False))
@click.option("--project", default=None, help="okuro project for sources/items that name none.")
@click.option("--sync-library/--no-sync-library", default=True, show_default=True)
def import_cmd(path: str, project: str | None, sync_library: bool):
    """Import sources + processed items from a JSONL file (idempotent)."""
    from okuro.sources.importer import import_jsonl

    out = import_jsonl(path, default_project=project)
    if sync_library and out["transcripts"]:
        from okuro.sources.ingest import _sync_library

        _sync_library()
    click.echo(json.dumps(out, indent=2, default=str))


@sources.group("briefing")
def briefing_grp():
    """The daily email briefing."""


@briefing_grp.command("status")
def briefing_status():
    from okuro.sources.mcp_tools import _briefing

    click.echo(json.dumps(_briefing({"action": "status"}), indent=2, default=str))


@briefing_grp.command("set")
@click.argument("pairs", nargs=-1, required=True)
def briefing_set(pairs):
    """Set settings: okuro sources briefing set kit=okuro-ds ground=dark send_at=07:00"""
    from okuro.sources.mcp_tools import _briefing

    settings = dict(p.split("=", 1) for p in pairs)
    click.echo(json.dumps(_briefing({"action": "configure", "settings": settings}), indent=2))


@briefing_grp.command("recipients-import")
@click.argument("path", type=click.Path(exists=True, dir_okay=False))
def briefing_recipients_import(path):
    """JSONL of {email, name, enabled} — one per line."""
    from okuro.sources.briefing import BriefingStore

    store, n = BriefingStore(), 0
    for line in open(path, encoding="utf-8").read().split("\n"):
        if line.strip():
            r = json.loads(line)
            store.add_recipient(r["email"], r.get("name"), bool(r.get("enabled", True)))
            n += 1
    click.echo(json.dumps({"imported": n, "enabled": len(store.recipients(enabled_only=True))}))


@briefing_grp.command("test")
@click.argument("emails", nargs=-1, required=True)
def briefing_test(emails):
    """Send a test briefing ONLY to the given addresses (queue untouched)."""
    from okuro.sources.briefing import send

    click.echo(json.dumps(send(test_to=list(emails)), indent=2))


@briefing_grp.command("preview")
@click.argument("out", type=click.Path(dir_okay=False))
def briefing_preview(out):
    """Write the HTML that would be sent now to OUT (nothing is sent)."""
    from okuro.sources.mcp_tools import _briefing

    r = _briefing({"action": "preview"})
    open(out, "w", encoding="utf-8").write(r["html"])
    click.echo(json.dumps({"subject": r["subject"], "items": r["items"], "written": out}))
