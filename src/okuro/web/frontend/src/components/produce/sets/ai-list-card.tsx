// <!-- AGENT_HEADER
// role: code
// purpose: "✦ Make a list with AI" — ONE card for every list surface (P4's
//   drawer in Make, P6's Lists page; moved here from list-drawer.tsx, not
//   copied). POST /lists/ai -> "asked N, got M" and the items as they came ->
//   "Looks right" (useLooksRight, the one gate) = POST /lists/{id}/check. An
//   unchecked AI list runs nothing; a failed answer shows its sentence and
//   keeps nothing. With `onUse` (the drawer) the answer can be placed; without
//   it (the Lists page: no field) there is no Use.
// index: AskedGot | AiListCard
// AGENT_HEADER_END -->
import { useId, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Loader2, Sparkles } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { promptSetsApi, type AiListAnswer } from "@/lib/make-api";
import { LISTS_KEY, useLooksRight } from "./lists-query";

/** "asked 6, got 4" — what an AI list was asked for and what came back, in
 *  the warning tone when it came back short. The AI card and the canvas's
 *  AI-list node (P7) both show it. */
export function AskedGot({ asked, got }: { asked: number | null; got: number | null }) {
  if (asked == null || got == null) return null;
  return (
    <p className={got < asked ? "text-xs text-warning" : "text-xs text-fg-muted"}>
      asked {asked}, got {got}
    </p>
  );
}

/** "✦ Make a list with AI": the words and how many, the answer as it came. */
export function AiListCard({ onUse }: { onUse?: (listId: string) => void }) {
  const qc = useQueryClient();
  const askedId = useId();
  const [words, setWords] = useState("");
  const [asked, setAsked] = useState(6);
  const [answer, setAnswer] = useState<AiListAnswer | null>(null);
  const write = useMutation({
    mutationFn: () => promptSetsApi.aiList({ words: words.trim(), asked }),
    onSuccess: (a) => {
      setAnswer(a);
      void qc.invalidateQueries({ queryKey: LISTS_KEY });
    },
  });
  const check = useLooksRight(() => {
    setAnswer(null);
    setWords("");
  });
  return (
    <div className="min-w-0 space-y-2 rounded-md border border-dashed border-accent bg-surface-elevated p-2"
      role="group" aria-label="Make a list with AI">
      <p className="flex items-center gap-1 text-sm font-medium text-fg">
        <Sparkles className="size-3.5 text-accent" aria-hidden="true" /> Make a list with AI
      </p>
      {answer ? (
        <>
          <AskedGot asked={answer.asked} got={answer.got} />
          <ol className="max-h-40 list-inside list-decimal space-y-0.5 overflow-auto text-sm text-fg" aria-label="What the AI wrote">
            {answer.items.map((it) => <li key={it}>{it}</li>)}
          </ol>
          <p className="text-xs text-fg-subtle">Nothing runs with it until you say it looks right.</p>
          <div className="flex flex-wrap gap-2">
            <Button size="xs" onClick={() => check.mutate(answer.id)} disabled={check.isPending}>
              Looks right
            </Button>
            {onUse && <Button variant="outline" size="xs" onClick={() => onUse(answer.id)}>Use</Button>}
            <Button variant="ghost" size="xs" onClick={() => setAnswer(null)}>Ask again</Button>
          </div>
          {check.error && <p className="text-xs text-error">{check.error.message}</p>}
        </>
      ) : (
        <form
          className="space-y-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (words.trim()) write.mutate();
          }}
        >
          <Input value={words} onChange={(e) => setWords(e.target.value)}
            placeholder="night scenes by water" aria-label="What the list is for" />
          <div className="flex flex-wrap items-center gap-2">
            <label className="text-xs text-fg-muted" htmlFor={askedId}>How many items</label>
            <input id={askedId} type="number" min={1} max={100} inputMode="numeric" value={asked}
              className="w-16 rounded border border-border bg-transparent px-1.5 py-0.5 text-sm text-fg"
              onChange={(e) => setAsked(Math.max(1, Math.round(Number(e.target.value)) || 1))} />
            <Button type="submit" size="xs" className="ml-auto" disabled={!words.trim() || write.isPending}>
              {write.isPending ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
              Write the list
            </Button>
          </div>
          {write.error && <p className="text-xs text-error" role="alert">{write.error.message}</p>}
        </form>
      )}
    </div>
  );
}
