# SPDX-License-Identifier: Apache-2.0
# purpose: The subject of a decision gate — the artifact a decision is made
# AGAINST — and the hash that says whether that basis is still the one the
# user read. One place computes it, one place re-computes it, so "approve the
# diff" and "refuse a decision whose basis moved" are the same arithmetic.
#
# index: imports | SubjectError + subclasses | def content_sha256 |
#   def _fetch_parts | def gate_subject_for | def resolve_subject_from_phase |
#   def own_report_of | def bind_late_subject | dataclass SubjectCheck |
#   def verify_gate_subject | def subject_title | def subject_info
#
# Why this exists: a DecisionGate recorded the choice but not the world the
# choice was made against. A user approves a diff artifact, a later agent
# supersedes that artifact, and the ADR still reads as an approval of text
# nobody approved. Hashing the content at gate time turns that silent drift
# into a refusal at resolve time. Kept out of state.py because it is the one
# place the orchestrator reaches into okuro.sense.artifacts, and state.py
# should not grow that dependency for every caller that merely loads a plan.

from __future__ import annotations

import hashlib
from dataclasses import dataclass


def _lead(gate_id: str) -> str:
    return (
        f"Gate {gate_id} cannot be resolved: its"
        if gate_id else "The decision's"
    )


class SubjectError(ValueError):
    """The basis a gate was posed against is not the one on record.

    THE MESSAGE IS BUILT HERE, not at the call site. It is read in a 409
    toast and in a terminal — two places where the caller has no room to
    compose a sentence — so every caller can do the same one thing:
    ``except SubjectError as exc: raise ValueError(str(exc))``.

    A ValueError subclass so the existing ValueError → 409 mapping in the
    resolve endpoint keeps working untouched.
    """

    def __init__(self, message: str, *, artifact_id: str = "", gate_id: str = ""):
        super().__init__(message)
        self.artifact_id = artifact_id
        self.gate_id = gate_id


class SubjectMissing(SubjectError):
    """The artifact a gate names as its subject is not in the store."""

    def __init__(self, artifact_id: str, *, gate_id: str = ""):
        super().__init__(
            f"{_lead(gate_id)} subject artifact {artifact_id} no longer "
            f"exists, so the basis for this decision moved. Pose the gate "
            f"again against a current artifact, or skip it.",
            artifact_id=artifact_id, gate_id=gate_id,
        )


class SubjectSuperseded(SubjectError):
    """The subject artifact has been replaced by a newer one."""

    def __init__(self, artifact_id: str, successor_id: str, *, gate_id: str = ""):
        self.successor_id = successor_id
        super().__init__(
            f"{_lead(gate_id)} subject artifact {artifact_id} was superseded "
            f"by {successor_id}, so the basis for this decision moved. Read "
            f"the newer version and pose the gate again, or skip it.",
            artifact_id=artifact_id, gate_id=gate_id,
        )


class SubjectChanged(SubjectError):
    """The subject artifact's content no longer hashes to what was recorded."""

    def __init__(self, artifact_id: str, recorded: str, current: str,
                 *, gate_id: str = ""):
        self.recorded = recorded
        self.current = current
        super().__init__(
            f"{_lead(gate_id)} subject artifact {artifact_id} changed since "
            f"the gate was posed, so the basis for this decision moved "
            f"(recorded {recorded[:12]}, now {current[:12]}). Read the "
            f"current version and pose the gate again, or skip it.",
            artifact_id=artifact_id, gate_id=gate_id,
        )


class SubjectUnbound(SubjectError):
    """A gate declares ``subject_from_phase`` and that phase produced nothing.

    NOT a variant of :class:`SubjectMissing`. Missing means the basis was
    named and has gone; unbound means it was never produced, so the fix
    is different and the sentence has to say so: the phase has to write a
    deliverable, or the gate has to stop asking for one.

    Raised at POSE time, so the gate is never shown. A gate that asks for
    an approval with no basis is precisely the approval-attached-to-
    nothing this module exists to prevent, and offering it and refusing
    it later would spend a human round-trip to reach the same answer.
    """

    def __init__(self, phase_id: str, *, gate_id: str = "", kinds: tuple = ()):
        self.phase_id = phase_id
        kind_list = " or ".join(kinds) if kinds else "deliverable"
        super().__init__(
            f"{_lead(gate_id)} subject is declared as "
            f"subject_from_phase: {phase_id}, but phase {phase_id} has "
            f"produced no {kind_list} artifact for this task, so there is "
            f"nothing to decide against. Let that phase finish and write "
            f"its deliverable, or remove subject_from_phase from the gate.",
            gate_id=gate_id,
        )


class SubjectUnverifiable(SubjectError):
    """The store could not be read, so the basis could not be checked.

    FAIL CLOSED. A store that will not answer is not evidence that
    nothing moved, and the difference between "unchanged" and "unknown"
    is the whole value of the check. The gate stays pending and the user
    can try again; the alternative — a raw sqlite error — is a 500 at the
    API and a dead engine mid-prompt at the TTY.
    """

    def __init__(self, artifact_id: str, reason: str, *, gate_id: str = ""):
        self.reason = reason
        super().__init__(
            f"{_lead(gate_id)} basis could not be verified: {reason}. The "
            f"gate stays pending — try again once the store is reachable.",
            artifact_id=artifact_id, gate_id=gate_id,
        )


def content_sha256(body: str | None, blob: bytes | None = None) -> str:
    """Hash an artifact's whole content — text body AND binary blob.

    Hashes the two sub-digests rather than the two payloads, so the input
    to the outer hash is always 64 fixed-length bytes and no pair of
    (body, blob) values can be rearranged into another pair's input. A
    plain concatenation could: body "ab" with no blob would hash
    identically to body "a" with blob b"b".

    ``None`` and empty hash identically and deliberately: a gate posed
    against an empty artifact has nothing to drift, and distinguishing
    the two would make a NULL column read as tampering.
    """
    outer = hashlib.sha256()
    outer.update(hashlib.sha256((body or "").encode("utf-8")).digest())
    outer.update(hashlib.sha256(blob or b"").digest())
    return outer.hexdigest()


# Kept as the documented name for "hash this artifact's content".
body_sha256 = content_sha256


def _fetch_parts(artifact_id: str, gate_id: str = "") -> tuple[str | None, bytes | None]:
    """Read the subject's content, or say why it could not be read.

    Every failure to READ becomes :class:`SubjectUnverifiable`, never a
    pass. The bare ``except`` is the point: a locked store, a missing
    table and a corrupt page are all "we do not know", and none of them
    may be allowed to look like "unchanged".
    """
    from okuro.sense.artifacts import artifact_body_parts

    try:
        parts = artifact_body_parts(artifact_id)
    except Exception as exc:  # noqa: BLE001 — see docstring; fails closed
        raise SubjectUnverifiable(
            artifact_id, f"{type(exc).__name__}: {exc}", gate_id=gate_id,
        ) from exc
    if parts is None:
        raise SubjectMissing(artifact_id, gate_id=gate_id)
    return parts


def successor_of(artifact_id: str, gate_id: str = "") -> str:
    """The id of the newest artifact that replaced this one, or ``""``."""
    from okuro.sense.artifacts import artifact_successor

    try:
        return artifact_successor(artifact_id)
    except Exception as exc:  # noqa: BLE001 — fails closed, as above
        raise SubjectUnverifiable(
            artifact_id, f"{type(exc).__name__}: {exc}", gate_id=gate_id,
        ) from exc


def gate_subject_for(artifact_id: str) -> tuple[str, str]:
    """Return ``(artifact_id, sha256)`` for the artifact a gate is posed
    against — the pair to write into ``DecisionGate.subject_artifact_id``
    and ``DecisionGate.subject_sha256``.

    Raises :class:`SubjectMissing` when the artifact does not exist, so a
    gate can never be posed against a basis that is already gone.
    """
    aid = (artifact_id or "").strip()
    if not aid:
        raise SubjectMissing("")
    body, blob = _fetch_parts(aid)
    return aid, content_sha256(body, blob)


#: Artifact kinds that can be a gate's basis, in no preference order — the
#: NEWEST wins, whichever kind it is. A gate asks about the work a phase
#: just did, and the work is a report or a plan; an ``evidence`` row or a
#: ``handover`` is a byproduct of producing one, not the thing a human is
#: being asked to approve.
DELIVERABLE_KINDS: tuple[str, ...] = ("report", "plan")


def resolve_subject_from_phase(
    task,
    phase_id,
    *,
    gate_id: str = "",
    kinds: tuple[str, ...] = DELIVERABLE_KINDS,
) -> str:
    """The id of the newest deliverable artifact ``phase_id`` produced for
    ``task`` — the late-bound answer to a gate's ``subject_from_phase``.

    SCOPED TO THIS TASK AND THIS PHASE'S OWN SUBTASKS. Artifacts carry
    ``task_id`` and ``subtask_id`` but no phase column, so the phase is
    resolved through its subtask ids. Widening to ``task_id`` alone would
    pick up a later phase's report the moment one exists and quietly move
    the basis of a decision the user already sees.

    Superseded rows are excluded: ``verify_gate_subject`` refuses a
    superseded subject at resolve time, so binding to one would pose a
    gate that can never be answered.

    Raises :class:`SubjectUnbound` when the phase produced nothing.
    """
    from okuro.sense.artifacts import artifact_list

    want = str(phase_id)
    subtasks: dict[str, object] = {}
    for phase in getattr(task, "phases", None) or []:
        if str(getattr(phase, "id", "")) != want:
            continue
        for st in getattr(phase, "subtasks", None) or []:
            sid = str(getattr(st, "id", "") or "")
            if sid:
                subtasks[sid] = st
    subtask_ids = set(subtasks)
    if not subtask_ids:
        raise SubjectUnbound(want, gate_id=gate_id, kinds=kinds)

    # ONE newest-first walk over the task's artifacts, filtered in Python.
    # NOT one query per kind: the two result sets would have to be merged
    # on ``created_at``, which defaults to whole seconds, so two artifacts
    # written in the same second would pick their winner by which kind the
    # loop happened to read first. Here the store's own order decides, and
    # the FIRST match is the answer.
    task_id = str(getattr(task, "id", "") or "")
    page, offset = 200, 0
    for _ in range(50):          # bounded: 10k rows is far past any real task
        try:
            rows = artifact_list(
                task_id=task_id, include_superseded=False,
                limit=page, offset=offset, order="created_at_desc",
            )
        except Exception as exc:  # noqa: BLE001 — fails closed, as everywhere here
            raise SubjectUnverifiable(
                "", f"{type(exc).__name__}: {exc}", gate_id=gate_id,
            ) from exc
        for row in rows or []:
            if str((row or {}).get("kind") or "") not in kinds:
                continue
            sid = str((row or {}).get("subtask_id") or "")
            if sid not in subtask_ids:
                continue
            # A JOB STEP writes the engine's wrapper ("Job step 1.1 —
            # research job done", Internal) AND an owner document — the job's
            # own report, or the deterministic result summary. The owner
            # reads and decides on the latter, whichever row is newest.
            from okuro.orchestrator.job_step import user_doc_of

            return user_doc_of(subtasks[sid]) or str(row.get("id") or "")
        if len(rows or []) < page:
            break
        offset += page
    raise SubjectUnbound(want, gate_id=gate_id, kinds=kinds)


def own_report_of(subtask) -> str:
    """The artifact a JOB STEP's job wrote ITSELF, or ``""``.

    Class rule, not a kind list: any job whose result JSON names an
    ``artifact_id`` (research today: the agent's ARTIFACT_ID line, verified
    in the brain) wrote its own report, and that report — not the engine's
    "Job step N — <kind> job done" wrapper around it — is the deliverable a
    gate decides on. Jobs that write none (test_batch renders its results
    INTO the wrapper, pull has no report) keep the wrapper.

    Fail-soft to ``""`` (= keep the wrapper): an unreadable result file, a
    report that no longer exists. A superseded report resolves to its
    newest successor, because a superseded subject could never be answered.
    """
    import json
    from pathlib import Path

    run = getattr(subtask, "job_run", None) or {}
    path = str(run.get("result_path") or "")
    if not path:
        return ""
    try:
        res = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return ""
    aid = str((res or {}).get("artifact_id") or "").strip() if isinstance(res, dict) else ""
    if not aid:
        return ""
    try:
        from okuro.sense.artifacts import artifact_get, artifact_successor

        if artifact_get(aid, include_body=False) is None:
            return ""
        return artifact_successor(aid) or aid
    except Exception:  # noqa: BLE001 — fail-soft: the wrapper stays the basis
        return ""


def bind_late_subject(task, gate) -> str:
    """Pin ``gate``'s late-bound subject IN PLACE. Returns the artifact id.

    A no-op returning ``""`` when the gate declares no
    ``subject_from_phase``, or already carries a literal
    ``subject_artifact_id`` — an explicit id is the author overriding the
    late binding, and an already-pinned gate must not re-bind on a second
    pose or the basis would move under a user who is mid-decision.

    Both fields are written together, by :func:`gate_subject_for`, so the
    pair can never disagree. The caller persists the plan.
    """
    want = str(getattr(gate, "subject_from_phase", "") or "")
    if not want or (getattr(gate, "subject_artifact_id", "") or ""):
        return ""
    aid = resolve_subject_from_phase(
        task, want, gate_id=str(getattr(gate, "id", "") or ""))
    gate.subject_artifact_id, gate.subject_sha256 = gate_subject_for(aid)
    return gate.subject_artifact_id


@dataclass(frozen=True)
class SubjectCheck:
    """The outcome of verifying a gate's basis.

    ``recorded_now`` is True when the gate named a subject but carried no
    hash, and this call pinned one. See :func:`verify_gate_subject`.
    """
    sha256: str
    recorded_now: bool


def verify_gate_subject(
    artifact_id: str,
    recorded_sha256: str,
    *,
    gate_id: str = "",
) -> SubjectCheck:
    """Confirm the subject is still the basis the gate was posed against.

    THE HASH IS NOT THE WHOLE QUESTION. The class of failure this guards
    is "the basis is no longer the version the user read", and it has
    four instances, only one of which a hash can see:

      - the content was edited in place → the hash moves
      - the artifact was deleted        → there is nothing to hash
      - the artifact was SUPERSEDED     → the old row is untouched and its
        hash still matches perfectly, because supersede writes a NEW row
        and only drops the old one's confidence
      - the store would not answer      → unknown, which is not unchanged

    The third is how okuro actually versions a document, so checking the
    hash alone would pass a gate whose diff has since been rewritten —
    exactly the approval this feature exists to refuse. All four raise a
    :class:`SubjectError`.

    AN EMPTY ``recorded_sha256`` MEANS "NOT PINNED YET", NOT "MISMATCH".
    A gate can name its subject before anything has been hashed; refusing
    that forever against a blank recorded value would make the state
    unreachable rather than safe. The current hash is returned with
    ``recorded_now=True`` and the caller pins it — the user is approving
    what is in front of them right now, which is precisely what the first
    resolve attempt means.

    Makes no judgement about skips: a skip is not an approval and never
    reaches here.
    """
    body, blob = _fetch_parts(artifact_id, gate_id)

    successor = successor_of(artifact_id, gate_id)
    if successor:
        raise SubjectSuperseded(artifact_id, successor, gate_id=gate_id)

    current = content_sha256(body, blob)
    recorded = (recorded_sha256 or "").strip()
    if not recorded:
        return SubjectCheck(sha256=current, recorded_now=True)
    if current != recorded:
        raise SubjectChanged(artifact_id, recorded, current, gate_id=gate_id)
    return SubjectCheck(sha256=current, recorded_now=False)


def subject_title(artifact_id: str) -> str:
    """The subject artifact's title, or ``""`` when it cannot be read.

    Display-only — a missing title must never be the thing that stops a
    gate from rendering, so every failure here is swallowed.
    """
    try:
        from okuro.sense.artifacts import artifact_get

        row = artifact_get(artifact_id, include_body=False)
    except Exception:  # noqa: BLE001 — display path, never load-bearing
        return ""
    return str((row or {}).get("title") or "")


#: How much of an artifact's summary a gate carries as its evidence line.
SUMMARY_MAX = 600


def subject_info(artifact_id: str) -> dict:
    """``{title, summary}`` of a gate's subject in ONE read, ``""`` each when
    it cannot be read. Display-only, like :func:`subject_title`."""
    try:
        from okuro.sense.artifacts import artifact_get

        row = artifact_get(artifact_id, include_body=False) or {}
    except Exception:  # noqa: BLE001 — display path, never load-bearing
        row = {}
    summary = str(row.get("summary") or "").strip()
    if len(summary) > SUMMARY_MAX:
        summary = summary[: SUMMARY_MAX - 1].rstrip() + "…"
    return {"title": str(row.get("title") or ""), "summary": summary}


def is_basis_refusal(exc: BaseException | None) -> bool:
    """True when this error is a gate refusing a moved basis.

    ``resolve_decision_gate`` converts a :class:`SubjectError` into a
    plain ValueError to keep its contract, but chains the original as
    ``__cause__``. Callers that must react differently — the autopilot
    parks instead of shrugging — ask here rather than matching on
    message text or re-querying the store and racing themselves.
    """
    while exc is not None:
        if isinstance(exc, SubjectError):
            return True
        exc = exc.__cause__
    return False


def basis_moved(artifact_id: str, recorded_sha256: str) -> bool:
    """Would resolving this gate be refused right now?

    For SURFACES that want to warn before the user picks an option. Never
    a substitute for the check in ``resolve_decision_gate``: this answer
    is stale the moment it is rendered, and the only verdict that decides
    anything is the one taken under the resolver's file lock.
    """
    if not artifact_id:
        return False
    try:
        verify_gate_subject(artifact_id, recorded_sha256)
    except SubjectError:
        return True
    return False
