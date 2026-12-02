# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The translate PREVIEW (okuro-studio v2 package S3ab; POST
#          /api/make/translate): the words a Make of these words WOULD send its
#          model — written now, by the same code the Make runs — with the
#          translator's notice when the words are too weak, and a TICKET kept
#          on the server (studio_previews, the scope's own store) whose opaque
#          id the Make may bring back: it then sends exactly these words and
#          reuses exactly this research ("he sees both prompts"; the research
#          counts once). No job is queued, no Made item is made, the
#          picture/clip model never runs. It DOES what the Make's prompt step
#          does, earlier: the kind guess, the term finder, a web search for new
#          terms (normal scope) or ticked ones (isolation), a deepen on request
#          — and it writes their rows (see the module doc).
# index: MEMO_* · NO_RECIPE · TICKET_TTL_S · def inputs_of / inputs_hash (what
#        a ticket is for) · tickets: _issue / _load / _sweep (studio_previews)
#        · def preview · def accepted (Make: the id -> the ticket, if it holds)
# AGENT_HEADER_END -->
"""Preview the words a Make would send — before the Make.

**Exactly as a make.** The request is resolved by Make's own submit check
without queueing (``make.QUEUE._prepare``: the Module, the picture-in rule,
the pick ladder or the pin, the kind guess, the research choice, the Recipe
pin) — inside an isolation that is its own queue, whose prepare runs the
isolation's word check and input check first. The job it would run then
writes its prompt with the run's own step (``module_runner.write_prompt``:
the run's Recipe view and mode, research notes, kinds, then the check the
run makes on the words its model would get).

**What it does besides answering (the Make's prompt step, done earlier).**

========================  ==================================================
language-model calls      the kind guess (when the Module has confirmed
                          kinds), the term finder, a summary per searched or
                          deepened term, the translator — each only when the
                          make would make it, each answered from its memo
                          when it can be
web search                new terms in normal scope (okuro's search provider,
                          which may be a paid key); inside an isolation only
                          the terms the owner ticked (the bundled SearXNG);
                          ``research.deepen`` = one more round per named term
rows it writes            ``recipe_translations`` (the words, first write
                          wins — never replaced), ``kind_guesses``,
                          ``prompt_research_terms``, ``prompt_research_rounds``,
                          ``studio_previews`` (the ticket) — every one in the
                          running scope's store (isolation.TABLES): inside an
                          isolation its own ``store.db``, never okuro.db
GPU                       none for the picture/clip model. Inside an
                          isolation the writer, the word judge and the input
                          check are LOCAL models: the bridge's ``local``
                          provider / okuro.bridge.decide reach okuro's
                          loopback gateway (inference/gateway.py), whose
                          manager starts an engine only under an INTERACTIVE
                          broker lease in the GPU queue (waiting its turn, up
                          to the queue wait) and counts each request on that
                          lease — the same path a Make's prompt step takes. So
                          a preview may cause the writer or the judge to load
========================  ==================================================

Pages call it on an explicit action, never per keystroke.

**The ticket is the server's** (controller decision 2026-11-05: never trust
derived state a client carries back). The preview stores one row in the
scope's own ``studio_previews`` — the memo key the words sit under, the
research rounds the writer read, the person's words, the translator's words
and the words the model gets, a sha256 of every input that decides them
(:func:`inputs_of`), the time — and answers only its opaque id (``preview``).
POST /api/make with ``preview`` = that id: Make's submit check prepares the
job, :func:`accepted` loads the row from the CURRENT scope's store and
recomputes the hash on that job (resolved engine, Recipe id + version,
prompt-block sha, served mode and files, scope …). Only when the row exists,
is younger than :data:`TICKET_TTL_S` and the hash is equal does the run read
exactly those rounds (no term finder, no search, no deepen again) and send
the memo row's words — and only when that row still holds the ticket's very
words, even if the bridge's route changed meanwhile. Anything else — an
unknown, expired or other-scope id, another request — is never an error:
the make prepares fresh, as without one. Old tickets are deleted lazily.

**Isolation.** Inside one the whole preview runs under ``checked_words`` on
the words (no word reaches a language model before the isolation's check —
the bridge refuses otherwise, isolation.REFUSED_UNCHECKED); every writer call
names the isolation's own local writer, and the written words pass the check
the run makes (READS_MODEL_WORDS) before they are shown. A ticket is stored
only after both checks passed, in the isolation's own store. Nothing of an
isolated preview reaches a cloud writer.

A plain ``recipe_translator.dry_run`` is not a preview: it keys like a test
batch (no research notes, no kinds).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import re
import time
import uuid
from typing import Optional

log = logging.getLogger("okuro.media.translate_preview")

#: What the preview did to the translator's memo (``memo``) — the dry run's
#: words: it held these words' translation and gave it back / it kept a new
#: one, which the Make will send / nothing is remembered (no translator, a
#: driver writes the words at run time, or the Module's own code runs).
MEMO_REMEMBERED, MEMO_SEEDED, MEMO_NONE = "remembered", "seeded", "none"
#: Why a preview shows the words as typed: no data Recipe runs this make.
NO_RECIPE = ("this model runs on okuro's own code, with no Recipe translator: its words "
             "reach it as typed")
#: How long a ticket holds (controller decision 2026-11-05: 30 minutes).
TICKET_TTL_S = 30 * 60
#: The inputs' shape; a ticket hashed by another shape never matches.
INPUTS_VERSION = 3
_TICKET_ID = re.compile(r"^[0-9a-f]{32}$")


def _now() -> float:
    return time.time()


def _research_key(choice: Optional[dict]) -> Optional[dict]:
    """The part of a research choice that decides the words: off, or which
    terms. ``search`` and ``deepen`` are what to DO — the preview did it."""
    if not choice:
        return None
    if choice.get("off"):
        return {"off": True}
    return {"terms": list(choice.get("terms") or [])}


def _served_mode(job, rec: Optional[dict]) -> Optional[str]:
    """The mode the job's run would be (its files x the Recipe's modes)."""
    if rec is None:
        return None
    from okuro.media import make, module_runner

    try:
        view = module_runner.recipe_of_job(job.ability, job.engine, job.recipe_pin,
                                           settings=dict(job.settings or {}),
                                           module_row=make._module_row(job.ability))
        return view.get("served_mode")
    except Exception as exc:  # noqa: BLE001 — no mode: the run refuses; nothing matches it
        return f"refused: {exc}"[:200]


def inputs_of(job) -> dict:
    """Everything of a prepared Make job that decides the words its model
    gets: the scope, the Maker, the resolved model, the Recipe version (and
    its prompt block), the mode its files make it, quality, words, settings
    and files, the kind and the guess, the research choice, levers, a change,
    a take, a list row."""
    from okuro.extensions.isolation import scope_name
    from okuro.inference.prompt_assistant import planned
    from okuro.inference.recipe_translator import instruction
    from okuro.media import make

    rec = make.graph_recipe(job.ability, job.engine, job.recipe_pin)
    prompt = json.dumps((rec or {}).get("prompt") or {}, sort_keys=True, default=str)
    return {"v": INPUTS_VERSION, "scope": scope_name(), "ability": job.ability,
            "engine": job.engine, "recipe": [rec["id"], rec["version"]] if rec else None,
            "prompt": hashlib.sha256(prompt.encode("utf-8")).hexdigest() if rec else None,
            "prompt_contract": hashlib.sha256(instruction((rec or {}).get("prompt"))
                                               .encode("utf-8")).hexdigest(),
            "served_mode": _served_mode(job, rec), "recipe_pin": job.recipe_pin,
            "mode": job.mode, "quality": job.quality, "words": job.words,
            "settings": job.settings, "kind": job.kind, "guess_on": job.guess_on,
            "research": _research_key(job.research), "lever_values": job.lever_values,
            "changes": job.changes, "base": job.base, "variant": job.variant,
            "set_row": job.set_row, "writer": list(planned() or []),
            # only when set: a ticket of a request without one stays what it was
            **({"camera": job.camera} if getattr(job, "camera", None) else {})}


def inputs_hash(job) -> str:
    blob = json.dumps(inputs_of(job), sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# --- tickets: the server's own rows (studio_previews, the scope's store) ----------------

def _db():
    from okuro.extensions.isolation import scoped_db

    return scoped_db()


def _sweep(d) -> None:
    """Delete the tickets older than :data:`TICKET_TTL_S` (lazily, on use)."""
    try:
        d.execute("DELETE FROM studio_previews WHERE created_at < ?", (_now() - TICKET_TTL_S,))
    except Exception as exc:  # noqa: BLE001 — a sweep never fails a preview or a make
        log.debug("preview tickets not swept: %s", exc)


def _issue(*, inputs: str, memo: Optional[str], research: Optional[list], words: str,
           translation: Optional[str], sent: Optional[str]) -> Optional[str]:
    """Store one ticket in the scope's store; its opaque id (None when the
    store cannot keep it — the preview still answers, without a ticket)."""
    tid = uuid.uuid4().hex
    try:
        d = _db()
        _sweep(d)
        d.execute("INSERT INTO studio_previews (id, inputs, memo, research, words, translation, "
                  "sent, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                  (tid, inputs, memo, None if research is None else json.dumps(research),
                   words, translation, sent, _now()))
    except Exception as exc:  # noqa: BLE001
        log.warning("translate preview: the ticket could not be kept (%s)", exc)
        return None
    return tid


def _load(ticket_id) -> Optional[dict]:
    """The ticket ``ticket_id`` from the CURRENT scope's store, while it is
    young enough; None for anything else (never raises)."""
    if not isinstance(ticket_id, str) or not _TICKET_ID.match(ticket_id):
        return None
    try:
        d = _db()
        _sweep(d)
        row = d.fetchone("SELECT * FROM studio_previews WHERE id = ?", (ticket_id,))
    except Exception as exc:  # noqa: BLE001 — no table here: no ticket
        log.debug("preview ticket %s unreadable: %s", ticket_id, exc)
        return None
    if not row or float(row.get("created_at") or 0) < _now() - TICKET_TTL_S:
        return None
    try:
        research = json.loads(row["research"]) if row.get("research") else None
    except (TypeError, ValueError):
        return None
    return {**dict(row), "research": research}


def _memo_of(job, view: dict, step: dict) -> Optional[str]:
    """The memo key the step's words sit under — read back from the store, so
    a ticket never names a row that is not there. None when nothing is
    remembered."""
    from okuro.inference import recipe_translator as T
    from okuro.media import research as R

    who = step.get("translator") or {}
    if not step.get("translated") or not who.get("provider"):
        return None
    kinds = None
    if job.guess_on and job.guess_on == job.engine:
        from okuro.ai_models.model_shelf import confirmed_kinds

        kinds = confirmed_kinds(job.ability) or None
    used = (step.get("research") or {}).get("used") or []
    facts = (R.notes_at(used) or ([], []))[0] if used else []
    key = T.memo_key_of(step.get("words") or "", view.get("prompt") or {},
                        provider=who["provider"], model=who.get("model"),
                        mode=view.get("served_mode"), kinds=kinds, facts=facts or None)
    row = T.recall(key)
    said = step.get("translation") or step.get("sent")
    if not row or row.get("words") != (step.get("words") or "") or row.get("sent") != said:
        log.warning("translate preview: the words are not remembered under the run's key — "
                    "no memo in the ticket")
        return None
    return key


#: why the preview's model calls ask okuro's gateway (GET /okuro/callers, the GPU page)
PURPOSE = "Studio · writing a step's words"


def preview(*, ability: str, words: str, quality: str = "quick",
            engine: Optional[str] = None, settings: Optional[dict] = None,
            kind: Optional[str] = None, research: Optional[dict] = None,
            camera: Optional[dict] = None) -> dict:
    """``{sent, translated, notice, aspect, params, memo, preview}`` for these
    words on this Maker — ``preview`` is the opaque id of the server's ticket
    (module doc; None when the store could not keep one) — plus ``words``,
    ``translation`` (the translator's own words when the Recipe's fixed
    rewrite changed them), ``reuse``, ``translator`` {provider, model, …},
    ``recipe`` {id, version}, ``mode``, ``engine``, ``pick`` (which model and
    why — Make's own answer), ``research`` (the rounds the words used) and
    ``by: driver`` / ``why`` when no translator writes them. ``camera``: the
    request's camera v1 (a Studio step's, Film plan A2) — part of what the
    ticket is for, so the Make that brings it back sends these very words.

    Side effects: the module doc's table (the Make's prompt step, earlier).

    Raises as Make's submit does (``make.NotReady``, ``KeyError`` for an
    unknown ability, ``ValueError`` for a refusal — an isolation's word check
    included), ``RunRefused`` when the run's Recipe cannot run these settings,
    ``TranslatorFailed`` when the translator fails. A refused or failed
    preview stores no ticket."""
    from okuro.extensions import isolation as ISO
    from okuro.media import make, module_runner

    from okuro.bridge.local import asking_for

    iso = ISO.current()
    # the words as the Make's job carries them (make.canonical_words): the check the
    # isolated queue's submit makes on them is then the one this guard passed
    guard = (ISO.checked_words(iso, [make.canonical_words(words)], reads=ISO.READS_WORDS)
             if iso is not None else contextlib.nullcontext())
    # every model call below says why it asks (GPU page) — pinned: the Make's
    # prompt step it runs is not a Make
    with guard, asking_for(PURPOSE, pin=True):
        job = make.QUEUE._prepare(ability=ability, words=words, quality=quality,
                                  settings=settings, engine=engine or None, kind=kind or None,
                                  research=research, **({"camera": camera} if camera else {}))
        # the last check of every Make before it is queued: no hidden model
        # outside an isolation that shows it, nothing from a denied request
        ISO.admit_make([job.engine], queue_iso=getattr(make.QUEUE.current(), "iso", None))
        rec = make.graph_recipe(job.ability, job.engine, job.recipe_pin)
        inputs = inputs_hash(job)
        out = {"words": job.words, "engine": job.engine, "pick": job.pick,
               "notice": None, "aspect": None, "params": None}
        if rec is None:
            ticket = _issue(inputs=inputs, memo=None, research=None, words=job.words,
                            translation=None, sent=job.words)
            return {**out, "sent": job.words, "translated": False, "memo": MEMO_NONE,
                    "recipe": None, "mode": None, "why": NO_RECIPE, "preview": ticket}
        # module_runner.write_prompt, step by step so the view is read once:
        # the run's Recipe view (mode, levers), its prompt step (kept on the
        # job as the run keeps it), the check the run makes on those words
        _mod, view, _levers = module_runner._prepared(job)
        step = module_runner.written_prompt(view, job)
        module_runner.check_prompt(job, step)
        researched = step.get("research")
        memo_key = _memo_of(job, view, step)
        # every check passed: only now is the ticket kept (the scope's store)
        ticket = _issue(inputs=inputs, memo=memo_key,
                        research=(list(researched.get("used") or [])
                                  if isinstance(researched, dict) else None),
                        words=step.get("words", job.words),
                        translation=(step.get("translation") or step.get("sent")
                                     if step.get("translated") else None),
                        sent=step.get("sent"))
    if step.get("by") == "driver":
        from okuro.inference.recipe_translator import DRIVER_WORDS

        memo, why = MEMO_NONE, DRIVER_WORDS
    elif not step.get("translated") or memo_key is None:
        memo, why = MEMO_NONE, None
    else:
        memo = MEMO_REMEMBERED if step.get("reuse") == "reused" else MEMO_SEEDED
        why = None
    return {**out, **{k: step.get(k) for k in ("notice", "aspect", "params")},
            "words": step.get("words", job.words), "sent": step.get("sent"),
            "translated": bool(step.get("translated")), "memo": memo,
            **({"translation": step["translation"]} if step.get("translation") else {}),
            **({"reuse": step["reuse"]} if step.get("reuse") else {}),
            **({"translator": step["translator"]} if step.get("translator") else {}),
            **({"research": step["research"]} if step.get("research") else {}),
            **({"by": step["by"]} if step.get("by") else {}),
            **({"why": why} if why else {}),
            "recipe": {"id": view.get("id"), "version": view.get("version")},
            "mode": view.get("served_mode"), "preview": ticket}


def accepted(ticket_id, job) -> Optional[dict]:
    """The server's ticket ``ticket_id`` when it still holds for ``job`` (the
    job Make's submit check just prepared, in the scope it runs in):
    ``{id, memo, research, translation, sent}`` — its run then reads exactly
    those research rounds and sends the memo row's words when that row holds
    the ticket's very words (module_runner.research_notes / prompt_of). None
    — the make prepares fresh, as without one — for anything else: not an
    id, unknown here (another scope's, or deleted), expired, or a request
    whose inputs differ from its preview's. Never raises."""
    try:
        t = _load(ticket_id)
        if t is None:
            return None
        if t["inputs"] != inputs_hash(job):
            log.info("make %s: its preview ticket no longer matches the request — prepared "
                     "fresh", getattr(job, "id", "?"))
            return None
    except Exception as exc:  # noqa: BLE001 — a ticket never fails a make
        log.warning("preview ticket %r not used: %s", ticket_id, exc)
        return None
    return {"id": t["id"], "memo": t.get("memo"), "research": t.get("research"),
            "translation": t.get("translation"), "sent": t.get("sent")}


__all__ = ["INPUTS_VERSION", "MEMO_NONE", "MEMO_REMEMBERED", "MEMO_SEEDED", "NO_RECIPE",
           "TICKET_TTL_S", "accepted", "inputs_hash", "inputs_of", "preview"]
