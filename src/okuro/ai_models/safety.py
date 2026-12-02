# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Pre-adopt code-safety scan for a freshly pulled model unit (soft gate).
# index: imports | constants | def scan_unit | def persist_unit_safety
# AGENT_HEADER_END -->
"""Pre-adopt code-safety scan for a freshly pulled model unit.

THE RISK (supply-chain report, okuro-produce): a downloaded model can carry
executable code. The lever is the FILE FORMAT, not the publisher:

  - pickle (``.bin .pt .pth .ckpt .pkl``) runs code on load BY DESIGN — its
    opcodes call ``os.system`` / ``exec`` during deserialization, before the
    model is ever "used".
  - safetensors and gguf carry no Python code path — raw tensors + a header.
    (gguf weights are data-only; its residual risk is a *parser* bug in
    llama.cpp, which is a loader-currency problem, not a file scan.)

So this scan FLAGS any pickle file, runs picklescan on it when available, and
QUARANTINES one whose imports picklescan calls dangerous. It is SOFT and
owner-overridable: it never blocks a pull (DP01/DP09, charter "usable first,
safe second, no overworked gates"). It writes a verdict the Try card shows and
the owner decides on.

HONEST LIMIT, carried in the verdict's reasons: picklescan is a blocklist —
it catches known-dangerous imports and misses novel payloads. A clean scan is
necessary, not sufficient. safetensors/gguf reduce but do not eliminate risk.
Backdoors / data-poisoning (valid weights that misbehave on a trigger) are a
different, unsolved class and are out of scope here.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

#: Formats that execute code when deserialized.
PICKLE_EXTS = {".bin", ".pt", ".pth", ".ckpt", ".pkl", ".pickle"}
#: Formats with no Python code path (data only).
DATA_EXTS = {".safetensors", ".gguf", ".onnx", ".npz", ".npy"}
#: Cap the per-unit scan so a repo of hundreds of shards cannot stall a pull.
MAX_PICKLE_FILES = 64

# Verdict levels, worst last.
_CLEAN, _FLAGGED, _QUARANTINED = "clean", "flagged", "quarantined"

try:  # optional dependency — absence degrades to "flagged, unscanned", never an error
    from picklescan.scanner import scan_file_path as _scan_file_path
    _HAVE_PICKLESCAN = True
except Exception:  # noqa: BLE001
    _HAVE_PICKLESCAN = False


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def scan_unit(store_path: Path, rel_path: str, *,
              max_pickle_files: int = MAX_PICKLE_FILES) -> dict:
    """Scan ONE unit (a file or a directory under ``store_path``) for
    embedded-code risk. Returns the verdict dict persisted as ``model_units.safety``:

        {level, reasons[], pickle_files[], findings[], scanner, scanned_at}

    ``level`` is ``clean`` (no pickle files), ``flagged`` (pickle present but
    no dangerous import found, or picklescan unavailable), or ``quarantined``
    (picklescan found a dangerous import). It never raises on a bad file — an
    unreadable pickle becomes a ``flagged`` finding, because "cannot prove it
    safe" is not "safe".
    """
    target = Path(store_path) / rel_path
    try:
        if target.is_file():
            files = [target]
        else:
            files = sorted(p for p in target.rglob("*") if p.is_file())
    except OSError as exc:
        return {"level": _FLAGGED, "reasons": [f"could not read the unit path: {exc}"],
                "pickle_files": [], "findings": [], "scanner": None, "scanned_at": _now()}

    def rel(p: Path) -> str:
        try:
            return str(p.relative_to(target if target.is_dir() else target.parent))
        except ValueError:
            return p.name

    pickles = [p for p in files if p.suffix.lower() in PICKLE_EXTS]
    has_safetensors = any(p.suffix.lower() == ".safetensors" for p in files)

    if not pickles:
        return {"level": _CLEAN,
                "reasons": ["no pickle-format files — weights are data-only "
                            "(safetensors/gguf); no code runs on load"],
                "pickle_files": [], "findings": [], "scanner": None, "scanned_at": _now()}

    reasons: list[str] = []
    findings: list[dict] = []
    level = _FLAGGED

    if not _HAVE_PICKLESCAN:
        reasons.append(f"{len(pickles)} pickle-format file(s) present and picklescan is "
                       "not installed — cannot scan; pickle can run code on load")
    else:
        worst_dangerous = False
        worst_suspicious = False
        for p in pickles[:max_pickle_files]:
            try:
                res = _scan_file_path(str(p))
            except Exception as exc:  # noqa: BLE001 — a scan error is itself a reason to flag
                worst_suspicious = True
                findings.append({"file": rel(p), "scan_error": str(exc)})
                continue
            dangerous = sorted({f"{g.module}.{g.name}" for g in res.globals
                                if getattr(g.safety, "name", "") == "Dangerous"})
            suspicious = sorted({f"{g.module}.{g.name}" for g in res.globals
                                 if getattr(g.safety, "name", "") == "Suspicious"})
            if getattr(res, "scan_err", False):
                worst_suspicious = True
                findings.append({"file": rel(p), "scan_error": "picklescan reported a read error"})
            if dangerous:
                worst_dangerous = True
                findings.append({"file": rel(p), "dangerous": dangerous})
            elif suspicious:
                worst_suspicious = True
                findings.append({"file": rel(p), "suspicious": suspicious})
        if worst_dangerous:
            level = _QUARANTINED
            reasons.append("picklescan found a DANGEROUS import in a pickle file — "
                           "treat as a hostile executable until you have checked it")
        elif worst_suspicious:
            level = _FLAGGED
            reasons.append("picklescan found a suspicious import or could not fully read a "
                           "pickle file — review before loading")
        else:
            level = _FLAGGED
            reasons.append(f"{len(pickles)} pickle-format file(s) scanned clean, but pickle "
                           "can run code on load and picklescan only catches known-bad imports")

    if has_safetensors:
        reasons.append("a safetensors sibling is present — prefer it and skip the pickle")

    return {"level": level, "reasons": reasons,
            "pickle_files": [rel(p) for p in pickles],
            "findings": findings,
            "scanner": "picklescan" if _HAVE_PICKLESCAN else None,
            "scanned_at": _now()}


def persist_unit_safety(units: Optional[list[dict]] = None) -> dict:
    """Scan each unit row and write its verdict onto ``model_units.safety``.

    ``units`` are rows carrying at least ``unit_id``, ``store`` and
    ``rel_path`` (what ``units_under`` returns). Idempotent: one scan and one
    UPDATE per unit. One unreadable unit never fails the pull — it is logged
    and skipped. Returns a summary ``{scanned, quarantined, flagged, clean}``.
    """
    from okuro.db import get_db
    from .store_scan import resolve_store

    rows = list(units or [])
    db = get_db()
    summary = {"scanned": 0, "quarantined": 0, "flagged": 0, "clean": 0}
    store_roots: dict[str, Optional[Path]] = {}
    for row in rows:
        try:
            store_name = row["store"]
            if store_name not in store_roots:
                st = resolve_store(store_name)
                store_roots[store_name] = st.path if st else None
            root = store_roots[store_name]
            if root is None:
                continue
            verdict = scan_unit(root, row["rel_path"])
            db.execute("UPDATE model_units SET safety = ? WHERE unit_id = ?",
                       (json.dumps(verdict), row["unit_id"]))
            summary["scanned"] += 1
            summary[verdict["level"]] = summary.get(verdict["level"], 0) + 1
        except Exception as exc:  # noqa: BLE001 — a scan never fails a pull
            log.debug("safety scan failed for %s: %s", row.get("unit_id"), exc)
    return summary
