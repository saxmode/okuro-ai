# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The quota history — one row per provider window per poll, plus the
#          last reading per provider (so the overview answers without a
#          network call) and which alert already fired for which window
#          cycle. Its own SQLite file under ~/.okuro/bridge/, bounded by age.
# index:
#   def record        (a poll's readings -> samples + latest)
#   def latest        (the last reading per provider)
#   def samples       (rows in a time window, oldest first)
#   def claim_alert   (True once per provider/window/cycle/level)
#   def prune
# AGENT_HEADER_END -->
"""Quota history store."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional

RETENTION_S = 90 * 24 * 3600.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS quota_samples (
    at        REAL NOT NULL,
    provider  TEXT NOT NULL,
    window    TEXT NOT NULL,
    used_pct  REAL NOT NULL,
    resets_at REAL
);
CREATE INDEX IF NOT EXISTS quota_samples_at ON quota_samples(provider, window, at);
CREATE TABLE IF NOT EXISTS quota_latest (
    provider TEXT PRIMARY KEY,
    at       REAL NOT NULL,
    reading  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS quota_alerts (
    provider  TEXT NOT NULL,
    window    TEXT NOT NULL,
    cycle     INTEGER NOT NULL,
    level     INTEGER NOT NULL,
    at        REAL NOT NULL,
    PRIMARY KEY (provider, window, cycle, level)
);
"""

_lock = threading.Lock()


def default_path() -> Path:
    from okuro.db.engine import okuro_home

    return okuro_home() / "bridge" / "quota.db"


def _connect(path: Optional[Path]) -> sqlite3.Connection:
    path = path or default_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=10)
    con.row_factory = sqlite3.Row
    con.executescript(_SCHEMA)
    return con


def record(readings: list[dict], path: Optional[Path] = None) -> None:
    """Store a poll. A provider that is not ``ok`` keeps its last good
    samples and only replaces ``latest`` (so the page can say why it is
    stale). The same observation twice (codex between runs) adds no sample."""
    with _lock:
        con = _connect(path)
        try:
            with con:
                for r in readings:
                    con.execute("INSERT OR REPLACE INTO quota_latest VALUES (?, ?, ?)",
                                (r["provider"], r["observed_at"], json.dumps(r)))
                    if r.get("state") != "ok":
                        continue
                    for w in r.get("windows") or []:
                        dup = con.execute(
                            "SELECT 1 FROM quota_samples WHERE provider=? AND window=? AND at=?",
                            (r["provider"], w["window"], r["observed_at"])).fetchone()
                        if not dup:
                            con.execute("INSERT INTO quota_samples VALUES (?, ?, ?, ?, ?)",
                                        (r["observed_at"], r["provider"], w["window"],
                                         w["used_pct"], w.get("resets_at")))
        finally:
            con.close()


def latest(path: Optional[Path] = None) -> dict[str, dict]:
    con = _connect(path)
    try:
        return {row["provider"]: json.loads(row["reading"])
                for row in con.execute("SELECT * FROM quota_latest")}
    finally:
        con.close()


def samples(since: float, until: Optional[float] = None, provider: Optional[str] = None,
            path: Optional[Path] = None) -> list[dict]:
    q = "SELECT * FROM quota_samples WHERE at BETWEEN ? AND ?"
    args: list = [since, until if until is not None else time.time() + 1]
    if provider:
        q += " AND provider = ?"
        args.append(provider)
    con = _connect(path)
    try:
        return [dict(r) for r in con.execute(q + " ORDER BY at", args)]
    finally:
        con.close()


def claim_alert(provider: str, window: str, cycle: int, level: int,
                path: Optional[Path] = None) -> bool:
    """True exactly once per (provider, window, reset cycle, level)."""
    with _lock:
        con = _connect(path)
        try:
            with con:
                cur = con.execute("INSERT OR IGNORE INTO quota_alerts VALUES (?, ?, ?, ?, ?)",
                                  (provider, window, cycle, level, time.time()))
                return cur.rowcount == 1
        finally:
            con.close()


def prune(path: Optional[Path] = None, now: Optional[float] = None) -> None:
    cutoff = (now or time.time()) - RETENTION_S
    with _lock:
        con = _connect(path)
        try:
            with con:
                con.execute("DELETE FROM quota_samples WHERE at < ?", (cutoff,))
                con.execute("DELETE FROM quota_alerts WHERE at < ?", (cutoff,))
        finally:
            con.close()
