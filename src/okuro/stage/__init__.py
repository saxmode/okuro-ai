# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The shared stage for motion decks — one runtime (a clicker-paced timeline
#   with progress-driven, reversible transitions, presenter and script views), a
#   build that inlines everything into one offline HTML file, design kits, and the
#   render check that gates a deck. Used by prism (information decks for a reader)
#   and by attention (videos and single pages).
# index: build | load_kit | check | passed
# AGENT_HEADER_END -->
"""okuro.stage — the shared motion-deck stage.

Quality comes from scenes authored for each deck on this small runtime, not from a
component library: the runtime is a few hundred lines, the scenes are written per
deck by the agent that reasoned about the reader. See ``build`` for the folder
contract and ``check`` for the gates.
"""

from okuro.stage.builder import StageError, build, load_kit, scene_ids

__all__ = ["StageError", "build", "load_kit", "scene_ids", "check", "passed"]


def check(*args, **kwargs):
    from okuro.stage.checker import check as _check
    return _check(*args, **kwargs)


def passed(summary: dict) -> bool:
    from okuro.stage.checker import passed as _passed
    return _passed(summary)
