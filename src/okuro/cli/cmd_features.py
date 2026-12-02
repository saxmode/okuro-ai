# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro features — read the feature switches from a terminal, and
#   flip one (a feature with a warning asks for confirmation first).
# index: imports | def features | def _list | def _state_cell | def _withholds |
#   def enable | def disable | def _interactive | def _who
# AGENT_HEADER_END -->
"""okuro features — which switchable surfaces are on for this install.

The switch is deliberately invisible: a withheld tool is absent from the MCP
list, a withheld command is absent from ``okuro --help``, a withheld route
answers with an explanation instead of a page, and a withheld daemon job is
simply a timer that never fires. That is right for the user who should not see
the feature and wrong for the one being supported over a chat window, who
needs "which are on" answerable in one command without reading YAML. This is
that command.

The job case is why the ``withholds`` column exists. The other three surfaces
announce themselves by being asked for and not answering; a job that is not
running produces no symptom at all until someone notices a table has stopped
filling up, which can take weeks.

``enable`` / ``disable`` write the switch (``okuro.features.set_feature``).
A feature that carries a WARNING — the Antigravity route and Google's terms —
prints it and turns on only after the person answers yes at an interactive
terminal: there is no flag that skips the question, so an agent's shell (no
TTY) cannot opt the owner in. ``disable`` never asks.
"""

from __future__ import annotations

import sys

import click

from .output import console, data_table, fail, heading, info, ok


@click.group(name="features", invoke_without_command=True)
@click.pass_context
def features(ctx):
    """List every declared feature, whether it is on, and where that came from."""
    if ctx.invoked_subcommand is None:
        _list()


def _list() -> None:
    from okuro.features import FEATURES, _config_features, _switch, feature_enabled

    heading("Feature switches")
    if not FEATURES:
        # The common answer, and it has to be a SENTENCE rather than an empty
        # table: someone runs this because a page is missing, and "no rows"
        # does not tell them the switch is not the reason.
        info("(no features declared — everything is on)")
        return

    # The SOURCE column is the reason this reads the config block directly
    # rather than only calling feature_enabled(): "off" and "explicitly turned
    # off" look identical from the outside, and the difference is exactly what
    # someone debugging a missing page needs to know.
    configured = _config_features()

    rows = []
    for name in sorted(FEATURES):
        spec = FEATURES[name]
        raw = configured.get(name)
        source = "config" if _switch(raw) is not None else "default"
        on = feature_enabled(name)
        rows.append([
            name,
            _state_cell(on, raw, spec),
            source,
            _withholds(spec) if not on else "—",
            spec.summary,
        ])

    console.print(
        data_table(["feature", "state", "source", "withholds", "summary"], rows)
    )
    console.print()
    info("Turn one on:  okuro features enable <name>   (off: okuro features disable <name>)")
    info("A feature that is not listed above is not gated — it is simply on.")


def _state_cell(on: bool, raw, spec) -> str:
    """``on`` / ``off``, plus when a warning feature was confirmed — or why a
    hand-edited ``true`` did not turn it on."""
    if on:
        at = raw.get("at") if isinstance(raw, dict) else None
        return f"on (since {at})" if at else "on"
    if spec.warning and (raw is True or (isinstance(raw, dict) and raw.get("enabled") is True)):
        return "off (needs confirming: okuro features enable)"
    return "off"


def _withholds(spec) -> str:
    """One cell naming the surfaces this feature is currently holding back.

    Counts, not names: the list can run to a dozen tool names and this column
    exists to answer "is the switch why that is missing", which a count
    answers. ``mcp_health`` names the withheld tools, ``/api/schedules`` names
    the withheld jobs, and ``okuro --help`` is the list of surviving commands.

    A job is spelled out differently from the other three on purpose. A
    withheld tool or page is something a person went looking for and did not
    find; a withheld job is work that is NOT happening on a schedule, and that
    is the half nobody thinks to check.
    """
    parts = []
    for count, noun in (
        (len(spec.daemon_tasks), "job"),
        (len(spec.tools), "tool"),
        (len(spec.commands), "command"),
        (len(spec.routes), "page"),
    ):
        if count:
            parts.append(f"{count} {noun}{'s' if count != 1 else ''}")
    return " · ".join(parts) or "nothing"


def _interactive() -> bool:
    """A person at a terminal. Its own function so a test can stand one in."""
    return sys.stdin.isatty()


def _who() -> str:
    return "owner (okuro features enable, terminal)"


@features.command("enable")
@click.argument("name")
def enable(name: str):
    """Turn feature NAME on. A feature with a warning shows it and asks first."""
    from okuro.features import FEATURES, set_feature

    spec = FEATURES.get(name)
    if spec is None:
        fail(f"unknown feature {name!r}. Known: {', '.join(sorted(FEATURES))}")
        sys.exit(2)
    if spec.warning:
        console.print()
        console.print(f"[bold]Turning on {name}[/bold]")
        console.print()
        console.print(spec.warning, markup=False, highlight=False)
        console.print()
        if not _interactive():
            fail("This needs your yes at an interactive terminal — run it yourself, "
                  "not from a script or an agent.")
            sys.exit(1)
        if not click.confirm("Turn it on?", default=False):
            info(f"{name} stays off.")
            return
        record = set_feature(name, True, confirmed=True, by=_who())
    else:
        record = set_feature(name, True, by="okuro features enable")
    ok(f"{name} is on (recorded {record['at']}).")


@features.command("disable")
@click.argument("name")
def disable(name: str):
    """Turn feature NAME off. Never asks."""
    from okuro.features import FEATURES, set_feature

    if name not in FEATURES:
        fail(f"unknown feature {name!r}. Known: {', '.join(sorted(FEATURES))}")
        sys.exit(2)
    record = set_feature(name, False, by="okuro features disable")
    ok(f"{name} is off (recorded {record['at']}).")
