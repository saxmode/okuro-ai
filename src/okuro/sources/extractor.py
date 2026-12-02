# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: One transcribed item in, one research-ready action out — through the
#          okuro bridge (Gemini via agy by default), with a deterministic URL
#          trust gate. Ported from the external scanner's action extractor.
# index: VERBS | PROVIDER / CAPABILITY | def verify_url | def build_prompt |
#        def parse | def normalize | def extract | class ExtractUnavailable | class ExtractDeferred
# AGENT_HEADER_END -->
"""Action extraction for okuro sources.

What survives from the scanner, deliberately:

* the honesty cap — an unverified or speculative subject never scores above 4;
* the URL TRUST GATE — the model's claim that a URL is real is not trusted;
  every canonical URL is fetched and dropped unless it answers 2xx/3xx;
* catch-all links come only from the input text, never the model's free list.

What changed: the call goes through ``okuro.bridge.invoke`` (usage attributed,
quota-tracked, provider swappable) instead of a direct google-genai client
with a key in an env file. Measured 2026-10-04: agy (gemini-3.8-flash-low,
tool=True) answered a web-lookup question correctly in 35 s; whether it
actually searched is the model's own claim and unproven — which is exactly why
the trust gate stays deterministic.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional

log = logging.getLogger(__name__)

VERBS = ("build_demo", "test_local", "read_deep", "checkout", "watch_full", "follow")
PROVIDER = "antigravity"
CAPABILITY = "fast-draft"
TIMEOUT_S = 240
MAX_TRANSCRIPT_CHARS = 8000
_URL_RE = re.compile(r"https?://[^\s)\"'<>]+", re.IGNORECASE)


class ExtractUnavailable(RuntimeError):
    """The bridge call failed — retry later; distinct from 'nothing worth acting on'."""


class ExtractDeferred(ExtractUnavailable):
    """The bridge spend guard refused the call (okuro.bridge.spend_guard): the
    run's bound, not a dead bridge — the item is deferred, never failed."""


def verify_url(url: Optional[str]) -> bool:
    """True iff the URL resolves (2xx/3xx). Some hosts reject HEAD → ranged GET."""
    if not url or not isinstance(url, str) or not url.lower().startswith(("http://", "https://")):
        return False
    try:
        import requests

        r = requests.head(url, allow_redirects=True, timeout=10)
        if r.status_code >= 400:
            r = requests.get(url, allow_redirects=True, timeout=10,
                             headers={"Range": "bytes=0-2048"}, stream=True)
        return 200 <= r.status_code < 400
    except Exception:  # noqa: BLE001
        return False


def build_prompt(*, platform: str, author: str, title: str, transcript: str) -> str:
    return f"""You are a research-action extractor with web search. A user follows or saved this {platform} post because they track AI tools and developments. Identify the specific tool/library/model/paper/product the creator talks about, SEARCH THE WEB to confirm it, and produce ONE research-ready next action.

POST
creator: @{author}
title/caption: {title}
transcript: {transcript}

STEP 1 — IDENTIFY the named subject (tool, library, model, product, paper — or, only if none, the creator).
STEP 2 — SEARCH to CONFIRM IT EXISTS. "exists": true ONLY with concrete evidence (official page, repo, docs, news, store listing). Speculation, predictions, jokes, unreleased things you cannot find → "exists": false, "is_speculative": true.
STEP 3 — For an existing subject return the OFFICIAL homepage, code repo (GitHub/HuggingFace) and docs. Return a URL ONLY if it appeared in your search results for this exact subject. Never guess or complete a URL. Unsure → null.
STEP 4 — research_query: the exact question a deep-research agent should answer before adopting it.

verb — exactly one of: build_demo (code to install and run) | test_local (model weights to pull) | read_deep (paper/blog) | checkout (product/site to inspect once) | watch_full (series) | follow (creator worth tracking, no artifact; pure lifestyle content is NOT worth anything — score it low)
title — imperative, names the subject, never generic
what_it_is — 1-2 factual sentences from your search, no hype; if exists=false say it could not be verified
topic — short kebab-case subject tag
confidence — 0.0-1.0 that the subject is real and correctly identified
importance_score — 1-10. 9-10 only for a verified breakthrough/release. Unverified/speculative ≤ 4. Lifestyle/non-AI 1-3.

Return JSON only, no fences:
{{"verb": "...", "title": "...", "tool_name": "...", "topic": "...", "exists": true, "is_speculative": false, "confidence": 0.0, "official_url": null, "repo_url": null, "docs_url": null, "what_it_is": "...", "brief": "...", "research_query": "...", "importance_score": 5}}"""


def parse(text: str) -> Optional[dict]:
    """First balanced JSON object in the reply, tolerant of fences and prose."""
    s = (text or "").strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s)
    depth, start = 0, -1
    for i, ch in enumerate(s):
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth:
            depth -= 1
            if depth == 0 and start >= 0:
                try:
                    return json.loads(s[start:i + 1])
                except json.JSONDecodeError:
                    return None
    return None


def _url(v: Any) -> Optional[str]:
    if not isinstance(v, str):
        return None
    v = v.strip().rstrip(".,);")
    return v if v.lower().startswith(("http://", "https://")) else None


def normalize(obj: dict) -> Optional[dict]:
    title = str(obj.get("title") or "").strip()
    if not title:
        return None
    verb = str(obj.get("verb") or "").strip().lower()
    if verb not in VERBS:
        verb = "read_deep"
    try:
        score = max(1, min(10, int(obj.get("importance_score"))))
    except (TypeError, ValueError):
        score = 5
    try:
        confidence = max(0.0, min(1.0, float(obj.get("confidence", 0.5))))
    except (TypeError, ValueError):
        confidence = 0.5
    exists = bool(obj.get("exists", True))
    speculative = bool(obj.get("is_speculative", False))
    if not exists or speculative:
        score = min(score, 4)   # honesty cap
    return {
        "verb": verb, "title": title[:160],
        "tool_name": (str(obj.get("tool_name") or "").strip() or None),
        "topic": (str(obj.get("topic") or "").strip()[:60] or None),
        "exists": exists, "is_speculative": speculative, "confidence": confidence,
        "official_url": _url(obj.get("official_url")), "repo_url": _url(obj.get("repo_url")),
        "docs_url": _url(obj.get("docs_url")),
        "what_it_is": (str(obj.get("what_it_is") or "").strip() or None),
        "brief": (str(obj.get("brief") or "").strip() or None),
        "research_query": (str(obj.get("research_query") or "").strip() or None),
        "importance_score": score, "links": [],
    }


def extract(*, platform: str, author: Optional[str], title: Optional[str], transcript: str,
            invoke=None, check_url=verify_url) -> Optional[dict]:
    """Return the normalised action, None when the reply is unusable, or raise
    :class:`ExtractUnavailable` when the bridge itself failed."""
    if invoke is None:
        from okuro.bridge.invoke import invoke as _invoke

        invoke = _invoke
    prompt = build_prompt(platform=platform, author=author or "unknown", title=title or "",
                          transcript=(transcript or "")[:MAX_TRANSCRIPT_CHARS])
    r = invoke(prompt=prompt, provider=PROVIDER, capability=CAPABILITY, tool=True,
               timeout=TIMEOUT_S, system_prompt="You return JSON only.")
    from okuro.bridge import spend_guard

    if spend_guard.refused(r):
        raise ExtractDeferred(r.get("error") or "background spend guard")
    if not r.get("success"):
        raise ExtractUnavailable(r.get("error") or "bridge invoke failed")
    obj = parse(r.get("output") or "")
    action = normalize(obj) if obj else None
    if action is None:
        log.warning("sources extractor: unusable reply: %s", (r.get("output") or "")[:200])
        return None

    for field in ("official_url", "repo_url", "docs_url"):
        if action[field] and not check_url(action[field]):
            action[field] = None
    canonical = {action["official_url"], action["repo_url"], action["docs_url"]}
    found = {u.rstrip(".,);") for u in _URL_RE.findall(f"{title or ''}\n{transcript or ''}")[:8]}
    action["links"] = sorted(u for u in found if u not in canonical and check_url(u))
    action["model"] = r.get("model")
    return action


__all__ = ["extract", "ExtractUnavailable", "verify_url", "normalize", "parse", "VERBS"]
