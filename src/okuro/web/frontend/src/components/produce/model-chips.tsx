// <!-- AGENT_HEADER
// role: code
// purpose: Model chips in Make's chip row (owner decision 672cee4e; seam
//   data-slot="make-chips" from Prompt Sets P4). ModelChips: one toggle button
//   per READY model of the current Module (aria-pressed; Tab reaches each,
//   Space / Enter toggles); own models say "yours", benched and paid ones say
//   so. Past CHIPS_SHOWN models the row shows the first ones and every chip
//   that is on, and "+ N more" opens the rest. No chip on: PicksLine — "okuro picks: <says>" from GET
//   /api/model-shelf/pick with no words (the ladder alone, as the P7 canvas
//   asks; nothing guessed, nothing remembered). Two or more on: the make ASKS
//   FIRST — CompareConfirm shows the count, each model's time (load
//   included) and the sum from POST /api/make/estimate `per_model`, "time
//   unknown" when the server has none, and what the paid routes cost; the yes
//   is POST /api/make `engines`; its jobs show as ONE job of Make's running-job
//   bars (running-jobs.tsx), its results as one group in Made. Model shelf M2: a Made card's
//   "Try other models" asks on the same card (its own `title` and `count`).
//   Model shelf M4: useShelfPick is the ONE pick-preview read the kind chip
//   and PicksLine share — with the kind set (its favourite) or, with
//   confirmed kinds and none set, the words okuro guesses the kind from —
//   a read (GET) unless the person typed them (class A11).
// index: ModelChips | useShelfPick | PicksLine | CompareConfirm
// AGENT_HEADER_END -->
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Loader2, Sparkles } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api";
import { cn } from "@/lib/utils";
import { modelShelfApi, type MakeModel, type ManyEstimate } from "@/lib/make-api";
import {
  CHIPS_SHOWN, chipTags, chipTitle, compareCount, costLine, modelTimeLine, picksLine, shownModels,
  totalTimeLine,
} from "@/lib/model-chips";

/** The chips: every READY model of the Module, any number on. */
export function ModelChips({
  models,
  on,
  onToggle,
  limit = CHIPS_SHOWN,
}: {
  /** how many chips show before "+ N more" (Make's Model row: 1, ruling 76d9ad75) */
  limit?: number;
  models: readonly MakeModel[];
  /** ids of the chips that are on */
  on: readonly string[];
  onToggle: (id: string) => void;
}) {
  const [all, setAll] = useState(false);
  if (!models.length) return null;
  const { shown, hidden } = shownModels(models, on, all, limit);
  return (
    <div role="group" aria-label="Models" className="flex min-w-0 max-w-full flex-wrap items-center gap-1">
      {shown.map((m) => {
        const pressed = on.includes(m.id);
        const tags = chipTags(m);
        return (
          // a chip too long for a narrow row wraps onto a second line: its name
          // and its marks (paid route, price unknown) are never cut off
          <Button key={m.id} type="button" size="xs" variant={pressed ? "default" : "outline"}
            aria-pressed={pressed} title={chipTitle(m) || undefined} data-model={m.id}
            className="h-auto min-h-6 max-w-full min-w-0 flex-wrap justify-start gap-x-1 gap-y-0 py-0.5 text-left whitespace-normal"
            onClick={() => onToggle(m.id)}>
            <span className="min-w-0 break-words">{m.name}</span>
            {tags.map((t) => (
              <span key={t} className={cn("font-normal opacity-80", t === "benched" && "italic")}>
                · {t}
              </span>
            ))}
          </Button>
        );
      })}
      {hidden > 0 ? (
        <Button type="button" size="xs" variant="ghost" aria-expanded={false} onClick={() => setAll(true)}>
          + {hidden} more
        </Button>
      ) : all && shownModels(models, on, false, limit).hidden > 0 ? (
        <Button type="button" size="xs" variant="ghost" aria-expanded onClick={() => setAll(false)}>
          Fewer
        </Button>
      ) : null}
    </div>
  );
}

/** The pick line's words when okuro cannot pick (409: the Module cannot run now). */
function refusal(e: unknown): string {
  if (e instanceof ApiError) {
    const d = (e.details as { detail?: { message?: string | null } } | undefined)?.detail;
    if (d && typeof d === "object" && d.message) return d.message;
  }
  return "okuro has no model to pick for this now";
}

/**
 * Which model a make would run, and why — /api/model-shelf/pick. With no
 * words and no kind it is the ladder alone: the same question (and cache) as
 * the P7 canvas's model node. Model shelf M4: the kind the user set (`kind`:
 * the favourite for it) or, with the Module's confirmed kinds and no kind
 * set, the words okuro guesses the kind from (`words`). The kind chip and the
 * picks line read this ONE request. Class A11 (opening a page never writes):
 * it is a READ (GET — a guess already remembered, never a new one) unless the
 * words are ones the person TYPED (`typed`): only then the POST may guess and
 * remember, so the make that follows reads the same answer.
 */
export function useShelfPick({ ability, quality, kind, words, typed = false, enabled = true }: {
  ability: string;
  quality: string;
  kind?: string | null;
  words?: string;
  /** the words are the person's own typing in this box (not restored by the page) */
  typed?: boolean;
  enabled?: boolean;
}) {
  const asked = !!kind || !!words;
  const guess = typed && !!words && !kind;
  return useQuery({
    queryKey: ["model-shelf", "pick", ability, quality, ...(asked ? [kind ?? "", words ?? ""] : []), ...(guess ? ["guess"] : [])],
    queryFn: () => {
      const body = { ability, words: words ?? "", quality, ...(kind ? { kind } : {}) };
      return guess ? modelShelfApi.guess(body) : modelShelfApi.pick(body);
    },
    enabled,
    retry: false,
    staleTime: 30_000,
  });
}

/** No chip on: which model okuro would pick, in the server's words. */
export function PicksLine({ ability, quality, kind, words, typed = false }: {
  ability: string;
  quality: string;
  /** model shelf M4: the kind the user set on the kind chip */
  kind?: string | null;
  /** model shelf M4: the words okuro guesses the kind from ("" = none) */
  words?: string;
  /** the words are the person's own typing (only then a new guess is asked) */
  typed?: boolean;
}) {
  const q = useShelfPick({ ability, quality, kind, words, typed });
  const pick = q.data?.pick;
  const text = pick?.says ? picksLine(pick) : q.isError ? refusal(q.error) : "okuro picks: asking which model…";
  return (
    <p className={cn("min-w-0 text-xs", pick?.says ? "text-fg-muted" : "text-fg-subtle")} aria-live="polite"
      data-slot="okuro-picks">
      {text}
    </p>
  );
}

/**
 * "Make with N models" asks first: N makes of the same words with one seed,
 * each model's time with its load, the sum, the paid routes' cost. Nothing is
 * made before the yes.
 */
export function CompareConfirm({
  models,
  estimate,
  loading,
  error,
  perMake,
  noun,
  busy,
  onYes,
  onNotNow,
  title,
  count,
  yes,
  blockOnError,
}: {
  /** the chips that are on, in the Module's order */
  models: readonly MakeModel[];
  estimate: ManyEstimate | null;
  loading: boolean;
  error: string | null;
  /** results one make gives (Draw's "Pictures") */
  perMake: number;
  noun: (n: number) => string;
  busy: boolean;
  onYes: () => void;
  onNotNow: () => void;
  /** the question, when it is not "Make this with N models?" (a Made card's
   *  "Try other models", model shelf M2) */
  title?: string;
  /** the count line, when it is not the Make box's */
  count?: string;
  /** the yes, when it is not "Make <count>" ("Make with 2 models") */
  yes?: string;
  /** no yes while the estimate answers an error (the try cannot run) */
  blockOnError?: boolean;
}) {
  const n = models.length;
  const per = estimate?.per_model ?? [];
  const byId = new Map(per.map((e) => [e.model, e]));
  return (
    <section className="space-y-3 rounded-md border border-accent bg-surface-elevated p-4" aria-label="Ask first">
      <p className="text-sm font-medium text-fg">{title ?? `Make this with ${n} models?`}</p>
      <ul className="space-y-1 text-sm text-fg-muted">
        <li>{count ?? compareCount(n, perMake, noun)}</li>
        <li aria-live="polite">
          {estimate ? totalTimeLine(estimate) : loading ? "asking how long…" : error ? `time unknown — ${error}` : "time unknown"}
        </li>
        <li>{costLine(models, per)}</li>
      </ul>
      <ul className="space-y-0.5 text-xs text-fg-muted" aria-label="Each model">
        {models.map((m) => {
          const e = byId.get(m.id);
          return (
            <li key={m.id} className="break-words">
              {e ? modelTimeLine({ ...e, name: e.name || m.name }) : `${m.name} · ${loading ? "…" : "time unknown"}`}
            </li>
          );
        })}
      </ul>
      <div className="flex flex-wrap gap-2">
        <Button onClick={onYes} disabled={busy || (!!blockOnError && !!error)}>
          {busy ? <Loader2 className="animate-spin" aria-hidden="true" /> : <Sparkles aria-hidden="true" />}
          {yes ?? `Make ${n * perMake}`}
        </Button>
        <Button variant="ghost" onClick={onNotNow} disabled={busy}>Not now</Button>
      </div>
    </section>
  );
}
