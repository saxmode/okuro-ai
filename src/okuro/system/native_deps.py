# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: One import-and-load check per native dependency, on THIS host —
#          the doctor's answer to "does each compiled library okuro needs
#          actually load here", asked before the first user call instead of at it.
# index:
#   class NativeDep | class Probe
#   probes (_sqlite_vec, _tree_sitter, _ctranslate2, _onnxruntime, _soundfile)
#   def dlopened_sonames   (the CUDA libraries a bundled .so loads lazily)
#   def load_from_wheels | def ctranslate2_cuda_libs | def prepare_gpu_whisper
#                          (load them from NVIDIA's pip wheels by full path)
#   NATIVE_DEPS
#   def probe_all
# AGENT_HEADER_END -->
"""Dependencies drift from the host (class B14: todos 0880a4d1, 0c710a29).

A native dependency is checked by pip against Python and the platform tag,
never against what it loads at RUN time. Two measured cases:

* ctranslate2 4.8.1 (GPU Whisper) dlopens ``libcublas.so.12`` at its first
  encode; this host has only cuBLAS 13, so every GPU Whisper path took a lease,
  loaded the model and then raised (todo 0880a4d1, measured 2026-11-17).
* tree-sitter-languages 1.10.2 has no cp313 wheel: a 3.13 host installed no
  parser and cAST + the code graph went off in silence (todo 0c710a29).

Each probe here imports the package and makes its native part load — a parse,
an extension load, a ``dlopen`` of the soname the bundled library names — and
does NO GPU work (no device is opened, no lease is needed). The doctor turns
the results into one row; a failure names the feature okuro loses and the fix.
"""

from __future__ import annotations

import ctypes
import importlib.metadata as md
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

#: Libraries a CUDA build loads on first use rather than at import — Linux
#: sonames and Windows DLL names.
_LAZY_SONAME = re.compile(
    rb"lib(?:cublas|cublasLt|cudnn)\.so\.\d+"
    rb"|(?:cublas|cublasLt|cudnn)64_\d+\.dll"
)


@dataclass(frozen=True)
class Probe:
    status: str            # "ok" | "warn" | "fail" | "absent"
    detail: str


@dataclass(frozen=True)
class NativeDep:
    dist: str              # the pip distribution
    feature: str           # what okuro loses when it does not load
    required: bool         # a core dependency (absent = broken install), not an extra
    probe: Callable[[], Probe]
    fix: str


def _installed(dist: str) -> bool:
    try:
        md.version(dist)
        return True
    except md.PackageNotFoundError:
        return False


def _sqlite_vec() -> Probe:
    import sqlite3

    import sqlite_vec

    conn = sqlite3.connect(":memory:")
    try:
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        version = conn.execute("select vec_version()").fetchone()[0]
    finally:
        conn.close()
    return Probe("ok", f"vec {version}")


def _tree_sitter() -> Probe:
    # The same import order as cortex.cast._get_parser and the codegraph ingestor.
    try:
        from tree_sitter_languages import get_parser
        stack = "tree-sitter-languages"
    except ImportError:
        try:
            from tree_sitter_language_pack import get_parser
            stack = "tree-sitter-language-pack"
        except ImportError:
            return Probe("absent", "no tree-sitter parser stack is installed")
    import warnings

    with warnings.catch_warnings():
        # tree-sitter 0.21 warns on the Language(path, name) form the bundle
        # uses; the ingestor silences it the same way.
        warnings.simplefilter("ignore", FutureWarning)
        root = get_parser("python").parse(b"x = 1\n").root_node
    if root.type != "module":
        return Probe("fail", f"{stack}: parsed 'x = 1' as {root.type!r}")
    return Probe("ok", stack)


def dlopened_sonames(lib: Path) -> list[str]:
    """The cuBLAS / cuDNN sonames ``lib`` names in its own bytes (it loads them
    with dlopen at first use, so they are not in its DT_NEEDED)."""
    import mmap

    with open(lib, "rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as m:
        return sorted({s.decode() for s in _LAZY_SONAME.findall(m)})


def _nvidia_driver_present() -> bool:
    if sys.platform == "win32":
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        return os.path.exists(os.path.join(system_root, "System32", "nvcuda.dll"))
    return os.path.exists("/proc/driver/nvidia/version")


def _ctranslate2_libs() -> list[Path]:
    import ctranslate2

    pkg = Path(ctranslate2.__file__).parent
    return sorted((pkg.parent / "ctranslate2.libs").glob("libctranslate2*.so*")) + \
        sorted(pkg.glob("libctranslate2*.so*")) + sorted(pkg.glob("ctranslate2*.dll"))


# ── CUDA libraries from NVIDIA's pip wheels (F3, 3.3.0) ──────────────────────
#
# ctranslate2's CUDA wheels (Linux x86_64, Windows amd64) bundle no cuBLAS and
# load it BY NAME at the first encode: libcublas.so.12 / cublas64_12.dll (no
# cuDNN — neither build names it). Measured 2026-11-30 on 4.9.1, the newest
# on PyPI: there is no CUDA-13 build, and a host whose CUDA is 13 (or that has
# no toolkit at all — the usual case) has no libcublas.so.12 on the loader
# path, so GPU Whisper died at its first encode on every such NVIDIA host.
# The `voice-cuda` extra installs nvidia-cublas-cu12 into okuro's
# environment. The loader path cannot be changed for a
# running process (LD_LIBRARY_PATH is read once, at exec), so okuro loads
# each library from the wheel BY FULL PATH first; the later load by name
# then finds it already in the process. This is the faster-whisper README's
# pip route without the LD_LIBRARY_PATH export a service unit would need.

def _wheel_lib_dirs() -> list[Path]:
    """The library dirs of every NVIDIA pip wheel in this environment:
    ``nvidia/<pkg>/lib`` (Linux; ``nvidia/cu13/lib`` for the CUDA-13 stack)
    or ``nvidia/<pkg>/bin`` (Windows)."""
    try:
        import nvidia  # namespace package of nvidia-cublas-cu12 & co.
    except ImportError:
        return []
    sub = "bin" if sys.platform == "win32" else "lib"
    return [d for root in getattr(nvidia, "__path__", []) for d in sorted(Path(root).glob(f"*/{sub}"))]


def _load_by_path(path: Path) -> None:
    if sys.platform == "win32":
        # The DLL's own folder resolves its imports (cublas → cublasLt).
        os.add_dll_directory(str(path.parent))
        ctypes.WinDLL(str(path))
    else:
        ctypes.CDLL(str(path), mode=ctypes.RTLD_GLOBAL)


def load_from_wheels(name: str) -> Optional[Path]:
    """Load the CUDA library ``name`` from an NVIDIA pip wheel by full path.
    Returns the file loaded, or None when no wheel here carries it.

    cuBLAS needs cuBLASLt of the same version, so a cublas library's Lt sibling
    from the same folder loads first."""
    for d in _wheel_lib_dirs():
        path = d / name
        if not path.is_file():
            continue
        lt = d / name.replace("cublas", "cublasLt", 1)
        if "cublasLt" not in name and lt.is_file():
            _load_by_path(lt)
        _load_by_path(path)
        return path
    return None


def ctranslate2_cuda_libs() -> tuple[list[str], list[str]]:
    """``(needed, missing)``: the CUDA libraries ctranslate2 will load by name,
    and those that still cannot load after the NVIDIA wheels were tried. Loads
    what it finds, so a caller about to run Whisper on a GPU calls this first."""
    needs = sorted({s for lib in _ctranslate2_libs() for s in dlopened_sonames(lib)})
    missing = []
    for soname in needs:
        try:
            ctypes.CDLL(soname)
            continue
        except OSError as exc:
            reason = str(exc).split(":")[-1].strip()
        try:
            if load_from_wheels(soname) is not None:
                continue
        except OSError as exc:
            reason = f"in a pip wheel but does not load: {exc}"
        missing.append(f"{soname} ({reason})")
    return needs, missing


def prepare_gpu_whisper() -> None:
    """Make ctranslate2's CUDA libraries loadable in this process — call before
    a Whisper model goes onto a GPU. Never raises: a gap shows up as the
    encode's own error and as ✗ in ``okuro doctor``."""
    try:
        ctranslate2_cuda_libs()
    except Exception:  # noqa: BLE001
        pass


def _ctranslate2() -> Probe:
    import ctranslate2

    needs, missing = ctranslate2_cuda_libs()
    if not needs:
        return Probe("ok", f"{ctranslate2.__version__} (no CUDA build)")
    if not missing:
        return Probe("ok", f"{ctranslate2.__version__}, loads {', '.join(needs)}")
    if not _nvidia_driver_present():
        return Probe("ok", f"{ctranslate2.__version__}, CPU only (no NVIDIA driver)")
    return Probe("fail", f"{ctranslate2.__version__} cannot load {', '.join(missing)}")


def _onnxruntime() -> Probe:
    import onnxruntime

    return Probe("ok", f"{onnxruntime.__version__}: {', '.join(onnxruntime.get_available_providers())}")


def _soundfile() -> Probe:
    import soundfile

    return Probe("ok", f"libsndfile {soundfile.__libsndfile_version__}")


NATIVE_DEPS: tuple[NativeDep, ...] = (
    NativeDep("sqlite-vec", "vector search in okuro.db", True, _sqlite_vec,
              "reinstall okuro's dependencies: <okuro venv>/bin/pip install -e <okuro repo>"),
    NativeDep("tree-sitter", "cAST code chunking and the code graph", True, _tree_sitter,
              "install the parser stack pyproject declares for this Python "
              "(tree-sitter-languages below 3.13, tree-sitter-language-pack from 3.13)"),
    NativeDep("ctranslate2", "GPU Whisper (dictation, /api/stt best level, file transcription)",
              False, _ctranslate2,
              "install okuro's voice-cuda extra (NVIDIA's cuBLAS wheel for the CUDA "
              "major the library names): <okuro venv>/bin/pip install -e "
              "'<okuro repo>[voice,voice-cuda]' — okuro loads it from there; "
              "OKURO_STT_TIER=light runs Whisper on the CPU meanwhile"),
    NativeDep("onnxruntime", "Kokoro text to speech", True, _onnxruntime,
              "reinstall okuro's dependencies (kokoro-onnx pulls onnxruntime)"),
    NativeDep("soundfile", "writing and reading audio (TTS, STT)", True, _soundfile,
              "install libsndfile for this OS, then reinstall soundfile"),
)


def probe_all(deps: Optional[tuple[NativeDep, ...]] = None) -> list[tuple[NativeDep, Probe]]:
    """Every dependency's probe. An optional one that is not installed is
    "absent", never a failure; a probe that raises is a failure with its error."""
    out = []
    for dep in deps if deps is not None else NATIVE_DEPS:
        if not _installed(dep.dist):
            out.append((dep, Probe("fail" if dep.required else "absent", "not installed")))
            continue
        try:
            out.append((dep, dep.probe()))
        except Exception as exc:  # noqa: BLE001 — the failure IS the finding
            out.append((dep, Probe("fail", f"{type(exc).__name__}: {exc}"[:300])))
    return out


__all__ = ["NATIVE_DEPS", "NativeDep", "Probe", "dlopened_sonames", "probe_all"]
