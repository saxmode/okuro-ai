# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: MCP surface of library discover — find open-licence books,
#   textbooks, papers and standards for a project, list the candidates,
#   pull one into the file library (or attach the owner's download of one
#   the source refused), tune the search intents, and schedule
#   watches that brief (or ingest) new releases.
# index: def get_tools | async def handle_tool (delegates to okuro.library.discover)
# AGENT_HEADER_END -->
"""Nine tools over okuro.library.discover."""

from __future__ import annotations

import json

from mcp.types import TextContent, Tool

_SOURCES = {"type": "array", "items": {"type": "string",
            "enum": ["doab", "oapen", "arxiv", "openstax", "otl", "rfc", "openalex"]},
            "description": "Only these sources; omit for every enabled one."}
_CHANNELS = {"type": "array", "items": {"type": "string", "enum": ["work", "interest"]},
             "description": "Intent channels to search: work (gap-map needs), interest (profile, "
                            "roles, thoughts, followed sources). Omit for both."}


def _text(data) -> list[TextContent]:
    return [TextContent(type="text", text=data if isinstance(data, str)
                        else json.dumps(data, indent=2, default=str))]


def get_tools() -> list[Tool]:
    return [
        Tool(
            name="library_discover",
            description=(
                "Search open-licence sources (DOAB, OAPEN, arXiv, OpenStax, Open Textbook Library, "
                "IETF RFCs, OpenAlex) for works matching a project's search intents (channel work = "
                "gap-map needs; interest = profile expertise, roles, thoughts, followed sources; 1 LLM "
                "call when the intents are stale, 0 when cached). Only CC / public-domain / IETF / arXiv "
                "licences pass. Every candidate is checked in OpenAlex (venue, citations, retraction) "
                "and tiered reviewed | preprint | unknown | retracted. Stores scored candidates "
                "(relevance · novelty · authority, with a why); downloads nothing. Returns intents, "
                "candidates (those passing library.quality.min_tier, default reviewed), groups by tier, "
                "tier_counts, quality (OpenAlex calls/credits), dropped counts, llm_calls, estimate, "
                "per-source errors."
            ),
            inputSchema={"type": "object", "properties": {
                "project": {"type": "string", "description": "okuro project slug."},
                "sources": _SOURCES,
                "channels": _CHANNELS,
                "refresh_intents": {"type": "boolean", "default": False,
                                    "description": "Rebuild the intents now (1 LLM call)."},
                "limit_per_intent": {"type": "integer", "default": 10},
                "estimate_only": {"type": "boolean", "default": False,
                                  "description": "Return the cost estimate only — no network, no LLM."},
            }, "required": ["project"]},
        ),
        Tool(
            name="library_discover_candidates",
            description=("Stored discover candidates of a project, best first: title, source, licence, "
                         "score, scores, why, tier + quality (venue, citations, retraction), status "
                         "(new|ingested|dismissed|failed), file_id. tier: omit = the quality gate "
                         "(default reviewed), 'all' = every tier but retracted, or a comma list. No network."),
            inputSchema={"type": "object", "properties": {
                "project": {"type": "string"},
                "status": {"type": "string", "enum": ["new", "ingested", "dismissed", "failed"]},
                "tier": {"type": "string", "description": "reviewed | preprint | unknown | retracted | all, "
                                                          "or a comma list"},
                "limit": {"type": "integer", "default": 50},
            }, "required": ["project"]},
        ),
        Tool(
            name="library_enrich",
            description=("Re-check a project's STORED discover candidates in OpenAlex (venue, citations, "
                         "retraction, published version) and re-tier + rescore them. No search, no LLM: "
                         "ceil(n/50) DOI batches (1 OpenAlex credit each) plus at most "
                         "library.quality.max_title_lookups title searches (10 credits each); a quality "
                         "younger than 7 days is reused unless force=true. Returns OpenAlex calls/credits/"
                         "budget left, tier_counts and the 5 best new reviewed candidates."),
            inputSchema={"type": "object", "properties": {
                "project": {"type": "string"},
                "force": {"type": "boolean", "default": False},
            }, "required": ["project"]},
        ),
        Tool(
            name="library_fetch",
            description=("Download one discover candidate (≤200 MB, open licence only) and ingest it into "
                         "the file library (file_ingest pipeline) with its source + licence recorded. "
                         "dismiss=true marks it dismissed instead. A landing page or a refused download "
                         "fails with the link to open by hand."),
            inputSchema={"type": "object", "properties": {
                "candidate_id": {"type": "string", "description": "Candidate id (or source:source_id)."},
                "project": {"type": "string"},
                "claims": {"type": "boolean", "default": False,
                           "description": "Also extract KG claims (1 LLM call)."},
                "dismiss": {"type": "boolean", "default": False},
            }, "required": ["candidate_id", "project"]},
        ),
        Tool(
            name="library_attach",
            description=("Attach a file on this host to a discover candidate whose download the source "
                         "refused (library_fetch failed with an attach_hint: HTTP 403, a landing page, no "
                         "file listed) — e.g. the PDF the owner downloaded in a browser. Ingested like "
                         "library_fetch with the candidate's source + licence (licence_source=candidate, "
                         "how=attach). Refuses a dismissed candidate, files over library.attach_max_bytes "
                         "(200 MB), kinds okuro cannot read, a saved web page. An ingested candidate "
                         "answers its file with existed=true."),
            inputSchema={"type": "object", "properties": {
                "candidate_id": {"type": "string", "description": "Candidate id (or source:source_id)."},
                "path": {"type": "string", "description": "Absolute path of the downloaded file on this host."},
                "project": {"type": "string"},
                "claims": {"type": "boolean", "default": False,
                           "description": "Also extract KG claims (1 LLM call)."},
            }, "required": ["candidate_id", "path"]},
        ),
        Tool(
            name="library_intents",
            description=("The project's search intents (topic, keywords, must/exclude terms, vocab codes, "
                         "kinds, recency, origin, rationale). Pass intent_id + patch to edit one "
                         "(keywords, must_terms, exclude_terms, enabled …); an edited intent survives "
                         "rebuilds. rebuild=true rebuilds now (1 LLM call)."),
            inputSchema={"type": "object", "properties": {
                "project": {"type": "string"},
                "intent_id": {"type": "string"},
                "patch": {"type": "object"},
                "rebuild": {"type": "boolean", "default": False},
            }, "required": ["project"]},
        ),
        Tool(
            name="library_watch_add",
            description=("Schedule discover for a project. mode=suggest (default) briefs new matches to the "
                         "inbox (one signal + a report), downloads nothing; mode=auto also ingests the top "
                         "matches (score ≥ 0.60) within max_items / max_mb. cron default Mondays 06:00."),
            inputSchema={"type": "object", "properties": {
                "project": {"type": "string"},
                "cron": {"type": "string", "default": "0 6 * * 1"},
                "mode": {"type": "string", "enum": ["suggest", "auto"], "default": "suggest"},
                "sources": _SOURCES,
                "max_items": {"type": "integer", "default": 5},
                "max_mb": {"type": "integer", "default": 300},
            }, "required": ["project"]},
        ),
        Tool(
            name="library_watch_list",
            description="Library watches (all, or one project's): cron, mode, caps, last run and its summary.",
            inputSchema={"type": "object", "properties": {"project": {"type": "string"}}},
        ),
        Tool(
            name="library_watch_run",
            description=("Run one library watch now (network; may make 1 LLM call for stale intents). "
                         "remove=true deletes the watch instead."),
            inputSchema={"type": "object", "properties": {
                "watch_id": {"type": "string"},
                "remove": {"type": "boolean", "default": False},
            }, "required": ["watch_id"]},
        ),
    ]


async def handle_tool(name: str, arguments: dict) -> list[TextContent]:
    from okuro.library.discover import intents, run, store, watch

    a = arguments or {}
    try:
        if name == "library_discover":
            kw = {"sources": a.get("sources") or None, "channels": a.get("channels") or None,
                  "limit_per_intent": int(a.get("limit_per_intent") or 10)}
            if a.get("estimate_only"):
                return _text(run.estimate_discover(a["project"], refresh_intents=bool(a.get("refresh_intents")), **kw))
            return _text(run.discover(a["project"], refresh_intents=bool(a.get("refresh_intents")), **kw))
        if name == "library_discover_candidates":
            from okuro.library.discover import quality

            tiers = quality.parse_tiers(a.get("tier"))
            return _text({"candidates": store.list_candidates(a["project"], a.get("status") or None,
                                                              limit=int(a.get("limit") or 50), tiers=tiers),
                          "tier_counts": store.tier_counts(a["project"], a.get("status") or None),
                          "tiers": tiers})
        if name == "library_enrich":
            return _text(run.enrich_project(a["project"], force=bool(a.get("force"))))
        if name == "library_fetch":
            if a.get("dismiss"):
                return _text(run.dismiss(a["candidate_id"], project=a.get("project")))
            return _text(run.fetch_and_ingest(a["candidate_id"], project=a.get("project"),
                                              claims=bool(a.get("claims"))))
        if name == "library_attach":
            return _text(run.attach_path(a["candidate_id"], a["path"], project=a.get("project") or None,
                                         claims=bool(a.get("claims"))))
        if name == "library_intents":
            if a.get("intent_id"):
                return _text(intents.update_intent(a["intent_id"], a.get("patch") or {}))
            if a.get("rebuild"):
                return _text({"intents": intents.build_intents(a["project"], refresh=True)})
            return _text({"intents": store.list_intents(a["project"])})
        if name == "library_watch_add":
            return _text(watch.watch_add(a["project"], cron=a.get("cron") or "0 6 * * 1",
                                         mode=a.get("mode") or "suggest", sources=a.get("sources") or None,
                                         max_items=int(a.get("max_items") or 5),
                                         max_mb=int(a.get("max_mb") or 300)))
        if name == "library_watch_list":
            return _text({"watches": watch.watch_list(a.get("project") or None)})
        if name == "library_watch_run":
            if a.get("remove"):
                return _text({"removed": watch.watch_remove(a["watch_id"])})
            return _text(watch.watch_run(a["watch_id"]))
    except (ValueError, KeyError, RuntimeError) as exc:
        hint = getattr(exc, "attach_hint", None)  # a refused download: attach it instead
        return _text({"error": str(exc), "attach_hint": hint} if hint else {"error": str(exc)})
    return _text({"error": f"unknown tool {name}"})
