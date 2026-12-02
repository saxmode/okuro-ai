// <!-- AGENT_HEADER
// role: code
// purpose: Made's controls on the TITLE BAR (Made B, owner ruling 76d9ad75;
//   owner 2026-10-15 "Filter on the header bar"; report 092fe06a §5 W6):
//   search, the one Filter item (the kind of result) and "Write down a
//   recording" sit in the band, so the grid starts at the top of the page.
//   The kind and the words live in the ADDRESS (`?kind=`, `?q=`), so the band
//   (mounted by shell/mounts/deliver-produce.tsx) and the grid (made-tab.tsx)
//   read one state without sharing any, and Back to Made keeps them.
// index: MADE_KINDS | useMadeFacets | MadeBand
// AGENT_HEADER_END -->
import type { ReactNode } from "react";
import { useSearchParams } from "react-router";
import { Search } from "lucide-react";
import { BandFilter, type BandFilterChip } from "@/components/ui/band-filter";
import { Segmented } from "@/components/ui/segmented";
import type { MadeFilter } from "@/lib/make-api";

export const MADE_KINDS: { value: MadeFilter; label: string }[] = [
  { value: "all", label: "All" },
  { value: "pictures", label: "Pictures" },
  { value: "clips", label: "Clips" },
  { value: "voice", label: "Voice" },
  { value: "music", label: "Music" },
  { value: "text", label: "Text" },
  { value: "3d", label: "3D" },
  // Results other tools rendered through the ComfyUI okuro looks after — kept
  // out of All so Made is what YOU made (p3 fix round, Q2).
  { value: "other", label: "From other tools" },
];

export interface MadeFacets {
  kind: MadeFilter;
  q: string;
}

/** Made's kind and search words, read from and written to the address. */
export function useMadeFacets(): [MadeFacets, (patch: Partial<MadeFacets>) => void] {
  const [params, setParams] = useSearchParams();
  const kind = MADE_KINDS.find((k) => k.value === params.get("kind"))?.value ?? "all";
  const q = params.get("q") ?? "";
  const set = (patch: Partial<MadeFacets>) =>
    setParams((prev) => {
      const next = new URLSearchParams(prev);
      if (patch.kind !== undefined) {
        if (patch.kind === "all") next.delete("kind");
        else next.set("kind", patch.kind);
      }
      if (patch.q !== undefined) {
        if (patch.q) next.set("q", patch.q);
        else next.delete("q");
      }
      return next;
    }, { replace: true });
  return [{ kind, q }, set];
}

/** The band's Made controls: search, then the one Filter item, then `extra`. */
export function MadeBand({ extra }: { extra?: ReactNode }) {
  const [f, setF] = useMadeFacets();
  const chips: BandFilterChip[] = f.kind !== "all"
    ? [{ key: "kind", label: MADE_KINDS.find((k) => k.value === f.kind)?.label ?? f.kind }] : [];
  return (
    <div className="flex items-center gap-2">
      <label className="flex items-center gap-1 rounded-md border border-border px-2">
        <Search className="size-4 text-fg-muted" aria-hidden="true" />
        <input type="search" value={f.q} onChange={(e) => setF({ q: e.target.value })}
          placeholder="Search what you made…" aria-label="Search what you made"
          className="w-40 bg-transparent py-1 text-sm text-fg placeholder:text-fg-muted focus:outline-none" />
      </label>
      <BandFilter chips={chips} ariaLabel="Filter Made">
        <Segmented ariaLabel="Show" value={f.kind} onChange={(v) => setF({ kind: v as MadeFilter })}
          options={MADE_KINDS} />
      </BandFilter>
      {extra}
    </div>
  );
}
