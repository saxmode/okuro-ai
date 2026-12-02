# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: THE SEARCH METHOD of library discover — turn what a project needs
#   (gap-map needs: channel "work") and what the owner is into (profile
#   expertise, role domains, open thoughts, followed sources: channel
#   "interest") into 3-10 search Intents with keywords, vocabulary codes,
#   kinds and recency. One LLM call; cached per project until the signals
#   change; editable by the owner.
# index: limits | def collect_signals | def signals_hash | def build_prompt |
#        def build_intents | def build_intents_meta | def update_intent |
#        def fallback_intents | _normalize | _llm_intents | _needs | _expertise | _roles |
#        _thoughts | _followed
# AGENT_HEADER_END -->
"""Signals → Intents.

    collect_signals(project)   no LLM (runs the gap map once when it has no needs)
      needs     — latest gap map's distilled needs, MISSING and THIN first;
                  covered needs are dropped: the library already answers them
      expertise — profile.expertise.strong + .working
      roles     — roles bound to the project (projects.roles) and roles whose
                  shelf holds a file of the project, with domain + description
      thoughts  — the owner's newest open thoughts (this project or global)
      followed  — labels of followed link/collection sources (not creators:
                  a creator's label is a person, not a topic)
    build_intents(project)     ONE LLM call → 3..10 Intents, persisted with the
                               signals hash; reused until the hash moves

Channel (store.channel_of, derived from origin on read): an intent with a
``need:`` origin is "work"; every other one is "interest".

An intent the owner edited (update_intent) survives a rebuild. When the LLM
is unavailable the fallback builds one intent per need topic plus one for the
working-on expertise, with no vocabulary codes, flagged ``llm: false``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from typing import Any, Optional

from okuro.db import get_db
from okuro.library.discover import store

log = logging.getLogger("okuro.library.discover.intents")

MIN_INTENTS, MAX_INTENTS = 3, 10
MIN_KEYWORDS, MAX_KEYWORDS = 3, 8
KINDS = ("book", "textbook", "paper", "standard")
#: needs sent to the LLM (missing + thin first)
MAX_NEEDS = 20
#: role domain lines sent to the LLM
MAX_ROLES = 12
#: newest open thoughts sent to the LLM (each changes the signals hash → a rebuild)
MAX_THOUGHTS = 8
#: followed source labels sent to the LLM
MAX_FOLLOWED = 8
EDITABLE = ("keywords", "must_terms", "exclude_terms", "enabled", "topic", "kinds",
            "recency_years", "languages", "vocab")

_SYSTEM = (
    "You design library searches. Given what a project needs to know, what its owner "
    "already knows or is learning, and the domains of its expert roles, return search "
    "intents for OPEN-licence books, textbooks, papers and standards. Return ONLY a JSON "
    "array (no prose). Each item: {\"topic\": str, \"keywords\": [3-8 search terms incl. "
    "synonyms and the field's own vocabulary], \"must_terms\": [], \"exclude_terms\": [], "
    "\"vocab\": {\"thema\": [Thema subject codes], \"arxiv\": [arXiv categories like cs.CL], "
    "\"openstax_subjects\": [OpenStax subject names]}, \"kinds\": [book|textbook|paper|standard], "
    "\"recency_years\": int or null, \"languages\": [\"en\", ...], \"origin\": [need ids "
    "like n3, \"profile\", role ids, thought ids like t2, or \"followed\"], \"rationale\": one "
    "sentence}. "
    f"Give {MIN_INTENTS}-{MAX_INTENTS} items, most valuable first. Prefer the MISSING needs. "
    "Use recency_years for fast-moving fields (AI, security, web standards) and null for "
    "stable ones. Use standard only for protocols/formats; paper for research questions. "
    "Keep intents from needs (the project's work) apart from intents from expertise, roles, "
    "thoughts and followed sources (the owner's interests): give each its own origin. "
    "Never invent needs that are not in the input."
)


# --- signals ----------------------------------------------------------------------

def _clip(s: Any, n: int) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _needs(project: str, *, allow_run: bool) -> tuple[list[dict], int]:
    """[{id, topic, question, why, class}] from the latest gap map, missing/thin
    first, covered dropped. Runs the gap map when the project has no needs yet
    and ``allow_run`` (one LLM call — counted in the returned int)."""
    from okuro.library import gaps

    run = gaps.latest_gap_map(project)
    calls = 0
    if (not run or not run.get("needs")) and allow_run:
        try:
            res = gaps.run_gap_map(project, created_by="okuro.library.discover")
            run, calls = res["run"], int(res["run"].get("llm_calls") or 0)
        except Exception as exc:  # noqa: BLE001 — no needs is a weaker signal, not a failure
            log.info("discover: gap map for %s not run: %s", project, exc)
            run = None
    if not run:
        return [], calls
    cls = {r.get("question"): r.get("class") for r in run.get("coverage") or []}
    rank = {"missing": 0, "thin": 1, "unscored": 2, None: 2, "covered": 9}
    out = []
    for i, n in enumerate(run.get("needs") or [], start=1):
        c = cls.get(n.get("question"))
        if c == "covered":
            continue
        out.append({"id": f"n{i}", "topic": n.get("topic"), "question": n.get("question"),
                    "why": n.get("why_it_matters"), "class": c or "unscored"})
    out.sort(key=lambda n: rank.get(n["class"], 2))
    return out[:MAX_NEEDS], calls


def _labels(items) -> list[str]:
    if not isinstance(items, list):
        return []
    out = []
    for it in items:
        if isinstance(it, str):
            out.append(it)
        elif isinstance(it, dict) and (it.get("rule") or it.get("label") or it.get("name")):
            out.append(str(it.get("rule") or it.get("label") or it.get("name")))
    return [_clip(x, 120) for x in out if x.strip()]


def _expertise() -> dict:
    try:
        from okuro.yu.profile import get_profile_raw

        exp = (get_profile_raw() or {}).get("expertise") or {}
    except Exception as exc:  # noqa: BLE001
        log.info("discover: profile unreadable: %s", exc)
        exp = {}
    if not isinstance(exp, dict):
        return {"strong": [], "working": []}
    return {"strong": _labels(exp.get("strong")), "working": _labels(exp.get("working"))}


def _roles(project: str) -> list[dict]:
    db = get_db()
    ids: list[str] = []
    try:
        row = db.fetchone("SELECT roles FROM projects WHERE id = ?", (project,))
        raw = row["roles"] if row else None
        bound = json.loads(raw) if isinstance(raw, str) and raw else (raw or [])
        ids += [str(r) for r in bound if r]
    except Exception as exc:  # noqa: BLE001
        log.debug("discover: projects.roles unreadable: %s", exc)
    try:
        ids += [r["role_id"] for r in db.fetchall(
            "SELECT DISTINCT s.role_id FROM role_shelves s JOIN files f ON f.id = s.file_id "
            "WHERE f.project = ?", (project,))]
    except Exception as exc:  # noqa: BLE001 — role_shelves absent on an old DB
        log.debug("discover: role shelves unreadable: %s", exc)
    ids = list(dict.fromkeys(ids))[:MAX_ROLES]
    if not ids:
        return []
    qs = ",".join("?" * len(ids))
    rows = db.fetchall(f"SELECT role_id, domain, description FROM roles WHERE role_id IN ({qs})", tuple(ids))
    return [{"id": r["role_id"], "domain": r["domain"], "description": _clip(r["description"], 200)}
            for r in rows]


def _thoughts(project: str) -> list[dict]:
    """[{id: t1.., text}] — the newest open thoughts of this project or of
    none; ids are positional like need ids (n1..)."""
    try:
        rows = get_db().fetchall(
            "SELECT content FROM thoughts WHERE status = 'open' AND (project = ? OR project IS NULL) "
            "ORDER BY updated_at DESC, rowid DESC LIMIT ?", (project, MAX_THOUGHTS))
    except Exception as exc:  # noqa: BLE001 — no thoughts table is no signal, not a failure
        log.debug("discover: thoughts unreadable: %s", exc)
        return []
    out = [_clip(r["content"], 160) for r in rows]
    return [{"id": f"t{i}", "text": t} for i, t in enumerate((t for t in out if t), start=1)]


def _followed(project: str) -> list[str]:
    try:
        rows = get_db().fetchall(
            "SELECT label FROM sources WHERE enabled = 1 AND kind IN ('link', 'collection') "
            "AND label IS NOT NULL AND label != '' AND (project = ? OR project IS NULL) "
            "ORDER BY updated_at DESC LIMIT ?", (project, MAX_FOLLOWED))
    except Exception as exc:  # noqa: BLE001 — sources table absent on an old DB
        log.debug("discover: followed sources unreadable: %s", exc)
        return []
    return list(dict.fromkeys(_clip(r["label"], 80) for r in rows))


def collect_signals(project: str, *, allow_run: bool = True) -> dict:
    needs, calls = _needs(project, allow_run=allow_run)
    return {"needs": needs, "expertise": _expertise(), "roles": _roles(project),
            "thoughts": _thoughts(project), "followed": _followed(project), "llm_calls": calls}


def signals_hash(signals: dict) -> str:
    keys = ("needs", "expertise", "roles", "thoughts", "followed")
    body = json.dumps({k: signals.get(k) for k in keys if k in ("needs", "expertise", "roles")
                       or signals.get(k)}, sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()[:16]


def build_prompt(project: str, signals: dict) -> str:
    lines = [f"Project: {project}", "", "Needs (id · class · topic — question):"]
    for n in signals["needs"]:
        lines.append(f"- {n['id']} · {n['class']} · {n['topic']} — {n['question']}")
    if not signals["needs"]:
        lines.append("- (none recorded)")
    exp = signals["expertise"]
    lines += ["", "Owner expertise — strong (go deep, skip introductions): "
              + ("; ".join(exp["strong"]) or "(none)"),
              "Owner expertise — working on (introductions welcome): "
              + ("; ".join(exp["working"]) or "(none)"), "", "Roles (id · domain — description):"]
    lines += [f"- {r['id']} · {r['domain']} — {r['description']}" for r in signals["roles"]] or ["- (none)"]
    lines += ["", "Owner's open thoughts (id · text) — interests, not project needs:"]
    lines += [f"- {t['id']} · {t['text']}" for t in signals.get("thoughts") or []] or ["- (none)"]
    lines += ["", "Followed sources (origin \"followed\"): " + ("; ".join(signals.get("followed") or []) or "(none)")]
    return "\n".join(lines)


# --- normalise ----------------------------------------------------------------------

def _str_list(v, n: int, clip: int = 80) -> list[str]:
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list):
        return []
    out, seen = [], set()
    for x in v:
        s = _clip(x, clip)
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
    return out[:n]


def _normalize(item: dict, *, llm: bool) -> Optional[dict]:
    if not isinstance(item, dict):
        return None
    topic = _clip(item.get("topic"), 120)
    keywords = _str_list(item.get("keywords"), MAX_KEYWORDS)
    if not topic:
        return None
    if topic.lower() not in {k.lower() for k in keywords}:
        keywords = [topic] + keywords
    keywords = keywords[:MAX_KEYWORDS]
    vocab_in = item.get("vocab") if isinstance(item.get("vocab"), dict) else {}
    kinds = [k for k in _str_list(item.get("kinds"), 4, 20) if k in KINDS] or list(KINDS)
    rec = item.get("recency_years")
    try:
        rec = int(rec) if rec not in (None, "", "null") else None
    except (TypeError, ValueError):
        rec = None
    return {
        "id": item.get("id") or uuid.uuid4().hex[:12],
        "topic": topic,
        "keywords": keywords,
        "must_terms": _str_list(item.get("must_terms"), 4),
        "exclude_terms": _str_list(item.get("exclude_terms"), 6),
        "vocab": {"thema": _str_list(vocab_in.get("thema"), 6, 20),
                  "arxiv": _str_list(vocab_in.get("arxiv"), 6, 20),
                  "openstax_subjects": _str_list(vocab_in.get("openstax_subjects"), 4, 60)},
        "kinds": kinds,
        "recency_years": rec if rec and rec > 0 else None,
        "languages": _str_list(item.get("languages"), 4, 8) or ["en"],
        "origin": _str_list(item.get("origin"), 8, 60),
        "rationale": _clip(item.get("rationale"), 300),
        "enabled": bool(item.get("enabled", True)),
        "llm": llm,
    }


_STOP = set("a an the of for to in on and or with how what which why when is are be can do does "
            "should we our us it its this that from by at as into about vs".split())


def _terms(text: str, n: int) -> list[str]:
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9\-\+\.]{2,}", text or "") if w.lower() not in _STOP]
    return list(dict.fromkeys(words))[:n]


def fallback_intents(signals: dict) -> list[dict]:
    """Deterministic intents when the LLM is unavailable: one per need topic,
    one for the working-on expertise, one for the strong expertise."""
    out = []
    for n in signals["needs"][:MAX_INTENTS - 1]:
        kws = [n["topic"]] + _terms(n["question"], MAX_KEYWORDS - 1)
        out.append(_normalize({"topic": n["topic"], "keywords": kws, "origin": [n["id"]],
                               "rationale": f"From need {n['id']} ({n['class']}): {n['question']}"},
                              llm=False))
    exp = signals["expertise"]
    for label, terms in (("working on", exp["working"]), ("strong", exp["strong"])):
        if terms and len(out) < MAX_INTENTS:
            out.append(_normalize({"topic": f"Owner expertise — {label}", "keywords": terms[:MAX_KEYWORDS],
                                   "origin": ["profile"],
                                   "rationale": f"The owner's {label} areas from the profile."}, llm=False))
    thoughts = signals.get("thoughts") or []
    if thoughts and len(out) < MAX_INTENTS:
        terms = _terms(" ".join(t["text"] for t in thoughts), MAX_KEYWORDS)
        if terms:
            out.append(_normalize({"topic": "Owner's open thoughts", "keywords": terms,
                                   "origin": [t["id"] for t in thoughts],
                                   "rationale": "Terms from the owner's newest open thoughts."}, llm=False))
    return [i for i in out if i]


def tag_origins(intents: list[dict], signals: dict) -> list[dict]:
    """Make every origin a typed tag: ``need:<id>``, ``profile``,
    ``role:<id>``, ``thought:<id>`` or ``followed`` — a bare role id could
    look like anything. Unknown origins the LLM invented are dropped."""
    need_ids = {n["id"] for n in signals["needs"]}
    role_ids = {r["id"] for r in signals["roles"]}
    thought_ids = {t["id"] for t in signals.get("thoughts") or []}
    for it in intents:
        tags = []
        for o in it.get("origin") or []:
            o = str(o).strip()
            if o.startswith(("need:", "role:", "thought:")) or o in ("profile", "followed"):
                tags.append(o)
            elif o in need_ids:
                tags.append(f"need:{o}")
            elif o in role_ids:
                tags.append(f"role:{o}")
            elif o in thought_ids:
                tags.append(f"thought:{o}")
            elif o.lower() in ("profile", "expertise"):
                tags.append("profile")
            elif o.lower() in ("followed", "sources", "followed sources"):
                tags.append("followed")
        it["origin"] = list(dict.fromkeys(tags))
    return intents


def _llm_intents(project: str, signals: dict, *, timeout: int = 180) -> list[dict]:
    from okuro.bridge.invoke import invoke
    from okuro.resonance.ingest import _extract_json_span

    res = invoke(prompt=build_prompt(project, signals), system_prompt=_SYSTEM,
                 capability="standard", timeout=timeout)
    if not (isinstance(res, dict) and res.get("success")):
        raise RuntimeError(f"intent call failed: {(res or {}).get('error') or 'no answer'}")
    span = _extract_json_span(res.get("output") or "", "[", "]")
    try:
        data = json.loads(span)
    except (ValueError, TypeError):
        try:
            import json_repair
            data = json_repair.loads(span)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError("intent answer was not a JSON list") from exc
    out = [i for i in (_normalize(x, llm=True) for x in (data if isinstance(data, list) else [])) if i]
    if len(out) < 1:
        raise RuntimeError("intent answer held no usable intents")
    return out[:MAX_INTENTS]


# --- public -----------------------------------------------------------------------

def build_intents_meta(project: str, *, refresh: bool = False) -> tuple[list[dict], dict]:
    """``(intents, meta)``; meta = {llm_calls, from: cache|llm|fallback, source_hash, error?}."""
    signals = collect_signals(project)
    shash = signals_hash(signals)
    calls = signals["llm_calls"]
    current = store.list_intents(project)
    fresh = [i for i in current if not i["edited"]]
    if current and not refresh and all(i["source_hash"] == shash for i in current) and fresh:
        return current, {"llm_calls": calls, "from": "cache", "source_hash": shash}
    meta: dict = {"source_hash": shash}
    if not (signals["needs"] or signals["expertise"]["strong"] or signals["expertise"]["working"]
            or signals["roles"] or signals.get("thoughts") or signals.get("followed")):
        meta.update(llm_calls=calls, **{"from": "none"},
                    error="nothing to search for — no gap needs, profile expertise, roles, thoughts "
                          "or followed sources")
        return current, meta
    try:
        calls += 1
        intents = _llm_intents(project, signals)
        meta["from"] = "llm"
    except Exception as exc:  # noqa: BLE001 — the fallback keeps discover working
        log.info("discover: intents fall back for %s: %s", project, exc)
        intents = fallback_intents(signals)
        meta.update({"from": "fallback", "error": str(exc)})
    meta["llm_calls"] = calls
    return store.save_intents(project, tag_origins(intents, signals), shash), meta


def build_intents(project: str, *, refresh: bool = False) -> list[dict]:
    """The project's search intents — cached until its signals change."""
    return build_intents_meta(project, refresh=refresh)[0]


def update_intent(intent_id: str, patch: dict) -> dict:
    """Owner edit: keywords / must_terms / exclude_terms / enabled (and the
    other EDITABLE keys). Marks the intent edited — it survives rebuilds."""
    clean: dict = {}
    for k, v in (patch or {}).items():
        if k not in EDITABLE or v is None:
            continue
        if k in ("keywords", "must_terms", "exclude_terms", "languages"):
            clean[k] = _str_list(v, MAX_KEYWORDS if k == "keywords" else 6)
        elif k == "kinds":
            clean[k] = [x for x in _str_list(v, 4, 20) if x in KINDS] or list(KINDS)
        elif k == "enabled":
            clean[k] = bool(v)
        elif k == "recency_years":
            clean[k] = int(v) if str(v).isdigit() and int(v) > 0 else None
        elif k == "topic":
            if not _clip(v, 120):
                raise ValueError("topic cannot be empty")
            clean[k] = _clip(v, 120)
        elif k == "vocab" and isinstance(v, dict):
            clean[k] = {key: _str_list(v.get(key), 6, 60) for key in ("thema", "arxiv", "openstax_subjects")}
    if "keywords" in clean and not clean["keywords"]:
        raise ValueError("an intent needs at least one keyword")
    if not clean:
        raise ValueError(f"nothing to change — editable: {', '.join(EDITABLE)}")
    return store.patch_intent(intent_id, clean)


__all__ = ["collect_signals", "signals_hash", "build_prompt", "build_intents",
           "build_intents_meta", "update_intent", "fallback_intents"]
