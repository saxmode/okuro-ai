# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The Antigravity (agy) route is OFF unless the install opted in after
#   reading Google's terms — the clause, the warning, and the one gate every agy
#   spawn asks.
# index: FEATURE / TERMS_URL / CLAUSE / WARNING / OFF_STATE / OFF_DETAIL /
#   ENABLE_HINT / PROVIDER | def enabled | def off_message | def _agy_line |
#   def is_agy | def is_probe | def refusal | class AntigravityOff | def check
# AGENT_HEADER_END -->
"""Antigravity is off by default — Google's terms.

okuro reaches Google's models by running Google's own ``agy`` binary headless,
under the user's own Google login. Google's Antigravity terms (read
2026-11-30, :data:`TERMS_URL`) forbid "using the Service in connection with
products not provided by us" and name suspension or termination of the
Antigravity and Gemini CLI accounts as the consequence. okuro is such a
product. Owner decision 2026-11-30: the route ships OFF in 3.3.0 and an
install turns it on only after a warning that quotes the clause.

THE SWITCH is the ``antigravity`` entry of :data:`okuro.features.FEATURES` —
okuro's existing "ships off, an install opts in" mechanism, read fresh from
``~/.okuro/config.yaml`` on every call. Because the feature carries a
``warning``, a bare ``features: {antigravity: true}`` is NOT enough: the
config must also hold the confirmation record that ``okuro features enable``
or the Bridge page writes (who, when, which warning). See
:func:`okuro.features.set_feature`.

THE GATE has three layers, so that no single forgotten call site can run agy:

1. DETECTION — ``cli_probe.detect("antigravity")`` reports an installed agy as
   auth state ``off`` (:data:`OFF_DETAIL`) without running ``agy models``. Its
   ``ready`` is False, so every router that asks "is this provider usable"
   (bridge routing, runtime fallback, reroute, media, the chat picker) passes
   it over exactly as if agy were absent.
2. EXPLICIT REQUESTS — a caller that names agy (``provider="antigravity"``,
   ``cli.default: antigravity``, a streaming session) is refused with
   :func:`off_message` at its own entry point.
3. THE SPAWN — :func:`check` / :func:`refusal` sit in front of every place
   okuro starts the binary, plus ``product_guard.guard_argv``, the argv seam
   every agent spawn crosses. ``agy --version`` and ``agy --help`` stay
   allowed: they make no network connection (measured 2026-07-17, strace).

Off deletes nothing: agy's own login, okuro's ``~/.gemini`` files and every
transcript stay where they are; only okuro's own calls stop.
"""

from __future__ import annotations

import os
import shlex
from typing import Optional, Sequence, Union

#: The ``okuro.features`` entry that is the switch.
FEATURE = "antigravity"

#: The binary basename the gate recognises.
BINARY = "agy"

TERMS_URL = "https://antigravity.google/terms/"

#: Google's clause, verbatim as fetched on 2026-11-30 (the ellipsis is theirs
#: to skip, not a quote of ours: the middle sentence lists other examples).
CLAUSE = (
    "You must not abuse, harm, interfere with, or disrupt the Service. This "
    "includes, but is not limited to, using the Service in connection with "
    "products not provided by us. … Such actions may be grounds for "
    "suspension or termination of your Antigravity and/or Gemini CLI accounts."
)

#: What a person reads before the switch turns on — CLI, web and UI alike.
WARNING = (
    "okuro runs Google's Antigravity CLI (agy) headless, under your own Google "
    "login, to answer okuro's requests. Google's Antigravity terms "
    f"({TERMS_URL}, read 2026-11-30) say:\n\n"
    f"  \"{CLAUSE}\"\n\n"
    "okuro is a product not provided by Google. If you turn this on, Google "
    "may suspend or terminate your Antigravity and Gemini CLI accounts. "
    "You can turn it off again at any time."
)

#: The ``cli_probe`` auth state of an installed agy while the switch is off.
OFF_STATE = "off"

#: How every surface reports an installed agy while the switch is off — never
#: "missing", never an error.
OFF_DETAIL = "installed, off — Google's terms"

#: How to turn it on, named wherever the route is refused.
ENABLE_HINT = ("run `okuro features enable antigravity` in a terminal, or "
               "Bridge → Providers → antigravity → Turn on")

#: The bridge provider id of the route (``bridge/config.py``), refused by id
#: as well as by binary — a provider pointed at a wrapper script is still agy.
PROVIDER = "antigravity"

#: The only agy argv tails that run while the switch is off — neither opens a
#: network connection.
_PROBE_TAILS: tuple[tuple[str, ...], ...] = (("--version",), ("--help",))


def enabled() -> bool:
    """Is the agy route switched on for this install? Read fresh per call.

    An unreadable config, a missing confirmation record or anything else the
    features module cannot read as an explicit, confirmed ``on`` is OFF.
    """
    try:
        from okuro.features import feature_enabled

        return feature_enabled(FEATURE)
    except Exception:  # noqa: BLE001 — a gate that cannot read its switch is closed
        return False


def off_message() -> str:
    """The one sentence a refused agy call answers with."""
    return f"Antigravity is {OFF_DETAIL} ({TERMS_URL}). Turn it on: {ENABLE_HINT}."


Argv = Union[str, Sequence[str]]


def _words(argv: Argv) -> list[str]:
    if isinstance(argv, str):
        try:
            return shlex.split(argv)
        except ValueError:
            return argv.split()
    return [os.fsdecode(a) if isinstance(a, bytes) else str(a) for a in argv]


def _agy_line(argv: Argv) -> Optional[list[str]]:
    """The words of the agy command ``argv`` runs — itself, or the line of an
    ``sh -c '<line>'`` wrapper — or None when it runs no agy."""
    words = _words(argv)
    lines = [words]
    if len(words) >= 3 and words[1] == "-c":
        lines.append(_words(words[2]))
    for line in lines:
        if line and os.path.basename(line[0]) == BINARY:
            return line
    return None


def is_agy(argv: Argv) -> bool:
    """Does ``argv`` (a list, or one shell command line) start the agy binary?"""
    return _agy_line(argv) is not None


def is_probe(argv: Argv) -> bool:
    """``agy --version`` / ``agy --help`` — the two calls the gate never stops."""
    line = _agy_line(argv)
    return line is not None and tuple(line[1:]) in _PROBE_TAILS


def refusal(argv: Argv, *, provider: Optional[str] = None) -> Optional[str]:
    """:func:`off_message` when ``argv`` would run agy beyond a version/help
    probe while the switch is off, else None. ``provider`` is the bridge
    provider id the command was built for: :data:`PROVIDER` counts as agy
    whatever binary it names. Never reads the config for a command that is not
    agy."""
    line = _agy_line(argv)
    if line is None and provider != PROVIDER:
        return None
    if line is not None and tuple(line[1:]) in _PROBE_TAILS:
        return None
    if enabled():
        return None
    return off_message()


class AntigravityOff(RuntimeError):
    """An agy call was refused because the switch is off (Google's terms)."""

    def __init__(self, message: Optional[str] = None) -> None:
        super().__init__(message or off_message())


def check(argv: Argv, *, provider: Optional[str] = None) -> None:
    """Raise :class:`AntigravityOff` when :func:`refusal` refuses ``argv``."""
    why = refusal(argv, provider=provider)
    if why:
        raise AntigravityOff(why)


__all__ = [
    "AntigravityOff", "BINARY", "CLAUSE", "ENABLE_HINT", "FEATURE", "OFF_DETAIL",
    "OFF_STATE", "PROVIDER", "TERMS_URL", "WARNING", "check", "enabled", "is_agy", "is_probe",
    "off_message", "refusal",
]
