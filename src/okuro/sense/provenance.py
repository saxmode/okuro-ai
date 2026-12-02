# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Provenance — the ONE vocabulary every okuro store uses to say whose
#   word a stored claim carries (owner_decision / agent_proposal / evidence /
#   unverified), the write-time check, and the one label every reader prints.
# index: constants | def refusal | def infer | def label
# AGENT_HEADER_END -->
"""Whose word a stored claim carries — one vocabulary, one check, one label.

Owner decision 2026-11-27 (option B: "one shared labelling rule; your authority
only ever comes from something you did"). Measured that day: three agent
reports from one conversation filled the top five of "what has the owner
approved?", and two local models read them as the owner's approval. Nothing on
the rows said who decided. The same gap was then found in memories (no row
records owner confirmation; confidence above the agent cap is reached by
agent reinforcement alone) and in the project charter.

The class is "a claim's provenance is lost between write and read". It closes
only if every store records the same four values and every reader prints the
same label — a per-store vocabulary is the drift this module exists to stop.

  owner_decision  records a decision the owner made. Needs ``owner_quote``:
                  his own words, verbatim, with where/when he said them.
  agent_proposal  an agent's recommendation, plan or analysis.
  evidence        measured or captured facts, no recommendation in them.
  unverified      written before the store recorded provenance. Never
                  writable — it is the truth about every older row.

Nothing here infers ``owner_decision``. Owner authority enters a store only
with the owner's words; the charter (the doctrine channel) is meant to change
only through his own tap.
"""

from __future__ import annotations

from okuro.resolve import coerce

WRITABLE = ("owner_decision", "agent_proposal", "evidence")
ALL = (*WRITABLE, "unverified")

HELP = (
    "authority says whether the owner ENDORSED this — not who thought of it: "
    "owner_decision = the owner endorsed it: his own decision, rule or idea, or a "
    "proposal he said yes to (pass owner_quote: his words, verbatim, with where/when "
    "he said them); "
    "agent_proposal = a recommendation, plan, analysis or idea nobody endorsed yet — "
    "including the owner's own passing thought he did not commit to; "
    "evidence = measured or captured facts with no recommendation in them. "
    "When unsure, it is agent_proposal."
)

QUOTE_HELP = (
    "Required with authority=owner_decision, refused otherwise: the owner's own "
    "words, verbatim, with where/when he said them (e.g. '\"go as recommended\" — "
    "chat 2026-11-27, reply to options A/B/C')."
)

#: The MCP schema fragment every writing tool declares, so the enum and the
#: help text cannot drift between tools.
SCHEMA_PROPERTIES = {
    "authority": {"type": "string", "enum": list(WRITABLE), "description": HELP},
    "owner_quote": {"type": "string", "description": QUOTE_HELP},
}


def normalize(authority: str | None, owner_quote: str | None) -> tuple[str | None, str | None]:
    """Trimmed, lower-cased authority and trimmed quote; blanks become None."""
    return ((authority or "").strip().lower() or None,
            (owner_quote or "").strip() or None)


def refusal(authority: str | None, owner_quote: str | None) -> str | None:
    """The reason a (normalized) pair cannot be stored, or None when it can.

    ``authority=None`` passes: the caller's store infers it (:func:`infer`).
    """
    if authority is not None and authority not in WRITABLE:
        return (f"REJECTED: authority={authority!r} is not one of {list(WRITABLE)}. "
                f"{HELP}")
    if authority == "owner_decision" and not owner_quote:
        return ("REJECTED: authority='owner_decision' needs owner_quote — the owner's "
                "own words, verbatim, with where/when he said them. Without them the "
                "claim is yours: write it as authority='agent_proposal'.")
    if owner_quote and authority != "owner_decision":
        return (f"REJECTED: owner_quote was passed with authority={authority!r}. A quote "
                "is the proof of an owner_decision; on any other row it reads as one.")
    return None


def required_refusal(arguments: dict, *, what: str = "this write") -> str | None:
    """The MCP-boundary requirement: an agent must SAY whose word it writes."""
    if (arguments.get("authority") or "").strip():
        return None
    return (f"REJECTED: authority is required for {what} — one of {list(WRITABLE)}. "
            f"{HELP}")


#: SQL predicate for automatic jobs (decay, prune, auto-dismiss, sweeps): a row
#: the owner endorsed is never retired by a schedule — only by his own words.
NOT_OWNER_ENDORSED = "COALESCE(authority, 'unverified') != 'owner_decision'"


def retire_refusal(old_authority: str | None, new_authority: str | None = None,
                   *, what: str = "that row") -> str | None:
    """Why a write may not retire (supersede, dismiss) ``old``, or None.

    Owner decision 2026-11-28 (follow the intent of option B): his authority
    only ever comes from something he did — so only his words may replace it.
    A replacement that itself carries owner_decision (with his quote) passes;
    anything else is refused with the way forward.
    """
    if old_authority != "owner_decision" or new_authority == "owner_decision":
        return None
    return (f"REJECTED: {what} records something the owner endorsed. Only his words can "
            "replace or retire it: write the replacement with authority='owner_decision' "
            "and owner_quote=<his words>, or ask him. Your own claim can be written as a "
            "new row, without supersedes.")


def infer(*, decision_shaped: bool) -> str:
    """The honest value for a writer that did not say. Never owner_decision."""
    return "agent_proposal" if decision_shaped else "evidence"


def initial_quote_status(owner_quote: str | None) -> str | None:
    """A newly recorded quote starts unchecked (okuro.sense.quote_check, migration 291)."""
    return "unchecked" if owner_quote else None


#: A one-line pointer shows this much of his quote; the full words are one
#: read_memory away. Without it the label alone could fill a pointer's line.
POINTER_QUOTE_MAX = 60


def pointer_line(head: str, body: str, tail: str, width: int) -> str:
    """``head + body + tail`` as one line of at most ``width`` characters.

    Only the body is cut — never the →handle or the provenance label, which
    live in ``tail``. Budgeting the body BEFORE the label was appended is the
    defect this closes: the label then sat outside every line cap.
    """
    body = " ".join((body or "").split())
    room = width - len(head) - len(tail)
    if len(body) > room:
        cut = body[: max(room - 1, 0)]
        if " " in cut:
            cut = cut.rsplit(" ", 1)[0]
        body = cut.rstrip() + "…"
    return head + body + tail


def label(authority: str | None, owner_quote: str | None = None,
          quote_status: str | None = None, *, quote_max: int = 120) -> str:
    """The one label every reader prints — same words in every store.

    A missing authority renders as ``unverified``, never as nothing: a reader
    that silently drops the label is the defect this module closes.

    ``owner_decision`` reads "owner endorsed" (owner, 2026-11-28, option A+):
    the value means he endorsed it — his own call or a proposal he accepted —
    and "endorsed" says that for a decision and an idea alike. "Owner", not
    "you": agents read this label, and to an agent "you" is the agent.

    ``quote_status`` (option A, migration 291) says whether his words were
    found in his own messages: only ``found`` reads as a plain endorsement;
    ``not_found`` warns that the claim has no proof; anything else is
    "unchecked" — an honest "not yet known", never silently trusted.
    """
    # missing (None / "") renders as "unverified" quietly — legacy rows carry none; an UNKNOWN value is
    # a writer outside the vocabulary, and okuro.resolve says so once (tests/test_silent_coercion.py)
    a = coerce(authority, ALL, "unverified", what="provenance.authority")
    if a == "owner_decision":
        q = " ".join((owner_quote or "").split())
        if len(q) > quote_max:
            q = q[: quote_max - 1].rstrip() + "…"
        if quote_status == "found":
            head = "owner endorsed"
        elif quote_status == "not_found":
            head = "claimed owner endorsement — his words were NOT found in the chat"
        else:
            head = "owner endorsed (quote unchecked)"
        return f"{head}: {q}" if q else head
    return a.replace("_", " ")
