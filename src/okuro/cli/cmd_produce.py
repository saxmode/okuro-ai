# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro produce — owner verbs over okuro-produce as a whole. `reset`
#          (D10): dry run by default — every Recipe version, data Module,
#          engine record, ledger entry and ComfyUI link of the produce
#          abilities, each with who else uses it (fresh); `--apply --token`
#          resets exactly the list that token names. Links and records only.
# index: def produce (group) | produce_reset
# AGENT_HEADER_END -->
"""okuro produce — owner verbs over the producer's data."""

import json
import sys

import click

from .output import fail, ok


@click.group()
def produce():
    """okuro-produce: owner actions over Recipes, Modules and engines."""


@produce.command("reset")
@click.option("--apply", "do_apply", is_flag=True,
              help="Reset the list a dry run printed (needs --token).")
@click.option("--token", default=None, help="The token the dry run printed.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def produce_reset(do_apply, token, as_json):
    """Forget the produce abilities' data so models are onboarded again (D10).

    Without --apply this is a DRY RUN: it lists every item it would reset —
    Recipe versions (any status), data Modules, engine records and orphan
    engine folders, removed-engine and can-get-better entries, okuro's
    ComfyUI links — and, for each, who else uses it, from a fresh walk of the
    declared consumer roots and the ComfyUI workflows/configs outside okuro.
    Anything another tool uses is KEPT. Write / See / decide engines and the
    TTS / STT built-ins are never listed.

    --apply --token <t> resets exactly the list that dry run printed; a list
    that changed since is refused. Model weight files are never deleted;
    Made items, test runs and onboarding requests stay. One audit record is
    written under the engine store's .reset-audit/.
    """
    from okuro.ai_models import produce_reset as PR

    if do_apply and not token:
        fail("--apply needs --token <the token the dry run printed>")
        sys.exit(2)
    if not do_apply:
        plan = PR.build_plan()
        if as_json:
            click.echo(json.dumps(plan, indent=2, default=str))
            return
        click.echo(PR.render_text(plan))
        return
    try:
        res = PR.apply(token, surface="cli")
    except PR.ResetRefused as exc:
        fail(str(exc))
        sys.exit(1)
    if as_json:
        click.echo(json.dumps(res, indent=2, default=str))
        return
    if res.get("already_applied"):
        ok(f"token {token} was already applied — nothing changed (audit {res['audit']})")
        return
    ok(f"reset {len(res['results'])} item(s); audit {res['audit']}")
