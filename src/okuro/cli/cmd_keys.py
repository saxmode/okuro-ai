# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro keys — secrets vault (keyring).
# index:
#   imports
#   def keys
#   def keys_init
#   def keys_unlock_code
#   def keys_keychain_consent
#   def keys_set
#   def keys_get
#   def keys_list
#   def keys_delete
#   def keys_bind / keys_unbind / keys_scope
#   def keys_log
# AGENT_HEADER_END -->
"""okuro keys — secrets vault (keyring)."""

import secrets

import click

from .output import console, ok, fail, data_table


@click.group()
def keys():
    """Manage secrets in the keyring."""


@keys.command("init")
@click.option("--generate", is_flag=True,
              help="Generate a random master password (unattended). "
                   "Stored in the OS keyring, or a machine-bound key is "
                   "derived headlessly — never written to disk in plaintext.")
@click.option("--force", is_flag=True, help="Re-initialize even if already set up.")
def keys_init(generate, force):
    """Initialize the keyring vault (mirrors the web onboarding wizard)."""
    from okuro.keyring import KeyringStorage

    store = KeyringStorage()
    if store.is_initialized and not force:
        ok("Keyring already initialized. Use --force to re-initialize.")
        return

    if generate:
        password = secrets.token_urlsafe(32)
    else:
        password = click.prompt(
            "Master password", hide_input=True, confirmation_prompt=True
        )

    store.initialize(password)
    ok("Keyring initialized.")


@keys.command("unlock-code")
def keys_unlock_code():
    """Print the code that unlocks the keyring in okuro's web UI.

    For vaults with no master password to type: on headless installs the key
    is derived from this machine, and on the recommended onboarding path
    okuro generated the password and never showed it. The code is derived
    from the vault key, so only a process that can read `~/.okuro/keyring/`
    can produce it — that is the proof the unlock route asks for. Anyone
    holding it can open a keyring session on this host; treat it as a secret.
    """
    from okuro.keyring import KeyringStorage
    from okuro.keyring.agent_guard import refuse_in_agent_session

    # The code opens a keyring session in the web UI — a secret by another name.
    refuse_in_agent_session("okuro keys unlock-code")
    store = KeyringStorage()
    if not store.is_initialized:
        fail("Keyring not initialized. Run `okuro keys init` first.")
        raise SystemExit(1)
    try:
        code = store.unlock_code()
    except ValueError as exc:
        fail(str(exc))
        raise SystemExit(1)
    click.echo(code)


@keys.command("keychain-consent")
def keys_keychain_consent():
    """macOS: grant okuro's Keychain reader its one-time access, now.

    Run from Terminal (update.sh does). macOS may show ONE dialog —
    "security wants to use your confidential information stored in okuro" —
    answer with your login password and Always Allow. Never prints a secret.
    Always exits 0: the services ask again on their own if this did not work.
    """
    from okuro.keyring import storage

    result = storage.macos_keychain_consent()
    messages = {
        storage.CONSENT_NOT_MACOS: "Not macOS — nothing to grant.",
        storage.CONSENT_NOT_NEEDED: "Keychain access not needed for this vault.",
        storage.CONSENT_GRANTED: "Keychain access granted — okuro will not ask again.",
        storage.CONSENT_MISSING: "The vault's Keychain entry is missing — run `okuro doctor`.",
        storage.CONSENT_NO_GUI: "No desktop session to show the dialog — okuro asks once on its next read.",
        storage.CONSENT_BUSY: "A Keychain dialog from okuro is already open — answer it with Always Allow.",
        storage.CONSENT_DENIED: "Keychain access not granted — okuro asks once more on its next read.",
    }
    (ok if result in (storage.CONSENT_GRANTED, storage.CONSENT_NOT_MACOS,
                      storage.CONSENT_NOT_NEEDED) else fail)(messages[result])


@keys.command("set")
@click.argument("name")
@click.option("--value", prompt=True, hide_input=True, confirmation_prompt=True, help="Secret value.")
def keys_set(name, value):
    """Store a secret."""
    from okuro.keyring import KeyringStorage

    store = KeyringStorage()
    store.add_key(name, value)
    ok(f"Stored: {name}")


@keys.command("get")
@click.argument("name")
def keys_get(name):
    """Retrieve a secret (prints to stdout) — human terminals only.

    Refused inside an agent session (Claude Code, Codex, Antigravity, okuro
    tasks): what an agent's shell prints reaches its transcript. Agents and
    scripts use `okuro secret run VAR=<name> -- <cmd>` instead.
    """
    from okuro.keyring import KeyringStorage
    from okuro.keyring.agent_guard import refuse_in_agent_session

    refuse_in_agent_session("okuro keys get")
    store = KeyringStorage()
    val = store.get_key(name)
    if val is None:
        fail(f"Not found: {name}")
        raise SystemExit(1)
    click.echo(val)


@keys.command("list")
def keys_list():
    """List stored secret names."""
    from okuro.keyring import KeyringStorage

    store = KeyringStorage()
    names = store.list_keys()
    if not names:
        console.print("[dim]No secrets stored[/dim]")
        return
    for name in sorted(names):
        console.print(f"  {name}")


@keys.command("delete")
@click.argument("name")
@click.confirmation_option(prompt="Delete this secret?")
def keys_delete(name):
    """Delete a secret."""
    from okuro.keyring import KeyringStorage

    store = KeyringStorage()
    store.delete_key(name)
    ok(f"Deleted: {name}")


# ── destination binding (okuro.keyring.scope) — OWNER commands ───────
# Agent sessions are refused these (okuro.keyring.agent_deny): a binding is
# the owner saying "this secret may go to that host".


@keys.command("bind")
@click.argument("name")
@click.argument("host")
def keys_bind(name, host):
    """Allow secret NAME to be sent to HOST (and its subdomains)."""
    from okuro.keyring import KeyringStorage
    from okuro.keyring import scope

    store = KeyringStorage()
    if store.get_key(name) is None:
        fail(f"No secret named {name!r}")
        raise SystemExit(1)
    hosts = scope.bind(name, host, store)
    ok(f"{name} may go to: {', '.join(hosts)}")


@keys.command("unbind")
@click.argument("name")
@click.argument("host", required=False)
def keys_unbind(name, host):
    """Remove HOST (or, without HOST, every host) from secret NAME."""
    from okuro.keyring import KeyringStorage
    from okuro.keyring import scope

    left = scope.unbind(name, host, KeyringStorage())
    ok(f"{name} may go to: {', '.join(left) or 'no bound host (vendor shape only)'}")


@keys.command("scope")
@click.argument("name", required=False)
def keys_scope(name):
    """Show where secrets may be sent (names and hosts, never values)."""
    from okuro.keyring import KeyringStorage
    from okuro.keyring import scope

    store = KeyringStorage()
    names = [name] if name else store.list_keys()
    for n in sorted(names):
        value = store.get_key(n) or ""
        bound = scope.bound_hosts(n, store)
        shaped = scope.shape_hosts(value)
        parts = []
        if bound:
            parts.append("bound: " + ", ".join(bound))
        if shaped:
            parts.append("by key type: " + ", ".join(shaped))
        console.print(f"  {n}: {' | '.join(parts) or 'only this machine (no host)'}")


@keys.command("log")
@click.argument("name", required=False)
@click.option("--hours", type=float, default=72.0, show_default=True, help="How far back.")
def keys_log(name, hours):
    """Who read which secret: process, parent, agent markers — never a value."""
    from okuro.keyring import access_log
    from okuro.keyring import storage as _st

    rows = access_log.read(_st._default_keyring_dir(), name=name, since_hours=hours)
    if not rows:
        console.print(f"  no reads logged in the last {hours:g} h"
                      + (f" for {name}" if name else ""))
        return
    for r in rows:
        agent = f"  agent:{','.join(r['agent'])}" if r.get("agent") else ""
        console.print(f"  {r['ts']}  {r['name']}  pid {r['pid']}  {r.get('cmd', '')}{agent}")
        console.print(f"      parent {r.get('ppid')}: {r.get('parent', '')}")
