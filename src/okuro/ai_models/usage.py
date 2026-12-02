# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: WHO USES AN ENGINE, AND WHEN IT WAS LAST USED — the two facts the
#          Abilities page needs for "Used by …", the removal warning ("Chat and
#          Morning brief use this."), the Details column "Last used", the ranked
#          cleanup and the optional 90-day auto-remove. Read-only.
# index:
#   FEATURES                       (feature -> ability, and how its engines resolve)
#   def last_used                  (engine id -> last real use, from GPU leases + Made recipes)
#   def history_since              (how far back the use record reaches)
#   def feature_engines            (feature -> the engine ids it runs on today)
#   def used_by                    (engine id -> the features that would notice its removal)
#   def ability_users              (ability id -> the features that use the ability)
#   def uses_line                  ("Chat and Morning brief use this.")
# AGENT_HEADER_END -->
"""Usage facts for engines, from records okuro already writes.

**Last used.** Two records, both written by okuro while it works:

* the GPU lease log (``inference.db`` ``leases`` + ``lease_meta``): every text,
  vision, picture, clip and voice run takes a lease. The lease names the
  engine (``model_id`` = the engine id for text/vision engines, ``caller`` =
  ``comfy:<weights file>`` for picture/clip runs, ``tts_qwen`` for the Qwen
  voice). Engine TESTS take leases too (``caller`` ``activation`` or
  ``qualify:*``); those are not use and never count.
* the recipe of every Made item (``meta.recipe.engine`` + ``made_at``).

Engines that run without a lease and without Make (the CPU voice and speech
engines) have no record: their last use is unknown (``None``), never "never".

**Used by.** Features that run on an ability, each with the code path that
picks its engine today (cited per entry). An engine is "used by" a feature
only when that path resolves to it, so removing an idle Write engine does not
warn about Chat.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from pathlib import Path
from typing import Callable, Iterable, Optional

log = logging.getLogger("okuro.ai_models.usage")

#: Lease callers that are engine TESTS, not use.
_TEST_CALLERS = ("activation",)
_TEST_PREFIXES = ("qualify:",)

#: The Qwen voice takes its lease under this model id (peer/delivery/tts_qwen.py).
_LEASE_MODEL_ENGINE = {"qwen3-tts-customvoice": "tts:qwen"}


# --- Last used --------------------------------------------------------------

def _inference_db() -> Optional[Path]:
    try:
        from okuro.inference.broker import _default_db_path

        p = _default_db_path()
        return p if p.is_file() else None
    except Exception:  # noqa: BLE001
        return None


def _lease_rows(db_path: Optional[Path]) -> list[tuple]:
    """``(model_id, caller, last_ts)`` for every lease, newest use per lease —
    plus one row per model and caller family the ledger retention folded out
    (``lease_use_summary``, broker.prune_ledger), so a prune changes nothing here."""
    if db_path is None:
        return []
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
        try:
            rows = con.execute(
                "SELECT l.model_id, l.caller, "
                "MAX(l.created_at, COALESCE(m.last_used, 0), COALESCE(m.ended_at, 0)) "
                "FROM leases l LEFT JOIN lease_meta m ON m.lease_id = l.lease_id"
            ).fetchall()
            try:
                rows += con.execute(
                    "SELECT model_id, caller, last_at FROM lease_use_summary").fetchall()
            except sqlite3.OperationalError:      # a ledger never pruned: no summary yet
                pass
            return rows
        finally:
            con.close()
    except sqlite3.Error as exc:
        log.debug("lease log unreadable: %s", exc)
        return []


def _is_test(caller: str) -> bool:
    c = caller or ""
    return c in _TEST_CALLERS or c.startswith(_TEST_PREFIXES)


def _weights_index(engines: Iterable[dict]) -> dict[str, str]:
    """weights file name -> engine id, for ``comfy:<file>`` lease callers."""
    out: dict[str, str] = {}
    for e in engines:
        for name in e.get("file_names") or []:
            out.setdefault(name, e["id"])
    return out


def _recipe_uses() -> list[tuple[str, str]]:
    """``(engine_id, made_at_iso)`` from Made recipes."""
    try:
        from okuro.assets import store

        rows = store.get_db().fetchall(
            "SELECT json_extract(meta, '$.recipe.engine') AS engine, "
            "MAX(json_extract(meta, '$.recipe.made_at')) AS at FROM assets "
            "WHERE json_extract(meta, '$.recipe.engine') IS NOT NULL GROUP BY 1")
        return [(r["engine"], r["at"]) for r in rows if r["engine"] and r["at"]]
    except Exception as exc:  # noqa: BLE001 — no store: no recipe record
        log.debug("recipes unreadable: %s", exc)
        return []


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _parse_iso(s: str) -> Optional[float]:
    from datetime import datetime

    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def last_used(engines: Iterable[dict], *, leases: Optional[list[tuple]] = None,
              recipes: Optional[list[tuple[str, str]]] = None) -> dict[str, str]:
    """engine id -> ISO UTC of its last real use. Absent = no record of a use.

    ``engines`` are ability-map engine rows plus ``file_names`` (the weight
    file names, to match picture/clip leases). ``leases`` / ``recipes`` are
    injectable for tests.
    """
    rows = list(engines)
    ids = {e["id"] for e in rows}
    by_file = _weights_index(rows)
    leases = _lease_rows(_inference_db()) if leases is None else leases
    recipes = _recipe_uses() if recipes is None else recipes
    best: dict[str, float] = {}

    def _bump(eid: Optional[str], ts: Optional[float]) -> None:
        if eid in ids and ts:
            best[eid] = max(best.get(eid, 0.0), float(ts))

    for model_id, caller, ts in leases:
        if _is_test(caller):
            continue
        if model_id in ids:
            _bump(model_id, ts)
        elif model_id in _LEASE_MODEL_ENGINE:
            _bump(_LEASE_MODEL_ENGINE[model_id], ts)
        elif (caller or "").startswith("comfy:"):
            _bump(by_file.get(caller.split(":", 1)[1]), ts)
    for eid, at in recipes:
        _bump(eid, _parse_iso(at))
    return {k: _iso(v) for k, v in best.items()}


def history_since(*, leases: Optional[list[tuple]] = None) -> Optional[str]:
    """ISO UTC of the oldest use record — how far back "unused for N days" can
    be proven. None when there is no record at all."""
    if leases is None:
        db = _inference_db()
        if db is None:
            return None
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2.0)
            try:
                row = con.execute("SELECT MIN(created_at) FROM leases").fetchone()
                try:     # what the ledger retention folded out still counts (broker.prune_ledger)
                    folded = con.execute("SELECT MIN(first_at) FROM lease_use_summary").fetchone()
                except sqlite3.OperationalError:
                    folded = None
                if folded and folded[0] and (not row or not row[0] or folded[0] < row[0]):
                    row = folded
            finally:
                con.close()
        except sqlite3.Error:
            return None
        return _iso(row[0]) if row and row[0] else None
    ts = [r[2] for r in leases if r[2]]
    return _iso(min(ts)) if ts else None


# --- Used by -------------------------------------------------------------------

def _chat_write_engines() -> set[str]:
    """Write engines the chat picker can reach today.

    bridge/local_models.py: the local provider serves the activated text
    engines its tier map names (tier_map, P5_TIER_PIN). okuro-ai-abilities p5
    reworks that picker; this reads whatever tier_map returns at the time.
    """
    from okuro.bridge.local_models import activated_models, tier_map

    return {v for v in tier_map(activated_models()).values() if v}


def _voice_engines() -> set[str]:
    """The voice the morning brief, podcasts and read-aloud use now:
    peer/delivery/tts.active_engine(); Kokoro is every path's fallback."""
    from okuro.peer.delivery import tts

    return {f"tts:{tts.active_engine()}", "tts:kokoro"}


def _listen_engines() -> set[str]:
    """Dictation (chat) and voice notes post to /api/stt (web/app.py), which
    runs faster-whisper."""
    return {"stt:faster-whisper"}


#: feature -> (ability, engine resolver). Code paths:
#:   Chat (write)      pages/chat -> bridge local provider
#:   Chat (speak)      hooks/use-read-aloud -> /api/voice/tts/speak
#:   Chat (listen)     lib/dictation -> /api/stt
#:   Morning brief     daemon task morning-brief -> morning_brief_audio -> tts.active_engine()
#:   Podcasts          peer/delivery/channels/podcast -> tts.synth
#:   Voice notes       pages/notes -> lib/dictation -> /api/stt
FEATURES: tuple[tuple[str, str, Callable[[], set[str]]], ...] = (
    ("Chat", "write", _chat_write_engines),
    ("Chat", "speak", _voice_engines),
    ("Chat", "listen", _listen_engines),
    ("Morning brief", "speak", _voice_engines),
    ("Podcasts", "speak", _voice_engines),
    ("Voice notes", "listen", _listen_engines),
)


def feature_engines(features=FEATURES) -> list[tuple[str, str, set[str]]]:
    """``(feature, ability, engine ids)`` — a resolver that fails resolves to
    nothing (and is logged), it never blocks the page."""
    out = []
    for name, ability, resolve in features:
        try:
            engines = set(resolve())
        except Exception as exc:  # noqa: BLE001
            log.debug("%s engines unresolved: %s", name, exc)
            engines = set()
        out.append((name, ability, engines))
    return out


def _unique(names: Iterable[str]) -> list[str]:
    seen: list[str] = []
    for n in names:
        if n not in seen:
            seen.append(n)
    return seen


def used_by(engine_id: str, resolved: Optional[list] = None) -> list[str]:
    """Features whose engine path resolves to ``engine_id`` today."""
    resolved = feature_engines() if resolved is None else resolved
    return _unique(n for n, _a, ids in resolved if engine_id in ids)


def ability_users(ability: str, resolved: Optional[list] = None) -> list[str]:
    """Features that use ``ability`` ("Used by Chat, Morning brief")."""
    resolved = feature_engines() if resolved is None else resolved
    return _unique(n for n, a, _ids in resolved if a == ability)


def uses_line(features: list[str]) -> Optional[str]:
    """"Chat and Morning brief use this." — None when nothing does."""
    if not features:
        return None
    if len(features) == 1:
        return f"{features[0]} uses this."
    return f"{', '.join(features[:-1])} and {features[-1]} use this."


__all__ = ["FEATURES", "ability_users", "feature_engines", "history_since", "last_used",
           "used_by", "uses_line"]
