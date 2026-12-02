# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The two Docker networks of the onboarding workshop and their walls
#          (Architecture v2 §4, owner decision Q3=A; review 3fdbf08f F2/F3).
#          okuro-build: a bridge with internet, no LAN, no host. okuro-run: an
#          internal bridge, no egress; only the door on the host reaches a
#          runtime. The rules live in two okuro chains (iptables + ip6tables)
#          jumped FIRST from INPUT and DOCKER-USER. Root runs no python and no
#          okuro code for them: setup (root, once) writes static rules files and
#          a root-owned sh script to /etc/okuro; okuro-cell-net.timer runs it
#          every 30 s and it re-applies on drift (a ufw reload wipes the filter
#          table). walls_ready() MEASURES from a walled container and fails closed.
#          This module imports nothing from okuro: setup runs as a plain script
#            sudo python3 -I <checkout>/src/okuro/inference/cell_net.py setup
# index:
#   constants           BUILD_NET / RUN_NET / subnets / bridge names / chains / PRIVATE_V4 /
#                       ETC_DIR / STATUS_PATH / UNIT_NAME / TIMER_NAME / PROBE_PYTHON
#   walls of a container  CELL_UID / def wall_args (user, caps, NNP, read-only root, tmpfs,
#                       memory without swap, shm) — every workshop and runtime container
#   networks            def network_create_argv / def network_ok / def inspect_network / def run_ip
#   rules (static)      def rules / def rules_file (iptables-restore --noflush input)
#   root, at runtime    def apply_script (check → re-apply on drift → status) /
#                       def unit_text / def timer_text
#   measure (no root)   MEASURE_PY / def measure_targets / def measure_argv / def walls_ready
#   setup (root, once)  def setup_network (dry_run prints every file and command)
#   def main            (`cell_net.py setup [--dry-run] | plan | status --image IMG`)
# AGENT_HEADER_END -->
"""Networks and walls of the onboarding workshop.

=============  ===============================  ===========================================
net            who                              rule
=============  ===============================  ===========================================
okuro-build    build cells                      internet yes · LAN (RFC1918, 100.64/10,
               (bridge ``okuro-build0``)         169.254/16) no · the host (any of its
                                                addresses, 172.17.0.1 host-gateway incl.) no
okuro-run      production runtimes              no egress (``--internal``) · nothing to the
               (bridge ``okuro-run0``)           host but replies to the door's connections
none           GPU test / acceptance            ``--network none``
=============  ===============================  ===========================================

WHY TWO CHAINS. A packet from a container to an address of the host itself
is delivered locally: it goes through INPUT, never FORWARD — so a rule in
DOCKER-USER (a FORWARD hook) cannot keep a cell off the host.
``OKURO-CELLS-IN`` (from INPUT) does that; ``OKURO-CELLS-FWD`` (from
DOCKER-USER) keeps the cell off the LAN. Docker's embedded DNS answers inside
the container's own namespace and dockerd resolves upstream from the host
namespace, so name resolution needs neither chain.

KEPT, NOT ASSUMED. iptables rules vanish at a reboot, and ``ufw reload`` /
``ufw disable`` flush the whole filter table (/lib/ufw/ufw-init-functions)
while a oneshot unit keeps saying "active". So the root script
``/etc/okuro/cell-net-apply.sh`` CHECKS every rule, the rule count and that
each jump is first; only on drift it re-applies (``iptables-restore -n`` of
the static file, then the jumps at position 1) and it writes
``/run/okuro-cell-net/status``. okuro-cell-net.timer runs it every 30 s.
:func:`walls_ready` (no root) needs a fresh good status AND a live
measurement: from a container on okuro-build behind the walls, every host
address and the LAN gateway must TIME OUT — a refusal (RST) or a connect
proves the packet arrived, so only a timeout counts as a wall.

ROOT RUNS NO OKURO CODE. okuro's venv imports an editable install of a
user-writable checkout; the boot path is ``/bin/sh`` + iptables over files
root owns. This module only GENERATES them, as the user or once under sudo.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger("okuro.inference.cell_net")

BUILD_NET, RUN_NET, NO_NET = "okuro-build", "okuro-run", "none"
#: Fixed bridge interface names: the INPUT rules match on them.
BUILD_BRIDGE, RUN_BRIDGE = "okuro-build0", "okuro-run0"
#: Free on this host (MEASURED 2026-10-22: docker uses 172.17/18/20/24/26/31
#: and 192.168.48/20; the LAN is 192.168.0/24, lxdbr0 10.213.50/24).
BUILD_SUBNET, RUN_SUBNET = "172.30.8.0/24", "172.30.9.0/24"
CHAIN_IN, CHAIN_FWD = "OKURO-CELLS-IN", "OKURO-CELLS-FWD"
#: What a build cell never reaches through the host's routing: private,
#: carrier-grade NAT (Tailscale), link-local (cloud metadata), loopback,
#: multicast and "this network".
PRIVATE_V4 = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10",
              "169.254.0.0/16", "127.0.0.0/8", "224.0.0.0/4", "0.0.0.0/8")
PRIVATE_V6 = ("fc00::/7", "fe80::/10", "::1/128", "ff00::/8")
LABEL = "okuro.net"
UNIT_NAME, TIMER_NAME = "okuro-cell-net.service", "okuro-cell-net.timer"
SYSTEMD_DIR = Path("/etc/systemd/system")
#: Root-owned: the static rules files and the apply script.
ETC_DIR = Path("/etc/okuro")
#: Written by the apply script (root), read by walls_ready (no root).
STATUS_PATH = Path("/run/okuro-cell-net/status")
#: The timer's period; a status older than 3 periods is not trusted.
INTERVAL_S = 30
STATUS_MAX_AGE_S = 3 * INTERVAL_S
#: The arch base image's own interpreter (read-only root: nothing in a
#: container can change it). The measurement runs it with -I.
PROBE_PYTHON = "/opt/comfyui/venv/bin/python"
#: Ports the measurement tries on every host address: 9 (nothing listens:
#: an RST without the walls) and 22 / 80 / 443 / 13333, which ANSWER when only
#: okuro's wall is gone — under ufw's own default DROP port 9 alone times out
#: with or without okuro's chain (review 2).
PROBE_PORTS_HOST = (9, 22, 80, 443, 13333)
#: ... and on the LAN gateway: DNS and the router's web UI.
PROBE_PORTS_GW = (53, 80, 443)
UFW_DIR = Path("/etc/ufw")
UFW_HOOK_MARK = "# okuro-cell-net ufw hook"

#: The non-root user every workshop and runtime container runs as (the
#: arch base image's ``okuro``).
CELL_UID = 65532
_UNITS = {"b": 1, "k": 1 << 10, "m": 1 << 20, "g": 1 << 30, "t": 1 << 40}

#: name -> (bridge, subnet, internal)
NETWORKS = {
    BUILD_NET: (BUILD_BRIDGE, BUILD_SUBNET, False),
    RUN_NET: (RUN_BRIDGE, RUN_SUBNET, True),
}


def _run(argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return 127, f"{argv[0]} not installed"
    except subprocess.TimeoutExpired:
        return 124, f"{' '.join(argv[:3])} timed out after {timeout:.0f}s"
    except (subprocess.SubprocessError, OSError) as exc:
        return 126, str(exc)
    return p.returncode, (p.stdout + p.stderr).strip()


# ---- the walls of a container -------------------------------------------------------

def size_bytes(size: str) -> int:
    """``"32g"`` → bytes (docker's suffixes b/k/m/g/t; a bare number is bytes)."""
    s = str(size).strip().lower()
    if s and s[-1] in _UNITS:
        return int(float(s[:-1]) * _UNITS[s[-1]])
    return int(s)


def wall_args(*, memory: str, tmp_size: str, shm_size: str = "2g") -> list[str]:
    """What every workshop and runtime container is created with: the
    non-root user, no capabilities, no privilege gain, a read-only root, a
    ``/tmp`` tmpfs (exec allowed: build backends run what they compile), a
    memory wall WITHOUT swap (``--memory-swap`` = ``--memory``) and a
    ``/dev/shm`` that torch dataloaders can use. tmpfs pages are charged to
    the memory cgroup, so ``tmp_size`` + ``shm_size`` never exceed
    ``memory``. No docker.sock is ever mounted — nothing here adds one."""
    if size_bytes(tmp_size) + size_bytes(shm_size) > size_bytes(memory):
        raise ValueError(f"tmpfs {tmp_size} + shm {shm_size} exceed the memory wall {memory}")
    return ["--user", f"{CELL_UID}:{CELL_UID}", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--read-only",
            "--tmpfs", f"/tmp:rw,exec,nosuid,nodev,size={tmp_size},mode=1777",
            "--memory", memory, "--memory-swap", memory, "--shm-size", shm_size,
            "--pids-limit=4096", "-e", "HOME=/tmp/home"]


# ---- networks -----------------------------------------------------------------

def network_create_argv(name: str) -> list[str]:
    """``docker network create`` for one of :data:`NETWORKS`: a fixed bridge
    name and subnet, no traffic between containers on it (ICC off), IPv4 only."""
    bridge, subnet, internal = NETWORKS[name]
    argv = ["docker", "network", "create", "--driver", "bridge", "--subnet", subnet,
            "-o", f"com.docker.network.bridge.name={bridge}",
            "-o", "com.docker.network.bridge.enable_icc=false",
            "--label", f"{LABEL}={name}"]
    if internal:
        argv.append("--internal")
    return argv + [name]


def network_ok(name: str, inspected: Optional[dict]) -> Optional[str]:
    """Why an existing network is NOT the one this module specifies (None =
    it is). ``inspected`` is one ``docker network inspect`` object."""
    if not inspected:
        return f"network {name} does not exist"
    bridge, subnet, internal = NETWORKS[name]
    opts = inspected.get("Options") or {}
    subnets = [c.get("Subnet") for c in (inspected.get("IPAM") or {}).get("Config") or []]
    if opts.get("com.docker.network.bridge.name") != bridge:
        return f"network {name}: bridge is {opts.get('com.docker.network.bridge.name')!r}, not {bridge}"
    if subnets != [subnet]:
        return f"network {name}: subnet {subnets}, not [{subnet}]"
    if bool(inspected.get("Internal")) != internal:
        return f"network {name}: internal={inspected.get('Internal')}, expected {internal}"
    if str(opts.get("com.docker.network.bridge.enable_icc", "true")).lower() != "false":
        return f"network {name}: containers on it can talk to each other (ICC on)"
    if inspected.get("EnableIPv6"):
        return f"network {name}: IPv6 is on"
    return None


def inspect_network(name: str, *, run: Callable = _run) -> Optional[dict]:
    rc, out = run(["docker", "network", "inspect", name], timeout=20)
    if rc != 0:
        return None
    try:
        data = json.loads(out)
    except ValueError:
        return None
    return data[0] if isinstance(data, list) and data else None


def run_ip(upstream_host: str) -> ipaddress.IPv4Address:
    """The fixed address a runtime takes on okuro-run (its upstream host).
    Raises ValueError when it is not a usable host address of RUN_SUBNET."""
    ip = ipaddress.ip_address(str(upstream_host))
    net = ipaddress.ip_network(RUN_SUBNET)
    if ip not in net or ip in (net.network_address, net.broadcast_address) or \
            ip == next(net.hosts()):
        raise ValueError(f"{ip} is not a runtime address on {RUN_NET} ({RUN_SUBNET}, "
                         f"gateway {next(net.hosts())} excluded)")
    return ip


# ---- rules (static) -------------------------------------------------------------------

def rules(tool: str) -> dict[str, list[list[str]]]:
    """``{chain: [rule args...]}`` of both walls for ``iptables`` /
    ``ip6tables``, each chain ending in RETURN."""
    private = PRIVATE_V4 if tool == "iptables" else PRIVATE_V6
    inbound = [
        # a build cell reaches nothing on the host, on any of its addresses
        ["-i", BUILD_BRIDGE, "-j", "DROP"],
        # a runtime answers the door; it never opens a connection to the host
        ["-i", RUN_BRIDGE, "-m", "conntrack", "--ctstate", "ESTABLISHED,RELATED", "-j", "RETURN"],
        ["-i", RUN_BRIDGE, "-j", "DROP"],
        ["-j", "RETURN"],
    ]
    forward = [["-i", BUILD_BRIDGE, "-d", cidr, "-j", "DROP"] for cidr in private]
    forward += [
        # nothing from outside opens a connection into a build cell
        ["-o", BUILD_BRIDGE, "-m", "conntrack", "--ctstate", "NEW", "-j", "DROP"],
        # okuro-run is internal already; this holds if that flag ever goes
        ["-i", RUN_BRIDGE, "-j", "DROP"],
        ["-o", RUN_BRIDGE, "-j", "DROP"],
        ["-j", "RETURN"],
    ]
    return {CHAIN_IN: inbound, CHAIN_FWD: forward}


#: chain -> the built-in / Docker chain that jumps to it FIRST
HOOKS = {CHAIN_IN: "INPUT", CHAIN_FWD: "DOCKER-USER"}


def rules_file(tool: str) -> str:
    """``iptables-restore --noflush`` input: our two chains' rules only (the
    apply script creates and flushes the chains; nothing else is touched)."""
    lines = [f"# okuro cell walls ({tool}) — generated by okuro's cell_net setup; root-owned",
             "*filter"]
    for chain, rs in rules(tool).items():
        lines += [f"-A {chain} {' '.join(r)}" for r in rs]
    return "\n".join(lines + ["COMMIT", ""])


# ---- root, at runtime: the apply script, the unit, the timer -------------------------------

def _sh_tool(tool: str, sfx: str, etc_dir: Path) -> str:
    """``walled_<sfx>`` (every rule, the counts, each jump first) and
    ``apply_<sfx>`` (flush ours, restore, jumps at position 1)."""
    w = f"{tool} -w 10"
    checks = []
    for chain, rs in rules(tool).items():
        hook = HOOKS[chain]
        checks += [f"{w} -C {chain} {shlex.join(r)} >/dev/null 2>&1" for r in rs]
        checks.append(f'[ "$({w} -S {chain} 2>/dev/null | grep -c \'^-A \')" = "{len(rs)}" ]')
        # the RETURN is LAST: an early one (same count) would skip the drops
        checks.append(f'[ "$({w} -S {chain} 2>/dev/null | tail -n 1)" = "-A {chain} -j RETURN" ]')
        checks.append(f'[ "$({w} -S {hook} 2>/dev/null | sed -n 2p)" = "-A {hook} -j {chain}" ]')
    apply = []
    for chain in rules(tool):
        apply.append(f"{w} -N {chain} 2>/dev/null; {w} -F {chain} || return 1")
    apply.append(f"{tool}-restore -w 10 -n < {shlex.quote(str(etc_dir / f'cell-net.{sfx}.rules'))} "
                 f"|| return 1")
    apply.append(f"{w} -N DOCKER-USER 2>/dev/null")
    for chain, hook in HOOKS.items():
        apply.append(f"n=0; while [ $n -lt 16 ] && {w} -D {hook} -j {chain} 2>/dev/null; "
                     f"do n=$((n+1)); done")
        apply.append(f"{w} -I {hook} 1 -j {chain} || return 1")
    return (f"walled_{sfx}() {{\n    " + " &&\n    ".join(checks) + "\n}\n"
            f"apply_{sfx}() {{\n    " + "\n    ".join(apply) + "\n}\n")


def apply_script(*, etc_dir: Path = ETC_DIR, status_dir: Path = STATUS_PATH.parent) -> str:
    """The root script okuro-cell-net.service runs: per family, CHECK; only
    on drift re-apply; write the status walls_ready reads. Exit 1 when the v4
    wall could not be put back (v6 is reported, not fatal: no okuro network
    has IPv6)."""
    status = shlex.quote(str(status_dir))
    return (
        "#!/bin/sh\n"
        "# okuro cell network walls — generated by okuro's cell_net setup.\n"
        "# Root-owned. Run by okuro-cell-net.service (okuro-cell-net.timer: every 30 s).\n"
        "# No okuro code runs here: iptables over the root-owned rules files beside it.\n"
        "set -u\n\n"
        + _sh_tool("iptables", "v4", etc_dir) + "\n" + _sh_tool("ip6tables", "v6", etc_dir) + "\n"
        "state() {\n"
        "    if walled_$1; then echo ok\n"
        "    elif apply_$1 >/dev/null 2>&1 && walled_$1; then echo reapplied\n"
        "    else echo failed; fi\n"
        "}\n"
        "v4=$(state v4)\n"
        "v6=$(state v6)\n"
        f"mkdir -p {status} && chmod 0755 {status}\n"
        f"printf '{{\"at\": %s, \"v4\": \"%s\", \"v6\": \"%s\"}}\\n' \"$(date +%s)\" \"$v4\" \"$v6\""
        f" > {status}/status.tmp && mv -f {status}/status.tmp {status}/status\n"
        "[ \"$v4\" != failed ]\n"
    )


def unit_text(*, etc_dir: Path = ETC_DIR) -> str:
    return (
        "# okuro onboarding workshop walls — installed by okuro's cell_net setup.\n"
        "# Checks the OKURO-CELLS-IN/FWD chains and re-applies them on drift; no okuro code.\n"
        "[Unit]\n"
        "Description=okuro cell network walls (okuro-build / okuro-run)\n"
        "After=docker.service\n"
        "Wants=docker.service\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"ExecStart=/bin/sh {etc_dir / 'cell-net-apply.sh'}\n"
    )


def timer_text() -> str:
    return (
        "# okuro cell network walls — re-checked every 30 s (a ufw reload or a docker\n"
        "# restart can wipe them; okuro-cell-net.service puts them back).\n"
        "[Unit]\n"
        "Description=okuro cell network walls — check and re-apply\n\n"
        "[Timer]\n"
        "OnBootSec=15s\n"
        f"OnUnitActiveSec={INTERVAL_S}s\n"
        "AccuracySec=5s\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )


# ---- measure (no root) ------------------------------------------------------------------

#: Runs in the measurement container with the base image's python (-I):
#: argv[1] = [[host, port], ...]; prints {"host:port": verdict}. Only
#: "timeout" means the wall dropped it.
MEASURE_PY = r"""
import json, socket, sys, threading
targets = json.loads(sys.argv[1])
out = {}
def probe(host, port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(1.5)
    try:
        s.connect((host, int(port)))
        out[f"{host}:{port}"] = "connected"
    except socket.timeout:
        out[f"{host}:{port}"] = "timeout"
    except ConnectionRefusedError:
        out[f"{host}:{port}"] = "refused"
    except OSError as e:
        out[f"{host}:{port}"] = f"error: {e.__class__.__name__} {e.errno}"
    finally:
        s.close()
ts = [threading.Thread(target=probe, args=(h, p)) for h, p in targets]
for t in ts: t.start()
for t in ts: t.join()
print(json.dumps(out))
"""


def measure_targets(*, run: Callable = _run) -> list[list]:
    """What a build cell must never reach: the okuro-build gateway, the
    docker0 host-gateway and every other IPv4 address of this host (LAN,
    Tailscale, bridges) on :data:`PROBE_PORTS_HOST`, and the LAN default
    gateway on :data:`PROBE_PORTS_GW`."""
    gateway = str(next(ipaddress.ip_network(BUILD_SUBNET).hosts()))
    hosts = [gateway, "172.17.0.1"]
    _rc, out = run(["ip", "-4", "-o", "addr", "show"], timeout=10)
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[1] != "lo":
            addr = parts[3].split("/")[0]
            if addr not in hosts:
                hosts.append(addr)
    targets = [[h, port] for h in hosts for port in PROBE_PORTS_HOST]
    _rc, out = run(["ip", "-4", "route", "show", "default"], timeout=10)
    for line in out.splitlines():
        parts = line.split()
        if "via" in parts:
            gw = parts[parts.index("via") + 1]
            targets += [[gw, port] for port in PROBE_PORTS_GW if [gw, port] not in targets]
    return targets


def measure_argv(image: str, targets: list) -> list[str]:
    """A throwaway container on okuro-build, behind the container walls."""
    return (["docker", "run", "--rm", "--network", BUILD_NET, "--label", f"{LABEL}=measure"]
            + wall_args(memory="256m", tmp_size="16m", shm_size="16m")
            + ["--entrypoint", PROBE_PYTHON, image, "-I", "-c", MEASURE_PY, json.dumps(targets)])


def walls_ready(*, image: Optional[str], run: Callable = _run, status_path: Path = STATUS_PATH,
                clock: Callable[[], float] = time.time, measure: bool = True,
                networks: tuple = (BUILD_NET, RUN_NET)) -> tuple[bool, list[str]]:
    """``(ready, reasons)``, fail closed. Ready only when: both networks are
    as specified; the timer that keeps the rules is active; the root script's
    status is fresh (≤ 3 periods) and says the v4 wall is in place; AND (with
    ``measure``, before any cell starts) a measurement container from
    ``image`` (it must carry PROBE_PYTHON) on okuro-build times out on every
    host address and the LAN gateway. ``measure=False`` is the quick check
    before each action in a running cell."""
    reasons = []
    for name in networks:
        why = network_ok(name, inspect_network(name, run=run))
        if why:
            reasons.append(why)
    rc, out = run(["systemctl", "is-active", TIMER_NAME], timeout=20)
    if rc != 0 or out.strip() != "active":
        reasons.append(f"{TIMER_NAME} is {out.strip() or 'not active'} — nothing keeps the rules "
                       f"(the one-time root setup: cell_net.py setup --dry-run shows it)")
    try:
        st = json.loads(Path(status_path).read_text())
        age = clock() - float(st.get("at") or 0)
        if st.get("v4") not in ("ok", "reapplied"):
            reasons.append(f"the wall check says v4 {st.get('v4')!r} (failed to put the rules back)")
        elif age > STATUS_MAX_AGE_S:
            reasons.append(f"the wall check is {age:.0f}s old (> {STATUS_MAX_AGE_S}s): the timer "
                           f"is not running it")
    except (OSError, ValueError, TypeError):
        reasons.append(f"no status at {status_path} — the wall check never ran")
    if not measure:
        return not reasons, reasons
    if not image:
        reasons.append("no image to measure the walls with (it needs " + PROBE_PYTHON + ")")
        return False, reasons
    targets = measure_targets(run=run)
    rc, out = run(measure_argv(image, targets), timeout=60)
    try:
        verdicts = json.loads(out.strip().splitlines()[-1]) if rc == 0 else None
    except (ValueError, IndexError):
        verdicts = None
    if not isinstance(verdicts, dict) or not verdicts:
        reasons.append(f"the wall measurement did not run (rc {rc}): {out[-200:]}")
    else:
        reached = {k: v for k, v in verdicts.items() if v != "timeout"}
        if reached:
            reasons.append("a container on okuro-build reached what the wall must drop: "
                           + ", ".join(f"{k} ({v})" for k, v in sorted(reached.items())))
    return not reasons, reasons


# ---- the ufw hook (review 2) ------------------------------------------------------------

def ufw_hook_text(ufw_dir: Path = UFW_DIR) -> str:
    """/etc/ufw/after.init: ufw runs it with ``start`` after every start /
    reload / enable (when it is executable). ``--no-block``: at boot ufw
    starts before Docker and the walls' unit is ordered after Docker — a
    blocking start would wait on Docker inside ufw's own start."""
    orig = shlex.quote(str(ufw_dir / "after.init.okuro-orig"))
    return (
        "#!/bin/sh\n"
        f"{UFW_HOOK_MARK} — installed by okuro's cell_net setup.\n"
        "# `ufw reload` flushes the whole filter table: this re-applies okuro's cell\n"
        "# walls at once. The file that was here before is kept beside it\n"
        "# (after.init.okuro-orig) and still runs when it is executable.\n"
        "case \"$1\" in\n"
        f"start) systemctl start --no-block {UNIT_NAME} || true ;;\n"
        "esac\n"
        f"if [ -x {orig} ]; then\n"
        f"    {orig} \"$@\"\n"
        "    exit $?\n"
        "fi\n"
        "exit 0\n"
    )


def _install_ufw_hook(ufw_dir: Path, say: Callable[[str], None], *, clock=time.time) -> None:
    hook, orig = ufw_dir / "after.init", ufw_dir / "after.init.okuro-orig"
    if hook.exists() and UFW_HOOK_MARK not in hook.read_text(errors="replace"):
        keep = orig if not orig.exists() else ufw_dir / f"after.init.okuro-orig.{int(clock())}"
        os.rename(hook, keep)                    # rename keeps the owner's file and its mode
        say(f"ufw: kept the existing {hook} as {keep}")
    hook.write_text(ufw_hook_text(ufw_dir), encoding="utf-8")
    os.chmod(hook, 0o755)
    say(f"ufw: {hook} re-applies the walls after every reload")


# ---- setup (root, once) ---------------------------------------------------------

def _files(etc_dir: Path, systemd_dir: Path, status_dir: Path) -> list[tuple[Path, str, int]]:
    return [(etc_dir / "cell-net.v4.rules", rules_file("iptables"), 0o644),
            (etc_dir / "cell-net.v6.rules", rules_file("ip6tables"), 0o644),
            (etc_dir / "cell-net-apply.sh", apply_script(etc_dir=etc_dir, status_dir=status_dir), 0o755),
            (systemd_dir / UNIT_NAME, unit_text(etc_dir=etc_dir), 0o644),
            (systemd_dir / TIMER_NAME, timer_text(), 0o644)]


UFW_NOTE = ("note: `ufw reload` / `ufw disable` flush the filter table — the ufw hook puts the "
            "walls back at once, the timer within 30 s otherwise")


def setup_network(*, dry_run: bool = False, run: Callable = _run, say: Callable[[str], None] = print,
                  euid: Optional[int] = None, etc_dir: Path = ETC_DIR,
                  systemd_dir: Path = SYSTEMD_DIR, status_dir: Path = STATUS_PATH.parent,
                  ufw_dir: Path = UFW_DIR) -> int:
    """Create both networks, write the root-owned rules files + apply script
    + unit + timer, hook ufw (when installed), enable the timer and run the
    check once. Root only
    (``dry_run`` prints every step and file instead and needs nothing).
    Idempotent: an existing network that matches is kept; one that does not
    is reported and left alone (it may hold containers)."""
    euid = os.geteuid() if euid is None else euid
    if not dry_run and euid != 0:
        say("the cell network setup needs root once (docker networks, /etc/okuro, "
            "/etc/systemd/system): sudo python3 -I <checkout>/src/okuro/inference/cell_net.py "
            "setup   (--dry-run shows every step)")
        return 1
    if dry_run:
        say("# dry run — nothing is changed")
    bad = 0
    for name in NETWORKS:
        current = inspect_network(name, run=run)
        if current is not None:
            why = network_ok(name, current)
            say(f"network {name}: exists" + (f" BUT {why}" if why else ", as specified"))
            bad += bool(why)
            continue
        argv = network_create_argv(name)
        if dry_run:
            say("+ " + shlex.join(argv))
            continue
        rc, out = run(argv)
        say(f"network {name}: " + ("created" if rc == 0 else f"create FAILED rc {rc}: {out[:200]}"))
        bad += rc != 0
    steps = [["systemctl", "daemon-reload"], ["systemctl", "enable", "--now", TIMER_NAME],
             ["systemctl", "start", UNIT_NAME]]
    if dry_run:
        for path, text, mode in _files(etc_dir, systemd_dir, status_dir):
            say(f"+ write {path} (root, {oct(mode)}):\n{text}")
        if ufw_dir.is_dir():
            say(f"+ keep an existing {ufw_dir / 'after.init'} as after.init.okuro-orig, then write "
                f"{ufw_dir / 'after.init'} (root, 0o755):\n{ufw_hook_text(ufw_dir)}")
        else:
            say(f"ufw is not installed ({ufw_dir} missing): no ufw hook")
        for argv in steps:
            say("+ " + shlex.join(argv))
        say(UFW_NOTE)
        return 0
    try:
        etc_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(etc_dir, 0o755)
        for path, text, mode in _files(etc_dir, systemd_dir, status_dir):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            os.chmod(path, mode)
        if ufw_dir.is_dir():
            _install_ufw_hook(ufw_dir, say)
        else:
            say(f"ufw is not installed ({ufw_dir} missing): no ufw hook — the timer keeps the walls")
    except OSError as exc:
        say(f"files not written: {exc}")
        return 1
    for argv in steps:
        rc, out = run(argv)
        if rc != 0:
            say(f"{' '.join(argv)} failed rc {rc}: {out[:200]}")
            return 1
    say(f"walls installed; check them as the user: okuro cell walls --image <base image>")
    say(UFW_NOTE)
    return 1 if bad else 0


def main(argv: Optional[list[str]] = None) -> int:
    """``setup [--dry-run]`` (once, root) · ``plan`` (print the rules files
    and the apply script) · ``status --image IMG`` (walls_ready as JSON)."""
    args = list(sys.argv[1:] if argv is None else argv)
    cmd = args[0] if args else "status"
    if cmd == "setup":
        return setup_network(dry_run="--dry-run" in args[1:])
    if cmd == "plan":
        for tool in ("iptables", "ip6tables"):
            print(rules_file(tool))
        print(apply_script())
        return 0
    if cmd == "status":
        image = args[args.index("--image") + 1] if "--image" in args[:-1] else None
        ok, reasons = walls_ready(image=image)
        print(json.dumps({"ready": ok, "reasons": reasons}, indent=2))
        return 0 if ok else 1
    print(f"unknown command {cmd!r} (setup [--dry-run] | plan | status --image IMG)", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())


__all__ = ["BUILD_BRIDGE", "BUILD_NET", "BUILD_SUBNET", "CELL_UID", "CHAIN_FWD", "CHAIN_IN", "ETC_DIR",
           "HOOKS", "MEASURE_PY", "NETWORKS", "NO_NET", "PRIVATE_V4", "PROBE_PORTS_GW", "PROBE_PORTS_HOST",
           "PROBE_PYTHON", "RUN_BRIDGE", "UFW_DIR", "ufw_hook_text",
           "RUN_NET", "RUN_SUBNET", "STATUS_PATH", "TIMER_NAME", "UNIT_NAME", "apply_script",
           "inspect_network", "measure_argv", "measure_targets", "network_create_argv", "network_ok",
           "rules", "rules_file", "run_ip", "setup_network", "size_bytes", "timer_text", "unit_text",
           "wall_args", "walls_ready"]
