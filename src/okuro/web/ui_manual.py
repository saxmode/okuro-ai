# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro's MANUAL OF ITS OWN APP — loads ui_manual.json (pages, sections,
#   controls, how-tos) and answers ui_manual(query): the best pages, controls
#   and how-tos with their route and the ui_point target that goes there.
# index:
#   MANUAL_PATH / load
#   targets / page_line (the view block's one-line purpose)
#   tokens / _Doc / _index
#   def search
#   def answer (the MCP tool's result)
#   GUIDES: step_text / howto / guide_plan (ui_guide's plan from a how-to)
# AGENT_HEADER_END -->
"""What okuro knows about its own UI — so "where / how do I … in okuro" is a
lookup, not a code search.

MEASURED REASON (chat session d0628962, 2026-11-07): asked "find me the page
where I can check the planned model onboarding tasks", okuro made ~10 calls
over the frontend SOURCE (cortex_search, cortex_read_section, refused greps)
and answered in prose, unable to point. The class: okuro had no model of its
own app. This is that model.

ONE FILE, TWO READERS. ``ui_manual.json`` beside this module is read here (the
MCP tool, ui_point's target check, the view block's purpose line) AND by the
web (``shell/chat/manual.ts``: where a ``ui:`` control or a ``page:`` lives, so
ui_point can open it). It ships in the wheel because it sits in the Python
package, not in the frontend tree the wheel excludes.

IT CANNOT DRIFT FROM THE CODE. Facts that live in code are checked against the
code by tests that fail on any gap or stale name:
  * ``shell/tests/ui-manual.test.ts`` — every IA leaf and every section in
    ``views/sections.ts`` has an entry with the shell's own title and route;
    every ``ui:`` target a page registers (``useCopresenceTarget`` /
    ``coTargetRef``) has a control entry with the page's own label, and every
    entry names a target that is still registered; every item kind is one of
    ``CO_KINDS``.
  * ``tests/web/test_ui_manual.py`` — the schema, the search measured against a
    fixed question set, and every how-to's page and control exist.
The words (purpose, how-tos, synonyms) are hand-written from the live pages.

RANKING. Lexical: BM25 over each entry's title, its synonyms ("words") and its
text, with a light stemmer and a stop list for the question frame ("where do I
find …"). Measured on the question set in the test; no embedding needed.
"""

from __future__ import annotations

import json
import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

MANUAL_PATH = Path(__file__).with_name("ui_manual.json")

#: How many hits an answer carries — small on purpose (the model reads it).
MAX_HITS = 4
#: Hard cap on one answer, in characters of JSON.
MAX_ANSWER_CHARS = 2400


@lru_cache(maxsize=1)
def load() -> dict[str, Any]:
    """The manual, parsed once per process."""
    return json.loads(MANUAL_PATH.read_text(encoding="utf-8"))


# ── addresses ──────────────────────────────────────────────────────────


def _pages() -> dict[str, dict[str, Any]]:
    """page or section id -> {title, trail, route, purpose, page}."""
    out: dict[str, dict[str, Any]] = {}
    topics = load().get("topics", {})
    for p in load()["pages"]:
        trail = " › ".join(x for x in (topics.get(p["id"].split(".")[0]), p["title"]) if x)
        out[p["id"]] = {"title": p["title"], "trail": trail, "route": p.get("route"),
                        "purpose": p["purpose"], "page": p}
        secs = p.get("sections") or []
        for s in secs:
            sid = f'{p["id"]}.{s["id"]}'
            out[sid] = {
                "title": s["title"],
                "trail": trail + (f' › {s["title"]}' if len(secs) > 1 else ""),
                "route": s.get("route", p.get("route")),
                "purpose": s.get("purpose") or p["purpose"],
                "page": p,
                "section": s,
            }
    return out


def page_target(page_id: str) -> Optional[str]:
    """The ui_point target that lands on a page (its title), or None."""
    return f"page:{page_id}" if page_id in _pages() and _pages()[page_id]["route"] else None


def known_target(target: str) -> bool:
    """A ``ui:`` control or a ``page:`` the manual knows (ui_point's check)."""
    kind, _, rest = target.partition(":")
    if kind == "ui":
        return any(c["id"] == target for c in load()["controls"])
    if kind == "page":
        return rest in _pages()
    return False


def page_line(topic: Optional[str], leaf: Optional[str], view: Optional[str],
              detail: Optional[str] = None) -> Optional[str]:
    """One line for the view block: what the page the user is on is FOR
    ("explain the page in 3 seconds" without a lookup). With an item open
    (``detail``, the path's id) the leaf's purpose, not its list section's."""
    if not topic or not leaf:
        return None
    pages = _pages()
    hit = pages.get(f"{topic}.{leaf}.{view}") if view and not detail else None
    base = pages.get(f"{topic}.{leaf}")
    if not base:
        return None
    if hit and hit.get("section") and len(base["page"].get("sections") or []) > 1:
        names = " · ".join(s["title"] for s in base["page"]["sections"])
        return f"{hit['purpose']} (sections: {names})"
    return base["purpose"]


# ── the index ──────────────────────────────────────────────────────────

_STOP = frozenset(
    """a an the and or of to in on at for with from by is are be it its this that these those
    i me my mine you your we our they them can could would should will do does did done how
    where what which who when why there here please want wanted need needs find show see
    look looking check get go going take bring open let tell okuro okuros app page pages
    screen thing things some any one list lists just also into about up out place spot
    another other more""".split()
)

_SYNONYMS: dict[str, tuple[str, ...]] = {
    # the words people use for okuro's own nouns
    "todo": ("todo",), "to-do": ("todo",), "todos": ("todo",),
    "llm": ("model",), "llms": ("model",), "ai": ("model",),
    "chatbot": ("chat",), "assistant": ("chat",), "conversation": ("chat",),
    "doc": ("document",), "docs": ("document",),
    "pdf": ("file", "document"), "upload": ("add", "file"), "uploads": ("add", "file"),
    "delete": ("remove",), "remove": ("delete",),
    "create": ("new", "add"), "make": ("new", "add"), "add": ("new",), "new": ("add",),
    "change": ("set",), "switch": ("change",), "pick": ("choose",), "choose": ("pick",),
    "gpus": ("gpu",), "vram": ("gpu",), "graphics": ("gpu",),
    "contact": ("person",), "contacts": ("person",), "people": ("person",),
}

_WORD = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def _stem(w: str) -> str:
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    for suf in ("ing", "ed", "es", "s"):
        if len(w) - len(suf) >= 3 and w.endswith(suf):
            if suf == "es" and not w.endswith(("ches", "shes", "sses", "xes")):
                continue
            return w[: -len(suf)]
    return w


def tokens(text: str, *, query: bool = False) -> list[str]:
    """Words of ``text``, stemmed; a query also drops its frame and gains synonyms."""
    out: list[str] = []
    for raw in _WORD.findall(text.lower()):
        parts = [raw, *raw.split("-")] if "-" in raw else [raw]
        for w in parts:
            if query and w in _STOP:
                continue
            out.append(_stem(w))
            if query:
                out.extend(_stem(s) for s in _SYNONYMS.get(w, ()))
    return out


class _Doc:
    __slots__ = ("kind", "id", "page_id", "terms", "length", "entry")

    def __init__(self, kind: str, id: str, page_id: str, fields: list[tuple[str, float]], entry: dict):
        self.kind, self.id, self.page_id, self.entry = kind, id, page_id, entry
        self.terms: dict[str, float] = {}
        for text, weight in fields:
            for t in tokens(text):
                self.terms[t] = self.terms.get(t, 0.0) + weight
        self.length = sum(self.terms.values()) or 1.0


#: Field weights: what an entry is CALLED and the words people use for it
#: outrank the sentences that describe it.
_W_TITLE, _W_WORDS, _W_TEXT, _W_PARENT = 3.0, 3.0, 1.0, 0.6


@lru_cache(maxsize=1)
def _index() -> tuple[list[_Doc], dict[str, float], float]:
    pages = _pages()
    docs: list[_Doc] = []
    for pid, p in pages.items():
        entry = p.get("section") or p["page"]
        parent = p["page"]["title"] if p.get("section") else ""
        if p.get("section") and len(p["page"].get("sections") or []) == 1:
            continue  # a one-section leaf IS its page
        docs.append(_Doc("page", pid, pid, [
            (p["title"], _W_TITLE),
            (" ".join(entry.get("words", [])), _W_WORDS),
            (p["purpose"], _W_TEXT),
            (parent + " " + " ".join(p["page"].get("words", []) if p.get("section") else []), _W_PARENT),
        ], entry))
    for c in load()["controls"]:
        on = pages.get(c["on"])
        docs.append(_Doc("control", c["id"], c["on"], [
            (c["label"], _W_TITLE),
            (" ".join(c.get("words", [])), _W_WORDS),
            (c["does"], _W_TEXT),
            (on["trail"] if on else "", _W_PARENT),
        ], c))
    for h in load()["howtos"]:
        docs.append(_Doc("howto", h["id"], h["on"], [
            (h["task"], _W_TITLE),
            (" ".join(h.get("words", [])), _W_WORDS),
            (" ".join(step_text(st) for st in h["steps"]), _W_TEXT),
        ], h))
    df: dict[str, float] = {}
    for d in docs:
        for t in d.terms:
            df[t] = df.get(t, 0.0) + 1.0
    avg = sum(d.length for d in docs) / max(1, len(docs))
    return docs, df, avg


def search(query: str, limit: int = MAX_HITS) -> list[tuple[float, str, str]]:
    """``[(score, kind, id)]``, best first — BM25 (k1 1.2, b 0.5)."""
    docs, df, avg = _index()
    q = tokens(query, query=True)
    if not q:
        return []
    n = len(docs)
    scored: list[tuple[float, str, str]] = []
    for d in docs:
        s = 0.0
        for t in set(q):
            tf = d.terms.get(t)
            if not tf:
                continue
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            s += idf * tf * 2.2 / (tf + 1.2 * (0.5 + 0.5 * d.length / avg))
        if s > 0:
            scored.append((s, d.kind, d.id))
    scored.sort(key=lambda x: -x[0])
    return scored[:limit]


# ── the answer ─────────────────────────────────────────────────────────


def _page_hit(pid: str) -> dict[str, Any]:
    p = _pages()[pid]
    out: dict[str, Any] = {"page": p["trail"], "purpose": p["purpose"]}
    secs = p["page"].get("sections") or []
    if len(secs) > 1:
        out["sections"] = " · ".join(s["title"] for s in secs)
    if p["route"]:
        out["route"] = p["route"]
        out["point"] = f"page:{pid}"
    else:
        out["where"] = p["page"].get("where", "")
    return out


def _control_hit(c: dict[str, Any]) -> dict[str, Any]:
    p = _pages().get(c["on"], {})
    out: dict[str, Any] = {"control": c["label"], "on": p.get("trail", c["on"]), "does": c["does"],
                           "point": c["id"]}
    if c.get("needs"):
        out["needs"] = f"only on an open {c['needs']} — open one first"
    elif c.get("after"):
        first = next((x for x in load()["controls"] if x["id"] == c["after"]), None)
        out["needs"] = f"shows only after {first['label'] if first else c['after']} — guide the user there"
    elif p.get("route"):
        out["route"] = p["route"]
    return out


def _howto_hit(h: dict[str, Any]) -> dict[str, Any]:
    p = _pages().get(h["on"], {})
    opening = [f"Open {p['trail']}."] if p.get("route") else []
    out: dict[str, Any] = {"how_to": h["task"], "on": p.get("trail", h["on"]),
                           "steps": opening + [step_text(st) + "." for st in h["steps"]]}
    if p.get("route"):
        out["route"] = p["route"]
    out["point"] = h.get("point") or (f"page:{h['on']}" if p.get("route") else None)
    if not out["point"]:
        out.pop("point")
    out["guide"] = h["id"]
    needs = howto_needs(h)
    if needs:
        # optional: without it the guide starts where the user opens one
        out["guide_needs"] = (f"works on an open {needs}: pass open={needs}:<id> only if you already "
                              f"know it - otherwise call ui_guide anyway; the user opens the {needs}")
    return out


_NEXT = ("HOW DO I / SHOW ME HOW: ui_guide(howto=<guide>) - okuro takes the user there and "
         "through each step, waiting for their clicks. WHERE IS: ui_point(target=<point>) - "
         "okuro opens that page itself and lands on it. Then answer in one or two sentences.")

#: The answer travels as JSON with ASCII escapes (bridge/mcp_tools.py _text):
#: the manual's typography is spelled in ASCII so the model reads words, not
#: \u203a.
_ASCII = str.maketrans({"›": ">", "·": "|", "—": "-", "–": "-", "…": "...", "’": "'", "‘": "'", "“": '"', "”": '"', "⋯": "..."})


def _plain(value: Any) -> Any:
    if isinstance(value, str):
        return value.translate(_ASCII)
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return value


def answer(query: str) -> dict[str, Any]:
    """The ``ui_manual`` tool's result: up to MAX_HITS entries, small."""
    query = " ".join(str(query or "").split())[:300]
    if not query:
        return {"error": "empty_query", "detail": "say what the user wants to find or do, e.g. 'add a model'"}
    hits = search(query, limit=MAX_HITS * 3)
    if not hits:
        return {"query": query, "found": [], "detail": "nothing in okuro's manual matches — ask what they mean"}
    found: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    controls = {c["id"]: c for c in load()["controls"]}
    howtos = {h["id"]: h for h in load()["howtos"]}
    top = hits[0][0]
    for score, kind, id_ in hits:
        if len(found) >= MAX_HITS or score < top * 0.35:
            break
        if (kind, id_) in seen:
            continue
        seen.add((kind, id_))
        if kind == "howto":
            found.append(_howto_hit(howtos[id_]))
        elif kind == "control":
            found.append(_control_hit(controls[id_]))
        else:
            found.append(_page_hit(id_))
    out = _plain({"query": query, "found": found, "next": _NEXT})
    while len(json.dumps(out)) > MAX_ANSWER_CHARS and len(out["found"]) > 1:
        out["found"].pop()
    return out


# ── guides (ui_guide) ──────────────────────────────────────────────────

#: What a guide step waits for — the user's REAL input, never done for them.
#:   click   a click on the target (or one member of a group: which one is read)
#:   choose  a pick inside the target (a radio, an option, a menu item)
#:   input   typing into the target (a field, an editor)
#:   submit  the target's form is sent (Enter, or its submit button)
#:   none    nothing to do there: the user reads it and presses Next
STEP_WAITS = ("click", "choose", "input", "submit", "none")


def step_text(step: Any) -> str:
    """A how-to step's words (a structured step, or a v1 string)."""
    return str(step.get("do", "")) if isinstance(step, dict) else str(step)


def howto(howto_id: str) -> Optional[dict[str, Any]]:
    """The how-to with this id, or None."""
    return next((h for h in load()["howtos"] if h["id"] == howto_id), None)


def control(control_id: str) -> Optional[dict[str, Any]]:
    """The control entry with this id, or None."""
    return next((c for c in load()["controls"] if c["id"] == control_id), None)


def howto_needs(h: dict[str, Any]) -> Optional[str]:
    """The item kind a how-to's controls need open (a flow for 'add a node'), or None."""
    for st in h.get("steps") or []:
        c = control(st.get("target", "")) if isinstance(st, dict) else None
        if c and c.get("needs"):
            return c["needs"]
    return None


def target_page(target: str) -> Optional[str]:
    """The page or section a ``ui:`` / ``page:`` target is on, or None."""
    kind, _, rest = target.partition(":")
    if kind == "page":
        return rest if rest in _pages() else None
    c = control(target) if kind == "ui" else None
    return c["on"] if c else None


def page_overview(target: str) -> list[dict[str, str]]:
    """A guide's default overview: the page's title with what it is for."""
    pid = target_page(target)
    p = _pages().get(pid or "")
    if not p or not p.get("route"):
        return []
    return [{"target": f"page:{pid}", "say": p["purpose"]}]


def guide_plan(howto_id: str) -> Optional[dict[str, Any]]:
    """ui_guide's plan for a how-to: its title, overview, steps and done line."""
    h = howto(howto_id)
    if not h:
        return None
    steps = [dict(st) for st in h["steps"]]
    first = next((st["target"] for st in steps if st["target"].split(":", 1)[0] in ("ui", "page")), None)
    return {
        "title": h["task"],
        "howto": h["id"],
        "overview": [dict(o) for o in h.get("overview") or []] or (page_overview(first) if first else []),
        "steps": steps,
        **({"done": h["done"]} if h.get("done") else {}),
    }
