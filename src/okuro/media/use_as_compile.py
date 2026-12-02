# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: THE ROLE COMPILER v1 (okuro-studio v2 package S3c; POST
#          /api/make/compile). A Maker is given things "as" roles (media/use_as);
#          okuro answers ONE plan, a badge per role (exact / two_step / by_words
#          / none — the S3ab coverage of the engine Make would pick) and at most
#          ONE question, pre-picked. Two-step paths are DERIVED from the live
#          Modules and their coverage (the rule table PRODUCES + every Module's
#          role ports): a Module that arrives through a Try extends them with no
#          code change. Remembered answers (studio_answers, the scope's store)
#          make the second time silent. PURE: no model call, no GPU, no job, no
#          Made item; inside an isolation its words pass the isolation's word
#          check first and it reads only that scope's readings, answers and kept
#          things (Film plan A3: a by-words line of a kept thing carries its facts).
# index:
#   PRODUCES (mode -> what its result isolates / honours, its base rule) ·
#   BASE_ROLES / BASE_RULE · WORDS_TEMPLATE / READ_FIELD / READ_ALIASES / field_handles
#   (the Maker's words; "People" holds the person, gap G1) · MAX_SAID (an edited
#   property's words on a reading role, gap G5) ·
#   HANDLE_DEFAULT / THING_DEFAULT (what a question pre-picks) ·
#   class CompileError (400) / NotFound (404) · class Thing / def thing_of ·
#   answers: maker_kind / remember / remembered · two-step chains: class
#   _Producer / _producers_here / _chains (every required input filled) /
#   _plan_chains · def compile_roles · plan: _step_out / _maker_step (inputs) ·
#   REF_LINE / ref_line / _ref_ports (CHAR-R: roles taken through reference ports —
#   a port each, a kept thing's front view too, which pictures show it)
# AGENT_HEADER_END -->
"""Compile roles onto a Maker: one plan, a badge per role, at most one question.

**Badges** are the S3ab coverage (media/use_as_coverage) of the engine the
Make would run — Make's own ladder (``make.pick_engine``: the pin, else the
Module's pick, passing over a model that cannot honour a role the request
names, as Make's picture-in rule does), unless ``engine`` is given — read for
the THING each role gets: a role the Maker takes natively from a picture is
``by_words`` when the thing is words (okuro describes it), ``none`` when words
cannot carry it.

**Two-step** (a role the Maker honours only by words or not at all): a CHAIN
of live, Ready Modules that ends in a step whose RESULT honours the role and
goes into the Maker natively (its start picture, or a role port of that
medium, not used by another role). Every step declares ALL its required
inputs — its file ports (and media) — and a chain counts only when EVERY one
is filled from the things given in the same compile:

* a step by :data:`PRODUCES` (cutout, segment): its one picture is the
  role's own thing; its result honours only the roles ``honours`` names;
* a step with ROLE PORTS its own coverage reads (a multi-reference edit):
  each role port takes the thing of that role (or, when that role asks for a
  part — ``focus`` — the part an isolating step cuts out first), its base
  picture takes the thing of a :data:`BASE_ROLES` role; its result honours
  all of them. "Her, wearing his clothes": edit(base = the person's picture,
  outfit port = the outfit's picture) -> the clip's start frame.

A chain that honours more of the given roles wins; a role no chain can fill
stays by words (or none). **A picture used by words** that has no reading
gets a ``read`` step (studio_reader) so the words exist.

**Plan steps carry their inputs** — ``inputs``: the FILE ports, ``[{port,
from: {role | asset | step}, focus?, as?}]``; ``words``: the one string the
step's Make sends — for the Maker step composed here by the words template
(:data:`WORDS_LINE`, :data:`READ_SLOT`), with ``words_from`` naming each
line's source for display; a ``read`` step names its ``output`` fields
(``description`` / ``handle:<Name>``) — so a page runs and shows every step
without guessing.

**One question at most.** A role without ``use_as`` takes a remembered answer
for (aspect -> Maker kind) when one is the clear majority and this Maker
honours it (``remembered: true``). Of the roles left open, ONE is asked —
"Use <thing> as …?" with the roles this Maker honours for that thing, best
first — and every open role is pre-picked (the handle's default role, else
the thing's, else the best option; ``preselected: true``), so the plan is
always whole.

**Pure.** No language model is asked by the compile (no kind guess), no job
is queued, nothing is written but :func:`remember`. Inside an isolation: the
words (``words``, typed things, focus words) pass the isolation's word check
before anything is read — that check is the isolation's own (red's is a local
judge model); readings and answers come from the scope's own store; items
resolve by Make's rule (the scope's store, then okuro.db); no call leaves the
computer.
"""

from __future__ import annotations

import contextlib
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Optional

from okuro.media import use_as as U

log = logging.getLogger("okuro.media.use_as_compile")

#: THE two-step rule table, as data: what the RESULT of a Module of a MODE
#: (the mode registry's vocabulary) is, for the roles of a compile —
#:   ``isolates``: the roles it cuts out of the picture it is given — such a
#:                 part can be an INTERMEDIATE: the input of another step (an
#:                 edit's outfit reference);
#:   ``honours``:  the roles its result still honours when the Maker takes it
#:                 as its own input (its start picture): a cut-out person is
#:                 still the person; a cut-out coat is NOT someone wearing it,
#:                 so outfit needs a step that puts it on the person;
#:   ``does``:     what the step does, in plain words;
#:   ``base``:     for a step with ROLE PORTS (a multi-reference edit): which
#:                 roles' thing its BASE picture (its required picture with no
#:                 role) may be, per role it adds — ``"*"`` for any role not
#:                 named. The edit puts an outfit on a PERSON, never on a
#:                 place. A producer declares its own rule here, by its mode;
#:                 one whose mode declares none uses :data:`BASE_RULE`.
#: A Module whose OWN role ports take a role needs no ``isolates``/``honours``:
#: its result honours the roles it was given (its role ports and its base
#: picture's role) — read from its ports and its coverage. A Module of a mode
#: here, or with role ports, that is live and Ready extends the two-step paths
#: with no code change. No code names a Module or a model.
BASE_ROLES = ("person", "place", "object")
#: The base rule of a step with role ports whose mode declares none: an
#: outfit or a pose needs a person to be put on; anything else may change a
#: person, a place or an object.
BASE_RULE: dict[str, tuple[str, ...]] = {"outfit": ("person",), "pose": ("person",),
                                         "*": BASE_ROLES}
PRODUCES: dict[str, dict] = {
    "cutout": {"isolates": ("person",), "honours": ("person",),
               "does": "cuts the {role} out of {thing}"},
    "segment": {"isolates": ("person", "outfit", "object", "place"),
                "honours": ("person", "object", "place"),
                "does": "cuts the {role} out of {thing}"},
    # a multi-reference edit: what its base picture must be, per role it adds
    "i2i-edit": {"base": {"outfit": ("person",), "pose": ("person",), "*": BASE_ROLES}},
}
#: Which output of a READ step (POST /api/make/read) a role by words takes:
#: the picture handle of that aspect (studio_reader.VOCAB) as ``handle:<Name>``,
#: else the reading's ``description``.
READ_FIELD: dict[str, str] = {
    "person": "handle:Person", "outfit": "handle:Clothes", "object": "handle:Object",
    "place": "handle:Place", "style": "handle:Style", "colours": "handle:Colours",
    "light": "handle:Light", "pose": "handle:Pose", "framing": "handle:Framing",
    "mood": "handle:Mood", "text_on_screen": "handle:Text"}
READ_DESCRIPTION = "description"
#: A field another handle also holds (gap G1): the reader names ONE person
#: "Person" and several "People" (studio_reader's prompt) — both are the
#: person a role reads. Tried in order, after the field's own handle.
READ_ALIASES: dict[str, tuple[str, ...]] = {"handle:Person": ("handle:People",)}


def field_handles(field: str) -> tuple[str, ...]:
    """The handle names that fill a read field ``handle:<Name>``, best first:
    its own, then its aliases (:data:`READ_ALIASES`); () for ``description``."""
    if not str(field).startswith("handle:"):
        return ()
    return tuple(f.split(":", 1)[1].strip() for f in (field, *READ_ALIASES.get(field, ())))
#: The longest edited property text a reading role carries (gap G5)
MAX_SAID = 2000
#: THE words template of a Maker step (``words``: the ONE string its Make
#: sends, composed here so no page guesses). Lines joined by a newline, in
#: this order, empty ones left out:
#:   1. the person's own ``words``, as typed — then each of the Maker's own
#:      ``lines`` (a property he typed himself: "<his word>: <what okuro read>",
#:      owner G2 "A"), a line each;
#:   2. every role the Maker takes through its WORDS port as it is (exact: the
#:      topic, the lines) — its text verbatim;
#:   3. every role by words whose words exist now — ``<role>: <text>`` (typed
#:      words, a reading's handle, a lens answer);
#:   4. every role by words a READ step answers — ``<role>: {{step N: FIELD}}``
#:      with FIELD = ``description`` or ``handle:<Name>`` (:data:`READ_FIELD`):
#:      the page puts that reading's text in place before the Make.
#: A role the Maker takes as a PICTURE (a port, a reference, a step first)
#: whose property the person EDITED keeps its picture and gets his edit as
#: words too: a line ``<role>: <his edit>`` in 3., or after its reference line
#: (``person: as in picture 2 — his edit``) — point 5a: an edit is never lost
#: to the way the role is taken.
#: A line of 3. or 4. whose thing is a KEPT person, place or look (Film plan
#: A3, studio_facts.kept_as) ends with its facts: ``<role>: <text> — fact; fact``.
#: Roles in the order they were given; ``<role>`` is the catalogue label in
#: lower case; every source is ONE line (its whitespace and line breaks fold to
#: single spaces). ``words_from`` lists the same sources, line by line.
WORDS_LINE = "{role}: {text}"
READ_SLOT = "{{{{step {n}: {field}}}}}"
#: CHAR-R: the line of a role taken through REFERENCE pictures — which of the
#: step's pictures show it, numbered in the Module's port order (the start
#: picture first): "person: Mia, as in pictures 2 and 4". Plain English the
#: Recipe's translator (or the model) reads; a film shot's words use it too.
REF_LINE = "{role}: {name}as in {pictures}"


def ref_line(role: str, name: Optional[str], numbers) -> str:
    """One :data:`REF_LINE`: ``role`` (its plain word), the kept thing's
    ``name`` (or none) and the numbers of the pictures that show it."""
    nums = sorted({int(n) for n in numbers or []})
    if not nums:
        return ""
    pics = (f"picture {nums[0]}" if len(nums) == 1 else
            "pictures " + ", ".join(map(str, nums[:-1])) + f" and {nums[-1]}")
    return REF_LINE.format(role=role, name=f"{name}, " if name else "", pictures=pics)
#: What a question pre-picks for a reading's handle (its name, lower case)
#: — controller rule S3c — plus the reader's other names (studio_reader.VOCAB).
HANDLE_DEFAULT: dict[str, str] = {
    "person": "person", "clothes": "outfit", "place": "place", "style": "style",
    "colours": "colours", "light": "light", "pose": "pose", "framing": "framing",
    "mood": "mood", "text": "text_on_screen", "lines": "lines", "description": "topic",
    # the reader's other handle names, by the same idea
    "people": "person", "object": "object", "meaning": "topic", "tone": "tone",
    "characters": "person", "places": "place", "story beats": "topic",
}
#: What a question pre-picks for a thing given whole, by its medium.
THING_DEFAULT: dict[str, str] = {"image": "start_frame", "video": "motion", "audio": "voice",
                                 "text": "topic"}
#: How a thing of a medium is said in a sentence.
_THING_NOUN = {"image": "this picture", "video": "this clip", "audio": "this sound",
               "text": "these words", "3d": "this 3D model"}
#: The aspect key of a thing given whole (studio_answers.aspect).
_THING_ASPECT = {"image": "picture", "video": "clip", "audio": "sound", "text": "words",
                 "3d": "3d model"}
_RESULT_WORD = {"image": "picture", "video": "clip", "audio": "sound", "text": "words",
                "3d": "3D model"}
#: Asset store kind -> medium.
_KIND_MEDIUM = {"image": "image", "illustration": "image", "video": "video", "audio": "audio",
                "text": "text", "3d": "3d"}
MAX_ROLES = 24
_RANK = {h: i for i, h in enumerate(U.HOW)}


class CompileError(ValueError):
    """A request the compiler cannot read (400)."""


class NotFound(LookupError):
    """A Maker, item or reading that is not here (404)."""


# --- things ------------------------------------------------------------------------------

@dataclass
class Thing:
    """What one role is given: its medium, the aspect it stands for, how a
    sentence names it, and what carries it (an item, words, a reading)."""

    medium: str
    aspect: str
    noun: str
    asset: Optional[str] = None
    words: Optional[str] = None
    reading: Optional[str] = None
    handle: Optional[str] = None
    focus: Optional[str] = None
    #: the person's own edit of the property (gap G5 / point 5a): it moves on
    #: however the Maker takes the role — as words, or as a picture (then a line
    #: of its own beside the picture)
    said: Optional[str] = None


def _reading_row(reading_id: str) -> dict:
    from okuro.extensions.isolation import scoped_db

    try:
        row = scoped_db().fetchone("SELECT * FROM studio_readings WHERE id = ?",
                                   (str(reading_id),))
    except Exception as exc:  # noqa: BLE001 — no table in this store: not here
        log.debug("readings unreadable: %s", exc)
        row = None
    if not row:
        raise NotFound("there is no such reading here")
    return dict(row)


def thing_of(src: Any, focus: Any = None) -> Thing:
    """A role's ``from`` -> its :class:`Thing`. Exactly one of ``asset``,
    ``text``, ``reading`` {id, handle, words?}. A reading is read from the
    scope's own store; its handle is a handle's name ("Clothes"; "Person" is
    also held by "People", :data:`READ_ALIASES`), its id ("<reading>.<n>") or
    "Description". ``words`` (gap G5): the person's edit of that property —
    the Thing's words instead of the peek; its picture stays, so an exact
    port still gets the picture."""
    if not isinstance(src, dict):
        raise CompileError("each role says what it is given: from {asset | text | reading}")
    given = [k for k in ("asset", "text", "reading") if src.get(k)]
    if len(given) != 1:
        raise CompileError("each role is given exactly one thing: an asset, words or a reading")
    focus_text = None
    if focus is not None:
        if not isinstance(focus, dict) or not isinstance(focus.get("text", ""), str):
            raise CompileError("focus is {text}")
        focus_text = " ".join(str(focus.get("text") or "").split()) or None
    kind = given[0]
    if kind == "text":
        words = str(src["text"]).strip()
        return Thing("text", _THING_ASPECT["text"], _THING_NOUN["text"], words=words,
                     focus=focus_text)
    if kind == "asset":
        from okuro.assets import store

        row = store.get_asset(str(src["asset"]))
        if not row:
            raise NotFound("there is no such item here")
        medium = _KIND_MEDIUM.get(str(row.get("kind")))
        if medium is None:
            raise CompileError(f"a {row.get('kind')} cannot be used in a step yet")
        return Thing(medium, _THING_ASPECT[medium], _THING_NOUN[medium], asset=row["id"],
                     focus=focus_text)
    ref = src["reading"]
    if not isinstance(ref, dict) or not ref.get("id") or not ref.get("handle"):
        raise CompileError("a reading role names the reading and its handle: {id, handle}")
    said = ref.get("words")
    if said is not None and not isinstance(said, str):
        raise CompileError("a reading role's changed words are text")
    if said and len(said) > MAX_SAID:
        raise CompileError(f"the changed text of a property holds at most {MAX_SAID} characters")
    row = _reading_row(str(ref["id"]))
    handles = json.loads(row["handles"]) if row.get("handles") else []
    want = str(ref["handle"]).strip()
    name, peek = None, None
    if want.lower() == "description":
        name, peek = "Description", row.get("description") or ""
    else:
        for alt in (want, *field_handles(f"handle:{want}")[1:]):
            for i, h in enumerate(handles):
                if alt in (f"{row['id']}.{i}", h.get("name")) or alt.lower() == str(
                        h.get("name") or "").lower():
                    name, peek = h.get("name"), h.get("peek")
                    break
            if name is not None:
                break
    if name is None:
        raise NotFound("this reading has no such handle")
    medium = "image" if row.get("thing") == "picture" else "text"
    said = " ".join(str(said or "").split())
    return Thing(medium, name.lower(), f"the {name.lower()}", asset=row.get("asset_id"),
                 words=said or peek, reading=row["id"], handle=name, focus=focus_text,
                 said=said or None)


# --- remembered answers (studio_answers, the scope's store) --------------------------------

def maker_kind(maker: str) -> str:
    """The kind of result a Maker makes (a Module id), or ``maker`` itself
    when it already names a result kind."""
    if maker in U.RESULT_MEDIA:
        return maker
    from okuro.ai_models import recipes as R

    mod = R.get_module(str(maker))
    if mod is None:
        raise NotFound(f"there is no Module {maker!r} here")
    return R.store_kind(str((mod.get("output") or {}).get("type") or ""))


def _answers_db():
    from okuro.extensions.isolation import scoped_db

    return scoped_db()


def remember(aspect: str, kind: str, use_as: str) -> dict:
    """Keep one answer: (aspect -> Maker kind) was used as ``use_as``."""
    role = U.canonical(use_as)
    if role is None:
        raise CompileError(f"{use_as!r} is no \"use as\" role okuro knows")
    aspect = " ".join(str(aspect or "").lower().split())
    if not aspect:
        raise CompileError("an answer names its aspect")
    kind = maker_kind(str(kind or "").strip())
    d = _answers_db()
    d.execute("INSERT INTO studio_answers (aspect, maker_kind, use_as, count, updated_at) "
              "VALUES (?, ?, ?, 1, ?) ON CONFLICT(aspect, maker_kind, use_as) DO UPDATE SET "
              "count = count + 1, updated_at = excluded.updated_at",
              (aspect, kind, role, time.time()))
    row = d.fetchone("SELECT count FROM studio_answers WHERE aspect = ? AND maker_kind = ? "
                     "AND use_as = ?", (aspect, kind, role))
    return {"aspect": aspect, "maker_kind": kind, "use_as": role, "count": int(row["count"])}


def remembered(aspect: str, kind: str) -> Optional[str]:
    """The answer for (aspect -> Maker kind) when it is the clear majority
    (more answers than all the others together), else None."""
    try:
        rows = _answers_db().fetchall(
            "SELECT use_as, count FROM studio_answers WHERE aspect = ? AND maker_kind = ? "
            "ORDER BY count DESC, updated_at DESC", (aspect, kind))
    except Exception as exc:  # noqa: BLE001 — no table: nothing remembered
        log.debug("answers unreadable: %s", exc)
        return None
    if not rows:
        return None
    top, rest = int(rows[0]["count"]), sum(int(r["count"]) for r in rows[1:])
    return U.canonical(rows[0]["use_as"]) if top > rest else None


# --- the engine and its coverage -----------------------------------------------------------

def _amap() -> dict:
    """The ability map Make reads — the scope's cached snapshot
    (ai_models/ability_snapshot: rebuilt when a Recipe, Module, engine, bench
    or okuro's GPU leases moved, or after 30 s), built by the scope's own Make
    queue."""
    from okuro.ai_models import ability_snapshot
    from okuro.media import make

    return ability_snapshot.snapshot(build=make.QUEUE._map)


def _runnable(ability: str) -> tuple:
    from okuro.media import make

    return make.RUNNABLE + ((ability,) if make.data_module(ability) else ())


def _engine_name(amap: dict, ability: str, engine: Optional[str]) -> str:
    from okuro.media import make

    from okuro.ai_models.model_names import humanize, name_of

    try:
        row = make._engine_row(make._ability_row(ability, amap), engine or "") or {}
    except KeyError:
        row = {}
    # a model's name in a sentence: THE name of its row (model_names.name_of), never an id
    return name_of(row) if row else (make.engine_name(engine) or humanize(str(engine)))


class _Maker:
    """One Maker as the compile reads it: its Module row, its engine, its
    coverage and the facts that say whether words can carry a role."""

    def __init__(self, mod: dict, engine: Optional[str]):
        from okuro.ai_models import recipes as R
        from okuro.media import use_as_coverage as C

        self.mod, self.engine = mod, engine
        self.id, self.label = mod["id"], mod.get("label") or mod["id"]
        self.cov = C.coverage(self.id, engine)
        rec = R.recipe_for(self.id, None, engine) if engine else None
        rec = rec if rec is not None and not R.is_removed_runner(rec.get("runner")) else None
        self.facts = C.facts(mod, rec)
        self.ports = {p: s for p, s in R.check_ports(mod.get("ports") or {},
                                                     stored=True).items()}

    def words_carry(self, u: U.UseAs) -> bool:
        """Can this Maker's Recipe write role ``u`` from a description?"""
        f = self.facts
        return bool(u.words and f.text and f.translator and set(u.shapes) & set(f.result))

    def badge(self, u: U.UseAs, thing: Thing) -> dict:
        """The coverage badge of ``u``, read for this thing: native takes
        need a thing of a medium the role takes; else words, when they can
        carry it; else none."""
        b = dict(self.cov[u.id])
        # words, or a picture the reader describes; a clip or a sound is not
        # read yet (studio_reader), so only a reading's words describe one
        describable = thing.medium in ("text", "image") or bool(thing.words)
        # a native take goes through a port of one medium (the words port
        # takes words, the start picture a picture); without a port, the
        # media the role itself takes
        port = (b.get("via") or {}).get("port")
        need = (self.ports.get(port) or {}).get("media") if port else None
        fits = thing.medium == need if need else thing.medium in u.takes
        if b["how"] in (U.EXACT, U.TWO_STEP) and not fits:
            b["how"] = U.BY_WORDS if describable and self.words_carry(u) else U.NONE
        elif b["how"] == U.BY_WORDS and not describable:
            b["how"] = U.NONE
        return b

    def feeds(self, medium: str) -> list[tuple[str, str]]:
        """``[(role, port)]`` this Maker takes natively as a FILE of ``medium``
        (its start picture, a role port of that medium)."""
        out = []
        for u in U.USE_AS:
            b = self.cov[u.id]
            via = b.get("via") or {}
            port = via.get("port")
            if b["how"] != U.EXACT or via.get("rule") not in ("start_picture", "role_port"):
                continue
            if port and (self.ports.get(port) or {}).get("media") == medium:
                out.append((u.id, port))
        return out


def _pick(ability: str, quality: str, amap: dict, fits=None) -> str:
    from okuro.media import make

    engine, _how = make.pick_engine(ability, quality, amap, runnable=_runnable(ability),
                                    fits=fits)
    return engine


# --- two-step chains, derived ---------------------------------------------------------------

@dataclass
class _Producer:
    """A live, Ready Module (not the Maker) whose result the Maker takes
    natively, with every file input it REQUIRES declared."""

    id: str
    label: str
    engine: str
    out_kind: str
    base_ports: list           # required picture ports with no role
    role_ports: dict           # role -> port its Recipe reads (coverage: role_port)
    required_roles: set        # roles of REQUIRED role ports
    isolates: set              # PRODUCES[mode].isolates
    honours: set               # PRODUCES[mode].honours
    does: Optional[str]        # PRODUCES[mode].does
    mode: Optional[str]
    base_rule: dict            # PRODUCES[mode].base, else BASE_RULE


def _producers_here(maker: "_Maker", quality: str, amap: dict) -> list[_Producer]:
    """Every live, Ready Module but the Maker that could be a step: its
    required file inputs are pictures (a base picture or role ports) and its
    result goes into the Maker natively."""
    from okuro.ai_models import recipes as R
    from okuro.media import make
    from okuro.media import use_as_coverage as C

    out = []
    for mod in R.list_modules(status=R.LIVE):
        if mod["id"] == maker.id:
            continue
        try:
            files = R.file_ports(mod)
        except R.RecipeError:
            continue
        out_kind = R.store_kind(str((mod.get("output") or {}).get("type") or ""))
        if not maker.feeds(out_kind):
            continue                      # the Maker cannot take its result
        if any(s.get("required") and s["media"] != "image" for s in files.values()):
            continue                      # it needs a file no role's picture can be
        try:
            engine = _pick(mod["id"], quality, amap)
        except (make.NotReady, KeyError, ValueError):
            continue                      # not Ready here
        try:
            cov = C.coverage(mod["id"], engine)
        except (KeyError, C.HiddenEngine):
            continue
        role_ports, required, bad = {}, set(), False
        for port, spec in files.items():
            role = spec.get("role")
            if not role:
                continue
            via = (cov.get(role) or {}).get("via") or {}
            if (spec["media"] == "image" and (cov.get(role) or {}).get("how") == U.EXACT
                    and via.get("port") == port):
                role_ports[role] = port
                if spec.get("required"):
                    required.add(role)
            elif spec.get("required"):
                bad = True                # a required input its Recipe does not read
        if bad:
            continue
        rule = next((PRODUCES[m] | {"mode": m} for m in (mod.get("modes") or [])
                     if m in PRODUCES), None)
        out.append(_Producer(
            id=mod["id"], label=mod.get("label") or mod["id"], engine=engine, out_kind=out_kind,
            base_ports=[p for p, s in files.items() if s.get("required") and not s.get("role")],
            role_ports=role_ports, required_roles=required,
            isolates=set((rule or {}).get("isolates") or ()),
            honours=set((rule or {}).get("honours") or ()),
            does=(rule or {}).get("does"), mode=(rule or {}).get("mode"),
            base_rule=dict((rule or {}).get("base") or BASE_RULE)))
    return out


def _picture(t: "Thing") -> bool:
    return t.medium == "image" and bool(t.asset)


def _isolating(p: _Producer, role: str) -> bool:
    """A one-picture step that cuts ``role`` out of the picture it is given."""
    return role in p.isolates and len(p.base_ports) == 1 and not p.required_roles


def _chains(maker: "_Maker", role: str, idx: int, given: dict, things: list,
            producers: list[_Producer]) -> list[dict]:
    """Every chain that ends in a step whose result honours ``role`` and
    whose required inputs are ALL filled from the given things.
    ``given`` = role -> index of the thing given as that role."""
    t = things[idx]
    out = []
    for p in producers:
        feeds = maker.feeds(p.out_kind)
        if role in p.honours and len(p.base_ports) == 1 and not p.required_roles:
            # a one-picture step (cutout, segment): its picture is the role's own
            if not _picture(t):
                continue
            step = {"producer": p, "inputs": [_inp(p.base_ports[0], {"role": idx}, t.focus)],
                    "words": t.focus, "honours": {role}, "of": idx}
            out.append({"target": role, "honours": {role}, "steps": [step], "feeds": feeds})
            continue
        if role not in p.role_ports:
            continue
        # a step with role ports (a multi-reference edit): every input filled
        inputs, honours, pre = [], {role}, []
        port = p.role_ports[role]
        if not _picture(t):
            continue
        part = next((q for q in producers if q.id != p.id and t.focus and _isolating(q, role)
                     and q.out_kind == "image"), None)
        if part is not None:
            pre.append({"producer": part, "inputs": [_inp(part.base_ports[0], {"role": idx},
                                                         t.focus)],
                        "words": t.focus, "honours": set(), "of": idx, "part": role})
            inputs.append(_inp(port, {"pre": 0}))
        else:
            inputs.append(_inp(port, {"role": idx}, t.focus))
        ok = True
        for other, oport in p.role_ports.items():
            if other == role:
                continue
            j = given.get(other)
            if j is not None and _picture(things[j]):
                inputs.append(_inp(oport, {"role": j}, things[j].focus))
                honours.add(other)
            elif other in p.required_roles:
                ok = False                # a required role port nothing given can fill
        used = {role} | honours
        # the producer's own rule: which roles' picture may be its base, for
        # EVERY role it adds (an outfit is put on a person, never on a place)
        allowed = [b for b in _base_for(p, role)
                   if all(b in _base_for(p, r) for r in honours)]
        for bport in p.base_ports:
            base = next((b for b in allowed if b not in used and given.get(b) is not None
                         and _picture(things[given[b]])), None)
            if base is None:
                ok = False                # no given picture can be its base
                break
            inputs.insert(0, _inp(bport, {"role": given[base]}))
            honours.add(base)
            used.add(base)
        if not ok:
            continue
        step = {"producer": p, "inputs": inputs, "honours": honours, "of": idx,
                "words": _edit_words(p, inputs, things)}
        out.append({"target": role, "honours": honours, "steps": [*pre, step],
                    "feeds": feeds})
    return out


def _base_for(p: _Producer, role: str) -> tuple:
    """The roles whose picture may be ``p``'s base when it adds ``role``."""
    rule = p.base_rule
    return tuple(rule.get(role, rule.get("*", ())))


def _inp(port: str, src: dict, focus: Optional[str] = None) -> dict:
    return {"port": port, "from": dict(src), **({"focus": focus} if focus else {})}


def _edit_words(p: _Producer, inputs: list, things: list) -> str:
    """The plain instruction a step with role ports gets (its words)."""
    roles = {i["port"]: r for r, i in [(r, i) for r in p.role_ports
                                       for i in inputs if i["port"] == p.role_ports[r]]}
    base = next((i for i in inputs if i["port"] in p.base_ports), None)
    adds = [f"the {U.get(r).label.lower()}" for _port, r in roles.items()]
    if base is None:
        return "Combine " + " and ".join(adds) + "."
    return f"Keep the first picture, with {' and '.join(adds)} from the other picture(s)."


def _single_chain(maker: "_Maker", role: str, t: "Thing", producers: list) -> bool:
    """Does a ONE-input chain honour ``role`` from this thing alone (what a
    question's options rank by)?"""
    return _picture(t) and any(role in p.honours and len(p.base_ports) == 1
                               and not p.required_roles for p in producers)


def _plan_chains(maker: "_Maker", roles: list, things: list, targets: set, busy: set,
                 producers: list) -> dict:
    """role -> the accepted chain. The chains that honour more of the given
    roles go first; a chain needs a free Maker port for its result and roles
    no earlier chain took."""
    given: dict[str, int] = {}
    for i, r in enumerate(roles):
        if r and r not in given:
            given[r] = i                  # the first thing given as a role keeps it
    options = [c for r in targets for c in _chains(maker, r, given[r], given, things, producers)]
    options.sort(key=lambda c: (-len(c["honours"] & targets), len(c["steps"])))
    done: dict[str, dict] = {}
    for c in options:
        if c["target"] in done or (c["honours"] & targets) & set(done):
            continue
        free = [(r, port) for r, port in c["feeds"] if port not in busy]
        if not free:
            continue
        c["feed"] = free[0]
        busy.add(free[0][1])
        for r in c["honours"] & targets:
            done[r] = c
    return done


# --- the compile ---------------------------------------------------------------------------

def _why(how: str, u: U.UseAs, thing: Thing, maker: _Maker, amap: dict,
         chain: Optional[dict] = None, read: Optional[int] = None) -> str:
    role = u.label.lower()
    noun = thing.noun + (f" ({thing.focus})" if thing.focus else "")
    if how == U.EXACT:
        return f"{maker.label} takes {noun} as the {role} directly."
    if how == U.TWO_STEP:
        last = chain["steps"][-1]
        feed = U.get(chain["feed"][0]).label.lower()
        before = " then ".join(f"step {s['n']} ({s['producer'].label})" for s in chain["steps"])
        return (f"okuro first runs {before}, which puts the {role} in a picture, and "
                f"{maker.label} takes that result (step {last['n']}) as the {feed}.")
    if how == U.BY_WORDS:
        engine = _engine_name(amap, maker.id, maker.engine)
        if read is not None:
            return (f"okuro reads {noun} first (step {read}), and the Recipe of {engine} "
                    f"writes what it says as the {role}.")
        if thing.medium == "text" and not thing.reading:
            return f"The Recipe of {engine} writes {noun} into the prompt as the {role}."
        return f"okuro describes {noun}, and the Recipe of {engine} writes it as the {role}."
    return f"This model can't use {noun} as the {role}."


def _honoured(maker: _Maker, thing: Thing, producers: list) -> list[tuple[str, str]]:
    """``[(role, how)]`` this Maker honours for this thing alone (one-input
    chains included), best first (badge, then catalogue order)."""
    out = []
    for u in U.USE_AS:
        how = maker.badge(u, thing)["how"]
        if how in (U.BY_WORDS, U.NONE) and _single_chain(maker, u.id, thing, producers):
            how = U.TWO_STEP
        if how != U.NONE:
            out.append((u.id, how))
    return sorted(out, key=lambda rh: _RANK[rh[1]])


def _default(thing: Thing, options: list[str]) -> Optional[str]:
    for want in (HANDLE_DEFAULT.get(thing.aspect) if thing.handle else None,
                 THING_DEFAULT.get(thing.medium) if not thing.handle else None):
        if want and want in options:
            return want
    return options[0] if options else None


def _alternatives(maker_id: str, role: str, thing: Thing, amap: dict, engine: str) -> list:
    """Other Ready models of the Maker that honour this role for this thing."""
    from okuro.ai_models import recipes as R
    from okuro.media import make

    try:
        row = make._ability_row(maker_id, amap)
    except KeyError:
        return []
    mod = R.get_module(maker_id)
    out = []
    # a model's human name, never its id — told apart within its Module (make.engine_names)
    names = make.engine_names(row)
    for e in (row.get("details") or {}).get("engines") or []:
        if e.get("status") != "ready" or e.get("id") == engine or e.get("benched"):
            continue
        try:
            other = _Maker(mod, e["id"])
        except Exception:  # noqa: BLE001 — a model the scope does not show
            continue
        if other.badge(U.get(role), thing)["how"] != U.NONE:
            from okuro.ai_models.model_names import name_of

            out.append(names.get(e["id"]) or name_of(e))
    return out


def compile_roles(*, maker: str, roles: list, engine: Optional[str] = None,
                  quality: str = "quick", words: Optional[str] = None,
                  lines: Optional[list] = None) -> dict:
    """``{ok, badges, plan, question?, notice?}`` — the module doc. ``lines``:
    the Maker's OWN lines of words, each kept a line of its own after the
    person's words — a property he typed himself, "<his word>: <what okuro
    read>" (owner G2 "A": by words, every model; no badge, no role). Raises
    :class:`CompileError` (400), :class:`NotFound` (404),
    ``make.NotReady`` (409), ``use_as_coverage.HiddenEngine`` (404) or the
    isolation's refusal of the words (a ValueError, 400)."""
    from okuro.ai_models import recipes as R
    from okuro.extensions import isolation as ISO

    if quality not in ("quick", "best"):
        raise CompileError("quality is quick or best")
    if not isinstance(roles, list) or len(roles) > MAX_ROLES:
        raise CompileError(f"a step uses at most {MAX_ROLES} things at once")
    if lines is not None and (not isinstance(lines, list) or len(lines) > MAX_ROLES
                              or not all(isinstance(x, str) for x in lines)):
        raise CompileError(f"a step's own lines are at most {MAX_ROLES} texts")
    texts = [words] + [((r or {}).get("from") or {}).get("text") for r in roles
                       if isinstance(r, dict)] + [
        ((r or {}).get("focus") or {}).get("text") for r in roles
        if isinstance(r, dict) and isinstance(r.get("focus"), dict)] + [
        # the person's own edit of a property (gap G5) is the person's words too
        (((r or {}).get("from") or {}).get("reading") or {}).get("words") for r in roles
        if isinstance(r, dict) and isinstance((r.get("from") or {}).get("reading"), dict)] + [
        *(lines or [])]                      # his own lines (G2 "A") are his words too
    iso = ISO.current()
    guard = (ISO.checked_words(iso, [t for t in texts if isinstance(t, str)],
                               reads=ISO.READS_WORDS)
             if iso is not None else contextlib.nullcontext())
    with guard:
        mod = R.get_module(str(maker))
        if mod is None or mod.get("status") != R.LIVE:
            raise NotFound(f"there is no Module {maker!r} here")
        things: list[Thing] = []
        asked: list[Optional[str]] = []
        for i, r in enumerate(roles):
            if not isinstance(r, dict):
                raise CompileError(f"role {i} is {{use_as?, from, focus?}}")
            want = r.get("use_as")
            if want is not None and U.canonical(want) is None:
                raise CompileError(f"role {i}: {want!r} is no \"use as\" role okuro knows")
            things.append(thing_of(r.get("from"), r.get("focus")))
            asked.append(U.canonical(want) if want is not None else None)
        return _compile(mod, things, asked, engine, quality, words, lines)


def _resolve_engine(mod: dict, things: list, asked: list, engine: Optional[str],
                    quality: str, amap: dict) -> str:
    from okuro.media import make

    if engine:
        # a model chosen by hand passes Make's own gate (a tested model of it)
        try:
            row = make._ability_row(mod["id"], amap)
        except KeyError:
            raise NotFound(f"{mod.get('label') or mod['id']} has no models here") from None
        make.pin_gate(mod["id"], str(engine), row)
        return str(engine)
    named = [(u, t) for u, t in zip(asked, things) if u]

    def fits(e: str) -> bool:
        try:
            m = _Maker(mod, e)
        except Exception:  # noqa: BLE001
            return False
        return all(m.badge(U.get(u), t)["how"] != U.NONE for u, t in named)

    try:
        return _pick(mod["id"], quality, amap, fits=fits if named else None)
    except KeyError:
        raise NotFound(f"{mod.get('label') or mod['id']} has no models here") from None


def _compile(mod: dict, things: list[Thing], asked: list[Optional[str]],
             engine: Optional[str], quality: str, words: Optional[str],
             lines: Optional[list] = None) -> dict:
    amap = _amap()
    maker = _Maker(mod, _resolve_engine(mod, things, asked, engine, quality, amap))
    kind = maker_kind(mod["id"])
    producers = _producers_here(maker, quality, amap)

    # 1. every role gets a use_as: given, remembered, or pre-picked
    roles: list[Optional[str]] = list(asked)
    flags: list[dict] = [{} for _ in things]
    ranked = [_honoured(maker, t, producers) if roles[i] is None else []
              for i, t in enumerate(things)]
    options: list[list[str]] = [[r for r, _h in rk] for rk in ranked]
    open_ = []
    for i, t in enumerate(things):
        if roles[i]:
            continue
        mem = remembered(t.aspect, kind)
        if mem and mem in options[i]:
            roles[i], flags[i] = mem, {"remembered": True}
        else:
            open_.append(i)
    question = None
    with_options = [i for i in open_ if options[i]]
    if with_options:
        # ask about the most open role: one with no default of its own first
        ask = next((i for i in with_options if not (
            HANDLE_DEFAULT.get(things[i].aspect) if things[i].handle
            else THING_DEFAULT.get(things[i].medium))), with_options[0])
        for i in with_options:
            roles[i], flags[i] = _default(things[i], options[i]), {"preselected": True}
        question = {"role": ask, "slot": "use_as", "text": f"Use {things[ask].noun} as …?",
                    "options": [{"id": o, "label": U.get(o).label, "how": h}
                                for o, h in ranked[ask]],
                    "preselected": roles[ask]}

    # 2. one role per use_as; the Maker's own badge for each
    notices: list[str] = []
    seen: dict[str, int] = {}
    keep: list[int] = []
    for i, (r, t) in enumerate(zip(roles, things)):
        if r is None:
            notices.append(f"Nothing in {maker.label} can use {t.noun} — a Try in "
                           f"Discoveries could add a model that can.")
        elif r in seen:
            notices.append(f"Two things are used as the {U.get(r).label.lower()}; this "
                           f"version takes one of each.")
        else:
            seen[r] = i
            keep.append(i)
    own = {i: maker.badge(U.get(roles[i]), things[i]) for i in keep}
    refs = _ref_ports(maker, roles, things, keep, own)
    busy = {(own[i].get("via") or {}).get("port") for i in keep if own[i]["how"] == U.EXACT}
    busy |= {p for got in refs.values() for p, _a in got}
    busy.discard(None)
    targets = {roles[i] for i in keep if own[i]["how"] in (U.BY_WORDS, U.NONE)}
    chains = _plan_chains(maker, roles, things, targets, busy, producers)

    # 3. the plan: read steps, chain steps, then the Maker — numbered in order
    steps: list[dict] = []
    accepted: list[dict] = []
    for c in chains.values():
        if all(c is not a for a in accepted):
            accepted.append(c)
    for c in accepted:
        for s in c["steps"]:
            s["n"] = len(steps) + 1
            steps.append(s)
        for s in c["steps"]:
            for inp in s["inputs"]:
                if "pre" in inp["from"]:
                    inp["from"] = {"step": c["steps"][inp["from"]["pre"]]["n"]}
    reads: dict[tuple, int] = {}
    read_of: dict[int, int] = {}
    badges: dict[str, dict] = {}
    for i in keep:
        r, t, b = roles[i], things[i], own[i]
        u = U.get(r)
        chain = chains.get(r)
        how = U.TWO_STEP if chain else b["how"]
        read = None
        if how == U.BY_WORDS and t.medium == "image" and not t.reading and t.asset:
            key = (t.asset, t.focus)
            if key not in reads:
                steps.append({"read": True, "n": len(steps) + 1, "uses": [], "output": [],
                              "inputs": [_inp("picture", {"role": i}, t.focus)], "of": i})
                reads[key] = len(steps)
            read = reads[key]
            field = READ_FIELD.get(r, READ_DESCRIPTION)
            steps[read - 1]["uses"].append(r)
            if field not in steps[read - 1]["output"]:
                steps[read - 1]["output"].append(field)
            read_of[i] = (read, field)
        badges[r] = {"how": how, "via": _via(how, b, t, chain, read, read_of.get(i)),
                     "why": _why(how, u, t, maker, amap, chain, read), "role": i, **flags[i]}
        if how == U.NONE:
            alt = _alternatives(maker.id, r, t, amap, maker.engine)
            notices.append(f"This model can't use {t.noun} as the {u.label.lower()}"
                           + (f" — try {', '.join(alt[:2])}." if alt else
                              " — no model here can yet; a Try in Discoveries could add one."))
    plan = [_step_out(s, things) for s in steps]
    plan.append(_maker_step(maker, kind, roles, things, keep, badges, chains, read_of, words,
                            len(plan) + 1, kept=_kept_facts(roles, things, keep, badges),
                            refs=refs, lines=lines))
    out: dict = {"ok": not notices, "badges": badges, "plan": plan}
    if question:
        out["question"] = question
    if notices:
        out["notice"] = " ".join(notices)
    return out


def _step_out(s: dict, things: list) -> dict:
    """One read or chain step, as the plan answers it."""
    t = things[s["of"]]
    if s.get("read"):
        return {"step": s["n"], "module": "read", "uses": list(s["uses"]),
                "inputs": s["inputs"], "output": list(s["output"]),
                "note": f"okuro reads {t.noun} for the "
                        f"{', the '.join(U.get(r).label.lower() for r in s['uses'])}."}
    p: _Producer = s["producer"]
    if s.get("part"):
        does = (p.does or "cuts the {role} out of {thing}").format(
            role=U.get(s["part"]).label.lower(), thing=t.noun)
        note = f"{p.label} {does}" + (f" ({t.focus})" if t.focus else "") + "."
        uses = [s["part"]]
    elif p.does:
        role = next(iter(s["honours"]))
        note = f"{p.label} {p.does.format(role=U.get(role).label.lower(), thing=t.noun)}."
        uses = sorted(s["honours"], key=U.ids().index)
    else:
        uses = sorted(s["honours"], key=U.ids().index)
        note = (f"{p.label} makes one picture with the "
                f"{', the '.join(U.get(r).label.lower() for r in uses)}.")
    return {"step": s["n"], "module": p.id, "engine": p.engine, "uses": uses,
            "inputs": s["inputs"], **({"words": s["words"]} if s.get("words") else {}),
            "note": note}


def _ref_ports(maker: _Maker, roles: list, things: list, keep: list,
               own: dict) -> dict[int, list[tuple[str, str]]]:
    """CHAR-R: ``{role index: [(port, asset), …]}`` — every role the Maker
    takes exactly through a ROLE PORT gets a port of its own (the one rule,
    use_as_coverage.assign: one picture each, every role before any second
    view). A role given a KEPT thing's picture brings that picture first (the
    best match: the person chose it), then the kept thing's front view
    (studio_cast.ref_pictures). ``own`` is updated in place: an assigned role's
    badge names its first port; a role left without a port falls back to its
    words (by words when the Recipe can write it, else none)."""
    from okuro.media import use_as_coverage as C

    wants = []
    for i in keep:
        via = own[i].get("via") or {}
        if own[i]["how"] == U.EXACT and via.get("rule") == "role_port" and things[i].asset:
            wants.append((i, roles[i], [things[i].asset]))
    if not wants:
        return {}
    try:
        from okuro.media import studio_cast as SC
        from okuro.media import studio_facts as F

        pics = F.by_picture()
        wants = [(i, r, list(dict.fromkeys(
                    [*got, *[a for e in F.kept_as(got[0], r, pics) if e.get("role") == r
                             for a in SC.ref_pictures(e, best=got[0])]])))
                 for i, r, got in wants]
    except Exception as exc:  # noqa: BLE001 — no kept things readable: the given pictures only
        log.warning("kept things unreadable — no extra views for reference ports: %s", exc)
    got = C.assign(maker.cov, wants)
    out: dict[int, list[tuple[str, str]]] = {}
    for i, r, _pics in wants:
        ports = got["of"].get(i) or []
        if ports:
            own[i] = {**own[i], "via": {**own[i]["via"], "port": ports[0]}}
            out[i] = [(p, got["ports"][p]) for p in ports]
            continue
        t, u = things[i], U.get(r)
        describable = t.medium in ("text", "image") or bool(t.words)
        own[i] = {**own[i], "how": U.BY_WORDS if describable and maker.words_carry(u)
                  else U.NONE, "evidence": "no picture port is left for it"}
    return out


def _kept_name(asset: Optional[str], role: str) -> Optional[str]:
    """The name of the kept thing whose picture ``asset`` is, as ``role``."""
    if not asset:
        return None
    try:
        from okuro.media import studio_facts as F

        return next((e.get("name") for e in F.kept_as(asset, role, F.by_picture())
                     if e.get("role") == role and e.get("name")), None)
    except Exception:  # noqa: BLE001 — no kept things readable: no name
        return None


def _kept_facts(roles: list, things: list, keep: list, badges: dict) -> dict[int, list[str]]:
    """``{role index: facts}`` — Film plan A3: a role taken BY WORDS whose
    thing is a kept person, place or look (its picture, or a reading of it, as
    that thing's own role — studio_facts.kept_as, the rule the fact check holds
    the words to) carries that thing's facts in its line, as a film shot's
    words do. Read from the scope's kept things only when such a role exists."""
    want = [i for i in keep if badges[roles[i]]["how"] == U.BY_WORDS and things[i].asset]
    if not want:
        return {}
    from okuro.media import studio_facts as F

    try:
        pics = F.by_picture()
    except Exception as exc:  # noqa: BLE001 — no kept things readable: the check says what is missing
        log.warning("kept things unreadable — no kept facts in the words: %s", exc)
        return {}
    out: dict[int, list[str]] = {}
    for i in want:
        facts = [f for e in F.kept_as(things[i].asset, roles[i], pics) for f in e.get("facts") or []]
        if facts:
            out[i] = list(dict.fromkeys(facts))
    return out


def _maker_step(maker: _Maker, kind: str, roles: list, things: list, keep: list,
                badges: dict, chains: dict, read_of: dict, words: Optional[str],
                n: int, *, kept: Optional[dict] = None,
                refs: Optional[dict] = None, lines: Optional[list] = None) -> dict:
    """The Maker's own step: its FILE inputs (``inputs``), the one words
    string its Make sends (``words``, by the words template above) and where
    each line of it comes from (``words_from``). A by-words line of a kept
    thing carries its facts (``kept`` {role index: facts}: "<text> — fact;
    fact", the film shot's form; ``words_from`` names them). A role taken
    through REFERENCE ports (``refs`` {role index: [(port, asset)]}, CHAR-R)
    brings each of its pictures as an input and one line saying which of the
    step's pictures show it (:func:`ref_line`)."""
    from okuro.media.studio_facts import with_facts

    kept = kept or {}
    refs = refs or {}
    inputs: list[dict] = []
    for c in {id(c): c for c in chains.values()}.values():
        inputs.append({"port": c["feed"][1], "from": {"step": c["steps"][-1]["n"]},
                       "as": c["feed"][0]})
    verbatim, said, later = [], [], []
    for i in keep:
        r, t, b = roles[i], things[i], badges[roles[i]]
        focus = {"focus": t.focus} if t.focus else {}
        via = (b["via"] or [{}])[0]
        if b["how"] == U.EXACT and via.get("kind") == "port":
            inputs.append({"port": via["port"], "from": {"role": i}, "as": r, **focus})
            for port, asset in (refs.get(i) or [])[1:]:
                inputs.append({"port": port, "from": {"asset": asset}, "as": r})
            if t.said and i not in refs:
                # the picture goes in, and so does his edit of it (point 5a)
                said.append((WORDS_LINE.format(role=U.get(r).label.lower(), text=_line(t.said)),
                             {"from": {"role": i}, "as": r, "said": True}))
        elif b["how"] == U.TWO_STEP and t.said:
            # a step puts the role in a picture first; his edit moves on as words too
            said.append((WORDS_LINE.format(role=U.get(r).label.lower(), text=_line(t.said)),
                         {"from": {"role": i}, "as": r, "said": True}))
        elif b["how"] == U.EXACT and t.words:
            verbatim.append((_line(t.words), {"from": {"role": i}, "as": r, **focus}))
        elif b["how"] == U.BY_WORDS and i in read_of:
            step, field = read_of[i]
            later.append((WORDS_LINE.format(role=U.get(r).label.lower(),
                                            text=with_facts(READ_SLOT.format(n=step, field=field),
                                                            kept.get(i, []))),
                          {"from": {"step": step}, "as": r, "field": field, **focus,
                           **({"facts": kept[i]} if i in kept else {})}))
        elif b["how"] == U.BY_WORDS and t.words:
            said.append((WORDS_LINE.format(role=U.get(r).label.lower(),
                                           text=with_facts(_line(t.words), kept.get(i, []))),
                         {"from": {"role": i}, "as": r, **focus,
                          **({"facts": kept[i]} if i in kept else {})}))
    own = [(_line(words), {"from": {"text": str(words).strip()}})] \
        if words and str(words).strip() else []
    # his own lines (a property he typed, G2 "A"): each a line of its own
    own += [(_line(x), {"from": {"text": str(x).strip()}, "own": True}) for x in lines or []]
    # CHAR-R: which of the step's pictures show each role taken by reference
    order = list(maker.ports)
    filled = sorted({inp["port"] for inp in inputs},
                    key=lambda p: order.index(p) if p in order else len(order))
    number = {p: k + 1 for k, p in enumerate(filled)}
    refd = []
    for i in keep:
        if i in refs and badges[roles[i]]["how"] == U.EXACT:
            r = roles[i]
            nums = [number[p] for p, _a in refs[i] if p in number]
            line = ref_line(U.get(r).label.lower(), _kept_name(things[i].asset, r), nums)
            if line and things[i].said:            # his edit rides with the pictures (5a)
                line = f"{line} — {_line(things[i].said)}"
            refd.append((line, {"from": {"role": i}, "as": r,
                                **({"said": True} if things[i].said else {})}))
    lines = [x for x in own + refd + verbatim + said + later if x[0]]
    uses = [r for r, b in badges.items() if b["how"] != U.NONE]
    note = f"{maker.label} makes the {_RESULT_WORD.get(kind, kind)}"
    note += (f" with the {', the '.join(U.get(r).label.lower() for r in uses)}."
             if uses else ".")
    before = sorted({w["from"]["step"] for _l, w in lines if "step" in w["from"]}
                    | {i["from"]["step"] for i in inputs if "step" in i["from"]})
    if before:
        note += f" It takes the result of step {', '.join(map(str, before))}."
    return {"step": n, "module": maker.id, "engine": maker.engine, "uses": uses,
            "inputs": inputs, "words": "\n".join(line for line, _w in lines),
            "words_from": [w for _l, w in lines], "note": note}


def _line(text) -> str:
    """One line of the words template: the text on one line, trimmed."""
    return " ".join(str(text or "").split())


def _via(how: str, b: dict, t: Thing, chain: Optional[dict], read: Optional[int],
         read_field: Optional[tuple] = None) -> list:
    """What carries the role, as data with a plain ``says`` each."""
    src = b.get("via") or {}
    if how == U.TWO_STEP:
        out = []
        for s in chain["steps"]:
            p: _Producer = s["producer"]
            produces = bool(p.honours or s.get("part"))
            out.append({"kind": "step", "step": s["n"], "module": p.id, "engine": p.engine,
                        "by": "produces" if produces else "role_port",
                        **({"mode": p.mode} if produces and p.mode else {}),
                        "says": f"step {s['n']}: {p.label}"})
        role, port = chain["feed"]
        out.append({"kind": "port", "port": port, "as": role,
                    "says": f"its picture goes in as the {U.get(role).label.lower()}"})
        return out
    if how == U.EXACT:
        if src.get("port") and src.get("rule") in ("start_picture", "role_port"):
            return [{"kind": "port", "port": src["port"], "says": f"port {src['port']}"}]
        return [{"kind": "coverage", "rule": src.get("rule"), "source": b.get("source"),
                 "says": b.get("evidence") or ""}]
    if how == U.BY_WORDS:
        first = ([{"kind": "read", "step": read, "field": read_field[1],
                   "says": f"okuro reads it first (step {read})"}]
                 if read is not None else
                 [{"kind": "reading", "reading": t.reading, "handle": t.handle,
                   "says": f"the reading's {t.handle}"}] if t.reading else [])
        return [*first, {"kind": "translator", "says": "the Recipe's translator writes it"}]
    return []


__all__ = ["BASE_ROLES", "BASE_RULE", "MAX_SAID", "READ_ALIASES", "READ_FIELD", "READ_SLOT",
           "REF_LINE", "WORDS_LINE",
           "CompileError", "HANDLE_DEFAULT", "NotFound", "PRODUCES",
           "THING_DEFAULT", "Thing", "compile_roles", "field_handles", "maker_kind", "ref_line",
           "remember", "remembered", "thing_of"]
