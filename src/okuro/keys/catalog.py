# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Load + validate the key catalog (catalog.yaml) and answer relevance.
#   Data-driven: a new key type is a YAML entry, never a code change here.
# index:
#   imports
#   constants
#   class CatalogError
#   class Probe
#   class KeyEntry
#   class Category
#   class Catalog
#   def validate
#   def load_catalog
#   def get_catalog
#   def entry
#   def key_names
#   def canonical_name
#   def is_relevant
#   def relevant_entries
# AGENT_HEADER_END -->
"""The key catalog — which keyring names mean something to okuro.

``catalog.yaml`` ships with the package. :func:`get_catalog` parses it once
per process and validates it strictly: a malformed catalog fails loudly at
first use instead of silently hiding a key from the UI or a consumer.

Relevance is edition-driven (``okuro.ai_models.edition``): an entry may name
the editions it is useful on and/or a CLI that must be installed. Entries
without a rule are relevant everywhere.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import yaml

CATALOG_PATH = Path(__file__).with_name("catalog.yaml")


def edition_ids() -> tuple[str, ...]:
    """The edition ids, read from the edition catalogue (its one home).

    Imported lazily: okuro.ai_models imports this module (credentials) while
    it initialises, so a top-level import would be circular.
    """
    from okuro.ai_models.edition import EDITIONS

    return tuple(e.id for e in EDITIONS)


NECESSITIES = ("required", "optional")
PROBE_AUTHS = ("bearer", "token", "header")
PROBE_METHODS = ("GET", "POST")


class CatalogError(ValueError):
    """The catalog file is structurally invalid."""


@dataclass(frozen=True)
class Probe:
    """A cheap authenticated HTTP check. The key only ever goes in a header."""

    method: str
    url: str
    auth: str
    header: Optional[str] = None
    params: dict = field(default_factory=dict)
    json: Optional[dict] = None
    billable: Optional[str] = None

    def public(self) -> dict:
        return {"method": self.method, "url": self.url, "billable": self.billable}


@dataclass(frozen=True)
class KeyEntry:
    id: str
    category: str
    label: str
    unlocks: str
    canonical: str
    aliases: tuple[str, ...]
    necessity: str
    order: int
    get_url: Optional[str] = None
    get_hint: Optional[str] = None
    docs_url: Optional[str] = None
    cost: Optional[str] = None
    editions: Optional[tuple[str, ...]] = None
    cli: Optional[str] = None
    probe: Optional[Probe] = None
    managed_by: Optional[dict] = None
    internal: bool = False

    @property
    def names(self) -> tuple[str, ...]:
        """The read order: the names an installed extension adds for this
        entry (okuro.extensions.add_key_names — this machine's own names for
        the same key), then canonical, then aliases."""
        from okuro import extensions

        return tuple(dict.fromkeys((*extensions.key_names(self.id), self.canonical,
                                    *self.aliases)))

    def public(self) -> dict:
        """JSON-safe description (no key material exists on an entry)."""
        return {
            "id": self.id,
            "category": self.category,
            "label": self.label,
            "unlocks": self.unlocks,
            "canonical": self.canonical,
            "aliases": list(self.aliases),
            "necessity": self.necessity,
            "order": self.order,
            "get_url": self.get_url,
            "get_hint": self.get_hint,
            "docs_url": self.docs_url,
            "cost": self.cost,
            "relevance": {
                "editions": list(self.editions) if self.editions else None,
                "cli": self.cli,
            },
            "probe": self.probe.public() if self.probe else None,
            "managed_by": dict(self.managed_by) if self.managed_by else None,
        }


@dataclass(frozen=True)
class Category:
    id: str
    label: str
    description: str = ""
    fallback: Optional[str] = None

    def public(self) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "description": self.description,
            "fallback": self.fallback,
        }


@dataclass(frozen=True)
class Catalog:
    categories: tuple[Category, ...]
    entries: tuple[KeyEntry, ...]

    def get(self, entry_id: str) -> Optional[KeyEntry]:
        for e in self.entries:
            if e.id == entry_id:
                return e
        return None

    def in_category(self, category: str, *, include_internal: bool = False) -> list[KeyEntry]:
        """Entries of one category in chain order (``order``, then id)."""
        rows = [
            e for e in self.entries
            if e.category == category and (include_internal or not e.internal)
        ]
        return sorted(rows, key=lambda e: (e.order, e.id))

    def visible(self) -> list[KeyEntry]:
        """Every user-facing entry (internal plumbing excluded)."""
        return [e for e in self.entries if not e.internal]


# ── Validation ───────────────────────────────────────────────────────


def _req_str(raw: dict, key: str, where: str, errors: list[str]) -> str:
    val = raw.get(key)
    if not isinstance(val, str) or not val.strip():
        errors.append(f"{where}: '{key}' must be a non-empty string")
        return ""
    return val.strip()


def _opt_str(raw: dict, key: str, where: str, errors: list[str]) -> Optional[str]:
    val = raw.get(key)
    if val is None:
        return None
    if not isinstance(val, str) or not val.strip():
        errors.append(f"{where}: '{key}' must be a non-empty string when present")
        return None
    return val.strip()


def _url(raw: dict, key: str, where: str, errors: list[str]) -> Optional[str]:
    val = _opt_str(raw, key, where, errors)
    if val and not val.startswith("https://"):
        errors.append(f"{where}: '{key}' must be an https:// URL")
    return val


def _parse_probe(raw: Any, where: str, errors: list[str]) -> Optional[Probe]:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        errors.append(f"{where}.probe: must be a mapping")
        return None
    method = str(raw.get("method", "GET")).upper()
    if method not in PROBE_METHODS:
        errors.append(f"{where}.probe: method must be one of {PROBE_METHODS}")
    url = _url(raw, "url", f"{where}.probe", errors)
    if not url:
        errors.append(f"{where}.probe: 'url' is required")
    auth = raw.get("auth")
    if auth not in PROBE_AUTHS:
        errors.append(f"{where}.probe: auth must be one of {PROBE_AUTHS}")
    header = raw.get("header")
    if auth == "header" and not (isinstance(header, str) and header.strip()):
        errors.append(f"{where}.probe: auth=header needs a 'header' name")
    params = raw.get("params") or {}
    if not isinstance(params, dict):
        errors.append(f"{where}.probe: params must be a mapping")
        params = {}
    body = raw.get("json")
    if body is not None and not isinstance(body, dict):
        errors.append(f"{where}.probe: json must be a mapping")
        body = None
    billable = raw.get("billable")
    return Probe(
        method=method,
        url=url or "",
        auth=str(auth),
        header=header.strip() if isinstance(header, str) else None,
        params={str(k): v for k, v in params.items()},
        json=body,
        billable=str(billable) if billable else None,
    )


def validate(raw: Any) -> Catalog:
    """Parse the raw YAML document into a :class:`Catalog` or raise.

    Every problem is collected, so one run names all of them.
    """
    errors: list[str] = []
    if not isinstance(raw, dict):
        raise CatalogError("catalog: top level must be a mapping")

    categories: list[Category] = []
    cat_ids: set[str] = set()
    for i, c in enumerate(raw.get("categories") or []):
        where = f"categories[{i}]"
        if not isinstance(c, dict):
            errors.append(f"{where}: must be a mapping")
            continue
        cid = _req_str(c, "id", where, errors)
        if cid in cat_ids:
            errors.append(f"{where}: duplicate category id '{cid}'")
        cat_ids.add(cid)
        categories.append(Category(
            id=cid,
            label=_req_str(c, "label", where, errors),
            description=(c.get("description") or "").strip(),
            fallback=_opt_str(c, "fallback", where, errors),
        ))
    if not categories:
        errors.append("catalog: at least one category is required")

    entries: list[KeyEntry] = []
    ids: set[str] = set()
    owners: dict[str, str] = {}
    for i, k in enumerate(raw.get("keys") or []):
        where = f"keys[{i}]"
        if not isinstance(k, dict):
            errors.append(f"{where}: must be a mapping")
            continue
        kid = _req_str(k, "id", where, errors)
        where = f"keys[{kid or i}]"
        if kid in ids:
            errors.append(f"{where}: duplicate key id")
        ids.add(kid)

        category = _req_str(k, "category", where, errors)
        if category and category not in cat_ids:
            errors.append(f"{where}: unknown category '{category}'")

        kr = k.get("keyring")
        canonical, aliases = "", ()
        if not isinstance(kr, dict):
            errors.append(f"{where}: 'keyring' must be a mapping with a canonical name")
        else:
            canonical = _req_str(kr, "canonical", f"{where}.keyring", errors)
            raw_aliases = kr.get("aliases") or []
            if not isinstance(raw_aliases, list) or not all(
                isinstance(a, str) and a.strip() for a in raw_aliases
            ):
                errors.append(f"{where}.keyring: aliases must be a list of names")
                raw_aliases = []
            aliases = tuple(a.strip() for a in raw_aliases)
        # One keyring name belongs to one entry — two entries reading the
        # same name would make "which key is this?" ambiguous.
        for name in (canonical, *aliases):
            if not name:
                continue
            if name in owners and owners[name] != kid:
                errors.append(f"{where}: keyring name '{name}' already belongs to '{owners[name]}'")
            owners[name] = kid

        internal = bool(k.get("internal", False))
        get_url = _url(k, "get_url", where, errors)
        if not internal and not get_url:
            errors.append(f"{where}: non-internal entries need a get_url")

        necessity = k.get("necessity", "optional")
        if necessity not in NECESSITIES:
            errors.append(f"{where}: necessity must be one of {NECESSITIES}")

        order = k.get("order", 100)
        if not isinstance(order, int) or isinstance(order, bool):
            errors.append(f"{where}: order must be an integer")
            order = 100

        rel = k.get("relevance") or {}
        editions: Optional[tuple[str, ...]] = None
        cli: Optional[str] = None
        if not isinstance(rel, dict):
            errors.append(f"{where}: relevance must be a mapping")
        else:
            eds = rel.get("editions")
            if eds is not None:
                known = edition_ids()
                if not isinstance(eds, list) or not eds or any(e not in known for e in eds):
                    errors.append(f"{where}: relevance.editions must be a non-empty subset of {known}")
                else:
                    editions = tuple(eds)
            cli = _opt_str(rel, "cli", f"{where}.relevance", errors)

        managed = k.get("managed_by")
        if managed is not None:
            if not isinstance(managed, dict) or not managed.get("label") or not managed.get("route"):
                errors.append(f"{where}: managed_by needs 'label' and 'route'")
                managed = None
            else:
                managed = {"label": str(managed["label"]), "route": str(managed["route"])}

        entries.append(KeyEntry(
            id=kid,
            category=category,
            label=_req_str(k, "label", where, errors),
            unlocks=_req_str(k, "unlocks", where, errors),
            canonical=canonical,
            aliases=aliases,
            necessity=str(necessity),
            order=order,
            get_url=get_url,
            get_hint=_opt_str(k, "get_hint", where, errors),
            docs_url=_url(k, "docs_url", where, errors),
            cost=_opt_str(k, "cost", where, errors),
            editions=editions,
            cli=cli,
            probe=_parse_probe(k.get("probe"), where, errors),
            managed_by=managed,
            internal=internal,
        ))

    if errors:
        raise CatalogError("invalid key catalog:\n  " + "\n  ".join(errors))
    return Catalog(categories=tuple(categories), entries=tuple(entries))


def load_catalog(path: Optional[Path] = None) -> Catalog:
    """Read + validate a catalog file (default: the packaged catalog.yaml)."""
    p = Path(path) if path else CATALOG_PATH
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise CatalogError(f"catalog {p}: YAML error: {exc}") from exc
    return validate(raw)


@lru_cache(maxsize=1)
def get_catalog() -> Catalog:
    """The packaged catalog, parsed once per process."""
    return load_catalog()


def entry(entry_id: str) -> KeyEntry:
    """The catalog entry for ``entry_id`` — KeyError if unknown."""
    e = get_catalog().get(entry_id)
    if e is None:
        raise KeyError(f"unknown key catalog entry: {entry_id!r}")
    return e


def key_names(entry_id: str) -> tuple[str, ...]:
    """Keyring names for an entry, canonical first."""
    return entry(entry_id).names


def canonical_name(entry_id: str) -> str:
    """The keyring name okuro writes for an entry."""
    return entry(entry_id).canonical


def is_relevant(
    e: KeyEntry,
    edition: str,
    *,
    has_cli: Optional[Callable[[str], bool]] = None,
) -> bool:
    """Whether ``e`` is worth offering on this deployment.

    ``has_cli`` is injectable for tests; production checks PATH.
    """
    if e.editions is not None and edition not in e.editions:
        return False
    if e.cli:
        check = has_cli or (lambda name: shutil.which(name) is not None)
        if not check(e.cli):
            return False
    return True


def relevant_entries(
    edition: str,
    *,
    has_cli: Optional[Callable[[str], bool]] = None,
    entries: Optional[Iterable[KeyEntry]] = None,
) -> list[KeyEntry]:
    """User-facing entries relevant for ``edition``."""
    pool = entries if entries is not None else get_catalog().visible()
    return [e for e in pool if is_relevant(e, edition, has_cli=has_cli)]
