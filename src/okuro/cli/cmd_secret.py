# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro secret run — give a child process a secret BY NAME. The value
#   goes into the child's environment only; never into argv, never echoed, and
#   the child's stdout/stderr pass the redaction seam.
# index: imports | _ASSIGN | def secret | def parse_assignments | def _pump |
#   def run_with_secrets | def secret_run
# AGENT_HEADER_END -->
"""``okuro secret run VAR=<keyring-name> [...] -- <command>``.

The shell half of "secrets by name" (okuro.keyring.refs): an agent that needs a
credential for curl, psql or a script names it, and okuro resolves it in THIS
process and hands it to the child's environment. The agent's transcript holds
the command and the child's redacted output — never the value.

    okuro secret run GH_TOKEN=github/pat -- gh api /user
    okuro secret run T=github/pat --shell 'curl -sH "Authorization: Bearer $T" https://api.github.com/user'

Note the single quotes with ``--shell``: ``$T`` must reach the CHILD shell
unexpanded — the calling shell does not have it.

LIMITS, stated so nobody relies on more: the child CAN still send the value
somewhere (it is the point of giving it one) or write it to a file; only what
it prints here is redacted. A value split by a missing trailing newline is
still caught (the last partial line is redacted at EOF).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
from typing import IO, Iterable

import click

_ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.+)$")

#: Injected values at least this long are masked in the child's output even
#: when the vault-wide seam would skip them (short or "plain config").
_MASK_MIN = 4


@click.group()
def secret():
    """Use secrets by NAME — the value never reaches your terminal."""


def parse_assignments(items: Iterable[str]) -> tuple[dict[str, str], list[str]]:
    """Split ``VAR=name ... cmd args`` into ``({VAR: name}, [cmd, args])``.

    Leading ``VAR=name`` tokens are assignments; the first token that is not
    one starts the command.
    """
    env_names: dict[str, str] = {}
    items = list(items)
    i = 0
    while i < len(items):
        m = _ASSIGN.match(items[i])
        if not m:
            break
        env_names[m.group(1)] = m.group(2)
        i += 1
    return env_names, items[i:]


#: A run of at least this many characters that also occurs inside a secret
#: (raw or encoded) is masked. Catches a value printed in pieces, wrapped
#: across lines (``base64`` wraps at 76) or transformed — not only verbatim.
_FRAGMENT_MIN = 8


def encoded_forms(value: str) -> list[str]:
    """The value as a child could print it to get it past a literal match:
    reversed, hex, percent-encoded and base64 (standard + url-safe, at each
    of the three byte alignments a value can sit at inside a larger stream)."""
    import base64
    from urllib.parse import quote

    raw = value.encode("utf-8", errors="surrogateescape")
    forms = {value, value[::-1], raw.hex(), raw.hex().upper(), quote(value, safe="")}
    for enc in (base64.b64encode, base64.urlsafe_b64encode):
        for pad in range(3):
            text = enc(b"\0" * pad + raw).decode().rstrip("=")
            # drop the chars the padding bytes touch, and the last 3 (they
            # depend on whatever follows the value in the real stream)
            forms.add(text[(pad * 4 + 2) // 3: -3])
    return [f for f in forms if len(f) >= _FRAGMENT_MIN]


def _masker(values: dict[str, str]):
    """text -> text with every injected value AND every vault value masked —
    verbatim, encoded, or as a fragment of at least ``_FRAGMENT_MIN`` chars."""
    from okuro.keyring.redact import redact_text

    pairs = sorted(
        ((v, n) for n, v in values.items() if len(v) >= _MASK_MIN),
        key=lambda p: len(p[0]),
        reverse=True,
    )
    pattern = re.compile("|".join(re.escape(v) for v, _ in pairs)) if pairs else None
    names = dict(pairs)
    grams: dict[str, str] = {}  # every _FRAGMENT_MIN-gram of every form -> name
    for v, n in pairs:
        for form in encoded_forms(v):
            for i in range(len(form) - _FRAGMENT_MIN + 1):
                grams.setdefault(form[i:i + _FRAGMENT_MIN], n)

    def mask_fragments(text: str) -> str:
        if not grams or len(text) < _FRAGMENT_MIN:
            return text
        hit = [None] * len(text)
        for i in range(len(text) - _FRAGMENT_MIN + 1):
            n = grams.get(text[i:i + _FRAGMENT_MIN])
            if n is not None:
                for j in range(i, i + _FRAGMENT_MIN):
                    hit[j] = n
        if not any(hit):
            return text
        out, i = [], 0
        while i < len(text):
            if hit[i] is None:
                out.append(text[i]); i += 1
                continue
            n = hit[i]
            while i < len(text) and hit[i] is not None:
                i += 1
            out.append(f"[secret:{n}]")
        return "".join(out)

    def mask(text: str) -> str:
        if pattern is not None:
            text = pattern.sub(lambda m: f"[secret:{names[m.group(0)]}]", text)
        return redact_text(mask_fragments(text))

    return mask


def check_destinations(env_names: dict[str, str], resolved: dict[str, str],
                       command: list[str], storage=None) -> None:
    """Refuse (SecretRefError, NAME only) when the command line names a host
    one of its secrets does not belong to (okuro.keyring.scope). A command that
    names no host is not refused here — it is masked and that is all."""
    from okuro.keyring import refs, scope

    hosts = scope.hosts_in_command(command)
    if not hosts:
        return
    store = refs._storage(storage)
    for var, name in env_names.items():
        for host in sorted(hosts):
            scope.check(name, resolved[var], host, store)


def _pump(src: IO[bytes], dst: IO[bytes], mask) -> None:
    """Copy ``src`` to ``dst`` line by line, masked. A line is the unit, so a
    value is never split across two writes."""
    try:
        for raw in iter(src.readline, b""):
            text = raw.decode("utf-8", errors="surrogateescape")
            dst.write(mask(text).encode("utf-8", errors="surrogateescape"))
            dst.flush()
    finally:
        src.close()


def _forward_signals(proc: subprocess.Popen):
    """Pass SIGTERM / SIGINT / SIGHUP on to the child.

    An MCP client stops a stdio server by signalling the process IT started —
    this wrapper. Without forwarding, the wrapper died and the server lived on
    as an orphan. Only possible from the main thread; elsewhere a no-op.
    """
    import signal

    def handler(signum, _frame):
        try:
            proc.send_signal(signum)
        except (OSError, ValueError):  # ValueError: a signal Windows' Popen cannot send
            pass

    # Windows has no SIGHUP (no terminal hang-up); TERM and INT still forward.
    sigs = [signal.SIGTERM, signal.SIGINT] + ([signal.SIGHUP] if hasattr(signal, "SIGHUP") else [])
    previous = {}
    for sig in sigs:
        try:
            previous[sig] = signal.signal(sig, handler)
        except (ValueError, OSError):  # not the main thread
            break

    def restore() -> None:
        for sig, old in previous.items():
            try:
                signal.signal(sig, old)
            except (ValueError, OSError, TypeError):
                pass

    return restore


def run_with_secrets(
    env_names: dict[str, str],
    command: list[str],
    *,
    stdout: IO[bytes] | None = None,
    stderr: IO[bytes] | None = None,
    storage=None,
) -> int:
    """Run ``command`` with ``{VAR: value-of-name}`` added to its environment.

    Returns the child's exit status (128+N for a signal). Raises
    :class:`okuro.keyring.refs.SecretRefError` — carrying the NAME only — when
    a secret cannot be resolved; nothing is started then.
    """
    from okuro.keyring import refs

    resolved = {var: refs.resolve(name, storage) for var, name in env_names.items()}
    check_destinations(env_names, resolved, command, storage)
    by_name = {env_names[var]: value for var, value in resolved.items()}
    mask = _masker(by_name)
    out = stdout if stdout is not None else sys.stdout.buffer
    err = stderr if stderr is not None else sys.stderr.buffer

    child_env = {**os.environ, **resolved}
    proc = subprocess.Popen(
        command,
        env=child_env,
        stdin=None,  # inherited
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    threads = [
        threading.Thread(target=_pump, args=(proc.stdout, out, mask), daemon=True),
        threading.Thread(target=_pump, args=(proc.stderr, err, mask), daemon=True),
    ]
    for t in threads:
        t.start()
    restore = _forward_signals(proc)
    try:
        code = proc.wait()
    finally:
        restore()
    for t in threads:
        t.join()
    return 128 - code if code < 0 else code


@secret.command(
    "run",
    context_settings={"ignore_unknown_options": True, "allow_interspersed_args": False},
)
@click.option(
    "--shell",
    "shell_cmd",
    default=None,
    help="Run this string with /bin/sh -c (single-quote it so $VAR reaches the child).",
)
@click.argument("items", nargs=-1, type=click.UNPROCESSED)
def secret_run(shell_cmd, items):
    """Run a command with secrets in its environment, by NAME.

    \b
    okuro secret run VAR=<keyring-name> [VAR2=<name> ...] -- <command> [args]
    okuro secret run VAR=<keyring-name> --shell '<shell command using $VAR>'

    The value is resolved by okuro, placed in the child's environment only,
    and anything the child prints is redacted to [secret:<name>].
    """
    from okuro.keyring.refs import SecretRefError

    env_names, command = parse_assignments(items)
    # The documented `VAR=name -- <cmd>` form: with interspersed args off,
    # click keeps a `--` that follows a positional, so it arrived as the
    # command and `okuro secret run X=n -- true` exec'd "--" (exit 127,
    # measured 2026-10-14).
    if command[:1] == ["--"]:
        command = command[1:]
    # `VAR=name --shell '<cmd>'`: positional parsing stops at the first
    # argument, so an option after the assignments arrives as one.
    if shell_cmd is None and command[:1] == ["--shell"]:
        if len(command) != 2:
            raise click.UsageError("--shell takes exactly one quoted command string")
        shell_cmd, command = command[1], []
    if shell_cmd is not None:
        if command:
            raise click.UsageError("give either --shell '<cmd>' or a command after --, not both")
        command = ["/bin/sh", "-c", shell_cmd]
    if not env_names:
        raise click.UsageError("name at least one secret: VAR=<keyring-name>")
    if not command:
        raise click.UsageError("no command given (… -- <command>, or --shell '<cmd>')")
    try:
        code = run_with_secrets(env_names, command)
    except SecretRefError as exc:
        click.echo(f"okuro secret run: {exc}", err=True)
        sys.exit(2)
    except FileNotFoundError:
        click.echo(f"okuro secret run: command not found: {command[0]}", err=True)
        sys.exit(127)
    sys.exit(code)



# audit / migrate-configs / restore-config (secret hygiene rule 1).
from okuro.cli import cmd_secret_hygiene as _hygiene  # noqa: E402

_hygiene.attach(secret)
