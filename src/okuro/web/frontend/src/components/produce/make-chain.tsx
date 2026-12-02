// <!-- AGENT_HEADER
// role: code
// purpose: draw-first on the Make page (owner 2026-11-19): when the chosen
//   Module runs no mode with words alone (Shape's one mode takes a picture),
//   ONE plain line says what okuro makes first — "okuro makes a picture from
//   your words first, then Shape makes the 3D object" — before Make is
//   pressed; the server's make.chain_plan runs exactly that chain (the same
//   way: lib/studio-goals chainLine, the twin of studio_readable.way_through).
//   No way: said plainly ("Shape needs a picture, and nothing here makes one
//   from your words yet."); a step that is not ready: which one, its readiness
//   words, and its one fix (../readiness ReadinessFix). A request with a file
//   gets no line: a file the Module cannot take is the picture-in rule's.
// index: MakeChainLine
// AGENT_HEADER_END -->
import { useMemo } from "react";
import type { MakeAbility } from "@/lib/make-api";
import { chainLine } from "@/lib/studio-goals";
import { paletteOf } from "@/lib/studio-graph";
import { cn } from "@/lib/utils";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { ReadinessFix } from "./readiness";

export function MakeChainLine({ abilities, ability, hasFile, className }: {
  abilities: readonly MakeAbility[];
  /** the Module chosen on the page */
  ability: string;
  /** the request brings a file (no chain: the picture-in rule decides) */
  hasFile: boolean;
  className?: string;
}) {
  const line = useMemo(
    () => chainLine(paletteOf(abilities), ability, hasFile ? null : "text"),
    [abilities, ability, hasFile],
  );
  // CO-PRESENCE: the line is one target; a step's fix inside it is its member
  const { ref } = useCopresenceTarget("ui:produce.chain-line", "What okuro makes first");
  if (!line) return null;
  const late = line.way?.slice(0, -1).find((s) => !s.ready);
  return (
    <div ref={ref} data-okuro-members="button" data-slot="chain-line" role="status"
      className={cn("flex flex-wrap items-center gap-2", className)}>
      <p className={cn("text-xs", line.ok ? "text-fg-muted" : "text-warning")}>{line.says}</p>
      {late && <ReadinessFix readiness={late.readiness} name={late.name} size="xs" />}
    </div>
  );
}
