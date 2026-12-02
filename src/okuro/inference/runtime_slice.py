# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: ONE host-RAM budget for every GPU runtime okuro starts. Each
#          systemd-user runtime (okuro-comfyui@<i>, an operator's own model servers,
#          ...) is placed in okuro-runtimes.slice by a drop-in written before
#          its start; the slice carries MemoryMax / MemorySwapMax and NO
#          MemoryHigh throttle zone (MemoryHigh=infinity; high_gb is the broker's
#          admission line, 4 GB under the cap).
#          The class it closes: "GPU runtimes size their host RAM against the
#          whole machine, unaware of each other" — measured 2026-11-15, two
#          ComfyUI instances each peaked at 83-84 GB on a 128 GB box (ComfyUI
#          v0.38 --cache-ram default: inactive cache up to 100 % of system RAM),
#          so the kernel reclaimed and swapped constantly (~33k cross-CPU TLB
#          flush IPIs/s, 23M file refaults, terminals 20+ GB in swap).
# index:
#   SLICE / DROPIN_NAME / def budget / def slice_text / def dropin_text
#   def unit_dir / def ensure_slice / def place
#   R9 per-runtime fences: FENCE_MEASURE / FENCE_ENFORCE / def fence_mode (read once
#     per process, OD22) / fence_gb / unit_cgroup / fence_step (the unit's own
#     memory.max, written directly: raised before a job runs, lowered never
#     below memory.current + 1 GiB, a failed raise opens it; measure = simulated)
#   processes okuro spawns itself (llama engines): def scope_argv (systemd-run
#     --user --scope --slice: same PID, kill/wait unchanged) / scope_failed /
#     forget_scope · containers: def container_memory (docker --memory cap)
# AGENT_HEADER_END -->
"""One shared host-RAM budget for okuro's GPU runtimes.

**Why a slice, not a per-unit limit.** The runtimes are not independent: two
ComfyUI instances (one per GPU) run at the same time and each caches models in
host RAM until *the machine* runs low. A per-unit cap still lets N units add
up past the RAM; one parent slice caps their SUM, and the rest of the box
(desktop, terminals, okuro's own services, page cache) keeps the reserve.

**Why ComfyUI cooperates.** ComfyUI (``comfy/system_memory.py``) reads
``memory.max`` of every cgroup in its lineage and takes the smallest as its
RAM size and headroom. With the slice capped, every instance sees the shared
budget and frees its own caches / pinned copies before the kernel has to
reclaim — instead of evicting the desktop's pages.

**Placement.** :func:`place` writes ``okuro-runtimes.slice`` (budget from
:func:`budget`) and a drop-in ``<unit>.d/okuro-runtime-slice.conf`` with
``Slice=okuro-runtimes.slice`` for the unit about to start, then reloads
systemd when anything changed. A unit that is already running moves at its
next start (systemd applies ``Slice=`` at start). Idempotent.

**Config** (``gpu.runtime_memory``, all optional)::

    enabled: true        # false = no slice, no drop-ins (existing ones stay)
    reserve_gb: 32       # RAM kept OUT of the budget (default: 25 %, >= 24 GB)
    max_gb: 96           # explicit budget, overrides reserve_gb
    swap_gb: 4           # swap the runtimes may use together (default 4)

Swap is capped low on purpose: model weights swapped out and back in are
slower than re-reading them from the model disk, and swap-ins stall every
process that waits on the same pages.

**Processes okuro spawns itself** (llama-server / vLLM engines, started by
``engine._default_spawn`` inside okuro-gpu's or okuro-daemon's cgroup) join
the same slice through :func:`scope_argv`: ``systemd-run --user --scope
--slice=okuro-runtimes.slice --collect`` registers a transient scope for its
OWN pid and then ``exec``s the command — so the pid okuro holds IS the
engine's, and ``terminate`` / ``kill`` / ``poll`` / ``returncode`` and the
broker's dead-holder reaping work unchanged. The scope is named
``okuro-lease-<lease>`` (gpu_holders links its processes to the lease). Off
switch, missing ``systemd-run`` or no user bus → the command runs as before,
outside the budget, and the reason is logged once.

**Containers cannot join it.** A Docker container's cgroup is created by the
ROOT docker daemon under the system manager's tree
(``/system.slice/docker-<id>.scope``); the user manager's slice
(``user@<uid>.service/okuro-runtimes.slice``) is not a parent it can name. A
container therefore gets the equivalent PER-CONTAINER limit:
:func:`container_memory` = the slice's ``MemoryMax`` — one container can never
take more than every runtime together may, and with ``--memory-swap`` equal
to it, no swap at all (stricter than the slice's swap allowance). What it does
NOT give: the sum of containers + slice is not capped as one.
"""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger(__name__)

SLICE = "okuro-runtimes.slice"
DROPIN_NAME = "okuro-runtime-slice.conf"
#: Override of the systemd --user unit directory (tests, other layouts).
UNIT_DIR_ENV = "OKURO_SYSTEMD_USER_DIR"
#: ``off`` = no placement at all (the test sandbox sets it: a test that builds
#: a real backend must not write the live unit dir or reload systemd).
SWITCH_ENV = "OKURO_RUNTIME_SLICE"
_HEADER = "# written by okuro (inference/runtime_slice) — do not edit, set gpu.runtime_memory"

GIB = 1024 ** 3
#: Default reserve: this share of the RAM, never below the floor.
RESERVE_SHARE = 0.25
RESERVE_FLOOR_GB = 24.0
#: The soft limit (reclaim pressure inside the slice) sits this far below the
#: hard one, so ComfyUI's own release path runs before the kernel OOM-kills.
HIGH_GAP_GB = 4.0
SWAP_DEFAULT_GB = 4.0
#: A budget below this is a misconfiguration, not a budget: refuse it.
MIN_BUDGET_GB = 8.0


def _mem_total_bytes() -> int:
    with open("/proc/meminfo", encoding="ascii") as f:
        for line in f:
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024
    raise OSError("MemTotal missing in /proc/meminfo")


def _cfg(conv: Optional[dict]) -> dict:
    from okuro.inference.gpu_governor import _conv

    got = _conv("gpu.runtime_memory", None, conv)
    return got if isinstance(got, dict) else {}


def budget(conv: Optional[dict] = None, *, total_bytes: Optional[int] = None) -> Optional[dict]:
    """The slice's limits in whole GiB, or None when disabled.

    ``max`` = ``max_gb`` if set, else RAM minus ``reserve_gb`` (default 25 %
    of RAM, at least 24 GB); ``high`` = max - 4 GB (at least 90 % of max) —
    the broker's admission line, NOT a kernel throttle (see :func:`slice_text`);
    ``swap`` = ``swap_gb`` (default 4). Raises ValueError for a budget that
    leaves less than :data:`MIN_BUDGET_GB` or exceeds the RAM."""
    if os.environ.get(SWITCH_ENV, "").strip().lower() == "off":
        return None
    cfg = _cfg(conv)
    if cfg.get("enabled") is False:
        return None
    total = int(total_bytes if total_bytes is not None else _mem_total_bytes())
    total_gb = total / GIB
    if cfg.get("max_gb") is not None:
        max_gb = float(cfg["max_gb"])
    else:
        reserve = cfg.get("reserve_gb")
        reserve_gb = (float(reserve) if reserve is not None
                      else max(RESERVE_FLOOR_GB, total_gb * RESERVE_SHARE))
        max_gb = total_gb - reserve_gb
    if max_gb < MIN_BUDGET_GB or max_gb > total_gb:
        raise ValueError(f"gpu.runtime_memory: budget {max_gb:.1f} GB is outside "
                         f"{MIN_BUDGET_GB:.0f}..{total_gb:.1f} GB (RAM)")
    max_g = int(max_gb)
    high_g = int(max(max_gb * 0.9, max_gb - HIGH_GAP_GB))
    swap_g = int(float(cfg.get("swap_gb", SWAP_DEFAULT_GB)))
    if swap_g < 0:
        raise ValueError("gpu.runtime_memory.swap_gb must be >= 0")
    return {"max_gb": max_g, "high_gb": high_g, "swap_gb": swap_g,
            "ram_gb": round(total_gb, 1)}


def slice_text(b: dict) -> str:
    """The slice: a HARD cap only — no MemoryHigh throttle zone.

    ``high_gb`` stays the broker's ADMISSION line (it admits RAM up to it, 4 GB
    under the cap); the kernel is not told to throttle there. Measured
    2026-11-16 with MemoryHigh 88G under MemoryMax 92G: 37,778 high events in
    52 min, an 89-min crawl of a 16-min video, and the throttle stalls raised
    memory pressure on user@.service until systemd-oomd killed a runtime.
    ComfyUI sizes its caches against ``memory.max`` (it never sees ``high``),
    so the throttle zone only ever stalled it before its own release ran. At
    the hard cap the kernel reclaims the slice's file cache first (cheap,
    clean pages) and stalls nothing on purpose."""
    return (f"{_HEADER}\n"
            "[Unit]\n"
            "Description=okuro GPU runtimes — one shared host-RAM budget\n\n"
            "[Slice]\n"
            "MemoryAccounting=yes\n"
            "MemoryHigh=infinity\n"
            f"MemoryMax={b['max_gb']}G\n"
            f"MemorySwapMax={b['swap_gb']}G\n")


def _live_properties(b: dict) -> list[str]:
    """The slice's limits as ``systemctl set-property`` arguments — applied to
    the RUNNING slice too (a rewritten unit file alone waits for a restart)."""
    return ["MemoryHigh=infinity", f"MemoryMax={b['max_gb']}G", f"MemorySwapMax={b['swap_gb']}G"]


def dropin_text() -> str:
    return f"{_HEADER}\n[Service]\nSlice={SLICE}\n"


def unit_dir() -> Path:
    env = os.environ.get(UNIT_DIR_ENV, "").strip()
    if env:
        return Path(env).expanduser()
    return Path.home() / ".config" / "systemd" / "user"


def _run(argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return 126, str(exc)
    return p.returncode, (p.stdout + p.stderr).strip()


def _write_if_changed(path: Path, text: str) -> bool:
    try:
        if path.read_text() == text:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    tmp.replace(path)
    return True


def ensure_slice(*, conv: Optional[dict] = None, run: Callable = _run,
                 directory: Optional[Path] = None,
                 total_bytes: Optional[int] = None) -> Optional[dict]:
    """Write ``okuro-runtimes.slice`` with the current budget (daemon-reload
    when it changed). Returns ``{budget, slice_written}`` — None when disabled."""
    b = budget(conv, total_bytes=total_bytes)
    if b is None:
        return None
    d = Path(directory) if directory is not None else unit_dir()
    written = _write_if_changed(d / SLICE, slice_text(b))
    if written:
        rc, msg = run(["systemctl", "--user", "daemon-reload"])
        if rc != 0:
            log.warning("runtime slice: daemon-reload failed (rc %s): %s", rc, msg[:200])
        rc, msg = run(["systemctl", "--user", "set-property", "--runtime", SLICE,
                       *_live_properties(b)])
        if rc != 0:
            log.warning("runtime slice: live limits not applied (rc %s): %s", rc, msg[:200])
    return {"budget": b, "slice_written": written}


#: What systemd-run prints when it could not register the scope (it exits
#: before exec'ing the command): the spawn falls back to no scope.
SCOPE_FAILED = ("failed to start transient scope", "failed to connect to bus",
                "failed to create bus connection", "systemd-run: command not found")
#: A scope that could not be used is not tried again for this long.
SCOPE_RETRY_S = 600.0
_scope_state: dict = {"ok": None, "at": 0.0, "why": ""}


def _bus_ok() -> bool:
    import shutil

    run_dir = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    return bool(shutil.which("systemd-run")) and (run_dir / "bus").exists()


def _bus_env(env: dict) -> dict:
    run_dir = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    out = dict(env)
    out.setdefault("XDG_RUNTIME_DIR", str(run_dir))
    out.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={run_dir / 'bus'}")
    return out


def forget_scope(why: str, *, clock: Callable[[], float] = None) -> None:
    """The scope could not be used (``systemd-run`` said so): spawn without
    it for :data:`SCOPE_RETRY_S`."""
    import time

    _scope_state.update(ok=False, at=(clock or time.time)(), why=str(why)[:200])
    log.warning("runtime slice: engines start OUTSIDE %s for %.0f s — %s", SLICE,
                SCOPE_RETRY_S, why)


def scope_failed(text: str) -> bool:
    """Did ``systemd-run`` refuse the scope (its own words in a log)?"""
    low = str(text or "").lower()
    return any(m in low for m in SCOPE_FAILED)


def scope_argv(cmd: list, env: dict, *, unit: str, description: str = "",
               conv: Optional[dict] = None, run: Callable = _run,
               directory: Optional[Path] = None, total_bytes: Optional[int] = None,
               bus_ok: Optional[Callable[[], bool]] = None,
               clock: Callable[[], float] = None) -> tuple[list, dict, Optional[str]]:
    """``(argv, env, why_not)`` to spawn ``cmd`` inside :data:`SLICE`.

    Placed: ``argv`` = ``systemd-run --user --scope --quiet --collect
    --slice=… --unit=<unit> -- cmd`` (systemd-run execs ``cmd`` in its own
    pid), ``env`` carries the user bus, ``why_not`` None. Not placed (off
    switch / disabled, no systemd-run or user bus, a recent refusal, the slice
    unwritable): ``cmd`` and ``env`` unchanged and the reason."""
    import time

    now = (clock or time.time)()
    if _scope_state["ok"] is False and now - float(_scope_state["at"]) < SCOPE_RETRY_S:
        return list(cmd), dict(env), f"scope refused recently: {_scope_state['why']}"
    try:
        made = ensure_slice(conv=conv, run=run, directory=directory, total_bytes=total_bytes)
    except (OSError, ValueError) as exc:
        return list(cmd), dict(env), f"slice not written: {exc}"
    if made is None:
        return list(cmd), dict(env), "gpu.runtime_memory is off"
    if not (bus_ok or _bus_ok)():
        return list(cmd), dict(env), "no systemd-run or no user bus"
    unit = unit if unit.endswith(".scope") else f"{unit}.scope"
    argv = ["systemd-run", "--user", "--scope", "--quiet", "--collect", f"--slice={SLICE}",
            f"--unit={unit}"]
    if description:
        argv.append(f"--description={description}"[:200])
    _scope_state.update(ok=True, at=now, why="")
    return argv + ["--", *cmd], _bus_env(env), None


def container_memory(conv: Optional[dict] = None, *,
                     total_bytes: Optional[int] = None) -> Optional[str]:
    """The per-container memory cap a GPU runtime container gets (docker
    ``--memory``): the slice's ``MemoryMax`` as ``"<n>g"`` — None when the
    budget is off or invalid (no cap from here; the container's own stays)."""
    try:
        b = budget(conv, total_bytes=total_bytes)
    except (OSError, ValueError) as exc:
        log.warning("runtime slice: no container memory cap — %s", exc)
        return None
    return f"{int(b['max_gb'])}g" if b else None


# ---- R9: a fence per runtime (slotline step 3a; enforced safely: slotline R9) ----
#: ``gpu.runtime_memory.fence``: ``measure`` (default, OD3 — host RAM is measured
#: before any hard cap) runs every fence decision on a SIMULATED fence and
#: writes nothing; ``enforce`` writes it as the unit's own ``memory.max``.
FENCE_MEASURE, FENCE_ENFORCE = "measure", "enforce"
FENCE_MARGIN_GB = 1.0
FENCE_MARGIN_FRACTION = 0.10
#: A fence is lowered never closer than this above what its unit uses NOW
#: (``memory.current``): a limit under usage makes the kernel reclaim at once,
#: or OOM-kill when it cannot (memory_max_write).
FENCE_LOWER_GAP_GB = 1.0
#: A lowering smaller than this is not written (no churn on every pass).
FENCE_LOWER_STEP_GB = 0.5
#: Where the cgroup v2 tree and /proc are read (tests point them at a fake tree).
CGROUP_ROOT = Path("/sys/fs/cgroup")
PROC_ROOT = Path("/proc")
#: the live config's fence mode, read once per process (OD22: a switch takes
#: effect at the service's next drain-restart, never as a live flip)
_FENCE_AT_START: dict = {}


def _fence_mode_of(conv: Optional[dict]) -> str:
    v = str(_cfg(conv).get("fence") or FENCE_MEASURE).strip().lower()
    return FENCE_ENFORCE if v == FENCE_ENFORCE else FENCE_MEASURE


def fence_mode(conv: Optional[dict] = None) -> str:
    """``measure`` (default) or ``enforce``. From the live config (``conv``
    None) it is read ONCE per process (OD22); an explicit ``conv`` is read as
    given."""
    if conv is not None:
        return _fence_mode_of(conv)
    if "mode" not in _FENCE_AT_START:
        _FENCE_AT_START["mode"] = _fence_mode_of(None)
    return _FENCE_AT_START["mode"]


def fence_gb(booked_gb: float, *, resident_gb: Optional[float] = None,
             budget: Optional[dict] = None) -> float:
    """A runtime's OWN memory.max inside the slice (R9): its booked host RAM
    + max(1 GB, 10 %) — so a runtime that overshoots its booking fails
    itself, not its neighbour (R10's rule for RAM) and ComfyUI, which sizes
    its RAM cache against the smallest memory.max of its lineage, keeps its
    cache inside its booking. Never below what it holds now + the same margin
    (a fence under its resident set makes the kernel reclaim or kill it),
    never above the slice's MemoryMax."""
    def pad(x: float) -> float:
        return float(x) + max(FENCE_MARGIN_GB, FENCE_MARGIN_FRACTION * float(x))

    want = pad(booked_gb)
    if resident_gb is not None:
        want = max(want, pad(resident_gb))
    if budget:
        want = min(want, float(budget["max_gb"]))
    return round(want, 2)


def unit_cgroup(unit: str, pid: int) -> Optional[Path]:
    """The cgroup directory of systemd unit ``unit`` that process ``pid`` runs
    in — the ancestor of the pid's cgroup named ``unit`` inside :data:`SLICE`
    — or None (not in the slice, not that unit, unreadable). Read from the
    pid, so it is always the LIVE cgroup: a restarted unit has a new one."""
    try:
        text = (PROC_ROOT / str(int(pid)) / "cgroup").read_text()
    except (OSError, ValueError):
        return None
    for line in text.splitlines():
        if not line.startswith("0::"):
            continue
        parts = [p for p in line[3:].strip().split("/") if p]
        if SLICE not in parts or str(unit) not in parts:
            return None
        path = CGROUP_ROOT.joinpath(*parts[:parts.index(str(unit)) + 1])
        return path if (path / "memory.max").exists() else None
    return None


def _read_gb(path: Path) -> Optional[float]:
    """A cgroup memory file in GiB: ``max`` → inf; None when unreadable."""
    try:
        raw = path.read_text().split()[0]
    except (OSError, IndexError):
        return None
    if raw == "max":
        return float("inf")
    try:
        return int(raw) / GIB
    except ValueError:
        return None


def _write_limit(cg: Path, gb: Optional[float]) -> Optional[str]:
    """Write ``memory.max`` of ``cg`` (None = ``max``, no own limit). The
    error text, or None when written."""
    try:
        (cg / "memory.max").write_text("max" if gb is None else str(int(float(gb) * GIB)))
    except OSError as exc:
        return str(exc)[:200]
    return None


def open_fence(cg: Path) -> dict:
    """Open the unit's own limit (``memory.max`` → ``max``) when it carries
    one — a unit okuro no longer fences (no lease of its own, a rollback to
    measure, gone from the config) must not keep a fence nothing raises.
    ``{was_gb (inf = already open, None = unreadable), opened, error?}``."""
    was = _read_gb(cg / "memory.max")
    out: dict = {"was_gb": was, "opened": False}
    if was is None or was == float("inf"):
        return out
    err = _write_limit(cg, None)
    out["opened"] = err is None
    if err is not None:
        out["error"] = err
        log.warning("runtime fence %s: its %.1f GB limit could not be opened — %s", cg.name,
                    was, err)
    return out


def fence_step(cg: Path, booked_gb: float, *, budget: Optional[dict], mode: str, grant: bool,
               live_gb: Optional[float] = None, peak_gb: Optional[float] = None) -> dict:
    """ONE fence decision for the unit whose cgroup is ``cg`` — the only place
    a runtime's own ``memory.max`` is written (R9). The caller holds its fence
    lock around this call: it only reads and writes cgroup files.

    - RAISE to ``target`` = :func:`fence_gb` of the BOOKING alone (booked +
      margin; at the slice's max = no own limit) when it is above the fence
      in force: at once, also at ``grant`` (the job has not run yet). What
      the unit holds or uses NEVER raises it — a fence that follows the
      resident set follows the runaway it exists to stop (R9 review B1).
      A raise that cannot be written opens the fence (``max``: the slice
      still caps the sum) — fail open.
    - SET at a ``grant`` on an OPEN fence (a cold start's fresh cgroup, or
      one a would-hit just re-opened): max(floor, memory.current +
      :data:`FENCE_LOWER_GAP_GB`) — the first job is fenced (counted, in
      measure) from its start, never below what the unit uses.
    - LOWER (never at ``grant``): only to the floor max(fence_gb(booked,
      resident), memory.current + :data:`FENCE_LOWER_GAP_GB`) and only when
      that cuts at least :data:`FENCE_LOWER_STEP_GB` — never below what the
      unit holds or uses. Usage unknown → no lowering.
    - ``measure``: the same decisions on the SIMULATED fence ``live_gb``
      (None = open); nothing is written — except that a limit an earlier
      ``enforce`` left in the live cgroup is opened (``cleared``): a rollback
      to measure must not leave a fence that nothing raises any more.
      ``would_hit`` (at a ``grant`` against the fence before its raise):
      memory.current at the pass, or the
      open job's resident ``peak_gb`` NEW since the last pass (its 1 s
      watch — a spike between passes, review B2), is above the simulated
      fence; ``kill`` when a resident reading (anon + shmem now, or that
      peak) is above it — an OOM under enforce, not only a reclaim. The
      simulated fence then re-opens, as the failed unit's cgroup would.
    - memory.max unreadable under ``enforce``: nothing is decided (unknown).

    Returns ``{fence_gb (in force after; inf = open), action (raise | set | lower |
    keep | open), wrote, used_gb, resident_gb, target_gb, floor_gb,
    would_hit, kill, error?}``."""
    from okuro.inference.gpu_peaks import cgroup_resident_gb

    inf = float("inf")
    used = _read_gb(cg / "memory.current")
    resident = cgroup_resident_gb(cg)

    def capped(gb: float) -> float:
        return inf if budget and gb >= float(budget["max_gb"]) - 1e-9 else gb

    target = capped(fence_gb(float(booked_gb or 0.0), budget=budget))
    floor = capped(fence_gb(float(booked_gb or 0.0), resident_gb=resident, budget=budget))
    enforce = mode == FENCE_ENFORCE
    live = _read_gb(cg / "memory.max") if enforce else (inf if live_gb is None else float(live_gb))
    out = {"fence_gb": live, "action": "keep", "wrote": False, "used_gb": used,
           "resident_gb": resident, "target_gb": target, "floor_gb": floor, "would_hit": False,
           "kill": False, "mode": mode, "peak_gb": peak_gb}
    if live is None:
        out["error"] = "memory.max unreadable"
        return out
    if not enforce:
        got = open_fence(cg)                           # a rollback from enforce: open it
        if got["was_gb"] is not None and got["was_gb"] != inf:
            out["cleared"] = got["opened"]
            if got.get("error"):
                out["error"] = got["error"]
    if not enforce and live != inf and (
            (used is not None and used > live) or (peak_gb is not None and peak_gb > live)):
        # also at a grant: judged against the fence in force BEFORE its raise
        out["would_hit"] = True
        out["hit_fence_gb"] = live
        out["kill"] = max(resident or 0.0, float(peak_gb or 0.0)) > live
        live = inf                                     # as a failed unit's new cgroup
        out["fence_gb"] = inf
    new: Optional[float] = None
    if target > live + 1e-9:
        new, out["action"] = target, "raise"
    elif grant and live == inf and used is not None:
        # an OPEN fence at a grant — a fresh cgroup (cold start) or one just
        # re-opened by a would-hit: the job is fenced (or, in measure, counted)
        # from its start, never below what the unit uses (review N1/N2)
        cand = max(floor, used + FENCE_LOWER_GAP_GB)
        if cand != inf:
            new, out["action"] = cand, "set"
    elif not grant and used is not None:
        cand = max(floor, used + FENCE_LOWER_GAP_GB)
        if cand <= live - FENCE_LOWER_STEP_GB:
            new, out["action"] = cand, "lower"
    if new is None:
        return out
    if not enforce:
        out["fence_gb"] = new
        return out
    err = _write_limit(cg, None if new == inf else new)
    if err is None:
        out.update(fence_gb=new, wrote=True)
        return out
    out["error"] = err
    if out["action"] == "raise":
        # fail open: a fence that cannot be raised must not stay under the job
        err2 = _write_limit(cg, None)
        out.update(action="open", fence_gb=inf if err2 is None else live, wrote=err2 is None)
        if err2 is not None:
            out["error"] = f"{err}; opening it failed too: {err2}"
    log.warning("runtime fence %s: %s to %s not written — %s", cg.name, out["action"],
                "max" if new == inf else f"{new:.1f} GB", out["error"])
    return out


def place(unit: str, *, conv: Optional[dict] = None, run: Callable = _run,
          directory: Optional[Path] = None, total_bytes: Optional[int] = None) -> dict:
    """Put ``unit`` (a systemd --user service) into :data:`SLICE` and keep the
    slice's budget current. Returns what was written. Disabled → nothing.

    Only a ``.service`` is placed: ``Slice=`` belongs to [Service] here, and a
    socket/target/timer runtime target is not a process holder."""
    b = budget(conv, total_bytes=total_bytes)
    if b is None:
        return {"placed": False, "reason": "gpu.runtime_memory.enabled is false"}
    unit = str(unit)
    if not unit.endswith(".service"):
        return {"placed": False, "reason": f"{unit}: not a .service"}
    d = Path(directory) if directory is not None else unit_dir()
    slice_written = _write_if_changed(d / SLICE, slice_text(b))
    dropin_written = _write_if_changed(d / f"{unit}.d" / DROPIN_NAME, dropin_text())
    out = {"placed": True, "unit": unit, "slice": SLICE, "budget": b,
           "slice_written": slice_written, "dropin_written": dropin_written}
    if slice_written or dropin_written:
        rc, msg = run(["systemctl", "--user", "daemon-reload"])
        out["daemon_reload_rc"] = rc
        if rc != 0:
            log.warning("runtime slice: daemon-reload failed (rc %s): %s", rc, msg[:200])
        if slice_written:
            rc, msg = run(["systemctl", "--user", "set-property", "--runtime", SLICE,
                           *_live_properties(b)])
            if rc != 0:
                log.warning("runtime slice: live limits not applied (rc %s): %s", rc, msg[:200])
        log.info("runtime slice: %s in %s (max %sG, admits to %sG, swap %sG)%s", unit, SLICE,
                 b["max_gb"], b["high_gb"], b["swap_gb"],
                 " — budget updated" if slice_written else "")
    return out
