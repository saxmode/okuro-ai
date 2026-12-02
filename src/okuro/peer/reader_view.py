# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: THE reader view — the one people call every renderer makes: the
#   firewalled projection plus, per topic, depth / jargon / mode / basis.
# index:
#   constants (measured thresholds)
#   def match_topics
#   def topics_from_text
#   def person_view
#   def group_view
#   def reader_view
# AGENT_HEADER_END -->
"""The reader view — people owns everything about the reader.

The owner's ruling (2026-09-22): a consumer holds NO person logic. Prism,
translate and resonance send their topics — or their text — to one people call
and get back one view:

  * the FULL firewall projection (``cognitive_profile_for_llm``), copied whole,
    so a field added to the projection reaches every consumer without a
    consumer edit;
  * ``topics`` — per topic: the matched knowledge, how deep, how much jargon,
    whether to explain or skip the scaffolding, and the BASIS of that claim
    (measured / self-reported / extracted / assumed / unknown);
  * for a target group, the same shape merged by peer.group_merge.

THE ASYMMETRY EVERY RULE BELOW FOLLOWS. Expertise reversal is real but
lopsided (Tetzlaff et al. 2025, 60 studies): withholding support from a novice
costs far more than giving it to an expert. And tailoring subtracts (arXiv
2403.04979): the safe move for an expert is COMPRESS THE SCAFFOLDING, PRESERVE
THE PAYLOAD. So:

  * ``mode`` never drops content. ``skip`` means "no background, no
    definitions for this topic — keep every fact"; ``explain`` means "define
    terms, add an example"; ``default`` means neither.
  * a topic nothing matches is ``unknown`` and gets MORE support (``explain``,
    jargon no higher than neutral). It is never assumed expert.
  * an assumption (a job-title preset) is reported as ``assumed`` and can never
    produce ``skip`` or lift jargon above neutral, and a measured value always
    outranks it.
  * the matcher is noisy (measured below), so what a match may DO is graded:
    only an exact match, or a strong one on knowledge the person stated
    themselves, may skip scaffolding. Everything weaker is reported and acts
    like unknown.
"""

from __future__ import annotations

import logging
import math
import re
import statistics
from typing import Any, Iterable

log = logging.getLogger("okuro.peer.reader_view")


# ── the topic matcher — thresholds MEASURED, not guessed ────────────────────
#
# Score = z of cos(topic, label) against the topic's cosines to the 14 survey
# starter domains, with the topic embedded as an instruction query and the
# label raw (Qwen3-Embedding is asymmetric). Measured 2026-09-22 on 74 topics
# (43 from the stored prism topic maps, 31 written for coverage incl. it/de)
# x 19 knowledge labels of the three persons who carry knowledge data,
# author-labelled (the labels are judgement, not measurement):
#
#   raw cosine            best F1 0.61 on the written set, 0.00 when that
#                         threshold is applied to the stored deck titles —
#                         single-word labels ("strategy", "product") match
#                         everything at 0.5-0.67
#   this score            cross-split F1 0.57-0.61, threshold stable 1.3-1.5
#     z >= 1.8            precision 0.57, recall 0.58   -> MATCH_Z
#     z >= 2.4            precision 0.71, recall 0.34   -> STRONG_Z
#
# Precision tops out near 0.7 with this model, so a match alone is not proof.
# The dominant false match is a POLYSEMOUS free-text area: an extracted
# "networking / partner ecosystems" (business networking) strong-matches rack
# servers and Kubernetes at z 2.5-3.3. A domain-agreement filter against the
# panel did not separate them (strong-tier precision 0.71 -> 0.70). So what a
# match may DO is graded by how much it can be trusted:
#
#   full    exact, or strong on self-authored knowledge (survey / negotiated)
#           -> may skip the scaffolding and use the area's jargon
#   partial strong on extracted knowledge (a file the person did not fill in)
#           -> may move explain to default, jargon capped at neutral
#   report  weak, or assumed -> reported with its basis, acts like unknown
CALIBRATED_MODEL = "Qwen/Qwen3-Embedding-0.6B"
MATCH_Z = 1.8
STRONG_Z = 2.4
_INSTRUCTION = "Identify the subject area of expertise needed to understand this topic"

# Stored depth is 0-5 (survey: shrunk 0.85*d + 0.375; files: as extracted).
# Survey anchors: 2 "can follow a conversation" -> 2.08, 3 "can use it with
# help" -> 2.93, 4 "use it independently" -> 3.78.
EXPLAIN_BELOW = 2.5
SKIP_FROM = 3.75
NEUTRAL_JARGON = 3
_ASSUMED_DEPTH = {"expert": 4.0, "working": 3.0, "variable": None}
_STALE = ("rusty", "long ago")

MAX_TEXT_TOPICS = 6
_CHUNK_WIDTH = 320
_MAX_CHUNKS = 24

# Weakest last. A group topic reports the weakest basis among its members.
BASIS_ORDER = ("measured", "self-reported", "extracted", "assumed", "unknown")


# ── embedding seam ──────────────────────────────────────────────────────────

_PANEL_CACHE: dict[tuple[str, str], list[float]] = {}


def _embed_texts(texts: list[str]) -> list[list[float]]:
    """One batched call to the embed service. Tests replace this."""
    from okuro.embed.client import embed

    return embed(texts)


def _embed_model() -> str:
    from okuro.embed.client import _TIER_SPEC

    return _TIER_SPEC.model_id


def _as_query(text: str) -> str:
    # The same wrapper embed_query applies, inlined so queries batch into one
    # call. The thresholds above were measured with it.
    return f"Instruct: {_INSTRUCTION}\nQuery: {text}"


def _unit(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / norm for x in vec]


def _dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _panel_labels() -> list[str]:
    from okuro.peer.survey_topics import topic_keys, topic_label

    return [topic_label(k) for k in topic_keys()]


def _score_matrix(queries: list[str], labels: list[str]) -> list[list[float]] | None:
    """z-scores [query][label], or None when the embedder is unusable.

    Refuses (None) on a model the thresholds were not measured on: a z of 1.8
    on another model is a number nobody has checked.
    """
    if not queries or not labels:
        return [[] for _ in queries]
    try:
        model = _embed_model()
        if model != CALIBRATED_MODEL:
            return None
        panel = _panel_labels()
        missing = [p for p in panel if (model, p) not in _PANEL_CACHE]
        texts = [_as_query(q) for q in queries] + list(labels) + missing
        vecs = [_unit(v) for v in _embed_texts(texts)]
        q_vecs, rest = vecs[:len(queries)], vecs[len(queries):]
        l_vecs = rest[:len(labels)]
        for p, v in zip(missing, rest[len(labels):]):
            _PANEL_CACHE[(model, p)] = v
        p_vecs = [_PANEL_CACHE[(model, p)] for p in panel]
    except Exception as exc:  # noqa: BLE001 — EmbeddingsUnavailable, timeouts, bad payloads
        log.warning("reader view: embedder unavailable (%s) — exact matching only", exc)
        return None
    out: list[list[float]] = []
    for q in q_vecs:
        ref = [_dot(q, p) for p in p_vecs]
        mu, sd = statistics.fmean(ref), statistics.pstdev(ref) or 1e-6
        out.append([(_dot(q, lv) - mu) / sd for lv in l_vecs])
    return out


def _same(a: str, b: str) -> bool:
    from okuro.peer.survey_topics import topic_key

    ka, kb = topic_key(a), topic_key(b)
    if ka and kb:
        return ka == kb
    return a.strip().casefold() == b.strip().casefold()


def match_topics(
    topics: list[str], labels: list[str], *, exact_only: bool = False
) -> tuple[list[list[dict[str, Any]]], str]:
    """Which labels each topic matches, strongest first.

    Returns ``(per_topic, matcher)``: for each topic a list of
    ``{"index", "score", "match"}`` with ``match`` in exact | strong | weak
    (``score`` is None for an exact match), and ``matcher`` = ``"embed"`` or
    ``"exact-only"`` when the embed service is down or uncalibrated — or when
    the caller asked for ``exact_only`` (no embed call: the owner's disclosure).
    """
    from okuro.peer.survey_topics import topic_label

    exact = [[j for j, lab in enumerate(labels) if _same(t, lab)] for t in topics]
    need = [i for i, hits in enumerate(exact) if len(hits) < len(labels)]
    # Keys embed as their label ("data_analytics" -> "Data & analytics").
    if not need:
        scores: list[list[float]] | None = []
    elif exact_only:
        scores = None
    else:
        scores = _score_matrix([topic_label(topics[i]) for i in need],
                               [topic_label(lab) for lab in labels])
    matcher = "exact-only" if scores is None else "embed"
    by_topic = dict(zip(need, scores or []))

    out: list[list[dict[str, Any]]] = []
    for i, t in enumerate(topics):
        hits = [{"index": j, "score": None, "match": "exact"} for j in exact[i]]
        for j, z in enumerate(by_topic.get(i, [])):
            if j in exact[i] or z < MATCH_Z:
                continue
            hits.append({"index": j, "score": round(z, 2),
                         "match": "strong" if z >= STRONG_Z else "weak"})
        hits.sort(key=lambda h: (h["match"] != "exact", -(h["score"] or 0.0)))
        out.append(hits)
    return out, matcher


_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")


def _chunks(text: str) -> list[str]:
    parts = [p.strip() for p in _SPLIT.split(text or "") if p and p.strip()]
    chunks: list[str] = []
    buf = ""
    for part in parts:
        if buf and len(buf) + len(part) + 1 > _CHUNK_WIDTH:
            chunks.append(buf)
            buf = part
        else:
            buf = f"{buf} {part}".strip()
    if buf:
        chunks.append(buf)
    return chunks[:_MAX_CHUNKS]


def _detect(text: str, candidates: Iterable[str]) -> tuple[list[tuple[str, float]], str]:
    """``([(candidate, best z), ...], matcher)``, strongest first."""
    from okuro.peer.survey_topics import topic_label

    cands = list(dict.fromkeys(c for c in candidates if isinstance(c, str) and c.strip()))
    chunks = _chunks(text)
    if not cands or not chunks:
        return [], "embed"
    scores = _score_matrix(chunks, [topic_label(c) for c in cands])
    if scores is None:
        return [], "exact-only"
    best = [max(row[j] for row in scores) for j in range(len(cands))]
    ranked = sorted(((b, c) for b, c in zip(best, cands) if b >= MATCH_Z), reverse=True)
    return [(c, round(b, 2)) for b, c in ranked][:MAX_TEXT_TOPICS], "embed"


def topics_from_text(text: str, candidates: Iterable[str]) -> list[str]:
    """The candidate topics a text touches — no LLM call, one embed call.

    Every chunk of the text is scored against every candidate with the same
    score and threshold as match_topics; a candidate counts when any chunk
    reaches MATCH_Z. Strongest first, at most MAX_TEXT_TOPICS. ``[]`` when the
    text is empty or the embedder is unusable (the view then reports no
    topics rather than guessing).
    """
    return [c for c, _ in _detect(text, candidates)[0]]


# ── one reader, per topic ───────────────────────────────────────────────────

def _global_jargon(profile: dict[str, Any]) -> tuple[int, bool]:
    """(jargon, observed). A prior (role seed) is not an observation."""
    from okuro.peer.cognitive_profile import PRIOR_CONFIDENCE_THRESHOLD, slider

    rating = (profile.get("slider_confidence") or {}).get("jargon")
    observed = not isinstance(rating, (int, float)) or rating >= PRIOR_CONFIDENCE_THRESHOLD
    return slider(profile, "jargon"), observed


def _candidates(profile: dict[str, Any], provenance: dict[str, Any]) -> list[dict[str, Any]]:
    """Everything a topic can match for this person, with where it came from."""
    out: list[dict[str, Any]] = []
    for area in profile.get("knowledge_areas") or []:
        if isinstance(area, dict) and area.get("area"):
            out.append({"kind": "area", "label": str(area["area"]), "entry": area,
                        **(provenance.get("knowledge_areas") or {"basis": "assumed", "confidence": 0.3})})
    for weak in profile.get("weaknesses") or []:
        if isinstance(weak, dict) and weak.get("area"):
            out.append({"kind": "weak_spot", "label": str(weak["area"]), "entry": weak,
                        **(provenance.get("weaknesses") or {"basis": "assumed", "confidence": 0.3})})
    assumed = provenance.get("expertise_level") or {}
    for domain, level in (assumed.get("levels") or {}).items():
        out.append({"kind": "assumed", "label": domain, "entry": {"level": level},
                    "basis": "assumed", "confidence": assumed.get("confidence", 0.3)})
    return out


def _person_topic(topic: str, hits: list[dict[str, Any]], cands: list[dict[str, Any]],
                  profile: dict[str, Any]) -> dict[str, Any]:
    """One topic for one reader. The rules are the module docstring's asymmetry."""
    from okuro.peer.survey_topics import topic_label

    global_jargon, observed = _global_jargon(profile)
    jargon_required = (profile.get("value_usage") or {}).get("jargon") == "required"
    by_kind: dict[str, dict[str, Any]] = {}
    for hit in hits:
        by_kind.setdefault(cands[hit["index"]]["kind"], hit)

    depth: float | None = None
    mode, basis, confidence, match, area_label = "explain", "unknown", 0.0, None, None
    jargon = min(global_jargon, NEUTRAL_JARGON)

    # Measured knowledge first; an assumption only when nothing else matched.
    chosen = by_kind.get("weak_spot") or by_kind.get("area") or by_kind.get("assumed")
    if chosen:
        cand = cands[chosen["index"]]
        match, basis, confidence = chosen["match"], cand["basis"], cand["confidence"]
        area_label = cand["label"]
        full = match == "exact" or (match == "strong" and basis in ("measured", "self-reported"))
        partial = match == "strong" and basis == "extracted"
        area_hit = by_kind.get("area")
        area = cands[area_hit["index"]]["entry"] if area_hit else {}
        raw_depth = area.get("depth")
        depth = float(raw_depth) if isinstance(raw_depth, (int, float)) else None
        raw_jargon = area.get("jargon")
        area_jargon = int(raw_jargon) if isinstance(raw_jargon, (int, float)) else None
        if area_jargon is None:
            area_jargon = global_jargon if observed else min(global_jargon, NEUTRAL_JARGON)
        if cand["kind"] == "weak_spot":
            # The person named it themselves: their mode wins once the match is
            # trustworthy, and a weak spot never reads above neutral vocabulary.
            wants_skip = cand["entry"].get("mode") == "skip"
            mode = "skip" if wants_skip and match in ("exact", "strong") else "explain"
            jargon = min(area_jargon, NEUTRAL_JARGON)
        elif cand["kind"] == "area":
            stale = area.get("recency") in _STALE
            if not (full or partial) or (depth is not None and depth < EXPLAIN_BELOW):
                mode = "explain"
            elif full and depth is not None and depth >= SKIP_FROM and not stale:
                mode = "skip"
            else:
                mode = "default"
            jargon = area_jargon if full else min(area_jargon, NEUTRAL_JARGON)
        else:  # assumed — reported, never allowed to lower support
            depth = _ASSUMED_DEPTH.get(cand["entry"].get("level"))
    if jargon_required:
        # "Expert vocabulary is a requirement, not a preference": no topic
        # rule may floor it.
        jargon = max(jargon, global_jargon)

    matches = [
        {"area": cands[h["index"]]["label"], "kind": cands[h["index"]]["kind"],
         "score": h["score"], "match": h["match"], "basis": cands[h["index"]]["basis"]}
        for h in hits[:3]
    ]
    return {
        "topic": topic,
        "label": topic_label(topic),
        "area": area_label,
        "basis": basis,
        "match": match,
        "depth": round(depth, 2) if depth is not None else None,
        "jargon": int(jargon),
        "mode": mode,
        "confidence": round(float(confidence), 3),
        "matches": matches,
    }


def _topic_candidates(cands: list[dict[str, Any]]) -> list[str]:
    """What a text is scanned for: the 14 survey domains plus the reader's own
    areas and weak spots. Assumed domains are left out — they can only ever be
    reported, so scanning for them adds lines and no behaviour."""
    from okuro.peer.survey_topics import topic_keys

    return [*topic_keys(), *(c["label"] for c in cands if c["kind"] != "assumed")]


def _person_topics(profile: dict[str, Any], provenance: dict[str, Any],
                   topics: list[str] | None, text: str | None,
                   scanned: dict[str, float] | None = None, *,
                   exact_only: bool = False) -> tuple[list[dict[str, Any]], str]:
    """Topic views for one reader. ``scanned`` = topics a caller already found
    in a text, with the scan's score (a group scans once for all members).
    ``exact_only`` matches without the embedder (match_topics)."""
    cands = _candidates(profile, provenance)
    wanted = list(topics or [])
    scanned = dict(scanned or {})
    detected = "embed"
    if text:
        found, detected = _detect(text, _topic_candidates(cands))
        scanned.update({c: z for c, z in found if c not in wanted})
        wanted.extend(c for c, _ in found)
    wanted = list(dict.fromkeys(t for t in wanted if isinstance(t, str) and t.strip()))
    if not wanted:
        return [], detected
    hits, matcher = match_topics(wanted, [c["label"] for c in cands], exact_only=exact_only)
    matcher = detected if detected != "embed" else matcher
    for i, topic in enumerate(wanted):
        if topic in scanned:
            # Found by scanning the text, so the scan IS the match: an area
            # detected in the text and then compared with itself is not an
            # exact match, it is a match of the scan's strength. Without this
            # a noisy scan would launder into full trust (measured: a
            # "tools" area detected at z 4.2 in texts about CLI tools).
            z = scanned[topic]
            grade = "strong" if z >= STRONG_Z else "weak"
            hits[i] = [dict(h, score=z, match=grade) if h["match"] == "exact" else h
                       for h in hits[i]]
    return [_person_topic(t, h, cands, profile) for t, h in zip(wanted, hits)], matcher


def person_view(
    person_id: str,
    topics: list[str] | None = None,
    *,
    lens_key: str | None = None,
    text: str | None = None,
) -> dict[str, Any]:
    """The reader view for ONE person. ``{}`` when the person is missing.

    A consumer that can only ever address a person (person_translate) calls
    this directly, so its static seam covers exactly what it can run; the
    output is what :func:`reader_view` returns for the same id.
    """
    from okuro.peer.cognitive_profile import (
        cognitive_profile_for_llm,
        knowledge_provenance_for_llm,
    )

    profile = cognitive_profile_for_llm(person_id, lens_key)
    if not profile:
        return {}
    view = dict(profile)
    view["recipient_kind"] = "person"
    try:
        view["topics"], view["matcher"] = _person_topics(
            profile, knowledge_provenance_for_llm(person_id), topics, text)
    except Exception as exc:  # noqa: BLE001 — the view must never break a render
        log.warning("reader view: topic evaluation failed (%s)", exc)
        view["topics"], view["matcher"] = [], "error"
    return view


# ── the owner's disclosure ──────────────────────────────────────────────────


def render_disclosure(person_id: str) -> dict[str, Any]:
    """OWNER LEVEL ONLY — the topic lines a text render can send beyond the
    profile's instruction lines, and whether renders refuse (PEOPLE-PORT W1,
    critique H2, review m1/m3).

    ``topic_lines``: EXACTLY the lines a text scan can produce. The translator
    (person_view(text=)) scans a text for :func:`_topic_candidates` — the 14
    survey topics plus the person's own areas and weak spots, never an assumed
    domain by itself — and sends one line per topic found, built by
    translate._topic_lines. So: one entry per scan target, built by the same
    _person_topics + _topic_lines, graded as a strong scan hit (a text clearly
    about the topic). ``{label, says, basis}``: the prompt prints
    ``"  - {label}: {says}"``. A survey topic nothing matches gets the
    "nothing known" line (basis ``unknown``); an assumed domain counts only
    where it IS a survey topic. Matching here is exact-only (no embed call), so
    a text topic the embedder finds close to an area may be sent with that
    area's line instead — the words file says so.

    ``render_refusal``: ``{kinds, surfaces}`` when a v1 safety constraint
    stops renders — the gates' own rule (enforce_constraints: an unsupported
    kind under ``people.strict``), per surface of cognitive_profile.RENDER_GATES
    with that surface's own SUPPORTED_CONSTRAINTS. ``None`` when nothing refuses.

    Both come from the v1 projection, which the N1 hold-out does not cover
    (memory 230fa924). Names knowledge labels and constraint kinds, so it is
    served only on the owner profile read.
    """
    import importlib

    from okuro.peer.cognitive_profile import (
        RENDER_GATES,
        cognitive_profile_for_llm,
        knowledge_provenance_for_llm,
        unsupported_constraints,
    )
    from okuro.peer.flags import people_strict_enabled
    from okuro.peer.translate import _topic_lines

    profile = cognitive_profile_for_llm(person_id)
    if not profile:
        return {"topic_lines": [], "render_refusal": None}
    provenance = knowledge_provenance_for_llm(person_id)
    targets = list(dict.fromkeys(_topic_candidates(_candidates(profile, provenance))))
    views, _ = _person_topics(profile, provenance, targets, None,
                              scanned={t: STRONG_Z for t in targets}, exact_only=True)
    lines: list[dict[str, Any]] = []
    for view in views:
        built = _topic_lines([view])
        if not built:
            continue
        prefix = f"  - {view['label']}: "
        line = built[-1]
        lines.append({"label": view["label"],
                      "says": line[len(prefix):] if line.startswith(prefix) else line.strip(),
                      "basis": view["basis"]})
    kinds: set[str] = set()
    surfaces: list[str] = []
    if people_strict_enabled():
        for surface, module in RENDER_GATES:
            missing = unsupported_constraints(
                profile, importlib.import_module(module).SUPPORTED_CONSTRAINTS)
            if missing:
                kinds.update(missing)
                surfaces.append(surface)
    refusal = {"kinds": sorted(kinds), "surfaces": surfaces} if surfaces else None
    return {"topic_lines": lines, "render_refusal": refusal}


# ── a group ─────────────────────────────────────────────────────────────────

def _group_topic(topic: str, members: list[dict[str, Any]],
                 required_jargon: list[int]) -> dict[str, Any]:
    """One topic for a group: serve the least expert member, drop nothing.

    * depth  — the weakest member's; a member who does not know the topic is
      the weakest, so any unknown member makes the group depth unknown.
    * mode   — ``explain`` if any member needs it; ``skip`` only when every
      member skips (skipping is the only mode that removes scaffolding).
    * jargon — the lowest member's, EXCEPT a member whose jargon is
      ``required`` holds theirs ("required never floors"); the clash is named
      in ``conflicts`` instead of being resolved silently.
    * basis / confidence — the weakest member's.
    """
    from okuro.peer.survey_topics import topic_label

    depths = [m["depth"] for m in members]
    known = [d for d in depths if d is not None]
    modes = {m["mode"] for m in members}
    floor = min(m["jargon"] for m in members)
    held = max(required_jargon) if required_jargon else floor
    return {
        "topic": topic,
        "label": topic_label(topic),
        "basis": max((m["basis"] for m in members), key=BASIS_ORDER.index),
        "depth": min(known) if len(known) == len(depths) else None,
        "jargon": max(floor, held),
        "mode": "explain" if "explain" in modes else ("skip" if modes == {"skip"} else "default"),
        "confidence": min(m["confidence"] for m in members),
        "members_known": sum(1 for m in members if m["basis"] != "unknown"),
        "depth_range": [min(known), max(known)] if known else None,
        "conflicts": ["jargon"] if held > floor else [],
    }


def group_view(
    group_id: str,
    topics: list[str] | None = None,
    *,
    lens_key: str | None = None,
    text: str | None = None,
) -> dict[str, Any]:
    """The reader view for a target group. ``{}`` when the group is missing.

    Same shape as a person's, merged by peer.group_merge, plus ``group``:
    ``{member_count, profiled, generic, policy}``. No member id, name or
    organisation enters it. A group with no profiled member is GENERIC: its
    role-class seed, every axis a prior, every topic unknown.
    """
    from okuro.peer.cognitive_profile import (
        CognitiveProfile,
        cognitive_profile_for_llm,
        knowledge_provenance_for_llm,
        role_default_sliders,
    )
    from okuro.peer.group_merge import merge_projections
    from okuro.peer.target_groups import group_by_ref, member_ids

    group = group_by_ref(group_id)
    if not group:
        return {}
    ids = member_ids(group["id"])
    members = []
    for pid in ids:
        profile = cognitive_profile_for_llm(pid, lens_key)
        if profile:
            members.append((profile, knowledge_provenance_for_llm(pid)))

    wanted = list(topics or [])
    if not members:
        import json as _json

        seed = (_json.loads(group["seed_sliders"]) if group.get("seed_sliders")
                else role_default_sliders(group.get("role_class")))
        view = CognitiveProfile(
            sliders=seed, slider_confidence={axis: 0.4 for axis in seed},
        ).model_dump(exclude_none=True)
        policy: dict[str, Any] = {}
        matcher = "embed"
        if text:
            from okuro.peer.survey_topics import topic_keys

            found, matcher = _detect(text, topic_keys())
            wanted.extend(c for c, _ in found)
        wanted = list(dict.fromkeys(t for t in wanted if isinstance(t, str) and t.strip()))
        # Nobody profiled: every topic is unknown for everyone.
        view["topics"] = [_group_topic(t, [_person_topic(t, [], [], view)], []) for t in wanted]
        view["matcher"] = matcher
    else:
        view, policy = merge_projections([p for p, _ in members])
        matcher = "embed"
        scanned: dict[str, float] = {}
        if text:
            cands = [c for p, prov in members for c in _candidates(p, prov)]
            found, matcher = _detect(text, _topic_candidates(cands))
            scanned = {c: z for c, z in found if c not in wanted}
            wanted.extend(c for c, _ in found)
        wanted = list(dict.fromkeys(t for t in wanted if isinstance(t, str) and t.strip()))
        rows: list[list[dict[str, Any]]] = [[] for _ in wanted]
        required: list[int] = []
        try:
            for profile, prov in members:
                member_topics, matcher_m = _person_topics(profile, prov, wanted, None, scanned)
                matcher = matcher_m if matcher_m != "embed" else matcher
                for i, t in enumerate(member_topics):
                    rows[i].append(t)
                if (profile.get("value_usage") or {}).get("jargon") == "required":
                    required.append(_global_jargon(profile)[0])
            view["topics"] = [_group_topic(t, r, required) for t, r in zip(wanted, rows)]
        except Exception as exc:  # noqa: BLE001
            log.warning("reader view: group topic evaluation failed (%s)", exc)
            view["topics"], matcher = [], "error"
        view["matcher"] = matcher
    view["recipient_kind"] = "group"
    view["group"] = {
        "member_count": len(ids),
        "profiled": len(members),
        "generic": not members,
        "policy": policy,
    }
    return view


def _is_person(recipient: str) -> bool:
    from okuro.db import get_db

    try:
        return bool(get_db().fetchone(
            "SELECT 1 FROM persons WHERE id = ? AND active = 1", (recipient,)))
    except Exception:  # noqa: BLE001
        return False


def reader_view(
    recipient: str,
    topics: list[str] | None = None,
    *,
    lens_key: str | None = None,
    text: str | None = None,
) -> dict[str, Any]:
    """THE call: who reads, and how each topic should reach them.

    ``recipient`` is a person id or a target-group id (a person wins on a
    clash). ``topics`` are deck topics — keys or free text; ``text`` is scanned
    for further topics (no LLM call). ``lens_key`` selects a context lens.
    ``{}`` when the recipient is neither. Safety constraints travel in the view
    and the renderer enforces them (``enforce_constraints``), as before.
    """
    if not recipient or not str(recipient).strip():
        return {}
    if _is_person(recipient):
        return person_view(recipient, topics, lens_key=lens_key, text=text)
    return group_view(recipient, topics, lens_key=lens_key, text=text)


__all__ = [
    "MATCH_Z",
    "STRONG_Z",
    "match_topics",
    "topics_from_text",
    "person_view",
    "group_view",
    "reader_view",
]
