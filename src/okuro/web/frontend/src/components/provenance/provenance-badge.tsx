import { StatusBadge } from "@/components/ui/status-badge";

/**
 * WHOSE WORD IS THIS — the owner's view of okuro.sense.provenance.
 *
 * Every artifact, memory and thought records whether the owner ENDORSED it
 * (owner, 2026-11-28, option A+): his own decision or idea, or an agent's
 * proposal he said yes to, is `owner_decision`; anything nobody endorsed is an
 * `agent_proposal`; measured facts are `evidence`; rows older than the column
 * are `unverified`. Agents read the same value as "owner endorsed: <quote>";
 * here the reader IS the owner, so it says "You endorsed", and his words show
 * on hover.
 *
 * Accent is the tone the inbox already gives to the user's own words; every
 * other value is neutral and carried by the label — never colour alone.
 * The tone is chosen in a function, not an object map: the status-vocabulary
 * gate keeps state-word -> colour maps in lib/status-vocabulary.ts only.
 */
export type Authority = "owner_decision" | "agent_proposal" | "evidence" | "unverified";

export function provenanceLabel(
  authority: string | null | undefined,
  quoteStatus?: string | null,
): string {
  if (authority === "owner_decision") {
    // Option A (2026-11-28): only a quote found in his own messages reads as
    // a plain endorsement (okuro.sense.quote_check, migration 291).
    if (quoteStatus === "found") return "You endorsed";
    if (quoteStatus === "not_found") return "Quote not found";
    return "You endorsed (unchecked)";
  }
  if (authority === "agent_proposal") return "Agent proposal";
  if (authority === "evidence") return "Evidence";
  return "Unverified";
}

/**
 * Renders nothing for items that carry no provenance (disk files, notes).
 *
 * ON A NARROW ROW IT WRAPS, never pushes the row past the screen: a caller
 * never pins it with `shrink-0` (provenance-badge.test.tsx guards every call
 * site). As a flex item it shrinks down to its longest word and its label
 * breaks between words, so every word stays readable. Measured 2026-12-01 at
 * 360 px: a pinned "You endorsed (unchecked)" was 194 px wide and pushed the
 * memory row's age to x 375 (page_fit[portrait-360] red).
 */
export function ProvenanceBadge({
  authority,
  ownerQuote,
  quoteStatus,
  className,
}: {
  authority?: string | null;
  ownerQuote?: string | null;
  quoteStatus?: string | null;
  className?: string;
}) {
  if (authority == null) return null;
  const endorsed = authority === "owner_decision";
  const missing = endorsed && quoteStatus === "not_found";
  const label = provenanceLabel(authority, quoteStatus);
  const title = !endorsed || !ownerQuote
    ? undefined
    : missing
      ? `An agent recorded this as your decision, but your words were not found in that chat: ${ownerQuote}`
      : `Your words: ${ownerQuote}`;
  return (
    <span className={className} title={title} aria-label={endorsed && ownerQuote ? `${label}: ${ownerQuote}` : label}>
      <StatusBadge tone={missing ? "warning" : endorsed ? "accent" : "neutral"} label={label} showDot={endorsed} />
    </span>
  );
}
