# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Canonical port allocation for okuro long-running services.
# index: imports | constants | def orchestrator_port | def embed_port | def local_gateway_port | def searxng_port | def wizard_port_preferred | def wizard_fallback_range | def embed_url
# AGENT_HEADER_END -->
"""Canonical port allocation for okuro long-running services.

Single source of truth — no other module should hardcode an okuro port.
Every consumer (CLI launcher, plist generator, embed server/client,
doctor diagnostics, services API) imports the helpers below.

Allocation (LAN-only, 127.0.0.1 binds):

    3090–3099   daemon HTTP MCP server  (per system/conventions.yaml)
    13333       persistent orchestrator API + SPA  (OKURO_PORT)
    13334       embedding service                  (OKURO_EMBED_PORT)
    13300–13332 local inference tenants (llama-server / vLLM / ComfyUI, dynamic)
    13335       wizard (transient, only during ``okuro init``)
    13336–13399 wizard fallback range when 13335 is busy
    13337       local-model gateway (inside okuro-gpu once okuro-gpu-gateway.socket
                is installed, else okuro-daemon; loopback only) —
                reserved, so the wizard fallback skips it
    13338       bundled SearXNG (okuro-searxng unit; loopback only, installed
                on demand) — reserved for the same reason

Why three separate ports rather than one shared port:

    The wizard runs the SAME FastAPI app as the persistent orchestrator,
    but it can't run on the orchestrator port because /complete starts
    the persistent service immediately and "address in use" would kill
    that startup. So wizard takes its own port.

    The embed service must NOT collide with the wizard either — pre-fix,
    wizard preferred=13334 stomped on the embed plist's port and every
    embed lookup returned HTTP 405 because the wizard was answering
    instead of the embed app.

Every helper honors an env-var override (``OKURO_PORT``,
``OKURO_EMBED_PORT``, ``OKURO_WIZARD_PORT``, ``OKURO_EMBED_URL``) so
operators can move things if they have to.

PER-INSTALL PORTS (2026-09-16). The defaults above are HOST-wide
constants, and a host can carry more than one okuro install — a second
Linux account, a test account, a container. Two installs with the same
constants collide on the loopback: the loser dies with a bare
``[Errno 98]`` and the winner answers as if it were the caller's own.
So a port is now a property of the INSTALL, declared in that install's
``config.yaml``:

    ports:
      orchestrator: 13333
      embed: 13334
    mcp:
      http:
        port: 3090          # pre-existing key, unchanged

Precedence is env → config → built-in default. Env still wins so an
operator can move a service for one run; config is what survives a
reboot; the default is what a single-install host has always had, so an
install that never writes the block behaves exactly as before.
``okuro ports reassign`` rewrites the block, the unit files and the MCP
client config together — see ``okuro.system.port_assign``.
"""

from __future__ import annotations

import logging
import os
import re
import socket
from typing import Optional

log = logging.getLogger("okuro.system.port_registry")

ORCHESTRATOR_PORT_DEFAULT = 13333
EMBED_PORT_DEFAULT = 13334
WIZARD_PORT_DEFAULT = 13335
WIZARD_FALLBACK_RANGE = (13336, 13399)
#: Daemon HTTP-MCP band, per system/conventions.yaml.
MCP_HTTP_RANGE = range(3090, 3100)
#: Where a SECOND install on the same host lands when the canonical
#: 13333/13334 pair is already taken. Above the wizard fallback range so
#: a transient wizard can never be mistaken for a persistent service.
ALT_INSTALL_RANGE = range(13400, 13500)
# Dynamically-launched local inference engines (llama-server, vLLM, ComfyUI)
# bind here so every okuro-owned engine lands in the 133xx band, below the
# orchestrator (13333) and clear of embed/wizard — predictable for LAN policy.
LOCAL_INFERENCE_RANGE = range(13300, 13333)
#: okuro's stable loopback gateway for ACTIVATED local models (OpenAI + Anthropic
#: compatible, hosted by okuro-daemon, starts engines on demand). The bridge's
#: ``local`` provider and any local client (Claude Code, OpenCode, Continue,
#: aider) point here; per-engine ports in LOCAL_INFERENCE_RANGE stay internal.
LOCAL_GATEWAY_PORT_DEFAULT = 13337
#: okuro's bundled SearXNG (web-search fallback when no search key is set).
#: Loopback only; the okuro-searxng unit exists only after an explicit install.
SEARXNG_PORT_DEFAULT = 13338


def pick_free_port(port_range: range = LOCAL_INFERENCE_RANGE,
                   host: str = "127.0.0.1", *, fallback_ephemeral: bool = True) -> int:
    """First free port in ``port_range`` (bind-tested). Falls back to an OS
    ephemeral port if the band is exhausted, so a launch is never blocked purely
    by a full band. Set ``fallback_ephemeral=False`` to raise instead."""
    for port in port_range:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((host, port))
                return port
            except OSError:
                continue
    if not fallback_ephemeral:
        raise RuntimeError(f"no free port in {port_range}")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, 0))
        return s.getsockname()[1]


def config_path():
    """Path to THIS install's config.yaml (honours ``$OKURO_HOME``)."""
    from okuro.db.engine import okuro_home

    return okuro_home() / "config.yaml"


def read_config() -> dict:
    """Parse this install's config.yaml, or ``{}``.

    Never raises: a malformed config must not stop a service from
    resolving a port it has a perfectly good default for.
    """
    import yaml

    path = config_path()
    try:
        if not path.is_file():
            return {}
        return yaml.safe_load(path.read_text()) or {}
    except Exception as exc:  # noqa: BLE001
        log.warning("port_registry: config unreadable at %s (%s)", path, exc)
        return {}


def _config_port(key: str) -> Optional[int]:
    """``ports.<key>`` from this install's config, or None."""
    block = read_config().get("ports")
    if not isinstance(block, dict):
        return None
    value = block.get(key)
    if value in (None, ""):
        return None
    try:
        port = int(value)
    except (TypeError, ValueError):
        log.warning("port_registry: ports.%s is not an integer (%r)", key, value)
        return None
    if not 1 <= port <= 65535:
        log.warning("port_registry: ports.%s out of range (%d)", key, port)
        return None
    return port


def _config_mcp_http_port() -> Optional[int]:
    """``mcp.http.port`` — the daemon's pre-existing config key."""
    cfg = read_config()
    value = ((cfg.get("mcp") or {}).get("http") or {}).get("port")
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _unit_port(var: str) -> Optional[int]:
    """The port THIS INSTALL's own service unit declares, if one does.

    THE RUNG BETWEEN CONFIG AND THE HOST-WIDE DEFAULT — added 2026-09-20.
    Measured on a second install: its units carried ``OKURO_PORT=13433`` /
    ``OKURO_EMBED_PORT=13434`` and ran on them, while `config.yaml` declared
    no ``ports`` block at all. Every caller OUTSIDE the units therefore
    resolved 13333/13334 — the host-wide default — and answered about an
    install that was not the one running:

      * `update.sh` probed the wrong port for embed readiness, got
        "connection refused", and silently skipped the vector heal; three
        populated vec_* tables stayed at the wrong dimension and role
        matching ran on dead vectors;
      * `okuro doctor` reported a port conflict that did not exist.

    The split is structural, not a one-off: ``ensure_install_ports`` persists
    the block, and it is called from ``okuro init`` ONLY. Any install that
    predates per-install ports, or that never re-ran onboarding, has units
    that know their ports and a config that does not.

    READING THE UNIT IS STRICTLY BETTER THAN GUESSING THE DEFAULT, because
    the unit is this install's own declaration and it is what systemd is
    actually running. It sits BELOW config on purpose: config is the value a
    person or `ports reassign` chose, and a stale unit must never outrank it.
    Absent unit, unreadable unit, or no assignment in it — all fall through
    to the default, which is the behaviour every single-install host has
    always had.
    """
    from okuro.db.engine import okuro_home

    unit_for = {
        "OKURO_PORT": "okuro-orchestrator",
        "OKURO_EMBED_PORT": "okuro-embed",
        "OKURO_MCP_HTTP_PORT": "okuro-daemon",
    }.get(var)
    if not unit_for:
        return None
    unit = okuro_home().parent / ".config" / "systemd" / "user" / f"{unit_for}.service"
    try:
        text = unit.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    match = re.search(
        rf'^Environment="{re.escape(var)}=(\d+)"', text, re.MULTILINE
    )
    if not match:
        return None
    port = int(match.group(1))
    return port if 1 <= port <= 65535 else None


def _port_from_env(var: str, default: int) -> int:
    """Read a port override from the environment, falling back to ``default``.

    Every override below used to be a bare ``int(os.environ.get(...))``, which
    raises on anything unparseable. ``VAR= okuro ...`` is the ordinary shell way
    to say "no override", but it sets the variable to an empty string rather
    than unsetting it, so that spelling crashed with a bare
    ``invalid literal for int() with base 10: ''`` — no mention of which
    variable, from a stack deep inside startup. Treat empty/whitespace as unset.

    A genuinely malformed value still raises: silently falling back would bind a
    port the user did not ask for and then report success, which is worse than
    stopping. The message names the variable so the fix is obvious.
    """
    raw = os.environ.get(var)
    if raw is None or not raw.strip():
        return default
    try:
        port = int(raw.strip())
    except ValueError:
        raise ValueError(f"{var} must be an integer port, got {raw!r}") from None
    if not 1 <= port <= 65535:
        raise ValueError(f"{var} must be a port in 1-65535, got {port}")
    return port


def orchestrator_port() -> int:
    """Port the persistent orchestrator API binds (and the wizard avoids).

    env ``OKURO_PORT`` → config ``ports.orchestrator`` → this
    install's unit file → 13333.
    """
    env = os.environ.get("OKURO_PORT")
    if env is not None and env.strip():
        return _port_from_env("OKURO_PORT", ORCHESTRATOR_PORT_DEFAULT)
    return (_config_port("orchestrator") or _unit_port("OKURO_PORT")
            or ORCHESTRATOR_PORT_DEFAULT)


def embed_port() -> int:
    """Port the embedding service binds.

    env ``OKURO_EMBED_PORT`` → config ``ports.embed`` → this
    install's unit file → 13334.
    """
    env = os.environ.get("OKURO_EMBED_PORT")
    if env is not None and env.strip():
        return _port_from_env("OKURO_EMBED_PORT", EMBED_PORT_DEFAULT)
    return (_config_port("embed") or _unit_port("OKURO_EMBED_PORT")
            or EMBED_PORT_DEFAULT)


def mcp_http_port() -> Optional[int]:
    """Daemon HTTP-MCP port, or None when it has never been allocated.

    env ``OKURO_MCP_HTTP_PORT`` → config ``mcp.http.port`` → None.
    None means "the daemon has never booted on this install" — the same
    condition ``okuro.mcp.http_server.configured_port`` already reports,
    and a read-only lookup must never allocate one as a side effect.
    """
    env = os.environ.get("OKURO_MCP_HTTP_PORT")
    if env is not None and env.strip():
        return _port_from_env("OKURO_MCP_HTTP_PORT", MCP_HTTP_RANGE.start)
    return _config_mcp_http_port()


def service_ports() -> dict:
    """``{service: port}`` for this install's three long-running services.

    Keys match ``okuro.system.install_identity`` service names so a
    verdict can be rendered per service without a second mapping.
    """
    return {
        "orchestrator": orchestrator_port(),
        "embed": embed_port(),
        "daemon": mcp_http_port(),
    }


def local_gateway_port() -> int:
    """Port the loopback local-model gateway binds.

    env ``OKURO_LOCAL_GATEWAY_PORT`` → config ``ports.local_gateway`` → 13337.
    """
    env = os.environ.get("OKURO_LOCAL_GATEWAY_PORT")
    if env is not None and env.strip():
        return _port_from_env("OKURO_LOCAL_GATEWAY_PORT", LOCAL_GATEWAY_PORT_DEFAULT)
    return _config_port("local_gateway") or LOCAL_GATEWAY_PORT_DEFAULT


def searxng_port() -> int:
    """Port the bundled SearXNG binds (127.0.0.1 only).

    env ``OKURO_SEARXNG_PORT`` → config ``ports.searxng`` → 13338.
    """
    env = os.environ.get("OKURO_SEARXNG_PORT")
    if env is not None and env.strip():
        return _port_from_env("OKURO_SEARXNG_PORT", SEARXNG_PORT_DEFAULT)
    return _config_port("searxng") or SEARXNG_PORT_DEFAULT


def wizard_port_preferred() -> int:
    """First port the transient onboarding wizard tries."""
    return _port_from_env("OKURO_WIZARD_PORT", WIZARD_PORT_DEFAULT)


def wizard_fallback_range() -> tuple[int, int]:
    """Inclusive (lo, hi) range searched when the preferred wizard port is busy."""
    return WIZARD_FALLBACK_RANGE


def embed_url() -> str:
    """HTTP base URL the embed client posts to."""
    return os.environ.get("OKURO_EMBED_URL", f"http://127.0.0.1:{embed_port()}")


def reserved_okuro_ports() -> set[int]:
    """Ports the wizard's free-port picker must NEVER hand out.

    Returned set covers every long-running okuro service whose plist /
    systemd unit will eventually want the port. Picking any of these
    for the transient wizard would block the persistent service from
    starting at /complete or after a restart.
    """
    return {orchestrator_port(), embed_port(), local_gateway_port(), searxng_port()}
