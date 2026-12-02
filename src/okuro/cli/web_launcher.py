# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Shared helpers for launching the FastAPI/uvicorn server from the CLI.
# index:
#   imports
#   def pick_free_port
#   def start_server_thread
#   def wait_for_ready
#   def fetch_onboarding_state
#   def has_display
#   def open_in_browser
#   def _boot_page / def _boot_in_console   (the window's own starting / error page)
#   def _enable_qt_fullscreen   (a page may take the whole screen in the Qt window)
#   def open_in_webview   (boot= : bring a service up before loading the url)
#   def serve_until_signal
# AGENT_HEADER_END -->
"""Shared helpers for launching the FastAPI/uvicorn server from the CLI.

Used by `okuro init` (wizard mode) and `okuro dashboard` to:
  - pick a free port (preferred → fallback range → OS-assigned)
  - start uvicorn in a background thread
  - wait for /api/health to respond before opening the browser
  - route the browser to /onboarding or /dashboard based on state
  - degrade gracefully when no DISPLAY is available (SSH / headless)
"""

from __future__ import annotations

import importlib.util
import logging
import os
import platform
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Callable, Optional
from urllib.error import URLError
from urllib.request import urlopen
from okuro.db.engine import okuro_home

log = logging.getLogger("okuro.cli.web_launcher")

# pywebview reads this at IMPORT time (webview/guilib.py), so anything that
# writes it must run before `import webview`. See _pin_webview_backend.
_BACKEND_ENV = "PYWEBVIEW_GUI"


# Self-heal a poisoned webview profile. A caching service worker from an older
# build can keep serving a stale UI bundle that survives every reload (the SW
# intercepts the fetch) — and pywebview exposes no DevTools to unregister it.
# On each page load we check for Cache Storage: the current no-op SW never
# creates a cache, so the mere presence of one means a stale caching SW
# poisoned the profile. In that case purge every cache, unregister every SW,
# and reload ONCE. Steady state (no caches) → this is a no-op, no reload loop.
_SW_SELF_HEAL_JS = """
(async () => {
  try {
    if (!window.caches) return;
    const keys = await caches.keys();
    if (!keys.length) return;
    await Promise.all(keys.map((k) => caches.delete(k)));
    if ('serviceWorker' in navigator) {
      const regs = await navigator.serviceWorker.getRegistrations();
      await Promise.all(regs.map((r) => r.unregister()));
    }
    location.reload();
  } catch (e) {}
})();
"""


# ─── macOS Dock identity override ──────────────────────────────────────────
#
# Why this exists: when a Python process imports pyobjc / AppKit, AppKit
# resolves ``NSBundle.mainBundle()`` by walking up the executing binary's
# path looking for an enclosing ``.app`` containing ``Contents/Info.plist``.
# Python.framework ships with ``Resources/Python.app`` (CFBundleIdentifier
# ``org.python.python``, CFBundleIconFile ``PythonInterpreter.icns`` —
# the rocket). Because Python.framework's binary loader resolves the main
# bundle via the framework's own structure rather than the externally
# COPIED binary path, our renamed copy at
# ``Okuro.app/Contents/MacOS/okuro-cli`` does NOT win the resolution —
# AppKit still picks Python.app and the Dock shows "Python" with a rocket.
#
# Verified empirically on 2026-05-10 macOS 26.4.1 + python@3.13:
#     >>> from AppKit import NSBundle
#     >>> NSBundle.mainBundle().bundlePath()
#     '/opt/homebrew/.../Python.framework/.../Resources/Python.app'
#
# py2app gets around this by building a compiled C launcher that calls
# ``Py_Main`` AFTER manually setting bundle context. We don't use py2app.
# Instead, override the two user-visible identity surfaces via public
# PyObjC APIs:
#
#   1. ``NSProcessInfo.processInfo().setProcessName_("Okuro")`` — replaces
#      the Dock title and cmd-tab name. Must run BEFORE NSApplication is
#      ever created or the original "Python" name has already been cached.
#   2. ``NSApp.setApplicationIconImage_(NSImage('okuro.icns'))`` — replaces
#      the Dock icon AND the Activity Monitor icon column. Must run AFTER
#      NSApp.sharedApplication() exists (which pywebview triggers during
#      window creation).
#
# Bundle-association via Contents/MacOS/ binary placement remains useful
# for kernel ``proc_name`` and for service binaries that don't go through
# AppKit (e.g. pure CLI commands), so we keep the bundle layout fix on
# top of these AppKit-level overrides.


_OKURO_PROCESS_NAME = "Okuro"

# THE LAUNCHER'S NAME, AS THE WINDOW MUST REPEAT IT. install.sh [7/11] writes
# the app-grid / Dock entry as ``<this>.desktop``; a Wayland window is tied to
# that entry ONLY by its xdg_toplevel app_id being this exact string. Change
# one, change both — tests/cli/test_web_launcher_engine.py reads install.sh
# and fails when they drift.
_DESKTOP_ENTRY_ID = "okuro"


def _app_icon_path() -> Optional[Path]:
    """Locate the Okuro icon for the running app.

    RENAMED FROM ``_macos_icon_path``: under the Qt backend this feeds
    ``QApplication.setWindowIcon`` on Linux and Windows too, so a name that
    says macOS would have read as a specification to the next agent. The
    search order below is unchanged — candidate 2 is already a .png, which is
    what every non-Apple platform wants.

    Search order:
      1. ``Okuro.app/Contents/Resources/okuro.icns`` — if running from
         inside the bundle (the production case), this is right next to
         the executable. Build via:
         ``Path(sys.executable).parent.parent / "Resources" / "okuro.icns"``
      2. Repo's ``frontend/public/icons/icon-512.png`` — dev fallback
         when running from a checkout, no .icns generated yet. NSImage
         accepts .png too.
    """
    candidates: list[Path] = []
    try:
        candidates.append(
            Path(sys.executable).resolve().parent.parent
            / "Resources"
            / "okuro.icns"
        )
    except OSError:
        pass

    # Repo fallback — walk up from this file to find the icon.
    here = Path(__file__).resolve()
    for ancestor in here.parents:
        candidate = ancestor / "src" / "okuro" / "web" / "frontend" / "public" / "icons" / "icon-512.png"
        if candidate.is_file():
            candidates.append(candidate)
            break

    for path in candidates:
        if path.is_file():
            return path
    return None


def _set_macos_process_name() -> None:
    """Override ``NSProcessInfo.processName`` BEFORE pyobjc creates NSApp.

    Foundation imports do NOT initialize NSApplication; only AppKit
    imports trigger that. Calling this before ``import webview`` keeps
    the override deterministic — by the time pywebview reaches
    ``NSApplication.sharedApplication()``, the process name is already
    ``Okuro`` and gets cached into NSApp's display name.
    """
    if platform.system() != "Darwin":
        return
    try:
        from Foundation import NSProcessInfo  # noqa: PLC0415

        NSProcessInfo.processInfo().setProcessName_(_OKURO_PROCESS_NAME)
    except Exception as exc:  # noqa: BLE001
        log.debug("setProcessName_ failed (%s) — Dock title will say 'Python'", exc)

    # AND THE PROCESS NAME IS NOT WHERE macOS READS THE APP NAME FROM — but
    # the fix for that is NOT here, and deliberately so.
    #
    # Measured 2026-09-19 on macOS 26.6.2 / arm64, running the same probe down
    # two different launch paths inside one ad-hoc Okuro.app:
    #
    #   via Contents/MacOS/okuro     (compiled launcher.c, embeds Python)
    #       bundlePath   -> /Users/.../OkuroTest.app
    #       CFBundleName -> "Okuro"          <- from the real Info.plist
    #       processName  -> "okuro"
    #
    #   via Contents/MacOS/okuro-cli (a COPY of the framework interpreter)
    #       bundlePath   -> .../Python.framework/.../Python.app
    #       CFBundleName -> "Python"
    #       processName  -> "Python"
    #
    # So the name is already correct on the shipped path, with nothing patched
    # at runtime. `okuro.system.interpreter._try_compile_native_launcher`
    # builds that launcher at install time, and `launcher.c` explains the
    # mechanism: framework Python re-execs into Python.app and sets
    # __PYVENV_LAUNCHER__, so _NSGetExecutablePath reports the FRAMEWORK path
    # and AppKit walks up to Python.app. A launcher that dlopens libpython
    # never re-execs, so the executable path stays inside Okuro.app.
    #
    # AN EARLIER REVISION WROTE CFBundleName INTO THE LIVE infoDictionary HERE.
    # It worked — the dictionary is a mutable __NSDictionaryM and the menu bar
    # picked it up — but it was a patch over Homebrew's bundle to fix a
    # symptom that only appears when okuro is launched as bare venv Python,
    # which is not how it ships. Removed rather than kept as a fallback: a
    # second mechanism for the same fact is how the two of them drift.
    #
    # If the Dock or the menu bar ever says "Python" again, the question is
    # "did the native launcher get built?" — not "should we patch the name?".


def _set_macos_app_icon() -> None:
    """Override ``NSApp.applicationIconImage`` so the Dock shows okuro.icns.

    Re-applies on every call (cheap NSImage load + setter) because
    pywebview's NSApp initialization can clobber an icon set too early.
    Call once at create_window time AND again from the webview.start()
    callback so we win regardless of when NSApp was finalized.
    """
    if platform.system() != "Darwin":
        return
    icon_path = _app_icon_path()
    if icon_path is None:
        log.debug("no okuro.icns / icon-512.png on disk — Dock icon will be Python rocket")
        return
    try:
        from AppKit import NSApplication, NSImage  # noqa: PLC0415

        image = NSImage.alloc().initWithContentsOfFile_(str(icon_path))
        if image is None:
            log.debug("NSImage init failed for %s — keeping Python rocket", icon_path)
            return
        nsapp = NSApplication.sharedApplication()
        nsapp.setApplicationIconImage_(image)
        # Force the Dock to redraw — without this the change waits for
        # the next periodic redraw and the user briefly sees the rocket
        # before our icon takes over.
        try:
            nsapp.dockTile().display()
        except Exception:  # noqa: BLE001
            pass
    except Exception as exc:  # noqa: BLE001
        log.debug("setApplicationIconImage_ failed (%s) — Dock icon stays Python", exc)


def _set_qt_app_identity() -> None:
    """Give the Qt application its own name and icon.

    WHY THIS IS NOT THE macOS BLOCK ABOVE. That block drives AppKit directly;
    it was written for pywebview's cocoa backend (no longer used since the
    2026-10-13 engine pin), which created ``NSApplication`` from pyobjc, and
    ``NSBundle.mainBundle()`` then resolves to Homebrew's ``Python.app``.
    Under Qt the NSApplication belongs to Qt, so the identity is Qt's to set —
    ``QApplication.applicationName`` / ``applicationDisplayName`` feed the
    macOS Dock title and menu bar, and ``setWindowIcon`` feeds the Dock icon,
    the GNOME/KDE task list and the Windows taskbar from one call.

    IT CURES THE ICON, AND THE NAME WAS NEVER ITS JOB — measured by eye on
    macOS 26.6.2 on 2026-09-19, which corrects the guess this docstring used
    to carry. ``setWindowIcon`` owns the Dock tile outright, so the Python
    rocket is gone the moment Qt runs. The menu bar reads ``CFBundleName`` off
    the main bundle instead, and no runtime setter feeds it — that one is
    already solved on the shipped path by the compiled launcher in
    ``okuro.system.interpreter``; see the note in ``_set_macos_process_name``.

    Safe on every platform and every backend: it no-ops when Qt is not the
    thing running, because then there is no ``QApplication.instance()``.
    """
    try:
        from qtpy.QtGui import QIcon  # noqa: PLC0415
        from qtpy.QtWidgets import QApplication  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001 — not a Qt run
        log.debug("Qt identity skipped (no qtpy): %r", exc)
        return

    app = QApplication.instance()
    if app is None:
        log.debug("Qt identity skipped — no QApplication yet")
        return
    try:
        app.setApplicationName(_OKURO_PROCESS_NAME)
        app.setApplicationDisplayName(_OKURO_PROCESS_NAME)
        icon_path = _app_icon_path()
        if icon_path is not None:
            app.setWindowIcon(QIcon(str(icon_path)))
        else:
            log.debug("no icon on disk — Qt window keeps its default")
    except Exception as exc:  # noqa: BLE001
        log.debug("Qt identity failed: %r", exc)


def _enable_qt_fullscreen(window) -> None:
    """Let a page in the Qt window go TRULY fullscreen — the whole screen.

    THE SYMPTOM (todo bf252600, owner batch 2 item 4 A, 2026-11-28): the Made
    playlist player and Slides' present mode only ever filled the WINDOW,
    because the page read ``document.fullscreenEnabled === false`` and took its
    window-sized fallback (``made-playlist-player.tsx``, ``present-mode.tsx``).

    WHY IT WAS OFF. pywebview 6.2.1's Qt backend never sets QtWebEngine's
    ``FullScreenSupportEnabled`` (off by default) and never connects the page's
    ``fullScreenRequested`` signal — ``platforms/qt.py`` has neither. With the
    attribute off Chromium reports fullscreen as unavailable to every page; with
    it on but the signal unanswered, the request is refused.

    WHAT THIS DOES. Turns the attribute on and answers the request: accept it,
    and move the WINDOW to full screen and back, so the element Chromium makes
    fullscreen fills the screen and not only the view. Leaving (Esc, the page's
    own exit) restores what the window was — maximized stays maximized. It keeps
    pywebview's own ``is_fullscreen`` flag in step, so its ``toggle_fullscreen``
    still reads the truth.

    WHEN. ``window.events.before_show`` fires inside pywebview's ``BrowserView``
    constructor on the GUI thread (``should_lock=True``: synchronous), after the
    page and its profile exist and before the first load — the one moment the
    page can be configured from the thread that owns it. ``window.native`` is
    that ``BrowserView`` (a ``QMainWindow``) and ``native.webview`` its view.
    """
    native = getattr(window, "native", None)
    view = getattr(native, "webview", None)
    if view is None:
        log.warning("fullscreen not enabled: the Qt window has no web view yet")
        return
    try:
        from qtpy.QtWebEngineWidgets import QWebEngineSettings  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001 — not a QtWebEngine window
        log.debug("fullscreen not enabled (no QtWebEngine): %r", exc)
        return

    page = view.page()
    page.settings().setAttribute(QWebEngineSettings.WebAttribute.FullScreenSupportEnabled, True)
    was_maximized = {"v": False}

    def _on_request(request) -> None:
        request.accept()
        want = bool(request.toggleOn())
        if want == native.isFullScreen():
            return
        if want:
            was_maximized["v"] = native.isMaximized()
            native.showFullScreen()
        elif was_maximized["v"]:
            native.showMaximized()
        else:
            native.showNormal()
        native.is_fullscreen = want

    page.fullScreenRequested.connect(_on_request)


def _bind_qt_window_to_desktop_entry() -> None:
    """Tell Qt which ``.desktop`` entry this window belongs to — BEFORE it exists.

    THE SYMPTOM THIS CURES (GNOME 50 / Ubuntu 26.04, Wayland only): clicking
    okuro in the Dock started a second okuro instead of raising the open one,
    and the running window got its own Dock tile with the Python icon.

    THE MECHANISM, read from Qt 6.11 source (qtbase
    src/plugins/platforms/wayland/qwaylandwindow.cpp:160-169): when a window's
    surface is created, Qt sends ``xdg_toplevel.set_app_id`` with
    ``QGuiApplication::desktopFileName()`` — and when that is empty, with
    ``QFileInfo(applicationFilePath()).baseName()``. For okuro that path is the
    interpreter, ``python3.12``, so the app_id was ``python3``. GNOME matches a
    window to its launcher by app_id, so it found no running ``okuro.desktop``
    (Dock click = new launch) and showed the window as a separate app.

    WHY IT WORKED BEFORE. Under X11 the same window carried
    ``WM_CLASS = Okuro`` — Qt's xcb plugin capitalises argv[0]'s basename
    (``okuro``) — which ``StartupWMClass=Okuro`` matched. Measured on the
    owner's host: the Xorg log was last written 2026-10-22, the release
    upgrade ran 2026-10-26, and Ubuntu 26.04 ships no GNOME X11 session — so
    Qt now loads its Wayland plugin and that match went with it.

    WHY HERE AND NOT IN ``_set_qt_app_identity``. That runs from
    ``webview.start(func=...)``, after the window is on screen; the app_id is
    sent once, at surface creation. ``setDesktopFileName`` is static, so it is
    set before pywebview constructs the QApplication. Harmless on X11, macOS
    and Windows, which do not read it for window matching.
    """
    try:
        from qtpy.QtGui import QGuiApplication  # noqa: PLC0415

        QGuiApplication.setDesktopFileName(_DESKTOP_ENTRY_ID)
    except Exception as exc:  # noqa: BLE001 — a window without a Dock match beats no window
        log.warning("could not bind the window to %s.desktop: %r", _DESKTOP_ENTRY_ID, exc)


def _macos_post_start_callback() -> None:
    """Runs on the GUI loop right after ``webview.start`` initialises NSApp.

    pywebview's ``start(func=...)`` schedules ``func`` on the AppKit main
    runloop AFTER the NSApplication has been set up, the menu bar has been
    drawn, and the first window is on its way to the screen. That's the
    earliest moment we can reliably override the icon and have it stick
    against any internal AppKit reset that happens during launch sequence.
    Calling ``_set_macos_app_icon`` here is the second of two calls (the
    first is at create_window time as defence in depth).
    """
    _set_macos_app_icon()


def is_server_running(port: int, timeout_s: float = 0.5) -> bool:
    """True when something is already answering /api/health on ``port``."""
    url = f"http://127.0.0.1:{port}/api/health"
    try:
        with urlopen(url, timeout=timeout_s) as resp:
            return resp.status == 200
    except Exception:
        return False


def pick_free_port(
    preferred: int | None = None,
    fallback_range: tuple[int, int] | None = None,
    reserved: set[int] | None = None,
) -> int:
    """Return a free TCP port on 127.0.0.1.

    Tries ``preferred`` first, then each port in ``fallback_range`` (inclusive).
    Falls back to an OS-assigned ephemeral port if the whole range is taken.

    Defaults come from :mod:`okuro.system.port_registry` so we never accidentally
    hand out a port reserved for a long-running service (orchestrator on 13333,
    embed on 13334). Any port in ``reserved`` is skipped even if free.

    THE DEFAULT ``preferred`` USED TO BE ``orchestrator_port()`` — the one port
    this docstring promised never to hand out. The app window called this with
    no arguments whenever nothing answered on 13333, which during a service
    restart meant it took 13333 itself and the service could not bind
    (measured 2026-11-18, okuro-orchestrator FAILED for seven hours). The
    default is now the transient wizard port, and a reserved port is handed
    out only when a caller names it explicitly.
    """
    from okuro.system.port_registry import (
        wizard_fallback_range,
        wizard_port_preferred,
        reserved_okuro_ports,
    )

    explicit = preferred is not None
    if preferred is None:
        preferred = wizard_port_preferred()
    if fallback_range is None:
        fallback_range = wizard_fallback_range()
    # Always honour the canonical reserved set; callers can extend via the arg.
    skip = set(reserved_okuro_ports()) | (reserved or set())
    if explicit and preferred not in (reserved or set()):
        skip.discard(preferred)  # caller asked for it explicitly, that wins.

    def _is_free(p: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", p))
                return True
            except OSError:
                return False

    if preferred not in skip and _is_free(preferred):
        return preferred
    lo, hi = fallback_range
    for p in range(lo, hi + 1):
        if p in skip:
            continue
        if _is_free(p):
            return p
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server_thread(host: str, port: int) -> threading.Thread:
    """Start uvicorn serving okuro.orchestrator.api.main:app on a daemon thread."""
    import uvicorn

    config = uvicorn.Config(
        "okuro.orchestrator.api.main:app",
        host=host,
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)

    t = threading.Thread(target=server.run, name="okuro-uvicorn", daemon=True)
    t.start()
    return t


def wait_for_ready(port: int, timeout_s: float = 30.0, poll_s: float = 0.2) -> bool:
    """Poll /api/health until 200 or timeout. Returns True if ready."""
    url = f"http://127.0.0.1:{port}/api/health"
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urlopen(url, timeout=1.0) as resp:
                if resp.status == 200:
                    return True
        except (URLError, ConnectionError, OSError):
            pass
        time.sleep(poll_s)
    return False


def fetch_onboarding_state(port: int) -> Optional[dict]:
    """GET /api/onboarding/state. Returns parsed dict or None on error."""
    import json

    url = f"http://127.0.0.1:{port}/api/onboarding/state"
    try:
        with urlopen(url, timeout=2.0) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        log.debug("onboarding state fetch failed: %s", e)
        return None


def _macos_gui_session() -> bool:
    """True when this process belongs to the logged-in user's desktop (Aqua).

    macOS has no DISPLAY to look at. ``launchctl managername`` names the
    session the process runs in: "Aqua" in Terminal.app and in GUI-bound
    launch agents, "Background" over SSH or in a background agent (measured
    on macOS 27, 2026-11-13). Outside Aqua no window can be ours, and the
    browser fallback's `open` would land on whoever sits at the screen. When
    the question cannot be answered, keep the old answer (yes).
    """
    import subprocess

    try:
        out = subprocess.run(["launchctl", "managername"], capture_output=True,
                             text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return True
    name = out.stdout.strip()
    return name == "Aqua" or not name


def has_display() -> bool:
    """Heuristic: can this environment actually open a browser window?

    Returns False on typical headless servers (SSH without X forwarding,
    container with no desktop) and on macOS outside the desktop session
    (SSH, background agents) — an unattended install there must print the
    URL, not open a window on someone's screen. Windows: always True.
    """
    import sys

    if sys.platform == "darwin":
        return _macos_gui_session()
    if sys.platform.startswith("win"):
        return True
    # Linux: needs DISPLAY or WAYLAND_DISPLAY
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def open_in_browser(url: str) -> bool:
    """Open ``url`` in the user's default browser. Returns True on success."""
    try:
        return webbrowser.open(url, new=1, autoraise=True)
    except Exception as e:
        log.warning("webbrowser.open failed: %s", e)
        return False


def _module_present(name: str) -> bool:
    """find_spec without its trap: for a dotted name it IMPORTS the parent,
    and a missing parent raises ModuleNotFoundError instead of returning None
    (2026-11-13: no PyQt6 installed → the wizard crashed before it could fall
    back to the browser). Absent, broken or unimportable all mean "no"."""
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _qt_webengine_installed() -> bool:
    """True when pywebview's Qt backend can find QtWebEngine (the desktop extra)."""
    return _module_present("qtpy") and (
        _module_present("PySide6.QtWebEngineWidgets")
        or _module_present("PyQt6.QtWebEngineWidgets")
    )


def _pin_webview_backend() -> Optional[str]:
    """THE APP-WINDOW ENGINE POLICY — the one place it is stated.

    Decided by the owner on 2026-10-13 (memory 126242d4)::

        Linux, macOS   qt (QtWebEngine = Chromium), or NO window at all:
                       None, and the caller opens the user's normal browser
        Windows        PYWEBVIEW_GUI if set, else qt when installed,
                       else edgechromium (WebView2 = Chromium)

    Runs before ``import webview``: pywebview reads ``PYWEBVIEW_GUI`` at IMPORT
    time (``webview/guilib.py``), so a pin written afterwards is read by nobody.

    WHY NOT pywebview's OWN DEFAULT. ``guilib.py:93`` forces qt only on a KDE
    session, so every other Linux desktop got WebKitGTK from the same build.
    WebKitGTK 2.52.6 has no compositor path for animations — measured
    2026-09-18 with a 60fps recording of the real window, a WAAPI
    ``translateX`` froze for 633ms under a 700ms main-thread block where Chrome
    153 held 17ms. Nothing on our side can fix that, so on Linux and macOS
    there is no second window engine any more: no WebKitGTK window, no
    WKWebView window. Without the desktop extra okuro is a browser tab.

    WHY ``PYWEBVIEW_GUI`` IS IGNORED ON LINUX AND macOS. Qt is the only engine
    the policy allows there, so the variable could only ever select one the
    policy forbids (gtk, cocoa). It is overwritten with ``qt`` — a stale value
    in a user's shell must not bring WebKitGTK back. On Windows it still
    chooses between qt and edgechromium, both Chromium, so it stays honoured
    there and Windows behaves exactly as before.

    Returns the backend that will be used, or None for "open the browser".
    """
    override = os.environ.get(_BACKEND_ENV, "").strip().lower()

    if platform.system() == "Windows":
        if override:
            log.info("webview backend: %r (PYWEBVIEW_GUI override, not okuro's default)", override)
            return override
        if _qt_webengine_installed():
            os.environ[_BACKEND_ENV] = "qt"
            log.info("webview backend: qt (QtWebEngine/Chromium)")
            return "qt"
        log.info("webview backend: edgechromium (WebView2/Chromium)")
        return "edgechromium"

    if override and override != "qt":
        log.warning(
            "PYWEBVIEW_GUI=%r ignored — on %s the app window is Qt/QtWebEngine only",
            override, platform.system(),
        )
    if _qt_webengine_installed():
        os.environ[_BACKEND_ENV] = "qt"
        log.info("webview backend: qt (QtWebEngine/Chromium)")
        return "qt"
    log.warning(
        "app window: Qt/QtWebEngine not installed — opening the default browser. "
        "Install the desktop extra for the app window: pip install 'okuro[desktop]'"
    )
    return None


#: A boot step: called with ``report(message)``, returns None once the page at
#: ``url`` can be loaded, or the one sentence (cause + fix) to show instead.
BootFn = Callable[[Callable[[str], None]], Optional[str]]


def _boot_page(message: str, *, error: bool = False) -> str:
    """The window's own page while okuro brings its service up — or, when it
    cannot, the sentence that says why and what fixes it.

    The app window is frameless, so this page carries what the SPA shell
    normally provides: a drag strip (pywebview's ``.pywebview-drag-region``)
    and a close button (the JS bridge's ``close()``). Without them a window
    stuck on an error could be neither moved nor closed.
    """
    import html

    head = "okuro could not start" if error else "okuro is starting…"
    accent = "#e5484d" if error else "#8b8b94"
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Okuro</title><style>
html,body{{margin:0;height:100%;background:#0e0e10;color:#e8e8ea;
  font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}}
.bar{{height:36px;display:flex;justify-content:flex-end;align-items:center;padding:0 8px}}
.bar button{{background:none;border:0;color:#8b8b94;font-size:18px;cursor:pointer;
  width:32px;height:28px;border-radius:6px}}
.bar button:hover{{background:#1d1d21;color:#e8e8ea}}
main{{display:flex;flex-direction:column;justify-content:center;align-items:center;
  height:calc(100% - 36px);padding:0 32px;text-align:center}}
h1{{font-size:20px;font-weight:600;margin:0 0 12px}}
p{{margin:0;max-width:640px;color:{accent};white-space:pre-wrap;user-select:text}}
</style></head><body>
<div class="bar pywebview-drag-region"><button title="Close"
  onclick="window.pywebview&&window.pywebview.api.close()">&#x2715;</button></div>
<main><h1>{html.escape(head)}</h1><p id="detail">{html.escape(message)}</p></main>
<script>window.__okuroStatus=function(t){{document.getElementById('detail').textContent=t;}};</script>
</body></html>"""


def _boot_in_console(boot: BootFn) -> bool:
    """Run ``boot`` where no window can show it: say each step, then the verdict."""
    from .output import fail, info  # noqa: PLC0415

    def report(msg: str) -> None:
        if not msg.startswith("waiting for"):  # the per-poll tick is window-only
            info(msg)

    try:
        error = boot(report)
    except Exception as exc:  # noqa: BLE001
        error = f"okuro could not start ({exc})"
    if error is not None:
        fail(error)
        return False
    return True


def _serve_in_browser(url: str, reason: str) -> None:
    """THE browser fallback: open ``url`` in the user's browser, keep serving.

    One path for every way the window can be unavailable — no window engine
    under the policy above, pywebview failing to import, ``webview.start``
    failing — so the user sees the same message whichever one it was.
    """
    from .output import warn  # noqa: PLC0415

    log.warning("opening the default browser instead of the app window: %s", reason)
    warn(f"Opening Okuro in your browser — {reason}")
    open_in_browser(url)
    serve_until_signal()


def open_in_webview(
    url: str,
    title: str = "Okuro",
    width: int = 1440,
    height: int = 900,
    private_mode: bool = False,
    boot: Optional[BootFn] = None,
) -> None:
    """Open ``url`` in a native webview window — no browser chrome, no "Not
    secure" banner. BLOCKS the calling thread until the window closes.

    ``boot`` (2026-11-18): something has to come up before ``url`` can load —
    the okuro-orchestrator service. The window opens at once on its own
    "okuro is starting…" page, ``boot`` runs on a background thread with a
    ``report`` that updates that page, and the window then loads ``url`` —
    or shows boot's sentence (cause + fix) with a close button. Where no
    window can open, boot runs in the terminal first and the browser opens
    only if it succeeded.

    Must be called on the **main thread** (pywebview/Qt/WebView2 require the
    UI loop on the main thread). Uvicorn runs on a daemon background thread,
    so closing the window ends the process.

    Falls back to the user's browser (``_serve_in_browser``) when the policy in
    ``_pin_webview_backend`` names no window engine (Linux/macOS without the
    desktop extra) or pywebview fails to import or start.

    ``private_mode`` (default False) controls the webview's persistent
    storage. False = persistent (cookies, localStorage,
    IndexedDB, SW registrations, **back-forward cache including
    scroll-restoration** survive across launches; needed for the dashboard's
    People-graph layout). True = ephemeral (every launch is a fresh state;
    correct for one-shot flows like the onboarding wizard, where persistent
    scroll-restoration would otherwise land the user mid-flow on relaunch).

    audit 2026-04-27: macOS install report — wizard opened on page 5 inside
    pywebview while the same URL in Safari started at the splash. Cause:
    WKWebView's persistent WKWebsiteDataStore restored the back-forward
    cache state from a previous (failed) install attempt, including the
    scroll position. Browser opened separately uses a different data store
    so didn't see the cached state. cmd_init now passes private_mode=True
    for the wizard.
    """
    # MUST precede `import webview` — guilib resolves the backend at import
    # time, so a pin written afterwards is read by nobody.
    backend = _pin_webview_backend()
    if backend is None:
        if boot is not None and not _boot_in_console(boot):
            return
        _serve_in_browser(url, "the app window needs the desktop extra: pip install 'okuro[desktop]'")
        return

    # macOS: override Dock title BEFORE pyobjc creates NSApp. Without this,
    # the Dock and cmd-tab show "Python" because NSBundle.mainBundle()
    # resolves to Python.framework's Resources/Python.app — bundle-layout
    # tricks (renamed binary inside Okuro.app/Contents/MacOS) don't beat
    # Python.framework's own bundle resolution.
    _set_macos_process_name()

    try:
        import webview

        # A REAL DOWNLOAD PATH, FOR THE FIRST TIME ON THE DESKTOP.
        # `<a download>` was a silent no-op in the WebKit windows okuro used to
        # open (WKWebView, WebKitGTK) — which is why the artifacts viewer
        # routes binaries through `open_external` with a tokenised URL instead.
        # QtWebEngine has an actual download API, and pywebview wires it at
        # qt.py:449-450 — but only when this setting is on, and it ships off.
        # Turning it on costs nothing on edgechromium (it reads the same flag
        # and has no such hook).
        webview.settings["ALLOW_DOWNLOADS"] = True
    except Exception as e:
        if boot is not None and not _boot_in_console(boot):
            return
        _serve_in_browser(url, f"pywebview failed to import ({e})")
        return

    if backend == "qt":
        _bind_qt_window_to_desktop_entry()

    class _WindowApi:
        """JS bridge for the custom window chrome. The React shell renders its
        own top-bar (drag region + min/max/close icons) and calls these via
        ``window.pywebview.api.*``. Paired with ``frameless=True`` below to
        remove the OS title bar.

        Frameless windows don't get WM-assisted edge-resize on GNOME Mutter,
        so the shell renders its own 8 resize handles and drives them through
        ``get_bounds`` + ``resize_to``.
        """

        MIN_W = 640
        MIN_H = 400

        def __init__(self, backend: str) -> None:
            self._backend = backend
            self.window = None
            self._closing = False
            # Authoritative maximized state is kept in sync with the
            # window's actual OS-level state via pywebview event hooks
            # (see _wire_events below). Both user-button-initiated AND
            # WM-initiated transitions (Super+Up, double-click titlebar,
            # display manager shortcut) fire events.maximized /
            # events.restored — hooking both closes the old drift where
            # clicking our button after a WM maximize did nothing because
            # the local flag said we weren't maximized when we actually
            # were.
            self._maximized = False
            self._saved_bounds: dict | None = None

        # Called by open_in_webview once self.window is assigned.
        def _wire_events(self) -> None:
            if not self.window:
                return
            try:
                # The `+=` operator on pywebview Event subscribes a callable;
                # it fires on every state flip.
                self.window.events.maximized += lambda: self._on_window_event(True)
                self.window.events.restored += lambda: self._on_window_event(False)
            except Exception as exc:  # noqa: BLE001
                log.warning("failed to hook pywebview window events: %s", exc)

        def _on_window_event(self, maximized: bool) -> None:
            self._maximized = maximized

        def minimize(self) -> None:
            if self.window:
                self.window.minimize()

        def toggle_maximize(self) -> None:
            if not self.window:
                return
            # Query OS-level truth rather than trusting the local flag —
            # keeps us correct even if the subscribe above missed an event
            # or fires after this call.
            currently_max = self._is_currently_maximized()
            if currently_max:
                self._unmaximize()
            else:
                self._save_bounds()
                self.window.maximize()

        def _is_currently_maximized(self) -> bool:
            """The window's real maximized state, as the backend reports it.

            Both remaining backends fire ``events.maximized`` / ``restored``
            from the toolkit's own state change (pywebview 6.2.1: Qt
            ``changeEvent`` at qt.py:620-635, WinForms ``on_resize`` at
            winforms.py:417-430), so the flag ``_wire_events`` keeps IS the OS
            state. The GTK and Cocoa probes that used to live here went with
            those backends (memory 126242d4).
            """
            return self._maximized

        def _save_bounds(self) -> None:
            try:
                self._saved_bounds = {
                    "x": int(self.window.x),
                    "y": int(self.window.y),
                    "width": int(self.window.width),
                    "height": int(self.window.height),
                }
            except Exception:  # noqa: BLE001
                self._saved_bounds = None

        def _unmaximize(self) -> None:
            """Exit maximized state on the backend that is running.

            Qt: ``Window.restore()`` sets ``Qt.WindowNoState`` (qt.py
            ``on_window_restore``), which clears the maximized state and
            hands back Qt's own remembered normal geometry.

            edgechromium (Windows): unchanged from before the engine pin —
            a raw resize + move back to the bounds saved at maximize time.
            """
            if self._backend == "qt":
                self.window.restore()
                return
            b = self._saved_bounds or {"x": 100, "y": 100, "width": 1200, "height": 800}
            self.window.resize(int(b["width"]), int(b["height"]))
            self.window.move(int(b["x"]), int(b["y"]))

        def close(self) -> None:
            """Close the window and exit the process.

            The naive `self.window.destroy()` from here crashed macOS
            WKWebView builds: invoking destroy while we're still inside
            the js_api callback leaves the JS-side Promise in flight,
            WebKit tries to resolve it against a view that's being torn
            down, and the app dies (user had to force-quit).

            Fix: defer destroy to a worker thread so the callback returns
            first, then schedule destroy on pywebview's own main-thread
            dispatcher. A 2 s watchdog force-exits the process if
            webview.start() doesn't release — happens on some macOS
            builds where the runloop holds on even after all windows
            are destroyed, leaving a zombie process the user can't
            reach without Activity Monitor.
            """
            if self._closing:
                return
            self._closing = True
            import threading

            def _teardown() -> None:
                import os
                import time

                # Let the js_api Promise resolve before tearing down the
                # webview it was invoked from.
                time.sleep(0.15)
                try:
                    if self.window:
                        self.window.destroy()
                except Exception as exc:  # noqa: BLE001
                    log.warning(
                        "pywebview destroy failed (%s); force-exiting", exc
                    )
                    os._exit(0)
                    return
                # Fallback: if destroy succeeded but webview.start() hasn't
                # returned within 2 s, the runloop is stuck — exit the whole
                # process. Harmless when destroy DOES return cleanly (the
                # process has already exited by the time this sleep ends
                # since main returned and uvicorn is a daemon thread).
                time.sleep(2.0)
                log.info("pywebview did not release after close; force-exiting")
                os._exit(0)

            threading.Thread(
                target=_teardown, daemon=True, name="okuro-close"
            ).start()

        def get_bounds(self) -> dict | None:
            if not self.window:
                return None
            return {
                "x": int(self.window.x),
                "y": int(self.window.y),
                "width": int(self.window.width),
                "height": int(self.window.height),
            }

        def resize_to(self, w, h, x=None, y=None) -> None:
            if not self.window:
                return
            w = max(self.MIN_W, int(w))
            h = max(self.MIN_H, int(h))
            self.window.resize(w, h)
            # West edge sends only x, north edge sends only y, and the NE/SW
            # corners each send exactly one. The previous `x AND y` gate
            # meant those edges silently refused to move the window — so
            # dragging the west/north borders resized purely from the
            # opposite anchor (visually the edge didn't move). Move when
            # EITHER is supplied, substituting the current coord for the
            # missing axis.
            if x is not None or y is not None:
                cur_x = self.window.x
                cur_y = self.window.y
                self.window.move(
                    int(x) if x is not None else cur_x,
                    int(y) if y is not None else cur_y,
                )
            if os.environ.get("OKURO_WEBVIEW_DEBUG"):
                log.info(
                    "resize_to w=%s h=%s x=%s y=%s", w, h, x, y
                )

        def open_external(self, url: str) -> bool:
            """Open ``url`` in the user's default system browser.

            pywebview silently drops ``window.open(url, "_blank")`` and
            ``<a target="_blank">`` clicks on every backend (Qt, edgechromium)
            unless the host wires a ``new_window`` handler. Rather than
            wrestling per-backend signals, expose a JS-callable bridge
            that routes via Python's ``webbrowser`` module — same path
            as the splash-on-no-display fallback.

            The frontend prefers this over ``window.open`` whenever
            ``window.pywebview.api.open_external`` exists (see
            ``lib/api.ts``). Returns True if the OS reported success.

            Allowlist: http(s) and mailto only. Anything else (file://,
            javascript:, custom schemes) is refused — this bridge is
            callable from any in-page script and we don't want it to
            become a foot-gun.
            """
            if not isinstance(url, str):
                return False
            scheme = url.split(":", 1)[0].lower() if ":" in url else ""
            if scheme not in ("http", "https", "mailto"):
                log.warning("open_external refused scheme=%r", scheme)
                return False
            return open_in_browser(url)

    api = _WindowApi(backend)

    try:
        window = webview.create_window(
            title=title,
            url=None if boot is not None else url,
            html=_boot_page("") if boot is not None else None,
            width=width,
            height=height,
            resizable=True,
            frameless=True,
            # THE DRAG REGION IS THE ONLY THING THAT MOVES THIS WINDOW, and
            # easy_drag is NOT what switches it on or off. Verified 2026-09-17
            # against the installed pywebview 6.2.1:
            #
            #   webview/js/customize.js:89   attaches `mousedown` to
            #       document.body UNCONDITIONALLY, on every platform, and walks
            #       up from the target looking for the drag selector
            #   webview/__init__.py:122      that selector is
            #       `.pywebview-drag-region`
            #   webview/util.py:379-380      the extra whole-window drag that
            #       easy_drag would add is gated to `edgechromium`
            #   webview/platforms/qt.py:141,219
            #       the NATIVE drag handler is gated on `frameless and easy_drag`
            #
            # So the older note here — "easy_drag=True would hijack every
            # mousedown in the window" — was only ever true on Windows. On Qt
            # the JS path would do nothing at all; Qt would instead drive the
            # window from its own mouse-move handler, which is the real reason
            # to keep this False, because that would fight the custom
            # edge-resize bridge in _WindowApi.resize_to above.
            #
            # The region itself is mounted by the shell (`shell/App.tsx`, styled
            # in `shell/styles/shell.css`); `window-chrome.tsx`, which the old
            # note pointed at, is only reachable from the onboarding wizard, so
            # for the dashboard window there was no drag surface in the DOM at
            # all and the window could not be moved on any host.
            easy_drag=False,
            # pywebview defaults text_select=False — drag-to-select is
            # disabled at the webview layer, so no CSS
            # override (user-select: text on body) reaches the user. Force it
            # on so artifact text, prompts, logs, etc. are selectable.
            text_select=True,
            js_api=api,
        )
        api.window = window
        api._wire_events()
        if backend == "qt":
            # TRUE FULLSCREEN for a page that asks (the Made player, Slides'
            # present mode) — off in pywebview's Qt backend; see the function.
            window.events.before_show += _enable_qt_fullscreen
        # Self-heal a stale-service-worker-poisoned profile on every load.
        # See _SW_SELF_HEAL_JS — no-op once the profile is clean.
        def _purge_stale_service_worker() -> None:
            try:
                window.evaluate_js(_SW_SELF_HEAL_JS)
            except Exception as exc:  # noqa: BLE001
                log.debug("SW self-heal eval skipped: %r", exc)

        try:
            window.events.loaded += _purge_stale_service_worker
        except Exception as exc:  # noqa: BLE001
            log.debug("could not wire SW self-heal on loaded: %r", exc)
        # MEDIA PERMISSIONS NEED NO CODE HERE. Verified in pywebview 6.2.1:
        # qt.py:283 connects `featurePermissionRequested` and qt.py:293-299
        # grants MediaAudioCapture / MediaVideoCapture / MediaAudioVideoCapture
        # outright, denying everything else. So mic and camera work on Qt with
        # no help from us — and screen share, clipboard-read and notifications
        # are DENIED there. If okuro ever needs one of those, this is the seam,
        # not a new hook. (The WebKitGTK grant that used to sit here went with
        # that backend; memory 126242d4.)
        # macOS: override Dock icon NOW that NSApp.sharedApplication()
        # exists (pywebview triggers its creation during create_window).
        # Without this, the Dock shows Python.framework's rocket icon
        # because NSBundle.mainBundle() = Python.app, not Okuro.app.
        _set_macos_app_icon()
        # OKURO_WEBVIEW_DEBUG=1 → right-click to open devtools + pywebview
        # logs go to stderr. Useful when users report that custom chrome
        # (min/max/close, edge resize) misbehaves.
        debug = bool(os.environ.get("OKURO_WEBVIEW_DEBUG"))
        # Persistent storage profile so localStorage / cookies survive
        # window close + relaunch — REQUIRED for the dashboard so the
        # People-graph layout etc. survive. EPHEMERAL for the wizard so a
        # persisted back-forward cache (including scroll restoration — first
        # seen in the WKWebView window okuro used to open on macOS) cannot
        # land the user mid-flow when re-running install.sh after a failed
        # first attempt.
        # ``func`` runs on the GUI runloop AFTER pywebview's NSApp is up.
        # That's the earliest moment to override the Dock icon reliably —
        # calling setApplicationIconImage_ before this can be reset by
        # AppKit's own launch-sequence icon initialisation. Linux + Windows
        # backends accept ``func`` and ignore it gracefully.
        # THE IDENTITY PASS, AND IT IS NOW TWO PASSES, NOT ONE PLATFORM'S.
        # `start(func=...)` runs on the GUI runloop once the toolkit's
        # application object exists — the earliest point at which either
        # identity can be set and stick. Both calls are safe unconditionally:
        # the macOS one returns on non-Darwin, the Qt one returns when there
        # is no QApplication. Running both also covers the Qt-on-macOS case,
        # where Qt owns the identity but AppKit's icon setter still applies to
        # the same shared NSApplication.
        def run_boot() -> None:
            import json

            def report(msg: str) -> None:
                try:
                    window.evaluate_js(
                        f"window.__okuroStatus&&window.__okuroStatus({json.dumps(msg)})")
                except Exception as exc:  # noqa: BLE001 — a missed status line is cosmetic
                    log.debug("boot status not shown: %r", exc)

            try:
                error = boot(report)
            except Exception as exc:  # noqa: BLE001
                error = f"okuro could not start ({exc})"
            try:
                if error is None:
                    window.load_url(url)
                else:
                    log.warning("app window: %s", error)
                    window.load_html(_boot_page(error, error=True))
            except Exception as exc:  # noqa: BLE001 — the window was closed meanwhile
                log.debug("boot result not shown: %r", exc)

        def post_start() -> None:
            _set_macos_app_icon()
            _set_qt_app_identity()
            if boot is not None:
                # A daemon thread, not pywebview's func thread (non-daemon):
                # closing the window mid-boot must end the process.
                threading.Thread(target=run_boot, daemon=True, name="okuro-boot").start()
        if private_mode:
            webview.start(
                func=post_start,
                debug=debug,
                private_mode=True,
            )
        else:
            storage_path = str(okuro_home() / "webview")
            os.makedirs(storage_path, exist_ok=True)
            webview.start(
                func=post_start,
                debug=debug,
                private_mode=False,
                storage_path=storage_path,
            )
    except Exception as e:
        if boot is not None and not _boot_in_console(boot):
            return
        _serve_in_browser(url, f"the app window failed to start ({e})")


def serve_until_signal() -> None:
    """Block the main thread until SIGINT/SIGTERM.

    The uvicorn thread is daemonized so the process exits when the main
    thread returns. This function keeps the main thread parked so the
    server stays up.
    """
    import signal

    stop = threading.Event()

    def _handle(signum, frame):
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handle)
        except (ValueError, OSError):
            pass

    try:
        while not stop.is_set():
            stop.wait(timeout=1.0)
    except KeyboardInterrupt:
        pass
