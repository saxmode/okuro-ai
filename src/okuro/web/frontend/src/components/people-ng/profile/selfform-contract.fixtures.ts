/**
 * THE REAL ROUTE ANSWERS of the self-form import, captured from F1's
 * feat/selfform-core at 6c9138d20 through FastAPI's TestClient (catalogues
 * stubbed as in tests/peer/test_profile_v2_selfform.py, so `label` is the bare
 * code until F2's catalogue names itself). Imported by tests only. If F1
 * changes a shape, re-capture — a hand-edited copy would prove nothing.
 * Synthetic people only (CONTENT guard).
 */

import type { SelfformApplied, SelfformDryRun, SelfformInfo } from "@/lib/profile-v2-api";

export const languages: SelfformInfo = {
  "languages": [
    {"code": "en", "label": "en", "reviewed": true, "note": "fixture catalogue"},
    {"code": "de", "label": "de", "reviewed": false, "note": "fixture catalogue"},
  ],
  "max_bytes": 65536,
  "expires_days": 90,
};

export const personDry: SelfformDryRun = {
  "mode": "per_person",
  "plan": "ac4c970f973e8bdf235623b3e3e3ef53",
  "row_id": "sf-a1f38e9aea715c29",
  "response_id": "0123456789abcdef0123456789abcdef",
  "lang": "de",
  "match": "form",
  "person_id": "testperson-selfform",
  "display_name": "Testperson Selfform",
  "created": false,
  "possible_duplicate_of": null,
  "email": null,
  "needs_confirm": false,
  "changes": [
    {"key": "depth", "kind": "slider", "old": {"value": 4, "source": "your_view", "writer": "web:people-ng"}, "new": 2, "change": "set", "effect": "kept_no_effect_yet", "replaces": "your_view"},
    {"key": "pace", "kind": "slider", "old": null, "new": 3, "change": "set", "effect": "no_instruction", "replaces": null},
    {"key": "visuals", "kind": "slider", "old": null, "new": 5, "change": "set", "effect": "kept_no_effect_yet", "replaces": null},
    {"key": "language", "kind": "practical", "old": null, "new": [{"lang": "de-CH", "comfort": "effortless"}], "change": "set", "effect": "fixed_line", "replaces": null},
    {"key": "address_form", "kind": "practical", "old": null, "new": {"de-CH": "formal"}, "change": "set", "effect": "fixed_line", "replaces": null},
    {"key": "length", "kind": "practical", "old": null, "new": "1to3", "change": "set", "effect": "fixed_line", "replaces": null},
  ],
  "refused": [
    {"key": "focus", "code": "invalid_value", "message": "This answer is not one of the offered choices, so it was left out."},
    {"key": "formats", "code": "not_asked", "message": "The self-form does not ask which formats are the only ones allowed, so this answer was left out."},
  ],
  "warnings": [],
  "kept_no_effect_yet": ["depth", "visuals"],
  "low_information": {"flag": false, "reasons": [], "either": 1, "answered": 3, "of": 14, "seconds": 360},
  "access": {"given": false, "accepted": false, "withdraw": false, "withdraw_lenses": [], "history_rows": 0},
  "dry_run": true,
};

export const personApply: SelfformApplied = {
  "mode": "per_person",
  "plan": "ac4c970f973e8bdf235623b3e3e3ef53",
  "row_id": "sf-a1f38e9aea715c29",
  "response_id": "0123456789abcdef0123456789abcdef",
  "lang": "de",
  "match": "form",
  "person_id": "testperson-selfform",
  "display_name": "Testperson Selfform",
  "created": false,
  "possible_duplicate_of": null,
  "email": null,
  "needs_confirm": false,
  "changes": [
    {"key": "depth", "kind": "slider", "old": {"value": 4, "source": "your_view", "writer": "web:people-ng"}, "new": 2, "change": "set", "effect": "kept_no_effect_yet", "replaces": "your_view"},
    {"key": "pace", "kind": "slider", "old": null, "new": 3, "change": "set", "effect": "no_instruction", "replaces": null},
    {"key": "visuals", "kind": "slider", "old": null, "new": 5, "change": "set", "effect": "kept_no_effect_yet", "replaces": null},
    {"key": "language", "kind": "practical", "old": null, "new": [{"lang": "de-CH", "comfort": "effortless"}], "change": "set", "effect": "fixed_line", "replaces": null},
    {"key": "address_form", "kind": "practical", "old": null, "new": {"de-CH": "formal"}, "change": "set", "effect": "fixed_line", "replaces": null},
    {"key": "length", "kind": "practical", "old": null, "new": "1to3", "change": "set", "effect": "fixed_line", "replaces": null},
  ],
  "refused": [
    {"key": "focus", "code": "invalid_value", "message": "This answer is not one of the offered choices, so it was left out."},
    {"key": "formats", "code": "not_asked", "message": "The self-form does not ask which formats are the only ones allowed, so this answer was left out."},
  ],
  "warnings": [],
  "kept_no_effect_yet": ["depth", "visuals"],
  "low_information": {"flag": false, "reasons": [], "either": 1, "answered": 3, "of": 14, "seconds": 360},
  "access": {"given": false, "accepted": false, "withdraw": false, "withdraw_lenses": [], "history_rows": 0},
  "dry_run": false,
  "outcomes": {"depth": "written", "visuals": "written", "pace": "written", "length": "written", "language": "written", "address_form": "written"},
  "redacted_history": 0,
};

export const blankNewDry: SelfformDryRun = {
  "mode": "blank",
  "plan": "cd22cca7c8ce9aa02862b23e9196a6fe",
  "row_id": null,
  "response_id": "22222222222222222222222222222222",
  "lang": "en",
  "match": "new",
  "person_id": "kim-example",
  "display_name": "Kim Example",
  "created": false,
  "possible_duplicate_of": null,
  "email": {"payload": "kim@example.org", "stored": null, "verified": false, "mismatch": false},
  "needs_confirm": false,
  "changes": [
    {"key": "start_with", "kind": "slider", "old": null, "new": 3, "change": "set", "effect": "no_instruction", "replaces": null},
    {"key": "depth", "kind": "slider", "old": null, "new": 3, "change": "set", "effect": "no_instruction", "replaces": null},
    {"key": "shape", "kind": "slider", "old": null, "new": 3, "change": "set", "effect": "no_instruction", "replaces": null},
    {"key": "pace", "kind": "slider", "old": null, "new": 3, "change": "set", "effect": "no_instruction", "replaces": null},
    {"key": "numbers", "kind": "slider", "old": null, "new": 3, "change": "set", "effect": "no_instruction", "replaces": null},
    {"key": "decisions", "kind": "slider", "old": null, "new": 3, "change": "set", "effect": "no_instruction", "replaces": null},
    {"key": "vocabulary", "kind": "slider", "old": null, "new": 3, "change": "set", "effect": "no_instruction", "replaces": null},
    {"key": "focus", "kind": "slider", "old": null, "new": 3, "change": "set", "effect": "no_instruction", "replaces": null},
    {"key": "reasoning", "kind": "slider", "old": null, "new": 3, "change": "set", "effect": "no_instruction", "replaces": null},
    {"key": "altitude", "kind": "slider", "old": null, "new": 3, "change": "set", "effect": "no_instruction", "replaces": null},
    {"key": "evidence", "kind": "slider", "old": null, "new": 3, "change": "set", "effect": "no_instruction", "replaces": null},
    {"key": "language", "kind": "practical", "old": null, "new": [{"lang": "de-CH", "comfort": "effortless"}], "change": "set", "effect": "fixed_line", "replaces": null},
    {"key": "address_form", "kind": "practical", "old": null, "new": {"de-CH": "formal"}, "change": "set", "effect": "fixed_line", "replaces": null},
    {"key": "length", "kind": "practical", "old": null, "new": "1to3", "change": "set", "effect": "fixed_line", "replaces": null},
  ],
  "refused": [],
  "warnings": [],
  "kept_no_effect_yet": [],
  "low_information": {"flag": true, "reasons": ["either", "fast"], "either": 11, "answered": 11, "of": 14, "seconds": 40},
  "access": {"given": false, "accepted": false, "withdraw": false, "withdraw_lenses": [], "history_rows": 0},
  "dry_run": true,
};

export const blankEmailDry: SelfformDryRun = {
  "mode": "blank",
  "plan": "9a4e40bc3d11580bdc4766a1af232039",
  "row_id": null,
  "response_id": "33333333333333333333333333333333",
  "lang": "en",
  "match": "email_unverified",
  "person_id": "testperson-selfform",
  "display_name": "Testperson Selfform",
  "created": false,
  "possible_duplicate_of": null,
  "email": {"payload": "TestPerson@example.org", "stored": "testperson@example.org", "verified": false, "mismatch": false},
  "needs_confirm": true,
  "changes": [
    {"key": "start_with", "kind": "slider", "old": null, "new": 5, "change": "set", "effect": "kept_no_effect_yet", "replaces": null},
    {"key": "depth", "kind": "slider", "old": {"value": 2, "source": "stated", "writer": "self:sf-a1f38e9aea715c29"}, "new": 2, "change": "unchanged", "effect": "kept_no_effect_yet", "replaces": null},
    {"key": "pace", "kind": "slider", "old": {"value": 3, "source": "stated", "writer": "self:sf-a1f38e9aea715c29"}, "new": 4, "change": "set", "effect": "kept_no_effect_yet", "replaces": null},
    {"key": "language", "kind": "practical", "old": {"value": [{"lang": "de-CH", "comfort": "effortless"}], "source": "stated", "writer": "self:sf-a1f38e9aea715c29"}, "new": [{"lang": "de-CH", "comfort": "effortless"}], "change": "unchanged", "effect": "fixed_line", "replaces": null},
    {"key": "address_form", "kind": "practical", "old": {"value": {"de-CH": "formal"}, "source": "stated", "writer": "self:sf-a1f38e9aea715c29"}, "new": {"de-CH": "formal"}, "change": "unchanged", "effect": "fixed_line", "replaces": null},
    {"key": "length", "kind": "practical", "old": {"value": "1to3", "source": "stated", "writer": "self:sf-a1f38e9aea715c29"}, "new": "1to3", "change": "unchanged", "effect": "fixed_line", "replaces": null},
  ],
  "refused": [],
  "warnings": [],
  "kept_no_effect_yet": ["start_with", "depth", "pace"],
  "low_information": {"flag": false, "reasons": [], "either": 0, "answered": 3, "of": 14, "seconds": 360},
  "access": {"given": false, "accepted": false, "withdraw": false, "withdraw_lenses": [], "history_rows": 0},
  "dry_run": true,
};

export const blankEmailApply: SelfformApplied = {
  "mode": "blank",
  "plan": "9a4e40bc3d11580bdc4766a1af232039",
  "row_id": "sf-6b89f82024c588e0",
  "response_id": "33333333333333333333333333333333",
  "lang": "en",
  "match": "email_unverified",
  "person_id": "testperson-selfform",
  "display_name": "Testperson Selfform",
  "created": false,
  "possible_duplicate_of": null,
  "email": {"payload": "TestPerson@example.org", "stored": "testperson@example.org", "verified": false, "mismatch": false},
  "needs_confirm": true,
  "changes": [
    {"key": "start_with", "kind": "slider", "old": null, "new": 5, "change": "set", "effect": "kept_no_effect_yet", "replaces": null},
    {"key": "depth", "kind": "slider", "old": {"value": 2, "source": "stated", "writer": "self:sf-a1f38e9aea715c29"}, "new": 2, "change": "unchanged", "effect": "kept_no_effect_yet", "replaces": null},
    {"key": "pace", "kind": "slider", "old": {"value": 3, "source": "stated", "writer": "self:sf-a1f38e9aea715c29"}, "new": 4, "change": "set", "effect": "kept_no_effect_yet", "replaces": null},
    {"key": "language", "kind": "practical", "old": {"value": [{"lang": "de-CH", "comfort": "effortless"}], "source": "stated", "writer": "self:sf-a1f38e9aea715c29"}, "new": [{"lang": "de-CH", "comfort": "effortless"}], "change": "unchanged", "effect": "fixed_line", "replaces": null},
    {"key": "address_form", "kind": "practical", "old": {"value": {"de-CH": "formal"}, "source": "stated", "writer": "self:sf-a1f38e9aea715c29"}, "new": {"de-CH": "formal"}, "change": "unchanged", "effect": "fixed_line", "replaces": null},
    {"key": "length", "kind": "practical", "old": {"value": "1to3", "source": "stated", "writer": "self:sf-a1f38e9aea715c29"}, "new": "1to3", "change": "unchanged", "effect": "fixed_line", "replaces": null},
  ],
  "refused": [],
  "warnings": [],
  "kept_no_effect_yet": ["start_with", "depth", "pace"],
  "low_information": {"flag": false, "reasons": [], "either": 0, "answered": 3, "of": 14, "seconds": 360},
  "access": {"given": false, "accepted": false, "withdraw": false, "withdraw_lenses": [], "history_rows": 0},
  "dry_run": false,
  "outcomes": {"depth": "written", "pace": "written", "start_with": "written", "length": "written", "language": "written", "address_form": "written"},
  "redacted_history": 0,
};

/** Refusals as the server sends them: status + FastAPI body ({detail: {message, code}}). */
export const REFUSALS = {
  downloadUnreviewed409: { status: 409, body: {"detail": {"message": "The 'de' self-form has not been reviewed by anyone who speaks it, so its samples may no longer show the contrast each question measures. Reviewed right now: ['en']. Either have it reviewed (reviewed=True on the catalogue in peer/profile_v2/selfform_i18n.py), or pass allow_unreviewed=True to send it knowingly. Catalogue note: fixture catalogue", "code": "unreviewed"}} },
  personWrongPerson409: { status: 409, body: {"detail": {"message": "this file is for testperson-selfform, not someone-else", "code": "wrong_person"}} },
  personAgain409: { status: 409, body: {"detail": {"message": "self-form sf-a1f38e9aea715c29 was already imported on 2026-11-01 17:17:15", "code": "closed"}} },
  expired410: { status: 410, body: {"detail": {"message": "self-form sf-bcba12807f5763fd is expired (expires_at 2020-01-01 00:00:00); issue a new one", "code": "expired"}} },
  blankEmailNoconfirm409: { status: 409, body: {"detail": {"message": "The file's email matches testperson-selfform, but the respondent typed it (unverified). Apply again with confirm_email_match to write to that person.", "code": "confirm_required", "confirm": "email_match", "person_id": "testperson-selfform"}} },
  planChanged409: { status: 409, body: {"detail": {"message": "this file would now be imported differently from the check you reviewed; run the check again", "code": "plan_changed"}} },
} as const;
