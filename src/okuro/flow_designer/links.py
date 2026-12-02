# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro-flow <-> okuro artifact links — the flow-level `artifacts`
#   list, the per-node `anchor` into a linked artifact's headings, and the one
#   heading-slug rule the reader (frontend) and the anchor resolver share.
# index: ARTIFACT_ID_RE | LinkError | slugify_heading | parse_headings
#   | parse_blocks | block_ref | split_anchor | validate_artifacts
#   | resolve_anchor | normalize_links | check_new_anchors | artifact_counts
# AGENT_HEADER_END -->
"""Flow <-> artifact links.

THE CONTRACT (stored in the flow's graph JSON, same over REST, MCP, canvas)::

    graph.artifacts  = ["<artifact uuid>", ...]          # flow level, ordered
    node.data.anchor = "<artifact uuid>#<heading slug>"  # optional, per node
                     | "<artifact uuid>#<heading slug>/row:<key>"   # a table row
                     | "<artifact uuid>#<heading slug>/item:<n[.m]>" # a list item
                     | "<artifact uuid>#<heading slug>/p:<n>"       # a paragraph

* ``artifacts`` are okuro artifacts (``artifact_write`` report/plan/evidence).
  The /flow reader shows them beside the canvas, one tab each. An unknown id is
  refused on save.
* ``anchor`` ties a node to one section of a linked artifact: selecting the
  node scrolls the reader there, and a heading in the reader highlights the
  nodes anchored inside its section. Decoration only — okuro-flow stays a
  free-form visualizer, an anchor means nothing to any engine.
* A save that carries NO ``artifacts`` key keeps the links the flow already has
  (storage.save_flow), so a door that does not know about links — the draw
  stream, an older client — cannot drop them. ``[]`` clears them explicitly.

BLOCKS (``parse_blocks``) belong to the section of the heading right above
them (its OWN text, up to the next heading of any level):

* ``row:<key>`` — a table body row, keyed by its FIRST cell through the slug
  rule (``| P07 | …`` -> ``row:p07``); a repeated key gets ``-1``, ``-2`` ….
* ``item:<n>`` / ``item:<n>.<m>`` — a list item by position: top-level items
  numbered 1, 2, … through the section (across its lists), a nested item by
  its parent's number and its own (``item:2.3``).
* ``p:<n>`` — the n-th top-level paragraph of the section.

The backend is the ONE parser: the reader payload carries each block with its
line, and the reader stamps the markdown node that starts on that line, so
the two cannot disagree.

THE SLUG RULE is shared with the reader (frontend
``components/flow-designer/artifact-headings.ts``) and pinned by one fixture
both test suites read (``heading-slug-cases.json`` beside it): lower-case, keep
ASCII letters, digits, spaces and hyphens, spaces -> ``-``, collapse and trim
hyphens; a repeated slug gets ``-1``, ``-2`` … in document order (GitHub's
convention). ``"3. Pitfall catalogue (by stage)"`` -> ``3-pitfall-catalogue-by-stage``.
"""

from __future__ import annotations

import re
from typing import Any

ARTIFACT_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
MAX_ARTIFACTS = 12


class LinkError(ValueError):
    """Refused link or anchor; the message names the remedy."""


# ---------------------------------------------------------------------------
# headings
# ---------------------------------------------------------------------------
_FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_ATX = re.compile(r"^\s{0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_SETEXT = re.compile(r"^\s{0,3}(=+|-+)[ \t]*$")
_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_HTML = re.compile(r"<[^>]+>")
_ENTITY = re.compile(r"&[A-Za-z0-9#]+;")
_NOT_SLUG = re.compile(r"[^a-z0-9\s-]")
_WS = re.compile(r"\s+")
_DASHES = re.compile(r"-+")


def slugify_heading(text: str) -> str:
    """One heading's base slug (before de-duplication)."""
    s = _NOT_SLUG.sub("", (text or "").lower().strip())
    s = _DASHES.sub("-", _WS.sub("-", s)).strip("-")
    return s or "section"


def _plain(raw: str) -> str:
    """Heading source -> the text a markdown renderer shows."""
    t = _LINK.sub(r"\1", raw)
    t = _HTML.sub("", t)
    t = _ENTITY.sub("", t)
    return t.strip()


def parse_headings(markdown: str | None, *, with_lines: bool = False) -> list[dict]:
    """Every heading, in order: ``[{level, text, slug}]``. ATX and setext;
    headings inside fenced code are not headings. ``with_lines`` adds the
    0-based ``line`` of the heading (a setext heading: its underline)."""
    out: list[dict] = []
    seen: dict[str, int] = {}
    fence: str | None = None
    prev = ""
    for lineno, line in enumerate((markdown or "").splitlines()):
        m = _FENCE.match(line)
        if fence:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence):
                fence = None
            prev = ""
            continue
        if m:
            fence = m.group(1)
            prev = ""
            continue
        heading: tuple[int, str] | None = None
        a = _ATX.match(line)
        if a:
            heading = (len(a.group(1)), a.group(2) or "")
        else:
            s = _SETEXT.match(line)
            if s and prev.strip() and not re.match(r"^\s*([-*+>|#]|\d+[.)])", prev):
                heading = (1 if s.group(1)[0] == "=" else 2, prev)
        if heading:
            text = _plain(heading[1])
            base = slugify_heading(text)
            n = seen.get(base, 0)
            seen[base] = n + 1
            item = {"level": heading[0], "text": text, "slug": base if n == 0 else f"{base}-{n}"}
            if with_lines:
                item["line"] = lineno
            out.append(item)
            prev = ""
            continue
        prev = line
    return out


_LIST_ITEM = re.compile(r"^(\s*)([-*+]|\d{1,9}[.)])(?:[ \t]+|$)(.*)$")
_HR = re.compile(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$")
BLOCK_KINDS = ("row", "item", "p")
_BLOCK = re.compile(r"^(row|item|p):([a-z0-9][a-z0-9.-]*)$")


def _cells(line: str) -> list[str]:
    """A table row's cells as plain text (escaped pipes and code spans kept)."""
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    cells, buf, i, tick = [], [], 0, False
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            buf.append(body[i + 1])
            i += 2
            continue
        if ch == "`":
            tick = not tick
        if ch == "|" and not tick:
            cells.append(_plain("".join(buf)))
            buf = []
        else:
            buf.append(ch)
        i += 1
    if "".join(buf).strip():
        cells.append(_plain("".join(buf)))
    return cells


def parse_blocks(markdown: str | None) -> list[dict]:
    """Every anchorable block, in order: ``[{slug, kind, key, ref, text, line}]``
    — ``slug`` the heading whose OWN text holds it, ``ref`` = ``slug/kind:key``,
    ``line`` 0-based (where the block starts). Text before the first heading
    and fenced code hold no blocks."""
    lines = (markdown or "").splitlines()
    heads = {h["line"]: h for h in parse_headings(markdown, with_lines=True)}
    # a setext heading's TEXT line is the line above its underline
    setext_text = {ln - 1 for ln, h in heads.items() if _SETEXT.match(lines[ln]) and not _ATX.match(lines[ln])}
    out: list[dict] = []
    slug: str | None = None
    fence: str | None = None
    keys: dict[str, int] = {}
    top = 0          # top-level list items so far in this section
    paras = 0        # top-level paragraphs so far in this section
    stack: list[list] = []   # [indent, number, children] for the list path
    table = 0        # 0 none, 1 header seen, 2 in body
    mode = ""        # "", "list", "para", "html", "quote"
    blank = True

    def add(kind: str, key: str, text: str, line: int) -> None:
        base = f"{slug}/{kind}:{key}"
        n = keys.get(base, 0)
        keys[base] = n + 1
        k = key if n == 0 else f"{key}-{n}"
        shown = re.sub(r"(\*\*|__|`)", "", text).strip()
        out.append({"slug": slug, "kind": kind, "key": k, "ref": f"{slug}/{kind}:{k}",
                    "text": shown[:120], "line": line})

    for i, line in enumerate(lines):
        m = _FENCE.match(line)
        if fence:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence):
                fence = None
            continue
        if m:
            fence, mode, table, blank = m.group(1), "", 0, False
            continue
        if i in heads or i in setext_text:
            if i in heads:
                slug = heads[i]["slug"]
                top = paras = 0
                stack = []
            mode, table, blank = "", 0, False
            continue
        if not line.strip():
            blank = True
            table = 0
            if mode in ("para", "html", "quote"):
                mode = ""
            continue
        if slug is None:
            blank = False
            continue
        # tables: header, separator, body rows
        if line.lstrip().startswith("|"):
            if table == 0 and i + 1 < len(lines) and _TABLE_SEP.match(lines[i + 1]) and "-" in lines[i + 1]:
                table, mode, stack = 1, "", []
            elif table == 1 and _TABLE_SEP.match(line):
                table = 2
            elif table == 2:
                cells = _cells(line) or [""]
                add("row", slugify_heading(cells[0]), " — ".join(c for c in cells[:2] if c), i)
            blank = False
            continue
        table = 0
        if _HR.match(line):
            mode, blank, stack = "", False, []
            continue
        li = _LIST_ITEM.match(line)
        if li and (mode == "list" or blank or mode == ""):
            ind = len(li.group(1).expandtabs(4))
            if mode != "list":
                stack = []
            while stack and ind < stack[-1][0] - 1:
                stack.pop()
            if stack and ind > stack[-1][0] + 1:
                parent = stack[-1]
                parent[2] += 1
                stack.append([ind, parent[2], 0])
            else:
                if stack:
                    stack.pop()
                if stack:
                    stack[-1][2] += 1
                    num = stack[-1][2]
                else:
                    top += 1
                    num = top
                stack.append([ind, num, 0])
            add("item", ".".join(str(e[1]) for e in stack), _plain(li.group(3)), i)
            mode, blank = "list", False
            continue
        if mode == "list" and (not blank or line.startswith((" ", "\t"))):
            blank = False          # continuation of the item
            continue
        if line.lstrip().startswith(">"):
            mode, blank = "quote", False
            continue
        if line.lstrip().startswith("<") and (blank or mode == ""):
            mode, blank = "html", False
            continue
        if mode in ("para", "html", "quote") and not blank:
            continue
        paras += 1
        add("p", str(paras), _plain(line), i)
        mode, blank, stack = "para", False, []
    return out


def split_anchor(anchor: Any) -> tuple[str, str, str | None] | None:
    """``"<id>#<slug>[/<kind>:<key>]"`` -> ``(id, slug, block or None)``."""
    if not isinstance(anchor, str):
        return None
    m = _ANCHOR_SHAPE.match(anchor)
    if not m:
        return None
    return m.group(1), m.group(2), m.group(3)


# ---------------------------------------------------------------------------
# links
# ---------------------------------------------------------------------------
def _artifact(artifact_id: str) -> dict | None:
    from okuro.sense.artifacts import artifact_get

    return artifact_get(artifact_id)


def validate_artifacts(value: Any) -> list[str]:
    """The ``artifacts`` list, checked: uuids of artifacts that exist, no
    duplicates, order kept. Raises LinkError naming the remedy."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise LinkError("artifacts must be a list of artifact ids (from artifact_search / artifact_list)")
    if len(value) > MAX_ARTIFACTS:
        raise LinkError(f"{len(value)} artifacts linked; the limit is {MAX_ARTIFACTS}")
    out: list[str] = []
    for raw in value:
        aid = str(raw or "").strip().lower()
        if not ARTIFACT_ID_RE.match(aid):
            raise LinkError(f"artifacts: {raw!r} is not an artifact id (a uuid from artifact_search)")
        if aid in out:
            continue
        if _artifact(aid) is None:
            raise LinkError(f"artifacts: no artifact {aid!r} — find it with artifact_search "
                            "or artifact_list and pass its id")
        out.append(aid)
    return out


_LOOSE_BLOCK = re.compile(r"^(.*?)[\s/]*\b(row|item|p|para|paragraph)\b[\s:]*([^\s/]+)\s*$", re.I)


def _doc(aid: str, cache: dict) -> tuple[list[dict], list[dict]]:
    if aid not in cache:
        body = (_artifact(aid) or {}).get("body")
        cache[aid] = (parse_headings(body), parse_blocks(body))
    got = cache[aid]
    # an older caller's cache holds headings only
    return got if isinstance(got, tuple) else (got, parse_blocks((_artifact(aid) or {}).get("body")))


def _find_heading(heads: list[dict], heading: str) -> dict | None:
    want = slugify_heading(heading)
    exact = next((h for h in heads if h["slug"] == want), None)
    return exact or next((h for h in heads if h["slug"].startswith(want + "-")), None)


def _block_key(kind: str, key: str) -> tuple[str, str]:
    kind = {"para": "p", "paragraph": "p"}.get(kind.lower(), kind.lower())
    return kind, (key.strip().lower() if kind == "item" else slugify_heading(key))


def resolve_anchor(value: Any, artifacts: list[str], *, node_id: str,
                   cache: dict | None = None) -> str | None:
    """A node's anchor in its stored form ``<artifact id>#<slug>[/<kind>:<key>]``.

    Accepts the stored form, or loosely:

    * ``"<heading>"`` — a slug, the heading text, or a leading part of it
      (``"4d"`` finds ``"4d. Marketing migration …"``);
    * ``"<heading> row P07"`` / ``"<heading>/item:2"`` / ``"4d item 2.1"`` /
      ``"Stage 1 p 2"`` — a block of that heading's own text;
    * ``"P07"`` or ``"row P07"`` — a block found by key alone, when exactly one
      linked block has it.

    With an ``<artifact id>#`` prefix only that artifact is searched, else the
    linked ones in order. Refused when nothing or more than one block matches,
    naming the candidates."""
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise LinkError(f"node {node_id!r}: data.anchor must be a string")
    cache = {} if cache is None else cache
    raw = value.strip()
    m = _PINNED.match(raw)
    pinned, rest = (m.group(1).lower(), m.group(2)) if m else ("", raw)
    if pinned and pinned not in artifacts:
        raise LinkError(f"node {node_id!r}: anchor names artifact {pinned!r}, which this flow "
                        "does not link — add it to `artifacts`")
    if not artifacts:
        raise LinkError(f"node {node_id!r}: an anchor needs a linked artifact — set `artifacts`")
    scope = [pinned] if pinned else list(artifacts)
    # the stored block form "<slug>/<kind>:<key>"
    heading, block = rest, None
    if "/" in rest and _BLOCK.match(rest.split("/", 1)[1].strip().lower()):
        heading, block = rest.split("/", 1)[0], rest.split("/", 1)[1].strip().lower()
        kind, key = block.split(":", 1)
    else:
        lb = _LOOSE_BLOCK.match(rest)
        if lb and lb.group(3):
            heading, (kind, key) = lb.group(1).strip(), _block_key(lb.group(2), lb.group(3))
            block = f"{kind}:{key}"
    if block is None:
        for aid in scope:
            hit = _find_heading(_doc(aid, cache)[0], rest)
            if hit:
                return f"{aid}#{hit['slug']}"
        # no heading: a block key alone ("P07")
        found = [(aid, b) for aid in scope for b in _doc(aid, cache)[1]
                 if b["kind"] == "row" and b["key"] == slugify_heading(rest)]
        if len(found) == 1:
            return f"{found[0][0]}#{found[0][1]['ref']}"
        if len(found) > 1:
            raise LinkError(f"node {node_id!r}: {rest!r} matches {len(found)} rows: "
                            + "; ".join(b["ref"] for _, b in found[:8]) + " — name the heading too")
    else:
        found = []
        for aid in scope:
            heads, blocks = _doc(aid, cache)
            h = _find_heading(heads, heading) if heading else None
            if heading and not h:
                continue
            found += [(aid, b) for b in blocks
                      if b["kind"] == kind and b["key"] == key and (not h or b["slug"] == h["slug"])]
        if len(found) == 1:
            return f"{found[0][0]}#{found[0][1]['ref']}"
        if len(found) > 1:
            raise LinkError(f"node {node_id!r}: {rest!r} matches {len(found)} blocks: "
                            + "; ".join(b["ref"] for _, b in found[:8]) + " — name the heading too")
        cands = []
        for aid in scope:
            heads, blocks = _doc(aid, cache)
            h = _find_heading(heads, heading) if heading else None
            cands += [b["ref"] for b in blocks if b["kind"] == kind and (not h or b["slug"] == h["slug"])]
        raise LinkError(f"node {node_id!r}: no {kind} {key!r}"
                        + (f" under {heading!r}" if heading else "") + " in the linked artifact(s). "
                        f"Candidates: {'; '.join(cands[:14]) or '(none)'}")
    heading = rest
    shown = []
    for aid in scope:
        shown += [h["text"] for h in _doc(aid, cache)[0] if h["level"] <= 3]
    listing = "; ".join(shown[:14]) + (" …" if len(shown) > 14 else "")
    raise LinkError(f"node {node_id!r}: no heading {heading!r} in the linked artifact(s). "
                    f"Headings: {listing or '(none)'}")


def parse_anchor_slug(anchor: Any) -> str | None:
    """The heading slug of a stored anchor (``<artifact id>#<slug>[/…]``), or None."""
    parts = split_anchor(anchor)
    return parts[1] if parts else None


def anchor_fragment(anchor: Any) -> str | None:
    """Everything after ``#``: ``<slug>`` or ``<slug>/<kind>:<key>``."""
    parts = split_anchor(anchor)
    return (parts[1] + (f"/{parts[2]}" if parts[2] else "")) if parts else None


_PINNED = re.compile(r"^([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})#(.*)$")
_ANCHOR_SHAPE = re.compile(r"^([0-9a-f-]{36})#([a-z0-9-]+)(?:/((?:row|item|p):[a-z0-9][a-z0-9.-]*))?$")


def normalize_links(graph: dict, *, verify: bool = True) -> dict:
    """``graph`` with ``artifacts`` checked and every node ``anchor`` in its
    stored form. ``verify=False`` (the web autosave door, which only writes
    what the reader's own heading list offered) checks ids and the anchor SHAPE
    and does not re-read artifact bodies. A graph without the ``artifacts`` key
    is returned unchanged in that respect (storage keeps the stored links)."""
    if not isinstance(graph, dict):
        return graph
    out = dict(graph)
    if "artifacts" in out:
        out["artifacts"] = validate_artifacts(out.get("artifacts"))
    links = out.get("artifacts") or []
    cache: dict[str, list[dict]] = {}

    def fix(nodes: list) -> list:
        res = []
        for n in nodes or []:
            if not isinstance(n, dict) or not isinstance(n.get("data"), dict):
                res.append(n)
                continue
            d = n["data"]
            members = d.get("members")
            if "anchor" not in d and not isinstance(members, list):
                res.append(n)
                continue
            d = dict(d)
            if "anchor" in d:
                if d.get("anchor") in (None, ""):
                    d.pop("anchor", None)
                elif verify:
                    d["anchor"] = resolve_anchor(d["anchor"], links, node_id=str(n.get("id")), cache=cache)
                elif not (isinstance(d["anchor"], str) and _ANCHOR_SHAPE.match(d["anchor"])):
                    raise LinkError(f"node {n.get('id')!r}: anchor {d['anchor']!r} is not "
                                    "'<artifact id>#<heading slug>[/row:<key>|/item:<n>|/p:<n>]'")
            if isinstance(members, list):
                d["members"] = fix(members)
            res.append({**n, "data": d})
        return res

    if isinstance(out.get("nodes"), list):
        out["nodes"] = fix(out["nodes"])
    return out


def _anchors(nodes: list | None, out: dict[str, Any] | None = None) -> dict[str, Any]:
    out = {} if out is None else out
    for n in nodes or []:
        if isinstance(n, dict) and isinstance(n.get("data"), dict):
            if n["data"].get("anchor"):
                out[str(n.get("id"))] = n["data"]["anchor"]
            if isinstance(n["data"].get("members"), list):
                _anchors(n["data"]["members"], out)
    return out


def check_new_anchors(graph: dict, before: dict | None) -> None:
    """The web door's half of first-link validation: every anchor this save
    ADDS or CHANGES must name a heading that exists in its artifact (raises
    LinkError with the headings). Anchors stored before are left alone — a
    section renamed in a later report version must not block every autosave;
    ``sync.status`` reports those as ``anchors-broken``."""
    if not isinstance(graph, dict):
        return
    old = _anchors((before or {}).get("nodes"))
    links = graph.get("artifacts")
    if links is None:
        links = (before or {}).get("artifacts") or []
    cache: dict[str, list[dict]] = {}
    for node_id, anchor in _anchors(graph.get("nodes")).items():
        if old.get(node_id) == anchor:
            continue
        parts = split_anchor(anchor)
        if not parts or parts[0] not in links:
            raise LinkError(f"node {node_id!r}: anchor {anchor!r} does not name a linked artifact's heading")
        pinned, slug, block = parts
        heads, blocks = _doc(pinned, cache)
        if not any(h["slug"] == slug for h in heads):
            listing = "; ".join([h["text"] for h in heads if h["level"] <= 3][:14])
            raise LinkError(f"node {node_id!r}: no heading #{slug} in artifact {pinned}. "
                            f"Headings: {listing or '(none)'}")
        if block and not any(b["ref"] == f"{slug}/{block}" for b in blocks):
            cands = "; ".join(b["ref"] for b in blocks if b["slug"] == slug)[:600]
            raise LinkError(f"node {node_id!r}: no block {block} under #{slug} in artifact {pinned}. "
                            f"Blocks there: {cands or '(none)'}")


def artifact_counts() -> dict[str, int]:
    """flow id -> number of linked artifacts, for the gallery's marker. One
    query over the stored JSON; flows without links are absent."""
    from okuro.db import get_db

    rows = get_db().fetchall(
        "SELECT id, json_array_length(json_extract(graph, '$.artifacts')) AS n "
        "FROM flow_designer WHERE json_valid(graph) "
        "AND json_type(json_extract(graph, '$.artifacts')) = 'array'"
    )
    return {r["id"]: int(r["n"]) for r in rows if r["n"]}


__all__ = ["ARTIFACT_ID_RE", "LinkError", "MAX_ARTIFACTS", "artifact_counts",
           "normalize_links", "parse_anchor_slug", "parse_headings", "resolve_anchor", "slugify_heading",
           "parse_blocks", "split_anchor", "anchor_fragment", "check_new_anchors",
           "validate_artifacts"]
