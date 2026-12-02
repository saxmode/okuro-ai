/**
 * PEOPLE-NG — THE ONE PROVENANCE DISPLAY MAP (r1 FINAL §3, owner decision
 * R1-D5 = A; frozen shapes v1 §5.3).
 *
 * Five badges, one per ledger source class, each with a sub-label:
 *
 *   THEY SAID   the person wrote it          self-form · old survey
 *   YOUR VIEW   the owner (or vouched for)   they told you · you saw it · your impression ·
 *                                            your note · your record · pinned from memory ·
 *                                            imported · you accepted
 *   PUBLIC      a public source              legacy (phase 2: publisher, as of)
 *   MEMORY      okuro memory, accepted       phase 2 only
 *   GUESS       a STATE, not a class         from agent · role <X> · from memory
 *
 * A row whose writer is unknown gets no badge at all, only the muted caption
 * "unsourced (before provenance)" (R3-D7: legacy columns are not backfilled).
 *
 * KEYED ON THE SERVER'S `origin`, NEVER ON `stated`. The editor labels the
 * source `stated` "They told me" (`profile/words.ts:53`): an owner relay, not
 * the person's own words. THEY SAID is origin `self` only (critique 423a1f21
 * M1). Every surface — this page, B4's capture cards — reads this file; a
 * second copy of a label is a bug.
 */

import type { Origin } from "@/lib/people-ng-owner-api";
import type { ProfileSource } from "@/lib/profile-v2-api";

export type BadgeClass = "they_said" | "your_view" | "public" | "memory" | "guess";

/** The badge words. Case comes from the kit (`case-label`), not from here. */
export const BADGE_LABEL: Record<BadgeClass, string> = {
  they_said: "They said",
  your_view: "Your view",
  public: "Public",
  memory: "Memory",
  guess: "Guess",
};

/** Ledger rank: self > owner > public > brain > guess (r1 §3). */
const CLASS_RANK: Record<BadgeClass, number> = { they_said: 0, your_view: 1, public: 2, memory: 3, guess: 4 };

/** Inside YOUR VIEW: owner_relayed > owner_observed > owner_view, then the rest. */
const SUB_RANK: Record<string, number> = {
  "they told you": 0,
  "you saw it": 1,
  "your impression": 2,
};

export const UNSOURCED = "unsourced (before provenance)";

export type Provenance =
  | { badge: BadgeClass; sub: string }
  | { badge: null; sub: typeof UNSOURCED };

export const SUB = {
  ownForm: "self-form",
  oldSurvey: "old survey",
  toldYou: "they told you",
  sawIt: "you saw it",
  impression: "your impression",
  note: "your note",
  record: "your record",
  pinned: "pinned from memory",
  imported: "imported",
  accepted: "you accepted",
  legacy: "legacy",
  fromAgent: "from agent",
  fromMemory: "from memory",
} as const;

const unsourced: Provenance = { badge: null, sub: UNSOURCED };

/** The YOUR VIEW sub-label an owner-side source carries. */
function ownerSub(source: ProfileSource | string | null | undefined): string {
  if (source === "stated") return SUB.toldYou;
  if (source === "observed") return SUB.sawIt;
  return SUB.impression;
}

/**
 * A v2 profile value (slider or practical key). `origin` is the server's
 * (B2 `origin_of`); `source` picks the sub-label.
 */
export function valueProvenance(v: { origin: Origin | null | undefined; source: ProfileSource | string | null | undefined }): Provenance {
  switch (v.origin) {
    case "self":
      return { badge: "they_said", sub: v.source === "v1_survey" ? SUB.oldSurvey : SUB.ownForm };
    case "owner":
    case "about":
      return { badge: "your_view", sub: ownerSub(v.source) };
    case "import":
      // An import trait the owner accepted (W2b, owner decision ed15516e (3)).
      return IMPORTED;
    case "agent":
      return { badge: "guess", sub: SUB.fromAgent };
    default:
      // migrated (v1_manual), unknown, or no origin: who wrote it is not known.
      return unsourced;
  }
}

/**
 * A ledger fact (Owner360 `facts`, where an accepted proposal lands; B4's
 * proposal card `current`). The ORIGIN decides first (review M1):
 *
 *   self             THEY SAID    the person's own answer
 *   owner · about    YOUR VIEW    "your record" — the owner wrote it
 *   agent · unknown  "you accepted" only when the server says `accepted`
 *                    (PUBLIC for a public source, YOUR VIEW otherwise);
 *                    else an agent's row is a GUESS and an unknown one
 *                    gets the unsourced caption
 *
 * `accepted` is the server's word only (`person360._facts`); a missing flag
 * is false — a second client definition of it disagreed with the server.
 */
export function factProvenance(f: {
  origin: Origin | null | undefined;
  source_class: string;
  accepted?: boolean;
  /** The server's note on a backfilled fact ("from before sources were tracked"). */
  source_note?: string | null;
}): Provenance {
  if (f.origin === "self" || f.source_class === "self") return { badge: "they_said", sub: SUB.oldSurvey };
  if (f.origin === "owner" || f.origin === "about") {
    return f.source_note ? { badge: "your_view", sub: `${SUB.record} — ${f.source_note}` } : RECORD;
  }
  if (f.origin === "import") return IMPORTED;
  if (f.accepted === true) return { badge: f.source_class === "public" ? "public" : "your_view", sub: SUB.accepted };
  if (f.origin === "agent") return guess(SUB.fromAgent);
  return unsourced;
}

/** Hats, relations, channels: rows the owner keeps by hand. */
export const RECORD: Provenance = { badge: "your_view", sub: SUB.record };
/** The person's notes field, shown verbatim. */
export const NOTE: Provenance = { badge: "your_view", sub: SUB.note };
/** A quote the owner pinned from okuro memory. */
export const PINNED: Provenance = { badge: "your_view", sub: SUB.pinned };
/** A value the owner accepted from an import (origin `import`). */
export const IMPORTED: Provenance = { badge: "your_view", sub: SUB.imported };

/** A guess the owner can confirm: "role CEO", "from agent", "from memory". */
export function guess(sub: string): Provenance {
  return { badge: "guess", sub };
}

/**
 * A pending import item, before the owner accepts it: a GUESS read by the
 * local model, "imported · <file>" (pasted notes have no file name).
 */
export function importedGuess(imp: { filename: string | null } | null | undefined): Provenance {
  return guess(`${SUB.imported} · ${imp?.filename || "pasted notes"}`);
}

/** Sort key in ledger rank; unsourced sorts last. */
export function provenanceRank(p: Provenance): number {
  if (p.badge === null) return 99;
  return CLASS_RANK[p.badge] * 10 + (p.badge === "your_view" ? (SUB_RANK[p.sub] ?? 5) : 0);
}

export function compareProvenance(a: Provenance, b: Provenance): number {
  return provenanceRank(a) - provenanceRank(b);
}
