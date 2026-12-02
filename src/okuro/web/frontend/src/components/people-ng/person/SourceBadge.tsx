/**
 * The provenance badge on screen — `badges.ts` is the map, this is its one
 * rendering. Text ≥12 px and a ≥24 px hit area (critique m4): the trust
 * signal is never the smallest thing in the row. Never colour alone: the
 * class word, the sub-label and (for GUESS) a dashed edge all carry it.
 */

import { cn } from "@/lib/utils";
import { BADGE_LABEL, type Provenance } from "./badges";
import { sentenceDate, stillTrueText } from "./dates";

export function SourceBadge({
  p,
  at,
  confirmedAt,
  className,
}: {
  p: Provenance;
  /** When the value was recorded; shown after the sub-label. */
  at?: string | null;
  /** The owner's last interview "Still true" (owner level): "· still true · <date>" when newer than `at`. */
  confirmedAt?: string | null;
  className?: string;
}) {
  const when = at ? sentenceDate(at) : null;
  const still = stillTrueText(at, confirmedAt);
  const sub = (when && when !== "—" ? `${p.sub} · ${when}` : p.sub) + (still ? ` · ${still}` : "");
  if (p.badge === null) {
    return (
      <span data-testid="source-badge" data-badge="unsourced" className={cn("inline-flex min-h-6 items-center text-xs text-fg-muted italic", className)}>
        {sub}
      </span>
    );
  }
  return (
    <span
      data-testid="source-badge"
      data-badge={p.badge}
      className={cn("inline-flex min-h-6 flex-wrap items-center gap-1.5 text-xs", className)}
    >
      <span
        className={cn(
          "case-label rounded-sm border px-1.5 font-semibold tracking-wide text-fg",
          p.badge === "guess" ? "border-dashed border-border" : "border-border",
        )}
      >
        {BADGE_LABEL[p.badge]}
      </span>
      <span className="text-fg-muted">{sub}</span>
    </span>
  );
}
