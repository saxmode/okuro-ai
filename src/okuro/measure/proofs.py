# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The two proofs gated on people and features — the P3.4 blind check
#   and the prism G4 two-profile proof — registered with LIVE blocker checks,
#   so each says exactly what is missing and unblocks by itself when it lands.
# index: approved_blind_check_subjects | synthetic_persons |
#   blind_check_blockers | blind_check_report | run_blind_check | g4_blockers |
#   run_g4
# AGENT_HEADER_END -->
"""Blocked on purpose, and loudly.

A measurement that cannot run is still registered. Its blockers are computed
from the store and the source tree on every status read — never a flag
someone has to remember to clear — and ``okuro doctor`` keeps flagging it
until it has run.
"""

from __future__ import annotations

from pathlib import Path

from okuro.measure.registry import Outcome, RunContext

#: The A/B pair has no path to a judge: nothing shows two unlabelled rewrites
#: to a person and records the choice. Cleared 2026-10-25 by the offline
#: transport (peer.blind_check_offline, A2.1); kept so old evidence and
#: messages that quote it still resolve.
BLIND_CHECK_SURFACE_MISSING = (
    "no presentation surface: nothing shows the unlabelled A/B pair to a judge "
    "and records the choice, so judgements cannot be collected (W-proof)"
)

#: The surface exists; what is missing is a returned file from a person the
#: owner approved. Clears itself on the first import.
BLIND_CHECK_NO_JUDGEMENTS = (
    "no judgements collected yet: no approved respondent's blind-check file has been "
    "imported. Generate the file with POST /api/people/{id}/blind-check.html and import "
    "the returned JSON with POST /api/people/blind-check/import"
)

#: The G4 runner itself — two engine-B builds from one source, a structural
#: diff, the name lint on both — is not written yet. Cleared by W-proof.
G4_HARNESS_MISSING = (
    "no G4 runner yet: two engine-B builds from ONE source for two opposite "
    "profiles, a structural diff, find_attribution == [] on both, and "
    "deck_pair_report on the pair (W-proof)"
)


def approved_blind_check_subjects() -> list[str]:
    """Person ids approved for a REAL blind check, from ``~/.okuro/config.yaml``::

        measure:
          blind_check:
            approved_subjects: [person-id, ...]

    Absent means nobody. Approval is the owner's decision (plan f78fd18e,
    decision 1); it lives in the file the owner edits, next to the id it
    affects, not in code.
    """
    from okuro.db.engine import okuro_home

    path = okuro_home() / "config.yaml"
    if not path.is_file():
        return []
    try:
        import yaml

        data = yaml.safe_load(path.read_text()) or {}
    except Exception:  # noqa: BLE001 — an unreadable config approves nobody
        return []
    subjects = (((data.get("measure") or {}).get("blind_check") or {})
                .get("approved_subjects")) if isinstance(data, dict) else None
    return [str(s) for s in subjects] if isinstance(subjects, list) else []


def synthetic_persons() -> list[str]:
    """Active persons tagged ``synthetic`` — dry-run subjects, never judges.
    The tag test is peer.scope.is_synthetic, the one definition."""
    from okuro.db import get_db
    from okuro.peer.scope import is_synthetic

    return [r["id"] for r in get_db().fetchall("SELECT id, tags FROM persons WHERE active = 1") or []
            if is_synthetic(r["tags"])]


def _protocol():
    from okuro.measure.definitions import BLIND_CHECK_PREREG, BLIND_CHECK_SHA
    from okuro.peer.blind_check import BlindCheckProtocol

    return BlindCheckProtocol.from_artifact(BLIND_CHECK_PREREG, expected_sha256=BLIND_CHECK_SHA)


def _axis_report(person_id: str, axes: tuple[str, ...]) -> list[str]:
    from okuro.peer.blind_check import axis_readiness

    lines = []
    for axis in axes:
        try:
            why = axis_readiness(person_id, axis)
        except Exception as e:  # noqa: BLE001
            why = f"{type(e).__name__}: {e}"
        lines.append(f"{axis}: {'ready' if not why else 'refused — ' + why}")
    return lines


def _imported_runs() -> list[dict]:
    from okuro.peer.blind_check_offline import imported_runs

    return imported_runs()


def _runs_under(protocol, runs: list[dict]) -> list[dict]:
    """The runs generated under ``protocol``'s exact registered text."""
    out = []
    for r in runs:
        p = (r.get("run") or {}).get("protocol") or {}
        if (p.get("artifact_id") == protocol.registered_artifact_id
                and p.get("sha256") == getattr(protocol, "ratified_sha256", None)):
            out.append(r)
    return out


def blind_check_blockers() -> list[str]:
    from okuro.peer.blind_check import ProtocolNotRatified

    reasons: list[str] = []
    try:
        protocol = _protocol()
    except ProtocolNotRatified as e:
        # A blocker like any other, not a reason to stop reporting: the
        # parsed axes still let the readiness lines below say what else is
        # missing, so ratifying does not reveal a second wall.
        reasons.append(f"pre-registration not ratified: {e}")
        protocol = e.unratified
    except Exception as e:  # noqa: BLE001
        return [f"protocol unreadable from the pre-registration: {e}"]
    approved = approved_blind_check_subjects()
    if not approved:
        reasons.append(
            "no respondent approved: config measure.blind_check.approved_subjects is empty. "
            "Approving real people is the owner's decision (plan f78fd18e, decision 1); "
            "a synthetic person is a dry run only"
        )
    try:
        runs = _runs_under(protocol, _imported_runs())
    except Exception as e:  # noqa: BLE001 — an unreadable store is a blocker, not a crash
        runs = []
        reasons.append(f"imported blind-check runs unreadable: {e}")
    returned = {r["person_id"] for r in runs}
    for pid in approved:
        if pid in returned:
            continue  # tested already; today's readiness no longer blocks it
        axis_lines = _axis_report(pid, protocol.axes)
        if not any(l.endswith(": ready") for l in axis_lines):
            reasons.append(f"approved subject {pid}: no registered axis is testable — "
                           + "; ".join(axis_lines))
    if not returned & set(approved):
        reasons.append(BLIND_CHECK_NO_JUDGEMENTS)
    for pid in synthetic_persons():
        reasons.append(f"dry-run readiness of synthetic {pid} (not a result): "
                       + "; ".join(_axis_report(pid, protocol.axes)))
    return reasons


def _reached(k: int, total: int, threshold: float) -> bool:
    """``k / total`` against ``threshold`` at the threshold's stated precision —
    the rule ``BlindCheckProtocol.required_agreements`` applies per axis."""
    from decimal import Decimal

    places = max(0, -Decimal(str(threshold)).as_tuple().exponent)
    return total > 0 and round(k / total, places) >= threshold


def blind_check_report(protocol, runs: list[dict], approved: list[str]) -> dict:
    """The whole-check verdict per axis, from imported runs (plan ac3c8a49).

    * Only approved respondents count. A synthetic person's run is a dry run
      and is listed apart, never counted.
    * One verdict per respondent per axis: their FIRST imported run. A later
      run is listed but not counted — re-testing until it comes out right is
      the threshold-after-the-fact this check exists to refuse.
    * "Profiles predict on this axis" needs verdicts from at least 3
      respondents and at least ``agreement_threshold`` of them confirmed.
    """
    runs = _runs_under(protocol, runs)
    approved_set = set(approved)
    counted: dict[str, dict[str, dict]] = {a: {} for a in protocol.axes}
    untestable: dict[str, dict[str, str]] = {a: {} for a in protocol.axes}
    later, dry = [], []
    for r in runs:
        pid, rec = r["person_id"], r.get("run") or {}
        outcomes = ((r.get("responses") or {}).get("outcomes") or {})
        if pid not in approved_set:
            dry.append({"run_id": r["id"], "person_id": pid,
                        "outcomes": {a: o.get("agreed") for a, o in outcomes.items()}})
            continue
        for axis in protocol.axes:
            if axis in outcomes:
                if pid in counted[axis]:
                    later.append({"run_id": r["id"], "person_id": pid, "axis": axis})
                else:
                    counted[axis][pid] = {"run_id": r["id"], **outcomes[axis]}
            elif axis in (rec.get("untestable") or {}) and pid not in counted[axis]:
                untestable[axis].setdefault(pid, rec["untestable"][axis])
    axes = {}
    for axis in protocol.axes:
        tested = len(counted[axis])
        confirmed = sum(1 for v in counted[axis].values() if v.get("agreed"))
        if tested < 3:
            verdict = f"insufficient: {tested} of the 3 respondents the rule needs"
        elif _reached(confirmed, tested, protocol.agreement_threshold):
            verdict = "profiles predict on this axis"
        else:
            verdict = "profiles do not predict on this axis"
        axes[axis] = {"tested": tested, "confirmed": confirmed, "verdict": verdict,
                      "untestable": {p: why for p, why in untestable[axis].items()
                                     if p not in counted[axis]},
                      "respondents": counted[axis]}
    return {"axes": axes, "not_counted_later_runs": later, "dry_runs": dry}


def run_blind_check(ctx: RunContext) -> Outcome:
    """Aggregate the imported runs into the pre-registered whole-check verdict.

    The judgements themselves were written by the import, per respondent and
    axis (``record_outcome``); this run is the read across respondents.
    Reached only when every blocker has cleared, so at least one approved
    respondent's file is in; called anyway without one, it refuses rather
    than report an empty table as a result.
    """
    protocol = _protocol()
    approved = approved_blind_check_subjects()
    report = blind_check_report(protocol, _imported_runs(), approved)
    if not any(a["tested"] for a in report["axes"].values()):
        raise ValueError(BLIND_CHECK_NO_JUDGEMENTS)
    rows = ["| Axis | Tested | Confirmed | Untestable | Verdict |", "|---|---|---|---|---|"]
    for axis, a in report["axes"].items():
        rows.append(f"| `{axis}` | {a['tested']} | {a['confirmed']} | {len(a['untestable'])} "
                    f"| {a['verdict']} |")
    body = "\n".join([
        f"Protocol: {protocol.registered_artifact_id} (n={protocol.n}, "
        f"threshold {protocol.agreement_threshold}). Approved respondents: {len(approved)}.",
        "",
        *rows,
        "",
        f"Later runs not counted (first import per respondent counts): "
        f"{len(report['not_counted_later_runs'])}. "
        f"Synthetic dry runs (never a result): {len(report['dry_runs'])}.",
    ])
    predicting = [a for a, v in report["axes"].items() if v["verdict"].startswith("profiles predict")]
    verdict = (f"{len(predicting)} of {len(protocol.axes)} axes predict"
               if all(v["tested"] >= 3 for v in report["axes"].values())
               else "insufficient respondents for a whole-check verdict")
    return Outcome(
        verdict=verdict,
        summary="; ".join(f"{a}: {v['confirmed']}/{v['tested']} confirmed"
                          for a, v in report["axes"].items()),
        body=body,
        data=report,
    )


def _engine_b_roots() -> list[Path]:
    import okuro.prism as prism

    base = Path(prism.__file__).parent
    return [base / "workflow", base / "authoring", base / "compiler"]


def g4_blockers() -> list[str]:
    reasons: list[str] = []
    hits = []
    for root in _engine_b_roots():
        for p in root.rglob("*.py") if root.is_dir() else []:
            try:
                if "entry_rung" in p.read_text():
                    hits.append(p)
            except OSError:
                continue
    if not hits:
        reasons.append(
            "P5.1 is not on engine B: 'entry_rung' appears nowhere under prism/workflow, "
            "prism/authoring or prism/compiler, so two decks cannot differ in entry depth "
            "(W-people-1 rebuilds it)"
        )
    synthetic = synthetic_persons()
    if len(synthetic) < 2:
        reasons.append(
            f"{len(synthetic)} synthetic recipient(s) tagged 'synthetic'; the proof needs two "
            "opposite profiles, and real people need written consent (plan f78fd18e, decision 1)"
        )
    reasons.append(G4_HARNESS_MISSING)
    return reasons


def run_g4(ctx: RunContext) -> Outcome:
    raise NotImplementedError(G4_HARNESS_MISSING)


__all__ = ["BLIND_CHECK_NO_JUDGEMENTS", "BLIND_CHECK_SURFACE_MISSING", "G4_HARNESS_MISSING",
           "approved_blind_check_subjects", "blind_check_blockers", "blind_check_report",
           "g4_blockers", "run_blind_check", "run_g4", "synthetic_persons"]
