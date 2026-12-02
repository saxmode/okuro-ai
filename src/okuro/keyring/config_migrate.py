# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: One-time (and repeatable) migration of client configs to NAMES:
#   encrypted backup first, then every plaintext secret in an MCP server entry
#   becomes `okuro secret run VAR=<name>`, allow-rules embedding a literal are
#   removed, okuro's own config gets `secret:<name>`. Reports names and key
#   paths only.
# index: BACKUP_DIR | backup_encrypted | restore_backup | Change | FilePlan |
#   migrate_file | default_targets
# AGENT_HEADER_END -->
"""Secret hygiene rule 1, applied to the files a human or a client wrote.

ORDER per file, never skipped:

1. read the file once; 2. write an ENCRYPTED copy with the vault's own key
   (``~/.okuro/keyring-config-backups/``, 0600, verified by decrypting it in
   memory and by scanning the copy for plaintext); 3. compute the change on
   the parsed document; 4. store any value that is not in the keyring yet
   under a new NAME; 5. write the file atomically (temp + rename, mode kept,
   refused if the file changed since step 1); 6. re-scan.

What it changes, by shape:

* ``mcpServers`` / ``mcp_servers`` stdio entry: env values and argument values
  that are secrets -> ``okuro secret run`` (okuro.keyring.mcp_wrap);
* ``permissions.{allow,ask,deny}`` rule strings embedding a value -> removed
  (a past approval of one literal command; the original stays in the backup);
* okuro ``config.yaml`` leaves whose consumer resolves references
  (:data:`REF_CAPABLE_YAML_PATHS`) -> ``secret:<name>``, edited in the TEXT so
  comments and layout survive.

Anything else that still holds a value is reported as UNRESOLVED — never
guessed at.
"""

from __future__ import annotations

import json
import os
import re
import stat
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from okuro.keyring.leak_scan import (
    Finding,
    ValueSet,
    scan_config,
    secret_named_literal,
    shape_kinds,
)

#: okuro config.yaml leaves whose reader resolves ``secret:<name>``.
REF_CAPABLE_YAML_PATHS = frozenset({"feedback.anon_key"})

_PERMISSION_LISTS = ("allow", "ask", "deny")


def backup_dir() -> Path:
    from okuro.keyring.storage import real_user_home

    return real_user_home() / ".okuro" / "keyring-config-backups"


def default_targets() -> list[Path]:
    from okuro.keyring.storage import real_user_home

    h = real_user_home()
    return [
        h / ".claude.json",
        h / ".claude" / "settings.json",
        h / ".claude" / "settings.local.json",
        h / ".codex" / "config.toml",
        h / ".gemini" / "antigravity" / "mcp_config.json",
        h / ".gemini" / "settings.json",
        h / ".mcp.json",
        h / ".cursor" / "mcp.json",
        h / ".okuro" / "config.yaml",
    ]


# ── encrypted backup ────────────────────────────────────────────────────────

def _fernet(storage):
    return storage._get_fernet()


def backup_encrypted(path: Path, data: bytes, storage, values: ValueSet,
                     *, now: Optional[datetime] = None) -> Path:
    """Encrypt ``data`` (the bytes of ``path``) with the vault's key.

    Verified before returning: the copy decrypts to ``data`` exactly and its
    bytes on disk contain no plaintext value. Raises otherwise — no backup,
    no edit.
    """
    d = backup_dir()
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, stat.S_IRWXU)
    ts = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%S.%fZ")
    label = str(path).strip("/").replace("/", "__")
    target = d / f"{label}.{ts}.enc"
    token = _fernet(storage).encrypt(data)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(token)
    os.chmod(target, stat.S_IRUSR | stat.S_IWUSR)
    on_disk = target.read_bytes()
    if _fernet(storage).decrypt(on_disk) != data:
        raise RuntimeError(f"backup of {path} does not decrypt to the original")
    if values.found(on_disk.decode("ascii", errors="replace")) or shape_kinds(
        on_disk.decode("ascii", errors="replace")
    ):
        raise RuntimeError(f"backup of {path} holds a plaintext value")
    return target


def restore_backup(backup: Path, dest: Path, storage) -> None:
    """Write the decrypted backup back to ``dest`` (atomic, mode kept)."""
    data = _fernet(storage).decrypt(backup.read_bytes())
    _atomic_write(dest, data, expect_mtime=None)


# ── plan ────────────────────────────────────────────────────────────────────

@dataclass
class Change:
    where: str
    action: str  # wrap | remove-rule | ref
    names: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"where": self.where, "action": self.action, "names": self.names}


@dataclass
class FilePlan:
    path: str
    before: int = 0
    after: Optional[int] = None
    changes: list[Change] = field(default_factory=list)
    new_keys: list[str] = field(default_factory=list)  # NAMES only
    unresolved: list[str] = field(default_factory=list)  # key paths
    backup: Optional[str] = None
    applied: bool = False
    error: Optional[str] = None

    def as_dict(self) -> dict:
        return {
            "path": self.path, "before": self.before, "after": self.after,
            "changes": [c.as_dict() for c in self.changes], "new_keys": self.new_keys,
            "unresolved": self.unresolved, "backup": self.backup,
            "applied": self.applied, "error": self.error,
        }


class _Namer:
    """Picks keyring NAMES for values that are not in the keyring yet. The
    same value gets the same name across every file of one run."""

    def __init__(self, existing: set[str], values: ValueSet):
        self.existing = set(existing)
        self.values = values
        self.by_value: dict[str, str] = {}
        self.pending: dict[str, str] = {}  # name -> value (in memory only)

    def name_for(self, value: str, preferred: str, scope: str) -> str:
        known = self.values.name_of(value)
        if known:
            return known
        if value in self.by_value:
            return self.by_value[value]
        cand = preferred
        if cand in self.existing:
            cand = f"mcp/{scope}/{preferred}"
        i = 2
        base = cand
        while cand in self.existing:
            cand = f"{base}-{i}"
            i += 1
        self.existing.add(cand)
        self.by_value[value] = cand
        self.pending[cand] = value
        return cand


def _var_for(name: str, taken: set[str]) -> str:
    var = re.sub(r"[^A-Za-z0-9_]", "_", name).upper().strip("_") or "SECRET"
    if var[0].isdigit():
        var = "S_" + var
    base, i = var, 2
    while var in taken:
        var = f"{base}_{i}"
        i += 1
    taken.add(var)
    return var


def _secret_spans(text: str, values: ValueSet) -> list[tuple[str, Optional[str], Optional[str]]]:
    """``(value, keyring_name|None, kind|None)`` for each secret inside ``text``."""
    out: list[tuple[str, Optional[str], Optional[str]]] = []
    if values._rx is not None:
        for m in values._rx.finditer(text):
            out.append((m.group(0), values.names[m.group(0)], None))
    if out:
        return out
    from okuro.cli.guard_content import (
        _JWT_RX,
        _SECRET_PREFIX_RX,
        _URL_CREDENTIAL_RX,
        _is_real_url_password,
    )

    for rx, kind in ((_SECRET_PREFIX_RX, "vendor key"), (_JWT_RX, "jwt")):
        for m in rx.finditer(text):
            out.append((m.group(0), None, kind))
    for m in _URL_CREDENTIAL_RX.finditer(text):
        if _is_real_url_password(m.group("user"), m.group("pw")):
            out.append((m.group(0), None, "url credential"))
    return out


def _plan_stdio(server: str, entry: dict, values: ValueSet, namer: _Namer):
    """``(new_entry, names)`` or ``(None, [])`` when nothing to move."""
    from okuro.keyring.mcp_wrap import SecretArg, is_wrapped, wrap_stdio, wrapped_parts

    env = entry.get("env") or {}
    taken: set[str] = set(env) | (set(wrapped_parts(entry)[0]) if is_wrapped(entry) else set())
    secret_env: dict[str, str] = {}
    names: list[str] = []
    for var, val in env.items():
        if not isinstance(val, str):
            continue
        name = values.name_of(val)
        if not name and (values.found(val) or shape_kinds(val) or secret_named_literal(var, val)):
            name = namer.name_for(val, var, server)
        if name:
            secret_env[var] = name
            names.append(name)
    from okuro.keyring.leak_scan import flag_secrets

    args = list(entry.get("args") or [])
    flagged = flag_secrets(args) if not is_wrapped(entry) else {}
    secret_args: list[SecretArg] = []
    for i, arg in enumerate(args):
        if not isinstance(arg, str):
            continue
        spans = _secret_spans(arg, values)
        if len({s[0] for s in spans}) > 1:
            raise ValueError(f"{server}: argument {i} holds more than one secret")
        flag_name = flagged[i][1] if i in flagged else None
        if not spans and i in flagged:
            spans = [(flagged[i][0], values.name_of(flagged[i][0]), "secret-named flag")]
        if spans:
            value, name, _kind = spans[0]
            if not name:
                preferred = (re.sub(r"[^A-Za-z0-9]+", "_", flag_name).strip("_").upper()
                             if flag_name else f"{server.upper()}_ARG{i}")
                name = namer.name_for(value, preferred, server)
            secret_args.append(SecretArg(i, value, _var_for(name, taken), name))
            names.append(name)
    if not secret_env and not secret_args:
        return None, []
    return wrap_stdio(entry, secret_env, secret_args), sorted(set(names))


def _iter_server_maps(obj: Any, path: tuple = ()):
    """Yield ``(path, servers_dict)`` for every mcpServers / mcp_servers map."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("mcpServers", "mcp_servers") and isinstance(v, dict):
                yield path + (k,), v
            else:
                yield from _iter_server_maps(v, path + (str(k),))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _iter_server_maps(v, path + (str(i),))


def _plan_servers(obj: Any, values: ValueSet, namer: _Namer, plan: FilePlan, set_entry) -> None:
    from okuro.keyring.mcp_wrap import without_separator

    for spath, servers in list(_iter_server_maps(obj)):
        for server, entry in list(servers.items()):
            if not isinstance(entry, dict) or "command" not in entry:
                continue
            fixed = without_separator(entry)
            if fixed is not None:
                set_entry(servers, server, entry, fixed)
                entry = fixed
                plan.changes.append(Change(".".join(spath + (server,)), "unseparate", []))
            new, names = _plan_stdio(server, dict(entry), values, namer)
            if new is not None:
                set_entry(servers, server, entry, new)
                plan.changes.append(Change(".".join(spath + (server,)), "wrap", names))


def _plan_permissions(obj: Any, values: ValueSet, plan: FilePlan) -> None:
    perms = obj.get("permissions") if isinstance(obj, dict) else None
    if not isinstance(perms, dict):
        return
    for lst in _PERMISSION_LISTS:
        rules = perms.get(lst)
        if not isinstance(rules, list):
            continue
        keep = []
        for i, rule in enumerate(rules):
            hit = isinstance(rule, str) and (values.found(rule) or shape_kinds(rule))
            if hit:
                names = sorted(values.found(rule)) if isinstance(rule, str) else []
                plan.changes.append(Change(f"permissions.{lst}.{i}", "remove-rule", names))
            else:
                keep.append(rule)
        if len(keep) != len(rules):
            perms[lst] = keep


# ── file formats ────────────────────────────────────────────────────────────

def _json_text(obj: Any, original: str) -> str:
    """Serialise ``obj`` in the style ``original`` was written in: the indent,
    the trailing newline, and ``ensure_ascii`` (Claude Code writes raw UTF-8,
    okuro's own writers escape) — picked by which one reproduces the
    unmodified original byte for byte."""
    m = re.search(r'\n( +)"', original)
    indent = len(m.group(1)) if m else 2
    nl = "\n" if original.endswith("\n") else ""
    ensure_ascii = False
    try:
        before = json.loads(original)
        for ea in (False, True):
            if json.dumps(before, indent=indent, ensure_ascii=ea) + nl == original:
                ensure_ascii = ea
                break
    except ValueError:
        pass
    return json.dumps(obj, indent=indent, ensure_ascii=ensure_ascii) + nl


def _migrate_json(text: str, values: ValueSet, namer: _Namer, plan: FilePlan) -> str:
    obj = json.loads(text) if text.strip() else {}

    def set_entry(servers, name, _old, new):
        servers[name] = new

    _plan_servers(obj, values, namer, plan, set_entry)
    _plan_permissions(obj, values, plan)
    return _json_text(obj, text) if plan.changes else text


def _migrate_toml(text: str, values: ValueSet, namer: _Namer, plan: FilePlan) -> str:
    import tomlkit

    doc = tomlkit.parse(text)

    def set_entry(servers, name, _old, new):
        if "mcp_servers" not in doc or name not in doc["mcp_servers"]:
            raise ValueError(f"mcp_servers.{name} is not a top-level codex table")
        table = doc["mcp_servers"][name]
        table["command"] = new["command"]
        table["args"] = new["args"]
        if new.get("env"):
            env = tomlkit.inline_table()
            env.update(new["env"])
            table["env"] = env
        elif "env" in table:
            del table["env"]

    from okuro.keyring.mcp_wrap import without_separator

    plain = doc.unwrap()
    for spath, servers in list(_iter_server_maps(plain)):
        for server, entry in list(servers.items()):
            if not isinstance(entry, dict) or "command" not in entry:
                continue
            fixed = without_separator(entry)
            if fixed is not None:
                set_entry(servers, server, entry, fixed)
                entry = fixed
                plan.changes.append(Change(".".join(spath + (server,)), "unseparate", []))
            new, names = _plan_stdio(server, dict(entry), values, namer)
            if new is not None:
                set_entry(servers, server, entry, new)
                plan.changes.append(Change(".".join(spath + (server,)), "wrap", names))
    return tomlkit.dumps(doc) if plan.changes else text


def _migrate_yaml(text: str, values: ValueSet, namer: _Namer, plan: FilePlan) -> str:
    """okuro config.yaml: TEXT edit of reference-capable leaves only."""
    import yaml

    from okuro.keyring.leak_scan import walk_structured

    obj = yaml.safe_load(text) or {}
    out = text
    for key_path, leaf in walk_structured(obj):
        if not isinstance(leaf, str):
            continue
        dotted = ".".join(key_path)
        if dotted not in REF_CAPABLE_YAML_PATHS:
            continue
        name = values.name_of(leaf)
        if not name and (shape_kinds(leaf) or secret_named_literal(key_path[-1], leaf)):
            name = namer.name_for(leaf, key_path[-1], "okuro-config")
        if not name:
            continue
        key = re.escape(key_path[-1])
        rx = re.compile(rf"(?m)^(?P<lead>\s*{key}\s*:\s*)(?P<q>['\"]?){re.escape(leaf)}(?P=q)\s*$")
        new, n = rx.subn(lambda m: f"{m.group('lead')}'secret:{name}'", out)
        if n != 1:
            plan.unresolved.append(dotted)
            continue
        out = new
        plan.changes.append(Change(dotted, "ref", [name]))
    if out != text:
        check = yaml.safe_load(out)
        for c in plan.changes:
            cur = check
            for part in c.where.split("."):
                cur = cur[part]
            if cur != f"secret:{c.names[0]}":
                raise RuntimeError(f"yaml edit of {c.where} did not parse back")
    return out


# ── write ───────────────────────────────────────────────────────────────────

def _atomic_write(path: Path, data: bytes, *, expect_mtime: Optional[float]) -> None:
    st = path.stat() if path.exists() else None
    if expect_mtime is not None and st is not None and st.st_mtime != expect_mtime:
        raise ConcurrentChange(f"{path} changed while it was being migrated")
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, stat.S_IMODE(st.st_mode) if st else 0o600)
        if expect_mtime is not None and path.exists() and path.stat().st_mtime != expect_mtime:
            raise ConcurrentChange(f"{path} changed while it was being migrated")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class ConcurrentChange(RuntimeError):
    """The file changed between read and replace (a client rewrote it)."""


def _plan_text(path: Path, text: str, values: ValueSet, namer: _Namer, plan: FilePlan) -> str:
    suffix = path.suffix.lower()
    if suffix == ".toml":
        return _migrate_toml(text, values, namer, plan)
    if suffix in (".yaml", ".yml"):
        return _migrate_yaml(text, values, namer, plan)
    return _migrate_json(text, values, namer, plan)


def migrate_file(path: Path, values: ValueSet, namer: _Namer, storage, *,
                 apply: bool, attempts: int = 8) -> FilePlan:
    """Plan (and with ``apply`` perform) the migration of one config file.

    A live client (Claude Code rewrites ~/.claude.json many times a minute
    while sessions run) can change the file between read and replace. The
    replace is refused then and the whole read -> plan -> backup -> replace
    cycle repeats on the fresh bytes, so the encrypted backup is always of the
    exact version that was replaced and no client write is lost.
    """
    plan = FilePlan(str(path))
    if not path.exists():
        plan.error = "absent"
        return plan
    before = scan_config(path, values)
    plan.before = len(before)
    if not before and not _has_separator(path):
        plan.after = 0
        return plan
    for attempt in range(attempts):
        plan.changes, plan.unresolved, plan.new_keys = [], [], []
        data = path.read_bytes()
        mtime = path.stat().st_mtime
        text = data.decode("utf-8")
        try:
            new_text = _plan_text(path, text, values, namer, plan)
        except Exception as exc:  # noqa: BLE001 — report, never half-edit
            plan.error = f"{type(exc).__name__}: {exc}"
            return plan
        plan.new_keys = sorted({n for c in plan.changes for n in c.names if n in namer.pending})
        # What the edit leaves behind = unresolved (re-scan the NEW text).
        plan.unresolved = sorted(set(plan.unresolved) | set(_residue(path, new_text, values)))
        if not apply or new_text == text:
            return plan
        if path.stat().st_mtime != mtime:
            continue
        backup = backup_encrypted(path, data, storage, values)
        for name in plan.new_keys:
            if storage.get_key(name) != namer.pending[name]:
                storage.add_key(name, namer.pending[name])
        try:
            _atomic_write(path, new_text.encode("utf-8"), expect_mtime=mtime)
        except ConcurrentChange:
            plan.error = f"retried: changed during attempt {attempt + 1}"
            continue
        plan.backup = str(backup)
        plan.applied = True
        plan.error = None
        plan.after = len(scan_config(path, ValueSet.from_keyring(storage)))
        return plan
    plan.error = f"gave up: {path} kept changing ({attempts} attempts)"
    return plan


def _has_separator(path: Path) -> bool:
    """A wrapped MCP entry still written with the old `--` separator."""
    from okuro.keyring.leak_scan import load_config
    from okuro.keyring.mcp_wrap import without_separator

    try:
        obj = load_config(path)
    except Exception:  # noqa: BLE001
        return False
    return any(
        isinstance(e, dict) and without_separator(e) is not None
        for _p, servers in _iter_server_maps(obj) for e in servers.values()
    )


def _residue(path: Path, new_text: str, values: ValueSet) -> list[str]:
    """Key paths of the NEW text that still hold a value — in memory."""
    from okuro.keyring.leak_scan import scan_config_text

    return [f.where for f in scan_config_text(new_text, path.suffix, values, str(path))]


def migrate(paths: list[Path], *, apply: bool, storage=None) -> list[FilePlan]:
    if storage is None:
        from okuro.keyring.storage import KeyringStorage

        storage = KeyringStorage()
    values = ValueSet.from_keyring(storage)
    namer = _Namer(set(storage.list_keys()), values)
    plans = [migrate_file(p, values, namer, storage, apply=apply) for p in paths]
    return plans


__all__ = [
    "Change",
    "FilePlan",
    "REF_CAPABLE_YAML_PATHS",
    "backup_dir",
    "backup_encrypted",
    "default_targets",
    "migrate",
    "migrate_file",
    "restore_backup",
]
