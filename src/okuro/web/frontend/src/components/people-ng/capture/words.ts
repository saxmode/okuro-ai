/**
 * CAPTURE — the words and the small pure rules of the three capture surfaces
 * (activity composer, survey about a person, proposal review). Data and pure
 * functions only, unit-tested without a DOM (`words.test.ts`). A sentence the
 * owner reads is spelled here once.
 */

import type {
  Activity,
  ActivityInput,
  ActivityKind,
  CaptureConflictCode,
  CaptureErrorCode,
  CollectedFrom,
  ComposerKind,
  Import,
  ImportRefusalReason,
  NameAddRelation,
  NameCandidate,
  NameCandidates,
  ImportWithdrawn,
  Recheck,
  SliderAnswer,
  SurveyMode,
  SurveySession,
  SurveySource,
} from "@/lib/people-ng-capture-api";
import { ApiError } from "@/lib/api";
import { parseApiDate, UNKNOWN_TIME } from "@/lib/format";
import { errorDetail, ownerErrorCode, type LegacySourceCounts, type Origin, type SourceRemoved } from "@/lib/people-ng-owner-api";
import type { ProfileMeta } from "@/lib/profile-v2-api";
import { sentenceDate } from "../person/dates";
import { keyLabel } from "../profile/selfform-words";
import { SOURCE_LABEL } from "../profile/words";

// ── Activity ────────────────────────────────────────────────────────────────

export const KIND_LABEL: Record<ActivityKind, string> = {
  note: "Note",
  met: "Met",
  followup: "Follow-up",
  pin: "Pinned quote",
};

/** The text box's prompt per kind; the person's name, never a pronoun. */
export function composerPrompt(kind: ComposerKind, name: string): string {
  if (kind === "met") return `What happened when you met ${name}?`;
  if (kind === "followup") return `What to follow up on with ${name}?`;
  return `What do you want to remember about ${name}?`;
}

/** The date field's label per kind: when it happened, when it is due; a note is dated now. */
export function dateLabel(kind: ComposerKind): string | null {
  if (kind === "met") return "When";
  if (kind === "followup") return "Due";
  return null;
}

/** Today as the date input holds it ("YYYY-MM-DD"), in the owner's local calendar. */
export function todayInput(now: Date = new Date()): string {
  const m = String(now.getMonth() + 1).padStart(2, "0");
  const d = String(now.getDate()).padStart(2, "0");
  return `${now.getFullYear()}-${m}-${d}`;
}

export type ComposerDraft = { kind: ComposerKind; text: string; date: string };

export function emptyDraft(kind: ComposerKind = "note", now: Date = new Date()): ComposerDraft {
  return { kind, text: "", date: todayInput(now) };
}

/**
 * The POST body for a draft: the text trimmed; a meeting dated by `at`, a
 * follow-up by `due_at` (the server refuses `due_at` on anything else); a note
 * carries no date — the server stamps it now.
 */
export function activityPayload(draft: ComposerDraft): ActivityInput {
  const text = draft.text.trim();
  if (draft.kind === "met") return { kind: "met", text, ...(draft.date ? { at: draft.date } : {}) };
  if (draft.kind === "followup") return { kind: "followup", text, ...(draft.date ? { due_at: draft.date } : {}) };
  return { kind: "note", text };
}

/** Why Save is off, in words; null when the draft can be saved. */
export function draftProblem(draft: ComposerDraft, maxChars: number | null | undefined): string | null {
  const n = draft.text.trim().length;
  if (n === 0) return "Write something first.";
  if (maxChars && n > maxChars) return `Too long — ${n} of ${maxChars} characters.`;
  if (draft.kind === "followup" && !draft.date) return "Pick a due date.";
  return null;
}

/**
 * THE N1 LINE, said where the owner types (owner ruling 7a1913fd). Activity
 * has no render reader at all (frozen shapes §3), whatever the person's scope.
 */
export function activityUseLine(name: string): string {
  return `Kept for you. okuro does not use it when it writes to ${name}.`;
}

/**
 * A follow-up is done by its OWN `done_at`. Its todo is shared with the
 * person's other open follow-ups, so the todo's state says nothing about
 * this row.
 */
export function followupDone(a: Pick<Activity, "kind" | "done_at">): boolean {
  return a.kind === "followup" && !!a.done_at;
}

// ── Survey about a person ───────────────────────────────────────────────────

/**
 * THE MODE WORD — what a session about a person is called, the one source on
 * this side: the dialog's title, the header's actions, the resume line, the
 * item's status and the kept-yours note ("Interview: …"). The person's
 * timeline gets it from the server (person360: "interview about them").
 */
export const MODE_WORD = { survey: "Survey", interview: "Interview" } as const satisfies Record<SurveyMode, string>;

/** "Interview about Avery" — what the dialog and the header call it. */
export function modeTitle(mode: SurveyMode, name: string): string {
  return `${MODE_WORD[mode]} about ${name}`;
}

/** The owner's two sources (r3 §3.1); "They told me" is not one of them (R3-D10). */
export const SURVEY_SOURCE_LABEL: Record<SurveySource, string> = {
  your_view: "My impression",
  observed: "I've seen it",
};

/** What each source means, in a few words — the interview start card's description. */
export const SURVEY_SOURCE_HINT: Record<SurveySource, string> = {
  your_view: "Your sense of how they are",
  observed: "You saw it in what they did or wrote",
};

/** The start question of both modes: how the answers are saved. */
export const SAVE_ANSWERS_AS = "Save my answers as";
/** …and that it is not final: the per-item "Saved as" changes one answer. */
export const SOURCE_PER_ITEM = "You can change it for a single question.";

/** The interview start step's status: how many questions are planned. */
export function questionsText(n: number): string {
  return `${n} ${n === 1 ? "question" : "questions"}`;
}

/**
 * THE N1 LINE for survey answers: the server says per session whether answers
 * about this person are held out of what okuro writes (`held_out`, N1 = B).
 */
export function surveyUseLine(session: Pick<SurveySession, "held_out" | "display_name">): string {
  return session.held_out
    ? `Kept for your record. okuro does not use these answers when it writes to ${session.display_name} until the legal check is done.`
    : `okuro uses these answers when it writes to ${session.display_name}.`;
}

export type CardPick = "low" | "high" | "either";
export type Strength = "clearly" | "a_bit";

export const STRENGTH_LABEL: Record<Strength, string> = { clearly: "Clearly", a_bit: "A bit" };
export const EITHER_LABEL = "Either works";
export const NOT_SURE_LABEL = "Not sure";

/** A language tag as a name ("de-CH" → "Swiss High German"), the tag itself when the browser has none. */
export function langName(tag: string): string {
  try {
    const name = new Intl.DisplayNames(["en"], { type: "language" }).of(tag);
    return name && name !== tag ? name : tag;
  } catch {
    return tag;
  }
}

/**
 * The address-form rows: one per known language whose primary tag has a
 * formal/informal distinction (the self-form page's rule: "de-CH" and "de"
 * share one row, the first tag wins).
 */
export function addressLanguages(
  languages: readonly string[],
  words: Record<string, Record<string, string>>,
): { tag: string; words: Record<string, string> }[] {
  const out: { tag: string; words: Record<string, string> }[] = [];
  const seen = new Set<string>();
  for (const tag of languages) {
    const primary = tag.split("-")[0]!.toLowerCase();
    if (words[primary] && !seen.has(primary)) {
      seen.add(primary);
      out.push({ tag, words: words[primary]! });
    }
  }
  return out;
}

/** The formats answer: preferred in the order picked, never; null when nothing is said. */
export function formatsAnswer<F extends string>(preferred: F[], never: F[]): { preferred: F[]; never: F[] } | null {
  return preferred.length || never.length ? { preferred, never } : null;
}

/** The answer token for a card and how much (frozen shapes §5.4). */
export function sliderAnswer(pick: CardPick, strength: Strength | null): SliderAnswer | null {
  if (pick === "either") return "either";
  return strength ? (`${pick}.${strength}` as SliderAnswer) : null;
}

/** A token back into a card and how much — to show an earlier answer again. */
export function answerParts(token: SliderAnswer | null | undefined): { pick: CardPick | null; strength: Strength | null } {
  if (!token || token === "not_sure") return { pick: null, strength: null };
  if (token === "either") return { pick: "either", strength: null };
  const [pick, strength] = token.split(".") as [CardPick, Strength];
  return { pick, strength };
}

/**
 * The 1–5 value a token writes (the self-form's SCALE: a card clearly = its
 * pole, a bit = one step in, either = the middle). Used only to put the
 * owner's answer into words next to a stronger stored value.
 */
export function tokenValue(token: SliderAnswer): number | null {
  const scale: Record<SliderAnswer, number | null> = {
    "low.clearly": 1,
    "low.a_bit": 2,
    either: 3,
    "high.a_bit": 4,
    "high.clearly": 5,
    not_sure: null,
  };
  return scale[token];
}

export function progressText(answered: number, total: number): string {
  if (total <= 0) return "";
  return `${Math.min(answered, total)} of ${total} answered`;
}

/** The finish summary in one sentence. */
export function finishLine(r: { written: number; confirmed?: number; not_sure: number; outranked: number }): string {
  const parts = [`${r.written} saved`];
  if (r.confirmed) parts.push(`${r.confirmed} still true`);
  if (r.not_sure) parts.push(`${r.not_sure} not sure`);
  if (r.outranked) parts.push(`${r.outranked} kept as recorded`);
  return `${parts.join(" · ")}.`;
}

// ── Interview (plan c5cd5218) ───────────────────────────────────────────────

/** The three answers to a re-check item, in simple words (plan U3, U5). */
export const STILL_TRUE_LABEL = "Still true";
export const CHANGED_LABEL = "Changed";


/** The re-check item's question — description under its cards; the topic is the status above. */
export const RECHECK_QUESTION = "Is this still right?";

/** What each re-check card does, in a few words (description inside the card). */
export const STILL_TRUE_HINT = "Keep this answer";
export const CHANGED_HINT = "Answer it again";

/** What the owner said before, and when they last said it (Still true) or set it. */
export function recheckSaidLine(r: { confirmed_at: string | null }): string {
  return r.confirmed_at ? "You last said it is still true" : "You said it";
}

/** The header action's answer when the interview has nothing to ask (plan U4). */
export function nothingToAskText(name: string): string {
  return `Nothing to ask right now about ${name}. Every answer is set, and you said it is true in the last 3 months.`;
}

/** A "Still true" whose value changed since the interview started (409 value_changed). */
export const VALUE_CHANGED_TEXT = "This changed since the interview started. Answer it again below.";

// ── The item's layout (owner UX rule 9443a492): status · options · description ──

/** A gap's status: the topic has no value yet. */
export const NO_ANSWER_YET = "No answer yet";

/** The status of a re-check whose value changed since the interview started (409 value_changed). */
export const VALUE_CHANGED_STATUS = "Changed since the interview started";

/** The status of an item answered earlier in this session (shown again by Back). */
export function answeredHereText(mode: SurveyMode): string {
  return `Answered in this ${MODE_WORD[mode].toLowerCase()}`;
}

/**
 * A re-check's status: what is known now, and since when it holds — its last
 * "Still true", else its last write ("Leans to one idea at a time · since 12
 * June 2026").
 */
export function recheckStatus(valueText: string, r: Pick<Recheck, "confirmed_at" | "set_at">): string {
  const when = sentenceDate(r.confirmed_at ?? r.set_at);
  return when === UNKNOWN_TIME ? valueText : `${valueText} · since ${when}`;
}

/** A slider's second tap: how far towards the picked card. */
export const HOW_MUCH = "How much?";
/** The one button of a multi-select item. */
export const DONE_LABEL = "Done";
/** The small per-item source control in the description. */
export const SAVED_AS = "Saved as";
/** A tap's write, on the tapped card and in the live region: in flight, then the short beat before the next item (B1, m1). */
export const SAVING_LABEL = "Saving…";
export const SAVED_LABEL = "Saved";
/** A one-tap card that holds the earlier answer (Back): its description for a screen reader — the card is no toggle (m2). */
export const YOUR_ANSWER = "Your answer";
export const BACK_LABEL = "Back";

/** The formats item's two groups of toggle cards; a format in neither is "fine". */
export const FORMAT_GROUP_LABEL: Record<"preferred" | "never", string> = { preferred: "Preferred", never: "Never" };

/** The languages item: the picked ones, ranked. */
export const LANGUAGES_RANKED = "Their languages, best first";

/** Help lines of the multi-select items — description, below the options. */
export const ITEM_HINT: Partial<Record<string, string>> = {
  formats: "Tap the formats they prefer, in order, and the ones they never want. The others count as fine.",
  address_form: "Only the languages they use; leave the others.",
  language: "Tap their languages, best first, then how easy each one is.",
};

/** The done line about the survey todo: an interview leaves it open while a basic answer is missing. */
export function todoLine(name: string, closed: boolean, mode: "survey" | "interview"): string | null {
  if (closed) return `The survey todo for ${name} is closed.`;
  return mode === "interview" ? `The survey todo for ${name} stays open: some basic answers are still missing.` : null;
}

// ── Proposals ───────────────────────────────────────────────────────────────

/** A proposed or stored value as plain text — agent-written, so never markup. */
export function plainValue(value: unknown): string {
  if (value == null || value === "") return "—";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  if (Array.isArray(value)) return value.map(plainValue).join(", ");
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

/**
 * Where a proposal came from: a link only for an http(s) URL (an agent wrote
 * the ref, so `javascript:` and friends stay text), shown as its host.
 */
export function sourceLink(ref: string | null | undefined): { href: string | null; text: string } {
  if (!ref) return { href: null, text: "no source given" };
  try {
    const url = new URL(ref);
    if (url.protocol === "http:" || url.protocol === "https:") return { href: url.href, text: url.host };
  } catch {
    /* not a URL: shown as text */
  }
  return { href: null, text: ref };
}

// ── Ledger fields in words (review 143d9518 n3) ─────────────────────────────

/**
 * The ledger FACTS an import or an agent may propose (sources._FACT_KEYS
 * cognitive) in words. A fact is never looked up in the v2 profile registry,
 * where it has no entry and would read as its raw key ("function").
 */
export const FACT_LABEL: Record<string, string> = {
  profession: "Profession",
  function: "Function",
  seniority: "Seniority",
};

/**
 * Any field a refusal or a ledger row names, in words: a `cognitive.<fact>`
 * by FACT_LABEL; a v2 key (bare, or behind a bucket) by the registry's or
 * the practical section's label.
 */
export function fieldPathLabel(path: string, meta: ProfileMeta | undefined): string {
  const dot = path.indexOf(".");
  const bucket = dot < 0 ? null : path.slice(0, dot);
  const key = dot < 0 ? path : path.slice(dot + 1);
  if (bucket === "cognitive" && FACT_LABEL[key]) return FACT_LABEL[key];
  return keyLabel(key, meta);
}

/** "<what failed> — <why>": the one shape of a refused write's toast. */
export function notDone(what: string, why: string): string {
  return `${what} — ${why}`;
}

/** The To-confirm card's own words. */
export const PROPOSAL_WORDS = {
  title: "To confirm",
  loading: "Loading what to confirm…",
  what: "the proposals",
  now: "Now",
  accept: "Accept",
  reject: "Reject",
  rejectArmed: (count: number) => (count > 1 ? `Reject all ${count} — click again` : "Reject — click again"),
  accepted: (label: string) => `Accepted — ${label} updated`,
  rejected: (label: string) => `Rejected — ${label}`,
  notDecided: "Not decided",
  decidedElsewhere: "Already decided elsewhere — the list is refreshed.",
} as const;

/** "seen 3 times" for a cluster; nothing for a single proposal. */
export function seenText(count: number): string | null {
  return count > 1 ? `seen ${count} times` : null;
}

/** The card's one line under its title: who suggested what waits. */
export function proposalIntro(fromAgents: boolean, fromImports: boolean): string {
  const who =
    fromAgents && fromImports
      ? "Suggested by agents and read from what you imported."
      : fromImports
        ? "Read from what you imported."
        : "Suggested by agents.";
  return `${who} Nothing changes until you accept.`;
}

/** Accept on a value that was stored already: said plainly (outcome `unchanged`). */
export function unchangedText(label: string): string {
  return `Already stored — ${label} is unchanged.`;
}

// ── Capture conflicts (owner decision ed15516e) ─────────────────────────────

/** Which capture tool's value meets the stored one — the conflict line names it. */
export type CaptureTool = "Import" | (typeof MODE_WORD)[SurveyMode];

/** The button that sends `replace: true`, and nothing else does. */
export const REPLACE_YOURS = "Replace yours";

/** The lead of a kept value nobody here set: "Kept: from your survey (observed)". */
export const KEPT_FROM = "Kept: from";

/**
 * The line's lead, from the SERVER's origin of the stored value
 * (`existing_origin`): "Yours" for a value the owner set, "Kept" for any value
 * that stays. Two values are lifted like the owner's (owner_value_exists) but
 * are not called yours: a stored fact no ledger row explains (origin
 * "unknown", backend r4 §3.5): "Stored value (source unknown)"; a trait from
 * an import the owner accepted, under a survey or interview answer (origin
 * "import", decision 92eeb79f): "From your import".
 */
export function conflictLead(code: CaptureConflictCode | undefined, origin?: Origin | null): string {
  if (code !== "owner_value_exists") return "Kept";
  if (origin === "unknown") return "Stored value (source unknown)";
  if (origin === "import") return "From your import";
  return "Yours";
}

/** True for a stored value that Replace lifts but that is not called yours (origin unknown or import). */
function notCalledYours(origin?: Origin | null): boolean {
  return origin === "unknown" || origin === "import";
}

/** The replace button's words: "Replace yours", or "Replace" over a value not called yours. */
export function replaceText(origin?: Origin | null): string {
  return notCalledYours(origin) ? "Replace" : REPLACE_YOURS;
}

/** The link of a kept value (review m2, lead ruling A): where the owner changes it by hand. */
export const EDIT_IN_PROFILE = "Edit it in Profile";

/**
 * Who holds a value a capture tool could not replace, from the SERVER's origin
 * and source: "your survey (observed)" — the line "Kept: from your survey
 * (observed)". Never re-derived from a writer string here.
 */
export function keptFromText(origin: Origin | null | undefined, source: string | null | undefined): string {
  const who =
    origin === "about"
      ? "your survey"
      : origin === "agent"
        ? "an agent"
        : origin === "import"
          ? "an earlier import"
          : origin === "owner" || origin === "migrated"
            ? "you"
            : origin === "self"
              ? "them"
              : "an older record";
  const how = source ? ((SOURCE_LABEL as Record<string, string>)[source] ?? source) : null;
  return how ? `${who} (${how})` : who;
}

/** The line's end: the question, or why the stored value stays. */
export function conflictTail(code: CaptureConflictCode | undefined, origin?: Origin | null): string {
  if (code === "owner_value_exists") return notCalledYours(origin) ? "Replace?" : "Replace yours?";
  if (code === "person_authored") return "They wrote it themselves, so it is never replaced here.";
  return "The stored value stays; change it on the Profile tab.";
}

// ── Import of notes or a file (W2b) ─────────────────────────────────────────

export const IMPORT_WORDS = {
  open: "Import notes or a file",
  description: (name: string) =>
    `Your own notes about ${name}, or something ${name} wrote and sent you. The local model reads it and you pick what goes to To confirm; nothing changes until you accept it there.`,
  fromLabel: "Where it came from",
  /** An attestation, not a check (owner decision 87f6c559 (1)). */
  fromHint: "your statement — okuro stores it and does not check it",
  pickFrom: "Say where it came from first.",
  chooseFile: "Choose file",
  fileTypes: ".eml, .pdf, .txt or .md — up to 10 MB",
  notesLabel: "Notes",
  notesHint: "or paste the text they sent",
  appliesTo: "Applies to",
  check: "Check",
  /** The honest wait (a cold local model took 289 s, measured): minutes, not seconds. */
  checking: "Reading on the local model. The first read after a pause can take a few minutes.",
  elapsed: "Waiting",
  stop: "Stop reading",
  /**
   * The truth after Stop (review 143d9518 m1): the browser stops waiting, the
   * server's dry run does not — the local model may still read, and a draft
   * with quotes sits in the server's memory until it expires.
   */
  stopped:
    "Stopped waiting. The local model may still finish in the background; nothing is written, and the draft expires in 15 minutes.",
  fileInput: "File to import",
  whatWasRead: "What was read",
  notChecked: "Not checked",
  notSent: "Not sent",
  itemsLabel: "Items to propose",
  noneTicked: "None is ticked: tick only what is right.",
  quote: "Quote",
  now: "Now",
  notSet: "not set",
  refusedHeading: "Not proposed",
  nothingFound: "The model found nothing it could back with a quote. There is nothing to send.",
  send: "Send to To confirm",
  back: "Back",
  cancel: "Cancel",
  done: "Done",
} as const;

/** What the owner attested, in their words (the server's attestation sentence is shown beside it). */
export const COLLECTED_FROM_LABEL: Record<CollectedFrom, string> = {
  person: "They wrote and sent it",
  owner: "My own notes",
};

/** Why an item was not proposed, in plain words. */
export const IMPORT_REFUSAL_LABEL: Record<ImportRefusalReason, string> = {
  not_importable: "okuro does not take this from an import",
  invalid_value: "not a value okuro can keep",
  no_quote: "no quote in the text backs it",
  short_quote: "its quote is too short to say it",
  sensitive_quote: "its quote touches health, disability or religion, which okuro never reads from an import",
  sensitive_value: "the value touches health, disability or religion, which okuro never keeps from an import",
  reused_quote: "one sentence was read into more than two settings",
};

/**
 * 409 check_in_progress (one running check per person; `started_at`): the
 * earlier read still runs. The server holds one per PERSON, so the sentence
 * says "for this person", not "this material" — pasted text may differ.
 */
export function checkInProgressText(startedAt: unknown, now: number = Date.now()): string {
  const t = typeof startedAt === "string" ? parseApiDate(startedAt).getTime() : NaN;
  const since = Number.isNaN(t) ? "" : ` (started ${elapsedText(now - t)} ago)`;
  return `An earlier read for this person is still running${since}. Wait for it, or try again in a few minutes.`;
}

/** `local_model_busy` (backend: the gateway serves another task), chosen by code before 503/504. */
export const LOCAL_MODEL_BUSY = "The local model is busy with another task. Nothing was read; try again in a few minutes.";

/** The owner stopped waiting (the check's fetch was aborted): not an error. */
export function isAborted(e: unknown): boolean {
  return typeof e === "object" && e !== null && (e as { name?: unknown }).name === "AbortError";
}

/** The time waited so far, "m:ss". */
export function elapsedText(ms: number): string {
  const s = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

/** What the check found, in one line. */
export function foundText(items: number, from: string | null): string {
  const what = from ? `in ${from}` : "in your notes";
  return items === 0 ? `Nothing found ${what}.` : `${items} item${items === 1 ? "" : "s"} found ${what}.`;
}

export function truncatedText(chars: number): string {
  return `Only the first ${chars.toLocaleString("en")} characters were read.`;
}

/** The send button: how many go. */
export function sendLabel(n: number): string {
  return n === 0 ? IMPORT_WORDS.send : `Send ${n} to To confirm`;
}

/** After the send: where they went, and what was not sent again. */
export function sentText(sent: number, skipped: number): string {
  const s = `Sent ${sent} to To confirm on the Read tab. Nothing changes until you accept ${sent === 1 ? "it" : "them"} there.`;
  return skipped ? `${s} ${skipped} you rejected before ${skipped === 1 ? "was" : "were"} not sent again.` : s;
}

/**
 * A refused check or send in one plain sentence, chosen by its code: the
 * local model being down says nothing was sent anywhere; an expired check
 * says to check again. Anything else is the server's own sentence (a web
 * address refused, a file type, the size); null when it sent none.
 */
export function importErrorSentence(e: unknown, now: number = Date.now()): string | null {
  const code = ownerErrorCode(e);
  // okuro's own conflict, never "the model is down": one running check per
  // person, and the browser may have stopped waiting for it (Stop reading).
  if (code === "check_in_progress") return checkInProgressText(errorDetail(e).started_at, now);
  // The gateway is busy with another task (any caller): not down, and not this person's own check.
  if (code === "local_model_busy") return LOCAL_MODEL_BUSY;
  // 503 (down, or the server stopped waiting) and a gateway timeout say the same: local only, nothing read.
  if (code === "local_model_unavailable" || (e instanceof ApiError && e.status === 504)) {
    return "The local model did not answer (it is down or took too long), so nothing was read. Your text was not sent anywhere. Try again in a while.";
  }
  if (code === "draft_expired") return "This check expired (it is kept 15 minutes). Go back and check again.";
  const message = errorDetail(e).message;
  return typeof message === "string" && message ? message : null;
}

// ── Older profile sources (W2b, owner decision ed15516e (2)) ────────────────

/** A ledger source type in words; an unknown one as itself. */
const SOURCE_TYPE_LABEL: Record<string, string> = {
  questionnaire: "their old survey",
  negotiated: "blind check",
  manual: "an edit on the old page",
  owner: "your record",
  preset: "role preset",
  eml: "e-mail",
  pdf: "PDF",
  notes: "notes",
  web: "web page",
  url: "web page",
  inferred: "inferred",
};

export function sourceTypeLabel(t: string): string {
  return SOURCE_TYPE_LABEL[t] ?? t;
}

/**
 * A replace over a stored fact no ledger row explained first records that
 * value as the owner's, ref `backfill:replaced-by:<id>` (backend r4 §3.5): said
 * in words, not as the raw ref.
 */
export const BACKFILL_REF_TEXT = "your earlier value, kept when an import replaced it";
export function isBackfillRef(ref: string | null | undefined): boolean {
  return !!ref && ref.startsWith("backfill:replaced-by:");
}

export const OLDER_SOURCES = {
  title: "Older profile sources",
  /** Co-presence labels (the manual's, word for word). */
  coRemove: "Remove an older source",
  coWithdraw: "Withdraw an import",
  loading: "Loading sources and imports…",
  what: "the sources and imports",
  notRemoved: "Not removed",
  notUndone: "Not undone",
  notWithdrawn: "Not withdrawn",
  intro: "What the retired People page stored about them, one line per source.",
  /** What Remove reverts — visible before the first click, not only in the armed label. */
  removeHelp:
    "Remove deletes a source and reverts the fields it set: each goes back to what an older source says, or is cleared when none is left. Its suggestions still waiting in To confirm go too. The Profile tab is not changed.",
  remove: "Remove",
  empty: "None.",
} as const;

export function removeArmedLabel(fields: number): string {
  return `Remove and revert ${fields} field${fields === 1 ? "" : "s"} — click again`;
}

// ── Imports: the list, Withdraw, and the undo of what was accepted (W2b follow-up) ──

/**
 * An import by its file; pasted notes have none; a WITHDRAWN import keeps no
 * name at all (minimised: no file name, hash or quotes) — "an earlier import".
 */
export function importName(imp: Pick<Import, "filename" | "status">): string {
  if (imp.status === "withdrawn") return "an earlier import";
  return imp.filename || "pasted notes";
}

export const IMPORTS_WORDS = {
  title: "Imports",
  intro: "What you imported about them, newest first. Each item waits in To confirm until you accept or reject it.",
  withdraw: "Withdraw",
  /** Exactly what Withdraw does (DELETE /owner/imports/{id}, person_imports.delete_import). */
  withdrawHelp:
    "Withdraw takes the import's pending items out of To confirm and drops its file name and quotes. What you accepted stays, and so does the import here, marked withdrawn, while anything of it is left to undo — “Undo what you accepted from this import” takes it back. What you rejected stays rejected, so it is never proposed again.",
  /** A withdrawn row's purge (DELETE on a withdrawn import, backend r7). */
  deleteRecord: "Delete this import record",
  /** The confirm, in the contract's words (backend r7 §3.4). */
  deleteArmed: "Delete this import for good? What you accepted stays; you can no longer undo it. Click again",
  deleteHelp:
    "Delete this import record removes what is left of a withdrawn import for good. What you accepted from it stays as it is; you can no longer undo it.",
  deleted: "Import record deleted — the values you accepted from it stay.",
  /** 409 already_withdrawn on a Withdraw: someone else withdrew it; the list is read again, nothing purged. */
  alreadyWithdrawn: "Already withdrawn elsewhere — reloaded.",
  /** An answer without a known outcome: say only what is sure. */
  doneReloaded: "Done — the list is reloaded.",
  notDeleted: "Not deleted",
  coDelete: "Delete this import record",
} as const;

/**
 * The refusals of DELETE /owner/imports/{id} — exactly the `errors` of the
 * shared pin tests/contracts/people_imports_delete.json — and what the owner
 * reads. `text: null` = the server's own sentence, under "Not withdrawn — …".
 */
export const IMPORT_DROP_REFUSALS = {
  /** Withdrawn by someone else meanwhile: said, the list read again — never purged on the owner's behalf. */
  already_withdrawn: { status: 409, text: IMPORTS_WORDS.alreadyWithdrawn, reload: true },
  /** A non-strict body. Never sent by this client (Withdraw: no body; Delete record: `?purge=1`). */
  invalid_body: { status: 400, text: null, reload: false },
} as const satisfies Partial<Record<CaptureErrorCode, { status: number; text: string | null; reload: boolean }>>;

/** The pinned refusal a DELETE /owner/imports/{id} answered, or null. */
export function importDropRefusal(code: string | null): (typeof IMPORT_DROP_REFUSALS)[keyof typeof IMPORT_DROP_REFUSALS] | null {
  return code !== null && Object.hasOwn(IMPORT_DROP_REFUSALS, code)
    ? IMPORT_DROP_REFUSALS[code as keyof typeof IMPORT_DROP_REFUSALS]
    : null;
}

/** A withdrawn import's line: what it still holds. */
export function withdrawnLine(accepted: number): string {
  return `withdrawn · ${accepted} accepted kept`;
}

/**
 * "4 proposed · 1 accepted · 2 pending"; undone, rejected and withdrawn only
 * when there are any. An undone item is counted as undone, never accepted
 * (the server's state).
 */
export function importCountsText(imp: Pick<Import, "items" | "counts">): string {
  const c = imp.counts;
  const parts = [`${imp.items.length} proposed`, `${c.accepted} accepted`, `${c.pending} pending`];
  if (c.undone) parts.push(`${c.undone} undone`);
  if (c.rejected) parts.push(`${c.rejected} rejected`);
  if (c.withdrawn) parts.push(`${c.withdrawn} withdrawn`);
  return parts.join(" · ");
}

export function withdrawArmedLabel(pending: number, accepted: number): string {
  return `Withdraw: take back ${pending} pending, keep ${accepted} accepted — click again`;
}

/** The toast of a Withdraw or a Delete-record, from what the SERVER did (`outcome`), never a local guess. */
export function droppedText(r: Pick<ImportWithdrawn, "outcome"> & Partial<ImportWithdrawn>): string {
  const head = `Withdrawn — ${r.proposals_withdrawn ?? 0} pending taken back`;
  switch (r.outcome) {
    case "withdrawn":
      return `${head}; ${r.kept?.accepted ?? 0} accepted kept, and Undo stays available.`;
    case "deleted_nothing_left":
      return `${head}; nothing accepted was left, so the import is deleted.`;
    case "purged":
      return IMPORTS_WORDS.deleted;
    default:
      return IMPORTS_WORDS.doneReloaded;
  }
}

/**
 * The COMPLETE undo of an import (lead ruling after review n3): DELETE
 * /api/people/{id}/sources on its `imp:` group reverts the accepted facts and
 * clears the preferences still governed by that import; what was changed
 * since, and the pending items, stay.
 */
export const IMPORT_UNDO = {
  label: "Undo what you accepted from this import",
  help: "Undo what you accepted from this import: facts and preferences go back to what they were before. Values changed since then stay; pending items stay.",
  nothingLeft: "Nothing left to undo — every value from this import was changed since.",
  /** 410 import_purged when the server sends no sentence of its own (it does: this is its wording). */
  purged: "This import was deleted for good, so its undo ended. Edit the value in Profile.",
} as const;

/**
 * The refusals of DELETE /api/people/{id}/sources that OlderSources reads —
 * exactly the `errors` and `nothing_to_remove` of the shared pin
 * tests/contracts/people_sources_delete.json.
 */
export const SOURCE_REMOVE_REFUSALS = { import_purged: 410 } as const;
export const IMPORT_PURGED: keyof typeof SOURCE_REMOVE_REFUSALS = "import_purged";
/** Nothing of the group is left to remove or undo (a plain 404, no code). */
export const SOURCE_REMOVE_NOTHING_LEFT = 404;

/** The arm names how much is still live to undo (the server's `undoable`). */
export function undoArmedLabel(undoable: number): string {
  return `Undo ${undoable} accepted item${undoable === 1 ? "" : "s"} — click again`;
}

/** After an import's undo: facts reverted; preferences restored to what they were, or cleared when they replaced nothing. */
export function undoneText(r: SourceRemoved): string {
  const facts = r.fields_reverted.length;
  const restored = r.values_restored?.length ?? 0;
  const cleared = r.values_cleared?.length ?? 0;
  const n = (k: number, one: string, many: string) => `${k} ${k === 1 ? one : many}`;
  return `Undone — ${n(facts, "fact", "facts")} reverted · ${n(restored, "preference", "preferences")} restored · ${cleared} cleared.`;
}

export function removedText(r: SourceRemoved): string {
  const n = r.fields_reverted.length;
  return n ? `Removed — ${n} field${n === 1 ? "" : "s"} reverted.` : "Removed — no field changed.";
}

/** The one notice of the counts (Directory, unlocked); null when nothing is left. */
export function legacyNotice(c: LegacySourceCounts | null | undefined): string | null {
  if (!c || c.totals.rows <= 0) return null;
  const { rows, persons, by_scope } = c.totals;
  const scopes = [
    by_scope.professional ? `work ${by_scope.professional}` : "",
    by_scope.private ? `private ${by_scope.private}` : "",
    by_scope.synthetic ? `test ${by_scope.synthetic}` : "",
  ]
    .filter(Boolean)
    .join(" · ");
  const types = c.by_source_type.map((t) => `${sourceTypeLabel(t.source_type)} ${t.rows}`).join(" · ");
  return (
    `Older profile data from the retired People page: ${rows} stored value${rows === 1 ? "" : "s"} for ` +
    `${persons} ${persons === 1 ? "person" : "people"}${scopes ? ` (${scopes})` : ""} — ${types}. ` +
    `Each person's Activity tab lists theirs under “${OLDER_SOURCES.title}”, where you can remove one.`
  );
}

// ── New names in okuro memory (plan 42004a51 §9; owner UX rule 9443a492) ────

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

export const NAMES_WORDS = {
  title: "New people okuro saw",
  intro:
    "Names okuro's own model found in its memory, on this computer. Only the name and how often it was seen are kept — never what was said.",
  empty: "No new names right now.",
  emptyHint: "okuro asks once a week when it saw a new name in two sessions or more.",
  add: "Add to People",
  addHint: "A new person in your list",
  notPerson: "Not a person",
  notPersonHint: "A product, a place, a word",
  neverAsk: "Never ask",
  neverAskHint: "A person — but don't ask again",
  fingerprint: "Not a person and Never ask keep a fingerprint of the name, not the name.",
  addAs: (name: string) => `Add ${name} as`,
  relation: { work: "Work", friend: "Friend", family: "Family" } as Record<NameAddRelation, string>,
  relationHint: {
    work: "A work contact — the survey about them follows",
    friend: "Private — no survey",
    family: "Private — no survey",
  } as Record<NameAddRelation, string>,
  back: "Back",
  added: "Added to People",
  openPerson: "Open",
  forgetAll: "Forget all",
  forgetAllHint: "Every name on this list is forgotten now.",
  projects: "Projects okuro reads",
  change: "Change",
  /** One-time list (owner decision 5064ac04: an allowlist, default deny) */
  pickTitle: "Pick the projects okuro may read for names",
  pickHint:
    "Only ticked projects are read. A new project is never read until you tick it. Memories with no project are never read. You can change this later.",
  save: "Save — read only these",
  saveChange: "Save",
  suggested: "suggested",
};

/** "seen in 4 memories, 3 sessions" — the card's status line. */
export function nameSeenText(memories: number, sessions: number): string {
  return `seen in ${plural(memories, "memory", "memories")}, ${plural(sessions, "session", "sessions")}`;
}

/** The card's small description: first / last seen, the forget day, "Could be …", held memories. */
export function candidateDetail(c: Pick<NameCandidate, "first_seen" | "last_seen" | "forget_on" | "could_be" | "held">): string[] {
  const out = [`first seen ${sentenceDate(c.first_seen)} · last seen ${sentenceDate(c.last_seen)}`];
  out.push(`forgotten on ${sentenceDate(c.forget_on)}`);
  if (c.could_be.length) out.push(`Could be ${c.could_be.join(" or ")}`);
  if (c.held) out.push(`${plural(c.held, "more memory", "more memories")} in projects okuro no longer reads`);
  return out;
}

/** The project list's status: how many are ticked. */
export function pickedText(n: number): string {
  return n === 0 ? "No project ticked — okuro reads nothing" : `${plural(n, "project", "projects")} ticked`;
}

export function projectMemories(n: number): string {
  return plural(n, "memory", "memories");
}

export function noProjectText(n: number): string {
  return `${plural(n, "memory has", "memories have")} no project — never read`;
}

/** "Last scan 30 November 2026: nothing new" — counts and codes only, never a name. */
export function scanLine(scan: NameCandidates["scan"]): string {
  if (!scan.last_run_at) return "Not scanned yet";
  const o = scan.outcome ?? "";
  const what =
    o === "ok"
      ? "read the new memories"
      : o === "nothing_new"
        ? "nothing new"
        : o === "more_left"
          ? "read one batch, the rest tonight"
          : o === "projects_not_ticked"
            ? "waiting for your project list"
            : o === "refused:gpu_busy"
              ? "skipped, the GPU was busy — it goes on tonight"
              : o.startsWith("refused")
                ? "skipped, the local model was not available — it goes on tonight"
                : o === "call_failed"
                  ? "skipped, the local model failed — it goes on tonight"
                  : o === "key_unavailable"
                    ? "skipped, the keyring was locked"
                    : "running";
  return `Last scan ${sentenceDate(scan.last_run_at)}: ${what}`;
}
