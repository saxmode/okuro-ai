# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Find secret VALUES outside the keyring — client configs, repos, CLI
#   session stores — and report WHERE only: paths, line numbers, config key
#   paths and keyring NAMES. Never a value, prefix, length or hash.
# index: ValueSet | shape_kinds | Finding | walk_structured | load_config |
#   scan_config | scan_text_file | iter_git_repos | scan_repo | scan_tree
# AGENT_HEADER_END -->
"""Read-only leak scanner (owner rule 98357b4c: no value in any transcript).

Two detectors, both value-free in their output:

* EXACT — every current keyring value (raw and JSON-escaped), compared in
  memory. The report names the keyring entry it matched.
* SHAPE — credentials not (yet) in the keyring: vendor-prefixed keys, PEM
  private keys, JWTs, ``scheme://user:pass@host`` (okuro.cli.guard_content),
  plus, in STRUCTURED configs, a secret-NAMED key (``*_TOKEN``, ``api_key``,
  ``Authorization``…) holding a long literal that is not a reference.

The same value set the redaction seam uses (okuro.keyring.redact): values
shorter than 8 characters and plain configuration (an absolute path, a URL
without credentials) are not secrets.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

#: Directory names never descended into.
PRUNE_DIRS = frozenset({
    ".git", "node_modules", ".venv", "venv", "__pycache__", "site-packages",
    ".cache", ".npm", ".pnpm-store", ".cargo", ".rustup", ".mozilla", "snap",
    ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache", "dist", "build",
    ".next", ".turbo", "target",
})

#: Files larger than this are skipped (models, archives, databases).
MAX_FILE_BYTES = 5 * 1024 * 1024

_SECRET_KEY_RX = re.compile(
    r"(?i)(passw(or)?d|secret|token|api[_-]?key|apikey|access[_-]?key|private[_-]?key"
    r"|credential|auth|bearer|_pat$|^pat$|session[_-]?key|client[_-]?secret)"
)

#: An ISO date/time — `claudeCodeFirstTokenDate` is a "token" key holding one.
_TIMESTAMP_RX = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?$")

#: A value that POINTS at a secret instead of holding one.
_REFERENCE_RX = re.compile(r"^(secret:|keyring:|\$\{?[A-Za-z_]|env:|op://|vault:)")


@dataclass
class ValueSet:
    """The keyring's secret values, in memory. ``found(text)`` -> names."""

    names: dict[str, str] = field(default_factory=dict)  # value form -> name

    def __post_init__(self) -> None:
        forms = sorted(self.names, key=len, reverse=True)
        self._forms = forms
        self._rx = re.compile("|".join(re.escape(v) for v in forms)) if forms else None

    @classmethod
    def from_values(cls, values: dict[str, str], *, min_len: int = 8) -> "ValueSet":
        """``{name: value}`` -> ValueSet, same filter as the redaction seam."""
        from okuro.keyring.redact import is_plain_config

        names: dict[str, str] = {}
        for name, value in sorted(values.items()):
            if not isinstance(value, str) or len(value) < min_len or is_plain_config(value):
                continue
            names.setdefault(value, name)
            escaped = json.dumps(value)[1:-1]
            if escaped != value:
                names.setdefault(escaped, name)
        return cls(names)

    @classmethod
    def from_keyring(cls, storage=None) -> "ValueSet":
        if storage is None:
            from okuro.keyring.storage import KeyringStorage

            storage = KeyringStorage()
        return cls.from_values(storage.get_all_keys())

    @property
    def size(self) -> int:
        return len(set(self.names.values()))

    def found(self, text: Any) -> set[str]:
        if not isinstance(text, str) or self._rx is None or len(text) < 8:
            return set()
        if not any(v in text for v in self._forms):
            return set()
        return {self.names[m] for m in self._rx.findall(text)}

    def name_of(self, value: str) -> Optional[str]:
        return self.names.get(value)


def shape_kinds(text: str) -> list[str]:
    """Credential SHAPES in ``text`` — kinds only (okuro.cli.guard_content)."""
    from okuro.cli.guard_content import find_secrets

    return sorted({kind for kind, _ev in find_secrets(text)})


def _is_reference(value: str) -> bool:
    return bool(_REFERENCE_RX.match(value.strip()))


def secret_named_literal(key: str, value: Any) -> bool:
    """A secret-NAMED key holding a long literal that is not a reference."""
    if not isinstance(value, str) or not isinstance(key, str):
        return False
    if not _SECRET_KEY_RX.search(key):
        return False
    v = value.strip()
    if v.lower().startswith("bearer "):
        v = v[7:].strip()
    if len(v) < 16 or _is_reference(v) or " " in v or _TIMESTAMP_RX.match(v):
        return False
    from okuro.cli.guard_content import _looks_like_placeholder
    from okuro.keyring.redact import is_plain_config

    return not (_looks_like_placeholder(v) or is_plain_config(v))


@dataclass
class Finding:
    """One place a secret sits. ``where`` is a key path or ``line N``."""

    path: str
    where: str
    names: list[str] = field(default_factory=list)  # keyring names matched
    kinds: list[str] = field(default_factory=list)  # shapes for unknown values

    def as_dict(self) -> dict:
        return {"path": self.path, "where": self.where, "names": self.names, "kinds": self.kinds}

    def line(self) -> str:
        bits = []
        if self.names:
            bits.append("keyring: " + ", ".join(self.names))
        if self.kinds:
            bits.append("shape: " + ", ".join(self.kinds))
        return f"{self.path} :: {self.where} — {'; '.join(bits)}"


def _join(path: tuple, key: Any) -> tuple:
    return path + (str(key),)


def walk_structured(obj: Any, path: tuple = ()) -> Iterator[tuple[tuple, Any]]:
    """Yield ``(key_path, leaf)`` for every scalar leaf of a parsed config."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from walk_structured(v, _join(path, k))
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            yield from walk_structured(v, _join(path, i))
    else:
        yield path, obj


def leaf_finding(file: str, key_path: tuple, leaf: Any, values: ValueSet) -> Optional[Finding]:
    if not isinstance(leaf, str):
        return None
    names = sorted(values.found(leaf))
    kinds = [] if names else shape_kinds(leaf)
    if not names and not kinds and key_path and secret_named_literal(key_path[-1], leaf):
        kinds = ["secret-named value"]
    if not names and not kinds:
        return None
    return Finding(file, ".".join(key_path), names, kinds)


#: An argv flag that names a credential: ``--api-key``, ``--figma-api-key``,
#: ``-token``, ``--password`` — or an ``ENV=VALUE`` word (``docker -e T=…``).
_FLAG_RX = re.compile(r"^-{1,2}(?P<name>[A-Za-z0-9_.-]+)(?:=(?P<val>.*))?$")
_ENVWORD_RX = re.compile(r"^(?P<name>[A-Za-z_][A-Za-z0-9_]*)=(?P<val>.+)$")


def _flag_value_ok(value: str) -> bool:
    v = value.strip().strip("'\"")
    if len(v) < 12 or " " in v or _is_reference(v) or _TIMESTAMP_RX.match(v):
        return False
    from okuro.cli.guard_content import _looks_like_placeholder
    from okuro.keyring.redact import is_plain_config

    return not (_looks_like_placeholder(v) or is_plain_config(v) or v.startswith("-"))


def flag_secrets(args: list) -> dict[int, tuple[str, str]]:
    """``{index: (value, flag_name)}`` for argv words that carry a credential
    BY FLAG NAME.

    ``--api-key=VALUE`` / ``TOKEN=VALUE`` -> that word's value;
    ``--api-key VALUE`` -> the next word. Shapes and keyring values are found
    elsewhere; this catches the unshaped token passed on a named flag (the
    Figma key that a `claude mcp list` printed on 2026-10-14).
    """
    out: dict[int, str] = {}
    start = 0
    if list(args[:2]) == ["secret", "run"]:
        # `okuro secret run VAR=<keyring-name> ...`: those words are NAMES.
        start = 2
        while start < len(args) and isinstance(args[start], str) and _ENVWORD_RX.match(args[start]):
            start += 1
    for i, arg in enumerate(args):
        if i < start or not isinstance(arg, str):
            continue
        m = _FLAG_RX.match(arg) or _ENVWORD_RX.match(arg)
        if not m or not _SECRET_KEY_RX.search(m.group("name")):
            continue
        val = m.groupdict().get("val")
        name = m.group("name")
        if val is not None:
            if _flag_value_ok(val):
                out[i] = (val.strip().strip("'\""), name)
        elif arg.startswith("-") and i + 1 < len(args) and isinstance(args[i + 1], str):
            if _flag_value_ok(args[i + 1]):
                out[i + 1] = (args[i + 1], name)
    return out


def load_config(path: Path) -> Any:
    """Parse a JSON / TOML / YAML config by suffix. Raises on a bad file."""
    return parse_config_text(path.read_text(encoding="utf-8"), path.suffix)


def parse_config_text(text: str, suffix: str) -> Any:
    suffix = suffix.lower()
    if suffix == ".toml":
        import tomlkit

        return tomlkit.parse(text).unwrap()
    if suffix in (".yaml", ".yml"):
        import yaml

        return yaml.safe_load(text)
    return json.loads(text) if text.strip() else {}


def scan_config(path: Path, values: ValueSet) -> list[Finding]:
    """Findings in one structured config, by key path. Falls back to a line
    scan when the file does not parse (the line numbers still say where)."""
    try:
        obj = load_config(path)
    except Exception:  # noqa: BLE001 — unparseable: scan as text instead
        return scan_text_file(path, values)
    return _structured_findings(obj, values, str(path))


def _iter_lists(obj: Any, path: tuple = ()):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _iter_lists(v, _join(path, k))
    elif isinstance(obj, (list, tuple)):
        yield path, obj
        for i, v in enumerate(obj):
            yield from _iter_lists(v, _join(path, i))


def _structured_findings(obj: Any, values: ValueSet, label: str) -> list[Finding]:
    out: list[Finding] = []
    seen: set[str] = set()
    for key_path, leaf in walk_structured(obj):
        f = leaf_finding(label, key_path, leaf, values)
        if f:
            out.append(f)
            seen.add(f.where)
    for lpath, lst in _iter_lists(obj):
        for i in flag_secrets(list(lst)):
            where = ".".join(lpath + (str(i),))
            if where not in seen:
                out.append(Finding(label, where, [], ["secret-named flag"]))
                seen.add(where)
    return out


def scan_config_text(text: str, suffix: str, values: ValueSet, label: str) -> list[Finding]:
    """:func:`scan_config` on text held in memory (nothing written)."""
    try:
        obj = parse_config_text(text, suffix)
    except Exception:  # noqa: BLE001
        return [
            Finding(label, f"line {i}", sorted(values.found(line)), [] if values.found(line) else shape_kinds(line))
            for i, line in enumerate(text.splitlines(), 1)
            if values.found(line) or shape_kinds(line)
        ]
    return _structured_findings(obj, values, label)


def _is_binary(chunk: bytes) -> bool:
    return b"\0" in chunk


def scan_text_file(path: Path, values: ValueSet, *, shapes: bool = True) -> list[Finding]:
    """Findings in a text file, by line number. Binary / huge files skipped."""
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return []
        data = path.read_bytes()
    except OSError:
        return []
    if _is_binary(data[:8192]):
        return []
    text = data.decode("utf-8", errors="replace")
    out: list[Finding] = []
    for i, line in enumerate(text.splitlines(), 1):
        names = sorted(values.found(line))
        kinds = [] if names or not shapes else shape_kinds(line)
        if names or kinds:
            out.append(Finding(str(path), f"line {i}", names, kinds))
    return out


def iter_git_repos(root: Path, max_depth: int = 4) -> Iterator[Path]:
    """Every git repository (a ``.git`` DIRECTORY) under ``root``."""
    base = len(root.parts)
    for dirpath, dirnames, _files in os.walk(root):
        here = Path(dirpath)
        if ".git" in dirnames and (here / ".git").is_dir():
            yield here
        if len(here.parts) - base >= max_depth:
            dirnames[:] = []
        else:
            dirnames[:] = [d for d in dirnames if d not in PRUNE_DIRS and not d.startswith(".cache")]


def tracked_files(repo: Path) -> list[Path]:
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "ls-files", "-z"],
            check=True, capture_output=True, timeout=120,
        ).stdout
    except (subprocess.SubprocessError, OSError):
        return []
    return [repo / p.decode("utf-8", "surrogateescape") for p in out.split(b"\0") if p]


def scan_repo(repo: Path, values: ValueSet, *, shapes: bool = True) -> list[Finding]:
    out: list[Finding] = []
    for f in tracked_files(repo):
        if any(part in PRUNE_DIRS for part in f.relative_to(repo).parts[:-1]):
            continue
        if not f.is_file() or f.is_symlink():
            continue
        out.extend(scan_text_file(f, values, shapes=shapes))
    return out


def scan_tree(roots: Iterable[Path], values: ValueSet, *, suffixes: Optional[tuple] = None,
              shapes: bool = False) -> list[Finding]:
    """Line findings over every file under ``roots`` (session stores, logs)."""
    out: list[Finding] = []
    for root in roots:
        if root.is_file():
            out.extend(scan_text_file(root, values, shapes=shapes))
            continue
        if not root.is_dir():
            continue
        for dirpath, dirnames, files in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in PRUNE_DIRS]
            for name in files:
                p = Path(dirpath) / name
                if suffixes and p.suffix.lower() not in suffixes:
                    continue
                if p.is_symlink():
                    continue
                out.extend(scan_text_file(p, values, shapes=shapes))
    return out


__all__ = [
    "Finding",
    "ValueSet",
    "flag_secrets",
    "iter_git_repos",
    "leaf_finding",
    "load_config",
    "scan_config",
    "scan_config_text",
    "scan_repo",
    "scan_text_file",
    "scan_tree",
    "secret_named_literal",
    "shape_kinds",
    "tracked_files",
    "walk_structured",
]
