# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Materialize renamed Python interpreters (copies on macOS, symlinks to the venv's python on Linux) so macOS Activity Monitor / launchd / Linux ps show "okuro-<service>" instead of "python", AND so the macOS Activity Monitor icon resolves to Okuro.icns instead of the generic Python rocket.
# index:
#   imports
#   _BUNDLE_RELATIVE_DIR
#   _LIBEXEC_RELATIVE_DIR
#   OKURO_BUNDLE_ID / BUNDLE_NAMES / def bundle_owner / def okuro_bundle /
#   def claim_okuro_bundle  (THE ownership predicate for ~/Applications/Okuro.app)
#   def ensure_okuro_interpreter
#   def _real_python_binary
#   def _ad_hoc_codesign
#   def _materialize_copy
#   def _venv_python
#   def _materialize_symlink
#   def _ensure_bundle_pyvenv_cfg
# AGENT_HEADER_END -->
"""Renamed Python interpreter for service ExecStart paths.

macOS sets a process's ``proc_name`` (the field Activity Monitor, the
Dock, ``ps -o comm`` and ``launchctl`` all read) ONCE at exec time, from
the basename of the executable image. ``setproctitle`` cannot change it
post-exec — that's a documented kernel limitation, not a library bug
(see py-setproctitle issue #10, claude-code issue #12433).

Symlinks don't help: ``proc_pidpath()`` resolves them to the real
target, so a symlink named ``okuro`` pointing at ``python`` still
shows up as ``python``.

The only working approach is to exec a real binary file whose
*filename on disk* is ``okuro-<service>``. We do that by copying the
venv's Python interpreter to the destination once at install time,
then pointing every service ExecStart / ProgramArguments at that
path instead of ``sys.executable``.

On macOS the copy goes INSIDE ``~/Applications/Okuro.app/Contents/MacOS/``
(when the bundle exists). Two reasons:

* Activity Monitor's icon column resolves a process's icon by walking
  up the binary's filesystem path looking for the enclosing ``.app``
  bundle. A binary at ``<venv>/libexec/okuro`` finds no bundle and
  Activity Monitor falls back to the generic Python interpreter icon.
  A binary at ``Okuro.app/Contents/MacOS/okuro-<service>`` resolves to
  Okuro.app → ``okuro.icns``.
* The bundle's ``Contents/Info.plist`` already declares
  ``CFBundleIdentifier = ai.okuro.app``, so launchctl/Dock/Spotlight
  treat the process as part of the Okuro app for app-association
  purposes (e.g. Force Quit shows it grouped under Okuro).

Because the bundle copy lives outside the venv, ``pyvenv.cfg`` lookup
needs a hand: Python walks up from ``sys.executable``'s parent looking
for ``pyvenv.cfg``. We materialize a copy of the venv's pyvenv.cfg at
``Okuro.app/Contents/pyvenv.cfg`` so the renamed binaries pick up the
venv's site-packages instead of falling back to the system interpreter.

Linux + macOS-without-bundle (e.g. fresh checkout before install.sh
ran) fall back to ``<venv>/libexec/okuro-<service>`` — same renaming
trick, no icon benefit but proc_name still right.

On Linux that libexec entry is a SYMLINK to the venv's own
``bin/python``, not a copy. Linux takes ``comm`` from the name the
process was exec'd under, so the symlink is enough for ``ps``. A copy
pins the base interpreter it was taken from: rebasing the venv onto
another Python (a uv-managed one, or the next OS release removing
``/usr/lib/python3.X``) left the copy loading the wrong stdlib
("No module named '_ssl'", measured 2026-10-23), and a copy of a
python-build-standalone binary cannot start at all. The symlink follows
whatever the venv points at, so the venv stays the one source of truth.

* On macOS we run an ad-hoc codesign on every copy so Gatekeeper
  doesn't refuse the unsigned duplicate (the original interpreter is
  signed; the copy inherits no signature).

* Idempotent: each call compares the source binary's mtime against the
  copy's (the copy carries it) and only re-copies on change. Safe to
  call on every install / update / service-install. On macOS this is
  also what keeps the copy's code identity stable: every re-copy is a
  new ad-hoc signature, and the Keychain asks again for each one.
"""

from __future__ import annotations

import logging
import os
import platform
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

logger = logging.getLogger("okuro.system.interpreter")

# Bundle-relative path. The .app bundle is created by install.sh on macOS
# (see install.sh ~ "Okuro.app" block). We place renamed copies in
# Contents/MacOS/ so Activity Monitor resolves their icon to Okuro.icns.
_BUNDLE_RELATIVE_DIR = "Applications/Okuro.app/Contents/MacOS"

# Linux + macOS fallback. libexec/ keeps the renamed binary off $PATH so it
# can never shadow the user-facing CLI script at <venv>/bin/okuro, while
# still being inside the venv so pyvenv.cfg discovery picks up <venv>/pyvenv.cfg
# one level above the binary's directory.
_LIBEXEC_RELATIVE_DIR = "libexec"


def _real_python_binary(interpreter: str | None = None) -> Path:
    """The BASE interpreter binary on disk, symlinks resolved.

    macOS proc_pidpath resolves symlinks at exec time, so a hard link or
    copy must be made of the *real* binary, not a symlink chain.

    Always the base interpreter (``sys._base_executable``), never the
    caller's own ``sys.executable``: inside an okuro process that is an
    earlier renamed copy (okuro-cli, okuro-daemon, ...). On macOS the ad-hoc
    signature of a copy depends on what it was copied FROM — measured
    2026-11-13 on macOS 27: ``okuro-cli`` copied from the Homebrew stub has
    cdhash b6d927..., copied from a signed ``okuro-orchestrator`` copy
    6c8a4c.... The Keychain binds "Always Allow" to that cdhash, so a source
    that depends on who ran the install re-asked the owner after updates.
    """
    if interpreter is None:
        interpreter = getattr(sys, "_base_executable", None) or sys.executable
    return Path(os.path.realpath(interpreter))


def _venv_root() -> Path:
    """Best-effort venv root. Returns parent of sys.executable's dir.

    For a venv layout like ``<venv>/bin/python3.12``, this is ``<venv>``.

    Important: do NOT ``.resolve()`` here. The venv's python is a symlink
    chain that ends at the system interpreter (``/usr/bin/python3.12``);
    resolving would walk us out of the venv to ``/`` (whose libexec we
    have no business writing to). ``sys.executable`` is already the venv
    path on a venv-activated process — use it as-is.
    """
    return Path(sys.executable).parent.parent


def _ad_hoc_codesign(target: Path, identifier: str | None = None) -> None:
    """Run ``codesign --force --sign - <target>`` on macOS.

    ``identifier`` names the signature when ``target`` is a temp file about to
    be renamed (codesign otherwise derives it from the temp file's name).

    Without this Gatekeeper refuses to exec the unsigned interpreter
    copy ("killed: 9" on launchd, "code signature invalid" in
    Console.app). Ad-hoc signing (``--sign -``) bypasses the team-id
    requirement; the resulting signature has no team and won't
    propagate trust, but launchd accepts it.
    """
    if platform.system() != "Darwin":
        return
    try:
        subprocess.run(
            ["codesign", "--force", "--sign", "-",
             *(["--identifier", identifier] if identifier else []), str(target)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
    except FileNotFoundError:
        logger.warning(
            "codesign not on PATH — interpreter copy at %s may be refused "
            "by Gatekeeper. Install Xcode Command Line Tools.",
            target,
        )
    except subprocess.CalledProcessError as exc:
        logger.warning(
            "codesign failed on %s: %s — Activity Monitor will still show "
            "the right name but launchd may refuse to start the service.",
            target,
            exc.stderr.decode("utf-8", errors="replace").strip(),
        )


def _materialize_copy(src: Path, target: Path) -> None:
    """Copy ``src`` to ``target`` unless the copy was made from this source.

    Skip-on-match is stat-only — no hash: the copy carries the source's
    mtime, so an equal mtime means "copied from this very source". Size is
    NOT compared: ``codesign`` rewrites the copy's signature, so its size
    never equals the source's. Comparing it made every call re-copy and
    re-sign (every ``okuro`` CLI run rewrote okuro-cli, measured 2026-11-13).

    Caller must catch OSError. We re-raise it so callers can surface the
    failure as a fallback to ``sys.executable``.
    """
    target.parent.mkdir(parents=True, exist_ok=True)

    src_stat = src.stat()
    if target.exists() and target.stat().st_mtime_ns == src_stat.st_mtime_ns:
        return

    # Built beside the target and swapped in whole (todo 0cefb277): the target
    # may be the interpreter a running service exec'd — Linux refuses to write
    # it (ETXTBSY), macOS rewrites the running image in place.
    tmp = target.with_name(f"{target.name}.installing.{os.getpid()}")
    try:
        shutil.copy2(src, tmp)
        tmp.chmod(0o755)
        _ad_hoc_codesign(tmp, identifier=target.name)
        # codesign rewrote the file and its mtime; put the source's back so the
        # check above recognises this copy next time.
        os.utime(tmp, ns=(src_stat.st_atime_ns, src_stat.st_mtime_ns))
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _venv_python() -> Path | None:
    """The venv's own ``bin/python``, symlinks NOT resolved.

    Not ``sys.executable``: inside a running service that IS
    ``<venv>/libexec/okuro-<service>``, and linking a service name at
    itself would loop. ``bin/python`` is the same for every okuro process
    in the venv. ``exists()`` follows the link, so a venv whose base
    interpreter is gone returns None and the caller copies instead.
    """
    bin_dir = _venv_root() / "bin"
    for name in ("python", "python3"):
        candidate = bin_dir / name
        if candidate.exists():
            return candidate
    return None


def _materialize_symlink(link_to: Path, target: Path) -> None:
    """Make ``target`` a relative symlink to ``link_to``.

    Replaces a regular file (the copy an earlier okuro left) or a symlink
    pointing elsewhere; a correct symlink is left alone. The swap is an
    atomic rename, so a service exec'ing ``target`` at that moment sees
    either the old entry or the new one, never a missing file.

    Caller must catch OSError, as for ``_materialize_copy``.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    rel = os.path.relpath(link_to, target.parent)

    if target.is_symlink() and os.readlink(target) == rel:
        return

    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        tmp.unlink()
    except FileNotFoundError:
        pass
    tmp.symlink_to(rel)
    os.replace(tmp, target)


def _ensure_bundle_pyvenv_cfg(bundle_macos_dir: Path) -> None:
    """Mirror the venv's pyvenv.cfg into the .app bundle.

    Python's site initialization walks up from ``sys.executable``'s
    parent directory looking for ``pyvenv.cfg``. For a renamed copy at
    ``Okuro.app/Contents/MacOS/okuro-orchestrator``, the walk visits
    ``Contents/MacOS/`` then ``Contents/`` — so we place the cfg at
    ``Contents/pyvenv.cfg`` and Python finds it. Without it the renamed
    copy falls back to the system interpreter's site-packages and
    ``import okuro`` fails (the user-visible "ModuleNotFoundError: no
    module named 'okuro'" symptom from the 2026-05-10 mac install).

    Copy AS-IS — do NOT rewrite ``home =``. ``home`` points at the BASE
    Python's bin dir (where stdlib lives one level up). Rewriting it to
    the venv's bin dir broke stdlib resolution because the venv's
    ``lib/pythonM.N/`` only contains site-packages, not the standard
    library. Site-packages discovery is handled separately via the
    Contents/lib/ symlink (see ``_ensure_bundle_lib_symlink``).
    """
    src_cfg = _venv_root() / "pyvenv.cfg"
    dst_cfg = bundle_macos_dir.parent / "pyvenv.cfg"  # Contents/pyvenv.cfg

    if src_cfg.exists():
        shutil.copy2(src_cfg, dst_cfg)
    else:
        # System Python install with no venv (unusual). Compiled-in PREFIX
        # in the binary handles stdlib; we still want sys.prefix away from
        # the bundle so site-packages discovery finds Contents/lib/.
        venv_bin = Path(sys.executable).parent
        dst_cfg.write_text(
            f"home = {venv_bin}\ninclude-system-site-packages = false\n"
        )


def _ensure_bundle_lib_symlink(bundle_macos_dir: Path) -> None:
    """Symlink the venv's ``lib/`` into the bundle's ``Contents/``.

    Python's site-packages lookup uses ``sys.prefix`` (set from the
    pyvenv.cfg containing directory). With pyvenv.cfg at
    ``Contents/pyvenv.cfg``, ``sys.prefix = <bundle>/Contents/``, so
    ``site.py`` looks for ``Contents/lib/pythonM.N/site-packages/``.
    Without this symlink that path is empty and ``import okuro`` fails
    even though stdlib resolution (which uses ``sys.base_prefix`` from
    pyvenv.cfg's ``home =``) works.

    Symlink (not copy) so subsequent ``pip install`` updates in the
    venv take effect immediately — the bundle stays in sync without
    having to re-run install.sh on every dependency change.
    """
    venv_lib = _venv_root() / "lib"
    bundle_lib = bundle_macos_dir.parent / "lib"

    if not venv_lib.exists():
        return

    if bundle_lib.is_symlink():
        try:
            if os.readlink(bundle_lib) == str(venv_lib):
                return  # already correct, nothing to do
            bundle_lib.unlink()
        except OSError:
            return  # can't read or remove — give up silently
    elif bundle_lib.exists():
        # A real directory at that path means somebody (user? prior
        # install?) materialized it deliberately. Don't clobber.
        return

    try:
        bundle_lib.symlink_to(venv_lib)
    except OSError as exc:
        logger.warning(
            "could not symlink %s -> %s (%s) — site-packages may be "
            "unreachable from the bundle's renamed Python copies, causing "
            "ImportError on launch.",
            bundle_lib,
            venv_lib,
            exc,
        )


# ── which .app is okuro's (report 9da9754e, finding I, 2026-11-30) ─────
#
# okuro used to own ~/Applications/Okuro.app BY NAME: install.sh mkdir'ed into
# it, _bundle_available() was "the directory exists", and every interpreter
# call rewrote Contents/MacOS/okuro and Contents/Info.plist. Safari's "Add to
# Dock" puts a web app called "Okuro" at exactly that path (the owner had one,
# bundle id com.apple.Safari.WebApp.8B0FF53E-…), so an install or update
# silently turned it into okuro's launcher, and the dev wipe deleted it.
#
# A bundle is okuro's when its Info.plist says CFBundleIdentifier ==
# OKURO_BUNDLE_ID (every okuro bundle has said so since the first generator,
# 291e78038). Anything else at the path — another app, a plist okuro cannot
# read — is somebody else's and is never written, rewritten or removed.
# Every reader of the question asks bundle_owner(): this module, install.sh
# (through claim_okuro_bundle), `okuro uninstall`; scripts/mac-wipe.sh carries
# the same rule in shell (a test holds the two to the same id).

OKURO_BUNDLE_ID = "ai.okuro.app"

#: Where okuro's .app may live, in order. "Okuro.app" is the name it has always
#: had; the second is taken only when the first holds another app, so okuro
#: still gets its Dock icon without touching the user's.
BUNDLE_NAMES = ("Okuro.app", "Okuro (okuro).app")


def _bundle_candidates(home: Path | None = None) -> list[Path]:
    return [(home or Path.home()) / "Applications" / name for name in BUNDLE_NAMES]


def bundle_owner(app: Path) -> str:
    """``"absent"`` (nothing at the path), ``"okuro"`` (its Info.plist names
    :data:`OKURO_BUNDLE_ID`) or ``"foreign"`` (anything else — including a
    directory with no readable Info.plist). The one ownership predicate."""
    app = Path(app)
    if not os.path.lexists(app):
        return "absent"
    try:
        with open(app / "Contents" / "Info.plist", "rb") as f:
            ident = plistlib.load(f).get("CFBundleIdentifier")
    except Exception:  # noqa: BLE001 — unreadable is not ours
        return "foreign"
    return "okuro" if ident == OKURO_BUNDLE_ID else "foreign"


def okuro_bundle(home: Path | None = None) -> Path | None:
    """The .app okuro uses: the first candidate that is okuro's, else the first
    free one; None when every candidate holds another app. No I/O but stat
    and the Info.plist reads."""
    owners = [(app, bundle_owner(app)) for app in _bundle_candidates(home)]
    for app, owner in owners:
        if owner == "okuro":
            return app
    for app, owner in owners:
        if owner == "absent":
            return app
    return None


def claim_okuro_bundle(home: Path | None = None) -> Path | None:
    """:func:`okuro_bundle`, created when it does not exist yet — with okuro's
    Info.plist written first, so the directory is okuro's (by the predicate)
    from the moment it exists. None when every candidate is another app's.
    install.sh calls this; nothing else creates the bundle."""
    app = okuro_bundle(home)
    if app is None or bundle_owner(app) == "okuro":
        return app
    try:
        app.parent.mkdir(parents=True, exist_ok=True)
        app.mkdir()                       # exclusive: never into something that just appeared
        (app / "Contents").mkdir()
        (app / "Contents" / "Info.plist").write_text(_BUNDLE_INFO_PLIST)
        (app / "Contents" / "MacOS").mkdir()
        (app / "Contents" / "Resources").mkdir()
    except FileExistsError:
        pass
    except OSError as exc:
        logger.warning("could not create %s (%s) — okuro runs without an app bundle", app, exc)
    return app if bundle_owner(app) == "okuro" else None


def _owned_bundle() -> Path | None:
    for app in _bundle_candidates():
        if bundle_owner(app) == "okuro":
            return app
    return None


def _bundle_macos_dir() -> Path:
    """``Contents/MacOS`` of okuro's own bundle — the default
    ``~/Applications/Okuro.app`` when okuro has none yet."""
    app = _owned_bundle()
    return (app / "Contents" / "MacOS") if app else Path.home() / _BUNDLE_RELATIVE_DIR


def _bundle_available() -> bool:
    """True iff an .app that is okuro's (:func:`bundle_owner`) exists.

    install.sh creates it on macOS (claim_okuro_bundle) before any service
    install, so this is normally True after a successful install. False
    during early bootstrap, on a dev box that hasn't run install.sh yet, or
    when the only bundles at okuro's names belong to other apps — callers
    then fall back to libexec/.
    """
    return _owned_bundle() is not None


# Canonical bundle launcher script. Sourced into ``Contents/MacOS/okuro``
# (lowercase — matches CFBundleExecutable, dodges case-insensitive APFS
# conflicts with a separate ``Okuro`` capital file). Bash sets up brew's
# PATH (launchd/Finder strip it) and execs the renamed Python copy living
# inside the same directory. Because the python binary IS inside the
# bundle, AppKit's NSBundle.mainBundle() resolves to Okuro.app and the
# Dock pulls okuro.icns instead of Python.framework's rocket icon.
_BUNDLE_LAUNCHER_SCRIPT = """#!/bin/bash
eval "$(/opt/homebrew/bin/brew shellenv 2>/dev/null)" || \\
eval "$(/usr/local/bin/brew shellenv 2>/dev/null)" || true
exec "$(dirname "$0")/okuro-cli" -m okuro.cli.main "$@"
"""

# Canonical Info.plist for Okuro.app. Written verbatim on every
# ``ensure_okuro_interpreter`` call so the bundle self-heals when an
# install.sh run aborts between binary materialization and heredoc
# (the 2026-05-10 Mac install regression). CFBundleExecutable matches
# the lowercase launcher filename.
_BUNDLE_INFO_PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleExecutable</key>
    <string>okuro</string>
    <key>CFBundleIdentifier</key>
    <string>ai.okuro.app</string>
    <key>CFBundleName</key>
    <string>Okuro</string>
    <key>CFBundleDisplayName</key>
    <string>Okuro</string>
    <key>CFBundleIconFile</key>
    <string>okuro</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>3.0.0</string>
    <key>CFBundleVersion</key>
    <string>3.0.0</string>
    <key>LSMinimumSystemVersion</key>
    <string>10.15</string>
    <key>NSHighResolutionCapable</key>
    <true/>
</dict>
</plist>
"""

_LSREGISTER_PATH = (
    "/System/Library/Frameworks/CoreServices.framework/Frameworks/"
    "LaunchServices.framework/Support/lsregister"
)


def _find_repo_icon_png() -> Path | None:
    """Locate the canonical 512x512 brand icon shipped with the package.

    Uses the import path of the ``okuro`` package so it works in both
    editable (``pip install -e .``) and real installs. Returns ``None``
    if the PNG can't be found — caller falls back to whatever icns is
    already on disk.
    """
    try:
        import okuro  # noqa: PLC0415

        pkg_root = Path(okuro.__file__).resolve().parent
        candidate = (
            pkg_root / "web" / "frontend" / "public" / "icons" / "icon-512.png"
        )
        if candidate.is_file():
            return candidate
    except Exception:  # noqa: BLE001
        pass
    return None


def _ensure_bundle_icns(resources_dir: Path) -> None:
    """Regenerate ``Contents/Resources/okuro.icns`` from the current PNG.

    Without this, an updated brand icon never reaches the Dock —
    install.sh's heredoc icns block can be skipped (the same abort path
    that stranded users on the 2026-05-10 stale-bundle bug), and
    ``setApplicationIconImage_`` reads the .icns from disk so the user
    keeps seeing the old render.

    Compares mtimes: if the source PNG is newer than the icns (or the
    icns doesn't exist), rebuild via ``sips`` + ``iconutil``. Falls back
    to copying the PNG if either tool is missing — NSImage accepts
    ``.icns`` and ``.png`` interchangeably as input to
    ``setApplicationIconImage_``.

    No-op on non-Darwin and when the source PNG is unreachable from the
    install (e.g. wheel build that excluded static assets).
    """
    if platform.system() != "Darwin":
        return

    src_png = _find_repo_icon_png()
    if src_png is None:
        return

    icns_path = resources_dir / "okuro.icns"
    if (
        icns_path.is_file()
        and icns_path.stat().st_mtime >= src_png.stat().st_mtime
    ):
        return  # already fresh

    try:
        resources_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.warning("could not create %s (%s)", resources_dir, exc)
        return

    sips_ok = shutil.which("sips") is not None
    iconutil_ok = shutil.which("iconutil") is not None
    if not (sips_ok and iconutil_ok):
        try:
            shutil.copy2(src_png, icns_path)
        except OSError as exc:
            logger.warning("icns fallback copy failed (%s)", exc)
        return

    import tempfile  # noqa: PLC0415

    with tempfile.TemporaryDirectory() as td:
        iconset = Path(td) / "okuro.iconset"
        iconset.mkdir()
        # Apple iconset spec: 16/32/128/256/512 base sizes + @2x retina
        # variants. iconutil tolerates a partial set, so per-size sips
        # failures don't abort the whole rebuild.
        for sz in (16, 32, 128, 256, 512):
            for is_retina in (False, True):
                actual = sz * 2 if is_retina else sz
                suffix = "@2x" if is_retina else ""
                out = iconset / f"icon_{sz}x{sz}{suffix}.png"
                subprocess.run(
                    [
                        "sips", "-z", str(actual), str(actual),
                        str(src_png), "--out", str(out),
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
        rc = subprocess.run(
            ["iconutil", "-c", "icns", str(iconset), "-o", str(icns_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if rc.returncode != 0:
            # Final fallback so we always end with SOMETHING fresh.
            try:
                shutil.copy2(src_png, icns_path)
            except OSError as exc:
                logger.warning(
                    "icns build failed and PNG copy failed (%s)", exc
                )


def _try_compile_native_launcher(target: Path) -> bool:
    """Compile ``launcher.c`` into a native Mach-O at ``target``.

    Why: framework Python (Apple's, Homebrew's) re-execs to its own
    ``Python.framework/Versions/X/Resources/Python.app/Contents/MacOS/Python``
    binary on every venv invocation. After that re-exec the kernel's
    ``_NSGetExecutablePath`` reports the framework path, so AppKit's
    ``NSBundle.mainBundle()`` always resolves to ``Python.app`` — Dock
    title shows "Python", icon shows the rocket. Renaming the binary,
    placing it inside Okuro.app/Contents/MacOS/, mutating pyvenv.cfg,
    nothing fixes this from inside Python — we ARE the framework once
    that re-exec runs.

    A C launcher that EMBEDS Python via ``Py_Main`` skips the re-exec
    entirely: dyld loads ``libpython.dylib`` into THIS process, and
    ``_NSGetExecutablePath`` returns our path inside Okuro.app. AppKit
    walks up MacOS/ → Contents/ → Okuro.app and pulls CFBundleName +
    CFBundleIconFile from the right plist. Tested empirically:

        $ /tmp/Test.app/Contents/MacOS/Test ...
        _NSGetExecutablePath: /tmp/Test.app/Contents/MacOS/Test
        mainBundle: /tmp/Test.app

    On success ``target`` is a real Mach-O binary linked against the
    venv's Python framework. Returns False (and logs a warning) if
    clang isn't available, ``python3-config`` can't be found, or the
    build fails — caller falls back to the bash trampoline + renamed
    Python copy approach (which fixes proc_name + icon but not the
    Dock title because of the framework forwarding above).
    """
    if platform.system() != "Darwin":
        return False
    if shutil.which("clang") is None:
        return False

    src_c = Path(__file__).resolve().parent / "launcher.c"
    if not src_c.is_file():
        return False

    # Skip the compile when the existing binary is at least as new as the
    # source. Without this every service install + every update.sh run
    # would re-invoke clang and re-codesign — wasted I/O and an annoying
    # codesign warning every time. mtime comparison matches the rest of
    # the helpers (no hash; the source is small enough that any edit
    # reliably bumps mtime).
    if (
        target.is_file()
        and target.stat().st_mtime >= src_c.stat().st_mtime
        # Guard against a previous install copying a Mach-O whose mtime
        # was preserved from a different machine. If the file isn't a
        # Mach-O at all (e.g. the bash trampoline from a fallback path),
        # always rebuild so we replace it with the native launcher.
        and target.stat().st_size > 1024
    ):
        return True

    # Locate python3-config. The venv's bin/ doesn't always symlink it
    # (Homebrew venv on the 2026-05-10 test box did not), so fall back
    # to the framework's bin via sysconfig.
    import sysconfig  # noqa: PLC0415

    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}"
    config_path = Path(sys.executable).parent / f"python{py_ver}-config"
    if not config_path.is_file():
        bindir = sysconfig.get_config_var("BINDIR") or ""
        if bindir:
            config_path = Path(bindir) / f"python{py_ver}-config"
    if not config_path.is_file():
        logger.warning(
            "python%s-config not found near %s — cannot compile native launcher",
            py_ver,
            sys.executable,
        )
        return False

    try:
        cflags = subprocess.check_output(
            [str(config_path), "--cflags"],
            text=True,
            stderr=subprocess.PIPE,
        ).split()
        # ``--embed`` is required on Python 3.8+ to get -lpython linked
        # against an embedding host (vs the default --ldflags which is
        # for extension modules and omits -lpython).
        ldflags = subprocess.check_output(
            [str(config_path), "--embed", "--ldflags"],
            text=True,
            stderr=subprocess.PIPE,
        ).split()
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        logger.warning("python%s-config invocation failed: %s", py_ver, exc)
        return False

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.warning("could not create %s (%s)", target.parent, exc)
        return False

    cmd = ["clang", *cflags, str(src_c), "-o", str(target), *ldflags]
    rc = subprocess.run(cmd, capture_output=True, text=True)
    if rc.returncode != 0:
        logger.warning(
            "clang build failed (rc=%d): %s\nstderr: %s",
            rc.returncode,
            " ".join(cmd),
            (rc.stderr or "").strip()[:500],
        )
        return False

    try:
        target.chmod(0o755)
    except OSError:
        pass
    _ad_hoc_codesign(target)
    return True


def _ensure_macos_bundle_launcher(bundle_macos_dir: Path) -> None:
    """Idempotently rewrite the bundle launcher + Info.plist + LaunchServices.

    Self-healing wrapper around what install.sh's heredocs were meant to
    do. The 2026-05-10 Mac install regression showed install.sh can abort
    between ``ensure_okuro_interpreter`` and the launcher heredoc, leaving
    the bundle with a stale lowercase ``okuro`` bash shim that runs
    ``$VENV/bin/okuro`` (a #!python console-script). The kernel resolves
    that shebang and execs bare ``$VENV/bin/python`` — proc_name reads
    ``python`` and AppKit falls back to Python.framework's rocket icon.

    This function makes every ``ensure_okuro_interpreter('okuro-cli')``
    call repair the bundle, so users no longer depend on install.sh's
    shell heredocs running to completion.

    Steps:
      * Overwrite ``Contents/MacOS/okuro`` with the canonical bash
        trampoline that exec's the renamed python copy.
      * Overwrite ``Contents/Info.plist`` with the canonical plist (the
        existing one may have stale CFBundleExecutable case or other
        drift).
      * Run ``lsregister -f`` to refresh LaunchServices' bundle cache so
        Spotlight launches the new launcher rather than a cached pointer
        to the old shim.

    All steps are best-effort; failures are logged but never raised.
    Bundle launcher is irrelevant for non-CLI service binaries; this
    helper still runs because re-pointing each service install at the
    bundle is the cheapest place to keep the launcher fresh.
    """
    contents_dir = bundle_macos_dir.parent
    launcher_path = bundle_macos_dir / "okuro"
    plist_path = contents_dir / "Info.plist"
    # Never rewrite another app's launcher or Info.plist (finding I): this
    # function overwrites both, so it asks the ownership predicate itself.
    if bundle_owner(contents_dir.parent) != "okuro":
        logger.warning("%s is not okuro's app (CFBundleIdentifier is not %s) — left untouched",
                       contents_dir.parent, OKURO_BUNDLE_ID)
        return

    # Prefer the compiled native launcher (defeats Python.framework's
    # __PYVENV_LAUNCHER__ re-exec, gives correct Dock title + icon AND
    # cmd-tab name). Fall back to the bash trampoline + renamed Python
    # copy if clang / python-config aren't available — that path fixes
    # proc_name and icon but NOT the Dock title, which is documented in
    # _try_compile_native_launcher's docstring.
    if not _try_compile_native_launcher(launcher_path):
        try:
            # Swapped in whole: the launcher may be running (todo 0cefb277).
            from okuro.sense.providers._profile_compliance import atomic_write_text

            atomic_write_text(str(launcher_path), _BUNDLE_LAUNCHER_SCRIPT, mode=0o755)
        except OSError as exc:
            logger.warning(
                "could not write bundle launcher %s (%s) — Spotlight "
                "launches may still hit the stale bash shim and show "
                "'python' in Activity Monitor.",
                launcher_path,
                exc,
            )
            return  # If launcher write failed, plist refresh is moot.

    try:
        plist_path.write_text(_BUNDLE_INFO_PLIST)
    except OSError as exc:
        logger.warning(
            "could not write bundle Info.plist %s (%s) — bundle metadata "
            "may be stale; Spotlight icon and Force Quit grouping may be "
            "wrong.",
            plist_path,
            exc,
        )
        return

    # Refresh okuro.icns from the package's icon-512.png if the source
    # is newer. install.sh's heredoc icns block can be skipped (same
    # abort path that left the launcher stale); doing it here makes the
    # icon update self-heal on every service install.
    _ensure_bundle_icns(contents_dir / "Resources")

    # Refresh LaunchServices so Spotlight + Dock pick up the new plist
    # AND new icns immediately rather than after the next periodic rescan.
    # Best-effort — missing or non-executable lsregister is non-fatal.
    bundle_root = contents_dir.parent  # ~/Applications/Okuro.app
    if Path(_LSREGISTER_PATH).is_file():
        try:
            subprocess.run(
                [_LSREGISTER_PATH, "-f", str(bundle_root)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
        except (subprocess.SubprocessError, OSError) as exc:
            logger.debug("lsregister -f failed (%s); LaunchServices cache "
                         "will refresh on next periodic rescan", exc)


def ensure_okuro_interpreter(service_name: str = "okuro") -> Path:
    """Materialize a renamed Python interpreter copy and return its path.

    On macOS, prefers ``~/Applications/Okuro.app/Contents/MacOS/<name>``
    so Activity Monitor shows both the right proc_name AND the Okuro
    icon (binary lives inside the bundle → bundle-association icon
    mapping). Falls back to ``<venv>/libexec/<name>`` if the bundle
    isn't present.

    On Linux, always uses ``<venv>/libexec/<name>``, as a symlink to the
    venv's ``bin/python`` (see the module docstring for why not a copy).

    Idempotent: re-copies only when the source binary's mtime/size has
    changed (e.g. after a Python point-release upgrade); a symlink that
    already points at the venv's python is left alone. Returns the path
    either way.

    Falls back to ``sys.executable`` if the copy can't be created
    (read-only filesystem, permission error, weird interpreter setup
    where ``sys.executable`` points at something exotic). Logs a
    warning so the failure is visible without breaking the install.
    """
    src = _real_python_binary()

    # ── macOS bundle path (preferred when the bundle exists) ─────────
    if platform.system() == "Darwin" and _bundle_available():
        bundle_dir = _bundle_macos_dir()
        target = bundle_dir / service_name
        try:
            _materialize_copy(src, target)
            _ensure_bundle_pyvenv_cfg(bundle_dir)
            _ensure_bundle_lib_symlink(bundle_dir)
            _ensure_macos_bundle_launcher(bundle_dir)
            return target
        except OSError as exc:
            logger.warning(
                "could not materialize %s in bundle (%s) — falling back "
                "to <venv>/libexec/. Activity Monitor will still show "
                "%s as the process name but the icon will be the generic "
                "Python rocket instead of Okuro.",
                target,
                exc,
                service_name,
            )
            # fall through to libexec path

    # ── Linux + macOS fallback ───────────────────────────────────────
    target = _venv_root() / _LIBEXEC_RELATIVE_DIR / service_name
    try:
        venv_python = _venv_python() if platform.system() == "Linux" else None
        if venv_python is not None:
            _materialize_symlink(venv_python, target)
        else:
            _materialize_copy(src, target)
        return target
    except OSError as exc:
        logger.warning(
            "could not materialize %s (%s) — falling back to sys.executable. "
            "On macOS this means Activity Monitor will keep showing the "
            "service as 'python' instead of '%s'.",
            target,
            exc,
            service_name,
        )
        return Path(sys.executable)
