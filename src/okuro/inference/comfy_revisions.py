# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: ComfyUI runtime REVISIONS as data (okuro-produce P1). A revision is
#          one ComfyUI home — git ref + resolved commit, its venv's python /
#          torch / CUDA, custom-node packs at commits, status candidate |
#          certified | retired — in table comfy_revisions (migration 225).
#          An update is a NEW revision built beside the old one (a new home,
#          default on the RAID beside okuro's bundle store), never an
#          in-place change; each Recipe pins the revision it was tested on
#          (runtime_pin.comfyui_revision) and its comfy-graph runs go to THAT
#          revision's runtime door. The install okuro already has is adopted
#          as the first (certified) revision on first read; nothing is moved.
#          ONE writer for comfy_revisions.
# index:
#   constants · RevisionError / RevisionConsentRequired · revisions_root
#   packs: packs_on_disk · sync_packs (the record — row + lock — follows the disk)
#   promote (the owner's approval: packs in, cheap check, Recipes re-pinned, emptied
#            revisions retired; dry_run = the report only)
#   store: adopt · ensure_adopted · get · by_home · list_revisions · certify · retire ·
#          pinned_recipes · venv_facts / cuda_of
#   (each revision's capability snapshot — what its runtime reported — lives in
#    its home: inference/comfy_snapshot)
#   the pin: pinned · resolve_pin (fails loudly: unknown / retired) · route
#            (-> the revision's runtimes — the run picks one, comfy.pick_runtime;
#            or None = the unpinned path) · home_for_pin · serves_unpinned
#   runtimes (ONE PER GPU): visible_gpus · runtimes_of (THE reader of the
#             runtime column) · runtime_spec_raw · runtime_raw · runtime_specs
#             (the runtime manager's source) · pick_ports · add_runtimes
#   plan (what a build WOULD fetch — no disk) · consent_nodes (what the owner's
#   answer must name) · build (consent; a new home, a runtime on every GPU)
# AGENT_HEADER_END -->
"""ComfyUI runtime revisions.

**Why.** okuro had ONE ComfyUI home shared by every Recipe and both GPUs and
no way to update it (``comfy_install.install`` clones and builds only what is
missing). A model that needs a newer ComfyUI core was blocked. Here an
update is a new revision beside the old one; old Recipes keep theirs.

**Lifecycle.** ``plan(ref)`` says what a build would download and install
(with sizes where they can be looked up) and touches no disk. ``build(...,
consent=True)`` clones ComfyUI at the ref into a NEW home, builds its venv
(``comfy_install.install``), installs the SOURCE revision's packs at their
commits (``comfy_nodes``), copies the source's ``extra_model_paths.yaml`` as
is (same model folders, no model file moves) and records the lock. It also
gets a runtime on EVERY GPU okuro sees (owner rule 2026-11-01: a version
built for one GPU left the other idle while its model waited): per GPU an
instance of the one ``okuro-comfyui@`` template (``comfy_service``) with its
own ComfyUI database, and a door the runtime manager opens and starts on
demand under a lease (:func:`runtime_specs`). A run pinned to the revision
picks one of them as an unpinned run picks a studio runtime
(``comfy.pick_runtime``). ``add_runtimes`` gives a revision built before that
rule its missing GPUs. ``certify`` / ``retire`` move the status; a Recipe
pinned to a retired revision fails loudly.

**The pin.** ``runtime_pin: {"comfyui_revision": "<name>"}`` on a Recipe.
No such key = exactly the behaviour before (the GPU's studio runtime).
"""

from __future__ import annotations

import json
import logging
import os
import platform
import re
import shutil
import socket
import sys
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

log = logging.getLogger("okuro.inference.comfy_revisions")

CANDIDATE, CERTIFIED, RETIRED = "candidate", "certified", "retired"
STATUSES = (CANDIDATE, CERTIFIED, RETIRED)
#: The Recipe runtime_pin key that names a revision.
PIN_KEY = "comfyui_revision"
#: Where new revision homes go: env, then conventions.comfyui.revisions_root,
#: then ``<bundle store>/../runtimes/comfyui`` (okuro's big files, on RAID here).
ENV_ROOT = "OKURO_COMFYUI_REVISIONS_ROOT"
CONVENTION_ROOT = "comfyui.revisions_root"
NAME_PREFIX = "comfyui-r"
#: RuntimeSpec.source of a revision's runtime (beside gpu.runtimes / data).
SOURCE = "comfyui.revisions"
DEFAULT_VRAM_GB = 10.0
DEFAULT_START_GB = 2.0
DEFAULT_IDLE_UNLOAD_MIN = 10.0
DEFAULT_IDLE_STOP_MIN = 30.0
DEFAULT_START_TIMEOUT_S = 240.0
#: Door ports a revision's runtime is given from; its ComfyUI listens on the
#: door + 100 (the pattern of the config runtimes: 13003 -> 13103).
DOOR_BAND = (13020, 13099)
UPSTREAM_OFFSET = 100
_TORCH_PKGS = ("torch", "torchvision", "torchaudio")
_SHA = re.compile(r"[0-9a-f]{40}")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_HTTP_TIMEOUT_S = 10.0
#: Caps of the plan's size reads (measured 2026-10-21: a PyPI project JSON is
#: 0.70-0.87 MB, ComfyUI's requirements.txt 0.5 KB); more is refused = unknown.
_PLAN_JSON_MAX_BYTES = 8 * 1024 * 1024
_PLAN_TEXT_MAX_BYTES = 1024 * 1024
_PLAN_USER_AGENT = "okuro-comfy-revisions"


class RevisionError(ValueError):
    """A revision request refused (unknown / retired pin, a name or home in
    use, a failed build). A ValueError: Make classes it permanent — a retry
    meets the same refusal."""


class RevisionConsentRequired(RevisionError):
    """A build without the owner's consent."""


def revisions_root(conv: Optional[dict] = None) -> Path:
    """Where a new revision's home is made (``<root>/<name>``)."""
    env = os.environ.get(ENV_ROOT, "").strip()
    if env:
        return Path(env).expanduser()
    try:
        from okuro.inference.gpu_governor import _conv

        cfg = _conv(CONVENTION_ROOT, None, conv)
    except Exception:  # noqa: BLE001 — unreadable config = the default root
        cfg = None
    if cfg:
        return Path(os.path.expanduser(str(cfg)))
    from okuro.ai_models.bundle import bundles_root

    return bundles_root().parent / "runtimes" / "comfyui"


# ---- the store -----------------------------------------------------------------------

def _db(db=None):
    if db is not None:
        return db
    from okuro.db import get_db

    return get_db()


def _row(r) -> Optional[dict]:
    if r is None:
        return None
    out = dict(r)
    for key, empty in (("packs", []), ("lock", {}), ("runtime", None)):
        try:
            out[key] = json.loads(out[key]) if out.get(key) else empty
        except (TypeError, ValueError):
            out[key] = empty
    return out


def _rows(d) -> list[dict]:
    return [_row(r) for r in d.fetchall("SELECT * FROM comfy_revisions ORDER BY rowid")]


def _get_raw(d, name: str) -> Optional[dict]:
    return _row(d.fetchone("SELECT * FROM comfy_revisions WHERE name = ?", (str(name),)))


def _same(a, b) -> bool:
    return os.path.realpath(str(a)) == os.path.realpath(str(b))


#: Two paths name the same home (symlinks resolved).
same_home = _same


def _by_home(d, home) -> Optional[dict]:
    return next((r for r in _rows(d) if _same(r["home"], home)), None)


def by_home(home, *, db=None) -> Optional[dict]:
    """The revision whose home ``home`` is, or None."""
    d = _db(db)
    ensure_adopted(db=d)
    return _by_home(d, home)


def _check_name(name: str) -> None:
    if not _NAME.match(str(name or "")):
        raise RevisionError(f"revision name {name!r}: letters, digits, '_', '.', '-' only "
                            "(it is also its systemd instance name)")


def _next_name(d) -> str:
    nums = [int(m.group(1)) for r in _rows(d)
            if (m := re.fullmatch(re.escape(NAME_PREFIX) + r"(\d+)", r["name"]))]
    return f"{NAME_PREFIX}{max(nums, default=0) + 1}"


def _unknown(name: str) -> str:
    return (f"runtime_pin names no ComfyUI revision {name!r} on this machine — "
            "`okuro comfy revision list` shows the ones it has")


def cuda_of(torch: Optional[str]) -> Optional[str]:
    """The CUDA a torch build was made for, from its local tag
    (``2.14.1+cu130`` -> ``13.0``); None for a CPU or untagged build."""
    m = re.search(r"\+cu(\d{2,})", str(torch or ""))
    if not m:
        return None
    digits = m.group(1)
    return f"{int(digits[:-1])}.{digits[-1]}"


def venv_facts(home: Path, lock: Optional[dict] = None) -> dict:
    """``{python, torch, cuda}`` of a home, read from files (no process is
    started): the venv's ``pyvenv.cfg`` and the lock's torch."""
    from okuro.inference import comfy_install

    python = None
    try:
        for line in (Path(home) / "venv" / "pyvenv.cfg").read_text().splitlines():
            key, _, val = line.partition("=")
            if key.strip() in ("version", "version_info") and val.strip():
                python = ".".join(val.strip().split(".")[:3])
                break
    except OSError:
        pass
    lock = comfy_install.read_lock(home) if lock is None else lock
    torch = str(lock.get("torch") or "") or None
    return {"python": python, "torch": torch, "cuda": cuda_of(torch)}


def _insert(d, rec: dict) -> None:
    d.execute(
        "INSERT INTO comfy_revisions (name, home, ref, git_commit, python, torch, cuda, packs, "
        "lock, runtime, source, status, created_by, certified_at) VALUES "
        "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
        "CASE WHEN ? = 'certified' THEN datetime('now') END)",
        (rec["name"], str(rec["home"]), rec.get("ref"), rec.get("git_commit"), rec.get("python"),
         rec.get("torch"), rec.get("cuda"), json.dumps(rec.get("packs") or []),
         json.dumps(rec.get("lock") or {}),
         json.dumps(rec["runtime"]) if rec.get("runtime") else None, rec.get("source"),
         rec["status"], rec.get("created_by") or None, rec["status"]))


def adopt(home: Path, *, name: Optional[str] = None, status: str = CERTIFIED,
          source: Optional[str] = None, runtime: Optional[dict] = None, db=None,
          created_by: str = "okuro") -> dict:
    """Record an EXISTING ComfyUI home as a revision, from its own files (the
    lock okuro's installer wrote, the venv's pyvenv.cfg). Nothing on disk is
    moved or written."""
    from okuro.inference import comfy_install

    home = Path(home)
    if status not in STATUSES:
        raise RevisionError(f"status {status!r}: one of {', '.join(STATUSES)}")
    if not comfy_install.is_installed(home):
        raise RevisionError(f"no ComfyUI install at {home} (main.py + venv)")
    d = _db(db)
    lock = comfy_install.read_lock(home)
    with d.write():
        hit = _by_home(d, home)
        if hit is not None:
            raise RevisionError(f"{home} is already revision {hit['name']}")
        name = name or _next_name(d)
        _check_name(name)
        if _get_raw(d, name) is not None:
            raise RevisionError(f"a revision named {name!r} already exists")
        _insert(d, {"name": name, "home": home, "ref": lock.get("ref") or None,
                    "git_commit": lock.get("commit") or None, **venv_facts(home, lock),
                    "packs": lock.get("packs") or [], "lock": lock, "runtime": runtime,
                    "source": source, "status": status, "created_by": created_by})
    return _get_raw(d, name)


def ensure_adopted(*, db=None) -> Optional[dict]:
    """The revision of the install okuro has now (``comfy_install.comfy_home``)
    — adopted as the next ``comfyui-r<N>`` (certified: it is what every
    Recipe has been tested on) the first time it is read. None when nothing
    is installed."""
    from okuro.inference import comfy_install

    home = comfy_install.comfy_home()
    if not comfy_install.is_installed(home):
        return None
    d = _db(db)
    hit = _by_home(d, home)
    if hit is not None:
        return hit
    try:
        row = adopt(home, db=d, created_by="okuro (adopted the installed ComfyUI)")
    except RevisionError:
        return _by_home(d, home)          # adopted by another process meanwhile
    log.info("ComfyUI at %s adopted as revision %s", home, row["name"])
    return row


def get(name: str, *, db=None) -> Optional[dict]:
    d = _db(db)
    ensure_adopted(db=d)
    return _get_raw(d, name)


def list_revisions(*, db=None) -> list[dict]:
    d = _db(db)
    ensure_adopted(db=d)
    return _rows(d)


def serves_unpinned(row: dict) -> bool:
    """Is this revision's home the install an UNPINNED run uses (the
    configured ``comfyui.home``, which the studio runtimes run)?"""
    from okuro.inference import comfy_install

    return _same(row["home"], comfy_install.comfy_home())


def certify(name: str, *, db=None) -> dict:
    """candidate -> certified (a Recipe may be pinned to it and go live)."""
    d = _db(db)
    row = get(name, db=d)
    if row is None:
        raise RevisionError(f"no ComfyUI revision {name!r}")
    if row["status"] == RETIRED:
        raise RevisionError(f"{name} is retired — a retired revision is not certified again "
                            "(build a new one)")
    if row["status"] == CANDIDATE:
        with d.write():
            d.execute("UPDATE comfy_revisions SET status = ?, certified_at = datetime('now') "
                      "WHERE name = ? AND status = ?", (CERTIFIED, name, CANDIDATE))
    return _get_raw(d, name)


def pinned_recipes(name: str, *, db=None) -> list[dict]:
    """``[{id, version}]`` of every Recipe version (not retired) pinned to
    ``name`` — what a retire leaves failing."""
    try:
        rows = _db(db).fetchall(
            "SELECT id, version FROM recipes WHERE status != 'retired' AND "
            "(CASE WHEN json_valid(runtime_pin) THEN "
            f"json_extract(runtime_pin, '$.{PIN_KEY}') END) = ? ORDER BY id, version",
            (str(name),))
    except Exception as exc:  # noqa: BLE001 — no recipes table: nothing pinned
        log.debug("pinned recipes unreadable: %s", exc)
        return []
    return [{"id": r["id"], "version": int(r["version"])} for r in rows]


def retire(name: str, *, db=None) -> dict:
    """-> retired: its runtime is no longer handed to the runtime manager and
    a Recipe pinned to it fails loudly. The result names those Recipes
    (``pinned_recipes``). Its home stays on disk. The revision unpinned runs
    use is refused (they would be stranded)."""
    d = _db(db)
    row = get(name, db=d)
    if row is None:
        raise RevisionError(f"no ComfyUI revision {name!r}")
    if serves_unpinned(row):
        raise RevisionError(f"{name} is the install unpinned runs use ({row['home']}, "
                            "conventions.comfyui.home) — point comfyui.home at another "
                            "revision before retiring it")
    if row["status"] != RETIRED:
        with d.write():
            d.execute("UPDATE comfy_revisions SET status = ?, retired_at = datetime('now') "
                      "WHERE name = ?", (RETIRED, name))
    return {**_get_raw(d, name), "pinned_recipes": pinned_recipes(name, db=d)}


# ---- the pin ---------------------------------------------------------------------------

def pinned(runtime_pin) -> Optional[str]:
    """The revision a Recipe's runtime_pin names, or None."""
    if not isinstance(runtime_pin, dict):
        return None
    return str(runtime_pin.get(PIN_KEY) or "").strip() or None


def resolve_pin(runtime_pin, *, db=None) -> Optional[dict]:
    """The revision row a pin names (None: no revision pinned). Raises
    :class:`RevisionError` — loudly, with what to do — for an unknown or a
    retired revision."""
    name = pinned(runtime_pin)
    if name is None:
        return None
    try:
        row = get(name, db=db)
    except Exception as exc:  # noqa: BLE001 — the store must answer a pin
        raise RevisionError(f"runtime_pin names ComfyUI revision {name!r}, but the revision "
                            f"store cannot be read ({exc})") from exc
    if row is None:
        raise RevisionError(_unknown(name))
    if row["status"] == RETIRED:
        raise RevisionError(f"runtime_pin names ComfyUI revision {name!r}, which is retired "
                            f"(since {row.get('retired_at')}) — re-pin the Recipe to a current "
                            "revision (`okuro comfy revision list`)")
    return row


def route(runtime_pin, *, db=None) -> Optional[dict]:
    """Where a run with this pin goes: ``{revision, runtimes}`` = the pinned
    revision's runtimes (one per GPU, in GPU order: ``{name, endpoint, gpu,
    upstream}``, endpoint = its door) — the run picks one
    (``comfy.pick_runtime``); None = go on exactly as an unpinned run (no
    revision pinned, or the pinned one IS the install unpinned runs use).
    Raises :class:`RevisionError` for an unknown / retired revision, and for
    one with no runtime of its own that is not that install."""
    row = resolve_pin(runtime_pin, db=db)
    if row is None:
        return None
    rts = [{"name": rt["name"], "endpoint": f"http://127.0.0.1:{int(rt['door'])}",
            "gpu": rt.get("gpu"), "upstream": f"http://127.0.0.1:{int(rt['port'])}"}
           for rt in runtimes_of(row) if rt.get("door") and rt.get("port")]
    if rts:
        return {"revision": row["name"], "runtimes": rts}
    if serves_unpinned(row):
        return None
    raise RevisionError(f"ComfyUI revision {row['name']!r} has no runtime of its own and is not "
                        "the install unpinned runs use — give it one per GPU with "
                        f"`okuro comfy revision runtimes {row['name']}`")


def home_for_pin(runtime_pin, *, db=None) -> Optional[Path]:
    """The home of the revision a pin names (None: none pinned). Raises like
    :func:`resolve_pin`."""
    row = resolve_pin(runtime_pin, db=db)
    return Path(row["home"]) if row else None


# ---- runtimes: one per GPU ---------------------------------------------------------------

def visible_gpus() -> list:
    """The GPUs okuro sees, in index order (``capability`` — the GPU broker's
    own source). Empty when none is detected."""
    try:
        from okuro.capability import capabilities

        return sorted({int(g["index"]) for g in capabilities().get("gpus") or []})
    except Exception:  # noqa: BLE001 — no detection: no GPU
        log.debug("GPU detection unreadable", exc_info=True)
        return []


def runtimes_of(row: Optional[dict]) -> list:
    """Every runtime of a revision, each with its ``name`` and ``instance`` —
    THE reader of the ``runtime`` column. A revision holds one runtime per GPU
    (a list); a row written before that holds one runtime as a dict, named
    like its revision."""
    raw = (row or {}).get("runtime")
    if not raw:
        return []
    items = [raw] if isinstance(raw, dict) else [r for r in raw if isinstance(r, dict)]
    out = []
    for i, rt in enumerate(items):
        name = rt.get("name") or (row["name"] if i == 0 else f"{row['name']}-gpu{rt.get('gpu')}")
        out.append({**rt, "name": name, "instance": rt.get("instance") or name})
    return out


def runtime_spec_raw(row: dict, rt: Optional[dict] = None) -> dict:
    """One runtime of a revision (default: its first) as a ``gpu.runtimes``
    entry: one instance of the ``okuro-comfyui@`` template, door and upstream
    on loopback, started and stopped by okuro (manage full)."""
    rt = rt if rt is not None else (runtimes_of(row) or [{}])[0]
    name = rt.get("name") or row["name"]
    return {
        "name": name, "backend": "systemd-user",
        "target": f"okuro-comfyui@{rt.get('instance') or name}",
        "gpu": rt.get("gpu"), "upstream": f"http://127.0.0.1:{int(rt['port'])}",
        "health": "/system_stats", "activity": "comfyui",
        "vram_gb": float(rt.get("vram_gb") or DEFAULT_VRAM_GB),
        "start_gb": float(rt.get("start_gb") or DEFAULT_START_GB),
        "idle_unload_min": float(rt.get("idle_unload_min") or DEFAULT_IDLE_UNLOAD_MIN),
        "idle_stop_min": float(rt.get("idle_stop_min") or DEFAULT_IDLE_STOP_MIN),
        "start_timeout_s": DEFAULT_START_TIMEOUT_S,
        "door": {"port": int(rt["door"]), "host": "127.0.0.1"}, "manage": "full",
    }


def runtime_raw(runtime: str, *, db=None) -> Optional[dict]:
    """The ``gpu.runtimes`` entry of the revision runtime named ``runtime``
    (None: no revision has a runtime of that name)."""
    try:
        rows = _rows(_db(db))
    except Exception:  # noqa: BLE001 — no table (an old store): no revisions
        return None
    for row in rows:
        for rt in runtimes_of(row):
            if rt["name"] == runtime and rt.get("door"):
                return runtime_spec_raw(row, rt)
    return None


def runtime_specs(exclude: Optional[set] = None, *, db=None) -> tuple[list, list]:
    """``(specs, refusals)`` the runtime manager adds next to the owner's
    config and the data runtimes (re-read every pass: a new candidate's door
    opens without a restart) — one per runtime of every revision. A runtime
    counts only when its revision is not retired and its instance env file
    runs the revision's home (``COMFY_HOME``) — the file its consented build
    wrote. ``exclude`` = names already taken (the config wins)."""
    from okuro.inference import comfy_service
    from okuro.inference.runtimes import parse_spec

    try:
        rows = list_revisions(db=db)
    except Exception as exc:  # noqa: BLE001 — no table (an old store): no revisions
        log.debug("comfy revisions unreadable: %s", exc)
        return [], []
    specs, refused = [], []
    for row in rows:
        for rt in runtimes_of(row):
            name = rt["name"]
            if exclude and name in exclude:
                refused.append((name, "a runtime of this name is already configured — the "
                                      "config wins"))
                continue
            if row["status"] == RETIRED:
                refused.append((name, "retired"))
                continue
            inst = rt["instance"]
            env_home = comfy_service.instance_home(inst)
            if env_home is None or not _same(env_home, row["home"]):
                refused.append((name, f"its instance env file "
                                      f"{comfy_service.instance_env_path(inst)} does not run its "
                                      f"home {row['home']} (COMFY_HOME)"))
                continue
            try:
                specs.append(parse_spec(runtime_spec_raw(row, rt), source=SOURCE))
            except (ValueError, TypeError, KeyError) as exc:
                refused.append((name, str(exc)))
    return specs, refused


def _port_free(port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", int(port)))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _used_ports(d, conv: Optional[dict]) -> set:
    from okuro.inference.runtimes import runtimes_config

    used: set = set()
    specs = list(runtimes_config(conv))
    try:
        from okuro.inference.runtime_data import honoured

        specs += honoured()[0]
    except Exception:  # noqa: BLE001 — no data runtimes readable
        pass
    for s in specs:
        if s.door_addr():
            used.add(int(s.door_addr()[1]))
        try:
            used.add(int(s.upstream_addr()[1]))
        except (ValueError, TypeError):
            pass
    for row in _rows(d):
        for rt in runtimes_of(row):
            used |= {int(rt[k]) for k in ("door", "port") if rt.get(k)}
    return used


def pick_ports(*, conv: Optional[dict] = None, db=None,
               taken: Optional[set] = None) -> tuple[int, int]:
    """``(door, port)`` for a new revision runtime: the first door in
    :data:`DOOR_BAND` whose door and ComfyUI port (door + 100) no known
    runtime uses, ``taken`` does not hold (the other runtimes of the same
    build) and nothing on this machine listens on."""
    used = _used_ports(_db(db), conv) | set(taken or ())
    for door in range(DOOR_BAND[0], DOOR_BAND[1] + 1):
        port = door + UPSTREAM_OFFSET
        if door in used or port in used:
            continue
        if _port_free(door) and _port_free(port):
            return door, port
    raise RevisionError(f"no free door / port pair in {DOOR_BAND[0]}-{DOOR_BAND[1]} "
                        "(+100) — name them (door=, port=)")


# ---- plan: what a build would fetch ------------------------------------------------------

def _guarded_body(url: str, *, accept: str, max_bytes: int) -> bytes:
    """The body of one GET through okuro's net guard (okuro.net.guard: public
    hosts only, every redirect re-checked and pinned, capped, time-boxed). The
    plan's URLs are GitHub / PyPI, built from okuro's constants and the
    source revision's pack repos. Raises on anything but a WHOLE 200 — the
    guard returns a partial body (``truncated``) when its time runs out
    mid-read, and a cut requirements list must never pass for a complete one."""
    from okuro.net.guard import default_client, guarded_get

    resp = guarded_get(url, max_bytes=max_bytes, total_seconds=_HTTP_TIMEOUT_S,
                       client_factory=lambda: default_client(
                           connect_seconds=_HTTP_TIMEOUT_S, read_seconds=_HTTP_TIMEOUT_S,
                           user_agent=_PLAN_USER_AGENT, accept=accept))
    if resp.status != 200 or resp.truncated:
        raise ValueError(f"HTTP {resp.status}" + (", body cut short" if resp.truncated else ""))
    return resp.body


def _fetch_json(url: str) -> Optional[dict]:
    try:
        return json.loads(_guarded_body(url, accept="application/json",
                                        max_bytes=_PLAN_JSON_MAX_BYTES).decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 — unknown, said in the plan
        log.debug("plan: %s unreadable (%s)", url, exc)
        return None


def _fetch_text(url: str) -> Optional[str]:
    try:
        return _guarded_body(url, accept="text/plain, */*;q=0.5",
                             max_bytes=_PLAN_TEXT_MAX_BYTES).decode("utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001 — unknown, said in the plan
        log.debug("plan: %s unreadable (%s)", url, exc)
        return None


def _github(repo: str) -> Optional[tuple[str, str]]:
    u = urlparse(str(repo or ""))
    parts = [p for p in u.path.split("/") if p]
    if u.hostname != "github.com" or len(parts) < 2:
        return None
    return parts[0], parts[1].removesuffix(".git")


def _repo_bytes(repo: str, fetch_json: Callable) -> Optional[int]:
    """A GitHub repo's size (its API's ``size``, KB, whole history) — the
    most a clone of it fetches. None when not GitHub or not readable."""
    gh = _github(repo)
    if gh is None:
        return None
    j = fetch_json(f"https://api.github.com/repos/{gh[0]}/{gh[1]}")
    size = (j or {}).get("size") if isinstance(j, dict) else None
    return int(size) * 1024 if isinstance(size, (int, float)) else None


def _pypi(name: str, tag: str, fetch_json: Callable) -> dict:
    """``{name, version, size_bytes}`` of the wheel pip would take for this
    python (``tag``, e.g. cp312) on this machine — the latest release on
    PyPI; version / size None when not readable."""
    j = fetch_json(f"https://pypi.org/pypi/{name}/json")
    if not isinstance(j, dict):
        return {"name": name, "version": None, "size_bytes": None}
    machine = platform.machine() or "x86_64"
    wheels = [u for u in j.get("urls") or [] if u.get("packagetype") == "bdist_wheel"]
    hit = next((u for u in wheels if f"-{tag}-" in str(u.get("filename"))
                and "manylinux" in str(u.get("filename")) and machine in str(u.get("filename"))),
               None) or next((u for u in wheels if str(u.get("filename")).endswith(
                   "-py3-none-any.whl")), None)
    return {"name": name, "version": (j.get("info") or {}).get("version"),
            "size_bytes": int(hit["size"]) if hit and hit.get("size") is not None else None}


def _requirement_names(text: str) -> list[dict]:
    out = []
    for line in (text or "").splitlines():
        s = line.split("#", 1)[0].strip()
        if not s or s.startswith("-"):
            continue
        m = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", s)
        if m:
            out.append({"name": m.group(0), "spec": s})
    return out


def resolve_ref(ref: str, *, capture: Callable) -> Optional[str]:
    """The commit a ComfyUI ref names (a tag's peeled commit), by
    ``git ls-remote`` — network, no disk. None when not readable."""
    from okuro.inference import comfy_install

    ref = str(ref or "").strip()
    if _SHA.fullmatch(ref):
        return ref
    out = capture(["git", "ls-remote", comfy_install.COMFY_REPO, ref, f"{ref}^{{}}"]) or ""
    rows = [ln.split("\t", 1) for ln in out.splitlines() if "\t" in ln]
    peeled = next((sha for sha, name in rows if name.endswith("^{}") and _SHA.fullmatch(sha)), None)
    return peeled or next((sha for sha, _ in rows if _SHA.fullmatch(sha)), None)


def _source_row(source: Optional[str], d) -> dict:
    if source:
        row = get(source, db=d)
        if row is None:
            raise RevisionError(f"no ComfyUI revision {source!r} to build from")
        return row
    row = ensure_adopted(db=d)
    if row is None:
        raise RevisionError("no ComfyUI install to build from — `okuro comfy install --consent` "
                            "first, or name a source revision")
    return row


def _consent_nodes(src: dict) -> list[str]:
    from okuro.inference import comfy_install

    return [comfy_install.COMFY_REPO] + [p["repo"] for p in src.get("packs") or []
                                         if p.get("repo")]


def consent_nodes(source: Optional[str] = None, *, db=None) -> list[str]:
    """The git repos a build from ``source`` clones (with their
    requirements): ComfyUI and the source revision's packs — what the owner's
    consent-download answer must name (``authority.check_tool_download``)."""
    return _consent_nodes(_source_row(source, _db(db)))


def _free_bytes(path: Path) -> Optional[int]:
    probe = Path(path)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        return int(shutil.disk_usage(probe).free)
    except OSError:
        return None


def plan(ref: str, *, source: Optional[str] = None, name: Optional[str] = None,
         root: Optional[Path] = None, db=None, capture: Optional[Callable] = None,
         fetch_json: Optional[Callable] = None, fetch_text: Optional[Callable] = None,
         python_tag: Optional[str] = None, conv: Optional[dict] = None) -> dict:
    """What :func:`build` WOULD download and install for ComfyUI ``ref``,
    with sizes where they can be looked up (GitHub repo sizes, PyPI wheel
    sizes) — and what stays unknown until pip resolves it. Reads the network
    (git ls-remote, GitHub / PyPI JSON); writes nothing anywhere."""
    from okuro.inference import comfy_install

    capture = capture or comfy_install._capture
    fetch_json = fetch_json or _fetch_json
    fetch_text = fetch_text or _fetch_text
    d = _db(db)
    src = _with_disk_packs(_source_row(source, d))          # what a build would copy
    name = name or _next_name(d)
    _check_name(name)
    home = (Path(root) if root else revisions_root(conv)) / name
    commit = resolve_ref(ref, capture=capture)
    tag = python_tag or f"cp{sys.version_info.major}{sys.version_info.minor}"
    unknown: list[str] = []
    steps: list[dict] = []

    clone = _repo_bytes(comfy_install.COMFY_REPO, fetch_json)
    if clone is None:
        unknown.append(f"the ComfyUI clone ({comfy_install.COMFY_REPO})")
    steps.append({"step": "clone", "what": f"ComfyUI {ref}", "source": comfy_install.COMFY_REPO,
                  "commit": commit, "into": str(home), "size_bytes": clone,
                  "note": "a full git clone (all history), then a checkout of the ref"})
    steps.append({"step": "venv", "what": f"a venv of {sys.executable} + the latest pip",
                  "into": str(home / "venv"), "size_bytes": None})
    unknown.append("the latest pip (pip install --upgrade pip)")
    torch = [_pypi(p, tag, fetch_json) for p in _TORCH_PKGS]
    unknown += [f"{p['name']} wheel for {tag}" for p in torch if p["size_bytes"] is None]
    unknown.append("torch's own dependencies (the nvidia-* CUDA wheels pip resolves)")
    steps.append({"step": "torch", "what": "torch torchvision torchaudio — the latest on PyPI",
                  "packages": torch,
                  "size_bytes": sum(p["size_bytes"] for p in torch if p["size_bytes"])})
    req_url = None
    gh = _github(comfy_install.COMFY_REPO)
    if gh:
        req_url = f"https://raw.githubusercontent.com/{gh[0]}/{gh[1]}/{ref}/requirements.txt"
    req = fetch_text(req_url) if req_url else None
    if req is None:
        unknown.append(f"ComfyUI {ref}'s requirements.txt (not readable)")
    else:
        unknown.append(f"ComfyUI {ref}'s requirements (pip resolves them under the torch pins)")
    steps.append({"step": "requirements", "what": f"ComfyUI {ref}'s requirements.txt",
                  "source": req_url, "packages": _requirement_names(req or ""),
                  "size_bytes": None})
    steps.append({"step": "extras", "what": "runtime imports ComfyUI's requirements omit",
                  "packages": [{"name": p} for p in comfy_install.RUNTIME_EXTRAS],
                  "size_bytes": None})
    packs = []
    for p in src.get("packs") or []:
        if not p.get("repo"):
            continue
        size = _repo_bytes(p["repo"], fetch_json)
        if size is None:
            unknown.append(f"the clone of {p['repo']}")
        packs.append({"name": p.get("name"), "repo": p["repo"],
                      "commit": p.get("commit") or p.get("ref"), "size_bytes": size})
    if packs:
        unknown.append("the packs' own requirements.txt (pip)")
    steps.append({"step": "packs", "what": f"the custom-node packs of {src['name']}, at their "
                                           "commits", "packages": packs,
                  "size_bytes": sum(p["size_bytes"] for p in packs if p["size_bytes"])})
    steps.append({"step": "model_paths",
                  "what": f"{src['home']}/extra_model_paths.yaml copied as is — the same model "
                          "folders; no model file is downloaded or moved",
                  "size_bytes": 0})
    known = sum(s["size_bytes"] for s in steps if s.get("size_bytes"))
    return {"name": name, "home": str(home), "home_exists": home.exists(), "source": src["name"],
            "ref": ref, "commit": commit, "python_tag": tag, "steps": steps,
            "known_bytes": known, "unknown": unknown, "consent": {"nodes": _consent_nodes(src)},
            "disk": {"root": str(home.parent), "free_bytes": _free_bytes(home.parent)},
            "touches_disk": False}


# ---- build: a new home beside the source ---------------------------------------------------

_TEMPLATE_OLD = ("the ComfyUI unit template is still the old one, which starts only the "
                 "install at {home} — the owner switches it once with `okuro comfy unit "
                 "--install --home {home}` (it changes how the live instances start), then "
                 "{what}")


def _db_flag(home: Path, instance: str) -> tuple:
    """One ComfyUI database per instance: instances of one home share
    ``user/comfyui.db`` by default, and the second one to start runs without
    its database (measured 2026-10-03: "Database is locked")."""
    return ("--database-url", f"sqlite:///{Path(home) / 'user' / (instance + '.db')}")


def _instance_flags(home: Path, instance: str, args) -> tuple:
    """``args`` plus this instance's own database — unless ``args`` names one."""
    args = tuple(str(a) for a in args or ())
    return args if "--database-url" in args else args + _db_flag(home, instance)


def _plan_runtimes(name: str, gpus: list, *, have: list, d, conv: Optional[dict],
                   vram_gb: Optional[float]) -> list:
    """New runtime records for revision ``name`` on ``gpus`` (index order):
    the first runtime a revision gets is named like it, every other
    ``<name>-gpu<N>``; each a door / port pair no known runtime and none of
    the others holds. Refuses when an instance env file of that name exists
    (it is never overwritten)."""
    from okuro.inference import comfy_service

    names = {rt["name"] for rt in have}
    taken: set = set()
    out = []
    for g in gpus:
        rname = name if not names and not out else f"{name}-gpu{int(g)}"
        _check_name(rname)
        env = comfy_service.instance_env_path(rname)
        if env.exists():
            raise RevisionError(f"an instance named {rname!r} already exists ({env}) — its env "
                                "file is never overwritten: pick another name")
        door, port = pick_ports(conv=conv, db=d, taken=taken)
        taken |= {door, port}
        out.append({"name": rname, "instance": rname, "gpu": int(g), "port": int(port),
                    "door": int(door), "vram_gb": float(vram_gb or DEFAULT_VRAM_GB),
                    "start_gb": DEFAULT_START_GB, "idle_unload_min": DEFAULT_IDLE_UNLOAD_MIN,
                    "idle_stop_min": DEFAULT_IDLE_STOP_MIN})
    return out


def _env_flags(instance: str) -> tuple:
    """The ComfyUI flags an instance env file runs (``COMFY_ARGS``) without
    its database flag — for a sibling instance of the same home."""
    from okuro.inference import comfy_service

    try:
        env = comfy_service.read_env(comfy_service.instance_env_path(instance))
    except OSError:
        return ()
    flags = str(env.get("COMFY_ARGS") or "").split()
    out, skip = [], False
    for f in flags:
        if skip:
            skip = False
            continue
        if f == "--database-url":
            skip = True
            continue
        if f.startswith("--database-url="):
            continue
        out.append(f)
    return tuple(out)


def add_runtimes(name: str, *, gpus=None, db=None, conv: Optional[dict] = None,
                 unit_path: Optional[Path] = None) -> dict:
    """Give revision ``name`` a runtime on every GPU it has none on (``gpus``
    None = every GPU okuro sees) — what a build does, for a revision built
    before that rule. A new instance runs the flags of the revision's first
    instance (its env file), with its own ComfyUI database; the existing
    instances and their env files are not touched. Returns the row with
    ``added`` (the new runtimes' names)."""
    from okuro.inference import comfy_service

    d = _db(db)
    row = _get_raw(d, name)
    if row is None:
        raise RevisionError(f"no ComfyUI revision {name!r} — `okuro comfy revision list`")
    if row["status"] == RETIRED:
        raise RevisionError(f"{name} is retired — it gets no new runtime")
    if serves_unpinned(row):
        raise RevisionError(f"{name} is the install unpinned runs use ({row['home']}) — its "
                            "instances are the owner's config (conventions.comfyui.instances)")
    have = runtimes_of(row)
    on = {int(rt["gpu"]) for rt in have if rt.get("gpu") is not None}
    want = visible_gpus() if gpus is None else sorted({int(g) for g in gpus})
    missing = [g for g in want if g not in on]
    if not missing:
        return {**row, "added": []}
    if not comfy_service.template_current(unit_path):
        raise RevisionError(_TEMPLATE_OLD.format(home=row["home"],
                                                 what="the revision can get its runtimes"))
    new = _plan_runtimes(name, missing, have=have, d=d, conv=conv,
                         vram_gb=(have[0].get("vram_gb") if have else None))
    flags = _env_flags(have[0]["instance"]) if have else ()
    home = Path(row["home"])
    (home / "user").mkdir(parents=True, exist_ok=True)
    for rt in new:
        comfy_service.write_instance(home, rt["instance"], gpu=rt["gpu"], port=rt["port"],
                                     args=_instance_flags(home, rt["instance"], flags))
    with d.write():
        d.execute("UPDATE comfy_revisions SET runtime = ? WHERE name = ?",
                  (json.dumps(have + new), name))
    log.info("ComfyUI revision %s: runtimes %s added", name, [rt["name"] for rt in new])
    return {**_get_raw(d, name), "added": [rt["name"] for rt in new]}


def build(*, consent: bool, ref: str, name: Optional[str] = None, source: Optional[str] = None,
          root: Optional[Path] = None, gpus=None, args: tuple = (),
          vram_gb: Optional[float] = None,
          db=None, run: Optional[Callable] = None, capture: Optional[Callable] = None,
          head: Optional[Callable] = None, detection: Optional[dict] = None,
          unit_path: Optional[Path] = None,
          created_by: str = "", conv: Optional[dict] = None) -> dict:
    """Build a CANDIDATE revision at ComfyUI ``ref`` in a new home
    ``<root>/<name>``: clone + venv (``comfy_install.install``), the source
    revision's packs at their commits (``comfy_nodes``), the source's
    ``extra_model_paths.yaml`` as is, the lock (``okuro-install.json``).
    A runtime on EVERY GPU okuro sees (``gpus`` None; ``()`` = the home
    only): per GPU an instance env file of the one template, with its own
    ComfyUI database, and a door (:func:`pick_ports`), started on demand by
    the runtime manager. The template must already be the one that reads its
    home from the env file: switching it changes how the LIVE instances
    start, so it is the owner's step (``okuro comfy unit --install``), never a
    side effect of a build — a build refuses before fetching anything until it
    is done. ``consent`` must be True. Never builds over an existing folder or
    name; a failed build registers nothing and keeps its partial home (said
    in the error)."""
    from okuro.inference import comfy_install, comfy_nodes, comfy_service

    if not consent:
        raise RevisionConsentRequired(
            "building a ComfyUI revision clones GPL-3.0 ComfyUI and the source revision's "
            "custom-node packs and pip-installs torch and their requirements into a new home — "
            "it needs explicit consent (consent=True / --consent); `plan` says what it fetches")
    d = _db(db)
    src = _source_row(source, d)
    if sync_packs(Path(src["home"]), db=d, head=head) is not None:   # its packs as on disk
        src = _source_row(src["name"], d)
    name = name or _next_name(d)
    _check_name(name)
    if _get_raw(d, name) is not None:
        raise RevisionError(f"a revision named {name!r} already exists — pick another name")
    home = (Path(root) if root else revisions_root(conv)) / name
    hit = _by_home(d, home)
    if hit is not None:
        raise RevisionError(f"{home} is already revision {hit['name']}")
    if home.exists():
        raise RevisionError(f"{home} exists (an unfinished build, or another tree) — okuro never "
                            "builds over a folder: remove it or pick another name")
    on = visible_gpus() if gpus is None else sorted({int(g) for g in gpus})
    rts: list = []
    if on:
        if not comfy_service.template_current(unit_path):
            raise RevisionError(_TEMPLATE_OLD.format(
                home=src["home"], what="this build can give the revision its runtimes; or "
                                       "build the home only (no runtime)"))
        rts = _plan_runtimes(name, on, have=[], d=d, conv=conv, vram_gb=vram_gb)
    runner = run or comfy_install._default_run
    step = "ComfyUI + venv"
    try:
        comfy_install.install(consent=True, home=home, ref=ref, detection=detection, run=runner)
        step = "model paths"
        (home / "extra_model_paths.yaml").write_text(
            (Path(src["home"]) / "extra_model_paths.yaml").read_text())
        step = "custom-node packs"
        packs = [{"repo": p["repo"], "ref": p.get("commit") or p.get("ref") or ""}
                 for p in src.get("packs") or [] if p.get("repo")]
        nodes = comfy_nodes.install_custom_nodes(packs, consent=True, home=home, run=runner,
                                                 head=head) if packs else {"packs": []}
        step = "lock"
        lock = comfy_install.write_lock(home, packs=nodes["packs"],
                                        capture=capture or comfy_install._capture)
    except Exception as exc:  # noqa: BLE001 — every failure: nothing registered, said
        kept = (f"the partial home {home} is kept as it is — remove it or build under another "
                "name" if home.exists() else "nothing was written")
        raise RevisionError(f"building {name} failed at {step}: {exc} ({kept})") from exc
    if rts:
        # only this revision's own env files: the template is already the one
        # that reads them (checked above), and the live instances are not touched
        (home / "user").mkdir(parents=True, exist_ok=True)
        for rt in rts:
            comfy_service.write_instance(home, rt["instance"], gpu=rt["gpu"], port=rt["port"],
                                         args=_instance_flags(home, rt["instance"], args))
    with d.write():
        _insert(d, {"name": name, "home": home, "ref": ref, "git_commit": lock.get("commit") or None,
                    **venv_facts(home, lock), "packs": lock.get("packs") or [], "lock": lock,
                    "runtime": rts or None, "source": src["name"], "status": CANDIDATE,
                    "created_by": created_by or "okuro comfy revision build"})
    log.info("ComfyUI revision %s built at %s (ComfyUI %s, from %s)", name, home, ref, src["name"])
    return _get_raw(d, name)


# ---- packs: the record follows the disk -------------------------------------------------

def _origin(pack: Path) -> Optional[str]:
    """A pack checkout's ``origin`` URL, read from its git config (None:
    no git config, or no origin)."""
    try:
        text = (Path(pack) / ".git" / "config").read_text()
    except OSError:
        return None
    section = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line.replace(" ", "")
        elif section == '[remote"origin"]' and line.split("=", 1)[0].strip() == "url":
            return line.split("=", 1)[1].strip() or None
    return None


def packs_on_disk(home: Path, *, head: Optional[Callable] = None,
                  known: Optional[list] = None) -> Optional[list]:
    """Every custom-node pack ``home`` holds NOW, ``{name, repo, ref,
    commit}``, from its git files — what the record must say. A pack dir
    whose commit or origin cannot be read keeps ``known``'s entry of that
    name (what the record or an install already says of it); without one it
    is left out (okuro could not rebuild it). None when it cannot be known
    (no ``custom_nodes`` dir, or an unreadable one): unknown is never an
    empty pack set."""
    from okuro.inference.comfy_snapshot import git_state

    home = Path(home)
    if not (home / "custom_nodes").is_dir():
        return None
    st = git_state(home, head=head)
    if not st.get("listed", True) or any(u.startswith("custom_nodes")
                                         for u in st.get("unreadable") or []):
        return None
    said = {p.get("name"): p for p in known or [] if p.get("name")}
    out = []
    for name, commit in sorted((st.get("packs") or {}).items()):
        repo = _origin(home / "custom_nodes" / name)
        if commit and repo:
            out.append({"name": name, "repo": repo, "ref": commit, "commit": commit})
        elif name in said:
            out.append(said[name])
    return out


def _with_disk_packs(row: dict, head: Optional[Callable] = None) -> dict:
    """``row`` with the packs on its disk (read only; the record when the
    disk cannot say)."""
    packs = packs_on_disk(Path(row["home"]), head=head, known=row.get("packs"))
    return row if packs is None else {**row, "packs": packs}


def sync_packs(home: Path, *, db=None, head: Optional[Callable] = None) -> Optional[list]:
    """Make the record of ``home``'s packs — its revision row and its lock
    file — say what is on disk (:func:`packs_on_disk`). Measured 2026-11-01:
    the installed revision's record still listed its 5 packs of 2026-10-02
    while 8 were installed (GGUF, inpaint and Iris came by pack installs that
    wrote neither), so a build or promotion copying its packs missed three.
    Returns the packs, or None when the disk cannot say (nothing changed)."""
    from okuro.inference import comfy_install

    d = _db(db)
    try:
        row = _by_home(d, home)
    except Exception:  # noqa: BLE001 — no revisions table (an old store): the lock only
        row = None
    lock = comfy_install.read_lock(Path(home))
    packs = packs_on_disk(home, head=head,
                          known=list((row or {}).get("packs") or []) + list(lock.get("packs") or []))
    if packs is None:
        return None
    if lock and lock.get("packs") != packs:
        lock["packs"] = packs
        (Path(home) / comfy_install.LOCK_FILE).write_text(json.dumps(lock, indent=2))
    if row is not None and row.get("packs") != packs:
        with d.write():
            d.execute("UPDATE comfy_revisions SET packs = ?, lock = ? WHERE name = ?",
                      (json.dumps(packs), json.dumps(lock or row.get("lock") or {}),
                       row["name"]))
    return packs


# ---- promote: okuro's Recipes move to the newest revision ---------------------------------

def _pack_key(repo: str) -> str:
    return str(repo or "").strip().lower().rstrip("/").removesuffix(".git")


def _fresh_snapshot(row: dict, control: Callable) -> dict:
    """``row``'s capability snapshot, current for its home: kept when it still
    holds; else its runtimes are stopped (a pack is loaded at boot) and it is
    taken again from a runtime started through okuro. A busy runtime is never
    stopped: refused, said."""
    from okuro.inference import comfy_snapshot as SN

    home = Path(row["home"])
    doc = SN.load(home)
    if doc is not None and SN.freshness(doc, home)["current"] is True:
        return {"taken": False, "why": "the stored snapshot still holds"}
    for rt in runtimes_of(row):
        status, body = control("POST", f"/v1/gpu/runtimes/{rt['name']}/stop")
        if status not in (200, 404):
            why = (body or {}).get("error") if isinstance(body, dict) else body
            raise RevisionError(f"{rt['name']} is working ({why or f'HTTP {status}'}) — promote "
                                f"again when it is idle: its new packs load at its next start")
    out = SN.snapshot_now(row["name"], control=control)
    return {"taken": True, "runtime": out.get("runtime")}


def promote(name: str, *, consent: bool, decision_ref: str, surface: str = "cli",
            actor: str = "", control: Optional[Callable] = None,
            check: Optional[Callable] = None, run: Optional[Callable] = None,
            head: Optional[Callable] = None, capture: Optional[Callable] = None,
            dry_run: bool = False, db=None) -> dict:
    """The owner's approval of revision ``name``: okuro's Recipes move to it
    (owner decision 2026-11-01, option B — the install the studio instances
    run, and the programs on them, stay where they are).

    1. ``name`` is certified.
    2. Every node pack another current revision has and ``name`` lacks is
       installed into it at that revision's commit (``consent``: downloads),
       and its lock is rewritten — the revisions never drift apart.
    3. With ``control`` (okuro-gpu's control socket) its capability snapshot
       is made current (:func:`_fresh_snapshot`).
    4. The cheap check (``recipe_dry_check.dry_check``, no GPU): every
       comfy-graph Recipe version, not retired, that runs elsewhere — pinned
       to another revision or unpinned — against ``name``'s snapshot. A pass
       is re-pinned to ``name`` (``recipes.repin``); anything else stays
       where it runs, listed with why.
    5. Every other revision no Recipe is pinned to any more is retired
       (its home stays on disk) — never the install unpinned runs use.

    ``dry_run``: the same report from what is stored now — nothing is
    certified, installed, started, re-pinned or retired (a version that
    needs a missing pack shows as kept until the packs are in).

    Returns ``{revision, certified, packs_added, snapshot, moved, kept,
    retired, dry_run}``."""
    from okuro.ai_models import recipes as R
    from okuro.inference import comfy_install, comfy_nodes
    from okuro.inference.recipe_dry_check import dry_check

    d = _db(db)
    row = get(name, db=d)
    if row is None:
        raise RevisionError(f"no ComfyUI revision {name!r} — `okuro comfy revision list`")
    if row["status"] == RETIRED:
        raise RevisionError(f"{name} is retired — build a new revision to promote")
    if not dry_run:
        for r in _rows(d):                       # the record follows the disk first
            if r["status"] != RETIRED:
                sync_packs(Path(r["home"]), db=d, head=head)
        row = _get_raw(d, name)
    else:
        row = _with_disk_packs(row, head)
    if serves_unpinned(row):
        raise RevisionError(f"{name} is the install unpinned runs use — there is nothing to "
                            "promote it over")
    if not any(rt.get("door") for rt in runtimes_of(row)):
        raise RevisionError(f"{name} has no runtime of its own — give it one per GPU first "
                            f"(`okuro comfy revision runtimes {name}`)")
    others = [r for r in _rows(d) if r["name"] != name and r["status"] != RETIRED]
    if dry_run:
        others = [_with_disk_packs(r, head) for r in others]
    have = {_pack_key(p.get("repo")) for p in row.get("packs") or [] if p.get("repo")}
    missing: list = []
    for r in others:
        for p in r.get("packs") or []:
            key = _pack_key(p.get("repo"))
            if key and key not in have:
                have.add(key)
                missing.append({"repo": p["repo"], "ref": p.get("commit") or p.get("ref") or "",
                                "from": r["name"]})
    if missing and not consent and not dry_run:
        raise RevisionConsentRequired(
            f"promoting {name} installs the node pack(s) other revisions have and it lacks — "
            + ", ".join(m["repo"].rstrip("/").rsplit("/", 1)[-1] for m in missing)
            + " — with their requirements: it needs consent (--consent)")
    if not dry_run:
        row = certify(name, db=d)
    added: list = []
    if missing and dry_run:
        added = [m["repo"].rstrip("/").rsplit("/", 1)[-1] for m in missing]
    elif missing:
        home = Path(row["home"])
        nodes = comfy_nodes.install_custom_nodes(
            [{"repo": m["repo"], "ref": m["ref"]} for m in missing], consent=True, home=home,
            run=run, head=head)
        names = {p.get("name") for p in nodes.get("packs") or []}
        said = [p for p in row.get("packs") or [] if p.get("name") not in names] + \
            list(nodes.get("packs") or [])
        packs = packs_on_disk(home, head=head, known=said)
        if packs is None:
            packs = said
        lock = comfy_install.write_lock(home, packs=packs,
                                        capture=capture or comfy_install._capture)
        with d.write():
            d.execute("UPDATE comfy_revisions SET packs = ?, lock = ? WHERE name = ?",
                      (json.dumps(packs), json.dumps(lock), name))
        added = [m["repo"].rstrip("/").rsplit("/", 1)[-1] for m in missing]
        row = _get_raw(d, name)
    snap = _fresh_snapshot(row, control) if control is not None and not dry_run else {
        "taken": False, "why": "the stored snapshot is used as it is"}
    check = check or dry_check
    moved, kept = [], []
    for item in R.list_recipes(db=d):
        if item.get("runner") != "comfy-graph" or item.get("status") == R.RETIRED:
            continue
        if pinned(item.get("runtime_pin")) == name:
            continue
        rec = R.get(item["id"], int(item["version"]), db=d) or item
        res = check(rec, revision=name, db=d)
        if res.get("ok") is True:
            if not dry_run:
                R.repin(rec["id"], int(rec["version"]), name, decision_ref, surface=surface,
                        actor=actor, db=d)
            moved.append({"id": rec["id"], "version": rec["version"],
                          "from": pinned(rec.get("runtime_pin")) or "(unpinned)"})
            continue
        probs = [p for m in (res.get("modes") or {}).values() for p in m.get("problems") or []]
        kept.append({"id": rec["id"], "version": rec["version"],
                     "why": (probs[0] if probs else res.get("why") or "not checkable")})
    retired = []
    left = {(k["id"], int(k["version"])) for k in kept}
    for r in others:
        if serves_unpinned(r):
            continue
        pins = pinned_recipes(r["name"], db=d)
        if dry_run:
            stays = [p for p in pins if (p["id"], int(p["version"])) in left]
            if not stays:
                retired.append(r["name"])
            continue
        if pins:
            continue
        retire(r["name"], db=d)
        retired.append(r["name"])
    log.info("ComfyUI revision %s promoted%s: %d Recipe versions moved, %d kept, packs %s, "
             "retired %s", name, " (dry run)" if dry_run else "", len(moved), len(kept), added,
             retired)
    return {"revision": name, "certified": row["status"] == CERTIFIED, "packs_added": added,
            "snapshot": snap, "moved": moved, "kept": kept, "retired": retired,
            "dry_run": dry_run}


__all__ = ["CANDIDATE", "CERTIFIED", "DEFAULT_IDLE_STOP_MIN", "DEFAULT_IDLE_UNLOAD_MIN",
           "DEFAULT_START_GB", "DEFAULT_VRAM_GB", "ENV_ROOT", "PIN_KEY", "RETIRED", "SOURCE",
           "RevisionConsentRequired", "RevisionError", "add_runtimes", "adopt", "build",
           "packs_on_disk", "promote", "sync_packs",
           "by_home", "certify",
           "consent_nodes", "cuda_of", "same_home",
           "ensure_adopted", "get", "home_for_pin", "list_revisions", "pick_ports", "pinned",
           "pinned_recipes", "plan", "resolve_pin", "resolve_ref", "retire", "revisions_root",
           "route", "runtime_raw", "runtime_spec_raw", "runtime_specs",
           "runtimes_of", "serves_unpinned", "venv_facts", "visible_gpus"]
