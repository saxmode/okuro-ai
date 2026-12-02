/**
 * YOU — the owner's own card in PEOPLE-NG (PEOPLE-PORT W3; owner decision
 * 87f6c559 (3)): a READABLE DIGEST of the owner profile, never its raw keys.
 *
 * THE DIGEST IS A WHITELIST. `youDigest` copies exactly six things out of the
 * profile — name, role, presentation, response length, preferred and avoided
 * formats — and nothing else reaches the card. Everything not named here
 * (cognitive_style with its neurotype and OCD tendency, the anger / danger /
 * swearing protocols, pet peeves, work style, boundaries …) cannot render, on
 * a page that appears in tours and screen shares. `you.test.tsx` fills every
 * other section with canaries and fails if one shows.
 *
 * Pure data and functions: unit-tested without a DOM.
 */

import type { PresentationValue } from "@/lib/profile-v2-api";
import { flattenRuleList } from "@/lib/rule-list";
import { readPresentation } from "../profile/words";

export const YOU_WORDS = {
  title: "You",
  chip: "you",
  intro: "How okuro and its agents are told to talk to you — a digest of your profile. Your hats follow below.",
  presentation: "Presentation",
  communication: "Communication",
  length: "Length",
  preferred: "Preferred formats",
  avoided: "Avoided formats",
  notSet: "Not set",
  fallbackName: "You",
  edit: "Edit in Settings",
  editTitle: "Your profile is edited in Settings › Communication",
  /** The canonical address; the legacy /settings?tab=communication redirects here (routes.ts). */
  settingsHref: "/system/settings?tab=communication",
  loadWhat: "your profile",
} as const;

export type YouDigest = {
  name: string;
  role: string | null;
  presentation: PresentationValue | null;
  length: string | null;
  preferred: string[];
  avoided: string[];
};

const text = (v: unknown): string | null => (typeof v === "string" && v.trim() ? v.trim() : null);
const obj = (v: unknown): Record<string, unknown> =>
  v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : {};

/** The six things the card may show — and only these (see the file header). */
export function youDigest(profile: unknown): YouDigest {
  const p = obj(profile);
  const identity = obj(p.identity);
  const communication = obj(p.communication);
  const formats = obj(communication.format_preferences);
  return {
    name: text(identity.name) ?? YOU_WORDS.fallbackName,
    role: text(identity.role) ?? text(identity.profession),
    presentation: readPresentation(p.presentation),
    length: text(communication.response_length),
    preferred: flattenRuleList(formats.preferred),
    avoided: flattenRuleList(formats.avoid),
  };
}
