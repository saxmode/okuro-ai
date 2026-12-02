# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The ALARM of the secret hygiene model — a nightly read-only sweep of
#   every transcript / session / log store (okuro's own, Claude Code, Codex,
#   Antigravity) for any keyring value, plus a planted canary key. A hit is
#   ONE owner-notice item (okuro.notify.owner, urgent: pushed at once) with key
#   NAMES and store names only; a clean sweep closes it.
# index: CANARY_NAME | ensure_canary | Store | default_stores | scan_store |
#   sweep | notice_for | NOTICE_KEYS | alarm_task
# AGENT_HEADER_END -->
"""Nightly secret-leak alarm (owner model d40558f6).

The value set is every keyring secret (the redaction seam's filter: >= 8
chars, not plain config) — and therefore also ``OKURO_LEAK_CANARY``, a random
value created once by this task and never printed, read or used. Nothing
legitimate ever holds the canary, so a canary hit means something dumped the
vault wholesale.

What is scanned (read-only, nothing is ever rewritten here — ``okuro secret
scrub --apply`` is the remedy):

* okuro's DB + file stores — through ``okuro.keyring.scrub.run`` in dry-run
  when that module is installed (it pages the 11 GB DB safely); without it
  the DB is reported as NOT scanned (partial), never as clean;
* ``~/.claude/projects`` — Claude Code session files;
* ``~/.codex`` sessions, history, logs and sqlite stores;
* Antigravity: ``~/.gemini/antigravity-cli`` and ``~/.gemini/antigravity``
  conversations, brain, logs, history (protobuf / sqlite: raw-byte search).

The report and the push carry key NAMES, store names and counts. Never a
value, prefix, length or hash.
"""

from __future__ import annotations

import os
import secrets as secrets_mod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

CANARY_NAME = "OKURO_LEAK_CANARY"

#: Text files are scanned line-free as whole text; anything else as raw bytes.
_TEXT_SUFFIXES = frozenset({".jsonl", ".json", ".txt", ".log", ".md", ".yaml", ".yml", ".toml"})
_SKIP_DIRS = frozenset({"node_modules", ".venv", "__pycache__", "bin", "builtin", "updater",
                        "cache", "packages", "plugins", "browser", "computer-use", "node_repl",
                        "generated_images", "antigravity-browser-profile"})
_MAX_FILE = 512 * 1024 * 1024
_CHUNK = 4 * 1024 * 1024


def ensure_canary(storage) -> bool:
    """Create the canary once. Returns True when it was created now."""
    if storage.get_key(CANARY_NAME) is not None:
        return False
    storage.add_key(CANARY_NAME, "okc_" + secrets_mod.token_urlsafe(32))
    return True


@dataclass
class Store:
    name: str
    roots: list[Path]
    min_age_s: float = 0.0  # files newer than this are still being written


@dataclass
class StoreResult:
    name: str
    files: int = 0
    hit_files: int = 0
    names: set[str] = field(default_factory=set)
    errors: list[str] = field(default_factory=list)
    scanned: bool = True
    note: str = ""

    def as_dict(self) -> dict:
        return {"store": self.name, "files": self.files, "hit_files": self.hit_files,
                "names": sorted(self.names), "errors": self.errors[:5],
                "scanned": self.scanned, "note": self.note}


def default_stores(home: Optional[Path] = None) -> list[Store]:
    from okuro.keyring.storage import real_user_home

    h = home or real_user_home()
    return [
        Store("claude-projects", [h / ".claude" / "projects"]),
        Store("codex", [h / ".codex" / "sessions", h / ".codex" / "archived_sessions",
                        h / ".codex" / "history.jsonl", h / ".codex" / "log",
                        h / ".codex" / "logs_2.sqlite", h / ".codex" / "memories",
                        h / ".codex" / "memories_1.sqlite"]),
        Store("antigravity", [h / ".gemini" / "antigravity-cli" / "conversations",
                              h / ".gemini" / "antigravity-cli" / "brain",
                              h / ".gemini" / "antigravity-cli" / "log",
                              h / ".gemini" / "antigravity-cli" / "history.jsonl",
                              h / ".gemini" / "antigravity-cli" / "conversation_summaries.db",
                              h / ".gemini" / "antigravity" / "conversations",
                              h / ".gemini" / "antigravity" / "brain",
                              h / ".gemini" / "tmp", h / ".gemini" / "history"]),
    ]


def _iter_files(roots: Iterable[Path]) -> Iterable[Path]:
    for root in roots:
        if root.is_file() and not root.is_symlink():
            yield root
        elif root.is_dir():
            for dirpath, dirnames, files in os.walk(root):
                dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
                for f in files:
                    p = Path(dirpath) / f
                    if not p.is_symlink():
                        yield p


def _byte_forms(values) -> list[tuple[bytes, str]]:
    """``(value bytes, name)`` — UTF-8 of every value form, longest first."""
    return sorted(((v.encode("utf-8"), n) for v, n in values.names.items()),
                  key=lambda p: len(p[0]), reverse=True)


def scan_file(path: Path, forms: list[tuple[bytes, str]]) -> set[str]:
    """NAMES of every value inside ``path`` (raw bytes, chunked with overlap)."""
    if not forms:
        return set()
    longest = max(len(b) for b, _ in forms)
    found: set[str] = set()
    try:
        if path.stat().st_size > _MAX_FILE:
            return set()
        with open(path, "rb") as fh:
            tail = b""
            while True:
                chunk = fh.read(_CHUNK)
                if not chunk:
                    break
                buf = tail + chunk
                for b, n in forms:
                    if n not in found and b in buf:
                        found.add(n)
                tail = buf[-(longest - 1):] if longest > 1 else b""
    except OSError:
        raise
    return found


def scan_store(store: Store, values, *, now: Optional[float] = None) -> StoreResult:
    import time

    res = StoreResult(store.name)
    forms = _byte_forms(values)
    t = time.time() if now is None else now
    for p in _iter_files(store.roots):
        try:
            if store.min_age_s and t - p.stat().st_mtime < store.min_age_s:
                continue
            res.files += 1
            names = scan_file(p, forms)
        except OSError as exc:
            res.errors.append(f"{p.name}: {type(exc).__name__}")
            continue
        if names:
            res.hit_files += 1
            res.names |= names
    return res


def scan_okuro_stores(values, scrub_run: Optional[Callable] = None) -> list[StoreResult]:
    """okuro's DB + file stores via the scrub module, dry-run."""
    if scrub_run is None:
        try:
            from okuro.keyring import scrub as _scrub  # noqa: F401 — optional module
        except ImportError:
            return [StoreResult("okuro", scanned=False,
                                note="okuro.keyring.scrub not installed — DB stores NOT scanned")]
        scrub_run = _scrub.run
    report = scrub_run(apply=False, okuro_stores=True, claude_projects=False, residue=True)
    out: dict[str, StoreResult] = {}
    for hit in getattr(report, "hits", []):
        r = out.setdefault(f"okuro:{hit.store}", StoreResult(f"okuro:{hit.store}"))
        r.hit_files += 1
        r.names |= set(hit.names)
    residue = getattr(report, "residue", {}) or {}
    if residue:
        r = out.setdefault("okuro:residue", StoreResult("okuro:residue"))
        r.hit_files += sum(int(v) for v in residue.values())
        r.note = "values found outside the scrubbed stores (names not tracked there)"
    if not out:
        out["okuro"] = StoreResult("okuro")
    return list(out.values())


@dataclass
class SweepReport:
    secrets: int
    canary_created: bool
    stores: list[StoreResult]

    @property
    def hit_names(self) -> set[str]:
        return set().union(*(s.names for s in self.stores)) if self.stores else set()

    @property
    def hit_stores(self) -> list[str]:
        return [s.name for s in self.stores if s.hit_files]

    @property
    def canary_hit(self) -> bool:
        return CANARY_NAME in self.hit_names

    def as_dict(self) -> dict:
        return {"secrets": self.secrets, "canary_created": self.canary_created,
                "canary_hit": self.canary_hit, "hit_names": sorted(self.hit_names),
                "hit_stores": self.hit_stores, "stores": [s.as_dict() for s in self.stores]}


def sweep(*, storage=None, stores: Optional[list[Store]] = None, okuro: bool = True,
          scrub_run: Optional[Callable] = None) -> SweepReport:
    from okuro.keyring.leak_scan import ValueSet

    if storage is None:
        from okuro.keyring.storage import KeyringStorage

        storage = KeyringStorage()
    created = ensure_canary(storage)
    values = ValueSet.from_keyring(storage)
    results: list[StoreResult] = []
    if okuro:
        try:
            results.extend(scan_okuro_stores(values, scrub_run))
        except Exception as exc:  # noqa: BLE001 — one store must not hide the others
            results.append(StoreResult("okuro", scanned=False, note=f"scan failed: {type(exc).__name__}"))
    for st in (stores if stores is not None else default_stores()):
        results.append(scan_store(st, values))
    return SweepReport(values.size, created, results)


def notice_for(report: SweepReport, *, test: bool = False):
    """The push for a sweep with hits — names and stores only, fixed template.
    The action names okuro's Keyring settings (where a key is replaced); the
    clean-up of the session files is desk work until okuro has a button for
    it (phase 3: "Scrub now")."""
    from okuro.notify import URGENT, Notice
    from okuro.notify.templates import KEYRING_PAGE

    names = sorted(report.hit_names)
    canary = report.canary_hit
    headline = ("Secret vault dump detected — leak canary found" if canary
                else f"Secret values found in {len(report.hit_stores)} session store(s)")
    details = (f"Keys: {', '.join(names)}\nStores: {', '.join(report.hit_stores)}\n"
               "No value is shown here. The session files keep the old values until they "
               "are cleaned up at the desk.")
    return Notice(
        headline=headline,
        action="Replace the listed keys in okuro's Keyring settings.",
        severity=URGENT,
        source="secret-leak-alarm",
        dedupe_key=NOTICE_KEYS[1] if canary else NOTICE_KEYS[0],
        details=details,
        link=KEYRING_PAGE,
        test=test,
        why=("Anyone who can read those files can use the keys, so they count as leaked "
             "until they are replaced."),
    )


#: ONE item per problem: values found in session stores, or the canary (the
#: vault dumped wholesale — a different, louder problem). A newly leaked key
#: updates the open item; the next clean sweep closes both.
NOTICE_KEYS = ("secret-leak-alarm:values", "secret-leak-alarm:canary")


def _send(notice) -> list:
    from okuro.notify.owner import notify_owner

    return notify_owner(notice)["rows"]


def _all_clear() -> None:
    from okuro.notify.owner import resolve

    for key in NOTICE_KEYS:
        try:
            resolve(key)
        except Exception:  # noqa: BLE001 — no table yet: nothing open
            continue


def alarm_task(*, sender: Optional[Callable] = None, **kw) -> dict:
    """Daemon entry (job outcome convention b42a383e).

    ok -> dict with counts (the owner's item opened, or updated, when
          anything was found; a clean sweep closes it);
    skipped -> the vault could not be read (nothing to compare against);
    partial -> some stores could not be scanned; failed -> the push failed.
    """
    from okuro.system.job_status import JobPartial, JobSkipped

    try:
        report = sweep(**kw)
    except (ValueError, OSError) as exc:  # locked / unreadable vault
        raise JobSkipped(f"keyring unreadable ({type(exc).__name__}) — no values to look for")
    if report.secrets == 0:
        raise JobSkipped("keyring holds no secret values — nothing to look for")
    result = report.as_dict()
    if report.hit_names:
        rows = (sender or _send)(notice_for(report))
        result["push"] = [{k: r.get(k) for k in ("channel", "status")} for r in rows]
        if not any(r.get("status") in ("sent", "suppressed", "held") for r in rows):
            raise RuntimeError("leak found but the push was not delivered: "
                               + ", ".join(str(r.get("status")) for r in rows))
    elif sender is None and not [s for s in report.stores if not s.scanned or s.errors]:
        _all_clear()   # every store read, nothing found: the leak is gone
    unscanned = [s for s in report.stores if not s.scanned or s.errors]
    if unscanned:
        raise JobPartial(
            "not scanned: " + "; ".join(f"{s.name} ({s.note or 'read errors'})" for s in unscanned),
            done=len(report.stores) - len(unscanned), failed=len(unscanned),
        )
    return result


__all__ = [
    "CANARY_NAME",
    "NOTICE_KEYS",
    "Store",
    "StoreResult",
    "SweepReport",
    "alarm_task",
    "default_stores",
    "ensure_canary",
    "notice_for",
    "scan_file",
    "scan_store",
    "sweep",
]
