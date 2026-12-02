# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro notify — send one system message through okuro.notify from a
#          script (subprocess, no Python import): build a Notice from options
#          or JSON, validate it (plain headline, audience, severity), render
#          it, deliver. An OWNER notice for ntfy/desktop/push becomes one okuro
#          item (okuro.notify.owner) pushed as okuro's own, humanized push.
# index: def notify | def _notice_from | def _url
# AGENT_HEADER_END -->
"""okuro notify — the shell door into okuro.notify.

Examples::

    okuro notify --topic northwind --headline "12 new orders are ready" \\
        --action "Nothing to do." --severity info
    echo '{"headline": "…", "action": "…", "severity": "warning"}' | okuro notify --json - --topic meridian
    okuro notify --channel push --headline "Backup did not run" --action "Open okuro to start it." \
        --link /system/settings?view=backups
    okuro notify --check-token

Exit: 0 sent (or suppressed as a repeat) · 1 a channel failed · 2 the notice
is not valid (the message says why — e.g. a unit name in the headline).
"""

from __future__ import annotations

import json
import os
import sys

import click

DEFAULT_SERVER = "http://127.0.0.1:12586"


def _url(server: str, topic: str) -> str:
    server = (server or os.environ.get("OKURO_NTFY_URL") or DEFAULT_SERVER).rstrip("/")
    return f"{server}/{topic}" if topic else ""


def _notice_from(raw: dict):
    from okuro.notify.notice import Notice

    return Notice.from_dict(raw)


@click.command("notify")
@click.option("--headline", default=None, help="The answer in one line, plain words.")
@click.option("--action", default=None, help='What to do — default "Nothing to do."')
@click.option("--option", "options", multiple=True, help="A choice for the owner (repeatable).")
@click.option("--recommended", type=int, default=None, help="Index of the recommended --option.")
@click.option("--details", default=None, help="Folded detail text ('-' reads stdin).")
@click.option("--severity", type=click.Choice(["info", "normal", "warning", "urgent"]), default=None)
@click.option("--audience", type=click.Choice(["owner", "agent"]), default=None)
@click.option("--source", default=None, help="Who sends it, e.g. nachtwache.")
@click.option("--dedupe-key", default=None, help="Repeats of this key are suppressed.")
@click.option("--link", default=None,
              help="Where a tap on the phone notification opens okuro (a path, e.g. /system/health).")
@click.option("--why", default=None,
              help="Why it matters to the owner, plain words — the phone sentence uses it.")
@click.option("--json", "json_in", default=None, help="Read the notice as JSON from a file or '-'.")
@click.option("--topic", default="", help="ntfy topic (adds the ntfy channel).")
@click.option("--server", default="", help=f"ntfy server (default $OKURO_NTFY_URL or {DEFAULT_SERVER}).")
@click.option("--channel", "channels", multiple=True,
              type=click.Choice(["ntfy", "desktop", "push", "bootstrap", "cli"]),
              help="Channels (default: ntfy when --topic is set, else cli).")
@click.option("--dry-run", is_flag=True, help="Render only: print what each channel would show.")
@click.option("--no-dedupe", is_flag=True, help="Send even if the same message went out recently.")
@click.option("--test", "is_test", is_flag=True,
              help="A test post: goes to the test topic (never an owner topic, never the desktop).")
@click.option("--flush-held", is_flag=True,
              help="Send the ONE morning push for what waited during quiet hours, and the "
                   "held digest (if it is day).")
@click.option("--print-quiet-hours", is_flag=True,
              help="Print the quiet-hours window (the GPU night rule) as HH:MM-HH:MM TZ.")
@click.option("--check-token", is_flag=True,
              help="Only check that the keyring's ntfy-publisher-token is readable here.")
def notify(headline, action, options, recommended, details, severity, audience, source,
           dedupe_key, link, why, json_in, topic, server, channels, dry_run, no_dedupe, is_test,
           flush_held, print_quiet_hours, check_token):
    """Send one system message through okuro.notify. Owner notices become one
    okuro item and reach the phone only as okuro's own push."""
    if print_quiet_hours:
        from okuro.notify.deliver import quiet_window

        w = quiet_window()
        click.echo("off" if not w else
                   f"{w[0][0]:02d}:{w[0][1]:02d}-{w[1][0]:02d}:{w[1][1]:02d} {w[2] or 'local'}")
        return
    if flush_held:
        from okuro.notify.owner import flush

        rows = flush()
        click.echo(json.dumps(rows) if rows else "nothing held (or still quiet hours)")
        return
    if check_token:
        from okuro.net.ntfy import KEYRING_NAME, publisher_token

        ok = bool(publisher_token())
        click.echo(f"{KEYRING_NAME}: {'readable' if ok else 'NOT readable — posts would be anonymous'}")
        sys.exit(0 if ok else 1)

    raw: dict = {}
    if json_in:
        text = sys.stdin.read() if json_in == "-" else open(json_in, encoding="utf-8").read()
        try:
            raw = json.loads(text)
        except ValueError as exc:
            raise click.UsageError(f"--json is not valid JSON: {exc}")
        if not isinstance(raw, dict):
            raise click.UsageError("--json must be one JSON object")
    if details == "-":
        details = sys.stdin.read()
    for key, val in (("headline", headline), ("action", action), ("details", details),
                     ("severity", severity), ("audience", audience), ("source", source),
                     ("dedupe_key", dedupe_key), ("recommended", recommended), ("link", link),
                     ("why", why)):
        if val is not None:
            raw[key] = val
    if options:
        raw["options"] = list(options)
    if is_test:
        raw["test"] = True
    raw.setdefault("source", "script")
    try:
        n = _notice_from(raw)
    except (TypeError, ValueError) as exc:
        click.echo(f"okuro notify: {exc}", err=True)
        sys.exit(2)

    from okuro.notify import render

    url = _url(server, topic)
    chans = list(channels) or (["ntfy"] if url else ["cli"])
    if dry_run:
        out = {"ntfy": render.ntfy(n), "desktop": render.desktop(n), "push": render.push(n),
               "cli": render.cli(n)}
        click.echo(json.dumps(out, indent=2, ensure_ascii=False))
        return

    from okuro.notify.deliver import PUSH_CHANNELS, send

    if n.audience == "owner" and not n.test and any(c in PUSH_CHANNELS for c in chans):
        # Only okuro talks to the owner (ruling 2026-11-12): a script's owner
        # notice becomes ONE okuro item, pushed (humanized) when it needs him.
        from okuro.notify.owner import notify_owner

        rows = notify_owner(n)["rows"]
        rest = [c for c in chans if c not in PUSH_CHANNELS]
        if rest:
            rows += send(n, rest, dedupe=not no_dedupe)
    else:
        rows = send(n, chans, ntfy_url=url, dedupe=not no_dedupe)
    failed = False
    for r in rows:
        if r.get("text"):
            click.echo(r["text"])
        if r["channel"] == "queue":
            click.echo(f"okuro inbox: {r.get('event') or r['status']}"
                       + (f" — {r['error']}" if r.get("error") else ""), err=True)
            failed = failed or r["status"] == "failed"
            continue
        if r["status"] == "held":
            click.echo(f"{r['channel']}: held for the morning digest (quiet hours)", err=True)
        elif r["status"] in ("failed", "refused", "skipped", "unavailable"):
            failed = True
            click.echo(f"{r['channel']}: {r['status']} — {r.get('error') or r.get('http')}", err=True)
        elif r["status"] == "suppressed":
            click.echo(f"{r['channel']}: not sent again ({r.get('error')})", err=True)
        elif r["channel"] == "push" and r["status"] == "sent":
            k = int(r.get("sent_to") or 0)
            click.echo(f"push: sent to {k} device{'s' if k != 1 else ''}", err=True)
    sys.exit(1 if failed else 0)
