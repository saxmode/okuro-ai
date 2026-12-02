# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The INFRASTRUCTURE MAP (okuro-produce architecture v2 P1b, report
#          f763cdcd §3c / F12) — what is installed and ready, so an agent knows
#          BEFORE it tries anything. One IMMUTABLE row per runtime image digest
#          in table infra_images (migration 227): tag, family, arch, base |
#          layer, what it was built from, a capability snapshot (node classes,
#          loader options, torch / CUDA, packs at commits). Until runtime images
#          exist, every host ComfyUI home okuro has (comfy_revisions) gets rows
#          with a PSEUDO digest (pseudo:sha256:…, column pseudo = 1) over its
#          IDENTITY — the git state on disk (HEADs of the home and of every
#          custom_nodes pack, the pack set) plus its install lock. Readers: map
#          (GPUs, the current images grouped by arch with their doors, the model
#          store by kind; ≤ 6 KB), provides (a node class, a loader option, a CLI
#          -> FOUND only from a runtime's own report; a code read is UNVERIFIED),
#          snapshot (one row in full). Every line says its source and its age.
#          Status is NOT here: it lives on comfy_revisions. Never starts a
#          runtime, takes a lease or uses a GPU.
# index: constants · trust words · ages · arch_of · short
#        identity: git_state (THE identity reader; becomes comfy_snapshot.git_state
#          once feat/revision-snapshot merges) · install_identity · pseudo_digest
#        capabilities: shape · runtime_reading (THE seam: comfy_snapshot file when
#          okuro has it, else a GET of a RUNNING runtime's upstream, bound to the
#          identity by the process start time) · source_reading (the home's code)
#        class Readers (every machine read, replaceable)
#        store: rows · get_row · insert · refresh · current
#        facts: gpus · runtimes · store_kinds
#        readers: map_data / render_map (grouped per arch, ≤ 6 KB) · parse_need /
#          provides / render_provides · snapshot_view / render_snapshot
# AGENT_HEADER_END -->
"""The infrastructure map.

**Why.** Onboarding agents tried blindly: they did not know which ComfyUI
install had which node classes or loader types, which runtime door served
which GPU, or what the model store held (owner insight 7, 2026-10-21). This
module keeps that as data and answers it in one call. The agent TRUSTS this
map, so it never claims more than it read: an answer only a code read
supports is UNVERIFIED, and every line carries its source and its age.

**Rows are immutable.** A row is one image — or, until images exist, one
READING of an install. Its identity is what is on disk: the git HEAD of the
home and of every ``custom_nodes`` pack, the pack set, and the install lock
(:func:`install_identity`) — so a pack added or pulled by hand is a new
identity even when okuro's lock did not change. A new identity or a different
capability answer is a new row with a new digest; migration 227's trigger
refuses every UPDATE. The CURRENT row of an install is chosen at read time:
the rows of its identity NOW, best capability source first
(:data:`SOURCE_RANK`), newest first.

**Where capabilities come from** (:func:`runtime_reading`, then
:func:`source_reading`), each labelled in the row and on every line:

1. ``runtime-snapshot`` — PROVEN: the revision's capability snapshot file,
   when okuro has ``inference.comfy_snapshot`` (feat/revision-snapshot) and
   the snapshot is not stale.
2. ``runtime-live`` — PROVEN: ``GET /system_stats`` + ``/object_info`` of a
   runtime the GPU owner's last pass reports RUNNING, at its loopback
   UPSTREAM — never its door (a door request starts a stopped runtime and
   resets its idle clock, runtime_door.py) — and only when its process
   started after the home's last change and the home did not move during the
   read; otherwise the read is not used.
3. ``home-source`` — UNVERIFIED: the home's code read as an AST (nodes.py,
   comfy_extras, custom_nodes; ``levers.object_info.SourceCatalog``). Nothing
   ran; a pack may fail to import, and nodes registered at import time are
   not seen.

Model-file choices (``ckpt_name`` …) are the model store, not the image: they
are recorded as ``file_inputs`` without their options, so a model download
never makes a new row.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Optional
from urllib.parse import urlparse

log = logging.getLogger("okuro.inference.infra_map")

FAMILY_COMFYUI = "comfyui"
#: CUDA compute capability -> the arch name image tags use (okuro/comfyui-<arch>).
#: Any other capability is named sm_<NN>.
ARCHES = {"8.9": "ada", "12.0": "bw"}
#: A host install every GPU's runtime runs (one venv, no per-arch build).
ANY_ARCH = "any"
BASE, LAYER = "base", "layer"
PSEUDO_PREFIX = "pseudo:sha256:"
SRC_SNAPSHOT, SRC_LIVE, SRC_SOURCE, SRC_NONE = "runtime-snapshot", "runtime-live", "home-source", "none"
#: Which reading of one identity wins when several exist.
SOURCE_RANK = {SRC_SNAPSHOT: 3, SRC_LIVE: 2, SRC_SOURCE: 1, SRC_NONE: 0}
#: The sources that saw the runtime itself — the only ones that make a FOUND.
PROVEN = (SRC_SNAPSHOT, SRC_LIVE)
#: What each source's answer is worth, as every line says it.
TRUST = {SRC_SNAPSHOT: "proven (the runtime's own report)",
         SRC_LIVE: "proven (read from the running runtime)",
         SRC_SOURCE: "UNVERIFIED — nothing ran (code read; a pack may fail to load)",
         SRC_NONE: "UNKNOWN (no capability reading)"}
#: The same, where a line has little room (a layer line of the map).
TRUST_SHORT = {SRC_SNAPSHOT: "proven", SRC_LIVE: "proven",
               SRC_SOURCE: "UNVERIFIED — nothing ran", SRC_NONE: "UNKNOWN"}
#: infra_map's answer stays within this (bytes, UTF-8).
MAP_BUDGET = 6 * 1024
#: The GPU owner's runtime pass older than this = runtime states unknown.
STATE_MAX_AGE_S = 120.0
LIVE_TIMEOUT_S = 30.0
#: A real /object_info is 3-4 MB (measured 2026-10-21); more is refused, never cut.
LIVE_MAX_BYTES = 64 * 1024 * 1024
#: A process must have started this long after the home's last change to be
#: taken as running it (clock-tick and file-time resolution).
START_SLACK_S = 1.0
SHORT_HEX = 12
_FILE_EXT = re.compile(r"\.(safetensors|sft|gguf|ckpt|pt|pth|bin|onnx|pkl|npz|engine|yaml|yml|"
                       r"json|txt)$", re.I)
_CLI_SKIP = re.compile(r"^(python[\d.]*|pip[\d.]*|activate.*|Activate\.ps1|deactivate)$")
_COMFY_UNIT = re.compile(r"okuro-comfyui@(.+?)(?:\.service)?")
_LOOPBACK = ("127.0.0.1", "localhost", "::1")
_SHA40 = re.compile(r"[0-9a-f]{40}")
_CUT = "\n… cut here to stay within 6 KB — filter by family / arch, or infra_snapshot(digest)"


class InfraMapError(ValueError):
    """A request the map cannot answer (an unknown or ambiguous digest)."""


def _canon(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def _sha(obj) -> str:
    return hashlib.sha256(_canon(obj).encode()).hexdigest()


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _same(a, b) -> bool:
    return os.path.realpath(str(a)) == os.path.realpath(str(b))


def _epoch(when) -> Optional[float]:
    """Seconds since the epoch of an ISO time (``Z``, an offset, or SQLite's
    naive UTC ``YYYY-MM-DD HH:MM:SS``); None when unreadable."""
    try:
        t = datetime.fromisoformat(str(when).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).timestamp()


def when(t, now: Optional[float] = None) -> str:
    """``2026-10-22 01:08Z, 5h ago`` for an ISO time or epoch seconds."""
    sec = t if isinstance(t, (int, float)) else _epoch(t)
    if sec is None:
        return "at an unknown time"
    s = max(0.0, (time.time() if now is None else now) - float(sec))
    ago = (f"{int(s)}s" if s < 120 else f"{int(s // 60)}m" if s < 7200
           else f"{int(s // 3600)}h" if s < 172800 else f"{int(s // 86400)}d")
    return f"{time.strftime('%Y-%m-%d %H:%M', time.gmtime(float(sec)))}Z, {ago} ago"


def arch_of(cap: Optional[str]) -> Optional[str]:
    """``8.9`` -> ``ada``, ``12.0`` -> ``bw``, another -> ``sm_<NN>``; None unknown."""
    if not cap:
        return None
    return ARCHES.get(str(cap)) or f"sm_{str(cap).replace('.', '')}"


def short(digest: str) -> str:
    """A digest as the map prints it (a unique prefix :func:`get_row` accepts)."""
    d = str(digest or "")
    head = PSEUDO_PREFIX if d.startswith(PSEUDO_PREFIX) else "sha256:"
    return head + d[len(head):][:SHORT_HEX] if d.startswith(head) else d[:SHORT_HEX + 7]


# ---- identity -------------------------------------------------------------------------

def lock_identity(lock: Optional[dict]) -> dict:
    """What an install IS according to its lock (``okuro-install.json``): the
    ComfyUI ref + commit, torch, every pack at its commit — not when it was
    written."""
    lock = lock or {}
    packs = sorted(({"name": p.get("name"), "repo": p.get("repo"),
                     "commit": p.get("commit") or p.get("ref")}
                    for p in lock.get("packs") or [] if isinstance(p, dict)),
                   key=lambda p: (str(p["repo"]), str(p["name"])))
    return {"ref": lock.get("ref"), "commit": lock.get("commit"), "torch": lock.get("torch"),
            "packs": packs}


def lock_id(lock: Optional[dict]) -> str:
    return _sha(lock_identity(lock))


def _read_text(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return None


def _resolve_head(path: Path) -> tuple[Optional[str], list[Path]]:
    """``(commit, git files read)`` of a checkout, from its git files (no git
    process): a detached HEAD, a loose or a packed ref, a worktree's ``.git``
    file. None when any of it is unreadable."""
    path = Path(path)
    gd, files = path / ".git", []
    if gd.is_file():
        files.append(gd)
        text = _read_text(gd) or ""
        if not text.startswith("gitdir:"):
            return None, files
        gd = Path(text[len("gitdir:"):].strip())
        gd = gd if gd.is_absolute() else (path / gd)
    files.append(gd / "HEAD")
    head = _read_text(gd / "HEAD")
    if head is None:
        return None, files
    if _SHA40.fullmatch(head):
        return head, files
    if not head.startswith("ref:"):
        return None, files
    ref = head[len("ref:"):].strip()
    common = _read_text(gd / "commondir")
    dirs = [gd] + ([Path(common) if Path(common).is_absolute() else gd / common]
                   if common else [])
    for d in dirs:
        loose = _read_text(d / ref)
        if loose is not None:
            files.append(d / ref)
            return (loose if _SHA40.fullmatch(loose) else None), files
    for d in dirs:
        packed = _read_text(d / "packed-refs")
        if packed is None:
            continue
        files.append(d / "packed-refs")
        for line in packed.splitlines():
            sha, _, name = line.partition(" ")
            if name.strip() == ref and _SHA40.fullmatch(sha):
                return sha, files
    return None, files


def git_state(home: Path) -> dict:
    """THE identity reader: ``{commit, packs: {dir: commit}, listed,
    unreadable, changed_at}`` of a home NOW, from its git files (no git
    process) — the checkout's HEAD and each ``custom_nodes/<dir>``'s. A pack
    dir without its own ``.git`` has commit None (its code has no name okuro
    can read); what cannot be read is named in ``unreadable``, never an
    equal-looking state. ``changed_at`` = the newest change (max of mtime and
    ctime) of those git files and of the custom_nodes dir (a pack added,
    removed or renamed). Same reader as ``comfy_snapshot.git_state`` on
    feat/revision-snapshot (not on main 9dc6a24eb) — once that merges, this
    becomes a call to it."""
    home = Path(home)
    unreadable: list[str] = []
    times: list[float] = []

    def stamp(f: Path, label: str) -> None:
        try:
            st = f.stat()
            times.append(max(st.st_mtime, st.st_ctime))   # ctime: a copy cannot backdate it
        except FileNotFoundError:
            pass
        except OSError as exc:
            unreadable.append(f"{label}: {f} ({exc.__class__.__name__})")

    def checkout(path: Path, label: str) -> Optional[str]:
        try:
            if not (path / ".git").exists():
                return None
            sha, files = _resolve_head(path)
        except OSError as exc:
            unreadable.append(f"{label}: {path} ({exc.__class__.__name__})")
            return None
        for f in files:
            stamp(f, label)
        return sha

    commit = checkout(home, "ComfyUI")
    packs: dict = {}
    nodes, listed = home / "custom_nodes", True
    try:
        dirs = sorted(p for p in nodes.iterdir()
                      if p.is_dir() and not p.name.startswith((".", "__")))
    except FileNotFoundError:
        dirs = []
    except OSError as exc:
        unreadable.append(f"custom_nodes could not be listed: {nodes} ({exc.__class__.__name__})")
        dirs, listed = [], False
    else:
        stamp(nodes, "custom_nodes")
    for p in dirs:
        packs[p.name] = checkout(p, f"pack {p.name}")
    return {"commit": commit, "packs": packs, "listed": listed, "unreadable": unreadable,
            "changed_at": max(times) if times else None}


def install_identity(git: dict, lock: Optional[dict]) -> dict:
    """What an install is, for its digest and for "is this row current":
    the git state on disk (not its change time) and the install lock."""
    return {"commit": (git or {}).get("commit"), "packs": (git or {}).get("packs") or {},
            "listed": (git or {}).get("listed", True),
            "unreadable": sorted((git or {}).get("unreadable") or []),
            "lock": lock_identity(lock)}


def identity_id(identity: dict) -> str:
    return _sha(identity)


def pseudo_digest(*, family: str, home: str, identity: dict, source: str,
                  fingerprint: Optional[str]) -> str:
    """The digest of an install that has no image: its identity and where its
    capabilities came from (a runtime reading adds the reading's fingerprint;
    a code reading is fixed by the identity)."""
    return PSEUDO_PREFIX + _sha({"family": family, "home": os.path.realpath(str(home)),
                                 "identity": identity, "source": source,
                                 "fingerprint": fingerprint})


# ---- capabilities: one shape for every source ---------------------------------------

def _combo(spec) -> Optional[list]:
    """A combo input's options in either object_info shape; None otherwise."""
    if not isinstance(spec, (list, tuple)) or not spec:
        return None
    head = spec[0]
    if isinstance(head, list):
        return list(head)
    opts = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
    if head == "COMBO" and isinstance(opts.get("options"), list):
        return list(opts["options"])
    return None


def _is_dynamic_combo(spec) -> bool:
    """A choice whose options only a running ComfyUI knows (a source reading
    of ``folder_paths.get_filename_list(…)`` and the like)."""
    return (isinstance(spec, (list, tuple)) and len(spec) > 1 and spec[0] == "COMBO"
            and isinstance(spec[1], dict) and spec[1].get("options") is None)


def _is_file_choice(name: str, options: list) -> bool:
    """A choice of model files / folders (the store), not of the image."""
    return name.endswith("_name") or any(
        isinstance(o, str) and (_FILE_EXT.search(o) or "/" in o or "\\" in o) for o in options)


def _is_loader(cls: str, entry: dict) -> bool:
    return "Loader" in cls or "loader" in str(entry.get("category") or "").lower()


def _origin(entry: dict) -> str:
    mod = str(entry.get("python_module") or "")
    if mod.startswith("custom_nodes."):
        return ".".join(mod.split(".")[:2])
    return "core"


def shape(source: str, nodes_by_origin: dict, *, note: str, facts: dict) -> dict:
    """The snapshot of a row, from ``{origin: {class: object_info entry}}``:
    class names by origin, loader options and the other choices; model-file
    choices and choices only a running runtime knows by name only; a
    fingerprint of exactly that."""
    nodes: dict = {}
    for group in nodes_by_origin.values():
        for cls, entry in (group or {}).items():
            nodes.setdefault(str(cls), entry if isinstance(entry, dict) else {})
    loaders: dict = {}
    combos: dict = {}
    files: list = []
    dynamic: list = []
    for cls in sorted(nodes):
        entry = nodes[cls]
        groups = entry.get("input") or {}
        for group in ("required", "optional"):
            for name, spec in (groups.get(group) or {}).items():
                key = f"{cls}.{name}"
                opts = _combo(spec)
                if opts is None:
                    if _is_dynamic_combo(spec):
                        (files if str(name).endswith("_name") else dynamic).append(key)
                    continue
                if _is_file_choice(str(name), opts):
                    files.append(key)
                    continue
                vals = [o for o in opts if isinstance(o, (str, int, float, bool))]
                (loaders if _is_loader(cls, entry) else combos)[key] = vals
    classes = {o: sorted(str(c) for c in g) for o, g in sorted(nodes_by_origin.items()) if g}
    fingerprint = _sha({"classes": sorted(nodes), "loader_options": loaders,
                        "combo_options": combos, "file_inputs": sorted(files),
                        "dynamic_choices": sorted(dynamic)})
    return {"source": source, "source_note": note, **facts, "class_count": len(nodes),
            "classes": classes, "loader_options": loaders, "combo_options": combos,
            "file_inputs": sorted(files), "dynamic_choices": sorted(dynamic),
            "fingerprint": fingerprint}


def _by_origin(object_info: dict) -> dict:
    out: dict = {}
    for cls, entry in (object_info or {}).items():
        e = entry if isinstance(entry, dict) else {}
        out.setdefault(_origin(e), {})[cls] = e
    return out


def _stats_facts(stats: Optional[dict]) -> dict:
    system = (stats or {}).get("system") or {}
    return {"comfyui_version": system.get("comfyui_version"),
            "runtime_python": system.get("python_version"),
            "runtime_torch": system.get("pytorch_version"),
            "devices": [d.get("name") for d in (stats or {}).get("devices") or []
                        if isinstance(d, dict)]}


def _http_json(url: str):
    """GET a loopback runtime upstream as JSON — bounded, never cut."""
    import httpx

    buf = bytearray()
    with httpx.Client(timeout=LIVE_TIMEOUT_S, trust_env=False) as client:  # okuro-net: fixed-host 127.0.0.1
        with client.stream("GET", url) as resp:
            resp.raise_for_status()
            for chunk in resp.iter_bytes():
                buf += chunk
                if len(buf) > LIVE_MAX_BYTES:
                    raise ValueError(f"{url} answered over {LIVE_MAX_BYTES} bytes — refused, not cut")
    return json.loads(bytes(buf))


def _loopback_base(upstream: str) -> Optional[str]:
    u = urlparse(str(upstream or ""))
    if u.hostname not in _LOOPBACK or not u.port:
        return None
    return f"http://127.0.0.1:{int(u.port)}"


def _module_snapshot(home: Path):
    """``(doc, freshness)`` of the revision's capability snapshot file when
    okuro has inference.comfy_snapshot and the file says something current
    or not-knowably-stale; None otherwise."""
    try:
        from okuro.inference import comfy_snapshot  # feat/revision-snapshot — absent until merged
    except ImportError:
        return None
    try:
        doc = comfy_snapshot.load(Path(home))
    except Exception as exc:  # noqa: BLE001 — an unreadable snapshot is no snapshot
        log.info("capability snapshot of %s unreadable: %s", home, exc)
        return None
    if not doc or not isinstance(doc.get("object_info"), dict):
        return None
    try:
        fresh = comfy_snapshot.freshness(doc, Path(home))
    except Exception:  # noqa: BLE001 — not knowable is said, never assumed
        fresh = {"current": None, "changes": [], "unknown": ["freshness not readable"]}
    if fresh.get("current") is False:
        return None             # the home changed since: not what it is now
    return doc, fresh


def _main_pid(rt: dict) -> Optional[int]:
    """The main pid of a ``systemd --user`` runtime (``systemctl show``,
    read-only); None for another backend or when not readable."""
    if rt.get("backend") != "systemd-user" or not rt.get("target"):
        return None
    try:
        p = subprocess.run(["systemctl", "--user", "show", "-p", "MainPID", "--value",
                            str(rt["target"])], capture_output=True, text=True, timeout=10)
        pid = int((p.stdout or "").strip() or 0) if p.returncode == 0 else 0
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return pid or None


def _proc_start(pid: int) -> Optional[float]:
    """When process ``pid`` started (epoch seconds, from ``/proc``); None
    when not readable."""
    try:
        stat = Path(f"/proc/{int(pid)}/stat").read_text()
        ticks = int(stat[stat.rindex(")") + 2:].split()[19])
        btime = next(int(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines()
                     if line.startswith("btime "))
        return btime + ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, StopIteration):
        return None


def _env_changed_at(rt: dict) -> Optional[float]:
    """When the instance env file (which home the unit runs) last changed."""
    from okuro.inference import comfy_service

    m = _COMFY_UNIT.fullmatch(str(rt.get("target") or ""))
    if not m:
        return None
    try:
        st = comfy_service.instance_env_path(m.group(1)).stat()
    except (OSError, ValueError):
        return None
    return max(st.st_mtime, st.st_ctime)


@dataclass(frozen=True)
class Readers:
    """Every read the map makes of the machine — each replaceable (tests).
    None of them starts, leases or writes anything."""
    http_get: Callable = _http_json
    snapshot: Callable = _module_snapshot
    catalog: Optional[Callable] = None           # levers.object_info.SourceCatalog
    pid_of: Callable = _main_pid
    proc_start: Callable = _proc_start
    host_cli: Callable = shutil.which


def _bound(rt: dict, before: dict, after: dict, proc0: tuple, proc1: tuple) -> tuple[bool, str]:
    """Is the process that answered running this identity's code? Only when
    the home did not move during the read, the same process answered, and it
    started after the home's (and its instance env file's) last change."""
    (p0, s0), (p1, s1) = proc0, proc1
    if install_identity(before, None) != install_identity(after, None):
        return False, "the home moved during the read"
    if not p1 or s1 is None:
        return False, "the runtime's process or its start time is not readable"
    if (p0, s0) != (p1, s1):
        return False, f"the process changed during the read (pid {p0} -> {p1})"
    changed = max([t for t in (after.get("changed_at"), _env_changed_at(rt)) if t is not None],
                  default=None)
    if changed is None:
        return False, "when the home last changed is not readable"
    if s1 <= changed + START_SLACK_S:
        return False, (f"process {p1} started {when(s1)}, not after the home's last change "
                       f"{when(changed)} — it may run older code")
    return True, (f"process {p1} started {when(s1)}, after the home's last change "
                  f"{when(changed)}; the home did not move during the read")


def runtime_reading(home: Path, runtimes: Iterable[dict], *,
                    readers: Optional[Readers] = None) -> Optional[dict]:
    """THE runtime seam — what the runtime itself reported for ``home``:
    the capability snapshot file (when okuro has comfy_snapshot), else a GET
    of a RUNNING runtime of that home at its loopback upstream, used only
    when that process is bound to the home's identity (:func:`_bound`).
    None: neither (then :func:`source_reading`). Never starts, leases or
    touches a door."""
    rd = readers or Readers()
    snap = rd.snapshot(Path(home))
    if snap is not None:
        doc, fresh = snap
        rt = doc.get("runtime") or {}
        prov = (doc.get("provenance") or {}).get("state") or "unknown"
        return shape(SRC_SNAPSHOT, _by_origin(doc["object_info"]),
                     note=f"the runtime's own report, captured {doc.get('taken_at')} from "
                          f"{rt.get('name') or rt.get('upstream') or 'its runtime'} "
                          f"(provenance {prov}, current {fresh.get('current')})",
                     facts={"taken_at": doc.get("taken_at"), "provenance": prov,
                            "runtime": rt.get("name"), **_stats_facts(doc.get("system_stats"))})
    for rt in runtimes:
        if rt.get("state") != "running" or not rt.get("home") or not _same(rt["home"], home):
            continue
        base = _loopback_base(rt.get("upstream") or "")
        if base is None:
            continue

        def proc() -> tuple:
            pid = rd.pid_of(rt)
            return (pid, rd.proc_start(pid) if pid else None)

        before, proc0 = git_state(Path(home)), proc()
        try:
            stats = rd.http_get(f"{base}/system_stats")
            nodes = rd.http_get(f"{base}/object_info")
        except Exception as exc:  # noqa: BLE001 — a runtime that does not answer is no reading
            log.info("runtime %s: /object_info not read (%s)", rt.get("name"), exc)
            continue
        if not isinstance(nodes, dict) or not nodes:
            continue
        ok, why = _bound(rt, before, git_state(Path(home)), proc0, proc())
        if not ok:
            log.info("runtime %s: its /object_info is not taken as %s's (%s)",
                     rt.get("name"), home, why)
            continue
        return shape(SRC_LIVE, _by_origin(nodes),
                     note=f"GET {base}/object_info of the running runtime {rt.get('name')} "
                          f"(its upstream, not its door); {why}",
                     facts={"taken_at": _now(), "provenance": "bound", "runtime": rt.get("name"),
                            **_stats_facts(stats if isinstance(stats, dict) else {})})
    return None


def source_reading(home: Path, *, catalog: Optional[Callable] = None) -> dict:
    """The home's node classes read from its code (no import, no start)."""
    from okuro.ai_models.levers import object_info as OI

    try:
        cat = (catalog or OI.SourceCatalog)(Path(home))
        groups = cat.by_origin()
    except Exception as exc:  # noqa: BLE001 — unreadable code = no capability reading
        log.warning("source of %s unreadable: %s", home, exc)
        return shape(SRC_NONE, {}, note=f"no capability reading: the home's code was not "
                                        f"readable ({exc})",
                     facts={"taken_at": _now(), "comfyui_version": OI.installed_version(Path(home))})
    return shape(SRC_SOURCE, groups,
                 note="the home's code read as an AST (nodes.py, comfy_extras, custom_nodes) — "
                      "nothing ran: a pack may fail to import; nodes registered at import time "
                      "and file lists are not seen",
                 facts={"taken_at": _now(), "comfyui_version": OI.installed_version(Path(home))})


def _venv_clis(home: Path) -> list[str]:
    """Executables the install's venv puts on its PATH (``venv/bin``)."""
    try:
        entries = sorted(os.scandir(Path(home) / "venv" / "bin"), key=lambda e: e.name)
    except OSError:
        return []
    return [e.name for e in entries if not _CLI_SKIP.match(e.name)
            and not e.is_dir() and os.access(e.path, os.X_OK)]


# ---- the store ---------------------------------------------------------------------------

def _db(db=None):
    if db is not None:
        return db
    from okuro.db import get_db

    return get_db()


def _row(r) -> Optional[dict]:
    if r is None:
        return None
    out = dict(r)
    for key in ("built_from", "snapshot", "built_by"):
        try:
            out[key] = json.loads(out.get(key) or "{}")
        except (TypeError, ValueError):
            out[key] = {}
    out["pseudo"] = bool(out.get("pseudo"))
    return out


def rows(*, family: Optional[str] = None, db=None) -> list[dict]:
    """Every row (oldest first), of one family when given."""
    d = _db(db)
    if family:
        got = d.fetchall("SELECT rowid AS _n, * FROM infra_images WHERE family = ? ORDER BY rowid",
                         (family,))
    else:
        got = d.fetchall("SELECT rowid AS _n, * FROM infra_images ORDER BY rowid")
    return [_row(r) for r in got]


def get_row(digest: str, *, db=None) -> dict:
    """One row by its digest or a unique prefix of it (as the map prints it)."""
    want = str(digest or "").strip()
    if not want:
        raise InfraMapError("name a digest (infra_map prints them)")
    d = _db(db)
    hit = d.fetchone("SELECT rowid AS _n, * FROM infra_images WHERE digest = ?", (want,))
    if hit is not None:
        return _row(hit)
    like = want.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    got = d.fetchall("SELECT rowid AS _n, * FROM infra_images WHERE digest LIKE ? ESCAPE '\\' "
                     "LIMIT 3", (like,))
    if len(got) == 1:
        return _row(got[0])
    if not got:
        raise InfraMapError(f"no infra_images row with digest {want!r} — infra_map lists them")
    raise InfraMapError(f"{want!r} names {len(got)}+ rows — give more of the digest")


def _exists(d, digest: str) -> bool:
    return d.fetchone("SELECT 1 AS x FROM infra_images WHERE digest = ?", (digest,)) is not None


def insert(row: dict, *, db=None) -> bool:
    """Store one row; False when its digest is already there (rows never change)."""
    d = _db(db)
    with d.write():
        if _exists(d, row["digest"]):
            return False
        d.execute(
            "INSERT OR IGNORE INTO infra_images (digest, pseudo, tag, family, arch, kind, "
            "built_from, snapshot, built_at, built_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (row["digest"], 1 if row.get("pseudo") else 0, row["tag"], row["family"], row["arch"],
             row["kind"], _canon(row.get("built_from") or {}), _canon(row.get("snapshot") or {}),
             row.get("built_at") or _now(), _canon(row.get("built_by") or {})))
    return True


def _install_lock(rev: dict) -> tuple[dict, str]:
    from okuro.inference import comfy_install

    lock = comfy_install.read_lock(Path(rev["home"]))
    if lock:
        return lock, f"{Path(rev['home']) / comfy_install.LOCK_FILE}"
    return dict(rev.get("lock") or {}), "the revision row's lock (the home's lock file unreadable)"


def _revisions(db) -> list[dict]:
    from okuro.inference import comfy_revisions as CR

    return [r for r in CR.list_revisions(db=db) if r.get("status") != CR.RETIRED]


def refresh(*, db=None, rts: Optional[list] = None,
            readers: Optional[Readers] = None) -> list[dict]:
    """Build the row of every current install whose reading is not stored yet
    — one per ComfyUI revision okuro has (retired ones aside), with a pseudo
    digest over its identity (:func:`install_identity`). A code reading (the
    slow one) is skipped when its row exists. ``rts``: :func:`runtimes`'
    list. Returns ``[{revision, digest, new, source}]`` or ``{revision,
    error}`` per install; never raises for one install."""
    d = _db(db)
    rts = runtimes()[0] if rts is None else rts
    rd = readers or Readers()
    out: list[dict] = []
    for rev in _revisions(d):
        try:
            out.append(_refresh_one(d, rev, rts, rd))
        except Exception as exc:  # noqa: BLE001 — one install never hides the others
            log.warning("infra map: %s not read: %s", rev.get("name"), exc)
            out.append({"revision": rev.get("name"), "error": str(exc)})
    return out


def _refresh_one(d, rev: dict, rts: list, rd: Readers) -> dict:
    from okuro.inference import comfy_revisions as CR

    home = Path(rev["home"])
    lock, lock_from = _install_lock(rev)
    git = git_state(home)
    ident = install_identity(git, lock)
    reading = runtime_reading(home, rts, readers=rd)
    if reading is None:
        digest = pseudo_digest(family=FAMILY_COMFYUI, home=str(home), identity=ident,
                               source=SRC_SOURCE, fingerprint=None)
        if _exists(d, digest):
            return {"revision": rev["name"], "digest": digest, "new": False, "source": SRC_SOURCE}
        reading = source_reading(home, catalog=rd.catalog)
    fp = None if reading["source"] in (SRC_SOURCE, SRC_NONE) else reading["fingerprint"]
    digest = pseudo_digest(family=FAMILY_COMFYUI, home=str(home), identity=ident,
                           source=reading["source"], fingerprint=fp)
    if _exists(d, digest):
        return {"revision": rev["name"], "digest": digest, "new": False, "source": reading["source"]}
    venv = CR.venv_facts(home, lock)
    lid = lock_identity(lock)
    snapshot = {**reading, "python": venv.get("python"), "torch": venv.get("torch"),
                "cuda": venv.get("cuda"), "comfyui_ref": lid["ref"],
                "comfyui_commit": git.get("commit") or lid["commit"], "packs": lid["packs"],
                "pack_heads": git.get("packs") or {}, "clis": _venv_clis(home)}
    new = insert({"digest": digest, "pseudo": True, "tag": rev["name"], "family": FAMILY_COMFYUI,
                  "arch": ANY_ARCH, "kind": BASE,
                  "built_from": {"base_digest": None, "layer_yaml": None, "lock": lock,
                                 "lock_id": lock_id(lock), "lock_from": lock_from,
                                 "git": {k: git[k] for k in ("commit", "packs", "listed",
                                                             "unreadable")},
                                 "identity_id": identity_id(ident),
                                 "home": str(home), "revision": rev["name"]},
                  "snapshot": snapshot,
                  "built_by": {"task_id": None,
                               "how": "infra_map.refresh — a pseudo row from the install's git "
                                      "state and lock (no image yet)"}}, db=d)
    return {"revision": rev["name"], "digest": digest, "new": new, "source": reading["source"]}


def current(*, db=None, family: Optional[str] = FAMILY_COMFYUI) -> list[dict]:
    """The current row of every install: for a revision with an image
    (``image_digest``, P1c) that image's row; else the rows of the home's
    identity NOW (git state + lock), best capability source first, newest
    first. Each row carries ``revision`` (its comfy_revisions row) — status
    lives there."""
    d = _db(db)
    have = rows(family=family, db=d)
    out = []
    for rev in _revisions(d):
        pick = None
        if rev.get("image_digest"):
            pick = next((r for r in have if r["digest"] == rev["image_digest"]), None)
        if pick is None:
            iid = identity_id(install_identity(git_state(Path(rev["home"])),
                                               _install_lock(rev)[0]))
            mine = [r for r in have if r["pseudo"]
                    and _same((r["built_from"] or {}).get("home") or "", rev["home"])
                    and (r["built_from"] or {}).get("identity_id") == iid]
            if mine:
                pick = max(mine, key=lambda r: (SOURCE_RANK.get(r["snapshot"].get("source"), 0),
                                                r["built_at"], r["_n"]))
        if pick is not None:
            out.append({**pick, "revision": rev})
    return out


# ---- facts: GPUs, runtimes, the model store ------------------------------------------

def gpus(*, status: Optional[dict] = None, caps: Optional[dict] = None) -> list[dict]:
    """``[{index, model, vram_gb, cap, arch}]`` from nvidia-smi (read-only)."""
    if status is None:
        from okuro.system.gpu import get_gpu_status

        status = get_gpu_status()
    if caps is None:
        from okuro.inference.placement import gpu_compute_caps

        caps = gpu_compute_caps()
    out = []
    for g in (status or {}).get("gpus") or []:
        idx = g.get("id")
        cap = (caps or {}).get(idx)
        total = ((g.get("vram") or {}).get("total_mb") or 0) / 1024
        out.append({"index": idx, "model": str(g.get("model") or "").removeprefix("NVIDIA "),
                    "vram_gb": round(total, 1), "cap": cap, "arch": arch_of(cap)})
    return out


def _runtime_home(target: str) -> Optional[str]:
    from okuro.inference import comfy_service

    m = _COMFY_UNIT.fullmatch(str(target or ""))
    if not m:
        return None
    try:
        home = comfy_service.instance_home(m.group(1))
    except Exception:  # noqa: BLE001 — a bad instance name is no home
        return None
    return str(home) if home else None


def runtimes(*, state: Optional[dict] = None, now: Optional[float] = None
             ) -> tuple[list[dict], str]:
    """``(runtimes, basis)``: every runtime okuro knows — name, target, gpu,
    door, upstream, state, source, and ``home`` for an okuro ComfyUI
    instance. States come from the GPU owner's last pass (the basis says
    when); when that is not fresh, from the config with state ``unknown``."""
    from okuro.inference import runtimes as R

    st = R.read_runtime_state(max_age_s=STATE_MAX_AGE_S) if state is None else state
    keys = ("name", "backend", "target", "gpu", "door", "upstream", "state", "source", "manage")
    if st.get("runtimes"):
        out = [{k: r.get(k) for k in keys} for r in st["runtimes"]]
        basis = f"the GPU owner's runtime pass ({when(float(st.get('at') or 0), now)})"
    else:
        out = []
        try:
            specs = list(R.runtimes_config())
            from okuro.inference import comfy_revisions as CR

            specs += CR.runtime_specs({s.name for s in specs})[0]
        except Exception as exc:  # noqa: BLE001 — no config readable: no runtimes
            log.info("runtimes not readable: %s", exc)
            specs = []
        for s in specs:
            door = s.door_addr()
            out.append({"name": s.name, "backend": s.backend, "target": s.target, "gpu": s.gpu,
                        "door": f"{door[0]}:{door[1]}" if door else None,
                        "upstream": s.upstream, "state": "unknown", "source": s.source,
                        "manage": s.manage})
        basis = (f"the config, read {when(time.time() if now is None else now, now)} — no GPU "
                 f"owner pass in the last {int(STATE_MAX_AGE_S)} s, states unknown")
    for r in out:
        r["home"] = _runtime_home(r.get("target") or "")
    return out, basis


def _kind(unit: dict) -> str:
    """The store's kind folder of a unit (``image/…`` -> image; a bundle id
    ``video.wan-2-2….bf16`` -> video); a loose top-level file -> (top)."""
    rel = str(unit.get("rel_path") or "")
    if "/" not in rel and unit.get("layout") == "file":
        return "(top)"
    seg = rel.split("/", 1)[0]
    return seg.split(".", 1)[0] if "." in seg else (seg if "/" in rel else "(top)")


def store_kinds(*, stores: Optional[list] = None, units: Optional[list] = None) -> list[dict]:
    """The model store by kind: ``[{store, tier, free_gb, units, size_gb,
    scanned_at, kinds: [{kind, units, size_gb}]}]`` from the inventory's
    cached table (no walk; GiB as store_scan counts; ``scanned_at`` = the
    store's newest last_seen). Missing units are left out."""
    if stores is None or units is None:
        from okuro.ai_models import store_scan

        try:
            stores = [s.to_dict() for s in store_scan.inventory_stores()] if stores is None else stores
            units = store_scan.list_units(limit=1_000_000) if units is None else units
        except Exception as exc:  # noqa: BLE001 — no inventory: no store section
            log.info("model store not readable: %s", exc)
            return []
    by: dict = {}
    seen: dict = {}
    for u in units or []:
        if u.get("last_seen"):
            seen[u.get("store")] = max(seen.get(u.get("store")) or "", str(u["last_seen"]))
        if u.get("status") == "missing":
            continue
        k = by.setdefault(u.get("store"), {}).setdefault(_kind(u), [0, 0.0])
        k[0] += 1
        k[1] += float(u.get("size_gb") or 0)
    out = []
    for s in stores or []:
        kinds = by.get(s.get("name"), {})
        rows_ = sorted(({"kind": k, "units": v[0], "size_gb": round(v[1], 1)}
                        for k, v in kinds.items()), key=lambda x: -x["size_gb"])
        out.append({"store": s.get("name"), "tier": s.get("tier"), "free_gb": s.get("free_gb"),
                    "units": sum(x["units"] for x in rows_),
                    "size_gb": round(sum(x["size_gb"] for x in rows_), 1),
                    "scanned_at": seen.get(s.get("name")), "kinds": rows_})
    return out


# ---- the map --------------------------------------------------------------------------

def _doors(row: dict, rts: list[dict], gpu_arch: dict) -> list[dict]:
    home = (row["built_from"] or {}).get("home") or (row.get("revision") or {}).get("home")
    out = []
    for r in rts:
        if r.get("home") and home and _same(r["home"], home):
            out.append({"runtime": r.get("name"), "door": r.get("door"), "gpu": r.get("gpu"),
                        "arch": gpu_arch.get(r.get("gpu")), "state": r.get("state")})
    return out


def _serves_unpinned(rev: dict) -> bool:
    if not rev:
        return False
    try:
        from okuro.inference import comfy_revisions as CR

        return CR.serves_unpinned(rev)
    except Exception:  # noqa: BLE001
        return False


def _image_summary(row: dict, rts: list[dict], gpu_arch: dict) -> dict:
    s = row.get("snapshot") or {}
    rev = row.get("revision") or {}
    by_origin = {o: len(c) for o, c in (s.get("classes") or {}).items()}
    return {"tag": row["tag"], "digest": row["digest"], "pseudo": row["pseudo"],
            "family": row["family"], "arch": row["arch"], "kind": row["kind"],
            "base_digest": (row["built_from"] or {}).get("base_digest"),
            "built_at": row["built_at"], "taken_at": s.get("taken_at") or row["built_at"],
            "revision": rev.get("name"), "status": rev.get("status"),
            "serves_unpinned": _serves_unpinned(rev),
            "doors": _doors(row, rts, gpu_arch), "comfyui": s.get("comfyui_version"),
            "python": s.get("python"), "torch": s.get("torch"), "cuda": s.get("cuda"),
            "packs": [f"{p.get('name')}@{str(p.get('commit') or '')[:10]}" for p in s.get("packs") or []],
            "classes": s.get("class_count"), "classes_by_origin": by_origin,
            "loader_options": len(s.get("loader_options") or {}),
            "capability_source": s.get("source"),
            "trust": TRUST.get(s.get("source"), TRUST[SRC_NONE]),
            "home": (row["built_from"] or {}).get("home")}


def map_data(*, family: Optional[str] = None, arch: Optional[str] = None, db=None,
             refresh_rows: bool = True, gpus_: Optional[list] = None,
             runtime_info: Optional[tuple] = None, store: Optional[list] = None,
             readers: Optional[Readers] = None) -> dict:
    """Everything :func:`render_map` prints, as data. The rows are refreshed
    first (``refresh_rows``); ``runtime_info`` = :func:`runtimes`' answer,
    ``store`` = :func:`store_kinds`' (both read live when not given)."""
    d = _db(db)
    rts, basis = runtimes() if runtime_info is None else runtime_info
    built = refresh(db=d, rts=rts, readers=readers) if refresh_rows else []
    try:
        gs = gpus() if gpus_ is None else gpus_
    except Exception as exc:  # noqa: BLE001 — no nvidia-smi: no GPU section
        log.info("GPUs not readable: %s", exc)
        gs = []
    gpu_arch = {g["index"]: g["arch"] for g in gs}
    images = [_image_summary(r, rts, gpu_arch) for r in current(db=d, family=family or None)]
    if arch:
        images = [i for i in images if i["arch"] in (arch, ANY_ARCH)
                  and (i["arch"] == arch or any(dr["arch"] == arch for dr in i["doors"]))]
        gs = [g for g in gs if g["arch"] == arch]
    have = {i["digest"] for i in images}
    want = {i["base_digest"] for i in images if i["base_digest"] and i["base_digest"] not in have}
    bases = {}
    for b in want:
        try:
            r = get_row(b, db=d)
            bases[b] = {"tag": r["tag"], "digest": r["digest"], "arch": r["arch"]}
        except InfraMapError:
            bases[b] = {"tag": "(a base without a row here)", "digest": b, "arch": None}
    imaged = {dr["runtime"] for i in images for dr in i["doors"]}
    others = [r for r in rts if r.get("name") not in imaged
              and (not arch or gpu_arch.get(r.get("gpu")) == arch)]
    by_arch: dict = {}
    for i in images:
        by_arch.setdefault(i["arch"], []).append(i["digest"])
    return {"gpus": gs, "images": images, "bases": bases, "by_arch": by_arch,
            "runtime_basis": basis,
            "other_runtimes": [{k: r.get(k) for k in ("name", "door", "gpu", "state")}
                               for r in others],
            "store": store_kinds() if store is None else store,
            "refresh": built, "filter": {"family": family, "arch": arch}}


def _port(door: Optional[str]) -> str:
    return (door or "?").rsplit(":", 1)[-1]


def _door_list(doors: list[dict]) -> str:
    return " · ".join(f"{_port(dr['door'])} GPU{dr['gpu']} {dr['arch'] or '?'} {dr['runtime']} "
                      f"({dr['state']})" for dr in doors) or "none (no runtime runs it)"


def _image_block(i: dict, now: Optional[float]) -> list[str]:
    head = "base " if i["kind"] == BASE and not i["pseudo"] else ""
    tag = i["tag"] + (" (host install, no image yet)" if i["pseudo"] else "")
    role = ", serves unpinned runs" if i["serves_unpinned"] else ""
    total, core = i["classes"] or 0, i["classes_by_origin"].get("core", 0)
    return [f"- {head}{tag} · {short(i['digest'])} · {i['status'] or 'no revision'}{role}",
            f"  doors: {_door_list(i['doors'])}",
            f"  ComfyUI {i['comfyui'] or '?'} · py {i['python'] or '?'} · torch {i['torch'] or '?'} "
            f"(CUDA {i['cuda'] or '?'}) · {len(i['packs'])} packs · {total} classes (core {core}, "
            f"packs {total - core}) · {i['loader_options']} loader options",
            f"  capabilities: {i['trust']} · read {when(i['taken_at'], now)}"]


def _layer_key(i: dict) -> tuple:
    running = any(dr["state"] == "running" for dr in i["doors"])
    return (not running, not i["doors"], -(_epoch(i["built_at"]) or 0.0))


def _layers_lines(layers: list[dict], k: Optional[int], tags: bool,
                  now: Optional[float]) -> list[str]:
    if not layers:
        return []
    ordered = sorted(layers, key=_layer_key)
    shown = ordered if k is None else ordered[:k]
    out = [f"  layers on it: {len(layers)} ({len(shown)} shown — running first, then newest)"]
    for i in shown:
        doors = f" · doors {_door_list(i['doors'])}" if i["doors"] else ""
        out.append(f"  · {i['tag']} · {short(i['digest'])} · {i['status'] or 'no revision'}"
                   f"{doors} · {TRUST_SHORT.get(i['capability_source'], TRUST_SHORT[SRC_NONE])} · "
                   f"read {when(i['taken_at'], now)}")
    rest = ordered[len(shown):]
    if rest:
        names = (": " + ", ".join(i["tag"] for i in rest)) if tags else ""
        out.append(f"  · {len(rest)} more{names} — infra_provides(need) finds them by "
                   "capability; infra_snapshot(digest) shows one")
    return out


def _groups(data: dict) -> list[tuple[str, list[dict]]]:
    by: dict = {}
    for i in data["images"]:
        by.setdefault(i["arch"], []).append(i)
    order = sorted(a for a in by if a != ANY_ARCH) + ([ANY_ARCH] if ANY_ARCH in by else [])
    return [(a, by[a]) for a in order]


def _render_images(data: dict, *, k: Optional[int], tags: bool, max_blocks: Optional[int],
                   now: Optional[float]) -> list[str]:
    out = [f"Images — {len(data['images'])} current, by arch (infra_snapshot(digest) shows "
           "one in full)"]
    blocks = 0
    total_blocks = 0
    for a, imgs in _groups(data):
        gpus_ = [f"GPU{g['index']}" for g in data["gpus"] if g["arch"] == a]
        out.append(f"arch {a} — host installs without an image; their doors say which GPU runs "
                   "them" if a == ANY_ARCH else f"arch {a} — {', '.join(gpus_) or 'no GPU here'}")
        tops = [i for i in imgs if i["kind"] != LAYER]
        layers = [i for i in imgs if i["kind"] == LAYER]
        under: dict = {}
        for i in layers:
            under.setdefault(i["base_digest"], []).append(i)
        heads = [(t, under.pop(t["digest"], [])) for t in tops]
        heads += [({"stub": True, **data["bases"].get(b, {"tag": "(no base named)", "digest": b})},
                   ls) for b, ls in under.items()]
        for t, ls in heads:
            total_blocks += 1
            if max_blocks is not None and blocks >= max_blocks:
                continue
            blocks += 1
            if t.get("stub"):
                out.append(f"- base {t['tag']} · {short(t['digest'] or '')} (not itself current)")
            else:
                out.extend(_image_block(t, now))
            out.extend(_layers_lines(ls, k, tags, now))
    if total_blocks > blocks:
        out.append(f"- … {total_blocks - blocks} more image groups not shown (6 KB) — filter "
                   "by family / arch")
    if not data["images"]:
        out.append("- none: no install okuro knows has a row here (comfy_revisions lists the "
                   "ComfyUI ones)")
    return out


def _kinds_line(s: dict, top: int) -> str:
    ks = s["kinds"][:top]
    more = len(s["kinds"]) - len(ks)
    body = ", ".join(f"{k['kind']} {k['units']}·{k['size_gb']:,.0f}" for k in ks) or "—"
    return body + (f" (+{more} more)" if more > 0 else "")


def _render_map(data: dict, *, top_kinds: int, k: Optional[int], tags: bool,
                max_blocks: Optional[int], now: Optional[float]) -> str:
    f = data.get("filter") or {}
    scope = " · ".join(f"{key} {v}" for key, v in f.items() if v)
    out = [f"INFRA MAP{' (' + scope + ')' if scope else ''} — rows: infra_images · status: "
           "comfy_revisions",
           f"runtimes (states, doors): {data['runtime_basis']}", "",
           f"GPUs — nvidia-smi, read {when(time.time() if now is None else now, now)}"]
    for g in data["gpus"]:
        out.append(f"- GPU{g['index']} {g['model']} · {g['vram_gb']} GB · "
                   f"{g['arch'] or '?'} (cc {g['cap'] or '?'})")
    if not data["gpus"]:
        out.append("- not readable (nvidia-smi)")
    out.append("")
    out.extend(_render_images(data, k=k, tags=tags, max_blocks=max_blocks, now=now))
    if data["other_runtimes"]:
        out.append("other runtimes (no image row): " + ", ".join(
            f"{r['name']} door {_port(r['door'])} GPU{r['gpu']} ({r['state']})"
            for r in data["other_runtimes"]))
    for b in [b for b in data.get("refresh") or [] if b.get("error")]:
        out.append(f"- {b['revision']}: row not built ({b['error'][:160]})")
    if top_kinds:
        out.append("")
        out.append("Model store by kind (units·GiB) — okuro's cached inventory")
        for s in data["store"]:
            free = f"free {s['free_gb']:,.0f} GiB" if s.get("free_gb") is not None else "free ?"
            out.append(f"- {s['store']} ({s['tier']}, {free}, scanned "
                       f"{when(s.get('scanned_at'), now)}): {s['units']} units · "
                       f"{s['size_gb']:,.0f} GiB — {_kinds_line(s, top_kinds)}")
        if not data["store"]:
            out.append("- no model store configured")
    elif data["store"]:
        out.append("")
        out.append("Model store: left out to stay within 6 KB — model_inventory() shows it")
    out.append("")
    out.append("pseudo:sha256 = an install without an image (digest over its git state + lock + "
               "capability source). proven = a runtime's own report; UNVERIFIED = a code read, "
               "nothing ran. Next: infra_provides(need) · infra_snapshot(digest).")
    return "\n".join(out)


def render_map(data: dict, *, budget: int = MAP_BUDGET, now: Optional[float] = None) -> str:
    """The map as text, ≤ ``budget`` bytes: the store's kinds shrink first,
    then the layers listed per base, then whole image groups are cut — each
    cut said in the text."""
    plans = [dict(top_kinds=t, k=None, tags=True) for t in (8, 5, 3)]
    plans += [dict(top_kinds=1, k=k, tags=True) for k in (8, 5)]
    plans += [dict(top_kinds=0, k=k, tags=True) for k in (None, 8, 5, 3)]
    plans += [dict(top_kinds=0, k=k, tags=False) for k in (3, 1, 0)]
    for p in plans:
        text = _render_map(data, max_blocks=None, now=now, **p)
        if len(text.encode()) <= budget:
            return text
    for n in range(len(data["images"]), -1, -1):
        text = _render_map(data, top_kinds=0, k=0, tags=False, max_blocks=n, now=now)
        if len(text.encode()) <= budget:
            return text
    room = budget - len(_CUT.encode())
    return text.encode()[:max(room, 0)].decode(errors="ignore") + _CUT


# ---- provides ---------------------------------------------------------------------------

def _option_keys(images: list[dict]) -> dict:
    keys: dict = {}
    for r in images:
        s = r["snapshot"]
        for k in list(s.get("loader_options") or {}) + list(s.get("combo_options") or {}) \
                + list(s.get("file_inputs") or []) + list(s.get("dynamic_choices") or []):
            keys.setdefault(k.lower(), k)
    return keys


def _class_names(images: list[dict]) -> dict:
    names: dict = {}
    for r in images:
        for group in (r["snapshot"].get("classes") or {}).values():
            for c in group:
                names.setdefault(str(c).lower(), str(c))
    return names


def parse_need(need: str, images: list[dict]) -> dict:
    """``{kind: option | class | word, cls, input, value, text}`` from
    ``Class.input[=value]``, ``Class input [value]`` (a class id may hold
    spaces — the longest known one wins), a class id, or one word (a CLI or
    a choice value)."""
    text = re.sub(r"\s+", " ", str(need or "").strip())
    if not text:
        raise InfraMapError("name a need: a node class, 'Class input' (a loader option), or a CLI")
    classes, keys = _class_names(images), _option_keys(images)
    spaced = text.replace("=", " ").split(" ")
    for i in range(len(spaced) - 1, 0, -1):         # "Class input [value]", a known input
        cls, rest = " ".join(spaced[:i]), spaced[i:]
        key = keys.get(f"{cls}.{rest[0]}".lower())
        if key:
            c, inp = key.rsplit(".", 1)
            return {"kind": "option", "cls": c, "input": inp,
                    "value": " ".join(rest[1:]) or None, "text": text}
    if text.lower() in classes:
        return {"kind": "class", "cls": classes[text.lower()], "text": text}
    head = text.split("=", 1)
    if "." in head[0] and " " not in head[0]:       # "Class.input[=value]"
        c, inp = head[0].rsplit(".", 1)
        value = head[1].strip() if len(head) > 1 else ""
        return {"kind": "option", "cls": classes.get(c.lower(), c), "input": inp,
                "value": value or None, "text": text}
    if len(spaced) >= 2:                            # "Class input [value]", unknown here
        return {"kind": "option", "cls": classes.get(spaced[0].lower(), spaced[0]),
                "input": spaced[1], "value": " ".join(spaced[2:]) or None, "text": text}
    return {"kind": "word", "text": text}


def _who(r: dict) -> dict:
    rev = r.get("revision") or {}
    s = r["snapshot"]
    return {"tag": r["tag"], "digest": r["digest"], "arch": r["arch"],
            "status": rev.get("status"), "source": s.get("source"),
            "trust": TRUST.get(s.get("source"), TRUST[SRC_NONE]),
            "taken_at": s.get("taken_at") or r.get("built_at")}


def _hit(r: dict, q: dict) -> tuple[Optional[dict], Optional[dict]]:
    """``(hit, lack)`` of one image for a parsed need."""
    s = r["snapshot"]
    who = _who(r)
    classes = {c for g in (s.get("classes") or {}).values() for c in g}
    if q["kind"] == "class":
        origin = next((o for o, g in (s.get("classes") or {}).items() if q["cls"] in g), None)
        return ({**who, "origin": origin}, None) if origin else (None, who)
    if q["kind"] == "option":
        key = f"{q['cls']}.{q['input']}"
        opts = (s.get("loader_options") or {}).get(key)
        if opts is None:
            opts = (s.get("combo_options") or {}).get(key)
        if opts is None and key in (s.get("file_inputs") or []):
            return {**who, "file_choice": True}, None
        if opts is None and key in (s.get("dynamic_choices") or []):
            return {**who, "dynamic": True}, None
        if opts is None:
            return None, {**who, "has_class": q["cls"] in classes}
        if q.get("value") and q["value"] not in [str(o) for o in opts]:
            return None, {**who, "options": opts}
        return {**who, "options": opts}, None
    hits = [k for k, v in {**(s.get("loader_options") or {}),
                           **(s.get("combo_options") or {})}.items()
            if q["text"] in [str(o) for o in v]]
    cli = q["text"] in (s.get("clis") or [])
    if hits or cli:
        return {**who, "cli": cli, "option_of": hits[:8]}, None
    return None, who


def provides(need: str, *, db=None, refresh_rows: bool = True, family: Optional[str] = None,
             runtime_info: Optional[tuple] = None,
             readers: Optional[Readers] = None) -> dict:
    """Which CURRENT images provide ``need`` — a node class, a loader option
    (``CLIPLoader type``, optionally with a value), a CLI, or an option value.
    ``verdict``: ``found`` only when a runtime's own report shows it;
    ``unverified`` when only a code read or a file on disk does (nothing
    ran); ``not here`` when every image's runtime report lacks it; ``not
    seen`` when it is missing but some image was only code-read."""
    d = _db(db)
    rd = readers or Readers()
    if refresh_rows:
        rts = runtimes()[0] if runtime_info is None else runtime_info[0]
        refresh(db=d, rts=rts, readers=rd)
    images = current(db=d, family=family)
    q = parse_need(need, images)
    proven, unverified, lack, unknown = [], [], [], []
    for r in images:
        if r["snapshot"].get("source") == SRC_NONE:
            unknown.append(_who(r))
            continue
        hit, miss = _hit(r, q)
        if miss is not None:
            lack.append(miss)
        elif hit.get("cli") and not hit.get("option_of"):
            unverified.append({**hit, "trust": "UNVERIFIED — on disk in its venv, never run"})
        elif hit["source"] in PROVEN:
            proven.append(hit)
        else:
            unverified.append(hit)
    host = rd.host_cli(q["text"]) if q["kind"] == "word" else None
    host_installs = [_who(r) for r in images if r["pseudo"]] if host else []
    if proven:
        verdict = "found"
    elif unverified or host_installs:
        verdict = "unverified"
    elif images and all(r["snapshot"].get("source") in PROVEN for r in images):
        verdict = "not here"
    else:
        verdict = "not seen"
    close: list = []
    if verdict in ("not here", "not seen"):
        pool = list(_class_names(images).values()) + list(_option_keys(images).values())
        close = difflib.get_close_matches(q["text"].replace(" ", "."), pool, n=5, cutoff=0.6) \
            or difflib.get_close_matches(q["text"], pool, n=5, cutoff=0.6)
    return {"need": q, "verdict": verdict, "found": verdict == "found", "provides": proven,
            "unverified": unverified, "lacks": lack, "unknown": unknown, "host_path": host,
            "host_installs": host_installs, "close": close, "images": len(images)}


def _opts_line(opts: list, value: Optional[str], n: int = 6) -> str:
    vals = [str(o) for o in opts]
    tail = vals[-n:]
    if value and value in vals and value not in tail:
        tail = tail[1:] + [value]
    return f"{len(vals)} options: " + ("… " if len(vals) > len(tail) else "") + ", ".join(tail)


_VERDICT = {
    "found": "FOUND — a runtime's own report shows it",
    "unverified": "UNVERIFIED — only a code read or a file on disk shows it; nothing ran",
    "not here": "NOT HERE — every current image's runtime report lacks it",
    "not seen": "NOT SEEN — no current image shows it, but some were only code-read (a node a "
                "pack registers at import time is not seen)"}


def render_provides(res: dict, *, now: Optional[float] = None) -> str:
    q = res["need"]
    what = {"option": f"{q.get('cls')}.{q.get('input')}"
                      + (f" = {q['value']}" if q.get("value") else "") + " (an input's choices)",
            "class": f"{q.get('cls')} (a node class)",
            "word": f"{q['text']} (a node class, a CLI or a choice value)"}[q["kind"]]
    out = [f"need: {what} — over {res['images']} current image(s)",
           f"verdict: {_VERDICT[res['verdict']]}"]

    def line(mark: str, h: dict, tail: str = "") -> str:
        return (f"{mark} {h['tag']} · {short(h['digest'])} · arch {h['arch']} · {h['status']} · "
                f"{h['trust']} · read {when(h['taken_at'], now)}{tail}")

    for mark, group in (("+", res["provides"]), ("~", res["unverified"])):
        for h in group:
            tail = ""
            if h.get("options") is not None:
                tail += f" — {_opts_line(h['options'], q.get('value'))}"
            if h.get("file_choice"):
                tail += " — a model-file choice: it lists the model store, not the image"
            if h.get("dynamic"):
                tail += " — its choices are known only to a running runtime (not read here)"
            if h.get("origin"):
                tail += f" — in {h['origin']}"
            if h.get("cli"):
                tail += " — on its venv PATH"
            if h.get("option_of"):
                tail += f" — a choice of {', '.join(h['option_of'])}"
            out.append(line(mark, h, tail))
    for h in res["lacks"]:
        tail = " — not a choice value or venv CLI there" if q["kind"] == "word" else " — lacks it"
        if h.get("options") is not None:
            tail += f" ({_opts_line(h['options'], None)})"
        if h.get("has_class") is True:
            tail += " (has the class; that input is not a choice there)"
        out.append(line("-", h, tail))
    for h in res["unknown"]:
        out.append(line("?", h, " — no capability reading"))
    if res.get("host_path"):
        who = ", ".join(h["tag"] for h in res.get("host_installs") or [])
        out.append(f"~ host PATH: {res['host_path']} — UNVERIFIED, on disk, never run; the host "
                   f"installs ({who or 'none current'}) see it, a container image does not")
    if res["close"]:
        out.append(f"close: {', '.join(res['close'])}")
    return "\n".join(out)


# ---- one row in full ------------------------------------------------------------------

def snapshot_view(digest: str, *, db=None, classes: bool = False,
                  filter: Optional[str] = None) -> dict:  # noqa: A002 — the tool's word
    """One row; class names and the non-loader choices only with ``classes``
    or a ``filter`` (case-insensitive, over class names and option keys)."""
    row = get_row(digest, db=db)
    s = dict(row["snapshot"])
    text = str(filter or "").lower()
    if text or classes:
        s["classes"] = {o: [c for c in g if text in c.lower()]
                        for o, g in (s.get("classes") or {}).items()}
        s["classes"] = {o: g for o, g in s["classes"].items() if g}
        s["combo_options"] = {k: v for k, v in (s.get("combo_options") or {}).items()
                              if text in k.lower()} if text else s.get("combo_options")
        s["loader_options"] = {k: v for k, v in (s.get("loader_options") or {}).items()
                               if text in k.lower()} if text else s.get("loader_options")
        for key in ("file_inputs", "dynamic_choices"):
            s[key] = [k for k in s.get(key) or [] if text in k.lower()]
    else:
        s["classes"] = {o: len(g) for o, g in (s.get("classes") or {}).items()}
        for key in ("combo_options", "file_inputs", "dynamic_choices"):
            s[key] = len(s.get(key) or [])
    return {**{k: v for k, v in row.items() if k not in ("snapshot", "_n")}, "snapshot": s}


def render_snapshot(view: dict, *, now: Optional[float] = None) -> str:
    s = view["snapshot"]
    bf = view.get("built_from") or {}
    lock = bf.get("lock") or {}
    git = bf.get("git") or {}
    out = [f"{view['digest']}" + (" (PSEUDO: an install without an image)" if view["pseudo"] else ""),
           f"tag {view['tag']} · family {view['family']} · arch {view['arch']} · kind {view['kind']} "
           f"· row built {when(view['built_at'], now)} · by {(view.get('built_by') or {}).get('how')}",
           f"built from: home {bf.get('home')} · revision {bf.get('revision')} · lock "
           f"{lock.get('ref')} @ {str(lock.get('commit') or '')[:12]} · torch {lock.get('torch')} "
           f"· base {bf.get('base_digest') or '—'} · layer {bf.get('layer_yaml') or '—'}",
           "git state: ComfyUI @ " + str(git.get("commit") or "unreadable")[:12] + " · packs "
           + (", ".join(f"{n}@{str(c or 'no .git')[:10]}" for n, c in (git.get("packs") or {}).items())
              or "none"),
           f"capabilities: {TRUST.get(s.get('source'), TRUST[SRC_NONE])} · read "
           f"{when(s.get('taken_at') or view['built_at'], now)} — {s.get('source_note')}",
           f"ComfyUI {s.get('comfyui_version')} · py {s.get('python')} · torch {s.get('torch')} "
           f"(CUDA {s.get('cuda')}) · {s.get('class_count')} classes",
           "packs (lock): " + (", ".join(f"{p.get('name')}@{str(p.get('commit') or '')[:10]}"
                                         for p in s.get("packs") or []) or "none")]
    cl = s.get("classes") or {}
    if cl and isinstance(next(iter(cl.values())), int):
        out.append("classes by origin: " + ", ".join(f"{o} {n}" for o, n in cl.items()))
    else:
        for o, g in cl.items():
            out.append(f"classes in {o} ({len(g)}): " + ", ".join(g))
    out.append(f"loader options ({len(s.get('loader_options') or {})}):")
    for k, v in (s.get("loader_options") or {}).items():
        out.append(f"  {k}: " + ", ".join(str(o) for o in v))
    co = s.get("combo_options")
    if isinstance(co, dict):
        out.append(f"other choices ({len(co)}):")
        for k, v in co.items():
            out.append(f"  {k}: " + ", ".join(str(o) for o in v))
    else:
        out.append(f"other choices: {co} (pass classes=true or a filter to list them)")
    for key, label in (("file_inputs", "model-file choices"),
                       ("dynamic_choices", "choices only a running runtime knows")):
        v = s.get(key)
        out.append(f"{label}: {v if isinstance(v, int) else ', '.join(v or []) or 'none'}")
    out.append("venv CLIs (on disk, not run): " + (", ".join(s.get("clis") or []) or "none"))
    return "\n".join(out)


__all__ = ["ANY_ARCH", "ARCHES", "BASE", "FAMILY_COMFYUI", "InfraMapError", "LAYER", "MAP_BUDGET",
           "PROVEN", "PSEUDO_PREFIX", "Readers", "SOURCE_RANK", "SRC_LIVE", "SRC_NONE",
           "SRC_SNAPSHOT", "SRC_SOURCE", "TRUST", "arch_of", "current", "get_row", "git_state",
           "gpus", "identity_id", "insert", "install_identity", "lock_id", "lock_identity",
           "map_data", "parse_need", "provides", "pseudo_digest", "refresh", "render_map",
           "render_provides", "render_snapshot", "rows", "runtime_reading", "runtimes", "shape",
           "short", "snapshot_view", "source_reading", "store_kinds", "when"]
