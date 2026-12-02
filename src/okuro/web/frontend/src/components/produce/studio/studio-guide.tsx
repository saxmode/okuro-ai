// <!-- AGENT_HEADER
// role: code
// purpose: Studio's GUIDANCE (package G, the owner-approved prototype
//   2026-11-19). NextLine — the ONE thing to do now (lib/studio-next), one
//   line over the canvas, under the top line (workspace S1). WaitingChip —
//   "Waiting for you: N", under it: every step that waits for your choice, on
//   the canvas and in the films
//   (lib/studio-runs-api waitingSteps), and a press goes to the first one.
//   useFilmRuns — each film's open run, read while Shots is closed: a film's
//   flow is listed with the flows (`from_film`) and its run is the flow's
//   (GET /api/make/flows/{id}/runs, scoped like every read), under the same
//   cache entry the Shots panel reads, so nothing is asked twice.
//   CO-PRESENCE: ui:studio.next (a read-out) and ui:studio.waiting.
// index: useFilmRuns | FilmRun | NextLine | WaitingChip
// AGENT_HEADER_END -->
import { useQueries } from "@tanstack/react-query";
import { Hand } from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import type { FlowSummary } from "@/lib/studio-flows-api";
import { isOpen, studioRunsApi, type FlowRun } from "@/lib/studio-runs-api";
import { useCopresenceTarget } from "@/shell/chat/copresence";

/** One film's flow and its open run (null: none). */
export interface FilmRun {
  flow: string;
  film: string;
  run: FlowRun | null;
}

/** The same cache entry the Shots panel's film editor reads its run from. */
export const filmRunKey = (scope: string, flow: string) => ["studio", "film-run", scope, flow] as const;

/** Each film's open run — the films of this scope that okuro may change here
 *  (normal okuro's, read inside an isolation, wait for nothing here). Read
 *  more often while one is open, as the Shots panel does. */
export function useFilmRuns(scope: string, flows: readonly FlowSummary[]): FilmRun[] {
  const films = flows.filter((f) => f.from_film && !f.read_only);
  const got = useQueries({
    queries: films.map((f) => ({
      queryKey: filmRunKey(scope, f.id),
      queryFn: () => studioRunsApi.active(f.id),
      retry: false,
      refetchInterval: (q: { state: { data?: FlowRun | null } }) => (isOpen(q.state.data) ? 3000 : 15_000),
    })),
  });
  return films.map((f, i) => ({ flow: f.id, film: f.from_film!, run: got[i]?.data ?? null }));
}

/** The one thing to do now — one line; the whole of it on hover when it does not fit.
 *  `className`: where it sits decides its ground (Studio: the engine's glass over the canvas). */
export function NextLine({ text, className }: { text: string; className?: string }) {
  const { ref } = useCopresenceTarget("ui:studio.next", "Next");
  return (
    <p ref={ref} role="status" aria-live="polite" aria-label="Next" title={text}
      className={cn("flex min-w-0 items-baseline gap-3 border-l-2 border-accent px-3 py-1.5 text-base", className)}>
      <span className="shrink-0 text-sm font-semibold text-accent">Next</span>
      <span className="min-w-0 truncate text-fg">{text}</span>
    </p>
  );
}

/** "Waiting for you: N" — absent while nothing waits. A press goes to the first. */
export function WaitingChip({ count, first, onGo, className }: {
  count: number;
  /** where the first one is, in plain words ("Draw on the canvas", "the film “Morning”") */
  first: string;
  onGo: () => void;
  /** its ground, as NextLine's */
  className?: string;
}) {
  const { ref } = useCopresenceTarget("ui:studio.waiting", "Waiting for you");
  if (!count) return null;
  return (
    <Button ref={ref} type="button" variant="outline" size="sm" className={cn("border-warning text-base text-fg", className)}
      aria-label={`Waiting for you: ${count}. Go to the first: ${first}`} title={`The first: ${first}`} onClick={onGo}>
      <Hand /> Waiting for you: {count}
    </Button>
  );
}
