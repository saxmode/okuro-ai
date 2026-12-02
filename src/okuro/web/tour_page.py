# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The guided tour's server side (owner spec 2026-11-17): the tour
#          version this install was last offered (config.yaml
#          tour.last_seen_version, so every window agrees), the install's
#          edition, and the tour's ONE asset folder (script + audio,
#          src/okuro/web/onboarding/) served at /tour/ — outside /api/,
#          because an <audio src> carries no bearer.
# index:
#   ONBOARDING_DIR / TOUR_BASE / SCRIPT_FILE / AUDIO_DIR / CONFIG_SECTION / CONFIG_KEY
#   def last_seen / def mark_seen
#   def previous_version / def _migration_versions   (fresh install or upgrader)
#   def state
#   def asset_path
#   router: GET /api/tour/state · POST /api/tour/seen · GET /tour/{path}
# AGENT_HEADER_END -->
"""The guided tour's server side.

THE ASSET FOLDER (``ONBOARDING_DIR``, ``src/okuro/web/onboarding/`` — owner
decision 2026-11-17) holds the script (``tours.json``) and, once rendered, its
audio (``audio/<tour>/<step-id>.mp3``, an air variant ``<step-id>-air.mp3``:
the path each step's ``audio`` names, relative to the folder). ``GET
/tour/<path>`` serves exactly the files in it — nothing outside, no listing, a
missing file is a 404 (never the SPA's index.html: the player reads a 404 as
"no audio" and shows the caption). Swapping the tour is a file drop.

THE URL BASE IS ``/tour/``, NOT ``/onboarding/``: the SPA owns ``/onboarding``
(the setup wizard), and a backend route under it would answer the wizard's
own address.

The folder ships in the wheel and the release export like any package file.
Its mp3s pass the release ``binaries`` gate only as the script names them
(``release/gates.py`` — referenced, .mp3, size-capped); none is in git yet.

FRESH INSTALL OR UPGRADER is read from evidence the install already keeps,
not from the tour's own record (which a 3.1.1 -> 3.3.0 upgrader never had):
every applied migration row carries the okuro version that applied it
(``db/sqlite.py`` ``_apply_pending`` writes ``okuro.__version__`` into
``_migrations.code_version``; rows from before that column read NULL). An
install whose ledger holds a version OLDER than the running one — or a NULL
row — has run an earlier okuro: an upgrader (``previous_version``). A fresh
install has only the running version's rows.

THE OFFER RECORD lives in ``config.yaml`` under ``tour.last_seen_version``,
written the way ``backup.dir`` and ``ai_models.pull_store`` are (read, change
one key, atomic replace). It only moves FORWARD: a stale window posting an
older version never lowers it, and the same version writes nothing.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from okuro.notify.errors import plain_error

router = APIRouter()

ONBOARDING_DIR = Path(__file__).with_name("onboarding")
TOUR_BASE = "/tour/"
SCRIPT_FILE = "tours.json"
#: Where the rendered mp3s live, inside the folder (``audio/<tour>/<id>.mp3``).
AUDIO_DIR = "audio"
CONFIG_SECTION = "tour"
CONFIG_KEY = "last_seen_version"

#: What the folder serves, by suffix. Anything else in it is not served.
SERVED_TYPES: dict[str, str] = {
    ".json": "application/json",
    ".mp3": "audio/mpeg",
}
_VERSION = re.compile(r"^\d+(\.\d+){0,3}([.+-][0-9A-Za-z.]+)?$")
_NO_CACHE = {"Cache-Control": "no-cache"}


def _config_path() -> Path:
    from okuro.db import engine

    return Path(engine.CONFIG_PATH) if engine.CONFIG_PATH is not None else engine.config_path()


def _parts(version: str) -> list[int]:
    out = []
    for p in re.split(r"[.+-]", version):
        out.append(int(p) if p.isdigit() else 0)
    return out


def _newer(a: str, b: str) -> bool:
    """``a`` is a newer dotted version than ``b``."""
    pa, pb = _parts(a), _parts(b)
    n = max(len(pa), len(pb))
    pa += [0] * (n - len(pa))
    pb += [0] * (n - len(pb))
    return pa > pb


def last_seen() -> Optional[str]:
    """The tour version this install was last offered, or None (never)."""
    import yaml

    path = _config_path()
    if not path.exists():
        return None
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except Exception:  # noqa: BLE001 — an unreadable config reads as "never offered"
        return None
    section = data.get(CONFIG_SECTION) if isinstance(data, dict) else None
    value = section.get(CONFIG_KEY) if isinstance(section, dict) else None
    return str(value) if value else None


def mark_seen(version: str) -> Optional[str]:
    """Record that ``version`` was offered. Forward only; returns the stored value.

    Refuses (ValueError) a version that is not one, and a config.yaml it
    cannot read — a write would replace a file it never understood."""
    import yaml

    version = (version or "").strip()
    if not _VERSION.match(version):
        raise ValueError(f"not a version: {version!r}")
    current = last_seen()
    if current and not _newer(version, current):
        return current
    path = _config_path()
    data: dict = {}
    if path.exists():
        loaded = yaml.safe_load(path.read_text())
        if loaded is not None and not isinstance(loaded, dict):
            raise ValueError("config.yaml is not a mapping; refusing to rewrite it")
        data = loaded or {}
    section = data.get(CONFIG_SECTION)
    data[CONFIG_SECTION] = {**(section if isinstance(section, dict) else {}), CONFIG_KEY: version}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(yaml.safe_dump(data, sort_keys=False))
    os.replace(tmp, path)
    return version


def _edition() -> str:
    try:
        from okuro.ai_models.edition import host_edition

        return host_edition()
    except Exception:  # noqa: BLE001 — a probe failure must not break the tour
        return ""


#: What ``previous_version`` answers for an install whose ledger has only
#: rows from before ``_migrations.code_version`` existed: an earlier okuro,
#: version not recorded.
LEGACY = "legacy"


def previous_version(versions: list[Optional[str]], current: str) -> Optional[str]:
    """The newest okuro version older than ``current`` that applied a
    migration on this install — ``LEGACY`` when only pre-provenance (NULL)
    rows say an earlier okuro ran — or None: only this version has run here
    (a fresh install). Rows from a NEWER version (a downgrade) are not "previous"."""
    older = [v for v in versions if v and _newer(current, v)]
    if older:
        return max(older, key=_parts)
    if any(not v for v in versions):
        return LEGACY
    return None


def _migration_versions() -> list[Optional[str]]:
    """The okuro version on every applied migration row of this install's
    database (``SQLiteDB.migration_health()["code_versions"]``). Unreadable
    reads as no rows — the tour then treats the install as fresh."""
    try:
        from okuro.db import get_db

        health = get_db().migration_health()
        return list((health.get("code_versions") or {}).values())
    except Exception:  # noqa: BLE001 — a probe failure must not break the tour
        return []


def state() -> dict:
    from okuro import __version__

    return {
        "last_seen": last_seen(),
        "previous_version": previous_version(_migration_versions(), __version__),
        "edition": _edition(),
        "base": TOUR_BASE,
        "app_version": __version__,
    }


def asset_path(rel: str, root: Path | None = None) -> Optional[Path]:
    """The file ``rel`` names inside the asset folder, or None.

    Only a served type, only inside the folder (no ``..``, no absolute path,
    no symlink out), only a file."""
    root = (root or ONBOARDING_DIR).resolve()
    rel = (rel or "").strip().lstrip("/")
    if not rel or "\\" in rel or "\x00" in rel:
        return None
    if any(part in ("", ".", "..") for part in rel.split("/")):
        return None
    if Path(rel).suffix.lower() not in SERVED_TYPES:
        return None
    path = (root / rel).resolve()
    try:
        path.relative_to(root)
    except ValueError:
        return None
    return path if path.is_file() else None


class SeenRequest(BaseModel):
    version: str


@router.get("/api/tour/state")
def api_tour_state():
    """The version last offered, the edition, where the tour's files are."""
    return state()


@router.post("/api/tour/seen")
def api_tour_seen(body: SeenRequest, request: Request):
    """Record that this tour version was offered (no window offers it again).

    Not for automation (okuro.sense.attention): an agent walk after an update
    would otherwise use up the owner's one offer of the new tour.
    """
    from okuro.sense.attention import is_automated

    if is_automated(request.headers):
        return state()
    try:
        mark_seen(body.version)
    except ValueError as exc:
        raise plain_error(400, "Couldn't note that the tour was shown", exc, with_reason=True) from exc
    return state()


@router.get("/tour/{path:path}", include_in_schema=False)
def tour_asset(path: str):
    """One file of the tour's asset folder (the script, an mp3)."""
    found = asset_path(path)
    if found is None:
        raise HTTPException(status_code=404, detail="Not Found")
    return FileResponse(found, media_type=SERVED_TYPES[found.suffix.lower()], headers=_NO_CACHE)
