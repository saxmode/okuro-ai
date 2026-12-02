/**
 * COMPOSE — the small pure rules (contract cc075887 §4.4–4.5, spec draft r3
 * §4). Data or pure functions only, unit-tested without a DOM.
 */

import { ApiError } from "@/lib/api";
import type { Claim, ClaimTier, ComposeCheck, ComposeResult, Recipient } from "@/lib/profile-v2-api";

export const MODE_TEXT = {
  specific: "One version per recipient, each in its own shape.",
  general: "One version for the whole group: comprehension follows the most accessible member, order is laid out neutrally.",
} as const;

export const TIER_LABEL: Record<ClaimTier, string> = { must: "Must keep", may_demote: "May drop" };

/** One recipient = a person, optionally through one of their channels. */
export function recipientKey(r: Recipient): string {
  return `${r.person_id}|${r.channel_id ?? ""}`;
}

/**
 * Toggle a recipient in or out. A person picked bare and the same person picked
 * through a channel would render twice, so the two exclude each other: a
 * channel replaces the bare person, the bare person replaces their channels.
 * Two channels of one person (two hats) may stand together.
 */
export function toggleRecipient(list: readonly Recipient[], r: Recipient): Recipient[] {
  const key = recipientKey(r);
  if (list.some((x) => recipientKey(x) === key)) return list.filter((x) => recipientKey(x) !== key);
  const kept = list.filter((x) =>
    x.person_id !== r.person_id ? true : r.channel_id ? x.channel_id != null : false,
  );
  return [...kept, r];
}

// ── The ledger step ─────────────────────────────────────────────────────────

export type LedgerState =
  | { status: "none" }
  | { status: "review"; forText: string; sourceHash: string; claims: Claim[]; partial?: boolean }
  | { status: "confirmed"; forText: string; sourceHash: string; claims: Claim[] };

/** A ledger built for other text is no ledger: it never goes out with this one. */
export function liveLedger(state: LedgerState, text: string): LedgerState {
  return state.status !== "none" && state.forText !== text ? { status: "none" } : state;
}

export function isStale(state: LedgerState, text: string): boolean {
  return state.status !== "none" && state.forText !== text;
}

export function setTier(claims: readonly Claim[], id: string, tier: ClaimTier): Claim[] {
  return claims.map((c) => (c.id === id ? { ...c, tier } : c));
}

/** Why Run is not offered yet, in words; null when it is. */
export function runBlocker(text: string, recipients: readonly Recipient[], ledger: LedgerState): string | null {
  if (!text.trim()) return "Write the text first.";
  if (recipients.length === 0) return "Pick at least one recipient.";
  if (liveLedger(ledger, text).status === "review") return "Confirm the facts, or skip the check.";
  return null;
}

// ── Results ─────────────────────────────────────────────────────────────────

/**
 * A result the owner should not send as is: a must-claim is missing, or the
 * server flagged a block (an access need failed). The text still comes back.
 */
export function isBlocked(r: Pick<ComposeResult, "flags" | "missing_must">): boolean {
  return r.missing_must.length > 0 || r.flags.some((f) => /block/i.test(f));
}

/**
 * ONE CHANNEL PER FACT (lead ruling 2026-10-29): whole-text checks are the
 * rows with no `person_id`; a member's checks come from `member_checks` only.
 * A member row that also arrives in `checks` is ignored here, so it can never
 * be counted or listed twice.
 */
export function wholeTextChecks(r: Pick<ComposeResult, "checks">): ComposeCheck[] {
  return r.checks.filter((c) => c.person_id == null);
}

/**
 * Failed checks on a result: the whole-text ones plus every member's — a
 * group text that fails one member is not "Checks pass" (measured e2e:
 * g:uncertainty failed for one member while the merged checks all passed).
 */
export function failedChecks(r: Pick<ComposeResult, "checks"> & Partial<Pick<ComposeResult, "member_checks">>): number {
  const own = wholeTextChecks(r).filter((c) => c.pass === false).length;
  const members = Object.values(r.member_checks ?? {}).reduce(
    (n, rows) => n + rows.filter((c) => c.pass === false).length,
    0,
  );
  return own + members;
}

/** X2b's flag codes in words (peer/profile_v2/checks.py). Unknown codes read as themselves. */
const FLAG_TEXT: Record<string, string> = {
  blocked: "Blocked",
  over_budget: "Over the length budget",
  numbers_dropped: "A number from the source is missing",
  new_numbers: "A number not in the source appeared",
  uncertainty_lost: "Uncertainty from the source was removed",
  framing_side_lost: "Risks or opportunities lost one side",
  ledger_partial: "Fact check partial — the model step failed, rule-based claims only",
  untagged_render: "The render carried no claim tags — fact checks are approximate",
  profile_wording_reported: "Profile wording reached the text (reported)",
  profile_wording_refused: "Refused — profile wording reached the text",
  refused: "Refused before rendering",
  render_failed: "The render failed",
  repair_rejected: "A repair was tried and came out worse — the first version is kept",
  repair_failed: "A repair was tried and failed — this is the first version",
  repair_incomplete: "Repaired, but some checks still fail",
  isolation_not_honoured: "The model did not run isolated — owner context may have reached it",
};

/** Member flags (General mode): code prefix → words around the member's name. */
const MEMBER_FLAG_TEXT: Record<string, (name: string) => string> = {
  member_unmet: (n) => `A check is not met for ${n}`,
  language_unknown: (n) => `Language unknown for ${n} — the text stays in the source language`,
  address_form_unknown: (n) => `Address form unknown for ${n} — a neutral form of address is used`,
};

export function flagText(code: string, personName: (id: string) => string = (id) => id): string {
  const sep = code.indexOf(":");
  if (sep > 0) {
    const prefix = code.slice(0, sep);
    const rest = code.slice(sep + 1);
    if (prefix === "check_failed") return `Check failed: ${rest}`;
    const member = MEMBER_FLAG_TEXT[prefix];
    if (member) return member(personName(rest));
  }
  return FLAG_TEXT[code] ?? code.replace(/_/g, " ");
}

/** The render did not produce a text to send (failed or refused). */
export function renderFailed(r: Pick<ComposeResult, "success" | "text">): boolean {
  return r.success === false || r.text == null;
}

export type CheckMatrix = {
  checkIds: string[];
  rows: { personId: string; cells: (ComposeCheck | null)[] }[];
};

/**
 * General mode's per-member matrix: members × check ids, from `member_checks`
 * ONLY (each member's own checks against the one text). No member_checks = no
 * matrix (empty), never a reconstruction from `checks`. A member a check does
 * not cover gets an empty cell, never a pass.
 */
export function checkMatrix(r: Pick<ComposeResult, "person_ids" | "member_checks">): CheckMatrix {
  const mc = r.member_checks ?? {};
  const checkIds = [...new Set(r.person_ids.flatMap((p) => (mc[p] ?? []).map((c) => c.id)))];
  return {
    checkIds,
    rows: checkIds.length
      ? r.person_ids.map((personId) => ({
          personId,
          cells: checkIds.map((id) => (mc[personId] ?? []).find((c) => c.id === id) ?? null),
        }))
      : [],
  };
}

/** The General merge in words: "Vocabulary: most accessible", layout keys apart. */
export const MERGE_RULE_TEXT: Record<string, string> = {
  most_accessible: "most accessible member",
  median: "group median",
  layout: "both blocks, neutral order",
};

/** A check's measured value against its target, as one short phrase. */
export function checkText(c: Pick<ComposeCheck, "value" | "target">): string {
  const v = (x: unknown) => (x == null ? "—" : typeof x === "number" ? String(+x.toFixed(2)) : String(x));
  return `${v(c.value)} / ${v(c.target)}`;
}

/**
 * The COMPOSE status table (X2b) in words: 400 bad input · 404 unknown person
 * or channel · 422 bad mode · 502 every render failed. A missing route answers
 * FastAPI's bare "Not Found"; an unknown recipient answers 404 with its own detail.
 */
export function composeErrorText(err: unknown): string {
  const msg = err instanceof Error && err.message ? err.message : "Request failed";
  if (err instanceof ApiError) {
    if (err.status === 501 || (err.status === 404 && err.message === "Not Found")) {
      return "COMPOSE is not available on this server yet.";
    }
    if (err.status === 404) return `A recipient was not found — ${msg}`;
    if (err.status === 502) return `Every version failed — ${msg}`;
  }
  return `Compose failed — ${msg}`;
}
