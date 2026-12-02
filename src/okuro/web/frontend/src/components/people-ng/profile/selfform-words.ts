/**
 * SELF-SERVICE FORM — the words and the small pure rules of "Ask them to fill
 * it", "Blank form" and "Import answers" (self-service form contract r2 §1,
 * critique M1, M3, M6, M9, m1). Data or pure functions only, so it is
 * unit-tested without a DOM (`selfform-words.test.ts`).
 *
 * An error the owner meets is ONE plain sentence; the raw answer stays folded
 * (lib/error-toast). The sentences for the import's known refusals — already
 * imported, expired, another person's file, too large — are spelled here,
 * once, and chosen by the refusal's `detail.code`, never by its wording.
 */

import { ApiError } from "@/lib/api";
import { errorDetail } from "@/lib/people-ng-owner-api";
import type { Scope } from "@/lib/people-ng-api";
import {
  routeMissing,
  type NoticeState,
  type PracticalKey,
  type ProfileMeta,
  type SelfformAccessView,
  type SelfformApplied,
  type SelfformEmail,
  type SelfformLanguage,
  type SelfformLimits,
  type SelfformLowInfo,
  type SelfformRefusal,
  type SelfformValueRef,
  type SelfformView,
  type SenderGap,
  type SliderMeta,
} from "@/lib/profile-v2-api";
import { PRACTICAL_LABEL, SOURCE_LABEL, practicalSummary } from "./words";

/**
 * A language's own name ("Deutsch", "Français") — the route's label, else the
 * browser's. The route falls back to the bare code until a catalogue names
 * itself, so a label equal to the code counts as none.
 */
export function languageName(l: Pick<SelfformLanguage, "code" | "label">): string {
  if (l.label && l.label !== l.code) return l.label;
  try {
    const name = new Intl.DisplayNames([l.code], { type: "language" }).of(l.code);
    return name ? name[0]!.toUpperCase() + name.slice(1) : l.code;
  } catch {
    return l.code;
  }
}


const NOT_A_FORM = "This is not a filled form. Choose the .json file the form saved, or paste the text it showed.";
/** The cap in words, from the server's own number when it gave one (review m6). */
const tooLarge = (maxBytes?: number) =>
  `This file is too large to be a form answer${maxBytes ? ` (${Math.round(maxBytes / 1024)} KB at most)` : ""}.`;
const CLOSED = "These answers were already imported. Nothing was changed.";
const expired = (days?: number) =>
  `This form has expired${days ? ` — forms can be imported for ${days} days` : ""}. Download a new one for this person and send it again.`;
/** Opened from a person, the server refuses another person's file at the check (`wrong_person`). */
const wrongPerson = (name?: string) =>
  `This file belongs to someone else${name ? `, not ${name}` : ""}. Import it from the Directory, or from that person’s Profile.`;
const UNKNOWN_FORM = "okuro does not know this form. It may come from another okuro, or it was never issued here.";
const CLOSED_OR_OTHER =
  "This file cannot be imported here: it was already imported, or it belongs to someone else. Nothing was changed.";
const CONFIRM = "This email match is not confirmed yet. Use “Apply to …” and click it a second time to confirm.";
const IDENTITY_TAKEN = "Someone with this id was just created — run the check again.";
const NO_CONSENT =
  "The file carries no valid consent to the notice, so nothing can be imported. Ask them to fill the form again and agree to it.";
const INACTIVE = "This person is archived or merged. Restore them in PEOPLE first.";

export type ParsedPayload = { ok: true; payload: Record<string, unknown> } | { ok: false; error: string };

/**
 * The returned file as the importer takes it: one JSON object, within the
 * server's byte cap when the server named it (else the server's 413 says so).
 */
export function parsePayload(text: string, maxBytes?: number): ParsedPayload {
  const trimmed = text.trim();
  if (!trimmed) return { ok: false, error: NOT_A_FORM };
  if (maxBytes && new TextEncoder().encode(trimmed).length > maxBytes) return { ok: false, error: tooLarge(maxBytes) };
  let value: unknown;
  try {
    value = JSON.parse(trimmed);
  } catch {
    return { ok: false, error: NOT_A_FORM };
  }
  if (!value || typeof value !== "object" || Array.isArray(value)) return { ok: false, error: NOT_A_FORM };
  return { ok: true, payload: value as Record<string, unknown> };
}

/**
 * The route itself is missing (an older server), not a refusal with a reason:
 * FastAPI's bare 404, or a 405 — measured on the live server before the
 * routes landed, a POST to an unknown path answers "Method Not Allowed",
 * because only the SPA's GET fallback matches it.
 */
function notMounted(e: ApiError): boolean {
  const inner = (e.details as { detail?: unknown } | null)?.detail;
  const bare = typeof inner !== "object" || inner === null;
  return (routeMissing(e) && (inner === undefined || inner === "Not Found")) || (e.status === 405 && bare);
}

/** The refusal's stable code (`detail.code`), or null. */
export function refusalCode(e: unknown): string | null {
  if (!(e instanceof ApiError)) return null;
  const code = errorDetail(e).code;
  return typeof code === "string" ? code : null;
}

const IMPORT_BY_CODE: Record<string, string> = {
  closed: CLOSED,
  already_imported: CLOSED,
  confirm_required: CONFIRM,
  too_deep: NOT_A_FORM,
  unknown_form: UNKNOWN_FORM,
  identity_taken: IDENTITY_TAKEN,
  consent: NO_CONSENT,
  inactive_person: INACTIVE,
  // `refused` (400) is a per-file reason in the server's own sentence: shown as sent.
};

/**
 * The import's known refusals as plain sentences (r2 B1, m3), or null — the
 * caller then shows the server's own sentence with the raw answer folded.
 *
 * Every refusal carries `detail = {message, code}` (F1 16fc07970) and is
 * named by its code. Four share 409 — already imported, another person's
 * file, an unconfirmed email match, an id taken between check and apply.
 * FALLBACK for a codeless (older) answer: the confirm refusal is known by its
 * `confirm` field, and any other 409 is named from WHERE it came, never from
 * its wording:
 *   no person_id sent        only "already imported" can answer 409
 *   the apply after a check  the check passed for this person, so the same
 *                            (another person's file is refused at the check)
 *   the check, for a person  either — one sentence says both
 */
export type ImportStep = {
  step: "check" | "apply";
  forPerson: boolean;
  personName?: string;
  /** The server's limits, so the sentences name its numbers (review m6). */
  limits?: Partial<SelfformLimits>;
};

export function importErrorSentence(e: unknown, at: ImportStep = { step: "check", forPerson: false }): string | null {
  if (!(e instanceof ApiError)) return null;
  if (notMounted(e)) return "Importing self-filled forms is not available on this server yet.";
  const code = refusalCode(e);
  if (code === "wrong_person") return wrongPerson(at.personName);
  if (code === "expired" || (!code && e.status === 410)) return expired(at.limits?.expires_days);
  if (code === "too_large" || (!code && e.status === 413)) return tooLarge(at.limits?.max_bytes);
  if (code && IMPORT_BY_CODE[code]) return IMPORT_BY_CODE[code];
  if (e.status === 404) return UNKNOWN_FORM;
  if (e.status === 409) {
    if (errorDetail(e).confirm === "email_match") return CONFIRM;
    if (code) return null; // a code this side does not know: the server's own sentence
    return !at.forPerson || at.step === "apply" ? CLOSED : CLOSED_OR_OTHER;
  }
  return null;
}

/**
 * Review M2 — the apply writes the plan the owner REVIEWED. When the server
 * finds it would write something else, the plan is checked again and shown:
 *   plan_changed      the reviewed plan's digest no longer matches
 *   plan_required     (400) the apply carried no plan — an older check
 *   identity_taken    the new person's id was created between check and apply
 *   confirm_required  the file now matches a stored email
 *   wrong_person      at the apply (the check passed): the person moved
 * Returns the sentence shown above the new plan, or null.
 */
const RECHECK: Record<string, string> = {
  plan_changed: "Something changed since your check, so okuro checked the file again. This is the new plan — review it, then apply.",
  identity_taken: "Someone with this id was just created, so okuro checked the file again. This is the new plan — review it, then apply.",
  confirm_required: "This file now matches a stored email, so okuro checked it again. This is the new plan — review it, then apply.",
};
RECHECK.wrong_person = RECHECK.plan_changed!;
RECHECK.plan_required = RECHECK.plan_changed!;

export function recheckReason(e: unknown): string | null {
  if (!(e instanceof ApiError)) return null;
  const code = refusalCode(e) ?? (e.status === 409 && errorDetail(e).confirm === "email_match" ? "confirm_required" : null);
  if (!code || (e.status !== 409 && code !== "plan_required")) return null;
  return RECHECK[code] ?? null;
}

/** Only these end an import: already imported, expired (and a legacy codeless 409, which named "already imported"). */
export function applyIsFinal(e: unknown): boolean {
  if (!(e instanceof ApiError)) return false;
  const code = refusalCode(e);
  if (code) return code === "closed" || code === "expired";
  if (e.status === 410) return true;
  return e.status === 409 && errorDetail(e).confirm !== "email_match";
}

const PAUSE_TAIL = "Test persons are exempt; answers that come back can still be imported.";

/**
 * Why a self-form download is paused, or null (review m9; peer.notices
 * `require_sendable`). A blank form (`scope` null) has no person, so it is
 * never exempt, and it has its own notice entry (`selfform_blank`): the
 * per-person form can be approved while the blank one is not. A test person
 * (scope synthetic) is always exempt. Unknown notices (no route, still
 * loading) pause nothing: the server's 409 stays the gate.
 */
export function selfformPause(notices: readonly NoticeState[] | undefined, scope: Scope | null): string | null {
  const key = scope === null ? "selfform_blank" : "selfform";
  const n = notices?.find((x) => x.key === key);
  if (!n || n.sendable_to_real_persons || scope === "synthetic") return null;
  return `Paused: this form's privacy notice is a ${n.reason ?? "draft"}. ${PAUSE_TAIL}`;
}

/** Where the owner adds what the dialog's defaults lack (peer.sender.owner_sender's sources). */
export const SENDER_WHERE = { identity: "Settings › Identity", hats: "People › Hats" } as const;

const and = (xs: string[]) => (xs.length < 2 ? xs.join("") : `${xs.slice(0, -1).join(", ")} and ${xs[xs.length - 1]}`);

/**
 * What okuro does not know yet for the dialog's defaults (GET /selfform/sender
 * `missing`), as ONE sentence that says where to add it — or null when
 * nothing is missing. Shown once, above the fields; the fields stay editable.
 * The full name is the profile's Name; role, company and the work email are
 * the hat's (lead ruling 2026-11-29: the email is per hat).
 */
export function senderGapSentence(missing: readonly SenderGap[] | undefined): string | null {
  const has = (g: SenderGap) => !!missing?.includes(g);
  const steps: string[] = [];
  if (has("name")) steps.push(`add your full name as your Name in ${SENDER_WHERE.identity}`);
  if (has("hat")) {
    steps.push(`add a hat with your role, company and work email in ${SENDER_WHERE.hats}`);
  } else {
    const parts = [has("role") && "a role", has("company") && "a company", has("email") && "a work email"];
    const named = parts.filter((x): x is string => !!x);
    if (named.length) steps.push(`add ${and(named)} to your hat in ${SENDER_WHERE.hats}`);
  }
  if (!steps.length) return null;
  return `For okuro to fill these fields itself: ${steps.join("; ")}. Until then, type them here.`;
}

const DOWNLOAD_BY_CODE: Record<string, string> = {
  notice_paused: `Paused: this form's privacy notice is not approved yet. ${PAUSE_TAIL}`,
  unreviewed: "This translation is not reviewed yet. Turn on “Send it anyway” to download it.",
  no_sender: "okuro has no name to put on the form as the one asking. Type it in “Sender”.",
  contact: "The form's privacy notice names a contact email. Type a valid address in “Contact email”.",
  responsible: "The “Responsible” line must be plain text — your name, role and company — of at most 200 characters.",
  inactive_person: INACTIVE,
};

/**
 * The download's known refusals (r2 M9: an unreviewed translation needs "Send
 * it anyway"), by code. Fallback for a codeless answer: a 409 is the
 * unreviewed translation (the download's only 409); a 404 with a reason is the
 * person (the only 404).
 */
export function downloadErrorSentence(e: unknown): string | null {
  if (!(e instanceof ApiError)) return null;
  if (notMounted(e)) return "The self-service form is not available on this server yet.";
  const code = refusalCode(e);
  if (code) return DOWNLOAD_BY_CODE[code] ?? null;
  if (e.status === 409) return DOWNLOAD_BY_CODE.unreviewed!;
  if (e.status === 404) return "This person is not in okuro any more.";
  return null;
}

// ── The dry-run, in words ───────────────────────────────────────────────────

/** "robin@example.test " and "Robin@Example.test" are one address. */
const normEmail = (s: string | null | undefined) => (s ?? "").trim().toLowerCase();

/** r2 M6: the stored and the typed email differ — by the server's flag, or by reading them. */
export function emailsDiffer(email: SelfformEmail | null | undefined): boolean {
  if (!email) return false;
  if (email.mismatch) return true;
  const stored = normEmail(email.stored);
  const typed = normEmail(email.payload);
  return !!stored && !!typed && stored !== typed;
}

/** The match line — who the apply writes to, and how sure that is. */
export function matchHeadline(v: Pick<SelfformView, "match" | "display_name">): string {
  const name = v.display_name || "this person";
  switch (v.match) {
    case "form":
      return `Form issued to ${name}`;
    case "new":
      return `Creates a new person: ${name}`;
    case "email_unverified":
      return `Matches ${name} by email — unverified`;
    case "possible_duplicate":
      return `Creates a new person: ${name} — possible duplicate`;
  }
}

/**
 * The warning an unverified email match carries (r2 M6) — the case that
 * matters: the address equals a stored one only because the respondent typed
 * it. Null for every other match.
 */
export function emailWarning(v: Pick<SelfformView, "match" | "display_name" | "email">): string | null {
  if (v.match !== "email_unverified") return null;
  const name = v.display_name || "this person";
  const typed = v.email?.payload?.trim() ? ` ${v.email.payload.trim()}` : " this address";
  return `The respondent typed${typed}; it matches the address stored for ${name}. Anyone can type an address, and a shared mailbox matches several people — apply only if you know this is ${name}.`;
}

/**
 * The line under the headline for a possible duplicate: the apply creates a
 * SEPARATE person — and a different email than the stored namesake's says it
 * is likely someone else.
 */
export function matchDetail(v: Pick<SelfformView, "match" | "person_id" | "possible_duplicate_of" | "email">): string | null {
  if (v.match !== "possible_duplicate") return null;
  const same = `Same name as ${v.possible_duplicate_of ?? "someone already stored"}`;
  const e = v.email;
  const differ = emailsDiffer(e)
    ? `, but a different email (${e?.stored} is stored, the form says ${e?.payload}) — likely a different person`
    : e?.payload && !e.stored
      ? "; the stored person has no email to compare"
      : "";
  return `${same}${differ}. Applying creates ${v.person_id} as a separate person, tagged possible-duplicate — merge them in PEOPLE if it is one person.`;
}

/** An unverified email match is applied only after the owner's two-step confirm (r2 M6). */
export function needsConfirm(v: Pick<SelfformView, "match" | "needs_confirm">): boolean {
  return v.needs_confirm || v.match === "email_unverified";
}

const sliderIndex = (meta: ProfileMeta | undefined) => {
  const map = new Map<string, SliderMeta>();
  for (const g of meta?.groups ?? []) for (const s of g.sliders) map.set(s.key, s);
  return map;
};

/** The non-profile keys a refusal can name. */
const FILE_KEY_LABEL: Record<string, string> = {
  "subject.email": "Email",
  access_withdraw: "Remove earlier access needs",
};

/** A key's name: the registry's slider label, the practical section's, or the file field's. */
export function keyLabel(key: string, meta: ProfileMeta | undefined): string {
  return (
    sliderIndex(meta).get(key)?.label ??
    (PRACTICAL_LABEL as Record<string, string>)[key] ??
    FILE_KEY_LABEL[key] ??
    key.replace(/[_.]/g, " ")
  );
}

/**
 * Why a key was refused, in plain words (review m8). The server writes one
 * plain sentence per code (selfform_import REFUSAL_MESSAGES) and names the
 * specifics (which rule broke) — shown as sent, never a second copy here. An
 * older server's raw `reason` is not shown: the code, or a generic line, is.
 */
export function refusalText(r: SelfformRefusal): string {
  if (r.message) return r.message;
  return r.code === "invalid_email"
    ? "The email address is not valid, so the person is imported without it."
    : "This answer could not be used, so it was left out.";
}

/**
 * A slider value in the form's own words (r2 M3: card A · B · "Either is
 * fine" → "a bit" / "clearly"): 1 = clearly left … 5 = clearly right.
 */
export function sliderText(value: unknown, s: Pick<SliderMeta, "left" | "right"> | undefined): string {
  if (typeof value !== "number") return value == null ? "—" : String(value);
  if (!s) return String(value);
  const words: Record<number, string> = {
    1: `clearly ${s.left}`,
    2: `a bit ${s.left}`,
    3: "either is fine",
    4: `a bit ${s.right}`,
    5: `clearly ${s.right}`,
  };
  return words[value] ? `${value} · ${words[value]}` : String(value);
}

/** One value of a change, for its table cell. */
export function valueText(key: string, kind: "slider" | "practical", value: unknown, meta: ProfileMeta | undefined): string {
  if (value == null) return "—";
  if (kind === "slider") return sliderText(value, sliderIndex(meta).get(key));
  return practicalSummary(key as PracticalKey, value, meta) || "—";
}

/**
 * A stored v2 value in registry words when only its key is known (an import
 * item, a proposal's `profile_key`, a conflict entry): the registry says
 * whether the key is a slider (and a slider value is a number, before the
 * registry has loaded).
 */
export function profileValueText(key: string, value: unknown, meta: ProfileMeta | undefined): string {
  const slider = typeof value === "number" || sliderIndex(meta).has(key);
  return valueText(key, slider ? "slider" : "practical", value, meta);
}

/**
 * Where the stored value came from. `stated` alone does not say who stated it
 * (the owner's configurator writes it too — memory 732f9240); a `self:` writer
 * is the person's own form.
 */
export function sourceText(ref: SelfformValueRef | null): string {
  if (!ref) return "";
  const source = SOURCE_LABEL[ref.source] ?? ref.source;
  return ref.writer?.startsWith("self:") ? `${source}, self-filled` : source;
}

/** r2 M3 low information, as the sentences the warning shows. */
export function lowInfoLines(low: SelfformLowInfo | null | undefined): string[] {
  if (!low?.flag) return [];
  const out = low.reasons.map((r) => {
    if (r === "either") return `${low.either} of ${low.of} questions answered “Either is fine”.`;
    if (r === "fast" && low.seconds != null) return `Filled in ${low.seconds} seconds.`;
    return null;
  });
  const lines = out.filter((l): l is string => !!l);
  return lines.length ? lines : ["Few real choices in these answers."];
}

/** What happens to access needs (r2 M5, M6). */
export function accessText(a: SelfformAccessView | null | undefined): string | null {
  if (!a) return null;
  if (a.withdraw) {
    const rows = a.history_rows ? `, and ${a.history_rows} old value${a.history_rows === 1 ? "" : "s"} in the history redacted` : "";
    return `Access needs: they ask to remove the ones given before — applying clears them${rows}.`;
  }
  if (a.accepted) return "Access needs: given with their own consent — written as they stated them.";
  if (a.given) return "Access needs: given, but not written — see Refused.";
  return "Access needs: none given.";
}

/** "3 changes, 1 refused" — what the live region says after a check. */
export function changeCount(v: Pick<SelfformView, "changes" | "refused">): string {
  const n = v.changes.length;
  const parts = [`${n} change${n === 1 ? "" : "s"}`];
  if (v.refused.length) parts.push(`${v.refused.length} refused`);
  return parts.join(", ");
}

/** The result line after an apply, counted from what the store did. */
export function appliedText(r: SelfformApplied): string {
  const outcomes = Object.values(r.outcomes ?? {});
  const written = outcomes.filter((o) => o === "written").length;
  const parts = [`${written} value${written === 1 ? "" : "s"} written`];
  const unchanged = outcomes.filter((o) => o === "unchanged").length;
  if (unchanged) parts.push(`${unchanged} unchanged`);
  if (r.refused.length) parts.push(`${r.refused.length} refused`);
  if (r.kept_no_effect_yet.length) parts.push(`${r.kept_no_effect_yet.length} kept, no effect yet`);
  if (r.outcomes?.access_needs === "cleared" || r.redacted_history) parts.push("access needs removed");
  return `${r.created ? "Created" : "Updated"} ${r.display_name}: ${parts.join(" · ")}.`;
}
