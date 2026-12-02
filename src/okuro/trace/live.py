# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Live, provider-agnostic tool-call feed — tails every agent CLI's own session log.
# index: imports | ToolCall | LiveSource | JsonlSource | ClaudeSource | CodexSource | AntigravitySource | LiveTail | is_tailed
# AGENT_HEADER_END -->
"""Tail every agent CLI's session log and report each tool call as it happens.

WHY THIS EXISTS. The pulse's call count used to come from okuro's own MCP
telemetry (``usage.jsonl``), which only sees calls to okuro's tools. An agent's
native Bash/Read/Edit — most of what a working agent does — never reached it:
measured 2026-09-23, 22 calls in ten minutes while four agents worked. Every
CLI already writes each tool call to its own log, so this reads those instead.

PROVIDER-AGNOSTIC BY CONSTRUCTION. A provider is one :class:`LiveSource`: where
its live logs are, and how to count tool calls in what was appended since the
last poll. The feed itself never names a provider. The per-line parsing is the
same knowledge the historical ingesters in this package already carry
(``claude_code``, ``codex``, ``antigravity``) — reused, not restated.

STARTS AT THE END. A log that already exists when the tail starts is read from
its current end, so a restart never replays history as a burst of "live" calls.
A log first seen later is read from the start: everything in it is new.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from okuro.sense.providers._instruction_ledger import labels_naming
from okuro.trace import antigravity as _agy
from okuro.trace import claude_code as _claude
from okuro.trace import codex as _codex

log = logging.getLogger(__name__)

# A log untouched this long is not live; it drops out of the poll set.
ACTIVE_WINDOW_S = 600.0
# How often the (comparatively costly) directory walk runs. Polling the
# active set in between is one stat + one short read per file.
RESCAN_S = 10.0


@dataclass(frozen=True)
class ToolCall:
    provider: str
    session: str
    tool: str
    ts: float  # time.time() at detection — one clock for every provider


class LiveSource:
    """One provider's live logs. Subclasses implement :meth:`discover` and :meth:`read_new`."""

    provider: str = ""

    def __init__(self) -> None:
        self._pos: dict[Path, int] = {}
        self._primed = False
        self._last_scan = 0.0

    def discover(self) -> Iterable[Path]:
        raise NotImplementedError

    def read_new(self, path: Path, pos: int) -> tuple[int, list[tuple[str, str]]]:
        """Return (new position, [(session, tool), ...]) for what follows ``pos``."""
        raise NotImplementedError

    def end_of(self, path: Path) -> int:
        """Position that means "nothing read yet is new"."""
        return path.stat().st_size

    def _rescan(self, now: float) -> None:
        live: set[Path] = set()
        for p in self.discover():
            try:
                if now - p.stat().st_mtime > ACTIVE_WINDOW_S:
                    continue
            except OSError:
                continue
            live.add(p)
            if p not in self._pos:
                try:
                    self._pos[p] = self.end_of(p) if not self._primed else 0
                except OSError:
                    continue
        for p in list(self._pos):
            if p not in live:
                del self._pos[p]
        self._primed = True
        self._last_scan = now

    def poll(self, now: float | None = None) -> list[ToolCall]:
        now = time.time() if now is None else now
        if not self._primed or now - self._last_scan >= RESCAN_S:
            self._rescan(now)
        out: list[ToolCall] = []
        for p, pos in list(self._pos.items()):
            try:
                new_pos, calls = self.read_new(p, pos)
            except OSError:
                continue
            except Exception as e:  # a parser must never stop the feed
                log.debug("live tail %s: %s", p, e)
                continue
            self._pos[p] = new_pos
            out.extend(ToolCall(self.provider, s, t, now) for s, t in calls)
        return out


class JsonlSource(LiveSource):
    """A provider whose log is append-only JSON lines."""

    root: Path = Path()

    def discover(self) -> Iterable[Path]:
        if not self.root.exists():
            return []
        return self.root.rglob("*.jsonl")

    def tools_in(self, rec: dict) -> list[str]:
        raise NotImplementedError

    def session_of(self, path: Path, rec: dict) -> str:
        return path.stem

    def read_new(self, path: Path, pos: int) -> tuple[int, list[tuple[str, str]]]:
        size = path.stat().st_size
        if size < pos:  # truncated or replaced
            pos = 0
        if size == pos:
            return pos, []
        calls: list[tuple[str, str]] = []
        with path.open("rb") as fh:
            fh.seek(pos)
            chunk = fh.read(size - pos)
        # Only COMPLETE lines are consumed; a half-written tail waits for the
        # next poll instead of failing to parse and being skipped for good.
        end = chunk.rfind(b"\n")
        if end < 0:
            return pos, []
        for raw in chunk[: end + 1].splitlines():
            if not raw.strip():
                continue
            try:
                rec = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(rec, dict):
                continue
            session = self.session_of(path, rec)
            calls.extend((session, t) for t in self.tools_in(rec))
        return pos + end + 1, calls


class ClaudeSource(JsonlSource):
    """Claude Code: ``tool_use`` items inside ``assistant`` records."""

    provider = _claude.PROVIDER
    root = _claude.TRANSCRIPT_ROOT

    def tools_in(self, rec: dict) -> list[str]:
        if rec.get("type") != "assistant":
            return []
        content = (rec.get("message") or {}).get("content")
        if not isinstance(content, list):
            return []
        return [
            str(it.get("name") or "?")
            for it in content
            if isinstance(it, dict) and it.get("type") == "tool_use"
        ]

    def session_of(self, path: Path, rec: dict) -> str:
        return str(rec.get("sessionId") or path.stem)


class CodexSource(JsonlSource):
    """Codex: ``response_item`` payloads of a call type (``function_call`` + the ingester's table)."""

    provider = _codex.PROVIDER
    root = _codex.TRANSCRIPT_ROOT

    _CALLS = frozenset({"function_call", *_codex._CALL_TYPES})

    def tools_in(self, rec: dict) -> list[str]:
        if rec.get("type") != "response_item":
            return []
        payload = rec.get("payload") or {}
        if not isinstance(payload, dict):
            return []
        ptype = payload.get("type")
        if ptype not in self._CALLS:
            return []
        return [str(payload.get("name") or _codex._CALL_TYPES.get(ptype) or ptype)]


class AntigravitySource(LiveSource):
    """Antigravity (``agy``): one SQLite DB per conversation; tool traffic is a step type.

    The step-type map is the historical ingester's empirical one — a step whose
    type maps to ``tool_result`` is one tool call. The position is the highest
    step ``idx`` already counted, not a byte offset.
    """

    provider = _agy.PROVIDER
    _TOOL_STEPS = tuple(k for k, v in _agy.STEP_TYPES.items() if v == "tool_result")

    def discover(self) -> Iterable[Path]:
        return _agy._conversation_dbs()

    def _mtime(self, path: Path) -> float:
        # A live agy DB is in WAL mode, so the main file's mtime lags; the
        # -wal sidecar is where the writes land.
        best = path.stat().st_mtime
        wal = path.with_name(path.name + "-wal")
        try:
            best = max(best, wal.stat().st_mtime)
        except OSError:
            pass
        return best

    def _rescan(self, now: float) -> None:
        live: set[Path] = set()
        for p in self.discover():
            try:
                if now - self._mtime(p) > ACTIVE_WINDOW_S:
                    continue
            except OSError:
                continue
            live.add(p)
            if p not in self._pos:
                try:
                    self._pos[p] = self.end_of(p) if not self._primed else -1
                except (OSError, sqlite3.Error):
                    continue
        for p in list(self._pos):
            if p not in live:
                del self._pos[p]
        self._primed = True
        self._last_scan = now

    def _connect(self, path: Path) -> sqlite3.Connection:
        return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=0.2)

    def end_of(self, path: Path) -> int:
        con = self._connect(path)
        try:
            row = con.execute("SELECT COALESCE(MAX(idx), -1) FROM steps").fetchone()
            return int(row[0])
        finally:
            con.close()

    def read_new(self, path: Path, pos: int) -> tuple[int, list[tuple[str, str]]]:
        try:
            con = self._connect(path)
        except sqlite3.Error:
            return pos, []
        try:
            rows = con.execute(
                "SELECT idx, step_type FROM steps WHERE idx > ? ORDER BY idx", (pos,)
            ).fetchall()
        except sqlite3.Error:
            return pos, []
        finally:
            con.close()
        if not rows:
            return pos, []
        session = path.stem
        calls = [(session, f"step:{t}") for _, t in rows if t in self._TOOL_STEPS]
        return int(rows[-1][0]), calls


def default_sources() -> list[LiveSource]:
    return [ClaudeSource(), CodexSource(), AntigravitySource()]


class LiveTail:
    """Every registered source, polled as one feed."""

    def __init__(self, sources: list[LiveSource] | None = None) -> None:
        self.sources = default_sources() if sources is None else sources

    def poll(self) -> list[ToolCall]:
        now = time.time()
        out: list[ToolCall] = []
        for src in self.sources:
            try:
                out.extend(src.poll(now))
            except Exception as e:
                log.debug("live source %s failed: %s", src.provider, e)
        return out


# Provider names as other okuro streams spell them (label, alias, adapter and
# program name — the ledger knows each). A stream event from one of these is
# ALSO visible here, so counting it again would double the call.
_TAILED = frozenset().union(
    *(labels_naming(p) for p in (_claude.PROVIDER, _codex.PROVIDER, _agy.PROVIDER))
)


def is_tailed(provider: str | None) -> bool:
    """True when this feed already counts that provider's tool calls."""
    return bool(provider) and str(provider).lower() in _TAILED


__all__ = [
    "ToolCall", "LiveSource", "JsonlSource", "ClaudeSource", "CodexSource",
    "AntigravitySource", "LiveTail", "default_sources", "is_tailed",
    "ACTIVE_WINDOW_S", "RESCAN_S",
]

