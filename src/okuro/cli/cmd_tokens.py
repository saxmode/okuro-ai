# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro tokens — issue, list and revoke scoped per-tool tokens
#          (gpu.lease / comfyui / inference); print the reverse-proxy
#          forward_auth snippet. okuro's master API token is never handed out.
# index: def tokens | def issue | def list_ | def revoke | def caddy
# AGENT_HEADER_END -->
"""okuro tokens — scoped per-tool tokens."""

import json

import click

from .output import console, data_table


@click.group()
def tokens():
    """Scoped, revocable tokens for other tools (never okuro's master token)."""


@tokens.command("issue")
@click.option("--tool", required=True, help="Name of the tool that will hold the token.")
@click.option("--scope", "scopes", multiple=True, required=True,
              type=click.Choice(["gpu.lease", "comfyui", "inference"]))
@click.option("--note", default="")
@click.option("--keyring", "to_keyring", is_flag=True,
              help="Also store it in okuro's keyring as okuro/tokens/<tool>.")
def issue(tool, scopes, note, to_keyring):
    """Issue a token. The value is shown ONCE."""
    from okuro.keys.scoped_tokens import TokenStore, store_in_keyring

    tid, tok = TokenStore().issue(tool, list(scopes), note=note)
    console.print(f"id {tid} · tool {tool} · scopes {', '.join(scopes)}")
    if to_keyring:
        console.print(f"stored in keyring as {store_in_keyring(tool, tok)}")
    else:
        console.print(tok, markup=False)


@tokens.command("list")
@click.option("--all", "show_all", is_flag=True, help="Include revoked tokens.")
@click.option("--json", "as_json", is_flag=True)
def list_(show_all, as_json):
    """List tokens (never their values)."""
    from okuro.keys.scoped_tokens import TokenStore

    rows = TokenStore().list(include_revoked=show_all)
    if as_json:
        click.echo(json.dumps(rows, indent=2))
        return
    console.print(data_table(["ID", "TOOL", "SCOPES", "PREFIX", "REVOKED"],
                             [[r["id"], r["tool"], ",".join(r["scopes"]), r["prefix"] + "…",
                               "yes" if r["revoked"] else ""] for r in rows]))


@tokens.command("revoke")
@click.argument("token_id", required=False)
@click.option("--tool", default="", help="Revoke every live token of this tool.")
def revoke(token_id, tool):
    """Revoke a token by id, or all of a tool's tokens."""
    from okuro.keys.scoped_tokens import TokenStore

    n = TokenStore().revoke(token_id or "", tool=tool)
    console.print(f"revoked {n}")


@tokens.command("caddy")
@click.option("--verify-at", default=None, help="host:port of okuro's verify endpoint (default the GPU service).")
@click.option("--route", "routes", multiple=True, required=True,
              help="matcher=scope=upstream, e.g. comfyui=comfyui=127.0.0.1:13003")
def caddy(verify_at, routes):
    """Print forward_auth blocks for Caddy (okuro never edits Caddy)."""
    from okuro.inference.gpu_service import api_port
    from okuro.keys.scoped_tokens import caddy_snippet

    matchers = {}
    for r in routes:
        m, s, up = r.split("=", 2)
        matchers[m] = (s, up)
    console.print(caddy_snippet(matchers, verify_at or f"127.0.0.1:{api_port()}"), markup=False)
