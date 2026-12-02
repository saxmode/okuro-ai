# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: What okuro's public release may never carry while an extension is
#          installed on the machine that builds it — read by the release gate
#          (okuro.release.gates.gate_never_ship). Generic: this module knows
#          "an extension", never one by name; every term comes from the
#          extension itself or from the operator's local list. Sources, unioned:
#            (1) identity the seam knows without asking — the distribution
#                name, the package its entry point imports, the entry-point name;
#            (2) what it registers — its routes' prefixes, its isolations'
#                names and store folders, its discovery buckets, the engines it
#                hides — recorded by calling its register() on a RECORDER, never
#                on okuro's live registry (so $OKURO_EXTENSIONS=off, the test
#                suite's setting, cannot blind the gate);
#            (3) what it declares: ``api.add_never_ship(words)``;
#            (4) the operator's list, $OKURO_HOME/release/never-ship.txt.
#          Fail closed: an installed extension that cannot be read is a
#          problem the gate reports, never an empty term list.
# index:
#   MIN_DERIVED_LEN / LOCAL_LIST / def local_list_path
#   class _Recorder / def _identity / def _route_terms / def _store_term
#   def _registered / def extension_terms
#   def local_terms / def never_ship_terms
# AGENT_HEADER_END -->
"""Never-ship terms: an installed extension's own words and its isolation's data."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Iterable

#: A name okuro DERIVES (entry-point name, package, isolation name) becomes a
#: term only from this length on — the CONTENT guard's floor for one word
#: (guard_content._candidate_tokens). A three-letter name is an ordinary word
#: (a colour, a status) on hundreds of shipped lines; it is still caught in
#: every derived compound form (its route prefix, its store folder) and in
#: whatever the extension declares.
MIN_DERIVED_LEN = 4
#: A declared or listed term is taken as given from this length on.
MIN_TERM_LEN = 3

#: The operator's own list, one term per line, ``#`` starts a comment.
LOCAL_LIST = ("release", "never-ship.txt")

#: okuro's OWN route namespaces — an extension's prefix equal to one of these
#: names okuro, not the extension.
_OKURO_NAMESPACES = frozenset({"", "/api", "/api/x"})


def local_list_path() -> Path:
    from okuro.db.engine import okuro_home

    return okuro_home().joinpath(*LOCAL_LIST)


class _Recorder:
    """Stands in for ``okuro.extensions`` while an extension's ``register(api)``
    runs, and keeps what it registers. Every ``add_*`` the real API offers is
    here (tests/extensions/test_never_ship.py pins that), so an extension
    cannot fail against the recorder where it would load against okuro."""

    def __init__(self) -> None:
        self.routers: list = []
        self.isolations: list[Callable[[], Any]] = []
        self.categories: list[dict] = []
        self.hidden: list[Callable[[], Iterable[str]]] = []
        self.declared: list[str] = []

    def add_router(self, router) -> None:
        self.routers.append(router)

    def add_request_scope(self, fn) -> None:
        pass

    def add_isolation(self, factory) -> None:
        self.isolations.append(factory)

    def add_discovery_categories(self, categories) -> None:
        self.categories += [dict(c) for c in categories]

    def add_hidden_engines(self, fn) -> None:
        self.hidden.append(fn)

    def add_ui(self, fn) -> None:
        pass

    def add_never_ship(self, words) -> None:
        self.declared += [str(w) for w in words]

    def add_source_hosts(self, source, hosts) -> None:
        # a mirror only the extension uses is its word: okuro ships none of it
        self.declared += [str(h) for h in hosts]

    def add_key_names(self, entry, names) -> None:
        # the operator's own keyring names for a key are this machine's, not okuro's
        self.declared += [str(n) for n in names]

    def secret_value(self, name: str) -> str:
        raise KeyError(name)  # registering reads no secret

    @property
    def isolation(self):
        import importlib

        return importlib.import_module("okuro.extensions.isolation")


def _identity(ep) -> list[str]:
    """The names an entry point carries in its metadata — no import needed."""
    names = [getattr(ep, "name", "")]
    value = getattr(ep, "value", "") or ""
    module = getattr(ep, "module", None) or value.split(":", 1)[0]
    if module:
        names.append(module.split(".", 1)[0])
    dist = getattr(getattr(ep, "dist", None), "name", None)
    if dist:
        names += [dist, dist.replace("-", "_"), dist.replace("_", "-")]
    return [n for n in names if n and len(n) >= MIN_DERIVED_LEN]


def _route_terms(router) -> list[str]:
    prefixes = [getattr(router, "prefix", "") or ""]
    if prefixes[0].rstrip("/") in _OKURO_NAMESPACES:
        prefixes = [str(getattr(r, "path", "")).split("{", 1)[0]
                    for r in getattr(router, "routes", [])]
    return [p.rstrip("/") for p in prefixes if p.rstrip("/") not in _OKURO_NAMESPACES]


def _store_term(home: Path) -> str:
    """An isolation's store folder as it would be WRITTEN in source: relative
    to the user's home (``.isolated-store``, ``.x/data``) — never a bare
    ``data`` that would hit every file — else the whole path."""
    try:
        return str(home.expanduser().relative_to(Path.home()))
    except ValueError:
        return str(home)


def _registered(rec: _Recorder) -> list[str]:
    """Terms from what an extension registered. Raises when a part of it
    cannot be read — the caller reports that as a problem."""
    terms: list[str] = []
    for router in rec.routers:
        terms += _route_terms(router)
    for factory in rec.isolations:
        iso = factory()
        name = str(getattr(iso, "name", "") or "")
        if len(name) >= MIN_DERIVED_LEN:
            terms.append(name)
        home = getattr(iso, "home", None)
        if home:
            terms.append(_store_term(Path(home)))
    terms += [str(c.get("name") or "") for c in rec.categories]
    for fn in rec.hidden:
        terms += [str(e) for e in (fn() or ())]
    return terms + rec.declared


def extension_terms(entry_points: list | None = None) -> tuple[list[str], list[tuple[str, str]]]:
    """``(terms, problems)`` over every INSTALLED extension — read from the
    entry points directly, whatever ``$OKURO_EXTENSIONS`` says: that switch
    keeps an extension out of a process, it does not uninstall it from the
    machine a release is built on."""
    from okuro import extensions

    problems: list[tuple[str, str]] = []
    if entry_points is None:
        try:
            entry_points = (extensions.ENTRY_POINTS or extensions._entry_points)()
        except Exception as exc:  # noqa: BLE001 — fail closed
            return [], [("(extensions)", f"installed extensions unreadable "
                                         f"({type(exc).__name__}) — refusing to release blind")]
    terms: list[str] = []
    for ep in entry_points:
        name = getattr(ep, "name", str(ep))
        terms += _identity(ep)
        rec = _Recorder()
        try:
            ep.load()(rec)
            terms += _registered(rec)
        except Exception as exc:  # noqa: BLE001 — fail closed
            problems.append((f"(extension {name})",
                             f"what it must never ship with could not be read "
                             f"({type(exc).__name__}: {exc}) — refusing to release blind"))
    return terms, problems


def local_terms(path: Path | None = None) -> tuple[list[str], list[tuple[str, str]]]:
    """The operator's list; absent is empty, unreadable is a problem."""
    path = path or local_list_path()
    if not path.exists():
        return [], []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except Exception as exc:  # noqa: BLE001 — fail closed
        return [], [(str(path), f"unreadable ({type(exc).__name__}) — refusing to release blind")]
    return [raw.split("#", 1)[0].strip() for raw in lines], []


def never_ship_terms(entry_points: list | None = None,
                     local_path: Path | None = None) -> tuple[list[str], list[tuple[str, str]]]:
    """``(terms, problems)``: lower-cased, de-duplicated, every source."""
    ext, p1 = extension_terms(entry_points)
    loc, p2 = local_terms(local_path)
    out: dict[str, None] = {}
    for t in ext + loc:
        t = " ".join(str(t or "").split()).lower()
        if len(t) >= MIN_TERM_LEN:
            out.setdefault(t)
    return list(out), p1 + p2


__all__ = ["LOCAL_LIST", "MIN_DERIVED_LEN", "MIN_TERM_LEN", "extension_terms", "local_list_path",
           "local_terms", "never_ship_terms"]
