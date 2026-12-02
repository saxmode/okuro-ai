# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Secure storage for secrets with Fernet encryption at rest.
# index:
#   imports
#   def real_user_home
#   def _default_keyring_dir
#   def os_entry_username
#   def _os_keyring_locked_now
#   class KeyringLockedError
#   def os_keyring_timeout
#   def unlock_hint
#   def os_keyring_state
#   def secrets_status
#   def _bounded
#   def _bounded_gated
#   def os_keyring_locked
#   def _os_keyring_call
#   def _get_from_os_keyring
#   def _set_in_os_keyring
#   def _delete_from_os_keyring
#   def _read_machine_id
#   def _read_or_create_machine_fallback
#   def _resolve_machine_id
#   def _derive_fernet_key_machine_bound
#   def _derive_unlock_code
#   def _normalize_unlock_code
#   class KeyringStorage
# AGENT_HEADER_END -->
"""Secure storage for secrets with Fernet encryption at rest.

Master password resolution order:
1. Explicit password passed to constructor
2. OKURO_KEYRING_PASSWORD env var (headless/CI/Docker)
3. OS credential store (GNOME Keyring / macOS Keychain / Windows Credential Locker),
   one entry per vault location (see ``os_entry_username``)
4. TM_KEYRING_PASSWORD env var (backward compat, will be removed)
5. Machine-bound HKDF-derived key (file fallback when no OS keyring is available)

Threat-model trade-off (file fallback):
    When the OS keyring is unavailable we no longer write the master password
    to ``~/.okuro/keyring/config.json`` in plaintext (audit finding #19,
    sprint 1E). Instead we derive the Fernet key with HKDF-SHA256 from the
    host machine-id (`/etc/machine-id`, `/var/lib/dbus/machine-id`, the
    macOS IOPlatformUUID, or a one-time random fallback file at
    ``~/.okuro/keyring/.machine-fallback``) plus a 32-byte random salt
    persisted in ``config.json``.

    Consequence — the vault is BOUND to the host. A backup of
    ``~/.okuro/keyring/`` restored to a different machine WILL fail to
    decrypt with a clear "bound to a different machine" error. This is
    intentional: a single-file leak (umask race, root, backup dump) no
    longer exposes the vault on its own — the attacker also needs the
    target machine's machine-id. To migrate to a new machine: copy the
    plaintext secrets via ``okuro keys export`` on the original host and
    re-import via ``okuro keys init`` + import on the new host.

Unlocking is a SEPARATE question from decrypting (see ``verify_unlock_secret``).
Key resolution above answers "can this process open the vault"; a remote
caller asking for a session must also answer "may it". On a machine-bound
vault the first answer is yes for everyone on the host, so the second one
cannot be derived from it — ``unlock_code()`` exists to answer it with proof
that the caller can read ``~/.okuro/keyring/`` itself.
"""

import base64
import hashlib
import json
import logging
import os
import platform
import secrets as secrets_mod
import stat
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

# The OS credential entry that holds a vault's master password. ONE ENTRY PER
# VAULT LOCATION: the default vault keeps exactly this entry (every release
# before 2026-10-20 used it for every vault, so the owner's vault reads the
# same entry and nothing migrates); any other location gets its own user,
# derived from its path by ``os_entry_username``. Before that, a temp, test or
# proof vault's initialize() overwrote the real vault's password, and the
# real vault no longer opened.
_OS_KEYRING_SERVICE = "okuro"
_OS_KEYRING_USERNAME = "master"

_HKDF_INFO = b"okuro-keyring-v1"
_HKDF_SCHEME = "hkdf-sha256-machine-id-v1"
_UNLOCK_CODE_INFO = b"okuro-keyring-unlock-code-v1"
_UNLOCK_CODE_BYTES = 15  # 120 bits → 24 base32 chars → 6 groups of 4
_MACHINE_FALLBACK_FILENAME = ".machine-fallback"
_RECOVERY_HINT = (
    "Keyring is bound to a different machine. To recover, re-run "
    "`okuro keys init` (existing secrets will be lost) or restore the "
    "original `~/.okuro/keyring/` from a backup made on the original machine."
)

log = logging.getLogger(__name__)


def real_user_home() -> Path:
    """Return the real user home, ignoring `$HOME` overrides.

    Subagents may run under a scoped HOME (`~/.okuro-agent-home/`) so that
    their MCP tool configs are isolated. But the encrypted keyring vault is
    per-UID, not per-process — resolving via `Path.home()` would send the
    subagent looking inside `~/.okuro-agent-home/.okuro/keyring/` where
    nothing exists. This helper ignores `$HOME` and reads the real home from
    the OS user database (POSIX) or `%USERPROFILE%` (Windows).
    """
    if platform.system() == "Windows":
        profile = os.environ.get("USERPROFILE")
        if profile:
            return Path(profile)
        return Path.home()
    try:
        import pwd
        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    except (KeyError, ImportError):
        return Path.home()


def _default_keyring_dir() -> Path:
    """The vault every okuro process opens unless a caller names another."""
    return real_user_home() / ".okuro" / "keyring"


def os_entry_username(keyring_dir: Optional[Path] = None) -> str:
    """The OS credential store user that holds THIS vault's master password.

    ``master`` for the default vault, however it is spelled (``None``, the
    path itself, a symlink to it). For any other location ``master@`` plus the
    first 12 hex digits of SHA-256 over its resolved absolute path, so get, set
    and delete of one vault never address another vault's password.
    """
    if keyring_dir is None:
        return _OS_KEYRING_USERNAME
    here = os.path.realpath(os.fspath(keyring_dir))
    if here == os.path.realpath(os.fspath(_default_keyring_dir())):
        return _OS_KEYRING_USERNAME
    digest = hashlib.sha256(os.fsencode(here)).hexdigest()[:12]
    return f"{_OS_KEYRING_USERNAME}@{digest}"


def _os_keyring_locked_now() -> bool:
    """One unbounded look at the lock state. Call ``os_keyring_locked``.

    Mirrors ``SecretService.Keyring.get_preferred_collection`` WITHOUT its
    ``unlock()`` call. Backends that cannot prompt report False. Any error
    answering the question reports False too: the caller then behaves as it
    always did, and its own ``except`` covers a failing store.
    """
    if _use_mac_keychain_cli():
        return False  # macOS goes through `security`, which has no such probe
    try:
        import keyring as kr
        backend = kr.get_keyring()
        candidates = list(getattr(backend, "backends", None) or [backend])
        for b in candidates:
            if not type(b).__module__.endswith("SecretService"):
                continue
            import secretstorage
            bus = secretstorage.dbus_init()
            try:
                if hasattr(b, "preferred_collection"):
                    col = secretstorage.Collection(bus, b.preferred_collection)
                else:
                    col = secretstorage.get_default_collection(bus)
                return bool(col.is_locked())
            finally:
                try:
                    bus.close()
                except Exception:
                    pass
    except Exception:
        return False
    return False


# ---- bounded, non-prompting access to the OS credential store -------------
#
# The class this closes: an interactive OS-credential call on a headless
# startup path with no bound. Every okuro process reaches the OS keyring
# through the three helpers below and nothing else, so bounding them here
# bounds every caller — orchestrator, daemon, MCP servers, CLI.
#
# Two guards, because they fail differently:
#   1. the Locked probe  — a locked collection is reported, never unlocked
#                          (no prompt is ever opened by a service);
#   2. the time bound    — every call runs in a worker thread and is given
#                          up after OKURO_OS_KEYRING_TIMEOUT seconds (default
#                          10), for a store that answers nothing at all.
# At most one worker is outstanding: a caller arriving while one is stuck
# gets "unresponsive" at once instead of stacking another stuck thread.
#
# BUSY is not STUCK. Callers queue on _call_gate for up to the time bound, so
# a second thread arriving while a healthy ~15 ms lookup is in flight waits
# for it instead of being told the store is dead. Measured 2026-10-05: the
# gate missing, Sync all + Re-tier all ran two batches in the orchestrator and
# 13 repos failed "the OS keyring is not answering" within 11 ms while the
# keyring was unlocked and answering; 4 concurrent lookups → 3 refused in 0-5 ms.

_call_gate = threading.Lock()

KEYRING_OPEN = "open"
KEYRING_LOCKED = "locked"
KEYRING_UNRESPONSIVE = "unresponsive"
KEYRING_UNKNOWN = "unknown"
KEYRING_UNAVAILABLE = "unavailable"  # the store answered, with an error
_BLOCKED_STATES = (KEYRING_LOCKED, KEYRING_UNRESPONSIVE)

_DEFAULT_OS_KEYRING_TIMEOUT = 10.0
_STUCK_WORKER_GRACE = 60.0   # a worker stuck this long no longer blocks a retry
_MAX_ABANDONED_WORKERS = 4   # hard cap on stuck threads one process may hold

_os_state_lock = threading.Lock()
_os_state = {"state": KEYRING_UNKNOWN, "since": 0.0}
_worker: dict = {"thread": None, "started": 0.0}
_abandoned_workers = 0


class KeyringLockedError(ValueError):
    """The master password lives in an OS keyring that is locked (or not
    answering). Nothing was prompted and nothing waited; the secret becomes
    readable by itself once the keyring is unlocked — no restart needed.

    A ``ValueError`` so every caller that already handles "Master password
    not found" keeps working unchanged.
    """

    def __init__(self, state: str = KEYRING_LOCKED):
        self.state = state
        super().__init__(f"Master password not found: {unlock_hint(state)}")


def os_keyring_timeout() -> float:
    """Seconds any OS-keyring call may take (``OKURO_OS_KEYRING_TIMEOUT``)."""
    try:
        value = float(os.environ.get("OKURO_OS_KEYRING_TIMEOUT", ""))
        return value if value > 0 else _DEFAULT_OS_KEYRING_TIMEOUT
    except ValueError:
        return _DEFAULT_OS_KEYRING_TIMEOUT


def unlock_hint(state: str = KEYRING_LOCKED) -> str:
    """The one-line instruction a user sees while secrets are locked.

    ``OKURO_KEYRING_UNLOCK_HINT`` overrides it. Otherwise, when the host has
    ``~/unlock-keyring.sh`` (the headless D-Bus unlock), the line names the
    exact ssh command for THIS host, resolved at runtime.
    """
    override = os.environ.get("OKURO_KEYRING_UNLOCK_HINT")
    if override:
        return override
    what = "Secrets locked" if state != KEYRING_UNRESPONSIVE else (
        "Secrets unavailable — the OS keyring is not answering")
    home = real_user_home()
    if (home / "unlock-keyring.sh").exists():
        import getpass
        import socket
        return (f"{what} — run: ssh -t {getpass.getuser()}@{socket.getfqdn()} "
                f"./unlock-keyring.sh")
    return f"{what} — unlock the login keyring in the desktop session"


def os_keyring_state() -> dict:
    """Last observed state of the OS keyring: ``{"state", "since"}``.

    ``state`` is one of open / locked / unresponsive / unavailable / unknown. Updated by
    every bounded call below; reading it never touches D-Bus.
    """
    with _os_state_lock:
        return dict(_os_state)


def secrets_status() -> dict:
    """What a UI or tool shows: ``{"locked": bool, "state", "hint"}``."""
    state = os_keyring_state()["state"]
    locked = state in _BLOCKED_STATES
    return {"locked": locked, "state": state,
            "hint": unlock_hint(state) if locked else ""}


def _record_state(state: str) -> None:
    import time
    with _os_state_lock:
        previous = _os_state["state"]
        if previous == state:
            return
        _os_state["state"] = state
        _os_state["since"] = time.time()
    # Log transitions only: a service polling a locked keyring every few
    # seconds must not write a line per poll.
    if state in _BLOCKED_STATES:
        log.warning("OS keyring %s — secrets that need the master password "
                    "are unavailable until it is unlocked. %s",
                    state, unlock_hint(state))
    elif previous in _BLOCKED_STATES:
        log.info("OS keyring %s again — secrets load without a restart", state)


class _Unresponsive(Exception):
    pass


def _bounded(fn):
    """Run ``fn`` in a worker thread; give up after ``os_keyring_timeout()``.

    Callers are serialised on ``_call_gate``: one arriving while a healthy
    call is in flight waits up to the time bound for its turn. Raises
    ``_Unresponsive`` on timeout (of the wait or of the call), or immediately
    while an earlier worker is still stuck. Re-raises whatever ``fn`` raised.
    """
    if not _call_gate.acquire(timeout=os_keyring_timeout()):
        raise _Unresponsive()
    try:
        return _bounded_gated(fn)
    finally:
        _call_gate.release()


def _bounded_gated(fn):
    global _abandoned_workers
    import time
    with _os_state_lock:
        prev = _worker["thread"]
        if prev is not None and prev.is_alive():
            stuck_for = time.monotonic() - _worker["started"]
            if (stuck_for < _STUCK_WORKER_GRACE
                    or _abandoned_workers >= _MAX_ABANDONED_WORKERS):
                raise _Unresponsive()
            _abandoned_workers += 1
        box: dict = {}

        def run():
            try:
                box["value"] = fn()
            except BaseException as exc:  # noqa: BLE001 — re-raised below
                box["error"] = exc

        t = threading.Thread(target=run, name="okuro-os-keyring", daemon=True)
        _worker["thread"], _worker["started"] = t, time.monotonic()
    t.start()
    t.join(os_keyring_timeout())
    if t.is_alive():
        raise _Unresponsive()
    if "error" in box:
        raise box["error"]
    return box.get("value")


def os_keyring_locked() -> bool:
    """True when touching the OS credential store would block: the collection
    is locked (an unlock would open a PROMPT) or the store does not answer
    within ``os_keyring_timeout()``.

    Measured 2026-09-28: with the GNOME "Login" collection locked, the
    ``keyring`` SecretService backend calls ``collection.unlock()``, which
    waits for a GUI prompt nobody sees. It never raises, so okuro-daemon and
    okuro-orchestrator sat "active (running)" for two hours without binding
    a port (stack: api/main.py _load_api_token → KeyringStorage.__init__ →
    here). A headless service must never wait on a human.
    """
    try:
        locked = _bounded(_os_keyring_locked_now)
    except _Unresponsive:
        _record_state(KEYRING_UNRESPONSIVE)
        return True
    _record_state(KEYRING_LOCKED if locked else KEYRING_OPEN)
    return bool(locked)


# ---- macOS: the Keychain through Apple's /usr/bin/security -----------------
#
# macOS asks the owner before a process reads a Keychain item it did not
# create, and binds the answer ("Always Allow") to the ASKING binary's code
# identity. okuro's processes carry several ad-hoc identities — the renamed
# interpreter copies (okuro-orchestrator, okuro-daemon, ...) and Homebrew's
# Python.app (every daemon task child, every MCP server) — and an update, a
# Homebrew Python upgrade or a new kind of process brings a new one. Measured
# on the owner's Mac 2026-10-10..11-11: a Keychain dialog nearly every day,
# each spawned within a second of an okuro read of this entry.
#
# So on macOS no okuro process reads the Keychain itself. Every get, set and
# delete runs /usr/bin/security: ONE identity for all of them, Apple-signed,
# unchanged by okuro updates, Python upgrades and new processes. An entry
# `security` creates trusts it from the start (the creator is trusted), so a
# fresh install never sees a dialog; an entry written before asks once — for
# `security` — and never again (``macos_keychain_consent`` raises that one
# dialog in the foreground during an update). Claude Code keeps its own login
# in the Keychain the same way.
#
# At most one such dialog exists at a time, across all okuro processes: a call
# holds a lock file for as long as its `security` process lives (the child
# inherits the locked descriptor), so a dialog left unanswered for hours is
# not joined by one more per daemon task.

_SECURITY_CLI = "/usr/bin/security"
_SEC_ITEM_NOT_FOUND = 44  # errSecItemNotFound (-25300) as security's exit status
_KEYCHAIN_LOCK_NAME = ".keychain-call.lock"


class MacKeychainError(RuntimeError):
    """``security`` failed for a reason other than "no such entry"."""


def _use_mac_keychain_cli() -> bool:
    return platform.system() == "Darwin"


def _run_security(args: list, *, stdin: Optional[str] = None,
                  pass_fds: tuple = ()) -> subprocess.CompletedProcess:
    """Run /usr/bin/security — the one place okuro executes it."""
    return subprocess.run(
        [_SECURITY_CLI, *args], input=stdin, capture_output=True, text=True,
        check=False, pass_fds=pass_fds)


def _macos_security_single_flight(args: list, *, stdin: Optional[str] = None):
    """``_run_security`` while holding the cross-process Keychain lock.

    Waits for the lock up to ``os_keyring_timeout()`` (a healthy call holds
    it for milliseconds); a lock held longer means another okuro process's
    `security` is waiting on the owner, and this call reports that instead of
    raising a second dialog.

    macOS only, and an ``fcntl`` lock on purpose: ``security`` inherits the
    locked descriptor, so the lock lives as long as that child — a lock the
    portable ``okuro.system.file_lock`` cannot give on Windows.
    """
    if not _use_mac_keychain_cli():
        raise MacKeychainError(f"/usr/bin/security is the macOS Keychain — not on {platform.system()}")
    import fcntl
    import time

    lock_dir = _default_keyring_dir()
    lock_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(lock_dir / _KEYCHAIN_LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + os_keyring_timeout()
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise _Unresponsive()
                time.sleep(0.05)
        # The child inherits the locked descriptor: the lock lives exactly as
        # long as the `security` process, even past this process's exit.
        return _run_security(args, stdin=stdin, pass_fds=(fd,))
    finally:
        os.close(fd)


def _check_attr(value: str) -> str:
    """Service and account names go on a `security -i` command line."""
    if not value or not all(c.isalnum() or c in "@._-" for c in value):
        raise ValueError(f"unsupported Keychain attribute {value!r}")
    return value


def _parse_security_password(stderr: str) -> str:
    """The password from ``find-generic-password -g`` (it prints to stderr).

    ``password: "text"`` when every byte is printable, else
    ``password: 0x<HEX>  "<escaped>"``; the hex form is decoded, so a
    password that merely looks like hex is never mistaken for it.
    """
    for line in stderr.splitlines():
        if not line.startswith("password:"):
            continue
        rest = line[len("password:"):].strip()
        if rest.startswith("0x"):
            return bytes.fromhex(rest[2:].split()[0]).decode("utf-8")
        if len(rest) >= 2 and rest[0] == '"' and rest[-1] == '"':
            return rest[1:-1]
        return ""
    raise MacKeychainError("security printed no password line")


class _MacKeychainCLI:
    """The three calls okuro makes, in the ``keyring`` module's shape."""

    BACKEND_NAME = "macOS Keychain via /usr/bin/security"

    @staticmethod
    def get_password(service: str, username: str) -> Optional[str]:
        r = _macos_security_single_flight(
            ["find-generic-password", "-s", service, "-a", username, "-g"])
        if r.returncode == _SEC_ITEM_NOT_FOUND:
            return None
        if r.returncode != 0:
            raise MacKeychainError(r.stderr.strip() or f"exit {r.returncode}")
        return _parse_security_password(r.stderr)

    @staticmethod
    def set_password(service: str, username: str, password: str) -> None:
        # Through stdin (`security -i`), never argv, where every process of
        # the user could read it; hex, so no character needs quoting.
        # No -T: the creator (`security`) is trusted by default, which is all
        # a NEW entry needs. On an EXISTING entry -T makes `security` rewrite
        # the access list, which needs the owner (measured on macOS 27: the
        # data was updated, then SecKeychainItemSetAccess failed and the
        # command exited 45).
        command = (f"add-generic-password -U -s {_check_attr(service)} "
                   f"-a {_check_attr(username)} "
                   f"-X {password.encode('utf-8').hex()}\n")
        r = _macos_security_single_flight(["-i"], stdin=command)
        if r.returncode != 0:
            raise MacKeychainError(r.stderr.strip() or f"exit {r.returncode}")

    @staticmethod
    def delete_password(service: str, username: str) -> None:
        r = _macos_security_single_flight(
            ["delete-generic-password", "-s", service, "-a", username])
        if r.returncode != 0:
            raise MacKeychainError(r.stderr.strip() or f"exit {r.returncode}")


CONSENT_NOT_MACOS = "not-macos"
CONSENT_NOT_NEEDED = "not-needed"   # no vault, or its key is not in the Keychain
CONSENT_GRANTED = "granted"
CONSENT_MISSING = "missing"         # the vault expects an entry that is not there
CONSENT_NO_GUI = "no-gui"           # no desktop session could show the dialog
CONSENT_BUSY = "busy"               # another okuro process's dialog is open
CONSENT_DENIED = "denied"


def macos_keychain_consent(keyring_dir: Optional[Path] = None) -> str:
    """Raise the one Keychain consent `security` needs — in the FOREGROUND.

    An entry written before okuro read the Keychain through `security` does
    not trust it yet, so the first read asks the owner once ("security wants
    to use your confidential information stored in "okuro""). update.sh calls
    this from the owner's terminal, before the services start, so the dialog
    has a context and the services find access already granted. Unlike the
    services' reads this waits for the answer: someone is at the keyboard.
    Reads the entry's data and discards it; nothing is printed or returned.
    """
    if not _use_mac_keychain_cli():
        return CONSENT_NOT_MACOS
    store = KeyringStorage(keyring_dir=keyring_dir)
    if not store.is_initialized or store.vault_mode != "master-password":
        return CONSENT_NOT_NEEDED
    service, user = store.os_entry
    try:
        r = _macos_security_single_flight(
            ["find-generic-password", "-s", service, "-a", user, "-g"])
    except _Unresponsive:
        return CONSENT_BUSY
    if r.returncode == 0:
        return CONSENT_GRANTED
    if r.returncode == _SEC_ITEM_NOT_FOUND:
        return CONSENT_MISSING
    if r.returncode == 36:  # errSecInteractionNotAllowed (-25308)
        return CONSENT_NO_GUI
    return CONSENT_DENIED


def _os_store():
    """What the hooks below talk to: `security` on macOS, else `keyring`."""
    if _use_mac_keychain_cli():
        return _MacKeychainCLI
    import keyring
    return keyring


def _os_keyring_call(action):
    """Run ``action(kr)`` against the OS store — never prompts, never hangs.

    Returns ``(state, value)``; ``value`` is None unless the state is open
    and the call succeeded. The lock probe and the call share ONE worker, so
    the whole round-trip is inside one time bound.
    """
    def work():
        if _os_keyring_locked_now():
            return KEYRING_LOCKED, None
        kr = _os_store()
        try:
            return KEYRING_OPEN, action(kr)
        except Exception as exc:  # noqa: BLE001
            # keyring.errors.KeyringLocked: an item-level lock the collection
            # probe could not see — the same condition, not a broken store.
            if type(exc).__name__ == "KeyringLocked":
                return KEYRING_LOCKED, None
            # Another okuro process's `security` is waiting on the owner.
            if isinstance(exc, _Unresponsive):
                return KEYRING_UNRESPONSIVE, None
            raise
    try:
        state, value = _bounded(work)
    except _Unresponsive:
        state, value = KEYRING_UNRESPONSIVE, None
    except Exception:
        state, value = KEYRING_UNAVAILABLE, None
    _record_state(state)
    return state, value


# The three hooks take the entry's user as a REQUIRED keyword (no default): a
# call that does not name its vault's entry fails before reaching the store,
# instead of silently addressing the default vault's password.

def _get_from_os_keyring(*, username: str) -> Optional[str]:
    """Retrieve a master password from the OS credential store — never
    prompts, never waits longer than ``os_keyring_timeout()``."""
    return _os_keyring_call(
        lambda kr: kr.get_password(_OS_KEYRING_SERVICE, username))[1]


def _set_in_os_keyring(password: str, *, username: str) -> bool:
    """Store a master password in the OS credential store — never prompts.

    False when the store failed or is absent. Raises ``KeyringLockedError``
    when it is locked or not answering: the caller must NOT take the
    "no OS keyring" fallback then, because that would silently re-key the
    vault to a machine-bound key and drop the password protection.
    """
    def put(kr):
        kr.set_password(_OS_KEYRING_SERVICE, username, password)
        return True
    state, ok = _os_keyring_call(put)
    if state in _BLOCKED_STATES:
        raise KeyringLockedError(state)
    return bool(ok)


def _delete_from_os_keyring(*, username: str) -> bool:
    """Remove a master password from the OS credential store — never prompts."""
    def drop(kr):
        kr.delete_password(_OS_KEYRING_SERVICE, username)
        return True
    return bool(_os_keyring_call(drop)[1])


def _read_machine_id() -> Optional[bytes]:
    """Read machine-id from OS-managed locations.

    Linux: /etc/machine-id, then /var/lib/dbus/machine-id.
    macOS: ioreg IOPlatformUUID.
    Returns the raw bytes, or None if unavailable.
    """
    system = platform.system()
    if system == "Linux":
        for candidate in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
            try:
                value = Path(candidate).read_text().strip()
                if value:
                    return value.encode()
            except (OSError, PermissionError):
                continue
        return None
    if system == "Darwin":
        try:
            out = subprocess.run(
                ["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if out.returncode == 0:
                for line in out.stdout.splitlines():
                    if "IOPlatformUUID" in line:
                        # Line looks like: "IOPlatformUUID" = "ABCD-1234..."
                        parts = line.split('"')
                        if len(parts) >= 4 and parts[-2].strip():
                            return parts[-2].strip().encode()
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            pass
        return None
    # Windows / unknown — no first-class machine-id source we trust.
    # Fallback file path will be used.
    return None


def _read_or_create_machine_fallback(keyring_dir: Path) -> bytes:
    """Read or create a 32-byte random fallback machine-id file (0600).

    Used when no OS-managed machine-id is available. The file lives inside
    the keyring dir so it shares the same per-user permission boundary.
    """
    fallback = keyring_dir / _MACHINE_FALLBACK_FILENAME
    if fallback.exists():
        return fallback.read_bytes()
    keyring_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(keyring_dir, stat.S_IRWXU)
    data = secrets_mod.token_bytes(32)
    fallback.write_bytes(data)
    os.chmod(fallback, stat.S_IRUSR | stat.S_IWUSR)
    return data


def _resolve_machine_id(keyring_dir: Path) -> bytes:
    """Resolve machine-id IKM; fall through to the random fallback file."""
    machine_id = _read_machine_id()
    if machine_id:
        return machine_id
    return _read_or_create_machine_fallback(keyring_dir)


def _derive_fernet_key_machine_bound(machine_id: bytes, salt: bytes) -> bytes:
    """Derive a 32-byte Fernet key (urlsafe-b64-encoded) via HKDF-SHA256."""
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        info=_HKDF_INFO,
    )
    return base64.urlsafe_b64encode(hkdf.derive(machine_id))


def _derive_unlock_code(fernet_key: bytes) -> str:
    """Derive the human-typeable unlock code from the vault's Fernet key.

    One-way (HKDF with its own `info`), so the code never reveals the key it
    was derived from, and grouped in fours because a human retypes it.
    """
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=_UNLOCK_CODE_BYTES,
        salt=None,
        info=_UNLOCK_CODE_INFO,
    )
    raw = base64.b32encode(hkdf.derive(fernet_key)).decode("ascii").rstrip("=")
    return "-".join(raw[i:i + 4] for i in range(0, len(raw), 4))


def _normalize_unlock_code(value: str) -> str:
    """Fold away the formatting a human adds or drops when retyping a code."""
    return "".join(value.split()).replace("-", "").upper()


class KeyringStorage:
    """Encrypted secrets vault.

    Keys are stored in a directory with:
    - keys.enc: Encrypted JSON blob of all secrets
    - salt: 32-byte random salt for PBKDF2 key derivation (master-password mode)
    - config.json: Either {} (OS-keyring mode) or
                   {"version": 1, "scheme": "hkdf-sha256-machine-id-v1",
                    "salt": "<b64>"} (machine-bound file-fallback mode).
                   Legacy {"password": "..."} configs are migrated on load.
    - .machine-fallback: 32-byte random IKM file used when no OS machine-id
                        is available (created lazily, 0600).
    - .initialized: Marker file

    Master password is resolved from OS credential store automatically.
    Falls back to OKURO_KEYRING_PASSWORD env var for headless environments.
    When neither is available, the Fernet key is derived from the host
    machine-id via HKDF (see module docstring for the threat-model
    trade-off — vault is bound to the host).
    """

    def __init__(
        self,
        master_password: Optional[str] = None,
        keyring_dir: Optional[Path] = None,
    ):
        # Use real_user_home() so the vault is reachable even when a
        # subagent is running under a scoped HOME (see Gap 4 in packaging audit).
        self._dir = keyring_dir or _default_keyring_dir()
        # Which OS credential entry holds THIS vault's master password: the
        # default vault keeps "master", any other location gets its own.
        self._os_username = os_entry_username(keyring_dir)
        # The OS keyring is NOT consulted here. Constructing a store is
        # free — it happens at import time in several services — and the
        # OS lookup is deferred to the first read that needs the password
        # (``_resolve_master_password``), which also retries it on every
        # later read until it succeeds: that retry is what lets a service
        # pick its secrets up after a locked keyring is unlocked, with no
        # restart.
        self._master_password = (
            master_password
            or os.environ.get("OKURO_KEYRING_PASSWORD")
        )
        self._fernet: Optional[Fernet] = None
        # Key material behind `_fernet`, kept so `unlock_code()` can derive a
        # proof-of-possession token without re-running the resolution chain.
        self._fernet_key: Optional[bytes] = None
        self._keys: dict[str, str] = {}
        self._keys_loaded: bool = False
        self._keys_mtime: Optional[float] = None

    @property
    def os_entry(self) -> tuple[str, str]:
        """``(service, user)`` of the OS credential entry for this vault."""
        return _OS_KEYRING_SERVICE, self._os_username

    @property
    def keys_file(self) -> Path:
        return self._dir / "keys.enc"

    @property
    def salt_file(self) -> Path:
        return self._dir / "salt"

    @property
    def config_file(self) -> Path:
        return self._dir / "config.json"

    @property
    def machine_fallback_file(self) -> Path:
        return self._dir / _MACHINE_FALLBACK_FILENAME

    @property
    def is_initialized(self) -> bool:
        return (self._dir / ".initialized").exists() and self.salt_file.exists()

    def _ensure_dir(self) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self._dir, stat.S_IRWXU)

    def _derive_key(self, password: str, salt: bytes) -> bytes:
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=salt,
            iterations=480000,
        )
        return base64.urlsafe_b64encode(kdf.derive(password.encode()))

    # ---- machine-bound (file fallback) helpers ---------------------------

    def _read_config(self) -> dict:
        if not self.config_file.exists():
            return {}
        try:
            return json.loads(self.config_file.read_text())
        except (OSError, ValueError):
            return {}

    def _write_machine_bound_config(self, salt: bytes) -> None:
        """Write the salt + scheme metadata. NEVER includes the password."""
        self._ensure_dir()
        payload = {
            "version": 1,
            "scheme": _HKDF_SCHEME,
            "salt": base64.b64encode(salt).decode("ascii"),
        }
        # Atomic-ish: write then chmod. config.json must be 0600 because
        # while it no longer leaks the key on its own, it pins the salt.
        self.config_file.write_text(json.dumps(payload))
        os.chmod(self.config_file, stat.S_IRUSR | stat.S_IWUSR)

    def _machine_bound_fernet(self, salt: bytes) -> Fernet:
        machine_id = _resolve_machine_id(self._dir)
        key = _derive_fernet_key_machine_bound(machine_id, salt)
        self._fernet_key = key
        return Fernet(key)

    def _try_machine_bound_decrypt(self, config: dict) -> Optional[Fernet]:
        """Return a Fernet built from the machine-bound key, or None if
        config has no HKDF metadata. Raises ValueError with a recovery
        hint if metadata is present but decryption of the existing
        keys.enc fails (machine-id rotated → vault unreadable).
        """
        if config.get("scheme") != _HKDF_SCHEME or "salt" not in config:
            return None
        try:
            salt = base64.b64decode(config["salt"])
        except (ValueError, TypeError) as exc:
            raise ValueError(f"Corrupt keyring config.json: {exc}")
        fernet = self._machine_bound_fernet(salt)
        # Probe-decrypt against existing keys.enc if present so machine-id
        # rotation surfaces immediately with the recovery hint.
        if self.keys_file.exists():
            try:
                fernet.decrypt(self.keys_file.read_bytes())
            except Exception as exc:
                raise ValueError(_RECOVERY_HINT) from exc
        return fernet

    def _migrate_legacy_password_config(self, config: dict) -> Optional[Fernet]:
        """Detect legacy {"password": ...} config.json and re-encrypt.

        The legacy plaintext password is used to decrypt keys.enc with the
        existing PBKDF2 salt; the vault is then re-encrypted with a fresh
        HKDF-derived machine-bound key, and config.json is rewritten WITHOUT
        the password. Returns the new Fernet, or None if not a legacy config.
        """
        if "password" not in config:
            return None
        legacy_password = config["password"]
        if not self.salt_file.exists():
            # Legacy config but no salt — nothing to migrate from. Treat as
            # uninitialized; let normal init flow create new state.
            return None
        legacy_salt = self.salt_file.read_bytes()
        legacy_fernet = Fernet(self._derive_key(legacy_password, legacy_salt))

        # Decrypt keys.enc (if any) with legacy key, re-encrypt with new key.
        existing_keys: dict[str, str] = {}
        if self.keys_file.exists():
            try:
                existing_keys = json.loads(
                    legacy_fernet.decrypt(self.keys_file.read_bytes()).decode()
                )
            except Exception as exc:
                raise ValueError(
                    f"Legacy config.json present but vault decryption failed: {exc}"
                )

        new_salt = secrets_mod.token_bytes(32)
        new_fernet = self._machine_bound_fernet(new_salt)
        # Re-encrypt vault with new key, then swap config.json.
        encrypted = new_fernet.encrypt(json.dumps(existing_keys, indent=2).encode())
        self.keys_file.write_bytes(encrypted)
        os.chmod(self.keys_file, stat.S_IRUSR | stat.S_IWUSR)
        self._write_machine_bound_config(new_salt)
        log.info(
            "Migrated keyring config.json from legacy plaintext-password to "
            "machine-bound HKDF (scheme=%s)",
            _HKDF_SCHEME,
        )
        return new_fernet

    # ---- main key-resolution path ----------------------------------------

    def _resolve_master_password(self) -> Optional[str]:
        """Explicit/env password, else the OS keyring, else TM_KEYRING_PASSWORD.

        Not cached while unresolved: a locked OS keyring yields None now and
        the password on a later call, once it is unlocked.
        """
        if not self._master_password:
            self._master_password = (
                _get_from_os_keyring(username=self._os_username)
                or os.environ.get("TM_KEYRING_PASSWORD")  # backward compat
            )
        return self._master_password

    def _get_fernet(self) -> Fernet:
        if self._fernet is not None:
            return self._fernet

        config = self._read_config()

        # 1. Legacy plaintext-password config → migrate to machine-bound HKDF.
        migrated = self._migrate_legacy_password_config(config)
        if migrated is not None:
            self._fernet = migrated
            return self._fernet

        # 2. Machine-bound HKDF config (current scheme).
        machine_bound = self._try_machine_bound_decrypt(config)
        if machine_bound is not None:
            self._fernet = machine_bound
            return self._fernet

        # 3. Master-password mode (OS keyring or env var supplied a secret).
        if not self._resolve_master_password():
            state = os_keyring_state()["state"]
            if state in _BLOCKED_STATES:
                raise KeyringLockedError(state)
            raise ValueError(
                "Master password not found. Run 'okuro keys init' to set up the keyring, "
                "or set OKURO_KEYRING_PASSWORD env var for headless environments."
            )
        if not self.salt_file.exists():
            raise ValueError("Keyring not initialized. Run 'okuro keys init' first.")
        salt = self.salt_file.read_bytes()
        self._fernet_key = self._derive_key(self._master_password, salt)
        self._fernet = Fernet(self._fernet_key)
        return self._fernet

    # ---- unlock proof ----------------------------------------------------
    #
    # Opening the vault and PROVING you may open it are two different
    # questions, and conflating them is how `POST /api/keyring/unlock` came
    # to accept any password: on a machine-bound vault `_get_fernet()`
    # succeeds for every caller on the host, so "it decrypted" said nothing
    # about who asked. Everything below answers the second question only —
    # it never decides whether the vault CAN be opened, only whether this
    # caller supplied a secret that entitles them to an open one.

    PROOF_PASSWORD = "password"
    PROOF_UNLOCK_CODE = "unlock-code"

    @property
    def vault_mode(self) -> str:
        """How this vault's key is resolved — read from disk, no decryption.

        ``machine-bound`` (HKDF from the host machine-id, headless installs),
        ``legacy`` (pre-sprint-1E plaintext password in config.json, migrates
        on first read) or ``master-password`` (PBKDF2 over a password held in
        the OS credential store or an env var).
        """
        config = self._read_config()
        if config.get("scheme") == _HKDF_SCHEME:
            return "machine-bound"
        if "password" in config:
            return "legacy"
        return "master-password"

    def unlock_code(self) -> str:
        """The code that proves the caller can READ this vault's directory.

        Derived one-way from the vault key, so producing it requires either
        the master password or `~/.okuro/keyring/` itself — which is 0600
        inside a 0700 directory. That is the whole point on a machine-bound
        vault: the user has no password to type (okuro generated one during
        onboarding and never showed it, or the host's machine-id replaced it
        outright), so filesystem access as the vault's owner is the strongest
        proof available. A process that merely reaches loopback has none.

        Raises ValueError if the vault cannot be opened at all.
        """
        self._get_fernet()
        if self._fernet_key is None:  # pragma: no cover — defensive
            raise ValueError("Vault key unavailable")
        return _derive_unlock_code(self._fernet_key)

    def _password_opens_vault(self, password: str) -> bool:
        """True if PBKDF2 over `password` decrypts the vault as it is on disk.

        Independent of `_get_fernet()` on purpose — a host-derived key must
        never stand in for a password the caller was supposed to know.
        """
        if self.vault_mode == "machine-bound":
            # keys.enc is HKDF-encrypted; no password can decrypt it, so the
            # 480k-iteration derivation would only burn time.
            return False
        if not self.salt_file.exists() or not self.keys_file.exists():
            return False
        try:
            fernet = Fernet(self._derive_key(password, self.salt_file.read_bytes()))
            fernet.decrypt(self.keys_file.read_bytes())
            return True
        except Exception:
            return False

    def verify_unlock_secret(self, secret: str) -> Optional[str]:
        """Return which proof `secret` carries, or None if it carries none.

        Two proofs are accepted, in EVERY vault mode — no mode is exempt:

        1. ``PROOF_PASSWORD`` — the master password; it must decrypt the
           vault on its own.
        2. ``PROOF_UNLOCK_CODE`` — :meth:`unlock_code`, i.e. proof the caller
           can read the vault directory.

        A machine-bound vault has no password, so (2) is its only proof; a
        master-password vault accepts both, because someone who can run
        ``okuro keys unlock-code`` as the owner can already read the vault.
        """
        if not secret:
            return None
        if self._password_opens_vault(secret):
            return self.PROOF_PASSWORD
        if self.vault_mode == "legacy":
            # A legacy vault HAS a master password — it is sitting in
            # config.json — so the password above is its proof. Deriving a
            # code here would open the vault, and opening a legacy vault
            # migrates it: a REFUSED attempt would rewrite the owner's disk
            # and retire the password they still use. The code becomes
            # available once a legitimate read has migrated the vault.
            return None
        try:
            expected = self.unlock_code()
        except Exception:
            # Vault unopenable here (machine-id rotated, OS keychain locked).
            # No code can be derived, so no code can be proven.
            return None
        if secrets_mod.compare_digest(
            _normalize_unlock_code(secret), _normalize_unlock_code(expected)
        ):
            return self.PROOF_UNLOCK_CODE
        return None

    def initialize(self, password: str) -> None:
        """Initialize the keyring with a master password.

        Stores the password in the OS credential store (GNOME Keyring,
        macOS Keychain, or Windows Credential Locker), in THIS vault's own
        entry (``os_entry``), so initializing one location never replaces
        another's password. Falls back to a machine-bound HKDF-derived key
        (NO plaintext password on disk) for headless environments where no
        OS keyring is available.
        """
        # Decide the storage mode BEFORE touching the vault on disk. A locked
        # OS keyring raises KeyringLockedError here, with nothing written —
        # it must not fall through to the machine-bound fallback below.
        in_os_keyring = _set_in_os_keyring(password, username=self._os_username)

        self._ensure_dir()
        salt = secrets_mod.token_bytes(32)
        self.salt_file.write_bytes(salt)
        os.chmod(self.salt_file, stat.S_IRUSR | stat.S_IWUSR)

        self._master_password = password
        self._fernet = None
        self._fernet_key = None
        self._keys = {}

        if in_os_keyring:
            # OS keyring path — drop any leftover config.json (legacy or HKDF).
            if self.config_file.exists():
                self.config_file.unlink()
            self._save_keys()
        else:
            # Headless fallback: derive a machine-bound HKDF key. The user-
            # supplied `password` is intentionally not persisted anywhere —
            # the host's machine-id replaces it. config.json holds only the
            # HKDF salt + scheme metadata.
            hkdf_salt = secrets_mod.token_bytes(32)
            self._write_machine_bound_config(hkdf_salt)
            self._fernet = self._machine_bound_fernet(hkdf_salt)
            # Reset master_password so subsequent _get_fernet() doesn't
            # accidentally fall back to PBKDF2 mode if config.json is wiped.
            self._master_password = None
            self._save_keys()

        marker = self._dir / ".initialized"
        marker.touch()
        os.chmod(marker, stat.S_IRUSR | stat.S_IWUSR)

    def _load_keys(self) -> None:
        if not self.keys_file.exists():
            self._keys = {}
            self._keys_loaded = True
            self._keys_mtime = None
            return
        # Cache: skip re-decrypt if file mtime unchanged since last load.
        # External writes (other processes) change mtime and invalidate cache.
        mtime = self.keys_file.stat().st_mtime
        if self._keys_loaded and self._keys_mtime == mtime:
            return
        fernet = self._get_fernet()
        encrypted = self.keys_file.read_bytes()
        try:
            self._keys = json.loads(fernet.decrypt(encrypted).decode())
            self._keys_loaded = True
            self._keys_mtime = mtime
        except Exception as e:
            raise ValueError(f"Decryption failed — wrong password? {e}")

    def _save_keys(self) -> None:
        self._ensure_dir()
        fernet = self._get_fernet()
        data = json.dumps(self._keys, indent=2).encode()
        self.keys_file.write_bytes(fernet.encrypt(data))
        os.chmod(self.keys_file, stat.S_IRUSR | stat.S_IWUSR)
        self._keys_mtime = self.keys_file.stat().st_mtime
        self._keys_loaded = True
        # The redaction seam must know the new value set before the next
        # write it guards (okuro.keyring.redact).
        from okuro.keyring import redact

        redact.invalidate()

    # -- metadata (names and update times only, never a value) ------------

    @property
    def meta_file(self) -> Path:
        return self._dir / "key_meta.json"

    def _read_meta(self) -> dict[str, str]:
        try:
            data = json.loads(self.meta_file.read_text())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write_meta(self, meta: dict[str, str]) -> None:
        self._ensure_dir()
        self.meta_file.write_text(json.dumps(meta, indent=2, sort_keys=True))
        os.chmod(self.meta_file, stat.S_IRUSR | stat.S_IWUSR)

    def _touch_meta(self, names: list[str], *, removed: bool = False) -> None:
        meta = self._read_meta()
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for name in names:
            if removed:
                meta.pop(name, None)
            else:
                meta[name] = now
        try:
            self._write_meta(meta)
        except OSError:
            log.warning("keyring: could not record key update times")

    def key_metadata(self, name: str) -> dict:
        """``{name, exists, updated_at}`` — what a model may know about a
        secret. No value, prefix, length or hash. ``updated_at`` is null for
        a key stored before update times were recorded (2026-10-14)."""
        self._load_keys()
        exists = name in self._keys  # an existence check is not a read: no access-log line
        return {
            "name": name,
            "exists": exists,
            "updated_at": self._read_meta().get(name) if exists else None,
        }

    def add_key(self, name: str, value: str) -> None:
        self._load_keys()
        self._keys[name] = value
        self._save_keys()
        self._touch_meta([name])

    # Alias — some callers use set_key (idempotent overwrite semantics).
    set_key = add_key

    def get_key(self, name: str) -> Optional[str]:
        self._load_keys()
        value = self._keys.get(name)
        if value is not None:
            from okuro.keyring import access_log

            access_log.record(self._dir, name)  # who read it — never the value
        return value

    def delete_key(self, name: str) -> bool:
        self._load_keys()
        if name in self._keys:
            del self._keys[name]
            self._save_keys()
            self._touch_meta([name], removed=True)
            return True
        return False

    def list_keys(self) -> list[str]:
        self._load_keys()
        return sorted(self._keys.keys())

    def get_all_keys(self) -> dict[str, str]:
        self._load_keys()
        from okuro.keyring import access_log

        access_log.record(self._dir, "*")  # the whole vault — never the values
        return dict(self._keys)

    def import_keys(self, keys: dict[str, str]) -> int:
        self._load_keys()
        count = 0
        imported: list[str] = []
        for name, value in keys.items():
            if value and value.strip():
                self._keys[name] = value.strip()
                imported.append(name)
                count += 1
        self._save_keys()
        self._touch_meta(imported)
        return count
