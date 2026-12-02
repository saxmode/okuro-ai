# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The REQUEST OPTIONS of a Prompt Set (Lists) run — what a single Make
#          sends beside its words, Module and quality, kept ONCE on the run
#          (prompt_set_runs.options, migration 261) so every row of the run
#          carries it, "Try 3 first" and "Run the rest" alike. Keys: ``camera``
#          (camera v1), ``settings`` (the Module's own settings a single Make
#          sends beside its words: Draw's shape, a data Module's knobs — checked
#          against the Module row's declared user_params) and ``input`` (the
#          file EVERY row starts from — ``{port: store id}``, the picture or
#          sound a single Make sends as ``settings.image`` / ``settings.audio``;
#          owner 2026-11-17 "Lists need to work in edit mode"). The Look and
#          others are meant to join without another migration. A key this module
#          does not know is REFUSED by name (never kept, never dropped): an option
#          that does not reach the rows must not look as if it did. Nothing here
#          names a Module, a model or a list.
# index:
#   OPTION_KEYS      the keys a run takes
#   class RunOptions the request's block (pydantic, extra forbidden)
#   def frozen       options -> the dict a run keeps ({} when none is set; an unknown key is a ValueError)
#   def camera_of    a run's (or its options') camera, or None
#   def settings_of  a run's (or its options') Module settings, {} when none
#   def input_of     a run's (or its options') start file(s) ``{port: store id}``, {} when none
#   def row_settings what every row's Make job takes as its ``settings``: the Module
#                    settings and the start file(s) — the request a single Make sends
# AGENT_HEADER_END -->
"""Run options: the block a Lists run freezes beside its Prompt."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, ConfigDict

#: the options a run takes — one key per Make option that reaches every row
OPTION_KEYS = ("camera", "settings", "input")


class RunOptions(BaseModel):
    """The ``options`` of a propose request. ``camera`` = camera v1
    (inference/camera.validate), checked at propose against the Module and
    every model's route. ``settings`` = ``{name: value}``: the Module's own settings
    (Draw's ``shape``, a data Module's knobs), each a user_param the Module row
    declares — what a single Make puts in its ``settings``, count and files aside.
    ``input`` = ``{port: store id}``: the file every row starts from (``image`` — a
    Made result or a dropped file —, ``audio`` …), checked at propose like a single
    Make's file: the Module and EVERY model must take it (media/picture_in)."""

    model_config = ConfigDict(extra="forbid")

    camera: Optional[dict] = None
    settings: Optional[dict] = None
    input: Optional[dict] = None


def frozen(options) -> dict:
    """``options`` (a :class:`RunOptions`, a dict or None) as a run keeps it:
    only the keys that are SET — ``{}`` when none is, so a run without an
    option freezes, hashes and reads exactly as before."""
    if options is None:
        return {}
    if isinstance(options, RunOptions):
        options = options.model_dump(exclude_none=True)
    options = dict(options)
    unknown = sorted(set(options) - set(OPTION_KEYS))
    if unknown:
        raise ValueError(f"a list run does not carry {', '.join(repr(k) for k in unknown)} yet "
                         f"(it carries {', '.join(OPTION_KEYS)})")
    return {k: v for k, v in options.items() if v not in (None, {}, [])}


def settings_of(options) -> dict:
    """The Module settings of a run's options (or of a run row that carries them): ``{}`` when none."""
    if isinstance(options, dict) and "options" in options and "settings" not in options:
        options = options.get("options")
    got = (options or {}).get("settings") if isinstance(options, dict) else None
    return dict(got) if isinstance(got, dict) and got else {}


def camera_of(options) -> Optional[dict]:
    """The camera of a run's options (or of a run row that carries them), or None."""
    if isinstance(options, dict) and "options" in options and "camera" not in options:
        options = options.get("options")
    cam = (options or {}).get("camera") if isinstance(options, dict) else None
    return dict(cam) if isinstance(cam, dict) and cam else None


def input_of(options) -> dict:
    """The start file(s) of a run's options (or of a run row that carries them):
    ``{port: store id}``, ``{}`` when the run starts from none."""
    if isinstance(options, dict) and "options" in options and "input" not in options:
        options = options.get("options")
    got = (options or {}).get("input") if isinstance(options, dict) else None
    return dict(got) if isinstance(got, dict) and got else {}


def row_settings(options) -> dict:
    """What every row's Make job takes as its ``settings``: the run's Module settings
    and its start file(s) — exactly the request a single Make sends (its file under the
    port's name: ``image``, ``audio`` …). ``{}`` for a run that sets neither."""
    return {**settings_of(options), **input_of(options)}


__all__ = ["OPTION_KEYS", "RunOptions", "camera_of", "frozen", "input_of", "row_settings",
           "settings_of"]
