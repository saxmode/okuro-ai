# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: "Make a list with AI" (okuro-produce, plan 98062cf7 P2). ONE
#          generic instruction — N short items for the person's words, one per
#          line, keywords not sentences, in the language of the words — sent
#          through okuro's bridge (okuro.bridge.invoke) under its own
#          capability name. The answer is
#          parsed without rewriting: numbering and bullets stripped, blanks and
#          repeats dropped, NEVER padded. The list is kept with what was asked,
#          how many, how many came back, the route that wrote it, and stays
#          unchecked (checked_at NULL) until the person says "Looks right"
#          (library.check). No topic, Module, model or list word here.
#          RECREATE (owner 2026-11-04): the same ask, the same door and the
#          same parse for an AI list that exists — its new items replace the
#          old ones (library.recreated keeps the old ones as one step back).
#          INSIDE AN ISOLATION (owner 2026-11-04 "B", the floor as
#          list runs and research apply it, never a new rule): the request
#          passes the isolation's word check before any call (checkpoint 1);
#          the call NAMES the isolation's writer (local, loopback — the bridge
#          neither routes nor falls back, and refuses anything else) and
#          carries the isolation's instruction line; the writer's refused word
#          calls iso.on_refused() (checkpoint 2); every item and the list as a
#          whole pass the word check again (checkpoint 3). Any refusal keeps
#          nothing (AiListRefused, a ListRefused). Outside an isolation the
#          ask follows Make's selected local helper when enabled, otherwise
#          the bridge's normal route. Isolated lists use the selected helper
#          or their declared local default through the same resolver.
# index:
#   CAPABILITY · INSTRUCTION · ASKED_MAX · TIMEOUT_S
#   class AiListFailed · class AiListRefused
#   def instruction   the one instruction, for N and the person's words
#   def parse         the language model's answer → items (never padded)
#   def _checked · _answer   the words and count checked; the one ask (bridge + parse,
#                            inside an isolation with its three checkpoints)
#   def make_list     ask, parse, keep → {id, items, asked, got, provider, model, checked_at}
#   def recreate      ask again for an AI list → the list, its items replaced
# AGENT_HEADER_END -->
"""Make a list with AI: what was asked and what came back, never padded."""

from __future__ import annotations

import re
from typing import Iterable

from okuro.media.prompt_sets import library

#: The capability NAME picks the route and the model tier
#: (bridge/providers.tier_for): no prefix -> "standard"; a name with no
#: routing entry falls to routing.default (providers.resolve_provider), so it
#: needs no config and can be re-routed by config alone. Deliberate tier
#: (convention c31de4df): the person asked for this list and reads every item
#: before a run may use it — a person-facing call, once per list, not
#: background plumbing; "fast-" is the place to go if it proves good enough.
CAPABILITY = "list-writing"
#: The ONE instruction. It knows no topic and no language: the person's words
#: are the only subject, and their language is the items' language (no
#: language is named, nothing is detected). Sent as the prompt itself, not as
#: a system prompt, because some routes drop a system prompt (the bridge
#: reports it; memory c98cc17a).
INSTRUCTION = ("Make a list of {asked} short items for: {words}\n"
               "One item per line. Keywords, not sentences. "
               "Give the items in the language of the words. No numbering, nothing else.")
#: A technical guard on one call, not a product rule: more items than this
#: in one answer is a different job (several lists, or a longer one by hand).
ASKED_MAX = 100
#: A cloud CLI spawns a process; a cold local model may load first.
TIMEOUT_S = 180

#: A leading bullet (- * • · – — +) or number ("1." "2)" "(3)" "4:" "5]"),
#: followed by a space or the end of the line. "3.5 mm" keeps its number.
_MARK = re.compile(r"^(?:[-*•·–—+]+|\(?\d{1,3}[.):\]])(?:\s+|$)")


class AiListFailed(RuntimeError):
    """The language model gave no usable list; nothing was kept."""


class AiListRefused(library.ListRefused):
    """Inside an isolation: its word check refused the request or an item, or
    its writer refused — nothing was kept."""


#: what a refusal adds to the isolation's own sentence
_KEPT_NOTHING = "; nothing was kept"
_THINKING = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def instruction(asked: int, words: str) -> str:
    """The instruction for ``asked`` items about the person's ``words``."""
    return INSTRUCTION.format(asked=int(asked), words=str(words).strip())


def parse(text: str) -> list[str]:
    """Items of the answer, one per line, in its order: a leading bullet or
    number stripped, blank lines and repeated items dropped. Nothing else is
    changed, nothing is added — fewer lines than asked stay fewer."""
    lines = [_MARK.sub("", line.strip(), count=1).strip()
             for line in str(text or "").splitlines()]
    return library.clean_items(lines)


def _bridge_invoke(**kwargs) -> dict:
    """okuro's one bridge door (tests replace this with a fake bridge)."""
    from okuro.bridge import invoke

    return invoke(**kwargs)


def _checked(words: str, asked: int) -> str:
    """The person's words and the count, checked BEFORE any call: the words
    stripped. Raises :class:`library.ListRefused`."""
    request = str(words or "").strip()
    if not request:
        raise library.ListRefused("say what the list is for")
    if isinstance(asked, bool) or not isinstance(asked, int) or not 1 <= asked <= ASKED_MAX:
        raise library.ListRefused(f"ask for 1 to {ASKED_MAX} items")
    return request


def _answer(request: str, asked: int) -> tuple[list[str], dict]:
    """The one ask every AI list goes through — the bridge, then the parse.
    Returns ``(items, answer)``; raises :class:`AiListFailed` (nothing kept),
    inside an isolation also :class:`AiListRefused` (:func:`_isolated`)."""
    from okuro.extensions.isolation import current
    from okuro.inference.prompt_assistant import for_make, route

    iso = current()
    if iso is not None:
        return _isolated(iso, request, asked)
    with for_make():
        named = route()
        r = _call(prompt=instruction(asked, request), capability=CAPABILITY,
                  timeout=TIMEOUT_S, tool=True,
                  **(dict(zip(("provider", "model"), named)) if named else {}))
    items = parse(r.get("output") or "")
    if not items:
        raise AiListFailed("the language model answered with no item; nothing was kept")
    return items, r


def _call(**kwargs) -> dict:
    """The bridge door, every failure said and nothing kept."""
    try:
        r = _bridge_invoke(**kwargs)
    except Exception as exc:  # noqa: BLE001 — every failure is said, nothing kept
        raise AiListFailed(f"the language model could not make the list "
                           f"({type(exc).__name__}: {exc}); nothing was kept") from exc
    if not r.get("success"):
        raise AiListFailed(f"the language model could not make the list "
                           f"({r.get('error') or 'no answer'}); nothing was kept")
    return r


def _refused(exc: Exception) -> AiListRefused:
    return AiListRefused(f"{str(exc) or type(exc).__name__}{_KEPT_NOTHING}")


def _isolated(iso, request: str, asked: int) -> tuple[list[str], dict]:
    """The ask inside an isolation: (1) the request through its word check
    before any call; the call names its writer and carries its instruction
    line; (2) its refused word -> ``iso.on_refused()``; (3) each item and the
    whole list through the word check again. A refusal anywhere keeps
    nothing (:class:`AiListRefused`)."""
    from okuro.extensions.isolation import check_texts, checked_words
    from okuro.inference.prompt_assistant import isolation_writer

    prompt = instruction(asked, request)
    if iso.instruction:
        prompt = f"{prompt}\n{iso.instruction}"
    provider, model = isolation_writer(iso)
    try:
        with checked_words(iso, [request]):                      # checkpoint 1
            r = _call(prompt=prompt, capability=CAPABILITY, provider=provider, model=model,
                      timeout=TIMEOUT_S, tool=True)
    except AiListFailed:
        raise
    except Exception as exc:  # noqa: BLE001 — the word check refused: nothing asked
        raise _refused(exc) from exc
    said = _THINKING.sub("", str(r.get("output") or ""))
    if iso.refused_word and said.strip().strip(" .!\"'").upper() == iso.refused_word.upper():
        try:                                                     # checkpoint 2
            if iso.on_refused is not None:
                from okuro.extensions.isolation import checking

                with checking(writer_provider=r.get("provider") or provider,
                              writer_model=r.get("model") or model):
                    iso.on_refused()
        except Exception as exc:  # noqa: BLE001 — the writer refused
            raise _refused(exc) from exc
        raise AiListRefused(f"the isolated writer refused these words{_KEPT_NOTHING}")
    items = parse(said)
    if not items:
        raise AiListFailed("the language model answered with no item; nothing was kept")
    try:                                                         # checkpoint 3
        check_texts(iso, [*items, "\n".join(items)])
    except Exception as exc:  # noqa: BLE001 — an item the word check refuses
        raise _refused(exc) from exc
    return items, r


def _record(request: str, asked: int, items: list[str], r: dict) -> dict:
    return {"request": request, "asked": asked, "got": len(items),
            "provider": r.get("provider"), "model": r.get("model")}


def make_list(words: str, asked: int, *, name: str = "", tags: Iterable[str] = (),
              db=None) -> dict:
    """Ask the language model for ``asked`` items about ``words`` and keep the
    answer as an unchecked AI list. Returns
    ``{"id", "items", "asked", "got", "provider", "model", "checked_at": None}``.

    Raises :class:`library.ListRefused` (nothing asked, bad count, unknown
    project tag — checked BEFORE any call) or :class:`AiListFailed` (no
    answer, or an answer with no item — nothing kept)."""
    d = library._db(db)
    request = _checked(words, asked)
    kept_tags = library.check_tags(tags, db=d)
    items, r = _answer(request, asked)
    row = library.create(name if str(name or "").strip() else request, items, tags=kept_tags,
                         origin="ai", db=d, ai=_record(request, asked, items, r))
    return {"id": row["id"], "items": row["items"], "asked": row["asked"], "got": row["got"],
            "provider": row["provider"], "model": row["model"],
            "checked_at": row["checked_at"]}


def recreate(list_id: str, words: str, asked: int, *, db=None) -> dict:
    """"Recreate" an AI list: ask again — with ``words`` and ``asked`` (the
    list's stored request and count, which the person may change first) —
    through the same ask as :func:`make_list`. The new items REPLACE the
    list's items and its AI record; the list starts unchecked again; the
    list as it was is kept as one step (library.undo_recreate). Returns the
    list as stored.

    Raises :class:`library.NotFound`, :class:`library.ListRefused` (not an AI
    list, nothing asked, bad count — all before any call) or
    :class:`AiListFailed` (the list stays as it was)."""
    d = library._db(db)
    library.require_ai(list_id, db=d)                     # all checked before any call
    request = _checked(words, asked)
    items, r = _answer(request, asked)
    return library.recreated(list_id, items, ai=_record(request, asked, items, r), db=d)
