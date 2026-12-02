# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The chain graph (Discovery v2, package D4) — typed edges between
#          modes (A's output is a content input of B), nodes carrying the
#          installed units, bundles and live abilities that have each mode,
#          known-good evidence from ComfyUI templates and from the chains
#          make.py already runs. Per discovery: the chains it UNLOCKS
#          (<= 2 hops, every other node installed or live), persisted on the
#          row (migration 178) for D5's research text.
# index:
#   CONTENT_TEXT_MODES | SPEECH_IN/OUT | KNOWN_GOOD_CODE | NOUN    (data)
#   def produces | def content_inputs | def edge_media | def is_refinement
#   def template_evidence             (templates index → known-good (media, mode))
#   def node_members                  (installed_modes + covered_modes → members)
#   class Graph | def build_graph
#   def chains_for                    (one candidate's modes → chain dicts)
#   def chain_lines                   (plain-word lines for research text)
#   def refresh_discovery_chains      (the pass; dry_run reads only)
# AGENT_HEADER_END -->
"""Which chains does a new model make possible here?

**Edge.** ``A → B`` exists when the medium A produces is a CONTENT input of B
(:func:`edge_media`). Types come only from the mode registry
(:mod:`okuro.ai_models.modes`) — an edge is never invented from a name.

* Text is a prompt for nearly every generator. Counting every "text in" as an
  edge would wire every language model into every generator and drown the
  signal, so text is a content input only for the modes whose job is to turn
  text itself into something (:data:`CONTENT_TEXT_MODES`: speech, song, chat,
  vectors). A text-only generator (t2i, t2v …) is therefore a chain SOURCE.
* ``audio+video`` (one clip with sound) feeds video inputs.
* Speech is narrower than sound (:data:`SPEECH_IN` / :data:`SPEECH_OUT`):
  music does not feed a transcriber or a lip-sync model.

**Known-good.** An edge is marked known-good when something already runs it:
a local ComfyUI template that LOADS that medium into a workflow of mode B
(``io.inputs``, D3's templates index), or a chain okuro's own Make page runs
(:data:`KNOWN_GOOD_CODE`). Evidence confirms a typed edge; it never adds one.

**Nodes and members.** A mode's members are what can run it on this computer:
live abilities (:func:`installed_modes.covered_modes`) and installed units /
bundles (:func:`installed_modes.installed_modes`). Status: ``live`` ·
``installed-not-live`` · ``candidate`` (the discovery itself).

**Unlocks.** For a candidate with modes ``C``: every path of 1–2 hops through
one ``c ∈ C`` whose other nodes all have members and are not refinements
(:func:`is_refinement`); paths that read the same are one chain. ``new`` = no installed or
live member has ``c`` yet, so the chain needs this candidate; otherwise it is
an alternative for a chain that already exists. The label is plain words —
no model names; names are in ``hops[].members``.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from . import mode_classifier as C
from . import modes as M

log = logging.getLogger("okuro.ai_models.chains")

#: Modes that take text as the thing they transform, not as a prompt.
CONTENT_TEXT_MODES = frozenset({"text", "tts", "voice-clone", "song", "embed"})

#: The registry types sound as one medium, "audio". Speech is a narrower
#: type: a transcriber, a voice converter, a lip-sync or a talking-head model
#: wants a VOICE, and music or a sound effect fed to it is a type error the
#: registry cannot see. These two sets carry that one distinction.
SPEECH_IN = frozenset({"stt", "s2s", "lipsync", "s2v-avatar", "voice-clone"})
SPEECH_OUT = frozenset({"tts", "voice-clone", "s2s", "song"})

#: Chains okuro already runs in code (the Make page), as (from, to) modes.
KNOWN_GOOD_CODE: dict[tuple[str, str], str] = {
    ("t2i", "i2v"): "okuro Make — Film starts from a Made picture (settings image) "
                    "when its live data Recipe takes one (recipes.takes_picture)",
}

#: What a medium is called in a label (the input end of a chain).
MEDIA_NOUN = {"text": "text", "image": "picture", "audio": "sound",
              "video": "video", "mask": "cut-out", "3d": "3D model"}

#: What each mode's result is called in a label. Plain words, no model names.
NOUN = {
    "t2i": "picture", "i2i": "new picture", "i2i-edit": "edited picture",
    "inpaint": "repainted picture", "upscale": "sharper picture",
    "cutout": "cut-out", "segment": "region masks", "depth": "depth map",
    "t2v": "video", "i2v": "video", "flf2v": "video between two pictures",
    "r2v": "video that keeps its references", "v2v": "new video",
    "video-upscale": "sharper video", "a2v": "video",
    "s2v-avatar": "talking video", "lipsync": "talking video",
    "t2a-video": "video with sound", "i2a-video": "video with sound",
    "v2a": "matching sound", "t2a": "sound", "t2m-music": "music",
    "song": "song", "sfx": "sound effect", "tts": "speech",
    "voice-clone": "speech in a chosen voice", "a2a": "new sound",
    "s2s": "speech in another voice", "stt": "transcript",
    "i23d": "3D model", "t23d": "3D model", "vlm": "description",
    "text": "written text", "embed": "search vector",
}

#: Installed units below this confidence are not counted as members.
MIN_MEMBER_CONFIDENCE = 0.6
#: Chains persisted per discovery row (counts are always complete).
MAX_STORED = 40
MAX_MEMBERS_SHOWN = 3

STATUS_LIVE, STATUS_INSTALLED, STATUS_CANDIDATE = "live", "installed-not-live", "candidate"


# --- typing ---------------------------------------------------------------------------


def produces(mode_id: str) -> Optional[str]:
    """The medium a mode's result can be fed on as, or None."""
    out = M.MODES[mode_id].output
    if out == "audio+video":
        return "video"
    return out if out in M.INPUT_TYPES else None


def content_inputs(mode_id: str) -> tuple[str, ...]:
    """The inputs a mode transforms (text only for CONTENT_TEXT_MODES)."""
    ins = M.MODES[mode_id].inputs
    if mode_id in CONTENT_TEXT_MODES:
        return ins
    return tuple(i for i in ins if i != "text")


def edge_media(a: str, b: str) -> Optional[str]:
    """The medium carried on ``a → b``, or None when there is no edge."""
    if a == b:
        return None
    med = produces(a)
    if not med or med not in content_inputs(b):
        return None
    if med == "audio" and b in SPEECH_IN and a not in SPEECH_OUT:
        return None
    return med


# --- known-good evidence ----------------------------------------------------------------


def template_evidence(index: Any) -> dict[tuple[str, str], list[str]]:
    """``{(medium, mode): [template names]}`` — local templates that load
    ``medium`` into a workflow of ``mode``. Cloud-API templates prove nothing
    about open weights and are skipped (same rule as rung 1)."""
    out: dict[tuple[str, str], list[str]] = {}
    if not index:
        return out
    for t in C._iter_templates(index):
        if not C._template_local(t):
            continue
        ins = C.template_inputs(t)
        for _tag, ids in C.template_tag_modes(t):
            for mid in ids:
                for med in ins & set(content_inputs(mid)):
                    names = out.setdefault((med, mid), [])
                    if t.get("name") and t["name"] not in names:
                        names.append(t["name"])
    return out


def _stored_templates_index(db) -> Any:
    try:
        r = db.fetchone("SELECT value FROM model_feed_state WHERE key = 'comfy.index'")
        return json.loads(r["value"]) if r and r["value"] else None
    except Exception:  # noqa: BLE001 — no feeds yet: no template evidence
        return None


# --- members --------------------------------------------------------------------------


def node_members(installed: dict[str, list[dict]],
                 covered: dict[str, dict]) -> dict[str, list[dict]]:
    """``{mode: [member]}``; member = {kind, id, name, status}. Live first."""
    out: dict[str, list[dict]] = {}
    for mode, c in covered.items():
        for ab in c.get("abilities") or []:
            out.setdefault(mode, []).append(
                {"kind": "ability", "id": ab, "name": ab, "status": STATUS_LIVE,
                 "via": c.get("via"), "engines": list(c.get("engines") or [])})
    for mode, entries in installed.items():
        live_engines = set((covered.get(mode) or {}).get("engines") or [])
        for e in entries:
            if (e.get("confidence") or 0) < MIN_MEMBER_CONFIDENCE:
                continue
            out.setdefault(mode, []).append(
                {"kind": e.get("kind"), "id": e.get("id"),
                 "name": e.get("name") or e.get("id"),
                 "status": STATUS_LIVE if e.get("id") in live_engines else STATUS_INSTALLED})
    for mode in out:
        out[mode].sort(key=lambda m: (m["status"] != STATUS_LIVE, m["kind"] != "ability"))
    return out


# --- the graph ------------------------------------------------------------------------


@dataclass
class Graph:
    members: dict[str, list[dict]] = field(default_factory=dict)
    known: dict[tuple[str, str], list[str]] = field(default_factory=dict)

    def available(self) -> set[str]:
        return {m for m, ms in self.members.items() if ms}

    def node_status(self, mode: str) -> Optional[str]:
        ms = self.members.get(mode) or []
        if not ms:
            return None
        return STATUS_LIVE if any(m["status"] == STATUS_LIVE for m in ms) else STATUS_INSTALLED

    def edge(self, a: str, b: str) -> Optional[dict]:
        med = edge_media(a, b)
        if med is None:
            return None
        ev = [f"typed: {a} gives {med}, {b} takes {med}"]
        known = []
        if (a, b) in KNOWN_GOOD_CODE:
            known.append(KNOWN_GOOD_CODE[(a, b)])
        known += [f"comfy-template:{n}" for n in self.known.get((med, b), [])]
        return {"from": a, "to": b, "media": med, "evidence": ev + known,
                "known_good": bool(known)}

    def edges(self) -> list[dict]:
        ids = M.mode_ids()
        return [e for a in ids for b in ids if (e := self.edge(a, b))]


def build_graph(*, installed: Optional[dict] = None, covered: Optional[dict] = None,
                templates_index: Any = None, db=None) -> Graph:
    """The graph over this computer. Every argument is a seam; omitted ones
    are read (installed/covered via the D2b API, the templates index from
    D3's feed state). Reads only."""
    if installed is None or covered is None or templates_index is None:
        if db is None:
            from okuro.db import get_db

            db = get_db()
    from . import installed_modes as IM

    if installed is None:
        installed = IM.installed_modes(db=db)
    if covered is None:
        try:
            covered = IM.covered_modes()
        except Exception as exc:  # noqa: BLE001 — no live view: installed only
            log.warning("covered_modes failed: %s", exc)
            covered = {}
    if templates_index is None:
        templates_index = _stored_templates_index(db)
    return Graph(members=node_members(installed, covered),
                 known=template_evidence(templates_index))


# --- chains of one candidate -----------------------------------------------------------


def _label(path: tuple[str, ...]) -> str:
    head = content_inputs(path[0])
    words = [" + ".join(MEDIA_NOUN[i] for i in head) if head else "text"]
    words += [NOUN.get(m, M.MODES[m].label) for m in path]
    return " → ".join(words)


def _hop(g: Graph, mode: str, cand_modes: set[str], cand: dict) -> dict:
    if mode in cand_modes:
        return {"mode": mode, "what": M.MODES[mode].label, "status": STATUS_CANDIDATE,
                "members": [cand.get("display_name") or cand.get("catalog_id")],
                "member_count": 1}
    ms = g.members.get(mode) or []
    return {"mode": mode, "what": M.MODES[mode].label, "status": g.node_status(mode),
            "members": [m["name"] for m in ms[:MAX_MEMBERS_SHOWN]],
            "member_count": len(ms)}


def _also_needs(g: Graph, path: tuple[str, ...]) -> list[dict]:
    """Other content inputs of each node, not fed by the path: what on this
    computer could make them (empty = the user brings that file)."""
    out = []
    avail = g.available()
    for i, mode in enumerate(path):
        fed = edge_media(path[i - 1], mode) if i else None
        if i == 0:
            continue  # the chain's own starting input: in the label
        for med in content_inputs(mode):
            if med == fed:
                continue
            makers = [a for a in M.mode_ids() if a in avail and edge_media(a, mode) == med]
            out.append({"mode": mode, "media": med, "from": makers})
    return out


def is_refinement(mode_id: str) -> bool:
    """One content input, same medium out (upscale, i2i, v2v, a2a, s2s, chat
    …): it polishes a result, it does not carry it to another medium."""
    ci = content_inputs(mode_id)
    return len(ci) == 1 and ci[0] == produces(mode_id)


def _paths(c: str, avail: set[str], edge) -> list[tuple[str, ...]]:
    """1–2 hop paths through ``c``. The OTHER steps must carry the work to
    another medium or join a second input: a refinement step (upscale, v2v,
    chat …) slots between any two steps, so admitting it multiplies every
    chain without naming a new one (measured: 18 104 chains over 270
    candidates with it, mostly "… → sharper X → …" restatements). The
    candidate itself may be a refinement — that is what it unlocks."""
    others = sorted((m for m in avail - {c} if not is_refinement(m)),
                    key=M.mode_ids().index)
    out: list[tuple[str, ...]] = []
    for x in others:
        if edge(x, c):
            out.append((x, c))
        if edge(c, x):
            out.append((c, x))
    for x in others:
        for y in others:
            if x == y:
                continue
            if edge(x, y) and edge(y, c):
                out.append((x, y, c))
            if edge(x, c) and edge(c, y):
                out.append((x, c, y))
            if edge(c, x) and edge(x, y):
                out.append((c, x, y))
    return out


def chains_for(cand: dict, g: Graph) -> list[dict]:
    """Every chain the candidate takes part in, best first.

    ``cand`` is a discovery row (``modes`` list, ``display_name``). A chain
    has the candidate as exactly one node; every other node has a member."""
    modes = [m for m in (cand.get("modes") or []) if m in M.MODES]
    avail = g.available()
    out: list[dict] = []
    seen: set[tuple[str, ...]] = set()
    for c in modes:
        for path in _paths(c, avail, lambda a, b: edge_media(a, b) is not None):
            if path in seen:
                continue
            seen.add(path)
            edges = [g.edge(a, b) for a, b in zip(path, path[1:])]
            hops = [_hop(g, m, {c}, cand) for m in path]
            others = [h for h in hops if h["status"] != STATUS_CANDIDATE]
            status = (STATUS_LIVE if all(h["status"] == STATUS_LIVE for h in others)
                      else STATUS_INSTALLED)
            out.append({
                "candidate_mode": c, "modes": list(path), "label": _label(path),
                "hops": hops, "edges": edges, "status": status,
                "new": g.node_status(c) is None,
                "known_good": all(e["known_good"] for e in edges),
                "also_needs": _also_needs(g, path),
            })
    out.sort(key=lambda ch: (not ch["new"], ch["status"] != STATUS_LIVE,
                             not ch["known_good"], len(ch["modes"]),
                             M.mode_ids().index(ch["candidate_mode"]), ch["label"]))
    # One chain per label: two paths that read the same in plain words (Film
    # t2v or a2v-with-sound both giving "video") are one idea; the best path
    # stays, the others are kept as its alternatives.
    by_label: dict[str, dict] = {}
    for ch in out:
        keep = by_label.get(ch["label"])
        if keep is None:
            ch["alt_paths"] = []
            by_label[ch["label"]] = ch
        else:
            keep["alt_paths"].append(ch["modes"])
    return list(by_label.values())


def chain_lines(chains: Iterable[dict], *, limit: int = 5) -> list[str]:
    """Plain-word lines for research text (D5): label, then who runs each hop."""
    lines = []
    for ch in list(chains)[:limit]:
        who = " · ".join(f"{h['mode']}: {', '.join(h['members'][:2]) or '-'}"
                         for h in ch["hops"])
        tag = "new" if ch["new"] else "alternative"
        lines.append(f"{ch['label']} ({tag}, {ch['status']}"
                     + (", known-good" if ch["known_good"] else "") + f") — {who}")
    return lines


# --- the pass -------------------------------------------------------------------------


def _has_columns(db) -> bool:
    try:
        return any(r["name"] == "chains" for r in
                   db.fetchall("PRAGMA table_info(model_discoveries)"))
    except Exception:  # noqa: BLE001
        return False


def _candidates(db, catalog_id: Optional[str] = None) -> list[dict]:
    sql = ("SELECT catalog_id, display_name, modes, status FROM model_discoveries "
           "WHERE modes IS NOT NULL AND modes != '[]'")
    params: tuple = ()
    if catalog_id:
        sql += " AND catalog_id = ?"
        params = (catalog_id,)
    out = []
    for r in db.fetchall(sql, params):
        d = dict(r)
        try:
            d["modes"] = json.loads(d["modes"] or "[]")
        except ValueError:
            continue
        out.append(d)
    return out


def refresh_discovery_chains(*, db=None, dry_run: bool = False,
                             catalog_id: Optional[str] = None,
                             graph: Optional[Graph] = None) -> dict:
    """Derive (and, unless ``dry_run``, persist) every discovery's chains.

    Runs after model-suggestions (new candidates) and after model-store-scan
    (installed changed). Skips persisting cleanly before migration 178."""
    if db is None:
        from okuro.db import get_db

        db = get_db()
    g = graph or build_graph(db=db)
    schema = _has_columns(db)
    rows = []
    for cand in _candidates(db, catalog_id):
        chs = chains_for(cand, g)
        n_new = sum(1 for c in chs if c["new"])
        rows.append({"catalog_id": cand["catalog_id"],
                     "display_name": cand.get("display_name"),
                     "modes": cand["modes"], "new": n_new, "total": len(chs),
                     "chains": chs})
        if schema and not dry_run:
            db.execute(
                "UPDATE model_discoveries SET chains = ?, chains_new = ?, "
                "chains_total = ?, chains_checked_at = datetime('now') "
                "WHERE catalog_id = ?",
                (json.dumps(chs[:MAX_STORED]), n_new, len(chs), cand["catalog_id"]))
    # A row that LOST its modes (a re-classification found it is a detector,
    # a helper …) is no candidate any more; its stored chains are stale and
    # would still read as "unlocks N new chains". Cleared on a full pass.
    cleared = 0
    if schema and not dry_run and catalog_id is None:
        cur = db.execute(
            "UPDATE model_discoveries SET chains = '[]', chains_new = 0, "
            "chains_total = 0, chains_checked_at = datetime('now') "
            "WHERE (modes IS NULL OR modes = '[]') AND chains IS NOT NULL "
            "AND chains != '[]'")
        cleared = int(getattr(cur, "rowcount", 0) or 0)
    return {"status": "ok", "dry_run": dry_run, "persisted": schema and not dry_run,
            "candidates": len(rows), "cleared": cleared,
            "with_new": sum(1 for r in rows if r["new"]),
            "available_modes": M.ordered(g.available()),
            "rows": rows}


__all__ = [
    "CONTENT_TEXT_MODES", "SPEECH_IN", "SPEECH_OUT", "KNOWN_GOOD_CODE", "NOUN", "MEDIA_NOUN",
    "STATUS_LIVE", "STATUS_INSTALLED", "STATUS_CANDIDATE",
    "produces", "content_inputs", "edge_media", "is_refinement", "template_evidence",
    "node_members", "Graph", "build_graph", "chains_for", "chain_lines",
    "refresh_discovery_chains",
]
