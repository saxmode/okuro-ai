# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Add ONE model by its link (owner go 2026-11-06, Try sheet B1): the
#   daily feeds add only what is new or trending, so a model the owner knows
#   that the feeds never brought (an older repo, a quantized copy) had no row
#   and no Try. A Hugging Face link — https://huggingface.co/<org>/<repo>,
#   with or without /tree/… /blob/… /resolve/…, or a bare <org>/<repo> —
#   becomes a NORMAL discovery row through the SAME path the feeds use: the
#   feed run's detail read and classifier inputs (feeds.FeedRun), the
#   suggestion + lineage + fit (suggest.build_suggestion / enrich), the
#   durable row and its on-disk fact (suggest.publish: upsert_discovery +
#   reconcile), the chains and the one judgement for that row. The Try asks
#   its licence and quality questions as for any row. Names no model.
# index: AddFailed | parse_link | add_by_link | _gated | _templates | _where
# AGENT_HEADER_END -->
"""Add a model to the discovery page by its link.

Errors are plain words for the owner (``AddFailed.code`` + ``message``):
``not_a_link`` · ``not_found`` · ``gated`` ("needs your OK on Hugging Face")
· ``source`` (Hugging Face did not answer). A model already listed is no
error: the answer points to its row (``status: "listed"``).
"""

from __future__ import annotations

import json
import logging
import re
from typing import Optional
from urllib.parse import urlparse

log = logging.getLogger("okuro.ai_models.by_link")

#: The bucket a row added by its link is filed under (model_discoveries.category).
CATEGORY = "by-link"
#: The feed source its HTTP reads are counted under (feeds.SourceStats).
SOURCE = "hf-link"
#: Hosts of Hugging Face's model pages.
HOSTS = ("huggingface.co", "www.huggingface.co", "hf.co")
#: One repo id part: Hugging Face's own rule (letters, digits, - _ .).
_PART = r"[A-Za-z0-9][A-Za-z0-9._\-]*"
_REPO_RE = re.compile(rf"^({_PART})/({_PART})$")
#: Path words after <org>/<repo> that still name the same model.
_SUBPATHS = ("tree", "blob", "resolve", "commit", "commits", "discussions",
             "files", "raw", "edit")
#: The first path word of what is not a model page.
_NOT_MODELS = ("datasets", "spaces", "collections", "papers", "docs", "blog",
               "organizations", "settings", "api", "models")


class AddFailed(ValueError):
    """A link okuro cannot add, in plain words. ``url``: where the owner can
    act (the model page of a gated model)."""

    def __init__(self, code: str, message: str, url: Optional[str] = None):
        super().__init__(message)
        self.code, self.message, self.url = code, message, url

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "url": self.url}


def parse_link(text: str) -> str:
    """``<org>/<repo>`` of a Hugging Face model link or a bare repo id.

    Raises :class:`AddFailed` (``not_a_link``) for anything else."""
    raw = str(text or "").strip()
    bad = AddFailed("not_a_link", "That is not a Hugging Face model link. Paste a link "
                    "like https://huggingface.co/<org>/<model> or write <org>/<model>.")
    if not raw:
        raise bad
    if _REPO_RE.match(raw):
        return raw
    url = raw if "://" in raw else f"https://{raw}"
    try:
        u = urlparse(url)
    except ValueError:
        raise bad from None
    if (u.hostname or "").lower() not in HOSTS:
        raise bad
    parts = [p for p in u.path.split("/") if p]
    if len(parts) < 2 or parts[0].lower() in _NOT_MODELS:
        raise bad
    if len(parts) > 2 and parts[2].lower() not in _SUBPATHS:
        raise bad
    repo = f"{parts[0]}/{parts[1]}"
    if not _REPO_RE.match(repo):
        raise bad
    return repo


def _row(db, catalog_id: str) -> Optional[dict]:
    r = db.fetchone("SELECT * FROM model_discoveries WHERE catalog_id = ? COLLATE NOCASE",
                    (catalog_id,))
    return dict(r) if r else None


def _where(row: dict) -> dict:
    """Is the row on the discovery page here, and if not, why — the page's own
    rule (capabilities.capabilities) in the owner's words."""
    from okuro.ai_models.hidden import visible

    name = row.get("display_name") or row["catalog_id"].split(":", 1)[-1]
    why = None
    if not visible([row]):
        why = "it shows only where hidden models are listed"
    elif row.get("status") == "dismissed":
        why = "you set it aside earlier (Not for me)"
    elif row.get("status") == "installed" or row.get("install_state") == "present":
        why = "it is already on this computer"
    elif not row.get("judged_at"):
        why = "okuro has not judged it yet"
    elif not (row.get("interesting") or (row.get("fit_gpu")
                                         and row.get("licence_state") != "not_here")):
        why = ("its licence does not cover where okuro runs"
               if row.get("licence_state") == "not_here"
               else "it does not fit this computer")
    return {"catalog_id": row["catalog_id"], "display_name": name, "shown": why is None,
            "why": why, "status_of_row": row.get("status"),
            "install_state": row.get("install_state")}


def _templates(run) -> None:
    """The ComfyUI templates index the daily run classifies with (rung 1) —
    the cached index and the template models already stored; this one add
    reads no new template files."""
    from .feeds import augmented_index, comfy_templates_index

    try:
        index, _commit = comfy_templates_index(run)
        if index is not None:
            run.templates_index = augmented_index(index, run.store.template_models())
    except Exception as exc:  # noqa: BLE001 — rung 1 is a bonus, never a refusal
        log.debug("templates index unavailable: %s", exc)


def _gated(run, repo: str, manifest) -> bool:
    """A gated repo whose files this computer's Hugging Face account may not
    download (access not granted): one 1-byte ranged read of its main file."""
    files = list(getattr(manifest, "primary", None) or []) or [
        f for f in getattr(manifest, "files", None) or [] if getattr(f, "role", "") != "other"]
    if not files:
        return True
    status, _body, _h = run.fetch(
        SOURCE, f"https://huggingface.co/{repo}/resolve/main/{files[0].path}",
        headers={"Range": "bytes=0-0", **run.auth("hf")}, memo=False, timeout=30)
    return status in (401, 403)


def add_by_link(link: str, *, db=None, run=None, detection: Optional[dict] = None,
                judge: bool = True) -> dict:
    """Add the model a link names to the discovery list, or point to its row.

    ``{status: "added" | "listed", catalog_id, display_name, shown, why,
    message}`` — ``shown`` False with ``why`` when the row exists but the page
    does not list it here. Raises :class:`AddFailed`. ``run`` (a
    feeds.FeedRun) and ``detection`` are the test seams; ``judge`` False skips
    the chain and judgement passes."""
    from . import catalog
    from .feeds import HF_API, HF_EXPAND, FeedRun

    repo = parse_link(link)
    if db is None:
        from okuro.db import get_db

        db = get_db()
    row = _row(db, f"huggingface:{repo}")
    if row is not None:
        return _listed(row)

    if detection is None:
        from .edition import effective_detection

        try:
            from okuro.capability import capabilities

            detection = effective_detection(capabilities())
        except Exception:  # noqa: BLE001 — no GPU read: the fit says so
            detection = {"gpus": []}
    run = run or FeedRun(detection=detection)

    status, body, _h = run.fetch(SOURCE, f"{HF_API}/{repo}", {"expand": list(HF_EXPAND)},
                                 headers=run.auth("hf"), memo=False)
    if status in (401, 404):
        raise AddFailed("not_found", f"Hugging Face has no model {repo}. Check the link.")
    try:
        data = json.loads(body) if status == 200 else None
    except (ValueError, TypeError):
        data = None
    if not isinstance(data, dict):
        raise AddFailed("source", "Hugging Face did not answer — try again in a minute.")
    repo = str(data.get("id") or data.get("modelId") or repo)
    cid = f"huggingface:{repo}"
    row = _row(db, cid)
    if row is not None:
        return _listed(row)

    from .identity import fetch_manifest

    manifest = fetch_manifest(cid, get_json=run.json_getter(SOURCE))
    if manifest is None or not manifest.ok:
        raise AddFailed("source", "Hugging Face did not list this model's files — try "
                        "again in a minute.")
    if data.get("gated") and _gated(run, repo, manifest):
        raise AddFailed("gated", f"{repo} needs your OK on Hugging Face: open its page, "
                        "accept the terms with the account okuro uses, then add it again.",
                        url=f"https://huggingface.co/{repo}")
    from .reconcile import save_manifest

    save_manifest(db, manifest)

    # the feeds' own path from here: classify, suggest, lineage + fit, publish
    _templates(run)
    run.hf_records[cid] = data
    from .suggest import build_suggestion, enrich, installed_by_modality, publish

    entry = catalog.from_hf_model(data, **run.classify_kw())
    s = build_suggestion(entry, run.detection, {
        "rationale": catalog.derive_purpose_summary(entry),
        "use_case": entry.task.replace("-", " "),
        "caveats": "auto-summary (added by its link, never sent to a language model)",
        "researched": False})
    s.category = CATEGORY
    enrich(s, entry, installed_by_modality())
    publish([s])
    try:
        run.model_tree(entry)            # its quantized children, as a tree category reads
    except Exception as exc:  # noqa: BLE001 — data only
        log.debug("model tree of %s unread: %s", cid, exc)
    if judge:
        from .chains import refresh_discovery_chains
        from .judgement import judge_discoveries

        refresh_discovery_chains(db=db, catalog_id=cid)
        # the owner added it himself: judged like every row, announced to nobody
        judge_discoveries(db=db, catalog_ids=[cid], notify=False, offers=False)
    row = _row(db, cid)
    if row is None:  # the upsert failed: say so instead of pointing nowhere
        raise AddFailed("source", "okuro could not store this model — try again.")
    where = _where(row)
    name = where["display_name"]
    return {"status": "added", **where,
            "message": (f"{name} is listed — Try it below." if where["shown"]
                        else f"{name} is listed, but not on this page here: {where['why']}.")}


def _listed(row: dict) -> dict:
    where = _where(row)
    name = where["display_name"]
    return {"status": "listed", **where,
            "message": (f"{name} is already listed." if where["shown"]
                        else f"{name} is already listed, but not on this page here: "
                             f"{where['why']}.")}


__all__ = ["AddFailed", "CATEGORY", "add_by_link", "parse_link"]
