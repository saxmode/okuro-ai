# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: F4 — THE ONE classification point for a failed unit of work:
#          permanent (a retry cannot change the outcome → fail fast with the
#          cause) or transient (keep today's retry / re-queue). Used by the
#          work-kind entry point (stamps error_class into the job result), the
#          engine job step (failure_result / start_failure_result) and the
#          engine's handle_failure for agent subtasks (401 from the CLI login).
# index: PERMANENT / TRANSIENT | class Failure | typed (an error typed where it
#        is raised) | plain_job_error | _RULES | classify_text |
#        classify_unit / classify_units | classify_job | classify_start_error |
#        classify_result | REPEATED (the same failure twice on the same input)
# AGENT_HEADER_END -->
"""Failure classification: permanent vs transient.

What re-queues never reaches this module: the runner already turns GPU waits
(exit 75 / 79 / 69), the quiet window (exit 78) and a GPU-wait log into a
``requeued`` job that is not settled (``runner.classify``). Everything that
does reach here is a SETTLED failure, and the only question left is whether
trying the same thing again can change the outcome.

Permanent (no retry — the cause goes to the task log and the blocked card):

=====================  ================================================
cause                  evidence
=====================  ================================================
auth                   the CLI's own 401 "OAuth access token is invalid",
                       or the dispatcher's "CLI login rejected" reason
not_acquirable         "no acquirable variant" / "no downloadable variant"
credential             "is gated: a '<x>' token is required"
licence                "licence needs your acceptance" / not accepted
consent                "only with args.consent_nodes=true"
components             "recipe components not on disk" / "have no ComfyUI
                       model folder" / "not visible to ComfyUI" (a Recipe's
                       files — the same graph refused the same way again)
invalid_args           a ValueError from a kind's validate / argv / args_file; a
                       model reference that does not read (ai_models.refs) or
                       that its source answers "not here" (typed by pull_model)
never_fits             gpu exit 2 (``okuro gpu run``: never fits on any GPU)
not_runnable           shell / gpu exit 126 / 127 (not executable / not found)
run_refused            a Make run (a test batch's unit) that failed with
                       ``error_class`` permanent: refused before any run
                       (no Recipe / no fitting mode / a bad request) or a
                       licence block — typed by Make (``make.failure_class``),
                       never read from the text
refused / gone         a model source answered 403 / 404-410 (401 is
                       ``credential``) — typed where raised by the one
                       source client (``ai_models.source_http``)
minor_subject          a test input names a child or a minor (owner rule
                       2026-10-16) — typed where raised by the one word
                       check (``ai_models.testset_subjects``)
integrity              a landed file whose sha256 differs from the one its
                       source publishes — typed where raised by the one
                       integrity check (``ai_models.acquire.verify_landed``);
                       the file is kept as ``<name>.unverified``
unreadable             a knowledge job's file (or every member of a
                       container) could not be read — typed by the kind
missing_input          a job's input is gone (a blob not in the blob store,
                       a path that does not exist) — typed by the kind
=====================  ================================================

Every work kind types its own failures where they end (research, the
knowledge kinds, service_install, pull): permanent with the causes above, or
transient WITH a cause (``wall_budget``, ``agent_failed``, ``no_result``,
``sync_failed``, ``install_failed``, ``source_unavailable`` …) — see
:class:`TypedFailure` / :func:`failed`.

Everything else is transient (network, 5xx, a crashed agent, a wall budget, a
disk budget that may fit later) and keeps the existing retry ladder.

A batch unit (``test_batch``) that settles with NO result is permanent only
when EVERY failed run carries a permanent signature or Make's own typed
``error_class`` (:func:`classify_units`): one GPU wait among them keeps the
retry ladder.

Only the unit's VERDICT text is read — the result's ``error`` / ``refused`` /
``summary``, the runner's ``reason``, the dispatcher's ``error``. Never a
transcript or log tail: an agent researching a 401 may quote one.

The text rules are the FALLBACK. An error typed where it is raised wins
(:func:`typed`): an exception (or a kind's result) that carries
``error_class`` + ``error_cause`` says itself whether a retry can help — a
message nobody listed as a signature is no longer a transient by default
(live task-20261016-092045: "no file … matches" was retried 3x in 21 s). And a
job that fails twice the same way on the same input is not retried a third
time whatever its text (``repeated``, :data:`REPEATED`; job_step compares the
attempts).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Optional

PERMANENT = "permanent"
TRANSIENT = "transient"


@dataclass(frozen=True)
class Failure:
    cls: str            # PERMANENT | TRANSIENT
    cause: str = ""     # auth | not_acquirable | credential | licence | consent | invalid_args | …
    reason: str = ""    # plain, owner-facing

    @property
    def permanent(self) -> bool:
        return self.cls == PERMANENT

    def to_dict(self) -> dict:
        return {"error_class": self.cls, "error_cause": self.cause, "error_reason": self.reason}


_TRANSIENT = Failure(TRANSIENT)

#: the cause of a job that failed twice the same way on the same input
REPEATED = "repeated"


class TypedFailure(RuntimeError):
    """An error a kind raises already typed: ``error_class`` (permanent |
    transient) and ``error_cause`` — :func:`typed` reads it, the text rules
    never see it."""

    def __init__(self, msg: str, *, error_class: str, error_cause: str) -> None:
        super().__init__(msg)
        self.error_class = error_class
        self.error_cause = error_cause


def failed(cls: str, cause: str, reason: str) -> dict:
    """The typed fields a kind writes into a failed result."""
    return Failure(cls, cause, _clean(str(reason or ""))).to_dict()


def typed(obj) -> Optional[Failure]:
    """The verdict an error carries itself — typed where it was raised: an
    exception with ``error_class`` (``permanent`` | ``transient``) and its
    ``error_cause``, or a result dict with the same keys. A transient counts
    as typed only with a cause (an untyped result is stamped ``transient``
    with no cause by default). None = not typed."""
    if isinstance(obj, dict):
        cls, cause = obj.get("error_class"), str(obj.get("error_cause") or "")
        reason = str(obj.get("error_reason") or obj.get("error") or "")
    else:
        cls, cause = getattr(obj, "error_class", None), str(getattr(obj, "error_cause", "") or "")
        reason = str(obj or "")
    if cls == PERMANENT or (cls == TRANSIENT and cause):
        return Failure(cls, cause, _clean(reason))
    return None


def plain_job_error(result: Optional[dict]) -> str:
    """The job's OWN reason for failing, in the words its kind wrote — the
    typed ``error_reason``, else the ``summary`` / ``error`` without the
    "<kind> failed:" / "<Exception>:" heads. "" when the result says nothing
    (the runner's "exit 1" is not a reason)."""
    r = result or {}
    for key in ("error_reason", "refused", "summary", "error"):
        text = str(r.get(key) or "").strip()
        if not text:
            continue
        text = re.sub(r"^[\w ]{1,40} failed:\s*", "", text)
        text = re.sub(r"^[A-Z]\w*(?:Error|Exception|Refused|Exceeded):\s*", "", text)
        text = _clean(text)
        if text:
            return text
    return ""

#: exit codes that mean "this command cannot run here" for the command kinds
_NOT_RUNNABLE_EXIT = {126: "the command is not executable (exit 126)",
                      127: "the command was not found (exit 127)"}
_NEVER_FITS_EXIT = 2


def _auth_reason(text: str) -> Optional[str]:
    from okuro.orchestrator.unattended_auth import REASON_CLI_LOGIN, auth_failure_reason

    if "CLI login rejected" in text:
        return REASON_CLI_LOGIN
    return auth_failure_reason(text)


#: (cause, pattern, plain reason) — the reason is authored; ``{m}`` is the
#: matched verdict line, kept so the owner sees which model / file it was.
_RULES: tuple = (
    ("not_acquirable", re.compile(r"[^\n]*no (?:acquirable|downloadable) variant[^\n]*", re.I),
     "the model has no variant okuro can download — {m}"),
    ("credential", re.compile(r"[^\n]*is gated: a '[^']+' token is required[^\n]*", re.I),
     "the model is gated and its token is missing — {m}"),
    ("licence", re.compile(r"[^\n]*licen[cs]e (?:needs your acceptance|(?:was |is )?not accepted)[^\n]*",
                           re.I),
     "the model's licence has not been accepted — {m}"),
    ("consent", re.compile(r"[^\n]*only with args\.consent_nodes=true[^\n]*", re.I),
     "node packs need your consent before they are installed — {m}"),
    ("components", re.compile(r"[^\n]*recipe components (?:not on disk|have no ComfyUI model "
                              r"folder|not visible to ComfyUI)[^\n]*", re.I),
     "the Recipe's model files cannot be made visible to ComfyUI — {m}"),
    # Fallback only: pull_model / the pull job type these (ai_models.refs);
    # the text is read when a result carries no class of its own.
    ("invalid_args", re.compile(r"[^\n]*(?:is not a model reference|was not found at "
                                r"(?:huggingface|civitai) \(HTTP \d+\))[^\n]*", re.I),
     "the model reference names nothing okuro can download — {m}"),
)


def _clean(m: str) -> str:
    m = re.sub(r"^(?:pull failed|refused|not submitted|research agent failed|okuro job work \w+: exit \d+ —)\s*:?\s*",
               "", m.strip(), flags=re.I)
    return m[:300]


def classify_text(*texts: Optional[str]) -> Failure:
    """Permanent when any verdict text carries a known permanent signature."""
    joined = "\n".join(t for t in texts if t)
    if not joined:
        return _TRANSIENT
    auth = _auth_reason(joined)
    if auth:
        return Failure(PERMANENT, "auth", auth)
    for cause, rx, tmpl in _RULES:
        hit = rx.search(joined)
        if hit:
            return Failure(PERMANENT, cause, tmpl.format(m=_clean(hit.group(0))))
    return _TRANSIENT


def classify_unit(unit) -> Failure:
    """One failed unit: its error text, or a failed run row ``{error,
    error_class}`` whose class Make typed (permanent = refused before any
    run, or a licence block — a retry meets it again)."""
    if isinstance(unit, dict):
        if unit.get("error_class") == PERMANENT:
            return Failure(PERMANENT, "run_refused",
                           f"the run was refused and a retry is refused the same way — "
                           f"{_clean(str(unit.get('error') or ''))}")
        return classify_text(unit.get("error"))
    return classify_text(unit)


def classify_units(errors: Iterable) -> Failure:
    """A batch's failed units (error texts, or failed run rows with Make's
    ``error_class``): permanent only when there is at least one and EVERY one
    is permanent (the first one's cause and reason are kept)."""
    verdicts = [classify_unit(e) for e in errors]
    if verdicts and all(v.permanent for v in verdicts):
        return verdicts[0]
    return _TRANSIENT


def classify_job(kind: str, cond: dict, result: Optional[dict] = None) -> Failure:
    """A settled, not-done job: ``cond`` is ``wait_condition``'s dict,
    ``result`` the unit's JSON result (work kinds) or None."""
    result = result or {}
    own = typed(result)
    if own is not None:
        return own
    if cond.get("state") in ("cancelled", "missing"):
        return _TRANSIENT                        # a deadline / a lost row: the existing ladder
    rc = cond.get("exit_code")
    if kind in ("shell", "gpu") and rc in _NOT_RUNNABLE_EXIT:
        return Failure(PERMANENT, "not_runnable", _NOT_RUNNABLE_EXIT[rc])
    if kind == "gpu" and rc == _NEVER_FITS_EXIT:
        return Failure(PERMANENT, "never_fits", "the job never fits on any GPU (okuro gpu run exit 2)")
    return classify_text(result.get("error"), result.get("refused"), result.get("summary"),
                         cond.get("reason"))


def classify_start_error(exc: BaseException) -> Failure:
    """A job that could not start. A kind's refusal (``JobRefused``) is
    permanent only for a permanent signature — "does not fit the disk budget
    now" may fit later. Any other ValueError is the spec itself: unknown kind,
    bad args, a missing args_file — a retry runs the same spec."""
    from okuro.jobs.kinds import JobRefused

    own = typed(exc)
    if own is not None:
        return own
    if isinstance(exc, JobRefused):
        return classify_text(str(exc))
    if isinstance(exc, ValueError):
        return Failure(PERMANENT, "invalid_args", f"the job's arguments are invalid — {str(exc)[:300]}")
    return _TRANSIENT


def classify_result(result: dict) -> Failure:
    """handle_failure's view: a typed permanent result (job step) or the
    dispatcher's own verdict (``auth_failure`` / the ``error`` line)."""
    if str(result.get("failure_kind") or "") == PERMANENT:
        return Failure(PERMANENT, str(result.get("failure_cause") or ""), str(result.get("error") or ""))
    if result.get("auth_failure"):
        from okuro.orchestrator.unattended_auth import REASON_CLI_LOGIN

        return Failure(PERMANENT, "auth", REASON_CLI_LOGIN)
    return classify_text(result.get("error"))


def causes() -> Iterable[str]:
    """Every permanent cause this module can return (for tests / the UI)."""
    # refused / gone: a model source's 403 / 404, typed where raised
    # (ai_models.source_http.classify); minor_subject: a test input that names
    # a child or a minor, typed where raised (ai_models.testset_subjects);
    # not_normal_content: a test input that is not normal content (or could
    # not be checked), typed where raised (ai_models.testset_content);
    # integrity: a landed file that fails its source's digest (acquire)
    return tuple(dict.fromkeys(("auth", *(c for c, _, _ in _RULES), "invalid_args", "never_fits",
                                "not_runnable", "run_refused", "refused", "gone", "minor_subject",
                                "not_normal_content",
                                "integrity", "unreadable", "missing_input", REPEATED)))


__all__ = ["Failure", "PERMANENT", "REPEATED", "TRANSIENT", "TypedFailure", "causes",
           "classify_job", "classify_result", "classify_start_error", "classify_text",
           "classify_unit", "classify_units", "failed", "plain_job_error", "typed"]
