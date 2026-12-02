# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The per-capability QUALIFIER REGISTRY — the generic seam that turns
#          "downloaded" into "proven usable here" for ANY modality, not just
#          LLMs. Before this, activation hardcoded ("llm","vlm"); image/video/tts
#          bundles could never carry a measured qualification (Phase 2 audit gap
#          1, the class root). Each capability registers ONE Qualifier — an
#          ``accepts(bundle)`` predicate plus a ``run(bundle, …)`` probe that
#          stamps ``bundle.qualification`` with the uniform fields
#          (activated/state/error/measured) plus its own capability block.
#          activation.py registers the llm/vlm qualifier (behaviour-identical to
#          the old code path); tts_qualify.py registers tts. Produce models
#          (pictures, clips, music, 3D) have NO qualifier: okuro ships no
#          family graph to test them with (Onboarding v2 P5) — their test is
#          the owner's Recipe test run.
# index:
#   class Qualifier                 (name / accepts / run)
#   register / qualifier_for / is_qualifiable / registered
#   served_capabilities             (the bundle kinds okuro serves itself)
#   _ensure_builtins                (lazy import of the built-in qualifiers)
#   invalidate_local_models         (shared cache-drop after a stamp)
# AGENT_HEADER_END -->
"""Per-capability model qualification registry.

A *qualifier* is how one modality proves a downloaded bundle actually serves on
this host. The registry decouples the activation entry points
(:func:`okuro.inference.activation.is_activatable` /
:func:`~okuro.inference.activation.activate_bundle`) from any single modality:
those functions ask the registry which qualifier ``accepts`` a bundle and
dispatch to its ``run``. The LLM/VLM qualifier reproduces the original GPU
placement → probe → serving-checks flow exactly; the tts qualifier proves a
voice model.

Contract every ``run`` obeys, so callers stay modality-agnostic:

* it stamps ``bundle.qualification`` via the injected ``write`` and returns that
  dict — the uniform keys ``activated`` (bool), ``state``
  (``activated``/``pending``/``failed``), ``error`` (str|None), plus a
  capability-specific block (``image``/``reasoning``/…);
* an EARLY refusal that stamps nothing (bundle unknown, an engine already
  running) returns ``{"ok": False, "error": …}`` instead;
* every collaborator (GPU broker, HTTP post, ComfyUI client, …) is injectable so
  the probe runs in a unit test with no GPU and no live service.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, Optional

log = logging.getLogger("okuro.inference.qualifiers")

_Accepts = Callable[[object], bool]
_Run = Callable[..., dict]


@dataclass(frozen=True)
class Qualifier:
    """One modality's qualification probe.

    ``name`` — a stable key (usually the capability), used to dedupe
    registrations. ``accepts(bundle)`` — True when this qualifier owns the
    bundle (capability + engine test). ``run(bundle, *, write, clock, …)`` — the
    probe; it stamps ``bundle.qualification`` and returns it (see the module
    docstring for the return contract). ``run`` must accept ``**_`` so the
    dispatcher can pass the union of every modality's collaborators and each
    qualifier ignores the ones it does not use.
    ``capabilities`` — the bundle capabilities this qualifier serves, said as
    data so a caller can name them without a bundle in hand (the onboarding
    prompt, its audit); ``accepts`` stays the authority for one bundle.
    """

    name: str
    accepts: _Accepts
    run: _Run
    capabilities: tuple[str, ...] = ()


_REGISTRY: list[Qualifier] = []
_BUILTINS_LOADED = False


def register(qualifier: Qualifier) -> None:
    """Add (or replace, by ``name``) a qualifier. Idempotent — re-registering a
    name overwrites, so a module's import-time ``register`` is safe to run twice.
    """
    global _REGISTRY
    _REGISTRY = [q for q in _REGISTRY if q.name != qualifier.name]
    _REGISTRY.append(qualifier)


def _ensure_builtins() -> None:
    """Import the modules that own the built-in qualifiers so they self-register.

    Lazy (not at module load) to avoid an import cycle: activation.py imports
    this module for dispatch, and its qualifier registration would otherwise run
    before activation.py finished importing. Called from every lookup.
    """
    global _BUILTINS_LOADED
    if _BUILTINS_LOADED:
        return
    _BUILTINS_LOADED = True
    # Importing each module runs its bottom-of-file register() call.
    try:
        import okuro.inference.activation  # noqa: F401  (registers llm/vlm)
    except Exception as exc:  # noqa: BLE001 — a broken modality must not hide the rest
        log.warning("llm qualifier not registered: %s", exc)
    try:
        import okuro.inference.tts_qualify  # noqa: F401  (registers tts)
    except Exception as exc:  # noqa: BLE001
        log.warning("tts qualifier not registered: %s", exc)


def qualifier_for(bundle) -> Optional[Qualifier]:
    """The registered qualifier that ``accepts`` ``bundle``, or None."""
    _ensure_builtins()
    for q in _REGISTRY:
        try:
            if q.accepts(bundle):
                return q
        except Exception:  # noqa: BLE001 — a bad predicate skips, never raises
            continue
    return None


def is_qualifiable(bundle) -> bool:
    """Does any registered qualifier own this bundle? (The generic replacement
    for the old hardcoded ``capability in ("llm","vlm")`` gate.)"""
    return qualifier_for(bundle) is not None


def registered() -> tuple[str, ...]:
    """Names of the currently-registered qualifiers (for diagnostics/tests)."""
    _ensure_builtins()
    return tuple(q.name for q in _REGISTRY)


def served_capabilities() -> tuple[str, ...]:
    """The bundle capabilities okuro serves ITSELF: a registered qualifier
    proves a bundle of that kind here, and activation makes it usable — no
    Recipe. Every other kind (a produce model) is used through a Recipe."""
    _ensure_builtins()
    return tuple(sorted({c for q in _REGISTRY for c in q.capabilities}))


def invalidate_local_models() -> None:
    """Drop the bridge's cached local-model list after a stamp (best-effort).

    Shared by every qualifier so the bridge/gateway re-read fresh qualification
    the moment a bundle is proven or fails.
    """
    try:
        from okuro.bridge.local_models import invalidate

        invalidate()
    except Exception:  # noqa: BLE001
        pass
