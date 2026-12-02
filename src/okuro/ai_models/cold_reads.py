# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: MODEL BYTES ON COLD MEDIA — judged by the disk the bytes are on,
#   never by the folder a path sits in. The owner's rule is that nothing runs
#   from the RAID; every earlier check judged "hot or cold" by the store a path
#   was found in (the bundle store is labelled hot although it lives on the
#   RAID) or by the parked ledger (a link nobody wrote down was invisible).
#   This module resolves each path to its real file and asks which DEVICE that
#   file is on. One answer (on_cold_media), used by the daily sweep (scan /
#   refresh → a cached report the health alert reads) and by the engine start
#   (refusal: an engine whose weights are on the RAID fails instead of running).
# index: constants | media (cold_media / on_cold_media) | Finding |
#   consumer_roots | scan (walk, no link followed) | parked matching |
#   refresh / last (cached report) | Refusal / refusal (load-time gate; an
#   opportunistic load is refused without a need mark)
# AGENT_HEADER_END -->
"""Model bytes on cold media, found by where the bytes are.

Measured 2026-11-08, before this module: three model files loaded from the
RAID with no record of it (a ComfyUI text encoder, a bundle's GGUF stored inside
the bundle dir, a decide model's link), and a PARKED model (z-image-turbo) was
still linked from ComfyUI and from its bundle — a job using it ran from the
RAID instead of failing, which is the one thing parking promised. All of them
passed every check, because every check asked which store a path was in.

**Media, not stores.** A declared cold store's root is on some device; any
file whose real path is on that device holds its bytes on cold media — whether
it sits in the cold store, in the bundle store that shares the RAID, or behind
a chain of links. Where a device carries both a hot and a cold store (a one-disk
host), the device cannot tell them apart and the cold store's ROOT decides.
A host with no cold store has no cold media: nothing is ever flagged.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable, Optional

log = logging.getLogger("okuro.ai_models.cold_reads")

#: Smaller files are configs, tokenizers and templates — not what a load reads.
MIN_BYTES = 50_000_000
#: A cached report older than this is not reported as current.
STALE_AFTER_S = 3 * 86400
REPORT_NAME = "cold-reads.json"


# ── media ───────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Media:
    cold_devs: frozenset
    hot_devs: frozenset
    cold_roots: tuple  # real paths of the declared cold stores

    @property
    def any_cold(self) -> bool:
        return bool(self.cold_devs)


def _dev(path) -> Optional[int]:
    try:
        return os.stat(path).st_dev
    except OSError:
        return None


def cold_media(stores: Optional[Iterable] = None) -> Media:
    """Which devices hold cold stores and which hold hot ones (declared stores)."""
    if stores is None:
        from okuro.ai_models.store_scan import configured_stores

        stores = configured_stores()
    cold, hot, roots = set(), set(), []
    for s in stores:
        d = _dev(s.path)
        if d is None:
            continue
        if s.tier == "cold":
            cold.add(d)
            roots.append(os.path.realpath(s.path))
        elif s.tier == "hot":
            hot.add(d)
    return Media(frozenset(cold), frozenset(hot), tuple(roots))


def _under(path: str, roots: Iterable[str]) -> bool:
    return any(path == r or path.startswith(r.rstrip(os.sep) + os.sep) for r in roots)


def on_cold_media(path, media: Optional[Media] = None) -> bool:
    """True when the bytes behind ``path`` (every link followed) are on cold media."""
    media = media or cold_media()
    if not media.any_cold:
        return False
    real = os.path.realpath(path)
    d = _dev(real)
    if d is None or d not in media.cold_devs:
        return False
    if d in media.hot_devs:  # one device carries both: only the cold root decides
        return _under(real, media.cold_roots)
    return True


# ── findings ────────────────────────────────────────────────────────────────
@dataclass
class Finding:
    """One consumer path whose bytes are on cold media."""

    path: str            # where a consumer finds it (the path a loader opens)
    target: str          # the real file / dir behind it
    kind: str            # link (a link to a cold file) · file (a cold file itself) · dir-link
    root: str            # the store / root it was found under
    bytes: Optional[int] = None
    parked: Optional[str] = None  # ledger name when the target is a parked unit's archive copy

    def to_dict(self) -> dict:
        return asdict(self)


def consumer_roots() -> list[tuple[str, Path]]:
    """Every root a loader reads models from: hot stores, okuro's bundle store
    and the read-only observe roots (ComfyUI model dirs, HF caches, docker
    mounts). Cold stores are left out — that is where cold bytes belong."""
    from okuro.ai_models.store_scan import inventory_stores

    out, seen = [], set()
    for s in inventory_stores():
        if s.tier == "cold":
            continue
        real = os.path.realpath(s.path)
        if real in seen or not os.path.isdir(real):
            continue
        seen.add(real)
        out.append((s.name, Path(s.path), real))
    # A root inside another root (an observe root under the hot store) is
    # already walked by it.
    reals = [r for _n, _p, r in out]
    return [(n, p) for n, p, r in out
            if not any(o != r and _under(r, [o]) for o in reals)]


def _walk(root: Path, media: Media, name: str, out: list) -> None:
    """Depth-first over ``root`` without following a link. Links are resolved
    (one realpath each); a regular file is stat'ed only where its directory
    sits on a cold device — so a hot store's hundreds of thousands of files
    cost one directory read each."""
    stack = [str(root)]
    while stack:
        here = stack.pop()
        here_cold = _dev(here) in media.cold_devs
        try:
            entries = list(os.scandir(here))
        except OSError:
            continue
        for e in entries:
            try:
                if e.is_symlink():
                    real = os.path.realpath(e.path)
                    if not on_cold_media(real, media):
                        continue
                    if os.path.isdir(real):
                        out.append(Finding(e.path, real, "dir-link", name))
                    else:
                        size = os.path.getsize(real)
                        if size >= MIN_BYTES:
                            out.append(Finding(e.path, real, "link", name, size))
                elif e.is_dir(follow_symlinks=False):
                    stack.append(e.path)
                elif here_cold and e.is_file(follow_symlinks=False):
                    size = e.stat(follow_symlinks=False).st_size
                    if size >= MIN_BYTES and on_cold_media(e.path, media):
                        out.append(Finding(e.path, os.path.realpath(e.path), "file", name, size))
            except OSError:
                continue


def _mark_parked(findings: list[Finding], media: Media) -> None:
    """Name the parked unit a finding's target belongs to (its archive copy)."""
    try:
        from okuro.ai_models.parked import parked_rows

        rows = parked_rows()
    except Exception as exc:  # noqa: BLE001 — no ledger is a normal host
        log.debug("parked ledger unreadable: %s", exc)
        return
    archives = []
    for r in rows:
        for root in media.cold_roots:
            archives.append((os.path.realpath(os.path.join(root, r["archive_rel"])), r["name"]))
    for f in findings:
        for arch, name in archives:
            if f.target == arch or f.target.startswith(arch.rstrip(os.sep) + os.sep):
                f.parked = name
                break


# ── settings that name a model folder ───────────────────────────────────────
#: Environment variables that choose where a loader reads models from.
MODEL_HOME_ENV = ("HF_HOME", "HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE", "TRANSFORMERS_CACHE",
                  "SENTENCE_TRANSFORMERS_HOME", "TORCH_HOME",
                  "OKURO_QWEN_HF_HOME", "OKURO_MOSS_HF_HOME")
#: A convention key (its last segment) that names a model folder.
_HOME_KEY = re.compile(r"(^|_)(hf_home|hub_cache|cache_dir|models?_(dir|root|path|home)|weights_dir)$")
#: Shell profiles a login or a terminal reads — what every agent CLI inherits.
SHELL_PROFILES = (".bashrc", ".profile", ".bash_profile", ".zshrc", ".zprofile",
                  ".config/fish/config.fish")
_EXPORT = re.compile(r"^\s*(?:export\s+|set\s+-gx\s+)(%s)[=\s]+[\"']?([^\"'\s#;]+)"
                     % "|".join(MODEL_HOME_ENV))


def _convention_homes(tree, prefix: str = "") -> list[tuple[str, str]]:
    out = []
    if isinstance(tree, dict):
        for k, v in tree.items():
            key = f"{prefix}.{k}" if prefix else str(k)
            if isinstance(v, (dict, list)):
                out += _convention_homes(v, key)
            elif isinstance(v, str) and _HOME_KEY.search(str(k)) and v.strip().startswith(("/", "~")):
                out.append((key, v.strip()))
    elif isinstance(tree, list):
        for i, v in enumerate(tree):
            out += _convention_homes(v, f"{prefix}.{i}")
    return out


def configured_homes(*, conventions: Optional[dict] = None, environ: Optional[dict] = None,
                     home: Optional[Path] = None) -> list[tuple[str, str]]:
    """``(where, path)`` for every SETTING that names a model folder: okuro
    conventions (``peer.qwen_hf_home``…), this process's environment, and the
    shell profiles every terminal and agent CLI starts from. Measured
    2026-11-08: the Qwen voice read its model from the RAID through
    ``peer.qwen_hf_home`` and 32 processes carried a RAID ``HF_HOME`` from
    ``~/.bashrc`` — no link in any model folder showed either."""
    if conventions is None:
        try:
            from okuro.yu.conventions import get_conventions

            conventions = get_conventions()
        except Exception:  # noqa: BLE001
            conventions = {}
    environ = os.environ if environ is None else environ
    home = Path.home() if home is None else Path(home)
    out = [(f"okuro setting {k}", v) for k, v in _convention_homes(conventions)]
    out += [(f"environment {k}", environ[k]) for k in MODEL_HOME_ENV if environ.get(k)]
    for rel in SHELL_PROFILES:
        prof = home / rel
        try:
            lines = prof.read_text(errors="replace").splitlines()
        except OSError:
            continue
        for n, line in enumerate(lines, 1):
            m = _EXPORT.match(line)
            if m:
                out.append((f"~/{rel}:{n} {m.group(1)}", m.group(2)))
    return out


def setting_findings(homes: list, media: Media) -> list[Finding]:
    """A setting whose folder resolves onto cold media: everything a loader
    reads through it comes from the RAID."""
    out = []
    for where, raw in homes:
        path = os.path.expanduser(os.path.expandvars(raw))
        if os.path.isdir(path) and on_cold_media(path, media):
            out.append(Finding(raw, os.path.realpath(path), "setting", where))
    return out


def scan(roots: Optional[list] = None, media: Optional[Media] = None,
         settings: Optional[list] = None) -> list[Finding]:
    """Every consumer path — and every setting naming a model folder — whose
    bytes are on cold media, parked units named. ``settings`` defaults to
    :func:`configured_homes` only for the full sweep (``roots`` not given)."""
    media = media or cold_media()
    if not media.any_cold:
        return []
    out: list[Finding] = []
    for name, root in (roots if roots is not None else consumer_roots()):
        _walk(Path(root), media, name, out)
    if settings is None and roots is None:
        settings = configured_homes()
    out += setting_findings(settings or [], media)
    seen, uniq = set(), []
    for f in out:
        key = (f.root, f.path) if f.kind == "setting" else f.path
        if key not in seen:
            seen.add(key)
            uniq.append(f)
    _mark_parked(uniq, media)
    return sorted(uniq, key=lambda f: (f.parked is None, -(f.bytes or 0), f.path))


# ── cached report ───────────────────────────────────────────────────────────
def _report_path() -> Path:
    from okuro.db.engine import okuro_home

    return okuro_home() / "models" / REPORT_NAME


def refresh() -> dict:
    """Sweep now and keep the result for the health alert (a full sweep reads
    every directory of every model root — seconds, so it runs in the daily
    store scan and on demand, never on a health poll)."""
    t0 = time.monotonic()
    findings = scan()
    report = {"at": time.time(), "took_s": round(time.monotonic() - t0, 1),
              "findings": [f.to_dict() for f in findings]}
    path = _report_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(report, indent=1))
    os.replace(tmp, path)
    return report


def last() -> Optional[dict]:
    """The last sweep's report, or None (never swept / unreadable)."""
    try:
        return json.loads(_report_path().read_text())
    except (OSError, ValueError):
        return None


def _gb(n: Optional[int]) -> str:
    return f"{n / 1e9:.1f} GB" if n else "a folder"


def label(f: dict) -> str:
    """What a finding is, in plain words — one wording for the alert and the CLI."""
    if f.get("parked"):
        return f"parked ({f['parked']}), still linked"
    return {"dir-link": "folder link", "setting": f"setting ({f.get('root')})"}.get(
        f.get("kind"), "not parked")


def health_alerts(now: Optional[float] = None) -> list:
    """Causes for okuro.system.health_alerts, from the last sweep. [] when
    healthy, never swept, or the sweep is too old to state as current.

    ONE cause — a loader reads model bytes from the RAID — with each path as a
    symptom: a parked unit still linked (a job runs it from the RAID instead
    of failing) or bytes nobody parked (moved there with no record)."""
    from okuro.system.health_alerts import Alert

    rep = last()
    now = time.time() if now is None else now
    if not rep or now - float(rep.get("at") or 0) > STALE_AFTER_S:
        return []
    found = rep.get("findings") or []
    if not found:
        return []
    items = [f"{label(f)}: {f['path']} → {f['target']} ({_gb(f.get('bytes'))})"
             for f in found]
    parked = sum(1 for f in found if f.get("parked"))
    settings = sum(1 for f in found if f.get("kind") == "setting")
    return [Alert(
        key="model-cold-reads",
        severity="warning",
        title=f"{len(found)} model path(s) load from the RAID",
        fix=("For a parked model: remove the link, so a job that needs it fails and asks "
             "for Bring back. For a setting: point it at a folder on the NVMe. For the "
             "rest: move the file to the NVMe model store. "
             "`okuro models cold-reads` lists them."),
        detail=(f"{parked} parked and still linked, {settings} setting(s), "
                f"{len(found) - parked - settings} other. "
                f"Swept {time.strftime('%Y-%m-%d %H:%M', time.localtime(rep['at']))}."),
        count=len(found),
        items=items[:20],
        href="/system/settings?view=models",
    )]


# ── the load-time gate ──────────────────────────────────────────────────────
def home_refusal(home, *, by: str = "") -> Optional[str]:
    """For a loader that reads its models from a FOLDER chosen by a setting (a
    voice engine's HF_HOME): why it must not start — or None. The folder is
    judged by the weight files in it, links followed."""
    return refusal([home], by=by)


def _load_files(paths: Iterable) -> list[str]:
    """The files a load reads: a file as given, a folder as the weight-sized
    files under it (a folder of links can sit on the RAID while every byte it
    names is on the NVMe — the folder itself says nothing)."""
    out = []
    for p in paths:
        if p is None or not os.path.lexists(p):
            continue
        if os.path.isdir(p):
            for dirpath, _dirs, files in os.walk(p):  # follows no dir link
                for name in files:
                    fp = os.path.join(dirpath, name)
                    try:
                        if os.path.getsize(fp) >= MIN_BYTES:
                            out.append(fp)
                    except OSError:
                        continue
        else:
            out.append(str(p))
    return out


class Refusal(str):
    """A refusal's plain words — a ``str`` — that also names the parked unit
    (``parked``, None when the bytes are on cold media without a ledger row)."""

    parked: Optional[str] = None

    def __new__(cls, text: str, parked: Optional[str] = None):
        obj = super().__new__(cls, text)
        obj.parked = parked
        return obj


def refusal(paths: Iterable, *, by: str = "", media: Optional[Media] = None,
            note_need: bool = True) -> Optional[Refusal]:
    """Why a load must not start — the first file whose bytes are on cold
    media, in plain words — or None. For a parked unit the need is recorded
    (``by`` names the job), so the owner's queue offers Bring back instead of
    the job running it from the RAID.

    ``note_need`` False — a load nobody asked for (an opportunistic pre-load,
    every Studio heartbeat): the refusal stands, but no need is recorded and
    nothing is counted, so the owner's queue never offers Bring back for it."""
    media = media or cold_media()
    if not media.any_cold:
        return None
    for p in _load_files(paths):
        if not on_cold_media(p, media):
            continue
        f = Finding(p, os.path.realpath(p), "link", "load")
        _mark_parked([f], media)
        if f.parked:
            why = Refusal(f"{Path(p).name} is parked on the RAID ({f.parked}) — okuro does "
                          f"not run models from the RAID; bring it back first", f.parked)
            if not note_need:
                return why
            try:
                from okuro.ai_models.parked import mark_needed

                mark_needed(f.parked, by=by, line=why)
            except Exception as exc:  # noqa: BLE001 — the refusal stands either way
                log.debug("need mark for %s failed: %s", f.parked, exc)
            return why
        return Refusal(f"{Path(p).name} loads from the RAID ({f.target}) — okuro does not "
                       f"run models from the RAID; move it to the NVMe model store first")
    return None
