# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro terms — show, check and accept the terms of use; and
#   require_terms(), the first-run gate `okuro` and `okuro init` call.
# index: imports | def require_terms | def _ask | def terms | show | status | check | accept
# AGENT_HEADER_END -->
"""okuro terms — the terms of use from a terminal, and the first-run gate.

WHO CALLS WHAT.

* ``install.sh`` / ``scripts/update.sh`` ask BEFORE they change anything, in
  bash (``scripts/terms-gate.sh``), because the okuro they would ask with
  does not exist yet or predates the terms. They record the answer afterwards
  with ``okuro terms accept --yes --version V``.
* ``okuro`` (no subcommand — the desktop launcher's command too) and
  ``okuro init`` call :func:`require_terms` before they launch anything. That
  catches every path the installers do not: ``install.ps1``, a manual
  ``git pull``, a deleted record.

WHAT IS NOT GATED. Every other subcommand, the daemon, the MCP tools. The
owner's ruling is that agent power and convenience come first; the terms
assign responsibility, they do not restrict what an agent can do.
"""

from __future__ import annotations

import sys

import click

#: The non-interactive refusal. Exit code 2 so scripts can tell "refused for
#: lack of consent" from a declined prompt (1).
_EXIT_NO_TERMINAL = 2
_EXIT_DECLINED = 1


def _stdin_is_tty() -> bool:
    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def _ask(t) -> bool:
    """Print the text and collect the phrase. EOF / Ctrl-C count as no."""
    from okuro.legal.terms import ACCEPT_PHRASE, is_accept_answer

    click.echo("")
    click.echo(t.text)
    try:
        answer = click.prompt(
            f'Type "{ACCEPT_PHRASE}" to accept these terms. Anything else cancels',
            default="",
            show_default=False,
        )
    except (click.Abort, EOFError):
        return False
    return is_accept_answer(answer)


def require_terms(via: str, *, accept_flag: bool = False) -> None:
    """Return when the current terms are accepted; otherwise ask or exit.

    Order: already accepted → flag / ``OKURO_ACCEPT_TERMS`` → ask on a
    terminal → refuse. Never asks without a terminal: a launcher with no tty
    would otherwise wait forever on a prompt nobody can see.
    """
    from okuro.legal import terms as legal

    if legal.is_accepted():
        return
    t = legal.current()

    if accept_flag or legal.env_preaccepted():
        method = "flag" if accept_flag else "env"
        legal.record(via=via, method=method)
        click.echo(f"Terms of use version {t.version} accepted ({method}).", err=True)
        return

    if not _stdin_is_tty():
        click.echo(
            f"okuro did not start: the terms of use (version {t.version}, effective "
            f"{t.effective}) have not been accepted.\n"
            f"  Read them:   okuro terms show\n"
            f"  Accept them: okuro terms accept\n"
            f"  (or set {legal.ACCEPT_ENV}=1 for a scripted start)",
            err=True,
        )
        raise SystemExit(_EXIT_NO_TERMINAL)

    if not _ask(t):
        click.echo("okuro did not start: the terms of use were not accepted.", err=True)
        raise SystemExit(_EXIT_DECLINED)
    legal.record(via=via, method="interactive")
    click.echo(f"Terms of use version {t.version} accepted.", err=True)


def _describe(rec: dict | None) -> str:
    if not rec:
        return "not accepted"
    return (
        f"version {rec.get('version')} accepted {rec.get('accepted_at')} "
        f"by {rec.get('by')} via {rec.get('via')}"
    )


@click.group(name="terms", invoke_without_command=True)
@click.pass_context
def terms(ctx):
    """The terms of use — show, check and accept them."""
    if ctx.invoked_subcommand is None:
        ctx.invoke(show)


@terms.command()
def show():
    """Print the full terms of use and whether they are accepted."""
    from okuro.legal import terms as legal

    click.echo(legal.current().text)
    click.echo(f"Status: {_describe(legal.accepted())}")


@terms.command()
def status():
    """Current terms version and what was accepted, when, by whom."""
    from okuro.legal import terms as legal

    s = legal.status()
    click.echo(f"Terms of use: version {s['version']} (effective {s['effective']})")
    click.echo(f"Accepted:     {_describe(s['accepted'])}")
    if s["accepted"] and not s["current"]:
        click.echo("              (an older version — run `okuro terms accept`)")


@terms.command()
@click.option("--version", "version", default=None, help="Version to check (default: the current terms).")
def check(version):
    """Exit 0 when the terms are accepted, 1 when not. Prints nothing."""
    from okuro.legal import terms as legal

    raise SystemExit(0 if legal.is_accepted(version) else 1)


@terms.command()
@click.option("--yes", is_flag=True,
              help="Record without asking — for installers that already showed the text and got the answer.")
@click.option("--version", "version", default=None,
              help="The version that was shown; refused if this okuro ships a different one.")
@click.option("--via", default="okuro terms accept", show_default=True, help="Where the acceptance came from.")
@click.option("--method", type=click.Choice(["interactive", "flag", "env"]), default=None,
              help="How it was given (default: interactive, or flag with --yes).")
def accept(yes, version, via, method):
    """Read the terms of use and accept them."""
    from okuro.legal import terms as legal

    t = legal.current()
    if version is not None and version != t.version:
        click.echo(
            f"Terms version {version} was shown, but this okuro ships version {t.version}. "
            "Nothing was recorded.",
            err=True,
        )
        raise SystemExit(_EXIT_NO_TERMINAL)
    if not yes and not _ask(t):
        click.echo("Not accepted. Nothing was recorded.", err=True)
        raise SystemExit(_EXIT_DECLINED)
    rec = legal.record(via=via, method=method or ("flag" if yes else "interactive"), version=version)
    click.echo(f"Terms of use version {rec['version']} accepted {rec['accepted_at']}.")
