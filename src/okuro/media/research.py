# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Research before writing, for EVERY Make (owner 2026-11-03,
#   decision 02e95ee6 (3)): words → research → a short visual description →
#   the Recipe's translator → the model. "Mexican sugar skull makeup" reaches
#   the writer with what the web says it LOOKS like. Lifted out of list runs
#   (media/prompt_sets/research keeps only how a list run finds its phrases).
#   * TERMS: free words have no slots — the term finder (the scope's own
#     writer: an isolation's local model, else the bridge) names the terms an
#     image / video model probably does not know; only terms that stand in
#     the words are kept. Remembered per words (prompt_research_terms).
#   * ROUNDS, NEVER OVERWRITTEN (binding): a term's first search is round 1;
#     "research again for more detail" DEEPENS it — new queries, more sources,
#     the earlier description merged with what they add — as a NEW round
#     (prompt_research_rounds, migration 241; an UPDATE is refused by a
#     trigger). The writer gets the latest round; the run records which.
#   * WHO SEARCHES: only the TERM leaves the computer, never the words; each
#     term passes the scope's word check first. Isolated (red): a new term is
#     searched only when the owner ticked it, and only the bundled SearXNG is
#     asked. Normal: new terms are searched on their own. Deepening is always
#     the owner's yes.
# index: SUMMARY_INSTRUCTION / DEEPEN_INSTRUCTION / TERMS_INSTRUCTION | key_of |
#        latest / rounds_of / known / pending | research (round 1) | deepen (a
#        new round) | find_terms | stored_terms (read only: what find_terms
#        remembers) | view (the chip) | notes (what the writer
#        gets + which round) | notes_at (exactly these rounds: a preview
#        ticket's) | choice_of (a request's research choice) |
#        researched_lists | AGAIN
# AGENT_HEADER_END -->
"""Research before writing: terms, rounds, the chip's view, the writer's notes."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Callable, Iterable, Optional

log = logging.getLogger("okuro.media.research")

#: Search results read per term (round 1) and per deepening round.
RESULTS = 5
DEEPEN_RESULTS = 8
#: At most this many terms of one request's words.
MAX_TERMS = 6
#: A term the finder names is at most this many words.
TERM_WORDS = 5
#: What the chip asks when a term (or a list) was researched already.
AGAIN = "Research again for more detail?"
#: Queries of a deepening round, after the plain term (round 1 asked that).
DEEPEN_QUERIES = ("{term} appearance", "{term} details close up", "what does {term} look like")

SUMMARY_INSTRUCTION = (
    "You turn web search results into a visual description of one term, for someone "
    "who writes prompts for an image model that may not know the term. Use ONLY what "
    "the results say. Answer in 3 to 5 plain sentences that let a painter draw it: what "
    "it is; its form and composition; its line work and colours; its typical motifs or "
    "parts; its material; how and where it is worn or placed. No people, no opinions, "
    "no history lessons. Describe only what the results say about how it LOOKS; never "
    "mention what they lack. If they say nothing about its look, answer exactly: UNKNOWN")
DEEPEN_INSTRUCTION = (
    "You make a visual description of one term richer, for someone who writes prompts "
    "for an image model. You get the description known so far and NEW web search "
    "results. Keep everything the known description says, add what the new results say "
    "about how it LOOKS — form, material, colours, patterns, details, how it is worn or "
    "placed — and correct nothing unless the results clearly say otherwise. Answer in 2 "
    "to 5 plain sentences, the description only. No people, no opinions, no history. If "
    "the new results add nothing about its look, answer exactly: NOTHING NEW")
TERMS_INSTRUCTION = (
    "You read the words someone gave an image or video model and name the terms in them "
    "that such a model probably does not know or would draw wrong: specific cultural "
    "items, garments, hairstyles, make-up, crafts, objects, foods, rituals, styles, "
    "places or trade names whose look must be looked up. Not everyday words (a dog, a "
    "red dress, a beach), not moods, not camera words. Copy each term exactly as it "
    "stands in the words, one per line, at most {max} terms, nothing else. If there is "
    "none, answer exactly: NONE")
_UNKNOWN = "UNKNOWN"
_NOTHING_NEW = "NOTHING NEW"
_NONE = "NONE"


def key_of(term: str) -> str:
    """The term as the store keys it: lower case, single spaces."""
    return " ".join(str(term or "").lower().split())


def _db(db=None):
    if db is not None:
        return db
    from okuro.extensions.isolation import scoped_db

    return scoped_db()


def _iso():
    from okuro.extensions.isolation import current

    return current()


# --- the store: rounds, never overwritten ----------------------------------------------

def _row(r) -> dict:
    d = dict(r)
    for k in ("queries", "sources"):
        try:
            d[k] = json.loads(d.get(k) or "[]")
        except (TypeError, ValueError):
            d[k] = []
    return d


def latest(terms: Iterable[str], *, db=None) -> dict[str, dict]:
    """``{key: the latest round}`` of the terms researched (its ``round``,
    ``brief`` — None = nothing usable — ``sources``, ``created_at``)."""
    keys = sorted({key_of(t) for t in terms if key_of(t)})
    if not keys:
        return {}
    marks = ",".join("?" for _ in keys)
    try:
        rows = _db(db).fetchall(
            "SELECT r.* FROM prompt_research_rounds r JOIN (SELECT key, MAX(round) AS n FROM "
            f"prompt_research_rounds WHERE key IN ({marks}) GROUP BY key) m "
            "ON r.key = m.key AND r.round = m.n", tuple(keys))
    except Exception as exc:  # noqa: BLE001 — no table here (an old store): nothing known
        log.debug("research rounds unreadable: %s", exc)
        return {}
    return {r["key"]: _row(r) for r in rows}


def rounds_of(term: str, *, db=None) -> list[dict]:
    """Every round of a term, oldest first."""
    try:
        rows = _db(db).fetchall("SELECT * FROM prompt_research_rounds WHERE key = ? "
                                "ORDER BY round", (key_of(term),))
    except Exception:  # noqa: BLE001
        return []
    return [_row(r) for r in rows]


def known(terms: Iterable[str], *, db=None) -> dict[str, Optional[str]]:
    """``{key: latest description}`` of the terms already researched."""
    return {k: r.get("brief") for k, r in latest(terms, db=db).items()}


def pending(terms: Iterable[str], *, db=None) -> list[str]:
    """The terms not researched yet — what a search would look up."""
    terms = list(terms)
    have = latest(terms, db=db)
    return [t for t in terms if key_of(t) and key_of(t) not in have]


def _add_round(d, term: str, *, brief: Optional[str], found: Optional[str], queries: list[str],
               sources: list[str], provider: str, summarizer: str,
               list_id: Optional[str] = None) -> int:
    """A NEW round of ``term`` — the next number; an INSERT, never an update
    (a race on the number fails one INSERT; it is tried once more)."""
    key = key_of(term)
    for _attempt in (1, 2):
        row = d.fetchone("SELECT COALESCE(MAX(round), 0) AS n FROM prompt_research_rounds "
                         "WHERE key = ?", (key,))
        n = int((row or {"n": 0})["n"]) + 1
        try:
            d.execute("INSERT INTO prompt_research_rounds (key, round, phrase, brief, found, "
                      "queries, sources, search_provider, summarizer, list_id) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                      (key, n, term, brief, found, json.dumps(queries), json.dumps(sources),
                       provider, summarizer, list_id))
            return n
        except Exception:  # noqa: BLE001 — another process took that number: the next one
            if _attempt == 2:
                raise
    return 0


# --- the web and the writer --------------------------------------------------------------

def _search(query: str, count: int = RESULTS) -> tuple[list[dict], str]:
    from okuro.websearch.search import web_search

    # an isolated scope asks only the bundled SearXNG: no account key travels
    provider = "searxng" if _iso() is not None else "auto"
    # the plain phrase: quoted (exact match) found 0 results for "Scandinavian
    # hair ornament", plain found 5 that describe one (measured 2026-11-03)
    resp = web_search(query, count=count, provider=provider)
    results = [{"title": r.title, "url": r.url, "snippet": r.snippet}
               for r in (getattr(resp, "results", None) or [])]
    return results, str(getattr(resp, "provider", None) or provider)


def _writer_call(message: str, system: str) -> tuple[str, str]:
    """One call to the writer's own model (the translator's route — an
    isolation's local writer): ``(text, "provider/model")``."""
    from okuro.inference import recipe_translator as RT
    from okuro.inference.prompt_assistant import for_make

    call = RT.INVOKE or RT._bridge_invoke
    kwargs = {"provider": RT.PROVIDER} if RT.PROVIDER else {}
    with for_make():                             # research only ever serves a Make
        named = RT.named_writer()
    if named is not None:
        kwargs = dict(zip(("provider", "model"), named))
    r = call(message, capability=RT.CAPABILITY, system_prompt=system,
             temperature=RT.TEMPERATURE, timeout=RT.TIMEOUT_S, tool=True, **kwargs)
    by = f"{r.get('provider') or ''}/{r.get('model') or ''}".strip("/")
    if not r.get("success"):
        raise RuntimeError(f"the writer failed: {r.get('error') or 'no answer'}")
    return RT._THINKING.sub("", str(r.get("output") or "")).strip(), by


def _lines(results: list[dict]) -> str:
    return "\n".join(f"{i}. {r['title']} — {r['snippet']} ({r['url']})"
                     for i, r in enumerate(results, 1))


def _summarize(term: str, results: list[dict]) -> tuple[Optional[str], str]:
    """The search results as 1–3 sentences about the look, or None."""
    if not results:
        return None, ""
    text, by = _writer_call(f"Term: {term}\n\nSearch results:\n{_lines(results)}",
                            SUMMARY_INSTRUCTION)
    if not text or text.strip(" .").upper() == _UNKNOWN:
        return None, by
    return " ".join(text.split())[:600], by


def _merge(term: str, brief: Optional[str], results: list[dict]) -> tuple[Optional[str], str]:
    """The known description made richer by new results, or None (nothing new)."""
    if not results:
        return None, ""
    text, by = _writer_call(
        f"Term: {term}\n\nKnown description:\n{brief or '(none yet)'}\n\n"
        f"New search results:\n{_lines(results)}", DEEPEN_INSTRUCTION)
    if not text or text.strip(" .").upper() in (_NOTHING_NEW, _UNKNOWN):
        return None, by
    return " ".join(text.split())[:1200], by


def _checked(term: str):
    """Inside an isolation the term passes the scope's word check first
    (raises when refused); the context in which its summary may run."""
    import contextlib

    from okuro.extensions.isolation import READS_RESEARCH, check_texts, checked_words

    iso = _iso()
    if iso is None:
        return contextlib.nullcontext()
    check_texts(iso, [term], reads=READS_RESEARCH)
    return checked_words(iso, [term], reads=READS_RESEARCH)


def research(terms: Iterable[str], *, db=None, list_of: Optional[dict] = None,
             search: Optional[Callable] = None, summarize: Optional[Callable] = None) -> dict:
    """ROUND 1 of every term not researched yet. Inside an isolation each
    term first passes the scope's word check (a refused one is never
    searched). One failing term never stops the others. ``list_of`` =
    ``{key: list id}`` (a list run's phrases). ``{"searched", "found",
    "refused", "failed", "rounds": {key: 1}}``."""
    search = search or _search
    summarize = summarize or _summarize
    d = _db(db)
    out: dict = {"searched": 0, "found": 0, "refused": [], "failed": [], "rounds": {}}
    for term in pending(terms, db=d):
        try:
            ctx = _checked(term)
        except Exception as exc:  # noqa: BLE001 — refused: never searched
            out["refused"].append(term)
            log.info("research: %r refused by the word check (%s)", term, exc)
            continue
        try:
            results, provider = search(term)
            with ctx:
                brief, by = summarize(term, results)
        except Exception as exc:  # noqa: BLE001 — that term goes without, said
            out["failed"].append(f"{term}: {exc}"[:300])
            continue
        n = _add_round(d, term, brief=brief, found=brief, queries=[term],
                       sources=[r.get("url") for r in results][:RESULTS], provider=provider,
                       summarizer=by, list_id=(list_of or {}).get(key_of(term)))
        out["searched"] += 1
        out["found"] += 1 if brief else 0
        out["rounds"][key_of(term)] = n
    return out


def deepen(terms: Iterable[str], *, db=None, list_of: Optional[dict] = None,
           search: Optional[Callable] = None, merge: Optional[Callable] = None,
           summarize: Optional[Callable] = None) -> dict:
    """"Research again for more detail" (the owner's yes): a NEW round of
    every term — new queries (:data:`DEEPEN_QUERIES`), more sources (results
    an earlier round already read are left out), the latest description
    merged with what they add. Earlier rounds and their sources stay as they
    are; a term never researched gets its round 1. A round whose results add
    nothing keeps the latest description (its own ``found`` None). Word
    check as :func:`research`. ``{"deepened", "refused", "failed", "rounds"}``."""
    look = search or (lambda q: _search(q, DEEPEN_RESULTS))
    merge = merge or _merge
    d = _db(db)
    terms = [t for t in terms if key_of(t)]
    have = latest(terms, db=d)
    fresh = [t for t in terms if key_of(t) not in have]
    out: dict = {"deepened": 0, "refused": [], "failed": [], "rounds": {}}
    if fresh:
        first = research(fresh, db=d, list_of=list_of, search=search, summarize=summarize)
        out["refused"] += first["refused"]
        out["failed"] += first["failed"]
        out["rounds"].update(first["rounds"])
    for term in [t for t in terms if key_of(t) in have]:
        last = have[key_of(term)]
        try:
            ctx = _checked(term)
        except Exception as exc:  # noqa: BLE001
            out["refused"].append(term)
            log.info("research: %r refused by the word check (%s)", term, exc)
            continue
        seen = {u for r in rounds_of(term, db=d) for u in r.get("sources") or []}
        queries = [q.format(term=term) for q in DEEPEN_QUERIES]
        try:
            results: list[dict] = []
            provider = ""
            for q in queries:
                got, provider = look(q)
                for r in got:
                    url = r.get("url")
                    if url not in seen and url not in {x.get("url") for x in results}:
                        results.append(r)
            with ctx:
                richer, by = merge(term, last.get("brief"), results[:DEEPEN_RESULTS])
        except Exception as exc:  # noqa: BLE001
            out["failed"].append(f"{term}: {exc}"[:300])
            continue
        n = _add_round(d, term, brief=richer or last.get("brief"), found=richer,
                       queries=queries, sources=[r.get("url") for r in results][:DEEPEN_RESULTS],
                       provider=provider, summarizer=by,
                       list_id=(list_of or {}).get(key_of(term)) or last.get("list_id"))
        out["deepened"] += 1
        out["rounds"][key_of(term)] = n
    return out


# --- the term finder: free words have no slots --------------------------------------------

def _terms_key(words: str, by: str) -> str:
    return hashlib.sha256(json.dumps({"words": " ".join(str(words).split()), "finder": by,
                                      "instruction": TERMS_INSTRUCTION},
                                     sort_keys=True).encode()).hexdigest()


def _read_terms(text: str, words: str) -> list[str]:
    """The finder's answer, read strictly: one term a line, each standing in
    the words (case and spaces aside), at most :data:`MAX_TERMS`."""
    if not text or text.strip(" .").upper() == _NONE:
        return []
    low = " ".join(str(words).lower().split())
    out: list[str] = []
    for line in text.splitlines():
        t = re.sub(r"^[\s>*_`\"'#\-•\d.)]+", "", line).strip(" \t*_`\"'.,;:")
        if not t or len(t.split()) > TERM_WORDS or key_of(t) not in low:
            continue
        if key_of(t) not in {key_of(x) for x in out}:
            out.append(t)
        if len(out) >= MAX_TERMS:
            break
    return out


#: Test seam: ``words -> terms`` instead of the writer (the suite sets one
#: that finds none, so a test's fake writer sees only the calls it expects).
FINDER: Optional[Callable[[str], list[str]]] = None


def _finder_key(words: str) -> tuple[str, str]:
    """``(key, by)``: where these words' terms are remembered — the words AND the
    finder that would answer (the same route ``_writer_call`` names)."""
    from okuro.inference import recipe_translator as RT

    from okuro.inference.prompt_assistant import for_make

    with for_make():
        by = "/".join(RT.route() or ("bridge", ""))
    return _terms_key(words, by), by


def _kept_terms(d, key: str) -> Optional[list[str]]:
    """The remembered answer under ``key``, or None when the finder was never asked."""
    try:
        row = d.fetchone("SELECT terms FROM prompt_research_terms WHERE key = ?", (key,))
    except Exception:  # noqa: BLE001 — no table (an old store): nothing remembered
        row = None
    if row:
        try:
            return list(json.loads(row["terms"] or "[]"))
        except (TypeError, ValueError):
            pass
    return None


def stored_terms(words: str, *, db=None) -> Optional[list[str]]:
    """The terms :func:`find_terms` REMEMBERS for these words, READ ONLY: no
    writer is asked and nothing is stored (class A11: opening a page never
    writes — the Make box's restored words are looked up, never researched).
    None = the finder was never asked for these words."""
    words = " ".join(str(words or "").split())
    if not words:
        return []
    if FINDER is not None:
        return list(FINDER(words))
    return _kept_terms(_db(db), _finder_key(words)[0])


def find_terms(words: str, *, db=None, finder: Optional[Callable[[str], str]] = None) -> list[str]:
    """The terms of free words an image / video model probably does not
    know (:data:`TERMS_INSTRUCTION`) — asked of the scope's own writer
    (inside an isolation: its local model, after its word check passed for
    the words), remembered per words. [] for no words or when the finder
    fails (the make goes on without research)."""
    words = " ".join(str(words or "").split())
    if not words:
        return []
    if FINDER is not None and finder is None:
        return list(FINDER(words))
    iso = _iso()
    d = _db(db)
    key, by = _finder_key(words)
    kept = _kept_terms(d, key)
    if kept is not None:
        return kept
    try:
        if finder is not None:
            text = finder(words)
        elif iso is not None:
            from okuro.extensions.isolation import READS_WORDS, check_texts, checked_words

            check_texts(iso, [words], reads=READS_WORDS)
            with checked_words(iso, [words], reads=READS_WORDS):
                text, by = _writer_call(words, TERMS_INSTRUCTION.format(max=MAX_TERMS))
        else:
            text, by = _writer_call(words, TERMS_INSTRUCTION.format(max=MAX_TERMS))
    except Exception as exc:  # noqa: BLE001 — no terms: the make goes on unresearched
        log.info("research: no terms found for the words (%s)", exc)
        return []
    terms = _read_terms(text, words)
    try:
        d.execute("INSERT OR IGNORE INTO prompt_research_terms (key, words, terms, finder) "
                  "VALUES (?, ?, ?, ?)", (key, words, json.dumps(terms), by))
    except Exception as exc:  # noqa: BLE001 — asked again next time
        log.debug("research terms not kept: %s", exc)
    return terms


# --- the chip, the writer's notes, a request's choice ------------------------------------

def where() -> str:
    return ("the bundled SearXNG (no account key) — only the term leaves this computer"
            if _iso() is not None else "okuro's web search — only the term leaves this computer")


def view(terms: Iterable[str], *, db=None) -> dict:
    """What the research chip shows for these terms: each one ``stored``
    (its latest round reused — ``round``, ``brief``) or ``new`` (to look
    up); ``auto`` — normal mode searches new terms on its own, an isolation
    only after the owner ticked them; ``ask`` = :data:`AGAIN` when any term
    was researched already (default: reuse); where the terms go."""
    terms = list(dict.fromkeys(t for t in terms if key_of(t)))
    have = latest(terms, db=db)
    rows = []
    for t in terms:
        r = have.get(key_of(t))
        rows.append({"term": t, "key": key_of(t), "state": "stored" if r else "new",
                     "round": r["round"] if r else None, "brief": r.get("brief") if r else None})
    stored = [r for r in rows if r["state"] == "stored"]
    return {"terms": rows, "auto": _iso() is None, "where": where(),
            "ask": AGAIN if stored else None, "stored": len(stored),
            "new": len(rows) - len(stored)}


def notes(terms: Iterable[str], *, db=None) -> tuple[list[str], list[dict]]:
    """``(notes, used)``: what the writer gets — ``"term: description"`` of
    each term's LATEST round that described it — and which round each note
    came from (``[{term, round}]``, for meta.run.prompt)."""
    terms = list(dict.fromkeys(t for t in terms if key_of(t)))
    have = latest(terms, db=db)
    out, used = [], []
    for t in terms:
        r = have.get(key_of(t))
        if r and r.get("brief"):
            out.append(f"{t}: {r['brief']}")
            used.append({"term": t, "round": int(r["round"])})
    return out, used


def notes_at(used: Iterable[dict], *, db=None) -> Optional[tuple[list[str], list[dict]]]:
    """``(notes, used)`` of EXACTLY these rounds (``[{term, round}]``, as
    :func:`notes` recorded them) — what a translate preview's writer got, so
    the Make that brings its ticket gets the same notes without searching or
    deepening again (Studio v2 S3ab). None when a round is not in the store
    (the ticket no longer holds)."""
    used = [u for u in (used or []) if isinstance(u, dict)]
    out, kept = [], []
    d = _db(db)
    for u in used:
        term = str(u.get("term") or "")
        try:
            row = d.fetchone("SELECT brief FROM prompt_research_rounds WHERE key = ? AND round = ?",
                             (key_of(term), int(u.get("round"))))
        except Exception as exc:  # noqa: BLE001 — no table / a bad round: no ticket
            log.debug("research round %r unreadable: %s", u, exc)
            return None
        if not row or not row.get("brief"):
            return None
        out.append(f"{term}: {row['brief']}")
        kept.append({"term": term, "round": int(u["round"])})
    return out, kept


def choice_of(research: Optional[dict], words: str) -> Optional[dict]:
    """A request's research choice, checked: ``{"terms", "search", "deepen"}``
    — the terms (each standing in the words, so the words' own check covers
    them), the new ones the owner ticked to search, the stored ones to
    research again. None = okuro decides (find the terms; normal mode
    searches new ones, an isolation only reuses). ``{"off": True}`` = no
    research for this request. Raises ``ValueError`` for a term that is not
    in the words."""
    if research is None:
        return None
    if not isinstance(research, dict):
        raise ValueError("research is {terms, search, deepen}")
    if research.get("off"):
        return {"off": True}
    low = " ".join(str(words or "").lower().split())

    def terms(name: str) -> list[str]:
        vals = research.get(name) or []
        if not isinstance(vals, list):
            raise ValueError(f"research.{name} is a list of terms")
        out = []
        for v in vals:
            t = " ".join(str(v or "").split())
            if not t:
                continue
            if key_of(t) not in low:
                raise ValueError(f"the research term “{t}” is not in the words")
            if key_of(t) not in {key_of(x) for x in out}:
                out.append(t)
        return out[:MAX_TERMS]

    chosen = terms("terms")
    search = [t for t in terms("search") if key_of(t) in {key_of(c) for c in chosen}]
    deep = [t for t in terms("deepen") if key_of(t) in {key_of(c) for c in chosen}]
    return {"terms": chosen, "search": search, "deepen": deep}


def researched_lists(list_ids: Iterable[str], *, db=None) -> set[str]:
    """The lists a list run researched a phrase of (a round names the list)."""
    ids = sorted({str(i) for i in list_ids if i})
    if not ids:
        return set()
    marks = ",".join("?" for _ in ids)
    try:
        rows = _db(db).fetchall("SELECT DISTINCT list_id FROM prompt_research_rounds WHERE "
                                f"list_id IN ({marks})", tuple(ids))
    except Exception:  # noqa: BLE001
        return set()
    return {r["list_id"] for r in rows}


__all__ = ["AGAIN", "DEEPEN_INSTRUCTION", "DEEPEN_QUERIES", "MAX_TERMS", "RESULTS",
           "SUMMARY_INSTRUCTION", "TERMS_INSTRUCTION", "choice_of", "deepen", "find_terms",
           "key_of", "known", "latest", "notes", "pending", "research", "researched_lists",
           "rounds_of", "stored_terms", "view", "where"]
