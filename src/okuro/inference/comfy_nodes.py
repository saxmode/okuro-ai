# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Custom-node manager for okuro's coupled ComfyUI. A researched workflow
#          often needs custom nodes (class_types not in a stock ComfyUI). This
#          checks what's missing against a live /object_info and — CONSENT-GATED —
#          installs the required custom-node repos into okuro's own ComfyUI
#          (git clone into custom_nodes/ + its requirements in okuro's ComfyUI
#          venv). The workflow-designer orchestration task researches WHICH repos
#          provide the missing nodes; this module just installs the given repos.
# index:
#   errors / RUNTIME_PACKS / def node_classes / def missing_for
#   def install_custom_nodes   (consent-gated clone at a pinned commit + requirements)
# AGENT_HEADER_END -->
"""Consent-gated custom-node installation for okuro's coupled ComfyUI.

Flow step (per the generation vision): author a workflow → some node classes are
missing on the ComfyUI → ask the user to install the providing custom nodes →
on yes, install them. Node→repo resolution is the orchestrator's research job;
this module owns the install half. Idempotent and injectable, like comfy_install.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Callable, Optional

from okuro.inference.comfy_registry import missing_nodes


#: The custom-node packs okuro's ComfyUI runtime instances load, pinned by
#: commit (P3, 2026-10-02: upstream HEAD of each on that day; the node classes
#: the machine's live ComfyUI consumers use come from exactly these five).
#: Bump deliberately, one pack at a time, after a replay gate.
RUNTIME_PACKS = (
    {"repo": "https://github.com/kijai/ComfyUI-WanVideoWrapper",
     "ref": "088128b224242e110d3906c6750e9a3a348a659b"},
    {"repo": "https://github.com/kijai/ComfyUI-KJNodes",
     "ref": "d3cfe21625e5170126ce06fbfcfe1d88108688c3"},
    {"repo": "https://github.com/Kosinkadink/ComfyUI-VideoHelperSuite",
     "ref": "4d907bee61e92c2e65af3bd6383a4e4d356126d1"},
    {"repo": "https://github.com/cubiq/ComfyUI_IPAdapter_plus",
     "ref": "a0f451a5113cf9becb0847b92884cb10cbdec0ef"},
    {"repo": "https://github.com/Fannovel16/comfyui_controlnet_aux",
     "ref": "0cd290477128d42cdc3e76a826a402d866e8c684"},
)


_SHA = re.compile(r"[0-9a-f]{7,40}")


class ComfyNodeError(RuntimeError):
    """Custom-node install failed."""


class ComfyNodeConsentRequired(ComfyNodeError):
    """The user has not consented to installing custom nodes."""


def node_classes(object_info: dict) -> list[str]:
    """The node class_types a live ComfyUI advertises (its /object_info keys)."""
    return sorted(object_info.keys()) if isinstance(object_info, dict) else []


def missing_for(required: list[str], object_info: dict) -> list[str]:
    """Which of a workflow's required node classes the live ComfyUI is missing."""
    return missing_nodes(required, node_classes(object_info))


def _repo_name(repo: str) -> str:
    return repo.rstrip("/").split("/")[-1].removesuffix(".git")


def _pack(item) -> tuple[str, str]:
    """``(repo, ref)`` from a repo URL or ``{"repo", "ref"}`` (ref "" = HEAD)."""
    if isinstance(item, dict):
        return str(item["repo"]), str(item.get("ref") or "")
    return str(item), ""


def _default_run(argv: list[str]) -> None:
    import subprocess
    subprocess.run(argv, check=True)


def _default_head(path: Path) -> str:
    import subprocess
    try:
        return subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], capture_output=True,
                              text=True, timeout=30).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def install_custom_nodes(
    repos: list,
    *,
    consent: bool,
    home: Optional[Path] = None,
    run: Optional[Callable[[list[str]], None]] = None,
    pip: bool = True,
    head: Optional[Callable[[Path], str]] = None,
) -> dict:
    """Install custom-node repos into okuro's ComfyUI. Consent-gated, idempotent.

    ``repos`` items are a URL (latest commit, shallow clone) or
    ``{"repo", "ref"}`` (that exact commit / tag). Clones each into
    ``<home>/custom_nodes/<name>`` (skipping ones already present) and, when
    ``pip``, installs its ``requirements.txt`` into okuro's ComfyUI venv —
    under the install's ``constraints.txt`` when it has one, so a pack can
    never replace torch. Returns ``{installed, skipped, packs, home}``;
    ``packs`` = every pack with the commit it is at (``drift`` when a
    present pack is not at its pinned ref — left as it is). The ComfyUI must
    be restarted to load newly-installed nodes (it scans custom_nodes at boot).
    """
    from okuro.inference import comfy_install

    if not consent:
        raise ComfyNodeConsentRequired(
            "installing custom nodes needs explicit consent (clones third-party "
            "GPL/other code into okuro's ComfyUI). Re-run with consent=True.")
    home = home or comfy_install.comfy_home()
    runner = run or _default_run
    head = head or _default_head
    cn_dir = home / "custom_nodes"
    cn_dir.mkdir(parents=True, exist_ok=True)
    vpy = str(comfy_install.venv_python(home))
    cons = home / comfy_install.CONSTRAINTS_FILE
    pin = ["-c", str(cons)] if cons.exists() else []

    installed, skipped, packs = [], [], []
    for item in repos:
        repo, ref = _pack(item)
        name = _repo_name(repo)
        dst = cn_dir / name
        if dst.exists():
            skipped.append(name)
        else:
            if ref:
                runner(["git", "clone", "--filter=blob:none", "--no-checkout", repo, str(dst)])
                runner(["git", "-C", str(dst), "checkout", "--quiet", ref])
            else:
                runner(["git", "clone", "--depth", "1", repo, str(dst)])
            req = dst / "requirements.txt"
            if pip and req.exists():
                runner([vpy, "-m", "pip", "install", "-r", str(req), *pin])
            installed.append(name)
        at = head(dst)
        row = {"name": name, "repo": repo, "ref": ref or None, "commit": at}
        if ref and at and _SHA.fullmatch(ref) and not at.startswith(ref):
            row["drift"] = True
        packs.append(row)
    return {"installed": installed, "skipped": skipped, "packs": packs, "home": str(home),
            "restart_required": bool(installed)}
