# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Persistent embedding tier + device config — single source of truth.
# index:
#   imports
#   class TierSpec
#   const TIERS
#   class EmbedConfig
#   def config_path
#   def vendored_dir | def model_on_disk | def fetch_model   (is a tier runnable here?)
#   def load
#   def write
#   def ensure_runnable
#   def load_or_init
# AGENT_HEADER_END -->
"""Persistent embedding tier + device config — single source of truth.

The user's tier + device choice lives in ``~/.okuro/embed-config.yaml``.
Every install + service-start reads this file. Onboarding writes it once.
The web settings page rewrites it when the user switches tiers. Nothing
else (install.py upgrades, daemon-reload, fresh ``okuro init``) is allowed
to overwrite an existing file — see ``load_or_init`` for the contract.

Why a YAML file (not a DB row): the file must be readable BEFORE the DB
exists, by install.py at first-install time, and must survive a wiped
SQLite without losing the user's hardware choice.
"""

from __future__ import annotations

import logging
import os
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional

logger = logging.getLogger("okuro.embed.config")

Tier = Literal["low", "high"]
ChosenBy = Literal["onboarding", "web", "cli", "auto"]


@dataclass(frozen=True)
class TierSpec:
    """Static description of one embedding tier."""

    tier: Tier
    model_id: str
    bundled_dirname: str
    dim: int
    description: str


# Tier registry. Adding a new tier is one entry here + (if needed) a
# vendored model directory under embed/models/.
TIERS: dict[Tier, TierSpec] = {
    "low": TierSpec(
        tier="low",
        model_id="Alibaba-NLP/gte-modernbert-base",
        bundled_dirname="gte-modernbert-base",
        dim=768,
        description="Laptop-safe — CPU/iGPU friendly, ~150MB.",
    ),
    "high": TierSpec(
        tier="high",
        model_id="Qwen/Qwen3-Embedding-0.6B",
        bundled_dirname="Qwen3-Embedding-0.6B",
        dim=1024,
        description="Best quality — advanced/pro edition with a non-display GPU.",
    ),
}


@dataclass
class EmbedConfig:
    """Validated representation of ``~/.okuro/embed-config.yaml``."""

    # Default to the laptop-safe tier. "high" (Qwen3-0.6B, 1024d) needs a
    # >=8GB non-display GPU and a 1.2GB model download; defaulting to it left
    # GPU-less machines (e.g. a Mac) pulling Qwen3 from HF at runtime, which
    # failed and left okuro-embed inactive. model_for(EMBEDDINGS) still upgrades
    # advanced/pro boxes to "high"; this is only the fallback when nothing ran
    # detection.
    tier: Tier = "low"
    # device strings: "cpu", "cuda:N", "mps", or "auto" (resolved by detect)
    device: str = "auto"
    chosen_at: str = ""  # ISO 8601 UTC, populated on write
    chosen_by: ChosenBy = "auto"
    last_detection: dict[str, Any] = field(default_factory=dict)

    @property
    def spec(self) -> TierSpec:
        return TIERS[self.tier]

    @property
    def model_id(self) -> str:
        return self.spec.model_id

    @property
    def bundled_dirname(self) -> str:
        return self.spec.bundled_dirname

    @property
    def dim(self) -> int:
        return self.spec.dim

    def cuda_visible_devices(self) -> Optional[str]:
        """Return the CUDA_VISIBLE_DEVICES value to inject, or None to leave unset.

        - cuda:N → "N"
        - cpu / mps / auto → None (unset; embed/server picks naturally)
        """
        if self.device.startswith("cuda:"):
            return self.device.split(":", 1)[1]
        return None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def config_path() -> Path:
    """Resolve ``~/.okuro/embed-config.yaml`` honouring ``$OKURO_HOME``."""
    home_env = os.environ.get("OKURO_HOME")
    base = Path(home_env) if home_env else Path.home() / ".okuro"
    return base / "embed-config.yaml"


# ── Is a tier's model on THIS disk? ──────────────────────────────────────
#
# WHY THIS EXISTS (F4, 3.3.0). hatch_build vendors only the LOW model and says
# the HIGH one is "downloaded on demand"; install.py pins the okuro-embed unit
# HF_HUB_OFFLINE=1. Both were true, together they meant no okuro process could
# ever download Qwen3-Embedding: a GPU host whose tier resolved to "high"
# without the model already cached crash-looped okuro-embed (OSError "couldn't
# connect to huggingface.co … not in the cached files", exit 3). Measured on a
# fresh 3.3.0 install and an old-lineage update on a GPU host, 2026-11-30.
# A tier may only be pinned when its model is on disk; these three helpers are
# the one place that answers "is it", and fetches it where okuro is online.

_WEIGHT_FILES = ("model.safetensors", "model.safetensors.index.json", "pytorch_model.bin")


def vendored_dir(tier: str) -> Optional[Path]:
    """The model directory shipped inside the package for ``tier``, if present."""
    p = Path(__file__).parent / "models" / TIERS[tier].bundled_dirname  # type: ignore[index]
    return p if (p / "config.json").exists() else None


def _st_cache_dir() -> Optional[str]:
    """The cache SentenceTransformer(model_id) reads: ``SENTENCE_TRANSFORMERS_HOME``
    (okuro/__init__ sets it to ``<home>/.okuro/hf/sentence-transformers``), else
    None = the Hugging Face hub default. Same rule as sentence-transformers."""
    return os.environ.get("SENTENCE_TRANSFORMERS_HOME") or None


def _hf_offline() -> bool:
    return any(
        os.environ.get(var, "").strip().lower() in {"1", "true", "yes", "on"}
        for var in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE")
    )


def model_on_disk(tier: str) -> bool:
    """True when ``tier``'s model loads with no network: vendored, or a complete
    snapshot (modules.json, config.json, weights) in the sentence-transformers
    cache. Reads the filesystem only — never the network."""
    if vendored_dir(tier) is not None:
        return True
    try:
        from huggingface_hub import try_to_load_from_cache
    except ImportError:
        return False
    repo = TIERS[tier].model_id  # type: ignore[index]
    cache_dir = _st_cache_dir()

    def _cached(name: str) -> bool:
        try:
            hit = try_to_load_from_cache(repo, name, cache_dir=cache_dir)
        except Exception:  # noqa: BLE001 — an unreadable cache is an absent one
            return False
        return isinstance(hit, str) and os.path.isfile(hit)

    return (_cached("modules.json") and _cached("config.json")
            and any(_cached(w) for w in _WEIGHT_FILES))


def fetch_model(tier: str) -> bool:
    """Download ``tier``'s model into the cache okuro-embed reads, when this
    process may reach the network. Returns whether the model is on disk after.

    Called only where okuro is online and a person is waiting on setup (the tier
    switch in Settings / onboarding, service install) — never from okuro-embed,
    which runs offline, and never inside a lookup.
    """
    if model_on_disk(tier):
        return True
    if _hf_offline():
        logger.warning("embed model %s is not on disk and HF is offline here — "
                       "not downloading", TIERS[tier].model_id)  # type: ignore[index]
        return False
    repo = TIERS[tier].model_id  # type: ignore[index]
    try:
        from huggingface_hub import snapshot_download

        logger.info("downloading embed model %s (tier %s)…", repo, tier)
        snapshot_download(repo_id=repo, cache_dir=_st_cache_dir())
    except Exception as exc:  # noqa: BLE001 — offline, DNS, disk full: all "not fetched"
        logger.warning("could not download embed model %s: %s", repo, exc)
        return False
    return model_on_disk(tier)


def _validate(raw: dict[str, Any]) -> EmbedConfig:
    tier_in = str(raw.get("tier", "low")).lower()
    if tier_in not in TIERS:
        raise ValueError(
            f"invalid tier {tier_in!r} — must be one of {list(TIERS)}"
        )
    device = str(raw.get("device", "auto"))
    if device != "auto" and device != "cpu" and device != "mps":
        if not device.startswith("cuda:"):
            raise ValueError(
                f"invalid device {device!r} — expected auto|cpu|mps|cuda:N"
            )
        suffix = device.split(":", 1)[1]
        if not suffix.isdigit():
            raise ValueError(
                f"invalid device {device!r} — cuda index must be integer"
            )
    chosen_by = str(raw.get("chosen_by", "auto")).lower()
    if chosen_by not in {"onboarding", "web", "cli", "auto"}:
        raise ValueError(
            f"invalid chosen_by {chosen_by!r} — onboarding|web|cli|auto"
        )
    last_detection = raw.get("last_detection") or {}
    if not isinstance(last_detection, dict):
        raise ValueError("last_detection must be a mapping")
    return EmbedConfig(
        tier=tier_in,  # type: ignore[arg-type]
        device=device,
        chosen_at=str(raw.get("chosen_at", "")),
        chosen_by=chosen_by,  # type: ignore[arg-type]
        last_detection=last_detection,
    )


def load(path: Optional[Path] = None) -> Optional[EmbedConfig]:
    """Load + validate the config file. Returns ``None`` if it doesn't exist.

    A malformed file raises ``ValueError`` rather than silently returning
    None — callers (install.py, server) decide whether to fall back to
    detection or surface the error to the user.
    """
    p = path or config_path()
    if not p.exists():
        return None
    import yaml

    raw = yaml.safe_load(p.read_text()) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"{p} root must be a YAML mapping, got {type(raw)}")
    return _validate(raw)


def write(
    config: EmbedConfig,
    *,
    path: Optional[Path] = None,
) -> Path:
    """Atomically write the config file with mode 0600.

    Stamps ``chosen_at`` to now (UTC) so callers don't have to.
    """
    p = path or config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = config.to_dict()
    payload["chosen_at"] = datetime.now(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    import yaml

    body = yaml.safe_dump(payload, sort_keys=False, default_flow_style=False)
    # Atomic write: tmp file in same dir + rename. Mode 0600 set on the tmp
    # file so the file is never world-readable in flight.
    fd, tmp_path = tempfile.mkstemp(prefix=".embed-config.", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(body)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, p)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    return p


def ensure_runnable(
    cfg: EmbedConfig,
    *,
    fetch: bool = False,
    path: Optional[Path] = None,
) -> EmbedConfig:
    """``cfg`` if its tier's model is on disk (fetched first when ``fetch``),
    else the vendored low tier — persisted, so every okuro process agrees.

    Who may be moved down:
    - ``chosen_by="auto"`` always: the machine chose it, the machine re-chooses.
    - any choice when ``fetch`` is set: that caller is about to pin the tier
      into the offline units (service install), and a tier that cannot load
      there must not be pinned.
    A person's choice seen by a plain lookup (``fetch=False``) stays as written:
    okuro-embed then serves the low tier and says so, and ``okuro doctor``
    names the gap — a lookup never rewrites what a person chose.
    """
    if model_on_disk(cfg.tier) or (fetch and fetch_model(cfg.tier)):
        return cfg
    if cfg.tier == "low" or (cfg.chosen_by != "auto" and not fetch):
        return cfg
    logger.warning(
        "embed tier %r needs %s, which is not on disk and was not downloaded — "
        "using the %r tier (%s, ships with okuro) instead. okuro-embed runs "
        "offline and could not load it. To use %r: Settings › Embedding model, "
        "pick it again while online (it downloads first).",
        cfg.tier, cfg.model_id, "low", TIERS["low"].model_id, cfg.tier,
    )
    low = EmbedConfig(
        tier="low",
        device=cfg.device,
        chosen_by=cfg.chosen_by,
        last_detection=cfg.last_detection,
    )
    write(low, path=path)
    moved = load(path) or low
    # The tier's dimension changed with it: every vector table sized at the
    # old one must follow, or each insert and query raises "Dimension
    # mismatch" (3.3.0 fix round 5 — vec_cortex stayed 1024d after this very
    # move). Only for THIS install's config: a caller holding another path
    # has no claim on the store this process would open.
    if path is None or Path(path) == config_path():
        from okuro.embed.repair import realign_after_tier_change

        realign_after_tier_change(moved)
    return moved


def load_or_init(
    *,
    interactive: bool = False,
    detector=None,
    path: Optional[Path] = None,
    fetch: bool = False,
) -> EmbedConfig:
    """Return the persisted config, or write+return a recommended one.

    Hard rules (the meta-requirement of v2):
    - If the file already exists and validates: return it untouched —
      unless its tier cannot run here (see ``ensure_runnable``).
    - If absent: run hardware detection, derive the recommendation,
      write it as ``chosen_by="auto"``, return it. The recommendation is
      only a tier whose model is on disk (or was fetched, with ``fetch``).
    - If present-but-malformed: log a warning, treat as missing.

    ``fetch`` — download a missing tier model first. Only for callers that run
    while a person sets okuro up (service install); a lookup leaves it False.

    Interactive callers (CLI ``okuro init``) should bypass this helper
    and prompt the user, then call ``write()`` directly with
    ``chosen_by="cli"``. ``interactive`` is exposed for symmetry but
    this helper itself never prompts.
    """
    p = path or config_path()
    if p.exists():
        try:
            existing = load(p)
            if existing is not None:
                return ensure_runnable(existing, fetch=fetch, path=p)
        except (ValueError, OSError) as exc:
            logger.warning(
                "embed-config.yaml at %s is malformed (%s) — "
                "regenerating from detection",
                p, exc,
            )

    if detector is None:
        from okuro.embed import detect as detect_mod
        detector = detect_mod.capabilities

    detection = detector()
    # The edition decides (ai_models.model_for) — tier AND device, so an air
    # edition never puts the embedder on a CUDA card.
    from okuro.ai_models.model_for import EMBEDDINGS, model_for
    choice = model_for(EMBEDDINGS, detection)
    tier = choice.level
    device = choice.device
    if tier != "low" and not (model_on_disk(tier) or (fetch and fetch_model(tier))):
        # The edition offers this tier, but okuro-embed runs offline and its
        # model is not here: picking it is a crash-loop (F4). Take the tier
        # that ships with okuro; the person can still pick Best in Settings.
        logger.warning(
            "embed tier %r recommended but %s is not on disk — choosing %r",
            tier, TIERS[tier].model_id, "low",  # type: ignore[index]
        )
        tier = "low"
    cfg = EmbedConfig(
        tier=tier,
        device=device,
        chosen_by="auto",
        last_detection=detection,
    )
    write(cfg, path=p)
    # A store can outlive its config (a wiped or malformed file): the tier
    # chosen now sizes its vector tables like a move-down does. No store, or
    # tables already at this dim — nothing happens.
    if p == config_path():
        from okuro.embed.repair import realign_after_tier_change

        realign_after_tier_change(cfg)
    return cfg
