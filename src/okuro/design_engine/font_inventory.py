# <!-- AGENT_HEADER
# role: code
# purpose: The fonts this machine can render, as ONE list — the design rail, the
#          engine API and agents (sysinfo_fonts) all read it. Groups each family
#          (yours / system / other scripts), measures real weights (variable
#          fonts included), finds a family regardless of case, rescans when a
#          font folder changes, and reports byte-identical duplicate files.
# index: dirs | scan | families | find | duplicates | summary
# AGENT_HEADER_END -->
"""The fonts this machine can render — one answer for every reader.

THE OWNER'S CHOICE OF 2026-11-25 ("C"): agents and the UI read the same font
list, so nobody hand-rolls `fc-list | grep | head` again. That pipe is what
declared an installed font missing: the cut kept five lines of the wrong family.

WHAT THE OLD SCANNER GOT WRONG, MEASURED THE SAME DAY:
  * it kept ONE line per file, and fontconfig lists every named weight of a
    variable font as its own line for the same file — so `Inter Variable`
    (nine weights, 100–900) showed as one;
  * it matched a family name exactly — "Spinwerad" did not find `spinwerad`,
    while fontconfig itself matches it;
  * it read the list once per process (`lru_cache`), so a font installed after
    the start stayed invisible until a restart;
  * it sorted uppercase before lowercase, so `spinwerad` landed 264th of 266.

THE GROUPS ARE WHAT MAKES 266 ENTRIES READABLE. 210 of them are system fonts
for other scripts (Noto Arabic, Thai, Lao…) that cannot set German; a builder
browses the 56 that can and finds the rest by search.

  yours   a file under the user's own font folders — what he installed
  system  a system font that can set German (fontconfig `:lang=de`)
  other   a system font that cannot

This is I/O, deliberately outside `resolve` and `emit`, which stay pure
functions of a brand.
"""
from __future__ import annotations

import hashlib
import logging
import os
import subprocess
import threading
from pathlib import Path

from . import growth

logger = logging.getLogger("okuro.design_engine.font_inventory")

GROUPS: tuple[str, ...] = ("yours", "system", "other")
"""Display order: the fonts he chose, then the ones that can set his text."""

COVERAGE_LANG = "de"
"""A family is in `system` when it can set German. One language, stated."""

SYSTEM_FONT_DIRS: tuple[Path, ...] = (Path("/usr/share/fonts"), Path("/usr/local/share/fonts"))


def user_font_dirs() -> tuple[Path, ...]:
    """Where fonts the user installs land (GNOME Fonts uses the first)."""
    data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return (data_home / "fonts", Path.home() / ".fonts")


def _is_user_file(path: str) -> bool:
    return any(path.startswith(str(d) + os.sep) for d in user_font_dirs())


# ---------------------------------------------------------------------------
# The scan
# ---------------------------------------------------------------------------


def _fc_list(*args: str) -> str:
    try:
        return subprocess.run(
            ["fc-list", *args], capture_output=True, text=True, timeout=20, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:  # pragma: no cover - host dependent
        logger.warning("fc-list unavailable, font list is empty: %s", exc)
        return ""


def _is_slanted(style: str) -> bool:
    s = style.lower()
    return "italic" in s or "oblique" in s


def _faces_of_file(path: str, style: str) -> tuple[dict[str, int], bool]:
    """A file's upright faces as descriptor -> CSS weight, and whether it varies.

    A VARIABLE font is read from its own `fvar` table: every named instance with
    its `wght` coordinate. A static font is one face: fontconfig's style name and
    the file's OS/2 usWeightClass — fontconfig's own weight scale is not CSS.
    """
    try:
        from fontTools.ttLib import TTFont  # type: ignore
    except ImportError:  # pragma: no cover - fontTools ships with okuro
        return {}, False
    try:
        with TTFont(path, lazy=True, fontNumber=0) as font:
            fvar = font.get("fvar")
            if fvar is not None and any(a.axisTag == "wght" for a in fvar.axes):
                faces: dict[str, int] = {}
                names = font["name"]
                for inst in fvar.instances:
                    name = names.getDebugName(inst.subfamilyNameID) or ""
                    weight = inst.coordinates.get("wght")
                    if name and weight and not _is_slanted(name):
                        faces.setdefault(name, int(round(weight)))
                if faces:
                    return faces, True
            os2 = font.get("OS/2")
            weight = int(getattr(os2, "usWeightClass", 0) or 0)
    except Exception:  # pragma: no cover - a broken font file
        return {}, False
    return ({style: weight} if weight else {}), False


def _scan() -> list[dict]:
    covered = set(_fc_list(f":lang={COVERAGE_LANG}", "--format", "%{file}\n").split("\n"))
    out = _fc_list("--format", "%{family[0]}|%{style[0]}|%{file}\n")

    families: dict[str, dict] = {}
    seen_files: set[str] = set()
    for line in out.splitlines():
        parts = line.split("|")
        if len(parts) != 3:
            continue
        family, style, path = (p.strip() for p in parts)
        if not family or _is_slanted(style):
            continue
        if not path.lower().endswith((".ttf", ".otf")):
            continue
        # ONE READ PER FILE. A variable font appears once per named weight with
        # the same path; its file is read once, all its weights at once.
        if path in seen_files:
            continue
        seen_files.add(path)
        faces, variable = _faces_of_file(path, style)
        if not faces:
            continue
        entry = families.setdefault(
            family,
            {"faces": {}, "face_files": {}, "files": [], "variable": False, "yours": False, "latin": False},
        )
        for descriptor, weight in faces.items():
            # A duplicate descriptor across two files is the same fatness range;
            # keep the first measurement rather than letting file order decide.
            entry["faces"].setdefault(descriptor, weight)
            # WHICH FILE DRAWS THAT FACE, by the same first-wins rule, so the
            # server can hand a client the exact file it renders with
            # (`font_serving`). A variable font names one file for every weight.
            entry["face_files"].setdefault(descriptor, path)
        entry["files"].append(path)
        entry["variable"] = entry["variable"] or variable
        entry["yours"] = entry["yours"] or _is_user_file(path)
        entry["latin"] = entry["latin"] or path in covered

    rows = []
    for family, e in families.items():
        faces = dict(sorted(e["faces"].items(), key=lambda kv: kv[1]))
        group = "yours" if e["yours"] else ("system" if e["latin"] else "other")
        rows.append(
            {
                "family": family,
                "faces": faces,
                "quad": list(growth.weight_quad(faces) or ()),
                "group": group,
                "latin": e["latin"],
                "variable": e["variable"],
                "files": sorted(e["files"]),
                "face_files": {d: e["face_files"][d] for d in faces},
            }
        )
    # Case-insensitive A→Z: `spinwerad` sorts among the s, not after `Unifont`.
    rows.sort(key=lambda r: (r["family"].casefold(), r["family"]))
    return rows


# ---------------------------------------------------------------------------
# The cached list, refreshed when a font folder changes
# ---------------------------------------------------------------------------

_lock = threading.Lock()
_cache: tuple[tuple, list[dict]] | None = None


def _signature() -> tuple:
    """Modification times of every font folder and its direct subfolders.

    Installing a font writes into one of these, which moves its mtime — so a
    font added while okuro runs is seen on the next read, with no restart. Cheap:
    a few dozen `stat` calls, no file is opened.
    """
    sig = []
    for root in (*user_font_dirs(), *SYSTEM_FONT_DIRS):
        try:
            sig.append((str(root), root.stat().st_mtime_ns))
            with os.scandir(root) as it:
                for entry in it:
                    if entry.is_dir(follow_symlinks=False):
                        sig.append((entry.path, entry.stat().st_mtime_ns))
        except OSError:
            continue
    return tuple(sorted(sig))


def families(rescan: bool = False) -> list[dict]:
    """Every font family this machine can render, grouped, with real weights."""
    global _cache
    sig = _signature()
    with _lock:
        if rescan or _cache is None or _cache[0] != sig:
            _cache = (sig, _scan())
        return _cache[1]


def find(name: str | None) -> dict | None:
    """One family by name, ignoring case — the way fontconfig itself matches."""
    if not name:
        return None
    key = name.strip().casefold()
    return next((f for f in families() if f["family"].casefold() == key), None)


def duplicates() -> list[dict]:
    """Byte-identical font files in the user's own folders.

    GNOME Fonts installs a file whose name already exists as `<n><name>` (e.g.
    `3GeistMono-Black.ttf`), so a re-install leaves copies that double up in
    every font menu. Only the user's folders are hashed: that is where the
    copies come from, and the system folders hold hundreds of large files.
    """
    by_hash: dict[str, list[str]] = {}
    for root in user_font_dirs():
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if path.suffix.lower() not in (".ttf", ".otf") or not path.is_file():
                continue
            try:
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError:
                continue
            by_hash.setdefault(digest, []).append(str(path))
    return [
        {"sha256": digest[:16], "files": paths}
        for digest, paths in sorted(by_hash.items(), key=lambda kv: kv[1][0])
        if len(paths) > 1
    ]


def summary(family: str | None = None, group: str | None = None, rescan: bool = False) -> dict:
    """What an agent asks: how many fonts per group, a named family, duplicates.

    The answer is never truncated: `families` lists every name in the asked
    group, so absence in it is real absence.
    """
    rows = families(rescan=rescan)
    out: dict = {"counts": {g: sum(1 for r in rows if r["group"] == g) for g in GROUPS}}
    if family is not None:
        found = find(family)
        out["family"] = found
        if found is None:
            out["note"] = (
                f"no installed family named {family!r} (case ignored). Fonts installed "
                f"in {user_font_dirs()[0]} are seen on the next read, no restart needed."
            )
    else:
        chosen = [r for r in rows if group is None or r["group"] == group]
        out["families"] = [
            {"family": r["family"], "group": r["group"], "weights": len(r["faces"]),
             "variable": r["variable"]}
            for r in chosen
        ]
    out["duplicates"] = duplicates()
    return out
