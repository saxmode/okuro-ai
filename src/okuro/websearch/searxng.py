# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro's bundled SearXNG — install a PINNED upstream commit into its
#   own venv under okuro's home, write a loopback settings.yml (json on,
#   limiter off, generated secret, restricted engines, 0600), register it as
#   the okuro-searxng user service (installed, never enabled at boot), and
#   answer status / health / start-on-demand, and STOP IT AGAIN once no search
#   has been served for the idle window. Never Docker, never vendored.
# index:
#   imports
#   constants (repo, pin, licence, engines, service name, idle default)
#   class SearxngError
#   paths (home / src / venv / settings / marker / last-search)
#   def render_settings / write_settings
#   def service_spec
#   def install
#   def idle_stop_s / note_search / last_search_at / idle_stop_tick
#   def status / health / ensure_running / start / stop
#   def footprint
# AGENT_HEADER_END -->
"""The bundled SearXNG — web search that needs no key.

LICENCE, AND WHY THIS SHAPE. SearXNG is AGPL-3.0-or-later. okuro ships it
UNMODIFIED, as a SEPARATE process that okuro talks to over HTTP on the
loopback interface — the same arm's-length rule as okuro's ComfyUI (GPL-3.0).
okuro never imports ``searx``, never patches a file of it, and never copies
its code into okuro. What this module writes is SearXNG's own configuration
file, which is how upstream intends an instance to be configured. The AGPL
obligation that remains is offering the source: :data:`SEARXNG_REPO` and the
pinned commit are shown in Settings › Keys and on the About page, and
SearXNG's own footer links its source because the clone keeps upstream's
remote.

NOT DOCKER. End users may not have it (owner requirement 2026-09-22). The
install is upstream's documented from-source path: a git checkout, a venv,
``pip install --use-pep517 --no-build-isolation -e .``, plus granian from
``requirements-server.txt`` — the WSGI server upstream's own container runs
(``granian searx.webapp:app``).

SUPERVISION. The service is an ``okuro.system.service_manager`` unit
(systemd --user on Linux, launchd on macOS, a foreground recipe elsewhere) —
the pattern that already supervises okuro's orchestrator, embed and daemon:
``Restart=always`` with a crash-loop cap. A daemon-owned child process was
the alternative and loses: okuro's daemon supervises in-process asyncio
tasks, not child processes, and a child of a per-session MCP server would die
with the session (under the relay, with every daemon restart). The unit is INSTALLED but never ENABLED, so it does not
start at boot; it starts on demand (Keys tab, CLI, or the first
``web_search`` that falls back to it while ``web_search.searxng.autostart``
is on).

PINNED. SearXNG publishes no release tags — its versions are commit dates —
so the pin is a commit SHA, fetched shallow (``--depth 1``). Bump it
deliberately; never float on master.

IT ALSO STOPS ITSELF. Started on demand and never stopped is not a manner
okuro's other on-demand runtimes have: a local text engine started by the
inference gateway is unloaded for real after ``OKURO_LOCAL_IDLE_UNLOAD_S``
(default 30 min) with nothing in flight. SearXNG holds no VRAM but it does
hold ~90 MB of RSS and a listening socket, so it gets the same manners:
:func:`note_search` stamps ``last-search`` every time a search is served
through it, and the daemon's ``searxng-idle-stop`` task calls
:func:`idle_stop_tick` once a minute and stops the unit once that stamp is
older than :func:`idle_stop_s`. The unit stays INSTALLED and still starts on
demand at the next search — stopping is not uninstalling and never touches
``enable``, so nothing about boot changes.

WHY A FILE AND NOT A COUNTER IN MEMORY. The process that serves a search is
whichever MCP session or API worker called ``web_search``; the process that
must stop the unit is the long-lived daemon. They share no memory, and a
counter inside the SearXNG unit would die with the thing it is timing. A
stamp under the SearXNG home is the one place both can see, survives a daemon
restart, and reads as a plain mtime.

ZERO MEANS OFF HERE, unlike the gateway's ``idle_s`` where zero means unload
on the next tick. The difference is deliberate: an engine at zero still frees
VRAM that something else needs, while a service at zero would be stopped
between the search that started it and the next one, i.e. the feature turned
into a fault. So ``0`` (or any value ≤ 0) is the off switch, stated here
rather than discovered.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Optional

import yaml

_log = logging.getLogger("okuro.websearch.searxng")

SEARXNG_REPO = "https://github.com/searxng/searxng"
#: upstream master on 2026-09-22 (``git ls-remote … HEAD``), verified to boot
#: and answer JSON on this box. Override with OKURO_SEARXNG_REF.
PINNED_COMMIT = "2ed96e6fcfc96ca1045155fc52a12f5f7b070417"
PINNED_DATE = "2026-09-22"
LICENSE = "AGPL-3.0-or-later"
LICENSE_URL = "https://github.com/searxng/searxng/blob/master/LICENSE"
SERVICE_NAME = "okuro-searxng"

#: Idle window before the bundled instance is stopped, in seconds. Same
#: default as the inference gateway's engine unload (30 min) because it is the
#: same judgement: long enough that a working session never notices, short
#: enough that a forgotten one does not hold the resource overnight.
DEFAULT_IDLE_STOP_S = 30 * 60.0

#: Engines kept in okuro's instance. A broken default engine can fail every
#: query, so the list is closed rather than upstream's ~250. MEASURED on this
#: box 2026-09-22 against the pinned commit, 3 technical queries per engine
#: through a probe instance (results / latency):
#:   brave 24-26 / 0.3-0.5 s · google 10 / 0.3 s · bing 10 / 0.2 s ·
#:   startpage 10 / 0.3-0.7 s · mojeek 10 / 0.2-0.6 s · wikipedia 0 (entity
#:   pages only, never an error)
#: Left out on the same run: duckduckgo and qwant (CAPTCHA 3/3), presearch
#: (CAPTCHA 3/3), yep (0 results). Extra keys flip engines upstream ships
#: disabled / inactive.
ENGINES: tuple[dict[str, Any], ...] = (
    {"name": "brave"},
    {"name": "google", "disabled": False},
    {"name": "bing", "disabled": False},
    {"name": "startpage", "disabled": False, "inactive": False},
    {"name": "mojeek", "disabled": False, "inactive": False},
    {"name": "wikipedia"},
)

#: Build prerequisites upstream's docs install before ``pip install -e .``
#: (``--no-build-isolation`` means setup.py runs against the venv as it is).
BOOTSTRAP_PACKAGES = (
    "pip", "setuptools", "wheel", "pyyaml", "msgspec", "typing-extensions", "pybind11",
)

Runner = Callable[..., None]


class SearxngError(RuntimeError):
    """Install / start failed. The message is user-actionable."""


# ── paths ────────────────────────────────────────────────────────────


def searxng_home() -> Path:
    """okuro-owned SearXNG home (override via OKURO_SEARXNG_HOME)."""
    env = os.environ.get("OKURO_SEARXNG_HOME")
    if env:
        return Path(env)
    from okuro.db.engine import okuro_home

    return okuro_home() / "searxng"


def pinned_ref() -> str:
    return os.environ.get("OKURO_SEARXNG_REF", PINNED_COMMIT).strip() or PINNED_COMMIT


def src_dir(home: Optional[Path] = None) -> Path:
    return (home or searxng_home()) / "src"


def venv_dir(home: Optional[Path] = None) -> Path:
    return (home or searxng_home()) / "venv"


def _bin(home: Optional[Path], name: str) -> Path:
    sub = "Scripts" if sys.platform == "win32" else "bin"
    exe = f"{name}.exe" if sys.platform == "win32" else name
    return venv_dir(home) / sub / exe


def venv_python(home: Optional[Path] = None) -> Path:
    return _bin(home, "python")


def granian_bin(home: Optional[Path] = None) -> Path:
    return _bin(home, "granian")


def settings_path(home: Optional[Path] = None) -> Path:
    return (home or searxng_home()) / "settings.yml"


def marker_path(home: Optional[Path] = None) -> Path:
    return (home or searxng_home()) / "okuro-install.json"


def log_path(home: Optional[Path] = None) -> Path:
    return (home or searxng_home()) / "install.log"


def last_search_path(home: Optional[Path] = None) -> Path:
    """The stamp :func:`note_search` writes and :func:`idle_stop_tick` reads."""
    return (home or searxng_home()) / "last-search"


def port() -> int:
    from okuro.system.port_registry import searxng_port

    return searxng_port()


def base_url(p: Optional[int] = None) -> str:
    return f"http://127.0.0.1:{p or port()}"


def _read_marker(home: Optional[Path] = None) -> dict:
    try:
        data = json.loads(marker_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def installed_ref(home: Optional[Path] = None) -> Optional[str]:
    m = _read_marker(home)
    return m.get("ref") if m.get("complete") else None


def is_installed(home: Optional[Path] = None) -> bool:
    """Code, venv, server binary, settings and a completed-install marker."""
    home = home or searxng_home()
    return bool(
        installed_ref(home)
        and (src_dir(home) / "searx" / "webapp.py").exists()
        and granian_bin(home).exists()
        and settings_path(home).exists()
    )


# ── settings.yml ─────────────────────────────────────────────────────


def render_settings(*, port: int, secret_key: str,
                    engines: tuple[dict[str, Any], ...] = ENGINES) -> str:
    """SearXNG's settings.yml for a private loopback instance.

    ``use_default_settings`` layers this over upstream's defaults, so only the
    deltas live here: loopback bind, JSON output (OFF upstream), limiter off
    (no bot protection needed on 127.0.0.1 — and it would need valkey), no
    metrics, no autocomplete calls, and a closed engine list.
    """
    if not secret_key or secret_key == "ultrasecretkey":
        raise ValueError("secret_key must be a generated value")
    doc = {
        "use_default_settings": {
            "engines": {"keep_only": [e["name"] for e in engines]},
        },
        "general": {
            "instance_name": "okuro SearXNG",
            "enable_metrics": False,
        },
        "search": {
            "formats": ["html", "json"],
            "autocomplete": "",
            "favicon_resolver": "",
        },
        "server": {
            "bind_address": "127.0.0.1",
            "port": int(port),
            "secret_key": secret_key,
            "limiter": False,
            "public_instance": False,
            "image_proxy": False,
            "method": "GET",
        },
        "valkey": {"url": False},
        "outgoing": {"request_timeout": 4.0, "max_request_timeout": 10.0},
        "engines": [dict(e) for e in engines if len(e) > 1],
    }
    if not doc["engines"]:
        doc.pop("engines")
    header = (
        "# Generated by okuro for its bundled SearXNG (AGPL-3.0-or-later,\n"
        f"# unmodified upstream {SEARXNG_REPO}). Loopback only. Re-running\n"
        "# `okuro service searxng install` rewrites this file and keeps secret_key.\n"
    )
    return header + yaml.safe_dump(doc, sort_keys=False, default_flow_style=False)


def _existing_secret(path: Path) -> Optional[str]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return None
    secret = ((data.get("server") or {}) if isinstance(data, dict) else {}).get("secret_key")
    if isinstance(secret, str) and len(secret) >= 32 and secret != "ultrasecretkey":
        return secret
    return None


def write_settings(home: Optional[Path] = None, *, p: Optional[int] = None) -> Path:
    """Write settings.yml with mode 0600, keeping an existing secret_key."""
    home = home or searxng_home()
    home.mkdir(parents=True, exist_ok=True)
    path = settings_path(home)
    secret = _existing_secret(path) or secrets.token_hex(32)
    text = render_settings(port=p or port(), secret_key=secret)
    tmp = path.with_suffix(".yml.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return path


# ── service ──────────────────────────────────────────────────────────


def service_spec(home: Optional[Path] = None, *, p: Optional[int] = None):
    """The okuro-searxng unit: granian serving upstream's WSGI app on loopback."""
    from okuro.system.service_manager import ServiceSpec

    home = home or searxng_home()
    bind_port = p or port()
    return ServiceSpec(
        name=SERVICE_NAME,
        description=f"okuro bundled SearXNG ({LICENSE}, unmodified upstream) on 127.0.0.1:{bind_port}",
        exec_start=[str(granian_bin(home)), "searx.webapp:app"],
        working_directory=src_dir(home),
        environment={
            "SEARXNG_SETTINGS_PATH": str(settings_path(home)),
            "GRANIAN_INTERFACE": "wsgi",
            "GRANIAN_HOST": "127.0.0.1",
            "GRANIAN_PORT": str(bind_port),
            "GRANIAN_WORKERS": "1",
            "GRANIAN_BLOCKING_THREADS": "4",
            "GRANIAN_WEBSOCKETS": "false",
            "GRANIAN_PROCESS_NAME": SERVICE_NAME,
        },
    )


def _manager(manager=None):
    if manager is not None:
        return manager
    from okuro.system.service_manager import get_service_manager

    return get_service_manager()


def _unit_installed(mgr) -> bool:
    for attr in ("_service_path", "_plist_path", "_recipe_path", "_xml_path"):
        fn = getattr(mgr, attr, None)
        if callable(fn):
            try:
                return Path(fn(SERVICE_NAME)).exists()
            except Exception:  # noqa: BLE001
                return False
    return False


# ── install ──────────────────────────────────────────────────────────


def _default_run(argv: list[str], *, cwd: Optional[str] = None,
                 env: Optional[dict] = None, log: Optional[Path] = None) -> None:
    """Run one install step, appending its output to install.log."""
    full_env = {**os.environ, "PIP_DISABLE_PIP_VERSION_CHECK": "1", **(env or {})}
    log = log or log_path()
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "ab") as fh:
        fh.write(("\n$ " + " ".join(argv) + "\n").encode())
        fh.flush()
        proc = subprocess.run(argv, cwd=cwd, env=full_env, stdout=fh, stderr=subprocess.STDOUT)
    if proc.returncode != 0:
        tail = ""
        try:
            tail = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-1]
        except OSError:
            pass
        raise SearxngError(f"`{' '.join(argv[:3])} …` failed (exit {proc.returncode}): {tail}")


def install(
    *,
    home: Optional[Path] = None,
    ref: Optional[str] = None,
    run: Optional[Runner] = None,
    python: Optional[str] = None,
    manager=None,
    start: bool = False,
    progress: Optional[Callable[[str], None]] = None,
) -> dict:
    """Install (or update to ``ref``) okuro's SearXNG. Idempotent.

    Steps, each skipped when its result is already in place for ``ref``:
    shallow-fetch the pinned commit → create the venv → install upstream's
    build prerequisites, SearXNG itself (editable, as upstream documents) and
    granian → write settings.yml (0600, secret kept) → write the service
    unit (not enabled). ``start=True`` starts it afterwards.
    """
    home = home or searxng_home()
    ref = ref or pinned_ref()
    runner = run or (lambda argv, **kw: _default_run(argv, log=log_path(home), **kw))
    say = progress or (lambda _msg: None)
    py = python or sys.executable
    src = src_dir(home)
    marker = _read_marker(home)
    same_ref = marker.get("ref") == ref and bool(marker.get("complete"))

    home.mkdir(parents=True, exist_ok=True)
    if not same_ref and marker:
        # A re-install to another commit is incomplete until its last pip step
        # lands — never leave the old "complete" marker describing new code.
        marker_path(home).write_text(json.dumps({**marker, "complete": False}), encoding="utf-8")

    if not (src / ".git").exists():
        say("Preparing the SearXNG checkout")
        src.mkdir(parents=True, exist_ok=True)
        runner(["git", "init", "-q", str(src)])
        runner(["git", "-C", str(src), "remote", "add", "origin", SEARXNG_REPO])
    if not same_ref or not (src / "searx" / "webapp.py").exists():
        say(f"Fetching SearXNG {ref[:12]}")
        # Into refs/remotes/origin/master so `master` tracks origin: SearXNG
        # derives its footer "Source code" link from the upstream remote.
        runner(["git", "-C", str(src), "fetch", "-q", "--depth", "1", "origin",
                f"+{ref}:refs/remotes/origin/master"])
        runner(["git", "-C", str(src), "checkout", "-q", "-B", "master",
                "refs/remotes/origin/master"])
        runner(["git", "-C", str(src), "branch", "-q", "--set-upstream-to=origin/master", "master"])
        same_ref = False

    if not venv_python(home).exists():
        say("Creating the SearXNG virtual environment")
        runner([py, "-m", "venv", str(venv_dir(home))])
        same_ref = False

    if not same_ref or not granian_bin(home).exists():
        vpy = str(venv_python(home))
        say("Installing SearXNG's build prerequisites")
        runner([vpy, "-m", "pip", "install", "-q", "-U", *BOOTSTRAP_PACKAGES])
        say("Installing SearXNG")
        runner([vpy, "-m", "pip", "install", "-q", "--use-pep517", "--no-build-isolation",
                "-e", str(src)], cwd=str(src))
        say("Installing the granian WSGI server")
        runner([vpy, "-m", "pip", "install", "-q", "-r", str(src / "requirements-server.txt")],
               cwd=str(src))
        marker_path(home).write_text(json.dumps({
            "ref": ref,
            "complete": True,
            "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "repo": SEARXNG_REPO,
        }, indent=2), encoding="utf-8")

    say("Writing settings.yml")
    write_settings(home)

    mgr = _manager(manager)
    say("Registering the okuro-searxng service")
    mgr.install(service_spec(home))
    if start:
        say("Starting SearXNG")
        mgr.start(SERVICE_NAME)
    return status(home, manager=mgr)


# ── runtime ──────────────────────────────────────────────────────────


def health(p: Optional[int] = None, *, http=None, timeout: float = 2.0) -> bool:
    """True when SearXNG answers /healthz on the loopback."""
    url = f"{base_url(p)}/healthz"
    try:
        if http is not None:
            return int(http(url, timeout)) == 200
        import httpx

        with httpx.Client(timeout=timeout, trust_env=False) as client:
            return client.get(url).status_code == 200
    except Exception:  # noqa: BLE001 — down is an answer, not a crash
        return False


def _config_block() -> dict:
    """``web_search.searxng`` from config.yaml, or ``{}``. Never raises."""
    from okuro.system.port_registry import read_config

    block = ((read_config().get("web_search") or {}).get("searxng") or {})
    return block if isinstance(block, dict) else {}


def autostart_enabled() -> bool:
    """``web_search.searxng.autostart`` in config.yaml (default on)."""
    return bool(_config_block().get("autostart", True))


# ── idle stop ────────────────────────────────────────────────────────
#
# Same shape as the inference gateway's ``idle_unload_s()``: environment
# first (a shell can override one run without editing a file), then this
# install's config, then the default. The config key is minutes because that
# is the unit a human reasons in; the env var is seconds because that is the
# unit a test needs.


def idle_stop_s() -> float:
    """Idle seconds before the bundled instance is stopped. ``0`` = never.

    ``OKURO_SEARXNG_IDLE_STOP_S`` (seconds) → ``web_search.searxng.
    idle_stop_min`` (minutes) → :data:`DEFAULT_IDLE_STOP_S`.
    """
    raw = os.environ.get("OKURO_SEARXNG_IDLE_STOP_S", "").strip()
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            _log.warning(
                "OKURO_SEARXNG_IDLE_STOP_S=%r is not a number — using the default",
                raw,
            )
    minutes = _config_block().get("idle_stop_min")
    if minutes is not None:
        try:
            return max(0.0, float(minutes) * 60.0)
        except (TypeError, ValueError):
            _log.warning(
                "web_search.searxng.idle_stop_min=%r is not a number — using the default",
                minutes,
            )
    return DEFAULT_IDLE_STOP_S


def note_search(home: Optional[Path] = None, *, now: Optional[float] = None) -> None:
    """Record that a search was just served by the bundled instance.

    Best-effort by construction: an unwritable home must never turn a served
    search into a failed one. The cost of a missed stamp is one extra idle
    window, which :func:`idle_stop_tick` grants anyway.
    """
    path = last_search_path(home)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{now if now is not None else time.time():.3f}\n",
                        encoding="utf-8")
    except OSError as exc:  # noqa: BLE001 — a stamp is never worth an exception
        _log.debug("searxng: could not stamp %s (%s)", path, exc)


def last_search_at(home: Optional[Path] = None) -> Optional[float]:
    """Epoch seconds of the last served search, or None if never stamped."""
    path = last_search_path(home)
    try:
        return float(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        pass
    try:  # a stamp someone truncated still has an mtime worth believing
        return path.stat().st_mtime
    except OSError:
        return None


def clear_search_stamp(home: Optional[Path] = None) -> None:
    """Drop the stamp — the instance is down, so idleness restarts from zero."""
    try:
        last_search_path(home).unlink()
    except OSError:
        pass


def idle_stop_tick(
    home: Optional[Path] = None,
    *,
    manager=None,
    http=None,
    window: Optional[float] = None,
    now: Optional[float] = None,
) -> dict:
    """Stop the bundled instance when no search has been served for ``window``.

    The daemon calls this once a minute. Returns a small dict rather than
    logging only, so the scheduler's task log says what it decided.

    A RUNNING INSTANCE WITH NO STAMP GETS A FULL WINDOW, not an immediate
    stop. That is the user who pressed Start in Settings › Keys, or an
    instance that outlived its stamp; killing it on the next tick would read
    as okuro fighting the button. The tick stamps it instead, and the ordinary
    rule applies from there.
    """
    home = home or searxng_home()
    if not is_installed(home):
        return {"action": "none", "reason": "not_installed"}

    limit = idle_stop_s() if window is None else max(0.0, float(window))
    if limit <= 0:
        return {"action": "none", "reason": "disabled", "window_s": limit}

    if not health(port(), http=http):
        # Down already. Drop a stale stamp so the next start begins clean.
        clear_search_stamp(home)
        return {"action": "none", "reason": "not_running"}

    moment = time.time() if now is None else now
    stamped = last_search_at(home)
    if stamped is None:
        note_search(home, now=moment)
        return {"action": "grace", "reason": "no_stamp", "window_s": limit}

    idle_for = max(0.0, moment - stamped)
    if idle_for < limit:
        return {"action": "none", "reason": "busy", "idle_s": round(idle_for, 3),
                "window_s": limit}

    try:
        stop(manager=manager, home=home)
    except Exception as exc:  # noqa: BLE001 — a stop that fails is not a crash
        _log.warning("searxng: idle stop failed (%s: %s)", type(exc).__name__, exc)
        return {"action": "error", "reason": f"{type(exc).__name__}: {exc}",
                "idle_s": round(idle_for, 3), "window_s": limit}
    _log.info("searxng: stopped after %.0fs idle (window %.0fs)", idle_for, limit)
    return {"action": "stopped", "idle_s": round(idle_for, 3), "window_s": limit}


def idle_stop_task() -> dict:
    """Daemon entry point for the ``searxng-idle-stop`` task.

    A stop that failed RAISES here: the instance keeps running and holding
    memory, and the run must say so (it used to be recorded "ok").
    """
    out = idle_stop_tick()
    if out.get("action") == "error":
        raise RuntimeError(f"searxng idle stop failed: {out.get('reason')}")
    return out


def status(home: Optional[Path] = None, *, manager=None, http=None,
           detail: bool = False) -> dict:
    """Installed / service / running facts — never a secret."""
    home = home or searxng_home()
    installed = is_installed(home)
    try:
        mgr = _manager(manager)
        svc = mgr.status(SERVICE_NAME)
        unit = _unit_installed(mgr)
    except Exception as exc:  # noqa: BLE001
        svc, unit = {"active": False, "state": f"unavailable ({type(exc).__name__})"}, False
    p = port()
    running = health(p, http=http) if installed else False
    ref = installed_ref(home)
    out = {
        "installed": installed,
        "running": running,
        "state": ("running" if running else "stopped" if installed else "not_installed"),
        "service": {"name": SERVICE_NAME, "unit_installed": unit,
                    "active": bool(svc.get("active")), "state": svc.get("state", "unknown")},
        "port": p,
        "url": base_url(p),
        "home": str(home),
        "ref": ref,
        "pinned_ref": pinned_ref(),
        "update_available": bool(installed and ref and ref != pinned_ref()),
        "autostart": autostart_enabled(),
        "idle_stop_s": idle_stop_s(),
        "last_search_at": last_search_at(home) if running else None,
        "license": LICENSE,
        "license_url": LICENSE_URL,
        "source_url": SEARXNG_REPO,
        "source_ref_url": f"{SEARXNG_REPO}/tree/{ref or pinned_ref()}",
    }
    if detail:
        out["footprint"] = footprint(home)
    return out


def start(*, manager=None, home: Optional[Path] = None) -> None:
    home = home or searxng_home()
    if not is_installed(home):
        raise SearxngError("bundled SearXNG is not installed — install it first")
    mgr = _manager(manager)
    if not _unit_installed(mgr):
        mgr.install(service_spec(home))
    mgr.start(SERVICE_NAME)


def stop(*, manager=None, home: Optional[Path] = None) -> None:
    """Stop the unit. Never ``disable`` — boot behaviour is not ours to change.

    The stamp goes with it: an instance that is down has no idle time to
    accumulate, and a stale stamp would make the next tick after a manual
    start look like a long-idle instance.
    """
    _manager(manager).stop(SERVICE_NAME)
    clear_search_stamp(home)


def ensure_running(
    *,
    autostart: Optional[bool] = None,
    manager=None,
    http=None,
    home: Optional[Path] = None,
    wait: float = 20.0,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[Optional[str], str, str]:
    """``(base_url, status, detail)`` for the chain's SearXNG step.

    Never INSTALLS — installing is the user's decision. Starts an installed,
    stopped instance when autostart is on (installing it was the consent).

    EVERY RETURN OF A URL STAMPS ``last-search``. This is the one funnel the
    search chain goes through to reach the bundled instance, so stamping here
    — rather than at each of the chain's outcomes — is what makes "idle" mean
    "no search served" and not "no *successful* search served". A query that
    reaches SearXNG and comes back empty still used it.
    """
    home = home or searxng_home()
    if not is_installed(home):
        return None, "not_installed", "bundled SearXNG is not installed"
    p = port()
    if health(p, http=http):
        note_search(home)
        return base_url(p), "ok", ""
    allowed = autostart_enabled() if autostart is None else autostart
    if not allowed:
        return None, "not_running", "bundled SearXNG is installed but stopped (autostart off)"
    try:
        start(manager=manager, home=home)
    except Exception as exc:  # noqa: BLE001
        return None, "not_running", f"could not start SearXNG ({type(exc).__name__}: {exc})"
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if health(p, http=http):
            note_search(home)
            return base_url(p), "ok", "started on demand"
        sleep(0.5)
    return None, "not_running", (
        f"SearXNG started but /healthz did not answer within {wait:g}s — "
        f"see `journalctl --user -u {SERVICE_NAME}`"
    )


def footprint(home: Optional[Path] = None) -> dict:
    """Disk used under the SearXNG home and resident memory of its processes."""
    home = home or searxng_home()
    total = 0
    for root, _dirs, files in os.walk(home):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    rss: Optional[int] = None
    try:
        import psutil

        # granian renames its processes (GRANIAN_PROCESS_NAME) through
        # setproctitle, which overwrites both the command line AND the
        # environ block /proc reads (measured 2026-09-22: environ came back
        # without SEARXNG_SETTINGS_PATH). The unit's working directory is the
        # checkout, so cwd identifies okuro's instance exactly.
        want = str(src_dir(home).resolve())
        total_rss = 0
        found = False
        for proc in psutil.process_iter(["memory_info"]):
            try:
                if proc.cwd() != want:
                    continue
            except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess, OSError):
                continue
            mem = proc.info.get("memory_info")
            if mem is not None:
                total_rss += int(mem.rss)
                found = True
        rss = total_rss if found else None
    except Exception:  # noqa: BLE001
        rss = None
    return {"disk_bytes": total, "rss_bytes": rss}
