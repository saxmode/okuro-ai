# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Who holds each GPU, decided by IDENTITY and LEASE MEMBERSHIP — never
#          by command-line substrings. Every VRAM holder gets exactly one class:
#          leased · governed · okuro · desktop · user_program. Also links each
#          active lease to the processes whose VRAM it books (attribution), the
#          input of real-use booking (gpu_booking) and the user-program log.
# index:
#   classes / lease kinds / config readers (desktop allow-list, lease links)
#   def okuro_app              (okuro's desktop app scope counts as okuro)
#   def lease_kind             (standing (also a RESIDENT lease) | gaso | runtime | engine |
#                               own-comfyui | lease)
#   def identity_key           (container / unit / exe — stable across pids)
#   def attribution_v2         (gpu.slotline.attribution_v2: holder groups, unknown ≠ 0)
#   def classify               (rows by GPU × leases → class, lease_id(s), link)
#   def attribution            (lease → GB its linked holders really hold; split; unknown)
#   def classify_live          (one live read: NVML + cgroup + ledger; no subprocess)
# AGENT_HEADER_END -->
"""GPU holders by identity and lease membership.

A process is **leased** when it is linked to an active broker lease by
something measurable:

==================  ========================================================
link                means
==================  ========================================================
engine registry     okuro started it for that lease (``engines.lease_id``)
lease unit          it runs in the transient unit ``okuro-lease-<lease id>``
                    (``okuro gpu run``): every process of the job, however
                    it was spawned or re-parented
lease label         it runs in a container labelled ``okuro.lease=<lease id>``
                    (``okuro gpu run --docker``)
holder pid          it IS the lease's holder process
holder's container  it runs in the same Docker container as the holder
holder's unit       it runs in the same systemd unit as the holder (not the
                    per-user manager ``user@N.service``, which runs everything
                    a desktop user starts)
child of holder     the holder is one of its ancestors
rule N              ``conventions.gpu.lease_links[N]``: the holder matches
                    ``holder`` and the process matches ``owns`` — for a
                    client whose GPU work runs in a container a daemon starts
                    (no process ancestry crosses the container runtime)
==================  ========================================================

A process that names its own lease (engine registry, lease unit or label)
links to that lease only, never to another by a looser tie.

Before slotline WP E2 (and with ``gpu.slotline.attribution_v2`` off): a holder
with several leases on one card links nothing by the looser ties
(container, unit, child, rule), and its own process links to the OLDEST of
them — the whole process on one lease (p0 S1-12: a 4.5 GB STT lease booked
at 16.52). With v2 (default):

- a process that IS a lease's holder links to its own lease(s) only, never to
  another holder's by a looser tie (S1-27);
- a holder's several leases on the card form one group: its process, and
  what its looser ties reach, link to the group and :func:`attribution`
  splits the bytes by booking (``split``). Bytes no process names go first
  to the group's leases that no process names exactly — an engine still
  loading, never the engine beside it (S1-26: no standing lease for it);
- equal looser ties to several holders split the same way; a stronger tie
  (ancestry over a shared container or unit) wins;
- a process whose use NVML cannot read (``used_known`` False) makes its
  leases' real use unknown (``linked`` False), never 0 (S2-20).

Otherwise: **governed** (a configured tenant, ``comfyui.governed`` /
``gpu.governed``, or okuro's own ComfyUI) · **okuro** (a process in an
``okuro*.service`` unit, okuro's desktop app in its launcher's app scope, or an
engine in okuro's engine registry) ·
**desktop** (executable on ``conventions.gpu.desktop_allow``) ·
**user_program** (everything else: software outside okuro — respected, never
stopped, named only when it blocks a job; called "intruder" before P5).

``gpu.tenant_patterns`` still names a process (``tenant``) for display; it
decides nothing.
"""

from __future__ import annotations

import fnmatch
import os
from typing import Callable, Iterable, Optional

LEASED, GOVERNED, OKURO, DESKTOP = "leased", "governed", "okuro", "desktop"
#: Software outside okuro holding VRAM (Blender, a video editor, a game, a
#: tool without a lease). okuro never stops it; it is named only when it
#: blocks a job (P5). Was "intruder" — the value changed, ``INTRUDER`` stays
#: as an alias of the constant for importers.
USER_PROGRAM = "user_program"
INTRUDER = USER_PROGRAM
#: Class values an older reader may still meet (logs written before P5).
LEGACY_CLASSES = {"intruder": USER_PROGRAM}
CLASSES = (LEASED, GOVERNED, OKURO, DESKTOP, USER_PROGRAM)

#: Lease kinds whose VRAM the report already books under okuro's own leases —
#: their holders are NOT "external" (the meaning ``okuro-engine`` used to have).
OWN_BOOKED_KINDS = ("engine", "standing", "runtime")

DEFAULT_DESKTOP_ALLOW = (
    "Xorg", "Xwayland", "gnome-shell", "mutter*", "gnome-remote-desktop*",
    "xdg-desktop-portal*", "nautilus", "firefox*", "chrome", "chromium*", "google-chrome*",
    "brave*", "nvtop", "btop",
)
_OKURO_UNIT_PREFIX = "okuro"
_LEASE_UNIT_PREFIX = "okuro-lease-"     # lease_client.UNIT_PREFIX
_ANCESTRY_MAX = 64


# ---- config -------------------------------------------------------------------

def _conv(key: str, default=None, conv: Optional[dict] = None):
    from okuro.inference.gpu_governor import _conv as conv_get

    return conv_get(key, default, conv)


def desktop_allow(conv: Optional[dict] = None) -> tuple[str, ...]:
    """Executable globs that count as the desktop (``gpu.desktop_allow``)."""
    raw = _conv("gpu.desktop_allow", None, conv)
    if isinstance(raw, list) and raw:
        return tuple(str(x) for x in raw)
    return DEFAULT_DESKTOP_ALLOW


#: the live config's flag, read once per process (plan v3.1 OD22: a flag takes
#: effect at that service's next restart, never mid-run — review RE2-07)
_FLAG_AT_START: dict[str, bool] = {}


def attribution_v2(conv: Optional[dict] = None) -> bool:
    """``gpu.slotline.attribution_v2`` (default on; the owner's kill switch):
    holder-group attribution and unknown-use handling (slotline WP E2).
    Off = the attribution before E2, unchanged. From the live config
    (``conv`` None) it is read once per process; an explicit ``conv`` is
    read as given."""
    if conv is not None:
        return bool(_conv("gpu.slotline.attribution_v2", True, conv))
    if "v2" not in _FLAG_AT_START:
        _FLAG_AT_START["v2"] = bool(_conv("gpu.slotline.attribution_v2", True, None))
    return _FLAG_AT_START["v2"]


def lease_links(conv: Optional[dict] = None) -> list[dict]:
    """``gpu.lease_links``: ``[{holder: {rule}, owns: {rule}}]`` (rules as in
    :func:`okuro.inference.gpu_holders.match_tenant`)."""
    raw = _conv("gpu.lease_links", None, conv)
    return [r for r in (raw or []) if isinstance(r, dict) and r.get("holder") and r.get("owns")]


# ---- helpers --------------------------------------------------------------------

def is_service_unit(unit: Optional[str]) -> bool:
    """A unit that runs one service — not the per-user manager or a session."""
    return bool(unit) and not str(unit).startswith(("user@", "session-", "init.scope"))


def okuro_unit(unit: Optional[str]) -> bool:
    """An okuro service — not a job's lease unit (``okuro-lease-*``): a job
    whose lease ended is not okuro's."""
    return is_service_unit(unit) and str(unit).startswith(_OKURO_UNIT_PREFIX) \
        and str(unit).endswith(".service") and not str(unit).startswith(_LEASE_UNIT_PREFIX)


def okuro_app(app: Optional[str]) -> bool:
    """okuro's own desktop app, started from the desktop launcher: it runs in
    an app scope (``app-gnome-okuro-<n>.scope``), not in an ``okuro*.service``
    unit, so the unit rule alone classed okuro's own window as a user program.
    Classification only — an app is never a standing lease (``okuro_unit``)."""
    return bool(app) and str(app).lower().split(".")[-1].startswith(_OKURO_UNIT_PREFIX)


def lease_kind(lease, engine_leases: Iterable[str] = ()) -> str:
    from okuro.inference.broker import RESIDENT, STANDING_PREFIX

    model = str(getattr(lease, "model_id", "") or "")
    caller = str(getattr(lease, "caller", "") or "")
    if model.startswith(STANDING_PREFIX) or str(getattr(lease, "tier", "") or "") == RESIDENT:
        # a RESIDENT lease (gpu_hold: okuro-embed, the embed fallback, rerank —
        # held for its process's lifetime, released on no one's request) is
        # standing-like: what it holds STAYS wherever the card is classified
        # (Broker._reach's card check and verdict; step 3a review C1)
        return "standing"
    if caller.startswith("gaso:") or model.startswith("gaso:"):
        return "gaso"
    if model.startswith("runtime:"):        # runtimes.RUNTIME_PREFIX (runtime manager)
        return "runtime"
    engine_leases = set(engine_leases)
    if lease.lease_id in engine_leases or getattr(lease, "group_id", "") in engine_leases:
        return "engine"
    if model == "comfyui":
        return "own-comfyui"
    return "lease"


def _exe_names(row: dict) -> list[str]:
    names = []
    for raw in (row.get("name") or "", row.get("cmdline") or ""):
        # the executable only: a "name" may carry the whole command line, and
        # basename() of that is whatever follows its last "/" (measured
        # 2026-10-03: an Electron GPU process named "common --gpu-preferences=…")
        parts = str(raw).strip().split()
        base = os.path.basename(parts[0]) if parts else ""
        if base and base not in names:
            names.append(base)
    return names


def is_desktop(row: dict, allow: Iterable[str]) -> bool:
    """Graphics-only holders (nvidia-smi type ``G``) only draw windows — any GUI
    app (a DAW, a game client, a GNOME script) — and are desktop whatever the
    executable; the allow-list covers the rest by name."""
    if row.get("container"):
        return False
    if str(row.get("type") or "").strip().upper() == "G":
        return True
    return any(fnmatch.fnmatchcase(n, pat) for n in _exe_names(row) for pat in allow)


def identity_key(row: dict) -> str:
    """Stable name of WHAT holds the GPU (a pid changes on every restart).
    A unit alone is not enough: a bus-activated desktop app runs inside the
    user manager's ``dbus.service`` next to others."""
    exe = (_exe_names(row) or ["unknown"])[0]
    if row.get("container"):
        return f"container:{row['container']}"
    if is_service_unit(row.get("unit")):
        return f"unit:{row['unit']}:{exe}"
    return f"exe:{exe}:{(row.get('cmdline') or '')[:120]}"


def identity_label(row: dict) -> str:
    """``comfyui (container)`` · ``okuro-embed.service`` · ``some.service ·
    python3`` (the executable when the unit is not named after it) · ``Xorg``."""
    exe = (_exe_names(row) or [str(row.get("pid", "?"))])[0]
    if row.get("container"):
        return f"{row['container']} (container)"
    unit = row.get("unit")
    if is_service_unit(unit):
        return str(unit) if str(unit).startswith(exe.rsplit(".", 1)[0]) else f"{unit} · {exe}"
    return exe


def _match(ident: dict, rule: dict) -> bool:
    from okuro.inference.gpu_holders import match_tenant

    return match_tenant(ident, [{"name": "_", "match": rule}]) is not None


def _descends(pid: int, ancestor: int, ppid_fn: Callable[[int], Optional[int]]) -> bool:
    cur = int(pid)
    for _ in range(_ANCESTRY_MAX):
        parent = ppid_fn(cur)
        if not parent or parent <= 1:
            return False
        if parent == ancestor:
            return True
        cur = parent
    return False


# ---- classification ---------------------------------------------------------------

#: How strongly a looser tie says WHOSE a process is, when several leases'
#: holders could claim it: ancestry names one process tree; a shared
#: container or unit can hold several tools; a config rule is the loosest.
_TIE_STRENGTH = {"child of holder": 0, "holder's container": 1, "holder's unit": 2}


def classify(by_gpu: dict, leases: list, *, engines: Optional[list[dict]] = None,
             identify_fn: Optional[Callable[[int], dict]] = None,
             ppid_fn: Optional[Callable[[int], Optional[int]]] = None,
             links: Optional[list[dict]] = None,
             desktop: Optional[Iterable[str]] = None,
             v2: Optional[bool] = None) -> dict[int, list[dict]]:
    """Every holder row (``{pid, name, used_mb, type?, container?, unit?,
    cmdline?, governed?}``) gets ``class``, ``identity``, ``key``,
    ``lease_id``, ``lease_kind`` and ``link`` (how it is tied to the lease).
    Rows are copied, never mutated. ``leases`` are active broker leases.

    With :func:`attribution_v2` (``v2``) a linked row also carries
    ``lease_ids``: every lease its bytes belong to — more than one (``split``)
    when its holder runs several leases on the card or equal ties name
    several holders; :func:`attribution` splits its bytes by booking."""
    from okuro.inference.gpu_holders import identify, parent_pid

    identify_fn = identify_fn or identify
    ppid_fn = ppid_fn or parent_pid
    links = lease_links() if links is None else list(links)
    allow = tuple(desktop_allow() if desktop is None else desktop)
    v2 = attribution_v2() if v2 is None else bool(v2)
    engines = list(engines or [])
    engine_lease_ids = {str(e.get("lease_id") or "") for e in engines if e.get("lease_id")}
    engine_pid_lease = {int(e["pid"]): str(e.get("lease_id") or "") for e in engines
                        if e.get("pid")}
    kinds = {ln.lease_id: lease_kind(ln, engine_lease_ids) for ln in leases}
    from okuro.inference.broker import RESIDENT

    resident_ids = {ln.lease_id for ln in leases if str(getattr(ln, "tier", "") or "") == RESIDENT}
    # Real leases claim a process before a standing one; older before newer.
    ordered = sorted(leases, key=lambda ln: (kinds[ln.lease_id] == "standing",
                                             float(getattr(ln, "created_at", 0) or 0)))
    holder_ident: dict[str, dict] = {}
    for ln in ordered:
        pid = int(getattr(ln, "holder_pid", 0) or 0)
        if pid > 0:
            try:
                holder_ident[ln.lease_id] = {**(identify_fn(pid) or {}), "pid": pid}
            except Exception:  # noqa: BLE001 — an unreadable holder links by pid only
                holder_ident[ln.lease_id] = {"pid": pid}
    # leases per (holder, card): one gateway holding several engines' leases
    leases_of_holder: dict[tuple[int, int], int] = {}
    for ln in ordered:
        key = (int(getattr(ln, "holder_pid", 0) or 0), ln.gpu_index)
        leases_of_holder[key] = leases_of_holder.get(key, 0) + 1

    def link_of(row: dict, gpu: int, ln) -> Optional[str]:
        if ln.gpu_index != gpu:
            return None
        pid = int(row.get("pid") or 0)
        eng = engine_pid_lease.get(pid)
        if eng and eng in (ln.lease_id, ln.group_id):
            return "engine registry"
        tag = row.get("lease_tag")
        if tag and tag in (ln.lease_id, ln.group_id):
            return "lease label" if row.get("container") else "lease unit"
        if eng or tag:
            # it names its own lease: never another's by a looser tie (two
            # engines in the daemon's unit counted on the older lease)
            return None
        h = holder_ident.get(ln.lease_id)
        if not h:
            return None
        if pid == h["pid"]:
            return "holder pid"
        if leases_of_holder.get((h["pid"], gpu), 0) > 1:
            # the holder runs several leases on this card (an engine still
            # loading is not in the registry yet): a looser tie cannot say whose
            return None
        if row.get("container") and row.get("container") == h.get("container"):
            return "holder's container"
        if not row.get("container") and is_service_unit(row.get("unit")) \
                and row.get("unit") == h.get("unit"):
            return "holder's unit"
        if pid and _descends(pid, h["pid"], ppid_fn):
            return "child of holder"
        for i, rule in enumerate(links):
            if _match(h, rule["holder"]) and _match(row, rule["owns"]):
                return f"rule gpu.lease_links[{i}]"
        return None

    def exact_of(row: dict, gpu: int):
        """``(lease, label)`` a process names itself (engine registry, lease
        unit/label); ``(None, None)`` when it names none or none on this card."""
        pid = int(row.get("pid") or 0)
        eng, tag = engine_pid_lease.get(pid), row.get("lease_tag")
        for ln in ordered:
            if ln.gpu_index != gpu:
                continue
            if eng and eng in (ln.lease_id, ln.group_id):
                return ln, "engine registry"
            if tag and tag in (ln.lease_id, ln.group_id):
                return ln, "lease label" if row.get("container") else "lease unit"
        return None, None

    def looser_of(row: dict, gpu: int, ln) -> tuple[Optional[str], int]:
        """The looser tie of ``row`` to ``ln`` (label as before E2) and its
        strength for comparing leases (lower = stronger)."""
        h = holder_ident.get(ln.lease_id)
        if not h or ln.gpu_index != gpu:
            return None, 99
        pid = int(row.get("pid") or 0)
        found = []
        if row.get("container") and row.get("container") == h.get("container"):
            found.append("holder's container")
        if not row.get("container") and is_service_unit(row.get("unit")) \
                and row.get("unit") == h.get("unit"):
            found.append("holder's unit")
        if pid and _descends(pid, h["pid"], ppid_fn):
            found.append("child of holder")
        if not found:
            for i, rule in enumerate(links):
                if _match(h, rule["holder"]) and _match(row, rule["owns"]):
                    return f"rule gpu.lease_links[{i}]", 3
            return None, 99
        return found[0], min(_TIE_STRENGTH[f] for f in found)

    def real_first(items: list, lease=lambda x: x) -> list:
        # a real lease claims a process before a standing one
        real = [x for x in items if kinds[lease(x).lease_id] != "standing"]
        return real or items

    def leases_v2(row: dict, gpu: int, claimed: set) -> tuple[list, Optional[str]]:
        """Every lease the row's bytes belong to, and how (v2)."""
        ln, how = exact_of(row, gpu)
        if ln is not None:
            return [ln], how
        if engine_pid_lease.get(int(row.get("pid") or 0)) or row.get("lease_tag"):
            return [], None          # it names its own lease: never another's by a looser tie
        pid = int(row.get("pid") or 0)
        card = [ln for ln in ordered if ln.gpu_index == gpu]
        own = [ln for ln in card if pid and int(getattr(ln, "holder_pid", 0) or 0) == pid]
        if own:
            # it IS a holder: its own lease(s) only (S1-27), all of them when
            # it runs several (S1-12: never the whole process on the oldest).
            # A RESIDENT lease beside a plain one of the same process keeps
            # its share: attribution gives it its booking FIRST (R9 / step 3a
            # review: real_first gave okuro-daemon's embed bytes to the plain one)
            mixed = any(ln.lease_id in resident_ids for ln in own) and \
                any(kinds[ln.lease_id] != "standing" for ln in own)
            group, how = (own if mixed else real_first(own)), "holder pid"
        else:
            ties = [(ln, *looser_of(row, gpu, ln)) for ln in card]
            ties = real_first([t for t in ties if t[1]], lease=lambda t: t[0])
            if not ties:
                return [], None
            # the strongest tie decides; equal ties to several holders split
            best = min(t[2] for t in ties)
            picked = [t for t in ties if t[2] == best]
            group, how = [t[0] for t in picked], picked[0][1]
        holders_of = {int(getattr(ln, "holder_pid", 0) or 0) for ln in group}
        if len(group) > 1 and len(holders_of) == 1:
            # one holder's group: bytes no process names go first to the leases
            # of it that no process names exactly (an engine still loading)
            unclaimed = [ln for ln in group if ln.lease_id not in claimed]
            group = unclaimed or group
        return group, how

    out: dict[int, list[dict]] = {}
    for gpu, rows in (by_gpu or {}).items():
        gpu = int(gpu)
        res = []
        exact = [exact_of(r, gpu)[0] for r in rows or []] if v2 else []
        claimed = {ln.lease_id for ln in exact if ln is not None}
        for r in rows or []:
            row = dict(r)
            row.update({"lease_id": None, "lease_kind": None, "link": None,
                        "identity": identity_label(row), "key": identity_key(row)})
            if v2:
                row["lease_ids"] = []
                group, how = leases_v2(row, gpu, claimed)
                if group:
                    row.update({"class": LEASED, "lease_id": group[0].lease_id,
                                "lease_ids": [ln.lease_id for ln in group],
                                "split": len(group) > 1,
                                "lease_kind": kinds[group[0].lease_id], "link": how})
                    first = [ln.lease_id for ln in group if ln.lease_id in resident_ids]
                    if first and len(first) < len(group) and how == "holder pid":
                        row["resident_first"] = first
                    res.append(row)
                    continue
            for ln in (() if v2 else ordered):
                how = link_of(row, gpu, ln)
                if how:
                    row.update({"class": LEASED, "lease_id": ln.lease_id,
                                "lease_kind": kinds[ln.lease_id], "link": how})
                    break
            else:
                if row.get("governed"):
                    row["class"] = GOVERNED
                elif okuro_unit(row.get("unit")) or okuro_app(row.get("app")) \
                        or int(row.get("pid") or 0) in engine_pid_lease:
                    row["class"] = OKURO
                elif is_desktop(row, allow):
                    row["class"] = DESKTOP
                else:
                    row["class"] = USER_PROGRAM
            res.append(row)
        out[gpu] = res
    return out


def attribution(classified: dict[int, list[dict]], leases: list) -> dict[str, dict]:
    """``{lease_id: {gpu, gb, holders: [{pid, identity, used_mb, link}], linked}}``
    — what each lease's linked processes really hold on its GPU. ``linked`` is
    False when the lease's real use is UNKNOWN, not zero: nothing on the card
    is tied to it, or (rows from :func:`classify` v2) a tied process's use
    cannot be read (``used_known`` False, ``gb`` None).

    v2 rows (``lease_ids``) also give ``tied`` (something on the card is tied
    to it), ``known`` and ``split``: a row tied to several leases (one holder
    with several leases on the card, or equal ties to several holders) is
    split by their bookings — measured for the group, not for each lease, so
    a split share is not a sample of that lease's own peak."""
    by_id = {ln.lease_id: ln for ln in leases}
    out: dict[str, dict] = {ln.lease_id: {"gpu": ln.gpu_index, "gb": 0.0, "holders": [],
                                          "linked": False} for ln in leases}
    v2 = any("lease_ids" in r for rows in classified.values() for r in rows)
    if v2:
        for a in out.values():
            a.update(tied=False, known=True, split=False)
    for gpu, rows in classified.items():
        for r in rows:
            ids = list(r.get("lease_ids") or ([r["lease_id"]] if r.get("lease_id") else []))
            ids = [i for i in ids if i in out and out[i]["gpu"] == gpu]
            if not ids:
                continue
            used = float(r.get("used_mb") or 0)
            booked = [max(0.0, float(getattr(by_id[i], "vram_gb", 0) or 0)) for i in ids]
            shares: dict[str, float] = {}
            first = [i for i in (r.get("resident_first") or []) if i in ids]
            if first and len(first) < len(ids):
                # one process, a RESIDENT lease and a plain one: the RESIDENT
                # gets up to its booking first, the plain lease(s) the rest
                left = used
                for i, b in zip(ids, booked):
                    if i in first:
                        shares[i] = min(left, b * 1024)
                        left -= shares[i]
                rest = [(i, b) for i, b in zip(ids, booked) if i not in first]
                rest_total = sum(b for _i, b in rest)
                for i, b in rest:
                    shares[i] = left * (b / rest_total if rest_total > 0 else 1.0 / len(rest))
            else:
                total = sum(booked)
                for i, b in zip(ids, booked):
                    shares[i] = used * (b / total if total > 0 else 1.0 / len(ids))
            for i, b in zip(ids, booked):
                a = out[i]
                share = shares[i]
                a["linked"] = True
                a["gb"] = round(a["gb"] + share / 1024, 3)
                h = {"pid": r.get("pid"), "identity": r.get("identity"),
                     "used_mb": r.get("used_mb"), "link": r.get("link")}
                if v2:
                    a["tied"] = True
                    if len(ids) > 1:
                        a["split"] = True
                        h["share_mb"] = round(share, 1)
                    if r.get("used_known") is False:
                        a["known"] = False
                        h["used_known"] = False
                a["holders"].append(h)
    for a in out.values():
        if v2 and not a["known"]:
            a.update(linked=False, gb=None)
    return out


def _engines(db_path) -> list[dict]:
    try:
        from okuro.inference.engine_registry import EngineRegistry

        return EngineRegistry(db_path).list_running()
    except Exception:  # noqa: BLE001 — no registry: no engine links
        return []


def classify_live(broker, *, processes: Optional[dict] = None, tenants: Optional[list] = None,
                  leases: Optional[list] = None, conv: Optional[dict] = None) -> dict:
    """One live read: holders by identity (NVML + cgroup + cached docker
    names — no subprocess on this path, slotline E2), the active leases,
    okuro's engine registry → classified rows and lease attribution. ``{"holders": {gpu: [row]}, "leases": [Lease],
    "attribution": {...}}``."""
    if processes is None:
        from okuro.inference.gpu_holders import holders

        if tenants is None:
            from okuro.inference.gpu_governor import governed_tenants

            tenants = governed_tenants(conv)
        processes = holders(tenants=tenants)
    leases = broker.active_leases() if leases is None else leases
    classified = classify(processes, leases, engines=_engines(broker.db_path),
                          links=lease_links(conv), desktop=desktop_allow(conv),
                          v2=attribution_v2(conv))
    return {"holders": classified, "leases": leases,
            "attribution": attribution(classified, leases)}


__all__ = ["CLASSES", "DEFAULT_DESKTOP_ALLOW", "DESKTOP", "GOVERNED", "INTRUDER", "LEASED",
           "LEGACY_CLASSES", "OKURO", "USER_PROGRAM",
           "OWN_BOOKED_KINDS", "attribution", "attribution_v2", "classify", "classify_live",
           "desktop_allow",
           "identity_key", "identity_label", "is_desktop", "is_service_unit", "lease_kind",
           "lease_links", "okuro_unit"]
