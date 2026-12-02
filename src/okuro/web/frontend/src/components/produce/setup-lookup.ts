// <!-- AGENT_HEADER
// role: code
// purpose: The inline set-up card's numbers (wireframe 5.2, flow 4), looked up
//   when the card opens: the real download size of what set-up would fetch,
//   free space after, the time from a measured download speed, and "Needs N
//   GB, you have M." when it would not fit (the button then stays off).
// index: useSetupLookup | mergeOffer
// AGENT_HEADER_END -->
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { AbilityId, SetupOffer } from "@/lib/make-api";

export interface SetupLookup {
  ability: AbilityId;
  size_gb: number | null;
  time_s: number | null;
  free_gb: number | null;
  free_after_gb: number | null;
  fits: boolean | null;
  fit_text: string | null;
  /** a removed engine of this ability that "Add again" brings back */
  again: { engine: string; comes_back: "linked" | "download"; size_gb: number | null } | null;
}

export function useSetupLookup(ability: AbilityId | undefined, enabled: boolean) {
  return useQuery({
    queryKey: ["abilities", "setup", ability],
    queryFn: () => api<SetupLookup>(`/api/abilities/${encodeURIComponent(ability ?? "")}/setup`),
    enabled: enabled && !!ability,
    staleTime: 60_000,
  });
}

/** The card's offer with the looked-up numbers filled in (measured or absent). */
export function mergeOffer(offer: SetupOffer | null, look: SetupLookup | undefined): SetupOffer | null {
  if (!offer || !look) return offer;
  const merged: SetupOffer = {
    ...offer,
    size_gb: look.size_gb ?? offer.size_gb,
    time_s: look.time_s ?? offer.time_s,
    free_gb: look.free_gb ?? offer.free_gb,
    free_after_gb: look.free_after_gb ?? offer.free_after_gb,
    fits: look.fits ?? offer.fits,
    fit_text: look.fit_text ?? offer.fit_text,
  };
  if (merged.fits === false) {
    merged.can_setup = false;
    merged.note = merged.fit_text ?? merged.note;
  }
  return merged;
}
