# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Exec shim that makes okuro's own code read-only for one process tree, then execs the agent CLI.
# index:
#   constants
#   def _libc
#   def _write
#   def _mount_flags
#   def make_read_only
#   def main
# AGENT_HEADER_END -->
"""Run a command with okuro's product tree mounted read-only.

    python -I -S ro_exec.py [--required] --ro PATH [--ro PATH ...] -- CMD [ARG ...]

Spawned by :mod:`okuro.orchestrator.product_guard` in front of every task
process (orchestrator subagent, task job). It is a SCRIPT, not an import:
stdlib only, run with ``-I -S`` so nothing from the protected tree's
site-packages loads while the namespace is being built.

HOW. ``unshare(CLONE_NEWUSER | CLONE_NEWNS)`` as the calling user (no root,
no setuid helper), map the user's own uid/gid 1:1, make ``/`` private so
nothing propagates back to the host, bind each PATH onto itself and remount
the bind read-only. Then ``execvp`` — the same pid, so the caller's
process-group kill and pid tracking are unchanged.

WHY IT HOLDS. After ``execve`` with a non-zero uid the process keeps no
capability in its namespace, so it cannot remount or unmount. A NEW user
namespace created inside gets the mounts LOCKED (the kernel copies mounts
from a more privileged namespace as one unit), so ``unshare -r`` followed by
``umount`` fails too. Writes to PATH fail with EROFS, ``git commit`` in a
protected repo fails on ``.git/index.lock``.

WHAT IT DOES NOT COVER. A process that hands work to something outside its
namespace — the systemd user manager (``systemd-run --user``), the docker
socket, ssh to localhost — runs that work unconfined. The git hooks and the
deploy guard are the second line for exactly that case.

Failure: without ``--required`` the command runs unconfined and one line on
stderr says so; with ``--required`` it exits 126.
"""

import ctypes
import ctypes.util
import os
import sys

CLONE_NEWNS = 0x00020000
CLONE_NEWUSER = 0x10000000

MS_RDONLY = 0x1
MS_NOSUID = 0x2
MS_NODEV = 0x4
MS_NOEXEC = 0x8
MS_REMOUNT = 0x20
MS_NOATIME = 0x400
MS_NODIRATIME = 0x800
MS_BIND = 0x1000
MS_REC = 0x4000
MS_PRIVATE = 0x40000
MS_RELATIME = 0x200000

#: statvfs f_flag bit -> mount flag. A remount inside a user namespace must
#: repeat every flag the kernel LOCKED on the original mount (nosuid, nodev,
#: noexec, the atime mode), or it fails with EPERM.
_ST_TO_MS = (
    (0x2, MS_NOSUID),        # ST_NOSUID
    (0x4, MS_NODEV),         # ST_NODEV
    (0x8, MS_NOEXEC),        # ST_NOEXEC
    (0x400, MS_NOATIME),     # ST_NOATIME
    (0x800, MS_NODIRATIME),  # ST_NODIRATIME
    (0x1000, MS_RELATIME),   # ST_RELATIME
)

PREFIX = "okuro product guard"


def _libc():
    lib = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
    lib.mount.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
                          ctypes.c_ulong, ctypes.c_void_p)
    lib.unshare.argtypes = (ctypes.c_int,)
    return lib


def _check(rc, what):
    if rc != 0:
        err = ctypes.get_errno()
        raise OSError(err, f"{what}: {os.strerror(err)}")


def _write(path, text):
    with open(path, "w") as fh:
        fh.write(text)


def _mount_flags(path):
    have = os.statvfs(path).f_flag
    flags = 0
    for st, ms in _ST_TO_MS:
        if have & st:
            flags |= ms
    return flags


def make_read_only(paths):
    """Enter a private user+mount namespace with every path in ``paths``
    read-only. Raises OSError when the kernel refuses any step — and off
    Linux, where there are no user namespaces (nor ``os.getuid`` on Windows)."""
    if not sys.platform.startswith("linux"):
        raise OSError(0, f"not available on {sys.platform}")
    libc = _libc()
    uid, gid = os.getuid(), os.getgid()
    _check(libc.unshare(CLONE_NEWUSER | CLONE_NEWNS), "unshare")
    _write("/proc/self/setgroups", "deny")
    _write("/proc/self/uid_map", f"{uid} {uid} 1")
    _write("/proc/self/gid_map", f"{gid} {gid} 1")
    _check(libc.mount(None, b"/", None, MS_REC | MS_PRIVATE, None), "make / private")
    for p in paths:
        b = os.fsencode(p)
        _check(libc.mount(b, b, None, MS_BIND | MS_REC, None), f"bind {p}")
        _check(libc.mount(None, b, None,
                          MS_BIND | MS_REMOUNT | MS_RDONLY | _mount_flags(p), None),
               f"remount {p} read-only")
    # A cwd inside a protected path still points at the writable mount
    # underneath the bind; walking the path again lands on the read-only one.
    try:
        os.chdir(os.getcwd())
    except OSError:
        pass


def main(argv):
    required = False
    paths = []
    i = 0
    while i < len(argv) and argv[i] != "--":
        if argv[i] == "--required":
            required = True
        elif argv[i] == "--ro" and i + 1 < len(argv):
            i += 1
            paths.append(argv[i])
        else:
            print(f"{PREFIX}: unknown argument {argv[i]!r}", file=sys.stderr)
            return 2
        i += 1
    cmd = argv[i + 1:]
    if not cmd:
        print(f"{PREFIX}: no command after --", file=sys.stderr)
        return 2
    paths = [p for p in paths if os.path.exists(p)]
    if paths:
        try:
            make_read_only(paths)
        except OSError as exc:
            if required:
                print(f"{PREFIX}: cannot make okuro's code read-only ({exc}) — refusing to start",
                      file=sys.stderr)
                return 126
            print(f"{PREFIX}: cannot make okuro's code read-only ({exc}) — "
                  "running without it; the git and deploy guards still apply",
                  file=sys.stderr)
    try:
        os.execvp(cmd[0], cmd)
    except OSError as exc:
        print(f"{PREFIX}: cannot run {cmd[0]!r}: {exc}", file=sys.stderr)
        return 127


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
