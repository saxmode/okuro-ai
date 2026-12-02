# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: More than one llama.cpp build per machine — each GPU is served by a
#          build that carries kernels for it. The default ``llama-server`` on
#          PATH stays first (preferred wherever it runs); extra builds from
#          config (e.g. a CUDA 12.8 build with sm_120 kernels for a Blackwell
#          card) serve the GPUs the default cannot. Also: extract such a build
#          from a llama.cpp server image.
# index:
#   class Build / def builds / def archs_of / def union_archs / def choose
#   def extract_from_image   (docker create + cp /app + CUDA runtime libs)
#   def engines_dir / install_from_image / verify / installed_builds
#       (permanent home ~/.local/share/okuro/engines/<name>, manifest with
#        sha256 per file, idempotent)
# AGENT_HEADER_END -->
"""llama.cpp builds and which GPU each one can serve.

Config (``conventions.inference.llama_server_builds``) — either the word
``installed`` (every VERIFIED build under :func:`engines_dir`, installed by
``okuro gpu engine-install``) or an explicit list::

    inference:
      llama_server_builds: installed
      # or
      llama_server_builds:
        - path: /opt/llama-b9544/app/llama-server
          lib_dirs: [/opt/llama-b9544/app, /opt/llama-b9544/cuda]

Unset (the default) = only ``llama-server`` on PATH: an installed build is
never used until the config says so.

``OKURO_LLAMA_SERVER_BUILDS`` (``path[:lib_dir,...]`` entries separated by
``;``) adds builds for a one-shot run. A build's kernel list is read with
``cuobjdump --list-elf`` on its ``libggml-cuda`` (cached per file mtime), so a
build is only ever chosen for a GPU whose compute capability it carries.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

DEFAULT_BINARY = "llama-server"
#: CUDA runtime libraries a llama.cpp CUDA build links against.
CUDA_RUNTIME_LIBS = ("libcudart.so.12", "libcublas.so.12", "libcublasLt.so.12", "libnccl.so.2")


@dataclass(frozen=True)
class Build:
    path: str                     # binary (absolute) or the bare default name
    lib_dirs: tuple = field(default_factory=tuple)
    default: bool = False

    @property
    def env(self) -> dict[str, str]:
        if not self.lib_dirs:
            return {}
        return {"LD_LIBRARY_PATH": os.pathsep.join(self.lib_dirs)}

    @property
    def argv0(self) -> str:
        return DEFAULT_BINARY if self.default else self.path


def _configured(conv: Optional[dict] = None) -> list[Build]:
    from okuro.inference.gpu_governor import _conv

    out = []
    raw = _conv("inference.llama_server_builds", [], conv) or []
    if raw == "installed":
        out += installed_builds()
        raw = []
    for b in raw if isinstance(raw, list) else []:
        if isinstance(b, dict) and b.get("path"):
            out.append(Build(path=str(Path(str(b["path"])).expanduser()),
                             lib_dirs=tuple(str(Path(str(d)).expanduser())
                                            for d in (b.get("lib_dirs") or []))))
    for entry in (os.environ.get("OKURO_LLAMA_SERVER_BUILDS", "") or "").split(";"):
        entry = entry.strip()
        if not entry:
            continue
        path, *libs = entry.split(":")
        out.append(Build(path=path, lib_dirs=tuple(x for x in libs if x)))
    return out


def builds(conv: Optional[dict] = None, *,
           which: Optional[Callable[[str], Optional[str]]] = None) -> list[Build]:
    """The default build (``llama-server`` on PATH, if any) then configured ones."""
    which = which or shutil.which
    out = []
    if which(DEFAULT_BINARY):
        out.append(Build(path=which(DEFAULT_BINARY), default=True))
    out += [b for b in _configured(conv) if Path(b.path).exists()]
    return out


def archs_of(build: Build) -> Optional[frozenset[str]]:
    """SASS archs of a build's CUDA library (None = unreadable → any GPU)."""
    from okuro.inference import placement as P

    lib = P._cuda_lib_for(build.path)
    if lib is None:
        for d in build.lib_dirs:
            cand = sorted(Path(d).glob("libggml-cuda.so*"))
            if cand:
                lib = cand[0]
                break
    if lib is None:
        return None
    return P.lib_cuda_archs(lib)


def union_archs(blds: Iterable[Build]) -> Optional[frozenset[str]]:
    """Archs any build can serve; None when some build's archs are unknown."""
    seen: set[str] = set()
    for b in blds:
        a = archs_of(b)
        if a is None:
            return None
        seen |= set(a)
    return frozenset(seen) if seen else None


def choose(gpus: Iterable[int], *, blds: Optional[list[Build]] = None,
           caps: Optional[dict] = None) -> Optional[Build]:
    """The first build whose kernels run on EVERY GPU of a placement."""
    from okuro.inference import placement as P

    blds = builds() if blds is None else blds
    if not blds:
        return None
    caps = P.gpu_compute_caps() if caps is None else caps
    for b in blds:
        archs = archs_of(b)
        if all(P.arch_supports(archs, caps.get(int(g))) for g in gpus):
            return b
    return None


def extract_from_image(image: str, dest: Path, *, run: Optional[Callable] = None) -> Build:
    """Copy a llama.cpp server image's ``/app`` and its CUDA runtime libraries
    to ``dest`` (``dest/app``, ``dest/cuda``) so the build runs on the host
    as a plain process — okuro's engine model (pid, lease, stop hook) — rather
    than as a container. Needs docker; touches no running container."""
    run = run or (lambda argv: subprocess.run(argv, capture_output=True, text=True, check=True).stdout)
    dest = Path(dest)
    (dest / "cuda").mkdir(parents=True, exist_ok=True)
    cid = run(["docker", "create", image]).strip()
    try:
        run(["docker", "cp", f"{cid}:/app", str(dest)])
        for lib in CUDA_RUNTIME_LIBS:
            found = run(["docker", "run", "--rm", "--entrypoint", "sh", image, "-c",
                         f"find / -name '{lib}' -not -path '/proc/*' 2>/dev/null | head -1"]).strip()
            if not found:
                raise RuntimeError(f"{image}: {lib} not found in the image")
            run(["docker", "cp", "-L", f"{cid}:{found}", str(dest / "cuda" / lib)])
    finally:
        run(["docker", "rm", cid])
    return Build(path=str(dest / "app" / DEFAULT_BINARY),
                 lib_dirs=(str(dest / "app"), str(dest / "cuda")))


# ---- permanent home ----------------------------------------------------------

MANIFEST = "okuro-build.json"


def engines_dir() -> Path:
    """``$OKURO_ENGINES_DIR``, else ``$XDG_DATA_HOME/okuro/engines``, else
    ``~/.local/share/okuro/engines`` — user data, not okuro's config home."""
    env = os.environ.get("OKURO_ENGINES_DIR")
    if env:
        return Path(env).expanduser()
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base).expanduser() / "okuro" / "engines"


def _sha256(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file() and not p.is_symlink()
                  and p.name != MANIFEST)


def verify(dest: Path, *, deep: bool = True) -> dict:
    """``{"ok", "missing", "changed"}`` — every file of the manifest present
    with its recorded size and (``deep``) sha256. The shallow form is what
    engine placement uses on every call; the deep one runs at install and on
    ``okuro gpu engine-install --verify``."""
    import json

    dest = Path(dest)
    try:
        man = json.loads((dest / MANIFEST).read_text())
    except (OSError, ValueError):
        return {"ok": False, "missing": [MANIFEST], "changed": []}
    missing, changed = [], []
    for rel, rec in (man.get("files") or {}).items():
        p = dest / rel
        if not p.exists():
            missing.append(rel)
        elif p.stat().st_size != rec.get("size") or (deep and _sha256(p) != rec.get("sha256")):
            changed.append(rel)
    return {"ok": not missing and not changed and bool(man.get("files")),
            "missing": missing, "changed": changed, "manifest": man}


def install_from_image(image: str, *, name: Optional[str] = None, root: Optional[Path] = None,
                       run: Optional[Callable] = None, force: bool = False) -> dict:
    """Install a llama.cpp build from ``image`` under :func:`engines_dir`.

    Idempotent: when ``<root>/<name>`` already verifies against its manifest
    AND was made from the same image id, nothing is done. Otherwise the build
    is extracted to a temporary sibling, checksummed (sha256 per file into
    ``okuro-build.json``) and moved into place atomically."""
    import json
    import shutil as _sh
    import tempfile
    from datetime import datetime, timezone

    run = run or (lambda argv: subprocess.run(argv, capture_output=True, text=True, check=True).stdout)
    root = Path(root) if root is not None else engines_dir()
    image_id = run(["docker", "image", "inspect", "--format", "{{.Id}}", image]).strip()
    name = name or f"llama-cpp-{image_id.split(':')[-1][:12]}"
    dest = root / name
    if not force and dest.exists():
        v = verify(dest, deep=True)
        if v["ok"] and v["manifest"].get("image_id") == image_id:
            return {"installed": False, "reason": "already installed and verified", "dest": str(dest),
                    "build": _build_at(dest)}
    root.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{name}-", dir=root))
    try:
        b = extract_from_image(image, tmp, run=run)
        files = {str(p.relative_to(tmp)): {"sha256": _sha256(p), "size": p.stat().st_size}
                 for p in _files(tmp)}
        (tmp / MANIFEST).write_text(json.dumps({
            "image": image, "image_id": image_id,
            "installed_at": datetime.now(timezone.utc).isoformat(),
            "binary": str(Path(b.path).relative_to(tmp)),
            "lib_dirs": [str(Path(d).relative_to(tmp)) for d in b.lib_dirs],
            "files": files}, indent=1))
        if dest.exists():
            _sh.rmtree(dest)
        tmp.rename(dest)
    except BaseException:
        _sh.rmtree(tmp, ignore_errors=True)
        raise
    return {"installed": True, "dest": str(dest), "files": len(files), "build": _build_at(dest)}


def _build_at(dest: Path) -> Optional[Build]:
    import json

    try:
        man = json.loads((Path(dest) / MANIFEST).read_text())
    except (OSError, ValueError):
        return None
    return Build(path=str(Path(dest) / man["binary"]),
                 lib_dirs=tuple(str(Path(dest) / d) for d in man.get("lib_dirs") or []))


def installed_builds(root: Optional[Path] = None) -> list[Build]:
    """Every build under the engines dir whose files verify (a tampered or
    half-copied build is skipped, never run)."""
    root = Path(root) if root is not None else engines_dir()
    out = []
    for d in sorted(root.glob("*")) if root.exists() else []:
        if d.is_dir() and not d.name.startswith(".") and (d / MANIFEST).exists():
            if verify(d, deep=False)["ok"]:
                b = _build_at(d)
                if b is not None:
                    out.append(b)
    return out


#: (resolved binary, mtime_ns) -> the --load-mode values its help lists
_LOAD_MODES: dict = {}


def load_modes(argv0: str, env: Optional[dict] = None, *,
               run: Optional[Callable] = None) -> frozenset[str]:
    """The ``--load-mode`` values a llama-server build knows — ``{"mmap",
    "dio", ...}`` — read from its own ``--help`` once per binary (cached by
    path and mtime); empty for a build without ``--load-mode`` (b9544 knows
    only ``--mmap``/``--no-mmap``) or one that cannot be asked. The help text
    lives in the build's shared libraries, not in its 17 KB launcher, so
    only the binary itself can say."""
    path = shutil.which(argv0) or argv0
    try:
        real = os.path.realpath(path)
        key = (real, os.stat(real).st_mtime_ns)
    except OSError:
        return frozenset()
    if key in _LOAD_MODES:
        return _LOAD_MODES[key]
    run = run or subprocess.run
    try:
        got = run([path, "--help"], capture_output=True, text=True, timeout=15,
                  env={**os.environ, **(env or {})})
        text = (got.stdout or "") + (got.stderr or "")
    except (OSError, subprocess.SubprocessError):
        text = ""
    modes: set = set()
    lines = text.splitlines()
    at = next((i for i, ln in enumerate(lines) if "--load-mode" in ln), None)
    for ln in (lines[at + 1:] if at is not None else []):
        s = ln.strip()
        if s.startswith("-") and not s.startswith("- "):
            break                               # the next option: its block ends
        if s.startswith("- ") and ":" in s:
            modes.add(s[2:].split(":", 1)[0].strip())
    out = frozenset(modes)
    _LOAD_MODES[key] = out
    return out


__all__ = ["Build", "CUDA_RUNTIME_LIBS", "DEFAULT_BINARY", "MANIFEST", "archs_of", "builds",
           "choose", "engines_dir", "extract_from_image", "install_from_image", "installed_builds",
           "load_modes", "union_archs", "verify"]
