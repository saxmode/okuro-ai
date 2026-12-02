# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: PEOPLE-NG communication needs — modality access/preference + time
#   budget per person, and the deterministic modality rule channel_resolve uses.
#   Since O2 (2026-10-29) a VIEW over Cognitive Profile v2: the facts live in
#   person_profile_values (practical `formats` + `length`); the PEOPLE-NG
#   tables person_modality / person_comm_needs are LEGACY (no writer).
# index:
#   constants
#   def comm_needs_get | def comm_needs_set
#   ACCESS_CONTAINERS | SHORT_LENGTHS | def container_options |
#   def modality_resolve (lens, access, length)
# AGENT_HEADER_END -->
"""Communication needs: which containers a person can use, prefers, or must
have, and how much time an async item may take (plan v2 §2, R2 §3.4–3.5).

ONE FACT, ONE HOME (lead ruling O2, 2026-10-29). Containers and the time
budget used to live twice: here, in person_modality / person_comm_needs, and
in the profile v2 practical choices. Cognitive Profile v2 is now the single
home. This module keeps its API contract and is a VIEW over it:

  v2 formats.preferred (ranked)  <->  modality usage 'preferred', rank = order
  v2 formats.never               <->  usage 'prohibited'
  v2 formats.required            <->  usage 'required' (only these)
  v2 length lt1|1to3|3to10|gt10  <->  time_budget_minutes 1|3|10|30
                                      (a minute value is bucketed on write)
  v2 source stated               <->  basis 'self_stated'
  v2 source your_view/observed   <->  basis 'owner_observed'
  basis 'proposal'                ->  refused: a proposal is not a fact

``canonical_form`` is no longer a separate fact: a non-default form is
stored as the LAST preferred container, which the rule below resolves
identically (best-ranked preferred survivor first, else the default). The
legacy tables are still erased and merged with the person (peer.persons),
and migrate-profile-v1 moves their rows into v2; nothing writes them.

ROUTING DATA, NEVER PROMPT TEXT. Modality picks the container and the
channel; it never reaches ``cognitive_profile_for_llm`` (C0 finding 9) and
it never claims anything about comprehension — "visual learner" is the
construct this replaces (learning_style, withdrawn from the projection).

ABSENCE IS NOT NEUTRALITY. A person with no modality data has tolerance
``None`` ("unknown"), not "accepts everything", and the rule falls back to
the canonical form saying so in its reasons.
"""

from __future__ import annotations

from typing import Any

# Containers, in the fallback order the rule walks when nothing else decides.
MODALITIES = ("page", "long_doc", "deck", "audio", "video", "chat", "call")
MODALITY_USAGES = ("required", "prohibited", "preferred")
MODALITY_BASES = ("self_stated", "owner_observed", "proposal")
DEFAULT_CANONICAL_FORM = "page"

# formats list <-> modality usage; v2 source <-> modality basis.
_USAGE_BY_LIST = {"preferred": "preferred", "never": "prohibited", "required": "required"}
_LIST_BY_USAGE = {u: k for k, u in _USAGE_BY_LIST.items()}
_BASIS_BY_SOURCE = {"stated": "self_stated"}          # everything else: owner_observed
SOURCE_BY_BASIS = {"self_stated": "stated", "owner_observed": "your_view"}


def formats_to_rows(formats: dict[str, Any] | None, source: str | None,
                    writer: str | None) -> list[dict]:
    """The v2 ``formats`` value as comm-needs modality rows, in the order the
    legacy table returned them (usage, ranked first, rank, modality)."""
    if not isinstance(formats, dict):
        return []
    basis = _BASIS_BY_SOURCE.get(source or "", "owner_observed")
    rows = []
    for key, usage in _USAGE_BY_LIST.items():
        for i, mod in enumerate(formats.get(key) or [], 1):
            rows.append({"modality": mod, "usage": usage,
                         "rank": i if usage == "preferred" else None,
                         "basis": basis, "source": writer})
    return sorted(rows, key=lambda r: (r["usage"], r["rank"] is None, r["rank"] or 0,
                                       r["modality"]))


def _practical(db, person_id: str, lens: str = "all", *,
               include_held: bool = False) -> dict[str, dict]:
    """v2 practical rows for (person, lens): 'all', or the hat over 'all' —
    through select.merged_rows, so a hat's explicit "none" (store.NONE)
    removes the key for that hat instead of reading as a value. Container
    routing is a render path: held-out rows are dropped unless the reader is
    the owner's view (``include_held``, comm_needs_get only)."""
    from okuro.peer.profile_v2.select import merged_rows

    return merged_rows(person_id, lens or "all", db=db, include_held=include_held)


def _rows(db, person_id: str, lens: str = "all", *, include_held: bool = False) -> list[dict]:
    row = _practical(db, person_id, lens, include_held=include_held).get("formats")
    return formats_to_rows(row["value"], row["source"], row["writer"]) if row else []


def _tolerance(rows: list[dict]) -> int | None:
    """How many containers this person can take: the access filter's survivors.

    R2 §3.4 ``format_tolerance``: the containers not prohibited — and when
    some are required, only those. ``None`` without a single row.
    """
    if not rows:
        return None
    return len(_survivors(rows))


def _survivors(rows: list[dict]) -> list[str]:
    prohibited = {r["modality"] for r in rows if r["usage"] == "prohibited"}
    required = {r["modality"] for r in rows if r["usage"] == "required"}
    out = [m for m in MODALITIES if m not in prohibited]
    return [m for m in out if m in required] if required else out


def comm_needs_get(person_id: str) -> dict[str, Any]:
    """The API's CommNeeds for one person, read from profile v2."""
    from okuro.db import get_db
    from okuro.peer.profile_v2 import registry as R
    from okuro.peer.profile_v2.store import ALL_LENS, lens_rows

    db = get_db()
    # The owner's view of what is stored, held-out rows included.
    rows = _rows(db, person_id, include_held=True)
    length = (lens_rows(person_id, ALL_LENS, db=db).get("length") or {}).get("value")
    return {
        "modalities": [{"modality": r["modality"], "usage": r["usage"], "rank": r["rank"],
                        "basis": r["basis"], "source": r["source"]} for r in rows],
        "time_budget_minutes": R.LENGTH_MINUTES.get(length) if isinstance(length, str) else None,
        "canonical_form": None,
        "tolerance": _tolerance(rows),
    }


def rows_to_formats(modalities: list[dict[str, Any]] | None,
                    canonical_form: str | None = None) -> tuple[dict | None, str | None]:
    """Validated comm-needs rows → (v2 ``formats`` value or None, v2 source).

    ValueError on an unknown modality/usage/basis, a duplicate, a bad rank,
    or basis 'proposal'. Mixed bases store the weaker claim (your_view): one
    v2 value carries one source.
    """
    lists: dict[str, list[tuple]] = {"preferred": [], "never": [], "required": []}
    seen: set[str] = set()
    bases: set[str] = set()
    for i, m in enumerate(modalities or []):
        mod, usage = m.get("modality"), m.get("usage")
        if mod not in MODALITIES:
            raise ValueError(f"Unknown modality `{mod}`. Allowed: {', '.join(MODALITIES)}.")
        if usage not in MODALITY_USAGES:
            raise ValueError(f"usage must be one of {', '.join(MODALITY_USAGES)}.")
        if mod in seen:
            raise ValueError(f"Modality `{mod}` listed twice.")
        seen.add(mod)
        basis = m.get("basis") or "owner_observed"
        if basis not in MODALITY_BASES:
            raise ValueError(f"basis must be one of {', '.join(MODALITY_BASES)}.")
        if basis == "proposal":
            raise ValueError(f"Modality `{mod}`: basis 'proposal' is not stored — a proposal "
                             "is not a fact. Confirm it as self_stated or owner_observed.")
        bases.add(basis)
        rank = m.get("rank")
        if rank is not None and (isinstance(rank, bool) or not isinstance(rank, int) or rank < 1):
            raise ValueError("rank must be a positive integer or null.")
        lists[_LIST_BY_USAGE[usage]].append((rank is None, rank or 0, i, mod))
    if canonical_form is not None and canonical_form not in MODALITIES:
        raise ValueError(f"canonical_form must be one of {', '.join(MODALITIES)}.")
    out = {k: [t[-1] for t in sorted(v)] for k, v in lists.items()}
    # A non-default canonical form is the last preference: the rule resolves
    # it exactly as before. The default ('page') is the rule's own fallback,
    # so storing it would manufacture a preference out of a form default.
    if canonical_form and canonical_form != DEFAULT_CANONICAL_FORM and canonical_form not in seen:
        out["preferred"].append(canonical_form)
        bases.add("owner_observed")
    if not any(out.values()):
        return None, None
    source = "stated" if bases == {"self_stated"} else "your_view"
    return out, source


def comm_needs_set(person_id: str, modalities: list[dict[str, Any]] | None = None,
                   time_budget_minutes: int | None = None,
                   canonical_form: str | None = None, *,
                   writer: str, override: bool = False) -> dict[str, Any]:
    """Replace a person's communication needs whole (PUT semantics), in the
    profile v2 store, in ONE transaction. An inactive person takes no write
    (ValueError).

    The provenance rule applies (store.write_values): replacing or clearing a
    stronger value — e.g. a length the person stated, with this form's
    owner's-view time budget — raises ProvenanceConflict (409) unless
    ``override``. ``writer`` is required — the HTTP route passes its owner
    session's writer, an agent caller persons.agent_writer(...): a default
    would store a writer nobody can name (review n-7).
    """
    from okuro.db import get_db
    from okuro.peer.profile_v2 import registry as R
    from okuro.peer.profile_v2.store import (
        ALL_LENS, DEFAULT_CONFIDENCE, Write, encode_value, write_values)
    from okuro.peer.relations import require_active_person

    db = get_db()
    if not db.fetchone("SELECT id FROM persons WHERE id = ?", (person_id,)):
        raise LookupError(f"Person not found: {person_id}")
    require_active_person(db, person_id)
    formats, source = rows_to_formats(modalities, canonical_form)
    if time_budget_minutes is not None and (
            isinstance(time_budget_minutes, bool) or not isinstance(time_budget_minutes, int)
            or time_budget_minutes < 1):
        raise ValueError("time_budget_minutes must be a positive integer or null.")
    length = R.length_for_minutes(time_budget_minutes) if time_budget_minutes else None
    if not isinstance(writer, str) or not writer.strip():
        raise ValueError("comm_needs_set needs the caller's writer (review n-7).")

    # Two keys, two sources: the modality rows carry a basis, the time budget
    # does not (the owner's form), so it is the owner's view.
    source = source or "your_view"
    writes = [
        Write("formats", None if formats is None else encode_value(
            "formats", formats, source, ALL_LENS), source, DEFAULT_CONFIDENCE[source], writer),
        Write("length", length, "your_view", DEFAULT_CONFIDENCE["your_view"], writer),
    ]
    write_values(person_id, ALL_LENS, writes, override=override)
    return comm_needs_get(person_id)


# Access needs that decide a container (v2 ``access_needs``, consented only —
# like every access need). Any other need shapes the text, not the container
# (peer.profile_v2.registry.ACCESS_LINES).
ACCESS_CONTAINERS: dict[str, tuple[str, str]] = {
    "no_calls": ("call", "prohibited"),
    "audio_version": ("audio", "required"),
}
# Reading-time budgets a long reviewable document does not fit: it is never
# chosen BY DEFAULT for them. A stated preference for it still wins.
SHORT_LENGTHS = ("lt1", "1to3")


def _container_rows(db, person_id: str, lens: str, practical: dict) -> list[dict]:
    """The formats rows plus the consented access needs that decide a container."""
    rows = _rows(db, person_id, lens)
    access = (practical.get("access_needs") or {}).get("value")
    needs = ([n for n in access.get("needs") or [] if n in ACCESS_CONTAINERS]
             if isinstance(access, dict) and access.get("consent") is True else [])
    return rows + [{"modality": ACCESS_CONTAINERS[n][0], "usage": ACCESS_CONTAINERS[n][1],
                    "rank": None, "need": n} for n in needs]


def container_options(person_id: str, lens: str = "all") -> dict[str, Any]:
    """What one person can take, for merging several (COMPOSE General):
    ``{stated, survivors, preferred}`` — the containers left after never,
    required and the container-deciding access needs, and their ranked
    preferences. ``stated`` False means nothing container-deciding is known
    (every container survives; absence is not a preference)."""
    from okuro.db import get_db

    db = get_db()
    rows = _container_rows(db, person_id, lens, _practical(db, person_id, lens))
    if not rows:
        return {"stated": False, "survivors": list(MODALITIES), "preferred": []}
    ranked = sorted((r for r in rows if r["usage"] == "preferred"),
                    key=lambda r: (r["rank"] is None, r["rank"] or 0, MODALITIES.index(r["modality"])))
    return {"stated": True, "survivors": _survivors(rows),
            "preferred": [r["modality"] for r in ranked]}


def modality_resolve(person_id: str, lens: str = "all") -> dict[str, Any]:
    """The container for this person — R2 §3.5, the deterministic part.

    Reads profile v2 — the single home (O2): ``formats`` (via ``_rows``),
    the consented ``access_needs`` that decide a container, and ``length``,
    for ``lens`` (the hat a channel addresses over 'all', or 'all').

    1. Access: drop ``prohibited`` (formats.never, no_calls); if anything is
       ``required`` (formats.required, audio_version), keep only that — and
       still list the canonical page as an alternative ("canonical text
       kept", R2), unless the person said never to it.
    2. Preference: the best-ranked ``preferred`` survivor wins.
    3. Otherwise the default canonical form (``page``) if it survives, else
       the first survivor in MODALITIES order — never ``long_doc`` by default
       for a reading budget under 3 minutes (length lt1 / 1to3).

    Returns the API's ``modality`` block: {container, reasons, alternatives,
    tolerance}. ``container`` is None when every container is filtered out;
    ``tolerance`` is None ("unknown", not "accepts everything") when nothing
    container-deciding is stated. Content type, process and situation (R2
    steps 1, 2, 4) are per message and not known here.
    """
    from okuro.db import get_db

    db = get_db()
    practical = _practical(db, person_id, lens)
    rows = _container_rows(db, person_id, lens, practical)
    length = (practical.get("length") or {}).get("value")
    # A person's own canonical form is now their last preference (see the
    # module docstring), so the fallback here is always the default.
    canonical = DEFAULT_CANONICAL_FORM
    if not rows:
        return {"container": canonical,
                "reasons": [f"no modality data: canonical form {canonical} (unknown, not neutral)"],
                "alternatives": [], "tolerance": None}

    reasons: list[str] = []
    for r in rows:
        if r["usage"] in ("prohibited", "required"):
            reasons.append(f"access: {r['modality']} {r['usage']}"
                           + (f" ({r['need'].replace('_', ' ')})" if r.get("need") else ""))
    survivors = _survivors(rows)
    if not survivors:
        # No container at all, not the canonical one: it is prohibited too,
        # and naming it would put a form the person cannot use into the
        # prompt (V1 m8). channel_resolve warns no_allowed_container.
        return {"container": None,
                "reasons": reasons + ["every container is prohibited or filtered out"],
                "alternatives": [], "tolerance": 0}

    rank = {r["modality"]: (r["rank"] is None, r["rank"] or 0)
            for r in rows if r["usage"] == "preferred"}
    preferred = sorted((m for m in survivors if m in rank), key=lambda m: (*rank[m], MODALITIES.index(m)))
    if preferred:
        container = preferred[0]
        r = rank[container]
        reasons.append(f"preference: {container}" + ("" if r[0] else f" (rank {r[1]})"))
    else:
        short = length in SHORT_LENGTHS
        pool = [m for m in survivors if not (short and m == "long_doc")] or survivors
        if canonical in pool:
            container = canonical
            reasons.append(f"default: canonical form {canonical}")
        else:
            container = pool[0]
            reasons.append(f"canonical form {canonical} filtered out: first allowed container {container}")
            if pool != survivors and survivors[0] == "long_doc":
                reasons.append(f"length {length}: long doc skipped as the default")
    rest = [m for m in preferred if m != container] + \
        [m for m in survivors if m not in preferred and m != container]
    # R2: one canonical text always exists; every other container is a render
    # of it. A REQUIRED container (formats.required, audio_version) makes that
    # container primary but never drops the canonical page — only a stated
    # "never" does.
    prohibited = {r["modality"] for r in rows if r["usage"] == "prohibited"}
    if canonical not in survivors and canonical not in prohibited and container != canonical:
        rest.append(canonical)
        reasons.append(f"canonical text kept: {canonical}")
    return {"container": container, "reasons": reasons, "alternatives": rest,
            "tolerance": len(survivors)}
