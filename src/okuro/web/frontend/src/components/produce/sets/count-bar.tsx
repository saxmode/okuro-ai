// <!-- AGENT_HEADER
// role: code
// purpose: The count bar under the chip field (okuro-produce plan 98062cf7
//   Screen 1): the EXACT count from POST /api/prompt-sets/expand ("10 × 1 × 3
//   = 30 pictures", "minus 3 excluded = 27"), the notes the rules wrote, the
//   comparison with other tools' readings, and — once okuro asked first — the
//   time and the translations of that proposal ("this Recipe sends your words
//   as written" when it has no translator). Roll again (a new pick seed),
//   Try 3 first, Run N. Under it, the first prompts the rules wrote, in the
//   person's words. Nothing is counted or timed here; the server says it.
//   Model chips: with 2+ models on, each prompt runs on each model — the
//   line reads "2 prompts × 3 models = 6 pictures" and Run N counts prompts ×
//   models (the ask-first card then shows the server's own count).
//   A set whose list was deleted: the bar says that sentence, naming the
//   set, INSTEAD of a count, and nothing can be run or tried.
// index: CountBar | FirstRows
// AGENT_HEADER_END -->
import { Dices, Loader2, Play } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  aboutTime, compareLine, countLine, moreRows, translationWords,
} from "@/lib/make-words";
import type { Expansion, ExpandRow, PromptModel, RunProposal } from "@/lib/make-api";
import { promptWords } from "@/lib/model-chips";
import { setSlot } from "@/lib/prompt-sets";

const NOTES_SHOWN = 3;

export function CountBar({
  expansion,
  error,
  loading,
  noun,
  proposal,
  canRoll,
  models = 1,
  blocked,
  lost,
  busy,
  onRoll,
  onTry,
  onRun,
}: {
  expansion: Expansion | null;
  /** model chips: how many models each row runs on (0 or 1 = one) */
  models?: number;
  /** the server's sentence when it refused (an unchecked AI list, too many) */
  error: string | null;
  loading?: boolean;
  noun: (n: number) => string;
  /** the current ask-first answer, when okuro asked */
  proposal: RunProposal | null;
  /** a random or together set exists */
  canRoll: boolean;
  /** why nothing can run yet, in plain words */
  blocked: string | null;
  /** sets whose list was deleted: this sentence stands instead of a count */
  lost?: string | null;
  busy?: boolean;
  onRoll: () => void;
  onTry: () => void;
  onRun: () => void;
}) {
  // a deleted list: no count is true, so none is shown (not even an old one)
  const shown = lost ? null : expansion;
  const count = shown?.count ?? 0;
  const k = Math.max(1, models);
  const factors = shown?.factors.map((f) => f.factor) ?? [];
  const notes = shown?.notes ?? [];
  // with models on, the proposal's estimate is already their total (one load each)
  const time = proposal
    ? proposal.estimate.seconds != null ? aboutTime(proposal.estimate.seconds) : proposal.estimate.basis
    : null;
  const stop = !!lost || !!error || !shown || count === 0 || !!blocked;
  return (
    <section className="space-y-2 rounded-md border border-border-subtle bg-surface-subtle p-3" aria-label="Count">
      <div className="space-y-2">
        <p className="text-sm text-fg" aria-live="polite">
          {lost ? (
            <span className="text-warning" role="alert">{lost}</span>
          ) : expansion ? (
            <>
              {/* with models on, the rules write PROMPTS and each runs on every model */}
              <span className="tabular-nums">
                {k > 1
                  ? `${countLine(factors, count, expansion.nominal, expansion.excluded, promptWords)} × ${k} models = ${noun(count * k)}`
                  : countLine(factors, count, expansion.nominal, expansion.excluded, noun)}
              </span>
              {proposal && <span className="text-fg-muted"> · {time} · {translationWords(proposal.translations)}</span>}
            </>
          ) : loading ? (
            <span className="text-fg-muted">Counting…</span>
          ) : null}
        </p>
        <div className="flex flex-wrap justify-end gap-2">
          {canRoll && (
            <Button variant="ghost" size="sm" onClick={onRoll} disabled={busy} title="New random picks">
              <Dices aria-hidden="true" /> Roll again
            </Button>
          )}
          {count > 3 && (
            <Button variant="outline" size="sm" onClick={onTry} disabled={stop || busy}>
              Try 3 first
            </Button>
          )}
          <Button size="sm" onClick={onRun} disabled={stop || busy}>
            {busy ? <Loader2 className="animate-spin" aria-hidden="true" /> : <Play aria-hidden="true" />}
            Run {count * k}
          </Button>
        </div>
      </div>
      {!lost && error && <p className="text-sm text-warning" role="alert">{error}</p>}
      {!lost && !error && blocked && <p className="text-sm text-fg-muted">{blocked}</p>}
      {notes.length > 0 && (
        <ul className="space-y-0.5 text-xs text-fg-muted" aria-label="Notes">
          {notes.slice(0, NOTES_SHOWN).map((n, i) => <li key={`${n.kind}-${i}`}>{n.text}</li>)}
          {notes.length > NOTES_SHOWN && <li>{moreRows(notes.length - NOTES_SHOWN)}</li>}
        </ul>
      )}
      {shown && factors.length > 1 && (
        <p className="text-xs text-fg-subtle">{compareLine(shown.cross, shown.pair)}</p>
      )}
    </section>
  );
}

/** The first prompts the rules wrote, each set's value painted like its chip. */
export function FirstRows({
  prompt,
  rows,
  total,
  shown = 3,
}: {
  prompt: PromptModel;
  rows: ExpandRow[];
  total: number;
  shown?: number;
}) {
  if (!rows.length) return null;
  return (
    <div className="space-y-1" aria-label="The first prompts">
      <ol className="list-decimal space-y-0.5 pl-5 text-sm text-fg">
        {rows.slice(0, shown).map((r) => (
          <li key={r.index}>
            {/* a "together" pick is joined by the server: show its words as written */}
            {Object.values(r.values).some(Array.isArray) ? r.words : prompt.segments.map((seg, i) => {
              if (seg.set === undefined) return <span key={i}>{seg.text}</span>;
              const text = r.values[seg.set] ?? "";
              return (
                <span key={i} className="font-medium" style={{ color: `var(--${setSlot(prompt, seg.set)})` }}>
                  {text}
                </span>
              );
            })}
          </li>
        ))}
      </ol>
      {total > shown && <p className="pl-5 text-xs text-fg-subtle">{moreRows(total - shown)}</p>}
    </div>
  );
}
