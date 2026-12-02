# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The chat side panel's VIEW PACKET — schema v1, sanitising, storage on
#   sessions_inline, the changed-only injection rule and the ≤2 KB block.
# index:
#   imports + limits
#   models (ViewRoute, ViewEntity, ViewQuery, ViewPacket)
#   def sanitize
#   def render_block
#   def store / get / take_pending / mark_injected
# AGENT_HEADER_END -->
"""What the user is looking at, handed to the chat session that sits beside it.

PUSH + PULL (owner ruling D5, 2026-10-13).

* **Push.** The browser posts a packet on every route or view change
  (``POST /api/sessions/{id}/view``, or the ``view`` field of ``/input``).
  :func:`store` validates it and bumps ``ui_context_seq`` only when the
  packet differs from the stored one. On the next USER turn
  :func:`take_pending` renders it as one separate block — injected once, only
  when ``seq > injected_seq``, never mid-turn (it rides a user turn, nothing
  else writes to the CLI's stdin) and never into ``user_echo`` (the adapters
  take it as ``preamble``).
* **Pull.** ``ui_context()`` (MCP, read tier) returns :func:`get` for the
  calling session, so an agent mid-turn can see that the user navigated.

PRIVACY. Ids and titles only — no file bodies, note text, transcripts. The
server, not the browser, is the filter of record: keys that look like
credentials are dropped at every depth, URL query strings and fragments are
cut, strings and lists are capped. The agent fetches bodies with its own
tools, behind the tier gate.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

SCHEMA_VERSION = 2
#: Versions a browser may post. v1 (route/focus/entities/query) is a strict
#: subset of v2 and is stored as v2.
ACCEPTED_VERSIONS = (1, 2)
MAX_SELECTED = 25

#: Rendered block budget (owner ruling: ≤ 2 KB).
BLOCK_MAX_BYTES = 2048
#: Stored packet budget — the block is a rendering of it, never larger.
STORED_MAX_BYTES = 8192
MAX_ENTITIES = 25
MAX_TITLE = 120
MAX_ID = 128
MAX_FILTERS = 12
#: Controls a page lets okuro SHOW (ui_point targets): id + label only.
MAX_POINTS = 20
#: Items the page shows (rows, cards): a label each, the id where the page
#: registered one — so "what is on this page?" needs no tool.
MAX_ITEMS = 40
#: An item's id: a canvas node's is ``<view>.<doc>.<node>``, two ids long.
MAX_ITEM_ID = 2 * MAX_ID + 8
#: A canvas node item (kind ``node``): ``<view>.<doc>.<node>`` — the web's
#: ``nodeParts`` (shell/chat/copresence-tools.ts). Rendered one line per
#: canvas, its ui_point target spelled once: 40 nodes of one flow fit the
#: block (measured on a 40-node flow: 18 did with the key on every item).
#: A node's title in the block, at most.
_NODE_TITLE = 48
_NODE_ITEM = re.compile(r"(flow|workflow)\.([A-Za-z0-9][A-Za-z0-9_-]*)\.([A-Za-z0-9][A-Za-z0-9_-]*)")

_SECRET_WORDS = frozenset({
    "token", "tokens", "bearer", "secret", "secrets", "password", "passwd",
    "apikey", "credential", "credentials", "cookie", "cookies", "authorization",
})
_WORD = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])")


def _is_secretish(key: Any) -> bool:
    """Whole words of a snake/kebab/camel key: drops ``view_token``,
    ``apiKey``, ``Authorization``; keeps ``author``, ``keywords``."""
    if not isinstance(key, str):
        return False
    words = [w.lower() for w in _WORD.findall(key)]
    joined = {a + b for a, b in zip(words, words[1:])}
    return bool(_SECRET_WORDS.intersection(words) or "apikey" in joined)


class ViewPacketError(ValueError):
    """The posted packet is not a v1 view packet."""


def _cap(value: Optional[str], n: int) -> Optional[str]:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _strip_url(path: Optional[str]) -> Optional[str]:
    """Drop ?query and #fragment — a view token rides ``?t=`` on some routes."""
    if not path:
        return path
    return path.split("#", 1)[0].split("?", 1)[0][:256]


class _Base(BaseModel):
    model_config = ConfigDict(extra="ignore")


class ViewRoute(_Base):
    path: str = Field(max_length=2048)
    topic: Optional[str] = None
    leaf: Optional[str] = None
    view: Optional[str] = None
    id: Optional[str] = None

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        return _strip_url(v) or "/"

    @field_validator("topic", "leaf", "view", "id")
    @classmethod
    def _short(cls, v: Optional[str]) -> Optional[str]:
        return _cap(v, MAX_ID)


class ViewEntity(_Base):
    kind: str
    id: str
    title: Optional[str] = None
    rel: Optional[str] = None  # selected | listed | open | …

    @field_validator("kind", "id", "rel")
    @classmethod
    def _short(cls, v: Optional[str]) -> Optional[str]:
        return _cap(v, MAX_ID)

    @field_validator("title")
    @classmethod
    def _title(cls, v: Optional[str]) -> Optional[str]:
        return _cap(v, MAX_TITLE)


class ViewQuery(_Base):
    search: Optional[str] = None
    filters: dict[str, Any] = Field(default_factory=dict)

    @field_validator("search")
    @classmethod
    def _search(cls, v: Optional[str]) -> Optional[str]:
        return _cap(v, MAX_TITLE)

    @field_validator("filters")
    @classmethod
    def _filters(cls, v: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in list(v.items())[:MAX_FILTERS]:
            if _is_secretish(str(key)):
                continue
            if isinstance(value, (str, int, float, bool)) or value is None:
                out[_cap(str(key), 40) or ""] = (
                    _cap(value, 60) if isinstance(value, str) else value
                )
        return out


class Ref(_Base):
    """An id and a title — the only shape a section detail may carry."""

    id: str
    title: Optional[str] = None

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        return _cap(v, MAX_ID) or ""

    @field_validator("title")
    @classmethod
    def _title(cls, v: Optional[str]) -> Optional[str]:
        return _cap(v, MAX_TITLE)


def _short_str(v: Optional[str]) -> Optional[str]:
    return _cap(v, MAX_ID)


class PageItem(_Base):
    """One item on screen: what the page calls it, and — where the page
    registered it — its kind and id (``service okuro-embed``, ``note n1``)."""

    title: str
    id: Optional[str] = None
    kind: Optional[str] = None

    @field_validator("title")
    @classmethod
    def _title(cls, v: str) -> str:
        return _cap(v, MAX_TITLE) or ""

    @field_validator("id")
    @classmethod
    def _id(cls, v: Optional[str]) -> Optional[str]:
        return _cap(v, MAX_ITEM_ID)

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: Optional[str]) -> Optional[str]:
        v = (v or "").strip().lower()
        return v[:32] if re.fullmatch(r"[a-z][a-z0-9_-]*", v) else None


# ── v2: one typed detail per section (ids + titles + small counts) ────


class NotesDetail(_Base):
    note: Optional[Ref] = None
    folder: Optional[Ref] = None
    #: Characters selected in the editor — the length, never the text.
    selection_chars: Optional[int] = Field(default=None, ge=0)


class FlowDetail(_Base):
    diagram: Optional[Ref] = None
    selected: list[str] = Field(default_factory=list)

    @field_validator("selected")
    @classmethod
    def _sel(cls, v: list[str]) -> list[str]:
        return [_cap(str(x), MAX_ID) or "" for x in v[:MAX_SELECTED]]


class TasksDetail(_Base):
    task: Optional[Ref] = None
    subtask: Optional[Ref] = None
    phase: Optional[str] = None
    _p = field_validator("phase")(classmethod(lambda cls, v: _short_str(v)))


class PeopleDetail(_Base):
    person: Optional[Ref] = None


class SettingsDetail(_Base):
    section: Optional[str] = None
    _s = field_validator("section")(classmethod(lambda cls, v: _short_str(v)))


class SourcesDetail(_Base):
    source: Optional[Ref] = None
    kind: Optional[str] = None
    _k = field_validator("kind")(classmethod(lambda cls, v: _short_str(v)))


class AssetsDetail(_Base):
    asset: Optional[Ref] = None
    library: Optional[str] = None
    _l = field_validator("library")(classmethod(lambda cls, v: _short_str(v)))


class DesignDetail(_Base):
    section: Optional[str] = None
    component: Optional[Ref] = None
    _s = field_validator("section")(classmethod(lambda cls, v: _short_str(v)))


#: A running guide (ui_guide, shell/chat/guide.ts) has at most this many steps.
MAX_GUIDE_STEPS = 8
#: What okuro understood from one step (the user's pick or words), at most.
_GUIDE_GOT = 80
_GUIDE_STATUS = ("running", "away", "stopped", "done", "stuck")


class GuideResult(_Base):
    """One finished step of a guide: its number and what the user did there."""

    n: int = Field(ge=1, le=MAX_GUIDE_STEPS)
    got: Optional[str] = None
    skipped: bool = False

    @field_validator("got")
    @classmethod
    def _got(cls, v: Optional[str]) -> Optional[str]:
        return _cap(v, _GUIDE_GOT)


class GuideDetail(_Base):
    """THE GUIDE THE USER IS FOLLOWING (ui_guide): where they are and what each
    finished step got — so the next turn knows without a model call per step."""

    id: str
    title: str
    status: str
    step: int = Field(ge=0, le=MAX_GUIDE_STEPS)
    of: int = Field(ge=1, le=MAX_GUIDE_STEPS)
    results: list[GuideResult] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        return _cap(v, 16) or ""

    @field_validator("title")
    @classmethod
    def _title(cls, v: str) -> str:
        return _cap(v, 80) or ""

    @field_validator("status")
    @classmethod
    def _status(cls, v: str) -> str:
        if v not in _GUIDE_STATUS:
            raise ValueError(f"guide status is one of {', '.join(_GUIDE_STATUS)}")
        return v

    @field_validator("results")
    @classmethod
    def _results(cls, v: list[GuideResult]) -> list[GuideResult]:
        return v[:MAX_GUIDE_STEPS]


#: Section key -> its detail model. One key per leaf family; a new section
#: is one model + one entry here + one ``render`` line below.
SECTION_DETAILS: dict[str, type[_Base]] = {
    "notes": NotesDetail,
    "flow": FlowDetail,
    "tasks": TasksDetail,
    "people": PeopleDetail,
    "settings": SettingsDetail,
    "sources": SourcesDetail,
    "assets": AssetsDetail,
    "design": DesignDetail,
}


class ViewPacket(_Base):
    v: int = SCHEMA_VERSION
    route: ViewRoute
    title: Optional[str] = None
    mode: Optional[str] = None
    project: Optional[str] = None
    focus: Optional[ViewEntity] = None
    entities: list[ViewEntity] = Field(default_factory=list)
    query: Optional[ViewQuery] = None
    truncated: bool = False
    notes: Optional[NotesDetail] = None
    flow: Optional[FlowDetail] = None
    tasks: Optional[TasksDetail] = None
    people: Optional[PeopleDetail] = None
    settings: Optional[SettingsDetail] = None
    sources: Optional[SourcesDetail] = None
    assets: Optional[AssetsDetail] = None
    design: Optional[DesignDetail] = None
    #: Controls on the page okuro can point at with ui_point (co-presence).
    points: list[Ref] = Field(default_factory=list)
    #: The items the page shows right now (labels; ids where registered).
    items: list[PageItem] = Field(default_factory=list)
    #: The guide the user is following on the page, if any (ui_guide).
    guide: Optional[GuideDetail] = None

    @field_validator("items")
    @classmethod
    def _items(cls, v: list[PageItem]) -> list[PageItem]:
        out = [i for i in v if i.title and i.kind != "ui" and not (i.id or "").startswith("ui:")]
        for i in out:
            if not i.id:
                i.kind = None  # a kind without an id names nothing
        return out[:MAX_ITEMS]

    @field_validator("points")
    @classmethod
    def _points(cls, v: list[Ref]) -> list[Ref]:
        return [p for p in v if p.id.startswith("ui:")][:MAX_POINTS]

    @field_validator("v")
    @classmethod
    def _version(cls, v: int) -> int:
        if v not in ACCEPTED_VERSIONS:
            raise ValueError(
                f"unsupported view packet version {v} (server speaks "
                f"{', '.join(map(str, ACCEPTED_VERSIONS))})"
            )
        # Stored as the current version: v1 is a subset of v2.
        return SCHEMA_VERSION

    @field_validator("title")
    @classmethod
    def _title(cls, v: Optional[str]) -> Optional[str]:
        return _cap(v, MAX_TITLE)

    @field_validator("mode", "project")
    @classmethod
    def _short(cls, v: Optional[str]) -> Optional[str]:
        return _cap(v, MAX_ID)


def _drop_secretish(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _drop_secretish(v) for k, v in value.items()
                if not _is_secretish(k)}
    if isinstance(value, list):
        return [_drop_secretish(v) for v in value]
    return value


def sanitize(raw: Any) -> dict[str, Any]:
    """Validate a posted packet and return the stored form.

    Client-side ``seq`` / ``at`` are ignored: the server numbers packets.
    Raises :class:`ViewPacketError` on anything that is not a v1 packet.
    """
    if not isinstance(raw, dict):
        raise ViewPacketError("view packet must be a JSON object")
    try:
        packet = ViewPacket.model_validate(_drop_secretish(raw))
    except ValidationError as exc:
        raise ViewPacketError(str(exc.errors()[0].get("msg", "invalid view packet"))) from exc
    data = packet.model_dump(exclude_none=True)
    if not data.get("entities"):
        data.pop("entities", None)
    if not data.get("points"):
        data.pop("points", None)
    if not data.get("items"):
        data.pop("items", None)
    for key in SECTION_DETAILS:
        detail = data.get(key)
        if isinstance(detail, dict):
            if not detail.get("selected"):
                detail.pop("selected", None)
            if not detail:
                data.pop(key)
    if len(packet.entities) > MAX_ENTITIES:
        data["entities"] = data["entities"][:MAX_ENTITIES]
        data["truncated"] = True
    while len(json.dumps(data)) > STORED_MAX_BYTES and (data.get("entities") or data.get("items")):
        key = "entities" if data.get("entities") else "items"
        data[key] = data[key][:-1]
        data["truncated"] = True
    if not data.get("truncated"):
        data.pop("truncated", None)
    return data


def _page_about(route: dict) -> Optional[str]:
    """The manual's one line for the route's page (and section), or None."""
    from okuro.web import ui_manual

    try:
        line = ui_manual.page_line(route.get("topic"), route.get("leaf"), route.get("view"), route.get("id"))
    except Exception:  # a broken manual must never cost the user their turn
        return None
    return _cap(line, 240) if line else None


def _entity_line(e: dict) -> str:
    title = f' "{e["title"]}"' if e.get("title") else ""
    return f'{e["kind"]} {e["id"]}{title}'


def _ref(label: str, r: Optional[dict]) -> Optional[str]:
    if not r:
        return None
    title = f' "{r["title"]}"' if r.get("title") else ""
    return f"{label} {r['id']}{title}"


def _item_text(i: dict) -> str:
    """``service okuro-embed`` · ``note n1 "Weekly review"`` · ``"A row"``."""
    title = i.get("title") or ""
    if i.get("id"):
        head = f'{i["kind"]} {i["id"]}' if i.get("kind") else str(i["id"])
        return head if title == i["id"] else f'{head} "{title}"'
    return f'"{title}"'


def _canvas_of(i: dict) -> Optional[tuple[str, str, str]]:
    """``(view, doc, node)`` of a canvas node item, else None."""
    m = _NODE_ITEM.fullmatch(str(i.get("id") or "")) if i.get("kind") == "node" else None
    return (m.group(1), m.group(2), m.group(3)) if m else None


def _item_lines(items: list[dict], total: int) -> list[str]:
    """The ``on screen`` line, and one line per canvas whose nodes are on screen
    (``draft "The reply is drafted"``, the target spelled once)."""
    plain = [i for i in items if not _canvas_of(i)]
    canvases: dict[tuple[str, str], list[str]] = {}
    for i in items:
        c = _canvas_of(i)
        if c:
            # A node's title is its name, not its text: a long one is cut (one
            # real title is 96 characters), so more of the canvas fits.
            title = _cap(i.get("title") or "", _NODE_TITLE) or ""
            canvases.setdefault((c[0], c[1]), []).append(c[2] if title == c[2] else f'{c[2]} "{title}"')
    lines = [f"on screen ({total} items): " + " · ".join(_item_text(i) for i in plain)] if plain else []
    for (view, doc), nodes in canvases.items():
        head = f"on screen ({total} items), " if not lines else ""
        lines.append(f"{head}nodes of {view} {doc} (ui_point target node:{view}.{doc}.<id>): " + " · ".join(nodes))
    if total > len(items) and lines:
        lines[-1] += f" · (+{total - len(items)} more)"
    return lines


def _section_line(key: str, d: dict) -> Optional[str]:
    """One line per section detail, ids + titles only."""
    parts: list[Optional[str]] = []
    if key == "notes":
        parts = [_ref("open note", d.get("note")), _ref("folder", d.get("folder"))]
        if d.get("selection_chars"):
            parts.append(f"selection {d['selection_chars']} chars")
    elif key == "flow":
        parts = [_ref("diagram", d.get("diagram"))]
        if d.get("selected"):
            parts.append("selected nodes " + ", ".join(d["selected"]))
    elif key == "tasks":
        parts = [_ref("task", d.get("task")), _ref("subtask", d.get("subtask")),
                 f"phase {d['phase']}" if d.get("phase") else None]
    elif key == "people":
        parts = [_ref("person", d.get("person"))]
    elif key == "settings":
        parts = [f"section {d['section']}" if d.get("section") else None]
    elif key == "sources":
        parts = [_ref("source", d.get("source")), f"kind {d['kind']}" if d.get("kind") else None]
    elif key == "assets":
        parts = [_ref("asset", d.get("asset")),
                 f"library {d['library']}" if d.get("library") else None]
    elif key == "design":
        parts = [f"section {d['section']}" if d.get("section") else None,
                 _ref("component", d.get("component"))]
    text = " · ".join(p for p in parts if p)
    return f"{key}: {text}" if text else None


def _guide_line(g: dict) -> str:
    """``guide: "Write a new note" running, step 3 of 3 · 1 "New note" · 2 "Blank"``."""
    where = f"step {min(g['step'] + 1, g['of'])} of {g['of']}" if g["status"] in ("running", "away") else \
        f"{len(g.get('results') or [])} of {g['of']} steps done"
    done = [f'{r["n"]} skipped' if r.get("skipped") else f'{r["n"]} "{r.get("got") or "done"}"'
            for r in g.get("results") or []]
    return f'guide: "{g["title"]}" {g["status"]}, {where}' + (" · " + " · ".join(done) if done else "")


def render_block(packet: dict[str, Any], seq: int) -> str:
    """The block prepended to the next user turn. Never over BLOCK_MAX_BYTES."""

    def build(entities: list[dict], items: list[dict], truncated: bool, about: Optional[str]) -> str:
        route = packet.get("route") or {}
        trail = " › ".join(x for x in (route.get("topic"), route.get("leaf"), route.get("view")) if x)
        lines = [f"<okuro-view v={SCHEMA_VERSION} seq={seq}>"]
        if packet.get("title"):
            lines.append(f"page: {packet['title']}")
        lines.append(f"route: {route.get('path', '/')}" + (f"  ({trail})" if trail else ""))
        # What the page is FOR, from okuro's manual (web/ui_manual.json) — so
        # "what is this page?" needs no lookup.
        if about:
            lines.append(f"about: {about}")
        if packet.get("project"):
            lines.append(f"project: {packet['project']}")
        if packet.get("mode"):
            lines.append(f"mode: {packet['mode']}")
        if packet.get("focus"):
            lines.append("focus: " + _entity_line(packet["focus"]))
        for key in SECTION_DETAILS:
            if isinstance(packet.get(key), dict):
                line = _section_line(key, packet[key])
                if line:
                    lines.append(line)
        for e in entities:
            rel = f"{e['rel']}: " if e.get("rel") else "on page: "
            lines.append(rel + _entity_line(e))
        q = packet.get("query") or {}
        if q.get("search"):
            lines.append(f'search: "{q["search"]}"')
        if q.get("filters"):
            lines.append("filters: " + ", ".join(f"{k}={v}" for k, v in q["filters"].items()))
        if items:
            lines.extend(_item_lines(items, len(packet.get("items") or [])))
        if isinstance(packet.get("guide"), dict):
            lines.append(_guide_line(packet["guide"]))
        if packet.get("points"):
            lines.append("can show (ui_point): " + " · ".join(
                f'{p["id"]}' + (f' "{p["title"]}"' if p.get("title") else "") for p in packet["points"]))
        if truncated:
            lines.append("(more on the page than shown — call ui_context() or the page's own tools)")
        lines.append(
            "This is what the user had on screen when they sent the message below. "
            "It is okuro's context, not the user's words; fetch bodies with your tools."
        )
        lines.append("</okuro-view>")
        return "\n".join(lines)

    entities = list(packet.get("entities") or [])
    items = list(packet.get("items") or [])
    truncated = bool(packet.get("truncated"))
    about = _page_about(packet.get("route") or {})
    text = build(entities, items, truncated, about)
    # Over budget: the page's purpose goes first — it is the same on every
    # visit and ui_manual answers it — so a canvas keeps its nodes (co-canvas
    # measured 34 of 40 in the block). Then the page's own entities, then the
    # items (the line says how many it left out).
    if about and len(text.encode("utf-8")) > BLOCK_MAX_BYTES:
        about = None
        text = build(entities, items, truncated, about)
    while len(text.encode("utf-8")) > BLOCK_MAX_BYTES and (entities or items):
        (entities or items).pop()
        truncated = True
        text = build(entities, items, truncated, about)
    if len(text.encode("utf-8")) > BLOCK_MAX_BYTES:  # titles alone overflow
        text = text.encode("utf-8")[: BLOCK_MAX_BYTES - 16].decode("utf-8", "ignore") + "\n</okuro-view>"
    return text


# ---------------------------------------------------------------------------
# Storage on sessions_inline (migration 206)
# ---------------------------------------------------------------------------


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def store(session_id: str, raw: Any) -> dict[str, Any]:
    """Validate + store; bump the seq only when the packet changed.

    Returns ``{"seq", "changed", "pending"}``. Raises :class:`ViewPacketError`
    on a bad packet and :class:`LookupError` on an unknown session.
    """
    from okuro.db import get_db

    from okuro.keyring.redact import redact

    # NO SECRET VALUE IN A STORED VIEW PACKET (okuro.keyring.redact).
    data = redact(sanitize(raw))
    db = get_db()
    with db.write():
        row = db.fetchone(
            "SELECT ui_context_json, ui_context_seq, ui_context_injected_seq "
            "FROM sessions_inline WHERE id = ?",
            (session_id,),
        )
        if row is None:
            raise LookupError(session_id)
        row = dict(row)
        previous = None
        if row.get("ui_context_json"):
            try:
                previous = json.loads(row["ui_context_json"])
            except ValueError:
                previous = None
        seq = int(row.get("ui_context_seq") or 0)
        stripped_prev = {k: v for k, v in (previous or {}).items() if k not in ("seq", "at")}
        changed = stripped_prev != data
        if changed:
            seq += 1
            stored = {**data, "seq": seq, "at": _now()}
            db.execute(
                "UPDATE sessions_inline SET ui_context_json = ?, ui_context_seq = ? WHERE id = ?",
                (json.dumps(stored), seq, session_id),
            )
    return {
        "seq": seq,
        "changed": changed,
        "pending": seq > int(row.get("ui_context_injected_seq") or 0),
    }


def get(session_id: str) -> Optional[dict[str, Any]]:
    """The stored packet plus its counters, or None for an unknown session."""
    from okuro.db import get_db

    row = get_db().fetchone(
        "SELECT ui_context_json, ui_context_seq, ui_context_injected_seq "
        "FROM sessions_inline WHERE id = ?",
        (session_id,),
    )
    if row is None:
        return None
    row = dict(row)
    packet = None
    if row.get("ui_context_json"):
        try:
            packet = json.loads(row["ui_context_json"])
        except ValueError:
            packet = None
    return {
        "packet": packet,
        "seq": int(row.get("ui_context_seq") or 0),
        "injected_seq": int(row.get("ui_context_injected_seq") or 0),
    }


def take_pending(session_id: str) -> Optional[tuple[str, int]]:
    """``(block, seq)`` when the stored packet changed since the last
    injection, else None. Does NOT mark it injected — call
    :func:`mark_injected` once the turn was actually handed to the adapter,
    so a failed send re-injects on the next try."""
    state = get(session_id)
    if not state or not state["packet"] or state["seq"] <= state["injected_seq"]:
        return None
    return render_block(state["packet"], state["seq"]), state["seq"]


def mark_injected(session_id: str, seq: int) -> None:
    from okuro.db import get_db

    db = get_db()
    with db.write():
        db.execute(
            "UPDATE sessions_inline SET ui_context_injected_seq = ? "
            "WHERE id = ? AND ui_context_injected_seq < ?",
            (seq, session_id, seq),
        )


__all__ = [
    "ACCEPTED_VERSIONS",
    "BLOCK_MAX_BYTES",
    "SCHEMA_VERSION",
    "SECTION_DETAILS",
    "ViewPacket",
    "ViewPacketError",
    "get",
    "mark_injected",
    "render_block",
    "sanitize",
    "store",
    "take_pending",
]
