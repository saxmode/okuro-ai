# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Make's LOCAL PROMPT ASSISTANT (owner 2026-11-08): the activated text
#          model registered to write Make's prompts, and the switch on Make
#          that turns it on. An isolation always writes locally: the chosen
#          helper when registered, otherwise its declared default writer.
#          Registered on Abilities › Write;
#          the switch on Make stays inactive until a model is registered.
# index: LOCAL · MIN_CONTEXT · class Refused · def candidates · def options ·
#        def state · def register · def set_on · def planned · def route ·
#        def for_make · def isolation_writer · def written_locally
# AGENT_HEADER_END -->
"""The local prompt assistant: which local model writes Make's prompts.

**Registered once, switched on Make.** Any activated text model this computer
has proved it can run may be registered (:func:`register`); nothing else is
offered: not a vision or decision model, not a model still on trial, not one
okuro hides, not one served too small for a translator's instruction
(:data:`MIN_CONTEXT`). Both values live in the Abilities settings file beside
the bundles, so every process that writes a prompt reads the same answer — a
list run is its own process.

**Make's own steps ask** (:func:`for_make`). The translator is shared with
test batches, dry runs and acceptance checks, and those keep the bridge's route
(owner rule 2026-11-01: onboarding runs with cloud agents): a step takes the
local model only inside :func:`for_make`, which Make's prompt step, its kind
guess, term research and AI lists open. An isolation always uses a local
writer: the registered helper, or its declared default when none is registered.
Its word checks and local-only routing still apply to that chosen model.

**Named, so it cannot fall back.** The route is ``("local", model id)``. The
bridge neither routes nor falls back for a named provider, so a switched-on
assistant that cannot answer FAILS the run — the words never go to the cloud
behind the person's back. Registered but since removed: still named, still a
loud failure, and :func:`state` reports it as ``missing``.

**Read when the prompt is written.** A job waiting in line follows the switch
as it stands at that moment: the person's latest word.
"""

from __future__ import annotations

import contextlib
from contextvars import ContextVar
from pathlib import Path
from typing import Iterator, Optional

#: the bridge's provider id of okuro's own gateway
LOCAL = "local"
#: a translator's instruction is 7.7k-16k tokens (MEASURED 2026-11-03 on the
#: live Recipes): a model served smaller stops at its limit before a prompt
MIN_CONTEXT = 16384
_KEY = "prompt_assistant"
_ACTIVE: ContextVar[Optional[tuple[str, str]]] = ContextVar("okuro_prompt_assistant", default=None)


class Refused(ValueError):
    """This model cannot be registered, or the switch cannot move."""


def _settings_file(root: Optional[Path]) -> Path:
    from okuro.ai_models.space import _SETTINGS, _root

    return _root(root) / _SETTINGS


def _read(root: Optional[Path] = None) -> dict:
    from okuro.ai_models.space import _load_json

    got = _load_json(_settings_file(root)).get(_KEY)
    got = got if isinstance(got, dict) else {}
    model = got.get("model") if isinstance(got.get("model"), str) and got.get("model") else None
    return {"model": model, "on": got.get("on") is True and model is not None}


def _write(model: Optional[str], on: bool, root: Optional[Path] = None) -> None:
    from okuro.ai_models.space import _load_json, _now, _save_json

    path = _settings_file(root)
    data = _load_json(path)                     # the file's other settings stay
    data[_KEY] = {"model": model, "on": bool(on and model), "changed_at": _now()}
    _save_json(path, data)


def candidates(root: Optional[Path] = None) -> list[dict]:
    """The models that can be registered, lightest first: activated text
    models served with room for a translator's instruction, never a hidden
    one. ``{id, name, vram_gb, serving_ctx, tok_s}``."""
    from okuro.ai_models.bundle import bundles_root, scan_bundles
    from okuro.ai_models.hidden import hidden_engine_ids
    from okuro.bridge.local_models import activated_models

    rows = [m for m in activated_models(root)
            if m.get("capability") == "llm" and not m.get("trial")
            and int(m.get("serving_ctx") or 0) >= MIN_CONTEXT]
    ids = {m["id"] for m in rows}
    base = Path(root) if root is not None else bundles_root()
    hidden = hidden_engine_ids([b for b in scan_bundles(base) if b.id in ids],
                               [{"id": m["id"], "name": m.get("display_name")} for m in rows])
    return sorted(({"id": m["id"], "name": m.get("display_name") or m["id"],
                    "vram_gb": m.get("vram_gb"), "serving_ctx": m.get("serving_ctx"),
                    "tok_s": m.get("tok_s")}
                   for m in rows if m["id"] not in hidden),
                  key=lambda r: (r["vram_gb"] is None, r["vram_gb"] or 0, r["id"]))


def _now_of(root: Optional[Path]) -> tuple[dict, list[dict], Optional[dict]]:
    got = _read(root)
    rows = candidates(root)
    return got, rows, next((r for r in rows if r["id"] == got["model"]), None)


def options(root: Optional[Path] = None) -> dict:
    """What Abilities › Write shows: every model that can be registered and
    the one that is. ``missing`` = registered, but it cannot write any more."""
    from okuro.extensions.isolation import current

    got, rows, row = _now_of(root)
    iso = current()
    return {"model": row["id"] if row else None, "on": bool(iso) or got["on"],
            "missing": got["model"] if got["model"] and row is None else None,
            "candidates": rows, "min_context": MIN_CONTEXT,
            **({"isolated": iso.name} if iso is not None else {})}


def state(root: Optional[Path] = None) -> dict:
    """What Make's switch shows. Inside an isolation it is always on and not
    the person's to move: the isolation always uses its effective local writer."""
    from okuro.extensions.isolation import current

    iso = current()
    got, _rows, row = _now_of(root)
    return {"isolated": iso.name if iso is not None else None, "on": bool(iso) or got["on"],
            "model": {"id": row["id"], "name": row["name"]} if row else None,
            "missing": got["model"] if got["model"] and row is None else None}


def register(model: Optional[str], root: Optional[Path] = None) -> dict:
    """Make ``model`` the local prompt assistant; ``None`` = none (the switch
    goes off with it). A new model keeps the switch as it was."""
    if not model:
        _write(None, False, root)
        return options(root)
    if model not in {r["id"] for r in candidates(root)}:
        raise Refused(f"{model} cannot be the local prompt assistant: it has to be a text model "
                      f"that passed its test here, served with at least {MIN_CONTEXT} of context")
    _write(model, _read(root)["on"], root)
    return options(root)


def set_on(on: bool, root: Optional[Path] = None) -> dict:
    """Move Make's switch. Off always works (even with the model gone); on
    needs a registered model that can still write."""
    from okuro.extensions.isolation import current

    iso = current()
    if iso is not None:
        raise Refused(f"{iso.name} always writes its prompts with its own local model")
    got, _rows, row = _now_of(root)
    if on and row is None:
        raise Refused("Register a text model as the local prompt assistant first")
    _write(got["model"], on, root)
    return state(root)


def isolation_writer(iso, root: Optional[Path] = None) -> tuple[str, str]:
    """The selected local helper, or this isolation's declared default.

    Isolation requires a local writer even when Make's normal switch is off.
    An unavailable registered model stays named: never silently substitute
    the old default. The bridge's isolation checks still guard the call.
    """
    model = _read(root)["model"]
    return (LOCAL, model) if model else tuple(iso.writer)


def planned(root: Optional[Path] = None) -> Optional[tuple[str, str]]:
    """The route Make's language-model steps name right now; None = the
    bridge's usual route (off or nothing registered). Inside an isolation,
    always its effective local writer, also used for preview identity."""
    from okuro.extensions.isolation import current

    iso = current()
    if iso is not None:
        return isolation_writer(iso, root)
    got = _read(root)
    return (LOCAL, got["model"]) if got["on"] else None


def route() -> Optional[tuple[str, str]]:
    """The local route the running step must name, or None."""
    return _ACTIVE.get()


@contextlib.contextmanager
def for_make() -> Iterator[None]:
    """Inside it, a language-model step of Make names the local assistant when
    the switch is on."""
    token = _ACTIVE.set(planned())
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def written_locally(step: Optional[dict]) -> bool:
    """Did the local prompt assistant write this prompt step's words? Its own
    mark (module_runner.prompt_of): a local model the routing config chose is
    not this switch."""
    return bool((step or {}).get("assistant"))


__all__ = ["LOCAL", "MIN_CONTEXT", "Refused", "candidates", "for_make", "options", "planned",
           "register", "route", "set_on", "state", "written_locally", "isolation_writer"]
