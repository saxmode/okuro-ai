# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: okuro extensions — optional code installed BESIDE okuro (its own
#          Python distribution in okuro's environment), never part of this
#          repo. An extension registers under the entry-point group
#          :data:`GROUP` a callable ``register(api)``; okuro calls it once per
#          process with THIS module as ``api``. What an extension may add is
#          the short list below — nothing else of okuro is its API:
#            add_router            HTTP routes (mounted by the API app)
#            add_request_scope     for a PRODUCE request: run it in an isolated
#                                  scope (okuro.extensions.isolation) or not
#            add_discovery_categories  more discovery buckets (+ their Module)
#            add_hidden_engines    engine ids no ungated view may show
#            add_ui                header switches, a banner, Made card actions
#            add_never_ship        words okuro's public release may never carry
#                                  while it is installed (the release gate,
#                                  okuro.extensions.never_ship — it reads them
#                                  through its own recorder, not this registry)
#            add_source_hosts      more hosts a model source's token may go to
#                                  (its own mirror), beside the source's own
#            add_key_names         more keyring names for a keys-catalog entry,
#                                  tried before the catalog's (the operator's
#                                  own names for the same token)
#          and two things it may ask: ``secret_value(name)`` (a keyring secret
#          BY NAME, server-side only) and ``isolation`` (the isolated scope
#          module: Isolation, entered, move_in, store).
#          Loading never breaks okuro: a failing extension is logged and
#          skipped. ``$OKURO_EXTENSIONS=off`` loads none (the test suite sets it).
# index:
#   GROUP / ENV / def load / def reset / def loaded
#   add_* (the API) / routers / request_scopes / isolations / discovery_categories /
#   category_ability / hidden_engines / ui_sources / source_hosts / key_names
# AGENT_HEADER_END -->
"""okuro extensions: optional code beside okuro, registered by entry point."""

from __future__ import annotations

import logging
import os
import sys
import threading
from typing import Any, Callable, Iterable, Optional

log = logging.getLogger(__name__)

#: The entry-point group an extension registers under.
GROUP = "okuro.extensions"
#: ``off`` = load no extension (the test suite sets it).
ENV = "OKURO_EXTENSIONS"

_lock = threading.RLock()
_once: dict[str, Any] = {"done": False}
_routers: list = []
_request_scopes: list[Callable] = []
_categories: list[dict] = []
_hidden_engines: list[Callable[[], Iterable[str]]] = []
_ui: list[Callable] = []
_isolations: list[Callable[[], Any]] = []
_never_ship: list[str] = []
_source_hosts: dict[str, list[str]] = {}
_key_names: dict[str, list[str]] = {}
_loaded: list[str] = []
_failed: list[tuple[str, str]] = []


def _entry_points():
    from importlib.metadata import entry_points

    return list(entry_points(group=GROUP))


#: Test seam: () -> the entry points to load.
ENTRY_POINTS: Optional[Callable[[], list]] = None


def load() -> list[str]:
    """Load every installed extension once per process; return their names.
    A failing one is logged and skipped — okuro runs without it."""
    with _lock:
        if _once["done"]:
            return list(_loaded)
        _once["done"] = True
        if str(os.environ.get(ENV, "")).strip().lower() in ("off", "0", "no", "false"):
            return []
        try:
            eps = (ENTRY_POINTS or _entry_points)()
        except Exception as exc:  # noqa: BLE001
            log.warning("extensions: entry points unreadable (%s)", type(exc).__name__)
            return []
        api = sys.modules[__name__]
        for ep in eps:
            name = getattr(ep, "name", str(ep))
            try:
                ep.load()(api)
                _loaded.append(name)
                log.info("extensions: %s loaded", name)
            except Exception as exc:  # noqa: BLE001 — an extension never breaks okuro
                _failed.append((name, f"{type(exc).__name__}: {exc}"))
                log.warning("extensions: %s failed to load (%s) — skipped", name,
                            type(exc).__name__)
        return list(_loaded)


def reset() -> None:
    """Test seam: forget every registration (the next read loads again)."""
    with _lock:
        _once["done"] = False
        for bucket in (_routers, _request_scopes, _categories, _hidden_engines, _ui, _loaded,
                       _failed, _isolations, _never_ship, _source_hosts, _key_names):
            bucket.clear()


def loaded() -> dict:
    """``{loaded: [names], failed: [(name, why)]}``."""
    load()
    return {"loaded": list(_loaded), "failed": list(_failed)}


# --- the API an extension's register(api) uses -------------------------------------------

def add_router(router) -> None:
    """HTTP routes the API app mounts (a FastAPI ``APIRouter``)."""
    _routers.append(router)


def add_request_scope(fn: Callable[[dict], Any]) -> None:
    """``fn(asgi_scope) -> Isolation | None`` — asked for a PRODUCE request only
    (okuro.extensions.web.PRODUCE_PATHS); an Isolation runs it in that scope."""
    _request_scopes.append(fn)


def add_isolation(factory: Callable[[], Any]) -> None:
    """``factory() -> Isolation`` — the extension's isolation, rebuilt by name
    where no request carries it: a background job started inside it re-enters
    it in its own process (okuro.jobs.work). Without it such a job refuses."""
    _isolations.append(factory)


def add_discovery_categories(categories: Iterable[dict]) -> None:
    """Discovery buckets beside okuro's own — each a category dict of the shape
    okuro.ai_models.discovery uses, plus ``ability`` (the Module its rows feed)."""
    for c in categories:
        if not isinstance(c, dict) or not c.get("name"):
            raise ValueError("a discovery category needs a name")
        _categories.append(dict(c))


def add_hidden_engines(fn: Callable[[], Iterable[str]]) -> None:
    """``fn() -> engine ids`` no ungated view shows (beside okuro's own rule,
    okuro.ai_models.hidden)."""
    _hidden_engines.append(fn)


def add_ui(fn: Callable[..., dict]) -> None:
    """``fn(request, isolated: bool) -> {"switches": [...], "banner": {...} | None,
    "item_actions": [...]}`` — what PRODUCE's page shows for the extension
    (okuro.extensions.web.ui)."""
    _ui.append(fn)


def add_never_ship(words: Iterable[str]) -> None:
    """Words and paths okuro's public release may never carry while this
    extension is installed — its own name, its routes, its store, whatever
    names it. The release gate blocks every one (case-insensitive, whole
    word). okuro also derives the extension's identity without being told
    (okuro.extensions.never_ship); this adds what only the extension knows."""
    _never_ship.extend(str(w) for w in words)


def add_source_hosts(source: str, hosts: Iterable[str]) -> None:
    """More hosts the token of model source ``source`` (okuro.ai_models.sources,
    e.g. "civitai") may be sent to and its discovery may ask — the source's own
    mirror. Each host WITH its subdomains, as the source's own hosts."""
    _source_hosts.setdefault(str(source).lower(), []).extend(
        str(h).strip().lower() for h in hosts if str(h).strip())


def add_key_names(entry: str, names: Iterable[str]) -> None:
    """More keyring names for keys-catalog entry ``entry`` (okuro/keys/
    catalog.yaml), tried BEFORE the catalog's canonical name and aliases —
    the names this machine's operator keeps the same token under."""
    _key_names.setdefault(str(entry), []).extend(str(n) for n in names if str(n).strip())


# --- what okuro reads --------------------------------------------------------------------

def source_hosts(source: str) -> tuple[str, ...]:
    """The hosts installed extensions add for ``source`` (:func:`add_source_hosts`)."""
    load()
    return tuple(dict.fromkeys(_source_hosts.get(str(source).lower(), [])))


def key_names(entry: str) -> list[str]:
    """The keyring names installed extensions add for ``entry`` (:func:`add_key_names`)."""
    load()
    return list(dict.fromkeys(_key_names.get(str(entry), [])))


def routers() -> list:
    load()
    return list(_routers)


def request_scopes() -> list[Callable]:
    load()
    return list(_request_scopes)


def isolations() -> list:
    """Every registered Isolation (a failing factory adds none)."""
    load()
    out = []
    for factory in list(_isolations):
        try:
            out.append(factory())
        except Exception as exc:  # noqa: BLE001 — a failing extension rebuilds nothing
            log.warning("extensions: an isolation factory failed (%s)", type(exc).__name__)
    return out


def isolation_named(name: str):
    """The registered Isolation called ``name``, or None."""
    load()
    for factory in list(_isolations):
        try:
            iso = factory()
        except Exception as exc:  # noqa: BLE001 — a failing extension rebuilds nothing
            log.warning("extensions: an isolation factory failed (%s)", type(exc).__name__)
            continue
        if getattr(iso, "name", None) == name:
            return iso
    return None


def discovery_categories() -> tuple[dict, ...]:
    load()
    return tuple(dict(c) for c in _categories)


def category_ability(category: Optional[str]) -> Optional[str]:
    """The Module an extension's discovery bucket feeds (None: not one)."""
    for c in discovery_categories():
        if c.get("name") == category:
            return c.get("ability")
    return None


def hidden_engines() -> set[str]:
    """Engine ids the extensions hide from every ungated view."""
    load()
    out: set[str] = set()
    for fn in list(_hidden_engines):
        try:
            out |= {str(e) for e in fn() or ()}
        except Exception as exc:  # noqa: BLE001
            log.warning("extensions: hidden engines unreadable (%s)", type(exc).__name__)
    return out


def ui_sources() -> list[Callable]:
    load()
    return list(_ui)


# --- what an extension may ask -----------------------------------------------------------

def secret_value(name: str) -> str:
    """The VALUE of keyring secret ``name`` — server-side only; the caller
    keeps it out of anything it returns or logs. Raises KeyError (the name
    only) when it is missing."""
    from okuro.keyring.refs import resolve

    return resolve(name)


def __getattr__(attr: str):
    # ``api.isolation`` — the isolated scope module, imported on first use
    if attr == "isolation":
        import importlib

        return importlib.import_module("okuro.extensions.isolation")
    raise AttributeError(attr)


__all__ = ["ENTRY_POINTS", "ENV", "GROUP", "add_discovery_categories", "add_hidden_engines",
           "add_key_names", "add_never_ship", "add_request_scope", "add_router",
           "add_source_hosts", "add_ui", "category_ability", "discovery_categories",
           "hidden_engines", "key_names", "load", "loaded", "request_scopes", "reset",
           "routers", "secret_value", "source_hosts", "ui_sources"]
