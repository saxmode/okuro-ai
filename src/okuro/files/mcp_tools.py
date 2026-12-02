# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: MCP surface of okuro.files — ingest a file into the brain, search
#   what files say (with page / slide / timestamp), list them, rebuild the
#   derived layers from the stored original.
# index: def get_tools | async def handle_tool (delegates to okuro.files.store,
#        okuro.files.versions and okuro.files.delete) | _ingest_summary
# AGENT_HEADER_END -->
"""``file_ingest`` is the upload (``supersedes`` = a new version); the rest
read, search, rename, repair, link, list or diff versions."""

from __future__ import annotations

import json

from mcp.types import TextContent, Tool


def _text(data) -> list[TextContent]:
    return [TextContent(type="text", text=data if isinstance(data, str)
                        else json.dumps(data, indent=2, default=str))]


def get_tools() -> list[Tool]:
    return [
        Tool(
            name="file_ingest",
            description=(
                "Upload a file into okuro's brain. The ORIGINAL bytes are kept forever in the "
                "content-addressed blob store (sha256) so a later embedder or extractor can re-read "
                "them; the text is extracted into units (page / slide / 2-minute speech window), "
                "stored as an evidence artifact and embedded for file_search. Reads: text/markdown, "
                "pdf, docx/odt, pptx/odp (speaker notes included), legacy doc/ppt via LibreOffice, "
                "audio and video (faster-whisper, local), images png/jpg/webp/gif (one unit: a "
                "caption — description, visible text, diagram arrows — from this computer's vision "
                "engine, else the cloud vision CLI; cached by image bytes). Same bytes + same "
                "project → returns the existing row (existed=true) unless force=true. COST GATE: "
                "pass estimate_captions=true FIRST when the path may hold images — it returns how "
                "many images would call a vision model and who runs them (local = GPU time, cloud "
                "= money), ingesting nothing. A real ingest reports the same estimate plus what it "
                "did under `captions`; new captions stop at the per-ingest cap (captions_deferred)."
            ),
            inputSchema={"type": "object", "properties": {
                "path": {"type": "string", "description": "Absolute path of a file, a .zip, or a FOLDER on this machine. A zip or folder becomes a container row; every readable member is ingested as a child."},
                "recursive": {"type": "boolean", "default": True, "description": "Folders only: descend into subfolders."},
                "project": {"type": "string", "description": "okuro project slug the knowledge belongs to."},
                "title": {"type": "string", "description": "Human title; defaults to the filename."},
                "claims": {"type": "boolean", "default": False,
                           "description": "Also run the LLM claim extractor into the knowledge graph (slow on long recordings)."},
                "force": {"type": "boolean", "default": False,
                          "description": "Re-read an already ingested file and replace its units, vectors and artifact."},
                "supersedes": {"type": "string",
                               "description": "File id this upload is a NEW VERSION of. The old version stays but leaves default list and search. Same project; not a zip or folder; must be the current version."},
                "caption_images": {"type": "boolean",
                                   "description": "Omit = auto: caption on this computer's vision engine only, never the cloud. true = explicit opt-in, also allows the cloud route when there is no local engine (the image LEAVES THE MACHINE and costs money). false = caption nothing (images land as failed rows; file_rebuild mode=reextract captions them later)."},
                "estimate_captions": {"type": "boolean", "default": False,
                                      "description": "Dry run: return the caption estimate {images, cached, to_caption, within_cap, over_cap, cap, where, provider, model, cost, cloud_allowed, leaves_machine, reason?} and ingest NOTHING. cloud_allowed reflects caption_images as passed."},
            }, "required": ["path"]},
        ),
        Tool(
            name="file_search",
            description=(
                "Semantic search over everything uploaded with file_ingest. Returns the best unit per "
                "file with its locator (page N / slide N / hh:mm:ss) and text, so the claim can be "
                "checked against the original. Falls back to a text scan when the embed service is down. "
                "Pass file_id to search INSIDE one file instead: every unit ranked, each hit "
                "{unit_idx, locator, similarity, exact, snippet} — read around it with file_read."
            ),
            inputSchema={"type": "object", "properties": {
                "query": {"type": "string"},
                "project": {"type": "string"},
                "limit": {"type": "integer", "default": 8},
                "file_id": {"type": "string", "description": "Search only this file's units (project is ignored)."},
            }, "required": ["query"]},
        ),
        Tool(
            name="file_read",
            description=(
                "Read one ingested file's text in reading order, a window of units at a time "
                "(a unit = a page, a slide, a 2-minute speech window, or a part of one). from = first "
                "0-based unit_idx (inclusive), to = first unit_idx NOT returned (exclusive); at most "
                "limit units per call (default 50, cap 500). Returns {file_id, total, start, end, next, "
                "units:[{unit_idx, locator, text}]} — call again with from=next until next is null. "
                "Use this instead of file_search to read a whole document."
            ),
            inputSchema={"type": "object", "properties": {
                "file_id": {"type": "string"},
                "from": {"type": "integer", "minimum": 0, "default": 0},
                "to": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 50},
            }, "required": ["file_id"]},
        ),
        Tool(
            name="file_claims_list",
            description=(
                "The knowledge-graph claims one ingested file stands for: subject, predicate, object, "
                "confidence, triple_id, and cites_file (false = the KG row cites an earlier version's "
                "artifact). count equals the file's claim_count. Read-only; file_rebuild mode=claims "
                "extracts claims for a file that has none."
            ),
            inputSchema={"type": "object", "properties": {
                "file_id": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 100},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
            }, "required": ["file_id"]},
        ),
        Tool(
            name="file_list",
            description=(
                "List ingested files — kind, status (ok|empty|failed), extractor, unit count, "
                "vector count, search_ready (every unit embedded), claim count, artifact id. Newest first."
            ),
            inputSchema={"type": "object", "properties": {
                "project": {"type": "string"},
                "kind": {"type": "string", "enum": ["text", "document", "slides", "audio", "video", "image"]},
                "limit": {"type": "integer", "default": 50},
                "parent_id": {"type": "string", "description": "Only the members of this container (zip / folder) row."},
                "include_versions": {"type": "boolean", "default": False,
                                     "description": "Also list versions that were replaced by a newer one."},
            }},
        ),
        Tool(
            name="file_rebuild",
            description=(
                "Rebuild a file's derived layers from the stored original. mode='reembed' (default) "
                "rewrites the vectors from the existing units — for a same-dimension embedder swap or "
                "after the embed service was down; file_id omitted = every file. mode='reextract' "
                "re-reads the original with today's extractors and replaces units, vectors and the "
                "evidence artifact (file_id required). mode='claims' runs the LLM claim extractor "
                "over the existing units into the knowledge graph — for a file uploaded without "
                "claims (file_id required; one LLM call, repeat-safe)."
            ),
            inputSchema={"type": "object", "properties": {
                "file_id": {"type": "string"},
                "mode": {"type": "string", "enum": ["reembed", "reextract", "claims"], "default": "reembed"},
                "claims": {"type": "boolean", "default": False},
                "caption_images": {"type": "boolean",
                                   "description": "reextract only — as file_ingest: omit = local engine only, true = also cloud, false = none."},
            }},
        ),
        Tool(
            name="file_rename",
            description="Give an ingested file a new title (3+ characters). Its evidence artifact takes the same title.",
            inputSchema={"type": "object", "properties": {
                "file_id": {"type": "string"},
                "title": {"type": "string"},
            }, "required": ["file_id", "title"]},
        ),
        Tool(
            name="file_versions",
            description="All versions of a file, oldest first: version number, id, current or replaced, unit and claim counts.",
            inputSchema={"type": "object", "properties": {
                "file_id": {"type": "string", "description": "Any version's id."},
            }, "required": ["file_id"]},
        ),
        Tool(
            name="file_link_version",
            description=(
                "Make an already ingested file the new version of another (the answer to an "
                "ingest's version_candidate). Nothing is re-read. Same project; the older file must "
                "be current; the newer one must have no versions and must have been read (status ok)."
            ),
            inputSchema={"type": "object", "properties": {
                "file_id": {"type": "string", "description": "The newer file."},
                "supersedes": {"type": "string", "description": "The older file it replaces."},
            }, "required": ["file_id", "supersedes"]},
        ),
        Tool(
            name="file_delete",
            description=(
                "DELETE an ingested file for good — only on the owner's explicit word. Removes its "
                "units, vectors, claim links, shelf rows, provenance and evidence artifact; KG triples "
                "citing it are re-pointed at another file that claims them or invalidated; corpus links "
                "become removed (a sync does not fetch the same version back); the original blob goes "
                "only when no other file, trace or unfinished job names those bytes. confirm=true is "
                "required; dry_run=true lists what would go and changes nothing. A zip/folder with "
                "members needs cascade=true; a version a newer one replaces needs lineage=true "
                "(deletes every version)."
            ),
            inputSchema={"type": "object", "properties": {
                "file_id": {"type": "string"},
                "confirm": {"type": "boolean", "default": False,
                            "description": "Must be true to delete. The owner confirmed it."},
                "dry_run": {"type": "boolean", "default": False},
                "cascade": {"type": "boolean", "default": False,
                            "description": "Also delete a container's members."},
                "lineage": {"type": "boolean", "default": False,
                            "description": "Delete every version of the file."},
            }, "required": ["file_id"]},
        ),
        Tool(
            name="file_diff",
            description=(
                "What changed between two versions of a file: units (page / slide / passage) added, "
                "removed and changed (with a short text diff), and claims added and removed. "
                "Read-only — the knowledge graph is not changed."
            ),
            inputSchema={"type": "object", "properties": {
                "file_id": {"type": "string", "description": "The newer version."},
                "against": {"type": "string", "description": "The older version. Default: the version file_id replaced."},
            }, "required": ["file_id"]},
        ),
    ]


async def handle_tool(name: str, arguments: dict) -> list[TextContent]:
    from okuro.files import store

    a = arguments or {}
    try:
        if name == "file_ingest":
            if a.get("estimate_captions"):
                return _text({"estimate": store.estimate_captions(
                    a["path"], recursive=bool(a.get("recursive", True)),
                    caption_images=a.get("caption_images"))})
            kw = {"supersedes": a["supersedes"]} if a.get("supersedes") else {}
            row = store.ingest_file(a["path"], project=a.get("project"), title=a.get("title"),
                                    claims=bool(a.get("claims")), force=bool(a.get("force")),
                                    recursive=bool(a.get("recursive", True)),
                                    caption_images=a.get("caption_images"), **kw)
            return _text(_ingest_summary(row))
        if name == "file_search":
            if a.get("file_id"):
                return _text(store.search_in_file(a["file_id"], a["query"], int(a.get("limit") or 20)))
            return _text(store.search_files(a["query"], project=a.get("project"),
                                            limit=int(a.get("limit") or 8)))
        if name == "file_read":
            return _text(store.read_units(a["file_id"], int(a.get("from") or 0),
                                          a.get("to"), a.get("limit")))
        if name == "file_claims_list":
            return _text(store.list_claims(a["file_id"], int(a.get("limit") or 100),
                                           int(a.get("offset") or 0)))
        if name == "file_list":
            rows = store.list_files(project=a.get("project"), limit=int(a.get("limit") or 50),
                                    kind=a.get("kind"), parent_id=a.get("parent_id"),
                                    include_versions=bool(a.get("include_versions")))
            return _text([{k: r.get(k) for k in ("id", "title", "filename", "kind", "status",
                                                  "extractor", "project", "artifact_id", "parent_id",
                                                  "unit_count", "vector_count", "search_ready",
                                                  "claim_count", "child_count", "version",
                                                  "superseded_by", "created_at")}
                          for r in rows])
        if name == "file_rebuild":
            mode = a.get("mode") or "reembed"
            if mode in ("reextract", "claims") and not a.get("file_id"):
                raise ValueError(f"{mode} needs file_id")
            if mode == "reextract":
                return _text(_ingest_summary(store.reextract(
                    a["file_id"], claims=bool(a.get("claims")),
                    caption_images=a.get("caption_images"))))
            if mode == "claims":
                return _text(_ingest_summary(store.extract_claims(a["file_id"])))
            return _text(store.reembed(a.get("file_id")))
        if name == "file_rename":
            return _text(_ingest_summary(store.rename_file(a["file_id"], a.get("title") or "")))
        if name == "file_versions":
            return _text([{k: r.get(k) for k in ("version", "id", "title", "filename", "is_current",
                                                  "superseded_by", "status", "unit_count",
                                                  "claim_count", "created_at")}
                          for r in store.list_versions(a["file_id"])])
        if name == "file_link_version":
            return _text(_ingest_summary(store.link_version(a["file_id"], a["supersedes"])))
        if name == "file_delete":
            from okuro.files.delete import delete_file
            if not a.get("dry_run") and a.get("confirm") is not True:
                raise ValueError("deleting a file cannot be undone — pass confirm=true once the "
                                 "owner said so (or dry_run=true to see what would go)")
            return _text(delete_file(a["file_id"], cascade=bool(a.get("cascade")),
                                     lineage=bool(a.get("lineage")), dry_run=bool(a.get("dry_run"))))
        if name == "file_diff":
            from okuro.files.versions import diff_versions
            if a.get("against"):
                return _text(diff_versions(a["against"], a["file_id"]))
            return _text(diff_versions(a["file_id"]))
    except (ValueError, KeyError, FileNotFoundError, store.ExtractError) as exc:
        return _text({"error": str(exc)})
    return _text({"error": f"unknown tool {name}"})


def _ingest_summary(row: dict) -> dict:
    keys = ("id", "title", "filename", "kind", "status", "error", "extractor", "extract_meta",
            "artifact_id", "project", "parent_id", "sha256", "existed", "units", "vectors",
            "unit_count", "vector_count", "search_ready", "claim_count", "claims_added", "claims",
            "version", "supersedes_id", "version_candidate", "kept_current", "version_error",
            "captions")
    out = {k: row.get(k) for k in keys if k in row}
    if row.get("children") is not None:
        out["children"] = [_ingest_summary(c) | {"member": c.get("member")} for c in row["children"]]
    return out
