/**
 * PEOPLE-NG person page — the small pure rules behind the header and the
 * Directory row (r1 FINAL §5 header slots, §7 row slots). Data in, words out;
 * unit-tested without a DOM.
 */

import type { HatRef, Scope } from "@/lib/people-ng-api";
import type { LastTouch, LedgerSource, ProfileCounts } from "@/lib/people-ng-owner-api";
import { hatText } from "../words";
import { listDate, sentenceDate } from "./dates";

/**
 * THE LEAF'S ADDRESS, ONCE — DELIVER › PEOPLE. The shell slugs a leaf by its
 * label (`shell/ia.ts` kid "PEOPLE", `routes.ts::slugify`), and every address
 * this leaf's own code builds starts from these two constants, so a rename is
 * the IA label, the shell's tables and this line — never a sweep of the
 * components (W5 renamed PEOPLE-NG -> PEOPLE and needed one).
 * `people-leaf.test.ts` pins them to the IA. The component directory, the API
 * prefix `/api/people-ng` and the owner writer keep the old name: they are
 * identity, not navigation.
 */
export const PEOPLE_LEAF = "people";
export const PEOPLE_PATH = `/deliver/${PEOPLE_LEAF}`;

/**
 * The person page's address — the bare `/deliver/people/{id}` (frozen shapes
 * §6), the form todo links carry. The leaf files a person page under
 * DIRECTORY itself (ruling B), so no `?view` is needed. `extra` adds
 * parameters such as `capture=note`.
 */
export function personPath(personId: string, extra: Record<string, string> = {}): string {
  const q = new URLSearchParams(extra).toString();
  return `${PEOPLE_PATH}/${encodeURIComponent(personId)}${q ? `?${q}` : ""}`;
}

/** One of the leaf's sections, `view` first in the string, then `extra`. */
export function peopleSectionPath(view: string, extra: Record<string, string> = {}): string {
  return `${PEOPLE_PATH}?${new URLSearchParams({ view, ...extra }).toString()}`;
}

/**
 * "Write to" (PEOPLE-PORT W1 B2): COMPOSE with the person picked — and their
 * channel when exactly ONE is active, so the draft gets the channel's hat
 * lens, language, register and container. With several, the person only: the
 * recipient picker lists their channels.
 */
export function writeToPath(personId: string, channels: readonly { id: string; status: string }[]): string {
  const active = channels.filter((c) => c.status === "active");
  return peopleSectionPath("compose", {
    to: personId,
    ...(active.length === 1 ? { channel: active[0]!.id } : {}),
  });
}

/** "AT" for "Avery Test"; one letter for one word; "?" for nothing. */
export function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "?";
  const first = parts[0]![0] ?? "";
  const last = parts.length > 1 ? (parts[parts.length - 1]![0] ?? "") : "";
  return (first + last).toUpperCase();
}

/**
 * Active hats, primary first — the server already orders them (D-B1-2); this
 * keeps the rule if a caller hands in an unordered list. ANY active hat counts:
 * "No hat recorded" only when there is none (closes todo 8b447de7).
 */
export function currentHats(hats: readonly HatRef[]): HatRef[] {
  return hats
    .filter((h) => h.status !== "past")
    .sort((a, b) => Number(b.is_primary) - Number(a.is_primary));
}

/** "CEO @ Northwind" + "+2 hats", or null when there is no active hat. */
export function hatLine(hats: readonly HatRef[]): { first: string; more: number } | null {
  const cur = currentHats(hats);
  if (cur.length === 0) return null;
  return { first: hatText(cur[0]), more: cur.length - 1 };
}

export const SCOPE_WORD: Record<Scope, string> = {
  professional: "work contact",
  private: "private contact",
  synthetic: "test record",
};

/** relation_type enum → a word in a sentence ("colleague"); null stays null. */
export function relationWord(t: string | null | undefined): string | null {
  return t ? t.replace(/_/g, " ") : null;
}

const TOUCH_KIND: Record<LastTouch["kind"], string> = {
  note: "note",
  met: "met",
  followup: "follow-up",
  delivery: "okuro sent",
};

/** "6 July 2026 · met" for the header (a sentence slot); "not logged" when there is none. */
export function lastTouchSentence(t: LastTouch | null | undefined): string {
  if (!t) return "not logged";
  return `${sentenceDate(t.at)} · ${TOUCH_KIND[t.kind]}`;
}

/** "6 Jul" for a Directory row; a dash when there is none. */
export function lastTouchList(t: LastTouch | null | undefined, now?: Date): string {
  return t ? listDate(t.at, now) : "—";
}

/**
 * The Directory's one-word profile state (r1 §7), derived from the counts
 * (frozen shapes: B3 derives it from `by_origin` and `held_out`).
 * The strongest origin present wins: they said > your view > guess.
 */
export type ProfileStateWord = "they said" | "your view" | "guess" | "unsourced" | "no profile";

export function profileState(p: ProfileCounts | null | undefined): { word: ProfileStateWord; count: number; heldOut: number } {
  if (!p) return { word: "no profile", count: 0, heldOut: 0 };
  const o = p.by_origin;
  const count = p.sliders_set + p.practical_set;
  const word: ProfileStateWord =
    o.self > 0
      ? "they said"
      : o.owner + o.about + (o.import ?? 0) > 0 // an accepted import is YOUR VIEW · imported (badges.ts)
        ? "your view"
        : o.agent > 0
          ? "guess"
          : count > 0
            ? "unsourced"
            : "no profile";
  return { word, count, heldOut: p.held_out };
}

/** "3 to confirm" — open proposals plus inferred relations; null when nothing waits. */
export function toConfirmText(t: { proposals: number; relations: number } | null | undefined): string | null {
  const n = (t?.proposals ?? 0) + (t?.relations ?? 0);
  return n > 0 ? `${n} to confirm` : null;
}

// ── Older profile sources (W2b) ─────────────────────────────────────────────

/** The prefix of an import's ref (`imp:<id>`, sources.IMPORT_REF_PREFIX). */
const IMPORT_REF = "imp:";

export type SourceGroup = {
  source_type: string;
  source_ref: string | null;
  /**
   * The import behind an `imp:` group (its applied rows = the facts the owner
   * accepted from it); null for every other source.
   */
  importId: string | null;
  /** The distinct fields its rows set, in the order first seen (newest first). */
  fields: string[];
  rows: number;
  latest: string;
};

/** The ledger rows as removable groups, newest first; an import's group names its import. */
export function sourceGroups(rows: readonly LedgerSource[]): SourceGroup[] {
  const groups = new Map<string, SourceGroup>();
  for (const r of rows) {
    const k = JSON.stringify([r.source_type, r.source_ref]);
    const importId = r.source_ref?.startsWith(IMPORT_REF) ? r.source_ref.slice(IMPORT_REF.length) : null;
    const g = groups.get(k) ?? {
      source_type: r.source_type,
      source_ref: r.source_ref,
      importId,
      fields: [],
      rows: 0,
      latest: r.created_at,
    };
    g.rows += 1;
    if (!g.fields.includes(r.field_path)) g.fields.push(r.field_path);
    if (r.created_at > g.latest) g.latest = r.created_at;
    groups.set(k, g);
  }
  return [...groups.values()].sort((a, b) => (a.latest < b.latest ? 1 : a.latest > b.latest ? -1 : 0));
}
