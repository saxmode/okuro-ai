# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The record of what okuro's pulls downloaded into a model store —
#          one small JSON per pull, written where the bytes land
#          (acquire.pull_model), WHATEVER becomes of them: a bundle or none
#          (an embedding / speech-recognition model, a component pulled
#          alone, make_bundle=False, a bundle that failed). Before it, the
#          only record that a folder was okuro's download was a bundle
#          manifest's source.store_path, so a pull without a bundle never
#          moved with the model store (store_move) and nothing said so.
# index: LEDGER | def ledger_dir | def record | def load | def folders | def to_carry
# AGENT_HEADER_END -->
"""What okuro's pulls downloaded, per pull.

Kept in okuro's home (``<okuro home>/model-pulls``) beside okuro.db — this
install's state, backed up with it — NOT in the bundle store: what a bundle
root holds decides where okuro's bundles resolve (``bundle.root_items``),
and a record is not a bundle. One file per pull, written once (no
read-modify-write, no lock): ``store`` and
``store_path`` name the folder the pull downloaded into, ``files`` the paths
of THIS pull's files under it (``acquire._this_pulls_files``). A model store
move (``store_move.Transaction``) carries a recorded folder of the store
being left when every file in it is one okuro's pulls recorded, and re-points
the records; a folder that also holds someone else's files stays, said in
``not_moved``.
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

from okuro.fsutil import data_entries

log = logging.getLogger("okuro.ai_models.pull_records")

#: ``<okuro home>/model-pulls``: one JSON per pull into a model store
LEDGER = "model-pulls"
SCHEMA = "okuro.store-pull/v1"


def ledger_dir(home: Optional[os.PathLike] = None) -> Path:
    from okuro.db.engine import okuro_home

    return Path(home if home is not None else okuro_home()) / LEDGER


def record(dest, files: Iterable[str], *, catalog_id: Optional[str] = None,
           capability: Optional[str] = None, home: Optional[os.PathLike] = None
           ) -> Optional[Path]:
    """Record that a pull downloaded ``files`` (paths under ``dest.path``)
    into ``dest`` (an ``acquire.Destination``). Never raises: the download
    already succeeded — a record that cannot be written is logged."""
    try:
        d = ledger_dir(home)
        d.mkdir(parents=True, exist_ok=True)
        data = {"schema": SCHEMA, "store": dest.store,
                "store_path": os.path.normpath(str(dest.path)), "rel": dest.rel_path,
                "files": sorted({str(f).strip("/") for f in files if str(f).strip("/")}),
                "catalog_id": catalog_id, "capability": capability,
                "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        path = d / f"{uuid.uuid4().hex}.json"
        tmp = d / f".{path.name}.tmp"
        tmp.write_text(json.dumps(data, indent=2))
        os.replace(tmp, path)
        return path
    except Exception as exc:  # noqa: BLE001 — a record never fails a pull
        log.warning("pull of %s into %s not recorded: %s", catalog_id, dest.path, exc)
        return None


def load(home: Optional[os.PathLike] = None) -> list[tuple[Path, dict]]:
    """``(file, record)`` for every readable record. Walked through
    :func:`okuro.fsutil.data_entries`: a dotfile (cortex's
    ``.okuro-index.json`` sidecar) is never a record."""
    out: list[tuple[Path, dict]] = []
    for p in data_entries(ledger_dir(home), suffixes=(".json",)):
        try:
            data = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("schema") == SCHEMA and data.get("store_path"):
            out.append((p, data))
    return out


def folders(home: Optional[os.PathLike] = None) -> dict[str, dict]:
    """``{folder: {"store", "files", "catalog_ids"}}`` — the records merged
    per folder a pull downloaded into (pulls may share one)."""
    out: dict[str, dict] = {}
    for _p, r in load(home):
        sp = os.path.normpath(str(r["store_path"]))
        row = out.setdefault(sp, {"store": r.get("store"), "files": set(), "catalog_ids": []})
        row["files"].update(r.get("files") or [])
        if r.get("catalog_id") and r["catalog_id"] not in row["catalog_ids"]:
            row["catalog_ids"].append(r["catalog_id"])
    return out


def to_carry(store: Optional[str]) -> list[str]:
    """The recorded folders in ``store`` that are still there — what a move
    away from ``store`` would carry (before its per-folder checks)."""
    if not store:
        return []
    return sorted(sp for sp, row in folders().items()
                  if row.get("store") == store and os.path.isdir(sp))


__all__ = ["LEDGER", "SCHEMA", "folders", "ledger_dir", "load", "record", "to_carry"]
