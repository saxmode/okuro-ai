# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: THE FACT CHECK (Film plan A3). A kept person, place or look
#          (media/studio_cast) carries "facts that must hold" ("red wool coat",
#          "sunglasses on the nose"). Identity crosses stages only as words, and
#          words drift through a Recipe's translator (SVI audit 2026-11-09:
#          sunglasses moved to the forehead, a flashlight added). Before a
#          Studio Make step that takes a kept thing, the runner (jobs/
#          studio_flow) asks the translate preview for the FINAL words the Make
#          will send and compares them here against the kept facts — no model:
#          a deterministic, explainable rule. LOST: a fact of a thing the step
#          takes BY WORDS is not in the final words. CHANGED: a fact's colour /
#          material / pattern / length / place-on-the-body word, or its garment
#          / eyewear / headwear / footwear word, was replaced by another value
#          of the same family that the words before translation did not have.
#          Either parks the step (hold you, plain words); the person edits the
#          words or says MAKE ANYWAY, recorded on the take and honoured for the
#          same request (and on the node's later takes of it). Which kept
#          things a step takes is read from the data: a film step's pinned
#          `keeps` (media/studio_film_plan), a kept picture among the step's
#          files (exact), a role Maker's role given a kept picture (its badge).
# index:
#   STOP / NEGATIONS / SPLIT_WORDS / SAME (spellings) / FAMILIES / ATTRIBUTES / OBJECTS
#   tokens · stem · same_word · clauses · parts (a fact's key words) · holds · changes
#   check (lost / changed) · says_of · CANNOT_SEE
#   keeps: by_picture · kept_as (THE rule: a role takes a kept thing) · with_facts (how a line
#   carries them) · keeps_of (pinned + pictures + role badges) · merge
#   the take: request_key · prior_anyway · anyway_covers · record · make_anyway · public
# AGENT_HEADER_END -->
"""Kept facts against the final words of a Make step — the rule, the keeps, the take."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

# --- the rule's vocabulary (data, so the rule stays explainable) ----------------------------

#: words that carry no fact: articles, pronouns, prepositions, "wearing"-verbs
STOP = frozenset("""
a an the this that these those some any each every one its it it's
he she they him her his hers them their theirs we you i me my your our
is are was were be been being am has have had having do does did
on in at to by for from into onto over under up down off out of about across around
behind near next beside between above below upon through along against toward towards
wear wears wearing worn wore dressed dress-up clad featuring features feature shows showing
very slightly quite rather also still just really fully partly
s
""".split())
#: a negation is ONE key word, whichever way it is said
NEGATIONS = frozenset({"no", "not", "without", "never", "none", "nor", "n't"})
NOT = "not"
#: words that end one clause and start the next (besides . , ; : ! ? and line breaks)
SPLIT_WORDS = frozenset({"and", "but", "while", "with", "or", "then", "whereas", "plus"})
#: spellings that are the same word
SAME = {"gray": "grey", "golden": "gold", "blonde": "blond", "woollen": "wool", "woolen": "wool",
        "knitted": "knit", "colour": "color", "eyeglass": "glass", "tshirt": "shirt"}

_W = lambda s: frozenset(s.split())  # noqa: E731
#: value families: a fact word replaced by ANOTHER member is a change the check can see.
#: ATTRIBUTES describe a thing; OBJECTS are the thing (a garment, what is on the eyes …).
FAMILIES: dict[str, frozenset] = {
    "colour": _W("red blue green yellow orange purple violet pink black white grey brown beige "
                 "gold silver navy teal turquoise maroon crimson scarlet burgundy khaki olive "
                 "cream ivory tan magenta cyan lavender lilac blond auburn ginger copper emerald "
                 "amber"),
    "material": _W("wool leather denim silk cotton linen velvet satin lace fur suede tweed knit "
                   "cashmere nylon polyester corduroy canvas rubber"),
    "pattern": _W("striped stripe plaid tartan floral dotted polka spotted paisley checked "
                  "camouflage leopard houndstooth"),
    "length": _W("long short"),
    "place on the body": _W("nose forehead head chin neck ear shoulder wrist finger hand waist "
                            "lap chest eye"),
    "garment": _W("coat jacket dress shirt blouse sweater jumper hoodie cardigan vest suit skirt "
                  "trouser pant jean gown robe cape cloak overall uniform kimono tunic bodysuit "
                  "swimsuit bikini leotard"),
    "eyewear": _W("sunglass glass goggle spectacle monocle"),
    "headwear": _W("hat cap beanie helmet hood crown beret headband bandana turban hijab tiara "
                   "fedora"),
    "footwear": _W("shoe boot sneaker sandal heel slipper loafer"),
}
ATTRIBUTES = ("colour", "material", "pattern", "length", "place on the body")
#: describing words that stack before a thing ("a long, red wool coat"): only
#: these keep a phrase whole across "and", "or" or a comma
STACKING = ("colour", "material", "pattern", "length")
OBJECTS = ("garment", "eyewear", "headwear", "footwear")
_FAMILY_OF = {w: f for f, ws in FAMILIES.items() for w in ws}
#: a word counts as the fact's word when one is the other plus one of these
SUFFIXES = ("d", "ed", "y")

#: what the check cannot see — said plainly wherever it reports (never claim more)
CANNOT_SEE = (
    "a synonym or a shade: \"crimson\" is not \"red\", \"jacket\" is not \"coat\" (a member of the "
    "same family is reported as changed; any other word as lost)",
    "a paraphrase without the fact's own words (\"her eyes behind dark lenses\")",
    "which thing a word belongs to beyond one clause (clauses end at . , ; : and, with, but, "
    "or, while, then)",
    "a word in another language than the fact",
    "a changed word outside its families (colour, material, pattern, length, place on the body, "
    "garment, eyewear, headwear, footwear)",
    "a fact the step takes by picture: only words that contradict it are checked, never the "
    "picture the model makes",
)

_TOKEN = re.compile(r"[^\W_]+(?:'[^\W_]+)?", re.UNICODE)
_BREAK = re.compile(r"[.,;:!?\n()\[\]{}\"“”—–|/]+")
_BREAK_SPLIT = re.compile(r"([.,;:!?\n()\[\]{}\"“”—–|/]+)")
#: split words that may join two describing words of one phrase ("red and white")
_SOFT = frozenset({"and", "or"})


def stem(word: str) -> str:
    """Plural and possessive off, a spelling made one: ``sunglasses`` ->
    ``sunglass``, ``eyes`` -> ``eye``, ``ladies`` -> ``lady``, ``Mia's`` ->
    ``mia``; a negation -> ``not``."""
    w = unicodedata.normalize("NFKC", word).lower().strip("'")
    if w.endswith("n't"):
        return NOT
    if w.endswith("'s"):
        w = w[:-2]
    if w in NEGATIONS:
        return NOT
    w = SAME.get(w, w)
    if len(w) > 4 and w.endswith("ies"):
        w = w[:-3] + "y"
    elif len(w) > 4 and w.endswith("sses"):
        w = w[:-2]
    elif len(w) > 3 and w.endswith(("ches", "shes", "xes", "zes")):
        w = w[:-2]
    elif len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        w = w[:-1]
    return SAME.get(w, w)


def same_word(a: str, b: str) -> bool:
    """One stem is the other, or the other plus -d, -ed or -y (``haired`` is
    ``hair``, ``striped`` is ``stripe``, ``curly`` is ``curl``)."""
    if a == b:
        return True
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    return long_.startswith(short) and long_[len(short):] in SUFFIXES and len(short) >= 3


def family(word: str) -> Optional[str]:
    return _FAMILY_OF.get(word)


def _attribute(word: str) -> bool:
    return family(word) in ATTRIBUTES


def _stacks(word: str) -> bool:
    return family(word) in STACKING


def clauses(text: str) -> list[list[str]]:
    """The words as clauses of key words (stems, stop words out). A clause ends
    at . , ; : ! ? a line break, and at :data:`SPLIT_WORDS` — except an "and",
    "or" or comma between two describing words that stack (:data:`STACKING`:
    "red and white stripes", "a long, red coat") which keeps the phrase whole."""
    out: list[list[str]] = []
    cur: list[str] = []
    split = 0                  # the strongest split since the last key word: 0 none, 1 soft, 2 hard
    for piece in _BREAK_SPLIT.split(unicodedata.normalize("NFKC", text or "")):
        if not piece:
            continue
        if _BREAK.fullmatch(piece):
            split = max(split, 1 if piece == "," else 2)
            continue
        for raw in _TOKEN.findall(piece):
            low = raw.lower()
            if low in SPLIT_WORDS:
                split = max(split, 1 if low in _SOFT else 2)
                continue
            w = stem(raw)
            if w in STOP or (len(w) < 2 and w != NOT):
                continue
            # a soft split ("," "and" "or") between two describing words keeps the phrase
            if cur and (split == 2 or (split == 1 and not (_stacks(cur[-1]) and _stacks(w)))):
                out.append(cur)
                cur = []
            split = 0
            cur.append(w)
    if cur:
        out.append(cur)
    return out


def parts(fact: str) -> list[frozenset]:
    """A fact's KEY WORDS, one set per clause of the fact ("black hair and
    green eyes" -> {black, hair}, {green, eye})."""
    return [frozenset(c) for c in clauses(fact) if c]


def _has(clause: Iterable[str], key: str) -> bool:
    return any(same_word(key, w) for w in clause)


def holds(fact: str, words: str, *, _cl: Optional[list] = None) -> bool:
    """Does ``fact`` hold in ``words``: every part of it has ONE clause of the
    words that carries all of its key words (in any order: "a coat in red"
    holds "red coat")? A fact with no key words holds."""
    cl = clauses(words) if _cl is None else _cl
    return all(any(all(_has(c, k) for k in p) for c in cl) for p in parts(fact))


def changes(fact: str, after: str, before: str = "", *, _cl: Optional[list] = None,
            _before: Optional[set] = None) -> list[dict]:
    """The fact's family words the words REPLACED: ``[{was, now, family}]``.

    * a describing word (colour, material, pattern, length, place on the body):
      a clause carries the fact's other key words but not this one, and
      another member of its family instead ("red coat" -> "a blue coat");
    * a thing word (garment, eyewear, headwear, footwear) the words never say:
      a clause carries the fact's describing words and another thing of its
      family ("red coat" -> "a red jacket").

    A value the words BEFORE translation already had is the person's own (or
    okuro's) — never reported."""
    cl = clauses(after) if _cl is None else _cl
    had = _before if _before is not None else {w for c in clauses(before) for w in c}
    flat = [w for c in cl for w in c]
    out: list[dict] = []
    seen = set()

    def report(was: str, now: str, fam: str) -> None:
        if any(same_word(now, b) for b in had) or (was, now) in seen:
            return
        seen.add((was, now))
        out.append({"was": was, "now": now, "family": fam})

    for p in parts(fact):
        attrs = {k for k in p if _attribute(k)}
        things = p - attrs
        for w in sorted(p):
            fam = family(w)
            if fam is None:
                continue
            if fam in ATTRIBUTES:
                if not things:
                    continue                      # nothing to say what it describes
                for c in cl:
                    if _has(c, w) or not all(_has(c, o) for o in things):
                        continue
                    for v in c:
                        if family(v) == fam and not any(same_word(k, v) for k in p):
                            report(w, v, fam)
            elif not any(same_word(w, x) for x in flat):
                anchors = p - {w}
                for c in cl:
                    if not all(_has(c, a) for a in anchors):
                        continue
                    for v in c:
                        if family(v) == fam and not any(same_word(k, v) for k in p):
                            report(w, v, fam)
    return out


def check(before: str, after: str, keeps: list[dict]) -> dict:
    """Every kept fact of the things a step takes against its FINAL words
    (``after``; ``before`` = the words the step asked with):
    ``{state: ok | lost, lost: [{cast, name, fact, before}], changed: [{cast,
    name, fact, was, now, family}], checked}``. LOST only for a thing taken BY
    WORDS (the words are all the model gets of it; ``before`` says whether the
    words before translation carried it). CHANGED for every thing the step
    takes (a picture taken exactly is still contradicted by words that say
    otherwise)."""
    cl, had = clauses(after), {w for c in clauses(before) for w in c}
    lost, changed, n = [], [], 0
    for k in keeps:
        for fact in k.get("facts") or []:
            n += 1
            if holds(fact, after, _cl=cl):
                continue
            who = {"cast": k.get("cast"), "name": k.get("name"), "fact": fact}
            if k.get("how") == "by_words":
                lost.append({**who, "before": holds(fact, before)})
            for ch in changes(fact, after, before, _cl=cl, _before=had):
                changed.append({**who, **ch})
    return {"state": "lost" if lost or changed else "ok", "lost": lost, "changed": changed,
            "checked": n}


LOST_SAYS = "The words lost: {facts}"
NOT_SAID = "The words do not say: {facts}"
CHANGED_SAYS = "The words changed {changes}"


def says_of(result: dict) -> str:
    """The parked step's plain words: what the words lost (they carried it
    before translation), what they do not say, what they changed."""
    lost = [x["fact"] for x in result.get("lost") or [] if x.get("before")]
    unsaid = [x["fact"] for x in result.get("lost") or [] if not x.get("before")]
    changed = [f"{c['was']} to {c['now']} ({c['fact']})" for c in result.get("changed") or []]
    out = []
    if lost:
        out.append(LOST_SAYS.format(facts="; ".join(dict.fromkeys(lost))))
    if unsaid:
        out.append(NOT_SAID.format(facts="; ".join(dict.fromkeys(unsaid))))
    if changed:
        out.append(CHANGED_SAYS.format(changes="; ".join(dict.fromkeys(changed))))
    return ". ".join(out)


# --- which kept things a step takes ---------------------------------------------------------

#: a role that takes a kept thing's WHOLE picture (its facts are in it)
WHOLE_PICTURE = ("start_frame", "end_frame")
EXACT, BY_WORDS = "exact", "by_words"


def by_picture(*, db: Any = None) -> dict[str, list[dict]]:
    """``{picture asset id: [kept thing]}`` of every live kept thing the scope
    reads (inside an isolation: its own and normal okuro's, read through)."""
    from okuro.media import studio_cast

    out: dict[str, list[dict]] = {}
    for e in studio_cast.list_cast(db=db):
        for p in e.get("pictures") or []:
            aid = p.get("asset") if isinstance(p, dict) else None
            if aid:
                out.setdefault(aid, []).append(e)
    return out


def kept_as(asset: Optional[str], use: Optional[str], pictures: dict[str, list[dict]]) -> list[dict]:
    """THE ONE RULE of which kept things a role takes (the role compiler
    carries their facts into its words, the check holds the words to them):
    the role is given one of a kept thing's pictures — whole, or a reading of
    it — as that thing's OWN role (any keepable role: person, outfit, place,
    style …), or as the whole picture (start / end frame)."""
    if not asset or not use:
        return []
    return [e for e in pictures.get(asset) or [] if use == e.get("role") or use in WHOLE_PICTURE]


#: how a line of words carries a kept thing's facts — film shots (studio_film_plan
#: words_of) and the role compiler's by-words lines alike: "<text> — fact; fact"
FACTS_JOIN, FACTS_SEP = " — ", "; "


def with_facts(text: str, facts: Iterable[str]) -> str:
    """``text`` with the kept facts after it, once each."""
    got = [f for f in dict.fromkeys(str(x) for x in facts or []) if f]
    return text + (FACTS_JOIN + FACTS_SEP.join(got) if got else "")


def _keep(e: dict, how: str) -> dict:
    return {"cast": e["id"], "name": e.get("name"), "role": e.get("role"), "how": how,
            "facts": list(e.get("facts") or [])}


def merge(keeps: Iterable[dict], *, need_facts: bool = True) -> list[dict]:
    """One keep per kept thing: a picture taken exactly wins (the model sees
    it, so its facts need not be in the words); a kept thing without a fact is
    dropped unless ``need_facts`` is off (the same-person check, Character I,
    asks the same rule about a kept person with no facts)."""
    out: dict[str, dict] = {}
    for k in keeps:
        if not k.get("cast") or (need_facts and not k.get("facts")):
            continue
        was = out.get(k["cast"])
        if was is None or (was["how"] != EXACT and k["how"] == EXACT):
            out[k["cast"]] = dict(k)
    return list(out.values())


def keeps_of(node: dict, body: dict, *, pictures: dict[str, list[dict]],
             roles: Optional[list] = None, badges: Optional[dict] = None,
             reading_asset=None, need_facts: bool = True) -> list[dict]:
    """The kept things one Make step takes, with how: ``[{cast, name, role,
    how: exact | by_words, facts}]`` — from the data, never a Module's name:

    * ``node.keeps`` — what a film plan pinned on its step (each with its facts
      and badge, as the words it wrote);
    * a kept thing's picture among the step's FILES (``body.settings``) — exact;
    * a role Maker's FINAL step (``roles`` = its compile request's roles,
      ``badges`` = the compile's badges by use-as): a role given a kept
      thing's picture (or a reading of it) as that thing's own role, or as the
      whole picture (start / end frame) — exact or by words as its badge says
      (two steps = exact: a step's picture carries it; none = not taken)."""
    got: list[dict] = []
    for k in node.get("keeps") or []:
        if isinstance(k, dict) and k.get("how") in (EXACT, BY_WORDS):
            got.append({"cast": k.get("cast"), "name": k.get("name"), "role": k.get("role"),
                        "how": k["how"], "facts": [str(f) for f in k.get("facts") or []]})
    for v in (body.get("settings") or {}).values():
        if isinstance(v, str):
            got += [_keep(e, EXACT) for e in pictures.get(v) or []]
    for use, b in (badges or {}).items():
        i = b.get("role") if isinstance(b, dict) else None
        if not isinstance(i, int) or not roles or not 0 <= i < len(roles):
            continue
        how = {"exact": EXACT, "two_step": EXACT, "by_words": BY_WORDS}.get(b.get("how"))
        src = (roles[i] or {}).get("from") or {}
        asset = src.get("asset")
        if not asset and src.get("reading") and reading_asset is not None:
            asset = reading_asset(src["reading"])
        if how is None or not asset:
            continue
        got += [_keep(e, how) for e in kept_as(asset, use, pictures)]
    return merge(got, need_facts=need_facts)


# --- the take: the check's record, Make anyway ------------------------------------------------

#: the take's ``plan.facts.state``: the step parked on lost facts · made anyway · all held
LOST, ANYWAY, OK = "lost", "anyway", "ok"
MAX_ANYWAY = 20
NOTHING_LOST = "no step of this run waits on lost facts"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def request_key(step: int, body: dict, keeps: list[dict]) -> str:
    """What a Make anyway is FOR: the step, its Maker and model, the words it
    asked with and the facts checked — the same request asks again only when
    one of them changed."""
    blob = json.dumps({"step": int(step), "ability": body.get("ability"),
                       "engine": body.get("engine"), "words": body.get("words") or "",
                       "facts": sorted((str(k.get("cast")), f) for k in keeps
                                       for f in k.get("facts") or [])},
                      sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _found(result: dict) -> set:
    return ({("lost", x.get("cast"), x["fact"]) for x in result.get("lost") or []}
            | {("changed", x.get("cast"), x["fact"], x["was"], x["now"])
               for x in result.get("changed") or []})


def anyway_covers(entries: Iterable[dict], key: str, result: dict) -> Optional[dict]:
    """The person's Make anyway that covers this check: for the same request,
    and everything found now was found then. None: ask again."""
    now = _found(result)
    for a in entries:
        if a.get("for") == key and now <= _found(a):
            return a
    return None


def prior_anyway(takes: Iterable[dict]) -> list[dict]:
    """Every Make anyway recorded on these takes (the node's own takes)."""
    out = []
    for t in takes:
        f = (t.get("plan") or {}).get("facts") if isinstance(t.get("plan"), dict) else None
        out += [a for a in (f or {}).get("anyway") or [] if isinstance(a, dict)]
    return out


def record(take_id: str, rec: dict, *, db: Any = None) -> None:
    """Keep the check on the take (``plan.facts``) — merged into what the plan
    holds, so a role Maker's compiled plan stays."""
    from okuro.media.studio_runs import _db

    _db(db).execute("UPDATE studio_takes SET plan = json_set(COALESCE(plan, '{}'), '$.facts', "
                    "json(?)) WHERE id = ?", (json.dumps(rec, ensure_ascii=False), str(take_id)))


def public(rec: Optional[dict]) -> Optional[dict]:
    """A take's check as the page reads it."""
    if not isinstance(rec, dict) or not rec.get("state"):
        return None
    return {k: rec.get(k) for k in ("state", "step", "lost", "changed", "checked", "sent",
                                    "says", "anyway") if k in rec}


def make_anyway(flow_id: str, run_id: str, *, db: Any = None, **resume) -> dict:
    """MAKE ANYWAY: the person's explicit verb on a run parked on lost facts.
    It is recorded on the parked take (``plan.facts.anyway``: what was lost,
    by you, when, for which request) and the run resumes; the step is made with
    those words. KeyError: no such run · studio_runs.Refusal: nothing waits."""
    from okuro.media import studio_runs as RUNS

    run = RUNS._of_flow(flow_id, run_id, db)
    if run["state"] != RUNS.PARKED:
        raise RUNS.Refusal(NOTHING_LOST, code="nothing_lost")
    parked = [t for t in RUNS.takes_of(run_id, db=db) if not t["step"]
              and t["state"] == RUNS.T_WAITING
              and ((t.get("plan") or {}).get("facts") or {}).get("state") == LOST]
    if not parked:
        raise RUNS.Refusal(NOTHING_LOST, code="nothing_lost")
    for t in parked:
        rec = dict((t.get("plan") or {}).get("facts") or {})
        entry = {"for": rec.get("for"), "step": rec.get("step"), "lost": rec.get("lost") or [],
                 "changed": rec.get("changed") or [], "by": "you", "at": _now()}
        rec["anyway"] = ([*(rec.get("anyway") or []), entry])[-MAX_ANYWAY:]
        rec["state"] = ANYWAY
        record(t["id"], rec, db=db)
    return RUNS.resume_run(flow_id, run_id, db=db, **resume)


__all__ = ["ANYWAY", "ATTRIBUTES", "BY_WORDS", "CANNOT_SEE", "EXACT", "FAMILIES", "LOST",
           "NOTHING_LOST", "OBJECTS", "OK", "anyway_covers", "by_picture", "changes", "check",
           "clauses", "holds", "kept_as", "keeps_of", "make_anyway", "merge", "parts",
           "prior_anyway", "public", "record", "request_key", "same_word", "says_of", "stem",
           "with_facts"]
