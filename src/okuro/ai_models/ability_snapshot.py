# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: A cached SNAPSHOT of the ability map (abilities.ability_map) for
#          callers on an interactive path — the role compiler (POST
#          /api/make/compile) asks after every role change. Building the map
#          costs ~0.9 s warm and ~5-7 s cold on this host (measured 2026-11-06:
#          nvidia-smi probes for the GPU room, the discovery rows' hidden
#          check, the bundle scan). One snapshot per SCOPE (an isolation that
#          shows hidden engines never shares one with normal okuro). It is
#          rebuilt when its STAMP moves — the durable traces of the events
#          that change the map, read in a few milliseconds — or after TTL_S.
# index: TTL_S / MAX_AGE_S · def stamp (the events, read cheaply) · def snapshot
#        (single-flight per scope + stamp) ·
#        def prewarm (the API's start: normal scope, background, never raises) ·
#        def warm_produce_reads / prewarm_page_reads (the same start: PRODUCE >
#        Abilities' two reads, after the map's pre-warm) ·
#        def invalidate · def reset (test seam)
# AGENT_HEADER_END -->
"""The ability map, cached per scope and rebuilt when what it reads moved.

**What moves the map, and the trace each event leaves** (the stamp reads the
traces, so a change made by ANY process — the API, the daemon, a CLI, an MCP
tool — is seen; nothing has to remember to call a hook):

=====================================  =========================================
event (where in code)                  trace the stamp reads
=====================================  =========================================
Recipe write / test / set_live /       ``recipe_events`` — newest id (set_live,
retire / delete draft                  _module_event, delete_draft … append
(ai_models/recipes.py)                 one) and every ``recipes`` row's
                                       (id, version, status): a new draft, a
                                       tested one, the live one
Module created / live / draft /        ``modules``: id, status, updated_at of
ports changed (recipes.create_module,  every row
set_module_live, refresh_draft_ports)
engine installed / removed / its       the bundle store: each bundle dir's
manifest stamped (bundle.write_bundle, ``bundle.json`` mtime (bundles_root())
acquire, removal)
a model benched for a Module           ``engine_bench`` of the scope's store
(model_shelf.bench)                    (an isolation keeps its own)
GPU room taken / given back by okuro   the broker's ACTIVE leases
(inference/broker.py grant/release)    (``inference.db`` leases: id, GPU, size)
=====================================  =========================================

VRAM a foreign process takes or frees leaves no trace here; :data:`TTL_S` is
the backstop for it (and for anything else the map reads: downloads, the
discovery list, the bridge config): past it the kept map is still served and
a refresh runs in the background — but never past :data:`MAX_AGE_S` (5 min):
an older map is rebuilt before it is served. Builds are single-flight per
(scope, stamp): concurrent callers, the start-up pre-warm and a background
refresh share ONE build.

**Per scope.** The key is the running isolation's name and whether it shows
hidden engines (okuro.ai_models.hidden.shows_hidden): red's snapshot lists
its hidden engines, normal okuro's never does, and neither is served to the
other.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import threading
import time
from typing import Callable, Optional

log = logging.getLogger("okuro.ai_models.ability_snapshot")

#: The backstop: a snapshot older than this is refreshed (in the background)
#: even if no trace moved.
TTL_S = 30.0
#: The hard cap: a snapshot older than this is NEVER served — the request
#: builds a fresh one first (review v3 S1: after an idle hour, an hour-old map
#: was served while its background refresh ran).
MAX_AGE_S = 300.0

_lock = threading.Lock()
#: scope key -> (stamp, built at (monotonic), map)
_cache: dict[tuple, tuple[str, float, dict]] = {}
#: (scope key, stamp) -> the ONE build of that map in progress (single-flight:
#: concurrent callers wait on it; a background refresh never runs twice).
_inflight: dict[tuple, "_Flight"] = {}


def _mono() -> float:
    return time.monotonic()


class _Flight:
    """One build in progress, and its outcome for everyone waiting on it."""

    def __init__(self):
        self.done = threading.Event()
        self.result: Optional[dict] = None
        self.error: Optional[BaseException] = None

    def get(self) -> dict:
        self.done.wait()
        if self.error is not None:
            raise self.error
        return self.result  # type: ignore[return-value]
#: What builds the map when the caller names nothing (default
#: abilities.ability_map).
BUILD: Optional[Callable[[], dict]] = None


def _scope_key() -> tuple:
    from okuro.ai_models.hidden import shows_hidden
    from okuro.extensions.isolation import scope_name

    return (scope_name(), bool(shows_hidden()))


def _rows(db, sql: str) -> str:
    try:
        return repr([tuple(r.values()) if isinstance(r, dict) else tuple(r)
                     for r in db.fetchall(sql)])
    except Exception as exc:  # noqa: BLE001 — a store that cannot answer: unknown
        return f"?{type(exc).__name__}"


def _bundles() -> str:
    """Each bundle dir's manifest mtime — install, removal or a re-stamp."""
    try:
        from okuro.ai_models.bundle import bundles_root

        root = bundles_root()
        out = []
        with os.scandir(root) as it:
            for e in it:
                if not e.is_dir():
                    continue
                try:
                    out.append((e.name, os.stat(os.path.join(e.path, "bundle.json")).st_mtime_ns))
                except OSError:
                    out.append((e.name, 0))
        return repr(sorted(out))
    except OSError as exc:
        return f"?{type(exc).__name__}"


def _leases() -> str:
    """The broker's active leases (okuro taking or giving back GPU room)."""
    try:
        from okuro.inference.broker import _default_db_path

        path = _default_db_path()
        if not path.exists():
            return "none"
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1)
        try:
            rows = con.execute("SELECT lease_id, gpu_index, vram_gb FROM leases "
                               "WHERE state='active' ORDER BY lease_id").fetchall()
        finally:
            con.close()
        return repr(rows)
    except Exception as exc:  # noqa: BLE001
        return f"?{type(exc).__name__}"


def stamp() -> str:
    """A short digest of every trace the map's events leave (module doc)."""
    from okuro.db import get_db
    from okuro.extensions.isolation import scoped_db

    main = get_db()
    parts = [
        _rows(main, "SELECT MAX(id) FROM recipe_events"),
        _rows(main, "SELECT id, version, status FROM recipes ORDER BY id, version"),
        _rows(main, "SELECT id, status, updated_at FROM modules ORDER BY id"),
        _rows(scoped_db(), "SELECT module, engine FROM engine_bench ORDER BY module, engine"),
        _bundles(),
        _leases(),
    ]
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]


def snapshot(build: Optional[Callable[[], dict]] = None) -> dict:
    """The ability map of the running scope.

    * no snapshot yet, its STAMP moved (a Recipe, Module, engine, bench or
      okuro's GPU leases changed), or it is older than :data:`MAX_AGE_S`:
      built NOW (the caller waits) and kept — a caller never sees a map from
      before such an event, nor one older than the cap;
    * stamp unchanged, older than :data:`TTL_S` but inside the cap (the
      backstop, for what leaves no trace — another process's VRAM): this
      call still gets the kept map and a refresh starts in the background;
    * otherwise: the kept map.

    **Single-flight** per (scope, stamp): while a build of that map is in
    progress — a caller's, the pre-warm's or a background refresh — every
    other caller that needs it waits on THAT build; none starts a second.

    ``build`` = what makes a fresh map (Make's queue passes its own — an
    isolation's queue its own); default :func:`abilities.ability_map`."""
    import contextvars

    key = _scope_key()
    now = stamp()
    make = build or BUILD
    if make is None:
        from okuro.ai_models.abilities import ability_map

        make = ability_map
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] == now:
            age = _mono() - hit[1]
            if age < MAX_AGE_S:
                if age >= TTL_S and (key, now) not in _inflight:
                    flight = _inflight[(key, now)] = _Flight()
                    ctx = contextvars.copy_context()      # the same scope, in the thread
                    threading.Thread(target=ctx.run, args=(_build, key, now, make, flight, True),
                                     name="ability-snapshot", daemon=True).start()
                return hit[2]
        flight = _inflight.get((key, now))
        owner = flight is None
        if owner:
            flight = _inflight[(key, now)] = _Flight()
    if owner:
        _build(key, now, make, flight, False)
    return flight.get()


def _build(key: tuple, now: str, make: Callable[[], dict], flight: _Flight,
           background: bool) -> None:
    """Build the map of ``key`` at stamp ``now``, keep it, and hand it (or the
    error) to everyone waiting on ``flight``."""
    try:
        amap = make()
        with _lock:
            _cache[key] = (now, _mono(), amap)
        flight.result = amap
    except BaseException as exc:  # noqa: BLE001 — every waiter gets it; nothing is kept
        flight.error = exc
        if background:
            log.warning("ability snapshot: the backstop refresh failed (%s)", exc)
    finally:
        with _lock:
            if _inflight.get((key, now)) is flight:
                del _inflight[(key, now)]
        flight.done.set()


#: The switch of the start-up pre-warm: "0" / "off" turns it off; under pytest
#: it runs only when this says "1" (a test that asks for it).
PREWARM_ENV = "OKURO_ABILITY_PREWARM"


def _prewarm_off() -> bool:
    """Switched off (``PREWARM_ENV`` = 0/off/no/false), or under pytest unless a
    test asks for it with ``PREWARM_ENV=1``."""
    flag = str(os.environ.get(PREWARM_ENV, "")).strip().lower()
    return flag in ("0", "off", "no", "false") or ("PYTEST_CURRENT_TEST" in os.environ
                                                   and flag != "1")


def prewarm(build: Optional[Callable[[], dict]] = None) -> Optional[threading.Thread]:
    """Build NORMAL okuro's snapshot in the background (the API's start), so
    the first compile after a restart does not pay the cold map build.

    It never delays the caller (a daemon thread, started and left), never
    raises (a failure is logged; the first compile builds the map as before)
    and warms ONLY the normal scope: the thread runs in an EMPTY context, so
    no isolation is entered — an isolation's snapshot is only ever built
    inside a request of its own unlocked session. Returns the thread, or None
    when switched off."""
    import contextvars

    if _prewarm_off():
        return None

    def run() -> None:
        t0 = time.monotonic()
        try:
            make = build
            if make is None:
                from okuro.media import make as M

                make = M.QUEUE._map
            snapshot(build=make)
            log.info("ability snapshot: normal scope warmed in %.1f s", time.monotonic() - t0)
        except Exception as exc:  # noqa: BLE001 — the first compile builds it instead
            log.warning("ability snapshot: the start-up pre-warm failed (%s); the first "
                        "compile builds the map", exc)

    thread = threading.Thread(target=contextvars.Context().run, args=(run,),
                              name="ability-snapshot-prewarm", daemon=True)
    thread.start()
    return thread


def warm_produce_reads() -> None:
    """Run the two reads PRODUCE > Abilities opens with once, for their side
    effects only: the lazy imports and first fills (every discovery name parsed
    once, every pattern compiled once) that the first visit after a restart
    paid — measured ~4 s of CPU each from a fresh process against ~1 s once warm.
    Nothing is kept from the answers (no cache to go stale); each read is
    read-only. A failure is logged, never raised; one failing does not stop the
    other."""
    import importlib

    t0 = time.monotonic()
    for module, read in (("okuro.ai_models.ability_page", "overview"),
                         ("okuro.ai_models.capabilities", "capabilities")):
        try:
            getattr(importlib.import_module(module), read)()
        except Exception as exc:  # noqa: BLE001 — the first visit pays for it instead
            log.warning("abilities page pre-warm: %s failed (%s)", read, exc)
    log.info("abilities page pre-warm: both reads done in %.1f s", time.monotonic() - t0)


def prewarm_page_reads(after: Optional[threading.Thread] = None) -> Optional[threading.Thread]:
    """:func:`warm_produce_reads` in a background thread (the API's start), after
    ``after`` (the map's own pre-warm) has finished so the two do not build the
    map twice. Never delays the caller, never raises; None when switched off."""
    import contextvars

    if _prewarm_off():
        return None

    def run() -> None:
        if after is not None:
            after.join(120)
        warm_produce_reads()

    thread = threading.Thread(target=contextvars.Context().run, args=(run,),
                              name="abilities-page-prewarm", daemon=True)
    thread.start()
    return thread


def invalidate(scope: Optional[tuple] = None) -> None:
    """Drop one scope's snapshot (``(name, shows_hidden)``), or every one."""
    with _lock:
        if scope is None:
            _cache.clear()
        else:
            _cache.pop(scope, None)


def reset() -> None:
    """Test seam: forget every snapshot and every build in progress (a build
    still running finishes; nobody new waits on it)."""
    invalidate()
    with _lock:
        _inflight.clear()


__all__ = ["BUILD", "MAX_AGE_S", "PREWARM_ENV", "TTL_S", "invalidate", "prewarm", "prewarm_page_reads",
           "reset", "warm_produce_reads",
           "snapshot", "stamp"]
