# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The onboarding WORKSHOP (Architecture v2 §2b/§3a, owner decisions
#          D1=A, D2=A, Q1=C', Q3=A): one persistent CPU build cell per task
#          (okuro-cell-<task>, okuro-build network: internet, no LAN, no host),
#          a short GPU test container per call under `okuro gpu run --docker`
#          (network none), both behind the same walls — uid 65532, --cap-drop
#          ALL, no-new-privileges, read-only root, no docker.sock, the model
#          stores read-only. okuro commands the cell from OUTSIDE (no
#          credential inside). Every install step the agent marks is RECORDED
#          on the host (journal.jsonl, never mounted in the cell); the freeze
#          export hands the steps + a snapshot of the cell to the model-layer
#          build (P1c). Cells live under <cells root>/<task>/ (conventions.cells.root;
#          the RAID on a host that has one — never under the okuro home).
# index:
#   constants          CELL_UID / LAYER_DIR / LAYER_SITE / STEP_KINDS / CELLS_ROOT
#   walls              wall_args (from cell_net) · memory_wall / TMP_SIZE · mount_refusal (+ hf_home_dir,
#                      allow-lists; shared with
#                      runtimes.ImageRunBackend)
#   paths / names      def cells_root / def check_task / def cell_name / def default_stores
#   runners            def _run / def _pipe (argv builders are what unit tests check)
#   class Cell         paths · create_argv / create / ensure_running · exec_argv / exec
#                      (records) · put (tar stream as the cell user) · get (docker cp out,
#                      links refused) · journal / steps / env · snapshot / freeze_export ·
#                      test_argv / run_test (GPU, attached, leased) · status · stop ·
#                      destroy (the cell user empties its own dirs first)
#   arch bases         BASE_KINDS / ARCHES / def base_build_argv (cells/<kind>/Dockerfile --target <arch>)
#   def list_cells
# AGENT_HEADER_END -->
"""The build cell and its GPU test container.

Layout on the host (``<cells root>/<task>/``)::

    cell.json       what was created: image, digest, stores      (host only)
    journal.jsonl   every exec / put / test, in order             (host only)
    freeze.json     the last freeze export                        (host only)
    files/<sha256>  the content of every recorded file step       (host only)
    out/<n>-<name>  what get() copied out of the cell             (host only)
    work/           the task's exchange dir      → same path in the cell, RW
    outputs/        test outputs                 → same path, RW (test: its own subdir)
    layer/          the model layer workdir      → /opt/okuro/layer, RW (test: RO)

WHY THE ROOT FILE SYSTEM IS READ-ONLY. Everything the agent installs must land
in ``layer/`` (``PIP_PREFIX`` points there; the image puts it on
``PYTHONPATH`` and ComfyUI loads ``layer/custom_nodes``). An install anywhere
else fails at once instead of living in the container's own layer, where the
GPU test container (which shares the VOLUMES, not the container) and the
freeze (which reads the STEPS) would both silently miss it.

WHY STEPS ARE RECORDED OUTSIDE. The journal is the input of the declarative
model layer (Q1=C': never ``docker commit``). It sits next to the mounted
dirs, not in them, so nothing inside the cell can rewrite its own history.

``apt`` runs ROOTLESS (review F6 option C): the cell user downloads the
packages and the dependencies the image lacks (``apt-get install
--download-only`` with apt's state and cache in /tmp, no lock) and unpacks
each with ``dpkg -x`` into the layer, which the image puts on PATH and
LD_LIBRARY_PATH — the agent can TRY a system library in its loop. No
maintainer script runs (fonts, alternatives need the real build); the
layer build's real ``apt-get install`` stays the truth. ``env`` is declared
(not run) and applies to every later exec and test.

Host side safety: ``get`` copies with ``docker cp`` (paths resolve inside the
container) into a fresh host dir and removes every link and special file it
finds there — a symlink the agent planted must never make a host reader open
a host file. ``put`` streams a tar into ``tar -x`` RUN AS THE CELL USER, so
what lands is the cell user's and no host path is ever written through the
cell's view.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import time
from pathlib import Path, PurePosixPath
from typing import Callable, Optional

from okuro.inference.cell_net import CELL_UID, PROBE_PYTHON, wall_args  # the walls live with the nets

log = logging.getLogger("okuro.inference.cell")

#: The model layer workdir inside every workshop container.
LAYER_DIR = "/opt/okuro/layer"
#: Where ``pip install`` lands in a cell (PIP_PREFIX=LAYER_DIR); the image
#: puts it on PYTHONPATH. Python 3.12 = the base image (cells/comfyui/Dockerfile).
LAYER_SITE = f"{LAYER_DIR}/lib/python3.12/site-packages"
LAYER_NODES = f"{LAYER_DIR}/custom_nodes"
#: The base image's own interpreter (read-only root: the agent cannot change it).
BASE_PYTHON = PROBE_PYTHON
#: Install steps the agent can mark. ``env`` is declared, not run; ``apt``
#: runs rootless into the layer; ``file`` comes from :meth:`Cell.put` with
#: ``record=True``.
STEP_KINDS = ("pip", "pack", "apt", "file", "script", "env")
RUN_KINDS = ("pip", "pack", "script")
CELLS_ROOT_ENV = "OKURO_CELLS_ROOT"
CELL_PREFIX = "okuro-cell-"
LABEL = "okuro.cell"
_TASK_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_ENV_RE = re.compile(r"^([A-Z_][A-Z0-9_]{0,63})=(.*)$", re.S)
_TAIL = 4000
DEFAULT_EXEC_TIMEOUT_S = 1800.0
DEFAULT_TEST_TIMEOUT_S = 3600.0
#: The `okuro gpu run` exits that mean the test never ran (gpu_run.EXIT_*).
NO_LEASE_EXITS = {2: "never fits", 69: "okuro-gpu down", 75: "no grant in time",
                  79: "skipped by the night rule"}


class CellError(RuntimeError):
    """The cell cannot do this (walls not ready, not created, bad path)."""


# ---- walls ----------------------------------------------------------------------

#: Memory walls (no swap beyond them): the build cell installs and builds;
#: a GPU test container and an image runtime load model weights into RAM.
#: Host RAM 124 GB [MEASURED 2026-10-22]. Override: conventions.cells.memory /
#: conventions.cells.gpu_memory.
MEMORY_DEFAULTS = {"build": ("cells.memory", "32g"), "gpu": ("cells.gpu_memory", "64g")}
#: /tmp tmpfs per container kind (charged to its memory wall).
TMP_SIZE = {"build": "8g", "gpu": "8g", "runtime": "4g"}


def memory_wall(kind: str) -> str:
    """The memory wall of a ``build`` cell or a ``gpu`` container (test,
    acceptance, image runtime)."""
    key, default = MEMORY_DEFAULTS[kind]
    try:
        from okuro.yu.conventions import get_convention

        raw = get_convention(key, None)
    except Exception:  # noqa: BLE001 — unreadable config = the default
        raw = None
    return str(raw).strip().lower() if raw else default


#: Never a mount source in any okuro container: the Docker socket (root on
#: the host) and the trees whose read or write is the host itself.
FORBIDDEN_MOUNTS = ("/", "/etc", "/proc", "/sys", "/dev", "/run", "/var/run", "/boot", "/root",
                    "/home", "/var/lib/docker")


#: The ONLY paths under the okuro home / HF_HOME a container may mount: the
#: Hugging Face hub cache and the bundle store. Everything else there is
#: credentials or okuro's own state (api_token, keys, the DB, logs, config).
OKURO_HOME_ALLOWED = ("models/bundles",)
HF_HOME_ALLOWED = ("hub",)


def hf_home_dir(okuro_home: Optional[Path] = None) -> Path:
    """Hugging Face's home: ``$HF_HOME``, else okuro's own (``<okuro home>/hf``,
    which okuro/__init__.py sets as HF_HOME). ``huggingface-cli login`` and
    every token save write ``token`` / ``stored_tokens`` HERE."""
    env = os.environ.get("HF_HOME", "").strip()
    if env:
        return Path(env)
    if okuro_home is None:
        from okuro.db.engine import okuro_home as _oh

        okuro_home = _oh()
    return Path(okuro_home) / "hf"


def _under(p: Path, root: Path) -> bool:
    return p == root or root in p.parents


def mount_refusal(src: str, *, home: Optional[Path] = None, okuro_home: Optional[Path] = None,
                  hf_home: Optional[Path] = None, cells: Optional[Path] = None) -> Optional[str]:
    """Why ``src`` is never mounted into a workshop or runtime container, or
    None. Refused (Architecture v2 F1):

    - the host trees in :data:`FORBIDDEN_MOUNTS` and any docker socket;
    - a path that CONTAINS the user's home, the okuro home, HF_HOME or the
      cells root (every task's journal and work dir);
    - any path INSIDE the user's home, the okuro home or HF_HOME that is not
      under the allow-list (:data:`OKURO_HOME_ALLOWED`, :data:`HF_HOME_ALLOWED`):
      ssh keys, CLI logins, the API token, the keyring, the DB, an HF login's
      ``token`` live there (review 2: for every mount path, not only a cell's
      default stores).
    """
    p = Path(os.path.normpath(str(src)))
    if str(p) in FORBIDDEN_MOUNTS or p.name.endswith("docker.sock"):
        return f"{p} is never mounted into an okuro container"
    if okuro_home is None:
        from okuro.db.engine import okuro_home as _oh

        okuro_home = _oh()
    okuro_home = Path(os.path.normpath(str(okuro_home)))
    hf = Path(os.path.normpath(str(hf_home if hf_home is not None else hf_home_dir(okuro_home))))
    cells = Path(os.path.normpath(str(cells if cells is not None else cells_root())))
    user_home = Path(os.path.normpath(str(home or Path.home())))
    homes = ((user_home, "the user's home"),
             (okuro_home, "the okuro home"), (hf, "HF_HOME (an HF login writes its token there)"),
             (cells, "the cells root (every task's journal and work dir)"))
    for h, what in homes:
        if p == h or p in h.parents:
            return f"{p} contains {what} ({h}) — never mounted into an okuro container"
    allowed = [okuro_home / a for a in OKURO_HOME_ALLOWED] + [hf / a for a in HF_HOME_ALLOWED]
    for root, what in ((hf, "HF_HOME"), (okuro_home, "the okuro home"), (user_home, "the user's home")):
        if _under(p, root) and not any(_under(p, a) for a in allowed):
            return (f"{p} is inside {what} ({root}) and not under the allow-list "
                    f"({', '.join(str(a) for a in allowed)})")
    return None


# ---- credential sweep (review 2, F1) ------------------------------------------------

#: File names that hold a credential, wherever they sit in a store: HF's
#: ``token`` / ``stored_tokens``, netrc, git / pip / npm / postgres
#: credentials, dotenv files, okuro's own api_token.
CREDENTIAL_NAMES = frozenset({
    "token", "stored_tokens", "api_token", ".netrc", ".git-credentials", ".env", ".pypirc",
    ".npmrc", ".pgpass", "credentials.json", ".credentials.json"})
#: Private SSH keys by their default names (``id_*.pub`` is public).
_KEY_NAME = re.compile(r"^id_(rsa|dsa|ecdsa|ed25519)(_sk)?$")
#: Key containers: PKCS#12 always; PEM / .key only when they hold a PRIVATE KEY
#: (a CA bundle such as certifi's cacert.pem is public).
_ALWAYS_KEYS = (".p12", ".pfx")
_PEM_KEYS = (".pem", ".key")
#: How deep a store is swept (an HF home inside a store: depth 3; a hub
#: snapshot file: depth 5) and how many entries before the sweep gives up —
#: and the store is refused, never trusted unswept. MEASURED 2026-10-22: the
#: two default stores here hold 8.7k and 5.8k entries to depth 6 (0.1 s / 5 s
#: cold on the RAID).
SWEEP_DEPTH = 6
SWEEP_BUDGET = 500_000
_SWEEP_CACHE: dict[str, tuple[float, Optional[str]]] = {}


def _is_credential(entry) -> bool:
    name = entry.name
    if name in CREDENTIAL_NAMES or _KEY_NAME.match(name):
        return True
    low = name.lower()
    if low.endswith(_ALWAYS_KEYS):
        return True
    if low.endswith(_PEM_KEYS):
        try:
            with open(entry.path, "rb") as fh:
                return b"PRIVATE KEY" in fh.read(65536)
        except OSError:
            return False
    return False


class _OverBudget(Exception):
    pass


def credential_files(root: str, *, max_depth: int = SWEEP_DEPTH, budget: int = SWEEP_BUDGET,
                     max_hits: int = 20) -> list[str]:
    """Paths of credential-shaped files under ``root`` to ``max_depth``
    (directory links are not followed; a link NAMED like a credential is
    one). Read-only: nothing found is touched, moved or deleted — the owner
    decides. Raises :class:`_OverBudget` past ``budget`` entries."""
    hits: list[str] = []
    seen = 0
    stack = [(str(root), 1)]
    while stack and len(hits) < max_hits:
        d, depth = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                seen += 1
                if seen > budget:
                    raise _OverBudget(f"more than {budget} entries")
                try:
                    is_dir = e.is_dir(follow_symlinks=False)
                except OSError:
                    is_dir = False
                if is_dir:
                    if depth < max_depth:
                        stack.append((e.path, depth + 1))
                elif _is_credential(e):
                    hits.append(e.path)
    return sorted(hits)


def credential_refusal(path: str, *, cache_s: float = 0.0, budget: int = SWEEP_BUDGET,
                       clock: Callable[[], float] = time.monotonic) -> Optional[str]:
    """Why ``path`` is never mounted because of what it holds, or None. A
    store with a credential file is refused, naming the file(s); one too big
    to sweep is refused too. ``cache_s`` reuses a recent sweep (the runtime
    config is parsed on every housekeeping pass)."""
    key = os.path.normpath(str(path))
    now = clock()
    if cache_s > 0 and key in _SWEEP_CACHE and now - _SWEEP_CACHE[key][0] < cache_s:
        return _SWEEP_CACHE[key][1]
    if not os.path.isdir(key):
        why = (f"{key} is a credential file" if _is_credential(_Entry(key)) else None) \
            if os.path.isfile(key) else None
    else:
        try:
            found = credential_files(key, budget=budget)
            why = (f"{key} holds credential file(s): {', '.join(found)} — the owner moves or "
                   f"deletes them; okuro never touches them") if found else None
        except _OverBudget as exc:
            why = f"{key} is too big to sweep for credential files ({exc}) — refused, not trusted"
    _SWEEP_CACHE[key] = (now, why)
    return why


class _Entry:
    """A path as the minimal DirEntry :func:`_is_credential` reads."""

    def __init__(self, path: str):
        self.path, self.name = path, os.path.basename(path)


# ---- paths / names -------------------------------------------------------------

def cells_root() -> Path:
    """``$OKURO_CELLS_ROOT`` → ``conventions.cells.root`` → ``cells`` beside
    the bundle store (``bundles_root().parent / "cells"``: the RAID on a host
    whose bundles live there, no config edit) → ``$XDG_DATA_HOME/okuro-cells``.
    Never under the okuro home: the cell user (65532) writes in 0777 dirs
    there, so a bundle store inside the okuro home is skipped."""
    env = os.environ.get(CELLS_ROOT_ENV, "").strip()
    if env:
        return Path(env)
    try:
        from okuro.yu.conventions import get_convention

        raw = get_convention("cells.root", None)
    except Exception:  # noqa: BLE001 — unreadable config = the default
        raw = None
    if raw:
        return Path(os.path.expanduser(str(raw)))
    try:
        from okuro.ai_models.bundle import bundles_root
        from okuro.db.engine import okuro_home

        beside = Path(os.path.normpath(os.path.expanduser(str(bundles_root())))).parent / "cells"
        if not _under(beside, Path(os.path.normpath(str(okuro_home())))):
            return beside
    except Exception:  # noqa: BLE001 — no bundle store readable: the XDG default
        log.debug("bundles root unreadable", exc_info=True)
    data = os.environ.get("XDG_DATA_HOME", "").strip() or str(Path.home() / ".local" / "share")
    return Path(data) / "okuro-cells"


def check_task(task: str) -> str:
    task = str(task or "").strip()
    if not _TASK_RE.match(task):
        raise CellError(f"task id {task!r} is not a usable cell name ([A-Za-z0-9_.-], ≤ 64)")
    return task


def cell_name(task: str) -> str:
    return CELL_PREFIX + check_task(task)


def default_stores(refused: Optional[list] = None) -> list[str]:
    """Every declared model store (hot / cold, the RAID landing incl.) the
    build cell may see: mounted read-only at the same absolute path it is
    declared under (what Recipes and the store scan name). Nested ones
    collapse. Left out, and logged:

    - a store :func:`mount_refusal` refuses (HF_HOME = ``~/.okuro/hf`` is a
      declared store on this host — F1);
    - any store under the user's home, even an allowed one: mounted at the
      same path it would recreate ``~/.okuro`` inside a cell that has the
      internet (probe_cell_walls asserts it is absent);
    - a store that holds the cells root (every cell's journal and work dir);
    - a store with a credential-shaped file to depth 6 (review 2: an old
      HF_HOME with ``token`` sat inside the RAID store) — named in ``refused``
      as ``(store, why)``; the file is never touched.
    """
    try:
        from okuro.ai_models.store_scan import configured_stores

        paths = sorted({os.path.normpath(str(s.path)) for s in configured_stores()}, key=len)
    except Exception:  # noqa: BLE001 — no stores declared: none mounted
        log.debug("no model stores readable", exc_info=True)
        return []
    user_home = Path(os.path.normpath(str(Path.home())))
    kept: list[str] = []
    for p in paths:
        why = mount_refusal(p)
        if why is None and _under(Path(p), user_home):
            why = f"{p} is under the user's home"
        if why is None and Path(p).is_dir():
            why = credential_refusal(p)
            if why:
                log.warning("store %s is not mounted into cells: %s", p, why)
                if refused is not None:
                    refused.append((p, why))
                continue
        if why:
            log.info("store %s is not mounted into cells: %s", p, why)
            continue
        if Path(p).is_dir() and not any(p == k or p.startswith(k.rstrip("/") + "/") for k in kept):
            kept.append(p)
    return kept


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


# ---- runners -------------------------------------------------------------------

def _run(argv: list[str], timeout: float = 120.0) -> tuple[int, str]:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=timeout)
    except FileNotFoundError:
        return 127, f"{argv[0]} not installed"
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or b"") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        return 124, f"{str(out)[-_TAIL:]}\n(timed out after {timeout:.0f}s)"
    except (subprocess.SubprocessError, OSError) as exc:
        return 126, str(exc)
    return p.returncode, (p.stdout + p.stderr).strip()


def _pipe(argv: list[str], write: Callable, timeout: float = 600.0) -> tuple[int, str]:
    """Run ``argv`` with ``write(stdin)`` streaming its input (a tar)."""
    try:
        p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT)
    except OSError as exc:
        return 127, str(exc)
    try:
        write(p.stdin)
        p.stdin.close()
        out = p.stdout.read()
        rc = p.wait(timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        p.kill()
        return 126, str(exc)
    return rc, out.decode("utf-8", "replace").strip()


# ---- the cell ---------------------------------------------------------------------

class Cell:
    """One task's build cell. Every docker call goes through ``run`` (argv,
    timeout) -> (rc, output) so tests drive it with a fake docker."""

    def __init__(self, task: str, *, root: Optional[Path] = None, run: Callable = _run,
                 pipe: Callable = _pipe, walls: Optional[Callable] = None,
                 python: Optional[str] = None):
        self.task = check_task(task)
        self.root = Path(root or cells_root()) / self.task
        self.name = cell_name(self.task)
        self._run = run
        self._pipe = pipe
        self._walls = walls
        self._python = python or sys.executable

    # -- paths -----------------------------------------------------------------
    @property
    def work(self) -> Path:
        return self.root / "work"

    @property
    def outputs(self) -> Path:
        return self.root / "outputs"

    @property
    def layer(self) -> Path:
        return self.root / "layer"

    @property
    def journal_path(self) -> Path:
        return self.root / "journal.jsonl"

    @property
    def meta_path(self) -> Path:
        return self.root / "cell.json"

    def meta(self) -> dict:
        try:
            return json.loads(self.meta_path.read_text())
        except (OSError, ValueError):
            return {}

    def _cell_dirs(self) -> list[str]:
        """The paths inside the cell that okuro reads and writes."""
        return [str(self.work), str(self.outputs), LAYER_DIR]

    def _inside(self, cell_path: str) -> str:
        """``cell_path`` normalised; refused unless under work/, outputs/ or the layer."""
        p = str(PurePosixPath(os.path.normpath("/" + str(cell_path or "").lstrip("/"))))
        if not any(p == d or p.startswith(d.rstrip("/") + "/") for d in self._cell_dirs()):
            raise CellError(f"{cell_path!r} is outside the cell's own dirs "
                            f"({', '.join(self._cell_dirs())})")
        return p

    # -- create ------------------------------------------------------------------
    def _mounts(self, stores: list[str]) -> list[str]:
        out = ["-v", f"{self.work}:{self.work}:rw", "-v", f"{self.outputs}:{self.outputs}:rw",
               "-v", f"{self.layer}:{LAYER_DIR}:rw"]
        for s in stores:
            out += ["-v", f"{s}:{s}:ro"]
        return out

    def create_argv(self, image: str, *, stores: list[str]) -> list[str]:
        from okuro.inference.cell_net import BUILD_NET

        return (["docker", "run", "-d", "--name", self.name, "--hostname", "cell",
                 "--label", f"{LABEL}={self.task}", "--label", f"{LABEL}.kind=build",
                 "--network", BUILD_NET, "--init"]
                + wall_args(memory=memory_wall("build"), tmp_size=TMP_SIZE["build"])
                + ["-e", f"PIP_PREFIX={LAYER_DIR}", "-e", "PIP_NO_CACHE_DIR=1",
                   "-w", str(self.work)]
                + self._mounts(stores)
                + ["--entrypoint", "sleep", image, "infinity"])

    def _check_walls(self, image: Optional[str], *, measure: bool = True) -> None:
        """Before a cell starts: the full check incl. a live measurement from
        ``image``. Before each action in a running cell: the quick one (timer
        active, the root check's status fresh) — a wall a ufw reload wiped is
        put back by the timer within 30 s, and nothing acts in that window."""
        if self._walls is not None:
            ok, reasons = self._walls(image, measure=measure)
        else:
            from okuro.inference.cell_net import walls_ready

            ok, reasons = walls_ready(image=image, run=self._run, measure=measure)
        if not ok:
            raise CellError("the cell walls are not ready — no cell starts without them: "
                            + "; ".join(reasons))

    def _mkdirs(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        for d in ("files", "out"):
            (self.root / d).mkdir(exist_ok=True)
        for d in (self.work, self.outputs, self.layer):
            d.mkdir(exist_ok=True)
            os.chmod(d, 0o777)                 # the cell user (65532) writes here
        (self.layer / "custom_nodes").mkdir(exist_ok=True)
        os.chmod(self.layer / "custom_nodes", 0o777)

    def _inspect(self) -> Optional[dict]:
        rc, out = self._run(["docker", "inspect", "-f",
                             "{{.State.Running}} {{.Image}} {{.Config.Image}}", self.name], timeout=20)
        if rc != 0:
            return None
        parts = out.split()
        if len(parts) < 3:
            return None
        return {"running": parts[0] == "true", "image_id": parts[1], "image": parts[2]}

    def create(self, image: str, *, stores: Optional[list[str]] = None) -> dict:
        """Create and start the cell (walls checked first). A cell that exists
        is kept (it persists across improve rounds): start it if stopped."""
        if self._inspect() is not None:
            self.ensure_running()
            return {"cell": self.name, "created": False, **self.status()}
        self._check_walls(image)
        refused: list = []
        if stores is None:
            stores = default_stores(refused=refused)
        else:
            stores = [os.path.normpath(str(s)) for s in stores]
            for s in stores:
                why = mount_refusal(s) or credential_refusal(s)
                if why:
                    raise CellError(f"store {s}: {why} — the cell has the internet")
        self._mkdirs()
        rc, out = self._run(self.create_argv(image, stores=stores), timeout=300)
        if rc != 0:
            raise CellError(f"cell create failed (rc {rc}): {out[-500:]}")
        st = self._inspect() or {}
        meta = {"task": self.task, "cell": self.name, "image": image,
                "image_id": st.get("image_id"), "stores": stores,
                "refused_stores": [{"store": s, "why": w} for s, w in refused],
                "root": str(self.root), "created_at": _now()}
        self.meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        self._record({"kind": "create", "install": False, "image": image,
                      "image_id": st.get("image_id"), "rc": 0})
        return {"cell": self.name, "created": True, **meta}

    def ensure_running(self) -> None:
        st = self._inspect()
        if st is None:
            raise CellError(f"no cell for {self.task} — create it first")
        image = self.meta().get("image") or st.get("image")
        if st["running"]:
            self._check_walls(image, measure=False)
            return
        self._check_walls(image)
        rc, out = self._run(["docker", "start", self.name], timeout=120)
        if rc != 0:
            raise CellError(f"cell start failed (rc {rc}): {out[-300:]}")

    # -- the journal ----------------------------------------------------------------
    def _record(self, entry: dict) -> dict:
        """Append one entry under a lock; ``seq`` is its order in the cell."""
        self.root.mkdir(parents=True, exist_ok=True)
        with open(self.root / ".lock", "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            seq = len(self.journal())
            row = {"seq": seq + 1, "at": _now(), **entry}
            with open(self.journal_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, default=str) + "\n")
        return row

    def journal(self) -> list[dict]:
        try:
            lines = self.journal_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out = []
        for ln in lines:
            try:
                out.append(json.loads(ln))
            except ValueError:
                continue
        return out

    def steps(self) -> list[dict]:
        """The install steps, in order: run ones that succeeded, declared ones."""
        return [e for e in self.journal()
                if e.get("install") and (e.get("rc") == 0 or e.get("declared"))]

    def env(self) -> dict[str, str]:
        """The declared ``env`` steps, later wins."""
        out: dict[str, str] = {}
        for e in self.steps():
            if e.get("kind") == "env":
                out[str(e["key"])] = str(e["value"])
        return out

    # -- exec ---------------------------------------------------------------------
    def exec_argv(self, cmd, *, env: Optional[dict] = None, workdir: Optional[str] = None) -> list[str]:
        argv = ["docker", "exec", "-u", f"{CELL_UID}:{CELL_UID}", "-w", workdir or str(self.work)]
        for k, v in (env if env is not None else self.env()).items():
            argv += ["-e", f"{k}={v}"]
        argv.append(self.name)
        if isinstance(cmd, (list, tuple)):
            return argv + [str(c) for c in cmd]
        return argv + ["/bin/sh", "-c", str(cmd)]

    def exec(self, cmd, *, step: Optional[str] = None, timeout_s: float = DEFAULT_EXEC_TIMEOUT_S,
             note: Optional[str] = None) -> dict:
        """Run ``cmd`` in the cell as its user. ``step`` marks an install step
        (STEP_KINDS): ``pip`` / ``pack`` / ``script`` run and are recorded with
        their result; ``apt`` runs ROOTLESS into the layer (:func:`_apt_script`)
        with its package list recorded; ``env`` is recorded as declared."""
        if step is not None and step not in STEP_KINDS:
            raise CellError(f"step must be one of {', '.join(STEP_KINDS)}")
        if step == "file":
            raise CellError("a file step comes from put(..., record=True): its content is kept")
        shown = cmd if isinstance(cmd, str) else shlex.join([str(c) for c in cmd])
        base = {"kind": step or "exec", "install": step is not None, "cmd": shown}
        if note:
            base["note"] = str(note)[:500]
        if step == "env":
            m = _ENV_RE.match(shown.strip())
            if not m:
                raise CellError("an env step is one KEY=VALUE")
            row = self._record({**base, "key": m.group(1), "value": m.group(2),
                                "declared": True, "rc": None})
            return {"ran": False, "declared": True, "seq": row["seq"]}
        extra: dict = {}
        if step == "apt":
            pkgs = _apt_packages(shown)
            if not pkgs:
                raise CellError("an apt step names its packages (apt-get install -y PKG ...)")
            cmd, extra = _apt_script(pkgs), {"packages": pkgs, "rootless": True}
        self.ensure_running()
        t0 = time.monotonic()
        rc, out = self._run(self.exec_argv(cmd), timeout=timeout_s)
        secs = round(time.monotonic() - t0, 2)
        row = self._record({**base, **extra, "rc": rc, "secs": secs, "tail": out[-_TAIL:]})
        return {"ran": True, "rc": rc, "secs": secs, "seq": row["seq"], **extra,
                "output": out[-_TAIL:]}

    # -- put / get --------------------------------------------------------------------
    def put(self, src, dest: str, *, record: bool = False, trusted: bool = False) -> dict:
        """Copy a host file or dir into the cell at ``dest`` (under work/,
        outputs/ or the layer), written by the cell user. ``src`` must be
        under this cell's host dir (what get() copied out, a kept file)
        unless ``trusted`` (the owner's CLI). ``record``: a ``file`` install
        step — one file, its content kept under files/<sha256> for the freeze."""
        src = Path(src)
        dest = self._inside(dest)
        if not trusted:
            real = src.resolve()
            if real != self.root.resolve() and self.root.resolve() not in real.parents:
                raise CellError(f"{src} is not under this cell's dir {self.root}")
        if src.is_symlink() or not (src.is_file() or src.is_dir()):
            raise CellError(f"{src}: only a regular file or a directory is copied in")
        if record and not src.is_file():
            raise CellError("a recorded file step is one regular file")
        self.ensure_running()
        parent, arcname = str(PurePosixPath(dest).parent), PurePosixPath(dest).name
        argv = ["docker", "exec", "-i", "-u", f"{CELL_UID}:{CELL_UID}", self.name,
                "tar", "-x", "-f", "-", "-C", parent, "--no-same-owner", "--no-same-permissions"]

        def write(stdin):
            with tarfile.open(fileobj=stdin, mode="w|") as tar:
                tar.add(str(src), arcname=arcname, recursive=True,
                        filter=lambda ti: None if (ti.issym() or ti.islnk() or not
                                                   (ti.isfile() or ti.isdir())) else ti)

        rc, out = self._pipe(argv, write)
        if rc != 0:
            raise CellError(f"put {src} -> {dest} failed (rc {rc}): {out[-300:]}")
        entry = {"kind": "file" if record else "put", "install": bool(record), "dest": dest,
                 "src": str(src), "rc": 0}
        if record:
            h = hashlib.sha256()
            with open(src, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            digest = h.hexdigest()
            kept = self.root / "files" / digest
            kept.parent.mkdir(exist_ok=True)
            if not kept.exists():
                shutil.copyfile(src, kept)
            entry.update(sha256=digest, size=kept.stat().st_size, mode=oct(src.stat().st_mode & 0o777))
        row = self._record(entry)
        return {"dest": dest, "seq": row["seq"], **({"sha256": entry["sha256"]} if record else {})}

    def get(self, cell_path: str) -> dict:
        """Copy ``cell_path`` out of the cell into a fresh host dir under
        out/ (``docker cp``: the path resolves inside the container). Links and
        special files are removed there and named — a host reader never
        follows a path the agent chose."""
        cell_path = self._inside(cell_path)
        n = len(list((self.root / "out").glob("*"))) + 1
        dest = self.root / "out" / f"{n:04d}-{PurePosixPath(cell_path).name or 'root'}"
        dest.mkdir(parents=True)
        rc, out = self._run(["docker", "cp", f"{self.name}:{cell_path}", str(dest) + "/"], timeout=3600)
        if rc != 0:
            shutil.rmtree(dest, ignore_errors=True)
            raise CellError(f"get {cell_path} failed (rc {rc}): {out[-300:]}")
        dropped = _drop_links(dest)
        self._record({"kind": "get", "install": False, "src": cell_path, "dest": str(dest),
                      "dropped": dropped, "rc": 0})
        got = dest / PurePosixPath(cell_path).name
        return {"path": str(got if got.exists() else dest), "dropped": dropped}

    # -- freeze ----------------------------------------------------------------------
    def snapshot(self) -> dict:
        """What the cell's layer holds NOW: pip distributions under the layer,
        custom-node packs at their commits, the apt packages unpacked into it.
        Read by the BASE image's python with ``-I`` and an empty
        LD_LIBRARY_PATH (the layer's own code and libraries never load for
        it); git metadata is read as files, no git command runs on the
        agent's repos."""
        self.ensure_running()
        rc, out = self._run(["docker", "exec", "-u", f"{CELL_UID}:{CELL_UID}",
                             "-e", "LD_LIBRARY_PATH=", self.name,
                             BASE_PYTHON, "-I", "-c", _SNAPSHOT_PY, LAYER_SITE, LAYER_NODES,
                             APT_MANIFEST], timeout=120)
        if rc != 0:
            raise CellError(f"snapshot failed (rc {rc}): {out[-300:]}")
        try:
            return json.loads(out.strip().splitlines()[-1])
        except (ValueError, IndexError) as exc:
            raise CellError(f"snapshot unreadable: {out[-300:]}") from exc

    def freeze_export(self) -> dict:
        """The recorded steps + the snapshot, for the model-layer build (P1c
        renders ``layer.yaml`` → Dockerfile FROM the base and diffs the built
        image against ``snapshot``). Written to freeze.json; returned."""
        meta = self.meta()
        export = {"task": self.task, "cell": self.name, "image": meta.get("image"),
                  "image_id": meta.get("image_id"), "steps": self.steps(),
                  "env": self.env(), "snapshot": self.snapshot(),
                  "files_dir": str(self.root / "files"), "exported_at": _now()}
        tmp = self.root / "freeze.json.tmp"
        tmp.write_text(json.dumps(export, indent=2, default=str) + "\n", encoding="utf-8")
        os.replace(tmp, self.root / "freeze.json")
        self._record({"kind": "freeze", "install": False, "steps": len(export["steps"]), "rc": 0})
        return export

    # -- the GPU test container -------------------------------------------------------
    def test_argv(self, cmd: list[str], *, gpu: str = "any", vram_gb: Optional[float] = None,
                  name: Optional[str] = None, wait_s: float = 1800.0, n: int = 1,
                  priority: str = "background") -> list[str]:
        """``okuro gpu run --docker`` around an attached ``docker run --rm`` of
        the cell's image: network none, the walls, work/ and the layer
        read-only, its own outputs dir RW, the stores read-only. The wrapper
        adds the lease label and ``--gpus device=<granted>``."""
        meta = self.meta()
        if not meta.get("image"):
            raise CellError(f"no cell for {self.task} — create it first")
        outputs = self.outputs / f"test-{n:04d}"
        inner = (["docker", "run", "--rm", "--name", f"okuro-test-{self.task}-{n}",
                  "--label", f"{LABEL}={self.task}", "--label", f"{LABEL}.kind=test",
                  "--network", "none"]
                 + wall_args(memory=memory_wall("gpu"), tmp_size=TMP_SIZE["gpu"]))
        for k, v in self.env().items():
            inner += ["-e", f"{k}={v}"]
        inner += ["-e", f"OKURO_OUTPUT_DIR={outputs}", "-w", str(outputs),
                  "-v", f"{self.work}:{self.work}:ro", "-v", f"{self.layer}:{LAYER_DIR}:ro",
                  "-v", f"{outputs}:{outputs}:rw"]
        for s in meta.get("stores") or []:
            inner += ["-v", f"{s}:{s}:ro"]
        inner += [str(meta["image"]), *[str(c) for c in cmd]]
        argv = [self._python, "-m", "okuro.cli.main", "gpu", "run", "--docker", "--gpu", str(gpu),
                "--name", name or f"onboarding-test:{self.task}", "--wait", str(int(wait_s)),
                "--priority", priority]
        if vram_gb is not None:
            argv += ["--vram", str(float(vram_gb))]
        return argv + ["--", *inner]

    def run_test(self, cmd: list[str], *, gpu: str = "any", vram_gb: Optional[float] = None,
                 name: Optional[str] = None, wait_s: float = 1800.0,
                 timeout_s: float = DEFAULT_TEST_TIMEOUT_S) -> dict:
        """One leased GPU test run (attached: the lease lives as long as it)."""
        n = 1 + sum(1 for e in self.journal() if e.get("kind") == "test")
        outputs = self.outputs / f"test-{n:04d}"
        outputs.mkdir(parents=True, exist_ok=True)
        os.chmod(outputs, 0o777)
        argv = self.test_argv(cmd, gpu=gpu, vram_gb=vram_gb, name=name, wait_s=wait_s, n=n)
        t0 = time.monotonic()
        rc, out = self._run(argv, timeout=wait_s + timeout_s)
        secs = round(time.monotonic() - t0, 2)
        row = self._record({"kind": "test", "install": False, "cmd": shlex.join(map(str, cmd)),
                            "gpu": gpu, "vram_gb": vram_gb, "rc": rc, "secs": secs,
                            "outputs": str(outputs), "tail": out[-_TAIL:]})
        res = {"rc": rc, "secs": secs, "seq": row["seq"], "outputs": str(outputs),
               "output": out[-_TAIL:]}
        if rc in NO_LEASE_EXITS:
            res["no_lease"] = NO_LEASE_EXITS[rc]
        return res

    # -- life cycle ---------------------------------------------------------------------
    def status(self) -> dict:
        st = self._inspect()
        j = self.journal()
        return {"cell": self.name, "exists": st is not None, "running": bool(st and st["running"]),
                "image": (st or {}).get("image") or self.meta().get("image"),
                "image_id": (st or {}).get("image_id"), "root": str(self.root),
                "entries": len(j), "steps": len(self.steps()),
                "last_at": j[-1]["at"] if j else None}

    def stop(self) -> dict:
        rc, out = self._run(["docker", "stop", "-t", "10", self.name], timeout=60)
        return {"cell": self.name, "stopped": rc == 0, **({"error": out[-300:]} if rc else {})}

    def clean_argv(self, image: str) -> list[str]:
        """A throwaway container (network none, the walls) in which the cell
        user empties the dirs it wrote — the host user cannot delete what
        uid 65532 created inside them."""
        dirs = [str(self.work), str(self.outputs), LAYER_DIR]
        return (["docker", "run", "--rm", "--network", "none"]
                + wall_args(memory="1g", tmp_size="64m", shm_size="64m")
                + self._mounts([]) + ["--entrypoint", "find", image, *dirs, "-mindepth", "1", "-delete"])

    def destroy(self) -> dict:
        """Remove the cell and its dir. The owner's call only (``okuro cell
        rm --yes``): nothing deletes a cell by itself."""
        image = self.meta().get("image")
        report: dict = {"cell": self.name}
        self._run(["docker", "rm", "-f", self.name], timeout=120)
        if image and self.root.exists():
            rc, out = self._run(self.clean_argv(image), timeout=1800)
            report["cleaned"] = rc == 0
            if rc:
                report["clean_error"] = out[-300:]
        if self.root.exists():
            left: list[str] = []
            shutil.rmtree(self.root, onerror=lambda _f, p, _e: left.append(p))
            if left:
                report["left"] = left[:20]
                report["hint"] = f"files the cell user still owns: sudo rm -rf {self.root}"
        report["removed"] = not self.root.exists()
        return report


#: What the rootless apt step unpacked into the layer (Package=Version per line).
APT_MANIFEST = f"{LAYER_DIR}/.okuro/apt.txt"


def _apt_script(pkgs: list[str]) -> str:
    """The rootless apt try, run as the cell user: apt's lists and cache in
    /tmp, no lock; download the packages plus the dependencies the image
    lacks (fallback: the named packages only); unpack each into the layer
    and list it in :data:`APT_MANIFEST`. No maintainer script runs."""
    names = " ".join(shlex.quote(p) for p in pkgs)
    return (
        "set -eu\n"
        "A=/tmp/okuro-apt\n"
        f"mkdir -p \"$A/lists/partial\" \"$A/archives/partial\" {LAYER_DIR}/.okuro\n"
        "rm -f \"$A\"/archives/*.deb\n"
        "O=\"-o Dir::State::Lists=$A/lists -o Dir::Cache=$A -o Dir::Cache::archives=$A/archives "
        "-o Debug::NoLocking=1\"\n"
        "apt-get $O -qq update\n"
        f"apt-get $O -y -qq --no-install-recommends --download-only install {names} || "
        f"(cd \"$A/archives\" && apt-get $O -qq download {names})\n"
        "for f in \"$A\"/archives/*.deb; do\n"
        f"    dpkg -x \"$f\" {LAYER_DIR}\n"
        f"    dpkg-deb --show --showformat='${{Package}}=${{Version}}\\n' \"$f\" >> {APT_MANIFEST}\n"
        "done\n"
    )


def _apt_packages(cmd: str) -> list[str]:
    """The package names of an ``apt-get install`` / ``apt install`` line."""
    try:
        words = shlex.split(cmd)
    except ValueError:
        return []
    if "install" not in words:
        return []
    out = []
    for w in words[words.index("install") + 1:]:
        if w in ("&&", ";", "|"):
            break
        if not w.startswith("-") and re.fullmatch(r"[a-z0-9][a-z0-9+.:=~-]*", w):
            out.append(w)
    return out


def _drop_links(root: Path) -> list[str]:
    """Remove every symlink, hard-linked file and special file under
    ``root``; return their relative paths."""
    dropped = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in list(dirnames) + filenames:
            p = Path(dirpath) / name
            st = p.lstat()
            bad = stat.S_ISLNK(st.st_mode) or not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)) \
                or (stat.S_ISREG(st.st_mode) and st.st_nlink > 1)
            if bad:
                dropped.append(str(p.relative_to(root)))
                if name in dirnames:
                    dirnames.remove(name)
                p.unlink()
    return dropped


#: Run by the base image's python with -I (see Cell.snapshot).
_SNAPSHOT_PY = r"""
import json, os, sys
import importlib.metadata as m
site, nodes, apt = sys.argv[1], sys.argv[2], sys.argv[3]
pip = sorted({f"{d.metadata['Name']}=={d.version}" for d in m.distributions(path=[site])
              if d.metadata['Name']}) if os.path.isdir(site) else []
packs = []
for n in sorted(os.listdir(nodes)) if os.path.isdir(nodes) else []:
    g = os.path.join(nodes, n, ".git")
    if not os.path.isdir(g):
        packs.append({"name": n, "git": False})
        continue
    head = open(os.path.join(g, "HEAD")).read().strip()
    commit = head
    if head.startswith("ref: "):
        ref, commit = head[5:], None
        loose = os.path.join(g, ref)
        if os.path.isfile(loose):
            commit = open(loose).read().strip()
        elif os.path.isfile(os.path.join(g, "packed-refs")):
            for line in open(os.path.join(g, "packed-refs")):
                parts = line.split()
                if len(parts) == 2 and parts[1] == ref:
                    commit = parts[0]
    url, sec = None, None
    if os.path.isfile(os.path.join(g, "config")):
        for line in open(os.path.join(g, "config")):
            s = line.strip()
            if s.startswith("["):
                sec = s
            elif sec == '[remote "origin"]' and s.startswith("url"):
                url = s.split("=", 1)[1].strip()
    packs.append({"name": n, "commit": commit, "url": url})
apt_pkgs = sorted({l.strip() for l in open(apt) if l.strip()}) if os.path.isfile(apt) else []
print(json.dumps({"pip": pip, "packs": packs, "apt": apt_pkgs}))
"""


#: The arch bases okuro builds (cells/<kind>/Dockerfile, one target per arch).
BASE_KINDS = ("comfyui",)
ARCHES = ("ada", "bw")
CELLS_DIR = Path(__file__).with_name("cells")


def _dockerfile_default(dockerfile: Path, arg: str) -> Optional[str]:
    m = re.search(rf"^ARG {re.escape(arg)}=(\S+)$", dockerfile.read_text(), re.M)
    return m.group(1) if m else None


def base_build_argv(kind: str, arch: str, *, tag: Optional[str] = None,
                    no_cache: bool = False) -> tuple[list[str], str]:
    """``(docker build argv, image ref)`` of an arch base. The default tag
    names the ComfyUI commit it holds (``okuro/comfyui-ada:c-daeb5e5``); the
    revision that pins a digest is P1c's."""
    if kind not in BASE_KINDS:
        raise CellError(f"unknown base {kind!r} (one of {', '.join(BASE_KINDS)})")
    if arch not in ARCHES:
        raise CellError(f"unknown arch {arch!r} (one of {', '.join(ARCHES)})")
    ctx = CELLS_DIR / kind
    dockerfile = ctx / "Dockerfile"
    if not tag:
        commit = _dockerfile_default(dockerfile, "COMFYUI_COMMIT") or "unknown"
        tag = f"c-{commit[:7]}"
    ref = f"okuro/{kind}-{arch}:{tag}"
    argv = ["docker", "build", "--target", arch, "-t", ref, "--label", f"okuro.base={kind}",
            "-f", str(dockerfile)]
    if no_cache:
        argv.append("--no-cache")
    return argv + [str(ctx)], ref


def list_cells(root: Optional[Path] = None, *, run: Callable = _run) -> list[dict]:
    """Every cell dir under the cells root with its status (for `okuro cell ls`)."""
    base = Path(root or cells_root())
    if not base.is_dir():
        return []
    out = []
    for d in sorted(base.iterdir()):
        if d.is_dir() and _TASK_RE.match(d.name):
            out.append(Cell(d.name, root=base, run=run).status())
    return out


__all__ = ["ARCHES", "BASE_KINDS", "BASE_PYTHON", "CELL_PREFIX", "CELL_UID", "Cell", "CellError",
           "FORBIDDEN_MOUNTS", "HF_HOME_ALLOWED", "LAYER_DIR", "LAYER_NODES", "LAYER_SITE",
           "MEMORY_DEFAULTS", "NO_LEASE_EXITS", "TMP_SIZE", "OKURO_HOME_ALLOWED", "RUN_KINDS", "STEP_KINDS", "base_build_argv",
           "cell_name", "cells_root", "check_task", "credential_files", "credential_refusal",
           "default_stores", "hf_home_dir", "list_cells",
           "memory_wall", "mount_refusal", "wall_args"]
