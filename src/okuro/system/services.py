# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Service health check collector (HTTP services + the Docker GPU gate,
#          which is a unix-socket authz plugin, checked from its pieces).
# index: imports | def _okuro_default_services | def docker_gpu_gate_health |
#        def get_service_health
# AGENT_HEADER_END -->
"""Service health check collector."""

import json
import logging
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional, Union

log = logging.getLogger("okuro.system.services")

# Default service definitions. Populated lazily from port_registry +
# daemon runtime config — see _okuro_default_services() below. The MCP
# tool schema accepts a list of names (e.g. ["okuro-embed"]); resolving
# those names without a registry would yield nothing, so the registry
# carries the canonical port + health-path for every okuro service.
DEFAULT_SERVICES: dict[str, dict] = {}


def _okuro_default_services() -> dict[str, dict]:
    """Build the canonical okuro service registry on demand.

    Returns ``{name: {port, health, category}}``. Tolerant of pieces being
    unavailable: if the daemon HTTP port hasn't been allocated yet (no
    config file), that entry is omitted rather than raising. orchestrator
    and embed use static port_registry defaults so they always appear.
    """
    out: dict[str, dict] = {}

    try:
        from okuro.system.port_registry import orchestrator_port, embed_port
        out["okuro-orchestrator"] = {
            "port": orchestrator_port(),
            # /api/health, not /health: the SPA owns /health as a client-side
            # route, so the old path was answered by the SPA catch-all — a
            # 200 that proves a static file exists, not that the API is up.
            "health": "/api/health",
            "category": "core",
            "service": "orchestrator",
        }
        out["okuro-embed"] = {
            "port": embed_port(),
            "health": "/health",
            "category": "core",
            "service": "embed",
        }
    except Exception as exc:  # noqa: BLE001
        log.debug("port_registry unavailable (%s)", exc)

    # Daemon MCP HTTP port is allocated dynamically on first boot and
    # persisted to ~/.okuro/mcp.yaml. Read it without forcing a fresh
    # allocation — _read_config returns {} if the file doesn't exist yet.
    try:
        from okuro.mcp.http_server import _read_config
        cfg = _read_config()
        port = (cfg.get("mcp", {}) or {}).get("http", {}).get("port")
        if port:
            out["okuro-daemon"] = {
                "port": int(port),
                "health": "/health",
                "category": "core",
                "service": "daemon",
            }
    except Exception as exc:  # noqa: BLE001
        log.debug("daemon mcp config unavailable (%s)", exc)

    # The Docker GPU gate, on a host that has it (configured in dockerd or
    # installed): not HTTP — checked by docker_gpu_gate_health().
    if GATE_DAEMON_JSON.exists() and _gate_configured(GATE_DAEMON_JSON) or GATE_CONFIG.exists():
        out[GATE_SERVICE] = {"check": GATE_SERVICE, "category": "gpu", "service": "docker-gpu-gate"}

    return out


# ---- the Docker GPU gate --------------------------------------------------------------

GATE_SERVICE = "docker-gpu-gate"
GATE_DAEMON_JSON = Path("/etc/docker/daemon.json")
GATE_CONFIG = Path("/etc/okuro/docker-gpu-gate.json")
GATE_UNITS = ("okuro-docker-gpu-gate.socket", "okuro-docker-gpu-gate.service")


def _gate_configured(daemon_json: Path) -> Optional[bool]:
    """Is the gate in dockerd's ``authorization-plugins``? None = unreadable."""
    from okuro.inference.docker_gate import PLUGIN_NAME

    try:
        data = json.loads(daemon_json.read_text())
    except (OSError, ValueError):
        return None
    return PLUGIN_NAME in (data.get("authorization-plugins") or [])


def _sh(argv: list[str], timeout: float = 20.0) -> tuple[int, str]:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, str(exc)
    return p.returncode, (p.stdout + p.stderr).strip()


def docker_gpu_gate_health(*, run: Callable = _sh, daemon_json: Path = GATE_DAEMON_JSON,
                           config_path: Path = GATE_CONFIG, clock: Callable[[], float] = time.time,
                           python: Optional[str] = None,
                           control_socket: Optional[str] = None) -> dict:
    """The gate is a single point of failure both ways (Architecture v2 F11):
    while dockerd lists it and it does not answer, dockerd refuses EVERY API
    call; while it is in audit mode or cannot ask okuro-gpu
    (``on_owner_down: allow``), a GPU container needs no lease. Its plugin
    socket is root's (0600), so it is checked from its pieces, without root:

    - unhealthy: listed in daemon.json but the socket unit is not active, the
      service unit failed, or ``okuro.inference.docker_gate`` does not import
      with okuro's python (a deploy that breaks it stops Docker);
    - warnings: audit mode (no wall), fail-open while okuro-gpu's control
      socket is missing, and how long ago the gate last logged a decision.
    """
    from okuro.inference.docker_gate import AUDIT, ENFORCE, PLUGIN_NAME, _control_socket, _parse_when

    entry: dict = {"name": GATE_SERVICE, "port": 0, "category": "gpu",
                   "url": f"unix:///run/docker/plugins/{PLUGIN_NAME}.sock"}
    problems: list[str] = []
    warnings: list[str] = []
    configured = _gate_configured(daemon_json)
    entry["configured"] = configured
    units = {}
    for unit in GATE_UNITS:
        _rc, out = run(["systemctl", "is-active", unit])
        units[unit] = out.strip() or "unknown"
    entry["units"] = units
    rc, out = run([python or sys.executable, "-I", "-c", "import okuro.inference.docker_gate"], timeout=60)
    entry["imports"] = rc == 0
    if rc != 0:
        problems.append(f"okuro.inference.docker_gate does not import: {out[-200:]}")
    if configured:
        if units[GATE_UNITS[0]] != "active":
            problems.append(f"dockerd lists {PLUGIN_NAME} but {GATE_UNITS[0]} is "
                            f"{units[GATE_UNITS[0]]} — dockerd refuses every call it cannot ask")
        if units[GATE_UNITS[1]] == "failed":
            problems.append(f"{GATE_UNITS[1]} failed")
    elif configured is False:
        warnings.append(f"dockerd does not list {PLUGIN_NAME}: GPU containers are not gated")
    else:
        warnings.append(f"{daemon_json} unreadable: whether dockerd asks the gate is unknown")
    cfg: dict = {}
    try:
        cfg = json.loads(config_path.read_text())
    except (OSError, ValueError):
        warnings.append(f"{config_path} unreadable: the gate runs in audit mode")
    after = _parse_when(cfg.get("enforce_after"))
    mode = ENFORCE if cfg.get("mode") == ENFORCE or (after is not None and clock() >= after) else AUDIT
    entry["mode"] = mode
    entry["on_owner_down"] = str(cfg.get("on_owner_down") or "allow")
    if mode == AUDIT:
        warnings.append("audit mode: a GPU container without a lease is logged, not refused")
    sock = control_socket or _control_socket()
    entry["owner_socket"] = Path(sock).is_socket()
    if not entry["owner_socket"] and entry["on_owner_down"] != "deny":
        warnings.append("okuro-gpu's control socket is missing: the gate cannot ask and lets "
                        "every GPU container through (on_owner_down: allow)")
    log_path = Path(cfg.get("log") or "")
    if cfg.get("log") and log_path.is_file():
        st = log_path.stat()
        entry["log"] = {"bytes": st.st_size, "age_h": round((clock() - st.st_mtime) / 3600, 1)}
        if st.st_size == 0:
            warnings.append(f"the gate has logged no GPU container create since "
                            f"{datetime.fromtimestamp(st.st_mtime).isoformat(timespec='minutes')} "
                            f"(tests/live/probe_gpu_gate.py proves a denial)")
    entry["status"] = "unhealthy" if problems else "healthy"
    if problems:
        entry["error"] = "; ".join(problems)
    if warnings:
        entry["warnings"] = warnings
    return entry


def _annotate_owner(entry: dict, raw: bytes, service: Optional[str], port: int) -> None:
    """Stamp ``install`` / ``foreign`` onto a health entry.

    An entry answered by another okuro install is downgraded to
    ``unhealthy`` with the one-line reason: from the caller's point of
    view THIS install's service is not running, whatever the socket says.
    Non-okuro services (the caller's own dict form, no ``service`` key)
    are left exactly as they were.
    """
    if not service:
        return
    try:
        from okuro.system.install_identity import (
            describe_install,
            identity_from_payload,
            is_own_install,
            socket_owner_uid,
            this_install,
        )

        payload = json.loads(raw.decode("utf-8", "replace")) if raw else None
        identity = identity_from_payload(payload)
        mine = this_install()
        if identity is not None:
            if is_own_install(identity, mine):
                entry["install"] = "this"
                return
            entry["install"] = describe_install(identity)
            entry["foreign"] = True
        else:
            uid = socket_owner_uid(port)
            if uid is None or uid == int(mine["uid"]):
                entry["install"] = "this" if uid is not None else "unknown"
                return
            entry["install"] = describe_install(None, uid)
            entry["foreign"] = True
        entry["status"] = "unhealthy"
        entry["error"] = (
            f"port {port} is held by another okuro install: {entry['install']}"
        )
    except Exception as exc:  # noqa: BLE001
        log.debug("owner annotation failed for port %s (%s)", port, exc)


def get_service_health(
    services: Union[list[str], dict[str, dict], None] = None,
    filter_names: Optional[list[str]] = None,
) -> dict:
    """Check health of okuro services.

    Args:
        services:
            - ``None``: check every service in the built-in registry.
            - ``list[str]``: filter the built-in registry to these names.
            - ``dict[str, dict]``: use these definitions directly
              (``{name: {port, health, category}}``). Power-user path —
              the MCP tool only exposes the list form.
        filter_names: Legacy keyword still honored when ``services`` is a
            dict — filter that dict to these names. Ignored otherwise.
    """
    if isinstance(services, list):
        svc_map = _okuro_default_services()
        names_in = [n for n in services if isinstance(n, str)]
        filter_names = names_in or None
    elif isinstance(services, dict):
        svc_map = services
    else:
        svc_map = _okuro_default_services()

    if not svc_map:
        return {
            "services": [],
            "summary": {"total": 0, "healthy": 0, "unhealthy": 0},
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    names = filter_names or list(svc_map.keys())
    names = [n for n in names if n in svc_map]

    results = []
    for name in names:
        cfg = svc_map[name]
        if cfg.get("check") == GATE_SERVICE:
            try:
                results.append(docker_gpu_gate_health())
            except Exception as exc:  # noqa: BLE001 — a health read never raises
                results.append({"name": name, "port": 0, "category": "gpu",
                                "status": "unhealthy", "error": type(exc).__name__})
            continue
        port = cfg.get("port", 0)
        health_path = cfg.get("health", "/health")
        url = f"http://localhost:{port}{health_path}"

        entry: dict = {
            "name": name,
            "port": port,
            "category": cfg.get("category", "other"),
            "url": f"http://localhost:{port}",
        }

        try:
            t0 = time.time()
            req = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(req, timeout=5) as resp:
                elapsed = (time.time() - t0) * 1000
                raw = resp.read(65536)
                entry["status"] = "healthy" if resp.status < 400 else "unhealthy"
                entry["response_time_ms"] = round(elapsed, 1)
                entry["http_status"] = resp.status
            # VERIFY BEFORE TRUST. A 200 says something is listening, not that
            # it is OURS. Without this, a second install's services report as
            # this install's — healthy, green, and answering for someone else.
            _annotate_owner(entry, raw, cfg.get("service"), port)
        except Exception as e:
            entry["status"] = "unhealthy"
            entry["error"] = str(type(e).__name__)

        results.append(entry)

    healthy = sum(1 for s in results if s["status"] == "healthy")
    return {
        "services": results,
        "summary": {"total": len(results), "healthy": healthy, "unhealthy": len(results) - healthy},
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
