# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: okuro's ComfyUI as systemd --user INSTANCES — ONE template unit
#          okuro-comfyui@.service for every ComfyUI home (P1 runtime
#          revisions: several homes side by side) and one environment file
#          per instance (its home, GPU, port, output/input/user dirs, extra
#          flags). Each instance is its own unit, so its own cgroup: it
#          survives an okuro-gpu restart (the class "a runtime okuro launched
#          dies with okuro-gpu"). The runtime manager starts / stops / leases
#          an instance through its existing systemd-user backend
#          (gpu.runtimes[].target = okuro-comfyui@<name>).
# index:
#   UNIT_TEMPLATE / ENV_DIR / def unit_name / unit_path / unit_text / install_unit
#   def env_dir / instance_env_path / instance_env_text / write_instance
#   def read_env / instance_home
#   def legacy_env_dir / migrate_instances  (pre-P1 env files -> the one template)
#   def instances_config  (conventions.comfyui.instances)
# AGENT_HEADER_END -->
"""ComfyUI runtime instances as systemd --user template units.

One template ``okuro-comfyui@.service`` serves every ComfyUI home okuro has
(``comfy_install`` homes: ComfyUI + venv + custom nodes + model paths — the
installed one and any runtime revision beside it). Each instance
``okuro-comfyui@<name>.service`` reads its environment file
``<env_dir>/<name>.env``, which names the home it runs::

    CUDA_VISIBLE_DEVICES=1
    COMFY_LISTEN=127.0.0.1
    COMFY_PORT=13111
    COMFY_ARGS=--output-directory /x --input-directory /y --user-directory /z
    COMFY_HOME=/home/u/.okuro/comfyui-v038
    COMFY_PY=/home/u/.okuro/comfyui-v038/venv/bin/python

systemd expands no variable in ``WorkingDirectory=`` and wants a literal
executable, so ExecStart is a small ``/bin/sh`` wrapper: ``cd`` into the
home, ``exec`` its python (same PID — systemd's main process stays
ComfyUI). Globbing is off (``set -f``): ``$COMFY_ARGS`` splits on
whitespace exactly as systemd's own ``$COMFY_ARGS`` did, and a literal
``*`` (``--enable-cors-header *``) stays one.

Before P1 the template baked ONE home in (``EnvironmentFile=<home>/instances/
%i.env``, ``WorkingDirectory=<home>``). :func:`install_unit` migrates such
env files first (every line kept, COMFY_HOME + COMFY_PY added; the old file
is left where it was), then writes the template — so an existing instance
runs the same python, in the same directory, with the same argv.

Nothing here starts an instance: the runtime manager does, on demand behind
its door, under a lease. ``install_unit`` writes the template and reloads
systemd; it never enables or starts anything.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Callable, Optional

UNIT_TEMPLATE = "okuro-comfyui@.service"
#: Override of where instance environment files live (tests, other layouts).
ENV_DIR = "OKURO_COMFYUI_INSTANCES_DIR"
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
#: ``COMFY_ARGS`` is split on whitespace ($VAR, unquoted) — a path with a
#: space would break into two arguments.
_SPACE = re.compile(r"\s")
_HEADER = "# written by okuro (okuro comfy instance) — one okuro-comfyui@ instance"
#: ExecStart's wrapper. Every ``$`` is ``$$``: systemd passes a literal ``$``
#: to sh and expands nothing itself; ``:?`` stops a start whose env file
#: names no home instead of running whatever is in the current directory.
_WRAPPER = ("set -f; cd \"$${COMFY_HOME:?}\" || exit 1; "
            "exec \"$${COMFY_PY:?}\" -s main.py --listen \"$$COMFY_LISTEN\" "
            "--port \"$$COMFY_PORT\" --extra-model-paths-config "
            "\"$$COMFY_HOME/extra_model_paths.yaml\" $$COMFY_ARGS")


def unit_name(instance: str) -> str:
    _check_name(instance)
    return f"okuro-comfyui@{instance}.service"


def _check_name(instance: str) -> None:
    if not _NAME.match(str(instance or "")):
        raise ValueError(f"instance name {instance!r}: letters, digits, '_', '.', '-' only")


def unit_path() -> Path:
    return Path.home() / ".config" / "systemd" / "user" / UNIT_TEMPLATE


def env_dir() -> Path:
    """Where every instance's environment file lives (one dir for all homes):
    ``$OKURO_COMFYUI_INSTANCES_DIR`` → ``<okuro home>/comfyui-instances``."""
    env = os.environ.get(ENV_DIR, "").strip()
    if env:
        return Path(env).expanduser()
    from okuro.db.engine import okuro_home

    return okuro_home() / "comfyui-instances"


def legacy_env_dir(home: Path) -> Path:
    """Where a pre-P1 template read the instances of ``home``."""
    return Path(home) / "instances"


def instance_env_path(instance: str) -> Path:
    _check_name(instance)
    return env_dir() / f"{instance}.env"


def unit_text() -> str:
    """The ONE template unit: the home is the instance's (its env file).

    ``KillMode=mixed``: SIGTERM to ComfyUI, SIGKILL to anything it left after
    ``TimeoutStopSec``. ``Restart=no``: okuro starts it again on the next
    request through its door (the runtime manager owns the lifecycle — a
    crash loop outside a lease is what this replaces)."""
    return (
        "[Unit]\n"
        "Description=okuro ComfyUI instance %i\n"
        "After=network.target\n\n"
        "[Service]\n"
        "Type=simple\n"
        f"EnvironmentFile={env_dir()}/%i.env\n"
        "Environment=PYTHONUNBUFFERED=1\n"
        f"ExecStart=/bin/sh -c '{_WRAPPER}'\n"
        "KillMode=mixed\n"
        "TimeoutStopSec=60\n"
        "Restart=no\n")


def _run(argv: list[str]) -> tuple[int, str]:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        return 126, str(exc)
    return p.returncode, (p.stdout + p.stderr).strip()


def template_current(path: Optional[Path] = None) -> bool:
    """True when the installed template is THIS template (the one that reads its
    home from the instance env file). Switching it is the owner's step
    (``okuro comfy unit --install``) — never a side effect of a build."""
    path = path or unit_path()
    try:
        return path.read_text() == unit_text()
    except OSError:
        return False


def install_unit(*homes: Path, run: Callable = _run, path: Optional[Path] = None) -> dict:
    """Migrate the pre-P1 instance env files of ``homes`` (:func:`migrate_instances`),
    then write the template and reload systemd — in that order, so no
    instance ever meets the new template without its env file. Never enables
    or starts an instance. Idempotent (unchanged file → nothing written, no
    reload)."""
    migrated = [row for home in homes for row in migrate_instances(home)]
    path = path or unit_path()
    text = unit_text()
    if path.exists() and path.read_text() == text:
        return {"written": False, "path": str(path), "reason": "unchanged", "migrated": migrated}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    rc, _ = run(["systemctl", "--user", "daemon-reload"])
    return {"written": True, "path": str(path), "daemon_reload_rc": rc, "migrated": migrated}


def _home_lines(home: Path) -> list[str]:
    home = Path(home)
    if _SPACE.search(str(home)):
        raise ValueError(f"no whitespace allowed in a ComfyUI home path: {str(home)!r}")
    return [f"COMFY_HOME={home}", f"COMFY_PY={home / 'venv' / 'bin' / 'python'}"]


def instance_env_text(*, home: Path, gpu: Optional[int], port: int, listen: str = "127.0.0.1",
                      output_dir: str = "", input_dir: str = "", user_dir: str = "",
                      args: tuple = ()) -> str:
    """One instance's environment file. ``gpu`` None = no CUDA pin (all GPUs
    visible — avoid). Dirs left empty use the home's own."""
    flags: list[str] = []
    for flag, val in (("--output-directory", output_dir), ("--input-directory", input_dir),
                      ("--user-directory", user_dir)):
        if val:
            flags += [flag, str(val)]
    flags += [str(a) for a in args]
    bad = [f for f in flags if _SPACE.search(f)]
    if bad:
        raise ValueError(f"no whitespace allowed in instance flags/paths: {bad}")
    lines = [_HEADER]
    if gpu is not None:
        lines.append(f"CUDA_VISIBLE_DEVICES={int(gpu)}")
    lines += [f"COMFY_LISTEN={listen}", f"COMFY_PORT={int(port)}",
              f"COMFY_ARGS={' '.join(flags)}", *_home_lines(home)]
    return "\n".join(lines) + "\n"


def write_instance(home: Path, instance: str, **kw) -> dict:
    """Write ``<env_dir>/<instance>.env`` for an instance of ``home``. Idempotent."""
    path = instance_env_path(instance)
    text = instance_env_text(home=home, **kw)
    if path.exists() and path.read_text() == text:
        return {"written": False, "path": str(path), "unit": unit_name(instance)}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return {"written": True, "path": str(path), "unit": unit_name(instance)}


def read_env(path: Path) -> dict:
    """An environment file as systemd reads okuro's (``KEY=VALUE`` lines,
    ``#`` comments). {} when it cannot be read."""
    out: dict = {}
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return out
    for line in lines:
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k, v = s.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def instance_dirs(port) -> Optional[tuple[Path, Path]]:
    """``(output, input)`` folders of the instance listening on ``port`` — its
    env file's ``--output-directory`` / ``--input-directory``, else its home's
    own ``output`` / ``input`` — or None (no instance on that port). Where a
    run's files really are: okuro runs several instances, and each writes to
    its own folders (live 2026-11-02: an isolated run's outputs were deleted
    only under okuro's own install's folder, so 589 stayed in the instances')."""
    want = {str(port)} | _upstream_ports(port)
    d = env_dir()
    for path in sorted(d.glob("*.env")) if d.is_dir() else []:
        env = read_env(path)
        if str(env.get("COMFY_PORT") or "") not in want:
            continue
        args = (env.get("COMFY_ARGS") or "").split()
        flag = {a: args[i + 1] for i, a in enumerate(args[:-1]) if a.startswith("--")}
        home = Path(env["COMFY_HOME"]) if env.get("COMFY_HOME") else None
        out = flag.get("--output-directory") or (home / "output" if home else None)
        if out is None:
            continue
        inp = flag.get("--input-directory") or (home / "input" if home else Path(out).parent / "input")
        return Path(out), Path(inp)
    return None


def _upstream_ports(port) -> set:
    """The instance port(s) behind a runtime door on ``port``: okuro reaches an
    instance through its runtime's door (gpu.runtimes ``door`` -> ``upstream``,
    revisions included), so a run names the door, not the instance (live
    2026-11-02: the first isolated run after the fix was served through door
    13003 of instance port 13103, and its 4 clips stayed)."""
    import urllib.parse

    try:
        from okuro.inference.comfy_snapshot import all_runtime_specs

        return {str(urllib.parse.urlparse(s.upstream).port) for s in all_runtime_specs()
                if s.upstream and str((s.door or {}).get("port") or "") == str(port)}
    except Exception:  # noqa: BLE001 — no runtime list: the port names the instance
        return set()


def instance_home(instance: str) -> Optional[Path]:
    """The ComfyUI home the instance runs (its env file's ``COMFY_HOME``),
    or None (no env file, or one from before P1)."""
    home = read_env(instance_env_path(instance)).get("COMFY_HOME")
    return Path(home) if home else None


def migrate_instances(home: Path) -> list[dict]:
    """Each pre-P1 env file of ``home`` (``<home>/instances/<i>.env``) as an
    env file of the one template: its text unchanged, plus ``COMFY_HOME`` and
    ``COMFY_PY`` of ``home``. A file already there with that text is left
    (idempotent); one with other text is left too and said (``note``) —
    whatever was written there since is the instance's truth now. The old
    file is never touched."""
    out: list[dict] = []
    legacy = legacy_env_dir(home)
    try:
        files = sorted(legacy.glob("*.env"))
    except OSError:
        return out
    for old in files:
        name = old.stem
        if not _NAME.match(name):
            continue
        text = old.read_text()
        if read_env(old).get("COMFY_HOME"):
            new = text if text.endswith("\n") else text + "\n"
        else:
            new = (text if text.endswith("\n") or not text else text + "\n") + \
                "\n".join(_home_lines(home)) + "\n"
        dst = instance_env_path(name)
        row = {"instance": name, "path": str(dst), "written": False}
        if dst.exists():
            if dst.read_text() != new:
                row["note"] = (f"{dst} differs from {old} + this home — kept as it is "
                               "(the instance's current truth)")
            out.append(row)
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(new)
        row["written"] = True
        out.append(row)
    return out


def instances_config(conv: Optional[dict] = None) -> dict:
    """``conventions.comfyui.instances``: ``{name: {gpu, port, listen?,
    output_dir?, input_dir?, user_dir?, args?}}`` (the source for
    ``okuro comfy instance --from-config``)."""
    from okuro.inference.gpu_governor import _conv

    raw = _conv("comfyui.instances", None, conv) or {}
    if not isinstance(raw, dict):
        return {}
    out = {}
    for name, spec in raw.items():
        if not isinstance(spec, dict) or not spec.get("port"):
            continue
        out[str(name)] = {
            "gpu": None if spec.get("gpu") is None else int(spec["gpu"]),
            "port": int(spec["port"]), "listen": str(spec.get("listen") or "127.0.0.1"),
            "output_dir": os.path.expanduser(str(spec.get("output_dir") or "")),
            "input_dir": os.path.expanduser(str(spec.get("input_dir") or "")),
            "user_dir": os.path.expanduser(str(spec.get("user_dir") or "")),
            "args": tuple(str(a) for a in spec.get("args") or ()),
        }
    return out


__all__ = ["ENV_DIR", "UNIT_TEMPLATE", "env_dir", "install_unit", "instance_env_path",
           "instance_env_text", "instance_home", "instances_config", "legacy_env_dir",
           "migrate_instances", "read_env", "unit_name", "unit_path", "unit_text",
           "write_instance"]
