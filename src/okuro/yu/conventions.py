# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: System conventions — static rules for host, GPUs, ports, directories.
# index: imports | def file_signature / def settled (config.yaml as it is on disk) |
#        def get_conventions | def get_convention | def format_conventions_markdown |
#        def reload_conventions
# AGENT_HEADER_END -->
"""System conventions — static rules for host, GPUs, ports, directories.

Loaded from ~/.okuro/config.yaml (under the 'conventions' key) or embedded defaults.
Runtime state (what's actually running) comes from okuro.system, never from here.

**Every process sees config.yaml as it is on disk.** The parsed file is kept
only while its stat signature (:func:`file_signature`: inode, size, mtime and
ctime in ns) is unchanged — one ``os.stat`` per call. A write by ANY process
(the CLI, a durable job in its own systemd unit, a backup restore that keeps
an older mtime, an editor) changes the signature, so the orchestrator and the
daemon read the new file on their next call, with no restart and no message
between processes. A file changed within :data:`_RACY_NS` of being read is
never trusted from the cache (two writes inside one timestamp tick look
alike): it is read again until it has settled.
"""

import os
import time
import yaml
from pathlib import Path

_CONFIG_PATH = Path(os.environ.get("OKURO_CONFIG", "~/.okuro/config.yaml")).expanduser()

#: a file younger than this when read may still change inside the same
#: timestamp tick (coarse kernel clocks): read it again instead of trusting
#: the cache (git's "racy clean" rule)
_RACY_NS = 2_000_000_000

_cache: tuple = (None, None)          # (signature, conventions)


def file_signature(path) -> tuple | None:
    """What identifies the CONTENT of ``path`` without reading it — path,
    inode, size, mtime and ctime in ns — or None when it is not there. Any
    write (in place or by rename, also one that sets an older mtime) changes
    it."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (str(path), st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def settled(sig: tuple | None) -> bool:
    """May a read of the file with signature ``sig`` be cached? Not while it
    changed less than :data:`_RACY_NS` ago."""
    return sig is not None and time.time_ns() - max(sig[3], sig[4]) > _RACY_NS


def _load(path: Path) -> dict:
    try:
        with open(path) as f:
            data = yaml.safe_load(f) or {}
        return data.get("conventions", data if "host" in data else _DEFAULTS)
    except Exception:
        return _DEFAULTS


def get_conventions() -> dict:
    """Conventions from config.yaml as it is on disk now, or the defaults."""
    global _cache
    sig = file_signature(_CONFIG_PATH)
    if sig is None:
        return _DEFAULTS
    cached_sig, conv = _cache
    if sig == cached_sig:
        return conv
    conv = _load(_CONFIG_PATH)
    _cache = (sig if settled(sig) else None, conv)
    return conv


def get_convention(key: str, default=None):
    """Get a single convention value by dot-separated path.

    Examples:
        get_convention("host.domain")     -> "myhost.example"
        get_convention("gpus.0.name")     -> "GPU0"
        get_convention("work_rules.venv") -> "~/.venv/bin/python"
    """
    conv = get_conventions()
    parts = key.split(".")
    current = conv
    for part in parts:
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list):
            try:
                current = current[int(part)]
            except (IndexError, ValueError):
                return default
        else:
            return default
        if current is None:
            return default
    return current


def format_conventions_markdown() -> str:
    """Format conventions as markdown for bootstrap packet."""
    data = get_conventions()
    lines = ["## Conventions"]

    if "host" in data:
        host = data["host"]
        lines.append(f"### Host: {host.get('name', '')} ({host.get('domain', '')})")

    if "gpus" in data:
        lines.append("### GPUs")
        for gpu in data["gpus"]:
            lines.append(
                f"- **{gpu.get('name', '')}** (GPU {gpu.get('id', '')}): "
                f"{gpu.get('hardware', '')} -- {gpu.get('role', '')}"
            )

    if "ports" in data:
        lines.append("### Ports")
        ports = data["ports"]
        for entry in ports.get("ranges", []):
            lines.append(
                f"- **{entry.get('range', '')}**: "
                f"{entry.get('owner', '')} ({entry.get('examples', '')})"
            )
        for entry in ports.get("fixed", []):
            lines.append(f"- **{entry.get('port', '')}**: {entry.get('owner', '')}")

    if "directories" in data:
        lines.append("### Directories")
        dirs = data["directories"]
        if isinstance(dirs, dict):
            for path, purpose in dirs.items():
                lines.append(f"- `{path}`: {purpose}")
        elif isinstance(dirs, list):
            for d in dirs:
                lines.append(f"- `{d.get('path', '')}`: {d.get('purpose', '')}")

    if "work_rules" in data:
        lines.append("### Work Rules")
        for key, val in data["work_rules"].items():
            lines.append(f"- **{key}**: {val}")

    return "\n".join(lines)


def reload_conventions():
    """Forget the parsed file: the next call reads config.yaml again."""
    global _cache
    _cache = (None, None)


#: the lru_cache API callers used before the cache followed the file
get_conventions.cache_clear = reload_conventions  # type: ignore[attr-defined]


# --- Defaults ---
# Minimal defaults for a fresh install. Override via ~/.okuro/config.yaml.

_DEFAULTS = {
    "host": {
        "name": "",
        "domain": "",
        "lan_only": True,
    },
    "gpus": [],
    "ports": {"ranges": [], "fixed": []},
    "directories": {},
    "work_rules": {
        "secrets": "okuro keyring (~/.okuro/keyring/), never .env files",
        "modules": "subprocess (never import cross-project)",
    },
}
