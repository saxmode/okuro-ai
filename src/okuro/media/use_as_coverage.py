# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Which "use as" roles (media/use_as) a Maker can honour, and how —
#          okuro-studio v2 package S3ab. Coverage of one (Module, engine) =
#          what its Recipe DERIVES (ports, input-map slots, request
#          placeholders, modes, translator: the one rule table DERIVE below)
#          overridden by the STORED evidence rows of that Recipe version
#          (recipe_use_as, okuro.db only — migration 250). Reads only; the
#          one writer is record().
# index:
#   DERIVED (source of a computed badge) · class Facts / def facts (what a
#   Recipe really has) · class Rule / DERIVE (THE derivation table) ·
#   def derive (Facts -> one badge per role) · def role_ports / def assign
#   (CHAR-R: kept pictures into reference ports, one rule) · def stored / def record
#   (recipe_use_as) · def for_recipe (derived ∪ stored) · def coverage
#   (Module [+ engine] -> {use_as: badge}; no engine = the best of the
#   Module's live Recipes this scope shows)
# AGENT_HEADER_END -->
"""Coverage: the honesty badge of every "use as" role on one Maker.

The badge ladder is media/use_as.HOW (exact > two_step > by_words > none).
A badge is ``{how, via, evidence, source, recipe}``:

* ``via`` — what carries the role (a port, slots, a request placeholder, the
  translator, a mode), as data;
* ``evidence`` — the same in plain words, naming where it was read;
* ``source`` — ``derived`` (computed here from the Recipe), or the stored
  row's own (``atlas``, ``test_run``, ``owner``);
* ``recipe`` — ``"<id> v<version>"`` it speaks for (None: the Module's own
  code runs, no Recipe).

**Derivation reads only what okuro's contracts name** — a port's role, the
start picture port (recipes.PICTURE_SLOTS), the Module's ``seconds`` knob as
the graph slot ``frames`` (recipe_graph.values_for) or the request
placeholder ``setting.seconds`` (runtime_http), a mode's registry variant
``speech``, the Recipe's translator. It never names a model. What it cannot
see (a translator that writes a dialogue block into a mode that names no
sound, a slot okuro has no rule for) is a stored row with evidence.

**Two-step** is never derived here: a chain through another Maker is the role
compiler's plan (S3c). A stored row may say it.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Callable, Optional

from okuro.media import use_as as U

log = logging.getLogger("okuro.media.use_as_coverage")

#: ``source`` of a badge computed from the Recipe (a stored row has its own).
DERIVED = "derived"
#: The sources a stored row may name (``record`` refuses another).
SOURCES = ("atlas", "test_run", "owner")
#: The Module knob that sets a result's length, and where a Recipe reads it
#: (recipe_graph.values_for turns it into the graph slot ``frames``; a
#: runtime request reads it as ``{{setting.seconds}}``).
DURATION_PARAM, DURATION_SLOT, DURATION_PLACEHOLDER = "seconds", "frames", "setting.seconds"
#: The port whose file is the picture a result starts from
#: (recipes.port_slots: it also fills the start_image slot).
START_PORT = "image"
#: The mode registry's variant of a mode that SPEAKS its words (tts).
SPEECH_VARIANT = "speech"

_RANK = {h: i for i, h in enumerate(U.HOW)}


@dataclass
class Facts:
    """What one Recipe version (inside its Module) really has."""

    module: str
    label: str
    result: tuple[str, ...]                 # result media (use_as.RESULT_MEDIA)
    reads: dict[str, dict]                  # file port -> spec its artefact reads
    text: bool                              # the Module has a words port
    translator: Optional[str]               # "translator" | "driver" | None
    duration: Optional[dict] = None         # via of the length knob, when read
    speech: Optional[str] = None            # the mode that speaks its words
    recipe: Optional[dict] = None           # {"id", "version"} or None
    data: bool = False                      # a data artefact was read (vs the Module only)
    modes: tuple[str, ...] = field(default_factory=tuple)


def _modes_of(mod: dict, rec: Optional[dict]) -> list[str]:
    from okuro.ai_models import recipes as R

    if rec is not None:
        return R.declared_modes(rec, mod)
    return list(dict.fromkeys(list(mod.get("modes") or []) + list(mod.get("when_modes") or {})))


def _result_of(mod: dict, modes: list[str]) -> tuple[str, ...]:
    from okuro.ai_models import modes as M
    from okuro.ai_models.recipes import output_parts

    outs = [M.get(m).output for m in modes if M.get(m) is not None]
    outs = outs or [str((mod.get("output") or {}).get("type") or "")]
    parts = [p for o in outs for p in output_parts(o)]
    return tuple(p for p in U.RESULT_MEDIA if p in parts)


def _duration(mod: dict, rec: Optional[dict], modes: list[str]) -> Optional[dict]:
    """Where the Recipe reads the Module's length knob, or None."""
    from okuro.ai_models import recipes as R

    if rec is None or DURATION_PARAM not in (mod.get("user_params") or {}):
        return None
    if rec.get("runner") == "runtime-http":
        from okuro.inference.runtime_http import placeholders_of

        for m in modes or list(rec.get("requests") or {}):
            entry = (rec.get("requests") or {}).get(m) or {}
            if DURATION_PLACEHOLDER in placeholders_of(entry.get("request") or {}):
                return {"param": DURATION_PARAM, "request": DURATION_PLACEHOLDER, "mode": m}
        return None
    for m in modes or [None]:
        _graph, imap = R.mode_graph(rec, m)
        if DURATION_SLOT in imap:
            return {"param": DURATION_PARAM, "slot": DURATION_SLOT,
                    **({"mode": m} if m else {})}
    return None


def facts(mod: dict, rec: Optional[dict]) -> Facts:
    """What ``rec`` (a Recipe version of Module row ``mod``; None = no data
    Recipe, the Module's own code runs) really has."""
    from okuro.ai_models import modes as M
    from okuro.ai_models import recipes as R
    from okuro.inference.recipe_driver import handles_prompt
    from okuro.inference.recipe_translator import has_translator

    data = rec is not None and rec.get("runner") in R.DATA_RUNNERS
    rec_ = rec if data else None
    modes = _modes_of(mod, rec_)
    ports = R.check_ports(mod.get("ports") or {}, where=f"Module {mod.get('id')} ports",
                          stored=True)
    files = {p: s for p, s in ports.items() if s["media"] != "text"}
    if data:
        read: set = set()
        for m in modes or [None]:
            read |= R._mode_ports(rec_, m, mod)
        reads = {p: s for p, s in files.items() if p in read}
    else:
        # a code runner takes what its Module requires (make refuses without it)
        reads = {p: s for p, s in files.items() if s.get("required")}
    translator = None
    if rec_ is not None:
        if handles_prompt(rec_):
            translator = "driver"
        elif has_translator(rec_.get("prompt")):
            translator = "translator"
    text = any(s["media"] == "text" for s in ports.values())
    speech = next((m for m in modes
                   if M.get(m) is not None and M.get(m).variant == SPEECH_VARIANT), None)
    return Facts(module=str(mod.get("id") or ""), label=str(mod.get("label") or mod.get("id")),
                 result=_result_of(mod, modes), reads=reads, text=text,
                 translator=translator, duration=_duration(mod, rec_, modes),
                 speech=speech if text else None,
                 recipe={"id": rec["id"], "version": rec["version"]} if rec else None,
                 data=data, modes=tuple(modes))


# --- THE derivation table -------------------------------------------------------------
#
# One row per rule, read top to bottom for every role; the FIRST rule whose test
# holds gives the role its badge. A test returns the ``via`` (what carries the
# role) or None. ``says`` is the evidence sentence, filled from the via.
#
#  rule            roles              badge     the Recipe has …
#  not_for_result  any                none      a result none of the role's media (voice on a picture)
#  role_port       any                exact     a file port with this role that its artefact reads
#  start_picture   start_frame        exact     the start picture port (image) its artefact reads
#  duration        pace               exact     the Module's seconds knob, read as slot frames / setting.seconds
#  spoken_words    lines              exact     a words port and a mode whose variant is speech (tts)
#  words_port      topic              exact     a words port (the words are the topic)
#  translator      any words-carried  by_words  a words port and a translator (or driver) that writes it
#  no_translator   any words-carried  none      a words port, but the words reach the model as typed
#  no_input        any                none      nothing that takes this role


@dataclass(frozen=True)
class Rule:
    id: str
    how: str
    test: Callable[[U.UseAs, Facts], Optional[dict]]
    says: str


def _not_for_result(u: U.UseAs, f: Facts) -> Optional[dict]:
    if set(u.shapes) & set(f.result):
        return None
    return {"result": list(f.result), "steers": list(u.shapes)}


def _role_port(u: U.UseAs, f: Facts) -> Optional[dict]:
    """A file port whose role (or one of whose reference roles, CHAR-R) is
    ``u`` and that the artefact reads: ``{port, role}`` — and ``ports``, every
    such port in the Module's port order, when there are several (reference
    ports: one kept picture each, :func:`assign` fills them)."""
    from okuro.ai_models.recipes import port_roles

    ports = [p for p, s in f.reads.items() if u.id in port_roles(s)]
    if not ports:
        return None
    return {"port": ports[0], "role": u.id, **({"ports": ports} if len(ports) > 1 else {})}


def _start_picture(u: U.UseAs, f: Facts) -> Optional[dict]:
    from okuro.ai_models.recipes import port_slots

    if u.id != "start_frame" or START_PORT not in f.reads or f.reads[START_PORT].get("role"):
        return None
    return {"port": START_PORT, "slots": list(port_slots(START_PORT, f.reads[START_PORT])[1])}


def _duration_rule(u: U.UseAs, f: Facts) -> Optional[dict]:
    return dict(f.duration) if u.id == "pace" and f.duration else None


def _spoken(u: U.UseAs, f: Facts) -> Optional[dict]:
    return {"port": "text", "mode": f.speech} if u.id == "lines" and f.speech else None


def _words_port(u: U.UseAs, f: Facts) -> Optional[dict]:
    return {"port": "text"} if u.id == "topic" and f.text else None


def _translator(u: U.UseAs, f: Facts) -> Optional[dict]:
    return {"port": "text", "translator": f.translator} if (u.words and f.text and
                                                            f.translator) else None


def _no_translator(u: U.UseAs, f: Facts) -> Optional[dict]:
    return {"port": "text", "translator": None} if u.words and f.text else None


def _no_input(u: U.UseAs, f: Facts) -> Optional[dict]:
    return {}


DERIVE: tuple[Rule, ...] = (
    Rule("not_for_result", U.NONE, _not_for_result,
         "{module} makes {result}; {role} steers {steers}"),
    Rule("role_port", U.EXACT, _role_port,
         "{port_words} (role {role}) read by {recipe}"),
    Rule("start_picture", U.EXACT, _start_picture,
         "the start picture port {port} is read by {recipe} (slots {slots})"),
    Rule("duration", U.EXACT, _duration_rule,
         "{module}'s {param} knob is read by {recipe} as {where}"),
    Rule("spoken_words", U.EXACT, _spoken,
         "{module}'s words are spoken as written (mode {mode})"),
    Rule("words_port", U.EXACT, _words_port,
         "{module}'s words port carries the topic"),
    Rule("translator", U.BY_WORDS, _translator,
         "{recipe}'s {translator} writes a description of it into the model's words"),
    Rule("no_translator", U.NONE, _no_translator,
         "{recipe} has no translator: the words reach the model as typed"),
    Rule("no_input", U.NONE, _no_input,
         "nothing in {recipe} takes it"),
)


def _recipe_name(f: Facts) -> str:
    if f.recipe:
        return f"{f.recipe['id']} v{f.recipe['version']}"
    return f"{f.label}'s own code"


def _say(rule: Rule, u: U.UseAs, f: Facts, via: dict) -> str:
    vals = {"module": f.label, "role": u.label.lower(), "recipe": _recipe_name(f),
            "result": " + ".join(f.result) or "no result a role steers",
            "steers": " / ".join(u.shapes),
            "where": (f"slot {via['slot']}" if via.get("slot") else
                      f"placeholder {{{{{via.get('request')}}}}}"),
            "port_words": (f"ports {', '.join(via['ports'])} (one picture each)"
                           if via.get("ports") else f"port {via.get('port')}"),
            **{k: (", ".join(v) if isinstance(v, list) else v) for k, v in via.items()}}
    try:
        return rule.says.format(**vals)
    except (KeyError, IndexError):
        return rule.says


def derive(f: Facts) -> dict[str, dict]:
    """``{use_as: badge}`` for every catalogue role, by :data:`DERIVE`."""
    out: dict[str, dict] = {}
    for u in U.USE_AS:
        for rule in DERIVE:
            via = rule.test(u, f)
            if via is None:
                continue
            out[u.id] = {"how": rule.how, "via": {"rule": rule.id, **via},
                         "evidence": _say(rule, u, f, via), "source": DERIVED,
                         "recipe": _recipe_name(f) if f.recipe else None}
            break
    return out


# --- reference ports: which kept picture goes where (CHAR-R) ----------------------------

def role_ports(cov: dict, role: str) -> list[str]:
    """The ports a coverage reads ``role`` through EXACTLY by a role port, in
    the Module's port order ([] when it reads the role otherwise or not)."""
    b = (cov or {}).get(role) or {}
    via = b.get("via") or {}
    if b.get("how") != U.EXACT or via.get("rule") != "role_port" or not via.get("port"):
        return []
    return [str(p) for p in (via.get("ports") or [via["port"]])]


def assign(cov: dict, wants: list, *, busy=()) -> dict:
    """Kept pictures into role ports — ONE rule for a film's keyframe and a
    Studio role step. ``wants`` = ``[(key, role, [asset, …])]`` in the order
    they matter, each list best first. Round 1 gives every want its FIRST
    picture (the first free port that reads its role), round 2 the next, and
    so on while ports are left: every role gets a picture before any gets a
    second view. ``busy`` = ports taken already. Returns ``{"ports": {port:
    asset}, "of": {key: [port, …]}}`` in port order; a key that got no port is
    not in ``of`` (its role is not taken exactly here)."""
    taken = {str(p) for p in busy or ()}
    ports: dict[str, str] = {}
    of: dict = {}
    queues = [(key, role, [a for a in dict.fromkeys(pics or []) if a])
              for key, role, pics in wants or []]
    depth = max((len(q[2]) for q in queues), default=0)
    for n in range(depth):
        for key, role, pics in queues:
            if n >= len(pics) or pics[n] in ports.values():
                continue
            free = next((p for p in role_ports(cov, role) if p not in taken), None)
            if free is None:
                continue
            taken.add(free)
            ports[free] = pics[n]
            of.setdefault(key, []).append(free)
    return {"ports": ports, "of": of}


# --- stored evidence rows (recipe_use_as) ---------------------------------------------

def _db(db=None):
    # catalogue: okuro.db only, never an isolation's store
    from okuro.extensions.isolation import unscoped

    return unscoped(db)


def stored(recipe_id: str, version: int, *, db=None) -> dict[str, dict]:
    """The stored rows of one Recipe version: ``{use_as: badge}``. {} when
    there are none or the store predates the table."""
    try:
        rows = _db(db).fetchall(
            "SELECT use_as, how, via, evidence, source FROM recipe_use_as "
            "WHERE recipe_id = ? AND version = ?", (str(recipe_id), int(version)))
    except Exception as exc:  # noqa: BLE001 — a store before migration 250: none stored
        log.debug("recipe_use_as unreadable: %s", exc)
        return {}
    out: dict[str, dict] = {}
    for r in rows:
        role = U.canonical(r["use_as"])
        if role is None or r["how"] not in U.HOW:
            log.warning("recipe_use_as: %s v%s has a row okuro cannot read (%r, %r) — skipped",
                        recipe_id, version, r["use_as"], r["how"])
            continue
        try:
            via = json.loads(r["via"] or "{}")
        except (TypeError, ValueError):
            via = {}
        out[role] = {"how": r["how"], "via": via if isinstance(via, dict) else {},
                     "evidence": r["evidence"], "source": r["source"],
                     "recipe": f"{recipe_id} v{int(version)}"}
    return out


def record(recipe_id: str, version: int, use_as: str, how: str, *, evidence: str,
           source: str, via: Optional[dict] = None, db=None) -> dict:
    """Write (or replace) ONE evidence row. Refused (ValueError): an unknown
    role, badge or source, no evidence, or a Recipe version that does not
    exist."""
    from okuro.ai_models import recipes as R

    role = U.canonical(use_as)
    if role is None:
        raise ValueError(f"{use_as!r} is no \"use as\" role okuro knows")
    if how not in U.HOW:
        raise ValueError(f"how is one of {', '.join(U.HOW)}, not {how!r}")
    if source not in SOURCES:
        raise ValueError(f"source is one of {', '.join(SOURCES)}, not {source!r}")
    if not str(evidence or "").strip():
        raise ValueError("a stored badge needs its evidence (where it was seen)")
    d = _db(db)
    if R.get(str(recipe_id), int(version), db=d) is None:
        raise ValueError(f"no Recipe {recipe_id} v{version}")
    d.execute("INSERT OR REPLACE INTO recipe_use_as (recipe_id, version, use_as, how, via, "
              "evidence, source) VALUES (?, ?, ?, ?, ?, ?, ?)",
              (str(recipe_id), int(version), role, how,
               json.dumps(via or {}, ensure_ascii=False, sort_keys=True), str(evidence).strip(),
               source))
    return stored(str(recipe_id), int(version), db=d)[role]


def for_recipe(mod: dict, rec: Optional[dict], *, db=None) -> dict[str, dict]:
    """Coverage of ONE Recipe version (None: the Module's own code): derived,
    then every stored row of that version over it."""
    out = derive(facts(mod, rec))
    if rec is not None:
        out.update(stored(rec["id"], rec["version"], db=db))
    return {u.id: out[u.id] for u in U.USE_AS}


# --- one Maker -----------------------------------------------------------------------

class HiddenEngine(LookupError):
    """An engine this scope does not show (okuro.ai_models.hidden)."""


def _shows_hidden() -> bool:
    from okuro.extensions.isolation import current

    iso = current()
    return bool(iso is not None and iso.shows_hidden)


def _hidden(engine: str) -> bool:
    from okuro.ai_models.hidden import engine_hidden

    try:
        return bool(engine_hidden(engine))
    except Exception as exc:  # noqa: BLE001 — cannot tell: not shown
        log.warning("hidden check for %s failed (%s); treated as hidden", engine, exc)
        return True


def coverage(module: str, engine: Optional[str] = None, *, db=None) -> dict[str, dict]:
    """``{use_as: badge}`` of one Maker. With ``engine``: its LIVE Recipe in
    ``module`` (none, or a removed runner: the Module's own code). Without:
    the best badge per role over the Module's live Recipes this scope shows
    (hidden engines only inside an isolation that shows them). Raises
    KeyError for an unknown Module, :class:`HiddenEngine` for an engine this
    scope does not show."""
    from okuro.ai_models import recipes as R

    mod = R.get_module(str(module), db=db)
    if mod is None:
        raise KeyError(module)
    shows = _shows_hidden()
    if engine:
        if not shows and _hidden(engine):
            raise HiddenEngine(engine)
        rec = R.recipe_for(mod["id"], None, str(engine), db=db)
        recs = [rec if rec is not None and not R.is_removed_runner(rec.get("runner")) else None]
    else:
        recs = [r for r in R.list_recipes(module=mod["id"], status=R.LIVE, db=db)
                if not R.is_removed_runner(r.get("runner"))
                and (shows or not _hidden(r["model_ref"]))] or [None]
    best: dict[str, dict] = {}
    for rec in recs:
        for role, badge in for_recipe(mod, rec, db=db).items():
            if role not in best or _RANK[badge["how"]] < _RANK[best[role]["how"]]:
                best[role] = badge
    return {u.id: best[u.id] for u in U.USE_AS}


__all__ = ["DERIVE", "DERIVED", "Facts", "HiddenEngine", "Rule", "SOURCES", "assign",
           "coverage", "derive", "facts", "for_recipe", "record", "role_ports", "stored"]
