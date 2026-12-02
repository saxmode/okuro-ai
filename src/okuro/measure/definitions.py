# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The registered measurements. Each entry pins its pre-registration
#   artifact by id AND content hash; the runner refuses on any other hash.
# index: EVIDENCE_REPORT | BLIND_CHECK_PREREG | PROFILE_OPS_PREREG | registrations
# AGENT_HEADER_END -->
"""Every measurement okuro has pre-registered, as code.

Adding one: write the pre-registration as a ``plan`` artifact BEFORE the first
run (method, windows, decision rule, expected result where one exists), pin its
id and sha256 here, and give it a runner. Editing a pre-registration after the
fact means a new artifact and a new pin — the old results stay attached to the
old method.
"""

from __future__ import annotations

from okuro.measure import comm, comm_null, equivalence_runs, profile_ops, proofs
from okuro.measure.registry import Measurement, register

#: Evidence hangs under the audit that asked these questions (report e95ab8eb,
#: "Measurement instruments — class A audit + §COMM before/after").
EVIDENCE_REPORT = "e95ab8eb-3c8a-430a-87e5-3fc12423ac32"

#: The P3.4 protocol, re-registered 2026-09-22 on ruling PR3 before any run
#: (plan ac3c8a49). It replaces 5ce5eaf0 of 2026-08-02 (never run), whose
#: instrument changed: the neutral middle card is gone and information_depth
#: is no longer 6 - need_for_cognition. PENDING the owner's ratification —
#: BlindCheckProtocol.from_artifact refuses it until ~/.okuro/config.yaml
#: names this id and this hash under measure.blind_check.ratified_protocols,
#: so the measurement reports itself blocked until then.
BLIND_CHECK_PREREG = "ac3c8a49-689a-41a8-9927-46c6756d6f56"
BLIND_CHECK_SHA = "0e568dd751bf87ee5dd89f202b90eaaea08d7226a2e834df9da7d9c5fa46f777"

#: The Profile v2 L1 probe (X1, 2026-10-29). v4 of its pre-registration:
#: v3's sources, renders and decision rule on the render contract after X2b's
#: live fixes (prompt_hash over compile.contract_text), with Certainty's
#: caveat_inline counting hedges only outside asks. Lineage: v1 4d1cbf61 (run
#: 1, exploratory) → v2 724044e2 (run-2 renders) → v3 3475882c (scored run 2:
#: the allowlist of 2026-10-29 11:06Z) → v4, written before its run. Evidence
#: hangs under the spec whose §5 gate it implements (draft r3).
PROFILE_OPS_PREREG = "b4221f30-a960-4618-8e93-43798e02cfab"
PROFILE_OPS_SHA = "7fed92917f59c337b6e2f039de19743cbe018b3f870ba739d91252065d0dfa96"
PROFILE_V2_SPEC = "1a68764d-b759-4339-87fd-52e0263b2618"

register(Measurement(
    id="comm-before-after",
    title="§COMM violations before/after 2026-09-09",
    question="Did profile violations per evaluated turn change after the 09-09 channel change?",
    prereg_artifact_id="ac235816-7b8a-480e-9212-b6db587ed5c6",
    prereg_sha256="3148b17699b11f8e6c234bae5a2ae383f5dc8761615cfe5a9ee4405cabd3f9ae",
    report_id=EVIDENCE_REPORT,
    run=comm.run,
    cadence_days=7,
))

register(Measurement(
    id="comm-null-test",
    title="Null test — does cognition reach every profile channel?",
    question="Does each profile channel's output change when only the reader's cognition changes?",
    prereg_artifact_id="6abdbe8c-4407-49e7-9651-9b44c5ed8510",
    prereg_sha256="58a3ce1121c7d0950524a7b865b68567cf7acd8109c228601c5ee12230fdabd3",
    report_id=EVIDENCE_REPORT,
    run=comm_null.run,
    cadence_days=7,
))

register(Measurement(
    id="equivalence-text-retro",
    title="Equivalence of stored person_translate rewrites",
    question="Of the stored rewrites, how many kept every number, date, amount, percentage and link?",
    prereg_artifact_id="cb105d4f-ca71-4995-a592-6bf10cacd73b",
    prereg_sha256="8d20fe645504c3bb28ab37a4783d32271485cd17662d3c7e4f88b015589fddff",
    report_id=EVIDENCE_REPORT,
    run=equivalence_runs.run_text_retro,
    cadence_days=7,
))

register(Measurement(
    id="equivalence-deck-calibration",
    title="Deck-pair equivalence gate on known answers",
    question="Does the deck-pair gate pass a faithful pair and catch a planted loss?",
    prereg_artifact_id="d1eb9d22-48e8-4511-8c47-19b2537cea63",
    prereg_sha256="e7112c1a72531589c124a1bc5044510de8a6170d8e12c5b995b38836fcb1228f",
    report_id=EVIDENCE_REPORT,
    run=equivalence_runs.run_deck_calibration,
    cadence_days=7,
))

register(Measurement(
    id="equivalence-deck-pair",
    title="Equivalence of real same-source deck pairs",
    question="Does any engine-B deck drop a claim or hard fact another deck of the same source keeps?",
    prereg_artifact_id="75716040-660e-4f64-b461-690836d008f2",
    prereg_sha256="4be34fa99b7882d8c28f343031828258c443863cda5f76d386876830455f5194",
    report_id=EVIDENCE_REPORT,
    run=equivalence_runs.run_deck_pair,
    blocked_by=equivalence_runs.deck_pair_blockers,
))

register(Measurement(
    id="g4-two-profile",
    title="Prism G4 — one source, two opposite readers",
    question="Do two engine-B decks from one source differ in structure, drop nothing and name no one?",
    prereg_artifact_id="66f19c73-8d7e-49ae-9ec9-4b306da342fd",
    prereg_sha256="a7f0891487f8976fcc4841e0979d1c06b78d83e9135da6ff8b910f396ff30aef",
    report_id=EVIDENCE_REPORT,
    run=proofs.run_g4,
    blocked_by=proofs.g4_blockers,
))

register(Measurement(
    id="blind-check",
    title="P3.4 blind check of recipient profiles",
    question="Does the person prefer the profile-predicted rewrite over its opposite pole (n=3, 2 of 3)?",
    prereg_artifact_id=BLIND_CHECK_PREREG,
    prereg_sha256=BLIND_CHECK_SHA,
    report_id=EVIDENCE_REPORT,
    run=proofs.run_blind_check,
    blocked_by=proofs.blind_check_blockers,
    # The T3 / floor per respondent is written when their file is imported
    # (peer.blind_check_offline.import_run); the run reads across respondents.
    writes="evidence artifact (provenance T3 or floor is written at each import)",
))

register(Measurement(
    id="profile-ops",
    title="Profile v2 L1 — does each slider instruction move its metric?",
    question=("Through the production v2 prompt on the isolated route, does each slider "
              "pole move its metric the stated way on >=5/6 sources by >=3x neutral noise?"),
    prereg_artifact_id=PROFILE_OPS_PREREG,
    prereg_sha256=PROFILE_OPS_SHA,
    report_id=PROFILE_V2_SPEC,
    run=profile_ops.run,
    blocked_by=profile_ops.blockers,
    # On demand: each run spends ~170 model calls. Re-run on a route, model,
    # registry-text or translator-prompt change.
    writes="profile_ops_allowlist (one row per measured slider pole) + evidence artifact",
))
