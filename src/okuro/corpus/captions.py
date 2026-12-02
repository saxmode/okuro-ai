# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Corpus side of caption-then-embed — rewrite a page's ![](file)
#   references into captioned markdown, and materialize captions for a
#   NON-materializing folder corpus into okuro's own state dir (never the
#   user's folder). The captioning itself is okuro.vision.
# index: def image_refs | def apply_captions | def caption_folder | def caption_paths
#        | def estimate_folder
# AGENT_HEADER_END -->
"""Images in corpora become searchable text.

Two shapes, one seam (:mod:`okuro.vision`):

**A materialized page** (Confluence) — the adapter captions each attachment
the page embeds and :func:`apply_captions` rewrites ``![](diagram.png)`` into
``![<short caption>](diagram.png)`` followed by a ``> Image: <caption>``
block, so the description is chunked WITH the prose around the image.

**A folder indexed in place** (local_folder) — the user's files must never be
modified, so nothing can be written next to an image. Two existing mechanisms
were checked and neither fits:

* ``cortex/sidecar.py`` writes ``.okuro-index.yaml`` INTO each directory —
  a write into the user's folder, exactly what is forbidden.
* ``cortex/overlay.py`` indexes the DIFF of a git worktree against its base
  under ``<base>@<branch>`` — a branch-overlay mechanism, not a derived-text
  store, and it is never auto-created.

So captions are materialized where okuro keeps its own sync state:
``corpora/_state/<slug>/captions/<relative image path>.caption.md``, with
their ledger in ``corpora/_state/<slug>/.okuro-captions.json``. That
directory is indexed into cortex under the corpus's OWN project slug (no
second project row, so ``cortex_search(project=<slug>)`` finds prose and
captions together). Each caption file's frontmatter names the original image
path. Removing the corpus reclaims these docs and deletes the state dir; the
user's folder is never touched.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

CAPTIONS_SUBDIR = "captions"
CAPTION_MANIFEST = ".okuro-captions.json"
CAPTION_SUFFIX = ".caption.md"
#: Alt text is a short handle; the full caption goes in the ``> Image:`` block.
ALT_MAX_CHARS = 160

# The converter emits images with an EMPTY alt: ![](name). A name with a
# scheme is an external url (ri:url), not an attachment — left alone.
_IMAGE_REF = re.compile(r"!\[\]\(([^)\n]+)\)")


# --- markdown -------------------------------------------------------------------

def image_refs(markdown: str) -> list[str]:
    """Attachment names referenced as ``![](name)``, first occurrence order."""
    seen: list[str] = []
    for m in _IMAGE_REF.finditer(markdown or ""):
        name = m.group(1).strip()
        if name and "://" not in name and name not in seen:
            seen.append(name)
    return seen


def _alt(caption: str) -> str:
    line = re.sub(r"\s+", " ", caption).strip()
    line = line.replace("[", "(").replace("]", ")").replace("|", "/")
    if len(line) > ALT_MAX_CHARS:
        cut = line[:ALT_MAX_CHARS]
        line = (cut.rsplit(" ", 1)[0] if " " in cut else cut).rstrip(" ,;:") + "…"
    return line


def _block(caption: str) -> list[str]:
    lines = [ln.strip() for ln in caption.strip().splitlines() if ln.strip()]
    if not lines:
        return []
    return [f"> Image: {lines[0]}"] + [f"> {ln}" for ln in lines[1:]]


def apply_captions(markdown: str, captions: dict[str, str]) -> str:
    """Rewrite ``![](name)`` for every captioned name.

    Each image gets its short caption as alt text and the full caption as a
    ``> Image:`` block on the lines after it. Inside a markdown table a block
    would break the row, so a table row's blocks are held until the table ends.
    """
    if not captions:
        return markdown
    out: list[str] = []
    held: list[str] = []
    for line in markdown.split("\n"):
        in_table = line.lstrip().startswith("|")
        if held and not in_table:
            out.extend(["", *held, ""])
            held = []
        blocks: list[str] = []

        def sub(m: re.Match) -> str:
            name = m.group(1).strip()
            cap = captions.get(name)
            if not cap:
                return m.group(0)
            blocks.extend(_block(cap))
            return f"![{_alt(cap)}]({m.group(1)})"

        line = _IMAGE_REF.sub(sub, line)
        out.append(line)
        if blocks:
            if in_table:
                held.extend(blocks)
            else:
                out.extend(["", *blocks, ""])
    if held:
        out.extend(["", *held])
    text = "\n".join(out)
    return re.sub(r"\n{3,}", "\n\n", text)


# --- folder corpus: captions in okuro's state dir -------------------------------

def _read_manifest(state: Path) -> dict[str, dict]:
    f = state / CAPTION_MANIFEST
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return data.get("items", {}) if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write_manifest(state: Path, items: dict[str, dict]) -> None:
    tmp = state / f"{CAPTION_MANIFEST}.tmp"
    tmp.write_text(json.dumps({"version": 1, "items": items}, indent=2, ensure_ascii=False),
                   encoding="utf-8")
    tmp.replace(state / CAPTION_MANIFEST)


def _caption_doc(name: str, source: Path, sha: str, caption: str,
                 provider: Optional[str], model: Optional[str]) -> str:
    fm = ["---", f"title: {json.dumps(name, ensure_ascii=False)}",
          f"source_path: {json.dumps(str(source), ensure_ascii=False)}",
          f"source_url: {json.dumps(source.as_uri(), ensure_ascii=False)}",
          f"sha256: {json.dumps(sha)}", "kind: \"image-caption\""]
    if provider:
        fm.append(f"caption_provider: {json.dumps(provider)}")
    if model:
        fm.append(f"caption_model: {json.dumps(model)}")
    fm.append("---")
    body = "\n".join(_block(caption))
    return f"{chr(10).join(fm)}\n\n# {name}\n\n![{_alt(caption)}]({source.as_uri()})\n\n{body}\n"


def captions_root(state: Path) -> Path:
    return state / CAPTIONS_SUBDIR


def caption_paths(state: Path) -> list[str]:
    """Every caption file currently materialized for a corpus (for reclaim)."""
    root = captions_root(state)
    if not root.exists():
        return []
    return sorted(str(p) for p in root.rglob(f"*{CAPTION_SUFFIX}"))


def caption_folder(adapter, state: Path, run, force: bool = False) -> dict:
    """Caption the images of a folder corpus into ``state/captions``.

    Reads the user's images, writes ONLY under ``state``. An image whose
    version token (mtime:size) is unchanged and whose caption file exists is
    skipped without reading it; a deferred or failed one is retried on the
    next sync while captioning is on. Returns the change counts plus
    ``dropped`` (caption files deleted, for cortex reclaim).
    """
    root = captions_root(state)
    prev = _read_manifest(state)
    items: dict[str, dict] = {}
    added = updated = unchanged = removed = pending = 0
    dropped: list[str] = []

    for ref in adapter.enumerate_images():
        old = prev.get(ref.key)
        rel = f"{ref.key}{CAPTION_SUFFIX}"
        dest = root / rel
        same = old is not None and old.get("version") == ref.version and not force
        # Unchanged image: skip when it is captioned and nothing is owed, or
        # when this sync cannot caption (off, nothing can look, or a cloud plan
        # without the explicit opt-in). Retry when a caption is owed (pending,
        # or none yet) and this sync can caption.
        can = run.can_call
        retry = can and (old or {}).get("pending")
        if same and ((dest.exists() and not retry) or not can):
            if not can and (old.get("pending") or not dest.exists()):
                run.owe()             # still owed; reported, not silently skipped
            items[ref.key] = old
            unchanged += 1
            pending += 1 if old.get("pending") else 0
            continue
        source = adapter.root / ref.key
        try:
            data = source.read_bytes()
        except OSError as exc:
            log.warning("cannot read image %s: %s", source, exc)
            if old:
                items[ref.key] = old
            continue
        r = run.caption(data, filename=source.name)
        sha = r.sha256 or hashlib.sha256(data).hexdigest()
        entry = {"version": ref.version, "sha256": sha, "pending": r.pending}
        if r.caption:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(_caption_doc(source.name, source, sha, r.caption, r.provider, r.model),
                            encoding="utf-8")
            entry["rel_path"] = rel
            if old and old.get("rel_path"):
                updated += 1
            else:
                added += 1
        elif dest.exists() and old and old.get("sha256") != sha:
            # The image changed and the new one has no caption yet: the old
            # caption describes a picture that is gone, so it must not answer.
            dest.unlink()
            dropped.append(str(dest))
        elif dest.exists():
            entry["rel_path"] = rel
        pending += 1 if r.pending else 0
        items[ref.key] = entry

    for key, old in prev.items():
        if key in items:
            continue
        stale = root / f"{key}{CAPTION_SUFFIX}"
        if stale.exists():
            stale.unlink()
            dropped.append(str(stale))
        removed += 1

    if root.exists():
        for d in sorted((p for p in root.rglob("*") if p.is_dir()), key=lambda p: -len(p.parts)):
            try:
                next(d.iterdir())
            except StopIteration:
                d.rmdir()
            except OSError:
                pass
    _write_manifest(state, items)
    return {"added": added, "updated": updated, "unchanged": unchanged, "removed": removed,
            "pending": pending, "dropped": dropped}


def estimate_folder(adapter, state: Path, force: bool = False) -> list[Optional[str]]:
    """One sha256 per image a folder sync would caption — read from the ledger
    when the version is unchanged, hashed from the file (read-only) when not."""
    prev = _read_manifest(state)
    root = captions_root(state)
    out: list[Optional[str]] = []
    for ref in adapter.enumerate_images():
        old = prev.get(ref.key)
        if old and old.get("version") == ref.version and not force:
            if (root / f"{ref.key}{CAPTION_SUFFIX}").exists() and not old.get("pending"):
                continue          # unchanged and captioned: not touched by a sync
            out.append(old.get("sha256"))
            continue
        try:
            out.append(hashlib.sha256((adapter.root / ref.key).read_bytes()).hexdigest())
        except OSError:
            out.append(None)
    return out
