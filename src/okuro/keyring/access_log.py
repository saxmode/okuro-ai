# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Who read which secret, when — an append-only log next to the vault
#   (names and processes, never a value).
# index: LOG_NAME | record | read | _process | _mask
# AGENT_HEADER_END -->
"""The vault's read log — the evidence the 2026-11-12 incident did not have.

"A rotated key was used again a day later" asks one question: WHICH process
read it. Before this log nobody could answer it — ``key_meta.json`` holds
update times only. Every read through ``KeyringStorage.get_key`` (one secret)
or ``get_all_keys`` (``*``, the whole vault — the redaction seam does this)
appends one JSON line to ``access.log`` next to the vault:

    {"ts", "name", "pid", "cmd", "ppid", "parent", "agent"}

``cmd`` / ``parent`` are the reading process and its parent (first 160 chars,
long tokens masked), ``agent`` names the agent-session markers in its
environment. NEVER a value. One line per (secret, process) per 10 minutes, so
a busy service does not flood it; 2 MB, then one rotation (``access.log.1``).
A failure to log never fails the read.

Same-UID code can of course read the vault files without going through
okuro and leave no line — this records okuro-mediated reads (okuro tools,
``okuro keys get``, ``okuro secret run``, scripts using KeyringStorage).
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

LOG_NAME = "access.log"
_MAX_BYTES = 2_000_000
_DEDUPE_S = 600
_AGENT_MARKERS = ("CLAUDECODE", "OKURO_TASK_ID", "CODEX_SANDBOX", "CODEX_HOME",
                  "GEMINI_CLI", "CURSOR_AGENT", "OKURO_PROVIDER")
_LONG_TOKEN = re.compile(r"[A-Za-z0-9_+/=-]{24,}")

_last: dict[tuple[str, str], float] = {}


def _mask(text: str) -> str:
    return _LONG_TOKEN.sub(lambda m: "…" + m.group(0)[-4:], text)


def _cmdline(pid: int) -> str:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return ""
    return _mask(raw.replace(b"\0", b" ").decode("utf-8", "replace").strip())[:160]


def _process() -> dict:
    pid, ppid = os.getpid(), os.getppid()
    return {
        "pid": pid,
        "cmd": _cmdline(pid),
        "ppid": ppid,
        "parent": _cmdline(ppid),
        "agent": [m for m in _AGENT_MARKERS if os.environ.get(m)],
    }


def record(vault_dir: Optional[Path], name: str) -> None:
    """Append one read of ``name`` (``*`` = whole vault). Never raises."""
    if not vault_dir:
        return
    try:
        key = (str(vault_dir), name)
        now = time.monotonic()
        if now - _last.get(key, -_DEDUPE_S - 1) < _DEDUPE_S:
            return
        _last[key] = now
        path = Path(vault_dir) / LOG_NAME
        if path.exists() and path.stat().st_size > _MAX_BYTES:
            os.replace(path, path.with_name(LOG_NAME + ".1"))
        line = json.dumps({"ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                           "name": name, **_process()}, ensure_ascii=False) + "\n"
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)
    except Exception:  # noqa: BLE001 — logging must never break a read
        pass


def read(vault_dir: Path, name: Optional[str] = None, since_hours: Optional[float] = None) -> list[dict]:
    """Logged reads, oldest first (rotated file included)."""
    cutoff = None
    if since_hours is not None:
        cutoff = datetime.now(timezone.utc).timestamp() - since_hours * 3600
    rows: list[dict] = []
    for f in (Path(vault_dir) / (LOG_NAME + ".1"), Path(vault_dir) / LOG_NAME):
        try:
            lines = f.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for ln in lines:
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if name and r.get("name") not in (name, "*"):
                continue
            if cutoff is not None:
                try:
                    ts = datetime.strptime(r["ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                except (KeyError, ValueError):
                    continue
                if ts.timestamp() < cutoff:
                    continue
            rows.append(r)
    return rows


__all__ = ["LOG_NAME", "record", "read"]
