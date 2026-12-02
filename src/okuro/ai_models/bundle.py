# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Bundle model store — self-contained model dirs + okuro.bundle/v1 manifest.
# index:
#   imports
#   constants
#   class BundleFile
#   class Bundle
#   TEXT_CAPABILITIES | def default_engine   (the engine nothing named)
#   def resolve_bundles_root / def bundles_root  (env > config > chosen store > default)
#   def missing_root_reason  (fresh vs unreachable bundle root)
#   def state_entries / def root_items  (what okuro wrote into a bundle root)
#   def activation_state_of
#   def stamp_pulled_at / def pulled_at_estimate   ("added on", durable)
#   def load_bundle
#   def scan_bundles
#   def write_bundle
# AGENT_HEADER_END -->
"""Bundle model store — one self-contained servable dir per inference target.

A *bundle* holds everything one model needs to be served (weights + tokenizer
+ chat template + any projector/vae) under a single id, accepting file
duplication over the old type-split store. Layout::

    <bundles_root>/<id>/
        bundle.json        # okuro.bundle/v1 manifest
        files/             # weights + tokenizer + template + ...

Distinct from the catalog (`okuro.catalog/v1`, discoverable-but-not-downloaded):
a bundle is downloaded + servable. This module is the read/write/scan core the
catalog, acquisition (`okuro models pull`), broker, and Models page consume.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .fitting import estimate_vram

SCHEMA = "okuro.bundle/v1"

ENV_KEY = "OKURO_BUNDLES_ROOT"
CONVENTION_KEY = "ai_models.bundles_root"
#: Where the bundle store lives when nothing chose a place. A module
#: attribute so a test can point it at a temp dir (never the real home).
DEFAULT_BUNDLES_ROOT = "~/.okuro/models/bundles"
#: okuro's own folder inside a chosen model store. Bundles live in
#: ``<store>/okuro/bundles``; what sits beside the bundle store
#: (``bundles_root().parent``: cells, runtimes) lands in ``<store>/okuro/``.
STORE_SUBDIR = "okuro"


def default_bundles_root() -> Path:
    return Path(DEFAULT_BUNDLES_ROOT).expanduser()


def bundles_root_in(store_path: str | os.PathLike) -> Path:
    """The bundle store a model store at ``store_path`` holds."""
    return Path(store_path).expanduser() / STORE_SUBDIR / "bundles"


def _chosen_store_path() -> Optional[Path]:
    """The path of the model store the owner CHOSE, or None. Only a choice
    counts — never the first-hot-store fallback, so a host that declared
    stores and never picked one keeps its bundles where they are."""
    try:
        from .model_store import chosen_store

        s = chosen_store()
    except Exception:  # noqa: BLE001 — unreadable config = no choice
        return None
    return Path(s.path) if s is not None else None


def resolve_bundles_root() -> tuple[Path, str, str]:
    """``(root, source, why)`` — THE one rule for where okuro's bundles live.

    1. ``$OKURO_BUNDLES_ROOT`` (source ``env``);
    2. ``ai_models.bundles_root`` written in config.yaml (``config``);
    3. ``<chosen model store>/okuro/bundles`` (``store``) — the store the
       owner picked for new models, so the pick drives every okuro model
       path. EXCEPT when that folder does not exist yet while the default
       place still holds okuro's bundles (``default``): an install keeps its
       bundles where they are until ``okuro models store … --move`` (or any
       set of the store, which creates the folder) — never a silent jump;
    4. ``~/.okuro/models/bundles`` (``default``).
    """
    env = os.environ.get(ENV_KEY)
    if env:
        return Path(env), "env", f"{ENV_KEY} is set"
    from okuro.yu.conventions import get_convention

    configured = get_convention(CONVENTION_KEY, None)
    if configured:
        return (Path(str(configured)).expanduser(), "config",
                f"{CONVENTION_KEY} in config.yaml")
    default = default_bundles_root()
    store = _chosen_store_path()
    if store is not None:
        derived = bundles_root_in(store)
        if derived.is_dir() or not _holds_items(default):
            return derived, "store", f"inside the model store you chose ({store})"
        return default, "default", (
            f"the default place — okuro's models there predate your store choice; "
            f"`okuro models store <store> --move` brings them to {derived}")
    return default, "default", "the default place (no model store chosen)"


def bundles_root() -> Path:
    """Root dir for the bundle store (:func:`resolve_bundles_root`)."""
    return resolve_bundles_root()[0]


def missing_root_reason(base: str | os.PathLike) -> Optional[str]:
    """Why a bundle root that is not there must be skipped, or None.

    None when it exists, or when it was simply never made yet: the default
    place, or the okuro folder of a chosen store that is itself there (a
    fresh pick — nothing pulled). A root whose disk is not there (an
    unmounted store, a configured path that is gone) gets a reason."""
    base = Path(base).expanduser()
    if base.is_dir() or base == default_bundles_root():
        return None
    store = _chosen_store_path()
    if store is not None and base == bundles_root_in(store) and store.is_dir():
        return None
    return f"bundle store not reachable: {base}"


def state_entries() -> tuple[str, ...]:
    """okuro's own state files in a bundle root (beside the bundle dirs),
    named by the modules that write them."""
    from .abilities import _BUILTIN_STAMPS
    from .better import STATE_FILE
    from .first_run import _STATE
    from .produce_reset import AUDIT_DIR
    from .space import _SETTINGS, _TOMBSTONES

    return (_SETTINGS, _BUILTIN_STAMPS, STATE_FILE, _TOMBSTONES, _STATE, AUDIT_DIR)


def _holds_items(root: Path) -> bool:
    """Does ``root`` hold anything :func:`root_items` would list? Stops at the
    first bundle manifest — no manifest is parsed (a resolver hot path)."""
    try:
        entries = list(os.scandir(root))
    except OSError:
        return False
    if any(not e.name.startswith(".") and os.path.isfile(os.path.join(e.path, "bundle.json"))
           for e in entries):
        return True
    dots = {e.name for e in entries if e.name.startswith(".")}
    return bool(dots and dots.intersection(state_entries()))


def root_items(root: str | os.PathLike) -> list[Path]:
    """What okuro itself wrote into a bundle root: bundle dirs (an
    okuro.bundle manifest) and okuro's state files. Anything else there is
    someone else's and is left alone."""
    base = Path(root)
    if not base.is_dir():
        return []
    state: Optional[tuple[str, ...]] = None
    out: list[Path] = []
    for p in sorted(base.iterdir()):
        if p.name.startswith("."):
            if state is None:
                state = state_entries()
            if p.name in state:
                out.append(p)
        elif p.is_dir() and load_bundle(p) is not None:
            out.append(p)
    return out


@dataclass
class BundleFile:
    """One file inside a bundle's files/ dir.

    ``path`` is set only by a download: where THIS file landed, relative to
    the pull's destination (a source keeps its own folders — a Hugging Face
    repo path). It is never written to ``bundle.json``."""

    name: str
    role: str = "weights"  # weights | tokenizer | template | projector | vae | ...
    size_bytes: int = 0
    sha256: Optional[str] = None
    path: Optional[str] = field(default=None, compare=False, repr=False)

    @classmethod
    def from_dict(cls, d: dict) -> "BundleFile":
        return cls(
            name=d["name"],
            role=d.get("role", "weights"),
            size_bytes=int(d.get("size_bytes", 0) or 0),
            sha256=d.get("sha256"),
        )

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "role": self.role,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
        }


#: Capabilities a text engine serves — the ones inference.activation proves
#: (its ``_ACTIVATABLE_CAPS``; a test holds the two equal).
TEXT_CAPABILITIES = ("llm", "vlm", "decide")


def default_engine(fmt: Optional[str], capability: Optional[str]) -> Optional[str]:
    """The engine a bundle is served by when nothing named one: a GGUF text
    model runs on llama-server (the rule acquire._variant_for and the adopt
    entry already apply). None for everything else — never guessed.

    MEASURED 2026-10-15: the first text Try wrote its bundle with engine None
    (the request's grouped bundle is built by hand, and a file-named pull's
    variant carries no engine), so activation refused it."""
    if (fmt or "").lower() == "gguf" and capability in TEXT_CAPABILITIES:
        return "llama-server"
    return None


@dataclass
class Bundle:
    """A downloaded, servable model bundle (okuro.bundle/v1)."""

    id: str
    capability: str  # llm | embed | image | tts | vlm | video | music | ...
    path: Path
    display_name: str = ""
    engine: Optional[str] = None  # llama-server | vllm | ollama | ...
    engine_args: dict = field(default_factory=dict)
    format: Optional[str] = None  # gguf | safetensors | ...
    quant: Optional[str] = None
    parameters: Optional[str] = None  # "32B"
    files: list[BundleFile] = field(default_factory=list)
    chat_template: Optional[dict] = None
    context_length: Optional[int] = None
    vram_estimate_gb: Optional[float] = None
    source: dict = field(default_factory=dict)
    license: Optional[dict] = None
    # Forward-compat blocks (stream F prompting, tier qualification) — kept raw
    # so this core doesn't have to know their schema yet.
    prompting: Optional[dict] = None
    qualification: Optional[dict] = None
    #: the context this engine is FOR: activation and serving never go below
    #: it (placement.choose_serving_ctx), and the gateway serves it as
    #: activated or not at all instead of shrinking it (a long-context variant)
    context_floor: Optional[int] = None
    #: the most context this engine is served at — a helper whose job never
    #: needs more (a prompt writer, a judge) is not sized for its model's full
    #: context (placement.choose_serving_ctx, gateway). Measured 2026-11-03: a
    #: 12B writer was served at 131k and booked 11 GB where 16k uses 9.1 GB.
    context_cap: Optional[int] = None
    #: the GPU this engine should run on when it fits there (placement order;
    #: None = the activation's GPU) — keeps a helper off the pictures' card
    prefer_gpu: Optional[int] = None

    @property
    def pulled_at(self) -> Optional[str]:
        """When this engine arrived on this computer ("added on"), ISO UTC.

        Lives in ``source`` on purpose: ``source`` is the manifest block every
        writer merges forward (``acquire._merge_existing``) and round-trips
        verbatim, so the date survives re-materialize, re-qualification and
        writers that predate this field.
        """
        return (self.source or {}).get("pulled_at")

    @property
    def pulled_at_basis(self) -> Optional[str]:
        """``stamped`` (written when the bundle was made) or ``estimate:<how>``."""
        return (self.source or {}).get("pulled_at_basis")

    @property
    def size_gb(self) -> float:
        total = sum(f.size_bytes for f in self.files)
        return round(total / (1024 ** 3), 2) if total else 0.0

    @property
    def vram_gb(self) -> float:
        """VRAM requirement. Prefers the EXACT GQA-aware estimate when the
        ingested prompting block carries attention dims (n_layers/n_kv_heads/
        head_dim); else the manifest override; else the coarse params+quant
        estimate. Uses the model's own context_length — the KV cache at full
        context is exactly where the old estimate under-counted into OOM.
        A hybrid / sliding-window model's ``kv_layout`` (ingested from the
        GGUF) sizes only the blocks that really cache the context."""
        ctx = self.context_length or 8192
        dims = (self.prompting or {}).get("constraints", {}) if self.prompting else {}
        if dims.get("n_layers") and dims.get("head_dim"):
            import re
            from .fitting import estimate_vram_detailed

            m = re.match(r"(\d+(?:\.\d+)?)", self.parameters or "")
            param_b = float(m.group(1)) if m else 0.0
            return estimate_vram_detailed(
                param_b, self.quant,
                n_layers=dims.get("n_layers"),
                n_kv_heads=dims.get("n_kv_heads"),
                head_dim=dims.get("head_dim"),
                context_length=ctx,
                n_kv_layers=dims.get("n_kv_layers"),
                kv_layout=dims.get("kv_layout"),
            )["total"]
        if self.vram_estimate_gb is not None:
            return float(self.vram_estimate_gb)
        return estimate_vram(self.parameters, self.quant, ctx)

    def to_dict(self) -> dict:
        """Superset of the registry ModelInfo shape so the Models page can
        render bundles alongside legacy GGUF scan results."""
        return {
            "name": self.display_name or self.id,
            "alias": self.id,
            "source": "bundle",
            "path": str(self.path),
            "size_gb": self.size_gb,
            "parameters": self.parameters,
            "quantization": self.quant,
            "capabilities": [self.capability] if self.capability else [],
            # bundle-specific extras (ignored by legacy consumers)
            "id": self.id,
            "capability": self.capability,
            "engine": self.engine,
            "format": self.format,
            "context_length": self.context_length,
            "vram_estimate_gb": self.vram_gb,
            "license": self.license,
            "prompt_ready": self.prompting is not None,
            "prompt_syntax": (self.prompting or {}).get("prompt_syntax"),
            # A pending activation is a qualification block too — "qualified"
            # means it was measured serving, not merely queued.
            "qualified": bool((self.qualification or {}).get("serving_ready")
                              or (self.qualification or {}).get("activated")),
            "activated": (self.qualification or {}).get("activated") is True,
            "activation_state": activation_state_of(self.qualification),
            "pulled_at": self.pulled_at,
            "pulled_at_basis": self.pulled_at_basis,
        }

    @classmethod
    def from_manifest(cls, data: dict, path: Path) -> "Bundle":
        return cls(
            id=data["id"],
            capability=data.get("capability", "llm"),
            path=path,
            display_name=data.get("display_name", ""),
            # a bundle written without an engine is read with the one it implies
            engine=data.get("engine") or default_engine(data.get("format"),
                                                        data.get("capability", "llm")),
            engine_args=data.get("engine_args", {}) or {},
            format=data.get("format"),
            quant=data.get("quant"),
            parameters=data.get("parameters"),
            files=[BundleFile.from_dict(f) for f in data.get("files", [])],
            chat_template=data.get("chat_template"),
            context_length=data.get("context_length"),
            context_floor=data.get("context_floor"),
            context_cap=data.get("context_cap"),
            prefer_gpu=data.get("prefer_gpu"),
            vram_estimate_gb=data.get("vram_estimate_gb"),
            source=data.get("source", {}) or {},
            license=data.get("license"),
            prompting=data.get("prompting"),
            qualification=data.get("qualification"),
        )

    def to_manifest(self) -> dict:
        """Serializable okuro.bundle/v1 manifest (path is not persisted)."""
        m: dict[str, Any] = {
            "schema": SCHEMA,
            "id": self.id,
            "display_name": self.display_name or self.id,
            "capability": self.capability,
            "engine": self.engine,
            "engine_args": self.engine_args,
            "format": self.format,
            "quant": self.quant,
            "parameters": self.parameters,
            "files": [f.to_dict() for f in self.files],
            "chat_template": self.chat_template,
            "context_length": self.context_length,
            "vram_estimate_gb": self.vram_estimate_gb,
            "source": self.source,
            "license": self.license,
        }
        if self.context_floor:
            m["context_floor"] = self.context_floor
        if self.context_cap:
            m["context_cap"] = self.context_cap
        if self.prefer_gpu is not None:
            m["prefer_gpu"] = self.prefer_gpu
        if self.prompting is not None:
            m["prompting"] = self.prompting
        if self.qualification is not None:
            m["qualification"] = self.qualification
        return m


def activation_state_of(q: Optional[dict]) -> str:
    """Activation state of a raw qualification block:
    ``activated`` | ``pending`` | ``failed`` | ``probed`` | ``none``.

    ``probed`` is a stamp from the manual load-probe: it proved the model
    loads, not that it chats or calls tools, so it is not activated."""
    q = q or {}
    if q.get("activated") is True:
        return "activated"
    if q.get("state") in ("pending", "failed"):
        return q["state"]
    return "probed" if q.get("serving_ready") else "none"


def _iso(ts: float) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def stamp_pulled_at(bundle: Bundle, *, now: Optional[float] = None) -> None:
    """Stamp "added on" = now (in memory; the caller writes the manifest).

    Called by ``acquire.materialize_bundle`` the first time an id is made. A
    bundle that already carries a date keeps it. Basis ``stamped`` for a
    download; ``adopted`` when okuro took over a file that was already on disk
    (the date okuro gained the engine, not the day the file arrived).
    """
    import time

    if (bundle.source or {}).get("pulled_at"):
        return
    basis = "adopted" if (bundle.source or {}).get("adopted_from") else "stamped"
    bundle.source = {**(bundle.source or {}),
                     "pulled_at": _iso(time.time() if now is None else now),
                     "pulled_at_basis": basis}


def pulled_at_estimate(bundle: Bundle) -> tuple[Optional[str], Optional[str]]:
    """Best available "added on" for a bundle made before the date existed.

    ``(iso, basis)`` — the basis names the evidence, always ``estimate:*``:

    * ``estimate:weights-mtime`` — the oldest modification time of the weight
      files the bundle serves (a symlink is followed to the store file). A
      download writes each file once, so this is the arrival time unless a
      file was later rewritten in place.
    * ``estimate:bundle-dir-ctime`` — no readable weights; the bundle dir's
      inode change time (a lower bound on the last rewrite, weakest evidence).

    ``(None, None)`` when nothing is readable.
    """
    files_dir = bundle.path / "files"
    times: list[float] = []
    for f in bundle.files:
        if f.role not in ("weights", "projector", "text_encoder", "vae"):
            continue
        try:
            times.append((files_dir / f.name).stat().st_mtime)
        except OSError:
            continue
    if times:
        return _iso(min(times)), "estimate:weights-mtime"
    try:
        return _iso(bundle.path.stat().st_ctime), "estimate:bundle-dir-ctime"
    except OSError:
        return None, None


def backfill_pulled_at(root: str | os.PathLike | None = None, *,
                       dry_run: bool = False) -> list[dict]:
    """Give every bundle without an "added on" date its best estimate.

    Explicit (``okuro models backfill-added``), never on a read path. Only the
    ``source`` block of bundles that have no date is written; a stamped date
    is never replaced. Returns one row per bundle touched.
    """
    out = []
    for b in scan_bundles(root):
        if b.pulled_at:
            continue
        iso, basis = pulled_at_estimate(b)
        if iso is None:
            out.append({"id": b.id, "pulled_at": None, "basis": None,
                        "written": False})
            continue
        if not dry_run:
            b.source = {**(b.source or {}), "pulled_at": iso, "pulled_at_basis": basis}
            write_bundle(b, root=b.path.parent)
        out.append({"id": b.id, "pulled_at": iso, "basis": basis,
                    "written": not dry_run})
    return out


def load_bundle(bundle_dir: str | os.PathLike) -> Optional[Bundle]:
    """Load one bundle from its dir. Returns None if absent/invalid."""
    path = Path(bundle_dir)
    manifest = path / "bundle.json"
    if not manifest.is_file():
        return None
    try:
        data = json.loads(manifest.read_text())
    except (ValueError, OSError):
        return None
    if not str(data.get("schema", "")).startswith("okuro.bundle/"):
        return None
    if not data.get("id"):
        return None
    return Bundle.from_manifest(data, path)


def scan_bundles(root: str | os.PathLike | None = None) -> list[Bundle]:
    """Discover all bundles under the store root (missing root → [])."""
    base = Path(root) if root is not None else bundles_root()
    if not base.is_dir():
        return []
    found: list[Bundle] = []
    for child in sorted(base.iterdir()):
        if not child.is_dir():
            continue
        bundle = load_bundle(child)
        if bundle is not None:
            found.append(bundle)
    return found


def write_bundle(bundle: Bundle, root: str | os.PathLike | None = None) -> Path:
    """Persist a bundle's manifest under <root>/<id>/bundle.json.

    Creates the bundle dir (and files/ subdir) if missing. Weight files are
    materialized separately by the acquisition layer; this only writes the
    manifest. Returns the bundle dir.
    """
    base = Path(root) if root is not None else bundles_root()
    target = base / bundle.id
    (target / "files").mkdir(parents=True, exist_ok=True)
    bundle.path = target
    (target / "bundle.json").write_text(json.dumps(bundle.to_manifest(), indent=2))
    return target
